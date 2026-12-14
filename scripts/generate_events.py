#!/usr/bin/env python3
"""Generate >=10,000 deterministic synthetic recruitment events (zero PII) into the configured DB."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings  # noqa: E402
from app.db import DatabaseManager  # noqa: E402
from app.seed_data import ensure_initial_config, generate_synthetic_events  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate >=10,000 synthetic recruitment events.")
    parser.add_argument("--count", type=int, default=12000, help="Target minimum number of events (default: 12000)")
    parser.add_argument("--seed", type=int, default=20261215, help="Deterministic RNG seed")
    parser.add_argument("--database-url", default=settings.database_url, help="Target SQLAlchemy DATABASE_URL")
    args = parser.parse_args()

    mgr = DatabaseManager(database_url=args.database_url, require_postgres=settings.require_postgres)
    with mgr.session() as session:
        ensure_initial_config(session)
        stats = generate_synthetic_events(session, target_events=args.count, seed=args.seed, reset=True)
    print(json.dumps({"database_url": args.database_url.split("@")[-1], **stats}, ensure_ascii=False))
    if stats["events_inserted"] < 10000:
        print("ERROR: Expected >= 10,000 events for AC1!", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
