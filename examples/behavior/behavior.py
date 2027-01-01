"""Print a verification plan without importing project code."""

import json
import sys
from pathlib import Path

from backportx.behavior_proposal import plan

if __name__ == "__main__":
    print(json.dumps(plan(Path(sys.argv[1]).read_bytes()), indent=2))
