#!/usr/bin/env python3
"""Independent SQL reconciliation script for AC1: compares raw SQL KPIs against cockpit API."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.auth import mint_staff_jwt  # noqa: E402
from app.config import settings  # noqa: E402


def compute_sql_kpis(
    database_url: str,
    channel: str | None = None,
    city: str | None = None,
    station_id: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
    eng = create_engine(database_url, connect_args=connect_args)

    clauses = ["1=1"]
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
    where_sql = " AND ".join(clauses)

    with eng.connect() as conn:
        row = conn.execute(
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
                    AVG(CASE WHEN event_type = 'ai.first_reply' THEN first_reply_ms END) AS avg_ms
                FROM recruitment_events
                WHERE {where_sql}
                """
            ),
            params,
        ).fetchone()
        p95_row = conn.execute(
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

    assert row is not None
    total_events = int(row[0] or 0)
    leads = int(row[1] or 0)
    ai_replied = int(row[2] or 0)
    completed = int(row[3] or 0)
    booked = int(row[4] or 0)
    interviewed = int(row[5] or 0)
    handoff = int(row[6] or 0)
    hired = int(row[7] or 0)
    avg_ms = round(float(row[8] or 0.0), 2)
    p95_ms = round(float(p95_row[0]), 2) if p95_row and p95_row[0] is not None else 0.0

    def _pct(a: int, b: int) -> float:
        return round(100.0 * a / b, 2) if b > 0 else 0.0

    return {
        "total_events_matched": total_events,
        "leads_total": leads,
        "ai_replied_total": ai_replied,
        "ai_reception_rate": _pct(ai_replied, leads),
        "completed_total": completed,
        "completion_rate": _pct(completed, leads),
        "ai_first_reply_avg_ms": avg_ms,
        "ai_first_reply_p95_ms": p95_ms,
        "booked_total": booked,
        "interviewed_total": interviewed,
        "booking_show_rate": _pct(interviewed, booked),
        "handoff_total": handoff,
        "handoff_rate": _pct(handoff, leads),
        "hired_total": hired,
        "hired_rate": _pct(hired, leads),
    }


def _fetch_api_overview(base_url: str, token: str, filters: dict[str, str]) -> dict[str, Any]:
    qs = urllib.parse.urlencode(filters)
    url = f"{base_url.rstrip('/')}/api/v1/cockpit/overview" + (f"?{qs}" if qs else "")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description="Reconcile all 7 cockpit KPIs against independent raw SQL.")
    parser.add_argument("--database-url", default=settings.database_url)
    parser.add_argument("--api-base-url", default="", help="Optional live API base URL (if omitted, uses FastAPI TestClient)")
    args = parser.parse_args()

    token = mint_staff_jwt(sub="sql_reconciler", role="auditor", scopes=["cockpit:read"])
    scenarios: list[tuple[str, dict[str, str]]] = [
        ("all_events_unfiltered", {}),
        ("city_filter", {"city": "测试市"}),
        ("channel_filter", {"channel": "poster_qr"}),
        ("station_and_date_filter", {"station_id": "st_cs_01", "date_from": "2026-11-20", "date_to": "2026-12-10"}),
    ]

    client = None
    if not args.api_base_url:
        from fastapi.testclient import TestClient

        from app.main import app

        client = TestClient(app)

    report: list[dict[str, Any]] = []
    for name, flt in scenarios:
        sql_res = compute_sql_kpis(args.database_url, **flt)
        if args.api_base_url:
            api_body = _fetch_api_overview(args.api_base_url, token, flt)
        else:
            assert client is not None
            r = client.get("/api/v1/cockpit/overview", params=flt, headers={"Authorization": f"Bearer {token}"})
            assert r.status_code == 200, r.text
            api_body = r.json()

        api_flat = {"total_events_matched": api_body["total_events_matched"], **api_body["kpis"]}
        mismatches = {
            k: {"sql": sql_res[k], "api": api_flat.get(k)}
            for k in sql_res
            if sql_res[k] != api_flat.get(k)
        }
        if mismatches:
            print(f"SQL RECONCILIATION MISMATCH in {name}: {json.dumps(mismatches, ensure_ascii=False)}", file=sys.stderr)
            return 1
        if name == "all_events_unfiltered" and sql_res["total_events_matched"] < 10000:
            print(f"ERROR: total_events_matched={sql_res['total_events_matched']} < 10000", file=sys.stderr)
            return 1
        report.append({"scenario": name, "filters": flt, "matched_fields": len(sql_res), "kpis": sql_res})

    print(json.dumps({"status": "RECONCILED_EXACT_MATCH", "scenarios": report}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
