/**
 * Quant War Room v2 — 港美股五維共振 ＋ 美股期權防雷、垂直價差與回測戰情室
 * 純前端零框架，支援 GitHub Pages 免費託管與本機 file:// 雙擊開啟。
 */

(function () {
  "use strict";

  // -------------------------------------------------------------------------
  // State
  // -------------------------------------------------------------------------
  let DATA = null;
  let HK_DATA = null;
  let uiBound = false;
  let currentTicker = null;
  let unusualSide = "CALL";
  let smallOtmSide = "CALL";
  let currentBoard = "radar2";
  let currentHkMode = "long";
  let currentHistMarket = "ALL";
  let simStrategy = "LONG_CALL";

  const HOT_PRIORITY = ["NVDA", "TSLA", "AAPL", "META", "AMD", "MU", "AVGO", "PLTR", "SPY", "QQQ", "GS", "MSFT"];

  // -------------------------------------------------------------------------
  // Formatting Helpers
  // -------------------------------------------------------------------------
  const $ = (id) => document.getElementById(id);

  function fmtStrike(v, prefix = "$") {
    const n = Number(v);
    if (!Number.isFinite(n)) return "--";
    return Math.abs(n - Math.round(n)) < 1e-6 ? `${prefix}${Math.round(n)}` : `${prefix}${Number(n.toFixed(2))}`;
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

  function fmtPct(v, decimals = 2) {
    const n = Number(v);
    if (!Number.isFinite(n)) return "--";
    return `${n >= 0 ? "+" : ""}${n.toFixed(decimals)}%`;
  }

  function fmtHkTurnover(v) {
    const n = Number(v);
    if (v == null || !Number.isFinite(n) || n < 0) return "--";
    if (n >= 100_000_000) return `HK$${(n / 100_000_000).toFixed(2)}億`;
    if (n >= 10_000) return `HK$${Math.round(n / 10_000).toLocaleString("en-US")}萬`;
    return `HK$${Math.round(n).toLocaleString("en-US")}`;
  }

  function calcStopLossDistPct(close, stopLoss) {
    const c = Number(close);
    const sl = Number(stopLoss);
    if (stopLoss == null || !Number.isFinite(c) || c <= 0 || !Number.isFinite(sl)) return null;
    return ((c - sl) / c) * 100;
  }

  function buildHkTvSymbol(stock) {
    const raw = String(stock?.displayCode || stock?.ticker || "")
      .replace(/\.HK$/i, "")
      .replace(/^HKEX:/i, "")
      .trim();
    if (!raw) return "";
    return normalizeTradingViewSymbol(`HKEX:${raw}`);
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function isSpreadStrategy(strat) {
    return strat === "BULL_CALL_SPREAD" || strat === "BEAR_PUT_SPREAD";
  }

  // -------------------------------------------------------------------------
  // Black-Scholes Pricing, Greeks, Expected Move & PoP (Pure JS)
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
    const vega = (S * pdfD1 * sqrtT) / 100.0;
    const theta = thetaAnnual / 365.0;
    return { price, delta, gamma, theta, vega };
  }

  /** Risk-neutral probability that S_T > targetPrice under Black-Scholes log-normal model. */
  function probAbove(S, targetPrice, T, r, sigma) {
    if (targetPrice <= 0) return 1.0;
    if (T <= 1e-6 || sigma <= 1e-6 || S <= 0) return S > targetPrice ? 1.0 : 0.0;
    const d2 = (Math.log(S / targetPrice) + (r - 0.5 * sigma * sigma) * T) / (sigma * Math.sqrt(T));
    return normCdf(d2);
  }

  function calcExpectedMove(spot, sigma, T) {
    const move = spot * sigma * Math.sqrt(Math.max(0, T));
    return {
      move,
      low: Math.max(0.01, spot - move),
      high: spot + move,
      pct: spot > 0 ? (move / spot) * 100 : 0,
    };
  }

  function calcStrategyPnL(S, p, T_rem) {
    const mult = 100 * p.qty;
    if (p.strategy === "BULL_CALL_SPREAD") {
      const longLeg = bsPriceAndGreeks(true, S, p.strike, T_rem, p.r, p.sigma).price;
      const shortLeg = bsPriceAndGreeks(true, S, p.strike2, T_rem, p.r, p.sigma).price;
      const netDebit = p.prem - p.prem2;
      return ((longLeg - shortLeg) - netDebit) * mult;
    }
    if (p.strategy === "BEAR_PUT_SPREAD") {
      const longLeg = bsPriceAndGreeks(false, S, p.strike, T_rem, p.r, p.sigma).price;
      const shortLeg = bsPriceAndGreeks(false, S, p.strike2, T_rem, p.r, p.sigma).price;
      const netDebit = p.prem - p.prem2;
      return ((longLeg - shortLeg) - netDebit) * mult;
    }
    const isCall = p.strategy.includes("CALL");
    const isLong = p.strategy.startsWith("LONG");
    const val = bsPriceAndGreeks(isCall, S, p.strike, T_rem, p.r, p.sigma).price;
    return isLong ? (val - p.prem) * mult : (p.prem - val) * mult;
  }

  function calcStrategyGreeks(p, T_now) {
    if (p.strategy === "BULL_CALL_SPREAD") {
      const g1 = bsPriceAndGreeks(true, p.spot, p.strike, T_now, p.r, p.sigma);
      const g2 = bsPriceAndGreeks(true, p.spot, p.strike2, T_now, p.r, p.sigma);
      return {
        delta: (g1.delta - g2.delta) * p.qty,
        gamma: (g1.gamma - g2.gamma) * p.qty,
        theta: (g1.theta - g2.theta) * p.qty,
        vega: (g1.vega - g2.vega) * p.qty,
      };
    }
    if (p.strategy === "BEAR_PUT_SPREAD") {
      const g1 = bsPriceAndGreeks(false, p.spot, p.strike, T_now, p.r, p.sigma);
      const g2 = bsPriceAndGreeks(false, p.spot, p.strike2, T_now, p.r, p.sigma);
      return {
        delta: (g1.delta - g2.delta) * p.qty,
        gamma: (g1.gamma - g2.gamma) * p.qty,
        theta: (g1.theta - g2.theta) * p.qty,
        vega: (g1.vega - g2.vega) * p.qty,
      };
    }
    const isCall = p.strategy.includes("CALL");
    const sign = p.strategy.startsWith("LONG") ? 1 : -1;
    const g = bsPriceAndGreeks(isCall, p.spot, p.strike, T_now, p.r, p.sigma);
    return {
      delta: g.delta * sign * p.qty,
      gamma: g.gamma * sign * p.qty,
      theta: g.theta * sign * p.qty,
      vega: g.vega * sign * p.qty,
    };
  }

  // Expose pure pricing, TradingView & HK helpers for local unit tests
  window.__WAR_ROOM_TEST__ = {
    bsPriceAndGreeks,
    probAbove,
    calcExpectedMove,
    calcStrategyPnL,
    calcStrategyGreeks,
    normalizeTradingViewSymbol,
    extractTradingViewSymbol,
    buildTradingViewWebUrl,
    copyTextToClipboard,
    openTradingViewWithCopy,
    fmtHkTurnover,
    calcStopLossDistPct,
    buildHkTvSymbol,
    renderHkTab,
    setHkDataForTest: (d) => {
      HK_DATA = d;
    },
    setHkModeForTest: (mode) => {
      currentHkMode = mode === "bear" ? "bear" : "long";
    },
  };

  function showToast(msg, duration = 3400) {
    const el = $("warRoomToast");
    if (!el) return;
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(el._timer);
    el._timer = setTimeout(() => el.classList.remove("show"), duration);
  }

  // -------------------------------------------------------------------------
  // TradingView App Launcher (Clipboard + iOS Fallback + Toast + 1s Web Fallback)
  // -------------------------------------------------------------------------
  let activeTvCleanup = null;

  function normalizeTradingViewSymbol(raw) {
    const s = String(raw || "").trim().toUpperCase();
    if (!s) return "";
    const hkMatch = s.match(/^(?:HKEX:)?0*(\d{1,5})\.HK$|^HKEX:0*(\d{1,5})$/);
    if (hkMatch) {
      const digits = hkMatch[1] || hkMatch[2];
      return `HKEX:${digits}`;
    }
    return s;
  }

  function buildTradingViewWebUrl(rawTicker) {
    const sym = normalizeTradingViewSymbol(rawTicker);
    if (!sym) return "https://www.tradingview.com/chart/";
    return `https://www.tradingview.com/chart/?symbol=${encodeURIComponent(sym)}`;
  }

  function extractTradingViewSymbol(webUrl, fallbackTicker = "") {
    if (webUrl) {
      try {
        if (typeof URL === "function") {
          const base =
            typeof window !== "undefined" && window.location && window.location.origin && window.location.origin !== "null"
              ? window.location.origin
              : "https://www.tradingview.com";
          const parsed = new URL(webUrl, base);
          const sym = parsed.searchParams.get("symbol");
          if (sym && sym.trim()) return normalizeTradingViewSymbol(sym);
        }
      } catch (_) {
        // Fall through to query regex fallback
      }
      const m = String(webUrl).match(/[?&]symbol=([^&#]+)/i);
      if (m && m[1]) {
        try {
          return normalizeTradingViewSymbol(decodeURIComponent(m[1]));
        } catch (_) {
          return normalizeTradingViewSymbol(m[1]);
        }
      }
    }
    return normalizeTradingViewSymbol(fallbackTicker);
  }

  function isIOSDevice() {
    const ua = (typeof navigator !== "undefined" && navigator.userAgent) || "";
    const platform = (typeof navigator !== "undefined" && navigator.platform) || "";
    const maxTouch = (typeof navigator !== "undefined" && navigator.maxTouchPoints) || 0;
    return /iP(ad|hone|od)/i.test(ua) || (platform === "MacIntel" && maxTouch > 1);
  }

  function fallbackCopyText(text) {
    if (typeof document === "undefined") return false;
    let ta = null;
    try {
      ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.top = "0";
      ta.style.left = "0";
      ta.style.width = "1px";
      ta.style.height = "1px";
      ta.style.padding = "0";
      ta.style.border = "none";
      ta.style.outline = "none";
      ta.style.boxShadow = "none";
      ta.style.background = "transparent";
      ta.style.opacity = "0";
      ta.style.fontSize = "16px"; // prevent iOS Safari auto-zoom
      document.body.appendChild(ta);

      const isIOS = isIOSDevice();

      if (isIOS) {
        ta.contentEditable = "true";
        ta.readOnly = false;
        const range = document.createRange();
        range.selectNodeContents(ta);
        const sel = window.getSelection();
        if (sel) {
          sel.removeAllRanges();
          sel.addRange(range);
        }
        ta.setSelectionRange(0, text.length);
      } else {
        ta.focus({ preventScroll: true });
        ta.select();
      }

      return Boolean(document.execCommand && document.execCommand("copy"));
    } catch (_) {
      return false;
    } finally {
      if (ta && ta.parentNode) ta.parentNode.removeChild(ta);
    }
  }

  async function copyTextToClipboard(text) {
    if (!text) return false;
    if (
      typeof navigator !== "undefined" &&
      navigator.clipboard &&
      typeof navigator.clipboard.writeText === "function" &&
      typeof window !== "undefined" &&
      window.isSecureContext
    ) {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch (_) {
        // Fall through to iOS / legacy textarea fallback
      }
    }
    return fallbackCopyText(text);
  }

  async function openTradingViewWithCopy(symbol, webUrl) {
    const cleanSym = normalizeTradingViewSymbol(symbol);
    const targetWebUrl =
      webUrl && webUrl !== "#" ? webUrl : buildTradingViewWebUrl(cleanSym);
    const isIOS = isIOSDevice();
    const fallbackDelayMs = isIOS ? 2200 : 1000;
    const delayLabel = isIOS ? "約 2 秒" : "1 秒";

    const copied = cleanSym ? await copyTextToClipboard(cleanSym) : false;
    if (copied) {
      showToast(`📋 已複製 ${cleanSym}，正嘗試開啟 TradingView App（${delayLabel}後未開啟自動轉網頁版）`, 3600);
    } else if (cleanSym) {
      showToast(`📈 正嘗試開啟 TradingView：${cleanSym}（${delayLabel}後未開啟自動轉網頁版）`, 3600);
    } else {
      showToast("📈 正嘗試開啟 TradingView...", 3200);
    }

    if (activeTvCleanup) activeTvCleanup();

    let settled = false;
    let fallbackTimer = null;
    const startedAt = Date.now();

    const cleanup = () => {
      if (fallbackTimer) {
        clearTimeout(fallbackTimer);
        fallbackTimer = null;
      }
      document.removeEventListener("visibilitychange", onVisibilityChange);
      window.removeEventListener("pagehide", markAppOpened);
      window.removeEventListener("blur", markAppOpened);
      if (activeTvCleanup === cleanup) activeTvCleanup = null;
    };

    const markAppOpened = () => {
      if (settled) return;
      settled = true;
      cleanup();
    };

    const onVisibilityChange = () => {
      if (document.hidden || document.visibilityState === "hidden") markAppOpened();
    };

    activeTvCleanup = cleanup;
    document.addEventListener("visibilitychange", onVisibilityChange);
    window.addEventListener("pagehide", markAppOpened);
    window.addEventListener("blur", markAppOpened);

    fallbackTimer = setTimeout(() => {
      const elapsed = Date.now() - startedAt;
      const pageHidden = document.hidden || document.visibilityState === "hidden";
      const lostFocus = typeof document.hasFocus === "function" && !document.hasFocus();
      const drifted = elapsed > fallbackDelayMs + 800;
      if (settled || pageHidden || lostFocus || drifted) {
        cleanup();
        return;
      }
      settled = true;
      cleanup();
      const win = window.open(targetWebUrl, "_blank", "noopener,noreferrer");
      if (!win) {
        window.location.href = targetWebUrl;
      }
    }, fallbackDelayMs);

    // Attempt to open TradingView native app
    window.location.href = "tradingview://";
  }

  window.openTradingViewWithCopy = function (symbol, fallbackUrl) {
    openTradingViewWithCopy(symbol, fallbackUrl);
    return false;
  };

  function setupTradingViewLinks() {
    document.addEventListener("click", (e) => {
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
      const anchor = e.target && e.target.closest ? e.target.closest("a[href]") : null;
      if (!anchor) return;
      const href = anchor.getAttribute("href") || "";
      if (!href || href === "#") return;
      const isTvLink =
        anchor.hasAttribute("data-tv-symbol") ||
        /^https?:\/\/(?:www\.)?tradingview\.com\/chart\/?/i.test(href);
      if (!isTvLink) return;

      e.preventDefault();
      const symbol = extractTradingViewSymbol(href, anchor.dataset.tvSymbol || "");
      openTradingViewWithCopy(symbol, href);
    });
  }

  // -------------------------------------------------------------------------
  // Data Loading (US + HK Dual Mode with Cache-Bypass Refresh)
  // -------------------------------------------------------------------------
  async function loadDashboardData(bustCache = false) {
    if (!bustCache) {
      if (window.__OPTIONS_DASHBOARD_DATA__) DATA = window.__OPTIONS_DASHBOARD_DATA__;
      if (window.__HK_BREAKOUTS_DATA__) HK_DATA = window.__HK_BREAKOUTS_DATA__;
    }

    if (window.location && window.location.protocol && window.location.protocol.startsWith("http")) {
      const bust = `ts=${Date.now()}&r=${Math.random().toString(36).slice(2, 8)}`;
      const opts = {
        cache: bustCache ? "reload" : "no-store",
        headers: {
          "Cache-Control": "no-cache, no-store, max-age=0",
          Pragma: "no-cache",
        },
      };
      const [usRes, hkRes] = await Promise.allSettled([
        fetch(`data/us_options_data.json?${bust}`, opts).then((r) => (r.ok ? r.json() : null)),
        fetch(`data/hk_breakouts_data.json?${bust}`, opts).then((r) => (r.ok ? r.json() : null)),
      ]);
      if (usRes.status === "fulfilled" && usRes.value) DATA = usRes.value;
      if (hkRes.status === "fulfilled" && hkRes.value) HK_DATA = hkRes.value;
    }

    if (!DATA || !DATA.tickers) {
      DATA = {
        meta: { tradeDate: "尚未生成數據", scannedCount: 0, activePrefilteredCount: 0, analyzedTickerCount: 0 },
        marketRegime: null,
        backtest: null,
        signalHistory: [],
        radar1: [],
        radar2: [],
        radar3: [],
        putRadar: [],
        tickers: {},
      };
    }
    if (!HK_DATA) {
      HK_DATA = {
        meta: { tradeDate: "--", scannedCount: 0, hitCount: 0, bearHitCount: 0 },
        marketRegime: null,
        backtest: null,
        bearBacktest: null,
        candidates: [],
        bearCandidates: [],
        signalHistory: [],
      };
    }

    initUI();
  }

  async function refreshDashboardData() {
    const btn = $("btnRefreshSnapshot");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "⏳ 更新中...";
    }
    try {
      await loadDashboardData(true);
      const usDt = DATA?.meta?.tradeDate || "--";
      const usGen = DATA?.meta?.generatedAtHKT ? ` (${DATA.meta.generatedAtHKT})` : "";
      const hkDt = HK_DATA?.meta?.tradeDate || "--";
      showToast(`✅ 已重新載入最新雲端快照｜美股 ${usDt}${usGen} · 港股 ${hkDt}`, 4200);
    } catch (e) {
      showToast(`❌ 重新整理失敗：${e.message || e}`, 4000);
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = "☁️ 重新整理";
      }
    }
  }

  // -------------------------------------------------------------------------
  // UI Initialization & Tab Switching
  // -------------------------------------------------------------------------
  function initUI() {
    const meta = DATA.meta || {};
    $("metaDate").textContent = `美股 ${meta.tradeDate || "--"}`;
    $("metaCount").textContent = `深度期權庫 ${meta.analyzedTickerCount || Object.keys(DATA.tickers).length} 隻`;

    const reg = DATA.marketRegime;
    const regEl = $("metaRegime");
    if (regEl) {
      regEl.textContent = reg
        ? `${reg.labelZh} (${reg.benchmark} ${reg.close ?? ""})`
        : "🧭 等待下次掃描更新大市燈號";
    }

    $("kpiR1").textContent = (DATA.radar1 || []).length;
    $("kpiR2").textContent = (DATA.radar2 || []).length;
    $("kpiR3").textContent = (DATA.radar3 || []).length;
    $("kpiPut").textContent = (DATA.putRadar || []).length;

    if (!uiBound) {
      setupTabs();
      setupSearch();
      setupSideSwitches();
      setupRadarFilters();
      setupHkModeFilters();
      setupHistoryFilters();
      setupSimulator();
      setupTradingViewLinks();
      const refreshBtn = $("btnRefreshSnapshot");
      if (refreshBtn) refreshBtn.addEventListener("click", refreshDashboardData);
      uiBound = true;
    }
    setupHotChips();

    const targetTicker = (currentTicker && DATA.tickers[currentTicker]) ? currentTicker : pickDefaultTicker();
    if (targetTicker) selectTicker(targetTicker);

    renderRadarBoard(currentBoard);
    renderHkTab();
    renderPerformanceTab();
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
    if (tabName === "simulator") updateSimulator();
  }

  function setupTabs() {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });
  }

  // -------------------------------------------------------------------------
  // Contract Risk Tags & Spread Helper
  // -------------------------------------------------------------------------
  function renderContractRiskBadges(c) {
    const badges = [];
    if (c.crossesEarnings) {
      badges.push(`<span class="tag tag-danger">⚠️ 跨財報 IV Crush</span>`);
    }
    if (c.spreadPct != null) {
      const sp = Number(c.spreadPct);
      const cls = sp <= 8 ? "tag-bull" : sp <= 15 ? "tag-muted" : "tag-warn";
      badges.push(`<span class="tag ${cls}">價差 ${sp.toFixed(1)}%</span>`);
    }
    if (c.sideBias === "BUY_LEAN") {
      badges.push(`<span class="tag tag-bull">偏主動買盤</span>`);
    } else if (c.sideBias === "SELL_LEAN") {
      badges.push(`<span class="tag tag-warn">慎防賣方收租</span>`);
    }
    if (c.ivHvRatio != null) {
      const r = Number(c.ivHvRatio);
      const cls = r < 1.1 ? "tag-bull" : r <= 1.4 ? "tag-muted" : "tag-warn";
      badges.push(`<span class="tag ${cls}">IV/HV ${r.toFixed(2)}x</span>`);
    }
    return badges.length ? `<div class="contract-tags">${badges.join("")}</div>` : "";
  }

  function buildSmartSpreadConfig(prof, c, isCall) {
    const spot = Number(prof.close || 100);
    const k1 = Number(c.strike);
    const p1 = Number(c.lastPrice ?? c.last_price ?? 2.5);
    const dte = Math.max(1, Math.round(Number(c.dte || 28)));
    const iv = Number(c.ivPct ?? c.iv_pct ?? 45);
    const width = Math.max(1, Math.round((spot * 0.06) / 0.5) * 0.5);
    const k2 = isCall ? k1 + width : Math.max(0.5, k1 - width);
    const T = dte / 365.0;
    const estP2 = Math.max(
      0.05,
      Math.min(p1 * 0.72, bsPriceAndGreeks(isCall, spot, k2, T, 0.042, iv / 100.0).price)
    );
    return {
      label: `${prof.ticker} ${isCall ? "牛市價差" : "熊市價差"} ${c.expiry} ${fmtStrike(k1)}/${fmtStrike(k2)}`,
      strategy: isCall ? "BULL_CALL_SPREAD" : "BEAR_PUT_SPREAD",
      spot,
      strike: k1,
      premium: p1,
      strike2: k2,
      premium2: Number(estP2.toFixed(2)),
      dte,
      iv,
    };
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
        if (currentTicker && DATA.tickers[currentTicker]) renderUnusualBlocks(DATA.tickers[currentTicker]);
      });
    });

    $("smallOtmSideSwitch").querySelectorAll(".mini-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        smallOtmSide = btn.dataset.side;
        $("smallOtmSideSwitch").querySelectorAll(".mini-btn").forEach((b) => b.classList.toggle("active", b === btn));
        if (currentTicker && DATA.tickers[currentTicker]) renderSmallOtmPicks(DATA.tickers[currentTicker]);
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
      const notFoundTv = $("notFoundTvLink");
      notFoundTv.href = buildTradingViewWebUrl(sym);
      notFoundTv.dataset.tvSymbol = extractTradingViewSymbol(notFoundTv.href, sym);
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

    $("profTicker").textContent = prof.ticker;
    $("profName").textContent = prof.name;
    $("profPrice").textContent = `$${Number(prof.close).toFixed(2)}`;

    const pctEl = $("profPct");
    pctEl.textContent = fmtPct(prof.pctChange);
    pctEl.className = `pct-pill mono ${prof.pctChange >= 0 ? "tag-bull" : "tag-bear"}`;

    $("profVolRatio").textContent = `${Number(prof.volRatio).toFixed(2)}x`;
    const rsEl = $("profRs63");
    if (rsEl) {
      if (prof.rs63dPct != null) {
        rsEl.textContent = fmtPct(prof.rs63dPct, 1);
        rsEl.className = `mono ${prof.rs63dPct >= 0 ? "text-bull" : "text-bear"}`;
      } else {
        rsEl.textContent = "--";
        rsEl.className = "mono muted";
      }
    }
    const profTv = $("profTvBtn");
    profTv.href = prof.tvUrl || buildTradingViewWebUrl(prof.ticker);
    profTv.dataset.tvSymbol = extractTradingViewSymbol(profTv.href, prof.ticker);

    const trendBadge = $("profTrendBadge");
    trendBadge.textContent = prof.trend || "區間震盪";
    trendBadge.className =
      prof.trend === "長線多頭" ? "tag tag-bull" : prof.trend === "長線空頭" ? "tag tag-bear" : "tag tag-muted";

    $("profFiveDimBadge").classList.toggle("hidden", !prof.isFiveDim);
    const extBadge = $("profExtBadge");
    if (extBadge) {
      extBadge.classList.toggle("hidden", !prof.isOverextended);
      if (prof.isOverextended) {
        extBadge.textContent = `⚠️ 距EMA50 +${Number(prof.ema50ExtPct || 0).toFixed(1)}%`;
      }
    }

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

    // Quant Structure & Risk Strip
    $("profIvHv").textContent =
      prof.ivHvRatio != null
        ? `${prof.ivVerdictZh || ""} (${Number(prof.ivHvRatio).toFixed(2)}x｜HV ${prof.hv20Pct}%)`
        : prof.hv20Pct != null
          ? `HV20 ${prof.hv20Pct}%`
          : "--";
    $("profCallWall").textContent =
      prof.callWall != null ? `${fmtStrike(prof.callWall)} (${Number(prof.callWallOi || 0).toLocaleString()} OI)` : "--";
    $("profPutWall").textContent =
      prof.putWall != null ? `${fmtStrike(prof.putWall)} (${Number(prof.putWallOi || 0).toLocaleString()} OI)` : "--";
    $("profMaxPain").textContent = prof.maxPain != null ? fmtStrike(prof.maxPain) : "--";
    $("profStopLoss").textContent =
      prof.stopLoss != null ? `$${Number(prof.stopLoss).toFixed(2)} (ATR ${prof.atrPct ?? "--"}%)` : "--";

    const earnEl = $("profEarnings");
    if (prof.earningsDate) {
      const d = prof.daysToEarnings;
      earnEl.textContent = `${prof.earningsDate} (${d != null ? `${d}天` : ""})`;
      earnEl.className = d != null && d <= 21 ? "text-bear" : "text-gold";
    } else {
      earnEl.textContent = "近期無公告";
      earnEl.className = "muted";
    }

    const hintEl = $("profStrategyHint");
    if (hintEl) {
      const hints = [];
      if (prof.strategyHint) hints.push(`💡 波幅策略建議：${prof.strategyHint}`);
      if (prof.daysToEarnings != null && prof.daysToEarnings <= 21) {
        hints.push(`⚠️ 距離下次財報僅 ${prof.daysToEarnings} 天（${prof.earningsDate}），買方合約須防業績後 IV Crush。`);
      }
      if (hints.length) {
        hintEl.textContent = hints.join(" ｜ ");
        hintEl.className = `strategy-hint ${prof.ivVerdict === "EXPENSIVE" || (prof.daysToEarnings != null && prof.daysToEarnings <= 21) ? "warn" : ""}`;
      } else {
        hintEl.className = "strategy-hint hidden";
      }
    }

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
      wrap.innerHTML = `<div class="empty-state">暫無符合機構大單標準（OI ≥ 10、Vol/OI ≥ 1.5x 且成交額 ≥ $100K）之 ${unusualSide} 異動合約</div>`;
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
            ${renderContractRiskBadges(c)}
            <div class="contract-metrics mono">
              <div class="cm-kv">估算金額<strong>${fmtMoney(c.estNotional)}</strong></div>
              <div class="cm-kv">中價報價<strong>$${Number(c.lastPrice).toFixed(2)}</strong></div>
              <div class="cm-kv">量 / OI<strong>${Number(c.volume).toLocaleString()} / ${Number(c.openInterest).toLocaleString()}</strong></div>
              <div class="cm-kv">剩餘天數<strong>${c.dte} DTE</strong></div>
            </div>
            <div class="contract-actions">
              <button class="btn btn-sm btn-outline" data-spread-idx="${idx}">📐 價差模擬</button>
              <button class="btn btn-sm btn-sim" data-sim-idx="${idx}">🧮 單腿模擬</button>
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

    wrap.querySelectorAll("[data-spread-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const c = list[Number(btn.dataset.spreadIdx)];
        loadIntoSimulator(buildSmartSpreadConfig(prof, c, c.side === "CALL"));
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
            ${renderContractRiskBadges(c)}
            <div class="contract-metrics mono">
              <div class="cm-kv">中價報價<strong>$${Number(c.lastPrice).toFixed(2)}</strong></div>
              <div class="cm-kv">單張成本<strong>${fmtMoney(c.lastPrice * 100)}</strong></div>
              <div class="cm-kv">引伸波幅 IV<strong>${c.ivPct != null ? c.ivPct.toFixed(1) + "%" : "N/A"}</strong></div>
              <div class="cm-kv">打和價位<strong>$${Number(c.breakeven).toFixed(2)}</strong></div>
            </div>
            <div class="contract-actions">
              <button class="btn btn-sm btn-outline" data-swing-spread="${idx}">📐 價差模擬</button>
              <button class="btn btn-sm btn-sim" data-swing-idx="${idx}">🧮 單腿模擬</button>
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

    wrap.querySelectorAll("[data-swing-spread]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const c = items[Number(btn.dataset.swingSpread)];
        loadIntoSimulator(buildSmartSpreadConfig(prof, c, c.side === "CALL"));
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
            ${renderContractRiskBadges(c)}
            <div class="contract-metrics mono">
              <div class="cm-kv">中價 / 張<strong>$${Number(c.lastPrice).toFixed(2)} (${fmtMoney(c.contractCost)})</strong></div>
              <div class="cm-kv">成交張數<strong>${Number(c.volume).toLocaleString("en-US")} 張</strong></div>
              <div class="cm-kv">Vol/OI<strong>${Number(c.volOiRatio).toFixed(2)}x</strong></div>
              <div class="cm-kv">估算成交額<strong>${fmtMoney(c.estNotional)}</strong></div>
            </div>
            <div class="contract-actions">
              <button class="btn btn-sm btn-outline" data-otm-spread="${idx}">📐 價差模擬</button>
              <button class="btn btn-sm btn-sim" data-otm-idx="${idx}">🧮 單腿模擬</button>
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

    wrap.querySelectorAll("[data-otm-spread]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const c = list[Number(btn.dataset.otmSpread)];
        loadIntoSimulator(buildSmartSpreadConfig(prof, c, c.side === "CALL"));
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
            : `📊 資金流：Call ${t.callFlowPct}%（${esc(t.sentiment)}）｜IV/HV ${t.ivHvRatio ?? "--"}x`;
          return `
            <div class="radar-card">
              <div class="rc-top">
                <div>
                  <div><span class="rc-rank">${i + 1}</span><span class="rc-sym mono">${esc(t.ticker)}</span> <span class="mono ${pctCls}">${fmtPct(t.pctChange)}</span></div>
                  <div class="rc-name">${esc(t.name)} · $${Number(t.close).toFixed(2)} · 量比 ${Number(t.volRatio).toFixed(2)}x${t.rs63dPct != null ? ` · RS ${fmtPct(t.rs63dPct, 1)}` : ""}</div>
                </div>
                <span class="rc-score mono">${t.burstScore} 分</span>
              </div>
              <div class="rc-contract-box mono">${summary}</div>
              <div class="rc-actions">
                <button class="btn btn-sm btn-primary" data-inspect="${esc(t.ticker)}">🔍 深入剖析</button>
                <a href="${esc(t.tvUrl || buildTradingViewWebUrl(t.ticker))}" data-tv-symbol="${esc(extractTradingViewSymbol(t.tvUrl, t.ticker))}" target="_blank" rel="noopener" class="btn btn-sm btn-outline">📈 TradingView</a>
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
        radar1: "今日暫無符合【五維量價共振（含收市強度≥60%）】突破條件之美股。",
        radar2: "今日暫無符合【機構大額異動】條件之美股。",
        radar3: "今日暫無符合【小資金高爆發 OTM】嚴格門檻之美股。",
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
          const stopTxt = item.stopLoss != null ? `🛡️ ATR止損 $${Number(item.stopLoss).toFixed(2)}` : "";
          const rsTxt = item.rs63dPct != null ? ` ｜ RS ${fmtPct(item.rs63dPct, 1)}` : "";
          contractHtml = `
            ${stopTxt ? `<div style="margin-bottom:4px;color:#cbd5e1">${stopTxt}${rsTxt}${item.isOverextended ? " ｜ ⚠️追高警戒" : ""}</div>` : ""}
            <div>${uc ? `⚡ 大單：<b>${esc(uc.expiry)} ${fmtStrike(uc.strike)}C</b>（${Number(uc.vol_oi_ratio).toFixed(2)}x｜${fmtMoney(uc.est_notional)}）${uc.crosses_earnings ? " ⚠️跨財報" : ""}` : "⚡ 暫無顯著 Call 大單"}</div>
            <div style="margin-top:4px">${sc ? `🎯 波段：<b>${esc(sc.expiry)} ${fmtStrike(sc.strike)}C</b>（$${Number(sc.last_price).toFixed(2)}）${sc.iv_verdict_zh ? ` ${esc(sc.iv_verdict_zh)}` : ""}` : "🎯 暫無 21–45D 微價內 Call"}</div>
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
              iv: (ref && (ref.iv_pct ?? ref.ivPct)) || 45,
            };
          }
        } else {
          const c = item.contract;
          const isPut = board === "putRadar";
          const suffix = isPut ? "P" : "C";
          const lastP = c.last_price != null ? c.last_price : c.lastPrice;
          const voi = c.vol_oi_ratio != null ? c.vol_oi_ratio : c.volOiRatio;
          const notional = c.est_notional != null ? c.est_notional : c.estNotional;
          const sp = c.spread_pct != null ? c.spread_pct : c.spreadPct;
          const crossEarn = c.crosses_earnings || c.crossesEarnings;
          const vol = c.volume;
          contractHtml = `
            <div>📜 合約：<b>${esc(c.expiry)} ${fmtStrike(c.strike)}${suffix}</b>（中價 <b>$${Number(lastP).toFixed(2)}</b>）${crossEarn ? ' <span class="tag tag-danger">⚠️跨財報</span>' : ""}</div>
            <div style="margin-top:4px">🔥 Vol/OI <b>${Number(voi).toFixed(2)}x</b> ｜ 📦 <b>${Number(vol).toLocaleString("en-US")} 張</b> ｜ 💵 <b>${fmtMoney(notional)}</b>${sp != null ? ` ｜ 價差 ${Number(sp).toFixed(1)}%` : ""}</div>
          `;
          simCfg = {
            label: `${item.ticker} 異動合約 ${c.expiry} ${fmtStrike(c.strike)}${suffix}`,
            strategy: isPut ? "LONG_PUT" : "LONG_CALL",
            spot: item.close,
            strike: c.strike,
            premium: lastP,
            dte: c.dte,
            iv: c.iv_pct || c.ivPct || 45,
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
              <a href="${esc(item.tvUrl || buildTradingViewWebUrl(item.ticker))}" data-tv-symbol="${esc(extractTradingViewSymbol(item.tvUrl, item.ticker))}" target="_blank" rel="noopener" class="btn btn-sm btn-outline">📈 TradingView</a>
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
  // Tab 3: HK 5-Dimension Breakouts + Shadow Bear Breakdown Mode
  // -------------------------------------------------------------------------
  function setupHkModeFilters() {
    const wrap = $("hkModePills");
    if (!wrap) return;
    wrap.querySelectorAll(".filter-pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        currentHkMode = pill.dataset.hkMode === "bear" ? "bear" : "long";
        wrap.querySelectorAll(".filter-pill").forEach((p) => p.classList.toggle("active", p === pill));
        renderHkTab();
      });
    });
  }

  function renderHkTab() {
    const meta = HK_DATA?.meta || {};
    const reg = HK_DATA?.marketRegime || null;
    const cands = HK_DATA?.candidates || [];
    const bearCands = HK_DATA?.bearCandidates || [];
    const bearBt = HK_DATA?.bearBacktest || null;

    $("hkKpiDate").textContent = meta.tradeDate || "--";
    $("hkKpiRegime").textContent = reg ? reg.labelZh : "待更新";
    $("hkKpiScanned").textContent = meta.scannedCount || 0;
    $("hkKpiHits").textContent = cands.length;
    if ($("hkKpiBearHits")) $("hkKpiBearHits").textContent = bearCands.length;
    if ($("hkLongCount")) $("hkLongCount").textContent = cands.length;
    if ($("hkBearCount")) $("hkBearCount").textContent = bearCands.length;

    const descEl = $("hkMetaDesc");
    if (descEl) {
      descEl.textContent =
        currentHkMode === "bear"
          ? "🧪 影子觀察模式：收市 < EMA50 < SMA200｜弱勢陰燭(收位 ≤ 40%)｜跌穿 20 日低｜量比 ≥ 1.3x｜近 20 日均額 ≥ HK$2,000 萬（僅寫入快照觀察，不發 Telegram）"
          : "收市 > EMA50 > SMA200｜強陽收市(≥60%)｜破 20 日高｜量比 ≥ 1.5x｜前 3 日 VCP 縮量";
    }

    const pillsWrap = $("hkModePills");
    if (pillsWrap) {
      pillsWrap.querySelectorAll(".filter-pill").forEach((p) => {
        p.classList.toggle("active", p.dataset.hkMode === currentHkMode);
      });
    }

    const bearBanner = $("hkBearShadowBanner");
    if (bearBanner) {
      if (currentHkMode === "bear") {
        let btSummary = "等待下一次港股收市掃描生成獨立 2 年做淡影子回測。";
        if (bearBt && bearBt.ok) {
          const h5 = bearBt.horizon5d || {};
          const h10 = bearBt.horizon10d || {};
          const h20 = bearBt.horizon20d || {};
          btSummary = `獨立做淡回測（${bearBt.totalSignals} 次訊號）：5日勝率 <b>${h5.winRatePct}%</b> (${fmtPct(h5.avgReturnPct, 2)}) ｜ 10日勝率 <b>${h10.winRatePct}%</b> (${fmtPct(h10.avgReturnPct, 2)}) ｜ 20日勝率 <b>${h20.winRatePct}%</b> (${fmtPct(h20.avgReturnPct, 2)})`;
        }
        bearBanner.innerHTML = `
          <div class="banner-body">
            <div>
              <strong>🧪 影子觀察模式（做淡破位 Bear Breakdown）</strong>
              <p class="muted" style="margin-top:4px">與「做多五維共振」完全分離統計，暫不觸發 Telegram 推播。${btSummary}</p>
            </div>
            <span class="tag tag-bear">SHADOW ONLY</span>
          </div>
        `;
        bearBanner.classList.remove("hidden");
      } else {
        bearBanner.classList.add("hidden");
      }
    }

    const grid = $("hkCardsGrid");
    if (currentHkMode === "bear") {
      if (!bearCands.length) {
        grid.innerHTML = `<div class="card empty-state" style="grid-column:1/-1">
          ${meta.tradeDate && meta.tradeDate !== "--"
            ? `港股交易日 ${esc(meta.tradeDate)} 暫無符合「做淡破位（影子觀察模式）」條件之股份。`
            : "等待下一次港股收市後 GitHub Actions 自動生成做淡破位影子數據。"}
        </div>`;
        return;
      }

      grid.innerHTML = bearCands
        .map((s, i) => {
          const closeNum = Number(s.close);
          const slNum = s.stopLoss != null ? Number(s.stopLoss) : null;
          const stopUpPct =
            slNum != null && Number.isFinite(closeNum) && closeNum > 0
              ? ((slNum - closeNum) / closeNum) * 100
              : null;
          const stopText =
            slNum != null
              ? `HK$${slNum.toFixed(2)}${stopUpPct != null ? ` (+${stopUpPct.toFixed(2)}%)` : ""}`
              : "--";
          const turnoverText =
            s.avgTurnover20dM != null
              ? `${fmtHkTurnover(Number(s.avgTurnover20dM) * 1_000_000)} (${Number(s.avgTurnover20dM).toFixed(1)}M)`
              : "--";

          return `
            <div class="radar-card">
              <div class="rc-top">
                <div>
                  <div>
                    <span class="rc-rank">${i + 1}</span>
                    <span class="rc-sym mono">${esc(s.ticker)}</span>
                    <span class="mono text-bear">${fmtPct(s.pctChange)}</span>
                    <span class="tag tag-bear">🐻 做淡破位</span>
                    <span class="tag tag-muted">🧪 影子觀察</span>
                  </div>
                  <div class="rc-name">${esc(s.name)} · 收市 HK$${closeNum.toFixed(2)} · 量比 ${Number(s.volRatio).toFixed(2)}x</div>
                </div>
                <span class="rc-score mono">收弱 ${Math.round((s.closePos ?? 0) * 100)}%</span>
              </div>
              <div class="rc-contract-box mono">
                <div style="margin-bottom:4px">🛡️ 做淡止損參考 (+1.5 ATR)：<b>${esc(stopText)}</b> ｜ ATR14：<b>${s.atr14 != null ? `HK$${Number(s.atr14).toFixed(2)}` : "--"}</b></div>
                <div>💧 近 20 日均成交額：<b>${esc(turnoverText)}</b></div>
              </div>
              <div class="rc-actions">
                <a href="${esc(s.tvUrl || buildTradingViewWebUrl(s.ticker))}" data-tv-symbol="${esc(extractTradingViewSymbol(s.tvUrl, s.ticker))}" target="_blank" rel="noopener" class="btn btn-sm btn-primary">📈 TradingView 圖表</a>
              </div>
            </div>
          `;
        })
        .join("");
      return;
    }

    if (!cands.length) {
      grid.innerHTML = `<div class="card empty-state" style="grid-column:1/-1">
        ${meta.tradeDate && meta.tradeDate !== "--"
          ? `港股交易日 ${esc(meta.tradeDate)} 暫無符合五維量價共振（含收市強度 ≥ 60%）之股份。`
          : "等待下一次港股收市後 GitHub Actions 自動生成 hk_breakouts_data.json 快照。"}
      </div>`;
      return;
    }

    grid.innerHTML = cands
      .map((s, i) => {
        const g = s.hkOptionGuide;
        const stopPct =
          s.stopLossPct != null && Number.isFinite(Number(s.stopLossPct))
            ? Number(s.stopLossPct)
            : calcStopLossDistPct(s.close, s.stopLoss);
        const stopText =
          s.stopLoss != null
            ? `HK$${Number(s.stopLoss).toFixed(2)}${stopPct != null ? ` (-${stopPct.toFixed(2)}%)` : ""}`
            : "--";

        const badges = [];
        if (s.isOverextended) badges.push('<span class="tag tag-warn">⚠️ 追高警戒</span>');
        if (s.liquidityTier === "LOW") badges.push('<span class="tag tag-warn">💧 流動性偏低</span>');
        if (g && g.settlement_warning) {
          badges.push('<span class="tag tag-warn">🗓️ 接近月結</span>');
        }

        const turnoverLine =
          s.avgTurnover20d != null
            ? `<div style="margin-bottom:4px">💧 近20日均額：<b>${esc(fmtHkTurnover(s.avgTurnover20d))}</b>${s.liquidityLabelZh ? `（${esc(s.liquidityLabelZh)}）` : ""}${s.turnoverToday != null ? ` ｜ 當日 <b>${esc(fmtHkTurnover(s.turnoverToday))}</b>` : ""}</div>`
            : "";

        let optLine = "💡 期權流動性一般，建議以正股操作為主";
        if (g && g.in_whitelist && g.strike_low != null && g.strike_high != null) {
          const rng =
            Math.abs(g.strike_low - g.strike_high) < 1e-6
              ? fmtStrike(g.strike_low, "HK$")
              : `${fmtStrike(g.strike_low, "HK$")} – ${fmtStrike(g.strike_high, "HK$")}`;
          optLine = `🎯 Top 30 白名單 Call 參考：<b>${esc(rng)}</b>｜${esc(g.expiry_label || "")}<br><span class="muted">若單張期權成本過高，可看距收回價 6%–10% 以上、街貨 &lt; 30% 之牛證</span>`;
        }
        const settlementLine =
          g && g.settlement_warning
            ? `<div style="margin-top:4px;color:#fbbf24">⚠️ ${esc(g.settlement_warning)}</div>`
            : "";

        return `
          <div class="radar-card">
            <div class="rc-top">
              <div>
                <div>
                  <span class="rc-rank">${i + 1}</span>
                  <span class="rc-sym mono">${esc(s.ticker)}</span>
                  <span class="mono text-bull">${fmtPct(s.pctChange)}</span>
                  ${badges.join(" ")}
                </div>
                <div class="rc-name">${esc(s.name)} · 收市 HK$${Number(s.close).toFixed(2)} · 量比 ${Number(s.volRatio).toFixed(2)}x</div>
              </div>
              <span class="rc-score mono">${s.rs63dPct != null ? `RS ${fmtPct(s.rs63dPct, 1)}` : `收強 ${Math.round((s.closePos || 1) * 100)}%`}</span>
            </div>
            <div class="rc-contract-box mono">
              <div style="margin-bottom:4px">🛡️ ATR 止損參考：<b>${esc(stopText)}</b> ｜ HV20：<b>${s.hv20Pct != null ? `${s.hv20Pct}%` : "--"}</b> ｜ 距EMA50 <b>+${Number(s.ema50ExtPct || 0).toFixed(1)}%</b></div>
              ${turnoverLine}
              <div>${optLine}</div>
              ${settlementLine}
            </div>
            <div class="rc-actions">
              <a href="${esc(s.tvUrl || buildTradingViewWebUrl(s.ticker))}" data-tv-symbol="${esc(extractTradingViewSymbol(s.tvUrl, s.ticker))}" target="_blank" rel="noopener" class="btn btn-sm btn-primary">📈 TradingView 圖表</a>
            </div>
          </div>
        `;
      })
      .join("");
  }

  // -------------------------------------------------------------------------
  // Tab 4: Interactive Black-Scholes & Vertical Spread Simulator
  // -------------------------------------------------------------------------
  function setupSimulator() {
    $("simStrategyGroup").querySelectorAll(".strat-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        simStrategy = btn.dataset.strat;
        $("simStrategyGroup").querySelectorAll(".strat-btn").forEach((b) => b.classList.toggle("active", b === btn));
        syncSpreadInputsVisibility();
        updateSimulator();
      });
    });

    ["simSpot", "simStrike", "simPremium", "simStrike2", "simPremium2", "simQty", "simDte", "simIv", "simEvalDay"].forEach((id) => {
      const el = $(id);
      if (!el) return;
      el.addEventListener("input", () => {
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
      loadIntoSimulator(
        {
          label: "預設範例：買入 Call 輕微價外波段模擬",
          strategy: "LONG_CALL",
          spot: 130,
          strike: 135,
          premium: 3.2,
          strike2: 145,
          premium2: 1.15,
          dte: 28,
          iv: 45,
        },
        false
      );
    });
  }

  function syncSpreadInputsVisibility() {
    const spreadBox = $("simSpreadFields");
    const isSpr = isSpreadStrategy(simStrategy);
    if (spreadBox) spreadBox.classList.toggle("hidden", !isSpr);
    const s1Lbl = $("simStrike1Label");
    const p1Lbl = $("simPrem1Label");
    const s2Lbl = $("simStrike2Label");
    const p2Lbl = $("simPrem2Label");
    if (isSpr) {
      if (s1Lbl) s1Lbl.textContent = simStrategy === "BULL_CALL_SPREAD" ? "買入低行權價 Strike 1 ($)" : "買入高行權價 Strike 1 ($)";
      if (p1Lbl) p1Lbl.textContent = "買入腿權利金 Premium 1 ($)";
      if (s2Lbl) s2Lbl.textContent = simStrategy === "BULL_CALL_SPREAD" ? "賣出高行權價 Strike 2 ($)" : "賣出低行權價 Strike 2 ($)";
      if (p2Lbl) p2Lbl.textContent = "賣出腿權利金 Premium 2 ($)";
    } else {
      if (s1Lbl) s1Lbl.textContent = "行權價 Strike ($)";
      if (p1Lbl) p1Lbl.textContent = "期權單價 Premium ($)";
    }
  }

  function loadIntoSimulator(cfg, jump = true) {
    simStrategy = cfg.strategy || "LONG_CALL";
    $("simStrategyGroup").querySelectorAll(".strat-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.strat === simStrategy);
    });
    $("simSpot").value = Number(cfg.spot || 100).toFixed(2);
    $("simStrike").value = Number(cfg.strike || 105).toFixed(2);
    $("simPremium").value = Number(cfg.premium || 2.5).toFixed(2);
    if (cfg.strike2 != null && $("simStrike2")) $("simStrike2").value = Number(cfg.strike2).toFixed(2);
    if (cfg.premium2 != null && $("simPremium2")) $("simPremium2").value = Number(cfg.premium2).toFixed(2);
    $("simQty").value = "1";
    const dte = Math.max(1, Math.round(Number(cfg.dte || 28)));
    $("simDte").value = String(dte);
    $("simEvalDay").max = String(dte);
    $("simEvalDay").value = String(Math.max(0, Math.min(dte - 1, Math.round(dte * 0.25))));
    $("simIv").value = String(Math.round(Number(cfg.iv || 45)));
    $("simLoadedLabel").textContent = cfg.label || "自訂合約模擬";

    syncSpreadInputsVisibility();
    updateSimulator();
    if (jump) {
      switchTab("simulator");
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  }

  function updateSimulator() {
    const spot = Math.max(0.01, Number($("simSpot").value) || 100);
    const strike = Math.max(0.01, Number($("simStrike").value) || 105);
    const prem = Math.max(0.01, Number($("simPremium").value) || 2.5);
    const strike2 = Math.max(0.01, Number($("simStrike2")?.value) || (simStrategy === "BULL_CALL_SPREAD" ? strike + 10 : Math.max(1, strike - 10)));
    const prem2 = Math.max(0.01, Number($("simPremium2")?.value) || Math.max(0.1, prem * 0.4));
    const qty = Math.max(1, Math.round(Number($("simQty").value) || 1));
    const dte = Math.max(1, Math.round(Number($("simDte").value) || 28));
    const ivPct = Math.max(5, Number($("simIv").value) || 45);
    const evalDay = Math.max(0, Math.min(dte, Number($("simEvalDay").value) || 0));

    $("simEvalDayLabel").textContent =
      evalDay === 0 ? "今日（T+0 即時）" : evalDay === dte ? `到期日（第 ${dte} 天）` : `距今第 ${evalDay} 天（餘 ${dte - evalDay} DTE）`;

    const r = 0.042;
    const sigma = ivPct / 100.0;
    const T_now = dte / 365.0;
    const T_eval = Math.max(0, (dte - evalDay) / 365.0);
    const mult = 100 * qty;
    const p = { strategy: simStrategy, spot, strike, prem, strike2, prem2, qty, r, sigma, T_eval };

    // Greeks
    const g = calcStrategyGreeks(p, T_now);
    $("gDelta").textContent = g.delta.toFixed(3);
    $("gGamma").textContent = g.gamma.toFixed(4);
    $("gTheta").textContent = fmtSignedMoney(g.theta * 100, 1);
    $("gVega").textContent = fmtSignedMoney(g.vega * 100, 1);

    // Expected Move ±1σ
    const em = calcExpectedMove(spot, sigma, T_now);

    // Cost / Breakeven / Max Profit / PoP
    let costBasis = prem * mult;
    let breakeven = strike + prem;
    let pop = 0.5;
    let favMove = 0.10;

    if (simStrategy === "BULL_CALL_SPREAD") {
      const netDebit = Math.max(0.01, prem - prem2);
      const width = Math.max(0.01, strike2 - strike);
      costBasis = netDebit * mult;
      const maxProf = Math.max(0, (width - netDebit) * mult);
      breakeven = strike + netDebit;
      pop = probAbove(spot, breakeven, T_now, r, sigma);
      favMove = 0.10;
      $("simCostVal").textContent = `${fmtMoney(costBasis, 0)} / ${fmtSignedMoney(maxProf, 0)}`;
      $("simCostSub").textContent = `淨成本 $${netDebit.toFixed(2)}｜最大回報封頂 ${fmtPct((maxProf / costBasis) * 100, 0)}`;
    } else if (simStrategy === "BEAR_PUT_SPREAD") {
      const netDebit = Math.max(0.01, prem - prem2);
      const width = Math.max(0.01, strike - strike2);
      costBasis = netDebit * mult;
      const maxProf = Math.max(0, (width - netDebit) * mult);
      breakeven = Math.max(0.01, strike - netDebit);
      pop = 1.0 - probAbove(spot, breakeven, T_now, r, sigma);
      favMove = -0.10;
      $("simCostVal").textContent = `${fmtMoney(costBasis, 0)} / ${fmtSignedMoney(maxProf, 0)}`;
      $("simCostSub").textContent = `淨成本 $${netDebit.toFixed(2)}｜最大回報封頂 ${fmtPct((maxProf / costBasis) * 100, 0)}`;
    } else {
      const isCall = simStrategy.includes("CALL");
      const isLong = simStrategy.startsWith("LONG");
      costBasis = prem * mult;
      breakeven = isCall ? strike + prem : Math.max(0.01, strike - prem);
      const pAbove = probAbove(spot, breakeven, T_now, r, sigma);
      pop = isCall === isLong ? pAbove : 1.0 - pAbove;
      favMove = isCall === isLong ? 0.10 : -0.10;
      if (isLong) {
        $("simCostVal").textContent = fmtMoney(costBasis, 0);
        $("simCostSub").textContent = `最大虧損鎖定於權利金 (${qty} 張)`;
      } else {
        const marginRef = isCall ? spot * 0.2 * mult + costBasis : strike * mult;
        $("simCostVal").textContent = fmtMoney(costBasis, 0);
        $("simCostSub").textContent = `可收權利金（保證金參考 ~${fmtMoney(marginRef, 0)}）`;
      }
    }

    const beMovePct = ((breakeven / spot) - 1) * 100;
    $("simBeVal").textContent = `$${breakeven.toFixed(2)}`;
    $("simBeSub").textContent = `距現價 ${fmtPct(beMovePct)}`;

    $("simPopVal").textContent = `${(pop * 100).toFixed(1)}%`;
    $("simPopSub").textContent = `±1σ: $${em.low.toFixed(1)} – $${em.high.toFixed(1)} (±${em.pct.toFixed(1)}%)`;

    const targetPrice = spot * (1 + favMove);
    const targetExpPnL = calcStrategyPnL(targetPrice, p, 0);
    const targetRoi = costBasis > 0 ? (targetExpPnL / costBasis) * 100 : 0;
    const targetTitleEl = $("simTargetVal").parentElement.querySelector(".kpi-title");
    targetTitleEl.textContent = `正股順向 ${favMove > 0 ? "+10%" : "-10%"} 到期損益`;
    $("simTargetVal").textContent = fmtSignedMoney(targetExpPnL, 0);
    $("simTargetVal").className = `kpi-num mono ${targetExpPnL >= 0 ? "text-bull" : "text-bear"}`;
    $("simTargetSub").textContent = `目標 $${targetPrice.toFixed(2)} · ROI ${fmtPct(targetRoi)}`;

    renderPayoffChart({ ...p, breakeven, costBasis, em });
    renderScenarioTable({ ...p, costBasis });
  }

  function renderPayoffChart(p) {
    const svg = $("payoffSvg");
    const W = 760;
    const H = 320;
    const pad = { top: 24, right: 24, bottom: 38, left: 68 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    const refLow = Math.min(p.spot, p.strike, isSpreadStrategy(p.strategy) ? p.strike2 : p.strike, p.em.low);
    const refHigh = Math.max(p.spot, p.strike, isSpreadStrategy(p.strategy) ? p.strike2 : p.strike, p.em.high);
    const minS = Math.max(0.5, refLow * 0.88);
    const maxS = refHigh * 1.12;
    const steps = 80;

    const pts = [];
    let minY = Infinity;
    let maxY = -Infinity;
    for (let i = 0; i <= steps; i++) {
      const s = minS + ((maxS - minS) * i) / steps;
      const expPnl = calcStrategyPnL(s, p, 0);
      const midPnl = calcStrategyPnL(s, p, p.T_eval);
      pts.push({ s, expPnl, midPnl });
      minY = Math.min(minY, expPnl, midPnl);
      maxY = Math.max(maxY, expPnl, midPnl);
    }

    minY = Math.min(minY, -p.costBasis * 0.5);
    maxY = Math.max(maxY, p.costBasis * 0.8);
    const spanY = Math.max(10, maxY - minY);
    minY -= spanY * 0.1;
    maxY += spanY * 0.12;

    const xOf = (s) => pad.left + ((s - minS) / (maxS - minS)) * plotW;
    const yOf = (y) => pad.top + ((maxY - y) / (maxY - minY)) * plotH;
    const zeroY = yOf(0);

    const expPath = pts.map((pt, i) => `${i === 0 ? "M" : "L"}${xOf(pt.s).toFixed(1)},${yOf(pt.expPnl).toFixed(1)}`).join(" ");
    const midPath = pts.map((pt, i) => `${i === 0 ? "M" : "L"}${xOf(pt.s).toFixed(1)},${yOf(pt.midPnl).toFixed(1)}`).join(" ");
    const areaBase = `${expPath} L${xOf(maxS).toFixed(1)},${zeroY.toFixed(1)} L${xOf(minS).toFixed(1)},${zeroY.toFixed(1)} Z`;

    let gridHtml = "";
    for (let i = 0; i <= 5; i++) {
      const val = minY + ((maxY - minY) * i) / 5;
      const y = yOf(val);
      gridHtml += `
        <line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="rgba(148,163,184,0.1)" stroke-width="1" />
        <text x="${pad.left - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="#94a3b8" font-size="11" font-family="JetBrains Mono">${fmtSignedMoney(val, 0)}</text>
      `;
    }
    for (let i = 0; i <= 5; i++) {
      const val = minS + ((maxS - minS) * i) / 5;
      const x = xOf(val);
      gridHtml += `<text x="${x.toFixed(1)}" y="${H - 12}" text-anchor="middle" fill="#94a3b8" font-size="11" font-family="JetBrains Mono">$${val.toFixed(1)}</text>`;
    }

    const spotX = xOf(p.spot);
    const beInBounds = p.breakeven >= minS && p.breakeven <= maxS;
    const beX = xOf(p.breakeven);
    const emX1 = Math.max(pad.left, xOf(p.em.low));
    const emX2 = Math.min(W - pad.right, xOf(p.em.high));

    svg.innerHTML = `
      <defs>
        <clipPath id="clipAboveZero">
          <rect x="${pad.left}" y="${pad.top}" width="${plotW}" height="${Math.max(0, zeroY - pad.top).toFixed(1)}" />
        </clipPath>
        <clipPath id="clipBelowZero">
          <rect x="${pad.left}" y="${zeroY.toFixed(1)}" width="${plotW}" height="${Math.max(0, H - pad.bottom - zeroY).toFixed(1)}" />
        </clipPath>
      </defs>

      <!-- ±1σ Expected Move Band -->
      <rect x="${emX1.toFixed(1)}" y="${pad.top}" width="${Math.max(0, emX2 - emX1).toFixed(1)}" height="${plotH}" fill="rgba(251,191,36,0.08)" stroke="rgba(251,191,36,0.32)" stroke-dasharray="3 3" />

      ${gridHtml}
      <line x1="${pad.left}" y1="${zeroY.toFixed(1)}" x2="${W - pad.right}" y2="${zeroY.toFixed(1)}" stroke="rgba(241,245,249,0.4)" stroke-width="1.2" />
      <path d="${areaBase}" fill="rgba(16,185,129,0.22)" clip-path="url(#clipAboveZero)" />
      <path d="${areaBase}" fill="rgba(244,63,94,0.20)" clip-path="url(#clipBelowZero)" />
      <line x1="${spotX.toFixed(1)}" y1="${pad.top}" x2="${spotX.toFixed(1)}" y2="${H - pad.bottom}" stroke="rgba(56,189,248,0.45)" stroke-dasharray="4 4" stroke-width="1.2" />
      <text x="${spotX.toFixed(1)}" y="${pad.top - 7}" text-anchor="middle" fill="#38bdf8" font-size="10" font-family="JetBrains Mono">現價 $${p.spot.toFixed(1)}</text>
      ${
        beInBounds
          ? `<circle cx="${beX.toFixed(1)}" cy="${zeroY.toFixed(1)}" r="5" fill="#fbbf24" stroke="#060a13" stroke-width="2" />
             <text x="${beX.toFixed(1)}" y="${(zeroY - 10).toFixed(1)}" text-anchor="middle" fill="#fbbf24" font-size="10" font-family="JetBrains Mono">打和 $${p.breakeven.toFixed(2)}</text>`
          : ""
      }
      <path d="${midPath}" fill="none" stroke="#38bdf8" stroke-width="2" stroke-dasharray="6 4" />
      <path d="${expPath}" fill="none" stroke="#34d399" stroke-width="2.6" />

      <line id="crosshairLine" x1="0" y1="${pad.top}" x2="0" y2="${H - pad.bottom}" stroke="rgba(255,255,255,0.45)" stroke-width="1" visibility="hidden" />
      <circle id="crosshairDotExp" cx="0" cy="0" r="5" fill="#34d399" stroke="#fff" stroke-width="1.5" visibility="hidden" />
      <circle id="crosshairDotMid" cx="0" cy="0" r="4" fill="#38bdf8" stroke="#fff" stroke-width="1.5" visibility="hidden" />
      <rect id="chartHitArea" x="${pad.left}" y="${pad.top}" width="${plotW}" height="${plotH}" fill="transparent" style="cursor:crosshair" />
    `;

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
      const expPnl = calcStrategyPnL(priceAtX, p, 0);
      const midPnl = calcStrategyPnL(priceAtX, p, p.T_eval);
      const expRoi = p.costBasis > 0 ? (expPnl / p.costBasis) * 100 : 0;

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
      if (e.touches && e.touches[0]) showAtClientX(e.touches[0].clientX);
    }, { passive: true });
    hit.addEventListener("touchend", hideTip);
  }

  function renderScenarioTable(p) {
    const moves = [-15, -10, -5, 0, 5, 10, 15, 20];
    $("scenarioTableBody").innerHTML = moves
      .map((m) => {
        const s = p.spot * (1 + m / 100);
        const midPnl = calcStrategyPnL(s, p, p.T_eval);
        const expPnl = calcStrategyPnL(s, p, 0);
        const roi = p.costBasis > 0 ? (expPnl / p.costBasis) * 100 : 0;
        return `
          <tr class="${m === 0 ? "row-spot" : ""}">
            <td>${m === 0 ? "0% (現價)" : `${m > 0 ? "+" : ""}${m}%`}</td>
            <td>$${s.toFixed(2)}</td>
            <td class="${midPnl >= 0 ? "text-bull" : "text-bear"}">${fmtSignedMoney(midPnl, 0)}</td>
            <td class="${expPnl >= 0 ? "text-bull" : "text-bear"}"><strong>${fmtSignedMoney(expPnl, 0)}</strong></td>
            <td class="${expPnl >= 0 ? "text-bull" : "text-bear"}">${fmtPct(roi)}</td>
          </tr>
        `;
      })
      .join("");
  }

  // -------------------------------------------------------------------------
  // Tab 5: 2-Year Backtest & Rolling 15-Day Signal Performance Tracker
  // -------------------------------------------------------------------------
  function setupHistoryFilters() {
    const sw = $("histMarketSwitch");
    if (!sw) return;
    sw.querySelectorAll(".mini-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        currentHistMarket = btn.dataset.mkt;
        sw.querySelectorAll(".mini-btn").forEach((b) => b.classList.toggle("active", b === btn));
        renderSignalHistoryTable();
      });
    });
  }

  function _btCardHtml(title, bt) {
    if (!bt || !bt.ok) {
      return `<div class="bt-card"><h3>${title}</h3><div class="muted" style="font-size:12px">等待下一次全市場掃描生成 2 年歷史回測數據。</div></div>`;
    }
    const h5 = bt.horizon5d || {};
    const h10 = bt.horizon10d || {};
    const h20 = bt.horizon20d || {};
    const raw10 = bt.baselineRaw10d || {};
    return `
      <div class="bt-card">
        <h3>${title}</h3>
        <div class="muted" style="font-size:12px">
          檢驗 ${bt.stocksEvaluated} 隻股票 · 共 ${bt.totalSignals} 次五維強陽突破（未過濾上影線基線 10 日勝率 ${raw10.winRatePct ?? "--"}% / 均報 ${fmtPct(raw10.avgReturnPct ?? 0, 2)}）
        </div>
        <div class="bt-metrics mono">
          <div class="bt-box"><span>5 日勝率 / 均報</span><strong class="${(h5.avgReturnPct || 0) >= 0 ? "text-bull" : "text-bear"}">${h5.winRatePct}%</strong><span>${fmtPct(h5.avgReturnPct, 2)} · PF ${h5.profitFactor}</span></div>
          <div class="bt-box"><span>10 日勝率 / 均報</span><strong class="${(h10.avgReturnPct || 0) >= 0 ? "text-bull" : "text-bear"}">${h10.winRatePct}%</strong><span>${fmtPct(h10.avgReturnPct, 2)} · PF ${h10.profitFactor}</span></div>
          <div class="bt-box"><span>20 日勝率 / 均報</span><strong class="${(h20.avgReturnPct || 0) >= 0 ? "text-bull" : "text-bear"}">${h20.winRatePct}%</strong><span>${fmtPct(h20.avgReturnPct, 2)} · PF ${h20.profitFactor}</span></div>
        </div>
      </div>
    `;
  }

  function _bearBtCardHtml(title, bt) {
    if (!bt || !bt.ok) return "";
    const h5 = bt.horizon5d || {};
    const h10 = bt.horizon10d || {};
    const h20 = bt.horizon20d || {};
    return `
      <div class="bt-card">
        <h3>${title}</h3>
        <div class="muted" style="font-size:12px">
          🧪 影子觀察獨立統計 · 檢驗 ${bt.stocksEvaluated} 隻股票 · 共 ${bt.totalSignals} 次做淡破位（做淡方向收益：跌越深回報越正）
        </div>
        <div class="bt-metrics mono">
          <div class="bt-box"><span>5 日做淡勝率 / 均報</span><strong class="${(h5.avgReturnPct || 0) >= 0 ? "text-bull" : "text-bear"}">${h5.winRatePct}%</strong><span>${fmtPct(h5.avgReturnPct, 2)} · PF ${h5.profitFactor}</span></div>
          <div class="bt-box"><span>10 日做淡勝率 / 均報</span><strong class="${(h10.avgReturnPct || 0) >= 0 ? "text-bull" : "text-bear"}">${h10.winRatePct}%</strong><span>${fmtPct(h10.avgReturnPct, 2)} · PF ${h10.profitFactor}</span></div>
          <div class="bt-box"><span>20 日做淡勝率 / 均報</span><strong class="${(h20.avgReturnPct || 0) >= 0 ? "text-bull" : "text-bear"}">${h20.winRatePct}%</strong><span>${fmtPct(h20.avgReturnPct, 2)} · PF ${h20.profitFactor}</span></div>
        </div>
      </div>
    `;
  }

  function renderPerformanceTab() {
    const btGrid = $("backtestSummaryGrid");
    if (btGrid) {
      btGrid.innerHTML =
        _btCardHtml("🇺🇸 美股五維量價共振（2 年 Walk-Forward 回測）", DATA?.backtest) +
        _btCardHtml("🇭🇰 港股五維量價共振（2 年 Walk-Forward 回測）", HK_DATA?.backtest) +
        _bearBtCardHtml("🐻 港股做淡破位 · 影子觀察（2 年獨立回測）", HK_DATA?.bearBacktest);
    }
    renderSignalHistoryTable();
  }

  function renderSignalHistoryTable() {
    const tbody = $("signalHistoryTbody");
    const summaryEl = $("histSummaryLine");
    if (!tbody) return;

    const usHist = (DATA?.signalHistory || []).map((x) => ({ ...x, market: "US", curr: "$" }));
    const hkHist = (HK_DATA?.signalHistory || []).map((x) => ({ ...x, market: "HK", curr: "HK$" }));
    let combined = [...usHist, ...hkHist];
    if (currentHistMarket !== "ALL") {
      combined = combined.filter((x) => x.market === currentHistMarket);
    }
    combined.sort((a, b) => (b.tradeDate || "").localeCompare(a.tradeDate || "") || (b.returnPct || 0) - (a.returnPct || 0));

    if (!combined.length) {
      if (summaryEl) summaryEl.textContent = "等待系統累積交易日訊號後自動開始追蹤實盤表現";
      tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;color:var(--text-muted);padding:20px">暫無歷史訊號紀錄（下次掃描起自動保留近 15 個交易日）</td></tr>`;
      return;
    }

    const mature = combined.filter((x) => (x.daysHeld || 0) > 0);
    if (summaryEl) {
      if (mature.length) {
        const wins = mature.filter((x) => Number(x.returnPct) > 0).length;
        const avg = mature.reduce((acc, x) => acc + Number(x.returnPct || 0), 0) / mature.length;
        summaryEl.textContent = `共追蹤 ${combined.length} 筆訊號｜已開市驗證 ${mature.length} 筆：勝率 ${((wins / mature.length) * 100).toFixed(1)}% · 平均回報 ${fmtPct(avg, 2)}`;
      } else {
        summaryEl.textContent = `共收錄 ${combined.length} 筆最新訊號（將於下個交易日起自動追蹤實盤升跌幅）`;
      }
    }

    tbody.innerHTML = combined
      .slice(0, 60)
      .map((r) => {
        const ret = Number(r.returnPct || 0);
        const cls = ret > 0 ? "text-bull" : ret < 0 ? "text-bear" : "muted";
        return `
          <tr>
            <td>${esc(r.tradeDate)}</td>
            <td>${esc(r.source)}</td>
            <td><a href="${esc(r.tvUrl || buildTradingViewWebUrl(r.ticker))}" data-tv-symbol="${esc(extractTradingViewSymbol(r.tvUrl, r.ticker))}" target="_blank" rel="noopener" style="color:#7dd3fc;text-decoration:none"><b>${esc(r.ticker)}</b></a> <span class="muted">${esc(r.name)}</span></td>
            <td>${r.curr}${Number(r.entryClose).toFixed(2)}</td>
            <td>${r.curr}${Number(r.latestClose).toFixed(2)}</td>
            <td>${r.daysHeld || 0} 天</td>
            <td class="${cls}"><strong>${fmtPct(ret, 2)}</strong></td>
            <td class="muted">${esc(r.detail || "")}</td>
          </tr>
        `;
      })
      .join("");
  }

  // Boot
  if (typeof document !== "undefined" && typeof window !== "undefined" && window.addEventListener) {
    window.addEventListener("DOMContentLoaded", loadDashboardData);
  }
})();
