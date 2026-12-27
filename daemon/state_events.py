"""One focused AT-SPI owner per subprocess. Only bounded deltas cross stdout."""
import json
import sys

from compatibility import require, _start_time, Refused


BITS = {'enabled': 8, 'checked': 4, 'selected': 23, 'visible': 30, 'showing': 25}


class Batch:
    def __init__(self, owner):
        self.owner = owner
        self.pending = {}
        self.overflow = False

    def add(self, sender, path, signal, detail, value):
        if sender != self.owner or not path or len(path) > 256:
            return False
        if signal == 'StateChanged' and detail in BITS:
            field = str(detail)
        elif signal in ('ChildrenChanged', 'SelectionChanged') or (
                signal == 'PropertyChange' and detail in ('accessible-name', 'accessible-role')):
            field = 'structure'
        else:
            return False
        if len(self.pending) >= 128 and (path, field) not in self.pending:
            self.overflow = True
        else:
            self.pending[path, field] = bool(value)
        return True

    def drain(self):
        updates = [[p, f, v] for (p, f), v in self.pending.items()]
        result = dict(changes=updates, overflow=self.overflow)
        self.pending.clear()
        self.overflow = False
        return result


def listen():
    import dbus
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib
    from accessible import Session

    DBusGMainLoop(set_as_default=True)
    target, owner = json.loads(sys.stdin.readline())
    require(_start_time(target[2]) == target[3])
    session = Session(target, lambda: None, None)
    require(session.root[0] == owner)
    batch = Batch(owner)
    loop = GLib.MainLoop()
    timer = None

    def flush():
        nonlocal timer
        timer = None
        print(json.dumps(batch.drain()), flush=True)
        return False

    def event(detail, value, *args, sender, path, member):
        nonlocal timer
        if batch.add(sender, path, member, detail, value) and timer is None:
            timer = GLib.timeout_add(200, flush)

    bus = session.bus
    bus.add_signal_receiver(event, dbus_interface='org.a11y.atspi.Event.Object',
                            bus_name=owner, sender_keyword='sender', path_keyword='path',
                            member_keyword='member')
    bus.add_signal_receiver(lambda *args: loop.quit(), signal_name='NameOwnerChanged',
                            dbus_interface='org.freedesktop.DBus', bus_name='org.freedesktop.DBus',
                            arg0=owner)
    bus.call_on_disconnection(lambda *_: loop.quit())
    registry = bus.get_object('org.a11y.atspi.Registry', '/org/a11y/atspi/registry',
                              introspect=False)
    api = dbus.Interface(registry, 'org.a11y.atspi.Registry')
    for name in ('StateChanged', 'ChildrenChanged', 'SelectionChanged', 'PropertyChange'):
        api.RegisterEvent('Object:' + name, dbus.Array([], signature='s'), owner, timeout=.7)
    # The parent owns the write end. EOF also handles SIGKILL of the daemon.
    GLib.io_add_watch(0, GLib.IO_HUP | GLib.IO_IN, lambda *_: loop.quit())
    loop.run()
    bus.close()


if __name__ == '__main__':
    try:
        listen()
    except Exception as exc:
        print(type(exc).__name__, file=sys.stderr)
        sys.exit(1)


class Watch:
    """Own the helper and its read source on the daemon's main context."""
    def __init__(self, target, owner, receive):
        import os
        import subprocess
        from gi.repository import GLib

        self.buffer = bytearray()
        self.receive = receive
        self.source = 0
        self.child = subprocess.Popen([sys.executable, __file__], stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            self.child.stdin.write(json.dumps([target, owner]).encode() + b'\n')
            self.child.stdin.flush()
            fd = self.child.stdout.fileno()
            os.set_blocking(fd, False)
            self.source = GLib.io_add_watch(fd, GLib.IO_IN | GLib.IO_HUP, self.read)
        except Exception:
            self.close()
            raise

    def read(self, fd, condition):
        import os
        try:
            data = os.read(fd, 65536)
            require(data)
            self.buffer.extend(data)
            require(len(self.buffer) <= 131072)
            while b'\n' in self.buffer:
                raw, _, self.buffer = self.buffer.partition(b'\n')
                self.receive(self, json.loads(raw))
            return True
        except (OSError, ValueError, Refused):
            pass
        self.source = 0
        self.close()
        return False

    def close(self):
        from gi.repository import GLib
        if self.source:
            GLib.source_remove(self.source)
            self.source = 0
        self.child.stdin.close()
        self.child.stdout.close()
        if self.child.poll() is None:
            self.child.kill()
        self.child.wait()
