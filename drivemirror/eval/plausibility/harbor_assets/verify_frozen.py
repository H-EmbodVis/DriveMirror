import hashlib, json, sys
from pathlib import Path
files = json.loads(Path(sys.argv[1]).read_text())
for name, expected in files.items():
    if hashlib.sha256(Path(name).read_bytes()).hexdigest() != expected:
        raise SystemExit("Frozen scoring input/runtime changed: " + name)
print("Frozen inputs and runtime verified")
