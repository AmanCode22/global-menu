"""Phase 8A regression tests: startup init, accelerator labels and D-BusMenu state."""
import tempfile
import unittest
from unittest.mock import Mock

from test_daemon import gmd
from menu_item import DbusAppMenuItem


class Phase8ARegressionTests(unittest.TestCase):
    def test_fresh_daemon_features_does_not_crash_before_resolve(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            d.registrar = Mock(owned=False)
            d.store = Mock(mappings={})
            d.keyer = Mock(available=Mock(return_value=False))
            feats = d._features()
            self.assertEqual(feats['capabilityLevel'], 'D')
            self.assertFalse(feats['nativeExporterSelectionAvailable'])

    def test_accel_label_normalizes_keysyms_and_keeps_literal_plus(self):
        self.assertEqual(gmd.accel_label('<Ctrl>plus'), 'Ctrl++')
        self.assertEqual(gmd.accel_label('<Control>Return'), 'Ctrl+Enter')
        self.assertEqual(gmd.accel_label('<Shift>Return'), 'Shift+Enter')
        self.assertEqual(gmd.accel_label('<Control><Shift>Escape'), 'Ctrl+Shift+Esc')
        self.assertEqual(gmd.accel_label('<Primary>Page_Up'), 'Ctrl+Page Up')
        self.assertEqual(gmd.accel_label('<Ctrl>ISO_Left_Tab'), 'Ctrl+Shift+Tab')
        self.assertEqual(gmd.accel_label('<Ctrl>'), 'Ctrl')

    def test_dbusmenu_toggle_indeterminate_and_shortcut_guards(self):
        item = DbusAppMenuItem([1, {'label': 'Check', 'toggle-type': 'checkmark', 'toggle-state': 1}, []], [])
        self.assertTrue(item.toggle_state)
        item.update_props({'toggle-state': -1})
        self.assertFalse(item.toggle_state, 'indeterminate (-1) must not appear checked')
        item.update_props({'toggle-state': 0})
        self.assertFalse(item.toggle_state)
        item.update_props({'toggle-state': 1})
        self.assertTrue(item.toggle_state)

        empty_inner = DbusAppMenuItem([2, {'label': 'NoKey', 'shortcut': [[]]}, []], [])
        self.assertEqual(empty_inner.accel, '')
        plain = DbusAppMenuItem([3, {'label': 'StrKey', 'shortcut': '<Ctrl>k'}, []], [])
        self.assertEqual(plain.accel, '<Ctrl>k')


if __name__ == '__main__':
    unittest.main()
