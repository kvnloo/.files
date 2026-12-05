"""The untracked local config: lookup order, parsing, ${KEY} filling, registry merge, loud failures."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_ENV = ROOT / '.env.example'
EXAMPLE_HOSTS = ROOT / 'config/hosts.example.yaml'
sys.path.insert(0, str(ROOT / 'scripts'))
import private_overlay as po  # noqa: E402
import yaml  # noqa: E402


class Overlay(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {'DOTFILES_LOCAL_ENV': str(EXAMPLE_ENV),
                                          'DOTFILES_LOCAL_HOSTS': str(EXAMPLE_HOSTS)})
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in po.parse_env(EXAMPLE_ENV.read_text()):
            os.environ.pop(key, None)

    def test_example_is_plain_key_value_for_systemd_and_shell(self):
        for line in EXAMPLE_ENV.read_text().splitlines():
            if line and not line.startswith('#'):
                self.assertRegex(line, r'^[A-Z][A-Z0-9_]*=[^\s"\']+$')

    def test_parse_env_accepts_legacy_export_quotes_and_comments(self):
        self.assertEqual(po.parse_env('# c\n\nexport A=1\nB="x y"\nC=\'z\'\n'), {'A': '1', 'B': 'x y', 'C': 'z'})
        with self.assertRaises(po.PrivateOverlayError):
            po.parse_env('not a pair\n')

    def test_expand_fills_and_fails_loudly_on_unset_key(self):
        self.assertEqual(po.expand('http://${DESKTOP_TAILNET_IP}:8212'), 'http://100.64.0.10:8212')
        with self.assertRaisesRegex(po.PrivateOverlayError, r'NOT_A_KEY.*\.env\.example'):
            po.expand('${NOT_A_KEY}')
        self.assertEqual(po.expand('$1 $fail "$KUBERNETES_SERVICE_HOST"'), '$1 $fail "$KUBERNETES_SERVICE_HOST"')

    def test_process_environment_overrides_file(self):
        with patch.dict(os.environ, {'DESKTOP_TAILNET_IP': '100.64.0.99'}):
            self.assertEqual(po.require('DESKTOP_TAILNET_IP'), '100.64.0.99')

    def test_get_returns_default_only_when_unset(self):
        self.assertEqual(po.get('TAILNET_DOMAIN', 'x'), 'example.ts.net')
        self.assertEqual(po.get('NOT_A_KEY', 'fallback'), 'fallback')
        self.assertIsNone(po.get('NOT_A_KEY'))

    def test_missing_file_is_an_error_not_a_default(self):
        with tempfile.TemporaryDirectory() as empty, \
                patch.dict(os.environ, {'DOTFILES_LOCAL_ENV': f'{empty}/.env.local'}):
            self.assertEqual(po.load_env(), {})
            with self.assertRaisesRegex(po.PrivateOverlayError, 'DESKTOP_TAILNET_IP'):
                po.require('DESKTOP_TAILNET_IP')

    def test_lookup_prefers_repo_env_local_then_legacy_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, home = Path(tmp, 'repo'), Path(tmp, 'home')
            (home / '.config/dotfiles').mkdir(parents=True)
            repo.mkdir()
            (home / '.config/dotfiles/private.env').write_text('K=legacy\n')
            env = {k: v for k, v in os.environ.items() if k != 'DOTFILES_LOCAL_ENV'}
            with patch.object(po, 'REPO', repo), patch.dict(os.environ, {**env, 'HOME': str(home)}, clear=True):
                self.assertEqual(po.require('K'), 'legacy')
                (repo / '.env.local').write_text('K=canonical\n')
                self.assertEqual(po.require('K'), 'canonical')

    def test_registry_merge_adds_local_addresses_by_alias(self):
        public = yaml.safe_load((ROOT / 'config/fleet/nodes.yaml').read_text())
        self.assertFalse(any('tailnet_ip' in n for n in public['nodes'].values()))
        merged = po.merge_registry(public)
        laptop = next(name for name, n in public['nodes'].items() if 'laptop' in n.get('aliases', []))
        self.assertEqual(merged['nodes'][laptop]['tailnet_ip'], '100.64.0.11')
        self.assertEqual(merged['nodes'][laptop]['ssh_port'], 2222)
        self.assertEqual(merged['nodes']['omarchy-phone']['android'],
                         {**public['nodes']['omarchy-phone']['android'], 'adb_host': '100.64.0.13'})
        needs = {name: ['tailnet_ip'] for name, n in public['nodes'].items() if n.get('kind') != 'boat'}
        self.assertEqual(po.missing_node_keys(merged['nodes'], needs), [])

    def test_registry_merge_refuses_unknown_node(self):
        with self.assertRaisesRegex(po.PrivateOverlayError, 'phantom'):
            po.merge_registry({'nodes': {'a': {'aliases': ['b']}}}, {'nodes': {'phantom': {'tailnet_ip': '100.64.0.1'}}})

    def test_cli_check_get_and_render(self):
        tool = [sys.executable, str(ROOT / 'scripts/private-overlay')]
        env = {**os.environ}
        self.assertEqual(subprocess.run(tool + ['check'], env=env, capture_output=True).returncode, 0)
        got = subprocess.run(tool + ['get', 'LAPTOP_TAILNET_IP'], env=env, capture_output=True, text=True)
        self.assertEqual(got.stdout.strip(), '100.64.0.11')
        with tempfile.TemporaryDirectory() as empty:
            env['DOTFILES_LOCAL_ENV'] = f'{empty}/.env.local'
            failed = subprocess.run(tool + ['render', str(ROOT / 'config/tern/hosts.names')],
                                    env=env, capture_output=True, text=True)
            self.assertEqual(failed.returncode, 1)
            self.assertIn('DESKTOP_TAILNET_IP', failed.stderr)
            self.assertEqual(failed.stdout, '')
            self.assertEqual(subprocess.run(tool + ['check'], env=env, capture_output=True).returncode, 1)

    def test_shell_twin_exports_without_overriding(self):
        script = (f'. {ROOT}/scripts/lib/local-env.sh; '
                  'printf "%s %s\\n" "$DESKTOP_TAILNET_IP" "$TAILNET_DOMAIN"')
        env = {**os.environ, 'TAILNET_DOMAIN': 'already.set'}
        out = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True)
        self.assertEqual(out.stdout, '100.64.0.10 already.set\n', out.stderr)


if __name__ == '__main__':
    unittest.main()
