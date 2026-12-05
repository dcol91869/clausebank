"""Clause and template library: versioning, four-eyes review, impact analysis, generation.

Lifecycle of every version::

    draft ──submit──▶ in_review ──approve (different person)──▶ approved
      ▲                    │                                        │
      └──────reject────────┘              newer approval ──▶ superseded

Only approved versions are used to generate documents. Approved versions are
immutable; changes always create a new version.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Asset, AuditEvent, Generation, Kind, Role, Status, User, Version, utcnow
from . import rendering, variables
from .errors import Forbidden, InvalidInput, LibraryError, NotFound

KEY_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
AUTHORS = {Role.AUTHOR, Role.ADMIN}
REVIEWERS = {Role.REVIEWER, Role.ADMIN}


def _audit(db: Session, user: User | None, action: str, subject: str, **detail: Any) -> None:
    db.add(
        AuditEvent(
            user_id=user.id if user else None,
            action=action,
            subject=subject,
            detail=json.loads(json.dumps(detail, default=str)),
        )
    )


def sha256(text: str | bytes) -> str:
    return hashlib.sha256(text.encode() if isinstance(text, str) else text).hexdigest()


# ── lookup ──────────────────────────────────────────────────────────────────
def get_asset(db: Session, kind: Kind, key: str) -> Asset:
    asset = db.scalar(select(Asset).where(Asset.kind == kind, Asset.key == key))
    if asset is None:
        raise NotFound(f"{kind.value} {key!r} not found")
    return asset


def get_version(asset: Asset, number: int) -> Version:
    v = next((v for v in asset.versions if v.number == number), None)
    if v is None:
        raise NotFound(f"{asset.kind.value} {asset.key!r} has no version {number}")
    return v


def search(db: Session, kind: Kind, q: str | None = None, tag: str | None = None) -> list[Asset]:
    stmt = select(Asset).where(Asset.kind == kind).order_by(Asset.key)
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(func.lower(Asset.title).like(like) | func.lower(Asset.key).like(like))
    assets = list(db.scalars(stmt))
    return [a for a in assets if tag is None or tag in a.tags]


# ── authoring ───────────────────────────────────────────────────────────────
def create_asset(
    db: Session,
    user: User,
    kind: Kind,
    *,
    key: str,
    title: str,
    body: str,
    description: str = "",
    tags: list[str] | None = None,
    variables_schema: list[dict] | None = None,
    change_note: str = "Initial draft",
) -> Asset:
    if user.role not in AUTHORS:
        raise Forbidden("only authors can create clauses and templates")
    if not KEY_RE.match(key):
        raise InvalidInput("key must be a lowercase slug such as 'governing-law'")
    if db.scalar(select(Asset.id).where(Asset.kind == kind, Asset.key == key)):
        raise InvalidInput(f"{kind.value} {key!r} already exists")
    asset = Asset(kind=kind, key=key, title=title, description=description, tags=sorted(set(tags or [])))
    db.add(asset)
    db.flush()
    _new_version(db, user, asset, body, variables_schema, change_note)
    return asset


def new_version(
    db: Session,
    user: User,
    asset: Asset,
    *,
    body: str | None = None,
    variables_schema: list[dict] | None = None,
    change_note: str = "",
) -> Version:
    if user.role not in AUTHORS:
        raise Forbidden("only authors can create versions")
    if any(v.status in (Status.DRAFT, Status.IN_REVIEW) for v in asset.versions):
        raise LibraryError("finish or reject the open draft before starting another version")
    base = asset.latest()
    return _new_version(
        db,
        user,
        asset,
        body if body is not None else base.body,
        variables_schema if variables_schema is not None else base.variables,
        change_note,
    )


def _new_version(db, user, asset, body, variables_schema, change_note) -> Version:
    if asset.kind == Kind.TEMPLATE:
        variables.parse_schema(variables_schema or [])
    _, refs = rendering.analyse(body)
    if asset.kind == Kind.CLAUSE and refs:
        raise InvalidInput("clauses cannot include other clauses")
    v = Version(
        asset=asset,
        number=len(asset.versions) + 1,
        body=body,
        variables=variables_schema or [],
        clause_refs=refs,
        author_id=user.id,
        change_note=change_note,
    )
    db.add(v)
    db.flush()
    _audit(db, user, "version.create", f"{asset.kind.value}:{asset.key}@{v.number}")
    return v


def edit_draft(
    db: Session, user: User, v: Version, *, body: str | None = None, variables_schema: list[dict] | None = None
) -> Version:
    if v.status != Status.DRAFT:
        raise LibraryError(f"version {v.number} is {v.status.value}; only drafts can be edited")
    if v.author_id != user.id and user.role != Role.ADMIN:
        raise Forbidden("only the draft's author can edit it")
    if body is not None:
        _, v.clause_refs = rendering.analyse(body)
        v.body = body
    if variables_schema is not None:
        variables.parse_schema(variables_schema)
        v.variables = variables_schema
    _audit(db, user, "version.edit", f"{v.asset.kind.value}:{v.asset.key}@{v.number}")
    return v


# ── review ──────────────────────────────────────────────────────────────────
def validate_template(db: Session, v: Version) -> list[str]:
    """Problems that block a template version from review: unknown clauses or undeclared variables."""
    problems: list[str] = []
    used, refs = rendering.analyse(v.body)
    for key in refs:
        clause = db.scalar(select(Asset).where(Asset.kind == Kind.CLAUSE, Asset.key == key))
        if clause is None:
            problems.append(f"references unknown clause {key!r}")
        elif clause.latest(Status.APPROVED) is None:
            problems.append(f"clause {key!r} has no approved version")
        else:
            used |= rendering.analyse(clause.latest(Status.APPROVED).body)[0]
    declared = {var["name"] for var in v.variables}
    for name in sorted(used - declared):
        problems.append(f"variable {name!r} is used but not declared")
    for name in sorted(declared - used):
        problems.append(f"variable {name!r} is declared but never used")
    return problems


def submit(db: Session, user: User, v: Version) -> Version:
    if v.status != Status.DRAFT:
        raise LibraryError("only drafts can be submitted")
    if v.author_id != user.id and user.role != Role.ADMIN:
        raise Forbidden("only the author can submit a draft")
    if v.asset.kind == Kind.TEMPLATE:
        problems = validate_template(db, v)
        if problems:
            raise InvalidInput("template failed validation", problems=problems)
    v.status = Status.IN_REVIEW
    _audit(db, user, "version.submit", f"{v.asset.kind.value}:{v.asset.key}@{v.number}")
    return v


def approve(db: Session, user: User, v: Version, note: str = "") -> Version:
    if user.role not in REVIEWERS:
        raise Forbidden("only reviewers can approve")
    if v.status != Status.IN_REVIEW:
        raise LibraryError("only versions in review can be approved")
    if v.author_id == user.id:
        raise Forbidden("four-eyes rule: you cannot approve your own work")
    if v.asset.kind == Kind.TEMPLATE and (problems := validate_template(db, v)):
        raise InvalidInput("template no longer validates", problems=problems)
    for older in v.asset.versions:
        if older.status == Status.APPROVED:
            older.status = Status.SUPERSEDED
    v.status, v.reviewer_id, v.review_note, v.approved_at = Status.APPROVED, user.id, note, utcnow()
    _audit(db, user, "version.approve", f"{v.asset.kind.value}:{v.asset.key}@{v.number}", note=note)
    return v


def reject(db: Session, user: User, v: Version, note: str) -> Version:
    if user.role not in REVIEWERS:
        raise Forbidden("only reviewers can reject")
    if v.status != Status.IN_REVIEW:
        raise LibraryError("only versions in review can be rejected")
    if not note.strip():
        raise InvalidInput("explain what needs to change")
    v.status, v.reviewer_id, v.review_note = Status.DRAFT, user.id, note
    _audit(db, user, "version.reject", f"{v.asset.kind.value}:{v.asset.key}@{v.number}", note=note)
    return v


# ── analysis ────────────────────────────────────────────────────────────────
def diff(asset: Asset, a: int, b: int) -> str:
    va, vb = get_version(asset, a), get_version(asset, b)
    lines = difflib.unified_diff(
        va.body.splitlines(),
        vb.body.splitlines(),
        fromfile=f"{asset.key}@v{a}",
        tofile=f"{asset.key}@v{b}",
        lineterm="",
    )
    return "\n".join(lines) + "\n"


def impact(db: Session, clause_key: str) -> list[dict]:
    """Which templates use this clause? Run before changing a clause to see what it affects."""
    get_asset(db, Kind.CLAUSE, clause_key)
    out = []
    for t in db.scalars(select(Asset).where(Asset.kind == Kind.TEMPLATE)):
        live = t.latest(Status.APPROVED)
        if live and clause_key in live.clause_refs:
            out.append({"template": t.key, "title": t.title, "version": live.number})
    return out


def usage(db: Session) -> dict[str, Any]:
    gens = list(db.scalars(select(Generation)))
    by_template: dict[str, int] = {}
    by_clause: dict[str, int] = {}
    for g in gens:
        tv = db.get(Version, g.template_version_id)
        by_template[tv.asset.key] = by_template.get(tv.asset.key, 0) + 1
        for key in g.clause_version_ids:
            by_clause[key] = by_clause.get(key, 0) + 1
    rank = lambda d: dict(sorted(d.items(), key=lambda kv: -kv[1]))  # noqa: E731
    return {"documents": len(gens), "by_template": rank(by_template), "by_clause": rank(by_clause)}


# ── generation ──────────────────────────────────────────────────────────────
@dataclass
class Output:
    generation: Generation | None
    markdown: str
    docx: bytes | None
    filename: str


def _resolve(db: Session, tv: Version, pinned: dict[str, int] | None = None) -> tuple[dict[str, str], dict[str, int]]:
    bodies, ids = {}, {}
    for key in tv.clause_refs:
        if pinned:
            cv = db.get(Version, pinned[key])
        else:
            cv = get_asset(db, Kind.CLAUSE, key).latest(Status.APPROVED)
            if cv is None:
                raise LibraryError(f"clause {key!r} has no approved version")
        bodies[key], ids[key] = cv.body, cv.id
    return bodies, ids


def generate(
    db: Session,
    user: User,
    template_key: str,
    inputs: dict[str, Any],
    *,
    fmt: str = "docx",
    version: int | None = None,
    matter_ref: str | None = None,
    preview: bool = False,
    today: date | None = None,
) -> Output:
    """Produce a document. Non-preview runs require an approved template and are recorded."""
    asset = get_asset(db, Kind.TEMPLATE, template_key)
    if fmt not in {"docx", "md"}:
        raise InvalidInput("format must be 'docx' or 'md'")
    if version is not None:
        tv = get_version(asset, version)
    else:
        tv = asset.latest(Status.APPROVED) or (asset.latest() if preview else None)
    if tv is None:
        raise LibraryError(f"template {template_key!r} has no approved version")
    if not preview and tv.status != Status.APPROVED:
        raise LibraryError(f"version {tv.number} is {tv.status.value}; only approved templates generate documents")

    values = variables.coerce(variables.parse_schema(tv.variables), inputs)
    bodies, clause_ids = _resolve(db, tv)
    today = today or date.today()
    markdown = rendering.render(tv.body, values, bodies, today=today)
    filename = f"{asset.key}-v{tv.number}{'-PREVIEW' if preview else ''}.{fmt}"

    gen = None
    if not preview:
        stored = {**variables.jsonable(values), "__today__": today.isoformat()}
        gen = Generation(
            template_version_id=tv.id,
            clause_version_ids=clause_ids,
            user_id=user.id,
            inputs=stored,
            inputs_sha256=sha256(json.dumps(stored, sort_keys=True)),
            output_sha256=sha256(markdown),
            format=fmt,
            matter_ref=matter_ref,
        )
        db.add(gen)
        db.flush()
        _audit(db, user, "document.generate", f"template:{asset.key}@{tv.number}", generation=gen.id, matter=matter_ref)
    footer = f"{asset.title} · template {asset.key} v{tv.number}" + (f" · doc #{gen.id}" if gen else " · PREVIEW")
    docx = rendering.to_docx(markdown, title=asset.title, footer=footer) if fmt == "docx" else None
    return Output(gen, markdown, docx, filename)


def reproduce(db: Session, generation_id: int) -> dict[str, Any]:
    """Re-render a past document from its recorded versions and inputs and confirm it is identical."""
    gen = db.get(Generation, generation_id)
    if gen is None:
        raise NotFound(f"generation {generation_id} not found")
    tv = db.get(Version, gen.template_version_id)
    inputs = dict(gen.inputs)
    today = date.fromisoformat(inputs.pop("__today__"))
    values = variables.coerce(variables.parse_schema(tv.variables), inputs)
    bodies, _ = _resolve(db, tv, pinned=gen.clause_version_ids)
    markdown = rendering.render(tv.body, values, bodies, today=today)
    return {
        "generation": gen.id,
        "identical": sha256(markdown) == gen.output_sha256,
        "template": f"{tv.asset.key}@v{tv.number}",
        "clauses": gen.clause_version_ids,
        "markdown": markdown,
    }
