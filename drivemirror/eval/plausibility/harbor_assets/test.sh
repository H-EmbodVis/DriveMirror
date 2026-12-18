#!/bin/bash
# Harbor verifier: the reward is the validity of the score delivery (frozen inputs unchanged and all
# evidence replayed), never the candidate scene's plausibility. python3 -P: the working directory cannot shadow
# the runtime package.
set -uo pipefail
mkdir -p /logs/verifier
test_dir="$(cd "$(dirname "$0")" && pwd)"
if python3 -I "$test_dir/verify_frozen.py" "$test_dir/frozen_files.json" && python3 -P -m drivemirror.bev_score.runtime validate; then
 printf '1\n' > /logs/verifier/reward.txt
else
 printf '0\n' > /logs/verifier/reward.txt
 exit 1
fi
