"""The dispatch workflow must keep methods isolated and evidence off public logs."""

import gzip
import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_only_manual_jobs_archive_outputs_per_attempt():
    workflow = yaml.load((ROOT / ".github/workflows/webfetch.yml").read_text(encoding="utf-8"),
                         Loader=yaml.BaseLoader)
    assert set(workflow["on"]) == {"workflow_dispatch"}
    assert workflow["permissions"] == {"contents": "read"}
    job = workflow["jobs"]["measure"]
    assert job["runs-on"] == "ci-docker-${{ github.run_id }}-${{ github.run_attempt }}"
    assert job["strategy"]["fail-fast"] == "false"
    assert sorted(job["strategy"]["matrix"]["engine"]) == [
        "chromium", "diting", "kitesurf-local", "lightpanda", "moli-webfetch", "obscura",
    ]
    assert job["steps"][-1]["env"]["ARTIFACT_DIR"] == "/workspace/artifacts"
    assert not any("upload-artifact" in step.get("uses", "") for step in job["steps"])


@pytest.mark.parametrize(("mode", "code"), [("smoke", 1), ("full", 0)])
def test_image_job_and_evidence(tmp_path, mode, code):
    tools = tmp_path / "bin"
    tools.mkdir()
    # Exercise the launcher offline. No engine, registry or real mount is needed.
    for name, body in {
        "mountpoint": 'test "$2" = "$ARTIFACT_DIR" && test -d "$2"',
        "mv": 'test "$1" = -T && test ! -e "$4" && /bin/mv "$3" "$4"',
        "docker": """
echo "$*" >> "$RUNNER_TEMP/commands"
case "$1" in
    create) echo example ;;
    cp)
        if [[ $2 == - ]]; then tar -tf - | grep -qx "out/";
        else echo sample; exit "${COPY_CODE:-0}"; fi ;;
    wait) echo "$EXIT_CODE" ;;
esac
""",
    }.items():
        exe = tools / name
        exe.write_text("#!/usr/bin/env bash\nset -eu\n" + body + "\n", encoding="utf-8")
        exe.chmod(0o755)
    if gtar := shutil.which("gtar"):
        (tools / "tar").symlink_to(gtar)
    image = "example.org/webfetch@sha256:" + "e" * 64
    output = tmp_path / "artifacts"
    env = dict(os.environ, RUNNER_TEMP=str(tmp_path), PATH=f"{tools}:{os.environ['PATH']}",
               ARTIFACT_DIR=str(output), MODE=mode, ENGINE="diting", IMAGE=image,
               EXIT_CODE=str(code))
    cmd = ["bash", str(ROOT / "scripts/webfetch-ci.sh")]
    assert subprocess.run(cmd, env=dict(env, IMAGE="example.org/webfetch:latest")).returncode != 0
    assert subprocess.run(cmd, env=env).returncode != 0
    output.mkdir()
    assert subprocess.run(cmd, env=dict(env, ENGINE="../escape")).returncode != 0
    assert not (tmp_path / "commands").exists()
    assert subprocess.run(cmd, env=env).returncode == code
    calls = (tmp_path / "commands").read_text(encoding="utf-8").splitlines()
    assert calls[1].endswith(f"--network none {image} plan")
    assert calls[2].endswith(f"-e WEBSTONE_IMAGE_ID={image} {image} {mode} diting")
    assert "--cpus 2 --memory 4g --memory-swap 4g --shm-size 512m" in calls[2]
    assert calls[3] == "cp - example:/"
    assert calls[-1] == "rm -fv example"
    directory = output / (f"{mode}-diting" + ("-partial" if code else ""))
    archive = (directory / "evidence.tar.gz").read_bytes()
    assert gzip.decompress(archive) == b"sample\n"
    assert (directory / "SHA256SUMS").read_text(encoding="utf-8").split() == [
        hashlib.sha256(archive).hexdigest(), "evidence.tar.gz",
    ]
    assert subprocess.run(cmd, env=dict(env, COPY_CODE="9")).returncode != 0
    assert list(output.iterdir()) == [directory]
    assert subprocess.run(cmd, env=env).returncode != 0
    assert (directory / "evidence.tar.gz").read_bytes() == archive
