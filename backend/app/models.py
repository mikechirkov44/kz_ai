from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    false,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class User(Base, TimestampMixin):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(64), index=True)
    region: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    full_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    failed_login_attempts: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    password_changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(128), index=True)
    entity_type: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    entity_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    details: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Nomenclature(Base, TimestampMixin):
    __tablename__ = "nomenclature"
    __table_args__ = (
        UniqueConstraint("source_id", "onec_ref", name="uq_nomenclature_source_ref"),
        Index("ix_nomenclature_article", "article"),
        Index("ix_nomenclature_barcode", "barcode"),
        Index("ix_nomenclature_lts", "lts"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    source_id: Mapped[str] = mapped_column(String(32), index=True)
    onec_ref: Mapped[str] = mapped_column(String(64))
    article: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    barcode: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    name: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    assay: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    metal_color: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    wear_type: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    lts: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    lts_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    weight: Mapped[Optional[Decimal]] = mapped_column(Numeric(18, 4), nullable=True)
    characteristics: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    direction: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    kit_article: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    card_created_at: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    default_characteristic: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    is_promo: Mapped[bool] = mapped_column(Boolean, default=False)
    is_weighted: Mapped[bool] = mapped_column(Boolean, default=False)
    modified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class NomenclatureBarcode(Base, TimestampMixin):
    """Piece barcode from Catalog_СерииНоменклатуры (passport / EAN / series code)."""

    __tablename__ = "nomenclature_barcode"
    __table_args__ = (
        UniqueConstraint("source_id", "barcode", name="uq_nomenclature_barcode"),
        Index("ix_nomenclature_barcode_nom", "source_id", "nomenclature_onec_ref"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    source_id: Mapped[str] = mapped_column(String(32), index=True)
    barcode: Mapped[str] = mapped_column(String(128))
    series_onec_ref: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    nomenclature_onec_ref: Mapped[str] = mapped_column(String(64))


class Counterparty(Base, TimestampMixin):
    __tablename__ = "counterparty"
    __table_args__ = (
        UniqueConstraint("source_id", "onec_ref", name="uq_counterparty_source_ref"),
        Index("ix_counterparty_head", "head_counterparty_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    source_id: Mapped[str] = mapped_column(String(32), index=True)
    onec_ref: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(512))
    head_counterparty_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("counterparty.id"), nullable=True
    )
    head_counterparty_onec_ref: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    parent_onec_ref: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    is_folder: Mapped[bool] = mapped_column(Boolean, default=False)
    is_promo: Mapped[bool] = mapped_column(Boolean, default=False)
    is_motivation: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())

    work_type: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    work_type_percent: Mapped[Optional[Decimal]] = mapped_column(Numeric(10, 2), nullable=True)
    shops: Mapped[Optional[list[Any]]] = mapped_column(JSON, nullable=True)
    region: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    code: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    full_name: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    legal_status: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    is_buyer: Mapped[bool] = mapped_column(Boolean, default=False)
    is_supplier: Mapped[bool] = mapped_column(Boolean, default=False)
    iin: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    identity_document: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    rnn: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    sik: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    okpo: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    kbe: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    work_schedule: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    director_name: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    onec_manager_name: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    extra_properties: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    manager_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)

    @hybrid_property
    def participates_in_motivation(self) -> bool:
        return bool(self.is_promo or self.is_motivation)

    @participates_in_motivation.expression
    def participates_in_motivation(cls):
        return cls.is_promo.is_(True) | cls.is_motivation.is_(True)


class Realization(Base, TimestampMixin):
    __tablename__ = "realization"
    __table_args__ = (
        UniqueConstraint("source_id", "onec_ref", "line_number", name="uq_realization_line"),
        Index("ix_realization_cp_date", "counterparty_id", "doc_date"),
        Index("ix_realization_nom_date", "nomenclature_id", "doc_date"),
        Index("ix_realization_warehouse", "warehouse"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    source_id: Mapped[str] = mapped_column(String(32), index=True)
    onec_ref: Mapped[str] = mapped_column(String(64))
    line_number: Mapped[int] = mapped_column(Integer, default=1)
    doc_date: Mapped[date] = mapped_column(Date, index=True)
    doc_number: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    counterparty_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("counterparty.id"), nullable=True
    )
    nomenclature_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("nomenclature.id"), nullable=True
    )
    counterparty_onec_ref: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    nomenclature_onec_ref: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    price: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    warehouse: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    ignore_turnover: Mapped[bool] = mapped_column(Boolean, default=False)
    series: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)


class ReturnDoc(Base, TimestampMixin):
    __tablename__ = "return_doc"
    __table_args__ = (
        UniqueConstraint("source_id", "onec_ref", "line_number", name="uq_return_line"),
        Index("ix_return_cp_date", "counterparty_id", "doc_date"),
        Index("ix_return_nom_date", "nomenclature_id", "doc_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    source_id: Mapped[str] = mapped_column(String(32), index=True)
    onec_ref: Mapped[str] = mapped_column(String(64))
    line_number: Mapped[int] = mapped_column(Integer, default=1)
    doc_date: Mapped[date] = mapped_column(Date, index=True)
    doc_number: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    counterparty_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("counterparty.id"), nullable=True
    )
    nomenclature_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("nomenclature.id"), nullable=True
    )
    counterparty_onec_ref: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    nomenclature_onec_ref: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    price: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    warehouse: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    ignore_turnover: Mapped[bool] = mapped_column(Boolean, default=False)
    series: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)


class ClientOrder(Base, TimestampMixin):
    __tablename__ = "client_order"
    __table_args__ = (UniqueConstraint("source_id", "onec_ref", "line_number", name="uq_client_order_line"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    source_id: Mapped[str] = mapped_column(String(32), index=True)
    onec_ref: Mapped[str] = mapped_column(String(64))
    line_number: Mapped[int] = mapped_column(Integer, default=1)
    doc_date: Mapped[date] = mapped_column(Date, index=True)
    doc_number: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    counterparty_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("counterparty.id"), nullable=True
    )
    nomenclature_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("nomenclature.id"), nullable=True
    )
    counterparty_onec_ref: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    nomenclature_onec_ref: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    target_warehouse: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    target_counterparty_onec_ref: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    price: Mapped[Optional[Decimal]] = mapped_column(Numeric(18, 4), nullable=True)
    amount: Mapped[Optional[Decimal]] = mapped_column(Numeric(18, 4), nullable=True)
    series: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)


class ProductionReceipt(Base, TimestampMixin):
    __tablename__ = "production_receipt"
    __table_args__ = (UniqueConstraint("source_id", "onec_ref", "line_number", name="uq_production_receipt_line"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    source_id: Mapped[str] = mapped_column(String(32), index=True)
    onec_ref: Mapped[str] = mapped_column(String(64))
    line_number: Mapped[int] = mapped_column(Integer, default=1)
    doc_date: Mapped[date] = mapped_column(Date, index=True)
    nomenclature_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("nomenclature.id"), nullable=True
    )
    nomenclature_onec_ref: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    series: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    client_order_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("client_order.id"), nullable=True
    )
    client_order_onec_ref: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    doc_number: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    doc_type: Mapped[str] = mapped_column(String(64), default="production")
    quantity: Mapped[Optional[Decimal]] = mapped_column(Numeric(18, 4), nullable=True)
    price: Mapped[Optional[Decimal]] = mapped_column(Numeric(18, 4), nullable=True)
    amount: Mapped[Optional[Decimal]] = mapped_column(Numeric(18, 4), nullable=True)


class UploadLog(Base, TimestampMixin):
    __tablename__ = "upload_log"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    file_name: Mapped[str] = mapped_column(String(512))
    file_hash: Mapped[str] = mapped_column(String(128))
    upload_type: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32))
    processed_rows: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[Optional[list[Any]]] = mapped_column(JSON, nullable=True)
    period_year: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    period_month: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    stock_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    source_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)


class ClientSale(Base):
    __tablename__ = "client_sales"
    __table_args__ = (Index("ix_client_sales_period", "head_counterparty_id", "period_year", "period_month"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    upload_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("upload_log.id"), index=True)
    head_counterparty_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("counterparty.id"))
    article: Mapped[str] = mapped_column(String(128), index=True)
    shop: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    price: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    period_year: Mapped[int] = mapped_column(Integer)
    period_month: Mapped[int] = mapped_column(Integer)
    is_promo_motivation: Mapped[bool] = mapped_column(Boolean, default=False)


class ClientStock(Base):
    __tablename__ = "client_stocks"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    upload_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("upload_log.id"), index=True)
    head_counterparty_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("counterparty.id"))
    article: Mapped[str] = mapped_column(String(128), index=True)
    shop: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    stock_date: Mapped[date] = mapped_column(Date, index=True)


class ClientMotivationRule(Base):
    __tablename__ = "client_motivation_rules"

    counterparty_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("counterparty.id", ondelete="CASCADE"), primary_key=True
    )
    category: Mapped[str] = mapped_column(String(16))
    bonus: Mapped[Decimal] = mapped_column(Numeric(18, 2))


class MotivationClosedMonth(Base):
    __tablename__ = "motivation_closed_months"

    through_month: Mapped[date] = mapped_column(Date, primary_key=True)


class ClientMotivationRate(Base):
    __tablename__ = "client_motivation_rates"

    counterparty_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("counterparty.id", ondelete="CASCADE"), primary_key=True
    )
    effective_month: Mapped[date] = mapped_column(Date, primary_key=True)
    category: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    bonus: Mapped[Optional[Decimal]] = mapped_column(Numeric(18, 2), nullable=True)


class PromoMotivation(Base):
    __tablename__ = "promo_motivation"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    upload_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("upload_log.id"), index=True)
    counterparty_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("counterparty.id"))
    article: Mapped[str] = mapped_column(String(128), index=True)
    shop: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    stock_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)


class QuarterlyPlan(Base, TimestampMixin):
    __tablename__ = "quarterly_plan"
    __table_args__ = (UniqueConstraint("year", "quarter", "counterparty_id", name="uq_quarterly_plan"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    year: Mapped[int] = mapped_column(Integer)
    quarter: Mapped[int] = mapped_column(Integer)
    counterparty_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("counterparty.id"))
    plan_value: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0)
    manager_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)


class QuarterlyComment(Base):
    """История комментариев к итоговому квартальному отчёту (на экране — последний)."""

    __tablename__ = "quarterly_comment"
    __table_args__ = (Index("ix_quarterly_comment_cp_period", "counterparty_id", "year", "quarter"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    counterparty_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("counterparty.id"), index=True)
    year: Mapped[int] = mapped_column(Integer)
    quarter: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    author_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SyncState(Base, TimestampMixin):
    __tablename__ = "sync_state"
    __table_args__ = (UniqueConstraint("source_id", "entity", name="uq_sync_state"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    source_id: Mapped[str] = mapped_column(String(32))
    entity: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), default="idle")
    last_incremental_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_full_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    rows_synced: Mapped[int] = mapped_column(Integer, default=0)
    rows_done: Mapped[int] = mapped_column(Integer, default=0)
    rows_expected: Mapped[int] = mapped_column(Integer, default=0)
    since_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)


class ODataConnection(Base, TimestampMixin):
    """Admin-editable 1C OData connection (password stored encrypted)."""

    __tablename__ = "odata_connection"
    __table_args__ = (UniqueConstraint("source_id", name="uq_odata_connection_source"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    source_id: Mapped[str] = mapped_column(String(32), index=True)
    label: Mapped[str] = mapped_column(String(128), default="")
    base_url: Mapped[str] = mapped_column(String(1024), default="")
    username: Mapped[str] = mapped_column(String(255), default="")
    password_encrypted: Mapped[str] = mapped_column(Text, default="")
    verify_ssl: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class LlmSettings(Base, TimestampMixin):
    """Singleton admin settings for OpenAI-compatible LLM (API key encrypted)."""

    __tablename__ = "llm_settings"
    __table_args__ = (UniqueConstraint("slug", name="uq_llm_settings_slug"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    slug: Mapped[str] = mapped_column(String(32), default="default")
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    provider: Mapped[str] = mapped_column(String(64), default="openai_compatible")
    base_url: Mapped[str] = mapped_column(String(1024), default="https://api.openai.com/v1")
    model: Mapped[str] = mapped_column(String(128), default="gpt-4o-mini")
    api_key_encrypted: Mapped[str] = mapped_column(Text, default="")
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=20)
    advice_style: Mapped[str] = mapped_column(String(16), default="standard")


class SyncSchedule(Base, TimestampMixin):
    """Singleton admin settings for incremental auto-sync. Full sync stays manual."""

    __tablename__ = "sync_schedule"
    __table_args__ = (UniqueConstraint("slug", name="uq_sync_schedule_slug"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    slug: Mapped[str] = mapped_column(String(32), default="default")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    mode: Mapped[str] = mapped_column(String(16), default="interval")
    interval_minutes: Mapped[int] = mapped_column(Integer, default=15)
    run_at: Mapped[Optional[str]] = mapped_column(String(5), nullable=True)
    weekdays: Mapped[str] = mapped_column(String(32), default="0,1,2,3,4,5,6")
    last_dispatched_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class MailSettings(Base, TimestampMixin):
    """Singleton admin settings for weekly mail (SMTP password encrypted)."""

    __tablename__ = "mail_settings"
    __table_args__ = (UniqueConstraint("slug", name="uq_mail_settings_slug"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    slug: Mapped[str] = mapped_column(String(32), default="default")
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    smtp_host: Mapped[str] = mapped_column(String(255), default="")
    smtp_port: Mapped[int] = mapped_column(Integer, default=587)
    smtp_user: Mapped[str] = mapped_column(String(255), default="")
    smtp_password_encrypted: Mapped[str] = mapped_column(Text, default="")
    smtp_from: Mapped[str] = mapped_column(String(255), default="")
    use_tls: Mapped[bool] = mapped_column(Boolean, default=True)
    recipients: Mapped[str] = mapped_column(Text, default="")
    include_quarterly: Mapped[bool] = mapped_column(Boolean, default=True)
    include_behind: Mapped[bool] = mapped_column(Boolean, default=True)
    include_recommendations: Mapped[bool] = mapped_column(Boolean, default=False)


class ExternalAgent(Base, TimestampMixin):
    """API key for a third-party agent. Scope matches the linked user."""

    __tablename__ = "external_agent"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(128))
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), index=True)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    key_prefix: Mapped[str] = mapped_column(String(16))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)


class ExternalAgentCall(Base):
    __tablename__ = "external_agent_call"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    agent_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("external_agent.id"), index=True)
    tool: Mapped[str] = mapped_column(String(64), index=True)
    filters: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
