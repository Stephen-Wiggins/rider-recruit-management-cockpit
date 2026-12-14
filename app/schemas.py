from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

SensitivityLevel = Literal["L1", "L2", "L3"]
BranchType = Literal["slot", "policy", "minor_termination", "station_booking", "handoff"]
PolicyDocStatus = Literal["draft", "published", "archived"]
DraftStatus = Literal["draft", "pending_review", "published", "rejected"]
ExportFormat = Literal["csv", "xlsx"]


class ErrorBody(BaseModel):
    code: str
    message: str


class FilterOptionsResponse(BaseModel):
    channels: list[str]
    cities: list[str]
    stations: list[dict[str, str]]
    min_date: str | None
    max_date: str | None
    total_events: int


class KPISummary(BaseModel):
    leads_total: int
    ai_replied_total: int
    ai_reception_rate: float
    completed_total: int
    completion_rate: float
    ai_first_reply_avg_ms: float
    ai_first_reply_p95_ms: float
    booked_total: int
    interviewed_total: int
    booking_show_rate: float
    handoff_total: int
    handoff_rate: float
    hired_total: int
    hired_rate: float


class FunnelStage(BaseModel):
    stage: str
    label: str
    count: int
    rate_from_leads: float
    step_conversion_rate: float


class ChannelMetric(BaseModel):
    channel: str
    leads: int
    ai_replied: int
    completed: int
    booked: int
    interviewed: int
    hired: int
    completion_rate: float
    booking_show_rate: float
    hired_rate: float


class StationQuotaGap(BaseModel):
    station_id: str
    station_name: str
    city: str
    open_quota: int
    hired_count: int
    booked_count: int
    quota_gap: int
    fill_rate: float
    urgency: Literal["high", "medium", "normal"]


class ConcurrencyPoint(BaseModel):
    bucket: str
    peak_concurrent_sessions: int
    avg_concurrent_sessions: float
    design_capacity: int
    utilization_pct: float


class KnowledgeGapItem(BaseModel):
    topic: str
    miss_count: int
    share_pct: float


class QASummary(BaseModel):
    sampled_total: int
    violation_total: int
    violation_rate: float
    knowledge_gaps_top: list[KnowledgeGapItem]


class CockpitOverviewResponse(BaseModel):
    filters: dict[str, str | None]
    total_events_matched: int
    kpis: KPISummary
    funnel: list[FunnelStage]
    channels: list[ChannelMetric]
    stations_gap: list[StationQuotaGap]
    concurrency: list[ConcurrencyPoint]
    qa_summary: QASummary


class CollectionFieldConfig(BaseModel):
    key: str = Field(..., min_length=1, max_length=64)
    label: str = Field(..., min_length=1, max_length=64)
    required: bool = True
    sensitivity_level: SensitivityLevel = "L2"
    llm_visible: bool = True
    retention_days: int = Field(default=365, ge=7, le=3650)


class FlowNodeConfig(BaseModel):
    node_id: str = Field(..., min_length=1, max_length=64)
    label: str = Field(..., min_length=1, max_length=64)
    enabled: bool = True
    order: int = Field(..., ge=1, le=100)
    branch_type: BranchType = "slot"
    stop_immediately: bool = False


class PolicyDocConfig(BaseModel):
    doc_id: str = Field(..., min_length=1, max_length=64)
    city: str = Field(..., min_length=1, max_length=64)
    doc_name: str = Field(..., min_length=1, max_length=128)
    version: str = Field(..., min_length=1, max_length=32)
    format: Literal["markdown", "csv"] = "markdown"
    status: PolicyDocStatus = "published"
    content: str = Field(..., min_length=1)


class StationConfig(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    city: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=128)
    lat: float
    lng: float
    open_quota: int = Field(..., ge=0, le=10000)
    address: str = Field(..., min_length=1, max_length=256)
    virtual_phone: str = Field(..., min_length=4, max_length=32)
    active: bool = True


class StaffAccountConfig(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    username: str = Field(..., min_length=2, max_length=64)
    display_name: str = Field(..., min_length=1, max_length=64)
    role: Literal["admin", "ops_manager", "config_editor", "config_reviewer", "analyst", "auditor"]
    scopes: list[str]
    active: bool = True


class ConfigBundle(BaseModel):
    collection_fields: list[CollectionFieldConfig]
    flow_nodes: list[FlowNodeConfig]
    policy_docs: list[PolicyDocConfig]
    stations: list[StationConfig]
    staff_accounts: list[StaffAccountConfig]


class CreateDraftRequest(BaseModel):
    summary: str = Field(..., min_length=1, max_length=200)
    bundle: ConfigBundle


class ReviewDecisionRequest(BaseModel):
    comment: str = Field(default="Verified and approved.", max_length=300)


class ConfigDraftResponse(BaseModel):
    draft_id: str
    base_version: int
    status: DraftStatus
    summary: str
    created_by: str
    reviewed_by: str | None = None
    review_comment: str | None = None
    published_version: int | None = None
    diff: list[dict[str, Any]]
    bundle: ConfigBundle
    created_at: str
    updated_at: str


class ConfigVersionSummary(BaseModel):
    version_no: int
    summary: str
    created_by: str
    approved_by: str
    rollback_from_version: int | None = None
    published_at: str
    diff_count: int


class ConfigVersionDetail(ConfigVersionSummary):
    diff: list[dict[str, Any]]
    bundle: ConfigBundle


class Task1FieldPolicy(BaseModel):
    key: str
    label: str
    required: bool
    sensitivity_level: SensitivityLevel
    llm_visible: bool
    send_to_llm: bool
    llm_policy: Literal["ALLOW_SEND_TO_LLM", "FORBID_SEND_TO_LLM"]
    retention_days: int


class Task1ConfigExportResponse(BaseModel):
    contract_version: str = "v1"
    config_version: int
    published_at: str
    forbidden_llm_fields: list[str]
    collection_fields: list[Task1FieldPolicy]
    flow_nodes: list[FlowNodeConfig]
    policy_docs: list[PolicyDocConfig]
    stations: list[dict[str, Any]]


class OutboxEventResponse(BaseModel):
    id: str
    event_type: str
    target_service: str
    payload: dict[str, Any]
    signature: str
    created_at: str


class ExportRequest(BaseModel):
    format: ExportFormat = "csv"
    channel: str | None = None
    city: str | None = None
    station_id: str | None = None
    date_from: str | None = None
    date_to: str | None = None


class ExportAuditResponse(BaseModel):
    export_id: str
    actor: str
    format: ExportFormat
    filters: dict[str, str | None]
    row_count: int
    watermark_text: str
    sha256: str
    created_at: str


class SeedEventsRequest(BaseModel):
    count: int = Field(default=12000, ge=100, le=50000)
    reset: bool = True
    seed: int = 20261215


class VaultTokenizeRequest(BaseModel):
    type: Literal["name", "phone", "id_card", "bank_card"]
    value: str = Field(..., min_length=1, max_length=128)


class VaultTokenizeResponse(BaseModel):
    token: str
    masked: str


class VaultDetokenizeRequest(BaseModel):
    token: str = Field(..., min_length=4, max_length=128)
    reason: str = Field(..., min_length=2, max_length=200)


class VaultDetokenizeResponse(BaseModel):
    token: str
    value: str
    audit_id: str
