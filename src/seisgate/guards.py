"""Request guards against the settings (docs/api.md#guards-and-limits). Each failure is a
LimitExceeded (400, code limit_exceeded) naming the setting and its environment variable."""

from __future__ import annotations

from collections.abc import Sequence

from seisgate.models.errors import LimitExceeded
from seisgate.settings import env_name, get_settings


def _limit(setting: str, detail: str) -> LimitExceeded:
    return LimitExceeded(setting, f"{detail} (setting {setting}, {env_name(setting)})")


def check_operations(count: int) -> None:
    limit = get_settings().max_operations
    if count > limit:
        raise _limit("max_operations", f"{count} operations; at most {limit} per request")


def check_periods(periods: Sequence[float]) -> None:
    """At most max_periods periods; every non-zero period at least min_period_s (T = 0 means
    PGA and is allowed)."""
    settings = get_settings()
    if len(periods) > settings.max_periods:
        raise _limit(
            "max_periods", f"{len(periods)} periods; at most {settings.max_periods} per request"
        )
    too_short = [p for p in periods if 0 < p < settings.min_period_s]
    if too_short:
        raise _limit(
            "min_period_s",
            f"period {min(too_short):g} s is below the minimum {settings.min_period_s:g} s",
        )


def check_period_range(period_range: tuple[float, float] | None) -> None:
    if period_range is not None:
        check_periods([period_range[0]])


def check_damping(damping: float) -> None:
    limit = get_settings().max_damping
    if damping > limit:
        raise _limit("max_damping", f"damping {damping:g} is above the maximum {limit:g}")


def check_import_size(uncompressed: int) -> None:
    """An imported archive's members add up to at most max_import_uncompressed_bytes (the ZIP
    reader stops at each member's declared size, so the declared sizes bound what is read)."""
    limit = get_settings().max_import_uncompressed_bytes
    if uncompressed > limit:
        raise _limit(
            "max_import_uncompressed_bytes",
            f"archive unpacks to {uncompressed} bytes; at most {limit}",
        )


def check_fetch_total(total: int) -> None:
    limit = get_settings().max_fetch_total
    if total > limit:
        raise _limit(
            "max_fetch_total", f"fetch budgets add up to {total}; at most {limit} per selection"
        )
