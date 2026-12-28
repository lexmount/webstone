"""Fresh local processes. Only the browser tree contributes CPU and memory."""

import contextlib
import os
import signal
import socket
import subprocess
import time
import urllib.request

from PIL import Image, ImageChops


@contextlib.contextmanager
def process(command, **kwargs):
    proc = subprocess.Popen(command, start_new_session=True, stderr=subprocess.DEVNULL, **kwargs)
    try:
        yield proc
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()


def check_port(port):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))


def ready(proc, url):
    for _ in range(100):
        if proc.poll() is not None:
            raise ValueError("Process exited before readiness")
        try:
            with urllib.request.urlopen(url, timeout=0.5) as response:
                return response.read()
        except OSError:
            time.sleep(0.05)
    raise TimeoutError("Local endpoint did not start")


def sample(proc, totals):
    import psutil

    rss = 0
    for child in [proc, *proc.children(recursive=True)]:
        with contextlib.suppress(psutil.NoSuchProcess):
            usage = child.cpu_times()
            totals[child.pid] = usage.user + usage.system
            rss += child.memory_info().rss
    return rss / 2**20


def measure(pid, cmd, env, cwd, log):
    import psutil

    proc = psutil.Process(pid)
    totals = {}
    peak = sample(proc, totals)
    initial = sum(totals.values())
    with log.open("wb") as stream:
        start = time.monotonic()
        with subprocess.Popen(
            cmd, cwd=cwd, env=env, stdout=stream, stderr=subprocess.STDOUT
        ) as client:
            try:
                while client.poll() is None:
                    peak = max(peak, sample(proc, totals))
                    if time.monotonic() - start > 180:
                        raise TimeoutError("Client deadline")
                    try:
                        client.wait(timeout=0.01)
                    except subprocess.TimeoutExpired:
                        pass
                elapsed = time.monotonic() - start
                peak = max(peak, sample(proc, totals))
                if client.returncode:
                    raise ValueError("Client failed")
            finally:
                if client.poll() is None:
                    client.kill()
    return {"crawl": elapsed * 1000, "cpu": sum(totals.values()) - initial, "rss": peak}


def screenshot(command, url, path):
    with path.open("wb") as stream:
        start = time.monotonic()
        with process([*command, url], stdout=stream) as proc:
            while True:
                if path.exists() and path.read_bytes().endswith(
                    bytes.fromhex("0000000049454e44ae426082")
                ):
                    break
                if time.monotonic() - start > 20:
                    raise TimeoutError("Incomplete PNG")
                if proc.poll() is not None and not path.stat().st_size:
                    raise ValueError("Missing PNG")
                time.sleep(0.001)
            elapsed = time.monotonic() - start
            if proc.wait(timeout=10):
                raise ValueError("Screenshot command failed")
    return elapsed * 1000


def verify_png(path, reference):
    with Image.open(path) as im, Image.open(reference) as ref:
        if im.format != "PNG" or im.size != (800, 600):
            raise ValueError("Wrong viewport")
        grey = im.convert("L")
        if sum(grey.histogram()[:200]) < 500:
            raise ValueError("Empty screenshot")
        if ImageChops.difference(grey, ref.convert("L")).histogram()[0] < 0.99 * 800 * 600:
            raise ValueError("Screenshot differs from the control")
