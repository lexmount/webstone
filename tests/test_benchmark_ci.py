"""The dispatch workflow must keep methods isolated and evidence off public logs."""

import gzip
import hashlib
import json
import os
import shutil
import signal
import subprocess
import tarfile
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_only_manual_jobs_archive_outputs_per_attempt():
    workflow = yaml.load((ROOT / ".github/workflows/webfetch.yml").read_text(encoding="utf-8"),
                         Loader=yaml.BaseLoader)
    assert set(workflow["on"]) == {"workflow_dispatch"}
    assert workflow["permissions"] == {"contents": "read"}
    inputs = workflow["on"]["workflow_dispatch"]["inputs"]
    assert all("required" not in inputs[name] for name in ("source_branch", "image", "dockerfile"))
    assert inputs["mode"]["default"] == "smoke"
    assert inputs["dns_mode"]["options"] == ["system", "public_doh"]
    assert inputs["dns_mode"]["default"] == "system"
    build = workflow["jobs"]["build"]
    assert build["if"] == "inputs.source_branch != ''"
    assert build["permissions"] == {"contents": "read", "packages": "write"}
    assert build["steps"][0]["with"]["persist-credentials"] == "false"
    assert build["steps"][-1]["run"] == "bash scripts/benchmark-image.sh build"
    assert build["outputs"]["digest"] == "${{ steps.publish.outputs.digest }}"
    plan = workflow["jobs"]["plan"]
    assert plan["needs"] == "build"
    assert "github.ref_type == 'branch'" in plan["if"]
    assert "needs.build.result == 'success' || needs.build.result == 'skipped'" in plan["if"]
    assert plan["outputs"]["digest"] == "${{ needs.build.outputs.digest }}"
    assert plan["steps"][-1]["env"]["BUILT_DIGEST"] == "${{ needs.build.outputs.digest }}"
    assert plan["steps"][-1]["id"] == "discover"
    assert plan["steps"][-1]["run"] == "bash scripts/benchmark-ci.sh plan"
    assert plan["outputs"]["providers"] == "${{ steps.discover.outputs.providers }}"
    job = workflow["jobs"]["measure"]
    assert job["needs"] == "plan"
    assert job["runs-on"] == plan["runs-on"] == build["runs-on"]
    assert plan["permissions"] == job["permissions"] == {"contents": "read", "packages": "read"}
    collect, upload = job["steps"][-2:]
    assert collect["env"]["BENCHMARK_DNS_MODE"] == "${{ inputs.dns_mode }}"
    assert "BENCHMARK_DNS_MODE" not in plan["steps"][-1]["env"]
    assert collect["run"] == "bash scripts/benchmark-ci.sh measure"
    for step in (plan["steps"][-1], collect):
        assert step["env"]["IMAGE"] == "${{ inputs.image }}"
    assert plan["steps"][-1]["timeout-minutes"] == "100"
    assert job["timeout-minutes"] == (
        "${{ inputs.mode == 'full' && vars.BENCHMARK_RUNNER_PREFIX && 450 || 360 }}"
    )
    assert "timeout-minutes" not in collect
    assert "vars.BENCHMARK_RUNNER_PREFIX" in job["runs-on"]
    assert "github.run_id, github.run_attempt" in job["runs-on"]
    assert job["runs-on"].endswith("|| 'ubuntu-24.04' }}")
    assert job["strategy"]["fail-fast"] == "false"
    assert job["strategy"]["matrix"] == {
        "provider": "${{ fromJSON(needs.plan.outputs.providers) }}",
    }
    assert collect["env"]["BUILT_DIGEST"] == "${{ needs.plan.outputs.digest }}"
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
        if [[ $1 == run && $2 == -d ]]; then exit "${RESOLVER_EXIT:-0}"; fi
        if [[ $1 == run ]]; then
            echo private-diagnostic >&2
            printf '%s' "$PLAN"
            exit "${PLAN_STATUS:-0}"
        fi ;;
    inspect) echo "${RESOLVER_IP:-192.0.2.53}" ;;
    exec) exit "${PROBE_EXIT:-0}" ;;
    start)
        if [[ -n ${STALL:-} || -n ${SLOW:-} ]]; then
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
        elif [[ -n ${SLOW:-} ]]; then
            if [[ $SLOW == replacement ]]; then
                n=$(grep -c '^wait ' "$RUNNER_TEMP/commands")
                if (( n == 2 )); then echo incomplete; exit 1; fi
                if (( n == 3 )); then echo updated > "$RUNNER_TEMP/container/sentinel"; fi
            fi
            tar -cf - -C "$RUNNER_TEMP/container" sentinel
        elif [[ -n ${STALL:-} ]]; then
            test -f "$RUNNER_TEMP/stopped"
            tar -cf - -C "$RUNNER_TEMP/container" sentinel
        else echo sample; exit "${COPY_CODE:-0}"; fi ;;
    wait)
        if [[ -n ${SLOW:-} ]]; then
            if [[ -f $RUNNER_TEMP/waiting && $SLOW == finish ]]; then echo 0; exit; fi
            if [[ $SLOW == replacement ]]; then
                n=$(grep -c '^wait ' "$RUNNER_TEMP/commands")
                if (( n > 1 )); then
                    mkdir "$RUNNER_TEMP/$n"
                    cp "$CI_ARTIFACT_DIR"/*.partial.tar.gz "$RUNNER_TEMP/$n/"
                fi
                if (( n == 4 )); then echo 0; exit; fi
                trap '' TERM
            fi
            touch "$RUNNER_TEMP/waiting"
            exec sleep 30
        fi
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


@pytest.mark.parametrize(("mode", "budget", "accepted"), [
    ("full", "12000", True), ("full", "12001", False), ("full", "0", False),
    ("smoke", "5400", True), ("smoke", "5401", False),
])
def test_collection_budget_by_mode(launcher, mode, budget, accepted):
    cmd, base, output = launcher
    output.mkdir()
    env = dict(base, MODE=mode, BENCHMARK_COLLECTION_SECONDS=budget, EXIT_CODE="0")
    result = subprocess.run(cmd, env=env, capture_output=True, text=True)
    assert (result.returncode == 0) == accepted, result.stderr
    assert (output.parent / "commands").exists() == accepted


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


@pytest.mark.parametrize("mode", ["smoke", "full"])
def test_measurement_has_no_default_collection_deadline(launcher, mode):
    cmd, base, output = launcher
    output.mkdir()
    env = dict(base, MODE=mode, WAIT_ERROR="1")
    env.pop("BENCHMARK_COLLECTION_SECONDS", None)
    assert subprocess.run(cmd, env=env, timeout=10).returncode != 0
    receipt = output / f"{mode}-diting-partial" / "client-error.txt"
    assert "budget_seconds=none " in receipt.read_text(encoding="utf-8")


@pytest.mark.parametrize("outcome", ["finish", "worker-loss", "replacement"])
def test_managed_long_measurement_survives_or_retains_evidence(launcher, outcome):
    cmd, base, output = launcher
    output.mkdir()
    # Accelerate the wait client only. Never shorten the provider's lifetime.
    clock = output.parent / "bin/timeout"
    clock.write_text(
        '#!/usr/bin/env bash\nif [[ "$*" == *"docker wait "* ]]; then\n'
        '    exec "$REAL_TIMEOUT" -k 0.1 0.2 docker wait "${!#}"\nfi\n'
        'exec "$REAL_TIMEOUT" "$@"\n', encoding="utf-8")
    clock.chmod(0o755)
    env = dict(base, MODE="full", SLOW=outcome, REAL_TIMEOUT=shutil.which("timeout"))
    env.pop("BENCHMARK_COLLECTION_SECONDS", None)
    with subprocess.Popen(cmd, env=env, start_new_session=True) as process:
        try:
            if outcome != "worker-loss":
                assert process.wait(timeout=5) == 0
                archive = output / "full-diting/evidence.tar.gz"
                assert list(output.iterdir()) == [archive.parent]
            else:
                end = time.monotonic() + 5
                while not list(output.glob("*.partial.tar.gz")) and time.monotonic() < end:
                    time.sleep(0.05)
                os.killpg(process.pid, signal.SIGKILL)
                assert process.wait(timeout=2) != 0
                archive, = output.glob("*.partial.tar.gz")
                assert hashlib.sha256(archive.read_bytes()).hexdigest() in archive.name
                assert not (output / "full-diting").exists()
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
    if outcome == "replacement":
        copies = []
        for n in (2, 3, 4):
            snapshot, = (output.parent / str(n)).glob("*.partial.tar.gz")
            data = snapshot.read_bytes()
            assert hashlib.sha256(data).hexdigest() in snapshot.name
            copies.append(data)
        assert copies[0] == copies[1]
        with tarfile.open(snapshot) as tar:
            assert tar.extractfile("sentinel").read() == b"updated\n"
        assert not (output.parent / "stopped").exists()
    with tarfile.open(archive) as tar:
        expected = b"updated\n" if outcome == "replacement" else b"completed\n"
        assert tar.extractfile("sentinel").read() == expected
    calls = (output.parent / "commands").read_text(encoding="utf-8").splitlines()
    assert sum(line.startswith("start ") for line in calls) == 1


@pytest.mark.parametrize("built", [False, True])
def test_stalled_provider_keeps_completed_evidence(tmp_path, launcher, built):
    cmd, base, output = launcher
    output.mkdir()
    env = dict(base, MODE="full", STALL="1", BENCHMARK_COLLECTION_SECONDS="1")
    if built:
        env.update(IMAGE="", BUILT_DIGEST="sha256:" + "b" * 64,
                   CI_IMAGE_REPOSITORY="registry.example.org/team/image")
    result = subprocess.run(cmd, env=env, timeout=10, capture_output=True, text=True)
    assert result.returncode != 0
    assert not (tmp_path / "container").exists()
    partial = output / "full-diting-partial"
    assert list(output.iterdir()) == [partial]
    with tarfile.open(partial / "evidence.tar.gz") as archive:
        assert archive.extractfile("sentinel").read() == b"completed\n"
    receipt = (partial / "timeout.txt").read_text(encoding="utf-8")
    assert "timeout mode=full provider=diting budget_seconds=1 exit=124" in receipt
    expected = "registry.example.org/team/image@sha256:" + "b" * 64 if built else base["IMAGE"]
    assert receipt.rstrip().endswith(f" image={expected}")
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
    digest = "sha256:" + "a" * 64
    env = dict(base, MODE="smoke", WAIT_ERROR="1", IMAGE="", BUILT_DIGEST=digest,
               GITHUB_REPOSITORY="Team/Project", GITHUB_ACTOR="actor", PACKAGE_TOKEN="test-token",
               CI_IMAGE_REPOSITORY="")
    assert subprocess.run(cmd, env=env).returncode != 0
    partial = output / "smoke-diting-partial"
    receipt = (partial / "client-error.txt").read_text(encoding="utf-8")
    assert receipt.rstrip().endswith(f" image=ghcr.io/team/project-benchmark@{digest}")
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


@pytest.fixture
def source(tmp_path, launcher):
    _, base, _ = launcher
    origin = tmp_path / "origin"
    origin.mkdir()

    def git(*args, cwd=origin):
        return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()

    git("init", "-q", "-b", "experiment/compare")
    for track in ("preview", "second"):
        folder = origin / "deploy" / track
        folder.mkdir(parents=True)
        (folder / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    git("add", "deploy/preview")
    git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "one track")
    commit = git("rev-parse", "HEAD")
    git("init", "-q", cwd=tmp_path)
    git("remote", "add", "origin", str(origin), cwd=tmp_path)
    docker = tmp_path / "bin/docker"
    docker.write_text("""#!/usr/bin/env bash
set -eu
test -z "${PACKAGE_TOKEN:-}"
echo "$*" >> "$RUNNER_TEMP/commands"
case "$1" in
    login) test "$2" = ghcr.io && test "$(cat)" = test-token ;;
    buildx)
        if [[ -n ${CACHE_ERROR:-} ]]; then echo "$CACHE_ERROR" >&2; exit 1; fi
        echo "Digest:    $DIGEST" ;;
    build)
        test ! -e "$DOCKER_CONFIG/config.json"
        tar -tf - > "$RUNNER_TEMP/members"
        exit "${BUILD_STATUS:-0}" ;;
    push) echo "tag: digest: $DIGEST size: 42" ;;
    *) exit 1 ;;
esac
""", encoding="utf-8")
    env = dict(base, IMAGE="", SOURCE_BRANCH="experiment/compare", DEFAULT_BRANCH="main",
               GITHUB_REF="refs/heads/main", GITHUB_REPOSITORY="Example/Project",
               GITHUB_ACTOR="tester", PACKAGE_TOKEN="test-token", DIGEST="sha256:" + "a" * 64,
               CI_IMAGE_REPOSITORY="", DOCKERFILE="")

    def build(**options):
        return subprocess.run(["bash", str(ROOT / "scripts/benchmark-image.sh"), "build"],
                              cwd=tmp_path, env={**env, **options}, capture_output=True, text=True,
                              timeout=10)

    return build, commit, git


def test_build_committed_tree_and_pin_publish_result(tmp_path, source):
    build, commit, _ = source
    result = build(CACHE_ERROR="manifest unknown")
    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "commands").read_text(encoding="utf-8")
    assert "login ghcr.io " in calls
    assert f"--build-arg WEBSTONE_COMMIT={commit} -f deploy/preview/Dockerfile" in calls
    assert f"push ghcr.io/example/project-benchmark:{commit}-" in calls
    output = (tmp_path / "step-output").read_text(encoding="utf-8")
    assert output == "digest=sha256:" + "a" * 64 + "\n"
    assert (tmp_path / "members").read_text(encoding="utf-8").splitlines() == [
        "deploy/", "deploy/preview/", "deploy/preview/Dockerfile"]
    assert "test-token" not in calls + result.stdout + result.stderr


def test_reuse_commit_with_runner_registry(tmp_path, source):
    build, commit, _ = source
    result = build(CI_IMAGE_REPOSITORY="registry.example.org:5000/team/cache")
    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "commands").read_text(encoding="utf-8").splitlines()
    assert len(calls) == 1 and calls[0].startswith(
        f"buildx imagetools inspect registry.example.org:5000/team/cache:{commit}-")
    output = (tmp_path / "step-output").read_text(encoding="utf-8")
    assert output == "digest=sha256:" + "a" * 64 + "\n"


def test_multiple_tracks_require_an_explicit_recipe(tmp_path, source):
    build, _, git = source
    git("add", "deploy/second")
    git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "two tracks")
    assert build().returncode != 0
    assert not (tmp_path / "step-output").exists()
    for track in ("preview", "second"):
        assert build(DOCKERFILE=f"deploy/{track}/Dockerfile").returncode == 0
    calls = (tmp_path / "commands").read_text(encoding="utf-8").splitlines()
    tags = [s for s in calls if s.startswith("buildx")]
    assert len(set(tags)) == 2


@pytest.mark.parametrize("options", [
    {"GITHUB_REF": "refs/heads/other"}, {"IMAGE": "busybox"}, {"SOURCE_BRANCH": "../bad"},
    {"SOURCE_BRANCH": "missing"}, {"DOCKERFILE": "deploy/../Dockerfile"},
    {"DOCKERFILE": "deploy/missing/Dockerfile"}, {"CACHE_ERROR": "access denied"},
    {"DIGEST": "mutable"}, {"CACHE_ERROR": "manifest unknown", "BUILD_STATUS": "1"},
])
def test_invalid_build_cannot_feed_the_matrix(tmp_path, source, options):
    build, _, _ = source
    assert build(**options).returncode != 0
    assert not (tmp_path / "step-output").exists()
    assert "push " not in (tmp_path / "commands").read_text(encoding="utf-8")


def test_branch_plan_and_measure_use_identical_pinned_image(tmp_path, launcher):
    cmd, base, output = launcher
    digest = "sha256:" + "b" * 64
    opts = dict(IMAGE="", BUILT_DIGEST=digest,
                CI_IMAGE_REPOSITORY="registry.example.org/team/image")
    result, message = discover(launcher, '{"providers":["diting"]}', **opts)
    assert result.returncode == 0 and message == 'providers=["diting"]\n'
    output.mkdir()
    subprocess.run(cmd, env=dict(base, MODE="smoke", EXIT_CODE="0", **opts), check=True)
    calls = (tmp_path / "commands").read_text(encoding="utf-8")
    assert calls.count(f"pull --platform linux/amd64 registry.example.org/team/image@{digest}") == 2
    assert calls.count(f"WEBSTONE_IMAGE_ID=registry.example.org/team/image@{digest}") == 2


def test_prebuilt_package_uses_token_only_for_own_image(tmp_path, launcher):
    token = "token-for-test"
    digest = "@sha256:" + "e" * 64
    for repo in ("ghcr.io/team/repo-benchmark", "ghcr.io/team/repo-benchmark-extra"):
        result, _ = discover(launcher, '{"providers":["diting"]}', IMAGE=repo + digest,
                             GITHUB_REPOSITORY="Team/Repo", GITHUB_ACTOR="actor",
                             PACKAGE_TOKEN=token)
        assert result.returncode == 0
        assert token not in result.stdout + result.stderr
    calls = (tmp_path / "commands").read_text(encoding="utf-8")
    assert token not in calls
    assert calls.count("login ghcr.io ") == 1
    assert calls.count("pull --platform linux/amd64") == 2


@pytest.mark.parametrize("exit_code", [0, 1])
def test_public_dns_for_all_processes_in_the_measurement(launcher, tmp_path, exit_code):
    cmd, base, output = launcher
    output.mkdir()
    env = dict(base, MODE="full", EXIT_CODE=str(exit_code), BENCHMARK_DNS_MODE="public_doh")
    assert subprocess.run(cmd, env=env).returncode == exit_code
    calls = (tmp_path / "commands").read_text(encoding="utf-8").splitlines()
    proxy = next(line for line in calls if line.startswith("run -d"))
    name = proxy.split()[3]
    assert "--user 10001:10001 --read-only" in proxy and "--publish" not in proxy
    assert proxy.endswith("-u https://cloudflare-dns.com/dns-query")
    assert any(c.startswith(f"exec {name} nslookup ") for c in calls)
    bench = next(line for line in calls if line.startswith("create "))
    assert "--dns 192.0.2.53 " in bench and "--cap-add" not in bench
    assert f"rm -fv {name}" in calls
    path = output / ("full-diting-partial" if exit_code else "full-diting")
    receipt = (path / "dns.txt").read_bytes()
    assert b"mode=public_doh" in receipt and b"adguard/dnsproxy@sha256:" in receipt
    checksums = (path / "SHA256SUMS").read_text(encoding="utf-8")
    assert hashlib.sha256(receipt).hexdigest() + "  dns.txt" in checksums


@pytest.mark.parametrize("failure", [
    {"RESOLVER_EXIT": "1"}, {"PROBE_EXIT": "1"}, {"RESOLVER_IP": "invalid"},
])
def test_no_fallback_when_resolver_fails(launcher, tmp_path, failure):
    cmd, base, output = launcher
    output.mkdir()
    env = dict(base, MODE="full", EXIT_CODE="0", BENCHMARK_DNS_MODE="public_doh", **failure)
    assert subprocess.run(cmd, env=env).returncode != 0
    calls = (tmp_path / "commands").read_text(encoding="utf-8").splitlines()
    assert not any(c.startswith("create ") for c in calls)
    assert calls[-1].startswith("rm -fv ") and calls[-1].endswith("-dns")
    assert not list(output.iterdir())


def test_unknown_dns_mode_stops_before_pull(launcher, tmp_path):
    cmd, base, output = launcher
    output.mkdir()
    env = dict(base, MODE="full", EXIT_CODE="0", BENCHMARK_DNS_MODE="unexpected")
    assert subprocess.run(cmd, env=env).returncode != 0
    assert not (tmp_path / "commands").exists()
