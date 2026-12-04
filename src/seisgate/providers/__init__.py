"""Provider registry.

Every sub folder of this package that contains a manifest.yaml is a provider. Manifests are
validated when this module is imported, so a broken manifest fails fast (and fails the test
suite). Each provider folder has an adapter.py whose module level ADAPTER names its Provider
subclass; adapters are imported lazily on first use.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import TYPE_CHECKING

from seisgate.models.errors import ProviderNotFound
from seisgate.providers.manifest import ProviderManifest, load_manifest

if TYPE_CHECKING:
    import httpx

    from seisgate.providers.base import Provider

PROVIDERS_DIR = Path(__file__).resolve().parent
MANIFEST_FILE = "manifest.yaml"


def discover(directory: Path = PROVIDERS_DIR) -> dict[str, ProviderManifest]:
    """Load and validate every <directory>/<name>/manifest.yaml, keyed by provider name."""
    manifests: dict[str, ProviderManifest] = {}
    for path in sorted(directory.glob(f"*/{MANIFEST_FILE}")):
        try:
            manifest = load_manifest(path)
        except Exception as exc:
            raise RuntimeError(f"invalid provider manifest {path}: {exc}") from exc
        if manifest.name != path.parent.name:
            raise RuntimeError(
                f"{path}: manifest name {manifest.name!r} must match its folder"
                f" {path.parent.name!r}"
            )
        manifests[manifest.name] = manifest
    return manifests


_MANIFESTS: dict[str, ProviderManifest] = discover()


def list_providers() -> list[ProviderManifest]:
    return list(_MANIFESTS.values())


def get_manifest(name: str) -> ProviderManifest:
    try:
        return _MANIFESTS[name]
    except KeyError:
        raise ProviderNotFound(name) from None


def load_adapter_class(name: str, package: str = __name__) -> type[Provider]:
    from seisgate.providers.base import Provider

    module = importlib.import_module(f"{package}.{name}.adapter")
    adapter = getattr(module, "ADAPTER", None)
    if not (isinstance(adapter, type) and issubclass(adapter, Provider)):
        raise RuntimeError(f"{module.__name__}.ADAPTER must be a Provider subclass")
    return adapter


def get_provider(name: str, *, transport: httpx.AsyncBaseTransport | None = None) -> Provider:
    """Instantiate the adapter for `name`. `transport` lets tests route traffic offline."""
    manifest = get_manifest(name)
    return load_adapter_class(name)(manifest, transport=transport)


__all__ = [
    "discover",
    "get_manifest",
    "get_provider",
    "list_providers",
    "load_adapter_class",
]
