/**
 * Options War Room — 美股期權異動分析與 Black-Scholes 損益模擬器
 * 純前端零框架，支援 GitHub Pages 免費託管與本機 file:// 雙擊開啟。
 */

(function () {
  "use strict";

  // -------------------------------------------------------------------------
  // State
  // -------------------------------------------------------------------------
  let DATA = null;
  let currentTicker = null;
  let unusualSide = "CALL";
  let smallOtmSide = "CALL";
  let currentBoard = "radar2";
  let simStrategy = "LONG_CALL";

  const HOT_PRIORITY = ["NVDA", "TSLA", "AAPL", "META", "AMD", "MU", "AVGO", "PLTR", "SPY", "QQQ", "GS", "MSFT"];
  const STORAGE_TOKEN_KEY = "owr_gh_pat_v1";
  const STORAGE_REPO_KEY = "owr_gh_repo_v1";
  const DEFAULT_REPO = "appleboyapplegirl12-pixel/AutoStockScreener";
  const WORKFLOW_FILE = "daily_scan.yml";

  let uiInitialized = false;
  let refreshBound = false;
  let refreshInFlight = false;
  let refreshTimerInterval = null;
  let refreshPollTimeout = null;

  // -------------------------------------------------------------------------
  // Formatting Helpers
  // -------------------------------------------------------------------------
  const $ = (id) => document.getElementById(id);

  function fmtStrike(v) {
    const n = Number(v);
    if (!Number.isFinite(n)) return "--";
    return Math.abs(n - Math.round(n)) < 1e-6 ? `$${Math.round(n)}` : `$${Number(n.toFixed(2))}`;
  }

  function fmtMoney(v, decimals = 0) {
    const n = Number(v);
    if (!Number.isFinite(n)) return "--";
    const abs = Math.abs(n);
    const sign = n < 0 ? "-" : "";
    if (decimals === 0 && abs >= 1_000_000) {
      return `${sign}$${(abs / 1_000_000).toFixed(2)}M`;
    }
    return `${sign}$${abs.toLocaleString("en-US", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    })}`;
  }

  function fmtSignedMoney(v, decimals = 0) {
    const n = Number(v);
    if (!Number.isFinite(n)) return "--";
    const sign = n > 0 ? "+" : n < 0 ? "-" : "";
    return `${sign}$${Math.abs(n).toLocaleString("en-US", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    })}`;
  }

  function fmtPct(v) {
    const n = Number(v);
    if (!Number.isFinite(n)) return "--";
    return `${n >= 0 ? "+" : ""}${n.toFixed(2)}%`;
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // -------------------------------------------------------------------------
  // Black-Scholes Pricing & Greeks (Pure JS)
  // -------------------------------------------------------------------------
  function normCdf(x) {
    const a1 = 0.254829592;
    const a2 = -0.284496736;
    const a3 = 1.421413741;
    const a4 = -1.453152027;
    const a5 = 1.061405429;
    const p = 0.3275911;
    const sign = x < 0 ? -1 : 1;
    const z = Math.abs(x) / Math.sqrt(2);
    const t = 1.0 / (1.0 + p * z);
    const y = 1.0 - (((((a5 * t + a4) * t + a3) * t + a2) * t + a1) * t) * Math.exp(-z * z);
    return 0.5 * (1.0 + sign * y);
  }

  function normPdf(x) {
    return Math.exp(-0.5 * x * x) / Math.sqrt(2 * Math.PI);
  }

  function bsPriceAndGreeks(isCall, S, K, T, r, sigma) {
    if (T <= 1e-6 || sigma <= 1e-6 || S <= 0 || K <= 0) {
      const intrinsic = isCall ? Math.max(0, S - K) : Math.max(0, K - S);
      return {
        price: intrinsic,
        delta: isCall ? (S > K ? 1 : 0) : (S < K ? -1 : 0),
        gamma: 0,
        theta: 0,
        vega: 0,
      };
    }
    const sqrtT = Math.sqrt(T);
    const d1 = (Math.log(S / K) + (r + 0.5 * sigma * sigma) * T) / (sigma * sqrtT);
    const d2 = d1 - sigma * sqrtT;
    const pdfD1 = normPdf(d1);

    let price, delta, thetaAnnual;
    if (isCall) {
      price = S * normCdf(d1) - K * Math.exp(-r * T) * normCdf(d2);
      delta = normCdf(d1);
      thetaAnnual = -(S * pdfD1 * sigma) / (2 * sqrtT) - r * K * Math.exp(-r * T) * normCdf(d2);
    } else {
      price = K * Math.exp(-r * T) * normCdf(-d2) - S * normCdf(-d1);
      delta = normCdf(d1) - 1;
      thetaAnnual = -(S * pdfD1 * sigma) / (2 * sqrtT) + r * K * Math.exp(-r * T) * normCdf(-d2);
    }
    const gamma = pdfD1 / (S * sigma * sqrtT);
    const vega = (S * pdfD1 * sqrtT) / 100.0; // per 1% IV move
    const theta = thetaAnnual / 365.0; // per calendar day
    return { price, delta, gamma, theta, vega };
  }

  // -------------------------------------------------------------------------
  // Data Loading (Dual Mode: JS Global + HTTP JSON Fresh Fetch)
  // -------------------------------------------------------------------------
  async function loadDashboardData() {
    // 立即綁定分頁與雲端刷新按鈕，確保未等完數據載入前點擊都會即時彈出視窗
    if (!refreshBound) {
      setupCloudRefresh();
      refreshBound = true;
    }

    if (window.__OPTIONS_DASHBOARD_DATA__) {
      DATA = window.__OPTIONS_DASHBOARD_DATA__;
    }
    if (window.location.protocol.startsWith("http")) {
      try {
        const resp = await fetch(`data/us_options_data.json?ts=${Date.now()}`, { cache: "no-store" });
        if (resp.ok) {
          DATA = await resp.json();
        }
      } catch (err) {
        console.warn("Falling back to embedded JS snapshot:", err);
      }
    }

    if (!DATA || !DATA.tickers) {
      DATA = {
        meta: { tradeDate: "尚未生成數據", scannedCount: 0, activePrefilteredCount: 0, analyzedTickerCount: 0 },
        radar1: [],
        radar2: [],
        radar3: [],
        smallOtmPutRadar: [],
        putRadar: [],
        tickers: {},
      };
    }

    initUI();
  }

  // -------------------------------------------------------------------------
  // UI Initialization & Tab Switching
  // -------------------------------------------------------------------------
  function initUI() {
    const meta = DATA.meta || {};
    $("metaDate").textContent = `美股交易日 ${meta.tradeDate || "--"}`;
    $("metaCount").textContent = `深度期權庫 ${meta.analyzedTickerCount || Object.keys(DATA.tickers).length} 隻`;

    // KPI counts
    $("kpiR1").textContent = (DATA.radar1 || []).length;
    $("kpiR2").textContent = (DATA.radar2 || []).length;
    $("kpiR3").textContent = (DATA.radar3 || []).length;
    if ($("kpiR4Put")) $("kpiR4Put").textContent = (DATA.smallOtmPutRadar || []).length;
    $("kpiPut").textContent = (DATA.putRadar || []).length;

    if (!uiInitialized) {
      setupTabs();
      setupSearch();
      setupSideSwitches();
      setupRadarFilters();
      setupSimulator();
      if (!refreshBound) {
        setupCloudRefresh();
        refreshBound = true;
      }
      uiInitialized = true;
    }

    setupHotChips();

    // Keep current ticker if still present, otherwise pick best default
    const targetTicker = (currentTicker && DATA.tickers[currentTicker]) ? currentTicker : pickDefaultTicker();
    if (targetTicker) {
      selectTicker(targetTicker);
    }

    renderRadarBoard(currentBoard);
    updateSimulator();
  }

  function pickDefaultTicker() {
    if (DATA.radar1 && DATA.radar1.length) return DATA.radar1[0].ticker;
    if (DATA.radar2 && DATA.radar2.length) return DATA.radar2[0].ticker;
    for (const sym of HOT_PRIORITY) {
      if (DATA.tickers[sym]) return sym;
    }
    const keys = Object.keys(DATA.tickers);
    return keys.length ? keys[0] : null;
  }

  function switchTab(tabName) {
    document.querySelectorAll(".tab-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tabName);
    });
    document.querySelectorAll(".tab-panel").forEach((p) => {
      p.classList.toggle("active", p.id === `tab-${tabName}`);
    });
    if (tabName === "simulator") {
      updateSimulator();
    }
  }

  function setupTabs() {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });
  }

  // -------------------------------------------------------------------------
  // Tab 1: Search & Ticker Options Analyzer
  // -------------------------------------------------------------------------
  function setupSearch() {
    const input = $("tickerSearchInput");
    const btn = $("tickerSearchBtn");
    const dd = $("searchDropdown");

    const doSearch = () => {
      const q = input.value.trim().toUpperCase();
      if (!q) return;
      dd.classList.add("hidden");
      selectTicker(q);
    };

    btn.addEventListener("click", doSearch);
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") doSearch();
    });

    input.addEventListener("input", () => {
      const q = input.value.trim().toUpperCase();
      if (!q) {
        dd.classList.add("hidden");
        return;
      }
      const matches = Object.values(DATA.tickers)
        .filter((t) => t.ticker.includes(q) || (t.name || "").toUpperCase().includes(q))
        .sort((a, b) => {
          const aExact = a.ticker.startsWith(q) ? 1 : 0;
          const bExact = b.ticker.startsWith(q) ? 1 : 0;
          if (aExact !== bExact) return bExact - aExact;
          return (b.burstScore || 0) - (a.burstScore || 0);
        })
        .slice(0, 8);

      if (!matches.length) {
        dd.innerHTML = `<div class="dd-item"><span class="muted">按 Enter 檢視 ${esc(q)} 外部連結或手動模擬</span></div>`;
        dd.classList.remove("hidden");
        return;
      }

      dd.innerHTML = matches
        .map((t) => {
          const pctCls = t.pctChange >= 0 ? "text-bull" : "text-bear";
          return `
            <div class="dd-item" data-sym="${esc(t.ticker)}">
              <div class="dd-left">
                <span class="dd-sym mono">${esc(t.ticker)}</span>
                <span class="dd-name">${esc(t.name)}</span>
              </div>
              <div class="dd-right mono">
                <span>$${Number(t.close).toFixed(2)}</span>
                <span class="${pctCls}">${fmtPct(t.pctChange)}</span>
                <span class="tag tag-cyan">${t.burstScore}分</span>
              </div>
            </div>
          `;
        })
        .join("");

      dd.querySelectorAll(".dd-item[data-sym]").forEach((el) => {
        el.addEventListener("click", () => {
          input.value = el.dataset.sym;
          dd.classList.add("hidden");
          selectTicker(el.dataset.sym);
        });
      });
      dd.classList.remove("hidden");
    });

    document.addEventListener("click", (e) => {
      if (!e.target.closest(".search-box-wrap")) {
        dd.classList.add("hidden");
      }
    });
  }

  function setupHotChips() {
    const wrap = $("hotChips");
    const available = HOT_PRIORITY.filter((s) => DATA.tickers[s]);
    const extra = Object.values(DATA.tickers)
      .sort((a, b) => (b.burstScore || 0) - (a.burstScore || 0))
      .map((t) => t.ticker)
      .filter((s) => !available.includes(s));

    const chips = [...available, ...extra].slice(0, 12);
    wrap.innerHTML = chips
      .map((sym) => `<button class="chip" data-sym="${esc(sym)}">${esc(sym)}</button>`)
      .join("");

    wrap.querySelectorAll(".chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("tickerSearchInput").value = btn.dataset.sym;
        selectTicker(btn.dataset.sym);
      });
    });
  }

  function setupSideSwitches() {
    $("unusualSideSwitch").querySelectorAll(".mini-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        unusualSide = btn.dataset.side;
        $("unusualSideSwitch").querySelectorAll(".mini-btn").forEach((b) => b.classList.toggle("active", b === btn));
        if (currentTicker && DATA.tickers[currentTicker]) {
          renderUnusualBlocks(DATA.tickers[currentTicker]);
        }
      });
    });

    $("smallOtmSideSwitch").querySelectorAll(".mini-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        smallOtmSide = btn.dataset.side;
        $("smallOtmSideSwitch").querySelectorAll(".mini-btn").forEach((b) => b.classList.toggle("active", b === btn));
        if (currentTicker && DATA.tickers[currentTicker]) {
          renderSmallOtmPicks(DATA.tickers[currentTicker]);
        }
      });
    });
  }

  function selectTicker(rawSym) {
    const sym = String(rawSym || "").trim().toUpperCase().replace("-", ".");
    const prof = DATA.tickers[sym];

    document.querySelectorAll(".hot-chips .chip").forEach((c) => {
      c.classList.toggle("active", c.dataset.sym === sym);
    });

    if (!prof) {
      $("tickerProfileArea").classList.add("hidden");
      $("tickerNotFoundBanner").classList.remove("hidden");
      $("notFoundTitle").textContent = `今日快照尚未收錄「${sym}」`;
      $("notFoundTvLink").href = `https://www.tradingview.com/chart/?symbol=${encodeURIComponent(sym)}`;
      $("notFoundYfLink").href = `https://finance.yahoo.com/quote/${encodeURIComponent(sym.replace(".", "-"))}/options/`;
      $("notFoundManualSimBtn").onclick = () => {
        $("simLoadedLabel").textContent = `手動模擬：${sym}（請自行輸入現價與合約報價）`;
        switchTab("simulator");
      };
      return;
    }

    currentTicker = sym;
    $("tickerNotFoundBanner").classList.add("hidden");
    $("tickerProfileArea").classList.remove("hidden");

    // Hero info
    $("profTicker").textContent = prof.ticker;
    $("profName").textContent = prof.name;
    $("profPrice").textContent = `$${Number(prof.close).toFixed(2)}`;

    const pctEl = $("profPct");
    pctEl.textContent = fmtPct(prof.pctChange);
    pctEl.className = `pct-pill mono ${prof.pctChange >= 0 ? "tag-bull" : "tag-bear"}`;

    $("profVolRatio").textContent = `${Number(prof.volRatio).toFixed(2)}x`;
    $("profTvBtn").href = prof.tvUrl || `https://www.tradingview.com/chart/?symbol=${encodeURIComponent(prof.ticker)}`;

    const trendBadge = $("profTrendBadge");
    trendBadge.textContent = prof.trend || "區間震盪";
    trendBadge.className =
      prof.trend === "長線多頭" ? "tag tag-bull" : prof.trend === "長線空頭" ? "tag tag-bear" : "tag tag-muted";

    $("profFiveDimBadge").classList.toggle("hidden", !prof.isFiveDim);

    // Sentiment bar
    const callPct = Number(prof.callFlowPct ?? 50);
    const putPct = Math.max(0, +(100 - callPct).toFixed(1));
    $("flowCallBar").style.width = `${callPct}%`;
    $("flowPutBar").style.width = `${putPct}%`;
    $("profCallFlowPct").textContent = `${callPct.toFixed(1)}%`;
    $("profPutFlowPct").textContent = `${putPct.toFixed(1)}%`;
    $("profCallVol").textContent = Number(prof.totalCallVol || 0).toLocaleString("en-US");
    $("profPutVol").textContent = Number(prof.totalPutVol || 0).toLocaleString("en-US");
    $("profPcRatio").textContent = prof.putCallVolRatio != null ? prof.putCallVolRatio.toFixed(2) : "--";

    const sentBadge = $("profSentimentBadge");
    sentBadge.textContent = prof.sentiment === "偏多" ? "機構資金偏多" : prof.sentiment === "偏空" ? "避險／看跌佔優" : "多空拉鋸中性";
    sentBadge.className =
      prof.sentiment === "偏多" ? "tag tag-bull" : prof.sentiment === "偏空" ? "tag tag-bear" : "tag tag-muted";

    // Score Ring
    const score = Number(prof.burstScore || 50);
    $("profBurstScore").textContent = score;
    const deg = Math.round((score / 100) * 360);
    const ringColor = score >= 75 ? "#34d399" : score >= 55 ? "#38bdf8" : "#f59e0b";
    $("scoreRing").style.background = `conic-gradient(${ringColor} 0deg, ${ringColor} ${deg}deg, rgba(148,163,184,0.16) ${deg}deg)`;
    $("profScoreVerdict").textContent =
      score >= 80 ? "🔥 極強資金共振" : score >= 65 ? "⚡ 活躍值得追蹤" : score >= 50 ? "⚖️ 溫和觀察區間" : "❄️ 動能偏弱";

    renderUnusualBlocks(prof);
    renderSwingSuggestions(prof);
    renderSmallOtmPicks(prof);
  }

  function renderUnusualBlocks(prof) {
    const list = unusualSide === "CALL" ? prof.unusualCalls || [] : prof.unusualPuts || [];
    const wrap = $("unusualBlocksList");
    if (!list.length) {
      wrap.innerHTML = `<div class="empty-state">暫無符合機構大單標準（Vol/OI ≥ 1.5x 且成交額 ≥ $100K）之 ${unusualSide} 異動合約</div>`;
      return;
    }

    wrap.innerHTML = list
      .map((c, idx) => {
        const sideTag = c.side === "CALL" ? "tag-bull" : "tag-bear";
        const suffix = c.side === "CALL" ? "C" : "P";
        return `
          <div class="contract-item">
            <div class="contract-top">
              <span class="contract-title mono">${esc(c.expiry)} ${fmtStrike(c.strike)}${suffix}</span>
              <span class="tag ${sideTag}">Vol/OI ${Number(c.volOiRatio).toFixed(2)}x</span>
            </div>
            <div class="contract-metrics mono">
              <div class="cm-kv">估算金額<strong>${fmtMoney(c.estNotional)}</strong></div>
              <div class="cm-kv">合約單價<strong>$${Number(c.lastPrice).toFixed(2)}</strong></div>
              <div class="cm-kv">成交張數<strong>${Number(c.volume).toLocaleString("en-US")}</strong></div>
              <div class="cm-kv">剩餘天數<strong>${c.dte} DTE</strong></div>
            </div>
            <div class="contract-actions">
              <button class="btn btn-sm btn-sim" data-sim-idx="${idx}">🧮 帶入損益模擬</button>
            </div>
          </div>
        `;
      })
      .join("");

    wrap.querySelectorAll("[data-sim-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const c = list[Number(btn.dataset.simIdx)];
        loadIntoSimulator({
          label: `${prof.ticker} 機構大單 ${c.expiry} ${fmtStrike(c.strike)}${c.side === "CALL" ? "C" : "P"}`,
          strategy: c.side === "CALL" ? "LONG_CALL" : "LONG_PUT",
          spot: prof.close,
          strike: c.strike,
          premium: c.lastPrice,
          dte: c.dte,
          iv: c.ivPct || 45,
        });
      });
    });
  }

  function renderSwingSuggestions(prof) {
    const wrap = $("swingSuggestionsList");
    const items = [];
    if (prof.swingCall) items.push(prof.swingCall);
    if (prof.swingPut) items.push(prof.swingPut);

    if (!items.length) {
      wrap.innerHTML = `<div class="empty-state">21–45 DTE 區間暫無合適微價內波段合約</div>`;
      return;
    }

    wrap.innerHTML = items
      .map((c, idx) => {
        const isCall = c.side === "CALL";
        const suffix = isCall ? "C" : "P";
        return `
          <div class="contract-item">
            <div class="contract-top">
              <span class="contract-title mono">${esc(c.expiry)} ${fmtStrike(c.strike)}${suffix}</span>
              <span class="tag ${isCall ? "tag-bull" : "tag-bear"}">${isCall ? "波段微價內 Call" : "波段微價內 Put"}</span>
            </div>
            <div class="contract-metrics mono">
              <div class="cm-kv">最新報價<strong>$${Number(c.lastPrice).toFixed(2)}</strong></div>
              <div class="cm-kv">單張成本<strong>${fmtMoney(c.lastPrice * 100)}</strong></div>
              <div class="cm-kv">引伸波幅 IV<strong>${c.ivPct != null ? c.ivPct.toFixed(1) + "%" : "N/A"}</strong></div>
              <div class="cm-kv">打和價位<strong>$${Number(c.breakeven).toFixed(2)}</strong></div>
            </div>
            <div class="contract-actions">
              <button class="btn btn-sm btn-sim" data-swing-idx="${idx}">🧮 帶入損益模擬</button>
            </div>
          </div>
        `;
      })
      .join("");

    wrap.querySelectorAll("[data-swing-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const c = items[Number(btn.dataset.swingIdx)];
        loadIntoSimulator({
          label: `${prof.ticker} 波段建議 ${c.expiry} ${fmtStrike(c.strike)}${c.side === "CALL" ? "C" : "P"}`,
          strategy: c.side === "CALL" ? "LONG_CALL" : "LONG_PUT",
          spot: prof.close,
          strike: c.strike,
          premium: c.lastPrice,
          dte: c.dte,
          iv: c.ivPct || 40,
        });
      });
    });
  }

  function renderSmallOtmPicks(prof) {
    const list = smallOtmSide === "CALL" ? prof.smallOtmCalls || [] : prof.smallOtmPuts || [];
    const wrap = $("smallOtmList");
    if (!list.length) {
      wrap.innerHTML = `<div class="empty-state">14–35 天輕微價外（2–8%）暫無單價 ≤ $3.50 之活躍 ${smallOtmSide} 合約</div>`;
      return;
    }

    wrap.innerHTML = list
      .map((c, idx) => {
        const suffix = c.side === "CALL" ? "C" : "P";
        const badge = c.strictBurst
          ? `<span class="tag tag-gold">🔥 嚴格高爆發</span>`
          : `<span class="tag tag-muted">小資可負擔參考</span>`;
        return `
          <div class="contract-item">
            <div class="contract-top">
              <span class="contract-title mono">${esc(c.expiry)} ${fmtStrike(c.strike)}${suffix}</span>
              ${badge}
            </div>
            <div class="contract-metrics mono">
              <div class="cm-kv">單價 / 張<strong>$${Number(c.lastPrice).toFixed(2)} (${fmtMoney(c.contractCost)})</strong></div>
              <div class="cm-kv">成交張數<strong>${Number(c.volume).toLocaleString("en-US")} 張</strong></div>
              <div class="cm-kv">Vol/OI<strong>${Number(c.volOiRatio).toFixed(2)}x</strong></div>
              <div class="cm-kv">估算成交額<strong>${fmtMoney(c.estNotional)}</strong></div>
            </div>
            <div class="contract-actions">
              <button class="btn btn-sm btn-sim" data-otm-idx="${idx}">🧮 帶入損益模擬</button>
            </div>
          </div>
        `;
      })
      .join("");

    wrap.querySelectorAll("[data-otm-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const c = list[Number(btn.dataset.otmIdx)];
        loadIntoSimulator({
          label: `${prof.ticker} 小資OTM ${c.expiry} ${fmtStrike(c.strike)}${c.side === "CALL" ? "C" : "P"}`,
          strategy: c.side === "CALL" ? "LONG_CALL" : "LONG_PUT",
          spot: prof.close,
          strike: c.strike,
          premium: c.lastPrice,
          dte: c.dte,
          iv: c.ivPct || 50,
        });
      });
    });
  }

  // -------------------------------------------------------------------------
  // Tab 2: Daily Radars Leaderboard
  // -------------------------------------------------------------------------
  function setupRadarFilters() {
    $("radarFilterPills").querySelectorAll(".filter-pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        currentBoard = pill.dataset.board;
        $("radarFilterPills").querySelectorAll(".filter-pill").forEach((p) => p.classList.toggle("active", p === pill));
        renderRadarBoard(currentBoard);
      });
    });
  }

  function renderRadarBoard(board) {
    const grid = $("radarCardsGrid");

    if (board === "allTickers") {
      const sorted = Object.values(DATA.tickers)
        .sort((a, b) => (b.burstScore || 0) - (a.burstScore || 0))
        .slice(0, 30);

      if (!sorted.length) {
        grid.innerHTML = `<div class="card empty-state">暫無個股剖析數據</div>`;
        return;
      }

      grid.innerHTML = sorted
        .map((t, i) => {
          const pctCls = t.pctChange >= 0 ? "text-bull" : "text-bear";
          const topCall = (t.unusualCalls && t.unusualCalls[0]) || null;
          const summary = topCall
            ? `⚡ Call 大單：<strong>${esc(topCall.expiry)} ${fmtStrike(topCall.strike)}C</strong>｜Vol/OI ${topCall.volOiRatio}x｜${fmtMoney(topCall.estNotional)}`
            : `📊 資金流：Call ${t.callFlowPct}%（${esc(t.sentiment)}）｜總 Call 量 ${Number(t.totalCallVol).toLocaleString("en-US")}`;
          return `
            <div class="radar-card">
              <div class="rc-top">
                <div>
                  <div><span class="rc-rank">${i + 1}</span><span class="rc-sym mono">${esc(t.ticker)}</span> <span class="mono ${pctCls}">${fmtPct(t.pctChange)}</span></div>
                  <div class="rc-name">${esc(t.name)} · $${Number(t.close).toFixed(2)} · 量比 ${Number(t.volRatio).toFixed(2)}x</div>
                </div>
                <span class="rc-score mono">${t.burstScore} 分</span>
              </div>
              <div class="rc-contract-box mono">${summary}</div>
              <div class="rc-actions">
                <button class="btn btn-sm btn-primary" data-inspect="${esc(t.ticker)}">🔍 深入剖析</button>
                <a href="${esc(t.tvUrl)}" target="_blank" rel="noopener" class="btn btn-sm btn-outline">📈 TradingView</a>
              </div>
            </div>
          `;
        })
        .join("");

      bindRadarCardActions(grid, []);
      return;
    }

    const items = DATA[board] || [];
    if (!items.length) {
      const emptyLabel = {
        radar1: "今日暫無符合【五維量價共振】突破條件之美股。",
        radar2: "今日暫無符合【機構大額異動】條件之美股。",
        radar3: "今日暫無符合【小資金高爆發 OTM Call】嚴格門檻（現價+2~8%、單價≤$3.5、張數≥500、Vol/OI≥2x）之美股。",
        smallOtmPutRadar: "今日暫無符合【小資金高爆發 OTM Put】嚴格門檻（現價-2~8%、單價≤$3.5、張數≥500、Vol/OI≥2x）之美股。",
        putRadar: "今日暫無符合【Put 大單看跌異動】標準之美股。",
      }[board];
      grid.innerHTML = `<div class="card empty-state" style="grid-column:1/-1">${emptyLabel}</div>`;
      return;
    }

    const simConfigs = [];
    grid.innerHTML = items
      .map((item, i) => {
        const pctCls = item.pctChange >= 0 ? "text-bull" : "text-bear";
        let contractHtml = "";
        let simCfg = null;

        if (board === "radar1") {
          const uc = item.unusualCall;
          const sc = item.swingCall;
          contractHtml = `
            <div>${uc ? `⚡ 大單：<b>${esc(uc.expiry)} ${fmtStrike(uc.strike)}C</b>（${Number(uc.vol_oi_ratio).toFixed(2)}x｜${fmtMoney(uc.est_notional)}）` : "⚡ 暫無顯著 Call 大單"}</div>
            <div style="margin-top:4px">${sc ? `🎯 波段：<b>${esc(sc.expiry)} ${fmtStrike(sc.strike)}C</b>（$${Number(sc.last_price).toFixed(2)}）` : "🎯 暫無 21–45D 微價內 Call"}</div>
          `;
          if (sc || uc) {
            const ref = sc || uc;
            simCfg = {
              label: `${item.ticker} 五維共振 ${ref.expiry} ${fmtStrike(ref.strike)}C`,
              strategy: "LONG_CALL",
              spot: item.close,
              strike: ref.strike,
              premium: ref.last_price,
              dte: ref.dte,
              iv: (sc && sc.iv_pct) || 45,
            };
          }
        } else {
          const c = item.contract;
          const isPut = board === "putRadar" || board === "smallOtmPutRadar";
          const suffix = isPut ? "P" : "C";
          const lastP = c.last_price != null ? c.last_price : c.lastPrice;
          const voi = c.vol_oi_ratio != null ? c.vol_oi_ratio : c.volOiRatio;
          const notional = c.est_notional != null ? c.est_notional : c.estNotional;
          const vol = c.volume;
          contractHtml = `
            <div>📜 合約：<b>${esc(c.expiry)} ${fmtStrike(c.strike)}${suffix}</b>（單價 <b>$${Number(lastP).toFixed(2)}</b>）</div>
            <div style="margin-top:4px">🔥 Vol/OI <b>${Number(voi).toFixed(2)}x</b> ｜ 📦 <b>${Number(vol).toLocaleString("en-US")} 張</b> ｜ 💵 <b>${fmtMoney(notional)}</b></div>
          `;
          simCfg = {
            label: `${item.ticker} 異動合約 ${c.expiry} ${fmtStrike(c.strike)}${suffix}`,
            strategy: isPut ? "LONG_PUT" : "LONG_CALL",
            spot: item.close,
            strike: c.strike,
            premium: lastP,
            dte: c.dte,
            iv: c.ivPct || 45,
          };
        }

        simConfigs.push(simCfg);
        return `
          <div class="radar-card">
            <div class="rc-top">
              <div>
                <div><span class="rc-rank">${i + 1}</span><span class="rc-sym mono">${esc(item.ticker)}</span> <span class="mono ${pctCls}">${fmtPct(item.pctChange)}</span></div>
                <div class="rc-name">${esc(item.name)} · 現價 $${Number(item.close).toFixed(2)}</div>
              </div>
              <span class="rc-score mono">${item.burstScore || 78} 分</span>
            </div>
            <div class="rc-contract-box mono">${contractHtml}</div>
            <div class="rc-actions">
              <button class="btn btn-sm btn-primary" data-inspect="${esc(item.ticker)}">🔍 深入剖析</button>
              ${simCfg ? `<button class="btn btn-sm btn-sim" data-board-sim="${i}">🧮 模擬損益</button>` : ""}
              <a href="${esc(item.tvUrl)}" target="_blank" rel="noopener" class="btn btn-sm btn-outline">📈 TradingView</a>
            </div>
          </div>
        `;
      })
      .join("");

    bindRadarCardActions(grid, simConfigs);
  }

  function bindRadarCardActions(grid, simConfigs) {
    grid.querySelectorAll("[data-inspect]").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("tickerSearchInput").value = btn.dataset.inspect;
        selectTicker(btn.dataset.inspect);
        switchTab("analyzer");
        window.scrollTo({ top: 0, behavior: "smooth" });
      });
    });

    grid.querySelectorAll("[data-board-sim]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const cfg = simConfigs[Number(btn.dataset.boardSim)];
        if (cfg) loadIntoSimulator(cfg);
      });
    });
  }

  // -------------------------------------------------------------------------
  // Tab 3: Interactive Black-Scholes Payoff Simulator
  // -------------------------------------------------------------------------
  function setupSimulator() {
    $("simStrategyGroup").querySelectorAll(".strat-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        simStrategy = btn.dataset.strat;
        $("simStrategyGroup").querySelectorAll(".strat-btn").forEach((b) => b.classList.toggle("active", b === btn));
        updateSimulator();
      });
    });

    ["simSpot", "simStrike", "simPremium", "simQty", "simDte", "simIv", "simEvalDay"].forEach((id) => {
      $(id).addEventListener("input", () => {
        if (id === "simDte") {
          const dte = Math.max(1, Number($("simDte").value) || 28);
          const slider = $("simEvalDay");
          slider.max = String(dte);
          if (Number(slider.value) > dte) slider.value = String(Math.floor(dte / 3));
        }
        updateSimulator();
      });
    });

    $("simResetBtn").addEventListener("click", () => {
      loadIntoSimulator({
        label: "預設範例：買入 Call 輕微價外波段模擬",
        strategy: "LONG_CALL",
        spot: 130,
        strike: 135,
        premium: 3.2,
        dte: 28,
        iv: 45,
      }, false);
    });
  }

  function loadIntoSimulator(cfg, jump = true) {
    simStrategy = cfg.strategy || "LONG_CALL";
    $("simStrategyGroup").querySelectorAll(".strat-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.strat === simStrategy);
    });
    $("simSpot").value = Number(cfg.spot || 100).toFixed(2);
    $("simStrike").value = Number(cfg.strike || 105).toFixed(2);
    $("simPremium").value = Number(cfg.premium || 2.5).toFixed(2);
    $("simQty").value = "1";
    const dte = Math.max(1, Math.round(Number(cfg.dte || 28)));
    $("simDte").value = String(dte);
    $("simEvalDay").max = String(dte);
    $("simEvalDay").value = String(Math.max(0, Math.min(dte - 1, Math.round(dte * 0.25))));
    $("simIv").value = String(Math.round(Number(cfg.iv || 45)));
    $("simLoadedLabel").textContent = cfg.label || "自訂合約模擬";

    updateSimulator();
    if (jump) {
      switchTab("simulator");
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  }

  function calcPositionPnL(S, K, prem, qty, isCall, isLong, T_rem, r, sigma) {
    const mult = 100 * qty;
    const bs = bsPriceAndGreeks(isCall, S, K, T_rem, r, sigma);
    const val = bs.price;
    return isLong ? (val - prem) * mult : (prem - val) * mult;
  }

  function updateSimulator() {
    const spot = Math.max(0.01, Number($("simSpot").value) || 100);
    const strike = Math.max(0.01, Number($("simStrike").value) || 105);
    const prem = Math.max(0.01, Number($("simPremium").value) || 2.5);
    const qty = Math.max(1, Math.round(Number($("simQty").value) || 1));
    const dte = Math.max(1, Math.round(Number($("simDte").value) || 28));
    const ivPct = Math.max(5, Number($("simIv").value) || 45);
    const evalDay = Math.max(0, Math.min(dte, Number($("simEvalDay").value) || 0));

    $("simEvalDayLabel").textContent =
      evalDay === 0 ? "今日（T+0 即時）" : evalDay === dte ? `到期日（第 ${dte} 天）` : `距今第 ${evalDay} 天（餘 ${dte - evalDay} DTE）`;

    const isCall = simStrategy.includes("CALL");
    const isLong = simStrategy.startsWith("LONG");
    const r = 0.042;
    const sigma = ivPct / 100.0;
    const T_now = dte / 365.0;
    const T_eval = Math.max(0, (dte - evalDay) / 365.0);
    const mult = 100 * qty;

    // Greeks at current spot & DTE
    const g = bsPriceAndGreeks(isCall, spot, strike, T_now, r, sigma);
    const sign = isLong ? 1 : -1;
    $("gDelta").textContent = (g.delta * sign).toFixed(3);
    $("gGamma").textContent = (g.gamma * sign).toFixed(4);
    $("gTheta").textContent = fmtSignedMoney(g.theta * sign * 100, 1);
    $("gVega").textContent = fmtSignedMoney(g.vega * sign * 100, 1);

    // Key KPIs
    const totalPrem = prem * mult;
    const breakeven = isCall ? strike + prem : Math.max(0, strike - prem);
    const beMovePct = ((breakeven / spot) - 1) * 100;

    if (isLong) {
      $("simCostVal").textContent = fmtMoney(totalPrem, 0);
      $("simCostSub").textContent = `${qty} 張 × $${prem.toFixed(2)} × 100`;
      $("simMaxLossVal").textContent = fmtSignedMoney(-totalPrem, 0);
      $("simMaxLossSub").textContent = "最大虧損鎖定於權利金";
    } else {
      const marginRef = isCall ? spot * 0.2 * mult + totalPrem : strike * mult;
      $("simCostVal").textContent = fmtMoney(totalPrem, 0);
      $("simCostSub").textContent = `最大可收權利金（保證金參考 ~${fmtMoney(marginRef, 0)}）`;
      $("simMaxLossVal").textContent = isCall ? "理論無限" : fmtSignedMoney(-(strike - prem) * mult, 0);
      $("simMaxLossSub").textContent = isCall ? "裸賣 Call 風險極高" : "若正股歸零最大虧損";
    }

    $("simBeVal").textContent = `$${breakeven.toFixed(2)}`;
    $("simBeSub").textContent = `距現價 ${fmtPct(beMovePct)}`;

    // Favorable +10% (or -10% for long put) target
    const favMove = isCall === isLong ? 0.10 : -0.10;
    const targetPrice = spot * (1 + favMove);
    const targetExpPnL = calcPositionPnL(targetPrice, strike, prem, qty, isCall, isLong, 0, r, sigma);
    const targetRoi = totalPrem > 0 ? (targetExpPnL / totalPrem) * 100 : 0;
    const targetTitleEl = $("simTargetVal").parentElement.querySelector(".kpi-title");
    targetTitleEl.textContent = `正股順向 ${favMove > 0 ? "+10%" : "-10%"} 到期損益`;
    $("simTargetVal").textContent = fmtSignedMoney(targetExpPnL, 0);
    $("simTargetVal").className = `kpi-num mono ${targetExpPnL >= 0 ? "text-bull" : "text-bear"}`;
    $("simTargetSub").textContent = `目標 $${targetPrice.toFixed(2)} · ROI ${fmtPct(targetRoi)}`;

    // Render SVG Chart & Scenario Table
    renderPayoffChart({ spot, strike, prem, qty, isCall, isLong, T_eval, r, sigma, breakeven, totalPrem });
    renderScenarioTable({ spot, strike, prem, qty, isCall, isLong, T_eval, r, sigma, totalPrem });
  }

  function renderPayoffChart(p) {
    const svg = $("payoffSvg");
    const W = 760;
    const H = 320;
    const pad = { top: 24, right: 24, bottom: 38, left: 68 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    const minS = Math.max(0.5, Math.min(p.spot, p.strike) * 0.76);
    const maxS = Math.max(p.spot, p.strike) * 1.24;
    const steps = 80;

    const pts = [];
    let minY = Infinity;
    let maxY = -Infinity;
    for (let i = 0; i <= steps; i++) {
      const s = minS + ((maxS - minS) * i) / steps;
      const expPnl = calcPositionPnL(s, p.strike, p.prem, p.qty, p.isCall, p.isLong, 0, p.r, p.sigma);
      const midPnl = calcPositionPnL(s, p.strike, p.prem, p.qty, p.isCall, p.isLong, p.T_eval, p.r, p.sigma);
      pts.push({ s, expPnl, midPnl });
      minY = Math.min(minY, expPnl, midPnl);
      maxY = Math.max(maxY, expPnl, midPnl);
    }

    minY = Math.min(minY, -p.totalPrem * 0.5);
    maxY = Math.max(maxY, p.totalPrem * 0.8);
    const spanY = Math.max(10, maxY - minY);
    minY -= spanY * 0.1;
    maxY += spanY * 0.12;

    const xOf = (s) => pad.left + ((s - minS) / (maxS - minS)) * plotW;
    const yOf = (y) => pad.top + ((maxY - y) / (maxY - minY)) * plotH;
    const zeroY = yOf(0);

    const expPath = pts.map((pt, i) => `${i === 0 ? "M" : "L"}${xOf(pt.s).toFixed(1)},${yOf(pt.expPnl).toFixed(1)}`).join(" ");
    const midPath = pts.map((pt, i) => `${i === 0 ? "M" : "L"}${xOf(pt.s).toFixed(1)},${yOf(pt.midPnl).toFixed(1)}`).join(" ");

    // Shaded profit / loss area under expiry line
    const areaBase = `${expPath} L${xOf(maxS).toFixed(1)},${zeroY.toFixed(1)} L${xOf(minS).toFixed(1)},${zeroY.toFixed(1)} Z`;

    // Y grid ticks
    const yTicks = 5;
    let gridHtml = "";
    for (let i = 0; i <= yTicks; i++) {
      const val = minY + ((maxY - minY) * i) / yTicks;
      const y = yOf(val);
      gridHtml += `
        <line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="rgba(148,163,184,0.1)" stroke-width="1" />
        <text x="${pad.left - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="#94a3b8" font-size="11" font-family="JetBrains Mono">${fmtSignedMoney(val, 0)}</text>
      `;
    }

    // X ticks
    const xTicks = 5;
    for (let i = 0; i <= xTicks; i++) {
      const val = minS + ((maxS - minS) * i) / xTicks;
      const x = xOf(val);
      gridHtml += `
        <text x="${x.toFixed(1)}" y="${H - 12}" text-anchor="middle" fill="#94a3b8" font-size="11" font-family="JetBrains Mono">$${val.toFixed(1)}</text>
      `;
    }

    const spotX = xOf(p.spot);
    const beInBounds = p.breakeven >= minS && p.breakeven <= maxS;
    const beX = xOf(p.breakeven);

    svg.innerHTML = `
      <defs>
        <clipPath id="clipAboveZero">
          <rect x="${pad.left}" y="${pad.top}" width="${plotW}" height="${Math.max(0, zeroY - pad.top).toFixed(1)}" />
        </clipPath>
        <clipPath id="clipBelowZero">
          <rect x="${pad.left}" y="${zeroY.toFixed(1)}" width="${plotW}" height="${Math.max(0, H - pad.bottom - zeroY).toFixed(1)}" />
        </clipPath>
      </defs>

      ${gridHtml}

      <!-- Zero PnL Axis -->
      <line x1="${pad.left}" y1="${zeroY.toFixed(1)}" x2="${W - pad.right}" y2="${zeroY.toFixed(1)}" stroke="rgba(241,245,249,0.4)" stroke-width="1.2" />

      <!-- Profit & Loss Fills -->
      <path d="${areaBase}" fill="rgba(16,185,129,0.22)" clip-path="url(#clipAboveZero)" />
      <path d="${areaBase}" fill="rgba(244,63,94,0.20)" clip-path="url(#clipBelowZero)" />

      <!-- Spot Vertical Line -->
      <line x1="${spotX.toFixed(1)}" y1="${pad.top}" x2="${spotX.toFixed(1)}" y2="${H - pad.bottom}" stroke="rgba(56,189,248,0.45)" stroke-dasharray="4 4" stroke-width="1.2" />
      <text x="${spotX.toFixed(1)}" y="${pad.top - 7}" text-anchor="middle" fill="#38bdf8" font-size="10" font-family="JetBrains Mono">現價 $${p.spot.toFixed(1)}</text>

      <!-- Breakeven Marker -->
      ${
        beInBounds
          ? `<circle cx="${beX.toFixed(1)}" cy="${zeroY.toFixed(1)}" r="5" fill="#fbbf24" stroke="#060a13" stroke-width="2" />
             <text x="${beX.toFixed(1)}" y="${(zeroY - 10).toFixed(1)}" text-anchor="middle" fill="#fbbf24" font-size="10" font-family="JetBrains Mono">打和 $${p.breakeven.toFixed(2)}</text>`
          : ""
      }

      <!-- Mid-term Theoretical Curve -->
      <path d="${midPath}" fill="none" stroke="#38bdf8" stroke-width="2" stroke-dasharray="6 4" />

      <!-- Expiry Payoff Curve -->
      <path d="${expPath}" fill="none" stroke="#34d399" stroke-width="2.6" />

      <!-- Hover Crosshair Elements -->
      <line id="crosshairLine" x1="0" y1="${pad.top}" x2="0" y2="${H - pad.bottom}" stroke="rgba(255,255,255,0.45)" stroke-width="1" visibility="hidden" />
      <circle id="crosshairDotExp" cx="0" cy="0" r="5" fill="#34d399" stroke="#fff" stroke-width="1.5" visibility="hidden" />
      <circle id="crosshairDotMid" cx="0" cy="0" r="4" fill="#38bdf8" stroke="#fff" stroke-width="1.5" visibility="hidden" />
      <rect id="chartHitArea" x="${pad.left}" y="${pad.top}" width="${plotW}" height="${plotH}" fill="transparent" style="cursor:crosshair" />
    `;

    // Interactive Hover / Touch Tooltip
    const wrap = $("payoffChartWrap");
    const tooltip = $("chartTooltip");
    const hit = $("chartHitArea");
    const cLine = $("crosshairLine");
    const dotExp = $("crosshairDotExp");
    const dotMid = $("crosshairDotMid");

    const showAtClientX = (clientX) => {
      const rect = svg.getBoundingClientRect();
      const relX = ((clientX - rect.left) / rect.width) * W;
      const clampedX = Math.max(pad.left, Math.min(W - pad.right, relX));
      const priceAtX = minS + ((clampedX - pad.left) / plotW) * (maxS - minS);
      const movePct = ((priceAtX / p.spot) - 1) * 100;
      const expPnl = calcPositionPnL(priceAtX, p.strike, p.prem, p.qty, p.isCall, p.isLong, 0, p.r, p.sigma);
      const midPnl = calcPositionPnL(priceAtX, p.strike, p.prem, p.qty, p.isCall, p.isLong, p.T_eval, p.r, p.sigma);
      const expRoi = p.totalPrem > 0 ? (expPnl / p.totalPrem) * 100 : 0;

      cLine.setAttribute("x1", clampedX.toFixed(1));
      cLine.setAttribute("x2", clampedX.toFixed(1));
      cLine.setAttribute("visibility", "visible");

      dotExp.setAttribute("cx", clampedX.toFixed(1));
      dotExp.setAttribute("cy", yOf(expPnl).toFixed(1));
      dotExp.setAttribute("visibility", "visible");

      dotMid.setAttribute("cx", clampedX.toFixed(1));
      dotMid.setAttribute("cy", yOf(midPnl).toFixed(1));
      dotMid.setAttribute("visibility", "visible");

      tooltip.innerHTML = `
        <div class="mono" style="font-weight:700;margin-bottom:4px">股價 $${priceAtX.toFixed(2)} (${fmtPct(movePct)})</div>
        <div class="mono ${expPnl >= 0 ? "text-bull" : "text-bear"}">到期損益：<b>${fmtSignedMoney(expPnl, 0)}</b> (${fmtPct(expRoi)})</div>
        <div class="mono text-cyan">中途理論：<b>${fmtSignedMoney(midPnl, 0)}</b></div>
      `;
      tooltip.classList.remove("hidden");

      const wrapRect = wrap.getBoundingClientRect();
      const px = clientX - wrapRect.left;
      const leftPos = px > wrapRect.width * 0.62 ? px - 205 : px + 14;
      tooltip.style.left = `${Math.max(8, leftPos)}px`;
      tooltip.style.top = "14px";
    };

    const hideTip = () => {
      cLine.setAttribute("visibility", "hidden");
      dotExp.setAttribute("visibility", "hidden");
      dotMid.setAttribute("visibility", "hidden");
      tooltip.classList.add("hidden");
    };

    hit.addEventListener("mousemove", (e) => showAtClientX(e.clientX));
    hit.addEventListener("mouseleave", hideTip);
    hit.addEventListener("touchmove", (e) => {
      if (e.touches && e.touches[0]) {
        showAtClientX(e.touches[0].clientX);
      }
    }, { passive: true });
    hit.addEventListener("touchend", hideTip);
  }

  function renderScenarioTable(p) {
    const moves = [-15, -10, -5, 0, 5, 10, 15, 20];
    $("scenarioTableBody").innerHTML = moves
      .map((m) => {
        const s = p.spot * (1 + m / 100);
        const midPnl = calcPositionPnL(s, p.strike, p.prem, p.qty, p.isCall, p.isLong, p.T_eval, p.r, p.sigma);
        const expPnl = calcPositionPnL(s, p.strike, p.prem, p.qty, p.isCall, p.isLong, 0, p.r, p.sigma);
        const roi = p.totalPrem > 0 ? (expPnl / p.totalPrem) * 100 : 0;
        const midCls = midPnl >= 0 ? "text-bull" : "text-bear";
        const expCls = expPnl >= 0 ? "text-bull" : "text-bear";
        return `
          <tr class="${m === 0 ? "row-spot" : ""}">
            <td>${m === 0 ? "0% (現價)" : `${m > 0 ? "+" : ""}${m}%`}</td>
            <td>$${s.toFixed(2)}</td>
            <td class="${midCls}">${fmtSignedMoney(midPnl, 0)}</td>
            <td class="${expCls}"><strong>${fmtSignedMoney(expPnl, 0)}</strong></td>
            <td class="${expCls}">${fmtPct(roi)}</td>
          </tr>
        `;
      })
      .join("");
  }

  // -------------------------------------------------------------------------
  // Mobile One-Click Cloud Refresh (GitHub Actions workflow_dispatch API)
  // -------------------------------------------------------------------------
  function getSavedRepo() {
    try {
      return (localStorage.getItem(STORAGE_REPO_KEY) || DEFAULT_REPO).trim() || DEFAULT_REPO;
    } catch (_e) {
      return DEFAULT_REPO;
    }
  }

  function getSavedToken() {
    try {
      return (localStorage.getItem(STORAGE_TOKEN_KEY) || "").trim();
    } catch (_e) {
      return "";
    }
  }

  function openTokenModal(errorMsg = "") {
    $("ghRepoInput").value = getSavedRepo();
    $("ghTokenInput").value = getSavedToken();
    const fb = $("modalFeedback");
    if (errorMsg) {
      fb.textContent = errorMsg;
      fb.classList.remove("hidden");
    } else {
      fb.classList.add("hidden");
    }
    $("tokenModal").classList.remove("hidden");
  }

  function closeTokenModal() {
    $("tokenModal").classList.add("hidden");
  }

  function saveTokenFromModal() {
    const repo = $("ghRepoInput").value.trim().replace(/^https?:\/\/github\.com\//i, "").replace(/\/+$/, "");
    const token = $("ghTokenInput").value.trim();
    const fb = $("modalFeedback");

    if (!repo || !repo.includes("/")) {
      fb.textContent = "倉庫格式不正確，請填寫如：帳號/AutoStockScreener";
      fb.classList.remove("hidden");
      return false;
    }
    if (!token) {
      fb.textContent = "請先貼上 GitHub Fine-grained Token。";
      fb.classList.remove("hidden");
      return false;
    }
    try {
      localStorage.setItem(STORAGE_REPO_KEY, repo);
      localStorage.setItem(STORAGE_TOKEN_KEY, token);
    } catch (err) {
      fb.textContent = "無法儲存至瀏覽器（可能處於無痕限制模式）。";
      fb.classList.remove("hidden");
      return false;
    }
    fb.classList.add("hidden");
    closeTokenModal();
    return true;
  }

  function setBannerState(mode, title, sub, progressPct, logUrl = "") {
    const banner = $("refreshBanner");
    const spinner = $("rbSpinner");
    banner.classList.remove("hidden");
    $("rbTitle").textContent = title;
    $("rbSub").textContent = sub;
    $("rbProgressBar").style.width = `${Math.max(4, Math.min(100, progressPct))}%`;

    spinner.classList.remove("done", "err");
    if (mode === "done") spinner.classList.add("done");
    if (mode === "err") spinner.classList.add("err");

    const link = $("rbLogLink");
    if (logUrl) {
      link.href = logUrl;
      link.classList.remove("hidden");
    } else {
      link.classList.add("hidden");
    }
  }

  function stopRefreshTimers() {
    if (refreshTimerInterval) {
      clearInterval(refreshTimerInterval);
      refreshTimerInterval = null;
    }
    if (refreshPollTimeout) {
      clearTimeout(refreshPollTimeout);
      refreshPollTimeout = null;
    }
    refreshInFlight = false;
    const btn = $("cloudRefreshBtn");
    btn.disabled = false;
    btn.textContent = "🔄 刷新數據";
  }

  function setupCloudRefresh() {
    $("cloudRefreshBtn").addEventListener("click", () => {
      if (refreshInFlight) {
        $("refreshBanner").classList.remove("hidden");
        return;
      }
      if (!getSavedToken()) {
        openTokenModal();
      } else {
        triggerCloudRefresh();
      }
    });

    $("tokenSettingsBtn").addEventListener("click", () => openTokenModal());
    $("modalCloseBtn").addEventListener("click", closeTokenModal);
    $("rbCloseBtn").addEventListener("click", () => $("refreshBanner").classList.add("hidden"));

    $("tokenModal").addEventListener("click", (e) => {
      if (e.target === $("tokenModal")) closeTokenModal();
    });

    $("modalClearBtn").addEventListener("click", () => {
      try {
        localStorage.removeItem(STORAGE_TOKEN_KEY);
      } catch (_e) {}
      $("ghTokenInput").value = "";
      const fb = $("modalFeedback");
      fb.textContent = "已從本機瀏覽器清除 Token。";
      fb.classList.remove("hidden");
    });

    $("modalSaveOnlyBtn").addEventListener("click", () => {
      saveTokenFromModal();
    });

    $("modalSaveAndRunBtn").addEventListener("click", () => {
      if (saveTokenFromModal()) {
        triggerCloudRefresh();
      }
    });
  }

  async function triggerCloudRefresh() {
    const token = getSavedToken();
    const repo = getSavedRepo();
    if (!token) {
      openTokenModal();
      return;
    }

    refreshInFlight = true;
    const btn = $("cloudRefreshBtn");
    btn.disabled = true;
    btn.textContent = "⏳ 掃描中...";

    const startedAt = Date.now();
    const prevGeneratedAt = (DATA && DATA.meta && DATA.meta.generatedAtHKT) || "";
    const headers = {
      Authorization: `Bearer ${token}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
    };

    const updateElapsed = () => {
      const sec = Math.floor((Date.now() - startedAt) / 1000);
      const mm = String(Math.floor(sec / 60)).padStart(2, "0");
      const ss = String(sec % 60).padStart(2, "0");
      $("rbTimer").textContent = `${mm}:${ss}`;
    };
    updateElapsed();
    refreshTimerInterval = setInterval(updateElapsed, 1000);

    setBannerState("loading", "正在通知 GitHub 雲端啟動美股期權掃描...", `目標倉庫：${repo}（--market US）`, 12);

    try {
      const dispatchResp = await fetch(
        `https://api.github.com/repos/${repo}/actions/workflows/${WORKFLOW_FILE}/dispatches`,
        {
          method: "POST",
          headers: { ...headers, "Content-Type": "application/json" },
          body: JSON.stringify({ ref: "main", inputs: { market: "US" } }),
        }
      );

      if (!dispatchResp.ok) {
        stopRefreshTimers();
        if (dispatchResp.status === 401) {
          openTokenModal("Token 無效或已過期（401），請重新貼上有效 Token。");
          setBannerState("err", "驗證失敗（401）", "請檢查 GitHub Token 是否有效", 100);
        } else if (dispatchResp.status === 403) {
          openTokenModal("Token 權限不足（403），請確認已開啟 Actions: Read and write。");
          setBannerState("err", "權限不足（403）", "請確認 Token 已開啟 Actions: Read and write 權限", 100);
        } else if (dispatchResp.status === 404) {
          openTokenModal(`找不到倉庫或 ${WORKFLOW_FILE}（404），請檢查倉庫名稱與 main 分支。`);
          setBannerState("err", "找不到排程檔（404）", `請確認 ${repo} 已上傳 .github/workflows/${WORKFLOW_FILE}`, 100);
        } else {
          setBannerState("err", `觸發失敗（HTTP ${dispatchResp.status}）`, "請稍後再試或檢查 GitHub Actions 狀態", 100);
        }
        return;
      }

      setBannerState(
        "loading",
        "已成功觸發雲端美股掃描！正在等待伺服器啟動...",
        "通常需 1.5–2.5 分鐘抓取 518 隻美股＋完整 Call/Put 期權鏈",
        24,
        `https://github.com/${repo}/actions`
      );

      let trackedRunId = null;
      const pollWorkflow = async () => {
        if (!refreshInFlight) return;
        const elapsedSec = (Date.now() - startedAt) / 1000;
        if (elapsedSec > 420) {
          stopRefreshTimers();
          setBannerState("err", "輪詢逾時", "雲端任務可能仍在背景運行，請稍後直接重新整理網頁", 100, `https://github.com/${repo}/actions`);
          return;
        }

        try {
          const runsResp = await fetch(
            `https://api.github.com/repos/${repo}/actions/workflows/${WORKFLOW_FILE}/runs?event=workflow_dispatch&per_page=5&ts=${Date.now()}`,
            { headers }
          );
          if (runsResp.ok) {
            const runsData = await runsResp.json();
            const runs = runsData.workflow_runs || [];
            let run = trackedRunId
              ? runs.find((r) => r.id === trackedRunId)
              : runs.find((r) => new Date(r.created_at).getTime() >= startedAt - 20000);

            if (run) {
              trackedRunId = run.id;
              const runUrl = run.html_url || `https://github.com/${repo}/actions`;

              if (run.status === "queued" || run.status === "waiting") {
                setBannerState("loading", "GitHub 雲端伺服器排隊中...", `Run #${run.run_number} 已排入佇列`, 34, runUrl);
              } else if (run.status === "in_progress") {
                const prog = Math.min(82, 42 + Math.round((elapsedSec / 140) * 40));
                setBannerState(
                  "loading",
                  "⚡ 雲端正在掃描 518 隻美股與 Call/Put 期權鏈...",
                  `Run #${run.run_number} 執行中（完成後將自動推送最新數據至本頁）`,
                  prog,
                  runUrl
                );
              } else if (run.status === "completed") {
                if (run.conclusion === "success") {
                  setBannerState(
                    "loading",
                    "🚀 掃描完成！正在等待 GitHub Pages 同步最新期權數據...",
                    "約需 20–50 秒生效，同步後畫面將自動刷新",
                    90,
                    runUrl
                  );
                  pollFreshJson(prevGeneratedAt, runUrl, 0);
                  return;
                } else {
                  stopRefreshTimers();
                  setBannerState(
                    "err",
                    `雲端任務結束（狀態：${run.conclusion || "failed"}）`,
                    "請點擊右側「查看日誌」了解詳情",
                    100,
                    runUrl
                  );
                  return;
                }
              }
            }
          }
        } catch (err) {
          console.warn("Polling GitHub Actions error:", err);
        }

        refreshPollTimeout = setTimeout(pollWorkflow, 6000);
      };

      const pollFreshJson = async (oldGenAt, runUrl, attempt) => {
        if (!refreshInFlight) return;
        if (!window.location.protocol.startsWith("http")) {
          stopRefreshTimers();
          setBannerState(
            "done",
            "✅ 雲端掃描與發布已完成！",
            "你目前係以本機檔案開啟，請前往 GitHub Pages 網址睇最新雲端數據",
            100,
            runUrl
          );
          return;
        }

        try {
          const resp = await fetch(`data/us_options_data.json?ts=${Date.now()}`, { cache: "no-store" });
          if (resp.ok) {
            const fresh = await resp.json();
            const newGenAt = (fresh && fresh.meta && fresh.meta.generatedAtHKT) || "";
            if ((newGenAt && newGenAt !== oldGenAt) || attempt >= 14) {
              DATA = fresh;
              initUI();
              stopRefreshTimers();
              setBannerState(
                "done",
                `✅ 期權戰情數據已更新！（${newGenAt || "最新"}）`,
                `已即時載入 ${(fresh.meta && fresh.meta.analyzedTickerCount) || Object.keys(fresh.tickers || {}).length} 隻美股最新 Call/Put 剖析`,
                100,
                runUrl
              );
              return;
            }
          }
        } catch (err) {
          console.warn("Polling fresh JSON error:", err);
        }

        refreshPollTimeout = setTimeout(() => pollFreshJson(oldGenAt, runUrl, attempt + 1), 5000);
      };

      refreshPollTimeout = setTimeout(pollWorkflow, 5000);
    } catch (err) {
      stopRefreshTimers();
      setBannerState("err", "網路連線失敗", "請確認網路連線正常後再試一次", 100);
    }
  }

  // Boot
  window.addEventListener("DOMContentLoaded", loadDashboardData);
})();
