#!/usr/bin/env python3
"""Capture bounded visible-text observations for exact references that require a browser."""

from __future__ import annotations

import argparse
import base64
import hashlib
import ipaddress
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urldefrag, urlsplit

from harness.browser_context import capture_locale
from harness.distribution import repository_root
from harness.record_io import json_bytes
from harness.reporting.publication import atomic_create
from harness.web_fetch.network_dns import (
    configure_chromium_dns_profile,
    validate_dns_mode,
)
from harness.web_fetch.reference_inputs import read_dataset_bytes
from harness.web_fetch.reference_lifecycle import (
    _resource_target_matches,
    requires_fresh_reference,
    resource_source_scope_identity,
    scope_identity,
)
from harness.web_fetch.source_capture import extract_html
from lexbench_webfetch.metrics import normalize_for_match
from lexbench_webfetch.paths import safe_identifier
from lexbench_webfetch.scoring import SCORING_SOURCE_SHA256

# innerText includes opacity-zero content. Descend only through ancestors of
# transparent subtrees; unaffected branches retain the browser's text layout.
PAINTED_TEXT = r"""(root) => {
  for (let n = root; n; n = n.parentElement) {
    if (Number(getComputedStyle(n).opacity) === 0) return '';
  }
  const affected = new Set();
  for (const node of root.querySelectorAll('*')) {
    if (Number(getComputedStyle(node).opacity) !== 0) continue;
    for (let n = node.parentElement; n && !affected.has(n); n = n.parentElement) {
      affected.add(n);
      if (n === root) break;
    }
  }
  const read = node => {
    if (node.nodeType === Node.TEXT_NODE) {
      return getComputedStyle(node.parentElement).visibility === 'visible'
        ? node.textContent : '';
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return '';
    // Unrendered elements can return textContent from innerText.
    if (['NOSCRIPT', 'TEMPLATE'].includes(node.tagName)) return '';
    const style = getComputedStyle(node);
    if (style.display === 'none' || Number(style.opacity) === 0) return '';
    if (!affected.has(node)) return node.innerText || '';
    const block = !['inline', 'inline-block', 'contents'].includes(style.display);
    const text = Array.from(node.childNodes, read).join('');
    return block ? '\n' + text + '\n' : text;
  };
  return read(root).trim();
}"""


CONTRACTS = Path(__file__).parent / "data/browser-observation-contracts.json"


@dataclass(frozen=True)
class CapturePolicy:
    selector: str = "body"
    minimum: int = 1
    content_selector: str = "body"
    text_mode: str = "reference"
    description: str = "body"
    retain_html: bool = False
    retain_initial_document: bool = False
    headless: bool = True
    frame_selector: str | None = None
    locale: str | None = None


def capture_policy(case: dict, observation_scope: str = "reference") -> CapturePolicy:
    if observation_scope == "visible_page":
        rule = case.get("source_verification", {}).get("browser_observation", {})
        retain = rule.get("retain_initial_document", False) if isinstance(rule, dict) else False
        headless = rule.get("headless", True) if isinstance(rule, dict) else True
        frame_selector = rule.get("frame_selector") if isinstance(rule, dict) else None
        locale = capture_locale(rule.get("locale") if isinstance(rule, dict) else None)
        if (type(retain) is not bool or type(headless) is not bool
                or frame_selector is not None and (
                    not isinstance(frame_selector, str) or not frame_selector.strip() or not retain
                )):
            raise ValueError("Invalid browser observation policy")
        return CapturePolicy(
            text_mode="visible", retain_initial_document=retain, headless=headless,
            content_selector="html" if retain else "body", frame_selector=frame_selector,
            locale=locale,
        )
    if observation_scope != "reference":
        raise ValueError("Unknown browser observation scope")
    verification = case.get("source_verification", {})
    rule = verification.get("browser_observation")
    if rule is None:
        contracts = json.loads(CONTRACTS.read_bytes())
        if contracts.get("schema_version") != 1:
            raise ValueError("Unknown browser observation contract schema")
        registered = contracts["contracts"].get(case["id"])
        if registered is not None:
            fingerprint = hashlib.sha256(json.dumps(case, sort_keys=True).encode()).hexdigest()
            if fingerprint != registered["case_sha256"]:
                raise ValueError(
                    "Historical observation contract changed; declare browser_observation"
                )
            rule = registered["capture"]
    selector = verification.get("selector") or "body"
    if rule is None:
        rule = {"selector": selector}
    if not isinstance(rule, dict) or set(rule) - set(CapturePolicy.__dataclass_fields__):
        raise ValueError("Invalid browser observation policy")
    policy = CapturePolicy(
        **{
            "content_selector": rule.get("selector", "body"),
            "description": rule.get("selector", "body"),
            **rule,
        }
    )
    capture_locale(policy.locale)
    if (
        type(policy.minimum) is not int
        or policy.minimum < 1
        or policy.text_mode not in {"reference", "visible", "dom"}
        or type(policy.retain_html) is not bool
        or type(policy.retain_initial_document) is not bool
        or type(policy.headless) is not bool
        or policy.frame_selector is not None and (
            not isinstance(policy.frame_selector, str) or not policy.frame_selector.strip()
            or not policy.retain_initial_document
        )
        or any(
            not isinstance(value, str) or not value.strip()
            for value in (policy.selector, policy.content_selector, policy.description)
        )
    ):
        raise ValueError("Invalid browser observation policy")
    return policy


def remaining_ms(begin: float, timeout_ms: int) -> int:
    remaining = int(timeout_ms - (time.monotonic() - begin) * 1000)
    if remaining <= 0:
        raise TimeoutError("Browser observation deadline exceeded")
    return remaining


MAX_RESOURCE_CANDIDATES = 512


def match_resource_targets(case: dict, candidates: list[dict]) -> list[dict]:
    """Return one complete, deterministic target-to-observed-URL audit."""
    return _resource_target_matches(case, candidates)


def capture_resource_observation(page, case: dict, timeout_ms: int, begin: float) -> dict:
    """Observe bounded, already-rendered DOM resource URLs without fetching assets."""
    expression = """
() => {
  const rows = [];
  const add = (tag, attribute, value) => {
    if (typeof value !== 'string' || !value.trim()) return;
    try { rows.push({tag, attribute, url: new URL(value, document.baseURI).href}); }
    catch (_) {}
  };
  for (const node of document.querySelectorAll('img,source,video,a,meta,link')) {
    const tag = node.tagName.toLowerCase();
    if (tag === 'img') {
      add(tag, 'currentSrc', node.currentSrc); add(tag, 'src', node.getAttribute('src'));
      for (const item of (node.getAttribute('srcset') || '').split(','))
        add(tag, 'srcset', item.trim().split(/\\s+/)[0]);
    } else if (tag === 'source') {
      add(tag, 'src', node.getAttribute('src'));
      for (const item of (node.getAttribute('srcset') || '').split(','))
        add(tag, 'srcset', item.trim().split(/\\s+/)[0]);
    } else if (tag === 'video') {
      add(tag, 'currentSrc', node.currentSrc); add(tag, 'src', node.getAttribute('src'));
      add(tag, 'poster', node.getAttribute('poster'));
    } else if (tag === 'a') {
      add(tag, 'href', node.getAttribute('href'));
    } else if (tag === 'meta') {
      const key = (node.getAttribute('property') || node.getAttribute('name') || '').toLowerCase();
      if (/^(?:og|twitter):(image|video)(?::url)?$/.test(key))
        add(tag, key, node.getAttribute('content'));
    } else if (tag === 'link') {
      const rel = (node.getAttribute('rel') || '').toLowerCase();
      const as = (node.getAttribute('as') || '').toLowerCase();
      if (rel.includes('image_src') || (rel.includes('preload') && ['image', 'video'].includes(as)))
        add(tag, `rel=${rel};as=${as}`, node.getAttribute('href'));
    }
  }
  return rows;
}
"""
    deadline = begin + timeout_ms / 1000
    candidates: list[dict] = []
    target_matches: list[dict] = []
    while time.monotonic() <= deadline:
        candidates = page.evaluate(expression)
        deduplicated = {(row["tag"], row["attribute"], row["url"]): row for row in candidates}
        candidates = [deduplicated[key] for key in sorted(deduplicated)][:MAX_RESOURCE_CANDIDATES]
        target_matches = match_resource_targets(case, candidates)
        if target_matches and all(row["satisfied"] for row in target_matches):
            break
        page.wait_for_timeout(min(250, max(1, int((deadline - time.monotonic()) * 1000))))
    elapsed = (time.monotonic() - begin) * 1000
    candidate_bytes = json.dumps(
        candidates, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    return {
        "content_text": "",
        "selector": "bounded rendered DOM resource attributes",
        "observation_method": (
            "independent Chromium DOM resource observation "
            "(no provider output; assets not downloaded)"
        ),
        "observed_records": len(candidates),
        "resource_scope_identity": resource_source_scope_identity(case),
        "resource_candidates": candidates,
        "resource_candidates_sha256": hashlib.sha256(candidate_bytes).hexdigest(),
        "target_matches": target_matches,
        "completion": {
            "satisfied": elapsed <= timeout_ms
            and bool(target_matches)
            and all(row["satisfied"] for row in target_matches),
            "elapsed_ms": elapsed,
            "timeout_ms": timeout_ms,
            "condition": (
                "all declared expected_resources observed in bounded rendered DOM candidates"
            ),
        },
    }


def extract_pruned_selector_text(outer_html: str, url: str) -> str:
    """Apply the canonical HTTP reference DOM scope to a rendered selector.

    The browser capture must not turn navigation or other site chrome back into
    reference text after ``collect_source_evidence.extract_html`` excluded it.
    Keeping the selected element's outer HTML also makes a selector that targets
    excluded chrome fail closed instead of exposing its children as body text.
    """
    document = f"<!doctype html><html><body>{outer_html}</body></html>".encode()
    _title, text, _selector, _resources = extract_html(document, url)
    return text


def url_host(url: str) -> str:
    """Return one validated ASCII host suitable for a Chromium mapping rule."""
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("browser reference URL must use HTTP(S) and include a host")
    try:
        return parsed.hostname.encode("idna").decode("ascii").lower()
    except UnicodeError as error:
        raise ValueError("browser reference URL host is invalid") from error


def public_ip(value: str) -> str:
    """Validate and canonicalize an address before Chromium is allowed to use it."""
    try:
        address = ipaddress.ip_address(value)
    except ValueError as error:
        raise ValueError("resolved browser reference address is invalid") from error
    if not address.is_global:
        raise ValueError("resolved browser reference address is not public")
    return str(address)


def resolve_public_host(url: str, explicit_ip: str | None = None) -> tuple[str, str, str]:
    """Resolve a case host independently and reject local/non-public targets."""
    host = url_host(url)
    if explicit_ip is not None:
        return host, public_ip(explicit_ip), "explicit_cli_override"
    try:
        answers = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError as error:
        raise RuntimeError("system DNS could not resolve browser reference host") from error
    candidates = []
    for answer in answers:
        try:
            address = public_ip(answer[4][0])
        except (IndexError, TypeError, ValueError):
            continue
        if address not in candidates:
            candidates.append(address)
    if not candidates:
        raise ValueError("system DNS returned no public address for browser reference host")
    # Prefer IPv4 because Chromium host-resolver rules accept it uniformly on
    # IPv4-only and dual-stack runners. Retain IPv6 support for IPv6-only hosts.
    candidates.sort(key=lambda value: ipaddress.ip_address(value).version)
    return host, candidates[0], "system_dns_getaddrinfo"


def chromium_host_rule(host: str, resolved_ip: str) -> str:
    destination = (
        f"[{resolved_ip}]" if ipaddress.ip_address(resolved_ip).version == 6 else resolved_ip
    )
    return f"MAP {host} {destination}"


def selected_document_frame(tree, *, frame_url=None, parent=None):
    root = tree["frame"]
    if parent is None:
        return root
    if (root["id"], root["loaderId"]) != (parent["frame_id"], parent["loader_id"]):
        raise ValueError("Parent document changed during frame capture")
    matches = [item["frame"] for item in tree.get("childFrames", [])
               if item["frame"]["url"] == frame_url]
    if len(matches) != 1:
        raise ValueError("Selected child document must have an unambiguous frame identity")
    return matches[0]


def retained_document(cdp, documents, content_locator, *, timeout_ms, frame_url=None, parent=None):
    """Pair a selected document with its own active frame and loader response."""
    def selected_frame(tree):
        return selected_document_frame(tree, frame_url=frame_url, parent=parent)

    before = selected_frame(cdp.send("Page.getFrameTree")["frameTree"])
    snapshot = content_locator.evaluate("""element => ({
      html: element.outerHTML, url: document.URL, title: document.title,
      language: document.documentElement.lang,
      readyState: document.readyState, bodyPresent: !!document.body
    })""", timeout=timeout_ms)
    after = selected_frame(cdp.send("Page.getFrameTree")["frameTree"])
    identity = (before["id"], before["loaderId"])
    if identity != (after["id"], after["loaderId"]):
        raise ValueError("Selected document changed during source capture")
    if snapshot["readyState"] == "loading" or not snapshot["bodyPresent"]:
        raise ValueError("Active document body is not ready for source capture")
    event = documents.get(identity)
    if event is None:
        raise ValueError("Active document has no retained network response")
    active_response = event["response"]
    retained = cdp.send("Network.getResponseBody", {
        "requestId": event["requestId"],
    })
    body = (base64.b64decode(retained["body"], validate=True)
            if retained["base64Encoded"] else retained["body"].encode("utf-8"))
    if len(body) > 8 * 1024 * 1024:
        raise ValueError("Initial document exceeds the eight MiB capture limit")
    outer_html = snapshot["html"]
    headers = {key.lower(): value
               for key, value in active_response["headers"].items()}
    initial_document = {
        "url": active_response["url"],
        "request_url": event.get("request_url", active_response["url"]),
        "status": active_response["status"],
        "content_type": headers.get("content-type", ""),
        "encoding": "binary" if retained["base64Encoded"] else "utf-8",
        "body_base64": base64.b64encode(body).decode("ascii"),
        "bytes": len(body),
        "sha256": hashlib.sha256(body).hexdigest(),
        "rendered_sha256": hashlib.sha256(outer_html.encode()).hexdigest(),
        "same_document_url": (
            urldefrag(active_response["url"])[0] == urldefrag(snapshot["url"])[0]
        ),
        "request_id": event["requestId"],
        "frame_id": before["id"],
        "loader_id": before["loaderId"],
        "rendered_frame_id": after["id"],
        "rendered_loader_id": after["loaderId"],
        "same_navigation": True,
        "document_ready_state": snapshot["readyState"],
    }
    if parent is not None:
        initial_document["parent_frame_id"] = parent["frame_id"]
    return initial_document, snapshot, active_response


def capture(
    case: dict,
    timeout_ms: int,
    browser_binary: str | None = None,
    resolved_ip: str | None = None,
    *,
    observation_scope: str = "reference",
    dns_mode: str = "system",
) -> dict:
    from playwright.sync_api import sync_playwright

    if type(timeout_ms) is not int or timeout_ms < 1:
        raise ValueError("Browser observation timeout must be positive")
    dns_mode = validate_dns_mode(dns_mode)
    if dns_mode == "public_doh" and resolved_ip is not None:
        raise ValueError("public_doh cannot use a resolved-IP override")
    policy = capture_policy(case, observation_scope)
    if policy.frame_selector is not None and case.get("task_kind") == "resource":
        raise ValueError("Frame selection is supported for document content observations")
    begin = time.monotonic()
    host = url_host(case["url"])
    if resolved_ip is not None:
        resolved_ip = public_ip(resolved_ip)
    frames = []
    captured = None
    capture_text = case.get("task_kind") != "resource" or requires_fresh_reference(case)
    dns_metadata = {"dns_mode": dns_mode}
    browser_version = None
    primary_response_server_addr = None
    initial_document = None
    with sync_playwright() as playwright, ExitStack() as resources:
        launch_args = (
            [f"--host-resolver-rules={chromium_host_rule(host, resolved_ip)}"]
            if resolved_ip
            else []
        )
        context = None
        context_options = {"locale": policy.locale} if policy.locale is not None else {}
        launch = dict(
            headless=policy.headless, executable_path=browser_binary, args=launch_args,
            timeout=remaining_ms(begin, timeout_ms),
        )
        if dns_mode == "public_doh":
            profile = resources.enter_context(
                tempfile.TemporaryDirectory(prefix="browser-observation-dns-")
            )
            dns_metadata = configure_chromium_dns_profile(profile, dns_mode)
            context = playwright.chromium.launch_persistent_context(
                profile, **launch, **context_options
            )
            browser = context.browser
            page = context.new_page()
        else:
            browser = playwright.chromium.launch(**launch)
            page = browser.new_page(**context_options)
        documents = {}
        document_requests = {}
        cdp = None
        if policy.retain_initial_document:
            cdp = page.context.new_cdp_session(page)
            cdp.send("Network.enable", {
                "maxTotalBufferSize": 64 * 1024 * 1024,
                "maxResourceBufferSize": 9 * 1024 * 1024,
            })

            def remember_document(event):
                if event.get("type") == "Document":
                    event["request_url"] = document_requests.get(
                        (event["frameId"], event["loaderId"]), event["response"]["url"]
                    )
                    documents[(event["frameId"], event["loaderId"])] = event

            def remember_request(event):
                if event.get("type") == "Document":
                    document_requests.setdefault(
                        (event["frameId"], event["loaderId"]), event["request"]["url"]
                    )

            cdp.on("Network.requestWillBeSent", remember_request)
            cdp.on("Network.responseReceived", remember_document)
        try:
            browser_version = browser.version if browser is not None else None
            response = page.goto(
                case["url"], wait_until="domcontentloaded", timeout=remaining_ms(begin, timeout_ms)
            )
            if response is not None:
                try:
                    address = response.server_addr()
                    if isinstance(address, dict):
                        ip_address = address.get("ip_address", address.get("ipAddress"))
                        primary_response_server_addr = {
                            **({"ip_address": ip_address} if ip_address else {}),
                            **({"port": address["port"]} if "port" in address else {}),
                        } or None
                except Exception:
                    primary_response_server_addr = None
            scope, parent_document = page, None
            if policy.frame_selector is not None:
                selected = page.locator(policy.frame_selector)
                selected.wait_for(state="attached", timeout=remaining_ms(begin, timeout_ms))
                if selected.count() != 1 or not selected.evaluate(
                    "e => e.tagName === 'IFRAME' && e.checkVisibility({"
                    "opacityProperty: true, visibilityProperty: true})",
                    timeout=remaining_ms(begin, timeout_ms),
                ):
                    raise ValueError("Frame selector must select exactly one visible iframe")
                handle = selected.element_handle(timeout=remaining_ms(begin, timeout_ms))
                scope = handle.content_frame()
                if scope is None:
                    raise ValueError("Selected iframe has no content document")
                scope.wait_for_function(
                    "[\"http:\", \"https:\"].includes(location.protocol)",
                    timeout=remaining_ms(begin, timeout_ms),
                )
                scope.wait_for_load_state(
                    "domcontentloaded", timeout=remaining_ms(begin, timeout_ms)
                )
                if urlsplit(scope.url)[:2] != urlsplit(page.url)[:2]:
                    raise ValueError("Retained child documents currently require the same origin")
                parent_initial, parent_snapshot, _ = retained_document(
                    cdp, documents, page.locator("html"),
                    timeout_ms=remaining_ms(begin, timeout_ms),
                )
                parent_document = {
                    "url": case["url"], "final_url": parent_snapshot["url"],
                    "status": "success", "independent": True,
                    "completion": {"satisfied": True},
                    "capture_policy": {"retain_initial_document": True},
                    "initial_document": parent_initial, "outer_html": parent_snapshot["html"],
                }
            if case.get("task_kind") == "resource":
                captured = capture_resource_observation(page, case, timeout_ms, begin)
                final_url, title = page.url, page.title()
            if capture_text:
                scope.wait_for_function(
                    "([selector, minimum]) => "
                    "document.querySelectorAll(selector).length >= minimum",
                    arg=[policy.selector, policy.minimum],
                    timeout=remaining_ms(begin, timeout_ms),
                )
                content_locator = scope.locator(policy.content_selector)
                if content_locator.count() != 1:
                    raise ValueError(
                        "Browser observation content_selector must match exactly one element"
                    )
                if policy.text_mode == "visible":
                    content_locator.wait_for(
                        state="visible", timeout=remaining_ms(begin, timeout_ms)
                    )
                if observation_scope == "visible_page":
                    page.wait_for_timeout(min(2000, remaining_ms(begin, timeout_ms) / 2))
                scope.wait_for_load_state(
                    "domcontentloaded", timeout=remaining_ms(begin, timeout_ms)
                )
                scope.wait_for_function(
                    "([selector, minimum]) => document.readyState !== 'loading' && "
                    "document.querySelectorAll(selector).length >= minimum",
                    arg=[policy.selector, policy.minimum],
                    timeout=remaining_ms(begin, timeout_ms),
                )
                if policy.retain_initial_document:
                    initial_document, snapshot, active_response = retained_document(
                        cdp, documents, content_locator,
                        timeout_ms=remaining_ms(begin, timeout_ms),
                        frame_url=scope.url if parent_document else None,
                        parent=parent_document["initial_document"] if parent_document else None,
                    )
                    outer_html = snapshot["html"]
                    final_url, title = snapshot["url"], snapshot["title"]
                    document_language = snapshot["language"]
                    primary_response_server_addr = {
                        key: active_response[source]
                        for key, source in (("ip_address", "remoteIPAddress"),
                                            ("port", "remotePort"))
                        if source in active_response
                    } or None
                else:
                    snapshot = content_locator.evaluate("""(element) => ({
                        html: element.outerHTML, url: element.ownerDocument.URL,
                        title: element.ownerDocument.title,
                        language: element.ownerDocument.documentElement.lang
                    })""", timeout=remaining_ms(begin, timeout_ms))
                    outer_html = snapshot["html"]
                    final_url, title = snapshot["url"], snapshot["title"]
                    document_language = snapshot["language"]
                count = scope.locator(policy.selector).count()
                if policy.text_mode == "dom":
                    content = (
                        content_locator.text_content(timeout=remaining_ms(begin, timeout_ms)) or ""
                    )
                    observation_method = "rendered_dom_text_including_preloaded_hidden_panels"
                elif policy.text_mode == "visible":
                    content = content_locator.evaluate(PAINTED_TEXT, timeout=remaining_ms(begin, timeout_ms))
                    observation_method = (
                        "painted_whole_page_text"
                        if observation_scope == "visible_page"
                        else "painted_visible_text"
                    )
                else:
                    content = extract_pruned_selector_text(outer_html, case["url"])
                    observation_method = "rendered_selector_dom_text_with_reference_scope_pruning"
                if observation_scope == "visible_page" and not parent_document:
                    for frame in page.frames:
                        if frame == page.main_frame:
                            continue
                        try:
                            current, shown = frame, True
                            while current.parent_frame is not None:
                                if not current.frame_element().evaluate(
                                    "element => element.checkVisibility({opacityProperty: true, "
                                    "visibilityProperty: true})"
                                ):
                                    shown = False
                                    break
                                current = current.parent_frame
                            if not shown:
                                continue
                            text = frame.locator("body").evaluate(
                                PAINTED_TEXT, timeout=remaining_ms(begin, timeout_ms)
                            )
                            frames.append(
                                {"url": frame.url, "status": "success", "content_text": text}
                            )
                            if text.strip():
                                content += "\n\n[可见嵌入页面：" + frame.url + "]\n" + text
                        except Exception as error:
                            frames.append(
                                {"url": frame.url, "status": "failure", "error": str(error)[:1000]}
                            )
                if policy.retain_initial_document:
                    active = selected_document_frame(
                        cdp.send("Page.getFrameTree")["frameTree"],
                        frame_url=scope.url if parent_document else None,
                        parent=parent_document["initial_document"] if parent_document else None,
                    )
                    if (active["id"], active["loaderId"]) != (
                        initial_document["frame_id"], initial_document["loader_id"]
                    ):
                        raise ValueError("Selected document changed after source capture")
        finally:
            if context is not None:
                context.close()
            elif browser is not None:
                browser.close()
    observer = {
        "browser": "Chromium",
        "binary": "explicit" if browser_binary else "Playwright default",
        "dns_override": bool(resolved_ip),
        "host": host,
        "resolved_ip": resolved_ip,
        "resolution_method": (
            "chromium_secure_dns"
            if dns_mode == "public_doh"
            else "caller_supplied" if resolved_ip else "chromium_dns"
        ),
        "browser_version": browser_version,
        "primary_response_server_addr": primary_response_server_addr,
        **dns_metadata,
    }
    if not capture_text:
        return {
            "case_id": case["id"],
            "status": "success",
            "independent": True,
            "url": case["url"],
            "checked_at": datetime.now(UTC).isoformat(),
            "final_url": final_url,
            "title": title,
            "scope_identity": scope_identity(case),
            "observer": observer,
            **captured,
        }
    elapsed = (time.monotonic() - begin) * 1000
    normalized = normalize_for_match(content)
    facts_present = all(
        any(normalize_for_match(value) in normalized for value in fact["alternatives"])
        for fact in case.get("required_facts", [])
    )
    return {
        "case_id": case["id"],
        "status": "success",
        "independent": True,
        "url": case["url"],
        "final_url": final_url,
        "title": title,
        "document_language": document_language,
        "checked_at": datetime.now(UTC).isoformat(),
        "content_text": content,
        "selector": policy.description,
        "capture_policy": asdict(policy),
        **({key: value for key, value in captured.items()
            if key not in {"content_text", "selector", "observation_method", "observed_records", "completion"}}
           if captured is not None else {}),
        "observation_method": observation_method,
        **(
            {"outer_html": outer_html, "settle_budget_ms": 2000, "visible_frames": frames}
            if (observation_scope == "visible_page" or policy.retain_html
                or policy.retain_initial_document)
            else {}
        ),
        **({"initial_document": initial_document} if initial_document is not None else {}),
        **({"frame_source": {"selector": policy.frame_selector, "parent": parent_document}}
           if parent_document else {}),
        "observed_records": count,
        "scope_identity": scope_identity(case),
        "observer": observer,
        "completion": {
            "satisfied": bool(normalized)
            and (captured is None or captured["completion"]["satisfied"])
            and elapsed <= timeout_ms
            and all(frame["status"] == "success" for frame in frames)
            and (
                observation_scope == "visible_page" or (count >= policy.minimum and facts_present)
            ),
            "elapsed_ms": elapsed,
            "timeout_ms": timeout_ms,
        },
    }


def capture_with_retries(
    case: dict,
    timeout_ms: int,
    attempts: int,
    browser_binary: str | None = None,
    resolved_ip: str | None = None,
    *,
    observation_scope: str = "reference",
    dns_mode: str = "system",
) -> dict:
    """Capture one case without allowing it to abort the rest of the batch."""
    dns_mode = validate_dns_mode(dns_mode)
    if dns_mode == "public_doh" and resolved_ip is not None:
        raise ValueError("public_doh cannot use a resolved-IP override")
    errors = []
    last_row: dict = {}
    observer = {
        "browser": "Chromium",
        "binary": "explicit" if browser_binary else "Playwright default",
        "dns_override": resolved_ip is not None,
        "host": None,
        "resolved_ip": None,
        "resolution_method": (
            "chromium_secure_dns"
            if dns_mode == "public_doh"
            else "explicit_cli_override" if resolved_ip is not None else "system_dns_getaddrinfo"
        ),
        "dns_mode": dns_mode,
        **(
            {"system_dns_fallback": False}
            if dns_mode == "public_doh"
            else {}
        ),
    }
    for attempt in range(1, attempts + 1):
        try:
            if dns_mode == "public_doh":
                host, attempt_ip, resolution_method = (
                    url_host(case["url"]), None, "chromium_secure_dns"
                )
            else:
                host, attempt_ip, resolution_method = resolve_public_host(case["url"], resolved_ip)
            observer.update(
                {
                    "dns_override": attempt_ip is not None,
                    "host": host,
                    "resolved_ip": attempt_ip,
                    "resolution_method": resolution_method,
                }
            )
            options = (
                {"observation_scope": observation_scope} if observation_scope != "reference" else {}
            )
            if dns_mode != "system":
                options["dns_mode"] = dns_mode
            row = capture(case, timeout_ms, browser_binary, attempt_ip, **options)
            last_row = row
            row["observer"].update(observer)
            if row["completion"]["satisfied"]:
                row["attempt_count"] = attempt
                row["attempt_errors"] = errors
                return row
            errors.append(
                {
                    "attempt": attempt,
                    "type": "IncompleteObservation",
                    "message": "browser capture did not satisfy declared completion",
                }
            )
        except Exception as error:  # Playwright exposes several transient exception types.
            errors.append(
                {
                    "attempt": attempt,
                    "type": type(error).__name__,
                    "message": str(error)[:1000],
                }
            )
    return _failed_observation(case, observer, errors, attempts, timeout_ms, last_row)


def _failed_observation(case, observer, errors, attempts, timeout_ms, last_row=None):
    last_row = last_row or {}
    return {
        **last_row,
        "case_id": case["id"],
        "status": "failure",
        "independent": True,
        "checked_at": last_row.get("checked_at", datetime.now(UTC).isoformat()),
        "scope_identity": scope_identity(case),
        "observer": {**last_row.get("observer", {}), **observer},
        "attempt_count": attempts,
        "attempt_errors": errors,
        "completion": {
            "satisfied": False,
            "elapsed_ms": last_row.get("completion", {}).get("elapsed_ms"),
            "timeout_ms": timeout_ms,
            "condition": last_row.get("completion", {}).get("condition"),
        },
    }


def capture_source_identity() -> dict:
    names = (
        "browser_observations.py",
        "network_dns.py",
        "source_capture.py",
        "reference_lifecycle.py",
        "../safety.py",
        "../browser_context.py",
        "data/browser-observation-contracts.json",
    )
    root = Path(__file__).parent

    # Keys stay the names checkpoints recorded before safety.py moved to the shared package.
    return {**{name.removeprefix("../"): hashlib.sha256((root / name).read_bytes()).hexdigest()
               for name in names},
            "lexbench_webfetch/scoring": SCORING_SOURCE_SHA256}


_CAPTURE_PROGRAM = (
    "import json,sys; from harness.web_fetch.browser_observations import capture_with_retries; "
    "print(json.dumps(capture_with_retries(**json.load(sys.stdin))))"
)


def _capture_process_snapshot():
    try:
        table = subprocess.check_output(
            ["ps", "-ww", "-A", "-o", "pid=,ppid=,args="], text=True, timeout=1)
        return {int(pid): (int(parent), command) for pid, parent, command in
                (line.split(maxsplit=2) for line in table.splitlines())}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def _terminate_capture_processes(process, diagnostics, signalled=None):
    """Stop one worker and browsers authenticated by its launch receipts."""
    signalled = set() if signalled is None else signalled
    browser_pids = {int(pid) for pid in re.findall(
        r"(?m)^\S+\s+pw:browser <launched> pid=(\d+)\s*$", diagnostics)}
    browser_pids.difference_update(int(pid) for pid in re.findall(
        r"(?m)^\S+\s+pw:browser \[pid=(\d+)\] <process did exit:", diagnostics))
    profiles = {}
    launching = None
    for line in diagnostics.splitlines():
        if re.match(r"^\S+\s+pw:browser <launching> ", line):
            profile = re.search(r"--user-data-dir=(.+?) --remote-debugging-pipe(?: |$)", line)
            launching = profile[1] if profile else None
        launched = re.match(r"^\S+\s+pw:browser <launched> pid=(\d+)\s*$", line)
        if launched and launching:
            profiles[int(launched[1])] = launching
    browser_pids.difference_update(signalled)
    if (process.returncode is not None or process.pid in signalled) and not browser_pids:
        return signalled
    owned = {process.pid} if process.returncode is None and process.pid not in signalled else set()
    initial = _capture_process_snapshot()
    while True:
        children = {pid for pid, (parent, _) in initial.items() if parent in owned}
        if children <= owned:
            break
        owned.update(children)
    if initial:
        browser_pids = {pid for pid in browser_pids if pid in owned or (
            pid in initial and pid in profiles
            and ('--user-data-dir=' + profiles[pid] + ' ') in (initial[pid][1] + ' '))}
    else:
        verified = set()
        for pid in browser_pids:
            if pid not in profiles:
                continue
            try:
                matches = subprocess.run(
                    ["pgrep", "-f", "--", re.escape("--user-data-dir=" + profiles[pid]) + "( |$)"],
                    capture_output=True, text=True, timeout=1, check=False,
                )
                if matches.returncode == 0 and str(pid) in matches.stdout.split():
                    verified.add(pid)
            except (OSError, subprocess.SubprocessError):
                pass
        browser_pids = verified
    owned.difference_update(signalled)
    signalled.update(owned | browser_pids)
    # Signal each owned target once, before further waiting or reaping.
    for pid in browser_pids:
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    for pid in owned - browser_pids - {process.pid}:
        try:
            if os.getpgid(pid) == pid:
                os.killpg(pid, signal.SIGKILL)
            else:
                os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.pid in owned:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    return signalled


def _capture_in_process(case, timeout_ms, attempts, browser_binary=None, resolved_ip=None,
                        *, observation_scope="reference", dns_mode="system"):
    """Bound browser transport and cleanup as well as page operations."""
    if os.name != "posix":
        raise ValueError("Browser reference batch capture requires POSIX process isolation")
    if browser_binary:
        browser_binary = str(Path(browser_binary).resolve())
    payload = dict(case=case, timeout_ms=timeout_ms, attempts=attempts,
                   browser_binary=browser_binary, resolved_ip=resolved_ip,
                   observation_scope=observation_scope, dns_mode=dns_mode)
    budget = timeout_ms * attempts / 1000 + 2
    began = time.monotonic()
    diagnostics = ""
    try:
        process = subprocess.Popen(
            [sys.executable, "-c", _CAPTURE_PROGRAM], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            cwd=repository_root(), start_new_session=os.name == "posix",
            env={**os.environ, "DEBUG": "pw:api,pw:browser", "DEBUG_COLORS": "0"},
        )
    except OSError as error:
        message, error_type = str(error), type(error).__name__
    else:
        signalled = set()
        try:
            with ExitStack() as cleanup:
                for pipe in (process.stdin, process.stdout, process.stderr):
                    if pipe is not None:
                        cleanup.callback(pipe.close)
                try:
                    stdout, stderr = process.communicate(json.dumps(payload), timeout=budget)
                    _terminate_capture_processes(process, stderr, signalled)
                    if process.returncode:
                        raise RuntimeError(stderr[-1000:] or f"Capture worker exited {process.returncode}")
                    result = json.loads(stdout)
                    if not isinstance(result, dict) or result.get('case_id') != case['id']:
                        raise ValueError("Capture worker returned another case")
                    return result
                except subprocess.TimeoutExpired as error:
                    partial = error.stderr or b""
                    diagnostics = partial.decode(errors="replace") if isinstance(partial, bytes) else partial
                    _terminate_capture_processes(process, diagnostics, signalled)
                    try:
                        _stdout, diagnostics = process.communicate(timeout=1)
                    except subprocess.TimeoutExpired as drain_error:
                        partial = drain_error.stderr or diagnostics
                        diagnostics = partial.decode(errors="replace") if isinstance(partial, bytes) else partial
                        try:
                            process.wait(timeout=1)
                        except subprocess.TimeoutExpired:
                            pass
                    _terminate_capture_processes(process, diagnostics, signalled)
                    message = f"Browser observation worker exceeded {budget:g}s wall-clock budget"
                    error_type = "TimeoutError"
                except (RuntimeError, ValueError) as error:
                    message, error_type = str(error), type(error).__name__
        except OSError as error:
            message, error_type = str(error), type(error).__name__
            try:
                _terminate_capture_processes(process, diagnostics, signalled)
            except OSError:
                pass
            try:
                process.kill()
                process.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                pass
    row = _failed_observation(
        case, {"browser": "Chromium", "binary": "explicit" if browser_binary else "Playwright default",
               "dns_mode": dns_mode},
        [{"attempt": None, "type": error_type, "message": message}], None, timeout_ms)
    row['completion']['elapsed_ms'] = round((time.monotonic() - began) * 1000, 2)
    row['worker_wall_budget_ms'] = budget * 1000
    if diagnostics:
        row['worker_diagnostics'] = diagnostics[-4000:]
    return row


def capture_batch(
    cases,
    *,
    timeout_ms,
    attempts,
    browser_binary=None,
    resolved_ip=None,
    dns_mode="system",
    observation_scope="reference",
    checkpoints=None,
    workers=1,
):
    """Checkpoint independent observations against capture code, policy and binary."""
    if os.name != "posix":
        raise ValueError("Browser reference batch capture requires POSIX process isolation")
    if any(type(value) is not int or value < 1 for value in (timeout_ms, attempts, workers)):
        raise ValueError("Browser observation budgets and workers must be positive integers")
    dns_mode = validate_dns_mode(dns_mode)
    if dns_mode == "public_doh" and resolved_ip is not None:
        raise ValueError("public_doh cannot use a resolved-IP override")
    if len({case["id"] for case in cases}) != len(cases):
        raise ValueError("Invalid browser observation batch: duplicate case IDs")
    for case in cases:
        safe_identifier(case["id"])
        url_host(case["url"])
        capture_policy(case, observation_scope)
    if resolved_ip is not None:
        public_ip(resolved_ip)
    if checkpoints and not browser_binary:
        raise ValueError("Checkpoint reuse requires an explicit browser binary")
    if browser_binary:
        browser_binary = str(Path(browser_binary).resolve())
    if not _capture_process_snapshot():
        try:
            discovery = subprocess.run(["pgrep", "-f", "--", "--user-data-dir="],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1)
            usable = discovery.returncode in (0, 1)
        except (OSError, subprocess.SubprocessError):
            usable = False
        if not usable:
            raise ValueError("Browser capture requires working ps or pgrep process discovery")
    sources = capture_source_identity()
    binary_sha = (
        hashlib.sha256(Path(browser_binary).read_bytes()).hexdigest() if browser_binary else None
    )
    if checkpoints:
        if checkpoints.is_symlink():
            raise ValueError("Browser observation checkpoints must not be symlinked")
        checkpoints.mkdir(parents=True, exist_ok=True)

    def guard():
        current_binary = (
            hashlib.sha256(Path(browser_binary).read_bytes()).hexdigest()
            if browser_binary
            else None
        )
        if current_binary != binary_sha or capture_source_identity() != sources:
            raise ValueError("Browser observation implementation changed during capture")

    def observe(case):
        guard()
        inputs = dict(
            case=case,
            timeout_ms=timeout_ms,
            attempts=attempts,
            binary_sha256=binary_sha,
            resolved_ip=resolved_ip,
            dns_mode=dns_mode,
            observation_scope=observation_scope,
            capture_schema=3,
            capture_sources=sources,
        )
        fingerprint = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
        checkpoint = checkpoints / (safe_identifier(case["id"]) + ".json") if checkpoints else None
        if checkpoint and checkpoint.is_symlink():
            raise ValueError("Browser observation checkpoint must not be symlinked")
        if checkpoint and checkpoint.exists():
            saved = json.loads(checkpoint.read_text(encoding="utf-8"))
            if (
                saved.get("input_sha256") != fingerprint
                or saved.get("observation", {}).get("case_id") != case["id"]
            ):
                raise ValueError("Checkpoint inputs changed: " + case["id"])
            if (
                saved.get("observation_sha256")
                != hashlib.sha256(
                    json.dumps(saved["observation"], sort_keys=True).encode()
                ).hexdigest()
            ):
                raise ValueError("Checkpoint observation changed: " + case["id"])
            guard()
            return case["id"], saved["observation"]
        options = (
            {"observation_scope": observation_scope} if observation_scope != "reference" else {}
        )
        if dns_mode != "system":
            options["dns_mode"] = dns_mode
        row = _capture_in_process(
            case, timeout_ms, attempts, browser_binary, resolved_ip, **options
        )
        guard()
        if checkpoint:
            atomic_create(
                checkpoint,
                json_bytes(
                    dict(
                        input_sha256=fingerprint,
                        observation=row,
                        observation_sha256=hashlib.sha256(
                            json.dumps(row, sort_keys=True).encode()
                        ).hexdigest(),
                    )
                ),
            )
        return case["id"], row

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return dict(pool.map(observe, cases))


def check_locales(case, locales, markers, **options):
    """Screen one candidate URL before freezing a single reference. Never score a participant."""
    from copy import deepcopy

    observations = {}
    problems = []
    for locale in locales:
        candidate = deepcopy(case)
        verification = candidate.setdefault("source_verification", {})
        rule = verification.get("browser_observation") or {}
        # Bind the status to the same frame and loader as the visible text, even
        # when client navigation replaces the original page during settling.
        verification["browser_observation"] = {**rule, "locale": locale, "retain_initial_document": True}
        row = capture_batch([candidate], observation_scope="visible_page", **options)[case["id"]]
        observations[locale] = row
        status = row.get("initial_document", {}).get("status")
        if (row.get("status") != "success" or not row.get("completion", {}).get("satisfied")
                or not isinstance(status, int) or not 200 <= status < 300 or not row.get("final_url")):
            problems.append(f"{locale}: incomplete observation")
            continue
        text = normalize_for_match(row["content_text"])
        for marker in markers:
            if normalize_for_match(marker) not in text:
                problems.append(f"{locale}: missing {marker}")
    # Preserve the fragment. Client-side routers can select a language there
    # while keeping both the HTTP response and the HTML lang attribute identical.
    for key in ("final_url", "document_language"):
        if len({row.get(key) for row in observations.values()}) > 1:
            problems.append(f"{key} differs")
    return {"case_id": case["id"], "url": case["url"], "required_text": markers,
            "consistent": not problems, "problems": problems, "observations": observations}


def main(argv=None, *, root: Path | None = None) -> None:
    root = root or Path.cwd()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=root / "evaluation/dataset.json")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--case-ids", default="javascript-spa")
    parser.add_argument("--timeout-ms", type=int, default=120000)
    parser.add_argument(
        "--attempts", type=int, default=2, help="Bounded attempts per case (default: 2)"
    )
    parser.add_argument("--browser-binary")
    parser.add_argument(
        "--observation-scope", choices=("reference", "visible_page"), default="reference"
    )
    parser.add_argument("--checkpoint-dir", type=Path)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--dns-mode", choices=("system", "public_doh"), default="system")
    parser.add_argument(
        "--resolved-ip",
        help="Audited public IP override, mapped only to each current case URL host",
    )
    parser.add_argument("--check-locales", nargs=2, metavar=("FIRST", "SECOND"),
                        help="Check a candidate URL in two fresh visible-page contexts")
    parser.add_argument("--require-text", action="append", help="Required visible phrase for both locales")
    args = parser.parse_args(argv)
    if min(args.attempts, args.timeout_ms, args.workers) < 1:
        parser.error("Attempts, timeout and workers must be positive")
    if args.resolved_ip is not None:
        try:
            args.resolved_ip = public_ip(args.resolved_ip)
        except ValueError as error:
            parser.error(str(error))
    if args.dns_mode == "public_doh" and args.resolved_ip is not None:
        parser.error("public_doh cannot use --resolved-ip")
    if args.output.exists() or args.output.is_symlink():
        parser.error("Output exists; observations are immutable")
    rows = json.loads(read_dataset_bytes(args.dataset))["cases"]
    cases = {case["id"]: case for case in rows}
    if len(cases) != len(rows):
        parser.error("Duplicate dataset case IDs")
    wanted = args.case_ids.split(",")
    if len(wanted) != len(set(wanted)):
        parser.error("Duplicate requested case IDs")
    if set(wanted) - cases.keys():
        parser.error("Unknown case ID")
    if args.check_locales or args.require_text:
        if (not args.check_locales or not args.require_text or len(wanted) != 1
                or args.checkpoint_dir or any(not normalize_for_match(x) for x in args.require_text)):
            parser.error("Locale checks need one case, two locales, visible text and no checkpoints")
        try:
            languages = {capture_locale(x).casefold() for x in args.check_locales}
        except ValueError as error:
            parser.error(str(error))
        case = cases[wanted[0]]
        if len(languages) != 2 or case.get("task_kind", "body") in {"file", "resource"}:
            parser.error("Locale checks require distinct locales and a page task")
        audit = check_locales(case, args.check_locales, args.require_text,
                              timeout_ms=args.timeout_ms, attempts=args.attempts,
                              browser_binary=args.browser_binary, resolved_ip=args.resolved_ip,
                              dns_mode=args.dns_mode, workers=args.workers)
        atomic_create(args.output, json_bytes(audit))
        if not audit["consistent"]:
            print("Locale check failed:", ", ".join(audit["problems"]), file=sys.stderr)
            raise SystemExit(1)
        return
    # Keep every case isolated. A DNS or renderer failure for one URL must not
    # erase successfully captured observations for the other requested cases.
    result = capture_batch(
        [cases[cid] for cid in wanted],
        timeout_ms=args.timeout_ms,
        attempts=args.attempts,
        browser_binary=args.browser_binary,
        resolved_ip=args.resolved_ip,
        dns_mode=args.dns_mode,
        observation_scope=args.observation_scope,
        checkpoints=args.checkpoint_dir,
        workers=args.workers,
    )
    atomic_create(args.output, json_bytes(result))
    failures = [
        cid
        for cid, row in result.items()
        if row.get("status") != "success" or not row.get("completion", {}).get("satisfied")
    ]
    print(
        "Captured browser observations:",
        len(result) - len(failures),
        "successful,",
        len(failures),
        "failed",
    )
    if failures:
        print("Failed browser observations:", ", ".join(failures), file=sys.stderr)
        raise SystemExit(1)
