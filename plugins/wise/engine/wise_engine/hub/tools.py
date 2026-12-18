"""The communicator tools that the wise-engine MCP server adds for a session."""

from __future__ import annotations

from typing import Any

_ADDRESS = (
    "session/<name>, @parent, @children, topic/<path>, global/<path> or group/<name>. "
    "A topic or a group belongs to this project. A global channel reaches other projects."
)
_MESSAGE_ID = {"type": "string", "description": "The id of a message that you received."}


def _tool(
    name: str, description: str, properties: dict[str, Any], required: list[str]
) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
            "$schema": "http://json-schema.org/draft-07/schema#",
        },
        "execution": {"taskSupport": "forbidden"},
    }


_SEND = {
    "to": {"type": "string", "description": _ADDRESS},
    "body": {
        "type": "string",
        "description": "The message text. Do not send secrets or personal data.",
    },
    "type": {
        "type": "string",
        "enum": ["info", "context", "command"],
        "default": "info",
        "description": "info: a notice. context: material to use. command: an order, from a "
        "parent to its own child only, and only when the user turned commands on.",
    },
    "context_id": {
        "type": "string",
        "description": "Optional thread id (UUID) of an earlier message.",
    },
    "parts": {
        "type": "array",
        "description": 'Optional file parts: [{"uri": "file:///abs/path"}], inside this project.',
        "items": {"type": "object"},
    },
    "ttl_s": {
        "type": "number",
        "description": "How long the hub keeps an undelivered message. Default 86400.",
    },
    "idempotency_key": {
        "type": "string",
        "description": "Use the same key when you send a message again after an error. The hub "
        "then stores it one time.",
    },
}

COMM_TOOLS: list[dict[str, Any]] = [
    _tool(
        "wise_comm_join",
        "Join Wise messaging or change this session's name. A session joins by itself at its "
        "first communicator call, so call this only to set a readable name or to give the "
        "parent_token that your parent session sent you. Returns your address and presence.",
        {
            "name": {
                "type": "string",
                "description": "A name: [a-z0-9-], 1 to 32 characters, unique.",
            },
            "parent_token": {"type": "string", "description": "The token from wise_comm_invite."},
            "session_id": {"type": "string", "description": "Only when the tool asks for it."},
        },
        [],
    ),
    _tool(
        "wise_comm_invite",
        "Reserve a name for a child session that you start, and get a token for it. Put the "
        "token and the name in the child's brief. The child calls wise_comm_join(parent_token). "
        "You can publish to session/<name> before the child joins; the hub holds the messages.",
        {"name": {"type": "string", "description": "The name for the child session."}},
        ["name"],
    ),
    _tool(
        "wise_comm_peers",
        "List the sessions that you can reach, with presence: idle, busy, unreachable, stalled, "
        "expected. Also shows your own address and subscriptions.",
        {},
        [],
    ),
    _tool(
        "wise_comm_subscribe",
        "Subscribe to a channel. member: you receive each message (in a group, one member "
        "receives each message, in turn). observe: you get a read-only copy and do not act on "
        "it. A subscriber of a channel observes all its subchannels. off: unsubscribe.",
        {
            "channel": {
                "type": "string",
                "description": "topic/<path>, global/<path> or group/<name>.",
            },
            "mode": {"type": "string", "enum": ["member", "observe", "off"], "default": "member"},
        },
        ["channel"],
    ),
    _tool(
        "wise_comm_publish",
        "Send a message. The result is the `stored` receipt with each receiver and its "
        "presence. It does not wait for the receiver. Later receipts (processed, dead, "
        "undeliverable) arrive in your context. If this call fails, call it again with the "
        "same idempotency_key. To answer a message that needs a reply, use wise_comm_reply, "
        "not this tool.",
        {
            **_SEND,
            "ack_mode": {
                "type": "string",
                "enum": ["delivered", "processed"],
                "description": "delivered: closed when the receiver's harness has it (default "
                "for info and context). processed: closed when the receiver acks (default for "
                "command).",
            },
        },
        ["to", "body"],
    ),
    _tool(
        "wise_comm_request",
        "Send a message that needs a reply, and wait for the reply up to wait_s seconds. When "
        "no reply came in that time, the result has reply: null; the reply then arrives in "
        "your context later, or call this tool again with message_id to wait more. The wait "
        "also ends early (interrupted: true) when a request or a command arrives for you: "
        "answer it first.",
        {
            **_SEND,
            "message_id": {
                "type": "string",
                "description": "Wait more for the reply to this request. Send no `to` and no `body` with it.",
            },
            "wait_s": {"type": "number", "default": 30, "minimum": 0, "maximum": 45},
            "request_deadline_s": {
                "type": "number",
                "description": "When the hub reports a timeout. Default 1200.",
            },
        },
        [],
    ),
    _tool(
        "wise_comm_read",
        "Read your messages. With no argument: the new messages and receipts. With message_id: "
        "one message with its full body, also when a hook showed only its header. With "
        "include_open: also messages that you have and did not ack. With wait_s: wait for a new "
        "message (use this between steps in a harness that does not push messages). When a "
        "message has `next`, make that call.",
        {
            "message_id": _MESSAGE_ID,
            "include_open": {"type": "boolean", "default": False},
            "wait_s": {"type": "number", "default": 0, "minimum": 0, "maximum": 45},
            "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
        },
        [],
    ),
    _tool(
        "wise_comm_claim",
        "Claim a command before you do its work. One session holds the claim. If the result is "
        "an error (SUPERSEDED, CLOSED, NOT_ALLOWED), do not do the work. The claim lasts while you stay "
        "active, 4 hours at most.",
        {"message_id": _MESSAGE_ID},
        ["message_id"],
    ),
    _tool(
        "wise_comm_ack",
        "Tell the hub that you processed a message (status ok), or that you cannot (status "
        "failed). The sender gets a receipt with your note. A command needs wise_comm_claim "
        "first.",
        {
            "message_id": _MESSAGE_ID,
            "status": {"type": "string", "enum": ["ok", "failed"], "default": "ok"},
            "note": {"type": "string", "description": "One or two sentences for the sender."},
            "epoch": {"type": "integer", "description": "The epoch from wise_comm_claim."},
        },
        ["message_id"],
    ),
    _tool(
        "wise_comm_reply",
        "Answer a message that needs a reply. This is the only tool that answers a request: "
        "the reply goes to the waiting sender and also acks the message. Do not use "
        "wise_comm_publish for the answer.",
        {
            "message_id": _MESSAGE_ID,
            "body": {"type": "string"},
            "type": {"type": "string", "enum": ["info", "context"], "default": "info"},
            "parts": {"type": "array", "items": {"type": "object"}},
            "idempotency_key": {"type": "string"},
            "epoch": {"type": "integer", "description": "The epoch from wise_comm_claim."},
        },
        ["message_id", "body"],
    ),
    _tool(
        "wise_comm_status",
        "Show the state of a message that you sent or received: each receiver with stored, "
        "delivered, claimed, processed, dead, undeliverable or reassigned.",
        {"message_id": {"type": "string"}},
        ["message_id"],
    ),
    _tool(
        "wise_comm_health",
        "Check the communicator of this session and the hub, and try to restore them. Call it "
        "when a communicator tool fails. The result has `advice`: what to do next.",
        {},
        [],
    ),
]
COMM_TOOL_NAMES = frozenset(tool["name"] for tool in COMM_TOOLS)
