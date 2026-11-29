"""Track trusted CLI descendants across parent exit and POSIX session changes.

The private launch marker follows normal environment inheritance, including
detached children. This is lifecycle bookkeeping for cooperative local tools,
not containment of a program deliberately discarding its ownership environment.
"""

import json
import ctypes
import errno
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
    clock = getattr(time, 'CLOCK_BOOTTIME', time.CLOCK_MONOTONIC)
    owner = f'{int(time.clock_gettime(clock) * 1000):016x}' + uuid4().hex[:16]
    environment = dict(os.environ if environment is None else environment)
    inherited = environment.get(OWNER_VARIABLE, '').split(',')
    environment[OWNER_VARIABLE] = ','.join([value for value in inherited if value] + [owner])
    return owner, environment


def _process_listing():
    process = subprocess.Popen(['ps', '-axo', 'pid=,uid=,stat='],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        output, _ = process.communicate(timeout=1)
    except BaseException:
        process.kill()
        process.wait()
        raise
    if process.returncode:
        raise OSError('Cannot enumerate processes')
    return output, process.pid


def owned_processes(owner):
    return process_snapshot(owner)[0]


def process_snapshot(owner):
    if not re.fullmatch('[a-f0-9]{32}', owner):
        raise ValueError('Invalid process owner')
    prefix = f'{OWNER_VARIABLE}='.encode()
    marker = owner.encode()
    if sys.platform == 'darwin':
        detail = subprocess.run(['ps', 'eww', '-U', str(os.getuid()), '-o', 'pid=,stat=,command='],
                                capture_output=True, check=True, timeout=1)
        found = set()
        for line in detail.stdout.splitlines():
            if not any(value.startswith(prefix) and marker in value[len(prefix):].split(b',')
                       for value in line.split()):
                continue
            parts = line.split(None, 2)
            if len(parts) != 3 or not parts[0].isdigit():
                raise OSError('Cannot identify marked process')
            if not parts[1].startswith(b'Z'):
                found.add(int(parts[0]))
        if os.getpid() in found:
            raise OSError('Refusing to stop the cleanup owner')
        return found, True
    if sys.platform != 'linux':
        raise OSError('Unsupported process ownership inspection')
    # A process born before the marker was created cannot have inherited it.
    # Do not inspect unrelated older processes whose environments may be
    # protected (for example a same-user privilege-changing helper).
    birth_ms = int(owner[:16], 16)
    clock = getattr(time, 'CLOCK_BOOTTIME', time.CLOCK_MONOTONIC)
    if not 0 < birth_ms <= time.clock_gettime(clock) * 1000 + 1000:
        raise ValueError('Unverifiable process owner birth')
    earliest_tick = int(birth_ms * os.sysconf('SC_CLK_TCK') / 1000) - 1
    listing, inspector = _process_listing()
    found = set()
    complete = True
    for line in listing.splitlines():
        pid, uid, state = line.split()
        pid = int(pid)
        if pid == inspector or int(uid) != os.getuid() or state.startswith(b'Z'):
            continue
        try:
            stat = Path(f'/proc/{pid}/stat').read_bytes().rsplit(b')', 1)[1].split()
            if len(stat) < 20:
                raise OSError('Incomplete process start identity')
            if int(stat[19]) < earliest_tick:
                continue
            environment = Path(f'/proc/{pid}/environ').read_bytes().split(b'\0')
            matched = any(value.startswith(prefix) and marker in value[len(prefix):].split(b',')
                          for value in environment)
        except (FileNotFoundError, ProcessLookupError):
            complete = False
            continue
        if matched:
            if pid == os.getpid():
                raise OSError('Refusing to stop the cleanup owner')
            found.add(pid)
    return found, complete


def terminate_process_owner(owner, *, timeout=2):
    """Stop every marked process; observation failures never prove completion."""
    deadline = time.monotonic() + timeout
    empty_observations = 0
    try:
        while True:
            remaining, complete = process_snapshot(owner)
            empty_observations = empty_observations + 1 if not remaining and complete else 0
            if empty_observations >= 2:
                return True
            for pid in remaining:
                try:
                    _signal_owned_process(pid, owner)
                except ProcessLookupError:
                    pass
            if time.monotonic() >= deadline:
                return False
            time.sleep(.01)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def _darwin_identity(pid):
    library = ctypes.CDLL('libproc.dylib', use_errno=True)
    identity = (ctypes.c_uint64 * 7)()
    function = library.proc_pidinfo
    function.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    function.restype = ctypes.c_int
    if function(pid, 17, 0, ctypes.byref(identity), ctypes.sizeof(identity)) != ctypes.sizeof(identity):
        code = ctypes.get_errno()
        if code in {errno.ESRCH, errno.ENOENT}:
            raise ProcessLookupError(code, 'Process exited')
        raise OSError(code, 'Cannot verify process identity')
    return identity[2]


def _signal_owned_process(pid, owner):
    if sys.platform == 'linux':
        # Pin the process before revalidating ownership; PID replacement after
        # that validation cannot redirect the signal to a different process.
        descriptor = os.pidfd_open(pid)
        try:
            if pid in owned_processes(owner):
                signal.pidfd_send_signal(descriptor, signal.SIGKILL)
        finally:
            os.close(descriptor)
    elif sys.platform == 'darwin':
        identity = _darwin_identity(pid)
        if pid in owned_processes(owner) and _darwin_identity(pid) == identity:
            # Darwin exposes identity inspection but no unprivileged pidfd
            # signal equivalent. Retain its POSIX signal contract and recheck
            # the kernel unique ID immediately before signaling.
            os.kill(pid, signal.SIGKILL)
    else:
        raise OSError('Unsupported process signaling')


def cleanup_runtime():
    """Bind the exact interpreter and shared helper used by a Node transport."""
    from harness.record_io import file_sha256

    return {'python': sys.executable, 'source': str(Path(__file__).resolve()),
            'sha256': file_sha256(Path(__file__))}


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Expected one process owner')
    print(json.dumps({'complete': terminate_process_owner(sys.argv[1])}))
