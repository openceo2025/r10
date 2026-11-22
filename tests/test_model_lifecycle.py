"""No GPU, desktop, model or provider is used by these regression tests."""
import threading
from types import SimpleNamespace

import pytest

from r10.judge import lifecycle as L
from r10.judge import server as S
from r10.judge.backend import Ask, JudgeUnavailable


@pytest.fixture
def model(monkeypatch):
    monkeypatch.setenv(L.MODE, "on-demand")
    L._managers.clear()
    calls = []
    class Process:
        alive = True
        def poll(self): return None if self.alive else 0
        def terminate(self): calls.append("stop"); self.alive = False
        def wait(self, timeout): return 0
    class Client:
        def available(self): return bool(server.process), "fake"
        def props(self): return {"modalities": {"vision": True}}
        def say(self, *args, **kwargs): calls.append("infer"); return "done"
        def score(self, *args, **kwargs): return {"A": 0.9}
    server = S.Server(S.Settings(url="http://127.0.0.1:18089", model="fake"))
    def start(**kwargs): calls.append("start"); server.process = Process()
    monkeypatch.setattr(server, "start", start)
    monkeypatch.setattr(server, "client", Client)
    monkeypatch.setattr(server, "profile", lambda: SimpleNamespace(start_timeout=0.5))
    monkeypatch.setattr(S, "listener", lambda port: (0, ""))
    monkeypatch.setattr(L, "contain_process", lambda process: None)
    return server, calls


def test_startup_metadata_and_health_never_load(model):
    server, calls = model
    client = server.ensure()
    assert isinstance(client, L.OnDemandLlama)
    assert client.props() == {} and client.modalities() == {}
    assert not client.available()[0]
    client.describe()
    assert calls == []
    assert client.say(Ask("hello")) == "done"
    assert calls == ["start", "infer", "stop"]
    client.available()
    assert calls[-1] == "stop"


@pytest.mark.parametrize("error", [None, RuntimeError("failed"), KeyboardInterrupt()])
def test_real_worker_retains_until_success_failure_or_cancel(model, error):
    server, calls = model
    client = server.ensure()
    def worker():
        with L.job_scope():
            client.say(Ask("first"))
            client.say(Ask("second"))
            assert calls == ["start", "infer", "infer"]
            server.stop()  # a close/switch cannot stop an active job
            assert "stop" not in calls
            if error: raise error
    if error:
        with pytest.raises(type(error)): worker()
    else: worker()
    assert calls[-1] == "stop"
    client.say(Ask("next job"))
    assert calls.count("start") == 2 and calls.count("stop") == 2


def test_concurrent_job_and_async_start_return_do_not_release_model(model):
    server, calls = model
    client = server.ensure()
    started, finish = threading.Event(), threading.Event()
    def work():
        with L.job_scope():
            client.say(Ask("background"))
            started.set()
            assert finish.wait(3)
    thread = threading.Thread(target=work)
    thread.start()
    assert started.wait(3)  # the asynchronous start already returned
    try:
        with L.job_scope(): client.say(Ask("another job"))
        assert calls.count("start") == 1 and "stop" not in calls
    finally:
        finish.set(); thread.join(3)
    assert not thread.is_alive()
    assert calls.count("stop") == 1


def test_existing_native_listener_is_never_stopped_or_adopted(model, monkeypatch):
    server, calls = model
    monkeypatch.setattr(S, "listener", lambda port: (999, "llama-server.exe"))
    with pytest.raises(JudgeUnavailable, match="existing process"):
        server.ensure().say(Ask("hi"))
    assert calls == []


def test_start_failure_releases_our_child_and_port_lock(model, monkeypatch):
    server, calls = model
    monkeypatch.setattr(L, "contain_process", lambda process: (_ for _ in ()).throw(RuntimeError("failed")))
    with pytest.raises(RuntimeError): server.ensure().say(Ask("hi"))
    assert calls == ["start", "stop"]
    assert L._managers[server.settings.url].port_lock is None


def test_other_model_on_same_port_does_not_interrupt_active_job(model):
    server, calls = model
    other = S.Server(S.Settings(url=server.settings.url, model="different"))
    with L.job_scope():
        server.ensure().say(Ask("hi"))
        # A separate thread/job, rather than a nested use of the same scope.
        errors = []
        def run():
            try: other.ensure().say(Ask("hi"))
            except JudgeUnavailable as exc: errors.append(exc)
        thread = threading.Thread(target=run)
        thread.start(); thread.join(3)
        assert errors and "stop" not in calls
    assert calls[-1] == "stop"


def test_cancel_while_loading_stops_only_our_child(model, monkeypatch):
    from r10.control import Aborted
    server, calls = model
    with pytest.raises(Aborted):
        with L.job_scope(cancelled=lambda: "start" in calls):
            server.ensure().say(Ask("hello"))
    assert calls == ["start", "stop"]


def test_timeout_releases_the_started_process(model, monkeypatch):
    server, calls = model
    monkeypatch.setattr(server, "profile", lambda: SimpleNamespace(start_timeout=0))
    with pytest.raises(JudgeUnavailable, match="ready"):
        server.ensure().say(Ask("hello"))
    assert calls == ["start", "stop"]


def test_explicit_start_timeout_is_preserved(model):
    server, calls = model
    with pytest.raises(JudgeUnavailable, match="ready"):
        server.ensure(timeout=0).say(Ask("hello"))
    assert calls == ["start", "stop"]


def test_failed_stop_retains_ownership_and_prevents_a_competing_start(model, monkeypatch):
    server, calls = model
    manager = None
    with pytest.raises(JudgeUnavailable, match="release failed"):
        with L.job_scope():
            server.ensure().say(Ask("hello"))
            manager = L._managers[server.settings.url]
            def fail(): raise OSError("stop failed")
            monkeypatch.setattr(server.process, "terminate", fail)
    try:
        assert manager.port_lock is not None and server.process is not None
        with pytest.raises(JudgeUnavailable, match="could not be released"):
            server.ensure().say(Ask("another"))
        assert calls.count("start") == 1
    finally:
        server.process.alive = False
        manager._stop()


def test_off_and_disabled_autostart_never_start(model, monkeypatch):
    server, calls = model
    monkeypatch.setenv(S.ENV_OFF, "1")
    with pytest.raises(JudgeUnavailable): server.ensure().say(Ask("hello"))
    monkeypatch.delenv(S.ENV_OFF)
    server.settings.autostart = False
    with pytest.raises(JudgeUnavailable): server.ensure().say(Ask("hello"))
    assert not calls


def test_idle_pet_does_not_dream_or_wake_gpu(monkeypatch):
    from r10.pet.app import Pet
    monkeypatch.setenv(L.MODE, "on-demand")
    after = []
    pet = SimpleNamespace(root=SimpleNamespace(after=lambda *args: after.append(args)),
                          _maybe_dream=lambda: None)
    Pet._maybe_dream(pet)
    assert len(after) == 1


def test_kernel_lock_excludes_another_process():
    import subprocess
    import sys
    lock = L.PortLock(19089)
    lock.acquire()
    try:
        child = subprocess.run([sys.executable, "-c",
            "from r10.judge.lifecycle import PortLock; PortLock(19089).acquire(timeout=0.1)"],
            capture_output=True, timeout=5, env={**__import__('os').environ,
                "PYTHONPATH": str(__import__('pathlib').Path(__file__).resolve().parents[1] / 'src')})
        assert child.returncode != 0
        assert b"Another R10 job" in child.stderr
    finally:
        lock.close()
    again = L.PortLock(19089)
    again.acquire(timeout=0.1)
    again.close()


def test_windows_cancellation_closes_only_the_contained_child():
    import os
    import subprocess
    import sys
    if os.name != "nt": pytest.skip("Windows containment")
    import win32api
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                             creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        handle = L.contain_process(child)
        win32api.CloseHandle(handle)
        child.wait(timeout=5)
        assert child.poll() is not None
    finally:
        if child.poll() is None: child.kill(); child.wait(timeout=5)
