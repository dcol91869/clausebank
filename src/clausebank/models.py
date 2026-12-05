"""Persistence model (SQLAlchemy 2.0).

Clauses and templates are both *assets* with immutable, numbered *versions* that
move through draft → in_review → approved (→ superseded). Generated documents
record exactly which versions and inputs produced them.
"""

from __future__ import annotations

import enum
from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, Enum, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Role(str, enum.Enum):
    ADMIN = "admin"
    AUTHOR = "author"  # drafts clauses and templates
    REVIEWER = "reviewer"  # approves them (never their own work)
    USER = "user"  # generates documents from approved templates


class Kind(str, enum.Enum):
    CLAUSE = "clause"
    TEMPLATE = "template"


class Status(str, enum.Enum):
    DRAFT = "draft"
    IN_REVIEW = "in_review"
    APPROVED = "approved"
    SUPERSEDED = "superseded"


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(200), unique=True)
    role: Mapped[Role] = mapped_column(Enum(Role))
    api_key_hash: Mapped[str] = mapped_column(String(64), unique=True)


class Asset(Base):
    __tablename__ = "assets"
    __table_args__ = (UniqueConstraint("kind", "key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[Kind] = mapped_column(Enum(Kind))
    key: Mapped[str] = mapped_column(String(80))  # slug, e.g. "governing-law"
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    versions: Mapped[list[Version]] = relationship(order_by="Version.number", cascade="all, delete-orphan")

    def latest(self, status: Status | None = None) -> Version | None:
        vs = [v for v in self.versions if status is None or v.status == status]
        return vs[-1] if vs else None


class Version(Base):
    __tablename__ = "versions"
    __table_args__ = (UniqueConstraint("asset_id", "number"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    number: Mapped[int] = mapped_column(Integer)
    body: Mapped[str] = mapped_column(Text)
    variables: Mapped[list] = mapped_column(JSON, default=list)  # templates: typed variable schema
    clause_refs: Mapped[list] = mapped_column(JSON, default=list)  # templates: clause keys referenced
    status: Mapped[Status] = mapped_column(Enum(Status), default=Status.DRAFT)
    change_note: Mapped[str] = mapped_column(Text, default="")
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    reviewer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    review_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime)
    asset: Mapped[Asset] = relationship(back_populates="versions")


class Generation(Base):
    """A document produced from a template: enough to reproduce it byte-for-byte."""

    __tablename__ = "generations"
    id: Mapped[int] = mapped_column(primary_key=True)
    template_version_id: Mapped[int] = mapped_column(ForeignKey("versions.id"))
    clause_version_ids: Mapped[dict] = mapped_column(JSON)  # {clause_key: version_id}
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    inputs: Mapped[dict] = mapped_column(JSON)
    inputs_sha256: Mapped[str] = mapped_column(String(64))
    output_sha256: Mapped[str] = mapped_column(String(64))
    format: Mapped[str] = mapped_column(String(10))
    matter_ref: Mapped[str | None] = mapped_column(String(60))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AuditEvent(Base):
    __tablename__ = "audit"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(60))
    subject: Mapped[str] = mapped_column(String(120))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
