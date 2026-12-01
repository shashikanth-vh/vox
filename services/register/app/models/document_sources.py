"""Where a document came from — every place the register has seen it.

One row per SOURCE ITEM: one attachment of one e-mail, one revision of one Drive file,
one manual upload. Many rows can point at one document: that is the deduplication — the
same bytes arriving from a second mailbox or from Drive add a row here, never a second
document. See migration 0032.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class DocumentSource(Base):
    # Plain Base (not RegisterBase): an append-only link row — no version counter,
    # no soft delete; it goes when its document goes (ON DELETE CASCADE).
    __tablename__ = "document_sources"
    __table_args__ = (
        UniqueConstraint("tenant_id", "kind", "source_ref", name="document_sources_tenant_ref"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    tenant_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True))
    kind: Mapped[str] = mapped_column(String(10), nullable=False)          # email | drive | upload
    # The source item's own identity: "email:<message>:<attachment>", "drive:<file>:<revision>".
    source_ref: Mapped[str] = mapped_column(String(300), nullable=False)
    # The revisions of one item share this ("drive:<fileId>"): a changed file is a new version.
    item_key: Mapped[str | None] = mapped_column(String(300))
    account: Mapped[str | None] = mapped_column(String(200))               # the mailbox / Drive owner
    name: Mapped[str | None] = mapped_column(String(300))                  # the file name at the source
    # new | duplicate | version — what the register made of it when it first arrived.
    outcome: Mapped[str] = mapped_column(String(12), nullable=False)
    meta: Mapped[dict | None] = mapped_column(JSONB)                       # subject, sender, path, link
    seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()"))
