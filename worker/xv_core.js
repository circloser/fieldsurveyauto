// 종이 원본 대조 규칙(입력 화면) — field-survey-db/core/cross_check.py 의 compare_cell 과 같은 규칙.
// 두 구현이 같은 답을 내는지는 field-survey-db/tests/test_cross_check.py 가 tests/xv_vectors.json 으로 시험한다.
// 입력 페이지 스크립트 앞에 그대로 붙는다(전역 함수 xv*). 백틱·달러 중괄호를 쓰지 말 것(String.raw 안).
export const XV_CORE = String.raw`
const XV = { INK_HAS: 0.005, INK_NONE: 0.0015, PX_HAS: 60, PX_MIN: 25, PX_NONE: 12, CONF: 0.8 };
const XV_CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ", XV_JUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ";
const XV_JONG = ["", "ㄱ", "ㄲ", "ㄳ", "ㄴ", "ㄵ", "ㄶ", "ㄷ", "ㄹ", "ㄺ", "ㄻ", "ㄼ", "ㄽ", "ㄾ", "ㄿ", "ㅀ", "ㅁ", "ㅂ", "ㅄ", "ㅅ", "ㅆ", "ㅇ", "ㅈ", "ㅊ", "ㅋ", "ㅌ", "ㅍ", "ㅎ"];
function xvJamo(s) {
  let o = "";
  for (const ch of s) {
    const c = ch.codePointAt(0) - 0xAC00;
    if (c >= 0 && c < 11172) o += XV_CHO[Math.floor(c / 588)] + XV_JUNG[Math.floor((c % 588) / 28)] + XV_JONG[c % 28];
    else o += ch;
  }
  return o;
}
function xvEdit(a, b) {
  a = Array.from(a); b = Array.from(b);
  if (a.join("") === b.join("")) return 0;
  if (!a.length || !b.length) return Math.max(a.length, b.length);
  let prev = b.map((_, j) => j + 1); prev.unshift(0);
  for (let i = 1; i <= a.length; i++) {
    const cur = [i];
    for (let j = 1; j <= b.length; j++) cur.push(Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] !== b[j - 1] ? 1 : 0)));
    prev = cur;
  }
  return prev[b.length];
}
function xvNorm(s) { return String(s == null ? "" : s).normalize("NFKC").replace(/[^\p{L}\p{N}]+/gu, "").toLowerCase(); }
function xvDist(a, b) { return xvEdit(xvJamo(xvNorm(a)), xvJamo(xvNorm(b))); }
function xvNum(s) {
  if (typeof s === "boolean") return null;
  if (typeof s === "number") return isFinite(s) ? s : null;
  const m = /[-+]?\d[\d,]*(?:\.\d+)?|[-+]?\.\d+/.exec(String(s == null ? "" : s).normalize("NFKC"));
  if (!m) return null;
  const v = Number(m[0].replace(/,/g, ""));
  return isFinite(v) ? v : null;
}
function xvInts(s) { return (String(s == null ? "" : s).normalize("NFKC").match(/\d+/g) || []); }
function xvDigits(s) { return xvInts(s).map((g) => (g.length < 2 ? "0" + g : g)).join(""); }
function xvBlank(v) {
  if (v === null || v === undefined || v === false) return true;
  if (Array.isArray(v)) return !v.some((x) => String(x).trim());
  return String(v).trim() === "";
}
function xvList(v) {
  if (v === null || v === undefined || v === false) return [];
  if (Array.isArray(v)) return v.map((x) => String(x).trim()).filter(Boolean);
  const s = String(v).trim(); return s ? [s] : [];
}
function xvHas(sig) {
  const ink = Number(sig.ink || 0), px = sig.px;
  if (px === undefined || px === null) return ink >= XV.INK_HAS;
  return (ink >= XV.INK_HAS && px >= XV.PX_MIN) || px >= XV.PX_HAS;
}
function xvNone(sig) {
  const ink = Number(sig.ink || 0), px = sig.px;
  if (px === undefined || px === null) return ink < XV.INK_NONE;
  return px < XV.PX_NONE || (ink < XV.INK_NONE && px < 2 * XV.PX_NONE);
}
function xvSame(a, b) { const A = new Set(a), B = new Set(b); return A.size === B.size && [...A].every((x) => B.has(x)); }
// 칸 하나 대조 → {v, o?} 또는 null(원본 신호 없음). v: ok · missing · extra · mismatch · weak · choice
// res(이름) → 분류군 식별자(종명 칸, 종 사전으로 찾음) — 둘 다 찾으면 글자 대신 분류군으로 대조:
// 같은 분류군(이명·학명·국명 차이)이면 일치(syn), 다른 분류군이면 글자 하나 차이여도 불일치(tx)
function xvCompare(ftype, typed, sig, res) {
  if (!sig || typeof sig !== "object") return null;
  if (ftype === "check") {
    if (!("chk" in sig)) return null;
    return (typed === true) === !!sig.chk ? { v: "ok" } : { v: "choice", o: !!sig.chk };
  }
  if (ftype === "choice" && "sel" in sig && "mk" in sig) {
    const b = xvList(sig.sel);
    return xvSame(xvList(typed), b) ? { v: "ok" } : { v: "choice", o: [...new Set(b)].sort() };
  }
  if (typeof sig.ink !== "number") return null;
  const cand = String(sig.ocr || "").trim(), strong = Number(sig.conf || 0) >= XV.CONF;
  if (xvBlank(typed)) return xvHas(sig) ? (cand ? { v: "missing", o: cand } : { v: "missing" }) : { v: "ok" };
  if (xvNone(sig)) return { v: "extra" };
  if (!cand) return { v: "ok" };
  if (ftype === "choice") {
    const sel = xvList(sig.sel);
    if (!sel.length) return { v: "ok" };
    return xvSame(xvList(typed), sel) ? { v: "ok" } : { v: strong ? "mismatch" : "weak", o: sel.join(", ") };
  }
  if (ftype === "number") {
    const a = xvNum(typed), b = xvNum(cand);
    if (a === null || b === null || Math.abs(a - b) < 1e-9) return { v: "ok" };
    return { v: strong ? "mismatch" : "weak", o: cand };
  }
  if (ftype === "date" || ftype === "time" || ftype === "datetime") {
    const a = xvDigits(typed), b = xvDigits(cand);
    if (!a || !b || a === b || Number(a) === Number(b)) return { v: "ok" };
    if (xvInts(typed).length === xvInts(cand).length) return { v: strong ? "mismatch" : "weak", o: cand };
    return { v: "weak", o: cand };
  }
  if (sig.raw || Array.isArray(sig.cands)) {          // 종 사전으로 바로잡은 판독 — 원래 판독이나 후보와 같게 옮겼으면 일치
    const t = xvNorm(typed);
    if ((sig.raw && xvNorm(sig.raw) === t) || (Array.isArray(sig.cands) && sig.cands.some((c) => xvNorm(c) === t))) return { v: "ok" };
  }
  if (typeof res === "function") {
    const a = res(String(typed)), b = res(cand);
    if (a && b) {
      if (a === b) return xvNorm(typed) === xvNorm(cand) ? { v: "ok" } : { v: "ok", syn: 1 };
      return { v: strong ? "mismatch" : "weak", o: cand, tx: 1 };
    }
  }
  const d = xvDist(typed, cand);
  if (d === 0) return { v: "ok" };
  if (d >= 2) return { v: strong ? "mismatch" : "weak", o: cand };
  return { v: "weak", o: cand };
}
const XV_STRONG = ["missing", "extra", "mismatch", "choice"];
`;
