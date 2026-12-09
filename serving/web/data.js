/* 데이터 층 — 화면(app.js)은 이 파일의 함수만 부른다.
 *
 * 두 가지 모드
 *   예시 모드(기본)  : 아래 SAMPLE. 응답 모양은 serving/app.py(장수연, feat/serving-duckdb-api)의 Signal 과 같다.
 *   API 모드         : 주소에 ?api=http://localhost:8000 → 실제 FastAPI 호출.
 *                      (다른 포트에서 열면 CORS 가 필요 — DESIGN.md §6)
 *
 * 지금 API 에 없는 정보(다른 이름, 첫 탐지·FDA 조치 시점, 사망·호전 비율)는 예시 모드에서만 채워지고,
 * API 모드에선 null → 화면이 그 칸을 빼고 그린다.
 */
(function () {
  const API = new URLSearchParams(location.search).get("api");

  /* ── 예시 데이터 ───────────────────────────────────────────────
   * Signal: { ingredient, pt, a, a_plus_b, a_plus_c, n, ic, ic025, ror, prr }
   *   a         : 이 약 & 이 부작용
   *   a_plus_b  : 이 약이 들어간 신고 전체
   *   a_plus_c  : 이 부작용이 들어간 신고 전체
   *   n         : 전체 신고
   * 수치는 레이아웃 확인용 예시. */
  const N = 23_324_000, AB = 12_480;
  const row = (pt, a, ac, ic025) => ({ ingredient: "gadodiamide", pt, a, a_plus_b: AB, a_plus_c: ac, n: N, ic025 });
  let seed = 7; const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const BG = ["Vomiting","Rash","Pruritus","Dizziness","Fatigue","Dyspnoea","Pyrexia","Chills","Hypotension","Tachycardia",
    "Chest pain","Abdominal pain","Diarrhoea","Myalgia","Arthralgia","Oedema","Flushing","Cough","Anxiety","Insomnia",
    "Vision blurred","Tinnitus","Hyperhidrosis","Paraesthesia","Seizure","Syncope","Angioedema","Renal failure",
    "Blood pressure increased","Injection site pain"]
    .map(pt => { const a = Math.round(Math.exp(rnd() * 5.2)); return row(pt, a, Math.round(a / AB * N * (0.6 + rnd() * 2.5)), +(rnd() * 2.3 - 2.0).toFixed(2)); });

  const SAMPLE = {
    signals: {
      gadodiamide: [
        row("Nephrogenic systemic fibrosis", 412, 1_915, 5.1),
        row("Skin induration", 96, 6_700, 3.4),
        row("Joint contracture", 58, 5_800, 2.6),
        row("Skin fibrosis", 41, 4_500, 2.2),
        row("Anaphylactic reaction", 64, 52_000, 0.7),
        row("Urticaria", 230, 298_000, 0.4),
        row("Nausea", 188, 449_000, -0.4),
        row("Headache", 95, 318_000, -0.9),
        ...BG,
      ],
    },
    names: {                                   // 입력 이름 → 성분 + 같은 성분으로 묶인 표기들
      omniscan: "gadodiamide", "옴니스캔": "gadodiamide", gadodiamide: "gadodiamide",
    },
    aliases: { gadodiamide: { shown: ["Omniscan", "옴니스캔", "GADODIAMIDE", "OMNISCAN INJ"], more: 9 } },
    extras: {                                  // 성분|PT → 첫 탐지·FDA 조치(연.분기 소수), 사망·중단 후 호전 비율
      "gadodiamide|Nephrogenic systemic fibrosis": { us: 2006.0, fda: 2007.25, death: .12, dechal: .31 },
      "gadodiamide|Skin induration":   { us: 2007.0,  fda: null, death: .08, dechal: .22 },
      "gadodiamide|Joint contracture": { us: 2007.75, fda: null, death: .05, dechal: .19 },
      "gadodiamide|Skin fibrosis":     { us: 2008.25, fda: null, death: .07, dechal: .15 },
      "gadodiamide|Anaphylactic reaction": { us: 2012.5, fda: null, death: .03, dechal: .52 },
      "gadodiamide|Urticaria":         { us: 2013.25, fda: null, death: .01, dechal: .44 },
    },
    ko: {                                      // PT 한글 표기(있으면 보조로)
      "Nephrogenic systemic fibrosis": "신장성 전신 섬유증", "Skin induration": "피부 경화", "Joint contracture": "관절 구축",
      "Skin fibrosis": "피부 섬유증", "Anaphylactic reaction": "아나필락시스 반응", "Urticaria": "두드러기", "Nausea": "메스꺼움", "Headache": "두통",
    },
    overview: { gold: 651, early: 176, medianQ: 14, maxQ: 44, leadsQ: null },   // 실측 11/24. leadsQ = 쌍별 앞선 분기 수(없으면 예시 분포)
  };

  const norm = s => s.trim().toLowerCase();

  /* ── 공개 함수 ─────────────────────────────────────────────── */
  async function resolve(input) {
    const key = norm(input);
    if (API) return { ingredient: key, matchedFrom: input, aliases: null };          // 이름→성분 API 없음: 입력을 성분명으로
    const ing = SAMPLE.names[key] || "gadodiamide";                                  // 예시: 모르는 이름도 예시 약으로
    return { ingredient: ing, matchedFrom: input, aliases: SAMPLE.aliases[ing] || null };
  }

  async function drug(ingredient) {
    let rows;
    if (API) {
      const r = await fetch(`${API}/signals/${encodeURIComponent(ingredient)}?limit=500&order=a`);
      if (!r.ok) throw new Error(r.status === 404 ? "notfound" : "api");
      rows = await r.json();
    } else {
      rows = SAMPLE.signals[ingredient] || [];
    }
    return rows.map(s => {
      const ex = API ? null : SAMPLE.extras[`${ingredient}|${s.pt}`] || null;
      return {
        pt: s.pt, ko: API ? null : SAMPLE.ko[s.pt] || null,
        a: s.a, ic025: s.ic025,
        expected: s.a_plus_b * s.a_plus_c / s.n,                                      // 우연이면 = (a+b)(a+c)/N
        reports: s.a_plus_b,
        us: ex?.us ?? null, fda: ex?.fda ?? null, death: ex?.death ?? null, dechal: ex?.dechal ?? null,
      };
    });
  }

  async function overview() { return SAMPLE.overview; }

  window.FX_DATA = { mode: API ? "api" : "sample", resolve, drug, overview };
})();
