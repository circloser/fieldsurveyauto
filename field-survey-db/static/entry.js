// 데이터 입력 관리 — 템플릿 → 디지털 입력 양식(공유 링크·QR) → 실시간 기록 → 엑셀·현장조사표 PDF.
// 기록은 오토다타 웹(클라우드플레어)에 모였다가 이 PC의 도우미가 관리 키로 가져온다(/api/forms/…, core/forms.py).
const $ = (id) => document.getElementById(id);
let FORMS = [], SELECTED = null, TIMER = null, SYNCING = false;
const POLL_MS = 5000;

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
}

$("publishBtn").addEventListener("click", async () => {
  const template = $("tplSel").value;
  if (!template) { alert("템플릿을 고르세요."); return; }
  showOverlay("오토다타 웹에 양식을 만드는 중…");
  $("publishMsg").textContent = "";
  try {
    const d = await api("/api/forms/publish", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ template, title: $("titleInput").value.trim(), gps: $("gpsChk").checked }),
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
  ["datetime", "날짜·시각"], ["choice", "고르기(하나)"], ["multi", "고르기(여러 개)"],
];
const FIXED = { title: "제목(머리글)", table: "표(여러 행)", image: "사진", check: "체크" };

function boxType(b) {
  const f = b.form || {};
  if (f.type === "choice") return f.multiple ? "multi" : "choice";
  if ((f.type || "text") === "text" && f.multiline) return "long";
  return f.type || (b.mode === "number" ? "number" : "text");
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
    let typeCell, detail = "";
    if (fixed) {
      typeCell = `<span class="fixed">${fixed}</span>`;
      if (b.mode === "table") detail = (b.columns || []).map((c) => `<span class="tag">${esc(c)}${(f.col_types || {})[c] === "number" ? " · 숫자" : ""}</span>`).join("");
      if (b.mode === "check" && f.group) detail = `<span class="tag">묶음: ${esc(f.group)}</span>`;
    } else {
      const t = boxType(b);
      typeCell = `<select data-k="type">${TYPE_OPTS.map(([v, l]) => `<option value="${v}"${v === t ? " selected" : ""}>${l}</option>`).join("")}</select>`;
      detail = `<input type="text" class="opt" data-k="options" placeholder="선택지 (쉼표로 구분)" value="${esc((f.options || []).join(", "))}"${t === "choice" || t === "multi" ? "" : " hidden"}>`
        + `<input type="text" class="opt" data-k="hint" placeholder="안내 문구(선택)" value="${esc(f.hint || "")}">`
        + ((f.marks || []).length ? `<span class="tag" title="PDF 에서 고른 선택지 네모에 √">□ 선택지 ${f.marks.length}개 · PDF 에 √</span>` : "")
        + (f.show_if ? `<span class="tag">‘${esc(f.show_if.value)}’ 고를 때만 보임</span>` : "")
        + (f.unit ? `<span class="tag">단위 ${esc(f.unit)}</span>` : "");
    }
    const req = b.mode === "title" || b.mode === "check" ? "" : `<input type="checkbox" data-k="required"${f.required ? " checked" : ""} title="필수">`;
    return `<tr data-i="${i}" class="${on ? "" : "off"}">
      <td><input type="checkbox" data-k="on"${on ? " checked" : ""} title="입력 양식에 넣기"></td>
      <td class="num">${b.order || i + 1}</td>
      <td><input type="text" data-k="label" value="${esc(b.mode === "title" ? (f.label || AUTO.title || "제목") : boxLabel(b))}"></td>
      <td>${typeCell}</td><td style="text-align:center">${req}</td><td>${detail}</td></tr>`;
  });
  $("rvTable").innerHTML = `<thead><tr><th>넣기</th><th>#</th><th>항목 이름</th><th>유형</th><th>필수</th><th>선택지 · 안내</th></tr></thead><tbody>${rows.join("")}</tbody>`;
  $("rvTable").querySelectorAll("tr[data-i]").forEach((tr) => {
    const i = +tr.dataset.i;
    tr.addEventListener("mouseenter", () => hot(i, true)); tr.addEventListener("mouseleave", () => hot(i, false));
    tr.addEventListener("input", (e) => onReviewEdit(i, tr, e.target));
    tr.addEventListener("change", (e) => onReviewEdit(i, tr, e.target));
  });
  syncBoxes();
}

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
  if (k === "on") { if (el.checked) delete f.skip; else f.skip = true; tr.classList.toggle("off", !el.checked); syncBoxes(); }
  else if (k === "label") f.label = el.value.trim();
  else if (k === "required") f.required = el.checked;
  else if (k === "hint") f.hint = el.value.trim();
  else if (k === "options") {
    const before = f.options || [];
    f.options = el.value.split(/[,，、]/).map((s) => s.trim()).filter(Boolean);
    // PDF 의 √ 자리(marks)는 선택지 순서대로 — 이름을 고치면 같은 자리의 이름도 바꾸고, 그 선택지를 보는 조건 항목도 따라간다
    (f.marks || []).forEach((m, j) => { if (j < f.options.length) m.label = f.options[j]; });
    before.forEach((old, j) => {
      const now = f.options[j];
      if (now && now !== old) AUTO.boxes.forEach((x) => { const si = (x.form || {}).show_if; if (si && si.field === b.field && si.value === old) si.value = now; });
    });
  }
  else if (k === "type") {
    const t = el.value;
    f.type = t === "long" ? "text" : t === "multi" ? "choice" : t;
    f.multiline = t === "long";
    f.multiple = t === "multi";
    if (f.type !== "choice") delete f.marks;            // 고르기가 아니면 PDF 의 √ 자리도 쓰지 않는다
    if (f.type === "choice" && !(f.options || []).length) f.options = [];
    b.mode = f.type === "number" ? "number" : (b.mode === "number" ? "text" : b.mode);
    tr.querySelector('[data-k="options"]').hidden = f.type !== "choice";
    if (f.type === "choice") tr.querySelector('[data-k="options"]').focus();
    else if (AUTO.boxes.some((x) => ((x.form || {}).show_if || {}).field === b.field)) {
      // 고르기가 아니게 되면 '기타를 고를 때만 보이는' 항목은 늘 보이게
      AUTO.boxes.forEach((x) => { if (((x.form || {}).show_if || {}).field === b.field) delete x.form.show_if; });
      renderReview();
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
                             title: $("titleInput").value.trim() || AUTO.title, gps: $("gpsChk").checked }),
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
function resetAuto() { AUTO = null; $("autoReview").hidden = true; drop.hidden = false; $("rvPages").innerHTML = ""; $("rvTable").innerHTML = ""; }
$("autoPublishBtn").addEventListener("click", autoPublish);
$("autoCancelBtn").addEventListener("click", () => { resetAuto(); $("autoMsg").textContent = ""; });

// ---- 2. 만든 양식 목록·공유
async function loadForms(selectId) {
  try { FORMS = (await api("/api/forms")).forms || []; } catch (e) { FORMS = []; }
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
      <span class="tpl-sub">${esc(f.template)} · ${esc((f.created || "").slice(0, 10))} · ${f.count || 0}건</span>
      <span class="form-state ${f.closed ? "closed" : ""}">${f.closed ? "입력 닫힘" : "입력 열림"}</span>
      <button class="tpl-load" data-id="${esc(f.id)}">${f.id === SELECTED ? "보는 중" : "선택"}</button>`;
    li.querySelector(".tpl-load").addEventListener("click", () => selectForm(f.id));
    host.appendChild(li);
  });
}

function selectForm(id) {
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
    + (f.synced ? ` · 마지막 가져오기 ${f.synced.replace("T", " ").slice(0, 16)}` : "");
  $("closeBtn").textContent = f.closed ? "▶ 입력 다시 열기" : "⏸ 입력 닫기";
  $("excelBtn").href = `/api/forms/${f.id}/excel`;
  $("pdfBtn").href = `/api/forms/${f.id}/pdf`;
  $("pdfBtn").setAttribute("aria-disabled", f.has_pdf ? "false" : "true");
  $("pdfBtn").title = f.has_pdf ? "" : "이 양식의 템플릿에는 양식 PDF 가 없어 조사표 PDF 를 만들 수 없습니다";
  $("exportMsg").textContent = f.has_pdf ? "" : "이 템플릿은 양식 PDF 없이 저장되어 현장조사표 PDF 는 만들 수 없습니다. 템플릿 디자이너에서 양식 PDF 를 연 채로 저장한 뒤 양식을 다시 만들면 됩니다.";
  startTimer();
}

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
  if (!id || SYNCING) return;
  SYNCING = true;
  try {
    if (sync) {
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
    }
    const d = await api(`/api/forms/${id}/entries`);
    if (SELECTED === id) renderEntries(d.form, d.entries || [], d.summary || {});
  } catch (e) {
    $("syncMsg").textContent = "가져오기 실패: " + e.message;
  } finally { SYNCING = false; }
}

function cellValue(f, e) {
  const v = (e.values || {})[f.key];
  if (f.type === "image") {
    const url = (e.photos || {})[f.key];
    return url ? `<a href="${esc(url)}" target="_blank" rel="noopener"><img class="thumb" src="${esc(url)}" alt="사진"></a>` : "";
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

function renderEntries(form, entries, summary) {
  const def = form.definition || { fields: [] };
  const fields = (def.fields || []).filter((f) => f.type !== "title");
  $("countPill").textContent = `${entries.length}건`;
  entryNote(form, summary || {});
  const head = ["#", "기록 시각", "보낸 사람"].concat(def.gps ? ["위치"] : []).concat(fields.map((f) => f.label || f.key));
  const rows = entries.slice().sort((a, b) => (b.seq || 0) - (a.seq || 0)).map((e) => {
    const g = ((e.meta || {}).gps) || null;
    const badges = (e.corrected ? ` <span class="badge fix" title="앞선 기록을 고쳐서 다시 보낸 기록입니다">고침</span>` : "")
      + (e.late ? ` <span class="badge late" title="입력을 닫은 뒤에 도착한 기록입니다(닫기 전에 써 둔 기록)">늦게 도착</span>` : "");
    const cells = [`<td>${e.seq}${badges}</td>`, `<td>${esc(e.created_local || e.created)}</td>`,
      `<td>${esc(String((e.meta || {}).sender || ""))}</td>`];
    const lat = Number(g && g.lat), lon = Number(g && g.lon), okLoc = g && Number.isFinite(lat) && Number.isFinite(lon);   // 휴대전화가 보낸 값 — 숫자일 때만
    if (def.gps) cells.push(`<td>${okLoc ? `<a href="https://map.kakao.com/link/map/${esc(String(lat))},${esc(String(lon))}" target="_blank" rel="noopener">${esc(String(lat))}, ${esc(String(lon))}</a>` : ""}</td>`);
    fields.forEach((f) => cells.push(`<td title="${esc(String((e.values || {})[f.key] ?? ""))}">${cellValue(f, e)}</td>`));
    return `<tr>${cells.join("")}</tr>`;
  });
  $("entryTable").innerHTML = `<thead><tr>${head.map((h) => `<th>${esc(h)}</th>`).join("")}</tr></thead>`
    + `<tbody>${rows.join("") || `<tr><td colspan="${head.length}" class="empty-hint">아직 받은 기록이 없습니다 — 조사자가 링크로 보내면 여기에 나타납니다.</td></tr>`}</tbody>`;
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

document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible" && SELECTED) refreshEntries(true); });

loadTemplates();
loadForms();
