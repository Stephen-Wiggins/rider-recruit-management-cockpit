#!/usr/bin/env python3
"""Dual-process PostgreSQL concurrency test for AC4 serialized publish/rollback."""

from __future__ import annotations

import argparse
import json
import multiprocessing
import sys
from pathlib import Path

from sqlalchemy import func, select

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings  # noqa: E402
from app.config_service import (  # noqa: E402
    ConfigWorkflowError,
    approve_and_publish_draft,
    create_draft,
    get_active_bundle,
    submit_draft,
)
from app.db import ConfigVersionRow, DatabaseManager, OutboxEventRow  # noqa: E402
from app.schemas import ConfigBundle, CreateDraftRequest  # noqa: E402
from app.seed_data import ensure_initial_config  # noqa: E402


def _worker_approve(
    database_url: str,
    draft_id: str,
    reviewer: str,
    barrier: multiprocessing.Barrier,
    result_queue: multiprocessing.Queue,
) -> None:
    mgr = DatabaseManager(database_url=database_url, require_postgres=True)
    barrier.wait()
    with mgr.session() as session:
        try:
            _, ver = approve_and_publish_draft(session, draft_id, reviewer=reviewer, comment="Concurrent PG approve")
            result_queue.put({"draft_id": draft_id, "status": "published", "version_no": ver.version_no})
        except ConfigWorkflowError as exc:
            result_queue.put({"draft_id": draft_id, "status": "error", "http": exc.status_code, "code": exc.code})
        except Exception as exc:  # pragma: no cover
            result_queue.put({"draft_id": draft_id, "status": "unexpected", "error": repr(exc)})


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify cross-process PostgreSQL serialization on concurrent publish.")
    parser.add_argument("--database-url", default=settings.database_url)
    args = parser.parse_args()

    if not args.database_url.startswith("postgresql"):
        print("ERROR: test_pg_concurrency.py requires a live PostgreSQL DATABASE_URL", file=sys.stderr)
        return 1

    mgr = DatabaseManager(database_url=args.database_url, require_postgres=True)
    with mgr.session() as s:
        ensure_initial_config(s)
        base_row, base_bundle = get_active_bundle(s)
        base_v = base_row.version_no
        outbox_before = int(s.scalar(select(func.count(OutboxEventRow.id))) or 0)

        b_a = ConfigBundle.model_validate(json.loads(json.dumps(base_bundle.model_dump())))
        b_b = ConfigBundle.model_validate(json.loads(json.dumps(base_bundle.model_dump())))
        b_a.stations[0].open_quota += 5
        b_b.flow_nodes[0].enabled = not b_b.flow_nodes[0].enabled

        dr_a = create_draft(s, CreateDraftRequest(summary="PG Concurrent Draft A", bundle=b_a), actor="pg_editor_a")
        dr_b = create_draft(s, CreateDraftRequest(summary="PG Concurrent Draft B", bundle=b_b), actor="pg_editor_b")
        submit_draft(s, dr_a.draft_id, actor="pg_editor_a")
        submit_draft(s, dr_b.draft_id, actor="pg_editor_b")

    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    q: multiprocessing.Queue = ctx.Queue()

    p1 = ctx.Process(target=_worker_approve, args=(args.database_url, dr_a.draft_id, "pg_reviewer_1", barrier, q))
    p2 = ctx.Process(target=_worker_approve, args=(args.database_url, dr_b.draft_id, "pg_reviewer_2", barrier, q))
    p1.start()
    p2.start()
    p1.join(timeout=30)
    p2.join(timeout=30)

    results = [q.get(timeout=5), q.get(timeout=5)]
    with mgr.session() as s:
        latest_v = int(s.scalar(select(func.max(ConfigVersionRow.version_no))) or 0)
        outbox_after = int(s.scalar(select(func.count(OutboxEventRow.id))) or 0)

    published = [r for r in results if r["status"] == "published"]
    stale = [r for r in results if r.get("status") == "error" and r.get("http") == 409 and r.get("code") == "STALE_BASE_VERSION"]

    summary = {
        "base_version": base_v,
        "latest_version": latest_v,
        "outbox_delta": outbox_after - outbox_before,
        "results": results,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    assert len(published) == 1, f"Expected exactly 1 winner, got {results}"
    assert len(stale) == 1, f"Expected exactly 1 409 STALE_BASE_VERSION, got {results}"
    assert latest_v == base_v + 1, f"Expected latest_version={base_v + 1}, got {latest_v}"
    assert outbox_after - outbox_before == 1, f"Expected outbox_delta=1, got {outbox_after - outbox_before}"
    print("DUAL-PROCESS POSTGRESQL CONCURRENCY TEST PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
