"""4.0.0 (spec B6): the data server's stand-in while its packages are not ready. Standard library only, so any Python 3.8 or newer runs it.

launch.cmd / launch.sh start it instead of exiting when the private environment is not ready (installing, failed, never installed). It
speaks the MCP protocol over stdio (one JSON-RPC message a line), so the connection does not fail and Claude does not cache a failure for
15 minutes, and it serves one tool, `setup_status`: the state, the cause code and its fix, and the last lines of the setup log. When
setup has finished it says to restart Claude to load the map tools.

5.23.0 (TODO, waiting list: the stand-in hands over to the real server without a restart; decision D6 had it report only, in 4.0.0): while it
serves, the stand-in watches the setup (every POLL_S seconds). Once the private environment is ready (the server's packages installed for this
plugin's requirements and importing), it starts the real server from that environment as a child process, repeats the client's own
`initialize` to it (the answer is kept, not passed on: the client already has one) and `notifications/initialized`, sends the client
`notifications/tools/list_changed`, and from then on passes every line both ways unchanged: the client asks tools/list again and gets the
real tools, and calls, roots requests and notifications go straight through. The stand-in announced `tools.listChanged: true` for this.
If the real server cannot start or stops, the stand-in serves setup_status again and says why; a restart of Claude still works as before.
GMAP_STANDIN_HANDOVER=0 turns the handover off (report only, as in 4.0.0).

    <python> standin_server.py [--base ENV_FOLDER]
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import setup_env as se  # noqa: E402

NAME = "geo-spatial-mapping-ogc"
TOOL = {
    "name": "setup_status",
    "description": ("The map plugin's data server is not ready on this computer yet (its Python packages are installing, or the install "
                    "failed). This tool says which, the cause and the one-line fix, and the last lines of the setup log. Tell the person the "
                    "fix in plain words. When setup finishes, the map tools appear in this session by themselves (the tool list changes); "
                    "if they do not, Claude must be restarted to load them."),
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
}
INSTRUCTIONS = ("The map plugin's data server is starting in setup mode: its packages are not ready on this computer, so its map and data tools "
                "are not available yet. Call setup_status to learn why and tell the person the fix; once setup finishes, the map tools replace "
                "this one in the same session (a restart of Claude also loads them). Map building in the session's shell does not need this server.")
POLL_S = 5.0
HANDOVER_ID = "gm-standin-handover"


def version() -> str:
    try:
        return (HERE.parent / ".claude-plugin" / "plugin.json").is_file() and json.loads(
            (HERE.parent / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")).get("version") or "?"
    except (OSError, ValueError):
        return "?"


def handle(msg: dict, base: Path) -> dict | None:
    """The answer to one message, or None for a notification."""
    mid = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}
    if mid is None:
        return None
    if method == "initialize":
        result = {"protocolVersion": params.get("protocolVersion") or "2025-06-18", "capabilities": {"tools": {"listChanged": True}},
                  "serverInfo": {"name": NAME, "version": version() + " (setup)"}, "instructions": INSTRUCTIONS}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [TOOL]}
    elif method == "tools/call":
        if params.get("name") != "setup_status":
            result = {"content": [{"type": "text", "text": json.dumps({"ok": False, "state": "setup", "message":
                      "Only setup_status is available until the data server's packages are installed and Claude is restarted."})}],
                      "isError": True}
        else:
            st = se.status(base, HERE.parent)
            se.server_log(base, f"stand-in setup_status: {st.get('state')} {st.get('cause') or ''}")
            result = {"content": [{"type": "text", "text": json.dumps({"ok": True, **st}, indent=1)}], "isError": False}
    elif method in ("resources/list", "prompts/list"):
        result = {method.split("/")[0]: []}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def env_ready(base: Path, root: Path | None = None, run=subprocess.run) -> bool:
    """True when the real server can start from the private environment: no setup running or failed, the server's set installed for this
    plugin's requirements, and the packages import (status() runs that check)."""
    return se.status(base, root or HERE.parent, run=run).get("state") == "needs_restart"


def spawn_real(base: Path):
    """The real server from the private environment, speaking MCP on its stdin and stdout (stderr goes where the stand-in's goes)."""
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONHOME", "PYTHONPATH")}
    return subprocess.Popen([str(se.venv_python(base)), str(HERE / "ogc_server.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            env=env, text=True, encoding="utf-8", bufsize=1)


class Handover:
    """5.23.0: the stand-in's switch to the real server, and the line pump from it to the client once switched."""

    def __init__(self, base: Path, out, lock: threading.Lock, spawn=None):
        self.base, self.out, self.lock, self.spawn = base, out, lock, spawn or spawn_real
        self.init_params: dict | None = None
        self.initialized = False
        self.child = None
        self.pump: threading.Thread | None = None
        self.failed: str | None = None

    def write(self, obj) -> None:
        with self.lock:
            self.out.write((obj if isinstance(obj, str) else json.dumps(obj)) + "\n")
            self.out.flush()

    def start(self) -> bool:
        """Start the real server and repeat the handshake to it. True when it answered; the client is then told the tool list changed."""
        if self.child is not None or self.init_params is None:
            return self.child is not None
        child = None
        try:
            child = self.spawn(self.base)
            child.stdin.write(json.dumps({"jsonrpc": "2.0", "id": HANDOVER_ID, "method": "initialize", "params": self.init_params}) + "\n")
            child.stdin.flush()
            while True:
                line = child.stdout.readline()
                if not line:
                    raise RuntimeError("the real server closed before it answered initialize")
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("id") == HANDOVER_ID:
                    if "error" in msg:
                        raise RuntimeError(f"the real server refused initialize: {msg['error']}")
                    break
            if self.initialized:
                child.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
                child.stdin.flush()
        except Exception as ex:  # noqa: BLE001 - the stand-in keeps serving setup_status and says why
            self.failed = str(ex)[:300]
            se.server_log(self.base, f"stand-in: handover failed: {self.failed}")
            if child is not None:
                try:
                    child.kill()
                except OSError:
                    pass
            return False
        self.child = child
        self.pump = threading.Thread(target=self._pump, daemon=True)
        self.pump.start()
        se.server_log(self.base, "stand-in: setup finished; handed over to the real server without a restart")
        self.write({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
        return True

    def _pump(self) -> None:
        child = self.child
        for line in child.stdout:
            if line.strip():
                self.write(line.rstrip("\n"))
        if self.child is child:                 # the real server stopped: back to setup_status, and the client asks for the list again
            self.child = None
            self.failed = f"the real server stopped (exit {child.poll()})"
            se.server_log(self.base, f"stand-in: {self.failed}; serving setup_status again")
            self.write({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})

    def forward(self, line: str) -> bool:
        child = self.child
        if child is None:
            return False
        try:
            child.stdin.write(line + "\n")
            child.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def close(self, timeout: float = 10.0) -> None:
        child, self.child = self.child, None
        if child is None:
            return
        try:
            child.stdin.close()
        except OSError:
            pass
        try:
            child.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            child.kill()
        if self.pump is not None:
            self.pump.join(timeout=timeout)


def serve(stdin=None, stdout=None, base: Path | None = None, *, handover: bool | None = None, ready=None, spawn=None, poll_s: float = POLL_S) -> int:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    base = Path(base or se.base_dir())
    if handover is None:
        handover = os.environ.get("GMAP_STANDIN_HANDOVER", "1") != "0"
    ready = ready or (lambda: env_ready(base))
    lock = threading.Lock()
    hv = Handover(base, stdout, lock, spawn)
    stop = threading.Event()
    se.server_log(base, "stand-in server started (the packages are not ready)")

    def watch():
        while not stop.wait(poll_s):
            if hv.child is not None or hv.init_params is None:
                continue
            try:
                if ready():
                    hv.start()
            except Exception as ex:  # noqa: BLE001
                se.server_log(base, f"stand-in: readiness check failed: {str(ex)[:200]}")
    watcher = threading.Thread(target=watch, daemon=True) if handover else None
    if watcher:
        watcher.start()
    try:
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            if hv.forward(line):
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                hv.write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
                continue
            for m in (msg if isinstance(msg, list) else [msg]):
                if not isinstance(m, dict):
                    continue
                if m.get("method") == "initialize":
                    hv.init_params = dict(m.get("params") or {})
                elif m.get("method") == "notifications/initialized":
                    hv.initialized = True
                ans = handle(m, base)
                if ans is not None:
                    if hv.failed and m.get("method") == "tools/call" and (m.get("params") or {}).get("name") == "setup_status":
                        try:
                            body = json.loads(ans["result"]["content"][0]["text"])
                            body["handover"] = {"failed": hv.failed}
                            ans["result"]["content"][0]["text"] = json.dumps(body, indent=1)
                        except (KeyError, ValueError, IndexError):
                            pass
                    hv.write(ans)
    finally:
        stop.set()
        hv.close()
    se.server_log(base, "stand-in server stopped")
    return 0


if __name__ == "__main__":
    a = sys.argv[1:]
    b = a[a.index("--base") + 1] if "--base" in a and a.index("--base") + 1 < len(a) else None
    sys.exit(serve(base=Path(b) if b else None))
