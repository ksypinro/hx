"""The known-good build: the reference implementation in oracle_src/."""
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent


def apply(workspace: Path) -> None:
    for f in (HERE / "oracle_src" / "ledger").glob("*.py"):
        shutil.copy(f, workspace / "ledger" / f.name)
