"""The error dictionary in docs/api.md is generated from models/errors.py and must not drift."""

from __future__ import annotations

from seisgate.models.errors import SeisgateError, error_classes
from tools import gen_error_table


def test_docs_table_is_up_to_date() -> None:
    assert gen_error_table.main(["--check"]) == 0, "run: python -m tools.gen_error_table"


def test_every_error_has_a_unique_code_and_a_user_action() -> None:
    classes = error_classes()
    codes = [cls.code for cls in classes]
    assert len(codes) == len(set(codes)), "error codes must be unique"
    for cls in classes:
        assert cls.code and cls.code == cls.code.lower() and " " not in cls.code, cls
        assert cls.user_action.strip() and cls.message.strip(), cls
        assert 400 <= cls.status_code <= 599, cls
        assert cls.__doc__, f"{cls.__name__} needs a docstring (the Cause column)"


def test_table_has_one_row_per_class() -> None:
    table = gen_error_table.table()
    for cls in error_classes():
        assert f"| `{cls.code}` | {cls.status_code} | `{cls.__name__}` |" in table
    assert SeisgateError in error_classes()
