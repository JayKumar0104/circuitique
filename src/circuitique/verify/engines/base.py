"""Engine interface and the one place external programs are started from."""
from __future__ import annotations

from dataclasses import dataclass, field
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time

from ...model import Board, Design
from ..model import Capability, EngineResult, RequirementResult, Status, Validity, Verdict
from ..project import Project

MAX_OUTPUT = 64 * 1024 * 1024


@dataclass
class Context:
    """One verification run: the project, the parsed actual design, and execution limits."""

    project: Project
    design: Design | None = None      # parsed from the netlist artifact (never from the specification)
    board: Board | None = None
    workdir: str = ""                 # scratch directory, deleted after the run
    timeout: float = 60.0             # seconds per external process
    cancel: threading.Event = field(default_factory=threading.Event)
    log: list = field(default_factory=list)
    load_errors: dict = field(default_factory=dict)   # role -> message

    def scratch(self, prefix: str) -> str:
        return tempfile.mkdtemp(prefix=prefix + "-", dir=self.workdir or None)


class Engine:
    """Base class. ``kinds`` are the requirement kinds the engine evaluates."""

    name = ""
    origin = "circuitique"
    kinds: tuple = ()

    def probe(self, project: Project | None = None) -> Capability:
        return Capability(self.name, True, None, None, self.origin, self.kinds)

    def validate(self, project: Project) -> list:
        """Problems in the intent file that concern this engine, as text. Run before anything is executed."""
        return []

    def run(self, ctx: Context, requirements: list) -> EngineResult:
        raise NotImplementedError


def not_verified(requirements, engine: str, status: Status, reason: str, validity: Validity = Validity.NONE) -> list:
    """One NOT_VERIFIED result per requirement: the only way an engine that could not run may answer."""
    return [RequirementResult(r.id, Verdict.NOT_VERIFIED, reason, engine, validity, status) for r in requirements]


@dataclass
class Proc:
    status: Status          # COMPLETED means "exited by itself"; look at ``code`` next
    code: int | None
    out: bytes
    err: bytes
    runtime_s: float
    message: str = ""


def run_process(cmd, *, timeout: float, cwd=None, env=None, cancel: threading.Event | None = None, stdin: bytes | None = None) -> Proc:
    """Run a program in its own process group with a timeout and cancellation; the whole group is killed on either.

    Output goes to temporary files so that a chatty or stuck program cannot block on a full pipe."""
    t0 = time.monotonic()
    full_env = dict(os.environ)
    full_env.update(env or {})
    with tempfile.TemporaryFile() as fo, tempfile.TemporaryFile() as fe:
        try:
            p = subprocess.Popen(cmd, cwd=cwd, env=full_env, stdout=fo, stderr=fe, start_new_session=os.name == "posix",
                                 stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL)
        except OSError as e:
            return Proc(Status.UNAVAILABLE, None, b"", b"", 0.0, f"cannot start {cmd[0]}: {e}")
        if stdin is not None:
            try:
                p.stdin.write(stdin)
                p.stdin.close()
            except OSError:
                pass
        status, message = Status.COMPLETED, ""
        try:
            while True:
                try:
                    p.wait(timeout=0.02 if time.monotonic() - t0 < 1 else 0.1)
                    break
                except subprocess.TimeoutExpired:
                    pass
                if cancel is not None and cancel.is_set():
                    status, message = Status.CANCELLED, "cancelled"
                elif time.monotonic() - t0 > timeout:
                    status, message = Status.TIMEOUT, f"no result within {timeout:g} s"
                elif os.fstat(fo.fileno()).st_size > MAX_OUTPUT:
                    status, message = Status.FAILED, "output exceeds the size limit"
                if status is not Status.COMPLETED:
                    _kill(p)
                    break
        except BaseException:      # Ctrl-C, or anything else: nothing we started outlives us
            _kill(p)
            raise
        fo.seek(0)
        fe.seek(0)
        out, err = fo.read(MAX_OUTPUT), fe.read(MAX_OUTPUT)
    return Proc(status, p.returncode, out, err, time.monotonic() - t0, message)


class Signals:
    """While open, a termination signal sets ``cancel`` instead of ending the process, so that started programs are stopped and
    temporary files removed. A second signal has its usual effect."""

    def __init__(self, cancel: threading.Event):
        self.cancel, self.old = cancel, {}

    def __enter__(self):
        for name in ("SIGTERM", "SIGHUP", "SIGINT"):
            s = getattr(signal, name, None)
            if s is not None and threading.current_thread() is threading.main_thread() and signal.getsignal(s) is not signal.SIG_IGN:
                self.old[s] = signal.signal(s, self._stop)
        return self

    def _stop(self, s, _frame):
        self.cancel.set()
        signal.signal(s, self.old[s])

    def __exit__(self, *_):
        for s, h in self.old.items():
            signal.signal(s, h)


def _kill(p) -> None:
    try:
        if os.name == "posix":
            os.killpg(p.pid, signal.SIGKILL)
        else:
            p.kill()
    except OSError:
        pass
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def find_executable(name: str, env_var: str, extra=()) -> str | None:
    """Executable from the environment variable, then PATH, then well-known locations."""
    given = os.environ.get(env_var)
    if given:
        return given if os.path.isfile(given) and os.access(given, os.X_OK) else None
    found = shutil.which(name)
    if found:
        return found
    return next((p for p in extra if os.path.isfile(p) and os.access(p, os.X_OK)), None)
