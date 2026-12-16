# Architecture

## Contract parsing and validation

`config.models` contains Pydantic v2 models with `extra="forbid"`. YAML is
loaded with `yaml.safe_load`, limited to 1 MiB, and then validated as a
`Contract`. `config.loader.validate_semantics` performs a second pass for:

- Contract and variable names, reserved built-ins, and step IDs.
- Duplicate IDs, capture names, capture collisions, and download names.
- Strict placeholder syntax and availability from declared variables, built-ins,
  and earlier captures only.
- Strict `${ENV_NAME}` syntax and required environment-name collection.
- Allowed-host syntax, dotted JSON paths, and multipart-file existence, file
  type, and size.
- Earlier-download references for archive assertions.
- PostgreSQL `SELECT`/`WITH` queries without semicolons.

Validation errors are collected where possible and reported as dotted
locations. The contract models use a discriminated union on the step `type`
field.

## Variable resolution and redaction

`${ENV_NAME}` is the only environment interpolation form. A
`VariableSpec.secret` value overrides the default secret rule; without an
override, a string containing `${` is secret. The built-ins are `run_id` and
`started_at`.

`{{ name }}` is the only contract-expression form. Attribute access, filters,
calls, and other expressions are rejected. A single placeholder preserves its
native scalar type; a placeholder embedded in a larger string is rendered as
text. `None` cannot be embedded in a larger string.

`Redactor` replaces secret occurrences longest-first, masks URL userinfo
passwords, and recursively redacts values. Sensitive header values are never
stored: evidence keeps header names only. Evidence bodies and error messages
are bounded before reporting.

## Safety preflight

Preflight first parses every allowlist entry without resolving unused names.
The environment-check URL is then requested and its JSON dotted-path value
must equal the configured scalar exactly. Any mismatch, invalid JSON, network
failure, or safety refusal fails closed.

For each actual URL, `HostPolicy` requires HTTP or HTTPS, an allowlist match,
and resolution to addresses that are loopback, private, or link-local.
Global, unspecified, multicast, and reserved addresses are refused. This
check is applied to every request and redirect hop.

## Step execution

`Runner` creates a `StepContext` containing the scope, redactor, HTTP client,
clock, host policy, artifact directory, and injected database/object-storage
adapters. Steps execute sequentially.

Statuses are `passed`, `failed`, `error`, `skipped`, and `safety_refused`.
Execution or safety errors cause all later steps to be skipped. A failed
assertion does not stop later steps. Captures are added only after a passing
step; the runner restores the previous scope when a step does not pass.
Archive assertion errors are represented at assertion level while the archive
step is reported as failed so later steps can continue.

## Adapters

The HTTP adapter uses HTTPX with manual same-host redirect handling, bounded
stream reads, five-second connect/pool timeouts, per-step read/write
timeouts, and a maximum of five redirects.

The PostgreSQL adapter accepts PostgreSQL URLs, forces the `psycopg` driver,
binds parameters separately from SQL text, executes `SET TRANSACTION READ
ONLY`, sets `default_transaction_read_only=on`, and applies a 30,000 ms
statement timeout. Queries must begin with `SELECT` or `WITH` and contain no
semicolon. It fetches one extra row to detect truncation and returns at most
`max_rows`.

The S3 adapter constructs a path-style, SigV4 client and invokes only
`head_object`. Missing objects return false; access, endpoint, and bucket
errors are execution errors.

## Report generation

One validated `Report` model feeds both JSON serialization and the Jinja2
HTML template. The HTML environment uses autoescaping and `StrictUndefined`.
The template is a single file with inline CSS, no JavaScript, and no external
resources.

## Why the fixture is separate

`examples/reference_app` is a disposable FastAPI application used to exercise
the engine against real PostgreSQL and S3-compatible services. It is not part
of the probe runtime and intentionally contains only the lifecycle behaviour
needed by the integration and E2E tests.
