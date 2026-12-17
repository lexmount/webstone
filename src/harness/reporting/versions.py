"""Identify report-building software without changing measured inputs."""

import hashlib
import json
import platform
import posixpath
import re
import subprocess
import sys
from functools import cache
from html import escape, unescape
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from harness.distribution import repository_root

FILENAME = "webstone-version.json"
_RUNTIME_SUFFIXES = {".py", ".js", ".cjs", ".mjs", ".mts", ".c", ".json",
                     ".html", ".css", ".ini", ".txt", ".png"}


def _version_href(route, content):
    base = re.search(r'<base\b[^>]*\bhref=["\']([^"\']+)', content)
    document = 'https://report.invalid/' + route
    resolved = urljoin(document, unescape(base[1])) if base else document
    directory = posixpath.dirname(urlsplit(resolved).path)
    return posixpath.relpath('/' + FILENAME, directory or '/')


@cache
def software_identity():
    """Use the package's checkout, never an unrelated working directory."""
    package = Path(__file__).resolve().parents[1]
    root = repository_root(package)
    packages = (package, package.parent / 'lexbench_webfetch', package.parent / 'lexbench_websearch')
    revision = None
    modified = False
    if (root / ".git").exists():
        try:
            revision = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=root, text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
            modified = bool(subprocess.check_output(
                ["git", "status", "--porcelain", "--untracked-files=normal", "--",
                 *(str(path.relative_to(root)) for path in packages)],
                cwd=root, text=True, stderr=subprocess.DEVNULL,
            ).strip())
        except (OSError, subprocess.CalledProcessError):
            revision = None
    digest = hashlib.sha256()
    for source in packages:
        for path in sorted(source.rglob("*")):
            relative = path.relative_to(package.parent)
            if (not path.is_file() or path.suffix not in _RUNTIME_SUFFIXES
                    or "__pycache__" in relative.parts):
                continue
            digest.update(relative.as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return {"version": version("webstone"), "revision": revision,
            "source_sha256": digest.hexdigest(), "modified": modified}


def _environment():
    return {"python": ".".join(map(str, sys.version_info[:3])), "system": platform.system(),
            "release": platform.release(), "machine": platform.machine()}


def collection_identity(track=None):
    """Capture collector facts before calls. Installed defaults do not certify custom inputs."""
    from harness.benchmarks.data import dependencies

    return {"software": software_identity(), "environment": _environment(),
            "installed_datasets": dependencies(track) if track else {}}


def check_collection_resume(contract, current):
    """Do not attribute calls from a different host runtime to the original collector."""
    if "collection" in contract and contract["collection"] != current:
        raise ValueError("Resume collection identity changed")


def _measurement(run):
    """Only publish portable fields, never an entire private run contract."""
    result = {}
    for key in ("dataset_sha256", "source_dataset_sha256", "dataset_manifest_sha256",
                "profile_sha256", "selection_sha256", "catalog_sha256", "portable_suite_sha256",
                "environment_profile_sha256", "binary_sha256", "site_map_sha256",
                "provider_config_sha256", "runtime_source_sha256", "pipeline_sha256",
                "cohort_receipt_sha256", "task_selection_sha256", "site_reset_receipt_sha256"):
        value = run.get(key)
        if isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value):
            result[key] = value
    if "collection" not in run:
        # Historical evidence can identify the collector without a complete environment.
        old = run.get("webstone") if isinstance(run.get("webstone"), dict) else {}
        revision = (run.get("runner_revision") or old.get("revision")
                    or (run.get("protocol") or {}).get("webstone_commit"))
        if isinstance(revision, str) and re.fullmatch("[0-9a-f]{40}", revision):
            result["runner_revision"] = revision
        return result
    data = run["collection"]

    def matches(value, pattern):
        return isinstance(value, str) and re.fullmatch(pattern, value)

    try:
        software, environment, datasets = data["software"], data["environment"], data["installed_datasets"]
        if (set(data) != {"software", "environment", "installed_datasets"}
                or set(software) != {"version", "revision", "source_sha256", "modified"}
                or not matches(software["version"], r"[0-9]+\.[0-9]+\.[0-9]+")
                or not matches(software["source_sha256"], "[0-9a-f]{64}")
                or not isinstance(software["modified"], bool)
                or (software["revision"] is not None and not matches(software["revision"], "[0-9a-f]{40}"))
                or set(environment) != {"python", "system", "release", "machine"}
                or not all(matches(v, r"[\w.()+ -]{0,128}") for v in environment.values())
                or not isinstance(datasets, dict)
                or not all(matches(k, r"[\w.-]+") and set(v) == {"repository", "revision"}
                           and matches(v["repository"], r"[\w.-]+/[\w.-]+")
                           and matches(v["revision"], "[0-9a-f]{40}") for k, v in datasets.items())):
            raise ValueError("Invalid Webstone collection identity")
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid Webstone collection identity") from exc
    return {**result, "collection": data}


def bind_build_version(root, *, runs=()):
    """Bind this build and add one compact link to each generated home page."""
    identity = {**software_identity(), "role": "report_builder", "environment": _environment(),
                "measurements": [_measurement(run) for run in runs]}
    recorded = sum("collection" in item for item in identity["measurements"])
    identity["collection_status"] = ("unavailable" if not recorded else
                                     "complete" if recorded == len(identity["measurements"]) else "partial")
    raw = (json.dumps(identity, indent=2) + "\n").encode()
    (root / FILENAME).write_bytes(raw)
    for route in ("index.html", "en/index.html"):
        page = root / route
        if not page.is_file():
            continue
        content = page.read_text(encoding="utf-8")
        if "data-english-not-generated" in content:
            continue
        content = re.sub(r'<(p|span) data-report-build-version>.*?</\1>', '', content, flags=re.S)
        href = _version_href(route, content)
        link = ('<a data-webstone-release="'
                 + escape(identity["version"]) + '" href="' + href + '">Webstone v'
                 + escape(identity["version"]) + '</a>')
        zh = bool(re.search(r'<html[^>]*lang=["\']zh', content, re.I))
        status = identity["collection_status"]
        captions = {"complete": ("采集与构建信息", "Measurement and build details"),
                    "partial": ("部分采集信息缺失", "Measurement details incomplete"),
                    "unavailable": ("未记录完整采集环境", "Measurement environment unavailable")}
        link = ('构建工具 ' if zh else 'Built with ') + link
        link += ' · <a data-measurement-details href="' + href + '">' + captions[status][0 if zh else 1] + '</a>'
        benchmark = re.search(r'<a\b[^>]*\bdata-benchmark-release=[^>]*>.*?</a>', content, re.S)
        if benchmark:
            label = '<span data-report-build-version>' + link + ' · </span>'
            page.write_text(content[:benchmark.start()] + label + content[benchmark.start():], encoding="utf-8")
            continue
        label = '<p data-report-build-version>' + link + '</p>'
        end = '</footer>' if '</footer>' in content else '</body>'
        if end not in content:
            raise ValueError("Report home has no body: " + route)
        page.write_text(content.replace(end, label + end, 1), encoding="utf-8")
    return {"file": FILENAME, "sha256": hashlib.sha256(raw).hexdigest(),
            "version": identity["version"]}


def check_build_version(root, manifest):
    """Verify every declared build and label; reports built before the rename need a rebuild."""

    binding = manifest.get("webstone")
    path = root / FILENAME
    pages = [(route, BeautifulSoup((root / route).read_text(encoding="utf-8"), "html.parser"))
             for route in ("index.html", "en/index.html") if (root / route).is_file()]
    if binding is None:
        if (path.exists() or (root / "browser-eval-version.json").exists() or "browser_eval" in manifest
                or any(page.select_one('[data-webstone-release], [data-browser-eval-release]')
                       for _, page in pages)):
            raise ValueError("Report lost its Webstone version binding")
        return
    if path.is_symlink() or binding.get("file") != FILENAME or not path.is_file():
        raise ValueError("Report Webstone version is missing")
    raw = path.read_bytes()
    identity = json.loads(raw)
    if (hashlib.sha256(raw).hexdigest() != binding.get("sha256")
            or identity.get("role") != "report_builder"
            or identity.get("version") != binding.get("version")
            or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", identity.get("version", ""))
            or not re.fullmatch(r"[0-9a-f]{64}", identity.get("source_sha256", ""))
            or (identity.get("revision") is not None
                and not re.fullmatch(r"[0-9a-f]{40}", identity["revision"]))):
        raise ValueError("Report Webstone version changed")
    if "measurements" in identity:
        runs = identity["measurements"]
        recorded = sum("collection" in item for item in runs)
        expected = "unavailable" if not recorded else "complete" if recorded == len(runs) else "partial"
        if identity.get("collection_status") != expected:
            raise ValueError("Invalid Webstone collection status")
        for run in runs:
            if _measurement(run) != run:
                raise ValueError("Invalid Webstone collection metadata")
    for route, page in pages:
        if page.select_one('[data-english-not-generated]'):
            continue
        if "measurements" in identity:
            details = page.select("[data-measurement-details]")
            if len(details) != 1 or details[0].get("href") != _version_href(route, str(page)):
                raise ValueError("Report lost its Webstone collection link: " + route)
        labels = page.select('[data-webstone-release]')
        if (len(labels) != 1 or labels[0].get("data-webstone-release") != identity["version"]
                or labels[0].get_text(" ", strip=True) != "Webstone v" + identity["version"]
                or labels[0].get("href") != _version_href(route, str(page))):
            raise ValueError("Report lost its Webstone version label: " + route)


def record_build_version(root, *, runs=()):
    """Stamp builders whose report manifest is already complete."""
    path = root / "report-manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"schema_version": 1}
    manifest["webstone"] = bind_build_version(root, runs=runs)
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
