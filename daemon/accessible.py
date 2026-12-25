"""Short-lived AT-SPI connections. Only structural routes cross sessions."""
import re
import time
from collections import deque

import dbus

from compatibility import require, Refused, matches

ACC = 'org.a11y.atspi.Accessible'
ACTION = 'org.a11y.atspi.Action'
PROPS = 'org.freedesktop.DBus.Properties'
NOTION = 'com.notion.app.desktop.notion'
WORK = 'workbuddyai'
# A closed vocabulary prevents even a plain human name in a Window list
# from reaching disk. Unknown entries still count for navigation.
COMMANDS = set(('File|Edit|View|History|Window|Help|About|Tools|Format|Search|'
    'New|Open|Save|Save As|Export|Close|Quit|New Tab|New Window|Reopen Last Closed Tab|'
    'Close Tab|Close Window|Print|Check for Updates|Exit Without Saving Tabs|Exit|'
    'Undo|Redo|Cut|Copy|Copy Link to Current Page|Copy Name of Current Page|Paste|'
    'Select All|Reload|Force Reload|Toggle Developer Tools|Show/Hide Sidebar|Zoom In|'
    'Zoom Out|Actual Size|Reset Zoom|Toggle Full Screen|Documentation|Diagnostics|'
    'Resource Usage|Open Logs Folder|Feedback|Settings|Preferences|Find|Replace|'
    'Zoom|Full Screen|Line Numbers|Minimize|Maximize|Back|Forward|Bring All to Front|'
    'About ExcaliApp|Insert|Options|Go|Bookmarks|Terminal|Run|Selection|Code').split('|'))
ROLES = (8, 33, 35, 45)
ENABLED, FOCUSED, SELECTED, SHOWING, VISIBLE = 8, 12, 23, 25, 30


def command(label):
    name = re.sub(r'\([A-Za-z]\)$', '', label.split('\t')[0]).rstrip('.… ')
    return name if name in COMMANDS else None


def accelerator(label, actions):
    """Only retain recognized key descriptions, never action descriptions."""
    candidates = [label.partition('\t')[2]]
    candidates.extend(str(a[2]).split(';')[-1] for a in actions if len(a) > 2)
    for raw in candidates:
        value = re.sub(r'<(Ctrl|Control|Shift|Alt|Primary)>', r'\1+', raw, flags=re.I)
        if re.fullmatch(r'(?:(?:Ctrl|Control|Shift|Alt|Primary)\+)+(?:[A-Z0-9=+-]|F[1-9][0-2]?)', value, re.I):
            return re.sub(r'(Ctrl|Control|Shift|Alt|Primary)\+', r'<\1>', value, flags=re.I)
    return ''


def valid(node):
    require(node['role'] in ROLES and command(node['label']))
    require(re.fullmatch(r"[A-Za-z /]+(?:\([A-Za-z]\))?(?:…|\.\.\.)?", node['label']))
    route = node['route']
    require(isinstance(route, list) and 0 < len(route) <= 32
            and all(type(i) is int and 0 <= i < 800 for i in route))
    require(type(node['down']) is int and 0 <= node['down'] <= 800)


def render(nodes, actions, parents=()):
    tree = []
    for node in nodes:
        if node.get('separator'):
            tree.append({'separator': True})
            continue
        valid(node)
        chain = parents + (node,)
        if parents:
            parent = parents[-1]
            if parent.get('popup') is None:
                require(node['route'][:-1] == parent['route'])
            else:
                require(node['route'][:-1] == parent['popup'])
        key = 'accessible-' + '.'.join(map(str, node['route']))
        children = render(node['children'], actions, chain)
        if not children:
            require(key not in actions)
            actions[key] = chain
        tree.append(dict(label=node['label'], key=key, enabled=True,
                         accel=accelerator('', [('', '', node.get('accel',''))]),
                         children=children, toggleType={8:'checkmark',45:'radio'}.get(node['role'],''),
                         toggleState=None))
    return tree


class Session:
    def __init__(self, target, guard, keyer):
        self.app, pid = target[1:3]
        self.work = self.app.lower().replace(' ', '') == WORK
        self.guard, self.keyer = guard, keyer
        self.end = time.monotonic() + 12
        self.opened = False
        session = dbus.SessionBus(private=True)
        try:
            obj = session.get_object('org.a11y.Bus', '/org/a11y/bus', introspect=False)
            require(dbus.Interface(obj, PROPS).Get('org.a11y.Status', 'IsEnabled', timeout=.5),
                    'Accessibility disabled')
            address = dbus.Interface(obj, 'org.a11y.Bus').GetAddress(timeout=.5)
        finally:
            session.close()
        self.bus = dbus.bus.BusConnection(str(address))
        registry = ('org.a11y.atspi.Registry', '/org/a11y/atspi/accessible/root')
        roots = []
        for ref in self.kids(registry):
            try:
                owner = self.call(('org.freedesktop.DBus','/org/freedesktop/DBus'),
                                  'GetConnectionUnixProcessID', ref[0], iface='org.freedesktop.DBus')
                if matches(self.app, pid, int(owner)):
                    roots.append(ref)
            except dbus.exceptions.DBusException:
                continue
        require(len(roots) == 1, 'Ambiguous window')
        self.root = roots[0]
        require(self.root[0].startswith(':') and self.role(self.root) == 75,
                'Ambiguous window')

    def call(self, ref, method, *args, iface=ACC):
        require(time.monotonic() < self.end, 'Timeout')
        obj = self.bus.get_object(*ref, introspect=False)
        return getattr(dbus.Interface(obj, iface), method)(*args, timeout=.5)

    def kids(self, ref):
        children = self.call(ref, 'GetChildren')
        require(len(children) <= 800, 'Menu too large')
        return [(str(a or ref[0]), str(b)) for a,b in children]

    def role(self, ref):
        return int(self.call(ref, 'GetRole'))

    def name(self, ref):
        return self.raw_name(ref).split('\t')[0]

    def raw_name(self, ref):
        return str(self.call(ref, 'Get', ACC, 'Name', iface=PROPS))

    def state(self, ref):
        words = self.call(ref, 'GetState')
        return {i for i in range(32) if int(words[0]) & (1 << i)}

    def walk(self):
        pending = deque([(self.root, [])])
        seen = set()
        while pending:
            ref, path = pending.popleft()
            if ref in seen or ref[0] != self.root[0]:
                continue
            seen.add(ref)
            require(len(seen) <= 800 and len(path) <= 32, 'Menu too large')
            role = self.role(ref)
            yield ref, path, role
            if role not in (8, 35, 45, 50, 60, 95):
                pending.extend((c, path+[i]) for i,c in enumerate(self.kids(ref)))
                require(len(pending) <= 800, 'Menu too large')

    def resolve(self, node):
        valid(node)
        ref = self.root
        for i in node['route']:
            ref = self.kids(ref)[i]
            require(ref[0] == self.root[0])
        require(self.role(ref) == node['role'] and self.name(ref) == node['label'])
        return ref

    def key(self, value):
        self.guard()
        require(self.keyer.send(value))

    def action(self, ref, heading=False):
        try:
            actions = self.call(ref, 'GetActions', iface=ACTION)
        except dbus.exceptions.DBusException:
            return False
        indices = [i for i,a in enumerate(actions) if a[0].lower() in ('click','activate','press')]
        if actions and not actions[0][0] and (self.work or (heading and self.app == NOTION)):
            indices = [0]
        if len(indices) != 1:
            return False
        require({ENABLED, SHOWING, VISIBLE} <= self.state(ref))
        self.guard()
        if not heading:
            # A timeout can mean a dialog already owns focus. Do not
            # send cleanup input after dispatching a leaf.
            self.opened = False
        require(self.call(ref, 'DoAction', dbus.Int32(indices[0]), iface=ACTION))
        return True

    def control(self, selector):
        role = selector['role']
        require(role in (43,62) and selector['name'] in ('Zoom In','Zoom Out'))
        hits = [r for r,p,k in self.walk() if k == role and self.name(r) == selector['name']]
        require(len(hits) == 1 and self.action(hits[0]))

    def reveal(self):
        self.key('Alt_L')
        self.opened = True

    def cleanup(self):
        try:
            if self.opened:
                self.key('Escape')
        finally:
            self.bus.close()

    def rows(self, ref, path, depth=0):
        require(depth < 10)
        rows = []
        down = 0
        for i,child in enumerate(self.kids(ref)):
            require(child[0] == self.root[0])
            role = self.role(child)
            if role == 50:
                rows.append({'separator':True})
            elif role in ROLES:
                raw = self.raw_name(child)
                label = raw.split('\t')[0]
                if ENABLED in self.state(child):
                    down += 1
                if not command(label):
                    continue
                row = dict(label=label, role=role, route=path+[i], down=down, children=[])
                try:
                    actions = self.call(child, 'GetActions', iface=ACTION)
                except dbus.exceptions.DBusException:
                    actions = []
                row['accel'] = accelerator(raw, actions)
                valid(row)
                if role == 33:
                    row['children'] = self.rows(child, path+[i], depth+1)
                rows.append(row)
        return rows

    def open(self, node):
        ref = self.resolve(node)
        require(node['role'] == 33 or
                (self.app == NOTION and node['role'] == 35) or
                (self.work and command(node['label']) in ('Edit','Help','Window')))
        require(self.action(ref, True))
        self.opened = True

    def learn(self):
        snapshot = list(self.walk())
        bars = [(r,p) for r,p,k in snapshot if k == 34]
        if self.work or self.app == NOTION:
            require(not any(k == 33 and SHOWING in self.state(r)
                            and all(p[:len(path)] != path for _,path in bars)
                            for r,p,k in snapshot), 'Cancelled')
        hidden = not bars and self.app == NOTION
        if hidden:
            self.reveal()
            for _ in range(5):
                time.sleep(.04)
                bars = [(r,p) for r,p,k in self.walk() if k == 34]
                if bars:
                    break
        require(len(bars) == 1, 'No menubar')
        headings = self.rows(*bars[0])
        result = []
        for node in headings:
            if node.get('separator'):
                continue
            node['hidden'] = hidden
            if not node['children'] and (self.work or self.app == NOTION):
                if command(node['label']) == 'About':
                    continue
                self.open(node)
                for _ in range(5):
                    time.sleep(.04)
                    children = self.rows(self.resolve(node), node['route'])
                    if children:
                        node['children'] = children
                        break
                    # Chromium can expose a detached popup. Require a unique
                    # showing menu with the same semantic heading.
                    popups = [(r,p) for r,p,k in self.walk() if k == 33
                              and p[:len(bars[0][1])] != bars[0][1]
                              and SHOWING in self.state(r) and self.name(r) == node['label']]
                    if len(popups) == 1:
                        node['popup'] = popups[0][1]
                        node['children'] = self.rows(*popups[0])
                        break
            if node['children']:
                result.append(node)
        require(result, 'No menubar')
        return result

    def activate(self, chain):
        head, leaf = chain[0], chain[-1]
        if head.get('hidden'):
            self.reveal()
            time.sleep(.07)
        require(len(chain) >= 2)
        for parent in chain[:-1]:
            ref = self.resolve(parent)
            require(ENABLED in self.state(ref))
            if self.work or self.app == NOTION:
                self.open(parent)
                time.sleep(.08)
            if 'popup' in parent:
                popup = dict(parent, route=parent['popup'], role=33)
                require(SHOWING in self.state(self.resolve(popup)))
        ref = self.resolve(leaf)
        state = self.state(ref)
        require({ENABLED, SHOWING, VISIBLE} <= state)
        accel = {'Zoom Out':'<Ctrl>minus','Actual Size':'<Ctrl>0'}.get(command(leaf['label']))
        if self.app == NOTION and accel and command(head['label']) == 'View':
            self.key('Escape')
            self.opened = False
            self.key(accel)
            return
        if self.app != NOTION and self.action(ref):
            self.opened = False
            return
        require(self.opened and 0 < leaf['down'] <= 50)
        for _ in range(leaf['down']):
            if {SELECTED, FOCUSED} & self.state(ref):
                break
            self.key('Down')
        for _ in range(6):
            state = self.state(self.resolve(leaf))
            if {SELECTED, FOCUSED} & state and {ENABLED, SHOWING, VISIBLE} <= state:
                self.opened = False
                self.key('Return')
                return
            time.sleep(.03)
        raise Refused('Refresh required')
