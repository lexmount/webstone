"""Local ownership survives reparenting without touching another invocation."""

import subprocess
import sys
import time

import pytest

from harness.process_ownership import owned_environment, owned_processes, terminate_process_owner


@pytest.mark.parametrize('value', ['11111111-1111-4111-8111-111111111111', 'invalid', None])
def test_boot_identity_requires_a_readable_canonical_uuid(monkeypatch, value):
    from pathlib import Path

    from harness import process_ownership

    monkeypatch.setattr(process_ownership.sys, 'platform', 'linux')

    def read(*_args, **_kwargs):
        if value is None:
            raise PermissionError('boot identity unavailable')
        return value + '\n'

    monkeypatch.setattr(Path, 'read_text', read)
    assert process_ownership.boot_identity() == (value if value and value != 'invalid' else None)


@pytest.mark.parametrize('environment', [[], [b'WEBSTONE_PROCESS_OWNER=marked']])
def test_darwin_distinguishes_empty_environment_from_unreadable_process(monkeypatch, environment):
    import ctypes
    from types import SimpleNamespace

    from harness import process_ownership

    payload = ((1).to_bytes(4, sys.byteorder, signed=True) + b'/worker\0\0/worker\0'
               + b'\0'.join(environment) + b'\0')

    def sysctl(_query, _length, data, size, *_args):
        ctypes.memmove(data, payload, len(payload))
        size._obj.value = len(payload)
        return 0

    monkeypatch.setattr(ctypes, 'CDLL', lambda *_args, **_kwargs: SimpleNamespace(sysctl=sysctl))
    assert process_ownership._darwin_environment(27) == environment


@pytest.mark.skipif(sys.platform not in {'linux', 'darwin'}, reason='POSIX CLI ownership')
@pytest.mark.parametrize('depth', [1, 2])
def test_detached_orphans_keep_ownership_after_all_ancestors_exit(tmp_path, depth):
    worker = tmp_path / 'worker.py'
    worker.write_text('''import os, subprocess, sys, time
from pathlib import Path
depth = int(sys.argv[1])
if depth:
    subprocess.Popen([sys.executable, __file__, str(depth-1)], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
else:
    Path(__file__).with_suffix('.pid').write_text(str(os.getpid()), encoding='utf-8')
    time.sleep(30)
''', encoding='utf-8')
    owner, environment = owned_environment()
    unrelated = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(30)'])
    leader = subprocess.Popen([sys.executable, str(worker), str(depth)], env=environment)
    try:
        leader.wait(timeout=5)
        deadline = time.monotonic() + 5
        while not worker.with_suffix('.pid').is_file():
            assert time.monotonic() < deadline
            time.sleep(.01)
        pid = int(worker.with_suffix('.pid').read_text(encoding='utf-8'))
        assert pid in owned_processes(owner)
        assert terminate_process_owner(owner)
        assert not owned_processes(owner)
        assert unrelated.poll() is None
    finally:
        terminate_process_owner(owner)
        unrelated.kill()
        unrelated.wait(timeout=5)


def test_unobservable_processes_are_not_reported_as_complete(monkeypatch):
    monkeypatch.setattr('harness.process_ownership.subprocess.run',
                        lambda *a, **kw: (_ for _ in ()).throw(PermissionError()))
    assert not terminate_process_owner('a' * 32)


def test_nested_launch_retains_both_owners():
    from harness.process_ownership import OWNER_VARIABLE
    outer, outer_environment = owned_environment({})
    inner, inner_environment = owned_environment(outer_environment)
    assert inner_environment[OWNER_VARIABLE].split(',') == [outer, inner]


@pytest.mark.parametrize('older', [False, True])
def test_linux_ignores_only_proven_older_unreadable_processes(monkeypatch, older):
    import os
    from pathlib import Path

    monkeypatch.setattr('harness.process_ownership.sys.platform', 'linux')
    owner, _ = owned_environment({})
    monkeypatch.setattr('harness.process_ownership._process_listing', lambda **kw:
                        (f'27 {os.getuid()} S\n'.encode(), 99))
    def read_bytes(path):
        if path.name == 'stat':
            start = '0' if older else str(10**18)
            return b'27 (worker) ' + ('S ' + '0 '*18 + start).encode()
        raise PermissionError('Synthetic protected environment')
    monkeypatch.setattr(Path, 'read_bytes', read_bytes)
    assert terminate_process_owner(owner) is older


@pytest.mark.parametrize('replacement', [False, True])
def test_linux_signals_only_a_pinned_revalidated_owner(monkeypatch, replacement):
    import os
    import signal
    monkeypatch.setattr('harness.process_ownership.sys.platform', 'linux')
    populations = iter([{27}, set(), set()])
    monkeypatch.setattr('harness.process_ownership.process_snapshot', lambda _, **kw: (next(populations), True))
    monkeypatch.setattr('harness.process_ownership._linux_owned_pid', lambda *a: not replacement)
    monkeypatch.setattr(os, 'pidfd_open', lambda pid: 73, raising=False)
    signals, closed = [], []
    monkeypatch.setattr(signal, 'pidfd_send_signal', lambda fd, sig: signals.append((fd, sig)), raising=False)
    monkeypatch.setattr(os, 'close', closed.append)
    monkeypatch.setattr(os, 'kill', lambda *a: pytest.fail('Unpinned PID signal'))
    assert terminate_process_owner('owner')
    assert signals == ([] if replacement else [(73, signal.SIGKILL)])
    assert closed == [73]


def test_darwin_signals_the_captured_identity_instead_of_a_reused_pid(monkeypatch):
    import ctypes
    import errno
    import os
    from types import SimpleNamespace
    monkeypatch.setattr('harness.process_ownership.sys.platform', 'darwin')
    populations = iter([{27}, set(), set()])
    monkeypatch.setattr('harness.process_ownership.process_snapshot', lambda _, **kw: (next(populations), True))
    token = (ctypes.c_uint32*8)();token[5]=27;token[7]=11
    monkeypatch.setattr('harness.process_ownership._darwin_token', lambda _: token)
    monkeypatch.setattr('harness.process_ownership._darwin_environment', lambda _: [b'WEBSTONE_PROCESS_OWNER=owner'])
    received = []
    class Signal:
        def __call__(self, pointer, number):
            received.append((pointer._obj[5],pointer._obj[7]))
            return errno.ESRCH
    monkeypatch.setattr(ctypes, 'CDLL', lambda *a,**kw: SimpleNamespace(proc_signal_with_audittoken=Signal()))
    monkeypatch.setattr(os, 'kill', lambda *a: pytest.fail('Replaced process was signaled'))
    assert terminate_process_owner('owner')
    assert received==[(27,11)]


@pytest.mark.skipif(sys.platform!='darwin',reason='Darwin process visibility')
def test_hidden_platform_environment_never_proves_cleanup_complete(monkeypatch):
    from harness import process_ownership as ownership
    owner, environment = owned_environment()
    process = subprocess.Popen([sys.executable,'-c','import time;time.sleep(10)'],env=environment,start_new_session=True)
    original = ownership._darwin_environment
    monkeypatch.setattr(ownership, '_darwin_environment', lambda pid: None if pid==process.pid else original(pid))
    try:
        assert not terminate_process_owner(owner,timeout=.1)
        assert process.poll() is None
    finally:
        process.kill();process.wait(timeout=5)


@pytest.mark.skipif(sys.platform!='darwin',reason='Darwin atomic identity signal')
def test_real_darwin_signal_rejects_a_stale_identity_then_stops_the_owner(monkeypatch):
    from harness import process_ownership as ownership
    owner, environment = owned_environment()
    process = subprocess.Popen([sys.executable,'-c','import time;time.sleep(10)'],env=environment,start_new_session=True)
    original = ownership._darwin_token
    def stale(pid):
        token = original(pid)
        token[7] += 1
        return token
    try:
        monkeypatch.setattr(ownership, '_darwin_token', stale)
        assert not terminate_process_owner(owner,timeout=.1)
        assert process.poll() is None
        monkeypatch.setattr(ownership, '_darwin_token', original)
        assert terminate_process_owner(owner)
        assert process.wait(timeout=2)<0
    finally:
        if process.poll() is None:process.kill()
        process.wait(timeout=5)


def test_linux_rescans_a_parent_that_forks_and_disappears_after_enumeration(monkeypatch):
    import os
    import signal
    from pathlib import Path
    from harness.process_ownership import OWNER_VARIABLE

    monkeypatch.setattr('harness.process_ownership.sys.platform', 'linux')
    owner, _ = owned_environment({})
    populations = iter([27, 28, None, None])
    def listing(**kwargs):
        pid = next(populations)
        return (f'{pid} {os.getuid()} S\n'.encode() if pid else b'', 99)
    monkeypatch.setattr('harness.process_ownership._process_listing', listing)
    def read_bytes(path):
        if path.parent.name == '27':
            raise FileNotFoundError('Parent exited after spawning child 28')
        if path.name == 'stat':
            return b'28 (worker) ' + ('S '+'0 '*18+str(10**18)).encode()
        return f'{OWNER_VARIABLE}={owner}\0'.encode()
    monkeypatch.setattr(Path, 'read_bytes', read_bytes)
    monkeypatch.setattr(os, 'pidfd_open', lambda pid: pid, raising=False)
    signaled = []
    monkeypatch.setattr(signal, 'pidfd_send_signal', lambda fd, sig: signaled.append(fd), raising=False)
    monkeypatch.setattr(os, 'close', lambda _: None)
    assert terminate_process_owner(owner)
    assert signaled == [28]


def test_cleanup_does_not_start_a_signal_after_its_budget(monkeypatch):
    from harness import process_ownership as ownership
    clock = [0.0]
    monkeypatch.setattr(ownership.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(ownership, 'process_snapshot', lambda _, **kw: ({27,28}, True))
    calls = []
    def signal_process(pid, owner, *, deadline):
        calls.append(pid)
        clock[0] = deadline
    monkeypatch.setattr(ownership, '_signal_owned_process', signal_process)
    assert not terminate_process_owner('owner', timeout=.1)
    assert len(calls)==1


def test_unreadable_foreign_process_does_not_prevent_stopping_verified_children(monkeypatch):
    import os
    import signal
    from harness import process_ownership as ownership
    monkeypatch.setattr(ownership.sys, 'platform', 'linux')
    owner, _ = owned_environment({})
    signaled = []
    def listing(**kwargs):
        pids = [28] if signaled else [27, 28]
        return ''.join(f'{pid} {os.getuid()} S\n' for pid in pids).encode(), 99
    def matches(pid, *args, **kwargs):
        if pid == 28:
            raise PermissionError('Unrelated protected process')
        return True
    monkeypatch.setattr(ownership, '_process_listing', listing)
    monkeypatch.setattr(ownership, '_linux_owned_pid', matches)
    monkeypatch.setattr(os, 'pidfd_open', lambda pid: pid, raising=False)
    monkeypatch.setattr(signal, 'pidfd_send_signal', lambda fd, sig: signaled.append(fd), raising=False)
    monkeypatch.setattr(os, 'close', lambda fd: None)
    monkeypatch.setattr(os, 'kill', lambda *args: pytest.fail('Unpinned signal'))
    assert not terminate_process_owner(owner, timeout=.05)
    assert signaled == [27]


def test_signal_time_disappearance_does_not_skip_remaining_children(monkeypatch):
    import os
    import signal
    from harness import process_ownership as ownership
    monkeypatch.setattr(ownership.sys, 'platform', 'linux')
    populations = iter([{27, 28}, set(), set()])
    monkeypatch.setattr(ownership, 'process_snapshot', lambda _, **kw: (next(populations), True))
    def matches(pid, *args, **kwargs):
        if pid == 27:
            raise FileNotFoundError('Process exited during revalidation')
        return True
    monkeypatch.setattr(ownership, '_linux_owned_pid', matches)
    monkeypatch.setattr(os, 'pidfd_open', lambda pid: pid, raising=False)
    signaled, closed = [], []
    monkeypatch.setattr(signal, 'pidfd_send_signal', lambda fd, sig: signaled.append(fd), raising=False)
    monkeypatch.setattr(os, 'close', closed.append)
    monkeypatch.setattr(os, 'kill', lambda *args: pytest.fail('Unpinned signal'))
    assert terminate_process_owner('owner')
    assert signaled == [28]
    assert sorted(closed) == [27, 28]


def test_transient_listing_timeout_requires_two_new_empty_snapshots(monkeypatch):
    from harness import process_ownership as ownership

    calls = []

    def snapshot(owner, *, deadline):
        calls.append(deadline)
        if len(calls) == 2:
            raise subprocess.TimeoutExpired('ps', 1)
        return set(), True

    monkeypatch.setattr(ownership, 'process_snapshot', snapshot)
    assert terminate_process_owner('owner')
    assert len(calls) == 4
    assert len(set(calls)) == 1


@pytest.mark.parametrize('failure', ['timeout', 'incomplete', 'survivor', 'denied'])
def test_cleanup_stays_unconfirmed_on_observation_failure(monkeypatch, failure):
    from types import SimpleNamespace

    from harness import process_ownership as ownership

    def snapshot(owner, *, deadline):
        if failure == 'timeout':
            raise subprocess.TimeoutExpired('ps', 1)
        if failure == 'denied':
            raise PermissionError('private details')
        return ({27}, True) if failure == 'survivor' else (set(), False)

    monkeypatch.setattr(ownership, 'process_snapshot', snapshot)
    monkeypatch.setattr(ownership, '_signal_owned_process', lambda *args, **kw: None)
    clock = [0.0]
    monkeypatch.setattr(ownership.time, 'monotonic', lambda: clock[0])
    def advance(delay):
        clock[0] += delay

    monkeypatch.setattr(ownership.time, 'sleep', advance)
    process = SimpleNamespace(_webstone_owner='owner')
    assert not ownership.terminate_owned_process_tree(process)
    assert clock[0] <= 2
    assert process._webstone_cleanup_failure == {
        'timeout': 'process listing timed out',
        'incomplete': 'incomplete process snapshot',
        'survivor': 'owned processes still observed',
        'denied': 'inspection failed (PermissionError)',
    }[failure]
