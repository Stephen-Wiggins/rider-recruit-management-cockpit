#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"

echo "==> 1. Healthz check (PostgreSQL + Valkey + >=12k events)"
curl -sf "$BASE_URL/healthz"
echo ""

echo "==> 2. Issue signed HS256 dev staff tokens (editor & reviewer)"
TOK_EDITOR=$(curl -sf -X POST "$BASE_URL/api/v1/auth/dev-token?persona=cfg_editor_1" | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")
TOK_REVIEWER=$(curl -sf -X POST "$BASE_URL/api/v1/auth/dev-token?persona=cfg_reviewer_2" | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")
TOK_ADMIN=$(curl -sf -X POST "$BASE_URL/api/v1/auth/dev-token?persona=ops_admin" | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")

echo "==> 3. Verify aggregate cockpit overview & 4-dimension filters"
curl -sf -H "Authorization: Bearer $TOK_ADMIN" "$BASE_URL/api/v1/cockpit/overview" | python3 -c "import sys,json; d=json.load(sys.stdin); assert d['total_events_matched'] >= 10000; assert d['kpis']['leads_total'] > 0; assert len(d['funnel']) == 5; print('Overview OK: events=', d['total_events_matched'], 'leads=', d['kpis']['leads_total'])"
curl -sf -H "Authorization: Bearer $TOK_ADMIN" "$BASE_URL/api/v1/cockpit/overview?city=%E6%B5%8B%E8%AF%95%E5%B8%82&channel=poster_qr" | python3 -c "import sys,json; d=json.load(sys.stdin); assert d['filters']['city']=='测试市' and d['filters']['channel']=='poster_qr'; print('Filtered overview OK: matched=', d['total_events_matched'])"

echo "==> 4. Verify Task 1 config JSON contract (llm_visible=false -> FORBID_SEND_TO_LLM)"
curl -sf -H "Authorization: Bearer $TOK_ADMIN" "$BASE_URL/api/v1/config/task1-export" | python3 -c "import sys,json; d=json.load(sys.stdin); assert 'phone' in d['forbidden_llm_fields'] and 'id_card' in d['forbidden_llm_fields']; m={f['key']: f for f in d['collection_fields']}; assert m['phone']['llm_policy']=='FORBID_SEND_TO_LLM' and m['phone']['send_to_llm'] is False; print('Task 1 export contract OK:', d['forbidden_llm_fields'])"

echo "==> 5. Verify watermarked CSV & XLSX export + audit log"
curl -sf -X POST "$BASE_URL/api/v1/cockpit/export" -H "Authorization: Bearer $TOK_REVIEWER" -H "Content-Type: application/json" -d '{"format":"csv","city":"测试市"}' | head -n 2 | grep -q "WATERMARK"
curl -sf -X POST "$BASE_URL/api/v1/cockpit/export" -H "Authorization: Bearer $TOK_REVIEWER" -H "Content-Type: application/json" -d '{"format":"xlsx"}' -o /tmp/cockpit_smoke.xlsx
python3 -c "import zipfile; z=zipfile.ZipFile('/tmp/cockpit_smoke.xlsx'); txt=z.read('xl/worksheets/sheet1.xml').decode('utf-8'); assert 'WATERMARK' in txt and 'headerFooter' in txt; print('XLSX watermark verified!')"
curl -sf -H "Authorization: Bearer $TOK_ADMIN" "$BASE_URL/api/v1/cockpit/exports" | python3 -c "import sys,json; d=json.load(sys.stdin); assert len(d) >= 2; print('Export audit log count:', len(d))"

echo "ALL LIVE CURL SMOKE CHECKS PASSED!"
