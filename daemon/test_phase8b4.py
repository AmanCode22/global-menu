"""Phase 8B.4 targeted activation and state-transition regressions."""
import tempfile
import unittest
from unittest.mock import Mock

from test_daemon import gmd


class Phase8B4ActivationTests(unittest.TestCase):
    def test_empty_known_workspace_clears_stale_window_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            events = []
            d.out = gmd.StdoutBridge()
            d.out.line = events.append
            d.wayland = Mock()
            d.wayland.has_toplevels.return_value = True
            d.wayland.window_state.return_value = {
                'appId': 'org.gnome.TextEditor',
                'title': 'New Document (Draft) - Text Editor',
                'maximized': False,
                'minimized': False,
                'fullscreen': False,
            }
            d._workspace_watch = 1
            d._focused_space = 2
            d._workspaces = {2: {'id': 2, 'active_window_id': None, 'output': 'winit'}}

            d._emit_window_state()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]['type'], 'window')
            self.assertTrue(events[0]['desktop'])
            self.assertEqual(events[0]['desktopState'], 'known')
            self.assertIsNone(events[0]['state'])

            d._workspaces[2]['active_window_id'] = 7
            d._emit_window_state()
            self.assertEqual(len(events), 2)
            self.assertFalse(events[1]['desktop'])
            self.assertEqual(events[1]['desktopState'], 'known')
            self.assertEqual(events[1]['state']['appId'], 'org.gnome.TextEditor')

    def test_clear_manual_exporter_immediately_downgrades_capabilities(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            events = []
            d.out = gmd.StdoutBridge()
            d.out.line = events.append
            d._ready = True
            d.registrar = Mock(owned=True)
            d.store = Mock(mappings={})
            d.keyer = Mock()
            d.keyer.available.return_value = True
            d.wayland = Mock()
            d.wayland.has_toplevels.return_value = True
            d.wayland.manager_version = 3
            d.wayland.capabilities.return_value = {
                'connectionState': 'ready',
                'connectionEpoch': 1,
                'capabilitySet': [
                    'active_window', 'connection_health', 'fullscreen',
                    'window_enumeration', 'window_management',
                ],
                'health': 'known',
            }
            reader = Mock()
            reader.stopped = False
            reader.empty.return_value = False
            d.reader = reader
            d._manual_exporter = {'kind': 'dbusmenu', 'sender': ':1.3', 'menu_path': '/MenuBar'}
            d.source_name = 'dbusmenu'
            d._publish_capabilities()
            caps = [e['features'] for e in events if e.get('type') == 'capabilities']
            self.assertEqual(caps[-1]['capabilityLevel'], 'C')
            self.assertTrue(caps[-1]['manualSelection'])
            self.assertTrue(caps[-1]['nativeMenuAvailable'])

            d._clear_manual_exporter()
            reader.stop.assert_called_once()
            caps = [e['features'] for e in events if e.get('type') == 'capabilities']
            self.assertEqual(caps[-1]['capabilityLevel'], 'B')
            self.assertFalse(caps[-1]['manualSelection'])
            self.assertFalse(caps[-1]['nativeMenuAvailable'])

    def test_disabled_accesskit_item_and_stale_revision_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            events = []
            d.out = gmd.StdoutBridge()
            d.out.line = events.append
            d._ready = True
            d.source_name = 'atspi'
            d.generation = 5
            d.out.tree_seq = 7
            d.last_tree = [{
                'label': 'Font', 'key': 'grp', 'enabled': True,
                'children': [{'label': 'Font', 'key': 'font-disabled', 'enabled': False}],
            }]
            d.shortcut_actions = {}
            d.revisions[7] = (5, 'atspi', {})

            d._run_command({
                'cmd': 'activate', 'requestId': 'r-disabled', 'label': 'Menu action',
                'id': 7, 'menuId': 7, 'key': 'font-disabled',
            })
            self.assertEqual(events[-1]['type'], 'command-result')
            self.assertFalse(events[-1]['ok'])

            d._run_command({
                'cmd': 'activate', 'requestId': 'r-stale', 'label': 'Menu action',
                'id': 6, 'menuId': 6, 'key': 'font-disabled',
            })
            self.assertEqual(events[-1]['type'], 'command-result')
            self.assertFalse(events[-1]['ok'])


if __name__ == '__main__':
    unittest.main()
