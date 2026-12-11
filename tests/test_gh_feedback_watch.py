"""gh-feedback-watch: the 60 s poll must never queue behind the slow followups command.

2026-11-15: `followups` held the one shared lock for 20+ min while its model call hung on a
router address that no longer existed, so 318 polls in 3 days died at their 240 s limit."""
import fcntl
import importlib.machinery
import importlib.util
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/gh-feedback-watch"


def load(tmp_path, monkeypatch):
    loader = importlib.machinery.SourceFileLoader("gh_feedback_watch", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    monkeypatch.setattr(mod, "DIR", tmp_path)
    return mod


def finishes(fn, secs=3.0) -> bool:
    t = threading.Thread(target=fn, daemon=True)
    t.start()
    t.join(secs)
    return not t.is_alive()


def test_poll_runs_while_followups_holds_its_lock(tmp_path, monkeypatch):
    mod = load(tmp_path, monkeypatch)
    ran = []
    monkeypatch.setattr(mod, "cmd_poll", lambda: ran.append("poll"))
    monkeypatch.setattr(mod, "cmd_followups", lambda: ran.append("followups"))
    mod.main(["followups"])  # creates whichever lock followups uses
    held = [p for p in tmp_path.iterdir() if p.name.endswith(".lock")]
    assert held, "followups takes a lock"
    with open(held[0], "w") as f:  # a long followups run in progress
        fcntl.flock(f, fcntl.LOCK_EX)
        assert finishes(lambda: mod.main(["poll"])), "poll waited on the followups lock"
    assert ran == ["followups", "poll"]


def test_two_polls_still_serialise(tmp_path, monkeypatch):
    mod = load(tmp_path, monkeypatch)
    monkeypatch.setattr(mod, "cmd_poll", lambda: None)
    mod.main(["poll"])
    with open(tmp_path / ".lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert not finishes(lambda: mod.main(["poll"]), 0.5), "timer and manual polls must not interleave"


def test_free_pool_comes_from_the_live_checkout():
    """The side worktree it imported from kept a dead ClusterIP after the k3s rebuild."""
    text = SCRIPT.read_text()
    assert "z0int-vllm-sr-turbo" not in text
    assert "/mnt/zer0models/z0-wt/z0int-sr-lanes/deploy/vllm-sr" in text


def test_followups_skips_a_line_poll_is_still_appending(tmp_path, monkeypatch):
    mod = load(tmp_path, monkeypatch)
    log = tmp_path / "feedback.jsonl"
    log.write_text('{"repo": "x/y", "number": 1, "at": "2026-11-15T00:00:00Z", "author": "a"}\n{"repo": "x/')
    monkeypatch.setattr(mod, "LOG", log)
    monkeypatch.setattr(mod, "FU_SEEN", tmp_path / "seen.json")
    monkeypatch.setattr(mod, "FU_UP", "none/none")  # no row matches: no API or model calls
    import sys, types
    monkeypatch.setitem(sys.modules, "free_pool", types.SimpleNamespace(FAST=[], fanout=None))
    mod.cmd_followups()  # must not raise on the torn last line


def _poll_with(mod, exc, last_ago):
    mod.save(mod.STATE, {"last_poll": mod.iso(mod.now() - last_ago)})
    def boom(*a, **k):
        raise exc
    mod.scan = boom
    try:
        mod.cmd_poll()
        return 0
    except SystemExit as e:
        return e.code


def test_budget_hold_is_a_quiet_skip_not_a_failed_unit(tmp_path, monkeypatch):
    """11-17 01:45: one ghcache 503 hold failed the unit and reddened the tape."""
    from datetime import timedelta
    mod = load(tmp_path, monkeypatch)
    monkeypatch.setattr(mod, "STATE", tmp_path / "state.json")
    assert _poll_with(mod, mod.CacheHold("held"), timedelta(minutes=5)) == 0


def test_a_hold_older_than_the_quiet_window_still_fails(tmp_path, monkeypatch):
    from datetime import timedelta
    mod = load(tmp_path, monkeypatch)
    monkeypatch.setattr(mod, "STATE", tmp_path / "state.json")
    assert _poll_with(mod, mod.CacheHold("held"), mod.HOLD_QUIET + timedelta(minutes=1)) not in (0, None)


def test_ghcache_unreachable_still_fails(tmp_path, monkeypatch):
    from datetime import timedelta
    mod = load(tmp_path, monkeypatch)
    monkeypatch.setattr(mod, "STATE", tmp_path / "state.json")
    assert _poll_with(mod, mod.CacheDown("refused"), timedelta(minutes=5)) not in (0, None)


# ---- target attribution (12-11): only replies aimed at kvnloo may become complaint/correction ----
import json as _json  # noqa: E402

import pytest  # noqa: E402

CASES = _json.loads((ROOT / "tests/fixtures/gh_feedback_watch_cases.json").read_text())


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_recorded_reply_fixture(case, tmp_path, monkeypatch):
    """Recorded payloads from the live feedback log (and gh for hotosm); 5 false positives, 3 true positives."""
    mod = load(tmp_path, monkeypatch)
    assert mod.attribution(case["reason"], case["body"]) == case["expect"]["attributed"]
    cls, _ = mod.classify(case["body"], None, case["reason"])
    assert cls == case["expect"]["class"]


def test_mention_is_bounded_and_case_insensitive(tmp_path, monkeypatch):
    mod = load(tmp_path, monkeypatch)
    assert mod.attribution("comment", "ping @KvnLoo please") == "mention"
    for text in ("@kvnloo-x this is AI slop", "mail me@kvnloo.com AI slop", "@kvnloobot AI slop"):
        assert mod.attribution("comment", text) is None, text
        assert mod.classify(text, None, "comment")[0] == "feedback"


def test_own_disclosure_is_not_a_complaint_even_on_our_thread(tmp_path, monkeypatch):
    mod = load(tmp_path, monkeypatch)
    body = "Thanks, merged the fix.\n\n_Written with the help of an AI coding tool._\n"
    assert mod.classify(body, None, "author") == ("feedback", "")
    assert mod.classify("Verification and write-up assisted by an AI coding tool.", None, "author")[0] == "feedback"
    # a verdict on us is not a disclosure
    assert mod.classify("this looks like AI slop, was it generated by an AI?", None, "author")[0] == "complaint"


def test_direct_reply_to_us_is_attributed(tmp_path, monkeypatch):
    mod = load(tmp_path, monkeypatch)
    assert mod.attribution("comment", "AI slop", reply_to_ours=True) == "reply"
    assert mod.classify("AI slop", None, "comment", True)[0] == "complaint"
    assert mod.classify("AI slop", None, "comment", False)[0] == "feedback"
