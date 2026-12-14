from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

import redis
from sqlalchemy import Integer, String, Text, create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

logger = logging.getLogger(__name__)


def utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class Base(DeclarativeBase):
    pass


class RecruitmentEventRow(Base):
    __tablename__ = "recruitment_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    candidate_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    event_type: Mapped[str] = mapped_column(String(48), index=True, nullable=False)
    channel: Mapped[str] = mapped_column(String(48), index=True, nullable=False)
    city: Mapped[str] = mapped_column(String(48), index=True, nullable=False)
    station_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    event_date: Mapped[str] = mapped_column(String(16), index=True, nullable=False)
    event_hour: Mapped[str] = mapped_column(String(24), index=True, nullable=False)
    first_reply_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    concurrent_sessions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    qa_violation: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    knowledge_gap_topic: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)


class ConfigVersionRow(Base):
    __tablename__ = "config_versions"

    version_no: Mapped[int] = mapped_column(Integer, primary_key=True)
    summary: Mapped[str] = mapped_column(String(256), nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    approved_by: Mapped[str] = mapped_column(String(64), nullable=False)
    rollback_from_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bundle_json: Mapped[str] = mapped_column(Text, nullable=False)
    diff_json: Mapped[str] = mapped_column(Text, nullable=False)
    published_at: Mapped[str] = mapped_column(String(32), nullable=False)


class ConfigPublishLockRow(Base):
    __tablename__ = "config_publish_lock"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)


class ConfigDraftRow(Base):
    __tablename__ = "config_drafts"

    draft_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    base_version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    summary: Mapped[str] = mapped_column(String(256), nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    reviewed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    review_comment: Mapped[str | None] = mapped_column(String(300), nullable=True)
    published_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bundle_json: Mapped[str] = mapped_column(Text, nullable=False)
    diff_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)


class OutboxEventRow(Base):
    __tablename__ = "outbox_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    target_service: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    signature: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)


class ExportAuditRow(Base):
    __tablename__ = "export_audit_logs"

    export_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    actor: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    format: Mapped[str] = mapped_column(String(16), nullable=False)
    filters_json: Mapped[str] = mapped_column(Text, nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False)
    watermark_text: Mapped[str] = mapped_column(String(256), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)


class DatabaseManager:
    def __init__(
        self,
        database_url: str,
        require_postgres: bool = False,
        redis_url: str = "",
    ) -> None:
        self.database_url = database_url
        self.require_postgres = require_postgres
        self.postgres_enabled = False
        self.redis_enabled = False
        self._redis: Any = None
        self.engine: Engine = self._init_engine(database_url, require_postgres)
        self.SessionLocal = sessionmaker(bind=self.engine, autoflush=False, autocommit=False, expire_on_commit=False)
        Base.metadata.create_all(self.engine)
        if redis_url:
            self._init_redis(redis_url)

    def _init_engine(self, database_url: str, require_postgres: bool) -> Engine:
        is_pg = database_url.startswith("postgresql")
        if require_postgres and not is_pg:
            raise RuntimeError("REQUIRE_POSTGRES is enabled but DATABASE_URL is not a PostgreSQL URL.")
        if is_pg:
            try:
                eng = create_engine(database_url, pool_pre_ping=True)
                with eng.connect() as conn:
                    conn.execute(text("SELECT 1"))
                self.postgres_enabled = True
                return eng
            except Exception as exc:
                logger.warning(
                    "PostgreSQL connection failed (%s); falling back to local SQLite database.",
                    exc,
                )
                if require_postgres:
                    raise RuntimeError(f"PostgreSQL initialization failed in strict mode: {exc}") from exc
                fallback_url = "sqlite:///./cockpit_fallback.db"
                return create_engine(fallback_url, connect_args={"check_same_thread": False})

        connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
        return create_engine(database_url, connect_args=connect_args)

    def _init_redis(self, redis_url: str) -> None:
        try:
            client = redis.Redis.from_url(redis_url, decode_responses=True, socket_connect_timeout=2)
            client.ping()
            self._redis = client
            self.redis_enabled = True
        except Exception as exc:
            logger.warning("Valkey/Redis connection failed (%s); continuing without cache mirror.", exc)
            self._redis = None
            self.redis_enabled = False

    def session(self) -> Session:
        return self.SessionLocal()
