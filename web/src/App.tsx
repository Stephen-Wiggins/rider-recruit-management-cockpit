import React, { useCallback, useEffect, useState } from "react";
import {
  Alert,
  Badge,
  Button,
  Card,
  Col,
  Drawer,
  Input,
  InputNumber,
  Layout,
  Modal,
  Progress,
  Row,
  Select,
  Space,
  Statistic,
  Switch,
  Table,
  Tabs,
  Tag,
  Typography,
  message,
} from "antd";
import {
  AuditOutlined,
  CheckCircleOutlined,
  CodeOutlined,
  DashboardOutlined,
  DownloadOutlined,
  HistoryOutlined,
  RollbackOutlined,
  SafetyCertificateOutlined,
  SettingOutlined,
  SwapOutlined,
} from "@ant-design/icons";
import {
  CockpitOverview,
  ConfigBundle,
  ConfigDraft,
  ConfigVersionDetail,
  ConfigVersionSummary,
  ExportAudit,
  FilterOptions,
  PersonaKey,
  approveDraftApi,
  createDraftApi,
  downloadExport,
  fetchAuthMe,
  fetchConfigDiff,
  fetchConfigVersions,
  fetchCurrentConfig,
  fetchDevToken,
  fetchDrafts,
  fetchExportAudits,
  fetchFilters,
  fetchOverview,
  fetchTask1Export,
  rebaseDraftApi,
  rollbackVersionApi,
  submitDraftApi,
} from "./api";

const { Header, Content } = Layout;
const { Text } = Typography;

const FUNNEL_COLORS = ["#1668dc", "#2563eb", "#0891b2", "#0d9488", "#16a34a"];

function ConcurrencyChart({ data }: { data: CockpitOverview["concurrency"] }) {
  if (!data.length) return <Text type="secondary">当前筛选条件下暂无并发曲线数据</Text>;
  const width = 620;
  const height = 200;
  const padL = 42;
  const padR = 16;
  const padT = 18;
  const padB = 28;
  const cap = data[0].design_capacity || 120;
  const maxY = Math.max(cap * 1.15, ...data.map((d) => d.peak_concurrent_sessions), 20);
  const stepX = data.length > 1 ? (width - padL - padR) / (data.length - 1) : 0;

  const yPos = (v: number) => padT + (1 - v / maxY) * (height - padT - padB);
  const points = data.map((d, i) => `${padL + i * stepX},${yPos(d.peak_concurrent_sessions)}`).join(" ");
  const capY = yPos(cap);

  return (
    <svg viewBox={`0 0 ${width} ${height}`} style={{ width: "100%", height: 210 }}>
      <line x1={padL} y1={height - padB} x2={width - padR} y2={height - padB} stroke="#cbd5e1" />
      <line x1={padL} y1={padT} x2={padL} y2={height - padB} stroke="#cbd5e1" />
      {/* Design capacity reference line */}
      <line x1={padL} y1={capY} x2={width - padR} y2={capY} stroke="#ef4444" strokeDasharray="6 4" strokeWidth={1.8} />
      <text x={width - padR - 4} y={capY - 5} textAnchor="end" fontSize="11" fill="#dc2626" fontWeight="600">
        设计容量线 ({cap})
      </text>
      <polyline fill="none" stroke="#1668dc" strokeWidth={2.2} points={points} />
      {data.map((d, i) => (
        <circle key={d.bucket} cx={padL + i * stepX} cy={yPos(d.peak_concurrent_sessions)} r={2.8} fill="#1668dc">
          <title>{`${d.bucket}: 峰值 ${d.peak_concurrent_sessions} / 容量 ${cap} (${d.utilization_pct}%)`}</title>
        </circle>
      ))}
      <text x={padL} y={height - 8} fontSize="10" fill="#64748b">
        {data[0].bucket}
      </text>
      <text x={width - padR} y={height - 8} textAnchor="end" fontSize="10" fill="#64748b">
        {data[data.length - 1].bucket}
      </text>
      <text x={padL - 6} y={padT + 8} textAnchor="end" fontSize="10" fill="#64748b">
        {Math.round(maxY)}
      </text>
      <text x={padL - 6} y={height - padB} textAnchor="end" fontSize="10" fill="#64748b">
        0
      </text>
    </svg>
  );
}

export default function App() {
  const [persona, setPersona] = useState<PersonaKey>("ops_admin");
  const [token, setToken] = useState<string>("");
  const [roleLabel, setRoleLabel] = useState<string>("未登录");
  const [devAuthAvailable, setDevAuthAvailable] = useState<boolean>(true);
  const [jwtModalOpen, setJwtModalOpen] = useState<boolean>(false);
  const [manualJwtInput, setManualJwtInput] = useState<string>("");

  const [filterOpts, setFilterOpts] = useState<FilterOptions | null>(null);
  const [channel, setChannel] = useState<string | undefined>();
  const [city, setCity] = useState<string | undefined>();
  const [stationId, setStationId] = useState<string | undefined>();
  const [dateFrom, setDateFrom] = useState<string>("");
  const [dateTo, setDateTo] = useState<string>("");

  const [overview, setOverview] = useState<CockpitOverview | null>(null);
  const [loading, setLoading] = useState<boolean>(false);

  const [activeConfig, setActiveConfig] = useState<ConfigVersionDetail | null>(null);
  const [editBundle, setEditBundle] = useState<ConfigBundle | null>(null);
  const [draftSummary, setDraftSummary] = useState<string>("调整字段大模型可见性与站点名额");
  const [versions, setVersions] = useState<ConfigVersionSummary[]>([]);
  const [drafts, setDrafts] = useState<ConfigDraft[]>([]);

  const [auditDrawerOpen, setAuditDrawerOpen] = useState(false);
  const [exportAudits, setExportAudits] = useState<ExportAudit[]>([]);
  const [task1DrawerOpen, setTask1DrawerOpen] = useState(false);
  const [task1Json, setTask1Json] = useState<Record<string, unknown> | null>(null);
  const [diffModal, setDiffModal] = useState<{ title: string; data: unknown } | null>(null);

  const loginWithJwt = useCallback(async (rawJwt: string) => {
    const cleaned = rawJwt.trim().replace(/^Bearer\s+/i, "");
    if (!cleaned) {
      message.warning("请输入有效的员工 HS256 Bearer JWT");
      return;
    }
    try {
      const me = await fetchAuthMe(cleaned);
      sessionStorage.setItem("cockpit_staff_jwt", cleaned);
      setToken(cleaned);
      setRoleLabel(`${me.sub} (${me.role})`);
      setDevAuthAvailable(me.app_env !== "production");
      setJwtModalOpen(false);
      setManualJwtInput("");
      message.success(`已通过员工 JWT 登录：${me.sub} (${me.role})`);
    } catch (e) {
      message.error(`JWT 验证失败: ${(e as Error).message}`);
    }
  }, []);

  const loginPersona = useCallback(async (p: PersonaKey) => {
    try {
      const res = await fetchDevToken(p);
      sessionStorage.removeItem("cockpit_staff_jwt");
      setPersona(p);
      setToken(res.access_token);
      setRoleLabel(`${res.sub} (${res.role})`);
      setDevAuthAvailable(true);
    } catch {
      // Production environment disables /api/v1/auth/dev-token -> switch cleanly to production Bearer JWT login!
      setDevAuthAvailable(false);
      setJwtModalOpen(true);
    }
  }, []);

  useEffect(() => {
    const saved = sessionStorage.getItem("cockpit_staff_jwt");
    if (saved) {
      void loginWithJwt(saved);
    } else {
      void loginPersona("ops_admin");
    }
  }, [loginPersona, loginWithJwt]);

  const loadCockpit = useCallback(async () => {
    if (!token) return;
    setLoading(true);
    try {
      const [fo, ov] = await Promise.all([
        fetchFilters(token),
        fetchOverview(token, {
          channel,
          city,
          station_id: stationId,
          date_from: dateFrom || undefined,
          date_to: dateTo || undefined,
        }),
      ]);
      setFilterOpts(fo);
      setOverview(ov);
    } catch (e) {
      message.error(`加载驾驶舱失败: ${(e as Error).message}`);
    } finally {
      setLoading(false);
    }
  }, [token, channel, city, stationId, dateFrom, dateTo]);

  const loadConfig = useCallback(async () => {
    if (!token) return;
    try {
      const [cur, vers, drfs] = await Promise.all([
        fetchCurrentConfig(token),
        fetchConfigVersions(token),
        fetchDrafts(token),
      ]);
      setActiveConfig(cur);
      setEditBundle(JSON.parse(JSON.stringify(cur.bundle)));
      setVersions(vers);
      setDrafts(drfs);
    } catch {
      // Analysts do not hold config:read scope
      setActiveConfig(null);
    }
  }, [token]);

  useEffect(() => {
    void loadCockpit();
    void loadConfig();
  }, [loadCockpit, loadConfig]);

  const handleExport = async (fmt: "csv" | "xlsx") => {
    try {
      const res = await downloadExport(token, {
        format: fmt,
        channel,
        city,
        station_id: stationId,
        date_from: dateFrom || undefined,
        date_to: dateTo || undefined,
      });
      message.success(`已导出带水印报表 ${res.filename}（已记录审计 ${res.exportId}）`);
    } catch (e) {
      message.error(`导出失败: ${(e as Error).message}`);
    }
  };

  const openExportAudits = async () => {
    try {
      const rows = await fetchExportAudits(token);
      setExportAudits(rows);
      setAuditDrawerOpen(true);
    } catch (e) {
      message.error(`读取导出审计失败: ${(e as Error).message}`);
    }
  };

  const openTask1Contract = async () => {
    try {
      const data = await fetchTask1Export(token);
      setTask1Json(data);
      setTask1DrawerOpen(true);
    } catch (e) {
      message.error(`读取任务 1 配置导出失败: ${(e as Error).message}`);
    }
  };

  const handleCreateAndSubmitDraft = async () => {
    if (!editBundle) return;
    try {
      const dr = await createDraftApi(token, draftSummary || "配置更新草稿", editBundle);
      await submitDraftApi(token, dr.draft_id);
      message.success(`草稿 ${dr.draft_id} 已提交复核，请切换第二人角色（如 cfg_reviewer_2）审核发布`);
      await loadConfig();
    } catch (e) {
      message.error(`提交草稿失败: ${(e as Error).message}`);
    }
  };

  const handleApproveDraft = async (draftId: string) => {
    try {
      await approveDraftApi(token, draftId, "第二人复核通过并发布生效");
      message.success("已发布新版本并写入任务 1 HMAC-SHA256 通知队列！");
      await loadConfig();
      await loadCockpit();
    } catch (e) {
      message.error(`审批拦截: ${(e as Error).message}`);
    }
  };

  const handleRebaseDraft = async (draftId: string) => {
    try {
      await rebaseDraftApi(token, draftId);
      message.success(`草稿 ${draftId} 已基于最新版本重新生成 Diff 并退回草稿态，请复核后重新提交`);
      await loadConfig();
    } catch (e) {
      message.error(`变基失败: ${(e as Error).message}`);
    }
  };

  const handleRollback = async (versionNo: number) => {
    try {
      await rollbackVersionApi(token, versionNo, `一键回滚至 v${versionNo}`);
      message.success(`已一键回滚至 v${versionNo} 并通知任务 1`);
      await loadConfig();
      await loadCockpit();
    } catch (e) {
      message.error(`回滚失败: ${(e as Error).message}`);
    }
  };

  const handleViewDiff = async (fromV: number, toV: number) => {
    try {
      const d = await fetchConfigDiff(token, fromV, toV);
      setDiffModal({ title: `版本差异对比：v${fromV} → v${toV}（共 ${d.diff_count} 项变更）`, data: d });
    } catch (e) {
      message.error(`读取差异失败: ${(e as Error).message}`);
    }
  };

  const k = overview?.kpis;

  return (
    <Layout className="cockpit-shell">
      <Header className="cockpit-header">
        <div className="cockpit-brand">
          <DashboardOutlined style={{ fontSize: 20, color: "#60a5fa" }} />
          <span>骑手招聘 Agent 平台 · 管理驾驶舱与配置后台（任务 4/5）</span>
          <Tag color="green" icon={<SafetyCertificateOutlined />}>
            仅聚合指标 · 零 PII
          </Tag>
        </div>
        <Space>
          {devAuthAvailable ? (
            <>
              <Text style={{ color: "#cbd5e1", fontSize: 12 }}>演示 JWT 角色：</Text>
              <Select<PersonaKey>
                value={persona}
                onChange={(val) => void loginPersona(val)}
                style={{ width: 200 }}
                size="small"
                options={[
                  { value: "ops_admin", label: "ops_admin（总控管理员）" },
                  { value: "cfg_editor_1", label: "cfg_editor_1（配置编辑A）" },
                  { value: "cfg_reviewer_2", label: "cfg_reviewer_2（复核主管B）" },
                  { value: "data_analyst", label: "data_analyst（数据分析师）" },
                ]}
              />
            </>
          ) : (
            <Tag color="gold">生产 JWT 模式</Tag>
          )}
          <Button size="small" onClick={() => setJwtModalOpen(true)}>
            JWT 登录
          </Button>
          <Tag color="blue">{roleLabel}</Tag>
        </Space>
      </Header>

      <Content className="cockpit-content">
        <Tabs
          defaultActiveKey="cockpit"
          size="large"
          items={[
            {
              key: "cockpit",
              label: (
                <span>
                  <DashboardOutlined /> 管理驾驶舱（{filterOpts?.total_events.toLocaleString() || "0"} 条合成事件）
                </span>
              ),
              children: (
                <Space direction="vertical" size={16} style={{ width: "100%" }}>
                  {/* Filter bar */}
                  <Card size="small">
                    <Space wrap style={{ width: "100%", justifyContent: "space-between" }}>
                      <Space wrap>
                        <Select
                          allowClear
                          placeholder="筛选渠道"
                          value={channel}
                          onChange={setChannel}
                          style={{ width: 160 }}
                          options={(filterOpts?.channels || []).map((c) => ({ value: c, label: c }))}
                        />
                        <Select
                          allowClear
                          placeholder="筛选城市"
                          value={city}
                          onChange={(v) => {
                            setCity(v);
                            setStationId(undefined);
                          }}
                          style={{ width: 130 }}
                          options={(filterOpts?.cities || []).map((c) => ({ value: c, label: c }))}
                        />
                        <Select
                          allowClear
                          placeholder="筛选站点"
                          value={stationId}
                          onChange={setStationId}
                          style={{ width: 190 }}
                          options={(filterOpts?.stations || [])
                            .filter((s) => !city || s.city === city)
                            .map((s) => ({ value: s.id, label: `${s.city} · ${s.name}` }))}
                        />
                        <Input
                          placeholder="起始日期 YYYY-MM-DD"
                          value={dateFrom}
                          onChange={(e) => setDateFrom(e.target.value)}
                          style={{ width: 155 }}
                        />
                        <Input
                          placeholder="结束日期 YYYY-MM-DD"
                          value={dateTo}
                          onChange={(e) => setDateTo(e.target.value)}
                          style={{ width: 155 }}
                        />
                        <Button
                          onClick={() => {
                            setChannel(undefined);
                            setCity(undefined);
                            setStationId(undefined);
                            setDateFrom("");
                            setDateTo("");
                          }}
                        >
                          重置筛选
                        </Button>
                      </Space>
                      <Space>
                        <Button icon={<DownloadOutlined />} onClick={() => void handleExport("csv")}>
                          导出 CSV（水印）
                        </Button>
                        <Button type="primary" icon={<DownloadOutlined />} onClick={() => void handleExport("xlsx")}>
                          导出 Excel（水印）
                        </Button>
                        <Button icon={<AuditOutlined />} onClick={() => void openExportAudits()}>
                          导出记录
                        </Button>
                      </Space>
                    </Space>
                  </Card>

                  {/* 7 Core KPI Cards */}
                  <Row gutter={[12, 12]}>
                    <Col xs={12} md={6} lg={3}>
                      <Card size="small" loading={loading}>
                        <Statistic title="进线数" value={k?.leads_total || 0} />
                      </Card>
                    </Col>
                    <Col xs={12} md={6} lg={3}>
                      <Card size="small" loading={loading}>
                        <Statistic title="AI 接待率" value={k?.ai_reception_rate || 0} suffix="%" precision={2} />
                      </Card>
                    </Col>
                    <Col xs={12} md={6} lg={3}>
                      <Card size="small" loading={loading}>
                        <Statistic title="报名完整率" value={k?.completion_rate || 0} suffix="%" precision={2} />
                      </Card>
                    </Col>
                    <Col xs={12} md={6} lg={6}>
                      <Card size="small" loading={loading}>
                        <Statistic
                          title="AI 首响（均值 / P95）"
                          value={`${k?.ai_first_reply_avg_ms || 0} / ${k?.ai_first_reply_p95_ms || 0} ms`}
                        />
                      </Card>
                    </Col>
                    <Col xs={12} md={6} lg={3}>
                      <Card size="small" loading={loading}>
                        <Statistic title="预约到面率" value={k?.booking_show_rate || 0} suffix="%" precision={2} />
                      </Card>
                    </Col>
                    <Col xs={12} md={6} lg={3}>
                      <Card size="small" loading={loading}>
                        <Statistic title="转人工率" value={k?.handoff_rate || 0} suffix="%" precision={2} />
                      </Card>
                    </Col>
                    <Col xs={12} md={6} lg={3}>
                      <Card size="small" loading={loading}>
                        <Statistic
                          title="成功入职"
                          value={k?.hired_total || 0}
                          suffix={`(${k?.hired_rate || 0}%)`}
                          valueStyle={{ color: "#15803d" }}
                        />
                      </Card>
                    </Col>
                  </Row>

                  {/* Funnel + Concurrency Curve */}
                  <Row gutter={[16, 16]}>
                    <Col xs={24} lg={11}>
                      <Card title="招聘转化漏斗（进线 → 完成报名 → 预约 → 到面 → 入职）" size="small">
                        {(overview?.funnel || []).map((stage, idx) => (
                          <div key={stage.stage} className="funnel-bar-row">
                            <Text strong>{stage.label}</Text>
                            <div className="funnel-track">
                              <div
                                className="funnel-fill"
                                style={{
                                  width: `${Math.max(8, stage.rate_from_leads)}%`,
                                  background: FUNNEL_COLORS[idx % FUNNEL_COLORS.length],
                                }}
                              >
                                {stage.count.toLocaleString()}
                              </div>
                            </div>
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              总转化 {stage.rate_from_leads}% · 环比 {stage.step_conversion_rate}%
                            </Text>
                          </div>
                        ))}
                      </Card>
                    </Col>
                    <Col xs={24} lg={13}>
                      <Card title="会话并发曲线（对照设计容量线）" size="small">
                        <ConcurrencyChart data={overview?.concurrency || []} />
                      </Card>
                    </Col>
                  </Row>

                  {/* Channel Effect Table + AI QA Summary */}
                  <Row gutter={[16, 16]}>
                    <Col xs={24} lg={15}>
                      <Card title="渠道效果表" size="small">
                        <Table
                          size="small"
                          rowKey="channel"
                          pagination={false}
                          dataSource={overview?.channels || []}
                          columns={[
                            { title: "渠道", dataIndex: "channel", key: "channel" },
                            { title: "进线", dataIndex: "leads", key: "leads" },
                            { title: "完整报名", dataIndex: "completed", key: "completed" },
                            {
                              title: "完整率",
                              dataIndex: "completion_rate",
                              render: (v: number) => `${v}%`,
                            },
                            { title: "预约", dataIndex: "booked", key: "booked" },
                            {
                              title: "到面率",
                              dataIndex: "booking_show_rate",
                              render: (v: number) => `${v}%`,
                            },
                            { title: "入职", dataIndex: "hired", key: "hired" },
                            {
                              title: "入职率",
                              dataIndex: "hired_rate",
                              render: (v: number) => <Tag color="green">{v}%</Tag>,
                            },
                          ]}
                        />
                      </Card>
                    </Col>
                    <Col xs={24} lg={9}>
                      <Card title="AI 质检摘要与知识缺口 TOP" size="small">
                        <Row gutter={8} style={{ marginBottom: 12 }}>
                          <Col span={8}>
                            <Statistic title="抽检数" value={overview?.qa_summary.sampled_total || 0} />
                          </Col>
                          <Col span={8}>
                            <Statistic
                              title="违规数"
                              value={overview?.qa_summary.violation_total || 0}
                              valueStyle={{ color: "#dc2626" }}
                            />
                          </Col>
                          <Col span={8}>
                            <Statistic
                              title="违规率"
                              value={overview?.qa_summary.violation_rate || 0}
                              suffix="%"
                            />
                          </Col>
                        </Row>
                        <Table
                          size="small"
                          rowKey="topic"
                          pagination={false}
                          dataSource={overview?.qa_summary.knowledge_gaps_top || []}
                          columns={[
                            { title: "知识缺口主题", dataIndex: "topic" },
                            { title: "命中次数", dataIndex: "miss_count", width: 80 },
                            { title: "占比", dataIndex: "share_pct", width: 70, render: (v: number) => `${v}%` },
                          ]}
                        />
                      </Card>
                    </Col>
                  </Row>

                  {/* Station Quota Gaps */}
                  <Card title="站点名额缺口监控" size="small">
                    <Table
                      size="small"
                      rowKey="station_id"
                      pagination={{ pageSize: 6 }}
                      dataSource={overview?.stations_gap || []}
                      columns={[
                        { title: "站点", dataIndex: "station_name" },
                        { title: "城市", dataIndex: "city" },
                        { title: "开放名额", dataIndex: "open_quota" },
                        { title: "已预约", dataIndex: "booked_count" },
                        { title: "已入职", dataIndex: "hired_count" },
                        {
                          title: "缺口",
                          dataIndex: "quota_gap",
                          render: (v: number) => <Text strong>{v}</Text>,
                        },
                        {
                          title: "达成进度",
                          dataIndex: "fill_rate",
                          width: 170,
                          render: (v: number) => <Progress percent={Math.round(v)} size="small" />,
                        },
                        {
                          title: "紧迫度",
                          dataIndex: "urgency",
                          render: (u: string) =>
                            u === "high" ? (
                              <Tag color="red">高缺口</Tag>
                            ) : u === "medium" ? (
                              <Tag color="orange">中缺口</Tag>
                            ) : (
                              <Tag color="green">正常</Tag>
                            ),
                        },
                      ]}
                    />
                  </Card>
                </Space>
              ),
            },
            {
              key: "config",
              label: (
                <span>
                  <SettingOutlined /> 配置后台与双人复核发布（当前 v{activeConfig?.version_no || "-"}）
                </span>
              ),
              children: !activeConfig || !editBundle ? (
                <Alert
                  type="warning"
                  showIcon
                  message="当前角色无配置读取权限（config:read），请在右上角切换至 ops_admin / cfg_editor_1 / cfg_reviewer_2。"
                />
              ) : (
                <Space direction="vertical" size={16} style={{ width: "100%" }}>
                  <Card size="small">
                    <Space wrap style={{ width: "100%", justifyContent: "space-between" }}>
                      <Space wrap>
                        <Text strong>变更说明：</Text>
                        <Input
                          value={draftSummary}
                          onChange={(e) => setDraftSummary(e.target.value)}
                          style={{ width: 320 }}
                        />
                        <Button type="primary" onClick={() => void handleCreateAndSubmitDraft()}>
                          保存草稿并提交第二人复核
                        </Button>
                      </Space>
                      <Button icon={<CodeOutlined />} onClick={() => void openTask1Contract()}>
                        查看任务 1 契约导出 JSON（llm_visible 校验）
                      </Button>
                    </Space>
                  </Card>

                  <Card size="small">
                    <Tabs
                      items={[
                        {
                          key: "fields",
                          label: "1. 采集字段（分级 / 大模型可见 / 保留期）",
                          children: (
                            <Table
                              size="small"
                              rowKey="key"
                              pagination={false}
                              dataSource={editBundle.collection_fields}
                              columns={[
                                { title: "字段键", dataIndex: "key" },
                                { title: "中文名称", dataIndex: "label" },
                                {
                                  title: "敏感分级",
                                  dataIndex: "sensitivity_level",
                                  render: (lvl: string) => (
                                    <Tag color={lvl === "L3" ? "red" : lvl === "L2" ? "gold" : "blue"}>{lvl}</Tag>
                                  ),
                                },
                                {
                                  title: "必填",
                                  dataIndex: "required",
                                  render: (val: boolean, rec) => (
                                    <Switch
                                      checked={val}
                                      onChange={(checked) => {
                                        setEditBundle({
                                          ...editBundle,
                                          collection_fields: editBundle.collection_fields.map((f) =>
                                            f.key === rec.key ? { ...f, required: checked } : f
                                          ),
                                        });
                                      }}
                                    />
                                  ),
                                },
                                {
                                  title: "大模型可见（关闭即禁止送模型）",
                                  dataIndex: "llm_visible",
                                  render: (val: boolean, rec) => (
                                    <Space>
                                      <Switch
                                        checked={val}
                                        onChange={(checked) => {
                                          setEditBundle({
                                            ...editBundle,
                                            collection_fields: editBundle.collection_fields.map((f) =>
                                              f.key === rec.key ? { ...f, llm_visible: checked } : f
                                            ),
                                          });
                                        }}
                                      />
                                      <Tag color={val ? "green" : "red"}>
                                        {val ? "ALLOW_SEND_TO_LLM" : "FORBID_SEND_TO_LLM"}
                                      </Tag>
                                    </Space>
                                  ),
                                },
                                {
                                  title: "保留期（天）",
                                  dataIndex: "retention_days",
                                  render: (val: number, rec) => (
                                    <InputNumber
                                      min={7}
                                      max={3650}
                                      value={val}
                                      size="small"
                                      onChange={(n) => {
                                        if (typeof n !== "number") return;
                                        setEditBundle({
                                          ...editBundle,
                                          collection_fields: editBundle.collection_fields.map((f) =>
                                            f.key === rec.key ? { ...f, retention_days: n } : f
                                          ),
                                        });
                                      }}
                                    />
                                  ),
                                },
                              ]}
                            />
                          ),
                        },
                        {
                          key: "flow",
                          label: "2. 对话流程节点与未成年终止分支",
                          children: (
                            <Table
                              size="small"
                              rowKey="node_id"
                              pagination={false}
                              dataSource={editBundle.flow_nodes}
                              columns={[
                                { title: "顺序", dataIndex: "order", width: 70 },
                                { title: "节点ID", dataIndex: "node_id" },
                                { title: "节点名称", dataIndex: "label" },
                                {
                                  title: "分支类型",
                                  dataIndex: "branch_type",
                                  render: (bt: string) =>
                                    bt === "minor_termination" ? (
                                      <Tag color="red">未成年立即终止分支</Tag>
                                    ) : (
                                      <Tag>{bt}</Tag>
                                    ),
                                },
                                {
                                  title: "启用",
                                  dataIndex: "enabled",
                                  render: (val: boolean, rec) => (
                                    <Switch
                                      checked={val}
                                      onChange={(checked) => {
                                        setEditBundle({
                                          ...editBundle,
                                          flow_nodes: editBundle.flow_nodes.map((n) =>
                                            n.node_id === rec.node_id ? { ...n, enabled: checked } : n
                                          ),
                                        });
                                      }}
                                    />
                                  ),
                                },
                              ]}
                            />
                          ),
                        },
                        {
                          key: "policy",
                          label: "3. 政策知识库（城市/版本）",
                          children: (
                            <Table
                              size="small"
                              rowKey="doc_id"
                              pagination={false}
                              dataSource={editBundle.policy_docs}
                              columns={[
                                { title: "城市", dataIndex: "city" },
                                { title: "文档名", dataIndex: "doc_name" },
                                { title: "版本", dataIndex: "version" },
                                { title: "格式", dataIndex: "format" },
                                {
                                  title: "状态",
                                  dataIndex: "status",
                                  render: (s: string) => <Tag color="green">{s}</Tag>,
                                },
                              ]}
                            />
                          ),
                        },
                        {
                          key: "stations",
                          label: "4. 站点与名额",
                          children: (
                            <Table
                              size="small"
                              rowKey="id"
                              pagination={{ pageSize: 6 }}
                              dataSource={editBundle.stations}
                              columns={[
                                { title: "站点ID", dataIndex: "id" },
                                { title: "城市", dataIndex: "city" },
                                { title: "名称", dataIndex: "name" },
                                {
                                  title: "开放名额",
                                  dataIndex: "open_quota",
                                  render: (val: number, rec) => (
                                    <InputNumber
                                      min={0}
                                      max={500}
                                      value={val}
                                      size="small"
                                      onChange={(n) => {
                                        if (typeof n !== "number") return;
                                        setEditBundle({
                                          ...editBundle,
                                          stations: editBundle.stations.map((s) =>
                                            s.id === rec.id ? { ...s, open_quota: n } : s
                                          ),
                                        });
                                      }}
                                    />
                                  ),
                                },
                                { title: "虚拟号", dataIndex: "virtual_phone" },
                              ]}
                            />
                          ),
                        },
                        {
                          key: "accounts",
                          label: "5. 账号与角色",
                          children: (
                            <Table
                              size="small"
                              rowKey="id"
                              pagination={false}
                              dataSource={editBundle.staff_accounts}
                              columns={[
                                { title: "用户名", dataIndex: "username" },
                                { title: "显示名", dataIndex: "display_name" },
                                { title: "角色", dataIndex: "role", render: (r: string) => <Tag color="blue">{r}</Tag> },
                                {
                                  title: "权限 Scope",
                                  dataIndex: "scopes",
                                  render: (arr: string[]) => arr.map((s) => <Tag key={s}>{s}</Tag>),
                                },
                              ]}
                            />
                          ),
                        },
                      ]}
                    />
                  </Card>

                  {/* Draft Review Queue & Version History */}
                  <Row gutter={[16, 16]}>
                    <Col xs={24} lg={12}>
                      <Card title="待复核草稿队列（双人复核制）" size="small">
                        <Table
                          size="small"
                          rowKey="draft_id"
                          pagination={false}
                          dataSource={drafts}
                          columns={[
                            { title: "草稿ID", dataIndex: "draft_id", width: 130 },
                            { title: "提交人", dataIndex: "created_by", width: 110 },
                            { title: "变更摘要", dataIndex: "summary" },
                            {
                              title: "状态 / 基线",
                              dataIndex: "status",
                              width: 150,
                              render: (st: string, rec) => {
                                const stale =
                                  st === "pending_review" &&
                                  activeConfig !== null &&
                                  rec.base_version !== activeConfig.version_no;
                                return (
                                  <Space size={4}>
                                    <Badge
                                      status={
                                        st === "published" ? "success" : st === "pending_review" ? "processing" : "default"
                                      }
                                      text={st}
                                    />
                                    {stale && <Tag color="red">过期 v{rec.base_version}</Tag>}
                                  </Space>
                                );
                              },
                            },
                            {
                              title: "操作",
                              width: 185,
                              render: (_, rec) => {
                                const stale =
                                  rec.status === "pending_review" &&
                                  activeConfig !== null &&
                                  rec.base_version !== activeConfig.version_no;
                                return (
                                  <Space>
                                    <Button
                                      size="small"
                                      onClick={() =>
                                        setDiffModal({
                                          title: `草稿 ${rec.draft_id} 变更明细（基于 v${rec.base_version}）`,
                                          data: rec.diff,
                                        })
                                      }
                                    >
                                      Diff
                                    </Button>
                                    {stale ? (
                                      <Button size="small" danger onClick={() => void handleRebaseDraft(rec.draft_id)}>
                                        变基重算
                                      </Button>
                                    ) : (
                                      rec.status === "pending_review" && (
                                        <Button
                                          size="small"
                                          type="primary"
                                          icon={<CheckCircleOutlined />}
                                          onClick={() => void handleApproveDraft(rec.draft_id)}
                                        >
                                          复核发布
                                        </Button>
                                      )
                                    )}
                                  </Space>
                                );
                              },
                            },
                          ]}
                        />
                      </Card>
                    </Col>
                    <Col xs={24} lg={12}>
                      <Card title={<Space><HistoryOutlined />已发布版本历史与一键回滚</Space>} size="small">
                        <Table
                          size="small"
                          rowKey="version_no"
                          pagination={false}
                          dataSource={versions}
                          columns={[
                            {
                              title: "版本",
                              dataIndex: "version_no",
                              width: 70,
                              render: (v: number) => <Tag color="blue">v{v}</Tag>,
                            },
                            { title: "说明", dataIndex: "summary" },
                            { title: "提交/复核", render: (_, r) => `${r.created_by} / ${r.approved_by}` },
                            {
                              title: "操作",
                              width: 170,
                              render: (_, r) => (
                                <Space>
                                  {r.version_no > 1 && (
                                    <Button
                                      size="small"
                                      icon={<SwapOutlined />}
                                      onClick={() => void handleViewDiff(r.version_no - 1, r.version_no)}
                                    >
                                      差异
                                    </Button>
                                  )}
                                  {activeConfig && r.version_no !== activeConfig.version_no && (
                                    <Button
                                      size="small"
                                      danger
                                      icon={<RollbackOutlined />}
                                      onClick={() => void handleRollback(r.version_no)}
                                    >
                                      回滚
                                    </Button>
                                  )}
                                </Space>
                              ),
                            },
                          ]}
                        />
                      </Card>
                    </Col>
                  </Row>
                </Space>
              ),
            },
          ]}
        />
      </Content>

      <Drawer
        title="导出水印审计记录"
        width={680}
        open={auditDrawerOpen}
        onClose={() => setAuditDrawerOpen(false)}
      >
        <Table
          size="small"
          rowKey="export_id"
          dataSource={exportAudits}
          columns={[
            { title: "ID", dataIndex: "export_id" },
            { title: "操作人", dataIndex: "actor" },
            { title: "格式", dataIndex: "format", render: (f: string) => <Tag>{f.toUpperCase()}</Tag> },
            { title: "水印", dataIndex: "watermark_text", ellipsis: true },
            { title: "时间", dataIndex: "created_at" },
          ]}
        />
      </Drawer>

      <Drawer
        title="任务 1 生效配置契约 JSON（llm_visible=false 标为 FORBID_SEND_TO_LLM）"
        width={680}
        open={task1DrawerOpen}
        onClose={() => setTask1DrawerOpen(false)}
      >
        <pre className="json-box">{JSON.stringify(task1Json, null, 2)}</pre>
      </Drawer>

      <Modal
        title={diffModal?.title}
        open={Boolean(diffModal)}
        onCancel={() => setDiffModal(null)}
        footer={null}
        width={720}
      >
        <pre className="json-box">{JSON.stringify(diffModal?.data, null, 2)}</pre>
      </Modal>

      <Modal
        title="员工 Bearer JWT 登录（生产 / 企业 SSO 令牌接入）"
        open={jwtModalOpen}
        onCancel={() => setJwtModalOpen(false)}
        onOk={() => void loginWithJwt(manualJwtInput)}
        okText="验证并登录"
        cancelText="取消"
      >
        <Space direction="vertical" style={{ width: "100%" }}>
          <Text type="secondary">
            生产环境（APP_ENV=production）已禁用演示令牌接口，请粘贴由任务 5 权限中心签发的员工 HS256 Bearer JWT，前端将调用{" "}
            <code>GET /api/v1/auth/me</code> 校验身份与权限 Scope。
          </Text>
          <Input.TextArea
            rows={4}
            placeholder="粘贴 eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."
            value={manualJwtInput}
            onChange={(e) => setManualJwtInput(e.target.value)}
          />
        </Space>
      </Modal>
    </Layout>
  );
}
