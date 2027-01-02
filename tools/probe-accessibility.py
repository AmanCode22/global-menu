#!/usr/bin/env python3
"""Read-only focused-window AT-SPI probe; never emits private labels or paths."""
import argparse
from collections import Counter, deque
import json
import subprocess
import time

import dbus

ACC = 'org.a11y.atspi.Accessible'
ACTION = 'org.a11y.atspi.Action'
PROPS = 'org.freedesktop.DBus.Properties'
MENU_ROLES = {8, 33, 34, 35, 45}
CONTROL_ROLES = {43, 62, 63}
KNOWN = {'Zoom In', 'Zoom Out', 'Back', 'Home', 'New', 'Open', 'Save',
         'Save As', 'Print', 'Export', 'Close', 'Options'}
TIMEOUT = 0.35


def focused():
    window = json.loads(subprocess.check_output(
        ['niri', 'msg', '-j', 'focused-window'], timeout=2,
        stderr=subprocess.DEVNULL))
    return (window['id'], window.get('pid'), window['app_id'])


def scan(limit):
    before = focused()
    result = {'window_id': before[0], 'pid': before[1], 'exact_pid': False}
    if not before[1]:
        result['status'] = 'no_pid'
        return result
    session = dbus.SessionBus()
    obj = session.get_object('org.a11y.Bus', '/org/a11y/bus', introspect=False)
    enabled = dbus.Interface(obj, PROPS).Get('org.a11y.Status', 'IsEnabled',
                                             timeout=TIMEOUT)
    if not enabled:
        result['status'] = 'accessibility_disabled'
        return result
    address = dbus.Interface(obj, 'org.a11y.Bus').GetAddress(timeout=TIMEOUT)
    bus = dbus.bus.BusConnection(str(address))
    try:
        registry = dbus.Interface(bus.get_object(
            'org.a11y.atspi.Registry', '/org/a11y/atspi/accessible/root',
            introspect=False), ACC)
        daemon = dbus.Interface(bus.get_object(
            'org.freedesktop.DBus', '/org/freedesktop/DBus',
            introspect=False), 'org.freedesktop.DBus')
        roots = []
        for svc, path in registry.GetChildren(timeout=TIMEOUT):
            try:
                owner = daemon.GetConnectionUnixProcessID(str(svc), timeout=TIMEOUT)
                if int(owner) == before[1]:
                    roots.append((str(svc), str(path)))
            except dbus.DBusException:
                continue
        if len(roots) != 1:
            result['status'] = 'no_exact_pid' if not roots else 'ambiguous_root'
            return result
        result['exact_pid'] = True
        queue = deque(roots)
        seen, roles, commands = set(), Counter(), Counter()
        menu_count = named_count = errors = 0
        deadline = time.monotonic() + 8
        while queue and len(seen) < limit and time.monotonic() < deadline:
            ref = queue.popleft()
            if ref in seen or ref[0] != roots[0][0]:
                continue
            seen.add(ref)
            try:
                obj = bus.get_object(*ref, introspect=False)
                acc = dbus.Interface(obj, ACC)
                role = int(acc.GetRole(timeout=TIMEOUT))
                roles[role] += 1
                menu_count += role in MENU_ROLES
                if role in MENU_ROLES | CONTROL_ROLES:
                    try:
                        actions = dbus.Interface(obj, ACTION).GetActions(timeout=TIMEOUT)
                        named = any(str(a[0]).lower() in ('click', 'press', 'activate')
                                    for a in actions)
                        named_count += named
                        label = str(dbus.Interface(obj, PROPS).Get(
                            ACC, 'Name', timeout=TIMEOUT))
                        if label in KNOWN and named:
                            commands[label] += 1
                    except dbus.DBusException:
                        pass
                queue.extend((str(s), str(p))
                             for s, p in acc.GetChildren(timeout=TIMEOUT))
            except dbus.DBusException:
                errors += 1
        result.update(objects=len(seen), roles=dict(roles), menu_objects=menu_count,
                      named_action_objects=named_count, known_commands=dict(commands),
                      traversal_errors=errors, truncated=bool(queue))
        result['status'] = 'complete' if not queue and not errors else 'partial'
        if focused() != before:
            return {'status': 'focus_changed'}
        return result
    finally:
        bus.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--delay', type=float, default=4)
    parser.add_argument('--limit', type=int, default=500)
    args = parser.parse_args()
    if not 0 <= args.delay <= 30 or not 1 <= args.limit <= 1000:
        parser.error('delay must be 0–30 and limit 1–1000')
    print('Focus the test window. This probe does not invoke actions.', flush=True)
    time.sleep(args.delay)
    try:
        result = scan(args.limit)
    except (dbus.DBusException, OSError, ValueError, KeyError, TypeError,
            subprocess.SubprocessError):
        result = {'status': 'probe_unavailable'}
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
