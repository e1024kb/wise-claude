"""Wise Messaging: the hub daemon and the per-session communicator.

Standard library only. `core` holds the rules and has no socket code, so tests
drive it with a fake clock. `server` puts it behind the daemon socket.
"""

from __future__ import annotations

from collections.abc import Mapping

PROTOCOL = 1
HUB_NAME = "hubd"

SESSION_ID_NEEDED = "SESSION_ID_NEEDED"

# A session id that the client took from its host application, not from the harness.
# It identifies the session only while the harness gives no id of its own.
# Each entry: the environment value and the prefix of the id. The first value wins.
HOST_IDS = (("T3CODE_THREAD_ID", "t3:"), ("CURSOR_CONVERSATION_ID", "cursor:"))


def host_session_id(env: Mapping[str, str]) -> str | None:
    """Return the id that the host application gives to this session, when it gives one.

    T3 Code keeps one thread id for a session, also when it starts a new harness process
    for that session. A harness without a session id of its own then keeps its endpoint.
    """
    for key, prefix in HOST_IDS:
        value = str(env.get(key) or "").strip()
        if value and len(value) <= 200 and value.isprintable():
            return prefix + value
    return None


def host_id(session_id: str | None) -> bool:
    return bool(session_id) and str(session_id).startswith(tuple(p for _key, p in HOST_IDS))
