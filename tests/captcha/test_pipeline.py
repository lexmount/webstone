"""User-facing boundaries: unlike outcomes, missing work and corrupted evidence."""

import json

import pytest
from bs4 import BeautifulSoup

from harness.captcha.example import example
from harness.captcha.pipeline import score, summarize
from harness.captcha.report import build, check
from harness.record_io import file_sha256, read_json, write_json


@pytest.fixture
def run(tmp_path):
    return example(tmp_path / "run")


def change_rows(run, change):
    path = run / "native/attempts.jsonl"
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
    change(rows)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_backend_acceptance_and_site_access_have_distinct_denominators(run):
    model = score(run)
    cells = summarize(model)
    assert [(c["provider"], c["type"], c["passed"], c["total"]) for c in cells] == [
        ("sample-a", "turnstile", 2, 2),
        ("sample-a", "perimeterx", 2, 2),
        ("sample-b", "turnstile", 0, 2),
        ("sample-b", "perimeterx", 0, 2),
    ]
    assert cells[2]["errors"] == 1  # setup failures stay in the denominator
    assert all(c["mean"] == 1.5 and c["p50"] == 1.5 and c["p95"] == 2 for c in cells)
    assert all(r["challenge"] == "unknown" for r in model["rows"])
    assert cells[0]["interval"][0] < 1  # 2/2 is not proof of universal reliability


@pytest.mark.parametrize(
    "mutate",
    [
        lambda rows: rows.pop(),
        lambda rows: rows.append(rows[0]),
        lambda rows: rows[0].update(status="page_passed"),
        lambda rows: rows[0].update(accepted_ms=None),
        lambda rows: rows[0].update(total_ms=float("nan")),
        lambda rows: rows[0].update(cleanup={"released": False}),
        lambda rows: rows[0].update(fixture_drift=True),
    ],
)
def test_invalid_or_incomplete_receipts_cannot_become_a_release(run, mutate):
    change_rows(run, mutate)
    with pytest.raises(ValueError):
        score(run)


def test_positive_observation_does_not_turn_other_attempts_into_avoidance(run):
    change_rows(run, lambda rows: rows[0].update(challenge_seen=True))
    rows = score(run)["rows"]
    assert rows[0]["challenge"] == "seen"
    assert all(r["challenge"] == "unknown" for r in rows[1:])


def test_fixture_source_and_preflight_must_remain_valid(run):
    (run / "native/source/fixture.txt").write_text("Changed", encoding="utf-8")
    with pytest.raises(ValueError, match="hash mismatch"):
        score(run)


def test_skipped_preflight_is_never_a_measurement(run):
    write_json(run / "native/preflight.json", {"skipped": True})
    with pytest.raises(ValueError, match="Skipped"):
        score(run)


def test_report_uses_same_saved_values_in_both_languages_and_has_working_links(run, tmp_path):
    report = build(run, tmp_path / "report")
    assert check(report)["identity"] is True
    for prefix in ("", "zh-"):
        soup = BeautifulSoup(
            (report / (prefix + "index.html")).read_text(encoding="utf-8"), "html.parser"
        )
        assert [c["data-sort"] for c in soup.select('td[data-metric="rate"]')] == [
            "1.0",
            "0.0",
            "1.0",
            "0.0",
        ]
        assert len(soup.select('td[data-metric="rate"] .comparison-winner')) == 2
    public = read_json(report / "results.json")
    assert all("error" not in row and "session_id" not in row for row in public["rows"])


@pytest.mark.parametrize("damage", ["highlight", "link", "summary", "attempt"])
def test_release_gate_rejects_plausible_publication_damage(run, tmp_path, damage):
    report = build(run, tmp_path / "report")
    page = report / ("attempts.html" if damage == "attempt" else "index.html")
    text = page.read_text(encoding="utf-8")
    if damage == "highlight":
        text = text.replace('class="comparison-winner"', 'class="lost"', 1)
    elif damage == "link":
        text = text.replace('href="datasets.html"', 'href="missing.html"', 1)
    elif damage == "attempt":
        soup = BeautifulSoup(text, "html.parser")
        soup.select("tr[data-attempt]")[-1].decompose()
        text = str(soup)
    else:
        text = text.replace('data-slot="core-comparison"', 'data-slot="summary"')
    page.write_text(text, encoding="utf-8")
    # Recompute bytes to exercise semantic checks independently of the integrity check.
    manifest = read_json(report / "report-manifest.json")
    manifest["files"][page.name] = file_sha256(page)
    write_json(report / "report-manifest.json", manifest)
    with pytest.raises(ValueError):
        check(report)


@pytest.mark.parametrize("damage", ["score", "input"])
def test_saved_scoring_cannot_silently_change_during_reporting(run, tmp_path, damage):
    if damage == "score":
        saved = read_json(run / "scored.json")
        saved["rows"][0]["success"] = False
        write_json(run / "scored.json", saved)
    else:
        change_rows(run, lambda rows: rows[0].update(total_ms=999))
    with pytest.raises(ValueError):
        build(run, tmp_path / "report")


def test_token_or_success_label_without_real_backend_receipt_is_rejected(run):
    change_rows(run, lambda rows: rows[0].update(verification={}))
    with pytest.raises(ValueError):
        score(run)


def test_export_never_presents_synthetic_data_as_a_provider_measurement(run):
    from harness.captcha.export import export

    with pytest.raises(ValueError, match="Synthetic"):
        export(run, benchmark="lexbench-captcha-services")


def test_export_keeps_unmeasured_services_null_and_errors_in_the_denominator(run):
    from harness.captcha.export import export
    from harness.captcha.pipeline import write_scored

    profile = read_json(run / "profile.json")
    profile.pop("synthetic")
    write_json(run / "profile.json", profile)
    (run / "scored.json").unlink()
    (run / "score-receipt.json").unlink()
    write_scored(run)
    exported = export(run, benchmark="lexbench-captcha-services")
    methods = exported["benchmarks"][0]["providers"]
    assert methods[0]["scores"]["turnstile"] == 100
    assert methods[1]["scores"]["turnstile"] == 0
    assert methods[1]["counts"]["turnstile"] == {"count": 0, "total": 2}
    assert methods[0]["scores"]["hcaptcha"] is None
    assert methods[0]["scores"]["costPer1000"] is None


@pytest.mark.parametrize("conflicting", [False, True])
def test_repeated_plan_entry_is_rejected_even_when_journal_is_complete(run, conflicting):
    plan = read_json(run / "native/plan.json")
    duplicate = dict(plan[0])
    if conflicting:
        duplicate["id"] = "different-id"
    plan.insert(0, duplicate)
    write_json(run / "native/plan.json", plan)
    with pytest.raises(ValueError, match="Plan"):
        score(run)


@pytest.mark.parametrize("deleted", [False, True])
def test_post_scoring_source_changes_block_reports_and_exports(run, tmp_path, deleted):
    from harness.captcha.pipeline import read_scored

    path = run / "native/source/fixture.txt"
    if deleted:
        path.unlink()
    else:
        path.write_text("Changed source", encoding="utf-8")
    with pytest.raises((ValueError, FileNotFoundError)):
        read_scored(run)


@pytest.mark.parametrize("missing", ["attempts.html", "results.json", "all"])
def test_manifest_cannot_drop_required_evidence_from_its_hash_inventory(run, tmp_path, missing):
    report = build(run, tmp_path / "report")
    manifest = read_json(report / "report-manifest.json")
    if missing == "all":
        manifest["files"] = {}
    else:
        manifest["files"].pop(missing)
    write_json(report / "report-manifest.json", manifest)
    with pytest.raises(ValueError, match="inventory"):
        check(report)
