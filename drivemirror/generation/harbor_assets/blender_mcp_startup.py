"""Start-up script of the background Blender MCP session (``blender -b --python``, run by drivemirror-blender-mcp).

Loads the Blender MCP add-on bundled with the pinned ``mcp-for-blender`` package, switches every asset-download and
model-generation service off (DriveMirror scenes are built procedurally with native ``bpy`` only, as the prompt
requires), opens the add-on's TCP server on BLENDER_PORT (9876) and then serves it for as long as Blender runs.

The add-on's own ``start()`` refuses background mode, because it executes requests from a ``bpy.app.timers`` timer
and background Blender runs no event loop that would fire it. This script therefore opens the add-on's socket
itself, lets the add-on's accept thread queue the requests, and never returns: it runs the add-on's own queue
handler on Blender's main thread, where all ``bpy`` access must happen. The session ends with the container.
"""

import importlib.util
import os
import socket
import sys
import threading
import time

import bpy

if bpy.app.version[:2] != (5, 2):
    raise RuntimeError(f"DriveMirror tasks require Blender 5.2, found {bpy.app.version_string}")

os.environ["BLENDERMCP_NO_UPDATE_CHECK"] = "1"
port = int(os.environ.get("BLENDER_PORT", "9876"))
host = os.environ.get("BLENDER_HOST", "127.0.0.1")  # numeric: a sandbox need not map "localhost" in /etc/hosts
path = os.environ.get("BLENDER_MCP_ADDON_PATH", "/opt/drivemirror-mcp/addon.py")
if not os.path.isfile(path):
    print(f"[blender-mcp startup] add-on not found at {path}", file=sys.stderr)
    sys.exit(1)

spec = importlib.util.spec_from_file_location("blendermcp", path)
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
scene = bpy.context.scene
for name in ("blendermcp_use_polyhaven", "blendermcp_use_sketchfab", "blendermcp_use_hyper3d",
             "blendermcp_use_hunyuan3d", "blendermcp_use_polypizza", "blendermcp_use_tripo"):
    if hasattr(bpy.types.Scene, name):
        setattr(scene, name, False)
scene.blendermcp_port = port

server = getattr(bpy.types, "blendermcp_server", None)
if server is None:
    bpy.types.blendermcp_server = server = addon.BlenderMCPServer(host=host, port=port)
if not server.running:
    # What BlenderMCPServer.start() does, minus its background-mode refusal and its UI timer.
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind((server.host, server.port))
    listener.listen(5)
    server.socket, server.running = listener, True
    server.server_thread = threading.Thread(target=server._server_loop, daemon=True)
    server.server_thread.start()
print(f"[blender-mcp startup] add-on listening on {server.host}:{server.port} (background Blender); asset services"
      " off", flush=True)

# Main loop of the session: run queued requests on the main thread (the add-on's handler returns its poll interval,
# or None once the server stops).
while True:
    interval = server._drain_command_queue()
    if interval is None:
        break
    time.sleep(interval)
