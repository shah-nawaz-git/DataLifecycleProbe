# Contributing

## Local setup

Use Python 3.12 or newer and `uv`:

```bash
uv sync --all-groups
```

## Quality commands

Run the same checks used by CI:

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy src
uv run pytest tests/unit --cov=data_lifecycle_probe --cov-report=term-missing
uv run pip-audit
uv run lifecycle-probe validate examples/contracts/reference-lifecycle.yml
```

## Test categories

Unit tests do not require services:

```bash
uv run pytest tests/unit -q
```

Integration and E2E tests use Compose:

```bash
docker compose up -d --build
DLP_TEST_SERVICES=1 uv run pytest tests/integration tests/e2e -v
```

For services running elsewhere, set the `DLP_TEST_*` variables consumed by
`tests/conftest.py`, including database URLs, S3 endpoint, credentials, and
bucket.

## Scope discipline

The scope and exclusions are documented in [README.md](README.md). New step
types or adapters need a design discussion before implementation. Contracts
must not gain shell, Python, plugin, or scripting hooks.

## Coding conventions

Use Ruff formatting and linting and keep `mypy` strict for `src`. Add
behavioural tests for changes. Do not add `# pragma: no cover` except for a
real `if __name__ == "__main__"` guard.
