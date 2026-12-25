"""Supervise pure-data requests without touching dbus-python or GLib."""
import json
import os
import select
import subprocess
import sys
import time

from compatibility import Refused, require


class WorkerError(Exception):
    def __init__(self, result):
        self.details = result


def unpack(node):
    if '_state' in node:
        node['_state'] = set(node['_state'])
    return node


def run(request, current, guard=None):
    payload = json.dumps(request, default=list).encode() + b'\n'
    deadline = time.monotonic() + (16 if guard else 6)
    script = os.path.join(os.path.dirname(__file__), 'bus_worker.py')
    require(current(), 'Cancelled')
    with subprocess.Popen([sys.executable, '-X', 'faulthandler', script],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        try:
            # A large snapshot can fill a pipe while the interpreter starts.
            # Keep cancellation and the deadline active during the write too.
            fd = child.stdin.fileno()
            os.set_blocking(fd, False)
            remaining = memoryview(payload)
            while remaining:
                require(current(), 'Cancelled')
                if time.monotonic() >= deadline:
                    raise TimeoutError
                if select.select([], [fd], [], .05)[1]:
                    remaining = remaining[os.write(fd, remaining):]
            os.set_blocking(fd, True)
            buffer = bytearray()
            while True:
                require(current(), 'Cancelled')
                if time.monotonic() >= deadline:
                    raise TimeoutError
                if not select.select([child.stdout], [], [], .05)[0]:
                    continue
                chunk = os.read(child.stdout.fileno(), 65536)
                if not chunk:
                    raise ChildProcessError(child.wait(timeout=1))
                buffer.extend(chunk)
                if not buffer.endswith(b'\n'):
                    continue
                if buffer == b'guard\n' and guard:
                    buffer.clear()
                    guard()
                    child.stdin.write(b'ok\n')
                    child.stdin.flush()
                    continue
                result = json.loads(buffer, object_hook=unpack)
                code = child.wait(timeout=1)
                if code:
                    raise ChildProcessError(code)
                if 'refused' in result:
                    raise Refused(result['refused'])
                if 'error' in result:
                    raise WorkerError(result)
                return result
        finally:
            if child.poll() is None:
                child.kill()
