"""Public SDK/CLI controls use synthetic data and never call GitHub."""

import base64
import copy
import json
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from harness.results import GhTransport, GitHubTransport, ResultsClient, SubmissionError
from harness.results.cli import main
from harness.results.client import GitHubError, _PublicationRedirect

CATALOG = {
    "providerUrls": {"fixture": "https://example.com/method"},
    "benchmarks": [
        {
            "id": "fixture-results",
            "definitions": [
                {
                    "id": "fixture-v1",
                    "metrics": [{"id": "quality", "unit": "percent", "direction": "desc"}],
                }
            ],
        }
    ],
}
REPORT = {
    "release": {"kind": "results", "summary": "Publish synthetic evaluation results."},
    "datasetDifference": "Synthetic fixture with two cases; no measured provider calls.",
    "source": {"kind": "measurement", "url": "https://example.com/evidence"},
    "benchmarks": [
        {
            "id": "fixture-results",
            "definitionId": "fixture-v1",
            "taskCount": 2,
            "providers": [
                {
                    "id": "fixture",
                    "name": "Fixture",
                    "description": "Synthetic fixture",
                    "mode": "Fixture",
                    "scores": {"quality": 50},
                    "passed": 1,
                }
            ],
            "notes": [],
        }
    ],
}


def encoded(value):
    return {
        "type": "file",
        "encoding": "base64",
        "content": base64.b64encode(json.dumps(value).encode()).decode(),
    }


def test_preflight_rejects_private_evidence_and_project_credentials():
    from harness.results.client import preflight

    for host in ["localhost", "127.0.0.1", "192.168.0.1", "[::1]", "[fd00::1]", "reports.local"]:
        report = copy.deepcopy(REPORT)
        report["source"]["url"] = f"https://{host}/report"
        with pytest.raises(SubmissionError, match="public HTTPS"):
            preflight(report, CATALOG)
    with pytest.raises(SubmissionError, match="credential-like"):
        preflight(REPORT, CATALOG, {"fixture": "https://example.com/?token=ghp_" + "x" * 36})
    for prefix in ["\n", "\t", "token_"]:
        report = copy.deepcopy(REPORT)
        report["benchmarks"][0]["notes"] = [prefix + "ghp_" + "x" * 36]
        with pytest.raises(SubmissionError, match="credential-like"):
            preflight(report, CATALOG)
    for value in [
        ("ghp_" + "x" * 36,),
        ["-----BEGIN DSA PRIVATE KEY-----"],
        ["-----BEGIN ENCRYPTED PRIVATE KEY-----"],
    ]:
        report = copy.deepcopy(REPORT)
        report["benchmarks"][0]["notes"] = value
        with pytest.raises(SubmissionError, match="credential-like"):
            preflight(report, CATALOG)


class FakeGitHub:
    repository = "fixture-owner/fixture-site"
    fork = "fixture-user/fixture-site"

    def __init__(self):
        self.calls = []
        self.private = False
        self.catalog = copy.deepcopy(CATALOG)
        self.versions = ["v1"]
        self.refs = {}
        self.prs = []
        self.base = "a" * 40
        self.saved_report = None
        self.fork_exists = True
        self.fail_pr_once = False
        self.fork_pending = 0
        self.proposed_catalog = None
        self.original_catalog = copy.deepcopy(CATALOG)
        self.saved_catalog = None
        self.extra_changes = []

    def request(self, method, path, body=None):
        self.calls.append((method, path, copy.deepcopy(body)))
        parts = urlsplit(path)
        route, query = unquote(parts.path), parse_qs(parts.query)
        if method == "GET" and route == "/user":
            return {"login": "fixture-user"}
        upstream, fork = f"/repos/{self.repository}", f"/repos/{self.fork}"
        if route == upstream:
            return {"private": self.private, "default_branch": "main"}
        if method == "GET" and route == fork:
            if not self.fork_exists:
                raise GitHubError(404)
            return {"full_name": self.fork, "parent": {"full_name": self.repository}}
        if method == "POST" and route == upstream + "/forks":
            self.fork_exists = True
            return {"full_name": self.fork, "parent": {"full_name": self.repository}}
        prefix = fork if route.startswith(fork + "/") else upstream
        suffix = route[len(prefix) + 1 :]
        if method == "GET" and suffix == "git/ref/heads/main":
            return {"object": {"sha": self.base}}
        if method == "GET" and suffix.startswith("git/ref/heads/"):
            branch = suffix.removeprefix("git/ref/heads/")
            if branch not in self.refs:
                raise GitHubError(404)
            return {"object": {"sha": self.refs[branch]}}
        if method == "GET" and suffix.startswith("git/commits/"):
            if prefix == fork and self.fork_pending:
                self.fork_pending -= 1
                raise GitHubError(409)
            return {"tree": {"sha": "b" * 40}, "parents": [{"sha": "a" * 40}]}
        if method == "GET" and suffix == "contents/benchmarks/catalog.json":
            if prefix == fork and self.proposed_catalog is not None:
                return encoded(self.proposed_catalog)
            if prefix == fork and self.saved_catalog is not None:
                return encoded(self.saved_catalog)
            if query.get("ref") == ["a" * 40]:
                return encoded(self.original_catalog)
            return encoded(self.catalog)
        if method == "GET" and suffix == "contents/results/fixture-results":
            versions = self.versions
            if prefix == fork and self.saved_report:
                versions = [self.saved_report["version"]]
            return [{"name": f"fixture-results-{version}-report.json"} for version in versions]
        if method == "GET" and suffix.startswith("compare/"):
            changes = [
                {
                    "filename": "results/fixture-results/"
                    f"fixture-results-{self.saved_report['version']}-report.json",
                    "status": "added",
                }
            ]
            if self.saved_catalog != self.original_catalog:
                changes.append({"filename": "benchmarks/catalog.json", "status": "modified"})
            return {"merge_base_commit": {"sha": "a" * 40}, "files": changes + self.extra_changes}
        if method == "GET" and suffix.startswith("contents/results/fixture-results/"):
            if prefix == upstream and query.get("ref") == [self.base]:
                return encoded(REPORT)
            return encoded(self.saved_report)
        if method == "GET" and suffix == "pulls":
            if query.get("head"):
                return [
                    pr for pr in self.prs
                    if query["head"] == ["fixture-user:" + pr["head"]["ref"]]
                ]
            return self.prs
        if method == "POST" and suffix == "git/trees":
            self.saved_report = json.loads(body["tree"][0]["content"])
            self.saved_catalog = next(
                (
                    json.loads(item["content"])
                    for item in body["tree"]
                    if item["path"] == "benchmarks/catalog.json"
                ),
                copy.deepcopy(self.catalog),
            )
            return {"sha": "c" * 40}
        if method == "POST" and suffix == "git/commits":
            return {"sha": "d" * 40}
        if method == "POST" and suffix == "git/refs":
            self.refs[body["ref"].removeprefix("refs/heads/")] = body["sha"]
            return {}
        if method == "POST" and suffix == "pulls":
            if self.fail_pr_once:
                self.fail_pr_once = False
                raise GitHubError(503)
            pr = {
                "number": 7,
                "html_url": f"https://github.com/{self.repository}/pull/7",
                "state": "open",
                "merged": False,
                "base": {"sha": self.base, "ref": "main"},
                "head": {
                    "sha": "d" * 40,
                    "ref": body["head"].split(":", 1)[1],
                    "repo": {"full_name": self.fork, "owner": {"login": "fixture-user"}},
                },
            }
            self.prs = [pr]
            return pr
        if method == "GET" and suffix == "pulls/7":
            return self.prs[0]
        if method == "GET" and suffix == "pulls/7/files":
            return [
                {
                    "filename": "results/fixture-results/fixture-results-v1.1.0-report.json",
                    "status": "added",
                }
            ]
        if method == "GET" and suffix == "pulls/7/reviews":
            return []
        if method == "PATCH" and suffix.startswith("git/refs/heads/"):
            return {}
        raise AssertionError((method, path, body, query))


@pytest.fixture
def setup_client():
    api = FakeGitHub()
    return api, ResultsClient(api, repository=api.repository, website="https://example.com")


def test_new_protocol_can_change_coverage(setup_client):
    api, client = setup_client
    new = copy.deepcopy(REPORT)
    new["release"].update(kind="protocol", summary="Expand the fixture to three cases.")
    new["benchmarks"][0].update(taskCount=3)
    new["benchmarks"][0]["providers"][0]["scores"]["quality"] = 100 / 3
    new["datasetDifference"] = "New population of three cases, scored separately."
    assert client.submit(new)["version"] == "v2.0.0"


def test_partial_result_stops_before_writing(setup_client):
    api, client = setup_client
    partial = copy.deepcopy(REPORT)
    partial["benchmarks"][0].update(taskCount=1)
    partial["benchmarks"][0]["providers"][0]["scores"]["quality"] = 100
    with pytest.raises(SubmissionError, match="taskCount"):
        client.submit(partial)
    assert all(method == "GET" for method, _, _ in api.calls)


def test_submit_preserves_coverage_evidence_for_review(setup_client):
    api, client = setup_client
    report = copy.deepcopy(REPORT)
    report["datasetDifference"] = "Both v1 cases across two shifts, including one timeout."
    client.submit(report)
    body = api.calls[-1][2]["body"]
    assert "## Comparability" in body
    assert "Cases: 2" in body
    assert "first" in body and "best" in body
    assert report["datasetDifference"] in body
    assert report["source"]["url"] in body


def test_submit_uses_personal_fork_and_never_mutates_input_or_upstream_main(setup_client):
    api, client = setup_client
    source = copy.deepcopy(REPORT)
    result = client.submit(source)
    assert result["version"] == "v1.1.0"
    assert source == REPORT
    assert api.saved_report["id"] == "fixture-results-v1.1.0"
    assert api.saved_report["benchmarks"] == REPORT["benchmarks"]
    assert all(
        path.startswith(f"/repos/{api.fork}/") or path == f"/repos/{api.repository}/pulls"
        for method, path, _ in api.calls
        if method != "GET"
    )
    assert not any(method in {"PATCH", "PUT"} for method, _, _ in api.calls)


@pytest.mark.parametrize("field", ["source", "reportUrl"])
def test_report_permission_precedes_any_public_write(setup_client, field):
    api, client = setup_client
    report = copy.deepcopy(REPORT)
    if field == "source":
        report["source"]["kind"] = "report-page"
    else:
        report["benchmarks"][0]["reportUrl"] = "https://example.org/report"
    client.submit(report, dry_run=True)
    for request in (None, "  "):
        with pytest.raises(SubmissionError, match="public report request"):
            client.submit(report, public_report_request=request)
    assert all(method == "GET" for method, _, _ in api.calls)
    request = "The author asked to include the full report on Webstone."
    client.submit(report, public_report_request=request)
    body = api.calls[-1][2]["body"]
    decision = json.loads(body.split("Report review: ")[1])
    assert decision["id"] == "result/" + api.saved_report["id"]
    assert decision["action"] == "link"
    assert decision["publicRequest"] == request


def test_dry_run_and_duplicate_submission_do_not_create_extra_prs(setup_client):
    api, client = setup_client
    preview = client.submit(REPORT, dry_run=True)
    assert preview["files"] == ["results/fixture-results/fixture-results-v1.1.0-report.json"]
    assert all(method == "GET" for method, _, _ in api.calls)
    first = client.submit(REPORT)
    writes = sum(method != "GET" for method, _, _ in api.calls)
    reordered = json.loads(json.dumps(REPORT, sort_keys=True))
    second = client.submit(reordered)
    assert second["existing"] is True and second["url"] == first["url"]
    assert sum(method != "GET" for method, _, _ in api.calls) == writes


def test_custom_repository_does_not_verify_against_an_unrelated_website(setup_client):
    api, _ = setup_client
    client = ResultsClient(api, repository=api.repository)
    with pytest.raises(SubmissionError, match="Specify website"):
        client.status(7, verify_published=True)
    assert not api.calls


def test_retry_after_pr_creation_failure_reuses_the_existing_data_branch(setup_client):
    api, client = setup_client
    api.fork_exists, api.fail_pr_once = False, True
    with pytest.raises(GitHubError):
        client.submit(REPORT)
    api.versions, api.base = ["v1", "v1.1.0"], "e" * 40
    result = client.submit(REPORT)
    assert result["number"] == 7
    assert result["version"] == "v1.1.0"
    assert (
        sum(method == "POST" and path.endswith("/git/commits") for method, path, _ in api.calls)
        == 1
    )


def test_async_fork_readiness_has_bounded_retry_before_writes(setup_client, monkeypatch):
    api, client = setup_client
    api.fork_exists, api.fork_pending = False, 2
    monkeypatch.setattr("harness.results.client.time.sleep", lambda seconds: None)
    assert client.submit(REPORT)["number"] == 7
    api = FakeGitHub()
    client = ResultsClient(api, repository=api.repository)
    api.fork_pending = 10
    with pytest.raises(SubmissionError, match="Retry the same"):
        client.submit(REPORT)
    assert all(method == "GET" for method, _, _ in api.calls)


def test_retry_rejects_changed_catalog_links_and_unrelated_branch_edits(setup_client):
    api, client = setup_client
    api.fail_pr_once = True
    with pytest.raises(GitHubError):
        client.submit(REPORT)
    writes = sum(method != "GET" for method, _, _ in api.calls)
    api.proposed_catalog = copy.deepcopy(CATALOG)
    api.proposed_catalog["providerUrls"]["fixture"] = "https://example.com/changed"
    with pytest.raises(SubmissionError, match="changed links"):
        client.submit(REPORT)
    api.proposed_catalog = None
    api.extra_changes = [{"filename": "README.md", "status": "modified"}]
    with pytest.raises(SubmissionError, match="unrelated files"):
        client.submit(REPORT)
    assert sum(method != "GET" for method, _, _ in api.calls) == writes


def test_history_and_file_pagination_are_complete(setup_client):
    api, client = setup_client
    original = api.request

    def request(method, path, body=None):
        if "/reviews?" in path:
            page = int(parse_qs(urlsplit(path).query)["page"][0])
            return [{"user": {"login": "fixture"}, "state": "APPROVED"}] * (100 if page == 1 else 1)
        return original(method, path, body)

    api.request = request
    client.submit(REPORT)
    assert len(client.status(7)["reviews"]) == 101
    api.prs[0].update(merged=True, merge_commit_sha="f" * 40, changed_files=101)
    with pytest.raises(SubmissionError, match="incomplete file list"):
        client.status(7, verify_published=True)


def test_private_repository_and_invalid_public_payloads_fail_before_writes(setup_client):
    api, client = setup_client
    api.private = True
    with pytest.raises(SubmissionError, match="private"):
        client.submit(REPORT)
    assert all(method == "GET" for method, _, _ in api.calls)
    api.private = False
    for change in [
        lambda item: item.update(source=None),
        lambda item: item["benchmarks"][0].update(taskCount=True),
        lambda item: item["benchmarks"][0]["providers"][0]["scores"].update(quality=float("nan")),
        lambda item: item.update(benchmarks=[None]),
        lambda item: item["benchmarks"][0]["providers"][0]["scores"].update(quality=10**400),
    ]:
        data = copy.deepcopy(REPORT)
        change(data)
        with pytest.raises(SubmissionError):
            client.submit(data)


def test_incomplete_directory_and_normalized_size_fail_before_git_writes(setup_client):
    from harness.results.client import MAX_REPORT_BYTES, _json

    api, client = setup_client
    api.versions = list(range(1, 1001))
    with pytest.raises(SubmissionError, match="listing limit"):
        client.submit(REPORT)
    api.versions = [1]
    report = copy.deepcopy(REPORT)
    report["benchmarks"][0]["notes"] = [""]
    report["benchmarks"][0]["notes"][0] = "x" * (
        MAX_REPORT_BYTES - len(_json(report).encode("utf-8")) - 1
    )
    assert len(_json(report).encode("utf-8")) < MAX_REPORT_BYTES
    with pytest.raises(SubmissionError, match="versioned report exceeds"):
        client.submit(report)
    assert all(method == "GET" for method, _, _ in api.calls)


def test_new_provider_url_and_version_collision_rebase_preserve_measured_values(setup_client):
    api, client = setup_client
    source = copy.deepcopy(REPORT)
    source["benchmarks"][0]["providers"][0]["id"] = "new-fixture"
    client.submit(source, {"new-fixture": "https://example.com/new-fixture"})
    api.catalog["providerUrls"]["new-fixture"] = "https://example.com/new-fixture"
    api.versions, api.base = ["v1", "v1.1.0"], "e" * 40
    result = client.rebase(7)
    assert result["version"] == "v1.2.0"
    assert api.saved_report["benchmarks"] == source["benchmarks"]
    commits = [
        body
        for method, path, body in api.calls
        if method == "POST" and path.endswith("/git/commits")
    ]
    assert commits[-1]["parents"] == ["d" * 40, "e" * 40]
    update = [body for method, _, body in api.calls if method == "PATCH"][-1]
    assert update["force"] is False


def test_rebase_rejects_upstream_heads_and_unrelated_catalog_edits(setup_client):
    api, client = setup_client
    client.submit(REPORT)
    writes = sum(method != "GET" for method, _, _ in api.calls)
    api.prs[0]["head"]["repo"]["full_name"] = api.repository
    with pytest.raises(SubmissionError, match="own open"):
        client.rebase(7)
    api.prs[0]["head"]["repo"]["full_name"] = api.fork
    api.proposed_catalog = copy.deepcopy(api.catalog)
    api.proposed_catalog["benchmarks"][0]["definitions"][0]["metrics"][0]["unit"] = "ratio"
    with pytest.raises(SubmissionError, match="additive participant"):
        client.rebase(7)
    assert sum(method != "GET" for method, _, _ in api.calls) == writes


def test_catalog_uses_github_default_branch_without_assuming_main(setup_client):
    api, client = setup_client
    client.catalog()
    assert api.calls[-1][1].endswith("contents/benchmarks/catalog.json")


def test_rebase_rejects_incomplete_file_listing_before_writes(setup_client):
    api, client = setup_client
    client.submit(REPORT)
    api.prs[0]["changed_files"] = 101
    writes = sum(method != "GET" for method, _, _ in api.calls)
    with pytest.raises(SubmissionError, match="complete submission file list"):
        client.rebase(7)
    assert sum(method != "GET" for method, _, _ in api.calls) == writes


def test_sdk_normalizes_token_and_rejects_invalid_header_without_disclosure():
    import traceback

    assert GitHubTransport(" synthetic-token\n")._token == "synthetic-token"
    for token in ["synthetic-token\nInjected: value", "synthetic-token\x00", "synthetic-tokené"]:
        with pytest.raises(SubmissionError) as error:
            GitHubTransport(token)
        rendered = "".join(traceback.format_exception(error.type, error.value, error.tb))
        assert token not in rendered
        assert "invalid header characters" in str(error.value)


def test_sdk_response_read_timeout_is_a_controlled_error():
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit):
            raise TimeoutError("Timed out during response body")

    class Opener:
        def open(self, *args, **kwargs):
            return Response()

    transport = GitHubTransport("synthetic-token")
    transport._opener = Opener()
    with pytest.raises(SubmissionError, match="Unable to contact GitHub"):
        transport.request("GET", "/user")


def test_transport_errors_never_repeat_credentials_and_sdk_rejects_other_hosts(monkeypatch):
    class Failure:
        returncode, stdout, stderr = 1, "", "secret-fixture-value (HTTP 403)"

    monkeypatch.setattr("subprocess.run", lambda *args, **kwargs: Failure())
    with pytest.raises(SubmissionError) as error:
        GhTransport().request("GET", "/user")
    assert "secret-fixture-value" not in str(error.value)
    with pytest.raises(SubmissionError):
        GitHubTransport("synthetic-token").request("GET", "//example.com/user")


def test_publication_status_requires_exact_live_result_not_just_a_merge(setup_client, monkeypatch):
    api, client = setup_client
    client.submit(REPORT)
    api.prs[0].update(merged=True, merge_commit_sha="f" * 40)

    class PublicResponse:
        data = None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit):
            return json.dumps(self.data).encode()

    response = PublicResponse()
    response.data = api.saved_report

    def fetch(request, **kwargs):
        assert request.full_url.startswith("https://example.com/results/")
        return response

    monkeypatch.setattr("harness.results.client._publication_open", fetch)
    assert client.status(7, verify_published=True)["state"] == "published"
    response.data = {**api.saved_report, "datasetDifference": "A different result"}
    assert client.status(7, verify_published=True)["published"] is False

    def downgrade(request):
        return _PublicationRedirect().redirect_request(
            request, None, 302, "Found", {}, "http://example.com/result.json"
        )

    monkeypatch.setattr("harness.results.client._publication_open", downgrade)
    assert client.status(7, verify_published=True)["published"] is False


def test_cli_uses_shared_client_and_does_not_overwrite_templates(
    tmp_path, monkeypatch, capsys, setup_client
):
    api, client = setup_client
    monkeypatch.setattr("harness.results.cli.ResultsClient", lambda **kwargs: client)
    output = tmp_path / "template.json"
    report = tmp_path / "report.json"
    main(["template", "--benchmark", "fixture-results", "--output", str(output)])
    template = json.loads(output.read_text(encoding="utf-8"))
    assert template["benchmarks"][0]["taskCount"] is None
    assert template["benchmarks"][0]["providers"][0]["scores"] == {"quality": None}
    with pytest.raises(SystemExit) as error:
        main(["template", "--benchmark", "fixture-results", "--output", str(output)])
    assert error.value.code == 2
    report.write_text('{"score":' + "1" * 4301 + "}", encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        main(["validate", str(report)])
    assert error.value.code == 2
    report = tmp_path / "report.json"
    report.write_text("[" * 2000 + "]" * 2000, encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        main(["validate", str(report)])
    assert error.value.code == 2
    report = tmp_path / "report.json"
    report.write_text(json.dumps(REPORT), encoding="utf-8")
    main(["submit", str(report), "--dry-run"])
    assert '"dry_run": true' in capsys.readouterr().out
    assert all(method == "GET" for method, _, _ in api.calls)
    link = tmp_path / "link.json"
    link.symlink_to(report)
    with pytest.raises(SystemExit):
        main(["validate", str(link)])
    report.write_bytes(b"\xff")
    with pytest.raises(SystemExit) as error:
        main(["validate", str(report)])
    assert error.value.code == 2


def test_repository_identity_is_case_insensitive_for_submission_and_rebase(setup_client):
    api, _ = setup_client
    client = ResultsClient(api, "Fixture-Owner/Fixture-Site", website="https://example.com")
    assert client.submit(REPORT)["version"] == "v1.1.0"
    api.versions = ["v1", "v1.1.0"]
    assert client.rebase(7)["version"] == "v1.2.0"
    assert ResultsClient(api, "Lexmount/Webstone-Site").website == "https://webstone.lexmount.io"


def test_workflow_waits_for_its_own_live_measurement(tmp_path, monkeypatch, setup_client):
    from io import BytesIO

    from harness import workflow

    api, client = setup_client
    monkeypatch.setattr("harness.results.ResultsClient", lambda: client)
    output = tmp_path / "run"
    profile = tmp_path / "plan.json"
    profile.write_text(json.dumps({
        "schema": "webstone_workflow/1", "track": "web-search",
        "stages": [
            {"id": "run", "command": "run", "inputs": [], "outputs": ["calls"],
             "args": [], "timeout_seconds": 10},
            {"id": "export", "command": "export", "inputs": ["calls"],
             "outputs": ["result.json"], "timeout_seconds": 10,
             "args": ["{run}/calls", "--measurement-pr", "504", "--output", "{run}/result.json"]},
        ],
    }), encoding="utf-8")
    calls = []

    def run(argv, **kwargs):
        calls.append(argv[4])
        if argv[4] == "run":
            (output / "calls").mkdir()
        else:
            (output / "result.json").write_text(json.dumps(REPORT), encoding="utf-8")
        return 0

    monkeypatch.setattr(workflow, "run_command", run)
    assert workflow.execute(profile, output)["status"] == "complete"
    assert not api.calls
    assert workflow.execute(profile, output, submit_results=True)["status"] == "waiting_for_review"
    assert api.prs[0]["number"] == 7
    with pytest.raises(ValueError, match="--submit-results"):
        workflow.execute(profile, output)
    api.prs[0].update(merged=True, merge_commit_sha="f" * 40)
    live = {}
    monkeypatch.setattr("harness.results.client._publication_open",
                        lambda request: BytesIO(json.dumps(live).encode()))
    pending = workflow.execute(profile, output, submit_results=True)
    assert pending["status"] == "waiting_for_deployment"
    live.update(api.saved_report)
    state = workflow.execute(profile, output, submit_results=True)
    assert state["status"] == "complete" and state["submission"]["published"]
    assert calls == ["run", "export"]
    assert sum(method == "POST" and path.endswith("/pulls") for method, path, _ in api.calls) == 1
    api.saved_report["benchmarks"][0]["taskCount"] = 99
    with pytest.raises(SubmissionError, match="export"):
        workflow.execute(profile, output, submit_results=True)


@pytest.mark.parametrize("args", [
    ["--receipt", "share.json", "--output", "{run}/result.json"],
    ["--measurement-pr", "504", "--output", "{run}/other.json"],
    ["--measurement-pr", "0", "--output", "{run}/result.json"],
    ["--output", "{run}/result.json"],
])
def test_invalid_submission_stops_before_collection(tmp_path, monkeypatch, args):
    from harness import workflow

    profile = tmp_path / "plan.json"
    profile.write_text(json.dumps({
        "schema": "webstone_workflow/1", "track": "webfetch",
        "stages": [
            {"id": "collect", "command": "run", "args": [], "inputs": [],
             "outputs": ["calls"], "timeout_seconds": 10},
            {"id": "export", "command": "export", "inputs": ["calls"],
             "outputs": ["result.json"], "timeout_seconds": 10, "args": ["calls", *args]},
        ],
    }), encoding="utf-8")
    monkeypatch.setattr(workflow, "run_command", lambda *a, **kw: pytest.fail("provider called"))
    with pytest.raises(ValueError):
        workflow.execute(profile, tmp_path / "run", submit_results=True)


def test_workflow_cli_reports_pending_then_closed_without_resubmission(
    tmp_path, monkeypatch, capsys, setup_client,
):
    from harness.cli import main as webstone

    api, client = setup_client
    monkeypatch.setattr("harness.results.ResultsClient", lambda: client)
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps({
        "schema": "webstone_workflow/1", "track": "webfetch",
        "stages": [
            {"id": "collect", "command": "run", "inputs": [], "outputs": ["calls/results.jsonl"],
             "args": ["--delay", "0", "--max-failure-retries", "0", "--no-report",
                      "--output", "{run}/calls"], "timeout_seconds": 60},
            {"id": "export", "command": "export", "inputs": ["calls/results.jsonl"],
             "outputs": ["result.json"], "timeout_seconds": 60,
             "args": ["{run}/calls", "--measurement-pr", "123", "--output", "{run}/result.json"]},
        ],
    }), encoding="utf-8")
    from tests.results.test_export import CATALOG as export_catalog

    api.catalog = copy.deepcopy(export_catalog)
    api.catalog["providerUrls"]["fixture"] = "https://example.com/fixture"
    api.original_catalog = copy.deepcopy(api.catalog)
    original = api.request

    def route(method, path, body=None):
        if method == "GET" and "/contents/results/lexbench-webfetch?" in path:
            return []
        return original(method, path, body)

    api.request = route
    args = ["workflow", "--profile", str(profile), "--output", str(tmp_path / "run"),
            "--submit-results"]
    with pytest.raises(SystemExit) as pending:
        webstone(args)
    assert pending.value.code == 3
    assert json.loads(capsys.readouterr().out)["submission"]["number"] == 7
    assert api.saved_report["benchmarks"][0]["reportUrl"] is None
    api.prs[0]["state"] = "closed"
    with pytest.raises(SystemExit) as closed:
        webstone(args)
    assert closed.value.code == 2
    assert "closed without merge" in capsys.readouterr().err
