PYTHON ?= 3.13

.PHONY: help sync lint format typecheck test check clean

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-10s %s\n", $$1, $$2}'

sync: ## Install dependencies from uv.lock
	uv sync --locked --python $(PYTHON)

lint: ## Run ruff linter and format check
	uv run --locked ruff check src tests
	uv run --locked ruff format --check src tests

format: ## Format code with ruff
	uv run --locked ruff format src tests

typecheck: ## Run ty type checker
	uv run --locked ty check

test: ## Run test suite
	uv run --locked pytest

check: lint typecheck test ## Run lint, typecheck, and tests

clean: ## Remove build and cache artifacts
	rm -rf dist build .ruff_cache .pytest_cache
