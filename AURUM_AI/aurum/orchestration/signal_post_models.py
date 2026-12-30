"""Trade-idea channel posts (migration 0024_signal_posts.sql, docs/module08/SIGNAL_POSTS.md). Kept apart from the
``orch_`` tables of migration 0010."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from aurum.database.models import Base, BigIntPK, UTCDateTime, utcnow


class SignalPost(Base):
    """One broadcast post (migration 0024, docs/module08/SIGNAL_POSTS.md): a trade idea posted to the Telegram channel,
    or a weekly scorecard. Kept so later replies (entry reached, TP / SL hit, expired) thread under the idea's post and so
    nothing is posted twice. Test posts are not stored."""
    __tablename__ = "signal_posts"
    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)                 # idea | scorecard
    ref: Mapped[str] = mapped_column(String(64), nullable=False)                  # idea id, or the scorecard's ISO week
    destination: Mapped[str] = mapped_column(String(16), nullable=False)          # telegram | whatsapp
    chat_id: Mapped[str] = mapped_column(String(64), nullable=False)
    message_id: Mapped[str | None] = mapped_column(String(64))
    posted_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    entry_posted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    result: Mapped[str | None] = mapped_column(String(16))                        # tp | sl | expired | ambiguous
    result_posted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    __table_args__ = (UniqueConstraint("kind", "ref", "destination", name="uq_signal_posts_kind_ref_dest"),
                      Index("ix_signal_posts_open", "kind", "result_posted_at"),)
