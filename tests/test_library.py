import io
from decimal import Decimal

import pytest
from conftest import NDA_INPUTS, TODAY

from clausebank.models import Kind, Role, Status
from clausebank.services import library as lib
from clausebank.services import rendering
from clausebank.services.errors import Forbidden, InvalidInput, LibraryError


def test_filters():
    assert rendering.amount_words(Decimal("1")) == "one dollar"
    assert rendering.number_words(0) == "zero"
    assert rendering.number_words(2_000_300) == "two million, three hundred"
    assert rendering.join_and(["A", "B"]) == "A and B"


def test_sandbox_and_strict_undefined():
    with pytest.raises(InvalidInput, match="blocked"):
        rendering.render("{{ ''.__class__.__mro__ }}", {}, {})
    with pytest.raises(InvalidInput, match="undefined"):
        rendering.render("Hello {{ nmae }}", {"name": "x"}, {})
    with pytest.raises(InvalidInput, match="syntax"):
        rendering.analyse("{% if x %}unclosed")
    with pytest.raises(InvalidInput, match="literal"):
        rendering.analyse("{{ clause(key) }}")


def test_generate_nda_mutual_and_one_way(library_db, users):
    user = users[Role.USER]
    out = lib.generate(library_db, user, "mutual-nda", NDA_INPUTS, fmt="md", today=TODAY)
    md = out.markdown
    assert md.startswith("# Mutual Confidentiality Agreement")
    assert "Dated 7 December 2026" in md
    assert "**Harbourside Robotics Pty Ltd and Northshore Analytics Pty Ltd**" in md
    assert "(ABN 51 824 753 556)" in md
    assert "Each Party must keep" in md
    assert "three (3) years" in md
    assert "6. This agreement is governed by the laws of New South Wales" in md
    assert out.generation.clause_version_ids.keys() == {
        "parties",
        "confidentiality",
        "permitted-disclosures",
        "term",
        "governing-law",
    }

    one_way = lib.generate(
        library_db,
        user,
        "mutual-nda",
        {**NDA_INPUTS, "mutual": False, "return_on_request": False, "term_years": 1},
        fmt="md",
        today=TODAY,
    ).markdown
    assert one_way.startswith("# Confidentiality Agreement")
    assert "The Recipient must keep" in one_way and "(the **Recipient**)" in one_way
    assert "one (1) year from" in one_way and "return or destroy" not in one_way
    assert "5. This agreement is governed" in one_way


def test_engagement_letter_money_words_and_docx(library_db, users):
    out = lib.generate(
        library_db,
        users[Role.USER],
        "engagement-letter",
        {
            "client_name": "Opera House Events Pty Ltd",
            "matter_description": "Supply agreement dispute",
            "solicitor": "Sam Solicitor",
            "estimate": "15,000",
            "trust_deposit": "5000",
            "jurisdiction": "Victoria",
        },
        today=TODAY,
        matter_ref="M-2026-0007",
    )
    assert "$15,000.00 (fifteen thousand dollars)" in out.markdown
    assert "4. **Money on account.** Please pay $5,000.00" in out.markdown
    from docx import Document

    doc = Document(io.BytesIO(out.docx))
    assert doc.paragraphs[0].text == "Engagement letter" and doc.paragraphs[0].style.name == "Heading 1"
    assert "doc #" in doc.sections[0].footer.paragraphs[0].text


def test_input_validation(library_db, users):
    with pytest.raises(InvalidInput) as exc:
        lib.generate(
            library_db,
            users[Role.USER],
            "mutual-nda",
            {
                **NDA_INPUTS,
                "jurisdiction": "Tasmania",
                "effective_date": "7/12/2026",
                "colour": "red",
                "parties": [{"abn": "1"}],
            },
            fmt="md",
        )
    errors = exc.value.context["errors"]
    assert set(errors) == {"jurisdiction", "effective_date", "colour", "parties"}


def test_four_eyes_lifecycle_and_supersede(library_db, users):
    author, reviewer = users[Role.AUTHOR], users[Role.REVIEWER]
    clause = lib.get_asset(library_db, Kind.CLAUSE, "governing-law")
    v2 = lib.new_version(
        library_db,
        author,
        clause,
        body=clause.latest().body.replace("non-exclusive", "exclusive"),
        change_note="Exclusive jurisdiction",
    )
    with pytest.raises(LibraryError, match="open draft"):
        lib.new_version(library_db, author, clause)
    with pytest.raises(LibraryError, match="in review"):
        lib.approve(library_db, reviewer, v2)
    lib.submit(library_db, author, v2)
    with pytest.raises(Forbidden, match="only reviewers"):
        lib.approve(library_db, users[Role.USER], v2)
    lib.reject(library_db, reviewer, v2, "Keep non-exclusive for NSW clients")
    assert v2.status == Status.DRAFT
    d = lib.diff(clause, 1, 2)
    assert d.startswith("--- governing-law@v1") and "\n+This agreement" in d and "submits to the exclusive" in d
    lib.edit_draft(library_db, author, v2, body=clause.versions[0].body.replace("Australia.", "Australia. "))
    lib.submit(library_db, author, v2)
    lib.approve(library_db, reviewer, v2, "OK")
    assert [v.status for v in clause.versions] == [Status.SUPERSEDED, Status.APPROVED]
    with pytest.raises(LibraryError, match="only drafts"):
        lib.edit_draft(library_db, author, v2, body="tamper")


def test_author_cannot_approve_own_work(db, users):
    admin = users[Role.ADMIN]
    a = lib.create_asset(db, admin, Kind.CLAUSE, key="notices", title="Notices", body="Notices must be in writing.")
    lib.submit(db, admin, a.latest())
    with pytest.raises(Forbidden, match="four-eyes"):
        lib.approve(db, admin, a.latest())
    with pytest.raises(Forbidden):
        lib.create_asset(db, users[Role.USER], Kind.CLAUSE, key="x", title="x", body="x")


def test_template_validation_blocks_review(library_db, users):
    author = users[Role.AUTHOR]
    t = lib.create_asset(
        library_db,
        author,
        Kind.TEMPLATE,
        key="bad",
        title="Bad",
        body="{{ client }} {{ clause('governing-law') }} {{ clause('missing-clause') }}",
        variables_schema=[{"name": "client", "type": "text"}, {"name": "unused", "type": "text"}],
    )
    with pytest.raises(InvalidInput) as exc:
        lib.submit(library_db, author, t.latest())
    problems = exc.value.context["problems"]
    assert "references unknown clause 'missing-clause'" in problems
    assert "variable 'jurisdiction' is used but not declared" in problems  # used inside the clause
    assert "variable 'unused' is declared but never used" in problems
    with pytest.raises(LibraryError, match="approved"):
        lib.generate(library_db, users[Role.USER], "bad", {}, fmt="md")


def test_impact_reproduce_and_pinning(library_db, users):
    user, author, reviewer = users[Role.USER], users[Role.AUTHOR], users[Role.REVIEWER]
    assert {t["template"] for t in lib.impact(library_db, "governing-law")} == {"mutual-nda", "engagement-letter"}
    first = lib.generate(library_db, user, "mutual-nda", NDA_INPUTS, fmt="md", today=TODAY)

    clause = lib.get_asset(library_db, Kind.CLAUSE, "governing-law")
    v2 = lib.new_version(library_db, author, clause, body="Governed by the laws of {{ jurisdiction }}.")
    lib.submit(library_db, author, v2)
    lib.approve(library_db, reviewer, v2)
    second = lib.generate(library_db, user, "mutual-nda", NDA_INPUTS, fmt="md", today=TODAY)
    assert second.markdown != first.markdown  # new documents pick up the approved clause

    again = lib.reproduce(library_db, first.generation.id)  # old document still reproduces exactly
    assert again["identical"] and again["markdown"] == first.markdown
    report = lib.usage(library_db)
    assert report["documents"] == 2 and report["by_clause"]["governing-law"] == 2


def test_preview_uses_draft_without_recording(library_db, users):
    author = users[Role.AUTHOR]
    t = lib.get_asset(library_db, Kind.TEMPLATE, "mutual-nda")
    v2 = lib.new_version(library_db, author, t, body=t.latest().body.replace("Background", "Recitals"))
    prev = lib.generate(library_db, author, "mutual-nda", NDA_INPUTS, fmt="md", version=v2.number, preview=True)
    assert "## Recitals" in prev.markdown and prev.generation is None
    with pytest.raises(LibraryError, match="draft"):
        lib.generate(library_db, author, "mutual-nda", NDA_INPUTS, fmt="md", version=v2.number)
