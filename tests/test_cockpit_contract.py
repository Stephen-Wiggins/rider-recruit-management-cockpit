from __future__ import annotations

import hashlib
import hmac
import importlib.util
import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.auth import StaffAuthError, authenticate_staff_authorization, mint_staff_jwt
from app.config import Settings, settings
from app.db import (
    ConfigDraftRow,
    ConfigVersionRow,
    DatabaseManager,
    ExportAuditRow,
    OutboxEventRow,
    RecruitmentEventRow,
)
from app.main import app, db
from app.metrics import scan_payload_for_pii
from app.seed_data import ensure_initial_config, generate_synthetic_events


def _headers(
    sub: str = "ops_admin",
    role: str = "admin",
    scopes: list[str] | None = None,
    expires_in: int = 3600,
    secret: str | None = None,
) -> dict[str, str]:
    tok = mint_staff_jwt(sub=sub, role=role, scopes=scopes, expires_in=expires_in, secret=secret)
    return {"Authorization": f"Bearer {tok}"}


ADMIN_HEADERS = _headers("ops_admin", "admin")
EDITOR_HEADERS = _headers("cfg_editor_1", "config_editor", ["cockpit:read", "config:read", "config:write"])
REVIEWER_HEADERS = _headers(
    "cfg_reviewer_2",
    "config_reviewer",
    ["cockpit:read", "cockpit:export", "config:read", "config:approve", "config:rollback", "events:read"],
)

client = TestClient(app)


@pytest.fixture(scope="module", autouse=True)
def seed_large_dataset() -> None:
    with db.session() as s:
        s.query(ConfigDraftRow).delete()
        s.query(ConfigVersionRow).delete()
        s.query(OutboxEventRow).delete()
        s.query(ExportAuditRow).delete()
        s.query(RecruitmentEventRow).delete()
        s.commit()
        ensure_initial_config(s)
        stats = generate_synthetic_events(s, target_events=12000, seed=20261215, reset=True)
        assert stats["events_inserted"] >= 12000


def _load_script(name: str):
    path = Path(__file__).resolve().parents[1] / "scripts" / name
    spec = importlib.util.spec_from_file_location(name.replace(".py", ""), path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_ac1_twelve_thousand_events_exact_sql_reconciliation_all_7_kpis() -> None:
    reconciler = _load_script("reconcile_sql.py")
    scenarios = [
        {},
        {"city": "测试市"},
        {"channel": "poster_qr"},
        {"station_id": "st_cs_01"},
        {"date_from": "2026-11-20", "date_to": "2026-12-05"},
        {"city": "青澜市", "channel": "douyin_ad", "date_from": "2026-11-18", "date_to": "2026-12-12"},
    ]
    for flt in scenarios:
        sql_kpis = reconciler.compute_sql_kpis(settings.database_url, **flt)
        resp = client.get("/api/v1/cockpit/overview", params=flt, headers=ADMIN_HEADERS)
        assert resp.status_code == 200
        body = resp.json()
        api_flat = {"total_events_matched": body["total_events_matched"], **body["kpis"]}
        assert api_flat == sql_kpis, f"SQL vs API mismatch for {flt}"
    # Confirm unfiltered has >= 10,000 events and positive KPI values
    top = client.get("/api/v1/cockpit/overview", headers=ADMIN_HEADERS).json()
    assert top["total_events_matched"] >= 12000
    assert top["kpis"]["leads_total"] > 1000
    assert 0 < top["kpis"]["ai_reception_rate"] <= 100
    assert 0 < top["kpis"]["completion_rate"] <= 100
    assert top["kpis"]["ai_first_reply_p95_ms"] >= top["kpis"]["ai_first_reply_avg_ms"]
    assert 0 < top["kpis"]["booking_show_rate"] <= 100
    assert 0 < top["kpis"]["handoff_rate"] <= 100
    assert top["kpis"]["hired_total"] > 0


def test_ac2_zero_pii_response_scanner_across_all_cockpit_filters() -> None:
    # Negative unit test for scanner itself: MUST catch raw/masked phone, ID card, bank card, and PII keys!
    assert len(scan_payload_for_pii({"phone": "13812345678"})) >= 2
    assert len(scan_payload_for_pii({"summary": "联系方式 138****5678"})) == 1
    assert len(scan_payload_for_pii({"note": "身份证 11010119920518231X"})) == 1
    assert len(scan_payload_for_pii({"candidate_name": "王小骑"})) == 1
    assert len(scan_payload_for_pii({"nested": [{"name_token": "tok_name_abc"}]})) == 1

    filter_combos = [
        {},
        {"city": "测试市"},
        {"city": "青澜市"},
        {"city": "星海市"},
        {"city": "云杉市"},
        {"channel": "poster_qr"},
        {"channel": "douyin_ad"},
        {"channel": "referral_rider"},
        {"station_id": "st_cs_01"},
        {"station_id": "st_ql_01"},
        {"date_from": "2026-11-15", "date_to": "2026-11-30"},
        {"date_from": "2026-12-01", "date_to": "2026-12-14"},
        {"city": "测试市", "channel": "poster_qr", "station_id": "st_cs_01"},
        {"city": "不存在的城市"},
    ]
    for flt in filter_combos:
        r = client.get("/api/v1/cockpit/overview", params=flt, headers=ADMIN_HEADERS)
        assert r.status_code == 200
        findings = scan_payload_for_pii(r.json())
        assert findings == [], f"PII leak detected for filters={flt}: {findings}"

    r_filters = client.get("/api/v1/cockpit/filters", headers=ADMIN_HEADERS)
    assert r_filters.status_code == 200
    assert scan_payload_for_pii(r_filters.json()) == []


def test_ac3_all_five_panels_filter_by_channel_city_station_and_date() -> None:
    base = client.get("/api/v1/cockpit/overview", headers=ADMIN_HEADERS).json()
    assert len(base["funnel"]) == 5
    assert [f["stage"] for f in base["funnel"]] == ["leads", "completed", "booked", "interviewed", "hired"]
    assert len(base["channels"]) == 6
    assert len(base["stations_gap"]) == 12
    assert len(base["concurrency"]) >= 25
    assert base["qa_summary"]["sampled_total"] > 0
    assert len(base["qa_summary"]["knowledge_gaps_top"]) >= 5

    # City filter narrows ALL 5 panels cleanly
    cs = client.get("/api/v1/cockpit/overview", params={"city": "测试市"}, headers=ADMIN_HEADERS).json()
    assert cs["kpis"]["leads_total"] < base["kpis"]["leads_total"]
    assert all(s["city"] == "测试市" for s in cs["stations_gap"])
    assert len(cs["stations_gap"]) == 3
    assert cs["qa_summary"]["sampled_total"] < base["qa_summary"]["sampled_total"]

    # Channel filter narrows channels table to 1 channel & reduces funnel counts
    ch = client.get("/api/v1/cockpit/overview", params={"channel": "referral_rider"}, headers=ADMIN_HEADERS).json()
    assert len(ch["channels"]) == 1 and ch["channels"][0]["channel"] == "referral_rider"
    assert ch["funnel"][0]["count"] == ch["kpis"]["leads_total"]

    # Station + Date filter narrows stations_gap to 1 station & concurrency dates to range
    sd = client.get(
        "/api/v1/cockpit/overview",
        params={"station_id": "st_cs_01", "date_from": "2026-12-01", "date_to": "2026-12-05"},
        headers=ADMIN_HEADERS,
    ).json()
    assert len(sd["stations_gap"]) == 1 and sd["stations_gap"][0]["station_id"] == "st_cs_01"
    assert all("2026-12-01" <= p["bucket"] <= "2026-12-05" for p in sd["concurrency"])
    assert all(p["design_capacity"] == settings.design_concurrency_capacity for p in sd["concurrency"])


def test_ac4_and_ac5_dual_approval_diff_rollback_and_task1_llm_visibility_contract() -> None:
    cur = client.get("/api/v1/config/current", headers=EDITOR_HEADERS).json()
    v1_no = cur["version_no"]
    bundle = cur["bundle"]

    # Modify 3 domains: mark birth_ym as llm_visible=False, update st_cs_01 quota, add a city policy doc
    for f in bundle["collection_fields"]:
        if f["key"] == "birth_ym":
            f["llm_visible"] = False
            f["retention_days"] = 180
    for st in bundle["stations"]:
        if st["id"] == "st_cs_01":
            st["open_quota"] = 66
    bundle["policy_docs"].append(
        {
            "doc_id": "pol_xh_2026_2",
            "city": "星海市",
            "doc_name": "《星海市夏季配送补贴规范》",
            "version": "v2026.2",
            "format": "markdown",
            "status": "published",
            "content": "## 第 1.1 条 夏季高温补贴\n按当日公开天气预警标准发放。",
        }
    )

    # Step 1: Editor creates draft & submits for review
    dr = client.post(
        "/api/v1/config/drafts",
        headers=EDITOR_HEADERS,
        json={"summary": "Disable birth_ym LLM visibility, raise st_cs_01 quota, add 星海市 policy", "bundle": bundle},
    )
    assert dr.status_code == 200
    draft = dr.json()
    draft_id = draft["draft_id"]
    assert draft["status"] == "draft"
    assert len(draft["diff"]) >= 3

    # Cannot approve before submit
    pre_approve = client.post(
        f"/api/v1/config/drafts/{draft_id}/approve",
        headers=REVIEWER_HEADERS,
        json={"comment": "Too early"},
    )
    assert pre_approve.status_code == 409

    sub = client.post(f"/api/v1/config/drafts/{draft_id}/submit", headers=EDITOR_HEADERS)
    assert sub.status_code == 200
    assert sub.json()["status"] == "pending_review"

    # Step 2: HARD ENFORCEMENT (AC4) — Same person CANNOT approve their own draft even if they hold config:approve!
    same_person_headers = _headers("cfg_editor_1", "admin")
    self_approve = client.post(
        f"/api/v1/config/drafts/{draft_id}/approve",
        headers=same_person_headers,
        json={"comment": "Self approve attempt"},
    )
    assert self_approve.status_code == 403
    assert self_approve.json()["code"] == "SAME_PERSON_APPROVAL_FORBIDDEN"

    # Step 3: Second person (cfg_reviewer_2) approves & publishes -> v2 + signed Outbox event to Task 1!
    pub = client.post(
        f"/api/v1/config/drafts/{draft_id}/approve",
        headers=REVIEWER_HEADERS,
        json={"comment": "Reviewed diff and compliance flags; approved."},
    )
    assert pub.status_code == 200
    v2 = pub.json()["published_version"]
    v2_no = v2["version_no"]
    assert v2_no == v1_no + 1
    assert v2["created_by"] == "cfg_editor_1"
    assert v2["approved_by"] == "cfg_reviewer_2"

    # Step 4: Version diff endpoint returns exact differences between v1 and v2
    diff_resp = client.get(
        "/api/v1/config/diff",
        params={"from_version": v1_no, "to_version": v2_no},
        headers=ADMIN_HEADERS,
    )
    assert diff_resp.status_code == 200
    diff_items = diff_resp.json()["diff"]
    changed_ids = {(d["section"], d["item_id"]) for d in diff_items}
    assert ("collection_fields", "birth_ym") in changed_ids
    assert ("stations", "st_cs_01") in changed_ids
    assert ("policy_docs", "pol_xh_2026_2") in changed_ids

    # Step 5: AC5 Contract Test — Task 1 export JSON explicitly marks EVERY llm_visible=False field as FORBID_SEND_TO_LLM!
    t1 = client.get("/api/v1/config/task1-export", headers=ADMIN_HEADERS)
    assert t1.status_code == 200
    t1_data = t1.json()
    assert t1_data["config_version"] == v2_no
    assert {"name", "phone", "id_card", "birth_ym"}.issubset(set(t1_data["forbidden_llm_fields"]))
    field_map = {f["key"]: f for f in t1_data["collection_fields"]}
    for forbidden_key in ("name", "phone", "id_card", "birth_ym"):
        assert field_map[forbidden_key]["llm_visible"] is False
        assert field_map[forbidden_key]["send_to_llm"] is False
        assert field_map[forbidden_key]["llm_policy"] == "FORBID_SEND_TO_LLM"
    assert field_map["area_text"]["llm_visible"] is True
    assert field_map["area_text"]["send_to_llm"] is True
    assert field_map["area_text"]["llm_policy"] == "ALLOW_SEND_TO_LLM"

    # Step 6: Verify Task 1 Outbox event HMAC-SHA256 signature
    outbox = client.get("/api/v1/events/outbox", headers=REVIEWER_HEADERS)
    assert outbox.status_code == 200
    ev = outbox.json()[0]
    assert ev["event_type"] == "config.published"
    assert ev["target_service"] == "task1-agent-engine"
    canonical = json.dumps(ev["payload"], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    expected_sig = hmac.new(
        settings.webhook_hmac_secret.encode("utf-8"),
        canonical.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    assert ev["signature"] == expected_sig
    assert "birth_ym" in ev["payload"]["task1_config"]["forbidden_llm_fields"]

    # Step 7: One-click rollback back to v1 -> creates v3 restoring birth_ym.llm_visible=True & st_cs_01 quota=42
    rb = client.post(
        f"/api/v1/config/versions/{v1_no}/rollback",
        headers=REVIEWER_HEADERS,
        json={"comment": "Rollback to baseline v1"},
    )
    assert rb.status_code == 200
    v3 = rb.json()
    assert v3["version_no"] == v2_no + 1
    assert v3["rollback_from_version"] == v1_no

    t1_after_rb = client.get("/api/v1/config/task1-export", headers=ADMIN_HEADERS).json()
    assert "birth_ym" not in t1_after_rb["forbidden_llm_fields"]
    field_map_rb = {f["key"]: f for f in t1_after_rb["collection_fields"]}
    assert field_map_rb["birth_ym"]["llm_policy"] == "ALLOW_SEND_TO_LLM"


def test_ac6_watermarked_csv_and_xlsx_export_and_audit_log() -> None:
    # 1. CSV export with watermark + headers
    r_csv = client.post(
        "/api/v1/cockpit/export",
        headers=REVIEWER_HEADERS,
        json={"format": "csv", "city": "测试市"},
    )
    assert r_csv.status_code == 200
    assert "text/csv" in r_csv.headers["content-type"]
    csv_text = r_csv.content.decode("utf-8-sig")
    assert "WATERMARK" in csv_text
    assert "cfg_reviewer_2" in csv_text
    assert "ZERO-PII" in csv_text
    csv_id = r_csv.headers["x-export-id"]
    csv_sha = hashlib.sha256(r_csv.content).hexdigest()
    assert r_csv.headers["x-export-sha256"] == csv_sha

    # 2. XLSX export: verify real OOXML ZIP structure, cell watermark, header/footer watermark, and audit sheet
    r_xlsx = client.post(
        "/api/v1/cockpit/export",
        headers=REVIEWER_HEADERS,
        json={"format": "xlsx", "channel": "poster_qr"},
    )
    assert r_xlsx.status_code == 200
    assert "spreadsheetml" in r_xlsx.headers["content-type"]
    xlsx_id = r_xlsx.headers["x-export-id"]
    xlsx_sha = hashlib.sha256(r_xlsx.content).hexdigest()
    assert r_xlsx.headers["x-export-sha256"] == xlsx_sha

    with zipfile.ZipFile(io.BytesIO(r_xlsx.content), "r") as zf:
        names = set(zf.namelist())
        assert {"[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml", "xl/worksheets/sheet4.xml"}.issubset(
            names
        )
        sheet1 = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
        assert "WATERMARK" in sheet1
        assert "cfg_reviewer_2" in sheet1
        assert "<headerFooter>" in sheet1
        sheet4 = zf.read("xl/worksheets/sheet4.xml").decode("utf-8")
        assert xlsx_id in sheet4

    # 3. Export audit log records BOTH exports with exact SHA-256 and watermark
    audits = client.get("/api/v1/cockpit/exports", headers=ADMIN_HEADERS)
    assert audits.status_code == 200
    by_id = {a["export_id"]: a for a in audits.json()}
    assert csv_id in by_id and by_id[csv_id]["sha256"] == csv_sha and by_id[csv_id]["format"] == "csv"
    assert xlsx_id in by_id and by_id[xlsx_id]["sha256"] == xlsx_sha and by_id[xlsx_id]["format"] == "xlsx"


def test_staff_jwt_auth_scopes_prod_isolation_and_strict_postgres(caplog: pytest.LogCaptureFixture) -> None:
    # Unauthenticated & demo prefix token rejected by default
    assert client.get("/api/v1/cockpit/overview").status_code == 401
    assert client.get("/api/v1/cockpit/overview", headers={"Authorization": "Bearer staff-demo"}).status_code == 401

    # Scope enforcement: analyst can read & export cockpit, CANNOT create config drafts or approve
    analyst_headers = _headers("data_analyst", "analyst", ["cockpit:read", "cockpit:export"])
    assert client.get("/api/v1/cockpit/overview", headers=analyst_headers).status_code == 200
    assert client.get("/api/v1/config/current", headers=analyst_headers).status_code == 403

    # Expired & tampered signature rejected
    assert client.get("/api/v1/cockpit/overview", headers=_headers(expires_in=-10)).status_code == 401
    assert client.get("/api/v1/cockpit/overview", headers=_headers(secret="wrong-secret")).status_code == 401

    # Production isolation: refuses demo prefix even if allow_demo_staff_token=True, and refuses default secret
    prod_default = Settings(app_env="production", allow_demo_staff_token=True)
    with pytest.raises(StaffAuthError) as e1:
        authenticate_staff_authorization("Bearer staff-ops", required_scope="cockpit:read", cfg=prod_default)
    assert e1.value.status_code == 401

    with pytest.raises(StaffAuthError) as e2:
        authenticate_staff_authorization(
            f"Bearer {mint_staff_jwt('ops')}", required_scope="cockpit:read", cfg=prod_default
        )
    assert e2.value.status_code == 500

    # Strict PostgreSQL mode refuses silent fallback; dev mode logs WARNING
    bad_pg = "postgresql+pg8000://invalid:invalid@127.0.0.1:1/nonexistent"
    with caplog.at_level("WARNING", logger="app.db"):
        dev_db = DatabaseManager(database_url=bad_pg, require_postgres=False)
    assert dev_db.postgres_enabled is False
    assert any("falling back to local SQLite" in rec.message for rec in caplog.records)

    with pytest.raises(RuntimeError, match="PostgreSQL initialization failed in strict mode"):
        DatabaseManager(database_url=bad_pg, require_postgres=True)

    with pytest.raises(RuntimeError, match="not a PostgreSQL URL"):
        DatabaseManager(database_url="sqlite:///./x.db", require_postgres=True)


def test_vault_mock_and_spdx_license_checker(tmp_path: Path) -> None:
    tok = client.post("/api/v1/vault/tokenize", json={"type": "phone", "value": "13800138000"})
    assert tok.status_code == 200
    assert tok.json()["masked"] == "138****8000"
    assert client.post("/api/v1/vault/detokenize", json={"token": tok.json()["token"], "reason": "audit"}).status_code == 401
    detok = client.post(
        "/api/v1/vault/detokenize",
        headers=ADMIN_HEADERS,
        json={"token": tok.json()["token"], "reason": "compliance_audit"},
    )
    assert detok.status_code == 200
    assert detok.json()["value"] == "13800138000"

    lic_mod = _load_script("check_licenses.py")
    assert lic_mod.evaluate_spdx("MIT") is True
    assert lic_mod.evaluate_spdx("Apache-2.0 OR BSD-3-Clause") is True
    assert lic_mod.evaluate_spdx("MIT AND MPL-2.0") is False
    assert lic_mod.evaluate_spdx("GPL-3.0") is False
    fake = tmp_path / "pyproject.toml"
    fake.write_text('[project]\nname="x"\ndependencies=["missing-pkg-xyz>=1.0"]\n', encoding="utf-8")
    viols = lic_mod.check_python_packages(min_count=1, prod_pyproject=fake, all_installed=False)
    assert any("missing-pkg-xyz" in v for v in viols)


def test_ac4_stale_draft_rejected_with_409_without_mutating_version_or_outbox() -> None:
    cur = client.get("/api/v1/config/current", headers=EDITOR_HEADERS).json()
    base_v = cur["version_no"]
    bundle_a = json.loads(json.dumps(cur["bundle"]))
    bundle_b = json.loads(json.dumps(cur["bundle"]))

    # Draft A raises st_cs_01 quota; Draft B disables a non-critical flow node — BOTH based on base_v
    for st in bundle_a["stations"]:
        if st["id"] == "st_cs_01":
            st["open_quota"] = 88
    for node in bundle_b["flow_nodes"]:
        if node["node_id"] == "policy_kb_qa":
            node["enabled"] = False

    dr_a = client.post(
        "/api/v1/config/drafts",
        headers=EDITOR_HEADERS,
        json={"summary": "Draft A: raise st_cs_01 quota to 88", "bundle": bundle_a},
    ).json()
    dr_b = client.post(
        "/api/v1/config/drafts",
        headers=EDITOR_HEADERS,
        json={"summary": "Draft B: toggle policy_kb_qa", "bundle": bundle_b},
    ).json()
    assert dr_a["base_version"] == base_v and dr_b["base_version"] == base_v

    assert client.post(f"/api/v1/config/drafts/{dr_a['draft_id']}/submit", headers=EDITOR_HEADERS).status_code == 200
    assert client.post(f"/api/v1/config/drafts/{dr_b['draft_id']}/submit", headers=EDITOR_HEADERS).status_code == 200

    # Approve A first -> publishes base_v + 1
    pub_a = client.post(
        f"/api/v1/config/drafts/{dr_a['draft_id']}/approve",
        headers=REVIEWER_HEADERS,
        json={"comment": "Approve A"},
    )
    assert pub_a.status_code == 200
    ver_after_a = pub_a.json()["published_version"]["version_no"]
    assert ver_after_a == base_v + 1
    outbox_before = client.get("/api/v1/events/outbox", headers=REVIEWER_HEADERS).json()

    # Now approving stale Draft B MUST fail with 409 STALE_BASE_VERSION without overwriting A or emitting Outbox!
    stale_resp = client.post(
        f"/api/v1/config/drafts/{dr_b['draft_id']}/approve",
        headers=REVIEWER_HEADERS,
        json={"comment": "Attempt stale approve B"},
    )
    assert stale_resp.status_code == 409
    assert stale_resp.json()["code"] == "STALE_BASE_VERSION"

    # Active version, A's quota change, and Outbox events are completely untouched!
    cur_after = client.get("/api/v1/config/current", headers=ADMIN_HEADERS).json()
    assert cur_after["version_no"] == ver_after_a
    st_map = {s["id"]: s["open_quota"] for s in cur_after["bundle"]["stations"]}
    assert st_map["st_cs_01"] == 88
    outbox_after = client.get("/api/v1/events/outbox", headers=REVIEWER_HEADERS).json()
    assert len(outbox_after) == len(outbox_before)

    # Rebase B with EMPTY body (exact UI button path!) -> automatic 3-way merge preserves A's quota=88!
    rebased = client.post(
        f"/api/v1/config/drafts/{dr_b['draft_id']}/rebase",
        headers=EDITOR_HEADERS,
    )
    assert rebased.status_code == 200
    rb_data = rebased.json()
    assert rb_data["base_version"] == ver_after_a
    assert rb_data["status"] == "draft"
    assert len(rb_data["diff"]) == 1
    assert rb_data["diff"][0]["item_id"] == "policy_kb_qa"

    # Re-submit & second-person approve rebased B -> BOTH A's quota (88) AND B's flow change survive!
    assert client.post(f"/api/v1/config/drafts/{dr_b['draft_id']}/submit", headers=EDITOR_HEADERS).status_code == 200
    pub_b = client.post(
        f"/api/v1/config/drafts/{dr_b['draft_id']}/approve",
        headers=REVIEWER_HEADERS,
        json={"comment": "Approve rebased B"},
    )
    assert pub_b.status_code == 200
    final_bundle = pub_b.json()["published_version"]["bundle"]
    final_stations = {s["id"]: s["open_quota"] for s in final_bundle["stations"]}
    final_nodes = {n["node_id"]: n["enabled"] for n in final_bundle["flow_nodes"]}
    assert final_stations["st_cs_01"] == 88
    assert final_nodes["policy_kb_qa"] is False

    # Conflicting same-field edit (Draft C based on base_v also edits st_cs_01.open_quota to 99) -> 409 REBASE_CONFLICT!
    bundle_c = json.loads(json.dumps(cur["bundle"]))
    for st in bundle_c["stations"]:
        if st["id"] == "st_cs_01":
            st["open_quota"] = 99
    dr_c = client.post(
        "/api/v1/config/drafts",
        headers=EDITOR_HEADERS,
        json={"summary": "Draft C: conflicting st_cs_01 quota", "bundle": bundle_c},
    ).json()
    # Force base_version back to base_v to simulate concurrent same-field conflict against A's 88
    with db.session() as s:
        row_c = s.get(ConfigDraftRow, dr_c["draft_id"])
        assert row_c is not None
        row_c.base_version = base_v
        s.commit()
    conflict_resp = client.post(
        f"/api/v1/config/drafts/{dr_c['draft_id']}/rebase",
        headers=EDITOR_HEADERS,
    )
    assert conflict_resp.status_code == 409
    assert conflict_resp.json()["code"] == "REBASE_CONFLICT"


def test_auth_me_and_production_jwt_login_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.main as main_mod

    # 1. Valid JWT works on /api/v1/auth/me; missing token returns 401
    assert client.get("/api/v1/auth/me").status_code == 401
    me = client.get("/api/v1/auth/me", headers=REVIEWER_HEADERS)
    assert me.status_code == 200
    assert me.json()["sub"] == "cfg_reviewer_2"
    assert me.json()["role"] == "config_reviewer"

    # 2. In APP_ENV=production: /api/v1/auth/dev-token returns 404, while signed production HS256 JWT works end-to-end!
    prod_cfg = Settings(
        app_env="production",
        database_url=settings.database_url,
        staff_jwt_secret="prod-rotated-secret-2026-cockpit",
        allow_demo_staff_token=False,
    )
    monkeypatch.setattr(main_mod, "settings", prod_cfg)
    assert client.post("/api/v1/auth/dev-token?persona=ops_admin").status_code == 404

    prod_tok = mint_staff_jwt(
        sub="prod_ops_01",
        role="ops_manager",
        scopes=["cockpit:read", "config:read"],
        secret="prod-rotated-secret-2026-cockpit",
    )
    prod_headers = {"Authorization": f"Bearer {prod_tok}"}
    prod_me = client.get("/api/v1/auth/me", headers=prod_headers)
    assert prod_me.status_code == 200
    assert prod_me.json()["sub"] == "prod_ops_01"
    assert prod_me.json()["app_env"] == "production"
    assert client.get("/api/v1/cockpit/overview", headers=prod_headers).status_code == 200

