"""Model live AT-SPI object churn, using actual Session traversal and dispatch."""
import json
import os
from pathlib import Path
import stat
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from test_daemon import focused_bridge, gmd
import accessible as a
from compatibility import Refused, proxy_socket, unique_process_window
from keyer import Keyer

ACTIVE = {8,25,30}


class Bus:
    def __init__(self):
        self.objects = {}
        self.events = []
        self.owner = ':1.42'
        self.add('root',75,'', ['frame'])
        self.add('frame',23,'Private title', ['bar'])
        self.add('bar',34,'', ['heading'])
        self.add('heading',33,'File', ['print'])
        self.add('print',35,'Print…')

    def add(self, path, role, name, children=(), state=ACTIVE, action='click'):
        self.objects[path] = dict(role=role,name=name,children=list(children),
                                  state=set(state),action=action)

    def ref(self, path):
        return self.owner, '/org/a11y/atspi/accessible/' + path

    def get_object(self, owner, path, introspect):
        assert owner == self.owner and not introspect
        key = path.rsplit('/',1)[1]
        item = self.objects[key]
        class Object:
            def GetChildren(obj, timeout):
                return [self.ref(k) for k in item['children']]

            def GetRole(obj, timeout):
                return item['role']

            def Get(obj, iface, prop, timeout):
                assert (iface,prop) == (a.ACC,'Name')
                return item['name']

            def GetState(obj, timeout):
                mask = sum(1 << bit for bit in item['state'])
                return [mask & 0xffffffff, mask >> 32]

            def GetActions(obj, timeout):
                return [(item['action'], '', item.get('binding',''))]

            def GetRelationSet(obj, timeout):
                if 'controls' in item:
                    return [(3,[self.ref(item['controls'])])]
                return [(15,[self.ref(item['parent'])])] if 'parent' in item else []

            def DoAction(obj, index, timeout):
                assert index == 0
                self.events.append(key)
                if 'on_open' in item:
                    item['on_open']()
                return True
        return Object()


class Wire(unittest.TestCase):
    def setUp(self):
        for field,value in [('Interface',lambda obj,interface:obj),('Int32',int)]:
            stub = patch.object(a.dbus,field,value,create=True)
            stub.start()
            self.addCleanup(stub.stop)
        self.b = Bus()
        self.s = object.__new__(a.Session)
        self.s.bus, self.s.root = self.b,self.b.ref('root')
        self.s.work,self.s.app = False,'unknown'
        self.s.end = time.monotonic()+3
        self.s.guard,self.s.keyer,self.s.opened = Mock(),Mock(),False

    def test_wrapped_electron_bar_and_detached_menu(self):
        b = self.b
        b.objects['bar']['children'] = ['outer']
        b.add('outer',39,'',['hidden','inner'])
        b.add('hidden',39,'',state=set())
        b.add('inner',39,'',['menu'])
        b.add('menu',33,'',['heading'])
        b.add('heading',35,'File',state=ACTIVE | {9})
        b.add('window',23,'',['popup'],state=ACTIVE | {1})
        b.add('popup',34,'File',['wrapper'])
        b.add('wrapper',39,'',['rows'])
        b.add('rows',39,'',['contents'])
        b.add('contents',33,'File',['print'])
        def show():
            b.objects['heading']['state'].add(10)
            b.objects['root']['children'].append('window')
        def close(key):
            b.objects['heading']['state'].discard(10)
            b.objects['root']['children'].remove('window')
            return True
        b.objects['heading']['on_open'] = show
        self.s.keyer.send.side_effect = close
        menus = self.s.learn()
        head = menus[0]
        self.assertEqual(head['children'][0]['label'], 'Print…')
        self.assertTrue(a.render(menus, {}))
        self.s.check_bar(head)
        # Frame allocation changes after a restart. Rebind only the live
        # frame, leaving the saved route intact.
        b.add('other',23,'')
        b.objects['root']['children'].append('other')
        before = list(head['popup'])
        child_before = list(head['children'][0]['route'])
        self.s.activate([head,head['children'][0]])
        self.assertEqual(b.events[-1], 'print')
        self.assertEqual(head['popup'], before)
        self.assertEqual(head['children'][0]['route'], child_before)
        close('Escape')
        b.objects['root']['children'].remove('other')
        show()
        self.assertEqual(self.s.popup(head,head['popup']), b.ref('contents'))
        b.objects['window']['state'].discard(1)
        self.assertRaises(Refused,self.s.popup,head,head['popup'])
        b.objects['window']['state'].add(1)
        b.objects['popup']['name'] = 'Other'
        self.assertRaises(Refused,self.s.popup,head,head['popup'])
        b.objects['hidden']['state'].add(a.SHOWING)
        self.assertRaises(Refused,self.s.check_bar,head)

    def test_retained_hidden_bar(self):
        self.s.app = a.NOTION
        bar = self.b.objects['bar']
        bar['state'].discard(a.SHOWING)
        self.s.keyer.send.side_effect = lambda key: bar['state'].add(a.SHOWING) or True
        self.assertTrue(self.s.learn()[0]['hidden'])
        self.s.keyer.send.assert_called_once_with('Alt_L')

    def test_document_and_menu_pruning(self):
        self.b.objects['frame']['children'].append('body')
        for role in (82,92,93,94,95,96):
            self.b.add('body',role,'',['missing'] * 801)
            self.assertEqual(len(list(self.s.walk())), 4)
            self.assertEqual(self.s.learn()[0]['children'][0]['label'], 'Print…')

    def test_controller_only_popup(self):
        b = self.b
        b.add('popup',41,'')
        b.objects['heading']['controls'] = 'popup'
        self.assertTrue(self.s.associated(b.ref('popup'),b.ref('heading'),'File',True))
        b.objects['heading']['controls'] = 'other'
        b.objects['popup']['name'] = 'File'
        self.assertFalse(self.s.associated(b.ref('popup'),b.ref('heading'),'File',False))

    def test_history_bindings(self):
        self.assertEqual(a.command('Back Ctrl+['), 'Back')
        self.assertEqual(a.command('Forward Ctrl+]'), 'Forward')

    def test_workbuddy_labels(self):
        for raw, expected, hint in [('Undo(U) Ctrl+Z','Undo(U)','<Ctrl>Z'),
                                    ('Redo(R) Ctrl+Y','Redo(R)','<Ctrl>Y'),
                                    ('Copy(C) Ctrl+C','Copy(C)','<Ctrl>C'),
                                    ('Copy(C)\tCtrl+C','Copy(C)','<Ctrl>C'),
                                    ('Zoom In Ctrl++','Zoom In','<Ctrl>+'),
                                    ('Paste','Paste','<Control>v')]:
            with self.subTest(raw=raw):
                self.b.objects['print'].update(name=raw,binding=';Alt+E;<Control>v')
                head = self.s.learn()[0]
                leaf = head['children'][0]
                self.assertEqual((leaf['label'],leaf['accel']),(expected,hint))
                self.s.activate([head,leaf])
        self.assertEqual(self.b.events,['print']*6)

    def test_accesskit_parenthesized_accelerators(self):
        for raw, expected, hint in [
            ('Save (Ctrl+S, Alt+2)', 'Save', '<Ctrl>S'),
            ('Home (Alt+1)', 'Home', '<Alt>1'),
            ('Start from Beginning (Ctrl+Shift+Enter, Alt+6)',
             'Start from Beginning', '<Ctrl><Shift>Enter'),
            ('Export (Alt+3)', 'Export', '<Alt>3'),
            ('Search commands (⇧⌘P)', 'Search commands (⇧⌘P)', ''),
            ('Open (Recent)', 'Open (Recent)', ''),
            ('Save (Ctrl+S, custom)', 'Save (Ctrl+S, custom)', ''),
            ('Copy(C) Ctrl+C', 'Copy(C)', '<Ctrl>C'),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(a.split_label(raw), (expected, hint))
        # Explicit mappings still require the exact raw name, not the
        # normalized display label. Unknown shortcuts remain untrusted.
        self.b.add('bar', 63, 'Toolbar', ['control'])
        self.b.add('control', 43, 'Export (Alt+3)')
        self.s.control(dict(role=43, name='Export (Alt+3)'))
        self.assertRaises(Refused, self.s.control, dict(role=43, name='Export'))
        self.assertEqual(self.b.events, ['control'])

    def test_generic_and_private(self):
        self.b.objects['heading'].update(name='Werkzeuge',children=['print','recent','path'])
        self.b.objects['print']['name'] = 'Bild drehen'
        self.b.add('recent',33,'Recent Documents',['secret'])
        self.b.add('secret',35,'Private name')
        self.b.add('path',35,'/home/private/example.pdf')
        menus = self.s.learn()
        self.assertEqual(len(menus[0]['children']),1)
        saved = a.persistent(menus)
        for forbidden in ('Private','Werkzeuge','Bild drehen','/home','_state',':1.42'):
            self.assertNotIn(forbidden,json.dumps(saved))
        self.assertFalse(a.render(saved,{})[0]['enabled'])
        self.s.refresh(saved)
        self.assertEqual(a.render(saved,{})[0]['children'][0]['label'],'Bild drehen')
        self.b.objects['print']['name'] = 'Other action'
        self.assertRaises(Refused,self.s.activate,[saved[0],saved[0]['children'][0]])

    def test_workbuddy_standalone_about(self):
        self.s.work = True
        self.b.add('about',33,'About(A)',action='')
        self.b.objects['bar']['children'].append('about')
        self.assertEqual(len(self.s.learn()),1)
        self.assertEqual(self.b.events,[])

    def test_only_dynamic_popup(self):
        self.b.add('history',33,'History')
        self.b.add('private',35,'Private title')
        self.b.objects['bar']['children'].append('history')
        self.b.objects['history']['on_open'] = lambda: self.b.objects['history'].update(children=['private'])
        def dismiss(key):
            self.assertEqual(key, 'Escape')
            self.b.objects['history']['children'] = []
            return True
        self.s.keyer.send.side_effect = dismiss
        learned = self.s.learn()
        self.assertEqual(len(learned),1)
        self.assertNotIn('Private',json.dumps(a.persistent(learned)))
        self.assertEqual(self.b.events,['history'])

    def test_open_menu_is_untouched(self):
        self.b.objects['heading']['state'].add(10)
        self.assertRaises(Refused,self.s.learn)
        self.assertFalse(self.s.opened)
        self.assertEqual(self.b.events,[])

    def test_hidden_target(self):
        self.b.objects['print']['state'] = {8,25}
        head = self.s.learn()[0]
        self.assertRaises(Refused,self.s.activate,[head,head['children'][0]])
        self.assertEqual(self.b.events,[])

    def test_live_state(self):
        self.b.add('radio',45,'Fit Width',state=ACTIVE|{4})
        self.b.add('check',8,'Show Grid',state={25,30})
        self.b.objects['heading']['children'] = ['radio','check']
        saved = a.persistent(self.s.learn())
        self.assertNotIn('_state',json.dumps(saved))
        for flag in (True,False):
            self.b.objects['radio']['state'] = ACTIVE | ({4} if flag else set())
            self.b.objects['check']['state'] = {25,30} if flag else ACTIVE|{4}
            radio,check = a.render(self.s.refresh(saved),{})[0]['children']
            self.assertEqual((radio['toggleType'],radio['toggleState']),('radio',flag))
            self.assertEqual((check['enabled'],check['toggleState']),(not flag,not flag))

    def detached(self):
        b = self.b
        b.add('heading',35,'File',state=ACTIVE|{42})
        b.add('popupWindow',69,'',['popup'])
        b.add('popup',41,'',['nested'])
        b.objects['popup']['parent'] = 'heading'
        b.add('nested',33,'Export',state=ACTIVE|{9})
        b.add('secondWindow',69,'',['second'])
        b.add('second',33,'Export',['print'])
        b.objects['heading']['on_open'] = lambda: b.objects['root'].update(children=['frame','popupWindow'])
        b.objects['nested']['on_open'] = lambda: b.objects['root'].update(
            children=['frame','popupWindow','secondWindow'])

        def dismiss(key):
            self.assertEqual(key, 'Escape')
            b.objects['root']['children'].pop()
            return True
        self.s.keyer.send.side_effect = dismiss

    def test_detached_nested(self):
        self.detached()
        menus = self.s.learn()
        self.assertEqual(self.b.events,['heading','nested'])
        self.assertEqual(self.b.objects['root']['children'], ['frame'])
        self.assertEqual(self.s.keyer.send.call_count, 2)
        self.b.objects['print']['name'] = 'Print…'
        actions = {}
        a.render(a.persistent(menus),actions)
        self.s.walk = Mock(side_effect=AssertionError('warm traversal'))
        self.s.activate(next(iter(actions.values())))
        self.assertEqual(self.b.events[-3:],['heading','nested','print'])

    def test_detached_wrong_parent(self):
        self.detached()
        menus = self.s.learn()
        self.b.objects['popup'].update(name='File',parent='frame')
        actions = {}
        a.render(menus,actions)
        self.assertRaises(Refused,self.s.activate,next(iter(actions.values())))
        self.assertNotIn('print',self.b.events)

    def workbuddy(self):
        """Historical indices, synthetic containers, relations and transient IDs."""
        b = self.b
        self.s.work, self.s.app = True, 'WorkBuddy AI'
        b.add('unused',43,'Private document')
        parent = 'frame'
        for i,index in enumerate([0,0,0,0,0,0,1,0]):
            child = 'panel%d' % i
            b.objects[parent]['children'] = ['unused'] * index + [child]
            b.add(child,39,'')
            parent = child
        b.add('strip',39,'',['bar'])
        b.objects['bar']['children'] = ['edit','unused','help']
        b.add('edit',35,'Edit(E)',action='')
        b.add('help',35,'Help(H)',action='')
        b.add('doc',95,'',['unrelated'])
        b.add('unrelated',41,'Help(H)',['private'])
        b.add('private',35,'Private conversation')
        b.add('resource',35,'Resource Usage',action='')
        b.add('undo',35,'Undo(U) Ctrl+Z',action='')
        b.add('sep',50,'')
        b.add('diagnostics',35,'Diagnostics',action='')
        b.add('editPopup',41,'',['undo'])
        b.add('helpPopup',41,'',['diagnostics','sep','resource'])
        base = ['strip','unused','unused','unused']
        b.objects[parent]['children'] = base

        def show(key):
            self.assertEqual(b.objects[parent]['children'],base)
            b.objects[parent]['children'] = base + [key+'Popup','doc']
        for key in ('edit','help'):
            b.objects[key+'Popup']['parent'] = key
            b.objects[key]['on_open'] = lambda k=key: show(k)

        def close(key):
            self.assertEqual(key,'Escape')
            b.events.append('Escape')
            b.objects[parent]['children'] = base
            return True
        self.s.keyer.send.side_effect = close
        return parent

    def test_shared_window_routes_and_cleanup(self):
        self.workbuddy()
        menus = self.s.learn()
        self.assertEqual(self.b.events,['edit','Escape','help','Escape'])
        self.assertFalse(self.s.opened)
        head = menus[1]
        self.assertEqual(head['route'],[0,0,0,0,0,0,0,1,0,0,0,2])
        leaf = head['children'][2]
        self.assertEqual(leaf['route'],[0,0,0,0,0,0,0,1,0,4,2])
        self.assertEqual(leaf['label'],'Resource Usage')
        self.assertNotIn('Private',str(menus))

    def test_workbuddy_warm_dispatch(self):
        self.workbuddy()
        saved = a.persistent(self.s.learn())
        self.s.walk = Mock(side_effect=AssertionError('cached replay scanned'))
        self.b.owner = ':1.99'
        self.s.root = self.b.ref('root')
        self.b.events.clear()
        self.s.refresh(saved)
        self.assertEqual(self.b.events,[])
        d = gmd.GlobalMenuDaemon('/unused','')
        d.config['accessibleMenus'] = True
        d.target = (1,self.s.app,20,'start')
        focused_bridge(self, d)
        d.worker = Mock()
        d._show_accessible(saved)
        item = d.last_tree[1]['children'][2]
        self.assertTrue(item['deferred'])
        self.assertFalse(item['enabled'])
        d._dispatch(item['key'])
        chain = d.worker.submit.call_args.args[-1]
        self.s.activate(chain)
        self.assertEqual(self.b.events,['help','resource'])

    def test_cached_disabled_resource_refused(self):
        self.workbuddy()
        menus = a.persistent(self.s.learn())
        self.b.objects['resource']['state'] = {25,30}
        self.s.refresh(menus)
        actions = {}
        tree = a.render(menus,actions)
        key = tree[1]['children'][2]['key']
        self.assertRaises(Refused,self.s.activate,actions[key])
        self.assertNotIn('resource',self.b.events)

    def test_manual_refresh_cleans_each_heading(self):
        self.workbuddy()
        menus = a.persistent(self.s.learn())
        self.b.events.clear()
        self.b.objects['resource']['state'] = {25,30}
        self.s.refresh(menus,reveal=True)
        self.assertEqual(self.b.events,['edit','Escape','help','Escape'])
        item = a.render(menus,{})[1]['children'][2]
        self.assertFalse(item['enabled'] or item['deferred'])

    def test_same_label_without_relationship(self):
        self.workbuddy()
        popup = self.b.objects['editPopup']
        popup.pop('parent')
        popup['name'] = 'Edit(E)'
        self.assertRaises(Refused,self.s.learn)
        self.assertEqual(self.b.events,['edit'])

    def test_click_supersedes_passive_read(self):
        self.workbuddy()
        saved = a.persistent(self.s.learn())
        d = gmd.GlobalMenuDaemon('/unused','')
        d.config['accessibleMenus'] = True
        d.target = (1,self.s.app,20,'start')
        focused_bridge(self, d)
        d.worker = Mock()
        d._show_accessible(saved)
        d.access_busy = 'passive'
        d.pending = old = Mock()
        d._guard = Mock()
        key = d.last_tree[1]['children'][2]['key']
        with patch.object(gmd.GLib,'timeout_add',lambda delay,fn,*args:fn(*args)):
            d.activate(key)
        old.cancel.assert_called_once()
        d.worker.submit.assert_called_once()
        self.assertTrue(d.access_busy)
        d._access_done(0,None,'Ready',saved)
        self.assertTrue(d.access_busy)

    def test_ambiguous_siblings(self):
        parent = self.workbuddy()
        b = self.b
        b.add('twin',41,'',['private'])
        b.objects['twin']['parent'] = 'edit'
        show = b.objects['edit']['on_open']
        def both():
            show()
            b.objects[parent]['children'].append('twin')
        b.objects['edit']['on_open'] = both
        self.assertRaisesRegex(Refused,'Ambiguous window',self.s.learn)

    def test_wrong_sibling_relation(self):
        self.workbuddy()
        self.b.objects['editPopup'].update(parent='help',name='Edit(E)')
        with self.assertRaises(Refused):
            self.s.learn()
        self.assertEqual(self.b.events,['edit'])

    def test_doc_web_menubar_and_unnamed_popup(self):
        b = self.b
        b.objects['root']['children'] = ['frame']
        b.add('frame', 23, 'WorkBuddy AI', ['doc'])
        b.add('doc', 95, 'WorkBuddy', ['wrap', 'privbtn'])
        b.add('privbtn', 43, 'Private document button')
        b.add('wrap', 39, '', ['bar'])
        b.add('bar', 34, '', ['edit', 'help'])
        b.add('edit', 35, 'Edit(E)', state=ACTIVE|{9, 42})
        b.add('help', 35, 'Help(H)', state=ACTIVE|{9, 42})
        b.add('epop', 33, '', ['undo'])  # unnamed sibling popup, zero relations
        b.add('undo', 35, 'Undo(U) Ctrl+Z')
        b.add('hpop', 33, '', ['res'])
        b.add('res', 35, 'Resource Usage')
        def open_edit():
            b.objects['edit']['state'].add(10)
            b.objects['doc']['children'].append('epop')
        def open_help():
            b.objects['help']['state'].add(10)
            b.objects['doc']['children'].append('hpop')
        b.objects['edit']['on_open'] = open_edit
        b.objects['help']['on_open'] = open_help
        def dismiss(key):
            self.assertEqual(key, 'Escape')
            for h in ('edit', 'help'):
                b.objects[h]['state'].discard(10)
            b.objects['doc']['children'] = ['wrap', 'privbtn']
            return True
        self.s.keyer.send.side_effect = dismiss
        menus = self.s.learn()
        self.assertEqual([m['label'] for m in menus], ['Edit(E)', 'Help(H)'])
        self.assertTrue(menus[0]['unnamed_popup'])
        self.assertEqual(menus[0]['children'][0]['label'], 'Undo(U)')
        self.assertEqual(menus[0]['children'][0]['accel'], '<Ctrl>Z')
        self.assertEqual(menus[1]['children'][0]['label'], 'Resource Usage')
        self.assertNotIn('Private', str(menus))

    def test_localized_nested_dropdown(self):
        b = self.b
        b.objects['frame']['children'] = ['tabs', 'page']
        b.add('tabs', 38, 'Ruban', ['first','second'])
        b.add('first', 37, 'Accueil', state=ACTIVE | {23})
        b.add('second', 37, 'Insérer')
        b.add('page', 39, '', ['outer'])
        b.add('outer', 39, 'Format', ['inner'])
        b.add('inner', 39, 'Police', ['combo'])
        b.add('combo', 11, 'Taille', action='expand')
        menus = self.s.learn()
        actions = {}
        a.render(menus, actions)
        chain = next(c for c in actions.values() if c[-1]['label'] == 'Taille')
        self.s.activate(chain)
        self.assertEqual(b.events, ['combo'])
        b.objects['combo']['state'].add(10)
        self.assertRaises(Refused, self.s.activate, chain)
        self.assertEqual(b.events, ['combo'])
        self.assertNotIn('Taille', json.dumps(a.persistent(menus)))

    def test_tab_action_defers_layout_to_fresh_passive_read(self):
        import bus_worker
        session = Mock()
        session.state.return_value = {a.SELECTED}
        chain = [{'surface': 'tabs'}, {'label':'Home'}]
        with patch.object(bus_worker.accessible, 'Session', return_value=session), patch.object(
                bus_worker, 'guard'):
            self.assertIsNone(bus_worker.access(None, False, chain))
        session.activate.assert_called_once_with(chain)
        session.learn_surfaces.assert_not_called()
        session.cleanup.assert_called_once()
        d = gmd.GlobalMenuDaemon('/unused','')
        d.source_name = 'atspi'
        d._read_states = Mock()
        d.emit_current = Mock()
        d._access_done(0, None, 'Ready', None)
        d._read_states.assert_called_once_with(False)

    def test_warm_page_with_previous_tabs_groups(self):
        import bus_worker
        b = self.b
        b.add('frame', 23, 'App', ['shell'])
        b.add('shell', 39, 'Window', ['tabs', 'page'])
        b.add('tabs', 38, 'Ribbon', ['home', 'insert'])
        b.add('home', 37, 'Home', state=ACTIVE|{23})
        b.add('insert', 37, 'Insert')
        b.add('page', 39, '', ['group', 'second'])
        b.add('group', 39, 'Illustrations', ['picture'])
        b.add('picture', 43, 'Picture')
        b.add('second', 39, 'Styles', ['bold'])
        b.add('bold', 43, 'Bold')
        previous = a.persistent(self.s.learn())
        # Selection changed before the new group was mounted at the same path.
        b.add('group', 39, 'Clipboard', ['paste'])
        b.add('paste', 43, 'Paste')
        def load(page):
            return bus_worker.access(None, False, dict(refresh=previous, reveal=False,
                                                        pages={'Home':page}))
        with patch.object(bus_worker.accessible, 'Session', return_value=self.s), patch.object(
                bus_worker, 'guard'), patch.object(self.s, 'cleanup'), patch.object(
                self.s, 'walk', wraps=self.s.walk) as walk:
            fresh = load(previous)
            self.assertTrue(fresh[0]['_rebuilt'])
            self.assertIn('Clipboard', [n['label'] for n in fresh])
            walk.assert_called_once()
            walk.reset_mock()
            warm = load(a.persistent(fresh))
            walk.assert_not_called()
            self.assertNotIn('_rebuilt', warm[0])
            # A startup surface with no tabs can also disappear after the
            # editor opens. Its missing route must not leave dead headings.
            old = a.persistent([fresh[1]])
            old[0]['route'] = [999]
            repaired = bus_worker.access(None, False, dict(refresh=old, reveal=False))
            self.assertEqual(a.active_ribbon_tab(repaired), 'Home')
            walk.assert_called_once()
            self.assertEqual(b.events, [])

    def test_structural_ribbon_groups_and_disabled_controls(self):
        b = self.b
        b.objects['root']['children'] = ['frame']
        b.add('frame', 23, 'App', ['shell'])
        b.add('shell', 39, 'Window', ['tabs', 'page'])
        b.add('tabs', 38, 'Ribbon', ['t_home', 't_mail', 't_fr'])
        b.add('t_home', 37, 'Home', state=ACTIVE|{23})
        b.add('t_mail', 37, 'Mailings')
        b.add('t_fr', 37, 'Mise en page')
        b.add('page', 39, '', ['g1', 'g2'])
        b.add('g1', 39, 'Clipboard', ['paste', 'cut'])
        b.add('paste', 43, 'Paste')
        b.add('cut', 43, 'Cut', state={25, 30})
        b.add('g2', 39, 'Typography', ['font_cb', 'inc'])
        b.add('font_cb', 11, 'Font Family')
        b.add('inc', 43, 'Increase Size')
        menus = self.s.learn()
        tabs = next(m for m in menus if m['surface'] == 'tabs')
        self.assertEqual([c['label'] for c in tabs['children']], ['Home', 'Mailings', 'Mise en page'])
        self.assertEqual(a.active_ribbon_tab(menus), 'Home')
        g1 = next(m for m in menus if m.get('surface_name') == 'Clipboard')
        g2 = next(m for m in menus if m.get('surface_name') == 'Typography')
        self.assertEqual(g1['surface'], 'ribbon_group')
        self.assertEqual([c['label'] for c in g1['children']], ['Paste', 'Cut'])
        self.assertTrue(g1['children'][1]['control_disabled'])
        self.assertEqual([c['label'] for c in g2['children']], ['Font Family', 'Increase Size'])
        actions = {}
        rendered = a.render(menus, actions)
        r_g1 = next(m for m in rendered if m['label'] == 'Clipboard')
        self.assertTrue(r_g1['children'][0]['enabled'])
        self.assertFalse(r_g1['children'][1]['enabled'])
        self.assertNotIn(r_g1['children'][1]['key'], actions)
        # Non-standard tab key must be hashed for privacy
        b.objects['t_home']['state'].discard(23)
        b.objects['t_fr']['state'].add(23)
        # Identical controls still present on a different page must not fire.
        self.assertRaises(Refused, self.s.activate, actions[r_g1['children'][0]['key']])
        self.assertNotIn('paste', b.events)
        menus2 = self.s.learn()
        key2 = a.active_ribbon_tab(menus2)
        self.assertTrue(key2.startswith('tab-'))
        self.assertNotIn('Mise', key2)
        # Persistent cache must NOT leak unknown ribbon_group names verbatim
        saved = a.persistent(menus)
        saved_json = json.dumps(saved)
        self.assertNotIn('Typography', saved_json)
        self.assertNotIn('Font Family', saved_json)
        # Rehydrate & refresh from persistent record (no _explicit_ribbon kept!)
        self.s.refresh(saved)
        tabs_saved = next(m for m in saved if m['surface'] == 'tabs')
        self.assertIn(a.ENABLED, tabs_saved['children'][2]['_state'])
        self.assertEqual(tabs_saved['children'][2]['label'], 'Mise en page')
        # Activating a localized/nonstandard tab after cache load must succeed
        self.s.activate([tabs_saved, tabs_saved['children'][1]])
        self.assertEqual(b.events[-1], 't_mail')
        # Re-select t_home so t_fr is unselected, then activate localized t_fr
        b.objects['t_fr']['state'].discard(23)
        b.objects['t_home']['state'].add(23)
        self.s.refresh(saved)
        self.s.activate([tabs_saved, tabs_saved['children'][2]])
        self.assertEqual(b.events[-1], 't_fr')
        # Rehydrated unknown ribbon_group matches live name & rejects mismatch
        g2_saved = next(m for m in saved if m['surface'] == 'ribbon_group' and 'digest' in m)
        self.assertEqual(g2_saved['label'], 'Typography')
        # Rendering, activation, and a second cache write must all accept
        # the verified rehydrated representation without leaking its name.
        actions = {}
        refreshed = a.render(saved, actions)
        typography = next(m for m in refreshed if m['label'] == 'Typography')
        self.s.activate(actions[typography['children'][0]['key']])
        self.assertEqual(b.events[-1], 'font_cb')
        self.assertNotIn('Typography', json.dumps(a.persistent(saved)))
        self.assertNotIn('Font Family', json.dumps(a.persistent(saved)))
        self.assertEqual(g2_saved['digest'], next(m for m in a.persistent(saved)
                         if m.get('surface') == 'ribbon_group' and 'digest' in m)['digest'])
        tampered = dict(g2_saved, surface_name='Other', label='Other')
        self.assertRaises(Refused, a.valid, tampered)
        # A formerly disabled control becomes actionable only after refresh.
        b.objects['cut']['state'].add(a.ENABLED)
        self.s.refresh(saved)
        actions = {}
        refreshed = a.render(saved, actions)
        clipboard = next(m for m in refreshed if m['label'] == 'Clipboard')
        cut = next(c for c in clipboard['children'] if c['label'] == 'Cut')
        self.assertTrue(cut['enabled'])
        self.s.activate(actions[cut['key']])
        self.assertEqual(b.events[-1], 'cut')
        b.objects['cut']['state'].discard(a.ENABLED)
        self.assertRaises(Refused, self.s.activate, actions[cut['key']])
        b.objects['g2']['name'] = 'Different'
        self.assertRaises(Refused, self.s.surface_ref, g2_saved)

    def test_generic_tabs_with_groups_are_not_an_explicit_ribbon(self):
        b = self.b
        b.objects['root']['children'] = ['frame']
        b.add('frame', 23, 'App', ['shell'])
        b.add('shell', 39, '', ['tabs', 'page'])
        b.add('tabs', 38, '', ['one', 'two'])
        b.add('one', 37, 'Private Alpha', state=ACTIVE|{23})
        b.add('two', 37, 'Private Beta')
        b.add('page', 39, '', ['g1', 'g2'])
        b.add('g1', 39, 'Private Alpha', ['a'])
        b.add('g2', 39, 'Private Beta', ['b'])
        b.add('a', 43, 'Private Action A')
        b.add('b', 43, 'Private Action B')
        self.assertEqual(self.s._ribbon_tabs_explicit(b.ref('tabs'), [0,0,0]), (False, False))
        self.assertFalse(self.s._in_ribbon_page([0,0,1,0]))
        # Positive control: explicit ribbon evidence allows localized tabs.
        b.objects['tabs']['name'] = 'Ribbon'
        self.assertEqual(self.s._ribbon_tabs_explicit(b.ref('tabs'), [0,0,0]), (True, True))
        self.assertTrue(self.s._in_ribbon_page([0,0,1,0]))

    def test_unnamed_popup_revalidation_and_vanished_errors(self):
        b = self.b
        b.objects['root']['children'] = ['frame']
        b.add('frame', 23, 'WorkBuddy AI', ['doc'])
        b.add('doc', 95, 'WorkBuddy', ['wrap'])
        b.add('wrap', 39, '', ['bar'])
        b.add('bar', 34, '', ['help'])
        b.add('help', 35, 'Help(H)', state=ACTIVE|{9, 42})
        b.add('hpop', 33, '', ['res'])
        b.add('res', 35, 'Resource Usage')
        b.add('extra', 33, '', ['other'])
        b.add('other', 35, 'Other')
        def open_help():
            b.objects['help']['state'].add(10)
            b.objects['doc']['children'].append('hpop')
        b.objects['help']['on_open'] = open_help
        b.objects['res']['on_open'] = lambda: None
        self.s.keyer.send.side_effect = lambda k: (
            b.objects['help']['state'].discard(10),
            b.objects['doc'].update(children=['wrap']),
            True)[-1]
        menus = self.s.learn()
        saved = a.persistent(menus)
        self.s.refresh(saved)
        chain = [saved[0], saved[0]['children'][0]]
        # Refuse if an unowned popup already existed before open
        b.objects['doc']['children'].append('extra')
        self.assertRaises(Refused, self.s.activate, chain)
        b.objects['doc']['children'] = ['wrap']
        # Refuse if a second unnamed popup appears during open
        def open_both():
            open_help()
            b.objects['doc']['children'].append('extra')
        b.objects['help']['on_open'] = open_both
        self.assertRaises(Refused, self.s.activate, chain)
        # Vanished node error is skipped, while timeout/disconnected is raised
        class FakeDBus(a.dbus.exceptions.DBusException):
            def __init__(self, name):
                self._name = name
            def get_dbus_name(self):
                return self._name
        self.assertTrue(a._is_vanished(FakeDBus('org.freedesktop.DBus.Error.UnknownObject')))
        self.assertFalse(a._is_vanished(FakeDBus('org.freedesktop.DBus.Error.NoReply')))
        self.assertFalse(a._is_vanished(FakeDBus('org.freedesktop.DBus.Error.Disconnected')))
        orig_role = self.s.role
        self.s.role = Mock(side_effect=FakeDBus('org.freedesktop.DBus.Error.NoReply'))
        self.assertRaises(a.dbus.exceptions.DBusException, lambda: list(self.s.walk()))
        self.s.role = orig_role

    def test_cleanup_timeout_blocks_next_heading(self):
        self.workbuddy()
        self.s.keyer.send.side_effect = lambda key: True
        with self.assertRaises(Refused):
            self.s.learn()
        self.assertEqual(self.b.events,['edit'])

    def test_automatic_toolbar_commands(self):
        b = self.b
        b.add('bar',63,'',['zoom','toggle','recent','content'])
        b.add('zoom',43,'Zoom In')
        b.add('toggle',62,'Show Outline',state=ACTIVE|{4})
        b.add('recent',43,'Recent Documents')
        b.add('content',95,'Document',['private'])
        b.add('private',43,'Private content')
        menus = self.s.learn()
        self.assertEqual(b.events,[])
        self.assertEqual([c['label'] for c in menus[0]['children']],['Zoom In','Show Outline'])
        saved = a.persistent(menus)
        self.assertNotIn('Show Outline',json.dumps(saved))
        self.assertNotIn('Private content',json.dumps(saved))
        b.owner = ':1.99'
        self.s.root = b.ref('root')
        self.s.refresh(saved)
        actions = {}
        tree = a.render(saved,actions)
        self.assertTrue(tree[0]['children'][1]['toggleState'])
        self.s.activate(next(iter(actions.values())))
        self.assertEqual(b.events,['zoom'])
        b.objects['zoom']['state'] = {25,30}
        self.assertRaises(Refused,self.s.activate,next(iter(actions.values())))
        self.assertEqual(b.events,['zoom'])

    def test_anonymous_command_strip_excludes_unrelated_buttons(self):
        b = self.b
        names = ['Save', 'Undo', 'Redo', 'Home', 'Private template']
        b.add('bar', 39, '', names)
        for name in names:
            b.add(name, 43, name)
        menus = self.s.learn()
        self.assertEqual([x['label'] for x in menus[0]['children']], names[:-1])
        actions = {}
        a.render(menus, actions)
        b.objects['Home']['name'] = 'Private file'
        self.assertRaises(Refused, self.s.activate, next(iter(actions.values())))
        self.assertFalse(b.events)

    def test_status_bar_zoom_pair(self):
        self.test_automatic_zoom_pair_in_generic_panel(54)

    def test_automatic_zoom_pair_in_generic_panel(self, role=39):
        b = self.b
        b.add('bar',role,'',['zoom','out','other'])
        b.add('zoom',43,'Zoom In')
        b.add('out',43,'Zoom Out')
        b.add('other',43,'Unrelated content')
        menus = self.s.learn()
        self.assertEqual(menus[0]['label'],'View')
        self.assertEqual([c['label'] for c in menus[0]['children']],['Zoom In','Zoom Out'])
        actions = {}
        a.render(menus,actions)
        self.s.activate(next(iter(actions.values())))
        self.assertEqual(b.events,['zoom'])
        b.objects['out']['name'] = 'Other'
        self.assertRaises(Refused,self.s.activate,next(iter(actions.values())))

    def test_surface_under_document_refused(self):
        b = self.b
        b.add('bar',95,'Document',['toolbar'])
        b.add('toolbar',63,'',['zoom'])
        b.add('zoom',43,'Zoom In')
        self.assertRaises(Refused,self.s.learn)
        self.assertEqual(b.events,[])

    def test_generic_panel_without_pair_refused(self):
        b = self.b
        b.add('bar',39,'',['zoom'])
        b.add('zoom',43,'Zoom In')
        self.assertRaises(Refused,self.s.learn)
        self.assertEqual(b.events,[])

    def test_generic_file_surface_without_app_mapping(self):
        b = self.b
        b.add('bar',39,'File',['save','print','recent','private','toggle'])
        b.add('save',62,'Save')
        b.add('print',62,'Print')
        b.add('recent',39,'Recent',['private'])
        b.add('private',43,'Private customer')
        b.add('toggle',62,'Options')
        menus = self.s.learn()
        self.assertEqual(b.events,[])
        self.assertEqual(menus[0]['surface'],'group')
        self.assertEqual([n['label'] for n in menus[0]['children']],
                         ['Save','Print','Options'])
        saved = a.persistent(menus)
        self.assertNotIn('Private customer',json.dumps(saved))
        self.s.refresh(saved)
        self.s.activate([saved[0],saved[0]['children'][0]])
        b.objects['bar']['name'] = 'Recent'
        self.assertRaises(Refused,self.s.activate,[saved[0],saved[0]['children'][0]])
        self.assertEqual(b.events,['save'])

    def test_nested_toolbar_group_and_checkbox(self):
        b = self.b
        b.add('bar',63,'',['group'])
        b.add('group',99,'Formatting',['check','radio'])
        b.add('check',7,'Custom option',state=ACTIVE|{4})
        b.add('radio',44,'Other option')
        menus = self.s.learn()
        self.assertEqual(menus[0]['surface'],'toolbar_group')
        actions = {}
        tree = a.render(menus,actions)
        self.assertEqual(tree[0]['children'][0]['toggleType'],'checkmark')
        self.assertTrue(tree[0]['children'][0]['toggleState'])
        self.assertEqual(tree[0]['children'][1]['toggleType'],'radio')
        self.s.activate(next(iter(actions.values())))
        b.objects['bar']['name'] = 'Recent Documents'
        self.assertRaises(Refused,self.s.activate,next(iter(actions.values())))
        self.assertEqual(b.events,['check'])

    def test_ribbon_tabs_explicit_action_and_lazy_discovery(self):
        b = self.b
        b.add('bar',39,'Window',['tabs','toolbar'])
        b.add('tabs',38,'Ribbon',['home','insert'])
        b.add('home',37,'Home',state=ACTIVE|{23})
        b.add('insert',37,'Insert')
        b.add('toolbar',63,'',['bold'])
        b.add('bold',43,'Bold')
        def change():
            b.objects['home']['state'].discard(23)
            b.objects['insert']['state'].add(23)
            b.add('picture',43,'Insert Picture')
            b.objects['toolbar']['children']=['picture']
        b.objects['insert']['on_open']=change
        menus = self.s.learn()
        self.assertEqual(b.events,[])
        tabs = next(n for n in menus if n['surface']=='tabs')
        self.s.activate([tabs,tabs['children'][0]])
        self.assertEqual(b.events,[])
        self.s.activate([tabs,tabs['children'][1]])
        self.assertEqual(b.events,['insert'])
        menus = self.s.learn_surfaces(list(self.s.walk()))
        toolbar = next(n for n in menus if n['surface']=='toolbar')
        self.assertEqual(toolbar['children'][0]['label'],'Insert Picture')
        self.s.activate([toolbar,toolbar['children'][0]])
        self.assertEqual(b.events,['insert','picture'])

    def test_document_tabs_and_generic_panel_refused(self):
        b = self.b
        b.add('bar',39,'Window',['tabs','group'])
        b.add('tabs',38,'Tabs',['private','other'])
        b.add('private',37,'Private presentation')
        b.add('other',37,'Second document')
        b.add('group',39,'Content',['save','print'])
        b.add('save',43,'Save')
        b.add('print',43,'Print')
        self.assertRaises(Refused,self.s.learn)
        self.assertEqual(b.events,[])

    def test_accesskit(self):
        self.b.add('bar',63,'Toolbar',['control'])
        self.b.add('control',62,'Show Outline')
        selector = dict(role=62,name='Show Outline',parent=dict(role=63,name='Toolbar'))
        self.s.control(selector)
        self.b.add('another',62,'Show Outline')
        self.b.objects['bar']['children'].append('another')
        self.assertRaises(Refused,self.s.control,selector)
        self.assertEqual(self.b.events,['control'])

    def test_batch(self):
        b = self.b
        self.s.app = a.NOTION
        b.objects['print']['action'] = ''
        for i in range(4):
            b.add(str(i),35,'Zoom In')
        b.add('disabled',35,'Quit',state={25,30})
        b.add('separator',50,'')
        b.objects['heading']['children'] = ['0','1','disabled','2','separator','3','print']
        head = self.s.learn()[0]
        head['lazy'] = True
        def batch(n,guard):
            guard()
            self.assertEqual(n,5)
            b.objects['print']['state'].add(23)
            return True
        self.s.keyer.down.side_effect = batch
        self.s.activate([head,head['children'][-1]])
        self.s.keyer.down.assert_called_once()
        self.s.keyer.send.assert_called_once_with('Return')

    def test_cancel_during_call(self):
        self.s.cancelled = lambda: True
        self.assertRaises(Refused,self.s.learn)
        self.assertEqual(self.b.events,[])


class Platform(unittest.TestCase):
    def test_proxy_different_parents_and_mounts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for folder in ('1/root/run/flatpak','2/root/run/user','2/fd','2/net'):
                (root/folder).mkdir(parents=True)
            (root/'1/status').write_text('PPid: 30')
            (root/'2/status').write_text('PPid: 40')
            path = root/'2/root/run/user/endpoint'
            os.mknod(path, stat.S_IFSOCK | 0o600)
            os.link(path,root/'1/root/run/flatpak/at-spi-bus')
            (root/'2/net/unix').write_text('000: 00000002 00000000 00010000 0001 01 99 /run/user/endpoint\n')
            (root/'2/fd/4').symlink_to('socket:[99]')
            self.assertTrue(proxy_socket(1,2,root))
            (root/'2/fd/4').unlink()
            (root/'2/fd/4').symlink_to('socket:[100]')
            self.assertFalse(proxy_socket(1,2,root))

    def test_niri_same_application(self):
        windows = [dict(id=i,app_id='same',pid=i) for i in (1,2)]
        with patch('compatibility.comm',return_value='native'), patch(
                'compatibility.focus_provider',return_value='niri'), patch(
                'compatibility._start_time',return_value='start'), patch(
                'compatibility._read_json') as read:
            read.return_value = list(windows)
            self.assertTrue(unique_process_window((1,'same',1,'start')))
            windows[1]['pid'] = 1
            read.return_value = list(windows)
            self.assertFalse(unique_process_window((1,'same',1,'start')))

    def test_single_batch(self):
        with patch('keyer.Keyer._find_wtype',return_value=None), patch(
                'keyer.subprocess.run',return_value=Mock(returncode=0)) as run:
            self.assertTrue(Keyer().down(5,Mock()))
            self.assertEqual(run.call_args.args[0],['wtype']+['-k','Down']*5)
            run.assert_called_once()

    def test_same_id_native_dispatch(self):
        d = gmd.GlobalMenuDaemon('/unused','')
        d.app_id = 'example'
        focused_bridge(self, d)
        d.window.app_id = 'example'
        d.wayland.toplevels[15] = Mock(app_id='example', activated=False, lifetime=None)
        d.target = (2,'example',40,'123')
        d.source_name = 'dbusmenu'
        d.reader = Mock(sender=':1.77',actions={'Print':34},targets={})
        d.registrar = Mock()
        d.registrar._sender_pid.return_value = 40
        d.tree_payload = Mock(return_value=[dict(key='Print',enabled=True)])
        d._guard = Mock()
        with patch.object(gmd,'comm',return_value='native'), patch.object(
                gmd,'unique_process_window',return_value=True), patch('compatibility.comm',return_value='native'):
            d._dispatch('Print')
            d.registrar._sender_pid.return_value = 41
            self.assertRaises(Refused,d._dispatch,'Print')
        d.reader.activate.assert_called_once_with('Print')

    def test_gtk_action_proof(self):
        import resolver
        probe = resolver.GtkProbe(Mock())
        with patch.object(resolver.dbus,'Interface',create=True) as interface, patch.object(
                resolver.dbus,'Boolean',bool,create=True):
            describe = interface.return_value.Describe
            describe.side_effect = [(True,'',[False]),(True,'',[True])]
            self.assertEqual(probe.active_window('owner','/window',['2','3']),'/window/3')
            describe.side_effect = [(True,'',[True]),(True,'',[True])]
            self.assertIsNone(probe.active_window('owner','/window',['2','3']))

    def test_panel_focus_return_and_switch(self):
        d = gmd.GlobalMenuDaemon('/unused','')
        d.target = None
        d.window = Mock(activated=False)
        d.wayland = Mock()
        d.wayland.focused_window.return_value = d.window
        d._dispatch = Mock()
        queue = []
        def timer(delay, fn, *args):
            queue.append(lambda:fn(*args))
        with patch.object(gmd.GLib,'timeout_add',timer),patch.object(gmd,'focus',return_value=None):
            d.activate('A')
            queue.pop()()
            d._dispatch.assert_not_called()
            d.window.activated = True
            queue.pop()()
            d.activate('B')
            d.generation += 1
            queue.pop()()
        d._dispatch.assert_called_once_with('A')

    def test_cleanup_switch(self):
        s = object.__new__(a.Session)
        s.guard = Mock(side_effect=Refused('Cancelled'))
        s.opened = True
        s.bus = Mock()
        s.keyer = Mock()
        self.assertRaises(Refused,s.cleanup)
        s.keyer.send.assert_not_called()
        s.bus.close.assert_called_once()

    def test_live_failure_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp,'')
            d.app_id = 'example'
            d.emit_current = Mock()
            d.target = None
            d.worker = Mock()
            with patch.object(gmd.GlobalMenuDaemon, '_tracked_placement', return_value=(1, 'winit')):
                d._accessible_menu()
            d.worker.submit.assert_not_called()
            d.handle_command(dict(cmd='shieldReady', generation=0, output='winit'))
            d.generation += 1
            cache = gmd.Cache(tmp,d.app_id)
            d._access_done(0,cache,'Ready',[])
            self.assertEqual(cache.read()['status'],'Interrupted')
            d._accessible_menu()
            d.worker.submit.assert_called_once()

    def test_pending_cancel(self):
        d = gmd.GlobalMenuDaemon('/unused','')
        d.pending = old = Mock()
        d.resolve_fallthrough = Mock()
        d.registrar = Mock(registrations={})
        d.worker = Mock()
        d.resolve()
        old.cancel.assert_called_once()
        self.assertEqual(d.generation,1)

    def test_discovery_progress_clamping(self):
        events = []
        s = object.__new__(a.Session)
        s.on_progress = events.append
        s._progress('scanning', 'Scanning window')
        s._progress('inspecting', 'Reading menu 9 of 6', current=9, total=6)
        s._progress('inspecting', 'Bad total', current=1, total=0)
        self.assertEqual(events, [
            {'stage': 'scanning', 'detail': 'Scanning window'},
            {'stage': 'inspecting', 'detail': 'Reading menu 9 of 6', 'current': 6, 'total': 6},
            {'stage': 'inspecting', 'detail': 'Bad total'},
        ])

    def test_supervisor_coalesced_progress_lines(self):
        import supervisor
        lines = (
            b'{"progress":{"stage":"scanning","detail":"Scan"}}\n'
            b'guard\n'
            b'{"progress":{"stage":"inspecting","detail":"1/2","current":1,"total":2}}\n'
            b'{"menus":[]}\n'
        )
        chunks = [lines, b'']
        fake_stdout = Mock()
        fake_stdout.fileno.return_value = 99
        fake_stdin = Mock()
        fake_proc = Mock(stdout=fake_stdout, stdin=fake_stdin)
        fake_proc.wait.return_value = 0
        fake_proc.__enter__ = Mock(return_value=fake_proc)
        fake_proc.__exit__ = Mock(return_value=False)
        seen = []
        guards = []
        with patch('supervisor.subprocess.Popen', return_value=fake_proc), \
                patch('supervisor.os.set_blocking'), \
                patch('supervisor.os.write', side_effect=lambda fd, buf: len(buf)), \
                patch('supervisor.select.select', side_effect=lambda r, w, x, t: (r, w, [])), \
                patch('supervisor.os.read', side_effect=chunks):
            out = supervisor.run({'access': {}}, lambda: True,
                                 guard=lambda: guards.append(True),
                                 on_progress=seen.append)
        self.assertEqual(out, {'menus': []})
        self.assertEqual(len(guards), 1)
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[1]['current'], 1)

    def test_window_placement_niri(self):
        import compatibility as c
        def fake_req(path, req):
            if req == 'Windows':
                return [{'id': 7, 'app_id': 'demo', 'pid': 42, 'is_focused': True, 'workspace_id': 3}]
            if req == 'Workspaces':
                return [{'id': 3, 'is_focused': True, 'output': 'eDP-1'}]
            return []
        with patch.object(c, 'focus_provider', return_value='niri'), \
                patch.dict('os.environ', {'NIRI_SOCKET': '/tmp/fake.sock'}), \
                patch.object(c, '_niri_request_raw', side_effect=fake_req):
            self.assertEqual(c.window_placement((7, 'demo', 42, 't')), (3, 'eDP-1'))
            self.assertEqual(c.window_placement((99, 'demo', 42, 't')), (None, ''))
        with patch.object(c, 'focus_provider', return_value='niri'), \
                patch.dict('os.environ', {'NIRI_SOCKET': '/tmp/fake.sock'}), \
                patch.object(c, '_niri_request_raw', side_effect=OSError('down')):
            self.assertEqual(c.window_placement((7, 'demo', 42, 't')), (None, ''))

    def test_cancel_discovery_and_stale_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            d.app_id = 'example'
            d.pending = old = Mock()
            d.emit_current = Mock()
            d.out = Mock(tree_seq=1)
            meta = {'generation': 4, 'app': 'example', 'appName': 'Example',
                    'windowId': 1, 'workspaceId': 1, 'output': 'winit'}
            d.generation = 4
            d._discovery = meta
            d.access_busy = 'learning'
            self.assertFalse(d.handle_command({'cmd': 'cancelDiscovery'}))
            for bad in (None, False, 4.0):
                self.assertFalse(d.handle_command({'cmd': 'cancelDiscovery', 'generation': bad}))
            self.assertFalse(d.handle_command({'cmd': 'cancelDiscovery', 'generation': 3}))
            self.assertFalse(d.handle_command({'cmd': 'cancelDiscovery', 'generation': True}))
            self.assertFalse(d.handle_command({'cmd': 'cancelDiscovery', 'generation': '4'}))
            self.assertIs(d._discovery, meta)
            # Matching generation cancels and persists Cancelled lock.
            self.assertTrue(d.handle_command({'cmd': 'cancelDiscovery', 'generation': 4}))
            self.assertIsNone(d._discovery)
            self.assertEqual(d.generation, 5)
            self.assertEqual(d.status, 'Cancelled')
            self.assertEqual(gmd.Cache(tmp, 'example').read()['status'], 'Cancelled')
            old.cancel.assert_called_once()
            d.out.line.assert_called_once()
            ev = d.out.line.call_args.args[0]
            self.assertEqual((ev['type'], ev['state'], ev['generation']), ('discovery', 'cancelled', 4))

    def test_resolve_cancels_discovery_preserving_interrupted_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = gmd.GlobalMenuDaemon(tmp, '')
            d.app_id = 'example'
            cache = gmd.Cache(tmp, 'example')
            cache.write('Interrupted')
            d.resolve_fallthrough = Mock()
            d.registrar = Mock(registrations={})
            d.worker = Mock()
            d.pending = Mock()
            d.out = Mock(tree_seq=1)
            d.generation = 2
            d._discovery = {'generation': 2, 'app': 'example', 'appName': 'Example',
                            'windowId': 1, 'workspaceId': 1, 'output': 'winit'}
            d.resolve()
            self.assertIsNone(d._discovery)
            self.assertEqual(cache.read()['status'], 'Interrupted')
            ev = d.out.line.call_args.args[0]
            self.assertEqual((ev['type'], ev['state'], ev['reason']), ('discovery', 'cancelled', 'window_changed'))


if __name__ == '__main__':
    unittest.main()
