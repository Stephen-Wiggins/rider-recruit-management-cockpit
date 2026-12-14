from __future__ import annotations

import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import settings
from app.schemas import (
    ChannelMetric,
    CockpitOverviewResponse,
    ConcurrencyPoint,
    ConfigBundle,
    FilterOptionsResponse,
    FunnelStage,
    KnowledgeGapItem,
    KPISummary,
    QASummary,
    StationQuotaGap,
)

FORBIDDEN_PII_KEYS = frozenset(
    {
        "phone",
        "mobile",
        "tel",
        "telephone",
        "id_card",
        "id_number",
        "bank_card",
        "real_name",
        "candidate_name",
        "name_token",
        "phone_token",
        "name_masked",
        "phone_masked",
    }
)

_RAW_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d(?:[\s-]?\d{4}){2}(?!\d)")
_MASKED_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d\*{4}\d{4}(?!\d)")
_RAW_ID_RE = re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)")
_RAW_BANK_RE = re.compile(r"(?<!\d)(?:62\d{14,17}|4\d{15}|5[1-5]\d{14})(?!\d)")


def scan_payload_for_pii(payload: Any, path: str = "$") -> list[str]:
    """Recursively scan any JSON-like response body for PII keys or raw/masked PII values."""
    findings: list[str] = []
    if isinstance(payload, dict):
        for k, v in payload.items():
            kl = str(k).lower()
            child_path = f"{path}.{k}"
            if kl in FORBIDDEN_PII_KEYS:
                findings.append(f"forbidden_key:{child_path}")
            findings.extend(scan_payload_for_pii(v, child_path))
    elif isinstance(payload, list):
        for idx, item in enumerate(payload):
            findings.extend(scan_payload_for_pii(item, f"{path}[{idx}]"))
    elif isinstance(payload, str):
        if _RAW_PHONE_RE.search(payload):
            findings.append(f"raw_phone:{path}")
        if _MASKED_PHONE_RE.search(payload):
            findings.append(f"masked_phone:{path}")
        if _RAW_ID_RE.search(payload):
            findings.append(f"raw_id_card:{path}")
        if _RAW_BANK_RE.search(payload):
            findings.append(f"raw_bank_card:{path}")
    return findings


def _build_where_clause(
    channel: str | None = None,
    city: str | None = None,
    station_id: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> tuple[str, dict[str, Any]]:
    clauses: list[str] = ["1=1"]
    params: dict[str, Any] = {}
    if channel:
        clauses.append("channel = :channel")
        params["channel"] = channel
    if city:
        clauses.append("city = :city")
        params["city"] = city
    if station_id:
        clauses.append("station_id = :station_id")
        params["station_id"] = station_id
    if date_from:
        clauses.append("event_date >= :date_from")
        params["date_from"] = date_from
    if date_to:
        clauses.append("event_date <= :date_to")
        params["date_to"] = date_to
    return " AND ".join(clauses), params


def _pct(num: int, den: int) -> float:
    return round(100.0 * num / den, 2) if den > 0 else 0.0


def query_filter_options(session: Session, active_bundle: ConfigBundle) -> FilterOptionsResponse:
    channels = [
        r[0]
        for r in session.execute(
            text("SELECT DISTINCT channel FROM recruitment_events ORDER BY channel ASC")
        ).fetchall()
    ]
    cities = [
        r[0]
        for r in session.execute(
            text("SELECT DISTINCT city FROM recruitment_events ORDER BY city ASC")
        ).fetchall()
    ]
    bounds = session.execute(
        text("SELECT MIN(event_date), MAX(event_date), COUNT(*) FROM recruitment_events")
    ).fetchone()
    stations = [
        {"id": st.id, "name": st.name, "city": st.city}
        for st in active_bundle.stations
    ]
    return FilterOptionsResponse(
        channels=channels,
        cities=cities,
        stations=stations,
        min_date=bounds[0] if bounds else None,
        max_date=bounds[1] if bounds else None,
        total_events=int(bounds[2] or 0) if bounds else 0,
    )


def query_kpis(
    session: Session,
    where_sql: str,
    params: dict[str, Any],
) -> tuple[KPISummary, int]:
    row = session.execute(
        text(
            f"""
            SELECT
                COUNT(*) AS total_events,
                COUNT(DISTINCT CASE WHEN event_type = 'candidate.created' THEN candidate_id END) AS leads_total,
                COUNT(DISTINCT CASE WHEN event_type = 'ai.first_reply' THEN candidate_id END) AS ai_replied_total,
                COUNT(DISTINCT CASE WHEN event_type = 'candidate.completed' THEN candidate_id END) AS completed_total,
                COUNT(DISTINCT CASE WHEN event_type = 'booking.created' THEN candidate_id END) AS booked_total,
                COUNT(DISTINCT CASE WHEN event_type = 'booking.done' THEN candidate_id END) AS interviewed_total,
                COUNT(DISTINCT CASE WHEN event_type = 'handoff.requested' THEN candidate_id END) AS handoff_total,
                COUNT(DISTINCT CASE WHEN event_type = 'candidate.hired' THEN candidate_id END) AS hired_total,
                AVG(CASE WHEN event_type = 'ai.first_reply' THEN first_reply_ms END) AS avg_reply_ms
            FROM recruitment_events
            WHERE {where_sql}
            """
        ),
        params,
    ).fetchone()

    total_events = int(row[0] or 0) if row else 0
    leads = int(row[1] or 0) if row else 0
    ai_replied = int(row[2] or 0) if row else 0
    completed = int(row[3] or 0) if row else 0
    booked = int(row[4] or 0) if row else 0
    interviewed = int(row[5] or 0) if row else 0
    handoff = int(row[6] or 0) if row else 0
    hired = int(row[7] or 0) if row else 0
    avg_ms = round(float(row[8] or 0.0), 2) if row else 0.0

    # Exact nearest-rank P95 using ANSI SQL window functions (100% identical in PostgreSQL 16 & SQLite 3)
    p95_row = session.execute(
        text(
            f"""
            WITH lat AS (
                SELECT
                    first_reply_ms,
                    ROW_NUMBER() OVER (ORDER BY first_reply_ms ASC) AS rn,
                    COUNT(*) OVER () AS cnt
                FROM recruitment_events
                WHERE {where_sql}
                  AND event_type = 'ai.first_reply'
                  AND first_reply_ms IS NOT NULL
            )
            SELECT first_reply_ms
            FROM lat
            WHERE rn = CAST((cnt * 95 + 99) / 100 AS INTEGER)
            LIMIT 1
            """
        ),
        params,
    ).fetchone()
    p95_ms = round(float(p95_row[0]), 2) if p95_row and p95_row[0] is not None else 0.0

    kpis = KPISummary(
        leads_total=leads,
        ai_replied_total=ai_replied,
        ai_reception_rate=_pct(ai_replied, leads),
        completed_total=completed,
        completion_rate=_pct(completed, leads),
        ai_first_reply_avg_ms=avg_ms,
        ai_first_reply_p95_ms=p95_ms,
        booked_total=booked,
        interviewed_total=interviewed,
        booking_show_rate=_pct(interviewed, booked),
        handoff_total=handoff,
        handoff_rate=_pct(handoff, leads),
        hired_total=hired,
        hired_rate=_pct(hired, leads),
    )
    return kpis, total_events


def build_funnel(kpis: KPISummary) -> list[FunnelStage]:
    raw_stages = [
        ("leads", "进线", kpis.leads_total),
        ("completed", "完成报名", kpis.completed_total),
        ("booked", "预约面试", kpis.booked_total),
        ("interviewed", "实际到面", kpis.interviewed_total),
        ("hired", "成功入职", kpis.hired_total),
    ]
    out: list[FunnelStage] = []
    prev_count = kpis.leads_total
    for idx, (stage_key, label, cnt) in enumerate(raw_stages):
        step_rate = 100.0 if idx == 0 and cnt > 0 else _pct(cnt, prev_count)
        out.append(
            FunnelStage(
                stage=stage_key,
                label=label,
                count=cnt,
                rate_from_leads=_pct(cnt, kpis.leads_total),
                step_conversion_rate=step_rate,
            )
        )
        prev_count = cnt
    return out


def query_channels(session: Session, where_sql: str, params: dict[str, Any]) -> list[ChannelMetric]:
    rows = session.execute(
        text(
            f"""
            SELECT
                channel,
                COUNT(DISTINCT CASE WHEN event_type = 'candidate.created' THEN candidate_id END) AS leads,
                COUNT(DISTINCT CASE WHEN event_type = 'ai.first_reply' THEN candidate_id END) AS ai_replied,
                COUNT(DISTINCT CASE WHEN event_type = 'candidate.completed' THEN candidate_id END) AS completed,
                COUNT(DISTINCT CASE WHEN event_type = 'booking.created' THEN candidate_id END) AS booked,
                COUNT(DISTINCT CASE WHEN event_type = 'booking.done' THEN candidate_id END) AS interviewed,
                COUNT(DISTINCT CASE WHEN event_type = 'candidate.hired' THEN candidate_id END) AS hired
            FROM recruitment_events
            WHERE {where_sql}
            GROUP BY channel
            ORDER BY leads DESC, channel ASC
            """
        ),
        params,
    ).fetchall()
    return [
        ChannelMetric(
            channel=r[0],
            leads=int(r[1] or 0),
            ai_replied=int(r[2] or 0),
            completed=int(r[3] or 0),
            booked=int(r[4] or 0),
            interviewed=int(r[5] or 0),
            hired=int(r[6] or 0),
            completion_rate=_pct(int(r[3] or 0), int(r[1] or 0)),
            booking_show_rate=_pct(int(r[5] or 0), int(r[4] or 0)),
            hired_rate=_pct(int(r[6] or 0), int(r[1] or 0)),
        )
        for r in rows
    ]


def query_station_gaps(
    session: Session,
    where_sql: str,
    params: dict[str, Any],
    active_bundle: ConfigBundle,
    city: str | None = None,
    station_id: str | None = None,
) -> list[StationQuotaGap]:
    rows = session.execute(
        text(
            f"""
            SELECT
                station_id,
                COUNT(DISTINCT CASE WHEN event_type = 'booking.created' THEN candidate_id END) AS booked_cnt,
                COUNT(DISTINCT CASE WHEN event_type = 'candidate.hired' THEN candidate_id END) AS hired_cnt
            FROM recruitment_events
            WHERE {where_sql}
            GROUP BY station_id
            """
        ),
        params,
    ).fetchall()
    stats_map = {r[0]: (int(r[1] or 0), int(r[2] or 0)) for r in rows}

    gaps: list[StationQuotaGap] = []
    for st in active_bundle.stations:
        if city and st.city != city:
            continue
        if station_id and st.id != station_id:
            continue
        booked_cnt, hired_cnt = stats_map.get(st.id, (0, 0))
        gap = max(0, st.open_quota - hired_cnt)
        fill_rate = _pct(hired_cnt, st.open_quota) if st.open_quota > 0 else 100.0
        urgency: str = "high" if gap >= 15 else ("medium" if gap >= 6 else "normal")
        gaps.append(
            StationQuotaGap(
                station_id=st.id,
                station_name=st.name,
                city=st.city,
                open_quota=st.open_quota,
                hired_count=hired_cnt,
                booked_count=booked_cnt,
                quota_gap=gap,
                fill_rate=min(100.0, fill_rate),
                urgency=urgency,  # type: ignore[arg-type]
            )
        )
    gaps.sort(key=lambda x: (-x.quota_gap, x.station_id))
    return gaps


def query_concurrency(session: Session, where_sql: str, params: dict[str, Any]) -> list[ConcurrencyPoint]:
    cap = settings.design_concurrency_capacity
    rows = session.execute(
        text(
            f"""
            SELECT
                event_date AS bucket,
                MAX(concurrent_sessions) AS peak_conc,
                AVG(concurrent_sessions) AS avg_conc
            FROM recruitment_events
            WHERE {where_sql} AND concurrent_sessions IS NOT NULL
            GROUP BY event_date
            ORDER BY event_date ASC
            """
        ),
        params,
    ).fetchall()
    return [
        ConcurrencyPoint(
            bucket=str(r[0]),
            peak_concurrent_sessions=int(r[1] or 0),
            avg_concurrent_sessions=round(float(r[2] or 0.0), 2),
            design_capacity=cap,
            utilization_pct=round(100.0 * int(r[1] or 0) / max(1, cap), 2),
        )
        for r in rows
    ]


def query_qa_summary(session: Session, where_sql: str, params: dict[str, Any]) -> QASummary:
    row = session.execute(
        text(
            f"""
            SELECT
                COUNT(*) AS sampled_total,
                SUM(CASE WHEN qa_violation > 0 THEN 1 ELSE 0 END) AS violation_total
            FROM recruitment_events
            WHERE {where_sql} AND event_type = 'qa.sampled'
            """
        ),
        params,
    ).fetchone()
    sampled = int(row[0] or 0) if row else 0
    violations = int(row[1] or 0) if row else 0

    gap_rows = session.execute(
        text(
            f"""
            SELECT knowledge_gap_topic, COUNT(*) AS miss_cnt
            FROM recruitment_events
            WHERE {where_sql}
              AND event_type = 'qa.sampled'
              AND knowledge_gap_topic IS NOT NULL
            GROUP BY knowledge_gap_topic
            ORDER BY miss_cnt DESC, knowledge_gap_topic ASC
            LIMIT 8
            """
        ),
        params,
    ).fetchall()
    total_misses = sum(int(r[1] or 0) for r in gap_rows)
    gaps = [
        KnowledgeGapItem(
            topic=str(r[0]),
            miss_count=int(r[1] or 0),
            share_pct=_pct(int(r[1] or 0), total_misses),
        )
        for r in gap_rows
    ]
    return QASummary(
        sampled_total=sampled,
        violation_total=violations,
        violation_rate=_pct(violations, sampled),
        knowledge_gaps_top=gaps,
    )


def get_cockpit_overview(
    session: Session,
    active_bundle: ConfigBundle,
    channel: str | None = None,
    city: str | None = None,
    station_id: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> CockpitOverviewResponse:
    where_sql, params = _build_where_clause(
        channel=channel,
        city=city,
        station_id=station_id,
        date_from=date_from,
        date_to=date_to,
    )
    kpis, total_events = query_kpis(session, where_sql, params)
    overview = CockpitOverviewResponse(
        filters={
            "channel": channel,
            "city": city,
            "station_id": station_id,
            "date_from": date_from,
            "date_to": date_to,
        },
        total_events_matched=total_events,
        kpis=kpis,
        funnel=build_funnel(kpis),
        channels=query_channels(session, where_sql, params),
        stations_gap=query_station_gaps(
            session, where_sql, params, active_bundle, city=city, station_id=station_id
        ),
        concurrency=query_concurrency(session, where_sql, params),
        qa_summary=query_qa_summary(session, where_sql, params),
    )
    # Defense-in-depth: refuse to ever emit any PII field or raw/masked PII value from aggregate APIs (AC2)
    leaks = scan_payload_for_pii(overview.model_dump())
    if leaks:
        raise RuntimeError(f"PII_LEAK_GUARD_TRIGGERED: {leaks}")
    return overview
