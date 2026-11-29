"""Track trusted CLI descendants across parent exit and POSIX session changes.

The private launch marker follows normal environment inheritance, including
detached children. This is lifecycle bookkeeping for cooperative local tools,
not containment of a program deliberately discarding its ownership environment.
"""

import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
from uuid import uuid4


OWNER_VARIABLE = 'WEBSTONE_PROCESS_OWNER'


def owned_environment(environment=None):
    owner = uuid4().hex
    return owner, {**(os.environ if environment is None else environment), OWNER_VARIABLE: owner}


def owned_processes(owner):
    if not re.fullmatch('[a-f0-9]{32}', owner):
        raise ValueError('Invalid process owner')
    marker = f'{OWNER_VARIABLE}={owner}'.encode()
    if sys.platform == 'darwin':
        detail = subprocess.run(['ps', 'eww', '-U', str(os.getuid()), '-o', 'pid=,stat=,command='],
                                capture_output=True, check=True, timeout=1)
        found = set()
        for line in detail.stdout.splitlines():
            if marker not in line.split():
                continue
            parts = line.split(None, 2)
            if len(parts) != 3 or not parts[0].isdigit():
                raise OSError('Cannot identify marked process')
            if not parts[1].startswith(b'Z'):
                found.add(int(parts[0]))
        if os.getpid() in found:
            raise OSError('Refusing to stop the cleanup owner')
        return found
    if sys.platform != 'linux':
        raise OSError('Unsupported process ownership inspection')
    listing = subprocess.run(['ps', '-axo', 'pid=,uid=,stat='],
                             capture_output=True, check=True, timeout=1)
    found = set()
    for line in listing.stdout.splitlines():
        pid, uid, state = line.split()
        pid = int(pid)
        if int(uid) != os.getuid() or state.startswith(b'Z'):
            continue
        try:
            environment = Path(f'/proc/{pid}/environ').read_bytes().split(b'\0')
            matched = marker in environment
        except (FileNotFoundError, ProcessLookupError):
            continue
        if matched:
            if pid == os.getpid():
                raise OSError('Refusing to stop the cleanup owner')
            found.add(pid)
    return found


def terminate_process_owner(owner, *, timeout=2):
    """Stop every marked process; observation failures never prove completion."""
    deadline = time.monotonic() + timeout
    try:
        while True:
            remaining = owned_processes(owner)
            if not remaining:
                return True
            for pid in remaining:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            if time.monotonic() >= deadline:
                return False
            time.sleep(.01)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def cleanup_runtime():
    """Bind the exact interpreter and shared helper used by a Node transport."""
    from harness.record_io import file_sha256

    return {'python': sys.executable, 'source': str(Path(__file__).resolve()),
            'sha256': file_sha256(Path(__file__))}


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Expected one process owner')
    print(json.dumps({'complete': terminate_process_owner(sys.argv[1])}))
