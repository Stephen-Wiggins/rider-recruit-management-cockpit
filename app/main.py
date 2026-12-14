from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, select

from app.auth import StaffAuthError, StaffPrincipal, authenticate_staff_authorization, mint_staff_jwt
from app.config import settings
from app.config_service import (
    ConfigWorkflowError,
    approve_and_publish_draft,
    build_task1_export,
    create_draft,
    diff_two_versions,
    get_active_bundle,
    get_latest_version_row,
    get_version_detail,
    list_drafts,
    list_outbox_events,
    list_versions,
    rebase_draft,
    reject_draft,
    rollback_to_version,
    submit_draft,
)
from app.db import DatabaseManager, RecruitmentEventRow, utc_now_iso
from app.exporter import export_cockpit_report, list_export_audits
from app.metrics import get_cockpit_overview, query_filter_options
from app.schemas import (
    CockpitOverviewResponse,
    ConfigBundle,
    ConfigDraftResponse,
    ConfigVersionDetail,
    ConfigVersionSummary,
    CreateDraftRequest,
    ExportAuditResponse,
    ExportRequest,
    FilterOptionsResponse,
    OutboxEventResponse,
    ReviewDecisionRequest,
    SeedEventsRequest,
    Task1ConfigExportResponse,
    VaultDetokenizeRequest,
    VaultDetokenizeResponse,
    VaultTokenizeRequest,
    VaultTokenizeResponse,
)
from app.seed_data import ensure_initial_config, generate_synthetic_events

db = DatabaseManager(
    database_url=settings.database_url,
    require_postgres=settings.require_postgres,
    redis_url=settings.redis_url,
)

# Contract v1 Mock Vault (Task 5 stub for standalone verification)
_vault_records: dict[str, dict[str, str]] = {}
_vault_audits: list[dict[str, str]] = []


def _bootstrap_db() -> None:
    with db.session() as session:
        ensure_initial_config(session)
        existing_events = session.scalar(select(func.count(RecruitmentEventRow.id))) or 0
        if existing_events == 0 and settings.auto_seed_events > 0:
            generate_synthetic_events(session, target_events=settings.auto_seed_events, reset=False)


@asynccontextmanager
async def lifespan(_: FastAPI):
    _bootstrap_db()
    yield


app = FastAPI(
    title="Rider Recruit Management Cockpit & Config Console (Task 4/5 - Contract v1)",
    version="1.0.0",
    description=(
        "Task 4/5 of Rider Recruit Agent Platform: Aggregate-only Zero-PII Management Cockpit "
        "(7 core KPIs, 5 filterable panels, >=10k synthetic events, watermarked CSV/Excel export) "
        "and Dual-Approval Config Console (5 domains, diff, one-click rollback, Task 1 JSON contract export)."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ContractError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message


@app.exception_handler(ContractError)
async def handle_contract_error(_: Request, exc: ContractError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "message": exc.message})


@app.exception_handler(StaffAuthError)
async def handle_staff_auth_error(_: Request, exc: StaffAuthError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "message": exc.message})


@app.exception_handler(ConfigWorkflowError)
async def handle_workflow_error(_: Request, exc: ConfigWorkflowError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "message": exc.message})


@app.exception_handler(HTTPException)
async def handle_http_error(_: Request, exc: HTTPException) -> JSONResponse:
    if isinstance(exc.detail, dict) and "code" in exc.detail and "message" in exc.detail:
        payload = exc.detail
    else:
        payload = {"code": f"HTTP_{exc.status_code}", "message": str(exc.detail)}
    return JSONResponse(status_code=exc.status_code, content=payload)


@app.exception_handler(RequestValidationError)
async def handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"code": "VALIDATION_ERROR", "message": str(exc.errors())})


def require_staff_scope(required_scope: str):
    def _dep(authorization: str | None = Header(default=None, alias="Authorization")) -> StaffPrincipal:
        return authenticate_staff_authorization(
            authorization=authorization,
            required_scope=required_scope,
            cfg=settings,
        )

    return _dep


@app.get("/healthz", tags=["system"])
def healthz() -> dict[str, Any]:
    with db.session() as session:
        total_events = session.scalar(select(func.count(RecruitmentEventRow.id))) or 0
        latest_ver = get_latest_version_row(session).version_no
    return {
        "status": "ok",
        "contract_version": "v1",
        "postgres_enabled": db.postgres_enabled,
        "redis_enabled": db.redis_enabled,
        "total_events": int(total_events),
        "active_config_version": latest_ver,
    }


@app.get("/api/v1/auth/me", tags=["auth"])
def auth_me(authorization: str | None = Header(default=None, alias="Authorization")) -> dict[str, Any]:
    """Verify any Staff Bearer JWT (dev or production) and return authenticated principal claims."""
    principal = authenticate_staff_authorization(authorization=authorization, required_scope=None, cfg=settings)
    return {
        "sub": principal.sub,
        "role": principal.role,
        "scopes": list(principal.scopes),
        "auth_mode": principal.auth_mode,
        "app_env": settings.app_env,
    }


@app.post("/api/v1/auth/dev-token", tags=["auth-dev"])
def issue_dev_persona_token(
    persona: str = Query(default="ops_admin", pattern="^(ops_admin|cfg_editor_1|cfg_reviewer_2|data_analyst)$"),
) -> dict[str, Any]:
    """Dev-only HS256 JWT issuer for interactive PC UI persona switching (HARD-DISABLED in production)."""
    if settings.app_env.lower() == "production":
        raise ContractError(404, "DEV_AUTH_DISABLED", "Dev token endpoint is disabled in production.")
    personas: dict[str, tuple[str, list[str]]] = {
        "ops_admin": (
            "admin",
            [
                "cockpit:read",
                "cockpit:export",
                "config:read",
                "config:write",
                "config:approve",
                "config:rollback",
                "events:read",
                "vault:detokenize",
            ],
        ),
        "cfg_editor_1": ("config_editor", ["cockpit:read", "config:read", "config:write"]),
        "cfg_reviewer_2": (
            "config_reviewer",
            ["cockpit:read", "cockpit:export", "config:read", "config:approve", "config:rollback", "events:read"],
        ),
        "data_analyst": ("analyst", ["cockpit:read", "cockpit:export"]),
    }
    role, scopes = personas[persona]
    token = mint_staff_jwt(sub=persona, role=role, scopes=scopes)
    return {"sub": persona, "role": role, "scopes": scopes, "access_token": token, "token_type": "Bearer"}


# ---------------------- COCKPIT (AGGREGATE ONLY, ZERO-PII) ----------------------


@app.get("/api/v1/cockpit/filters", response_model=FilterOptionsResponse, tags=["cockpit"])
def cockpit_filters(_: StaffPrincipal = Depends(require_staff_scope("cockpit:read"))) -> FilterOptionsResponse:
    with db.session() as session:
        _, bundle = get_active_bundle(session)
        return query_filter_options(session, bundle)


@app.get("/api/v1/cockpit/overview", response_model=CockpitOverviewResponse, tags=["cockpit"])
def cockpit_overview(
    channel: str | None = None,
    city: str | None = None,
    station_id: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    _: StaffPrincipal = Depends(require_staff_scope("cockpit:read")),
) -> CockpitOverviewResponse:
    with db.session() as session:
        _, bundle = get_active_bundle(session)
        return get_cockpit_overview(
            session,
            bundle,
            channel=channel,
            city=city,
            station_id=station_id,
            date_from=date_from,
            date_to=date_to,
        )


@app.post("/api/v1/cockpit/seed-events", tags=["cockpit"])
def seed_events_endpoint(
    req: SeedEventsRequest,
    _: StaffPrincipal = Depends(require_staff_scope("config:write")),
) -> dict[str, Any]:
    with db.session() as session:
        stats = generate_synthetic_events(session, target_events=req.count, seed=req.seed, reset=req.reset)
        return {"status": "ok", **stats}


@app.post("/api/v1/cockpit/export", tags=["cockpit"])
def export_report(
    req: ExportRequest,
    principal: StaffPrincipal = Depends(require_staff_scope("cockpit:export")),
) -> Response:
    with db.session() as session:
        _, bundle = get_active_bundle(session)
        overview = get_cockpit_overview(
            session,
            bundle,
            channel=req.channel,
            city=req.city,
            station_id=req.station_id,
            date_from=req.date_from,
            date_to=req.date_to,
        )
        content_bytes, media_type, filename, audit = export_cockpit_report(
            session, overview, fmt=req.format, actor=principal.sub
        )
        return Response(
            content=content_bytes,
            media_type=media_type,
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Export-Id": audit.export_id,
                "X-Export-Sha256": audit.sha256,
                "X-Watermark": audit.watermark_text,
            },
        )


@app.get("/api/v1/cockpit/exports", response_model=list[ExportAuditResponse], tags=["cockpit"])
def get_export_audits(_: StaffPrincipal = Depends(require_staff_scope("cockpit:read"))) -> list[ExportAuditResponse]:
    with db.session() as session:
        return list_export_audits(session)


# ---------------------- CONFIG CONSOLE & DUAL-APPROVAL WORKFLOW ----------------------


@app.get("/api/v1/config/current", response_model=ConfigVersionDetail, tags=["config"])
def get_current_config(_: StaffPrincipal = Depends(require_staff_scope("config:read"))) -> ConfigVersionDetail:
    with db.session() as session:
        latest = get_latest_version_row(session)
        return get_version_detail(session, latest.version_no)


@app.get("/api/v1/config/versions", response_model=list[ConfigVersionSummary], tags=["config"])
def get_config_versions(_: StaffPrincipal = Depends(require_staff_scope("config:read"))) -> list[ConfigVersionSummary]:
    with db.session() as session:
        return list_versions(session)


@app.get("/api/v1/config/versions/{version_no}", response_model=ConfigVersionDetail, tags=["config"])
def get_config_version_by_no(
    version_no: int,
    _: StaffPrincipal = Depends(require_staff_scope("config:read")),
) -> ConfigVersionDetail:
    with db.session() as session:
        return get_version_detail(session, version_no)


@app.get("/api/v1/config/diff", tags=["config"])
def get_config_diff(
    from_version: int = Query(..., ge=1),
    to_version: int = Query(..., ge=1),
    _: StaffPrincipal = Depends(require_staff_scope("config:read")),
) -> dict[str, Any]:
    with db.session() as session:
        return diff_two_versions(session, from_version, to_version)


@app.get("/api/v1/config/drafts", response_model=list[ConfigDraftResponse], tags=["config"])
def get_drafts(_: StaffPrincipal = Depends(require_staff_scope("config:read"))) -> list[ConfigDraftResponse]:
    with db.session() as session:
        return list_drafts(session)


@app.post("/api/v1/config/drafts", response_model=ConfigDraftResponse, tags=["config"])
def create_config_draft(
    req: CreateDraftRequest,
    principal: StaffPrincipal = Depends(require_staff_scope("config:write")),
) -> ConfigDraftResponse:
    with db.session() as session:
        return create_draft(session, req, actor=principal.sub)


@app.post("/api/v1/config/drafts/{draft_id}/submit", response_model=ConfigDraftResponse, tags=["config"])
def submit_config_draft(
    draft_id: str,
    principal: StaffPrincipal = Depends(require_staff_scope("config:write")),
) -> ConfigDraftResponse:
    with db.session() as session:
        return submit_draft(session, draft_id, actor=principal.sub)


@app.post("/api/v1/config/drafts/{draft_id}/rebase", response_model=ConfigDraftResponse, tags=["config"])
def rebase_config_draft(
    draft_id: str,
    bundle: ConfigBundle | None = None,
    principal: StaffPrincipal = Depends(require_staff_scope("config:write")),
) -> ConfigDraftResponse:
    with db.session() as session:
        return rebase_draft(session, draft_id, actor=principal.sub, bundle=bundle)


@app.post("/api/v1/config/drafts/{draft_id}/approve", tags=["config"])
def approve_config_draft(
    draft_id: str,
    req: ReviewDecisionRequest,
    principal: StaffPrincipal = Depends(require_staff_scope("config:approve")),
) -> dict[str, Any]:
    with db.session() as session:
        draft, version = approve_and_publish_draft(session, draft_id, reviewer=principal.sub, comment=req.comment)
        return {"draft": draft.model_dump(), "published_version": version.model_dump()}


@app.post("/api/v1/config/drafts/{draft_id}/reject", response_model=ConfigDraftResponse, tags=["config"])
def reject_config_draft(
    draft_id: str,
    req: ReviewDecisionRequest,
    principal: StaffPrincipal = Depends(require_staff_scope("config:approve")),
) -> ConfigDraftResponse:
    with db.session() as session:
        return reject_draft(session, draft_id, reviewer=principal.sub, comment=req.comment)


@app.post("/api/v1/config/versions/{version_no}/rollback", response_model=ConfigVersionDetail, tags=["config"])
def rollback_config_version(
    version_no: int,
    req: ReviewDecisionRequest,
    principal: StaffPrincipal = Depends(require_staff_scope("config:rollback")),
) -> ConfigVersionDetail:
    with db.session() as session:
        return rollback_to_version(session, target_version_no=version_no, actor=principal.sub, reason=req.comment)


@app.get("/api/v1/config/task1-export", response_model=Task1ConfigExportResponse, tags=["config-contract"])
def export_config_for_task1(
    _: StaffPrincipal = Depends(require_staff_scope("config:read")),
) -> Task1ConfigExportResponse:
    """Contract v1 export for Task 1 Agent Engine (marks llm_visible=false fields as FORBID_SEND_TO_LLM)."""
    with db.session() as session:
        latest = get_latest_version_row(session)
        return build_task1_export(latest)


@app.get("/api/v1/events/outbox", response_model=list[OutboxEventResponse], tags=["events"])
def list_outbox(_: StaffPrincipal = Depends(require_staff_scope("events:read"))) -> list[OutboxEventResponse]:
    with db.session() as session:
        return list_outbox_events(session)


# ---------------------- SHARED CONTRACT v1 MOCK VAULT ----------------------


@app.post("/api/v1/vault/tokenize", response_model=VaultTokenizeResponse, tags=["vault-mock"])
def vault_tokenize(req: VaultTokenizeRequest) -> VaultTokenizeResponse:
    val = req.value.strip()
    tok = f"tok_{req.type}_{uuid.uuid4().hex[:12]}"
    if req.type == "phone" and len(val) >= 7:
        masked = f"{val[:3]}****{val[-4:]}"
    elif req.type == "name":
        masked = f"{val[0]}**" if val else "*"
    else:
        masked = f"{val[:3]}****{val[-2:]}" if len(val) >= 6 else "****"
    _vault_records[tok] = {"type": req.type, "value": val, "masked": masked}
    return VaultTokenizeResponse(token=tok, masked=masked)


@app.post("/api/v1/vault/detokenize", response_model=VaultDetokenizeResponse, tags=["vault-mock"])
def vault_detokenize(
    req: VaultDetokenizeRequest,
    principal: StaffPrincipal = Depends(require_staff_scope("vault:detokenize")),
) -> VaultDetokenizeResponse:
    rec = _vault_records.get(req.token)
    if not rec:
        raise ContractError(404, "TOKEN_NOT_FOUND", "Vault token not found.")
    audit_id = f"aud_{uuid.uuid4().hex[:10]}"
    _vault_audits.append(
        {"audit_id": audit_id, "token": req.token, "reason": req.reason, "actor": principal.sub, "at": utc_now_iso()}
    )
    return VaultDetokenizeResponse(token=req.token, value=rec["value"], audit_id=audit_id)
