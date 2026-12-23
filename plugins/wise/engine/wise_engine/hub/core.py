"""The message hub rules: registry, routing, delivery states, claims, presence.

No socket code and no asyncio. Every public method is one SQLite transaction,
so a hub that dies between two calls leaves a consistent store. Deadlines are
wall-clock values in the store. `tick` moves them when it finds a time gap.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from . import host_id
from .clock import Clock
from .render import INTRO, OWED_COMMAND, OWED_REPLY, need_text, render_event, render_item
from .settings import DEFAULTS

SCHEMA = 1
LEASE_S = 45.0
ACK_WAIT_S = 300.0
TTL_S = 86_400.0
REQUEST_DEADLINE_S = 1200.0
CLAIM_LEASE_S = 300.0
CLAIM_MAX_S = 4 * 3600.0
TOMBSTONE_S = 600.0
UNREACHABLE_GONE_S = 86_400.0
STALLED_S = 900.0
MAX_ATTEMPTS = 5
MAX_BODY = 256 * 1024
MAX_PART = 32 * 1024 * 1024
MAX_DEPTH = 4
GAP_S = 15.0
RECEIPT_WAIT_S = 15.0
QUIET_S = 2 * LEASE_S
NEW_SESSION_GRACE_S = 120.0
BODY_KEEP_S = 86_400.0
RECORD_KEEP_S = 7 * 86_400.0
PAIR_PER_MINUTE = 10
PAIR_CONTEXT_PER_HOUR = 50
STOP_BLOCKS = 3
HOOK_BUDGET = 8000
TOOL_BUDGET = 60_000

TYPES = ("info", "context", "command")
OPEN_STATES = ("stored", "delivered", "claimed")
FINAL_STATES = ("processed", "dead", "undeliverable", "reassigned")
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
HARNESS_RE = re.compile(r"[a-z0-9._-]{1,32}")
SEGMENT_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,47}")
SECRET_RES = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{24,}\b"),
    re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{20,}\b"),
)

DDL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS endpoints (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, project TEXT NOT NULL, cwd TEXT NOT NULL,
  harness TEXT NOT NULL, role TEXT NOT NULL, session_id TEXT, parent_id TEXT,
  state TEXT NOT NULL, hooks INTEGER NOT NULL, anchor_pid INTEGER, anchor_start TEXT,
  permission_mode TEXT, joined_at REAL NOT NULL, last_seen REAL NOT NULL,
  tombstone_at REAL, gone_at REAL, gone_reason TEXT
);
CREATE INDEX IF NOT EXISTS endpoints_state ON endpoints (state, name);
CREATE TABLE IF NOT EXISTS tokens (
  hash TEXT PRIMARY KEY, parent_id TEXT NOT NULL, endpoint_id TEXT NOT NULL,
  created_at REAL NOT NULL, used_at REAL
);
CREATE TABLE IF NOT EXISTS subscriptions (
  endpoint_id TEXT NOT NULL, channel TEXT NOT NULL, mode TEXT NOT NULL,
  created_at REAL NOT NULL, PRIMARY KEY (endpoint_id, channel)
);
CREATE INDEX IF NOT EXISTS subscriptions_channel ON subscriptions (channel);
CREATE TABLE IF NOT EXISTS groups (channel TEXT PRIMARY KEY, last_id TEXT);
CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY, sender_id TEXT NOT NULL, sender_name TEXT NOT NULL,
  channel TEXT NOT NULL, target TEXT NOT NULL, type TEXT NOT NULL, body TEXT,
  size INTEGER NOT NULL, parts TEXT NOT NULL, context_id TEXT NOT NULL, in_reply_to TEXT,
  expects_reply INTEGER NOT NULL, request_state TEXT, reply_deadline REAL,
  ack_mode TEXT NOT NULL, ack_wait_s REAL NOT NULL, idem_key TEXT,
  created_at REAL NOT NULL, ttl_at REAL NOT NULL, closed_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS messages_idem ON messages (sender_id, idem_key)
  WHERE idem_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS messages_request ON messages (request_state, reply_deadline);
CREATE TABLE IF NOT EXISTS deliveries (
  id INTEGER PRIMARY KEY AUTOINCREMENT, message_id TEXT NOT NULL, receiver_id TEXT,
  group_channel TEXT, observed INTEGER NOT NULL, state TEXT NOT NULL,
  attempts INTEGER NOT NULL, ack_deadline REAL, claim_epoch INTEGER NOT NULL,
  claim_expires REAL, claim_started REAL, delivered_at REAL, closed_at REAL,
  reason TEXT, note TEXT, replied INTEGER NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS deliveries_receiver ON deliveries (receiver_id, state);
CREATE INDEX IF NOT EXISTS deliveries_message ON deliveries (message_id);
CREATE INDEX IF NOT EXISTS deliveries_state ON deliveries (state);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, endpoint_id TEXT NOT NULL, kind TEXT NOT NULL,
  message_id TEXT, detail TEXT NOT NULL, created_at REAL NOT NULL, seen_at REAL
);
CREATE INDEX IF NOT EXISTS events_endpoint ON events (endpoint_id, seen_at);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, kind TEXT NOT NULL,
  endpoint_id TEXT, message_id TEXT, detail TEXT NOT NULL
);
"""


class HubError(Exception):
    def __init__(self, code: str, message: str, data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.data = data or {}


@dataclass(frozen=True)
class Identity:
    """Who a connection is, as the operating system reports it."""

    anchor_pid: int | None = None
    anchor_start: str | None = None
    kind: str = "cli"


def new_id() -> str:
    return str(uuid.uuid4())


def is_uuid(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(uuid.UUID(value)) == value.lower()
    except ValueError:
        return False


def project_of(cwd: str) -> str:
    """Return the project a directory belongs to: the git work tree root, or the directory."""
    try:
        path = Path(cwd).resolve()
    except OSError:
        return cwd
    for candidate in (path, *path.parents):
        if (candidate / ".git").exists():
            return str(candidate)
    return str(path)


def project_label(project: str) -> str:
    """The directory name of a project, safe to show: other sessions and a terminal get it."""
    return re.sub(r"[^\w .@+-]", "_", Path(project).name)[:64]


def channel_key(project: str, channel: str) -> str:
    """A topic or a group belongs to one project. A global channel belongs to the machine."""
    return channel if channel.startswith("global/") else f"{project}\0{channel}"


def parse_channel(channel: str) -> tuple[str, list[str]]:
    if not isinstance(channel, str):
        raise HubError("BAD_CHANNEL", "channel must be a string")
    kind, _, rest = channel.partition("/")
    segments = rest.split("/") if rest else []
    if kind not in ("topic", "global", "group") or not segments:
        raise HubError(
            "BAD_CHANNEL", f"channel must be topic/..., global/... or group/...: {channel}"
        )
    if len(segments) > (1 if kind == "group" else MAX_DEPTH):
        raise HubError("BAD_CHANNEL", f"channel is too deep (max {MAX_DEPTH} levels): {channel}")
    if any(not SEGMENT_RE.fullmatch(segment) for segment in segments):
        raise HubError("BAD_CHANNEL", f"channel has an invalid segment: {channel}")
    return kind, segments


def parents_of(channel: str) -> list[str]:
    kind, segments = parse_channel(channel)
    return [f"{kind}/{'/'.join(segments[:depth])}" for depth in range(1, len(segments))]


def secret_warning(text: str) -> str | None:
    if any(pattern.search(text) for pattern in SECRET_RES):
        return "the body looks like it holds a secret; do not send secrets in a message"
    return None


class Hub:
    def __init__(
        self,
        db_path: str,
        *,
        clock: Clock | None = None,
        settings: Callable[[], dict[str, Any]] | None = None,
        process_alive: Callable[[int, str], bool] | None = None,
        on_change: Callable[[str], None] | None = None,
        on_gone: Callable[[str], None] | None = None,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self.db_path = db_path
        self.clock = clock or Clock()
        self._settings = settings or (lambda: dict(DEFAULTS, enabled=True))
        self._process_alive = process_alive
        self._on_change = on_change or (lambda _endpoint: None)
        self._on_gone = on_gone or (lambda _endpoint: None)
        self.log = log or (lambda _line: None)
        self.instance_id = new_id()
        self.reset_at: float | None = None
        self.reset_reason: str | None = None
        self._lease: dict[str, float] = {}
        self._activity: dict[str, float] = {}
        self._busy: dict[str, bool] = {}
        self._blocks: dict[str, int] = {}
        self._seen_write: dict[str, float] = {}
        self._changed: set[str] = set()
        self._gone: list[str] = []
        self.db = self._open()
        now = self.clock.now()
        self.started_at = now
        self._tick_wall = now
        self._quiet_until = now + QUIET_S
        self._last_anchor_check = now
        self._last_retention = now
        self._last_backup = now
        self._last_meta = 0.0
        self._recover_time(now)

    # ----- store -----------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.db_path, isolation_level=None, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA foreign_keys=OFF")
        check = db.execute("PRAGMA quick_check").fetchone()
        if check is None or check[0] != "ok":
            db.close()
            raise sqlite3.DatabaseError(f"quick_check: {check[0] if check else 'no result'}")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA:
            db.close()
            raise HubError(
                "STORE_NEWER",
                f"the store has schema {version} and this hub knows schema {SCHEMA}; "
                "start the newer plugin build",
            )
        db.executescript(DDL)
        db.execute(f"PRAGMA user_version={SCHEMA}")
        return db

    def _open(self) -> sqlite3.Connection:
        path = Path(self.db_path)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        existed = path.exists()
        try:
            db = self._connect()
        except sqlite3.OperationalError:
            # Locked, read-only, no disk space: the store is not damaged. Keep it and fail.
            raise
        except sqlite3.DatabaseError as error:
            db = self._reset_store(str(error))
        if not existed:
            os.chmod(path, 0o600)
        return db

    def _reset_store(self, cause: str) -> sqlite3.Connection:
        """The store is damaged: keep the files, then use the backup or an empty store."""
        path = Path(self.db_path)
        stamp = f"{int(self.clock.now())}"
        for suffix in ("", "-wal", "-shm"):
            source = Path(str(path) + suffix)
            if source.exists():
                os.replace(source, f"{path}.damaged-{stamp}{suffix}")
        backup = Path(str(path) + ".bak")
        reason = f"store damaged ({cause})"
        if backup.exists():
            try:
                with open(backup, "rb") as source_file, open(path, "wb") as target:
                    target.write(source_file.read())
                os.chmod(path, 0o600)
                db = self._connect()
                self.reset_reason = reason + "; restored the last backup"
                self.reset_at = self.clock.now()
                self.log(f"hub: {self.reset_reason}")
                return db
            except sqlite3.OperationalError:
                raise
            except sqlite3.DatabaseError:
                Path(path).unlink(missing_ok=True)
        db = self._connect()
        os.chmod(path, 0o600)
        self.reset_reason = reason + "; started an empty store"
        self.reset_at = self.clock.now()
        self.log(f"hub: {self.reset_reason}")
        return db

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        self._sync_clock()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield self.db
        except BaseException:
            self.db.execute("ROLLBACK")
            self._changed.clear()
            self._gone.clear()
            raise
        self._commit()

    def _sync_clock(self) -> None:
        """Move the open deadlines after a clock jump, before a call writes a new time."""
        now = self.clock.now()
        delta = now - self._tick_wall
        if -5.0 <= delta <= GAP_S:
            return
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self._shift(delta)
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self._commit()
        self._tick_wall = now

    def _commit(self) -> None:
        """Commit, then tell the server which endpoints changed. A failed commit tells nobody."""
        try:
            self.db.execute("COMMIT")
        except BaseException:
            self._changed.clear()
            self._gone.clear()
            try:
                self.db.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        changed, self._changed = self._changed, set()
        gone, self._gone = self._gone, []
        for endpoint in changed:
            self._on_change(endpoint)
        for endpoint in gone:
            self._on_gone(endpoint)

    def _keep(self) -> None:
        """Commit the rows written so far, before an error ends the call. Then go on."""
        self._commit()
        self.db.execute("BEGIN IMMEDIATE")

    def close(self) -> None:
        try:
            self._write_meta("last_tick", str(self.clock.now()))
            self.db.close()
        except sqlite3.Error:
            pass

    def _meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def _write_meta(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def _audit(self, kind: str, endpoint: str | None, message: str | None, **detail: Any) -> None:
        self.db.execute(
            "INSERT INTO audit (at, kind, endpoint_id, message_id, detail) VALUES (?,?,?,?,?)",
            (self.clock.now(), kind, endpoint, message, json.dumps(detail, sort_keys=True)),
        )

    def _event(self, endpoint: str, kind: str, message: str | None, **detail: Any) -> None:
        self.db.execute(
            "INSERT INTO events (endpoint_id, kind, message_id, detail, created_at) "
            "VALUES (?,?,?,?,?)",
            (endpoint, kind, message, json.dumps(detail, sort_keys=True), self.clock.now()),
        )
        self._changed.add(endpoint)

    # ----- time ------------------------------------------------------------

    def _recover_time(self, now: float) -> None:
        last = self._meta("last_tick")
        with self._tx():
            if last is not None:
                gap = now - float(last)
                if abs(gap) > GAP_S:
                    self._shift(gap)
            for row in self.db.execute("SELECT id FROM endpoints WHERE state='live'"):
                self._lease[row["id"]] = now + LEASE_S
                self._activity[row["id"]] = now
            self._write_meta("last_tick", str(now))

    def _shift(self, gap: float) -> None:
        """Time passed while no session could work. Move every open deadline by that time."""
        db = self.db
        db.execute(
            "UPDATE deliveries SET ack_deadline=ack_deadline+? "
            "WHERE state='delivered' AND ack_deadline IS NOT NULL",
            (gap,),
        )
        db.execute(
            "UPDATE deliveries SET claim_expires=claim_expires+?, claim_started=claim_started+? "
            "WHERE state='claimed'",
            (gap, gap),
        )
        db.execute(
            "UPDATE messages SET ttl_at=ttl_at+? WHERE closed_at IS NULL",
            (gap,),
        )
        db.execute(
            "UPDATE messages SET reply_deadline=reply_deadline+? WHERE request_state='open'",
            (gap,),
        )
        db.execute(
            "UPDATE endpoints SET tombstone_at=tombstone_at+? WHERE state='tombstone'", (gap,)
        )
        db.execute("UPDATE endpoints SET last_seen=last_seen+? WHERE state='live'", (gap,))
        now = self.clock.now()
        for endpoint in list(self._lease):
            self._lease[endpoint] = now + LEASE_S
        for endpoint in list(self._activity):
            self._activity[endpoint] += gap
        self._quiet_until = now + QUIET_S
        self._audit("time_gap", None, None, seconds=round(gap, 1))
        self.log(f"hub: time gap of {gap:.0f} s, deadlines moved")

    # ----- registry --------------------------------------------------------

    def _endpoint(self, endpoint_id: str) -> sqlite3.Row:
        row = self.db.execute("SELECT * FROM endpoints WHERE id=?", (endpoint_id,)).fetchone()
        if row is None or row["state"] == "gone":
            raise HubError("NOT_JOINED", "this session has no live endpoint; join again")
        return row

    def _by_name(self, name: str) -> sqlite3.Row | None:
        return self.db.execute(
            "SELECT * FROM endpoints WHERE name=? AND state!='gone'", (name,)
        ).fetchone()

    def _free_name(self, base: str) -> str:
        stem = re.sub(r"[^a-z0-9-]+", "-", base.lower()).strip("-")[:26] or "session"
        if not NAME_RE.fullmatch(stem):
            stem = "session"
        for _ in range(50):
            name = f"{stem}-{secrets.token_hex(2)}"
            if self._by_name(name) is None:
                return name
        raise HubError("NAME_TAKEN", "no free endpoint name")

    def _check_name(self, name: str, *own_ids: str) -> None:
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            raise HubError(
                "BAD_NAME", "a name matches [a-z0-9-]{1,32} and starts with a letter or a digit"
            )
        holder = self._by_name(name)
        if holder is not None and holder["id"] not in own_ids:
            raise HubError("NAME_TAKEN", f"the name {name} belongs to a live endpoint")

    def resolve(self, identity: Identity, session_id: str | None = None) -> str | None:
        """Find the endpoint of a connection from its anchor process."""
        if identity.anchor_pid is None or identity.anchor_start is None:
            return None
        rows = self.db.execute(
            "SELECT id, session_id FROM endpoints WHERE anchor_pid=? AND anchor_start=? "
            "AND state IN ('live','tombstone') ORDER BY joined_at",
            (identity.anchor_pid, identity.anchor_start),
        ).fetchall()
        if not rows:
            return None
        if session_id:
            for row in rows:
                if row["session_id"] == session_id:
                    return str(row["id"])
            if host_id(session_id) and any(host_id(row["session_id"]) for row in rows):
                # One process of a host can run more than one thread. An endpoint with
                # the id of another thread belongs to that thread. The caller is then a
                # new thread, thus no other endpoint of the process is its endpoint.
                return None
        return str(rows[0]["id"]) if len(rows) == 1 else None

    def _unused(self, endpoint_id: str) -> bool:
        """True for an endpoint that a tool process made a moment ago and that did nothing."""
        row = self.db.execute("SELECT * FROM endpoints WHERE id=?", (endpoint_id,)).fetchone()
        if row is None or row["parent_id"] is not None:
            return False
        if row["session_id"] is not None and not host_id(row["session_id"]):
            return False
        if self.clock.now() - row["joined_at"] > NEW_SESSION_GRACE_S:
            return False
        for query in (
            "SELECT 1 FROM deliveries WHERE receiver_id=?",
            "SELECT 1 FROM messages WHERE sender_id=?",
            "SELECT 1 FROM subscriptions WHERE endpoint_id=?",
            "SELECT 1 FROM endpoints WHERE parent_id=?",
            "SELECT 1 FROM tokens WHERE parent_id=?",
        ):
            if self.db.execute(query + " LIMIT 1", (endpoint_id,)).fetchone() is not None:
                return False
        return True

    def _linked(self, row: sqlite3.Row) -> bool:
        """True for an endpoint that has a parent or a child."""
        if row["parent_id"] is not None:
            return True
        child = self.db.execute(
            "SELECT 1 FROM endpoints WHERE parent_id=? LIMIT 1", (row["id"],)
        ).fetchone()
        return child is not None

    def _drop_unused(self, endpoint_id: str) -> None:
        self.db.execute("DELETE FROM events WHERE endpoint_id=?", (endpoint_id,))
        self.db.execute("DELETE FROM endpoints WHERE id=?", (endpoint_id,))
        for key in (self._lease, self._activity, self._busy, self._blocks, self._seen_write):
            key.pop(endpoint_id, None)

    def _earlier_endpoint(
        self, identity: Identity, session_id: str, cwd: str, current: str | None
    ) -> str | None:
        """Find the endpoint that a resumed session had in a process that ended.

        A harness that starts a new process for an old session keeps the session id. The
        new process gets the endpoint back, with its name, its parent and its children.
        A session id is not a credential: this applies only when the owner process of that
        endpoint is dead, so a caller cannot take the endpoint of a session that runs.
        """
        if self._process_alive is None or identity.anchor_pid is None:
            return None
        if current is not None and not self._unused(current):
            return None
        project = project_of(cwd)
        rows = [
            row
            for row in self.db.execute(
                "SELECT * FROM endpoints WHERE session_id=? AND project=? AND role!='expected' "
                "AND anchor_pid IS NOT NULL ORDER BY last_seen DESC",
                (session_id, project),
            ).fetchall()
            if row["id"] != current
        ]
        alive = [row for row in rows if self._process_alive(row["anchor_pid"], row["anchor_start"])]
        if host_id(session_id):
            # More than one process below a thread can have the id of the host. A process
            # that runs keeps its endpoint. The endpoint with a parent or a child comes first.
            rows = [row for row in rows if row not in alive]
            rows.sort(key=self._linked, reverse=True)
        elif alive:
            return None
        for row in rows[:1]:
            if row["state"] == "gone":
                # The name can belong to another session now. The links to the parent and
                # to the children stay. The subscriptions and the open messages are lost.
                holder = self._by_name(row["name"])
                name = row["name"] if holder is None else self._free_name(Path(cwd).name)
                self.db.execute(
                    "UPDATE endpoints SET state='tombstone', gone_at=NULL, gone_reason=NULL, "
                    "name=? WHERE id=?",
                    (name, row["id"]),
                )
            self._audit("resume", row["id"], None, pid=identity.anchor_pid)
            return str(row["id"])
        return None

    def ambiguous(self, identity: Identity, session_id: str | None = None) -> bool:
        """True when more than one session runs below the anchor process of a connection.

        A caller with an id of the host is a thread of that host. The endpoints of the
        other threads are not its endpoints, thus they do not count.
        """
        rows = self.db.execute(
            "SELECT session_id FROM endpoints WHERE anchor_pid=? AND anchor_start=? "
            "AND state IN ('live','tombstone')",
            (identity.anchor_pid, identity.anchor_start),
        ).fetchall()
        if host_id(session_id):
            rows = [row for row in rows if not host_id(row["session_id"])]
        return len(rows) > 1

    def open_session(
        self,
        identity: Identity,
        *,
        cwd: str,
        harness: str = "unknown",
        session_id: str | None = None,
        name: str | None = None,
        hooks: bool = False,
        permission_mode: str | None = None,
        parent_token: str | None = None,
        role: str | None = None,
        fresh: bool = False,
    ) -> dict[str, Any]:
        """Create the endpoint of a session, or bind the session to its existing endpoint.

        `fresh` marks a session that started new. A new session id in a process that
        already has an endpoint is then a second session, not the first one after a clear.
        """
        now = self.clock.now()
        if not HARNESS_RE.fullmatch(harness):
            harness = "unknown"
        with self._tx() as db:
            token_row = self._token(parent_token) if parent_token else None
            endpoint_id = self.resolve(identity, session_id)
            if endpoint_id is not None and fresh and session_id:
                known = db.execute(
                    "SELECT session_id FROM endpoints WHERE id=?", (endpoint_id,)
                ).fetchone()["session_id"]
                if known is not None and known != session_id and not host_id(known):
                    endpoint_id = None
            if session_id and token_row is None:
                earlier = self._earlier_endpoint(identity, session_id, cwd, endpoint_id)
                if earlier is not None:
                    if endpoint_id is not None:
                        self._drop_unused(endpoint_id)
                    endpoint_id = earlier
                    if harness not in ("unknown", "shell"):
                        # The host can continue a session in another harness.
                        db.execute("UPDATE endpoints SET harness=? WHERE id=?", (harness, earlier))
            if endpoint_id is None and token_row is not None:
                endpoint_id = str(token_row["endpoint_id"])
            created = endpoint_id is None
            if created:
                endpoint_id = new_id()
                final_name = name or self._free_name(Path(cwd).name or "session")
                self._check_name(final_name)
                db.execute(
                    "INSERT INTO endpoints (id,name,project,cwd,harness,role,session_id,state,"
                    "hooks,anchor_pid,anchor_start,permission_mode,joined_at,last_seen) "
                    "VALUES (?,?,?,?,?,?,?,'live',?,?,?,?,?,?)",
                    (
                        endpoint_id,
                        final_name,
                        project_of(cwd),
                        cwd,
                        harness,
                        role or ("cli" if identity.kind == "cli" else "session"),
                        session_id,
                        int(hooks),
                        identity.anchor_pid,
                        identity.anchor_start,
                        permission_mode,
                        now,
                        now,
                    ),
                )
                self._audit("join", endpoint_id, None, name=final_name, via=identity.kind)
            else:
                assert endpoint_id is not None
                row = db.execute("SELECT * FROM endpoints WHERE id=?", (endpoint_id,)).fetchone()
                final_name = row["name"]
                if name and name != final_name:
                    # The token gives the reserved name to this session, so that name is free.
                    reserved_id = [str(token_row["endpoint_id"])] if token_row is not None else []
                    self._check_name(name, endpoint_id, *reserved_id)
                    final_name = name
                if host_id(session_id) and row["session_id"] and not host_id(row["session_id"]):
                    # The id of the harness stays. The id of the host does not replace it.
                    session_id = None
                db.execute(
                    "UPDATE endpoints SET name=?, state='live', tombstone_at=NULL, "
                    "session_id=COALESCE(?,session_id), hooks=MAX(hooks,?), "
                    "anchor_pid=COALESCE(?,anchor_pid), anchor_start=COALESCE(?,anchor_start), "
                    "permission_mode=COALESCE(?,permission_mode), last_seen=?, "
                    # `shell` is the label of a command line caller that named no harness.
                    # A later call that names one replaces it.
                    "harness=CASE WHEN harness IN ('unknown','expected') "
                    "OR (harness='shell' AND ? NOT IN ('unknown','shell')) THEN ? ELSE harness END, "
                    "cwd=CASE WHEN role='expected' THEN ? ELSE cwd END, "
                    "project=CASE WHEN role='expected' THEN ? ELSE project END, "
                    "role=CASE WHEN role='expected' THEN 'session' ELSE role END WHERE id=?",
                    (
                        final_name,
                        session_id,
                        int(hooks),
                        identity.anchor_pid,
                        identity.anchor_start,
                        permission_mode,
                        now,
                        harness,
                        harness,
                        cwd,
                        project_of(cwd),
                        endpoint_id,
                    ),
                )
                if row["state"] == "tombstone":
                    self._audit("return", endpoint_id, None)
            if token_row is not None:
                if endpoint_id in self._ancestry(token_row["parent_id"]):
                    raise HubError("BAD_TOKEN", "a session cannot be its own parent or ancestor")
                reserved = token_row["endpoint_id"]
                if reserved != endpoint_id:
                    # The session start hook made the endpoint before the agent joined with
                    # the token. Move the reserved name and its waiting messages to it.
                    held = db.execute(
                        "SELECT name FROM endpoints WHERE id=? AND role='expected'", (reserved,)
                    ).fetchone()
                    if held is not None:
                        db.execute(
                            "UPDATE deliveries SET receiver_id=? WHERE receiver_id=?",
                            (endpoint_id, reserved),
                        )
                        db.execute("DELETE FROM endpoints WHERE id=?", (reserved,))
                        if not name:
                            db.execute(
                                "UPDATE endpoints SET name=? WHERE id=?",
                                (held["name"], endpoint_id),
                            )
                db.execute(
                    "UPDATE endpoints SET parent_id=? WHERE id=?",
                    (token_row["parent_id"], endpoint_id),
                )
                db.execute("UPDATE tokens SET used_at=? WHERE hash=?", (now, token_row["hash"]))
            assert endpoint_id is not None
            self._lease[endpoint_id] = now + LEASE_S
            self._activity[endpoint_id] = now
            self._changed.add(endpoint_id)
            result = self._describe(self._endpoint(endpoint_id), full=True)
            result["created"] = created
            if self.reset_at is not None and now - self.reset_at < BODY_KEEP_S:
                result["notice"] = f"store_reset: {self.reset_reason}"
            return result

    def _ancestry(self, endpoint_id: str) -> set[str]:
        """Return an endpoint and each parent above it."""
        found: set[str] = set()
        current: str | None = endpoint_id
        while current is not None and current not in found:
            found.add(current)
            row = self.db.execute(
                "SELECT parent_id FROM endpoints WHERE id=?", (current,)
            ).fetchone()
            current = row["parent_id"] if row is not None else None
        return found

    def _token(self, token: str) -> sqlite3.Row:
        digest = hashlib.sha256(token.encode()).hexdigest()
        row = self.db.execute("SELECT * FROM tokens WHERE hash=?", (digest,)).fetchone()
        if row is None or row["used_at"] is not None:
            raise HubError("BAD_TOKEN", "the spawn token is unknown or already used")
        if self.clock.now() - row["created_at"] > UNREACHABLE_GONE_S:
            raise HubError("BAD_TOKEN", "the spawn token is older than 24 h")
        return row

    def spawn_token(self, endpoint_id: str, name: str) -> dict[str, Any]:
        """Reserve a child name. The child proves its parent with the returned token."""
        now = self.clock.now()
        with self._tx() as db:
            parent = self._endpoint(endpoint_id)
            self._check_name(name)
            child_id = new_id()
            db.execute(
                "INSERT INTO endpoints (id,name,project,cwd,harness,role,parent_id,state,hooks,"
                "joined_at,last_seen) VALUES (?,?,?,?,'expected','expected',?,'live',0,?,?)",
                (child_id, name, parent["project"], parent["cwd"], endpoint_id, now, now),
            )
            token = secrets.token_urlsafe(24)
            db.execute(
                "INSERT INTO tokens (hash,parent_id,endpoint_id,created_at) VALUES (?,?,?,?)",
                (hashlib.sha256(token.encode()).hexdigest(), endpoint_id, child_id, now),
            )
            self._audit("spawn_token", endpoint_id, None, child=name)
            return {"name": name, "token": token, "address": f"session/{name}"}

    def close_session(self, endpoint_id: str, reason: str = "exit") -> dict[str, Any]:
        """A session ends. `clear` and `resume` keep the endpoint; other reasons start the tombstone."""
        with self._tx():
            row = self.db.execute("SELECT * FROM endpoints WHERE id=?", (endpoint_id,)).fetchone()
            if row is None or row["state"] == "gone":
                return {"state": "gone"}
            if reason in ("clear", "resume", "compact"):
                return {"state": "live", "detached": True}
            # The session wrote the reason. Keep only a plain word of it.
            self._tombstone(row, reason if re.fullmatch(r"[a-z_]{1,32}", reason) else "other")
            return {"state": "tombstone"}

    def _tombstone(self, row: sqlite3.Row, reason: str) -> None:
        if row["state"] != "live":
            return
        self.db.execute(
            "UPDATE endpoints SET state='tombstone', tombstone_at=?, gone_reason=? WHERE id=?",
            (self.clock.now() + TOMBSTONE_S, reason, row["id"]),
        )
        self._lease.pop(row["id"], None)
        self._audit("tombstone", row["id"], None, reason=reason)

    def touch(self, endpoint_id: str, *, activity: bool = True, busy: bool | None = None) -> None:
        """Renew the lease of an endpoint. Any contact from the session counts."""
        self._sync_clock()
        now = self.clock.now()
        if endpoint_id not in self._lease and endpoint_id not in self._activity:
            row = self.db.execute(
                "SELECT state FROM endpoints WHERE id=?", (endpoint_id,)
            ).fetchone()
            if row is None or row["state"] == "gone":
                raise HubError("NOT_JOINED", "this session has no live endpoint; join again")
        self._lease[endpoint_id] = now + LEASE_S
        if busy is not None:
            self._busy[endpoint_id] = busy
            if busy:
                self._blocks.pop(endpoint_id, None)
        if activity:
            self._activity[endpoint_id] = now
        if now - self._seen_write.get(endpoint_id, 0.0) >= LEASE_S or activity:
            with self._tx() as db:
                if now - self._seen_write.get(endpoint_id, 0.0) >= LEASE_S:
                    self._seen_write[endpoint_id] = now
                    db.execute(
                        "UPDATE endpoints SET last_seen=?, state='live', tombstone_at=NULL "
                        "WHERE id=? AND state IN ('live','tombstone')",
                        (now, endpoint_id),
                    )
                if activity:
                    db.execute(
                        "UPDATE deliveries SET claim_expires=MIN(?, claim_started+?) "
                        "WHERE receiver_id=? AND state='claimed'",
                        (now + CLAIM_LEASE_S, CLAIM_MAX_S, endpoint_id),
                    )

    def presence(self, row: sqlite3.Row) -> str:
        if row["state"] == "gone":
            return "gone"
        if row["role"] == "expected":
            return "expected"
        now = self.clock.now()
        if row["state"] == "tombstone" or self._lease.get(row["id"], 0.0) < now:
            return "unreachable"
        if now - self._activity.get(row["id"], now) > STALLED_S:
            oldest = self.db.execute(
                "SELECT MIN(created_at) FROM deliveries WHERE receiver_id=? AND observed=0 "
                "AND state IN ('stored','delivered')",
                (row["id"],),
            ).fetchone()[0]
            if oldest is not None and now - oldest > STALLED_S:
                return "stalled"
        return "busy" if self._busy.get(row["id"]) else "idle"

    def _describe(self, row: sqlite3.Row, full: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {
            "name": row["name"],
            "address": f"session/{row['name']}",
            "presence": self.presence(row),
            "harness": row["harness"],
            "role": row["role"],
            "project": project_label(row["project"]),
        }
        if row["parent_id"]:
            parent = self.db.execute(
                "SELECT name FROM endpoints WHERE id=?", (row["parent_id"],)
            ).fetchone()
            if parent is not None:
                result["parent"] = parent["name"]
        if full:
            result["endpoint_id"] = row["id"]
            result["hooks"] = bool(row["hooks"])
            result["subscriptions"] = [
                {"channel": sub["channel"].split("\0")[-1], "mode": sub["mode"]}
                for sub in self.db.execute(
                    "SELECT channel, mode FROM subscriptions WHERE endpoint_id=? ORDER BY channel",
                    (row["id"],),
                )
            ]
        return result

    def _visible(self, viewer: sqlite3.Row, other: sqlite3.Row) -> bool:
        if viewer["id"] == other["id"] or viewer["project"] == other["project"]:
            return True
        if viewer["id"] in (other["parent_id"],) or other["id"] in (viewer["parent_id"],):
            return True
        shared = self.db.execute(
            "SELECT 1 FROM subscriptions a JOIN subscriptions b ON a.channel=b.channel "
            "WHERE a.endpoint_id=? AND b.endpoint_id=? AND a.channel LIKE 'global/%' LIMIT 1",
            (viewer["id"], other["id"]),
        ).fetchone()
        return shared is not None

    def peers(self, endpoint_id: str) -> dict[str, Any]:
        viewer = self._endpoint(endpoint_id)
        rows = self.db.execute(
            "SELECT * FROM endpoints WHERE state!='gone' ORDER BY joined_at"
        ).fetchall()
        return {
            "self": self._describe(viewer, full=True),
            "peers": [
                self._describe(row)
                for row in rows
                if row["id"] != endpoint_id and self._visible(viewer, row)
            ],
        }

    # ----- channels --------------------------------------------------------

    def _global_allowed(self, channel: str) -> None:
        settings = self._settings()
        if not settings.get("global", True):
            raise HubError("NOT_ALLOWED", "global channels are off in the Wise messaging settings")
        allow = settings.get("global_allow") or []
        if allow and not any(channel == item or channel.startswith(item + "/") for item in allow):
            raise HubError("NOT_ALLOWED", f"{channel} is not in the global_allow setting")

    def subscribe(self, endpoint_id: str, channel: str, mode: str = "member") -> dict[str, Any]:
        kind, _ = parse_channel(channel)
        if mode not in ("member", "observe"):
            raise HubError("BAD_MODE", "mode is member or observe")
        if kind == "group" and mode != "member":
            raise HubError("BAD_MODE", "a group has members only")
        if kind == "global":
            self._global_allowed(channel)
        with self._tx() as db:
            row = self._endpoint(endpoint_id)
            db.execute(
                "INSERT INTO subscriptions (endpoint_id, channel, mode, created_at) "
                "VALUES (?,?,?,?) ON CONFLICT(endpoint_id, channel) DO UPDATE SET mode=excluded.mode",
                (endpoint_id, channel_key(row["project"], channel), mode, self.clock.now()),
            )
            return {"channel": channel, "mode": mode}

    def unsubscribe(self, endpoint_id: str, channel: str) -> dict[str, Any]:
        parse_channel(channel)
        with self._tx() as db:
            row = self._endpoint(endpoint_id)
            cursor = db.execute(
                "DELETE FROM subscriptions WHERE endpoint_id=? AND channel=?",
                (endpoint_id, channel_key(row["project"], channel)),
            )
            return {"channel": channel, "removed": cursor.rowcount > 0}

    def _healthy(self, row: sqlite3.Row) -> bool:
        return self.presence(row) in ("idle", "busy")

    def _pick_member(self, key: str, exclude: set[str]) -> str | None:
        """Round robin among the healthy members with the fewest open deliveries.

        Presence does not rank a member. A harness with hooks shows `busy` for its whole turn
        and a harness without hooks always shows `idle`, so `idle` does not mean free.
        """
        members = self.db.execute(
            "SELECT e.* FROM subscriptions s JOIN endpoints e ON e.id=s.endpoint_id "
            "WHERE s.channel=? AND s.mode='member' AND e.state='live' ORDER BY s.created_at, e.id",
            (key,),
        ).fetchall()
        healthy = [row for row in members if row["id"] not in exclude and self._healthy(row)]
        if not healthy:
            return None

        def rank(row: sqlite3.Row) -> int:
            return int(
                self.db.execute(
                    "SELECT COUNT(*) FROM deliveries WHERE receiver_id=? AND observed=0 "
                    "AND state IN ('stored','delivered','claimed')",
                    (row["id"],),
                ).fetchone()[0]
            )

        best = min(rank(row) for row in healthy)
        candidates = [row["id"] for row in healthy if rank(row) == best]
        order = [row["id"] for row in members]
        last = self.db.execute("SELECT last_id FROM groups WHERE channel=?", (key,)).fetchone()
        start = order.index(last["last_id"]) + 1 if last and last["last_id"] in order else 0
        for offset in range(len(order)):
            candidate = order[(start + offset) % len(order)]
            if candidate in candidates:
                self.db.execute(
                    "INSERT INTO groups (channel, last_id) VALUES (?,?) "
                    "ON CONFLICT(channel) DO UPDATE SET last_id=excluded.last_id",
                    (key, candidate),
                )
                return str(candidate)
        return None

    # ----- publish ---------------------------------------------------------

    def _file_parts(self, sender: sqlite3.Row, parts: Any, target: str) -> list[dict[str, Any]]:
        if parts in (None, []):
            return []
        if not isinstance(parts, list) or len(parts) > 16:
            raise HubError("BAD_PARTS", "parts is a list of at most 16 file parts")
        if target.startswith("global/"):
            raise HubError("NOT_ALLOWED", "a global channel takes no file part")
        result = []
        for part in parts:
            uri = part.get("uri") if isinstance(part, dict) else None
            if not isinstance(uri, str) or not uri.startswith("file:///"):
                raise HubError("BAD_PARTS", "a file part needs a file:/// uri")
            try:
                real = Path(unquote(urlsplit(uri).path)).resolve(strict=True)
                size = real.stat().st_size if real.is_file() else None
            except (OSError, ValueError) as error:
                raise HubError("BAD_PARTS", f"cannot read {uri}: {error}") from error
            if size is None or Path(sender["project"]) not in (real, *real.parents):
                raise HubError("NOT_ALLOWED", f"{uri} is not a file inside the sender's project")
            if size > MAX_PART:
                raise HubError("BAD_PARTS", f"{uri} is larger than {MAX_PART} bytes")
            digest = hashlib.sha256()
            try:
                with open(real, "rb") as handle:
                    while chunk := handle.read(1 << 20):
                        digest.update(chunk)
            except OSError as error:
                raise HubError("BAD_PARTS", f"cannot read {uri}: {error}") from error
            result.append(
                {"kind": "file", "uri": real.as_uri(), "size": size, "sha256": digest.hexdigest()}
            )
        return result

    def _rate(self, sender_id: str, receivers: list[str], context_id: str) -> None:
        now = self.clock.now()
        for receiver in receivers:
            minute = self.db.execute(
                "SELECT COUNT(*) FROM deliveries d JOIN messages m ON m.id=d.message_id "
                "WHERE m.sender_id=? AND d.receiver_id=? AND d.observed=0 AND m.created_at>?",
                (sender_id, receiver, now - 60),
            ).fetchone()[0]
            hour = self.db.execute(
                "SELECT COUNT(*) FROM deliveries d JOIN messages m ON m.id=d.message_id "
                "WHERE m.sender_id=? AND d.receiver_id=? AND d.observed=0 AND m.context_id=? "
                "AND m.created_at>?",
                (sender_id, receiver, context_id, now - 3600),
            ).fetchone()[0]
            if minute >= PAIR_PER_MINUTE or hour >= PAIR_CONTEXT_PER_HOUR:
                raise HubError(
                    "RATE_LIMITED",
                    "too many messages to one receiver "
                    f"({PAIR_PER_MINUTE} per minute, {PAIR_CONTEXT_PER_HOUR} per hour and context)",
                )

    def publish(
        self,
        endpoint_id: str,
        *,
        to: str | None = None,
        body: str,
        type: str = "info",
        parts: Any = None,
        context_id: str | None = None,
        in_reply_to: str | None = None,
        epoch: int | None = None,
        expects_reply: bool = False,
        ack_mode: str | None = None,
        ttl_s: float | None = None,
        ack_wait_s: float | None = None,
        request_deadline_s: float | None = None,
        idempotency_key: str | None = None,
        ack_note: str | None = None,
    ) -> dict[str, Any]:
        if type not in TYPES:
            raise HubError("BAD_TYPE", f"type is one of {', '.join(TYPES)}")
        if not isinstance(body, str) or not body.strip():
            raise HubError("BAD_BODY", "body must be a non-empty string")
        if len(body.encode("utf-8", "replace")) > MAX_BODY:
            raise HubError("BAD_BODY", f"body is larger than {MAX_BODY} bytes; send a file part")
        if ack_mode not in (None, "delivered", "processed"):
            raise HubError("BAD_ACK_MODE", "ack_mode is delivered or processed")
        if ack_mode == "delivered" and (type == "command" or expects_reply):
            raise HubError(
                "BAD_ACK_MODE", "a command and a request close when the receiver acks or replies"
            )
        if context_id is not None and not is_uuid(context_id):
            raise HubError("BAD_CONTEXT", "context_id must be a UUID")
        if idempotency_key is not None and not (
            isinstance(idempotency_key, str) and 0 < len(idempotency_key) <= 128
        ):
            raise HubError("BAD_KEY", "idempotency_key is a string of 1 to 128 characters")
        now = self.clock.now()
        with self._tx() as db:
            sender = self._endpoint(endpoint_id)
            if idempotency_key is not None:
                previous = db.execute(
                    "SELECT id FROM messages WHERE sender_id=? AND idem_key=?",
                    (endpoint_id, idempotency_key),
                ).fetchone()
                if previous is not None:
                    result = self._status(previous["id"])
                    result["duplicate"] = True
                    return result
            original: sqlite3.Row | None = None
            reply_delivery: sqlite3.Row | None = None
            late = False
            requester_away = False
            if in_reply_to is not None:
                original, reply_delivery, late = self._reply_target(endpoint_id, in_reply_to, epoch)
                to = f"session/{original['sender_name']}"
                context_id = original["context_id"]
            if not isinstance(to, str) or not to:
                raise HubError(
                    "BAD_TARGET",
                    "`to` is session/<name>, @parent, @children, a topic, a global channel or a group",
                )
            receivers: list[str | None]
            observers: list[str] = []
            group_key: str | None = None
            channel = to
            if original is not None:
                if type == "command":
                    raise HubError("NOT_ALLOWED", "a reply cannot be a command")
                requester = db.execute(
                    "SELECT * FROM endpoints WHERE id=?", (original["sender_id"],)
                ).fetchone()
                if requester is None or requester["state"] == "gone":
                    self._close_delivery(reply_delivery, "processed", "requester_gone", ack_note)
                    self._keep()
                    raise HubError("REQUESTER_GONE", "the requester is gone; the request is closed")
                receivers = [requester["id"]]
                requester_away = self.presence(requester) == "unreachable"
            else:
                receivers, observers, group_key, channel = self._route(sender, to, type)
                if expects_reply and not receivers:
                    raise HubError(
                        "NO_RECEIVERS",
                        f"{to} has only observers; nobody can reply. Nothing was stored.",
                    )
            message_id = new_id()
            context = context_id or new_id()
            mode = ack_mode or ("processed" if type == "command" or expects_reply else "delivered")
            self._rate(endpoint_id, [r for r in receivers if r], context)
            file_parts = self._file_parts(sender, parts, channel)
            db.execute(
                "INSERT INTO messages (id,sender_id,sender_name,channel,target,type,body,size,parts,"
                "context_id,in_reply_to,expects_reply,request_state,reply_deadline,ack_mode,"
                "ack_wait_s,idem_key,created_at,ttl_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    message_id,
                    endpoint_id,
                    sender["name"],
                    channel,
                    to,
                    type,
                    body,
                    len(body),
                    json.dumps(file_parts),
                    context,
                    in_reply_to,
                    int(expects_reply),
                    "open" if expects_reply else None,
                    now + (request_deadline_s or REQUEST_DEADLINE_S) if expects_reply else None,
                    mode,
                    ack_wait_s or ACK_WAIT_S,
                    idempotency_key,
                    now,
                    now + (ttl_s or TTL_S),
                ),
            )
            for receiver in receivers:
                db.execute(
                    "INSERT INTO deliveries (message_id,receiver_id,group_channel,observed,state,"
                    "attempts,claim_epoch,replied,created_at) VALUES (?,?,?,0,'stored',0,0,0,?)",
                    (message_id, receiver, group_key, now),
                )
                if receiver:
                    self._changed.add(receiver)
            for observer in observers:
                db.execute(
                    "INSERT INTO deliveries (message_id,receiver_id,observed,state,attempts,"
                    "claim_epoch,replied,created_at) VALUES (?,?,1,'stored',0,0,0,?)",
                    (message_id, observer, now),
                )
                self._changed.add(observer)
            if original is not None and reply_delivery is not None:
                db.execute("UPDATE deliveries SET replied=1 WHERE id=?", (reply_delivery["id"],))
                self._close_delivery(reply_delivery, "processed", "replied", ack_note)
                if original["request_state"] == "open":
                    db.execute(
                        "UPDATE messages SET request_state='answered' WHERE id=?",
                        (original["id"],),
                    )
            self._audit("publish", endpoint_id, message_id, type=type, to=to, size=len(body))
            result = self._status(message_id)
            if late:
                result["late"] = True
            if requester_away:
                result["next"] = (
                    "The requester's session ended or lost its connection. The hub keeps this "
                    "reply in case the session returns. Do not wait for an answer to it."
                )
            warning = secret_warning(body)
            if warning:
                result["warning"] = warning
            if original is None:
                owed = self._owed_replies(endpoint_id, [r for r in receivers if r])
                if owed:
                    result["owed_reply"] = owed
            return result

    def _owed_replies(self, endpoint_id: str, receivers: list[str]) -> list[str]:
        """Name each open request from a receiver that this sender did not answer.

        A session that answers a request with a plain message leaves the requester without
        its reply. The receipt says so at once, with the call that answers the request.
        """
        if not receivers:
            return []
        marks = ",".join("?" * len(receivers))
        rows = self.db.execute(
            "SELECT m.id, m.sender_name, m.type, d.state FROM deliveries d "
            "JOIN messages m ON m.id=d.message_id "
            "WHERE d.receiver_id=? AND d.observed=0 AND d.replied=0 AND m.expects_reply=1 "
            f"AND d.state IN ('delivered','claimed') AND m.sender_id IN ({marks}) ORDER BY d.id",
            (endpoint_id, *receivers),
        ).fetchall()
        return [
            (OWED_COMMAND if row["type"] == "command" and row["state"] != "claimed" else OWED_REPLY)
            .replace("{id}", row["id"])
            .replace("{name}", row["sender_name"])
            for row in rows[:5]
        ]

    def _reply_target(
        self, endpoint_id: str, message_id: str, epoch: int | None = None
    ) -> tuple[sqlite3.Row, sqlite3.Row, bool]:
        original = self.db.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()
        delivery = self.db.execute(
            "SELECT * FROM deliveries WHERE message_id=? AND receiver_id=? "
            "ORDER BY id DESC LIMIT 1",
            (message_id, endpoint_id),
        ).fetchone()
        if original is None or delivery is None:
            raise HubError("UNKNOWN_MESSAGE", "you did not receive a message with this id")
        if delivery["observed"]:
            raise HubError("OBSERVED_ONLY", "this is an observed copy; you cannot reply to it")
        if delivery["replied"]:
            raise HubError("ALREADY_REPLIED", "you already replied to this message")
        if delivery["state"] == "reassigned":
            raise HubError("SUPERSEDED", "the hub gave this message to another member")
        if original["type"] == "command" and delivery["state"] != "claimed":
            raise HubError(
                "SUPERSEDED" if delivery["claim_epoch"] else "NOT_CLAIMED",
                "your claim ended; the hub can give the command to a session again"
                if delivery["claim_epoch"]
                else "claim a command before you reply to it",
            )
        if original["type"] == "command" and epoch not in (None, delivery["claim_epoch"]):
            raise HubError("SUPERSEDED", "a newer claim owns this command")
        return original, delivery, original["request_state"] == "timeout"

    def _route(
        self, sender: sqlite3.Row, to: str, type: str
    ) -> tuple[list[str | None], list[str], str | None, str]:
        """Return the receivers, the observers, the group key and the stored channel."""
        db = self.db
        direct: list[sqlite3.Row] = []
        if to == "@parent":
            parent = (
                db.execute("SELECT * FROM endpoints WHERE id=?", (sender["parent_id"],)).fetchone()
                if sender["parent_id"]
                else None
            )
            if parent is None or parent["state"] == "gone":
                raise HubError("NO_PARENT", "this session has no parent endpoint")
            direct = [parent]
        elif to == "@children":
            direct = db.execute(
                "SELECT * FROM endpoints WHERE parent_id=? AND state!='gone'", (sender["id"],)
            ).fetchall()
            if not direct:
                raise HubError("NO_RECEIVERS", "this session has no child endpoint")
        elif to.startswith("session/"):
            target = self._by_name(to[len("session/") :])
            if target is None or not self._visible(sender, target):
                raise HubError(
                    "UNKNOWN_TARGET",
                    f"no live session has the name {to[len('session/') :]}; see wise_comm_peers",
                )
            if target["id"] == sender["id"]:
                raise HubError("BAD_TARGET", "a session cannot send a message to itself")
            direct = [target]
        if direct:
            if type == "command":
                self._command_allowed(sender, direct)
            return [row["id"] for row in direct], [], None, to
        kind, _ = parse_channel(to)
        if type == "command":
            raise HubError(
                "NOT_ALLOWED", "a command goes to session/<child> or @children, not to a channel"
            )
        if kind == "global":
            self._global_allowed(to)
        key = channel_key(sender["project"], to)
        if kind == "group":
            if (
                db.execute(
                    "SELECT 1 FROM subscriptions WHERE channel=? AND mode='member' LIMIT 1", (key,)
                ).fetchone()
                is None
            ):
                raise HubError("NO_RECEIVERS", f"{to} has no member")
            return [self._pick_member(key, {sender["id"]})], [], key, to
        members = [
            row["endpoint_id"]
            for row in db.execute(
                "SELECT s.endpoint_id FROM subscriptions s JOIN endpoints e ON e.id=s.endpoint_id "
                "WHERE s.channel=? AND s.mode='member' AND e.state!='gone' AND s.endpoint_id!=?",
                (key, sender["id"]),
            )
        ]
        watched = [key, *(channel_key(sender["project"], parent) for parent in parents_of(to))]
        marks = ",".join("?" * len(watched))
        observers = [
            row["endpoint_id"]
            for row in db.execute(
                f"SELECT DISTINCT s.endpoint_id FROM subscriptions s JOIN endpoints e "
                f"ON e.id=s.endpoint_id WHERE s.channel IN ({marks}) AND e.state!='gone' "
                "AND s.endpoint_id!=?",
                (*watched, sender["id"]),
            )
            if row["endpoint_id"] not in members
        ]
        if not members and not observers:
            raise HubError("NO_RECEIVERS", f"{to} has no subscriber; nothing was stored")
        return list(members), observers, None, to

    def _command_allowed(self, sender: sqlite3.Row, receivers: list[sqlite3.Row]) -> None:
        if not self._settings().get("commands", False):
            raise HubError(
                "NOT_ALLOWED",
                "commands are off; the user turns them on with `wise-engine comm set commands on`",
            )
        for receiver in receivers:
            if receiver["parent_id"] != sender["id"]:
                self._event(receiver["id"], "command_rejected", None, sender=sender["name"])
                self._audit("command_rejected", sender["id"], None, receiver=receiver["name"])
                # The notice and the audit row must survive the error.
                self._keep()
                raise HubError(
                    "NOT_ALLOWED",
                    f"{receiver['name']} is not your child; a command goes from a parent to its "
                    "child only. Send info, context or a request.",
                )

    # ----- delivery --------------------------------------------------------

    def _item(self, delivery: sqlite3.Row, message: sqlite3.Row, with_body: bool) -> dict[str, Any]:
        item: dict[str, Any] = {
            "message_id": message["id"],
            "from": message["sender_name"],
            "type": message["type"],
            "channel": message["target"]
            if message["channel"].startswith(("topic/", "global/", "group/"))
            else "direct",
            "context_id": message["context_id"],
            "attempt": delivery["attempts"],
            "size": message["size"],
            "state": delivery["state"],
        }
        if message["in_reply_to"]:
            item["in_reply_to"] = message["in_reply_to"]
        if message["expects_reply"]:
            item["expects_reply"] = True
        if delivery["observed"]:
            item["observed"] = True
        parts = json.loads(message["parts"])
        if parts:
            item["parts"] = parts
        if with_body and message["body"] is not None:
            item["body"] = message["body"]
        else:
            item["body_omitted"] = True
            if message["body"] is not None:
                item["preview"] = message["body"][:200]
        item["needs"] = self._needs(delivery, message)
        step = need_text(item["needs"], message["id"])
        if step:
            item["next"] = step
        return item

    @staticmethod
    def _needs(delivery: sqlite3.Row, message: sqlite3.Row) -> str:
        if delivery["observed"]:
            return "nothing; observed copy, do not act on it"
        if message["type"] == "command":
            return "claim before you work, then ack or reply"
        if message["expects_reply"]:
            return "reply"
        return "ack" if message["ack_mode"] == "processed" else "nothing"

    def fetch(
        self,
        endpoint_id: str,
        *,
        limit: int = 20,
        budget: int = TOOL_BUDGET,
        include_open: bool = False,
        message_id: str | None = None,
        peek: bool = False,
        receipt: bool = False,
    ) -> dict[str, Any]:
        """Hand stored messages to the harness and record `delivered` in the same transaction.

        A hook budget limits the rendered text. What does not fit waits for the next call.
        With `receipt`, the result names what the client must confirm with `received`. Until
        then nothing closes, and a message that the client never got comes again.
        """
        now = self.clock.now()
        hook = budget <= HOOK_BUDGET and not message_id
        with self._tx() as db:
            self._endpoint(endpoint_id)
            params: list[Any] = [endpoint_id]
            if message_id:
                # One message by id, in any state: a session can read a message again.
                query = (
                    "SELECT * FROM deliveries WHERE receiver_id=? AND message_id=? "
                    "ORDER BY id DESC LIMIT 1"
                )
                params.append(message_id)
            else:
                states = OPEN_STATES if include_open else ("stored",)
                marks = ",".join("?" * len(states))
                query = (
                    f"SELECT * FROM deliveries WHERE receiver_id=? AND state IN ({marks}) "
                    "ORDER BY observed, id LIMIT ?"
                )
                params += [*states, max(1, min(int(limit), 100))]
            items: list[dict[str, Any]] = []
            confirm: dict[str, list[int]] = {"deliveries": [], "events": []}
            # The intro line, with room for the count and for the longest name.
            base = len(INTRO) + 40 if hook else 0
            spent = base
            for delivery in db.execute(query, params).fetchall():
                message = db.execute(
                    "SELECT * FROM messages WHERE id=?", (delivery["message_id"],)
                ).fetchone()
                closes = bool(delivery["observed"]) or message["ack_mode"] == "delivered"
                # A message that closes at delivery comes again only when nobody got it.
                repeat = delivery["attempts"] > 0 and delivery["state"] == "stored" and not closes
                fits = spent + message["size"] <= budget
                with_body = (fits and not (repeat and budget <= HOOK_BUDGET)) or bool(message_id)
                if delivery["observed"] and budget <= HOOK_BUDGET:
                    with_body = False
                drop_parts = False
                if hook:
                    size = self._rendered(delivery, message, with_body)
                    if with_body and base + size > budget:
                        # No hook call can show this body. Give the header.
                        with_body = False
                        size = self._rendered(delivery, message, False)
                    if base + size > budget:
                        # A long file list must not block the queue. A read by id shows it.
                        with_body, drop_parts = False, True
                        size = self._rendered(delivery, message, False, True)
                    if items and spent + size > budget:
                        break
                    spent += size
                elif with_body:
                    spent += message["size"]
                if delivery["state"] == "stored" and not peek:
                    delivery = self._mark_delivered(delivery, message, with_body, now, receipt)
                elif (
                    with_body
                    and delivery["state"] == "delivered"
                    and message["ack_mode"] == "delivered"
                    and not peek
                    and not receipt
                ):
                    self._close_delivery(delivery, "processed", "read", None)
                    delivery = db.execute(
                        "SELECT * FROM deliveries WHERE id=?", (delivery["id"],)
                    ).fetchone()
                if (
                    receipt
                    and closes
                    and (with_body or delivery["observed"])
                    and delivery["state"] == "delivered"
                ):
                    confirm["deliveries"].append(delivery["id"])
                item = self._item(delivery, message, with_body)
                if drop_parts:
                    item.pop("parts", None)
                if delivery["state"] == "claimed":
                    item["claim_epoch"] = delivery["claim_epoch"]
                items.append(item)
            events = []
            if not message_id:
                for event in db.execute(
                    "SELECT * FROM events WHERE endpoint_id=? AND seen_at IS NULL ORDER BY id "
                    "LIMIT 50",
                    (endpoint_id,),
                ).fetchall():
                    entry = {
                        "kind": event["kind"],
                        "message_id": event["message_id"],
                        **json.loads(event["detail"]),
                    }
                    if hook:
                        spent += len(render_event(entry, "0" * 8)) + 1
                        if spent > budget:
                            break
                    events.append(entry)
                    if receipt:
                        confirm["events"].append(event["id"])
                    elif not peek:
                        db.execute("UPDATE events SET seen_at=? WHERE id=?", (now, event["id"]))
            result: dict[str, Any] = {"messages": items, "events": events}
            if confirm["deliveries"] or confirm["events"]:
                result["receipt"] = confirm
            return result

    def received(self, endpoint_id: str, deliveries: Any, events: Any) -> dict[str, Any]:
        """The client has the result of a `fetch` with `receipt`. Close what closes at delivery."""
        for ids in (deliveries, events):
            if not isinstance(ids, list) or not all(type(item) is int for item in ids):
                raise HubError("BAD_RECEIPT", "a receipt has two lists of numbers")
        closed = 0
        with self._tx() as db:
            for delivery_id in deliveries[:100]:
                row = db.execute(
                    "SELECT d.* FROM deliveries d JOIN messages m ON m.id=d.message_id "
                    "WHERE d.id=? AND d.receiver_id=? AND d.state='delivered' "
                    "AND (d.observed=1 OR m.ack_mode='delivered')",
                    (delivery_id, endpoint_id),
                ).fetchone()
                if row is not None:
                    self._close_delivery(row, "processed", "delivered", None)
                    closed += 1
            for event_id in events[:100]:
                db.execute(
                    "UPDATE events SET seen_at=? WHERE id=? AND endpoint_id=? AND seen_at IS NULL",
                    (self.clock.now(), event_id, endpoint_id),
                )
        return {"closed": closed}

    def _rendered(
        self,
        delivery: sqlite3.Row,
        message: sqlite3.Row,
        with_body: bool,
        drop_parts: bool = False,
    ) -> int:
        """The length of one message in the text of a hook, with its line end."""
        item = self._item(delivery, message, with_body)
        if drop_parts:
            item.pop("parts", None)
        return len(render_item(item, "0" * 8)) + 1

    def _mark_delivered(
        self,
        delivery: sqlite3.Row,
        message: sqlite3.Row,
        with_body: bool,
        now: float,
        receipt: bool = False,
    ) -> sqlite3.Row:
        closes = bool(delivery["observed"]) or (message["ack_mode"] == "delivered" and with_body)
        self.db.execute(
            "UPDATE deliveries SET state='delivered', attempts=attempts+1, delivered_at=?, "
            "ack_deadline=? WHERE id=?",
            (
                now,
                now + (RECEIPT_WAIT_S if receipt and closes else message["ack_wait_s"]),
                delivery["id"],
            ),
        )
        row = self.db.execute("SELECT * FROM deliveries WHERE id=?", (delivery["id"],)).fetchone()
        self._audit(
            "deliver",
            delivery["receiver_id"],
            message["id"],
            attempt=row["attempts"],
            **({"observed": True} if delivery["observed"] else {}),
        )
        if closes and not receipt:
            self._close_delivery(row, "processed", "delivered", None)
            row = self.db.execute(
                "SELECT * FROM deliveries WHERE id=?", (delivery["id"],)
            ).fetchone()
        return row  # type: ignore[no-any-return]

    def _close_delivery(
        self, delivery: sqlite3.Row | None, state: str, reason: str, note: str | None
    ) -> None:
        if delivery is None or delivery["state"] in FINAL_STATES:
            return
        now = self.clock.now()
        self.db.execute(
            "UPDATE deliveries SET state=?, reason=?, note=?, closed_at=?, ack_deadline=NULL, "
            "claim_expires=NULL WHERE id=?",
            (state, reason, (note or "")[:500] or None, now, delivery["id"]),
        )
        message = self.db.execute(
            "SELECT * FROM messages WHERE id=?", (delivery["message_id"],)
        ).fetchone()
        if state != "reassigned" and not delivery["observed"]:
            receiver = self.db.execute(
                "SELECT name FROM endpoints WHERE id=?", (delivery["receiver_id"],)
            ).fetchone()
            name = receiver["name"] if receiver else None
            if state in ("dead", "undeliverable") or (
                state == "processed" and message["ack_mode"] == "processed" and reason != "replied"
            ):
                self._event(
                    message["sender_id"],
                    state,
                    message["id"],
                    receiver=name,
                    reason=reason,
                    **({"note": note[:500]} if note else {}),
                )
        open_left = self.db.execute(
            "SELECT COUNT(*) FROM deliveries WHERE message_id=? AND state IN "
            "('stored','delivered','claimed')",
            (delivery["message_id"],),
        ).fetchone()[0]
        if not delivery["observed"] and reason != "delivered":
            self._audit(state, delivery["receiver_id"], delivery["message_id"], reason=reason)
        if open_left == 0:
            self.db.execute(
                "UPDATE messages SET closed_at=? WHERE id=? AND closed_at IS NULL",
                (now, delivery["message_id"]),
            )
        if state in ("dead", "undeliverable") and not delivery["observed"]:
            answer_left = self.db.execute(
                "SELECT COUNT(*) FROM deliveries WHERE message_id=? AND observed=0 AND state IN "
                "('stored','delivered','claimed')",
                (delivery["message_id"],),
            ).fetchone()[0]
            if answer_left == 0:
                # No receiver can answer any more. The request does not wait for its deadline.
                # An observer has a copy, but an observer cannot reply.
                self.db.execute(
                    "UPDATE messages SET request_state='failed' WHERE id=? AND "
                    "request_state='open'",
                    (delivery["message_id"],),
                )

    def _delivery(self, endpoint_id: str, message_id: str) -> tuple[sqlite3.Row, sqlite3.Row]:
        delivery = self.db.execute(
            "SELECT * FROM deliveries WHERE message_id=? AND receiver_id=? ORDER BY id DESC LIMIT 1",
            (message_id, endpoint_id),
        ).fetchone()
        message = self.db.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()
        if delivery is None or message is None:
            raise HubError("UNKNOWN_MESSAGE", "you did not receive a message with this id")
        if delivery["observed"]:
            raise HubError("OBSERVED_ONLY", "this is an observed copy; you cannot claim or ack it")
        return delivery, message

    def claim(self, endpoint_id: str, message_id: str) -> dict[str, Any]:
        """Take a command before work starts. One live claim exists for a command."""
        now = self.clock.now()
        with self._tx() as db:
            self._endpoint(endpoint_id)
            delivery, message = self._delivery(endpoint_id, message_id)
            if delivery["state"] == "claimed":
                return {"claimed": True, "epoch": delivery["claim_epoch"], "already": True}
            if delivery["state"] in FINAL_STATES:
                raise HubError(
                    "SUPERSEDED" if delivery["state"] == "reassigned" else "CLOSED",
                    f"this delivery is {delivery['state']}; do not do the work",
                )
            if message["type"] == "command" and not self._settings().get("commands", False):
                # The user turned commands off after the parent sent this one.
                self._close_delivery(delivery, "dead", "commands_off", None)
                self._keep()
                raise HubError(
                    "NOT_ALLOWED",
                    "commands are off now; the hub closed this command; do not do the work",
                )
            db.execute(
                "UPDATE deliveries SET state='claimed', claim_epoch=claim_epoch+1, "
                "claim_started=?, claim_expires=?, ack_deadline=NULL, "
                "attempts=MAX(attempts,1), delivered_at=COALESCE(delivered_at,?) WHERE id=?",
                (now, now + CLAIM_LEASE_S, now, delivery["id"]),
            )
            self._audit("claim", endpoint_id, message_id)
            return {"claimed": True, "epoch": delivery["claim_epoch"] + 1, "type": message["type"]}

    def ack(
        self,
        endpoint_id: str,
        message_id: str,
        *,
        status: str = "ok",
        note: str | None = None,
        epoch: int | None = None,
    ) -> dict[str, Any]:
        """Tell the hub that the session processed a message, or that it failed."""
        if status not in ("ok", "failed"):
            raise HubError("BAD_STATUS", "status is ok or failed")
        with self._tx():
            self._endpoint(endpoint_id)
            delivery, message = self._delivery(endpoint_id, message_id)
            if delivery["state"] == "processed":
                return {"state": "processed", "already": True}
            if delivery["state"] in ("reassigned", "dead", "undeliverable"):
                raise HubError(
                    "SUPERSEDED", f"this delivery is {delivery['state']}; the ack has no effect"
                )
            if message["type"] == "command":
                if delivery["state"] != "claimed":
                    raise HubError(
                        "SUPERSEDED" if delivery["claim_epoch"] else "NOT_CLAIMED",
                        "your claim ended; the hub can give the command to a session again"
                        if delivery["claim_epoch"]
                        else "claim a command before you ack it",
                    )
                if epoch is not None and epoch != delivery["claim_epoch"]:
                    raise HubError("SUPERSEDED", "a newer claim owns this command")
            if status == "failed":
                self._close_delivery(delivery, "dead", "failed", note)
                return {"state": "dead"}
            self._close_delivery(delivery, "processed", "acked", note)
            return {"state": "processed"}

    def pending(self, endpoint_id: str) -> dict[str, Any]:
        """What the session still owes: open deliveries that need an ack or a reply."""
        self._endpoint(endpoint_id)
        rows = self.db.execute(
            "SELECT d.state, d.message_id, m.sender_name, m.type, m.expects_reply FROM deliveries d "
            "JOIN messages m ON m.id=d.message_id WHERE d.receiver_id=? AND d.observed=0 "
            "AND d.state IN ('delivered','claimed') AND m.ack_mode='processed' ORDER BY d.id",
            (endpoint_id,),
        ).fetchall()
        stored = self.db.execute(
            "SELECT COUNT(*) FROM deliveries WHERE receiver_id=? AND state='stored' AND observed=0",
            (endpoint_id,),
        ).fetchone()[0]
        return {
            "owed": [
                {
                    "message_id": row["message_id"],
                    "from": row["sender_name"],
                    "type": row["type"],
                    "state": row["state"],
                    "needs": "reply" if row["expects_reply"] else "ack",
                }
                for row in rows
            ],
            "stored": stored,
            "blocks": self._blocks.get(endpoint_id, 0),
        }

    def count_block(self, endpoint_id: str) -> bool:
        """Count one Stop block of this turn. Return False when the limit is used."""
        used = self._blocks.get(endpoint_id, 0)
        if used >= STOP_BLOCKS:
            return False
        self._blocks[endpoint_id] = used + 1
        return True

    def wake_due(self, endpoint_id: str) -> bool:
        """True when an idle session has a stored message that is not an observed copy."""
        row = self.db.execute(
            "SELECT 1 FROM deliveries WHERE receiver_id=? AND state='stored' AND observed=0 LIMIT 1",
            (endpoint_id,),
        ).fetchone()
        if row is None:
            row = self.db.execute(
                "SELECT 1 FROM events WHERE endpoint_id=? AND seen_at IS NULL LIMIT 1",
                (endpoint_id,),
            ).fetchone()
        return row is not None and not self._busy.get(endpoint_id, False)

    # ----- status ----------------------------------------------------------

    def _status(self, message_id: str, observed_rows: bool = False) -> dict[str, Any]:
        message = self.db.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()
        if message is None:
            raise HubError("UNKNOWN_MESSAGE", "no message has this id")
        receivers = []
        observed: list[dict[str, Any]] = []
        observers = 0
        for delivery in self.db.execute(
            "SELECT d.*, e.name AS receiver_name FROM deliveries d LEFT JOIN endpoints e "
            "ON e.id=d.receiver_id WHERE d.message_id=? ORDER BY d.id",
            (message_id,),
        ):
            if delivery["observed"]:
                observers += 1
                observed.append({"name": delivery["receiver_name"], "state": delivery["state"]})
                continue
            entry: dict[str, Any] = {
                "name": delivery["receiver_name"],
                "state": delivery["state"],
                "attempts": delivery["attempts"],
            }
            if delivery["receiver_id"] is None:
                entry["waits_for"] = "a healthy group member"
            else:
                target = self.db.execute(
                    "SELECT * FROM endpoints WHERE id=?", (delivery["receiver_id"],)
                ).fetchone()
                if target is not None:
                    entry["presence"] = self.presence(target)
            if delivery["reason"]:
                entry["reason"] = delivery["reason"]
            if delivery["note"]:
                entry["note"] = delivery["note"]
            receivers.append(entry)
        result: dict[str, Any] = {
            "message_id": message_id,
            "context_id": message["context_id"],
            "type": message["type"],
            "to": message["target"],
            "stored": True,
            "receivers": receivers,
        }
        if observers:
            result["observers"] = observers
            if observed_rows:
                result["observed"] = observed
        if message["expects_reply"]:
            result["request"] = message["request_state"]
            reply = self.db.execute(
                "SELECT id FROM messages WHERE in_reply_to=? ORDER BY created_at LIMIT 1",
                (message_id,),
            ).fetchone()
            if reply is not None:
                result["reply_id"] = reply["id"]
        return result

    def status(self, endpoint_id: str | None, message_id: str) -> dict[str, Any]:
        result = self._status(message_id)
        if endpoint_id is not None:
            message = self.db.execute(
                "SELECT sender_id FROM messages WHERE id=?", (message_id,)
            ).fetchone()
            involved = (
                message["sender_id"] == endpoint_id
                or self.db.execute(
                    "SELECT 1 FROM deliveries WHERE message_id=? AND receiver_id=?",
                    (message_id, endpoint_id),
                ).fetchone()
            )
            if not involved:
                raise HubError("UNKNOWN_MESSAGE", "no message of yours has this id")
        return result

    def reply_for(
        self, endpoint_id: str, message_id: str, receipt: bool = False
    ) -> dict[str, Any] | None:
        """Return a `fetch` result with the first reply to a request of this endpoint."""
        row = self.db.execute(
            "SELECT m.id FROM messages m JOIN deliveries d ON d.message_id=m.id "
            "WHERE m.in_reply_to=? AND d.receiver_id=? ORDER BY m.created_at LIMIT 1",
            (message_id, endpoint_id),
        ).fetchone()
        if row is None:
            return None
        found = self.fetch(endpoint_id, message_id=row["id"], receipt=receipt)
        return found if found["messages"] else None

    def delivery_mark(self) -> int:
        """The newest delivery id. A wait uses it to see what arrives later."""
        row = self.db.execute("SELECT COALESCE(MAX(id), 0) AS mark FROM deliveries").fetchone()
        return int(row["mark"])

    def arrived_after(
        self, endpoint_id: str, mark: int, request_id: str, owed: bool = False
    ) -> bool:
        """True when an unread request or command arrived after `mark`.

        Its sender can be in a wait for this session. A plain message does not count: it
        needs no answer. With `owed`, a request or command from before the mark counts too.
        """
        row = self.db.execute(
            "SELECT 1 FROM deliveries d JOIN messages m ON m.id=d.message_id "
            "WHERE d.receiver_id=? AND d.observed=0 AND d.state='stored' "
            "AND (m.expects_reply=1 OR m.type='command') AND (d.id>? OR ?) "
            "AND (m.in_reply_to IS NULL OR m.in_reply_to!=?) LIMIT 1",
            (endpoint_id, mark, 1 if owed else 0, request_id),
        ).fetchone()
        return row is not None

    def request_state(self, message_id: str) -> str | None:
        row = self.db.execute(
            "SELECT request_state FROM messages WHERE id=?", (message_id,)
        ).fetchone()
        return row["request_state"] if row else None

    def trace(self, message_id: str) -> dict[str, Any]:
        result = self._status(message_id, observed_rows=True)
        result["audit"] = [
            {"at": row["at"], "kind": row["kind"], **json.loads(row["detail"])}
            for row in self.db.execute(
                "SELECT * FROM audit WHERE message_id=? ORDER BY id", (message_id,)
            )
        ]
        return result

    def health(self) -> dict[str, Any]:
        counts = {
            row["state"]: row["n"]
            for row in self.db.execute("SELECT state, COUNT(*) AS n FROM deliveries GROUP BY state")
        }
        endpoints = self.db.execute(
            "SELECT * FROM endpoints WHERE state!='gone' ORDER BY joined_at"
        ).fetchall()
        presence: dict[str, int] = {}
        for row in endpoints:
            state = self.presence(row)
            presence[state] = presence.get(state, 0) + 1
        result: dict[str, Any] = {
            "instance_id": self.instance_id,
            "store": self.db_path,
            "started_at": self.started_at,
            "endpoints": presence,
            "deliveries": counts,
            "settings": {
                key: value for key, value in self._settings().items() if key != "global_allow"
            },
        }
        if self.reset_at is not None:
            result["store_reset"] = self.reset_reason
        return result

    def overview(self) -> dict[str, Any]:
        """Every endpoint and the open deliveries, for the user's `comm status`."""
        rows = self.db.execute(
            "SELECT * FROM endpoints WHERE state!='gone' ORDER BY joined_at"
        ).fetchall()
        endpoints = []
        for row in rows:
            entry = self._describe(row, full=True)
            entry.pop("endpoint_id", None)
            entry["open"] = self.db.execute(
                "SELECT COUNT(*) FROM deliveries WHERE receiver_id=? AND observed=0 "
                "AND state IN ('stored','delivered','claimed')",
                (row["id"],),
            ).fetchone()[0]
            endpoints.append(entry)
        dead = [
            {
                "message_id": row["message_id"],
                "state": row["state"],
                "reason": row["reason"],
                "from": row["sender_name"],
                "to": row["target"],
            }
            for row in self.db.execute(
                "SELECT d.message_id, d.state, d.reason, m.sender_name, m.target FROM deliveries d "
                "JOIN messages m ON m.id=d.message_id WHERE d.state IN ('dead','undeliverable') "
                "ORDER BY d.id DESC LIMIT 20"
            )
        ]
        return {"hub": self.health(), "endpoints": endpoints, "dead_letters": dead}

    def log_rows(self, after: int = 0, limit: int = 100) -> list[dict[str, Any]]:
        return [
            {
                "id": row["id"],
                "at": row["at"],
                "kind": row["kind"],
                "endpoint": row["name"],
                "message_id": row["message_id"],
                **json.loads(row["detail"]),
            }
            for row in self.db.execute(
                "SELECT a.*, e.name FROM audit a LEFT JOIN endpoints e ON e.id=a.endpoint_id "
                "WHERE a.id>? ORDER BY a.id LIMIT ?",
                (after, limit),
            )
        ]

    def purge(self) -> dict[str, Any]:
        with self._tx() as db:
            cursor = db.execute("UPDATE messages SET body=NULL WHERE body IS NOT NULL")
            self._audit("purge", None, None, bodies=cursor.rowcount)
            result: dict[str, Any] = {"bodies_deleted": cursor.rowcount}
        # A copy of the store can still hold the bodies: the backup, the files of a damaged
        # store, the write-ahead log and the free pages. Remove or replace each one.
        directory, stem = Path(self.db_path).parent, Path(self.db_path).name
        for name in (".bak", ".bak.tmp"):
            Path(self.db_path + name).unlink(missing_ok=True)
        copies = 0
        for old in directory.glob(f"{stem}.damaged-*"):
            old.unlink(missing_ok=True)
            copies += 1
        try:
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self.db.execute("VACUUM")
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error as error:
            self.log(f"hub: purge could not compact the store: {error}")
            result["warning"] = f"the store file can still hold old pages ({error})"
        self._last_backup = self.clock.now()
        if not self.backup():
            result["backup_warning"] = "there is no backup now: the new one failed; see hubd.log"
        result["old_copies_deleted"] = copies
        return result

    # ----- timers ----------------------------------------------------------

    def tick(self) -> None:
        """Run every timer one time. The server calls this once per second."""
        now = self.clock.now()
        with self._tx():
            self._tick_wall = now
            self._expire_acks(now)
            self._expire_claims(now)
            self._assign_groups()
            self._expire_ttl(now)
            self._expire_requests(now)
            self._expire_endpoints(now)
            if now - self._last_meta >= 5.0:
                self._last_meta = now
                self._write_meta("last_tick", str(now))
            if now - self._last_retention >= 600.0:
                self._last_retention = now
                self._retention(now)
        if now - self._last_backup >= 3600.0:
            self._last_backup = now
            self.backup()

    def _expire_acks(self, now: float) -> None:
        for delivery in self.db.execute(
            "SELECT * FROM deliveries WHERE state='delivered' AND ack_deadline IS NOT NULL "
            "AND ack_deadline<=?",
            (now,),
        ).fetchall():
            self._retry(delivery, "ack_timeout")

    def _expire_claims(self, now: float) -> None:
        for delivery in self.db.execute(
            "SELECT * FROM deliveries WHERE state='claimed' AND claim_expires<=?", (now,)
        ).fetchall():
            self._retry(delivery, "claim_expired")

    def _retry(self, delivery: sqlite3.Row, reason: str) -> None:
        """An attempt ended with no ack. Give the message again, or close it as dead."""
        if delivery["attempts"] >= MAX_ATTEMPTS:
            self._close_delivery(delivery, "dead", reason, None)
            return
        if delivery["group_channel"]:
            sender = self.db.execute(
                "SELECT sender_id FROM messages WHERE id=?", (delivery["message_id"],)
            ).fetchone()
            skip = {delivery["receiver_id"], sender["sender_id"] if sender else None} - {None}
            successor = self._pick_member(delivery["group_channel"], skip)
            if successor is not None:
                # Store the successor first: the message stays open while a delivery is open.
                self.db.execute(
                    "INSERT INTO deliveries (message_id,receiver_id,group_channel,observed,state,"
                    "attempts,claim_epoch,replied,created_at) VALUES (?,?,?,0,'stored',?,?,0,?)",
                    (
                        delivery["message_id"],
                        successor,
                        delivery["group_channel"],
                        delivery["attempts"],
                        delivery["claim_epoch"],
                        self.clock.now(),
                    ),
                )
                self._close_delivery(delivery, "reassigned", reason, None)
                self._changed.add(successor)
                return
        self.db.execute(
            "UPDATE deliveries SET state='stored', ack_deadline=NULL, claim_expires=NULL, "
            "claim_started=NULL WHERE id=?",
            (delivery["id"],),
        )
        if delivery["receiver_id"]:
            self._changed.add(delivery["receiver_id"])

    def _assign_groups(self) -> None:
        for delivery in self.db.execute(
            "SELECT * FROM deliveries WHERE state='stored' AND receiver_id IS NULL "
            "AND group_channel IS NOT NULL"
        ).fetchall():
            message = self.db.execute(
                "SELECT sender_id FROM messages WHERE id=?", (delivery["message_id"],)
            ).fetchone()
            member = self._pick_member(delivery["group_channel"], {message["sender_id"]})
            if member is not None:
                self.db.execute(
                    "UPDATE deliveries SET receiver_id=? WHERE id=?", (member, delivery["id"])
                )
                self._changed.add(member)

    def _expire_ttl(self, now: float) -> None:
        for delivery in self.db.execute(
            "SELECT d.* FROM deliveries d JOIN messages m ON m.id=d.message_id "
            "WHERE d.state='stored' AND m.ttl_at<=?",
            (now,),
        ).fetchall():
            healthy = False
            if delivery["receiver_id"]:
                row = self.db.execute(
                    "SELECT * FROM endpoints WHERE id=?", (delivery["receiver_id"],)
                ).fetchone()
                healthy = row is not None and self._healthy(row)
            self._close_delivery(
                delivery, "dead", "ttl" if healthy else "receiver_not_healthy", None
            )

    def _expire_requests(self, now: float) -> None:
        for message in self.db.execute(
            "SELECT * FROM messages WHERE request_state='open' AND reply_deadline<=?", (now,)
        ).fetchall():
            self.db.execute(
                "UPDATE messages SET request_state='timeout' WHERE id=?", (message["id"],)
            )
            self._event(
                message["sender_id"], "request_timeout", message["id"], to=message["target"]
            )

    def _expire_endpoints(self, now: float) -> None:
        quiet = now < self._quiet_until
        if not quiet and self._process_alive and now - self._last_anchor_check >= 10.0:
            self._last_anchor_check = now
            for row in self.db.execute(
                "SELECT * FROM endpoints WHERE state='live' AND anchor_pid IS NOT NULL"
            ).fetchall():
                if now - row["joined_at"] < NEW_SESSION_GRACE_S:
                    continue
                if not self._process_alive(row["anchor_pid"], row["anchor_start"]):
                    self._tombstone(row, "harness process ended")
        for row in self.db.execute(
            "SELECT * FROM endpoints WHERE state='tombstone' AND tombstone_at<=?", (now,)
        ).fetchall():
            self._make_gone(row, row["gone_reason"] or "session ended")
        if quiet:
            return
        for row in self.db.execute(
            "SELECT * FROM endpoints WHERE state='live' AND last_seen<=?",
            (now - UNREACHABLE_GONE_S,),
        ).fetchall():
            if self._lease.get(row["id"], 0.0) < now:
                self._make_gone(
                    row, "never joined" if row["role"] == "expected" else "unreachable for 24 h"
                )

    def _make_gone(self, row: sqlite3.Row, reason: str) -> None:
        now = self.clock.now()
        db = self.db
        db.execute(
            "UPDATE endpoints SET state='gone', gone_at=?, gone_reason=? WHERE id=?",
            (now, reason, row["id"]),
        )
        db.execute("DELETE FROM subscriptions WHERE endpoint_id=?", (row["id"],))
        for delivery in db.execute(
            "SELECT * FROM deliveries WHERE receiver_id=? AND state IN ('stored','delivered','claimed')",
            (row["id"],),
        ).fetchall():
            if delivery["group_channel"]:
                self._retry(delivery, "receiver_gone")
                current = db.execute(
                    "SELECT state FROM deliveries WHERE id=?", (delivery["id"],)
                ).fetchone()
                if current["state"] == "stored":
                    db.execute(
                        "UPDATE deliveries SET receiver_id=NULL WHERE id=?", (delivery["id"],)
                    )
            else:
                self._close_delivery(delivery, "undeliverable", "receiver_gone", None)
        if row["parent_id"] and row["role"] != "expected":
            self._event(row["parent_id"], "child_gone", None, child=row["name"], reason=reason)
        for key in (self._lease, self._activity, self._busy, self._blocks, self._seen_write):
            key.pop(row["id"], None)
        self._audit("gone", row["id"], None, reason=reason)
        self._gone.append(row["id"])

    def _retention(self, now: float) -> None:
        db = self.db
        db.execute(
            "UPDATE messages SET body=NULL WHERE body IS NOT NULL AND closed_at IS NOT NULL "
            "AND closed_at<=?",
            (now - BODY_KEEP_S,),
        )
        old = now - RECORD_KEEP_S
        db.execute(
            "DELETE FROM deliveries WHERE message_id IN (SELECT id FROM messages "
            "WHERE closed_at IS NOT NULL AND closed_at<=?)",
            (old,),
        )
        db.execute("DELETE FROM messages WHERE closed_at IS NOT NULL AND closed_at<=?", (old,))
        db.execute("DELETE FROM events WHERE created_at<=?", (old,))
        db.execute("DELETE FROM audit WHERE at<=?", (old,))
        db.execute("DELETE FROM endpoints WHERE state='gone' AND gone_at<=?", (old,))
        db.execute("DELETE FROM tokens WHERE created_at<=?", (old,))

    def backup(self) -> bool:
        target = self.db_path + ".bak"
        temporary = target + ".tmp"
        try:
            copy = sqlite3.connect(temporary)
            try:
                self.db.backup(copy)
            finally:
                copy.close()
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
        except (sqlite3.Error, OSError) as error:
            self.log(f"hub: backup failed: {error}")
            try:
                # A part of a copy can hold bodies that a later purge must not miss.
                Path(temporary).unlink(missing_ok=True)
            except OSError:
                pass
            return False
        return True
