/* 화면 — data.js(FX_DATA)가 준 값만 그린다. 없는 값(null)은 그 칸을 빼고 그린다. */
(function () {
  const D = window.FX_DATA;
  const $ = id => document.getElementById(id);
  const fmt = n => Math.round(n).toLocaleString("ko-KR");
  const esc = s => String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const isSig = r => r.ic025 > 0 && r.a >= 3;
  const verdict = r => isSig(r) ? (r.ic025 >= 2 ? ["signal", "강한 신호"] : ["watch", "신호"]) : ["none", "기준 미달"];
  const label = r => r.ko || r.pt;
  const quarter = t => `${Math.floor(t)} Q${Math.round((t % 1) * 4) + 1}`;

  let rows = [], sel = 0;

  /* ── 약 프로필 ─────────────────────────────────────────────── */
  async function load(input) {
    let res, failed = false;
    try {
      res = await D.resolve(input);
      rows = await D.drug(res.ingredient);
    } catch (e) {
      rows = [];
      res = res || { ingredient: input };
      failed = e.message !== "notfound";
    }
    rows.sort((a, b) => b.ic025 - a.ic025);
    const found = rows.length > 0;
    $("d-main").hidden = $("d-list").hidden = $("d-stats").hidden = !found;
    $("d-empty").hidden = found;
    $("d-name").textContent = res.ingredient;
    renderAliases(res);
    if (!found) {
      $("d-empty").textContent = failed
        ? "데이터 서버에 연결하지 못했어요. 잠시 뒤 다시 찾아보세요."
        : `‘${input}’에 해당하는 성분을 찾지 못했어요. 성분명이나 다른 표기로 찾아보세요.`;
      return;
    }
    renderStats();
    select(0);
  }

  function renderAliases(res) {
    const el = $("d-aliases");
    if (!res.aliases) { el.innerHTML = ""; return; }
    const hit = (res.matchedFrom || "").toLowerCase();
    const shown = res.aliases.shown.map(n => `<span class="fx-chip ${n.toLowerCase() === hit ? "fx-chip--hit" : ""}">${esc(n)}</span>`);
    if (!res.aliases.shown.some(n => n.toLowerCase() === hit) && res.matchedFrom)
      shown.unshift(`<span class="fx-chip fx-chip--hit">${esc(res.matchedFrom)}</span>`);
    el.innerHTML = shown.join("") + (res.aliases.more ? `<span class="fx-chip fx-chip--more">외 ${res.aliases.more}개 표기</span>` : "");
  }

  function renderStats() {
    const firsts = rows.filter(r => isSig(r) && r.us != null).map(r => r.us);
    const stats = [
      [fmt(rows[0].reports), "신고", ""],
      [String(rows.filter(isSig).length), "신호", "fx-stat--sig"],
      firsts.length ? [String(Math.floor(Math.min(...firsts))), "첫 신호", ""] : null,
    ].filter(Boolean);
    $("d-stats").innerHTML = stats.map(([v, k, c]) => `<div class="${c}"><span class="fx-stat__v">${v}</span><span class="fx-stat__k">${k}</span></div>`).join("");
  }

  function select(i) { sel = i; renderScatter(); renderDetail(); renderRows(); }

  function renderScatter() {
    const L = 44, R = 624, T = 30, B = 336, yMin = -2, yMax = 6;
    const aMax = Math.max(1000, ...rows.map(r => r.a)), xMax = Math.ceil(Math.log10(aMax));
    const x = a => L + Math.log10(Math.max(a, 1)) / xMax * (R - L);
    const y = v => B - (Math.max(yMin, Math.min(yMax, v)) - yMin) / (yMax - yMin) * (B - T);
    let s = `<rect class="zone" x="${x(3)}" y="${T}" width="${R - x(3)}" height="${y(0) - T}"/>
      <line class="zone-line" x1="${x(3)}" x2="${x(3)}" y1="${T}" y2="${y(0)}"/>
      <line class="zone-line" x1="${x(3)}" x2="${R}" y1="${y(0)}" y2="${y(0)}"/>
      <text class="zone-t" x="${R}" y="${T - 14}" text-anchor="end">칠한 곳 = 신호 구역</text>`;
    [-2, 0, 2, 4, 6].forEach(v => s += `<line class="grid" x1="${L}" x2="${R}" y1="${y(v)}" y2="${y(v)}"/><text class="axis-t" x="${L - 8}" y="${y(v) + 4}" text-anchor="end">${v}</text>`);
    for (let p = 0; p <= xMax; p++) s += `<text class="axis-t" x="${x(10 ** p)}" y="${B + 18}" text-anchor="middle">${fmt(10 ** p)}</text>`;
    s += `<text class="axis-l" x="${R}" y="${B + 38}" text-anchor="end">함께 신고된 건수 →</text>
          <text class="axis-l" x="${L - 36}" y="${T - 14}">↑ 신호 강도</text>`;
    const few = rows.length <= 80;
    rows.forEach((r, i) => s += `<circle class="pt ${isSig(r) ? "pt--sig" : ""}" data-i="${i}" cx="${x(r.a).toFixed(1)}" cy="${y(r.ic025).toFixed(1)}" r="${few ? (i < 8 ? 5.5 : 4) : 3}"><title>${esc(label(r))} · ${fmt(r.a)}건 · ${r.ic025.toFixed(1)}</title></circle>`);
    const c = rows[sel];
    s += `<circle class="sel" cx="${x(c.a)}" cy="${y(c.ic025)}" r="10"/>`;
    /* 이름표: 신호 상위 3개 + 선택한 점. 겹치면 위아래로 비켜 보고, 그래도 겹치면 생략(점 툴팁으로 볼 수 있음) */
    const placed = [];
    const want = [...rows.filter(isSig).slice(0, 3), c].filter((r, i, a) => a.indexOf(r) === i);
    want.forEach(r => {
      const text = label(r), w = text.length * 7 + 6, h = 14;
      const px = x(r.a), py = y(r.ic025), right = px + 10 + w <= R + 40;
      const bx = right ? px + 10 : px - 10 - w;
      for (const dy of [0, -15, 15, -30, 30]) {
        const box = { x: bx, y: py - 10 + dy, w, h };
        if (placed.every(b => box.x + box.w < b.x || b.x + b.w < box.x || box.y + box.h < b.y || b.y + b.h < box.y)) {
          placed.push(box);
          s += `<text class="plab" x="${right ? bx : px - 10}" y="${py + 4 + dy}" text-anchor="${right ? "start" : "end"}">${esc(text)}</text>`;
          break;
        }
      }
    });
    $("scatter").innerHTML = s;
    $("n-pt").textContent = fmt(rows.length);
  }

  function renderDetail() {
    const r = rows[sel], [k, lab] = verdict(r);
    const exp = Math.max(r.expected, 0.1), ratio = r.a / exp, max = Math.max(r.a, exp);
    let h = `<div class="fx-d__top"><div><h2 class="fx-d__title">${esc(label(r))}</h2>${r.ko ? `<p class="fx-d__en">${esc(r.pt)}</p>` : ""}</div>
        <span class="fx-badge fx-badge--${k}">${lab}</span></div>
      <div class="fx-block">
        <p class="fx-label">함께 신고
          <i class="fx-tip" tabindex="0">i<span>다른 약들의 비율대로라면 이 약에서 몇 건이 나왔어야 하는지(우연이면)와 실제 건수를 비교합니다.</span></i></p>
        <div class="fx-vs">
          <span class="fx-vs__k">실제</span><div class="fx-vs__bar" style="width:${r.a / max * 100}%"></div><span class="fx-vs__v">${fmt(r.a)}</span>
          <span class="fx-vs__k">우연이면</span><div class="fx-vs__bar fx-vs__bar--exp" style="width:${Math.max(exp / max * 100, 1)}%"></div><span class="fx-vs__v">${exp < 10 ? exp.toFixed(1) : fmt(exp)}</span>
          <div class="fx-vs__x">${ratio >= 10 ? fmt(ratio) : ratio.toFixed(1)}배</div>
        </div>
      </div>`;
    if (r.us != null) {
      const lo = 2004, hi = 2026, p = t => (t - lo) / (hi - lo) * 100;
      h += `<div class="fx-block"><p class="fx-label">언제 잡았나</p>
        ${r.fda ? `<p class="fx-lead">${(r.fda - r.us).toFixed(1)}년 <small>FDA보다 먼저</small></p>` : ""}
        <div class="fx-strip" style="margin-top: var(--sp-3)">
          <div class="fx-strip__line"></div>
          ${r.fda ? `<div class="fx-strip__gap" style="left:${p(r.us)}%;width:${p(r.fda) - p(r.us)}%"></div>` : ""}
          <div class="fx-strip__us" style="left:${p(r.us)}%" title="우리 첫 탐지"></div>
          <span class="fx-strip__t" style="left:${p(r.us)}%">${quarter(r.us)}</span>
          ${r.fda ? `<div class="fx-strip__fda" style="left:${p(r.fda)}%" title="FDA 조치"></div><span class="fx-strip__t" style="left:${p(r.fda) + 7}%">FDA</span>` : ""}
        </div>
        <div class="fx-strip__ends"><span>2004</span><span>${r.fda ? "" : "FDA 조치 없음"}</span><span>2026</span></div></div>`;
    }
    if (r.death != null) {
      h += `<div class="fx-block fx-facts">
        <div><b>${Math.round(r.death * 100)}%</b><span>사망 보고</span></div>
        <div><b>${Math.round(r.dechal * 100)}%</b><span>끊었더니 호전</span></div></div>`;
    }
    $("detail").innerHTML = h;
  }

  function renderRows() {
    const LO = -1, HI = 6, Z = (0 - LO) / (HI - LO) * 100;
    $("rows").innerHTML = rows.slice(0, 8).map((r, i) => {
      const [k, lab] = verdict(r), xv = (Math.max(LO, Math.min(HI, r.ic025)) - LO) / (HI - LO) * 100;
      return `<tr tabindex="0" data-i="${i}" aria-selected="${i === sel}" class="${k === "none" ? "fx-dim" : ""}">
        <td>${esc(label(r))}</td><td class="fx-num">${fmt(r.a)}</td>
        <td><div class="fx-meter" style="--zero:${Z}%"><i class="${r.ic025 <= 0 ? "neg" : ""}" style="left:${Math.min(xv, Z)}%;width:${Math.max(Math.abs(xv - Z), .6)}%"></i></div></td>
        <td class="fx-num">${r.ic025.toFixed(1)}</td>
        <td><span class="fx-badge fx-badge--${k}">${lab}</span></td></tr>`;
    }).join("");
  }

  /* ── 전체 성과 ─────────────────────────────────────────────── */
  function exampleLeads(n, maxQ) {                 // leadsQ 가 없을 때만: 분포 모양 예시(감마꼴)
    const w = Array.from({ length: maxQ }, (_, i) => (i + 1) * Math.exp(-(i + 1) / 8.4));
    const sum = w.reduce((a, b) => a + b, 0), raw = w.map(v => v / sum * n), cnt = raw.map(Math.floor);
    raw.map((v, i) => [v - cnt[i], i]).sort((a, b) => b[0] - a[0]).slice(0, n - cnt.reduce((a, b) => a + b, 0)).forEach(([, i]) => cnt[i]++);
    if (!cnt[maxQ - 1]) { cnt[maxQ - 1] = 1; cnt[cnt.indexOf(Math.max(...cnt))]--; }
    return cnt;
  }

  async function renderOverview() {
    const o = await D.overview();
    const yrs = q => (q / 4).toFixed(1).replace(/\.0$/, "");
    $("o-big").innerHTML = `${yrs(o.medianQ)}<small>년</small>`;
    $("o-trio").innerHTML = `
      <div><b>${fmt(o.gold)}</b><span>FDA가 경고한 실제 위험</span></div>
      <div><b>${fmt(o.early)}</b><span>그중 먼저 잡은 것 · ${Math.round(o.early / o.gold * 100)}%</span></div>
      <div><b>${yrs(o.maxQ)}<small style="font-size:.5em">년</small></b><span>가장 크게 앞선 경우</span></div>`;
    $("o-tip").textContent = `점 하나가 성분×부작용 한 쌍. ${o.leadsQ ? "" : "점 분포 모양은 예시이고, "}숫자는 11/24 실측. 정정 신고를 최신 1회로 근사해 실제보다 앞당겨 보일 수 있습니다.`;

    let cnt;
    if (o.leadsQ) { cnt = Array(o.maxQ).fill(0); o.leadsQ.forEach(q => q >= 1 && cnt[Math.min(q, o.maxQ) - 1]++); }
    else cnt = exampleLeads(o.early, o.maxQ);
    const base = 200, L = 30, R = 900, step = 9.2, x = q => R - q / o.maxQ * (R - L);
    let s = `<line class="axis" x1="${L - 10}" x2="${R + 14}" y1="${base}" y2="${base}"/>`;
    for (let yr = 2; yr * 4 < o.maxQ; yr += 2) s += `<text class="tick" x="${x(yr * 4)}" y="${base + 20}" text-anchor="middle">${yr}년 전</text>`;
    cnt.forEach((c, i) => { for (let k = 0; k < c; k++) s += `<circle class="dot" cx="${x(i + 1).toFixed(1)}" cy="${(base - 6 - k * step).toFixed(1)}" r="4"/>`; });
    const mx = x(o.medianQ);
    s += `<line class="med" x1="${mx}" x2="${mx}" y1="${base}" y2="18"/><text class="med-t" x="${mx + 8}" y="26">중앙값 ${yrs(o.medianQ)}년</text>
      <rect class="fda" x="${R + 8}" y="${base - 12}" width="12" height="12"/><text class="lab" x="${R + 14}" y="${base + 20}" text-anchor="middle">FDA</text>`;
    $("dots").innerHTML = s;
  }

  /* ── 상호작용 ─────────────────────────────────────────────── */
  $("scatter").addEventListener("click", e => { const c = e.target.closest(".pt"); if (c) select(+c.dataset.i); });
  $("rows").addEventListener("click", e => { const tr = e.target.closest("tr"); if (tr) select(+tr.dataset.i); });
  $("rows").addEventListener("keydown", e => {
    const tr = e.target.closest("tr");
    if (tr && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); select(+tr.dataset.i); }
  });
  $("find").addEventListener("submit", e => { e.preventDefault(); const v = $("q").value.trim(); if (v) { showTab("drug"); load(v); } });

  function showTab(name) {
    ["drug", "over"].forEach(n => { $("t-" + n).setAttribute("aria-selected", n === name); $("v-" + n).hidden = n !== name; });
  }
  $("t-drug").addEventListener("click", () => showTab("drug"));
  $("t-over").addEventListener("click", () => showTab("over"));

  /* 테마 비교(테마가 정해지면 이 블록과 index.html 의 .cmp 를 지운다) */
  const link = $("theme");
  function setTheme(t) {
    link.href = `design/themes/${t}.css`;
    document.querySelectorAll(".cmp button").forEach(b => b.setAttribute("aria-pressed", b.dataset.theme === t));
    const u = new URL(location); u.searchParams.set("theme", t); history.replaceState(null, "", u);
  }
  document.querySelectorAll(".cmp button").forEach(b => b.addEventListener("click", () => setTheme(b.dataset.theme)));
  const t0 = new URLSearchParams(location.search).get("theme"); if (t0) setTheme(t0);
  $("mode").textContent = D.mode === "api" ? "API 연결됨" : "예시 데이터 · 실제 연결은 ?api=주소";

  load($("q").value);
  renderOverview();
})();
