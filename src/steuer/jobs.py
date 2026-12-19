"""The longer tasks of the start page: one at a time, each as a process of its own, with its output while it runs."""

from __future__ import annotations

import codecs
import os
import re
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Mapping, Sequence
from typing import Any

from .settings import ROOT

APPLY = "uebernehmen"
# Nothing else can be started. FOLDER is the only part that a person fills in.
FOLDER = "ORDNER"
STEPS: dict[str, tuple[tuple[str, ...], ...]] = {
    "sichern": (("backup",),),
    "vorschau": (("import", FOLDER),),
    "import": (("import", FOLDER, "--go"),),
    "nochmal": (("pruefen", "--nochmal"),),
    "excel": (("excel", "bericht"),),
    "aktualisieren": (("update",),),  # at its end the setup file closes the page
    # First what takes seconds, so that the documents have the new names before archive, reader and chat are set up.
    APPLY: (("objekt", "abgleichen"), ("pruefen", "--nochmal"), ("up", "--apply")),
}
NAMES = {
    "sichern": "die Sicherung",
    "vorschau": "die Vorschau",
    "import": "das Einlesen",
    "nochmal": "die Prüfung",
    "excel": "die Excel-Übersicht",
    "aktualisieren": "das Laden der neuen Version",
    APPLY: "das Übernehmen der neuen Angaben",
}
STOPPABLE = ("import",)  # it goes on later where it was stopped
MAX_LINES = 2000


class Busy(Exception):
    """Another task is running. `name` is which one."""

    def __init__(self, name: str):
        super().__init__(name)
        self.name = name


class Job:
    """One task and what it has written so far."""

    def __init__(self, name: str, folder: str):
        self.name, self.folder, self.started = name, folder, time.time()
        self.running, self.ok, self.stopped = True, False, False
        self.step = 0  # the running or the last one, counted from 1
        self.failed = False  # whether a step before it did not work
        self.lines: deque[str] = deque(maxlen=MAX_LINES)
        self.line, self.back = "", False

    def write(self, text: str) -> None:
        """A carriage return starts the line again: the import counts that way. Before a line break it means nothing."""
        for part in re.split(r"([\r\n])", text):
            if part == "\r":
                self.back = True
            elif part == "\n":
                self.lines.append(self.line)
                self.line, self.back = "", False
            elif part:
                self.line = part if self.back else self.line + part
                self.back = False

    def state(self) -> dict[str, Any]:
        lines = [*self.lines, *([self.line] if self.line else [])]
        names = ("started", "running", "ok", "stopped", "folder", "step", "failed")
        return {name: getattr(self, name) for name in names} | {"lines": lines}


class Jobs:
    """`program` and `steps` are only different in tests."""

    def __init__(
        self,
        program: Sequence[str] = (sys.executable, "-m", "steuer.cli"),
        steps: Mapping[str, Sequence[Sequence[str]]] = STEPS,
    ):
        self.program, self.steps = program, steps
        self.lock = threading.RLock()
        self.last: dict[str, Job] = {}
        self.current: Job | None = None
        self.waiting = False  # something was saved that the archive, the reader and the chat do not know yet
        self._process: subprocess.Popen | None = None
        self._step: Sequence[str] = ()

    def start(self, name: str, folder: str = "") -> None:
        with self.lock:
            if self.current:
                raise Busy(self.current.name)
            self.current = self.last[name] = Job(name, folder)
            threading.Thread(target=self._run, args=[self.current], daemon=True).start()

    def apply(self) -> None:
        """Make something new known everywhere, now or after the running task. Once is enough for several changes."""
        with self.lock:
            if self.current:
                self.waiting = True
            else:
                self.start(APPLY)

    def stop(self) -> bool:
        """Only a task that can go on later is stopped, with every process it has started."""
        with self.lock:
            if not self.current or self.current.name not in STOPPABLE or not self._process:
                return False
            self.current.stopped = True
            subprocess.run(["taskkill", "/PID", str(self._process.pid), "/T", "/F"], capture_output=True)
            return True

    def judging(self) -> bool:
        """Whether open documents are being checked right now, so that nobody should decide about them."""
        with self.lock:
            return bool(self.current) and self._step[:1] == ("pruefen",)

    def state(self) -> dict[str, Any]:
        with self.lock:
            return {
                "current": self.current.name if self.current else None,
                "waiting": self.waiting,
                "jobs": {name: job.state() for name, job in self.last.items()},
            }

    def _run(self, job: Job) -> None:
        ok = False
        try:
            done = (self._call(job, step) for step in self.steps[job.name])
            # One document that cannot be checked must not keep the reader from getting the new list.
            ok = all(list(done) if job.name == APPLY else done)
        except OSError as e:
            self._write(job, f"\nDas Programm ließ sich nicht starten ({type(e).__name__}).\n")
        finally:
            with self.lock:
                job.running, job.ok = False, ok and not job.stopped
                self.current, self._process, self._step = None, None, ()
                if self.waiting:
                    self.waiting = False
                    self.start(APPLY)

    def _call(self, job: Job, step: Sequence[str]) -> bool:
        command = [*self.program, *(job.folder if part == FOLDER else part for part in step)]
        with self.lock:
            self._step = step
            job.step += 1
            # No window appears: the server has a console that nobody sees, and its children use that one.
            self._process = process = subprocess.Popen(
                [part for part in command if part],  # without a folder the import takes those from the settings
                cwd=ROOT,
                env=os.environ | {"PYTHONUNBUFFERED": "1"},
                stdin=subprocess.DEVNULL,  # a question would wait for ever
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
            )
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        with process.stdout as output:
            while data := output.read(4096):
                self._write(job, decoder.decode(data))
        done = process.wait() == 0
        job.failed = job.failed or not done
        return done

    def _write(self, job: Job, text: str) -> None:
        with self.lock:
            job.write(text)
