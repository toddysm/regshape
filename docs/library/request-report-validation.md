# Request-report validation

<!-- doc-type: reference -->

This reference describes the integrated validation for
[#262](https://github.com/toddysm/regshape/issues/262), under the
[locked request-report design](../../specs/request-reporting.md). It records test
coverage and a reproducible measurement procedure, not release approval or an
accepted overhead threshold. Final feature documentation is tracked separately
in [#263](https://github.com/toddysm/regshape/issues/263): see the
[workflow and recovery guide](../guides/request-reports.md),
[command reference](../cli/request-reports.md), and
[collector/schema reference](request-reports.md).

## Coverage

CLI means command-line interface; JSON means JavaScript Object Notation.

| Contract | Validation |
| --- | --- |
| Actual dispatches and exact unique endpoints, including failed attempts and opaque redirected paths | The independent physical ledger in [transport observation tests](../../src/regshape/tests/test_request_observation.py) checks every complete report used by the [pull](../../src/regshape/tests/test_pull_request_report.py) and [push](../../src/regshape/tests/test_push_request_report.py) suites. Endpoint equality uses scheme, host, effective port and path; methods and queries do not distinguish endpoints. |
| Supported command matrix, authentication GET/POST fallback, challenged assets, allowed multihop redirects, header timings and secret-before-retention checks | [Integrated tests](../../src/regshape/tests/test_request_report_integration.py) run artifact/config/layer/blob/manifest pulls in text and JSON. Raw artifact/component manifest receivers still reject redirects; only their blob content redirects. [CLI tests](../../src/regshape/tests/test_request_report_cli.py) cover all supported push leaves, result schemas, logs, suppression and no-network execution. |
| Nested indexes, shared objects and every ordinal; non-image and unknown provenance | [Pull](../../src/regshape/tests/test_pull_request_report.py) and [push](../../src/regshape/tests/test_push_request_report.py) tests exercise real graph traversal and verification without extra discovery probes. |
| Streamed-body versus headers, retries, intermediate/failing chains, operation boundaries and cancellation after drainage | [Transport observation](../../src/regshape/tests/test_request_observation.py), [pull](../../src/regshape/tests/test_pull_request_report.py) and [worker](../../src/regshape/tests/test_download_workers.py) tests cover clocks/read ownership. The integrated cancellation case holds a peer body open and verifies that no report finalizes before its release. |
| Output order, terminal safety, text/JSON equivalence, stdout isolation and sink failures | [CLI tests](../../src/regshape/tests/test_request_report_cli.py) exercise real library reports and primary-error precedence. |
| Disk-full fault injection, native SQLite writer locking, bounded cache/page iteration and the actual default 256 MiB reservation boundary | [Model tests](../../src/regshape/tests/test_request_report.py) cover injection, page iteration and private cleanup. [Integrated tests](../../src/regshape/tests/test_request_report_integration.py) use an actual competing SQLite transaction and fill the default database with bounded scalar metadata. Database bytes plus reserved memory-journal growth must remain within 268,435,456 bytes. Frozen collection keeps exact attempted counts but exposes unavailable unique counts as null. |
| Transport/Click versions, import isolation, credentials, replay, bounded receipt and uncertain publication | The existing [hosted workflow](../../.github/workflows/tests.yml) runs the normal Python 3.10-3.12 suite, Requests 2.31.0/urllib3 1.26.20 compatibility, Click 8.1.0, and native platform guards. Integration and CLI report tests are included explicitly in relevant selectors. Existing upload/publication tests are retained. |

## Paired resource measurements

Run from the source checkout on Linux/macOS:

```bash
PYTHONPATH=src python -m regshape.tests.benchmark_request_report \
  --requests 1000 100000 --concurrency 4 --samples 3 \
  --output /existing/private/directory/request-report.json
```

The [driver](../../src/regshape/tests/benchmark_request_report.py) runs each
report-off/report-on sample in a fresh process, sequentially, with at most four
workers. Each sample has a ten-minute timeout. Driver termination with SIGTERM
or interruption stops and reaps its active sample and removes private sample
files before exit, without writing success evidence. SIGKILL cannot run cleanup.
No external service or network
dispatch is involved. The workloads generate empty-response metadata for 1,000
or 100,000 events, with at most 1,024 distinct synthetic endpoints; they do not
measure payload transfer or real registry latency.

Evidence includes the driver SHA-256 digest, Python/platform/dependency versions,
zero payload bytes, request count/concurrency, raw paired elapsed and CPU times,
peak resident set size (RSS), database allocation at operation end, collection
completeness/missing counts, and separate JSON/text rendering times. Peak RSS is
a fresh-process high-water mark, not an instantaneous allocation measurement or
a total application memory cap. Operation timing includes collector acquisition
and worker drainage; the report's own operation clock begins after acquisition.
Rendering writes to a counting sink, not a terminal, file or report-sized buffer.
The driver verifies cleanup of each owned spool.

The 256 MiB ceiling includes worst-case rollback reservation, so a workload may
exhaust its budget before its database file reaches 256 MiB. The 100k envelope is
not a promise of complete collection. Its evidence must retain incomplete state,
exact attempted counts, missing records and null unavailable unique counts.

Neither a successful benchmark process nor passing tests accepts performance.
The owner must review the measured workload and select maximum elapsed/CPU and
peak-memory deltas before default-on/release readiness is accepted. Existing
owner-approved layout benchmark inputs are neither modified nor rerun by this
driver.

The benchmark's scoped interface check follows imported library contracts:

```bash
python -m mypy --follow-imports=silent --ignore-missing-imports \
  src/regshape/tests/benchmark_request_report.py
```

## Recorded macOS evidence

The [raw paired evidence](request-report-validation-macos.json) was measured on
2026-12-05 with the driver committed at `78e70d39bc7bb95540cdc8eaebcc0794ef4018e9`.
Its digest is recorded in the JSON. The machine was macOS 27.2.1 ARM64,
Python 3.12.4, Requests 2.31.0, urllib3 2.2.2 and Click 8.3.1. Three pairs per
envelope ran sequentially with concurrency four, without concurrent validation
workloads launched by this session. This shared Mac was not an isolated
performance runner.

| Metadata events | Mean elapsed delta (population standard deviation) | CPU delta range | Operation peak-RSS delta range | Database bytes at operation end | Collection |
| --- | --- | --- | --- | --- | --- |
| 1,000 | 1.912 s (0.036 s) | 1.812-1.891 s | 3.484-4.172 MiB | 1,830,912-1,847,296 | Complete in all three samples |
| 100,000 | 148.164 s (0.904 s) | 143.708-145.653 s | 3.969-5.453 MiB | 134,021,120 | Incomplete: `spool_limit` in all three samples |

At 100k, attempted counts remained exactly 100,000; missing records were
22,434 / 22,777 / 22,449 and unique counts were null. Disabled samples acquired
no spool. Every sample cleaned its owned storage. JSON rendering took
23.629-24.714 s and text rendering 18.022-20.318 s at 100k, separately from
operation timing. The partial retained report, not a complete 100k report, was
rendered in those samples.

These are measured metadata costs and explicit overflow results, not accepted
performance limits. Owner acceptance of workload-specific elapsed/CPU and
peak-memory budgets is still required.

## URL-disclosure safe and unsafe acceptance

The later [#298](https://github.com/toddysm/regshape/issues/298) delivery,
[merged #304](https://github.com/toddysm/regshape/pull/304), passed the separate
[URL-disclosure design budgets](../../specs/url-redaction.md#10-performance-and-scale).
This is not a new acceptance claim for the original report-on/report-off
measurements above.

The [complete passing native evidence](https://github.com/toddysm/regshape/issues/298#issuecomment-7531196414)
pins candidate `062573e2c6ee69b3afc45970bd8a2273cb724cd9` and baseline
`9691aa03c300bd126fbfd3010bfa750f835a0e10`. Its exact uncompressed JSON is
295,534 bytes, SHA-256
`f75d139ebe09c0ab649833c32b5dca91cd3a9ced36479a08d34ad3e4e3e45a0c`.
The [driver](../../src/regshape/tests/benchmark_url_redaction.py) uses identical
synthetic 1,000/10,000-request workloads at concurrency 1/4, three warmups and
20 alternating fresh samples: 276 records, four workload configurations.
It compares safe against baseline and unsafe against safe.

| Gate, for each comparison/configuration | Required limit | Recorded result |
| --- | --- | --- |
| Collection, text and JSON elapsed median | At most 1.20 times reference | All passed |
| Nearest-rank elapsed 95th percentile | At most 1.25 times reference | All passed |
| Peak resident set size | At most reference maximum + 8 MiB | All passed |
| Spool allocation | At most reference + twice positive added persisted URL UTF-8 bytes + 2 MiB | All passed |
| Collection/accounting | Complete, exact expected counts, no missing rows | All passed |

Unsafe-minus-safe peak-memory differences were -65,536 / 0 bytes for the two
1,000-request configurations and -524,288 / -1,343,488 bytes for 10,000.
These are process high-water observations, not promises of negative memory cost.
Earlier complete failed datasets remain in the issue history; the accepted
independent repetition neither excluded/pooled samples nor changed thresholds.
See the [completion record](https://github.com/toddysm/regshape/issues/298#issuecomment-7531241126)
for the final-head hosted checks, 993 local regression passes/one skip, typing
and review disposition.

These are native macOS synthetic metadata measurements, not real-network
overhead, provider coverage or security/release certification. Final
[documentation #299](https://github.com/toddysm/regshape/issues/299), separate
inventory close-out and explicit owner authorization still gate closing
[#290](https://github.com/toddysm/regshape/issues/290). Merged runtime is not
release approval.
