"""Regression tests for Phase 7D.3 adaptive scheduling and zero stale activation."""
import json
import random
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_daemon import gmd
import providers as p
import waybridge as wb


class Phase7D3AdaptiveAndSafetyTests(unittest.TestCase):
    def test_adaptive_delay_scales_on_burst_and_resets_when_isolated(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            # Isolated focus switch (even 2 paired events: workspace + wlr) stays at 35 ms.
            self.assertEqual(d._adaptive_probe_delay(now=10.00), 35)
            self.assertEqual(d._adaptive_probe_delay(now=10.02), 35)
            # Moderate transition scales to 150 ms.
            self.assertEqual(d._adaptive_probe_delay(now=10.10), 150)
            self.assertEqual(d._adaptive_probe_delay(now=10.20), 150)
            # Rapid burst scales to 350 ms.
            self.assertEqual(d._adaptive_probe_delay(now=10.30), 350)
            self.assertEqual(d._adaptive_probe_delay(now=10.40), 350)
            # After >1.0s idle, single-window discovery returns immediately to 35 ms.
            self.assertEqual(d._adaptive_probe_delay(now=12.00), 35)

    def test_zero_stale_activation_across_1000_randomized_transitions(self):
        rng = random.Random(7430)
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            d.worker = Mock()
            d.out = Mock(tree_seq=0)
            d.out.emit_menu = Mock()
            d.registrar = Mock(registrations={}, snapshot=Mock(return_value={'caches': {}, 'registrations': []}))
            d.fallback = Mock(build_tree=Mock(return_value=([], {})))
            d.store = Mock(match=Mock(return_value=None))

            bridge = wb.WaylandBridge()
            self.addCleanup(bridge.stop)
            bridge._health_state = p.EvidenceState.KNOWN
            d.wayland = bridge

            apps = ['org.test.A', 'org.test.B', 'org.test.C', 'org.test.D']
            stale_tokens = []
            stale_activations = 0
            timer_id = {'n': 1}
            scheduled = []

            def fake_timeout(_ms, fn, *args):
                tid = timer_id['n']
                timer_id['n'] += 1
                scheduled.append((fn, args))
                return tid

            with patch.object(gmd.GLib, 'timeout_add', side_effect=fake_timeout), \
                    patch.object(gmd.GLib, 'source_remove'):
                for i in range(1000):
                    app = rng.choice(apps)
                    wid = 10 + (i % 5)
                    life = bridge._lifetimes.register(wid)
                    win = wb.Toplevel(wid, lifetime=life)
                    win.app_id = app
                    win.activated = rng.choice((True, True, False))
                    bridge.toplevels[wid] = win
                    bridge.focused_wid = wid

                    # Capture a pre-transition revision/generation to replay later.
                    if i > 0:
                        stale_tokens.append((d.generation, d.out.tree_seq))
                    d.resolve()
                    # Authorization MUST be invalidated synchronously on every switch.
                    # emit_current() may record an empty 'none' revision for the clear.
                    self.assertTrue(
                        all(gen == d.generation and src == 'none' and not acts
                            for gen, src, acts in d.revisions.values()),
                        f'stale revision remained after resolve: {d.revisions}',
                    )
                    self.assertIsNone(d.target)
                    self.assertEqual(d._target_observed_at, 0.0)
                    # Publish a synthetic menu revision for this transition.
                    d.out.tree_seq += 1
                    d.revisions[d.out.tree_seq] = (d.generation, 'shortcut', {'Open': 'ctrl+o'})

                    # Randomly replay an obsolete revision from an earlier transition.
                    if stale_tokens and rng.random() < 0.5:
                        _old_gen, old_rev = rng.choice(stale_tokens[-20:])
                        err = d._revision_error(old_rev, 'Open')
                        if err is None:
                            stale_activations += 1

                    # Randomly fire an obsolete probe timer callback.
                    if len(scheduled) > 1 and rng.random() < 0.3:
                        fn, args = scheduled.pop(0)
                        fn(*args)

                self.assertEqual(stale_activations, 0)
                # Only the final settled probe could have been launched; none of the
                # 999 obsolete callbacks were allowed to submit a worker probe.
                self.assertEqual(d.worker.submit.call_count, 0)

    def test_stdout_bridge_reuses_pre_serialized_tree(self):
        out = gmd.StdoutBridge()
        out.line = Mock()
        tree = [{'label': 'File', 'key': 'File', 'enabled': True}]
        encoded = json.dumps(tree)
        with patch.object(gmd.json, 'dumps', side_effect=AssertionError('re-serialized!')):
            out.emit_menu('org.test.App', 'Title', 'dbusmenu', tree,
                          window_id=1, encoded_tree=encoded)
        out.line.assert_called_once()
        self.assertEqual(out.line.call_args.args[0]['tree'], tree)


if __name__ == '__main__':
    unittest.main()
