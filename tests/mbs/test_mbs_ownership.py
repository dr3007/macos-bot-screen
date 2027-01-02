"""Who controls the Mac across start, stop and reconnect, on every reviewed core.

Hermes v1.1.3 lets core's start() return a takeover to the agent when the screen it was made on is gone. The
Mac's desktop is never such a screen, so none of these may change who holds it behind the person's back.
"""
import inspect

import pytest

pytestmark = [pytest.mark.platforms("macos"), pytest.mark.patched_route]


@pytest.fixture
def rpc(mbs_seams, opt_in, monkeypatch, tmp_path):
    """display.* RPCs of a profile that opted in, with the real native start/stop and a private owner file."""
    from bots.desktop import placement
    from hermes_plugins.macos_bot_screen._vendor import native
    from tools.computer_use import cua_backend_driver
    from tui_gateway import server
    opt_in()
    monkeypatch.setattr(placement, "_terminal_backend", lambda: "local")
    monkeypatch.setattr(native, "_owner_path", lambda: tmp_path / "owner.json")
    monkeypatch.setattr(cua_backend_driver, "cua_driver_binary_available", lambda: True)

    def call(method, **params):
        return server.handle_request({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    return call


def _take_over(rpc):
    viewer = rpc("display.observe")["result"]["viewer_id"]
    assert rpc("display.lease.acquire", viewer_id=viewer)["result"]["lease"]["holder"] == "human"
    return viewer


def _agent_refused():
    from tools.computer_use.tool import handle_computer_use
    return "human_has_control" in handle_computer_use({"action": "capture"})


def test_starting_again_keeps_the_takeover(rpc):
    from bots.desktop import lease
    rpc("display.start")
    viewer = _take_over(rpc)
    before = lease.get()
    assert rpc("display.start")["result"]["running"] is True
    assert lease.get() == before and before.viewer_id == viewer
    assert _agent_refused()


def test_takeover_outlives_a_screen_that_vanished(rpc):
    """The Mac restarted (marker gone, lease file kept) while a person held it: a new start must not free it."""
    from bots.desktop import lease
    from hermes_plugins.macos_bot_screen._vendor import native
    rpc("display.start")
    _take_over(rpc)
    before = lease.get()
    native.stop()
    assert rpc("display.start")["result"]["running"] is True
    assert lease.get() == before and _agent_refused()


def test_same_viewer_reconnects_into_its_own_takeover(rpc):
    from bots.desktop import lease
    rpc("display.start")
    viewer = _take_over(rpc)
    epoch = lease.get().epoch
    again = rpc("display.observe", viewer_id=viewer)["result"]["viewer_id"]
    assert again == viewer
    rpc("display.lease.acquire", viewer_id=again)
    assert lease.get().epoch == epoch  # the same takeover, not a new one
    assert rpc("display.lease.release", viewer_id=again)["result"]["lease"]["holder"] == "agent"


def test_stop_is_refused_while_a_person_holds_then_forced(rpc):
    from bots.desktop import lease
    rpc("display.start")
    _take_over(rpc)
    assert rpc("display.stop")["error"]["data"]["code"] == "viewer_mismatch"
    assert rpc("display.status")["result"]["running"] is True and _agent_refused()
    stopped = rpc("display.stop", force=True)["result"]
    assert (stopped["stopped"], stopped["running"], lease.get().holder) == (True, False, lease.AGENT)


def test_native_start_and_stop_never_enter_core(rpc, monkeypatch):
    """Core's own start/stop, and v1.1.3's lease handover inside them, stay out of the Mac's desktop."""
    from bots.desktop import lease, runtime
    reached = []
    for name in ("_stop_locked", "_reap_orphaned_server", "_spawn_and_wait", "_start_in_sandbox"):
        monkeypatch.setattr(runtime, name, lambda *a, _n=name, **k: reached.append(_n))
    if hasattr(lease, "screen_replaced"):
        monkeypatch.setattr(lease, "screen_replaced", lambda *a, **k: reached.append("screen_replaced"))
    rpc("display.start")
    _take_over(rpc)
    rpc("display.start")
    rpc("display.stop", force=True)
    assert reached == []


def test_takeover_of_the_mac_names_no_core_screen(rpc):
    """v1.1.3 stores the screen a takeover was made on, and drops the takeover when that screen is gone."""
    from bots.desktop import lease, runtime
    if not hasattr(runtime, "screen_instance"):
        pytest.skip("this Hermes does not store the screen")
    rpc("display.start")
    assert runtime.screen_instance() is None
    _take_over(rpc)
    assert lease.get().screen is None


@pytest.mark.parametrize("attr,kwargs", [("start", {"wait_seconds": 3.5}), ("stop", {"still_due": lambda: False})])
def test_profile_that_did_not_opt_in_reaches_core_with_its_own_arguments(mbs, monkeypatch, attr, kwargs):
    from bots.desktop import runtime
    from hermes_plugins.macos_bot_screen import seams
    got, answer, real = [], object(), getattr(runtime, attr)

    def core(**kw):
        got.append(kw)
        return answer
    core.__signature__ = inspect.signature(real)
    monkeypatch.setattr(runtime, attr, core)
    undo = seams.apply()
    try:
        assert getattr(runtime, attr) is not core
        assert getattr(runtime, attr)(**kwargs) is answer
    finally:
        undo()
    assert got == [kwargs]
