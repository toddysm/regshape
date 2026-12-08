"""Compare pinned safe/unsafe synthetic URL workloads in alternating fresh processes.

Run on native Linux/macOS with an unchanged baseline checkout. This offline
driver implements the URL-redaction design's timing, RSS and spool gates;
it never imports or changes owner-approved layout benchmark fixtures.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import argparse
import hashlib
import importlib.metadata
import json
import math
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import time


class _Sink:
    """Consume streamed report text without retaining report-sized output."""

    def __init__(self) -> None:
        """Start an empty character counter without acquiring storage."""
        self.characters = 0

    def write(self, text: str) -> int:
        """Accept each character once; retain only a total, not URL data."""
        self.characters += len(text)
        return len(text)

    def flush(self) -> None:
        """Satisfy the borrowed-stream contract without buffering."""


def _require(condition: bool, message: str) -> None:
    """Keep resource-accounting gates active even when Python assertions are optimized away."""
    if not condition:
        raise RuntimeError(message)


def _sample(root: Path, count: int, concurrency: int, mode: str) -> dict:
    """Replay identical auth/registry/storage/redirect events, checking complete accounting.

    Root selects the implementation, not the workload. Peak RSS includes import,
    collection and both exports; no payloads or network are used. URL-byte
    accounting walks every persisted occurrence, including repeated call fields.
    """
    import resource

    sys.path.insert(0, str(root / "src"))
    from regshape.cli.request_report import render_text
    from regshape.libs.decorators import RequestReportCollector, TelemetryConfig, telemetry_session
    from regshape.libs.decorators.sanitization import ReportURLContext

    digest = "a" * 64
    signature = "x" * 1024
    registry = "https://registry.example"
    auth = "https://auth.example/token?service=registry.example&sig=" + signature
    manifest = registry + "/v2/benchmark/manifests/latest?sig=" + signature
    blob = registry + "/v2/benchmark/blobs/sha256:" + digest + "?sig=" + signature
    contexts = (
        ReportURLContext("authentication", "https://auth.example", service="registry.example"),
        ReportURLContext("registry", registry, repository="benchmark", reference="latest"),
        ReportURLContext("registry", registry, repository="benchmark", digest="sha256:" + digest),
        ReportURLContext("storage", "https://storage.example", digest="sha256:" + digest),
    )
    notices = _Sink()
    with tempfile.TemporaryDirectory(prefix="regshape-url-sample-") as temporary:
        parent = Path(temporary).resolve()
        started = time.perf_counter()
        config = (
            TelemetryConfig(output=notices, url_redaction="unsafe") if mode == "unsafe"
            else TelemetryConfig(output=notices)
        )
        with telemetry_session(config), (
            RequestReportCollector(spool_dir=parent, url_redaction="unsafe") if mode == "unsafe"
            else RequestReportCollector(spool_dir=parent)
        ) as collector:
            with collector.operation("synthetic signed URL metadata", "pull") as scope:
                manifest_group = scope.add_group("Manifest", kind="manifest")
                blob_group = scope.add_group("Blob", kind="blob")

                def worker(offset: int) -> None:
                    """Emit disjoint four-request blocks with explicit scope binding."""
                    with scope.bind():
                        for index in range(offset, count // 4, concurrency):
                            storage = (
                                "https://storage.example/download/example-capability-"
                                + str(index % 1024) + "/" + digest + "?sig=" + signature
                                + "&unknown-name=example-value#example-fragment"
                            )
                            for group, urls, evidence in (
                                ("authentication", (auth,), (contexts[0],)),
                                (manifest_group, (manifest,), (contexts[1],)),
                                (blob_group, (blob, storage), contexts[2:]),
                            ):
                                call = scope.start_call(group, urls[0], url_context=evidence[0])
                                previous = None
                                for hop, (url, context) in enumerate(zip(urls, evidence)):
                                    sequence = scope.start_request(
                                        call, url, "GET", hop=hop, url_context=context,
                                    )
                                    if previous is not None:
                                        scope.record_redirect(
                                            previous, url, next_sequence=sequence, url_context=context,
                                        )
                                    redirect = hop + 1 < len(urls)
                                    scope.record_headers(sequence, 307 if redirect else 200)
                                    scope.finish_request(
                                        sequence, body_state="complete",
                                        sent_body_bytes=0, received_body_bytes=0,
                                        redirect_target=urls[hop + 1] if redirect else None,
                                        url_context=evidence[hop + 1] if redirect else context,
                                    )
                                    previous = sequence
                                scope.finish_call(
                                    call, 1, state="complete", final_url=urls[-1], last_url=urls[-1],
                                    redirect_response_s=0, chain_headers_s=0, chain_elapsed_s=0,
                                    url_context=evidence[-1],
                                )

                with ThreadPoolExecutor(max_workers=concurrency) as pool:
                    list(pool.map(worker, range(concurrency)))
            elapsed = time.perf_counter() - started
            [report] = collector.iter_reports()
            summary, collection = asdict(report.summary), asdict(report.collection)
            _require(collection == {"complete": True, "missing_request_count": 0, "failure": None},
                     "Incomplete collection cannot pass resource acceptance")
            _require(
                summary["request_attempt_count"] == count
                and summary["logical_call_count"] == count // 4 * 3
                and summary["authentication_request_count"] == summary["redirect_hop_count"] == count // 4
                and summary["unique_endpoint_count"] == min(count // 4, 1024) + 3
                and sum(1 for _ in report.iter_requests()) == count
                and sum(1 for _ in report.iter_calls()) == count // 4 * 3,
                "Synthetic request/call/endpoint accounting changed",
            )
            url_bytes = 0
            database = collector._store.db
            if database is None:
                raise RuntimeError("Report database closed before resource accounting")
            for (raw,) in database.execute("SELECT data FROM records"):
                record = json.loads(raw)
                if isinstance(record, dict):
                    for field in (
                        "original_endpoint", "endpoint", "redirect_target",
                        "final_endpoint", "last_endpoint", "source", "destination",
                    ):
                        value = record.get(field)
                        if isinstance(value, str):
                            url_bytes += len(value.encode("utf-8"))
            spool = sum(path.stat().st_size for path in parent.rglob("*") if path.is_file())
            timings = {"collection_s": elapsed}
            for name, render in (("text_s", lambda sink: render_text(report, sink)),
                                 ("json_s", report.write_json)):
                sink = _Sink()
                before = time.perf_counter()
                render(sink)
                timings[name] = time.perf_counter() - before
                _require(sink.characters > 0, "Report export produced no output")
            rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            result = {
                **timings, "peak_rss_bytes": int(rss if sys.platform == "darwin" else rss * 1024),
                "spool_bytes": spool, "persisted_url_utf8_bytes": url_bytes,
                "summary": summary, "collection": collection, "mode": mode,
            }
        _require(not list(parent.iterdir()), "Owned sample spool was not cleaned")
        return {**result, "cleanup_complete": True}


def _percentile(values: list[float]) -> float:
    """Return nearest-rank p95, without interpolation or dropping slow samples."""
    return sorted(values)[math.ceil(len(values) * 0.95) - 1]


def _gates(reference: list[dict], candidate: list[dict]) -> dict:
    """Apply every design budget; missing/incomplete sample data is an error, never a pass."""
    _require(len(reference) == len(candidate) == 20, "Twenty complete samples are required per variant")
    gates = {}
    for metric in ("collection_s", "text_s", "json_s"):
        before, after = [r[metric] for r in reference], [r[metric] for r in candidate]
        median = statistics.median(after) / statistics.median(before)
        p95 = _percentile(after) / _percentile(before)
        gates[metric] = {"median_ratio": median, "p95_ratio": p95,
                         "passed": median <= 1.20 and p95 <= 1.25}
    rss_delta = max(r["peak_rss_bytes"] for r in candidate) - max(r["peak_rss_bytes"] for r in reference)
    gates["peak_rss"] = {"delta_bytes": rss_delta, "passed": rss_delta <= 8 * 1024**2}
    growth = [
        after["spool_bytes"] - before["spool_bytes"]
        - 2 * max(0, after["persisted_url_utf8_bytes"] - before["persisted_url_utf8_bytes"])
        for before, after in zip(reference, candidate)
    ]
    gates["spool"] = {"maximum_unaccounted_growth_bytes": max(growth),
                      "passed": max(growth) <= 2 * 1024**2}
    return {"passed": all(gate["passed"] for gate in gates.values()), "gates": gates}


def main() -> None:
    """Retain pinned provenance and all 3-warmup/20-sample alternating measurements per envelope.

    Each sample is a bounded, reaped fresh process. Partial runs persist evidence
    with passed=false and propagate their error. Gate failures exit nonzero.
    Baseline/candidate checkouts must be clean and dependencies are not installed.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-root", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--mode", choices=("safe", "unsafe"), default="safe", help=argparse.SUPPRESS)
    parser.add_argument("--requests", type=int, choices=(1000, 10000), default=1000, help=argparse.SUPPRESS)
    parser.add_argument("--concurrency", type=int, choices=(1, 4), default=1, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if sys.platform not in {"darwin", "linux"}:
        parser.error("Native Linux/macOS is required")
    if args.worker:
        if args.root is None:
            parser.error("--root is required for a worker")
        print(json.dumps(_sample(args.root.resolve(), args.requests, args.concurrency, args.mode)))
        return
    if args.baseline_root is None or args.output is None:
        parser.error("--baseline-root and --output are required")
    root = Path(__file__).resolve().parents[3]
    sys.path.insert(0, str(root / "src"))
    from regshape.tests.benchmark_request_report import _run_sample

    roots = {"baseline": args.baseline_root.resolve(), "safe": root, "unsafe": root}
    script = Path(__file__).resolve()
    commits = {}
    for name in ("baseline", "safe"):
        checkout = roots[name]
        if subprocess.check_output(["git", "-C", str(checkout), "status", "--porcelain"]):
            parser.error("Benchmark checkouts must be clean")
        commits[name] = subprocess.check_output(
            ["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True,
        ).strip()
    records: list[dict] = []
    comparisons: list[dict] = []
    evidence = {
        "driver_sha256": hashlib.sha256(script.read_bytes()).hexdigest(),
        "io_driver_sha256": hashlib.sha256(
            (script.parent / "benchmark_request_report.py").read_bytes(),
        ).hexdigest(),
        "commits": commits, "python": sys.version, "platform": platform.platform(),
        "machine": platform.machine(), "processor": platform.processor(),
        "dependencies": {name: importlib.metadata.version(name) for name in ("requests", "urllib3")},
        "warmups": 3, "samples": 20, "budget_bytes": 268435456, "signed_query_bytes": 1024,
        "records": records, "comparisons": comparisons, "passed": False,
    }
    try:
        for count in (1000, 10000):
            for concurrency in (1, 4):
                samples: dict[str, list[dict]] = {name: [] for name in roots}
                for sample in range(-3, 20):
                    order = ("baseline", "safe", "unsafe") if sample % 2 == 0 else ("unsafe", "safe", "baseline")
                    for name in order:
                        command = [
                            sys.executable, str(script), "--worker", "--root", str(roots[name]),
                            "--mode", "unsafe" if name == "unsafe" else "safe",
                            "--requests", str(count), "--concurrency", str(concurrency),
                        ]
                        record = json.loads(_run_sample(command))
                        records.append({
                            "variant": name, "requests": count, "concurrency": concurrency,
                            "sample": sample, "warmup": sample < 0, **record,
                        })
                        if sample >= 0:
                            samples[name].append(record)
                results = {
                    "safe_vs_baseline": _gates(samples["baseline"], samples["safe"]),
                    "unsafe_vs_safe": _gates(samples["safe"], samples["unsafe"]),
                }
                comparisons.append({
                    "requests": count, "concurrency": concurrency, **results,
                })
                print(json.dumps(comparisons[-1]), flush=True)
        evidence["passed"] = all(
            row[name]["passed"] for row in comparisons
            for name in ("safe_vs_baseline", "unsafe_vs_safe")
        )
    finally:
        args.output.write_text(json.dumps(evidence, indent=2) + "\n")
    if not evidence["passed"]:
        raise SystemExit("URL redaction resource budgets failed; see retained evidence.")


if __name__ == "__main__":
    main()
