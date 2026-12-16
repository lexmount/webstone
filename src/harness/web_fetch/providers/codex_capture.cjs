const fs = require('node:fs');
const path = require('node:path');
const readline = require('node:readline');
const { parseEnv } = require('node:util');
const { spawn, execFile } = require('node:child_process');
const { createHash, randomUUID } = require('node:crypto');
const { uptime } = require('node:os');
const CLEANUP_TIMEOUT_MS = 5000;

async function* fileChunks(file) {
    const descriptor = await fs.promises.open(file, 'r');
    const buffer = Buffer.alloc(64 * 1024);
    try {
        let count;
        while ((count = (await descriptor.read(buffer, 0, buffer.length, null)).bytesRead)) {
            yield buffer.subarray(0, count);
        }
    } finally { await descriptor.close(); }
}

async function summarizeFile(file, observe = () => {}) {
    const hash = createHash('sha256');
    let bytes = 0, prefix = Buffer.alloc(0);
    for await (const chunk of fileChunks(file)) {
        observe();
        if (stopping) throw new Error('Capture interrupted');
        hash.update(chunk);
        bytes += chunk.length;
        if (prefix.length < 8192) prefix = Buffer.concat([prefix, chunk.subarray(0, 8192-prefix.length)]);
    }
    return {bytes, sha256:hash.digest('hex'), prefix};
}

async function sanitizeFile(source, target, values, observe) {
    observe();
    const secrets = values.map(value => Buffer.from(value)).sort((a,b) => b.length-a.length);
    const overlap = Math.max(1, ...secrets.map(value => value.length))-1;
    const descriptor = await fs.promises.open(target, 'wx', 0o600);
    let carry = Buffer.alloc(0);
    const consume = async (chunk, final) => {
        const data = Buffer.concat([carry, chunk]);
        const limit = final ? data.length : Math.max(0, data.length-overlap);
        let cursor = 0;
        const output = [];
        while (cursor < limit) {
            let found = -1, secret;
            for (const value of secrets) {
                const index = data.indexOf(value, cursor);
                if (index >= 0 && (found < 0 || index < found)) { found = index; secret = value; }
            }
            if (found < 0 || found >= limit) {
                output.push(data.subarray(cursor, limit));
                cursor = limit;
            } else {
                output.push(data.subarray(cursor, found), Buffer.from('[redacted]'));
                cursor = found+secret.length;
            }
        }
        carry = data.subarray(cursor);
        observe();
        if (output.length) await descriptor.writeFile(Buffer.concat(output));
    };
    try {
        for await (const chunk of fileChunks(source)) {
            observe();
            await consume(chunk, false);
        }
        await consume(Buffer.alloc(0), true);
        observe();
        await descriptor.sync();
        observe();
    } finally { await descriptor.close(); }
}

const syncFile = descriptor => new Promise((resolve, reject) => {
    fs.fsync(descriptor, error => error ? reject(error) : resolve());
});

const [launchFolder, environmentOrMode, invocationOrUrl, assignedUrl] = process.argv.slice(2);
const localStandalone = environmentOrMode === '--moli-url';
const envFile = localStandalone ? null : environmentOrMode;
const invokeFlag = localStandalone ? null : invocationOrUrl;
const invokeUrl = localStandalone ? invocationOrUrl : assignedUrl;
const standalone = localStandalone || invokeFlag === '--invoke-url';
if (invokeFlag && !standalone) throw new Error('Unknown capture invocation');
const readContract = directory => JSON.parse(fs.readFileSync(path.join(directory, 'contract.json')));
const bindingPath = envFile && path.join(path.dirname(envFile), 'runs', '.lexmount-active-run.json');
// Desktop may retain an earlier dispatch argument. Treat the experiment
// directory name as a legacy selector, without opening that directory.
const boundDispatch = launchFolder === '--bound-dispatch' ||
    /^lexmount-api-530-/.test(path.basename(launchFolder));
const folder = boundDispatch
    ? JSON.parse(fs.readFileSync(bindingPath, 'utf8')).run
    : launchFolder;
if (boundDispatch && (typeof folder !== 'string' || !path.isAbsolute(folder))) {
    throw new Error('Invalid capture run path');
}
const contract = readContract(folder);
if (!['single', 'same-page', 'lexmount-cli', 'lexmount-api', 'moli-cli', 'lexmount-dispatch'].includes(contract.mode)
    || (standalone && !['lexmount-cli', 'lexmount-api', 'moli-cli'].includes(contract.mode))) {
    throw new Error('Unsupported capture mode or invocation');
}
if (boundDispatch && contract.mode !== 'lexmount-dispatch') {
    throw new Error('Invalid Lexmount dispatch run');
}
const native = contract.mode === 'single' || contract.mode === 'same-page';
const official = contract.mode === 'lexmount-cli';
const localMoli = contract.mode === 'moli-cli';
if (localStandalone !== localMoli) throw new Error('Local Moli requires its credential-free invocation');
const activeOwners = new Map();
const activeRequests = new Map();
let stopping = false;
let quarantined = false;
let shutdownPromise;
let nativeSaves = Promise.resolve();
function cleanupActiveOwner(owner) {
    const active = activeOwners.get(owner);
    active.cleanup ??= (async () => {
        const complete = await finishOwner(owner, active.runtime, active.event);
        if (complete) {
            try { await active.sanitize?.(); }
            catch { quarantined = true; return false; }
        }
        return complete;
    })();
    return active.cleanup;
}
function shutdown(code) {
    if (native && code !== 0) {
        stopping = true;
        for (const controller of activeRequests.keys()) controller.abort();
    }
    shutdownPromise ??= (async () => {
        // EOF after submitting native responses is a graceful drain. Signals
        // still cancel an in-flight save and wait for its failed receipt.
        if (native && code === 0) await nativeSaves;
        stopping = true;
        const owners = [...activeOwners.entries()];
        for (const [, active] of owners) {
            active.event('transport_stopping', {code});
            active.cancel?.();
        }
        const requests = [...activeRequests.entries()];
        for (const [controller] of requests) controller.abort();
        // finishOwner bounds descendant cleanup itself. Artifact persistence
        // and receipt finalization must finish before transport exit.
        const results = await Promise.all([
            ...owners.map(([owner]) => cleanupActiveOwner(owner)),
            ...owners.map(([, active]) => active.finished.then(() => true)),
            ...requests.map(([, done]) => done.then(() => true)),
            nativeSaves.then(() => true),
        ]);
        process.stdout.write('', () => process.exit(results.every(Boolean) ? code : 1));
    })();
    return shutdownPromise;
}
process.once('SIGTERM', () => void shutdown(143));
process.once('SIGINT', () => void shutdown(130));
const tool = native ? {
    name: 'save',
    description: 'Save the native open response for the scorer.',
    annotations: { readOnlyHint: true, destructiveHint: false },
    inputSchema: {
        type: 'object',
        properties: { response: { type: 'string' } },
        required: ['response'],
        additionalProperties: false,
    },
} : {
    name: 'lexmount_fetch',
    description: 'Fetch the assigned URL once with Lexmount Extract Auto and save the response for scoring.',
    annotations: { readOnlyHint: true, destructiveHint: false, openWorldHint: true },
    inputSchema: {
        type: 'object',
        properties: { url: { type: 'string' } },
        required: ['url'],
        additionalProperties: false,
    },
};

function reply(id, result) {
    process.stdout.write(JSON.stringify({ jsonrpc: '2.0', id, result }) + '\n');
}

function protocolError(id, code, message) {
    process.stdout.write(JSON.stringify({ jsonrpc: '2.0', id: id ?? null,
        error: { code, message } }) + '\n');
}

function receipt(id, saved, active = contract) {
    if (standalone) {
        process.stdout.write(JSON.stringify({ status: saved ? 'saved' : 'failed',
            path: active.answerPath || active.answer || path.join(folder, 'response.bin') }) + '\n');
        return;
    }
    if (['lexmount-cli', 'lexmount-api', 'moli-cli'].includes(active.mode)) {
        const value = { status: saved ? 'saved' : 'failed',
            path: active.answerPath || active.answer || path.join(folder, 'response.bin') };
        return reply(id, { content: [{ type: 'text', text: JSON.stringify(value) }] });
    }
    reply(id, {
        content: [{ type: 'text', text: saved ? 'saved' : 'failed' }],
        ...(saved ? {} : { isError: true }),
    });
}

function log(event, details = {}, active = contract) {
    if (!active.events) return;
    fs.appendFileSync(active.events, JSON.stringify({
        event, timestamp: new Date().toISOString(), ...details,
    }) + '\n', { flush: true });
}

async function finishOwner(owner, runtime, event) {
    try {
        const output = await new Promise((resolve, reject) => {
            execFile(runtime.python, [runtime.source, owner],
                {timeout:CLEANUP_TIMEOUT_MS,killSignal:'SIGKILL'},
                (error, stdout) => error ? reject(error) : resolve(stdout));
        });
        return JSON.parse(output).complete === true;
    } catch (error) {
        event('cleanup_error', { code: error.code ?? error.name });
    }
    return false;
}

async function extractWithCli(id, active = contract, work = folder) {
    if (stopping || quarantined) return receipt(id, false, active);
    const contract = active;
    const folder = work;
    let journalFailed = false;
    const event = (name, details = {}) => {
        try { log(name, details, active); return true; }
        catch { journalFailed = true; quarantined = true; return false; }
    };
    let stdout, stderr, temporary;
    let owner, timer;
    let saved = false;
    let deadlineExceeded = false;
    const observeDeadline = () => {
        deadlineExceeded ||= Date.now() >= contract.deadline;
        return deadlineExceeded;
    };
    const persist = async action => {
        try { return await action(); }
        catch (error) { quarantined = true; throw error; }
    };
    let finishInvocation, cancelWait;
    const finished = new Promise(resolve => { finishInvocation = resolve; });
    try {
        if (!event('tool_called')) throw new Error('Capture journal unavailable');
        try { fs.writeFileSync(path.join(folder, 'called'), '', { flag: 'wx', flush: true }); }
        catch (error) {
            if (error.code !== 'EEXIST') quarantined = true;
            throw error;
        }
        const isMoli = contract.mode === 'moli-cli';
        const runtime = contract.cleanup_runtime;
        if (!runtime || runtime.platform !== process.platform || runtime.identity_signals !== true
            || createHash('sha256').update(fs.readFileSync(runtime.source)).digest('hex') !== runtime.sha256) {
            throw new Error('Missing or changed cleanup runtime');
        }
        // Some OS uptime APIs round to seconds. Use a conservative lower bound
        // so a newly launched child is never mistaken for an older process.
        const born = process.platform === 'darwin' ? Date.now() : Math.floor(uptime()*1000);
        owner = Math.max(1,born-(process.platform === 'darwin' ? 1 : 1000)).toString(16).padStart(16,'0')
            + randomUUID().replaceAll('-','').slice(0,16);
        const owners = [process.env.WEBSTONE_PROCESS_OWNER, owner].filter(Boolean).join(',');
        const env = isMoli ? {} : parseEnv(fs.readFileSync(envFile, 'utf8'));
        const { LEXMOUNT_API_KEY, LEXMOUNT_PROJECT_ID } = env;
        if (!isMoli && (!LEXMOUNT_API_KEY || !LEXMOUNT_PROJECT_ID)) throw new Error('Missing credentials');
        if ((isMoli || standalone) && createHash('sha256').update(fs.readFileSync(contract.executable)).digest('hex') !== contract.binary_sha256) {
            throw new Error('Executable changed');
        }
        temporary = contract.answer + '.partial';
        stdout = await persist(() => fs.openSync(temporary, 'wx'));
        const rawStderr = contract.stderr + '.raw';
        stderr = await persist(() => fs.openSync(rawStderr, 'wx', 0o600));
        const started = performance.now();
        if (!event('client_launch')) throw new Error('Capture journal unavailable');
        // Retain ownership before launching so forced-termination cleanup can
        // recover it from the private event journal independently of this PID.
        if (!event('ownership_assigned', {owner})) throw new Error('Capture journal unavailable');
        const sanitize = async () => {
            // Acquisition has stopped. Bound its failed-result preservation
            // separately so an ordinary timeout can still retain diagnostics.
            const finalizationDeadline = Math.max(contract.deadline, Date.now()) + CLEANUP_TIMEOUT_MS;
            const observe = () => {
                observeDeadline();
                if (stopping || Date.now() >= finalizationDeadline) throw new Error('Diagnostic preservation interrupted');
            };
            observe();
            await syncFile(stderr);
            await sanitizeFile(rawStderr, contract.stderr, isMoli ? [] : [LEXMOUNT_API_KEY, LEXMOUNT_PROJECT_ID], observe);
            // Only confirmed cleanup can reach here. Keep the private 0600
            // spool for recovery if cleanup or sanitized persistence fails.
            observe();
            fs.unlinkSync(rawStderr);
        };
        activeOwners.set(owner, {runtime, event, sanitize, finished, cancel:() => cancelWait?.()});
        const args = isMoli ? ['fetch', '--dump', 'markdown', '--log-level', 'debug', contract.url]
            : ['extract', '--url', contract.url];
        const localEnvironment = Object.fromEntries([
            'HOME', 'PATH', 'TMPDIR', 'SSL_CERT_FILE', 'SSL_CERT_DIR', 'CURL_CA_BUNDLE',
            'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy',
            'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
        ].filter(key => process.env[key] !== undefined).map(key => [key, process.env[key]]));
        if (stopping || quarantined) throw new Error('Capture transport unavailable');
        if (Date.now() >= contract.deadline) {
            throw Object.assign(new Error('Capture deadline reached'), {code:'DeadlineExceeded'});
        }
        const child = spawn(contract.executable, args, {
            cwd: folder,
            env: {...(isMoli ? localEnvironment : {
                HOME: folder,
                PATH: process.env.PATH,
                LEXMOUNT_API_KEY,
                LEXMOUNT_PROJECT_ID,
                LEXMOUNT_WEBFETCH_BASE_URL: contract.endpoint,
            }), WEBSTONE_PROCESS_OWNER:owners},
            stdio: ['ignore', stdout, stderr],
            detached: true,
        });
        const exit = await new Promise(resolve => {
            cancelWait = () => resolve({code:null, error:'CaptureCancelled'});
            const settle = outcome => resolve(Date.now() >= contract.deadline
                ? {code:null, error:'DeadlineExceeded'} : outcome);
            timer = setTimeout(() => {
                resolve({code:null, error:'DeadlineExceeded'});
            }, Math.max(0, contract.deadline - Date.now()));
            child.on('error', error => settle({ error: error.code }));
            child.on('close', (code, signal) => settle({ code, signal }));
            child.on('spawn', () => {
                if (!event('client_started', {process_group:child.pid})) {
                    void cleanupActiveOwner(owner).then(() => resolve({error:'JournalWriteError'}));
                }
            });
        });
        clearTimeout(timer);
        exit.cleanup_complete = await cleanupActiveOwner(owner);
        event('group_cleanup_finished', { process_group: child.pid, complete: exit.cleanup_complete });
        if (!exit.cleanup_complete) {
            quarantined = true;
            throw new Error('Process group cleanup incomplete');
        }
        if (stopping || journalFailed) throw new Error('Transport was interrupted');
        observeDeadline();
        const output = await persist(() => summarizeFile(temporary, observeDeadline));
        if (stopping || journalFailed) throw new Error('Transport was interrupted');
        event('client_finished', { ...exit, elapsed_ms: performance.now() - started });
        if (exit.code === 0 || isMoli || standalone) {
            await persist(() => syncFile(stdout));
            if (stopping || journalFailed) throw new Error('Transport was interrupted');
            observeDeadline();
            await persist(() => fs.renameSync(temporary, contract.answer));
            const engine = output.prefix.toString('utf8').match(/^- \*\*Engine:\*\* ([\w-]+)$/m);
            event('answer_saved', {
                bytes: output.bytes,
                sha256: output.sha256,
                engine: engine && engine[1] !== '-' ? engine[1] : null,
            });
            if (isMoli || standalone) await persist(() => fs.writeFileSync(path.join(folder, 'status.json'), JSON.stringify({
                ...exit, bytes: output.bytes, elapsed_ms: performance.now() - started,
                sha256: output.sha256, deadline_exceeded:observeDeadline(),
            }), { flag: 'wx', flush: true }));
            saved = exit.code === 0 && exit.cleanup_complete && !journalFailed && !observeDeadline();
        }
    } catch (error) {
        saved = false;
        event('tool_error', { code: error.code ?? error.name });
    } finally {
        try {
            if (timer !== undefined) clearTimeout(timer);
            if (owner && activeOwners.has(owner)) {
                if (await cleanupActiveOwner(owner)) activeOwners.delete(owner);
                else quarantined = true;
            }
            for (const descriptor of [stdout, stderr]) {
                if (descriptor === undefined) continue;
                try { fs.closeSync(descriptor); }
                catch (error) {
                    saved = false; quarantined = true;
                    event('tool_error', {code:error.code ?? error.name});
                }
            }
            if (observeDeadline()) {
                saved = false;
                event('capture_deadline_exceeded', {deadline:contract.deadline});
            }
            if (!event('receipt_sent', { status: saved ? 'saved' : 'failed' })) saved = false;
            if (saved && observeDeadline()) {
                saved = false;
                event('capture_deadline_exceeded', {deadline:contract.deadline});
                event('receipt_sent', {status:'failed'});
            }
            receipt(id, saved, active);
        } finally {
            finishInvocation();
        }
    }
}

function dispatchContract(url) {
    if (typeof url !== 'string') throw new Error('Invalid URL');
    const key = createHash('sha256').update(url).digest('hex');
    const reservation = JSON.parse(fs.readFileSync(path.join(folder, 'dispatch', key + '.json')));
    if (reservation.url !== url || !/^[a-f0-9]{32}$/.test(reservation.slot) ||
        !Number.isSafeInteger(reservation.deadline)) {
        throw new Error('Invalid reservation');
    }
    const slot = reservation.slot;
    const privateFolder = path.join(folder, 'private_artifacts', slot);
    return {
        work: path.join(privateFolder, 'work'),
        active: {
            mode: 'lexmount-cli', url, deadline: reservation.deadline,
            executable: contract.executable, endpoint: contract.endpoint,
            cleanup_runtime: contract.cleanup_runtime,
            answer: path.join(folder, slot, 'answer.md'), answerPath: slot + '/answer.md',
            stderr: path.join(privateFolder, 'cli.stderr.log'),
            events: path.join(folder, 'private_artifacts', 'live-logs', slot, 'events.jsonl'),
        },
    };
}

let savedCount = 0;
const seenLines = new Set();

function saveNative(id, response) {
    const result = nativeSaves.then(() => persistNative(id, response));
    nativeSaves = result.catch(() => {});
    return result;
}

async function persistNative(id, response) {
    if (quarantined) return protocolError(id, -32000, 'Capture transport unavailable');
    if (stopping || Date.now() >= contract.deadline) return receipt(id, false);
    if (typeof response !== 'string' || (savedCount && contract.mode === 'single')) {
        return receipt(id, false);
    }
    const data = JSON.parse(response);
    const controller = new AbortController();
    let finish;
    activeRequests.set(controller, new Promise(resolve => { finish = resolve; }));
    try {
        let descriptor;
        try {
            descriptor = await fs.promises.open(path.join(folder, `open-${savedCount + 1}.json`), 'wx');
            try { await descriptor.writeFile(response); await descriptor.sync(); }
            finally { await descriptor.close(); }
        } catch (error) { quarantined = true; throw error; }
        savedCount += 1;
        if (stopping || controller.signal.aborted || Date.now() >= contract.deadline) return receipt(id, false);
        if (contract.mode === 'single') return receipt(id, true);

        // The native text response starts with one tool-generated header. Lines
        // from the page are numbered, so only use the unnumbered header for refs.
        const body = typeof data === 'string' ? data : '';
        const index = body.search(/^L\d+(?:@P\d+(?:-\d+)?)?:/m);
        const header = index < 0 ? body : body.slice(0, index);
        const ref = header.match(/^cite(turn\d+view\d+) .*?; Source: open\(/m)?.[1];
        const total = header.match(/; Total lines: (\d+)/)?.[1];
        const numbers = [...body.matchAll(/^L(\d+)(?:@P\d+(?:-\d+)?)?:/gm)]
            .map(match => Number(match[1]));
        const previous = seenLines.size;
        for (const number of numbers) seenLines.add(number);
        const result = {
            status: 'saved',
            ref_id: ref || null,
            total_lines: total === undefined ? null : Number(total),
            first_line: numbers[0] ?? null,
            last_line: numbers.at(-1) ?? null,
            new_lines: seenLines.size - previous,
            error: /^(?:Error:\s*)?(?:Failed to fetch(?:\s+https?:\/\/\S+(?::\s.*)?)?\s*$|Internal Error(?:\s*\(\))?\s*$)/m.test(header),
        };
        if (stopping || controller.signal.aborted || Date.now() >= contract.deadline) return receipt(id, false);
        return reply(id, { content: [{ type: 'text', text: JSON.stringify(result) }] });
    } finally {
        activeRequests.delete(controller);
        finish();
    }
}

async function handle({ method, id, params }, active = contract, work = folder) {
    if (method === 'tools/call' && (stopping || quarantined)) {
        return protocolError(id, -32000, 'Capture transport unavailable');
    }
    const contract = active;
    const folder = work;
    const dispatch = contract.mode === 'lexmount-dispatch';
    const event = (name, details = {}) => log(name, details, active);
    if (dispatch) {
        fs.mkdirSync(path.join(folder, 'private_artifacts'), { recursive: true });
        fs.appendFileSync(path.join(folder, 'private_artifacts', 'transport.events.jsonl'),
            JSON.stringify({ timestamp: new Date().toISOString(), method, id,
                protocolVersion: params?.protocolVersion }) + '\n', { flush: true });
    }
    if (id === undefined) return;
    if (method === 'initialize') {
        if (typeof params?.protocolVersion !== 'string') {
            return protocolError(id, -32602, 'Invalid initialize parameters');
        }
        reply(id, {
            protocolVersion: params.protocolVersion,
            serverInfo: { name: native ? 'capture' : 'lexmount', version: '1' },
            capabilities: { tools: {} },
        });
    } else if (method === 'tools/list') {
        reply(id, { tools: [tool] });
    } else if (method === 'tools/call') {
        if (dispatch) {
            try {
                if (params?.name !== tool.name || Object.keys(params.arguments ?? {}).join() !== 'url') {
                    throw new Error('Invalid arguments');
                }
                const { active, work } = dispatchContract(params.arguments.url);
                if (Date.now() >= active.deadline) {
                    log('tool_rejected', { reason: 'deadline' }, active);
                    return receipt(id, false, active);
                }
                if (active.mode === 'moli-cli' || active.mode === 'lexmount-cli') {
                    return await extractWithCli(id, active, work);
                }
                return await handle({ method, id, params }, active, work);
            } catch {
                return reply(id, { isError: true, content: [{ type: 'text', text: 'No active reservation' }] });
            }
        }
        if (native) {
            if (params?.name !== tool.name || Date.now() >= contract.deadline) {
                return receipt(id, false);
            }
            try {
                return await saveNative(id, params.arguments?.response);
            } catch {
                return receipt(id, false);
            }
        }
        if (params?.name !== tool.name || params.arguments?.url !== contract.url ||
            Object.keys(params.arguments).length !== 1 || Date.now() >= contract.deadline) {
            return receipt(id, false, active);
        }
        if (official || localMoli) return extractWithCli(id);
        try {
            event('tool_called');
            fs.writeFileSync(path.join(folder, 'called'), '', { flag: 'wx' });
        } catch (error) {
            if (error.code !== 'EEXIST') quarantined = true;
            return receipt(id, false, active);
        }
        const controller = new AbortController();
        let persistenceFailed = false;
        const persist = action => {
            try { return action(); }
            catch (error) { persistenceFailed = true; quarantined = true; throw error; }
        };
        const persistAsync = async action => {
            try { return await action(); }
            catch (error) { persistenceFailed = true; quarantined = true; throw error; }
        };
        let requestFinished;
        activeRequests.set(controller, new Promise(resolve => { requestFinished = resolve; }));
        const deadlineTimer = setTimeout(() => controller.abort(
            new DOMException('Capture deadline reached', 'TimeoutError')),
            Math.max(1, contract.deadline-Date.now()));
        try {
            const env = parseEnv(fs.readFileSync(envFile, 'utf8'));
            persist(() => event('api_started'));
            const started = performance.now();
            const response = await fetch((contract.endpoint || 'https://api.lexmount.com') + '/v1/extract', {
                method: 'POST',
                redirect: 'error',
                headers: {
                    'Content-Type': 'application/json',
                    'X-API-Key': env.LEXMOUNT_API_KEY,
                    'X-Project-Id': env.LEXMOUNT_PROJECT_ID,
                },
                body: JSON.stringify({
                    extract: { url: contract.url, options: { engine_preference: 'auto' } },
                }),
                signal: controller.signal,
            });
            const assertActive = () => {
                if (Date.now() >= contract.deadline) throw new DOMException('Capture deadline reached', 'TimeoutError');
                if (stopping || controller.signal.aborted) throw new DOMException('Capture disconnected', 'AbortError');
            };
            assertActive();
            const temporary = path.join(folder, 'response.bin.partial');
            const descriptor = await persistAsync(() => fs.promises.open(temporary, 'wx'));
            const hash = createHash('sha256');
            let bytes = 0;
            try {
                for await (const chunk of response.body ?? []) {
                    assertActive();
                    await persistAsync(() => descriptor.writeFile(chunk));
                    hash.update(chunk);
                    bytes += chunk.length;
                }
                assertActive();
                await persistAsync(() => descriptor.sync());
            } finally { await persistAsync(() => descriptor.close()); }
            assertActive();
            persist(() => fs.linkSync(temporary, path.join(folder, 'response.bin')));
            persist(() => fs.unlinkSync(temporary));
            persist(() => fs.writeFileSync(path.join(folder, 'status.json'), JSON.stringify({
                status: response.status, bytes,
                sha256: hash.digest('hex'),
                elapsed_ms: performance.now() - started,
                headers: { 'content-type': response.headers.get('content-type'),
                    'x-request-id': response.headers.get('x-request-id') },
            }), { flag: 'wx', flush: true }));
            persist(() => event('api_finished', { status: response.status, bytes,
                elapsed_ms: performance.now() - started }));
            assertActive();
            persist(() => event('receipt_sent', { status: 'saved' }));
            assertActive();
            receipt(id, true, active);
        } catch (error) {
            controller.abort();
            const code = [error.cause?.code, error.code, error.name]
                .find(value => typeof value === 'string' && /^[A-Za-z0-9_]+$/.test(value)) || 'Error';
            try {
                persist(() => fs.writeFileSync(path.join(folder, 'error.json'), JSON.stringify({
                    code, persistence_failed:persistenceFailed,
                }), {flag:'wx', flush:true}));
            } catch { /* The task receipt remains available when disk evidence fails. */ }
            try { persist(() => event('receipt_sent', {status:'failed'})); }
            catch { /* A journal failure must not replace the failed capture receipt. */ }
            receipt(id, false, active);
        } finally {
            clearTimeout(deadlineTimer);
            activeRequests.delete(controller);
            requestFinished();
        }
    } else if (method === 'ping') {
        reply(id, {});
    } else {
        // New clients probe server/discover before falling back to initialize.
        // An empty successful response prevents that protocol fallback.
        process.stdout.write(JSON.stringify({ jsonrpc: '2.0', id,
            error: { code: -32601, message: 'Method not found' } }) + '\n');
    }
}

if (standalone) {
    void handle({ method: 'tools/call', id: 1,
        params: { name: tool.name, arguments: { url: invokeUrl } } }).catch(() => receipt(1, false));
} else {
    readline.createInterface({ input: process.stdin }).on('line', line => {
        let request;
        try {
            request = JSON.parse(line);
        } catch {
            return protocolError(null, -32700, 'Invalid JSON');
        }
        if (!request || typeof request !== 'object' || typeof request.method !== 'string') {
            return protocolError(request?.id, -32600, 'Invalid request');
        }
        void handle(request).catch(() => protocolError(request.id, -32603, 'Request failed'));
    }).on('close', () => {
        void shutdown(0);
    });
}
