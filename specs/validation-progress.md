# Validation progress - locked experience and proposed implementation

<!-- doc-type: reference -->

- Tracking: [#289](https://github.com/toddysm/regshape/issues/289).
- Planning format: combined product requirements and engineering design.
- Date: 2026-12-08.
- Author: Copilot, at Toddy Mladenov's request.
- Inspected baseline: `d490dc04e57bd683962860dfb4fd0354ebf4a2dc` on main.
- Status: **User experience locked; engineering design and breakdown proposed.**
- Approval evidence: in the design conversation on 2026-12-08, the owner said
  "OK, lock on this design with the colors and the behavior" and requested
  documentation of implementation and the module/file split.
- Presentation refinement: later on 2026-12-08, the owner required preserving
  the existing aligned object/digest/bar/bytes/status columns and square bar,
  replacing the single trailing status in sequence:
  `Downloading` -> `Downloaded` -> `Validating` -> `Completed`.
  This supersedes persistent combined receipt/validation labels, phase-specific
  fill characters and `Verified` as the final row status. Phase colors remain.
- Usability correction: on 2026-12-10, the owner approved
  [#323](https://github.com/toddysm/regshape/issues/323): remove the persistent
  receipt summary/footer and put local aggregate context above active rows.
  Follow-up hands-on feedback, recorded in
  [#325](https://github.com/toddysm/regshape/issues/325), requires finished receipts to scroll into history
  and removes the repeated aggregate line during per-object validation entirely;
  summary-only preparation/packing retains its changing activity line.
  This changes presentation only; performance/usability acceptance remains pending.
- Ordering correction: the owner approved
  [#327](https://github.com/toddysm/regshape/issues/327) after observing
  completion-order jumps in a large parallel pull. Selected rows retain numeric
  order within each kind. Finished receipts enter history only after earlier
  observed receipts of that kind finish; held completions remain truthful and
  fill spare viewport space. This may delay scrolling, never network work.
  Already committed history is not replayed or edited; local acceptance remains
  a separate SDK-driven lifecycle.
- Incremental single-row amendment: on 2026-12-10, the owner approved
  [#328](https://github.com/toddysm/regshape/issues/328) and its
  [recorded behavior](https://github.com/toddysm/regshape/issues/328#issuecomment-7603335128).
  Parallel pulls validate ready stored objects while other receives continue.
  One row traverses `Downloading` -> `Downloaded` -> `Validating` -> `Completed`;
  only final outcomes enter numeric-order history once. A slow earlier object
  delays only this display frontier, not remaining downloads/validations.
  This supersedes separate receipt/acceptance history for `artifact pull`;
  default renderer and recursive-layout policies are unchanged.
- Publication scope: the owner requested a ready-for-review design pull
  request on 2026-12-08. Publish this document, navigation and the Planned
  inventory row using normal hosted checks. Experience approval and design
  publication do not authorize implementation, merge, benchmarks or release.
- Review follow-up: on 2026-12-08 the owner authorized addressing all review
  comments, per-thread fix replies/resolution, merge once checks are green,
  and then filing/linking the implementation breakdown under #289. This does
  not authorize runtime implementation, benchmarks or release.

The locked experience is normative. The engineering proposal below explains how
to implement it without moving verification into the terminal renderer. It
requires review before build. Numbers in terminal examples are synthetic;
profiling results are not yet available.

Software development kit (SDK), command-line interface (CLI), Open Container
Initiative (OCI), application programming interface (API), JavaScript Object
Notation (JSON), and continuous integration (CI) are abbreviated below.
Binary units are kibibytes (KiB), mebibytes (MiB) and gibibytes (GiB).

## Part I - Product requirements

### 1. Executive overview

Show actual local verification progress during complete-artifact pulls and
standalone recursive layout validation. Reuse each object's logical download
row, visibly switch its bar from downloading to validating, retain the
existing format and alignment with one replacing trailing status, and expose
an additional whole-validation summary.
Registry operators can distinguish network transfer, local preparation,
verification and publication without mistaking a full download bar for success.
Python integrators receive the same facts through optional typed observations;
the CLI only chooses how to present them.

**Why now:** complete-artifact and parallel-download support are already
available, and #289 demonstrates that a real all-platform pull can outgrow
the current viewport before entering an unobserved local verification pass.
Fix that concrete usability gap before expanding the progress presentation
further; this is an operational-readiness driver, not evidence of widespread
demand, a release deadline or a claim that validation is the main cost.

### 2. Problem and evidence

The owner reported a pull of `docker.io/library/python:3.14` that appeared stuck
on Blob 48. The capture in #289 identified 106 unique config/layer blobs totaling
8,274,128,627 bytes, with active downloads hidden below earlier waiting rows.
Those are blob counts, not counts of every index/manifest/config/layer object.
No isolated verification timing was captured; the incident does not establish
that hashing accounted for all elapsed time.

Current source confirms two separate visibility gaps:

- The [renderer](../src/regshape/cli/progress.py) slices active rows in insertion
  order; earlier nonterminal rows can hide later work.
- [Stored-content verification](../src/regshape/libs/artifacts/storage.py)
  streams and hashes local files, but exposes no partial-file byte observations.
  The [artifact orchestrator](../src/regshape/libs/artifacts/operations.py)
  has packaging/publication announcements but no aggregate validation channel.

> NOTE: Evidence is one named requesting operator, Todd, the captured issue and
> inspected source. Independent customer organizations, demand frequency and
> measured time savings have not been established.

Related issue evidence is narrower than a second validation incident:
[#141](https://github.com/toddysm/regshape/issues/141) requested readable,
aligned download rows, [#145](https://github.com/toddysm/regshape/issues/145)
required truthful interleaved rows, and
[#161](https://github.com/toddysm/regshape/issues/161) recorded operator
confusion about local finalization wording after a Python-image pull. They
support clear activity/completion semantics, but do not establish how often
large pulls stall or independently report recursive-validation demand.
A scoped issue search on 2026-12-08 found no additional stuck-validation
incident beyond #289; it is not a user survey or a complete support dataset.

### 3. Customer scenarios

**S1 - Explain a large pull.** Todd, a registry operator preparing an offline
copy, starts an all-platform pull to a new destination. Today Blob 48 can remain
visible while later downloads run offscreen; after transfer, hashing can also
look inactive. With this design, active downloads remain visible, then the same
object identities show a trailing `Validating` status with an advancing local
validation bar. He waits for graph validation and publication, not just receipt,
before using the existing completed-artifact result.

**S2 - Verify an existing directory or archive.** Before reusing a saved copy,
Todd runs recursive layout validation. Today private copying, decompression and
hashing can all happen without useful progress. The new display identifies the
actual preparation activity, then the object being checked. If traversal has
not established the total, he sees actual counts and `total unknown`, not a
misleading percentage. The source remains unchanged; only the existing
`Layout at <path> is valid.` result establishes command success.

**S3 - Reject corruption or stop safely.** Todd encounters a corrupt large
layer or interrupts verification. A partly filled local bar becomes `Failed`
or `Cancelled`; a full read count does not become `Completed` if final checks
fail. A failing pull does not publish an incomplete artifact. He diagnoses the
named object, fixes the cause and retries explicitly; no resume is implied.

**S4 - Integrate without a terminal (architecture-derived).** A Python integrator needs local progress
in a notebook, service or custom interface. The integrator subscribes to
library observations without importing Click or CLI modules. Script users keep
existing stdout/results, and suppressed or noninteractive CLI runs acquire no
animation. A callback error remains an explicit failure, not a successful result.
This is a required consequence of the library-first SDK/CLI boundary in
section 1, not a separately reported integrator request or demand signal.

### 4. Outcomes, priorities and scope

| ID | Priority | Required outcome |
| --- | --- | --- |
| R1 | Must | Preserve one logical row identity/ordinal per unique object while switching its bar from receipt to local validation. |
| R2 | Must | Preserve existing aligned object/digest/20-cell-bar/byte/status columns and encoding-aware fill fallback; intentionally use `-` empty cells in the scoped mode and omit its rate/estimate suffixes. Replace the single trailing status through `Downloading`, `Downloaded`, `Validating`, `Completed`. Add cyan download, yellow validation, green completion and explicit failure/cancellation colors to currently neutral bars/statuses. |
| R3 | Must | Show an additional aggregate validation summary and partial-file byte observations; use known totals only and distinguish bytes processed from checks passed. |
| R4 | Must | Keep ongoing transfer/validation visible beyond terminal height and across resizing, without scrolling through every waiting object. |
| R5 | Must | Cover complete-artifact pulls, recursive directory/archive validation and materially expensive local preparation through shared typed SDK observations. |
| R6 | Must | Preserve graph/descriptor/digest/size, filesystem, publication, exception, callback-error and cancellation contracts; no early success. |
| R7 | Must | Preserve result schemas/stdout, noninteractive output and telemetry controls; honor progress suppression and add it to standalone recursive validation. |
| R8 | Must | Profile real passes and overhead, stream bounded data, avoid progress-only scans, and test the measurable behavior and edge cases. |
| R9 | Must | Deliver design, SDK reference, CLI reference and worked user guidance, including validation cost and failure recovery. |

All R1-R9 are required for the first complete delivery: they implement the
original #289 obligations or preserve safety/compatibility. There is no
optional requirement hidden behind a Must. W2-W5 can merge incrementally with
CLI mode disabled, but do not launch a partial command surface or close #289
without W1-W8, the operator acceptance exercise and the performance gate.
If profiling or viewport work overruns, revise the schedule, not the integrity,
coverage or documentation scope. A narrower delivery needs explicit owner
approval and separately tracked remaining obligations, not a silent deferral.

Scope is the local validation performed by `artifact pull` and
`layout validate --recursive`. Indexes and non-image content are included.
Sequential/legacy artifact paths are included but keep their actual
interleaved acquisition/verification behavior.

Non-goals: changing integrity algorithms, reducing/removing checks, a faster
download scheduler, persistent resume, an overall command completion estimate,
new request-report schemas, a cloud telemetry service, or new local validation
passes for standalone `manifest get`, `config get`, `layer get` or `blob get`.
Shallow `layout validate` keeps its existing validation behavior.
Other snapshot consumers keep their existing presentation unless explicitly
covered by a later approved item; the shared SDK observation plumbing is reusable.
These are scope boundaries, not removed obligations from #289.

### 5. Existing solution and reuse

Reuse [transfer observations](../src/regshape/libs/progress.py),
[artifact observations](../src/regshape/libs/artifacts/models.py), the existing
graph/snapshot/storage engines, and the single
[progress renderer](../src/regshape/cli/progress.py).
Do not create a second renderer, hash objects in the CLI, or reinterpret
existing `ArtifactProgress` states for SDK subscribers.

### 6. Alternatives

A permanently full download bar next to a separate object-validation row was
not selected: it duplicates identities and consumes scarce viewport space.
The owner's presentation refinement selects the existing aligned row with one
replacing trailing status and phase colors. Combined receipt/validation text
and different fill characters per phase are no longer selected. The explicit
status distinguishes validation even without color. The additional aggregate
row does not replace object-level feedback.

### 7. Desired customer experience

#### Locked object-row behavior

These are successive renderings of the **same logical object row**:

1. `Downloading`: cyan bar/status; bar fill describes receipt progress.
2. `Downloaded`: full cyan bar while awaiting local validation. Do not append
   `Validation pending` to the row; waiting counts belong in the summary.
3. `Validating`: replace `Downloaded`, reset the same bar to zero and fill it
   in yellow from this pass's actual local bytes. Do not add a second label.
4. `Completed`: replace `Validating`; full green bar only after required
   object checks pass in the command's designated object-acceptance pass.
5. On error/interruption, replace the same trailing status with `Failed` in
   red or `Cancelled` in yellow; preserve the actual bar position.

This applies to each index, manifest, config and layer/content row in an
artifact pull. Keep existing labels such as `Index 1`, `Manifest 1`,
`Blob 48 (layer)` and `Blob 49 (config)`, their digest shortening, and ordinals.
Do not rename a row to `Layer` or `Config` when validation begins.
Unclassified content remains `Blob`; unresolved root identity remains stable.

The four words describe the normal receipt-to-final-acceptance path, not every
receive substate. Existing receive-time statuses remain in the same trailing
column until the designated local pass starts:

| Receive status | Meaning and transition |
| --- | --- |
| `Preparing` | Receipt setup; may become `Downloading` or a non-network storing status. |
| `Retrying (...)` | Existing attempt/source details on wide rows; a retry resets receipt work, not local validation. |
| `Verifying` | Receive-time checks only; summary names receipt activity. It is not the new local `Validating` pass and does not reset a local bar. |
| `Skipped` | Existing acquisition skip; does not exempt reachable content from required local checks. |
| `Storing (...)` / `Stored (...)` | Existing non-network receipt/source labels, not a fictitious download. |
| `Downloaded` | Network receipt/storage is complete; waiting for designated object acceptance, not whole-command success. |

Use the established receipt event facts, not a full byte counter, to enter
`Downloaded`/`Stored (...)`. Legacy deferred `verifying` observations that
merely await graph checks must not suggest an active receive check once
receipt/storage completion is established. Start `Validating` only on a typed
event for the designated object-acceptance pass. Tiny operations need not
display every intermediate state or delay to make it visible. Receipt retries
may revisit receipt states; **`Completed` never returns to `Validating`**.
Discovery-only checks and subsequent archive packing use the summary, as D3
specifies, rather than replaying a completed row's lifecycle.

The wide row retains this exact column order and existing invocation-wide
padding/right-alignment:

```text
Object/ordinal      Digest                [20-cell bar]       Received / Total  Status
```

The status is the last field: no second status, added percentage, `checked`
suffix or trailing rate/estimate. Keep optional aggregate validation counters
outside the object row. Reuse existing width calculations and column positions;
reserve enough trailing status width for all four words so a transition does
not move the digest, bar or byte column.

Colors are **new** on the activity/status and bar; these are neutral today.
Existing kind/digest colors remain: index bright magenta, manifest bright cyan,
config bright yellow and layer/content bright blue. Phase colors use bright
cyan, bright yellow, bright green and bright red respectively. Manifest labels
therefore share download cyan, and config labels share validation yellow;
position and the explicit trailing word, not color alone, distinguish them.
A green bar is an integrity result, not a signature/trust
endorsement. Nonempty `NO_COLOR` removes styling, not status text. Use the same
square fill `■` throughout all phases with `-` for unfilled cells as in the
approved examples. This intentionally changes Unicode empty cells from the
current `□` to `-` only in this opted-in mode. Retain existing encoding/ambiguous-width-aware ASCII
fallback (`=` fill and `-` empty); do not change fill characters by phase.
Unicode squares in this document deliberately reproduce the owner's examples.
Other commands keep their existing glyph selection.

The normal bar has the existing 20-cell width. For artifact pulls, the byte
column remains the actual received/total count, including after receipt is
complete, as in the approved samples. Only the bar's work counter switches
from receipt to local validation; its fill during validation must not be
calculated from the retained full receipt count. Typed validation observations
retain the separate local bytes checked. Thus a partial validation
bar alongside full receipt bytes is intentional, not restarted downloading.
Receipt data stays in internal state (and receipt history outside the single-row pull mode), not a
combined `Downloaded` label on the current validation row.
This design adds no validation rate or estimated time remaining, and no
overall download-plus-validation percentage. Existing `_with_rate` download
rate/estimate suffixes are intentionally omitted for scoped artifact-pull
object rows, not moved elsewhere. They must not be appended after the final
status or displace the preserved columns. Other renderer modes keep them.

`Completed` means this object's own bytes and applicable document checks passed
in its designated acceptance pass, not merely discovery or receipt. Later edge/graph, archive membership, packing, publication,
cleanup or diagnostics can still fail the command. Do not equate every object
having a green bar with command success.

#### Viewport, completion and accessibility

Receipt frames reserve no aggregate/activity line: object rows use the full
viewport without a persistent footer. Per-object local work likewise has no
aggregate header/footer, including after each accepted object. Concurrent local
object work retains its own row. Summary-only preparation, discovery
and packing remain visible without active object work.
For artifact pulls, receipts remain live/held until object acceptance; they do
not enter history at `Downloaded`. A later accepted row waits for earlier rows
of its kind and fills spare live slots with `Completed`. When the earlier row
finishes, the contiguous final prefix scrolls once. Downloads and validations
continue independently of this display frontier. Selected frames are ordered
numerically within each kind; no second validation listing is printed.
Default validation-renderer callers may still retire receipts separately and
reactivate their identities for acceptance. No mode edits committed history.
If more working rows exist than fit, bounded rotation prevents starvation.

Resizing reflows the current block using existing compact column layouts.
Drop optional digest detail, then the bar/total/object detail as existing width
rules require, while retaining a single trailing status. Do not introduce
combined receipt/validation labels in compact mode either. At a one-line height
show one object or summary-only activity; no format can promise multiple
visible rows then. Resizing reflows only the live block, not finished history.
For the existing `width < 23` seven-character status field, use `Validate`
for `Validating`, `Done` for `Completed`, and `Copying` unchanged. Preserve
existing `Pulling`, `Stored`, `Prepare`, `Verify`, `Retry` and `Cancel` receipt/
error abbreviations; `Verify` remains receipt-time, `Validate` local acceptance.
Reserve the field width before clipping other detail. At widths that cannot
fit even ordinal plus status, existing explicit elision still applies.
An exceptionally narrow terminal may elide text, but must never wrap or claim
that a hidden activity has completed. No color-only meaning is allowed.

Standalone validation has no network receipt to label `Downloaded`. Its object
row retains the same column order with the current local activity's byte
counts, trailing `Copying` or `Validating`, then `Completed` after its own
checks. The summary identifies the local snapshot activity, not an added
`Local` status prefix. Directory snapshot copying and hashing may alternate
per object. Archives expose decompression,
structure checks, snapshot copying, hashing and cleanup as they actually occur.
No artificial global phase separation or delay is introduced.

The aggregate bar describes **one labeled pass/unit**, usually unique stored
bytes read for hashing. Copy bytes, compressed input bytes and hash bytes are
never added into one fictitious percentage. A complete graph plan can supply
known hash/object totals for parallel pulls. Local traversal may keep the
aggregate total unknown until traversal finishes; individual descriptor-known
object bars can still be determinate. A valid empty layout reports zero objects,
performs its metadata checks and completes without a `0/0` percentage.

#### Surface and output policy

| Surface/control | Contract |
| --- | --- |
| Interactive CLI stderr | Live object rows plus aggregate/current-activity summary; state transitions draw immediately. |
| `artifact pull --no-progress` | Suppress all progress, including local phases; preserve errors, warnings, results and requested telemetry. |
| `layout validate --recursive --no-progress` | New suppression option; same validation/result. Accept it as a harmless display flag in shallow mode too. |
| `artifact pull --json` | Existing result JSON remains unchanged; suppress all live progress. |
| `layout validate` JSON | No new result JSON flag/schema; this command currently has no `--json`. |
| `--telemetry-format json` | Suppress live progress under the existing structured-telemetry rule; retain selected telemetry. |
| Nonterminal stderr | No animation, cursor controls or extra progress transcript, even if stdout is a terminal. |
| Redirected stdout only | Does not itself suppress interactive stderr progress. |
| Request reports/log files | Existing policy/order preserved; progress frames are not appended to diagnostic logs or remote-request accounting. |
| SDK | Optional typed callbacks expose the same counts, identity, phase and outcome without terminal dependencies. |
| Graphical UI, agent-specific protocol | No new surface; consumers can render the SDK observations themselves. |
| Infrastructure as code: Bicep, Terraform, Helm | Not applicable: this is an in-process Python/CLI feature, not provisioned infrastructure. Existing packaging is unchanged. |

### 7A. Sample output

Examples show visible text without embedded terminal control codes; the color
table above is normative. They are illustrative, not captured runtime evidence.
Production rows use 20 cells and adapt to the available width.

#### One index: receipt, waiting, reset, acceptance

These reproduce the owner's requested column layout and single-status
sequence. Each block replaces the same row; partial validation fill is
independent of the completed receipt byte column:

```text
Index 1             sha256:91fb53497fc7...  [■■■■■■■■■■■■■■■-----]      10.7 KiB / 10.7 KiB  Downloading
```

```text
Index 1             sha256:91fb53497fc7...  [■■■■■■■■■■■■■■■■■■■■]      10.7 KiB / 10.7 KiB  Downloaded
```

```text
Index 1             sha256:91fb53497fc7...  [■■■■■■■■■■■■■■■■■---]      10.7 KiB / 10.7 KiB  Validating
```

```text
Index 1             sha256:91fb53497fc7...  [■■■■■■■■■■■■■■■■■■■■]      10.7 KiB / 10.7 KiB  Completed
```

The owner's samples fix the presentation and status sequence, not a measured
fill-to-byte ratio. In particular, the first partial download bar paired with
equal byte values is illustrative: a real 15/20-cell receipt bar requires about
75% of the exact bytes received. Do not reproduce an inconsistent fill ratio
in runtime code. Real bars use exact observed phase bytes, not rounded byte
strings or a timed animation. The validation bar resets on entry and advances
from actual hash bytes, independently of the retained receipt byte column.
Downloading/Downloaded status and bar are cyan, Validating yellow and
Completed green. A full validation bar can retain `Validating` while final
checks run; it does not turn green merely because the counter reached the total.

#### Multi-object progress and successful directory publication

An intermediate frame, with independent byte/object completion measures:

```text
Validating local artifact - reading and hashing stored content
Validation [■■■■■■■■■■----------] 50%  4.0/8.0 GiB read | 52/120 objects verified
Blob 48 (layer)     sha256:7f2c0000a91e...  [■■■■■---------------]        2.0 GiB / 2.0 GiB  Validating
Waiting for validation: 67 objects
```

After graph checks, a separate local phase:

```text
Validation passed | 120/120 objects | 8.0 GiB checked
Finalizing local artifact ...
```

Only after publication and existing required diagnostics succeed does the
unchanged result begin with `Downloaded complete artifact.` and its existing
Source/Resolved/Output/Format/Objects/Shared-references fields. Archive output
also shows `Packaging OCI archive ...`; its additional packing integrity pass
is identified separately, not charged to the completed graph-validation bar.

#### Local preparation and unknown aggregate total

```text
regshape layout validate --path ./python-layout --recursive
```

```text
Validation - preparing private snapshot
Blob 8 (layer)      sha256:7f2c0000a91e...  [■■■■■---------------]      512.0 MiB / 2.0 GiB  Copying
Objects: 7 verified | total unknown
```

The same local object later becomes:

```text
Validation - reading and hashing private snapshot
Blob 8 (layer)      sha256:7f2c0000a91e...  [■■■■■---------------]      512.0 MiB / 2.0 GiB  Validating
Objects: 7 verified | total unknown
```

On successful verification and cleanup, preserve:

```text
Layout at ./python-layout is valid.
```

For archive preparation:

```text
Validation - decompressing archive | 96 MiB compressed input read
Expanded tar bytes written: 384 MiB | expanded total unknown
```

Expanded size is not inferred from compressed file size or the gzip trailer's
modulo-sized field. Archive structure checking can show only its phase when no
comparable work denominator exists.

#### Corruption, cancellation and empty content

For a pull failing before publication; `<full-digest>` is an explicit example
placeholder for the complete actual digest in the diagnostic:

```text
Blob 48 (layer)     sha256:7f2c0000a91e...  [■■■■■■■■■■■■■■■■■■■■]        2.0 GiB / 2.0 GiB  Failed
Validation FAILED | 91/120 objects verified
Error: Stored object digest or size mismatch (sha256:<full-digest>)
Artifact was not published.
```

```text
Blob 48 (layer)     sha256:7f2c0000a91e...  [■■■■■---------------]        2.0 GiB / 2.0 GiB  Cancelled
Validation cancelled.
Aborted!
```

For a structurally valid layout with an empty root list:

```text
Validation passed | 0 content objects | 0 B content checked
Layout at ./empty-layout is valid.
```

The failure suffix about publication is permitted only when publication is
known not to have happened. A later packaging, publication, cleanup or
diagnostic failure retains the actual ownership/publication contract instead
of claiming rollback. Standalone validation never prints a publication claim.

### 8. Goals and measurable acceptance

| Outcome | Baseline | Acceptance gate and measurement |
| --- | --- | --- |
| Recognizable phase/receipt (R1-R3) | Download rows lack partial local hashing observations. | Before renderer delivery, deterministic frames preserve aligned columns and the scoped glyph policy through the four single trailing statuses, with the same identity/ordinal, all kinds and both color modes. |
| Visible ongoing work (R4) | First-in viewport can hide later transfers. | Before integration acceptance, a height-limited fixture with 120 objects keeps the current hash/download visible; oversubscribed working rows rotate without starvation. |
| Truthful integrity/output (R5-R7) | Existing safety and result tests. | Every existing relevant contract stays green; injected failures at full byte count never produce `Completed`, operation success or an early public artifact. |
| Bounded observation cost (R8) | No paired validation-progress measurement exists. | Zero content reads/scans purely for progress and at most 5% median no-op callback wall-time overhead under section 10's paired protocol; W1/W7 retain raw samples, CPU/I/O/memory and rendered-cost evidence. Over-budget or inconclusive evidence blocks acceptance. |
| Usable SDK and guidance (R5/R9) | No shared local-validation callback. | Fresh-process import isolation, direct Python examples and final documented CLI samples pass before close-out. |
| Operator understands ongoing work (S1) | Todd reported the Blob 48 display as apparently stuck; no prior usability score. | W7 runs the short-terminal 120-object exercise below with Todd before close-out; all three recognition tasks must pass without coaching, and feedback/evidence is recorded. |

The operator exercise presents a bounded, reproducible artifact with active
work beyond the viewport and a deliberately long runnable hash, first in color
and then with `NO_COLOR`. Without internal logs or coaching, Todd must identify
(1) whether the current work is network receipt or local hashing, (2) which
visible object is advancing despite earlier waiting rows, and (3) why a full
download bar is not permission to use an unpublished artifact. Pass requires
all three answers in both modes and no false report of a completed command
during active hashing. Record fixture, candidate revision, transcript/capture,
answers and any remaining confusion. Failed tasks require a fix and repeat;
if owner participation is unavailable, the gate remains pending, not passed
by renderer tests. This is single-operator validation, not population adoption
or time-savings evidence; post-release feedback can corroborate it.

### 9. Pricing

No new pricing, billing meter or hosted service. Local CPU, storage I/O and
temporary-space costs remain visible user responsibilities.

### 10. Performance and scale

Keep the existing policy envelope, including 100,000 unique objects, 500,000
descriptor edges, depth 64 and 1 TiB unique content by default. Existing archive,
metadata and independent input limits remain unchanged and fail explicitly.
The 106-blob incident is a design motivator, not a certified maximum.

Content reads remain chunked at the existing 64 KiB storage chunk size. Retain
bounded per-object identity/counter state, not content buffers or event history.
Avoid a per-frame scan/sort of every waiting object: maintain working/waiting
groups as events arrive and draw only the visible subset.

The design's required implementation acceptance threshold is **at most 5%
median validation wall-time overhead for a no-op callback**, not a claim that
it has been achieved. On each agreed bounded fixture/path, collect at least
seven paired no-callback/no-op samples with alternating order and controlled,
recorded filesystem/cache conditions. Compute
`100 * (median(no_op_seconds) / median(no_callback_seconds) - 1)`.
Retain raw distributions, timer resolution and run conditions; if samples are
too short/noisy to support a decision, increase bounded repetitions within
approved resource limits or report inconclusive. Do not select only fast
fixtures. Compare rendered callbacks separately and record their cost; no
rendered 5% guarantee is asserted. Both observer modes must add zero
progress-only content reads/scans and no content-sized buffering.
W1 establishes the reproducible baseline/protocol, not a new threshold; W7
must meet this gate. Exceeding it or inconclusive evidence blocks close-out
until corrected or a documented owner-approved design amendment changes the
budget. Never weaken checks or silently change the threshold.
Use existing 100 ms redraw coalescing; phase/final states bypass coalescing.
There is no background heartbeat thread or progress guarantee during a blocked
read. The stall limitation and operator action are explicit in section 11.

### 11. Observability and troubleshooting

The activity, full error digest, partial counters and existing exceptions let
the operator distinguish network delay, copying, hashing and finalization.
Corruption requires replacing the corrupt source or retrying a fresh pull;
disk-full failures require space for the existing snapshot/archive budgets.
Unsafe-filesystem errors require a compatible trusted namespace, not a fallback
that disables checks. A callback/write error requires repairing its sink or
explicitly disabling progress; it is not content corruption.

No new default diagnostic summary or remote request is introduced. Existing
scenario timings and request reports retain their semantics. In particular,
local validation byte counts must not inflate network bytes or request duration.

**Stalled counters are last-observed work, not proof of liveness.** This design
fixes hidden runnable transfers and unreported runnable hashing; it cannot
distinguish a blocked filesystem read from a deadlock using synchronous byte
observations alone. The visible phase/digest identify the last observed work
but do not diagnose the cause. No synthetic advancing bar, heartbeat or timeout
claims it is healthy. If counters stop, check destination/source storage space
and device/network-filesystem health externally; use existing explicitly
selected diagnostics on a retry for context, not as proof of liveness.
Interrupt with Ctrl-C if necessary and allow existing cleanup; a kernel-blocked
read may also delay interrupt handling. Do not consume an unpublished pull
destination or assume resume. W8 must state this limitation, and W7 must show
that a paused read leaves counters unchanged without falsely completing.

### 12. Security

No identity, permission, registry endpoint or credential-flow changes. Local
validation remains offline. Pulls use the current authenticated transport.
Do not include URLs, headers, credentials, payloads, arbitrary source paths or
raw exception strings in validation events. Validate/escape any displayed
digest/kind labels using existing terminal safety rules.

Keep digest/size checks, descriptor compatibility, cycle/depth/resource bounds,
archive restrictions, safe handle-relative reads, source mutation detection,
private snapshots and native no-replace publication. Linux/macOS storage
requirements and Windows fail-closed behavior remain unchanged.
Integrity is not signature verification. No cryptographic or compliance
certification change is claimed.

### 13. Risks and open evidence

| Risk | Impact / likelihood | Responsible role and mitigation |
| --- | --- | --- |
| Bar reset looks like a retry | High / medium | CLI implementer replaces the trailing status with `Validating`, retains receipt bytes/columns, changes phase color and tests monochrome snapshots; no combined labels or phase-specific fill. |
| Old completed-row bookkeeping discards later validation | High / high | CLI implementer retains an invocation registry and separates receipt, object-pass result and command lifetime. |
| Extra passes or double-counted reused content | High / medium | SDK implementer counts observed work per pass and reuses graph deduplication; profiler checks bytes/I/O. |
| Callback failure masks a primary error | High / medium | SDK implementer reuses primary/secondary exception handling and disables a failing observer. |
| Rendering slows large graphs or hides active work | Medium / medium | CLI implementer groups state incrementally, coalesces frames, tests bounded rotation. |
| Snapshot/archive cost wrongly called network delay | Medium / high | Profiling implementer separates actual phases; documentation never substitutes assumed timings. |

Open evidence: exact runtime/storage overhead, representative validation
timings and operator exercise results against the stated gates. The experience is locked; these
measurements gate implementation acceptance, not a redesign by inference.

### 14. Rollout and milestones

1. **Design:** this document, then owner review of engineering contracts and
   breakdown. Experience approval already exists; implementation does not.
2. **Profiling and SDK delivery:** record source-pass/I/O evidence, implement
   observations with no-callback compatibility, and verify import/safety gates.
3. **CLI and integrated validation:** deliver the locked display and both
   command paths; compare counters, results, errors and controlled overhead.
4. **Documentation and close-out:** publish required SDK/CLI/how-to references,
   then merge the inventory close-out before closing #289.

> NOTE: Release/version, dates, preview stages, announcement events and broad
> customer rollout are not assigned. This is a local library/CLI enhancement,
> not a regional cloud-service deployment. Do not manufacture a general
> availability promise from design approval.

Scheduling is deliberately deferred until engineering-design approval and W1
profiling refine the estimate. At that point the owner assigns a target version
and dates before build/release planning; the present merge does not assign one.

## Part II - Engineering design

### A. Abstract

Add a terminal-independent stream of validation observations to the existing
artifact graph, safe storage and directory/archive snapshot paths. The stream
identifies each invocation and work pass, actual partial-object/aggregate bytes,
known or unknown totals, object verification and scope completion. Existing
receipt and publication callbacks keep their contracts. The CLI subscribes to
both channels and combines them into the existing aligned logical object row:
the single trailing status changes from cyan `Downloading`/`Downloaded` to
yellow `Validating` and green `Completed`. Local validation resets the same
bar without changing its phase-to-phase glyphs or received-byte column. The
opted-in mode changes empty squares to `-`, omits download rate/estimate
suffixes and adds colors to previously neutral bars/statuses. A separate summary exposes
whole-validation work while an activity-prioritized viewport prevents waiting
rows from hiding ongoing work. Library code owns counting, deduplication,
validation results and safe completion boundaries; CLI code owns colors,
widths, labels, suppression and terminal output coordination. Instrument existing
read/copy/hash loops rather than adding a progress-only traversal or weakening
integrity checks. Profile actual acquisition, final validation, archive packing
and snapshot preparation separately, because the parallel, serial, directory
and archive paths perform different work.

### B. Prerequisites and approval boundary

#289 is the immutable delivery baseline; Part I records the approved experience.
The [artifact design](cli/artifact-pull.md),
[artifact library contract](operations/artifacts.md) and
[transfer-progress reference](../docs/library/transfer-progress.md) remain
authoritative for unchanged behavior.

This proposal must be reviewed before implementation. Design publication uses
normal hosted checks and review; implementation testing mode and build
authorization remain separate decisions. No closed historical capability is
reopened as a new dependency.

### C. Current execution paths and profiling plan

Let **U** be reachable unique stored object bytes, **D** document bytes read in
discovery, **E** additional embedded non-document bytes read during discovery,
**C** compressed archive input and **T** expanded tar bytes. These describe
source structure, not measured physical disk traffic or elapsed time.

| Path | Existing work that must remain visible and intact |
| --- | --- |
| Parallel artifact pull | Raw root/document receipt and reservation; `plan_graph` accepts documents/embedded content after own checks. Each promoted blob is hashed/accepted on the invoking thread while other receives may continue. Final `verify_graph` reparses/hashes documents and checks every edge/limit; accepted private blobs must match retained file identity/mutation metadata, without another payload read. |
| Sequential/legacy artifact pull | `verify_graph(acquire=...)` interleaves acquisition and stored-file checks per object; no new final U-byte pass is added just to imitate the parallel display. |
| Directory pull publication | Validate wrapper metadata, then native no-replace publication; this phase is not content hashing. |
| Archive pull output | After graph verification, `write_archive` reads/hashes U again while packing, validates the packed stream and publishes. Label this existing integrity work as a distinct packing pass. |
| Recursive directory validation | `DirectorySnapshot` reads wrapper metadata, copies each newly reached object into private storage, then hashes/parses that copy before following children. Roughly U source bytes copied and U private bytes hashed, excluding bounded metadata and filesystem effects. |
| Recursive archive validation | Inflate C to private T; preflight tar headers/padding/extensions with data skipped by seeks; copy allowed member bodies to the private store; verify reachable U; reject extra members; remove spools and clean snapshots. Preflight cursor movement is not payload bytes read/hashed. |

Source anchors:
[orchestration/snapshots](../src/regshape/libs/artifacts/operations.py),
[graph traversal](../src/regshape/libs/artifacts/graph.py),
[parallel receipt](../src/regshape/libs/artifacts/download.py),
[storage loops](../src/regshape/libs/artifacts/storage.py),
[archive reader/writer](../src/regshape/libs/artifacts/archive.py).
Under #328, private stored-file reads total U+D: D+E during discovery, U-D-E
for incremental network-blob acceptance and D during final document checks.
Embedded descriptor checks, receive hashing, range scratch reads/writes and
packing reads must be measured separately. No content is read purely for display.
Do not summarize this as "every pull hashes exactly twice."

The first implementation item records, per path: labeled start/end monotonic
times, wall/process CPU time, actual read/write/hash bytes, object/reference
counts, callback count, rendered frames and peak memory. Separate loopback
network/receipt time from local time; record filesystem/cache conditions.
Use deterministic bounded fixtures before any large/live artifact.
Compare byte-for-byte identical fixtures with no callback, no-op callback and
rendered callback. The proposed driver is
`src/regshape/tests/benchmark_validation_progress.py`; it is not created here.
Do not modify existing approved benchmark fixtures/thresholds or silently
inherit their resource approvals. Any larger run needs its own resource scope.

### D. Component and file design

#### D1. Runtime observation flow

This is the **proposed** change relative to the inspected baseline. Arrows name
runtime calls or observation delivery, not import dependencies. It omits network
transport internals, which remain unchanged.

```text
Python caller ---------------- calls ------------------+
                                                       v
CLI artifact/layout adapters -- calls --> SDK pull / validate / snapshot
        |                                      |
        |                                      +-- invokes --> graph/archive
        |                                                         |
        |                                                         +-- reads/copies/hashes --> storage
        |                                                                                      |
        |                           SDK validation recorder <-- accepted byte counts/checks ----+
        |                                      |
        |                          immutable typed observations
        |                                      |
        +-- supplies callback -----------------+---- delivers --> Python caller's callback
                                               |
                                               +---- delivers --> CLI ProgressDisplay
                                                                    |
                                                              renders stderr
```

There is one callback per subscription, not a mandatory fan-out service. The
diagram's two destinations illustrate independent Python and CLI invocations.
The actual source boundary already places orchestration, graph, storage and
snapshots under `libs`, and rendering under `cli`; this design extends it.
No SDK component imports `regshape.cli` or Click.

#### D2. Exact ownership and file split

Paths labeled **new** are proposed files, not existing implementations.

| Layer / file | Planned responsibility | Explicitly does not own |
| --- | --- | --- |
| SDK: **new** `src/regshape/libs/validation.py` | Frozen `ValidationProgress`, typed phase/scope/state enums, callback alias and private invocation recorder. Validate fields, maintain absolute per-pass/object counts, coalesce byte events, preserve observer exceptions. | Colors, terminal widths, Click, filesystem traversal, hash algorithms, network traffic. |
| SDK: [libs/__init__.py](../src/regshape/libs/__init__.py) | Add the `validation` module name to lightweight exports without eager imports. | CLI discovery or rendering. |
| SDK: [artifacts/storage.py](../src/regshape/libs/artifacts/storage.py) | Add private optional count-only hooks to `ContentStore.verify` and `copy_from`; advance after existing successful read/hash or copy-write work. Retain all size/identity/mutation checks. | Graph totals, object success, duplicate detection or user-facing events assembled from raw file contents. |
| SDK: [artifacts/graph.py](../src/regshape/libs/artifacts/graph.py) | Bind kind/role/digest to the recorder; report current object, deduplicated pass work and own-object acceptance after hashing/parsing/checks. Keep every edge check and existing `observe`/`describe`/`verified` contracts. | Download scheduling, terminal identity/ordinals or early whole-graph success. |
| SDK: [artifacts/operations.py](../src/regshape/libs/artifacts/operations.py) | Own validation lifetime for pull; seed trusted plan totals when present, explicitly mark the designated object-acceptance pass, forward callbacks through directory snapshots/factory, distinguish verification from packaging/publication. | Percent formatting or inferring proof from receipt counters. |
| SDK: [artifacts/archive.py](../src/regshape/libs/artifacts/archive.py) | Observe existing compressed-input reads, expansion, preflight activity, member copies, stored hashing, packing integrity and cleanup. Keep compressed/expanded/hash work separate. | Treating tar seek offsets as physical read counts or gzip size fields as trusted expanded totals. |
| SDK: [layout/operations.py](../src/regshape/libs/layout/operations.py) | Add optional recursive validation callback and forward it to snapshot selection. Emit no new deep-validation behavior in shallow mode. | Reimplementing traversal or constructing a display. |
| SDK: [artifacts/models.py](../src/regshape/libs/artifacts/models.py), [artifacts/__init__.py](../src/regshape/libs/artifacts/__init__.py) | Document the separate validation channel alongside unchanged receipt/result/phase contracts. Keep existing exports and serialized result shape. | Adding local phases to the old `ArtifactPhase` enum or relabeling old `stored` events. |
| CLI: [progress.py](../src/regshape/cli/progress.py) | Consume both channels; retain logical row identity, separate receipt/validation state and existing column padding/fill fallback; use scoped `-` empty cells, omit rate/estimate suffixes and add bar/status phase colors. Switch only bar work to designated acceptance, render other passes in the summary, prioritize/rotate visible work and reflow/suppress/coordinate diagnostics. | Reading source content, checking digests, graph traversal, deduplicating actual SDK work or deciding validation success. |
| CLI: [artifact.py](../src/regshape/cli/artifact.py) | Enable validation display mode, connect the new callback via `_ArtifactObservers`, retain callback-failure provenance and existing post-publication result/report order. | New validation algorithms or result schemas. |
| CLI: [layout.py](../src/regshape/cli/layout.py) | Add `--no-progress`, construct the shared display for recursive validation, forward the callback and retain existing success/error/exit behavior. | Creating a second renderer or making shallow mode recursive. |

Only one new production module is proposed: the framework-neutral validation
contract/recorder. Reuse existing domain modules and renderer instead of creating
parallel SDK/CLI validation packages or a new general event bus.
[libs/progress.py](../src/regshape/libs/progress.py) stays the existing
transfer/manifest channel; reuse its observer-error patterns without expanding
its event enums to mean local filesystem work.
[artifacts/download.py](../src/regshape/libs/artifacts/download.py) retains its
receive coordinator; its current receipt events already provide the required
download facts, so no worker/scheduler change is planned.

#### D3. Lifecycle and row identity

Add an opt-in `validation: bool = False` construction mode to `ProgressDisplay`
and an `observe_validation(event)` method. Only the two scoped commands enable
it. Existing callers, standalone manifest/blob/component commands and uploads
retain their renderer behavior.
Artifact pulls additionally opt into `single_row=True`; it requires validation
mode and defers history retirement until acceptance. Other callers retain their
existing policy, avoiding a silent renderer-contract change.

In that mode the existing artifact `transfer_id` remains the logical row key.
When the digest becomes known, retain a digest-to-row map for validation events.
This also binds the initially unresolved root without allocating another row.
Local-only validation allocates rows by `(validation_id, digest)`.
Do not combine unrelated invocations just because the digest matches.

Keep private receipt fields and current-pass validation fields separately.
Do not reset or overwrite received bytes/attempts to drive a local bar. A hash
pass starts its own zero counter and never increments download attempts.
The pull row's existing byte column continues to render the retained receipt
fields; the bar uses the active validation counter/total while its trailing
status is `Validating`. Do not pass retained full receipt bytes to the
validation bar calculation. Kind/role retains existing `Index`, `Manifest`,
`Blob N (config)` or `Blob N (layer)` labels, digest shortening and ordinals.
Reuse `_download_fields`/column-width logic and encoding-aware cell selection,
with the approved `-` unfilled cells in this mode. Rendering changes the bar's
work source, color and single final status, not the column order or alignment.
Keep optional suffixes out of these rows so the status remains last.

`_observe_row` ignores keys already in `_finished`. Retain compact receipt facts
and pending ordered slots after `Downloaded`; in single-row mode that state
does not make the slot ready for history. Authoritative validation updates the
same logical row; only accepted/failure/cancelled final slots may enter history.
Default-mode receipt retirement remains separate. Neither mode may reopen an
accepted row or replay stale receipts. Do not remove the finished-event guard
globally or duplicate rows for repeated snapshots.

Existing legacy `verifying` receipt events are not sufficient to start/reset
a local bar: they can describe receive-time checks. Only the typed validation
channel establishes the active local pass. Only object events with
`is_acceptance_pass=True` drive object-row `Validating`/`Completed`. For
standalone recursive validation, object-scope `phase=copying` events also
drive that object's `Copying` row and actual copy bytes even though their
acceptance marker is false. Allocate/reuse the same `(validation_id, digest)`
row and ordinal for its later acceptance hash; a complete copy is never
`Completed`. A full `Copying` row may retire while awaiting hashing, retaining
identity/counters without inventing `Copied` or reopening an accepted row.
Other non-acceptance events, including preliminary hashing and packing, update
only the summary. Pass purpose is an SDK-supplied fact, not inferred from `hashing`, callback
order, scheduler settings or the opaque `pass_id`. Likewise old `stored` callbacks do
not establish whole-artifact success.

The incremental pull's designated acceptance pass spans discovery's actual
document/embedded checks and each ready stored network blob. Totals begin
unknown and become exact after the plan is reserved. The caller-thread
completion adapter promotes the received file after source cleanup, then hashes
the stored file and emits typed object acceptance. Network workers remain
bounded and may receive concurrently; hashing/observers stay serialized and
can apply existing queue backpressure. No new hashing executor is required.

Blob verification retains only successful file identity/size/mtime/ctime proof,
not payloads. Final graph verification reopens/checks that proof for blobs,
rehashes/reparses documents and still checks every descriptor, inline data,
reuse, height, cycle and graph budget. Missing proof or any changed/replaced
private file fails closed; external snapshots never use this shortcut.
No new full-object content pass is added for the screen. Preliminary hashes
outside this designated pass remain non-acceptance; the renderer never infers
acceptance from phase names or byte counts.
Sequential pulls can alternate downloading and validation across objects;
their interleaved graph check is the designated acceptance pass, so render the
real sequence, not a synthetic extra scan. For recursive local validation the
snapshot's graph hash is the designated acceptance pass after `Copying`.
Archive packing can revisit verified objects under `Packaging OCI archive`,
but renders its bytes/current digest in the aggregate/activity summary only.
It does not reactivate green object rows or show another object `Validating`
lifecycle. Keep packing counters separate from graph-validation totals.

For archive output, packing integrity uses a **new validation scope/ID** on the
same optional callback after the graph-validation scope has passed. Its pass
starts before packing reads and can pass only after the packed stream closes
and required integrity checks succeed, before publication is attempted.
The CLI can correlate object identities for summary context, but leaves their
completed rows retired. Do not send new work under a scope that already emitted `passed`;
the earlier graph-validation result is not proof of packing success.

#### D4. Counters, totals and events

The SDK recorder owns cumulative work and unique-object accounting; CLI code
only formats snapshots. Byte counts are absolute, never deltas to be added by
subscribers. Repeated descriptors do not add another object's bytes/count within
one graph hash pass, but all edge compatibility/inline-data checks still run.
Repeated physical passes have different `pass_id` values and are never silently
deduplicated across passes.

Known totals come from an already complete validated acquisition plan or an
already validated inventory for that exact activity. A sum of discovered edges,
resource limit, directory size or archive expansion guess is not a trusted
graph denominator. Directory/archive graph totals may remain unknown until the
walk completes; do not prewalk to obtain a bar. Archive copy totals may be known
from preflighted members, independently of reachable graph totals.

Hash counters advance after `hasher.update` accepts the chunk, not before.
Copy counters advance after the existing complete write succeeds. At full
byte count keep `Validating` until final size/digest, identity/mutation,
applicable parse and own-object checks return successfully. Graph/reference
checks can still fail after individual objects have passed.

Recorder lifetime is invocation-local. A missing callback avoids progress-only
records, clocks and scans; a supplied callback may receive the first partial
chunk, coalesced updates at most every 100 ms, and forced phase/object/final
events. No retained unbounded event list or asynchronous rendering queue.
All callbacks run synchronously on the invoking thread, never hash/network
workers. Coalescing changes notification frequency, not exact final counts.

#### D5. Completion and cleanup boundaries

- Pull validation passes only after graph traversal/checks succeed. Packaging
  and publishing remain separate; the completed result retains its existing
  post-publication/diagnostic ordering.
- Low-level storage byte completion is never an object `passed` event. The
  graph owner emits object acceptance after required own-object checks.
- Snapshot graph-pass completion is not snapshot-validation completion.
  `DirectorySnapshot`/`ArchiveSnapshot` publish overall validation completion
  on successful context exit, after required cleanup. This keeps standalone
  `validate_layout` success from preceding cleanup failure.
- A graph hash pass can complete and all objects be verified before an archive
  exact-membership check fails. The validation scope then fails; it must not
  have emitted overall success at graph return.
- A context consumer error preserves the same primary exception and prevents
  successful scope completion. Direct snapshot users still receive pass/object
  observations while the context is open.
- Publication is not rolled back because a later callback, cleanup, result
  write or diagnostic fails. Preserve actual output ownership and report
  secondary failures under existing policy.

### PM-1. Requirements traceability

| Requirement / scenario | Design and acceptance coverage |
| --- | --- |
| R1/R2, S1 | Part I.7/7A; D3 row registry, per-pass reset and colors; renderer work item W5. |
| R3, S1/S2 | D4 and API counters; W2-W4 byte hooks and totals; W7 exact-counter tests. |
| R4, S1 | Part I.7 viewport rules; D3 grouped live state; W5 starvation/resize fixtures. |
| R5, S1/S2/S4 | D1/D2 boundary/file map; API and W2-W4/W6 command integration. |
| R6, S3/S4 | D5, error matrix, security/regression plans; W2-W4/W7 fault injection. |
| R7, S4 | Part I.7 output table; W6 suppression/result/report integration. |
| R8, all | C profiling plan, Part I.10, W1/W7 controlled measurements and focused tests. |
| R9, all | W8 mandatory final user documentation plus this design. |

No original #289 obligation is removed. Profiling measurements and shared
tracking publication remain pending actions, not falsely completed requirements.

### PM-2. API contracts and compatibility

New public module: `regshape.libs.validation`. The frozen observation has this
proposed field contract; enum members below have string values.

| Field | Type / meaning |
| --- | --- |
| `validation_id` | Nonempty opaque `str`, stable for one validation scope. |
| `pass_id` | Nonempty opaque `str`, stable for one comparable unit/pass; distinct for discovery, final stored hashing, copying and packing. |
| `is_acceptance_pass` | Required `bool`; SDK-owned, stable per `pass_id`, true only for the command's designated object-acceptance graph pass. This identifies pass purpose, not success; parent snapshots carry the active/last pass's value. |
| `scope` | `ValidationScope`: `validation`, `pass`, `object`. |
| `state` | `ValidationState`: `started`, `advanced`, `passed`, `failed`, `cancelled`. `passed` only follows that scope's required checks. |
| `phase` | `ValidationPhase`: `preparing`, `decompressing`, `checking_archive`, `copying`, `hashing`, `checking_graph`, `packing`, `cleaning_up`. |
| `digest` | `str \| None`; full validated SHA-256/SHA-512 digest for object events, otherwise absent when not applicable. |
| `kind` | `Literal["unknown", "index", "manifest", "blob"]`; matches artifact classification. |
| `role` | `Literal["config", "layer"] \| None`; first encountered blob role, not a new identity. |
| `bytes_completed` | Nonnegative `int`; aggregate actual bytes processed in this activity/pass, in the unit implied by `phase`. |
| `total_bytes` | Nonnegative `int \| None`; trusted comparable pass total, not a budget. |
| `object_bytes_completed` | `int \| None`; actual current-object work; required for object scope. |
| `object_total_bytes` | `int \| None`; descriptor-known size for that object/activity, otherwise unknown. |
| `objects_verified` | Nonnegative `int`; distinct objects accepted by the current verification `pass_id`, including that packing pass's completed per-object integrity checks, never a count inherited from an earlier pass. Zero for copying, decompression or other non-verification passes. |
| `total_objects` | Nonnegative `int \| None`; trusted unique object total for the current verification pass when known; `None` for non-verification activities. |
| `expanded_bytes_completed` | `int \| None`; actual expanded bytes written during decompression, separate from compressed `bytes_completed`. Absent for other activities. |

`ValidationProgressCallback = Callable[[ValidationProgress], None]`.
Constructors reject invalid enums/digests, booleans masquerading as integer
counts, negative counts and counts exceeding known totals with the same
explicit `TypeError`/`ValueError` conventions used by existing observations.
Object-scope events require a digest; non-object events may include the current
digest as context. A scope `passed` event is not inferred from constructor
counter validation: only the operation owner can establish that outcome.
There is no payload, path, request URL or exception-message field.
Every new verification pass, including packing under a new `validation_id`,
starts `objects_verified` at zero and deduplicates within its own pass only.
Parent-scope snapshots carry the active/last pass's counters and `pass_id`,
not a sum across passes. Thus graph `120/120` followed by packing `0/120` is
two labeled results, never `120` previously accepted packing objects.

The SDK marks pass purpose explicitly through `is_acceptance_pass`, stable
for a given `pass_id` on every scope/event. Parent snapshots repeat the
active/last pass's marker just as they repeat its counters. Consumers must
not parse IDs or infer acceptance from the phase, because both discovery
and final verification can be `hashing`.

| Existing work pass | `is_acceptance_pass` |
| --- | --- |
| Incremental parallel discovery and ready stored-object hash | `True`; own-object checks drive `Validating`/`Completed`, not whole-graph success. |
| Parallel final graph/document/private-identity checks | Retain accepted counters under `checking_graph`; no second object acceptance lifecycle. |
| Sequential/legacy interleaved graph hash | `True`; no artificial extra final pass. |
| Recursive directory/archive snapshot graph hash | `True`; after any copying for that object. |
| Copy pass | `False`; standalone recursive validation may show object `Copying` rows, never object acceptance. Pull copy work remains summary-only. |
| Decompression/preflight/packing or other non-acceptance pass | `False`; summary-only, including packing's own integrity checks. |

The orchestration/graph owner supplies this value when creating each pass.
The recorder rejects a non-boolean marker or a changed marker on the same
pass; it cannot establish acceptance from bytes alone. `True` means the pass
is designated to accept objects, not that any object or scope has passed.

Add a keyword-only
`validation_callback: ValidationProgressCallback | None = None` without changing
existing parameters/results to:

- [pull_artifact](../src/regshape/libs/artifacts/operations.py);
- [snapshot_layout, DirectorySnapshot](../src/regshape/libs/artifacts/operations.py);
- [ArchiveSnapshot](../src/regshape/libs/artifacts/archive.py);
- [validate_layout](../src/regshape/libs/layout/operations.py).

Validate callback callability before filesystem/network side effects.
`validate_layout(..., recursive=False, validation_callback=...)` rejects the
unsupported callback with `ValueError` before effects; the CLI only subscribes
in recursive mode. A callback of `None` preserves existing shallow calls.
Snapshot factory and constructors pass one recorder through internal helpers,
not nested independent validation scopes. Internal graph/storage helpers
accept optional private recorder/count hooks; they are not new supported
standalone public APIs.

SDK usage is the existing operation with the additive keyword, for example
`validate_layout(path, recursive=True, validation_callback=observe)`.
The integrator's `observe` receives immutable observations and chooses its own
presentation. It does not need to parse terminal text or import Click.

Existing `progress_callback`, `phase_callback`, `ArtifactProgress`,
`ArtifactPhase`, results, exception types and return values remain unchanged.
New snapshots are in-process typed values, not a persisted/wire schema; there
is no serialization promise or schema-version field. `ValidationScope`,
`ValidationState` and `ValidationPhase` are closed enums for a compatible
release line. Adding, removing or reinterpreting a member is a **breaking API
change** for exhaustive consumers, just as expanding `ArtifactPhase` would be.
Such a change requires the repository's breaking-release/version policy and
migration guidance, not an ordinary additive release. Only changes that do not
expand or alter those closed sets may use compatible additive evolution.
No REST, queue or storage migration is introduced.

Observers do not request retries or repair failed content. A callback failure
propagates unchanged after required cleanup; disable that observer before
unwinding, so it is not recursively called with its own failure. With an
existing primary operation error, retain it and report any failure-notification
error using the repository's existing secondary-failure helper. Sibling
receipt/phase observers must not turn a validation callback exception into
success or replace its identity.

### PM-3. Measurement and cost mapping

The recorder supplies counts/states to satisfy R1-R5; deterministic frame tests
measure R1-R4; fault injection/result comparisons measure R6/R7; paired profiling
measures R8. Record phase durations, callback/frame counts, physical I/O and
peak memory in controlled test evidence, not in command-result JSON.
Existing telemetry remains explicitly selected by the user.

No customer identity, phone-home usage collector, backend persistence or
longitudinal adoption/churn tracking is introduced. This deliberately does not
satisfy a hosted-service per-customer analytics requirement: RegShape is a
local library/tool, and adding such a backend is unapproved scope. Operational
usefulness is assessed through owner review and reproducible fixtures, without
claiming population adoption statistics.

Cost is local CPU for existing hashes/copies plus small count/clock/callback
overhead, existing temporary storage and terminal writes. W1/W7 measure that
increment; there is no new infrastructure bill or progress-only content I/O.

### PM-4. Authentication, authorization and networking

No changes to authentication identities, permission scopes, secret rotation,
registry requests, redirect routing, firewall rules or private/public exposure.
Local verification constructs no registry client and reads no credentials.
Callback subscribers run inside the caller's existing process/permissions;
they are trusted application code, not an isolation boundary.

### PM-5. Error handling and edge cases

| Condition | Required behavior |
| --- | --- |
| Known-empty valid layout / zero-byte blob | Run applicable metadata/hash checks; explicit zero counts; no divide-by-zero or invented 100% before checks. Empty bytes still have a real digest. |
| Unknown aggregate / growing discovery | `None` totals with actual counters/current object; no percentage/estimate until the matching total is reliable. |
| Shared/repeated content | One object/count per digest per pass; every edge still checked; incompatible references fail. |
| Byte total reached, digest/parse/identity check fails | Keep the row non-verified until failure; fail validation and preserve original exception. |
| Source changes, unsafe path, unsupported filesystem, missing object | Existing domain/filesystem exception and safe cleanup; no fallback/rescan that weakens trust or integrity. |
| Resource limits, archive framing/extra members, disk full | Label the actual phase, propagate failure; no successful snapshot or early publication claim. |
| Keyboard interruption or process cancellation exception | Attempt one terminal `cancelled` observation under the precise rules below; drain/clean under current contracts and preserve exception/exit behavior. No cancellation-latency guarantee. |
| Callback raises, including during failure notification | Disable failing sink; propagate sole callback error unchanged, or preserve/report against an existing primary error. No silent catch or success fallback. |
| Output/telemetry failure after publication | Nonzero/error per existing contract; do not claim the output was removed or that all verification failed. |
| Small/fast objects | Forced start/final observations; intermediate frames may not be visible. No artificial delay. |
| Multiple invocations, retries, old events | Separate validation IDs; keep transfer attempts separate from hash passes; ignore stale per-pass snapshots without corrupting current counts. |
| Tiny/resized terminal, offscreen active rows | Reflow within viewport; prioritize work and rotate oversubscribed work, retain summaries/identities and safe text escaping. |

No new automatic retry/backoff, repair, resume, overwrite, timeout or
idempotency behavior. Progress observes the existing operation, including
irreversible successful publication.

Cancellation notification is safe only after control has returned to the
invoking thread, outside an in-flight observer call, with an enabled observer
that has not failed and a scope that has not emitted a terminal state. Notify
once before releasing that scope's progress state, then perform/preserve
required cleanup under existing primary/secondary exception policy. Do not
reenter a callback interrupted while running: disable it and preserve that
exception. Skip notification after a sink failure, a prior terminal event,
forced process termination, or while a blocked call has not returned control.
If the cancellation notification itself raises, disable the sink and report
the secondary failure without masking the original interrupt. The CLI must
not redraw a failed output stream; S3's `Cancelled` row is guaranteed only
when the observer/display remains usable and control returns normally.
W2/W6/W7 test both notified cancellation and these explicit exceptions; normal
`Aborted!`/exit/cleanup contracts do not depend on receiving a final frame.

### E. Risk identification and assessment

| Category | Assessment and mitigation |
| --- | --- |
| API/CLI compatibility | Additive callback/flag; new display scoped to opted-in commands; unchanged old event/result types, suppression and errors; W2/W6/W7. |
| Security/authentication | No identity/crypto changes; preserve all filesystem and integrity checks; validate labels and payload-free events; W3/W4/W7. |
| Privacy | New metadata observations only; no paths/URLs/secrets, persistence or network export by default; W2/W7. |
| Dependency/cycles | One standard-library-only module with no CLI imports; low-level hooks avoid imports back into orchestration; fresh-process tests. |
| Infrastructure/buildout | No new service/dependency; normal package delivery and existing CI; release remains separately authorized. |
| Shared-host contention | Existing I/O workload remains; no new scans or heartbeat workers; bounded fixtures and explicitly scoped larger profiling. |
| Regression: graph/storage/archive | Existing verification/cleanup semantics remain primary; injected failure and exact read-count tests. |
| Regression: renderer/commands/telemetry | Feature-specific display mode, old-mode snapshots, suppression and request-report ordering tests. |

### F. Breaking changes and intentional presentation changes

No intended supported SDK/result/exit-code breaking change. Interactive scoped
commands preserve existing row columns/alignment, object labels, digest
shortening and encoding-aware bar fill fallback. Intentional scoped changes are:
Unicode empty cells `□` -> `-` (ASCII fallback remains `=`/`-`); removal of
existing download rate/remaining-time suffixes with no replacement location;
new colors on previously neutral bars/statuses; replacing trailing statuses;
receipt retirement and reactivation for designated acceptance only. Completed
rows never reopen; discovery and packing remain summary-only. Other commands,
including `blob get`, retain current empty squares, neutral bars/statuses and
optional network suffixes. No phase-specific glyph or extra object suffix is
introduced. W8 must update both progress references' currently neutral-color
statements and explain the command-scoped glyph/suffix differences. Document
these as human presentation changes, not machine-output contracts.
Existing `ArtifactPhase` is not expanded, avoiding
breaking exhaustive consumers. Regression coverage includes shared renderer
callers rather than assuming an additive callback cannot affect them.

### G. Security risk management

No cryptographic algorithm/key-management change. Callback code cannot bypass
digest verification; no progress count is trusted as proof. Retain safe
no-follow/handle-relative filesystem operations, all source identity checks,
native publication and trusted-private namespace assumptions. Malicious
metadata must not inject terminal controls. Do not add a convenient CLI
filesystem read to identify an object that the SDK has not identified.
Existing graph/archive limits bound resource-exhaustion exposure.

### H. Privacy and data sovereignty

Observations remain in the invoking process unless the caller deliberately
exports them. Content digests/kinds can still be sensitive metadata, so do not
persist them to new default logs or add customer identifiers. Temporary content
continues under existing namespace/storage/cleanup policy; there is no new
retention, backup, cross-region transfer or residency guarantee. User-selected
callback destinations remain the user's responsibility.

### I. Observability risk management

Healthy behavior is advancing truthful counters during runnable work, explicit
phase changes, and scope completion only at D5's boundaries. Tests detect
stalled viewport selection, double counting, premature green bars and callback
failure masking. Profiling distinguishes local CPU/storage cost from renderer
and network time. No synthetic health signal can guarantee liveness during a
blocked filesystem call; the display must not claim otherwise.

### J. Dependencies

No new third-party dependencies. Existing standard-library dataclasses/enums,
safe storage, graph limits, observer-error helper, Click styling and display
coordination are reused. The new shared module must not depend on graph,
archive, transport or CLI modules, preventing a storage/orchestration cycle.
Existing native-backend/platform limitations still apply; observation support
does not make an unsupported filesystem safe.

### K. Deployment and buildout

Land small reviewed changes in dependency order below, with default callback
`None` and unchanged CLI behavior until command integration enables the new
mode. Deliver through the existing automated Python package/release workflow.
There is no data migration, configuration backfill, regional buildout or manual
operator setup. Do not publish a release as part of design approval.

### L. Multi-tenancy and contention

No hosted tenant model is introduced. Concurrent library invocations require
independent recorders/IDs and cannot share global counters. Existing storage
and transfer limits continue to bound local contention; no machine-wide
scheduler or fairness guarantee is added. Do not run large fixtures on a
shared host without a reviewed resource scope.

### M. Regression assessment

| Touched area | Regression gate |
| --- | --- |
| New shared contract, module exports | Import without Click/CLI; callback validation and frozen typed snapshots; no eager module side effects. |
| Storage and graph | Exact bytes, dedup, mutations, malformed documents, limits/cycles, zero bytes, all existing integrity/namespace tests. |
| Pull and snapshots | Parallel/sequential/legacy receipt invariants, safe output, directory/archive lifecycle, sole/secondary callback failure, cleanup failures. |
| Archive reader/writer | Framing/profile/limits and exact member closure; real compressed/copy/hash units; packing reread checks stay intact. |
| Progress renderer | Existing mode unchanged; new row transition/colors, received-document reactivation without reopening `Completed`, summary-only discovery/packing, partial-object updates, viewport rotation/resizing and diagnostics coordination. |
| CLI/telemetry | Existing text/JSON stdout, exit codes, requested telemetry/log behavior and request-report order; no local bytes counted as network. |

The library-first rollout remains usable at each merge because the CLI opts in
only after compatible observation/renderer code exists. Avoid half-enabled
interactive states that have no completion callback.

### N. Rollback

`--no-progress` is the immediate display suppression control; Python callers
omit the optional callback. Neither suppresses validation. Revert command
wiring first for a renderer regression, retaining the compatible SDK API.
Retain an additive public API once released rather than silently deleting it.
No on-disk schema migration needs reversal. Never roll back by removing
integrity checks. Successful publication is irreversible under the existing
contract, not undone by disabling observations.

### PM-6. Implementation breakdown and estimates

These are **proposed local work items**, not filed GitHub issues. Create one
native sub-issue and small pull request per item after specific publication
authorization. Each code-producing item includes current file-purpose and
new/changed type/callable documentation, including private helpers and tests,
using the repository's Sphinx-style Python conventions. Preserve unrelated
legacy comments. Estimates are planning ranges in engineer-days, not dates or
delivery promises; implementation owners and testing mode remain unassigned.

| Item | Deliverable / dependencies | Implement / test / delivery estimate |
| --- | --- | --- |
| W1 | Profile current passes and establish bounded evidence plan. Depends on engineering-design approval. | 0.5-1 / 0.5 / 0.25 |
| W2 | Add shared typed validation contract/recorder and direct SDK tests. Depends on W1. | 0.5-1 / 0.5 / 0.25 |
| W3 | Instrument graph/storage and pull/directory validation end to end. Depends on W2. | 1-2 / 1 / 0.25 |
| W4 | Instrument archive preparation and packing integrity. Depends on W3. | 1-2 / 1 / 0.25 |
| W5 | Implement locked shared renderer and activity-prioritized viewport. Depends on W2; uses synthetic typed events. | 1-2 / 1 / 0.25 |
| W6 | Wire artifact/recursive-layout commands, suppression and existing diagnostics. Depends on W3, W4, W5. | 0.5-1 / 0.5-1 / 0.25 |
| W7 | Integrated correctness, compatibility and paired overhead evidence. Depends on W6. | 0.5-1 / 1 / 0.25 |
| W8 | Required final SDK/CLI/how-to documentation with captured examples. Depends on W7. | 0.5-1 / 0.5 / 0.25 |

Delivery estimates include review/check/rollback preparation, not hosted
execution authorization. There are no cross-team service dependencies.
Archive checks, shared-row retirement and safe cleanup are the highest-risk
parts; profiling may refine estimates but cannot silently change locked scope.

#### W1 - Profile real validation paths

Acceptance: cover all six path rows in C; report observed passes, bytes and
timings separately from source-derived expectations; bound fixtures/resources;
retain reproducible commands/raw samples and establish section 10's paired
protocol for the fixed 5% no-op overhead gate. Unmeasured/inconclusive is not a pass.
Do not run the original multi-gigabyte/live image as an implicit benchmark.
Proposed new driver: `src/regshape/tests/benchmark_validation_progress.py`.

#### W2 - Deliver framework-neutral observations

Acceptance: implement the exact reviewed API, invalid-input/callback/final-event
semantics, closed-enum compatibility and no-callback fast path; prove
fresh-process SDK import isolation. Test per-pass packing object counts and
cancellation both outside callbacks and inside/following a failed sink.
Test the required boolean acceptance marker and reject a marker change under
one pass ID; opaque IDs and the `hashing` phase alone never identify purpose.
New focused tests: `src/regshape/tests/test_validation_progress.py`.
Extend the existing import-isolation parameterization in
[test_telemetry_log_file.py](../src/regshape/tests/test_telemetry_log_file.py).

#### W3 - Deliver local byte observations through pull and directory validation

Acceptance: a large object produces genuine partial hash/copy observations;
deduped counters match reads; both parallel and serial paths preserve behavior;
zero bytes, graph/parse/mutation failures and observer failures retain identity
and cleanup. Existing receipt/phase callbacks remain compatible.
Under the #328 amendment, SDK orchestration designates one incremental parallel
acceptance pass spanning discovered documents/embedded objects and ready stored
blobs. Final graph checks do not start a second acceptance lifecycle.
Interleaved serial and snapshot graph hashes remain acceptance independently
of preceding copy phases. Assert the exact flags.
Extend [storage](../src/regshape/tests/test_artifact_storage.py),
[graph](../src/regshape/tests/test_artifact_graph.py),
[pull](../src/regshape/tests/test_artifact_download.py) and
[layout operation](../src/regshape/tests/test_layout_operations.py) tests.

#### W4 - Deliver archive preparation/packing observations

Acceptance: decompress/expand/copy/hash units stay independent; tar seeks do
not become bytes read; all profile/CRC/trailing/extra-member/budget checks stay;
packing integrity is a distinct pass; no overall success precedes cleanup.
Extend [archive](../src/regshape/tests/test_artifact_archive.py) and namespace/
cleanup coverage, without rewriting the archive parser.

#### W5 - Deliver same-row state and bounded visible work

Acceptance: exact locked new bar/status cyan/yellow/green transitions,
unchanged aligned object/digest/bar/byte/status columns and square/ASCII fallback fills across
phases; only the single trailing status changes through
`Downloading` -> `Downloaded` -> `Validating` -> `Completed`. Preserve receipt
bytes while the validation bar resets/advances; do not append or combine
labels. Explicitly test scoped Unicode `-` empty cells versus old-mode `□`,
omitted network rate/estimate suffixes versus preserved old-mode suffixes,
and new phase styling versus unchanged kind/digest styling.
Original IDs/ordinals/labels survive received document rows and role discovery;
non-acceptance discovery cannot finalize them and packing cannot reopen
`Completed` rows. The #328 incremental acceptance path may finalize an object
after its own checks, without claiming final graph or command success.
Use SDK `is_acceptance_pass=True` object events for `Validating`/`Completed`,
and standalone object-scope copying events for `Copying` even with a false
marker. Test partial/full copy then hash on the same row/ordinal, with no copy
acceptance or premature completion. Other false-marker events stay summary-only. Test
discovery and final events with identical `hashing` phases and unrelated
opaque pass IDs so order/scheduler/ID heuristics would fail.
Aggregate work is distinct from object bars;
working rows cannot starve behind 120 waiting objects. Cover `NO_COLOR`, ASCII,
narrow/one-line terminals (seven-character statuses `Validate`, `Done`,
`Copying`), live resizing and invalid/control-bearing labels.
Extend [renderer tests](../src/regshape/tests/test_progress_display.py) and
[artifact-frame tests](../src/regshape/tests/test_artifact_pull_cli.py).

#### W6 - Deliver both command integrations

Acceptance: normal artifact pulls and recursive directory/archive validation
show the reviewed display; `--no-progress`, result JSON and structured telemetry
have the documented policy; shallow validation stays shallow. Fail/cancel/write
paths keep existing exit/error contracts, and results/reports keep their order.
Extend [artifact CLI](../src/regshape/tests/test_artifact_pull_cli.py) and
[layout CLI](../src/regshape/tests/test_layout_cli.py) tests.

#### W7 - Verify integrated behavior and measured cost

Acceptance: loopback/deterministic fixtures cover all scenarios, callback and
late failure positions, repeated content and more rows than the viewport;
compare disabled/no-op/rendered outcomes and actual read counts; no
progress-only rescans, unbounded payload memory or modified integrity checks.
Retain exact commands, fixture sizes, candidate revision and platform results.
Meet section 10's 5% paired no-op overhead gate with conclusive samples and
zero progress-only reads in both observed modes. Complete section 8's
uncoached owner exercise in color and monochrome; record all three answers
and fix/repeat failures. Verify a paused read cannot fabricate progress or
liveness, and exercise the cancellation-notification exceptions.
Add `src/regshape/tests/test_validation_progress_integration.py` only for
cross-module behavior not naturally covered by the existing focused files.
Update explicit CI selectors for any new file; do not rely solely on test
collection in one job.

#### W8 - Deliver final user documentation (required)

Acceptance: a new library reference `docs/library/validation-progress.md`
documents fields/signatures, totals, callback errors and completion boundaries.
Update [transfer-progress reference](../docs/library/transfer-progress.md),
[artifact API](operations/artifacts.md), [artifact command](cli/artifact.md),
[layout command](cli/layout.md), [live-progress guide](../docs/guides/live-transfer-progress.md)
and [artifact workflow](../docs/guides/artifact-pull.md).
Include captured in-progress/success/failure/no-color samples, unknown/empty
behavior, snapshot/disk cost, packing rereads and integrity-versus-trust limits.
Replace the guide's "bars, bytes and statuses remain neutral" statement and the
matching library renderer description with command-scoped rules: byte/padding
fields stay neutral; artifact-pull/recursive-validation bars and statuses gain
phase colors; other commands retain neutral bars/statuses. Explain the
intentional `□` -> `-` empty-cell change and omitted download rate/estimate
suffixes only in scoped mode, unchanged label colors (including overlapping
manifest-cyan/config-yellow), receive substates and narrow status forms.
Document forward-only `Completed`, discovery/packing summary-only passes,
per-pass object counters, stalled-read limitations and when a `Cancelled`
frame cannot be emitted. Explain `is_acceptance_pass` purpose versus outcome,
the standalone false-marker `Copying` row exception and the
parallel/sequential/snapshot/packing mapping. Do not rewrite current runtime guides before these
behavior changes are implemented.
Check links and API examples against implementation; no runtime unit tests are
required solely for prose. Update navigation and the capability inventory,
but do not mark Implemented until all required delivery/close-out gates pass.

### PM-7. Test plan and CI integration

Use the existing pytest runner; no new test/lint/type-check dependency is
proposed. Existing packaging targets Python 3.10-3.12. Preserve annotations,
use enums/guards rather than unchecked casts, and validate callback signatures
through typed contracts and tests. The repository has no configured standalone
static type checker; do not claim a type-check command ran.

| Level | Required cases / exact assertions |
| --- | --- |
| Unit: contract/recorder | Valid/invalid typed fields including required boolean acceptance purpose stable per opaque pass ID; monotonic counts, known/unknown/zero totals, same-pass dedup, new-pass reset, forced first/final events, callback failure identity and secondary-error precedence. |
| Unit: existing loops | At least one real partial observation with `0 < count < size` for copy/hash; no extra content reads with a callback; full read count plus mismatch never emits object pass. |
| Unit: frames | Same ID/ordinal/labels and aligned column starts through all four single trailing statuses; standalone false-marker partial/full `Copying` then true-marker hash/acceptance on that same row without copy completion; scoped `-` empties/fill fallback and new phase colors versus unchanged old-mode glyph/color/rate snapshots; unchanged receipt bytes during hashing; no combined labels/percentages/rates/suffixes; narrow `Validate`/`Done`/`Copying`; receive substates; no non-acceptance discovery `Completed` or packing reopening; one final ordered history row per pull object; correct monochrome transitions; waiting rows hidden before working rows; stable rotation; resize within dimensions. |
| Integration | One parallel acceptance pass spans discovery and ready stored blobs before unrelated receives finish; final private-file mutation/replacement checks remain mandatory. Serial/snapshot graph hashes are acceptance and packing is non-acceptance. Cover parallel and serial/legacy pull, directory/archive recursive validate, shared docs/configs/layers, zero content, graph/extra-member/cleanup failures, cancellation and callback/write errors. |
| Compatibility | Old callback shapes/results, normal and JSON stdout, all suppression cases, requested telemetry/log/report behavior, import isolation and other shared-renderer callers. |
| Resource/operator | Section 10's at-least-seven-pair per-fixture protocol and 5% no-op gate; controlled cache/filesystem conditions, exact read/write/hash bytes, rendered cost and wall/CPU/memory distributions; section 8's owner recognition exercise and frozen blocked-read counters. Budget changes require explicit design amendment. |

During implementation, run only the smallest relevant existing-file selectors
for each item, then the integrated set. After those pass, existing full-suite
CI remains the regression gate. The
[Tests workflow](../.github/workflows/tests.yml) already collects ordinary tests
on Linux Python 3.10/3.11/3.12 and has explicit minimum-Click, legacy transport
and native-filesystem subsets. Add the new focused tests to relevant explicit
selectors as part of W7. Required hosted checks, if applicable, remain binding;
this document does not authorize skipping them.

Prefer the local Mac for new macOS-specific validation, record exact commands
and candidate revision, and use existing Linux CI for Linux coverage after
the testing/trigger policy is approved. Keep existing Windows unsupported-
platform guards; do not claim native validation success there.
The current workflow has hosted macOS jobs: neither a documentation-only
change nor local execution alone prevents those jobs from running if a pull
request is opened. This design review uses the existing normal hosted workflow
without suppression or workflow edits; implementation venue/Actions policy
still requires its own selection.

### O. Next actions and launch gate

The owner reviews the engineering proposal, exact API and dependency breakdown
in the design-only pull request. Native design/implementation/documentation
sub-issue filing remains a separate authorized planning step; W1-W8 are not
filed issues in this document; the owner's subsequent request authorizes
filing/linking that breakdown after review fixes and the green-check merge.
Keep review status in the designated tracking state comment/
checkpoint without rewriting #289's frozen body. Do not infer permission to
build from experience approval, design publication, merge or breakdown filing.
Merge authorization is the explicit subsequent instruction recorded above.

Required launch gates are the implementation/tests in PM-6/PM-7, final user
documentation W8, current-head required checks/reviews under the selected
testing mode, and a merged inventory close-out. No partner/legal/cloud launch
checklist is applicable to this local feature; no new certification or release
announcement is promised.

### P. References

- [Tracking and original obligations](https://github.com/toddysm/regshape/issues/289).
- [Designated state comment](https://github.com/toddysm/regshape/issues/289#issuecomment-7472975117)
  records mutable review/tracking state separately from the original capture.
- [Complete-artifact design](cli/artifact-pull.md).
- [Artifact library contract](operations/artifacts.md).
- [Current progress guide](../docs/guides/live-transfer-progress.md).
- [Current progress library/renderer reference](../docs/library/transfer-progress.md).
- [Current capability inventory](../docs/project-state.md).
