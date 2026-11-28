"""The known-good fix: 9/5, not 5/9, for Celsius to Fahrenheit."""
from pathlib import Path


def apply(workspace: Path) -> None:
    f = workspace / "temps" / "convert.py"
    f.write_text(f.read_text().replace("return c * 5 / 9 + 32", "return c * 9 / 5 + 32"))
