"""Prepare the Lexmount saving tool for parent-dispatched, fresh Codex subagents."""

import argparse
import fcntl
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from harness.benchmark_execution import ExecutionPolicy, assess_execution
from harness.data_home import data_home as configured_home
from harness.process_ownership import cleanup_runtime
from harness.record_io import file_sha256, json_bytes, load_jsonl, read_json
from harness.reporting.publication import atomic_write
from harness.runtime_env import ROOT, repository_env
from harness.web_fetch.config import add_run_arguments, load_dataset
from harness.web_fetch.providers.codex import (
    _BRIDGE,
    LEXMOUNT_CLI_PROMPT,
    capture_event,
)
from lexbench_webfetch.scoring import load_list_reference

_ENDPOINT = "https://api.lexmount.com"
_CAPTURE_TIMEOUT_SECONDS = 300
_METHOD = "codex-lexmount-official-cli"
_RUN_BINDING = ROOT / "runs/.lexmount-active-run.json"


def receipt_caller_script(command):
    return ('// @exec: {"yield_time_ms":300000,"max_output_tokens":100}\n'
            'let r = await tools.exec_command({cmd:' + json.dumps(command) +
            ',sandbox_permissions:"require_escalated",'
            'justification:"Fetch the assigned URL once and save its response for this authorized benchmark",'
            'yield_time_ms:30000,max_output_tokens:100});\nlet output = r.output || "";\n'
            'while (r.session_id) { r = await tools.write_stdin({session_id:r.session_id,'
            'yield_time_ms:30000,max_output_tokens:100}); output += r.output || ""; }\ntext(output);')


def _receipt_value(terminal):
    outputs = terminal.get('tool_outputs', [])
    value = outputs[0] if len(outputs) == 1 else None
    if isinstance(value, list):
        value = [block for block in value if not (isinstance(block, dict)
                 and set(block) == {'type', 'text'}
                 and block['type'] in ('text', 'input_text') and block['text'] == '')]
    # Code Mode supplies a fixed completion header alongside text() output.
    if isinstance(value, list) and len(value) == 2:
        block = value[0]
        header = block.get('text', '') if isinstance(block, dict) else ''
        if (isinstance(block, dict) and set(block) == {'type', 'text'}
                and block['type'] in ('text', 'input_text')
                and re.fullmatch(r'Script completed\nWall time [\d.]+ seconds\nOutput:\n', header)):
            value = value[1:]
    try:
        for _ in range(5):
            if isinstance(value, str):
                value = json.loads(value)
            elif isinstance(value, list) and len(value) == 1:
                block = value[0]
                value = (block.get('text') if isinstance(block, dict)
                         and set(block) == {'type', 'text'}
                         and block['type'] in ('text', 'input_text') else None)
            elif isinstance(value, dict) and 'content' in value:
                value = value['content'] if set(value) <= {'content', 'isError'} else None
            else:
                break
    except (ValueError, TypeError, AttributeError):
        value = None
    return value


def receipt_protocol_issues(terminal, caller_script, *, model=None, effort=None):
    """Validate the complete caller trace, rather than a filtered tool count."""
    issues = []
    calls = terminal.get('calls', [])
    if (len(calls) != 1 or (calls[0].get('name') or '').split('.')[-1] != 'exec'
            or not isinstance(calls[0].get('input'), str)
            or calls[0]['input'].strip() != caller_script.strip()):
        issues.append('expected_one_frozen_capture_script')
    value = _receipt_value(terminal)
    if not (isinstance(value, dict) and set(value) == {'status', 'path'}
            and value['status'] in ('saved', 'failed') and isinstance(value['path'], str) and value['path']):
        issues.append('expected_only_final_status_and_path')
    if terminal.get('final_text') or terminal.get('assistant_messages'):
        issues.append('unexpected_final_message')
    usage = terminal.get('usage') or {}
    counters = ('input_tokens', 'cached_input_tokens', 'output_tokens', 'total_tokens')
    complete_usage = (isinstance(usage, dict)
                      and all(type(usage.get(k)) is int and usage[k] >= 0 for k in counters)
                      and usage['cached_input_tokens'] <= usage['input_tokens']
                      and usage['total_tokens'] == usage['input_tokens'] + usage['output_tokens'])
    if terminal.get('terminal_type') != 'task_complete' or not complete_usage:
        issues.append('missing_terminal_usage')
    if terminal.get('provider_invocations') != 1 or terminal.get('capture_invocations') != 1:
        issues.append('expected_one_capture_and_provider_invocation')
    if model is not None or effort is not None:
        contexts = terminal.get('caller_contexts', [])
        if not contexts or any(c.get('model') != model or c.get('effort') != effort for c in contexts):
            issues.append('unexpected_caller_model_or_effort')
    if ((terminal.get('http_status') or {}).get('cleanup_complete') is False
            or terminal.get('capture_kind') == 'cli' and terminal.get('cleanup_complete') is not True):
        issues.append('incomplete_process_cleanup')
    return issues


def _capture_cleanup_complete(events):
    cleanup = [event for event in events if event.get('event') == 'group_cleanup_finished']
    return len(cleanup) == 1 and cleanup[0].get('complete') is True


def _session_events(contents, *, live=False):
    """JSONL is delimited by LF; a live writer may leave its last record partial."""
    if isinstance(contents, bytes):
        try:
            contents = contents.decode('utf-8')
        except UnicodeDecodeError as error:
            if live and error.end == len(contents) and error.reason == 'unexpected end of data':
                return None
            raise
    lines = contents.split('\n')
    events = []
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            if live and index == len(lines) - 1 and not contents.endswith('\n'):
                return None
            raise
        if not isinstance(event, dict):
            raise ValueError('Expected a session JSONL object')
        events.append(event)
    return events


def _trace_terminal(events):
    payloads = [e for e in events if e['type'] == 'event_msg']
    final = next((e for e in reversed(payloads) if e.get('payload', {}).get('type')
                  in ('task_complete', 'turn_aborted')), None)
    if final is None:
        return None
    usage = next((e['payload']['info'].get('total_token_usage') for e in reversed(payloads)
                  if e['payload'].get('type') == 'token_count' and e['payload'].get('info')), None)
    contexts = [e['payload'] for e in events if e['type'] == 'turn_context']
    items = [e['payload'] for e in events if e['type'] == 'response_item']
    calls = [p for p in items if p.get('type', '').endswith('_call')]
    messages = [p for p in items if p.get('type') == 'message' and p.get('role') == 'assistant'
                and any(block.get('text', '').strip() for block in p.get('content', []))]
    started = next((e for e in events if e.get('payload', {}).get('type') == 'task_started'), events[0])
    return dict(session_id=events[0]['payload']['id'], terminal_type=final['payload']['type'],
                ended_at=final['timestamp'], session_started_at=started['timestamp'], usage=usage,
                model=contexts[-1].get('model') if contexts else None,
                effort=contexts[-1].get('effort') if contexts else None,
                caller_contexts=[{'model': c.get('model'), 'effort': c.get('effort')} for c in contexts],
                final_text=final['payload'].get('last_agent_message', ''),
                assistant_messages=messages,
                calls=[{'name': p.get('name'), 'input': p.get('input', p.get('arguments'))} for p in calls],
                tool_outputs=[p['output'] for p in items if p.get('type')
                              in ('function_call_output', 'custom_tool_call_output')])


def _verified_terminal(root, row, terminal):
    """Rebuild caller evidence from its immutable trace at the scoring boundary."""
    relative = Path(terminal.get('session_snapshot', ''))
    if relative.is_absolute() or '..' in relative.parts or not relative.parts:
        raise ValueError('Invalid retained subagent trace path')
    path = root
    for part in relative.parts:
        path = path / part
        if path.is_symlink():
            raise ValueError('Symlinked retained subagent trace')
    if not path.is_file() or file_sha256(path) != terminal.get('session_snapshot_sha256'):
        raise ValueError('Retained subagent trace integrity failure')
    events = _session_events(path.read_text(encoding="utf-8"))
    actual = _trace_terminal(events)
    spawn = events[0].get('payload', {}).get('source', {}).get('subagent', {}).get('thread_spawn', {})
    if actual is None or spawn.get('agent_path') != '/root/' + row['agent']:
        raise ValueError('Retained subagent trace identity mismatch')
    for key, value in actual.items():
        # Older receipts did not project messages; derive them from the trace now.
        if key == 'assistant_messages' and key not in terminal:
            continue
        if terminal.get(key) != value:
            raise ValueError('Retained subagent trace projection mismatch: ' + key)
    return {**terminal, **actual}


def subagent_tool_main(argv):
    """Prepare the MCP transport; actual agents are dispatched by the parent chat."""
    parser = argparse.ArgumentParser(description=subagent_tool_main.__doc__)
    parser.add_argument(
        "operation", choices=("setup-tool", "bind-tool", "admit-tool", "reserve-tool"),
    )
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--webfetch-cli", type=Path)
    parser.add_argument("--url")
    parser.add_argument("--case-id")
    parser.add_argument("--preflight", type=Path)
    add_run_arguments(parser, 'profile')
    args = parser.parse_args(argv)
    data_home = configured_home()
    root = args.run.resolve()
    if root.parent != data_home / "experiments":
        parser.error("Use a new Lexmount experiment under the configured data home")
    os.umask(0o077)
    if args.operation == "setup-tool":
        if args.webfetch_cli is None or args.profile is None:
            parser.error("--webfetch-cli and --profile are required")
        executable = args.webfetch_cli.resolve()
        binary_sha256 = file_sha256(executable)
        credentials = repository_env()
        if not all(credentials.get(k) for k in ("LEXMOUNT_API_KEY", "LEXMOUNT_PROJECT_ID")):
            raise ValueError("Missing repository credentials")
        inputs = _freeze_inputs(root, args.profile)
        (root / "dispatch").mkdir()
        binary = root / "private_artifacts/bin/webfetch-cli"
        binary.parent.mkdir(parents=True)
        shutil.copy2(executable, binary)
        executable = binary
        atomic_write(root / "contract.json", json_bytes({
            "mode": "lexmount-dispatch", "executable": str(executable), "endpoint": _ENDPOINT,
            "cleanup_runtime": cleanup_runtime(),
            **inputs,
            "cli_sha256": binary_sha256, "bridge_sha256": file_sha256(_BRIDGE),
            "content_scope": "full", "score_scope": "full", "retries": 0,
            "formal_collection_admitted": False,
            "prompt": LEXMOUNT_CLI_PROMPT,
            "prompt_sha256": hashlib.sha256(LEXMOUNT_CLI_PROMPT.encode()).hexdigest(),
        }))
        print(json.dumps({"run": str(root), "command": shutil.which("node"),
                          "args": [str(_BRIDGE), "--bound-dispatch", str(ROOT / ".env")]}))
        return
    contract_file = root / 'contract.json'
    contract = read_json(contract_file)
    if (contract["mode"] != "lexmount-dispatch"
            or contract["bridge_sha256"] != file_sha256(_BRIDGE)
            or contract["cli_sha256"] != file_sha256(Path(contract["executable"]))):
        raise ValueError("The frozen tool identity changed")
    if 'dataset' not in contract:
        binding_root = root / 'input-binding'
        if args.profile is not None:
            if args.operation != 'bind-tool':
                parser.error('Bind legacy inputs with bind-tool --profile first')
            profile = read_json(args.profile)
            if profile.get('timeout_seconds', _CAPTURE_TIMEOUT_SECONDS) != contract.get('timeout_seconds', _CAPTURE_TIMEOUT_SECONDS):
                raise ValueError('Legacy input binding must preserve the capture deadline')
            if contract['formal_collection_admitted']:
                plan = read_json(root / 'execution-plan.json')
                if (profile.get('execution_policy') != plan['execution_policy']
                        or profile.get('wall_time_budget_seconds', 14400) != plan['wall_time_budget_seconds']):
                    raise ValueError('Legacy input binding must preserve the admitted execution policy and budget')
            inputs = _freeze_inputs(binding_root, args.profile,
                                    expected_dataset_sha256=contract['dataset_sha256'])
            contract = {**contract, **inputs,
                'dataset': 'input-binding/' + inputs['dataset'],
                'profile': 'input-binding/' + inputs['profile'],
                'original_contract_sha256': file_sha256(contract_file)}
            atomic_write(binding_root / 'contract.json', json_bytes(contract))
        elif not (binding_root / 'contract.json').is_file():
            raise ValueError('Legacy dispatch inputs require bind-tool --profile with the original dataset hash')
        else:
            contract = read_json(binding_root / 'contract.json')
        contract_file = binding_root / 'contract.json'
    elif args.profile is not None:
        parser.error('--profile selects inputs only during setup-tool')
    dataset = _run_dataset(root, contract)
    metadata_root = contract_file.parent
    if args.operation == "admit-tool":
        if args.preflight is None or contract["formal_collection_admitted"]:
            parser.error("A new run and --preflight receipt are required")
        receipt = read_json(args.preflight)
        if receipt["bridge_sha256"] != file_sha256(_BRIDGE):
            raise ValueError("The preflight bridge identity changed")
        normal = [r for r in receipt["results"] if not r["artificial_wait_control"]]
        if not receipt["active_agent_interruption_verified"] or len(normal) != contract['preflight_calls'] or not all(
            r["source"] == "subagent" and r["tool_calls"] == r["cli_invocations"] == 1
            and r["terminal_usage"] is not None for r in normal
        ):
            raise ValueError("Fresh-subagent preflight did not pass")
        atomic_write(metadata_root / "preflight.json", json_bytes(receipt))
        plan = {
            "execution_policy": contract['execution_policy'],
            "planned_calls": contract['cases'], "setup_seconds": 0,
            "wall_time_budget_seconds": contract['wall_time_budget_seconds'],
            "preflight": {k: receipt[k] for k in
                          ("completed_calls", "wall_seconds", "max_in_flight")},
        }
        plan["preflight"].update(evidence_path="preflight.json",
                                 evidence_sha256=file_sha256(metadata_root / "preflight.json"))
        assessment = assess_execution(plan, evidence_root=metadata_root)
        atomic_write(metadata_root / "execution-plan.json", json_bytes(plan))
        contract.update(formal_collection_admitted=True, execution_assessment=assessment,
                        plan_sha256=file_sha256(metadata_root / 'execution-plan.json'),
                        collection_sha256=file_sha256(Path(__file__)),
                        prompt=receipt["prompt_template"],
                        prompt_sha256=hashlib.sha256(receipt["prompt_template"].encode()).hexdigest(),
                        isolation=receipt["isolation"])
        atomic_write(contract_file, json_bytes(contract))
        print(json.dumps(assessment))
        return
    if args.operation == "bind-tool":
        if _RUN_BINDING.exists():
            previous = Path(read_json(_RUN_BINDING)["run"])
            if previous != root and any(
                read_json(record)["deadline"] > time.time() * 1000
                for record in (previous / "dispatch").glob("*.json")
            ):
                raise ValueError("The previously bound run still has unexpired reservations")
        atomic_write(_RUN_BINDING, json_bytes({"run": str(root)}))
        print(json.dumps({"run": str(root), "binding": str(_RUN_BINDING)}))
        return
    if not args.url or not args.case_id:
        parser.error("--url and --case-id are required")
    if read_json(_RUN_BINDING)["run"] != str(root):
        raise ValueError("The reservation directory must match the project tool binding")
    selected = dict(_inputs(dataset))
    if contract["formal_collection_admitted"]:
        if selected.get(args.case_id) != args.url:
            raise ValueError("The formal case ID and URL do not match the frozen dataset")
    elif args.url in selected.values():
        raise ValueError("Formal dataset URLs cannot be used for preflight")
    with (root / "run.lock").open("w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        rows = load_jsonl(root / "cases.jsonl") if (root / "cases.jsonl").exists() else []
        if any(row["case_id"] == args.case_id for row in rows):
            raise ValueError("This preflight case is already reserved; retries are disabled")
        if contract["formal_collection_admitted"]:
            pending = [r for r in rows if not (root / "private_artifacts/live-logs" /
                       r["slot"] / "terminal.json").exists()]
            if len(pending) >= contract['max_in_flight']:
                raise ValueError("The frozen worker admission limit is full")
        key = hashlib.sha256(args.url.encode()).hexdigest()
        reservation = root / "dispatch" / (key + ".json")
        if reservation.exists():
            old = read_json(reservation)
            if not contract["formal_collection_admitted"] or not (
                root / "private_artifacts/live-logs" / old["slot"] / "terminal.json"
            ).exists():
                raise ValueError("This URL is already reserved; retries are disabled")
        slot = uuid4().hex
        (root / slot).mkdir()
        private = root / "private_artifacts" / slot
        (private / "work").mkdir(parents=True)
        events = root / "private_artifacts/live-logs" / slot / "events.jsonl"
        events.parent.mkdir(parents=True)
        capture_event(events, "reserved")
        row = {"case_id": args.case_id, "method": _METHOD, "slot": slot,
               "answer_path": f"{slot}/answer.md",
               "scope": "formal" if contract["formal_collection_admitted"] else "preflight"}
        with (root / "cases.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        atomic_write(reservation, json_bytes({"url": args.url, "slot": slot,
                                  "deadline": int((time.time() + contract['timeout_seconds']) * 1000)}))
        print(json.dumps(row))


def _inputs(dataset):
    from harness.web_fetch.reference_inputs import input_tree
    _, cases = load_dataset(dataset, content_scope="full", scoring_scope="full")
    selected = [(case.id, case.url) for case in cases]
    if not selected or len({identifier for identifier, _ in selected}) != len(selected):
        raise ValueError('Collection requires a nonempty unique task population')
    reference_root = input_tree(dataset, 'list-references').parent
    for case in cases:
        load_list_reference(case, reference_root)
    return selected


def _freeze_inputs(root, profile_path, *, wall_time_budget_seconds=None, expected_dataset_sha256=None):
    """Freeze an explicitly selected dataset and references through shared owners."""
    from harness.safety import reject_evidence_symlinks
    from harness.web_fetch.artifacts import materialize_task_references
    from harness.web_fetch.reference_inputs import input_tree, read_dataset_bytes
    from harness.web_fetch.storage import frozen_input_bindings

    profile_path = profile_path.resolve()
    profile = read_json(profile_path)
    if profile.get('schema') != 'webfetch_subagent_collection/1':
        raise ValueError('Expected a webfetch_subagent_collection/1 profile')
    if expected_dataset_sha256 is not None and profile['dataset_sha256'] != expected_dataset_sha256:
        raise ValueError('Legacy dataset binding differs from the original contract hash')
    if profile.get('content_scope', 'full') != 'full' or profile.get('score_scope', 'full') != 'full':
        raise ValueError('Receipt-only collection requires full content and scoring scopes')
    dataset = profile_path.parent / profile['dataset']
    reject_evidence_symlinks(dataset)
    raw = read_dataset_bytes(dataset)
    if hashlib.sha256(raw).hexdigest() != profile['dataset_sha256']:
        raise ValueError('Selected dataset hash differs from the profile')
    selected = _inputs(dataset)
    policy = ExecutionPolicy.from_dict(profile['execution_policy'])
    if policy.max_in_flight > min(len(selected), *policy.resources.values()):
        raise ValueError('Single-method concurrency exceeds its task or resource capacity')
    timeout = profile.get('timeout_seconds', _CAPTURE_TIMEOUT_SECONDS)
    budget = profile.get('wall_time_budget_seconds', 14400)
    if wall_time_budget_seconds is not None and wall_time_budget_seconds != budget:
        raise ValueError('The execution budget must match the frozen profile')
    if (type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= _CAPTURE_TIMEOUT_SECONDS
            or type(budget) not in (int, float) or not math.isfinite(budget) or budget <= 0):
        raise ValueError('Declare a positive budget and a capture deadline of at most 300 seconds')
    caller = {key: profile.get(key, default) for key, default in
              (('model', 'gpt-6-luna'), ('reasoning_effort', 'medium'))}
    if any(not isinstance(value, str) or not value.strip() for value in caller.values()):
        raise ValueError('Declare the caller model and reasoning effort')
    root.parent.mkdir(parents=True, exist_ok=True)
    root.mkdir(exist_ok=False)
    inputs = root / 'inputs'
    inputs.mkdir()
    atomic_write(inputs / 'dataset.json', raw)
    materialize_task_references(inputs, {name: input_tree(dataset, name)
        for name in ('sources', 'list-references')}, [identifier for identifier, _ in selected])
    if _inputs(inputs / 'dataset.json') != selected:
        raise ValueError('Frozen task population differs from the selected dataset')
    frozen_profile = {**profile, **caller, 'dataset': 'inputs/dataset.json',
        'timeout_seconds': timeout, 'wall_time_budget_seconds': budget}
    atomic_write(root / 'profile.json', json_bytes(frozen_profile))
    return dict(dataset='inputs/dataset.json', profile='profile.json', dataset_sha256=profile['dataset_sha256'],
        frozen_inputs=frozen_input_bindings(inputs), profile_sha256=file_sha256(root / 'profile.json'),
        cases=len(selected), execution_policy=profile['execution_policy'],
        max_in_flight=policy.max_in_flight, preflight_calls=policy.max_in_flight,
        timeout_seconds=timeout, wall_time_budget_seconds=budget, **caller)


def _run_dataset(root, contract):
    """Read only the run's explicit input binding; never reconstruct a historical path."""
    from lexbench_webfetch.paths import contained_path
    from harness.web_fetch.storage import frozen_input_bindings
    if (contract.get('original_contract_sha256') is not None
            and file_sha256(root / 'contract.json') != contract['original_contract_sha256']):
        raise ValueError('Original legacy collection contract changed')
    if contract.get('frozen_inputs') is not None:
        dataset = contained_path(root, contract['dataset'], reject_symlinks=True)
        if (file_sha256(contained_path(root, contract.get('profile', 'profile.json'), reject_symlinks=True)) != contract['profile_sha256']
                or frozen_input_bindings(dataset.parent) != contract['frozen_inputs']):
            raise ValueError('Frozen collection inputs changed')
    else:
        # Historical runs already name their dataset; their measured bytes stay immutable.
        dataset = Path(contract['dataset'])
    if file_sha256(dataset) != contract['dataset_sha256']:
        raise ValueError('Frozen collection inputs changed')
    return dataset


def _capture_persistence_issue(work, contract):
    """Separate incomplete capture persistence from ordinary product outcomes."""
    names = ('called', 'events.jsonl', 'terminal.json', 'status.json', 'error.json',
             'answer.md', 'debug.log', 'response.bin')
    if any((work / name).is_symlink() for name in names):
        return 'symlinked_capture_evidence'
    terminal = (work / 'terminal.json').is_file()
    journal = work / 'events.jsonl'
    try:
        raw = journal.read_bytes() if journal.is_file() else b''
        if not terminal:
            raw = raw[:raw.rfind(b'\n')+1]
        events = _session_events(raw)
    except (ValueError, UnicodeDecodeError, OSError):
        return 'unreadable_capture_journal'
    if any(event.get('event') == 'tool_error' for event in events):
        return 'capture_finalization_failed'
    complete = any(event.get('event') == 'receipt_sent' for event in events)
    api = contract['mode'] == 'lexmount-api-receipt'
    if api and (work / 'error.json').is_file():
        try:
            if read_json(work / 'error.json').get('persistence_failed') is True:
                return 'capture_storage_failed'
        except (OSError, ValueError, AttributeError):
            if terminal or complete:
                return 'unreadable_transport_error_evidence'
    if not terminal and not complete:
        return None
    if not complete:
        return 'missing_terminal_journal'
    started = 'api_started' if api else 'client_started'
    if any(sum(event.get('event') == name for event in events) != 1 for name in ('tool_called', started)):
        return 'incomplete_capture_invocation_evidence'
    if not (work / 'called').is_file():
        return 'missing_capture_claim'
    response = work / ('response.bin' if api else 'answer.md')
    status_path = work / 'status.json'
    try:
        if status_path.is_file():
            status = read_json(status_path)
            # Admission checks durable completion; offline aggregation verifies full hashes.
            if (not response.is_file() or type(status['bytes']) is not int
                    or response.stat().st_size != status['bytes']
                    or not isinstance(status['sha256'], str)
                    or not re.fullmatch('[a-f0-9]{64}', status['sha256'])):
                return 'saved_response_persistence_incomplete'
            if api:
                if type(status['status']) is not int:
                    return 'invalid_http_completion_status'
            elif ('code' not in status or not (work / 'debug.log').is_file()
                  or not _capture_cleanup_complete(events)):
                return 'incomplete_cli_persistence'
        elif api and not response.exists():
            code = read_json(work / 'error.json')['code']
            if not isinstance(code, str) or not code:
                return 'invalid_transport_error_evidence'
        else:
            return 'missing_capture_completion_status'
    except (OSError, ValueError, KeyError, TypeError):
        return 'unreadable_capture_completion_evidence'
    if terminal and contract.get('receipt_protocol'):
        try:
            receipt = _receipt_value(read_json(work / 'terminal.json'))
            if not isinstance(receipt, dict) or receipt.get('status') not in ('saved', 'failed'):
                return 'unreadable_terminal_receipt'
            if receipt['status'] == 'failed' and status_path.is_file():
                if api:
                    error = read_json(work / 'error.json')
                    if error.get('persistence_failed') is not False:
                        return 'unexplained_capture_receipt_failure'
                elif status['code'] == 0 and not (status.get('deadline_exceeded') or any(
                        event.get('event') == 'capture_deadline_exceeded' for event in events)):
                    return 'unexplained_capture_receipt_failure'
        except (OSError, ValueError, TypeError, AttributeError):
            return 'unreadable_terminal_receipt_evidence'
    return None


def _acquisition_quarantine(root, rows, contract):
    from lexbench_webfetch.paths import contained_path
    marker = contained_path(root, 'acquisition-quarantine.json', reject_symlinks=True)
    if marker.exists():
        return read_json(marker)
    for row in rows:
        work = contained_path(root, row['slot'], reject_symlinks=True)
        reason = _capture_persistence_issue(work, contract)
        if reason is None:
            continue
        state = dict(schema='webfetch_acquisition_quarantine/1', slot=row['slot'],
                     case_id=row.get('case_id'), reason=reason, recorded_at=time.time())
        try:
            with marker.open('x', encoding='utf-8') as stream:
                stream.write(json.dumps(state)+'\n'); stream.flush(); os.fsync(stream.fileno())
        except FileExistsError:
            return read_json(marker)
        return state
    return None


def api_collection_main(argv):
    """Collect receipt-only provider responses through fresh parent-spawned subagents."""
    parser = argparse.ArgumentParser(description=api_collection_main.__doc__)
    parser.add_argument('operation', choices=tuple(
        f'{provider}-{operation}' for provider in ('api', 'moli', 'cli')
        for operation in ('init', 'reserve', 'sync', 'admit', 'score')))
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--url')
    parser.add_argument('--binary', type=Path)
    parser.add_argument('--binary-sha256')
    add_run_arguments(parser, 'profile')
    parser.add_argument('--wall-time-budget-seconds', type=int)
    parser.add_argument('--jobs', type=int, default=1)
    args = parser.parse_args(argv)
    local = args.operation.startswith('moli-')
    official = args.operation.startswith('cli-')
    markdown = local or official
    expected_mode = 'moli-cli-receipt' if local else 'lexmount-cli-receipt' if official else 'lexmount-api-receipt'
    operation = 'api-' + args.operation.split('-', 1)[1]
    root = args.run.resolve()
    home = configured_home()
    if root.parent != home / 'experiments':
        parser.error('Use a fresh experiment under the data home')
    os.umask(0o077)
    if operation == 'api-init':
        if args.profile is None:
            parser.error('--profile is required for initialization')
        if not local and not all(repository_env().get(k) for k in ('LEXMOUNT_API_KEY', 'LEXMOUNT_PROJECT_ID')):
            raise ValueError('Missing repository credentials')
        if markdown and (args.binary is None or not args.binary_sha256 or
                      file_sha256(args.binary) != args.binary_sha256):
            raise ValueError('Bind the exact executable and SHA-256')
        inputs = _freeze_inputs(root, args.profile, wall_time_budget_seconds=args.wall_time_budget_seconds)
        contract = dict(mode='lexmount-api-receipt', endpoint=_ENDPOINT,
                        request={'extract': {'url': '{url}', 'options': {'engine_preference': 'auto'}}},
                        **inputs,
                        bridge=str(_BRIDGE), bridge_sha256=file_sha256(_BRIDGE),
                        collection_sha256=file_sha256(Path(__file__)),
                        retries=0, fork_turns='none',
                        content_scope='full', score_scope='full', admitted=False,
                        transport='one frozen functions.exec script; model waits up to 300 seconds for its final receipt',
                        receipt_protocol='single_blocking_script_v1', caller_wait_ms=300000,
                        output='unaltered complete HTTP response bytes; receipt only to subagent',
                        scoring='after the declared cohort terminates; shared native API projection and score_attempt',
                        plan_changes=['direct API with explicit auto replaces default CLI Markdown',
                                      'native API fields replace CLI Markdown as scoring input',
                                      'capture bridge waits and saves bytes before its only receipt'])
        if markdown:
            contract.update(mode='moli-cli-receipt' if local else 'lexmount-cli-receipt', executable=str(args.binary.resolve()),
                            binary_sha256=args.binary_sha256, cleanup_runtime=cleanup_runtime(),
                            request={'argv': ['fetch', '--dump', 'markdown', '--log-level', 'debug', '{url}'] if local
                                     else ['extract', '--url', '{url}']},
                            endpoint=None if local else _ENDPOINT,
                            output='complete native Markdown stdout; receipt only to subagent',
                            scoring='after the declared cohort terminates; shared score_attempt and task predicate',
                            plan_changes=['local Moli defaults; explicit Markdown and debug only'] if local else
                                         ['official CLI defaults; single-script receipt-only transport'])
        from harness.web_fetch.native_projection import native_projection_policy
        if not markdown:
            contract['native_projection_policy'] = native_projection_policy('lexmount')
        atomic_write(root / 'contract.json', json_bytes(contract))
        from lexbench_webfetch.scoring import SCORING_SOURCE_FILES, SCORING_SOURCE_SHA256
        snapshots = root / 'private_artifacts/scoring-source'
        snapshots.mkdir(parents=True)
        for source in SCORING_SOURCE_FILES:
            shutil.copyfile(source, snapshots / source.name)
        atomic_write(root / 'scoring-contract.json', json_bytes(dict(
            scoring_source_sha256=SCORING_SOURCE_SHA256,
            source_files={source.name: file_sha256(source) for source in SCORING_SOURCE_FILES},
            phase='frozen_before_collection')))
        print(json.dumps({'run': str(root), 'cases': contract['cases'], 'admitted': False,
            'caller': {'tool': 'functions.exec', 'wait_ms': 300000, 'intermediate_model_returns': False,
                'model': contract['model'], 'reasoning_effort': contract['reasoning_effort'], 'fork_turns':'none'}}))
        return
    contract = read_json(root / 'contract.json')
    if contract.get('mode') != expected_mode:
        raise ValueError('Collection command prefix does not match the frozen run mode')
    dataset = _run_dataset(root, contract)
    if args.profile is not None:
        parser.error('--profile selects inputs only during initialization')
    if (args.wall_time_budget_seconds is not None and 'wall_time_budget_seconds' in contract
            and args.wall_time_budget_seconds != contract['wall_time_budget_seconds']):
        parser.error('The execution budget must match the frozen profile')
    if operation != 'api-score' and markdown and file_sha256(Path(contract['executable'])) != contract['binary_sha256']:
        raise ValueError('Frozen executable changed')
    if ((operation != 'api-score' and (file_sha256(_BRIDGE) != contract['bridge_sha256']
            or file_sha256(Path(__file__)) != contract['collection_sha256']))
            or file_sha256(dataset) != contract['dataset_sha256']):
        raise ValueError('Frozen collection inputs changed')
    manifest = root / 'cases.jsonl'
    rows = load_jsonl(manifest) if manifest.exists() else []
    if operation == 'api-reserve':
        if contract.get('receipt_protocol') and any(
                read_json(root/r['slot']/'terminal.json').get('protocol_issues', ['missing_protocol_audit'])
                for r in rows if (root/r['slot']/'terminal.json').exists()):
            raise ValueError('Caller protocol failed; stop admission and preserve completed calls')
        if _acquisition_quarantine(root, rows, contract):
            raise ValueError('Acquisition quarantined after capture persistence failure; preserve completed calls')
        if sum(not (root / r['slot'] / 'terminal.json').exists() for r in rows) >= contract.get('max_in_flight', 2):
            raise ValueError('Frozen worker admission limit is full')
        selected = _inputs(dataset)
        if args.url:
            if contract['admitted'] or args.url in dict(selected).values():
                raise ValueError('Preflight must use an outside-cohort URL before admission')
            case_id, url, scope = 'preflight-' + uuid4().hex, args.url, 'preflight'
        else:
            if not contract['admitted']:
                raise ValueError('Formal collection is not admitted')
            done = {r['case_id'] for r in rows if r['scope'] == 'formal'}
            available = [(k, v) for k, v in selected if k not in done]
            if not available:
                print(json.dumps({'remaining': 0})); return
            case_id, url = available[0]; scope = 'formal'
        slot = uuid4().hex
        work = root / slot
        work.mkdir()
        agent = ('moli_' if local else 'lx_cli_' if official else 'lx_api_') + slot
        command = shlex.join([shutil.which('node'), str(_BRIDGE), str(work),
                    *(['--moli-url', url] if local else [str(ROOT / '.env'), '--invoke-url', url])])
        caller_script = receipt_caller_script(command)
        prompt = ('This is a silent benchmark capture task. Your only model tool call must be functions.exec. '
                  'After its final receipt, finish immediately with an empty final response. '
                  'Never use collaboration.send_message or another communication tool; do not report to the parent. '
                  'Copy the complete script below exactly, including its pragma. Do not read response files.\n'
                  + caller_script)
        deadline = int((time.time()+contract['timeout_seconds'])*1000)
        atomic_write(work / 'contract.json', json_bytes(dict(mode='moli-cli' if local else 'lexmount-cli' if official else 'lexmount-api', url=url,
                    endpoint=contract['endpoint'], deadline=deadline,
                    answerPath=str(work/('answer.md' if markdown else 'response.bin')),
                    events=str(work/'events.jsonl'),
                    **(dict(executable=contract['executable'], binary_sha256=contract['binary_sha256'],
                            cleanup_runtime=contract['cleanup_runtime'],
                            answer=str(work/'answer.md'),
                            stderr=str(work/'debug.log')) if markdown else {}))))
        row = dict(case_id=case_id, url=url, scope=scope, slot=slot, agent=agent,
                   prompt=prompt, command=command, caller_script=caller_script, reserved_at=time.time(),
                   answer_path=slot+('/answer.md' if markdown else '/response.bin'))
        with manifest.open('a', encoding="utf-8") as stream:
            stream.write(json.dumps(row)+'\n'); stream.flush(); os.fsync(stream.fileno())
        print(json.dumps({'agent': agent, 'prompt': prompt, 'scope': scope, 'case_id': case_id,
            'model':contract['model'], 'reasoning_effort':contract['reasoning_effort'], 'fork_turns':'none'}))
        return
    if operation == 'api-sync':
        by_agent = {r['agent']: r for r in rows if not (root/r['slot']/'terminal.json').exists()}
        if by_agent:
            snapshots = root/'private_artifacts/subagent-sessions'
            sessions = [*snapshots.glob('*.jsonl'),
                        *(Path.home()/'.codex/sessions').glob('*/*/*/*.jsonl')]
            for session in sessions:
                with session.open('rb') as stream:
                    first = stream.readline()
                    if not any(name.encode() in first for name in by_agent):
                        continue
                    contents = first + stream.read()
                    events = _session_events(contents, live=session.parent != snapshots)
                if not events:
                    continue
                meta = events[0].get('payload', {})
                spawn = meta.get('source', {}).get('subagent', {}).get('thread_spawn', {})
                row = by_agent.get(spawn.get('agent_path', '').removeprefix('/root/'))
                if row is None: continue
                projected = _trace_terminal(events)
                if projected is None:
                    continue
                if __import__('datetime').datetime.fromisoformat(projected['ended_at'].replace('Z', '+00:00')).timestamp() < row['reserved_at']:
                    continue
                work = root/row['slot']
                result = dict(projected, agent=row['agent'], session_path=str(session),
                              started_at=row['reserved_at'], reserved_at=row['reserved_at'],
                              response_saved=(work/('answer.md' if markdown else 'response.bin')).is_file(),
                              http_status=read_json(work/'status.json') if (work/'status.json').exists() else None)
                capture = load_jsonl(work/'events.jsonl') if (work/'events.jsonl').exists() else []
                result.update(provider_invocations=sum(e['event'] in ('client_started','api_started') for e in capture),
                              capture_invocations=sum(e['event']=='tool_called' for e in capture))
                if markdown:
                    result.update(capture_kind='cli', cleanup_complete=_capture_cleanup_complete(capture))
                if contract.get('receipt_protocol'):
                    result['protocol_issues'] = receipt_protocol_issues(result, row['caller_script'],
                        model=contract['model'], effort=contract['reasoning_effort'])
                snapshots.mkdir(parents=True, exist_ok=True)
                snapshot_sha = hashlib.sha256(contents).hexdigest()
                snapshot = (session if session.parent == snapshots else
                            snapshots/(row['slot']+'-'+snapshot_sha[:16]+'.jsonl'))
                if not snapshot.exists():
                    with snapshot.open('xb') as stream:
                        stream.write(contents); stream.flush(); os.fsync(stream.fileno())
                if file_sha256(snapshot) != snapshot_sha:
                    raise ValueError('Retained subagent trace changed')
                result.update(session_snapshot=snapshot.relative_to(root).as_posix(),
                              session_snapshot_sha256=snapshot_sha)
                atomic_write(work/'terminal.json', json_bytes(result))
                by_agent.pop(row['agent'])
                if not by_agent:
                    break
        formal = [r for r in rows if r['scope']=='formal']
        preflight = [r for r in rows if r['scope']=='preflight']
        result = dict(reserved=len(formal), terminal=sum((root/r['slot']/'terminal.json').exists() for r in formal),
                      preflight_reserved=len(preflight),
                      preflight_terminal=sum((root/r['slot']/'terminal.json').exists() for r in preflight),
                      active=[r['agent'] for r in rows if not (root/r['slot']/'terminal.json').exists()])
        result['acquisition_quarantined'] = bool(_acquisition_quarantine(root, rows, contract))
        atomic_write(root/'summary.json', json_bytes(result)); print(json.dumps(result)); return
    if operation == 'api-admit':
        selected = [r for r in rows if r['scope']=='preflight']
        preflight = [read_json(root/r['slot']/'terminal.json') for r in selected]
        inherited = [r for r in rows if r['scope']=='formal' and r.get('inherited_source')]
        if any(r['scope']=='formal' and not r.get('inherited_source') for r in rows):
            raise ValueError('Formal calls cannot precede preflight admission')
        if any(receipt_protocol_issues(read_json(root/r['slot']/'terminal.json'), r['caller_script'],
                model=contract['model'], effort=contract['reasoning_effort']) for r in inherited):
            raise ValueError('Inherited caller evidence does not satisfy the same protocol')
        protocol_failed = any(receipt_protocol_issues(terminal, row['caller_script'],
                              model=contract['model'], effort=contract['reasoning_effort'])
                              for row, terminal in zip(selected, preflight, strict=True))
        required_preflight = contract.get('preflight_calls', 2)
        maximum = contract.get('max_in_flight', 2)
        if contract['admitted'] or len(preflight)!=required_preflight or any(
            not r['response_saved'] or r['usage'] is None or r['final_text'] or
            r.get('protocol_issues', ['missing_protocol_audit']) or
            r['model'] != contract['model'] or r['effort'] != contract['reasoning_effort']
            for r in preflight) or protocol_failed:
            raise ValueError('Complete receipt-only preflight subagents are required')
        if _acquisition_quarantine(root, rows, contract):
            raise ValueError('Acquisition quarantined after capture persistence failure; preserve completed calls')
        elapsed = max(__import__('datetime').datetime.fromisoformat(r['ended_at'].replace('Z','+00:00')).timestamp()
                      for r in preflight)-min(r['started_at'] for r in preflight)
        receipt=dict(completed_calls=required_preflight, wall_seconds=elapsed, max_in_flight=maximum, results=preflight)
        atomic_write(root/'preflight.json', json_bytes(receipt))
        plan=dict(execution_policy=contract.get('execution_policy', {'purpose':'quality','max_in_flight':maximum,
                  'resources':{('local_moli_host' if local else 'lexmount_account'):{'capacity':maximum}}}),
                  planned_calls=contract['cases']-len(inherited),logical_cases=contract['cases'],
                  inherited_calls=len(inherited),setup_seconds=0,
                  wall_time_budget_seconds=contract.get('wall_time_budget_seconds', args.wall_time_budget_seconds or 14400),
                  preflight=dict(completed_calls=required_preflight,wall_seconds=elapsed,
                  max_in_flight=maximum,evidence_path='preflight.json',evidence_sha256=file_sha256(root/'preflight.json')))
        assessment=assess_execution(plan,evidence_root=root)
        atomic_write(root/'execution-plan.json', json_bytes(plan))
        contract.update(admitted=True,execution_assessment=assessment)
        atomic_write(root/'contract.json', json_bytes(contract));print(json.dumps(assessment));return
    if operation == 'api-score':
        print(json.dumps(score_collection(root, dataset, rows, contract, jobs=args.jobs)))
        return


def _score_record(arguments):
    from lexbench_webfetch.scoring import score_attempt
    record, case, root = arguments
    raw = (root / record['artifact_path']).read_bytes()
    record['metrics'] = score_attempt(case, raw, ok=record['ok'],
        status_code=record['status_code'], final_url=record['final_url'], title=record.get('title'),
        metadata=record['provider_metadata'], list_reference=load_list_reference(case, root),
        content_scope='full', scoring_scope='full')
    return record


def score_collection(root, dataset, rows, contract, *, jobs=1):
    """Publish one complete offline export atomically; captured calls stay immutable."""
    root = Path(root)
    if contract.get('frozen_inputs') is not None and Path(dataset).resolve() != _run_dataset(root, contract):
        raise ValueError('Scoring must use the run-frozen dataset')
    destination = root / 'scored'
    with (root / 'scoring.lock').open('a', encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if destination.exists() or destination.is_symlink():
            raise FileExistsError('Completed scoring export already exists')
        with tempfile.TemporaryDirectory(prefix='.scored-', dir=root) as staging:
            output = Path(staging) / 'export'
            result = _score_collection(root, dataset, rows, contract, jobs=jobs, output=output)
            output.rename(destination)
    return result


def _score_collection(root, dataset, rows, contract, *, jobs, output):
    """Validate and score saved CLI/API evidence without invoking a product."""
    from concurrent.futures import ProcessPoolExecutor
    from datetime import datetime
    from lexbench_webfetch.metrics import task_passed
    from lexbench_webfetch.scoring import SCORING_SOURCE_SHA256
    from harness.web_fetch.artifacts import materialize_task_references
    from harness.web_fetch.native_projection import (
        main_document_url_from_fetch_log, native_fetch_diagnostics,
    )
    from harness.web_fetch.providers.moli import _markdown_http_error_status, _moli_native_error_type
    from harness.web_fetch.reference_inputs import input_tree

    if type(jobs) is not int or not 1 <= jobs <= 8:
        raise ValueError('Offline scoring jobs must be between 1 and 8')
    frozen = read_json(root / 'scoring-contract.json')
    if frozen['scoring_source_sha256'] != SCORING_SOURCE_SHA256:
        raise ValueError('The pre-collection frozen scorer changed')
    formal = [row for row in rows if row['scope'] == 'formal']
    _, cases = load_dataset(dataset, content_scope='full', scoring_scope='full')
    if len(formal) != len(cases) or len({row['agent'] for row in formal}) != len(cases):
        raise ValueError('The complete unique subagent cohort is required before scoring')
    by_case = {row['case_id']: row for row in formal}
    if set(by_case) != {case.id for case in cases}:
        raise ValueError('The selected cohort differs from the frozen dataset')
    mode = contract.get('mode', 'moli-cli-receipt')
    api = mode == 'lexmount-api-receipt'
    if mode not in {'moli-cli-receipt', 'lexmount-cli-receipt', 'lexmount-api-receipt'}:
        raise ValueError('Unknown collection mode')
    if api:
        from harness.web_fetch.native_projection import native_projection_policy
        if contract.get('native_projection_policy') != native_projection_policy('lexmount'):
            raise ValueError('The frozen native API projection changed')
    verified = []
    for case in cases:
        row = by_case[case.id]
        work = root / row['slot']
        required = ('called', 'events.jsonl', 'terminal.json') if api else (
            'called', 'status.json', 'answer.md', 'debug.log', 'events.jsonl', 'terminal.json')
        if row['url'] != case.url or any(not (work / name).is_file() for name in required):
            raise ValueError('Missing completed call evidence: ' + case.id)
        for path in work.iterdir():
            if path.is_symlink():
                raise ValueError('Symlinked collection evidence')
        status = read_json(work / 'status.json') if (work / 'status.json').is_file() else None
        terminal = read_json(work / 'terminal.json')
        response = work / ('response.bin' if api else 'answer.md')
        if status is not None:
            if (not response.is_file() or response.stat().st_size != status['bytes']
                    or file_sha256(response) != status['sha256']):
                raise ValueError('Saved response integrity failure: ' + case.id)
        elif not api or response.exists() or not (work / 'error.json').is_file():
            raise ValueError('Missing completed call evidence: ' + case.id)
        events = load_jsonl(work / 'events.jsonl')
        if not api and not _capture_cleanup_complete(events):
            raise ValueError('Incomplete process cleanup evidence: ' + case.id)
        if sum(event['event'] == ('api_started' if api else 'client_started') for event in events) != 1:
            raise ValueError('Require exactly one actual Moli invocation' if not api
                             else 'Require exactly one actual API invocation')
        if terminal['terminal_type'] != 'task_complete' or not terminal.get('usage'):
            raise ValueError('Missing final subagent telemetry: ' + case.id)
        if contract.get('receipt_protocol') and receipt_protocol_issues(terminal, row['caller_script'],
                model=contract['model'], effort=contract['reasoning_effort']):
            raise ValueError('Receipt-only caller protocol violation: ' + case.id)
        if contract.get('receipt_protocol'):
            terminal = _verified_terminal(root, row, terminal)
            if receipt_protocol_issues(terminal, row['caller_script'],
                    model=contract['model'], effort=contract['reasoning_effort']):
                raise ValueError('Receipt-only caller protocol violation: ' + case.id)
        verified.append((case, row, work, status, terminal, events))
    if _acquisition_quarantine(root, formal, {**contract, 'mode':mode}):
        raise ValueError('Capture persistence failure quarantines this cohort; scoring export refused')
    output.mkdir(exist_ok=False)
    shutil.copy2(dataset, output / 'dataset.json')
    materialize_task_references(output, {name: input_tree(dataset, name)
        for name in ('sources', 'list-references')}, [case.id for case in cases])
    local = contract.get('mode', 'moli-cli-receipt') == 'moli-cli-receipt'
    provider = ('codex-lexmount-api-auto' if api else
                'codex-moli-local-default' if local else 'codex-lexmount-official-cli')
    prepared = []
    def timestamp(value):
        return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    for case, row, work, status, terminal, events in verified:
        receipt = _receipt_value(terminal) if contract.get('receipt_protocol') else None
        received = receipt is None or receipt['status'] == 'saved'
        artifact = Path('artifacts') / provider / case.id / ('answer.txt' if api else 'answer.md')
        start = terminal['session_started_at']
        elapsed = (timestamp(terminal['ended_at']) - timestamp(start)) * 1000
        receipts = [e for e in events if e['event'] == 'receipt_sent']
        metadata = dict(answer_format='plain_text' if api else 'markdown',
            subagent_id=terminal['session_id'], subagent_usage=terminal['usage'],
            full_subagent_lifecycle_ms=elapsed, retries_used=0,
            native_route_receipt={'transport_state': 'started',
                'interface': 'native-api' if api else 'local-moli-cli' if local else 'official-cli'},
            native_parameters=contract['request'])
        if receipt is not None:
            metadata['capture_receipt_status'] = receipt['status']
        fields = {'title': None, 'final_url': None}
        hashes = {}
        if api:
            from harness.web_fetch.native_projection import (
                native_answer_projection, project_native_answer, project_native_result_fields,
            )
            payload = None
            if status is not None:
                raw = (work / 'response.bin').read_bytes()
                try:
                    payload = json.loads(raw)
                except ValueError:
                    pass
            else:
                raw = b''
            parsed_status = status['status'] if status else None
            parsed = isinstance(payload, dict)
            declaration = native_answer_projection('lexmount', case, payload if parsed else {}, parsed_status)
            content, answer_fields = project_native_answer(payload if parsed else {}, declaration)
            fields = project_native_result_fields(payload if parsed else {}, declaration, request_url=case.url)
            metadata.update(answer_fields, api_invocations=1, native_answer_projection=declaration,
                api_http_status=parsed_status, raw_response_saved=status is not None,
                raw_response_sha256=status['sha256'] if status else None)
            for name in ('response.bin', 'status.json', 'error.json', 'events.jsonl'):
                source = work / name
                if source.is_file():
                    target = Path('private_artifacts') / provider / case.id / name
                    (output / target).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, output / target)
                    hashes[target.as_posix()] = file_sha256(output / target)
                    if name == 'response.bin':
                        metadata.update(raw_response_path=target.as_posix(), raw_response_bytes=len(raw))
            (output / artifact).parent.mkdir(parents=True, exist_ok=True)
            (output / artifact).write_bytes(content.encode('utf-8'))
            ok = received and parsed and status is not None and 200 <= parsed_status < 300 and bool(payload.get('result'))
            error_type = None if ok else 'api_error' if status else 'api_transport_error'
            error_message = None if ok else 'See the retained same-call API evidence.'
            if status:
                metadata['api_ms'] = status['elapsed_ms']
            else:
                metadata['api_transport_error'] = read_json(work / 'error.json')['code']
        else:
            debug = Path('private_artifacts') / provider / case.id / 'debug.log'
            for source, target in ((work / 'answer.md', artifact), (work / 'debug.log', debug)):
                (output / target).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, output / target)
            diagnostic = (output / debug).read_bytes()
            native_status, timed_out = native_fetch_diagnostics(diagnostic, case.url)
            raw = (output / artifact).read_bytes()
            parsed_status = native_status or _markdown_http_error_status(raw.decode('utf-8', 'replace'))
            exceeded = status.get('deadline_exceeded') or any(event['event'] == 'capture_deadline_exceeded' for event in events)
            ok = received and not exceeded and status['code'] == 0 and bool(raw.strip()) and not (parsed_status and parsed_status >= 400)
            fields['final_url'] = main_document_url_from_fetch_log(diagnostic, case.url)
            metadata.update(cli_invocations=1, native_readiness_timed_out=timed_out,
                binary_sha256=contract['binary_sha256'], diagnostic_log_path=debug.as_posix(),
                diagnostic_log_sha256=file_sha256(output / debug), diagnostic_log_bytes=len(diagnostic))
            metadata['moli_cli_ms' if local else 'lexmount_cli_ms'] = status['elapsed_ms']
            error_type = None if ok else _moli_native_error_type(diagnostic) if local else 'cli_error'
            error_message = None if ok else 'See the retained same-call CLI diagnostic log.'
        if not received and status is not None and (200 <= status['status'] < 300 if api else status['code'] == 0):
            error_type = 'capture_failed'
            error_message = 'The capture returned a failed terminal receipt; see the retained evidence.'
        hashes[artifact.as_posix()] = file_sha256(output / artifact)
        origin = row.get('inherited_source', {})
        metadata['inherited_capture'] = bool(origin)
        metadata['caller_implementation_sha256'] = (origin.get('collection_sha256') if origin
                                                   else contract.get('collection_sha256'))
        if origin:
            metadata['source_collection_contract_sha256'] = origin['contract_sha256']
        if row.get('caller_script'):
            metadata['caller_script_sha256'] = hashlib.sha256(row['caller_script'].encode()).hexdigest()
        if receipts:
            metadata['receipt_to_exit_ms'] = (timestamp(terminal['ended_at']) -
                timestamp(receipts[-1]['timestamp'])) * 1000
        if case.task_kind == 'file':
            metadata['file_evaluation'] = {'files': [], 'pass': False,
                'scope': 'returned_bytes_signature_length_sha256'}
        record = dict(attempt_id=row['slot'], provider=provider, provider_type='codex_native_subagent',
            case_id=case.id, case_name=case.name, category=case.category, url=case.url, run=1,
            started_at=start, completed_at=terminal['ended_at'], elapsed_ms=elapsed, ok=ok,
            status_code=parsed_status, **fields, error_type=error_type, error_message=error_message,
            artifact_path=artifact.as_posix(), artifact_sha256=hashes,
            provider_metadata=metadata, scoring={'mode': 'offline_initial_score',
                'source_sha256': SCORING_SOURCE_SHA256, 'original_output_sha256': status['sha256'] if status else None,
                'no_provider_calls': True})
        prepared.append((record, vars(case), output))
    executor = ProcessPoolExecutor(max_workers=jobs) if jobs > 1 else None
    try:
        scored = list(executor.map(_score_record, prepared) if executor
                      else map(_score_record, prepared))
    finally:
        if executor:
            executor.shutdown()
    with (output / 'results.jsonl').open('x', encoding="utf-8") as stream:
        for record in scored:
            stream.write(json.dumps(record) + '\n')
    result = dict(cases=len(scored), provider=provider,
        passed=sum(task_passed(record['ok'], record['metrics'], case.task_kind)
                   for record, case in zip(scored, cases, strict=True)),
        scoring_source_sha256=SCORING_SOURCE_SHA256, provider_calls_added=0,
        dataset_sha256=file_sha256(output / 'dataset.json'),
        results_sha256=file_sha256(output / 'results.jsonl'))
    atomic_write(output / 'score-summary.json', json_bytes(result))
    return result


if __name__ == "__main__":
    if len(sys.argv)>1 and sys.argv[1].startswith(('api-', 'moli-', 'cli-')):
        api_collection_main(sys.argv[1:])
    else:
        subagent_tool_main(sys.argv[1:])
