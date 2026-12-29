"""The dispatch workflow must keep methods isolated and evidence off public logs."""

import gzip
import hashlib
import os
import shutil
import subprocess
import tarfile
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
    assert job["steps"][-1]["timeout-minutes"] == "100"
    assert job["runs-on"] == "ci-docker-${{ github.run_id }}-${{ github.run_attempt }}"
    assert job["strategy"]["fail-fast"] == "false"
    assert sorted(job["strategy"]["matrix"]["engine"]) == [
        "chromium", "diting", "kitesurf-local", "lightpanda", "moli-webfetch", "obscura",
    ]
    assert job["steps"][-1]["env"]["ARTIFACT_DIR"] == "/workspace/artifacts"
    assert not any("upload-artifact" in step.get("uses", "") for step in job["steps"])


@pytest.fixture
def launcher(tmp_path):
    tools = tmp_path / "bin"
    tools.mkdir()
    # Exercise the launcher offline. No engine, registry or real mount is needed.
    for name, body in {
        "mountpoint": 'test "$2" = "$ARTIFACT_DIR" && test -d "$2"',
        "mv": 'test "$1" = -T && test ! -e "$4" && /bin/mv "$3" "$4"',
        "docker": """
echo "$*" >> "$RUNNER_TEMP/commands"
case "$1" in
    pull|run|create)
        if [[ $1 == "${STALL_SETUP:-}" ]]; then exec sleep 15; fi ;;
    start)
        if [[ -n ${STALL:-} ]]; then
            mkdir "$RUNNER_TEMP/container"
            echo completed > "$RUNNER_TEMP/container/sentinel"
        fi ;;
    stop) touch "$RUNNER_TEMP/stopped" ;;
    rm) rm -rf "$RUNNER_TEMP/container" ;;
    cp)
        if [[ $2 == - ]]; then
            tar -tf - | grep -qx "out/"
            if [[ ${STALL_SETUP:-} == seed ]]; then exec sleep 15; fi
        elif [[ -n ${STALL_COPY:-} ]]; then exec sleep 15
        elif [[ -n ${STALL:-} ]]; then
            test -f "$RUNNER_TEMP/stopped"
            tar -cf - -C "$RUNNER_TEMP/container" sentinel
        else echo sample; exit "${COPY_CODE:-0}"; fi ;;
    wait)
        if [[ -n ${WAIT_ERROR:-} ]]; then exit 1; fi
        if [[ -n ${STALL:-} ]]; then exec sleep 15; fi
        echo "$EXIT_CODE" ;;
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
               ARTIFACT_DIR=str(output), ENGINE="diting", IMAGE=image)
    cmd = ["bash", str(ROOT / "scripts/webfetch-ci.sh")]
    return cmd, env, output


@pytest.mark.parametrize(("mode", "code"), [("smoke", 1), ("full", 0)])
def test_image_job_and_evidence(tmp_path, launcher, mode, code):
    cmd, base, output = launcher
    env = dict(base, MODE=mode, EXIT_CODE=str(code))
    image = env["IMAGE"]
    assert subprocess.run(cmd, env=dict(env, IMAGE="example.org/webfetch:latest")).returncode != 0
    assert subprocess.run(cmd, env=env).returncode != 0
    output.mkdir()
    assert subprocess.run(cmd, env=dict(env, ENGINE="../escape")).returncode != 0
    assert not (tmp_path / "commands").exists()
    assert subprocess.run(cmd, env=env).returncode == code
    calls = (tmp_path / "commands").read_text(encoding="utf-8").splitlines()
    assert calls[1].endswith(f"--network none {image} plan")
    assert calls[2].endswith(f"-e WEBSTONE_IMAGE_ID={image} {image} {mode} diting")
    for call in calls[1:3]:
        assert "--cpus 4 --memory 6g --memory-swap 6g --shm-size 512m" in call
    container = calls[2].split()[2]
    assert calls[3] == f"cp - {container}:/"
    assert calls[-1] == f"rm -fv {container}"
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


def test_stalled_provider_keeps_completed_evidence(tmp_path, launcher):
    cmd, base, output = launcher
    output.mkdir()
    env = dict(base, MODE="full", STALL="1", WEBFETCH_COLLECTION_SECONDS="1")
    result = subprocess.run(cmd, env=env, timeout=10, capture_output=True, text=True)
    assert result.returncode != 0
    assert not (tmp_path / "container").exists()
    partial = output / "full-diting-partial"
    assert list(output.iterdir()) == [partial]
    with tarfile.open(partial / "evidence.tar.gz") as archive:
        assert archive.extractfile("sentinel").read() == b"completed\n"
    receipt = (partial / "timeout.txt").read_text(encoding="utf-8")
    assert "timeout mode=full engine=diting budget_seconds=1 exit=124" in receipt
    sums = {}
    for line in (partial / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        digest, name = line.split()
        assert line in result.stdout
        sums[name] = digest
    assert sums == {
        name: hashlib.sha256((partial / name).read_bytes()).hexdigest()
        for name in ("evidence.tar.gz", "timeout.txt")
    }


def test_wait_client_error_is_not_a_provider_timeout(launcher):
    cmd, base, output = launcher
    output.mkdir()
    assert subprocess.run(cmd, env=dict(base, MODE="smoke", WAIT_ERROR="1")).returncode != 0
    partial = output / "smoke-diting-partial"
    assert (partial / "client-error.txt").is_file()
    assert not (partial / "timeout.txt").exists()


@pytest.mark.parametrize("step", ["pull", "run", "create", "seed"])
def test_setup_deadline_removes_owned_container(tmp_path, launcher, step):
    cmd, base, output = launcher
    output.mkdir()
    env = dict(base, MODE="full", STALL_SETUP=step, WEBFETCH_COLLECTION_SECONDS="1")
    result = subprocess.run(cmd, env=env, timeout=10, capture_output=True, text=True)
    assert result.returncode != 0
    assert "setup failed for diting (timeout" in result.stderr
    assert not list(output.iterdir())
    calls = (tmp_path / "commands").read_text(encoding="utf-8").splitlines()
    assert not any(call.startswith("start ") for call in calls)
    if step == "pull":
        assert len(calls) == 1
    else:
        call = calls[1 if step == "run" else 2].split()
        assert calls[-1] == f"rm -fv {call[call.index('--name') + 1]}"


def test_recovery_deadline_discards_unsealed_stage(tmp_path, launcher):
    cmd, base, output = launcher
    output.mkdir()
    env = dict(base, MODE="full", EXIT_CODE="0", STALL_COPY="1", WEBFETCH_RECOVERY_SECONDS="1")
    result = subprocess.run(cmd, env=env, timeout=10)
    assert result.returncode == 124
    assert not list(output.iterdir())
    calls = (tmp_path / "commands").read_text(encoding="utf-8").splitlines()
    assert calls[-1].startswith("rm -fv ")
