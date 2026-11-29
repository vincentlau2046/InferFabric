"""F3（M6 deferred → F 期）— monitor.js 休眠代码清理的静态钉住。

裁决依据（SDD ledger F3，2026-11-29）：以「DOM 无宿主 + 数据源端点无其他
消费方」双证据划界。D2 用量页整页换新后，功耗卡/Token 图/延迟卡/Agent 卡
渲染的宿主 DOM 已全部退役；renderMonitor（tab-monitor 组）在 VIEW_GROUPS
中无对应组键、永不派发。活线三条规定保留：切换历史（requests/switches →
#monHistTable）、引擎 KPI（models → #monKpis）、认领流全链（usage.js
data-claim 按钮 → 本模块 document 委托 → getAgentStats → openClaimModal
（宿主 #confirmModal 在 base.html）→ iff-agents-changed）。

行为面回归由 test_monitor_activation.py 三测兜底（usage 零取数 / 认领空样本
拒开 / KPI 竞态）——本文件只钉静态边界，防死线回流。
"""

from pathlib import Path

MONITOR_JS = Path(__file__).resolve().parents[3] / "inferfabric/dashboard/js/monitor.js"

# 死线符号：函数/状态/端点/委托选择器（删除后不得再现）
DEAD_SYMBOLS = [
    # 功耗卡（#monPowerChart 等无宿主；/api/device_power 前端消费方仅此——
    # 该端点字符串允许出现在头注释中说明 usage.js 取数来源，故不列死串，
    # 以无代码引用为准：本清单不含它，代码引用由 review/门禁兜底）
    "renderPowerCard", "drawPower", "getPgranSeries", "_pgranTooltip",
    "_pgranWinText", "_pgranKwhFmt", "_niceCeil", "_pgranLabels",
    "_pgranCache", "_pgranRendered",
    # Token 图（/api/token-curve 前端消费方仅此）
    "buildTokenData", "_tokenFromBuckets", "_tokenGranLabel",
    "_scopeCacheHitRate", "renderCacheHitBadges", "_yuanFmt", "_paletteColor",
    "_cumColor", "_dataColors", "_tokenTooltip", "renderTokenChart",
    "_tokenCurveCache", "_tokenRenderedAt", "/api/token-curve",
    # 延迟卡（/api/latency 前端消费方仅此）
    "_modelColors", "getLatSeries", "_latAvailable", "_latChipModels",
    "_latSelected", "_latColorOf", "_latBucketLabel", "_lowPt",
    "renderLatChips", "_latTrendTooltip", "renderLatCard",
    "renderLatencyCards", "/api/latency", "mon-lat-chip",
    # Agent 卡渲染（DOM 无宿主；data-del 唯一生产者即死表 → delAgent 连带删除）
    "renderAgentTable", "renderAgentUnassigned", "renderAgentCard",
    "delAgent", "data-del", "monAgentManage",
    # 总装/共享死件
    "renderMonitor", "ensureCharts", "fmtTok", "showEmpty", "usageActive",
    "mon-seg-btn", "tabRenderers['tab-monitor']",
]

# 活线符号：三条活路径 + 共享 helper（误删即行为回归）
LIVE_SYMBOLS = [
    # 切换历史（requests/switches）
    "renderHistTable", "tabRenderers['tab-monitor.hist']", "histActive",
    # 引擎 KPI（models）
    "renderKpis", "kpiTile", "drawKpis", "activeKpiModel",
    "tabRenderers['tab-monitor.kpis']", "kpisActive", "/api/engine_metrics",
    # 认领流全链
    "bindAgentEvents", "getAgentStats", "_agentPatternFromUA",
    "openClaimModal", "updateClaimPreview", "bindClaimEvents",
    "closeClaimModal", "submitClaim", "/api/agent-stats",
    "iff-agents-changed",
    # 共享 helper / 基础设施
    "escHtml", "shortName", "groupActive", "store.on('sync_meta'",
    "store.on('tab_active'", "bindAgentEvents();",
]


def _src():
    return MONITOR_JS.read_text(encoding="utf-8")


def test_dead_dormant_symbols_removed():
    src = _src()
    for sym in DEAD_SYMBOLS:
        assert sym not in src, f"休眠符号仍残留: {sym}"


def test_live_paths_preserved():
    src = _src()
    for sym in LIVE_SYMBOLS:
        assert sym in src, f"活线符号被误删: {sym}"
