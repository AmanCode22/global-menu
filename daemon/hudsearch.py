"""Pure, read-only HUD index. No D-Bus calls or UI-thread tree walking."""
from dataclasses import dataclass

SEP = ' › '
LIMIT = 80
POWER = frozenset(('Session  »  Suspend', 'Session  »  Restart', 'Session  »  Shut Down'))


@dataclass(frozen=True)
class Node:
    label: str
    key: str
    accel: str
    checked: bool
    children: tuple


def freeze(tree, source):
    nodes = []
    for node in tree:
        if not isinstance(node, dict) or node.get('separator') is True or node.get('enabled') is False:
            continue
        if source == 'fallback' and node.get('key') in POWER:
            continue
        children = node.get('children')
        # Do not turn a submenu containing only disabled items into an action.
        if isinstance(children, list) and children:
            children = freeze(children, source)
            if not children:
                continue
        else:
            children = ()
        label = str(node.get('label') or '').strip()
        if not label and not children:
            continue
        nodes.append(Node(label, str(node.get('key') or node.get('label') or ''),
                          str(node.get('accelLabel') or ''),
                          node.get('toggleState') is True and bool(node.get('toggleType')),
                          children))
    return tuple(nodes)


def flatten(nodes, path=()):
    for node in nodes:
        if node.children:
            yield from flatten(node.children, path + ((node.label,) if node.label else ()))
        elif node.label:
            label = node.label.casefold()
            # Index command tokens and shortcuts once per menu revision.
            candidates = tuple(''.join(c if c.isalnum() else ' ' for c in label).split())
            yield (node, path, label, (node.label + ' ' + SEP.join(path)).casefold(),
                   shortcut(node.accel), candidates, ''.join(candidates),
                   ''.join(word[0] for word in candidates))


def shortcut(text):
    # Only explicit chord queries use this; normal words keep their usual ranking.
    return ''.join(text.casefold().split())


def fuzzy_word(word, candidates, compact, initials):
    # Bound approximate matching and favor abbreviations over arbitrary gaps.
    if not 2 <= len(word) <= 64:
        return False
    if len(word) >= 2 and word == initials:
        return True
    if len(word) < 3:
        return False
    for candidate in candidates + (compact,):
        if not candidate or candidate[0] != word[0]:
            continue
        pos = 0
        for char in word[1:]:
            pos = candidate.find(char, pos + 1, len(word) + 3)
            if pos < 0:
                break
        else:
            return True
    return False


def search_rank(query, words, chord, label, hay, accel, candidates, compact, initials):
    if not query:
        return 0
    if chord and chord == accel:
        return 6
    if label == query:
        return 5
    if label.startswith(query):
        return 4
    if query in label:
        return 3
    if all(word in label for word in words):
        return 2
    if all(word in hay for word in words):
        return 1
    # Paths can disambiguate a fuzzy command, but are never fuzzy-matched
    # themselves. Short or excessive tokens cannot trigger approximate matches.
    if len(words) <= 12 and all(
            word in hay or fuzzy_word(word, candidates, compact, initials)
            for word in words):
        return 0
    return None


class HudIndex:
    def __init__(self, app, source, window_id, revision, tree):
        self.app, self.source, self.window_id, self.revision = app, source, window_id, revision
        self.nodes = freeze(tree, source)
        self.items = tuple(flatten(self.nodes))

    def response(self, request):
        query, epoch, mode = request.get('query'), request.get('epoch'), request.get('mode')
        if (not isinstance(query, str) or len(query) > 2048 or type(epoch) is not int
                or mode not in ('search', 'browse')
                or type(self.window_id) is not int or self.source == 'none'
                or type(request.get('windowId')) is not int or type(request.get('menuId')) is not int
                or request['windowId'] != self.window_id or request['menuId'] != self.revision):
            return {'ok': False}
        nodes, path, text = self.nodes, (), query.strip()
        browse = mode == 'browse'
        if browse and '›' in text:
            parts = [part.strip() for part in text.split('›')]
            for segment in parts[:-1]:
                node = next((n for n in nodes if n.children and n.label.lower() == segment.lower()), None)
                if node is None:
                    nodes, path = self.nodes, ()
                    break
                nodes, path = node.children, path + (node.label,)
            else:
                text = parts[-1]

        def action(node, parent, show_path):
            title = SEP.join(parent + (node.label,)) if show_path else node.label
            if node.checked:
                title = '✓ ' + title
            if node.accel:
                title += '   (' + node.accel + ')'
            return {'id': '\x01action:%d:%d:%d:%s' % (epoch, self.window_id, self.revision, node.key),
                    'title': title, 'icon': self.app, 'glyph': 'menu-2'}

        if browse and not text:
            rows = []
            if path:
                rows.append({'id': '\x01open:' + SEP.join(path[:-1]), 'title': '‹ Back', 'glyph': 'chevron-left'})
            for node in nodes:
                if node.children:
                    rows.append({'id': '\x01open:' + SEP.join(path + (node.label,)),
                                 'title': node.label + ' ›', 'icon': self.app, 'glyph': 'chevron-right'})
                elif node.label:
                    rows.append(action(node, path, False))
                if len(rows) >= LIMIT:
                    break
        else:
            items = self.items if nodes is self.nodes else tuple(flatten(nodes, path))
            q = ' '.join(text.casefold().split())
            words = q.split()
            chord = shortcut(q) if '+' in q else ''
            # Stable ranking without sorting the whole result set.
            groups = [[] for _ in range(7)]
            for node, parent, label, hay, accel, candidates, compact, initials in items:
                rank = search_rank(q, words, chord, label, hay, accel,
                                   candidates, compact, initials)
                if rank is not None and len(groups[rank]) < LIMIT:
                    groups[rank].append((node, parent))
            rows = [action(node, parent, True) for group in reversed(groups)
                    for node, parent in group][:LIMIT]
        return {'ok': True, 'rows': rows, 'menuId': self.revision, 'windowId': self.window_id}
