"""gh-feedback-watch: the 60 s poll must never queue behind the slow followups command.

2026-11-15: `followups` held the one shared lock for 20+ min while its model call hung on a
router address that no longer existed, so 318 polls in 3 days died at their 240 s limit."""
import fcntl
import importlib.machinery
import importlib.util
import io
import threading
import sys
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
    r = subprocess.run([sys.executable, str(NOTIFY_SCRIPT), "gh-feedback", "GH correction", "Up @kvnloo"],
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
    chk_ok = subprocess.run([sys.executable, str(NOTIFY_SCRIPT), "--check"],
                            capture_output=True, text=True,
                            env=dict(os.environ, Z0_TG_DIR=str(fake_tg), Z0_HERMES_BIN=str(tmp_path / "no-hermes")),
                            timeout=15)
    assert chk_ok.returncode == 0
    assert fake_tok not in chk_ok.stdout + chk_ok.stderr

    bad_hermes = tmp_path / "bad-hermes"
    bad_hermes.write_text("#!/bin/sh\necho 'no targets found' >&2\nexit 1\n")
    bad_hermes.chmod(0o755)
    chk_fail = subprocess.run([sys.executable, str(NOTIFY_SCRIPT), "--check"],
                              capture_output=True, text=True,
                              env=dict(os.environ, Z0_TG_DIR=str(tmp_path / "missing-tg"), Z0_HERMES_BIN=str(bad_hermes)),
                              timeout=15)
    assert chk_fail.returncode == 1


def test_notify_failure_records_receipt_and_trips_doctor_invariant(tmp_path, monkeypatch, capsys):
    """Invariant I-3 & I-4: a failing notifier must never vanish silently; receipt + doctor catch it."""
    mod = load(tmp_path, monkeypatch)
    mod.now = lambda: mod.parse("2026-12-15T16:00:00Z")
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


def inbox(tmp_path, monkeypatch):
    m = load(tmp_path, monkeypatch)
    for name in ("LOG", "OWED", "STATE", "RECEIPTS", "BACKOFF", "DIGEST", "NOTIFY"):
        monkeypatch.setattr(m, name, tmp_path / name)
    # The pagination fixtures below are written as 100-row pages; production uses smaller ones.
    assert m.SEARCH_PAGE <= 50
    monkeypatch.setattr(m, "SEARCH_PAGE", 100)
    m.now = lambda: m.parse("2026-12-16T00:16:00Z")
    m.NOTIFY.write_text("#!/bin/sh\necho sent >> " + str(tmp_path / "sent") + "\n")
    m.NOTIFY.chmod(0o755)
    return m


def pr(number=1, bump=True):
    url = f"https://github.com/org/project/pull/{number}"
    event = dict(id="r", url=url + "#review", author=dict(login="dev", __typename="User"),
                 authorAssociation="CONTRIBUTOR", createdAt="2026-10-01T02:00:00Z",
                 body="Please fix this", state="CHANGES_REQUESTED", commit={"oid": "a"*40})
    comment = dict(event, id="c", createdAt="2026-12-15T22:51:35Z", body="Up @kvnloo", url=url+"#issuecomment-1")
    comment.pop("state")
    return dict(id=str(number), number=number, title="Fix", url=url, state="OPEN", headRefOid="a"*40,
                author={"login":"kvnloo"}, reviewDecision="CHANGES_REQUESTED", isDraft=False,
                comments=dict(nodes=[comment] if bump else []), reviews=dict(nodes=[event]),
                reviewThreads=dict(nodes=[]), commits=dict(nodes=[dict(commit=dict(committedDate="2026-09-30T01:00:00Z"))]))


def feed(m, *prs):
    m.open_prs = lambda: list(prs)


def test_sla_new_bump_stale_cache_and_cooldown(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    p = pr()
    feed(m, p)
    key = "org/project#1"
    stamp = p["comments"]["nodes"][0]["createdAt"]
    m.save(m.STATE, {"sla_resolved": {key: stamp}, "sla_alerted": {key: {
        "at": stamp, "latest_at": stamp, "event_id": "earlier"}}})
    assert m.run_sla_alert()["sent"]
    assert m.run_sla_alert()["due_count"] == 0
    p["comments"]["nodes"][0]["id"] = "same-second-new-id"
    assert m.run_sla_alert()["sent"]
    m.now = lambda: m.parse("2026-12-17T00:17:00Z")
    assert m.run_sla_alert()["sent"]
    assert len((tmp_path / "sent").read_text().splitlines()) == 3


def test_sla_only_marks_delivered_rows_and_respects_quiet(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    feed(m, *(pr(i, False) for i in range(1, 11)))
    m.now = lambda: m.parse("2026-12-16T05:01:00Z")
    result = m.run_sla_alert()
    assert result["due_count"] == 10 and not result["sent"] and result["quiet"]
    assert not m.RECEIPTS.exists()
    m.now = lambda: m.parse("2026-12-16T14:00:00Z")
    assert m.run_sla_alert()["sent"]
    assert len(m.load(m.STATE, {})["sla_alerted"]) == 8
    assert m.run_sla_alert(dry_run=True)["due_count"] == 2


def test_unverified_is_not_zero(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    def down():
        raise m.CacheDown("held")
    m.open_prs = down
    with pytest.raises(m.CacheDown):
        m.run_sla_alert(dry_run=True)


def test_no_third_party_or_sleep_pings(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    row = dict(id="c", at=m.iso(m.now()), repo="org/project", number=1, body="AI slop",
               author="dev", hit="AI slop", url=pr()["url"], own_thread=False, **{"class": "complaint"})
    m.record([row], True)
    m.now = lambda: m.parse("2026-12-16T06:00:00Z")
    m.record([dict(row, own_thread=True, id="d")], True)
    assert not m.RECEIPTS.exists()
    assert "org/project" in m.load(m.BACKOFF, {})


def test_inbox_triage_dedup_and_backoff(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    feed(m, pr())
    created = []
    m.create_card = lambda item, key: created.append(key) or "t_example"
    items = m.upstream_items()
    assert m.triage(items, True)["planned"] and not created
    m.save(m.BACKOFF, {"org/project":{"items":[]}})
    assert not m.triage(items, False)["created"]
    m.save(m.BACKOFF, {})
    assert m.triage(items, False)["created"]
    assert not m.triage(items, False)["created"] and len(created) == 1


def test_sla_alert_threshold_dedup_cache_and_retrigger(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    stale = pr(1, False)
    new = pr(2, False)
    new["reviews"]["nodes"][0]["createdAt"] = "2026-12-15T23:59:00Z"
    other = dict(pr(3), author={"login": "another-user"})
    merged = dict(pr(4), state="MERGED")
    approved = dict(pr(5, False), reviewDecision="APPROVED")
    approved["reviews"]["nodes"] = []
    answered = dict(pr(6), reviewDecision=None)
    answered["comments"]["nodes"].append(dict(answered["comments"]["nodes"][0],
                                             author={"login": "kvnloo"}, createdAt="2026-12-15T23:40:00Z"))
    feed(m, stale, new, other, merged, approved, answered)
    first = m.run_sla_alert()
    assert first["sent"] and [i["number"] for i in first["items"]] == [1]
    assert first["suppressed"][0]["reason"] == "within SLA"
    assert not m.run_sla_alert()["sent"]
    new["comments"] = pr()["comments"]
    new["comments"]["nodes"][0]["createdAt"] = "2026-12-16T00:15:00Z"
    assert m.run_sla_alert()["items"][0]["number"] == 2


def test_snapshot_batches_bypass_poll_lock_and_refresh_new_events(tmp_path, monkeypatch, capsys):
    m = inbox(tmp_path, monkeypatch)
    p = dict(pr(), updatedAt="2026-12-16T00:15:00Z")
    for k in ("comments", "reviews", "reviewThreads"):
        p[k]["totalCount"] = len(p[k]["nodes"])
    calls = []

    def fetch(path, deadline, query=None):
        assert 0 < deadline - m.time.monotonic() <= m.INBOX_BUDGET_S
        if not query:
            return {"total_count": 1, "items": [{"node_id": p["id"], "updated_at": p["updatedAt"],
                                                 "html_url": p["url"]}]}
        calls.append(query)
        return {"data": {"nodes": [p]}}

    m.inbox_fetch = fetch
    with (tmp_path / ".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert finishes(lambda: m.main(["owed", "--upstream-only", "--json"]))
    assert _json.loads(capsys.readouterr().out)[0]["event_id"] == "c"
    assert m.upstream_items()[0]["pending"] and len(calls) == 2
    p["state"] = "CLOSED"
    assert m.upstream_items() == [] and m.upstream_items() == [] and len(calls) == 3
    m.LOG.write_text(_json.dumps({"at": m.iso(m.now()), "url": p["url"], "own_thread": True}))
    assert m.upstream_items() == [] and len(calls) == 4


def test_owed_incomplete_search_and_timeout_fail_closed(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    fetch = m.inbox_fetch
    m.inbox_fetch = lambda *a: {"total_count": 3, "items": []}
    with pytest.raises(m.CacheDown, match="pagination"):
        m.open_prs()
    with pytest.raises(m.CacheDown, match="time budget"):
        fetch("/unused", 0)


def test_full_field_detail_queries_stay_small(tmp_path, monkeypatch):
    """A 40-PR full-field query runs past GitHub's 10 s GraphQL limit (502)."""
    m = inbox(tmp_path, monkeypatch)
    prs = {str(n): pr(n) for n in range(1, 26)}
    for p in prs.values():
        for k in ("comments", "reviews", "reviewThreads"):
            p[k]["totalCount"] = len(p[k]["nodes"])
    sizes = []
    def fetch(path, deadline, query=None):
        if not query:
            rows = [dict(node_id=k, html_url=p["url"], updated_at="x") for k, p in prs.items()]
            return {"total_count": len(rows), "items": rows}
        ids = _json.loads(query[query.index("["):query.index("]") + 1])
        sizes.append(len(ids))
        return {"data": {"nodes": [dict(prs[i], updatedAt="x") for i in ids]}}
    m.inbox_fetch = fetch
    assert len(m.open_prs()) == 25
    assert sorted(sizes) == [5, 10, 10]


@pytest.mark.parametrize("failures,ok", [(1, True), (2, False)])
def test_inbox_request_is_retried_once(tmp_path, monkeypatch, failures, ok):
    m = inbox(tmp_path, monkeypatch)
    calls = []

    class Response(io.BytesIO):
        headers = {}

    def urlopen(req, timeout):
        calls.append(req)
        if len(calls) <= failures:
            raise m.urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", {}, None)
        return Response(b'{"data": 1}')

    monkeypatch.setattr(m.urllib.request, "urlopen", urlopen)
    deadline = m.time.monotonic() + 30
    if ok:
        assert m.inbox_fetch("/graphql", deadline, "{x}") == {"data": 1}
    else:
        with pytest.raises(m.CacheDown, match="503"):
            m.inbox_fetch("/graphql", deadline, "{x}")
    assert len(calls) == 2


def test_responses_head_update_bot_policy_and_nudge_without_review(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    p = pr(1, False)
    p["commits"]["nodes"][0]["commit"]["committedDate"] = "2026-12-12T01:00:00Z"
    p["headRefOid"] = "b"*40
    assert m.pr_item(p)["updated_after_review"]
    p["comments"] = pr()["comments"]
    p["reviewDecision"] = None
    p["reviews"]["nodes"] = []
    assert m.pr_item(p)["bump"]
    p["comments"]["nodes"][0]["author"]["__typename"] = "Bot"
    assert m.pr_item(p) is None
    p["comments"] = pr()["comments"]
    p["comments"]["nodes"][0]["body"] = "Please sign the CLA."
    feed(m, p)
    assert m.triage(m.upstream_items(), True)["owner"] == [p["url"]]
    assert m.run_sla_alert()["sent"]
    m.now = lambda: m.parse("2026-12-19T00:17:00Z")
    assert not m.run_sla_alert()["sent"]


def test_already_delivered_complaint_visible_without_second_push(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    p = pr()
    feed(m, p)
    m.save(m.BACKOFF, {"org/project": {"items": [{"url": p["comments"]["nodes"][0]["url"]}]}})
    m.RECEIPTS.write_text(_json.dumps({"repo":"org/project", "number":1, "id":"comment:1", "ok":True}))
    res = m.run_sla_alert()
    assert not res["sent"] and "org/project" in res["backoff"]
    assert m.upstream_items()[0]["backoff"]


def test_poll_new_human_event_bypasses_interval(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    m.save(m.STATE, {"last_poll": m.iso(m.now()), "last_sla_check": m.iso(m.now())})
    m.scan = lambda *a, **k: [dict(id="fresh", own_thread=True, url=pr()["url"], body="Up @kvnloo")]
    calls = []
    m.run_sla_alert = lambda **kw: calls.append(kw)
    m.cmd_poll()
    assert len(calls) == 1


def test_card_body_exact_metadata_no_raw_review(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    item = m.pr_item(pr())
    commands = []
    def run(cmd, **kw):
        commands.append(cmd)
        return m.subprocess.CompletedProcess(cmd, 0, '{"id":"t_example"}')
    monkeypatch.setattr(m.subprocess, "run", run)
    assert m.create_card(item, "event-key") == "t_example"
    cmd = commands[0]
    body = cmd[cmd.index("--body") + 1]
    assert all(x in body for x in (item["url"], item["head"], "boat.dev"))
    assert item["latest_body"] not in body
    assert cmd[cmd.index("--assignee") + 1] == "poteto"
    assert cmd[cmd.index("--idempotency-key") + 1] == "event-key"


def test_rolling_search_pages_use_stable_order_and_cover_new_tail(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    def fetch(path, deadline, query=None):
        if query:
            ids = _json.loads(query.split("ids:")[1].split(")")[0])
            nodes = []
            for key in ids:
                p = dict(pr(int(key)), updatedAt="2026-12-15T22:51:35Z", state="CLOSED")
                for name in ("comments", "reviews", "reviewThreads"):
                    p[name]["totalCount"] = len(p[name]["nodes"])
                nodes.append(p)
            return {"data": {"nodes": nodes}}
        assert "sort=created&order=asc" in path
        first = path.endswith("page=1")
        ids = range(1, 101) if first else (101, 102)
        return {"total_count": 101 if first else 102,
                "items": [{"node_id": str(i), "html_url": pr(i)["url"]} for i in ids]}
    m.inbox_fetch = fetch
    assert len(m.open_prs()) == 102


def test_failed_card_retries_without_replaying_success(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    feed(m, pr(), pr(2))
    items = m.upstream_items()
    def fail_one(item, key):
        if item["number"] == 1:
            raise OSError("busy")
        return "t_2"
    m.create_card = fail_one
    first = m.triage(items, False)
    assert len(first["failed"]) == 1 and first["created"] == ["t_2"]
    m.create_card = lambda it, key: "t_1"
    second = m.triage(items, False)
    assert len(second["duplicate"]) == 1 and second["created"] == ["t_1"]


def test_new_bump_does_not_reuse_card_or_notify_unrelated_person(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    p = dict(pr(), reviewDecision=None)
    p["reviews"]["nodes"] = []
    feed(m, p)
    m.create_card = lambda it, key: key
    first = m.triage(m.upstream_items(), False)["created"]
    comment = p["comments"]["nodes"][0]
    comment["id"] = "next"
    second = m.triage(m.upstream_items(), False)["created"]
    assert first and second and first != second
    comment["body"] = "Up @someone-else"
    assert not m.run_sla_alert(dry_run=True)["due_count"]


def search_fixture(m, pages):
    def fetch(path, deadline, query=None):
        if query:
            ids = _json.loads(query.split("ids:")[1].split(")")[0])
            nodes = [dict(pr(int(key)), updatedAt="2026-12-15T22:51:35Z") for key in ids]
            for p in nodes:
                for name in ("comments", "reviews", "reviewThreads"):
                    p[name]["totalCount"] = len(p[name]["nodes"])
            return {"data": {"nodes": nodes}}
        params = m.urllib.parse.parse_qs(m.urllib.parse.urlsplit(path).query)
        page = int(params["page"][0])
        order = params["order"][0]
        total, ids = pages(page, order)
        return {"total_count": total, "items": [
            {"node_id": str(i), "html_url": pr(i)["url"], "updated_at": m.iso(m.now())} for i in ids]}
    m.inbox_fetch = fetch


@pytest.mark.parametrize("start,end", [(315, 318), (299, 301), (318, 315)])
def test_cached_search_reconciles_drift_and_new_tail(tmp_path, monkeypatch, start, end):
    m = inbox(tmp_path, monkeypatch)

    def pages(n, order):
        # An independently cached last page still has the old total and tail.
        total = start if order == "asc" and n in (1, 4) else end
        ids = list(range(1, total + 1))
        if order == "desc":
            ids.reverse()
        return total, ids[(n-1)*100:n*100]

    search_fixture(m, pages)
    rows = m.open_prs()
    assert len(rows) == len({p["id"] for p in rows})
    assert {p["number"] for p in rows} >= set(range(1, end + 1))


def test_refuse_short_duplicate_or_over_limit_search_pages(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    for pages in (lambda n, order: (315, range(100)),
                  lambda n, order: (1001, range(100)),
                  lambda n, order: (2, [1, 1]),
                  lambda n, order: (2, [1])):
        search_fixture(m, pages)
        with pytest.raises(m.CacheDown):
            m.open_prs()
    assert not m.OWED.exists()


def normal_reply(kind="review", role="MEMBER", body="Can you add a test?", hours=5):
    p = dict(pr(1, False), reviewDecision=None)
    event = p["reviews"]["nodes"][0]
    event.update(state="COMMENTED", authorAssociation=role, body=body,
                 createdAt=f"2026-12-15T{24-hours:02d}:16:00Z")
    if kind == "issue":
        event.pop("state")
        p["comments"]["nodes"] = [event]
        p["reviews"]["nodes"] = []
    return p


@pytest.mark.parametrize("kind,role", [("review", "MEMBER"), ("issue", "OWNER"),
                                       ("issue", "COLLABORATOR")])
def test_ordinary_maintainer_ask_alerts_and_dispatches_once(tmp_path, monkeypatch, kind, role):
    m = inbox(tmp_path, monkeypatch)
    p = normal_reply(kind, role)
    feed(m, p)
    items = m.upstream_items()
    assert [r["tag"] for r in m.run_sla_alert(dry_run=True)["items"]] == ["COMMENT"]
    assert items[0]["needs_reply"] and items[0]["priority"] == 2
    m.create_card = lambda it, key: key
    assert m.triage(items, False)["created"] == ["gh-feedback:org/project#1:r"]
    assert m.triage(items, False)["duplicate"] == ["gh-feedback:org/project#1:r"]
    m.save(m.BACKOFF, {"org/project": {"items": []}})
    assert m.triage(items, True)["owner"] == [p["url"]]


def test_nonmaintainer_grace_and_unrelated_replies(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    p = normal_reply(role="CONTRIBUTOR")
    feed(m, p)
    assert m.run_sla_alert(dry_run=True)["suppressed"][0]["reason"] == "within SLA"
    m.now = lambda: m.parse("2026-12-16T07:16:00Z")
    assert m.run_sla_alert(dry_run=True)["due_count"] == 1
    for text in ("@other could you review this?", "Thanks, LGTM!", "@ci please test"):
        assert not m.pr_item(normal_reply(body=text))
    event = p["reviews"]["nodes"][0]
    p["comments"]["nodes"] = [dict(event, body="Thanks!", createdAt="2026-12-15T23:59:00Z")]
    assert m.pr_item(p)["event_id"] == event["id"]
    p["comments"]["nodes"][0]["author"] = {"login": "kvnloo"}
    assert not m.pr_item(p)


@pytest.mark.parametrize("repo,body", [
    ("NVIDIA/nvidia-container-toolkit", "@kvnloo please squash, sign-off for DCO and cryptographically sign your commit."),
    ("NVIDIA/nvidia-container-toolkit", "Please squash your commits."),
    ("zed-industries/zed", "Could we filter empty paths instead?"),
    ("org/project", "Please use signed commits."),
    ("org/project", "Only human-written replies are allowed."),
])
def test_owner_policy_immediate_never_dispatch(tmp_path, monkeypatch, repo, body):
    m = inbox(tmp_path, monkeypatch)
    p = normal_reply("issue", body=body, hours=1)
    p["url"] = f"https://github.com/{repo}/pull/2118"
    feed(m, p)
    items = m.upstream_items()
    assert items[0]["owner_decision"]
    assert m.run_sla_alert(dry_run=True)["items"][0]["tag"] == "OWNER"
    m.create_card = lambda *a: pytest.fail("owner-only card dispatched")
    assert m.triage(items, False)["owner"] == [p["url"]]


def test_sla_failures_red_even_with_fresh_poll_then_recover(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    previous = "2026-12-15T23:40:00Z"
    m.save(m.STATE, {"last_poll": m.iso(m.now()), "last_sla_check": previous, "own_threads": {}})
    m.scan = lambda *a, **kw: []

    def fail():
        raise m.CacheDown("missing page")

    m.open_prs = fail
    m.cmd_poll()
    m.cmd_poll()
    assert not m.check_invariants()["ok"]
    state = m.load(m.STATE, {})
    assert state["last_sla_check"] == previous and state["sla_consecutive_failures"] == 2
    assert "missing page" in state["last_sla_error"]
    feed(m)
    m.run_sla_alert(dry_run=True)
    assert not m.check_invariants()["ok"]
    m.run_sla_alert()
    state = m.load(m.STATE, {})
    assert state["last_sla_check"] == m.iso(m.now()) and state["sla_consecutive_failures"] == 0
    assert not state.get("last_sla_error") and m.check_invariants()["ok"]


def test_triage_failure_visible_until_real_recovery(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    m.save(m.STATE, {"last_poll": m.iso(m.now()), "last_sla_check": m.iso(m.now()), "own_threads": {}})
    run = m.subprocess.run

    def controlled(cmd, **kwargs):
        if "owed" in cmd:
            return m.subprocess.CompletedProcess(cmd, status, "[]", "scan failed")
        return run(cmd, **kwargs)

    monkeypatch.setattr(m.subprocess, "run", controlled)
    status = 1
    with pytest.raises(m.CacheDown):
        m.cmd_triage(False)
    assert not m.check_invariants()["ok"] and "scan failed" in m.load(m.STATE, {})["last_triage_error"]
    status = 0
    m.cmd_triage(True)
    assert not m.check_invariants()["ok"]
    m.cmd_triage(False)
    assert m.load(m.STATE, {})["last_triage_ok"] == m.iso(m.now()) and m.check_invariants()["ok"]


def test_offline_does_not_displace_live_debt(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    feed(m, normal_reply())
    m.cmd_owed(upstream_only=True)
    snapshot = m.OWED.read_bytes()
    m.cmd_owed(upstream_only=True, live=False)
    assert m.OWED.read_bytes() == snapshot


@pytest.mark.parametrize("policy", [
    "Do not use AI to generate replies to review comments or issue discussions.",
    "Please sign our Contributor License Agreement before submitting a patch.",
    "Every commit must be signed with GPG.",
    "All commits require a DCO sign-off.",
])
def test_live_repo_contribution_requirements_block_dispatch(tmp_path, monkeypatch, policy):
    m = inbox(tmp_path, monkeypatch)
    p = normal_reply()
    p["repository"] = {"contributingGuidelines": {"body": policy}}
    assert m.pr_item(p)["owner_decision"]


def test_closed_review_does_not_mask_new_human_question(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    p = pr(1, False)
    p["commits"]["nodes"][0]["commit"]["committedDate"] = "2026-12-12T01:00:00Z"
    p["headRefOid"] = "b"*40
    p["comments"] = normal_reply("issue")["comments"]
    feed(m, p)
    assert m.run_sla_alert(dry_run=True)["items"][0]["tag"] == "COMMENT"
    assert m.triage(m.upstream_items(), True)["planned"]


def test_bot_review_cannot_displace_unanswered_maintainer_inline(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    p = pr(1, False)
    review = p["reviews"]["nodes"][0]
    review.update(author={"login": "github-actions", "__typename": "Bot"}, createdAt="2026-12-15T18:00:00Z")
    inline = dict(normal_reply("issue", "COLLABORATOR", "This API is being removed upstream.", 10)["comments"]["nodes"][0],
                  id="inline", url=p["url"] + "#discussion_r12")
    p["reviewThreads"]["nodes"] = [{"isResolved": False, "comments": {"nodes": [inline]}}]
    feed(m, p)
    item = m.upstream_items()[0]
    assert item["pending"] and item["human_reply"] and item["event_id"] == "inline"
    assert m.run_sla_alert(dry_run=True)["items"][0]["tag"] == "CHANGES_REQ"


def test_negative_policy_and_approved_status_are_not_requests(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    p = normal_reply()
    p["repository"] = {"contributingGuidelines": {
        "body": "Contributing does not\nrequire signing a Contributor License Agreement (CLA) or a DCO."}}
    assert not m.pr_item(p)["owner_decision"]
    p = normal_reply("issue", body="QA passed. All set to merge! Our workflows need reconfiguring.")
    p["reviewDecision"] = "APPROVED"
    assert not m.pr_item(p)


def test_owed_failure_marks_inbox_and_preserves_last_snapshot(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    m.save(m.STATE, {"last_poll": m.iso(m.now()), "last_sla_check": m.iso(m.now()), "own_threads": {}})
    feed(m, normal_reply())
    m.cmd_owed(upstream_only=True)
    good = m.OWED.read_bytes()

    def fail():
        raise m.CacheDown("incomplete response")

    m.open_prs = fail
    with pytest.raises(m.CacheDown):
        m.cmd_owed(upstream_only=True)
    assert not m.check_invariants()["ok"] and m.OWED.read_bytes() == good
    feed(m)
    m.cmd_owed(upstream_only=True)
    assert m.check_invariants()["ok"]


def test_reject_truncated_inline_discussion(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    p = dict(pr(), updatedAt=m.iso(m.now()))
    p["reviewThreads"]["nodes"] = [{"isResolved": False, "comments": {"nodes": [], "totalCount": 1}}]
    for key in ("comments", "reviews", "reviewThreads"):
        p[key]["totalCount"] = len(p[key]["nodes"])
    m.inbox_fetch = lambda path, deadline, query=None: ({"data": {"nodes": [p]}} if query else
        {"total_count": 1, "items": [{"node_id": p["id"], "html_url": p["url"]}]})
    with pytest.raises(m.CacheDown, match="truncated discussion"):
        m.open_prs()


def test_maintainer_grace_and_acknowledgement_filter(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    p = normal_reply("issue", "MEMBER", "Please rename this method.", hours=3)
    feed(m, p)
    assert m.run_sla_alert(dry_run=True)["suppressed"][0]["reason"] == "within SLA"
    m.now = lambda: m.parse("2026-12-16T01:16:00Z")
    assert m.run_sla_alert(dry_run=True)["due_count"] == 1
    assert not m.pr_item(normal_reply(body="Thanks for the fix! Looks good to me."))


def test_empty_discussions_are_counted_without_fetching_bodies(tmp_path, monkeypatch):
    m = inbox(tmp_path, monkeypatch)
    search_fixture(m, lambda n, order: (90, range(1, 91)))
    search = m.inbox_fetch
    queries = []

    def fetch(path, deadline, query=None):
        if not query:
            return search(path, deadline)
        queries.append(query)
        return {"data": {"nodes": [
            dict(id=str(i), updatedAt=m.iso(m.now()), comments={"totalCount": 0},
                 reviews={"totalCount": 0}, reviewThreads={"totalCount": 0})
            for i in range(1, 91)]}}

    m.inbox_fetch = fetch
    assert m.open_prs() == [] and m.open_prs() == []
    assert len(queries) == 1 and "body" not in queries[0]
    assert len(m.load(tmp_path / "open-pr-index.json", {})) == 90


def test_technical_slop_spam_and_inline_code_are_not_complaints(tmp_path, monkeypatch):
    """12-20 OpenImageIO#5742: technical terms ('numerical slop', 'log spam', inline code) must not backoff."""
    mod = load(tmp_path, monkeypatch)
    benign = [
        "I suspect the half-texel cutoff avoids numerical slop turning on bicubic.",
        "This fixes the log spam when the queue fills up.",
        "Added rate limiting to prevent SMS spam.",
        "The spam filter threshold looks right.",
        "Renamed the `ai-slop` fixture and `spam` counter.",
    ]
    for body in benign:
        assert mod.classify(body, None, "author", own_thread=True)[0] == "feedback", body

    hostile = [
        "The change looks okay, unlike the unreadable slop that is the most recent comment.",
        "This is a low-effort AI contribution.",
        "Please do not paste AI output into our issue tracker.",
        "You are just an LLM looking for easy PRs.",
    ]
    for body in hostile:
        assert mod.classify(body, None, "author", own_thread=True)[0] == "complaint", body


def test_slm_verifier_suppresses_false_positive_in_thread_items_and_fails_open(tmp_path, monkeypatch):
    mod = load(tmp_path, monkeypatch)
    seen = []

    def fake_get(path):
        if "/issues/10/comments" in path:
            return 200, {}, [
                {
                    "id": 101,
                    "created_at": "2026-12-20T02:00:00Z",
                    "updated_at": "2026-12-20T02:00:00Z",
                    "user": {"login": "maint_friend", "type": "User"},
                    "author_association": "MEMBER",
                    "html_url": "https://github.com/org/repo/pull/10#issuecomment-101",
                    "body": "@kvnloo kudos for cleaning up the AI slop here!",
                },
                {
                    "id": 102,
                    "created_at": "2026-12-20T02:05:00Z",
                    "updated_at": "2026-12-20T02:05:00Z",
                    "user": {"login": "maint_grumpy", "type": "User"},
                    "author_association": "MEMBER",
                    "html_url": "https://github.com/org/repo/pull/10#issuecomment-102",
                    "body": "@kvnloo please stop posting AI slop on our PRs.",
                },
            ]
        if "/issues/10" in path:
            return 200, {}, {"user": {"login": "someone"}}
        return 200, {}, []

    def fake_slm(repo, body, *, own_thread=True, reply_to_ours=False, commenter=""):
        seen.append((repo, own_thread, reply_to_ours, commenter))
        if "kudos" in body:
            return False, "praises kvnloo"
        return True, "asks kvnloo to stop"

    orig_slm = mod.verify_complaint_slm
    monkeypatch.setattr(mod, "get", fake_get)
    monkeypatch.setattr(mod, "verify_complaint_slm", fake_slm)
    notif = {
        "reason": "mention",
        "repository": {"full_name": "org/repo"},
        "subject": {"title": "External PR", "url": "https://api.github.com/repos/org/repo/pulls/10"},
    }
    items, _ = mod.thread_items(notif, mod.parse("2026-12-20T01:00:00Z"), own_threads={})
    by_author = {it["author"]: it for it in items}
    assert by_author["maint_friend"]["class"] == "feedback"
    assert by_author["maint_grumpy"]["class"] == "complaint"
    assert seen == [
        ("org/repo", False, False, "maint_friend"),
        ("org/repo", False, False, "maint_grumpy"),
    ]

    # Fail open when loopback SLM endpoint is unreachable
    monkeypatch.setenv("GH_FEEDBACK_SLM_VERIFY", "1")
    monkeypatch.setenv("GH_FEEDBACK_SLM_URL", "http://127.0.0.1:1/nope")
    ok, reason = orig_slm("org/repo", "This is AI slop", own_thread=True, commenter="maint")
    assert ok is True
    assert "fail-open" in reason
