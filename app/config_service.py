from __future__ import annotations

import hashlib
import hmac
import json
import threading
import uuid
from typing import Any

from sqlalchemy import desc, select, text
from sqlalchemy.orm import Session

from app.config import settings
from app.db import ConfigDraftRow, ConfigPublishLockRow, ConfigVersionRow, OutboxEventRow, utc_now_iso
from app.schemas import (
    ConfigBundle,
    ConfigDraftResponse,
    ConfigVersionDetail,
    ConfigVersionSummary,
    CreateDraftRequest,
    OutboxEventResponse,
    Task1ConfigExportResponse,
    Task1FieldPolicy,
)

# Process-level mutex paired with PostgreSQL transaction-scoped advisory + singleton lock row
_PUBLISH_LOCK = threading.RLock()
_PG_PUBLISH_ADVISORY_KEY = 18050001

_BUNDLE_SECTIONS: list[tuple[str, str]] = [
    ("collection_fields", "key"),
    ("flow_nodes", "node_id"),
    ("policy_docs", "doc_id"),
    ("stations", "id"),
    ("staff_accounts", "id"),
]


def _acquire_publish_lock(session: Session) -> None:
    """Serialize publish & rollback across processes BEFORE reading latest ConfigVersionRow."""
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _PG_PUBLISH_ADVISORY_KEY})
        lock_row = session.scalar(
            select(ConfigPublishLockRow).where(ConfigPublishLockRow.id == 1).with_for_update()
        )
        if lock_row is None:
            session.add(ConfigPublishLockRow(id=1, updated_at=utc_now_iso()))
            session.flush()
        else:
            lock_row.updated_at = utc_now_iso()


def _three_way_merge_bundles(
    base_bundle: ConfigBundle,
    latest_bundle: ConfigBundle,
    draft_bundle: ConfigBundle,
) -> tuple[ConfigBundle, list[dict[str, Any]]]:
    """Field-level 3-way merge preserving non-conflicting latest changes and flagging true conflicts."""
    base_d = base_bundle.model_dump()
    latest_d = latest_bundle.model_dump()
    draft_d = draft_bundle.model_dump()

    merged_d: dict[str, list[dict[str, Any]]] = {}
    conflicts: list[dict[str, Any]] = []

    for section, id_key in _BUNDLE_SECTIONS:
        base_map = {str(x[id_key]): x for x in base_d.get(section, [])}
        latest_list = latest_d.get(section, [])
        latest_map = {str(x[id_key]): x for x in latest_list}
        draft_list = draft_d.get(section, [])
        draft_map = {str(x[id_key]): x for x in draft_list}

        # Preserve ordering of latest items first, then any newly added draft items
        ordered_ids: list[str] = [str(x[id_key]) for x in latest_list]
        for x in draft_list:
            k = str(x[id_key])
            if k not in ordered_ids:
                ordered_ids.append(k)

        out_items: list[dict[str, Any]] = []
        for item_id in ordered_ids:
            b_item = base_map.get(item_id)
            l_item = latest_map.get(item_id)
            d_item = draft_map.get(item_id)

            # Case 1: Item added in draft only
            if b_item is None and l_item is None and d_item is not None:
                out_items.append(d_item)
                continue
            # Case 2: Item added in latest only
            if b_item is None and d_item is None and l_item is not None:
                out_items.append(l_item)
                continue
            # Case 3: Item added in BOTH latest and draft
            if b_item is None and l_item is not None and d_item is not None:
                if l_item == d_item:
                    out_items.append(l_item)
                else:
                    conflicts.append({"section": section, "item_id": item_id, "reason": "added_differently_in_both"})
                continue
            # Case 4: Item existed in base; check deletion
            if l_item is None and d_item is None:
                continue
            if l_item is None and d_item is not None:
                if d_item == b_item:
                    continue  # Deleted in latest, untouched in draft -> keep deletion
                conflicts.append({"section": section, "item_id": item_id, "reason": "deleted_in_latest_modified_in_draft"})
                continue
            if d_item is None and l_item is not None:
                if l_item == b_item:
                    continue  # Deleted in draft, untouched in latest -> apply deletion
                conflicts.append({"section": section, "item_id": item_id, "reason": "modified_in_latest_deleted_in_draft"})
                continue

            # Case 5: Present in base, latest, and draft -> merge field-by-field
            assert b_item is not None and l_item is not None and d_item is not None
            if d_item == b_item:
                out_items.append(l_item)  # Draft didn't touch this item -> keep latest!
                continue
            if l_item == b_item:
                out_items.append(d_item)  # Latest didn't touch this item -> apply draft!
                continue

            merged_item: dict[str, Any] = {}
            for fk in sorted(set(b_item) | set(l_item) | set(d_item)):
                bv, lv, dv = b_item.get(fk), l_item.get(fk), d_item.get(fk)
                if dv == bv:
                    merged_item[fk] = lv
                elif lv == bv or lv == dv:
                    merged_item[fk] = dv
                else:
                    conflicts.append(
                        {
                            "section": section,
                            "item_id": item_id,
                            "field": fk,
                            "base": bv,
                            "latest": lv,
                            "draft": dv,
                        }
                    )
                    merged_item[fk] = lv
            out_items.append(merged_item)

        merged_d[section] = out_items

    return ConfigBundle.model_validate(merged_d), conflicts


class ConfigWorkflowError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _hmac_sign(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hmac.new(
        settings.webhook_hmac_secret.encode("utf-8"),
        canonical.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def compute_bundle_diff(old_bundle: ConfigBundle, new_bundle: ConfigBundle) -> list[dict[str, Any]]:
    """Compute structured domain-level diff between two ConfigBundle snapshots."""
    diffs: list[dict[str, Any]] = []
    sections: list[tuple[str, str]] = [
        ("collection_fields", "key"),
        ("flow_nodes", "node_id"),
        ("policy_docs", "doc_id"),
        ("stations", "id"),
        ("staff_accounts", "id"),
    ]
    old_data = old_bundle.model_dump()
    new_data = new_bundle.model_dump()

    for section, id_key in sections:
        old_map = {str(item[id_key]): item for item in old_data.get(section, [])}
        new_map = {str(item[id_key]): item for item in new_data.get(section, [])}

        for k in sorted(set(old_map) | set(new_map)):
            if k not in old_map:
                diffs.append({"section": section, "item_id": k, "op": "added", "before": None, "after": new_map[k]})
            elif k not in new_map:
                diffs.append({"section": section, "item_id": k, "op": "removed", "before": old_map[k], "after": None})
            elif old_map[k] != new_map[k]:
                changed_fields = {
                    fk: {"before": old_map[k].get(fk), "after": new_map[k].get(fk)}
                    for fk in sorted(set(old_map[k]) | set(new_map[k]))
                    if old_map[k].get(fk) != new_map[k].get(fk)
                }
                diffs.append(
                    {
                        "section": section,
                        "item_id": k,
                        "op": "modified",
                        "changes": changed_fields,
                    }
                )
    return diffs


def get_latest_version_row(session: Session) -> ConfigVersionRow:
    stmt = select(ConfigVersionRow).order_by(desc(ConfigVersionRow.version_no)).limit(1)
    row = session.scalar(stmt)
    if row is None:
        raise ConfigWorkflowError(500, "CONFIG_NOT_INITIALIZED", "No published configuration version exists.")
    return row


def get_active_bundle(session: Session) -> tuple[ConfigVersionRow, ConfigBundle]:
    row = get_latest_version_row(session)
    return row, ConfigBundle.model_validate_json(row.bundle_json)


def build_task1_export(version_row: ConfigVersionRow) -> Task1ConfigExportResponse:
    bundle = ConfigBundle.model_validate_json(version_row.bundle_json)
    field_policies: list[Task1FieldPolicy] = []
    forbidden: list[str] = []
    for f in bundle.collection_fields:
        if not f.llm_visible:
            forbidden.append(f.key)
        field_policies.append(
            Task1FieldPolicy(
                key=f.key,
                label=f.label,
                required=f.required,
                sensitivity_level=f.sensitivity_level,
                llm_visible=f.llm_visible,
                send_to_llm=f.llm_visible,
                llm_policy="ALLOW_SEND_TO_LLM" if f.llm_visible else "FORBID_SEND_TO_LLM",
                retention_days=f.retention_days,
            )
        )
    return Task1ConfigExportResponse(
        contract_version="v1",
        config_version=version_row.version_no,
        published_at=version_row.published_at,
        forbidden_llm_fields=forbidden,
        collection_fields=field_policies,
        flow_nodes=sorted(bundle.flow_nodes, key=lambda n: n.order),
        policy_docs=[p for p in bundle.policy_docs if p.status == "published"],
        stations=[
            {
                "id": st.id,
                "city": st.city,
                "name": st.name,
                "lat": st.lat,
                "lng": st.lng,
                "open_quota": st.open_quota,
                "address": st.address,
                "virtual_phone": st.virtual_phone,
            }
            for st in bundle.stations
            if st.active
        ],
    )


def _emit_task1_outbox(session: Session, event_type: str, version_row: ConfigVersionRow) -> OutboxEventRow:
    export_payload = build_task1_export(version_row).model_dump()
    payload = {
        "event_type": event_type,
        "config_version": version_row.version_no,
        "rollback_from_version": version_row.rollback_from_version,
        "task1_config": export_payload,
    }
    row = OutboxEventRow(
        id=f"out_{uuid.uuid4().hex[:12]}",
        event_type=event_type,
        target_service="task1-agent-engine",
        payload_json=json.dumps(payload, ensure_ascii=False),
        signature=_hmac_sign(payload),
        created_at=utc_now_iso(),
    )
    session.add(row)
    return row


def _draft_to_schema(row: ConfigDraftRow) -> ConfigDraftResponse:
    return ConfigDraftResponse(
        draft_id=row.draft_id,
        base_version=row.base_version,
        status=row.status,  # type: ignore[arg-type]
        summary=row.summary,
        created_by=row.created_by,
        reviewed_by=row.reviewed_by,
        review_comment=row.review_comment,
        published_version=row.published_version,
        diff=json.loads(row.diff_json),
        bundle=ConfigBundle.model_validate_json(row.bundle_json),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def create_draft(session: Session, req: CreateDraftRequest, actor: str) -> ConfigDraftResponse:
    active_row, active_bundle = get_active_bundle(session)
    diff = compute_bundle_diff(active_bundle, req.bundle)
    now = utc_now_iso()
    row = ConfigDraftRow(
        draft_id=f"drf_{uuid.uuid4().hex[:10]}",
        base_version=active_row.version_no,
        status="draft",
        summary=req.summary,
        created_by=actor,
        reviewed_by=None,
        review_comment=None,
        published_version=None,
        bundle_json=json.dumps(req.bundle.model_dump(), ensure_ascii=False),
        diff_json=json.dumps(diff, ensure_ascii=False),
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    session.commit()
    return _draft_to_schema(row)


def submit_draft(session: Session, draft_id: str, actor: str) -> ConfigDraftResponse:
    row = session.get(ConfigDraftRow, draft_id)
    if not row:
        raise ConfigWorkflowError(404, "DRAFT_NOT_FOUND", f"Draft {draft_id} not found.")
    if row.status != "draft":
        raise ConfigWorkflowError(409, "DRAFT_INVALID_STATE", f"Draft status is '{row.status}', cannot submit.")
    if row.created_by != actor:
        raise ConfigWorkflowError(403, "DRAFT_OWNER_MISMATCH", "Only the draft creator can submit this draft.")
    latest_row = get_latest_version_row(session)
    if row.base_version != latest_row.version_no:
        raise ConfigWorkflowError(
            409,
            "STALE_BASE_VERSION",
            f"Draft is based on v{row.base_version}, but current published version is v{latest_row.version_no}. "
            "Rebase draft and review the refreshed diff before submitting.",
        )
    row.status = "pending_review"
    row.updated_at = utc_now_iso()
    session.commit()
    return _draft_to_schema(row)


def rebase_draft(session: Session, draft_id: str, actor: str, bundle: ConfigBundle | None = None) -> ConfigDraftResponse:
    """Rebase a stale draft onto the latest published version using 3-way merge when bundle is omitted."""
    row = session.get(ConfigDraftRow, draft_id)
    if not row:
        raise ConfigWorkflowError(404, "DRAFT_NOT_FOUND", f"Draft {draft_id} not found.")
    if row.status not in ("draft", "pending_review", "rejected"):
        raise ConfigWorkflowError(409, "DRAFT_INVALID_STATE", f"Published draft {draft_id} cannot be rebased.")
    if row.created_by != actor:
        raise ConfigWorkflowError(403, "DRAFT_OWNER_MISMATCH", "Only the draft creator can rebase this draft.")

    latest_row, latest_bundle = get_active_bundle(session)
    if bundle is not None:
        target_bundle = bundle
    else:
        base_ver_row = session.get(ConfigVersionRow, row.base_version)
        if base_ver_row is None:
            raise ConfigWorkflowError(500, "BASE_VERSION_MISSING", f"Base version v{row.base_version} not found.")
        base_bundle = ConfigBundle.model_validate_json(base_ver_row.bundle_json)
        draft_bundle = ConfigBundle.model_validate_json(row.bundle_json)
        target_bundle, conflicts = _three_way_merge_bundles(base_bundle, latest_bundle, draft_bundle)
        if conflicts:
            raise ConfigWorkflowError(
                409,
                "REBASE_CONFLICT",
                f"Automatic 3-way rebase detected {len(conflicts)} conflicting change(s) against v{latest_row.version_no}; "
                f"manual resolution required: {json.dumps(conflicts, ensure_ascii=False)}",
            )

    refreshed_diff = compute_bundle_diff(latest_bundle, target_bundle)
    row.base_version = latest_row.version_no
    row.status = "draft"
    row.reviewed_by = None
    row.review_comment = None
    row.bundle_json = json.dumps(target_bundle.model_dump(), ensure_ascii=False)
    row.diff_json = json.dumps(refreshed_diff, ensure_ascii=False)
    row.updated_at = utc_now_iso()
    session.commit()
    return _draft_to_schema(row)


def approve_and_publish_draft(
    session: Session,
    draft_id: str,
    reviewer: str,
    comment: str,
) -> tuple[ConfigDraftResponse, ConfigVersionDetail]:
    with _PUBLISH_LOCK:
        # Acquire cross-process PostgreSQL transaction lock BEFORE reading latest version or draft!
        _acquire_publish_lock(session)

        row = session.get(ConfigDraftRow, draft_id)
        if not row:
            raise ConfigWorkflowError(404, "DRAFT_NOT_FOUND", f"Draft {draft_id} not found.")
        if row.status != "pending_review":
            raise ConfigWorkflowError(
                409,
                "DRAFT_NOT_PENDING_REVIEW",
                f"Draft must be submitted for review before approval (current status: {row.status}).",
            )
        # AC4 hard enforcement: second-person approval required!
        if reviewer == row.created_by:
            raise ConfigWorkflowError(
                403,
                "SAME_PERSON_APPROVAL_FORBIDDEN",
                "Second-person review required: draft creator cannot approve or publish their own changes.",
            )

        # Fresh read of latest published version under serialized cross-process lock
        latest_row, latest_bundle = get_active_bundle(session)
        if row.base_version != latest_row.version_no:
            session.rollback()
            raise ConfigWorkflowError(
                409,
                "STALE_BASE_VERSION",
                f"Draft is based on v{row.base_version}, but current published version is v{latest_row.version_no}. "
                "Please rebase against the latest version, inspect the regenerated diff, and re-submit for second-person review.",
            )

        new_bundle = ConfigBundle.model_validate_json(row.bundle_json)
        final_diff = compute_bundle_diff(latest_bundle, new_bundle)
        now = utc_now_iso()

        new_ver = ConfigVersionRow(
            version_no=latest_row.version_no + 1,
            summary=row.summary,
            created_by=row.created_by,
            approved_by=reviewer,
            rollback_from_version=None,
            bundle_json=json.dumps(new_bundle.model_dump(), ensure_ascii=False),
            diff_json=json.dumps(final_diff, ensure_ascii=False),
            published_at=now,
        )
        session.add(new_ver)

        row.status = "published"
        row.reviewed_by = reviewer
        row.review_comment = comment
        row.published_version = new_ver.version_no
        row.diff_json = json.dumps(final_diff, ensure_ascii=False)
        row.updated_at = now

        _emit_task1_outbox(session, "config.published", new_ver)
        session.commit()

        ver_detail = ConfigVersionDetail(
            version_no=new_ver.version_no,
            summary=new_ver.summary,
            created_by=new_ver.created_by,
            approved_by=new_ver.approved_by,
            rollback_from_version=new_ver.rollback_from_version,
            published_at=new_ver.published_at,
            diff_count=len(final_diff),
            diff=final_diff,
            bundle=new_bundle,
        )
        return _draft_to_schema(row), ver_detail


def reject_draft(session: Session, draft_id: str, reviewer: str, comment: str) -> ConfigDraftResponse:
    row = session.get(ConfigDraftRow, draft_id)
    if not row:
        raise ConfigWorkflowError(404, "DRAFT_NOT_FOUND", f"Draft {draft_id} not found.")
    if row.status != "pending_review":
        raise ConfigWorkflowError(409, "DRAFT_NOT_PENDING_REVIEW", "Only pending_review drafts can be rejected.")
    if reviewer == row.created_by:
        raise ConfigWorkflowError(403, "SAME_PERSON_REVIEW_FORBIDDEN", "Draft creator cannot review their own draft.")
    row.status = "rejected"
    row.reviewed_by = reviewer
    row.review_comment = comment
    row.updated_at = utc_now_iso()
    session.commit()
    return _draft_to_schema(row)


def rollback_to_version(
    session: Session,
    target_version_no: int,
    actor: str,
    reason: str = "One-click rollback",
) -> ConfigVersionDetail:
    with _PUBLISH_LOCK:
        _acquire_publish_lock(session)
        target_row = session.get(ConfigVersionRow, target_version_no)
        if not target_row:
            raise ConfigWorkflowError(404, "VERSION_NOT_FOUND", f"Version v{target_version_no} not found.")

        latest_row, latest_bundle = get_active_bundle(session)
        target_bundle = ConfigBundle.model_validate_json(target_row.bundle_json)
        diff = compute_bundle_diff(latest_bundle, target_bundle)
        now = utc_now_iso()

        new_ver = ConfigVersionRow(
            version_no=latest_row.version_no + 1,
            summary=f"Rollback to v{target_version_no}: {reason}",
            created_by=actor,
            approved_by=actor,
            rollback_from_version=target_version_no,
            bundle_json=json.dumps(target_bundle.model_dump(), ensure_ascii=False),
            diff_json=json.dumps(diff, ensure_ascii=False),
            published_at=now,
        )
        session.add(new_ver)
        _emit_task1_outbox(session, "config.rolled_back", new_ver)
        session.commit()

        return ConfigVersionDetail(
            version_no=new_ver.version_no,
            summary=new_ver.summary,
            created_by=new_ver.created_by,
            approved_by=new_ver.approved_by,
            rollback_from_version=new_ver.rollback_from_version,
            published_at=new_ver.published_at,
            diff_count=len(diff),
            diff=diff,
            bundle=target_bundle,
        )


def list_drafts(session: Session) -> list[ConfigDraftResponse]:
    rows = session.scalars(select(ConfigDraftRow).order_by(desc(ConfigDraftRow.created_at))).all()
    return [_draft_to_schema(r) for r in rows]


def list_versions(session: Session) -> list[ConfigVersionSummary]:
    rows = session.scalars(select(ConfigVersionRow).order_by(desc(ConfigVersionRow.version_no))).all()
    return [
        ConfigVersionSummary(
            version_no=r.version_no,
            summary=r.summary,
            created_by=r.created_by,
            approved_by=r.approved_by,
            rollback_from_version=r.rollback_from_version,
            published_at=r.published_at,
            diff_count=len(json.loads(r.diff_json)),
        )
        for r in rows
    ]


def get_version_detail(session: Session, version_no: int) -> ConfigVersionDetail:
    row = session.get(ConfigVersionRow, version_no)
    if not row:
        raise ConfigWorkflowError(404, "VERSION_NOT_FOUND", f"Version v{version_no} not found.")
    diff = json.loads(row.diff_json)
    return ConfigVersionDetail(
        version_no=row.version_no,
        summary=row.summary,
        created_by=row.created_by,
        approved_by=row.approved_by,
        rollback_from_version=row.rollback_from_version,
        published_at=row.published_at,
        diff_count=len(diff),
        diff=diff,
        bundle=ConfigBundle.model_validate_json(row.bundle_json),
    )


def diff_two_versions(session: Session, from_version: int, to_version: int) -> dict[str, Any]:
    v1 = session.get(ConfigVersionRow, from_version)
    v2 = session.get(ConfigVersionRow, to_version)
    if not v1 or not v2:
        raise ConfigWorkflowError(404, "VERSION_NOT_FOUND", "One or both requested versions do not exist.")
    b1 = ConfigBundle.model_validate_json(v1.bundle_json)
    b2 = ConfigBundle.model_validate_json(v2.bundle_json)
    diff = compute_bundle_diff(b1, b2)
    return {
        "from_version": from_version,
        "to_version": to_version,
        "diff_count": len(diff),
        "diff": diff,
    }


def list_outbox_events(session: Session) -> list[OutboxEventResponse]:
    rows = session.scalars(select(OutboxEventRow).order_by(desc(OutboxEventRow.created_at))).all()
    return [
        OutboxEventResponse(
            id=r.id,
            event_type=r.event_type,
            target_service=r.target_service,
            payload=json.loads(r.payload_json),
            signature=r.signature,
            created_at=r.created_at,
        )
        for r in rows
    ]
