"""The dispatch workflow must keep methods isolated and evidence off public logs."""

import gzip
import hashlib
import json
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
    plan = workflow["jobs"]["plan"]
    assert plan["if"] == "github.ref_type == 'branch'"
    assert plan["steps"][-1]["id"] == "discover"
    assert plan["steps"][-1]["run"] == "bash scripts/benchmark-ci.sh plan"
    assert plan["outputs"]["providers"] == "${{ steps.discover.outputs.providers }}"
    job = workflow["jobs"]["measure"]
    assert job["needs"] == "plan"
    assert job["runs-on"] == plan["runs-on"]
    collect, upload = job["steps"][-2:]
    assert collect["run"] == "bash scripts/benchmark-ci.sh measure"
    for step in (plan["steps"][-1], collect):
        assert step["env"]["IMAGE"] == "${{ inputs.image }}"
    assert collect["timeout-minutes"] == "100"
    assert "vars.BENCHMARK_RUNNER_PREFIX" in job["runs-on"]
    assert "github.run_id, github.run_attempt" in job["runs-on"]
    assert job["runs-on"].endswith("|| 'ubuntu-24.04' }}")
    assert job["strategy"]["fail-fast"] == "false"
    assert job["strategy"]["matrix"] == {
        "provider": "${{ fromJSON(needs.plan.outputs.providers) }}",
    }
    assert collect["env"]["PROVIDER"] == "${{ matrix.provider }}"
    assert "CI_ARTIFACT_DIR" not in collect["env"]
    opt_in = workflow["on"]["workflow_dispatch"]["inputs"]["upload_evidence"]
    assert opt_in["type"] == "boolean" and opt_in["default"] == "false"
    assert upload["uses"].startswith("actions/upload-artifact@")
    assert upload["if"] == (
        "${{ !cancelled() && inputs.upload_evidence && steps.collect.outputs.archive != '' }}"
    )
    assert upload["with"]["path"] == "${{ steps.collect.outputs.archive }}"


@pytest.fixture
def launcher(tmp_path):
    tools = tmp_path / "bin"
    tools.mkdir()
    # Exercise the launcher offline. No engine, registry or real mount is needed.
    for name, body in {
        "mv": 'test "$1" = -T && test ! -e "$4" && /bin/mv "$3" "$4"',
        "docker": """
echo "$*" >> "$RUNNER_TEMP/commands"
case "$1" in
    pull|run|create)
        if [[ $1 == "${STALL_SETUP:-}" ]]; then exec sleep 15; fi
        if [[ $1 == run ]]; then
            echo private-diagnostic >&2
            printf '%s' "$PLAN"
            exit "${PLAN_STATUS:-0}"
        fi ;;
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
               CI_ARTIFACT_DIR=str(output), PROVIDER="diting", IMAGE=image,
               GITHUB_OUTPUT=str(tmp_path / "step-output"))
    cmd = ["bash", str(ROOT / "scripts/benchmark-ci.sh"), "measure"]
    return cmd, env, output


def discover(launcher, plan, **options):
    cmd, base, output = launcher
    target = output.parent / "job-output"
    env = dict(base, PLAN=plan, GITHUB_OUTPUT=str(target), **options)
    for key in ("CI_ARTIFACT_DIR", "MODE", "PROVIDER"):
        env.pop(key, None)
    result = subprocess.run([*cmd[:-1], "plan"], env=env, capture_output=True, text=True,
                            timeout=10)
    assert "private-diagnostic" not in result.stdout + result.stderr
    return result, target.read_text(encoding="utf-8") if target.exists() else ""


def test_discover_and_run_another_track(tmp_path, launcher):
    cmd, base, output = launcher
    providers = ["extract-v2", "tool_1.2"]
    image = "example.org/extract@sha256:" + "b" * 64
    plan = json.dumps({"providers": providers, "tasks": 50, "include": "ignored"}, indent=2)
    result, message = discover(launcher, plan, IMAGE=image)
    assert result.returncode == 0, result.stderr
    assert message == 'providers=["extract-v2","tool_1.2"]\n'
    assert not output.exists()
    output.mkdir()
    for provider in json.loads(message.split("=", 1)[1]):
        env = dict(base, IMAGE=image, MODE="full", PROVIDER=provider, EXIT_CODE="0")
        subprocess.run(cmd, env=env, check=True)
        assert (output / f"full-{provider}" / "SHA256SUMS").is_file()
    calls = (tmp_path / "commands").read_text(encoding="utf-8").splitlines()
    plans = [call for call in calls if call.startswith("run ")]
    assert len(plans) == 1 and "--network none" in plans[0]
    assert plans[0].endswith(f"-e WEBSTONE_IMAGE_ID={image} {image} plan")
    assert [call.split()[-1] for call in calls if call.startswith("create ")] == providers


@pytest.mark.parametrize("plan", [
    "", "not JSON", "null", "{}", '{"providers":"oops"}', '{"providers":[]}',
    '{"providers":["same","same"]}', '{"providers":[{"include":"oops"}]}',
    '{"providers":["../escape"]}', '{"providers":["a-partial"]}', '{"providers":["a",""]}',
    json.dumps({"providers": ["a\nextra=bad"]}), json.dumps({"providers": ["x" * 101]}),
    json.dumps({"providers": [f"p{i}" for i in range(257)]}),
    '{"providers":["valid"]}' + " " * 65536,
])
def test_bad_plan_never_publishes_a_matrix(launcher, plan):
    result, message = discover(launcher, plan)
    assert result.returncode != 0
    assert message == ""


def test_parallel_limit_does_not_truncate_the_plan(launcher):
    providers = [f"provider-{i}" for i in range(7)]
    result, message = discover(launcher, json.dumps({"providers": providers}))
    assert result.returncode == 0, result.stderr
    assert json.loads(message.removeprefix("providers=")) == providers


def test_plan_failure_even_with_valid_json(launcher):
    result, message = discover(launcher, '{"providers":["one"]}', PLAN_STATUS="1")
    assert result.returncode != 0
    assert message == ""


@pytest.mark.parametrize("code", [0, 1])
def test_portable_runner_seals_only_this_jobs_evidence(launcher, code):
    cmd, base, output = launcher
    env = dict(base, MODE="smoke", EXIT_CODE=str(code))
    del env["CI_ARTIFACT_DIR"]
    assert subprocess.run(cmd, env=env).returncode == code
    assert not output.exists()
    line = Path(env["GITHUB_OUTPUT"]).read_text(encoding="utf-8").strip()
    assert line.startswith("archive=")
    directory = Path(line.removeprefix("archive="))
    assert directory.parent.parent == Path(env["RUNNER_TEMP"])
    assert directory.name == "smoke-diting" + ("-partial" if code else "")
    assert {f.name for f in directory.iterdir()} == {"evidence.tar.gz", "SHA256SUMS"}


def test_failed_copy_never_exports_an_upload_path(launcher):
    cmd, base, _ = launcher
    env = dict(base, MODE="smoke", EXIT_CODE="0", COPY_CODE="1", CI_ARTIFACT_DIR="")
    assert subprocess.run(cmd, env=env).returncode != 0
    assert not Path(env["GITHUB_OUTPUT"]).exists()


@pytest.mark.parametrize(("mode", "code"), [("smoke", 1), ("full", 0)])
def test_image_job_and_evidence(tmp_path, launcher, mode, code):
    cmd, base, output = launcher
    env = dict(base, MODE=mode, EXIT_CODE=str(code))
    image = env["IMAGE"]
    assert subprocess.run(cmd, env=dict(env, IMAGE="example.org/webfetch:latest")).returncode != 0
    assert subprocess.run(cmd, env=env).returncode != 0
    output.mkdir()
    assert subprocess.run(cmd, env=dict(env, PROVIDER="../escape")).returncode != 0
    assert not (tmp_path / "commands").exists()
    assert subprocess.run(cmd, env=env).returncode == code
    assert not Path(env["GITHUB_OUTPUT"]).exists()
    calls = (tmp_path / "commands").read_text(encoding="utf-8").splitlines()
    assert calls[1].endswith(f"-e WEBSTONE_IMAGE_ID={image} {image} {mode} diting")
    assert "--cpus 4 --memory 6g --memory-swap 6g --shm-size 512m" in calls[1]
    container = calls[1].split()[2]
    assert calls[2] == f"cp - {container}:/"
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
    env = dict(base, MODE="full", STALL="1", BENCHMARK_COLLECTION_SECONDS="1")
    result = subprocess.run(cmd, env=env, timeout=10, capture_output=True, text=True)
    assert result.returncode != 0
    assert not (tmp_path / "container").exists()
    partial = output / "full-diting-partial"
    assert list(output.iterdir()) == [partial]
    with tarfile.open(partial / "evidence.tar.gz") as archive:
        assert archive.extractfile("sentinel").read() == b"completed\n"
    receipt = (partial / "timeout.txt").read_text(encoding="utf-8")
    assert "timeout mode=full provider=diting budget_seconds=1 exit=124" in receipt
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
    env = dict(base, MODE="full", STALL_SETUP=step, BENCHMARK_COLLECTION_SECONDS="1")
    if step == "run":
        result, message = discover(launcher, "", STALL_SETUP=step, BENCHMARK_COLLECTION_SECONDS="1")
        assert message == ""
        assert "Offline plan failed" in result.stderr
    else:
        result = subprocess.run(cmd, env=env, timeout=10, capture_output=True, text=True)
        assert "setup failed for diting (timeout" in result.stderr
    assert result.returncode != 0
    assert not list(output.iterdir())
    calls = (tmp_path / "commands").read_text(encoding="utf-8").splitlines()
    assert not any(call.startswith("start ") for call in calls)
    if step == "pull":
        assert len(calls) == 1
    else:
        call = calls[1].split()
        assert calls[-1] == f"rm -fv {call[call.index('--name') + 1]}"


def test_recovery_deadline_discards_unsealed_stage(tmp_path, launcher):
    cmd, base, output = launcher
    output.mkdir()
    env = dict(base, MODE="full", EXIT_CODE="0", STALL_COPY="1", BENCHMARK_RECOVERY_SECONDS="1")
    result = subprocess.run(cmd, env=env, timeout=10)
    assert result.returncode == 124
    assert not list(output.iterdir())
    calls = (tmp_path / "commands").read_text(encoding="utf-8").splitlines()
    assert calls[-1].startswith("rm -fv ")
