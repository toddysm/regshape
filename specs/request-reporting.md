# Push/pull request reporting - locked product and engineering design

<!-- doc-type: reference -->

- Status: owner-approved conversational design, locked on 2026-12-02 UTC;
  owner authorized review fixes and design merge when CI/reviews are clear.
  Runtime and integrated validation delivered through #272-#277; final
  documentation #263 awaits reviewed merge. Not released.
- Tracking: [#254](https://github.com/toddysm/regshape/issues/254).
- Design delivery: [#256](https://github.com/toddysm/regshape/issues/256).
- Author: Toddy Mladenov, with Copilot.
- Planning format: full; product requirements and engineering design are combined.
- Authorization: design, tracking, hosted continuous integration (CI), all review
  fixes and conditional design-PR merge. Subsequent runtime/documentation build
  approvals are recorded in the tracking state comments; release requires
  separate owner approval.

Current user contracts: [workflow/recovery](../docs/guides/request-reports.md),
[command coverage](../docs/cli/request-reports.md),
[collector and schema](../docs/library/request-reports.md), and
[integrated validation evidence](../docs/library/request-report-validation.md).
Historical source-gap observations and locked illustrative samples below are
design evidence, not assertions about current runtime coverage. The delivered
text renderer uses full known digests and seconds at microsecond precision.

The quiet-default follow-up [#326](https://github.com/toddysm/regshape/issues/326)
replaces the automatic CLI enablement below with explicit `--request-report`.
The original design remains historical; see the current
[collection policy](../docs/library/request-reports.md#collection-and-output-policy)
and [command migration](../docs/cli/request-reports.md#migration-from-automatic-development-build-reports).

The useful-URL follow-up [#290](https://github.com/toddysm/regshape/issues/290)
supersedes this snapshot's blanket path/query suppression with the
[approved contextual disclosure design](url-redaction.md#d1-components-retained).
Safe registry/authentication/storage metadata now follows operation-owned
provenance; explicit unsafe capture is library-owned and requires per-invocation
selection. Current [schema-2 provenance](../docs/library/request-reports.md#schema-version-2),
[worked redirects and URL examples](../docs/guides/request-reports.md#recognize-retained-and-redacted-url-components),
and [security-preserving rollback](../docs/library/request-reports.md#security-preserving-rollback-and-caller-recovery)
take precedence over the historical output/privacy/rollback samples below.
The original design and its completion history are not rewritten.

## Part I - Product requirements

### 1. Executive overview

After a supported push or pull, RegShape automatically shows a **Request report**
in plain text. It identifies every remote request, the asset or authentication
step it belongs to, each redirect and how long responses take. Python callers
can obtain the same structured report without the command-line interface (CLI).
This extends existing telemetry instead of creating another diagnostics system.

The primary audience is the repository owner acting as a registry client
developer/operator: they need to explain a slow or failed artifact operation and
decide whether to correct credentials, investigate a registry/storage endpoint,
or safely retry. Python integrators and script users are secondary audiences.
The immediate driver is [#254](https://github.com/toddysm/regshape/issues/254)
and the verified coverage gaps below, not a new customer incident or market trend.
Progress and current opt-in diagnostics do not provide the complete request
history needed for that decision.

The approved experience uses no "transfer report" terminology or report-specific
options: text is automatic, existing telemetry verbosity suppresses it, and the
library owns the behavior.

### 2. Problem and evidence

The owner needs to distinguish authentication delays, registry latency and
redirected-content downloads after push/pull progress ends. Immediate debug
messages and aggregate counters cannot show a complete, asset-aware sequence.
The captured requirements in #254 and the owner's design feedback are the
product evidence; this is not a claim about broader customer adoption.

Source examined against main `9723432e454b65b46028cba63df149b14043f9a8`:

- [Ordinary token GET/POST](../src/regshape/libs/auth/registryauth.py) bypass
  the instrumented request wrapper.
- [Pooled token exchanges](../src/regshape/libs/auth/download.py) already use
  the wrapper but need explicit authentication attribution.
- [Request diagnostics](../src/regshape/libs/decorators/call_details.py) record
  returned responses, not all physical redirects or pre-response failures.
  Streamed timing ends before later body consumption; buffered timing includes it.
- [Scenario summaries](../src/regshape/libs/decorators/scenario.py) consume/reset
  metrics, which can remove earlier requests from an outer summary.
- [Artifact progress](../src/regshape/libs/artifacts/models.py) retains the first
  blob role, not every parent/ordinal occurrence required by this report.
- [Docker push](../src/regshape/cli/docker.py) lacks common telemetry controls.

Evidence disposition: the captured request establishes the owner's diagnostic
need; source inspection establishes missing observations, not how frequently
users encounter them. No frequency, severity distribution, time-to-diagnosis
baseline, support-volume estimate or independent customer signal was supplied.
Impact is therefore qualitative: incomplete history prevents attributing delays
and distinguishing retry-safe failures from uncertain publication. No broader
customer-demand or quantified time-saving claim is made. This evidence limitation
does not change the owner-approved scope; Part I.8 defines how to assess usefulness
without pretending that a baseline already exists.

### 3. Customer scenarios

In these scenarios the owner is accountable for the client workflow's correctness
and for explaining the observed registry behavior, not for controlling a registry
or redirected storage service. They have client-side credentials and diagnostics,
may run concurrent requests, and cannot assume access to server logs. They must
preserve downloaded output, credential boundaries and push publication safety.
The report supplies observations, not proof that a particular server is at fault.

**S1 - Diagnose a pull.** The repository owner pulls a multi-platform artifact
to a new layout. Today they must reconstruct calls from mixed diagnostics and
cannot tell whether fast headers imply a fast download. Afterwards, completed
progress and the publication result precede a grouped report. It identifies the
root/child indexes and manifests, configuration and ordered content, and shows
all redirect responses separately from final content completion.

**S2 - Diagnose authentication and a push.** A registry rejects an asset request
with 401, or a push appears to stall before content upload. Today the owner can
enable debug calls/metrics and reconstruct the visible asset requests, but ordinary
token GET/POST bypasses that wrapper; aggregate timing cannot identify the missing
exchange or every redirect/retry. They cannot attribute the pause from those
diagnostics alone. Afterwards they see the asset 401, every token GET/POST,
repeated token access and any actual asset retry, with individual timings.
During a layout or Docker push, existence checks and upload POST/PATCH/PUT calls
remain visible. Already-present content is not shown as uploaded; local daemon
export is not remote registry traffic.

**S3 - Use the library or automation.** A Python integrator investigating a failed
or slow operation needs structured evidence without parsing terminal text or
changing their result contract. They opt into the library collector and export
the report. A CLI script author comparing repeated runs needs machine-readable
diagnostics and selects JSON telemetry; a caller whose workflow needs no
diagnostics selects verbosity zero. Payload stdout and existing result schemas
remain unchanged; report JSON is not command-result JSON.

**S4 - Diagnose interruption.** A ranged request fails or the owner cancels.
Today they correlate the error with opt-in debug messages whose streamed timing
stopped at headers; progress/result state does not reconstruct the later read
duration or every physical hop. Afterwards workers drain and progress/error
notifications finish before the available report. Completed requests and
interrupted bodies remain visible. A missing response is not status zero.
If a final push PUT has no response, today's operation error cannot prove whether
the registry published it. The report makes that uncertainty and last attempted
endpoint explicit, but does not resolve it: the owner verifies the destination
before retrying. Reporting issues no extra probe or rollback.

**S5 - Upgrade an existing script.** A script user upgrades from today's opt-in
telemetry and now receives text diagnostics on stderr after supported operations,
including in noninteractive runs. Their stdout payload/result parser still works,
but a script that treats any stderr as failure may need adjustment. Release/user
documentation calls out this intentional default change. They add
`--telemetry-verbosity 0` to retain quiet diagnostics or select JSON telemetry
for a diagnostic parser. Neither `--no-progress` nor result `--json` suppresses
the report; enabling no diagnostics also acquires no collector.

**S6 - Exhaust report storage.** A long operation hits the private spool budget
or disk-full condition after some requests have been retained. Previously no
request-report spool existed; this is a new diagnostic failure, not evidence that
the operation failed. The owner sees the actual operation result, a sanitized
collection error and an incomplete report with known rows, unknown terminal
values and a missing-request count. A sole reporting failure returns nonzero even
if output was published or a push acknowledged; it explicitly says there was no
rollback. The owner frees space or suppresses diagnostics, verifies any uncertain
push before retrying, and does not blindly repeat a successful mutation. With a
primary operation failure, that original error/exit takes precedence.

### 4. Outcomes, requirements and scope

Outcomes: make remote behavior explainable after completion; make text and machine
analysis agree; preserve transfer safety and caller compatibility.

Must-have requirements, in priority order:

| ID | Requirement |
| --- | --- |
| R1 | Complete operation matrix and every actual HTTP method/request/attempt; no diagnostic probes. |
| R2 | Library-owned collection, correlation, timing, model and serialization; CLI presentation only. |
| R3 | Exact **Authentication** grouping, including ordinary and pooled token exchanges; asset 401s stay assets. |
| R4 | Truthful manifest/index/config/layer/content identity and full digests when known; shared references retained. |
| R5 | Every redirect hop, original/final endpoints, individual timings and failed/blocked chains. |
| R6 | Monotonic, separately defined headers/full-response/remote/operation times and exact count semantics. |
| R7 | Automatic end-of-operation text, suppression, existing JSON/log controls, payload-safe ordering on all exits. |
| R8 | Versioned consolidated JSON equivalent to text with explicit units, unknowns and error states. |
| R9 | Credential/redirect/retry/streaming/publication protection, sanitization before storage and terminal safety. |
| R10 | Invocation-local bounded collection, worker safety, nested/concurrent isolation and no silent dropping. |
| R11 | Focused exact-output/timing/count/resource tests continuously run in existing CI. |
| R12 | Final user, library and CLI documentation and truthful inventory close-out. |

Should-have: readable narrow-terminal wrapping and compact known digests in text;
neither permits omitted request rows. Full digests always remain in JSON.

Non-goals: a hosted telemetry service, packet tracing, exact TCP/TLS wire-byte
accounting, new registry endpoints, network probes, new retry or rollback behavior,
identity-token support [#148](https://github.com/toddysm/regshape/issues/148),
Break Mode [#29](https://github.com/toddysm/regshape/issues/29) or its logging
[#38](https://github.com/toddysm/regshape/issues/38), standalone list/delete
reporting, daemon request tracing, release publication or a new report-file flag.

### 5. Existing solutions

Reuse [telemetry configuration/sessions](../docs/library/telemetry.md),
shared sanitization, transport hooks, worker coordination and progress/error
ownership. Keep debug events and old metrics available, but do not parse their
output or use consumable aggregate counters as the authoritative report.

### 6. External alternatives

External-tool comparison is not required for this extension. No claims about
competitor coverage or performance are made; the differentiator here is the
specified asset-aware request accounting within RegShape.

### 7. Desired experience and existing telemetry controls

Default text heading: **Pull request report** or **Push request report**.
Summary label: **Remote activity elapsed**, not "total transfer time".
It covers the remote phase of the download/upload, including authentication
and retries; **Whole-operation elapsed** includes local preparation and cleanup.

| Existing option | Current meaning | Locked request-report behavior |
| --- | --- | --- |
| `--time-methods` | Opt-in decorated Python function timings. | Remains opt-in, independent of report. |
| `--time-scenarios` | Opt-in workflow timing and collected method rows. | Remains opt-in; report never consumes its counters. |
| `--debug-calls` | Opt-in immediate request/response details and eligible body previews. | Remains opt-in, not a replacement for the report. |
| `--metrics` | Opt-in aggregate request/bytes/status/retry/error rows. | Remains opt-in; legacy limitations not silently relabeled as fixed. |
| `--telemetry-format text\|json` | Default `text`; JSON diagnostic events are newline-delimited. | Controls report format too; JSON adds one consolidated `request_report` event. |
| `--telemetry-verbosity 0\|1\|2`, `-tv` | Default 1; zero overrides telemetry enable flags. | Zero suppresses automatic report collection and output; 1/2 retain all requests. |
| Root `--log-file PATH` | Append enabled diagnostics to file and stderr. | Mirrors report in selected format, with the same append/ownership rules. |

No `--transfer-report`, `--request-report`, negative report toggle or
report-specific JSON/file option is introduced. Common telemetry controls become
available on `docker push`. CLI reporting is automatic; direct Python reporting
is opt-in and never prints automatically.

```bash
# Default plain text; progress may animate.
regshape artifact pull -a registry.example/team/app:latest -o ./app-layout
# Suppress report and other telemetry.
regshape artifact pull -a registry.example/team/app:latest -o ./app-layout \
  --telemetry-verbosity 0
# JSON result stays on stdout; consolidated diagnostic JSON goes to stderr/log.
regshape --log-file requests.jsonl artifact pull \
  -a registry.example/team/app:latest -o ./app-layout \
  --json --telemetry-format json
```

`--no-progress`, result `--json` and noninteractive stderr disable animation as
today, not the report. No JSON fields are added to existing command results.
Result JSON, raw manifests and blob bytes keep their existing stdout/file paths.
The log is an append-only diagnostic stream, not a standalone report document.
The library can export a standalone JSON report to a caller-owned stream.

Ordering: settle/join requests and bodies; finalize progress; finish existing
telemetry diagnostics; emit result or primary error and deferred warnings; render
the report last. This is explicit CLI coordination, not an early session-flush
side effect. On a sole report failure, exit nonzero and explain that an already
published output or acknowledged push was not rolled back. On a primary operation
failure, retain that exception and exit code; log secondary reporting failures.

Graphical UI and infrastructure-as-code (Bicep/Terraform/Helm): not applicable;
this feature creates no UI or deployed cloud resource. Python is the programmatic
surface. Packaging remains the existing Python package and CLI distribution.

### 7A. Locked output samples

Examples are synthetic; text digests are abbreviated and times illustrative.
Endpoint values are sanitized. Status and timing columns describe physical
requests, not one row per unique URL. Text uses ASCII-safe labels/connectors.
Actual terminal width may wrap an endpoint without omitting it.

#### Pull success, repeated authentication and multiple redirects

```text
Downloaded complete artifact.
Source: registry.example/team/app:latest
Output: ./app-layout
Objects: 0 indexes, 1 manifest, 2 blobs

Pull request report

Authentication
  #2  GET  https://auth.example/token?<redacted>
      Status: 401
      Time to headers: 37 ms    Time to full response: 40 ms
  #3  POST https://auth.example/token
      Status: 200
      Time to headers: 28 ms    Time to full response: 30 ms
      Token-exchange fallback following #2

Root manifest (latest) - sha256:a91e...
  #1  GET  https://registry.example/v2/team/app/manifests/latest
      Status: 401
      Time to headers: 24 ms    Time to full response: 25 ms
  #4  GET  https://registry.example/v2/team/app/manifests/latest
      Status: 200
      Time to headers: 29 ms    Time to full response: 33 ms
      Authentication retry of #1

Configuration - sha256:bc20...
  #5  GET  https://registry.example/v2/team/app/blobs/sha256:bc20...
      Status: 200
      Time to headers: 12 ms    Time to full response: 15 ms

Layer 0 - sha256:d703...
  Original: https://registry.example/v2/team/app/blobs/sha256:d703...
  Final:    https://storage.example/<redacted-path>?<redacted>
  #6  GET  https://registry.example/v2/team/app/blobs/sha256:d703...
      Status: 307
      Time to headers: 18 ms    Time to full response: 19 ms
      Redirects to #7
  #7  GET  https://edge.example/<redacted-path>?<redacted>
      Status: 302
      Time to headers: 12 ms    Time to full response: 13 ms
      Redirects to #8
  #8  GET  https://storage.example/<redacted-path>?<redacted>
      Status: 200
      Time to headers: 29 ms    Time to full response: 786 ms
  Redirect responses:               32 ms
  Original request to final headers: 61 ms
  Complete request chain:           818 ms

Summary
  Outcome:                  Succeeded
  Remote activity elapsed:  0.961 s
  Whole-operation elapsed:  1.080 s
  Requests attempted:       8
  Unique endpoints:         6
  Authentication requests:  2
  Redirect hops followed:   2
  Report collection:        Complete
```

For this serial example, configuration receipt precedes the layer chain. The
eight full-response durations total 961 ms; local work makes the operation longer.
The token GET/POST share one endpoint because methods and query strings do not
affect unique-endpoint counting. A later token call would be another numbered
row in Authentication, not a replacement for either prior row.

Authentication redirects use the same hop layout when followed by existing
policy. If policy rejects one, render its actual 3xx response, sanitized target
and `Not followed: blocked by authentication policy`; do not send another request.
An asset's 401 remains under that asset. A 401 does not guarantee a subsequent
call: the operation can terminate if authentication cannot proceed.

#### Push success

```text
Pushed artifact to registry.example/team/app:latest.

Push request report

Authentication
  No authentication endpoints accessed.

Configuration - sha256:bc20...
  #1  HEAD https://registry.example/v2/team/app/blobs/sha256:bc20...
      Status: 200
      Time to headers: 11 ms    Time to full response: 11 ms
      Already present; upload skipped

Layer 0 - sha256:d703...
  #2  HEAD https://registry.example/v2/team/app/blobs/sha256:d703...
      Status: 404
      Time to headers: 11 ms    Time to full response: 11 ms
      Missing blob; upload follows
  #3  POST https://registry.example/v2/team/app/blobs/uploads/
      Status: 202
      Time to headers: 18 ms    Time to full response: 19 ms
  #4  PATCH https://registry.example/v2/team/app/blobs/uploads/<session>
      Status: 202
      Time to headers: 410 ms   Time to full response: 411 ms
  #5  PATCH https://registry.example/v2/team/app/blobs/uploads/<session>
      Status: 202
      Time to headers: 390 ms   Time to full response: 391 ms
  #6  PUT https://registry.example/v2/team/app/blobs/uploads/<session>?<redacted>
      Status: 201
      Time to headers: 15 ms    Time to full response: 16 ms

Root manifest (latest) - sha256:a91e...
  #7  PUT https://registry.example/v2/team/app/manifests/latest
      Status: 201
      Time to headers: 20 ms    Time to full response: 21 ms

Summary
  Outcome:                  Succeeded
  Remote activity elapsed:  0.880 s
  Whole-operation elapsed:  1.420 s
  Requests attempted:       7
  Unique endpoints:         5
  Assets uploaded:          2
  Assets already present:   1
  Report collection:        Complete
```

This illustrates a chunked upload: method changes do not create unique endpoints.
HEAD 404 is an expected missing-blob response, not a failed whole push.
Assets uploaded includes the manifest and layer, not the skipped config.
For Docker push, local export/conversion belongs only in whole-operation time.

#### Failure, cancellation and no-network views

```text
Error: Download failed (ReadTimeout). Destination was not published.

Pull request report - FAILED

Layer 0 - sha256:d703...
  #8  GET https://storage.example/<redacted-path>?<redacted>
      Status: 200
      Time to headers: 29 ms
      Full response: Incomplete after 1.229 s
      Failure: ReadTimeout

Summary
  Outcome:                  Failed
  Remote activity elapsed:  1.404 s
  Requests attempted:       8
  Unique endpoints:         6
  Report collection:        Complete
```

The failure example shows the affected group; the real report also retains
the earlier seven requests from the pull example. They total 175 ms; the failed
request lasts 1,229 ms. Body reading lasted 1,200 ms after the headers.

```text
Aborted!

Pull request report - CANCELLED
  #3  GET https://registry.example/v2/team/app/blobs/sha256:d703...
      Status: Not received
      Time to headers: Unknown
      Full response: Incomplete after 0.120 s
      Failure: Cancelled
Summary
  Outcome:                  Cancelled
  Requests attempted:       3
  Report collection:        Complete
```

```text
Push request report
  No remote requests were made.
Summary
  Outcome:                  Succeeded
  Remote activity elapsed:  0.000 s
  Requests attempted:       0
  Unique endpoints:         0
  Report collection:        Complete
```

The no-network view applies to a supported local-only/dry-run operation, not an
assertion that its assets were uploaded. Blocked/failed/abandoned chains identify
their last observed endpoint as last observed, never as a successful final endpoint.

#### Successful operation with incomplete collection

```text
Downloaded manifest to ./manifest.json.
Error: Request report collection failed (spool_limit).
The output was published and was not rolled back. Exit status: 1.

Pull request report - COLLECTION INCOMPLETE

Authentication
  No authentication endpoints accessed.

Root manifest (latest) - sha256:a91e...
  #1  GET https://registry.example/v2/team/app/manifests/latest
      Status: 200
      Time to headers: 12 ms    Time to full response: Unknown
      Body state: Unknown
      Elapsed: Unknown

Summary
  Outcome:                  Succeeded
  Remote activity elapsed:  0.024 s
  Whole-operation elapsed:  0.030 s
  Requests attempted:       1
  Unique endpoints:         Unknown
  Report collection:        Incomplete (spool_limit)
  Missing request records:  0
```

Here the dispatch/header row persisted but its terminal update did not. Unknown
does not mean the operation failed or no body arrived. Invocation clocks/counters
survive detail-storage failure; exact endpoint/byte totals that cannot be recovered
are null in JSON. Lost updates do not increment missing request records; later
unretained dispatches would. PM-2 defines normalization without another spool write.
The result and collection error precede the report; the report remains last.

#### Push failure with uncertain final publication

```text
Error: Final manifest PUT failed (ReadTimeout).
Publication is uncertain. Verify registry.example/team/app:latest before retrying.
No rollback was performed.

Push request report - FAILED

Root manifest (latest) - sha256:a91e...
  #7  PUT https://registry.example/v2/team/app/manifests/latest
      Status: Not received
      Time to headers: Unknown
      Full response: Incomplete after 0.500 s
      Failure: ReadTimeout
      Last observed endpoint: https://registry.example/v2/team/app/manifests/latest
      Publication: Uncertain

Summary
  Outcome:                  Failed
  Remote activity elapsed:  1.359 s
  Requests attempted:       7
  Unique endpoints:         5
  Assets uploaded:          1
  Assets already present:   1
  Report collection:        Complete
```

This abbreviated view retains requests #1-#6 from the push-success sample in the
real report: their full-response durations total 0.859 s. The last PUT lasts
0.500 s; this sequential synthetic run has no intervening gaps. The acknowledged
layer is uploaded and configuration already present; the unacknowledged manifest
is not counted as uploaded, regardless of whether the registry actually published
it. Collection is complete even though the operation failed. JSON uses
`publication_uncertain: true` on the operation/request failure; no successful final
endpoint is invented.

### 8. Success metrics and guardrails

Delivery gates, not production adoption promises:

| Outcome | Baseline | Target and gate | Evidence |
| --- | --- | --- | --- |
| Complete explanation | No consolidated asset-aware report | 100% of synthetic dispatched requests represented before CLI delivery is accepted | Registry dispatch ledger vs report rows |
| Equivalent machine analysis | Debug events only | Zero text/JSON semantic differences before integrated validation closes | Same-model projection assertions |
| Preserve behavior | Existing transfer/result tests | Zero introduced payload/result/retry/publication regressions before release readiness | Existing plus focused CI suites |
| Credential isolation | Header-only shared redaction | Zero planted secret values retained/rendered at integrated validation | Spool/text/JSON/log redaction assertions |
| Bounded accounting | No request-report store | 256 MiB spool ceiling, bounded caches, explicit overflow before integrated validation closes | Resource boundary/failure tests |

After release, the repository owner assesses each available reproducible
push/pull diagnostic case using the same dispatch/count/outcome guardrails.
Record locally or in a voluntarily submitted, sanitized issue whether the report
identified the relevant auth/registry/storage step, whether unknowns/uncertain
publication were understood, and whether extra diagnostics were still needed.
Compare diagnosis steps/time with a report-disabled run when reproducible, and
record the denominator of assessed cases, not an inferred active-user count.
Unexplained requests, secret leakage or changed payload/publication behavior are
regressions; repeated inability to make the diagnostic decision is evidence to
revisit the experience. This measures usefulness in observed cases, not adoption
or a promised reduction in support cost.

No time-saving, adoption/churn or percentile-overhead baseline exists. The first
assessed cases establish a baseline; any aggregate improvement target requires
owner approval of both that baseline and the evaluation workload. There is no
scheduled remote collection or new analytics backend. The release decision must
include the enabled-report performance acceptance described in Part I.10.

### 9. Pricing

Not applicable: no billing, paid tier or hosted service is introduced.

### 10. Performance and scale

Requests/graph references accumulate in disk-backed metadata, not an unbounded
Python list. Active records are bounded by the operation's request concurrency;
completed records, assets and references live in SQLite. Read/export iterators
use pages of at most 256 rows. A 2 MiB SQLite cache plus bounded metadata pages
does not promise a total-process memory cap; payload/graph storage remains governed
by existing operation budgets.

Default spool ceiling is 256 MiB (268,435,456 bytes), including journal/auxiliary
files. Use rollback-journal mode, not unbounded write-ahead logging; bound temporary
sort/page storage to this budget. Reserve worst-case database/journal page growth
before each bounded transaction; do not rely only on post-write file-size checks.
Budget exhaustion may be conservatively detected before all bytes are used.
No request/label is silently truncated to fit.
Resource failure marks collection incomplete and follows PM-5. Exact request count
can continue using constant-size counters; unavailable unique counts are null.

Benchmark metadata workloads at 1,000 and 100,000 physical requests with controlled
concurrency, plus boundary/overflow cases. These are test envelopes, not a promise
that any graph fits within 256 MiB. Existing request/range/graph limits still apply.
Disabled reporting must acquire no spool or body observers. No approved latency
percentile/service availability objective exists for this local diagnostic feature.

Enabled reporting has **no accepted numeric overhead budget yet**. Neither the
256 MiB disk ceiling nor the 2 MiB SQLite cache establishes acceptable latency,
CPU or total memory overhead. Default-on activation/release readiness is blocked
until the owner accepts measured paired report-on/off results and records a
workload-specific maximum elapsed/CPU and peak-memory delta in validation evidence
for [#262](https://github.com/toddysm/regshape/issues/262). Record payload size,
request count/concurrency, machine/dependency versions, timing boundaries (library
operation versus CLI rendering), repeated runs and variance, plus 1k/100k metadata
workloads. The owner selects the budget from that evidence before accepting
default-on delivery; this design merge is not acceptance of unbounded overhead.
Do not invent a percentage or extrapolate controlled fixtures into a production
latency guarantee. If the implementation exceeds the accepted budget, optimize
within scope or obtain a reviewed design change; do not silently disable reporting.

### 11. Customer observability and troubleshooting

| Signal | Diagnosis | Recovery |
| --- | --- | --- |
| Slow headers | Connection/auth/server delay, or upload time before response | Compare Authentication and individual methods; inspect existing network policy |
| Fast headers, slow full response | Content receipt/backpressure, not necessarily server delay | Inspect ranges and storage hops; compare controlled sequential runs |
| Asset 401 and auth requests | Challenge/exchange sequence and actual retry | Correct stored credentials with existing auth workflow; no report-driven retry |
| Missing final response / read error | Failure endpoint, method, partial duration | Retry according to existing operation safety; verify uncertain root PUT first |
| Collection incomplete | Limit/disk/sink issue; request detail may be unavailable | Free local space, select a trusted spool location in Python, or suppress reporting |
| Empty report | Local-only/dry-run/embedded work | No network action needed; do not infer remote publication |

### 12. Security and privacy

Reports store operation/asset metadata only, never HTTP headers, cookies, token
payloads, credentials or raw exception messages. Endpoint sanitization precedes
retention. TLS, proxies, authentication scopes, credential isolation and redirect
origin checks remain unchanged. No extra identity, permission or network path is
needed. Repository names/digests can be sensitive metadata even after redaction.
Private local storage and caller-controlled log retention are required; no remote
exporter or compliance certification is claimed. Details are in PM-4, G and H.

### 13. Risks

| Risk | Impact / likelihood | Mitigation and owner |
| --- | --- | --- |
| Missed adapter/auth path | High / medium | Exact synthetic-dispatch comparison; transport implementer |
| Reader instrumentation changes streams | High / medium | Preserve ownership/replay hooks and existing tests; transport implementer |
| Report leak or terminal injection | High / medium | Before-retention sanitizer and escaping; model/CLI implementers |
| Spool exhaustion or lock contention | Medium / medium | Budget, bounded writes and explicit failure; model/validation implementers |
| Automatic stderr surprises scripts | Medium / high | Explicit default change, verbosity zero and stdout isolation; CLI/docs implementers |
| Premature report hides later warnings | Medium / medium | Outermost CLI handoff tests; CLI implementer |

Assumptions to validate during build: supported Python distributions provide
SQLite; a private writable local spool can be created; all supported ordinary
and pooled HTTP/body paths can be observed without taking over borrowed clients;
worker context and operation cleanup provide trustworthy finalization boundaries.
J/L/PM-5 define visible failures when these assumptions do not hold, rather than
fallback claims of complete coverage.

Open decisions: owner acceptance of enabled-report overhead (Part I.10), security
review disposition for the implemented spool/observers (G), and any release
target (Part I.14). Customer frequency/adoption evidence remains unavailable
(Part I.2/8/PM-3). Model/transport work validates feasibility before CLI activation;
unmet performance/security gates block default-on delivery/release, not this
documentation merge. Build scope and testing mode still need separate authorization.

### 14. Rollout and milestones

Design locked on 2026-12-02 UTC; the owner authorized review fixes and design merge
after green current-head CI and settled reviews.
Implementation begins only after reviewed design merge and explicit build scope/
testing-mode authorization. Model/transport, pull/push, CLI, integrated validation
and final documentation land in dependency order below. The Planned row remains
truthful until build is authorized; release/milestone/priority are unassigned.
The plan is intentionally undated: no target version, date or quarter has been
committed. Indicative effort is not a schedule. The owner sets a target only when
authorizing build and accepting the remaining performance/security decisions;
design merge alone establishes no delivery deadline.

No hosted preview rings, geographic buildout or announcement date applies.
Release readiness requires R1-R12, current-head CI and settled reviews, final
documentation, and a merged capability close-out. Actual release publication is
a separate owner decision through existing package release automation.
Enabled-report overhead acceptance and implemented-component security disposition
must be recorded before default-on delivery is accepted; neither is waived by
green tests or a design-PR merge.

## Part II - Engineering design

### A. Abstract

RegShape will extend its framework-independent telemetry system with a scoped
request collector and versioned RequestReport. Supported library operations attach
logical operation and asset identities; HTTP dispatch observers retain every actual
attempt and redirect hop, including authentication and failures before a response.
Response-owned readers observe completion without buffering or duplicating streamed
content. A private bounded SQLite spool separates detailed accounting from the
existing consumable metrics counters and permits worker-safe collection and
streaming export. The CLI enables this library capability automatically for
supported pushes and pulls, reuses telemetry format, verbosity and log destinations,
and renders only after remote work, progress, results/errors and warnings settle.
The model distinguishes time to headers from cumulative time to full response,
whole-operation elapsed from remote activity, and unique endpoints from physical
request attempts. Sanitization happens before storage and preserves neither secret
headers nor raw signed URLs. Failures retain primary exceptions, retry and
publication safety; incomplete collection is explicitly different from an
unsuccessful operation. Existing Python results and stdout payloads are unchanged.

### B. Prerequisites

Part I and #254 are the requirements source. The final conversational design is
approved; the persisted document still requires manual review. Related foundations
[#34](https://github.com/toddysm/regshape/issues/34),
[#163](https://github.com/toddysm/regshape/issues/163) and
[#131](https://github.com/toddysm/regshape/issues/131) are completed.
There is no unfinished hard dependency on Break Mode or identity-token work.
Coordinate shared authentication files with Docker Hub identity
[#147](https://github.com/toddysm/regshape/issues/147); preserve its merged routing
and authentication-origin changes.

### C. Introduction

The existing library/CLI separation and download coordinator make this the right
extension point. The missing capability is physical, asset-aware lifecycle
accounting, not another logger. Ordinary and pooled authentication differ, automatic
redirects hide intermediate sends, and scenario resets cannot be the ledger.
This design fixes those gaps for the enumerated operations without expanding
transfer protocol or daemon tracing scope.

### D. Design and components

```text
CLI arguments / progress / deferred results and warnings
           | enables collector through TelemetryConfig
           v
Existing library operations ---- operation / asset / reference context
           |                                  |
RegistryClient / auth / pooled workers         |
           |                                  v
Observed HTTP adapter dispatch ---------- RequestReportCollector
           | headers / failure                |
Response-owned nonbuffering reader -----------|
           | EOF / close / error              v
           |                         Private sanitized SQLite spool
           |                                  |
           +---- existing progress/metrics    +-- RequestReport iterators
                                                    |          |
                                                Python JSON   CLI text/JSON
                                                              (last output)
```

Keep the collector/model in a new `libs/decorators/request_report.py`, dispatch/
reader adapters in `libs/transport/`, and a thin renderer/activation adapter in
`cli/request_report.py`. Names are proposed module locations, not implemented
APIs. Reuse existing configuration, sanitization, HTTP/secondary-failure and
progress coordination helpers; avoid import cycles using the existing late
imports and type-only references. No library imports Click or `regshape.cli`.

| Component / location | Responsibility | Requirements / existing impact |
| --- | --- | --- |
| [Telemetry](../src/regshape/libs/decorators/__init__.py) and new collector | Scope/config/model/storage/export; independent of consumed metrics | R2, R8, R10; existing telemetry defaults stay off in Python |
| [HTTP wrapper](../src/regshape/libs/decorators/call_details.py), [client](../src/regshape/libs/transport/client.py) and adapter | Observe physical sends below retry/auth/redirect orchestration | R1, R3, R5, R6; preserve ordinary diagnostics |
| [Pooled transport](../src/regshape/libs/transport/download.py), [coordinator](../src/regshape/libs/transport/_coordinator.py) | Pass report scope explicitly to private worker sessions | R1, R10; no duplicate counting or pool ownership changes |
| [Response ownership](../src/regshape/libs/_http.py), [upload body](../src/regshape/libs/transport/body.py) | Compose readers/close leases, count actual consumed bytes | R6, R9; preserve bounded streams, replay and callback identity |
| [Ordinary auth](../src/regshape/libs/auth/registryauth.py), [pooled auth](../src/regshape/libs/auth/download.py) | Explicit Authentication context; shared observed GET/POST | R3, R9; preserve credential/realm/origin/redirect policy |
| [Artifact graph](../src/regshape/libs/artifacts/graph.py), [components](../src/regshape/libs/components.py), manifests/blobs | Attach all actual identities, references and range/retry contexts | R4, R6; progress callbacks/results unchanged |
| [Layout executor](../src/regshape/libs/layout/operations.py), [Docker operation](../src/regshape/libs/docker/operations.py) | Checks/uploads/publications and local vs remote distinction | R1, R4, R6, R9; preserve raw graph and publication uncertainty |
| [CLI telemetry](../src/regshape/cli/telemetry.py), progress, deferred-result wrappers and new renderer | Enable, render last, map errors only | R7, R8, R9; intentional stderr default change, stdout unchanged |

#### D.1 Supported operation matrix

| Operation | Python entry points | CLI | Remote coverage |
| --- | --- | --- | --- |
| Complete artifact pull | `pull_artifact` | `artifact pull` | Root/descendant indexes, manifests, subjects, config/content and all existing auth/range/retry/redirect calls |
| Component download | `download_config`, `download_layer` | `config get`, `layer get` | Selection manifests and actual component requests |
| Blob download | `get_blob`, `get_blobs` | `blob get` | Full/ranged/batch requests and existing prerequisite HEADs |
| Manifest receive | `get_manifest`, `download_manifest` | `manifest get` | Existing GET/selection/helper calls, no report-only HEAD |
| Manifest push | `push_manifest` | `manifest put` | Actual PUT and authentication/retries |
| Layout push | `push_layout`, `execute_layout_push` | `layout push` | Directory/archive graph, existence HEAD, upload POST/PATCH/PUT, dependency/root publication |
| Docker push | `push_image` | `docker push` | Registry traffic from shared layout executor; exclude daemon communication |
| Blob upload | `upload_blob`, `upload_blob_stream`, `upload_blob_stream_result`, `upload_blob_chunked`, `upload_blob_chunked_result` | `blob upload` | Initiation, data/chunks, commit and actual retries/redirects |
| Blob mount | `mount_blob`, `mount_blob_result` | `blob mount` | Mount POST and upload fallback only where actually executed |

All methods actually sent inside a supported scope are recorded verbatim, including
GET/HEAD/POST/PUT/PATCH/DELETE/OPTIONS or custom methods. Standalone head/info,
list/delete and local export/inspection are not automatically report-enabled.
Local-only/dry-run paths within supported commands get an honest empty report.
Embedded/shared assets can have no network requests; do not invent any.

#### D.2 Scope, request and asset identity

Each top-level supported operation begins a report scope at validated operation
entry, before local preparation. Nested operations attach child scope IDs and
aggregate into the parent report exactly once. Explicit independent collector
sessions use separate scopes; concurrently executing invocations never share a
process-global spool or mutable default collector. Restore context tokens on exit.

A logical call owns an attempt sequence; authentication/transport resends retain
its ID and increment the attempt. Each range job and explicit entity/range restart
starts a new logical call, with `range_restart` marking the restart's first attempt.
Chunked-upload offset reconciliation follows the same rule: the upload-status
`GET` is its own `initial` call with the session's `upload_id` and no
`chunk_index` or `range`, and each resend of an in-flight chunk is a new
`range_restart` call keeping that chunk's `chunk_index` whose
`related_call_id`/`related_call_attempt` name the rejected PATCH attempt.
Each attempt owns physical
hop records. Acquire its numbered record immediately before adapter dispatch.
Observe headers in the adapter return path before existing response hooks/redirect
resolution. Record pre-header exceptions and each recursive redirect send. Use
physical adapter method/URL after Requests' redirect method transformation.
`Response.history` alone is insufficient on failed/incomplete chains.

GET/POST token calls and auth-discovery `/v2/` probes receive Authentication context
at their call sites. Non-auth discovery belongs to Registry discovery. An asset
401 links its auth cause/retry but retains asset grouping. No second call is inferred.

Use graph/selection metadata, not URL guessing, for root/child kind and digest.
Asset records include digest provenance and verification state. Reconcile unknown
root identity after actual response metadata or verified content becomes available;
missing headers remain null rather than inventing a digest. Raw blob APIs know
the digest but may not know its role: show Blob, not fabricated Layer/Config.

One asset identity per digest in the operation; every parent descriptor occurrence
has a reference entry retaining parent, ordinal, role and known platform.
One blob can occur as config/content or in multiple manifests: show the first
truthful label plus all references, not duplicate stored assets. Image layer
ordinals are zero-based; non-image manifest content is Content N.

Ordering: Authentication first, Registry discovery second, then root and assets
in deterministic graph/selection order. Within groups order by logical call,
attempt and hop. Physical sequence is actual lock-serialized dispatch order and
need not repeat identically across parallel runs.

#### D.3 Timing, endpoints and bytes

All times are nonnegative monotonic seconds; text formats them as ms/s. UTC
timestamps are informational only and never used for durations.

| Field | Start | End / unknown semantics |
| --- | --- | --- |
| `headers_s` | Actual adapter dispatch, after pool slot/scheduler wait | Headers returned by adapter; null if none |
| `full_response_s` | Same dispatch start | Response-body EOF/completion, including upload and caller backpressure; null if incomplete |
| `elapsed_s` | Same dispatch start | EOF, error or explicit closure; available for interrupted requests |
| `remote_elapsed_s` | First physical dispatch | Last request/body closure after drainage; 0 for no network |
| `operation_elapsed_s` | Report scope entry | Scope exit and operation-owned cleanup; report rendering is excluded, but command/progress/preview output emitted inside the scope contributes |
| `redirect_response_s` | Per-hop dispatch | Full response for a followed 3xx hop; sum only known redirect-response durations, null if any incomplete |
| `chain_headers_s` | First hop dispatch of an attempt | Final actual nonredirect response headers; null if absent |
| `chain_elapsed_s` | First hop dispatch of an attempt | Last hop terminal time, including hop gaps |

After headers, the nonbuffering response reader observes normal read/stream/EOF
and close paths without consuming bytes itself. HEAD/204/no-content responses
complete at headers where protocol defines no body. Early close is `incomplete`,
not EOF. Buffered Requests reads must be observed too. Reader/lease composition
must preserve Requests exceptions and existing response hooks without monkey
patching process-global adapters or caller-owned clients.

`remote_elapsed_s` is an interval, not a sum; it includes retry/auth waits and
local pauses between first/last remote activity. It is the total elapsed remote
phase for pulls/pushes, not a claim of pure active-network download time.
Operation time includes preflight/local export, verification/publication and
cleanup, excluding CLI rendering. Parallel overlap never increases the interval
by summing durations.

Terminal per-request, per-chain and child-scope timings are null when collection
failed before their terminal update was retained. Keep already retained header
timings/statuses, but do not infer EOF, closure or a duration from the last stored
row. Whole-operation/remote intervals are retained in constant-size invocation
state independently of detail storage. Text renders unavailable timings as Unknown.

`request_attempt_count` counts every physical dispatch, including auth, retries,
ranges and hops; `logical_call_count` counts distinct call IDs, including separate
authentication calls, each range job and each explicit entity/range restart.
Resends within a call and redirect hops do not allocate another call ID.
`authentication_request_count` counts physical auth dispatches.
`redirect_hop_count` counts follow-up dispatches caused by redirects, not merely
unfollowed 3xx responses. A request returning 401/404/429 keeps its status;
whole-operation outcome is determined by the actual library operation.

Unique endpoint key: lowercased scheme/host, normalized effective port and actual
prepared path (empty becomes `/`); exclude method, query and fragment. Different
upload sessions/paths are distinct; POST/PATCH/PUT to the same path are one.
Do not collapse path case or percent-encoded distinctions. Use an invocation-keyed
HMAC-SHA256 of this key for equality before raw data is discarded. The key remains
only in memory and is destroyed on collector close; never persist raw URLs or
an externally stable fingerprint. Sanitized displays can look equal while exact
endpoint counts differ.

`received_body_bytes` counts bytes actually read by response consumers, including
discarded/retried responses; not response Content-Length estimates or wire bytes.
`sent_body_bytes` counts bytes handed to the HTTP client, including repeated
attempts, not a server acknowledgement. Unknown counts are null; a zero-body
request/response is 0. `verified_download_bytes` comes only from verified download
metadata; `acknowledged_upload_bytes` only from accepted asset publication.
Absent verification/acknowledgement totals remain null. Shared assets are counted
once; network body counts retain repeats. No body/header data is retained.

### PM-1. Requirements traceability

| Requirements / scenarios | Design and delivery |
| --- | --- |
| R1, R3, R5; S1/S2/S4 | D.1/D.2 physical observer and auth paths; #258, #259, #260 |
| R2, R8, R10; S3/S4 | Collector scope/storage/model and PM-2/PM-5; #257 |
| R4; S1/S2 | Graph/selection/push references and provenance; #259, #260 |
| R6; S1/S2/S4 | D.3 clocks, bodies, counts and intervals; #258-#260 |
| R7; S1-S4 | Part I.7/7A and outermost CLI handoff; #261 |
| R9; S1-S4 | D.3/PM-4/PM-5/G/H ownership and sanitization; #257-#261 |
| R11 | PM-7 exact synthetic/resource/compatibility validation; #262 |
| R12 | PM-6/O final references and inventory gate; #263 |

Reverse check: storage, fingerprints and readers exist to satisfy complete bounded
safe reporting, not new remote functionality. No captured obligation is dropped.
No implementation or release approval is inferred from design approval.

### PM-2. Python API and versioned JSON contract

Add an optional `request_report_collector: RequestReportCollector | None = None`
field to `TelemetryConfig`; existing Python callers remain off by default.
Proposed additive API in `regshape.libs.decorators`:

| API | Contract |
| --- | --- |
| `RequestReportCollector(*, max_spool_bytes: int = 268435456, spool_dir: PathLike[str] \| None = None)` | Validate positive budget/existing trusted spool parent; context manager owns spool, not output streams |
| `collector.iter_reports() -> Iterator[RequestReport]` | Completed top-level scopes, in invocation order; valid until collector close |
| `report.iter_groups()`, `report.iter_calls()`, `report.iter_requests()` | Immutable typed records via bounded iteration, not materialized full arrays |
| `report.iter_references(group_id: str)` | Paged descriptor occurrences for one group; never materialize all shared-object references in a group record |
| `report.write_json(output: TextIO, *, indent: int \| None = None) -> None` | Stream one complete schema-v1 document; do not close/flush borrowed output |
| `collector.close() -> None` | Idempotent close/delete of owned spool; later iteration raises RuntimeError |
| `RequestReportError(RegShapeError)` | Sanitized code/context for collector/export errors; original operation errors retained |

```python
from regshape.libs.decorators import (
    RequestReportCollector, TelemetryConfig, telemetry_session,
)
from regshape.libs.artifacts import pull_artifact

# client and report_stream are caller-owned; no Click or CLI import is needed.
with RequestReportCollector() as reports:
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        result = pull_artifact(client, "team/app", "latest", "./app-layout")
    for report in reports.iter_reports():
        report.write_json(report_stream, indent=2)
```

For failures, catch the operation exception inside the collector's lifetime,
inspect completed report scopes, then re-raise unchanged. Telemetry session exit
finalizes no report text; the operation owns report finalization and collectors
own storage lifetime. Export can be repeated to distinct streams before close;
it performs no network operation. Never add report fields to ArtifactPullResult,
PushResult, BlobInfo or existing manifest tuples.

Schema version 1: every listed field is required; nullable values are explicit
JSON null, never omitted/empty-string/zero substitutes. Arrays may be empty.
IDs are invocation-local opaque strings. All numeric counts are nonnegative
integers except nullable unknowns; all durations/offsets are finite nonnegative
seconds. No NaN/Infinity. Text rounds for readability; JSON retains microsecond
resolution consistently, not precision inferred from text.

| Object | Fields and types |
| --- | --- |
| Top level | `type: "request_report"`, `schema_version: 1`, `operation: Operation`, `scopes: Scope[]`, `groups: Group[]`, `calls: Call[]`, `requests: Request[]`, `summary: Summary`, `collection: Collection` |
| Operation | `id: str`, `name: str`, `direction: "pull" or "push"`, `source: str or null`, `destination: str or null`, `outcome: "succeeded", "failed" or "cancelled"`, `failure: Failure or null`, `started_at: UTC ISO-8601 str` |
| Scope | `id: str`, `parent_id: str or null`, `name: str`, `started_offset_s: number`, `finished_offset_s: number or null` |
| Group | `id: str`, `category: "authentication", "discovery" or "asset"`, `name: str`, `kind: "unknown", "index", "manifest", "config", "layer", "content", "blob" or null`, `digest: str or null`, `digest_source: "requested", "descriptor", "response_header", "verified" or null`, `verified: bool`, `references: Reference[]` |
| Reference | `parent_group_id: str or null`, `ordinal: int or null`, `role: "root", "manifest", "subject", "config", "layer", "content" or "blob"`, `platform: str or null` |
| Call | `id: str`, `scope_id: str`, `group_id: str`, `attempt: int>=1`, `reason: "initial", "authentication", "retry" or "range_restart"`, `related_call_id: str or null`, `related_call_attempt: int>=1 or null`, `range: Range or null`, `original_endpoint: str`, `final_endpoint: str or null`, `last_endpoint: str or null`, `chain_state: "complete", "blocked", "failed", "cancelled" or "incomplete"`, `redirect_response_s: number or null`, `chain_headers_s: number or null`, `chain_elapsed_s: number or null`, `upload_id: str or null`, `chunk_index: int or null`, `annotation: "missing_blob", "already_present", "mounted", "mount_not_accepted" or null` |
| Range | `start: int`, `end: int or null` inclusive; null end means open range |
| Request | `sequence: int>=1`, `call_id: str`, `attempt: int>=1`, `hop: int>=0`, `method: str`, `endpoint: str`, `status: int[100,599] or null`, `failure: Failure or null`, `started_offset_s: number`, `headers_s: number or null`, `full_response_s: number or null`, `elapsed_s: number or null`, `body_state: "complete", "incomplete", "not_received" or "unknown"`, `sent_body_bytes: int or null`, `received_body_bytes: int or null`, `redirect_to_sequence: int or null`, `redirect_target: str or null` |
| Failure | `code: str` from sanitized domain/exception type or fixed report code, `stage: "dispatch", "headers", "body", "operation", "collection", "export" or "cleanup"`, `publication_uncertain: bool`; no exception message |
| Summary | `operation_elapsed_s`, `remote_elapsed_s`: number; `logical_call_count`, `request_attempt_count`, `authentication_request_count`, `redirect_hop_count`: int; `unique_endpoint_count`, `assets_uploaded`, `assets_already_present`, `verified_download_bytes`, `acknowledged_upload_bytes`, `sent_body_bytes`, `received_body_bytes`: int or null |
| Collection | `complete: bool`, `missing_request_count: int`, `failure: Failure or null` |

Each Call is one logical-call attempt: retries retain `id`, increment attempt and
produce another Call record. Requests reference the matching call through its
ID plus attempt; `(call_id, attempt, hop)` uniquely identifies the physical hop.
Group `references` is a JSON array populated from the paged reference iterator,
not an unbounded in-memory list on the Python group record. All scope/group/
call references resolve within the report. Retry/auth cause links are optional
because a call can be independent. `related_call_id` alone names the logical call;
the required companion `related_call_attempt` identifies the specific causal
attempt. Both are null for an independent call or unavailable cause, otherwise
both are non-null and resolve to a retained `(id, attempt)` Call record. For
example, a token exchange caused by attempt 2 of `asset-call-1` records
`related_call_id: "asset-call-1", related_call_attempt: 2`; it does not accidentally
link to attempt 1 just because retries reuse IDs. Never infer the cause from
endpoint equality or timestamp proximity. Test repeated 401/token exchanges
across multiple attempts and null causes after incomplete collection.
Final endpoint exists only for a terminal
nonredirect response actually reached; last endpoint identifies an incomplete
chain. Reported status is not changed by a later body/read/verification failure.

Complete standalone example, one unverified buffered manifest receive:

```json
{
  "type": "request_report",
  "schema_version": 1,
  "operation": {
    "id": "op-1", "name": "manifest get", "direction": "pull",
    "source": "registry.example/team/app:latest", "destination": null,
    "outcome": "succeeded", "failure": null,
    "started_at": "2026-12-02T04:00:00Z"
  },
  "scopes": [
    {"id": "scope-1", "parent_id": null, "name": "manifest get",
     "started_offset_s": 0, "finished_offset_s": 0.05}
  ],
  "groups": [
    {"id": "auth", "category": "authentication", "name": "Authentication",
     "kind": null, "digest": null, "digest_source": null,
     "verified": false, "references": []},
    {"id": "asset-1", "category": "asset", "name": "Root manifest (latest)",
     "kind": "manifest",
     "digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
     "digest_source": "response_header", "verified": false,
     "references": [{"parent_group_id": null, "ordinal": null,
                     "role": "root", "platform": null}]}
  ],
  "calls": [
    {"id": "call-1", "scope_id": "scope-1", "group_id": "asset-1",
     "attempt": 1, "reason": "initial", "related_call_id": null,
     "related_call_attempt": null, "range": null,
     "original_endpoint": "https://registry.example/<redacted-path>",
     "final_endpoint": "https://registry.example/<redacted-path>",
     "last_endpoint": "https://registry.example/<redacted-path>",
     "chain_state": "complete", "redirect_response_s": 0,
     "chain_headers_s": 0.03, "chain_elapsed_s": 0.04,
     "upload_id": null, "chunk_index": null, "annotation": null}
  ],
  "requests": [
    {"sequence": 1, "call_id": "call-1", "attempt": 1, "hop": 0,
     "method": "GET",
     "endpoint": "https://registry.example/<redacted-path>",
     "status": 200, "failure": null, "started_offset_s": 0.005,
     "headers_s": 0.03, "full_response_s": 0.04, "elapsed_s": 0.04,
     "body_state": "complete", "sent_body_bytes": 0,
     "received_body_bytes": 512, "redirect_to_sequence": null,
     "redirect_target": null}
  ],
  "summary": {
    "operation_elapsed_s": 0.05, "remote_elapsed_s": 0.04,
    "logical_call_count": 1, "request_attempt_count": 1,
    "authentication_request_count": 0, "redirect_hop_count": 0,
    "unique_endpoint_count": 1, "assets_uploaded": null,
    "assets_already_present": null, "verified_download_bytes": 0,
    "acknowledged_upload_bytes": null, "sent_body_bytes": 0,
    "received_body_bytes": 512
  },
  "collection": {"complete": true, "missing_request_count": 0, "failure": null}
}
```

`verified_download_bytes` is zero here: the delivered `get_manifest` pull scope
initializes verification accounting, but an advertised digest is not verification.
For incomplete reads, `full_response_s` is null and `elapsed_s` captures the
interrupted duration. For pre-header failure, `status`/`headers_s` are null.
If a retained initial row loses its terminal update to a collection write failure,
`elapsed_s`, `full_response_s` and the call's `chain_elapsed_s` are null,
`body_state` is `unknown`, and the chain is `incomplete`. A lost scope completion
sets `finished_offset_s` to null. Unknown response observation is not a claim that
no response arrived. Retained headers/status remain valid; unavailable terminal
byte totals are null, not the last stored prefix count. `collection.complete`
is false. Export normalizes unfinished records from retained lifecycle state,
without requiring another write after detail storage has frozen.
For example, `{"elapsed_s": null, "full_response_s": null, "body_state": "unknown"}`
is a partial record excerpt, not an additional standalone report shape.
For no-network operations calls/requests are empty, remote/counts are zero;
asset/verification totals remain null unless supported operation metadata proves them.
Authentication group is always present, even when empty. Discovery is present
only when actual non-auth discovery occurs.

Text and JSON are projections of this same model, including references, ranges,
all attempts and unavailable values. JSON mode emits this object on one line;
pretty standalone export uses the same object. Existing diagnostic events may
precede it but never replace it. Version 1 permits additive fields; removals,
type/meaning changes or breaking enum changes require a new version. Readers
ignore unknown fields and handle unknown enum values safely. Private SQLite
tables are schema-v1 implementation detail with no migration/reader contract.

Delivered accounting limitation: incomplete collection can leave upload/presence
counts and acknowledged bytes at zero or a previous subtotal rather than null.
Check `collection.complete` before interpreting these as whole-operation totals;
see the [current accounting reference](../docs/library/request-reports.md#timing-and-accounting).

### PM-3. Metrics, usage and cost

D.3/PM-2 provide per-request and operation latency, counts, error state, byte
observations and completeness. The collector also tracks bounded spool usage for
local validation; no second automatic diagnostics stream is introduced.
Part I.8 metrics map to dispatch/model equality, secret-canary assertions and
existing test outcomes, not claims inferred from log presence.

There is no backend and no remote usage/identity exporter. A caller may retain
the existing local log for longitudinal operation frequency analysis under their
own retention/privacy policy. The approved scope excludes per-customer identity,
adoption/churn and remote analytics collection; this is a non-goal, not a claim
that an adoption measurement requirement has been met or an undocumented approved
deferral. Local operation counts and caller-retained reports provide usage evidence
for that caller only. Part I.8 adds manual, observed-case usefulness assessment;
neither source establishes population adoption/retention. Adding that capability
would require a separately approved linked scope and privacy design.
Cost-to-serve is local CPU/disk/elapsed overhead, measured by paired report-on/off
fixtures; hosting/exporter cost is zero because none is introduced.
Overhead acceptance remains the explicit pre-activation decision in Part I.10.

### PM-4. Authentication, authorization and networking

Preserve current Docker credential resolution, anonymous/basic/bearer behavior,
repository pull/push scopes, token realm and authentication-origin validation.
Token payloads/headers never enter collector records. No account, role, token
refresh capability or broader scope is added. Reporting must not retry a request.
Observe only existing registry/auth/storage routes over their configured HTTP(S),
proxy and CA policy. No new listening port, firewall, private endpoint or public
service is introduced. Existing insecure mode remains explicit and unchanged.

### PM-5. Failure and boundary behavior

| Condition | Defined behavior |
| --- | --- |
| Invalid configuration/spool parent | Raise sanitized RequestReportError/ValueError before collection/network; no silent default path |
| Connect/timeout before headers | Retain physical attempt, nullable response fields and exception type; preserve original failure |
| Body read/consumer error or early close | Keep status/headers and elapsed; full response null/incomplete; no eager retry or payload read |
| 401/404/429 and other non-success status | Retain each request unchanged; operation policy determines challenge/retry/expected missing/failure |
| Redirect rejected, malformed or too many hops | Keep every sent hop and sanitized target if safe; chain blocked/failed; no invented destination call |
| Retry/range/entity restart | Retain old records and actual repeated sends; accepted asset bytes reset only under existing policy |
| Cancellation or immutable exception | Join/drain workers and close responses; finalize available report; propagate same primary exception |
| Spool ceiling/disk-full/SQLite lock or collection write error | Freeze stored detail, continue constant-size dispatch/missing counters and invocation clocks, mark incomplete, unavailable unique/asset totals null; do not alter transfer/publication policy |
| Sole collection failure after operation success | Make report available as incomplete; surface RequestReportError/nonzero CLI after result without rollback claim |
| Primary operation plus collection failure | Preserve operation error; report collection failure as secondary using existing helper |
| Export/stderr/log broken pipe | Preserve sink/primary exception; avoid repeated writes to failed sink; do not print success-shaped replacement |
| Collector/response cleanup failure | Propagate sole failure, log secondary failure without replacing primary; remove only owned spool |
| Unsupported custom transport that bypasses observer | Explicit coverage error before dispatch when detectable; never claim complete coverage or instrument borrowed adapters globally |
| Empty/local-only/embedded/skipped work | Zero actual requests, truthful asset states; never diagnostic probes |

`missing_request_count` is incremented for dispatched requests without retained
records, not for lost metadata updates to an already stored request. Such an
update still makes collection incomplete. A partially updated record becomes
explicitly incomplete/unknown; do not use stale values as exact completion.
Unknown terminal timings use the nullable fields in PM-2; they never become zero
or a fabricated duration. Test a stored dispatch/header row whose EOF/close update
cannot be persisted, including lost child-scope completion.
Counters and invocation clocks are constant-size state and survive detail-storage
failure. If even coverage cannot be established, collection fails visibly, not as
an empty report.

Collector exit on a sole collection error raises only after callers can access
the report within the collector lifetime; the CLI catches/maps it after operation
and result notification. Primary errors always win. Retry timeouts/backoff,
nonseekable upload replay limits, bounded reads and uncertain publication remain
owned by existing operations, not the report.

### E. Risk identification and assessment

| Category | Assessed risk | Mitigation |
| --- | --- | --- |
| Breaking changes | Automatic stderr/log content on supported operations | F; verbosity-zero suppression and result isolation |
| Security/auth | URLs, headers, exception messages and redirect credentials | G/PM-4; before-retention allowlist and unchanged protections |
| Privacy | Sensitive repository metadata in local spool/log | H; private scope, no exporter, owner-controlled retention |
| Dependencies/infrastructure | SQLite budget and locks; Requests versions | J/PM-5; bounded storage, compatibility tests, explicit failures |
| Deployment/buildout | Partially instrumented commands on a release | K; CLI activation ships after complete operation coverage |
| Multi-tenancy/noisy neighbor | Concurrent local invocations | L; separate stores and budgets, no global collector |
| Regression | Telemetry/auth/reader/coordinator/graph/push/CLI | M/PM-7; focused existing suites plus exact scenario fixtures |

### F. Compatibility and breaking changes

Automatic text diagnostics are an intentional CLI default change from today's
all-opt-in telemetry. Explain the change in release/user documentation; existing
verbosity zero suppresses it. Formats/log destinations are reused, not duplicated.
No command result/payload schema changes or library auto-enablement.
Do not claim legacy metrics are complete merely because request reports are.
New readers/adapters must remain compatible with current/minimum Requests/urllib3
and Click tests. Unrelated operations keep their existing opt-in telemetry behavior.

### G. Security risk management

Security disposition: this document provides the scoped threat model below;
neither an independent security review nor implemented-component sign-off has
occurred. No code exists to approve yet, and no compliance attestation is claimed.
The model/transport/CLI implementers apply the controls in their existing work
items; integrated validation [#262](https://github.com/toddysm/regshape/issues/262)
must record reviewer identity, reviewed commit/scope, findings/disposition and
test evidence for the actual spool and observers. The repository owner accepts
that disposition before default-on delivery/release. Unresolved credential,
storage or transport-safety findings are release blockers. Design-PR approval is
not a substitute for this implemented-component review.

Trust boundaries: untrusted registry/auth/redirect responses enter an observed
request/reader; sanitized invocation metadata crosses into private SQLite;
escaped output crosses into borrowed stderr/log/export sinks. Local callers
control their spool parent and retained logs. Protect credentials, sensitive
repository metadata, payload integrity and publication/error semantics; this
is not protection from a privileged local attacker.

| Threat | Control | Required validation |
| --- | --- | --- |
| Credentials or signed URLs retained by observer/spool | Sanitize before retention; omit headers, bodies and raw exception text; ephemeral equality key only | Secret canaries in spool/journal/text/JSON/log, including auth/redirect failures |
| Terminal/SQL injection from remote labels/paths | Parameter binding, escaped controls/bidi, opaque-path redaction | Malicious metadata through retained records and every renderer |
| Another local user reads or replaces spool files | Private owned directory/files; validate trusted parent; no borrowed-file deletion | Permissions, link/path substitution and cleanup ownership on supported platforms |
| Exhaustion/lock contention corrupts diagnostics or masks operation failure | Bounded transactions/budget, explicit incomplete state, primary-error precedence | Overflow/disk-full/lock/write/cleanup fault injection |
| Observer changes streams, replay, credentials or request destinations | Preserve response/adapter ownership and existing origin/redirect/retry policies | Buffered/streamed/worker/upload compatibility and credential-origin tests |

Current policy reconciliation: [shared sanitization](../src/regshape/libs/decorators/sanitization.py)
implements [contextual safe disclosure and explicit unsafe mode](url-redaction.md#d-design-and-exact-disclosure-policy).
In safe mode, userinfo/fragments are removed; finite proven resource paths and
public query values remain, while credential/signature/session/identity values
and unclassified names/segments receive reason-bearing markers. Upload suffixes
use `<redacted:upload-session>`, not a public session identifier. Explicit unsafe
capture preserves observed URL components and persists its schema-2 mode before
records; reports, exports, enabled logs and crash spools may contain credentials.
Neither mode retains report headers/payloads or raw exception strings.
Header/body/error protections and transport policy remain in effect. There is
no promise that arbitrary signed paths can be recognized by regex. The original
blanket markers in the locked samples above are historical, not current output.

Use the ephemeral HMAC key solely for equality so sanitized paths do not collapse
endpoint counts. Do not retain a reverse map to raw URL keys. No new encryption
scheme, TLS policy or customer-managed key service; private spool permissions are
0700 directory/0600 files with platform-appropriate equivalents. SQLite parameter
binding, not string SQL interpolation. Escape control characters/terminal escape
sequences, line breaks and bidirectional format controls in text; JSON encoding
does not authorize unsafe terminal rendering. Test planted secrets in every
retention/output path, not only the console.

### H. Privacy and data sovereignty

Collector-owned local metadata lives only until collector close; delete owned
files on normal/error exit. Do not erase borrowed streams/logs. Abrupt process
death may leave a private spool; document targeted owner cleanup without deleting
unrelated files. Logs and standalone exports have caller-controlled retention.
No backup, customer identifier, analytics account or cross-region export is added.
User-selected network/log mounts can move metadata outside the local machine;
that is caller policy, not a RegShape residency guarantee. No secret/EUII data is
required; names/emails/tokens from authentication are not recorded.

### I. Operability

Health is complete accounting, consistent monotonic durations, truthful outcomes
and preserved transfer behavior. Per component: adapter dispatch/header/failure
records, reader EOF/error/close state, scope outcomes, collector completeness,
and renderer/export failures. Text/JSON expose these to the caller; existing
secondary-failure logging reports collection/cleanup failures by safe type.
No service monitors or remote service-level objectives are introduced.
Part I.11 defines triage; integrated tests detect missing calls and invalid timing.

### J. Dependencies

No new third-party dependency. Use Python's SQLite, threading/contextvars,
hashlib/HMAC and existing Requests/urllib3. Library imports must remain cycle-free
and framework-independent. SQLite is local, available with supported Python
distributions; missing SQLite is a visible reporting prerequisite failure, not
silent unbounded-memory fallback. Filesystem availability/permission/space/locks
are caller environment constraints. Requests adapters, pools and response readers
are the long-pole compatibility risk; preserve minimum-version CI coverage.

### K. Deployment and buildout

Ship through existing Python build/package/release automation only after the
required items and close-out merge. No service deployment, region backfill or
database migration; each report spool is fresh and private. Additive Python
configuration defaults None, so no caller config backfill is required.
Activate CLI automatic reporting only after pull/push coverage is complete;
intermediate library PRs do not prematurely enable partial default reports.
Manual review/release approval is a governance gate, not manual infrastructure.

### L. Concurrent isolation

No hosted multi-tenant backend. Independent invocations own independent
collector/spool/key/context. Worker sessions are private; a lock serializes short
bounded SQLite writes, not terminal output or network I/O. Explicitly bind report
context when the coordinator constructs its worker TelemetryConfig; do not rely
on implicit thread ContextVar inheritance. No parent counter resets or global
adapter mutation. Per-invocation budget is not a process-wide fairness guarantee.
Existing request concurrency/range scheduling remains authoritative.

### M. Regression

| Touched area | Preserve / verify |
| --- | --- |
| Telemetry sessions/scenarios | Existing flags/events, restoration, owned logs, primary/secondary exception handling |
| Authentication | Ordinary/pooled origin/realm validation, credentials/scopes, GET/POST fallback and blocked redirects |
| Adapter/readers/upload body | Hook order, leases, bounded/chunked/compressed receipt, EOF, replay and exact exception identity |
| Coordinator/ranges | Physical counting without duplication, worker joins, callback ownership, entity restarts and concurrency |
| Graph/components/layout/Docker | Shared identities and truthful provenance without graph/publication/result changes |
| CLI/progress/warnings | Last report ordering, sink failures, no-progress/non-TTY behavior and stdout/result isolation |
| Packaging/imports | No Click/CLI import from library; existing supported versions and SQLite availability |

This is a shared local package, not a regional partial rollout. K prevents
automatic CLI activation before all supported paths are instrumented.

### N. Rollback

Before release, revert unshipped activation/model changes through reviewed PRs.
After release, verbosity zero suppresses report collection/output; Python callers
omit the collector. A reviewed package rollback/revert removes activation while
preserving existing payload/result contracts. No persisted shared-schema migration:
private spools are disposable and exported JSON remains versioned independently.
Remote mutations made by a real push are irreversible from reporting's perspective;
never delete remote content or imply rollback because diagnostics fail.

### PM-6. Delivery breakdown, estimates and sequencing

| Item | Deliverable | Immediate prerequisites | Indicative implement / test / rollout effort |
| --- | --- | --- | --- |
| [#256](https://github.com/toddysm/regshape/issues/256) | Locked design, Planned inventory and reviewed PR | Owner manual review before merge | This design session; no runtime build |
| [#257](https://github.com/toddysm/regshape/issues/257) | Model, scopes, sanitized bounded spool and export | #256 merged | 2-3 / 1-2 / 0.5 engineer-days |
| [#258](https://github.com/toddysm/regshape/issues/258) | Physical HTTP/auth/response lifecycle | #257 | 3-5 / 2-3 / 0.5 engineer-days |
| [#259](https://github.com/toddysm/regshape/issues/259) | Pull/component/range/shared-asset attribution | #258 | 2-3 / 1-2 / 0.5 engineer-days |
| [#260](https://github.com/toddysm/regshape/issues/260) | Push/upload/mount/Docker attribution | #258 | 2-3 / 1-2 / 0.5 engineer-days |
| [#261](https://github.com/toddysm/regshape/issues/261) | Automatic CLI text/JSON and final handoff | #259, #260 | 2-3 / 1-2 / 0.5 engineer-days |
| [#262](https://github.com/toddysm/regshape/issues/262) | Integrated exact accounting, compatibility and resources | #261 | 1 / 2-3 / 0.5 engineer-days |
| [#263](https://github.com/toddysm/regshape/issues/263) | Required final user/library/CLI docs | #262 | 1-2 / 0.5 / 0.5 engineer-days |

Estimates are engineering planning ranges, not owner-approved deadlines or
performance commitments. Rollout effort covers review/integration and rollback
readiness, not release publication. Long poles are response-reader compatibility,
auth policy integration and spool failure truthfulness. Native sub-issues retain
complete captured acceptance criteria; changed scope requires a new linked item.
Pull and push items are independent after the observer; each ships in its own PR.
Before starting build, approve item scope, owned branches and testing mode again.

### PM-7. Validation plan and CI

| Test level | Required assertions |
| --- | --- |
| Model/unit | Exact fields/nulls/units/provenance, causal call ID/attempt pairs, scope isolation, shared references, bounded iteration, no-network states, serialization equivalence |
| Synthetic HTTP integration | Dispatch log equals physical rows for all methods, repeated token endpoints, GET/POST fallback, asset 401s, retries/ranges and multi-hop redirects |
| Deterministic timing | Headers vs full/incomplete body, upload response, per-hop/chain gaps, pooled queue exclusion, parallel overlap and final operation boundaries |
| Failure/cancellation | Pre-header errors, malformed/rejected redirects, read errors, immutable primary exceptions, worker drainage, spool/sink/cleanup failures |
| CLI end-to-end | Every matrix command, exact text/JSON semantics, result/error/warning/report order, verbosity-zero no acquisition, stdout byte/schema isolation, non-TTY/no-progress/log output |
| Resource/security | Private storage, 256 MiB overflow, bounded cache/page iteration, 1k/100k metadata workload evidence, no secret in spool/text/JSON/log, malicious terminal values |
| Compatibility/regression | Existing telemetry/import/auth/stream/replay/graph/coordinator/progress/publication suites, minimum Requests/urllib3 and Click, native platform guards |

Use existing pytest files where practical and focused new report tests where
needed. Assert exact expected counts/timestamps/field values, not headings or
language/framework behavior. Synthetic HTTP fixtures dispatch only as part of
tested operations; no diagnostic-only real-registry probes. Existing hosted
[Tests workflow](../.github/workflows/tests.yml) runs new pytest tests on PRs
and main; extend explicit minimum-version/platform selectors so new cases are not
omitted. Current hosted jobs include Python 3.10-3.12, Requests/urllib3 legacy,
minimum Click and native platforms. Do not modify or rerun owner-approved layout
benchmark inputs to validate report metadata. Documentation-only design changes
need link/JSON checks and self-review, not new runtime tests or dependency installs.

### O. Next actions and launch gate

The owner authorized all review fixes and conditional design-PR merge on
2026-12-02 UTC. Settle every thread and current-head hosted CI/automated review
before merging #265 and completing design #256. Then separately authorize implementation
and its mutation/testing scope. Required implementation, validation and final
documentation remain pending. Before closing #254, merge a reviewed inventory
close-out moving the capability to Implemented only after every required child
is complete, including #263. No release is implied. Partner/legal collaboration
is not applicable to this local telemetry extension; maintainer review and final
user documentation are required.

### P. References

- [Captured requirements #254](https://github.com/toddysm/regshape/issues/254).
- [Existing telemetry design](telemetry-enhancements.md) and
  [library session reference](../docs/library/telemetry.md).
- [SDK/CLI architecture](architecture.md).
- [Artifact pull design](cli/artifact-pull.md),
  [parallel download design](operations/parallel-downloads.md),
  [component design](operations/artifact-components.md).
- [Current capability inventory and telemetry limitations](../docs/project-state.md).
