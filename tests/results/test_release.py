"""Release controls use isolated synthetic repositories, never real software tags."""

import os
import runpy
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_pypi_dependencies_keep_the_frozen_evaluator_out_of_public_url_metadata():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    dependencies = project["project"]["dependencies"] + [
        item for extra in project["project"]["optional-dependencies"].values() for item in extra
    ]
    assert not any(" @ " in item for item in dependencies)
    source = project["tool"]["uv"]["sources"]["webarena-verified"]
    evaluator = next(item for item in lock["package"] if item["name"] == "webarena-verified")
    assert evaluator["version"] == "1.2.3.post1.dev16"
    assert evaluator["source"]["git"] == f"{source['git']}?rev={source['rev']}#{source['rev']}"
    assert f"webarena-verified=={evaluator['version']}" in dependencies


def test_release_requires_matching_metadata_and_exact_tag(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, stderr=subprocess.DEVNULL)

    git("init")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.com")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "webstone"\nversion = "0.7.0"\n', encoding="utf-8"
    )
    (tmp_path / "uv.lock").write_text(
        '[[package]]\nname = "webstone"\nversion = "0.7.0"\n', encoding="utf-8"
    )
    git("add", ".")
    git("commit", "-m", "Synthetic fixture")
    git("tag", "v0.7.0")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RELEASE_TAG", "v0.7.0")
    from lexbench_webfetch import versions

    scorer = {"version": "0.7.0", "status": "released", "scoring_source_sha256": "fixture-hash"}
    monkeypatch.setattr(versions, "installed_version", lambda: scorer)
    check = runpy.run_path(str(ROOT / "scripts/check_pypi_release.py"))["main"]
    check()
    scorer.update(version="0.7.0+unreleased", status="unreleased")
    with pytest.raises(SystemExit, match="fixture-hash"):
        check()
    scorer.update(version="0.7.0", status="released")
    monkeypatch.setenv("RELEASE_TAG", "v0.8.0")
    with pytest.raises(SystemExit, match="must agree"):
        check()
    monkeypatch.setenv("RELEASE_TAG", "v0.7.0")
    (tmp_path / "unreleased.txt").write_text("Synthetic later change", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "Later fixture")
    with pytest.raises(SystemExit, match="exact tagged commit"):
        check()


def test_tag_publishing_keeps_exact_tag_ci_and_protected_oidc_boundary():
    import yaml

    workflow = yaml.load((ROOT / '.github/workflows/publish-pypi.yml').read_text(encoding="utf-8"),
                         Loader=yaml.BaseLoader)
    assert workflow['on'] == {'push': {'tags': ['v*']}}
    assert workflow['permissions'] == {'contents': 'read'}
    build = workflow['jobs']['build']
    steps = build['steps']
    checkout = next(step for step in steps if step.get('uses', '').startswith('actions/checkout@'))
    assert checkout['with']['ref'] == '${{ github.ref_name }}'
    gate = next(step for step in steps if step.get('name', '').startswith('Require successful'))
    assert '"branch=$GITHUB_REF_NAME"' in gate['run'] and '"head_sha=$sha"' in gate['run']
    assert 'gh run watch' in gate['run'] and '--exit-status' in gate['run']
    assert 0 < int(gate['timeout-minutes']) < int(build['timeout-minutes'])
    assert any(step.get('env', {}).get('RELEASE_TAG') == '${{ github.ref_name }}'
               and 'check_pypi_release.py' in step.get('run', '') for step in steps)
    publish = workflow['jobs']['publish']
    assert publish['needs'] == 'build'
    assert publish['environment']['name'] == 'pypi'
    assert publish['permissions'] == {'id-token': 'write'}
    assert publish['steps'][-1]['with']['attestations'] == 'true'


@pytest.mark.parametrize('outcome', ['success', 'failed-ci', 'missing-package'])
def test_publication_waits_for_its_tag_ci_and_stops_on_failure(tmp_path, outcome):
    import yaml
    workflow = yaml.load((ROOT / '.github/workflows/publish-pypi.yml').read_text(encoding='utf-8'),
                         Loader=yaml.BaseLoader)
    gate = next(s for s in workflow['jobs']['build']['steps']
                if s.get('name', '').startswith('Require successful'))
    log = tmp_path / 'calls'
    gh = tmp_path / 'gh'
    gh.write_text(f'#!{sys.executable}\n' + '''import json, os, pathlib, sys
args = sys.argv[1:]
log = pathlib.Path(os.environ['CALL_LOG'])
previous = log.read_text() if log.exists() else ''
with log.open('a') as f: f.write(json.dumps(args)+'\\n')
if 'watch' in args:
    assert args[:3] == ['run', 'watch', '42'] and '--exit-status' in args
    sys.exit(1 if os.environ['OUTCOME'] == 'failed-ci' else 0)
elif any('ci.yml/runs' in a for a in args):
    assert 'branch=v0.7.0' in args and 'head_sha='+'a'*40 in args
    assert 'event=push' in args
    print('42' if previous else '')
else:
    assert any('/42/jobs?filter=latest' in a for a in args)
    print('skipped' if os.environ['OUTCOME'] == 'missing-package' else 'success')
''', encoding='utf-8')
    gh.chmod(0o755)
    for name, body in [('git', 'echo ' + 'a'*40), ('sleep', 'exit 0')]:
        p = tmp_path / name
        p.write_text('#!/bin/sh\n' + body + '\n', encoding='utf-8')
        p.chmod(0o755)
    result = subprocess.run(['bash', '-e', '-c', gate['run']], text=True, capture_output=True,
        env={**os.environ, 'PATH':str(tmp_path)+os.pathsep+os.environ['PATH'],
             'CALL_LOG':str(log), 'OUTCOME':outcome, 'GITHUB_REPOSITORY':'o/r',
             'GITHUB_REF_NAME':'v0.7.0'})
    assert (result.returncode == 0) is (outcome == 'success'), result.stderr
    calls = log.read_text(encoding='utf-8').splitlines()
    assert len([x for x in calls if 'ci.yml/runs' in x]) == 2
