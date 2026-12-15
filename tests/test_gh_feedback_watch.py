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
    assert 'f"{STORAGE}/z0-wt/z0int-sr-lanes/deploy/vllm-sr"' in text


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


def test_own_pr_changes_requested_with_downgraded_reason(tmp_path, monkeypatch):
    """12-14 BabylonJS#19378: GitHub downgrades reason from 'author' to 'comment' after we comment on
    our own PR, which hid Popov72's CHANGES_REQUESTED review as silent feedback."""
    mod = load(tmp_path, monkeypatch)
    # Direct classify with own_thread=True catches CHANGES_REQUESTED even when reason='comment'
    assert mod.classify("Two regressions are inline.", "CHANGES_REQUESTED", "comment", own_thread=True) == (
        "correction", "changes requested")
    # Third-party PR with reason='comment' and own_thread=False stays silent feedback
    assert mod.classify("Two regressions are inline.", "CHANGES_REQUESTED", "comment", own_thread=False) == (
        "feedback", "")

    calls = []

    def fake_get(path):
        calls.append(path)
        if path == "/repos/BabylonJS/Babylon.js/issues/19378":
            return 200, {}, {"user": {"login": "kvnloo"}}
        if path == "/repos/other/repo/issues/99":
            return 200, {}, {"user": {"login": "someone-else"}}
        if "/pulls/19378/reviews" in path:
            return 200, {}, [{
                "id": 6305154263, "submitted_at": "2026-12-11T19:34:30Z", "state": "CHANGES_REQUESTED",
                "user": {"login": "Popov72", "type": "User"}, "author_association": "CONTRIBUTOR",
                "html_url": "https://github.com/BabylonJS/Babylon.js/pull/19378#pullrequestreview-6305154263",
                "body": "Two regressions are inline.",
            }]
        if "/pulls/99/reviews" in path:
            return 200, {}, [{
                "id": 999, "submitted_at": "2026-12-11T19:34:30Z", "state": "CHANGES_REQUESTED",
                "user": {"login": "reviewer", "type": "User"}, "author_association": "MEMBER",
                "html_url": "https://github.com/other/repo/pull/99#pullrequestreview-999",
                "body": "Two regressions are inline.",
            }]
        return 200, {}, []

    monkeypatch.setattr(mod, "get", fake_get)
    own_cache = {}
    notif_ours = {
        "reason": "comment",
        "repository": {"full_name": "BabylonJS/Babylon.js"},
        "subject": {"title": "Release ComputeEffect", "url": "https://api.github.com/repos/BabylonJS/Babylon.js/pulls/19378"},
    }
    items, _ = mod.thread_items(notif_ours, mod.parse("2026-12-11T00:00:00Z"), own_threads=own_cache)
    assert len(items) == 1
    assert items[0]["own_thread"] is True
    assert items[0]["class"] == "correction"
    assert items[0]["hit"] == "changes requested"
    assert own_cache["BabylonJS/Babylon.js#19378"] is True

    # Repeat call uses own_threads cache without re-fetching /issues/19378
    calls.clear()
    mod.thread_items(notif_ours, mod.parse("2026-12-11T00:00:00Z"), own_threads=own_cache)
    assert "/repos/BabylonJS/Babylon.js/issues/19378" not in calls

    # Third-party PR stays feedback
    notif_other = {
        "reason": "comment",
        "repository": {"full_name": "other/repo"},
        "subject": {"title": "Someone else PR", "url": "https://api.github.com/repos/other/repo/pulls/99"},
    }
    other_items, _ = mod.thread_items(notif_other, mod.parse("2026-12-11T00:00:00Z"), own_threads=own_cache)
    assert len(other_items) == 1
    assert other_items[0]["own_thread"] is False
    assert other_items[0]["class"] == "feedback"


def test_maintainer_nudge_classified_as_correction(tmp_path, monkeypatch):
    """12-14 BabylonJS#19378: 'Up @kvnloo' three days running must alert, not vanish as feedback."""
    mod = load(tmp_path, monkeypatch)
    assert mod.classify("Up @kvnloo", None, "mention")[0] == "correction"
    assert mod.classify("bump @kvnloo", None, "mention")[0] == "correction"
    assert mod.classify("Friendly ping @kvnloo", None, "mention")[0] == "correction"
    assert mod.classify("Any updates?", None, "author")[0] == "correction"
    assert mod.classify("Still working on this?", None, "comment", own_thread=True)[0] == "correction"
    # Unattributed nudge to someone else stays silent feedback
    assert mod.classify("Up @otherperson", None, "comment", own_thread=False)[0] == "feedback"


def test_compute_owed_filters_closed_and_answered_threads(tmp_path, monkeypatch):
    mod = load(tmp_path, monkeypatch)
    log = tmp_path / "feedback.jsonl"
    now_iso = mod.iso(mod.now())
    rows = [
        {"id": "review:1", "at": now_iso, "repo": "BabylonJS/Babylon.js", "number": 19378, "title": "ComputeEffect",
         "reason": "comment", "kind": "review", "author": "Popov72", "class": "feedback",
         "review_state": "CHANGES_REQUESTED", "url": "https://github.com/BabylonJS/Babylon.js/pull/19378#r1",
         "body": "Two regressions are inline."},
        {"id": "comment:2", "at": now_iso, "repo": "BabylonJS/Babylon.js", "number": 19378, "title": "ComputeEffect",
         "reason": "mention", "kind": "comment", "author": "deltakosh", "class": "feedback",
         "review_state": None, "url": "https://github.com/BabylonJS/Babylon.js/pull/19378#c2",
         "body": "Up @kvnloo"},
        {"id": "comment:3", "at": now_iso, "repo": "foo/closed-pr", "number": 10, "title": "Closed",
         "reason": "author", "kind": "comment", "author": "maint", "class": "correction",
         "review_state": None, "url": "https://github.com/foo/closed-pr/pull/10#c3", "body": "Up @kvnloo"},
        {"id": "comment:4", "at": now_iso, "repo": "kvnloo/private", "number": 5, "title": "Own repo",
         "reason": "author", "kind": "comment", "author": "friend", "class": "correction",
         "review_state": None, "url": "https://github.com/kvnloo/private/pull/5#c4", "body": "Up @kvnloo"},
    ]
    log.write_text("\n".join(_json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(mod, "LOG", log)
    monkeypatch.setattr(mod, "_thread_answered_live", lambda repo, num, ts: repo == "foo/closed-pr")
    owed = mod.compute_owed(days=14, upstream_only=True, live=True)
    assert len(owed) == 1
    assert owed[0]["repo"] == "BabylonJS/Babylon.js"
    assert owed[0]["number"] == 19378
    assert owed[0]["changes_requested"] is True
    assert owed[0]["priority"] == 1


def test_standalone_install_without_private_overlay_imports_cleanly(tmp_path):
    """When installed into ~/.local/bin/gh-feedback-watch without private_overlay.py next to it,
    the script must still import cleanly on macOS Studio launchd."""
    import shutil
    dst = tmp_path / "gh-feedback-watch"
    shutil.copy2(SCRIPT, dst)
    loader = importlib.machinery.SourceFileLoader("gh_feedback_watch_standalone", str(dst))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    assert mod.STORAGE
