from __future__ import annotations

import json
import random
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import ConfigPublishLockRow, ConfigVersionRow, RecruitmentEventRow, utc_now_iso
from app.schemas import (
    CollectionFieldConfig,
    ConfigBundle,
    FlowNodeConfig,
    PolicyDocConfig,
    StaffAccountConfig,
    StationConfig,
)

CHANNELS = [
    "poster_qr",
    "douyin_ad",
    "kuaishou_ad",
    "referral_rider",
    "station_walkin",
    "miniapp_banner",
]

KNOWLEDGE_GAP_TOPICS = [
    "异地健康证互认规则",
    "雨雪夜间补贴档位标准",
    "合作换电柜中途退卡说明",
    "兼职跨站点临时调配",
    "国标电动车上牌指引",
    "新骑手前7天免责期细则",
    "多平台兼职商业险叠加",
    "站内租车押金退还周期",
]

DEFAULT_STATIONS: list[StationConfig] = [
    StationConfig(
        id="st_cs_01",
        city="测试市",
        name="云杉街道示范站",
        lat=31.2304,
        lng=121.4737,
        open_quota=42,
        address="测试市晴岚区云杉街道示范路88号",
        virtual_phone="400-100-0101",
    ),
    StationConfig(
        id="st_cs_02",
        city="测试市",
        name="滨河路中心站",
        lat=31.2388,
        lng=121.4821,
        open_quota=35,
        address="测试市晴岚区滨河路120号",
        virtual_phone="400-100-0102",
    ),
    StationConfig(
        id="st_cs_03",
        city="测试市",
        name="科创园北门站",
        lat=31.2450,
        lng=121.4910,
        open_quota=28,
        address="测试市高新区科创园北门A座",
        virtual_phone="400-100-0103",
    ),
    StationConfig(
        id="st_ql_01",
        city="青澜市",
        name="松林商圈核心站",
        lat=30.2741,
        lng=120.1551,
        open_quota=50,
        address="青澜市青枫区松林街道16号",
        virtual_phone="400-100-0201",
    ),
    StationConfig(
        id="st_ql_02",
        city="青澜市",
        name="翠湖东站",
        lat=30.2812,
        lng=120.1680,
        open_quota=32,
        address="青澜市翠湖街道东苑路45号",
        virtual_phone="400-100-0202",
    ),
    StationConfig(
        id="st_ql_03",
        city="青澜市",
        name="兰亭软件园站",
        lat=30.2905,
        lng=120.1422,
        open_quota=24,
        address="青澜市北辰区兰亭大道99号",
        virtual_phone="400-100-0203",
    ),
    StationConfig(
        id="st_xh_01",
        city="星海市",
        name="星海广场旗舰站",
        lat=22.5431,
        lng=114.0579,
        open_quota=46,
        address="星海市南岸区星海广场西侧12号",
        virtual_phone="400-100-0301",
    ),
    StationConfig(
        id="st_xh_02",
        city="星海市",
        name="白鹭湾社区站",
        lat=22.5510,
        lng=114.0720,
        open_quota=30,
        address="星海市南岸区白鹭湾路66号",
        virtual_phone="400-100-0302",
    ),
    StationConfig(
        id="st_xh_03",
        city="星海市",
        name="银杏步行街站",
        lat=22.5366,
        lng=114.0412,
        open_quota=22,
        address="星海市海棠区银杏路28号",
        virtual_phone="400-100-0303",
    ),
    StationConfig(
        id="st_ys_01",
        city="云杉市",
        name="锦绣新城总站",
        lat=39.9042,
        lng=116.4074,
        open_quota=40,
        address="云杉市河西区锦绣新城东门",
        virtual_phone="400-100-0401",
    ),
    StationConfig(
        id="st_ys_02",
        city="云杉市",
        name="梅园大道配送站",
        lat=39.9140,
        lng=116.4185,
        open_quota=26,
        address="云杉市河西区梅园街道77号",
        virtual_phone="400-100-0402",
    ),
    StationConfig(
        id="st_ys_03",
        city="云杉市",
        name="龙湖夜市南站",
        lat=39.8955,
        lng=116.3920,
        open_quota=34,
        address="云杉市竹林区龙湖广场南街3号",
        virtual_phone="400-100-0403",
    ),
]


def build_default_config_bundle() -> ConfigBundle:
    return ConfigBundle(
        collection_fields=[
            CollectionFieldConfig(
                key="name",
                label="求职者称呼",
                required=True,
                sensitivity_level="L2",
                llm_visible=False,
                retention_days=365,
            ),
            CollectionFieldConfig(
                key="phone",
                label="联系手机号（仅保险箱令牌化）",
                required=False,
                sensitivity_level="L3",
                llm_visible=False,
                retention_days=180,
            ),
            CollectionFieldConfig(
                key="id_card",
                label="身份证号（初筛禁止采集）",
                required=False,
                sensitivity_level="L3",
                llm_visible=False,
                retention_days=90,
            ),
            CollectionFieldConfig(
                key="birth_ym",
                label="出生年月（满18岁核验）",
                required=True,
                sensitivity_level="L2",
                llm_visible=True,
                retention_days=365,
            ),
            CollectionFieldConfig(
                key="area_text",
                label="意向配送区域（街道级）",
                required=True,
                sensitivity_level="L1",
                llm_visible=True,
                retention_days=365,
            ),
            CollectionFieldConfig(
                key="job_type",
                label="岗位意向（全职/兼职）",
                required=True,
                sensitivity_level="L1",
                llm_visible=True,
                retention_days=365,
            ),
            CollectionFieldConfig(
                key="has_ebike",
                label="是否自带合规电动车",
                required=True,
                sensitivity_level="L1",
                llm_visible=True,
                retention_days=365,
            ),
            CollectionFieldConfig(
                key="start_text",
                label="最快到岗时间",
                required=True,
                sensitivity_level="L1",
                llm_visible=True,
                retention_days=365,
            ),
            CollectionFieldConfig(
                key="experience_text",
                label="配送相关经验",
                required=True,
                sensitivity_level="L1",
                llm_visible=True,
                retention_days=365,
            ),
        ],
        flow_nodes=[
            FlowNodeConfig(node_id="slot_name", label="采集称呼", enabled=True, order=1, branch_type="slot"),
            FlowNodeConfig(node_id="slot_birth_ym", label="采集出生年月", enabled=True, order=2, branch_type="slot"),
            FlowNodeConfig(
                node_id="branch_minor_stop",
                label="未满18周岁立即终止分支",
                enabled=True,
                order=3,
                branch_type="minor_termination",
                stop_immediately=True,
            ),
            FlowNodeConfig(node_id="slot_area", label="采集意向区域", enabled=True, order=4, branch_type="slot"),
            FlowNodeConfig(node_id="slot_job_type", label="采集全职/兼职意向", enabled=True, order=5, branch_type="slot"),
            FlowNodeConfig(node_id="slot_ebike", label="采集车辆情况", enabled=True, order=6, branch_type="slot"),
            FlowNodeConfig(node_id="slot_start", label="采集到岗时间", enabled=True, order=7, branch_type="slot"),
            FlowNodeConfig(node_id="slot_experience", label="采集配送经验", enabled=True, order=8, branch_type="slot"),
            FlowNodeConfig(node_id="policy_kb_qa", label="政策知识库答疑（附出处）", enabled=True, order=9, branch_type="policy"),
            FlowNodeConfig(node_id="station_booking", label="就近站点推荐与预约", enabled=True, order=10, branch_type="station_booking"),
            FlowNodeConfig(node_id="human_handoff", label="随时转人工专员", enabled=True, order=11, branch_type="handoff"),
        ],
        policy_docs=[
            PolicyDocConfig(
                doc_id="pol_cs_2026_1",
                city="测试市",
                doc_name="《测试市骑手计酬与补贴规范》",
                version="v2026.1",
                format="markdown",
                status="published",
                content=(
                    "## 第 1.1 条 计酬与结算\n按完成单量阶梯计酬，不设入职押金，不承诺固定保底月收入。\n"
                    "## 第 3.1 条 健康证\n暂无健康证可先预约面试，通过后 3 至 7 个工作日办理。"
                ),
            ),
            PolicyDocConfig(
                doc_id="pol_ql_2026_1",
                city="青澜市",
                doc_name="《青澜市骑手激励与装备指引》",
                version="v2026.1",
                format="markdown",
                status="published",
                content=(
                    "## 第 1.1 条 激励规则\n午晚高峰及恶劣天气按骑手端实时公示发放冲单补贴。\n"
                    "## 第 2.1 条 车辆装备\n支持自带国标电动车或按月自愿租赁，绝不捆绑购车贷。"
                ),
            ),
        ],
        stations=list(DEFAULT_STATIONS),
        staff_accounts=[
            StaffAccountConfig(
                id="acc_admin_01",
                username="ops_admin",
                display_name="运营总控管理员（合成）",
                role="admin",
                scopes=[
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
            StaffAccountConfig(
                id="acc_editor_01",
                username="cfg_editor_1",
                display_name="配置编辑专员A（合成）",
                role="config_editor",
                scopes=["cockpit:read", "config:read", "config:write"],
            ),
            StaffAccountConfig(
                id="acc_reviewer_01",
                username="cfg_reviewer_2",
                display_name="配置复核主管B（合成）",
                role="config_reviewer",
                scopes=["cockpit:read", "cockpit:export", "config:read", "config:approve", "config:rollback"],
            ),
            StaffAccountConfig(
                id="acc_analyst_01",
                username="data_analyst",
                display_name="招聘数据分析师（合成）",
                role="analyst",
                scopes=["cockpit:read", "cockpit:export"],
            ),
            StaffAccountConfig(
                id="acc_auditor_01",
                username="sec_auditor",
                display_name="安全合规审计员（合成）",
                role="auditor",
                scopes=["cockpit:read", "config:read", "events:read"],
            ),
        ],
    )


def ensure_initial_config(session: Session) -> None:
    if session.get(ConfigPublishLockRow, 1) is None:
        session.add(ConfigPublishLockRow(id=1, updated_at=utc_now_iso()))
        session.commit()
    exists = session.scalar(select(func.count(ConfigVersionRow.version_no))) or 0
    if exists > 0:
        return
    bundle = build_default_config_bundle()
    row = ConfigVersionRow(
        version_no=1,
        summary="Initial Contract v1 baseline configuration",
        created_by="system_bootstrap",
        approved_by="ops_admin",
        rollback_from_version=None,
        bundle_json=json.dumps(bundle.model_dump(), ensure_ascii=False),
        diff_json="[]",
        published_at=utc_now_iso(),
    )
    session.add(row)
    session.commit()


def generate_synthetic_events(
    session: Session,
    target_events: int = 12000,
    seed: int = 20261215,
    reset: bool = True,
) -> dict[str, int]:
    """Generate >=10,000 deterministic synthetic recruitment events with ZERO PII."""
    if reset:
        session.query(RecruitmentEventRow).delete()
        session.commit()

    rng = random.Random(seed)
    stations = DEFAULT_STATIONS
    base_day = datetime(2026, 11, 15, 8, 0, 0)

    # Channel conversion profiles so the cockpit shows meaningful, realistic differentiation
    channel_weights = [0.24, 0.22, 0.16, 0.17, 0.11, 0.10]
    channel_complete_prob = {
        "poster_qr": 0.72,
        "douyin_ad": 0.58,
        "kuaishou_ad": 0.55,
        "referral_rider": 0.84,
        "station_walkin": 0.88,
        "miniapp_banner": 0.66,
    }
    channel_show_prob = {
        "poster_qr": 0.68,
        "douyin_ad": 0.54,
        "kuaishou_ad": 0.52,
        "referral_rider": 0.82,
        "station_walkin": 0.90,
        "miniapp_banner": 0.63,
    }

    rows: list[dict] = []
    ev_seq = 1
    cand_seq = 1
    concurrency_by_hour: dict[str, int] = {}

    while len(rows) < target_events:
        cand_id = f"cand_{cand_seq:06d}"
        cand_seq += 1

        st = rng.choice(stations)
        ch = rng.choices(CHANNELS, weights=channel_weights, k=1)[0]
        day_offset = rng.randint(0, 29)
        # Peak recruiting hours 10:00-21:00
        hour_offset = rng.choices(
            list(range(8, 23)),
            weights=[3, 5, 9, 12, 11, 8, 10, 11, 10, 9, 12, 14, 13, 8, 4],
            k=1,
        )[0]
        minute_offset = rng.randint(0, 59)
        ts = base_day + timedelta(days=day_offset, hours=hour_offset - 8, minutes=minute_offset)
        date_str = ts.strftime("%Y-%m-%d")
        hour_str = ts.strftime("%Y-%m-%d %H:00")
        iso_ts = ts.strftime("%Y-%m-%dT%H:%M:%SZ")

        concurrency_by_hour[hour_str] = concurrency_by_hour.get(hour_str, 0) + 1
        conc_val = min(135, 18 + concurrency_by_hour[hour_str] * 3 + rng.randint(0, 12))

        def _append(
            ev_type: str,
            first_reply_ms: int | None = None,
            conc: int | None = None,
            qa_viol: int = 0,
            gap_topic: str | None = None,
        ) -> None:
            nonlocal ev_seq
            rows.append(
                {
                    "id": f"ev_{ev_seq:07d}",
                    "candidate_id": cand_id,
                    "event_type": ev_type,
                    "channel": ch,
                    "city": st.city,
                    "station_id": st.id,
                    "event_date": date_str,
                    "event_hour": hour_str,
                    "first_reply_ms": first_reply_ms,
                    "concurrent_sessions": conc,
                    "qa_violation": qa_viol,
                    "knowledge_gap_topic": gap_topic,
                    "created_at": iso_ts,
                }
            )
            ev_seq += 1

        # 1. Lead created
        _append("candidate.created", conc=conc_val)

        # 2. AI first reply (~94% AI reception rate)
        ai_replied = rng.random() < 0.94
        if ai_replied:
            # Realistic latency distribution: median ~680ms, P95 ~1850ms
            if rng.random() < 0.92:
                lat_ms = rng.randint(240, 1280)
            else:
                lat_ms = rng.randint(1350, 2450)
            _append("ai.first_reply", first_reply_ms=lat_ms, conc=conc_val)

        # 3. Handoff (~13%)
        if rng.random() < 0.13:
            _append("handoff.requested", conc=conc_val)

        # 4. Completed 7/7 enrollment
        completed = ai_replied and (rng.random() < channel_complete_prob[ch])
        if completed:
            _append("candidate.completed", conc=conc_val)

            # 5. Station booking (~78% of completed)
            if rng.random() < 0.78:
                _append("booking.created", conc=conc_val)

                # 6. Interviewed / showed up
                if rng.random() < channel_show_prob[ch]:
                    _append("booking.done", conc=conc_val)

                    # 7. Hired (~62% of interviewed)
                    if rng.random() < 0.62:
                        _append("candidate.hired", conc=conc_val)

        # 8. QA sampling (~28% of leads sampled by daily QA pipeline)
        if rng.random() < 0.28:
            qa_viol = 1 if rng.random() < 0.015 else 0
            gap_topic = rng.choice(KNOWLEDGE_GAP_TOPICS) if rng.random() < 0.35 else None
            _append("qa.sampled", qa_viol=qa_viol, gap_topic=gap_topic)

    # Bulk insert in chunks for fast PG + SQLite execution
    chunk_size = 2000
    for i in range(0, len(rows), chunk_size):
        session.bulk_insert_mappings(RecruitmentEventRow, rows[i : i + chunk_size])
    session.commit()
    return {"events_inserted": len(rows), "candidates_generated": cand_seq - 1}
