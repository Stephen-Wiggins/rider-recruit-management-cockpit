export type PersonaKey = "ops_admin" | "cfg_editor_1" | "cfg_reviewer_2" | "data_analyst";

export interface FilterOptions {
  channels: string[];
  cities: string[];
  stations: { id: string; name: string; city: string }[];
  min_date: string | null;
  max_date: string | null;
  total_events: number;
}

export interface KPISummary {
  leads_total: number;
  ai_replied_total: number;
  ai_reception_rate: number;
  completed_total: number;
  completion_rate: number;
  ai_first_reply_avg_ms: number;
  ai_first_reply_p95_ms: number;
  booked_total: number;
  interviewed_total: number;
  booking_show_rate: number;
  handoff_total: number;
  handoff_rate: number;
  hired_total: number;
  hired_rate: number;
}

export interface FunnelStage {
  stage: string;
  label: string;
  count: number;
  rate_from_leads: number;
  step_conversion_rate: number;
}

export interface ChannelMetric {
  channel: string;
  leads: number;
  ai_replied: number;
  completed: number;
  booked: number;
  interviewed: number;
  hired: number;
  completion_rate: number;
  booking_show_rate: number;
  hired_rate: number;
}

export interface StationQuotaGap {
  station_id: string;
  station_name: string;
  city: string;
  open_quota: number;
  hired_count: number;
  booked_count: number;
  quota_gap: number;
  fill_rate: number;
  urgency: "high" | "medium" | "normal";
}

export interface ConcurrencyPoint {
  bucket: string;
  peak_concurrent_sessions: number;
  avg_concurrent_sessions: number;
  design_capacity: number;
  utilization_pct: number;
}

export interface QASummary {
  sampled_total: number;
  violation_total: number;
  violation_rate: number;
  knowledge_gaps_top: { topic: string; miss_count: number; share_pct: number }[];
}

export interface CockpitOverview {
  filters: Record<string, string | null>;
  total_events_matched: number;
  kpis: KPISummary;
  funnel: FunnelStage[];
  channels: ChannelMetric[];
  stations_gap: StationQuotaGap[];
  concurrency: ConcurrencyPoint[];
  qa_summary: QASummary;
}

export interface CollectionFieldConfig {
  key: string;
  label: string;
  required: boolean;
  sensitivity_level: "L1" | "L2" | "L3";
  llm_visible: boolean;
  retention_days: number;
}

export interface FlowNodeConfig {
  node_id: string;
  label: string;
  enabled: boolean;
  order: number;
  branch_type: string;
  stop_immediately: boolean;
}

export interface PolicyDocConfig {
  doc_id: string;
  city: string;
  doc_name: string;
  version: string;
  format: "markdown" | "csv";
  status: "draft" | "published" | "archived";
  content: string;
}

export interface StationConfig {
  id: string;
  city: string;
  name: string;
  lat: number;
  lng: number;
  open_quota: number;
  address: string;
  virtual_phone: string;
  active: boolean;
}

export interface StaffAccountConfig {
  id: string;
  username: string;
  display_name: string;
  role: string;
  scopes: string[];
  active: boolean;
}

export interface ConfigBundle {
  collection_fields: CollectionFieldConfig[];
  flow_nodes: FlowNodeConfig[];
  policy_docs: PolicyDocConfig[];
  stations: StationConfig[];
  staff_accounts: StaffAccountConfig[];
}

export interface ConfigVersionDetail {
  version_no: number;
  summary: string;
  created_by: string;
  approved_by: string;
  rollback_from_version: number | null;
  published_at: string;
  diff_count: number;
  diff: Record<string, unknown>[];
  bundle: ConfigBundle;
}

export interface ConfigVersionSummary {
  version_no: number;
  summary: string;
  created_by: string;
  approved_by: string;
  rollback_from_version: number | null;
  published_at: string;
  diff_count: number;
}

export interface ConfigDraft {
  draft_id: string;
  base_version: number;
  status: "draft" | "pending_review" | "published" | "rejected";
  summary: string;
  created_by: string;
  reviewed_by: string | null;
  review_comment: string | null;
  published_version: number | null;
  diff: Record<string, unknown>[];
  bundle: ConfigBundle;
  created_at: string;
  updated_at: string;
}

export interface ExportAudit {
  export_id: string;
  actor: string;
  format: "csv" | "xlsx";
  filters: Record<string, string | null>;
  row_count: number;
  watermark_text: string;
  sha256: string;
  created_at: string;
}

async function reqJson<T>(url: string, token: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(init?.headers || {}),
    },
  });
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const err = await res.json();
      msg = err.message ? `[${err.code}] ${err.message}` : msg;
    } catch {
      // ignore parse error
    }
    throw new Error(msg);
  }
  return res.json() as Promise<T>;
}

export async function fetchAuthMe(token: string): Promise<{
  sub: string;
  role: string;
  scopes: string[];
  auth_mode: string;
  app_env: string;
}> {
  return reqJson("/api/v1/auth/me", token);
}

export async function fetchDevToken(persona: PersonaKey): Promise<{
  sub: string;
  role: string;
  scopes: string[];
  access_token: string;
}> {
  return reqJson(`/api/v1/auth/dev-token?persona=${encodeURIComponent(persona)}`, "", { method: "POST" });
}

export async function fetchFilters(token: string): Promise<FilterOptions> {
  return reqJson("/api/v1/cockpit/filters", token);
}

export async function fetchOverview(
  token: string,
  params: { channel?: string; city?: string; station_id?: string; date_from?: string; date_to?: string }
): Promise<CockpitOverview> {
  const qs = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v) qs.set(k, v);
  });
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return reqJson(`/api/v1/cockpit/overview${suffix}`, token);
}

export async function downloadExport(
  token: string,
  payload: { format: "csv" | "xlsx"; channel?: string; city?: string; station_id?: string; date_from?: string; date_to?: string }
): Promise<{ filename: string; exportId: string; watermark: string }> {
  const res = await fetch("/api/v1/cockpit/export", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ message: `HTTP ${res.status}` }));
    throw new Error(err.message || `HTTP ${res.status}`);
  }
  const blob = await res.blob();
  const exportId = res.headers.get("x-export-id") || "export";
  const watermark = res.headers.get("x-watermark") || "";
  const filename = `cockpit_${exportId}.${payload.format}`;
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  URL.revokeObjectURL(a.href);
  return { filename, exportId, watermark };
}

export async function fetchExportAudits(token: string): Promise<ExportAudit[]> {
  return reqJson("/api/v1/cockpit/exports", token);
}

export async function fetchCurrentConfig(token: string): Promise<ConfigVersionDetail> {
  return reqJson("/api/v1/config/current", token);
}

export async function fetchConfigVersions(token: string): Promise<ConfigVersionSummary[]> {
  return reqJson("/api/v1/config/versions", token);
}

export async function fetchDrafts(token: string): Promise<ConfigDraft[]> {
  return reqJson("/api/v1/config/drafts", token);
}

export async function createDraftApi(token: string, summary: string, bundle: ConfigBundle): Promise<ConfigDraft> {
  return reqJson("/api/v1/config/drafts", token, {
    method: "POST",
    body: JSON.stringify({ summary, bundle }),
  });
}

export async function submitDraftApi(token: string, draftId: string): Promise<ConfigDraft> {
  return reqJson(`/api/v1/config/drafts/${draftId}/submit`, token, { method: "POST" });
}

export async function rebaseDraftApi(
  token: string,
  draftId: string,
  bundle?: ConfigBundle
): Promise<ConfigDraft> {
  return reqJson(`/api/v1/config/drafts/${draftId}/rebase`, token, {
    method: "POST",
    ...(bundle ? { body: JSON.stringify(bundle) } : {}),
  });
}

export async function approveDraftApi(token: string, draftId: string, comment: string): Promise<unknown> {
  return reqJson(`/api/v1/config/drafts/${draftId}/approve`, token, {
    method: "POST",
    body: JSON.stringify({ comment }),
  });
}

export async function rollbackVersionApi(token: string, versionNo: number, comment: string): Promise<ConfigVersionDetail> {
  return reqJson(`/api/v1/config/versions/${versionNo}/rollback`, token, {
    method: "POST",
    body: JSON.stringify({ comment }),
  });
}

export async function fetchTask1Export(token: string): Promise<Record<string, unknown>> {
  return reqJson("/api/v1/config/task1-export", token);
}

export async function fetchConfigDiff(
  token: string,
  fromVersion: number,
  toVersion: number
): Promise<{ from_version: number; to_version: number; diff_count: number; diff: unknown[] }> {
  return reqJson(`/api/v1/config/diff?from_version=${fromVersion}&to_version=${toVersion}`, token);
}
