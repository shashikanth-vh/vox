"""IRG versions — a company's risk grade as it stood each time it was run.

The IRG is a living grade: the CAM is written once for a credit decision, while the IRG
is regraded as new data arrives. Each finished run is kept here, append-only, with the
MANIFEST of what it was built from (each file and its checksum, the records, the news,
the lines' stages). The orchestrator compares today's inputs with the last manifest to
tell the desk what changed since the grade and whether a regrade is due.
"""

from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, Index, Integer, Numeric, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import RegisterBase


class IrgVersion(RegisterBase):
    __tablename__ = "irg_versions"
    __table_args__ = (Index("ix_irg_versions_tenant_entity", "tenant_id", "entity_id", "version_no"),)

    entity_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("entities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    company: Mapped[str] = mapped_column(String(300), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    rating: Mapped[str | None] = mapped_column(String(40))
    score: Mapped[float | None] = mapped_column(Numeric(6, 2))
    confidence_pct: Mapped[float | None] = mapped_column(Numeric(6, 2))
    action: Mapped[str | None] = mapped_column(String(300))
    # [{key, name, score, weight, available}] — compared version to version.
    pillars: Mapped[list | None] = mapped_column(JSONB)
    report_md: Mapped[str | None] = mapped_column(Text)
    qa: Mapped[dict | None] = mapped_column(JSONB)
    # What the grade was built from (app.irg_track in the orchestrator writes it).
    manifest: Mapped[dict] = mapped_column(JSONB, nullable=False)
    fingerprint: Mapped[str | None] = mapped_column(String(64))
