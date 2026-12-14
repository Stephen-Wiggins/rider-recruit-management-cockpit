from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Any

from app.config import Settings, settings

DEFAULT_DEMO_JWT_SECRET = "demo-staff-jwt-hs256-secret"
ALLOWED_STAFF_ROLES = frozenset(
    {"admin", "ops_manager", "config_editor", "config_reviewer", "analyst", "auditor", "staff"}
)
ALL_STAFF_SCOPES = (
    "cockpit:read",
    "cockpit:export",
    "config:read",
    "config:write",
    "config:approve",
    "config:rollback",
    "events:read",
    "vault:detokenize",
)


class StaffAuthError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(frozen=True)
class StaffPrincipal:
    sub: str
    role: str
    scopes: tuple[str, ...]
    auth_mode: str  # "jwt_hs256" | "demo_dev_token"


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * ((4 - len(segment) % 4) % 4)
    return base64.urlsafe_b64decode(segment + pad)


def mint_staff_jwt(
    sub: str,
    role: str = "admin",
    scopes: list[str] | tuple[str, ...] | None = None,
    expires_in: int = 3600,
    secret: str | None = None,
    now_ts: int | None = None,
) -> str:
    """Mint an RFC 7519 HS256 JWT using Python stdlib only."""
    signing_secret = secret if secret is not None else settings.staff_jwt_secret
    iat = int(time.time()) if now_ts is None else int(now_ts)
    exp = iat + int(expires_in)
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": sub,
        "role": role,
        "scopes": list(scopes if scopes is not None else ALL_STAFF_SCOPES),
        "iat": iat,
        "exp": exp,
    }
    h_b64 = _b64url_encode(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    p_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    sig = hmac.new(signing_secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{p_b64}.{_b64url_encode(sig)}"


def verify_staff_jwt(
    token: str,
    required_scope: str | None = None,
    cfg: Settings | None = None,
    now_ts: int | None = None,
) -> StaffPrincipal:
    active_cfg = cfg or settings
    if active_cfg.app_env.lower() == "production" and (
        not active_cfg.staff_jwt_secret or active_cfg.staff_jwt_secret == DEFAULT_DEMO_JWT_SECRET
    ):
        raise StaffAuthError(
            500,
            "STAFF_AUTH_MISCONFIGURED",
            "Production requires a non-default STAFF_JWT_SECRET.",
        )

    parts = token.split(".")
    if len(parts) != 3:
        raise StaffAuthError(401, "STAFF_JWT_INVALID", "Malformed staff JWT.")

    h_b64, p_b64, sig_b64 = parts
    try:
        header: dict[str, Any] = json.loads(_b64url_decode(h_b64).decode("utf-8"))
        payload: dict[str, Any] = json.loads(_b64url_decode(p_b64).decode("utf-8"))
        sig_bytes = _b64url_decode(sig_b64)
    except Exception as exc:
        raise StaffAuthError(401, "STAFF_JWT_INVALID", f"Unable to decode staff JWT: {exc}") from exc

    if header.get("alg") != "HS256":
        raise StaffAuthError(401, "STAFF_JWT_ALG_UNSUPPORTED", "Only HS256 staff JWT is accepted.")

    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    expected_sig = hmac.new(
        active_cfg.staff_jwt_secret.encode("utf-8"),
        signing_input,
        hashlib.sha256,
    ).digest()
    if not hmac.compare_digest(sig_bytes, expected_sig):
        raise StaffAuthError(401, "STAFF_JWT_SIGNATURE_INVALID", "Invalid staff JWT signature.")

    now = int(time.time()) if now_ts is None else int(now_ts)
    exp = payload.get("exp")
    if not isinstance(exp, (int, float)) or int(exp) <= now:
        raise StaffAuthError(401, "STAFF_JWT_EXPIRED", "Staff JWT has expired.")

    sub = str(payload.get("sub") or "").strip()
    role = str(payload.get("role") or "").strip()
    raw_scopes = payload.get("scopes")
    if not sub or role not in ALLOWED_STAFF_ROLES or not isinstance(raw_scopes, list):
        raise StaffAuthError(403, "STAFF_CLAIMS_INVALID", "Staff JWT missing valid sub/role/scopes.")

    scopes = tuple(str(s) for s in raw_scopes)
    if required_scope and "*" not in scopes and required_scope not in scopes:
        raise StaffAuthError(
            403,
            "STAFF_SCOPE_FORBIDDEN",
            f"Staff JWT lacks required scope '{required_scope}'.",
        )

    return StaffPrincipal(sub=sub, role=role, scopes=scopes, auth_mode="jwt_hs256")


def authenticate_staff_authorization(
    authorization: str | None,
    required_scope: str | None = None,
    cfg: Settings | None = None,
) -> StaffPrincipal:
    active_cfg = cfg or settings
    if not authorization or not authorization.lower().startswith("bearer "):
        raise StaffAuthError(401, "STAFF_AUTH_REQUIRED", "Staff Bearer JWT required.")

    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise StaffAuthError(401, "STAFF_AUTH_REQUIRED", "Empty staff Bearer token.")

    if token.startswith("staff-") and token.count(".") != 2:
        if active_cfg.app_env.lower() == "production" or not active_cfg.allow_demo_staff_token:
            raise StaffAuthError(
                401,
                "STAFF_DEMO_TOKEN_DISABLED",
                "Demo staff prefix tokens are disabled; provide a signed HS256 staff JWT.",
            )
        return StaffPrincipal(
            sub=token,
            role="admin",
            scopes=ALL_STAFF_SCOPES,
            auth_mode="demo_dev_token",
        )

    return verify_staff_jwt(token=token, required_scope=required_scope, cfg=active_cfg)
