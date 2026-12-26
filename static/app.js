/* ArthaPrism v2 — Core App Controller (Theme, Router, KPIs, Prism Engine, ⌘K Search) */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const inrFmt = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });

  const CATEGORY_COLORS = {
    Housing: "#0F172A",
    "Food & Groceries": "#059669",
    "Dining & Delivery": "#E11D48",
    Transport: "#1D4ED8",
    Utilities: "#64748B",
    "Investments & SIP": "#10B981",
    Subscriptions: "#D97706",
    Shopping: "#7C3AED",
    Electronics: "#2563EB",
    "Health & Fitness": "#0D9488",
    "Travel & Leisure": "#0284C7",
    Other: "#94A3B8",
  };

  const PRESETS = {
    headphones: {
      item: "Sony WH-1000XM5 headphones",
      price_inr: 24990,
      category: "Electronics",
      merchant: "Amazon India",
      urgency: "low",
      reason: "Saw a 15% festive bank discount. Current wired earphones still work fine; mostly tempted by ANC for metro commute.",
    },
    dinner: {
      item: "Weekend fine dining tasting menu",
      price_inr: 3800,
      category: "Dining & Delivery",
      merchant: "Indiranagar Bistro",
      urgency: "low",
      reason: "Already ordered Swiggy 4 times this week. Friends suggested a new rooftop tasting menu this Saturday.",
    },
    ssd: {
      item: "1TB NVMe SSD for work laptop",
      price_inr: 6499,
      category: "Electronics",
      merchant: "MDComputers",
      urgency: "high",
      reason: "Work laptop storage is 97% full and slowing down client builds every day.",
    },
    sneakers: {
      item: "Limited edition white sneakers",
      price_inr: 11999,
      category: "Shopping",
      merchant: "VegNonVeg",
      urgency: "low",
      reason: "Instagram flash drop. I already own two pairs of everyday sneakers in great condition.",
    },
  };

  const ACTION_META = {
    buy_now: { label: "Buy Now", headline: "Buy Now", sub: "Fits your budget cleanly with low regret risk." },
    wait_30_days: { label: "Wait 30 Days", headline: "Wait 30 Days", sub: "Run a 30-day cooling-off test before spending." },
    buy_cheaper_alt: { label: "Cheaper Alt", headline: "Buy Cheaper Alternative", sub: "Core utility makes sense — trim the price tag." },
    skip_completely: { label: "Skip & Invest", headline: "Skip & Invest Instead", sub: "High impulse risk relative to your surplus." },
  };

  const state = {
    overview: null,
    analytics: null,
    lastEval: null,
    lastEvalTranslated: "",
    activeView: "impulse",
  };

  function fmtINR(val) {
    const n = Math.round(Number(val) || 0);
    return `${n < 0 ? "−" : ""}₹${inrFmt.format(Math.abs(n))}`;
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  let toastTimer = null;
  function toast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 2600);
  }

  async function api(url, options = {}) {
    const res = await fetch(url, options);
    let data = {};
    try {
      data = await res.json();
    } catch {
      data = {};
    }
    if (!res.ok) {
      throw new Error(data.detail || data.error || `Request failed (${res.status})`);
    }
    return data;
  }

  // ── Theme Toggle (Porcelain / Terminal Slate) ─────────────────────────────
  function applyTheme(theme) {
    const t = theme === "slate" ? "slate" : "porcelain";
    document.documentElement.setAttribute("data-theme", t);
    $("themeIcon").textContent = t === "slate" ? "☀" : "☾";
    $("themeLabel").textContent = t === "slate" ? "Porcelain" : "Slate";
    localStorage.setItem("arthaprism_theme", t);
  }

  function initTheme() {
    const saved = localStorage.getItem("arthaprism_theme") || "porcelain";
    applyTheme(saved);
    $("themeToggleBtn").addEventListener("click", () => {
      const next = document.documentElement.getAttribute("data-theme") === "slate" ? "porcelain" : "slate";
      applyTheme(next);
      api("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ theme: next }),
      }).catch(() => {});
      if (window.ArthaStudio?.rerenderCharts) window.ArthaStudio.rerenderCharts();
    });
  }

  // ── Workspace Navigation ──────────────────────────────────────────────────
  function switchView(view) {
    state.activeView = view;
    document.querySelectorAll(".nav-tab").forEach((b) => {
      b.classList.toggle("active", b.dataset.view === view);
    });
    document.querySelectorAll(".workspace").forEach((w) => {
      w.classList.toggle("active", w.id === `view-${view}`);
    });
    if (view === "analytics" && window.ArthaStudio?.loadAnalytics) {
      window.ArthaStudio.loadAnalytics();
    }
    if (view === "ledger" && window.ArthaStudio?.loadExpenses) {
      window.ArthaStudio.loadExpenses();
    }
    if (view === "wealth" && window.ArthaStudio?.renderSimChart) {
      window.ArthaStudio.renderSimChart();
    }
    if (view === "budgets" && window.ArthaStudio?.renderWaterfall) {
      window.ArthaStudio.renderWaterfall();
    }
  }

  // ── Health & Overview Refresh ─────────────────────────────────────────────
  async function checkHealth() {
    try {
      const h = await api("/api/health");
      if (h.sarvam_key_configured) {
        $("healthDot").className = "status-dot ok";
        $("healthText").textContent = "Sarvam AI Ready";
      } else {
        $("healthDot").className = "status-dot warn";
        $("healthText").textContent = "API Key Missing";
      }
    } catch {
      $("healthDot").className = "status-dot err";
      $("healthText").textContent = "Backend Offline";
    }
  }

  async function refreshOverview() {
    try {
      const ov = await api("/api/overview");
      state.overview = ov;
      renderKPIs(ov);
      renderDecisionsHistory(ov.decisions || []);
      populateCategoryDropdowns(ov.categories || []);
      $("evalIncome").value = ov.kpis.monthly_income_inr || 95000;
      $("evalSavings").value = ov.kpis.liquid_savings_inr || 245000;
      updatePriceHints();
      if (window.ArthaStudio?.onOverview) {
        window.ArthaStudio.onOverview(ov);
      }
    } catch (err) {
      toast(`Overview error: ${err.message}`);
    }
  }

  function renderKPIs(ov) {
    const k = ov.kpis;
    $("kpiMonthTag").textContent = ov.current_month;
    $("kpiSurplus").textContent = fmtINR(k.monthly_surplus_inr);
    $("kpiSurplus").className = `kpi-value ${k.monthly_surplus_inr >= 0 ? "positive" : "negative"}`;
    $("kpiSurplusMeta").textContent = `${fmtINR(k.monthly_income_inr)} in − ${fmtINR(k.monthly_spend_inr)} out`;

    $("kpiRate").textContent = `${k.savings_rate_pct.toFixed(1)}%`;
    $("kpiRateTarget").textContent = `GOAL ${fmtINR(k.monthly_savings_goal_inr)}`;
    const rateFill = Math.max(0, Math.min(100, (k.savings_rate_pct / 40) * 100));
    $("kpiRateBar").style.width = `${rateFill}%`;
    $("kpiRateBar").className = `kpi-bar-fill ${k.savings_rate_pct >= 25 ? "ok" : k.savings_rate_pct >= 12 ? "warn" : "err"}`;

    $("kpiSaved").textContent = fmtINR(k.impulse_saved_inr);
    $("kpiSavedCount").textContent = `${k.impulse_saved_count} SAVED`;

    $("kpiSubBurn").textContent = `${fmtINR(k.sub_monthly_burn_inr)}/mo`;
    $("kpiSubLeak").textContent = `${fmtINR(k.sub_annual_leak_inr)}/yr leakage`;
    $("kpiSubActive").textContent = `${k.active_sub_count} ACTIVE`;
    $("navSubCount").textContent = k.active_sub_count;

    $("kpiGoalsAmt").textContent = fmtINR(k.goals_saved_inr);
    $("kpiGoalPct").textContent = `${k.goals_pct}%`;
    $("kpiGoalBar").style.width = `${Math.min(100, k.goals_pct)}%`;

    const overCount = (ov.budgets || []).filter((b) => b.status === "over").length;
    const overBadge = $("navOverBadge");
    overBadge.textContent = overCount;
    overBadge.classList.toggle("hidden", overCount === 0);
  }

  function populateCategoryDropdowns(categories) {
    const filter = $("ledgerCatFilter");
    const addSel = $("expCategory");
    if (filter && filter.options.length <= 1) {
      categories.forEach((c) => {
        const o = document.createElement("option");
        o.value = c;
        o.textContent = c;
        filter.appendChild(o);
      });
    }
    if (addSel && addSel.options.length === 0) {
      categories.forEach((c) => {
        const o = document.createElement("option");
        o.value = c;
        o.textContent = c;
        addSel.appendChild(o);
      });
      addSel.value = "Dining & Delivery";
    }
  }

  function updatePriceHints() {
    const price = Number($("evalPrice").value) || 0;
    const income = Number($("evalIncome").value) || 1;
    const savings = Number($("evalSavings").value) || 0;
    const incPct = (price / income) * 100;
    const pHint = $("priceRatioHint");
    pHint.textContent = `${incPct.toFixed(1)}% of monthly income`;
    pHint.className = `field-hint ${incPct > 25 ? "err" : incPct > 10 ? "warn" : "ok"}`;

    const sHint = $("savingsImpactHint");
    if (savings > 0) {
      const savPct = (price / savings) * 100;
      sHint.textContent = `${savPct.toFixed(1)}% of liquid savings`;
      sHint.className = `field-hint ${savPct > 20 ? "err" : savPct > 8 ? "warn" : "ok"}`;
    } else {
      sHint.textContent = "No buffer set";
      sHint.className = "field-hint err";
    }
  }

  // ── Render Persisted Prism Decisions ──────────────────────────────────────
  function renderDecisionsHistory(decisions) {
    const el = $("decisionsList");
    const savedTotal = decisions
      .filter((d) => d.outcome === "saved" || d.outcome === "deferred")
      .reduce((acc, d) => acc + Number(d.price_inr || 0), 0);
    $("decisionSavedTotal").textContent = `Saved: ${fmtINR(savedTotal)}`;

    if (!decisions.length) {
      el.innerHTML = `<div class="muted-note">No decisions logged yet. Run your first impulse check on the left.</div>`;
      return;
    }
    el.innerHTML = decisions
      .slice(0, 12)
      .map(
        (d) => `
      <div class="decision-item">
        <div class="decision-top">
          <div>
            <div class="decision-name">${esc(d.item)}</div>
            <div class="cell-sub">${esc(d.category)} · Worth it ${Math.round((d.worth_it_prob || 0) * 100)}% · Regret ${esc(d.regret_level)}</div>
          </div>
          <div class="decision-price">${fmtINR(d.price_inr)}</div>
        </div>
        <div class="decision-meta">
          <span class="tag-chip ${esc(d.verdict_action)}">${esc(d.verdict_action.replace(/_/g, " "))}</span>
          <span class="tag-chip ${esc(d.outcome)}">${esc(d.outcome)}</span>
          <div style="margin-left:auto;display:flex;gap:4px;">
            ${d.outcome !== "saved" ? `<button type="button" class="btn btn-outline btn-xs" data-dec-out="saved" data-dec-id="${esc(d.id)}">Save</button>` : ""}
            ${d.outcome !== "deferred" ? `<button type="button" class="btn btn-outline btn-xs" data-dec-out="deferred" data-dec-id="${esc(d.id)}">Defer</button>` : ""}
            <button type="button" class="btn btn-ghost btn-xs" data-dec-del="${esc(d.id)}" title="Delete">✕</button>
          </div>
        </div>
      </div>`
      )
      .join("");

    el.querySelectorAll("[data-dec-out]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api(`/api/decisions/${btn.dataset.decId}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ outcome: btn.dataset.decOut }),
          });
          toast(`Decision marked as ${btn.dataset.decOut}`);
          await refreshOverview();
        } catch (e) {
          toast(e.message);
        }
      });
    });

    el.querySelectorAll("[data-dec-del]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api(`/api/decisions/${btn.dataset.decDel}`, { method: "DELETE" });
          toast("Decision removed");
          await refreshOverview();
        } catch (e) {
          toast(e.message);
        }
      });
    });
  }

  // ── Impulse Evaluation Pipeline ───────────────────────────────────────────
  async function runEvaluate(e) {
    if (e) e.preventDefault();
    const urgencyEl = document.querySelector('input[name="urgency"]:checked');
    const payload = {
      item: $("evalItem").value.trim(),
      price_inr: Number($("evalPrice").value),
      category: $("evalCategory").value,
      merchant: $("evalMerchant").value.trim(),
      monthly_income_inr: Number($("evalIncome").value),
      current_savings_inr: Number($("evalSavings").value),
      urgency: urgencyEl ? urgencyEl.value : "low",
      reason: $("evalReason").value.trim(),
    };
    if (!payload.item || !(payload.price_inr > 0)) return;

    $("evalError").classList.add("hidden");
    $("evalResult").classList.add("hidden");
    $("evalLoading").classList.remove("hidden");
    $("evaluateBtn").disabled = true;
    $("evalBtnText").textContent = "Evaluating with Prism…";

    try {
      const data = await api("/api/evaluate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      state.lastEval = data;
      state.lastEvalTranslated = "";
      renderEvaluation(data);
      $("evalResult").classList.remove("hidden");
      await refreshOverview();
      toast("Prism verdict saved to SQLite");
    } catch (err) {
      $("evalError").textContent = err.message;
      $("evalError").classList.remove("hidden");
    } finally {
      $("evalLoading").classList.add("hidden");
      $("evaluateBtn").disabled = false;
      $("evalBtnText").textContent = "Evaluate with Sarvam Prism";
    }
  }

  function renderProbBars(containerId, probs, labelMap = {}) {
    const html = Object.entries(probs || {})
      .sort((a, b) => b[1] - a[1])
      .map(([k, v]) => {
        const pct = Math.max(0, Math.min(100, v * 100));
        return `
        <div class="prob-row">
          <span class="prob-label" title="${esc(k)}">${esc(labelMap[k] || k.replace(/_/g, " "))}</span>
          <div class="prob-track"><div class="prob-fill ${esc(k)}" style="width:${pct.toFixed(1)}%"></div></div>
          <span class="prob-pct">${pct.toFixed(1)}%</span>
        </div>`;
      })
      .join("");
    $(containerId).innerHTML = html;
  }

  function renderEvaluation(data) {
    const d = data.decisions;
    const choice = d.best_action.choice;
    const meta = ACTION_META[choice] || ACTION_META.wait_30_days;
    const banner = $("verdictBanner");
    banner.className = `verdict-banner ${choice}`;
    $("verdictHeadline").textContent = meta.headline;
    $("verdictSub").textContent = meta.sub;

    const badge = $("prismSourceBadge");
    badge.className = `source-badge ${data.prism_fallback ? "fallback" : "live"}`;
    badge.textContent = data.prism_fallback ? "105B FALLBACK" : "LIVE SARVAM PRISM";

    const fb = $("prismFallbackNote");
    if (data.prism_fallback && data.prism_error) {
      fb.textContent = `Fallback notice: ${data.prism_error}`;
      fb.classList.remove("hidden");
    } else {
      fb.classList.add("hidden");
    }

    const pYes = d.buy_worth_it.yes * 100;
    const pNo = d.buy_worth_it.no * 100;
    $("noulScorePill").textContent = `p(yes) = ${pYes.toFixed(1)}%`;
    $("noulYesBar").style.width = `${pYes.toFixed(1)}%`;
    $("noulNoBar").style.width = `${pNo.toFixed(1)}%`;
    $("noulYesText").textContent = `Yes: ${pYes.toFixed(1)}%`;
    $("noulNoText").textContent = `No: ${pNo.toFixed(1)}%`;

    $("choiceConfPill").textContent = `confidence ${(d.best_action.confidence * 100).toFixed(0)}%`;
    renderProbBars("choiceBars", d.best_action.probabilities, {
      buy_now: "Buy Now",
      wait_30_days: "Wait 30 Days",
      buy_cheaper_alt: "Cheaper Alt",
      skip_completely: "Skip & Invest",
    });

    $("scoreSummaryPill").textContent = `${d.regret_risk.score.toFixed(2)} / 3.0 (${d.regret_risk.top_label.replace(/_/g, " ")})`;
    renderProbBars("scoreBars", d.regret_risk.probabilities, {
      low: "Low Regret",
      moderate: "Moderate",
      high: "High Regret",
      very_high: "Very High",
    });

    const o = data.opportunity_cost;
    $("opp12m").textContent = fmtINR(o.fv_12m_inr);
    $("opp12mGain").textContent = `+${fmtINR(o.gain_12m_inr)} gain`;
    $("opp5y").textContent = fmtINR(o.fv_5y_inr);
    $("opp5yGain").textContent = `+${fmtINR(o.gain_5y_inr)} gain`;
    $("oppHours").textContent = `${o.work_hours} hrs`;
    $("oppEmi").textContent = `${fmtINR(o.emi_6m_inr)}/mo`;
    $("oppIncomePct").textContent = `${o.income_pct}% of income`;

    const adv = data.advice || {};
    $("adviceSummary").textContent = adv.summary || "";
    $("altGrid").innerHTML = (adv.alternatives || [])
      .map(
        (a) => `
      <div class="alt-card">
        <div class="alt-name">${esc(a.name)}</div>
        <div class="alt-price">${esc(a.price_range_inr || "")}</div>
        <div class="alt-reason">${esc(a.reason || "")}</div>
      </div>`
      )
      .join("") || `<div class="muted-note">No cheaper alternatives returned.</div>`;

    $("adviceTips").innerHTML = (adv.tips || []).map((t) => `<li>${esc(t)}</li>`).join("");
    $("evalTranslated").classList.add("hidden");
    $("evalAudio").classList.add("hidden");
    $("rawPrismJson").textContent = JSON.stringify(data.raw_prism || data.decisions, null, 2);
  }

  async function commitCurrentDecision(outcome, logExpense = false) {
    if (!state.lastEval?.decision_id) {
      toast("Run an evaluation first");
      return;
    }
    try {
      await api(`/api/decisions/${state.lastEval.decision_id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ outcome, log_expense: logExpense }),
      });
      toast(outcome === "bought" ? "Marked bought & logged to Expense Ledger!" : `Committed as ${outcome}!`);
      await refreshOverview();
    } catch (e) {
      toast(e.message);
    }
  }

  async function translateEvalSummary() {
    if (!state.lastEval) return;
    const text = state.lastEval.advice?.family_summary || state.lastEval.advice?.summary || "";
    const target = $("evalLangSelect").value;
    $("evalTranslateBtn").disabled = true;
    try {
      const res = await api("/api/translate-summary", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, target_language_code: target }),
      });
      state.lastEvalTranslated = res.translated_text;
      $("evalTranslated").textContent = res.translated_text;
      $("evalTranslated").classList.remove("hidden");
    } catch (e) {
      toast(e.message);
    } finally {
      $("evalTranslateBtn").disabled = false;
    }
  }

  async function speakEvalSummary() {
    if (!state.lastEval) return;
    const lang = $("evalLangSelect").value;
    if (!state.lastEvalTranslated) {
      await translateEvalSummary();
    }
    const text = state.lastEvalTranslated || state.lastEval.advice?.family_summary || state.lastEval.advice?.summary;
    if (!text) return;
    $("evalSpeakBtn").disabled = true;
    try {
      const res = await api("/api/tts", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, language_code: lang, speaker: "priya" }),
      });
      const audio = $("evalAudio");
      audio.src = `data:audio/wav;base64,${res.audio_base64}`;
      audio.classList.remove("hidden");
      audio.play().catch(() => {});
      toast(res.cache_hit ? "Playing cached Bulbul WAV" : "Generated Bulbul v3 audio");
    } catch (e) {
      toast(e.message);
    } finally {
      $("evalSpeakBtn").disabled = false;
    }
  }

  // ── ⌘K Command Palette (FTS5 Search) ──────────────────────────────────────
  let cmdTimer = null;
  function openCmd() {
    $("cmdOverlay").classList.remove("hidden");
    $("cmdInput").value = "";
    $("cmdInput").focus();
    renderCmdDefaults();
  }
  function closeCmd() {
    $("cmdOverlay").classList.add("hidden");
  }
  function renderCmdDefaults() {
    const views = [
      { view: "impulse", title: "Impulse Prism Engine", sub: "Run Sarvam Prism buy/wait/skip verdict" },
      { view: "ledger", title: "Expense Ledger & Import", sub: "Filter transactions or import bank CSV" },
      { view: "budgets", title: "Budgets & Goals Waterfall", sub: "Manage category limits & savings targets" },
      { view: "subs", title: "Subscription Radar", sub: "Audit recurring bills with Prism" },
      { view: "wealth", title: "Wealth Lab & Ask Artha RAG", sub: "SIP/EMI simulator & FTS5 copilot" },
      { view: "analytics", title: "Cashflow Analytics", sub: "Monthly bars, donut & 16-week heatmap" },
    ];
    $("cmdResults").innerHTML = views
      .map(
        (v) => `
      <button type="button" class="cmd-item" data-jump="${v.view}">
        <div>
          <div class="cmd-item-title">${esc(v.title)}</div>
          <div class="cmd-item-sub">${esc(v.sub)}</div>
        </div>
        <span class="tag-chip">workspace</span>
      </button>`
      )
      .join("");
    $("cmdResults").querySelectorAll("[data-jump]").forEach((b) => {
      b.addEventListener("click", () => {
        switchView(b.dataset.jump);
        closeCmd();
      });
    });
  }

  function handleCmdSearch(q) {
    clearTimeout(cmdTimer);
    if (!q.trim()) {
      renderCmdDefaults();
      return;
    }
    cmdTimer = setTimeout(async () => {
      try {
        const res = await api(`/api/search?q=${encodeURIComponent(q)}&limit=14`);
        if (!res.results.length) {
          $("cmdResults").innerHTML = `<div class="muted-note" style="padding:12px;">No matching SQLite records for "${esc(q)}".</div>`;
          return;
        }
        $("cmdResults").innerHTML = res.results
          .map(
            (r) => `
          <button type="button" class="cmd-item" data-etype="${esc(r.entity_type)}">
            <div>
              <div class="cmd-item-title">${esc(r.title)}</div>
              <div class="cmd-item-sub">${esc(r.subtitle)}</div>
            </div>
            <span class="tag-chip">${esc(r.entity_type)}</span>
          </button>`
          )
          .join("");
        $("cmdResults").querySelectorAll("[data-etype]").forEach((b) => {
          b.addEventListener("click", () => {
            const t = b.dataset.etype;
            switchView(t === "expense" ? "ledger" : t === "subscription" ? "subs" : t === "goal" ? "budgets" : "impulse");
            closeCmd();
          });
        });
      } catch {
        // ignore transient search error
      }
    }, 180);
  }

  // Expose shared helpers for studio.js
  window.ArthaApp = {
    $,
    api,
    esc,
    fmtINR,
    toast,
    refreshOverview,
    switchView,
    CATEGORY_COLORS,
    getState: () => state,
  };

  // ── Bootstrap ─────────────────────────────────────────────────────────────
  document.addEventListener("DOMContentLoaded", () => {
    initTheme();
    checkHealth();
    refreshOverview();

    document.querySelectorAll(".nav-tab").forEach((b) => {
      b.addEventListener("click", () => switchView(b.dataset.view));
    });

    document.querySelectorAll("[data-preset]").forEach((b) => {
      b.addEventListener("click", () => {
        const p = PRESETS[b.dataset.preset];
        if (!p) return;
        $("evalItem").value = p.item;
        $("evalPrice").value = p.price_inr;
        $("evalCategory").value = p.category;
        $("evalMerchant").value = p.merchant;
        $("evalReason").value = p.reason;
        const radio = document.querySelector(`input[name="urgency"][value="${p.urgency}"]`);
        if (radio) radio.checked = true;
        updatePriceHints();
      });
    });

    ["evalPrice", "evalIncome", "evalSavings"].forEach((id) => {
      $(id).addEventListener("input", updatePriceHints);
    });

    $("evaluateForm").addEventListener("submit", runEvaluate);
    $("evaluateForm").addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") runEvaluate(e);
    });

    $("commitSavedBtn").addEventListener("click", () => commitCurrentDecision("saved"));
    $("commitDeferBtn").addEventListener("click", () => commitCurrentDecision("deferred"));
    $("commitBoughtBtn").addEventListener("click", () => commitCurrentDecision("bought", true));
    $("evalTranslateBtn").addEventListener("click", translateEvalSummary);
    $("evalSpeakBtn").addEventListener("click", speakEvalSummary);

    // Command Palette
    $("openCmdBtn").addEventListener("click", openCmd);
    $("cmdOverlay").addEventListener("click", (e) => {
      if (e.target === $("cmdOverlay")) closeCmd();
    });
    $("cmdInput").addEventListener("input", (e) => handleCmdSearch(e.target.value));
    document.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        openCmd();
      } else if (e.key === "Escape") {
        closeCmd();
      }
    });

    if (window.ArthaStudio?.init) {
      window.ArthaStudio.init();
    }
  });
})();
