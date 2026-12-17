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

Pass the complete JSON object emitted by `--prepare-dispatch` to
`collaboration.spawn_agent`. The parent owns scheduling and terminal evidence.
Use `--preview-dispatch` to inspect the exact request without reserving a slot.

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

## Autonomous file delivery

The child chooses how to fetch and may inspect intermediate results. It writes
the final bytes to the assigned `answer.txt` and ends without returning the
page body to the parent. Preserve binary files as bytes. The parent hashes
the exact file after termination and retains the trace separately. A missing
delivery stays missing. An earlier successful tool response cannot replace it.
The file mode never needs a capture wrapper, a receipt-only tool policy or a
specific first tool.

Do not instruct children to emit extra progress messages, poll completion, read
back the delivered file or sleep after saving for the harness's convenience.
The native model's own acquisition strategy is not rejected for intermediate
messages or polling. After the final save receipt, end the child; retain any
unavoidable terminal status separately. The parent reclaims the child slot
only after its terminal state is observed. Do not instruct the child to stay
pending until interrupted just to suppress a final status.

The deadline covers child startup through terminal completion. Capture
receipts also measure delivery and post-delivery time. Direct file delivery
has no independent save timestamp. Keep that value unavailable. Historical
single-fetch timings included waiting for the parent to interrupt the child.
New collection ends naturally after saving. Disclose this change before
comparing latency. Record total child usage, including cached input once.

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

Direct file delivery scores the exact final bytes. Captured envelopes use `project_native_delivery` for offline answer selection.
It accepts the capture writer's text/command/MCP answer fields and original binary
blocks. It removes recognized numbered web-tool framing, including a serialized
web-text return, but preserves plain selected text. Do not apply the historical
single-open-only `_project_open_outputs` reader to arbitrary multiple-fetch
deliveries: valid retained text need not carry numbered web lines. Bind the
projection source hash and executable `native-delivery-*` controls in correction
receipts; preserve the prior raw outputs and scores.

## Reproduce a frozen task

Use one private run directory per method with the selected full-scope
`dataset.json`, its verified reference inputs and an external `profile.json`.
Freeze the inputs before starting preflight. New profiles use these fields.

| Field | Single acquisition | Autonomous acquisitions |
| --- | --- | --- |
| `delivery_mode` | `"capture"` | `"file"` |
| `fetch_budget` | 1 | null |
| `max_failure_retries` | 0 | 0 |
| `timeout_seconds` | 300 | 300 |
| `max_in_flight` | 2 | 2 |
| `model` | `"gpt-6-luna"` | `"gpt-6-luna"` |
| `reasoning_effort` | `"medium"` | `"medium"` |

Include `dataset_sha256` and the original `scoring_source_sha256`. The scorer
must match before dispatch or replay. Use the original task instruction as
`prompt_template` and the original destination label as `delivery_label`.
Exclude the URL and path lines from that instruction. The dispatch command
adds them once. Capture writes a current procedure into the assigned directory
and replaces the obsolete absolute procedure path and wait instruction.
Keep the original source prompts in the external archive.

Load the selected scorer from a verified checkout of its original revision
via `PYTHONPATH` when it differs from the installed scorer. Run from the
Webstone checkout. Set `PROFILE` to the absolute path, `PROFILE_SHA256` to
the digest saved in the plan and `CASE_ID` to an admitted dataset ID.

```sh
native_task() {
  uv run --frozen python -m harness.web_fetch.native_subagent \
    --profile "$PROFILE" --profile-sha256 "$PROFILE_SHA256" --case-id "$CASE_ID" "$@"
}
native_task --preview-dispatch
```

Only after preflight and admission, run `native_task --prepare-dispatch`
for each selected case. This reserves the slot and emits the actual spawn
arguments. The shell cannot launch a native agent. The parent calls the native
tool, preserves its arguments, observes the deadline and interrupts an expired
child. Use the runtime's own tool discovery. Record the available inventory
when exposed. No manual tool selection or CLI version pin is required.
The scorer records the CLI version from session metadata and observed tools.
Do not publish session logs, prompts containing local paths or private evidence.

The first reservation locks a run to its profile. A repeated reservation fails.
On resume, reconcile existing live children and terminal evidence first.
Keep the run directory parent-controlled. Copy the original uncompressed
child trace into `deliveries/<task_name>/rollout.jsonl`. After observing
termination, atomically publish `terminals/<task_name>.json` with these fields.

- Bind `case_id`, `slot` (task name), actual `spawn` arguments, `parent_id`,
  `child_id`, and `trace_sha256`.
- Include ISO timestamps `started_at` and `ended_at` and `terminal_state`
  (`completed`, `failed`, `interrupted` or `cancelled`).
- Set `acquisitions` from the audited retrieval actions, including shell routes.
  An unknown count blocks scoring. A single native HTTP redirect is not a retry.
- For capture, set `receipt_sha256` to the receipt digest or null if missing.
  For a direct file set `receipt_sha256` to null and `answer_sha256` to the
  exact file digest or null if missing.

The parent checks child uniqueness, freezes terminal hashes and waits until
the full cohort is terminal before invoking the offline scorer for each case.

```sh
native_task --score-delivery "$TERMINAL_SHA256"
```

This emits full-scope metrics, delivery and lifecycle timing, observed tool
calls and the final cumulative usage. Opaque prompt equality remains unknown.
