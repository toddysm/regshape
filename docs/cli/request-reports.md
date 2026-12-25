# Command-line request reports

<!-- doc-type: reference -->

Supported transfers emit **Pull request report** or **Push request report** only
with the leaf option `--request-report`. Reports go to standard error (stderr),
after progress, existing telemetry, results/errors and deferred warnings.
The default is off, including noninteractive runs: no report collector, private
spool, report export or report log entry is created. This contract applies to
**unreleased 0.2 development builds**.
Check installed help; the published 0.1.1 package does not provide this contract.
Scripts must inspect the exit status, not treat any stderr text as failure.

See the [workflow guide](../guides/request-reports.md) and
[Python library/schema reference](../library/request-reports.md).

## Operation coverage

| Command | Library entry points | Recorded remote activity |
| --- | --- | --- |
| [`artifact pull`](../../specs/cli/artifact.md) | `pull_artifact` | Root/descendant indexes and manifests, subjects, config/content, auth/ranges/retries/redirects actually used. |
| [`config get`, `layer get`](../../specs/cli/components.md) | `download_config`, `download_layer` | Selection manifests and only the selected component's requests. |
| [`blob get`](../../specs/cli/blob.md) | `get_blob`, `get_blobs` | Full/ranged/batch requests and existing prerequisite HEADs. |
| [`manifest get`](../../specs/cli/manifest.md) | `get_manifest`, `download_manifest` | Actual GET/selection/helper calls, no report-only HEAD. |
| [`manifest put`](../../specs/cli/manifest.md) | `push_manifest` | PUT, authentication, configured retries and actual redirects. |
| [`layout push`](../../specs/cli/layout-push.md) | `push_layout`, `execute_layout_push` | Directory/archive graph, existence HEADs, upload POST/PATCH/PUT and dependency/root publication. |
| [`docker push`](../guides/docker-desktop-integration.md) | `push_image` | Registry traffic from shared layout execution; local daemon traffic is excluded. |
| [`blob upload`](../../specs/cli/blob.md) | `upload_blob`, `upload_blob_stream`, `upload_blob_stream_result`, `upload_blob_chunked`, `upload_blob_chunked_result` | Initiation, data/chunks, commit and actual retries/redirects, plus offset-recovery status GETs and `range_restart` resends. |
| [`blob mount`](../../specs/cli/blob.md) | `mount_blob`, `mount_blob_result` | Mount POST; fallback only if actually performed by the caller. |

All dispatched methods are retained verbatim, including GET/HEAD/POST/PUT/PATCH,
DELETE/OPTIONS and custom method tokens inside a supported scope. This does
**not** automatically enable standalone head/info, list/delete, authentication
login, local export or inspection reports. Embedded/shared assets do not invent
requests. `layout push --dry-run --request-report` produces an honest zero-request report without
constructing a registry client. Its preview is emitted inside the report scope
and contributes to whole-operation elapsed, as can scope-local progress output.
A preflight-only failure before scope acquisition
retains its normal error without allocating report storage.

## Options and destinations

The six common telemetry controls (`--telemetry-verbosity`/`-tv`,
`--telemetry-format`, `--time-methods`, `--time-scenarios`, `--debug-calls` and
`--metrics`), plus `--unsafe-urls`, are leaf-command options, including on `docker push`. The table also
covers the independent `--request-report` flag, `--no-progress`,
command-result `--json` and root `--log-file`.
Root `--log-file` goes **before** the command group.

| Option | Default | Meaning |
| --- | --- | --- |
| `--request-report` | Off | Collect and print the detailed report on supported transfers. No environment or persistent default. Does not enable other telemetry. |
| `--telemetry-verbosity 0\|1\|2`, `-tv` | `1` | Zero overrides report opt-in and other telemetry without acquiring a collector. Levels 1 and 2 permit explicitly requested reports and retain every request, not a sample. |
| `--telemetry-format text\|json` | `text` | Selects the format, not enablement: an opted-in text report or one consolidated schema-2 `request_report` JSON event per top-level library invocation on stderr/enabled log, with required safe/unsafe `url_redaction` provenance. |
| `--unsafe-urls` | Off | Explicit per-invocation raw URL diagnosis, including enabled logs. Warns before capture; may leave credential-bearing private spool files after abrupt exit. No alias, environment default, new report coverage or implicit debug/logging/transport changes. Verbosity zero suppresses it. |
| `--no-progress` | Off, where offered | Suppresses animation only; does not enable or suppress an opted-in report. |
| `--json` | Off, where offered | Selects the existing command-result schema on stdout; does not select/suppress the report. |
| Root `--log-file PATH` | None | Appends enabled diagnostics and explicitly requested reports to a log as well as stderr. Does not enable report collection. An explicitly configured telemetry log can still be opened/created without reports. |
| `--time-methods` | Off | Independent decorated Python method timings. |
| `--time-scenarios` | Off | Independent workflow timing/scenario summaries. |
| `--debug-calls` | Off | Immediate eligible request/response details, not the consolidated report. |
| `--metrics` | Off | Legacy aggregate diagnostics; not authoritative physical-hop/body-completion accounting. |

```bash
regshape artifact pull -a registry.example/team/app:latest -o ./app-layout

regshape artifact pull -a registry.example/team/app:latest -o ./reported-layout \
  --request-report

regshape --log-file requests.jsonl artifact pull \
  -a registry.example/team/app:latest -o ./json-layout \
  --json --request-report --telemetry-format json --no-progress

regshape layout push -p ./app-layout -d registry.example/team/app:latest \
  --chunked --request-report --telemetry-format json

regshape docker push --image app:latest --artifact registry.example/team/app:latest \
  --request-report --time-methods --time-scenarios --metrics --debug-calls
```

Use fresh pull destinations, an accessible registry and valid stored credentials.
For `docker push`, a local daemon image is required. `--request-report` is offered
only on the covered transfer leaves, not standalone head/list/delete/login leaves.

### Migration from automatic development-build reports

Earlier 0.2 development builds emitted reports automatically at verbosity 1/2.
Add `--request-report` to scripts that consume those diagnostics; the report
schema and existing result schemas are unchanged. Remove the old `-tv 0`
workaround when you want independent debug/timing/metrics without a report.
Format, verbosity, `--unsafe-urls` and root `--log-file` alone do not enable
reports. Normal results, progress, warnings, errors and operation exit behavior
remain; sole report failures can affect exit status only when reporting is enabled.

For private diagnosis only, append `--unsafe-urls` after the leaf command:

```bash
regshape manifest get -a registry.example/team/app:latest \
  -o ./manifest.json --request-report --unsafe-urls
regshape auth login --registry registry.example --debug-calls --unsafe-urls
regshape tag list -a registry.example/team/app --debug-calls --unsafe-urls
```

Unsafe text reports say `URL disclosure: unsafe (credentials may be present)`;
JSON retains `"url_redaction":"unsafe"`. The exact warning and, for collectors,
owned private directory/PID precede raw capture. Debug-only leaves have no
spool. Treat terminal output, exports, enabled logs and crash-orphan spools as
secrets. See [Python mode matching and targeted orphan cleanup](../library/request-reports.md#explicit-unsafe-url-diagnosis).
Removing a warning never sanitizes stored URLs.

`--unsafe-urls` has no short alias and no environment/configuration-file default.
Placing it before the leaf (for example `regshape --unsafe-urls ...`) is a usage
error. `--request-report --unsafe-urls -tv 0` acquires no report collector and
emits no unsafe telemetry warning/output; normal results/errors and any
independently configured log-file open/close policy remain. On a debug-only
leaf the unsafe flag changes only already-enabled URL diagnostics, not report
coverage. It never changes authentication, redirect authorization, retries,
upload replay or transport security.

Unsafe URL-valued headers follow the selected URL mode, but authorization/
cookie/token headers, opaque header attributes, raw body previews, local
filesystem labels and operation-error messages remain protected. Functional
command payloads are not scrubbed. See the [worked safe/unsafe examples](../guides/request-reports.md#recognize-retained-and-redacted-url-components)
and [private read-only diagnosis](../guides/request-reports.md#diagnose-an-unknown-provider-route-privately).

Raw manifest/blob stdout and existing result files/schemas stay unchanged.
Report JSON is **diagnostics, not result JSON**. JSON telemetry is a
newline-delimited stream; other diagnostic events can precede the report and
ordinary warnings/errors can also appear on stderr. Do not load an entire
append log as one standalone JSON document or assume every stderr line is JSON.
Use [direct Python export](../library/request-reports.md#collect-and-export-from-python)
when a standalone report document is needed.

### Group heading colors

On terminals, text report headings reuse the
[download-progress palette](../guides/live-transfer-progress.md): index values
are bright magenta, manifests bright cyan, configs bright yellow, and layers,
generic blobs and non-image content bright blue. Only the value after `Group: `
is colored, including its full digest; the prefix, group contents, report title
and summary retain the terminal's default foreground, not forced white.

Classification comes from library metadata, not heading names or URLs. A shared
digest keeps its first retained group kind while all reference roles remain
listed. Unknown and authentication groups stay default-colored. A nonempty
`NO_COLOR` disables colors; redirected output, diagnostic logs, persisted report
data and JSON remain free of terminal color escapes, even with Click color forced.
`--no-progress` does not suppress these opted-in report headings.

Text reports label `URL disclosure: safe` immediately below the title.
Version-1-only report consumers must reject schema 2 until upgraded; missing
or unknown version-2 disclosure mode is invalid, not implicitly safe. See the
[schema and migration contract](../library/request-reports.md#schema-version-2).

Logs must not alias download outputs or upload sources, including symlinks/hard
links. Directory layout pushes, including dry runs, require logs outside the
source; an existing outside log must have exactly one hard link. Archive sources
use file-alias guards. Existing telemetry closes its owned log before results;
the report adapter reopens the healthy path in append mode and closes only its
owned handle. Failed destinations are not reopened/retried. For full ownership
details, see [telemetry](../library/telemetry.md#automatic-command-line-request-reports).

## Exit behavior and recovery

A primary operation error or cancellation retains its original exception and
nonzero exit behavior. Available reports follow worker drainage and progress
finalization, including on failure. A sole collection/export/cleanup failure
makes an otherwise successful command exit nonzero; completed output or an
acknowledged push is **not rolled back**. Final result-output failures also
exit nonzero; healthy diagnostic destinations can still receive the report.
Broken sinks are not retried, so failed output can be partial or absent.

Treat operation `outcome`, `collection.complete`, status and body state as
different facts. An asset 401 stays an asset; actual token/probe calls belong to
**Authentication**. A HEAD 404 with `missing_blob` may be normal push preparation.
Nulls/`Unknown` do not mean zero. A lost final PUT response can mean uncertain
publication even if the server committed: verify the destination before retrying,
without assuming a report performed a probe or rollback.

Report storage requires native Linux/macOS safety primitives. On another
platform omit `--request-report` for commands otherwise supported there; this does not bypass
separate native-filesystem restrictions on artifact/layout/component operations.
See [limits and compatibility](../library/request-reports.md#privacy-limits-and-compatibility)
and [troubleshooting](../guides/request-reports.md#failure-cancellation-and-incomplete-collection).
For a reviewed rollback without `--unsafe-urls`, Click reports
`No such option: --unsafe-urls` with usage exit **2** before the operation.
Remove the flag only when accepting that reviewed build's conservative
diagnostics, or pin a reviewed supporting version. Never automatically replay
a transfer after an option/API error; see
[rollback and Python caller recovery](../library/request-reports.md#security-preserving-rollback-and-caller-recovery).
