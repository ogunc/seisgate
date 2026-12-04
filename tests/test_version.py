import re
from pathlib import Path

import seisgate

CHANGELOG = Path(__file__).resolve().parent.parent / "CHANGELOG.md"


def test_version_is_set() -> None:
    assert seisgate.__version__


def test_version_has_a_changelog_heading() -> None:
    headings = re.findall(r"^## \[([^\]]+)\]", CHANGELOG.read_text(encoding="utf-8"), re.M)
    assert seisgate.__version__ in headings, f"no CHANGELOG.md heading for {seisgate.__version__}"
