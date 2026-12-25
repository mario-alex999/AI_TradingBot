"""Trade Learning Agent table (migration ``sql/migrations/0021_learning_lineage.sql``).

One row per lineage: the whole lineage as JSON (the same document ``data/learning/<id>.json`` holds on a PC), so the
cycle continues on hosts without a lasting disk (Vercel) and every reader (API, Module 05 scoring, Module 10) sees the
same state. ``checked_at`` is when the worker last looked for new closed trades, changed or not.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from aurum.database.models import Base, JsonType, UTCDateTime, utcnow


class LearningLineageRow(Base):
    __tablename__ = "learning_lineages"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    trades_observed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    state: Mapped[dict] = mapped_column(JsonType, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
