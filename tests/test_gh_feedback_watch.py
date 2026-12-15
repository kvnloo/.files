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


# ---- Invariant tests (12-14): zero silent notify drops, sink health, token redaction, owed accuracy ----
NOTIFY_SCRIPT = ROOT / "scripts/z0-phone-notify"


def _assert_no_live_paths(text: str, scratch: Path):
    live_markers = (
        str(Path.home() / ".local/state/asks/tg"),
        str(Path.home() / ".z0int/state/gh-feedback"),
        str(Path.home() / ".hermes"),
    )
    for m in live_markers:
        assert m not in text or str(scratch) in text, f"live path leaked into test run: {m}"


def test_z0_phone_notify_dryrun_guard_and_token_redaction(tmp_path):
    """Rule: tests never touch live credential/state files; prove guard catches live-path leak and redacts tokens."""
    import os
    import subprocess
    fake_tg = tmp_path / "tg"
    fake_tg.mkdir()
    fake_tok = "123456789:FAKE_TOKEN_ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    (fake_tg / "bot-token").write_text(fake_tok + "\n")
    (fake_tg / "chat-id").write_text("999999999\n")

    env = dict(os.environ, Z0_TG_DIR=str(fake_tg), Z0_NOTIFY_DRYRUN="1", CIRCADIAN_CLASS="decision")
    r = subprocess.run(["/opt/homebrew/bin/python3", str(NOTIFY_SCRIPT), "gh-feedback", "GH correction", "Up @kvnloo"],
                       capture_output=True, text=True, env=env, timeout=15)
    assert r.returncode == 0, r.stderr
    assert "Z0_NOTIFY_ARGV " in r.stdout
    assert fake_tok not in r.stdout + r.stderr
    _assert_no_live_paths(r.stdout, tmp_path)
    plan = _json.loads(r.stdout.split("Z0_NOTIFY_ARGV ", 1)[1])
    assert plan["sink"] == "asks-tg"
    assert plan["tg_dir"] == str(fake_tg)

    # Mutation proof: guard rejects a payload pointing at the live asks/tg directory
    leaked = _json.dumps({"tg_dir": str(Path.home() / ".local/state/asks/tg")})
    with pytest.raises(AssertionError, match="live path leaked"):
        _assert_no_live_paths(leaked, tmp_path)

    # --check succeeds on scratch tg_dir and fails when both sinks are missing
    chk_ok = subprocess.run(["/opt/homebrew/bin/python3", str(NOTIFY_SCRIPT), "--check"],
                            capture_output=True, text=True,
                            env=dict(os.environ, Z0_TG_DIR=str(fake_tg), Z0_HERMES_BIN=str(tmp_path / "no-hermes")),
                            timeout=15)
    assert chk_ok.returncode == 0
    assert fake_tok not in chk_ok.stdout + chk_ok.stderr

    bad_hermes = tmp_path / "bad-hermes"
    bad_hermes.write_text("#!/bin/sh\necho 'no targets found' >&2\nexit 1\n")
    bad_hermes.chmod(0o755)
    chk_fail = subprocess.run(["/opt/homebrew/bin/python3", str(NOTIFY_SCRIPT), "--check"],
                              capture_output=True, text=True,
                              env=dict(os.environ, Z0_TG_DIR=str(tmp_path / "missing-tg"), Z0_HERMES_BIN=str(bad_hermes)),
                              timeout=15)
    assert chk_fail.returncode == 1


def test_notify_failure_records_receipt_and_trips_doctor_invariant(tmp_path, monkeypatch, capsys):
    """Invariant I-3 & I-4: a failing notifier must never vanish silently; receipt + doctor catch it."""
    mod = load(tmp_path, monkeypatch)
    monkeypatch.setattr(mod, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(mod, "LOG", tmp_path / "feedback.jsonl")
    monkeypatch.setattr(mod, "BACKOFF", tmp_path / "BACKOFF.json")
    monkeypatch.setattr(mod, "DIGEST", tmp_path / "digest.md")
    monkeypatch.setattr(mod, "RECEIPTS", tmp_path / "notify_receipts.jsonl")

    # Failing notifier (reproduces broken `hermes -p tek send -t telegram`!)
    bad_notify = tmp_path / "z0-phone-notify"
    bad_notify.write_text("#!/bin/sh\nif [ \"$1\" = \"--check\" ]; then echo 'no telegram' >&2; exit 1; fi\necho 'no targets found' >&2\nexit 1\n")
    bad_notify.chmod(0o755)
    monkeypatch.setattr(mod, "NOTIFY", bad_notify)
    mod.save(mod.STATE, {"last_poll": mod.iso(mod.now()), "last_sla_check": mod.iso(mod.now()),
                         "own_threads": {"BabylonJS/Babylon.js#19378": True}})

    item = {
        "id": "comment:7615938576", "at": mod.iso(mod.now()), "repo": "someorg/repo", "number": 19378,
        "title": "ComputeEffect", "reason": "author", "kind": "comment", "author": "maint",
        "author_association": "MEMBER", "own_thread": True, "class": "complaint",
        "hit": "low-effort", "review_state": None,
        "url": "https://github.com/someorg/repo/pull/19378#c1", "body": "This looks like low-effort AI.",
    }
    mod.record([item], ping=True)
    err = capsys.readouterr().err
    assert "NOTIFY_FAILED someorg/repo#19378" in err
    receipts = [_json.loads(l) for l in (tmp_path / "notify_receipts.jsonl").read_text().splitlines()]
    assert len(receipts) == 1 and receipts[0]["ok"] is False and receipts[0]["rc"] == 1
    assert "no targets found" in receipts[0]["err"]

    # Regular keyword `correction` MUST NOT ping in real time (waits for >=4h SLA)
    corr_item = dict(item, id="comment:7726325359", repo="c0wb0yp0tat0/the-elephant", number=3,
                     class_="correction", **{"class": "correction", "hit": "wrong"})
    corr_item.pop("class_", None)
    mod.record([corr_item], ping=True)
    assert len((tmp_path / "notify_receipts.jsonl").read_text().splitlines()) == 1

    # Doctor must report FAILED on BOTH notify_sink_ready and notify_delivery_healthy
    rep = mod.check_invariants()
    assert rep["ok"] is False
    assert rep["invariants"]["notify_sink_ready"]["ok"] is False
    assert rep["invariants"]["notify_delivery_healthy"]["ok"] is False

    # Now swap in a healthy notifier -> subsequent complaint notify succeeds and clears notify_failed
    good_notify = tmp_path / "z0-phone-notify-ok"
    good_notify.write_text("#!/bin/sh\necho '{\"ok\": true}'\nexit 0\n")
    good_notify.chmod(0o755)
    monkeypatch.setattr(mod, "NOTIFY", good_notify)
    item2 = dict(item, id="comment:7715024133")
    mod.record([item2], ping=True)
    rep2 = mod.check_invariants()
    assert rep2["ok"] is True, rep2


def test_owed_resolves_member_approved_pr_and_flags_unverified_cache(tmp_path, monkeypatch):
    """Invariant I-5: member-approved PR (neovim#43178) is resolved; ghcache outage marks live_verified=False."""
    mod = load(tmp_path, monkeypatch)

    def fake_get(path):
        if path == "/repos/neovim/neovim/issues/43178":
            return 200, {}, {"state": "open", "user": {"login": "kvnloo"}, "pull_request": {}}
        if path == "/repos/neovim/neovim/pulls/43178":
            return 200, {}, {"head": {"sha": "86131207f98de99aebdc97f2785f3a089efb7191"}}
        if path == "/repos/neovim/neovim/commits/86131207f98de99aebdc97f2785f3a089efb7191":
            return 200, {}, {"commit": {"committer": {"date": "2026-12-11T08:00:00Z"}}}
        if "/pulls/43178/reviews" in path:
            return 200, {}, [{
                "state": "APPROVED", "author_association": "MEMBER",
                "submitted_at": "2026-12-14T04:04:12Z",
                "commit_id": "86131207f98de99aebdc97f2785f3a089efb7191",
            }]
        return 200, {}, []

    monkeypatch.setattr(mod, "get", fake_get)
    assert mod._thread_answered_live("neovim/neovim", 43178, "2026-12-11T09:23:24Z") is True

    # Cache outage returns None -> compute_owed sets live_verified=False instead of pretending it was verified
    log = tmp_path / "feedback.jsonl"
    now_iso = mod.iso(mod.now())
    log.write_text(_json.dumps({
        "id": "comment:1", "at": now_iso, "repo": "foo/bar", "number": 1, "title": "T",
        "reason": "author", "kind": "comment", "author": "m", "class": "correction",
        "review_state": None, "url": "https://github.com/foo/bar/pull/1#c1", "body": "Up @kvnloo",
    }) + "\n")
    monkeypatch.setattr(mod, "LOG", log)
    monkeypatch.setattr(mod, "_thread_answered_live", lambda *a: None)
    items = mod.compute_owed(days=14, upstream_only=True, live=True)
    assert len(items) == 1 and items[0]["live_verified"] is False


def test_sla_alert_threshold_dedup_cache_and_retrigger(tmp_path, monkeypatch):
    """Invariant I-6: 4h inbox SLA alerts ONLY live-verified P0-P2 upstream blockers >=4h,
    caches resolved threads (0 repeat API calls), deduplicates within 24h, and re-alerts on a new reply."""
    from datetime import timedelta
    mod = load(tmp_path, monkeypatch)
    monkeypatch.setattr(mod, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(mod, "LOG", tmp_path / "feedback.jsonl")
    monkeypatch.setattr(mod, "RECEIPTS", tmp_path / "notify_receipts.jsonl")
    sent_log = tmp_path / "sent.txt"
    mock_notify = tmp_path / "z0-phone-notify"
    mock_notify.write_text(f"#!/bin/sh\necho \"CALL $1 | $2\" >> {sent_log}\nexit 0\n")
    mock_notify.chmod(0o755)
    monkeypatch.setattr(mod, "NOTIFY", mock_notify)

    t_old = mod.iso(mod.now() - timedelta(hours=6))
    t_fresh = mod.iso(mod.now() - timedelta(hours=1))
    rows = [
        # Should ALERT: >=4h, P1 CHANGES_REQUESTED, live open & unanswered
        {"id": "review:1", "at": t_old, "repo": "BabylonJS/Babylon.js", "number": 19378, "title": "ComputeEffect",
         "reason": "comment", "kind": "review", "author": "Popov72", "class": "correction", "own_thread": True,
         "review_state": "CHANGES_REQUESTED", "url": "https://github.com/BabylonJS/Babylon.js/pull/19378#r1",
         "body": "Two regressions are inline."},
        # Should SKIP: only 1h old (< 4h SLA)
        {"id": "review:2", "at": t_fresh, "repo": "langchain-ai/design-agent", "number": 104, "title": "exit code",
         "reason": "author", "kind": "review", "author": "amal", "class": "correction", "own_thread": True,
         "review_state": "CHANGES_REQUESTED", "url": "https://github.com/langchain-ai/design-agent/pull/104#r2",
         "body": "One change before merge"},
        # Should SKIP & cache in sla_resolved: already answered/approved
        {"id": "comment:3", "at": t_old, "repo": "neovim/neovim", "number": 43178, "title": "dir",
         "reason": "author", "kind": "comment", "author": "justinmk", "class": "complaint", "own_thread": True,
         "review_state": None, "url": "https://github.com/neovim/neovim/pull/43178#c3", "body": "low-effort AI"},
        # Should SKIP: ghcache unavailable (returns None -> live_verified=False)
        {"id": "comment:4", "at": t_old, "repo": "foo/cache-miss", "number": 7, "title": "miss",
         "reason": "mention", "kind": "comment", "author": "dev", "class": "correction", "own_thread": True,
         "review_state": None, "url": "https://github.com/foo/cache-miss/pull/7#c4", "body": "Up @kvnloo"},
        # Should SKIP: P3 plain feedback (not a blocker)
        {"id": "comment:5", "at": t_old, "repo": "foo/chatter", "number": 8, "title": "nice",
         "reason": "author", "kind": "comment", "author": "dev", "class": "feedback", "own_thread": True,
         "review_state": None, "url": "https://github.com/foo/chatter/pull/8#c5", "body": "Looks neat!"},
    ]
    (tmp_path / "feedback.jsonl").write_text("\n".join(_json.dumps(r) for r in rows) + "\n")

    live_calls = []

    def fake_live(repo, num, ts):
        live_calls.append((repo, num))
        if repo == "BabylonJS/Babylon.js":
            return False, True  # our own PR, open & unanswered
        if repo == "neovim/neovim":
            return True, True   # already answered/approved
        if repo == "derekross/omamobile":
            return False, False  # third-party PR with CHANGES_REQUESTED to someone else!
        if repo == "IfcOpenShell/IfcOpenShell":
            return False, False  # third-party PR with stale pre-12-11 complaint class in log!
        if repo == "bilawalsidhu/gods-eye-view":
            return False, False  # third-party PR thank-you note mentioning 'duplicate'
        return None, None        # cache unavailable

    # Also include third-party CHANGES_REQUESTED, stale pre-12-11 complaint, & thank-you note to prove 0 false alarms
    rows.extend([
        {"id": "review:7", "at": t_old, "repo": "derekross/omamobile", "number": 1354, "title": "other PR",
         "reason": "mention", "kind": "review", "author": "derekross", "class": "feedback", "own_thread": False,
         "review_state": "CHANGES_REQUESTED", "url": "https://github.com/derekross/omamobile/pull/1354#r7",
         "body": "Two points before merge."},
        {"id": "comment:8", "at": t_old, "repo": "IfcOpenShell/IfcOpenShell", "number": 10484, "title": "third-party",
         "reason": "comment", "kind": "comment", "author": "brunopostle", "class": "complaint", "own_thread": False,
         "review_state": None, "url": "https://github.com/IfcOpenShell/IfcOpenShell/pull/10484#c8",
         "body": "_Written with the help of an AI coding tool._ Looks good!"},
        {"id": "comment:9", "at": t_old, "repo": "bilawalsidhu/gods-eye-view", "number": 719, "title": "third-party thanks",
         "reason": "mention", "kind": "comment", "author": "daikaginza", "class": "correction", "own_thread": False,
         "review_state": None, "url": "https://github.com/bilawalsidhu/gods-eye-view/pull/719#c9",
         "body": "Thanks @kvnloo — good catch, fixed the duplicate entry in commit abc123."},
    ])
    (tmp_path / "feedback.jsonl").write_text("\n".join(_json.dumps(r) for r in rows) + "\n")

    monkeypatch.setattr(mod, "_thread_live_status", fake_live)

    # 1. First pass: alerts ONLY BabylonJS#19378 in 1 batched message, skips fresh/P3/third-party/stale-log
    res1 = mod.run_sla_alert(sla_hours=4.0, cooldown_hours=24.0, days=14, dry_run=False)
    assert res1["due_count"] == 1 and res1["sent"] is True
    assert res1["items"][0]["repo"] == "BabylonJS/Babylon.js"
    assert ("langchain-ai/design-agent", 104) not in live_calls  # pre-filtered before API call
    assert ("foo/chatter", 8) not in live_calls                  # P3 pre-filtered before API call
    assert ("IfcOpenShell/IfcOpenShell", 10484) not in live_calls  # re-classified as P3 feedback -> 0 API call!
    assert len(sent_log.read_text().splitlines()) == 1

    # 2. Immediate repeat pass: BabylonJS deduped (cooldown) AND neovim cached in sla_resolved (0 API calls for both!)
    live_calls.clear()
    res2 = mod.run_sla_alert(sla_hours=4.0, cooldown_hours=24.0, days=14, dry_run=False)
    assert res2["due_count"] == 0 and res2["sent"] is False
    assert ("BabylonJS/Babylon.js", 19378) not in live_calls
    assert ("neovim/neovim", 43178) not in live_calls
    assert len(sent_log.read_text().splitlines()) == 1

    # 3. New maintainer nudge arrives on BabylonJS#19378 and sits >=4h -> re-triggers alert!
    t_newer_old = mod.iso(mod.now() - timedelta(hours=5))
    rows.append({
        "id": "comment:6", "at": t_newer_old, "repo": "BabylonJS/Babylon.js", "number": 19378, "title": "ComputeEffect",
        "reason": "mention", "kind": "comment", "author": "deltakosh", "class": "correction", "own_thread": True,
        "review_state": None, "url": "https://github.com/BabylonJS/Babylon.js/pull/19378#c6", "body": "Up @kvnloo",
    })
    (tmp_path / "feedback.jsonl").write_text("\n".join(_json.dumps(r) for r in rows) + "\n")
    res3 = mod.run_sla_alert(sla_hours=4.0, cooldown_hours=24.0, days=14, dry_run=False)
    assert res3["due_count"] == 1 and res3["sent"] is True
    assert len(sent_log.read_text().splitlines()) == 2
