"""Measure bounded paired report-on/off metadata workloads in fresh processes.

This is synthetic observer/renderer evidence, not a network or transfer
benchmark. It never imports or modifies owner-approved layout benchmark inputs.
No overhead threshold is asserted; the owner must accept a workload-specific
budget separately. Only Linux/macOS provide the peak-RSS measurement used here.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import asdict
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from types import FrameType
from typing import NoReturn

from regshape.libs.decorators import RequestReportCollector


class _Sink:
    """Count streamed output without retaining a report-sized string or touching a terminal."""

    def __init__(self) -> None:
        """Start an empty text sink with no ownership of external resources."""
        self.characters = 0

    def write(self, text: str) -> int:
        """Accept all characters once, retaining only the cumulative count."""
        self.characters += len(text)
        return len(text)

    def flush(self) -> None:
        """Finish a streaming-output boundary; the counting sink has no buffered data."""


def _run_sample(command: list[str]) -> str:
    """Reap the sample on failure, timeout or SIGTERM and remove its private temporary files.

    SIGTERM becomes SystemExit so subprocess cleanup runs before driver exit.
    The original signal handler is restored even if sample execution fails.
    """

    def terminate(signum: int, frame: FrameType | None) -> NoReturn:
        """Unwind subprocess ownership with the conventional signal exit status."""
        raise SystemExit(128 + signum)

    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        with tempfile.TemporaryDirectory(prefix="regshape-report-driver-") as temporary:
            return subprocess.check_output(
                command,
                text=True,
                timeout=600,
                env={**os.environ, "TMPDIR": temporary},
            )
    finally:
        signal.signal(signal.SIGTERM, previous)


def _sample(count: int, concurrency: int, enabled: bool) -> dict:
    """Run one metadata sample, preserving explicit incomplete counts and cleaning its spool.

    Peak RSS covers the fresh process, not an instantaneous allocation delta.
    Operation timing includes acquisition and worker drainage; renderer timings
    are separate. Payload size is zero: events describe empty 204 responses.
    """
    import resource

    from regshape.cli.request_report import render_text

    def rss() -> int:
        """Convert native peak-resident-set units to bytes on the declared platform."""
        value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(value if sys.platform == "darwin" else value * 1024)

    with tempfile.TemporaryDirectory(prefix="regshape-report-benchmark-") as temporary:
        parent = Path(temporary).resolve()
        started, cpu_started = time.perf_counter(), time.process_time()
        collector = RequestReportCollector(spool_dir=parent) if enabled else None
        try:
            context = (
                collector.operation("synthetic metadata", "pull")
                if collector
                else nullcontext()
            )
            with context as scope:
                group = (
                    scope.add_group("Synthetic blob", kind="blob") if scope else None
                )

                def worker(worker_index: int) -> None:
                    """Emit a bounded share of events; disabled mode never acquires observers."""
                    binding = scope.bind() if scope else nullcontext()
                    with binding:
                        for index in range(worker_index, count, concurrency):
                            url = f"https://registry.example/v2/benchmark/blobs/object-{index % 1024}"
                            dispatch = time.perf_counter()
                            headers = time.perf_counter()
                            terminal = time.perf_counter()
                            if scope is not None:
                                if group is None:
                                    raise RuntimeError(
                                        "Enabled sample has no asset group"
                                    )
                                call = scope.start_call(group, url, registry_path=True)
                                sequence = scope.start_request(
                                    call,
                                    url,
                                    "GET",
                                    registry_path=True,
                                    observed_at=dispatch,
                                )
                                scope.record_headers(sequence, 204, observed_at=headers)
                                scope.finish_request(
                                    sequence,
                                    body_state="complete",
                                    sent_body_bytes=0,
                                    received_body_bytes=0,
                                    observed_at=terminal,
                                )
                                scope.finish_call(
                                    call,
                                    1,
                                    state="complete",
                                    final_url=url,
                                    last_url=url,
                                    redirect_response_s=0,
                                    chain_headers_s=headers - dispatch,
                                    chain_elapsed_s=terminal - dispatch,
                                    registry_path=True,
                                )

                with ThreadPoolExecutor(max_workers=concurrency) as pool:
                    futures = [
                        pool.submit(worker, index) for index in range(concurrency)
                    ]
                    for future in futures:
                        future.result()
            elapsed, cpu = (
                time.perf_counter() - started,
                time.process_time() - cpu_started,
            )
            renderings: dict[str, dict[str, float | int]] = {}
            result: dict[str, object] = {
                "enabled": enabled,
                "requests": count,
                "concurrency": concurrency,
                "payload_bytes": 0,
                "operation_elapsed_s": elapsed,
                "operation_cpu_s": cpu,
                "operation_peak_rss_bytes": rss(),
                "spool_bytes_at_operation_end": sum(
                    path.stat().st_size for path in parent.rglob("*") if path.is_file()
                ),
                "summary": None,
                "collection": None,
                "render": renderings,
            }
            if collector is not None:
                [report] = collector.iter_reports()
                result["summary"] = asdict(report.summary)
                result["collection"] = asdict(report.collection)
                db = collector._store.db
                if db is None:
                    raise RuntimeError("Enabled sample has no live report database")
                result["sqlite_cache_kib"] = -db.execute(
                    "PRAGMA cache_size",
                ).fetchone()[0]
                result["spool_budget_bytes"] = collector._store.budget
                assert report.summary.request_attempt_count == count
                if report.collection.complete:
                    assert report.summary.unique_endpoint_count == min(1024, count)
                else:
                    assert report.summary.unique_endpoint_count is None
                for name, render in (
                    ("json", report.write_json),
                    ("text", lambda sink: render_text(report, sink)),
                ):
                    sink = _Sink()
                    render_started, render_cpu = (
                        time.perf_counter(),
                        time.process_time(),
                    )
                    render(sink)
                    renderings[name] = {
                        "elapsed_s": time.perf_counter() - render_started,
                        "cpu_s": time.process_time() - render_cpu,
                        "characters": sink.characters,
                    }
            result["process_peak_rss_bytes"] = rss()
        finally:
            if collector is not None:
                collector.close()
        assert list(parent.iterdir()) == [], "Benchmark left owned spool files behind"
        result["cleanup_complete"] = True
        return result


def main() -> None:
    """Run fixed 1k/100k envelopes sequentially in fresh processes and persist raw paired evidence.

    Each sample has a ten-minute timeout; at most five pairs per envelope are
    accepted. Process timeout/failure propagates rather than producing success
    evidence. Subprocess arguments are fixed allowlisted literals, not caller
    text. SIGTERM and interruption stop/reap the active sample before exit;
    private sample files are removed. SIGKILL cannot run cleanup.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--requests",
        nargs="+",
        type=int,
        choices=(1000, 100000),
        default=[1000, 100000],
    )
    parser.add_argument("--concurrency", type=int, choices=(1, 4), default=4)
    parser.add_argument("--samples", type=int, choices=range(1, 6), default=3)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--enabled", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if sys.platform not in {"darwin", "linux"}:
        parser.error("Peak-RSS validation requires Linux/macOS")
    if args.worker:
        print(json.dumps(_sample(args.requests[0], args.concurrency, args.enabled)))
        return
    if args.output is None:
        parser.error("--output is required")
    records, paired = [], []
    for count in args.requests:
        for sample in range(args.samples):
            pair = []
            for enabled in (False, True):
                command = [
                    sys.executable,
                    "-m",
                    "regshape.tests.benchmark_request_report",
                    "--worker",
                    "--requests",
                    "1000" if count == 1000 else "100000",
                    "--concurrency",
                    "1" if args.concurrency == 1 else "4",
                ]
                if enabled:
                    command.append("--enabled")
                raw = _run_sample(command)
                record = {"sample": sample + 1, **json.loads(raw)}
                records.append(record)
                pair.append(record)
            off, on = pair
            paired.append(
                {
                    "requests": count,
                    "sample": sample + 1,
                    "elapsed_delta_s": on["operation_elapsed_s"]
                    - off["operation_elapsed_s"],
                    "cpu_delta_s": on["operation_cpu_s"] - off["operation_cpu_s"],
                    "operation_peak_rss_delta_bytes": on["operation_peak_rss_bytes"]
                    - off["operation_peak_rss_bytes"],
                    "process_peak_rss_delta_bytes": on["process_peak_rss_bytes"]
                    - off["process_peak_rss_bytes"],
                }
            )
    variance = {}
    for count in args.requests:
        deltas = [
            pair["elapsed_delta_s"] for pair in paired if pair["requests"] == count
        ]
        variance[str(count)] = {
            "elapsed_delta_mean_s": statistics.mean(deltas),
            "elapsed_delta_population_stdev_s": statistics.pstdev(deltas),
        }
    evidence = {
        "schema_version": 1,
        "workload": "synthetic-empty-response-metadata",
        "driver_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "network_dispatches": 0,
        "performance_acceptance": "not-approved",
        "machine": platform.platform(),
        "python": sys.version,
        "dependencies": {
            name: importlib.metadata.version(name)
            for name in ("requests", "urllib3", "click")
        },
        "records": records,
        "paired": paired,
        "variance": variance,
    }
    args.output.write_text(json.dumps(evidence, indent=2) + "\n")
    print(
        json.dumps(
            {
                "output": str(args.output),
                "pairs": len(paired),
                "performance_acceptance": "not-approved",
            }
        )
    )


if __name__ == "__main__":
    main()
