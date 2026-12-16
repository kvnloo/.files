"""Behavioral watcher contracts; execute on the laptop, never on the desktop."""
import datetime
import http.server
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
# Reserved example tailnet addresses (fixture overlay), also under plain `unittest`.
os.environ.setdefault('DOTFILES_LOCAL_ENV', str(ROOT / '.env.example'))
os.environ.setdefault('DOTFILES_LOCAL_HOSTS', str(ROOT / 'config/hosts.example.yaml'))
spec = importlib.util.spec_from_file_location('service_watch', ROOT / 'scripts/service-watch.py')
sw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sw)


class Contracts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.watch = sw.Watch(self.root / 'state', self.root / 'inventory.json')
        self.watch.checkout_roots = []
        self.watch.checkout_discover = lambda roots: []
        self.watch.reaper_status = self.root / 'latest.json'
        self.watch.refresh_checkout_count()

    def tearDown(self):
        self.watch.stop.set()
        self.watch.store.db.close()
        self.temp.cleanup()

    def test_real_journal_oom_signature_can_use_reserved_capacity(self):
        with patch.object(sw, 'command', return_value=subprocess.CompletedProcess([], 0, '', '')) as send:
            for index in range(3):
                self.watch.record('user', f'routine-{index}.service', [sw.event('failed')], triage=False)
            self.watch.record('user', 'routine-four.service', [sw.event('failed')], triage=False)
            self.assertEqual(send.call_count, 3)
            ident = self.watch.record('user', 'heap.service',
                                      [sw.event('journal_error_rate', severity='severe', count=5)],
                                      raw=['JavaScript heap out of memory'], triage=False)
            self.assertEqual(send.call_count, 4)
        fingerprint, text = self.watch.store.db.execute('SELECT fingerprint,data FROM incidents WHERE id=?', (ident,)).fetchone()
        data = json.loads(text)
        self.assertEqual(data['window']['evidence'][0]['code'], 'journal_error_rate')
        self.assertEqual(data['window']['signatures']['out_of_memory'], 1)
        self.assertEqual(self.watch.store.notification_class(fingerprint), ('heap.service', True))
        for signatures in ({'out_of_memory': 0}, {'out_of_memory': '1'}, {'out_of_memory': True},
                           {'unknown_memory_claim': 1}):
            data['window']['signatures'] = signatures
            self.watch.store.db.execute('UPDATE incidents SET data=? WHERE id=?', (json.dumps(data), ident))
            self.watch.store.db.commit()
            self.assertEqual(self.watch.store.notification_class(fingerprint), ('heap.service', False))

    def test_notification_budget_reserves_two_critical_slots_and_limits_routine_sources(self):
        serial = 0
        def attempt(unit, code, cause='host_config_drift out_of_memory memory-pressure'):
            nonlocal serial
            serial += 1
            with patch.object(self.watch.store, 'notify'):
                ident = self.watch.record('user', unit, [sw.event(code)],
                                          identity=serial, triage=False)
            fingerprint = self.watch.store.db.execute('SELECT fingerprint FROM incidents WHERE id=?', (ident,)).fetchone()[0]
            return self.watch.store.notify(fingerprint, unit, cause, ident, once=True)
        with patch.object(sw, 'command', return_value=subprocess.CompletedProcess([], 0, '', '')) as send:
            self.assertEqual(attempt('routine-one.service', 'failed'), 'delivered')
            self.assertEqual(attempt('routine-one.service', 'restart_loop'), 'rate_limited')
            self.assertEqual(attempt('routine-two.service', 'failed'), 'delivered')
            self.assertEqual(attempt('routine-three.service', 'failed'), 'delivered')
            self.assertEqual(attempt('routine-four.service', 'failed'), 'rate_limited')
            self.assertEqual(send.call_count, 3)
            self.assertEqual(attempt('host-drift.service', 'host_config_drift', cause='unrelated'), 'delivered')
            self.assertEqual(attempt('memory-watch.service', 'out_of_memory', cause='unrelated'), 'delivered')
            self.assertEqual(attempt('pressure-watch.service', 'memory-pressure', cause='unrelated'), 'rate_limited')
            self.assertEqual(send.call_count, 5)
        self.assertEqual(self.watch.store.db.execute('SELECT count(*) FROM notifications').fetchone()[0], 5)

    def test_memory_pressure_finite_codes_are_critical(self):
        for index, code in enumerate(('memory_pressure', 'memory-pressure', 'out_of_memory')):
            with patch.object(self.watch.store, 'notify'):
                ident = self.watch.record('user', 'pressure.service', [sw.event(code)], identity=index, triage=False)
            fingerprint = self.watch.store.db.execute('SELECT fingerprint FROM incidents WHERE id=?', (ident,)).fetchone()[0]
            self.assertEqual(self.watch.store.notification_class(fingerprint), ('pressure.service', True))

    def test_rate_limited_host_set_retries_without_duplicate_incident(self):
        now = time.time()
        self.watch.store.db.executemany('INSERT INTO notifications VALUES (?,?,1)',
                                       [('other-' + str(i), now) for i in range(5)])
        self.watch.store.db.commit()
        with patch.object(sw, 'command', return_value=subprocess.CompletedProcess([], 0, '', '')) as deliver, \
             patch('builtins.print') as journal:
            ident = self.watch.record('user', 'host-drift.service', [sw.event('host_config_drift')],
                                      identity={'drift': [{'path': '/fixture'}]}, triage=False)
            fingerprint = self.watch.store.db.execute('SELECT fingerprint FROM incidents WHERE id=?', (ident,)).fetchone()[0]
            self.assertIsNone(self.watch.store.db.execute('SELECT 1 FROM notifications WHERE fingerprint=?', (fingerprint,)).fetchone())
            deliver.assert_not_called()
            data = json.loads(self.watch.store.db.execute('SELECT data FROM incidents WHERE id=?', (ident,)).fetchone()[0])
            self.assertEqual(data['notification_state'], 'pending')
            self.watch.store.db.execute('UPDATE notifications SET ts=?', (now - 7200,))
            self.watch.store.db.commit()
            repeated = self.watch.record('user', 'host-drift.service', [sw.event('host_config_drift')],
                                         identity={'drift': [{'path': '/fixture'}]}, triage=False)
            self.assertEqual(repeated, ident)
            self.assertEqual(deliver.call_count, 1)
            self.watch.store.db.execute('UPDATE notifications SET ts=0')
            self.watch.store.db.commit()
            self.watch.record('user', 'host-drift.service', [sw.event('host_config_drift')],
                              identity={'drift': [{'path': '/fixture'}]}, triage=False)
            self.assertEqual(deliver.call_count, 1)
            data = json.loads(self.watch.store.db.execute('SELECT data FROM incidents WHERE id=?', (ident,)).fetchone()[0])
            self.assertEqual(data['notification_state'], 'delivered')
            rows = [json.loads(call.args[0].removeprefix('SERVICE_WATCH_DELIVERY '))
                    for call in journal.call_args_list]
            self.assertEqual([row['result'] for row in rows], ['rate_limited', 'delivered', 'deduplicated'])
            self.assertTrue(all(set(row) == {'id', 'fingerprint', 'result'} for row in rows))
            self.assertTrue(all(row['id'] == ident and row['fingerprint'] == fingerprint for row in rows))
        self.assertEqual(self.watch.store.db.execute('SELECT count(*) FROM incidents').fetchone()[0], 1)
        self.assertEqual(self.watch.store.db.execute('SELECT count(*) FROM notifications WHERE fingerprint=?', (fingerprint,)).fetchone()[0], 1)

    def test_command_shutdown_cancels_owned_process_promptly(self):
        stop = threading.Event()
        sw.COMMAND_CONTEXT.stop = stop
        timer = threading.Timer(.1, stop.set)
        timer.start()
        started = time.monotonic()
        try:
            with self.assertRaises(sw.ShutdownRequested):
                sw.command([sys.executable, '-c', 'import time; time.sleep(30)'], 30)
            self.assertLess(time.monotonic() - started, 2)
        finally:
            timer.join()
            del sw.COMMAND_CONTEXT.stop

    def test_cancelled_journal_preserves_cursor_without_gap_incident(self):
        self.watch.store.set('cursor:user', 'original')
        self.watch.units = {('user', 'fixture.service'): {}}
        proc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        sw.COMMAND_CONTEXT.stop = self.watch.stop
        timer = threading.Timer(.1, self.watch.stop.set)
        timer.start()
        try:
            with patch.object(sw.subprocess, 'Popen', return_value=proc), \
                 patch.object(self.watch, 'record') as record:
                with self.assertRaises(sw.ShutdownRequested):
                    self.watch.journals()
            self.assertEqual(self.watch.store.get('cursor:user'), 'original')
            record.assert_not_called()
            self.assertIsNotNone(proc.poll())
        finally:
            timer.join()
            del sw.COMMAND_CONTEXT.stop
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_host_drift_identity_is_durable_and_includes_pending_action(self):
        item = {'path': '/private/root', 'reason': 'unreadable', 'checked_at': 1,
                'disposition': 'pending-owner-action', 'owner': 'Kevin', 'command': 'inspect locally'}
        identity = ['host_drift_unknown', sw.host_drift_identity(item)]
        action = {key: item[key] for key in ('disposition', 'owner', 'command')}
        with patch.object(sw, 'command', return_value=subprocess.CompletedProcess([], 0, '', '')) as notify:
            first = self.watch.record('user', 'host-drift.service', [sw.event('host_drift_unknown')],
                                      identity=identity, action=action, triage=False)
            self.watch.store.db.execute('UPDATE incidents SET ts=0')
            self.watch.store.db.commit()
            other = sw.Watch(self.watch.store.root, self.root / 'inventory.json')
            try:
                item['checked_at'] = 99999
                second = other.record('user', 'host-drift.service', [sw.event('host_drift_unknown')],
                                      identity=['host_drift_unknown', sw.host_drift_identity(item)],
                                      action=action, triage=False)
                self.assertEqual(first, second)
                self.assertEqual(notify.call_count, 1)
            finally:
                other.store.db.close()
        data = json.loads(self.watch.store.db.execute('SELECT data FROM incidents').fetchone()[0])
        self.assertEqual(data['pending_action'], action)
        self.assertNotIn('/private/root', json.dumps(data))

    def test_shutdown_does_not_mark_interrupted_scan_complete(self):
        entered = threading.Event()
        def blocked_scan():
            entered.set()
            sw.command([sys.executable, '-c', 'import time; time.sleep(30)'], 30)
        daemon = threading.Thread(target=self.watch.serve)
        with patch.object(self.watch, 'scan', blocked_scan), \
             patch.object(self.watch, 'worker', lambda: self.watch.stop.wait()), \
             patch.object(self.watch, 'checkout_worker', lambda: self.watch.stop.wait()), \
             patch.object(sw, 'notify_systemd'):
            daemon.start()
            try:
                self.assertTrue(entered.wait(2))
                self.watch.stop.set()
                daemon.join(2)
                self.assertFalse(daemon.is_alive())
                self.assertFalse((self.watch.store.root / 'status.json').exists())
            finally:
                self.watch.stop.set()
                daemon.join(2)

    def test_distinct_host_items_do_not_hide_behind_same_event_code(self):
        with patch.object(self.watch.store, 'notify'):
            first = self.watch.record('user', 'host-drift.service', [sw.event('host_drift_unknown')],
                                      identity=['host_drift_unknown', {'path': '/one'}], triage=False)
            second = self.watch.record('user', 'host-drift.service', [sw.event('host_drift_unknown')],
                                       identity=['host_drift_unknown', {'path': '/two'}], triage=False)
        self.assertNotEqual(first, second)
        self.assertEqual(self.watch.store.db.execute('SELECT count(*) FROM incidents').fetchone()[0], 2)

    def test_projection_preserves_host_codes_and_delivers_unknown_class(self):
        for code in ('host_config_drift', 'host_drift_unknown'):
            projected = sw.project([sw.event(code)], [])
            self.assertEqual(projected['evidence'][0]['code'], code)
            self.assertNotIn('invariant_unavailable', json.dumps(projected))
        projected = sw.project([{'code': 'future-private-producer-code'}], [])
        self.assertEqual(projected['evidence'][0]['code'], 'unrecognized')
        self.assertNotIn('future-private-producer-code', json.dumps(projected))
        with patch.object(self.watch.store, 'notify') as notify:
            ident = self.watch.record('user', 'fixture.service',
                                      [{'code': 'future-private-producer-code', 'severity': 'info'}],
                                      triage=False)
            notify.assert_called_once()
        data = json.loads(self.watch.store.db.execute('SELECT data FROM incidents WHERE id=?', (ident,)).fetchone()[0])
        self.assertEqual(data['decision']['cause'], 'unrecognized')
        self.assertTrue(data['severe_confirmed'])
        self.assertEqual(sw.event('future-private-producer-code')['severity'], 'severe')

    def test_exact_host_drift_set_notifies_once_until_changed(self):
        receipt = self.root / '.local/state/host-drift/latest.json'
        receipt.parent.mkdir(parents=True)
        items = [{'path': '/one', 'detail': 'changed', 'observed_at': 1},
                 {'path': '/two', 'detail': 'unreadable', 'observed_at': 1,
                  'disposition': 'pending-owner-action', 'owner': 'Kevin', 'command': 'inspect'}]
        def save(rows):
            receipt.write_text(json.dumps({'schema': 'host-drift.v1', 'status': 'drift',
                                           'drift': rows, 'unknown': []}))
        with patch.object(sw.Path, 'home', return_value=self.root), \
             patch.object(sw, 'Watch', return_value=self.watch), \
             patch.object(sys, 'argv', ['service-watch', 'host-drift']), \
             patch.object(sw, 'command', return_value=subprocess.CompletedProcess([], 0, '', '')) as notify:
            save(items)
            sw.main()
            self.watch.store.db.execute('UPDATE incidents SET ts=0')
            self.watch.store.db.commit()
            items[0]['observed_at'] = 9999
            save(list(reversed(items)))
            sw.main()
            self.assertEqual(notify.call_count, 1)
            items[0]['detail'] = 'different fact, same count'
            save(items)
            sw.main()
            self.assertEqual(notify.call_count, 2)
        self.assertEqual(self.watch.store.db.execute('SELECT count(*) FROM incidents').fetchone()[0], 2)
        data = json.loads(self.watch.store.db.execute('SELECT data FROM incidents LIMIT 1').fetchone()[0])
        self.assertTrue(data['severe_confirmed'])
        self.assertEqual(data['pending_action'][0]['owner'], 'Kevin')

    def test_persisted_unknown_evidence_is_deliverable_without_raw_or_models(self):
        with patch.object(self.watch.store, 'notify'):
            ident = self.watch.record('user', 'fixture.service', [sw.event('invariant_unavailable')])
        data = json.loads(self.watch.store.db.execute('SELECT data FROM incidents WHERE id=?', (ident,)).fetchone()[0])
        data['window']['evidence'][0]['code'] = 'new-producer-code'
        self.watch.store.db.execute('UPDATE incidents SET data=? WHERE id=?', (json.dumps(data), ident))
        self.watch.store.db.commit()
        with patch.object(sw, 'command', return_value=subprocess.CompletedProcess([], 1, '', '')), \
             patch.object(sw, 'post', side_effect=OSError('offline')), \
             patch.object(sw.subprocess, 'run', side_effect=OSError('offline')), \
             patch.object(self.watch.store, 'notify') as notify:
            self.watch.triage(ident, [])
            notify.assert_called_once()
        data = json.loads(self.watch.store.db.execute('SELECT data FROM incidents WHERE id=?', (ident,)).fetchone()[0])
        self.assertEqual(data['window']['evidence'][0]['code'], 'unrecognized')
        self.assertTrue(data['severe_confirmed'])
        self.assertEqual(data['decision']['severity'], 'severe')

    def test_healthy_heartbeat_never_opens_incident_database(self):
        (self.root / 'status.json').write_text(json.dumps({'scan_completed_at': time.time()}))
        with patch.object(sw, 'Watch', side_effect=AssertionError('must not open database')), \
             patch.object(sys, 'argv', ['service-watch', '--state', str(self.root), 'heartbeat']):
            self.assertEqual(sw.main(), 0)

    def test_missing_malformed_future_and_stale_heartbeat_are_adverse(self):
        path = self.root / 'status.json'
        self.assertTrue(sw.heartbeat_stale(path, now=1000))
        for content in ('{', '{}', '[]', '{"scan_completed_at":true}',
                        '{"scan_completed_at":1001}', '{"scan_completed_at":879}'):
            path.write_text(content)
            self.assertTrue(sw.heartbeat_stale(path, now=1000), content)
        path.write_text('{"scan_completed_at":880}')
        self.assertFalse(sw.heartbeat_stale(path, now=1000))

    def test_degraded_tick_is_deduplicated_warning_without_notifications(self):
        unit = 'z0int-loop-tick.service'
        self.watch.units[('user', unit)] = {}
        directory = self.root / '.z0int/loop'
        directory.mkdir(parents=True)
        summary = {'schema': 'z0int.loop.tick_summary.v0', 'tick_id': 'fixture',
                   'status': 'degraded', 'exit': 3, 'degraded_by': ['cognition:context_overflow'],
                   'ended_at': datetime.datetime.now(datetime.timezone.utc).isoformat()}
        (directory / 'last-tick.json').write_text(json.dumps(summary))
        reports = directory / 'reports' / str(datetime.date.today())
        reports.mkdir(parents=True)
        (reports / 'ticks.jsonl').write_text(''.join(json.dumps({
            'status': 'degraded', 'exit': 3, 'rows_added': {'shadow_decisions': 0}}) + '\n' for _ in range(3)))
        with patch.object(sw.Path, 'home', return_value=self.root), \
             patch.object(self.watch.store, 'notify') as notify:
            self.watch.loop_invariants()
            self.watch.loop_invariants()
        self.assertFalse(notify.called)
        self.assertEqual(self.watch.store.db.execute('SELECT count(*) FROM incidents').fetchone()[0], 1)
        self.assertEqual(self.watch.store.db.execute('SELECT count(*) FROM pending').fetchone()[0], 0)
        data = json.loads(self.watch.store.db.execute('SELECT data FROM incidents').fetchone()[0])
        self.assertEqual(data['decision']['severity'], 'warn')
        self.assertEqual(self.watch.store.get('loop:last_tick')['tick_id'], 'fixture')

    def test_host_drift_uses_existing_notification_dedupe(self):
        receipt = self.root / '.local/state/host-drift/latest.json'
        receipt.parent.mkdir(parents=True)
        receipt.write_text(json.dumps({'schema': 'host-drift.v1', 'status': 'drift',
                                       'drift': [{'path': '/private/not-forwarded'}], 'unknown': []}))
        with patch.object(sw.Path, 'home', return_value=self.root), \
             patch.object(sw, 'Watch', return_value=self.watch), \
             patch.object(sys, 'argv', ['service-watch', 'host-drift']), \
             patch.object(sw, 'command', return_value=subprocess.CompletedProcess([], 0, '', '')) as notify:
            self.assertEqual(sw.main(), 0)
            self.assertEqual(sw.main(), 0)
            self.assertEqual(notify.call_count, 1)
        text = self.watch.store.db.execute('SELECT data FROM incidents').fetchone()[0]
        self.assertIn('host_config_drift', text)
        self.assertNotIn('/private/not-forwarded', text)

    def test_host_drift_missing_receipt_is_unknown_and_notifies(self):
        with patch.object(sw.Path, 'home', return_value=self.root), \
             patch.object(sw, 'Watch', return_value=self.watch), \
             patch.object(sys, 'argv', ['service-watch', 'host-drift']), \
             patch.object(self.watch.store, 'notify') as notify:
            self.assertEqual(sw.main(), 0)
            self.assertEqual(notify.call_count, 1)
        text = self.watch.store.db.execute('SELECT data FROM incidents').fetchone()[0]
        self.assertIn('host_drift_unknown', text)

    def test_finite_projection_withholds_every_arbitrary_string(self):
        secrets = ['sk-secret-abcdef', 'Bearer abc.eyJWT.def', 'Cookie: session=SUPERSECRET',
                   'kevin@example.com', '100.64.0.13', 'https://example.test/?token=secret',
                   '/home/user/private/account.json', '123 Main Street', 'Chicago',
                   '41.8781,-87.6298', 'SERIAL-R5CY93G2WNH', 'account_9123456']
        result = sw.project([sw.event('failed', count=7)], secrets)
        encoded = json.dumps(result)
        for secret in secrets:
            self.assertNotIn(secret, encoded)
        self.assertEqual(result['redaction_counts']['withheld_lines'], len(secrets))
        self.assertFalse(result['raw_text_transmitted'])

    def test_cognition_nested_transport_error(self):
        self.assertTrue(sw.receipt_error({'shadow': [{'error': 'transport unavailable'}]}))
        self.assertTrue(sw.receipt_error({'shadow': [{'parse_error': 'not served'}]}))
        self.assertFalse(sw.receipt_error({'shadow': [{'selected_action': 'read', 'error': None}]}))

    def test_file_growth_error_share_and_freshness(self):
        path = self.root / 'receipts.jsonl'
        path.write_text(''.join(json.dumps({'shadow': [{'error': 'not served'}]}) + '\n' for _ in range(10)))
        invariant = {'kind': 'receipt_error_share', 'path': str(path), 'max_error_share': .5}
        events = self.watch.invariant('user', 'fixture.service', invariant, {}, time.time())
        self.assertEqual([e['code'] for e in events], ['receipt_error_share'])
        with path.open('a') as stream:
            stream.write(''.join(json.dumps({'error': 'x' * 200}) + '\n' for _ in range(1000)))
        events = self.watch.invariant('user', 'fixture.service', invariant, {}, time.time())
        self.assertIn('error_file_growth', [e['code'] for e in events])
        events = self.watch.invariant('user', 'fixture.service', {'kind': 'file_freshness', 'path': str(path), 'max_age_seconds': 1}, {}, time.time() + 10)
        self.assertEqual(events[0]['code'], 'stale_file')

    def test_unknown_and_missing_invariants_are_not_healthy(self):
        self.assertEqual(self.watch.invariant('user', 'fixture.service', {'kind': 'unknown'}, {}, time.time())[0]['code'], 'invariant_unavailable')
        self.assertEqual(self.watch.invariant('user', 'fixture.service', {'kind': 'file_freshness', 'path': str(self.root / 'missing'), 'max_age_seconds': 1}, {}, time.time())[0]['code'], 'invariant_unavailable')

    def test_live_checkout_count_overrides_stale_daily_snapshot_and_notifies(self):
        self.watch.checkout_threshold = 1
        self.watch.checkout_roots = [self.root]
        paths = [self.root / name for name in ('first', 'second')]
        for path in paths:
            path.mkdir()
        self.watch.reaper_status.write_text(json.dumps({
            'checkout_count': 0, 'timestamp': 'old', 'removed_count': 7,
            'bytes_freed': 123, 'errors': [{'stage': 'archive', 'error': 'archive failed'}]}))
        with patch.object(self.watch, 'checkout_discover', return_value=paths) as discover, patch.object(self.watch.store, 'notify') as notify:
            self.watch.refresh_checkout_count()
            self.watch.checkout_invariants()
            notify.assert_called_once()
            discover.assert_called_once_with([self.root])
        status = self.watch.store.get('worktree-reaper')
        self.assertEqual(status['checkout_count'], 2)
        row = self.watch.store.db.execute('SELECT data FROM incidents').fetchone()
        data = json.loads(row[0])
        self.assertEqual(data['window']['evidence'][0]['code'], 'checkout_count_exceeded')
        self.assertEqual(data['window']['evidence'][0]['metrics'], {'count': 2, 'threshold': 1})
        digest = self.watch.store.digest().read_text()
        for text in ('Live checkout count: 2', 'removed_count', '123', 'archive failed', 'old'):
            self.assertIn(text, digest)
        self.assertNotIn('archive failed', json.dumps(data['window']))

    def test_checkout_count_is_fresh_deduplicated_and_threshold_is_strict(self):
        self.watch.checkout_threshold = 1
        self.watch.checkout_roots = [self.root, self.root]
        path = self.root / 'checkout'
        path.mkdir()
        with patch.object(self.watch, 'checkout_discover', return_value=[path, path]) as discover, patch.object(self.watch, 'record') as record:
            self.watch.refresh_checkout_count()
            self.watch.checkout_invariants()
            record.assert_not_called()
            self.assertEqual(self.watch.store.get('worktree-reaper')['checkout_count'], 1)
            path.rmdir()
            self.watch.refresh_checkout_count()
            self.watch.checkout_invariants()
            self.assertEqual(self.watch.store.get('worktree-reaper')['checkout_count'], 0)
            self.assertEqual(discover.call_count, 2)

    def test_checkout_read_failure_is_unavailable_not_healthy(self):
        self.watch.checkout_roots = [self.root]
        with patch.object(self.watch, 'checkout_discover', side_effect=OSError('private error')), patch.object(self.watch, 'record') as record:
            self.watch.refresh_checkout_count()
            self.watch.checkout_invariants()
        self.assertEqual(record.call_args[0][2][0]['code'], 'invariant_unavailable')
        status = self.watch.store.get('worktree-reaper')
        self.assertEqual(status['count_errors'], 1)
        self.assertEqual(status['status'], 'unavailable')
        self.assertNotIn('private error', json.dumps(status))

    def test_checkout_default_threshold_and_negative_configuration(self):
        self.assertEqual(self.watch.checkout_threshold, 200)
        with self.assertRaises(ValueError):
            sw.Watch(self.root / 'invalid', checkout_threshold=-1)

    def test_checkout_cache_reports_staleness_and_preserves_last_count_on_failure(self):
        self.watch.checkout_threshold = 1
        self.watch.checkout_cache.update(checkout_count=9, refreshed_at=time.time() - 700)
        with patch.object(self.watch, 'record') as record:
            self.watch.checkout_invariants()
        status = self.watch.store.get('worktree-reaper')
        self.assertEqual(status['checkout_count'], 9)
        self.assertEqual(status['count_status'], 'unavailable')
        self.assertGreaterEqual(status['refresh_age_seconds'], 700)
        self.assertEqual([item['code'] for item in record.call_args[0][2]],
                         ['invariant_unavailable'])
        with patch.object(self.watch, 'checkout_discover', side_effect=OSError('failed')):
            self.watch.refresh_checkout_count()
        self.assertEqual(self.watch.checkout_cache['checkout_count'], 9)
        self.assertEqual(self.watch.checkout_cache['count_errors'], 1)
        with patch.object(self.watch, 'record') as record:
            self.watch.checkout_invariants()
        self.assertEqual([item['code'] for item in record.call_args[0][2]],
                         ['invariant_unavailable'])

    def test_slow_checkout_discovery_cannot_block_real_scans_or_watchdog(self):
        entered, release, scanned, pinged = [threading.Event() for _ in range(4)]
        scans, pings, discoveries = [], [], []
        self.watch.checkout_cache.update(checkout_count=None, refreshed_at=None)
        self.watch.last_scan = time.time()
        def slow_discovery(roots):
            discoveries.append(threading.current_thread().name)
            entered.set()
            if not release.wait(4):
                raise TimeoutError('synthetic discovery deadline')
            return [self.root]
        original_scan = self.watch.scan
        def scan():
            original_scan()
            scans.append(json.loads((self.watch.store.root / 'status.json').read_text()))
            if len(scans) >= 5:
                scanned.set()
        def notify(value):
            if value == 'WATCHDOG=1':
                pings.append(value)
                if len(pings) >= 5:
                    pinged.set()
        daemon = threading.Thread(target=self.watch.serve,
                                  kwargs={'scan_interval': .01, 'watchdog_interval': .01})
        with patch.object(self.watch, 'checkout_discover', slow_discovery), \
                patch.object(self.watch, 'worker', lambda: self.watch.stop.wait()), \
                patch.object(self.watch, 'scan', scan), \
                patch.object(sw, 'properties', return_value={}), \
                patch.object(self.watch, 'phone_caps_invariant'), \
                patch.object(self.watch, 'journals'), \
                patch.object(sw, 'notify_systemd', notify):
            # Discovery can start even while state/model operations hold the Store.
            with self.watch.store.lock:
                daemon.start()
                self.assertTrue(entered.wait(2))
            try:
                self.assertTrue(scanned.wait(2))
                self.assertTrue(pinged.wait(2))
                self.assertFalse(release.is_set())
                self.assertEqual(discoveries, ['service-watch-checkouts'])
                status = self.watch.store.get('worktree-reaper')
                self.assertTrue(status['inflight'])
                self.assertIsNone(status['checkout_count'])
                self.assertEqual(status['count_status'], 'unavailable')
            finally:
                self.watch.stop.set()
                release.set()
                daemon.join(3)
            self.assertFalse(daemon.is_alive())
        self.assertEqual(self.watch.checkout_cache['checkout_count'], 1)
        self.assertFalse(self.watch.checkout_cache['inflight'])
    def test_phone_caps_invariant_red_green_and_unavailable(self):
        invariant = {'kind': 'phone_caps', 'root': str(self.root)}
        cases = [
            (3, {'gate': 'O10', 'checked': ['fleet'], 'status': 'refused', 'findings': [{'rule': 'registry-phone-cap'}]}, ['phone_resource_caps']),
            (0, {'gate': 'O10', 'checked': ['fleet'], 'status': 'ok', 'findings': []}, []),
            (2, {}, ['invariant_unavailable']),
            (0, {'gate': 'O10', 'checked': [], 'status': 'ok', 'findings': []}, ['invariant_unavailable']),
            (3, {'gate': 'O10', 'checked': ['fleet'], 'status': 'refused', 'findings': [{'rule': 'scan-unavailable'}]}, ['invariant_unavailable']),
        ]
        for code, report, expected in cases:
            result = subprocess.CompletedProcess([], code, json.dumps(report), '')
            with patch.object(sw, 'command', return_value=result) as run:
                events = self.watch.invariant('user', 'fixture.service', invariant, {}, time.time())
            self.assertEqual([e['code'] for e in events], expected)
            self.assertEqual(run.call_args[0][0], ['z0-guard', 'phone-caps', '--root', str(self.root)])
            self.assertEqual(run.call_args.kwargs['env']['Z0_GUARD_O10'], 'enforce')

    def test_phone_caps_recurring_root_follows_installed_fleet(self):
        with patch.object(sw.shutil, 'which', return_value=str(self.root / 'scripts/fleet')), patch.object(self.watch, 'invariant', return_value=[]) as invariant, patch.object(self.watch, 'record') as record:
            self.watch.phone_caps_invariant()
        self.assertEqual(invariant.call_args[0][2], {'kind': 'phone_caps', 'root': str(self.root)})
        record.assert_called_once_with('user', 'service-watch.service', [])


    def test_policy_age_ingest_stall_and_offload_violations(self):
        now = time.time()
        home = self.root / 'z0int'
        (home / 'findings').mkdir(parents=True)
        (home / 'policy').mkdir()
        source = self.root / 'source.json'
        source.write_text('changed source')
        finding = {'id': 'latest', 'ts': now - 90000,
                   'source': {'path': str(source), 'sha256': 'old-digest'}}
        (home / 'findings/findings.jsonl').write_text(json.dumps(finding) + '\n')
        (home / 'policy/decision-policy.json').write_text(json.dumps(
            {'compiled_at': now - 8000, 'findings_head': 'older'}))
        (home / 'policy/guard-report.json').write_text(json.dumps(
            {'schema': 'z0.policy_guard.v1', 'ts': now, 'available': True,
             'unavailable_reason': None, 'counts': {'o12_offload_obligation': 2}}))
        with patch.object(self.watch.store, 'notify') as notify:
            self.watch.policy_invariants(home, now)
            notify.assert_called_once()
        row = json.loads(self.watch.store.db.execute('SELECT data FROM incidents').fetchone()[0])
        self.assertEqual({e['code'] for e in row['window']['evidence']},
                         {'policy_stale', 'findings_ingest_stall', 'offload_obligation'})
        self.assertNotIn(str(source), json.dumps(row['window']))

    def test_policy_unavailable_guard_is_explicit_in_digest(self):
        home = self.root / 'z0int'
        (home / 'policy').mkdir(parents=True)
        (home / 'policy/guard-report.json').write_text(json.dumps(
            {'schema': 'z0.policy_guard.v1', 'ts': time.time(), 'available': False,
             'unavailable_reason': 'compiler unavailable', 'counts': {'o12_offload_obligation': 0}}))
        self.watch.policy_invariants(home)
        self.assertFalse(self.watch.store.get('policy-pipeline')['guard_available'])
        self.assertIn('Guard: UNAVAILABLE', self.watch.store.digest().read_text())
        data = json.loads(self.watch.store.db.execute('SELECT data FROM incidents').fetchone()[0])
        self.assertEqual(data['window']['evidence'][0]['code'], 'invariant_unavailable')

    def test_old_policy_without_new_findings_is_not_stale(self):
        now = time.time()
        home = self.root / 'z0int'
        (home / 'findings').mkdir(parents=True)
        (home / 'policy').mkdir()
        source = self.root / 'source.json'
        source.write_text('source')
        finding = {'id': 'same', 'ts': now - 100,
                   'source': {'path': str(source), 'sha256': sw.hashlib.sha256(source.read_bytes()).hexdigest()}}
        (home / 'findings/findings.jsonl').write_text(json.dumps(finding) + '\n')
        (home / 'policy/decision-policy.json').write_text(json.dumps(
            {'compiled_at': now - 90000, 'findings_head': 'same'}))
        (home / 'policy/guard-report.json').write_text(json.dumps(
            {'schema': 'z0.policy_guard.v1', 'ts': now, 'available': True,
             'unavailable_reason': None, 'counts': {'o12_offload_obligation': 0}}))
        self.watch.policy_invariants(home, now)
        self.assertEqual(self.watch.store.db.execute('SELECT count(*) FROM incidents').fetchone()[0], 0)

    def test_reliability_over_30_minutes_is_strict_and_unknowns_are_visible(self):
        now_us = 4_000_000_000
        props = {
            'aged.mount': {'ActiveState': 'failed', 'Result': 'exit-code',
                           'StateChangeTimestampMonotonic': str(now_us - 1801 * 1_000_000)},
            'boundary.service': {'ActiveState': 'failed', 'Result': 'timeout',
                                 'StateChangeTimestampMonotonic': str(now_us - 1800 * 1_000_000)},
            'recent.timer': {'ActiveState': 'failed', 'Result': 'exit-code',
                             'StateChangeTimestampMonotonic': str(now_us - 300 * 1_000_000)},
            'unknown.socket': {'ActiveState': 'failed', 'Result': 'exit-code',
                               'StateChangeTimestampMonotonic': '0'},
            'changed.path': {'ActiveState': 'active', 'Result': 'success',
                             'StateChangeTimestampMonotonic': str(now_us - 1900 * 1_000_000)},
        }
        path = self.watch.store.reliability(props, props, monotonic_usec=now_us)
        report = path.read_text()
        overdue = report.split('## Failed more than 30 minutes\n', 1)[1].split('\n## ', 1)[0]
        recent = report.split('## Other currently failed units (30 minutes or less)\n', 1)[1].split('\n## ', 1)[0]
        unknown = report.split('## Failed units with unverified age\n', 1)[1]
        self.assertIn('aged.mount', overdue)
        self.assertIn('failed for 1801s', overdue)
        self.assertIn('systemd result ' + chr(96) + 'exit-code' + chr(96), overdue)
        self.assertNotIn('boundary.service', overdue)
        self.assertIn('boundary.service', recent)
        self.assertIn('recent.timer', recent)
        self.assertIn('unknown.socket', unknown)
        self.assertIn('changed.path', unknown)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_reliability_recovered_unit_disappears_and_unreadable_is_not_clean(self):
        now_us = 4_000_000_000
        path = self.watch.store.reliability(
            ['stale.service'],
            {'stale.service': {'ActiveState': 'failed', 'Result': 'exit-code',
                               'StateChangeTimestampMonotonic': str(now_us - 2000 * 1_000_000)}},
            monotonic_usec=now_us)
        self.assertIn('stale.service', path.read_text())
        self.watch.store.reliability([], {}, monotonic_usec=now_us)
        self.assertNotIn('stale.service', path.read_text())
        self.assertIn('No failed user units returned in this snapshot.', path.read_text())
        self.watch.store.reliability(coverage='inventory_unavailable')
        unavailable = path.read_text()
        self.assertIn('UNVERIFIED', unavailable)
        self.assertNotIn('No failed user units returned', unavailable)

    def test_user_failed_inventory_includes_non_service_units(self):
        now_us = 4_000_000_000
        listing = subprocess.CompletedProcess(
            [], 0, json.dumps([{'unit': 'aged.mount', 'active': 'failed'},
                               {'unit': 'recent.path', 'active': 'failed'}]), '')
        state = {
            'aged.mount': {'ActiveState': 'failed', 'Result': 'exit-code',
                           'StateChangeTimestampMonotonic': str(now_us - 1900 * 1_000_000)},
            'recent.path': {'ActiveState': 'failed', 'Result': 'timeout',
                            'StateChangeTimestampMonotonic': str(now_us - 100 * 1_000_000)},
        }
        with patch.object(sw, 'systemctl', return_value=listing) as query, \
             patch.object(sw, 'properties', return_value=state) as show, \
             patch.object(sw.time, 'monotonic', return_value=now_us / 1_000_000):
            self.watch.update_reliability()
        query.assert_called_once_with('user', 'list-units', '--all', '--state=failed', '--output=json')
        show.assert_called_once_with('user', ['aged.mount', 'recent.path'])
        report = (self.watch.store.root / 'reliability.md').read_text()
        self.assertIn('aged.mount', report.split('## Failed more than 30 minutes\n')[1].split('\n## ')[0])
        self.assertIn('recent.path', report.split('## Other currently failed units')[1].split('\n## ')[0])

    def test_user_failed_inventory_read_failures_keep_coverage_unknown(self):
        denied = subprocess.CompletedProcess([], 1, '', 'manager unavailable')
        with patch.object(sw, 'systemctl', return_value=denied):
            self.watch.update_reliability()
        report = (self.watch.store.root / 'reliability.md').read_text()
        self.assertIn('inventory_unavailable', report)
        self.assertIn('UNVERIFIED', report)
        self.assertNotIn('No failed user units returned', report)
        listed = subprocess.CompletedProcess([], 0, '[{"unit":"failed.service","active":"failed"}]', '')
        with patch.object(sw, 'systemctl', return_value=listed), \
             patch.object(sw, 'properties', side_effect=RuntimeError('systemd_read_failed')):
            self.watch.update_reliability()
        report = (self.watch.store.root / 'reliability.md').read_text()
        self.assertIn('properties_unavailable', report)
        self.assertIn('failed.service', report)
        self.assertIn('age unavailable', report)
        self.assertNotIn('No failed user units returned', report)

    def test_reliability_update_is_part_of_scheduled_scan(self):
        self.watch.last_scan = 0
        with patch.object(self.watch, 'discover'), \
             patch.object(self.watch, 'update_reliability') as update, \
             patch.object(self.watch, 'policy_invariants'), \
             patch.object(self.watch, 'journals'), \
             patch.object(self.watch, 'loop_invariants'), \
             patch.object(self.watch, 'checkout_invariants'), \
             patch.object(self.watch, 'phone_caps_invariant'):
            self.watch.scan()
        update.assert_called_once_with()

    def test_failure_notifies_once_with_persistent_dedupe_and_digest(self):
        delivered = []
        def fake(argv, timeout=15):
            delivered.append(argv)
            return subprocess.CompletedProcess(argv, 0, '', '')
        with patch.object(sw, 'command', fake):
            ident = self.watch.record('user', 'fixture.service', [sw.event('failed')])
            self.watch.record('user', 'fixture.service', [sw.event('failed')], force=True)
            other = sw.Store(self.root / 'state')
            fingerprint = self.watch.store.db.execute('SELECT fingerprint FROM incidents WHERE id=?', (ident,)).fetchone()[0]
            self.assertEqual(other.notify(fingerprint, 'fixture.service', 'failed', ident), 'deduplicated')
            other.db.close()
        self.assertEqual(len(delivered), 1)
        self.assertEqual(delivered[0][0], 'notify-send')
        digest = self.watch.store.digest().read_text()
        self.assertIn('fixture.service', digest)
        self.assertIn('severe', digest)

    def test_unattributed_legacy_notifications_share_conservative_routine_budget(self):
        with patch.object(sw, 'command', return_value=subprocess.CompletedProcess([], 0, '', '')) as send:
            results = [self.watch.store.notify(str(i), 'fixture.service', 'failed', str(i), now=100000) for i in range(6)]
        # Unattributed legacy fingerprints conservatively share an unknown
        # routine source; they never qualify for the two reserved slots.
        self.assertEqual(results, ['delivered'] + ['rate_limited'] * 5)
        self.assertEqual(send.call_count, 1)

    def test_loop_receipts_consecutive_zero_ticks(self):
        home = self.root / 'home'
        folder = home / '.z0int/loop/reports' / str(datetime.date.today())
        folder.mkdir(parents=True)
        path = folder / 'ticks.jsonl'
        path.write_text(''.join(json.dumps({'rows_added': {'shadow_decisions': count}}) + '\n' for count in [0, 0, 0, 3]))
        self.watch.units = {('user', 'z0int-loop-tick.service'): {}}
        with patch.object(sw.Path, 'home', return_value=home), patch.object(self.watch, 'record') as record:
            self.watch.loop_invariants()
            record.assert_not_called()
            self.watch.loop_invariants(seed=True)
            self.assertEqual(record.call_args[0][2][0]['code'], 'silent_noop')

    def test_restarts_in_window_not_lifetime_and_no_remediation(self):
        self.watch.last_scan = time.time()
        self.watch.units = {('user', 'fixture.service'): {'health_invariant': {'kind': 'systemd'}}}
        with patch.object(sw, 'properties', return_value={'fixture.service': {'ActiveState': 'active', 'NRestarts': '30'}}), patch.object(self.watch, 'journals'), patch.object(self.watch, 'loop_invariants'), patch.object(self.watch, 'phone_caps_invariant'), patch.object(self.watch, 'checkout_invariants'), patch.object(self.watch, 'record') as record:
            self.watch.scan()
            self.assertEqual(record.call_args[0][2], [])
        with patch.object(sw, 'properties', return_value={'fixture.service': {'ActiveState': 'active', 'NRestarts': '33'}}), patch.object(self.watch, 'journals'), patch.object(self.watch, 'loop_invariants'), patch.object(self.watch, 'phone_caps_invariant'), patch.object(self.watch, 'checkout_invariants'), patch.object(self.watch, 'record') as record:
            self.watch.scan()
            self.assertEqual(record.call_args[0][2][0]['code'], 'restart_loop')

    def test_timer_failure_and_age(self):
        self.watch.store.set('timer-success:user:fixture.service', time.time() - 1000)
        with patch.object(sw, 'properties', return_value={'fixture.service': {'Result': 'exit-code', 'ExecMainExitTimestampMonotonic': str(int((time.monotonic() - 1000) * 1000000))}}):
            events = self.watch.invariant('user', 'fixture.timer', {'kind': 'timer', 'max_age_seconds': 600}, {}, time.time())
        self.assertEqual([e['code'] for e in events], ['timer_failed', 'timer_stale'])

    def test_failed_timer_attempt_does_not_refresh_success_age(self):
        invariant = {'kind': 'timer', 'max_age_seconds': 600}
        with patch.object(sw, 'properties', return_value={'fixture.service': {'Result': 'success', 'ActiveState': 'inactive', 'ExecMainExitTimestampMonotonic': str(int((time.monotonic() - 1000) * 1000000))}}):
            self.watch.invariant('user', 'fixture.timer', invariant, {}, time.time())
        successful_at = self.watch.store.get('timer-success:user:fixture.service')
        with patch.object(sw, 'properties', return_value={'fixture.service': {'Result': 'exit-code', 'ActiveState': 'failed', 'ExecMainExitTimestampMonotonic': str(int(time.monotonic() * 1000000))}}):
            events = self.watch.invariant('user', 'fixture.timer', invariant, {}, time.time())
        self.assertEqual(self.watch.store.get('timer-success:user:fixture.service'), successful_at)
        self.assertEqual([e['code'] for e in events], ['timer_failed', 'timer_stale'])

    def test_unknown_timer_success_is_unavailable_not_invented_age(self):
        with patch.object(sw, 'properties', return_value={'fixture.service': {'Result': 'exit-code', 'ExecMainExitTimestampMonotonic': str(int(time.monotonic() * 1000000))}}):
            events = self.watch.invariant('user', 'fixture.timer', {'kind': 'timer', 'max_age_seconds': 600}, {}, time.time())
        self.assertEqual([e['code'] for e in events], ['timer_failed', 'invariant_unavailable'])

    def test_real_http_request_bodies_and_local_summary_never_leave(self):
        secret = 'sk-test-secret-0123456789 Bearer eyJwt.private.token Cookie=SECRET kevin@example.com 192.0.2.4 https://a.test/?token=foo /home/user/private 123 Main Street Chicago 41.88,-87.63 serial-R5CY93G2WNH'
        captured = []
        decision = {'severity': 'severe', 'cause': 'failed', 'fix': 'Inspect manually', 'evidence': [0], 'confidence': .9}
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                body = self.rfile.read(int(self.headers['Content-Length']))
                captured.append({'path': self.path, 'body': json.loads(body)})
                if self.path == '/local':
                    output = {**decision, 'cause': secret, 'fix': secret}
                    value = {'choices': [{'message': {'content': json.dumps(output)}}]}
                else:
                    value = {'ok': True, 'provider': 'groq', 'model': 'openai/gpt-oss-20b', 'output': json.dumps(decision)}
                payload = json.dumps(value).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        original = sw.post
        def routed(url, body, timeout=40):
            local = url == sw.LOCAL_URL
            return original(f'http://127.0.0.1:{server.server_port}/' + ('local' if local else 'offhost'), body, timeout)
        oauth = []
        def helper(argv, **kwargs):
            oauth.append(json.loads(kwargs['input']))
            return subprocess.CompletedProcess(argv, 0, json.dumps({'ok': True, 'returned_model': 'gpt-6-luna', 'text': json.dumps(decision)}), '')
        try:
            with patch.object(sw, 'command', return_value=subprocess.CompletedProcess([], 0, '', '')):
                ident = self.watch.record('user', 'fixture.service', [sw.event('failed')], [secret])
            with patch.object(sw, 'post', routed), patch.object(sw.subprocess, 'run', helper), patch.object(self.watch.store, 'notify'):
                self.watch.triage(ident, [secret])
            self.assertIn(secret, json.dumps(captured[0]['body']))
            self.assertEqual(captured[-1]['path'], '/offhost')
            self.assertNotIn(secret, json.dumps(captured[-1]['body']))
            self.assertNotIn(secret, json.dumps(oauth))
            for marker in ['sk-test-secret', 'kevin@example.com', '192.0.2.4', 'Main Street', 'Chicago', 'serial-R5']:
                self.assertNotIn(marker, json.dumps(captured[-1]['body']))
                self.assertNotIn(marker, json.dumps(oauth))
            self.assertNotIn(secret, (self.watch.store.root / 'triage.jsonl').read_text())
            evidence = {'ok': True, 'raw_local_only': True, 'offhost_secret_matches': 0,
                        'captured_requests': captured, 'subscription_stdin': oauth}
            output = Path(os.environ.get('SERVICE_WATCH_TEST_EVIDENCE', str(self.root / 'evidence.json')))
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(evidence, indent=2))
        finally:
            server.shutdown()
            server.server_close()
            worker.join()

    def test_model_only_severe_requires_subscription_confirmation(self):
        decision = {'severity': 'warn', 'cause': 'Error rate elevated', 'fix': 'Inspect manually', 'evidence': [0], 'confidence': .8}
        ident = self.watch.record('user', 'fixture.service', [sw.event('journal_error_rate', count=10)], ['synthetic error'])
        local = {'choices': [{'message': {'content': json.dumps(decision)}}]}
        remote = {'ok': True, 'provider': 'groq', 'model': 'openai/gpt-oss-20b',
                  'output': json.dumps({**decision, 'severity': 'severe'})}
        def routed(url, body, timeout=40):
            return local if url == sw.LOCAL_URL else remote
        with patch.object(sw, 'post', routed), patch.object(sw.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '{"ok":false}', '')), patch.object(self.watch.store, 'notify') as notify:
            self.watch.triage(ident, ['synthetic error'])
            notify.assert_not_called()
        data = json.loads(self.watch.store.db.execute('SELECT data FROM incidents WHERE id=?', (ident,)).fetchone()[0])
        self.assertEqual(data['decision']['severity'], 'severe')
        self.assertFalse(data['severe_confirmed'])

    def test_local_route_comes_from_private_overlay(self):
        self.assertEqual(sw.LOCAL_URL, 'http://100.64.0.10:11530/v1/chat/completions')
        self.assertIsNone(sw.LOCAL_ROUTE_ERROR)

    def test_missing_private_key_disables_local_route_loudly(self):
        with patch.object(sw, 'LOCAL_ROUTE_ERROR', 'missing private key(s) DESKTOP_TAILNET_IP'), \
             patch.object(sw.urllib.request, 'build_opener') as opener:
            with self.assertRaisesRegex(sw.private_overlay.PrivateOverlayError, 'DESKTOP_TAILNET_IP'):
                sw.post(sw.LOCAL_URL, {'raw': 'synthetic secret'})
            opener.assert_not_called()

    def test_raw_route_fails_closed_if_host_does_not_own_address(self):
        with patch.object(sw, 'command', return_value=subprocess.CompletedProcess([], 0, '[{\"addr_info\":[{\"local\":\"127.0.0.1\"}]}]', '')), patch.object(sw.urllib.request, 'build_opener') as opener:
            with self.assertRaises(ValueError):
                sw.post(sw.LOCAL_URL, {'raw': 'synthetic secret'})
            opener.assert_not_called()

    def test_slow_model_cannot_block_scans_or_independent_watchdog(self):
        entered = threading.Event()
        release = threading.Event()
        scanned = threading.Event()
        pinged = threading.Event()
        scans, pings, model_threads = [], [], []
        decision = {'severity': 'warn', 'cause': 'synthetic error', 'fix': 'Inspect manually',
                    'evidence': [0], 'confidence': .8}
        self.watch.record('user', 'fixture.service', [sw.event('journal_error_rate', count=5)], ['synthetic error'])
        def slow_model(url, body, timeout=40):
            model_threads.append(threading.current_thread().name)
            entered.set()
            if not release.wait(3):
                raise TimeoutError('synthetic model deadline')
            if url == sw.LOCAL_URL:
                return {'choices': [{'message': {'content': json.dumps(decision)}}]}
            return {'ok': True, 'provider': 'groq', 'model': 'openai/gpt-oss-20b',
                    'output': json.dumps(decision)}
        def scan():
            scans.append(time.monotonic())
            if len(scans) >= 5:
                scanned.set()
        def notify(value):
            if value == 'WATCHDOG=1':
                pings.append(time.monotonic())
                if len(pings) >= 5:
                    pinged.set()
        daemon = threading.Thread(target=self.watch.serve, kwargs={'scan_interval': .01, 'watchdog_interval': .01})
        with patch.object(sw, 'post', slow_model), patch.object(self.watch, 'scan', scan), patch.object(sw, 'notify_systemd', notify):
            daemon.start()
            try:
                self.assertTrue(entered.wait(2))
                # Even a held state lock must not suppress systemd watchdog pings.
                with self.watch.store.lock:
                    self.assertTrue(scanned.wait(2))
                    self.assertTrue(pinged.wait(2))
                self.assertFalse(release.is_set())
                self.assertEqual(set(model_threads), {'service-watch-triage'})
            finally:
                self.watch.stop.set()
                release.set()
                daemon.join(3)
            self.assertFalse(daemon.is_alive())

    def test_watchdog_requires_recent_completed_scan_without_store_lock(self):
        self.watch.scan_watchdog_at = 100
        with self.watch.store.lock, \
                patch.object(self.watch.stop, 'wait', side_effect=[False, False, True]), \
                patch.object(sw.time, 'monotonic', side_effect=[189, 191]), \
                patch.object(sw, 'notify_systemd') as notify:
            self.watch.watchdog(.01)
        self.assertEqual(notify.call_args_list[0].args, ('WATCHDOG=1',))
        self.assertNotIn('WATCHDOG=1', notify.call_args_list[1].args[0])
        self.assertIn('stale', notify.call_args_list[1].args[0])

    def test_stalled_scan_cannot_refresh_watchdog_completion_anchor(self):
        entered, release = threading.Event(), threading.Event()
        self.watch.scan_freshness_seconds = .05
        def stalled_scan():
            entered.set()
            release.wait(3)
        daemon = threading.Thread(target=self.watch.serve,
                                  kwargs={'watchdog_interval': .01})
        stale = threading.Event()
        calls = []
        def notify(value):
            calls.append(value)
            if value.startswith('STATUS='):
                stale.set()
        with patch.object(self.watch, 'scan', stalled_scan), \
                patch.object(self.watch, 'worker', lambda: self.watch.stop.wait()), \
                patch.object(sw, 'notify_systemd', notify):
            daemon.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertTrue(stale.wait(2))
                self.assertFalse(release.is_set())
                self.assertLessEqual(self.watch.scan_watchdog_at,
                                     time.monotonic() - .05)
                self.assertFalse((self.watch.store.root / 'status.json').exists())
            finally:
                self.watch.stop.set()
                release.set()
                daemon.join(3)
        self.assertFalse(daemon.is_alive())
        stale_index = next(i for i, value in enumerate(calls) if value.startswith('STATUS='))
        self.assertNotIn('WATCHDOG=1', calls[stale_index:])

    def test_stalled_journal_read_has_real_wall_deadline(self):
        proc = subprocess.Popen([sys.executable, '-c',
                                 'import json,time; print(json.dumps({"MESSAGE":"synthetic"}),flush=True); time.sleep(5)'],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        started = time.monotonic()
        try:
            lines = sw.journal_lines(proc, .3)
            self.assertEqual(json.loads(next(lines)), {'MESSAGE': 'synthetic'})
            with self.assertRaises(subprocess.TimeoutExpired):
                list(lines)
            self.assertLess(time.monotonic() - started, 2)
        finally:
            proc.kill()
            proc.communicate()
            proc.stdout.close()

    def test_post_refuses_redirects(self):
        captured = []
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                captured.append(self.path)
                self.send_response(307)
                self.send_header('Location', '/offhost')
                self.end_headers()
        server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with self.assertRaises(Exception):
                sw.post(f'http://127.0.0.1:{server.server_port}/local', {'raw': 'synthetic_secret'})
            self.assertEqual(captured, ['/local'])
        finally:
            server.shutdown()
            server.server_close()
            worker.join()


if __name__ == '__main__':
    unittest.main()
