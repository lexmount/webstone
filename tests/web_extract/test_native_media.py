"""Original media URLs, bytes and stream associations survive public preparation.

The two tiny video fixtures contain a red 16x12 frame and silent 8 kHz mono audio.
They were generated with ffmpeg lavfi color/anullsrc, 5 fps, duration 0.4 seconds,
using libvpx/libvorbis for WebM and libx264/aac for MP4. No website data is included.
"""

import copy
import os
import shlex
import shutil
import struct
import subprocess
import zlib
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.document_text import document_view
from harness.web_extract import pipeline, queries


def png(width=16, height=12):
    def chunk(kind, data):
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress((b"\0" + b"\xff\0\0" * width) * height))
        + chunk(b"IEND", b"")
    )


def media(kind):
    if kind == "png":
        return png(), "image/png", "png", None
    path = Path(__file__).parents[1] / "fixtures/native-media" / ("red-mono." + kind)
    return (
        path.read_bytes(),
        "video/" + kind,
        ("vp8" if kind == "webm" else "h264"),
        ("vorbis" if kind == "webm" else "aac"),
    )


def decoder_controls():
    registry = Path(__file__).parents[2] / "src/harness/benchmarks/scoring-regressions.json"
    return [
        pytest.param(control, kind, id=control["id"] + "-" + kind)
        for control in pipeline.read_json(registry)["web_extract"]["native-document-view-version"]
        if control["mutation"] in {"equivalent_decoder", "changed_decoder_metadata"}
        for kind in control["formats"]
    ]


@pytest.mark.parametrize("control,kind", decoder_controls())
@pytest.mark.parametrize("unit", ["query", "page"])
def test_original_media_public_prepare_live_and_json_acceptance(
    tmp_path, monkeypatch, kind, unit, control
):
    executable = shutil.which("ffprobe")
    if not executable:
        pytest.skip("Native media qualification requires ffprobe")
    if os.name != "posix":
        pytest.skip("Equivalent decoder wrappers use a POSIX shell")
    wrappers = [tmp_path / name for name in ("decoder-a", "decoder-b")]
    for index, wrapper in enumerate(wrappers):
        command = f'exec {shlex.quote(executable)} "$@"'
        if index and control["mutation"] == "changed_decoder_metadata":
            command += ' | sed \'s/"width": 16/"width": 18/g\''
        wrapper.write_text(
            f"#!/bin/sh\n# Decoder build {index}\n{command}\n", encoding="utf-8"
        )
        wrapper.chmod(0o755)
    monkeypatch.setattr(shutil, "which", lambda _: str(wrappers[0]))
    raw, mime, video_codec, audio_codec = media(kind)
    view, extractor = document_view(raw, mime)
    (tmp_path / ("source." + kind)).write_bytes(raw)
    answer = {"width": 16, "height": 12, "video_codec": video_codec}
    video = ".//section[p[@data-field='codec_type']='video']"
    fields = {
        "width": video + "/p[@data-field='width']",
        "height": video + "/p[@data-field='height']",
        "video_codec": video + "/p[@data-field='codec_name']",
    }
    if audio_codec:
        answer.update(audio_codec=audio_codec, sample_rate=8000, channels=1)
        for key, source in [
            ("audio_codec", "codec_name"),
            ("sample_rate", "sample_rate"),
            ("channels", "channels"),
        ]:
            fields[key] = (
                ".//section[p[@data-field='codec_type']='audio']/p[@data-field='" + source + "']"
            )
    wrong = {**answer, "width": 12, "height": 16}
    question = {
        "id": "stream-specifications",
        "query": "Read the original file and report its video dimensions and codec, "
        "and its audio codec, sample rate and channels when present.",
        "schema": {
            "type": "object",
            "properties": {
                k: {"type": "integer" if isinstance(v, int) else "string"}
                for k, v in answer.items()
            },
            "required": list(answer),
            "additionalProperties": False,
        },
        "answer": answer,
        "selection": {"region_id": "media", "rationale": "The native file stream specifications."},
        "evidence": {
            "leaves": [
                {"pointer": "/" + k, "selector": fields[k], "raw_value": str(v)}
                for k, v in answer.items()
            ],
            "negative_answers": [wrong],
        },
    }
    page = {
        "id": "native-media",
        "url": "https://source.example/file." + kind,
        "content_kind": "native_media_metadata",
        "required_characteristics": ["file_metadata"],
        "source": {
            "input": "source." + kind,
            "sha256": pipeline.digest(raw),
            "media_type": mime,
            "view": {"sha256": pipeline.digest(view), "extractor": extractor},
            "annotation_status": "verified",
            "observed_at": datetime.now(UTC).isoformat(),
            "method": "Independent synthetic native-file capture",
        },
        "regions": [
            {
                "id": "media",
                "primary": True,
                "selector": "//main[@id='document']",
                "characteristics": ["file_metadata"],
            }
        ],
        "queries": [question],
    }
    catalog = {
        "schema": "web-extract-query-catalog/1",
        "id": "native-media-controls",
        "name": "Native media controls",
        "repository": "example/native-media",
        "source_versions": {"synthetic": "1" * 40},
        "source_license": "Synthetic fixtures",
        "input_mode": "live",
        "selection": {"purpose": "Native media public behavior"},
        "pages": [page],
    }
    source = tmp_path / "catalog.json"
    pipeline.save_json(source, catalog)
    home = tmp_path / "home"
    pipeline.prepare(home, benchmark="queries", source=source, unit=unit)
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    cid, ref = next(iter(truth.items()))
    assert (home / "dataset" / ref["input_path"]).read_bytes() == raw
    assert ref["input_path"].endswith("." + kind)
    assert ref["url"] == page["url"]
    assert not list((home / "dataset/html").glob("*.html"))
    monkeypatch.setattr(
        "harness.http_client.request",
        lambda url, **kw: SimpleNamespace(
            status=200, url=url, body=raw, headers={"content-type": mime}
        ),
    )
    monkeypatch.setattr(shutil, "which", lambda _: str(wrappers[1]))
    accepted = True
    try:
        queries.qualify_live(home, [cid])
    except ValueError:
        accepted = False
    assert accepted is control["expected"]
    monkeypatch.setattr(shutil, "which", lambda _: str(wrappers[0]))
    assert queries.qualify_live(home, [cid])[0]["reference_values_verified"] == len(answer)
    prediction = answer if unit == "query" else {question["id"]: answer}
    assert queries.score(truth, {cid: prediction})["query_accuracy"]["accepted"] == 1
    negative = wrong if unit == "query" else {question["id"]: wrong}
    assert queries.score(truth, {cid: negative})["query_accuracy"]["accepted"] == 0
    altered = png(width=18) if kind == "png" else b"<html>access denied</html>"
    monkeypatch.setattr(
        "harness.http_client.request",
        lambda url, **kw: SimpleNamespace(
            status=200, url=url, body=altered, headers={"content-type": mime}
        ),
    )
    with pytest.raises(ValueError):
        queries.qualify_live(home, [cid])
    changed = copy.deepcopy(catalog)
    changed["pages"][0]["source"]["view"]["extractor"] += "-changed"
    pipeline.save_json(tmp_path / "changed.json", changed)
    with pytest.raises(ValueError, match="qualified extractor or hash"):
        pipeline.prepare(
            tmp_path / "changed", benchmark="queries", source=tmp_path / "changed.json", unit=unit
        )


def test_media_decoder_missing_fails_before_qualification(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda _: None)
    with pytest.raises(ValueError, match="requires ffprobe"):
        document_view(png(), "image/png")


@pytest.mark.parametrize("kind", ["png", "webm", "mp4"])
def test_media_access_gate_is_not_native_content(kind):
    with pytest.raises(ValueError, match="declared media type"):
        document_view(b"<html>Checking your browser</html>", media(kind)[1])


def test_media_decoder_timeout_is_a_qualification_failure(monkeypatch):
    if not shutil.which("ffprobe"):
        pytest.skip("Native media qualification requires ffprobe")

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(ValueError, match="metadata decoding failed"):
        document_view(png(), "image/png")
