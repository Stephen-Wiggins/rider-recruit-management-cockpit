from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    app_env: str = os.getenv("APP_ENV", "dev")  # dev | production
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./cockpit_dev.db")
    require_postgres: bool = os.getenv("REQUIRE_POSTGRES", "false").lower() == "true"
    redis_url: str = os.getenv("REDIS_URL", "")
    staff_jwt_secret: str = os.getenv("STAFF_JWT_SECRET", "demo-staff-jwt-hs256-secret")
    allow_demo_staff_token: bool = os.getenv("ALLOW_DEMO_STAFF_TOKEN", "false").lower() == "true"
    webhook_hmac_secret: str = os.getenv("WEBHOOK_HMAC_SECRET", "demo-contract-v1-hmac-secret")
    task1_webhook_url: str = os.getenv("TASK1_WEBHOOK_URL", "")
    design_concurrency_capacity: int = int(os.getenv("DESIGN_CONCURRENCY_CAPACITY", "120"))
    auto_seed_events: int = int(os.getenv("AUTO_SEED_EVENTS", "12000"))


settings = Settings()
