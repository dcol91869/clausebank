"""End-to-end walkthrough over the REST API, using an in-memory database.

    python scripts/demo.py [--out DIR]     # --out also saves the generated .docx files

Shows the precedent bank, form-driven generation of an NDA (Markdown and Word),
input validation, a clause change going through four-eyes review, impact analysis,
and reproduction of an earlier document after the clause has changed.
"""

from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from docx import Document  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from clausebank.api.app import create_app  # noqa: E402
from clausebank.db import Database  # noqa: E402
from clausebank.models import Role, User  # noqa: E402
from clausebank.sample_library import load  # noqa: E402
from clausebank.seed import STAFF, create_staff  # noqa: E402

H = {role.value: {"X-API-Key": f"demo-{role.value}"} for _, _, role in STAFF}
NDA = {
    "parties": [
        {
            "name": "Harbourside Robotics Pty Ltd",
            "abn": "51 824 753 556",
            "address": "1 George Street, Sydney NSW 2000",
        },
        {"name": "Northshore Analytics Pty Ltd", "address": "88 Walker Street, North Sydney NSW 2060"},
    ],
    "purpose": "evaluating a potential software licence",
    "effective_date": "2026-12-07",
    "term_years": 3,
    "jurisdiction": "New South Wales",
}


def step(title: str) -> None:
    print(f"\n\033[1m▶ {title}\033[0m")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()

    database = Database("sqlite://")
    with database.SessionLocal() as s:
        create_staff(s, {email: f"demo-{role.value}" for _, email, role in STAFF})
        users = {u.role: u for u in s.query(User)}
        load(s, users[Role.AUTHOR], users[Role.REVIEWER])
    api = TestClient(create_app(database))

    step("Precedent bank")
    for kind in ("clauses", "templates"):
        for a in api.get(f"/{kind}", headers=H["user"]).json():
            print(f"  {kind[:-1]:<8} {a['key']:<22} v{a['approved_version']} approved  tags={a['tags']}")

    step("Form definition the UI renders for the NDA")
    for f in api.get("/templates/mutual-nda/form", headers=H["user"]).json()["fields"]:
        extra = f" choices={f['choices']}" if f["choices"] else ""
        print(f"  {f['name']:<18} {f['type']:<10} {'required' if f['required'] else 'optional'}{extra}")

    step("A lawyer generates a mutual NDA (Markdown)")
    md = api.post(
        "/templates/mutual-nda/generate",
        headers=H["user"],
        json={"inputs": NDA, "format": "md", "matter_ref": "M-2026-0042"},
    )
    first_id = int(md.headers["X-Generation-Id"])
    print("  " + md.text.replace("\n", "\n  "))

    step("Same inputs as a Word document")
    docx = api.post(
        "/templates/mutual-nda/generate",
        headers=H["user"],
        json={"inputs": {**NDA, "mutual": False}, "format": "docx", "matter_ref": "M-2026-0042"},
    )
    doc = Document(io.BytesIO(docx.content))
    print(
        f"  {len(docx.content):,} bytes · {len(doc.paragraphs)} paragraphs · footer: "
        f'"{doc.sections[0].footer.paragraphs[0].text}"'
    )
    for p in doc.paragraphs[:4]:
        print(f"  [{p.style.name}] {p.text}")

    step("Engagement letter: money in figures and words")
    letter = api.post(
        "/templates/engagement-letter/generate",
        headers=H["user"],
        json={
            "format": "md",
            "inputs": {
                "client_name": "Harbourside Robotics Pty Ltd",
                "matter_description": "Software licence negotiation",
                "solicitor": "David Coleman",
                "estimate": "18,500",
                "trust_deposit": "5000",
                "jurisdiction": "New South Wales",
            },
        },
    )
    print("  " + next(line for line in letter.text.splitlines() if "Estimate" in line))

    step("Bad inputs are rejected field by field")
    bad = api.post(
        "/templates/mutual-nda/generate",
        headers=H["user"],
        json={"format": "md", "inputs": {**NDA, "jurisdiction": "Tasmania", "effective_date": "7/12/26"}},
    ).json()
    for field, msg in bad["context"]["errors"].items():
        print(f"  {field}: {msg}")

    step("Changing a clause: impact analysis first")
    print(
        f"  governing-law is used by: {api.get('/clauses/governing-law/impact', headers=H['author']).json()['used_by']}"
    )
    api.post(
        "/clauses/governing-law/versions",
        headers=H["author"],
        json={
            "change_note": "Exclusive jurisdiction for NSW matters",
            "body": "This agreement is governed by the laws of {{ jurisdiction }}, Australia. "
            "Each Party submits to the "
            "exclusive jurisdiction of the courts of {{ jurisdiction }}.",
        },
    )
    print(
        "  "
        + api.get("/clauses/governing-law/diff", headers=H["author"], params={"a": 1, "b": 2}).text.replace(
            "\n", "\n  "
        )
    )

    step("Four-eyes review")
    base = "/clauses/governing-law/versions/2"
    api.post(f"{base}/submit", headers=H["author"])
    r = api.post(f"{base}/approve", headers=H["user"])
    print(f"  user tries to approve   -> {r.status_code} {r.json()['detail']}")
    r = api.post(f"{base}/approve", headers=H["reviewer"], json={"note": "Agreed with litigation team"})
    print(f"  reviewer approves       -> {r.json()['status']}")

    step("New documents use the new clause; the old one still reproduces exactly")
    new = api.post("/templates/mutual-nda/generate", headers=H["user"], json={"inputs": NDA, "format": "md"}).text
    print("  new: " + next(line for line in new.splitlines() if "governed" in line)[:100] + "…")
    rep = api.post(f"/generations/{first_id}/reproduce", headers=H["user"]).json()
    print(f"  doc #{first_id} reproduced with {rep['template']} + pinned clauses -> identical={rep['identical']}")

    step("Usage report")
    print(f"  {api.get('/reports/usage', headers=H['user']).json()}")

    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "one-way-nda.docx").write_bytes(docx.content)
        print(f"\nSaved {args.out / 'one-way-nda.docx'}")


if __name__ == "__main__":
    main()
