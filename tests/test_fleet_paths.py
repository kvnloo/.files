import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import fleet_paths

# Fixture local config; never the real .env.local.
DESKTOP = {'DOTFILES_LOCAL_ENV': os.devnull, 'FLEET_DESKTOP_HOST': 'desktop', 'ZER0_STORAGE_ROOT': '/srv/bulk'}


class FleetPathsTests(unittest.TestCase):
    def test_explicit_run_override(self):
        with patch.dict(os.environ, {'FLEET_RUNS': '/bulk/custom', 'FLEET_STATE': '/state'}, clear=True):
            self.assertEqual(fleet_paths.runs_dir(), Path('/bulk/custom'))

    def test_isolated_state_override(self):
        with patch.dict(os.environ, {'FLEET_STATE': '/test/state'}, clear=True):
            self.assertEqual(fleet_paths.runs_dir(), Path('/test/state/runs'))

    def test_desktop_fails_closed_without_mount(self):
        with patch.dict(os.environ, DESKTOP, clear=True), patch.object(fleet_paths.socket, 'gethostname', return_value='desktop'), patch.object(os.path, 'ismount', return_value=False):
            with self.assertRaisesRegex(RuntimeError, 'not mounted'):
                fleet_paths.runs_dir()

    def test_desktop_uses_bulk_disk(self):
        with patch.dict(os.environ, DESKTOP, clear=True), patch.object(fleet_paths.socket, 'gethostname', return_value='desktop'), \
             patch.object(os.path, 'ismount', return_value=True), patch.object(Path, 'home', return_value=Path('/home/user')):
            self.assertEqual(fleet_paths.runs_dir(), Path('/srv/bulk/host-offload/home_user_.local_state_fleet_runs'))

    def test_desktop_matches_legacy_host_name(self):
        with patch.dict(os.environ, DESKTOP, clear=True), patch.object(fleet_paths.socket, 'gethostname', return_value='0'):
            self.assertEqual(fleet_paths.storage_policy()['source_retention_days'], 7)

    def test_other_host_keeps_home_state(self):
        with patch.dict(os.environ, DESKTOP, clear=True), patch.object(fleet_paths.socket, 'gethostname', return_value='other'):
            self.assertEqual(fleet_paths.runs_dir(), Path.home() / '.local/state/fleet/runs')


if __name__ == '__main__':
    unittest.main()
