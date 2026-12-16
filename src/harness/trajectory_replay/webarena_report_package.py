#!/usr/bin/env python3
"""Validate and package the current trajectory-replay report for Yours."""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
from pathlib import Path

from harness.record_io import file_sha256
from harness.reporting.publication import package_archive
from harness.reporting.release_check import ReleaseRules, VisualReceipt
from harness.reporting.release_check import validate_release as gate
from harness.trajectory_replay.report_compaction import (
    check_compact_navigation,
    compact_report,
    validate_compact_report,
)
from harness.trajectory_replay.report_inputs import bound_dataset_path
from harness.trajectory_replay.webarena_report_check import check as check_report
from harness.trajectory_replay.webarena_report_publish import tree_sha256
from harness.trajectory_replay.webarena_report_visual import check as check_visual
from harness.trajectory_replay.webarena_report_visual import receipt_is_current
from harness.trajectory_replay.webarena_review import selected_review_path

PROFILE: Path | None = None
REVIEW = Path("research/trajectory-replay-failure-review.json")
ARCHIVE = Path("publish/trajectory-replay-artifact-site.zip")
ATTESTATION = Path("publish/trajectory-replay-artifact-site.attestation.json")
VISUAL_RECEIPT = Path("publish/trajectory-replay-visual-qa.json")
MAX_FILES = 2_000
MAX_ARCHIVE_BYTES = 300_000_000
MAX_EXPANDED_BYTES = 300_000_000


def validate_release(
    report: Path, visual_receipt: Path, *, profile_path: Path | None = None
) -> dict[str, int]:
    """Run the shared release gate with the replay report rules."""
    results = gate(report, ReleaseRules(
        identity=lambda root: check_report(root, profile_path=profile_path),
        visual=VisualReceipt(
            visual_receipt,
            is_current=lambda root, receipt: receipt_is_current(root, receipt),
            check=lambda root, receipt: check_visual(root, receipt),
        ),
    ))
    return results["identity"]


def package(
    report: Path,
    evidence: Path,
    output: Path,
    visual_receipt: Path,
    *,
    package_report: Path | None = None,
    profile_path: Path | None = None,
    review_path: Path | None = None,
    attestation_path: Path | None = None,
) -> dict:
    report_files = [path for path in report.rglob("*") if path.is_file()]
    if package_report is None and (
        len(report_files) > MAX_FILES
        or sum(path.stat().st_size for path in report_files) > MAX_EXPANDED_BYTES
    ):
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix="replay-package-", dir=output.parent
        ) as temporary:
            candidate = Path(temporary) / "report"
            compact_report(report, candidate, compressed_json=True)
            compact = output.with_name(output.stem + "-report-" + Path(temporary).name)
            candidate.rename(compact)
        try:
            return package(report, evidence, output, visual_receipt, package_report=compact,
                           profile_path=profile_path, review_path=review_path,
                           attestation_path=attestation_path)
        except BaseException:
            shutil.rmtree(compact)
            raise
    packaged = package_report or report
    profile_path = profile_path or PROFILE
    if profile_path is None:
        raise ValueError("Select an external report instance with --profile")
    attestation_path = attestation_path or ATTESTATION
    if not evidence.is_file():
        raise ValueError(f"missing replay evidence: {evidence}")
    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    review_path = selected_review_path(profile, review_path if profile.get(
        "independent_result_review_scope") == "none" else review_path or REVIEW)
    dataset_path = bound_dataset_path(profile)
    inputs = [report, evidence, profile_path, dataset_path]
    if review_path is not None:
        inputs.append(review_path)
    summary = {}

    def validate() -> None:
        expanded_bytes = sum(
            path.stat().st_size for path in packaged.rglob("*") if path.is_file()
        )
        if expanded_bytes > MAX_EXPANDED_BYTES:
            raise ValueError("publication package exceeds the expanded byte limit")
        summary.update(validate_release(report, visual_receipt, profile_path=profile_path))
        report_manifest = json.loads((report / "report-manifest.json").read_text(encoding="utf-8"))
        profile = json.loads(profile_path.read_text(encoding="utf-8"))
        dataset_path = bound_dataset_path(profile)
        if (profile.get("scoring") or {}).get("require_all_reference_validity") is True:
            from harness.trajectory_replay.webarena_report import require_all_reference_validity

            require_all_reference_validity(
                profile,
                json.loads(evidence.read_text(encoding="utf-8")),
                json.loads(dataset_path.read_text(encoding="utf-8")),
            )
        if (
            report_manifest.get("dataset_sha256") != file_sha256(dataset_path)
            or report_manifest.get("results_sha256") != file_sha256(evidence)
        ):
            raise ValueError(
                "report and publication inputs refer to different result or dataset bytes"
            )
        if report_manifest.get("diagnostic_closure_sha256"):
            raise ValueError("diagnostic-only appendices cannot enter the replay release")
        if packaged != report:
            compact = validate_compact_report(packaged, max_files=MAX_FILES, source=report)
            visual = json.loads(visual_receipt.read_text(encoding="utf-8"))
            check_compact_navigation(
                packaged,
                single_process="--single-process" in visual.get("browser_launch_args", []),
            )
            if compact["task_routes"] != report_manifest["task_count"] or compact[
                "result_routes"
            ] != report_manifest["logical_results"]:
                raise ValueError("compact publication routes differ from the validated report")

    def attest(archive: Path) -> dict:
        attestation = {
            "schema": "lex_webarena_replay_publication_attestation/1",
            "archive": str(output),
            "archive_sha256": file_sha256(archive),
            "archive_bytes": archive.stat().st_size,
            "expanded_bytes": sum(
                path.stat().st_size for path in packaged.rglob("*") if path.is_file()
            ),
            "report": str(report),
            "report_tree_sha256": tree_sha256(report),
            "packaged_report": str(packaged),
            "packaged_report_tree_sha256": tree_sha256(packaged),
            "file_count": sum(path.is_file() for path in packaged.rglob("*")),
            "profile_sha256": file_sha256(profile_path),
            "dataset_sha256": file_sha256(dataset_path),
            "review_sha256": file_sha256(review_path) if review_path is not None else None,
            "evidence": str(evidence),
            "evidence_sha256": file_sha256(evidence),
            **summary,
        }
        return attestation

    return package_archive(
        packaged, output, attestation_path, inputs=inputs, validate=validate, attest=attest,
        max_files=MAX_FILES, max_bytes=MAX_ARCHIVE_BYTES,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path, default=Path("reports/trajectory-replay"))
    parser.add_argument("--package-report", type=Path)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=ARCHIVE)
    parser.add_argument("--visual-receipt", type=Path, default=VISUAL_RECEIPT)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--attestation", type=Path, default=ATTESTATION)
    args = parser.parse_args()
    print(
        json.dumps(
            package(
                args.report,
                args.evidence,
                args.output,
                args.visual_receipt,
                package_report=args.package_report,
                profile_path=args.profile,
                review_path=args.review,
                attestation_path=args.attestation,
            ),
            ensure_ascii=False,
        )
    )
