// 오토다타 웹 — 정적 시작 페이지(field-survey-db/web) + 디지털 입력 양식 서버.
//
// 디지털 입력 양식(데이터 입력 관리):
//   · 이 PC의 도우미가 템플릿을 '양식 정의(JSON)'로 바꿔 POST /api/forms 로 올리면 양식 하나가 만들어진다.
//   · 현장 조사자는 공유 링크 /f/<id>?k=<입력 키> 를 휴대전화로 열어 기록한다(인터넷이 끊기면 기기에 저장했다가 다시 보냄).
//   · 도우미는 관리 키로 기록을 가져와 조사표 PDF·엑셀로 만든다. 관리 키는 만든 PC에만 있다.
//   · 양식마다 Durable Object(SQLite) 하나 — 기록 순서(seq)가 보장되어 '이 번호 뒤의 새 기록'만 받아 갈 수 있다.
//   · 사진은 기기에서 줄여(긴 변 1280px, JPEG) 보내고 기록과 따로 저장한다(행당 2MB 한도).
//   · 조사표 보며 입력: 도우미가 양식 쪽 그림(PNG, 쪽마다 수십 KB)을 PUT /api/forms/<id>/pages/<n> 으로 올리고,
//     휴대전화는 그 그림을 축소판으로 보여 준다(핀치 줌·칸 누르기, 아래 입력 창에서 ‹ 이전 · 다음 ›). 그림이 없으면 목록 입력.
import { DurableObject } from "cloudflare:workers";

const ID_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789";   // 헷갈리는 글자(0 o 1 l i) 제외
const MAX_ENTRY_JSON = 8 * 1024 * 1024;
const MAX_PHOTO_BYTES = 1500 * 1024;
const MAX_PHOTOS = 8;
const MAX_PAGE_BYTES = 1800 * 1024;     // 쪽 그림 한 장(SQLite 값 2MB 한도 안) — 보통 수십 KB

function randomId(n) {
  const buf = new Uint8Array(n);
  crypto.getRandomValues(buf);
  let s = "";
  for (const b of buf) s += ID_ALPHABET[b % ID_ALPHABET.length];
  return s;
}

function json(data, status = 200, extra = {}) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store", ...extra },
  });
}

function bad(msg, status = 400) {
  return json({ error: msg }, status);
}

function timingSafeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

function decodeDataUrl(s) {
  const m = /^data:(image\/(?:jpeg|png|webp));base64,([A-Za-z0-9+/=]+)$/.exec(s || "");
  if (!m) return null;
  const bin = atob(m[2]);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return { mime: m[1], bytes };
}

// ---------------------------------------------------------------- 양식 하나 = Durable Object 하나
export class FormRoom extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    ctx.blockConcurrencyWhile(async () => this._schema());
  }

  _schema() {
    this.ctx.storage.sql.exec(`CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)`);
    this.ctx.storage.sql.exec(`CREATE TABLE IF NOT EXISTS entries (
      seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, created TEXT NOT NULL,
      received TEXT NOT NULL, client_id TEXT, values_json TEXT NOT NULL, meta_json TEXT NOT NULL)`);
    this.ctx.storage.sql.exec(`CREATE TABLE IF NOT EXISTS photos (
      entry_id TEXT NOT NULL, field TEXT NOT NULL, mime TEXT NOT NULL, data BLOB NOT NULL,
      PRIMARY KEY (entry_id, field))`);
    // 조사표 보며 입력 — 양식 쪽 그림(도우미가 만들어 올림, 쪽마다 한 행)
    this.ctx.storage.sql.exec(`CREATE TABLE IF NOT EXISTS pages (
      page INTEGER PRIMARY KEY, mime TEXT NOT NULL, data BLOB NOT NULL)`);
  }

  _meta(k) {
    const rows = this.ctx.storage.sql.exec("SELECT v FROM meta WHERE k = ?", k).toArray();
    return rows.length ? rows[0].v : null;
  }

  _setMeta(k, v) {
    this.ctx.storage.sql.exec("INSERT OR REPLACE INTO meta (k, v) VALUES (?, ?)", k, v);
  }

  exists() {
    return this._meta("definition") !== null;
  }

  create(definition, writeKey, adminKey) {
    if (this.exists()) return { error: "이미 있는 양식입니다." };
    this._setMeta("definition", JSON.stringify(definition));
    this._setMeta("write_key", writeKey);
    this._setMeta("admin_key", adminKey);
    this._setMeta("created", new Date().toISOString());
    this._setMeta("closed", "0");
    return { ok: true };
  }

  _checkWrite(key) { return timingSafeEqual(this._meta("write_key") || "", key || ""); }
  _checkAdmin(key) { return timingSafeEqual(this._meta("admin_key") || "", key || ""); }

  /** 입력 페이지용 — 양식 정의와 닫힘 여부(입력 키 필요). */
  getPublic(writeKey) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkWrite(writeKey)) return { error: "링크의 키가 맞지 않습니다.", status: 403 };
    const pages = this.ctx.storage.sql.exec("SELECT page FROM pages ORDER BY page").toArray().map((r) => r.page);
    return { definition: JSON.parse(this._meta("definition")), closed: this._meta("closed") === "1",
             created: this._meta("created"), pages };    // 올라온 쪽 그림 — 휴대전화는 그림이 다 있을 때만 '조사표 보며 입력'
  }

  /** 현장에서 보낸 기록 하나 저장 — 같은 id 가 다시 오면(재전송) 기존 번호를 돌려준다. */
  submit(writeKey, entry) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkWrite(writeKey)) return { error: "링크의 키가 맞지 않습니다.", status: 403 };
    if (this._meta("closed") === "1") return { error: "입력이 닫힌 양식입니다. 담당자에게 문의하세요.", status: 409 };
    const id = String(entry.id || "").slice(0, 64);
    if (!/^[A-Za-z0-9_-]{8,64}$/.test(id)) return { error: "기록 id 형식 오류", status: 400 };
    const dup = this.ctx.storage.sql.exec("SELECT seq FROM entries WHERE id = ?", id).toArray();
    if (dup.length) return { ok: true, seq: dup[0].seq, duplicate: true };
    const values = entry.values && typeof entry.values === "object" ? entry.values : {};
    const meta = entry.meta && typeof entry.meta === "object" ? entry.meta : {};
    const photos = entry.photos && typeof entry.photos === "object" ? entry.photos : {};
    const photoRows = [];
    for (const [field, dataUrl] of Object.entries(photos)) {
      if (photoRows.length >= MAX_PHOTOS) break;
      const dec = decodeDataUrl(dataUrl);
      if (!dec || dec.bytes.byteLength > MAX_PHOTO_BYTES) return { error: `사진(${field})이 너무 크거나 형식이 맞지 않습니다.`, status: 400 };
      photoRows.push([field, dec.mime, dec.bytes.buffer]);
    }
    const now = new Date().toISOString();
    const created = typeof entry.created === "string" && entry.created.length <= 40 ? entry.created : now;
    const seq = this.ctx.storage.sql.exec(
      "INSERT INTO entries (id, created, received, client_id, values_json, meta_json) VALUES (?, ?, ?, ?, ?, ?) RETURNING seq",
      id, created, now, String(entry.client_id || "").slice(0, 64), JSON.stringify(values), JSON.stringify(meta)).one().seq;
    for (const [field, mime, buf] of photoRows) {
      this.ctx.storage.sql.exec("INSERT OR REPLACE INTO photos (entry_id, field, mime, data) VALUES (?, ?, ?, ?)", id, field, mime, buf);
    }
    return { ok: true, seq };
  }

  /** 관리용 — since 번호 뒤의 기록들(사진은 목록만, 내용은 photo 로 따로). */
  list(adminKey, since) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkAdmin(adminKey)) return { error: "관리 키가 맞지 않습니다.", status: 403 };
    const rows = this.ctx.storage.sql.exec(
      "SELECT seq, id, created, received, client_id, values_json, meta_json FROM entries WHERE seq > ? ORDER BY seq LIMIT 500",
      Number(since) || 0).toArray();
    const entries = rows.map((r) => ({ seq: r.seq, id: r.id, created: r.created, received: r.received, client_id: r.client_id,
                                       values: JSON.parse(r.values_json), meta: JSON.parse(r.meta_json), photos: [] }));
    if (entries.length) {
      const byId = new Map(entries.map((e) => [e.id, e]));
      const ph = this.ctx.storage.sql.exec("SELECT entry_id, field, mime, length(data) AS size FROM photos").toArray();
      for (const p of ph) { const e = byId.get(p.entry_id); if (e) e.photos.push({ field: p.field, mime: p.mime, size: p.size }); }
    }
    const total = this.ctx.storage.sql.exec("SELECT COUNT(*) AS n, COALESCE(MAX(seq), 0) AS last FROM entries").one();
    return { entries, total: total.n, last_seq: total.last, closed: this._meta("closed") === "1",
             definition: JSON.parse(this._meta("definition")), created: this._meta("created") };
  }

  /** 쪽 그림 저장(관리 키) — 양식을 만든 도우미가 쪽마다 한 번. */
  putPage(adminKey, page, mime, buf) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkAdmin(adminKey)) return { error: "관리 키가 맞지 않습니다.", status: 403 };
    this.ctx.storage.sql.exec("INSERT OR REPLACE INTO pages (page, mime, data) VALUES (?, ?, ?)", page, mime, buf);
    return { ok: true, page };
  }

  /** 쪽 그림 보기(입력 키) — 휴대전화 입력 화면. */
  getPage(writeKey, page) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkWrite(writeKey)) return { error: "링크의 키가 맞지 않습니다.", status: 403 };
    const rows = this.ctx.storage.sql.exec("SELECT mime, data FROM pages WHERE page = ?", page).toArray();
    if (!rows.length) return { error: "쪽 그림 없음", status: 404 };
    return { mime: rows[0].mime, data: rows[0].data };
  }

  photo(adminKey, entryId, field) {
    if (!this._checkAdmin(adminKey)) return { error: "관리 키가 맞지 않습니다.", status: 403 };
    const rows = this.ctx.storage.sql.exec("SELECT mime, data FROM photos WHERE entry_id = ? AND field = ?", entryId, field).toArray();
    if (!rows.length) return { error: "사진 없음", status: 404 };
    return { mime: rows[0].mime, data: rows[0].data };
  }

  setClosed(adminKey, closed) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkAdmin(adminKey)) return { error: "관리 키가 맞지 않습니다.", status: 403 };
    this._setMeta("closed", closed ? "1" : "0");
    return { ok: true, closed: !!closed };
  }

  async destroy(adminKey) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkAdmin(adminKey)) return { error: "관리 키가 맞지 않습니다.", status: 403 };
    await this.ctx.storage.deleteAll();   // 표까지 지워지므로 빈 표를 다시 만들어 둔다(다음 요청이 404 로 답하게)
    this._schema();
    return { ok: true };
  }
}

// ---------------------------------------------------------------- 라우팅
export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname;
    let m;
    try {
      if (path === "/api/forms" && request.method === "POST") return await createForm(request, env, url);
      if ((m = /^\/f\/([a-z0-9]{6,32})\/?$/.exec(path))) return await formPage(env, m[1], url);
      if ((m = /^\/api\/forms\/([a-z0-9]{6,32})(?:\/(.*))?$/.exec(path))) return await formApi(request, env, m[1], m[2] || "", url);
    } catch (e) {
      return bad("서버 오류: " + (e && e.message ? e.message : String(e)), 500);
    }
    return new Response("Not found", { status: 404 });
  },
};

async function createForm(request, env, url) {
  if (env.PUBLISH_KEY && !timingSafeEqual(request.headers.get("x-publish-key") || "", env.PUBLISH_KEY)) {
    return bad("양식 만들기 키가 맞지 않습니다.", 403);
  }
  let body;
  try { body = await request.json(); } catch (e) { return bad("JSON 본문이 필요합니다."); }
  const def = body && body.definition;
  if (!def || typeof def !== "object" || !Array.isArray(def.fields) || !def.fields.length) return bad("양식 정의(fields)가 필요합니다.");
  if (JSON.stringify(def).length > 512 * 1024) return bad("양식 정의가 너무 큽니다.");
  const id = randomId(10), writeKey = randomId(16), adminKey = randomId(32);
  const stub = env.FORMS.getByName(id);
  const r = await stub.create(def, writeKey, adminKey);
  if (r.error) return bad(r.error, 500);
  const share = `${url.origin}/f/${id}?k=${writeKey}`;
  return json({ id, write_key: writeKey, admin_key: adminKey, share_url: share }, 201);
}

async function formApi(request, env, id, rest, url) {
  let m;
  const stub = env.FORMS.getByName(id);
  const adminKey = request.headers.get("x-admin-key") || url.searchParams.get("admin") || "";
  const writeKey = request.headers.get("x-write-key") || url.searchParams.get("k") || "";
  if (rest === "" && request.method === "GET") {              // 입력 페이지가 쓰는 공개 정의
    const r = await stub.getPublic(writeKey);
    return r.error ? bad(r.error, r.status) : json(r);
  }
  if (rest === "entries" && request.method === "POST") {      // 현장 기록 보내기
    const len = Number(request.headers.get("content-length") || 0);
    if (len > MAX_ENTRY_JSON) return bad("기록이 너무 큽니다(사진을 줄여 주세요).", 413);
    let entry;
    try { entry = await request.json(); } catch (e) { return bad("JSON 본문이 필요합니다."); }
    const r = await stub.submit(writeKey, entry || {});
    return r.error ? bad(r.error, r.status) : json(r, r.duplicate ? 200 : 201);
  }
  if (rest === "entries" && request.method === "GET") {       // 도우미가 가져가기
    const r = await stub.list(adminKey, url.searchParams.get("since") || 0);
    return r.error ? bad(r.error, r.status) : json(r);
  }
  if ((m = /^pages\/(\d{1,3})$/.exec(rest)) && request.method === "PUT") {    // 도우미가 쪽 그림 올리기
    const mime = (request.headers.get("content-type") || "").split(";")[0].trim();
    if (!/^image\/(png|webp|jpeg)$/.test(mime)) return bad("쪽 그림은 PNG·WebP·JPEG 여야 합니다.", 415);
    const len = Number(request.headers.get("content-length") || 0);   // 본문을 읽기 전에 크기부터
    if (!len || len > MAX_PAGE_BYTES) return bad("쪽 그림이 비었거나 너무 큽니다.", 413);
    const buf = await request.arrayBuffer();
    if (!buf.byteLength || buf.byteLength > MAX_PAGE_BYTES) return bad("쪽 그림이 비었거나 너무 큽니다.", 413);
    const r = await stub.putPage(adminKey, Number(m[1]), mime, buf);
    return r.error ? bad(r.error, r.status) : json(r);
  }
  if ((m = /^pages\/(\d{1,3})$/.exec(rest)) && request.method === "GET") {    // 휴대전화가 쪽 그림 받기(한 번 받으면 보관)
    const r = await stub.getPage(writeKey, Number(m[1]));
    if (r.error) return bad(r.error, r.status);
    return new Response(r.data, { headers: { "content-type": r.mime, "cache-control": "private, max-age=2592000, immutable",
                                             "x-content-type-options": "nosniff" } });
  }
  if ((m = /^photos\/([A-Za-z0-9_-]{8,64})\/(.{1,200})$/.exec(rest)) && request.method === "GET") {
    const r = await stub.photo(adminKey, m[1], decodeURIComponent(m[2]));
    if (r.error) return bad(r.error, r.status);
    return new Response(r.data, { headers: { "content-type": r.mime, "cache-control": "private, max-age=0" } });
  }
  if ((rest === "close" || rest === "open") && request.method === "POST") {
    const r = await stub.setClosed(adminKey, rest === "close");
    return r.error ? bad(r.error, r.status) : json(r);
  }
  if (rest === "" && request.method === "DELETE") {
    const r = await stub.destroy(adminKey);
    return r.error ? bad(r.error, r.status) : json(r);
  }
  return bad("없는 주소입니다.", 404);
}

// ---------------------------------------------------------------- 현장 입력 페이지(휴대전화)
async function formPage(env, id, url) {
  const stub = env.FORMS.getByName(id);
  const r = await stub.getPublic(url.searchParams.get("k") || "");
  const headers = {
    "content-type": "text/html; charset=utf-8",
    "cache-control": "no-store",
    "content-security-policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; form-action 'none'; base-uri 'none'",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
  };
  if (r.error) {
    return new Response(shellHtml("오토다타 입력 양식", `<div class="card"><h1>양식을 열 수 없습니다</h1><p>${escapeHtml(r.error)}</p><p class="muted">링크를 보낸 담당자에게 확인해 주세요.</p></div>`),
      { status: r.status || 400, headers });
  }
  const payload = JSON.stringify({ id, key: url.searchParams.get("k"), definition: r.definition, closed: r.closed, pages: r.pages || [] }).replace(/</g, "\\u003c");
  return new Response(shellHtml(r.definition.title || "오토다타 입력 양식", FORM_BODY, `window.__FORM__ = ${payload};` + FORM_SCRIPT, FORM_VIEW), { headers });
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function shellHtml(title, body, script = "", outside = "") {
  return `<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover, interactive-widget=resizes-content">
<title>${escapeHtml(title)}</title>
<style>
  :root { --ink:#1e2126; --line:#dfe5da; --muted:#6b7480; --green:#4e9f2f; --green-dark:#3f8425; --lime:#7dc242; --soft:#eef7e5; --warn:#fff4d6; --err:#ffe3e3; --pen:#173f9c; }
  * { box-sizing: border-box; }
  body { margin:0; background:#f2f5ee; color:var(--ink); font-family:-apple-system, "Malgun Gothic", "Apple SD Gothic Neo", "Noto Sans KR", sans-serif; font-size:16px; line-height:1.5; word-break:keep-all; }
  .band { background:#1e2126; color:#fff; padding:14px 16px calc(14px + env(safe-area-inset-top)); position:sticky; top:0; z-index:5; }
  .band h1 { font-size:17px; margin:0; font-weight:700; }
  .band .tag { font-size:12px; color:#aeb6ad; margin-top:2px; }
  .wrap { max-width:640px; margin:0 auto; padding:12px 12px 120px; }
  .card { background:#fff; border:1px solid var(--line); border-radius:14px; padding:14px; margin:0 0 12px; }
  .card h1 { font-size:18px; margin:0 0 8px; }
  .muted { color:var(--muted); font-size:13px; }
  .sec { font-size:13px; font-weight:700; color:var(--green-dark); margin:14px 0 6px; letter-spacing:.02em; }
  .sec.ttl { font-size:15px; color:var(--ink); margin-top:4px; }
  .f { margin:0 0 12px; }
  .f label.l { display:block; font-size:14px; font-weight:600; margin:0 0 4px; }
  input[type=text], input[type=number], textarea, select, input[type=date], input[type=time], input[type=datetime-local] { width:100%; font:inherit; font-size:16px; padding:11px 12px; border:1px solid var(--line); border-radius:10px; background:#fff; color:var(--ink); }
  input[type=date], input[type=time], input[type=datetime-local] { min-height:46px; padding:9px 12px; }
  input[type=number] { font-variant-numeric: tabular-nums; }
  input:focus, textarea:focus, select:focus { outline:2px solid var(--lime); border-color:var(--lime); }
  textarea { min-height:72px; resize:vertical; }
  .chk { display:flex; align-items:center; gap:10px; padding:10px 12px; border:1px solid var(--line); border-radius:10px; font-size:15px; }
  .chk input { width:22px; height:22px; }
  .photo { display:flex; align-items:center; gap:10px; }
  .photo img { width:84px; height:84px; object-fit:cover; border-radius:10px; border:1px solid var(--line); background:#f6f6f6; }
  .photo .pbtn { flex:1; }
  .btn { display:inline-flex; align-items:center; justify-content:center; gap:6px; padding:12px 16px; border-radius:12px; border:1px solid var(--green); background:var(--green); color:#fff; font:inherit; font-weight:700; cursor:pointer; }
  .btn.ghost { background:#fff; color:var(--green-dark); }
  .btn.small { padding:8px 12px; font-size:14px; }
  .btn:disabled { opacity:.5; }
  table.tbl { width:100%; border-collapse:collapse; font-size:14px; }
  table.tbl th, table.tbl td { border:1px solid var(--line); padding:4px; vertical-align:top; }
  table.tbl th { background:#f6f8f3; font-weight:600; text-align:left; font-size:12px; }
  table.tbl input { padding:8px; border-radius:6px; }
  .row-x { border:none; background:none; color:#c92a2a; font-size:16px; cursor:pointer; }
  .bar { position:fixed; left:0; right:0; bottom:0; background:#fff; border-top:1px solid var(--line); padding:10px 12px calc(10px + env(safe-area-inset-bottom)); display:flex; gap:8px; align-items:center; z-index:5; }
  .bar .btn { flex:1; }
  .status { font-size:13px; padding:8px 10px; border-radius:10px; margin:0 0 10px; }
  .status.ok { background:var(--soft); color:#2f6e18; }
  .status.warn { background:var(--warn); color:#7a5b00; }
  .status.err { background:var(--err); color:#b42323; }
  .hist { font-size:13px; list-style:none; padding:0; margin:0; }
  .hist li { padding:6px 0; border-bottom:1px solid var(--line); display:flex; justify-content:space-between; gap:8px; }
  .gps { display:flex; gap:8px; align-items:center; flex-wrap:wrap; }
  .gps span { font-size:13px; color:var(--muted); }
  .req { color:#c92a2a; font-weight:700; margin-left:2px; }
  .hint { font-size:12px; color:var(--muted); margin:2px 0 6px; }
  .unitw { display:flex; align-items:center; gap:8px; }
  .unitw span { font-size:14px; color:var(--muted); white-space:nowrap; }
  .chips { display:flex; flex-wrap:wrap; gap:8px; }
  .chip { position:relative; }
  .chip input { position:absolute; opacity:0; width:1px; height:1px; }
  .chip span { display:inline-block; padding:9px 14px; border:1px solid var(--line); border-radius:999px; background:#fff; font-size:15px; cursor:pointer; user-select:none; }
  .chip input:checked + span { background:var(--soft); border-color:var(--green); color:var(--green-dark); font-weight:700; }
  .chip input:focus-visible + span { outline:2px solid var(--lime); }
  .other-in { margin-top:8px; }
  .f.missing > label.l, .f.missing > .gl { color:#c92a2a; }
  .f.missing input[type=text], .f.missing input[type=number], .f.missing input[type=date], .f.missing input[type=time],
  .f.missing input[type=datetime-local], .f.missing textarea, .f.missing select, .f.missing .chip span, .f.missing .photo img { border-color:#e03131; }
  .f .miss { display:none; font-size:12px; color:#c92a2a; margin-top:4px; }
  .f.missing .miss { display:block; }
  .gl { display:block; font-size:14px; font-weight:600; margin:0 0 6px; }
  .tov { width:100%; margin:0 0 12px; }

  /* ---- 조사표 보며 입력: 종이 양식 그림(핀치 줌) + 아래 입력 창(이전·다음) ---- */
  body.vmode { overflow:hidden; overscroll-behavior:none; background:#e6e9e2; }
  body.vmode .band, body.vmode .wrap, body.vmode .bar { display:none; }
  #vapp { position:fixed; left:0; right:0; top:0; height:100vh; display:flex; flex-direction:column; background:#e6e9e2; z-index:10; }
  #vapp[hidden] { display:none; }
  .vtop { display:flex; align-items:center; gap:6px; padding:8px 10px; padding-top:calc(8px + env(safe-area-inset-top)); background:#1e2126; color:#fff; flex:none; }
  .vtitle { flex:1; min-width:0; font-weight:700; font-size:15px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .vprog { font-size:12px; color:#cfd6cc; white-space:nowrap; font-variant-numeric:tabular-nums; }
  .vprog b { color:#ff9b9b; font-weight:700; }
  .vtb { flex:none; border:1px solid #4a5058; background:#2b3036; color:#fff; border-radius:8px; padding:6px 9px; font:inherit; font-size:13px; line-height:1.2; cursor:pointer; white-space:nowrap; }
  .vview { position:relative; flex:1; min-height:0; overflow:hidden; touch-action:none; user-select:none; -webkit-user-select:none; -webkit-touch-callout:none; cursor:grab; }
  .vview.drag { cursor:grabbing; }
  .vstage { position:absolute; left:0; top:0; transform-origin:0 0; }
  .vstage.moving { will-change:transform; }
  .vstage.anim { transition:transform .22s ease-out; }
  .vpage { position:absolute; left:0; width:1000px; background:#fff; box-shadow:0 1px 5px rgba(0,0,0,.2); }
  .vpage img { position:absolute; left:0; top:0; width:100%; height:100%; pointer-events:none; -webkit-user-drag:none; user-select:none; }
  .vpno { position:absolute; left:2px; top:-24px; font-size:15px; color:#59615a; font-weight:700; }
  .vb { position:absolute; display:flex; align-items:center; padding:0 .22em; color:var(--pen); font-weight:600; line-height:1.15; overflow:hidden; white-space:nowrap; border-radius:2px;
        background:rgba(56,132,255,.08); box-shadow:inset 0 0 0 1.5px rgba(56,120,220,.30); }
  .vb.has { background:rgba(255,255,255,.9); box-shadow:inset 0 0 0 1.5px rgba(56,120,220,.16); }
  .vb.mk, .vb.mk.has, .vb.vtable { background:rgba(56,132,255,.05); }
  .vb.vtable { box-shadow:inset 0 0 0 1.5px rgba(56,120,220,.18); }
  .vb.multi { white-space:pre-wrap; align-items:flex-start; padding-top:.1em; word-break:break-all; }
  .vb.t-check { justify-content:center; font-weight:800; }
  .vb.t-image { justify-content:center; padding:0; }
  .vb.t-image img { width:100%; height:100%; object-fit:contain; }
  .vb.need::after { content:"*"; position:absolute; top:-.05em; right:.18em; color:#e03131; font-weight:800; font-size:max(14px, .7em); }
  .vb.cur { background:rgba(255,212,92,.32); box-shadow:inset 0 0 0 3px #f08c00, 0 0 0 3px rgba(240,140,0,.28); z-index:3; }
  .vb.cur.has { background:rgba(255,246,219,.96); }
  .vb.vtable.cur { background:rgba(255,212,92,.10); box-shadow:inset 0 0 0 2px rgba(240,140,0,.6); z-index:1; }
  .vb.miss { background:rgba(255,90,90,.18); box-shadow:inset 0 0 0 3px #e03131; }
  .vb.off { background:repeating-linear-gradient(45deg, rgba(0,0,0,.06) 0 6px, transparent 6px 12px); box-shadow:none; color:transparent; }
  .vb.off::after { display:none; }
  .vmk { position:absolute; display:none; align-items:center; justify-content:center; color:var(--pen); font-weight:800; pointer-events:none; line-height:1; z-index:4; }
  .vmk.on { display:flex; }
  .vmk.circle.on { border:3px solid var(--pen); border-radius:50%; }
  .vmore { position:absolute; right:3px; bottom:3px; background:var(--pen); color:#fff; font-size:15px; font-weight:700; padding:1px 7px; border-radius:8px; z-index:4; }
  .vzoom { position:absolute; right:10px; bottom:10px; display:flex; flex-direction:column; gap:6px; z-index:6; }
  .vzoom button { width:42px; height:42px; border-radius:10px; border:1px solid #c9cfc4; background:rgba(255,255,255,.95); font-size:20px; color:var(--ink); cursor:pointer; box-shadow:0 1px 3px rgba(0,0,0,.15); touch-action:manipulation; }
  .vhelp { position:absolute; left:10px; bottom:10px; right:66px; font-size:12.5px; color:#3d4540; background:rgba(255,255,255,.92); padding:6px 10px; border-radius:8px; pointer-events:none; z-index:5; }
  .vtoast { position:absolute; left:50%; top:10px; transform:translateX(-50%); width:max-content; max-width:92%; padding:8px 12px; border-radius:10px; font-size:14px; z-index:7; box-shadow:0 2px 10px rgba(0,0,0,.18); }
  .vtoast.ok { background:#eef7e5; color:#2f6e18; } .vtoast.warn { background:#fff4d6; color:#7a5b00; } .vtoast.err { background:#ffe3e3; color:#b42323; }
  .vpanel { flex:none; display:flex; align-items:stretch; gap:6px; background:#fff; border-top:1px solid var(--line); padding:8px 6px; box-shadow:0 -2px 8px rgba(0,0,0,.06); }
  .vnav { flex:none; width:48px; border:1px solid var(--green); background:var(--soft); color:var(--green-dark); border-radius:12px; font-size:34px; line-height:1; font-weight:700; cursor:pointer; touch-action:manipulation; -webkit-tap-highlight-color:transparent; }
  .vnav:active { background:#d4ecbf; }
  .vmid { flex:1; min-width:0; display:flex; flex-direction:column; gap:6px; }
  .vlabel { font-size:15px; display:flex; align-items:baseline; gap:6px; flex-wrap:wrap; line-height:1.3; }
  .vlabel b { font-weight:700; }
  .vpos { font-size:12px; color:var(--muted); font-variant-numeric:tabular-nums; }
  .vhint { font-size:12px; color:var(--muted); }
  .vctl input[type=text], .vctl input[type=number], .vctl textarea, .vctl input[type=date], .vctl input[type=time], .vctl input[type=datetime-local] { font-size:17px; padding:9px 11px; }
  .vctl textarea { min-height:0; resize:none; }
  .vrow { display:flex; gap:6px; align-items:center; }
  .vrow[hidden], .vctl textarea[hidden] { display:none; }
  .vunit { font-size:14px; color:var(--muted); white-space:nowrap; }
  .vunit:empty { display:none; }
  .vmini { flex:none; border:1px solid var(--line); background:#f6f8f3; border-radius:10px; padding:9px 12px; font:inherit; font-size:14px; cursor:pointer; white-space:nowrap; }
  .vchips { display:flex; flex-wrap:wrap; gap:6px; max-height:132px; overflow:auto; }
  .vchip { border:1px solid var(--line); background:#fff; border-radius:999px; padding:8px 14px; font:inherit; font-size:15px; cursor:pointer; touch-action:manipulation; }
  .vchip.on { background:var(--soft); border-color:var(--green); color:var(--green-dark); font-weight:700; }
  .vchip.on::before { content:"√ "; }
  .vbig { width:100%; border:1px solid var(--line); background:#fff; border-radius:12px; padding:11px; font:inherit; font-size:17px; cursor:pointer; text-align:left; }
  .vbig.on { background:var(--soft); border-color:var(--green); color:var(--green-dark); font-weight:700; }
  .vphoto { display:flex; gap:8px; align-items:center; }
  .vphoto img { width:56px; height:56px; object-fit:cover; border-radius:8px; border:1px solid var(--line); }
  .vtbl-tools { display:flex; gap:6px; flex-wrap:wrap; }
  .vbar { flex:none; display:flex; gap:8px; padding:8px 10px calc(8px + env(safe-area-inset-bottom)); background:#fff; border-top:1px solid var(--line); }
  .vbar .btn { flex:1; padding:11px; }
  body.kbd .vbar, body.kbd .vhelp, body.kbd .vzoom { display:none; }
  .vdrawer { position:absolute; inset:0; background:rgba(0,0,0,.35); z-index:20; display:flex; align-items:flex-end; }
  .vdrawer[hidden] { display:none; }
  .vdr-in { background:#fff; width:100%; max-height:70%; overflow:auto; border-radius:14px 14px 0 0; padding:12px 14px calc(14px + env(safe-area-inset-bottom)); }
  .vdr-h { display:flex; justify-content:space-between; align-items:center; margin:0 0 8px; }
  @media (min-width: 900px) {
    .vpanel { padding-left:max(12px, calc(50% - 440px)); padding-right:max(12px, calc(50% - 440px)); }
    .vbar { padding-left:max(12px, calc(50% - 440px)); padding-right:max(12px, calc(50% - 440px)); }
  }
</style>
</head>
<body>
<div class="band"><h1 id="ttl">${escapeHtml(title)}</h1><div class="tag">오토다타 현장 입력 · 기록은 팀 담당자의 컴퓨터로 모입니다</div></div>
<div class="wrap">${body}</div>
${outside}
<script>${script}</script>
</body>
</html>`;
}

// 목록 입력(한 줄에 한 항목) — 그림이 없는 양식, 또는 '☰ 목록'을 고른 경우
const FORM_BODY = `
<div id="status" class="status" hidden></div>
<form id="form" class="card" autocomplete="off"></form>
<div class="card">
  <div class="sec" style="margin-top:0">보낸 기록</div>
  <ul id="hist" class="hist muted"><li>아직 없음</li></ul>
</div>
<div class="bar">
  <button class="btn ghost small" type="button" id="resetBtn">새로 쓰기</button>
  <button class="btn" type="button" id="sendBtn">기록 보내기</button>
</div>`;

// 조사표 보며 입력 — 위: 종이 양식 축소판(핀치 줌·칸 누르기), 아래: 입력 창(‹ 이전 · 다음 ›)
const FORM_VIEW = `
<div id="vapp" hidden>
  <div class="vtop">
    <div class="vtitle" id="vTitle"></div>
    <span class="vprog" id="vProg"></span>
    <button type="button" class="vtb" id="vGps" hidden>📍 위치</button>
    <button type="button" class="vtb" id="vHistBtn">보낸 기록</button>
    <button type="button" class="vtb" id="vListBtn">☰ 목록</button>
  </div>
  <div class="vview" id="vView">
    <div class="vstage" id="vStage"></div>
    <div class="vtoast" id="vToast" hidden></div>
    <div class="vhelp" id="vHelp">두 손가락으로 벌려 확대 · 끌어서 이동 · 칸을 누르면 아래에서 입력</div>
    <div class="vzoom">
      <button type="button" id="vZin" aria-label="확대">＋</button>
      <button type="button" id="vZout" aria-label="축소">－</button>
      <button type="button" id="vFit" aria-label="화면 폭에 맞추기">⤢</button>
    </div>

  </div>
  <div class="vpanel" id="vPanel">
    <button type="button" class="vnav" id="vPrev" aria-label="이전 항목">‹</button>
    <div class="vmid">
      <div class="vlabel" aria-live="polite"><span class="vpos" id="vPos"></span><b id="vName"></b><b class="req" id="vReq" hidden>*</b><span class="vhint" id="vHint"></span></div>
      <div class="vctl" id="vCtl">
        <div class="vrow" id="vRowText"><input id="vText" type="text" autocomplete="off" enterkeyhint="next"><span class="vunit" id="vUnitT"></span></div>
        <div class="vrow" id="vRowNum"><input id="vNum" type="number" inputmode="decimal" step="any" enterkeyhint="next"><span class="vunit" id="vUnitN"></span></div>
        <textarea id="vArea" rows="2"></textarea>
        <div class="vrow" id="vRowDate"><input id="vDate" type="date"><button type="button" class="vmini" id="vToday">오늘</button></div>
        <div class="vrow" id="vRowTime"><input id="vTime" type="time"><button type="button" class="vmini" id="vNowT">지금</button></div>
        <div class="vrow" id="vRowDt"><input id="vDt" type="datetime-local"><button type="button" class="vmini" id="vNowDt">지금</button></div>
        <div id="vDyn"></div>
      </div>
    </div>
    <button type="button" class="vnav" id="vNext" aria-label="다음 항목">›</button>
  </div>
  <div class="vbar">
    <button class="btn ghost small" type="button" id="vReset">새로 쓰기</button>
    <button class="btn" type="button" id="vSend">기록 보내기</button>
  </div>
  <div class="vdrawer" id="vDrawer" hidden>
    <div class="vdr-in"><div class="vdr-h"><b>보낸 기록</b><button type="button" class="vmini" id="vDrClose">닫기</button></div><ul id="vHist" class="hist muted"></ul></div>
  </div></div>`;

const FORM_SCRIPT = String.raw`
(() => {
  const F = window.__FORM__;
  const def = F.definition, fields = def.fields || [];
  const KEYQ = "k=" + encodeURIComponent(F.key || "");
  const API = "/api/forms/" + F.id + "/entries?" + KEYQ;
  const QKEY = "autodata_q_" + F.id, HKEY = "autodata_h_" + F.id, DKEY = "autodata_d_" + F.id, CKEY = "autodata_client", MKEY = "autodata_mode";
  const $ = (id) => document.getElementById(id);
  const OTHER = "__other__";
  const byKey = new Map(fields.map((f) => [f.key, f]));
  let clientId = null;
  try { clientId = localStorage.getItem(CKEY); if (!clientId) { clientId = rid(12); localStorage.setItem(CKEY, clientId); } } catch (e) { clientId = rid(12); }

  function ftime(iso) { const d = new Date(iso); if (isNaN(d)) return String(iso || ""); const p = (n) => String(n).padStart(2, "0"); return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes()); }
  function rid(n) { const a = "abcdefghjkmnpqrstuvwxyz23456789"; let s = ""; const b = new Uint8Array(n); crypto.getRandomValues(b); for (const x of b) s += a[x % a.length]; return s; }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
  function pad(n) { return String(n).padStart(2, "0"); }
  function today() { const d = new Date(); return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()); }
  function nowHM() { const d = new Date(); return pad(d.getHours()) + ":" + pad(d.getMinutes()); }

  // ==================================================================== 값(두 화면 공통)
  // S.v[key]: 글·숫자·날짜는 문자열, 체크는 true/false, 고르기는 고른 선택지 배열, 표는 줄 배열(빈 줄 포함 — 종이의 줄 자리)
  // S.ot[key]: '직접 입력'을 골랐을 때 적은 글(고르지 않았으면 없음), S.photos[key]: 사진(dataURL)
  const S = { v: {}, ot: {}, photos: {} };
  let gps = null;
  const colsOf = (f) => (f.columns && f.columns.length ? f.columns : ["값"]);
  function tableArr(f) { if (!Array.isArray(S.v[f.key])) S.v[f.key] = []; return S.v[f.key]; }
  function cellStr(x) { return x == null ? "" : String(x).trim(); }
  function rowAny(f, r) { return !!r && colsOf(f).some((c) => cellStr(r[c])); }
  function valOf(f) {
    const v = S.v[f.key];
    switch (f.type) {
      case "check": return v === true;
      case "number": { const s = cellStr(v); return s === "" ? "" : (isNaN(Number(s)) ? s : Number(s)); }
      case "choice": {
        const a = (Array.isArray(v) ? v : (v ? [v] : [])).map(cellStr).filter(Boolean);
        if (S.ot[f.key] !== undefined && cellStr(S.ot[f.key])) a.push(cellStr(S.ot[f.key]));
        return f.multiple ? a : (a[0] || "");
      }
      case "table": {
        const ct = f.col_types || {}, out = [];
        for (const r of (Array.isArray(v) ? v : [])) {
          if (!rowAny(f, r)) continue;
          const o = {};
          for (const c of colsOf(f)) { const s = cellStr(r[c]); o[c] = ct[c] === "number" && s !== "" && !isNaN(Number(s)) ? Number(s) : s; }
          out.push(o);
        }
        return out;
      }
      case "datetime": return cellStr(v).replace("T", " ");
      default: return cellStr(v);
    }
  }
  function filled(f) {
    if (f.type === "image") return !!S.photos[f.key];
    const v = valOf(f);
    return Array.isArray(v) ? v.length > 0 : (typeof v === "number" || v === true || !!v);
  }
  function shown(f) {
    if (!f.show_if) return true;
    const b = byKey.get(f.show_if.field);
    if (!b) return true;
    const v = valOf(b);
    return Array.isArray(v) ? v.includes(f.show_if.value) : v === f.show_if.value;
  }
  function collect() {
    const values = {};
    for (const f of fields) if (f.type !== "title" && f.type !== "image" && shown(f)) values[f.key] = valOf(f);
    return values;
  }
  // 쓰던 기록 임시 저장 — 화면이 꺼지거나 새로 고쳐도 이어 쓰기(사진은 크기 때문에 빼고)
  let draftT = null;
  function saveDraft() { clearTimeout(draftT); draftT = setTimeout(() => { try { localStorage.setItem(DKEY, JSON.stringify({ v: S.v, ot: S.ot, t: Date.now() })); } catch (e) {} }, 300); }
  function loadDraft() {
    try { const d = JSON.parse(localStorage.getItem(DKEY) || "null"); if (d && d.v && typeof d.v === "object") { S.v = d.v; S.ot = d.ot || {}; return Object.keys(d.v).some((k) => { const f = byKey.get(k); return f && filled(f); }); } } catch (e) {}
    return false;
  }
  function clearDraft() { clearTimeout(draftT); try { localStorage.removeItem(DKEY); } catch (e) {} }

  // ==================================================================== 화면 고르기
  // 조사표 그림이 쪽마다 다 올라와 있을 때만(예전 웹에서 만든 양식 등 그림이 빠진 양식은 목록 입력)
  const have = new Set((F.pages || []).map(Number));
  const VIEW = def.view && Array.isArray(def.view.pages) && def.view.pages.length && def.view.items
    && def.view.pages.every((p) => Number.isInteger(p.page) && have.has(p.page) && p.w > 0 && p.h > 0) ? def.view : null;
  let viewOk = !!VIEW;
  let mode = viewOk ? "view" : "list";
  try { const m = localStorage.getItem(MKEY); if (viewOk && (m === "view" || m === "list")) mode = m; } catch (e) {}

  function status(msg, kind, ms) {
    if (mode === "view") return toast(msg, kind, ms);
    const el = $("status"); if (!msg) { el.hidden = true; return; } el.hidden = false; el.className = "status " + (kind || "ok"); el.textContent = msg;
  }

  // ==================================================================== 목록 입력
  const form = $("form");
  function labelHtml(f, cls) { return '<label class="' + (cls || "l") + '">' + esc(f.label || f.key) + (f.required ? '<b class="req" title="필수">*</b>' : "") + "</label>"; }
  function wrap(f, inner) {
    const si = f.show_if ? ' data-sf="' + esc(f.show_if.field) + '"' : "";
    return '<div class="f" data-f="' + esc(f.key) + '"' + si + ">" + inner + (f.required ? '<div class="miss">필수 항목입니다</div>' : "") + "</div>";
  }
  function hasOther(f) { return !!f.other && !(f.options || []).includes(f.other); }   // '직접 입력' 이 선택지 이름과 같으면 단추를 두 번 두지 않는다
  function choiceHtml(f) {
    const k = esc(f.key), opts = f.options || [], multi = !!f.multiple, name = "c_" + k, oth = hasOther(f);
    let h;
    if (!multi && opts.length > 8) {
      h = '<select data-k="' + k + '"><option value="">— 고르세요 —</option>' + opts.map((o) => '<option value="' + esc(o) + '">' + esc(o) + "</option>").join("")
        + (oth ? '<option value="' + OTHER + '">' + esc(f.other) + "</option>" : "") + "</select>";
    } else {
      const t = multi ? "checkbox" : "radio";
      h = '<div class="chips">' + opts.map((o) => '<label class="chip"><input type="' + t + '" name="' + name + '" data-c="' + k + '" value="' + esc(o) + '"><span>' + esc(o) + "</span></label>").join("")
        + (oth ? '<label class="chip"><input type="' + t + '" name="' + name + '" data-c="' + k + '" value="' + OTHER + '"><span>' + esc(f.other) + "</span></label>" : "") + "</div>";
    }
    if (oth) h += '<input type="text" class="other-in" data-o="' + k + '" placeholder="직접 적기" hidden>';
    return h;
  }
  function listHtml(list) {
    let html = "";
    for (let i = 0; i < list.length; i++) {
      const f = list[i];
      if (f.type === "title") { html += '<div class="sec ttl">' + esc(f.value || f.label) + "</div>"; continue; }
      const k = esc(f.key), ph = f.hint ? ' placeholder="' + esc(f.hint) + '"' : "";
      if (f.type === "check" && f.group) {             // 이름 앞부분이 같은 연속 체크 → 한 무리의 단추
        const grp = [f];
        while (i + 1 < list.length && list[i + 1].type === "check" && list[i + 1].group === f.group && list[i + 1].page === f.page) grp.push(list[++i]);
        html += '<div class="f"><span class="gl">' + esc(f.group) + '</span><div class="chips">'
          + grp.map((g) => '<label class="chip"><input type="checkbox" data-k="' + esc(g.key) + '"><span>' + esc(g.label || g.key) + "</span></label>").join("") + "</div></div>";
        continue;
      }
      let inner;
      if (f.type === "check") inner = '<label class="chk"><input type="checkbox" data-k="' + k + '"> ' + esc(f.label || f.key) + "</label>";
      else if (f.type === "number") {
        const inp = '<input type="number" inputmode="decimal" step="any" data-k="' + k + '"' + ph + ">";
        inner = labelHtml(f) + (f.unit ? '<div class="unitw">' + inp + "<span>" + esc(f.unit) + "</span></div>" : inp);
      } else if (f.type === "date") inner = labelHtml(f) + '<input type="date" data-k="' + k + '">';
      else if (f.type === "time") inner = labelHtml(f) + '<input type="time" data-k="' + k + '">';
      else if (f.type === "datetime") inner = labelHtml(f) + '<input type="datetime-local" data-k="' + k + '">';
      else if (f.type === "choice") inner = labelHtml(f, "gl") + (f.multiple ? '<div class="hint">여러 개 고를 수 있습니다</div>' : "") + choiceHtml(f);
      else if (f.type === "image") inner = labelHtml(f) + '<div class="photo"><img data-prev="' + k + '" alt=""><label class="btn ghost small pbtn">📷 사진 찍기/고르기<input type="file" accept="image/*" capture="environment" data-photo="' + k + '" hidden></label></div>';
      else if (f.type === "table") {
        inner = labelHtml(f) + '<table class="tbl" data-table="' + k + '"><thead><tr>' + colsOf(f).map((c) => "<th>" + esc(c) + "</th>").join("") + '<th></th></tr></thead><tbody></tbody></table><button type="button" class="btn ghost small" data-addrow="' + k + '" style="margin-top:6px">＋ 줄 추가</button>';
      } else {
        const long = f.multiline !== undefined ? !!f.multiline : ((f.label || f.key).length > 12 || /설명|비고|특이|내용|메모/.test(f.label || f.key));
        const inp = long ? '<textarea data-k="' + k + '"' + ph + "></textarea>" : '<input type="text" data-k="' + k + '"' + ph + ">";
        inner = labelHtml(f) + (f.unit ? '<div class="unitw">' + inp + "<span>" + esc(f.unit) + "</span></div>" : inp);
      }
      if (f.hint && (f.type === "choice" || f.type === "image")) inner += '<div class="hint">' + esc(f.hint) + "</div>";
      html += wrap(f, inner);
    }
    return html;
  }
  const q = (sel) => form.querySelector(sel);
  const qk = (attr, key) => form.querySelector("[" + attr + '="' + CSS.escape(key) + '"]');
  function renderList() {
    let html = "";
    if (viewOk) html += '<button type="button" class="btn ghost small tov" id="toView">📄 조사표 보며 입력</button>';
    if (F.closed) html += '<div class="status warn">이 양식은 입력이 닫혔습니다. 담당자에게 문의하세요.</div>';
    if (fields.some((f) => f.required)) html += '<p class="muted" style="margin:0 0 10px"><b class="req">*</b> 표시는 꼭 채워야 보낼 수 있습니다.</p>';
    const pages = [...new Set(fields.map((x) => x.page))];
    for (const p of pages) {
      if (pages.length > 1) html += '<div class="sec">' + esc((Number(p) || 0) + 1) + "쪽</div>";
      html += listHtml(fields.filter((f) => f.page === p));
    }
    if (def.gps) html += '<div class="f gps"><button type="button" class="btn ghost small" id="gpsBtn">📍 현재 위치 넣기</button><span id="gpsOut">' + (gps ? esc(gps.lat + ", " + gps.lon + " (±" + gps.acc + "m)") : "위치 없음") + "</span></div>";
    form.innerHTML = html;
    for (const f of fields) if (f.type === "table") { const n = Math.max(1, tableArr(f).length); for (let i = 0; i < n; i++) addRow(f.key); }
    fillList();
    form.querySelectorAll("[data-addrow]").forEach((b) => b.addEventListener("click", () => { addRow(b.dataset.addrow); readList(byKey.get(b.dataset.addrow)); }));
    form.querySelectorAll("[data-photo]").forEach((inp) => inp.addEventListener("change", () => takePhoto(inp.dataset.photo, inp)));
    const tv = $("toView"); if (tv) tv.addEventListener("click", () => setMode("view"));
    const g = $("gpsBtn"); if (g) g.addEventListener("click", getGps);
    listShowIf();
  }
  function addRow(key) {
    const f = byKey.get(key), ct = f.col_types || {};
    const tb = qk("data-table", key).querySelector("tbody");
    const tr = document.createElement("tr");
    tr.innerHTML = colsOf(f).map((c) => ct[c] === "number"
      ? '<td><input type="number" inputmode="decimal" step="any" data-col="' + esc(c) + '"></td>'
      : '<td><input type="text" data-col="' + esc(c) + '"></td>').join("") + '<td><button type="button" class="row-x" title="줄 삭제">✕</button></td>';
    tr.querySelector(".row-x").addEventListener("click", () => { tr.remove(); readList(f); });
    tb.appendChild(tr);
  }
  function fillList() {
    for (const f of fields) {
      if (f.type === "title") continue;
      const v = S.v[f.key];
      if (f.type === "table") {
        const rows = tableArr(f);
        qk("data-table", f.key).querySelectorAll("tbody tr").forEach((tr, i) => tr.querySelectorAll("input[data-col]").forEach((inp) => { inp.value = rows[i] ? cellStr(rows[i][inp.dataset.col]) : ""; }));
      } else if (f.type === "choice") {
        const sel = Array.isArray(v) ? v : (v ? [v] : []);
        const ot = S.ot[f.key];
        const s = q('select[data-k="' + CSS.escape(f.key) + '"]');
        if (s) s.value = ot !== undefined ? OTHER : (sel[0] || "");
        form.querySelectorAll('[data-c="' + CSS.escape(f.key) + '"]').forEach((inp) => { inp.checked = inp.value === OTHER ? ot !== undefined : sel.includes(inp.value); inp.dataset.on = inp.checked ? "1" : ""; });
        const o = qk("data-o", f.key); if (o) { o.hidden = ot === undefined; o.value = ot || ""; }
      } else if (f.type === "image") {
        const im = q('img[data-prev="' + CSS.escape(f.key) + '"]'); if (im && S.photos[f.key]) im.src = S.photos[f.key];
      } else {
        const el = qk("data-k", f.key); if (!el) continue;
        if (f.type === "check") el.checked = v === true; else el.value = v == null ? "" : String(v);
      }
    }
  }
  function readList(f) {                              // 목록 화면의 입력 → 값
    if (!f) return;
    if (f.type === "table") {
      const rows = [];
      qk("data-table", f.key).querySelectorAll("tbody tr").forEach((tr) => { const r = {}; tr.querySelectorAll("input[data-col]").forEach((i) => { r[i.dataset.col] = i.value; }); rows.push(r); });
      S.v[f.key] = rows;
    } else if (f.type === "choice") {
      const s = q('select[data-k="' + CSS.escape(f.key) + '"]');
      let picked = s ? (s.value ? [s.value] : []) : Array.from(form.querySelectorAll('[data-c="' + CSS.escape(f.key) + '"]:checked')).map((x) => x.value);
      const otherOn = picked.includes(OTHER);
      S.v[f.key] = picked.filter((x) => x !== OTHER);
      if (otherOn) S.ot[f.key] = (qk("data-o", f.key) || {}).value || ""; else delete S.ot[f.key];
      const o = qk("data-o", f.key); if (o) o.hidden = !otherOn;
    } else if (f.type !== "image") {
      const el = qk("data-k", f.key); if (!el) return;
      S.v[f.key] = f.type === "check" ? el.checked : el.value;
    }
    saveDraft();
  }
  function listShowIf() { form.querySelectorAll("[data-sf]").forEach((el) => { const f = byKey.get(el.dataset.f); el.hidden = f ? !shown(f) : false; }); }
  function onListEdit(ev) {
    const t = ev.target; if (!t || !t.dataset) return;
    let key = t.dataset.k || t.dataset.c || t.dataset.o;
    if (!key && t.dataset.col !== undefined) { const tb = t.closest("[data-table]"); key = tb && tb.dataset.table; }
    const f = key && byKey.get(key); if (!f) return;
    readList(f);
    if (t.dataset.c && ev.type === "change" && t.value === OTHER && t.checked) { const o = qk("data-o", key); if (o) o.focus(); }
    const box = t.closest("[data-f].missing"); if (box && filled(byKey.get(box.dataset.f) || f)) box.classList.remove("missing");
    listShowIf();
  }
  form.addEventListener("input", onListEdit);
  form.addEventListener("change", onListEdit);
  form.addEventListener("click", (ev) => {           // 고른 단추를 다시 누르면 선택 취소(하나 고르기도 비울 수 있게)
    const t = ev.target;
    if (!t || t.type !== "radio" || !t.dataset.c) return;
    if (t.dataset.on === "1") { t.checked = false; t.dataset.on = ""; onListEdit({ target: t, type: "change" }); }
    else { form.querySelectorAll('[data-c="' + CSS.escape(t.dataset.c) + '"]').forEach((x) => { x.dataset.on = ""; }); t.dataset.on = "1"; }
  });

  // ==================================================================== 조사표 보며 입력
  const BASE = 1000, GAP = 36;                         // 쪽 폭(무대 단위) · 쪽 사이 간격
  const V = { s: 1, tx: 0, ty: 0, H: 0, pages: [], hit: [], els: new Map(), built: false, ready: false };
  const view = $("vView"), stage = $("vStage");
  const NAV = navOrder();
  let cur = { i: 0, row: 0, col: 0 };
  const isTouch = window.matchMedia && window.matchMedia("(pointer: coarse)").matches;

  function itemOf(f) { return VIEW ? VIEW.items[f.key] : null; }
  function navOrder() {                               // 종이 읽는 순서 — 쪽 → 위에서 아래(같은 줄은 왼쪽부터)
    const list = fields.filter((f) => f.type !== "title");
    if (!VIEW) return list;
    const pi = (it) => VIEW.pages.findIndex((p) => p.page === it.p);
    const on = list.filter((f) => itemOf(f) && pi(itemOf(f)) >= 0), off = list.filter((f) => !on.includes(f));
    on.sort((a, b) => { const A = itemOf(a), B = itemOf(b); return pi(A) - pi(B) || A.r[1] - B.r[1] || A.r[0] - B.r[0]; });
    const bands = [];
    for (const f of on) {
      const it = itemOf(f), cy = (it.r[1] + it.r[3]) / 2, h = it.r[3] - it.r[1], last = bands[bands.length - 1];
      if (last && last.pi === pi(it) && Math.abs(cy - last.cy) <= Math.min(h, last.h) * 0.5) last.items.push(f);
      else bands.push({ pi: pi(it), cy, h, items: [f] });
    }
    const out = [];
    for (const b of bands) out.push(...b.items.sort((a, c) => itemOf(a).r[0] - itemOf(c).r[0]));
    return out.concat(off);
  }
  function pageOf(it) { return V.pages.find((p) => p.page === it.p); }
  function rectPx(P, r) { return { x0: r[0] * BASE, y0: P.top + r[1] * P.h, x1: r[2] * BASE, y1: P.top + r[3] * P.h }; }
  function place(el, r) { el.style.left = (r[0] * 100) + "%"; el.style.top = (r[1] * 100) + "%"; el.style.width = ((r[2] - r[0]) * 100) + "%"; el.style.height = ((r[3] - r[1]) * 100) + "%"; }
  function fontFor(P, r, multi) { const h = (r[3] - r[1]) * P.h; return Math.max(9, Math.min(multi ? 22 : 30, h * (multi ? 0.3 : 0.56))); }

  function buildStage() {
    stage.innerHTML = ""; V.pages = []; V.hit = []; V.els = new Map();
    let y = 24;
    for (const pg of VIEW.pages) {
      const h = BASE * pg.h / pg.w;
      const d = document.createElement("div"); d.className = "vpage"; d.style.top = y + "px"; d.style.height = h + "px";
      const img = document.createElement("img"); img.alt = (pg.page + 1) + "쪽 양식"; img.draggable = false; img.decoding = "async";
      img.addEventListener("error", pageFail, { once: true });
      img.src = "/api/forms/" + F.id + "/pages/" + pg.page + "?" + KEYQ;
      d.appendChild(img);
      if (VIEW.pages.length > 1) { const t = document.createElement("span"); t.className = "vpno"; t.textContent = (pg.page + 1) + "쪽"; d.appendChild(t); }
      stage.appendChild(d);
      V.pages.push({ page: pg.page, top: y, h, el: d });
      y += h + GAP;
    }
    V.H = y - GAP + 24;
    stage.style.width = BASE + "px"; stage.style.height = V.H + "px";
    for (const f of NAV) {
      const it = itemOf(f); if (!it) continue;
      const P = pageOf(it); if (!P) continue;
      const E = { box: null, cells: [], marks: [], more: null };
      const box = document.createElement("div"); box.dataset.k = f.key;
      if (f.type === "table" && it.cells) {
        box.className = "vb vtable"; place(box, it.r); P.el.appendChild(box);
        it.cells.rows.forEach((ry, ri) => {
          const rowEls = [];
          it.cells.cols.forEach((cx, ci) => {
            const r = [cx[0], ry[0], cx[1], ry[1]];
            const el = document.createElement("div"); el.className = "vb vcell"; el.dataset.k = f.key; el.dataset.row = ri; el.dataset.col = ci;
            place(el, r); el.style.fontSize = fontFor(P, r) + "px";
            P.el.appendChild(el); rowEls.push(el);
            V.hit.push(Object.assign({ key: f.key, row: ri, col: ci }, rectPx(P, r)));
          });
          E.cells.push(rowEls);
        });
        const more = document.createElement("span"); more.className = "vmore"; more.hidden = true; box.appendChild(more); E.more = more;
        V.hit.push(Object.assign({ key: f.key, row: 0, col: 0, table: true }, rectPx(P, it.r)));
      } else {
        const multi = (f.type === "text" && ((it.r[3] - it.r[1]) * P.h > 62 || f.multiline)) || f.type === "table";
        box.className = "vb t-" + f.type + (multi ? " multi" : "") + (it.marks ? " mk" : "");
        place(box, it.r); box.style.fontSize = fontFor(P, it.r, multi) + "px"; P.el.appendChild(box);
        if (f.type === "check" && it.sq) {                // 칸 안에 인쇄된 네모(□) 자리에 √
          const me = document.createElement("div"); me.className = "vmk"; place(me, it.sq); me.textContent = "√";
          me.style.fontSize = Math.max(14, (it.sq[3] - it.sq[1]) * P.h * 1.25) + "px";
          P.el.appendChild(me); E.sq = me; box.classList.add("mk");
        }
        for (const m of it.marks || []) {
          const me = document.createElement("div"); me.className = "vmk" + (m.circle ? " circle" : ""); me.dataset.label = m.label;
          const r = m.circle ? [m.r[0] - 0.006, m.r[1] - 0.004, m.r[2] + 0.006, m.r[3] + 0.004] : m.r;
          place(me, r); if (!m.circle) me.textContent = "√";
          me.style.fontSize = Math.max(14, (m.r[3] - m.r[1]) * P.h * 1.25) + "px";
          P.el.appendChild(me); E.marks.push(me);
        }
        V.hit.push(Object.assign({ key: f.key, row: 0, col: 0 }, rectPx(P, it.r)));
      }
      E.box = box;
      V.els.set(f.key, E);
    }
    V.built = true;
  }
  function pageFail() {
    if (!viewOk) return;
    viewOk = false;
    setMode("list", false);                           // 이번만 목록으로(고른 화면은 기억하지 않는다 — 다음에 그림을 받으면 다시 조사표 화면)
    status("조사표 그림을 불러오지 못해 목록 입력으로 바꿨습니다(인터넷 연결을 확인하세요).", "warn");
  }
  function drawField(f) {
    const E = V.els.get(f.key); if (!E) return;
    const on = shown(f);
    if (f.type === "table" && E.cells.length) {
      const rows = tableArr(f), cols = colsOf(f);
      E.cells.forEach((rowEls, ri) => rowEls.forEach((el, ci) => { const t = rows[ri] ? cellStr(rows[ri][cols[ci]]) : ""; el.textContent = t; el.classList.toggle("has", !!t); el.classList.toggle("off", !on); }));
      const extra = rows.filter((r, i) => i >= E.cells.length && rowAny(f, r)).length;
      E.more.textContent = extra ? "+" + extra + "줄" : ""; E.more.hidden = !extra;
    } else if (f.type === "choice" && E.marks.length) {
      const v = valOf(f), sel = Array.isArray(v) ? v : (v ? [v] : []);
      E.marks.forEach((me) => me.classList.toggle("on", sel.includes(me.dataset.label)));
      E.box.textContent = sel.filter((x) => !E.marks.some((me) => me.dataset.label === x)).join(", ");
    } else if (f.type === "image") {
      E.box.textContent = "";
      if (S.photos[f.key]) { const im = document.createElement("img"); im.alt = ""; im.src = S.photos[f.key]; E.box.appendChild(im); }
    } else if (f.type === "check") {
      if (E.sq) { E.sq.classList.toggle("on", valOf(f)); E.box.textContent = ""; }
      else E.box.textContent = valOf(f) ? "√" : "";
    } else if (f.type === "table") {                  // 칸 선을 못 찾은 표 — 쓴 줄을 칸 안에 요약
      E.box.classList.add("multi");
      E.box.textContent = valOf(f).map((r) => colsOf(f).map((c) => cellStr(r[c])).filter(Boolean).join(" ")).join("\n");
    }
    else if (f.type === "choice") { const v = valOf(f); E.box.textContent = Array.isArray(v) ? v.join(", ") : v; }
    else E.box.textContent = f.type === "number" ? cellStr(S.v[f.key]) : valOf(f);
    if (E.more) E.box.appendChild(E.more);
    E.box.classList.toggle("has", filled(f));
    E.box.classList.toggle("off", !on);
    E.box.classList.toggle("need", !!f.required && f.type !== "check" && on && !filled(f));
    if (filled(f) || !on) { E.box.classList.remove("miss"); E.cells.forEach((r) => r.forEach((el) => el.classList.remove("miss"))); }
  }
  function drawAll() { if (!V.built) return; for (const f of NAV) drawField(f); markCur(); progress(); }
  function progress() {
    const live = NAV.filter(shown);
    const done = live.filter(filled).length, need = live.filter((f) => f.required && f.type !== "check" && !filled(f)).length;
    $("vProg").innerHTML = done + "/" + live.length + (need ? " · <b>필수 " + need + "</b>" : "");
  }
  function markCur() {
    stage.querySelectorAll(".vb.cur").forEach((el) => el.classList.remove("cur"));
    const f = NAV[cur.i]; if (!f) return;
    const E = V.els.get(f.key); if (!E) return;
    if (f.type === "table" && E.cells.length) {
      E.box.classList.add("cur");
      const row = E.cells[cur.row]; if (row && row[cur.col]) row[cur.col].classList.add("cur");
    } else E.box.classList.add("cur");
  }

  // ---- 확대·이동(두 손가락 벌리기 · 끌기 · 두 번 누르기 · 휠)
  function vsize() { const r = view.getBoundingClientRect(); return { w: r.width, h: r.height, left: r.left, top: r.top }; }
  function fitS() { return Math.max(0.05, (vsize().w - 16) / BASE); }
  function minS() { return fitS() * 0.5; }
  function maxS() { return Math.max(fitS() * 5, 2.4); }
  function clampS(s) { return Math.min(maxS(), Math.max(minS(), s)); }
  function clampT() {
    const { w, h } = vsize(), cw = BASE * V.s, ch = V.H * V.s, m = 10;
    V.tx = cw <= w ? (w - cw) / 2 : Math.min(m, Math.max(w - cw - m, V.tx));
    V.ty = Math.min(m, Math.max(h - ch - m, V.ty));     // 쪽이 화면보다 작으면 위에 붙인다
  }
  function apply(anim) {
    stage.classList.toggle("anim", !!anim);
    stage.style.transform = "translate(" + V.tx.toFixed(1) + "px," + V.ty.toFixed(1) + "px) scale(" + V.s.toFixed(4) + ")";
  }
  function zoomAt(ns, px, py, anim) {
    ns = clampS(ns);
    const cx = (px - V.tx) / V.s, cy = (py - V.ty) / V.s;
    V.s = ns; V.tx = px - cx * ns; V.ty = py - cy * ns;
    clampT(); apply(anim);
  }
  function fitWidth(anim) { const { w } = vsize(); const s = fitS(); zoomAt(s, w / 2, 0, anim); }
  function curRect() {
    const f = NAV[cur.i]; const it = f && itemOf(f); if (!it) return null;
    const P = pageOf(it); if (!P) return null;
    let r = it.r;
    if (f.type === "table" && it.cells && cur.row < it.cells.rows.length) { const ry = it.cells.rows[cur.row], cx = it.cells.cols[cur.col] || it.cells.cols[0]; r = [cx[0], ry[0], cx[1], ry[1]]; }
    return rectPx(P, r);
  }
  function ensureVisible(anim, noZoom) {
    const R = curRect(); if (!R) return;
    const { w, h } = vsize(), m = 26;
    if (!noZoom && (R.y1 - R.y0) * V.s < 9) {          // ‹ › 로 옮길 때 칸이 아주 작게 보이면(9px 미만) 칸 높이 16px 정도로 조금 키운다 — 확대는 손가락으로
      V.s = clampS(16 / (R.y1 - R.y0));
      V.tx = w / 2 - ((R.x0 + R.x1) / 2) * V.s; V.ty = h / 2 - ((R.y0 + R.y1) / 2) * V.s;
    } else {
      const x0 = R.x0 * V.s + V.tx, x1 = R.x1 * V.s + V.tx, y0 = R.y0 * V.s + V.ty, y1 = R.y1 * V.s + V.ty;
      if (x0 < m || x1 > w - m) V.tx += w / 2 - (x0 + x1) / 2;
      if (y0 < m || y1 > h - m) V.ty += h / 2 - (y0 + y1) / 2;
    }
    clampT(); apply(anim);
  }
  const ptrs = new Map(); let g = null, lastTap = null;
  function dist(a, b) { return Math.hypot(a.x - b.x, a.y - b.y); }
  function hideHelp() { const hp = $("vHelp"); if (hp) hp.hidden = true; }
  view.addEventListener("pointerdown", (e) => {
    if (e.target.closest(".vzoom, .vdrawer, .vtoast")) return;
    if (e.pointerType === "mouse" && e.button !== 0) return;
    e.preventDefault();                               // 뒤따르는 mousedown 이 입력 칸의 초점을 뺏지 않게(칸을 누르면 자판이 열린 채로)
    try { view.setPointerCapture(e.pointerId); } catch (x) {}
    ptrs.set(e.pointerId, { x: e.clientX, y: e.clientY });
    stage.classList.remove("anim"); stage.classList.add("moving");
    if (ptrs.size === 1) g = { mode: "pan", x: e.clientX, y: e.clientY, tx: V.tx, ty: V.ty, moved: false };
    else if (ptrs.size === 2) {
      const [a, b] = [...ptrs.values()], vs = vsize();
      g = { mode: "pinch", d: Math.max(10, dist(a, b)), mx: (a.x + b.x) / 2 - vs.left, my: (a.y + b.y) / 2 - vs.top, s: V.s, tx: V.tx, ty: V.ty, moved: true };
      hideHelp();
    }
  });
  view.addEventListener("pointermove", (e) => {
    if (!ptrs.has(e.pointerId)) return;
    ptrs.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (!g) return;
    if (g.mode === "pan" && ptrs.size === 1) {
      const dx = e.clientX - g.x, dy = e.clientY - g.y;
      if (!g.moved && Math.hypot(dx, dy) > 8) { g.moved = true; view.classList.add("drag"); hideHelp(); }
      if (g.moved) { V.tx = g.tx + dx; V.ty = g.ty + dy; clampT(); apply(); }
    } else if (g.mode === "pinch" && ptrs.size >= 2) {
      const [a, b] = [...ptrs.values()], vs = vsize();
      const ns = clampS(g.s * dist(a, b) / g.d);
      const cx = (g.mx - g.tx) / g.s, cy = (g.my - g.ty) / g.s;
      const mx = (a.x + b.x) / 2 - vs.left, my = (a.y + b.y) / 2 - vs.top;
      V.s = ns; V.tx = mx - cx * ns; V.ty = my - cy * ns; clampT(); apply();
    }
  });
  function pointerUp(e) {
    if (!ptrs.has(e.pointerId)) return;
    ptrs.delete(e.pointerId);
    if (g && g.mode === "pan" && !g.moved && ptrs.size === 0 && e.type === "pointerup") tap(e.clientX, e.clientY);
    if (ptrs.size === 1) { const p = [...ptrs.values()][0]; g = { mode: "pan", x: p.x, y: p.y, tx: V.tx, ty: V.ty, moved: true }; }   // 벌리기 뒤 한 손가락은 이동만
    else if (ptrs.size === 0) { g = null; view.classList.remove("drag"); stage.classList.remove("moving"); }
  }
  view.addEventListener("pointerup", pointerUp);
  view.addEventListener("pointercancel", pointerUp);
  view.addEventListener("wheel", (e) => {
    if (e.target.closest(".vdrawer")) return;
    e.preventDefault();
    const k = e.deltaMode === 1 ? 16 : (e.deltaMode === 2 ? vsize().h : 1), vs = vsize();
    if (e.ctrlKey || e.metaKey) zoomAt(V.s * Math.exp(-e.deltaY * k * 0.0022), e.clientX - vs.left, e.clientY - vs.top);
    else { V.tx -= e.deltaX * k; V.ty -= e.deltaY * k; clampT(); apply(); }
    hideHelp();
  }, { passive: false });
  ["gesturestart", "gesturechange"].forEach((t) => view.addEventListener(t, (e) => e.preventDefault()));   // 사파리: 화면 전체 확대 막기(양식만 확대)
  function tap(x, y) {
    const vs = vsize(), px = x - vs.left, py = y - vs.top, now = Date.now();
    if (lastTap && now - lastTap.t < 330 && Math.hypot(px - lastTap.x, py - lastTap.y) < 30) {   // 두 번 누르기 — 확대 ↔ 폭 맞춤
      lastTap = null;
      if (V.s < fitS() * 1.7) zoomAt(fitS() * 2.6, px, py, true); else fitWidth(true);
      return;
    }
    lastTap = { t: now, x: px, y: py };
    // 지금 화면에 그려진 자리로 계산(이동 애니메이션 중에 눌러도 손가락 아래 칸이 골라지게)
    const sr = stage.getBoundingClientRect(), s = sr.width / BASE || V.s;
    pick((x - sr.left) / s, (y - sr.top) / s);
  }
  function pick(cx, cy) {                             // 누른 자리의 칸(표는 칸 하나) — 가장 작은 칸, 없으면 가까운 칸
    let best = null;
    for (const h of V.hit) if (cx >= h.x0 && cx <= h.x1 && cy >= h.y0 && cy <= h.y1) { const a = (h.x1 - h.x0) * (h.y1 - h.y0); if (!best || a < best.a) best = { h, a }; }
    if (!best) {
      const tol = 16 / V.s;
      for (const h of V.hit) { const d = Math.hypot(Math.max(h.x0 - cx, 0, cx - h.x1), Math.max(h.y0 - cy, 0, cy - h.y1)); if (d <= tol && (!best || d < best.d)) best = { h, d }; }
    }
    if (!best) return;
    const i = NAV.findIndex((f) => f.key === best.h.key); if (i < 0) return;
    const f = NAV[i];
    if (!shown(f)) { const b = byKey.get(f.show_if.field); toast("'" + ((b && b.label) || f.show_if.field) + "'에서 '" + f.show_if.value + "'를 고르면 쓰는 칸입니다.", "warn"); return; }
    if (f.type === "check" && i === cur.i) { S.v[f.key] = !valOf(f); changed(f); showPanel(); return; }   // 체크 칸은 한 번 더 누르면 바로 √
    go(i, best.h.row || 0, best.h.col || 0, { focus: true, pan: false });
  }
  $("vZin").addEventListener("click", () => { const { w, h } = vsize(); zoomAt(V.s * 1.5, w / 2, h / 2, true); hideHelp(); });
  $("vZout").addEventListener("click", () => { const { w, h } = vsize(); zoomAt(V.s / 1.5, w / 2, h / 2, true); hideHelp(); });
  $("vFit").addEventListener("click", () => { fitWidth(true); hideHelp(); });

  // ---- 이전 · 다음
  function visible(i, dir) { while (i >= 0 && i < NAV.length && !shown(NAV[i])) i += dir; return i; }
  function paperRows(f) { const it = itemOf(f); return it && it.cells ? it.cells.rows.length : 1; }
  function go(i, row, col, o) {
    o = o || {};
    cur = { i, row: row || 0, col: col || 0 };
    markCur(); showPanel(o.focus);
    if (o.pan !== false) ensureVisible(true);
  }
  function enter(j, dir, focus) {
    const f = NAV[j];
    if (f.type === "table" && dir < 0) {
      const rows = tableArr(f); let last = 0;
      rows.forEach((r, i) => { if (rowAny(f, r)) last = i; });
      return go(j, last, colsOf(f).length - 1, { focus });
    }
    go(j, 0, 0, { focus });
  }
  function next(focus) {
    const f = NAV[cur.i]; if (!f) return;
    if (f.type === "table") {
      const nc = colsOf(f).length;
      if (cur.col + 1 < nc) return go(cur.i, cur.row, cur.col + 1, { focus });
      if (rowAny(f, tableArr(f)[cur.row]) && cur.row + 1 < 200) return go(cur.i, cur.row + 1, 0, { focus });   // 이 줄을 썼으면 다음 줄, 빈 줄이면 표를 끝낸다
    }
    const j = visible(cur.i + 1, 1);
    if (j >= NAV.length) { toast("마지막 항목입니다 — 다 썼으면 '기록 보내기'를 누르세요.", "ok"); return; }
    enter(j, 1, focus);
  }
  function prev(focus) {
    const f = NAV[cur.i]; if (!f) return;
    if (f.type === "table" && (cur.col > 0 || cur.row > 0)) {
      if (cur.col > 0) return go(cur.i, cur.row, cur.col - 1, { focus });
      return go(cur.i, cur.row - 1, colsOf(f).length - 1, { focus });
    }
    const j = visible(cur.i - 1, -1);
    if (j < 0) { toast("첫 항목입니다.", "ok"); return; }
    enter(j, -1, focus);
  }
  function typing() { const a = document.activeElement; return !!a && ["vText", "vNum", "vArea"].includes(a.id); }
  function navBtn(el, fn) {                           // 누르는 동안 입력 칸의 초점을 뺏지 않는다(자판이 닫혔다 열리지 않게)
    el.addEventListener("touchstart", (e) => { e.preventDefault(); fn(typing()); }, { passive: false });
    el.addEventListener("mousedown", (e) => e.preventDefault());
    el.addEventListener("click", () => fn(!isTouch));
  }
  navBtn($("vNext"), next);
  navBtn($("vPrev"), prev);

  // ---- 아래 입력 창
  const ROWS = ["vRowText", "vRowNum", "vArea", "vRowDate", "vRowTime", "vRowDt"];
  let ctlEl = null;                                   // 지금 항목에 묶인 입력 칸 — 다른 칸의 늦은 change(초점이 빠질 때)가 지금 항목에 쓰이지 않게
  function show(id) { ROWS.forEach((r) => { $(r).hidden = r !== id; }); }
  function curVal() {
    const f = NAV[cur.i];
    if (f.type === "table") { const r = tableArr(f)[cur.row]; return r ? cellStr(r[colsOf(f)[cur.col]]) : ""; }
    const v = S.v[f.key]; return v == null ? "" : String(v);
  }
  function setCur(val) {
    const f = NAV[cur.i]; if (!f) return;
    if (f.type === "table") { const rows = tableArr(f); while (rows.length <= cur.row) rows.push({}); if (!rows[cur.row]) rows[cur.row] = {}; rows[cur.row][colsOf(f)[cur.col]] = val; }
    else S.v[f.key] = val;
    changed(f);
  }
  function changed(f) {
    saveDraft();
    drawField(f);
    for (const d of NAV) if (d.show_if && d.show_if.field === f.key) drawField(d);   // 조건 항목 보이기·숨기기
    progress();
  }
  function showPanel(focus) {
    const f = NAV[cur.i]; if (!f) return;
    const live = NAV.filter(shown), pos = live.indexOf(f) + 1;
    $("vName").textContent = f.type === "table" ? (f.label || f.key) + " · " + (cur.row + 1) + "줄 · " + colsOf(f)[cur.col] : (f.label || f.key);
    $("vPos").textContent = pos + "/" + live.length;
    $("vReq").hidden = !f.required || f.type === "check";
    $("vHint").textContent = f.hint || (f.type === "choice" && f.multiple ? "여러 개 고를 수 있습니다" : (f.type === "table" ? "빈 줄에서 › 를 누르면 표 다음 항목으로" : ""));
    const dyn = $("vDyn"); dyn.innerHTML = ""; show(null);
    let el = null;
    ctlEl = null;
    if (f.type === "table") {
      const num = (f.col_types || {})[colsOf(f)[cur.col]] === "number";
      show(num ? "vRowNum" : "vRowText"); el = $(num ? "vNum" : "vText"); el.value = curVal(); el.placeholder = ""; $(num ? "vUnitN" : "vUnitT").textContent = "";
      const tools = document.createElement("div"); tools.className = "vtbl-tools";
      tools.innerHTML = '<button type="button" class="vmini" data-a="clr">이 줄 지우기</button><button type="button" class="vmini" data-a="out">⤵ 표 다음 항목</button>'
        + (cur.row + 1 >= paperRows(f) ? '<span class="vhint">종이 칸보다 많은 줄은 조사표 PDF 의 표 아래에 작게 적힙니다</span>' : "");
      tools.addEventListener("click", (e) => {
        const a = e.target.dataset && e.target.dataset.a;
        if (a === "clr") { const rows = tableArr(f); if (rows[cur.row]) rows[cur.row] = {}; changed(f); showPanel(); }
        if (a === "out") { const j = visible(cur.i + 1, 1); if (j < NAV.length) enter(j, 1, false); }
      });
      dyn.appendChild(tools);
    } else if (f.type === "number") { show("vRowNum"); el = $("vNum"); el.value = curVal(); $("vUnitN").textContent = f.unit || ""; el.placeholder = f.hint || ""; }
    else if (f.type === "date") { show("vRowDate"); ctlEl = $("vDate"); ctlEl.value = curVal(); }
    else if (f.type === "time") { show("vRowTime"); ctlEl = $("vTime"); ctlEl.value = curVal(); }
    else if (f.type === "datetime") { show("vRowDt"); ctlEl = $("vDt"); ctlEl.value = curVal().replace(" ", "T"); }
    else if (f.type === "check") {
      const b = document.createElement("button"); b.type = "button"; const on = valOf(f);
      b.className = "vbig" + (on ? " on" : ""); b.textContent = (on ? "☑ " : "☐ ") + (f.label || f.key);
      b.addEventListener("click", () => { S.v[f.key] = !valOf(f); changed(f); showPanel(); });
      dyn.appendChild(b);
    } else if (f.type === "choice") {
      const box = document.createElement("div"); box.className = "vchips";
      const sel = Array.isArray(S.v[f.key]) ? S.v[f.key] : (S.v[f.key] ? [S.v[f.key]] : []);
      const opts = (f.options || []).slice(); if (hasOther(f)) opts.push(OTHER);
      for (const o of opts) {
        const b = document.createElement("button"); b.type = "button";
        const on = o === OTHER ? S.ot[f.key] !== undefined : sel.includes(o);
        b.className = "vchip" + (on ? " on" : ""); b.textContent = o === OTHER ? f.other : o;
        b.addEventListener("click", () => {
          let s = Array.isArray(S.v[f.key]) ? S.v[f.key].slice() : [];
          if (o === OTHER) {
            if (S.ot[f.key] !== undefined) delete S.ot[f.key]; else { S.ot[f.key] = ""; if (!f.multiple) s = []; }
          } else if (f.multiple) s = s.includes(o) ? s.filter((x) => x !== o) : s.concat([o]);
          else { s = s.includes(o) ? [] : [o]; delete S.ot[f.key]; }
          S.v[f.key] = s; changed(f); showPanel(o === OTHER && S.ot[f.key] !== undefined);
        });
        box.appendChild(b);
      }
      dyn.appendChild(box);
      if (S.ot[f.key] !== undefined) { show("vRowText"); el = $("vText"); el.value = S.ot[f.key]; el.placeholder = "직접 적기"; $("vUnitT").textContent = ""; }
    } else if (f.type === "image") {
      const w = document.createElement("div"); w.className = "vphoto";
      w.innerHTML = (S.photos[f.key] ? '<img alt="">' : "") + '<label class="btn ghost small">📷 ' + (S.photos[f.key] ? "다시 찍기/고르기" : "사진 찍기/고르기") + '<input type="file" accept="image/*" capture="environment" hidden></label>'
        + (S.photos[f.key] ? '<button type="button" class="vmini" data-a="del">지우기</button>' : "");
      if (S.photos[f.key]) w.querySelector("img").src = S.photos[f.key];
      w.querySelector("input").addEventListener("change", (e) => takePhoto(f.key, e.target));
      const del = w.querySelector('[data-a="del"]'); if (del) del.addEventListener("click", () => { delete S.photos[f.key]; changed(f); showPanel(); });
      dyn.appendChild(w);
    } else {
      const multi = !!f.multiline;
      if (multi) { show("vArea"); el = $("vArea"); } else { show("vRowText"); el = $("vText"); $("vUnitT").textContent = f.unit || ""; }
      el.value = curVal(); el.placeholder = f.hint || "";
    }
    if (el) ctlEl = el;
    const a = document.activeElement;                 // 숨겨진 입력 칸에 초점이 남아 있으면 뺀다(보이지 않는 칸에 글이 써지지 않게)
    if (a && a !== ctlEl && a.closest && a.closest("#vCtl") && !a.offsetParent) a.blur();
    if (focus && el) { el.focus({ preventScroll: true }); try { el.select(); } catch (x) {} }
  }
  function onCtl(e) {
    const f = NAV[cur.i]; if (!f || e.target !== ctlEl) return;
    if (f.type === "choice") { if (e.target.id === "vText") { S.ot[f.key] = e.target.value; changed(f); } return; }
    let v = e.target.value;
    if (e.target.id === "vDt") v = v.replace("T", " ");
    setCur(v);
  }
  ["vText", "vNum", "vArea", "vDate", "vTime", "vDt"].forEach((id) => { $(id).addEventListener("input", onCtl); $(id).addEventListener("change", onCtl); });
  ["vText", "vNum", "vDate", "vTime", "vDt"].forEach((id) => $(id).addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); next(true); }
  }));
  ["vText", "vNum", "vArea", "vDate", "vTime", "vDt"].forEach((id) => $(id).addEventListener("keydown", (e) => {
    if (e.key === "Tab") { e.preventDefault(); (e.shiftKey ? prev : next)(true); }
  }));
  $("vToday").addEventListener("click", () => { $("vDate").value = today(); setCur(today()); });
  $("vNowT").addEventListener("click", () => { $("vTime").value = nowHM(); setCur(nowHM()); });
  $("vNowDt").addEventListener("click", () => { const v = today() + "T" + nowHM(); $("vDt").value = v; setCur(v.replace("T", " ")); });
  document.addEventListener("keydown", (e) => {        // 키보드(데스크톱): 입력 칸 밖에서 ← → 로 이동, + − 확대
    if (mode !== "view" || e.target.closest("input, textarea, select, button")) return;
    if (e.key === "ArrowRight") { e.preventDefault(); next(true); }
    else if (e.key === "ArrowLeft") { e.preventDefault(); prev(true); }
    else if (e.key === "+" || e.key === "=") { const { w, h } = vsize(); zoomAt(V.s * 1.25, w / 2, h / 2, true); }
    else if (e.key === "-") { const { w, h } = vsize(); zoomAt(V.s / 1.25, w / 2, h / 2, true); }
  });

  // ---- 알림 · 보낸 기록 · 위치
  let toastT = null;
  function toast(msg, kind, ms) {
    const t = $("vToast"); clearTimeout(toastT);
    if (!msg) { t.hidden = true; return; }
    t.hidden = false; t.className = "vtoast " + (kind || "ok"); t.textContent = msg;
    toastT = setTimeout(() => { t.hidden = true; }, ms || (kind === "err" ? 6000 : 3500));
  }
  $("vHistBtn").addEventListener("click", () => { hist(); $("vDrawer").hidden = false; });
  $("vDrClose").addEventListener("click", () => { $("vDrawer").hidden = true; });
  $("vDrawer").addEventListener("click", (e) => { if (e.target.id === "vDrawer") $("vDrawer").hidden = true; });
  $("vListBtn").addEventListener("click", () => setMode("list"));
  if (def.gps) { $("vGps").hidden = false; $("vGps").addEventListener("click", getGps); }

  // 휴대전화 자판이 열려도 입력 창이 자판 위에 보이게(보이는 화면 높이에 맞춘다)
  let maxH = 0, lastW = 0;
  function fitVV() {
    if (mode !== "view") return;
    const vv = window.visualViewport, h = vv ? vv.height : window.innerHeight;
    if (Math.abs(window.innerWidth - lastW) > 60) { maxH = 0; lastW = window.innerWidth; }
    maxH = Math.max(maxH, h);
    const app = $("vapp"); app.style.height = h + "px"; app.style.top = (vv ? vv.offsetTop : 0) + "px";
    document.body.classList.toggle("kbd", h < maxH * 0.78);
  }
  if (window.visualViewport) { window.visualViewport.addEventListener("resize", fitVV); window.visualViewport.addEventListener("scroll", fitVV); }
  window.addEventListener("resize", fitVV);
  let lastVW = 0, lastVH = 0;
  if (window.ResizeObserver) new ResizeObserver(() => {
    if (mode !== "view" || !V.built) return;
    const { w, h } = vsize();
    if (!lastVW) { lastVW = w; lastVH = h; return; }   // 처음에는 쪽 전체가 보이는 그대로
    if (Math.abs(w - lastVW) > 2) { const s0 = V.s; V.s = clampS(V.s * w / lastVW); V.tx *= V.s / s0; }   // 화면 폭이 바뀌면(회전) 같은 비율로
    const shrank = h < lastVH - 2;
    lastVW = w; lastVH = h; clampT(); apply();
    if (shrank) ensureVisible(false, true);           // 자판이 열리거나 입력 창이 커지면 지금 칸이 가려지지 않게(확대는 그대로)
  }).observe(view);

  // ==================================================================== 화면 바꾸기
  function setMode(m, persist) {
    if (m === "view" && !viewOk) m = "list";
    mode = m;
    if (persist !== false) { try { localStorage.setItem(MKEY, m); } catch (e) {} }
    document.body.classList.toggle("vmode", m === "view");
    $("vapp").hidden = m !== "view";
    if (m === "view") {
      $("vTitle").textContent = def.title || "";
      if (!V.built) {
        buildStage();
        cur = { i: Math.max(0, visible(0, 1)), row: 0, col: 0 };
        fitVV(); V.s = fitS(); V.tx = 8; V.ty = 0; clampT(); apply();
        setTimeout(hideHelp, 7000);
      }
      fitVV(); drawAll(); showPanel(false);
    } else {
      document.body.classList.remove("kbd");
      renderList();
    }
  }

  // ==================================================================== 사진 · 위치 · 보내기 · 대기열
  async function takePhoto(key, inp) {
    const file = inp.files && inp.files[0]; if (!file) return;
    try {
      S.photos[key] = await shrink(file, 1280, 0.8);
      const f = byKey.get(key);
      if (mode === "view") { changed(f); showPanel(); }
      else { const im = q('img[data-prev="' + CSS.escape(key) + '"]'); if (im) im.src = S.photos[key]; const box = qk("data-f", key); if (box) box.classList.remove("missing"); }
    } catch (e) { status("사진을 읽지 못했습니다: " + e.message, "err"); }
  }
  function shrink(file, max, qq) {
    return new Promise((res, rej) => {
      const url = URL.createObjectURL(file); const im = new Image();
      im.onload = () => {
        const s = Math.min(1, max / Math.max(im.width, im.height));
        const c = document.createElement("canvas"); c.width = Math.round(im.width * s); c.height = Math.round(im.height * s);
        c.getContext("2d").drawImage(im, 0, 0, c.width, c.height);
        URL.revokeObjectURL(url); res(c.toDataURL("image/jpeg", qq));
      };
      im.onerror = () => rej(new Error("이미지 형식")); im.src = url;
    });
  }
  function gpsSay(t, kind) { const o = $("gpsOut"); if (o) o.textContent = t; if (mode === "view") toast(t, kind || "ok"); }
  function getGps() {
    if (!navigator.geolocation) { gpsSay("이 기기에서 위치를 쓸 수 없습니다", "err"); return; }
    gpsSay("위치 찾는 중…", "warn");
    navigator.geolocation.getCurrentPosition((p) => {
      gps = { lat: +p.coords.latitude.toFixed(6), lon: +p.coords.longitude.toFixed(6), acc: Math.round(p.coords.accuracy || 0) };
      gpsSay("📍 " + gps.lat + ", " + gps.lon + " (±" + gps.acc + "m)", "ok");
      $("vGps").textContent = "📍 위치 ✓";
    }, (e) => gpsSay("위치를 얻지 못했습니다(" + e.message + ")", "err"), { enableHighAccuracy: true, timeout: 15000 });
  }
  function loadQ() { try { return JSON.parse(localStorage.getItem(QKEY) || "[]"); } catch (e) { return []; } }
  function saveQ(qq) { try { localStorage.setItem(QKEY, JSON.stringify(qq)); } catch (e) { status("기기 저장 공간이 부족해 대기열에 넣지 못했습니다.", "err"); } }
  function hist(item) {
    let h = []; try { h = JSON.parse(localStorage.getItem(HKEY) || "[]"); } catch (e) {}
    if (item) { h.unshift(item); h = h.slice(0, 30); try { localStorage.setItem(HKEY, JSON.stringify(h)); } catch (e) {} }
    const qq = loadQ();
    const html = (qq.map((e) => '<li><span>⏳ ' + esc(ftime(e.created)) + " · 전송 대기</span><span>" + esc(e.summary || "") + "</span></li>").join("")
      + h.map((x) => '<li><span>✅ ' + esc(x.t) + "</span><span>" + esc(x.s) + "</span></li>").join("")) || "<li>아직 없음</li>";
    $("hist").innerHTML = html; $("vHist").innerHTML = html;
    $("vHistBtn").textContent = "보낸 기록" + (h.length + qq.length ? " " + (h.length + qq.length) : "") + (qq.length ? " ⏳" : "");
  }
  function summary(values) {
    const first = NAV.find((f) => f.type === "text" && values[f.key]);
    return first ? String(values[first.key]).slice(0, 20) : "";
  }
  async function post(entry) {
    const r = await fetch(API, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(entry) });
    let d = {}; try { d = await r.json(); } catch (e) {}
    if ([400, 403, 404, 409, 413].includes(r.status)) throw Object.assign(new Error(d.error || ("오류 " + r.status)), { fatal: true });
    if (!r.ok) throw new Error(d.error || ("오류 " + r.status));
    return d;
  }
  function dropQ(id) { saveQ(loadQ().filter((x) => x.id !== id)); }   // 보낸 기록만 빼기(그사이 대기열에 들어온 새 기록은 그대로)
  let flushing = false;
  async function flush() {
    if (flushing || !loadQ().length) return;
    flushing = true;
    try {
      status("대기 중인 기록 " + loadQ().length + "건을 보내는 중…", "warn");
      for (let q = loadQ(); q.length; q = loadQ()) {
        const e = q[0];
        try { await post(e); dropQ(e.id); hist({ t: ftime(e.created), s: e.summary || "" }); }
        catch (err) {
          if (err.fatal) { dropQ(e.id); status("보낼 수 없는 기록을 버렸습니다: " + err.message, "err"); continue; }
          status("인터넷이 연결되면 자동으로 보냅니다 (대기 " + loadQ().length + "건)", "warn"); hist(); return;
        }
      }
      status("대기 중이던 기록을 모두 보냈습니다.", "ok"); hist();
    } finally { flushing = false; }
  }
  function validate() {
    const miss = NAV.filter((f) => f.required && f.type !== "check" && shown(f) && !filled(f));
    if (mode === "view") {
      stage.querySelectorAll(".vb.miss").forEach((el) => el.classList.remove("miss"));
      for (const f of miss) { const E = V.els.get(f.key); if (E) { E.box.classList.add("miss"); E.cells.forEach((r) => r.forEach((el) => el.classList.add("miss"))); } }
      if (miss.length) enter(NAV.indexOf(miss[0]), 1, false);
    } else {
      form.querySelectorAll(".f.missing").forEach((el) => el.classList.remove("missing"));
      let first = null;
      for (const f of miss) { const el = qk("data-f", f.key); if (el) { el.classList.add("missing"); if (!first) first = el; } }
      if (first) first.scrollIntoView({ behavior: "smooth", block: "center" });
    }
    return miss;
  }
  let sending = false;
  async function send() {
    if (sending) return;
    if (F.closed) { status("입력이 닫힌 양식입니다. 담당자에게 문의하세요.", "err"); return; }
    const miss = validate();
    if (miss.length) { status("필수 항목 " + miss.length + "개를 채워 주세요 — " + miss.slice(0, 3).map((f) => f.label || f.key).join(", ") + (miss.length > 3 ? " …" : ""), "err"); return; }
    const values = collect();
    const any = Object.values(values).some((v) => v === true || typeof v === "number" || (typeof v === "string" && v) || (Array.isArray(v) && v.length));
    const photos = {};
    for (const [k, v] of Object.entries(S.photos)) { const f = byKey.get(k); if (!f || shown(f)) photos[k] = v; }   // 숨은 조건 항목의 사진은 빼고
    if (!any && !Object.keys(photos).length) { status("입력한 내용이 없습니다.", "warn"); return; }
    const entry = { id: rid(16), client_id: clientId, created: new Date().toISOString(), values, photos, meta: gps ? { gps } : {}, summary: summary(values) };
    sending = true; $("sendBtn").disabled = true; $("vSend").disabled = true;
    try {
      await post(entry);
      hist({ t: ftime(entry.created), s: entry.summary });
      reset();
      status("보냈습니다. 다음 기록을 쓰세요.", "ok");
    } catch (err) {
      if (err.fatal) status(err.message, "err");
      else { const qq = loadQ(); qq.push(entry); saveQ(qq); reset(); hist(); status("인터넷이 없어 이 기기에 저장했습니다 — 연결되면 자동으로 보냅니다 (대기 " + qq.length + "건)", "warn"); }
    } finally { sending = false; $("sendBtn").disabled = !!F.closed; $("vSend").disabled = !!F.closed; }
  }
  function reset() {
    S.v = {}; S.ot = {}; S.photos = {}; gps = null; clearDraft();
    if (def.gps) $("vGps").textContent = "📍 위치";
    if (mode === "view") { drawAll(); go(Math.max(0, visible(0, 1)), 0, 0, { focus: false }); }
    else { renderList(); window.scrollTo({ top: 0, behavior: "smooth" }); }
  }
  function askReset() { if (confirm("입력한 내용을 지우고 새로 쓸까요?")) reset(); }
  $("sendBtn").addEventListener("click", send); $("vSend").addEventListener("click", send);
  $("resetBtn").addEventListener("click", askReset); $("vReset").addEventListener("click", askReset);
  window.addEventListener("online", flush);

  const restored = loadDraft();
  setMode(mode);
  hist(); flush();
  if (F.closed) { $("sendBtn").disabled = true; $("vSend").disabled = true; status("이 양식은 입력이 닫혔습니다. 담당자에게 문의하세요.", "warn", 8000); }
  else if (restored) status("쓰던 기록을 불러왔습니다 — 이어서 쓰거나 '새로 쓰기'로 지우세요.", "ok", 5000);
})();
`;
