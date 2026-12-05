"""REST API. Run with: uvicorn clausebank.api.app:app --reload"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import __version__
from ..db import Database
from ..models import Asset, Generation, Kind, User, Version
from ..seed import hash_key
from ..services import library as lib
from ..services.errors import LibraryError
from ..services.variables import parse_schema

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class AssetIn(BaseModel):
    key: str
    title: str
    body: str
    description: str = ""
    tags: list[str] = []
    variables: list[dict] = Field(default_factory=list, description="Templates only: typed variable schema")
    change_note: str = "Initial draft"


class VersionIn(BaseModel):
    body: str | None = None
    variables: list[dict] | None = None
    change_note: str = ""


class EditIn(BaseModel):
    body: str | None = None
    variables: list[dict] | None = None


class ReviewIn(BaseModel):
    note: str = ""


class GenerateIn(BaseModel):
    inputs: dict[str, Any]
    format: Literal["docx", "md"] = "docx"
    matter_ref: str | None = None
    version: int | None = None


def version_view(v: Version) -> dict:
    return {
        "number": v.number,
        "status": v.status.value,
        "change_note": v.change_note,
        "author_id": v.author_id,
        "reviewer_id": v.reviewer_id,
        "review_note": v.review_note,
        "created_at": v.created_at,
        "approved_at": v.approved_at,
        "clause_refs": v.clause_refs,
        "variables": v.variables,
        "body": v.body,
    }


def asset_view(a: Asset, full: bool = False) -> dict:
    live = a.latest(lib.Status.APPROVED)
    out = {
        "key": a.key,
        "kind": a.kind.value,
        "title": a.title,
        "description": a.description,
        "tags": a.tags,
        "approved_version": live.number if live else None,
        "latest_version": a.latest().number,
    }
    if full:
        out["versions"] = [version_view(v) for v in a.versions]
    return out


def create_app(database: Database | None = None) -> FastAPI:
    db_ = database or Database()
    app = FastAPI(
        title="ClauseBank",
        version=__version__,
        description="Document template management: clause library, versioned templates, review, assembly.",
    )

    def session() -> Iterator[Session]:
        with db_.SessionLocal() as db:
            try:
                yield db
                db.commit()
            except Exception:
                db.rollback()
                raise

    def current_user(x_api_key: str = Header(..., alias="X-API-Key"), db: Session = Depends(session)) -> User:
        user = db.scalar(select(User).where(User.api_key_hash == hash_key(x_api_key)))
        if user is None:
            raise HTTPException(401, "invalid API key")
        return user

    @app.exception_handler(LibraryError)
    async def library_error(_: Request, exc: LibraryError):
        return JSONResponse(
            {"error": type(exc).__name__, "detail": exc.message, "context": exc.context}, status_code=exc.status_code
        )

    @app.get("/health")
    def health():
        return {"status": "ok", "version": __version__}

    # Clauses and templates share one set of routes: /{kind}s/...
    for kind in Kind:
        _register(app, kind, session, current_user)

    @app.get("/clauses/{key}/impact")
    def impact(key: str, user=Depends(current_user), db=Depends(session)):
        return {"clause": key, "used_by": lib.impact(db, key)}

    @app.get("/templates/{key}/form")
    def form(key: str, user=Depends(current_user), db=Depends(session)):
        """Input form definition for a UI, from the approved version's variable schema."""
        asset = lib.get_asset(db, Kind.TEMPLATE, key)
        live = asset.latest(lib.Status.APPROVED)
        if live is None:
            raise HTTPException(409, "no approved version")
        return {"template": key, "version": live.number, "fields": [v.__dict__ for v in parse_schema(live.variables)]}

    @app.post("/templates/{key}/preview", response_class=PlainTextResponse)
    def preview(key: str, body: GenerateIn, user=Depends(current_user), db=Depends(session)):
        return lib.generate(db, user, key, body.inputs, fmt="md", version=body.version, preview=True).markdown

    @app.post("/templates/{key}/generate")
    def generate(key: str, body: GenerateIn, user=Depends(current_user), db=Depends(session)):
        out = lib.generate(
            db, user, key, body.inputs, fmt=body.format, version=body.version, matter_ref=body.matter_ref
        )
        headers = {
            "X-Generation-Id": str(out.generation.id),
            "X-Output-SHA256": out.generation.output_sha256,
            "Content-Disposition": f'attachment; filename="{out.filename}"',
        }
        if body.format == "docx":
            return Response(out.docx, media_type=DOCX, headers=headers)
        return PlainTextResponse(out.markdown, headers=headers)

    @app.get("/generations/{gen_id}")
    def get_generation(gen_id: int, user=Depends(current_user), db=Depends(session)):
        g = db.get(Generation, gen_id)
        if g is None:
            raise HTTPException(404, "not found")
        tv = db.get(Version, g.template_version_id)
        return {
            "id": g.id,
            "template": tv.asset.key,
            "template_version": tv.number,
            "clause_version_ids": g.clause_version_ids,
            "inputs": g.inputs,
            "output_sha256": g.output_sha256,
            "format": g.format,
            "matter_ref": g.matter_ref,
            "created_at": g.created_at,
            "user_id": g.user_id,
        }

    @app.post("/generations/{gen_id}/reproduce")
    def reproduce(gen_id: int, user=Depends(current_user), db=Depends(session)):
        return lib.reproduce(db, gen_id)

    @app.get("/reports/usage")
    def usage(user=Depends(current_user), db=Depends(session)):
        return lib.usage(db)

    return app


def _register(app: FastAPI, kind: Kind, session, current_user) -> None:
    base = f"/{kind.value}s"

    @app.post(base, status_code=201, name=f"create_{kind.value}")
    def create(body: AssetIn, user=Depends(current_user), db=Depends(session)):
        asset = lib.create_asset(
            db,
            user,
            kind,
            key=body.key,
            title=body.title,
            body=body.body,
            description=body.description,
            tags=body.tags,
            variables_schema=body.variables if kind == Kind.TEMPLATE else None,
            change_note=body.change_note,
        )
        return asset_view(asset, full=True)

    @app.get(base, name=f"list_{kind.value}s")
    def listing(q: str | None = None, tag: str | None = None, user=Depends(current_user), db=Depends(session)):
        return [asset_view(a) for a in lib.search(db, kind, q, tag)]

    @app.get(base + "/{key}", name=f"get_{kind.value}")
    def detail(key: str, user=Depends(current_user), db=Depends(session)):
        return asset_view(lib.get_asset(db, kind, key), full=True)

    @app.post(base + "/{key}/versions", status_code=201, name=f"new_{kind.value}_version")
    def new_version(key: str, body: VersionIn, user=Depends(current_user), db=Depends(session)):
        v = lib.new_version(
            db,
            user,
            lib.get_asset(db, kind, key),
            body=body.body,
            variables_schema=body.variables,
            change_note=body.change_note,
        )
        return version_view(v)

    @app.put(base + "/{key}/versions/{n}", name=f"edit_{kind.value}_version")
    def edit(key: str, n: int, body: EditIn, user=Depends(current_user), db=Depends(session)):
        v = lib.get_version(lib.get_asset(db, kind, key), n)
        return version_view(lib.edit_draft(db, user, v, body=body.body, variables_schema=body.variables))

    @app.post(base + "/{key}/versions/{n}/{action}", name=f"review_{kind.value}_version")
    def review(
        key: str,
        n: int,
        action: Literal["submit", "approve", "reject"],
        body: ReviewIn | None = None,
        user=Depends(current_user),
        db=Depends(session),
    ):
        v = lib.get_version(lib.get_asset(db, kind, key), n)
        note = body.note if body else ""
        if action == "submit":
            lib.submit(db, user, v)
        elif action == "approve":
            lib.approve(db, user, v, note)
        else:
            lib.reject(db, user, v, note)
        return version_view(v)

    @app.get(base + "/{key}/diff", response_class=PlainTextResponse, name=f"diff_{kind.value}")
    def diff(key: str, a: int, b: int, user=Depends(current_user), db=Depends(session)):
        return lib.diff(lib.get_asset(db, kind, key), a, b)


def __getattr__(name: str):
    if name == "app":  # built lazily so imports never touch a database
        global app
        app = create_app()
        return app
    raise AttributeError(name)
