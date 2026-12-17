# Native Codex subagent collection

The native single-fetch and autonomous multiple-fetch methods use the Codex
agent's built-in `collaboration.spawn_agent` capability. Each case starts with
`fork_turns: "none"`. Native dispatch is performed by the parent agent using that
tool. Capture and offline trajectory projections live in
`harness.web_fetch.native_subagent`; scoring and reporting keep their existing
Web Fetch owners.

## Inputs and dispatch

Keep the case roster, prompts, acquisition contract, execution plan, source
hashes and publication profile outside Git under `WEBSTONE_DATA_HOME`. Freeze
the selected dataset and scorer before collection. Follow
[`docs/benchmark-execution.md`](../../../docs/benchmark-execution.md) for preflight,
resource admission and resume. The parent must own one admission scope, count
every dispatched unfinished child against `max_in_flight`, and interrupt expired
children before freeing their slots. Resume from retained dispatch and terminal
receipts before selecting another case. A tool timeout does not release a slot
while its child remains active.

Pass the frozen prompt plus only the target URL and a unique delivery path to
each child. Reference answers, acceptance contracts and sibling results stay in
the parent. Use a new task name and directory for each physical call; an
unfinished reservation is reconciled before reuse. Never start an unrecorded
replacement because an answer is missing or a score is low.

The parent supplies these arguments directly to `collaboration.spawn_agent`:

```javascript
{
  task_name: slot,
  fork_turns: "none",
  model: contract.model,
  reasoning_effort: contract.reasoning_effort,
  message: contract.prompt_template + "\nURL: " + targetUrl
    + "\n" + contract.delivery_label + ": " + answerPath
}
```

The prompt and delivery label are external frozen inputs, including their
original language. Keep their hashes in the contract. Set the fetch budget to
one for single-fetch and to unlimited for autonomous multiple-fetch. The latter
leaves the fetch tools and methods to each child within the frozen allowed-action
policy. Record that policy separately from acquisition count. The historical
prompts prohibit Browser Use click, scroll, input and other interactive actions;
retain that restriction when the owner selects it. An explicitly selected action
restriction is not itself a protocol defect or a reason to rerun saved calls.
Do not infer permission for browser interaction merely from an unlimited fetch
budget, or prescribe `openPage` or another route within the permitted tools.
The child chooses retrieval tools, parameters and intermediate observations.
It may inspect fetched content, discover available tools, reason about progress,
and select further acquisitions within the frozen budget. Preserve these actual
strategy costs in its token and timing receipts. Do not make receipt-only
intermediate outputs or silence a condition for native-method validity.
Moli-only collections retain their separate provider-route contract.
The original comparison used a 300-second case deadline, zero retries, two
concurrent children and full-content scoring. These are instance settings.

Retain the parent spawn call and child ID, raw child trajectory, delivery bytes,
terminal state, actual duration and final cumulative token receipt.
`dispatch_checks` compares retained spawn arguments against the exact expected
message, model, effort, task name and clean-history setting. It returns `None`
for plaintext equality when the parent log contains an encrypted message;
other checks still run. A false result fails the dispatch check. An unknown
result remains unknown in the retained proof.

## Single-fetch native capture

The original single-fetch collection saved the untouched native tool return
without asking the child to rewrite its text. Load the following capture
functions execution-side in the child's
`functions.exec` invocation. The helper source stays in the execution runtime;
do not print it to the child or transcribe it into another model-generated call.
Bind `executionRoot`,
`directory` and `fetchArguments` from the admitted contract before use. The
directory must already exist and belong exclusively to that case.

```javascript
let helper = await tools.exec_command({
  cmd: "uv run --frozen --no-cache --no-sync python -m harness.web_fetch.native_subagent --capture-script",
  workdir: executionRoot, max_output_tokens: 4000
});
let helperOutput = helper.output || "";
while (helper.session_id) {
  helper = await tools.write_stdin({session_id:helper.session_id,max_output_tokens:4000});
  helperOutput += helper.output || "";
}
if (helper.exit_code !== 0) throw new Error("Capture helper unavailable");
const {captureNative} = new Function(
  "tools", "notify", "executionRoot",
  helperOutput + "\nreturn {captureNative};"
)(tools, notify, executionRoot);
```

Keep helper loading and use in the same `functions.exec` invocation. This
runtime discards local variables between invocations. The child chooses and
completes its retrieval steps before deciding what to deliver. Keep the selected
actual delivery in the execution runtime, for example with
`store("final_delivery", value)`. Then save it once:

```javascript
await captureNative(directory, chosenToolName, chosenArguments,
  load("final_delivery"));
```

This save example prescribes no acquisition tool, route or number of fetches.
The fetch budget belongs to the admitted contract. The wrapper awaits preparation
and persistence; do not omit the outer `await`. Saving an already retained value
performs no new fetch and leaves `fetch_ms` unavailable. The helper also supports
an acquisition callback, but that shortcut must not become the default retrieval
strategy in an autonomous collection prompt. The wrapper emits a bounded status/path/timestamp summary and the full receipt
hash. The complete receipt, including every block and artifact hash, stays in
`receipt.json` beside the saved content. End the child after delivery and retain its actual terminal state.
Exclusive save claims, raw JSON, ordered text, binary blocks, hashes and timers
keep their existing owner.

Autonomous multiple-fetch children may inspect intermediate fetched bodies and
choose how to fetch. The final selected delivery is saved execution-side without
printing its body as part of the save receipt.
Once the final delivery is saved, return only a small save receipt
(status, path, byte count and hash). Never read the delivered body back for
confirmation or print it again. The same rule applies to single-fetch.
The final save must use `await captureNative(...)` above (with a string delivery or the
untouched selected native envelope); its execution-side writer returns only the
receipt. Do not append `cat`, `head`, `tail`, previews or model summaries to that
save. File writing runs in the execution layer; the model need not reproduce
bytes already held there.
Use the same capture wrapper in a distinct per-call directory when preserving
multiple raw returns. Preserve the selected delivery and all raw calls; leave
absent delivery absent. Capture does not transform a model-written delivery into
a synthetic native response.

Do not instruct children to emit extra progress messages, poll completion, read
back the delivered file or sleep after saving for the harness's convenience.
The native model's own acquisition strategy is not rejected for intermediate
messages or polling. After the final save receipt, end the child; retain any
unavoidable terminal status separately. The parent reclaims the child slot
only after its terminal state is observed. Do not instruct the child to stay
pending until interrupted just to suppress a final status.

Freeze the delivery boundary before calls: session start through the execution
layer's successful save receipt is delivery latency; session start through
termination is total lifecycle latency. Keep the post-delivery interval separate.
`save_native_response` now retains `saved_at` in its receipt. `delivery_timing`
projects these intervals and leaves a missing receipt unavailable. Historical
receipts without timestamps may use a hash-bound successful save-command
completion from the runtime trace, labeled as that boundary; never substitute
filesystem mtime or the parent's next poll. Keep the original timing unchanged.
Retain all actual child tokens. Do not subtract estimated confirmation/polling
cost to present a contaminated execution as a clean one.

## Offline audit, usage and scoring

Read the saved JSONL trajectory and first verify its SHA256 against the terminal
receipt. Extract `response_item` payloads of type `function_call` or
`custom_tool_call` for `assess_protocol`. This preserves namespaces when the
short tool name is just `js`, separates inventory probes from browser-control
attempts and identifies Lexmount tool attempts. Retain the flags with their raw
call IDs; do not remove flagged cases or change their answers.

`audit_single_open` checks the original native open routes using runtime
`item_completed` events. An MCP call with its nested native extension is one
logical invocation. It rejects multiple opens, changed URLs and unexpected
request arguments. Mixed MCP/extension events require an explicit `parent_id`
association; matching URL text alone does not establish nesting. This historical
open-route audit is not a restriction on future native fetch tool selection.
Retain and inspect shell commands separately.

`trace_telemetry` projects whole-tool call durations and the last cumulative
`token_count.info.total_token_usage`, leaving unmatched durations and missing
usage unavailable. It does not sum intermediate cumulative receipts. Store the
returned `terminal_usage` in result `provider_metadata`; the existing
`report_usage.token_usage` validates and aggregates it. Cached input is already
part of input, and reasoning output is already part of output.

Audit the final delivery using its retained artifact, save-command completion
and original trajectory. Check whether the save returned the delivered body or
whether the harness required a later preview/readback. Intermediate tool results
and assistant messages are not delivery violations. Inspect frozen instructions
and execution source to distinguish harness-imposed work from the native model's
own strategy. A body appearing anywhere in a trace is not proof that the final
delivery was read back. Do not apply an all-output receipt-only validator to an
autonomous native fetch run. A single execution may legitimately include both
intermediate observations and final saving; an outer call ID alone does not
separate them. Unknown delivery boundaries stay unknown rather than becoming an
automatic rerun. Keep original attempts and actual token receipts; never subtract
estimated overhead or silently retry. Artifact hashes, acquisition budgets,
provider route and completion still need their own evidence.

Score the preserved delivery with the frozen `lexbench_webfetch.scoring.score_attempt`
and `lexbench_webfetch.metrics.task_passed` / `task_measured` APIs. Bind the dataset,
reference and scorer hashes; retain missing-file and deadline states in the
record. The scorer receives full scope and the actual `ok` state. Reuse the
saved-matrix composition, report checks and package/publish commands documented
in [README.md](README.md). The external report profile selects frozen records;
rebuilding a report does not acquire or rescore provider responses.

## Source provenance and offline controls

The capture functions were extracted from the frozen provider source with
SHA256 `d6d198f453bb02ab43413b67355e3885047d63eebfac189103da14865b8abfdb`.
The open audit and namespace-aware protocol audit were moved from their
run-local scripts into parameterized functions. The telemetry projection keeps
the existing whole-call timing and cumulative-usage conventions. Original
source snapshots remain bound by each external experiment contract.

Run the synthetic capture, dispatch, audit and usage controls without any
provider calls:

```sh
uv run --frozen python -m pytest tests/benchmarks/webfetch/test_native_subagent.py
```

## Metric meanings

Keep task acceptance separate from delivery completion and origin HTTP success.
A completed child with a saved error explanation establishes a delivery, not a
successful HTTP request. Missing HTTP status stays unavailable. Do not turn
`terminal_state == completed` or a save receipt into an HTTP-success claim.
The existing saved report's `ok`/normal-return metric retains its adapter-defined
meaning; it does not measure origin HTTP success for these native children.

Saved native deliveries use `project_native_delivery` for offline answer selection.
It accepts the capture writer's text/command/MCP answer fields and original binary
blocks. It removes recognized numbered web-tool framing, including a serialized
web-text return, but preserves plain selected text. Do not apply the historical
single-open-only `_project_open_outputs` reader to arbitrary multiple-fetch
deliveries: valid retained text need not carry numbered web lines. Bind the
projection source hash and executable `native-delivery-*` controls in correction
receipts; preserve the prior raw outputs and scores.

## Reproduce a frozen task

Use a separate external directory per method. Place the pinned full-scope
`dataset.json` with its verified reference inputs and the original `profile.json`
in that directory. The profile contains `dataset_sha256`, `model`,
`reasoning_effort`, `timeout_seconds`, `max_failure_retries`, `fetch_budget`,
`prompt_template` and `delivery_label`. Copy the last two strings verbatim
from the original approved dispatch contract. A report summary alone cannot
recover them. Bind the exact profile hash in the parent plan before admission.

For the native comparison use gpt-6-luna, medium effort, 300 seconds, zero
retries and two concurrent children. Use JSON number 1 for at most one
acquisition and null for autonomous multiple acquisitions. The parent checks
that the selected prompt permits only the declared actions and budget.
Preserve the ban on interactive browsing. Do not force a particular fetch tool.

After the shared scheduler admits a case, run the following once in the parent
environment. Keep the plan and references outside the child's readable inputs.

```sh
native_task() {
  uv run --frozen python -m harness.web_fetch.native_subagent \
    --profile "$PROFILE" --profile-sha256 "$PROFILE_SHA256" --case-id "$CASE_ID" "$@"
}
native_task --prepare-dispatch
```

Pass the returned object directly to the parent's native
`collaboration.spawn_agent` tool. This command reserves a unique directory
and emits arguments only. It cannot launch an agent from a shell.
The parent retains the dispatch arguments and child ID. On interruption,
reconcile the original reservation. A second reservation fails closed.
Capture the selected return once using the existing capture helper in the
directory containing the specified answer path. Preserve the child trace as
`deliveries/<task_name>/rollout.jsonl` beside the capture receipt.

After termination the parent writes `terminals/<task_name>.json` outside
the child directory. Include `case_id`, `slot` (the task name), actual
`spawn` arguments, `child_id`, `trace_sha256`, `receipt_sha256` (null if
missing), ISO timestamps `started_at` and `ended_at`, `terminal_state`
and audited integer `acquisitions`. Count retrieval actions, including
shell and tool routes, from the complete trace. Unknown counts block replay.
The parent verifies child uniqueness and terminal receipts across all tasks,
freezes the receipt hashes and waits for all tasks to terminate before scoring.

```sh
native_task --score-delivery "$TERMINAL_SHA256"
```

This offline command checks the supplied proof and capture hashes, projects
the final selected return through the shared delivery decoder, and emits
full-scope metrics, timing and last cumulative usage. It does not infer
arbitrary shell behavior, recreate missing source records, launch a provider
or authorize publication. Opaque prompt equality stays unknown.
