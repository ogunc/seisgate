"""Static checks of the container files (docs/api.md#running-with-docker): the requirements of
P6.6 stay true even on machines where the image is not built."""

from __future__ import annotations

import re

from tests.support import REPO_ROOT

DOCKERFILE = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
COMPOSE = (REPO_ROOT / "compose.yaml").read_text(encoding="utf-8")
IGNORE = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").split()


def test_multi_stage_slim_base() -> None:
    stages = re.findall(r"^FROM (\S+) AS (\w+)$", DOCKERFILE, flags=re.MULTILINE)
    assert stages == [("python:3.12-slim", "build"), ("python:3.12-slim", "runtime")]
    assert "COPY --from=build /wheels /wheels" in DOCKERFILE


def test_runtime_is_non_root_without_dev_dependencies() -> None:
    runtime = DOCKERFILE.split("AS runtime", 1)[1]
    assert re.search(r"^USER seisgate$", runtime, flags=re.MULTILINE)
    assert "[dev]" not in DOCKERFILE and "pytest" not in DOCKERFILE
    assert 'CMD ["uvicorn", "seisgate.api.app:create_app", "--factory"' in runtime


def test_health_check_targets_health() -> None:
    assert "HEALTHCHECK" in DOCKERFILE and "http://127.0.0.1:8000/health" in DOCKERFILE


def test_no_credentials_anywhere() -> None:
    for text in (DOCKERFILE, COMPOSE):
        active = [line for line in text.splitlines() if not line.strip().startswith("#")]
        joined = "\n".join(active).lower()
        for word in ("password", "x-provider", "token", "secret"):
            assert word not in joined, word
    assert "SEISGATE_MAX_UPLOAD_BYTES" in COMPOSE  # settings shown as commented examples


def test_dockerignore_keeps_the_context_small() -> None:
    for entry in (".git", ".venv", "tests", "tools", "docs", "**/__pycache__"):
        assert entry in IGNORE, entry
