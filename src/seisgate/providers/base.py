"""Provider adapter contract.

An adapter subclasses Provider and implements _search, _fetch, parse and healthcheck. The public
search and fetch methods enforce the rules every adapter shares (supported query fields,
credentials) before delegating, so adapters cannot forget them. An import provider (manifest kind
import) subclasses ImportProvider instead and implements parse and import_archive: it reads files
the user downloaded from the provider and never makes a request.

All network traffic goes through HttpSession, which converts transport errors and refusal
statuses into the seisgate error hierarchy and never logs credentials.
"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import StrEnum
from types import TracebackType
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr

import seisgate
from seisgate.models.errors import (
    ProviderAuthFailed,
    ProviderAuthRequired,
    ProviderChanged,
    ProviderRateLimited,
    ProviderUnavailable,
    UnsupportedParameter,
)
from seisgate.models.record import Record, SearchQuery, SearchResult
from seisgate.providers.manifest import AuthType, ProviderManifest
from seisgate.settings import get_settings

logger = logging.getLogger("seisgate.http")


class _RedactQueryFilter(logging.Filter):
    """httpx logs every request URL at INFO, query string included; adapters may have to send
    tokens or user names as query parameters, so strip the query before the record is emitted."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.args:
            record.args = tuple(
                arg.copy_with(query=None) if isinstance(arg, httpx.URL) and arg.query else arg
                for arg in (record.args if isinstance(record.args, tuple) else (record.args,))
            )
        return True


logging.getLogger("httpx").addFilter(_RedactQueryFilter())
# httpcore traces at DEBUG level can include connection details; keep it at WARNING.
logging.getLogger("httpcore").setLevel(logging.WARNING)

USER_AGENT = (
    f"seisgate/{seisgate.__version__} (+https://github.com/ogunc/seisgate; "
    "open source strong motion client, credentials supplied by the user)"
)
DEFAULT_TIMEOUT = 30.0

_MASK = "***"


class Credentials(BaseModel):
    """User supplied provider credentials. Passed per request, never persisted, never logged."""

    model_config = ConfigDict(frozen=True)

    username: SecretStr | None = None
    password: SecretStr | None = None
    token: SecretStr | None = None

    def __repr__(self) -> str:
        fields = ", ".join(
            f"{name}={_MASK if getattr(self, name) is not None else None}"
            for name in ("username", "password", "token")
        )
        return f"Credentials({fields})"

    __str__ = __repr__

    def __rich_repr__(self) -> Any:  # pragma: no cover - used only by rich pretty printing
        yield repr(self)

    @property
    def is_empty(self) -> bool:
        return self.username is None and self.password is None and self.token is None

    def username_value(self) -> str | None:
        return self.username.get_secret_value() if self.username else None

    def password_value(self) -> str | None:
        return self.password.get_secret_value() if self.password else None

    def token_value(self) -> str | None:
        return self.token.get_secret_value() if self.token else None


class HealthStatus(StrEnum):
    OK = "ok"
    DEGRADED = "degraded"
    DOWN = "down"
    UNKNOWN = "unknown"


class ProviderHealth(BaseModel):
    provider: str
    status: HealthStatus
    checked_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    latency_ms: float | None = None
    http_status: int | None = Field(default=None, description="Status of the probe request.")
    detail: str | None = None


def parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(float(value), 0.0)
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max((when - datetime.now(UTC)).total_seconds(), 0.0)


class HttpSession:
    """Async httpx wrapper shared by all adapters.

    - applies the provider's timeout and a polite, identifying user agent
    - converts httpx transport errors to ProviderUnavailable
    - converts 401/403 to ProviderAuthRequired (no credentials) or ProviderAuthFailed
    - converts 429 to ProviderRateLimited with the upstream Retry-After passed through
    - converts 5xx to ProviderUnavailable
    Other statuses (including 404) are returned for the adapter to interpret.
    `inspect` (Provider.inspect_response) sees every response first, so an adapter can map
    provider specific refusals (a WAF page, a blocked guest session) before the defaults apply.
    Logs method, host and path only: never headers, query strings or bodies.
    """

    def __init__(
        self,
        provider: str,
        base_url: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        authenticated: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
        headers: dict[str, str] | None = None,
        inspect: Callable[[httpx.Response], None] | None = None,
    ) -> None:
        self.provider = provider
        self.authenticated = authenticated
        self._inspect = inspect
        self._client = httpx.AsyncClient(
            base_url=base_url,
            timeout=timeout,
            headers={"User-Agent": USER_AGENT, **(headers or {})},
            transport=transport,
            follow_redirects=True,
        )

    async def __aenter__(self) -> HttpSession:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    @property
    def cookies(self) -> httpx.Cookies:
        return self._client.cookies

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        started = time.perf_counter()
        try:
            response = await self._client.request(method, url, **kwargs)
        except httpx.TimeoutException as exc:
            raise ProviderUnavailable(self.provider, f"{self.provider} timed out") from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(
                self.provider, f"{self.provider} request failed: {type(exc).__name__}"
            ) from exc
        elapsed_ms = (time.perf_counter() - started) * 1000
        logger.debug(
            "%s %s %s%s -> %s (%.0f ms)",
            self.provider,
            method.upper(),
            response.request.url.host,
            response.request.url.path,
            response.status_code,
            elapsed_ms,
        )
        if self._inspect is not None:
            self._inspect(response)
        self._raise_for_refusal(response)
        return response

    async def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return await self.request("POST", url, **kwargs)

    def _raise_for_refusal(self, response: httpx.Response) -> None:
        status = response.status_code
        if status in (401, 403):
            if self.authenticated:
                raise ProviderAuthFailed(self.provider)
            raise ProviderAuthRequired(self.provider)
        if status == 429:
            raise ProviderRateLimited(
                self.provider, retry_after=parse_retry_after(response.headers.get("Retry-After"))
            )
        if status >= 500:
            raise ProviderUnavailable(self.provider, f"{self.provider} returned HTTP {status}")


class Provider(ABC):
    """Base class for provider adapters. One subclass per providers/<name>/ folder.

    Every provider request uses the provider_timeout_s setting (SEISGATE_PROVIDER_TIMEOUT_S,
    default 30 s, connect and read) so the limit is one documented value for all providers."""

    def __init__(
        self, manifest: ProviderManifest, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.manifest = manifest
        self._transport = transport

    @property
    def name(self) -> str:
        return self.manifest.name

    # -- public contract -------------------------------------------------------------------

    async def search(self, query: SearchQuery, creds: Credentials | None = None) -> SearchResult:
        self.check_query(query)
        self.check_credentials(creds, "search")
        return await self._search(query, creds)

    async def fetch(self, record_id: str, creds: Credentials | None = None) -> Record:
        self.check_credentials(creds, "fetch")
        return await self._fetch(record_id, creds)

    @abstractmethod
    def parse(self, raw: bytes, hint: str) -> Record:
        """Turn one native record file into a Record. Pure: no network, no clock dependence
        except retrieved_at. This is what offline fixture tests exercise."""

    @abstractmethod
    async def healthcheck(self) -> ProviderHealth:
        """One cheap live request telling whether the provider answers as expected."""

    # -- adapter hooks ---------------------------------------------------------------------

    @abstractmethod
    async def _search(self, query: SearchQuery, creds: Credentials | None) -> SearchResult: ...

    @abstractmethod
    async def _fetch(self, record_id: str, creds: Credentials | None) -> Record: ...

    # -- shared helpers --------------------------------------------------------------------

    def inspect_response(self, response: httpx.Response) -> None:
        """Hook run on every upstream response before HttpSession's default status mapping.
        Override to raise the right seisgate error for provider specific refusals."""
        return None

    def smoke_query(self) -> SearchQuery:
        """Small query used by live smoke tests. Override to pick a known small result set."""
        if "limit" in self.manifest.supported_query_fields:
            return SearchQuery(limit=1)
        return SearchQuery()

    def smoke_record_id(self, result: SearchResult) -> str:
        """Record that smoke and contract tests fetch from smoke_query()'s result. Override to
        pick a small record (and record that one as the fetch fixture)."""
        if not result.records:
            raise ValueError(f"{self.name} smoke search returned no records")
        return result.records[0].provider_record_id

    def check_query(self, query: SearchQuery) -> None:
        unsupported = query.set_fields() - set(self.manifest.supported_query_fields)
        if unsupported:
            raise UnsupportedParameter(self.name, sorted(unsupported))

    def check_credentials(self, creds: Credentials | None, operation: str = "fetch") -> None:
        auth = self.manifest.auth
        if auth is AuthType.NONE or operation not in self.manifest.auth_required_for:
            return
        if creds is None or creds.is_empty:
            raise ProviderAuthRequired(self.name)
        if auth is AuthType.USER_CREDENTIALS and (not creds.username_value() or not creds.password):
            raise ProviderAuthRequired(
                self.name, f"{self.name} requires a username and password for this request"
            )
        if auth is AuthType.API_TOKEN and creds.token is None:
            raise ProviderAuthRequired(self.name, f"{self.name} requires an API token")
        if auth is AuthType.USER_CREDENTIALS_OR_TOKEN:
            account = creds.username is not None or creds.password is not None
            if creds.token is not None and account:
                raise UnsupportedParameter(
                    self.name,
                    ["X-Provider-Token"],
                    f"{self.name}: send either X-Provider-Username and X-Provider-Password, or "
                    "X-Provider-Token, not both",
                )
            if creds.token is None and (not creds.username_value() or not creds.password):
                raise ProviderAuthRequired(
                    self.name,
                    f"{self.name} requires a username and password, or a token, for this request",
                )

    def session(self, creds: Credentials | None = None, **kwargs: Any) -> HttpSession:
        if self.manifest.base_url is None:
            raise RuntimeError(f"{self.name} has no base_url: it is an import provider")
        return HttpSession(
            self.name,
            str(self.manifest.base_url),
            timeout=get_settings().provider_timeout_s,
            authenticated=creds is not None and not creds.is_empty,
            transport=self._transport,
            inspect=self.inspect_response,
            **kwargs,
        )

    def changed(self, fixture: str, detail: str | None = None) -> ProviderChanged:
        """Build the error raised when an upstream response no longer matches the adapter.

        `fixture` names the recorded fixture whose test would detect this change."""
        return ProviderChanged(self.name, fixture, detail)


IMPORT_ONLY_NOTE = "import provider, no live endpoint"


class ImportProvider(Provider):
    """Base class for import providers (manifest kind import, operations [import]).

    seisgate never signs in to or downloads from such a provider: the user downloads an archive
    in their own browser, under the provider's own limits and terms, and hands it to
    import_archive. Search and fetch are refused with UnsupportedParameter; the healthcheck
    makes no request and is always ok."""

    @abstractmethod
    def import_archive(self, raw: bytes) -> list[Record]:
        """Turn one archive the user downloaded from the provider into Records. Pure, like
        parse: no network."""

    def import_report(self, raw: bytes) -> tuple[list[Record], list[str]]:
        """import_archive plus warnings about what did not line up in the archive (e.g. index
        rows without files). Override when the archive format can tell."""
        return self.import_archive(raw), []

    def _import_only(self, operation: str) -> UnsupportedParameter:
        return UnsupportedParameter(
            self.name,
            [operation],
            f"{self.name} is an import provider: seisgate does not {operation} it. Download the "
            f"records from {self.manifest.homepage} yourself and import the archive "
            f"(POST /import/{self.name})",
        )

    async def _search(self, query: SearchQuery, creds: Credentials | None) -> SearchResult:
        raise self._import_only("search")

    async def _fetch(self, record_id: str, creds: Credentials | None) -> Record:
        raise self._import_only("fetch")

    async def healthcheck(self) -> ProviderHealth:
        return ProviderHealth(provider=self.name, status=HealthStatus.OK, detail=IMPORT_ONLY_NOTE)
