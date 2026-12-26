/* ArthaPrism v2 — Modular Studio Workspaces (Ledger, Budgets, Subs, Wealth Lab, RAG, Analytics) */
(() => {
  "use strict";

  const A = () => window.ArthaApp;
  let lastAnalytics = null;
  let latestSimData = null;

  // ── 1. Ledger & Statement Importer ────────────────────────────────────────
  async function loadExpenses() {
    const { $, api, esc, fmtINR } = A();
    const params = new URLSearchParams();
    const cat = $("ledgerCatFilter").value;
    const nec = $("ledgerNecFilter").value;
    const month = $("ledgerMonthFilter").value;
    const q = $("ledgerSearch").value.trim();
    if (cat && cat !== "all") params.set("category", cat);
    if (nec && nec !== "all") params.set("necessity", nec);
    if (month) params.set("month", month);
    if (q) params.set("search", q);

    try {
      const res = await api(`/api/expenses?${params.toString()}`);
      const rows = res.expenses || [];
      const sum = rows.reduce((s, r) => s + Number(r.amount_inr || 0), 0);
      $("ledgerMeta").textContent = `${rows.length} transactions · Total ${fmtINR(sum)}`;
      $("ledgerBody").innerHTML =
        rows
          .map(
            (r) => `
          <tr>
            <td class="mono" style="white-space:nowrap;">${esc(r.expense_date)}</td>
            <td>
              <div style="font-weight:500;">${esc(r.label)}</div>
              <div class="cell-sub">${esc(r.merchant || r.note || "")}</div>
            </td>
            <td><span class="tag-chip">${esc(r.category)}</span></td>
            <td><span class="tag-chip ${esc(r.necessity)}">${esc(r.necessity)}</span></td>
            <td class="right mono" style="font-weight:600;">${fmtINR(r.amount_inr)}</td>
            <td><button type="button" class="btn btn-ghost btn-xs" data-del-exp="${esc(r.id)}" title="Delete">✕</button></td>
          </tr>`
          )
          .join("") || `<tr><td colspan="6" style="text-align:center;color:var(--muted);padding:20px;">No matching transactions.</td></tr>`;

      $("ledgerBody").querySelectorAll("[data-del-exp]").forEach((b) => {
        b.addEventListener("click", async () => {
          try {
            await api(`/api/expenses/${b.dataset.delExp}`, { method: "DELETE" });
            A().toast("Transaction deleted");
            await Promise.all([loadExpenses(), A().refreshOverview()]);
          } catch (e) {
            A().toast(e.message);
          }
        });
      });
    } catch (e) {
      A().toast(e.message);
    }
  }

  function renderNecessitySplit(ov) {
    const { $, fmtINR } = A();
    const s = ov.necessity_split || { need: 0, want: 0, invest: 0 };
    const total = Math.max(1, (s.need || 0) + (s.want || 0) + (s.invest || 0));
    const pNeed = ((s.need || 0) / total) * 100;
    const pWant = ((s.want || 0) / total) * 100;
    const pInv = ((s.invest || 0) / total) * 100;
    $("necessityBar").innerHTML = `
      <div class="alloc-seg need" style="width:${pNeed.toFixed(1)}%" title="Need: ${fmtINR(s.need)}"></div>
      <div class="alloc-seg want" style="width:${pWant.toFixed(1)}%" title="Want: ${fmtINR(s.want)}"></div>
      <div class="alloc-seg invest" style="width:${pInv.toFixed(1)}%" title="Invest: ${fmtINR(s.invest)}"></div>
    `;
    $("necessityLegend").innerHTML = `
      <span style="color:var(--primary);">● Need ${fmtINR(s.need)} (${pNeed.toFixed(0)}%)</span>
      <span style="color:var(--rose);">● Want ${fmtINR(s.want)} (${pWant.toFixed(0)}%)</span>
      <span style="color:var(--emerald);">● Invest ${fmtINR(s.invest)} (${pInv.toFixed(0)}%)</span>
    `;
  }

  async function handleStatementUpload(file) {
    if (!file) return;
    const { $, esc } = A();
    const box = $("importStatus");
    box.classList.remove("hidden");
    box.innerHTML = `Processing <strong>${esc(file.name)}</strong>…`;
    const fd = new FormData();
    fd.append("file", file);
    fd.append("commit", "true");
    try {
      const res = await fetch("/api/import/statement", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || data.detail || "Upload failed");
      if (data.kind === "csv_statement") {
        box.innerHTML = `<strong>✓ Imported ${data.imported_count} of ${data.parsed_count} rows</strong> from ${esc(data.filename)} into SQLite &amp; FTS5!`;
        await Promise.all([loadExpenses(), A().refreshOverview()]);
        A().toast(`Imported ${data.imported_count} transactions`);
      } else {
        box.innerHTML = `<strong>Document AI:</strong> ${esc(data.message || "Ready.")}`;
      }
    } catch (e) {
      box.innerHTML = `<span style="color:var(--rose);">Error: ${esc(e.message)}</span>`;
    }
  }

  // ── 2. Budgets & Goals Waterfall ──────────────────────────────────────────
  function renderWaterfall() {
    const ov = A().getState().overview;
    if (!ov) return;
    const { $, fmtINR } = A();
    const k = ov.kpis;
    const income = Math.max(1, k.monthly_income_inr);
    const items = [
      { label: "Income", val: income, start: 0, color: "#1D4ED8" },
      { label: "Living", val: -k.monthly_spend_inr, start: income, color: "#E11D48" },
      { label: "SIP Inv.", val: -k.monthly_invested_inr, start: Math.max(0, income - k.monthly_spend_inr), color: "#059669" },
      { label: "Cash Left", val: income - k.monthly_spend_inr - k.monthly_invested_inr, start: 0, color: "#0F172A" },
    ];
    $("waterfallRatioPill").textContent = `${k.savings_rate_pct}% saved`;

    const W = 540, H = 200, padL = 56, padR = 16, padT = 22, padB = 34;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const maxV = Math.max(income * 1.05, 1000);
    const yOf = (v) => padT + plotH - (Math.max(0, v) / maxV) * plotH;
    const step = plotW / items.length;
    const barW = step * 0.56;

    const bars = items
      .map((it, i) => {
        const x = padL + i * step + (step - barW) / 2;
        const y1 = it.val >= 0 ? yOf(it.start + it.val) : yOf(it.start);
        const y2 = it.val >= 0 ? yOf(it.start) : yOf(it.start + it.val);
        const bh = Math.max(4, Math.abs(y2 - y1));
        const fill = it.label === "Cash Left" ? "var(--ink)" : it.color;
        return `
          <rect x="${x.toFixed(1)}" y="${Math.min(y1, y2).toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="4" fill="${fill}" opacity="0.9"/>
          <text x="${(x + barW / 2).toFixed(1)}" y="${(Math.min(y1, y2) - 6).toFixed(1)}" text-anchor="middle" font-size="10.5" font-family="IBM Plex Mono" fill="var(--ink)">${fmtINR(Math.abs(it.val))}</text>
          <text x="${(x + barW / 2).toFixed(1)}" y="${H - 12}" text-anchor="middle" font-size="11" font-family="IBM Plex Sans" fill="var(--muted)">${it.label}</text>
        `;
      })
      .join("");

    $("waterfallChart").innerHTML = `
      <svg viewBox="0 0 ${W} ${H}">
        <line x1="${padL}" y1="${padT + plotH}" x2="${W - padR}" y2="${padT + plotH}" stroke="var(--border-strong)" stroke-width="1"/>
        ${[0, 0.5, 1]
          .map((t) => {
            const y = padT + plotH * (1 - t);
            return `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="var(--border)" stroke-dasharray="3 3"/>
                    <text x="${padL - 6}" y="${y + 4}" text-anchor="end" font-size="9.5" font-family="IBM Plex Mono" fill="var(--muted)">₹${Math.round((maxV * t) / 1000)}k</text>`;
          })
          .join("")}
        ${bars}
      </svg>`;
  }

  function renderBudgets(budgets) {
    const { $, api, esc, fmtINR } = A();
    $("budgetsList").innerHTML = (budgets || [])
      .map(
        (b) => `
      <div class="budget-row">
        <div class="budget-top">
          <div class="budget-cat">
            <span>${esc(b.category)}</span>
            ${b.status === "over" ? `<span class="tag-chip over">over</span>` : b.status === "warn" ? `<span class="tag-chip warn">${b.pct}%</span>` : ""}
          </div>
          <div class="budget-nums">
            <span>${fmtINR(b.spent_inr)} /</span>
            <input type="number" class="budget-edit-input" min="0" step="500" value="${b.limit_inr}" data-budget-cat="${esc(b.category)}" title="Press Enter or blur to save limit"/>
          </div>
        </div>
        <div class="progress-track">
          <div class="progress-fill ${esc(b.status)}" style="width:${Math.min(100, b.pct).toFixed(1)}%"></div>
        </div>
      </div>`
      )
      .join("");

    $("budgetsList").querySelectorAll("[data-budget-cat]").forEach((inp) => {
      inp.addEventListener("change", async () => {
        try {
          await api(`/api/budgets/${encodeURIComponent(inp.dataset.budgetCat)}`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ limit_inr: Number(inp.value) || 0 }),
          });
          A().toast(`Updated ${inp.dataset.budgetCat} limit`);
          await A().refreshOverview();
        } catch (e) {
          A().toast(e.message);
        }
      });
    });
  }

  function renderGoals(goals) {
    const { $, api, esc, fmtINR } = A();
    $("goalsList").innerHTML = (goals || [])
      .map((g) => {
        const pct = g.target_inr > 0 ? Math.min(100, (g.saved_inr / g.target_inr) * 100) : 0;
        return `
        <div class="goal-card">
          <div class="goal-top">
            <div>
              <div class="goal-name">${esc(g.name)}</div>
              <div class="cell-sub">${esc(g.priority.toUpperCase())} ${g.target_date ? `· Due ${esc(g.target_date)}` : ""}</div>
            </div>
            <div class="mono" style="font-size:11.5px;font-weight:600;">${pct.toFixed(0)}%</div>
          </div>
          <div class="progress-track" style="margin-bottom:5px;">
            <div class="progress-fill" style="width:${pct.toFixed(1)}%;background:${esc(g.color || "var(--primary)")};"></div>
          </div>
          <div class="cell-sub mono">${fmtINR(g.saved_inr)} saved of ${fmtINR(g.target_inr)}</div>
          <div class="goal-actions">
            <button type="button" class="btn btn-emerald btn-xs" data-goal-add="${esc(g.id)}" data-goal-cur="${g.saved_inr}">+₹2,500</button>
            <button type="button" class="btn btn-outline btn-xs" data-goal-add10="${esc(g.id)}" data-goal-cur="${g.saved_inr}">+₹10,000</button>
            <button type="button" class="btn btn-ghost btn-xs" style="margin-left:auto;" data-goal-del="${esc(g.id)}" title="Delete">✕</button>
          </div>
        </div>`;
      })
      .join("");

    const wireAdd = (sel, inc) => {
      $("goalsList").querySelectorAll(sel).forEach((b) => {
        b.addEventListener("click", async () => {
          const gid = b.dataset.goalAdd || b.dataset.goalAdd10;
          const next = Number(b.dataset.goalCur) + inc;
          try {
            await api(`/api/goals/${gid}`, {
              method: "PATCH",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ saved_inr: next }),
            });
            A().toast(`Added ${fmtINR(inc)} to goal`);
            await A().refreshOverview();
          } catch (e) {
            A().toast(e.message);
          }
        });
      });
    };
    wireAdd("[data-goal-add]", 2500);
    wireAdd("[data-goal-add10]", 10000);

    $("goalsList").querySelectorAll("[data-goal-del]").forEach((b) => {
      b.addEventListener("click", async () => {
        try {
          await api(`/api/goals/${b.dataset.goalDel}`, { method: "DELETE" });
          A().toast("Goal deleted");
          await A().refreshOverview();
        } catch (e) {
          A().toast(e.message);
        }
      });
    });
  }

  function renderIncome(streams, totalMonthly) {
    const { $, api, esc, fmtINR } = A();
    $("incomeTotalPill").textContent = `${fmtINR(totalMonthly)}/mo`;
    $("incomeList").innerHTML = (streams || [])
      .map(
        (s) => `
      <div class="income-row">
        <div>
          <div style="font-size:12.5px;font-weight:600;">${esc(s.name)}</div>
          <div class="cell-sub">${esc(s.frequency)} · ${esc(s.stream_type)}</div>
        </div>
        <div style="display:flex;align-items:center;gap:8px;">
          <span class="mono" style="font-weight:600;color:var(--emerald);">${fmtINR(s.amount_inr)}</span>
          <button type="button" class="btn btn-ghost btn-xs" data-inc-del="${esc(s.id)}">✕</button>
        </div>
      </div>`
      )
      .join("");
    $("incomeList").querySelectorAll("[data-inc-del]").forEach((b) => {
      b.addEventListener("click", async () => {
        try {
          await api(`/api/income/${b.dataset.incDel}`, { method: "DELETE" });
          A().toast("Income stream deleted");
          await A().refreshOverview();
        } catch (e) {
          A().toast(e.message);
        }
      });
    });
  }

  async function runOptimizer() {
    const { $, api, esc, fmtINR } = A();
    $("optPlaceholder").classList.add("hidden");
    $("optError").classList.add("hidden");
    $("optResult").classList.add("hidden");
    $("optLoading").classList.remove("hidden");
    $("optimizeBtn").disabled = true;
    try {
      const res = await api("/api/optimize", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      $("optMonthlySave").textContent = fmtINR(res.total_monthly_saving_inr);
      $("optNewRate").textContent = `${res.new_savings_rate_pct}%`;
      $("optAnnualSave").textContent = fmtINR(res.annual_saving_inr);
      $("optHeadline").textContent = res.headline;
      $("optCutsList").innerHTML = (res.cuts || [])
        .map(
          (c) => `
        <div class="cut-card">
          <div class="cut-top">
            <span>${esc(c.label)} <span class="tag-chip">${esc(c.effort)}</span></span>
            <span class="cut-saving">−${fmtINR(c.saving_inr)}/mo</span>
          </div>
          <div class="cut-tip">${esc(c.tip)}</div>
        </div>`
        )
        .join("");
      $("optResult").classList.remove("hidden");
    } catch (e) {
      $("optError").textContent = e.message;
      $("optError").classList.remove("hidden");
    } finally {
      $("optLoading").classList.add("hidden");
      $("optimizeBtn").disabled = false;
    }
  }

  // ── 3. Subscription Radar + 1-Click Prism Audit ───────────────────────────
  function renderSubscriptions(ov) {
    const { $, api, esc, fmtINR } = A();
    const subs = ov.subscriptions || [];
    const active = subs.filter((s) => s.status === "active");
    const paused = subs.filter((s) => s.status !== "active");
    $("subBurnBig").textContent = `${fmtINR(ov.kpis.sub_monthly_burn_inr)}/mo`;
    $("subLeakBig").textContent = `${fmtINR(ov.kpis.sub_annual_leak_inr)}/yr`;
    $("subCountBig").textContent = `${active.length} / ${paused.length}`;

    $("subsList").innerHTML = subs
      .map((s) => {
        const audit = s.last_audit || {};
        const dec = audit.decisions;
        const keepPct = dec?.keep_worth_it ? Math.round(dec.keep_worth_it.yes * 100) : null;
        const act = dec?.action?.choice;
        return `
        <div class="sub-card ${esc(s.status)}">
          <div class="sub-head">
            <div>
              <div class="sub-title">${esc(s.name)}</div>
              <div class="sub-cycle">${esc(s.cycle)} · ${fmtINR(s.monthly_equiv_inr)}/mo · Value ${s.value_score}/5</div>
            </div>
            <div>
              <div class="sub-price">${fmtINR(s.amount_inr)}</div>
              <div class="sub-cycle right">${fmtINR(s.annual_cost_inr)}/yr</div>
            </div>
          </div>
          <div class="cell-sub">${esc(s.note || "No usage note")}</div>
          ${
            act
              ? `<div class="sub-audit-box">
                   <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;">
                     <span class="tag-chip ${esc(act)}">Prism: ${esc(act)}</span>
                     <span class="mono">Keep ${keepPct}%</span>
                   </div>
                   <div class="muted-note">${esc(audit.rationale || "")}</div>
                 </div>`
              : ""
          }
          <div class="sub-actions">
            <button type="button" class="btn btn-primary btn-xs" data-sub-audit="${esc(s.id)}">Audit with Prism</button>
            <button type="button" class="btn btn-outline btn-xs" data-sub-status="${esc(s.id)}" data-next-status="${s.status === "active" ? "paused" : "active"}">${s.status === "active" ? "Pause" : "Resume"}</button>
            <button type="button" class="btn btn-ghost btn-xs" style="margin-left:auto;" data-sub-del="${esc(s.id)}">✕</button>
          </div>
        </div>`;
      })
      .join("");

    $("subsList").querySelectorAll("[data-sub-audit]").forEach((b) => {
      b.addEventListener("click", async () => {
        b.disabled = true;
        b.textContent = "Auditing…";
        try {
          await api(`/api/subscriptions/${b.dataset.subAudit}/audit`, { method: "POST" });
          A().toast("Prism subscription audit saved!");
          await A().refreshOverview();
        } catch (e) {
          A().toast(e.message);
          b.disabled = false;
          b.textContent = "Audit with Prism";
        }
      });
    });

    $("subsList").querySelectorAll("[data-sub-status]").forEach((b) => {
      b.addEventListener("click", async () => {
        try {
          await api(`/api/subscriptions/${b.dataset.subStatus}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ status: b.dataset.nextStatus }),
          });
          A().toast(`Subscription ${b.dataset.nextStatus}`);
          await A().refreshOverview();
        } catch (e) {
          A().toast(e.message);
        }
      });
    });

    $("subsList").querySelectorAll("[data-sub-del]").forEach((b) => {
      b.addEventListener("click", async () => {
        try {
          await api(`/api/subscriptions/${b.dataset.subDel}`, { method: "DELETE" });
          A().toast("Subscription removed");
          await A().refreshOverview();
        } catch (e) {
          A().toast(e.message);
        }
      });
    });
  }

  // ── 4. Wealth Lab (EMI vs Cash vs SIP SVG) + Ask Artha RAG ────────────────
  function renderSimChart() {
    const { $, fmtINR } = A();
    const price = Number($("simPrice").value);
    const months = Number($("simTenure").value);
    const emiRate = Number($("simRate").value);
    const sipRate = Number($("simSip").value);
    const years = Number($("simYears").value);

    $("simPriceLbl").textContent = fmtINR(price);
    $("simTenureLbl").textContent = `${months} mo`;
    $("simRateLbl").textContent = `${emiRate.toFixed(1)}%`;
    $("simSipLbl").textContent = `${sipRate.toFixed(1)}%`;
    $("simYearsLbl").textContent = `${years} yrs`;

    const rEmi = emiRate / 100 / 12;
    const rSip = sipRate / 100 / 12;
    const emi = rEmi > 0 ? (price * rEmi * Math.pow(1 + rEmi, months)) / (Math.pow(1 + rEmi, months) - 1) : price / months;
    const intPaid = Math.max(0, emi * months - price);

    const pts = [];
    let balSkip = price;
    let balEmiInv = price;
    const totalM = years * 12;
    for (let m = 0; m <= totalM; m++) {
      if (m > 0) {
        balSkip *= 1 + rSip;
        balEmiInv *= 1 + rSip;
        if (m <= months) balEmiInv -= emi;
      }
      if (m % 6 === 0 || m === totalM) {
        pts.push({ m, skip: Math.max(0, balSkip), emiNet: Math.max(0, balEmiInv) });
      }
    }

    $("simOutEmi").textContent = `${fmtINR(emi)}/mo`;
    $("simOutInt").textContent = `Interest: ${fmtINR(intPaid)}`;
    $("simOutCash").textContent = fmtINR(balSkip);
    $("simOutArb").textContent = fmtINR(Math.max(0, balEmiInv));
    $("simOutSkip").textContent = fmtINR(balSkip);

    const W = 560, H = 200, padL = 58, padR = 18, padT = 18, padB = 30;
    const pW = W - padL - padR;
    const pH = H - padT - padB;
    const maxY = Math.max(balSkip * 1.08, price * 1.2);
    const xOf = (m) => padL + (m / totalM) * pW;
    const yOf = (v) => padT + pH - (v / maxY) * pH;

    const skipPath = pts.map((p, i) => `${i === 0 ? "M" : "L"}${xOf(p.m).toFixed(1)},${yOf(p.skip).toFixed(1)}`).join(" ");
    const emiPath = pts.map((p, i) => `${i === 0 ? "M" : "L"}${xOf(p.m).toFixed(1)},${yOf(p.emiNet).toFixed(1)}`).join(" ");
    const skipArea = `${skipPath} L${xOf(totalM).toFixed(1)},${padT + pH} L${padL},${padT + pH} Z`;

    $("simChartWrap").innerHTML = `
      <svg viewBox="0 0 ${W} ${H}">
        ${[0, 0.5, 1]
          .map((t) => {
            const y = padT + pH * (1 - t);
            return `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="var(--border)" stroke-dasharray="3 3"/>
                    <text x="${padL - 6}" y="${y + 4}" text-anchor="end" font-size="9.5" font-family="IBM Plex Mono" fill="var(--muted)">₹${Math.round((maxY * t) / 1000)}k</text>`;
          })
          .join("")}
        <path d="${skipArea}" fill="var(--emerald)" opacity="0.10"/>
        <path d="${skipPath}" fill="none" stroke="var(--emerald)" stroke-width="2.5"/>
        <path d="${emiPath}" fill="none" stroke="var(--primary)" stroke-width="2.2" stroke-dasharray="5 3"/>
        <line x1="${padL}" y1="${padT + pH}" x2="${W - padR}" y2="${padT + pH}" stroke="var(--border-strong)"/>
        <text x="${padL}" y="${H - 10}" font-size="10" font-family="IBM Plex Mono" fill="var(--muted)">Now</text>
        <text x="${W - padR}" y="${H - 10}" text-anchor="end" font-size="10" font-family="IBM Plex Mono" fill="var(--muted)">Year ${years}</text>
        <text x="${padL + 6}" y="${padT + 12}" font-size="10" font-family="IBM Plex Mono" fill="var(--emerald)">— Skip &amp; SIP</text>
        <text x="${padL + 106}" y="${padT + 12}" font-size="10" font-family="IBM Plex Mono" fill="var(--primary)">-- EMI + Invest</text>
      </svg>`;
    latestSimData = { price_inr: price, emi_months: months, emi_interest_pct: emiRate, sip_return_pct: sipRate, horizon_years: years, item_name: $("simItem").value.trim() || "Planned Purchase" };
  }

  async function explainSim() {
    if (!latestSimData) renderSimChart();
    const { $, api } = A();
    $("simExplainBtn").disabled = true;
    $("simExplainBtn").textContent = "Thinking…";
    try {
      const res = await api("/api/simulate/explain", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(latestSimData),
      });
      $("simExplainText").textContent = res.explanation;
      $("simExplainBox").classList.remove("hidden");
    } catch (e) {
      A().toast(e.message);
    } finally {
      $("simExplainBtn").disabled = false;
      $("simExplainBtn").textContent = "Explain with 105B";
    }
  }

  async function generateFamilyReport() {
    const { $, api } = A();
    $("genFamilyReportBtn").disabled = true;
    $("genFamilyReportBtn").textContent = "Generating…";
    try {
      const res = await api("/api/report/family-summary", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          target_language_code: $("familyLangSelect").value,
          speaker: $("familySpeakerSelect").value,
          include_audio: true,
        }),
      });
      $("familyReportTranslated").textContent = res.translation?.translated_text || res.english_summary;
      $("familyReportMeta").textContent = `Model: ${res.translation?.model || "mayura:v1"}${res.audio?.cache_hit ? " · Bulbul WAV cache hit" : res.audio?.audio_base64 ? " · Bulbul v3 synthesized" : ""}`;
      const audio = $("familyReportAudio");
      if (res.audio?.audio_base64) {
        audio.src = `data:audio/wav;base64,${res.audio.audio_base64}`;
        audio.classList.remove("hidden");
      } else {
        audio.classList.add("hidden");
      }
      $("familyReportOut").classList.remove("hidden");
    } catch (e) {
      A().toast(e.message);
    } finally {
      $("genFamilyReportBtn").disabled = false;
      $("genFamilyReportBtn").textContent = "Generate & Speak";
    }
  }

  async function askArtha(qText) {
    const { $, api, esc } = A();
    const q = (qText || $("ragInput").value).trim();
    if (!q) return;
    $("ragInput").value = "";
    const thread = $("ragThread");
    thread.insertAdjacentHTML("beforeend", `<div class="rag-msg user"><div class="rag-msg-head">You</div><p>${esc(q)}</p></div>`);
    const thinkingId = `rag_t_${Date.now()}`;
    thread.insertAdjacentHTML("beforeend", `<div class="rag-msg assistant" id="${thinkingId}"><div class="rag-msg-head">Artha · Searching money_fts…</div><p>Retrieving SQLite records &amp; synthesizing…</p></div>`);
    thread.scrollTop = thread.scrollHeight;
    $("ragSendBtn").disabled = true;
    try {
      const res = await api("/api/ask-artha", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: q }),
      });
      const cites = (res.citations || [])
        .map((c) => `<span class="cite-chip" title="${esc(c.subtitle)}">[${c.index}] ${esc(c.title)}</span>`)
        .join("");
      $(thinkingId).innerHTML = `
        <div class="rag-msg-head">Artha · SQLite FTS5 + 105B</div>
        <p>${esc(res.answer)}</p>
        ${cites ? `<div class="citations-list">${cites}</div>` : ""}
      `;
    } catch (e) {
      $(thinkingId).innerHTML = `<div class="rag-msg-head">Error</div><p style="color:var(--rose);">${esc(e.message)}</p>`;
    } finally {
      $("ragSendBtn").disabled = false;
      thread.scrollTop = thread.scrollHeight;
    }
  }

  // ── 5. Cashflow Analytics (Monthly Bars, Donut, 16-Wk Heatmap) ────────────
  async function loadAnalytics() {
    try {
      lastAnalytics = await A().api("/api/analytics");
      renderAnalytics(lastAnalytics);
    } catch (e) {
      A().toast(e.message);
    }
  }

  function renderAnalytics(an) {
    if (!an) return;
    const { $, esc, fmtINR, CATEGORY_COLORS } = A();
    $("anTxCount").textContent = `${an.total_transactions} txns`;
    $("noWantBadge").textContent = `${an.no_want_days_90d} zero-want days`;

    // Monthly Income vs Spend SVG Bar Chart
    const series = an.monthly_series || [];
    const W = 540, H = 200, padL = 56, padR = 16, padT = 18, padB = 30;
    const pW = W - padL - padR, pH = H - padT - padB;
    const maxV = Math.max(...series.flatMap((m) => [m.income_inr, m.spend_inr]), 1000) * 1.1;
    const step = pW / Math.max(series.length, 1);
    const bw = Math.min(28, step * 0.28);
    const bars = series
      .map((m, i) => {
        const cx = padL + i * step + step / 2;
        const hInc = (m.income_inr / maxV) * pH;
        const hSp = (m.spend_inr / maxV) * pH;
        return `
          <rect x="${(cx - bw - 2).toFixed(1)}" y="${(padT + pH - hInc).toFixed(1)}" width="${bw}" height="${hInc.toFixed(1)}" rx="3" fill="var(--emerald)" opacity="0.88"/>
          <rect x="${(cx + 2).toFixed(1)}" y="${(padT + pH - hSp).toFixed(1)}" width="${bw}" height="${hSp.toFixed(1)}" rx="3" fill="var(--primary)" opacity="0.9"/>
          <text x="${cx.toFixed(1)}" y="${H - 10}" text-anchor="middle" font-size="11" font-family="IBM Plex Mono" fill="var(--muted)">${esc(m.label)}</text>
        `;
      })
      .join("");
    $("monthlyBarChart").innerHTML = `
      <svg viewBox="0 0 ${W} ${H}">
        ${[0, 0.5, 1]
          .map((t) => {
            const y = padT + pH * (1 - t);
            return `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="var(--border)" stroke-dasharray="3 3"/>
                    <text x="${padL - 6}" y="${y + 4}" text-anchor="end" font-size="9.5" font-family="IBM Plex Mono" fill="var(--muted)">₹${Math.round((maxV * t) / 1000)}k</text>`;
          })
          .join("")}
        ${bars}
        <text x="${W - 140}" y="14" font-size="10" font-family="IBM Plex Mono" fill="var(--emerald)">■ Income</text>
        <text x="${W - 76}" y="14" font-size="10" font-family="IBM Plex Mono" fill="var(--primary)">■ Spend</text>
      </svg>`;

    // Donut SVG
    const cats = (an.category_breakdown || []).slice(0, 7);
    const total = cats.reduce((s, c) => s + c.amount_inr, 0) || 1;
    $("donutTotal").textContent = fmtINR(total);
    const R = 60, C = 2 * Math.PI * R;
    let offset = 0;
    $("donutSvg").innerHTML = cats
      .map((c) => {
        const frac = c.amount_inr / total;
        const dash = frac * C;
        const seg = `<circle cx="80" cy="80" r="${R}" fill="none" stroke="${CATEGORY_COLORS[c.category] || "#64748B"}" stroke-width="22" stroke-dasharray="${dash.toFixed(2)} ${C.toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" transform="rotate(-90 80 80)"/>`;
        offset += dash;
        return seg;
      })
      .join("");
    $("donutLegend").innerHTML = cats
      .map(
        (c) => `
      <div class="legend-item">
        <span class="legend-left"><span class="legend-dot" style="background:${CATEGORY_COLORS[c.category] || "#64748B"}"></span>${esc(c.category)}</span>
        <span class="mono" style="font-weight:600;">${fmtINR(c.amount_inr)} <span style="color:var(--muted);font-weight:400;">(${Math.round((c.amount_inr / total) * 100)}%)</span></span>
      </div>`
      )
      .join("");

    // 16-week Heatmap
    $("spendHeatmap").innerHTML = (an.heatmap || [])
      .map(
        (d) => `<div class="hm-cell lvl-${d.level}" title="${esc(d.date)} · Want: ${fmtINR(d.want_inr)} · Total: ${fmtINR(d.total_inr)}"></div>`
      )
      .join("");

    // Outcome Tracker
    const oc = an.decision_outcomes || { counts: {}, inr: {}, total_saved_inr: 0 };
    $("outcomeGrid").innerHTML = `
      <div class="outcome-tile"><div class="eyebrow emerald">SAVED</div><div class="kpi-value positive">${fmtINR(oc.inr.saved || 0)}</div><div class="kpi-meta">${oc.counts.saved || 0} decisions skipped</div></div>
      <div class="outcome-tile"><div class="eyebrow neutral">DEFERRED 30D</div><div class="kpi-value accent">${fmtINR(oc.inr.deferred || 0)}</div><div class="kpi-meta">${oc.counts.deferred || 0} cooling off</div></div>
      <div class="outcome-tile"><div class="eyebrow neutral">BOUGHT</div><div class="kpi-value">${fmtINR(oc.inr.bought || 0)}</div><div class="kpi-meta">${oc.counts.bought || 0} intentional buys</div></div>
      <div class="outcome-tile"><div class="eyebrow">TOTAL AVOIDED</div><div class="kpi-value positive">${fmtINR(oc.total_saved_inr || 0)}</div><div class="kpi-meta">Redirectable to SIP</div></div>
    `;
  }

  // ── Hook called whenever overview updates ─────────────────────────────────
  function onOverview(ov) {
    const { $ } = A();
    renderNecessitySplit(ov);
    renderWaterfall();
    renderBudgets(ov.budgets || []);
    renderGoals(ov.goals || []);
    renderIncome(ov.income_streams || [], ov.kpis.monthly_income_inr || 0);
    renderSubscriptions(ov);

    const monthSel = $("ledgerMonthFilter");
    if (monthSel && monthSel.options.length <= 1 && ov.available_months) {
      ov.available_months.forEach((m) => {
        const o = document.createElement("option");
        o.value = m;
        o.textContent = m;
        monthSel.appendChild(o);
      });
    }
  }

  function init() {
    const { $, api } = A();
    // Default date input to today
    const dInput = $("expDate");
    if (dInput) dInput.value = new Date().toISOString().slice(0, 10);

    // Ledger filters
    ["ledgerCatFilter", "ledgerNecFilter", "ledgerMonthFilter"].forEach((id) => $(id).addEventListener("change", loadExpenses));
    let searchT = null;
    $("ledgerSearch").addEventListener("input", () => {
      clearTimeout(searchT);
      searchT = setTimeout(loadExpenses, 180);
    });

    // Quick add expense
    $("addExpenseForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await api("/api/expenses", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            label: $("expLabel").value.trim(),
            amount_inr: Number($("expAmount").value),
            expense_date: $("expDate").value || undefined,
            category: $("expCategory").value,
            necessity: $("expNecessity").value,
            merchant: $("expMerchant").value.trim(),
          }),
        });
        $("expLabel").value = "";
        $("expAmount").value = "";
        $("expMerchant").value = "";
        A().toast("Transaction added to SQLite!");
        await Promise.all([loadExpenses(), A().refreshOverview()]);
      } catch (err) {
        A().toast(err.message);
      }
    });

    // Statement dropzone
    const dz = $("statementDropzone");
    const fi = $("statementFileInput");
    $("statementBrowseBtn").addEventListener("click", () => fi.click());
    fi.addEventListener("change", (e) => handleStatementUpload(e.target.files[0]));
    dz.addEventListener("dragover", (e) => {
      e.preventDefault();
      dz.classList.add("dragover");
    });
    dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
    dz.addEventListener("drop", (e) => {
      e.preventDefault();
      dz.classList.remove("dragover");
      handleStatementUpload(e.dataTransfer.files[0]);
    });

    // Goals form
    $("toggleAddGoalBtn").addEventListener("click", () => $("addGoalForm").classList.toggle("hidden"));
    $("cancelGoalBtn").addEventListener("click", () => $("addGoalForm").classList.add("hidden"));
    $("addGoalForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await api("/api/goals", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: $("goalName").value.trim(),
            target_inr: Number($("goalTarget").value),
            saved_inr: Number($("goalSaved").value) || 0,
            priority: $("goalPriority").value,
          }),
        });
        $("addGoalForm").reset();
        $("addGoalForm").classList.add("hidden");
        A().toast("Savings goal created");
        await A().refreshOverview();
      } catch (err) {
        A().toast(err.message);
      }
    });

    // Income form
    $("addIncomeForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await api("/api/income", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: $("incName").value.trim(),
            amount_inr: Number($("incAmount").value),
            frequency: $("incFreq").value,
          }),
        });
        $("addIncomeForm").reset();
        A().toast("Income stream added");
        await A().refreshOverview();
      } catch (err) {
        A().toast(err.message);
      }
    });

    // Optimizer
    $("optimizeBtn").addEventListener("click", runOptimizer);

    // Subscription add
    $("addSubForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await api("/api/subscriptions", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: $("subName").value.trim(),
            amount_inr: Number($("subAmount").value),
            cycle: $("subCycle").value,
            value_score: Number($("subValue").value),
            next_bill_date: $("subNextBill").value || "",
            note: $("subNote").value.trim(),
          }),
        });
        $("addSubForm").reset();
        A().toast("Subscription added to radar");
        await A().refreshOverview();
      } catch (err) {
        A().toast(err.message);
      }
    });

    // Wealth Lab sliders & explain
    ["simPrice", "simTenure", "simRate", "simSip", "simYears", "simItem"].forEach((id) => {
      $(id).addEventListener("input", renderSimChart);
    });
    $("simExplainBtn").addEventListener("click", explainSim);
    $("genFamilyReportBtn").addEventListener("click", generateFamilyReport);

    // Ask Artha RAG
    $("ragForm").addEventListener("submit", (e) => {
      e.preventDefault();
      askArtha();
    });
    document.querySelectorAll(".rag-chip").forEach((c) => {
      c.addEventListener("click", () => askArtha(c.dataset.q));
    });

    // Initial renders
    renderSimChart();
    loadExpenses();
  }

  window.ArthaStudio = {
    init,
    onOverview,
    loadExpenses,
    loadAnalytics,
    renderWaterfall,
    renderSimChart,
    rerenderCharts: () => {
      renderWaterfall();
      renderSimChart();
      if (lastAnalytics) renderAnalytics(lastAnalytics);
    },
  };
})();
