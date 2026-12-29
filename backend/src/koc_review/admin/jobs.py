"""Background jobs of the admin app (sync, check before approving, approve, reopen): one at a time.

One at a time across the app AND the command line: a job is refused while another job of the app runs
or while output/run.lock exists (a `run` or `approve` started from the command line holds it; the
sync and approve jobs take the same lock themselves, through run_monthly / approve_month).
"""
from __future__ import annotations

import itertools
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_LINES = 2000


class Busy(Exception):
    pass


@dataclass
class Job:
    id: int
    kind: str                         # sync | check | approve | reopen
    month: str
    by: str
    started: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    finished: str | None = None
    state: str = "running"            # running | done | failed
    lines: list[str] = field(default_factory=list)
    result: Any = None
    error: str | None = None

    def add(self, line: str) -> None:
        for part in str(line).splitlines() or [""]:
            self.lines.append(part)
        del self.lines[:-MAX_LINES]

    def view(self, since: int = 0) -> dict:
        return {"id": self.id, "kind": self.kind, "month": self.month, "state": self.state,
                "lines": self.lines[since:], "next": len(self.lines), "finished": self.finished}


class Jobs:
    def __init__(self, lock_path: Path, stale_s: float = 12 * 3600, clean: Callable[[str], str] = str):
        self.lock_path, self.stale_s, self.clean = lock_path, stale_s, clean
        self._mutex = threading.Lock()
        self._ids = itertools.count(1)
        self.jobs: dict[int, Job] = {}
        self.current: Job | None = None

    def cli_running(self) -> bool:
        """The command line holds the run lock (a lock older than 12 hours is stale, as for the CLI)."""
        try:
            return time.time() - self.lock_path.stat().st_mtime < self.stale_s
        except FileNotFoundError:
            return False

    def busy(self) -> str | None:
        if self.current is not None and self.current.state == "running":
            return f"Please wait: {self.current.by} is already running a {self.current.kind} of {self.current.month}."
        if self.cli_running():
            return "Please wait: a sync or approval started on the server itself is still running."
        return None

    def start(self, kind: str, month: str, by: str, work: Callable[[Job], Any], *, wait: bool = False) -> Job:
        with self._mutex:
            why = self.busy()
            if why:
                raise Busy(why)
            job = Job(next(self._ids), kind, month, by)
            self.jobs[job.id] = job
            self.current = job

        def target() -> None:
            try:
                job.result = work(job)
                job.state = "done"
            except Exception as e:  # noqa: BLE001 - shown on the page
                job.error = self.clean(str(e)) or type(e).__name__     # no file paths or server names
                job.add(f"Something went wrong: {job.error}")
                job.state = "failed"
            finally:
                job.finished = datetime.now(timezone.utc).isoformat(timespec="seconds")
        t = threading.Thread(target=target, name=f"admin-{kind}-{job.id}", daemon=True)
        t.start()
        if wait:
            t.join()
        return job
