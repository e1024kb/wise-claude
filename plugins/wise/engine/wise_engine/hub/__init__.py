"""Wise Messaging: the hub daemon and the per-session communicator.

Standard library only. `core` holds the rules and has no socket code, so tests
drive it with a fake clock. `server` puts it behind the daemon socket.
"""

from __future__ import annotations

PROTOCOL = 1
HUB_NAME = "hubd"

SESSION_ID_NEEDED = "SESSION_ID_NEEDED"
