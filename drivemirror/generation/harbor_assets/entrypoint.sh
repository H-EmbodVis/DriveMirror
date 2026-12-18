#!/bin/bash
# Entry point of the DriveMirror generation container: start the background Blender MCP session (blender -b)
# (the task healthcheck waits for it; skipped in --no-mcp exports), then hand over to the command Harbor runs (its keep-alive).
mkdir -p /logs/artifacts /workspace/output /workspace/scratch /workspace/.cache
# --no-mcp exports set DRIVEMIRROR_MCP=0 and remove the launcher from the image.
if [ "${DRIVEMIRROR_MCP:-1}" = 1 ] && [ -x /usr/local/bin/drivemirror-blender-mcp ]; then
    ( /usr/local/bin/drivemirror-blender-mcp ensure >> /logs/artifacts/blender_mcp_launcher.log 2>&1 & ) || true
fi
exec "$@"
