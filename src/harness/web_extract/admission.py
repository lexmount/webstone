"""Read-only verification of archived quota and response-limit corrections."""

import ast
from pathlib import Path

from harness.record_io import bytes_sha256 as digest
from harness.record_io import parse_jsonl
from harness.record_io import read_json as read
from harness.web_extract.admission_correction import RECEIPT, SCHEMA, SOURCE, binding, bound
from harness.web_extract.admission_correction import verify as legacy_verify

# Hashes identify retained verifier source as data. Never execute a saved module.
FROZEN_RESPONSE_OWNER = "3411ad4fd72b671c0b0f9fb428eddb561e020d239da87bf7e19f29310ecdb07e"
NATIVE_QUOTA_ACTION = "retry-native-quota-denial-after-repair"
# The active frozen cohort binds this earlier native supplement from commit 0acfef0f.
FROZEN_NATIVE_OWNER = "0e376927df5a3825f9c3cb118221fcc56abd3a5568ece4074f8f2ac04306f992"


def verify(run, *, manifest=None, completion=None):
    verify_response_limit(run, manifest=manifest, completion=completion)
    return _verify_admission(run, manifest=manifest, completion=completion)


def _verify_admission(run, *, manifest=None, completion=None):
    run = Path(run)
    if not (run / RECEIPT).exists():
        return legacy_verify(run, manifest=manifest, completion=completion)
    receipt = read(bound(run, binding(run, RECEIPT)))
    if receipt.get("action") != NATIVE_QUOTA_ACTION:
        return legacy_verify(run, manifest=manifest, completion=completion)
    expected = binding(run, RECEIPT)
    selected = (
        manifest
        if manifest is not None
        else (read(run / "manifest.json") if (run / "manifest.json").exists() else None)
    )
    completions = (
        [completion]
        if completion is not None
        else [
            read(run / name)
            for name in ("measurement.json", "certificate.json")
            if (run / name).exists()
        ]
    )
    if any(
        item.get("admission_correction") != expected
        for item in [selected, *completions]
        if item is not None
    ):
        raise ValueError("Unbound admission-correction supplement")
    return _verify_native_quota(run, receipt, expected, selected, completions)


def native_account_reason(row):
    from harness.web_extract.pipeline import native_failure_stage

    return row.get("http_status") == 429 and native_failure_stage(row) == "quota"


def _verify_native_quota(run, receipt, expected, manifest, completions):
    if receipt.get("schema") != SCHEMA:
        raise ValueError("Unsupported native quota correction")
    for key, name in (
        ("contract", "contract.json"),
        ("precall", "certification-precall.json"),
        ("implementation", SOURCE),
    ):
        if receipt[key] != binding(run, name):
            raise ValueError("Quota correction authority changed")
        bound(run, receipt[key])
    if (
        bound(run, receipt["implementation"]).read_bytes() != Path(__file__).read_bytes()
        and receipt["implementation"]["sha256"] != FROZEN_NATIVE_OWNER
    ):
        raise ValueError("Quota correction implementation changed")
    contract = read(run / "contract.json")
    if read(run / "certification-precall.json")["pipeline_sha256"] != contract["pipeline_sha256"]:
        raise ValueError("Quota correction differs from frozen execution")
    bound(run, {"path": contract["pipeline_snapshot"], "sha256": contract["pipeline_sha256"]})
    prefix = receipt["physical_prefix"]
    journal = list(parse_jsonl((run / "calls.journal.jsonl").read_bytes()))
    if not prefix or journal[: len(prefix)] != prefix:
        raise ValueError("Original quota checkpoint changed")
    candidates = []
    for entry in prefix:
        row = read(bound(run, entry))
        if native_account_reason(row):
            if (
                row.get("access_denial") is not None
                or row.get("compatibility") == "structured_output"
                or row.get("physical_attempt") != 1
                or row.get("provider_usage", {}).get("X-Scrapfly-Api-Cost") != "0"
            ):
                raise ValueError("Quota correction requires an original zero-charge refusal")
            candidates.append(entry)
    if not candidates or receipt["calls"] != candidates:
        raise ValueError("Quota correction scope differs from native refusals")
    if manifest is not None and manifest.get("physical_calls", manifest["calls"]) != journal:
        raise ValueError("Quota correction physical history changed")
    for completion in completions:
        if completion.get("manifest_sha256") != digest((run / "manifest.json").read_bytes()):
            raise ValueError("Quota correction completion changed")
    return expected


def native_retry_scope(run):
    """Expose only explicitly hash-bound access-repair eligibility."""
    run = Path(run)
    if not (run / RECEIPT).exists():
        verify_response_limit(run)
        return response_limit_scope(run)
    receipt = read(bound(run, binding(run, RECEIPT)))
    if receipt.get("action") != NATIVE_QUOTA_ACTION:
        verify_response_limit(run)
        return response_limit_scope(run)
    verify(run)
    rows = [read(bound(run, entry)) for entry in receipt["calls"]]
    scope = {(row["method"], row["case_id"], row["physical_attempt"]): row for row in rows}
    scope.update(response_limit_scope(run))
    return scope


def corrected_retained_reason(original, scope):
    def reason(row, contract):
        key = row["method"], row["case_id"], row.get("physical_attempt", 1)
        if key in scope:
            if row != scope[key]:
                raise ValueError("Corrected quota refusal changed")
            return "collector_response_limit" if is_response_limit(row) else "quota_or_permission"
        return original(row, contract)

    return reason


RESPONSE_RECEIPT = "response-limit-correction.json"
RESPONSE_SOURCE = "execution/response-limit-correction.py"
RESPONSE_GUARD = """        raw = response.raw.read(10_000_001, decode_content=True)
        if len(raw) > 10_000_000:
            raise ValueError("Provider response exceeded limit")"""


EVIDENCE_SCAN_REPLACEMENTS = (
    (
        'colon = re.match(r"\\s*:\\s*", text[token.end():])',
        'colon = re.compile(r"\\s*:\\s*").match(text, token.end())',
    ),
    ("start = token.end() + colon.end()", "start = colon.end()"),
    (
        "suffix = text[end:].lstrip()",
        'suffix = re.compile(r"\\s*(\\S)?").match(text, end).group(1)',
    ),
    ('if suffix and suffix[0] not in ",}]":', 'if suffix is not None and suffix not in ",}]":'),
)


def optimized_evidence_source(original):
    """Position matches identically without copying each remaining JSON suffix."""
    if all(original.count(old) == 1 for old, _ in EVIDENCE_SCAN_REPLACEMENTS):
        for old, new in EVIDENCE_SCAN_REPLACEMENTS:
            original = original.replace(old, new)
        return original
    if all(original.count(new) == 1 for _, new in EVIDENCE_SCAN_REPLACEMENTS):
        return original
    raise ValueError("Evidence optimization requires the exact frozen JSON scanner")


def is_response_limit(row):
    """Select a collector exception, never a provider or answer-quality error."""
    return (
        row.get("state") == "call_error"
        and row.get("error") == "Provider response exceeded limit"
        and row.get("http_status") is None
        and row.get("response") is None
        and row.get("normalized_fields") is None
        and row.get("compatibility") == "no_structured_output"
        and row.get("physical_attempt") == 1
    )


def response_limit_scope(run):
    run = Path(run)
    if not (run / RESPONSE_RECEIPT).exists():
        return {}
    receipt = read(run / RESPONSE_RECEIPT)
    return {
        (row["method"], row["case_id"], row["physical_attempt"]): row
        for entry in receipt["calls"]
        for row in [read(bound(run, entry))]
    }


def _predecessor(run, receipt):
    """Read one immutable completion wrapper without changing the active run."""
    completion_name = receipt.get("completion_artifact")
    if completion_name not in {"measurement.json", "certificate.json"} or set(
        receipt["predecessor"]
    ) != {"manifest.json", "scores.json", completion_name}:
        raise ValueError("Response correction predecessor completion is ambiguous")
    for name, entry in receipt["predecessor"].items():
        if entry["path"] != "execution/response-limit-predecessor/" + name:
            raise ValueError("Response correction predecessor path differs")
        bound(run, entry)
    original_manifest = read(bound(run, receipt["predecessor"]["manifest.json"]))
    original_completion = read(bound(run, receipt["predecessor"][completion_name]))
    if (
        original_completion["manifest_sha256"] != receipt["predecessor"]["manifest.json"]["sha256"]
        or original_completion["scores_sha256"] != receipt["predecessor"]["scores.json"]["sha256"]
    ):
        raise ValueError("Response correction predecessor differs")
    if original_completion.get("certified") is not (completion_name == "certificate.json"):
        raise ValueError("Response correction predecessor completion kind differs")
    return original_manifest


def verify_response_limit(run, *, manifest=None, completion=None):
    run = Path(run)
    if not (run / RESPONSE_RECEIPT).exists():
        if (run / RESPONSE_SOURCE).exists() or any(
            (run / name).exists() and read(run / name).get("response_limit_correction")
            for name in ("manifest.json", "measurement.json", "certificate.json")
        ):
            raise ValueError("Missing response-limit correction")
        return None
    expected = binding(run, RESPONSE_RECEIPT)
    receipt = read(bound(run, expected))
    if receipt.get("schema") != "web-extract-response-limit-correction/1":
        raise ValueError("Unsupported response-limit correction")
    for key, name in (("contract", "contract.json"), ("precall", "certification-precall.json")):
        if receipt[key] != binding(run, name):
            raise ValueError("Response correction authority changed")
        bound(run, receipt[key])
    if (receipt["implementation"]["path"] != RESPONSE_SOURCE
            or receipt["implementation"]["sha256"] != FROZEN_RESPONSE_OWNER):
        raise ValueError("Response correction implementation changed")
    bound(run, receipt["implementation"])
    if not receipt["physical_prefix"]:
        raise ValueError("Missing physical predecessor")
    original_manifest = _predecessor(run, receipt)
    prefix = receipt["physical_prefix"]
    journal = list(parse_jsonl((run / "calls.journal.jsonl").read_bytes()))
    if (
        prefix != original_manifest.get("physical_calls", original_manifest["calls"])
        or journal[: len(prefix)] != prefix
    ):
        raise ValueError("Response correction physical predecessor changed")
    candidates = [entry for entry in prefix if is_response_limit(read(bound(run, entry)))]
    if not candidates or candidates != receipt["calls"]:
        raise ValueError("Response correction must cover every collector-size failure")
    contract = read(bound(run, receipt["contract"]))
    frozen = bound(
        run, {"path": contract["pipeline_snapshot"], "sha256": contract["pipeline_sha256"]}
    ).read_text(encoding="utf-8")
    function = next(
        node
        for node in ast.parse(frozen).body
        if isinstance(node, ast.FunctionDef) and node.name == "_raw_html_call"
    )
    original_source = ast.get_source_segment(frozen, function) + "\n"
    if original_source.count(RESPONSE_GUARD) != 1:
        raise ValueError("Frozen transport has no matching response-size guard")
    corrected_source = original_source.replace(
        RESPONSE_GUARD, "        raw = response.raw.read(decode_content=True)"
    )
    if (digest(original_source.encode()), digest(corrected_source.encode())) != (
        receipt["original_transport_sha256"],
        receipt["corrected_transport_sha256"],
    ):
        raise ValueError("Response correction transport identity differs")
    scanner_node = next(
        node
        for node in ast.parse(frozen).body
        if isinstance(node, ast.FunctionDef) and node.name == "redact_json_text"
    )
    original_scanner = ast.get_source_segment(frozen, scanner_node) + "\n"
    optimized_scanner = optimized_evidence_source(original_scanner)
    scanner = receipt["evidence_processing"]
    if scanner.get("function") != "redact_json_text" or (
        digest(original_scanner.encode()),
        digest(optimized_scanner.encode()),
    ) != (scanner["original_sha256"], scanner["optimized_sha256"]):
        raise ValueError("Response correction evidence scanner identity differs")
    scope = response_limit_scope(run)
    seen = set()
    for entry in journal[len(prefix) :]:
        row = read(bound(run, entry))
        key = row["method"], row["case_id"], row.get("physical_attempt", 1) - 1
        if key not in scope or key in seen or row.get("response_limit_correction") != expected:
            raise ValueError("Response correction dispatched outside its declared scope")
        seen.add(key)
    selected = (
        manifest
        if manifest is not None
        else read(run / "manifest.json")
        if (run / "manifest.json").exists()
        else None
    )
    completions = (
        [completion]
        if completion is not None
        else [
            read(run / name)
            for name in ("measurement.json", "certificate.json")
            if (run / name).exists()
        ]
    )
    for item in [selected, *completions]:
        if item is not None and item.get("response_limit_correction") != expected:
            raise ValueError("Unbound response-limit correction")
    if selected is not None and (
        len(seen) != len(scope) or selected.get("physical_calls") != journal
    ):
        raise ValueError("Response correction is incomplete")
    for item in completions:
        if item["manifest_sha256"] != binding(run, "manifest.json")["sha256"]:
            raise ValueError("Response correction completion changed")
    return expected
