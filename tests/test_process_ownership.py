"""Local ownership survives reparenting without touching another invocation."""

import subprocess
import sys
import time

import pytest

from harness.process_ownership import owned_environment, owned_processes, terminate_process_owner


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

    owner, _ = owned_environment({})
    monkeypatch.setattr('harness.process_ownership.sys.platform', 'linux')
    monkeypatch.setattr('harness.process_ownership._process_listing', lambda:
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
    populations = iter([{27}, set() if replacement else {27}, set(), set()])
    monkeypatch.setattr('harness.process_ownership.process_snapshot', lambda _: (next(populations), True))
    monkeypatch.setattr(os, 'pidfd_open', lambda pid: 73, raising=False)
    signals, closed = [], []
    monkeypatch.setattr(signal, 'pidfd_send_signal', lambda fd, sig: signals.append((fd, sig)), raising=False)
    monkeypatch.setattr(os, 'close', closed.append)
    monkeypatch.setattr(os, 'kill', lambda *a: pytest.fail('Unpinned PID signal'))
    assert terminate_process_owner('owner')
    assert signals == ([] if replacement else [(73, signal.SIGKILL)])
    assert closed == [73]


def test_darwin_rejects_a_replaced_process_identity(monkeypatch):
    import os
    monkeypatch.setattr('harness.process_ownership.sys.platform', 'darwin')
    populations, identities = iter([{27}, {27}, set(), set()]), iter([1, 2])
    monkeypatch.setattr('harness.process_ownership.process_snapshot', lambda _: (next(populations), True))
    monkeypatch.setattr('harness.process_ownership._darwin_identity', lambda _: next(identities))
    monkeypatch.setattr(os, 'kill', lambda *a: pytest.fail('Replaced process was signaled'))
    assert terminate_process_owner('owner')


def test_linux_rescans_a_parent_that_forks_and_disappears_after_enumeration(monkeypatch):
    import os
    import signal
    from pathlib import Path
    from harness.process_ownership import OWNER_VARIABLE

    owner, _ = owned_environment({})
    monkeypatch.setattr('harness.process_ownership.sys.platform', 'linux')
    populations = iter([27, 28, 28, None, None])
    def listing():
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
