import os

from browser_on_demand.ledger import Ledger, parse_timeout_at, pid_alive


class Stopper:
    def __init__(self, ok=True):
        self.ok = ok
        self.calls = []

    def __call__(self, bid):
        self.calls.append(bid)
        if isinstance(self.ok, Exception):
            raise self.ok
        return self.ok


def make(state, stop, alive=lambda pid: False, now=1000.0):
    return Ledger(state, stop, pid_alive_fn=alive, clock=lambda: now)


def test_add_registers_atexit_once_and_unregisters(state, monkeypatch):
    registered, unregistered = [], []
    monkeypatch.setattr("browser_on_demand.ledger.atexit.register", lambda fn: registered.append(fn))
    monkeypatch.setattr("browser_on_demand.ledger.atexit.unregister", lambda fn: unregistered.append(fn))
    ledger = make(state, Stopper())
    ledger.add("a", 2000)
    ledger.add("b", 2000)
    assert len(registered) == 1 and registered[0] == ledger.stop_own
    assert set(state.data["browsers"]) == {"a", "b"}
    assert state.data["browsers"]["a"]["pid"] == os.getpid()
    ledger.unregister_atexit()
    assert unregistered == [ledger.stop_own]


def test_process_lock_creates_lockfile_for_real_path(state, tmp_path):
    state.data_dir = tmp_path
    ledger = make(state, Stopper())
    ledger.add("a", 2000)
    assert (tmp_path / ".ledger.lock").is_file()


def test_stop_own_only_touches_this_process(state, monkeypatch):
    monkeypatch.setattr("browser_on_demand.ledger.atexit.register", lambda fn: None)
    stop = Stopper()
    ledger = make(state, stop)
    ledger.add("mine", 2000)
    data = state.get("browsers")
    data["theirs"] = {"pid": os.getpid() + 1, "created": 0, "timeout_at": 2000}
    data["mine-expired"] = {"pid": os.getpid(), "created": 0, "timeout_at": 10}
    state.set("browsers", data)
    assert sorted(ledger.stop_own()) == ["mine", "mine-expired"]
    assert stop.calls == ["mine"]  # expired entries are dropped without an API call
    assert set(state.data["browsers"]) == {"theirs"}


def test_stop_own_keeps_entry_when_stop_fails(state, monkeypatch):
    monkeypatch.setattr("browser_on_demand.ledger.atexit.register", lambda fn: None)
    ledger = make(state, Stopper(ok=False))
    ledger.add("mine", 2000)
    assert ledger.stop_own() == []
    assert "mine" in state.data["browsers"]


def test_sweep_orphans(state):
    stop = Stopper()
    state.set("browsers", {
        "dead-live": {"pid": 11, "created": 0, "timeout_at": 2000},
        "dead-expired": {"pid": 12, "created": 0, "timeout_at": 500},
        "alive": {"pid": 13, "created": 0, "timeout_at": 2000},
        "mine": {"pid": os.getpid(), "created": 0, "timeout_at": 2000},
        "bad-pid": {"pid": "x", "created": 0, "timeout_at": 2000},
    })
    ledger = make(state, stop, alive=lambda pid: pid == 13)
    assert sorted(ledger.sweep_orphans()) == ["bad-pid", "dead-live"]
    assert sorted(stop.calls) == ["bad-pid", "dead-live"]
    assert set(state.data["browsers"]) == {"alive", "mine"}


def test_sweep_keeps_entry_when_stop_raises(state):
    state.set("browsers", {"dead": {"pid": 11, "created": 0, "timeout_at": 2000}})
    ledger = make(state, Stopper(ok=RuntimeError("boom")))
    assert ledger.sweep_orphans() == []
    assert "dead" in state.data["browsers"]


def test_sweep_once(state):
    ledger = make(state, Stopper())
    assert ledger.sweep_once() == []
    assert ledger.sweep_once() is None


def test_broken_state_never_raises():
    class Broken:
        def get(self, *a):
            raise OSError("disk")

        def set(self, *a):
            raise OSError("disk")

    ledger = make(Broken(), Stopper())
    assert ledger.sweep_orphans() == []
    assert ledger.stop_own() == []
    assert ledger.entries() == {}


def test_parse_timeout_at():
    assert parse_timeout_at("1970-01-01T00:01:40Z", 5) == 100.0
    assert parse_timeout_at(123, 5) == 123.0
    assert parse_timeout_at("garbage", 5) > 0
    assert parse_timeout_at(None, 5) > 0


def test_pid_alive():
    assert pid_alive(os.getpid()) is True
    assert pid_alive(0) is False
    assert pid_alive(-1) is False
    assert pid_alive(2 ** 22 + 12345) is False
