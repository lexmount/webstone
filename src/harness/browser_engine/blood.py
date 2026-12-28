"""Blood Browser public demo. Original clients and fixtures stay upstream."""

import json
import os
import re
import subprocess
import tempfile
from contextlib import contextmanager

from harness.browser_engine import native
from harness.record_io import file_sha256

REVISION = "cef8ae911829962dbe3bb9b825526a9039ddd0e2"
SOURCES = {
    "protocol": (
        "context-dot-dev/blood-browser",
        REVISION,
        "389739097dedd7e71ecf7f4e76578c39490c0dd683885eba6e24919a9c572b50",
    ),
    "demo": (
        "lightpanda-io/demo",
        "eabe73fa9cf795cf48d8faaacc849489fd5bbe6e",
        "923b23c4d848dab7655280c921afff73f93aaeb279f891dd414d83566e10f66a",
    ),
    "site": (
        "lightpanda-io/demo",
        "2236c4023dea4a00de0951822e9bf21adf672de1",
        "b18e25b7108243c9601fc2e9b77c177c1d40bfffa25c054c86637e01c3a025ec",
    ),
}
NAME = "Blood Bench"
ID = "blood-browser-benchmarks"
DEFINITION = "local-arm64"
SCOPE = "Lightpanda demo on Apple Silicon. Three fresh sessions each for a serial crawl of 933 URLs and 100 product checks, 20 cold screenshots and one unpacked size observation. Peak RSS includes shared mappings. The private 240-page replay is excluded."
METRICS = {
    "crawl": ("Crawl · 933 URLs", "ms", 3),
    "cpu": ("Crawl CPU", "seconds", 3),
    "rss": ("Peak RSS", "mib", 3),
    "automation": ("Puppeteer × 100", "ms", 3),
    "capture": ("Cold screenshot", "ms", 20),
    "size": ("Installed size", "mib", 1),
}
TASKS = {"automation": 3, "crawl": 3, "capture": 20, "size": 1}
DIRECTIONS = dict.fromkeys(METRICS, "min")
URL = "http://127.0.0.1:1234"


def unpack(cache, directory, url, digest, *, strip=False):
    archive = cache / directory.name
    if archive.is_symlink():
        raise ValueError("Bad archive: " + directory.name)
    if not archive.exists() or file_sha256(archive) != digest:
        with tempfile.TemporaryDirectory(dir=cache) as stage:
            tmp = os.path.join(stage, "download")
            subprocess.run(
                ["curl", "-fsSL", "--retry", "2", "--max-time", "450", url, "-o", tmp],
                check=True,
            )
            if file_sha256(tmp) != digest:
                raise ValueError("Unexpected download: " + url)
            os.replace(tmp, archive)
    if archive.is_symlink() or file_sha256(archive) != digest:
        raise ValueError("Bad archive: " + directory.name)
    directory.mkdir()
    subprocess.run(
        ["tar", "-xf", archive, "-C", directory, *(["--strip-components=1"] if strip else [])],
        check=True,
    )


def prepare(root, cache, methods):
    cache.mkdir(parents=True, exist_ok=True)
    for key, (repo, commit, digest) in SOURCES.items():
        unpack(
            cache,
            root / key,
            f"https://codeload.github.com/{repo}/tar.gz/{commit}",
            digest,
            strip=True,
        )
    for key, spec in methods.items():
        unpack(cache, root / key, spec.url, spec.sha256)
    demo = root / "demo"
    (demo / "public/amiibo").rename(root / "unused")
    (root / "site/public/amiibo").rename(demo / "public/amiibo")
    bench = root / "protocol/bench"
    html = re.search("small:'([^']+)'", (bench / "main.mjs").read_text(encoding="utf-8"))[1]
    (demo / "public/small.html").write_text(html, encoding="utf-8")
    flags = json.loads(
        subprocess.check_output(
            [
                "node",
                "--input-type=module",
                "-e",
                "import {flags} from './browsers.mjs';console.log(JSON.stringify(flags))",
            ],
            cwd=bench,
        )
    )
    subprocess.run(
        ["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
        cwd=demo,
        check=True,
        timeout=180,
    )
    for folder, source, name in [
        ("runner", "main.go", "server"),
        ("chromedp", "crawler/main.go", "crawler"),
    ]:
        subprocess.run(
            ["go", "build", "-mod=readonly", "-o", root / name, source],
            cwd=demo / folder,
            check=True,
            timeout=450,
        )
    return flags


def client(root, task, address, smoke):
    env = dict(os.environ, BASE_URL=URL, BROWSER_ADDRESS=address, RUNS="2" if smoke else "100")
    if task == "automation":
        return ["node", "puppeteer/cdp.js"], env
    return [
        root / "crawler",
        "--pool",
        "1",
        "--cdp",
        address,
        *(["--limit", "10"] if smoke else []),
        URL + "/amiibo/",
    ], env


def validate(task, log, smoke=False):
    if task == "automation":
        count = 2 if smoke else 100
        if not re.search(rf"^total runs {count}$", log, re.M):
            raise ValueError("Incomplete script")
        duration = re.search(r"^total duration \(ms\) (\d+)$", log, re.M)
        if not duration:
            raise ValueError("Missing script timer")
        return {"automation": int(duration[1])}
    expected = 10 if smoke else 933
    urls = re.findall(r"\bfetch url=(\S+)", log)
    if (
        not re.search(rf"Crawler results[^\n]*urls={expected}\b", log)
        or "ERROR" in log
        or len(urls) != expected
        or len(set(urls)) != expected
        or any(not x.startswith(URL + "/amiibo/") for x in urls)
    ):
        raise ValueError("Crawl failed or repeated a URL")
    return {}


def check_trial(task, values, path, smoke):
    if task in ("crawl", "automation"):
        log = path.read_text(encoding="utf-8")
        result = validate(task, log, smoke)
        if task == "automation" and result != values:
            raise ValueError("Script timer mismatch")
        if task == "crawl":
            return sorted(re.findall(r"\bfetch url=(\S+)", log))
    if task == "size" and int(path.read_text(encoding="utf-8")) / 2**20 != values["size"]:
        raise ValueError("Size mismatch")


FIELDS = {
    "automation": {"automation"},
    "capture": {"capture"},
    "crawl": {"crawl", "cpu", "rss"},
    "size": {"size"},
}

PROTOCOL = "The crawler waits for a link after navigation. Its 5 ms retry interval can change the ranking. The script checks price, image, related products and reviews. Screenshot timing ends at a complete 800 × 600 PNG. Size includes the executable or the required distribution folder."


CONTROL = "chromium"
WARMUPS = STABLE_IMAGES = {"capture"}


def extension(task):
    return ".png" if task in STABLE_IMAGES else ".bin"


@contextmanager
def environment(root):
    native.check_port(1234)
    with native.process(
        [root / "server", "-serve"], cwd=root / "demo", stdout=subprocess.DEVNULL
    ) as server:
        native.ready(server, URL + "/small.html")
        yield


def trial(root, flags, method, spec, task, artifact, smoke):
    binary = root / method / spec.binary
    if task == "size":
        files = binary.parent.rglob("*") if spec.bundle else [binary]
        size = sum(f.stat().st_size for f in files if f.is_file())
        artifact.write_text(str(size), encoding="utf-8")
        return {"size": size / 2**20}
    with tempfile.TemporaryDirectory() as profile:
        if task == "capture":
            cmd = spec.command(root, method, profile, flags, artifact)
            return {"capture": native.screenshot(cmd, URL + "/small.html", artifact)}
        cmd = spec.command(root, method, profile, flags)
        if spec.network_sandbox:
            cmd = [
                "sandbox-exec",
                "-p",
                '(version 1)(allow default)(deny network-outbound (remote ip "*:*"))(allow network-outbound (remote ip "localhost:*"))',
                *cmd,
            ]
        native.check_port(19222)
        with native.process(cmd, stdout=subprocess.DEVNULL) as browser:
            endpoint = json.loads(native.ready(browser, "http://127.0.0.1:19222/json/version"))
            address = endpoint.get("webSocketDebuggerUrl") or "ws://127.0.0.1:19222"
            cmd, env = client(root, task, address, smoke)
            stats = native.measure(browser.pid, cmd, env, root / "demo", artifact)
            return (
                stats
                if task == "crawl"
                else validate(task, artifact.read_text(encoding="utf-8"), smoke)
            )


GUIDE = "Lower is better. Each column shows the median of complete trials."

# Display units are independent of the units in the measurement receipts.
DISPLAY = {
    "crawl": (
        "s",
        0.001,
        "All browsers visited the same 933 URLs in sequence. The client waits for a link and retries every 5 ms. That wait counts toward elapsed time.",
    ),
    "cpu": (
        "s",
        1,
        "The CPU clock adds work across the browser and its child processes. It can advance faster than wall time when several cores are active.",
    ),
    "rss": (
        "MiB",
        1,
        "Each reading is the largest sum of resident memory sampled during one crawl. Shared pages may be counted in several processes. This is not Linux PSS.",
    ),
    "automation": (
        "s",
        0.001,
        "One batch opens 100 fresh shopping sessions. Each must return the expected price, image, related items and reviews. The timer covers the entire batch.",
    ),
    "capture": (
        "ms",
        1,
        "Each fresh process renders the same local page. Timing ends when the complete 800 × 600 PNG is available. One warmup is excluded. Check the slowest launches as well as the median.",
    ),
    "size": (
        "MiB",
        1,
        "The installed size includes the executable or its required distribution folder. One measurement per build suffices because the files do not change between runs.",
    ),
}


def findings(scores, names, samples, t):
    """Contrast the crawl winner with the runner-up on the same three crawls."""
    order = sorted(scores, key=lambda k: scores[k]["crawl"])
    first, second = order[:2]
    a, b = scores[first], scores[second]
    if a["crawl"] == b["crawl"]:
        return t("The fastest crawl was a tie."), t(GUIDE)
    lead = t("{a} finished the 933-URL crawl in {time:.2f} s, {gap:.2f} s ahead of {b}.").format(
        a=names[first],
        b=names[second],
        time=a["crawl"] / 1000,
        gap=(b["crawl"] - a["crawl"]) / 1000,
    )
    if a["cpu"] > b["cpu"] and a["rss"] > b["rss"]:
        lead += t(
            " It used {cpu:.2f} times as much CPU time and {rss:.2f} times as much peak memory."
        ).format(cpu=a["cpu"] / b["cpu"], rss=a["rss"] / b["rss"])
    shop = min(order, key=lambda k: scores[k]["automation"])
    if shop == first or scores[shop]["automation"] == a["automation"]:
        return lead, t(GUIDE)
    note = t(
        "The order changed on the shopping task. {b} checked 100 product pages in {batch:.2f} s. {a} took {other:.2f} s. The crawl waits for a link. The shop script opens a fresh context each time and checks four product fields."
    ).format(
        a=names[first],
        b=names[shop],
        batch=scores[shop]["automation"] / 1000,
        other=a["automation"] / 1000,
    )
    slow = max(samples[first, "crawl"])
    fast = min(min(samples[k, "crawl"]) for k in order[1:])
    if round(slow / 1000, 2) < round(fast / 1000, 2):
        note += t(
            " Even the slowest crawl by {a} ({slow:.2f} s) finished before the fastest by any other browser ({fast:.2f} s)."
        ).format(a=names[first], slow=slow / 1000, fast=fast / 1000)
    return lead, note
