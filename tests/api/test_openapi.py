"""OpenAPI completeness (docs/api.md#routes-by-area) and the exported schema in sync."""

from __future__ import annotations

import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

import seisgate
from seisgate.models.errors import error_classes
from tools import export_openapi

TAGS = {"providers", "search", "records", "process", "import", "selection", "system"}
CODES = {cls.code for cls in error_classes()}


@pytest.fixture(scope="module")
def schema() -> dict[str, Any]:
    return export_openapi.schema()


def operations(schema: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    return [
        (path, method, op)
        for path, item in schema["paths"].items()
        for method, op in item.items()
        if method in ("get", "post", "put", "delete", "patch")
    ]


def has_example(content: dict[str, Any]) -> bool:
    return any("example" in media or "examples" in media for media in content.values())


def test_app_metadata(schema: dict[str, Any]) -> None:
    info = schema["info"]
    assert info["title"] == "seisgate" and info["version"] == seisgate.__version__
    assert info["license"]["name"] == "MIT"
    assert "A free API, not free data" in info["description"]
    assert {t["name"] for t in schema["tags"]} == TAGS


def test_every_route_is_documented(schema: dict[str, Any]) -> None:
    ops = operations(schema)
    # health, 2 providers, search, record, 2 process, import, 3 selection
    assert len(ops) == 11
    for path, method, op in ops:
        where = f"{method.upper()} {path}"
        assert op.get("summary") and len(op.get("description", "")) > 40, where
        assert op["tags"] and set(op["tags"]) <= TAGS, where
        assert has_example(op["responses"]["200"].get("content", {})), f"{where}: 200 example"
        if "requestBody" in op:
            assert has_example(op["requestBody"]["content"]), f"{where}: request example"
        errors = {status: spec for status, spec in op["responses"].items() if status[0] in "45"}
        if path not in ("/health", "/providers"):
            assert errors, f"{where}: error responses"
        for status, spec in errors.items():
            listed = set(re.findall(r"`([a-z_]+)`", spec["description"]))
            assert listed and listed <= CODES, f"{where} {status}: {listed - CODES}"


def test_path_parameters_have_examples(schema: dict[str, Any]) -> None:
    for path, method, op in operations(schema):
        for parameter in op.get("parameters", []):
            if parameter["in"] == "path":
                assert "examples" in parameter["schema"] or "examples" in parameter, (
                    f"{method.upper()} {path}: {parameter['name']}"
                )


def test_exported_schema_is_in_sync() -> None:
    assert export_openapi.main(["--check"]) == 0, "run: python -m tools.export_openapi"


def test_docs_and_redoc_render(client: TestClient) -> None:
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 200, path
