PYTHON ?= 3.13

.PHONY: sync lock-check lint format format-check typecheck test build smoke smoke-systemd check

sync:
	uv sync --locked --python $(PYTHON)

lock-check:
	uv lock --check

lint:
	uv run --locked ruff check src scripts tests

format:
	uv run --locked ruff format src scripts tests

format-check:
	uv run --locked ruff format --check src scripts tests

typecheck:
	uv run --locked ty check

test:
	rm -f .coverage .coverage.*
	uv run --locked coverage run -m unittest discover -q
	uv run --locked coverage combine
	uv run --locked coverage report

build:
	rm -rf dist
	uv build --no-sources

smoke:
	scripts/smoke.sh --python $(PYTHON)

smoke-systemd:
	scripts/smoke.sh --offline --systemd --python $(PYTHON)

check: lock-check lint format-check typecheck test build smoke
