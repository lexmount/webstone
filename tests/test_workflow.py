"""Unattended execution, durable resume and recovery without an agent runtime."""

import json
import os
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness import workflow


@pytest.mark.parametrize('directory', [False, True])
@pytest.mark.parametrize('as_input', [False, True])
def test_checkpoint_identity_rejects_empty_file_directory_swap(
    tmp_path, monkeypatch, directory, as_input,
):
    output = tmp_path / 'run'
    output.mkdir()
    artifact = output / 'artifact'

    def create():
        artifact.mkdir() if directory else artifact.touch()

    if as_input:
        create()
    calls = []

    def command(_argv, **_kwargs):
        calls.append('run')
        if as_input:
            save(output / 'calls.json', {})
        else:
            create()
        return 0

    profile = plan(tmp_path, stages=[{
        'id': 'collect', 'command': 'run', 'args': [],
        'inputs': ['artifact'] if as_input else [],
        'outputs': ['calls.json'] if as_input else ['artifact'], 'timeout_seconds': 10,
    }])
    monkeypatch.setattr(workflow, 'run_command', command)
    initial = workflow.execute(profile, output)
    artifact.rmdir() if directory else artifact.unlink()
    artifact.touch() if directory else artifact.mkdir()
    with pytest.raises(ValueError, match='artifacts changed'):
        workflow.execute(profile, output)
    assert initial['schema'] == 'webstone_workflow_state/2'
    assert calls == ['run']


def test_legacy_workflow_journal_keeps_its_original_digest_contract(tmp_path, monkeypatch):
    import hashlib

    from harness.record_io import file_sha256

    output = tmp_path / 'run'
    output.mkdir()
    (output / 'artifact').mkdir()
    profile = plan(tmp_path, stages=[{
        'id': 'collect', 'command': 'run', 'args': [], 'inputs': [],
        'outputs': ['artifact'], 'timeout_seconds': 10,
    }])
    original = {'schema': 'webstone_workflow_state/1', 'profile_sha256': file_sha256(profile),
                'stages': {'collect': {'status': 'complete', 'inputs': {},
                                      'outputs': {'artifact': hashlib.sha256(b'').hexdigest()},
                                      'invocations': 1}}}
    save(output / 'workflow-state.json', original)
    (output / 'workflow-profile.json').write_bytes(profile.read_bytes())
    monkeypatch.setattr(workflow, 'run_command',
                        lambda *_args, **_kwargs: pytest.fail('legacy collection replayed'))
    resumed = workflow.execute(profile, output)
    assert resumed['schema'] == original['schema']
    assert resumed['stages'] == original['stages']


def test_forked_worker_cannot_retain_the_supervisors_workflow_lock(tmp_path):
    import multiprocessing

    context = multiprocessing.get_context('fork')
    ready = context.Event()

    def hold():
        ready.set()
        time.sleep(30)

    worker = context.Process(target=hold)
    lock = tmp_path / 'workflow.lock'
    try:
        with workflow.exclusive(lock):
            worker.start()
            assert ready.wait(10)
        assert worker.is_alive()
        with workflow.exclusive(lock):
            assert worker.is_alive()
    finally:
        if worker.pid is not None:
            worker.terminate()
            worker.join(timeout=3)
            if worker.is_alive():
                worker.kill()
                worker.join(timeout=3)


def test_cdp_verification_sigkill_releases_recovery_lock_and_resumes(tmp_path, monkeypatch):
    import psutil

    from harness.environments.browser import BROWSERS
    from harness.process_ownership import owned_environment, terminate_process_owner
    from harness.trajectory_replay import catalog_runner, playwright_tool

    monkeypatch.setattr('harness.runtime_env.repository_env', lambda: {})
    profile = save(tmp_path / 'recovery.json', {
        'schema': 'webstone_runtime_recovery/1', 'restart': [sys.executable, '-c', 'pass'],
        'health_url': 'http://unused.test', 'timeout_seconds': 30, 'max_recoveries': 2,
    })
    journal = tmp_path / 'recovery-state.json'
    pid_file = tmp_path / 'cdp.pid'
    script = tmp_path / 'cdp-parent.py'
    script.write_text(f'''import os,time
from pathlib import Path
from harness import workflow,runtime_env
from harness.environments.browser import BROWSERS
from harness.trajectory_replay import catalog_runner,playwright_tool
runtime_env.repository_env = lambda: {{}}
class HungTool:
    def __init__(self,*args,**kwargs):
        Path({str(pid_file)!r}).write_text(str(os.getpid()),encoding='utf-8')
        time.sleep(30)
playwright_tool.PlaywrightReplayTool = HungTool
recovery = workflow.RuntimeRecovery(Path({str(profile)!r}), Path({str(journal)!r}))
recovery._ready = lambda remaining: True
catalog_runner._recover_hosted_runtime(recovery,BROWSERS.get('kitesurf'),'ws://unused.test',{{}})
''', encoding='utf-8')
    owner, environment = owned_environment({
        **os.environ, 'PYTHONPATH': str(Path(workflow.__file__).parents[1]),
    })
    supervisor = subprocess.Popen([sys.executable, str(script)], env=environment)

    class ReadyTool:
        runtime_metadata = {'product': 'synthetic/1.0'}

        def __init__(self, *_args, **_kwargs):
            pass

        def close(self):
            pass

    try:
        deadline = time.monotonic() + 10
        while not pid_file.exists() or not pid_file.read_text(encoding='utf-8').strip():
            assert supervisor.poll() is None
            assert time.monotonic() < deadline
            time.sleep(.01)
        worker = psutil.Process(int(pid_file.read_text(encoding='utf-8')))
        with pytest.raises(RuntimeError, match='Another process'):
            with workflow.exclusive(journal.with_suffix('.lock')):
                pass
        supervisor.kill()
        supervisor.wait(timeout=3)
        recovery = workflow.RuntimeRecovery(profile, journal)
        monkeypatch.setattr(recovery, '_ready', lambda _remaining: True)
        monkeypatch.setattr(playwright_tool, 'PlaywrightReplayTool', ReadyTool)
        metadata = catalog_runner._recover_hosted_runtime(
            recovery, BROWSERS.get('kitesurf'), 'ws://unused.test', {},
        )
        assert metadata == ReadyTool.runtime_metadata
        state = json.loads(journal.read_text(encoding='utf-8'))
        assert state['status'] == 'ready' and state['recoveries'] == 2
        try:
            assert not worker.is_running() or worker.status() == psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            pass
    finally:
        if supervisor.poll() is None:
            supervisor.kill()
            supervisor.wait(timeout=3)
        terminate_process_owner(owner)


def test_atomic_journal_syncs_directory_after_installing_new_state(tmp_path, monkeypatch):
    import stat

    journal = tmp_path / 'state.json'
    calls = []
    original = os.fsync

    def sync(descriptor):
        directory = stat.S_ISDIR(os.fstat(descriptor).st_mode)
        calls.append('directory' if directory else 'file')
        if directory:
            assert json.loads(journal.read_text(encoding='utf-8')) == {'status': 'complete'}
        original(descriptor)

    monkeypatch.setattr(os, 'fsync', sync)
    workflow.atomic_json(journal, {'status': 'complete'})
    assert calls == ['file', 'directory']


@pytest.mark.parametrize('boot', ['different', 'same', 'unknown'])
def test_resume_after_reboot_requires_positive_boot_change(tmp_path, monkeypatch, boot):
    original_boot = '11111111-1111-4111-8111-111111111111'
    new_boot = '22222222-2222-4222-8222-222222222222'
    profile = plan(tmp_path)
    output = tmp_path / 'run'
    monkeypatch.setattr(workflow, 'boot_identity', lambda: original_boot)
    monkeypatch.setattr(workflow, 'run_command',
                        lambda *_args, **_kwargs: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        workflow.execute(profile, output)
    monkeypatch.setattr(workflow, 'boot_identity', lambda: {
        'different': new_boot, 'same': original_boot, 'unknown': None,
    }[boot])
    cleaned = []
    monkeypatch.setattr(workflow, 'terminate_process_owner',
                        lambda owner: cleaned.append(owner) or False)

    def command(argv, *, cwd, **_kwargs):
        save(cwd / ('calls.json' if argv[4] == 'run' else 'report.json'), {})
        return 0

    monkeypatch.setattr(workflow, 'run_command', command)
    if boot == 'different':
        assert workflow.execute(profile, output)['status'] == 'complete'
        assert cleaned == []
    else:
        with pytest.raises(RuntimeError, match='ownership could not be cleaned up'):
            workflow.execute(profile, output)
        assert len(cleaned) == 1


@pytest.mark.parametrize('field', ['inputs', 'outputs'])
def test_stage_cannot_touch_a_future_stage_log(tmp_path, monkeypatch, field):
    profile = plan(tmp_path)
    value = json.loads(profile.read_text(encoding='utf-8'))
    value['stages'][0][field] = ['report.log']
    save(profile, value)
    monkeypatch.setattr(workflow, 'run_command',
                        lambda *_args, **_kwargs: pytest.fail('must reject before dispatch'))
    with pytest.raises(ValueError, match='generated workflow log'):
        workflow.execute(profile, tmp_path / 'run')


def test_owned_stdout_log_can_be_consumed_by_a_later_stage(tmp_path, monkeypatch):
    profile = plan(tmp_path)
    value = json.loads(profile.read_text(encoding='utf-8'))
    value['stages'][0]['outputs'] = ['collect.log']
    value['stages'][1]['inputs'] = ['collect.log']
    save(profile, value)

    def command(argv, *, cwd, log, **_kwargs):
        log.write_text('collected output', encoding='utf-8')
        if argv[4] == 'report':
            save(cwd / 'report.json', {'complete': True})
        return 0

    monkeypatch.setattr(workflow, 'run_command', command)
    assert workflow.execute(profile, tmp_path / 'run')['status'] == 'complete'


@pytest.mark.parametrize(('first_inputs', 'first_outputs', 'later_outputs'), [
    (['calls.json'], ['calls.json'], ['report.json']),
    (['calls'], ['calls/report'], ['report.json']),
    (['calls/results.json'], ['calls'], ['report.json']),
    ([], ['calls.json'], ['calls.json']),
    ([], ['calls'], ['calls/report']),
    ([], ['calls/results.json'], ['calls']),
    (['seed.json'], ['calls.json'], ['seed.json']),
])
def test_workflow_rejects_writes_over_checkpointed_artifacts_before_calls(
    tmp_path, monkeypatch, first_inputs, first_outputs, later_outputs,
):
    profile = plan(tmp_path)
    value = json.loads(profile.read_text(encoding='utf-8'))
    value['stages'][0].update(inputs=first_inputs, outputs=first_outputs)
    value['stages'][1]['inputs'] = []
    value['stages'][1]['outputs'] = later_outputs
    save(profile, value)
    monkeypatch.setattr(workflow, 'run_command',
                        lambda *_args, **_kwargs: pytest.fail('overlapping plan dispatched'))
    with pytest.raises(ValueError, match='overlap immutable'):
        workflow.execute(profile, tmp_path / 'run')


@pytest.mark.parametrize('artifact', ['workflow-state.json', 'workflow-state.json.tmp',
                                    'workflow-profile.json', '.workflow.lock'])
@pytest.mark.parametrize('field', ['inputs', 'outputs'])
def test_workflow_control_files_are_not_stage_artifacts(tmp_path, artifact, field):
    stage = {'id': 'collect', 'command': 'run', 'args': [], 'inputs': [],
             'outputs': ['calls.json'], 'timeout_seconds': 10}
    stage[field] = [artifact]
    with pytest.raises(ValueError, match='artifact lists'):
        workflow.execute(plan(tmp_path, stages=[stage]), tmp_path / 'run')


def test_nonzero_exit_cleans_detached_descendants(tmp_path):
    marker = tmp_path / 'late-write'
    child = f"import time; from pathlib import Path; time.sleep(1); Path({str(marker)!r}).touch()"
    parent = ('import subprocess,sys; '
              f'subprocess.Popen([sys.executable,"-c",{child!r}],start_new_session=True); '
              'sys.exit(23)')
    assert workflow.run_command([sys.executable, '-c', parent], timeout=10,
                                log=tmp_path / 'command.log', cwd=tmp_path) == 23
    time.sleep(1.1)
    assert not marker.exists()


@pytest.mark.parametrize('failure', ['timeout', 'interrupt', 'interrupt-with-cleanup-error'])
def test_command_cleanup_preserves_triggering_exception(tmp_path, monkeypatch, failure):
    original_wait = subprocess.Popen.wait
    processes = []
    waits = 0

    def wait(process, timeout=None):
        nonlocal waits
        if process not in processes:
            processes.append(process)
        waits += 1
        if failure != 'timeout' and waits == 1:
            raise KeyboardInterrupt('operator interrupted the command')
        if failure == 'interrupt-with-cleanup-error' and waits in {2, 3}:
            raise subprocess.TimeoutExpired(process.args, timeout)
        return original_wait(process, timeout)

    monkeypatch.setattr(subprocess.Popen, 'wait', wait)
    monkeypatch.setattr(workflow, 'terminate_process_owner', lambda _owner: False)
    expected = subprocess.TimeoutExpired if failure == 'timeout' else KeyboardInterrupt
    try:
        with pytest.raises(expected) as raised:
            workflow.run_command([sys.executable, '-c', 'import time;time.sleep(30)'],
                                 timeout=.05, log=tmp_path / 'command.log', cwd=tmp_path)
        assert any('could not be cleaned up' in note for note in raised.value.__notes__)
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            original_wait(process, timeout=3)


@pytest.mark.parametrize('mutation', ['initial-input', 'current-input', 'earlier-output', 'none'])
def test_stage_revalidates_inputs_and_prior_outputs_before_completion(
    tmp_path, monkeypatch, mutation,
):
    output = tmp_path / 'run'
    output.mkdir()
    save(output / 'seed.json', {'source': 'original'})
    stages = [
        {'id': 'collect', 'command': 'run', 'args': [], 'inputs': ['seed.json'],
         'outputs': ['calls.json', 'reference.json'], 'timeout_seconds': 10},
        {'id': 'score', 'command': 'score', 'args': [], 'inputs': ['calls.json'],
         'outputs': ['report.json'], 'timeout_seconds': 10},
        {'id': 'report', 'command': 'report', 'args': [], 'inputs': ['report.json'],
         'outputs': ['final.json'], 'timeout_seconds': 10},
    ]
    invoked = []

    def command(argv, *, cwd, **_kwargs):
        invoked.append(argv[4])
        if argv[4] == 'run':
            save(cwd / 'calls.json', {'score': 0})
            save(cwd / 'reference.json', {'source': 'original'})
            if mutation == 'initial-input':
                save(cwd / 'seed.json', {'source': 'changed'})
        elif argv[4] == 'score':
            if mutation == 'current-input':
                save(cwd / 'calls.json', {'score': 1})
            if mutation == 'earlier-output':
                save(cwd / 'reference.json', {'source': 'changed'})
            save(cwd / 'report.json', {'rendered': True})
        else:
            save(cwd / 'final.json', {'complete': True})
        return 0

    monkeypatch.setattr(workflow, 'run_command', command)
    profile = plan(tmp_path, stages=stages)
    if mutation == 'none':
        assert workflow.execute(profile, output)['status'] == 'complete'
        assert invoked == ['run', 'score', 'report']
    else:
        with pytest.raises(ValueError, match='artifacts changed'):
            workflow.execute(profile, output)
        assert invoked == (['run'] if mutation == 'initial-input' else ['run', 'score'])
        state = json.loads((output / 'workflow-state.json').read_text(encoding='utf-8'))
        receipt = state['stages']['collect' if mutation == 'initial-input' else 'score']
        assert receipt['status'] == 'failed' and receipt['cleanup_complete'] is True


@pytest.mark.parametrize('target', ['stage', 'recovery', 'changed-prior'])
def test_resume_after_supervisor_sigkill_stops_previous_command_before_retry(tmp_path, target):
    output = tmp_path / 'run'
    output.mkdir()
    profile = plan(tmp_path, stages=[{
        'id': 'collect', 'command': 'run', 'args': [], 'inputs': [],
        'outputs': ['calls.json'], 'timeout_seconds': 30,
    }])
    worker = tmp_path / 'worker.py'
    worker.write_text('''import fcntl, time
from pathlib import Path
with Path('resource.lock').open('a', encoding='utf-8') as resource:
    fcntl.flock(resource, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if not Path('started').exists():
        Path('started').touch()
        time.sleep(30)
    Path('calls.json').write_text('{}', encoding='utf-8')
''', encoding='utf-8')
    if target == 'changed-prior':
        profile = plan(tmp_path)
    if target != 'recovery':
        journal = output / 'workflow-state.json'
        operation = f'workflow.execute(Path({str(profile)!r}), Path({str(output)!r}))'
    else:
        profile = save(output / 'recovery-profile.json', {
            'schema': 'webstone_runtime_recovery/1',
            'restart': [sys.executable, str(worker)], 'health_url': 'http://unused.test',
            'timeout_seconds': 30, 'max_recoveries': 3,
        })
        journal = output / 'recovery-state.json'
        operation = f'workflow.RuntimeRecovery(Path({str(profile)!r}), Path({str(journal)!r}))()'
    launcher = tmp_path / 'launcher.py'
    launcher.write_text(f'''import sys
from pathlib import Path
from harness import workflow
original = workflow.run_command
def command(argv, **kwargs):
    if {target!r} == 'changed-prior' and argv[4] == 'run':
        (kwargs['cwd'] / 'calls.json').write_text('{{}}', encoding='utf-8')
        return 0
    return original([sys.executable, {str(worker)!r}], **kwargs)
workflow.run_command = command
workflow.RuntimeRecovery._ready = lambda *_: True
{operation}
''', encoding='utf-8')
    environment = {**os.environ, 'PYTHONPATH': str(Path(workflow.__file__).parents[1])}
    from harness.process_ownership import owned_environment, terminate_process_owner
    test_owner, environment = owned_environment(environment)
    process = subprocess.Popen([sys.executable, str(launcher)], env=environment)
    try:
        deadline = time.monotonic() + 10
        while not (tmp_path / 'run/started').exists():
            assert process.poll() is None
            assert time.monotonic() < deadline
            time.sleep(.02)
        state = json.loads(journal.read_text(encoding='utf-8'))
        stage = 'report' if target == 'changed-prior' else 'collect'
        receipt = state['stages'][stage] if target != 'recovery' else state
        assert receipt['process_owner']
        process.send_signal(signal.SIGKILL)
        process.wait(timeout=5)
        if target == 'changed-prior':
            (output / 'calls.json').write_text('{"changed":true}', encoding='utf-8')
        resumed = subprocess.run([sys.executable, str(launcher)], env=environment, timeout=10,
                                 capture_output=True, text=True)
        if target == 'changed-prior':
            import fcntl

            assert resumed.returncode != 0 and 'artifacts changed' in resumed.stderr
            with (output / 'resource.lock').open('a', encoding='utf-8') as resource:
                fcntl.flock(resource, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        assert resumed.returncode == 0, resumed.stderr
        resumed_state = json.loads(journal.read_text(encoding='utf-8'))
        assert resumed_state['status'] == ('complete' if target == 'stage' else 'ready')
        if target == 'recovery':
            assert resumed_state['recoveries'] == 2
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        if journal.exists():
            state = json.loads(journal.read_text(encoding='utf-8'))
            stage = 'report' if target == 'changed-prior' else 'collect'
            receipt = state['stages'][stage] if target != 'recovery' else state
            owner = receipt.get('process_owner')
            if owner:
                terminate_process_owner(owner)
        terminate_process_owner(test_owner)


def test_slow_http_headers_cannot_extend_health_wall_budget(tmp_path):
    class SlowHeaders(BaseHTTPRequestHandler):
        def do_GET(self):
            try:
                self.wfile.write(b'HTTP/1.1 200 OK\r\n')
                for _ in range(20):
                    self.wfile.write(b'X-Slow: still-active\r\n')
                    self.wfile.flush()
                    time.sleep(.05)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), SlowHeaders)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        recovery = workflow.RuntimeRecovery.__new__(workflow.RuntimeRecovery)
        recovery.config = {'health_url': f'http://127.0.0.1:{server.server_port}'}
        started = time.monotonic()
        assert not recovery._ready(.3)
        assert time.monotonic() - started < .8
    finally:
        server.shutdown()
        server.server_close()


def detached_service_command(tmp_path):
    pid_file = tmp_path / 'service.pid'
    child = ('import os,time;from pathlib import Path;'
             f'Path({str(pid_file)!r}).write_text(str(os.getpid()),encoding="utf-8");'
             'time.sleep(30)')
    restart = ('import subprocess,sys,time;from pathlib import Path;'
               f'subprocess.Popen([sys.executable,"-c",{child!r}],start_new_session=True, '
               'stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);'
               f'p=Path({str(pid_file)!r});'
               '\nwhile not p.exists() or not p.read_text(encoding="utf-8").strip():'
               'time.sleep(.01)')
    return [sys.executable, '-c', restart], pid_file


@pytest.mark.parametrize('failure', ['timeout', 'authorization', 'verification'])
def test_failed_readiness_cleans_successfully_started_detached_service(
    tmp_path, monkeypatch, failure,
):
    import psutil

    from harness.process_ownership import terminate_process_owner

    monkeypatch.setattr('harness.runtime_env.repository_env', lambda: {})
    command, pid_file = detached_service_command(tmp_path)
    profile = save(tmp_path / 'recovery.json', {
        'schema': 'webstone_runtime_recovery/1', 'restart': command,
        'health_url': 'http://unused.test', 'timeout_seconds': 3,
        'readiness_interval_seconds': .01, 'max_recoveries': 2,
    })
    journal = tmp_path / 'recovery-state.json'
    recovery = workflow.RuntimeRecovery(profile, journal)

    def ready(_remaining):
        if failure == 'authorization':
            raise RuntimeError('Runtime health authorization failed')
        return failure == 'verification'

    def verify(_remaining):
        raise ValueError('runtime identity changed')

    monkeypatch.setattr(recovery, '_ready', ready)
    expected = {'timeout': TimeoutError, 'authorization': RuntimeError, 'verification': ValueError}
    try:
        with pytest.raises(expected[failure]):
            recovery(verify=verify if failure == 'verification' else None)
        state = json.loads(journal.read_text(encoding='utf-8'))
        assert state['status'] == 'failed' and state['cleanup_complete'] is True
        pid = int(pid_file.read_text(encoding='utf-8'))
        try:
            assert psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            pass
    finally:
        if journal.exists():
            terminate_process_owner(json.loads(journal.read_text(encoding='utf-8'))['process_owner'])


def test_failed_recovery_preserves_original_error_when_cleanup_is_unconfirmed(
    tmp_path, monkeypatch,
):
    profile = save(tmp_path / 'recovery.json', {
        'schema': 'webstone_runtime_recovery/1', 'restart': ['unused'],
        'health_url': 'http://unused.test', 'timeout_seconds': 3, 'max_recoveries': 2,
    })
    journal = tmp_path / 'state.json'
    recovery = workflow.RuntimeRecovery(profile, journal)
    monkeypatch.setattr(workflow, 'run_command', lambda *_args, **_kwargs: 0)
    monkeypatch.setattr(workflow, 'terminate_process_owner', lambda _owner: False)
    monkeypatch.setattr(recovery, '_ready', lambda _remaining: (_ for _ in ()).throw(
        RuntimeError('original readiness failure')))
    with pytest.raises(RuntimeError, match='original readiness failure') as raised:
        recovery()
    state = json.loads(journal.read_text(encoding='utf-8'))
    assert state['cleanup_complete'] is False and state['error_type'] == 'RuntimeError'
    assert 'could not be cleaned up' in raised.value.__notes__[0]
    monkeypatch.setattr(workflow, 'terminate_process_owner', lambda _owner: True)
    monkeypatch.setattr(recovery, '_ready', lambda _remaining: True)
    recovery()
    state = json.loads(journal.read_text(encoding='utf-8'))
    assert state['status'] == 'ready' and 'cleanup_complete' not in state


@pytest.mark.parametrize('slow', [False, True])
def test_recovery_verification_must_finish_before_deadline(tmp_path, monkeypatch, slow):
    profile = save(tmp_path / 'recovery.json', {
        'schema': 'webstone_runtime_recovery/1', 'restart': ['unused'],
        'health_url': 'http://unused.test', 'timeout_seconds': .2, 'max_recoveries': 2,
    })
    journal = tmp_path / 'state.json'
    recovery = workflow.RuntimeRecovery(profile, journal)
    monkeypatch.setattr(workflow, 'run_command', lambda *_args, **_kwargs: 0)
    monkeypatch.setattr(recovery, '_ready', lambda _remaining: True)

    def verify(_remaining):
        if slow:
            time.sleep(.3)
        return True

    if slow:
        with pytest.raises(TimeoutError, match='verification deadline'):
            recovery(verify=verify)
        state = json.loads(journal.read_text(encoding='utf-8'))
        assert state['status'] == 'failed' and state['cleanup_complete'] is True
    else:
        recovery(verify=verify)
        assert json.loads(journal.read_text(encoding='utf-8'))['status'] == 'ready'


def test_missing_stage_output_cleans_successfully_started_service(tmp_path, monkeypatch):
    import psutil

    from harness.process_ownership import terminate_process_owner

    command, pid_file = detached_service_command(tmp_path)
    original = workflow.run_command
    monkeypatch.setattr(workflow, 'run_command',
                        lambda _argv, **kwargs: original(command, **kwargs))
    output = tmp_path / 'run'
    try:
        with pytest.raises(ValueError, match='artifact'):
            workflow.execute(plan(tmp_path), output)
        try:
            assert psutil.Process(int(pid_file.read_text(encoding='utf-8'))).status() == (
                psutil.STATUS_ZOMBIE)
        except psutil.NoSuchProcess:
            pass
        receipt = json.loads((output / 'workflow-state.json').read_text(encoding='utf-8'))[
            'stages']['collect']
        assert receipt['status'] == 'failed' and receipt['cleanup_complete'] is True
        assert receipt['error_type'] == 'ValueError'
    finally:
        journal = output / 'workflow-state.json'
        if journal.exists():
            receipt = json.loads(journal.read_text(encoding='utf-8'))['stages']['collect']
            terminate_process_owner(receipt['process_owner'])


@pytest.mark.parametrize('target', ['stage', 'recovery'])
def test_success_receipt_failure_stops_owned_service(tmp_path, monkeypatch, target):
    import psutil

    from harness.process_ownership import terminate_process_owner

    command, pid_file = detached_service_command(tmp_path)
    original_run = workflow.run_command
    original_write = workflow.atomic_json
    failed = False

    def run(_argv, **kwargs):
        code = original_run(command, **kwargs)
        save(kwargs['cwd'] / 'calls.json', {})
        return code

    def write(path, value):
        nonlocal failed
        complete = (value.get('status') == 'ready' or any(
            stage.get('status') == 'complete' for stage in value.get('stages', {}).values()))
        if complete and not failed:
            failed = True
            raise OSError('success receipt could not be committed')
        return original_write(path, value)

    monkeypatch.setattr(workflow, 'run_command', run)
    monkeypatch.setattr(workflow, 'atomic_json', write)
    if target == 'stage':
        output = tmp_path / 'run'
        journal = output / 'workflow-state.json'
        profile = plan(tmp_path)
        def execute():
            return workflow.execute(profile, output)
    else:
        profile = save(tmp_path / 'recovery.json', {
            'schema': 'webstone_runtime_recovery/1', 'restart': command,
            'health_url': 'http://unused.test', 'timeout_seconds': 3, 'max_recoveries': 2,
        })
        journal = tmp_path / 'state.json'
        execute = workflow.RuntimeRecovery(profile, journal)
        monkeypatch.setattr(execute, '_ready', lambda _remaining: True)
    try:
        with pytest.raises(OSError, match='success receipt'):
            execute()
        try:
            assert psutil.Process(int(pid_file.read_text(encoding='utf-8'))).status() == (
                psutil.STATUS_ZOMBIE)
        except psutil.NoSuchProcess:
            pass
        state = json.loads(journal.read_text(encoding='utf-8'))
        receipt = state['stages']['collect'] if target == 'stage' else state
        assert receipt['status'] == 'failed' and receipt['cleanup_complete'] is True
    finally:
        if journal.exists():
            state = json.loads(journal.read_text(encoding='utf-8'))
            receipt = state['stages']['collect'] if target == 'stage' else state
            terminate_process_owner(receipt['process_owner'])


def test_health_probe_exits_when_supervisor_dies_during_slow_headers(tmp_path):
    import psutil

    from harness.process_ownership import owned_environment, terminate_process_owner

    accepted = threading.Event()

    class SlowHeaders(BaseHTTPRequestHandler):
        def do_GET(self):
            try:
                self.wfile.write(b'HTTP/1.1 200 OK\r\nX-Slow: ')
                self.wfile.flush()
                accepted.set()
                for _ in range(1000):
                    self.wfile.write(b'.')
                    self.wfile.flush()
                    time.sleep(.01)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), SlowHeaders)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    pid_file = tmp_path / 'health.pid'
    script = tmp_path / 'probe-parent.py'
    script.write_text(f'''import os
from pathlib import Path
from harness import workflow
original = workflow._health_request
def request(*args):
    Path({str(pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8')
    original(*args)
workflow._health_request = request
if __name__ == '__main__':
    recovery = workflow.RuntimeRecovery.__new__(workflow.RuntimeRecovery)
    recovery.config = {{'health_url': 'http://127.0.0.1:{server.server_port}'}}
    recovery._ready(30)
''', encoding='utf-8')
    owner, environment = owned_environment({
        **os.environ, 'PYTHONPATH': str(Path(workflow.__file__).parents[1]),
    })
    supervisor = subprocess.Popen([sys.executable, str(script)], env=environment)
    try:
        assert accepted.wait(10), 'probe never entered the slow HTTP response'
        worker = psutil.Process(int(pid_file.read_text(encoding='utf-8')))
        supervisor.kill()
        supervisor.wait(timeout=3)
        deadline = time.monotonic() + 3
        while True:
            try:
                if not worker.is_running() or worker.status() == psutil.STATUS_ZOMBIE:
                    break
            except psutil.NoSuchProcess:
                break
            assert time.monotonic() < deadline, 'health probe survived supervisor death'
            time.sleep(.01)
    finally:
        if supervisor.poll() is None:
            supervisor.kill()
            supervisor.wait(timeout=3)
        terminate_process_owner(owner)
        server.shutdown()
        server.server_close()


def save(path, value):
    path.write_text(json.dumps(value), encoding='utf-8')
    return path


def plan(tmp_path, *, stages=None):
    return save(tmp_path / 'plan.json', {
        'schema': 'webstone_workflow/1', 'track': 'webfetch',
        'stages': stages or [
            {'id': 'collect', 'command': 'run', 'args': [], 'inputs': [],
             'outputs': ['calls.json'], 'timeout_seconds': 10},
            {'id': 'report', 'command': 'report', 'args': [], 'inputs': ['calls.json'],
             'outputs': ['report.json'], 'timeout_seconds': 10},
        ],
    })


@pytest.mark.parametrize('checkpoint,source', [
    ('calls.json', 'calls.json'),
    ('calls.json', './calls.json'),
    ('evidence', 'evidence/calls.json'),
])
@pytest.mark.parametrize('replace', [False, True])
def test_report_checks_evidence_before_dispatch(tmp_path, monkeypatch, checkpoint, source, replace):
    output = tmp_path / 'run'
    profile = plan(tmp_path)
    config = json.loads(profile.read_text(encoding='utf-8'))
    config['stages'][0]['outputs'] = [checkpoint]
    config['stages'][1]['inputs'] = [source]
    save(profile, config)
    write = workflow.atomic_json
    invoked = []

    def replace_after_checkpoint(path, state):
        write(path, state)
        if replace and state.get('stages', {}).get('collect', {}).get('status') == 'complete':
            save(output / source, {'calls': [99]})

    def command(argv, *, cwd, **_kwargs):
        invoked.append(argv[4])
        if argv[4] == 'run':
            (cwd / source).parent.mkdir(exist_ok=True)
            save(cwd / source, {'calls': [1]})
        else:
            save(cwd / 'report.json', {})
        return 0

    monkeypatch.setattr(workflow, 'atomic_json', replace_after_checkpoint)
    monkeypatch.setattr(workflow, 'run_command', command)
    if replace:
        with pytest.raises(ValueError, match='artifacts changed'):
            workflow.execute(profile, output)
        assert invoked == ['run']
        assert not (output / 'report.json').exists()
    else:
        assert workflow.execute(profile, output)['status'] == 'complete'
        assert invoked == ['run', 'report']
        assert (output / 'report.json').is_file()


def test_resume_skips_completed_collection_and_retries_only_the_incomplete_stage(
    tmp_path, monkeypatch,
):
    invoked = []

    def command(argv, *, cwd, **_kwargs):
        stage = argv[4]
        invoked.append(stage)
        if stage == 'run':
            save(cwd / 'calls.json', {'calls': [1, 2]})
        elif invoked.count('report') == 1:
            return 1
        else:
            save(cwd / 'report.json', {'complete': True})
        return 0

    monkeypatch.setattr(workflow, 'run_command', command)
    profile = plan(tmp_path)
    output = tmp_path / 'run'
    with pytest.raises(RuntimeError, match='report exited 1'):
        workflow.execute(profile, output)
    state = json.loads((output / 'workflow-state.json').read_text(encoding="utf-8"))
    assert state['status'] == 'failed'
    assert workflow.execute(profile, output)['status'] == 'complete'
    assert invoked == ['run', 'report', 'report']
    workflow.execute(profile, output)
    assert invoked == ['run', 'report', 'report']
    save(output / 'calls.json', {'calls': [99]})
    with pytest.raises(ValueError, match='artifacts changed'):
        workflow.execute(profile, output)
    state = json.loads((output / 'workflow-state.json').read_text(encoding="utf-8"))
    assert state['status'] == 'failed'
    assert invoked == ['run', 'report', 'report']


def test_zero_exit_without_declared_result_is_not_completion(tmp_path, monkeypatch):
    monkeypatch.setattr(workflow, 'run_command', lambda *_args, **_kwargs: 0)
    output = tmp_path / 'run'
    with pytest.raises(ValueError, match='artifact'):
        workflow.execute(plan(tmp_path), output)
    state = json.loads((output / 'workflow-state.json').read_text(encoding="utf-8"))
    assert state['status'] == 'failed'
    assert state['stages']['collect']['status'] == 'failed'


def test_resume_verifies_report_assets_beyond_the_manifest(tmp_path, monkeypatch):
    profile = plan(tmp_path, stages=[{
        'id': 'report', 'command': 'report', 'args': [], 'inputs': [],
        'outputs': ['site'], 'timeout_seconds': 10,
    }])
    invocations = []

    def command(_argv, *, cwd, **_kwargs):
        invocations.append('report')
        (cwd / 'site/assets').mkdir(parents=True)
        (cwd / 'site/index.html').write_text(
            '<script src="assets/app.js"></script>', encoding="utf-8"
        )
        (cwd / 'site/assets/app.js').write_text('const answer = 42;', encoding="utf-8")
        return 0

    monkeypatch.setattr(workflow, 'run_command', command)
    output = tmp_path / 'run'
    workflow.execute(profile, output)
    workflow.execute(profile, output)
    assert invocations == ['report']
    (output / 'site/assets/app.js').write_text('changed', encoding="utf-8")
    with pytest.raises(ValueError, match='artifacts changed'):
        workflow.execute(profile, output)
    assert invocations == ['report']


def test_changed_plan_and_concurrent_owner_cannot_dispatch_again(tmp_path, monkeypatch):
    profile = plan(tmp_path)
    output = tmp_path / 'run'
    output.mkdir()
    monkeypatch.setattr(workflow, 'run_command', lambda *_a, **_k: pytest.fail('dispatched'))
    with workflow.exclusive(output / '.workflow.lock'):
        with pytest.raises(RuntimeError, match='Another process'):
            workflow.execute(profile, output)
    save(output / 'workflow-state.json', {'schema': 'webstone_workflow_state/1',
                                        'profile_sha256': '0' * 64, 'stages': {}})
    with pytest.raises(ValueError, match='profile changed'):
        workflow.execute(profile, output)


@pytest.mark.parametrize(('track', 'command'), [
    ('webfetch', 'publish'), ('webfetch', 'site-publish'), ('webfetch', 'wcxb-publish'),
    ('web-extract', 'snapshots-publish'),
])
def test_publication_is_rejected_before_any_calls_without_explicit_authorization(
    tmp_path, monkeypatch, track, command,
):
    profile = plan(tmp_path, stages=[
        {'id': 'share', 'command': command, 'args': [], 'inputs': [],
         'outputs': ['publication.json'], 'timeout_seconds': 10},
    ])
    value = json.loads(profile.read_text(encoding='utf-8'))
    value['track'] = track
    save(profile, value)
    monkeypatch.setattr(workflow, 'run_command', lambda *_a, **_k: pytest.fail('dispatched'))
    with pytest.raises(ValueError, match='--publish'):
        workflow.execute(profile, tmp_path / 'run')


def test_publication_alias_runs_only_with_explicit_opt_in(tmp_path, monkeypatch):
    profile = plan(tmp_path, stages=[{
        'id': 'share', 'command': 'site-publish', 'args': [], 'inputs': [],
        'outputs': ['publication.json'], 'timeout_seconds': 10,
    }])

    def command(argv, *, cwd, **_kwargs):
        assert argv[4] == 'site-publish'
        save(cwd / 'publication.json', {'verified': True})
        return 0

    monkeypatch.setattr(workflow, 'run_command', command)
    assert workflow.execute(profile, tmp_path / 'run', publish=True)['status'] == 'complete'


def test_interrupted_snapshot_write_keeps_original_profile_resumable(tmp_path, monkeypatch):
    profile = plan(tmp_path)
    raw = b' \n' + profile.read_bytes() + b'\n  '
    profile.write_bytes(raw)
    output = tmp_path / 'run'
    script = f'''import importlib,resource,signal
from pathlib import Path
from harness import workflow
from harness.cli import TRACKS
importlib.import_module(TRACKS['webfetch'].cli)
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
resource.setrlimit(resource.RLIMIT_FSIZE, (64,64))
try:
    workflow.execute(Path({str(profile)!r}), Path({str(output)!r}))
except OSError as error:
    print(error.errno)
else:
    raise SystemExit('expected an interrupted snapshot write')
'''
    result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True,
                            timeout=15, env={**os.environ, 'PYTHONPATH':
                                            str(Path(workflow.__file__).parents[1])})
    assert result.returncode == 0, result.stderr
    import errno
    assert int(result.stdout.strip()) == errno.EFBIG
    assert not (output / 'workflow-profile.json').exists()

    def command(argv, *, cwd, **_kwargs):
        save(cwd / ('calls.json' if argv[4] == 'run' else 'report.json'), {})
        return 0

    monkeypatch.setattr(workflow, 'run_command', command)
    assert workflow.execute(profile, output)['status'] == 'complete'
    assert (output / 'workflow-profile.json').read_bytes() == raw


def test_profile_changed_during_preflight_cannot_start_calls(tmp_path, monkeypatch):
    profile = plan(tmp_path)
    original = workflow.positive_seconds

    def validate(value, field):
        changed = json.loads(profile.read_text(encoding='utf-8'))
        changed['stages'][0]['timeout_seconds'] += 1
        save(profile, changed)
        return original(value, field)

    monkeypatch.setattr(workflow, 'positive_seconds', validate)
    monkeypatch.setattr(workflow, 'run_command',
                        lambda *_args, **_kwargs: pytest.fail('changed profile dispatched'))
    with pytest.raises(ValueError, match='profile changed'):
        workflow.execute(profile, tmp_path / 'run')


def test_runtime_recovery_budget_survives_a_new_process_and_profile_changes(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr('harness.runtime_env.repository_env', lambda: {})
    marker = tmp_path / 'restarted'
    profile = save(tmp_path / 'recovery.json', {
        'schema': 'webstone_runtime_recovery/1',
        'restart': [sys.executable, '-c',
                    f'from pathlib import Path; Path({str(marker)!r}).touch()'],
        'health_url': 'http://127.0.0.1:1/health', 'timeout_seconds': 5,
        'readiness_interval_seconds': .01, 'max_recoveries': 1,
    })
    journal = tmp_path / 'recovery-state.json'
    answers = iter([False, True])
    control = workflow.RuntimeRecovery(profile, journal)
    monkeypatch.setattr(control, '_ready', lambda remaining: next(answers))
    control()
    assert marker.is_file()
    assert json.loads(journal.read_text(encoding="utf-8"))['status'] == 'ready'
    with pytest.raises(RuntimeError, match='budget exhausted'):
        workflow.RuntimeRecovery(profile, journal)()
    changed = json.loads(profile.read_text(encoding="utf-8"))
    changed['max_recoveries'] = 2
    save(profile, changed)
    with pytest.raises(ValueError, match='profile changed'):
        workflow.RuntimeRecovery(profile, journal)()


def test_runtime_restart_error_is_terminal_and_never_claims_readiness(tmp_path, monkeypatch):
    monkeypatch.setattr('harness.runtime_env.repository_env', lambda: {})
    profile = save(tmp_path / 'recovery.json', {
        'schema': 'webstone_runtime_recovery/1',
        'restart': [sys.executable, '-c', 'raise SystemExit(7)'],
        'health_url': 'http://127.0.0.1:1/health', 'timeout_seconds': 3,
        'max_recoveries': 1,
    })
    journal = tmp_path / 'state.json'
    with pytest.raises(RuntimeError, match='exited 7'):
        workflow.RuntimeRecovery(profile, journal)()
    state = json.loads(journal.read_text(encoding="utf-8"))
    assert state['status'] == 'failed' and state['recoveries'] == 1


def test_command_hang_is_bounded_and_process_is_reaped(tmp_path):
    with pytest.raises(subprocess.TimeoutExpired):
        workflow.run_command([sys.executable, '-c', 'import time; time.sleep(30)'],
                             timeout=.1, log=tmp_path / 'hang.log', cwd=tmp_path)


def test_restart_waits_for_real_http_readiness_without_restarting_again(tmp_path, monkeypatch):
    monkeypatch.setattr('harness.runtime_env.repository_env', lambda: {})
    requests = []
    marker = tmp_path / 'restart-count.txt'

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            self.send_response(503 if len(requests) < 3 else 200)
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    profile = save(tmp_path / 'recovery.json', {
        'schema': 'webstone_runtime_recovery/1',
        'restart': [sys.executable, '-c',
                    'from pathlib import Path; import sys; '
                    'p=Path(sys.argv[1]); p.write_text(p.read_text()+"restart\\n" '
                    'if p.exists() else "restart\\n")', str(marker)],
        'health_url': f'http://127.0.0.1:{server.server_port}/health',
        'timeout_seconds': 5, 'readiness_interval_seconds': .01, 'max_recoveries': 1,
    })
    try:
        probes = []

        def verify(remaining):
            assert 0 < remaining <= 5
            probes.append('cdp')
            return len(probes) == 2

        workflow.RuntimeRecovery(profile, tmp_path / 'recovery-state.json')(verify=verify)
        assert requests == ['/health'] * 4
        assert probes == ['cdp', 'cdp']
        assert marker.read_text(encoding="utf-8") == 'restart\n'
        state = json.loads((tmp_path / 'recovery-state.json').read_text(encoding="utf-8"))
        assert state['status'] == 'ready'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_real_public_workflow_collects_scores_reports_and_resumes_without_agents(tmp_path):
    profile = plan(tmp_path, stages=[
        {'id': 'collect', 'command': 'run',
         'args': ['--delay', '0', '--no-report', '--max-failure-retries', '0',
                  '--output', '{run}/calls'], 'inputs': [],
         'outputs': ['calls/results.jsonl'], 'timeout_seconds': 60},
        {'id': 'report', 'command': 'report', 'args': ['{run}/calls'],
         'inputs': ['calls/results.jsonl'], 'outputs': ['calls/report/reliability.json'],
         'timeout_seconds': 60},
    ])
    output = tmp_path / 'run'
    argv = [sys.executable, '-m', 'harness.cli', 'workflow', '--profile', str(profile),
            '--output', str(output)]
    empty_bin = tmp_path / 'empty-bin'
    empty_bin.mkdir()
    environment = {**os.environ, 'PATH': str(empty_bin)}
    result = subprocess.run(argv, cwd=tmp_path, env=environment,
                            capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr
    rows = [json.loads(line) for line in
            (output / 'calls/results.jsonl').read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 2 and {row['ok'] for row in rows} == {True, False}
    report = json.loads((output / 'calls/report/reliability.json').read_text(encoding="utf-8"))
    assert report['complete'] and report['expected_calls'] == 2
    before = (output / 'calls/results.jsonl').read_bytes()
    resumed = subprocess.run(argv, cwd=tmp_path, env=environment,
                             capture_output=True, text=True, timeout=30)
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert (output / 'calls/results.jsonl').read_bytes() == before
    state = json.loads((output / 'workflow-state.json').read_text(encoding="utf-8"))
    assert state['status'] == 'complete'
    assert {row['invocations'] for row in state['stages'].values()} == {1}


def test_only_declared_safe_preflight_failures_retry_inside_recovery_budget(tmp_path, monkeypatch):
    monkeypatch.setattr('harness.runtime_env.repository_env', lambda: {})
    counter = tmp_path / 'preflight-count'
    program = (
        'from pathlib import Path; import sys; '
        f'p=Path({str(counter)!r}); '
        'n=int(p.read_text())+1 if p.exists() else 1; '
        'p.write_text(str(n)); sys.exit(75 if n<3 else 0)'
    )
    profile = save(tmp_path / 'recovery.json', {
        'schema': 'webstone_runtime_recovery/1', 'restart': [sys.executable, '-c', program],
        'health_url': 'http://127.0.0.1:1/health', 'timeout_seconds': 3,
        'readiness_interval_seconds': .01, 'max_recoveries': 1,
        'restart_retry_exit_codes': [75], 'restart_max_attempts': 4,
    })
    control = workflow.RuntimeRecovery(profile, tmp_path / 'state.json')
    monkeypatch.setattr(control, '_ready', lambda remaining: True)
    control()
    assert counter.read_text(encoding="utf-8") == '3'
    assert json.loads((tmp_path / 'state.json').read_text(encoding="utf-8"))['recoveries'] == 1


def test_undeclared_restart_error_is_never_replayed(tmp_path, monkeypatch):
    monkeypatch.setattr('harness.runtime_env.repository_env', lambda: {})
    calls = []
    monkeypatch.setattr(workflow, 'run_command', lambda *a, **kw: calls.append(a) or 7)
    profile = save(tmp_path / 'recovery.json', {
        'schema': 'webstone_runtime_recovery/1', 'restart': ['restart-browser'],
        'health_url': 'http://127.0.0.1:1/health', 'timeout_seconds': 3,
        'max_recoveries': 1, 'restart_retry_exit_codes': [75], 'restart_max_attempts': 3,
    })
    with pytest.raises(RuntimeError, match='exited 7'):
        workflow.RuntimeRecovery(profile, tmp_path / 'state.json')()
    assert len(calls) == 1


def test_safe_preflight_retries_do_not_restart_the_recovery_deadline(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr('harness.runtime_env.repository_env', lambda: {})
    clock = [0.0]
    calls = []

    def restart(*_args, **kwargs):
        calls.append(kwargs['timeout'])
        clock[0] += .02
        return 75

    def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr(workflow, 'time', SimpleNamespace(
        monotonic=lambda: clock[0], sleep=sleep,
    ))
    monkeypatch.setattr(workflow, 'run_command', restart)
    profile = save(tmp_path / 'recovery.json', {
        'schema': 'webstone_runtime_recovery/1', 'restart': ['restart-browser'],
        'health_url': 'http://127.0.0.1:1/health', 'timeout_seconds': .05,
        'readiness_interval_seconds': .01, 'max_recoveries': 1,
        'restart_retry_exit_codes': [75], 'restart_max_attempts': 1000,
    })
    with pytest.raises(TimeoutError, match='recovery deadline'):
        workflow.RuntimeRecovery(profile, tmp_path / 'state.json')()
    assert calls == pytest.approx([.05, .02])
    assert clock[0] == pytest.approx(.05)
