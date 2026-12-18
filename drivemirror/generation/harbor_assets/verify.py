"""Harbor verifier of a DriveMirror generation task: format validity of the delivery, never similarity.

Runs ``check_submission`` (the same stdlib-only checker the agent had as ``check_submission.py``) on
``/workspace/output`` in a fresh container that has Blender 5.2.2 and ffprobe, and writes

* ``/logs/verifier/reward.json``: ``reward`` = 1 when the delivery is scorable (no gate error), ``format_valid`` = 1
  when world.json and the scene structure also pass (no format error), ``complete`` = 1 when all six deliverables
  exist;
* ``/logs/verifier/metrics.json``: the full checker report.

Scene quality is scored separately by the DriveMirror evaluation modules (fidelity, plausibility, geometry, ego,
appearance) on the collected outputs.
"""

import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_submission  # noqa: E402  (copied from drivemirror/generation/checker.py)

OUTPUT = Path(os.environ.get("DRIVEMIRROR_SUBMISSION", "/workspace/output"))
VERIFIER = Path(os.environ.get("DRIVEMIRROR_VERIFIER_DIR", "/logs/verifier"))


def write(name: str, value: dict) -> None:
    VERIFIER.mkdir(parents=True, exist_ok=True)
    (VERIFIER / name).write_text(json.dumps(value, indent=2) + "\n")


def escaping_links(root: Path) -> list:
    """Symbolic links in the delivery that point outside it (never followed by the checker's judgement)."""
    bad = []
    if not root.is_dir():
        return bad
    resolved_root = root.resolve()
    for path in root.rglob("*"):
        if path.is_symlink():
            target = path.resolve()
            if target != resolved_root and resolved_root not in target.parents:
                bad.append(path.relative_to(root).as_posix())
    return bad


def main() -> int:
    write("reward.json", {"reward": 0.0, "format_valid": 0.0, "complete": 0.0})  # a crash never leaves a pass behind
    render = json.loads((HERE / "render.json").read_text())
    links = escaping_links(OUTPUT)
    if not OUTPUT.is_dir():
        report = {"gate_errors": [f"{OUTPUT} does not exist"], "format_errors": [], "warnings": [],
                  "missing": list(check_submission.DELIVERABLES), "complete": False, "ok": False}
    elif links:
        report = {"gate_errors": [f"symbolic link leaves the delivery: {name}" for name in links],
                  "format_errors": [], "warnings": [], "missing": [], "complete": False, "ok": False}
    else:
        blender = os.environ.get("BLENDER_BIN") or shutil.which("blender")
        report = check_submission.check_submission(OUTPUT, render, blender)
    reward = {
        "reward": 0.0 if report["gate_errors"] else 1.0,
        "format_valid": 1.0 if report["ok"] else 0.0,
        "complete": 1.0 if report["complete"] else 0.0,
    }
    write("metrics.json", {"render": render, **report})
    write("reward.json", reward)
    print("gate errors:", report["gate_errors"] or "none", "| format errors:", len(report["format_errors"]),
          "| missing:", report.get("missing") or "none")
    return 0


if __name__ == "__main__":
    sys.exit(main())
