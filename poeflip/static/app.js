"use strict";

const state = {
  items: [],
  divineRate: null,
  sortKey: localStorage.getItem("sortKey") || "patient_margin_pct",
  sortDir: localStorage.getItem("sortDir") || "desc",
  unit: localStorage.getItem("unit") || "chaos",
};

const $ = (id) => document.getElementById(id);

const filters = {
  search: $("f-search"),
  grade: $("f-grade"),
  margin: $("f-margin"),
  maxPrice: $("f-maxprice"),
  cls: $("f-class"),
  verified: $("f-verified"),
};

// ---------- formatting ----------

function priceIn(chaos) {
  if (chaos === null || chaos === undefined) return null;
  if (state.unit === "divine" && state.divineRate) return chaos / state.divineRate;
  return chaos;
}

function fmtPrice(chaos) {
  const v = priceIn(chaos);
  if (v === null) return "&mdash;";
  const abs = Math.abs(v);
  const digits = abs >= 100 ? 0 : abs >= 10 ? 1 : abs >= 1 ? 2 : 3;
  return v.toFixed(digits);
}

function fmtPct(value) {
  if (value === null || value === undefined) return "&mdash;";
  return `${value >= 0 ? "+" : ""}${value.toFixed(1)}%`;
}

function fmtUnits(value) {
  if (!value) return "&mdash;";
  if (value >= 1000) return `${Math.round(value / 1000)}k`;
  return value >= 10 ? Math.round(value).toString() : value.toFixed(1);
}

function fmtAge(seconds) {
  if (seconds === null || seconds === undefined) return "&mdash;";
  if (seconds < 90) return `${Math.round(seconds)}s`;
  if (seconds < 5400) return `${Math.round(seconds / 60)}m`;
  return `${Math.round(seconds / 3600)}h`;
}

function signClass(value) {
  if (value === null || value === undefined) return "muted";
  return value > 0 ? "pos" : value < 0 ? "neg" : "muted";
}

function escapeHtml(text) {
  return String(text).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]
  );
}

// ---------- confidence tooltip ----------

const COMPONENT_LABELS = {
  sell_liquidity: "People buying (does it sell?)",
  buy_liquidity: "People selling (can you stock up?)",
  depth: "Depth of demand near best price",
  spread_sanity: "Spread plausibility",
  agreement: "Live price agrees with poe.ninja",
  trend: "Recent price trend",
  data_quality: "poe.ninja sample quality",
};

function tooltipFor(item) {
  const b = item.breakdown || {};
  const lines = [`Confidence ${item.confidence}/100 (grade ${item.grade})`, ""];
  for (const [key, label] of Object.entries(COMPONENT_LABELS)) {
    const raw = b.components?.[key];
    const weighted = b.weighted?.[key];
    if (raw === undefined) continue;
    lines.push(`${label}: ${Math.round(raw * 100)}%  (+${(weighted || 0).toFixed(1)} pts)`);
  }
  if (b.caps?.length) {
    lines.push("", "Capped because:");
    for (const cap of b.caps) lines.push(`  • ${cap}`);
  }
  if (item.notes?.length) {
    lines.push("", ...item.notes.map((n) => `Note: ${n}`));
  }
  return lines.join("\n");
}

// ---------- rendering ----------

function passesFilters(item) {
  if (filters.verified.checked && !item.verified) return false;
  if (item.confidence < Number(filters.grade.value)) return false;

  const marginFloor = Number(filters.margin.value);
  if (marginFloor) {
    const margin = item.patient_margin_pct;
    if (margin === null || margin === undefined || margin < marginFloor) return false;
  }

  const maxPrice = filters.maxPrice.value ? Number(filters.maxPrice.value) : null;
  if (maxPrice !== null) {
    const buy = item.buy_price ?? item.chaos_value;
    if (buy !== null && buy > maxPrice) return false;
  }

  if (filters.cls.value && item.item_class !== filters.cls.value) return false;

  const query = filters.search.value.trim().toLowerCase();
  if (query && !item.name.toLowerCase().includes(query)) return false;

  return true;
}

function compare(a, b) {
  const key = state.sortKey;
  let av = a[key];
  let bv = b[key];
  if (key === "verified_at") {
    // Sort by freshness, treating never-verified as infinitely old.
    av = av === null || av === undefined ? -Infinity : av;
    bv = bv === null || bv === undefined ? -Infinity : bv;
  }
  if (typeof av === "string" || typeof bv === "string") {
    const result = String(av ?? "").localeCompare(String(bv ?? ""));
    return state.sortDir === "asc" ? result : -result;
  }
  av = av === null || av === undefined ? -Infinity : av;
  bv = bv === null || bv === undefined ? -Infinity : bv;
  return state.sortDir === "asc" ? av - bv : bv - av;
}

function renderRows() {
  const now = Date.now() / 1000;
  const visible = state.items.filter(passesFilters).sort(compare);
  const html = visible
    .map((item) => {
      const age = item.verified_at ? now - item.verified_at : null;
      const icon = item.icon
        ? `<img src="${escapeHtml(item.icon)}" alt="" loading="lazy" onerror="this.remove()" />`
        : "";
      const paper = item.verified ? "" : '<span class="paper" title="No live order book yet">paper</span>';
      return `<tr>
        <td class="left"><span class="item">${icon}<span>${escapeHtml(item.name)}</span>${paper}</span></td>
        <td class="left cls">${escapeHtml(item.item_class)}</td>
        <td class="muted">${fmtPrice(item.chaos_value)}</td>
        <td>${fmtPrice(item.buy_price)}</td>
        <td>${fmtPrice(item.sell_price)}</td>
        <td class="${signClass(item.patient_margin_chaos)}">${fmtPrice(item.patient_margin_chaos)}</td>
        <td class="${signClass(item.patient_margin_pct)}">${fmtPct(item.patient_margin_pct)}</td>
        <td class="${signClass(item.instant_margin_pct)}">${fmtPct(item.instant_margin_pct)}</td>
        <td><span class="chip ${item.grade}" title="${escapeHtml(tooltipFor(item))}">${item.grade} ${item.confidence}</span></td>
        <td>${item.bid_listings || "&mdash;"}</td>
        <td>${fmtUnits(item.demand_units)}</td>
        <td>${fmtUnits(item.stock_buyable)}</td>
        <td class="muted">${fmtAge(age)}</td>
      </tr>`;
    })
    .join("");

  $("rows").innerHTML = html;
  $("empty").hidden = visible.length > 0;
  $("row-count").textContent = `${visible.length} of ${state.items.length} items`;
}

function refreshClassOptions() {
  const classes = [...new Set(state.items.map((i) => i.item_class))].sort();
  const current = filters.cls.value;
  filters.cls.innerHTML =
    '<option value="">all</option>' +
    classes.map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join("");
  filters.cls.value = current;
}

// ---------- polling ----------

async function loadOpportunities() {
  try {
    const response = await fetch("/api/opportunities");
    const data = await response.json();
    state.items = data.items || [];
    state.divineRate = data.divine_rate || null;
    refreshClassOptions();
    renderRows();
  } catch (err) {
    console.error("failed to load opportunities", err);
  }
}

function renderRateLimit(policies) {
  if (!policies || !policies.length) return "&mdash;";
  const worst = policies.reduce((acc, p) =>
    p.max_hits && p.hits / p.max_hits > acc.hits / (acc.max_hits || 1) ? p : acc
  );
  const restricted = policies.some((p) => p.restricted_until > 0);
  const text = `${worst.hits}/${worst.max_hits}`;
  return restricted ? `${text} paused` : text;
}

async function loadStatus() {
  try {
    const response = await fetch("/api/status");
    const status = await response.json();

    $("league").textContent = status.league || "—";
    $("mock-badge").hidden = !status.mock;
    $("divine-rate").textContent = status.divine_chaos_rate
      ? `${Math.round(status.divine_chaos_rate)}c`
      : "—";
    $("verified-count").textContent = status.verified_count ?? "—";
    $("scanned-count").textContent = status.scanned_items ?? "—";
    $("rate-limit").innerHTML = renderRateLimit(status.rate_limit);
    $("updated").textContent = status.last_ninja_scan
      ? fmtAge(Date.now() / 1000 - status.last_ninja_scan) + " ago"
      : "—";

    const messages = [...(status.errors || [])];
    if (status.contact_placeholder && !status.mock) {
      messages.push(
        "Set POEFLIP_CONTACT_EMAIL so the trade API can identify this client."
      );
    }
    const banner = $("banner");
    banner.hidden = messages.length === 0;
    banner.textContent = messages.join(" — ");
  } catch (err) {
    console.error("failed to load status", err);
  }
}

// ---------- wiring ----------

function applySortIndicators() {
  document.querySelectorAll("thead th").forEach((th) => {
    th.classList.remove("sorted-asc", "sorted-desc");
    if (th.dataset.sort === state.sortKey) {
      th.classList.add(state.sortDir === "asc" ? "sorted-asc" : "sorted-desc");
    }
  });
}

document.querySelectorAll("thead th").forEach((th) => {
  th.addEventListener("click", () => {
    const key = th.dataset.sort;
    if (state.sortKey === key) {
      state.sortDir = state.sortDir === "asc" ? "desc" : "asc";
    } else {
      state.sortKey = key;
      state.sortDir = key === "name" || key === "item_class" ? "asc" : "desc";
    }
    localStorage.setItem("sortKey", state.sortKey);
    localStorage.setItem("sortDir", state.sortDir);
    applySortIndicators();
    renderRows();
  });
});

Object.values(filters).forEach((el) => {
  el.addEventListener("input", renderRows);
  el.addEventListener("change", renderRows);
});

$("unit-toggle").addEventListener("click", () => {
  state.unit = state.unit === "chaos" ? "divine" : "chaos";
  localStorage.setItem("unit", state.unit);
  $("unit-toggle").textContent = `in ${state.unit}`;
  renderRows();
});

$("unit-toggle").textContent = `in ${state.unit}`;
applySortIndicators();
loadOpportunities();
loadStatus();
setInterval(loadOpportunities, 15000);
setInterval(loadStatus, 5000);
