"""Generate synthetic local receipts without browser installations or network access."""

import argparse
from pathlib import Path

from PIL import Image, ImageDraw

from harness.browser_engine.pipeline import POLICY, blood, plan, score
from harness.record_io import file_sha256, write_json


def example(root):
    methods = ["chromium", "sample"]
    root.mkdir(parents=True)
    write_json(
        root / "plan.json",
        dict(
            benchmark=blood.ID,
            synthetic=True,
            methods=methods,
            cpu="Synthetic CPU",
            host="Synthetic host",
            policy=POLICY,
            preflight=False,
            sources=blood.SOURCES,
            binaries={
                key: dict(name="Example " + str(i), version="0", sha256=str(i) * 64)
                for i, key in enumerate(methods)
            },
        ),
    )
    for smoke in [True, False]:
        directory = root / ("preflight" if smoke else "trials")
        directory.mkdir()
        for job in plan(blood, methods, smoke):
            m, task, r, key = job.payload
            n = methods.index(m) + 1
            path = directory / (key + ".bin")
            values = {field: n for field in blood.FIELDS[task]}
            if task == "crawl":
                count = 10 if smoke else 933
                path.write_text(
                    "".join(f"fetch url={blood.URL}/amiibo/{i}\n" for i in range(count))
                    + f"Crawler results urls={count}\n",
                    encoding="utf-8",
                )
            elif task == "automation":
                path.write_text(
                    f"total runs {2 if smoke else 100}\ntotal duration (ms) {n}\n", encoding="utf-8"
                )
            elif task == "size":
                path.write_text(str(n * 2**20), encoding="utf-8")
            else:
                path = path.with_suffix(".png")
                im = Image.new("RGB", (800, 600), "white")
                ImageDraw.Draw(im).text(
                    (20, 20), "Example browser fixture", fill="black", font_size=32
                )
                im.save(path)
            write_json(
                directory / (key + ".json"),
                dict(method=m, task=task, round=r, values=values, sha256=file_sha256(path)),
            )
    write_json(
        root / "inventory.json",
        {str(f.relative_to(root)): file_sha256(f) for f in root.rglob("*") if f.is_file()},
    )
    return score(root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    example(parser.parse_args().output)
