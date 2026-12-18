// 데이터 입력 관리 — 템플릿 → 디지털 입력 양식(공유 링크·QR) → 실시간 기록 → 엑셀·현장조사표 PDF.
// 기록은 오토다타 웹(클라우드플레어)에 모였다가 이 PC의 도우미가 관리 키로 가져온다(/api/forms/…, core/forms.py).
const $ = (id) => document.getElementById(id);
let FORMS = [], SELECTED = null, TIMER = null, SYNCING = false, AGAIN = false;   // AGAIN: 가져오는 중에 기간·쪽을 바꿈 → 끝나면 한 번 더
const LAST_COUNT = {};                 // 양식별 마지막으로 본 기록 수(바뀌면 원본 목록·전사 품질을 새로)
const POLL_MS = 5000;
const PAGE_N = 100;                    // 기록 표 한 쪽에 보이는 수(최근 기록부터)
const VIEW = { id: null, q: "", rev: "", day: "all", page: 0, matched: 0 };   // 기록 표가 보고 있는 범위와 그 판(rev)

function showOverlay(m) { $("overlayMsg").textContent = m || "처리 중…"; $("overlay").hidden = false; }
function hideOverlay() { $("overlay").hidden = true; }
function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
function nowText() { const d = new Date(); const p = (n) => String(n).padStart(2, "0"); return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`; }

async function api(url, opts) {
  const r = await fetch(url, opts);
  let d = {};
  try { d = await r.json(); } catch (e) { /* JSON 아님 */ }
  if (!r.ok || d.error) throw new Error(d.error || ("오류 " + r.status));
  return d;
}

// ---- 1. 템플릿 목록 → 양식 만들기
async function loadTemplates() {
  let names = [];
  try { names = (await api("/api/designer/templates")).templates || []; } catch (e) { names = []; }
  $("tplSel").innerHTML = names.length
    ? names.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("")
    : `<option value="">저장된 템플릿이 없습니다 — 템플릿 디자이너에서 먼저 저장하세요</option>`;
  $("publishBtn").disabled = !names.length;
  if ($("reviewTplBtn")) $("reviewTplBtn").disabled = !names.length;
}

$("publishBtn").addEventListener("click", async () => {
  const template = $("tplSel").value;
  if (!template) { alert("템플릿을 고르세요."); return; }
  showOverlay("오토다타 웹에 양식을 만드는 중…");
  $("publishMsg").textContent = "";
  try {
    const d = await api("/api/forms/publish", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ template, title: $("titleInput").value.trim(), gps: $("gpsChk").checked, weather: $("wxChk").checked }),
    });
    $("publishMsg").textContent = `만들었습니다 — 아래 2번에서 공유 링크·QR 을 조사자에게 전하세요.` + (d.form.has_pdf ? "" : " (이 템플릿은 양식 PDF 가 없어 현장조사표 PDF 는 만들 수 없고 엑셀만 됩니다)");
    $("titleInput").value = "";
    await loadForms(d.form.id);
    $("formDetail").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (e) {
    $("publishMsg").textContent = "만들지 못했습니다: " + e.message;
  } finally { hideOverlay(); }
});

// ---- 1-가. 조사표 올리기 → 자동 분석(박스·필수·고르기 목록…) → 검토 → 템플릿 저장 + 양식 만들기
let AUTO = null;          // {doc_id, title, name, pages, boxes}
const TYPE_OPTS = [
  ["text", "글(한 줄)"], ["long", "긴 글"], ["number", "숫자"], ["date", "날짜"], ["time", "시각"],
  ["datetime", "날짜·시각"], ["choice", "고르기(하나)"], ["multi", "고르기(여러 개)"], ["list", "목록에서 고르기"],
];
const CHOICE_T = new Set(["choice", "multi", "list"]);
const FIXED = { title: "제목(머리글)", table: "표(여러 행)", image: "사진", check: "체크" };
// 📋 목록 불러오기 — 자주 쓰는 선택지(기본) + 이 PC 에 저장한 목록(/api/forms/option_sets)
const BUILTIN_SETS = [
  { name: "날씨", options: ["맑음", "구름 조금", "구름 많음", "흐림", "비", "눈", "안개"] },
  { name: "풍향(8방위)", options: ["북", "북동", "동", "남동", "남", "남서", "서", "북서"] },
  { name: "바람 세기", options: ["없음", "약함", "보통", "강함"] },
  { name: "예 / 아니오", options: ["예", "아니오"] },
  { name: "상 / 중 / 하", options: ["상", "중", "하"] },
  { name: "많음 / 보통 / 적음", options: ["많음", "보통", "적음"] },
];
let OPTION_SETS = [];
const GROUP_SEL = new Set();          // '묶기'로 고른 행(박스 번호)
async function loadOptionSets() { try { OPTION_SETS = (await api("/api/forms/option_sets")).sets || []; } catch (e) { OPTION_SETS = []; } }
function allSets() { return BUILTIN_SETS.concat(OPTION_SETS.map((s) => ({ ...s, mine: true }))); }
function presetSelect() {
  return `<select data-k="preset" class="preset" title="자주 쓰는 목록에서 선택지를 채웁니다"><option value="">📋 목록 불러오기…</option>`
    + allSets().map((s, i) => `<option value="${i}">${esc(s.name)}${s.mine ? " (저장한 목록)" : ""} — ${esc(s.options.slice(0, 4).join(", "))}${s.options.length > 4 ? " …" : ""}</option>`).join("")
    + `</select>`;
}

function boxType(b) {
  const f = b.form || {};
  if (f.type === "choice") return f.multiple ? "multi" : (f.display === "list" ? "list" : "choice");
  if ((f.type || "text") === "text" && f.multiline) return "long";
  return f.type || (b.mode === "number" ? "number" : "text");
}
function optLabel(b) {                // 칸을 묶을 때 그 칸의 선택지 이름
  const f = b.form || {};
  return String(f.label || (b.use_anchor && b.anchor && b.anchor.label) || String(b.field || "").replace(/^P\d+_/, "") || "선택지").trim();
}
function boxLabel(b) {
  const f = b.form || {};
  if (f.label) return f.label;
  if (b.use_anchor && b.anchor && b.anchor.label) return b.anchor.label;
  return String(b.field || "").replace(/^P\d+_/, "") || "항목";
}

const drop = $("autoDrop");
$("autoPick").addEventListener("click", () => $("autoFile").click());
$("autoFile").addEventListener("change", () => { const f = $("autoFile").files[0]; if (f) analyze(f); $("autoFile").value = ""; });
["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
drop.addEventListener("drop", (e) => { const f = e.dataTransfer.files && e.dataTransfer.files[0]; if (f) analyze(f); });

async function analyze(file) {
  $("autoMsg").textContent = ""; $("publishMsg").textContent = "";
  showOverlay("조사표를 읽고 입력 칸을 찾는 중… (한글 파일은 PDF 변환에 20초쯤 걸립니다)");
  try {
    const fd = new FormData(); fd.append("file", file);
    AUTO = await api("/api/forms/auto/analyze", { method: "POST", body: fd });
    GROUP_SEL.clear();
    if (!$("titleInput").value.trim() && AUTO.title) $("titleInput").value = AUTO.title;
    // 작성된·스캔 조사표는 칸 이름이 틀리기 쉬워 '검토 없이'를 골랐어도 검토 화면을 먼저 보여 준다
    if ($("autoSkipReview").checked && !AUTO.filled_sample && !AUTO.scanned) { hideOverlay(); await autoPublish(); return; }
    if ($("autoSkipReview").checked) $("autoMsg").textContent = "칸 이름을 확인해야 하는 조사표라 검토 화면을 먼저 보여 드립니다.";
    renderReview();
    $("autoReview").hidden = false; drop.hidden = true;
    $("autoReview").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (e) {
    $("autoMsg").textContent = "분석하지 못했습니다: " + e.message;
  } finally { hideOverlay(); }
}

function renderReview() {
  const live = AUTO.boxes.filter((b) => b.mode !== "title" && !(b.form || {}).skip);
  const nChoice = live.filter((b) => (b.form || {}).type === "choice").length;
  const nReq = live.filter((b) => (b.form || {}).required).length;
  $("rvTitle").textContent = AUTO.title || AUTO.filename || "조사표";
  $("rvSummary").textContent = ` · 입력 항목 ${live.length}개 · 고르기 목록 ${nChoice}개 · 필수 ${nReq}개`
    + (AUTO.dropped && AUTO.dropped.length ? ` · 라벨 칸 ${AUTO.dropped.length}개 제외` : "");
  $("rvName").textContent = `템플릿 이름: ${AUTO.name}`;
  // 작성된 조사표·스캔 조사표 — 칸 이름이 예시 값·글자 인식 때문에 틀릴 수 있다는 안내
  const warn = [];
  if (AUTO.scanned) warn.push("⚠ 스캔 조사표 — 칸 이름을 꼭 확인하세요(글자 인식으로 읽어 틀린 글자가 있을 수 있습니다). "
    + "휴대전화 그림에 적힌 값이 그대로 보입니다. 빈 양식 PDF 를 올리면 더 정확합니다.");
  else if (AUTO.filled_sample) warn.push(`⚠ 작성된 조사표로 보입니다(입력 칸 ${AUTO.filled_sample.of}개 중 ${AUTO.filled_sample.cells}개에 값이 있음) — `
    + "빈 양식(한글에서 ‘PDF로 저장’)을 올리면 칸 이름이 더 정확합니다. 그대로 쓰려면 이름을 확인하세요.");
  $("rvWarn").innerHTML = warn.map(esc).join("<br>");
  $("rvWarn").hidden = !warn.length;
  // 쪽 그림 + 박스
  $("rvPages").innerHTML = AUTO.pages.map((p) => `<div class="rv-page" data-p="${p.page_no}"><img src="/api/pdf/page/${AUTO.doc_id}/${p.page_no}" alt="${p.page_no + 1}쪽"></div>`).join("");
  AUTO.boxes.forEach((b, i) => {
    const pg = AUTO.pages.find((p) => p.page_no === b.page); const host = $("rvPages").querySelector(`[data-p="${b.page}"]`);
    if (!pg || !host) return;
    const d = document.createElement("div"); d.className = "rv-box"; d.dataset.i = i;
    Object.assign(d.style, { left: (b.x0 / pg.width * 100) + "%", top: (b.y0 / pg.height * 100) + "%",
      width: ((b.x1 - b.x0) / pg.width * 100) + "%", height: ((b.y1 - b.y0) / pg.height * 100) + "%" });
    d.innerHTML = `<i>${b.order || i + 1}</i>`;
    d.addEventListener("mouseenter", () => hot(i, true)); d.addEventListener("mouseleave", () => hot(i, false));
    d.addEventListener("click", () => { const r = $("rvTable").querySelector(`tr[data-i="${i}"]`); if (r) r.scrollIntoView({ block: "center", behavior: "smooth" }); });
    host.appendChild(d);
  });
  // 항목 표
  const rows = AUTO.boxes.map((b, i) => {
    const f = b.form || {}, on = !f.skip, fixed = FIXED[b.mode];
    const lead = f.grouped !== undefined ? (AUTO.boxes.find((x) => x.field === f.grouped && (x.form || {}).group_of) || { field: f.grouped }) : null;   // 다른 칸의 묶음에 들어간 칸
    let typeCell, detail = "";
    if (lead && f.pick && f.show_if) {       // 묶음의 글 칸 — 그 선택지를 고르면 이 칸에 글
      typeCell = `<span class="fixed grp">묶음 ‘${esc(boxLabel(lead))}’ 의 글 칸</span>`;
      detail = `<span class="tag">‘${esc(f.show_if.value)}’ 을 고르면 이 칸에 적음</span>`;
    } else if (lead) {
      typeCell = `<span class="fixed grp">묶음 ‘${esc(boxLabel(lead))}’ 의 선택지</span>`;
      detail = `<span class="tag">선택지 이름: ${esc(optLabel(b))}</span>`;
    } else if (f.group_of) {                 // 칸을 묶은 '하나만 고르기'
      const nText = (f.marks || []).filter((m) => m.text).length;
      typeCell = `<span class="fixed grp">하나만 고르기(칸 묶음)</span>`;
      detail = `<input type="text" class="opt" data-k="options" placeholder="선택지 (쉼표로 구분)" value="${esc((f.options || []).join(", "))}" title="묶은 칸 순서대로의 선택지 이름">`
        + (f.group_new ? `<div class="opt-row gkinds" title="칸마다 고르면 √ 를 찍을지, 그 칸에 글을 쓸지">`
            + (f.options || []).map((o, j) => `<label class="gkind"><span>${esc(o)}</span><select data-k="gkind" data-j="${j}">`
              + `<option value="mark">√ 표시</option><option value="text"${((f.marks || [])[j] || {}).text ? " selected" : ""}>글 쓰기</option></select></label>`).join("")
            + `</div>` : "")
        + `<div class="opt-row"><span class="tag" title="PDF 에서 고른 칸에 √(글 칸은 그 칸에 글)">칸 ${(f.marks || []).length}개 · 고른 칸에 √${nText ? ` · 글 칸 ${nText}개` : ""}</span>`
        + `<button type="button" class="mini-btn" data-k="ungroup">묶음 풀기</button></div>`
        + `<input type="text" class="opt" data-k="hint" placeholder="안내 문구(선택)" value="${esc(f.hint || "")}">`;
    } else if (fixed) {
      typeCell = `<span class="fixed">${fixed}</span>`;
      if (b.mode === "table") {
        const cols = b.columns || [], co = f.col_opts || {};
        detail = cols.map((c) => `<span class="tag">${esc(c)}${(f.col_types || {})[c] === "number" ? " · 숫자" : ""}${(co[c] || []).length ? ` · 목록 ${co[c].length}` : ""}</span>`).join("")
          + `<details class="colopts"${Object.keys(co).length ? " open" : ""}><summary>열마다 목록 정하기(그 열은 정해 둔 값에서 고름)</summary>`
          + cols.map((c) => `<div class="colopt"><span title="${esc(c)}">${esc(c)}</span><input type="text" data-k="colopt" data-col="${esc(c)}" placeholder="쉼표로 구분 — 비우면 자유 입력" value="${esc((co[c] || []).join(", "))}"></div>`).join("")
          + `</details>`;
      }
      if (b.mode === "check" && f.group) detail = `<span class="tag">묶음: ${esc(f.group)}</span>`;
    } else {
      const t = boxType(b), ch = CHOICE_T.has(t), marks = (f.marks || []).length;
      typeCell = `<select data-k="type">${TYPE_OPTS.map(([v, l]) => `<option value="${v}"${v === t ? " selected" : ""}>${l}</option>`).join("")}</select>`;
      detail = `<input type="text" class="opt" data-k="options" placeholder="선택지 (쉼표로 구분)" value="${esc((f.options || []).join(", "))}"${ch ? "" : " hidden"}>`
        + (ch ? `<div class="opt-row">${marks ? "" : presetSelect()}`
              + `<button type="button" class="mini-btn" data-k="saveset" title="이 선택지를 목록으로 저장해 다른 칸·양식에서 불러옵니다">목록 저장</button>`
              + `<label class="chk-inline" title="목록에 없는 값은 직접 적을 수 있게"><input type="checkbox" data-k="other"${f.other ? " checked" : ""}> 직접 입력도 받기</label></div>` : "")
        + `<input type="text" class="opt" data-k="hint" placeholder="안내 문구(선택)" value="${esc(f.hint || "")}">`
        + (marks ? `<span class="tag" title="PDF 에서 고른 선택지 네모에 √">□ 선택지 ${marks}개 · PDF 에 √</span>` : "")
        + (f.show_if ? `<span class="tag">‘${esc(f.show_if.value)}’ 고를 때만 보임</span>` : "")
        + (f.unit ? `<span class="tag">단위 ${esc(f.unit)}</span>` : "");
    }
    const req = b.mode === "title" || b.mode === "check" || lead ? "" : `<input type="checkbox" data-k="required"${f.required ? " checked" : ""} title="필수">`;
    const canGroup = on && !lead && !f.group_of && !["title", "table", "image"].includes(b.mode);
    const sel = canGroup ? `<input type="checkbox" data-k="sel"${GROUP_SEL.has(i) ? " checked" : ""} title="묶을 칸으로 고르기">` : "";
    return `<tr data-i="${i}" class="${on ? "" : "off"}${GROUP_SEL.has(i) ? " picked" : ""}">
      <td class="sel">${sel}</td>
      <td><input type="checkbox" data-k="on"${on ? " checked" : ""}${lead ? " disabled" : ""} title="${lead ? "묶음에 들어간 칸 — 묶음을 풀면 다시 넣을 수 있습니다" : "입력 양식에 넣기"}"></td>
      <td class="num">${b.order || i + 1}</td>
      <td><input type="text" data-k="label" value="${esc(b.mode === "title" ? (f.label || AUTO.title || "제목") : boxLabel(b))}"${lead ? " disabled" : ""}></td>
      <td>${typeCell}</td><td style="text-align:center">${req}</td><td>${detail}</td></tr>`;
  });
  $("rvTable").innerHTML = `<thead><tr><th title="여러 칸 중 하나만 고르게 묶을 칸">묶기</th><th>넣기</th><th>#</th><th>항목 이름</th><th>유형</th><th>필수</th><th>선택지 · 안내</th></tr></thead><tbody>${rows.join("")}</tbody>`;
  $("rvTable").querySelectorAll("tr[data-i]").forEach((tr) => {
    const i = +tr.dataset.i;
    tr.addEventListener("mouseenter", () => hot(i, true)); tr.addEventListener("mouseleave", () => hot(i, false));
    tr.addEventListener("input", (e) => onReviewEdit(i, tr, e.target));
    tr.addEventListener("change", (e) => onReviewEdit(i, tr, e.target));
    tr.addEventListener("click", (e) => { const k = e.target.dataset && e.target.dataset.k; if (k === "ungroup") ungroup(i); else if (k === "saveset") saveSet(i); });
  });
  syncBoxes(); groupState();
}

function groupState() {
  const n = GROUP_SEL.size;
  if (!$("rvGroupBtn")) return;                  // 예전 화면 html(캐시) — 묶기 단추가 없다
  $("rvGroupBtn").disabled = n < 2;
  $("rvGroupBtn").textContent = n >= 2 ? `☑ 고른 칸 ${n}개를 ‘하나만 고르기’로 묶기` : "☑ 고른 칸을 ‘하나만 고르기’로 묶기";
}
function numless(s) { return String(s).replace(/^\s*(?:[①-⑳㉑-㉟]\s*|\d{1,2}[.)]\s+)/, ""); }   // 앞 번호(①·1.) 떼기
function commonName(ms) {                // 묶음 이름 짐작 — 체크 칸의 묶음 이름 → 이름의 같은 앞부분
  const g = (ms[0].form || {}).group;
  if (g && ms.every((b) => (b.form || {}).group === g)) return g;
  const names = ms.map((b) => numless(String(b.field || "").replace(/^P\d+_/, "")));
  let p = names[0] || "";
  for (const s of names) while (p && !s.startsWith(p)) p = p.slice(0, -1);
  p = p.replace(/[\s_·:(-]+$/, "");
  return p.length >= 2 ? p : "";
}
function groupSelected() {
  const idx = [...GROUP_SEL].sort((a, b) => a - b);
  if (idx.length < 2) return;
  const ms = idx.map((i) => AUTO.boxes[i]);
  if (new Set(ms.map((b) => b.page)).size > 1) { alert("같은 쪽에 있는 칸만 묶을 수 있습니다."); return; }
  let labels = [];
  for (const b of ms) { const base = optLabel(b); let l = base, n = 2; while (labels.includes(l)) l = `${base} (${n++})`; labels.push(l); }
  // 칸 이름의 번호와 같은 앞부분은 선택지 이름에서 뗀다('하천명_신1_유'·'하천명_신1_무' → '유'·'무', '⑤ 구조물명(기존)'·'⑥ 구조물명(신규)' → '기존'·'신규')
  let core = labels.map(numless);
  if (core.some((l) => !l) || new Set(core).size !== core.length) core = labels.slice();
  let pre = core[0];
  for (const l of core) while (pre && !l.startsWith(pre)) pre = pre.slice(0, -1);
  const cut = Math.max(pre.lastIndexOf("_"), pre.lastIndexOf(" "), pre.lastIndexOf("·"), pre.lastIndexOf("(")) + 1;
  let short = cut > 0 ? core.map((l) => l.slice(cut)) : core;
  if (cut > 0 && pre[cut - 1] === "(") short = short.map((l) => l.replace(/\)$/, ""));
  if (short.every((l) => l.trim()) && new Set(short).size === short.length) labels = short.map((l) => l.trim());
  // 칸마다 √ 표시 또는 글 쓰기 — 이름이 '기타·직접 입력·사유·내용·비고·그 밖'인 글 칸은 글, 나머지는 √(검토 화면에서 바꿀 수 있다)
  const kinds = ms.map((b, j) => (b.mode !== "check" && TEXT_OPT.test(labels[j]) ? "text" : "mark"));
  const name = prompt(`묶은 항목의 이름(조사자에게 보이는 이름)을 적으세요.\n이 칸들 중 하나만 고를 수 있습니다: `
    + labels.map((l, j) => l + (kinds[j] === "text" ? "(글)" : "")).join(" · "), commonName(ms));
  if (name === null) return;
  const first = ms[0], label = name.trim() || labels.join("·");
  // 묶은 항목의 기록 이름(엑셀 열 이름)은 묶음 이름 — 다른 칸과 겹치면 '(2)'
  const taken = new Set(AUTO.boxes.map((b) => b.field));
  const k0 = label.replace(/\s+/g, " ").slice(0, 60).trim();
  let key = k0, n = 2;
  while (taken.has(key)) key = `${k0} (${n++})`;
  const saved = ms.map((b) => ({ field: b.field, mode: b.mode, use_anchor: b.use_anchor, x0: b.x0, y0: b.y0, x1: b.x1, y1: b.y1, form: JSON.parse(JSON.stringify(b.form || {})) }));
  // 묶음 항목은 새 박스(묶은 칸 전체 자리) — 칸들은 그대로 두고 √ 칸은 입력에서 빼고, 글 칸은 그 선택지를 고르면 쓰는 칸으로.
  // 순서 번호는 묶은 칸 중 가장 앞 번호 자리(디자이너에서 순서를 바꾼 템플릿도 묶음이 그 칸들보다 앞에 오게)
  const ords = ms.map((b) => b.order).filter((o) => typeof o === "number" && o > 0);
  const at = ords.length ? Math.min(...ords) : 0;
  AUTO.boxes.forEach((b) => { if ((b.order || 0) >= at && at) b.order += 1; });
  const lead = { field: key, page: first.page, mode: "text", use_anchor: false, order: at || undefined,
                 x0: Math.min(...ms.map((b) => b.x0)), y0: Math.min(...ms.map((b) => b.y0)),
                 x1: Math.max(...ms.map((b) => b.x1)), y1: Math.max(...ms.map((b) => b.y1)),
                 form: { type: "choice", label, options: labels, multiple: false, required: ms.some((b) => !!(b.form || {}).required),
                         marks: ms.map((b, j) => ({ label: labels[j], x0: b.x0, y0: b.y0, x1: b.x1, y1: b.y1, cell: true })),
                         group_of: saved, group_new: true } };
  const li = AUTO.boxes.indexOf(first);
  AUTO.boxes.splice(li, 0, lead);
  ms.forEach((b, j) => setMember(lead, b, j, kinds[j]));
  GROUP_SEL.clear();
  renderReview();
  const r = $("rvTable").querySelector(`tr[data-i="${li}"]`); if (r) r.scrollIntoView({ block: "center", behavior: "smooth" });
}
const TEXT_OPT = /^(?:기타|직접\s*(?:입력|기재|기입)|사유|내용|비고|그\s*[밖외])(?:$|[\s(:：_·\-])/;
const pickHint = (o) => `‘${o}’ 을 고른 경우 적습니다`;
function setMember(lead, b, j, kind) {      // 묶음에 든 칸 j — 'mark' = 입력에서 빼고 묶음이 그 칸에 √, 'text' = 그 선택지를 고르면 그 칸에 글
  const s = lead.form.group_of[j], m = lead.form.marks[j], opt = lead.form.options[j];
  const base = JSON.parse(JSON.stringify(s.form || {}));
  b.mode = s.mode;
  if (kind === "text") {
    for (const k of ["skip", "marks", "options", "multiple", "display", "other", "group"]) delete base[k];
    b.mode = s.mode === "check" ? "text" : s.mode;
    const t = base.type || (s.mode === "number" ? "number" : "text");
    b.form = { ...base, type: ["number", "date", "time", "datetime"].includes(t) ? t : "text",
               label: `${lead.form.label} — ${opt}`, required: true, hint: base.hint || pickHint(opt),
               show_if: { field: lead.field, value: opt }, pick: true, grouped: lead.field };
    if (lead.form.skip) b.form.skip = true;  // 묶음을 양식에서 뺀 상태면 글 칸도 뺀다
    m.text = true;
  } else {
    b.form = { ...base, skip: true, grouped: lead.field };
    delete m.text;
  }
}
function relinkMembers(lead, oldLabel) {   // 묶음의 글 칸 j ↔ 선택지 j — 이름이 바뀌면 조건·이름('보 형식 — 기타')·안내도 자리대로 따라간다
  const f = lead.form || {}, ol = oldLabel === undefined ? f.label : oldLabel;
  (f.group_of || []).forEach((s, j) => {
    const x = AUTO.boxes.find((y) => y !== lead && y.field === s.field && (y.form || {}).grouped === lead.field);
    const xf = x && x.form;
    if (!xf || !xf.pick || !xf.show_if || f.options[j] === undefined) return;
    const old = xf.show_if.value, opt = f.options[j];
    if (!xf.label || xf.label === `${ol} — ${old}`) xf.label = `${f.label} — ${opt}`;
    if (xf.hint === pickHint(old)) xf.hint = pickHint(opt);
    xf.show_if.value = opt;
  });
}
function ungroup(i) {
  const lead = AUTO.boxes[i]; if (!lead) return;
  const saved = (lead.form || {}).group_of || [], key = lead.field, fresh = !!lead.form.group_new;
  const members = AUTO.boxes.filter((x) => x !== lead && (x.form || {}).grouped === key);
  saved.forEach((s, j) => {                 // 예전 묶음은 첫 칸 = 묶음 항목 자신, 나머지 = 묶음에 들어간 칸(칸 이름으로 찾는다)
    const b = j === 0 && !fresh ? lead : (members.find((x) => x.field === s.field) || null);
    if (!b) return;
    Object.assign(b, { field: s.field, mode: s.mode, use_anchor: s.use_anchor, x0: s.x0, y0: s.y0, x1: s.x1, y1: s.y1 }); b.form = s.form;
  });
  for (const x of members) {                // 저장된 모양이 없는 칸도 풀어 둔다
    const xf = x.form || {};
    if (xf.grouped !== key) continue;
    delete xf.grouped; delete xf.skip; delete xf.pick;
    if (xf.show_if && xf.show_if.field === key) delete xf.show_if;
  }
  if (fresh) {                              // 새 묶음 — 묶음 박스를 빼고 번호를 되돌린다
    const at = lead.order || 0;
    AUTO.boxes.splice(i, 1);
    if (at) AUTO.boxes.forEach((b) => { if ((b.order || 0) > at) b.order -= 1; });
    AUTO.boxes.forEach((x) => { const si = (x.form || {}).show_if; if (si && si.field === key) delete x.form.show_if; });
  } else {
    AUTO.boxes.forEach((x) => { const si = (x.form || {}).show_if; if (si && si.field === key && saved[0]) si.field = saved[0].field; });
  }
  GROUP_SEL.clear();
  renderReview();
}
async function saveSet(i) {
  const f = AUTO.boxes[i].form || {}, opts = (f.options || []).filter(Boolean);
  if (!opts.length) { alert("저장할 선택지를 먼저 적으세요."); return; }
  const name = prompt(`이 선택지를 어떤 이름의 목록으로 저장할까요? (같은 이름이면 바꿔 저장)\n${opts.join(", ")}`, boxLabel(AUTO.boxes[i]));
  if (!name || !name.trim()) return;
  try {
    const d = await api("/api/forms/option_sets", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: name.trim(), options: opts }) });
    OPTION_SETS = d.sets || [];
    renderReview();
    $("autoMsg").textContent = `목록 ‘${name.trim()}’ 을 저장했습니다 — 📋 목록 불러오기에서 고를 수 있습니다.`;
  } catch (e) { alert("저장하지 못했습니다: " + e.message); }
}
if ($("rvGroupBtn")) $("rvGroupBtn").addEventListener("click", groupSelected);
$("rvTable").addEventListener("focusout", (e) => {   // 선택지 칸을 떠나면 — 다음 고치기는 그때의 자리로, 받아들이지 않은 글은 되돌린다
  const el = e.target;
  if (!el || !el.dataset || el.dataset.k !== "options" || !AUTO) return;
  delete el._links; delete el._n;
  if (el.classList.contains("bad")) {
    const b = AUTO.boxes[+el.closest("tr").dataset.i];
    if (b) el.value = ((b.form || {}).options || []).join(", ");
    el.classList.remove("bad"); el.title = "묶은 칸 순서대로의 선택지 이름";
  }
});

function hot(i, on) {
  const d = $("rvPages").querySelector(`.rv-box[data-i="${i}"]`), r = $("rvTable").querySelector(`tr[data-i="${i}"]`);
  if (d) { d.classList.toggle("hot", on); if (on) d.scrollIntoView({ block: "nearest" }); }
  if (r) r.classList.toggle("hot", on);
}
function syncBoxes() {
  AUTO.boxes.forEach((b, i) => { const d = $("rvPages").querySelector(`.rv-box[data-i="${i}"]`); if (d) d.classList.toggle("off", !!(b.form || {}).skip); });
}

function onReviewEdit(i, tr, el) {
  const b = AUTO.boxes[i]; const f = (b.form = b.form || {}); const k = el.dataset.k;
  if (k === "sel") { if (el.checked) GROUP_SEL.add(i); else GROUP_SEL.delete(i); tr.classList.toggle("picked", el.checked); groupState(); return; }
  if (k === "preset") {                                // 📋 목록 불러오기 → 선택지 채우기(글 칸이면 '목록에서 고르기'로)
    const s = allSets()[+el.value]; if (!s) return;
    f.options = s.options.slice();
    if (f.type !== "choice") { f.type = "choice"; f.multiple = false; f.display = "list"; f.multiline = false; b.mode = b.mode === "number" ? "text" : b.mode; }
    renderReview(); return;
  }
  if (k === "other") { if (el.checked) f.other = f.other || "직접 입력"; else delete f.other; return; }
  if (k === "gkind") {                                 // 묶음의 칸 j — √ 표시 / 글 쓰기
    const j = +el.dataset.j, s = (f.group_of || [])[j];
    const mb = s && AUTO.boxes.find((x) => x !== b && x.field === s.field && (x.form || {}).grouped === b.field);
    if (mb) setMember(b, mb, j, el.value);
    renderReview(); return;
  }
  if (k === "colopt") {                                // 표 열의 목록
    const col = el.dataset.col, list = el.value.split(/[,，、]/).map((s) => s.trim()).filter(Boolean);
    f.col_opts = f.col_opts || {};
    if (list.length) f.col_opts[col] = list; else delete f.col_opts[col];
    if (!Object.keys(f.col_opts).length) delete f.col_opts;
    if (el.type === "text" && document.activeElement === el) return;   // 쓰는 중에는 다시 그리지 않는다(초점 유지)
    return;
  }
  if (k === "on") {
    if (el.checked) delete f.skip; else f.skip = true;
    if (f.group_of) {                                  // 묶음을 빼면 그 글 칸도 함께 빼고, 다시 넣으면 함께 넣는다
      AUTO.boxes.forEach((x) => { const xf = x.form || {}; if (x !== b && xf.grouped === b.field && xf.pick) { if (el.checked) delete xf.skip; else xf.skip = true; } });
      renderReview(); return;
    }
    tr.classList.toggle("off", !el.checked); syncBoxes();
    const s = tr.querySelector('[data-k="sel"]'); if (s) { s.disabled = !el.checked; if (!el.checked) { s.checked = false; GROUP_SEL.delete(i); tr.classList.remove("picked"); groupState(); } }
  }
  else if (k === "label") { const old = f.label; f.label = el.value.trim(); if (f.group_of) relinkMembers(b, old); }
  else if (k === "required") f.required = el.checked;
  else if (k === "hint") f.hint = el.value.trim();
  else if (k === "options") {
    const before = f.options || [], list = el.value.split(/[,，、]/).map((s) => s.trim()).filter(Boolean);
    if (f.group_of) {                                  // 칸 묶음 — 선택지 j 가 칸 j: 묶은 칸 수만큼, 겹치지 않게 적어야 바뀐다
      const n = (f.marks || []).length, ok = list.length === n && new Set(list).size === n;
      el.classList.toggle("bad", !ok);
      el.title = ok ? "묶은 칸 순서대로의 선택지 이름" : `묶은 칸 ${n}개의 이름을 순서대로, 겹치지 않게 쉼표로 적으세요`;
      if (!ok) return;
    }
    // 그 선택지를 보는 조건 항목은 고치기 시작할 때의 자리로 따라간다(지웠다 다시 쓰거나 이름을 맞바꿔도 섞이지 않게)
    if (!el._links) {
      el._n = before.length;
      el._links = AUTO.boxes.filter((x) => { const xf = x.form || {}; return (xf.show_if || {}).field === b.field && !(f.group_of && xf.grouped === b.field && xf.pick); })
        .map((x) => [x.form.show_if, before.indexOf(x.form.show_if.value)]);
    }
    f.options = list;
    // PDF 의 √ 자리(marks)는 선택지 순서대로 — 이름을 고치면 같은 자리의 이름도 바꾼다
    (f.marks || []).forEach((m, j) => { if (j < list.length) m.label = list[j]; });
    if (list.length === el._n) { for (const [si, j] of el._links) if (j >= 0) si.value = list[j]; }
    else if (el._links.every(([si, j]) => j < 0 || list.includes(si.value))) {   // 선택지를 더하거나 뺐고 조건 값은 그대로 있음 — 새 자리로 다시 잡는다
      el._n = list.length; el._links = el._links.map(([si]) => [si, list.indexOf(si.value)]);
    }
    if (f.group_of) relinkMembers(b);
  }
  else if (k === "type") {
    const t = el.value, wasChoice = f.type === "choice";
    f.type = t === "long" ? "text" : (t === "multi" || t === "list") ? "choice" : t;
    f.multiline = t === "long";
    f.multiple = t === "multi";
    if (t === "list") f.display = "list"; else delete f.display;   // 목록에서 고르기 — 드롭다운(정해 둔 값만)
    if (f.type !== "choice") { delete f.marks; delete f.other; }   // 고르기가 아니면 PDF 의 √ 자리도 쓰지 않는다
    if (f.type === "choice" && !(f.options || []).length) f.options = [];
    b.mode = f.type === "number" ? "number" : (b.mode === "number" ? "text" : b.mode);
    if (f.type !== "choice" && AUTO.boxes.some((x) => ((x.form || {}).show_if || {}).field === b.field)) {
      // 고르기가 아니게 되면 '기타를 고를 때만 보이는' 항목은 늘 보이게
      AUTO.boxes.forEach((x) => { if (((x.form || {}).show_if || {}).field === b.field) delete x.form.show_if; });
    }
    if (wasChoice !== (f.type === "choice") || f.type === "choice") {   // 선택지·목록 단추를 보이거나 숨긴다
      renderReview();
      const o = $("rvTable").querySelector(`tr[data-i="${i}"] [data-k="options"]`);
      if (f.type === "choice" && o && !o.value) o.focus();
    }
  }
}

async function autoPublish() {
  if (!AUTO) return;
  const bad = AUTO.boxes.find((b) => !(b.form || {}).skip && (b.form || {}).type === "choice" && !(b.form.options || []).length);
  if (bad) { alert(`'${boxLabel(bad)}' 의 선택지를 쉼표로 적어 주세요.`); return; }
  showOverlay("템플릿을 저장하고 오토다타 웹에 양식을 만드는 중…");
  try {
    const d = await api("/api/forms/auto/publish", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ doc_id: AUTO.doc_id, name: AUTO.name, boxes: AUTO.boxes,
                             title: $("titleInput").value.trim() || AUTO.title, gps: $("gpsChk").checked, weather: $("wxChk").checked }),
    });
    $("publishMsg").textContent = `만들었습니다 — 템플릿 '${d.template}' 으로 저장하고 디지털 양식을 공개했습니다. 아래 2번의 공유 링크·QR 을 조사자에게 전하세요.`;
    resetAuto(); $("titleInput").value = "";
    await loadTemplates();
    await loadForms(d.form.id);
    $("formDetail").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (e) {
    $("autoMsg").textContent = "만들지 못했습니다: " + e.message;
    loadTemplates();
  } finally { hideOverlay(); }
}
function resetAuto() { AUTO = null; GROUP_SEL.clear(); $("autoReview").hidden = true; drop.hidden = false; $("rvPages").innerHTML = ""; $("rvTable").innerHTML = ""; }
$("autoPublishBtn").addEventListener("click", autoPublish);
// 저장된 템플릿 → 같은 검토 화면(목록에서 고르기·칸 묶기·필수를 정하고 만들기)
if ($("reviewTplBtn")) $("reviewTplBtn").addEventListener("click", async () => {
  const template = $("tplSel").value;
  if (!template) { alert("템플릿을 고르세요."); return; }
  $("publishMsg").textContent = ""; $("autoMsg").textContent = "";
  showOverlay("템플릿을 불러오는 중…");
  try {
    AUTO = await api("/api/forms/auto/from_template", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ template }) });
    GROUP_SEL.clear();
    if (!$("titleInput").value.trim() && AUTO.title) $("titleInput").value = AUTO.title;
    renderReview();
    $("autoReview").hidden = false; drop.hidden = true;
    $("autoReview").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (e) {
    $("publishMsg").textContent = "검토 화면을 열지 못했습니다: " + e.message;
  } finally { hideOverlay(); }
});
$("autoCancelBtn").addEventListener("click", () => { resetAuto(); $("autoMsg").textContent = ""; });

// ---- 2. 만든 양식 목록·공유
async function loadForms(selectId) {
  try {
    const d = await api("/api/forms");
    FORMS = d.forms || [];
    const w = $("srvWarn");
    if (w) w.hidden = !!d.origin;           // 입력 양식 서버가 연결되지 않았으면 안내(기관마다 자기 서버)
  } catch (e) { FORMS = []; }
  if (selectId) SELECTED = selectId;
  if (SELECTED && !FORMS.find((f) => f.id === SELECTED)) SELECTED = null;
  renderList();
  renderDetail();
  if (SELECTED) refreshEntries(true);
}

function renderList() {
  const host = $("formList"); host.innerHTML = "";
  if (!FORMS.length) {
    host.innerHTML = `<li class="empty-hint">아직 만든 양식이 없습니다 — 1번에서 조사표를 올리거나 템플릿을 골라 만드세요.</li>`;
    return;
  }
  FORMS.forEach((f) => {
    const li = document.createElement("li"); li.className = "tpl-item" + (f.id === SELECTED ? " on" : "");
    li.innerHTML = `<span class="tpl-name">📲 ${esc(f.title)}</span>
      <span class="tpl-sub">${esc(f.template)} · ${esc((f.created || "").slice(0, 10))} · ${f.count || 0}건${f.project ? ` · 📁 ${esc(f.project_title || "프로젝트")}${String(f.imported || "") ? " (받아 옴)" : ""}` : ""}</span>
      <span class="form-state ${f.web_cleared ? "cleared" : (f.closed ? "closed" : "")}">${f.web_cleared ? "웹에서 비움 · PC 보관" : (f.closed ? "입력 닫힘" : "입력 열림")}</span>
      <button class="tpl-load" data-id="${esc(f.id)}">${f.id === SELECTED ? "보는 중" : "선택"}</button>`;
    li.querySelector(".tpl-load").addEventListener("click", () => selectForm(f.id));
    host.appendChild(li);
  });
}

function ymd(d) { return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; }

function viewQuery() {
  const p = new URLSearchParams({ limit: PAGE_N, offset: VIEW.page * PAGE_N });
  const today = new Date();
  if (VIEW.day === "today") { p.set("day_from", ymd(today)); p.set("day_to", ymd(today)); }
  else if (VIEW.day === "7d") { const a = new Date(today); a.setDate(a.getDate() - 6); p.set("day_from", ymd(a)); }
  else if (/^\d{4}-\d{2}-\d{2}$/.test(VIEW.day)) { p.set("day_from", VIEW.day); p.set("day_to", VIEW.day); }
  return p.toString();
}

function renderView(d) {
  VIEW.matched = d.matched || 0;
  const sel = $("dayPick");
  const fixed = [["all", `전체 기간 (${d.total || 0}건)`], ["7d", "최근 7일"], ["today", "오늘"]];
  sel.innerHTML = fixed.map(([v, t]) => `<option value="${v}">${t}</option>`).join("")
    + (d.days || []).map((x) => `<option value="${esc(x.day)}">${esc(x.day || "날짜 없음")} (${x.n}건)</option>`).join("");
  sel.value = VIEW.day;
  if (sel.value !== VIEW.day) { sel.value = "all"; }
  const pages = Math.max(1, Math.ceil(VIEW.matched / PAGE_N));
  const a = VIEW.matched ? VIEW.page * PAGE_N + 1 : 0, b = Math.min(VIEW.matched, (VIEW.page + 1) * PAGE_N);
  $("pageInfo").textContent = `${a}–${b} / ${VIEW.matched}건` + (pages > 1 ? ` (${VIEW.page + 1}/${pages}쪽)` : "");
  $("pagePrev").disabled = VIEW.page <= 0;
  $("pageNext").disabled = VIEW.page + 1 >= pages;
}

function setView(day, page) {
  VIEW.day = day; VIEW.page = Math.max(0, page); VIEW.rev = "";
  refreshEntries(false);
}
$("dayPick").addEventListener("change", (ev) => setView(ev.target.value, 0));
$("pagePrev").addEventListener("click", () => setView(VIEW.day, VIEW.page - 1));
$("pageNext").addEventListener("click", () => setView(VIEW.day, VIEW.page + 1));

function selectForm(id) {
  if (id !== SELECTED) Object.assign(VIEW, { id: null, rev: "", day: "all", page: 0 });
  SELECTED = id;
  renderList();
  renderDetail();
  refreshEntries(true);
}

function current() { return FORMS.find((f) => f.id === SELECTED) || null; }

function renderDetail() {
  const f = current();
  const on = !!f;
  $("formDetail").hidden = !on; $("entriesCard").hidden = !on; $("exportCard").hidden = !on;
  if (!on) { stopTimer(); return; }
  $("qrImg").src = `/api/forms/${f.id}/qr.svg?t=${Date.now()}`;
  $("shareTitle").textContent = f.title;
  $("shareLink").value = f.share_url;
  $("openLink").href = f.share_url;
  $("shareMeta").textContent = `템플릿 ${f.template} · 만든 날 ${(f.created || "").replace("T", " ").slice(0, 16)}`
    + (f.gps ? " · 위치(GPS) 기록" : "") + ` · ${f.closed ? "입력 닫힘" : "입력 열림"}`
    + (f.synced ? ` · 마지막 가져오기 ${f.synced.replace("T", " ").slice(0, 16)}` : "")
    + (f.web_cleared ? ` · 웹에서 비움 ${localTime(f.web_cleared)} — 링크는 더 이상 열리지 않고, 기록·사진은 이 PC 에 있습니다` : "");
  $("closeBtn").textContent = f.closed ? "▶ 입력 다시 열기" : "⏸ 입력 닫기";
  $("closeBtn").hidden = !!f.web_cleared;
  $("excelBtn").href = `/api/forms/${f.id}/excel`;
  $("pdfBtn").href = `/api/forms/${f.id}/pdf`;
  $("proofBtn").href = `/api/forms/${f.id}/pdf?proof=1`;
  $("proofBtn").setAttribute("aria-disabled", f.has_pdf ? "false" : "true");
  $("pdfBtn").setAttribute("aria-disabled", f.has_pdf ? "false" : "true");
  $("pdfBtn").title = f.has_pdf ? "" : "이 양식의 템플릿에는 양식 PDF 가 없어 조사표 PDF 를 만들 수 없습니다";
  $("exportMsg").textContent = f.has_pdf ? "" : "이 템플릿은 양식 PDF 없이 저장되어 현장조사표 PDF 는 만들 수 없습니다. 템플릿 디자이너에서 양식 PDF 를 연 채로 저장한 뒤 양식을 다시 만들면 됩니다.";
  const paper = !!(f.has_pdf && f.view_pages > 0) && !f.web_cleared;   // 종이 원본 대조는 조사표 그림(양식 PDF)이 있는 양식만(웹에서 비운 양식은 웹 기능 없음)
  $("sheetCard").hidden = !paper;
  if (paper) { tLink(f); loadSheets(); }
  $("ctxCard").hidden = !!f.web_cleared; if (!f.web_cleared) renderCtx(f);
  renderWS(); loadWS();
  startTimer();
}

// ---- 웹 저장공간 절약(core/web_storage.py) — 사진 지우기 설정·백업·웹에서 비우기
let WS = null, WS_AT = 0;
function localTime(iso) { const d = new Date(iso); return isNaN(d) ? String(iso || "") : `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`; }
function fmtBytes(n) { n = Number(n) || 0; return n >= 1 << 30 ? (n / (1 << 30)).toFixed(2) + "GB" : n >= 1 << 20 ? (n / (1 << 20)).toFixed(1) + "MB" : Math.max(0, Math.round(n / 1024)) + "KB"; }
async function loadWS() { try { WS = await api("/api/forms/web_storage"); WS_AT = Date.now(); } catch (e) { WS = null; } renderWS(); }
function renderWS() {
  const f = current(), box = $("wsBox");
  if (!box) return;
  if (!f || !WS) { box.hidden = !f; return; }
  box.hidden = false;
  const s = WS.settings || {}, fs = (WS.forms || []).find((x) => x.id === f.id) || {}, ph = fs.photos || {};
  const webB = fs.web_bytes != null ? fs.web_bytes : f.web_bytes;
  $("wsSum").textContent = f.web_cleared ? "웹에서 비움(기록·사진은 이 PC 에 보관)"
    : `이 양식 웹 ${webB != null ? fmtBytes(webB) : "?"} · 사진 ${ph.local || 0}장 중 웹에서 지운 ${ph.released || 0}장 · 모든 양식 웹 ${fmtBytes(WS.web_bytes)}`;
  const L = [];
  if (!f.web_cleared) {
    if (!s.photo_release) L.push("사진 지우기가 꺼져 있습니다 — 웹의 사진은 양식을 지울 때까지 남습니다.");
    else {
      if (ph.waiting) L.push(`받은 지 ${s.days}일이 안 된 사진 ${ph.waiting}장 — ${ph.next_at ? localTime(ph.next_at).slice(0, 10) + "부터" : "날이 지나면"} 웹에서 지웁니다.`);
      if (ph.need_backup) L.push(`<b>백업 뒤에 지울 사진 ${ph.need_backup}장</b> — ${s.auto_backup_days ? `자동 백업(${s.auto_backup_days}일마다)을 기다리거나 ` : ""}📦 지금 백업을 누르세요.`);
      if (ph.due) L.push(`지금 지울 수 있는 사진 ${ph.due}장 — 가져오기 때 한 시간에 한 번 저절로(또는 🧽 지금 정리).`);
    }
    if (ph.broken) L.push(`<span class="warn">이 PC 에 파일이 없는 사진 ${ph.broken}장 — 이 사진들은 웹에서 지우지 않습니다.</span>`);
    if (f.release_error) L.push(`<span class="warn">마지막 정리 실패: ${esc(f.release_error)}</span>`);
  }
  $("wsLines").innerHTML = L.map((x) => `<div>${x}</div>`).join("");
  $("wsReleaseBtn").hidden = !!f.web_cleared || !s.photo_release;
  $("wsClearBtn").hidden = !!f.web_cleared;
  $("wsClearBtn").disabled = !fs.can_clear;
  $("wsClearWhy").textContent = f.web_cleared ? "" : (fs.can_clear ? "웹의 기록·사진·그림을 모두 지울 수 있습니다(이 PC 에는 그대로)." : (fs.clear_why || ""));
  const a = document.activeElement;
  if (a !== $("wsDays")) $("wsDays").value = s.days || 30;
  if (a !== $("wsAuto")) $("wsAuto").value = s.auto_backup_days != null ? s.auto_backup_days : 7;
  if (a !== $("wsDir")) $("wsDir").value = s.backup_dir || "";
  $("wsOn").checked = !!s.photo_release;
  $("wsBackupInfo").textContent = WS.backup ? `마지막 백업 ${localTime(WS.backup.at)} · ${fmtBytes(WS.backup.size)} · 파일 ${WS.backup.files}개` : "아직 백업이 없습니다.";
}
async function wsSave(changes) {
  try { WS = await api("/api/forms/web_storage", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(changes) }); WS_AT = Date.now(); $("wsMsg").textContent = "저장했습니다."; }
  catch (e) { $("wsMsg").textContent = "저장하지 못했습니다: " + e.message; }
  renderWS();
}
$("wsOn").addEventListener("change", () => wsSave({ photo_release: $("wsOn").checked }));
$("wsDays").addEventListener("change", () => wsSave({ days: Number($("wsDays").value) }));
$("wsAuto").addEventListener("change", () => wsSave({ auto_backup_days: Number($("wsAuto").value) }));
$("wsDirSave").addEventListener("click", () => wsSave({ backup_dir: $("wsDir").value.trim() }));
$("wsBackupBtn").addEventListener("click", async () => {
  showOverlay("백업을 만드는 중… (사진이 많으면 몇 분 걸릴 수 있습니다)");
  try { const d = await api("/api/forms/backup", { method: "POST" }); WS = d; WS_AT = Date.now(); $("wsMsg").textContent = `백업했습니다 — ${d.made.path}`; }
  catch (e) { $("wsMsg").textContent = "백업하지 못했습니다: " + e.message; } finally { hideOverlay(); renderWS(); }
});
$("wsOpenBtn").addEventListener("click", async () => {
  try { await api("/api/forms/backup/open", { method: "POST" }); } catch (e) { $("wsMsg").textContent = e.message; }
});
$("wsReleaseBtn").addEventListener("click", async () => {
  const f = current(); if (!f) return;
  showOverlay("지울 때가 된 사진을 확인하는 중…");
  try {
    const d = await api(`/api/forms/${f.id}/release_now`, { method: "POST" });
    Object.assign(f, d.form || {});
    $("wsMsg").textContent = d.released_now ? `사진 ${d.released_now}장을 웹에서 지웠습니다(이 PC 에는 그대로).` : "지금 지울 사진이 없습니다.";
    if (d.kept) $("wsMsg").textContent += ` 파일이 받을 때와 달라 남긴 사진 ${d.kept}장.`;
  } catch (e) { $("wsMsg").textContent = "정리하지 못했습니다: " + e.message; } finally { hideOverlay(); loadWS(); }
});
$("wsClearBtn").addEventListener("click", async () => {
  const f = current(); if (!f) return;
  if (!confirm(`'${f.title}' 의 웹 기록·사진·쪽 그림을 모두 지웁니다.\n\n`
    + "· 먼저 마지막으로 가져오고, 사진을 다 받았는지 확인한 뒤 백업을 만듭니다.\n"
    + "· 이 PC 의 기록·사진·엑셀·PDF 내보내기는 그대로입니다.\n"
    + "· 조사자 링크는 더 이상 열리지 않고, 이 양식은 다시 열 수 없습니다.\n\n웹에서 비울까요?")) return;
  showOverlay("마지막으로 가져오고 백업한 뒤 웹에서 비우는 중…");
  try {
    const d = await api(`/api/forms/${f.id}/web_clear`, { method: "POST" });
    Object.assign(f, d.form || {});
    $("wsMsg").textContent = `웹에서 비웠습니다 — 백업: ${d.backup.path}`;
    renderList(); renderDetail();
  } catch (e) { alert("웹에서 비우지 못했습니다: " + e.message); } finally { hideOverlay(); loadWS(); }
});

// ---- 현장 맥락 · 조사구역 · 종 목록 · 조사자 링크(core/fieldctx.py)
const CTX_NAME = { zone: "조사구역", zone_code: "구역 코드", lat: "위도", lon: "경도", coord: "좌표", date: "오늘 날짜", time: "지금 시각",
                   weather: "기상 관측", temp: "기온 관측", surveyor: "조사자(링크)", org: "조사 기관(링크)", license: "자격 번호(링크)",
                   approver: "확인자(승인)", species: "종 목록", sci: "학명(종 목록)" };
function renderCtx(f) {
  const def = f.definition || { fields: [] };
  const items = [];
  for (const x of def.fields || []) {
    if (x.ctx) items.push(`${esc(x.label || x.key)} ← ${CTX_NAME[x.ctx] || x.ctx}`);
    for (const [c, k] of Object.entries(x.col_ctx || {})) items.push(`${esc(x.label || x.key)}·${esc(c)} ← ${CTX_NAME[k] || k}`);
  }
  $("ctxFields").innerHTML = items.length ? "칸별 출처: " + items.join(" · ") + (def.weather ? "" : " · <i>날씨 자동 입력은 양식을 만들 때 켭니다</i>") : "이 양식에는 맥락 출처로 채울 칸이 없습니다(라벨로 찾지 못함).";
  $("zoneInfo").textContent = (f.zones || []).length ? `${f.zones.length}개 — ` + f.zones.slice(0, 4).map((z) => z.name).join(", ") + (f.zones.length > 4 ? " …" : "") : "아직 없음";
  if (f.sp_ver && SP_STATUS && (SP_STATUS.groups || []).length) spGroups(SP_STATUS.groups, f.sp_groups || []); else $("spGroups").hidden = true;   // 양식마다 그 양식의 분류군
  $("spInfo").textContent = f.species_n ? (f.sp_ver ? `${f.sp_ver} · ${(f.sp_groups || []).join("·")} ${f.species_n}종${f.sp_occ ? ` · 출현 기록 ${f.sp_occ}건` : ""}` : `${f.species_n}종`) : "아직 없음";
  const sv = f.surveyors || [];
  $("svTable").innerHTML = sv.length ? `<thead><tr><th>조사자</th><th>소속</th><th>자격 번호</th><th>기한</th><th>링크</th><th></th></tr></thead><tbody>`
    + sv.map((s) => `<tr><td>${esc(s.name)}</td><td>${esc(s.org || "")}</td><td>${esc(s.license || "")}</td><td>${esc(s.expires || "")}</td>`
      + `<td>${s.revoked ? '<span class="badge bad">취소됨</span>' : `<button class="mini-btn" data-sv-copy="${esc(s.sid)}">📋 복사</button> <a class="mini-btn" target="_blank" rel="noopener" href="/api/forms/${f.id}/surveyors/${esc(s.sid)}/qr.svg">QR</a>`}</td>`
      + `<td>${s.revoked ? "" : `<button class="mini-btn danger" data-sv-revoke="${esc(s.sid)}">취소</button>`}</td></tr>`).join("") + "</tbody>" : "";
}
async function ctxUpload(kind, file) {
  const f = current(); if (!f || !file) return;
  const fd = new FormData(); fd.append("file", file, file.name);
  showOverlay(kind === "zones" ? "조사구역을 올리는 중…" : "종 목록을 올리는 중…");
  try {
    const d = await api(`/api/forms/${f.id}/${kind}`, { method: "POST", body: fd });
    if (kind === "zones") { f.zones = d.zones; $("ctxMsg").textContent = `조사구역 ${d.zones.length}개를 올렸습니다 — 입력 화면을 다시 열면 위치로 구역 칸을 채웁니다.`; }
    else spDone(f, d);
    renderCtx(f);
  } catch (e) { $("ctxMsg").textContent = "올리지 못했습니다: " + e.message; } finally { hideOverlay(); }
}
// 국가생물종목록 — 조사 분류군(관리분류군) 고르기
let SP_STATUS = null;                                  // 이 PC 의 종 사전(판·관리분류군) — 국가생물종목록을 쓰는 양식에서 분류군 바꾸기
async function loadSpStatus() { try { SP_STATUS = await api("/api/species"); } catch (e) { SP_STATUS = null; } const f = current(); if (f && !$("ctxCard").hidden) renderCtx(f); }
loadSpStatus();
function spDone(f, d) {
  if (d.form) Object.assign(f, d.form);
  if (d.ver) loadSpStatus();
  if (d.need_groups) { spGroups(d.groups || [], []); $("ctxMsg").textContent = `${d.ver} 을 이 PC 에 저장했습니다 — 조사 분류군을 골라 보내세요.`; return; }
  if (d.groups && d.all_groups) spGroups(d.all_groups, d.groups);
  f.species_n = d.species;
  $("ctxMsg").textContent = d.ver
    ? `${d.ver} 에서 ${d.groups.join("·")} ${d.species}종(이명 ${d.alias}개)을 보냈습니다 — 예: ${(d.sample || []).map((x) => x[0] + " " + x[1]).join(", ")}. 분류군을 바꾸려면 아래에서 고르세요.`
    : `종 목록 ${d.species}종을 올렸습니다(예: ${(d.sample || []).map((x) => x[0] + (x[1] ? " " + x[1] : "")).join(", ")}).`;
}
function spGroups(all, on) {
  $("spGList").innerHTML = all.map((g) => `<label><input type="checkbox" value="${esc(g.name)}"${on.includes(g.name) ? " checked" : ""}> ${esc(g.name)} <span class="muted">${g.n}</span></label>`).join("");
  $("spGroups").hidden = !all.length;
}
$("spGApply").addEventListener("click", async () => {
  const f = current(); if (!f) return;
  const groups = Array.from($("spGList").querySelectorAll("input:checked")).map((x) => x.value);
  if (!groups.length) { $("ctxMsg").textContent = "조사 분류군을 하나 이상 고르세요."; return; }
  showOverlay("종 사전을 보내는 중…");
  try { const d = await api(`/api/forms/${f.id}/species/nsl`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ groups }) }); spDone(f, d); renderCtx(f); }
  catch (e) { $("ctxMsg").textContent = "보내지 못했습니다: " + e.message; } finally { hideOverlay(); }
});
$("spOccPick").addEventListener("click", () => $("spOccFile").click());
$("spOccFile").addEventListener("change", async () => {
  const x = $("spOccFile").files[0]; $("spOccFile").value = ""; if (!x) return;
  const fd = new FormData(); fd.append("file", x, x.name);
  showOverlay("출현 기록을 더하는 중…");
  try {
    const d = await api("/api/species/occurrence", { method: "POST", body: fd });
    $("ctxMsg").textContent = `출현 기록 ${d.used}건(자리 ${d.sites}곳)을 더했습니다 — 국가생물종목록을 쓰는 양식 ${d.resent}개에 다시 보냈습니다.`
      + (d.n_unmatched ? ` 종을 찾지 못한 이름 ${d.n_unmatched}개(예: ${d.unmatched.slice(0, 5).join(", ")}).` : "")
      + (d.skipped ? ` 날짜·조사구역(위도·경도)을 읽지 못해 건너뛴 줄 ${d.skipped}개.` : "") + (d.failed.length ? ` 보내지 못함: ${d.failed.join(" / ")}` : "");
    await loadForms(SELECTED);
  } catch (e) { $("ctxMsg").textContent = "출현 기록을 더하지 못했습니다: " + e.message; } finally { hideOverlay(); }
});
$("spOccClear").addEventListener("click", async () => {
  if (!confirm("올린 출현 기록을 지울까요? (받아 둔 기록에서 센 출현은 남습니다)")) return;
  showOverlay("출현 기록을 지우는 중…");
  try { const d = await api("/api/species/occurrence/clear", { method: "POST" }); $("ctxMsg").textContent = `올린 출현 기록을 지웠습니다 — 양식 ${d.resent}개에 다시 보냈습니다.` + (d.failed.length ? ` 보내지 못함: ${d.failed.join(" / ")}` : ""); await loadForms(SELECTED); }
  catch (e) { $("ctxMsg").textContent = "지우지 못했습니다: " + e.message; } finally { hideOverlay(); }
});
$("spAliasPick").addEventListener("click", () => $("spAliasFile").click());
$("spAliasFile").addEventListener("change", async () => {
  const x = $("spAliasFile").files[0]; $("spAliasFile").value = ""; if (!x) return;
  const fd = new FormData(); fd.append("file", x, x.name);
  showOverlay("이명을 더하는 중…");
  try {
    const d = await api("/api/species/aliases", { method: "POST", body: fd });
    $("ctxMsg").textContent = `${d.kind}에서 이명 ${d.added}개를 더했습니다(모두 ${d.total}개) — 국가생물종목록을 쓰는 양식 ${d.resent}개에 다시 보냈습니다.`
      + (d.n_unmatched ? ` 정명을 찾지 못한 줄 ${d.n_unmatched}개(예: ${d.unmatched.slice(0, 5).join(", ")}).` : "") + (d.failed.length ? ` 보내지 못함: ${d.failed.join(" / ")}` : "");
    await loadForms(SELECTED);
  } catch (e) { $("ctxMsg").textContent = "이명을 더하지 못했습니다: " + e.message; } finally { hideOverlay(); }
});
let GBIF_POLLING = false;
async function gbifPoll() {                            // GBIF 이명 가져오기 — 진행을 묻는다(페이지를 다시 열어도 이어서)
  if (GBIF_POLLING) return;
  GBIF_POLLING = true; $("spGbif").disabled = true;
  let miss = 0;
  try {
    for (;;) {
      let st;
      try { st = await api("/api/species/gbif"); miss = 0; }
      catch (e) {                                      // 한두 번 못 물어도 작업은 계속 — 잠시 뒤 다시
        if (++miss >= 5) { $("ctxMsg").textContent = "GBIF 가져오기 진행을 알 수 없습니다(도우미에 연결 안 됨): " + e.message; break; }
        await new Promise((r) => setTimeout(r, 3000));
        continue;
      }
      if (st.state === "run") {
        $("ctxMsg").textContent = "GBIF 에서 이명을 가져오는 중…" + (st.total ? ` ${st.done}/${st.total}종` : "");
        await new Promise((r) => setTimeout(r, 1500));
        continue;
      }
      if (st.state === "ok") {
        const d = st.result;
        $("ctxMsg").textContent = `GBIF 에서 ${d.groups.join("·")} ${d.taxa}종 중 ${d.matched}종을 찾아 이명 ${d.n}개(학명 동의어 ${d.sci} · 한글 이름 ${d.ko}, 새로 더한 것 ${d.added})를 두었습니다 — 양식 ${d.resent}개에 다시 보냈습니다.`
          + (d.net_failed ? ` 묻지 못한 ${d.net_failed}종은 다시 누르면 이어서 묻습니다.` : "") + (d.failed.length ? ` 보내지 못함: ${d.failed.join(" / ")}` : "") + ` 출처: ${d.cite}`;
        await loadForms(SELECTED);
        loadSpStatus();
      } else if (st.state === "err") $("ctxMsg").textContent = "GBIF 이명을 가져오지 못했습니다: " + st.error;
      else $("ctxMsg").textContent = "GBIF 가져오기가 멈췄습니다(도우미를 다시 시작함) — 다시 누르면 물어 둔 종은 건너뛰고 이어서 묻습니다.";
      break;
    }
  } finally { GBIF_POLLING = false; $("spGbif").disabled = false; }
}
$("spGbif").addEventListener("click", async () => {
  const groups = $("spGroups").hidden ? [] : Array.from($("spGList").querySelectorAll("input:checked")).map((x) => x.value);
  if (!confirm(`${groups.length ? groups.join("·") : "양식들이 쓰는 조사 분류군"}의 종마다 GBIF(세계생물다양성정보기구)에 물어 학명 동의어·한글 이름을 이명으로 더할까요?
`
    + "인터넷 연결이 필요하고, 종이 많으면 오래 걸립니다(조류 약 3분 · 관속식물류 약 25분 · 곤충류 1~2시간). 화면을 닫아도 이어서 하고, 물어 둔 종은 다시 묻지 않습니다.")) return;
  try { await api("/api/species/gbif", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ groups }) }); }
  catch (e) { if (!/이미/.test(e.message)) { $("ctxMsg").textContent = "GBIF 이명을 가져오지 못했습니다: " + e.message; return; } }   // 이미 하는 중이면 그 진행을 보여 줌
  gbifPoll();
});
api("/api/species/gbif").then((st) => { if (st.state === "run") gbifPoll(); }).catch(() => {});
$("zonePick").addEventListener("click", () => $("zoneFile").click());
$("zoneFile").addEventListener("change", () => { const x = $("zoneFile").files[0]; $("zoneFile").value = ""; ctxUpload("zones", x); });
$("spPick").addEventListener("click", () => $("spFile").click());
$("spFile").addEventListener("change", () => { const x = $("spFile").files[0]; $("spFile").value = ""; ctxUpload("species", x); });
$("svIssue").addEventListener("click", async () => {
  const f = current(); if (!f) return;
  try {
    const d = await api(`/api/forms/${f.id}/surveyors`, { method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ name: $("svName").value, org: $("svOrg").value, license: $("svLic").value, days: Number($("svDays").value) || 90 }) });
    Object.assign(f, d.form); renderCtx(f);
    $("svName").value = ""; $("svLic").value = "";
    $("ctxMsg").textContent = `${d.surveyor.name} 님의 조사자 링크를 만들었습니다(${d.surveyor.expires}까지) — '복사' 또는 QR 로 그 사람에게만 주세요.`;
  } catch (e) { $("ctxMsg").textContent = "만들지 못했습니다: " + e.message; }
});
$("svTable").addEventListener("click", async (e) => {
  const f = current(); if (!f) return;
  const c = e.target.closest("[data-sv-copy]"), r = e.target.closest("[data-sv-revoke]");
  if (c) {
    const s = (f.surveyors || []).find((x) => x.sid === c.dataset.svCopy); if (!s) return;
    try { await navigator.clipboard.writeText(s.url); c.textContent = "✅ 복사됨"; } catch (err) { prompt("조사자 링크", s.url); }
    setTimeout(() => (c.textContent = "📋 복사"), 1500);
  } else if (r) {
    if (!confirm("이 조사자 링크를 취소할까요? 그 링크로 보낸 기록은 '인증 안 됨'으로 들어옵니다.")) return;
    try { const d = await api(`/api/forms/${f.id}/surveyors/${r.dataset.svRevoke}/revoke`, { method: "POST" }); Object.assign(f, d.form); renderCtx(f); }
    catch (err) { alert(err.message); }
  }
});
$("entryTable").addEventListener("click", async (e) => {      // 확인자 승인 · 취소
  const b = e.target.closest("[data-approve]"); if (!b) return;
  const f = current(); if (!f) return;
  const un = b.dataset.un === "1", fix = b.dataset.fix === "1";
  let name = "", note = "";
  if (!un) {
    try { name = localStorage.getItem("autodata_approver") || ""; } catch (err) {}
    if (fix) {
      note = prompt("조사자에게 알릴 보완 내용 (예: 사진이 흐립니다 — 다시 찍어 주세요)"); if (!note) return;
      if (!name) { name = prompt("검토자 이름", name); if (!name) return; }
    } else {
      name = prompt("승인자 이름 — 현장조사표 PDF·엑셀의 확인자 칸에 들어갑니다. 승인 뒤 값이 바뀌면 승인이 무효가 됩니다.", name);
      if (!name) return;
    }
    try { localStorage.setItem("autodata_approver", name); } catch (err) {}
  }
  try {
    const r = await api(`/api/forms/${f.id}/approve`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ entry: b.dataset.approve, name, note, fix, unapprove: un }) });
    if (r.warn) alert(r.warn);
    refreshEntries(false);
  } catch (err) { alert(err.message); }
});

// ---- 종이 원본 대조 · 옮겨 적기(core/sheets.py)
const METHOD = { anchor: "라벨 앵커", ecc: "표 선 정합", page: "용지 윤곽", skew: "기울기", scale: "크기 맞춤" };
function methodText(m) { return String(m || "").split("+").map((x) => METHOD[x] || x).join(" + "); }
function tLink(f) {
  const url = f.transcribe_key ? `${f.share_url}&t=${f.transcribe_key}` : "";
  $("tLinkRow").hidden = !url; $("tLink").value = url; $("tOpen").href = url || "#";
}
async function loadSheets() {
  const f = current(); if (!f || $("sheetCard").hidden) return;
  let d;
  try { d = await api(`/api/forms/${f.id}/sheets`); } catch (e) { $("sheetTable").innerHTML = `<tbody><tr><td class="empty-hint">원본 목록을 읽지 못했습니다: ${esc(e.message)}</td></tr></tbody>`; return; }
  if (current() !== f) return;
  if (d.transcribe_url) { const m = /[?&]t=([a-z0-9]+)/.exec(d.transcribe_url); if (m) f.transcribe_key = m[1]; tLink(f); }
  const rows = d.sheets || [];
  const done = rows.filter((s) => s.done).length;
  $("sheetPill").textContent = `${rows.length}벌` + (rows.length ? ` · 옮겨 적음 ${done}` : "");
  $("sheetTable").innerHTML = `<thead><tr><th>#</th><th>원본</th><th>쪽</th><th>정합</th><th>상태</th><th></th></tr></thead><tbody>`
    + (rows.map((s, i) => {
      const pages = (s.pages || []).map(Number).filter((p) => Number.isInteger(p));
      const thumbs = pages.map((pg) => `<a href="/api/forms/${f.id}/sheets/${esc(s.sid)}/page/${pg}" target="_blank" rel="noopener"><img class="sheet-thumb" loading="lazy" src="/api/forms/${f.id}/sheets/${esc(s.sid)}/page/${pg}" alt="${pg + 1}쪽"></a>`).join(" ");
      const al = (s.align || []).map((p) => `<span class="${p.score < 0.45 ? "score-low" : ""}" title="정합 점수 = 양식에 인쇄된 선·글자가 원본과 겹치는 비율">${methodText(p.method)} ${Math.round((p.score || 0) * 100)}%</span>${p.anchors ? ` · 앵커 ${p.anchors}` : ""}`).join("<br>");
      const warn = (s.warnings || []).map((w) => `<div class="muted">⚠ ${esc(w)}</div>`).join("");
      return `<tr><td>${s.seq || i + 1}</td><td>${esc(s.name || "")}${warn}</td><td>${thumbs}</td><td>${al || (d.offline ? "" : "-")}</td>`
        + `<td>${s.done ? `✅ 옮겨 적음<div class="muted">${esc(String(s.done).replace("T", " ").slice(0, 16))}</div>` : (d.offline ? "?" : "⬜ 대기")}</td>`
        + `<td><button class="mini-btn danger" data-del="${esc(s.sid)}" title="웹과 이 PC 에서 이 원본을 지웁니다(옮겨 적은 기록은 그대로)">✕</button></td></tr>`;
    }).join("") || `<tr><td colspan="6" class="empty-hint">아직 올린 원본이 없습니다.</td></tr>`) + "</tbody>"
    + (d.offline ? `<tfoot><tr><td colspan="6" class="muted">오토다타 웹에 연결하지 못해 이 PC 에 남은 것만 보입니다.</td></tr></tfoot>` : "");
}
$("sheetTable").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-del]"); if (!b) return;
  const f = current(); if (!f || !confirm("이 원본을 지울까요? (이미 옮겨 적어 보낸 기록은 그대로 남습니다)")) return;
  try { await api(`/api/forms/${f.id}/sheets/${b.dataset.del}`, { method: "DELETE" }); loadSheets(); } catch (err) { alert(err.message); }
});
async function uploadSheets(files) {
  const f = current(); if (!f || !files.length) return;
  const fd = new FormData();
  for (const x of files) fd.append("files", x, x.name);
  $("sheetProg").hidden = false; $("sheetBar").style.width = "2%"; $("sheetMsg").textContent = "원본을 올리는 중…";
  try {
    const { job } = await api(`/api/forms/${f.id}/sheets`, { method: "POST", body: fd });
    for (;;) {
      await new Promise((r) => setTimeout(r, 1000));
      const st = await api(`/api/forms/${f.id}/sheets/job/${job}`);
      if (st.total) $("sheetBar").style.width = Math.max(2, Math.round(st.done / st.total * 100)) + "%";
      $("sheetMsg").textContent = st.msg || "";
      if (st.state === "ok") {
        const r = st.result || {};
        $("sheetBar").style.width = "100%";
        const warn = (r.sheets || []).reduce((n, s) => n + (s.warnings || []).length, 0);
        $("sheetMsg").textContent = `원본 ${(r.sheets || []).length}벌을 올렸습니다` + (r.ocr ? "" : " (글자 인식 기능이 없어 손글씨 유무·√ 만 대조합니다)")
          + (r.learned ? ` · 앞서 배운 판독 교정으로 ${r.learned}칸을 바로잡음` : "") + (warn ? ` · 확인할 점 ${warn}건 — 표의 ⚠ 를 보세요` : "") + ".";
        if (r.transcribe_url) { const m = /[?&]t=([a-z0-9]+)/.exec(r.transcribe_url); if (m) f.transcribe_key = m[1]; tLink(f); }
        break;
      }
      if (st.state === "err") { $("sheetMsg").textContent = "올리지 못했습니다: " + (st.error || ""); break; }
    }
  } catch (e) { $("sheetMsg").textContent = "올리지 못했습니다: " + e.message; }
  loadSheets();
}
$("sheetPick").addEventListener("click", () => $("sheetFile").click());
$("sheetFile").addEventListener("change", () => { const fs = Array.from($("sheetFile").files || []); $("sheetFile").value = ""; uploadSheets(fs); });
["dragenter", "dragover"].forEach((t) => $("sheetDrop").addEventListener(t, (e) => { e.preventDefault(); $("sheetDrop").classList.add("over"); }));
["dragleave", "drop"].forEach((t) => $("sheetDrop").addEventListener(t, (e) => { e.preventDefault(); $("sheetDrop").classList.remove("over"); }));
$("sheetDrop").addEventListener("drop", (e) => uploadSheets(Array.from((e.dataTransfer && e.dataTransfer.files) || [])));
$("tCopy").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText($("tLink").value); } catch (e) { $("tLink").select(); document.execCommand("copy"); }
  $("tCopy").textContent = "✅ 복사됨"; setTimeout(() => ($("tCopy").textContent = "📋 복사"), 1500);
});
async function loadQuality() {
  const f = current(); if (!f || !$("qualityBox").open) return;
  let q;
  try { q = await api(`/api/forms/${f.id}/quality`); } catch (e) { $("qualityMsg").textContent = e.message; return; }
  const caution = new Set(q.caution || []);
  $("qualityMsg").textContent = q.sheets ? `원본을 보며 옮겨 적은 기록 ${q.sheets}건 · 고친 칸 ${q.fixed} · 그대로 둔 칸 ${q.kept}` : "아직 원본을 보며 옮겨 적은 기록이 없습니다.";
  $("qualityFields").innerHTML = `<thead><tr><th>주의</th><th>항목</th><th>대조한 기록</th><th>표시</th><th>고침</th><th>그대로</th><th>전사 오류율</th></tr></thead><tbody>`
    + ((q.fields || []).map((r) => `<tr><td><input type="checkbox" data-ck="${esc(r.key)}" ${caution.has(r.key) || (!caution.size && r.caution) ? "checked" : ""}></td><td>${esc(r.label)}${r.caution ? ' <span class="badge late">주의 칸 후보</span>' : ""}</td>`
      + `<td>${r.seen}</td><td>${r.flag}</td><td>${r.fixed}</td><td>${r.kept}</td><td>${Math.round(r.rate * 1000) / 10}%</td></tr>`).join("") || `<tr><td colspan="7" class="empty-hint">-</td></tr>`) + "</tbody>";
  $("qualitySenders").innerHTML = `<thead><tr><th>보낸 사람</th><th>원본</th><th>원본당 평균 시간</th><th>원본당 고친 칸</th><th>그대로 둔 칸</th></tr></thead><tbody>`
    + ((q.senders || []).map((s) => `<tr><td>${esc(s.sender)}</td><td>${s.sheets}</td><td>${s.avg_sec}초</td><td>${s.fix_per_sheet}</td><td>${s.kept}</td></tr>`).join("") || `<tr><td colspan="5" class="empty-hint">-</td></tr>`) + "</tbody>";
  const more = [];
  if (q.learned) more.push(`판독 교정 ${q.learned}건을 배웠습니다 — 사람이 판독과 다르게 확정한 값으로, 다음에 올리는 원본의 판독 후보를 바로잡습니다.`);
  for (const c of q.continuity || []) more.push(`<b class="warn">시각·위치 확인</b> ${esc(c.sender)}: 기록 ${c.a} → ${c.b} 사이 ${c.minutes}분에 ${c.km}km(시속 ${c.kmh}km) — 시각이나 좌표를 잘못 적었는지 확인하세요.`);
  $("qualityMore").innerHTML = more.map((x) => `<div>${x}</div>`).join(""); $("qualityMore").hidden = !more.length;
}
$("qualityBox").addEventListener("toggle", loadQuality);
$("cautionSave").addEventListener("click", async () => {
  const f = current(); if (!f) return;
  const keys = Array.from(document.querySelectorAll("#qualityFields input[data-ck]:checked")).map((x) => x.dataset.ck);
  try { const d = await api(`/api/forms/${f.id}/caution`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ keys }) });
        f.caution = d.caution; $("qualityMsg").textContent = `주의 칸 ${d.caution.length}개를 저장했습니다 — 입력 화면을 다시 열면 그 칸 모서리에 주황 표시가 보입니다.`; }
  catch (e) { $("qualityMsg").textContent = "저장하지 못했습니다: " + e.message; }
});

$("copyBtn").addEventListener("click", async () => {
  const v = $("shareLink").value;
  try { await navigator.clipboard.writeText(v); $("copyBtn").textContent = "✅ 복사됨"; }
  catch (e) { $("shareLink").select(); document.execCommand("copy"); $("copyBtn").textContent = "✅ 복사됨"; }
  setTimeout(() => ($("copyBtn").textContent = "📋 복사"), 1500);
});

$("printQrBtn").addEventListener("click", () => {
  const f = current(); if (!f) return;
  const w = window.open("", "_blank");
  if (!w) { alert("팝업이 막혀 있습니다. 브라우저에서 팝업을 허용하세요."); return; }
  w.document.write(`<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><title>${esc(f.title)} — 입력 QR</title>
    <style>body{font-family:"Malgun Gothic","Apple SD Gothic Neo",sans-serif;text-align:center;padding:40px;color:#1e2126}
    h1{font-size:24px;margin:0 0 6px}p{color:#555;margin:6px 0}img{width:320px;height:320px;margin:18px 0}.u{font-size:12px;word-break:break-all;color:#333}</style></head>
    <body><h1>${esc(f.title)}</h1><p>휴대전화 카메라로 QR 을 찍어 현장 기록을 입력하세요</p>
    <img src="/api/forms/${f.id}/qr.svg" onload="setTimeout(()=>window.print(),300)"><p class="u">${esc(f.share_url)}</p>
    <p>오토다타 디지털 입력 양식 · 템플릿 ${esc(f.template)}</p></body></html>`);
  w.document.close();
});

$("closeBtn").addEventListener("click", async () => {
  const f = current(); if (!f) return;
  const closing = !f.closed;
  if (closing && !confirm("입력을 닫으면 새 기록을 받지 않습니다(나중에 다시 열 수 있음).\n"
    + "다만 닫기 전에 휴대전화에 써 두고 신호가 없어 못 보낸 기록은, 신호가 잡히면 7일 안에 들어옵니다.\n"
    + "조사자에게 ‘보내지 못한 기록’이 없는지 확인하세요.\n\n닫을까요?")) return;
  showOverlay(closing ? "입력을 닫는 중…" : "입력을 여는 중…");
  try {
    const d = await api(`/api/forms/${f.id}/${closing ? "close" : "open"}`, { method: "POST" });
    Object.assign(f, d.form);
    renderList(); renderDetail();
  } catch (e) { alert(e.message); } finally { hideOverlay(); }
});

$("deleteBtn").addEventListener("click", async () => {
  const f = current(); if (!f) return;
  if (!confirm(`'${f.title}' 양식과 웹에 모인 기록 ${f.count || 0}건을 모두 지웁니다.\n내보낸 엑셀·PDF 는 남지만 아직 내보내지 않은 기록은 되살릴 수 없습니다. 지울까요?`)) return;
  showOverlay("양식을 지우는 중…");
  try {
    const d = await api(`/api/forms/${f.id}/delete`, { method: "POST" });
    FORMS = d.forms || []; SELECTED = null;
    renderList(); renderDetail();
  } catch (e) { alert(e.message); } finally { hideOverlay(); }
});

// ---- 조사 프로젝트 · 계정(core/projects.py) — 관리자·부관리자·조사자, 프로젝트 양식, 다른 PC 로 양식 받아 오기
let PROJECTS = [], PSEL = "", PDATA = null;
function pmsg(t, err) { const m = $("projMsg"); m.textContent = t || ""; m.style.color = err ? "#b42323" : ""; }
async function papi(url, opts) {
  const o = Object.assign({}, opts || {});
  if (o.json !== undefined) { o.method = o.method || "POST"; o.headers = { "content-type": "application/json" }; o.body = JSON.stringify(o.json); delete o.json; }
  return api(url, o);
}
async function loadProjects(sel) {
  try { PROJECTS = (await api("/api/projects")).projects || []; } catch (e) { PROJECTS = []; }
  if (sel !== undefined) PSEL = sel;
  if (PSEL && !PROJECTS.some((p) => p.id === PSEL)) PSEL = "";
  const host = $("projPick");
  host.innerHTML = PROJECTS.map((p) => `<button class="mini-btn${p.id === PSEL ? " on" : ""}" type="button" data-pid="${esc(p.id)}">📁 ${esc(p.title || p.id)} <span class="badge role-${esc(p.role)}">${p.role === "owner" ? "만든 사람" : (p.role === "admin" ? "부관리자" : esc(p.role))}</span></button>`).join("")
    + `<button class="mini-btn" type="button" data-pid="+">＋ 프로젝트 만들기 · 로그인</button>`;
  host.querySelectorAll("[data-pid]").forEach((b) => b.addEventListener("click", () => {
    const id = b.dataset.pid;
    if (id === "+") { PSEL = ""; $("projNew").hidden = !$("projNew").hidden; $("projView").hidden = true; loadProjects(); return; }
    $("projNew").hidden = true; showProject(id);
  }));
  $("projPill").textContent = PROJECTS.length ? `${PROJECTS.length}개` : "선택";
  if (!PROJECTS.length) $("projView").hidden = true;
}
async function showProject(pid) {
  PSEL = pid; await loadProjects();
  const v = $("projView"), same = PDATA && PDATA.project && PDATA.project.id === pid;
  v.hidden = false;
  if (!same) { v.innerHTML = `<p class="muted">프로젝트 정보를 받는 중…</p>`; pmsg(""); }   // 같은 프로젝트를 새로 고칠 때는 화면을 그대로 두고 바꾼다
  try { PDATA = await api(`/api/projects/${pid}`); }
  catch (e) {
    v.innerHTML = `<p class="muted" style="color:#b42323">${esc(e.message)}</p><div class="pj-row"><button class="mini-btn danger" type="button" id="pjForget">이 PC 에서 로그아웃</button></div>`;
    $("pjForget").onclick = () => pjLogout(pid); return;
  }
  renderProject();
}
function pjTime(iso) {                     // 서버 시각(UTC) → 이 PC 시각 'YYYY-MM-DD HH:MM'
  const d = iso ? new Date(iso) : null;
  if (!d || isNaN(d)) return "";
  return `${ymd(d)} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}
function roleBadge(m) {
  return `<span class="badge role-${esc(m.role)}">${esc(m.role_ko || m.role)}</span>` + (m.status !== "active" ? ` <span class="badge st-off">중지</span>` : "")
    + (m.locked ? ` <span class="badge st-off" title="이름·비밀번호를 여러 번 틀려 잠시 로그인할 수 없습니다">잠김</span>` : "");
}
function renderProject() {
  const d = PDATA, me = d.me, owner = me.role === "owner", st = d.settings || {};
  const pid = d.project.id;
  const mem = (d.members || []).map((m) => {
    const can = m.role !== "owner" && m.id !== me.id && (owner || m.role === "surveyor");
    const unlock = m.locked && (can || (owner && m.role === "owner")) ? `<button class="ap-btn" data-m="${esc(m.id)}" data-a="unlock">잠금 풀기</button> ` : "";
    const sv = m.role === "surveyor", act = m.status === "active";
    const xfer = owner && m.role === "admin" && act ? ` <button class="ap-btn" data-m="${esc(m.id)}" data-a="transfer" title="만든 사람의 권한을 이 부관리자에게 넘기고, 나는 부관리자가 됩니다">만든 사람 넘기기</button>` : "";
    const acts = unlock + (can && sv ? `<button class="ap-btn" data-m="${esc(m.id)}" data-a="assign">배정</button> ` : "")
      + (can ? `<button class="ap-btn" data-m="${esc(m.id)}" data-a="org" title="조사표의 소속·자격번호 칸에 자동으로 들어갑니다">소속·자격</button> ` : "") + (!can ? "" : [
      m.status === "active" ? `<button class="ap-btn" data-m="${esc(m.id)}" data-a="off">중지</button>` : `<button class="ap-btn" data-m="${esc(m.id)}" data-a="on">다시 허용</button>`,
      `<button class="ap-btn" data-m="${esc(m.id)}" data-a="pin" title="새로 정하면 그 사람의 기기 로그인이 모두 끊깁니다(잃어버린 휴대전화)">${m.role === "surveyor" ? "PIN" : "비밀번호"} 새로 정하기</button>`,
      owner && m.role === "surveyor" ? `<button class="ap-btn" data-m="${esc(m.id)}" data-a="admin">부관리자로</button>` : "",
      owner && m.role === "admin" ? `<button class="ap-btn" data-m="${esc(m.id)}" data-a="surveyor">조사자로</button>` : "",
    ].join(" ")) + xfer;
    const a = m.assign || {};
    const asg = [a.zones, a.from || a.to ? `${a.from || "…"}~${a.to || "…"}` : "", a.note].filter(Boolean).map(esc).join(" · ");
    return `<tr data-row="${esc(m.id)}"><td><b>${esc(m.name)}</b>${m.org ? `<div class="muted" style="font-size:12px">${esc(m.org)}${m.license ? " · " + esc(m.license) : ""}</div>` : ""}</td><td>${roleBadge(m)}${m.must_change ? ` <span class="badge late" title="관리자가 정해 준 처음 PIN 을 아직 바꾸지 않았습니다">처음 PIN</span>` : ""}</td><td style="font-size:12px">${asg || (sv ? '<span class="muted">-</span>' : "")}</td><td>${esc(pjTime(m.created).slice(0, 10))}</td><td>${esc(pjTime(m.last_login))}</td><td>${acts}</td></tr>`;
  }).join("");
  const forms = (d.forms || []).map((f) => `<tr><td>📲 ${esc(f.title)}</td><td>${f.here ? (f.copy ? "받아 옴(이 PC)" : "이 PC 에서 만듦") : "<span class='muted'>다른 PC</span>"}</td>
      <td>${f.here ? `<button class="ap-btn" data-f="${esc(f.id)}" data-a="sel">보기</button>` : `<button class="ap-btn" data-f="${esc(f.id)}" data-a="import">이 PC 로 받아 오기</button>`}
      ${f.here && !f.copy ? ` <button class="ap-btn" data-f="${esc(f.id)}" data-a="remove">프로젝트에서 빼기</button>` : ""}</td></tr>`).join("");
  const addable = (d.addable || []).map((f) => `<option value="${esc(f.id)}">${esc(f.title)}</option>`).join("");
  $("projView").innerHTML = `
    <div class="pj-box">
      <div class="pj-row"><b style="font-size:15px">📁 ${esc(st.title || d.project.title)}</b> · 나: <b>${esc(me.name)}</b> ${roleBadge(me)}
        <span style="flex:1"></span><button class="mini-btn" type="button" id="pjRefresh">🔄</button><button class="mini-btn" type="button" id="pjPwBtn">비밀번호 바꾸기</button><button class="mini-btn" type="button" id="pjOut">이 PC 에서 로그아웃</button>${owner ? `<button class="mini-btn danger" type="button" id="pjDel">프로젝트 지우기</button>` : ""}</div>
      <div class="share-box" style="margin-top:6px">
        ${d.join_url ? `<img class="pj-qr" src="/api/projects/${esc(pid)}/qr.svg?t=${Date.now()}" alt="조사자 가입 QR" />` : ""}
        <div class="share-text">
          <div class="share-title">조사자 가입 링크</div>
          <div class="share-link-row"><input readonly id="pjJoinUrl" value="${esc(d.join_url || "")}" /><button class="mini-btn" type="button" id="pjCopy">📋 복사</button></div>
          <p class="muted" style="margin:6px 0">조사자는 이 링크(또는 QR)에서 이름과 PIN(숫자 4~8자리)으로 가입하고, 다음부터는 <b>${esc(d.portal)}</b> 에서 로그인합니다.</p>
          <div class="pj-row">
            <label class="chk-row"><input type="checkbox" id="pjOpen" ${st.join_open ? "checked" : ""}/> 가입 받기</label>
            <label class="chk-row" title="켜면 프로젝트 양식은 로그인한 회원만 보낼 수 있습니다(공유 링크만 가진 사람은 못 보냄)"><input type="checkbox" id="pjOnly" ${st.members_only ? "checked" : ""}/> 회원만 보내기</label>
            <button class="mini-btn" type="button" id="pjRotate" title="예전 가입 링크로는 더 가입할 수 없게 새 링크를 만듭니다(이미 가입한 사람은 그대로)">가입 링크 새로 만들기</button>
          </div>
        </div>
      </div>
      <h3 style="margin:12px 0 2px;font-size:14px">운영</h3>
      <div class="pj-row"><b>조사 기간</b><input type="date" id="pjStart" value="${esc(st.start || "")}" /> ~ <input type="date" id="pjEnd" value="${esc(st.end || "")}" />
        <b style="margin-left:8px">목표</b><input type="number" id="pjGoal" min="0" step="1" style="width:90px" value="${st.goal ? esc(String(st.goal)) : ""}" placeholder="건" /> 건
        <button class="mini-btn" type="button" id="pjPlanSave">저장</button>${st.ended ? ` <span class="badge st-off">기간 끝 — 입력 닫힘</span>` : ""}</div>
      <p class="muted" style="margin:0 0 4px">끝나는 날이 지나면(다음 날 0시) 프로젝트 양식의 입력을 자동으로 닫습니다 — 닫기 전에 써 둔 기록은 7일 더 받습니다. 목표는 진행 현황의 달성률에 씁니다.</p>
      <div class="pj-row" style="align-items:flex-start"><b>공지</b><textarea id="pjNotice" rows="2" maxlength="1000" style="flex:1;min-width:260px;padding:6px 8px;border:1px solid #d8dfd0;border-radius:8px;font:inherit;font-size:13px" placeholder="조사자 포털과 입력 화면 위에 보입니다 (예: 12일은 비 예보로 조사 쉼)">${esc(st.notice || "")}</textarea>
        <button class="mini-btn" type="button" id="pjNoticeSave">공지 올리기</button>${st.notice ? `<button class="mini-btn" type="button" id="pjNoticeDel">내리기</button>` : ""}</div>
      <div class="pj-row"><button class="mini-btn" type="button" id="pjDash">📊 진행 현황</button><button class="mini-btn" type="button" id="pjReport">📥 실적표 엑셀</button><button class="mini-btn" type="button" id="pjAudit">📜 활동 기록</button>
        <span class="muted">진행 현황·실적표는 이 PC 에 받아 둔 프로젝트 양식의 기록으로 셉니다.</span></div>
      <div id="pjDashOut"></div>
      <h3 style="margin:12px 0 2px;font-size:14px">프로젝트 양식</h3>
      ${forms ? `<table class="pj-tbl"><tr><th>양식</th><th>이 PC</th><th></th></tr>${forms}</table>` : `<p class="muted">아직 넣은 양식이 없습니다.</p>`}
      <div class="pj-row">${addable ? `<select id="pjAddSel">${addable}</select><button class="mini-btn" type="button" id="pjAdd">＋ 프로젝트에 넣기</button><span class="muted">조사자 포털에 나타나고, 템플릿·조사표 PDF 도 프로젝트에 맡겨 다른 관리자 PC 가 받아 갑니다.</span>` : `<span class="muted">넣을 수 있는 양식이 없습니다(이 PC 에서 같은 서버에 만든, 다른 프로젝트에 없는 양식만).</span>`}</div>
      <h3 style="margin:12px 0 2px;font-size:14px">회원 ${(d.members || []).length}명</h3>
      <table class="pj-tbl" id="pjMemTbl"><tr><th>이름</th><th>역할</th><th>배정(구역·기간·메모)</th><th>가입</th><th>마지막 로그인</th><th></th></tr>${mem}</table>
      <div class="pj-row"><label class="mini-btn" style="cursor:pointer">📄 명단으로 조사자 한꺼번에 등록<input type="file" id="pjRoster" accept=".xlsx,.xlsm,.csv" hidden /></label>
        <span class="muted">엑셀·CSV 첫 줄에 <b>이름 · 소속 · 자격번호</b> — 계정마다 처음 PIN(6자리)을 만들어 줍니다.</span></div>
      <div id="pjBulkOut"></div>
      ${owner ? `<div class="pj-row"><button class="mini-btn" type="button" id="pjInvite">부관리자 초대 코드 만들기</button><span class="muted" id="pjInviteOut">다른 PC 의 담당자에게 프로젝트 주소와 초대 코드(7일, 한 번)를 주면, 그 PC 의 도우미에서 ‘프로젝트에 로그인’으로 들어옵니다.</span></div>` : ""}
    </div>`;
  const reload = () => showProject(pid);
  $("pjRefresh").onclick = reload;
  $("pjCopy").onclick = () => { navigator.clipboard.writeText($("pjJoinUrl").value).then(() => pmsg("가입 링크를 복사했습니다.")); };
  $("pjOut").onclick = () => pjLogout(pid);
  $("pjPwBtn").onclick = async () => {
    const old = prompt("지금 비밀번호"); if (!old) return;
    const nw = prompt("새 비밀번호(8자 이상)"); if (!nw) return;
    try { await papi(`/api/projects/${pid}/secret`, { json: { old, new: nw } }); pmsg("비밀번호를 바꿨습니다."); } catch (e) { pmsg(e.message, true); }
  };
  if ($("pjDel")) $("pjDel").onclick = async () => {
    if (!confirm("프로젝트를 지울까요? 회원 계정과 로그인이 모두 사라집니다(양식과 받은 기록은 그대로). 되돌릴 수 없습니다.")) return;
    try { await api(`/api/projects/${pid}`, { method: "DELETE" }); pmsg("프로젝트를 지웠습니다."); PSEL = ""; $("projView").hidden = true; loadProjects(); loadForms(SELECTED); } catch (e) { pmsg(e.message, true); }
  };
  const setting = async (ch, okMsg) => {
    try { const r = await papi(`/api/projects/${pid}/settings`, { json: ch }); pmsg(okMsg + (r.failed && r.failed.length ? ` (양식 ${r.failed.length}개에는 알리지 못함 — 다시 눌러 주세요)` : "")); reload(); }
    catch (e) { pmsg(e.message, true); }
  };
  $("pjOpen").onchange = (e) => setting({ join_open: e.target.checked }, e.target.checked ? "가입을 받습니다." : "가입을 닫았습니다(가입한 사람은 계속 로그인).");
  $("pjOnly").onchange = (e) => setting({ members_only: e.target.checked }, e.target.checked ? "이제 로그인한 회원만 보낼 수 있습니다." : "공유 링크만 있어도 보낼 수 있습니다.");
  $("pjRotate").onclick = () => { if (confirm("가입 링크를 새로 만들까요? 예전 링크(QR)로는 더 가입할 수 없습니다.")) setting({ rotate_join: true }, "가입 링크를 새로 만들었습니다."); };
  if ($("pjAdd")) $("pjAdd").onclick = async () => {
    showOverlay("프로젝트에 양식을 넣는 중…");
    try { const r = await papi(`/api/projects/${pid}/forms`, { json: { form_id: $("pjAddSel").value } }); pmsg(`양식을 넣었습니다${r.files && r.files.length ? " — 템플릿·조사표도 맡겼습니다" : ""}.`); reload(); loadForms(SELECTED); }
    catch (e) { pmsg(e.message, true); } finally { hideOverlay(); }
  };
  if ($("pjInvite")) $("pjInvite").onclick = async () => {
    try {
      const r = await papi(`/api/projects/${pid}/invite`, { method: "POST" });
      const out = $("pjInviteOut") || $("projMsg");
      out.innerHTML = `프로젝트 주소 <b>${esc(r.url)}</b> · 초대 코드 <b style="font-size:15px;letter-spacing:1px">${esc(r.code)}</b> (${esc(pjTime(r.expires).slice(0, 10))} 까지, 한 번만) — 이 화면을 닫으면 다시 볼 수 없습니다.`;
    } catch (e) { pmsg(e.message, true); }
  };
  $("pjPlanSave").onclick = () => {
    const end = $("pjEnd").value, today = new Date().toISOString().slice(0, 10);
    if (end && end < today && !confirm("끝나는 날이 이미 지났습니다 — 저장하면 프로젝트 양식의 입력이 바로 닫힙니다. 계속할까요?")) return;
    setting({ start: $("pjStart").value, end, goal: Number($("pjGoal").value || 0) }, "조사 기간·목표를 저장했습니다.");
  };
  $("pjNoticeSave").onclick = () => { if ($("pjNotice").value.trim()) setting({ notice: $("pjNotice").value }, "공지를 올렸습니다 — 조사자 포털과 입력 화면에 보입니다."); else pmsg("공지 내용을 적으세요.", true); };
  if ($("pjNoticeDel")) $("pjNoticeDel").onclick = () => setting({ notice: "" }, "공지를 내렸습니다.");
  $("pjDash").onclick = () => pjDashboard(pid, true);
  $("pjReport").onclick = (e) => download(`/api/projects/${pid}/report.xlsx`, e.currentTarget);
  $("pjAudit").onclick = () => pjAudit(pid, 0);
  $("pjRoster").onchange = (e) => pjRoster(pid, e.target);
  $("projView").querySelectorAll("[data-m]").forEach((b) => b.addEventListener("click", async () => {
    const mid = b.dataset.m, a = b.dataset.a; let ch;
    const m = (d.members || []).find((x) => x.id === mid) || {};
    if (a === "assign" || a === "org") { pjEditRow(pid, m, a, b.closest("tr")); return; }
    if (a === "transfer") {
      if (!confirm(`만든 사람의 권한을 ${m.name} 님에게 넘길까요?\n넘기면 나는 부관리자가 되고, 되돌리려면 그 사람이 다시 넘겨 줘야 합니다.`)) return;
      try { await papi(`/api/projects/${pid}/transfer`, { json: { member_id: mid } }); pmsg(`${m.name} 님이 이제 만든 사람입니다.`); reload(); } catch (e) { pmsg(e.message, true); }
      return;
    }
    if (a === "off") { if (!confirm("이 회원을 중지할까요? 바로 로그아웃되고 더 보낼 수 없습니다(보낸 기록은 그대로).")) return; ch = { status: "suspended" }; }
    else if (a === "on") ch = { status: "active" };
    else if (a === "unlock") ch = { unlock: true };
    else if (a === "pin") { const s = prompt("새 PIN(조사자: 숫자 4~8자리) 또는 비밀번호(부관리자: 8자 이상) — 본인에게 따로 알려 주세요"); if (!s) return; ch = { secret: s }; }
    else { const s = prompt(`역할을 바꾸면 새 ${a === "admin" ? "비밀번호(8자 이상)" : "PIN(숫자 4~8자리)"}가 필요합니다 — 본인에게 따로 알려 주세요`); if (!s) return; ch = { role: a, secret: s }; }
    try { await papi(`/api/projects/${pid}/members/${mid}`, { json: ch }); pmsg("바꿨습니다."); reload(); } catch (e) { pmsg(e.message, true); }
  }));
  $("projView").querySelectorAll("[data-f]").forEach((b) => b.addEventListener("click", async () => {
    const fid = b.dataset.f, a = b.dataset.a;
    if (a === "sel") { selectForm(fid); $("formDetail").scrollIntoView({ behavior: "smooth", block: "start" }); return; }
    if (a === "remove") {
      if (!confirm("이 양식을 프로젝트에서 뺄까요? 조사자 포털에서 사라지고, 다른 관리자 PC 는 더 가져갈 수 없습니다(양식·기록은 그대로).")) return;
      try { await api(`/api/projects/${pid}/forms/${fid}`, { method: "DELETE" }); pmsg("프로젝트에서 뺐습니다."); reload(); loadForms(SELECTED); } catch (e) { pmsg(e.message, true); }
      return;
    }
    showOverlay("양식을 이 PC 로 받아 오는 중…");
    try { await papi(`/api/projects/${pid}/import/${fid}`, { method: "POST" }); pmsg("받아 왔습니다 — ‘2. 만든 양식’에서 고르면 기록을 가져옵니다."); await loadForms(fid); reload(); }
    catch (e) { pmsg(e.message, true); } finally { hideOverlay(); }
  }));
}
function pjEditRow(pid, m, kind, tr) {
  const old = document.querySelector("#pjMemTbl tr.pj-edit"); if (old) old.remove();
  const a = m.assign || {};
  const body = kind === "assign"
    ? `<b>${esc(m.name)}</b> 배정 — 구역 <input id="peZones" size="22" maxlength="200" placeholder="예: A1, A2 (쉼표로)" value="${esc(a.zones || "")}" />
       기간 <input type="date" id="peFrom" value="${esc(a.from || "")}" /> ~ <input type="date" id="peTo" value="${esc(a.to || "")}" />
       메모 <input id="peNote" size="20" maxlength="200" value="${esc(a.note || "")}" />`
    : `<b>${esc(m.name)}</b> — 소속 <input id="peOrg" size="20" maxlength="60" value="${esc(m.org || "")}" /> 자격번호 <input id="peLic" size="16" maxlength="40" value="${esc(m.license || "")}" />
       <span class="muted">조사자가 보낸 기록의 소속·자격번호 칸을 이 값으로 채우고 잠급니다.</span>`;
  tr.insertAdjacentHTML("afterend", `<tr class="pj-edit"><td colspan="6"><div class="pj-row">${body}<button class="mini-btn" type="button" id="peSave">저장</button>${kind === "assign" && (a.zones || a.from || a.to || a.note) ? `<button class="mini-btn" type="button" id="peClear">배정 지우기</button>` : ""}<button class="mini-btn" type="button" id="peCancel">닫기</button></div></td></tr>`);
  const save = async (ch) => {
    try { await papi(`/api/projects/${pid}/members/${m.id}`, { json: ch }); pmsg("바꿨습니다."); showProject(pid); } catch (e) { pmsg(e.message, true); }
  };
  $("peCancel").onclick = () => document.querySelector("#pjMemTbl tr.pj-edit").remove();
  if ($("peClear")) $("peClear").onclick = () => save({ assign: null });
  $("peSave").onclick = () => save(kind === "assign"
    ? { assign: { zones: $("peZones").value, from: $("peFrom").value, to: $("peTo").value, note: $("peNote").value } }
    : { org: $("peOrg").value, license: $("peLic").value });
}
async function pjRoster(pid, input) {
  const f = input.files && input.files[0]; input.value = ""; if (!f) return;
  const out = $("pjBulkOut");
  const fd = new FormData(); fd.append("file", f);
  let list;
  try { list = (await api(`/api/projects/${pid}/roster`, { method: "POST", body: fd })).members; } catch (e) { pmsg(e.message, true); return; }
  out.innerHTML = `<div class="pj-box"><b>${esc(f.name)}</b> — ${list.length}명
    <table class="pj-tbl"><tr><th>이름</th><th>소속</th><th>자격번호</th></tr>${list.slice(0, 300).map((r) => `<tr><td>${esc(r.name)}</td><td>${esc(r.org)}</td><td>${esc(r.license)}</td></tr>`).join("")}</table>
    <div class="pj-row"><button class="mini-btn" type="button" id="pjBulkGo">${list.length}명 등록</button><button class="mini-btn" type="button" id="pjBulkNo">취소</button><span class="muted">이미 있는 이름은 건너뜁니다.</span></div></div>`;
  $("pjBulkNo").onclick = () => { out.innerHTML = ""; };
  $("pjBulkGo").onclick = async () => {
    showOverlay(`조사자 ${list.length}명을 등록하는 중…`);
    let r;
    try { r = await papi(`/api/projects/${pid}/members/bulk`, { json: { members: list } }); } catch (e) { pmsg(e.message, true); return; } finally { hideOverlay(); }
    const rows = r.created || [];
    out.innerHTML = `<div class="pj-box"><b>등록 ${rows.length}명</b>${(r.skipped || []).length ? ` · 건너뜀 ${r.skipped.length}명` : ""} — <b style="color:#b42323">처음 PIN 은 지금만 볼 수 있습니다.</b> 표를 받아 두고 한 사람씩 알려 주세요(처음 로그인하면 PIN 을 바꾸라고 안내합니다).
      <table class="pj-tbl"><tr><th>이름</th><th>소속</th><th>자격번호</th><th>처음 PIN</th></tr>${rows.map((x) => `<tr><td>${esc(x.name)}</td><td>${esc(x.org)}</td><td>${esc(x.license)}</td><td><b style="letter-spacing:1px">${esc(x.pin)}</b></td></tr>`).join("")}</table>
      ${(r.skipped || []).length ? `<p class="muted">건너뜀: ${r.skipped.map((x) => esc(x.name) + "(" + esc(x.reason) + ")").join(", ")}</p>` : ""}
      <div class="pj-row"><button class="mini-btn" type="button" id="pjPinCsv">📥 PIN 표 받기(CSV)</button><button class="mini-btn" type="button" id="pjBulkDone">다 받았음 — 닫기</button><span class="muted">로그인 주소: ${esc(r.portal)}</span></div></div>`;
    $("pjPinCsv").onclick = () => {
      const q = (v) => { let t = String(v ?? ""); if (/^[=+\-@\t\r]/.test(t)) t = "'" + t; return '"' + t.replace(/"/g, '""') + '"'; };   // 수식으로 읽히지 않게
      const csv = "\ufeff" + [["이름", "소속", "자격번호", "처음 PIN", "로그인 주소"]].concat(rows.map((x) => [x.name, x.org, x.license, x.pin, r.portal])).map((l) => l.map(q).join(",")).join("\r\n");
      const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" })); a.download = "조사자_처음PIN.csv"; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 2000);
    };
    $("pjBulkDone").onclick = () => { if (confirm("닫으면 처음 PIN 을 다시 볼 수 없습니다(잊은 사람은 ‘PIN 새로 정하기’). 닫을까요?")) { out.innerHTML = ""; showProject(pid); } };
  };
}
const RV_KO = { ok: "승인", fix: "보완 요청", resub: "보완해 보냄", stale: "승인 뒤 고침", wait: "검토 전" };
async function pjDashboard(pid, sync) {
  const out = $("pjDashOut");
  showOverlay(sync ? "새 기록을 가져와 진행 현황을 세는 중…" : "진행 현황을 세는 중…");
  let d;
  try { d = await api(`/api/projects/${pid}/dashboard?sync=${sync ? 1 : 0}`); } catch (e) { pmsg(e.message, true); return; } finally { hideOverlay(); }
  const t = d.totals, maxDay = Math.max(1, ...d.days.map((x) => x.n));
  const tile = (n, l, c) => `<div class="pj-tile"${c ? ` style="color:${c}"` : ""}><b>${n}</b><span>${l}</span></div>`;
  const pct = d.rate == null ? "" : `<div class="pj-row"><b>목표 ${d.goal}건 대비 ${d.rate}%</b><div class="pj-bar"><i style="width:${Math.min(100, d.rate)}%"></i></div></div>`;
  out.innerHTML = `<div class="pj-box">
    <div class="pj-row"><b>📊 진행 현황</b>${d.start || d.end ? ` · 기간 ${esc(d.start || "…")} ~ ${esc(d.end || "…")}` : ""} · 이 PC 의 양식 ${d.forms_here}개<span style="flex:1"></span><button class="mini-btn" type="button" id="pjDashClose">닫기</button></div>
    ${d.missing.length ? `<p class="muted">⚠ 이 PC 에 없는 양식은 세지 않았습니다: ${d.missing.map(esc).join(", ")} — ‘이 PC 로 받아 오기’ 하세요.</p>` : ""}
    ${d.sync_err.length ? `<p class="muted">⚠ 가져오지 못함: ${d.sync_err.map(esc).join(" / ")}</p>` : ""}
    <div class="pj-tiles">${tile(t.records, "기록")}${tile(t.photos, "사진")}${tile(t.ok, "승인", "#087f5b")}${tile(t.wait + t.stale + t.resub, "검토 기다림", "#1f5fae")}${tile(t.fix, "보완 요청(조사자 차례)", "#b42323")}</div>
    ${pct}
    <h4 class="pj-h4">조사자별</h4>
    <table class="pj-tbl"><tr><th>이름</th><th>소속</th><th>조사 일수</th><th>기록</th><th>사진</th><th>승인</th><th>보완 요청</th><th>마지막 기록</th><th>마지막 로그인</th><th>배정 중 남은 구역</th></tr>
    ${d.people.map((p) => `<tr${p.records ? "" : ' style="color:#868e96"'}><td><b>${esc(p.name)}</b> <span class="muted" style="font-size:11px">${esc(p.role || "")}</span></td><td>${esc(p.org || "")}</td><td>${p.days}</td><td><b>${p.records}</b></td><td>${p.photos}</td><td>${p.ok}</td><td>${p.fix ? `<b style="color:#b42323">${p.fix}</b>` : 0}${p.resub ? ` · 보냄 ${p.resub}` : ""}</td><td>${esc(p.last || "-")}</td><td>${esc(pjTime(p.last_login) || "-")}</td><td>${p.assign_left.length ? p.assign_left.map(esc).join(", ") : (p.assign && p.assign.zones ? "✓" : "")}</td></tr>`).join("")}</table>
    <h4 class="pj-h4">날짜별</h4>
    ${d.days.length ? `<div class="pj-days">${d.days.map((x) => `<div title="${esc(x.day)} ${x.n}건"><i style="height:${Math.round(x.n * 60 / maxDay)}px"></i><span>${esc(x.day.slice(5))}</span><b>${x.n}</b></div>`).join("")}</div>` : `<p class="muted">아직 기록이 없습니다.</p>`}
    <h4 class="pj-h4">조사구역별</h4>
    ${d.zones.length ? `<div class="pj-row">${d.zones.map((z) => `<span class="badge ${z.n ? "ok" : "bad"}" title="${z.n ? z.n + "건" : "아직 기록이 없습니다"}">${esc(z.name)} ${z.n}</span>`).join(" ")}</div>
      ${d.uncovered.length ? `<p style="color:#b42323;margin:4px 0">아직 기록이 없는 구역 ${d.uncovered.length}곳: ${d.uncovered.map(esc).join(", ")}</p>` : `<p class="muted">모든 구역에 기록이 있습니다.</p>`}`
      : `<p class="muted">조사구역 칸이 있는 양식에 조사구역 파일을 올리면(‘현장 맥락’) 구역별로 셉니다.</p>`}
  </div>`;
  $("pjDashClose").onclick = () => { out.innerHTML = ""; };
}
async function pjAudit(pid, before) {
  const out = $("pjDashOut");
  let d;
  try { d = await api(`/api/projects/${pid}/audit${before ? "?before=" + before : ""}`); } catch (e) { pmsg(e.message, true); return; }
  const rows = (d.items || []).map((x) => `<tr><td style="white-space:nowrap">${esc(pjTime(x.at))}</td><td>${esc(x.actor)}</td><td><b>${esc(x.action)}</b></td><td>${esc(x.target || "")}</td><td>${esc(x.detail || "")}</td></tr>`).join("");
  const last = (d.items || []).length ? d.items[d.items.length - 1].seq : 0;
  if (before && $("pjAuditTbl")) { $("pjAuditTbl").insertAdjacentHTML("beforeend", rows); }
  else out.innerHTML = `<div class="pj-box"><div class="pj-row"><b>📜 활동 기록</b><span class="muted">가입·중지·역할·PIN·배정·양식·설정·권한 넘기기를 누가 언제 했는지(최근 순)</span><span style="flex:1"></span><button class="mini-btn" type="button" id="pjDashClose">닫기</button></div>
    <table class="pj-tbl" id="pjAuditTbl"><tr><th>시각</th><th>누가</th><th>무엇을</th><th>대상</th><th>내용</th></tr>${rows || `<tr><td colspan="5" class="muted">아직 기록이 없습니다.</td></tr>`}</table>
    <div class="pj-row" id="pjAuditMoreRow"></div></div>`;
  $("pjDashClose").onclick = () => { out.innerHTML = ""; };
  $("pjAuditMoreRow").innerHTML = (d.items || []).length >= 100 ? `<button class="mini-btn" type="button" id="pjAuditMore">더 보기</button>` : "";
  if ($("pjAuditMore")) $("pjAuditMore").onclick = () => pjAudit(pid, last);
}
async function pjLogout(pid) {
  if (!confirm("이 PC 에서 프로젝트 로그아웃할까요? 이 PC 가 받아 온 프로젝트 양식은 다시 로그인할 때까지 기록을 가져오지 못합니다.")) return;
  try { await api(`/api/projects/${pid}/logout`, { method: "POST" }); } catch (e) { /* 그래도 이 PC 에서는 지움 */ }
  PSEL = ""; $("projView").hidden = true; pmsg("로그아웃했습니다."); loadProjects();
}
document.querySelectorAll("[data-pt]").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll("[data-pt]").forEach((x) => x.classList.toggle("on", x === b));
  $("pjCreate").hidden = b.dataset.pt !== "create"; $("pjJoin").hidden = b.dataset.pt !== "join";
}));
$("pjCreateBtn").onclick = async () => {
  showOverlay("프로젝트를 만드는 중…");
  try {
    const p = await papi("/api/projects", { json: { title: $("pjTitle").value, name: $("pjName").value, password: $("pjPw").value } });
    $("pjPw").value = ""; $("projNew").hidden = true; pmsg("프로젝트를 만들었습니다 — 양식을 넣고 가입 링크를 조사자에게 주세요."); showProject(p.id);
  } catch (e) { pmsg(e.message, true); } finally { hideOverlay(); }
};
$("pjJoinBtn").onclick = async () => {
  showOverlay("프로젝트에 로그인하는 중…");
  try {
    const p = await papi("/api/projects/login", { json: { url: $("pjUrl").value, name: $("pjJName").value, secret: $("pjJPw").value, code: $("pjCode").value } });
    $("pjJPw").value = ""; $("pjCode").value = ""; $("projNew").hidden = true; pmsg("로그인했습니다 — 프로젝트 양식을 ‘이 PC 로 받아 오기’ 하세요."); showProject(p.id);
  } catch (e) { pmsg(e.message, true); } finally { hideOverlay(); }
};
loadProjects();

// ---- 3. 실시간 기록
function startTimer() {
  if (TIMER) return;
  TIMER = setInterval(() => {
    if ($("autoChk").checked && document.visibilityState === "visible" && SELECTED) refreshEntries(true);
  }, POLL_MS);
}
function stopTimer() { if (TIMER) { clearInterval(TIMER); TIMER = null; } }

$("syncBtn").addEventListener("click", () => refreshEntries(true));

async function refreshEntries(sync) {
  const id = SELECTED;
  if (!id) return;
  if (SYNCING) { AGAIN = true; return; }
  SYNCING = true;
  try {
    // 1) 이 PC 에 받아 둔 기록을 먼저 보인다(웹을 기다리지 않음 — 신호가 없어도 표가 뜬다)
    await showLocal(id, false);
    if (sync && SELECTED === id) {
      try {
        await pullNew(id);
      } catch (e) {
        $("syncMsg").textContent = `가져오기 실패: ${e.message} — 이 PC 에 받아 둔 기록을 보여 줍니다.`;
        return;
      }
      // 2) 새로 받은 것이 있으면 표를 고친다(없으면 rev 가 같아 다시 그리지 않음)
      await showLocal(id, true);
    }
  } catch (e) {
    $("syncMsg").textContent = "기록을 보이지 못함: " + e.message;
  } finally {
    SYNCING = false;
    if (AGAIN) { AGAIN = false; refreshEntries(false); }
  }
}

async function pullNew(id) {
  const r = await api(`/api/forms/${id}/sync`, { method: "POST" });
  const f = FORMS.find((x) => x.id === id);
  if (f) Object.assign(f, r.form);
  // 새 기록 = 새로 온 기록(고쳐 보낸 것 포함, 삭제 요청은 따로) · 전체 = 고치고 지운 것을 반영한 현재 기록 수
  $("syncMsg").textContent = `${nowText()} 가져옴 · 새 기록 ${r.new}건`
    + (r.corrections ? `(고쳐 보낸 ${r.corrections}건 포함)` : "")
    + (r.deletions ? ` · 삭제 요청 ${r.deletions}건` : "")
    + (r.late ? ` · 닫은 뒤에 도착 ${r.late}건` : "")
    + ` · 전체 ${r.total}건` + (r.closed ? " · 입력 닫힘" : "");
  if (f && f.count !== undefined) renderList();
  if (r.new || r.photos_fixed || Date.now() - WS_AT > 60000) loadWS();   // 웹 저장공간 통계 — 새 기록·사진이 오면 바로, 아니면 1분에 한 번
}

async function showLocal(id, pulled) {
  // 화면에 보이는 만큼만(기간·쪽) 받고, 그 뒤로 바뀐 것이 없으면(rev 같음) 표를 다시 그리지 않는다
  const q = viewQuery();
  const same = VIEW.id === id && VIEW.q === q && VIEW.rev;
  const d = await api(`/api/forms/${id}/entries?${q}` + (same ? `&rev=${encodeURIComponent(VIEW.rev)}` : ""));
  if (SELECTED !== id || d.unchanged) return;
  Object.assign(VIEW, { id, q, rev: d.rev });
  renderView(d);
  renderEntries(d.form, d.entries || [], d.summary || {}, d.total);
  if (pulled && LAST_COUNT[id] !== d.total) {   // 새 기록 — 원본 '옮겨 적음'·전사 품질도 새로
    LAST_COUNT[id] = d.total;
    loadSheets(); loadQuality();
  }
}

function cellValue(f, e) {
  const v = (e.values || {})[f.key];
  if (f.type === "image") {
    const url = (e.photos || {})[f.key], g = (e.photo_gps || {})[f.key];
    const where = g && typeof g.lat === "number" && typeof g.lon === "number"
      ? `<div class="pgps" title="사진의 촬영 위치(EXIF GPS)">📍 ${g.lat.toFixed(5)}, ${g.lon.toFixed(5)}${g.t ? " · " + esc(g.t) : ""}</div>` : "";
    // 표에는 작은 사진(서버가 한 번 만들어 둠)을 보이는 줄만 불러오고, 누르면 원본을 연다
    return url ? `<a href="${esc(url)}" target="_blank" rel="noopener"><img class="thumb" loading="lazy" decoding="async" src="${esc(url)}?thumb=1" alt="사진"></a>${where}` : "";
  }
  if (f.type === "check") return v === true ? "☑" : "";
  if (Array.isArray(v) && f.type !== "table") return esc(v.join(", "));
  if (f.type === "table") {
    const rows = Array.isArray(v) ? v : [];
    const cols = f.columns || [];
    const txt = rows.map((r) => cols.map((c) => r[c] || "").filter(Boolean).join(" / ")).join("\n");
    return rows.length ? `<span title="${esc(txt)}">${rows.length}줄</span>` : "";
  }
  return esc(v == null ? "" : v);
}

// 표 위 안내 — 고침·삭제 반영, 닫은 뒤 도착, 닫혀 있는 동안의 안내
function entryNote(form, sm) {
  const lines = [];
  if (sm.corrected) lines.push(`고쳐 보낸 기록 ${sm.corrected}건은 최신 값만 보입니다(‘고침’ 표시). 앞선 값은 이 PC 에 이력으로 남고 엑셀·PDF 에는 나가지 않습니다.`);
  if (sm.deleted) lines.push(`조사자가 삭제를 요청한 기록 ${sm.deleted}건을 반영해 표와 내보내기에서 뺐습니다(받은 원본은 이 PC 에 이력으로 남음).`);
  if (sm.late) lines.push(`<b class="warn">닫은 뒤에 도착한 기록 ${sm.late}건</b> — 닫기 전에 휴대전화에 써 두었다가 신호가 잡혀 들어온 기록입니다(‘늦게 도착’ 표시). 이미 내려받은 엑셀·PDF 가 있으면 다시 내려받으세요.`);
  if (form.closed) {
    const t = Date.parse(form.closed_at || "");
    const until = isNaN(t) ? "" : new Date(t + 7 * 86400000);
    lines.push(`입력이 닫혀 있습니다. 닫기 전에 휴대전화에 써 두고 못 보낸 기록은 ${until ? `${until.getMonth() + 1}월 ${until.getDate()}일까지` : "닫은 뒤 7일 동안"} 계속 도착할 수 있습니다.`);
  }
  $("entryNote").innerHTML = lines.map((l) => `<div>${l}</div>`).join("");
  $("entryNote").hidden = !lines.length;
}

function renderEntries(form, entries, summary, total) {
  const def = form.definition || { fields: [] };
  const fields = (def.fields || []).filter((f) => f.type !== "title");
  $("countPill").textContent = `${total ?? entries.length}건`;
  entryNote(form, summary || {});
  const head = ["#", "기록 시각", "보낸 사람"].concat(def.gps ? ["위치"] : []).concat(fields.map((f) => f.label || f.key));
  const rows = entries.slice().sort((a, b) => (b.seq || 0) - (a.seq || 0)).map((e) => {
    const g = ((e.meta || {}).gps) || null;
    const xv = (e.meta || {}).xv;
    let xvb = "";
    if (xv && typeof xv === "object") {                 // 종이 원본을 보며 옮겨 적은 기록 — 대조에서 고친 칸·그대로 둔 칸
      const its = Object.values(xv.items || {}).filter((x) => x && typeof x === "object" && ["missing", "extra", "mismatch", "choice"].includes(x.v));
      const fixed = its.filter((x) => x.a || x.e > 0).length, kept = its.filter((x) => x.k).length;
      xvb = ` <span class="badge ${fixed || kept ? "xvw" : "xv"}" title="종이 원본과 칸마다 대조해 보낸 기록입니다${fixed ? ` · 대조에서 고친 칸 ${fixed}` : ""}${kept ? ` · 그대로 둔 칸 ${kept}` : ""}">원본 대조${fixed ? ` 고침 ${fixed}` : ""}${kept ? ` 확인 ${kept}` : (fixed ? "" : " ✓")}</span>`;
    }
    const badges = (e.corrected ? ` <span class="badge fix" title="앞선 기록을 고쳐서 다시 보낸 기록입니다">고침</span>` : "")
      + (e.late ? ` <span class="badge late" title="입력을 닫은 뒤에 도착한 기록입니다(닫기 전에 써 둔 기록)">늦게 도착</span>` : "") + xvb;
    const m = e.meta || {}, ap = e.approval;
    const who = esc(String(m.sender || "")) + (m.auth && typeof m.auth === "object" ? ` <span class="badge auth" title="조사자 링크의 서명을 웹이 확인했습니다${m.auth.o ? " · " + esc(String(m.auth.o)) : ""}">🔒 인증</span>` : "")
      + (m.auth_err ? ` <span class="badge bad" title="${esc(String(m.auth_err))}">인증 안 됨</span>` : "");
    const rv = e.review || {}, fixBtn = form.project ? ` <button class="ap-btn" data-approve="${esc(e.id)}" data-fix="1" title="조사자에게 고칠 점을 알립니다(조사자 포털 ‘내 기록’에 보임)">보완 요청</button>` : "";
    const apHtml = rv.state === "fix" ? `<span class="badge bad" title="${esc((rv.note || "") + " — " + (rv.name || "") + " " + (rv.at || ""))}">보완 요청</span> <button class="ap-btn" data-approve="${esc(e.id)}" data-un="1">취소</button>`
      : rv.state === "resub" ? `<span class="badge late" title="보완 요청: ${esc(rv.note || "")}">보완해 보냄</span> <button class="ap-btn" data-approve="${esc(e.id)}">승인</button>${fixBtn}`
      : ap ? (ap.valid ? `<span class="badge ok" title="${esc(ap.at)}">승인 ${esc(ap.name)}</span> <button class="ap-btn" data-approve="${esc(e.id)}" data-un="1">취소</button>`
      : `<span class="badge bad" title="승인한 뒤 값이 바뀌었습니다(고쳐 보낸 기록)">승인 무효</span> <button class="ap-btn" data-approve="${esc(e.id)}">다시 승인</button>${fixBtn}`)
      : `<button class="ap-btn" data-approve="${esc(e.id)}">승인</button>${fixBtn}`;
    const cells = [`<td>${e.seq}${badges}<div>${apHtml}</div></td>`, `<td>${esc(e.created_local || e.created)}</td>`,
      `<td>${who}</td>`];
    const lat = Number(g && g.lat), lon = Number(g && g.lon), okLoc = g && Number.isFinite(lat) && Number.isFinite(lon);   // 휴대전화가 보낸 값 — 숫자일 때만
    if (def.gps) cells.push(`<td>${okLoc ? `<a href="https://map.kakao.com/link/map/${esc(String(lat))},${esc(String(lon))}" target="_blank" rel="noopener">${esc(String(lat))}, ${esc(String(lon))}</a>` : ""}</td>`);
    fields.forEach((f) => cells.push(`<td title="${esc(String((e.values || {})[f.key] ?? ""))}">${cellValue(f, e)}</td>`));
    return `<tr>${cells.join("")}</tr>`;
  });
  $("entryTable").innerHTML = `<thead><tr>${head.map((h) => `<th>${esc(h)}</th>`).join("")}</tr></thead>`
    + `<tbody>${rows.join("") || `<tr><td colspan="${head.length}" class="empty-hint">${total ? "이 기간에는 기록이 없습니다 — 위의 기간을 바꿔 보세요." : "아직 받은 기록이 없습니다 — 조사자가 링크로 보내면 여기에 나타납니다."}</td></tr>`}</tbody>`;
}

// ---- 4. 내보내기(오류는 JSON 으로 오므로 링크 대신 fetch 로 받아 저장)
async function download(url, btn) {
  if (btn.getAttribute("aria-disabled") === "true") return;
  showOverlay("파일을 만드는 중…");
  $("exportMsg").textContent = "";
  try {
    const r = await fetch(url);
    if ((r.headers.get("content-type") || "").includes("application/json")) {
      const d = await r.json(); throw new Error(d.error || ("오류 " + r.status));
    }
    if (!r.ok) throw new Error("오류 " + r.status);
    const m = /filename\*=UTF-8''([^;]+)/i.exec(r.headers.get("content-disposition") || "");
    const name = m ? decodeURIComponent(m[1]) : (url.endsWith("/pdf") ? "현장조사표.pdf" : "디지털입력.xlsx");
    const blob = await r.blob();
    const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 4000);
    $("exportMsg").textContent = `${name} 을(를) 내려받았습니다 (data/output 에도 저장).`;
  } catch (e) {
    $("exportMsg").textContent = "만들지 못했습니다: " + e.message;
  } finally { hideOverlay(); }
}
$("excelBtn").addEventListener("click", (ev) => { ev.preventDefault(); download($("excelBtn").getAttribute("href"), $("excelBtn")); });
$("pdfBtn").addEventListener("click", (ev) => { ev.preventDefault(); download($("pdfBtn").getAttribute("href"), $("pdfBtn")); });
$("proofBtn").addEventListener("click", (ev) => { ev.preventDefault(); download($("proofBtn").getAttribute("href"), $("proofBtn")); });

document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible" && SELECTED) refreshEntries(true); });

loadTemplates();
loadForms();
loadOptionSets();
