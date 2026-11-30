"""Native URL documents retain original inputs and use source-bound JSON acceptance."""

import copy
import io
import zipfile
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from harness.document_text import document_view
from harness.web_extract import pipeline, queries, records
from harness.web_extract.cli import main

pytestmark = pytest.mark.usefixtures("stubbed_serial_collection")
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@pytest.mark.parametrize("content", [
    '<w:pict><v:shape><v:textbox><w:txbxContent>'
    '<w:p><w:r><w:t>North</w:t></w:r></w:p>'
    '<w:p><w:r><w:t>South</w:t></w:r></w:p>'
    '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Books</w:t></w:r></w:p></w:tc>'
    '<w:tc><w:p><w:r><w:t>3</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
    '</w:txbxContent></v:textbox></v:shape></w:pict>',
    '<w:sym w:font="Wingdings" w:char="F0FE"/>',
    '<w:sym w:font="Symbol" w:char="F061"/>',
])
def test_docx_unrepresented_rendering_rejects_views_and_preserves_supported_plain_text(content):
    from harness.document_text import extract_document_text

    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("word/document.xml", f'<w:document xmlns:w="{ns}" '
                        'xmlns:v="urn:schemas-microsoft-com:vml"><w:body><w:p><w:r>'
                        + content + '</w:r></w:p></w:body></w:document>')
    raw = output.getvalue()
    with pytest.raises(ValueError, match="txbxContent|sym"):
        document_view(raw, DOCX)
    if "txbxContent" in content:
        assert extract_document_text(raw)[0] == "North\nSouth\nBooks\n3"
    else:
        with pytest.raises(ValueError, match="sym"):
            extract_document_text(raw)


@pytest.mark.parametrize("kind", ["header", "footer"])
def test_docx_section_content_relationships_preserve_targets(kind):
    from lxml import html

    def view(targets):
        ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            body = "".join(f'<w:p><w:pPr><w:sectPr><w:{kind}Reference '
                           f'w:type="default" r:id="r{i}"/></w:sectPr></w:pPr>'
                           f'<w:r><w:t>Section {i}</w:t></w:r></w:p>' for i in (1, 2))
            archive.writestr("word/document.xml", f'<w:document xmlns:w="{ns}" '
                            f'xmlns:r="{rel}"><w:body>{body}</w:body></w:document>')
            relations = "".join(f'<Relationship Id="r{i}" Target="{target}.xml" '
                                f'Type="{rel}/{kind}"/>'
                                for i, target in enumerate(targets, 1))
            archive.writestr("word/_rels/document.xml.rels", '<Relationships '
                            'xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                            + relations + '</Relationships>')
            for target in ("North", "South"):
                tag = "hdr" if kind == "header" else "ftr"
                archive.writestr(f"word/{target}.xml", f'<w:{tag} xmlns:w="{ns}">'
                                f'<w:p><w:r><w:t>{target}</w:t></w:r></w:p></w:{tag}>')
        return document_view(output.getvalue(), DOCX)[0]

    original, swapped = view(("North", "South")), view(("South", "North"))
    assert original != swapped
    tree = html.fromstring(original)
    assert tree.xpath('//section[@data-part="word/document.xml"]//@data-part-target') == [
        "word/North.xml", "word/South.xml"]


@pytest.mark.parametrize("kind", ["footnote", "endnote"])
def test_docx_note_targets_preserve_statement_associations(kind):
    from lxml import html

    def document(ids):
        output = io.BytesIO()
        ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        body = "".join(
            f'<w:p><w:r><w:t>{statement}</w:t><w:{kind}Reference w:id="{target}"/>'
            '</w:r></w:p>' for statement, target in zip(("First", "Second"), ids, strict=True)
        )
        notes = "".join(
            f'<w:{kind} w:id="{target}"><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:{kind}>'
            for target, text in (("1", "North"), ("2", "South"))
        )
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("word/document.xml",
                            f'<w:document xmlns:w="{ns}"><w:body>{body}</w:body></w:document>')
            archive.writestr(f"word/{kind}s.xml", f'<w:{kind}s xmlns:w="{ns}">{notes}</w:{kind}s>')
            archive.writestr("word/_rels/document.xml.rels",
                            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                            f'<Relationship Id="notes" Target="{kind}s.xml" '
                            f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/{kind}s"/>'
                            '</Relationships>')
        return document_view(output.getvalue(), DOCX)[0]

    original, swapped = document(("1", "2")), document(("2", "1"))
    assert original != swapped
    tree = html.fromstring(original)
    links = tree.xpath('//section[@data-part="word/document.xml"]/p/a')
    assert [link.get("href") for link in links] == [f"#{kind}-1", f"#{kind}-2"]
    assert [link.getparent().text_content().strip() for link in links] == ["First", "Second"]
    assert [tree.get_element_by_id(link.get("href")[1:]).text_content().strip()
            for link in links] == ["North", "South"]


@pytest.mark.parametrize("kind,html_impostor", [
    (kind, impostor) for kind in ("pdf", "docx", "txt") for impostor in (False, True)
    if kind != "txt" or not impostor
])
@pytest.mark.parametrize("captured", [False, True])
def test_records_native_default_source_check_decodes_original_documents(
    tmp_path, monkeypatch, kind, captured, html_impostor
):
    raw, media_type = source_document(kind)
    if kind == "pdf":
        from pypdf import PdfReader, PdfWriter

        writer = PdfWriter()
        writer.append(PdfReader(io.BytesIO(raw)))
        for page in writer.pages:
            page.compress_content_streams()
        output = io.BytesIO()
        writer.write(output)
        raw = output.getvalue()
    invalid = b"<html><p>Harbor Lab completed 40 trials.</p></html>"
    source_raw = invalid if captured and html_impostor else raw
    source = tmp_path / ("source." + kind)
    source.write_bytes(source_raw)
    values = {"name": ["Harbor Lab"]}
    digest = pipeline.digest(source_raw)
    case = dict(id="native", url="https://source.example/study." + kind,
                domain="research", site="source", input=str(source), input_sha256=digest,
                source_media_type=media_type, values=values,
                schema={"type": "object", "properties": {
                    "name": {"type": "array", "items": {"type": "string"}}}},
                qualification={"input_sha256": digest,
                               "reference_sha256": pipeline.digest(
                                   pipeline.json_dumps(values, sort_keys=True).encode()),
                               "source_url": "https://source.example/study." + kind,
                               "observed_at": datetime.now(UTC).isoformat()})
    definition = dict(schema="source-qualified-extraction-cohort/1", id="native",
                      name="Native records",
                      repository="example/native", input_mode="live", cases=[case],
                      source_versions={"synthetic": "1" * 40},
                      selection={"purpose": "Native controls"},
                      source_license="Synthetic fixture only")
    if captured:
        definition["live_reference_policy"] = {"maximum_observation_age_seconds": 3600}
    path = tmp_path / "cohort.json"
    pipeline.save_json(path, definition)
    home = tmp_path / "home"
    records.prepare(home, path)
    monkeypatch.setattr("time.sleep", lambda _: None)
    monkeypatch.setattr("harness.http_client.request", lambda url, **kw: SimpleNamespace(
        status=403 if captured else 200, url=url,
        body=invalid if html_impostor else raw,
        headers={"content-type": "text/html" if html_impostor else media_type}))
    if html_impostor:
        with pytest.raises(ValueError):
            records.qualify_live(home, ["native"])
    else:
        assert records.qualify_live(home, ["native"])[0]["reference_values_verified"] == 1


def source_document(kind, *, pdf_lines=None):
    if kind == "txt":
        return b"Harbor Lab completed 40 trials.", "text/plain"
    if kind == "pdf":
        pdf_lines = pdf_lines or [b"Harbor Lab completed 40 trials."]
        stream = (
            b"BT /F1 12 Tf 72 720 Td "
            + b" 0 -14 Td ".join(b"(" + line + b") Tj" for line in pdf_lines)
            + b" ET"
        )
        objects = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        ]
        raw = b"%PDF-1.4\n"
        offsets = [0]
        for index, value in enumerate(objects, 1):
            offsets.append(len(raw))
            raw += f"{index} 0 obj\n".encode() + value + b"\nendobj\n"
        start = len(raw)
        raw += b"xref\n0 6\n0000000000 65535 f \n"
        raw += b"".join(f"{offset:010} 00000 n \n".encode() for offset in offsets[1:])
        raw += f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{start}\n%%EOF".encode()
        return raw, "application/pdf"
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr(
            "word/document.xml",
            """<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
        <w:p><w:r><w:t>Harbor Lab completed 40 trials.</w:t></w:r></w:p>
        <w:tbl><w:tr><w:tc><w:p><w:r><w:t>Books</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>1</w:t></w:r></w:p></w:tc></w:tr>
        <w:tr><w:tc><w:p><w:r><w:t>Pens</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>3</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
        </w:body></w:document>""",
        )
    return output.getvalue(), DOCX


def catalog(root, kind):
    raw, media_type = source_document(kind)
    view, extractor = document_view(raw, media_type)
    (root / ("source." + kind)).write_bytes(raw)
    q = dict(
        id="research",
        query="Report the organization and number of completed trials in the document.",
        schema={
            "type": "object",
            "properties": {"organization": {"type": "string"}, "trials": {"type": "integer"}},
            "required": ["organization", "trials"],
            "additionalProperties": False,
        },
        answer={"organization": "Harbor Lab", "trials": 40},
        selection={"region_id": "body", "rationale": "The document's study facts."},
        evidence={
            "leaves": [
                {"pointer": "/organization", "selector": ".", "raw_value": "Harbor Lab"},
                {"pointer": "/trials", "selector": ".", "raw_value": "40"},
            ],
            "negative_answers": [{"organization": "Harbor Lab", "trials": 4}],
        },
    )
    page = dict(
        id="document",
        url="https://source.example/study." + kind,
        content_kind="research_document",
        required_characteristics=["document_body"],
        source=dict(
            input="source." + kind,
            sha256=pipeline.digest(raw),
            media_type=media_type,
            view={"sha256": pipeline.digest(view), "extractor": extractor},
            annotation_status="verified",
            observed_at=datetime.now(UTC).isoformat(),
            method="independent native document capture",
        ),
        regions=[
            dict(
                id="body",
                primary=True,
                selector="//main[@id='document']",
                characteristics=["document_body"],
            )
        ],
        queries=[q],
    )
    data = dict(
        schema="web-extract-query-catalog/1",
        id="native-documents",
        name="Native document controls",
        repository="example/native-documents",
        source_versions={"synthetic": "1" * 40},
        source_license="Synthetic fixture only",
        input_mode="live",
        selection={"purpose": "native document behavior controls"},
        pages=[page],
    )
    path = root / "catalog.json"
    pipeline.save_json(path, data)
    return path, raw, media_type


@pytest.mark.parametrize("kind", ["pdf", "docx", "txt"])
@pytest.mark.parametrize("unit", ["query", "page"])
def test_native_document_public_pipeline_preserves_bytes_url_query_schema(
    tmp_path, monkeypatch, kind, unit
):
    source, raw, media_type = catalog(tmp_path, kind)
    home = tmp_path / "home"
    pipeline.prepare(home, benchmark="queries", source=source, unit=unit)
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    cid, reference = next(iter(truth.items()))
    assert (home / "dataset" / reference["input_path"]).read_bytes() == raw
    assert reference["input_path"].endswith("." + kind)
    assert not list((home / "dataset/html").glob("*.html"))
    monkeypatch.setattr(
        "harness.http_client.request",
        lambda url, **kw: SimpleNamespace(
            status=200, url=url, body=raw, headers={"content-type": media_type}
        ),
    )
    positive = queries.qualify_live(home, [cid])
    assert positive[0]["reference_values_verified"] == 2
    altered = raw.replace(b"40 trials", b"41 trials") if kind == "txt" else None
    if altered:
        monkeypatch.setattr(
            "harness.http_client.request",
            lambda url, **kw: SimpleNamespace(
                status=200, url=url, body=altered, headers={"content-type": media_type}
            ),
        )
        with pytest.raises(ValueError, match="no longer supported"):
            queries.qualify_live(home, [cid])
        monkeypatch.setattr(
            "harness.http_client.request",
            lambda url, **kw: SimpleNamespace(
                status=200, url=url, body=raw, headers={"content-type": media_type}
            ),
        )

    def request(method, html, source_url, fixture_url, **options):
        assert html == "" and source_url == reference["url"] == fixture_url
        assert "completed trials" in options["prompt"]
        result = {"organization": "Harbor Lab", "trials": 40}
        if unit == "page":
            result = {"research": result}
        return dict(
            state="response_received",
            http_status=200,
            elapsed_seconds=0.01,
            response={"result": result},
            request={"url": fixture_url, "schema": options["schema"], "prompt": options["prompt"]},
        )

    pipeline.METHODS.register(
        "native-document-control",
        pipeline.ExtractMethod(
            name="native-document-control",
            keys=(),
            input="url",
            request=request,
            project=lambda payload, preserve: payload["result"],
            custom_schema=True,
            task_prompt_location="prompt",
        ),
    )
    try:
        monkeypatch.setattr(pipeline, "load_runtime_env", lambda: None)
        initial = tmp_path / "initial.json"
        assessment = tmp_path / "assessment.json"
        plan = tmp_path / "plan.json"
        main(
            [
                "--home",
                str(home),
                "plan",
                "--methods",
                "native-document-control",
                "--output",
                str(initial),
            ]
        )
        main(
            [
                "--home",
                str(home),
                "preflight",
                "--profile",
                str(initial),
                "--method",
                "native-document-control",
                "--run-dir",
                str(tmp_path / "preflight"),
                "--assessment-output",
                str(assessment),
                "--sample-size",
                "1",
            ]
        )
        main(
            [
                "--home",
                str(home),
                "plan",
                "--methods",
                "native-document-control",
                "--output",
                str(plan),
                "--execution-assessment",
                str(assessment),
            ]
        )
        run = tmp_path / "run"
        main(
            [
                "--home",
                str(home),
                "run",
                "--profile",
                str(plan),
                "--method",
                "native-document-control",
                "--run-dir",
                str(run),
            ]
        )
        result = pipeline.read_json(run / "scores.json")
        assert result["scores"]["native-document-control"]["query_accuracy"]["accepted"] == 1
    finally:
        pipeline.METHODS._items.pop("native-document-control", None)


def test_native_reference_view_and_record_associations_are_verified(tmp_path):
    source, _, _ = catalog(tmp_path, "docx")
    data = pipeline.read_json(source)
    p = data["pages"][0]
    p["source"]["view"]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="view"):
        queries.qualify_page(p, tmp_path)
    data = pipeline.read_json(source)
    p = data["pages"][0]
    q = copy.deepcopy(p["queries"][0])
    q.update(
        id="items",
        query="List each table row as item and count in source order.",
        schema={
            "type": "object",
            "properties": {
                "rows": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"item": {"type": "string"}, "count": {"type": "integer"}},
                        "required": ["item", "count"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["rows"],
            "additionalProperties": False,
        },
        answer={"rows": [{"item": "Books", "count": 1}, {"item": "Pens", "count": 3}]},
        evidence={
            "leaves": [
                {"pointer": f"/rows/{i}/{k}", "selector": f"./td[{j + 1}]", "raw_value": str(v)}
                for i, row in enumerate(
                    [{"item": "Books", "count": 1}, {"item": "Pens", "count": 3}]
                )
                for j, (k, v) in enumerate(row.items())
            ],
            "record_regions": {
                f"/rows/{i}": {"target_index": 0, "selector": f".//table/tr[{i + 1}]"}
                for i in range(2)
            },
            "negative_answers": [{"rows": []}],
        },
    )
    p["queries"] = [q]
    queries.qualify_page(p, tmp_path)
    q["answer"]["rows"][0]["count"] = 3
    q["evidence"]["leaves"][1]["raw_value"] = "3"
    with pytest.raises(ValueError, match="evidence"):
        queries.qualify_page(p, tmp_path)


@pytest.mark.parametrize("kind", ["pdf", "docx", "txt"])
def test_native_documents_reject_unsupported_gold_and_html_snapshot_routes(tmp_path, kind):
    source, _, _ = catalog(tmp_path, kind)
    data = pipeline.read_json(source)
    page = data["pages"][0]
    page["queries"][0]["answer"]["trials"] = 41
    page["queries"][0]["evidence"]["leaves"][1]["raw_value"] = "41"
    with pytest.raises(ValueError, match="evidence"):
        queries.qualify_page(page, tmp_path)
    data = pipeline.read_json(source)
    data["input_mode"] = "snapshot"
    pipeline.save_json(source, data)
    with pytest.raises(ValueError, match="original live URLs"):
        pipeline.prepare(tmp_path / "snapshot", benchmark="queries", source=source)


def test_native_plain_text_uses_declared_encoding_and_literal_text(tmp_path, monkeypatch):
    source, _, _ = catalog(tmp_path, "txt")
    data = pipeline.read_json(source)
    page = data["pages"][0]
    raw = (
        b"Harbor Lab completed 40 trials. caf\xe9 <script>literal source text</script>"
        b'<title>Just a moment...</title><form id="challenge-form"></form>'
    )
    (tmp_path / "source.txt").write_bytes(raw)
    view, extractor = document_view(raw, "text/plain", encoding="iso-8859-1")
    assert b"&lt;script&gt;literal source text&lt;/script&gt;" in view
    page["source"].update(
        encoding="iso-8859-1",
        sha256=pipeline.digest(raw),
        view={"sha256": pipeline.digest(view), "extractor": extractor},
    )
    pipeline.save_json(source, data)
    home = tmp_path / "home"
    pipeline.prepare(home, benchmark="queries", source=source)
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    monkeypatch.setattr(
        "harness.http_client.request",
        lambda url, **kw: SimpleNamespace(
            status=200, url=url, body=raw, headers={"content-type": "text/plain"}
        ),
    )
    assert queries.qualify_live(home, list(truth))[0]["reference_values_verified"] == 2
    page["source"]["view"]["extractor"] = "unbound-extractor"
    with pytest.raises(ValueError, match="extractor"):
        queries.qualify_page(page, tmp_path)


def test_native_plain_text_keeps_independent_paragraph_evidence_scopes(tmp_path):
    from lxml import html

    raw = b"Organization: Harbor Lab\nTrials: 40\r\n\r\nOrganization: Other Lab\nTrials: 4"
    view, _ = document_view(raw, "text/plain")
    tree = html.fromstring(view)
    assert tree.xpath("//main/p/@data-block") == ["1", "2"]
    assert tree.xpath("string(//p[@data-block='1'])") == "Organization: Harbor Lab\nTrials: 40"
    assert tree.xpath("string(//p[@data-block='2'])") == "Organization: Other Lab\nTrials: 4"


def test_native_pdf_preserves_independent_line_evidence_scopes():
    from lxml import html

    raw, media_type = source_document("pdf", pdf_lines=[b"Books 1", b"Pens 3"])
    view, _ = document_view(raw, media_type)
    tree = html.fromstring(view)
    assert tree.xpath("//section/@data-page") == ["1"]
    assert tree.xpath("//section/p/@data-line") == ["1", "2"]
    assert tree.xpath("//section/p/text()") == ["Books 1", "Pens 3"]


@pytest.mark.parametrize("span", [1, 2])
def test_docx_reference_view_keeps_horizontal_and_vertical_merged_cell_geometry(span):
    from lxml import html

    def cell(text, properties=""):
        return f"<w:tc><w:tcPr>{properties}</w:tcPr><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:tc>"

    horizontal = f'<w:gridSpan w:val="{span}"/>'
    first = cell("Shared category", horizontal + '<w:vMerge w:val="restart"/>')
    continuation = cell("", horizontal + "<w:vMerge/>")
    xml = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:tbl><w:tr>"
        + first
        + cell("First", "")
        + "</w:tr><w:tr>"
        + continuation
        + cell("Second", "")
        + "</w:tr></w:tbl></w:body></w:document>"
    )
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("word/document.xml", xml)
    view, _ = document_view(output.getvalue(), DOCX)
    tree = html.fromstring(view)
    origin = tree.xpath("//table/tr[1]/td[1]")[0]
    assert int(origin.get("colspan", "1")) == span
    assert origin.get("rowspan") == "2"
    assert tree.xpath("//table/tr[1]/td[2]/p/text()") == ["First\n"]
    assert tree.xpath("//table/tr[2]/td/p/text()") == ["Second\n"]


@pytest.mark.parametrize(
    "row_properties,cell_properties",
    [
        ("", "<w:vMerge/>"),
        ("", '<w:gridSpan w:val="0"/>'),
        ("", '<w:hMerge w:val="restart"/>'),
        ('<w:gridBefore w:val="1"/>', ""),
    ],
)
def test_docx_reference_view_rejects_geometry_it_cannot_represent(row_properties, cell_properties):
    output = io.BytesIO()
    xml = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body><w:tbl><w:tr><w:trPr>{row_properties}</w:trPr>"
        f"<w:tc><w:tcPr>{cell_properties}</w:tcPr><w:p/></w:tc>"
        "</w:tr></w:tbl></w:body></w:document>"
    )
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("word/document.xml", xml)
    with pytest.raises(ValueError):
        document_view(output.getvalue(), DOCX)


@pytest.mark.parametrize("control", ["row", "cell"])
def test_docx_table_content_controls_preserve_rows_cells_and_nested_table_boundaries(control):
    from lxml import html

    def wrapped(value):
        return "<w:sdt><w:sdtPr/><w:sdtContent>" + value + "</w:sdtContent></w:sdt>"

    def cell(text):
        value = f"<w:tc><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:tc>"
        return wrapped(value) if control == "cell" else value

    rows = []
    for label, count in [("Books", "1"), ("Pens", "3")]:
        row = "<w:tr>" + cell(label) + cell(count) + "</w:tr>"
        rows.append(wrapped(row) if control == "row" else row)
    nested = "<w:tbl><w:tr>" + cell("Nested") + "</w:tr></w:tbl>"
    rows.append("<w:tr><w:tc>" + nested + "</w:tc></w:tr>")
    xml = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:tbl>" + "".join(rows) + "</w:tbl></w:body></w:document>"
    )
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("word/document.xml", xml)
    view, _ = document_view(output.getvalue(), DOCX)
    tree = html.fromstring(view)
    table = tree.xpath("//main/section/table")[0]
    assert len(table.xpath("./tr")) == 3
    assert table.xpath("./tr[1]/td/p/text()") == ["Books\n", "1\n"]
    assert table.xpath("./tr[2]/td/p/text()") == ["Pens\n", "3\n"]
    assert table.xpath("./tr[3]/td/table/tr/td/p/text()") == ["Nested\n"]


def test_docx_explicit_breaks_and_nonbreaking_hyphens_survive_both_extraction_paths():
    from lxml import html

    from harness.document_text import extract_document_text

    output = io.BytesIO()
    xml = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>first</w:t><w:cr/><w:t>second</w:t>"
        "<w:noBreakHyphen/><w:t>third</w:t></w:r></w:p></w:body></w:document>"
    )
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("word/document.xml", xml)
    raw = output.getvalue()
    assert extract_document_text(raw)[0] == "first second\u2011third"
    view, _ = document_view(raw, DOCX)
    assert html.fromstring(view).xpath("string(//main/section/p)") == "first second\u2011third\n"


@pytest.mark.parametrize("location", ["body", "paragraph", "row", "cell"])
def test_docx_mutually_exclusive_representations_cannot_supply_combined_evidence(location):
    from harness.document_text import extract_document_text

    def paragraph(value):
        return "<w:p><w:r><w:t>" + value + "</w:t></w:r></w:p>"

    choice, fallback = paragraph("Choice only"), paragraph("Fallback only")
    if location == "paragraph":
        choice, fallback = (
            "<w:r><w:t>Choice only</w:t></w:r>",
            "<w:r><w:t>Fallback only</w:t></w:r>",
        )
    elif location == "row":
        choice, fallback = (
            "<w:tr><w:tc>" + choice + "</w:tc></w:tr>",
            "<w:tr><w:tc>" + fallback + "</w:tc></w:tr>",
        )
    elif location == "cell":
        choice, fallback = "<w:tc>" + choice + "</w:tc>", "<w:tc>" + fallback + "</w:tc>"
    alternate = (
        '<mc:AlternateContent><mc:Choice Requires="w14">'
        + choice
        + "</mc:Choice><mc:Fallback>"
        + fallback
        + "</mc:Fallback></mc:AlternateContent>"
    )
    body = (
        alternate
        if location == "body"
        else "<w:p>" + alternate + "</w:p>"
        if location == "paragraph"
        else "<w:tbl>" + alternate + "</w:tbl>"
        if location == "row"
        else "<w:tbl><w:tr>" + alternate + "</w:tr></w:tbl>"
    )
    xml = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
        'xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml"><w:body>'
        + body
        + "</w:body></w:document>"
    )
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("word/document.xml", xml)
    raw = output.getvalue()
    with pytest.raises(ValueError, match="AlternateContent"):
        document_view(raw, DOCX)
    with pytest.raises(ValueError, match="AlternateContent"):
        extract_document_text(raw)


@pytest.mark.parametrize("kind", ["pdf", "docx", "txt"])
def test_native_url_html_access_gates_remain_unavailable_instead_of_reference_drift(
    tmp_path, monkeypatch, kind
):
    from harness.web_extract.records import LiveSourceAccessError

    source, _, _ = catalog(tmp_path, kind)
    home = tmp_path / "home"
    pipeline.prepare(home, benchmark="queries", source=source)
    truth = pipeline.read_json(home / "dataset/dataset/ground-truth.json")
    gate = (
        b"<html><head><title>Just a moment...</title></head><body>"
        b'<form id="challenge-form"></form></body></html>'
    )
    monkeypatch.setattr(
        "harness.http_client.request",
        lambda url, **kw: SimpleNamespace(
            status=200, url=url, body=gate, headers={"content-type": "text/html"}
        ),
    )
    with pytest.raises(LiveSourceAccessError) as error:
        queries.qualify_live(home, list(truth))
    assert error.value.validity == "unresolved"
    assert error.value.source_attempts[-1]["access_interstitial"] is True


@pytest.mark.parametrize("revision", ["del", "ins", "cellDel", "cellIns", "moveFrom", "trPrChange"])
def test_docx_unresolved_revisions_cannot_supply_current_reference_values(revision):
    from harness.document_text import extract_document_text

    paragraph = '<w:p><w:r><w:t>Obsolete 100</w:t></w:r></w:p>'
    if revision in {"del", "ins", "trPrChange"}:
        changed = ('<w:tr><w:trPr><w:' + revision + '/></w:trPr><w:tc>'
                   + paragraph + '</w:tc></w:tr>')
    elif revision in {"cellDel", "cellIns"}:
        changed = ('<w:tr><w:tc><w:tcPr><w:' + revision + '/></w:tcPr>'
                   + paragraph + '</w:tc></w:tr>')
    else:
        changed = '<w:tr><w:tc><w:moveFrom>' + paragraph + '</w:moveFrom></w:tc></w:tr>'
    retained = '<w:tr><w:tc><w:p><w:r><w:t>Current 200</w:t></w:r></w:p></w:tc></w:tr>'
    xml = ('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           '<w:body><w:tbl>' + changed + retained + '</w:tbl></w:body></w:document>')
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("word/document.xml", xml)
    raw = output.getvalue()
    with pytest.raises(ValueError, match="tracked revision"):
        document_view(raw, DOCX)
    with pytest.raises(ValueError, match="tracked revision"):
        extract_document_text(raw)


@pytest.mark.parametrize("kind", ["orphan_header", "alt_chunk", "strict"])
def test_docx_reference_parts_follow_document_relationships_and_explicit_support(kind):
    from harness.document_text import extract_document_text

    ns = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    if kind == 'strict':
        ns = 'http://purl.oclc.org/ooxml/wordprocessingml/main'
    body = '<w:p><w:r><w:t>Current 200</w:t></w:r></w:p>'
    if kind == 'alt_chunk':
        body += '<w:altChunk r:id="embedded"/>'
    if kind == 'orphan_header':
        body += '<w:sectPr><w:headerReference r:id="active"/></w:sectPr>'
    xml = ('<w:document xmlns:w="' + ns + '" '
           'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
           '<w:body>' + body + '</w:body></w:document>')
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("word/document.xml", xml)
        if kind == 'orphan_header':
            archive.writestr('word/header1.xml', '<w:hdr xmlns:w="' + ns
                             + '"><w:p><w:r><w:t>Obsolete 100</w:t></w:r></w:p></w:hdr>')
            archive.writestr('word/current-banner.xml', '<w:hdr xmlns:w="' + ns
                             + '"><w:p><w:r><w:t>Active 300</w:t></w:r></w:p></w:hdr>')
            archive.writestr('word/_rels/document.xml.rels',
                            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                            '<Relationship Id="active" Target="current-banner.xml" '
                            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header"/>'
                            '</Relationships>')
    raw = output.getvalue()
    if kind == 'orphan_header':
        text, _ = extract_document_text(raw)
        view, _ = document_view(raw, DOCX)
        assert 'Obsolete' not in text and 'Obsolete' not in view.decode()
        assert 'Active 300' in text and 'Active 300' in view.decode()
    else:
        with pytest.raises(ValueError, match='altChunk|namespace'):
            document_view(raw, DOCX)
        with pytest.raises(ValueError, match='altChunk|namespace'):
            extract_document_text(raw)


def test_docx_source_capture_preserves_tabs_and_in_paragraph_line_boundaries():
    from harness.document_text import extract_document_text

    output = io.BytesIO()
    xml = ('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           '<w:body><w:p><w:r><w:t>Left</w:t><w:tab/><w:t>Right</w:t>'
           '<w:br/><w:t>Second line</w:t><w:cr/><w:t>Third line</w:t>'
           '</w:r></w:p></w:body></w:document>')
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr('word/document.xml', xml)
    raw = output.getvalue()
    assert extract_document_text(raw, preserve_whitespace=True)[0] == (
        'Left\tRight\nSecond line\nThird line'
    )
    assert extract_document_text(raw)[0] == 'Left Right Second line Third line'



def native_view_control(identifier):
    from pathlib import Path

    registry = Path(__file__).resolve().parents[2] / (
        'src/harness/benchmarks/scoring-regressions.json')
    controls = pipeline.read_json(registry)['web_extract']['native-document-view-version']
    return next(control for control in controls if control['id'] == identifier)

def changed_native_document(kind, raw, *, metadata_only=False):
    if kind == 'txt':
        return raw + b'\n\nA newly added study contains additional findings.'
    if kind == 'pdf':
        if metadata_only:
            return raw + b'\n% Neutral container metadata comment\n'
        return source_document('pdf', pdf_lines=[
            b'Harbor Lab completed 40 trials.',
            b'A newly added study contains additional findings.'])[0]
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as original, zipfile.ZipFile(
        output, 'w', compression=zipfile.ZIP_DEFLATED
    ) as target:
        for name in original.namelist():
            data = original.read(name)
            if not metadata_only and name == 'word/document.xml':
                data = data.replace(b'</w:body>', b'<w:p><w:r><w:t>A newly added study contains '
                                    b'additional findings.</w:t></w:r></w:p></w:body>')
            target.writestr(name, data)
    return output.getvalue()


@pytest.mark.parametrize('kind', native_view_control(
    'native-view-rejects-source-additions')['formats'])
@pytest.mark.parametrize('unit', ['query', 'page'])
def test_live_native_view_rejects_new_content_while_every_old_answer_remains(
    tmp_path, monkeypatch, kind, unit
):
    source, raw, media_type = catalog(tmp_path, kind)
    home = tmp_path / 'home'
    queries.prepare(home, source, unit=unit)
    truth = pipeline.read_json(home / 'dataset/dataset/ground-truth.json')
    current = [raw]
    monkeypatch.setattr('harness.http_client.request', lambda url, **kw: SimpleNamespace(
        status=200, url=url, body=current[0], headers={'content-type': media_type}))
    assert len(queries.qualify_live(home, list(truth))) == len(truth)
    control = native_view_control('native-view-rejects-source-additions')
    assert not control['expected'] and control['mutation'] == 'append_content'
    current[0] = changed_native_document(kind, raw)
    assert b'Harbor Lab' in document_view(current[0], media_type)[0]
    assert b'40 trials' in document_view(current[0], media_type)[0]
    with pytest.raises(ValueError, match='no longer supported.*document view'):
        queries.qualify_live(home, list(truth))


@pytest.mark.parametrize('kind', native_view_control(
    'native-view-accepts-metadata-only-changes')['formats'])
@pytest.mark.parametrize('unit', ['query', 'page'])
def test_live_native_view_accepts_metadata_changes_with_identical_decoded_content(
    tmp_path, monkeypatch, kind, unit
):
    source, raw, media_type = catalog(tmp_path, kind)
    control = native_view_control('native-view-accepts-metadata-only-changes')
    assert control['expected'] and control['mutation'] == 'metadata_only'
    changed = changed_native_document(kind, raw, metadata_only=True)
    assert changed != raw and document_view(changed, media_type) == document_view(raw, media_type)
    home = tmp_path / 'home'
    queries.prepare(home, source, unit=unit)
    truth = pipeline.read_json(home / 'dataset/dataset/ground-truth.json')
    monkeypatch.setattr('harness.http_client.request', lambda url, **kw: SimpleNamespace(
        status=200, url=url, body=changed, headers={'content-type': media_type}))
    assert len(queries.qualify_live(home, list(truth))) == len(truth)


@pytest.mark.parametrize('unit', ['query', 'page'])
@pytest.mark.parametrize('kind', ['pdf', 'docx', 'txt'])
def test_native_live_qualification_rejects_an_unbound_legacy_view(
    tmp_path, monkeypatch, unit, kind
):
    source, _, _ = catalog(tmp_path, kind)
    home = tmp_path / 'home'
    queries.prepare(home, source, unit=unit)
    path = home / 'dataset/dataset/ground-truth.json'
    truth = pipeline.read_json(path)
    for reference in truth.values():
        del reference['task']['source_contract']['view']['sha256']
    pipeline.save_json(path, truth)
    monkeypatch.setattr('harness.http_client.request', lambda *a, **kw: pytest.fail(
        'An unbound reference reached source acquisition'))
    with pytest.raises(ValueError, match='document view.*prepare'):
        queries.qualify_live(home, list(truth))
