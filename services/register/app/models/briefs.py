"""Interaction briefs — one short account of everything logged against a company.

A company's timeline grows to a hundred e-mails, calls and VOX conversations; the brief
says where things stand across all of them (release 427). It is written by PULSE with
Sarvam, in the background, when somebody opens the company's interactions and the brief
is missing or older than the timeline; the Register keeps it, says what it covers, and
serves it under the company's own read rules. One row per company.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import RegisterBase


class InteractionBrief(RegisterBase):
    __tablename__ = "interaction_briefs"
    __table_args__ = (UniqueConstraint("tenant_id", "entity_id", name="uq_interaction_briefs_entity"),)

    entity_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("entities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # {"brief": "...", "parties": [{"party", "status"}], "open": [...], "watch": [...]}
    brief: Mapped[dict | None] = mapped_column(JSONB)
    covers: Mapped[int] = mapped_column(Integer, nullable=False, default=0)   # entries it read
    # The timeline as it stood when the brief was written ("<count>:<last change>").
    fingerprint: Mapped[str | None] = mapped_column(String(80))
    written_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    engine: Mapped[str | None] = mapped_column(String(80))
    # Somebody is waiting for it: PULSE picks these up, oldest first.
    wanted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    wanted_by: Mapped[str | None] = mapped_column(String(120))
    error: Mapped[str | None] = mapped_column(Text)        # why the last attempt failed
