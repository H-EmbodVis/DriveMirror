#!/usr/local/bin/python3 -I
"""Blender MCP server of a DriveMirror generation task (stdio transport).

    drivemirror-blender-mcp            serve MCP on stdio (what task.toml registers as the server "blender")
    drivemirror-blender-mcp ensure     start the background Blender session if needed and wait for its add-on port

A background Blender (``blender -b``, no window and no display) runs the Blender MCP add-on, a TCP server on port
9876, from blender_mcp_startup.py; the ``mcp-for-blender`` MCP server bridges that add-on to the agent over stdio.
The container entry point starts the session when the container starts and the task healthcheck waits for it, so
the MCP handshake is fast even for agents with a short MCP start-up timeout.

Codex starts stdio MCP servers with a cleared environment, so everything the session needs is set here. Only the
MCP Blender gets an EGL vendor back, Mesa's software one (so viewport drawing and GPU-module calls work); the
agent's own headless builds keep running without a GPU (OpenGL/EGL) context and render with Cycles, as the prompt
says.
stdout carries only the MCP JSON-RPC stream; every message of this launcher goes to stderr.
"""

import fcntl
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

STARTUP = Path(os.environ.get("DRIVEMIRROR_MCP_STARTUP", "/opt/drivemirror/mcp/blender_mcp_startup.py"))
BLENDER = os.environ.get("BLENDER_BIN", "/opt/blender/blender")
SERVER = os.environ.get("DRIVEMIRROR_MCP_COMMAND", "/opt/drivemirror-mcp/bin/mcp-for-blender")
HOST = "127.0.0.1"
PORT = int(os.environ.get("BLENDER_PORT", "9876"))
WAIT_SECONDS = float(os.environ.get("DRIVEMIRROR_MCP_STARTUP_TIMEOUT", "120"))
LOG = Path(os.environ.get("DRIVEMIRROR_MCP_LOG", "/logs/artifacts/blender_mcp.log"))
LOCK = Path("/tmp/drivemirror-blender-mcp.lock")
WORKDIR = os.environ.get("DRIVEMIRROR_MCP_WORKDIR", "/workspace")
MESA_EGL_VENDOR = "/usr/share/glvnd/egl_vendor.d/50_mesa.json"


def log(message: str) -> None:
    print(f"[blender-mcp] {message}", file=sys.stderr, flush=True)


def session_env() -> dict:
    env = dict(os.environ)
    env["PATH"] = "/opt/blender:/usr/local/bin:/usr/bin:/bin:" + env.get("PATH", "")
    env.setdefault("HOME", "/root")
    env.update(
        BLENDER_MCP_ADDON_PATH=env.get("BLENDER_MCP_ADDON_PATH", "/opt/drivemirror-mcp/addon.py"),
        BLENDER_HOST=HOST,
        BLENDER_PORT=str(PORT),
        SDL_AUDIODRIVER=env.get("SDL_AUDIODRIVER", "dummy"),
        ALSOFT_DRIVERS=env.get("ALSOFT_DRIVERS", "null"),
        # The server's telemetry would send every tool call to a third-party service; update checks are off too.
        DISABLE_TELEMETRY="true",
        BLENDER_MCP_DISABLE_TELEMETRY="1",
        MCP_DISABLE_TELEMETRY="1",
        BLENDERMCP_NO_UPDATE_CHECK="1",
    )
    return env


def port_open() -> bool:
    try:
        with socket.create_connection((HOST, PORT), timeout=0.5):
            return True
    except OSError:
        return False


def start_session(env: dict) -> subprocess.Popen:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    blender_env = dict(env)
    blender_env.pop("__EGL_VENDOR_LIBRARY_DIRS", None)
    # Mesa's software EGL only: an NVIDIA EGL vendor that a GPU runtime may mount aborts Blender without a display.
    blender_env["__EGL_VENDOR_LIBRARY_FILENAMES"] = MESA_EGL_VENDOR
    with LOG.open("a") as stream:
        return subprocess.Popen(
            [BLENDER, "-b", "--factory-startup", "-setaudio", "None", "--python", str(STARTUP)],
            env=blender_env, cwd=WORKDIR if os.path.isdir(WORKDIR) else "/", stdin=subprocess.DEVNULL,
            stdout=stream, stderr=subprocess.STDOUT, start_new_session=True,
        )


def ensure(env: dict) -> bool:
    """Make sure one Blender session with the add-on listens on PORT; True when it does."""
    if port_open():
        return True
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    with LOCK.open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # one starter at a time; the others wait for it here
        if port_open():
            return True
        log(f"starting Blender with the MCP add-on on port {PORT}")
        process = start_session(env)
        deadline = time.monotonic() + WAIT_SECONDS
        while time.monotonic() < deadline:
            if port_open():
                log("add-on ready")
                return True
            if process.poll() is not None:
                log(f"Blender exited before the add-on was ready; see {LOG}")
                return False
            time.sleep(0.5)
        log(f"the add-on port was not ready after {WAIT_SECONDS:.0f} s; see {LOG}")
        return False


def main(argv: list) -> int:
    env = session_env()
    if argv[1:2] == ["ensure"]:
        return 0 if ensure(env) else 1
    if not ensure(env):
        return 1
    os.chdir(WORKDIR if os.path.isdir(WORKDIR) else "/")
    # Relative paths in execute_blender_code resolve from the workspace root, as in the agent's shell.
    os.execve(SERVER, [SERVER], env)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
