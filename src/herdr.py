#!/usr/bin/env python3
"""Minimal socket client for the herdr API.

The CLI covers most of what we need, but layout.export / layout.set_split_ratio
have no CLI entry point, so lossless ratio work has to go over the socket.
"""

from contextlib import contextmanager
import errno
import fcntl
import json
import os
import re
import socket
import sys

SOCKET_PATH = os.environ.get("HERDR_SOCKET_PATH", os.path.expanduser("~/.config/herdr/herdr.sock"))
DEFAULT_TIMEOUT = 5.0
_HELD_LOCKS = set()


class HerdrError(RuntimeError):
    """API error returned by the herdr server with its structured code."""

    def __init__(self, code, message):
        super(HerdrError, self).__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def call(method, timeout=DEFAULT_TIMEOUT, **params):
    """Send one request, return its result. Raises HerdrError on an API error."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(SOCKET_PATH)
            payload = json.dumps({"id": method, "method": method, "params": params}).encode() + b"\n"
            sock.sendall(payload)
            buf = b""
            while b"\n" not in buf:
                chunk = sock.recv(65536)
                if not chunk:
                    raise RuntimeError("herdr closed the socket before replying to %s" % method)
                buf += chunk
    except socket.timeout:
        raise RuntimeError("herdr timed out waiting for %s after %.1fs" % (method, timeout))
    reply = json.loads(buf.split(b"\n", 1)[0])
    if "error" in reply:
        raise HerdrError(reply["error"]["code"], reply["error"]["message"])
    return reply["result"]


def export(tab_id=None, pane_id=None):
    """Return the BSP tree for a tab (defaults to the focused one)."""
    params = {}
    if tab_id is not None:
        params["tab_id"] = tab_id
    if pane_id is not None:
        params["pane_id"] = pane_id
    return call("layout.export", **params)


def set_split_ratio(path, ratio, tab_id=None, pane_id=None):
    """Move one split's ratio. Metadata only: no pane is moved, no process dies."""
    params = {"path": path, "ratio": ratio}
    if tab_id is not None:
        params["tab_id"] = tab_id
    if pane_id is not None:
        params["pane_id"] = pane_id
    return call("layout.set_split_ratio", **params)


def action_context():
    """Return (pane_id, tab_id) injected when invoked as a herdr plugin action.

    Direct CLI runs and live tests omit HERDR_PLUGIN_ACTION_ID, so they continue
    to follow the session's focused pane instead of inheriting a caller shell's
    HERDR_PANE_ID.
    """
    if not os.environ.get("HERDR_PLUGIN_ACTION_ID"):
        return None, None
    raw = os.environ.get("HERDR_PLUGIN_CONTEXT_JSON")
    ctx = {}
    if raw:
        try:
            ctx = json.loads(raw)
        except ValueError as exc:
            raise RuntimeError("HERDR_PLUGIN_CONTEXT_JSON is not valid JSON: %s" % exc)
        if not isinstance(ctx, dict):
            raise RuntimeError("HERDR_PLUGIN_CONTEXT_JSON must be a JSON object")
    pane_id = ctx.get("focused_pane_id") or os.environ.get("HERDR_PANE_ID") or None
    tab_id = ctx.get("tab_id") or os.environ.get("HERDR_TAB_ID") or None
    return pane_id, tab_id


def target_layout():
    """Export the layout for the action context (or the focused tab).

    Returns (layout, target_pane_id). Rejects mismatched pane/tab context rather
    than silently falling back to another tab.
    """
    pane_id, tab_id = action_context()
    if pane_id:
        layout = export(pane_id=pane_id)["layout"]
        if tab_id and layout["tab_id"] != tab_id:
            raise RuntimeError("pane %s belongs to tab %s, expected %s"
                               % (pane_id, layout["tab_id"], tab_id))
        return layout, pane_id
    if tab_id:
        layout = export(tab_id=tab_id)["layout"]
        return layout, layout["focused_pane_id"]
    layout = export()["layout"]
    return layout, layout["focused_pane_id"]


def _state_dir():
    directory = os.environ.get("HERDR_PLUGIN_STATE_DIR")
    if directory:
        return directory
    xdg = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(xdg, "herdr", "plugins", "herdr-panes")


@contextmanager
def tab_lock(tab_id):
    """Non-blocking per-tab lock so concurrent plugin actions do not race."""
    if tab_id in _HELD_LOCKS:
        yield
        return
    directory = _state_dir()
    os.makedirs(directory, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", tab_id)
    lock_path = os.path.join(directory, "tab-%s.lock" % safe)
    handle = open(lock_path, "a+")
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                raise RuntimeError("another herdr-panes action is already modifying tab %s" % tab_id)
            raise
        _HELD_LOCKS.add(tab_id)
        try:
            yield
        finally:
            _HELD_LOCKS.discard(tab_id)
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


if __name__ == "__main__":
    # ponytail: the live round trip is the check — it exercises connect, framing and parsing
    print(json.dumps(export(sys.argv[1] if len(sys.argv) > 1 else None), indent=2))
