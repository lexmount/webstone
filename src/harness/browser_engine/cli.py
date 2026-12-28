"""Measure browser engine latency and resource use."""

import argparse
from pathlib import Path

from harness.adapters import TrackStages, stage_main
from harness.browser_engine.pipeline import BENCHMARKS, METHODS, run, score
from harness.results.export import export_stage


def run_main(argv):
    """Validate local fixtures and collect fresh browser trials."""
    p = argparse.ArgumentParser()
    p.add_argument("--benchmark", choices=BENCHMARKS.names(), required=True)
    p.add_argument("--methods", choices=sorted(METHODS), nargs="+", required=True)
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--preflight", action="store_true")
    run(**vars(p.parse_args(argv)))


def score_main(argv):
    """Check the full matrix and calculate medians."""
    p = argparse.ArgumentParser()
    p.add_argument("run", type=Path)
    print(score(p.parse_args(argv).run)["scores"])


def report_main(argv):
    """Render a saved comparison."""
    from harness.browser_engine.report import build

    p = argparse.ArgumentParser()
    p.add_argument("run", type=Path)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args(argv)
    build(args.run, args.output)


def check_main(argv):
    """Verify a report and all referenced evidence."""
    from harness.browser_engine.report import check

    p = argparse.ArgumentParser()
    p.add_argument("report", type=Path)
    print(check(p.parse_args(argv).report))


STAGES = TrackStages(
    run=run_main,
    score=score_main,
    report=report_main,
    check=check_main,
    export=export_stage("harness.browser_engine.export"),
)


def main(argv=None, *, prog="webstone browser-engine"):
    stage_main(STAGES, prog, __doc__, argv)
