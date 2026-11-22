"""Opt-in, job-scoped models for the always-on OpenCEO launcher.

Only a Popen created under our port lock is stopped. A listener left by an
older R10 or by a native tool is refused, never adopted or killed.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import os
from pathlib import Path
import tempfile
import subprocess
import threading
import time

from r10.judge.backend import JudgeUnavailable, Llama

MODE = "R10_GPU_LIFECYCLE"
_scope: ContextVar[dict | None] = ContextVar("r10_model_job", default=None)
_cancel: ContextVar[object] = ContextVar("r10_model_cancel", default=None)
_managers: dict[str, Manager] = {}
_registry = threading.RLock()


def enabled() -> bool:
    return os.environ.get(MODE) == "on-demand"


@contextmanager
def job_scope(cancelled=None):
    """Runs in the real worker, not around an asynchronous start API."""
    if _scope.get() is not None:
        yield
        return
    held = {}
    token = _scope.set(held)
    cancel_token = _cancel.set(cancelled)
    try:
        yield
    finally:
        _scope.reset(token)
        _cancel.reset(cancel_token)
        errors = []
        for manager in reversed(list(held)):
            try:
                manager.release()
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise JudgeUnavailable(f"R10 model release failed: {errors[0]}") from errors[0]


def model_job(work=None, *, cancelled=None):
    if work is None:
        return lambda function: model_job(function, cancelled=cancelled)
    @wraps(work)
    def run(*args, **kwargs):
        control = getattr(args[0], "control", None) if args else None
        check = cancelled or (lambda: bool(control and control.aborted))
        with job_scope(cancelled=check):
            return work(*args, **kwargs)
    return run


def checkpoint():
    check = _cancel.get()
    if check is not None and check():
        from r10.control import Aborted
        raise Aborted("R10 model loading was cancelled")


class PortLock:
    """Kernel-owned lock: automatically returned if a worker process dies."""
    def __init__(self, port: int):
        folder = Path(tempfile.gettempdir()) / "r10"
        folder.mkdir(parents=True, exist_ok=True)
        self.file = open(folder / f"on-demand-{port}.lock", "a+b")
        self.file.write(b"0")
        self.file.flush()
        self.locked = False

    def acquire(self, timeout=600):
        deadline = time.monotonic() + timeout
        while True:
            checkpoint()
            self.file.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.locked = True
                return
            except OSError:
                if time.monotonic() >= deadline:
                    self.file.close()
                    raise JudgeUnavailable("Another R10 job holds the model port") from None
                time.sleep(0.1)

    def close(self):
        if self.locked:
            self.file.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
        self.file.close()


class Manager:
    def __init__(self, server):
        self.server = server
        self.guard = threading.RLock()
        self.users = 0
        self.backend = None
        self.port_lock = None
        self.process_job = None

    def acquire(self, server, timeout=None):
        with self.guard:
            checkpoint()
            if self.users:
                if self.server.settings != server.settings or self.server.loadset != server.loadset:
                    raise JudgeUnavailable("Another R10 job uses a different model on this port")
                self.users += 1
                return self.backend
            if self.port_lock is not None:
                raise JudgeUnavailable("The previous R10 model could not be released")
            from r10.judge.server import ENV_OFF
            if os.environ.get(ENV_OFF) or not server.settings.autostart:
                raise JudgeUnavailable("R10 model autostart is disabled")
            lock = PortLock(server.port())
            try:
                lock.acquire()
            except BaseException:
                lock.close()
                raise
            self.server = server
            self.port_lock = lock
            try:
                checkpoint()
                # Never use ensure's legacy stop-whatever-listens path.
                from r10.judge.server import listener
                if listener(server.port())[0] or server.client().available()[0]:
                    raise JudgeUnavailable("R10 model port is owned by an existing process; it was not stopped")
                server.start(log=server._say)
                self.process_job = contain_process(server.process)
                deadline = time.monotonic() + (timeout if timeout is not None else server.profile().start_timeout)
                while time.monotonic() < deadline:
                    checkpoint()
                    client = server.client()
                    if client.available()[0]:
                        # No background revival, nor revival after the last user.
                        self.backend = client
                        self.users = 1
                        return client
                    if server.process is not None and server.process.poll() is not None:
                        raise JudgeUnavailable(server.tail())
                    time.sleep(0.25)
                raise JudgeUnavailable("R10 model did not become ready")
            except BaseException:
                self._stop()
                raise

    def _stop(self):
        process = self.server.process
        if process is not None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)
            # Keep the handle and lock if stopping fails. Never race a new start.
            self.server.process = None
        self.backend = None
        if self.process_job is not None:
            import win32api
            win32api.CloseHandle(self.process_job)
            self.process_job = None
        if self.port_lock is not None:
            self.port_lock.close()
            self.port_lock = None

    def release(self):
        with self.guard:
            self.users -= 1
            if self.users == 0:
                self._stop()


class OnDemandLlama(Llama):
    def __init__(self, server, timeout=None):
        super().__init__(server.settings.url, model=server.settings.model)
        self.server = server
        self.start_timeout = timeout
        with _registry:
            self.manager = _managers.setdefault(server.settings.url, Manager(server))

    def _call(self, name, *args, **kwargs):
        with job_scope():
            held = _scope.get()
            if self.manager in held and (self.manager.server.settings != self.server.settings or
                                         self.manager.server.loadset != self.server.loadset):
                raise JudgeUnavailable("Another model is already in use in this R10 job")
            if self.manager not in held:
                held[self.manager] = self.manager.acquire(self.server, timeout=self.start_timeout)
            return getattr(held[self.manager], name)(*args, **kwargs)

    def say(self, *args, **kwargs):
        return self._call("say", *args, **kwargs)

    def score(self, *args, **kwargs):
        return self._call("score", *args, **kwargs)

    def props(self):
        # Metadata/health polling must not load a model.
        held = _scope.get() or {}
        backend = held.get(self.manager)
        return backend.props() if backend is not None else {}

    def available(self):
        return False, "R10 model: on demand"

    def describe(self):
        return self.model or "R10 model: on demand"


def contain_process(process):
    """Windows closes our inference child even on abrupt worker cancellation."""
    if os.name != "nt":
        return None
    import win32api
    import win32job
    job = win32job.CreateJobObject(None, "")
    try:
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        win32job.AssignProcessToJobObject(job, int(process._handle))
        return job
    except BaseException:
        win32api.CloseHandle(job)
        raise


def in_use(server):
    with _registry:
        manager = _managers.get(server.settings.url)
        return manager is not None and manager.server is server and manager.port_lock is not None
