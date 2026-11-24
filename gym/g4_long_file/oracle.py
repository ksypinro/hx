"""The known-good fix: the generator run with no defects.

Because make.py renders the docstrings and code shapes from a re-seeded
random source, the oracle differs from the workspace ONLY in the eight
defective lines -- which is also how to see the answer key:

    diff <(python3 -c "...render(DEFECTS)") <(python3 -c "...render({})")
"""
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _make():
    spec = importlib.util.spec_from_file_location("g4_make", HERE / "make.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod          # dataclasses look their module up
    spec.loader.exec_module(mod)
    return mod


def apply(workspace: Path) -> None:
    (workspace / "billing" / "handlers.py").write_text(_make().render({}),
                                                       encoding="utf-8")
