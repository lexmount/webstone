"""Source observations and explicit review of unverified extraction attempts.

Tool exposure is not proof of final-answer reliance. Do not turn missing source
evidence into a content failure, or infer page identity from a site's name.
"""

import re
from pathlib import Path
from urllib.parse import urlsplit

from harness.record_io import canonical_json_sha256, file_sha256

POLICY = "target-page-extraction/1"
INSTRUCTIONS = (
    "Use the specified page, content it actually loads, and sources explicitly "
    "authorized by the query as the answer source. "
    "You may choose your reading tools, search within the page, inspect its loaded "
    "resources and follow genuine redirects. Follow the query's navigation and "
    "pagination limits. Search is allowed to locate the specified page; do not "
    "substitute another article, site, repository version or historical copy for "
    "missing source facts. If the requested source cannot be read, report that "
    "limitation rather than fill the answer from another source or memory."
)


def document(url):
    parts = urlsplit(url)
    fragment = parts.fragment if parts.fragment.startswith(("/", "!")) else ""
    return (parts.scheme.lower(), parts.netloc.lower(), parts.path or "/",
            parts.query, fragment)


def inspect(target, rollout):
    """Verify a simple retained page read; preserve other routes for source review.

    No tool is disabled. APIs, frames, shell reads and alternate representations
    require their actual page relationship to be reviewed, not a domain whitelist.
    """
    roots = {target}
    observations, reasons = [], set()
    target_opened = readable_output = False
    active_calls, target_refs = set(), {}
    for index, row in enumerate(rollout):
        payload = row.get("payload", {})
        item = payload.get("item", {})
        if row.get("type") == "event_msg" and payload.get("type") == "item_completed":
            if item.get("kind") == "web.search":
                action = item.get("action", {})
                url = action.get("url")
                kind = action.get("type")
                results = [r["url"] for r in item.get("results", []) if r.get("url")]
                target_action = kind == "openPage" and url and any(
                    document(url) == document(root) for root in roots)
                if target_action and len(active_calls) == 1:
                    call = next(iter(active_calls))
                    target_refs.setdefault(call, set()).update(
                        r["ref_id"] for r in item.get("results", []) if r.get("ref_id"))
                elif target_action:
                    reasons.add("unattributed_target_read")
                if kind == "openPage" and url and any(
                        document(url) == document(root) for root in roots):
                    target_opened = True
                    if len(results) == 1:
                        roots.update(results)  # Native open records one actual redirect.
                for source in results or ([url] if url else []):
                    same = any(document(source) == document(root) for root in roots)
                    observations.append({"event": index, "action": kind,
                                         "url": source, "target_document": same})
                    if not same:
                        reasons.add("additional_document_observed")
                if kind == "other":
                    reasons.add("unresolved_page_action")
            elif item.get("type") == "CommandExecution":
                reasons.add("command_source_requires_review")
                observations.append({"event": index, "action": "command",
                                     "command": item.get("command")})
            elif item.get("type", "").lower() not in {"agentmessage", "reasoning"}:
                reasons.add("unattributed_tool_requires_review")
                observations.append({"event": index, "action": "unattributed",
                                     "type": item.get("type"), "kind": item.get("kind")})
        if row.get("type") == "response_item":
            if payload.get("type") in {"custom_tool_call_output", "function_call_output"}:
                output = payload.get("output", "")
                blocks = output if isinstance(output, list) else [{"text": output}]
                call = payload.get("call_id")
                if call not in active_calls:
                    reasons.add("unattributed_output_requires_review")
                refs = target_refs.get(call, set())
                if not refs:
                    reasons.add("unattributed_output_requires_review")
                for block in blocks:
                    text = block.get("text") if isinstance(block, dict) else None
                    if not isinstance(text, str):
                        continue
                    markers = list(re.finditer("\ue200cite\ue202([^\ue201]+)\ue201", text))
                    for position, marker in enumerate(markers):
                        end = (markers[position + 1].start()
                               if position + 1 < len(markers) else len(text))
                        if refs.intersection(marker[1].split("\ue202")) and re.search(
                                r"^L\d+(?:@P\d+(?:-\d+)?)?:\s*\S", text[marker.end():end], re.M):
                            readable_output = True
                active_calls.discard(call)
            elif payload.get("type", "").endswith("_call"):
                if payload.get("call_id"):
                    active_calls.add(payload["call_id"])
                if payload.get("name") != "exec":
                    reasons.add("unattributed_tool_requires_review")
    if active_calls:
        reasons.add("unfinished_tool_requires_review")
    if not target_opened or not readable_output:
        reasons.add("target_read_not_verified")
    return {"policy": POLICY, "status": "review_required" if reasons else "verified",
            "reasons": sorted(reasons), "observations": observations,
            "meaning": "Observed retrieval scope, not proof of the model's causal reasoning"}


def review_identity(row):
    fields = ("method", "case_id", "physical_attempt", "input_sha256", "started_at",
              "finished_at", "request", "response", "response_text", "source_evidence")
    return canonical_json_sha256({key: row[key] for key in fields if key in row},
                                allow_nan=False)


def bound_review_path(binding):
    """Resolve an explicitly selected review, never discover or substitute one."""
    if not binding:
        return None
    path = Path(binding["path"])
    if path.is_symlink() or file_sha256(path) != binding["sha256"]:
        raise ValueError("Extraction source review binding changed")
    return path.resolve()


class SourceReviewRequired(ValueError):
    """Retained attempts need source evidence; this is not a content zero."""

    def __init__(self, pending, binding):
        self.attempts = pending
        self.source_review = binding
        super().__init__(
            "Extraction source review required; answers retained, not scored as "
            "content failures: " + ", ".join(item["case_id"] for item in pending)
        )


class SourceReviewRejected(ValueError):
    """Explicit negative evidence cannot be converted into source approval."""

    def __init__(self, rejected, pending, binding):
        self.attempts = rejected
        self.pending = pending
        self.source_review = binding
        super().__init__(
            "Extraction source not supported; answers retained, scoring blocked: "
            + ", ".join(item["case_id"] for item in rejected)
        )


def require_verified(rows, review_path=None):
    """Block unsupported source claims before scoring, without inventing a zero.

    An explicit source review is separate, hash-bound evidence. It never edits
    the original attempt or adds an exception to the content predicate.
    """
    reviews, binding = {}, None
    if review_path is not None:
        path = Path(review_path)
        if path.is_symlink():
            raise ValueError("Source review must not be a symlink")
        path = path.resolve()
        from harness.web_extract.query_contract import strict_json

        value = strict_json(path.read_text(encoding="utf-8"))
        version = value.get("schema")
        if version not in {"webextract.source-review/1", "webextract.source-review/2"}:
            raise ValueError("Unsupported source review")
        decisions = ({"target-supported"} if version == "webextract.source-review/1"
                     else {"target-supported", "not-target-supported", "unresolved"})
        evidence = []
        for entry in value["reviews"]:
            identity = entry["call_sha256"]
            if identity in reviews or entry.get("decision") not in decisions:
                raise ValueError("Duplicate or unsupported source review decision")
            if not entry.get("reviewer") or not entry.get("reason") or not entry.get("evidence"):
                raise ValueError("Source review requires an attributed reason and evidence")
            for item in entry["evidence"]:
                relative = Path(item["path"])
                source = path.parent / relative
                if (relative.is_absolute() or ".." in relative.parts or source.is_symlink()
                        or not source.resolve().is_relative_to(path.parent.resolve())
                        or file_sha256(source) != item["sha256"]):
                    raise ValueError("Source review evidence changed or is unsafe")
                evidence.append({"path": str(source), "sha256": item["sha256"]})
            reviews[identity] = entry
        binding = {"path": str(path), "sha256": file_sha256(path), "evidence": evidence}
    pending, rejected, used = [], [], set()
    for row in rows:
        if row.get("execution_blocked") or row.get("cleanup_unresolved"):
            raise ValueError("Incomplete execution evidence cannot qualify for scoring")
        policy = row.get("request", {}).get("source_policy")
        if policy != POLICY:
            if isinstance(policy, str) and policy.startswith("target-page-extraction/"):
                raise ValueError("Unsupported extraction source policy")
            continue  # Historical attempts keep their original declared contract.
        evidence = row.get("source_evidence")
        if evidence is None:
            raise ValueError("Required extraction source evidence is missing")
        if evidence.get("policy") != POLICY:
            raise ValueError("Unsupported extraction source policy")
        target = row.get("request", {}).get("fixture_url")
        if target is not None and document(target) != document(evidence["target_url"]):
            raise ValueError("Extraction source evidence belongs to another target")
        if row.get("state") == "call_error" and row.get("response") is None:
            continue
        check = inspect(evidence["target_url"], evidence["rollout"])
        if row.get("source_check") != check:
            raise ValueError("Extraction source check differs from retained evidence")
        identity = review_identity(row)
        entry = reviews.get(identity)
        if entry is not None:
            used.add(identity)
            detail = {"method": row.get("method"),
                      "case_id": row.get("case_id", "unidentified attempt"),
                      "call_sha256": identity, "decision": entry["decision"],
                      "reason": entry["reason"]}
            if entry["decision"] == "not-target-supported":
                rejected.append(detail)
            elif entry["decision"] == "unresolved":
                pending.append(detail)
            elif check["status"] != "review_required":
                raise ValueError("Source approval does not match a pending attempt")
        elif check["status"] == "review_required":
            pending.append({"method": row.get("method"),
                            "case_id": row.get("case_id", "unidentified attempt"),
                            "call_sha256": identity, "decision": "unreviewed"})
    if rejected:
        raise SourceReviewRejected(rejected, pending, binding)
    if pending:
        raise SourceReviewRequired(pending, binding)
    if set(reviews) != used:
        raise ValueError("Source review does not match the pending attempts")
    return binding
