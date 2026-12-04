"""Exception hierarchy. Every upstream failure maps to one of these, each with an HTTP status.

Every class has a stable `code`, a one line `message` and a `user_action`. The API layer turns
them into JSON {code, message, error, provider, detail, retry_after, user_action}; no other
exception type is allowed to reach it. docs/api.md#error-dictionary is generated from this
module by tools/gen_error_table.py and a test fails when the two drift apart.
"""

from __future__ import annotations

from typing import Any, ClassVar


class SeisgateError(Exception):
    """An unexpected failure inside seisgate."""

    status_code: ClassVar[int] = 500
    code: ClassVar[str] = "internal_error"
    message: ClassVar[str] = "Internal error"
    user_action: ClassVar[str] = (
        "Retry later; if it persists, report the request (without credentials) as a seisgate issue."
    )

    def __init__(self, detail: str = "internal error") -> None:
        super().__init__(detail)
        self.detail = detail

    @property
    def error(self) -> str:
        return type(self).__name__

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "error": self.error,  # the class name, kept from P0
            "provider": getattr(self, "provider", None),
            "detail": self.detail,
            "retry_after": getattr(self, "retry_after", None),
            "user_action": self.user_action,
        }


class RequestInvalid(SeisgateError):
    """The request body or query does not match the route's schema."""

    status_code: ClassVar[int] = 422
    code: ClassVar[str] = "request_invalid"
    message: ClassVar[str] = "Request does not match the schema"
    user_action: ClassVar[str] = (
        "Fix the fields listed in `errors` (location, message); see the route in /docs."
    )

    def __init__(self, detail: str, errors: list[dict[str, Any]] | None = None) -> None:
        super().__init__(detail)
        self.errors = errors or []

    def to_dict(self) -> dict[str, Any]:
        return {**super().to_dict(), "errors": self.errors}


class RouteNotFound(SeisgateError):
    """No route matches the path."""

    status_code: ClassVar[int] = 404
    code: ClassVar[str] = "route_not_found"
    message: ClassVar[str] = "No such route"
    user_action: ClassVar[str] = "Check the path against /docs or docs/api.md."


class MethodNotAllowed(SeisgateError):
    """The route exists but not for this HTTP method."""

    status_code: ClassVar[int] = 405
    code: ClassVar[str] = "method_not_allowed"
    message: ClassVar[str] = "Method not allowed on this route"
    user_action: ClassVar[str] = "Use the HTTP method the route lists in /docs."


class ProviderError(SeisgateError):
    """A failure attributable to a specific provider (base class)."""

    status_code: ClassVar[int] = 502
    code: ClassVar[str] = "provider_error"
    message: ClassVar[str] = "Provider error"
    user_action: ClassVar[str] = "See the detail; try again later or report it if it persists."

    def __init__(self, provider: str, detail: str = "provider error") -> None:
        super().__init__(detail)
        self.provider = provider


class ProviderAuthRequired(ProviderError):
    """The provider needs the user's credentials for this operation and none were sent."""

    status_code: ClassVar[int] = 401
    code: ClassVar[str] = "provider_auth_required"
    message: ClassVar[str] = "Provider credentials required"
    user_action: ClassVar[str] = (
        "Send your own provider account with this request: X-Provider-Username and "
        "X-Provider-Password, or X-Provider-Token where the provider accepts one."
    )

    def __init__(self, provider: str, detail: str | None = None) -> None:
        super().__init__(
            provider,
            detail or f"{provider} requires user credentials; supply them with this request",
        )


class ProviderAuthFailed(ProviderError):
    """The provider refused the supplied credentials or token."""

    status_code: ClassVar[int] = 401
    code: ClassVar[str] = "provider_auth_failed"
    message: ClassVar[str] = "Provider refused the credentials"
    user_action: ClassVar[str] = (
        "Check your account or token with the provider (a token may have expired); seisgate "
        "passes the refusal through unchanged."
    )

    def __init__(self, provider: str, detail: str | None = None) -> None:
        super().__init__(provider, detail or f"{provider} rejected the supplied credentials")


class ProviderRateLimited(ProviderError):
    """The provider refused the request because of its rate limit or quota (HTTP 429)."""

    status_code: ClassVar[int] = 429
    code: ClassVar[str] = "provider_rate_limited"
    message: ClassVar[str] = "Provider rate limit reached"
    user_action: ClassVar[str] = (
        "Wait at least retry_after seconds (the Retry-After header) before asking this "
        "provider again; seisgate never retries a refusal."
    )

    def __init__(
        self, provider: str, retry_after: float | None = None, detail: str | None = None
    ) -> None:
        super().__init__(provider, detail or f"{provider} rate limit reached")
        self.retry_after = retry_after


class ProviderUnavailable(ProviderError):
    """The provider is unreachable, timed out or answered a server error (5xx)."""

    status_code: ClassVar[int] = 502
    code: ClassVar[str] = "provider_unavailable"
    message: ClassVar[str] = "Provider unavailable"
    user_action: ClassVar[str] = "The provider is down or slow; try again later."

    def __init__(self, provider: str, detail: str | None = None) -> None:
        super().__init__(
            provider, detail or f"{provider} is unreachable or returned a server error"
        )


# What to do with the fixture a ProviderChanged names; never a repository path, where only
# synthetic fixtures live (docs/runbook-provider-change.md).
REPAIR_HINT = "re-record into SEISGATE_REAL_FIXTURES_DIR, then regenerate synthetic fixtures"


class ProviderChanged(ProviderError):
    """The provider's response no longer matches what the adapter expects."""

    status_code: ClassVar[int] = 502
    code: ClassVar[str] = "provider_changed"
    message: ClassVar[str] = "Provider response format changed"
    user_action: ClassVar[str] = (
        "seisgate's adapter for this provider needs an update; report it with the detail "
        "(it names the fixture that detects the change)."
    )

    def __init__(self, provider: str, fixture: str, detail: str | None = None) -> None:
        message = (
            f"{provider} adapter needs update: upstream response format changed"
            f" (detected by fixture {fixture}; {REPAIR_HINT})"
        )
        if detail:
            message = f"{message}: {detail}"
        super().__init__(provider, message)
        self.fixture = fixture


class RecordNotFound(ProviderError):
    """The provider has no record with this id."""

    status_code: ClassVar[int] = 404
    code: ClassVar[str] = "record_not_found"
    message: ClassVar[str] = "Record not found"
    user_action: ClassVar[str] = (
        "Check the record id; ids come from the provider's search (GET /search/{provider})."
    )

    def __init__(self, provider: str, record_id: str, detail: str | None = None) -> None:
        super().__init__(provider, detail or f"record {record_id!r} not found at {provider}")
        self.record_id = record_id


class RecordNotDownloadable(RecordNotFound):
    """The provider lists the record (its search returns it) but serves no file for it, e.g.
    TADAS ExportData answering {"Result": 106}."""

    status_code: ClassVar[int] = 404
    code: ClassVar[str] = "record_not_downloadable"
    message: ClassVar[str] = "Record listed but not downloadable"
    user_action: ClassVar[str] = (
        "The provider does not serve a file for this listed record; choose another record."
    )


class UnsupportedParameter(ProviderError):
    """A query field or option the provider (or seisgate) does not support."""

    status_code: ClassVar[int] = 400
    code: ClassVar[str] = "unsupported_parameter"
    message: ClassVar[str] = "Unsupported parameter"
    user_action: ClassVar[str] = (
        "Remove the parameter, or use one listed in GET /providers/{name} (supported_query_fields)."
    )

    def __init__(self, provider: str, parameters: list[str], detail: str | None = None) -> None:
        names = ", ".join(sorted(parameters))
        super().__init__(provider, detail or f"{provider} does not support query field(s): {names}")
        self.parameters = sorted(parameters)


class ImportInvalid(ProviderError):
    """An uploaded archive is not one the import provider can read: not a ZIP, or a ZIP
    without the provider's index file or record files (e.g. a PEER ZIP without
    _SearchResults.csv or AT2 files)."""

    status_code: ClassVar[int] = 400
    code: ClassVar[str] = "import_invalid"
    message: ClassVar[str] = "Archive cannot be imported"
    user_action: ClassVar[str] = (
        "Upload the archive exactly as the provider's site delivered it (for PEER: the time "
        "series ZIP with _SearchResults.csv and the AT2 files), not repacked or extracted."
    )


class ProviderNotFound(SeisgateError):
    """Unknown provider name (a seisgate level error, not an upstream one)."""

    status_code: ClassVar[int] = 404
    code: ClassVar[str] = "provider_not_found"
    message: ClassVar[str] = "Unknown provider"
    user_action: ClassVar[str] = "Use a provider name from GET /providers."

    def __init__(self, name: str) -> None:
        super().__init__(f"unknown provider {name!r}")
        self.provider = name


class ProcessingError(SeisgateError):
    """A processing request that cannot be carried out as asked (wrong units, bad parameters)."""

    status_code: ClassVar[int] = 400
    code: ClassVar[str] = "processing_error"
    message: ClassVar[str] = "Processing request cannot be carried out"
    user_action: ClassVar[str] = "Correct the request as the detail explains."


class AlreadyProcessed(ProcessingError):
    """The provider already applied this operation; repeat it only with force=true."""

    code: ClassVar[str] = "already_processed"
    message: ClassVar[str] = "Provider already applied this operation"
    user_action: ClassVar[str] = (
        "Drop the operation, or set force=true to apply it a second time on purpose."
    )

    def __init__(self, operation: str, provider_step: str) -> None:
        super().__init__(
            f"{operation} refused: the provider already applied it ({provider_step}); "
            "set force=true to apply it again"
        )
        self.operation = operation


class PayloadTooLarge(SeisgateError):
    """A request body or upload above the documented size limit."""

    status_code: ClassVar[int] = 413
    code: ClassVar[str] = "payload_too_large"
    message: ClassVar[str] = "Request body or upload too large"
    user_action: ClassVar[str] = "Send a smaller body or file (see docs/api.md, Guards and limits)."


class LimitExceeded(SeisgateError):
    """A request beyond a documented guard (operations, periods, damping, fetch budget)."""

    status_code: ClassVar[int] = 400
    code: ClassVar[str] = "limit_exceeded"
    message: ClassVar[str] = "Request exceeds a documented limit"
    user_action: ClassVar[str] = (
        "Stay within the limit the detail names (docs/api.md, Guards and limits); split the "
        "work into several requests if needed."
    )

    def __init__(self, setting: str, detail: str) -> None:
        super().__init__(detail)
        self.setting = setting


def error_classes() -> list[type[SeisgateError]]:
    """Every error class, depth first in definition order (the error dictionary rows)."""
    ordered: list[type[SeisgateError]] = []

    def walk(cls: type[SeisgateError]) -> None:
        ordered.append(cls)
        for sub in cls.__subclasses__():
            if sub.__module__ == __name__:
                walk(sub)

    walk(SeisgateError)
    return ordered
