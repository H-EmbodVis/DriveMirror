#!/bin/bash
# Runs in the generation container after the agent phase and before Harbor collects artifacts
# ([[verifier.collect]] in task.toml). Stop the agent CLI and leftover renders (the container belongs to this one
# trial, so stopping by process name cannot touch another job), then snapshot output/ as it is.
for name in codex claude node ffmpeg; do
  pkill -KILL -x "$name" 2>/dev/null || true
done
# Every Blender here runs headless (-b / --background), so this also stops the MCP session: the agent phase is over.
pkill -KILL -f '(^|/)blender( .*)? (-b|--background)( |$)' 2>/dev/null || true
sleep 1
mkdir -p /logs/artifacts
tar -czf /logs/artifacts/output.tgz -C /workspace output 2>/dev/null || rm -f /logs/artifacts/output.tgz
exit 0
