"""Self-contained interactive SPA HTML/CSS/JS for the Agent Finance local dashboard."""

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Agent Finance · 跨市场事件驱动投研台</title>
<style>
:root {
  --bg: #080c14;
  --panel: #101725;
  --panel-alt: #151e30;
  --card: #131c2e;
  --card-hover: #19253d;
  --border: #22304a;
  --border-hi: #365382;
  --text: #e5ecf6;
  --muted: #8b9bb4;
  --dim: #5d6d87;
  --accent: #3b82f6;
  --accent-soft: rgba(59, 130, 246, 0.16);
  --cyan: #06b6d4;
  --amber: #f59e0b;
  --purple: #a855f7;
  /* Default CN convention: Red = Up/Bullish, Green = Down/Bearish */
  --up: #ef4444;
  --up-bg: rgba(239, 68, 68, 0.15);
  --down: #10b981;
  --down-bg: rgba(16, 185, 129, 0.15);
  --safe: #22c55e;
  --warn: #f59e0b;
  --danger: #f43f5e;
}
body.intl-color {
  --up: #10b981;
  --up-bg: rgba(16, 185, 129, 0.15);
  --down: #ef4444;
  --down-bg: rgba(239, 68, 68, 0.15);
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  font-size: 13px;
  line-height: 1.5;
}
a { color: #60a5fa; text-decoration: none; }
a:hover { text-decoration: underline; }
button, select, input, textarea {
  font-family: inherit;
  font-size: 12px;
  color: var(--text);
}
.topbar {
  position: sticky;
  top: 0;
  z-index: 40;
  background: rgba(11, 16, 27, 0.94);
  backdrop-filter: blur(10px);
  border-bottom: 1px solid var(--border);
  padding: 10px 18px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.brand {
  display: flex;
  align-items: center;
  gap: 10px;
}
.brand-dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: var(--safe);
  box-shadow: 0 0 10px var(--safe);
  animation: pulse 2.2s infinite;
}
@keyframes pulse {
  0%, 100% { opacity: 1; transform: scale(1); }
  50% { opacity: 0.45; transform: scale(0.9); }
}
.brand-title {
  font-size: 15px;
  font-weight: 700;
  letter-spacing: 0.3px;
}
.brand-sub {
  font-size: 11px;
  color: var(--muted);
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--panel-alt);
  border: 1px solid var(--border);
}
.status-strip, .controls-strip {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 9px;
  border-radius: 6px;
  font-size: 11.5px;
  background: var(--panel-alt);
  border: 1px solid var(--border);
  color: var(--muted);
  white-space: nowrap;
}
.pill.open { border-color: rgba(34, 197, 94, 0.45); color: #86efac; }
.pill.warn { border-color: rgba(245, 158, 11, 0.5); color: #fcd34d; }
.btn {
  cursor: pointer;
  padding: 5px 11px;
  border-radius: 6px;
  border: 1px solid var(--border);
  background: var(--panel-alt);
  color: var(--text);
  font-weight: 500;
  transition: all 0.15s;
}
.btn:hover { border-color: var(--border-hi); background: var(--card-hover); }
.btn.active { background: var(--accent); border-color: var(--accent); color: #fff; }
.btn.privacy-on { background: #7c3aed; border-color: #8b5cf6; color: #fff; }

.watermark-banner {
  display: none;
  background: linear-gradient(90deg, rgba(59,130,246,0.16), rgba(124,58,237,0.16));
  border-bottom: 1px solid rgba(139,92,246,0.35);
  padding: 6px 18px;
  font-size: 11.5px;
  color: #cbd5e1;
  justify-content: space-between;
  align-items: center;
}
body.privacy-mode .watermark-banner { display: flex; }
body.privacy-mode .private-val { filter: blur(5px); user-select: none; pointer-events: none; }

.nav-tabs {
  display: flex;
  gap: 6px;
  padding: 8px 18px;
  background: var(--panel);
  border-bottom: 1px solid var(--border);
  overflow-x: auto;
}
.nav-tab {
  cursor: pointer;
  padding: 7px 15px;
  border-radius: 7px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--muted);
  font-size: 13px;
  font-weight: 600;
  white-space: nowrap;
}
.nav-tab:hover { color: var(--text); background: var(--panel-alt); }
.nav-tab.active {
  color: #fff;
  background: var(--accent-soft);
  border-color: var(--accent);
}

.view { display: none; padding: 14px 18px; }
.view.active { display: block; }

/* Main Desk Layout: Left Rolling News + Right Clusters & 3-Market Cards */
.desk-grid {
  display: grid;
  grid-template-columns: 350px minmax(0, 1fr);
  gap: 14px;
  align-items: start;
}
@media (max-width: 1120px) {
  .desk-grid { grid-template-columns: 1fr; }
}

.box {
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 10px;
  overflow: hidden;
}
.box-head {
  padding: 10px 13px;
  border-bottom: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  background: rgba(21, 30, 48, 0.65);
}
.box-title {
  font-size: 13.5px;
  font-weight: 700;
  display: flex;
  align-items: center;
  gap: 7px;
}

/* Rolling News Ticker */
.news-box {
  position: sticky;
  top: 64px;
  max-height: calc(100vh - 82px);
  display: flex;
  flex-direction: column;
}
.news-filters {
  padding: 8px 10px;
  border-bottom: 1px solid var(--border);
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.chip {
  cursor: pointer;
  padding: 3px 8px;
  border-radius: 5px;
  font-size: 11px;
  border: 1px solid var(--border);
  background: var(--bg);
  color: var(--muted);
}
.chip.active { border-color: var(--accent); color: #93c5fd; background: var(--accent-soft); }
.news-search {
  width: 100%;
  margin-top: 4px;
  padding: 5px 8px;
  border-radius: 5px;
  border: 1px solid var(--border);
  background: var(--bg);
}
.news-viewport {
  overflow-y: auto;
  flex: 1;
  max-height: calc(100vh - 195px);
  padding: 8px;
  scroll-behavior: auto;
}
.news-item {
  padding: 9px 10px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--card);
  margin-bottom: 7px;
  transition: border-color 0.15s, background 0.15s;
}
.news-item:hover { border-color: var(--border-hi); background: var(--card-hover); }
.news-item.consensus { border-left: 3px solid var(--accent); }
.news-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 11px;
  color: var(--muted);
  margin-bottom: 4px;
}
.news-title {
  font-size: 12.5px;
  font-weight: 500;
  color: var(--text);
  line-height: 1.45;
}
.news-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 6px;
}
.tag {
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 10.5px;
  font-weight: 600;
  border: 1px solid transparent;
}
.tag.up { color: var(--up); background: var(--up-bg); border-color: rgba(239,68,68,0.3); }
.tag.down { color: var(--down); background: var(--down-bg); border-color: rgba(16,185,129,0.3); }
.tag.topic { cursor: pointer; color: #93c5fd; background: rgba(59,130,246,0.14); border-color: rgba(59,130,246,0.3); }
.tag.named { color: #fde047; background: rgba(234,179,8,0.14); border-color: rgba(234,179,8,0.35); }
.tag.inc { color: #e879f9; background: rgba(217,70,239,0.14); }
.tag.neutral { color: var(--muted); background: var(--panel-alt); border-color: var(--border); }

/* Hot Clusters Panel */
.cluster-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 12px;
}
.cluster-card {
  cursor: pointer;
  padding: 9px 12px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--card);
  min-width: 165px;
  flex: 1 1 175px;
  max-width: 245px;
  transition: all 0.15s;
}
.cluster-card:hover { border-color: var(--border-hi); transform: translateY(-1px); }
.cluster-card.active {
  border-color: var(--accent);
  background: linear-gradient(180deg, rgba(59,130,246,0.22), rgba(19,28,46,0.95));
  box-shadow: 0 0 0 1px var(--accent);
}
.cluster-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-weight: 700;
  font-size: 13px;
}
.cluster-sub {
  margin-top: 5px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 11px;
  color: var(--muted);
}

.cluster-detail {
  margin: 0 12px 12px;
  padding: 12px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--bg);
}
.logic-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 10px;
}
@media (max-width: 900px) { .logic-grid { grid-template-columns: 1fr; } }
.logic-cell {
  padding: 9px 11px;
  border-radius: 7px;
  background: var(--panel);
  border: 1px solid var(--border);
}
.logic-label { font-size: 11px; font-weight: 700; color: var(--muted); margin-bottom: 4px; }
.events-collapse {
  max-height: 175px;
  overflow-y: auto;
  border-top: 1px solid var(--border);
  padding-top: 8px;
}
.ev-row {
  padding: 6px 8px;
  border-radius: 6px;
  font-size: 12px;
  border-bottom: 1px dashed rgba(34,48,74,0.65);
}
.ev-reasons {
  font-size: 11px;
  color: var(--muted);
  margin-top: 2px;
}

/* Three Markets Grid: CN | HK | US */
.markets-wrap { margin-top: 14px; }
.markets-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
  padding: 12px;
}
.markets-grid.single-col { grid-template-columns: 1fr; }
@media (max-width: 1320px) {
  .markets-grid { grid-template-columns: 1fr; }
}
.market-col {
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: 9px;
  display: flex;
  flex-direction: column;
  min-height: 260px;
}
.market-col-head {
  padding: 9px 12px;
  border-bottom: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-weight: 700;
  background: rgba(21, 30, 48, 0.5);
}
.market-cards {
  padding: 9px;
  display: flex;
  flex-direction: column;
  gap: 9px;
  max-height: 780px;
  overflow-y: auto;
}

/* Company Analysis Card */
.co-card {
  cursor: pointer;
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 10px 11px;
  transition: border-color 0.15s, background 0.15s;
}
.co-card:hover { border-color: var(--border-hi); background: var(--card-hover); }
.co-card.is-named { border-left: 3px solid #eab308; }
.co-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 6px;
}
.co-name { font-weight: 700; font-size: 13.5px; }
.co-sym { color: var(--muted); font-size: 11.5px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
.co-quote { text-align: right; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-weight: 700; }

.phase-badge {
  display: inline-block;
  padding: 1px 7px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 700;
}
.phase-early { background: rgba(34,197,94,0.18); color: #4ade80; border: 1px solid rgba(34,197,94,0.4); }
.phase-follow { background: rgba(6,182,212,0.18); color: #22d3ee; border: 1px solid rgba(6,182,212,0.4); }
.phase-crowded { background: rgba(245,158,11,0.2); color: #fbbf24; border: 1px solid rgba(245,158,11,0.45); }
.phase-avoid { background: rgba(244,63,94,0.2); color: #fb7185; border: 1px solid rgba(244,63,94,0.45); }
.phase-watch { background: rgba(148,163,184,0.16); color: #cbd5e1; border: 1px solid rgba(148,163,184,0.3); }

.co-short {
  margin-top: 7px;
  padding: 6px 8px;
  border-radius: 6px;
  background: rgba(15, 23, 42, 0.75);
  font-size: 12px;
  color: #dbeafe;
}
.co-metrics {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px;
  margin-top: 7px;
  font-size: 11.5px;
}
.metric-cell {
  padding: 5px 7px;
  border-radius: 5px;
  background: var(--panel);
  border: 1px solid rgba(34,48,74,0.7);
}
.metric-k { font-size: 10.5px; color: var(--muted); }
.metric-v { font-weight: 600; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
.val-bar {
  height: 4px;
  border-radius: 2px;
  background: #1e293b;
  margin-top: 3px;
  overflow: hidden;
}
.val-fill { height: 100%; border-radius: 2px; }
.co-risks { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 6px; }
.risk-pill {
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 10.5px;
  color: #fda4af;
  background: rgba(244, 63, 94, 0.14);
  border: 1px solid rgba(244, 63, 94, 0.3);
}
.order-strip {
  margin-top: 6px;
  padding: 5px 7px;
  border-radius: 5px;
  background: rgba(234, 179, 8, 0.1);
  border: 1px solid rgba(234, 179, 8, 0.3);
  font-size: 11px;
  color: #fef08a;
}

/* Tables & Forms */
.data-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}
.data-table th, .data-table td {
  padding: 8px 10px;
  border-bottom: 1px solid var(--border);
  text-align: left;
  white-space: nowrap;
}
.data-table th {
  background: var(--panel-alt);
  color: var(--muted);
  cursor: pointer;
  user-select: none;
  position: sticky;
  top: 0;
}
.data-table tr:hover td { background: var(--card-hover); }
.num { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; text-align: right !important; }
.pos-val { color: var(--up); }
.neg-val { color: var(--down); }

.two-col {
  display: grid;
  grid-template-columns: 1.15fr 0.85fr;
  gap: 14px;
}
@media (max-width: 1050px) { .two-col { grid-template-columns: 1fr; } }
.form-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 10px;
  padding: 12px;
}
.field label { display: block; font-size: 11px; color: var(--muted); margin-bottom: 4px; }
.field input, .field select {
  width: 100%;
  padding: 6px 8px;
  border-radius: 6px;
  border: 1px solid var(--border);
  background: var(--bg);
}
.draft-area {
  width: 100%;
  min-height: 360px;
  padding: 12px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--bg);
  color: var(--text);
  line-height: 1.65;
  resize: vertical;
}

/* Modal */
.modal-mask {
  display: none;
  position: fixed;
  inset: 0;
  z-index: 90;
  background: rgba(3, 7, 18, 0.78);
  align-items: center;
  justify-content: center;
  padding: 20px;
}
.modal-mask.open { display: flex; }
.modal-card {
  background: var(--panel);
  border: 1px solid var(--border-hi);
  border-radius: 12px;
  max-width: 780px;
  width: 100%;
  max-height: 88vh;
  overflow-y: auto;
  padding: 18px;
}
.empty-hint {
  padding: 28px 14px;
  text-align: center;
  color: var(--dim);
  font-size: 12.5px;
}
</style>
</head>
<body>

<div class="topbar">
  <div class="brand">
    <span class="brand-dot" id="liveDot"></span>
    <span class="brand-title">Agent Finance 投研作战台</span>
    <span class="brand-sub" id="clockStamp">加载中…</span>
  </div>
  <div class="status-strip" id="sessionStrip"></div>
  <div class="controls-strip">
    <select id="windowSelect" class="btn" onchange="reloadSnapshot()">
      <option value="24">窗口：近 24 小时</option>
      <option value="72" selected>窗口：近 72 小时</option>
      <option value="0">窗口：全部记录</option>
    </select>
    <button class="btn" id="colorBtn" onclick="toggleColorMode()">配色：红涨绿跌</button>
    <button class="btn active" id="autoRefreshBtn" onclick="toggleAutoRefresh()">自动刷新 15s</button>
    <button class="btn" onclick="reloadSnapshot()">立即刷新</button>
    <button class="btn" id="privacyBtn" onclick="togglePrivacy()">📸 脱敏截图模式</button>
  </div>
</div>

<div class="watermark-banner">
  <span>📊 <strong>跨市场事件驱动投研观察</strong> · 基于公开披露财报、合同公告与量化拥挤度交叉核验</span>
  <span>⚠️ 仅供公开信息整理与研究方法交流，不构成任何证券投资建议</span>
</div>

<div class="nav-tabs">
  <button class="nav-tab active" data-view="desk" onclick="switchView('desk')">📡 盘中作战主页（滚动快讯 + 热点聚类 + 三地公司）</button>
  <button class="nav-tab" data-view="alpha" onclick="switchView('alpha')">📊 Alpha 因子选股横截面</button>
  <button class="nav-tab" data-view="portfolio" onclick="switchView('portfolio')">💼 持仓与仓位风控</button>
  <button class="nav-tab" data-view="studio" onclick="switchView('studio')">🎬 四平台自媒体出稿 & 前瞻胜率账本</button>
</div>

<!-- VIEW 1: MAIN TRADING DESK -->
<div class="view active" id="view-desk">
  <div class="desk-grid">
    <!-- Left Column: Rolling News Stream -->
    <div class="box news-box">
      <div class="box-head">
        <div class="box-title">⚡ 全球实时快讯流 <span class="pill" id="newsCountPill">0</span></div>
        <button class="chip active" id="rollToggleBtn" onclick="toggleRolling()">滚动: 开</button>
      </div>
      <div class="news-filters">
        <button class="chip active" data-nf="all" onclick="setNewsFilter('all', this)">全部</button>
        <button class="chip" data-nf="consensus" onclick="setNewsFilter('consensus', this)">双模型命中</button>
        <button class="chip" data-nf="named" onclick="setNewsFilter('named', this)">点名公司</button>
        <button class="chip" data-nf="overseas" onclick="setNewsFilter('overseas', this)">海外/政策</button>
        <input class="news-search" id="newsSearch" placeholder="搜索快讯标题 / 来源 / 公司…" oninput="renderNews()">
      </div>
      <div class="news-viewport" id="newsViewport"></div>
    </div>

    <!-- Right Main Workspace: Hot Clusters + CN/HK/US Panels -->
    <div>
      <!-- Upper: Clickable Hot Topic Clusters -->
      <div class="box">
        <div class="box-head">
          <div class="box-title">🔥 热点新闻聚类板块 <small style="font-weight:400;color:var(--muted)">（点击任意热点切换传导逻辑与下方三地关联公司）</small></div>
          <div id="boardStatePill" class="pill">概念板块：待检</div>
        </div>
        <div class="cluster-strip" id="clusterStrip"></div>
        <div id="clusterDetailWrap"></div>
      </div>

      <!-- Lower: Separate CN / HK / US Company Analysis Sections -->
      <div class="box markets-wrap">
        <div class="box-head">
          <div class="box-title">🏢 三地关联公司推荐分析与基本面排雷 <span class="pill" id="activeTopicLabel">全部热点</span></div>
          <div style="display:flex;gap:6px;flex-wrap:wrap">
            <select id="companyFilterSelect" class="btn" onchange="renderMarkets()">
              <option value="all">标的：全部（点名置顶）</option>
              <option value="named">标的：仅看新闻直接点名</option>
              <option value="early">标的：仅看「首发起爆」</option>
              <option value="safe">标的：排除高风险/拥挤禁追</option>
            </select>
            <button class="chip active" data-ml="ALL" onclick="setMarketLayout('ALL', this)">三地并排</button>
            <button class="chip" data-ml="CN" onclick="setMarketLayout('CN', this)">🇨🇳 A 股</button>
            <button class="chip" data-ml="HK" onclick="setMarketLayout('HK', this)">🇭🇰 港股</button>
            <button class="chip" data-ml="US" onclick="setMarketLayout('US', this)">🇺🇸 美股</button>
          </div>
        </div>
        <div class="markets-grid" id="marketsGrid">
          <div class="market-col" id="col-CN">
            <div class="market-col-head"><span>🇨🇳 A 股板块（沪深北）</span><span class="pill" id="cnt-CN">0</span></div>
            <div class="market-cards" id="cards-CN"></div>
          </div>
          <div class="market-col" id="col-HK">
            <div class="market-col-head"><span>🇭🇰 港股板块（港交所）</span><span class="pill" id="cnt-HK">0</span></div>
            <div class="market-cards" id="cards-HK"></div>
          </div>
          <div class="market-col" id="col-US">
            <div class="market-col-head"><span>🇺🇸 美股板块（纽交所/纳指）</span><span class="pill" id="cnt-US">0</span></div>
            <div class="market-cards" id="cards-US"></div>
          </div>
        </div>
      </div>
    </div>
  </div>
</div>

<!-- VIEW 2: ALPHA FACTOR CROSS-SECTION -->
<div class="view" id="view-alpha">
  <div class="box">
    <div class="box-head">
      <div class="box-title">📊 三地候选股 Alpha 因子与估值分位横截面（点击表头排序）</div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <select id="alphaMarketFilter" class="btn" onchange="renderAlphaTable()">
          <option value="ALL">全部市场 (CN/HK/US)</option>
          <option value="CN">仅 A 股 (CN)</option>
          <option value="HK">仅 港股 (HK)</option>
          <option value="US">仅 美股 (US)</option>
        </select>
        <select id="alphaPhaseFilter" class="btn" onchange="renderAlphaTable()">
          <option value="ALL">全部信号位置</option>
          <option value="early">仅看 首发起爆</option>
          <option value="follow">首发起爆 + 扩散跟随</option>
        </select>
        <input id="alphaSearch" class="btn" style="min-width:190px" placeholder="搜索代码 / 名称 / 题材…" oninput="renderAlphaTable()">
      </div>
    </div>
    <div style="overflow-x:auto;max-height:78vh">
      <table class="data-table" id="alphaTable">
        <thead>
          <tr>
            <th onclick="sortAlpha('market')">市场</th>
            <th onclick="sortAlpha('symbol')">代码 / 名称</th>
            <th onclick="sortAlpha('named')">角色</th>
            <th onclick="sortAlpha('phase')">介入阶段</th>
            <th>关联热点</th>
            <th class="num" onclick="sortAlpha('residual5_pct')">5日特质Alpha残差%</th>
            <th class="num" onclick="sortAlpha('ex5')">5日相对超额%</th>
            <th class="num" onclick="sortAlpha('ex20')">20日超额%</th>
            <th class="num" onclick="sortAlpha('beta')">Beta (β)</th>
            <th class="num" onclick="sortAlpha('rsi14')">RSI14</th>
            <th class="num" onclick="sortAlpha('vol20_pct')">20日波动%</th>
            <th class="num" onclick="sortAlpha('drawdown20_pct')">20日回撤%</th>
            <th class="num" onclick="sortAlpha('pe_pct')">PE / 近1年分位</th>
            <th class="num" onclick="sortAlpha('pb_pct')">PB / 近1年分位</th>
            <th class="num" onclick="sortAlpha('yoy')">营收同比%</th>
          </tr>
        </thead>
        <tbody id="alphaTbody"></tbody>
      </table>
    </div>
  </div>
</div>

<!-- VIEW 3: PORTFOLIO & RISK DESK -->
<div class="view" id="view-portfolio">
  <div class="two-col">
    <div class="box">
      <div class="box-head">
        <div class="box-title">💼 本机持仓配置（保存至 private/portfolio.local.json · 0600 权限）</div>
        <div style="display:flex;gap:8px">
          <button class="btn" onclick="addPortfolioRow()">+ 新增持仓行</button>
          <button class="btn active" onclick="savePortfolio()">💾 保存并重算风控</button>
        </div>
      </div>
      <div class="form-grid private-val">
        <div class="field"><label>账户总净值 (人民币 CNY)</label><input type="number" id="pfNav" step="1000"></div>
        <div class="field"><label>单只股票上限 (%)</label><input type="number" id="pfStockCap" step="1" max="100"></div>
        <div class="field"><label>单一热点题材上限 (%)</label><input type="number" id="pfThemeCap" step="1" max="100"></div>
        <div class="field"><label>港币兑人民币 (HKD→CNY)</label><input type="number" id="pfHkd" step="0.001"></div>
        <div class="field"><label>美元兑人民币 (USD→CNY)</label><input type="number" id="pfUsd" step="0.01"></div>
      </div>
      <div style="padding:0 12px 12px;overflow-x:auto" class="private-val">
        <table class="data-table">
          <thead>
            <tr><th>证券代码 (600001 / 00700.HK / MSFT)</th><th>持股数量</th><th>现价 (原币)</th><th>每手股数</th><th>操作</th></tr>
          </thead>
          <tbody id="pfRowsTbody"></tbody>
        </table>
      </div>
      <div id="pfSaveMsg" style="padding:0 14px 12px;font-size:12px;color:var(--muted)"></div>
    </div>

    <div class="box">
      <div class="box-head">
        <div class="box-title">🛡️ 敞口超限核查与热点异动联动</div>
        <span class="pill" id="pfStateBadge">未启用</span>
      </div>
      <div id="pfReportBody" style="padding:14px" class="private-val"></div>
    </div>
  </div>
</div>

<!-- VIEW 4: SOCIAL MEDIA STUDIO & FORWARD LEDGER -->
<div class="view" id="view-studio">
  <div class="two-col">
    <div class="box">
      <div class="box-head">
        <div class="box-title">🎬 四平台自媒体合规脚本一键生成（自动脱敏 · 不荐股）</div>
        <button class="btn active" onclick="copyCurrentDraft()">📋 一键复制当前文案</button>
      </div>
      <div style="padding:12px;display:flex;gap:8px;flex-wrap:wrap;align-items:center;border-bottom:1px solid var(--border)">
        <span style="color:var(--muted);font-size:12px">选择热点聚类：</span>
        <select id="draftTopicSelect" class="btn" onchange="loadDraftForTopic()"></select>
        <button class="chip active" data-plat="douyin" onclick="switchDraftPlatform('douyin', this)">抖音/视频号 60s 口播</button>
        <button class="chip" data-plat="xiaohongshu" onclick="switchDraftPlatform('xiaohongshu', this)">小红书图文笔记</button>
        <button class="chip" data-plat="xueqiu" onclick="switchDraftPlatform('xueqiu', this)">雪球/公众号深度贴</button>
        <button class="chip" data-plat="x_thread" onclick="switchDraftPlatform('x_thread', this)">X / Reddit 英文帖</button>
      </div>
      <div style="padding:12px">
        <textarea class="draft-area" id="draftTextarea" placeholder="选择上方热点自动生成四平台脱敏投研文案…"></textarea>
        <div id="draftCopyHint" style="margin-top:6px;font-size:11.5px;color:var(--muted)">提示：配合右上角「📸 脱敏截图模式」截取主页热点与三地估值分位图，20 分钟即可完成日更。</div>
      </div>
    </div>

    <div style="display:flex;flex-direction:column;gap:14px">
      <div class="box">
        <div class="box-head">
          <div class="box-title">📈 前瞻冻结账本（短线 1/3/5 日 + 中线波段 10/20 日）</div>
          <span class="pill">仅内部自营参考</span>
        </div>
        <div style="padding:12px;overflow-x:auto" class="private-val" id="ledgerSummaryWrap"></div>
      </div>

      <div class="box">
        <div class="box-head">
          <div class="box-title">🛰️ 19 路全球信源健康矩阵 & 模型今日账本</div>
          <span class="pill private-val" id="budgetDetailPill">¥0.00</span>
        </div>
        <div style="padding:12px;max-height:310px;overflow-y:auto" id="feedsHealthWrap"></div>
      </div>
    </div>
  </div>
</div>

<!-- COMPANY DRILL-DOWN MODAL -->
<div class="modal-mask" id="coModal" onclick="if(event.target===this)closeModal()">
  <div class="modal-card" id="coModalBody"></div>
</div>

<script>
let SNAP = null;
let SELECTED_TOPIC = '__ALL__';
let NEWS_FILTER = 'all';
let MARKET_LAYOUT = 'ALL';
let ROLLING_ON = true;
let ROLL_HOVER = false;
let AUTO_REFRESH = true;
let REFRESH_TIMER = null;
let ALPHA_SORT = { key: 'residual5_pct', asc: false };
let CURRENT_DRAFTS = null;
let CURRENT_PLAT = 'douyin';
let PF_POSITIONS = [];

function esc(s) {
  if (s === null || s === undefined) return '—';
  return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function fmtNum(v, digits = 2, suffix = '') {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '—';
  return Number(v).toFixed(digits) + suffix;
}
function fmtSigned(v, digits = 2, suffix = '%') {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '—';
  const n = Number(v);
  return (n >= 0 ? '+' : '') + n.toFixed(digits) + suffix;
}
function valClass(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '';
  return Number(v) > 0 ? 'pos-val' : (Number(v) < 0 ? 'neg-val' : '');
}
function dirBadge(d) {
  if (d === 'up') return '<span class="tag up">利好 ↑</span>';
  if (d === 'down') return '<span class="tag down">利空 ↓</span>';
  if (d === 'mixed') return '<span class="tag neutral" style="color:#fbbf24">多空分歧 ⇄</span>';
  return '<span class="tag neutral">待确认</span>';
}
function phaseBadge(ph) {
  if (!ph) return '';
  const code = ph.code || 'watch';
  return `<span class="phase-badge phase-${esc(code)}" title="${esc(ph.reason || '')}">${esc(ph.label || code)}</span>`;
}

function switchView(name) {
  document.querySelectorAll('.nav-tab').forEach(b => b.classList.toggle('active', b.dataset.view === name));
  document.querySelectorAll('.view').forEach(v => v.classList.toggle('active', v.id === 'view-' + name));
  if (name === 'studio' && SNAP && SNAP.clusters.length && !CURRENT_DRAFTS) {
    loadDraftForTopic();
  }
}

function toggleColorMode() {
  const intl = document.body.classList.toggle('intl-color');
  document.getElementById('colorBtn').textContent = intl ? '配色：绿涨红跌' : '配色：红涨绿跌';
}
function togglePrivacy() {
  const on = document.body.classList.toggle('privacy-mode');
  const btn = document.getElementById('privacyBtn');
  btn.classList.toggle('privacy-on', on);
  btn.textContent = on ? '🔒 已开启脱敏截图' : '📸 脱敏截图模式';
}
function toggleAutoRefresh() {
  AUTO_REFRESH = !AUTO_REFRESH;
  const btn = document.getElementById('autoRefreshBtn');
  btn.classList.toggle('active', AUTO_REFRESH);
  btn.textContent = AUTO_REFRESH ? '自动刷新 15s' : '自动刷新: 关';
}
function toggleRolling() {
  ROLLING_ON = !ROLLING_ON;
  const btn = document.getElementById('rollToggleBtn');
  btn.classList.toggle('active', ROLLING_ON);
  btn.textContent = ROLLING_ON ? '滚动: 开' : '滚动: 暂停';
}

async function reloadSnapshot() {
  const hours = document.getElementById('windowSelect').value;
  try {
    const res = await fetch(`/api/snapshot?hours=${encodeURIComponent(hours)}`, { cache: 'no-store' });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    SNAP = await res.json();
    renderAll();
  } catch (err) {
    document.getElementById('clockStamp').textContent = '连接中断: ' + err.message;
  }
}

function renderAll() {
  if (!SNAP) return;
  document.getElementById('clockStamp').textContent = '更新 ' + (SNAP.at || '').slice(11, 19);

  // Top sessions & feeds & budget
  const s = SNAP.sessions || {};
  const f = SNAP.feeds || {};
  const b = SNAP.budget || {};
  const rev = (SNAP.queue || {}).reviews || {};
  document.getElementById('sessionStrip').innerHTML = [
    `<span class="pill ${s.CN?.open ? 'open' : ''}">🇨🇳 A股 ${s.CN?.open ? '交易中' : '休市'}</span>`,
    `<span class="pill ${s.HK?.open ? 'open' : ''}">🇭🇰 港股 ${s.HK?.open ? '交易中' : '休市'}</span>`,
    `<span class="pill ${s.US?.open ? 'open' : ''}">🇺🇸 美股 ${s.US?.open ? '交易中' : '休市'}</span>`,
    `<span class="pill ${f.failing?.length ? 'warn' : 'open'}">信源 ${f.healthy || 0}/${f.total || 0}</span>`,
    `<span class="pill">已核验 ${rev.done || 0} · 队列 ${rev.queued || 0}</span>`,
    `<span class="pill private-val">今日模型 ¥${fmtNum(b.today_cny, 2)} / ¥${fmtNum(b.daily_cap_cny, 1)}</span>`
  ].join('');

  const bState = SNAP.boards?.state;
  const bPill = document.getElementById('boardStatePill');
  bPill.textContent = bState === 'closed' ? 'A股概念板块：休市待开盘' : `盘中扫描板块：${bState} 个`;

  if (SELECTED_TOPIC !== '__ALL__' && !SNAP.clusters.some(c => c.topic === SELECTED_TOPIC)) {
    SELECTED_TOPIC = '__ALL__';
  }

  renderNews();
  renderClusters();
  renderMarkets();
  renderAlphaTable();
  renderPortfolio();
  renderStudioAndLedger();
}

function setNewsFilter(mode, el) {
  NEWS_FILTER = mode;
  document.querySelectorAll('[data-nf]').forEach(x => x.classList.toggle('active', x === el));
  renderNews();
}

function renderNews() {
  if (!SNAP) return;
  const q = (document.getElementById('newsSearch').value || '').trim().toLowerCase();
  const list = (SNAP.news || []).filter(n => {
    if (NEWS_FILTER === 'consensus' && (!n.topics || !n.topics.length)) return false;
    if (NEWS_FILTER === 'named' && (!n.named || !n.named.length)) return false;
    if (NEWS_FILTER === 'overseas' && !n.overseas_policy) return false;
    if (q) {
      const blob = `${n.title} ${n.source} ${(n.topics||[]).join(' ')} ${(n.named||[]).join(' ')}`.toLowerCase();
      if (!blob.includes(q)) return false;
    }
    return true;
  });
  document.getElementById('newsCountPill').textContent = list.length;
  const vp = document.getElementById('newsViewport');
  if (!list.length) {
    vp.innerHTML = '<div class="empty-hint">当前筛选条件下暂无快讯</div>';
    return;
  }
  vp.innerHTML = list.map(n => {
    const timeStr = (n.seen || '').slice(11, 19);
    const hasHit = n.topics && n.topics.length > 0;
    const novTag = n.novelty === 'increment'
      ? '<span class="tag inc">增量数字催化</span>'
      : (n.novelty === 'update' ? '<span class="tag neutral">进展更新</span>' : '');
    const repTag = n.reprints > 0 ? `<span class="tag neutral">折叠转载 ×${n.reprints}</span>` : '';
    const topicTags = (n.topics || []).map(t => {
      const d = (n.directions || {})[t] || n.impact;
      const arrow = d === 'up' ? '↑' : (d === 'down' ? '↓' : '');
      return `<span class="tag topic" onclick="selectTopic('${esc(t)}')">#${esc(t)} ${arrow}</span>`;
    }).join('');
    const namedTags = (n.named || []).map(nm => `<span class="tag named">🎯 ${esc(nm)}</span>`).join('');
    const titleHtml = n.link
      ? `<a href="${esc(n.link)}" target="_blank" rel="noreferrer noopener" style="color:var(--text)">${esc(n.title)} ↗</a>`
      : esc(n.title);
    return `<div class="news-item ${hasHit ? 'consensus' : ''}">
      <div class="news-meta"><span>${esc(n.source)}</span><span>${esc(timeStr)}</span></div>
      <div class="news-title">${titleHtml}</div>
      <div class="news-tags">${novTag}${repTag}${topicTags}${namedTags}</div>
    </div>`;
  }).join('');
}

function selectTopic(topic) {
  SELECTED_TOPIC = topic;
  renderClusters();
  renderMarkets();
}

function openTopicDraft(topic) {
  switchView('studio');
  const sel = document.getElementById('draftTopicSelect');
  if (sel) {
    sel.value = topic;
    loadDraftForTopic();
  }
}

function renderClusters() {
  if (!SNAP) return;
  const clusters = SNAP.clusters || [];
  const strip = document.getElementById('clusterStrip');
  const totalSigs = clusters.reduce((a, c) => a + c.signal_count, 0);
  const allCard = `<div class="cluster-card ${SELECTED_TOPIC === '__ALL__' ? 'active' : ''}" onclick="selectTopic('__ALL__')">
    <div class="cluster-top"><span>🌐 全部热点汇总</span><span class="pill">${clusters.length} 个聚类</span></div>
    <div class="cluster-sub"><span>共 ${totalSigs} 条双模型信号</span><span>三地全局视图</span></div>
  </div>`;

  const cardsHtml = clusters.map(c => {
    const bd = c.board;
    const scoreTxt = bd && bd.score !== null && bd.score !== undefined
      ? `追高 ${bd.score} · ${esc(bd.stage || '')}`
      : (c.named_count ? `点名 ${c.named_count} 家` : '行业传导');
    return `<div class="cluster-card ${SELECTED_TOPIC === c.topic ? 'active' : ''}" onclick="selectTopic('${esc(c.topic)}')">
      <div class="cluster-top"><span>${esc(c.topic)}</span>${dirBadge(c.direction)}</div>
      <div class="cluster-sub"><span>🔥 ${c.signal_count} 条线索</span><span>${scoreTxt}</span></div>
    </div>`;
  }).join('');
  strip.innerHTML = allCard + cardsHtml;

  const detailWrap = document.getElementById('clusterDetailWrap');
  if (SELECTED_TOPIC === '__ALL__') {
    detailWrap.innerHTML = '';
    return;
  }
  const cur = clusters.find(c => c.topic === SELECTED_TOPIC);
  if (!cur) {
    detailWrap.innerHTML = '';
    return;
  }
  const boardBanner = cur.board
    ? `<span class="pill warn">关联概念板块：${esc(cur.board.name)} (${fmtSigned(cur.board.pct)}) · 追高风险 ${cur.board.score ?? '—'}/100 (${esc(cur.board.stage || '观察')})</span>`
    : `<span class="pill">盘中概念板块：休市或暂无极端异动</span>`;

  const evHtml = (cur.events || []).slice(0, 12).map(ev => {
    const t = (ev.seen || '').slice(5, 16).replace('T', ' ');
    const linkHtml = ev.link
      ? `<a href="${esc(ev.link)}" target="_blank" rel="noreferrer">${esc(ev.title)} ↗</a>`
      : esc(ev.title);
    return `<div class="ev-row">
      <div style="display:flex;justify-content:space-between;gap:8px">
        <span>${dirBadge(ev.direction)} <strong>${linkHtml}</strong></span>
        <span style="color:var(--muted);white-space:nowrap">${esc(ev.source)} · ${esc(t)}</span>
      </div>
      <div class="ev-reasons">DeepSeek: ${esc(ev.deepseek_reason || '—')} ｜ Kimi: ${esc(ev.kimi_reason || '—')}</div>
    </div>`;
  }).join('');

  detailWrap.innerHTML = `<div class="cluster-detail">
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <strong style="font-size:14px">🎯 聚类剖析：${esc(cur.topic)}</strong>
        ${dirBadge(cur.direction)}
        <span class="pill">看多 ${cur.dir_counts.up} · 看空 ${cur.dir_counts.down} · 待定 ${cur.dir_counts.unknown}</span>
        ${boardBanner}
      </div>
      <button class="btn active" onclick="openTopicDraft('${esc(cur.topic)}')">🎬 一键生成该热点自媒体脚本</button>
    </div>
    <div class="logic-grid">
      <div class="logic-cell"><div class="logic-label">🔗 一阶/二阶产业链传导路径</div><div>${esc(cur.chain)}</div></div>
      <div class="logic-cell"><div class="logic-label">🛑 反方逻辑与证伪红线</div><div>${esc(cur.downside)}</div></div>
      <div class="logic-cell"><div class="logic-label">🔍 1–4 周核心业绩验证指标</div><div>${esc(cur.verify)}</div></div>
    </div>
    <div class="events-collapse">${evHtml}</div>
  </div>`;
}

function setMarketLayout(mode, el) {
  MARKET_LAYOUT = mode;
  document.querySelectorAll('[data-ml]').forEach(x => x.classList.toggle('active', x === el));
  const grid = document.getElementById('marketsGrid');
  grid.classList.toggle('single-col', mode !== 'ALL');
  ['CN', 'HK', 'US'].forEach(m => {
    document.getElementById('col-' + m).style.display = (mode === 'ALL' || mode === m) ? 'flex' : 'none';
  });
}

function renderMarkets() {
  if (!SNAP) return;
  const filterMode = document.getElementById('companyFilterSelect').value;
  let bucket = SNAP.all_markets || { CN: [], HK: [], US: [] };
  if (SELECTED_TOPIC !== '__ALL__') {
    const c = (SNAP.clusters || []).find(x => x.topic === SELECTED_TOPIC);
    bucket = c ? c.markets : { CN: [], HK: [], US: [] };
    document.getElementById('activeTopicLabel').textContent = '当前热点：' + SELECTED_TOPIC;
  } else {
    document.getElementById('activeTopicLabel').textContent = '全部热点汇总';
  }

  ['CN', 'HK', 'US'].forEach(m => {
    const raw = bucket[m] || [];
    const items = raw.filter(x => {
      if (filterMode === 'named') return x.named;
      if (filterMode === 'early') return x.phase?.code === 'early';
      if (filterMode === 'safe') return !['avoid', 'crowded'].includes(x.phase?.code);
      return true;
    });
    document.getElementById('cnt-' + m).textContent = `${items.length} 家`;
    const container = document.getElementById('cards-' + m);
    if (!items.length) {
      container.innerHTML = `<div class="empty-hint">当前热点在 ${m} 板块暂无匹配标的</div>`;
      return;
    }
    container.innerHTML = items.map(x => renderCompanyCard(x)).join('');
  });
}

function valBarHtml(label, obj) {
  if (!obj || obj.value === undefined || obj.value === null) {
    return `<div class="metric-cell"><div class="metric-k">${label} (近1年分位)</div><div class="metric-v" style="color:var(--dim)">—</div></div>`;
  }
  const pct = Math.max(0, Math.min(100, Number(obj.percentile || 0)));
  const color = pct >= 80 ? '#f43f5e' : (pct >= 60 ? '#f59e0b' : '#22c55e');
  return `<div class="metric-cell">
    <div class="metric-k">${label} ${fmtNum(obj.value, 1)} <span style="float:right;color:${color}">${fmtNum(pct, 0)}%分位</span></div>
    <div class="val-bar"><div class="val-fill" style="width:${pct}%;background:${color}"></div></div>
  </div>`;
}

function renderCompanyCard(x) {
  const q = x.quant || {};
  const f = x.financials;
  const quote = x.quote;
  const pctVal = quote?.pct ?? q.pct;
  const priceStr = quote?.price ? `${fmtNum(quote.price, 2)} ` : '';
  const quoteHtml = pctVal !== null && pctVal !== undefined
    ? `<div class="co-quote ${valClass(pctVal)}">${priceStr}(${fmtSigned(pctVal)})</div>`
    : `<div class="co-quote" style="color:var(--dim)">—</div>`;

  const roleTag = x.named
    ? '<span class="tag named">🎯 新闻点名</span>'
    : '<span class="tag neutral">同行对照</span>';

  const finText = f
    ? `营收 ${fmtNum(f.revenue, 1)}亿 · 同比 <span class="${valClass(f.yoy)}">${fmtSigned(f.yoy, 1)}</span>`
    : '财报待核';

  const risksHtml = (x.risks || []).map(r => `<span class="risk-pill">⚠ ${esc(r)}</span>`).join('');
  let orderHtml = '';
  if (x.orders && x.orders.length) {
    const o = x.orders[0];
    const sc = o.scale_pct ? ` (占上年营收 ${o.scale_pct}%)` : '';
    orderHtml = `<div class="order-strip">📜 近期公告：${esc(o.date)} ${esc(o.stage)} · ${esc(o.contract || '')}${esc(sc)}</div>`;
  } else if (x.claim) {
    orderHtml = `<div class="order-strip">🔎 标题线索：${esc(x.claim.label)} · ${esc((x.claim.amounts||[]).join('、') || '金额待查')}</div>`;
  }

  const payloadAttr = encodeURIComponent(JSON.stringify(x));
  return `<div class="co-card ${x.named ? 'is-named' : ''}" onclick="openCompanyModal('${payloadAttr}')">
    <div class="co-top">
      <div>
        <span class="co-name">${esc(x.name)}</span> <span class="co-sym">${esc(x.symbol)}</span>
        <div style="margin-top:4px;display:flex;gap:4px;flex-wrap:wrap;align-items:center">
          ${roleTag} ${phaseBadge(x.phase)} ${dirBadge(x.direction)}
          ${SELECTED_TOPIC === '__ALL__' ? `<span class="tag topic">#${esc(x.topic)}</span>` : ''}
        </div>
      </div>
      ${quoteHtml}
    </div>
    <div class="co-short">${esc(x.short)}</div>
    <div class="co-metrics">
      <div class="metric-cell">
        <div class="metric-k">5日特质Alpha残差 / 超额</div>
        <div class="metric-v"><span class="${valClass(q.residual5_pct)}">${fmtSigned(q.residual5_pct)}</span> <small style="color:var(--muted)">/ ${fmtSigned(q.ex5)}</small></div>
      </div>
      <div class="metric-cell">
        <div class="metric-k">Beta (β) / RSI14</div>
        <div class="metric-v">${fmtNum(q.beta, 2)} <small style="color:var(--muted)">/ RSI ${fmtNum(q.rsi14, 0)}</small></div>
      </div>
      ${valBarHtml('PE', x.valuation?.pe)}
      ${valBarHtml('PB', x.valuation?.pb)}
    </div>
    <div style="margin-top:6px;font-size:11px;color:var(--muted);display:flex;justify-content:space-between">
      <span>📊 ${finText}</span>
      <span>${esc(f?.period || '')}</span>
    </div>
    ${orderHtml}
    ${risksHtml ? `<div class="co-risks">${risksHtml}</div>` : ''}
  </div>`;
}

function openCompanyModal(encoded) {
  const x = JSON.parse(decodeURIComponent(encoded));
  const q = x.quant || {};
  const f = x.financials || {};
  const ordersHtml = (x.orders || []).map(o => {
    const t = `${o.date || ''} · ${o.stage} · ${o.contract || ''} (${o.signatory || ''}) ${o.scale_pct ? '· 占营收 ' + o.scale_pct + '%' : ''}`;
    return `<li>${o.link ? `<a href="${esc(o.link)}" target="_blank" rel="noreferrer">${esc(t)} ↗</a>` : esc(t)}</li>`;
  }).join('') || '<li style="color:var(--muted)">近 30 日重大合同库暂无匹配记录</li>';

  const evsHtml = (x.events || []).map(e => {
    const t = `${(e.at||'').slice(0,16).replace('T',' ')} [${e.source || '快讯'}] ${e.title}`;
    return `<li>${e.link ? `<a href="${esc(e.link)}" target="_blank" rel="noreferrer">${esc(t)} ↗</a>` : esc(t)}</li>`;
  }).join('') || '<li style="color:var(--muted)">作为行业代表龙头进行横截面对照，暂未被单篇标题直接点名</li>';

  document.getElementById('coModalBody').innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid var(--border);padding-bottom:10px">
      <div>
        <span style="font-size:17px;font-weight:700">${esc(x.name)} (${esc(x.symbol)})</span>
        <span class="pill" style="margin-left:8px">${esc(x.market)} · 基准 ${esc(q.benchmark || '—')}</span>
        ${phaseBadge(x.phase)} ${dirBadge(x.direction)}
      </div>
      <button class="btn" onclick="closeModal()">✕ 关闭</button>
    </div>
    <div style="margin-top:12px;padding:10px;border-radius:8px;background:var(--bg);border:1px solid var(--border)">
      <div><strong>短线操作评估：</strong>${esc(x.short)}（${esc(x.phase?.reason || '')}）</div>
      <div style="margin-top:4px;color:var(--muted)"><strong>中长期基本面验证：</strong>${esc(x.long)}</div>
    </div>
    <h4 style="margin:14px 0 8px">1. 量化 Alpha / Beta 与技术面全因子（截至 ${esc(q.asof || '最新收盘')}）</h4>
    <div class="logic-grid">
      <div class="metric-cell"><div class="metric-k">5日特质Alpha残差 (剥离基准)</div><div class="metric-v ${valClass(q.residual5_pct)}">${fmtSigned(q.residual5_pct)}</div></div>
      <div class="metric-cell"><div class="metric-k">5日 / 20日相对超额</div><div class="metric-v">${fmtSigned(q.ex5)} / ${fmtSigned(q.ex20)}</div></div>
      <div class="metric-cell"><div class="metric-k">Beta / 日均Alpha(bp) / R²</div><div class="metric-v">${fmtNum(q.beta)} / ${fmtNum(q.alpha_bp, 1)}bp / ${fmtNum(q.r2, 2)}</div></div>
      <div class="metric-cell"><div class="metric-k">RSI14 / 20日新高突破</div><div class="metric-v">${fmtNum(q.rsi14, 1)} / ${q.breakout20 ? '是' : '否'}</div></div>
      <div class="metric-cell"><div class="metric-k">20日年化波动 / 最大回撤</div><div class="metric-v">${fmtNum(q.vol20_pct, 1)}% / ${fmtNum(q.drawdown20_pct, 1)}%</div></div>
      <div class="metric-cell"><div class="metric-k">5 / 20 / 60日动量</div><div class="metric-v">${fmtSigned(q.mom5_pct,1)} / ${fmtSigned(q.mom20_pct,1)} / ${fmtSigned(q.mom60_pct,1)}</div></div>
    </div>
    <h4 style="margin:14px 0 8px">2. 财报经营质量与估值分位（${esc(f.period || '无有效报告期')} · ${esc(f.currency || '')}）</h4>
    <div class="logic-grid">
      <div class="metric-cell"><div class="metric-k">营业收入 / 同比增速</div><div class="metric-v">${fmtNum(f.revenue, 2)}亿 / <span class="${valClass(f.yoy)}">${fmtSigned(f.yoy, 1)}</span></div></div>
      <div class="metric-cell"><div class="metric-k">净利润 / 净利率 / 经营现金流比</div><div class="metric-v">${fmtNum(f.profit, 2)}亿 / ${fmtNum(f.margin_pct, 1)}% / ${fmtNum(f.ocf_ratio, 1)}%</div></div>
      <div class="metric-cell"><div class="metric-k">财报原始出处</div><div class="metric-v">${f.link ? `<a href="${esc(f.link)}" target="_blank" rel="noreferrer">${esc(f.src || '查看原文')} ↗</a>` : esc(f.src || '—')}</div></div>
    </div>
    <h4 style="margin:14px 0 6px">3. 近 30 日重大合同核验</h4>
    <ul style="margin:0;padding-left:18px;font-size:12px">${ordersHtml}</ul>
    <h4 style="margin:14px 0 6px">4. 关联点名事件链</h4>
    <ul style="margin:0;padding-left:18px;font-size:12px">${evsHtml}</ul>
  `;
  document.getElementById('coModal').classList.add('open');
}
function closeModal() { document.getElementById('coModal').classList.remove('open'); }

function alphaVal(item, key) {
  const q = item.quant || {};
  if (key === 'market' || key === 'symbol') return item[key] || '';
  if (key === 'named') return item.named ? 1 : 0;
  if (key === 'phase') return { early: 1, follow: 2, watch: 3, crowded: 4, avoid: 5 }[item.phase?.code] || 9;
  if (key === 'pe_pct') return item.valuation?.pe?.percentile ?? -999;
  if (key === 'pb_pct') return item.valuation?.pb?.percentile ?? -999;
  if (key === 'yoy') return item.financials?.yoy ?? -999;
  return q[key] ?? -999;
}

function sortAlpha(key) {
  if (ALPHA_SORT.key === key) ALPHA_SORT.asc = !ALPHA_SORT.asc;
  else ALPHA_SORT = { key, asc: ['market', 'symbol', 'phase', 'pe_pct', 'pb_pct'].includes(key) };
  renderAlphaTable();
}

function renderAlphaTable() {
  if (!SNAP) return;
  const mf = document.getElementById('alphaMarketFilter').value;
  const pf = document.getElementById('alphaPhaseFilter').value;
  const sq = (document.getElementById('alphaSearch').value || '').trim().toLowerCase();

  const rows = (SNAP.factors || []).filter(x => {
    if (mf !== 'ALL' && x.market !== mf) return false;
    if (pf === 'early' && x.phase?.code !== 'early') return false;
    if (pf === 'follow' && !['early', 'follow'].includes(x.phase?.code)) return false;
    if (sq) {
      const blob = `${x.symbol} ${x.name} ${(x.topics||[]).join(' ')}`.toLowerCase();
      if (!blob.includes(sq)) return false;
    }
    return true;
  });

  rows.sort((a, b) => {
    const va = alphaVal(a, ALPHA_SORT.key);
    const vb = alphaVal(b, ALPHA_SORT.key);
    if (va < vb) return ALPHA_SORT.asc ? -1 : 1;
    if (va > vb) return ALPHA_SORT.asc ? 1 : -1;
    return 0;
  });

  const tb = document.getElementById('alphaTbody');
  if (!rows.length) {
    tb.innerHTML = '<tr><td colspan="15" class="empty-hint">无匹配量化样本</td></tr>';
    return;
  }
  tb.innerHTML = rows.map(x => {
    const q = x.quant || {};
    const pe = x.valuation?.pe;
    const pb = x.valuation?.pb;
    const payloadAttr = encodeURIComponent(JSON.stringify(x));
    return `<tr style="cursor:pointer" onclick="openCompanyModal('${payloadAttr}')">
      <td><span class="pill">${esc(x.market)}</span></td>
      <td><strong>${esc(x.name)}</strong> <span class="co-sym">${esc(x.symbol)}</span></td>
      <td>${x.named ? '<span class="tag named">点名</span>' : '<span class="tag neutral">同行</span>'}</td>
      <td>${phaseBadge(x.phase)}</td>
      <td>${(x.topics || []).map(t => `<span class="tag topic">#${esc(t)}</span>`).join(' ')}</td>
      <td class="num ${valClass(q.residual5_pct)}">${fmtSigned(q.residual5_pct)}</td>
      <td class="num ${valClass(q.ex5)}">${fmtSigned(q.ex5)}</td>
      <td class="num ${valClass(q.ex20)}">${fmtSigned(q.ex20)}</td>
      <td class="num">${fmtNum(q.beta)}</td>
      <td class="num">${fmtNum(q.rsi14, 1)}</td>
      <td class="num">${fmtNum(q.vol20_pct, 1)}%</td>
      <td class="num">${fmtNum(q.drawdown20_pct, 1)}%</td>
      <td class="num">${pe ? `${fmtNum(pe.value,1)} (${fmtNum(pe.percentile,0)}%)` : '—'}</td>
      <td class="num">${pb ? `${fmtNum(pb.value,1)} (${fmtNum(pb.percentile,0)}%)` : '—'}</td>
      <td class="num ${valClass(x.financials?.yoy)}">${fmtSigned(x.financials?.yoy, 1)}</td>
    </tr>`;
  }).join('');
}

/* Portfolio Editor */
let PF_LOADED_ONCE = false;
function renderPortfolio() {
  if (!SNAP || !SNAP.portfolio) return;
  const pf = SNAP.portfolio;
  const book = pf.book || {};
  if (!PF_LOADED_ONCE) {
    document.getElementById('pfNav').value = book.nav_cny ?? 200000;
    document.getElementById('pfStockCap').value = book.max_stock_pct ?? 10;
    document.getElementById('pfThemeCap').value = book.max_theme_pct ?? 25;
    document.getElementById('pfHkd').value = book.fx_to_cny?.HKD ?? 0.92;
    document.getElementById('pfUsd').value = book.fx_to_cny?.USD ?? 7.20;
    PF_POSITIONS = (book.positions || []).map(p => ({ ...p }));
    renderPfRows();
    PF_LOADED_ONCE = true;
  }
  const badge = document.getElementById('pfStateBadge');
  badge.textContent = pf.configured ? '已启用本机持仓' : '未保存（当前为模板）';
  badge.className = 'pill ' + (pf.configured ? 'open' : 'warn');

  const rep = pf.analysis || {};
  const body = document.getElementById('pfReportBody');
  if (!rep.configured) {
    body.innerHTML = '<div class="empty-hint">左侧填入真实持股数量与现价后点击「保存并重算风控」，系统将自动创建 private/portfolio.local.json 并实时监控单票/单题材超限与盘中板块异动。</div>';
    return;
  }
  if (rep.error) {
    body.innerHTML = `<div class="empty-hint" style="color:var(--danger)">持仓校验错误：${esc(rep.error)}</div>`;
    return;
  }
  const mkts = Object.entries(rep.markets || {}).map(([m, w]) => `<span class="pill">${esc(m)} 占净值 ${fmtNum(w, 2)}%</span>`).join(' ');
  const topics = Object.entries(rep.topics || {}).map(([t, w]) => {
    const over = w > rep.theme_cap;
    return `<div style="margin-bottom:7px">
      <div style="display:flex;justify-content:space-between;font-size:12px">
        <span>${esc(t)} ${over ? '<span class="risk-pill">超上限</span>' : ''}</span>
        <span>${fmtNum(w, 2)}% / 上限 ${rep.theme_cap}%</span>
      </div>
      <div class="val-bar"><div class="val-fill" style="width:${Math.min(100, w / rep.theme_cap * 100)}%;background:${over ? '#f43f5e' : '#3b82f6'}"></div></div>
    </div>`;
  }).join('') || '<div style="color:var(--muted)">暂无映射至 45 个行业的持仓题材</div>';

  const posHtml = (rep.positions || []).map(p => `<div class="metric-cell" style="margin-bottom:8px">
    <div style="display:flex;justify-content:space-between">
      <strong>${esc(p.symbol)} (${esc(p.market)}) · 仓位 ${fmtNum(p.weight, 2)}%</strong>
      <span>${esc(p.action)}</span>
    </div>
    <div style="font-size:11.5px;color:var(--muted);margin-top:3px">
      映射题材：${esc((p.topics||[]).join('、') || '无')} ｜ 风控建议上限股数：${p.scenario_shares ?? p.shares} 股（当前 ${p.shares} 股）
      ${p.active?.length ? ` ｜ <span style="color:#fde047">近期活跃信号：${esc(p.active.join('、'))}</span>` : ''}
    </div>
  </div>`).join('');

  body.innerHTML = `<div style="margin-bottom:12px">${mkts}</div>
    <h4 style="margin:10px 0 6px">单一题材合并敞口监控</h4>${topics}
    <h4 style="margin:14px 0 6px">单票风控与盘中联动明细</h4>${posHtml}`;
}

function renderPfRows() {
  const tb = document.getElementById('pfRowsTbody');
  tb.innerHTML = PF_POSITIONS.map((p, i) => `<tr>
    <td><input class="btn" style="width:120px" value="${esc(p.symbol || '')}" onchange="PF_POSITIONS[${i}].symbol=this.value"></td>
    <td><input class="btn" type="number" style="width:95px" value="${p.shares ?? 100}" onchange="PF_POSITIONS[${i}].shares=Number(this.value)"></td>
    <td><input class="btn" type="number" step="0.01" style="width:95px" value="${p.price ?? 10}" onchange="PF_POSITIONS[${i}].price=Number(this.value)"></td>
    <td><input class="btn" type="number" style="width:75px" value="${p.lot ?? 100}" onchange="PF_POSITIONS[${i}].lot=Number(this.value)"></td>
    <td><button class="btn" onclick="PF_POSITIONS.splice(${i},1);renderPfRows()">删除</button></td>
  </tr>`).join('');
}
function addPortfolioRow() {
  PF_POSITIONS.push({ symbol: '', shares: 100, price: 10, lot: 100 });
  renderPfRows();
}
async function savePortfolio() {
  const msg = document.getElementById('pfSaveMsg');
  msg.textContent = '正在校验并保存…';
  const payload = {
    nav_cny: Number(document.getElementById('pfNav').value),
    max_stock_pct: Number(document.getElementById('pfStockCap').value),
    max_theme_pct: Number(document.getElementById('pfThemeCap').value),
    fx_to_cny: {
      HKD: Number(document.getElementById('pfHkd').value),
      USD: Number(document.getElementById('pfUsd').value),
    },
    positions: PF_POSITIONS.filter(p => (p.symbol || '').trim()),
  };
  try {
    const res = await fetch('/api/portfolio', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Agent-Finance': '1' },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || '保存失败');
    SNAP.portfolio = data.portfolio;
    PF_LOADED_ONCE = false;
    renderPortfolio();
    msg.style.color = '#4ade80';
    msg.textContent = '✓ 已成功写入 private/portfolio.local.json 并更新敞口风控';
  } catch (err) {
    msg.style.color = '#fb7185';
    msg.textContent = '✕ ' + err.message;
  }
}

/* Studio & Forward Ledger */
function renderStudioAndLedger() {
  if (!SNAP) return;
  const sel = document.getElementById('draftTopicSelect');
  const prev = sel.value;
  sel.innerHTML = (SNAP.clusters || []).map(c =>
    `<option value="${esc(c.topic)}">${esc(c.topic)} (${c.signal_count}条线索)</option>`
  ).join('');
  if (prev && (SNAP.clusters || []).some(c => c.topic === prev)) sel.value = prev;

  // Ledger summary table
  const hs = SNAP.ledger?.horizons || [];
  document.getElementById('ledgerSummaryWrap').innerHTML = hs.length ? `
    <table class="data-table">
      <thead><tr><th>持有窗口</th><th class="num">已冻结样本</th><th class="num">看多 / 看空</th><th class="num">到期已结算</th><th class="num">命中率</th><th class="num">平均超额收益</th></tr></thead>
      <tbody>${hs.map(h => `<tr>
        <td><strong>${h.horizon} 个交易日</strong> ${h.horizon >= 10 ? '<span class="tag topic">中线波段</span>' : '<span class="tag neutral">短线事件</span>'}</td>
        <td class="num">${h.total}</td>
        <td class="num">${h.up} / ${h.down}</td>
        <td class="num">${h.settled}</td>
        <td class="num">${h.hit_rate_pct !== null ? h.hit_rate_pct + '%' : '待到期'}</td>
        <td class="num ${valClass(h.mean_excess_pct)}">${h.mean_excess_pct !== null ? fmtSigned(h.mean_excess_pct) : '待到期'}</td>
      </tr>`).join('')}</tbody>
    </table>
  ` : '<div class="empty-hint">暂无已冻结的前瞻记录</div>';

  const b = SNAP.budget || {};
  document.getElementById('budgetDetailPill').textContent = `今日累计 ¥${fmtNum(b.today_cny, 3)} / 上限 ¥${fmtNum(b.daily_cap_cny, 1)}`;
  const feeds = SNAP.feeds?.items || [];
  document.getElementById('feedsHealthWrap').innerHTML = `<div style="display:flex;flex-wrap:wrap;gap:6px">` +
    feeds.map(f => `<span class="pill ${f.healthy ? 'open' : 'warn'}" title="${esc(f.error || ('最近成功: ' + (f.ok || '')))}">${f.healthy ? '●' : '▲'} ${esc(f.name)}</span>`).join('') +
    `</div>`;
}

async function loadDraftForTopic() {
  const topic = document.getElementById('draftTopicSelect').value;
  if (!topic) return;
  const res = await fetch(`/api/draft?topic=${encodeURIComponent(topic)}`, { cache: 'no-store' });
  if (!res.ok) return;
  CURRENT_DRAFTS = await res.json();
  document.getElementById('draftTextarea').value = CURRENT_DRAFTS[CURRENT_PLAT] || '';
}
function switchDraftPlatform(plat, el) {
  CURRENT_PLAT = plat;
  document.querySelectorAll('[data-plat]').forEach(x => x.classList.toggle('active', x === el));
  if (CURRENT_DRAFTS) {
    document.getElementById('draftTextarea').value = CURRENT_DRAFTS[plat] || '';
  } else {
    loadDraftForTopic();
  }
}
async function copyCurrentDraft() {
  const ta = document.getElementById('draftTextarea');
  await navigator.clipboard.writeText(ta.value);
  const hint = document.getElementById('draftCopyHint');
  hint.style.color = '#4ade80';
  hint.textContent = '✓ 已复制到剪贴板！发稿前请核对公开出处链接。';
}

/* Smooth Rolling News Ticker Loop + Periodic Snapshot Refresh */
document.addEventListener('DOMContentLoaded', () => {
  const vp = document.getElementById('newsViewport');
  vp.addEventListener('mouseenter', () => { ROLL_HOVER = true; });
  vp.addEventListener('mouseleave', () => { ROLL_HOVER = false; });

  setInterval(() => {
    if (!ROLLING_ON || ROLL_HOVER) return;
    const el = document.getElementById('newsViewport');
    if (!el || el.scrollHeight <= el.clientHeight + 20) return;
    if (el.scrollTop + el.clientHeight >= el.scrollHeight - 4) {
      el.scrollTop = 0;
    } else {
      el.scrollTop += 1;
    }
  }, 65);

  setInterval(() => {
    if (AUTO_REFRESH && !document.hidden) reloadSnapshot();
  }, 15000);

  reloadSnapshot();
});
</script>
</body>
</html>
"""
