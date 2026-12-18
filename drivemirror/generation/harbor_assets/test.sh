#!/bin/bash
# DriveMirror delivery gate: the format-only checker on /workspace/output (no similarity scoring).
mkdir -p /logs/verifier
python3 /tests/verify.py || echo '{"reward": 0.0, "format_valid": 0.0, "complete": 0.0}' > /logs/verifier/reward.json
