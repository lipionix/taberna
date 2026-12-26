PYTHON ?= 3.13

.PHONY: help setup sync lock-check docs-sync docs-check mcp-smoke lint format format-check typecheck shellcheck test-fast test build smoke smoke-systemd clean check

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-14s %s\n", $$1, $$2}'

setup: sync ## Install deps, enable git hooks, and verify local tools
	git config core.hooksPath .githooks
	@if command -v curl >/dev/null 2>&1; then echo "curl: $$(command -v curl)"; else echo "WARNING: curl not found (required for live OLX requests)"; fi
	@if command -v shellcheck >/dev/null 2>&1; then echo "shellcheck: $$(command -v shellcheck)"; else echo "NOTE: shellcheck not installed (optional)"; fi

sync: ## Install locked dependencies for PYTHON
	uv sync --locked --python $(PYTHON)

lock-check: ## Verify uv.lock matches pyproject.toml
	uv lock --check

docs-sync: ## Regenerate docs/MCP_REFERENCE.md and tests/mcp_contract.snapshot.json
	uv run --locked python -m scripts.gen_mcp_docs

docs-check: ## Verify MCP reference docs and snapshot match the server
	uv run --locked python -m scripts.gen_mcp_docs --check

mcp-smoke: ## Verify a fresh stdio MCP server (tools, resources, errors, OLX payloads)
	uv run --locked pytest tests/test_contract.py -k test_mcp_stdio_contract_and_olx_edge_payloads

lint: ## Run ruff linter
	uv run --locked ruff check src scripts tests

format: ## Format code with ruff
	uv run --locked ruff format src scripts tests

format-check: ## Verify ruff formatting
	uv run --locked ruff format --check src scripts tests

typecheck: ## Run ty type checker
	uv run --locked ty check

shellcheck: ## Lint shell scripts (requires shellcheck)
	@if command -v shellcheck >/dev/null 2>&1; then shellcheck scripts/*.sh .githooks/pre-commit; else echo "shellcheck not installed; skipping"; fi

test-fast: ## Run fast targeted unit and contract tests via pytest
	uv run --locked pytest tests/test_contract.py tests/test_market.py tests/test_photos.py tests/test_pilot.py tests/test_queue.py tests/test_release.py

test: ## Run full tests with branch coverage (>=90%) via pytest
	rm -f .coverage .coverage.*
	uv run --locked coverage run -m pytest
	uv run --locked coverage combine
	uv run --locked coverage report

build: ## Build sdist and wheel via uv build --no-sources
	rm -rf dist
	uv build --no-sources

smoke: ## Build sdist->wheel and test isolated installation
	scripts/smoke.sh --python $(PYTHON)

smoke-systemd: ## Offline smoke test including temporary systemd user unit
	scripts/smoke.sh --offline --systemd --python $(PYTHON)

clean: ## Remove build and cache artifacts
	rm -rf dist build .coverage .coverage.* .ruff_cache .pytest_cache

check: lock-check docs-check lint format-check typecheck shellcheck test build smoke ## Run full verification suite (no systemd)
