"""Short-lived AT-SPI connections. Only structural routes cross sessions."""
import hashlib
import secrets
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
# Only these standard labels may be stored verbatim.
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
CONTROL_ROLES = (7, 37, 43, 44, 62)
SURFACE_ROLES = (23, 38, 39, 46, 63, 69, 99)
# Semantic headings are fallback evidence for weakly typed panels, not app IDs
# or per-application command mappings. Real toolbars can expose unknown labels.
COMMAND_GROUPS = {'File', 'Edit', 'View', 'Insert', 'Format', 'Tools', 'Help',
                  'Home', 'Layout', 'Review', 'Design', 'References', 'Clipboard',
                  'Font', 'Paragraph', 'Styles', 'Arrange', 'Draw', 'Data'}
STANDARD_CONTROLS = COMMANDS | {'Bold', 'Italic', 'Underline', 'Strikethrough',
    'Align Left', 'Align Center', 'Align Right', 'Justify', 'Increase Indent',
    'Decrease Indent', 'Bullets', 'Numbering', 'Select', 'Recover', 'Info',
    'New Slide', 'Duplicate', 'Delete', 'Group', 'Ungroup', 'Home'}
TAB_SURFACE_NAME = re.compile(r'^(?:ribbon(?: tabs)?|command tabs|tool tabs)
# Only application/window chrome containers; never descend through document,
# list, text, form, canvas or web content roles to infer command surfaces.
SURFACE_ANCESTORS = (20, 23, 28, 30, 39, 46, 49, 53, 63, 69, 75, 99)
NAMED_ACTIONS = ('click', 'activate', 'press')
ZOOM_PAIR = {'Zoom In', 'Zoom Out'}
ENABLED, FOCUSED, SELECTED, SHOWING, VISIBLE = 8, 12, 23, 25, 30


MOD = r'(?:Ctrl|Control|Shift|Alt|Primary|Super|Meta)'
KEY = r'(?:F(?:2[0-4]|1[0-9]|[1-9])|Delete|Enter|Return|Tab|Space|Escape|Backspace|Home|End|Left|Right|Up|Down|PageUp|PageDown|[A-Z0-9=+.,/\\-])'
BINDING = re.compile(rf'(?:(?:{MOD}\+)+{KEY}|F(?:2[0-4]|1[0-9]|[1-9]))', re.I)
DYNAMIC = re.compile(r'recent|document[s]? list|chat|conversation|account|profile|reopen file|previous files|最近|最近使用|récent|zuletzt', re.I)


def binding(raw):
    value = re.sub(rf'<({MOD})>', r'\1+', raw.strip(), flags=re.I)
    if BINDING.fullmatch(value):
        return re.sub(rf'({MOD})\+', r'<\1>', value, flags=re.I)
    return ''


def split_label(raw):
    # egui/AccessKit often appends a list of shortcuts in parentheses.
    # Only remove it if every entry is a recognized binding; preserve
    # literal parenthetical text and unknown platform-specific glyphs.
    match = re.fullmatch(r'(.+?)\s+\(([^()]*)\)', raw.strip())
    if match:
        hints = [binding(part) for part in match[2].split(',')]
        if hints and all(hints):
            return match[1].strip(), hints[0]
    parts = raw.strip().rsplit(None, 1)
    if len(parts) == 2 and binding(parts[1]):
        return parts[0].strip(), binding(parts[1])
    return raw.partition('\t')[0].strip(), ''


def command(label):
    name = re.sub(r'\([A-Za-z]\)$', '', split_label(label)[0]).rstrip('.… ')
    return name if name in COMMANDS else None


def accelerator(label, actions):
    hint = split_label(label)[1]
    if hint:
        return hint
    for action in actions:
        if len(action) > 2:
            hint = binding(str(action[2]).split(';')[-1])
            if hint:
                return hint
    return ''


def safe_label(label):
    return (0 < len(label) <= 80 and label.isprintable()
            and not DYNAMIC.search(label) and not re.search(r'[@\\/:]|\w\.\w|^\d+\s', label))


def fingerprint(label, salt):
    return hashlib.blake2b(label.encode(), salt=bytes.fromhex(salt), digest_size=16).hexdigest()


def persistent(nodes):
    """Persist only standard names. Unknown commands must be rehydrated."""
    result = []
    for node in nodes:
        if node.get('separator'):
            result.append({'separator': True})
            continue
        saved = {k:node[k] for k in ('role','route','down','popup','hidden','lazy','accel',
                                      'label','salt','digest','bar','surface','control_action','surface_name') if k in node}
        if not saved.get('surface') and not command(saved.get('label','')):
            label = saved.pop('label', None)
            if label:
                saved['salt'] = secrets.token_hex(16)
                saved['digest'] = fingerprint(label, saved['salt'])
        saved['children'] = persistent(node['children'])
        result.append(saved)
    return result


def valid(node):
    if node.get('surface'):
        require(node['surface'] in ('toolbar', 'zoom', 'group', 'toolbar_group', 'tabs')
                and node['role'] in SURFACE_ROLES
                and 'control_action' not in node and 'digest' not in node)
        base = node['label'].rsplit(' ', 1)
        base = base[0] if len(base) == 2 and base[1].isdigit() else node['label']
        if node['surface'] == 'group':
            require(node.get('surface_name') in COMMAND_GROUPS
                    and base == node['surface_name'] and node['role'] in (39,46,99))
        else:
            require(base == {'toolbar':'Tools', 'toolbar_group':'Tools',
                             'zoom':'View', 'tabs':'Tabs'}[node['surface']])
            require('surface_name' not in node)
    elif 'control_action' in node:
        require(node['role'] in CONTROL_ROLES and node['control_action'] in NAMED_ACTIONS
                and not node['children'])
    else:
        require(node['role'] in ROLES)
    if 'digest' in node:
        require(re.fullmatch('[0-9a-f]{32}', node['salt']) and
                re.fullmatch('[0-9a-f]{32}', node['digest']))
    else:
        require(safe_label(node['label']) or command(node['label']))
    for route in [node['route']] + [node[k] for k in ('popup','bar') if k in node]:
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
        if node.get('surface'):
            require(not parents and node['children'])
        if 'control_action' in node:
            require(len(parents) == 1 and parents[0].get('surface'))
        elif parents and parents[0].get('surface'):
            raise Refused('Refresh required')
        if not parents and node.get('bar'):
            require(node['route'][:-1] == node['bar'])
        if parents:
            parent = parents[-1]
            require(node['route'][:-1] == parent.get('popup', parent['route']))
        key = 'accessible-' + '-'.join('.'.join(map(str, p['route'])) for p in chain)
        children = render(node['children'], actions, chain)
        if not children:
            require(key not in actions)
            if not node.get('lazy'):
                actions[key] = chain
        state = node.get('_state', set())
        # A closed lazy popup has unknown state. Offer a guarded request
        # only for known labels, never for a disabled or unresolved route.
        deferred = bool('_state' not in node and chain[0].get('bar')
                        and any(p.get('lazy') or p.get('hidden') for p in chain)
                        and all(p.get('label') and ('_state' not in p or
                                {ENABLED, VISIBLE} <= p['_state']) for p in chain)
                        and (children or key in actions))
        tree.append(dict(deferred=deferred, label=node.get('label') or 'Load menu state…', key=key,
                         enabled=bool((children or key in actions) and node.get('label')
                                      and ENABLED in state and VISIBLE in state),
                         accel=binding(node.get('accel','')), children=children,
                         toggleType={7:'checkmark',8:'checkmark',37:'radio',44:'radio',45:'radio',62:'checkmark'}.get(node['role'],''),
                         toggleState=(SELECTED if node['role'] == 37 else 4) in state if state else None))
    return tree


def poll(read, timeout=.35):
    until = time.monotonic() + timeout
    while True:
        try:
            value = read()
            if value:
                return value
        except IndexError:
            pass
        if time.monotonic() >= until:
            raise Refused('Refresh required')
        time.sleep(.015)


class Session:
    def __init__(self, target, guard, keyer, cancelled=lambda: False):
        self.cancelled = cancelled
        self.app, pid = target[1:3]
        self.work = self.app.lower().replace(' ', '') == WORK
        self.guard, self.keyer = guard, keyer
        self.end = time.monotonic() + 12
        self.opened = False
        session = dbus.SessionBus(private=True)
        session.set_exit_on_disconnect(False)
        try:
            obj = session.get_object('org.a11y.Bus', '/org/a11y/bus', introspect=False)
            require(dbus.Interface(obj, PROPS).Get('org.a11y.Status', 'IsEnabled', timeout=.5),
                    'Accessibility disabled')
            address = dbus.Interface(obj, 'org.a11y.Bus').GetAddress(timeout=.5)
        finally:
            session.close()
        self.bus = dbus.bus.BusConnection(str(address))
        self.bus.set_exit_on_disconnect(False)
        try:
            self._select_root(pid)
        except Exception:
            self.bus.close()
            raise

    def _select_root(self, pid):
        registry = ('org.a11y.atspi.Registry', '/org/a11y/atspi/accessible/root')
        roots = []
        for ref in self.kids(registry):
            try:
                owner = self.call(('org.freedesktop.DBus','/org/freedesktop/DBus'),
                                  'GetConnectionUnixProcessID', ref[0], iface='org.freedesktop.DBus')
                if matches(self.app, pid, int(owner)):
                    roots.append(ref)
            except Refused:
                raise
            except dbus.exceptions.DBusException:
                continue
        require(len(roots) == 1, 'Ambiguous window')
        self.root = roots[0]
        require(self.root[0].startswith(':') and self.role(self.root) == 75,
                'Ambiguous window')

    def call(self, ref, method, *args, iface=ACC):
        require(not getattr(self, 'cancelled', lambda: False)(), 'Cancelled')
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
        return split_label(self.raw_name(ref))[0]

    def raw_name(self, ref):
        return str(self.call(ref, 'Get', ACC, 'Name', iface=PROPS))

    def state(self, ref):
        words = self.call(ref, 'GetState')
        return {i for i in range(len(words)*32) if int(words[i//32]) & (1 << (i%32))}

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

    def key(self, value):
        self.guard()
        require(self.keyer.send(value))

    def action(self, ref, heading=False, requested=None):
        try:
            actions = self.call(ref, 'GetActions', iface=ACTION)
        except dbus.exceptions.DBusException:
            return False
        indices = [i for i,a in enumerate(actions) if a[0].lower() in ('click','activate','press')]
        if requested:
            indices = [i for i,a in enumerate(actions) if a[0].lower() == requested]
        elif actions and not actions[0][0] and (self.work or (heading and self.app == NOTION)):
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

    def reveal(self):
        self.key('Alt_L')
        self.opened = True

    def cleanup(self):
        try:
            if self.opened:
                self.key('Escape')
        finally:
            self.bus.close()

    def at(self, route):
        ref = self.root
        for i in route:
            ref = self.kids(ref)[i]
            require(ref[0] == self.root[0])
        return ref

    def resolve(self, node):
        valid(node)
        ref = self.at(node['route'])
        require(self.role(ref) == node['role'])
        if node.get('surface'):
            return self.surface_ref(node)
        label = self.name(ref)
        if 'digest' in node:
            require(safe_label(label) and fingerprint(label, node['salt']) == node['digest'])
            node['label'] = label
        else:
            require(label == node['label'])
        return ref

    def control(self, selector):
        role, name = selector['role'], selector['name']
        action = selector.get('action', 'click')
        require(role in (43,62) and isinstance(name, str) and safe_label(name)
                and action in ('click','press','activate'))
        parent = selector.get('parent')
        hits = []
        for ref, path, kind in self.walk():
            if kind != role or self.raw_name(ref) != name:
                continue
            if parent:
                ancestor = self.at(path[:-1])
                if (self.role(ancestor) != parent['role'] or
                        self.raw_name(ancestor) != parent['name']):
                    continue
            hits.append((ref,path))
        require(len(hits) == 1)
        ref, path = hits[0]
        require(self.at(path) == ref and self.raw_name(ref) == name and self.role(ref) == role)
        require(self.action(ref, requested=action))

    def rows(self, ref, path, depth=0, restricted=False):
        require(depth < 10)
        rows = []
        down = 0
        for i,child in enumerate(self.kids(ref)):
            require(child[0] == self.root[0])
            role = self.role(child)
            if role == 50:
                rows.append({'separator':True})
                continue
            if role not in ROLES:
                continue
            raw = self.raw_name(child)
            label = split_label(raw)[0]
            state = self.state(child)
            if ENABLED in state and VISIBLE in state:
                down += 1
            if not command(label) and (restricted or not safe_label(label)):
                continue
            row = dict(label=label, role=role, route=path+[i], down=down,
                       children=[], _state=state)
            try:
                actions = self.call(child, 'GetActions', iface=ACTION)
            except dbus.exceptions.DBusException:
                actions = []
            row['accel'] = accelerator(raw, actions)
            valid(row)
            if role == 33 or 9 in state or 42 in state:
                row['children'] = self.rows(child, path+[i], depth+1,
                    restricted or command(label) in ('History','Window','Bookmarks'))
                row['lazy'] = not row['children']
            rows.append(row)
        return rows

    def open(self, node):
        ref = self.resolve(node)
        state = self.state(ref)
        require(node['role'] == 33 or 9 in state or 42 in state or
                (self.app == NOTION and node['role'] == 35 and node.get('bar')) or
                (self.work and node.get('bar') and command(node['label']) in ('Edit','Help','Window')))
        require(10 not in state, 'Cancelled')
        require(self.action(ref, True))
        self.opened = True

    def associated(self, popup, heading, label, same_branch):
        # ATSPI_RELATION_POPUP_FOR and CONTROLLED_BY override any label.
        try:
            relations = self.call(popup, 'GetRelationSet')
        except dbus.exceptions.DBusException:
            return False
        owners = {(str(s or popup[0]), str(p)) for kind,refs in relations
                  if kind in (4,15) for s,p in refs}
        if owners:
            return owners == {heading}
        # In the current window an unrelated menu can have the same name.
        # Without an explicit relation also require an expanded heading.
        if same_branch and 10 not in self.state(heading):
            return False
        return bool(label) and self.name(popup) == label

    def popup(self, node, route):
        ref = self.at(route)
        if self.role(ref) not in (33,41) or SHOWING not in self.state(ref):
            return None
        require(self.associated(ref, self.resolve(node), node['label'],
                                route[0] == node['route'][0]))
        return ref

    def sibling_popups(self, route):
        """Inspect sibling containers along the route, including other popup windows.

        The path to the heading is already known. Never walk other headings,
        documents, lists, text controls or the contents of unowned menus.
        """
        queue = deque()
        seen = set()
        ref = self.root
        for depth, index in enumerate(route):
            seen.add(ref)
            children = self.kids(ref)
            if self.role(ref) not in (33, 34, 41):
                for i, child in enumerate(children):
                    if i != index and child[0] == self.root[0]:
                        queue.append((child, route[:depth]+[i]))
            require(len(queue) <= 800, 'Menu too large')
            ref = children[index]
            require(ref[0] == self.root[0])
        while queue:
            item, path = queue.popleft()
            if item in seen or item == ref:
                continue
            seen.add(item)
            require(len(seen) <= 800 and len(path) <= 32, 'Menu too large')
            role = self.role(item)
            if role in (33,41):
                if SHOWING in self.state(item):
                    yield item, path
            elif role in (20,23,28,30,39,46,49,69,85,99):
                for i, child in enumerate(self.kids(item)):
                    if child[0] == self.root[0]:
                        queue.append((child, path+[i]))
                require(len(queue) <= 800, 'Menu too large')

    def close_level(self, node, depth):
        """Release only a menu opened here. Do not advance on uncertain cleanup."""
        self.opened = False
        self.key('Escape')

        def closed():
            try:
                if 'popup' in node:
                    ref = self.at(node['popup'])
                    return self.role(ref) not in (33,41) or SHOWING not in self.state(ref)
                heading = self.resolve(node)
                return 10 not in self.state(heading) and not any(
                    SHOWING in self.state(child) for child in self.kids(heading)
                    if child[0] == self.root[0] and self.role(child) in ROLES)
            except IndexError:
                return True

        poll(closed)
        self.opened = depth > 0

    def ensure_bar(self, node):
        """Escape may also hide the menubar. Only reveal when absent."""
        require(self.app == NOTION and node.get('bar'))
        def visible():
            ref = self.at(node['bar'])
            return self.role(ref) == 34 and SHOWING in self.state(ref)
        try:
            if visible():
                return
        except IndexError:
            pass
        self.reveal()
        poll(visible)

    def expand(self, node, depth=0):
        require(depth < 8, 'Menu too large')
        self.open(node)

        def locate():
            ref = self.resolve(node)
            if self.kids(ref):
                return ref, node['route']
            candidates = [(r,path) for r,path in self.sibling_popups(node['route'])
                          if self.associated(r, ref, node['label'],
                                             path[0] == node['route'][0])]
            require(len(candidates) <= 1, 'Ambiguous window')
            return candidates[0] if candidates else None

        parent, route = poll(locate)
        if route != node['route']:
            node['popup'] = route
        node['lazy'] = True
        node['children'] = self.rows(parent, route, depth+1,
                                     command(node['label']) in ('History','Window','Bookmarks'))
        # A history/window popup may contain only excluded dynamic rows.
        # Omit it without discarding other validated headings.
        self.expand_nested(node, depth+1)
        self.close_level(node, depth)

    def expand_nested(self, node, depth):
        for child in node['children']:
            if child.get('lazy') and ENABLED in child['_state'] and SHOWING in child['_state']:
                self.expand(child, depth)
            elif child.get('children'):
                self.expand_nested(child, depth+1)

    def surface_ref(self, node):
        """Recheck chrome ancestry and structural evidence before every action."""
        ref = self.root
        ancestors = []
        for index in node['route']:
            role = self.role(ref)
            require(role in SURFACE_ANCESTORS)
            # Frames have arbitrary document titles; never use those as
            # semantic group names. Refuse dynamic content containers.
            if role not in (23,69,75):
                require(not DYNAMIC.search(self.name(ref)))
            ancestors.append(role)
            ref = self.kids(ref)[index]
            require(ref[0] == self.root[0])
        require(self.role(ref) == node['role'] and {SHOWING, VISIBLE} <= self.state(ref))
        kind = node['surface']
        require(not DYNAMIC.search(self.name(ref)))
        if kind == 'toolbar':
            require(node['role'] == 63)
        elif kind == 'toolbar_group':
            require(node['role'] in (39,46,99) and 63 in ancestors)
        elif kind == 'tabs':
            require(node['role'] == 38)
            # A page-tab list alone might be a browser's private open tabs.
            # Require explicit ribbon semantics or standard command headings
            # together with a sibling toolbar. Never learn arbitrary tabs.
            children = self.kids(ref)
            tabs = [self.name(c) for c in children if c[0] == self.root[0]
                    and self.role(c) == 37]
            parent = self.at(node['route'][:-1])
            toolbar = any(c[0] == self.root[0] and self.role(c) == 63
                          for c in self.kids(parent))
            require(len(tabs) >= 2 and len(set(tabs)) == len(tabs)
                    and (TAB_SURFACE_NAME.fullmatch(self.name(ref))
                         or (toolbar and all(n in COMMAND_GROUPS for n in tabs))))
        elif kind == 'group':
            require(node['role'] in (39,46,99)
                    and self.name(ref) == node['surface_name']
                    and node['surface_name'] in COMMAND_GROUPS)
            # Generic panels are weak evidence: require multiple unique
            # standard commands before treating one as a command group.
            names = [self.name(c) for c in self.kids(ref) if c[0] == self.root[0]
                     and self.role(c) in (7,43,44,62)]
            require(len({n for n in names if n in STANDARD_CONTROLS
                         and names.count(n) == 1}) >= 2)
        elif kind == 'zoom':
            names = [self.name(child) for child in self.kids(ref)
                     if child[0] == self.root[0] and self.role(child) in (43,62)]
            require(all(names.count(name) == 1 for name in ZOOM_PAIR))
        else:
            raise Refused('Refresh required')
        return ref

    def allowed_control(self, group, role, label):
        if not safe_label(label):
            return False
        kind = group['surface']
        if kind == 'tabs':
            # Only semantic command tabs, even in an explicitly named ribbon.
            return role == 37 and label in COMMAND_GROUPS
        if role not in (7,43,44,62):
            return False
        if kind == 'zoom':
            return label in ZOOM_PAIR
        if kind == 'group':
            return label in STANDARD_CONTROLS
        return True

    def learn_surfaces(self, snapshot):
        """Discover verified visible controls; never click through tabs at setup."""
        result = []
        counts = {}
        for ref, route, role in snapshot:
            if not route or role not in SURFACE_ROLES:
                continue
            name = self.name(ref)
            if role == 63:
                candidates = [('toolbar', 'Tools')]
            elif role == 38:
                candidates = [('tabs', 'Tabs')]
            else:
                candidates = []
                if role in (39,46,99):
                    # A group nested in a toolbar has stronger structural
                    # evidence than a generic panel with a conventional name.
                    candidates.append(('toolbar_group', 'Tools'))
                    if name in COMMAND_GROUPS:
                        candidates.append(('group', name))
                candidates.append(('zoom', 'View'))
            for kind, base in candidates:
                group = dict(surface=kind, role=role, route=route, down=0,
                             label=base, children=[], _state={ENABLED, SHOWING, VISIBLE})
                if kind == 'group':
                    group['surface_name'] = name
                try:
                    self.surface_ref(group)
                except (IndexError, Refused) as exc:
                    if isinstance(exc, Refused) and str(exc) != 'Refresh required':
                        raise
                    continue
                rows = []
                for i, child in enumerate(self.kids(ref)):
                    if child[0] != self.root[0]:
                        continue
                    child_role = self.role(child)
                    if child_role not in CONTROL_ROLES:
                        continue
                    state = self.state(child)
                    if not {SHOWING, VISIBLE} <= state:
                        continue
                    raw = self.raw_name(child)
                    label = split_label(raw)[0]
                    if not self.allowed_control(group, child_role, label):
                        continue
                    try:
                        actions = self.call(child, 'GetActions', iface=ACTION)
                    except dbus.exceptions.DBusException:
                        continue
                    names = [str(a[0]).lower() for a in actions
                             if str(a[0]).lower() in NAMED_ACTIONS]
                    if len(names) != 1:
                        # Never invent a click for a control with no advertised action.
                        continue
                    rows.append(dict(role=child_role, route=route+[i], down=0, label=label,
                                     control_action=names[0], accel=accelerator(raw, actions),
                                     children=[], _state=state))
                group['children'] = [row for row in rows
                                     if sum(r['label'] == row['label'] for r in rows) == 1]
                if kind == 'zoom' and {r['label'] for r in group['children']} != ZOOM_PAIR:
                    continue
                if not group['children']:
                    continue
                counts[base] = counts.get(base, 0) + 1
                group['label'] = base if counts[base] == 1 else f"{base} {counts[base]}"
                result.append(group)
                break
        require(result, 'No menubar')
        return result

    def learn(self):
        snapshot = list(self.walk())
        bars = [(r,p) for r,p,k in snapshot if k == 34]
        require(not any(k in (33,41) and SHOWING in self.state(r)
                        and all(p[:len(path)] != path for _,path in bars)
                        for r,p,k in snapshot), 'Cancelled')
        hidden = not bars and self.app == NOTION
        if hidden:
            self.reveal()
            bars = poll(lambda: [(r,p) for r,p,k in self.walk() if k == 34])
        if not bars:
            return self.learn_surfaces(snapshot)
        require(len(bars) == 1, 'No menubar')
        result = []
        for node in self.rows(*bars[0]):
            if node.get('separator'):
                continue
            node.update(hidden=hidden, bar=bars[0][1])
            if 10 in node['_state']:
                raise Refused('Cancelled')
            if not node['children']:
                if self.work and command(node['label']) == 'About':
                    continue
                proven = ((self.app == NOTION and command(node['label']) in
                           ('File','Edit','View','History','Window','Help')) or
                          (self.work and command(node['label']) in ('Edit','Window','Help')))
                if not (proven or node.get('lazy')) or ENABLED not in node['_state']:
                    continue
                if hidden:
                    self.ensure_bar(node)
                self.expand(node)
            else:
                self.expand_nested(node, 1)
            if any(not c.get('separator') for c in node['children']):
                result.append(node)
        require(result, 'No menubar')
        return result

    def refresh(self, menus, reveal=False):
        """Read only known routes. Never auto-open menus during focus."""
        def visit(node):
            if node.get('separator'):
                return
            try:
                ref = self.resolve(node)
                node['_state'] = self.state(ref)
                if node.get('lazy'):
                    if not reveal or ENABLED not in node['_state']:
                        return
                    self.open(node)
                    if 'popup' in node:
                        poll(lambda: self.popup(node, node['popup']))
                    else:
                        poll(lambda: self.kids(ref))
                for child in node['children']:
                    visit(child)
                if node.get('lazy'):
                    self.close_level(node, 0 if node.get('bar') else 1)
            except (IndexError, Refused) as exc:
                if reveal or str(exc) == 'Cancelled':
                    raise
                node['_state'] = set()

        for node in menus:
            if node.get('surface'):
                try:
                    self.surface_ref(node)
                    node['_state'] = {ENABLED, SHOWING, VISIBLE}
                    for child in node['children']:
                        require(child['route'][:-1] == node['route'] and 'control_action' in child)
                        visit(child)
                        if child.get('label') and not self.allowed_control(
                                node, child['role'], child['label']):
                            child['_state'] = set()
                except (IndexError, Refused) as exc:
                    if reveal or (isinstance(exc, Refused) and str(exc) != 'Refresh required'):
                        raise
                    node['_state'] = set()
                    for child in node['children']:
                        child['_state'] = set()
                continue
            if not node.get('bar'):
                # Pre-upgrade records did not bind routes to a menu bar.
                raise Refused('Refresh required')
            if node.get('hidden'):
                if not reveal:
                    continue
                self.ensure_bar(node)
            require(node['route'][:-1] == node['bar'] and self.role(self.at(node['bar'])) == 34)
            visit(node)
        return menus

    def activate(self, chain):
        head, leaf = chain[0], chain[-1]
        require(len(chain) >= 2)
        if head.get('surface'):
            valid(head)
            require(len(chain) == 2 and leaf['route'][:-1] == head['route']
                    and 'control_action' in leaf)
            parent = self.surface_ref(head)
            ref = self.resolve(leaf)
            require(ref in self.kids(parent) and {ENABLED, SHOWING, VISIBLE} <= self.state(ref))
            require(self.allowed_control(head, leaf['role'], leaf['label']))
            if head['surface'] == 'tabs' and SELECTED in self.state(ref):
                # An already-selected tab is not a second command dispatch.
                return
            require(self.action(ref, requested=leaf['control_action']))
            return
        require('control_action' not in leaf)
        if head.get('hidden'):
            self.ensure_bar(head)
        if 'bar' in head:
            require(head['route'][:-1] == head['bar'] and self.role(self.at(head['bar'])) == 34)
        for level,parent in enumerate(chain[:-1]):
            ref = self.resolve(parent)
            live = self.state(ref)
            require(ENABLED in live and ('bar' not in head or VISIBLE in live))
            lazy = parent.get('lazy') or ('bar' not in head and (self.work or self.app == NOTION))
            if not lazy:
                child = chain[level + 1]
                lazy = SHOWING not in self.state(self.resolve(child))
            if lazy:
                self.open(parent)
                if 'popup' in parent:
                    poll(lambda: self.popup(parent, parent['popup']))
        def ready():
            item = self.resolve(leaf)
            return item if SHOWING in self.state(item) else None

        ref = poll(ready)
        state = self.state(ref)
        require({ENABLED, SHOWING, VISIBLE} <= state)
        accel = {'Zoom Out':'<Ctrl>minus','Actual Size':'<Ctrl>0'}.get(command(leaf['label']))
        if self.app == NOTION and accel and command(head['label']) == 'View' and self.opened:
            self.opened = False
            self.key('Escape')
            self.key(accel)
            return
        if self.app != NOTION and self.action(ref):
            return
        require(self.opened and 0 < leaf['down'] <= 50)
        count = leaf['down']
        if not ({SELECTED, FOCUSED} & state):
            while count:
                batch = min(8, count)
                if batch == 1:
                    self.key('Down')
                else:
                    require(self.keyer.down(batch, self.guard))
                count -= batch

        def selected():
            current = self.resolve(leaf)
            require(current == ref)
            live = self.state(current)
            return {SELECTED, FOCUSED} & live and {ENABLED, SHOWING, VISIBLE} <= live

        poll(selected)
        self.opened = False
        self.key('Return')
, re.I)
# Only application/window chrome containers; never descend through document,
# list, text, form, canvas or web content roles to infer command surfaces.
SURFACE_ANCESTORS = (20, 23, 28, 30, 39, 46, 49, 53, 63, 69, 75, 99)
NAMED_ACTIONS = ('click', 'activate', 'press')
ZOOM_PAIR = {'Zoom In', 'Zoom Out'}
ENABLED, FOCUSED, SELECTED, SHOWING, VISIBLE = 8, 12, 23, 25, 30


MOD = r'(?:Ctrl|Control|Shift|Alt|Primary|Super|Meta)'
KEY = r'(?:F(?:2[0-4]|1[0-9]|[1-9])|Delete|Enter|Return|Tab|Space|Escape|Backspace|Home|End|Left|Right|Up|Down|PageUp|PageDown|[A-Z0-9=+.,/\\-])'
BINDING = re.compile(rf'(?:(?:{MOD}\+)+{KEY}|F(?:2[0-4]|1[0-9]|[1-9]))', re.I)
DYNAMIC = re.compile(r'recent|document[s]? list|chat|conversation|account|profile|reopen file|previous files|最近|最近使用|récent|zuletzt', re.I)


def binding(raw):
    value = re.sub(rf'<({MOD})>', r'\1+', raw.strip(), flags=re.I)
    if BINDING.fullmatch(value):
        return re.sub(rf'({MOD})\+', r'<\1>', value, flags=re.I)
    return ''


def split_label(raw):
    # egui/AccessKit often appends a list of shortcuts in parentheses.
    # Only remove it if every entry is a recognized binding; preserve
    # literal parenthetical text and unknown platform-specific glyphs.
    match = re.fullmatch(r'(.+?)\s+\(([^()]*)\)', raw.strip())
    if match:
        hints = [binding(part) for part in match[2].split(',')]
        if hints and all(hints):
            return match[1].strip(), hints[0]
    parts = raw.strip().rsplit(None, 1)
    if len(parts) == 2 and binding(parts[1]):
        return parts[0].strip(), binding(parts[1])
    return raw.partition('\t')[0].strip(), ''


def command(label):
    name = re.sub(r'\([A-Za-z]\)$', '', split_label(label)[0]).rstrip('.… ')
    return name if name in COMMANDS else None


def accelerator(label, actions):
    hint = split_label(label)[1]
    if hint:
        return hint
    for action in actions:
        if len(action) > 2:
            hint = binding(str(action[2]).split(';')[-1])
            if hint:
                return hint
    return ''


def safe_label(label):
    return (0 < len(label) <= 80 and label.isprintable()
            and not DYNAMIC.search(label) and not re.search(r'[@\\/:]|\w\.\w|^\d+\s', label))


def fingerprint(label, salt):
    return hashlib.blake2b(label.encode(), salt=bytes.fromhex(salt), digest_size=16).hexdigest()


def persistent(nodes):
    """Persist only standard names. Unknown commands must be rehydrated."""
    result = []
    for node in nodes:
        if node.get('separator'):
            result.append({'separator': True})
            continue
        saved = {k:node[k] for k in ('role','route','down','popup','hidden','lazy','accel',
                                      'label','salt','digest','bar','surface','control_action') if k in node}
        if not saved.get('surface') and not command(saved.get('label','')):
            label = saved.pop('label', None)
            if label:
                saved['salt'] = secrets.token_hex(16)
                saved['digest'] = fingerprint(label, saved['salt'])
        saved['children'] = persistent(node['children'])
        result.append(saved)
    return result


def valid(node):
    if node.get('surface'):
        require(node['surface'] in ('toolbar', 'zoom')
                and node['role'] in SURFACE_ROLES
                and re.fullmatch(r'(?:Tools|View)(?: [1-9][0-9]*)?', node['label'])
                and 'control_action' not in node and 'digest' not in node)
    elif 'control_action' in node:
        require(node['role'] in CONTROL_ROLES and node['control_action'] in NAMED_ACTIONS
                and not node['children'])
    else:
        require(node['role'] in ROLES)
    if 'digest' in node:
        require(re.fullmatch('[0-9a-f]{32}', node['salt']) and
                re.fullmatch('[0-9a-f]{32}', node['digest']))
    else:
        require(safe_label(node['label']) or command(node['label']))
    for route in [node['route']] + [node[k] for k in ('popup','bar') if k in node]:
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
        if node.get('surface'):
            require(not parents and node['children'])
        if 'control_action' in node:
            require(len(parents) == 1 and parents[0].get('surface'))
        elif parents and parents[0].get('surface'):
            raise Refused('Refresh required')
        if not parents and node.get('bar'):
            require(node['route'][:-1] == node['bar'])
        if parents:
            parent = parents[-1]
            require(node['route'][:-1] == parent.get('popup', parent['route']))
        key = 'accessible-' + '-'.join('.'.join(map(str, p['route'])) for p in chain)
        children = render(node['children'], actions, chain)
        if not children:
            require(key not in actions)
            if not node.get('lazy'):
                actions[key] = chain
        state = node.get('_state', set())
        # A closed lazy popup has unknown state. Offer a guarded request
        # only for known labels, never for a disabled or unresolved route.
        deferred = bool('_state' not in node and chain[0].get('bar')
                        and any(p.get('lazy') or p.get('hidden') for p in chain)
                        and all(p.get('label') and ('_state' not in p or
                                {ENABLED, VISIBLE} <= p['_state']) for p in chain)
                        and (children or key in actions))
        tree.append(dict(deferred=deferred, label=node.get('label') or 'Load menu state…', key=key,
                         enabled=bool((children or key in actions) and node.get('label')
                                      and ENABLED in state and VISIBLE in state),
                         accel=binding(node.get('accel','')), children=children,
                         toggleType={8:'checkmark',45:'radio',62:'checkmark'}.get(node['role'],''),
                         toggleState=4 in state if state else None))
    return tree


def poll(read, timeout=.35):
    until = time.monotonic() + timeout
    while True:
        try:
            value = read()
            if value:
                return value
        except IndexError:
            pass
        if time.monotonic() >= until:
            raise Refused('Refresh required')
        time.sleep(.015)


class Session:
    def __init__(self, target, guard, keyer, cancelled=lambda: False):
        self.cancelled = cancelled
        self.app, pid = target[1:3]
        self.work = self.app.lower().replace(' ', '') == WORK
        self.guard, self.keyer = guard, keyer
        self.end = time.monotonic() + 12
        self.opened = False
        session = dbus.SessionBus(private=True)
        session.set_exit_on_disconnect(False)
        try:
            obj = session.get_object('org.a11y.Bus', '/org/a11y/bus', introspect=False)
            require(dbus.Interface(obj, PROPS).Get('org.a11y.Status', 'IsEnabled', timeout=.5),
                    'Accessibility disabled')
            address = dbus.Interface(obj, 'org.a11y.Bus').GetAddress(timeout=.5)
        finally:
            session.close()
        self.bus = dbus.bus.BusConnection(str(address))
        self.bus.set_exit_on_disconnect(False)
        try:
            self._select_root(pid)
        except Exception:
            self.bus.close()
            raise

    def _select_root(self, pid):
        registry = ('org.a11y.atspi.Registry', '/org/a11y/atspi/accessible/root')
        roots = []
        for ref in self.kids(registry):
            try:
                owner = self.call(('org.freedesktop.DBus','/org/freedesktop/DBus'),
                                  'GetConnectionUnixProcessID', ref[0], iface='org.freedesktop.DBus')
                if matches(self.app, pid, int(owner)):
                    roots.append(ref)
            except Refused:
                raise
            except dbus.exceptions.DBusException:
                continue
        require(len(roots) == 1, 'Ambiguous window')
        self.root = roots[0]
        require(self.root[0].startswith(':') and self.role(self.root) == 75,
                'Ambiguous window')

    def call(self, ref, method, *args, iface=ACC):
        require(not getattr(self, 'cancelled', lambda: False)(), 'Cancelled')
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
        return split_label(self.raw_name(ref))[0]

    def raw_name(self, ref):
        return str(self.call(ref, 'Get', ACC, 'Name', iface=PROPS))

    def state(self, ref):
        words = self.call(ref, 'GetState')
        return {i for i in range(len(words)*32) if int(words[i//32]) & (1 << (i%32))}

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

    def key(self, value):
        self.guard()
        require(self.keyer.send(value))

    def action(self, ref, heading=False, requested=None):
        try:
            actions = self.call(ref, 'GetActions', iface=ACTION)
        except dbus.exceptions.DBusException:
            return False
        indices = [i for i,a in enumerate(actions) if a[0].lower() in ('click','activate','press')]
        if requested:
            indices = [i for i,a in enumerate(actions) if a[0].lower() == requested]
        elif actions and not actions[0][0] and (self.work or (heading and self.app == NOTION)):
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

    def reveal(self):
        self.key('Alt_L')
        self.opened = True

    def cleanup(self):
        try:
            if self.opened:
                self.key('Escape')
        finally:
            self.bus.close()

    def at(self, route):
        ref = self.root
        for i in route:
            ref = self.kids(ref)[i]
            require(ref[0] == self.root[0])
        return ref

    def resolve(self, node):
        valid(node)
        ref = self.at(node['route'])
        require(self.role(ref) == node['role'])
        if node.get('surface'):
            return self.surface_ref(node)
        label = self.name(ref)
        if 'digest' in node:
            require(safe_label(label) and fingerprint(label, node['salt']) == node['digest'])
            node['label'] = label
        else:
            require(label == node['label'])
        return ref

    def control(self, selector):
        role, name = selector['role'], selector['name']
        action = selector.get('action', 'click')
        require(role in (43,62) and isinstance(name, str) and safe_label(name)
                and action in ('click','press','activate'))
        parent = selector.get('parent')
        hits = []
        for ref, path, kind in self.walk():
            if kind != role or self.raw_name(ref) != name:
                continue
            if parent:
                ancestor = self.at(path[:-1])
                if (self.role(ancestor) != parent['role'] or
                        self.raw_name(ancestor) != parent['name']):
                    continue
            hits.append((ref,path))
        require(len(hits) == 1)
        ref, path = hits[0]
        require(self.at(path) == ref and self.raw_name(ref) == name and self.role(ref) == role)
        require(self.action(ref, requested=action))

    def rows(self, ref, path, depth=0, restricted=False):
        require(depth < 10)
        rows = []
        down = 0
        for i,child in enumerate(self.kids(ref)):
            require(child[0] == self.root[0])
            role = self.role(child)
            if role == 50:
                rows.append({'separator':True})
                continue
            if role not in ROLES:
                continue
            raw = self.raw_name(child)
            label = split_label(raw)[0]
            state = self.state(child)
            if ENABLED in state and VISIBLE in state:
                down += 1
            if not command(label) and (restricted or not safe_label(label)):
                continue
            row = dict(label=label, role=role, route=path+[i], down=down,
                       children=[], _state=state)
            try:
                actions = self.call(child, 'GetActions', iface=ACTION)
            except dbus.exceptions.DBusException:
                actions = []
            row['accel'] = accelerator(raw, actions)
            valid(row)
            if role == 33 or 9 in state or 42 in state:
                row['children'] = self.rows(child, path+[i], depth+1,
                    restricted or command(label) in ('History','Window','Bookmarks'))
                row['lazy'] = not row['children']
            rows.append(row)
        return rows

    def open(self, node):
        ref = self.resolve(node)
        state = self.state(ref)
        require(node['role'] == 33 or 9 in state or 42 in state or
                (self.app == NOTION and node['role'] == 35 and node.get('bar')) or
                (self.work and node.get('bar') and command(node['label']) in ('Edit','Help','Window')))
        require(10 not in state, 'Cancelled')
        require(self.action(ref, True))
        self.opened = True

    def associated(self, popup, heading, label, same_branch):
        # ATSPI_RELATION_POPUP_FOR and CONTROLLED_BY override any label.
        try:
            relations = self.call(popup, 'GetRelationSet')
        except dbus.exceptions.DBusException:
            return False
        owners = {(str(s or popup[0]), str(p)) for kind,refs in relations
                  if kind in (4,15) for s,p in refs}
        if owners:
            return owners == {heading}
        # In the current window an unrelated menu can have the same name.
        # Without an explicit relation also require an expanded heading.
        if same_branch and 10 not in self.state(heading):
            return False
        return bool(label) and self.name(popup) == label

    def popup(self, node, route):
        ref = self.at(route)
        if self.role(ref) not in (33,41) or SHOWING not in self.state(ref):
            return None
        require(self.associated(ref, self.resolve(node), node['label'],
                                route[0] == node['route'][0]))
        return ref

    def sibling_popups(self, route):
        """Inspect sibling containers along the route, including other popup windows.

        The path to the heading is already known. Never walk other headings,
        documents, lists, text controls or the contents of unowned menus.
        """
        queue = deque()
        seen = set()
        ref = self.root
        for depth, index in enumerate(route):
            seen.add(ref)
            children = self.kids(ref)
            if self.role(ref) not in (33, 34, 41):
                for i, child in enumerate(children):
                    if i != index and child[0] == self.root[0]:
                        queue.append((child, route[:depth]+[i]))
            require(len(queue) <= 800, 'Menu too large')
            ref = children[index]
            require(ref[0] == self.root[0])
        while queue:
            item, path = queue.popleft()
            if item in seen or item == ref:
                continue
            seen.add(item)
            require(len(seen) <= 800 and len(path) <= 32, 'Menu too large')
            role = self.role(item)
            if role in (33,41):
                if SHOWING in self.state(item):
                    yield item, path
            elif role in (20,23,28,30,39,46,49,69,85,99):
                for i, child in enumerate(self.kids(item)):
                    if child[0] == self.root[0]:
                        queue.append((child, path+[i]))
                require(len(queue) <= 800, 'Menu too large')

    def close_level(self, node, depth):
        """Release only a menu opened here. Do not advance on uncertain cleanup."""
        self.opened = False
        self.key('Escape')

        def closed():
            try:
                if 'popup' in node:
                    ref = self.at(node['popup'])
                    return self.role(ref) not in (33,41) or SHOWING not in self.state(ref)
                heading = self.resolve(node)
                return 10 not in self.state(heading) and not any(
                    SHOWING in self.state(child) for child in self.kids(heading)
                    if child[0] == self.root[0] and self.role(child) in ROLES)
            except IndexError:
                return True

        poll(closed)
        self.opened = depth > 0

    def ensure_bar(self, node):
        """Escape may also hide the menubar. Only reveal when absent."""
        require(self.app == NOTION and node.get('bar'))
        def visible():
            ref = self.at(node['bar'])
            return self.role(ref) == 34 and SHOWING in self.state(ref)
        try:
            if visible():
                return
        except IndexError:
            pass
        self.reveal()
        poll(visible)

    def expand(self, node, depth=0):
        require(depth < 8, 'Menu too large')
        self.open(node)

        def locate():
            ref = self.resolve(node)
            if self.kids(ref):
                return ref, node['route']
            candidates = [(r,path) for r,path in self.sibling_popups(node['route'])
                          if self.associated(r, ref, node['label'],
                                             path[0] == node['route'][0])]
            require(len(candidates) <= 1, 'Ambiguous window')
            return candidates[0] if candidates else None

        parent, route = poll(locate)
        if route != node['route']:
            node['popup'] = route
        node['lazy'] = True
        node['children'] = self.rows(parent, route, depth+1,
                                     command(node['label']) in ('History','Window','Bookmarks'))
        # A history/window popup may contain only excluded dynamic rows.
        # Omit it without discarding other validated headings.
        self.expand_nested(node, depth+1)
        self.close_level(node, depth)

    def expand_nested(self, node, depth):
        for child in node['children']:
            if child.get('lazy') and ENABLED in child['_state'] and SHOWING in child['_state']:
                self.expand(child, depth)
            elif child.get('children'):
                self.expand_nested(child, depth+1)

    def surface_ref(self, node):
        """Recheck the full route and the semantic command-surface evidence."""
        ref = self.root
        for index in node['route']:
            require(self.role(ref) in SURFACE_ANCESTORS)
            ref = self.kids(ref)[index]
            require(ref[0] == self.root[0])
        require(self.role(ref) == node['role'] and {SHOWING, VISIBLE} <= self.state(ref))
        if node['surface'] == 'toolbar':
            require(node['role'] == 63)
        else:
            # Unlabelled egui-style panels are not necessarily toolbars.
            # A unique, paired zoom control is narrow semantic evidence;
            # never infer arbitrary commands from a generic panel.
            names = [self.name(child) for child in self.kids(ref)
                     if child[0] == self.root[0] and self.role(child) in CONTROL_ROLES]
            require(all(names.count(name) == 1 for name in ZOOM_PAIR))
        return ref

    def learn_surfaces(self, snapshot):
        """Read visible named commands without opening tabs or invoking controls."""
        result = []
        counts = {'Tools': 0, 'View': 0}
        for ref, route, role in snapshot:
            if not route or role not in SURFACE_ROLES:
                continue
            kind = 'toolbar' if role == 63 else 'zoom'
            base = 'Tools' if kind == 'toolbar' else 'View'
            group = dict(surface=kind, role=role, route=route, down=0,
                         label=base, children=[], _state={ENABLED, SHOWING, VISIBLE})
            try:
                self.surface_ref(group)
            except (IndexError, Refused) as exc:
                if isinstance(exc, Refused) and str(exc) != 'Refresh required':
                    raise
                continue
            rows = []
            for i, child in enumerate(self.kids(ref)):
                if child[0] != self.root[0]:
                    continue
                kind_role = self.role(child)
                if kind_role not in CONTROL_ROLES:
                    continue
                state = self.state(child)
                if not {SHOWING, VISIBLE} <= state:
                    continue
                raw = self.raw_name(child)
                label = split_label(raw)[0]
                if not safe_label(label) or (kind == 'zoom' and label not in ZOOM_PAIR):
                    continue
                try:
                    actions = self.call(child, 'GetActions', iface=ACTION)
                except dbus.exceptions.DBusException:
                    continue
                names = [str(a[0]).lower() for a in actions if str(a[0]).lower() in NAMED_ACTIONS]
                if len(names) != 1:
                    continue
                rows.append(dict(role=kind_role, route=route+[i], down=0, label=label,
                                 control_action=names[0], accel=accelerator(raw, actions),
                                 children=[], _state=state))
            # A duplicate name is not a reliable menu command.
            group['children'] = [row for row in rows
                                 if sum(r['label'] == row['label'] for r in rows) == 1]
            if kind == 'zoom' and {r['label'] for r in group['children']} != ZOOM_PAIR:
                continue
            if not group['children']:
                continue
            counts[base] += 1
            group['label'] = base if counts[base] == 1 else f"{base} {counts[base]}"
            result.append(group)
        require(result, 'No menubar')
        return result

    def learn(self):
        snapshot = list(self.walk())
        bars = [(r,p) for r,p,k in snapshot if k == 34]
        require(not any(k in (33,41) and SHOWING in self.state(r)
                        and all(p[:len(path)] != path for _,path in bars)
                        for r,p,k in snapshot), 'Cancelled')
        hidden = not bars and self.app == NOTION
        if hidden:
            self.reveal()
            bars = poll(lambda: [(r,p) for r,p,k in self.walk() if k == 34])
        if not bars:
            return self.learn_surfaces(snapshot)
        require(len(bars) == 1, 'No menubar')
        result = []
        for node in self.rows(*bars[0]):
            if node.get('separator'):
                continue
            node.update(hidden=hidden, bar=bars[0][1])
            if 10 in node['_state']:
                raise Refused('Cancelled')
            if not node['children']:
                if self.work and command(node['label']) == 'About':
                    continue
                proven = ((self.app == NOTION and command(node['label']) in
                           ('File','Edit','View','History','Window','Help')) or
                          (self.work and command(node['label']) in ('Edit','Window','Help')))
                if not (proven or node.get('lazy')) or ENABLED not in node['_state']:
                    continue
                if hidden:
                    self.ensure_bar(node)
                self.expand(node)
            else:
                self.expand_nested(node, 1)
            if any(not c.get('separator') for c in node['children']):
                result.append(node)
        require(result, 'No menubar')
        return result

    def refresh(self, menus, reveal=False):
        """Read only known routes. Never auto-open menus during focus."""
        def visit(node):
            if node.get('separator'):
                return
            try:
                ref = self.resolve(node)
                node['_state'] = self.state(ref)
                if node.get('lazy'):
                    if not reveal or ENABLED not in node['_state']:
                        return
                    self.open(node)
                    if 'popup' in node:
                        poll(lambda: self.popup(node, node['popup']))
                    else:
                        poll(lambda: self.kids(ref))
                for child in node['children']:
                    visit(child)
                if node.get('lazy'):
                    self.close_level(node, 0 if node.get('bar') else 1)
            except (IndexError, Refused) as exc:
                if reveal or str(exc) == 'Cancelled':
                    raise
                node['_state'] = set()

        for node in menus:
            if node.get('surface'):
                try:
                    self.surface_ref(node)
                    node['_state'] = {ENABLED, SHOWING, VISIBLE}
                    for child in node['children']:
                        require(child['route'][:-1] == node['route'] and 'control_action' in child)
                        visit(child)
                except (IndexError, Refused) as exc:
                    if reveal or (isinstance(exc, Refused) and str(exc) != 'Refresh required'):
                        raise
                    node['_state'] = set()
                    for child in node['children']:
                        child['_state'] = set()
                continue
            if not node.get('bar'):
                # Pre-upgrade records did not bind routes to a menu bar.
                raise Refused('Refresh required')
            if node.get('hidden'):
                if not reveal:
                    continue
                self.ensure_bar(node)
            require(node['route'][:-1] == node['bar'] and self.role(self.at(node['bar'])) == 34)
            visit(node)
        return menus

    def activate(self, chain):
        head, leaf = chain[0], chain[-1]
        require(len(chain) >= 2)
        if head.get('surface'):
            valid(head)
            require(len(chain) == 2 and leaf['route'][:-1] == head['route']
                    and 'control_action' in leaf)
            parent = self.surface_ref(head)
            ref = self.resolve(leaf)
            require(ref in self.kids(parent) and {ENABLED, SHOWING, VISIBLE} <= self.state(ref))
            if head['surface'] == 'zoom':
                require(leaf['label'] in ZOOM_PAIR)
            require(self.action(ref, requested=leaf['control_action']))
            return
        require('control_action' not in leaf)
        if head.get('hidden'):
            self.ensure_bar(head)
        if 'bar' in head:
            require(head['route'][:-1] == head['bar'] and self.role(self.at(head['bar'])) == 34)
        for level,parent in enumerate(chain[:-1]):
            ref = self.resolve(parent)
            live = self.state(ref)
            require(ENABLED in live and ('bar' not in head or VISIBLE in live))
            lazy = parent.get('lazy') or ('bar' not in head and (self.work or self.app == NOTION))
            if not lazy:
                child = chain[level + 1]
                lazy = SHOWING not in self.state(self.resolve(child))
            if lazy:
                self.open(parent)
                if 'popup' in parent:
                    poll(lambda: self.popup(parent, parent['popup']))
        def ready():
            item = self.resolve(leaf)
            return item if SHOWING in self.state(item) else None

        ref = poll(ready)
        state = self.state(ref)
        require({ENABLED, SHOWING, VISIBLE} <= state)
        accel = {'Zoom Out':'<Ctrl>minus','Actual Size':'<Ctrl>0'}.get(command(leaf['label']))
        if self.app == NOTION and accel and command(head['label']) == 'View' and self.opened:
            self.opened = False
            self.key('Escape')
            self.key(accel)
            return
        if self.app != NOTION and self.action(ref):
            return
        require(self.opened and 0 < leaf['down'] <= 50)
        count = leaf['down']
        if not ({SELECTED, FOCUSED} & state):
            while count:
                batch = min(8, count)
                if batch == 1:
                    self.key('Down')
                else:
                    require(self.keyer.down(batch, self.guard))
                count -= batch

        def selected():
            current = self.resolve(leaf)
            require(current == ref)
            live = self.state(current)
            return {SELECTED, FOCUSED} & live and {ENABLED, SHOWING, VISIBLE} <= live

        poll(selected)
        self.opened = False
        self.key('Return')
