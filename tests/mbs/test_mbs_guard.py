"""Preflight guards (all-or-nothing drift refusal) and the unpatch path, on a pristine reviewed Hermes."""
import importlib
import inspect

import pytest

pytestmark = [pytest.mark.platforms("macos"), pytest.mark.patched_route]

SEAM_IDS = ["runtime.status", "runtime.start", "runtime.stop", "runtime.rfb_socket_path",
            "thumbnail.thumbnail_data_url", "display._bridge"]


@pytest.fixture
def seams(mbs):
    from hermes_plugins.macos_bot_screen import seams
    return seams


def _originals(seams):
    return {s.name: getattr(importlib.import_module(s.module), s.attr) for s in seams.SEAMS}


def _assert_untouched(seams, originals):
    assert seams.active() == []
    for s in seams.SEAMS:
        assert getattr(importlib.import_module(s.module), s.attr) is originals[s.name], s.name


def test_preflight_passes_on_a_pristine_reviewed_core(seams):
    assert seams.environment_reason() is None
    assert seams.seam_reason() is None
    assert seams.preflight() is None
    assert len(seams.SEAMS) == 6


def test_fingerprints_are_the_shipped_ones(seams):
    core = seams.matched_core()
    assert core in seams.CORES and all(len(c.sha256) == len(seams.SEAMS) for c in seams.CORES)
    for s, sha256 in zip(seams.SEAMS, core.sha256, strict=True):
        fn = getattr(importlib.import_module(s.module), s.attr)
        assert seams.fingerprint(fn) == sha256, s.name
        assert tuple(inspect.signature(fn).parameters) == s.params, s.name


def _drifted(kind, orig):
    if kind == "missing":
        return None
    if kind == "signature":
        if inspect.iscoroutinefunction(orig):
            async def drifted(ws, info, extra=None):
                return None
        else:
            def drifted(*, changed=True):
                return None
        return drifted
    # "source": same parameter names, different body -> only the sha256 can tell
    params = list(inspect.signature(orig).parameters.values())
    ns = {}
    sig = str(inspect.signature(orig)).split(" ->")[0]
    head = "async def" if inspect.iscoroutinefunction(orig) else "def"
    exec(f"{head} drifted{sig}:\n    return 'upstream changed this body'\n", {"Optional": None, "Path": None,
         "THUMB_MAX": (1, 1), "WebSocket": None, "Callable": None, "DesktopStatus": None}, ns)
    assert [p.name for p in params] == list(inspect.signature(ns["drifted"]).parameters)
    return ns["drifted"]


@pytest.mark.parametrize("kind", ["missing", "signature", "source"])
@pytest.mark.parametrize("index", range(6), ids=SEAM_IDS)
def test_any_single_seam_drift_refuses_everything(seams, mbs, fake_ctx, opt_in, monkeypatch, caplog, kind, index):
    opt_in()
    seam = seams.SEAMS[index]
    module = importlib.import_module(seam.module)
    replacement = _drifted(kind, getattr(module, seam.attr))
    if replacement is None:
        monkeypatch.delattr(module, seam.attr)
    else:
        monkeypatch.setattr(module, seam.attr, replacement)
    originals = {s.name: getattr(importlib.import_module(s.module), s.attr, None) for s in seams.SEAMS}
    reason = seams.preflight()
    assert reason and seam.name in reason, reason
    ctx = fake_ctx()
    with caplog.at_level("INFO", logger="hermes_plugins.macos_bot_screen"):
        mbs.register(ctx)
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1 and seam.name in warnings[0].getMessage(), [r.getMessage() for r in caplog.records]
    assert ctx.unload == []
    for s in seams.SEAMS:  # NOTHING applied, not even the seams listed before the drifted one
        assert getattr(importlib.import_module(s.module), s.attr, None) is originals[s.name], s.name
    assert seams.active() == []


@pytest.mark.parametrize("attr", ["start", "stop"])
def test_seams_from_two_reviewed_cores_refuse(seams, monkeypatch, attr):
    """Each source is a reviewed one, but start() and stop() come from different releases."""
    index = [s.attr for s in seams.SEAMS].index(attr)
    here = seams.matched_core()
    other = next(c for c in seams.CORES if c is not here)
    real, target = seams.fingerprint, seams._resolve(*seams.SEAMS[index][:2])[2]
    monkeypatch.setattr(seams, "fingerprint", lambda fn: other.sha256[index] if fn is target else real(fn))
    assert seams.matched_core() is None
    assert "do not all come from one reviewed Hermes" in seams.preflight()


def test_a_core_nobody_reviewed_refuses(seams, monkeypatch):
    """Negative control: with this Hermes' own fingerprints gone, the plugin must stay off (2.0.0 on v1.1.3)."""
    here = seams.matched_core()
    monkeypatch.setattr(seams, "CORES", tuple(c for c in seams.CORES if c is not here))
    assert "bots.desktop.runtime.start source drifted" in seams.preflight()


def test_call_site_drift_refuses(seams, monkeypatch):
    real = seams._source_text
    monkeypatch.setattr(seams, "_source_text",
                        lambda m: real(m).replace("_bd_runtime.rfb_socket_path()", "_bd_runtime.socket_path()"))
    assert "call site drifted: tui_gateway.methods_display" in seams.preflight()


def test_ws_auth_order_drift_refuses(seams, monkeypatch):
    from hermes_cli.web_routers import display
    real = inspect.getsource

    def fake(obj):
        text = real(obj)
        if obj is display.display_ws:  # pretend upstream moved the bridge before the sign-out check
            text = text.replace("    if _signed_out(ws, info):", "    await _bridge(ws, info)\n    if _signed_out(ws, info):")
            text = text.replace("        return\n    await _bridge(ws, info)\n", "        return\n")
        return text
    monkeypatch.setattr(seams.inspect, "getsource", fake)
    assert "Host/ticket/sign-out checks before _bridge" in (seams.seam_reason() or "")


def test_dependency_drift_refuses(seams, monkeypatch):
    from bots.desktop import lease
    monkeypatch.delattr(lease, "viewer_may_send_input")
    assert "dependency bots.desktop.lease.viewer_may_send_input" in seams.preflight()


def test_core_shipping_native_module_makes_plugin_step_aside(seams, monkeypatch):
    real = seams.importlib.util.find_spec
    monkeypatch.setattr(seams.importlib.util, "find_spec",
                        lambda name, *a: object() if name == "bots.desktop.native" else real(name, *a))
    assert "core already ships bots.desktop.native" in seams.preflight()


@pytest.mark.parametrize("case", ["linux", "host_child", "host_isolation"])
def test_environment_refusals(seams, monkeypatch, case):
    if case == "linux":
        monkeypatch.setattr(seams.sys, "platform", "linux")
        assert seams.preflight() == "macOS only"
    elif case == "host_child":
        monkeypatch.setenv("HERMES_PLUGIN_HOST_PROCESS", "1")
        assert "plugin-host child" in seams.preflight()
    else:
        from hermes_cli import plugin_isolation
        monkeypatch.setattr(plugin_isolation, "isolation_mode", lambda *a, **k: plugin_isolation.ISOLATION_HOST)
        assert "plugins.isolation is not in_process" in seams.preflight()


def test_apply_then_unpatch_restores_exact_originals(seams):
    originals = _originals(seams)
    undo = seams.apply()
    assert sorted(seams.active()) == sorted(s.name for s in seams.SEAMS)
    for s in seams.SEAMS:
        current = getattr(importlib.import_module(s.module), s.attr)
        assert current is not originals[s.name] and current.__wrapped__ is originals[s.name]
        assert tuple(inspect.signature(current).parameters) == s.params  # callers see the same signature
    assert seams.seam_reason() is None  # preflight sees through its own wrappers
    undo()
    _assert_untouched(seams, originals)
    undo()  # idempotent
    _assert_untouched(seams, originals)


def test_reload_never_stacks_or_clobbers(seams):
    originals = _originals(seams)
    undo_old = seams.apply()
    undo_new = seams.apply()  # e.g. a forced plugin reload that loads before the old unload runs
    for s in seams.SEAMS:
        assert getattr(importlib.import_module(s.module), s.attr).__wrapped__ is originals[s.name]
    undo_old()  # the stale owner must not remove the live wrappers
    assert len(seams.active()) == 6
    undo_new()
    _assert_untouched(seams, originals)


def test_failure_while_patching_rolls_back_everything(seams, monkeypatch):
    originals = _originals(seams)
    calls = []

    def flaky_setattr(owner, attr, value):
        calls.append(attr)
        if len(calls) == 4:
            raise RuntimeError("boom on the 4th seam")
        return setattr(owner, attr, value)
    monkeypatch.setattr(seams, "setattr", flaky_setattr, raising=False)
    with pytest.raises(RuntimeError, match="4th seam"):
        seams.apply()
    monkeypatch.undo()
    _assert_untouched(seams, originals)


def test_wrapper_construction_failure_patches_nothing(seams, monkeypatch):
    originals = _originals(seams)
    real = seams._wrappers

    def broken(v):
        makers = real(v)
        makers["_bridge"] = lambda orig: (_ for _ in ()).throw(RuntimeError("cannot wrap"))
        return makers
    monkeypatch.setattr(seams, "_wrappers", broken)
    with pytest.raises(RuntimeError, match="cannot wrap"):
        seams.apply()
    _assert_untouched(seams, originals)
