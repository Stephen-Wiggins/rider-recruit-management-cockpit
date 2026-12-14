#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PYTHON_BIN="${PYTHON_BIN:-python3}"
PYTEST_BIN="${PYTEST_BIN:-pytest}"
RUFF_BIN="${RUFF_BIN:-ruff}"

echo "==> 1/6 Ruff lint"
"$RUFF_BIN" check app tests scripts

echo "==> 2/6 Pytest unit, contract, zero-PII, dual-approval, watermark & strict DB tests"
"$PYTEST_BIN" -v --cov=app --cov-report=term-missing

echo "==> 3/6 Generate >=12,000 synthetic events & run independent SQL reconciliation (AC1)"
DATABASE_URL="sqlite:///./cockpit_verify.db" "$PYTHON_BIN" scripts/generate_events.py --count 12000
DATABASE_URL="sqlite:///./cockpit_verify.db" "$PYTHON_BIN" scripts/reconcile_sql.py --database-url "sqlite:///./cockpit_verify.db"
rm -f ./cockpit_verify.db

echo "==> 4/6 Audit production dependency licenses (zero GPL/AGPL/LGPL/MPL)"
if [ -f web/package-lock.json ]; then
  "$PYTHON_BIN" scripts/check_licenses.py --prod-from pyproject.toml --npm-lock web/package-lock.json --min-count 10
else
  "$PYTHON_BIN" scripts/check_licenses.py --prod-from pyproject.toml --min-count 10
fi

echo "==> 5/6 Export & validate OpenAPI schema"
"$PYTHON_BIN" scripts/export_openapi.py

if [ -d web ] && [ -f web/package.json ] && [ "${SKIP_WEB_BUILD:-0}" != "1" ]; then
  echo "==> 6/6 Build PC React + Ant Design frontend"
  (cd web && npm run build)
fi

echo "==> ALL VERIFICATION CHECKS PASSED!"
