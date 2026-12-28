"""The dispatch workflow must keep methods isolated and evidence off public logs."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_only_manual_jobs_seal_outputs_per_attempt():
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
    upload, = [step["with"] for step in job["steps"]
               if step.get("uses", "").startswith("actions/upload-artifact@")]
    assert upload["path"] == "${{ runner.temp }}/evidence.cms"
    assert "${{ github.run_attempt }}" in upload["name"]
    assert "${{ matrix.engine }}" in upload["name"]


@pytest.mark.parametrize(("mode", "code"), [("smoke", 1), ("full", 0)])
def test_image_job_and_evidence(tmp_path, mode, code):
    tools = tmp_path / "bin"
    tools.mkdir()
    # Exercise the launcher offline. No engine, registry or recipient is needed.
    for name, body in {
        "openssl": 'if [[ $1 == cms ]]; then cat > "$RUNNER_TEMP/evidence.cms"; fi',
        "docker": """
echo "$*" >> "$RUNNER_TEMP/commands"
case "$1" in
    create) echo example ;;
    cp) if [[ $2 == -a ]]; then cat >/dev/null; else echo sample; fi ;;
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
    output = tmp_path / "output"
    env = dict(os.environ, RUNNER_TEMP=str(tmp_path), PATH=f"{tools}:{os.environ['PATH']}",
               GITHUB_OUTPUT=str(output), MODE=mode, ENGINE="diting", IMAGE=image,
               RECIPIENT="test", EXIT_CODE=str(code))
    cmd = ["bash", str(ROOT / "scripts/webfetch-ci.sh")]
    assert subprocess.run(cmd, env=dict(env, IMAGE="example.org/webfetch:latest")).returncode != 0
    assert not (tmp_path / "commands").exists()
    assert subprocess.run(cmd, env=env).returncode == code
    calls = (tmp_path / "commands").read_text(encoding="utf-8").splitlines()
    assert calls[1].endswith(f"--network none {image} plan")
    assert calls[2].endswith(f"-e WEBSTONE_IMAGE_ID={image} {image} {mode} diting")
    assert "--cpus 2 --memory 4g --memory-swap 4g --shm-size 512m" in calls[2]
    assert calls[-1] == "rm -fv example"
    assert output.read_text(encoding="utf-8").strip() == "sealed=true"
    assert (tmp_path / "evidence.cms").stat().st_size > 0
