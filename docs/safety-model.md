# Safety model

## Trust boundaries

The contract author is trusted to describe a target but is not allowed to
execute code through a contract. Target applications are untrusted input:
HTTP responses, redirects, response bodies, downloaded archives, database
values, and object-store errors are all handled as untrusted data.
Environment variables may contain secrets and are never treated as contract
code.

## Supported environments

The intended targets are local, CI, and disposable environments. There are no
override flags for the safety checks. A target must be allowlisted, resolve at
use time only to loopback, private, or link-local addresses, and return the
configured exact environment marker. An unused allowlist entry is parsed but
not resolved until used.

## Read-only invariants

PostgreSQL has two complementary protections:

1. The adapter sets `statement_timeout=30000`,
   `default_transaction_read_only=on`, and executes `SET TRANSACTION READ
   ONLY`.
2. Contract queries must begin with `SELECT` or `WITH` and contain no
   semicolon. Parameters are bound separately.

The reference fixture also creates a `probe_readonly` role with SELECT-only
permissions. The adapter's transaction protection remains important even when
the connection role has broader privileges.

S3 checks invoke `head_object` only. The fixture uses separate admin and
probe-readonly credentials; the probe credential cannot upload or delete.

## Credential handling

Credentials are supplied through environment variables or contract variables.
They are registered with the redactor even when a contract contains a literal
S3 secret or connection string. Secrets are not printed in CLI output, error
messages, JSON reports, or HTML reports.

The Compose and `.env.example` credentials are fixture-only credentials for a
disposable local environment. They must not be reused for any other system.

## Report redaction

HTTP evidence stores header names, not header values. Body excerpts are limited
and redacted. Error messages are redacted and truncated to 2000 characters;
stack traces are not reported. Captured values are currently recorded as
non-secret redacted strings. This means a capture itself should not be used
for credentials or other values that must remain secret.

## Archive protections

Archives are inspected without extraction. Entry names are rejected when they
are absolute, contain traversal segments, or contain NUL. Entry count,
per-entry size, total uncompressed size, compression ratio, and JSON-entry
size are bounded.

## HTTP protections

HTTP requests use bounded streamed reads, connect and pool timeouts, per-step
read/write timeouts, a response-size limit, a download-size limit, and a
five-hop redirect limit. Redirects must remain on the same scheme and host.
The host policy is checked before every request and redirect hop.

## Contract boundaries

Contracts are read with YAML `safe_load`. They cannot execute shell commands,
Python hooks, templates, plugins, or arbitrary expressions. There is no
telemetry.

## Non-goals

DataLifecycleProbe is not a legal-certification product, production deletion
tool, remediation tool, dashboard, browser automation framework, or general
database migration system. It does not support production targets by
disabling safety checks.

## Reporting a vulnerability

See [SECURITY.md](../SECURITY.md). Do not include secrets or sensitive target
data in a report.
