"""Private, budget-reserved SQLite metadata storage for request reports.

The existing handle-relative namespace policy is reused: Linux/macOS, trusted
effective user and administrators, no symlink bootstrap or public writable
ancestor except a protected sticky directory. Unsupported safety primitives fail
before collection. Payloads never belong here; unsafe stores deliberately retain
credential-bearing diagnostic URLs with immutable disclosure provenance.
"""

from __future__ import annotations

import os
import json
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING

from regshape.libs._http import report_secondary_failure
from regshape.libs.errors import ArtifactError, RequestReportError
from regshape.libs.decorators.sanitization import URLRedaction

if TYPE_CHECKING:
    from regshape.libs.artifacts.storage import SafeDirectory

PAGE_ROWS = 256
_UNSAFE_PAGE_ROWS = 32
_PAGE_BYTES = 4096
_JOURNAL_HEADERS = 131072


def _process_start_identity(pid: int) -> dict[str, str]:
    """Identify this process across PID reuse; Linux needs procfs, not an external ps binary.

    Linux records boot identity and the kernel's start-time ticks (stat field 22).
    macOS uses the OS-provided ps start time in the C locale. Unavailable or
    malformed evidence fails allocation rather than publishing an ambiguous marker.
    """
    if sys.platform == "linux":
        stat = Path("/proc/self/stat").read_text()
        fields = stat.rsplit(")", 1)[-1].split()
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        if len(fields) <= 19 or not fields[19].isdigit() or not boot:
            raise RequestReportError("spool_allocation")
        return {"source": "linux-proc-stat", "value": f"{boot}:{fields[19]}"}
    started = subprocess.check_output(
        ["/bin/ps", "-p", str(pid), "-o", "lstart="],
        env={**os.environ, "LC_ALL": "C"}, text=True, stderr=subprocess.PIPE, timeout=5,
    ).strip()
    if not started:
        raise RequestReportError("spool_allocation")
    return {"source": "ps-lstart", "value": started}


class ReportStore:
    """Own a private database and serialize bounded transactions, not network I/O.

    Each transaction reserves in-memory rollback-journal payload for every
    existing database page plus two maximum-size sector headers. SQLite's page
    ceiling bounds database growth *before* writing; database bytes plus the
    journal reservation share the budget. This is not a process-memory cap.
    The ephemeral spool needs transaction rollback, not crash recovery or
    durable commits. Cache spill is disabled for the small transactions;
    indexed iteration never creates an unbounded sort file.
    """

    def __init__(
        self, budget: int, parent: os.PathLike[str] | None, url_redaction: URLRedaction = "safe",
    ) -> None:
        """Acquire immutable-mode storage, publishing unsafe ownership before any raw records.

        Marker/allocation/diagnostic failures remove only owned entries and
        propagate before capture; cancellation retains its original identity.
        """
        from regshape.libs.artifacts.storage import SafeDirectory

        self.lock = threading.RLock()
        self.budget = budget
        self.closed = False
        self.parent: SafeDirectory | None = None
        self.directory: SafeDirectory | None = None
        self.db: sqlite3.Connection | None = None
        self._transaction_failed = False
        self._url_redaction = url_redaction
        if budget < _JOURNAL_HEADERS + 16 * _PAGE_BYTES:
            raise RequestReportError("spool_limit")
        anchor = Path(tempfile.gettempdir()).resolve() if parent is None else Path(parent)
        self.path = anchor
        try:
            self.parent = SafeDirectory.open(anchor)
            self.directory = SafeDirectory.private_namespace(self.parent)
            self.path = anchor.absolute() / self.directory.name / "report.sqlite"
            if url_redaction == "unsafe":
                self._publish_owner()
            with self.directory.create_file("report.sqlite"):
                pass
            self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=0)
            self.db.execute("PRAGMA page_size=4096")
            self.db.execute("PRAGMA journal_mode=MEMORY")
            self.db.execute("PRAGMA synchronous=OFF")
            self.db.execute("PRAGMA cache_size=-2048")
            self.db.execute("PRAGMA cache_spill=OFF")
            self.db.execute("PRAGMA temp_store=MEMORY")
            self.write([
                ("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)", ()),
                ("INSERT INTO metadata VALUES ('url_redaction',?)", (url_redaction,)),
                ("CREATE TABLE records (operation INTEGER, kind TEXT, key TEXT, "
                 "ordering TEXT, data TEXT, group_id TEXT, PRIMARY KEY(operation,kind,key))", ()),
                ("CREATE INDEX record_order ON records(operation,kind,ordering,key)", ()),
                ("CREATE INDEX record_group_order ON records"
                 "(operation,kind,group_id,ordering,key)", ()),
                ("CREATE TABLE endpoints (operation INTEGER, fingerprint BLOB, "
                 "PRIMARY KEY(operation,fingerprint))", ()),
            ])
        except BaseException as error:
            failure: BaseException = error
            if isinstance(error, (OSError, sqlite3.Error, ArtifactError, subprocess.SubprocessError)):
                failure = RequestReportError("spool_allocation")
            try:
                self.close()
            except BaseException as cleanup:
                report_secondary_failure(failure, cleanup, "Request-report allocation cleanup")
            if failure is error:
                raise
            raise failure from None

    @property
    def url_redaction(self) -> URLRedaction:
        """Read persisted disclosure provenance; missing/unsupported modes fail explicitly.

        Metadata is established before accepting records and has no mutation API. Export must not infer
        a mode from current telemetry settings or silently label unknown data safe.
        """
        with self.lock:
            try:
                row = self._connection().execute(
                    "SELECT value FROM metadata WHERE key='url_redaction'",
                ).fetchone()
            except (sqlite3.Error, OSError, ArtifactError):
                raise RequestReportError("spool_read") from None
            if row != (self._url_redaction,):
                raise RequestReportError("spool_read")
            return self._url_redaction

    def _publish_owner(self) -> None:
        """Create private non-secret process evidence and publish the exact owned namespace.

        The platform-tagged process start identity must be cross-checked with PID,
        ownership and liveness before any manual cleanup; it is not recovery data.
        """
        from regshape.libs.decorators.output import url_diagnostic

        if self.directory is None:
            raise RequestReportError("spool_allocation")
        pid = os.getpid()
        marker = json.dumps({
            "url_redaction": self._url_redaction, "pid": pid,
            "process_start_identity": _process_start_identity(pid),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }, separators=(",", ":")).encode("utf-8")
        with self.directory.create_file("report-owner.json") as output:
            if output.write(marker) != len(marker):
                raise RequestReportError("spool_allocation")
        path = json.dumps(str(self.path.parent), ensure_ascii=True)[1:-1]
        url_diagnostic(f"Unsafe request-report spool: {path} (PID {pid}).")

    def move_group_details(self, operation: int, source: str, destination: str) -> None:
        """Move canonical grouping in <=256-key transactions without materializing shared details.

        The caller holds the store lock and publishes the alias only after all
        batches succeed. Original serialized identities remain resolvable through
        that alias; a failed move leaves both group records for incomplete output.
        """
        with self.lock:
            for kind in ("call", "request", "reference:" + source):
                references = kind.startswith("reference:")
                select = (
                    "SELECT key FROM records WHERE operation=? AND kind=? "
                    "ORDER BY ordering,key LIMIT ?"
                ) if references else (
                    "SELECT key FROM records WHERE operation=? AND kind=? AND group_id=? "
                    "ORDER BY ordering,key LIMIT ?"
                )
                update = (
                    "UPDATE records SET kind=? WHERE operation=? AND kind=? AND key=?"
                ) if references else (
                    "UPDATE records SET group_id=? WHERE operation=? AND kind=? AND key=?"
                )
                parameters = (operation, kind) if references else (operation, kind, source)
                while True:
                    keys = self._connection().execute(
                        select, (*parameters, PAGE_ROWS),
                    ).fetchall()
                    if not keys:
                        break
                    value = "reference:" + destination if references else destination
                    self.write([
                        (update, (value, operation, kind, key))
                        for (key,) in keys
                    ])

    def _connection(self) -> sqlite3.Connection:
        """Verify live ownership before accessing the borrowed SQLite handle."""
        if self.closed or self.db is None or self.directory is None:
            raise RuntimeError("Request-report collector is closed")
        if self._transaction_failed:
            raise RequestReportError("spool_write")
        self.directory.verify()
        current = os.stat(self.path, follow_symlinks=False)
        if not os.path.samestat(current, self.directory.files["report.sqlite"]):
            raise RequestReportError("spool_write")
        return self.db

    def write(self, statements: Sequence[tuple[str, tuple]]) -> None:
        """Commit a small parameter-bound transaction after worst-case reservation.

        Raise on allocation, lock, ownership or write failure. The collector,
        not this store, decides how to freeze detail while preserving transfers.
        Attempt rollback for every interruption; a failed rollback invalidates
        further reads/writes, without replacing the active primary exception.
        """
        with self.lock:
            db = self._connection()
            pages = db.execute("PRAGMA page_count").fetchone()[0]
            reserve = pages * (_PAGE_BYTES + 8) + _JOURNAL_HEADERS
            allowed = (self.budget - reserve) // _PAGE_BYTES
            if allowed < max(pages, 1):
                raise RequestReportError("spool_limit")
            db.execute(f"PRAGMA max_page_count={allowed}")
            try:
                db.execute("BEGIN IMMEDIATE")
                for sql, parameters in statements:
                    db.execute(sql, parameters)
                db.commit()
            except BaseException as error:
                if db.in_transaction:
                    try:
                        db.rollback()
                    except BaseException as secondary:
                        self._transaction_failed = True
                        report_secondary_failure(error, secondary, "Request-report rollback")
                if not isinstance(error, sqlite3.Error):
                    raise
                code = getattr(error, "sqlite_errorcode", None)
                # Python 3.10 exposes only SQLite's fixed SQLITE_FULL message.
                full = code == 13 or (
                    code is None and error.args == ("database or disk is full",)
                )
                raise RequestReportError("spool_limit" if full else "spool_write") from None

    def get(self, operation: int, kind: str, key: str) -> tuple[str, str] | None:
        """Return one bounded record's ordering/JSON, or None when not retained."""
        with self.lock:
            row = self._connection().execute(
                "SELECT ordering,data FROM records WHERE operation=? AND kind=? AND key=?",
                (operation, kind, key),
            ).fetchone()
            return row

    def rows(self, operation: int, kind: str, group_id: str | None = None) -> Iterator[str]:
        """Yield JSON via indexed keyset pages of at most 256 safe or 32 unsafe records.

        A group filter uses its own ordering index, so changed graph ordinals
        never require sorting or rewriting all of a group's retained details.
        Smaller unsafe pages bound buffering of repeated credential-bearing URLs;
        release each exhausted page before fetching its replacement.
        No lock or cursor is held while a caller renders or consumes a record.
        Closing the collector invalidates even an already-started iterator.
        """
        after = ("", "")
        query = (
            "SELECT ordering,key,data FROM records WHERE operation=? AND kind=? "
            "AND (ordering,key)>(?,?) ORDER BY ordering,key LIMIT ?"
            if group_id is None else
            "SELECT ordering,key,data FROM records WHERE operation=? AND kind=? AND group_id=? "
            "AND (ordering,key)>(?,?) ORDER BY ordering,key LIMIT ?"
        )
        parameters = (operation, kind) if group_id is None else (operation, kind, group_id)
        page_rows = _UNSAFE_PAGE_ROWS if self._url_redaction == "unsafe" else PAGE_ROWS
        while True:
            with self.lock:
                rows = self._connection().execute(
                    query,
                    (*parameters, *after, page_rows),
                ).fetchall()
            if not rows:
                return
            for ordering, key, data in rows:
                with self.lock:
                    self._connection()
                yield data
                after = ordering, key
            del rows

    def count_endpoints(self, operation: int) -> int:
        """Count exact ephemeral endpoint fingerprints without loading them."""
        with self.lock:
            return self._connection().execute(
                "SELECT count(*) FROM endpoints WHERE operation=?", (operation,)
            ).fetchone()[0]

    def close(self) -> None:
        """Delete only the owned namespace, preserving it if identity checks fail.

        A sole cleanup error is sanitized and propagated. A failed cleanup can
        be retried; successful close is idempotent.
        """
        if self.closed:
            return
        try:
            with self.lock:
                if self.db is not None:
                    self.db.close()
                    self.db = None
                if self.directory is not None and not self.directory.closed:
                    if self.directory.exists("report.sqlite-journal"):
                        self.directory.register("report.sqlite-journal")
                    self.directory.cleanup()
                    self.directory.close()
                if self.parent is not None:
                    self.parent.close()
                self.closed = True
        except (OSError, sqlite3.Error, ArtifactError):
            raise RequestReportError("spool_cleanup", "cleanup") from None
