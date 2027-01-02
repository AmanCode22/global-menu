#!/usr/bin/env python3
"""Read-only Fedora/niri check. Do not print titles, command lines or environment values."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import time


def probe(pid):
    base = Path('/proc') / str(int(pid))
    result = {}
    try:
        name = (base / 'comm').read_text().strip()
        result['satellite'] = name.startswith('xwayland-satell')
        # A satellite has its own address space. Inspect the real GTK process instead.
        if result['satellite']:
            return result
        env = dict(line.split(b'=', 1) for line in (base / 'environ').read_bytes().split(b'\0')
                   if line.startswith((b'GTK_MODULES=', b'UBUNTU_MENUPROXY=')))
        result['module_in_environment'] = b'appmenu-gtk-module-wayland' in env.get(b'GTK_MODULES', b'')
        result['menuproxy'] = {b'0':'disabled',b'1':'enabled',None:'absent'}.get(
            env.get(b'UBUNTU_MENUPROXY'), 'other')
        result['module_loaded'] = b'libappmenu-gtk-module-wayland.so' in (base / 'maps').read_bytes()
    except OSError:
        result['proc_unavailable'] = True
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pid', type=int, help='inspect a known GTK process instead of niri focus')
    args = parser.parse_args()
    info = {'profile_present': Path('/etc/profile.d/appmenu-gtk-module-wayland.sh').is_file()}
    pid = args.pid
    if not pid:
        print('Focus the test window within 4 seconds.', flush=True)
        time.sleep(4)
        try:
            win = json.loads(subprocess.check_output(['niri','msg','-j','focused-window'],
                                                      timeout=2, stderr=subprocess.DEVNULL))
            if win and win.get('pid'):
                pid = int(win['pid'])
                info['app'] = hashlib.sha256((win.get('app_id') or '').encode()).hexdigest()[:10]
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    if pid:
        info.update(probe(pid))
    else:
        info['focus_unavailable'] = True
    for setting in ('always-show-inner-menu','run-on-wayland'):
        try:
            raw = subprocess.check_output(['gsettings','get','org.appmenu.gtk-module.wayland',setting],
                                          stderr=subprocess.DEVNULL,timeout=2).strip()
            info[setting] = {b'true':True,b'false':False}.get(raw)
        except (OSError, subprocess.SubprocessError):
            info[setting] = 'unavailable'
    print(json.dumps(info, sort_keys=True))


if __name__ == '__main__':
    main()
