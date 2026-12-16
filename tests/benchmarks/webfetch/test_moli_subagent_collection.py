"""Receipt-only local Moli capture and frozen offline scoring boundaries."""

import hashlib
import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from harness.process_ownership import cleanup_runtime

BRIDGE = Path(__file__).parents[3] / "src/harness/web_fetch/providers/codex_capture.cjs"


def _collection_profile(directory, *, count=2, workers=2):
    directory.mkdir(parents=True)
    cases = []
    for index in range(count):
        identifier = f'case-{index}'
        source = directory/'sources'/identifier/'reference.txt'
        source.parent.mkdir(parents=True)
        source.write_text('saved text', encoding='utf-8')
        reference = directory/'list-references'/f'{identifier}.json'
        reference.parent.mkdir(exist_ok=True)
        reference.write_text(json.dumps({'reference':'saved text'}), encoding='utf-8')
        cases.append(dict(id=identifier, name=identifier, category='synthetic',
            url=f'https://example.test/{identifier}', expected_any=['saved text'],
            content_scopes={'version':1, **{scope:{
                'requirements':{'task_prompt':'Return the saved text.',
                    'required_patterns':[{'id':'saved','pattern':'saved text'}]},
                'evidence':{'scope':'synthetic reference',
                    'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest()}}
                for scope in ('main','full')}}))
    dataset = directory/'dataset.json'
    dataset.write_text(json.dumps({'tool':'web_fetch','cases':cases}), encoding='utf-8')
    policy = {'purpose':'quality','max_in_flight':workers,
              'resources':{'synthetic_host':{'capacity':workers}}}
    if workers == 1:
        policy.update(serial_reason='One synthetic execution slot')
        policy['resources']['synthetic_host']['reason'] = 'One synthetic execution slot'
    profile = directory/'profile.json'
    profile.write_text(json.dumps(dict(schema='webfetch_subagent_collection/1', dataset='dataset.json',
        dataset_sha256=hashlib.sha256(dataset.read_bytes()).hexdigest(),
        execution_policy=policy, timeout_seconds=12.5, wall_time_budget_seconds=900,
        model='gpt-6-luna', reasoning_effort='medium', benchmark_revision=f'synthetic-{count}')), encoding='utf-8')
    return profile, dataset


@pytest.mark.parametrize('damage', [None, 'changed_answer', 'missing_terminal', 'second_provider_call', 'wrong_model', 'missing_trace', 'changed_trace', 'forged_terminal'])
@pytest.mark.parametrize('product', ['moli', 'lexmount'])
def test_completed_moli_collection_scores_saved_bytes_only(tmp_path, monkeypatch, damage, product):
    from harness.web_fetch.lexmount_collection import score_collection
    from lexbench_webfetch.scoring import SCORING_SOURCE_SHA256

    # A saved response can pass without running any executable or using credentials.
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('Scoring started a process'))
    dataset = tmp_path / 'dataset.json'
    case = dict(id='synthetic', name='Synthetic', url='https://example.test/',
                category='synthetic', expected_any=['saved text'])
    case['content_scopes'] = {'version': 1, **{scope: {
        'requirements': {'task_prompt': 'Return the saved text.',
            'required_patterns': [{'id': 'saved', 'pattern': 'saved text'}]},
        'evidence': {'scope': 'synthetic reference', 'source_sha256': '0'*64},
    } for scope in ('main', 'full')}}
    dataset.write_text(json.dumps({'tool': 'web_fetch', 'cases': [case]}), encoding="utf-8")
    (tmp_path / 'scoring-contract.json').write_text(json.dumps({
        'scoring_source_sha256': SCORING_SOURCE_SHA256}), encoding="utf-8")
    work = tmp_path / 'slot'; work.mkdir()
    raw = b'# saved text\n\n[link](https://example.test/detail)\n'
    (work / 'answer.md').write_bytes(raw)
    (work / 'debug.log').write_bytes(b'')
    (work / 'called').touch()
    (work / 'status.json').write_text(json.dumps({'code': 0, 'bytes': len(raw),
        'elapsed_ms': 100, 'sha256': hashlib.sha256(raw).hexdigest()}), encoding="utf-8")
    terminal = dict(terminal_type='task_complete', usage={'input_tokens':40,'cached_input_tokens':30,'output_tokens':2,'total_tokens':42},
        session_id='synthetic-session', session_started_at='2026-11-25T00:00:00Z',
        ended_at='2026-11-25T00:00:01Z')
    (work / 'terminal.json').write_text(json.dumps(terminal), encoding="utf-8")
    events = [{'event':'tool_called'}, {'event': 'client_started'},
              {'event': 'group_cleanup_finished', 'complete': True},
              {'event': 'receipt_sent', 'timestamp': '2026-11-25T00:00:00.8Z'}]
    if damage == 'changed_answer':
        (work / 'answer.md').write_bytes(b'changed')
    elif damage == 'missing_terminal':
        (work / 'terminal.json').unlink()
    elif damage == 'second_provider_call':
        events.append({'event': 'client_started'})
    (work / 'events.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in events), encoding="utf-8")
    rows = [dict(scope='formal', case_id='synthetic', agent='synthetic-agent',
                 slot='slot', url=case['url'])]
    contract = {'mode':product+'-cli-receipt',
        'request': {'argv': ['fetch', '--dump', 'markdown']}, 'binary_sha256': '0'*64}
    if damage=='wrong_model':
        script='frozen capture script'
        rows[0]['caller_script']=script
        contract.update(receipt_protocol='single_blocking_script_v1',
                        model='gpt-6-luna',reasoning_effort='medium')
        terminal.update(calls=[{'name':'exec','input':script}],
            tool_outputs=[json.dumps({'status':'saved','path':'answer.md'})],
            provider_invocations=1,capture_invocations=1,
            caller_contexts=[{'model':'another-model','effort':'medium'}])
        (work/'terminal.json').write_text(json.dumps(terminal), encoding="utf-8")
    if damage in ('missing_trace', 'changed_trace', 'forged_terminal'):
        from harness.web_fetch.lexmount_collection import _trace_terminal
        script = 'frozen capture script'
        rows[0]['caller_script'] = script
        contract.update(receipt_protocol='single_blocking_script_v1',
                        model='gpt-6-luna', reasoning_effort='medium')
        data = [('session_meta', {'id':'synthetic-session', 'source':{'subagent':{
            'thread_spawn':{'agent_path':'/root/synthetic-agent'}}}}),
            ('event_msg', {'type':'task_started'}),
            ('turn_context', {'model':'gpt-6-luna','effort':'medium'}),
            ('response_item', {'type':'custom_tool_call','name':'exec','input':script}),
            ('response_item', {'type':'custom_tool_call_output','output':json.dumps({
                'status':'saved','path':'answer.md'})}),
            ('event_msg', {'type':'token_count','info':{'total_token_usage':terminal['usage']}}),
            ('event_msg', {'type':'task_complete','last_agent_message':''})]
        trace = [{'type':kind,'payload':payload,'timestamp':
                  '2026-11-25T00:00:01Z' if i==len(data)-1 else '2026-11-25T00:00:00Z'}
                 for i,(kind,payload) in enumerate(data)]
        snapshot = tmp_path/'trace.jsonl'
        snapshot.write_text(''.join(json.dumps(e)+'\n' for e in trace), encoding="utf-8")
        terminal.update(_trace_terminal(trace),provider_invocations=1,capture_invocations=1,
                        session_snapshot='trace.jsonl',
                        session_snapshot_sha256=hashlib.sha256(snapshot.read_bytes()).hexdigest())
        if damage=='missing_trace': snapshot.unlink()
        elif damage=='changed_trace': snapshot.write_text('{}\n', encoding="utf-8")
        else:
            terminal['usage']={**terminal['usage'],'input_tokens':41,'total_tokens':43}
        (work/'terminal.json').write_text(json.dumps(terminal), encoding="utf-8")
    if damage:
        expected = {'missing_trace':'trace integrity failure',
                    'changed_trace':'trace integrity failure',
                    'forged_terminal':'trace projection mismatch',
                    'changed_answer': 'integrity failure',
                    'missing_terminal': 'Missing completed call evidence',
                    'second_provider_call': 'exactly one actual Moli invocation',
                    'wrong_model': 'Receipt-only caller protocol violation'}[damage]
        with pytest.raises(ValueError, match=expected):
            score_collection(tmp_path, dataset, rows, contract)
        assert not (tmp_path / 'scored').exists()
        return
    rows[0]['inherited_source']={'contract_sha256':'a'*64}
    contract['collection_sha256']='b'*64
    summary = score_collection(tmp_path, dataset, rows, contract)
    assert summary['passed'] == 1 and summary['provider_calls_added'] == 0
    result = json.loads((tmp_path / 'scored/results.jsonl').read_text(encoding="utf-8"))
    assert result['provider'] == ('codex-moli-local-default' if product=='moli' else 'codex-lexmount-official-cli')
    assert (tmp_path / 'scored' / result['artifact_path']).read_bytes() == raw
    assert result['provider_metadata']['subagent_usage']['total_tokens'] == 42
    assert result['provider_metadata']['inherited_capture']
    assert result['provider_metadata']['caller_implementation_sha256'] is None
    assert result['provider_metadata']['source_collection_contract_sha256']=='a'*64
    assert result['metrics']['content_sha256'] == hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize('failure', [False, True])
def test_local_moli_capture_preserves_native_output_and_returns_receipt_only(tmp_path, failure):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    binary = tmp_path / 'moli'
    payload = b'# Page\n[Named link](https://example.test/detail)\n' * 10000
    (tmp_path / 'payload').write_bytes(payload)
    binary.write_text(f'#!{node}\n' + """
const fs=require('node:fs');
fs.appendFileSync(__dirname+'/invocations',JSON.stringify(process.argv.slice(2))+'\\n');
process.stdout.write(fs.readFileSync(__dirname+'/payload'));
process.stderr.write('debug process detail');
process.exitCode=process.argv.at(-1).endsWith('/failure')?1:0;
""", encoding='utf-8')
    binary.chmod(0o700)
    url = 'https://example.test/' + ('failure' if failure else 'success')
    answer = tmp_path / 'answer.md'
    (tmp_path / 'contract.json').write_text(json.dumps({
        'mode': 'moli-cli', 'url': url, 'executable': str(binary), 'cleanup_runtime':cleanup_runtime(),
        'binary_sha256': hashlib.sha256(binary.read_bytes()).hexdigest(),
        'deadline': int((time.time() + 20) * 1000), 'answer': str(answer),
        'stderr': str(tmp_path / 'debug.log'), 'events': str(tmp_path / 'events.jsonl'),
    }), encoding='utf-8')
    preload = tmp_path/'bounded-read-control.cjs'
    preload.write_text(r'''
const fs=require('node:fs'),read=fs.readFileSync;
fs.readFileSync=(file,...args)=>{
 if(String(file).endsWith('.partial')||String(file).endsWith('.raw'))throw Error('Unbounded artifact read');
 return read(file,...args);
};
''', encoding='utf-8')
    command = [node, '--require', str(preload), str(BRIDGE), str(tmp_path), '--moli-url', url]
    result = subprocess.run(command, capture_output=True, check=True, timeout=10)
    assert result.stderr == b''
    assert json.loads(result.stdout) == {'status': 'failed' if failure else 'saved', 'path': str(answer)}
    assert answer.read_bytes() == payload
    assert (tmp_path/'debug.log').read_text(encoding="utf-8") == 'debug process detail'
    status = json.loads((tmp_path/'status.json').read_text(encoding="utf-8"))
    assert status['code'] == int(failure)
    assert status['sha256'] == hashlib.sha256(payload).hexdigest()
    repeated = subprocess.run(command, capture_output=True, check=True, timeout=10)
    assert json.loads(repeated.stdout)['status'] == 'failed'
    assert len((tmp_path/'invocations').read_text(encoding="utf-8").splitlines()) == 1
    assert json.loads((tmp_path/'invocations').read_text(encoding="utf-8")) == [
        'fetch', '--dump', 'markdown', '--log-level', 'debug', url]


@pytest.mark.parametrize('expired', [False, True])
@pytest.mark.parametrize('product', ['moli', 'lexmount'])
def test_capture_program_waits_and_emits_only_one_final_receipt(tmp_path, expired, product):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    binary = tmp_path / 'synthetic-product'
    binary.write_text(f'#!{node}\n' + """
const fs=require('node:fs');
fs.appendFileSync(__dirname+'/invocations','started\\n');
setTimeout(()=>{process.stdout.write('# retained body\\n[link](https://example.test/)');},1200);
""", encoding="utf-8")
    binary.chmod(0o700)
    work = tmp_path / 'work'; work.mkdir()
    url = 'https://example.test/'
    deadline = int((time.time() + (0.7 if expired else 10))*1000)
    answer = work/'answer.md'
    (work/'contract.json').write_text(json.dumps(dict(mode=product+'-cli',url=url,cleanup_runtime=cleanup_runtime(),
        executable=str(binary),binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        deadline=deadline,answer=str(answer),answerPath=str(answer),
        stderr=str(work/'debug.log'),events=str(work/'events.jsonl'))), encoding="utf-8")
    started = time.monotonic()
    if product == 'moli':
        command = [node,str(BRIDGE),str(work),'--moli-url',url]
    else:
        env = tmp_path/'synthetic.env'
        env.write_text('LEXMOUNT_API_KEY=synthetic\nLEXMOUNT_PROJECT_ID=synthetic\n', encoding="utf-8")
        command = [node,str(BRIDGE),str(work),str(env),'--invoke-url',url]
    if expired:
        preload = tmp_path/'reject-unpinned-signals.cjs'
        preload.write_text("process.kill=()=>{throw Error('Unpinned numeric signal');};\n", encoding='utf-8')
        command[1:1] = ['--require', str(preload)]
    result = subprocess.run(command,capture_output=True,timeout=15,check=True)
    assert result.stderr == b''
    assert json.loads(result.stdout) == {'status':'failed' if expired else 'saved','path':str(answer)}
    events = [json.loads(line) for line in (work/'events.jsonl').read_text(encoding="utf-8").splitlines()]
    assert sum(e['event']=='client_started' for e in events) == 1
    if not expired:
        assert (tmp_path/'invocations').read_text(encoding="utf-8") == 'started\n'
        assert time.monotonic()-started >= 1.2
        assert '[link](https://example.test/)' in answer.read_text(encoding="utf-8")
        assert 'retained body' not in result.stdout.decode()
    else:
        status = json.loads((work/'status.json').read_text(encoding='utf-8'))
        assert status['error'] == 'DeadlineExceeded' and status['code'] is None
        assert (work/'debug.log').exists() and not (work/'debug.log.raw').exists()
        assert any(event['event'] == 'capture_deadline_exceeded' for event in events)


@pytest.mark.parametrize('product', ['moli', 'lexmount'])
def test_deadline_wins_over_a_zero_exit_during_cleanup(tmp_path, product):
    import sys
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    binary = tmp_path/'synthetic-product'
    binary.write_text(f'#!{node}\n'+r'''
const fs=require('node:fs');
fs.writeFileSync(__dirname+'/pid',String(process.pid));
process.on('exit',code=>fs.writeFileSync(__dirname+'/exit-code',String(code)));
process.stdout.write('retained body');
setInterval(()=>{if(fs.existsSync(__dirname+'/release'))process.exit(0);},10);
''', encoding='utf-8')
    binary.chmod(0o700)
    helper = tmp_path/'cleanup.py'
    helper.write_text('''import json,time,psutil
from pathlib import Path
root=Path(__file__).parent
process=psutil.Process(int((root/'pid').read_text(encoding='utf-8')))
(root/'release').touch()
deadline=time.monotonic()+2
while time.monotonic()<deadline:
    if not process.is_running() or process.status()==psutil.STATUS_ZOMBIE:break
    time.sleep(.01)
else:raise RuntimeError('Synthetic child did not stop')
print(json.dumps({'complete':True}))
''', encoding='utf-8')
    runtime = cleanup_runtime()
    runtime.update(source=str(helper), sha256=hashlib.sha256(helper.read_bytes()).hexdigest(), python=sys.executable)
    url = 'https://example.test/'
    answer = tmp_path/'answer.md'
    (tmp_path/'contract.json').write_text(json.dumps(dict(mode=product+'-cli', url=url,
        executable=str(binary), binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        cleanup_runtime=runtime, deadline=int((time.time()+1)*1000), answer=str(answer),
        stderr=str(tmp_path/'debug.log'), events=str(tmp_path/'events.jsonl'))), encoding='utf-8')
    if product == 'moli':
        command = [node, str(BRIDGE), str(tmp_path), '--moli-url', url]
    else:
        env = tmp_path/'synthetic.env'
        env.write_text('LEXMOUNT_API_KEY=synthetic\nLEXMOUNT_PROJECT_ID=synthetic\n', encoding='utf-8')
        command = [node, str(BRIDGE), str(tmp_path), str(env), '--invoke-url', url]
    try:
        result = subprocess.run(command, capture_output=True, check=True, timeout=5)
        assert json.loads(result.stdout)['status'] == 'failed' and not result.stderr
        assert (tmp_path/'exit-code').read_text(encoding='utf-8') == '0'
        status = json.loads((tmp_path/'status.json').read_text(encoding='utf-8'))
        assert status['code'] is None and status['error'] == 'DeadlineExceeded'
        assert status['cleanup_complete'] and answer.read_text(encoding='utf-8') == 'retained body'
    finally:
        import psutil
        if (tmp_path/'pid').exists():
            try:
                process = psutil.Process(int((tmp_path/'pid').read_text(encoding='utf-8')))
                if process.is_running() and process.status() != psutil.STATUS_ZOMBIE:
                    process.kill(); process.wait(timeout=3)
            except psutil.NoSuchProcess:
                pass


@pytest.mark.parametrize('product', ['moli', 'lexmount'])
@pytest.mark.parametrize('phase', ['setup', 'close', 'sanitize', 'finalize'])
def test_absolute_deadline_survives_setup_delay_and_late_timer(tmp_path, product, phase):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    binary = tmp_path/'synthetic-product'
    binary.write_text(f'#!{node}\n'+r'''
require('node:fs').writeFileSync(__dirname+'/invoked','started');
process.stdout.write('retained body');
''', encoding='utf-8')
    binary.chmod(0o700)
    preload = tmp_path/'clock-control.cjs'
    preload.write_text('const phase='+json.dumps(phase)+';\n'+r'''
const fs=require('node:fs'),append=fs.appendFileSync,now=Date.now,timer=setTimeout;
fs.appendFileSync=(file,data,...args)=>{
 const result=append(file,data,...args);
 const event={setup:'ownership_assigned',close:'client_started'}[phase];
 if(event&&String(data).includes('"event":"'+event+'"'))Date.now=()=>now()+60000;
 return result;
};
const open=fs.promises.open;
fs.promises.open=async(file,...args)=>{
 const handle=await open(file,...args);
 if((phase==='sanitize'&&String(file).endsWith('.raw'))||
    (phase==='finalize'&&String(file).endsWith('answer.md.partial')))Date.now=()=>now()+60000;
 return handle;
};
global.setTimeout=(callback,delay,...args)=>timer(callback,delay+5000,...args);
''', encoding='utf-8')
    url = 'https://example.test/'
    (tmp_path/'contract.json').write_text(json.dumps(dict(mode=product+'-cli', url=url,
        executable=str(binary), binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        cleanup_runtime=cleanup_runtime(), deadline=int((time.time()+10)*1000),
        answer=str(tmp_path/'answer.md'), stderr=str(tmp_path/'debug.log'),
        events=str(tmp_path/'events.jsonl'))), encoding='utf-8')
    command = [node, '--require', str(preload), str(BRIDGE), str(tmp_path)]
    if product == 'moli':
        command += ['--moli-url', url]
    else:
        env = tmp_path/'synthetic.env'
        env.write_text('LEXMOUNT_API_KEY=synthetic\nLEXMOUNT_PROJECT_ID=synthetic\n', encoding='utf-8')
        command += [str(env), '--invoke-url', url]
    result = subprocess.run(command, capture_output=True, check=True, timeout=5)
    assert json.loads(result.stdout)['status'] == 'failed' and not result.stderr
    assert (tmp_path/'invoked').exists() is (phase != 'setup')
    if phase in ('finalize', 'close'):
        status = json.loads((tmp_path/'status.json').read_text(encoding='utf-8'))
        assert status['deadline_exceeded']
        assert (tmp_path/'answer.md').read_bytes() == b'retained body'
        if phase == 'close':
            assert status['code'] is None and status['error'] == 'DeadlineExceeded'
        else:
            assert status['code'] == 0
    elif phase == 'sanitize':
        assert not (tmp_path/'status.json').exists()
        assert (tmp_path/'debug.log.raw').exists() and (tmp_path/'answer.md.partial').exists()
    else:
        events = [json.loads(line) for line in (tmp_path/'events.jsonl').read_text(encoding='utf-8').splitlines()]
        assert any(row['event'] == 'tool_error' and row.get('code') == 'DeadlineExceeded' for row in events)


@pytest.mark.parametrize('damage', [None,'empty_transport_blocks','extra_wait','extra_message_tool','body_returned',
                                    'wrong_url','duplicate_product','final_message',
                                    'envelope_body','missing_usage','partial_usage','inconsistent_usage'])
def test_receipt_protocol_rejects_unnecessary_agent_work(damage):
    from harness.web_fetch.lexmount_collection import receipt_protocol_issues
    script = 'frozen capture script'
    terminal = dict(calls=[{'name':'exec','input':script}],
        tool_outputs=[[{'type':'input_text','text':'Script completed\nWall time 36.6 seconds\nOutput:\n'},
                       {'type':'input_text','text':json.dumps({'status':'saved','path':'answer.md'})}]],
        terminal_type='task_complete',usage={'input_tokens':40,'cached_input_tokens':30,'output_tokens':2,'total_tokens':42},final_text='',
        provider_invocations=1,capture_invocations=1)
    if damage == 'empty_transport_blocks':
        terminal['tool_outputs'][0].insert(1, {'type':'input_text','text':''})
        terminal['tool_outputs'][0].append({'type':'input_text','text':''})
    elif damage in ('extra_wait','extra_message_tool'):
        terminal['calls'].append({'name':'wait' if damage=='extra_wait' else 'send_message','input':'{}'})
    elif damage=='body_returned':
        terminal['tool_outputs']=[json.dumps({'status':'saved','path':'answer.md','body':'page text'})]
    elif damage=='wrong_url':
        terminal['calls'][0]['input']=json.dumps({'url':'https://wrong.test/'})
    elif damage=='duplicate_product':
        terminal['provider_invocations']=2
    elif damage=='final_message':
        terminal['final_text']='done'
    elif damage=='envelope_body':
        terminal['tool_outputs'][0][0]['body']='page text'
    elif damage=='missing_usage':
        terminal['usage']=None
    elif damage=='partial_usage':
        terminal['usage']={'total_tokens':42}
    elif damage=='inconsistent_usage':
        terminal['usage']['total_tokens']=43
    assert bool(receipt_protocol_issues(terminal,script)) == (damage not in (None,'empty_transport_blocks'))


@pytest.mark.parametrize('fault', [None, 'expired', 'status', 'all', 'journal', 'late_journal', 'body_write'])
def test_blocking_api_capture_preserves_complete_response(tmp_path, fault):
    import select
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    payload = json.dumps({'body':'complete body '*100000,
                          'links':['https://example.test/detail']}).encode()
    requests = []
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
            self.send_response(200)
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread = Thread(target=server.serve_forever,daemon=True); thread.start()
    try:
        env = tmp_path/'synthetic.env'
        env.write_text('LEXMOUNT_API_KEY=synthetic\nLEXMOUNT_PROJECT_ID=synthetic\n', encoding="utf-8")
        work = tmp_path/('b'*32); work.mkdir()
        url = 'https://example.test/'
        deadline = int((time.time()+10)*1000)
        (work/'contract.json').write_text(json.dumps(dict(mode='lexmount-api',url=url,
            deadline=deadline,endpoint=f'http://127.0.0.1:{server.server_port}',
            events=str(work/'events.jsonl'),answerPath=str(work/'response.bin'))), encoding="utf-8")
        request = dict(jsonrpc='2.0',id=1,method='tools/call',
            params={'name':'lexmount_fetch','arguments':{'url':url}})
        repeated={**request,'id':2}
        invalid_init={'jsonrpc':'2.0','id':3,'method':'initialize'}
        ping={'jsonrpc':'2.0','id':4,'method':'ping'}
        incoming='\n'.join([json.dumps(request),'{',json.dumps(invalid_init),
                            json.dumps(repeated),json.dumps(ping)])+'\n'
        preload = tmp_path/'api-clock-control.cjs'
        preload.write_text('const fault='+json.dumps(fault)+';\n'+r'''
const fetchOriginal=fetch,now=Date.now,timer=setTimeout;
const fs=require('node:fs'),write=fs.writeFileSync,append=fs.appendFileSync;
let diskFailed=false;
const full=()=>Object.assign(Error('Synthetic disk full'),{code:'ENOSPC'});
const open=fs.promises.open;
fs.promises.open=async(file,...args)=>{
 const descriptor=await open(file,...args);
 if(fault==='body_write'&&String(file).endsWith('/response.bin.partial'))descriptor.writeFile=async()=>{throw full();};
 return descriptor;
};
fs.writeFileSync=(file,...args)=>{
 if(['status','all'].includes(fault)&&String(file).endsWith('/status.json')){
  diskFailed=true;throw full();
 }
 if(fault==='all'&&String(file).endsWith('/error.json'))throw full();
 return write(file,...args);
};
fs.appendFileSync=(file,data,...args)=>{
 if((fault==='all'&&diskFailed)||(fault==='journal'&&String(data).includes('"event":"receipt_sent"')))throw full();
 const result=append(file,data,...args);
 if(fault==='late_journal'&&String(data).includes('"event":"receipt_sent"'))Date.now=()=>now()+60000;
 return result;
};
global.setTimeout=(callback,delay,...args)=>timer(callback,delay+5000,...args);
global.fetch=async(...args)=>{
 const response=await fetchOriginal(...args);
 response.arrayBuffer=()=>{throw Error('Unbounded response buffering');};
 if(fault==='expired')Date.now=()=>now()+60000;
 return response;
};
''', encoding='utf-8')
        transport = subprocess.Popen([node,'--require',str(preload),str(BRIDGE),str(work),str(env)],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0)
        try:
            transport.stdin.write(incoming.encode()); transport.stdin.flush()
            lines = []
            for _ in range(5):
                assert select.select([transport.stdout], [], [], 5)[0], 'Missing MCP response'
                lines.append(transport.stdout.readline())
            if fault in ('status', 'all', 'journal', 'body_write'):
                transport.stdin.write((json.dumps({**request,'id':5})+'\n').encode()); transport.stdin.flush()
                assert select.select([transport.stdout], [], [], 5)[0], 'Missing quarantine response'
                assert json.loads(transport.stdout.readline())['error']['code'] == -32000
            remaining, stderr = transport.communicate(timeout=5)
            assert transport.returncode == 0, stderr.decode('utf-8', 'replace')
            assert not remaining and not stderr
        finally:
            if transport.poll() is None:
                transport.kill(); transport.communicate(timeout=5)
        output = b''.join(lines)
        replies={x['id']:x for x in map(json.loads,lines)}
        assert len(replies)==5
        assert replies[None]['error']['code']==-32700
        assert replies[3]['error']['code']==-32602
        assert replies[4]['result']=={}
        assert json.loads(replies[2]['result']['content'][0]['text']) == {
            'status':'failed','path':str(work/'response.bin')}
        assert json.loads(replies[1]['result']['content'][0]['text']) == {
            'status':'failed' if fault else 'saved','path':str(work/'response.bin')}
        if fault in ('expired', 'body_write'):
            assert not (work/'response.bin').exists() and not (work/'status.json').exists()
            error = json.loads((work/'error.json').read_text(encoding='utf-8'))
            assert error['code'] == ('TimeoutError' if fault == 'expired' else 'ENOSPC')
            assert error['persistence_failed'] is (fault == 'body_write')
        else:
            assert (work/'response.bin').read_bytes() == payload
            if fault in ('status', 'all'):
                assert not (work/'status.json').exists()
            else:
                status = json.loads((work/'status.json').read_text(encoding='utf-8'))
                assert status['bytes'] == len(payload) and status['sha256'] == hashlib.sha256(payload).hexdigest()
            if fault == 'all':
                assert not (work/'error.json').exists()
            elif fault == 'late_journal':
                error = json.loads((work/'error.json').read_text(encoding='utf-8'))
                assert error['code'] == 'TimeoutError' and error['persistence_failed'] is False
            elif fault:
                assert json.loads((work/'error.json').read_text(encoding='utf-8'))['code'] == 'ENOSPC'
        assert requests == [{'extract':{'url':url,'options':{'engine_preference':'auto'}}}]
        assert b'complete body' not in output
    finally:
        server.shutdown(); server.server_close(); thread.join()


@pytest.mark.parametrize('outcome', ['signal', 'late'])
def test_api_async_writes_allow_cancellation_and_deadlines(tmp_path, outcome):
    import os
    import select
    import signal
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    env = tmp_path/'synthetic.env'
    env.write_text('LEXMOUNT_API_KEY=synthetic\nLEXMOUNT_PROJECT_ID=synthetic\n', encoding='utf-8')
    url = 'https://example.test/'
    (tmp_path/'contract.json').write_text(json.dumps(dict(mode='lexmount-api',url=url,
        deadline=int((time.time()+10)*1000),events=str(tmp_path/'events.jsonl'))), encoding='utf-8')
    preload = tmp_path/'async-write-control.cjs'
    preload.write_text('const outcome='+json.dumps(outcome)+';\n'+r'''
const fs=require('node:fs'),open=fs.promises.open,now=Date.now;
global.fetch=async()=>({status:200,headers:new Headers(),body:(async function*(){yield Buffer.alloc(256*1024,65);})()});
process.on('SIGTERM',()=>fs.writeFileSync(__dirname+'/signal-serviced','yes'));
fs.promises.open=async(...args)=>{
 const descriptor=await open(...args),write=descriptor.writeFile.bind(descriptor);
 descriptor.writeFile=async(...values)=>{
  fs.writeFileSync(__dirname+'/write-started','yes');
  await new Promise(resolve=>setTimeout(resolve,600));
  await write(...values);
  fs.writeFileSync(__dirname+'/write-finished','yes');
  if(outcome==='late')Date.now=()=>now()+60000;
 };
 return descriptor;
};
''', encoding='utf-8')
    transport = subprocess.Popen([node,'--require',str(preload),str(BRIDGE),str(tmp_path),str(env)],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0)
    try:
        request = dict(jsonrpc='2.0',id=1,method='tools/call',
            params=dict(name='lexmount_fetch',arguments=dict(url=url)))
        transport.stdin.write((json.dumps(request)+'\n').encode());transport.stdin.flush()
        deadline = time.monotonic()+5
        while not (tmp_path/'write-started').exists():
            assert time.monotonic()<deadline
            time.sleep(.01)
        if outcome == 'signal':
            os.kill(transport.pid,signal.SIGTERM)
            while not (tmp_path/'signal-serviced').exists():
                assert time.monotonic()<deadline
                time.sleep(.01)
            assert not (tmp_path/'write-finished').exists(), 'Disk write blocked cancellation'
        assert select.select([transport.stdout],[],[],5)[0]
        reply = json.loads(transport.stdout.readline())
        assert json.loads(reply['result']['content'][0]['text'])['status'] == 'failed'
        remaining, stderr = transport.communicate(timeout=5)
        assert not remaining and not stderr
        assert (tmp_path/'response.bin.partial').stat().st_size == 256*1024
        assert not (tmp_path/'response.bin').exists() and not (tmp_path/'status.json').exists()
        error = json.loads((tmp_path/'error.json').read_text(encoding='utf-8'))
        assert error['code'] == ('AbortError' if outcome == 'signal' else 'TimeoutError')
        assert error['persistence_failed'] is False
    finally:
        if transport.poll() is None:
            transport.kill();transport.communicate(timeout=5)


@pytest.mark.parametrize('phase', ['headers', 'body'])
def test_api_disconnect_cancels_incomplete_response(tmp_path, phase):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Event, Thread
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    reached, release = Event(), Event()
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            if phase == 'body':
                self.send_response(200); self.send_header('Content-Length', '10')
                self.end_headers(); self.wfile.flush()
            reached.set(); release.wait(10)
            try:
                if phase == 'headers':
                    self.send_response(200); self.end_headers()
                self.wfile.write(b'0123456789')
            except (BrokenPipeError, ConnectionResetError):
                pass
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True); thread.start()
    transport = None
    try:
        env = tmp_path/'synthetic.env'
        env.write_text('LEXMOUNT_API_KEY=synthetic\nLEXMOUNT_PROJECT_ID=synthetic\n', encoding='utf-8')
        work = tmp_path/('b'*32); work.mkdir()
        url = 'https://example.test/'
        (work/'contract.json').write_text(json.dumps(dict(mode='lexmount-api', url=url,
            deadline=int((time.time()+30)*1000), endpoint=f'http://127.0.0.1:{server.server_port}',
            events=str(work/'events.jsonl'), answerPath=str(work/'response.bin'))), encoding='utf-8')
        transport = subprocess.Popen([node, str(BRIDGE), str(work), str(env)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        transport.stdin.write((json.dumps(dict(jsonrpc='2.0', id=1, method='tools/call',
            params={'name':'lexmount_fetch', 'arguments':{'url':url}}))+'\n').encode())
        transport.stdin.flush()
        assert reached.wait(5), 'Synthetic request did not reach its blocked stage'
        transport.stdin.close(); transport.stdin = None
        stdout, stderr = transport.communicate(timeout=5)
        assert transport.returncode == 0 and not stderr
        assert not (work/'response.bin').exists() and not (work/'status.json').exists()
        replies = [json.loads(line) for line in stdout.splitlines()]
        assert all(json.loads(reply['result']['content'][0]['text'])['status'] == 'failed'
                   for reply in replies)
        assert (work/'error.json').exists()
    finally:
        release.set()
        if transport is not None and transport.poll() is None:
            transport.kill(); transport.communicate(timeout=5)
        server.shutdown(); server.server_close(); thread.join()


@pytest.mark.parametrize('cleanup_observable', [False, True])
@pytest.mark.parametrize('detached', [False, True])
def test_capture_stops_descendants_before_freezing_output(tmp_path, monkeypatch, cleanup_observable, detached):
    import os
    import signal
    node=shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    worker=tmp_path/'worker.cjs'
    worker.write_text("setInterval(()=>process.stdout.write('worker output\\n'),20);\n", encoding="utf-8")
    binary=tmp_path/'synthetic-product'
    binary.write_text(f'#!{node}\n'+f'const detached={json.dumps(detached)};\n'+"""
const fs=require('node:fs');
const child=require('node:child_process').spawn(process.execPath,[__dirname+'/worker.cjs'],
    {stdio:['ignore',1,2],detached});
fs.writeFileSync(__dirname+'/worker.pid',String(child.pid));
setTimeout(()=>{process.stdout.write('leader done\\n');process.exit(0);},200);
""", encoding="utf-8")
    binary.chmod(0o700)
    answer=tmp_path/'answer.md';url='https://example.test/'
    runtime = cleanup_runtime()
    if not cleanup_observable:
        helper=tmp_path/'unobservable.py'
        helper.write_text('print(\'{"complete":false}\')\n',encoding='utf-8')
        runtime.update(source=str(helper),sha256=hashlib.sha256(helper.read_bytes()).hexdigest())
    (tmp_path/'contract.json').write_text(json.dumps(dict(mode='moli-cli',url=url,cleanup_runtime=runtime,
        executable=str(binary),binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        deadline=int((time.time()+10)*1000),answer=str(answer),answerPath=str(answer),
        stderr=str(tmp_path/'debug.log'),events=str(tmp_path/'events.jsonl'))), encoding="utf-8")
    try:
        result=subprocess.run([node,str(BRIDGE),str(tmp_path),'--moli-url',url],
            capture_output=True,check=True,timeout=5)
        if not cleanup_observable:
            assert json.loads(result.stdout)['status']=='failed'
            assert not answer.exists() and not (tmp_path/'status.json').exists()
            assert (tmp_path/'answer.md.partial').exists()
            events=[json.loads(line) for line in (tmp_path/'events.jsonl').read_text(encoding="utf-8").splitlines()]
            assert any(e['event']=='group_cleanup_finished' and not e['complete'] for e in events)
            return
        assert json.loads(result.stdout)['status']=='saved'
        status=json.loads((tmp_path/'status.json').read_text(encoding="utf-8"))
        assert status['cleanup_complete']
        original=answer.read_bytes()
        assert hashlib.sha256(original).hexdigest()==status['sha256']
        time.sleep(0.1)
        assert answer.read_bytes()==original
        pid=int((tmp_path/'worker.pid').read_text(encoding="utf-8"))
        state=subprocess.run(['ps','-p',str(pid),'-o','stat='],capture_output=True,text=True).stdout.strip()
        assert not state or state.startswith('Z')
    finally:
        if (tmp_path/'worker.pid').exists():
            try:os.kill(int((tmp_path/'worker.pid').read_text(encoding="utf-8")),signal.SIGKILL)
            except ProcessLookupError:pass


@pytest.mark.parametrize('signal_name', ['SIGTERM', 'SIGINT', 'SIGKILL'])
def test_signaled_transport_reclaims_detached_cli_children(tmp_path, signal_name):
    import os
    import signal
    from harness.process_ownership import owned_environment, owned_processes, terminate_process_owner

    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    binary = tmp_path/'synthetic-product'
    binary.write_text(f'#!{node}\n' + r'''
const fs=require('node:fs');
const worker=require('node:child_process').spawn(process.execPath,['-e','setInterval(()=>{},1000)'],
  {detached:true,stdio:'ignore'});
fs.writeFileSync(__dirname+'/worker.pid',String(worker.pid));
setInterval(()=>{},1000);
''', encoding='utf-8')
    binary.chmod(0o700)
    answer = tmp_path/'answer.md'
    url = 'https://example.test/'
    (tmp_path/'contract.json').write_text(json.dumps(dict(
        mode='moli-cli',url=url,executable=str(binary),cleanup_runtime=cleanup_runtime(),
        binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        deadline=int((time.time()+30)*1000),answer=str(answer),answerPath=str(answer),
        stderr=str(tmp_path/'debug.log'),events=str(tmp_path/'events.jsonl'))), encoding='utf-8')
    outer, environment = owned_environment()
    transport = subprocess.Popen([node,str(BRIDGE),str(tmp_path),'--moli-url',url],
                                 env=environment,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic()+5
        while not (tmp_path/'worker.pid').is_file():
            assert time.monotonic() < deadline
            time.sleep(.01)
        worker_pid = int((tmp_path/'worker.pid').read_text(encoding='utf-8'))
        events = [json.loads(line) for line in (tmp_path/'events.jsonl').read_text(encoding='utf-8').splitlines()]
        inner = next(row['owner'] for row in events if row['event']=='ownership_assigned')
        assert worker_pid in owned_processes(inner)
        os.kill(transport.pid,getattr(signal,signal_name))
        stdout, stderr = transport.communicate(timeout=8)
        if signal_name == 'SIGKILL':
            # The external owner survives in the private journal and inherited
            # chain even when the transport cannot execute a signal handler.
            assert worker_pid in owned_processes(inner)
            assert terminate_process_owner(outer)
        else:
            assert json.loads(stdout)['status'] == 'failed' and not stderr
            terminal = [json.loads(line) for line in (tmp_path/'events.jsonl').read_text(encoding='utf-8').splitlines()]
            assert any(row['event'] == 'group_cleanup_finished' for row in terminal)
            assert terminal[-1]['event'] == 'receipt_sent' and terminal[-1]['status'] == 'failed'
        assert not owned_processes(inner)
        assert not answer.exists()
    finally:
        terminate_process_owner(outer)
        if transport.poll() is None:
            transport.kill()
        transport.communicate(timeout=5)


@pytest.mark.parametrize('shutdown', [False, True, 'eof'])
def test_dispatch_rejects_new_work_during_shutdown_or_after_failed_cleanup(tmp_path, shutdown):
    import os
    import select
    import signal
    import sys
    from harness.process_ownership import terminate_process_owner

    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    binary = tmp_path/'synthetic-product'
    binary.write_text(f'#!{node}\n'+r'''
const fs=require('node:fs');
fs.appendFileSync(__dirname+'/invocations','called\n');
process.stdout.write('body');
'''+('setInterval(()=>{},1000);\n' if shutdown=='eof' else ''), encoding='utf-8')
    binary.chmod(0o700)
    # Delay cleanup to expose the actual admission boundary through the MCP
    # transport, rather than checking a private boolean.
    helper = tmp_path/'cleanup.py'
    runtime = cleanup_runtime()
    helper.write_text('import time,runpy\ntime.sleep(.5)\n'+(
        f'runpy.run_path({runtime["source"]!r},run_name="__main__")\n' if shutdown
        else 'print(\'{"complete":false}\')\n'), encoding='utf-8')
    runtime.update(source=str(helper),sha256=hashlib.sha256(helper.read_bytes()).hexdigest(),python=sys.executable)
    (tmp_path/'contract.json').write_text(json.dumps(dict(mode='lexmount-dispatch',
        executable=str(binary),endpoint='https://example.test/',cleanup_runtime=runtime)), encoding='utf-8')
    (tmp_path/'dispatch').mkdir()
    events = []
    for index in (1,2):
        url = f'https://example.test/{index}'
        slot = f'{index:032x}'
        (tmp_path/'dispatch'/f'{hashlib.sha256(url.encode()).hexdigest()}.json').write_text(
            json.dumps(dict(url=url,slot=slot,deadline=int((time.time()+30)*1000))),encoding='utf-8')
        (tmp_path/slot).mkdir()
        (tmp_path/'private_artifacts'/slot/'work').mkdir(parents=True)
        event = tmp_path/'private_artifacts/live-logs'/slot/'events.jsonl'
        event.parent.mkdir(parents=True)
        events.append(event)
    env_file = tmp_path/'synthetic.env'
    env_file.write_text('LEXMOUNT_API_KEY=synthetic\nLEXMOUNT_PROJECT_ID=synthetic\n',encoding='utf-8')
    command = [node]
    if shutdown:
        preload = tmp_path/'late-close-control.cjs'
        preload.write_text('const target='+json.dumps(str(binary))+';\n'+r'''
const cp=require('node:child_process'),spawn=cp.spawn;
cp.spawn=(...args)=>{
 const child=spawn(...args);
 if(args[0]===target){
  const on=child.on;
  child.on=function(event,handler){
   return on.call(this,event,event==='close'?(...values)=>setTimeout(()=>handler(...values),2000):handler);
  };
 }
 return child;
};
''', encoding='utf-8')
        command += ['--require', str(preload)]
    command += [str(BRIDGE), str(tmp_path), str(env_file)]
    transport = subprocess.Popen(command,
                                 stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    owners = []
    def request(index):
        transport.stdin.write((json.dumps(dict(jsonrpc='2.0',id=index,method='tools/call',
            params=dict(name='lexmount_fetch',arguments=dict(url=f'https://example.test/{index}'))))+'\n').encode())
        transport.stdin.flush()
    try:
        request(1)
        if shutdown:
            deadline = time.monotonic()+5
            while not (tmp_path/'invocations').exists():
                assert time.monotonic()<deadline
                time.sleep(.01)
            if shutdown == 'eof':
                transport.stdin.close()
                transport.stdin = None
            else:
                os.kill(transport.pid,signal.SIGTERM)
            while not events[0].exists() or 'transport_stopping' not in events[0].read_text(encoding='utf-8'):
                assert time.monotonic()<deadline
                time.sleep(.01)
        else:
            assert select.select([transport.stdout],[],[],5)[0]
            first = json.loads(transport.stdout.readline())
            assert json.loads(first['result']['content'][0]['text'])['status']=='failed'
        if shutdown != 'eof':
            request(2)
        stdout, stderr = transport.communicate(timeout=8)
        replies = [json.loads(line) for line in stdout.splitlines()]
        if shutdown:
            first = next(row for row in replies if row.get('id') == 1)
            assert json.loads(first['result']['content'][0]['text'])['status'] == 'failed'
            terminal = [json.loads(line) for line in events[0].read_text(encoding='utf-8').splitlines()]
            assert any(row['event'] == 'group_cleanup_finished' for row in terminal)
            assert terminal[-1]['event'] == 'receipt_sent' and terminal[-1]['status'] == 'failed'
        if shutdown != 'eof':
            assert any(row.get('id')==2 and row.get('error',{}).get('code')==-32000 for row in replies)
        else:
            assert not (tmp_path/f'{1:032x}'/'answer.md').exists()
        assert (tmp_path/'invocations').read_text(encoding='utf-8')=='called\n'
        assert not events[1].exists()
        assert stderr==b''
    finally:
        if events[0].exists():
            owners = [row['owner'] for row in map(json.loads,events[0].read_text(encoding='utf-8').splitlines())
                      if row['event']=='ownership_assigned']
        for owner in owners:
            terminate_process_owner(owner)
        if transport.poll() is None:
            transport.kill()
        transport.communicate(timeout=5)


@pytest.mark.parametrize('phase,cancel', [('stdout', True), ('stderr', True),
                                        ('slow_stderr', True), ('slow_stderr', False)])
def test_cli_artifact_reads_respect_cancellation_and_deadline(tmp_path, phase, cancel):
    import os
    import signal
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    binary = tmp_path/'synthetic-product'
    binary.write_text(f'#!{node}\nprocess.stdout.write("body");process.stderr.write("diagnostic".repeat(20000));\n', encoding='utf-8')
    binary.chmod(0o700)
    target = tmp_path/('answer.md.partial' if phase == 'stdout' else 'debug.log.raw')
    preload = tmp_path/'slow-read-control.cjs'
    preload.write_text('const target='+json.dumps(str(target))+';const delay='+str(6000 if phase == 'slow_stderr' else 1500)+';\n'+r'''
const fs=require('node:fs'),open=fs.promises.open,openSync=fs.openSync,readSync=fs.readSync;
let held=false;const descriptors=new Set();
const started=()=>fs.writeFileSync(__dirname+'/read-started','started');
const finished=()=>fs.writeFileSync(__dirname+'/read-finished','finished');
fs.openSync=(file,...args)=>{
 const fd=openSync(file,...args);
 if(String(file)===target)descriptors.add(fd);
 return fd;
};
fs.readSync=(fd,...args)=>{
 if(descriptors.has(fd)&&!held){
  held=true;started();Atomics.wait(new Int32Array(new SharedArrayBuffer(4)),0,0,1500);finished();
 }
 return readSync(fd,...args);
};
fs.promises.open=async(file,...args)=>{
 const handle=await open(file,...args);
 if(String(file)===target){
  const read=handle.read.bind(handle);
  handle.read=async(...values)=>{
   fs.appendFileSync(__dirname+'/read-count','read\n');
   if(!held){held=true;started();await new Promise(resolve=>setTimeout(resolve,delay));finished();}
   return read(...values);
  };
 }
 return handle;
};
''', encoding='utf-8')
    url = 'https://example.test/'
    events = tmp_path/'events.jsonl'
    answer = tmp_path/'answer.md'
    (tmp_path/'contract.json').write_text(json.dumps(dict(mode='moli-cli', url=url,
        executable=str(binary), binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        cleanup_runtime=cleanup_runtime(), deadline=int((time.time()+20)*1000),
        answer=str(answer), stderr=str(tmp_path/'debug.log'), events=str(events))), encoding='utf-8')
    transport = subprocess.Popen([node,'--require',str(preload),str(BRIDGE),str(tmp_path),'--moli-url',url],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic()+5
        while not (tmp_path/'read-started').exists():
            assert time.monotonic() < deadline
            time.sleep(.01)
        if cancel:
            os.kill(transport.pid, signal.SIGTERM)
            while 'transport_stopping' not in events.read_text(encoding='utf-8'):
                assert time.monotonic() < deadline
                time.sleep(.01)
            assert not (tmp_path/'read-finished').exists(), 'Artifact scanning blocked the signal handler'
        stdout, stderr = transport.communicate(timeout=9)
        expected = 'failed' if cancel else 'saved'
        assert json.loads(stdout)['status'] == expected and not stderr
        assert answer.exists() is (not cancel)
        if cancel:
            assert (tmp_path/'read-count').read_text(encoding='utf-8') == 'read\n'
        else:
            assert answer.read_bytes() == b'body'
            assert (tmp_path/'debug.log').stat().st_size > 128*1024
            assert not (tmp_path/'debug.log.raw').exists()
        if cancel and phase != 'stdout':
            assert (tmp_path/'debug.log.raw').stat().st_size > 128*1024
        terminal = [json.loads(line) for line in events.read_text(encoding='utf-8').splitlines()]
        assert terminal[-1]['event'] == 'receipt_sent' and terminal[-1]['status'] == expected
    finally:
        if transport.poll() is None:
            transport.kill()
        transport.communicate(timeout=5)


@pytest.mark.parametrize('damage', [None, 'journal', 'final_journal', 'status', 'cleanup', 'shutdown'])
def test_cli_failures_never_report_saved_or_expose_raw_diagnostics(tmp_path, damage):
    import os
    import signal
    import stat
    import sys
    from harness.process_ownership import owned_processes, terminate_process_owner

    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    binary = tmp_path/'synthetic-product'
    binary.write_text(f'#!{node}\n'+('process.stderr.write("x".repeat(65530));\n' if damage is None else '')+r'''
process.stderr.write(process.env.LEXMOUNT_API_KEY+' '+process.env.LEXMOUNT_PROJECT_ID);
process.stdout.write('saved body');
'''+('setInterval(()=>{},1000);\n' if damage=='shutdown' else ''),encoding='utf-8')
    binary.chmod(0o700)
    runtime = cleanup_runtime()
    if damage in {'cleanup','status','final_journal'}:
        helper = tmp_path/'cleanup.py'
        complete = damage != 'cleanup'
        helper.write_text('print('+repr(json.dumps({'complete':complete}))+')\n',encoding='utf-8')
        runtime.update(source=str(helper),sha256=hashlib.sha256(helper.read_bytes()).hexdigest(),python=sys.executable)
    (tmp_path/'contract.json').write_text(json.dumps(dict(mode='lexmount-cli',
        url='https://example.test/',executable=str(binary),cleanup_runtime=runtime,
        binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),deadline=int((time.time()+10)*1000),
        answer=str(tmp_path/'answer.md'),stderr=str(tmp_path/'debug.log'),events=str(tmp_path/'events.jsonl'))),encoding='utf-8')
    env = tmp_path/'synthetic.env'
    env.write_text('LEXMOUNT_API_KEY=synthetic-key\nLEXMOUNT_PROJECT_ID=synthetic-project\n',encoding='utf-8')
    if damage == 'status':
        (tmp_path/'status.json').write_bytes(b'original status')
    command = [node]
    if damage in {'journal', 'final_journal'}:
        preload = tmp_path/'preload.cjs'
        preload.write_text('const event='+json.dumps('receipt_sent' if damage=='final_journal' else 'client_started')+';\n'+r'''
const fs=require('node:fs'),append=fs.appendFileSync;
fs.appendFileSync=(file,data,...args)=>{
 if(String(data).includes('"event":"'+event+'"'))throw Object.assign(Error('disk full'),{code:'ENOSPC'});
 return append(file,data,...args);
};
''',encoding='utf-8')
        command += ['--require',str(preload)]
    command += [str(BRIDGE),str(tmp_path),str(env),'--invoke-url','https://example.test/']
    if damage == 'shutdown':
        transport = subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic()+5
            raw = tmp_path/'debug.log.raw'
            while not raw.exists() or b'synthetic-key' not in raw.read_bytes():
                assert time.monotonic()<deadline
                time.sleep(.01)
            os.kill(transport.pid,signal.SIGTERM)
            out, err = transport.communicate(timeout=8)
            result = subprocess.CompletedProcess(command,transport.returncode,out,err)
        finally:
            if transport.poll() is None:
                transport.kill()
            transport.communicate(timeout=5)
    else:
        result = subprocess.run(command,capture_output=True,check=True,timeout=10)
    if damage is None:
        assert json.loads(result.stdout)['status']=='saved'
    else:
        assert not result.stdout or json.loads(result.stdout)['status']=='failed'
    assert b'synthetic-key' not in result.stdout+result.stderr
    events = [json.loads(line) for line in (tmp_path/'events.jsonl').read_text(encoding='utf-8').splitlines()]
    owner = next(row['owner'] for row in events if row['event']=='ownership_assigned')
    try:
        assert not owned_processes(owner)
        if damage == 'cleanup' or not (tmp_path/'debug.log').exists():
            raw = tmp_path/'debug.log.raw'
            assert b'synthetic-key' in raw.read_bytes()
            assert stat.S_IMODE(raw.stat().st_mode)==0o600
        else:
            assert b'synthetic-key' not in (tmp_path/'debug.log').read_bytes()
            assert b'synthetic-project' not in (tmp_path/'debug.log').read_bytes()
            if damage is None:
                assert (tmp_path/'debug.log').read_bytes() == b'x'*65530+b'[redacted] [redacted]'
            assert not (tmp_path/'debug.log.raw').exists()
        if damage == 'status':
            assert (tmp_path/'status.json').read_bytes()==b'original status'
            assert any(row['event']=='tool_error' and row.get('code')=='EEXIST' for row in events)
    finally:
        terminate_process_owner(owner)


def test_transport_reports_handler_rejection_without_exiting(tmp_path):
    node=shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    (tmp_path/'contract.json').write_text(json.dumps({'mode':'lexmount-dispatch'}), encoding="utf-8")
    (tmp_path/'private_artifacts/transport.events.jsonl').mkdir(parents=True)
    requests=[{'jsonrpc':'2.0','id':i,'method':'ping'} for i in (1,2)]
    result=subprocess.run([node,str(BRIDGE),str(tmp_path),str(tmp_path/'synthetic.env')],
        input=('\n'.join(map(json.dumps,requests))+'\n').encode(),capture_output=True,check=True,timeout=5)
    replies=[json.loads(x) for x in result.stdout.splitlines()]
    assert [x['id'] for x in replies]==[1,2]
    assert all(x['error']['code']==-32603 for x in replies)


def test_transport_rejects_missing_identity_capability_before_product_launch(tmp_path):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    runtime = cleanup_runtime()
    runtime['identity_signals'] = False
    binary = tmp_path/'synthetic-product'
    binary.write_text(f'#!{node}\nrequire("node:fs").writeFileSync(__dirname+"/launched","");\n',encoding='utf-8')
    binary.chmod(0o700)
    (tmp_path/'contract.json').write_text(json.dumps(dict(mode='moli-cli',url='https://example.test/',
        executable=str(binary),binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        cleanup_runtime=runtime,deadline=int((time.time()+10)*1000),answer=str(tmp_path/'answer.md'),
        stderr=str(tmp_path/'debug.log'),events=str(tmp_path/'events.jsonl'))),encoding='utf-8')
    result = subprocess.run([node,str(BRIDGE),str(tmp_path),'--moli-url','https://example.test/'],
                            capture_output=True,check=True,timeout=5)
    assert json.loads(result.stdout)['status']=='failed'
    assert not (tmp_path/'launched').exists()


@pytest.mark.parametrize('extra_call', [False, True])
@pytest.mark.parametrize('inherited', [False, True])
def test_preflight_admission_rechecks_actual_calls(tmp_path, monkeypatch, extra_call, inherited):
    from harness.web_fetch import lexmount_collection as collector
    monkeypatch.setenv('WEBSTONE_DATA_HOME',str(tmp_path))
    experiments=tmp_path/'experiments';experiments.mkdir()
    dataset=experiments/'codex-luna-single-530-20261122/dataset.json'
    dataset.parent.mkdir();dataset.write_text('{}', encoding="utf-8")
    run=experiments/'moli-local-530-synthetic';run.mkdir()
    binary=tmp_path/'synthetic-binary';binary.write_bytes(b'never executed')
    script='frozen capture script'
    contract=dict(mode='moli-cli-receipt',executable=str(binary),binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        bridge_sha256=hashlib.sha256(BRIDGE.read_bytes()).hexdigest(),
        collection_sha256=hashlib.sha256(Path(collector.__file__).read_bytes()).hexdigest(),
        dataset=str(dataset),dataset_sha256=hashlib.sha256(dataset.read_bytes()).hexdigest(),cases=530,admitted=False,
        model='gpt-6-luna',reasoning_effort='medium',receipt_protocol='single_blocking_script_v1')
    (run/'contract.json').write_text(json.dumps(contract), encoding="utf-8")
    rows=[]
    def artifacts(work):
        raw = b'saved'
        (work/'called').touch(); (work/'answer.md').write_bytes(raw); (work/'debug.log').write_bytes(b'')
        (work/'status.json').write_text(json.dumps(dict(code=0,bytes=len(raw),
            sha256=hashlib.sha256(raw).hexdigest())), encoding='utf-8')
        events = [dict(event=name) for name in ('tool_called','client_started','receipt_sent')]
        events.insert(2, dict(event='group_cleanup_finished',complete=True))
        (work/'events.jsonl').write_text(''.join(json.dumps(event)+'\n' for event in events), encoding='utf-8')
    for i in range(2):
        slot=str(i);work=run/slot;work.mkdir();url=f'https://example.test/{i}'
        artifacts(work)
        rows.append(dict(scope='preflight',slot=slot,url=url,caller_script=script))
        terminal=dict(response_saved=True,usage={'input_tokens':40,'cached_input_tokens':30,'output_tokens':2,'total_tokens':42},final_text='',
            model='gpt-6-luna',effort='medium',started_at=0,session_started_at='1970-01-01T00:00:00Z',
            ended_at='1970-01-01T00:00:01Z',
            caller_contexts=[{'model':'gpt-6-luna','effort':'medium'}],
            terminal_type='task_complete',provider_invocations=1,capture_invocations=1,
            calls=[{'name':'exec','input':script}],
            tool_outputs=[json.dumps({'status':'saved','path':'answer.md'})],protocol_issues=[])
        if extra_call and i==0:
            terminal['calls'].append({'name':'wait','input':'{}'})
        (work/'terminal.json').write_text(json.dumps(terminal), encoding="utf-8")
    if inherited:
        work=run/'inherited';work.mkdir()
        artifacts(work)
        (work/'terminal.json').write_text(json.dumps(terminal), encoding="utf-8")
        rows.append(dict(scope='formal',slot=work.name,url=url,caller_script=script,
                         inherited_source={'collection_sha256':'1'*64}))
    (run/'cases.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in rows), encoding="utf-8")
    if extra_call:
        with pytest.raises(ValueError,match='receipt-only preflight'):
            collector.api_collection_main(['moli-admit','--run',str(run)])
        assert not json.loads((run/'contract.json').read_text(encoding="utf-8"))['admitted']
    else:
        collector.api_collection_main(['moli-admit','--run',str(run)])
        assert json.loads((run/'contract.json').read_text(encoding="utf-8"))['admitted']
        plan=json.loads((run/'execution-plan.json').read_text(encoding="utf-8"))
        assert plan['planned_calls']==530-int(inherited)
        assert plan['inherited_calls']==int(inherited)


@pytest.mark.parametrize('product', ['moli', 'cli'])
def test_initialization_freezes_scoring_and_single_script_before_calls(tmp_path, monkeypatch, capsys, product):
    from harness.web_fetch import lexmount_collection as collector
    from lexbench_webfetch.scoring import SCORING_SOURCE_FILES, SCORING_SOURCE_SHA256
    monkeypatch.setenv('WEBSTONE_DATA_HOME',str(tmp_path))
    monkeypatch.setattr(collector,'repository_env',lambda:{'LEXMOUNT_API_KEY':'synthetic','LEXMOUNT_PROJECT_ID':'synthetic'})
    monkeypatch.setattr(subprocess,'Popen',lambda *a,**k:pytest.fail('Initialization invoked a product'))
    (tmp_path/'experiments').mkdir()
    profile, dataset = _collection_profile(tmp_path/'selected-inputs')
    name='moli-local-530-synthetic' if product=='moli' else 'lexmount-cli-530-synthetic'
    run=tmp_path/'experiments'/name
    binary=tmp_path/'synthetic-binary';binary.write_bytes(b'never executed')
    collector.api_collection_main([product+'-init','--run',str(run),'--profile',str(profile),'--binary',str(binary),
        '--binary-sha256',hashlib.sha256(binary.read_bytes()).hexdigest()])
    output=json.loads(capsys.readouterr().out)
    assert output['caller']['wait_ms']==300000
    assert output['caller']['tool']=='functions.exec'
    assert not output['caller']['intermediate_model_returns']
    frozen=json.loads((run/'scoring-contract.json').read_text(encoding="utf-8"))
    assert frozen['scoring_source_sha256']==SCORING_SOURCE_SHA256
    for source in SCORING_SOURCE_FILES:
        assert (run/'private_artifacts/scoring-source'/source.name).read_bytes()==source.read_bytes()
    assert not json.loads((run/'contract.json').read_text(encoding="utf-8"))['admitted']
    collector.api_collection_main([product+'-reserve','--run',str(run),'--url','https://outside.test/'])
    assigned=json.loads((run/'cases.jsonl').read_text(encoding="utf-8"))
    assert assigned['caller_script']==collector.receipt_caller_script(assigned['command'])
    assert assigned['caller_script'].startswith('// @exec: {"yield_time_ms":300000,')
    assert assigned['caller_script'].count('text(')==1
    assert 'functions.wait' not in assigned['caller_script']
    assert not (run/assigned['slot']/'called').exists()


def _complete_synthetic_capture(root, row, contract, *, markdown, receipt_status='saved', duration=1):
    """Supply explicit synthetic telemetry; never execute the reserved product command."""
    from datetime import datetime, timezone
    from harness.web_fetch.lexmount_collection import _trace_terminal
    work = root/row['slot']
    name = 'answer.md' if markdown else 'response.bin'
    raw = b'# saved text' if markdown else json.dumps({'result':{'main_text':'saved text'}}).encode()
    (work/name).write_bytes(raw)
    (work/'called').touch()
    if markdown:
        (work/'debug.log').write_bytes(b'')
    status = {'code':0,'cleanup_complete':True} if markdown else {'status':200}
    status.update(bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest(), elapsed_ms=round((duration-.9)*1000))
    (work/'status.json').write_text(json.dumps(status), encoding='utf-8')
    start = datetime.fromtimestamp(row['reserved_at'], timezone.utc).isoformat()
    end = datetime.fromtimestamp(row['reserved_at']+duration, timezone.utc).isoformat()
    events = [{'event':name,'timestamp':end} for name in
              ('tool_called', 'client_started' if markdown else 'api_started', 'receipt_sent')]
    if markdown:
        events.insert(2, {'event':'group_cleanup_finished','timestamp':end,'complete':True})
    events[-1]['status'] = receipt_status
    (work/'events.jsonl').write_text(''.join(json.dumps(event)+'\n' for event in events), encoding='utf-8')
    data = [('session_meta', {'id':row['agent'], 'source':{'subagent':{'thread_spawn':{
                'agent_path':'/root/'+row['agent']}}}}),
            ('event_msg', {'type':'task_started'}),
            ('turn_context', {'model':contract['model'],'effort':contract['reasoning_effort']}),
            ('response_item', {'type':'custom_tool_call','name':'exec','input':row['caller_script']}),
            ('response_item', {'type':'custom_tool_call_output','output':json.dumps({
                'status':receipt_status,'path':str(work/name)})}),
            ('event_msg', {'type':'token_count','info':{'total_token_usage':{
                'input_tokens':40,'cached_input_tokens':30,'output_tokens':2,'total_tokens':42}}}),
            ('event_msg', {'type':'task_complete','last_agent_message':''})]
    trace = [{'type':kind,'payload':payload,'timestamp':end if i==len(data)-1 else start}
             for i,(kind,payload) in enumerate(data)]
    snapshot = work/'caller.jsonl'
    snapshot.write_text(''.join(json.dumps(event)+'\n' for event in trace), encoding='utf-8')
    terminal = {**_trace_terminal(trace), 'started_at':row['reserved_at'], 'response_saved':True,
        'provider_invocations':1, 'capture_invocations':1, 'protocol_issues':[],
        'cleanup_complete':True, 'session_snapshot':snapshot.relative_to(root).as_posix(),
        'session_snapshot_sha256':hashlib.sha256(snapshot.read_bytes()).hexdigest()}
    (work/'terminal.json').write_text(json.dumps(terminal), encoding='utf-8')


def _admitted_synthetic_collection(tmp_path, monkeypatch, capsys, product, *, preflight_intervals=None):
    from harness.web_fetch import lexmount_collection as collector
    monkeypatch.setenv('WEBSTONE_DATA_HOME', str(tmp_path))
    monkeypatch.setattr(collector, 'repository_env', lambda:{'LEXMOUNT_API_KEY':'synthetic','LEXMOUNT_PROJECT_ID':'synthetic'})
    monkeypatch.setattr(subprocess, 'Popen', lambda *a,**kw:pytest.fail('Lifecycle control invoked a product'))
    profile, _ = _collection_profile(tmp_path/'selection', count=3)
    binary = tmp_path/'binary'; binary.write_bytes(b'never executed')
    run = tmp_path/'experiments'/'health-control'
    collector.api_collection_main([product+'-init','--run',str(run),'--profile',str(profile),
        '--binary',str(binary),'--binary-sha256',hashlib.sha256(binary.read_bytes()).hexdigest()])
    capsys.readouterr()
    contract = json.loads((run/'contract.json').read_text(encoding='utf-8'))
    for index in range(2):
        collector.api_collection_main([product+'-reserve','--run',str(run),'--url',f'https://preflight.test/{index}'])
    capsys.readouterr()
    rows = list(map(json.loads, (run/'cases.jsonl').read_text(encoding='utf-8').splitlines()))
    origin = rows[0]['reserved_at']
    for index, row in enumerate(rows):
        start, end = preflight_intervals[index] if preflight_intervals is not None else (0, 1)
        row = {**row, 'reserved_at':origin+start}
        duration = end-start
        _complete_synthetic_capture(run, row, contract, markdown=product!='api', duration=duration)
    collector.api_collection_main([product+'-admit','--run',str(run)])
    capsys.readouterr()
    return collector, run, contract


@pytest.mark.parametrize('product', ['api', 'cli', 'moli'])
@pytest.mark.parametrize('overlap', [False, True])
@pytest.mark.parametrize('reservation_gap', [0, .25, 2])
def test_preflight_admission_measures_session_overlap(tmp_path, monkeypatch, capsys, product, overlap, reservation_gap):
    from types import SimpleNamespace
    from harness.web_fetch import lexmount_collection as collector
    ticks = iter(1_800_000_000 + index * reservation_gap for index in range(1000))
    monkeypatch.setattr(collector, 'time', SimpleNamespace(time=lambda: next(ticks)))
    intervals = [(0, 2), (1, 3)] if overlap else [(0, 1), (2, 3)]
    if overlap:
        _, run, _ = _admitted_synthetic_collection(tmp_path, monkeypatch, capsys, product,
                                                  preflight_intervals=intervals)
    else:
        with pytest.raises(ValueError, match='Preflight concurrency differs'):
            _admitted_synthetic_collection(tmp_path, monkeypatch, capsys, product,
                                           preflight_intervals=intervals)
        run = tmp_path/'experiments/health-control'
    receipt = json.loads((run/'preflight.json').read_text(encoding='utf-8'))
    assert receipt['max_in_flight'] == (2 if overlap else 1)
    assert receipt['wall_seconds'] == 3
    assert json.loads((run/'contract.json').read_text(encoding='utf-8'))['admitted'] is overlap


@pytest.mark.parametrize('product,wrong', [('cli','api'),('api','cli'),('moli','api'),
                                         ('api','moli'),('cli','moli'),('moli','cli')])
def test_collection_rejects_wrong_mode_commands_without_mutation(tmp_path, monkeypatch, capsys, product, wrong):
    collector, run, _ = _admitted_synthetic_collection(tmp_path, monkeypatch, capsys, product)
    before = {path.relative_to(run):path.read_bytes() for path in run.rglob('*') if path.is_file()}
    for operation in ('reserve','sync'):
        with pytest.raises(ValueError, match='prefix does not match'):
            collector.api_collection_main([wrong+'-'+operation,'--run',str(run)])
        assert {path.relative_to(run):path.read_bytes() for path in run.rglob('*') if path.is_file()} == before


@pytest.mark.parametrize('product,state', [(p,s) for p in ('api','cli','moli')
                                         for s in ('status','journal','ordinary')] + [('api','transport')])
def test_run_quarantine_stops_persistence_failures_and_keeps_product_failures(tmp_path, monkeypatch, capsys, product, state):
    collector, run, contract = _admitted_synthetic_collection(tmp_path, monkeypatch, capsys, product)
    collector.api_collection_main([product+'-reserve','--run',str(run)])
    capsys.readouterr()
    row = json.loads((run/'cases.jsonl').read_text(encoding='utf-8').splitlines()[-1])
    failed = state != 'ordinary' or product != 'api'
    _complete_synthetic_capture(run, row, contract, markdown=product!='api',
                                receipt_status='failed' if failed else 'saved')
    work = run/row['slot']
    if state == 'status':
        (work/'status.json').unlink()
        if product == 'api':
            (work/'error.json').write_text(json.dumps({'code':'ENOSPC','persistence_failed':True}), encoding='utf-8')
        else:
            events = [json.loads(line) for line in (work/'events.jsonl').read_text(encoding='utf-8').splitlines()]
            events.insert(-1, dict(event='tool_error',code='ENOSPC'))
            (work/'events.jsonl').write_text(''.join(json.dumps(event)+'\n' for event in events), encoding='utf-8')
        # A completed failed capture must block the free second slot even before sync.
        (work/'terminal.json').unlink()
    elif state == 'journal':
        events = [json.loads(line) for line in (work/'events.jsonl').read_text(encoding='utf-8').splitlines()]
        (work/'events.jsonl').write_text(''.join(json.dumps(event)+'\n' for event in events[:-1]), encoding='utf-8')
    elif state == 'ordinary':
        status = json.loads((work/'status.json').read_text(encoding='utf-8'))
        status['status' if product == 'api' else 'code'] = 503 if product == 'api' else 1
        (work/'status.json').write_text(json.dumps(status), encoding='utf-8')
    else:
        (work/'status.json').unlink(); (work/'response.bin').unlink()
        (work/'error.json').write_text(json.dumps({'code':'ECONNRESET','persistence_failed':False}), encoding='utf-8')
    before = {path.relative_to(work):path.read_bytes() for path in work.rglob('*') if path.is_file()}
    manifest = (run/'cases.jsonl').read_bytes()
    if state != 'status':
        collector.api_collection_main([product+'-sync','--run',str(run)])
        assert json.loads(capsys.readouterr().out)['acquisition_quarantined'] is (state == 'journal')
    if state in ('status','journal'):
        for _ in range(2):
            with pytest.raises(ValueError, match='Acquisition quarantined'):
                collector.api_collection_main([product+'-reserve','--run',str(run)])
        assert (run/'cases.jsonl').read_bytes() == manifest
        assert json.loads((run/'acquisition-quarantine.json').read_text(encoding='utf-8'))['slot'] == row['slot']
    else:
        collector.api_collection_main([product+'-reserve','--run',str(run)])
        assert json.loads(capsys.readouterr().out)['case_id'] != row['case_id']
        assert not (run/'acquisition-quarantine.json').exists()
    for name, raw in before.items():
        assert (work/name).read_bytes() == raw


@pytest.mark.parametrize('product', ['api','cli','moli'])
@pytest.mark.parametrize('state', ['finalization','missing_receipt','timeout'])
def test_scoring_rejects_capture_persistence_failures_but_records_timeouts(tmp_path, monkeypatch, capsys, product, state):
    collector, run, contract = _admitted_synthetic_collection(tmp_path, monkeypatch, capsys, product)
    rows = []
    for index in range(3):
        collector.api_collection_main([product+'-reserve','--run',str(run)])
        capsys.readouterr()
        row = json.loads((run/'cases.jsonl').read_text(encoding='utf-8').splitlines()[-1])
        rows.append(row)
        last = index == 2
        _complete_synthetic_capture(run, row, contract, markdown=product!='api',
            receipt_status='failed' if last else 'saved',
            duration=contract['timeout_seconds']+1 if last and state=='timeout' else 1)
    work = run/rows[-1]['slot']
    events = [json.loads(line) for line in (work/'events.jsonl').read_text(encoding='utf-8').splitlines()]
    if state == 'missing_receipt':
        events.pop()
    elif state == 'finalization':
        if product == 'api':
            (work/'error.json').write_text(json.dumps({'code':'EIO','persistence_failed':True}), encoding='utf-8')
        else:
            events.insert(-1, dict(event='tool_error',code='EIO'))
    elif product == 'api':
        (work/'error.json').write_text(json.dumps({'code':'TimeoutError','persistence_failed':False}), encoding='utf-8')
    else:
        status = json.loads((work/'status.json').read_text(encoding='utf-8'))
        status['deadline_exceeded'] = True
        (work/'status.json').write_text(json.dumps(status), encoding='utf-8')
        events.insert(-1, dict(event='capture_deadline_exceeded',timestamp=events[-1]['timestamp']))
    (work/'events.jsonl').write_text(''.join(json.dumps(event)+'\n' for event in events), encoding='utf-8')
    before = {path.relative_to(work):path.read_bytes() for path in work.rglob('*') if path.is_file()}
    assert not (run/'acquisition-quarantine.json').exists()
    if state == 'timeout':
        collector.api_collection_main([product+'-score','--run',str(run)])
        assert json.loads(capsys.readouterr().out)['passed'] == 2
        records = [json.loads(line) for line in (run/'scored/results.jsonl').read_text(encoding='utf-8').splitlines()]
        assert not records[-1]['ok'] and records[-1]['provider_metadata']['capture_receipt_status'] == 'failed'
    else:
        with pytest.raises(ValueError, match='scoring export refused'):
            collector.api_collection_main([product+'-score','--run',str(run)])
        assert not (run/'scored').exists() and (run/'acquisition-quarantine.json').exists()
    for name, raw in before.items():
        assert (work/name).read_bytes() == raw


@pytest.mark.parametrize('count,workers', [(2,2),(3,1)])
@pytest.mark.parametrize('product', ['api','cli','moli'])
def test_public_collection_reproduces_from_independent_run_frozen_inputs(tmp_path, monkeypatch, capsys, count, workers, product):
    from harness.web_fetch import lexmount_collection as collector
    home = tmp_path/'home'
    monkeypatch.setenv('WEBSTONE_DATA_HOME', str(home))
    monkeypatch.setattr(collector,'repository_env',lambda:{'LEXMOUNT_API_KEY':'synthetic','LEXMOUNT_PROJECT_ID':'synthetic'})
    monkeypatch.setattr(subprocess,'Popen',lambda *a,**kw:pytest.fail('Synthetic lifecycle invoked a product'))
    profile, source = _collection_profile(tmp_path/'selected', count=count, workers=workers)
    expected = source.read_bytes()
    run = home/'experiments'/'custom-cohort'
    binary = tmp_path/'synthetic-binary'; binary.write_bytes(b'never executed')
    collector.api_collection_main([product+'-init','--run',str(run),'--profile',str(profile),
        '--binary',str(binary),'--binary-sha256',hashlib.sha256(binary.read_bytes()).hexdigest()])
    assert json.loads(capsys.readouterr().out)['cases'] == count
    assert (run/'inputs/dataset.json').read_bytes() == expected
    assert not (home/'experiments/codex-luna-single-530-20261122').exists()
    # The run travels with its references and no longer needs the selection source.
    destination = tmp_path/'relocated'; (destination/'experiments').mkdir(parents=True)
    moved = destination/'experiments'/'custom-cohort'; run.rename(moved); run = moved
    monkeypatch.setenv('WEBSTONE_DATA_HOME', str(destination))
    shutil.rmtree(profile.parent)
    contract = json.loads((run/'contract.json').read_text(encoding='utf-8'))
    assert contract['cases'] == count and contract['max_in_flight'] == workers
    assert contract['timeout_seconds'] == 12.5 and contract['wall_time_budget_seconds'] == 900
    for index in range(workers):
        collector.api_collection_main([product+'-reserve','--run',str(run),'--url',f'https://preflight.test/{index}'])
    capsys.readouterr()
    rows = [json.loads(line) for line in (run/'cases.jsonl').read_text(encoding='utf-8').splitlines()]
    for row in rows:
        _complete_synthetic_capture(run, row, contract, markdown=product!='api')
    collector.api_collection_main([product+'-admit','--run',str(run)])
    assert json.loads(capsys.readouterr().out)['planned_calls'] == count
    for _ in range(count):
        collector.api_collection_main([product+'-reserve','--run',str(run)])
        capsys.readouterr()
        row = json.loads((run/'cases.jsonl').read_text(encoding='utf-8').splitlines()[-1])
        _complete_synthetic_capture(run, row, contract, markdown=product!='api')
    collector.api_collection_main([product+'-reserve','--run',str(run)])
    assert json.loads(capsys.readouterr().out)['remaining'] == 0
    before = {str(path.relative_to(run)):path.read_bytes() for path in run.rglob('*') if path.is_file()}
    collector.api_collection_main([product+'-score','--run',str(run)])
    summary = json.loads(capsys.readouterr().out)
    assert summary['cases'] == summary['passed'] == count and summary['provider_calls_added'] == 0
    assert (run/'scored/dataset.json').read_bytes() == expected
    for index in range(count):
        assert (run/f'scored/sources/case-{index}/reference.txt').read_text(encoding='utf-8') == 'saved text'
    for name, raw in before.items():
        assert (run/name).read_bytes() == raw


@pytest.mark.parametrize('relative', ['profile.json','inputs/dataset.json','inputs/sources/case-0/reference.txt'])
def test_frozen_collection_rejects_input_drift_before_reserving(tmp_path, monkeypatch, relative):
    from harness.web_fetch import lexmount_collection as collector
    monkeypatch.setenv('WEBSTONE_DATA_HOME', str(tmp_path))
    (tmp_path/'experiments').mkdir()
    profile, _ = _collection_profile(tmp_path/'selection')
    binary = tmp_path/'binary'; binary.write_bytes(b'never executed')
    run = tmp_path/'experiments'/'frozen-input-control'
    collector.api_collection_main(['moli-init','--run',str(run),'--profile',str(profile),
        '--binary',str(binary),'--binary-sha256',hashlib.sha256(binary.read_bytes()).hexdigest()])
    (run/relative).write_bytes(b'changed')
    with pytest.raises(ValueError, match='Frozen collection inputs changed'):
        collector.api_collection_main(['moli-reserve','--run',str(run),'--url','https://preflight.test/'])
    assert not (run/'cases.jsonl').exists()


def test_dispatch_tool_uses_the_same_explicit_frozen_input_profile(tmp_path, monkeypatch, capsys):
    from harness.web_fetch import lexmount_collection as collector
    monkeypatch.setenv('WEBSTONE_DATA_HOME', str(tmp_path))
    monkeypatch.setattr(collector, '_RUN_BINDING', tmp_path/'binding.json')
    monkeypatch.setattr(collector, 'repository_env', lambda:{'LEXMOUNT_API_KEY':'synthetic','LEXMOUNT_PROJECT_ID':'synthetic'})
    monkeypatch.setattr(subprocess, 'Popen', lambda *a,**kw:pytest.fail('Tool setup invoked a product'))
    profile, _ = _collection_profile(tmp_path/'selected')
    run = tmp_path/'experiments'/'independent-dispatch'
    binary = tmp_path/'binary'; binary.write_bytes(b'never executed')
    collector.subagent_tool_main(['setup-tool','--run',str(run),'--webfetch-cli',str(binary),
                                  '--profile',str(profile)])
    capsys.readouterr()
    shutil.rmtree(profile.parent)
    collector.subagent_tool_main(['bind-tool','--run',str(run)])
    capsys.readouterr()
    receipt = tmp_path/'preflight.json'
    receipt.write_text(json.dumps(dict(bridge_sha256=hashlib.sha256(BRIDGE.read_bytes()).hexdigest(),
        active_agent_interruption_verified=True, completed_calls=2, wall_seconds=1, max_in_flight=2,
        prompt_template='synthetic prompt', isolation='fresh subagent', results=[dict(
            artificial_wait_control=False, source='subagent', tool_calls=1, cli_invocations=1,
            terminal_usage={'total_tokens':42}) for _ in range(2)])), encoding='utf-8')
    collector.subagent_tool_main(['admit-tool','--run',str(run),'--preflight',str(receipt)])
    assert json.loads(capsys.readouterr().out)['planned_calls'] == 2
    collector.subagent_tool_main(['reserve-tool','--run',str(run),'--case-id','case-0',
                                  '--url','https://example.test/case-0'])
    assert json.loads(capsys.readouterr().out)['scope'] == 'formal'
    contract = json.loads((run/'contract.json').read_text(encoding='utf-8'))
    assert contract['cases'] == 2 and contract['dataset'] == 'inputs/dataset.json'


@pytest.mark.parametrize('fault', [None, 'fsync', 'rename', 'close', 'called', 'open_stdout', 'open_stderr'])
def test_public_dispatch_persists_receipts_and_quarantines_disk_failures(tmp_path, monkeypatch, capsys, fault):
    import select
    from harness.web_fetch import lexmount_collection as collector
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    monkeypatch.setenv('WEBSTONE_DATA_HOME', str(tmp_path))
    monkeypatch.setattr(collector, '_RUN_BINDING', tmp_path/'binding.json')
    monkeypatch.setattr(collector, 'repository_env', lambda:{'LEXMOUNT_API_KEY':'synthetic','LEXMOUNT_PROJECT_ID':'synthetic'})
    profile, _ = _collection_profile(tmp_path/'selected')
    run = tmp_path/'experiments'/'synthetic-dispatch'
    binary = tmp_path/'synthetic-product'
    binary.write_text(f'#!{node}\n'+r'''
const fs=require('node:fs');
fs.appendFileSync(__dirname+'/invocations','called\n');
process.stdout.write('# saved text');
process.stderr.write('Authorization: Bearer synthetic-secret\n');
''', encoding='utf-8')
    binary.chmod(0o700)
    collector.subagent_tool_main(['setup-tool','--run',str(run),'--webfetch-cli',str(binary),
                                  '--profile',str(profile)])
    collector.subagent_tool_main(['bind-tool','--run',str(run)])
    capsys.readouterr()
    rows = []
    for index in (1, 2):
        collector.subagent_tool_main(['reserve-tool','--run',str(run),'--case-id',f'preflight-{index}',
                                      '--url',f'https://preflight.test/{index}'])
        rows.append(json.loads(capsys.readouterr().out))
    env = tmp_path/'synthetic.env'
    env.write_text('LEXMOUNT_API_KEY=synthetic\nLEXMOUNT_PROJECT_ID=synthetic\n', encoding='utf-8')
    preload = tmp_path/'disk-fault.cjs'
    preload.write_text('const fault='+json.dumps(fault)+';\n'+r'''
const fs=require('node:fs'),open=fs.openSync,sync=fs.fsync,rename=fs.renameSync,close=fs.closeSync,write=fs.writeFileSync;
let answerFd,failed=false;
const failure=()=>Object.assign(Error('Synthetic persistence failure'),{code:'EIO'});
fs.openSync=(file,...args)=>{
 if(!failed&&((fault==='open_stdout'&&String(file).endsWith('/answer.md.partial'))||
   (fault==='open_stderr'&&String(file).endsWith('/cli.stderr.log.raw')))){failed=true;throw failure();}
 const fd=open(file,...args);if(String(file).endsWith('/answer.md.partial'))answerFd=fd;return fd;
};
fs.writeFileSync=(file,...args)=>{
 if(fault==='called'&&String(file).endsWith('/called')&&!failed){failed=true;throw failure();}
 return write(file,...args);
};
fs.fsync=(fd,callback)=>{
 if(fault==='fsync'&&fd===answerFd&&!failed){failed=true;return callback(failure());}
 return sync(fd,callback);
};
fs.renameSync=(from,...args)=>{
 if(fault==='rename'&&String(from).endsWith('/answer.md.partial')&&!failed){failed=true;throw failure();}
 return rename(from,...args);
};
fs.closeSync=fd=>{
 const value=close(fd);
 if(fault==='close'&&fd===answerFd&&!failed){failed=true;throw failure();}
 return value;
};
''', encoding='utf-8')
    transport = subprocess.Popen([node,'--require',str(preload),str(BRIDGE),str(run),str(env)],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0)
    try:
        for index, row in enumerate(rows, 1):
            request = dict(jsonrpc='2.0',id=index,method='tools/call',
                params=dict(name='lexmount_fetch',arguments=dict(url=f'https://preflight.test/{index}')))
            transport.stdin.write((json.dumps(request)+'\n').encode()); transport.stdin.flush()
            assert select.select([transport.stdout],[],[],8)[0], 'Missing dispatch receipt'
            reply = json.loads(transport.stdout.readline())
            if fault and index == 2:
                assert reply['error']['code'] == -32000
            else:
                receipt = json.loads(reply['result']['content'][0]['text'])
                assert receipt['status'] == ('failed' if fault else 'saved')
                if not fault:
                    assert (run/row['answer_path']).read_text(encoding='utf-8') == '# saved text'
                    diagnostic = run/'private_artifacts'/row['slot']/'cli.stderr.log'
                    assert 'synthetic-secret' not in diagnostic.read_text(encoding='utf-8')
        remaining, stderr = transport.communicate(timeout=8)
        assert transport.returncode == 0 and not remaining and not stderr
        invocations = run/'private_artifacts/bin/invocations'
        if fault in ('called', 'open_stdout', 'open_stderr'):
            assert not invocations.exists()
        else:
            assert invocations.read_text(encoding='utf-8') == 'called\n'*(1 if fault else 2)
    finally:
        if transport.poll() is None:
            transport.kill(); transport.communicate(timeout=5)


@pytest.mark.parametrize('admitted', [False, True])
@pytest.mark.parametrize('mismatch', [None, 'dataset', 'deadline'])
def test_legacy_dispatch_contract_binds_inputs_without_rewriting_evidence(tmp_path, monkeypatch, capsys, admitted, mismatch):
    from harness.web_fetch import lexmount_collection as collector
    monkeypatch.setenv('WEBSTONE_DATA_HOME', str(tmp_path))
    monkeypatch.setattr(collector, '_RUN_BINDING', tmp_path/'binding.json')
    monkeypatch.setattr(subprocess, 'Popen', lambda *a,**kw:pytest.fail('Legacy input binding invoked a product'))
    profile, _ = _collection_profile(tmp_path/'selection')
    selected = json.loads(profile.read_text(encoding='utf-8'))
    selected['timeout_seconds'] = 12.5 if mismatch == 'deadline' else 300
    profile.write_text(json.dumps(selected), encoding='utf-8')
    run = tmp_path/'experiments'/'legacy-dispatch'; run.mkdir(parents=True)
    (run/'dispatch').mkdir()
    binary = run/'private_artifacts/bin/webfetch-cli'; binary.parent.mkdir(parents=True)
    binary.write_bytes(b'never executed')
    # setup-tool at 3d77c3b2 recorded this contract shape, with no input path or policy fields.
    original = dict(mode='lexmount-dispatch', executable=str(binary), endpoint=collector._ENDPOINT,
        cleanup_runtime=cleanup_runtime(), cli_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        bridge_sha256=hashlib.sha256(BRIDGE.read_bytes()).hexdigest(),
        dataset_sha256='f'*64 if mismatch == 'dataset' else selected['dataset_sha256'],
        dataset_revision='synthetic-historical-revision', content_scope='full', score_scope='full',
        retries=0, formal_collection_admitted=admitted, prompt=collector.LEXMOUNT_CLI_PROMPT,
        prompt_sha256=hashlib.sha256(collector.LEXMOUNT_CLI_PROMPT.encode()).hexdigest())
    (run/'contract.json').write_text(json.dumps(original), encoding='utf-8')
    plan = dict(execution_policy=selected['execution_policy'], wall_time_budget_seconds=900)
    (run/'execution-plan.json').write_text(json.dumps(plan), encoding='utf-8')
    (run/'preflight.json').write_text(json.dumps({'historical_preflight':True}), encoding='utf-8')
    before = {name:(run/name).read_bytes() for name in ('contract.json','execution-plan.json','preflight.json')}
    with pytest.raises(ValueError, match='bind-tool --profile'):
        collector.subagent_tool_main(['bind-tool','--run',str(run)])
    arguments = ['bind-tool','--run',str(run),'--profile',str(profile)]
    if mismatch:
        with pytest.raises(ValueError, match='original contract hash' if mismatch == 'dataset' else 'capture deadline'):
            collector.subagent_tool_main(arguments)
        assert not (run/'input-binding').exists()
    else:
        collector.subagent_tool_main(arguments)
        capsys.readouterr()
        shutil.rmtree(profile.parent)
        collector.subagent_tool_main(['bind-tool','--run',str(run)])
        capsys.readouterr()
        if not admitted:
            receipt = tmp_path/'new-preflight.json'
            receipt.write_text(json.dumps(dict(bridge_sha256=hashlib.sha256(BRIDGE.read_bytes()).hexdigest(),
                active_agent_interruption_verified=True, completed_calls=2, wall_seconds=1, max_in_flight=2,
                prompt_template='synthetic prompt', isolation='fresh subagent', results=[dict(
                    artificial_wait_control=False, source='subagent', tool_calls=1, cli_invocations=1,
                    terminal_usage={'total_tokens':42}) for _ in range(2)])), encoding='utf-8')
            collector.subagent_tool_main(['admit-tool','--run',str(run),'--preflight',str(receipt)])
            capsys.readouterr()
        collector.subagent_tool_main(['reserve-tool','--run',str(run),'--case-id','case-0',
                                      '--url','https://example.test/case-0'])
        assert json.loads(capsys.readouterr().out)['scope'] == 'formal'
        bound = json.loads((run/'input-binding/contract.json').read_text(encoding='utf-8'))
        assert bound['dataset'] == 'input-binding/inputs/dataset.json' and bound['timeout_seconds'] == 300
        assert bound['max_in_flight'] == 2
    for name, raw in before.items():
        assert (run/name).read_bytes() == raw


@pytest.mark.parametrize('damage', [None,'native_call','wrong_model','wrong_effort','earlier_model',
                                   'cleanup_failed','cleanup_missing'])
def test_formal_sync_audits_all_calls_and_caller_contexts(tmp_path, monkeypatch, damage):
    from harness.web_fetch import lexmount_collection as collector
    monkeypatch.setenv('WEBSTONE_DATA_HOME',str(tmp_path))
    monkeypatch.setattr(Path,'home',lambda:tmp_path)
    experiments=tmp_path/'experiments';experiments.mkdir()
    dataset=experiments/'codex-luna-single-530-20261122/dataset.json'
    dataset.parent.mkdir();dataset.write_text('{}', encoding="utf-8")
    run=experiments/'moli-local-530-synthetic';run.mkdir()
    binary=tmp_path/'synthetic-binary';binary.write_bytes(b'never executed')
    script='frozen capture script'
    contract=dict(mode='moli-cli-receipt',executable=str(binary),binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        bridge_sha256=hashlib.sha256(BRIDGE.read_bytes()).hexdigest(),
        collection_sha256=hashlib.sha256(Path(collector.__file__).read_bytes()).hexdigest(),
        dataset=str(dataset),dataset_sha256=hashlib.sha256(dataset.read_bytes()).hexdigest(),admitted=True,
        model='gpt-6-luna',reasoning_effort='medium',receipt_protocol='single_blocking_script_v1')
    (run/'contract.json').write_text(json.dumps(contract), encoding="utf-8")
    work=run/('a'*32);work.mkdir();(work/'answer.md').write_text('saved', encoding="utf-8")
    (work/'events.jsonl').write_text(''.join(json.dumps({'event':name})+'\n'
        for name in ('tool_called','client_started','receipt_sent')), encoding="utf-8")
    if damage != 'cleanup_missing':
        with (work/'events.jsonl').open('a', encoding="utf-8") as stream:
            stream.write(json.dumps({'event':'group_cleanup_finished',
                                     'complete':damage != 'cleanup_failed'})+'\n')
    url='https://example.test/'
    row=dict(case_id='synthetic',scope='formal',slot=work.name,url=url,
        agent='moli_synthetic',reserved_at=0,caller_script=script)
    (run/'cases.jsonl').write_text(json.dumps(row)+'\n', encoding="utf-8")
    payloads=[('session_meta',{'id':'synthetic','source':{'subagent':{'thread_spawn':{
        'agent_path':'/root/moli_synthetic'}}}}),
        ('event_msg',{'type':'task_started'})]
    contexts=[{'model':'gpt-6-luna','effort':'medium'}]
    if damage=='wrong_model':contexts[0]['model']='another-model'
    if damage=='wrong_effort':contexts[0]['effort']='low'
    if damage=='earlier_model':contexts.insert(0,{'model':'another-model','effort':'medium'})
    payloads += [('turn_context',c) for c in contexts]
    payloads += [('response_item',{'type':'custom_tool_call','name':'exec','input':script})]
    if damage=='native_call':
        payloads.append(('response_item',{'type':'web_search_call','action':{'type':'search'}}))
    payloads += [('response_item',{'type':'function_call_output','output':json.dumps({
        'status':'saved','path':str(work/'answer.md')})}),
        ('event_msg',{'type':'token_count','info':{'total_token_usage':{'input_tokens':40,'cached_input_tokens':30,'output_tokens':2,'total_tokens':42}}}),
        ('event_msg',{'type':'task_complete','last_agent_message':''})]
    session=tmp_path/'.codex/sessions/2026/11/26/synthetic.jsonl'
    session.parent.mkdir(parents=True)
    session.write_text(''.join(json.dumps({'type':kind,'payload':p,
        'timestamp':'2026-11-26T00:00:00Z'})+'\n' for kind,p in payloads), encoding="utf-8")
    original_session=session.read_bytes()
    session.write_bytes(original_session+b'{"type":')
    collector.api_collection_main(['moli-sync','--run',str(run)])
    assert not (work/'terminal.json').exists()
    session.write_bytes(original_session)
    collector.api_collection_main(['moli-sync','--run',str(run)])
    terminal=json.loads((work/'terminal.json').read_text(encoding="utf-8"))
    assert bool(terminal['protocol_issues']) == bool(damage)
    snapshot=run/terminal['session_snapshot']
    assert snapshot.read_bytes()==session.read_bytes()
    assert hashlib.sha256(snapshot.read_bytes()).hexdigest()==terminal['session_snapshot_sha256']
    if damage:
        with pytest.raises(ValueError,match='Caller protocol failed'):
            collector.api_collection_main(['moli-reserve','--run',str(run)])
        assert len((run/'cases.jsonl').read_text(encoding="utf-8").splitlines())==1
    else:
        session.unlink()
        (work/'terminal.json').unlink()
        collector.api_collection_main(['moli-sync','--run',str(run)])
        restored=json.loads((work/'terminal.json').read_text(encoding="utf-8"))
        assert restored['usage']==terminal['usage'] and not restored['protocol_issues']


@pytest.mark.parametrize('suffix', ['{"type":', '{"type":"event_msg"}\n{"type":'])
def test_live_session_sync_defers_partial_record_without_accepting_corruption(suffix):
    from harness.web_fetch.lexmount_collection import _session_events
    complete = json.dumps({'type':'event_msg','payload':{'type':'task_complete'}})+'\n'
    assert _session_events(complete+suffix, live=True) is None
    with pytest.raises(ValueError):
        _session_events(complete+suffix, live=False)
    with pytest.raises(ValueError):
        _session_events(complete+'{broken}\n', live=True)
    assert _session_events(b'{"text":"\xe4\xb8',live=True) is None
    with pytest.raises(UnicodeDecodeError):
        _session_events(b'{"text":"\xff"}\n',live=True)
    event={'type':'response_item','payload':{'text':'first\u2028second\u2029third'}}
    assert _session_events(json.dumps(event,ensure_ascii=False)+'\n',live=True)==[event]


def test_visible_child_commentary_is_not_a_clean_receipt():
    from harness.web_fetch.lexmount_collection import _trace_terminal, receipt_protocol_issues
    events=[{'type':'session_meta','timestamp':'2026-11-26T00:00:00Z','payload':{'id':'synthetic'}},
        {'type':'response_item','payload':{'type':'message','role':'assistant','phase':'commentary',
            'content':[{'type':'output_text','text':'Checking whether fetch finished.'}]}},
        {'type':'event_msg','timestamp':'2026-11-26T00:00:01Z',
         'payload':{'type':'task_complete','last_agent_message':''}}]
    projected=_trace_terminal(events)
    assert projected['assistant_messages']
    assert 'unexpected_final_message' in receipt_protocol_issues(projected,'script')


@pytest.mark.parametrize('mode,arguments', [
    ('unknown', []), ('lexmount-api-receipt', []), ('moli-cli', []),
    ('single', ['ENV', '--invoke-url', 'https://example.test/']),
    ('lexmount-dispatch', ['ENV', '--invoke-url', 'https://example.test/']),
    ('lexmount-api', ['--moli-url', 'https://example.test/']),
])
def test_capture_rejects_unsupported_modes_without_acquisition(tmp_path, mode, arguments):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    (tmp_path/'contract.json').write_text(json.dumps(dict(mode=mode,
        deadline=int((time.time()+10)*1000))), encoding='utf-8')
    preload = tmp_path/'no-acquisition.cjs'
    preload.write_text(r'''
const fs=require('node:fs');
const reject=()=>{fs.writeFileSync(__dirname+'/invoked','unexpected');throw Error('Unexpected acquisition');};
global.fetch=reject;require('node:child_process').spawn=reject;
''', encoding='utf-8')
    result = subprocess.run([node,'--require',str(preload),str(BRIDGE),str(tmp_path),*arguments],
        capture_output=True,text=True,timeout=5)
    assert result.returncode != 0 and not result.stdout and not (tmp_path/'invoked').exists()
    assert 'capture mode' in result.stderr or 'Local Moli requires' in result.stderr


@pytest.mark.parametrize('receipt_at', [0, 1])
def test_receipt_script_retains_output_before_empty_completion(receipt_at):
    from harness.web_fetch.lexmount_collection import receipt_caller_script
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    receipt = json.dumps({'status':'saved','path':'answer.md'})+'\n'
    responses = [dict(session_id=1, output=receipt if receipt_at == 0 else ''),
                 dict(session_id=1, output=receipt if receipt_at == 1 else ''),dict(output='')]
    script = receipt_caller_script('synthetic command')
    program = '''const responses=JSON.parse(process.argv[1]),script=process.argv[2];
const outputs=[];const tools={exec_command:async()=>responses.shift(),write_stdin:async()=>responses.shift()};
const AsyncFunction=Object.getPrototypeOf(async function(){}).constructor;
new AsyncFunction('tools','text',script)(tools,value=>outputs.push(value)).then(()=>{
 if(responses.length)throw Error('Missing completion poll');
 process.stdout.write(JSON.stringify(outputs));
});'''
    result = subprocess.run([node,'-e',program,json.dumps(responses),script],
        capture_output=True,text=True,check=True,timeout=5)
    assert json.loads(result.stdout) == [receipt] and not result.stderr


@pytest.mark.parametrize('mode', ['single', 'same-page'])
@pytest.mark.parametrize('outcome', ['late', 'cancel', 'cancel_after_eof', 'invalid_json'])
def test_native_save_deadlines_cancellation_and_input_errors(tmp_path, mode, outcome):
    import os
    import select
    import signal
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    (tmp_path/'contract.json').write_text(json.dumps(dict(mode=mode,
        deadline=int((time.time()+10)*1000))), encoding='utf-8')
    preload = tmp_path/'native-write-control.cjs'
    preload.write_text('const outcome='+json.dumps(outcome)+';\n'+r'''
const fs=require('node:fs'),open=fs.promises.open,now=Date.now;
fs.promises.open=async(...args)=>{
 const handle=await open(...args),write=handle.writeFile.bind(handle);
 handle.writeFile=async(...values)=>{
  fs.writeFileSync(__dirname+'/write-started','started');
  await new Promise(resolve=>setTimeout(resolve,300));
  await write(...values);
  if(outcome==='late')Date.now=()=>now()+60000;
 };
 return handle;
};
''', encoding='utf-8')
    transport = subprocess.Popen([node,'--require',str(preload),str(BRIDGE),str(tmp_path)],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0)
    content = json.dumps('L0: saved text')
    def request(index, response):
        transport.stdin.write((json.dumps(dict(jsonrpc='2.0',id=index,method='tools/call',
            params=dict(name='save',arguments=dict(response=response))))+'\n').encode())
        transport.stdin.flush()
    def reply():
        assert select.select([transport.stdout],[],[],5)[0], 'Missing native save receipt'
        return json.loads(transport.stdout.readline())['result']['content'][0]['text']
    try:
        if outcome == 'invalid_json':
            request(1, '{')
            assert reply() == 'failed'
        request(2, content)
        if outcome in ('cancel', 'cancel_after_eof'):
            deadline = time.monotonic()+5
            while not (tmp_path/'write-started').exists():
                assert time.monotonic()<deadline
                time.sleep(.01)
            if outcome == 'cancel_after_eof':
                transport.stdin.close()
                transport.stdin = None
            os.kill(transport.pid,signal.SIGTERM)
        result = reply()
        if outcome != 'invalid_json':
            assert result == 'failed'
        else:
            assert (result if mode == 'single' else json.loads(result)['status']) == 'saved'
        remaining, stderr = transport.communicate(timeout=5)
        assert not remaining and not stderr
        assert (tmp_path/'open-1.json').read_text(encoding='utf-8') == content
        assert not (tmp_path/'open-2.json').exists()
    finally:
        if transport.poll() is None:
            transport.kill(); transport.communicate(timeout=5)


@pytest.mark.parametrize('mode', ['single', 'same-page'])
@pytest.mark.parametrize('fail', [False, True])
def test_native_capture_flushes_before_acknowledging_or_advancing(tmp_path, mode, fail):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    (tmp_path/'contract.json').write_text(json.dumps(dict(mode=mode,
        deadline=int((time.time()+10)*1000))), encoding='utf-8')
    preload = tmp_path/'flush-control.cjs'
    preload.write_text('const fail='+json.dumps(fail)+';\n'+r'''
const fs=require('node:fs'),open=fs.promises.open;
fs.promises.open=async(...args)=>{
 const descriptor=await open(...args),sync=descriptor.sync.bind(descriptor);
 descriptor.sync=async()=>{
  fs.writeFileSync(__dirname+'/flushed','called');
  if(fail)throw Object.assign(Error('Synthetic flush failure'),{code:'EIO'});
  return sync();
 };
 return descriptor;
};
''', encoding='utf-8')
    content = json.dumps('L0: retained native text')
    requests = [dict(jsonrpc='2.0', id=i, method='tools/call',
        params={'name':'save', 'arguments':{'response':content}}) for i in (1, 2)]
    result = subprocess.run([node, '--require', str(preload), str(BRIDGE), str(tmp_path)],
        input='\n'.join(map(json.dumps, requests))+'\n', capture_output=True, text=True, check=True, timeout=5)
    messages = [json.loads(line) for line in result.stdout.splitlines()]
    texts = [message.get('result',{}).get('content',[{'text':'failed'}])[0]['text'] for message in messages]
    replies = [dict(status=text) if text in ('saved', 'failed') else json.loads(text) for text in texts]
    assert not result.stderr and (tmp_path/'flushed').read_text(encoding='utf-8') == 'called'
    assert (tmp_path/'open-1.json').read_text(encoding='utf-8') == content
    if fail:
        # A failed flush retains its evidence and quarantines later saves.
        assert [reply['status'] for reply in replies] == ['failed', 'failed']
        assert messages[1]['error']['code'] == -32000
        assert not (tmp_path/'open-2.json').exists()
    else:
        assert replies[0]['status'] == 'saved'
        assert replies[1]['status'] == ('failed' if mode == 'single' else 'saved')
        assert (tmp_path/'open-2.json').exists() is (mode == 'same-page')


@pytest.mark.parametrize('phrase', ['Internal Error', 'Failed to fetch'])
@pytest.mark.parametrize('failed', [False, True])
def test_legacy_capture_does_not_treat_error_words_in_page_titles_as_failure(tmp_path, failed, phrase):
    node=shutil.which('node')
    if not node: pytest.skip('Node.js is required')
    (tmp_path/'contract.json').write_text(json.dumps({'mode':'same-page',
        'deadline':int((time.time()+10)*1000)}), encoding="utf-8")
    title=phrase if failed else phrase+' troubleshooting guide (https://example.test/)'
    body=title+'\nSource: open({}); Total lines: 1\nL0: useful content'
    request={'jsonrpc':'2.0','id':1,'method':'tools/call',
        'params':{'name':'save','arguments':{'response':json.dumps(body)}}}
    completed=subprocess.run([node,str(BRIDGE),str(tmp_path)],input=json.dumps(request)+'\n',
        capture_output=True,text=True,check=True,timeout=5)
    reply=json.loads(completed.stdout)['result']
    assert json.loads(reply['content'][0]['text'])['error'] is failed


def _saved_api_cohort(tmp_path, monkeypatch, variant):
    from harness.web_fetch import lexmount_collection as collector
    from harness.web_fetch.native_projection import native_projection_policy
    from lexbench_webfetch.scoring import SCORING_SOURCE_SHA256
    monkeypatch.setenv('WEBSTONE_DATA_HOME', str(tmp_path))
    experiments=tmp_path/'experiments';experiments.mkdir()
    dataset=experiments/'codex-luna-single-530-20261122/dataset.json'
    dataset.parent.mkdir()
    case={'id':'synthetic','name':'Synthetic','category':'synthetic','url':'https://example.test/',
        'expected_any':['page content'],'content_scopes':{'version':1,**{scope:{
            'requirements':{'task_prompt':'Fetch the page.','required_patterns':[{'id':'body','pattern':'page content'}]},
            'evidence':{'scope':'synthetic','source_sha256':'0'*64}} for scope in ('main','full')}}}
    dataset.write_text(json.dumps({'tool':'web_fetch','cases':[case]}), encoding="utf-8")
    run=experiments/'lexmount-api-530-synthetic';run.mkdir()
    contract={'mode':'lexmount-api-receipt','model':'gpt-6-luna','reasoning_effort':'medium',
        'receipt_protocol':'single_blocking_script_v1','request':{'extract':{'url':'{url}'}},
        'bridge_sha256':hashlib.sha256(BRIDGE.read_bytes()).hexdigest(),
        'dataset':str(dataset),'dataset_sha256':hashlib.sha256(dataset.read_bytes()).hexdigest(),
        'native_projection_policy':native_projection_policy('lexmount')}
    (run/'contract.json').write_text(json.dumps(contract), encoding="utf-8")
    (run/'scoring-contract.json').write_text(json.dumps({'scoring_source_sha256':SCORING_SOURCE_SHA256}), encoding="utf-8")
    work=run/'slot';work.mkdir();(work/'called').touch()
    (work/'events.jsonl').write_text(''.join(json.dumps({'event':name,
        'timestamp':'2026-11-26T00:00:00.8Z'})+'\n'
        for name in ('tool_called','api_started','receipt_sent')), encoding="utf-8")
    payload={'result':{'main_text':'page content','title':'Native title','final_url':'https://example.test/final'}}
    if variant=='http_failure': payload={'error':{'message':'page content'}}
    if variant == 'array':
        payload = ["start...truncated...end"]
    if variant == 'string':
        payload = "start...truncated...end"
    raw=(b'not JSON: page content' if variant=='malformed' else json.dumps(payload).encode())
    if variant=='transport_error':
        (work/'error.json').write_text(json.dumps({'code':'ECONNRESET'}), encoding="utf-8")
    else:
        (work/'response.bin').write_bytes(raw)
        (work/'status.json').write_text(json.dumps({'status':429 if variant=='http_failure' else 200,
            'elapsed_ms':100,'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()}), encoding="utf-8")
    script='frozen program'
    saved=variant!='transport_error'
    data=[('session_meta',{'id':'synthetic-session','source':{'subagent':{'thread_spawn':{'agent_path':'/root/agent'}}}}),
        ('event_msg',{'type':'task_started'}),('turn_context',{'model':'gpt-6-luna','effort':'medium'}),
        ('response_item',{'type':'custom_tool_call','name':'exec','input':script}),
        ('response_item',{'type':'custom_tool_call_output','output':json.dumps({'status':'saved' if saved else 'failed',
            'path':str(work/'response.bin')})}),
        ('event_msg',{'type':'token_count','info':{'total_token_usage':{
            'input_tokens':40,'cached_input_tokens':30,'output_tokens':2,'total_tokens':42}}}),
        ('event_msg',{'type':'task_complete','last_agent_message':''})]
    trace=[{'type':kind,'payload':payload,'timestamp':'2026-11-26T00:00:01Z' if i==len(data)-1
            else '2026-11-26T00:00:00Z'} for i,(kind,payload) in enumerate(data)]
    snapshot=run/'trace.jsonl';snapshot.write_text(''.join(json.dumps(e)+'\n' for e in trace), encoding="utf-8")
    terminal={**collector._trace_terminal(trace),'provider_invocations':1,'capture_invocations':1,
        'session_snapshot':'trace.jsonl','session_snapshot_sha256':hashlib.sha256(snapshot.read_bytes()).hexdigest()}
    (work/'terminal.json').write_text(json.dumps(terminal), encoding="utf-8")
    (run/'cases.jsonl').write_text(json.dumps({'scope':'formal','slot':'slot','agent':'agent',
        'case_id':'synthetic','url':case['url'],'caller_script':script})+'\n', encoding="utf-8")
    return collector,run,work,raw


@pytest.mark.parametrize('variant', [
    'array', 'string', 'success', 'http_failure', 'malformed', 'transport_error',
    'incomplete', 'changed_response', 'changed_projection',
])
def test_api_score_public_entry_replays_saved_native_evidence_without_calls(tmp_path, monkeypatch, capsys, variant):
    collector,run,work,raw=_saved_api_cohort(tmp_path,monkeypatch,variant)
    monkeypatch.setattr(subprocess,'Popen',lambda *a,**k:pytest.fail('Offline score started a process'))
    if variant=='incomplete':
        (work/'terminal.json').unlink()
    elif variant=='changed_response':
        (work/'response.bin').write_bytes(b'changed')
    elif variant=='changed_projection':
        contract=json.loads((run/'contract.json').read_text(encoding="utf-8"))
        contract['native_projection_policy']={}
        (run/'contract.json').write_text(json.dumps(contract), encoding="utf-8")
    if variant in ('incomplete','changed_response','changed_projection'):
        with pytest.raises(ValueError,match='Missing completed|integrity failure|projection changed'):
            collector.api_collection_main(['api-score','--run',str(run)])
        assert not (run/'scored').exists()
        return
    collector.api_collection_main(['api-score','--run',str(run)])
    summary=json.loads(capsys.readouterr().out)
    assert summary['cases']==1 and summary['passed']==int(variant=='success')
    assert summary['provider_calls_added']==0 and summary['provider']=='codex-lexmount-api-auto'
    result=json.loads((run/'scored/results.jsonl').read_text(encoding="utf-8"))
    answer=(run/'scored'/result['artifact_path']).read_bytes()
    assert answer==(b'page content' if variant=='success' else b'')
    assert result['provider_metadata']['subagent_usage']['total_tokens']==42
    if variant=='success':
        assert result['title']=='Native title' and result['final_url']=='https://example.test/final'
        assert result['metrics']['title_chars']==len('Native title')
    if variant=='transport_error':
        assert not result['provider_metadata']['raw_response_saved']
        assert result['scoring']['original_output_sha256'] is None
        assert result['provider_metadata']['api_transport_error']=='ECONNRESET'
    else:
        retained=run/'scored'/result['provider_metadata']['raw_response_path']
        assert retained.read_bytes()==raw and (work/'response.bin').read_bytes()==raw
    for name,digest in result['artifact_sha256'].items():
        assert hashlib.sha256((run/'scored'/name).read_bytes()).hexdigest()==digest


def test_scoring_failure_can_resume_offline_without_repeating_captured_calls(tmp_path, monkeypatch, capsys):
    collector,run,work,raw=_saved_api_cohort(tmp_path,monkeypatch,'success')
    original=collector._score_record
    monkeypatch.setattr(collector,'_score_record',lambda item: (_ for _ in ()).throw(RuntimeError('scorer interrupted')))
    with pytest.raises(RuntimeError,match='scorer interrupted'):
        collector.api_collection_main(['api-score','--run',str(run)])
    assert not (run/'scored').exists() and (work/'response.bin').read_bytes()==raw
    monkeypatch.setattr(collector,'_score_record',original)
    monkeypatch.setattr(subprocess,'Popen',lambda *a,**k:pytest.fail('Offline retry invoked a product'))
    collector.api_collection_main(['api-score','--run',str(run)])
    assert json.loads(capsys.readouterr().out)['passed']==1
    complete=(run/'scored/results.jsonl').read_bytes()
    with pytest.raises(FileExistsError,match='already exists'):
        collector.api_collection_main(['api-score','--run',str(run)])
    assert (run/'scored/results.jsonl').read_bytes()==complete


@pytest.mark.parametrize('product', ['api', 'moli'])
def test_offline_score_needs_no_current_acquisition_sources_or_product_binary(tmp_path, monkeypatch, capsys, product):
    collector,run,work,_=_saved_api_cohort(tmp_path,monkeypatch,'success')
    contract=json.loads((run/'contract.json').read_text(encoding="utf-8"))
    contract.update(bridge_sha256='0'*64, collection_sha256='1'*64)
    if product=='moli':
        contract.update(mode='moli-cli-receipt', executable=str(tmp_path/'not-installed'),
                        binary_sha256='2'*64, request={'argv':['fetch','--dump','markdown','{url}']})
        desired=run.with_name('moli-local-530-synthetic')
        run.rename(desired);run=desired;work=run/'slot'
        raw=b'page content'
        (work/'answer.md').write_bytes(raw);(work/'debug.log').write_bytes(b'')
        (work/'status.json').write_text(json.dumps({'code':0,'elapsed_ms':100,
            'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()}), encoding="utf-8")
        events=[json.loads(s) for s in (work/'events.jsonl').read_text(encoding="utf-8").splitlines()]
        for event in events:
            if event['event']=='api_started':event['event']='client_started'
        events.append({'event':'group_cleanup_finished','complete':True})
        (work/'events.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in events), encoding="utf-8")
    (run/'contract.json').write_text(json.dumps(contract), encoding="utf-8")
    monkeypatch.setattr(subprocess,'Popen',lambda *a,**k:pytest.fail('Offline score invoked a product'))
    collector.api_collection_main([product+'-score','--run',str(run)])
    assert json.loads(capsys.readouterr().out)['passed']==1


def test_api_offline_scoring_supports_bounded_process_workers(tmp_path, monkeypatch, capsys):
    collector,run,work,raw=_saved_api_cohort(tmp_path,monkeypatch,'success')
    before=(work/'events.jsonl').read_bytes()
    collector.api_collection_main(['api-score','--run',str(run),'--jobs','2'])
    summary=json.loads(capsys.readouterr().out)
    assert summary['passed']==1 and summary['provider_calls_added']==0
    assert (work/'response.bin').read_bytes()==raw
    assert (work/'events.jsonl').read_bytes()==before
