"""Stage the locked public dataset and Linux releases in the image build."""

import hashlib
import json
import shutil
import tarfile
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import urlopen

from harness.benchmarks.data import binding, definition_path


ENGINES = Path("/engines")


def install_engine(item):
    name, release = item
    directory = ENGINES / "lib" / name
    directory.mkdir(parents=True)
    executable = directory / release["executable"]
    url = release["url"]
    with tempfile.TemporaryFile() as archive:
        with urlopen(url, timeout=180) as response:
            shutil.copyfileobj(response, archive)
        archive.seek(0)
        if hashlib.file_digest(archive, "sha256").hexdigest() != release["sha256"]:
            raise ValueError(f"Release checksum mismatch for {name}")
        archive.seek(0)
        if url.endswith(".zip"):
            with zipfile.ZipFile(archive) as package:
                package.extractall(directory)
        elif url.endswith(".tar.gz"):
            with tarfile.open(fileobj=archive) as package:
                package.extractall(directory, filter="data")
        else:
            with executable.open("wb") as dest:
                shutil.copyfileobj(archive, dest)
    executable.chmod(0o755)
    with executable.open("rb") as binary:
        if hashlib.file_digest(binary, "sha256").hexdigest() != release["binary_sha256"]:
            raise ValueError(f"Executable checksum mismatch for {name}")
    (ENGINES / executable.name).symlink_to(executable.relative_to(ENGINES))
    print(f"Installed {name}", flush=True)


def install_dataset():
    track = binding("webfetch")
    task = Path(track["datasets"][track["default_dataset"]]["path"])
    dataset = definition_path("webfetch", task.with_name("dataset.json").as_posix())
    inputs = Path("/inputs")
    inputs.mkdir()
    for name in ("dataset.json", "dataset-catalog.json", "source-inputs.json"):
        shutil.copyfile(dataset.with_name(name), inputs / name)


if __name__ == "__main__":
    methods = json.loads(Path("markdown-cli.json").read_text())
    ENGINES.mkdir()
    with ThreadPoolExecutor(max_workers=4) as workers:
        dataset = workers.submit(install_dataset)
        releases = [(name, m["linux_amd64"]) for name, m in methods.items() if "linux_amd64" in m]
        list(workers.map(install_engine, releases))
        dataset.result()
