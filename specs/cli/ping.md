# CLI: `ping`

## Overview

The top-level `regshape ping` command performs `GET /v2/` against a target registry to verify connectivity, authentication, and OCI Distribution API support. This is a connectivity check command — it does not operate on repositories or images.

Credentials are resolved automatically from the credential store populated by `regshape auth login`.

## Usage

```
regshape ping --registry <registry> [--json]
```

## Arguments

None.

## Options

| Option | Short | Type | Default | Description |
|--------|-------|------|---------|-------------|
| `--registry` | `-r` | string | required | Registry hostname (e.g. `ghcr.io`, `localhost:5000`) |
| `--json` | | flag | false | Output as JSON |
| `--help` | | flag | false | Show command help and exit |

## Diagnostic options

| Option | Description |
|--------|-------------|
| `--unsafe-urls` | Disable URL redaction in diagnostic output, including logs. **Warning: can print live credentials and signed access tokens.** |
| `--telemetry-verbosity INTEGER`, `-tv` | Telemetry verbosity: `0` off, `1` normal, `2` verbose |
| `--telemetry-format [text\|json]` | Telemetry output format: `text` or `json` |
| `--metrics` | Display aggregate performance metrics |
| `--debug-calls` | Print request/response headers for each HTTP call |
| `--time-scenarios` | Print execution time for multi-step workflows |
| `--time-methods` | Print execution time for individual method calls |

## Protocol Flow

```
Client                          Registry
  |                                |
  |--- GET /v2/  ----------------->|
  |<-- 200 OK + headers ----------|
```

The `GET /v2/` endpoint is the OCI Distribution Spec API version check. A `200 OK` response confirms the registry is reachable and speaks the Distribution API. The response may include a `Docker-Distribution-API-Version` header (typically `registry/2.0`).

### Behavior by HTTP Status

| Status | Interpretation | Result |
|--------|---------------|--------|
| `200` | Registry reachable and authenticated | Reachable result; exit code 0 |
| `401` | Authentication required or failed | Reachable result with a login hint; exit code 0 |
| `403` | Authentication required or denied | Raw HTTP response is an error; exit code 1 |
| Other 4xx/5xx | Registry responded but endpoint unsupported | Error; exit code 1 |
| Connection error / timeout | Registry unreachable | Error; exit code 1 |

Transport authentication errors are reported as reachable with a login hint
and exit code 0, even when their diagnostic mentions a token-server HTTP 403.
Local credential-construction failures exit 1 and are not reported as
reachable, authentication-required results.

### Latency Measurement

Round-trip latency is reported in milliseconds. Transport authentication
errors provide no response metadata: status, API version, and latency are
unknown. No status code is inferred from the error text.

## Examples

```bash
# Basic ping
regshape ping --registry ghcr.io

# Ping with JSON output
regshape ping --registry ghcr.io --json

# Ping an insecure (HTTP) registry
regshape --insecure ping --registry localhost:5000
```

## Output Format

### Plain text (default)

Success:

```
Registry ghcr.io is reachable
  API Version: registry/2.0
  Latency:     42ms
```

Failure (non-200 response):

```
Error: Registry ghcr.io is not reachable: HTTP 503
```

Failure (connection error):

```
Error: Registry ghcr.io is not reachable: Connection refused
```

HTTP 401 or transport authentication error (exit code 0):

```
Registry ghcr.io is reachable
  Note: Registry requires authentication. Run 'regshape auth login' to configure credentials.
```

Raw HTTP 403 response (exit code 1):

```
Error: Registry ghcr.io is not reachable: HTTP 403
```

### JSON (`--json`)

Success:

```json
{
  "registry": "ghcr.io",
  "reachable": true,
  "status_code": 200,
  "api_version": "registry/2.0",
  "latency_ms": 42.3
}
```

Failure:

```json
{
  "registry": "ghcr.io",
  "reachable": false,
  "error": "HTTP 503"
}
```

HTTP 401 authentication required:

```json
{
  "registry": "ghcr.io",
  "reachable": true,
  "api_version": null,
  "latency_ms": null,
  "note": "Registry requires authentication",
  "error": "Registry ghcr.io requires authentication : HTTP 401"
}
```

Authentication JSON keeps API version and latency null and omits the HTTP
status. JSON output does not include an `auth_required` field.

A raw HTTP 403 response instead retains the failure schema with
`"reachable": false` and `"error": "HTTP 403"` (exit code 1). A transport
authentication error retains the auth schema and exit code 0 even if its
diagnostic mentions a token-server 403; no registry status is guessed from
that text.

## Exit Codes

| Code | Meaning |
|------|---------|
| 0 | HTTP 200, HTTP 401 or a transport authentication error with the login hint |
| 1 | Raw HTTP 403, other unsuccessful HTTP response, transport error, or local credential-construction failure |
| 2 | Usage error, including a missing required `--registry` |

## Error Messages

| Scenario | Message |
|----------|---------|
| Connection refused | `Error: Registry <host> is not reachable: Connection refused` |
| DNS resolution failed | `Error: Registry <host> is not reachable: Name resolution failed` |
| Timeout | `Error: Registry <host> is not reachable: <original transport diagnostic>` |
| HTTP 401 or transport authentication error | `Registry <host> is reachable` followed by the login hint above |
| Raw HTTP 403 | `Error: Registry <host> is not reachable: HTTP 403` |
| Other non-200 HTTP status | `Error: Registry <host> is not reachable: HTTP <code>` |
