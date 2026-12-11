"""M8 -- the initializer's Stop check: exit 0 if .hx/features.json is valid, else
print every problem and exit 1. Run with the workspace as cwd; hooks.json-
style placeholder: ["python3", "{workflows}/validate_plan.py"]."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from workflows.plan import validate        # noqa: E402

errs = validate(Path.cwd())
if errs:
    print("The feature list is not valid yet:\n- " + "\n- ".join(errs))
    sys.exit(1)
print("ok: the feature list is valid")
