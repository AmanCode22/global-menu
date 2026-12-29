"""Bounded probing on a worker-owned connection. Inspired by Orbit #36."""
import time
from xml.etree import ElementTree
import dbus

from compatibility import require

DBUSMENU = 'com.canonical.dbusmenu'
GTK = 'org.gtk.Menus'
SNI = 'org.kde.StatusNotifierItem'


def inspect_owner(bus, name, deadline, registered=None):
    pending = ['/', '/MenuBar', '/org/appmenu/gtk/window', '/StatusNotifierItem']
    if registered:
        pending.append(registered)
    seen, tray, candidates = set(), set(), []
    while pending:
        path = pending.pop(0)
        require(len(path) <= 1024, 'Menu too large')
        if path in seen:
            continue
        require(len(seen) < 64 and time.monotonic() < deadline, 'Timeout')
        seen.add(path)
        obj = bus.get_object(name, path, introspect=False)
        try:
            xml = obj.Introspect(dbus_interface='org.freedesktop.DBus.Introspectable',
                                 timeout=.5)
        except dbus.exceptions.DBusException as exc:
            error_name = exc.get_dbus_name() or ''
            if error_name.endswith(('UnknownObject', 'UnknownMethod', 'InvalidArgs')):
                continue
            if error_name.endswith(('NoReply', 'Timeout', 'NoRoute', 'AccessDenied',
                                    'ServiceUnknown', 'NameHasNoOwner')):
                # The owner's tray references may not have been examined yet.
                # Discard partial results from this owner, continue with others.
                return []
            raise
        require(len(xml) < 262144)
        root = ElementTree.fromstring(xml)
        interfaces = {i.get('name') for i in root.findall('interface')}
        if SNI in interfaces:
            tray.add(str(obj.Get(SNI, 'Menu', dbus_interface='org.freedesktop.DBus.Properties',
                                 timeout=.5)))
        if path == registered or path.startswith(('/MenuBar/', '/org/appmenu/gtk/window/')):
            if DBUSMENU in interfaces:
                candidates.append((path, DBUSMENU))
            elif GTK in interfaces and '/menubar' in path:
                candidates.append((path, GTK))
        for node in root.findall('node'):
            child = path.rstrip('/') + '/' + node.attrib['name']
            if child.startswith(('/MenuBar/', '/org/appmenu/', '/StatusNotifierItem')) or 'StatusNotifierItem' in child:
                require(len(child) <= 1024 and len(pending) < 64, 'Menu too large')
                pending.append(child)
    return [(p,k) for p,k in candidates if p not in tray]
