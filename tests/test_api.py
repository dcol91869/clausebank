import io

from conftest import NDA_INPUTS, H


def test_auth(api):
    assert api.get("/templates").status_code == 422
    assert api.get("/templates", headers={"X-API-Key": "nope"}).status_code == 401


def test_browse_form_and_generate_docx(api):
    templates = api.get("/templates", headers=H("user"), params={"tag": "nda"}).json()
    assert [t["key"] for t in templates] == ["mutual-nda"] and templates[0]["approved_version"] == 1
    form = api.get("/templates/mutual-nda/form", headers=H("user")).json()
    assert {f["name"] for f in form["fields"]} >= {"parties", "jurisdiction", "effective_date"}

    r = api.post(
        "/templates/mutual-nda/generate",
        headers=H("user"),
        json={"inputs": NDA_INPUTS, "format": "docx", "matter_ref": "M-2026-0042"},
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/vnd.openxmlformats")
    from docx import Document

    text = "\n".join(p.text for p in Document(io.BytesIO(r.content)).paragraphs)
    assert "Mutual Confidentiality Agreement" in text and "New South Wales" in text

    gen_id = int(r.headers["X-Generation-Id"])
    meta = api.get(f"/generations/{gen_id}", headers=H("user")).json()
    assert meta["template"] == "mutual-nda" and meta["matter_ref"] == "M-2026-0042"
    assert api.post(f"/generations/{gen_id}/reproduce", headers=H("user")).json()["identical"] is True
    assert api.get("/reports/usage", headers=H("user")).json()["documents"] == 1


def test_validation_errors_are_structured(api):
    r = api.post(
        "/templates/mutual-nda/generate",
        headers=H("user"),
        json={"inputs": {**NDA_INPUTS, "jurisdiction": "Mars"}, "format": "md"},
    )
    assert r.status_code == 422 and "jurisdiction" in r.json()["context"]["errors"]


def test_authoring_review_flow_over_http(api):
    created = api.post(
        "/clauses",
        headers=H("author"),
        json={
            "key": "limitation-of-liability",
            "title": "Limitation of liability",
            "body": "Each Party's liability is capped at {{ cap | aud }}.",
            "tags": ["commercial"],
        },
    )
    assert created.status_code == 201 and created.json()["versions"][0]["status"] == "draft"
    base = "/clauses/limitation-of-liability/versions/1"
    assert api.post(f"{base}/approve", headers=H("reviewer")).status_code == 409  # not submitted
    assert api.post(f"{base}/submit", headers=H("author")).json()["status"] == "in_review"
    assert api.post(f"{base}/approve", headers=H("user")).status_code == 403
    assert api.post(f"{base}/approve", headers=H("reviewer"), json={"note": "fine"}).json()["status"] == "approved"
    api.post(
        "/clauses/limitation-of-liability/versions",
        headers=H("author"),
        json={"body": "Each Party's aggregate liability is capped at {{ cap | aud }}.", "change_note": "aggregate"},
    )
    d = api.get("/clauses/limitation-of-liability/diff", headers=H("author"), params={"a": 1, "b": 2}).text
    assert "+Each Party's aggregate liability" in d
    assert api.get("/clauses/governing-law/impact", headers=H("author")).json()["used_by"]


def test_preview_draft_template(api):
    api.post("/templates/mutual-nda/versions", headers=H("author"), json={"change_note": "tweak"})
    api.put(
        "/templates/mutual-nda/versions/2",
        headers=H("author"),
        json={
            "body": api.get("/templates/mutual-nda", headers=H("author"))
            .json()["versions"][0]["body"]
            .replace("## Background", "## Recitals")
        },
    )
    r = api.post("/templates/mutual-nda/preview", headers=H("author"), json={"inputs": NDA_INPUTS, "version": 2})
    assert r.status_code == 200 and "## Recitals" in r.text
