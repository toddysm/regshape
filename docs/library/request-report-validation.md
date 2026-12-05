# Request-report validation

<!-- doc-type: reference -->

This reference describes the integrated validation for
[#262](https://github.com/toddysm/regshape/issues/262), under the
[locked request-report design](../../specs/request-reporting.md). It records test
coverage and a reproducible measurement procedure, not release approval or an
accepted overhead threshold. Final feature documentation is tracked separately
in [#263](https://github.com/toddysm/regshape/issues/263).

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
workers. Each sample has a ten-minute timeout. No external service or network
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
