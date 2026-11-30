from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, computed_field, field_validator, model_validator

from app.constants import SYNC_DATE_FILTER_ENTITIES


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    expires_in: int
    token_type: str = "bearer"
    must_change_password: bool = False


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8)


class UserOut(BaseModel):
    id: UUID
    email: EmailStr
    role: str
    region: Optional[str] = None
    full_name: Optional[str] = None
    active: bool
    password_changed_at: Optional[datetime] = None
    must_change_password: bool = False

    model_config = {"from_attributes": True}


class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8)
    role: str
    region: Optional[str] = None
    full_name: Optional[str] = None


class UserUpdate(BaseModel):
    role: Optional[str] = None
    region: Optional[str] = None
    full_name: Optional[str] = None
    active: Optional[bool] = None
    password: Optional[str] = Field(default=None, min_length=8)


class AuditLogOut(BaseModel):
    id: UUID
    user_id: Optional[UUID] = None
    user_email: Optional[str] = None
    action: str
    entity_type: Optional[str] = None
    entity_id: Optional[str] = None
    details: Optional[dict[str, Any]] = None
    created_at: datetime

    model_config = {"from_attributes": True}


class CounterpartyManagerUpdate(BaseModel):
    manager_id: Optional[UUID] = None


class CounterpartyManagerBulk(BaseModel):
    counterparty_ids: list[UUID]
    manager_id: Optional[UUID] = None


class UploadErrorItem(BaseModel):
    row: int
    field: str
    message: str
    file_name: Optional[str] = None
    counterparty: Optional[str] = None


class UploadResponse(BaseModel):
    upload_id: UUID
    status: str
    processed_rows: int
    errors: list[UploadErrorItem] = []


class UploadPreviewResponse(BaseModel):
    status: str
    total_rows: int
    valid_rows: int
    error_count: int
    errors: list[UploadErrorItem] = []
    sample_rows: list[dict[str, Any]] = []


class UploadFilePreview(BaseModel):
    file_name: str
    upload_type: str
    status: str
    has_file: bool
    has_errors: bool = False
    errors: list[UploadErrorItem] = []
    columns: list[str] = []
    rows: list[dict[str, Any]] = []
    total_rows: int = 0
    shown_rows: int = 0
    created_at: Optional[datetime] = None


class UploadLogOut(BaseModel):
    id: UUID
    file_name: str
    upload_type: str
    status: str
    processed_rows: int
    error_count: int
    period_year: Optional[int] = None
    period_month: Optional[int] = None
    stock_date: Optional[date] = None
    source_id: Optional[str] = None
    created_at: Optional[datetime] = None
    user_email: Optional[str] = None
    has_file: bool = False
    has_errors: bool = False


class UploadListResponse(BaseModel):
    items: list[UploadLogOut]
    total: int


class UploadDeleteResponse(BaseModel):
    removed_sales: int
    removed_stocks: int
    removed_promo: int


class UploadBulkDeleteResponse(BaseModel):
    removed_uploads: int
    removed_sales: int
    removed_stocks: int
    removed_promo: int


class SourceClearResponse(BaseModel):
    source_id: str
    removed_uploads: int
    removed_sales: int
    removed_stocks: int
    removed_promo: int
    removed_quarterly_plans: int
    removed_quarterly_comments: int
    removed_production_receipts: int
    removed_realizations: int
    removed_returns: int
    removed_orders: int
    removed_counterparties: int
    removed_nomenclature: int
    removed_series_barcodes: int = 0
    removed_sync_states: int


class ManualUploadRowIn(BaseModel):
    counterparty: str = Field(min_length=1, max_length=512)
    article: str = Field(min_length=1, max_length=128)
    shop: Optional[str] = Field(default=None, max_length=255)
    quantity: Decimal
    price: Optional[Decimal] = None

    @field_validator("shop", mode="before")
    @classmethod
    def blank_shop(cls, value: object) -> object:
        if value in ("", None):
            return None
        return value


class ManualUploadRequest(BaseModel):
    upload_type: str
    source_id: Optional[str] = None
    period_year: Optional[int] = Field(default=None, ge=2000, le=2100)
    period_month: Optional[int] = Field(default=None, ge=1, le=12)
    stock_date: Optional[date] = None
    rows: list[ManualUploadRowIn] = Field(min_length=1, max_length=500)


class MotivationItem(BaseModel):
    article: str
    price: Decimal
    quantity: Decimal
    grade: str
    bonus_per_unit: Decimal
    total_bonus: Decimal
    is_promo_motivation: bool = False
    name: Optional[str] = None
    lts: Optional[str] = None
    lts_date: Optional[str] = None
    counterparty: Optional[str] = None
    counterparty_id: Optional[UUID] = None
    cost_amount: Decimal = Decimal(0)
    calculated_unit: Optional[Decimal] = None
    calculated_amount: Optional[Decimal] = None
    difference_percent: Optional[Decimal] = None


class MotivationClientRow(BaseModel):
    counterparty_id: UUID
    counterparty: str
    quantity: Decimal
    lines: int
    total_bonus: Decimal
    total_cost: Decimal = Decimal(0)
    total_calculated_cost: Decimal = Decimal(0)
    difference_percent: Optional[Decimal] = None


class MotivationGroup(BaseModel):
    grade: str
    bonus_per_unit: Decimal
    items: list[MotivationItem]
    quantity: Decimal = Decimal(0)
    total_bonus: Decimal = Decimal(0)
    total_cost: Decimal = Decimal(0)
    total_calculated_cost: Decimal = Decimal(0)
    difference_percent: Optional[Decimal] = None


class MotivationClientReport(BaseModel):
    counterparty: str
    counterparty_id: UUID
    items: list[MotivationItem] = []
    groups: list[MotivationGroup] = []
    total_bonus: Decimal = Decimal(0)
    total_cost: Decimal = Decimal(0)
    total_calculated_cost: Decimal = Decimal(0)
    difference_percent: Optional[Decimal] = None


class MotivationReport(BaseModel):
    counterparty: str
    period: str
    items: list[MotivationItem]
    total_bonus: Decimal
    counterparty_id: Optional[UUID] = None
    clients: list[MotivationClientRow] = []
    groups: list[MotivationGroup] = []
    client_reports: list[MotivationClientReport] = []
    total_cost: Decimal = Decimal(0)
    total_calculated_cost: Decimal = Decimal(0)
    difference_percent: Optional[Decimal] = None


class TurnoverRow(BaseModel):
    counterparty: Optional[str] = None
    dimension: Optional[str] = None
    work_type: Optional[str] = None
    work_type_percent: Optional[Decimal] = None
    sales: Decimal
    stock_begin: Decimal
    stock_end: Decimal
    stock_avg: Decimal
    turnover_percent: Decimal
    proposal: Optional[Decimal] = None


class TurnoverReport(BaseModel):
    period: str
    view: str
    data: list[TurnoverRow]


class QuarterlyClientRow(BaseModel):
    counterparty: str
    counterparty_id: UUID
    plan: Decimal
    fact: Decimal
    percent: Decimal
    dynamics: Optional[Decimal] = None
    dynamics_trend: Optional[str] = None
    manager_id: Optional[UUID] = None
    manager_name: Optional[str] = None
    work_type: Optional[str] = None
    work_type_label: Optional[str] = None
    work_type_percent: Optional[Decimal] = None


class QuarterlySlice(BaseModel):
    name: str
    clients: int
    fulfilled: int
    percent: Decimal


class QuarterlyPlansReport(BaseModel):
    year: int
    quarter: int
    clients: list[QuarterlyClientRow]
    slices: list[QuarterlySlice] = []


class QuarterlyWeeklyRow(BaseModel):
    week_index: int
    week_start: date
    week_end: date
    days: int
    plan: Decimal
    fact: Decimal
    percent: Decimal
    is_current: bool


class QuarterlyWeeklyReport(BaseModel):
    year: int
    quarter: int
    plan_total: Decimal = Decimal(0)
    weeks: list[QuarterlyWeeklyRow] = []


class SyncStateOut(BaseModel):
    source_id: str
    entity: str
    status: str
    last_incremental_at: Optional[datetime] = None
    last_full_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    last_error: Optional[str] = None
    rows_synced: int
    rows_done: int = 0
    rows_expected: int = 0
    since_date: Optional[date] = None

    model_config = {"from_attributes": True}

    @computed_field
    @property
    def date_filter(self) -> bool:
        return self.entity in SYNC_DATE_FILTER_ENTITIES


class SyncSinceUpdate(BaseModel):
    source_id: str
    entity: str
    since_date: Optional[date] = None


class SyncRunItem(BaseModel):
    source_id: str
    entity: str


class SyncRunRequest(BaseModel):
    items: list[SyncRunItem] = []


class RecommendationItem(BaseModel):
    type: str
    severity: str
    counterparty: Optional[str] = None
    article: Optional[str] = None
    message: str
    details: dict[str, Any] = {}
    llm_comment: Optional[str] = None
    title: str = ""
    action: str = ""
    score: int = 0


class LlmReportOut(BaseModel):
    headline: str = ""
    situation: str = ""
    notes: dict[str, str] = {}


class RecommendationsResponse(BaseModel):
    generated_at: datetime
    items: list[RecommendationItem]
    llm_status: str = "off"
    llm_error: Optional[str] = None
    summary: str = ""
    llm_report: Optional[LlmReportOut] = None
    llm_snapshot: Optional[str] = None


class CbrRatePoint(BaseModel):
    date: date
    rate: Decimal


class CbrRateItem(BaseModel):
    code: str
    name: str
    rate: Decimal
    change_percent: Optional[Decimal] = None
    history: list[CbrRatePoint] = []


class CbrRatesResponse(BaseModel):
    as_of: Optional[date] = None
    status: str
    source: str = "cbr"
    items: list[CbrRateItem] = []


class HealthODataItem(BaseModel):
    source_id: str
    label: str
    status: str


class HealthResponse(BaseModel):
    status: str
    database: str
    redis: str
    odata: list[HealthODataItem] = []


class QuarterlyPlanUpsert(BaseModel):
    year: int
    quarter: int = Field(ge=1, le=4)
    counterparty_id: UUID
    plan_value: Decimal
    manager_id: Optional[UUID] = None


class QuarterlyPlanBulkItem(BaseModel):
    counterparty_id: UUID
    plan_value: Decimal
    manager_id: Optional[UUID] = None


class QuarterlyPlanBulk(BaseModel):
    year: int
    quarter: int = Field(ge=1, le=4)
    items: list[QuarterlyPlanBulkItem]


class QuarterlyCommentCreate(BaseModel):
    year: int
    quarter: int = Field(ge=1, le=4)
    counterparty_id: UUID
    text: str = Field(min_length=1, max_length=4000)


class QuarterlyCommentOut(BaseModel):
    id: UUID
    counterparty_id: UUID
    year: int
    quarter: int
    text: str
    created_at: datetime
    author_name: Optional[str] = None

    model_config = {"from_attributes": True}


class DigestRunRequest(BaseModel):
    year: int
    quarter: int = Field(ge=1, le=4)
    send: bool = False


class ODataConnectionOut(BaseModel):
    source_id: str
    label: str
    base_url: str
    username: str
    password_set: bool
    verify_ssl: bool
    enabled: bool
    updated_at: Optional[str] = None


class ODataSourcePublic(BaseModel):
    source_id: str
    label: str
    enabled: bool


class ODataConnectionCreate(BaseModel):
    label: str = Field(min_length=1, max_length=128)
    base_url: str = ""
    username: str = ""
    password: Optional[str] = None
    verify_ssl: bool = False
    enabled: bool = False


class ODataConnectionUpdate(BaseModel):
    base_url: str
    username: str
    password: Optional[str] = None  # omit or empty = keep existing
    verify_ssl: bool = False
    enabled: bool = True
    label: Optional[str] = None


class LlmSettingsOut(BaseModel):
    enabled: bool
    provider: str
    base_url: str
    model: str
    api_key_set: bool
    timeout_seconds: int
    advice_style: str = "standard"
    updated_at: Optional[str] = None


class LlmSettingsUpdate(BaseModel):
    enabled: bool = False
    provider: Optional[str] = None
    base_url: str
    model: str
    api_key: Optional[str] = None  # omit or empty = keep existing
    timeout_seconds: int = Field(default=20, ge=5, le=120)
    advice_style: str = "standard"


class LlmSettingsTestRequest(BaseModel):
    provider: Optional[str] = None
    base_url: Optional[str] = None
    model: Optional[str] = None
    api_key: Optional[str] = None
    timeout_seconds: Optional[int] = Field(default=None, ge=5, le=120)


class MailSettingsOut(BaseModel):
    enabled: bool
    smtp_host: str
    smtp_port: int
    smtp_user: str
    password_set: bool
    smtp_from: str
    use_tls: bool
    recipients: str
    include_quarterly: bool
    include_behind: bool
    include_recommendations: bool
    updated_at: Optional[str] = None


class MailSettingsUpdate(BaseModel):
    enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_user: str = ""
    smtp_password: Optional[str] = None
    smtp_from: str = ""
    use_tls: bool = True
    recipients: str = ""
    include_quarterly: bool = True
    include_behind: bool = True
    include_recommendations: bool = False


class SyncScheduleOut(BaseModel):
    enabled: bool
    mode: str
    interval_minutes: int
    run_at: str
    weekdays: list[int]
    timezone: str
    env_sync_enabled: bool
    updated_at: Optional[str] = None


class SyncScheduleUpdate(BaseModel):
    enabled: bool = True
    mode: Literal["interval", "at_time"] = "interval"
    interval_minutes: int = Field(default=15)
    run_at: Optional[str] = None
    weekdays: list[int] = Field(min_length=1, max_length=7)

    @field_validator("weekdays")
    @classmethod
    def weekdays_allowed(cls, value: list[int]) -> list[int]:
        from app.domain.sync_schedule import ALL_WEEKDAYS, parse_weekdays, serialize_weekdays

        cleaned = parse_weekdays(serialize_weekdays(value))
        if not cleaned or any(day not in ALL_WEEKDAYS for day in value):
            raise ValueError("Укажите хотя бы один день недели")
        return cleaned

    @model_validator(mode="after")
    def schedule_fields(self) -> "SyncScheduleUpdate":
        from app.domain.sync_schedule import ALLOWED_INTERVAL_MINUTES, MODE_AT_TIME, parse_run_at

        if self.mode == MODE_AT_TIME:
            parsed = parse_run_at(self.run_at)
            if not parsed:
                raise ValueError("Укажите время автосинхронизации")
            self.run_at = parsed
            return self
        if self.interval_minutes not in ALLOWED_INTERVAL_MINUTES:
            raise ValueError("Недопустимый интервал автосинхронизации")
        return self


class FactShipmentResult(BaseModel):
    counterparty_id: UUID
    counterparty: str
    year: int
    quarter: int
    fact_amount: Decimal
    fact_qty: Decimal = Decimal(0)
    excluded_illiquid_amount: Decimal


class FactShipmentList(BaseModel):
    year: int
    quarter: int
    items: list[FactShipmentResult]


class CounterpartyPromoUpdate(BaseModel):
    is_promo: bool


class CounterpartyPromoBulk(BaseModel):
    counterparty_ids: list[UUID]
    is_promo: bool = True
