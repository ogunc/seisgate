PYTHON ?= python

.PHONY: install test test-live lint api

install:
	$(PYTHON) -m pip install -e ".[dev]"

test:
	$(PYTHON) -m pytest

test-live:
	$(PYTHON) -m pytest -m live

lint:
	$(PYTHON) -m ruff check .
	$(PYTHON) -m ruff format --check .
	$(PYTHON) -m mypy src tools

api:
	seisgate api
