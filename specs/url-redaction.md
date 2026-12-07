# Useful URLs with targeted secret redaction

<!-- doc-type: reference -->

- Status: **Proposal revision 4 - review clarifications incorporated;
  not implemented.**
- Tracking: [#290](https://github.com/toddysm/regshape/issues/290).
- Planning format: full product requirements and engineering design.
- Author: Copilot, at the repository owner's request, 2026-12-07.
- Investigated baseline: `4b9d619a6ae539248d9420ff3274989eb00cb87e`.
- Approval scope: the policy, examples, compatibility tradeoffs and breakdown
  below. The owner has authorized addressing review and merging the design
  after green checks, then filing children; implementation is not authorized.

The owner accepted the proposed safe default and `--unsafe-urls` command shape,
and requested this document as a pull request for full design review.
Revision 2 added an explicitly selected mode with **no URL redaction**.
Revision 3 closes review gaps in provenance, header/error disclosure, storage
cleanup, compatibility, measurable acceptance and delivery dependencies.
Revision 4 extends error protection to upload sessions and echoed registry
payloads, and requires a security-preserving rollback rather than an unchanged
older release with known diagnostic bypasses.
Sections describing redaction apply
to the default mode; sections 7B and D7 define the explicit exception. This is
an additional requested obligation, not a rewrite of #290's frozen body.

All credentials below are deliberately synthetic. Markers such as
`<redacted:signature>` are diagnostic text, not usable request targets. Full
digests are shown; production output must not shorten them.

## Part I - Product requirements

### 1. Executive overview

Make request reports useful for identifying registry resources and following
storage redirects without persisting credentials by default. Keep public
resource metadata visible; replace only secret-bearing or unclassified
components, with a reason. An explicit `--unsafe-urls` selection preserves all
URL components and intentionally makes diagnostics credential-bearing.
Implement the policy in the Python library and reuse it in the command-line
interface (CLI), exports and related diagnostic output.

### 2. Problem and evidence

The owner reported indistinguishable URLs after pulling
`docker.io/library/python:3.14` in
[#290](https://github.com/toddysm/regshape/issues/290).
A network-free reproduction on the baseline above confirms that ordinary
manifest, tag-list, blob and storage paths all become `/<redacted-path>`.
Authentication retains `/token` but hides its complete query.

Root causes:

- The [sanitizer](../src/regshape/libs/decorators/sanitization.py) defaults to
  suppressing almost every path and the entire query.
- The [physical observer](../src/regshape/libs/transport/observation.py) does
  not supply validated path context.
- The [collector](../src/regshape/libs/decorators/request_report.py) sanitizes
  original, physical, redirected and terminal endpoints again. Fixing only the
  renderer or only one observer call cannot solve the problem.
- [Legacy debug diagnostics](../src/regshape/libs/decorators/call_details.py)
  are a separate stream: non-authentication request URLs and response Location
  headers can currently bypass report sanitization.

> NOTE: Evidence is one owner report plus deterministic source-level
> reproduction, not a three-customer study or a measured population-wide rate.

### 3. Customer scenarios

**S1 - Pull diagnosis.** The owner pulls an artifact and sees several layer
requests followed by two redirects on one storage host. Previously the paths
looked identical. With this fix the owner can recognize each registry resource,
the storage object digest and the dispatched hop order, without copying a
working signed-access URL into a ticket.

**S2 - Authentication and pagination.** A Python integrator examines token
negotiation or a tag-list request. They can identify the token service, requested
repository permissions, page size and ordinary tag cursor. Account identifiers,
credentials and opaque continuation tokens remain hidden.

**S3 - Unsafe or unknown destination.** A registry redirects to an unfamiliar
path containing a capability token. The owner sees the destination origin,
safe proven segments and explicit unclassified/credential markers. If transport
rejects the destination, the report shows the proposed target, not a fabricated
successful request or final endpoint.

**S4 - Private provider diagnosis with unsafe URLs.** A registry integrator
cannot diagnose a provider-specific capability path from the safe markers.
In an access-controlled terminal, they explicitly rerun a read-only request
with `--debug-calls --unsafe-urls`, or select unsafe collection in Python,
to compare the complete observed URL with their provider configuration.
They see the credential warning and, when reporting is active, the exact
private spool location. They keep raw output private, remove any retained
unsafe artifacts and report only a synthetic route shape. Unsafe mode
neither enables logging nor grants permission to repeat a mutating operation.

### 4. Outcomes, requirements and scope

All seven acceptance criteria in #290 remain required; none is rewritten.

| Requirement | Outcome |
| --- | --- |
| R1 | Recognizable manifest, tag, referrer, catalog and blob endpoints, based on operation-owned context. |
| R2 | Recognizable supported storage paths and every actually dispatched redirect hop, with method, status and destination in the existing report format. |
| R3 | Component-level path/query redaction, with a documented finite disclosure policy and visible reasons. |
| R4 | In default mode, no credentials, upload sessions or signed-access secrets in report storage, console, structured export or related diagnostic logs. Explicit unsafe URL disclosure is the R8 exception. |
| R5 | Identical library/CLI policy; unchanged counts, grouping, endpoint equality, timings, attribution and failure precedence. |
| R6 | Focused regression tests for safe endpoints, redirects, secret canaries, malformed inputs and output escaping. |
| R7 | Updated library/schema guidance, command reference and worked user examples. |
| R8 | Explicit per-invocation unsafe URL mode, requested after the original issue capture: no URL component redaction, safe default unchanged, with a clear warning and library/CLI parity. |

**Completion policy:** all R1-R8, including required final documentation, gate
feature completion. R8 is separately filed because it adds an obligation to
the original frozen issue, not because it is optional or deferred. Safe
diagnostic hardening can land before unsafe mode; PM-6 orders it that way.
Keep #290 open as the tracking parent throughout design merge and child
creation. Eventual closure requires verified full delivery, inventory
close-out and separate owner authorization.
No extra network requests,
redirect following, retries or authentication changes.
No new report for commands that do not already collect one. No general-purpose
payload inspection, provider discovery service or configurable redaction engine.

### 5. Existing internal solution

Extend the shared sanitizer, explicit operation/asset bindings and existing
report fields. Keep the existing private store and endpoint fingerprinting;
do not introduce a second report model or CLI-only redaction.

### 6. External alternatives

A packet capture or raw HTTP debug dump is not an acceptable replacement:
it can expose working credentials and does not provide existing report grouping.
A competitive product survey is unnecessary for this bounded defect.

### 7. Desired experience

Existing command shapes, result output, report layout and verbosity controls
remain. Python callers receive the same safe endpoint strings as CLI users.
By default, unknown components contain reason-bearing markers rather than
pretending to be safe. Web user interface, infrastructure templates and packaging changes are
not applicable to this library defect.

**Important disclosure boundary:** a URL alone cannot prove that an arbitrary
path segment is public rather than a bearer credential. This proposal preserves
complete known registry paths and supported storage templates; it does **not**
promise to display every custom storage path verbatim. Unknown segments remain
redacted until their non-secret meaning is explicitly supported. Explicit
unsafe URL mode bypasses this disclosure classification without changing
transport security.

#### 7A. URL examples: exact proposed displays

These are specification examples, not results from an implemented fix.

**Authentication - preserve service and repository permissions; remove userinfo.**

Before:

```text
https://demo:example-password@auth.example/token?service=registry.example&scope=repository%3Ateam%2Fapp%3Apull&account=demo&access_token=example-token
```

After:

```text
https://auth.example/token?service=registry.example&scope=repository%3Ateam%2Fapp%3Apull&account=<redacted:identity>&access_token=<redacted:credential>
```

An ordinary request without credentials simply remains:

```text
https://auth.example/token?service=registry.example&scope=repository%3Ateam%2Fapp%3Apull
```

**Manifest selected by tag - unchanged.**

```text
https://registry.example/v2/team/app/manifests/latest
```

**Manifest selected by digest - unchanged.**

```text
https://registry.example/v2/team/app/manifests/sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
```

**Tag listing and ordinary pagination - unchanged.**

```text
https://registry.example/v2/team/app/tags/list?n=100&last=v1.9.0
```

A tag identifies a manifest through `/manifests/<tag>`; tag listing uses
`/tags/list`. These are distinct operations, not a proposed `/tags/<tag>` route.

**Layer - unchanged blob URL.**

```text
https://registry.example/v2/team/app/blobs/sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
```

The same blob route can retrieve configuration or other content. Classification
as Layer comes from operation metadata, never a guess based on the URL.

**Signed storage layer - retain object path and expiration; redact access material.**

Before:

```text
https://storage.example/docker/registry/v2/blobs/sha256/01/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef/data?X-Amz-Expires=300&X-Amz-Credential=example-key-scope&X-Amz-Signature=example-signature&X-Amz-Security-Token=example-session
```

After:

```text
https://storage.example/docker/registry/v2/blobs/sha256/01/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef/data?X-Amz-Expires=300&X-Amz-Credential=<redacted:credential>&X-Amz-Signature=<redacted:signature>&X-Amz-Security-Token=<redacted:credential>
```

**Upload session - preserve repository, route and commit digest.**

Before:

```text
https://registry.example/v2/team/app/blobs/uploads/example-private-session?_state=example-state&digest=sha256%3A0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
```

After:

```text
https://registry.example/v2/team/app/blobs/uploads/<redacted:upload-session>?_state=<redacted:session>&digest=sha256%3A0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
```

**Path credential - preserve only supported surrounding structure.**

For a supported `/download/<capability>/<digest>` storage template:

```text
Before: https://cdn.example/download/example-capability/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
After:  https://cdn.example/download/<redacted:path-credential>/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
```

For an unsupported custom route, preserve segment boundaries, not guessed words:

```text
Before: https://cdn.example/custom/example-opaque-value/file?continuation=example-cursor
After:  https://cdn.example/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>?<redacted:parameter-name>=<redacted:unclassified>
```

**Success view - one exact physical-request excerpt from the existing layout.**
A relative Location on the first storage response resolves to the same host's
`/registry-v2/docker/...` object. All three rows represent real dispatches.

```text
  #4  GET https://registry.example/v2/team/app/blobs/sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
      Status: 302
      Time to headers: 0.020000 s
      Time to full response: 0.020000 s
      Body state: complete
      Elapsed: 0.020000 s
      Redirect target: https://storage.example/docker/registry/v2/blobs/sha256/01/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef/data?sig=<redacted:signature>
      Redirects to #5
  #5  GET https://storage.example/docker/registry/v2/blobs/sha256/01/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef/data?sig=<redacted:signature>
      Status: 307
      Time to headers: 0.030000 s
      Time to full response: 0.030000 s
      Body state: complete
      Elapsed: 0.030000 s
      Redirect target: https://storage.example/registry-v2/docker/registry/v2/blobs/sha256/01/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef/data?sig=<redacted:signature>
      Redirects to #6
  #6  GET https://storage.example/registry-v2/docker/registry/v2/blobs/sha256/01/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef/data?sig=<redacted:signature>
      Status: 200
      Time to headers: 0.040000 s
      Time to full response: 0.240000 s
      Body state: complete
      Elapsed: 0.240000 s
```

**Blocked-target view - no extra request or successful final endpoint.**
This is the existing call excerpt with useful sanitized URLs substituted.

```text
  Call call-7, attempt 1 (initial)
  Original: https://registry.example/v2/team/app/blobs/sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
  Last observed endpoint: https://registry.example/v2/team/app/blobs/sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
  Chain state: blocked
  Not followed: blocked by policy
```

Its request row may contain a sanitized `Redirect target`, but has no
`Redirects to #...` without a subsequent dispatch. Malformed target warnings
must remain fixed safe messages without including the raw URL.

#### 7B. Proposed CLI: `--unsafe-urls`

Add **one boolean flag**, default off, to existing shared leaf-command telemetry
options. No short alias, environment-variable default, persistent setting,
new command or second confirmation flag. The user must select it explicitly
for each invocation. Like `--debug-calls`, it goes after the leaf command;
root `--log-file` still goes before the command group.

Proposed help text:

```text
--unsafe-urls  Disable all URL redaction in diagnostic output, including logs.
               WARNING: URLs may contain live credentials and signed access tokens.
```

Default behavior requires no new parameter:

```bash
regshape artifact pull -a registry.example/team/app:latest -o ./safe-layout
```

Unsafe automatic request report:

```bash
regshape artifact pull -a registry.example/team/app:latest \
  -o ./unsafe-layout --unsafe-urls
```

Authentication debug output:

```bash
regshape auth login --registry registry.example --debug-calls --unsafe-urls
```

Manifest report:

```bash
regshape manifest get -a registry.example/team/app:latest \
  -o ./manifest.json --unsafe-urls
```

Tag-list debug output:

```bash
regshape tag list -a registry.example/team/app --n 100 \
  --debug-calls --unsafe-urls
```

Layer report, selecting zero-based layer 0:

```bash
regshape layer get -a registry.example/team/app:latest --index 0 \
  -o ./layer.bin --unsafe-urls
```

JSON diagnostics and an intentionally credential-bearing log:

```bash
regshape --log-file ./unsafe-requests.jsonl artifact pull \
  -a registry.example/team/app:latest -o ./unsafe-json-layout \
  --telemetry-format json --unsafe-urls
```

All commands/arguments other than `--unsafe-urls` already exist. These examples
are proposed syntax, not commands that were executed. Normal pull/output
preconditions remain, including fresh output paths.

Behavior:

- The flag affects diagnostic URL fields in text, JSON, original/final/last
  endpoints, redirect targets, URL-valued headers and enabled logs. It removes
  **all** URL redaction: userinfo, paths, query names/values, fragments and
  unknown/provider-specific components are preserved when present in the
  observed URL. No remaining secret-name filter runs on those URL values.
- HTTP clients may normalize a URL before dispatch. Preserve the observed
  prepared URL, not a reconstructed promise of the original typed spelling.
  Fragments may appear in diagnostic metadata but are not sent as request targets.
- The same URL disclosure mode applies to all diagnostic destinations for that
  invocation. No silently redacted log alongside an unsafe console report.
  Existing stdout results/artifact bytes are unchanged.
- It does not enable `--debug-calls`, create new command report coverage, enable
  logging, or imply `--insecure`. In particular auth login and tag list still
  need `--debug-calls` for request URL diagnostics; standalone reports are not
  added. Transport encryption and redirect/credential policies are unchanged.
- `--telemetry-verbosity 0` retains its existing precedence: no diagnostic
  collection/output, unsafe warning or raw report store. The flag has no effect.
- When a URL-emitting diagnostic path is activated, emit one warning before
  unsafe capture/output, with no prompt, including for noninteractive use:

```text
WARNING: --unsafe-urls is enabled. Diagnostic URLs are not redacted and may contain live credentials. Reports, exports, enabled logs and private report spool files must be treated as secrets. Abrupt termination may leave credential-bearing spool files; use the reported private directory for targeted cleanup after verifying the owning process has stopped.
```

Use the existing diagnostic warning channel, not command-result stdout; retain
the warning in the enabled log as well. A non-prompting warning is not an
authorization to change credentials or network policy.
If a collector is used, also print its exact owned private directory and
owner process ID before the first raw URL is stored; see section 11 and D7.
Debug-only commands have no spool directory to report.

**Scope of the name:** this flag disables URL redaction, not every form of
diagnostic protection. Authorization/cookie header values, raw body previews,
local filesystem labels and exception-message policy remain protected as
specified elsewhere. A URL embedded in a structured URL-valued header is an
affected URL; unrelated opaque header credentials are not. Terminal controls
and bidirectional text are still escaped, and JSON string escaping remains
valid. Escaping is representation safety, not redaction.

For the same synthetic storage URL:

```text
Default: https://storage.example/download/<redacted:path-credential>/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef?sig=<redacted:signature>
Unsafe:  https://storage.example/download/example-capability/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef?sig=example-signature
```

### 8. Success metrics

At implementation acceptance: all four ordinary auth/manifest/tag/layer example
families above pass exact-string assertions; all dispatched redirect rows match
the independent dispatch ledger in order; zero synthetic secret canaries occur
in retained/exported diagnostic bytes in default mode. Unsafe mode must instead
preserve every synthetic URL component exactly, subject only to representation
escaping, across report/debug/log outputs. Baseline: deterministic current
manifest/tag/layer/storage examples lose all resource path detail.
Counter-metrics: zero extra dispatches and unchanged report counts, endpoint
identity, timing inputs and transfer results on existing fixtures.
No adoption or commercial improvement claim is made.

### 9. Pricing

Not applicable: no billing or packaging changes.

### 10. Performance and scale

Use the existing metadata budget and paging; no list of all raw URLs or query
items retained across requests. Parsing must be linear in one URL's length.
Discarded secret text must not consume retained-label limits. Retained metadata
still consumes the existing spool budget and can fail explicitly on exhaustion.
No measurements or performance certification are claimed by this design-only
change. The following **implementation acceptance gates** make the comparison
pass/fail rather than informational:

- Reuse the fresh-process metadata driver pattern from
  [the report benchmark](../src/regshape/tests/benchmark_request_report.py),
  without changing owner-approved layout benchmark inputs. Pin and record
  the workload/driver hash, baseline and candidate commits, dependency
  versions, native operating system, Python and machine. Replay identical
  synthetic auth/registry/storage/redirect events, with 1 KiB signed queries,
  at 1,000 and 10,000 physical requests and concurrency 1 and 4. No network.
- For each workload, collect three warmups and 20 measured fresh processes
  per variant, alternating baseline and candidate to limit drift. Compare
  current safe reporting with candidate safe reporting. Compare candidate
  unsafe reporting with candidate safe reporting on the same inputs.
- Both comparisons must have median collection elapsed time and each
  text/JSON export elapsed time at most **1.20 times** the reference median;
  nearest-rank 95th percentile at most **1.25 times** its reference value;
  and peak resident memory at most **8 MiB above** the reference maximum.
- For spool growth, let `U` be the positive increase in total UTF-8 bytes of
  all persisted URL-field occurrences in the candidate versus its reference,
  counting repeated call/request/redirect/final fields separately. Candidate
  on-disk bytes must be at most **reference bytes + 2 * U + 2 MiB**. Measure
  before close with the same 256 MiB budget. No incomplete collection,
  missing records, changed dispatch count or changed endpoint equality passes.

Exceeding any gate blocks implementation acceptance: optimize and rerun, or
obtain an explicitly reviewed design-budget amendment with measured evidence;
do not silently waive a failed comparison. These are local synthetic
acceptance budgets, not production network-latency guarantees or automatic
approval of a different resource benchmark. More text can still exhaust
the existing explicit spool budget on larger caller workloads.

### 11. Observability and troubleshooting

Use existing status, hop sequence, chain state and collection failure fields.
Credential/session markers need no action. An unclassified marker means the
client lacks a safe template. Troubleshoot as follows:

1. Check the origin, status, markers and actually dispatched hop sequence.
   If necessary, privately rerun a **read-only** diagnostic with
   `--debug-calls --unsafe-urls` (or the matching Python settings in D7).
   Use a restricted terminal and do not enable shared logs or paste raw output
   into an issue. This is optional self-service diagnosis, not a way to make
   the original safe export reveal discarded values. Never repeat an upload,
   delete or other mutation merely to recover diagnostic detail.
2. Report unsupported providers/routes through the repository's
   [new-issue form](https://github.com/toddysm/regshape/issues/new).
   Include version, command shape, provider, safe output and a **synthetic**
   path/query shape with invented host/account/token/signature values.
   Do not submit a working signed URL, raw unsafe export or credential file.
3. Remove retained unsafe output/logs when no longer needed. Normal collector
   close deletes its private spool. Abrupt termination can leave it behind:
   use the startup diagnostic's absolute `.regshape-private-*` directory,
   process ID and the directory's non-secret `report-owner.json` marker.
   Python callers can inspect `collector.spool_directory` before close.
4. Before manual deletion, verify the exact directory belongs to this run
   and your user, is not a symlink, and its recorded process ID **and process
   start identity** no longer identify a live owner. A reused process ID,
   missing marker or uncertain ownership is not proof of an orphan: stop
   and seek maintainer help rather than guessing from directory age.
   Inspect only that directory; never sweep the temporary parent.
5. Once orphan ownership and stopped-process status are established, unlink
   only its verified regular `report.sqlite` and `report-owner.json` files,
   then remove the now-empty exact directory. Unexpected entries require
   investigation, not recursive deletion. No wildcard cleanup or reopening
   the database for export/recovery is supported. Unlinking is not guaranteed
   secure erasure of filesystem snapshots or backups; revoke exposed
   credentials separately if their confidentiality is in doubt.

`report_coverage` or spool failures remain explicit; they are not authentication
failures or permission to replay an upload.

### 12. Security and privacy

Treat remote URLs and Location values as untrusted. Sanitization happens before
report persistence or diagnostic emission by default. Unsafe mode explicitly
permits raw URL credentials in both private report storage and output; see D7.
Private namespaces retain the existing 0700 directory/0600 file protections,
but an orphan unsafe spool remains credential-bearing until safely removed
as in section 11. The startup warning explicitly calls out this crash risk.
Repository names, tags, digests,
public service identities and approved signing metadata are intentionally
disclosed, so reports can still contain private artifact metadata.
Existing local filesystem protections and caller-controlled export retention
remain; no external telemetry, new network access, identity or permission is
introduced. Transport encryption is not a reason to persist access credentials.
This proposal makes no new regulatory/compliance certification.

### 13. Risks

The main default-mode risks are leaking an unknown credential, trusting a foreign `/v2/`
lookalike, re-redacting safe output at a later boundary, and increased stored
metadata. Mitigations are finite contextual disclosure, origin binding,
idempotent sanitization tests, and unchanged explicit budget enforcement.
Custom storage routes may remain partially hidden; this is intentional, visible
and subject to the owner's approval, not claimed universal provider support.
Unsafe mode intentionally exposes URL credentials; warnings and explicit
invocation selection do not make those reports safe to share.

### 14. Rollout and milestones

Gate 1: owner reviews this policy and breakdown in the design pull request.
Gate 2: separately authorize implementation and its testing mode. Gate 3: focused and
existing regression validation plus documentation are complete. Gate 4: reviewed
delivery and inventory close-out, then release through existing automation.
Publishing, review fixes and conditional design merge are authorized;
implementation, release date, release assignment and publication are not.

## Part II - Engineering design

### A. Abstract

Replace blanket URL suppression with a single context-aware disclosure policy
owned by the Python library. Registry operations supply already validated
resource identities; physical observers bind those identities to the dispatched
origin rather than recognizing trust from a `/v2/` prefix. Supported storage
templates retain literal routing structure and the operation's blob digest,
while session and capability slots are always replaced. Queries use a finite
semantic allowlist: ordinary authentication scope, pagination and non-credential
signing metadata remain visible; credential fields and unknown components do
not by default. An explicit invocation mode bypasses all URL redaction, not
transport safeguards or terminal escaping. The collector applies the selected
policy before storage, and related debug/log emitters use
the same policy so a safe report cannot be undermined by a raw Location header.
Existing request, call and redirect fields remain strings; schema version 2
explicitly identifies their disclosure mode as specified in D6.
The change does not alter dispatch, retries, redirect authorization, body
consumption, endpoint equality or failure precedence. Unknown routes retain
explicitly marked structure rather than being disclosed speculatively. This
document proposes the policy only; implementation requires separate approval.

### B. Prerequisites

The immutable requirements are in
[#290](https://github.com/toddysm/regshape/issues/290). Existing request reporting
is delivered under [#254](https://github.com/toddysm/regshape/issues/254);
this bug does not reopen its completed obligations. The privacy section of the
[original design](request-reporting.md) and
[library reference](../docs/library/request-reports.md) describes the currently
overly conservative path/query policy and must be reconciled in the fix's docs.

### C. Introduction

Both lack of observer provenance and unconditional re-sanitization currently
erase useful paths. The issue is priority P1. Merely setting
`registry_path=True` everywhere would expose foreign paths/upload secrets;
merely sanitizing during rendering would persist secrets first.

### D. Design and exact disclosure policy

```text
Validated registry/auth operation metadata
                    |
                    v
Actual prepared request + per-hop context
                    |
                    v
Shared URL sanitizer -----> safe debug/log metadata
                    |
                    v
ReportScope collection boundary (same policy, before retention)
                    |
                    v
Existing private store -> Python records -> text / JSON / export / log
```

#### D1. Components retained

| Component | Rule |
| --- | --- |
| Scheme, host, port | Existing normalized HTTP/HTTPS origin behavior; no new scheme support. |
| Registry paths | `/v2/`, `/_catalog` under `/v2/`, and validated repository routes for manifests, blobs, tags, referrers and uploads. Repository/ref/digest must match operation context, not merely a path grammar. |
| Token paths | Existing fixed `/token`, `/oauth2/token`, `/oauth2/v2.0/token`; other realms require a recognized fixed template, not automatic trust in an arbitrary realm path. |
| Storage paths | Fully matched `/docker/registry/v2/blobs/<algorithm>/<prefix>/<digest>/data` and `/registry-v2/docker/registry/v2/blobs/<algorithm>/<prefix>/<digest>/data`; prefix must match the digest and digest must match the operation. |
| Capability paths | `/download/<capability>/<digest>` with the same digest check; capability slot is always redacted. |
| Other paths | Recognized digest segments matching the operation may remain; every unproven segment is `<redacted:unclassified-segment>`. Preserve separators; do not treat readable words or low entropy as proof of safety. |

Storage template matching does not grant transport permission to contact a host.
Unfamiliar origins never inherit registry-path trust. No provider name, hostname
suffix or server-supplied path alone is a disclosure authorization.

#### D2. Exact query-value allowlist

Preserve original pair order, duplicates and safe percent encoding; do not sort,
decode/rewrite the dispatched request, or turn the displayed URL into a request.
Classification decodes parameter names for comparison, case-insensitively;
encoded/mixed-case aliases cannot bypass redaction. Malformed or nested encoding
that cannot be classified safely is unclassified, not treated as a safe field.

| Context | Values that may remain visible |
| --- | --- |
| Authentication | `service` matching the operation's known registry service; `scope` matching known repository and permitted action grammar; `grant_type` only for known literal grant names; `offline_token` only a boolean. |
| Tag/catalog pagination | `n` as an accepted positive integer; `last` only when it equals the matching operation's proven public tag/repository cursor (`public_last` in D4) and passes the endpoint grammar. A tag-shaped but unproven cursor is still hidden. |
| Blob commit/mount | `digest`, `mount`, `from` matching known digest/source-repository metadata. |
| Referrers | `artifactType` only when it matches an explicitly selected media type. |
| Amazon signing metadata | `X-Amz-Algorithm` for known signing literals, `X-Amz-Date` as a timestamp, `X-Amz-Expires` as a bounded integer, `X-Amz-SignedHeaders` as validated protocol header names. |
| Google signing metadata | Equivalent `X-Goog-Algorithm`, `X-Goog-Date`, `X-Goog-Expires`, `X-Goog-SignedHeaders` checks. |
| Azure signing metadata | `sv` as a service-version date, `st`/`se` as timestamps, `sp` as known permission flags, `sr` as a known resource kind, `spr` as `https` or `https,http`. |

Every allowlist rule requires the appropriate context and value validation;
the same name on an unrelated endpoint does not authorize disclosure.
Signing metadata is only eligible on a recognized storage object template.
Any invalid value in an otherwise known safe field becomes
`<redacted:unclassified>`. This is a finite initial list, not a claim that every
non-sensitive vendor parameter has been covered.

#### D3. What is redacted

| Category | Exact treatment and representative names |
| --- | --- |
| URL userinfo | Remove username and password together, including encoded forms and username-only userinfo. No `user:password@` remains. |
| Passwords and client secrets | `<redacted:credential>` for `password`, `passwd`, `pwd`, `client_secret`, `secret`, `api_key`, `apikey`, `key`, `auth`, `authorization`, `proxy_authorization`, `credential`, `credentials`. |
| Tokens and assertions | `<redacted:credential>` for `token`, `access_token`, `refresh_token`, `id_token`, `identity_token`, `bearer_token`, `assertion`, `client_assertion`, `code`, `code_verifier`, `X-Amz-Security-Token`, `X-Goog-Security-Token`, `X-Amz-Credential`, `X-Goog-Credential`, `GoogleAccessId`, `AWSAccessKeyId`. |
| Signatures and signed policy | `<redacted:signature>` for `sig`, `signature`, `X-Amz-Signature`, `X-Goog-Signature`, `policy`, `Key-Pair-Id`. Other unlisted signing fields remain unclassified, not disclosed. |
| Account identifiers | `<redacted:identity>` for `account`, `user`, `username`, `login`, `client_id`. |
| Upload/session/anti-forgery state | `<redacted:session>` for `_state`, `state`, `session`, `session_id`, `sessionid`, `upload_id`, `uploadid`; upload-route session suffix is `<redacted:upload-session>`. |
| Path credentials | `<redacted:path-credential>` for the capability slot of a recognized signed-path template. No prefix, suffix or hash of the credential is displayed. |
| Unknown query fields | Unknown names become `<redacted:parameter-name>`, values become `<redacted:unclassified>`. Names may themselves contain credentials; known safe/secret field names above may remain. |
| Unknown path segments | `<redacted:unclassified-segment>` per unproven segment, even if it looks like an ordinary filename. Known public digest equality is not inferred from entropy. |
| Fragments | Omit entirely, including source/destination metadata; fragments are not dispatched request targets. |
| Credential headers | Keep existing Authorization/Proxy-Authorization scheme-only behavior and fully redact Cookie/Set-Cookie; also redact `X-API-Key`, `X-Auth-Token`, `X-Registry-Auth`, `X-Amz-Security-Token` and `X-Goog-API-Key`, case-insensitively. Unknown header values fall under D5. |
| URL-bearing headers | Sanitize Location, Content-Location and URL portions of Link/WWW-Authenticate; malformed structured values are redacted wholly, never emitted raw. Link attributes retain only `rel` with known literal relations `next`, `prev`, `first`, `last` (or a space-separated list of those literals); omit all other attribute names and values. Keep authentication header/body suppression already in place. |

Unknown names are intentionally not a denylist loophole. For example,
`?vendor_ticket=working-secret` is not safe just because `vendor_ticket` was not
named above. Redaction precedes terminal-control and bidirectional escaping.
Control-bearing or ambiguous encoded values never pass semantic validation.

For example, a valid Link target with
`; rel="next"; vendor_ticket="example-secret"` retains `rel="next"` after
URL sanitization, but omits the extension name **and** value. Valid structured
syntax alone is not evidence that an extension is public. Unsafe mode bypasses
redaction of the enclosed URL, not these non-URL attribute protections.

#### D4. Context and collection contract

Add a small immutable `ReportURLContext` in the library, with fields:

| Field | Type and contract |
| --- | --- |
| `kind` | Required literal `registry`, `authentication` or `storage`. |
| `origin` | Required validated HTTP/HTTPS origin only; no userinfo, path, query or fragment. |
| `repository` | Optional already validated non-secret registry repository. |
| `reference` | Optional already validated manifest tag/digest. |
| `digest` | Optional known operation blob digest, required for storage disclosure. |
| `service` | Optional known public authentication-service identity. |
| `mount_from` | Optional known mount-source repository. |
| `artifact_type` | Optional explicitly selected referrer media type. |
| `public_last` | Optional proven public tag/repository pagination cursor for this endpoint, never copied from an unverified Link continuation. |

Missing context never upgrades raw input to trusted registry/storage content.
Context contains no raw signed URL, upload session, account or credential.
Validate field combinations on construction, rejecting invalid context with a
fixed `ValueError` message. Cursor disclosure requires both endpoint grammar
and semantic provenance: an explicitly supplied public tag/repository selector,
or equality with an actual tag/repository item already obtained for the
operation's functional work. For a followed Link, use the relevant public item
from the current page; do not copy `last` from the Link into `public_last`.
If no such evidence exists, hide `last` even when it looks like `release-1`.
Carry at most the relevant scalar cursor, not a persistent inventory/history,
and issue no extra request to prove it.

Add optional keyword-only `url_context: ReportURLContext | None = None` to
`sanitize_report_url` and to URL-taking `ReportScope` methods:
`start_call`, `start_request`, `finish_request`, `record_redirect`, `finish_call`.
Exports of the context type follow existing library conventions.
Keep existing positional calls and the legacy `registry_path` keyword; it never
disables session/query protection, and built-in observers must not use it as a
blanket bypass. A caller specifying conflicting context/legacy hints receives
a fixed `ValueError`, not an unsafe fallback. Document tighter classification
of formerly unvalidated explicit paths as security hardening.

Operation builders bind context where they already know registry, repository,
selector and digest. Do not rely solely on optional asset grouping: ordinary
RegistryClient and low-level library reporting paths also need explicit
context when supplied by a semantic registry operation. Bare arbitrary HTTP
calls without such provenance remain conservative.
Auth wrappers provide service/repository context without retaining tokens.
Workers borrow the correct invocation-local context; unrelated/reentrant calls
cannot inherit it.

On each redirect, resolve a relative Location using the actual prepared URL
before sanitizing. Re-evaluate the target under its own origin/template. A
foreign target cannot reuse registry context, but may use the known asset
digest for safe storage-template matching. Record proposed targets separately
from dispatched rows. Pass equivalent context through original, physical,
redirect, final and last-endpoint collection boundaries.

Sanitizing a safe display twice with the same context must be idempotent.
Existing redaction markers are only recognized in slots that would be redacted
anyway; supplying marker-like raw text cannot authorize an arbitrary safe span.
Do not pass a sanitized display URL into endpoint equality: continue computing
the existing per-invocation keyed fingerprint from the actual prepared
scheme/host/effective-port/path, then discard raw material.

#### D5. Related diagnostic safety and compatibility tradeoff

Use the same sanitizer inside the shared text/JavaScript Object Notation (JSON)
debug formatting path, including direct formatter callers, URL-valued headers,
and log duplication. Audit authentication logs **and raised errors**: current
token-request failure paths embed raw realms/Requests messages in `AuthError`
details that auth login prints. Replace them with fixed safe messages:
`Authentication token request failed: connection error.`,
`Authentication token request failed: timeout.`, or
`Authentication token request failed: request error.` according to the failure.
Do not log the raw exception, attach a raw realm/request to public error fields,
or retain a raw transport exception as its cause/context. Translate after the
raw exception handler has exited, rather than merely hiding its traceback
while leaving a raw chained cause. The same safe error contract applies in
unsafe mode; complete URLs belong only in the explicitly selected URL fields.
Apply this error-disclosure contract to all affected registry/storage failure
helpers and CLI handlers, not only authentication. In particular,
`_raise_for_upload_error` currently includes the upload session in its 404
message; blob/manifest error helpers and the analogous tag/catalog/referrer
helpers propagate server-controlled OCI messages/details or response text.
Do not echo any of those free-form strings or session identifiers in exception
messages, diagnostic cause/context text, console errors, JSON errors or logs.
Use fixed operation/status classifications; preserve existing exception classes,
structured status information, safe codes and failure precedence. For example,
an upload 404 may display `Upload session not found (HTTP 404).`, never its
session ID; a manifest rejection may display
`Manifest request failed (HTTP 400).`, never an echoed signed URL.
Retain only independently proven public context when adding resource metadata.
Raw Requests exceptions caught at affected CLI boundaries must not be printed
unchanged. This is safe error construction/output, not an attempt to sanitize
arbitrary server prose, and it applies in both disclosure modes.
Existing authentication body suppression
must remain, not be relaxed by the more useful token URL.

**Proposed intentional debug change requiring approval:** for the
authentication, registry and redirected storage exchanges covered by this
policy, emit safe diagnostic metadata rather than raw response-body previews
or unstructured server reason text. A response body can echo a working URL or
token; this bug fix must not claim to scrub arbitrary payloads correctly.
Keep status, timings, safe headers and existing measurable body-size metadata;
represent unavailable/suppressed preview data using existing null/omitted
semantics. No extra body reads. Unrelated debugging outside these exchange
paths is not redesigned. Unknown header values on these safe metadata paths
must not be emitted by default: preserve only protocol metadata with explicit
validation, and redact other values with `<redacted:unclassified>`.

The initial safe header-value list is finite: `Host` matching the request origin;
`Accept`/`Content-Type` with validated media-type syntax **and parameter rules
below**; `Content-Length` as a
non-negative integer; `Range`/`Content-Range` with protocol range syntax;
`Docker-Content-Digest` as a valid digest; `Docker-Distribution-API-Version`
as the known registry version literal; `Date` as a protocol date; and
`Retry-After` as a non-negative integer or protocol date. Structured URL
headers use D3 instead. `WWW-Authenticate` retains only recognized scheme,
sanitized realm and context-validated service/scope; other challenge attributes
are omitted. All values that fail these rules are redacted. Authentication
exchanges keep their existing stronger whole-header suppression.

For media types, syntax alone does not authorize parameter disclosure. Retain
only `charset=utf-8` or `charset=us-ascii` on Content-Type, and `q` on Accept
when it is a valid quality value from 0 to 1 with at most three fractional
digits. Omit all other parameter names and values, including media extensions,
boundary strings and syntactically valid `access_token="example-token"`.
Unknown names may themselves contain secrets. A malformed structured header
is redacted wholly. For example,
`Content-Type: application/json; charset=utf-8; access_token="example-token"`
displays only `Content-Type: application/json; charset=utf-8`.
These non-URL protections also remain active in unsafe mode.

This closes the URL/credential bypass in related debug/log output instead of
claiming the metadata-only report policy automatically secures legacy dumps.
The implementation must document the resulting reduction in debug detail.

#### D6. Components and data lifecycle

| Component | Change and impact |
| --- | --- |
| Shared sanitization/header helpers | Contextual path/query classification, markers and safe structured URL-header handling; R1/R3/R4. |
| Semantic registry/auth operations and transport bindings | Supply existing non-secret identities, isolate worker/reentrant context and reclassify each hop; R1/R2/R5. |
| ReportScope and physical observation | Same selected boundary policy at all URL fields; preserve raw equality inputs and safe endpoints in default-mode hop state; R2/R4/R5/R8. |
| Debug/log formatting | Close raw URL/header/preview bypasses for affected exchanges; R4/R5. |
| Report render/export | Consume library-owned selected-mode strings and persisted disclosure provenance without a separate CLI policy; R5/R8. |
| Tests and documentation | Exact output, storage canaries, regressions and disclosure guidance; R6/R7. |

Context lives only for the operation/call/hop that borrows it. Default-mode
report storage retains safe strings, not raw context or raw URLs. Unsafe-mode
storage intentionally retains raw diagnostic URL values as described in D7.
Before accepting any report records, persist the immutable collector
`url_redaction` value in private store metadata; every invocation/report view
inherits that value. Expose read-only `report.url_redaction` to Python callers.
Export reads the stored mode, never the caller's current telemetry setting.
No raw context is persisted to obtain this provenance.

**Export contract:** all new safe and unsafe report writers emit
`"schema_version": 2` and a required top-level
`"url_redaction": "safe"` or `"url_redaction": "unsafe"`. For example:

```json
{"type":"request_report","schema_version":2,"url_redaction":"unsafe","operation":{},"scopes":[],"groups":[],"calls":[],"requests":[],"summary":{},"collection":{}}
```

This envelope illustrates field placement, not a complete valid operation.
Text reports add `URL disclosure: safe` or
`URL disclosure: unsafe (credentials may be present)` below the report title.
The new version is intentional: raw URL semantics must not masquerade as the
old sanitized-only schema. Update schema snapshots/readers and release guidance
in the corresponding implementation and final-docs items. Version-1-only
consumers must reject unsupported version 2 until upgraded, not ignore the
mode and assume safety. Legacy version 1 has no explicit mode provenance;
an importer must label that provenance unspecified, not certify its contents.
Missing/unknown version-2 mode is invalid and must not be relabeled safe.
An external reader/exporter must treat unsafe or unspecified-provenance input
as potentially credential-bearing; removing the mode/warning cannot sanitize it.

No persisted-store migration, old-spool import or backfill is offered; the
private database remains ephemeral and has no recovery/export reader contract.
Previously redacted data cannot be reconstructed. More visible
repository/object metadata and the schema bump require release notice.

#### D7. Library-owned unsafe URL mode

The CLI must select the mode before capture; a renderer-only flag cannot
recover URL components that were already discarded. Proposed additive library
settings are `RequestReportCollector(..., url_redaction="safe")` and
`TelemetryConfig(..., url_redaction="safe")`, both typed as the literal choice
`"safe" | "unsafe"`, with `"safe"` the default. These settings carry the same
policy used by explicit Python callers and the CLI's boolean `--unsafe-urls`.
Unknown mode values raise a fixed `ValueError`; no silent fallback.

The collector's disclosure mode is immutable after creation and applies to
all invocations in that collector. Report scopes inherit it. A supplied
collector and telemetry configuration must agree before request dispatch or
unsafe storage; reject a mismatch explicitly rather than quietly mixing modes.
The exact error is
`ValueError("URL redaction mode mismatch: collector and telemetry configuration must match.")`.
Do not include either URL or any credential in it. Proposed matching setup:

```python
from regshape.libs.decorators import RequestReportCollector, TelemetryConfig

with RequestReportCollector(url_redaction="unsafe") as collector:
    config = TelemetryConfig(
        request_report_collector=collector,
        url_redaction="unsafe",
    )
```

Alternatively set **both** to `"safe"` (or omit both); do not change only the
renderer. The `url_redaction` keywords are proposed additions, not current runtime.
Debug-only commands select the same library policy without inventing a report
collector. Background workers borrow the invocation's selected mode; restoring
a prior context must prevent leakage into later or reentrant safe invocations.

In safe mode, retain D1-D6 exactly. In unsafe mode, bypass URL component
classification/redaction entirely; preserve the observed original, request,
redirect, final, last and source/destination URL values. Apply only existing
terminal/bidirectional/JSON representation escaping. Non-URL header fields,
payload previews, local paths and exception-message policy remain as described
in 7B; do not broaden this into an unredacted payload dump.
Never sanitize an unsafe URL and then attempt to reconstruct hidden values.
Do not pass diagnostic strings back into requests or endpoint fingerprinting.

Raw URL material must not enter a safe report's temporary files even if the
same process previously used unsafe mode. Unsafe reports deliberately do
contain credentials in private spool files, exports and selected log sinks.
Retain existing private-directory/file protections, explicit budget errors,
normal cleanup and abrupt-exit orphan caveats. Never silently shorten an
unsafe URL to fit a retained label or budget.
Add read-only `collector.spool_directory`, the absolute owned namespace path,
available while the collector is open. Before the first raw write, the library
publishes that exact path and owner process ID through the diagnostic channel,
and creates private `report-owner.json` with the disclosure mode, process ID,
process-start identity and creation time, **no URLs or credentials**. This
marker is cleanup evidence, not a crash-recovery database or sole proof of
ownership/liveness; cross-check it as in section 11. Allocation/marker failure
fails explicitly before raw capture and cleans only owned files. Normal close
removes the marker with the database. Keep publication of this deliberately
disclosed managed directory separate from protected user-controlled local
path labels. Debug-only use has neither marker nor storage-location message.

Emit the warning from 7B before acquiring an unsafe URL-emitting diagnostic
path. Direct Python users selecting unsafe collection/export receive the same
fixed non-secret warning through the library diagnostic channel. Retain the
selected mode with invocation metadata so later export can warn as well; no
raw credential appears in the warning. D6 defines required stored and exported
mode provenance and schema version 2. Document that a standalone export
from an unsafe collector contains raw URL credentials and cannot be made safe
merely by removing its warning. Changing export formatting never changes the
collector's capture mode.

### PM-1. Requirements traceability

R1 -> D1/D4, examples auth/manifest/tag/layer.
R2 -> D1/D4, three-row redirect and blocked examples.
R3 -> D2/D3, signed query/upload/capability/unknown examples.
R4 -> D3/D5/D6 and default-mode retained-byte canary assertions.
R5 -> D4/D6, unchanged raw endpoint equality and existing rendering.
R6 -> PM-7. R7 -> the required documentation item in PM-6.
R8 -> 7B/D7, explicit mode selection, warning, full-URL equality and
safe/unsafe isolation tests.
S1 maps to R1/R2/R5; S2 to R1/R3/R4; S3 to R2/R3/R4;
S4 maps to R8/R4/R7 (explicit private diagnosis, safe isolation and cleanup).
No issue acceptance criterion is deferred. General provider discovery and
arbitrary payload scrubbing are explicitly excluded, not promised capabilities.

### PM-2. Interfaces

D4/D7 specify the additive Python interface; D6/D7 specify JSON compatibility.
No new network application programming interface (API), queue or service.
Sanitizers return safe display strings and raise fixed `ValueError` messages
for malformed URLs/contexts. Collector/observer wrappers retain existing
`report_coverage` and collection-failure behavior. No mutating request
idempotency or retry changes are introduced.

### PM-3. Metrics, usage and cost

R1/R2: exact string fixtures and independent dispatch-ledger comparison.
R4: synthetic secret scans across safe report/store/export/debug/log outputs.
R8: exact preservation of synthetic credential-bearing URL values in unsafe
mode, warning delivery and no cross-invocation raw-data leakage.
R5: existing count/timing/fingerprint assertions.
Resource cost is local parsing plus increased retained text; compare identical
synthetic workloads' elapsed time, memory and spool bytes against section 10's
blocking thresholds, without claiming network overhead certification.
No backend/customer-tracking service exists or
is proposed; per-customer adoption/churn collection would be unrelated scope
and a new privacy requirement, not an implied part of this fix.

### PM-4. Authentication, authorization and networking

No identity, role, credential-resolution, token-exchange, firewall, private
endpoint, transport encryption or egress-policy changes. Preserve existing
cross-origin credential stripping, redirect validation and no-probe behavior.
No rotating credential is copied into context; default diagnostics remain
credential-free and R8 is the explicit URL-only disclosure exception.

### PM-5. Failure and boundary behavior

| Condition | Required behavior |
| --- | --- |
| Unsupported path/parameter | Safe reason-bearing marker; not collection failure. |
| Missing/mismatched context | No speculative disclosure; never trust a foreign `/v2/` prefix. |
| Invalid URL, authority or port | Fixed safe error/warning and existing collection coverage semantics; no raw echo. |
| Relative or blocked Location | Resolve for display only; no extra send; no final endpoint inferred. |
| Empty/duplicate/encoded parameters | Retain order and safe duplicates; secret duplicates all redacted; ambiguous encodings fail closed. |
| Oversized input/retained metadata | Discarded secrets do not create an arbitrary raw-input limit; existing retained budget/failure handling remains explicit. |
| Controls/bidirectional text | Escape after classification; never decode controls into terminal output. |
| Report storage/export failure | Preserve primary operation error/result, partial-accounting semantics and existing safe failure codes. |
| Retry, cancellation, concurrent workers | Existing invocation-local attribution, synchronization and failure precedence; no new resend. |
| Unsafe collector/configuration mismatch | Raise the exact `ValueError` in D7 before dispatch/capture; use matching settings as in its Python example. |
| Failed token request | D5's fixed safe AuthError message, fields and cause/context; auth-login stderr and logs contain no raw realm or transport exception. |
| Upload/registry failure | Preserve error class/status/code; use D5's fixed safe operation/status text, never an upload session or server-provided message/detail/body that could echo a credential-bearing URL. |
| Unsafe orphan storage | Warn before capture; publish exact owned directory/owner, create private non-secret marker, and follow section 11's liveness/ownership-checked targeted cleanup. |
| Unsafe flag with verbosity zero | Existing telemetry-off behavior wins; no raw capture, warning or URL emission. |

### E. Risk identification and assessment

- [x] Display compatibility: document new strings and reduced unsafe debug detail.
- [x] Security: contextual finite disclosure and byte-level secret-canary tests.
- [x] Privacy: disclose safe metadata categories and retain caller-owned exports.
- [x] Authentication interaction: preserve auth body/header suppression and
  cross-origin credential boundaries; test both ordinary and pooled clients.
- [x] Deployment/rollback: atomic package change, explicit schema-version-2 migration and caller recovery below.
- [x] Regression: sanitizer, collector, observer, auth, renderer, debug and logs
  covered by the focused suite and existing regression runners.
- [ ] New dependencies/infrastructure: none.
- [ ] Multi-tenant service/noisy-neighbor change: none; existing invocation
  isolation and report quota remain.

### F. Breaking changes

No positional Python interface or ordinary command-result schema changes.
The report export schema moves from 1 to 2 with required disclosure provenance
as in D6; consumers must update their version gate before accepting new exports.
Display strings and safe-query visibility intentionally change. Unsafe legacy
debug previews/header values are suppressed for affected exchanges as in D5.
The new explicit `--unsafe-urls` flag permits raw credential-bearing URL
output only; header/body protections remain. Release/user documentation
must call out these compatibility and privacy tradeoffs.

### G. Security risk management

Threat model: malicious Location/query/path material must not become trusted
metadata, a terminal escape, or a default-mode persisted credential. Explicit
unsafe mode intentionally permits URL credential persistence; its warning is
not a security boundary or protection from copied reports. Use no entropy-only
secret guessing or unkeyed hashes of credentials. Preserve existing ephemeral
key destruction and secure spool lifecycle; introduce no cryptography, key
store or new customer-managed-key requirement. Bound retained metadata with
existing budgets and parse each URL without a global history.

### H. Privacy and data sovereignty

All new processing is local. Unsafe diagnostics are credential-bearing local
artifacts, not sanitized records. No network exporter, backup or cross-region copy
is added. Exports remain user-directed; artifact metadata can identify private
repositories and should be protected. Existing same-user/administrator trust
assumptions and abrupt-exit orphan cleanup limits remain.

### I. Operational observability

Use existing complete/incomplete collection, fixed warning/failure codes and
per-request timing/status. Markers explain privacy decisions without emitting
the hidden value. No new high-cardinality telemetry or operational service.
No new service-level latency/availability objective is claimed.

### J. Dependencies

No new packages or services. Reuse standard URL parsing, current validators,
Requests transport observation, the report store and existing pytest fixtures.

### K. Deployment and buildout

Ship through existing package/test/release automation after authorization.
No regional buildout, configuration backfill, credential migration or manual
production configuration. Runtime and related diagnostics must use one policy
in the same delivered version; documentation is required before bug close-out.

### L. Multi-tenancy

Not a multi-tenant service. Preserve invocation-local contexts and existing
spool budgets; never allow a parallel/reentrant call to borrow another asset's
path-disclosure context.

### M. Regression

Per-component coverage is in PM-7. Preserve ordinary/legacy/pooled/ranged
request behavior, upload replay, auth attribution, no-probe behavior, body
ownership, unique endpoint counts and partial-collection handling.
The CLI must not reinterpret safe library strings. Mixed installed package
versions can show different display policies and report schema versions;
version-gated consumers must support the matching schema. No synchronized
cross-process rollout is needed for ephemeral stores, but caller compatibility
must be checked before upgrading or rolling back an installation.

### N. Rollback

Rollback means a **reviewed security-preserving build**, not installation of
an unchanged older release. Revert the useful-URL/unsafe-mode additions as
needed, but retain D5's header/body/error hardening. If a rollback cannot retain
an affected diagnostic emitter safely, disable that emitter and use fixed safe
failure output with the original nonzero exit semantics. Never restore raw
debug URLs, Location headers, session-bearing errors or server-prose echoes.
An unchanged older release has those known bypasses and is **not safe-only**,
even after removing the new options or turning off debug output.

The reviewed rollback returns conservative report redaction; if it restores
the old writer, new exports use version 1 again. Existing version 2 exports
remain version 2 and potentially unsafe. No private-spool migration or
retroactive sanitization is offered. Validate the rollback build with the same
default-mode URL/header/body/session/error canaries before release.

Caller recovery is explicit rather than a silent compatibility shim:

- A rollback CLI without the flag rejects scripts passing `--unsafe-urls` with Click's
  `No such option: --unsafe-urls` usage error (exit 2) before the operation.
  Remove the flag to accept the **reviewed rollback's** conservative diagnostics,
  or pin/reinstall a reviewed version supporting it. Do not retry a successful
  transfer just for visibility.
- Rollback Python constructors without the setting reject `url_redaction="unsafe"` (or `"safe"`) with
  `TypeError` for an unexpected keyword argument. Remove the keyword from both
  collector and configuration when accepting the reviewed rollback behavior,
  or pin a compatible reviewed version. Also remove reads of new provenance/path accessors.
  Do not catch TypeError and automatically resend an operation in another mode.
- Readers must keep support for already exported version 2 and its required
  mode, or fail explicitly on it. Do not rewrite `schema_version` to 1 or
  delete `url_redaction` to force old tooling to ingest credential-bearing data.

Already exported metadata cannot
be recalled or re-redacted remotely: users control deletion/retention. A
suspected credential exposure requires credential revocation separately,
not just a software rollback. Do not restore an unsafe debug bypass as an
emergency visibility workaround.

### PM-6. Proposed implementation breakdown

These are proposed child items, **not filed issues or authorized work**.
One reviewed pull request per item after the implementation gate.

| Order | Work item | Dependencies | Acceptance criteria |
| --- | --- | --- | --- |
| 1 | Library URL policy and contextual collection | Approved design | Implement D1-D4/D6 with exact examples, proven public cursors, safe markers, idempotency, finite Link attributes, unknown-field fallback and no raw secret in default-mode stored/exported records; introduce safe-mode schema 2 provenance. |
| 2 | Physical/semantic operation and redirect integration | 1 | Built-in registry/auth/worker paths provide provenance, including Link-followed pagination without trusting tag-shaped secrets; preserve ordinary resources, two different same-host storage hops and relative Locations; match the independent dispatch ledger and unchanged counts/timing/identity; rejected targets never become dispatched rows. |
| 3 | Related debug/log and operation-error safety | 1, 2 | Apply D5 at shared formatting/logging boundaries, including direct calls, structured header attributes/media parameters, body-preview suppression and fixed safe auth/upload/registry messages/causes; preserve error classes/status/codes while preventing session/server-prose echoes at actual console/JSON/log sinks. No dependency on unsafe mode. |
| 4 | Explicit unsafe URL mode and CLI parameter | 1, 2, 3 | Implement 7B/D7 in library and shared leaf options; preserve every URL component across capture/text/JSON/export/logs; persist/export the mode; exact mismatch error/example, warnings, owned-spool discovery/marker/cleanup, no implicit enablement and safe isolation; retain header/body/error protections. Pass section 10's safe and unsafe performance gates. File R8 as this linked immutable obligation before implementation. |
| 5 | Final user and library documentation | 1, 2, 3, 4 | Update guide, command reference, library/schema/privacy guidance, original policy reconciliation and exact examples; document schema 2 migration, private unsafe rerun, synthetic issue reporting, orphan discovery/cleanup, security-preserving rollback/caller recovery and reduced raw debug/error detail. |

Provisional engineering estimates, not dates or delivery commitments:
policy/collector 1-2 days implementation + 1 day tests;
operation/observer integration 1-2 days + 1 day tests;
unsafe capture/CLI selection 0.5-1 day + 0.5-1 day tests;
debug/log/error handling 1-2 days + 1 day tests;
documentation 0.5 day + 0.5 day example/link review;
combined release/rollback preparation 0.5 day. Storage/provider coverage and
debug-header classification are the principal uncertainty. No new team
dependency is assumed. Inventory close-out remains a separate reviewed step
after all required children and documentation are delivered.

### PM-7. Test plan and continuous integration

Add focused cases in existing tests, not a new test framework:

- [Sanitization](../src/regshape/tests/test_sanitization.py) and
  [collector tests](../src/regshape/tests/test_request_report.py):
  auth/manifest/tag/digest/layer examples, mount/commit/referrers, all marker
  categories, mixed-case/percent-encoded names, unknown names, duplicate/empty
  query pairs, fragments, controls, encoded separators, malformed authority,
  huge discarded secrets, missing/mismatched context and idempotent output.
  Include a secret cursor that satisfies tag grammar: disclose only with
  operation-owned public-item evidence; a Link alone must not supply that proof.
- [Physical observations](../src/regshape/tests/test_request_observation.py):
  same-origin and cross-origin/relative redirects, two paths on one storage
  host, blocked/malformed targets, auth retries, worker and reentrant isolation,
  absent optional asset bindings and unchanged endpoint equality/accounting.
- [Integrated reports](../src/regshape/tests/test_request_report_integration.py),
  [pull](../src/regshape/tests/test_pull_request_report.py),
  [push](../src/regshape/tests/test_push_request_report.py) and
  [CLI rendering](../src/regshape/tests/test_request_report_cli.py):
  text/JSON/export parity; raw, percent-encoded and encoded-query secret canaries
  absent from live spool files and exported report bytes.
- Unsafe mode in the same report/CLI test files: every synthetic URL component
  survives capture, text, JSON, direct export and log output; default secret
  scans still pass; warnings are non-secret and precede capture/output;
  mode mismatch fails explicitly; unsafe mode does not leak through reused
  workers/contexts, turn on new diagnostic surfaces or override verbosity zero.
  Assert schema 2 and required mode in both exports and stored metadata,
  later export after telemetry context changes, visible text provenance,
  exact mismatch text and corrected matching Python setup. Exercise normal
  cleanup of marker/database, allocation failure before raw capture, crash
  orphan discoverability and refusal to delete active/ambiguous/foreign paths.
- [Log output](../src/regshape/tests/test_telemetry_log_file.py) and related
  existing debug/JSON tests: direct formatter calls, Location/Link/auth realm
  values, signed upload/storage URLs, header values and suppressed body previews.
  Include valid Link extensions and valid Content-Type/Accept parameter
  canaries, including secret parameter names. Test connection/timeout/request
  failures with a secret-bearing auth realm and raw exception text; scan actual
  auth-login stderr, both log formats and exposed error fields/cause/context.
  Add upload-404 session and blob/manifest/tag/catalog/referrer error-body
  signed-URL canaries at the corresponding CLI/JSON/log sinks, with direct
  library exception-class/status assertions. Include the same default-mode
  canaries in the reviewed rollback validation; an unchanged older release
  must not be advertised as safe.
  Scan actual output sinks, not merely an already sanitized in-memory object.
- Apply section 10's fixed synthetic performance comparisons before accepting
  item 4. Record all reference/candidate measurements and threshold decisions;
  do not turn an incomplete or over-budget collection into a passing sample.

Use the existing [.github test workflow](../.github/workflows/tests.yml):
Python 3.10-3.12 regression jobs and minimum Requests/urllib3 compatibility
already run these report paths. Add any newly affected test selector to the
legacy job only if needed. No new workflow or hosted macOS job.
Perform native macOS checks locally; hosted use/testing mode needs separate
authorization. Existing required checks/reviews remain binding.
Tests must prove zero extra requests with the independent physical ledger.
No live credential, account, signed URL or production download is needed.

### O. Next actions and approval gate

Owner review should explicitly accept:

1. Keep repository/tag/digest and the approved safe query values visible.
2. Keep unknown custom path segments/query fields hidden with a reason by default.
3. Use the same policy for related debug/log metadata, including D5's
   intentional suppression of unsafe raw previews/header values.
4. Approve `--unsafe-urls` syntax and semantics from 7B/D7, including intentional
   raw credentials in private report storage, exports and enabled logs.
5. Approve the five-item dependency-ordered breakdown.

The current change publishes only this document and its Planned inventory
row in one ready-for-review pull request related to #290. The bug remains open;
no original issue obligation is checked off. Proposed implementation children
are not filed by this document-publication change. Establish their immutable
scope and dependencies before any separately authorized build, including the
new unsafe-mode obligation.

The owner has subsequently authorized resolving review and merging the design
once all continuous integration (CI) checks are green, then filing the children.
That authorization does not start implementation or authorize closing #290.

### P. References and design validation

- [Bug and original acceptance criteria:
  #290](https://github.com/toddysm/regshape/issues/290).
- [Delivered request-report design](request-reporting.md).
- [Current library/schema reference](../docs/library/request-reports.md).
- [Current command reference](../docs/cli/request-reports.md).
- [Current workflow and troubleshooting guide](../docs/guides/request-reports.md).

Design validation uses a network-free reproduction of the existing five URL
families, local-link/whitespace checks, full digest-length checks and
byte-for-byte comparison of the proposed success/blocked report excerpts with
the current renderer using synthetic records. CLI examples are parsed against
existing commands after removing only the proposed `--unsafe-urls` flag;
command callbacks are not executed. These checks verify the proposal and
current baseline, not an implemented sanitizer or unsafe mode.
