# Contract reference

Contracts are YAML mappings. Unknown fields are rejected. YAML is read with
`safe_load` and the file must be no larger than 1 MiB.

## Top-level fields

| Field | Type | Required/default | Validation |
|---|---|---|---|
| `version` | literal `1` | required | Other versions are rejected. |
| `name` | string | required | `^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$`. |
| `safety` | mapping | required | Must contain both fields below. |
| `variables` | mapping | optional, `{}` | Names are lowercase identifiers, at most 64 characters. |
| `steps` | list | required | At least 1 and at most 200 steps. |

### Safety

`allowed_hosts` is a non-empty list of hostnames or IP literals. An entry may
be `host` or `host:port` (IPv6 literals may use brackets). Wildcards, paths,
invalid ports, whitespace, and malformed hostnames are rejected. Entries are
checked syntactically during validation; resolution occurs when a target is
actually used.

`environment_check` is required:

```yaml
environment_check:
  url: "{{ base_url }}/health"
  json_path: environment
  equals: test
```

`url` is a string and may contain variables. `json_path` is a dotted path.
`equals` is a scalar (`str`, `int`, `float`, `bool`, or null). Preflight
requires the response to be HTTP 200 JSON whose selected value equals it.

## Variables and placeholders

A variable is a string, number, boolean, or:

```yaml
token:
  value: "${DLP_TOKEN}"
  secret: true
```

`secret` is optional. `true` marks a value secret; `false` opts out; when
omitted, a string containing `${` is secret. Environment placeholders must
match `^[A-Z][A-Z0-9_]*$`. Variables cannot contain `{{`.

The only contract expression grammar is `{{ name }}`, where `name` matches
`^[a-z][a-z0-9_]*$`. The built-ins are `run_id` and `started_at`. Unknown
names, later captures, step IDs, attribute access, filters, calls, and other
expressions are rejected. A single placeholder preserves its native scalar
type; a placeholder in a larger string is rendered as text.

## Dotted JSON paths

Paths contain non-empty segments matching `[A-Za-z0-9_-]+`, separated by dots.
There are no wildcards or functions. Examples:

```text
status
0.count
items.0.id
```

For dictionaries, each segment is a key. For lists, each segment must be a
non-negative in-range integer.

## HTTP request specification

```yaml
request:
  method: POST
  url: "{{ base_url }}/users"
  headers: {Authorization: "Bearer {{ token }}"}
  json: {name: "Probe"}
```

`method` is required and is one of `GET`, `POST`, `PUT`, `PATCH`, `DELETE`, or
`HEAD`. `url` is required. `headers`, `json`, `form`, and `multipart` are
optional. At most one body form may be supplied. String leaves in URL,
headers, JSON, and form values are rendered. Multipart values are paths
relative to the contract directory and are not rendered.

## Step types

### `http`

Required fields are `id`, `type: http`, `request`, and `expect_status`.
`expect_status` is an integer or list with every value from 100 through 599.
`capture` is an optional mapping of names to JSON paths. `timeout_seconds`
defaults to 30 and is greater than 0 and at most 120.

HTTP steps do not create assertions. An unexpected status is an execution
error.

### `poll`

Required fields are `id`, `type: poll`, `request`, and `until`.
`expect_status` defaults to 200 and uses the same 100–599 bounds. Poll
requests cannot have JSON, form, or multipart bodies. `until` contains
`json_path` and scalar `equals`. `interval_seconds` defaults to 1.0 and is
between 0.05 and 60. `timeout_seconds` defaults to 30 and is at most 600.
`capture` is optional and is taken from the satisfying response.

### `download`

Required fields are `id`, `type: download`, `url`, `output_name`, and
`expect_status` (default 200). `headers` is optional. `output_name` must match
`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`; it cannot contain separators or start
with a dot. `max_bytes` defaults to 50 MiB and is between 1 and 256 MiB.
Output names must be unique.

```yaml
- id: download_export
  type: download
  url: "{{ base_url }}/export.zip"
  output_name: export.zip
```

### `archive_assert`

Required fields are `id`, `type: archive_assert`, `artifact_from`, and at
least one non-empty assertion list. `artifact_from` must name an earlier
`download` step.

`required_entries` is a list of exact ZIP entry names. `json_assertions` is a
list of `{entry, path, equals}` mappings. Invalid JSON, invalid UTF-8, missing
JSON paths, and oversized JSON entries are assertion-level errors. A step with
failed or errored assertions is reported as `failed`, not `error`, so later
steps continue.

### `postgres_assert`

Required fields are `id`, `type: postgres_assert`, `connection`, `query`,
`expect`, and optional `parameters` (default `{}`) and `max_rows` (default
100, between 1 and 1000).

`expect` contains a dotted `path` and scalar `equals`. The query must begin,
after whitespace, with `SELECT` or `WITH` and contain no semicolon. Parameters
are bound values and are never interpolated into SQL.

```yaml
- id: verify_user_deleted
  type: postgres_assert
  connection: "{{ database_url }}"
  query: "SELECT COUNT(*) AS count FROM users WHERE id = :user_id"
  parameters: {user_id: "{{ user_id }}"}
  expect: {path: "0.count", equals: 0}
```

### `s3_object_assert`

Required fields are `id`, `type: s3_object_assert`, `endpoint_url`,
`access_key`, `secret_key`, `bucket`, `key`, and `exists`. `region` defaults
to `us-east-1`. The step invokes a read-only `head_object` check and creates
the assertion `<step_id>:exists`.

## Captures and assertions

Capture names must be lowercase identifiers of at most 64 characters, unique
across the contract, and cannot collide with variables or built-ins. Captured
values must be scalar and at most 4096 characters. Captures are added only
after a step passes.

Assertion IDs are:

- Archive required entry: `<step>:required_entry:<entry>`
- Archive JSON assertion: `<step>:json:<entry>:<path>`
- PostgreSQL: `<step>:expect`
- S3 existence: `<step>:exists`

HTTP, poll, and download steps do not create assertions.

## Limits

| Constant | Value |
|---|---:|
| `CONTRACT_MAX_BYTES` | 1 MiB |
| `HTTP_CONNECT_TIMEOUT` | 5.0 seconds |
| `HTTP_POOL_TIMEOUT` | 5.0 seconds |
| `HTTP_MAX_RESPONSE_BYTES` | 10 MiB |
| `HTTP_MAX_REDIRECTS` | 5 |
| `DOWNLOAD_HARD_MAX_BYTES` | 256 MiB |
| `CAPTURE_MAX_CHARS` | 4096 |
| `EVIDENCE_BODY_EXCERPT_CHARS` | 2048 |
| `EVIDENCE_MAX_ROWS` | 5 |
| `EVIDENCE_CELL_CHARS` | 200 |
| `ERROR_MESSAGE_CHARS` | 2000 |
| `ZIP_MAX_ENTRIES` | 10,000 |
| `ZIP_MAX_ENTRY_BYTES` | 256 MiB |
| `ZIP_MAX_TOTAL_BYTES` | 512 MiB |
| `ZIP_MAX_RATIO` | 200 |
| `ZIP_MAX_JSON_ENTRY_BYTES` | 16 MiB |
| `MULTIPART_MAX_BYTES` | 10 MiB |
| `POSTGRES_STATEMENT_TIMEOUT_MS` | 30,000 |

The ZIP ratio limit is applied when an entry is larger than 1 MiB and has a
non-zero compressed size.

## Validation errors

Semantic validation includes:

- Duplicate step IDs: `steps.1.id: duplicate step id ...`
- Invalid capture names or collisions: `steps.0.capture.Name: invalid capture name`
- Unknown placeholders: `steps.0.request.url: unknown or unavailable placeholder x`
- Unsupported expressions: `steps.0.request.url: unsupported placeholder expression ...`
- Invalid environment placeholders: `unsupported environment placeholder ${lower}`
- Invalid allowlist entries: `safety.allowed_hosts: invalid allowed host entry: *.local`
- Invalid multipart files: `steps.0.request.multipart.file: file does not exist`
- Invalid archive references: `steps.1.artifact_from: must reference an earlier download step`
- Invalid SQL: `steps.0.query: only SELECT/WITH without semicolons is allowed`
