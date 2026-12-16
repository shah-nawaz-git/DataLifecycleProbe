# DataLifecycleProbe

Contract-test user data from export through erasure.

## The problem

User-data lifecycle flows cross API endpoints, relational databases, and object
storage. An export can omit an attachment while the API still reports success,
or an erasure can remove a user while retaining an email address or object.

These regressions are often silent. Teams commonly exercise the flow by hand,
which makes repeatable checks, evidence, and safe target selection difficult.

## A simple example lifecycle

The reference contract creates a uniquely named user, creates an order, uploads
an attachment, requests and downloads an export, checks its archive contents,
deletes the user, waits for deletion, and checks:

1. The user and file records are gone.
2. Orders remain and are anonymized.
3. The audit event remains.
4. The uploaded attachment is gone from object storage.

## What DataLifecycleProbe does

- Loads strict YAML contracts and validates their semantics before execution.
- Resolves `${ENV_NAME}` values and renders strict `{{ name }}` placeholders.
- Runs an environment-marker preflight before other HTTP requests.
- Applies allowlist, private-address, redirect, response-size, archive, and
  read-only database protections.
- Executes HTTP, polling, download, archive, PostgreSQL, and S3 assertions.
- Produces versioned JSON and self-contained HTML reports.
- Redacts configured secrets from evidence, errors, reports, and CLI output.

## What it does not do

- It is not a GDPR, legal-certification, or compliance-certification product.
- It is not a production deletion tool.
- It does not perform cleanup or remediation.
- It has no dashboard, plugin system, user-supplied hooks, AI, or telemetry.
- It does not support MySQL, SQLite, MongoDB, Redis, search indexes, caches,
  message brokers, or browser automation.
- It does not target production systems by default or provide override flags
  for safety checks.

## Architecture overview

The architecture is described in [docs/architecture.md](docs/architecture.md).

```text
src/data_lifecycle_probe/
  config/       strict models and semantic loader
  engine/       variables, redaction, limits, runner, context
  safety/       host policy and preflight
  steps/        HTTP, polling, download, archive, PostgreSQL, S3
  adapters/     HTTPX, PostgreSQL, and boto3 boundaries
  reporting/    report models, JSON, HTML, template
```

## Quick start

### Prerequisites

- Python 3.12 or newer
- `uv`
- Docker Compose

### Install and start the fixture

```bash
uv sync --all-groups
docker compose up -d --build
cp .env.example .env
set -a; . ./.env; set +a
```

PowerShell:

```powershell
Get-Content .env | Where-Object { $_ -and -not $_.StartsWith("#") } |
  ForEach-Object {
    $name, $value = $_ -split "=", 2
    [Environment]::SetEnvironmentVariable($name, $value)
  }
```

Run the intentionally buggy fixture:

```bash
REFERENCE_APP_DEFECTS=export_missing_attachment,deletion_retains_email,deletion_leaves_object \
  docker compose up -d --build reference-app
uv run lifecycle-probe run examples/contracts/reference-lifecycle.yml \
  --output ./lifecycle-probe-runs
```

This exits `1` and reports these failed assertion IDs:

```text
verify_export:required_entry:attachments/sample-document.txt
verify_order_anonymized:expect
verify_object_deleted:exists
```

Run the fixed fixture:

```bash
REFERENCE_APP_DEFECTS= docker compose up -d --build reference-app
uv run lifecycle-probe run examples/contracts/reference-lifecycle.yml \
  --output ./lifecycle-probe-runs
```

This exits `0`. Stop the disposable services with:

```bash
docker compose down -v
```

## Example contract excerpt

```yaml
version: 1
name: reference-lifecycle
safety:
  allowed_hosts: [localhost, 127.0.0.1, reference-app, postgres, minio]
  environment_check:
    url: "{{ base_url }}/health"
    json_path: environment
    equals: test
variables:
  base_url: {value: "${DLP_BASE_URL}", secret: false}
  database_url: "${DLP_DATABASE_URL}"
steps:
  - id: create_user
    type: http
    request:
      method: POST
      url: "{{ base_url }}/users"
      json:
        email: "probe-{{ run_id }}@example.test"
        name: "Lifecycle Probe {{ run_id }}"
    expect_status: 201
    capture: {user_id: id, user_email: email}
  - id: download_export
    type: download
    url: "{{ base_url }}{{ export_url }}"
    output_name: export.zip
  - id: verify_export
    type: archive_assert
    artifact_from: download_export
    required_entries: [manifest.json, profile.json, orders.json]
```

The complete executable example is
[`examples/contracts/reference-lifecycle.yml`](examples/contracts/reference-lifecycle.yml).

## Reports and exit codes

Each run writes:

```text
lifecycle-probe-runs/<run-id>/
  artifacts/
  report.json
  report.html
```

`report.json` has `schema_version: 1` and top-level keys:
`schema_version`, `tool`, `contract`, `run_id`, `started_at`, `finished_at`,
`duration_ms`, `target`, `status`, `preflight`, `summary`, `steps`, and
`artifacts`. The HTML report is self-contained, autoescaped, and contains no
JavaScript or external resources.

Exit codes are:

- `0`: run passed.
- `1`: the run completed but an assertion failed.
- `2`: configuration, execution, or safety handling prevented a normal
  assertion result.

Status vocabulary is `passed`, `failed`, `error`, `skipped`, and
`safety_refused`. An assertion mismatch is data and produces `failed`; an
execution problem such as a network error or malformed archive produces
`error`; a safety policy or preflight refusal produces `safety_refused`.

## Safety model

Contracts are validated strictly, preflight checks the environment marker,
hosts are allowlisted and resolved privately at use time, and requests and
archives are bounded. PostgreSQL checks are read-only and S3 checks use
`head_object` only. See [docs/safety-model.md](docs/safety-model.md).

## Testing

Unit tests:

```bash
uv run pytest tests/unit --cov=data_lifecycle_probe
```

Integration and E2E tests with Compose:

```bash
docker compose up -d --build
DLP_TEST_SERVICES=1 uv run pytest tests/integration tests/e2e -v
```

For non-Compose services, use the `DLP_TEST_*` variables documented in the
test configuration. Quality gates are:

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy src
uv run pytest tests/unit --cov=data_lifecycle_probe --cov-report=term-missing
uv run pip-audit
uv run lifecycle-probe validate examples/contracts/reference-lifecycle.yml
```

## Current limitations

- PostgreSQL and S3-compatible object storage are the supported persistence
  systems.
- ZIP is the supported archive format.
- JSON selection is a dotted path with equality assertions; regex, contains,
  and numeric comparison operators are not available.
- Steps execute sequentially. Contracts have no conditionals or loops.
- Captured values are treated as non-secret values.
- The fixture's export and deletion jobs are synchronous and deterministic.
- HTTP redirects must remain on the same host and scheme.
- The Compose demonstration is not exercised on Windows CI runners.

## Future improvements

The following are not available in V1:

- Additional relational databases.
- Search-index and cache verification.
- Message-broker and background-job adapters.
- Browser-driven lifecycle flows.
- Additional object-storage providers.
- A carefully designed adapter SDK.
- CI annotations and richer machine-readable integrations.
- Optional web-based report browsing.
- Compliance-control mapping maintained separately from technical assertions.

License: MIT.
