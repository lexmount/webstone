"""Durable, non-interactive execution of explicitly selected track stages."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import importlib
import json
import math
import multiprocessing
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from harness.process_ownership import (
    bind_parent_lifetime,
    boot_identity,
    owned_environment,
    terminate_process_owner,
)
from harness.record_io import file_sha256
from harness.safety import unlinked_path

_LOCK_DESCRIPTORS: set[int] = set()


def _close_inherited_locks() -> None:
    for descriptor in _LOCK_DESCRIPTORS:
        try:
            os.close(descriptor)
        except OSError:
            pass
    _LOCK_DESCRIPTORS.clear()


os.register_at_fork(after_in_child=_close_inherited_locks)


def atomic_json(path: Path, value: dict) -> None:
    atomic_bytes(path, (json.dumps(value, indent=2, allow_nan=False) + '\n').encode('utf-8'))


def atomic_bytes(path: Path, payload: bytes) -> None:
    path = unlinked_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='wb', dir=path.parent,
                                     prefix=path.name + '.', suffix='.tmp', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            temporary.replace(path)
            directory = os.open(path.parent, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)


@contextmanager
def exclusive(path: Path):
    path = unlinked_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_APPEND, 0o600)
    owner = os.getpid()
    _LOCK_DESCRIPTORS.add(descriptor)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another process owns this workflow') from None
        yield
    finally:
        if os.getpid() == owner:
            _LOCK_DESCRIPTORS.discard(descriptor)
            os.close(descriptor)


def positive_seconds(value, field: str) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError(f'{field} must be finite and positive')
    return float(value)


def command_argv(value) -> list[str]:
    if not isinstance(value, list) or not value or any(
        not isinstance(item, str) or not item or '\x00' in item for item in value
    ):
        raise ValueError('Command arguments must be a nonempty string array')
    return value


def reconcile_command(receipt: dict) -> bool:
    """Only a proven reboot can replace normal process-ownership cleanup."""
    from uuid import UUID

    previous_boot = receipt.get('boot_id')
    current_boot = boot_identity()
    try:
        changed_boot = (current_boot is not None and previous_boot is not None
                        and str(UUID(previous_boot)) == previous_boot
                        and current_boot != previous_boot)
    except (ValueError, TypeError, AttributeError):
        changed_boot = False
    if changed_boot:
        return True
    owner = receipt.get('process_owner')
    return owner is not None and terminate_process_owner(owner)


def cleanup_failed_command(owner: str, receipt: dict, error: BaseException) -> None:
    cleaned = terminate_process_owner(owner)
    receipt['cleanup_complete'] = cleaned
    if not cleaned:
        error.add_note('Command descendants could not be cleaned up')


def run_command(argv: list[str], *, timeout: float, log: Path, cwd: Path,
                environment: dict | None = None, owner: str | None = None) -> int:
    """Bound a trusted command and clean up its descendants on interruption."""
    if owner is None:
        owner, environment = owned_environment(environment)
    elif (environment is None
          or owner not in environment.get('WEBSTONE_PROCESS_OWNER', '').split(',')):
        raise ValueError('Command owner must be present in its environment')
    with unlinked_path(log).open('ab') as stream:
        process = subprocess.Popen(command_argv(argv), cwd=cwd, env=environment,
                                   stdout=stream, stderr=stream, start_new_session=True)
        prior = None
        if threading.current_thread() is threading.main_thread():
            prior = signal.getsignal(signal.SIGTERM)
            signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
        try:
            code = process.wait(timeout=timeout)
            if code and not terminate_process_owner(owner):
                raise RuntimeError('Command descendants could not be cleaned up')
            return code
        except BaseException as error:
            try:
                if process.poll() is None:
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                        process.wait(timeout=2)
                    except (ProcessLookupError, subprocess.TimeoutExpired):
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        process.wait(timeout=2)
            except Exception as cleanup_error:
                error.add_note(f'Process group cleanup failed: {type(cleanup_error).__name__}')
            if not terminate_process_owner(owner):
                error.add_note('Command descendants could not be cleaned up')
            raise
        finally:
            if prior is not None:
                signal.signal(signal.SIGTERM, prior)


def _health_request(url: str, timeout: float, connection) -> None:
    bind_parent_lifetime()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            connection.send(response.status)
    except urllib.error.HTTPError as error:
        connection.send(error.code)
    except (OSError, TimeoutError):
        connection.send(None)
    finally:
        connection.close()


class RuntimeRecovery:
    """Run a declared restart command, then verify bounded HTTP readiness."""

    def __init__(self, profile: Path, journal: Path):
        self.profile = unlinked_path(profile).resolve(strict=True)
        self.digest = file_sha256(self.profile)
        self.config = json.loads(self.profile.read_text(encoding='utf-8'))
        if self.config.get('schema') != 'webstone_runtime_recovery/1':
            raise ValueError('Unsupported runtime recovery profile')
        command_argv(self.config.get('restart'))
        self.timeout = positive_seconds(self.config.get('timeout_seconds'), 'timeout_seconds')
        self.interval = positive_seconds(self.config.get('readiness_interval_seconds', 1),
                                         'readiness_interval_seconds')
        maximum = self.config.get('max_recoveries')
        if type(maximum) is not int or maximum < 1:
            raise ValueError('max_recoveries must be a positive integer')
        url = urlsplit(self.config.get('health_url', ''))
        if url.scheme not in {'http', 'https'} or not url.hostname or url.username or url.password:
            raise ValueError('Runtime recovery requires an HTTP(S) health URL without credentials')
        retry_codes = self.config.get("restart_retry_exit_codes", [])
        if not isinstance(retry_codes, list) or any(
            type(code) is not int or not 1 <= code <= 255 for code in retry_codes
        ):
            raise ValueError("restart_retry_exit_codes must contain nonzero exit codes")
        self.retry_codes = set(retry_codes)
        self.restart_attempts = self.config.get("restart_max_attempts", 1)
        if type(self.restart_attempts) is not int or self.restart_attempts < 1:
            raise ValueError("restart_max_attempts must be positive")
        self.journal = unlinked_path(journal)

    def _ready(self, remaining: float) -> bool:
        budget = min(5, remaining)
        context = multiprocessing.get_context('spawn')
        receiver, sender = context.Pipe(duplex=False)
        worker = context.Process(target=_health_request,
                                 args=(self.config['health_url'], budget, sender))
        try:
            worker.start()
            sender.close()
            try:
                status = receiver.recv() if receiver.poll(budget) else None
            except EOFError:
                status = None
            if status in {401, 403}:
                raise RuntimeError('Runtime health authorization failed') from None
            return status == 200
        finally:
            if worker.pid is not None:
                if worker.is_alive():
                    worker.kill()
                worker.join()
            receiver.close()
            sender.close()

    def __call__(self, *, verify=None) -> None:
        from harness.runtime_env import repository_env

        with exclusive(self.journal.with_suffix('.lock')):
            state = (json.loads(self.journal.read_text(encoding='utf-8'))
                     if self.journal.exists() else {'recoveries': 0})
            if state.get('profile_sha256', self.digest) != self.digest:
                raise ValueError('Runtime recovery profile changed during the run')
            if state.get('status') in {'recovering', 'failed'} and not reconcile_command(state):
                raise RuntimeError('Interrupted recovery ownership could not be cleaned up')
            if state['recoveries'] >= self.config['max_recoveries']:
                raise RuntimeError('Runtime recovery budget exhausted')
            owner, environment = owned_environment({**os.environ, **repository_env()})
            state.update(schema='webstone_runtime_recovery_state/1',
                         profile_sha256=self.digest, recoveries=state['recoveries'] + 1,
                         status='recovering', process_owner=owner, boot_id=boot_identity())
            state.pop('error_type', None)
            state.pop('cleanup_complete', None)
            atomic_json(self.journal, state)
            deadline = time.monotonic() + self.timeout
            try:
                for attempt in range(self.restart_attempts):
                    if attempt:
                        owner, environment = owned_environment({**os.environ, **repository_env()})
                        state.update(process_owner=owner, boot_id=boot_identity())
                        atomic_json(self.journal, state)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError('Runtime recovery deadline exceeded')
                    code = run_command(self.config['restart'], timeout=remaining,
                                       log=self.journal.with_suffix('.log'),
                                       cwd=self.profile.parent,
                                       environment=environment, owner=owner)
                    if code == 0:
                        break
                    if code not in self.retry_codes or attempt + 1 == self.restart_attempts:
                        raise RuntimeError(f'Runtime restart command exited {code}')
                    time.sleep(min(self.interval, max(0, deadline - time.monotonic())))
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError('Runtime readiness deadline exceeded')
                    if self._ready(remaining):
                        remaining = deadline - time.monotonic()
                        if remaining > 0 and (verify is None or verify(remaining)):
                            if time.monotonic() >= deadline:
                                raise TimeoutError('Runtime verification deadline exceeded')
                            break
                    time.sleep(min(self.interval, max(0, deadline - time.monotonic())))
                state.update(status='ready')
                atomic_json(self.journal, state)
            except BaseException as error:
                state.update(status='failed', error_type=type(error).__name__)
                cleanup_failed_command(owner, state, error)
                atomic_json(self.journal, state)
                raise


def _artifact(root: Path, relative: str) -> Path:
    path = root / relative
    if (not isinstance(relative, str) or Path(relative).is_absolute()
            or '..' in Path(relative).parts or path.resolve() != path
            or not (path.is_file() or path.is_dir())):
        raise ValueError(f'Missing or unsafe workflow artifact: {relative}')
    return path


def _artifact_sha256(root: Path, relative: str, *, typed: bool = False) -> str:
    artifact = _artifact(root, relative)
    if artifact.is_file():
        kind, digest = 'file', file_sha256(artifact)
    else:
        from harness.reporting.visual import tree_sha256

        kind, digest = 'directory', tree_sha256(artifact, framed_paths=True)
    if typed:
        return hashlib.sha256(kind.encode('ascii') + b'\0' + bytes.fromhex(digest)).hexdigest()
    return digest


def execute(profile: Path, output: Path, *, publish: bool = False,
            submit_results: bool = False, provider_urls: dict | None = None,
            public_report_request: str | None = None) -> dict:
    """Run registered owners in order; completed stages are verified, never replayed."""
    from harness.cli import TRACKS

    profile = unlinked_path(profile)
    raw = profile.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    plan = json.loads(raw)
    if plan.get('schema') != 'webstone_workflow/1' or plan.get('track') not in TRACKS:
        raise ValueError('Select a supported workflow schema and track')
    stages = plan.get('stages')
    if not isinstance(stages, list) or not stages:
        raise ValueError('A workflow requires explicit stages')
    registry = importlib.import_module(TRACKS[plan['track']].cli).STAGES
    identifiers = set()
    checkpointed = []
    log_owners = {f"{stage.get('id', '')}.log": index for index, stage in enumerate(stages)}
    for index, stage in enumerate(stages):
        name = stage.get('id', '')
        if not re.fullmatch(r'[a-z][a-z0-9_-]*', name) or name in identifiers:
            raise ValueError('Workflow stage IDs must be safe and unique')
        identifiers.add(name)
        registry.command(stage.get('command'))
        if not isinstance(stage.get('args'), list) or any(
            not isinstance(arg, str) for arg in stage['args']
        ):
            raise ValueError('Workflow stage args must be a string array')
        positive_seconds(stage.get('timeout_seconds'), 'stage timeout_seconds')
        for key in ('inputs', 'outputs'):
            if not isinstance(stage.get(key), list) or any(
                not isinstance(path, str) or not path or Path(path) == Path('.')
                or Path(path).is_absolute()
                or '..' in Path(path).parts
                or Path(path).parts[0] in {
                    'workflow-state.json', 'workflow-state.json.tmp',
                    'workflow-profile.json', '.workflow.lock',
                }
                for path in stage[key]
            ):
                raise ValueError('Declare relative input and output artifact lists')
            for relative in stage[key]:
                log_owner = log_owners.get(Path(relative).parts[0])
                if log_owner is not None and (
                    (key == 'outputs' and relative != f'{name}.log')
                    or (key == 'inputs' and log_owner >= index)
                ):
                    raise ValueError('Stage artifacts conflict with a generated workflow log')
        if not stage['outputs']:
            raise ValueError('Each stage must declare its completion artifacts')
        checkpointed.extend(Path(path) for path in stage['inputs'])
        for relative in stage['outputs']:
            output_path = Path(relative)
            if any(output_path == path or output_path in path.parents
                   or path in output_path.parents for path in checkpointed):
                raise ValueError('Workflow outputs overlap immutable inputs or earlier outputs')
        checkpointed.extend(Path(path) for path in stage['outputs'])
    if any('publish' in stage['command'].split('-') for stage in stages) and not publish:
        raise ValueError('Publishing requires the explicit --publish option')
    if submit_results:
        final = stages[-1]
        if final['command'] != 'export' or len(final['outputs']) != 1:
            raise ValueError('--submit-results needs a final export stage with one JSON output')
        from harness.results.export import export_parser

        parser = export_parser(selects_benchmark=True)
        if {'-h', '--help'}.intersection(final['args']):
            raise ValueError('Export help cannot submit results')
        args = parser.parse_args(final['args'])
        if args.output not in (Path(final['outputs'][0]), Path('{run}') / final['outputs'][0]):
            raise ValueError('The declared output must match the final export --output')
        if args.measurement_pr is not None:
            if args.measurement_pr < 1:
                raise ValueError('Expected a positive --measurement-pr number')
        elif not args.receipt or not (public_report_request or '').strip():
            raise ValueError('Use --measurement-pr or --receipt with --public-report-request')
    elif provider_urls or public_report_request:
        raise ValueError('Submission options require --submit-results')
    output = unlinked_path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    journal = unlinked_path(output / 'workflow-state.json')
    with exclusive(output / '.workflow.lock'):
        state = (json.loads(journal.read_text(encoding='utf-8')) if journal.exists()
                 else {'schema': 'webstone_workflow_state/2',
                       'profile_sha256': digest,
                       'stages': {}})
        if state.get('schema') not in {'webstone_workflow_state/1', 'webstone_workflow_state/2'}:
            raise ValueError('Unsupported workflow state schema')
        for name, previous in state['stages'].items():
            if previous.get('status') != 'complete' and not reconcile_command(previous):
                raise RuntimeError(f'Interrupted stage ownership could not be cleaned up: {name}')
        if state.get('profile_sha256') != digest or file_sha256(profile) != digest:
            raise ValueError('Workflow profile changed; select a new output directory')
        frozen = unlinked_path(output / 'workflow-profile.json')
        if not frozen.exists():
            atomic_bytes(frozen, raw)
        elif frozen.read_bytes() != raw:
            raise ValueError('Frozen workflow profile changed')
        if 'submission' in state and not submit_results:
            raise ValueError('Resume this submission with --submit-results')
        try:
            _execute_stages(stages, plan, output, state, journal)
            state['active_stage'] = None
            state.pop('error_type', None)
            if submit_results:
                _submit_export(output, final['outputs'][0], state, journal,
                               provider_urls, public_report_request)
            else:
                state['status'] = 'complete'
            atomic_json(journal, state)
            return state
        except BaseException as error:
            state.update(status='interrupted' if isinstance(error, KeyboardInterrupt)
                         else 'failed', error_type=type(error).__name__)
            atomic_json(journal, state)
            raise


def _execute_stages(stages, plan, output, state, journal):
    typed = state['schema'] == 'webstone_workflow_state/2'
    for stage in stages:
        name = stage['id']
        previous = state['stages'].get(name, {})
        inputs = {path: _artifact_sha256(output, path, typed=typed) for path in stage['inputs']}
        if previous.get('status') == 'complete':
            outputs = {path: _artifact_sha256(output, path, typed=typed)
                       for path in stage['outputs']}
            if previous['inputs'] != inputs or previous['outputs'] != outputs:
                raise ValueError(f'Completed stage artifacts changed: {name}')
            continue
        if previous and previous.get('inputs') != inputs:
            raise ValueError(f'Interrupted stage inputs changed: {name}')
        _checkpoint_digests(state, inputs)
        owner, environment = owned_environment()
        receipt = dict(status='running', inputs=inputs, process_owner=owner,
                       boot_id=boot_identity(),
                       invocations=previous.get('invocations', 0) + 1)
        state.update(status='running', active_stage=name)
        state.pop('error_type', None)
        state['stages'][name] = receipt
        atomic_json(journal, state)
        args = [arg.replace('{run}', str(output)) for arg in stage['args']]
        try:
            code = run_command([sys.executable, '-m', 'harness.cli', plan['track'],
                                stage['command'], *args], timeout=stage['timeout_seconds'],
                               log=output / f'{name}.log', cwd=output,
                               owner=owner, environment=environment)
            if code:
                raise RuntimeError(f'Workflow stage {name} exited {code}')
            outputs = {path: _artifact_sha256(output, path, typed=typed)
                       for path in stage['outputs']}
            _verify_checkpointed_artifacts(output, state)
            receipt.update(status='complete', outputs=outputs)
            atomic_json(journal, state)
        except BaseException as error:
            receipt.update(status='interrupted' if isinstance(error, KeyboardInterrupt)
                           else 'failed', error_type=type(error).__name__)
            cleanup_failed_command(owner, receipt, error)
            state.update(status=receipt['status'])
            atomic_json(journal, state)
            raise


def _submit_export(output, relative, state, journal, provider_urls, public_report_request):
    from harness.results import ResultsClient, SubmissionError
    from harness.results.cli import read_report

    report = read_report(_artifact(output, relative))
    _verify_checkpointed_artifacts(output, state)
    client = ResultsClient()
    if 'submission' not in state:
        state['submission'] = client.submit(
            report, provider_urls, public_report_request=public_report_request)
        state['status'] = 'waiting_for_review'
        atomic_json(journal, state)
    status = client.status(state['submission']['number'], verify_published=True,
                           expected_report=report)
    state['submission'] = status
    if status['state'] == 'closed':
        raise SubmissionError(f"Result PR closed without merge: {status['url']}")
    if status.get('published'):
        state['status'] = 'complete'
    elif status['state'] == 'open':
        state['status'] = 'waiting_for_review'
    else:
        state['status'] = 'waiting_for_deployment'


def _checkpoint_digests(state: dict, inputs: dict | None = None) -> dict[str, str]:
    expected = dict(inputs or {})
    for receipt in state['stages'].values():
        for kind in ('inputs', 'outputs'):
            for relative, digest in receipt.get(kind, {}).items():
                if relative in expected and expected[relative] != digest:
                    raise ValueError(f'Checkpointed workflow artifacts changed: {relative}')
                expected[relative] = digest
    return expected


def _verify_checkpointed_artifacts(output: Path, state: dict) -> None:
    for relative, digest in _checkpoint_digests(state).items():
        if _artifact_sha256(output, relative,
                            typed=state['schema'] == 'webstone_workflow_state/2') != digest:
            raise ValueError(f'Checkpointed workflow artifacts changed: {relative}')


def main() -> None:
    from harness.results.cli import provider_urls_from_args

    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--profile', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--publish', action='store_true')
    parser.add_argument('--submit-results', action='store_true',
                        help='Submit the final export for review and verify deployment on resume')
    parser.add_argument('--provider-url', action='append', default=[], metavar='ID=HTTPS_URL')
    parser.add_argument('--public-report-request', help='Public report link authorization')
    args = parser.parse_args()

    try:
        state = execute(args.profile, args.output, publish=args.publish,
                        submit_results=args.submit_results,
                        provider_urls=provider_urls_from_args(args.provider_url),
                        public_report_request=args.public_report_request)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(state))
    if state['status'] != 'complete':
        raise SystemExit(3)
