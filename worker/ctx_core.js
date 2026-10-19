// 현장 맥락 규칙(입력 화면) — field-survey-db/core/context.py 와 같은 규칙(좌표·조사구역·교정 후보·날씨 선택지).
// 두 구현이 같은 답을 내는지는 field-survey-db/tests/test_context.py 가 tests/ctx_vectors.json 으로 시험한다.
// 입력 페이지 스크립트 앞에 붙는다(전역 함수 ctx*). xvNorm·xvDist(xv_core.js)를 쓴다. 백틱·달러 중괄호 금지.
export const CTX_CORE = String.raw`
function ctxParse(s, kind) {
  if (typeof s === "boolean") return null;
  if (typeof s === "number") return isFinite(s) ? s : null;
  const t = String(s == null ? "" : s).normalize("NFKC").trim();
  if (!t) return null;
  const neg = /[SsWw]|남위|서경/.test(t) || t.startsWith("-");
  const nums = t.match(/\d+(?:\.\d+)?/g);
  if (!nums || nums.length > 3) return null;
  const v = nums.map(Number);
  if ((v.length >= 2 && v[1] >= 60) || (v.length === 3 && v[2] >= 60)) return null;
  const val = v[0] + (v.length > 1 ? v[1] / 60 : 0) + (v.length > 2 ? v[2] / 3600 : 0);
  if (val > (kind === "lat" ? 90 : 180)) return null;
  return neg ? -val : val;
}
function ctxR1(x) { return Math.floor(x * 10 + 0.5) / 10; }
function ctxFmt(v, fmt) {
  if (fmt !== "dms") return v.toFixed(6);
  const a = Math.abs(v); let d = Math.floor(a), m = Math.floor((a - d) * 60), s = ctxR1(((a - d) * 60 - m) * 60);
  if (s >= 60) { s = 0; m += 1; }
  if (m >= 60) { m = 0; d += 1; }
  return (v < 0 ? "-" : "") + d + "° " + String(m).padStart(2, "0") + "' " + s.toFixed(1).padStart(4, "0") + '"';
}
function ctxKorea(lat, lon) { return lat !== null && lon !== null && lat >= 33 && lat <= 38.9 && lon >= 124.5 && lon <= 132; }
function ctxXY(lat, lon, lat0, lon0) { return [(lon - lon0) * Math.cos(lat0 * Math.PI / 180) * 111320, (lat - lat0) * 110540]; }
function ctxSeg(p, a, b) {
  const dx = b[0] - a[0], dy = b[1] - a[1], L = dx * dx + dy * dy;
  const t = L === 0 ? 0 : Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L));
  return Math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy));
}
function ctxPip(lat, lon, ring) {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const yi = ring[i][0], xi = ring[i][1], yj = ring[j][0], xj = ring[j][1];
    if ((yi > lat) !== (yj > lat) && lon < (xj - xi) * (lat - yi) / ((yj - yi) || 1e-30) + xi) inside = !inside;
  }
  return inside;
}
// 구역과 위치(정확도 원 반지름 acc m) → [in|edge|out, 경계까지 거리 m(안이면 음수)]
function ctxState(lat, lon, acc, z) {
  const p = [0, 0]; acc = Math.max(0, Number(acc) || 0);
  let sd;
  if (z.kind === "poly") {
    let inside = false, d = Infinity;
    for (const poly of z.polys || []) {
      if (poly.length && ctxPip(lat, lon, poly[0]) && !poly.slice(1).some((h) => ctxPip(lat, lon, h))) inside = true;
      for (const ring of poly) for (let i = 0; i < ring.length; i++) {
        const a = ring[(i - 1 + ring.length) % ring.length], b = ring[i];
        d = Math.min(d, ctxSeg(p, ctxXY(a[0], a[1], lat, lon), ctxXY(b[0], b[1], lat, lon)));
      }
    }
    sd = inside ? -d : d;
  } else if (z.kind === "line") {
    const pts = z.line || []; let d = Infinity;
    for (let i = 1; i < pts.length; i++) d = Math.min(d, ctxSeg(p, ctxXY(pts[i - 1][0], pts[i - 1][1], lat, lon), ctxXY(pts[i][0], pts[i][1], lat, lon)));
    sd = d - Number(z.buf || 50);
  } else {
    const c = z.pt || [0, 0]; const q = ctxXY(c[0], c[1], lat, lon);
    sd = Math.hypot(q[0], q[1]) - Number(z.buf || 100);
  }
  return [Math.abs(sd) <= acc ? "edge" : (sd < 0 ? "in" : "out"), Math.round(sd * 10) / 10];
}
function ctxZonesAt(lat, lon, acc, zones) {
  const out = [];
  for (const z of zones || []) { const [st, d] = ctxState(lat, lon, acc, z); if (st !== "out") out.push({ zone: z, state: st, d }); }
  out.sort((a, b) => (a.state !== "in") - (b.state !== "in") || a.d - b.d);
  return out;
}
function ctxFind(name, zones) {
  const t = xvNorm(name); if (!t) return null;
  let best = null;
  for (const z of zones || []) for (const cand of [z.name, z.code]) {
    const c = xvNorm(cand); if (!c) continue;
    if (c === t) return z;
    const d = xvDist(c, t);
    if (d <= 1 && (!best || d < best[0])) best = [d, z];
  }
  return best ? best[1] : null;
}
function ctxVariants(s) {
  const out = [], a = Array.from(s);
  a.forEach((ch, i) => { if (/\d/.test(ch)) for (const dg of "0123456789") if (dg !== ch) out.push([a.slice(0, i).join("") + dg + a.slice(i + 1).join(""), (i + 1) + "째 자리 " + ch + "→" + dg]); });
  for (let i = 0; i < a.length - 1; i++) if (/\d/.test(a[i]) && /\d/.test(a[i + 1]) && a[i] !== a[i + 1]) out.push([a.slice(0, i).join("") + a[i + 1] + a[i] + a.slice(i + 2).join(""), a[i] + a[i + 1] + " 자리 바꿈"]);
  return out;
}
// 구역 밖 좌표 → 구역 안에 드는 고친 좌표 후보(한 자리 바꾸기·자리 바꿈·위도↔경도 바꿈), 구역 안쪽 깊은 순
function ctxFix(latS, lonS, zone, limit) {
  const out = [], seen = new Set();
  function ok(a, b, why) {
    const la = ctxParse(a, "lat"), lo = ctxParse(b, "lon"), k = a + "|" + b;
    if (la === null || lo === null || seen.has(k)) return;
    seen.add(k);
    const [st, d] = ctxState(la, lo, 0, zone);
    if (st !== "out") out.push({ lat: a, lon: b, why, d });
  }
  ok(String(lonS), String(latS), "위도·경도 바꿈");
  for (const [v, why] of ctxVariants(String(latS))) ok(v, String(lonS), "위도 " + why);
  for (const [v, why] of ctxVariants(String(lonS))) ok(String(latS), v, "경도 " + why);
  out.sort((a, b) => a.d - b.d);
  return out.slice(0, limit || 3);
}
const CTX_WMO = [[[0], "맑음"], [[1, 2], "구름조금"], [[3], "흐림"], [[45, 48], "안개"], [[51, 53, 55, 56, 57], "이슬비"],
  [[61, 63, 65, 66, 67, 80, 81, 82], "비"], [[71, 73, 75, 77, 85, 86], "눈"], [[95, 96, 99], "뇌우"]];
const CTX_SYN = { "맑음": ["맑음", "쾌청", "청명", "맑"], "구름조금": ["구름조금", "구름 조금", "대체로맑음", "구름", "맑음"],
  "흐림": ["흐림", "구름많음", "흐리", "흐"], "안개": ["안개", "연무", "흐림"], "이슬비": ["이슬비", "비", "강우"],
  "비": ["비", "강우", "소나기", "우천"], "눈": ["눈", "강설"], "뇌우": ["뇌우", "천둥", "비"] };
function ctxWmo(code) { const c = parseInt(code, 10); if (isNaN(c)) return ""; const hit = CTX_WMO.find(([cs]) => cs.includes(c)); return hit ? hit[1] : ""; }
function ctxWeatherOpt(code, options) {
  const kind = ctxWmo(code); if (!kind) return "";
  const syns = CTX_SYN[kind] || [kind];
  for (const s of syns) for (const o of options || []) if (xvNorm(o) === xvNorm(s)) return o;
  for (const s of syns) for (const o of options || []) if (xvNorm(s) && xvNorm(o).includes(xvNorm(s))) return o;
  return "";
}
function ctxWeatherConflict(typed, code, precip) {
  const t = xvNorm(typed); if (!t) return "";
  const kind = ctxWmo(code), p = Number(precip || 0);
  const dry = ["맑음", "쾌청", "구름조금", "흐림"].some((s) => t.includes(xvNorm(s)));
  const wet = ["비", "눈", "소나기", "뇌우", "강우"].some((s) => t.includes(xvNorm(s)));
  if (dry && !wet && (p >= 1 || ["비", "눈", "뇌우"].includes(kind))) return "관측: " + (kind || "강수") + " · 강수 " + p + "mm";
  if (wet && !dry && p === 0 && ["맑음", "구름조금"].includes(kind)) return "관측: " + kind + " · 강수 0mm";
  return "";
}
`;
