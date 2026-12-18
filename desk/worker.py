"""Durable background processing with bounded parallelism and atomic publication."""

import json
import logging
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from threading import Event, Thread

from . import store
from .search import passages

LOG = logging.getLogger("desk.worker")
WORKERS = max(1, min(4, int(os.getenv("DESK_WORKERS", "2"))))
TIMEOUT = max(15, int(os.getenv("DESK_EXTRACTION_TIMEOUT", "180")))


class JobError(Exception):
    def __init__(self, message, retryable):
        super().__init__(message)
        self.retryable = retryable


def recover():
    with store.db(write=True) as connection:
        connection.execute("""
            UPDATE documents SET status=CASE WHEN attempts>=? THEN 'failed' ELSE 'queued' END,
            error=CASE WHEN attempts>=? THEN 'The worker stopped during the final attempt.' ELSE NULL END,
            retryable=0,updated=? WHERE status='processing'
        """, (store.ATTEMPTS, store.ATTEMPTS, time.time()))


def claim():
    with store.db() as connection:
        if not connection.execute("SELECT 1 FROM documents WHERE status='queued' LIMIT 1").fetchone():
            return None
    with store.db(write=True) as connection:
        job = connection.execute("""
            SELECT d.id,d.media,d.attempts,d.stage,d.demo_fault,w.firm_id
            FROM documents d JOIN workspaces w ON d.workspace_id=w.id JOIN firms f ON f.id=w.firm_id
            WHERE d.status='queued' AND NOT EXISTS (
                SELECT 1 FROM documents busy JOIN workspaces bw ON busy.workspace_id=bw.id
                WHERE busy.status='processing' AND bw.firm_id=w.firm_id
            )
            ORDER BY f.last_dispatch,d.created,d.id LIMIT 1
        """).fetchone()
        if job:
            now = time.time()
            connection.execute("UPDATE documents SET status='processing', attempts=attempts+1, updated=? WHERE id=?",
                               (now, job["id"]))
            connection.execute("UPDATE firms SET last_dispatch=? WHERE id=?", (now, job["firm_id"]))
        return job


def extract(job):
    doc = job["id"]
    with store.db() as connection:
        content = connection.execute("SELECT content FROM originals WHERE document_id=?", (doc,)).fetchone()[0]
    with tempfile.TemporaryDirectory(prefix="practice-desk-") as temporary:
        directory = Path(temporary)
        raw = directory / "original"
        raw.write_bytes(content)
        cmd = [sys.executable, "-m", "desk.extract", str(raw), job["media"], doc,
               str(store.MAX_PAGES), str(directory)]
        try:
            result = subprocess.run(cmd, cwd=store.ROOT, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=TIMEOUT, check=False)
        except subprocess.TimeoutExpired as exc:
            raise JobError("Extraction ran past the time limit. Retry or split the file.", True) from exc
        if result.returncode == 2 and (directory / "error.txt").is_file():
            raise JobError((directory / "error.txt").read_text(encoding="utf-8"), False)
        if result.returncode:
            raise JobError("The extraction engine stopped unexpectedly. Retry the job.", True)
        output = (directory / "output.json").read_text(encoding="utf-8")
        thumbnails = [(doc, int(path.stem), path.read_bytes()) for path in directory.glob("*.jpg")]
    with store.db(write=True) as connection:
        connection.execute("DELETE FROM previews WHERE document_id=?", (doc,))
        connection.executemany("INSERT INTO previews VALUES (?,?,?)", thumbnails)
        connection.execute("UPDATE documents SET stage='indexing',output=?,updated=? WHERE id=?",
                           (output, time.time(), doc))


def publish(doc, fault):
    with store.db() as connection:
        row = connection.execute("SELECT workspace_id,output FROM documents WHERE id=?", (doc,)).fetchone()
    blocks = list(passages(json.loads(row["output"])))
    if not blocks:
        raise JobError("No searchable passages could be built.", False)
    with store.db(write=True) as connection:
        connection.execute("DELETE FROM passages WHERE document_id=?", (doc,))
        connection.executemany("INSERT INTO passages VALUES (?,?,?,?,?,?,?)", blocks)
        if fault:
            raise JobError("Simulated interruption while indexing. Retry to publish the saved extraction.", True)
        connection.execute("UPDATE documents SET status='ready', error=NULL, retryable=0, updated=? WHERE id=?",
                           (time.time(), doc))
        connection.execute("UPDATE workspaces SET revision=revision+1 WHERE id=?", (row["workspace_id"],))


def process(job):
    try:
        if job["stage"] == "extraction":
            extract(job)
        publish(job["id"], job["demo_fault"] and job["attempts"] == 0)
    except Exception as exc:
        message = str(exc) if isinstance(exc, JobError) else "The processing step stopped unexpectedly. Retry the job."
        retryable = exc.retryable if isinstance(exc, JobError) else True
        retryable = retryable and job["attempts"] + 1 < store.ATTEMPTS
        with store.db(write=True) as connection:
            connection.execute("""
                UPDATE documents SET status='failed', error=?, retryable=?,updated=? WHERE id=?
            """, (message, retryable, time.time(), job["id"]))
        LOG.warning("job_failed id=%s cause=%s retryable=%s", job["id"], type(exc).__name__, retryable)


class WorkerPool:
    def __init__(self):
        self.stop = Event()
        self.signal = Event()
        self.threads = []

    def start(self):
        recover()
        for number in range(WORKERS):
            thread = Thread(target=self.run, name=f"desk-worker-{number}", daemon=True)
            thread.start()
            self.threads.append(thread)

    def run(self):
        while not self.stop.is_set():
            try:
                job = claim()
                if job:
                    process(job)
                    continue
            except Exception:
                LOG.exception("worker_loop_failed")
            self.signal.wait(0.5)
            self.signal.clear()

    def close(self):
        self.stop.set()
        self.signal.set()
        for thread in self.threads:
            thread.join(timeout=TIMEOUT + 5)
