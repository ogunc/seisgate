"""No real provider value in the source or in the OpenAPI export.

Examples, docstrings and messages use the synthetic stations and events of the fixtures (9901,
90001, ...). The identifiers below are the real records the adapters were verified on; their
numbers may appear in docs/*.md only, as reported measurements with the provider citation.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.support import REPO_ROOT

REAL_IDENTIFIERS = (
    # stations, events, record and event ids
    "4615", "4616", "4619", "4620", "4621", "4625", "4626", "4629", "4630", "4632", "17966",
    "17969", "TK.4615", "INT-20230206_0000008", "INT-", "20230206011732", "20230206102447",
    # distances, peak values and their times (cm/s2, cm/s, cm, s)
    "13.83", "663.6", "583.449", "550.864", "661.107", "584.705", "571.287", "665.085", "27.92",
    "150.55", "114.89",
    # selection factors
    "1.402", "1.833", "0.941", "1.231", "1.3077",
)  # fmt: skip


def pattern(identifier: str) -> re.Pattern[str]:
    """The identifier as a whole number or word: 4615 also in 20230206011732_4615 and tk4615, not
    inside the digits of another number."""
    return re.compile(
        rf"(?<![\d.]){re.escape(identifier)}(?!\d)|(?<=[A-Za-z]\.){re.escape(identifier)}(?!\d)"
    )


def scanned_files() -> list[Path]:
    sources = [
        path
        for path in sorted((REPO_ROOT / "src").rglob("*"))
        if path.is_file() and path.suffix != ".pyc"
    ]
    return [*sources, REPO_ROOT / "docs" / "openapi.json"]


def hits(text: str) -> list[tuple[int, str, str]]:
    return [
        (number, identifier, line.strip())
        for number, line in enumerate(text.splitlines(), 1)
        for identifier in REAL_IDENTIFIERS
        if pattern(identifier).search(line)
    ]


def test_no_real_identifier_in_source_or_openapi() -> None:
    """Every file under src/ and the OpenAPI export, with no exceptions."""
    found = []
    for path in scanned_files():
        name = path.relative_to(REPO_ROOT).as_posix()
        for number, identifier, line in hits(path.read_text(encoding="utf-8")):
            found.append(f"{name}:{number}: {identifier}: {line[:100]}")
    assert not found, "\n".join(found)


@pytest.mark.parametrize(
    "text",
    ['"20230206011732_4615"', "tk4615_hnn.AT2", "INT-20230206_0000008.TK.4615..HN.MP", "pga 663.6",
     '"event_id": "17966"', "TK 4615, 02/06/2023"],
)  # fmt: skip
def test_the_scan_sees_each_form(text: str) -> None:
    assert hits(text)


@pytest.mark.parametrize("text", ["0.4615", "346153", "1234615", "printed", "INTEGER"])
def test_the_scan_ignores_other_numbers(text: str) -> None:
    assert not hits(text)
