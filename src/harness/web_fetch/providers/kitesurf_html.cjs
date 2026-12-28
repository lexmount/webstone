// Only the local container is eligible. The protocol returns the complete live DOM.
const ws = new WebSocket("ws://127.0.0.1:18787/devtools/browser");
const pending = new Map();
let seq = 0;
function send(method, params, sessionId) {
    return new Promise((resolve, reject) => {
        const id = ++seq;
        pending.set(id, {resolve, reject});
        ws.send(JSON.stringify({id, method, params, sessionId}));
    });
}
ws.onmessage = event => {
    const {id, result, error} = JSON.parse(event.data);
    if (!pending.has(id)) return;
    const request = pending.get(id);
    pending.delete(id);
    if (error) request.reject(Error(error.message));
    else request.resolve(result);
};
ws.onerror = () => { process.exitCode = 1; };
ws.onopen = async () => {
    let targetId;
    try {
        ({targetId} = await send("Target.createTarget", {url:"about:blank"}));
        const {sessionId} = await send("Target.attachToTarget", {targetId, flatten:true});
        const [, , url, lang] = process.argv;
        if (lang) await send("Network.setExtraHTTPHeaders", {headers:{"Accept-Language":lang}}, sessionId);
        const nav = await send("Page.navigate", {url}, sessionId);
        if (nav.errorText) throw Error(nav.errorText);
        const {result} = await send("Runtime.evaluate", {
            expression:"document.documentElement.outerHTML", returnByValue:true
        }, sessionId);
        if (typeof result.value !== "string") throw Error("HTML unavailable");
        process.stdout.write(result.value);
    } catch (e) {
        console.error(e.message);
        process.exitCode = 1;
    } finally {
        if (targetId) await send("Target.closeTarget", {targetId});
        ws.close();
    }
};
