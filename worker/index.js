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
//   · 종이 원본 대조(특허 기술설명자료 11절): 도우미가 작성된 종이 조사표(스캔·사진)를 양식 좌표로 펴고 칸별 원본 신호
//     (잉크 비율·판독 후보·√ 판정)를 만들어 POST /api/forms/<id>/sheets 로 올린다. 옮겨 적기 링크(?k=…&t=<전사 키>)로 연
//     입력 화면은 지금 칸의 손글씨를 확대해 보여 주고, 보내기 전에 칸마다 대조해 누락·불일치를 그 칸에 표시한다.
import { DurableObject } from "cloudflare:workers";
import { XV_CORE } from "./xv_core.js";
import { CTX_CORE } from "./ctx_core.js";

const ID_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789";   // 헷갈리는 글자(0 o 1 l i) 제외
const MAX_ENTRY_JSON = 8 * 1024 * 1024;
const MAX_PHOTO_BYTES = 1500 * 1024;
const MAX_PHOTOS = 8;
const MAX_PAGE_BYTES = 1800 * 1024;     // 쪽 그림 한 장(SQLite 값 2MB 한도 안) — 보통 수십 KB
const MAX_SHEET_JSON = 12 * 1024 * 1024;  // 종이 원본 한 벌(펴 놓은 쪽 그림 + 칸별 원본 신호)
const MAX_SHEET_PAGE = 1500 * 1024;       // 펴 놓은 원본 한 쪽(JPEG)
const MAX_SHEETS = 2000;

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

// ---- 조사자 서명 토큰(특허 기술설명자료 12절): 도우미가 '조사자 링크'에 넣는 base64url(프로필 JSON) + "." + HMAC-SHA256(관리 키)
function b64url(bytes) {
  let s = "";
  for (const b of new Uint8Array(bytes)) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}
function unb64url(s) {
  s = s.replace(/-/g, "+").replace(/_/g, "/");
  while (s.length % 4) s += "=";
  const bin = atob(s), u = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i);
  return u;
}
async function hmacB64(key, msg) {
  const k = await crypto.subtle.importKey("raw", new TextEncoder().encode(key), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return b64url(await crypto.subtle.sign("HMAC", k, new TextEncoder().encode(msg)));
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
    // 종이 원본 대조 — 원본 한 벌(칸별 원본 신호)과 펴 놓은 쪽 그림. record: 이 원본을 옮겨 적어 보낸 기록 id
    this.ctx.storage.sql.exec(`CREATE TABLE IF NOT EXISTS sheets (
      sid TEXT PRIMARY KEY, seq INTEGER NOT NULL, name TEXT NOT NULL, created TEXT NOT NULL,
      signals_json TEXT NOT NULL, record TEXT, done TEXT)`);
    this.ctx.storage.sql.exec(`CREATE TABLE IF NOT EXISTS sheet_pages (
      sid TEXT NOT NULL, page INTEGER NOT NULL, mime TEXT NOT NULL, data BLOB NOT NULL, PRIMARY KEY (sid, page))`);
    // 저장공간 절약 — 도우미 PC 가 받아 보관을 확인한 사진은 웹에서 지우고 이 표시만 남긴다(내용 해시가 같을 때만)
    this.ctx.storage.sql.exec(`CREATE TABLE IF NOT EXISTS released (
      entry_id TEXT NOT NULL, field TEXT NOT NULL, mime TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL, at TEXT NOT NULL,
      PRIMARY KEY (entry_id, field))`);
    // 프로젝트 회원이 보낸 기록 — 서버가 확인한 회원 id(내 기록 찾기). 예전 양식에는 열을 보탠다
    if (!this.ctx.storage.sql.exec("SELECT 1 FROM pragma_table_info('entries') WHERE name = 'member_id'").toArray().length)
      this.ctx.storage.sql.exec("ALTER TABLE entries ADD COLUMN member_id TEXT");
    this.ctx.storage.sql.exec("CREATE INDEX IF NOT EXISTS entries_member ON entries (member_id)");
    // 검수 — 원래 기록(root)마다 상태(fix: 보완 요청, ok: 승인)·메모. entry_id: 검수할 때의 현재 기록(그 뒤에 고쳐 보냈는지 알려고)
    this.ctx.storage.sql.exec(`CREATE TABLE IF NOT EXISTS reviews (root TEXT PRIMARY KEY, entry_id TEXT NOT NULL, status TEXT NOT NULL,
      note TEXT, by_name TEXT, at TEXT NOT NULL)`);
  }

  _reviews(sql, ...a) {
    return this.ctx.storage.sql.exec(sql, ...a).toArray().map((r) => ({ root: r.root, entry_id: r.entry_id, status: r.status, note: r.note || "", by: r.by_name || "", at: r.at }));
  }

  /** 검수 상태 적기(관리 키) — [{root, entry_id, status: fix|ok|"", note, by}]. status 가 "" 이면 지운다. */
  setReview(adminKey, items) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkAdmin(adminKey)) return { error: "관리 키가 맞지 않습니다.", status: 403 };
    if (!Array.isArray(items) || items.length > 500) return { error: "검수 목록이 맞지 않습니다.", status: 400 };
    const idRe = /^[A-Za-z0-9_-]{8,64}$/, now = new Date().toISOString();
    for (const x of items) {
      if (!x || !idRe.test(String(x.root || "")) || !idRe.test(String(x.entry_id || x.root))) return { error: "기록 id 형식 오류", status: 400 };
      if (!["fix", "ok", ""].includes(x.status)) return { error: "검수 상태가 맞지 않습니다.", status: 400 };
    }
    for (const x of items) {
      if (!x.status) { this.ctx.storage.sql.exec("DELETE FROM reviews WHERE root = ?", x.root); continue; }
      this.ctx.storage.sql.exec("INSERT OR REPLACE INTO reviews (root, entry_id, status, note, by_name, at) VALUES (?, ?, ?, ?, ?, ?)",
        x.root, x.entry_id || x.root, x.status, String(x.note || "").replace(/[\u0000-\u0008\u000b-\u001f]/g, "").slice(0, 500),
        String(x.by || "").replace(/[\u0000-\u001f<>]/g, "").slice(0, 40), now);
    }
    return { ok: true, n: items.length, at: now };
  }

  /** 프로젝트 공지(관리 키 — ProjectRoom 이 부른다). 입력 화면 위에 보인다. */
  setNotice(adminKey, text, at) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkAdmin(adminKey)) return { error: "관리 키가 맞지 않습니다.", status: 403 };
    this._setMeta("notice", String(text || "").slice(0, 1000));
    this._setMeta("notice_at", String(at || ""));
    return { ok: true };
  }

  _archived() { return this._meta("archived"); }    // '웹에서 비우기'를 한 양식 — 기록·사진·그림은 도우미 PC 에만

  /** 닫은 뒤 늦게 오는 기록을 받는 기간(밀리초) — 기본 7일. 로컬 시험(wrangler dev --var LATE_DAYS:0)에서만 바꾼다. */
  _lateMs() {
    const v = this.env && this.env.LATE_DAYS, d = Number(v);
    return (v !== undefined && v !== "" && isFinite(d) && d >= 0 ? d : 7) * 86400000;
  }

  _meta(k) {
    const rows = this.ctx.storage.sql.exec("SELECT v FROM meta WHERE k = ?", k).toArray();
    return rows.length ? rows[0].v : null;
  }

  _setMeta(k, v) {
    this.ctx.storage.sql.exec("INSERT OR REPLACE INTO meta (k, v) VALUES (?, ?)", k, v);
  }

  /** 기록 수 — COUNT(*) 는 기록 전체를 읽으므로(무료 플랜은 하루 500만 줄까지) 메타에 적어 두고 쓴다. 처음 한 번만 센다. */
  _count() {
    const v = this._meta("n_entries");
    if (v !== null) return Number(v) || 0;
    const n = this.ctx.storage.sql.exec("SELECT COUNT(*) AS n FROM entries").one().n;
    this._setMeta("n_entries", String(n));
    return n;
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
    if (this._archived()) return { error: "조사가 끝나 정리된 양식입니다(기록은 담당자 PC 에 보관되어 있습니다).", status: 410 };
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkWrite(writeKey)) return { error: "링크의 키가 맞지 않습니다.", status: 403 };
    const pages = this.ctx.storage.sql.exec("SELECT page FROM pages ORDER BY page").toArray().map((r) => r.page);
    let caution = [], zones = [];
    try { caution = JSON.parse(this._meta("caution") || "[]"); } catch (e) {}
    try { zones = JSON.parse(this._meta("zones") || "[]"); } catch (e) {}
    return { definition: JSON.parse(this._meta("definition")), closed: this._meta("closed") === "1",
             created: this._meta("created"), pages, caution, zones,    // 올라온 쪽 그림 — 휴대전화는 그림이 다 있을 때만 '조사표 보며 입력'
             species: !!this._meta("species"), project: this._meta("project") || "", members_only: this._meta("members_only") === "1",
             notice: this._meta("project") ? (this._meta("notice") || "") : "", notice_at: this._meta("notice_at") || "" };
  }

  /** 프로젝트에 넣기·빼기(관리 키 — ProjectRoom 이 부른다). members_only: 가입한 조사자만 보낼 수 있게. */
  setProject(adminKey, pid, membersOnly) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkAdmin(adminKey)) return { error: "관리 키가 맞지 않습니다.", status: 403 };
    const cur = this._meta("project") || "";
    if (pid && cur && cur !== pid) return { error: "이미 다른 프로젝트에 들어 있는 양식입니다.", status: 409 };
    this._setMeta("project", pid || "");
    this._setMeta("members_only", pid && membersOnly ? "1" : "0");
    return { ok: true, write_key: this._meta("write_key"), title: (JSON.parse(this._meta("definition") || "{}").title || "") };
  }
  projectOf() { return this._meta("project") || ""; }

  /** 회원의 기록(내 기록) — 서버가 붙인 회원 id 로만 찾는다. entryId 를 주면 그 한 건. */
  mine(memberId, entryId) {
    if (this._archived()) return { error: "조사가 끝나 정리된 양식입니다(기록은 담당자 PC 에 보관되어 있습니다).", status: 410 };
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    const rows = entryId
      ? this.ctx.storage.sql.exec("SELECT seq, id, created, received, values_json, meta_json FROM entries WHERE member_id = ? AND id = ?", memberId, entryId).toArray()
      : this.ctx.storage.sql.exec("SELECT seq, id, created, received, values_json, meta_json FROM entries WHERE member_id = ? ORDER BY seq DESC LIMIT 3000", memberId).toArray();
    const out = rows.map((r) => ({ seq: r.seq, id: r.id, created: r.created, received: r.received, values: JSON.parse(r.values_json), meta: JSON.parse(r.meta_json), photos: [] }));
    if (out.length) {
      const by = new Map(out.map((e) => [e.id, e]));
      for (const p of this.ctx.storage.sql.exec("SELECT p.entry_id, p.field FROM entries e JOIN photos p ON p.entry_id = e.id WHERE e.member_id = ?", memberId).toArray()) {
        const e = by.get(p.entry_id); if (e) e.photos.push({ field: p.field });
      }
      for (const p of this.ctx.storage.sql.exec("SELECT r.entry_id, r.field, r.at FROM entries e JOIN released r ON r.entry_id = e.id WHERE e.member_id = ?", memberId).toArray()) {
        const e = by.get(p.entry_id); if (e) e.photos.push({ field: p.field, released: p.at });
      }
    }
    const reviews = this._reviews("SELECT * FROM reviews WHERE root IN (SELECT id FROM entries WHERE member_id = ?) OR entry_id IN (SELECT id FROM entries WHERE member_id = ?)", memberId, memberId);
    return { entries: out, definition: JSON.parse(this._meta("definition")), closed: this._meta("closed") === "1", reviews };
  }

  myPhoto(memberId, entryId, field) {
    if (!this.ctx.storage.sql.exec("SELECT 1 FROM entries WHERE id = ? AND member_id = ?", entryId, memberId).toArray().length) return { error: "내 기록이 아닙니다.", status: 403 };
    return this.photo(this._meta("admin_key"), entryId, field);
  }

  // ---- 현장 맥락(조사구역·종 목록·조사자 토큰)
  async _verifyToken(token) {
    const m = /^([A-Za-z0-9_-]{10,1200})\.([A-Za-z0-9_-]{20,100})$/.exec(token || "");
    if (!m) return { err: "조사자 링크 형식이 맞지 않습니다" };
    const want = await hmacB64(this._meta("admin_key") || "", m[1]);
    if (!timingSafeEqual(want, m[2])) return { err: "조사자 링크의 서명이 맞지 않습니다" };
    let p;
    try { p = JSON.parse(new TextDecoder().decode(unb64url(m[1]))); } catch (e) { return { err: "조사자 링크 형식이 맞지 않습니다" }; }
    const prof = { s: String(p.s || "").slice(0, 32), n: String(p.n || "").slice(0, 40), o: String(p.o || "").slice(0, 60), l: String(p.l || "").slice(0, 40), e: Number(p.e) || 0 };
    let revoked = [];
    try { revoked = JSON.parse(this._meta("revoked") || "[]"); } catch (e) {}
    if (revoked.some((x) => (Array.isArray(x) ? x[0] : x) === prof.s)) return { err: "취소된 조사자 링크입니다", p: prof };
    if (prof.e && Date.now() / 1000 > prof.e) return { err: "기한이 지난 조사자 링크입니다", p: prof };
    return { p: prof };
  }

  /** 입력 페이지 — 링크의 조사자 토큰을 확인해 프로필(이름·소속·자격 번호)을 준다. */
  async profile(writeKey, token) {
    if (!this.exists() || !this._checkWrite(writeKey)) return { err: "키" };
    return this._verifyToken(token);
  }

  _adminSet(adminKey, k, v, limit) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkAdmin(adminKey)) return { error: "관리 키가 맞지 않습니다.", status: 403 };
    const s = JSON.stringify(v);
    if (s.length > limit) return { error: "너무 큽니다(" + Math.round(limit / 1024) + "KB 까지).", status: 413 };
    if (Array.isArray(v) && !v.length) this.ctx.storage.sql.exec("DELETE FROM meta WHERE k = ?", k); else this._setMeta(k, s);
    return { ok: true, n: Array.isArray(v) ? v.length : 0 };
  }
  setZones(adminKey, zones) { return this._adminSet(adminKey, "zones", Array.isArray(zones) ? zones.slice(0, 500) : [], 700 * 1024); }
  setSpecies(adminKey, list) {
    if (list && typeof list === "object" && !Array.isArray(list) && list.v === 2) {   // 종 사전(국가생물종목록) — 분류군(KTSN)·계급·이명
      const taxa = (Array.isArray(list.taxa) ? list.taxa : []).filter((x) => Array.isArray(x) && x[0] && (x[1] || x[2])).slice(0, 30000)
        .map((x) => [String(x[0]).slice(0, 24), String(x[1] || "").slice(0, 60), String(x[2] || "").slice(0, 120), Math.max(0, Math.min(3, Number(x[3]) || 0))]);
      const alias = (Array.isArray(list.alias) ? list.alias : []).filter((x) => Array.isArray(x) && x[0] && x[1]).slice(0, 30000)
        .map((x) => [String(x[0]).slice(0, 80), String(x[1]).slice(0, 24)]);
      const v = { v: 2, ver: String(list.ver || "").slice(0, 80), groups: (Array.isArray(list.groups) ? list.groups : []).slice(0, 30).map((g) => String(g).slice(0, 40)), taxa, alias };
      if (list.occ && typeof list.occ === "object" && !Array.isArray(list.occ)) {   // 출현 기록 {자리: [[달, KTSN, 건수]]} — 추천 순위·드문 종 확인
        const occ = {};
        for (const [site, rows] of Object.entries(list.occ).slice(0, 400)) {
          if (!Array.isArray(rows)) continue;
          occ[String(site).slice(0, 80)] = rows.filter((r) => Array.isArray(r) && r[1]).slice(0, 3000)
            .map((r) => [Math.max(1, Math.min(12, Number(r[0]) || 1)), String(r[1]).slice(0, 24), Math.max(0, Math.min(1e6, Number(r[2]) || 0))]);
        }
        v.occ = occ;
      }
      if (!taxa.length) return this._adminSet(adminKey, "species", [], 1800 * 1024);
      return this._adminSet(adminKey, "species", v, 1800 * 1024);
    }
    const clean = (Array.isArray(list) ? list : []).filter((x) => Array.isArray(x) && x[0]).slice(0, 40000).map((x) => [String(x[0]).slice(0, 60), String(x[1] || "").slice(0, 80)]);
    return this._adminSet(adminKey, "species", clean, 1800 * 1024);
  }
  getSpecies(writeKey) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkWrite(writeKey)) return { error: "링크의 키가 맞지 않습니다.", status: 403 };
    return { species: JSON.parse(this._meta("species") || "[]") };
  }
  revoke(adminKey, sid, exp) {                        // 취소 목록 — 토큰 기한이 지난 것만 지운다(개수로 밀어내면 취소한 토큰이 되살아난다)
    let list = [];
    try { list = JSON.parse(this._meta("revoked") || "[]"); } catch (e) {}
    const now = Date.now() / 1000;
    list = list.map((x) => (Array.isArray(x) ? x : [x, now + 730 * 86400])).filter((x) => x[1] > now);
    if (sid && !list.some((x) => x[0] === sid)) list.push([String(sid).slice(0, 32), Number(exp) > now ? Number(exp) : now + 730 * 86400]);
    return this._adminSet(adminKey, "revoked", list, 256 * 1024);
  }

  // ---- 종이 원본 대조
  _checkSheets(writeKey, tKey, adminKey) {
    if (adminKey && this._checkAdmin(adminKey)) return true;
    const t = this._meta("transcribe_key");
    return !!t && this._checkWrite(writeKey) && timingSafeEqual(t, tKey || "");
  }

  /** 원본 한 벌 올리기(관리 키) — {name, signals, pages: [{page, img: dataURL}]} → {sid, seq, tkey}. */
  addSheet(adminKey, body) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkAdmin(adminKey)) return { error: "관리 키가 맞지 않습니다.", status: 403 };
    const pages = Array.isArray(body.pages) ? body.pages : [];
    if (!pages.length || pages.length > 30) return { error: "원본 쪽 그림이 없거나 너무 많습니다.", status: 400 };
    const rows = [];
    for (const p of pages) {
      const dec = decodeDataUrl(p && p.img);
      if (!dec || !Number.isInteger(p.page) || p.page < 0 || p.page > 999 || dec.bytes.byteLength > MAX_SHEET_PAGE) return { error: "원본 쪽 그림 형식이 맞지 않거나 너무 큽니다.", status: 400 };
      rows.push([p.page, dec.mime, dec.bytes.buffer]);
    }
    const signals = body.signals && typeof body.signals === "object" ? body.signals : {};
    const sj = JSON.stringify(signals);
    if (sj.length > 1500 * 1024) return { error: "칸별 원본 신호가 너무 큽니다.", status: 413 };
    const n = this.ctx.storage.sql.exec("SELECT COUNT(*) AS n, COALESCE(MAX(seq), 0) AS last FROM sheets").one();
    if (n.n >= MAX_SHEETS) return { error: "원본은 양식 하나에 " + MAX_SHEETS + "벌까지 올릴 수 있습니다.", status: 413 };
    let tkey = this._meta("transcribe_key");
    if (!tkey) { tkey = randomId(16); this._setMeta("transcribe_key", tkey); }
    const sid = randomId(12), seq = n.last + 1;
    this.ctx.storage.sql.exec("INSERT INTO sheets (sid, seq, name, created, signals_json) VALUES (?, ?, ?, ?, ?)",
      sid, seq, String(body.name || ("원본 " + seq)).slice(0, 80), new Date().toISOString(), sj);
    for (const [page, mime, buf] of rows) this.ctx.storage.sql.exec("INSERT OR REPLACE INTO sheet_pages (sid, page, mime, data) VALUES (?, ?, ?, ?)", sid, page, mime, buf);
    return { ok: true, sid, seq, tkey };
  }

  /** 원본 목록(전사 키 또는 관리 키). */
  listSheets(writeKey, tKey, adminKey) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkSheets(writeKey, tKey, adminKey)) return { error: "옮겨 적기 링크의 키가 맞지 않습니다.", status: 403 };
    const pg = new Map();
    for (const r of this.ctx.storage.sql.exec("SELECT sid, page FROM sheet_pages ORDER BY page").toArray()) {
      if (!pg.has(r.sid)) pg.set(r.sid, []);
      pg.get(r.sid).push(r.page);
    }
    const sheets = this.ctx.storage.sql.exec("SELECT sid, seq, name, created, record, done FROM sheets ORDER BY seq").toArray()
      .map((r) => ({ sid: r.sid, seq: r.seq, name: r.name, created: r.created, record: r.record || null, done: r.done || null, pages: pg.get(r.sid) || [] }));
    const out = { sheets };
    if (adminKey && this._checkAdmin(adminKey)) out.tkey = this._meta("transcribe_key") || null;
    return out;
  }

  getSheet(writeKey, tKey, adminKey, sid) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkSheets(writeKey, tKey, adminKey)) return { error: "옮겨 적기 링크의 키가 맞지 않습니다.", status: 403 };
    const rows = this.ctx.storage.sql.exec("SELECT sid, seq, name, created, signals_json, record, done FROM sheets WHERE sid = ?", sid).toArray();
    if (!rows.length) return { error: "없는 원본입니다(담당자가 지웠을 수 있습니다).", status: 404 };
    const r = rows[0];
    const pages = this.ctx.storage.sql.exec("SELECT page FROM sheet_pages WHERE sid = ? ORDER BY page", sid).toArray().map((x) => x.page);
    return { sid: r.sid, seq: r.seq, name: r.name, created: r.created, record: r.record || null, done: r.done || null, pages, signals: JSON.parse(r.signals_json) };
  }

  getSheetPage(writeKey, tKey, adminKey, sid, page) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkSheets(writeKey, tKey, adminKey)) return { error: "옮겨 적기 링크의 키가 맞지 않습니다.", status: 403 };
    const rows = this.ctx.storage.sql.exec("SELECT mime, data FROM sheet_pages WHERE sid = ? AND page = ?", sid, page).toArray();
    if (!rows.length) return { error: "원본 쪽 그림 없음", status: 404 };
    return { mime: rows[0].mime, data: rows[0].data };
  }

  deleteSheet(adminKey, sid) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkAdmin(adminKey)) return { error: "관리 키가 맞지 않습니다.", status: 403 };
    this.ctx.storage.sql.exec("DELETE FROM sheet_pages WHERE sid = ?", sid);
    this.ctx.storage.sql.exec("DELETE FROM sheets WHERE sid = ?", sid);
    return { ok: true };
  }

  /** 주의 칸(전사 오류가 잦은 칸) — 도우미가 전사 품질로 정한다. 입력 화면이 그 칸에 '주의'를 표시. */
  setCaution(adminKey, keys) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkAdmin(adminKey)) return { error: "관리 키가 맞지 않습니다.", status: 403 };
    const list = (Array.isArray(keys) ? keys : []).map((k) => String(k).slice(0, 200)).slice(0, 300);
    this._setMeta("caution", JSON.stringify(list));
    return { ok: true, caution: list };
  }

  /** 현장에서 보낸 기록 하나 저장 — 같은 id 가 다시 오면(재전송) 기존 번호를 돌려준다. */
  async submit(writeKey, entry, tKey, member) {
    if (this._archived()) return { error: "조사가 끝나 정리된 양식이라 기록을 받지 않습니다. 담당자에게 문의하세요.", status: 410 };
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkWrite(writeKey)) return { error: "링크의 키가 맞지 않습니다.", status: 403 };
    if (!member && this._meta("project") && this._meta("members_only") === "1")
      return { error: "이 양식은 프로젝트에 가입한 조사자만 보낼 수 있습니다 — 로그인해 주세요.", status: 401, login: this._meta("project") };
    // 조사자 링크로 보낸 기록 — 서명을 확인해 보낸 사람을 인증된 값으로(서명 확인은 기다림이 있어 저장 전에 먼저 끝낸다)
    let auth = null, authErr = "";
    const tok = entry && entry.meta && typeof entry.meta.tok === "string" ? entry.meta.tok : "";
    if (tok) { const r = await this._verifyToken(tok); if (r.p && !r.err) auth = r.p; else authErr = r.err || "확인 실패"; }
    const id = String(entry.id || "").slice(0, 64);
    if (!/^[A-Za-z0-9_-]{8,64}$/.test(id)) return { error: "기록 id 형식 오류", status: 400 };
    const dup = this.ctx.storage.sql.exec("SELECT seq FROM entries WHERE id = ?", id).toArray();
    if (dup.length) return { ok: true, seq: dup[0].seq, duplicate: true };
    if (this._meta("closed") === "1") {
      // 닫기 전에 기기에서 써 두고 신호가 없어 못 보낸 기록은 닫은 뒤 7일까지 받는다(기기 시계 1분 오차 허용)
      const at = Date.parse(this._meta("closed_at") || ""), made = Date.parse(entry.created || "");
      const before = at && made && made <= at + 60000 && Date.now() - at <= this._lateMs();
      if (!before) return { error: "입력이 닫힌 양식입니다. 담당자에게 문의하세요.", status: 409 };
    }
    const values = entry.values && typeof entry.values === "object" ? entry.values : {};
    const meta = entry.meta && typeof entry.meta === "object" ? entry.meta : {};
    delete meta.tok; delete meta.auth; delete meta.auth_err; delete meta.member;   // 인증 결과는 서버만 쓴다
    if (meta.photo_gps !== undefined) {                       // 사진의 촬영 위치(EXIF GPS) — 사진 칸마다 숫자만 남긴다
      const src = meta.photo_gps && typeof meta.photo_gps === "object" && !Array.isArray(meta.photo_gps) ? meta.photo_gps : {}, pg = {};
      for (const [k, g] of Object.entries(src).slice(0, 16)) {
        const lat = Number(g && g.lat), lon = Number(g && g.lon);
        if (!g || typeof g !== "object" || !isFinite(lat) || !isFinite(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180) continue;
        const o = { lat, lon };
        if (g.alt !== null && g.alt !== undefined && g.alt !== "" && isFinite(Number(g.alt))) o.alt = Number(g.alt);
        if (typeof g.t === "string" && g.t) o.t = g.t.slice(0, 25);
        pg[String(k).slice(0, 200)] = o;
      }
      if (Object.keys(pg).length) meta.photo_gps = pg; else delete meta.photo_gps;
    }
    // 종이 원본 표시는 옮겨 적기 링크(전사 키)로 보낸 기록의, 있는 원본만 — 아니면 원본·대조 기록을 떼고 잠긴 칸을 강제한다
    if (meta.sheet !== undefined) {
      const sid = typeof meta.sheet === "string" ? meta.sheet.slice(0, 32) : "";
      const ok = sid && this._checkSheets(writeKey, tKey, null) && this.ctx.storage.sql.exec("SELECT 1 FROM sheets WHERE sid = ?", sid).toArray().length;
      if (ok) meta.sheet = sid; else { delete meta.sheet; delete meta.xv; }
    }
    if (auth) {
      meta.auth = { s: auth.s, n: auth.n, o: auth.o, l: auth.l };
      if (auth.n) meta.sender = auth.n;
      if (!meta.sheet) {                                      // 현장 기록이면 잠긴 칸(양식 정의 locks — PC 가 정함)을 프로필 값으로
        const def = JSON.parse(this._meta("definition")), locks = def.locks || {};
        for (const [role, v] of [["surveyor", auth.n], ["org", auth.o], ["license", auth.l]]) if (v && typeof locks[role] === "string") values[locks[role]] = v;
      }
    } else if (authErr) meta.auth_err = authErr;
    if (member) {                                             // 프로젝트에 로그인한 회원 — 보낸 사람은 그 이름(조사자 링크가 없으면 조사자 칸도)
      meta.member = { id: member.id, n: member.name };
      if (!auth) {
        meta.sender = member.name;
        if (!meta.sheet && member.role === "surveyor") {
          const def = JSON.parse(this._meta("definition")), locks = def.locks || {};
          if (typeof locks.surveyor === "string") values[locks.surveyor] = member.name;
          if (member.org && typeof locks.org === "string") values[locks.org] = member.org;               // 회원 소속(가입 때 본인이 적거나 관리자가 고친 값)·자격번호(관리자가 적은 값)
          if (member.license && typeof locks.license === "string") values[locks.license] = member.license;
        }
      }
    }
    if (meta.fs !== undefined && (!member || JSON.stringify(meta.fs).length > 512 * 1024)) delete meta.fs;   // 고치기용 입력 상태 — 회원 기록만
    const photos = entry.photos && typeof entry.photos === "object" ? entry.photos : {};
    const photoRows = [];
    if (Object.keys(photos).length > MAX_PHOTOS) return { error: `사진은 기록 하나에 ${MAX_PHOTOS}장까지 보낼 수 있습니다.`, status: 413 };
    for (const [field, dataUrl] of Object.entries(photos)) {
      const dec = decodeDataUrl(dataUrl);
      if (!dec || dec.bytes.byteLength > MAX_PHOTO_BYTES) return { error: `사진(${field})이 너무 크거나 형식이 맞지 않습니다.`, status: 400 };
      photoRows.push([field, dec.mime, dec.bytes.buffer]);
    }
    const now = new Date().toISOString();
    const created = typeof entry.created === "string" && entry.created.length <= 40 ? entry.created : now;
    const n0 = this._count();                         // 넣기 전에 센다(처음이면 COUNT 가 새 기록을 빼고 세도록)
    const seq = this.ctx.storage.sql.exec(
      "INSERT INTO entries (id, created, received, client_id, values_json, meta_json, member_id) VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING seq",
      id, created, now, String(entry.client_id || "").slice(0, 64), JSON.stringify(values), JSON.stringify(meta), member ? member.id : null).one().seq;
    for (const [field, mime, buf] of photoRows) {
      this.ctx.storage.sql.exec("INSERT OR REPLACE INTO photos (entry_id, field, mime, data) VALUES (?, ?, ?, ?)", id, field, mime, buf);
    }
    this._setMeta("n_entries", String(n0 + 1));
    if (typeof meta.sheet === "string" && meta.sheet) {   // 종이 원본을 옮겨 적은 기록 — 원본에 표시(고친 기록이면 새 기록으로)
      this.ctx.storage.sql.exec("UPDATE sheets SET record = ?, done = ? WHERE sid = ?", id, now, meta.sheet.slice(0, 32));
    } else if (meta.deleted && typeof meta.replaces === "string") {   // 지우기 요청 — 그 기록으로 옮겨 적은 원본은 다시 '옮겨 적을 것'(그 기록을 보낸 기기만)
      this.ctx.storage.sql.exec("UPDATE sheets SET record = NULL, done = NULL WHERE record = ? AND EXISTS (SELECT 1 FROM entries WHERE id = ? AND client_id = ?)",
        meta.replaces.slice(0, 64), meta.replaces.slice(0, 64), String(entry.client_id || "").slice(0, 64));
    }
    return { ok: true, seq };
  }

  /** 관리용 — since 번호 뒤의 기록들(사진은 목록만, 내용은 photo 로 따로). */
  list(adminKey, since) {
    if (this._archived() && this._checkAdmin(adminKey)) return { error: "웹에서 비운 양식입니다(기록은 도우미 PC 에 보관).", status: 410, archived: this._archived() };
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkAdmin(adminKey)) return { error: "관리 키가 맞지 않습니다.", status: 403 };
    const rows = this.ctx.storage.sql.exec(
      "SELECT seq, id, created, received, client_id, values_json, meta_json FROM entries WHERE seq > ? ORDER BY seq LIMIT 500",
      Number(since) || 0).toArray();
    const entries = rows.map((r) => ({ seq: r.seq, id: r.id, created: r.created, received: r.received, client_id: r.client_id,
                                       values: JSON.parse(r.values_json), meta: JSON.parse(r.meta_json), photos: [] }));
    if (entries.length) {                             // 이번에 주는 기록의 사진만 — 쌓인 사진 전체를 훑지 않게(번호 범위 + 사진 표의 기록 id 색인)
      const byId = new Map(entries.map((e) => [e.id, e]));
      const ph = this.ctx.storage.sql.exec(
        "SELECT p.entry_id, p.field, p.mime, length(p.data) AS size FROM entries e JOIN photos p ON p.entry_id = e.id WHERE e.seq > ? AND e.seq <= ?",
        Number(since) || 0, entries[entries.length - 1].seq).toArray();
      for (const p of ph) { const e = byId.get(p.entry_id); if (e) e.photos.push({ field: p.field, mime: p.mime, size: p.size }); }
      const rel = this.ctx.storage.sql.exec(                  // 웹에서 지운 사진(PC 보관) — 처음부터 다시 받는 PC 가 빠진 사진으로 보지 않게
        "SELECT r.entry_id, r.field, r.mime, r.size, r.at FROM entries e JOIN released r ON r.entry_id = e.id WHERE e.seq > ? AND e.seq <= ?",
        Number(since) || 0, entries[entries.length - 1].seq).toArray();
      for (const p of rel) { const e = byId.get(p.entry_id); if (e) e.photos.push({ field: p.field, mime: p.mime, size: p.size, released: p.at }); }
    }
    const last = this.ctx.storage.sql.exec("SELECT COALESCE(MAX(seq), 0) AS last FROM entries").one().last;
    return { entries, total: this._count(), last_seq: last, closed: this._meta("closed") === "1",
             closed_at: this._meta("closed_at") || null, storage_bytes: this.ctx.storage.sql.databaseSize,
             definition: JSON.parse(this._meta("definition")), created: this._meta("created"),
             reviews: this._reviews("SELECT * FROM reviews") };
  }

  /** 저장공간 절약(관리 키) — 도우미가 받아 보관한 사진 [{entry_id, field, sha256}] 을 웹에서 지운다.
   *  웹의 사진 내용 해시(SHA-256)가 도우미가 가진 파일의 해시와 같을 때만 지우고, 지운 사진은 released 표에 표시만 남긴다. */
  async releasePhotos(adminKey, items) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkAdmin(adminKey)) return { error: "관리 키가 맞지 않습니다.", status: 403 };
    const list = (Array.isArray(items) ? items : []).slice(0, 100);
    const results = [];
    for (const it of list) {
      const entryId = String((it && it.entry_id) || "").slice(0, 64), field = String((it && it.field) || "").slice(0, 200);
      const want = String((it && it.sha256) || "").toLowerCase();
      if (!/^[A-Za-z0-9_-]{8,64}$/.test(entryId) || !field || !/^[0-9a-f]{64}$/.test(want)) { results.push({ entry_id: entryId, field, status: "bad" }); continue; }
      const rows = this.ctx.storage.sql.exec("SELECT mime, data FROM photos WHERE entry_id = ? AND field = ?", entryId, field).toArray();
      if (!rows.length) {
        const r = this.ctx.storage.sql.exec("SELECT at FROM released WHERE entry_id = ? AND field = ?", entryId, field).toArray();
        results.push({ entry_id: entryId, field, status: r.length ? "released" : "missing", at: r.length ? r[0].at : undefined });
        continue;
      }
      const hex = [...new Uint8Array(await crypto.subtle.digest("SHA-256", rows[0].data))].map((b) => b.toString(16).padStart(2, "0")).join("");
      if (hex !== want) { results.push({ entry_id: entryId, field, status: "mismatch" }); continue; }
      const at = new Date().toISOString();
      this.ctx.storage.sql.exec("INSERT OR REPLACE INTO released (entry_id, field, mime, size, sha256, at) VALUES (?, ?, ?, ?, ?, ?)",
        entryId, field, rows[0].mime, rows[0].data.byteLength, hex, at);
      this.ctx.storage.sql.exec("DELETE FROM photos WHERE entry_id = ? AND field = ?", entryId, field);
      results.push({ entry_id: entryId, field, status: "released", at });
    }
    return { ok: true, results, storage_bytes: this.ctx.storage.sql.databaseSize };
  }

  /** 웹에서 비우기(관리 키) — 닫은 지 7일이 지난 양식(늦게 오는 기록을 더 받지 않을 때)의 기록·사진·그림을 모두 지운다.
   *  도우미가 다 받아 보관했는지는 도우미가 먼저 확인한다. 남기는 것은 '정리됨' 표시와 관리 키(완전히 지우기용)뿐. */
  async archive(adminKey) {
    if (this._archived()) return this._checkAdmin(adminKey) ? { ok: true, archived: this._archived(), already: true } : { error: "관리 키가 맞지 않습니다.", status: 403 };
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkAdmin(adminKey)) return { error: "관리 키가 맞지 않습니다.", status: 403 };
    if (this._meta("closed") !== "1") return { error: "입력을 닫은 양식만 웹에서 비울 수 있습니다.", status: 409 };
    const at = Date.parse(this._meta("closed_at") || ""), wait = at ? at + this._lateMs() - Date.now() : 0;
    if (!at) return { error: "닫은 시각을 모릅니다 — 입력을 다시 닫아 주세요.", status: 409 };
    if (wait > 0) return { error: "닫은 뒤 " + Math.round(this._lateMs() / 86400000) + "일 동안은 늦게 오는 기록을 받으므로 비울 수 없습니다(" + Math.max(1, Math.ceil(wait / 86400000)) + "일 남음).", status: 409 };
    const title = (JSON.parse(this._meta("definition") || "{}").title || "").slice(0, 120), key = this._meta("admin_key"), now = new Date().toISOString();
    await this.ctx.storage.deleteAll();
    this._schema();
    this._setMeta("archived", now);
    this._setMeta("archived_title", title);
    this._setMeta("admin_key", key);
    return { ok: true, archived: now, storage_bytes: this.ctx.storage.sql.databaseSize };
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
    if (!rows.length) {
      const r = this.ctx.storage.sql.exec("SELECT at FROM released WHERE entry_id = ? AND field = ?", entryId, field).toArray();
      return r.length ? { error: "도우미 PC 에 보관되어 웹에서 지운 사진입니다.", status: 410 } : { error: "사진 없음", status: 404 };
    }
    return { mime: rows[0].mime, data: rows[0].data };
  }

  setClosed(adminKey, closed) {
    if (!this.exists()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkAdmin(adminKey)) return { error: "관리 키가 맞지 않습니다.", status: 403 };
    if (closed && this._meta("closed") !== "1") this._setMeta("closed_at", new Date().toISOString());
    if (!closed) this._setMeta("closed_at", "");
    this._setMeta("closed", closed ? "1" : "0");
    return { ok: true, closed: !!closed };
  }

  async destroy(adminKey) {
    if (!this.exists() && !this._archived()) return { error: "없는 양식입니다.", status: 404 };
    if (!this._checkAdmin(adminKey)) return { error: "관리 키가 맞지 않습니다.", status: 403 };
    await this.ctx.storage.deleteAll();   // 표까지 지워지므로 빈 표를 다시 만들어 둔다(다음 요청이 404 로 답하게)
    this._schema();
    return { ok: true };
  }
}

// ---------------------------------------------------------------- 프로젝트(조사 사업) = Durable Object 하나
// 관리자가 도우미에서 프로젝트를 만들고 양식을 넣으면, 조사자는 가입 링크(/p/<프로젝트>?j=<가입 코드>)에서 이름+PIN 으로 가입해
// 어느 기기에서든 로그인하고 '내 기록'을 보고 고친다.
//   · 역할: owner(만든 사람, 한 명 — 가장 큰 권한) · admin(부관리자 — owner 가 초대) · surveyor(조사자)
//   · 비밀: 조사자는 숫자 PIN(4~8자리), 관리자는 비밀번호(8자 이상). PBKDF2-SHA256 해시만 저장.
//     틀리면 5번마다 잠금(15분 → 30분 → … 최대 하루). 없는 이름도 같은 오류와 같은 잠금(이름을 알아내지 못하게).
//   · 로그인 = 세션 토큰(기기마다). 서버는 토큰의 SHA-256 만 저장. 정지하거나 역할을 바꾸면 그 사람의 세션은 바로 끊긴다.
//   · 양식의 관리 키는 프로젝트에 맡긴다 — 다른 PC 의 관리자는 관리 키 대신 'ps.<프로젝트>.<세션>' 으로 기록을 가져가고,
//     부관리자를 빼면 그 PC 는 바로 못 가져간다.
//   · 조사자가 보낸 기록에는 서버가 확인한 meta.member = {id, n} 를 붙인다(휴대전화가 보낸 값은 버림) — 내 기록·고치기의 근거.
const PBKDF2_ITER = 20000;
const PIN_RE = /^\d{4,8}$/;
const SESSION_DAYS = 365;

async function secretHash(secret, salt) {
  const k = await crypto.subtle.importKey("raw", new TextEncoder().encode(secret), "PBKDF2", false, ["deriveBits"]);
  return b64url(await crypto.subtle.deriveBits({ name: "PBKDF2", hash: "SHA-256", salt: new TextEncoder().encode(salt), iterations: PBKDF2_ITER }, k, 256));
}
async function sha256b64(s) { return b64url(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s))); }
function cleanName(s) { return String(s || "").normalize("NFC").replace(/[\u0000-\u001f<>]/g, "").replace(/\s+/g, " ").trim().slice(0, 30); }
function nameKey(s) { return cleanName(s).replace(/\s/g, "").toLowerCase(); }
function cleanText(s, n) { return String(s == null ? "" : s).normalize("NFC").replace(/[\u0000-\u001f<>]/g, "").replace(/\s+/g, " ").trim().slice(0, n); }
const DATE_RE = { test: (v) => { const s = String(v || ""); if (!/^\d{4}-\d{2}-\d{2}$/.test(s)) return false;    // 있는 날짜만(2월 31일 등은 안 됨)
  const t = Date.parse(s + "T00:00:00Z"); return Number.isFinite(t) && new Date(t).toISOString().slice(0, 10) === s; } };
function lockMs(fails) { return fails < 5 ? 0 : Math.min(86400000, 15 * 60000 * 2 ** (Math.floor(fails / 5) - 1)); }
const ROLE_KO = { owner: "관리자(만든 사람)", admin: "부관리자", surveyor: "조사자" };

export class ProjectRoom extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    ctx.blockConcurrencyWhile(async () => this._schema());
  }

  _schema() {
    const q = (s) => this.ctx.storage.sql.exec(s);
    q(`CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)`);
    q(`CREATE TABLE IF NOT EXISTS members (id TEXT PRIMARY KEY, name TEXT NOT NULL, nkey TEXT UNIQUE NOT NULL, role TEXT NOT NULL,
       salt TEXT NOT NULL, hash TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active', created TEXT NOT NULL, last_login TEXT,
       fails INTEGER NOT NULL DEFAULT 0, lock_until INTEGER NOT NULL DEFAULT 0, note TEXT)`);
    q(`CREATE TABLE IF NOT EXISTS sessions (th TEXT PRIMARY KEY, member_id TEXT NOT NULL, created TEXT NOT NULL, seen TEXT NOT NULL, ua TEXT)`);
    q(`CREATE TABLE IF NOT EXISTS attempts (nkey TEXT PRIMARY KEY, fails INTEGER NOT NULL, lock_until INTEGER NOT NULL)`);   // 없는 이름으로 한 시도
    q(`CREATE TABLE IF NOT EXISTS invites (ch TEXT PRIMARY KEY, role TEXT NOT NULL, created TEXT NOT NULL, expires INTEGER NOT NULL, used_by TEXT)`);
    q(`CREATE TABLE IF NOT EXISTS forms (form_id TEXT PRIMARY KEY, title TEXT NOT NULL, write_key TEXT NOT NULL, admin_key TEXT NOT NULL, added TEXT NOT NULL)`);
    q(`CREATE TABLE IF NOT EXISTS files (form_id TEXT NOT NULL, name TEXT NOT NULL, part INTEGER NOT NULL, mime TEXT NOT NULL, data BLOB NOT NULL,
       PRIMARY KEY (form_id, name, part))`);
    // 회원 소속·자격번호(조사표의 소속·자격번호 칸을 채움), 처음 받은 PIN(일괄 등록 — 바꿀 때까지 표시), 배정(구역·기간·메모)
    for (const [c, t] of [["org", "TEXT"], ["license", "TEXT"], ["must_change", "INTEGER NOT NULL DEFAULT 0"], ["assign_json", "TEXT"]])
      if (!this.ctx.storage.sql.exec(`SELECT 1 FROM pragma_table_info('members') WHERE name = '${c}'`).toArray().length) q(`ALTER TABLE members ADD COLUMN ${c} ${t}`);
    // 활동 기록 — 누가 언제 무엇을(가입·정지·역할·PIN·양식·설정). 최근 5000건
    q(`CREATE TABLE IF NOT EXISTS audit (seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT, detail TEXT)`);
  }

  _log(actor, action, target, detail) {
    const a = actor ? (actor.name + (actor.role ? "(" + (ROLE_KO[actor.role] || actor.role) + ")" : "")) : "-";
    this.ctx.storage.sql.exec("INSERT INTO audit (at, actor, action, target, detail) VALUES (?, ?, ?, ?, ?)",
      new Date().toISOString(), a.slice(0, 60), action, String(target || "").slice(0, 80), String(detail || "").slice(0, 300));
    const last = this.ctx.storage.sql.exec("SELECT MAX(seq) AS s FROM audit").one().s || 0;
    if (last % 200 === 0) this.ctx.storage.sql.exec("DELETE FROM audit WHERE seq <= ?", last - 5000);
  }

  _meta(k) { const r = this.ctx.storage.sql.exec("SELECT v FROM meta WHERE k = ?", k).toArray(); return r.length ? r[0].v : null; }
  _setMeta(k, v) { this.ctx.storage.sql.exec("INSERT OR REPLACE INTO meta (k, v) VALUES (?, ?)", k, String(v)); }
  exists() { return this._meta("title") !== null; }
  _info() {
    return { title: this._meta("title"), created: this._meta("created"), join_open: this._meta("join_open") === "1",
             members_only: this._meta("members_only") === "1", notice: this._meta("notice") || "", notice_at: this._meta("notice_at") || "",
             start: this._meta("start") || "", end: this._meta("end") || "", goal: Number(this._meta("goal") || 0),
             ended: !!this._meta("end") && this._meta("ended_done") === this._meta("end") };
  }
  _pub(m) {
    let assign = null; try { assign = m.assign_json ? JSON.parse(m.assign_json) : null; } catch (e) {}
    return { id: m.id, name: m.name, role: m.role, role_ko: ROLE_KO[m.role] || m.role, status: m.status, created: m.created, last_login: m.last_login || null,
             locked: Number(m.lock_until || 0) > Date.now(), org: m.org || "", license: m.license || "", must_change: !!m.must_change, assign };
  }
  _checkSecret(role, secret) {
    if (role === "surveyor") return PIN_RE.test(secret || "") ? "" : "PIN 은 숫자 4~8자리로 정해 주세요.";
    return typeof secret === "string" && secret.length >= 8 && secret.length <= 128 ? "" : "관리자 비밀번호는 8자 이상으로 정해 주세요.";
  }

  async _newMember(name, role, secret, extra) {
    const n = cleanName(name), key = nameKey(n);
    if (!key) return { error: "이름을 적어 주세요.", status: 400 };
    const bad = this._checkSecret(role, secret);
    if (bad) return { error: bad, status: 400 };
    if (this.ctx.storage.sql.exec("SELECT 1 FROM members WHERE nkey = ?", key).toArray().length)
      return { error: "이 프로젝트에 같은 이름이 이미 있습니다 — 이름 뒤에 소속이나 숫자를 붙여 주세요(예: 김철수2).", status: 409 };
    const id = randomId(12), salt = randomId(16), hash = await secretHash(secret, salt), now = new Date().toISOString();
    const x = extra || {};
    this.ctx.storage.sql.exec("INSERT INTO members (id, name, nkey, role, salt, hash, created, org, license, must_change) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
      id, n, key, role, salt, hash, now, cleanText(x.org, 60), cleanText(x.license, 40), x.must_change ? 1 : 0);
    return { member: this._row(id) };
  }
  _row(id) { const r = this.ctx.storage.sql.exec("SELECT * FROM members WHERE id = ?", id).toArray(); return r.length ? r[0] : null; }

  async _openSession(m, ua) {
    const token = randomId(32), now = new Date().toISOString();
    this.ctx.storage.sql.exec("INSERT INTO sessions (th, member_id, created, seen, ua) VALUES (?, ?, ?, ?, ?)", await sha256b64(token), m.id, now, now, String(ua || "").slice(0, 120));
    this.ctx.storage.sql.exec("UPDATE members SET last_login = ? WHERE id = ?", now, m.id);
    return { token, member: this._pub(this._row(m.id)), project: this._info() };
  }

  /** 세션 토큰 → 활동 중인 회원(없거나 정지·기한 지남이면 null). 마지막 사용 시각은 한 시간에 한 번만 적는다. */
  async _who(token) {
    if (typeof token !== "string" || !/^[a-z0-9]{20,64}$/.test(token) || !this.exists()) return null;
    const th = await sha256b64(token);
    const r = this.ctx.storage.sql.exec("SELECT s.seen AS s_seen, s.created AS s_created, m.* FROM sessions s JOIN members m ON m.id = s.member_id WHERE s.th = ?", th).toArray();
    if (!r.length) return null;
    const m = r[0];
    if (m.status !== "active") return null;
    if (Date.now() - Date.parse(m.s_created) > SESSION_DAYS * 86400000) { this.ctx.storage.sql.exec("DELETE FROM sessions WHERE th = ?", th); return null; }
    if (Date.now() - Date.parse(m.s_seen) > 3600000) this.ctx.storage.sql.exec("UPDATE sessions SET seen = ? WHERE th = ?", new Date().toISOString(), th);
    return m;
  }
  async _need(token, roles) {
    const m = await this._who(token);
    if (!m) return { error: "로그인이 끊겼습니다 — 다시 로그인해 주세요.", status: 401 };
    if (roles && !roles.includes(m.role)) return { error: "이 일은 " + roles.map((r) => ROLE_KO[r]).join("·") + "만 할 수 있습니다.", status: 403 };
    return { m };
  }

  /** 프로젝트 만들기 — 만든 사람이 owner. */
  async init(pid, title, name, password, ua) {
    if (this.exists()) return { error: "이미 있는 프로젝트입니다.", status: 409 };
    const t = String(title || "").replace(/[\u0000-\u001f<>]/g, "").trim().slice(0, 80);
    if (!t) return { error: "프로젝트 이름을 적어 주세요.", status: 400 };
    const r = await this._newMember(name, "owner", password);
    if (r.error) return r;
    this._setMeta("title", t);
    this._setMeta("pid", pid);
    this._setMeta("created", new Date().toISOString());
    this._setMeta("owner", r.member.id);
    this._setMeta("join_code", randomId(8));
    this._setMeta("join_open", "1");
    this._setMeta("members_only", "0");
    const s = await this._openSession(r.member, ua);
    return Object.assign(s, { join_code: this._meta("join_code") });
  }

  /** 공개 정보 — 가입 링크의 코드가 맞을 때만 가입 가능 여부를 알려 준다. */
  info(code) {
    if (!this.exists()) return { error: "없는 프로젝트입니다.", status: 404 };
    const okCode = !!code && timingSafeEqual(this._meta("join_code") || "", code);
    return { title: this._meta("title"), can_join: okCode && this._meta("join_open") === "1" };
  }

  async login(name, secret, ua) {
    if (!this.exists()) return { error: "없는 프로젝트입니다.", status: 404 };
    const key = nameKey(name), now = Date.now();
    const FAIL = { error: "이름 또는 PIN(비밀번호)이 맞지 않습니다.", status: 401 };
    if (!key || typeof secret !== "string" || !secret || secret.length > 128) return FAIL;
    const rows = this.ctx.storage.sql.exec("SELECT * FROM members WHERE nkey = ?", key).toArray();
    if (!rows.length) {                                // 없는 이름 — 있는 이름과 같은 잠금
      const a = this.ctx.storage.sql.exec("SELECT * FROM attempts WHERE nkey = ?", key).toArray()[0] || { fails: 0, lock_until: 0 };
      if (a.lock_until > now) return { error: "여러 번 틀려 잠시 잠겼습니다 — " + Math.ceil((a.lock_until - now) / 60000) + "분 뒤에 다시 해 주세요.", status: 429 };
      await secretHash(secret, "x".repeat(16));        // 걸리는 시간도 같게
      const f = a.fails + 1;
      this.ctx.storage.sql.exec("INSERT OR REPLACE INTO attempts (nkey, fails, lock_until) VALUES (?, ?, ?)", key, f, f % 5 === 0 ? now + lockMs(f) : 0);
      return FAIL;
    }
    const m = rows[0];
    if (m.lock_until > now) return { error: "여러 번 틀려 잠시 잠겼습니다 — " + Math.ceil((m.lock_until - now) / 60000) + "분 뒤에 다시 해 주세요(관리자가 PIN 을 다시 정해 줄 수도 있습니다).", status: 429 };
    const ok = timingSafeEqual(await secretHash(secret, m.salt), m.hash);
    if (!ok) {
      const f = m.fails + 1;
      this.ctx.storage.sql.exec("UPDATE members SET fails = ?, lock_until = ? WHERE id = ?", f, f % 5 === 0 ? now + lockMs(f) : 0, m.id);
      if (f % 5 === 0) this._log(null, "로그인 잠김", m.name, "틀린 PIN·비밀번호 " + f + "번");
      return FAIL;
    }
    if (m.status !== "active") return { error: "사용이 정지된 계정입니다 — 관리자에게 문의하세요.", status: 403 };
    this.ctx.storage.sql.exec("UPDATE members SET fails = 0, lock_until = 0 WHERE id = ?", m.id);
    return this._openSession(m, ua);
  }

  /** 조사자 가입 — 가입 링크의 코드가 맞고 가입을 받는 중일 때. */
  async join(code, name, pin, ua, org) {
    if (!this.exists()) return { error: "없는 프로젝트입니다.", status: 404 };
    if (!code || !timingSafeEqual(this._meta("join_code") || "", code)) return { error: "가입 링크가 맞지 않거나 바뀌었습니다 — 관리자에게 새 링크를 받으세요.", status: 403 };
    if (this._meta("join_open") !== "1") return { error: "지금은 가입을 받지 않습니다 — 관리자에게 문의하세요.", status: 403 };
    const r = await this._newMember(name, "surveyor", pin, { org });
    if (r.error) return r;
    this._log(r.member, "가입", r.member.name, r.member.org ? "소속 " + r.member.org : "");
    return this._openSession(r.member, ua);
  }

  /** 부관리자 초대 수락 — owner 가 만든 한 번 쓰는 코드(7일). */
  async accept(code, name, password, ua) {
    if (!this.exists()) return { error: "없는 프로젝트입니다.", status: 404 };
    const ch = await sha256b64(String(code || ""));
    const inv = this.ctx.storage.sql.exec("SELECT * FROM invites WHERE ch = ?", ch).toArray()[0];
    if (!inv || inv.used_by || inv.expires < Date.now()) return { error: "초대 코드가 맞지 않거나 이미 썼거나 기한이 지났습니다.", status: 403 };
    // 먼저 차지한다 — 같은 코드로 두 요청이 겹쳐도 한 번만(아래 비밀번호 계산 동안 다른 요청이 끼어들 수 있다)
    const claim = this.ctx.storage.sql.exec("UPDATE invites SET used_by = '-' WHERE ch = ? AND used_by IS NULL", ch);
    if (!claim.rowsWritten) return { error: "초대 코드가 맞지 않거나 이미 썼거나 기한이 지났습니다.", status: 403 };
    const r = await this._newMember(name, inv.role, password);
    if (r.error) { this.ctx.storage.sql.exec("UPDATE invites SET used_by = NULL WHERE ch = ?", ch); return r; }   // 이름이 겹치는 등 — 코드는 다시 쓸 수 있게
    this.ctx.storage.sql.exec("UPDATE invites SET used_by = ? WHERE ch = ?", r.member.id, ch);
    this._log(r.member, "부관리자 초대 수락", r.member.name, "");
    return this._openSession(r.member, ua);
  }

  async logout(token) {
    if (typeof token === "string" && token) this.ctx.storage.sql.exec("DELETE FROM sessions WHERE th = ?", await sha256b64(token));
    return { ok: true };
  }

  /** 내 정보 + 프로젝트의 양식(조사자는 입력 링크용 키만). 관리자에게는 가입 코드도. */
  async me(token) {
    const n = await this._need(token);
    if (n.error) return n;
    const forms = this.ctx.storage.sql.exec("SELECT form_id, title, write_key, added FROM forms ORDER BY added").toArray()
      .map((f) => ({ id: f.form_id, title: f.title, write_key: f.write_key, added: f.added }));
    const out = { member: this._pub(n.m), project: this._info(), forms };
    if (n.m.role !== "surveyor") out.join_code = this._meta("join_code");
    return out;
  }

  async changeSecret(token, oldSecret, newSecret) {
    const n = await this._need(token);
    if (n.error) return n;
    const bad = this._checkSecret(n.m.role, newSecret);
    if (bad) return { error: bad, status: 400 };
    if (!timingSafeEqual(await secretHash(String(oldSecret || ""), n.m.salt), n.m.hash)) {
      const f = (this._row(n.m.id) || n.m).fails + 1;     // 로그인과 같은 틀린 횟수 — 세션만 가진 사람이 PIN 을 맞혀 보지 못하게
      if (f % 5 === 0) {
        this.ctx.storage.sql.exec("UPDATE members SET fails = ?, lock_until = ? WHERE id = ?", f, Date.now() + lockMs(f), n.m.id);
        this.ctx.storage.sql.exec("DELETE FROM sessions WHERE member_id = ?", n.m.id);
        return { error: "여러 번 틀려 로그아웃하고 잠갔습니다 — 잠시 뒤 다시 로그인하세요.", status: 401 };
      }
      this.ctx.storage.sql.exec("UPDATE members SET fails = ? WHERE id = ?", f, n.m.id);
      return { error: "지금 쓰는 PIN(비밀번호)이 맞지 않습니다.", status: 403 };
    }
    const salt = randomId(16), th = await sha256b64(token);
    this.ctx.storage.sql.exec("UPDATE members SET salt = ?, hash = ?, fails = 0, lock_until = 0, must_change = 0 WHERE id = ?", salt, await secretHash(newSecret, salt), n.m.id);
    this.ctx.storage.sql.exec("DELETE FROM sessions WHERE member_id = ? AND th != ?", n.m.id, th);
    this._log(n.m, n.m.role === "surveyor" ? "PIN 바꿈" : "비밀번호 바꿈", n.m.name, "");   // 다른 기기의 로그인은 끊는다
    return { ok: true };
  }

  async members(token) {
    const n = await this._need(token, ["owner", "admin"]);
    if (n.error) return n;
    return { members: this.ctx.storage.sql.exec("SELECT * FROM members ORDER BY CASE role WHEN 'owner' THEN 0 WHEN 'admin' THEN 1 ELSE 2 END, created").toArray().map((m) => this._pub(m)) };
  }

  /** 회원 바꾸기 — {status: active|suspended, role: admin|surveyor, secret: 새 PIN(비밀번호)}.
   *  owner 는 누구든(자기 역할 빼고), admin 은 조사자만. 역할 바꾸기는 owner 만. 역할·정지·새 PIN 이면 그 사람의 세션을 끊는다.
   *  unlock: 틀린 비밀번호 잠금 풀기(owner 는 자기 계정도). 하나라도 틀리면 아무것도 바꾸지 않는다. */
  async setMember(token, mid, ch) {
    const n = await this._need(token, ["owner", "admin"]);
    if (n.error) return n;
    const t = this._row(String(mid || ""));
    if (!t) return { error: "없는 사람입니다.", status: 404 };
    if (t.role === "owner") {
      if (n.m.role === "owner" && ch && ch.unlock && Object.keys(ch).length === 1) {   // 남이 틀린 비밀번호로 잠가 둔 것 풀기
        this.ctx.storage.sql.exec("UPDATE members SET fails = 0, lock_until = 0 WHERE id = ?", t.id);
        this._log(n.m, "회원 바꾸기", t.name, "잠금 풀기");
        return { ok: true, member: this._pub(this._row(t.id)) };
      }
      return { error: "만든 사람의 계정은 바꿀 수 없습니다.", status: 403 };
    }
    if (n.m.role === "admin" && t.role !== "surveyor") return { error: "부관리자는 조사자만 관리할 수 있습니다.", status: 403 };
    ch = ch || {};
    // 먼저 모두 확인하고(하나라도 틀리면 아무것도 바꾸지 않는다) 한꺼번에 적용한다
    let role = t.role;
    if (ch.role !== undefined) {
      if (n.m.role !== "owner") return { error: "역할은 만든 사람만 바꿀 수 있습니다.", status: 403 };
      if (!["admin", "surveyor"].includes(ch.role)) return { error: "역할이 맞지 않습니다.", status: 400 };
      if (ch.role !== t.role && ch.secret === undefined) return { error: "역할을 바꿀 때는 새 " + (ch.role === "surveyor" ? "PIN" : "비밀번호") + "도 정해 주세요.", status: 400 };
      role = ch.role;
    }
    if (ch.status !== undefined && !["active", "suspended"].includes(ch.status)) return { error: "상태가 맞지 않습니다.", status: 400 };
    if (ch.secret !== undefined) { const bad = this._checkSecret(role, ch.secret); if (bad) return { error: bad, status: 400 }; }
    let assign;
    if (ch.assign !== undefined) {
      const a = ch.assign;
      if (a === null || a === "") assign = null;
      else if (typeof a === "object") {
        const from = String(a.from || ""), to = String(a.to || "");
        if ((from && !DATE_RE.test(from)) || (to && !DATE_RE.test(to))) return { error: "배정 기간은 YYYY-MM-DD 로 적어 주세요.", status: 400 };
        if (from && to && from > to) return { error: "배정 기간의 시작이 끝보다 늦습니다.", status: 400 };
        assign = { zones: cleanText(a.zones, 200), from, to, note: cleanText(a.note, 200) };
        if (!assign.zones && !from && !to && !assign.note) assign = null;
      } else return { error: "배정 형식이 맞지 않습니다.", status: 400 };
    }
    let salt = null, hash = null;
    if (ch.secret !== undefined) { salt = randomId(16); hash = await secretHash(ch.secret, salt); }
    const q = (sql, ...a) => this.ctx.storage.sql.exec(sql, ...a);
    this.ctx.storage.transactionSync(() => {
      if (role !== t.role) q("UPDATE members SET role = ? WHERE id = ?", role, t.id);
      if (ch.status !== undefined) q("UPDATE members SET status = ? WHERE id = ?", ch.status, t.id);
      if (hash) q("UPDATE members SET salt = ?, hash = ?, fails = 0, lock_until = 0 WHERE id = ?", salt, hash, t.id);
      if (ch.unlock) q("UPDATE members SET fails = 0, lock_until = 0 WHERE id = ?", t.id);
      if (hash) q("UPDATE members SET must_change = 0 WHERE id = ?", t.id);
      if (assign !== undefined) q("UPDATE members SET assign_json = ? WHERE id = ?", assign ? JSON.stringify(assign) : null, t.id);
      if (ch.org !== undefined) q("UPDATE members SET org = ? WHERE id = ?", cleanText(ch.org, 60), t.id);
      if (ch.license !== undefined) q("UPDATE members SET license = ? WHERE id = ?", cleanText(ch.license, 40), t.id);
      // 역할이 바뀌거나, 정지했거나, PIN 을 새로 정하면(잃어버린 기기) 그 사람의 로그인을 모두 끊는다
      if (role !== t.role || ch.status === "suspended" || hash) q("DELETE FROM sessions WHERE member_id = ?", t.id);
    });
    const did = [];
    if (role !== t.role) did.push("역할 → " + ROLE_KO[role]);
    if (ch.status !== undefined && ch.status !== t.status) did.push(ch.status === "suspended" ? "중지" : "다시 허용");
    if (hash) did.push(t.role === "surveyor" && role === "surveyor" ? "PIN 새로 정함" : "비밀번호 새로 정함");
    if (ch.unlock) did.push("잠금 풀기");
    if (assign !== undefined) did.push(assign ? "배정: " + [assign.zones, assign.from || assign.to ? (assign.from || "") + "~" + (assign.to || "") : "", assign.note].filter(Boolean).join(" · ") : "배정 지움");
    if (ch.org !== undefined || ch.license !== undefined) did.push("소속·자격번호");
    if (did.length) this._log(n.m, "회원 바꾸기", t.name, did.join(", "));
    return { ok: true, member: this._pub(this._row(t.id)) };
  }

  /** 부관리자 초대 코드(owner) — 한 번 쓰고, 7일 뒤 끝. 코드는 이 응답에만 있다. */
  async invite(token) {
    const n = await this._need(token, ["owner"]);
    if (n.error) return n;
    const code = randomId(12);
    this.ctx.storage.sql.exec("INSERT INTO invites (ch, role, created, expires) VALUES (?, 'admin', ?, ?)", await sha256b64(code), new Date().toISOString(), Date.now() + 7 * 86400000);
    this._log(n.m, "부관리자 초대 코드 만듦", "", "7일");
    return { code, expires: new Date(Date.now() + 7 * 86400000).toISOString() };
  }

  /** 프로젝트 설정(관리자) — {join_open, members_only, rotate_join, title}. members_only 는 프로젝트의 모든 양식에 알린다. */
  async settings(token, s) {
    const n = await this._need(token, ["owner", "admin"]);
    if (n.error) return n;
    s = s || {};
    for (const k of ["start", "end"]) if (s[k] !== undefined && s[k] !== "" && !DATE_RE.test(String(s[k]))) return { error: "조사 기간은 YYYY-MM-DD 로 적어 주세요.", status: 400 };
    const st = s.start !== undefined ? String(s.start) : (this._meta("start") || ""), en = s.end !== undefined ? String(s.end) : (this._meta("end") || "");
    if (st && en && st > en) return { error: "조사 기간의 시작이 끝보다 늦습니다.", status: 400 };
    if (s.goal !== undefined && !(Number.isInteger(Number(s.goal)) && Number(s.goal) >= 0 && Number(s.goal) <= 1e7)) return { error: "목표 건수는 0 이상의 정수로 적어 주세요.", status: 400 };
    const did = [];
    if (s.title !== undefined) { const t = String(s.title).replace(/[\u0000-\u001f<>]/g, "").trim().slice(0, 80); if (t) { this._setMeta("title", t); did.push("이름 " + t); } }
    if (s.goal !== undefined) { this._setMeta("goal", String(Number(s.goal))); did.push("목표 " + Number(s.goal) + "건"); }
    if (s.start !== undefined || s.end !== undefined) {
      this._setMeta("start", st); this._setMeta("end", en); did.push("기간 " + (st || "…") + " ~ " + (en || "…"));
      if (this._meta("auto_closed") && (!en || Date.now() < Date.parse(en + "T15:00:00Z"))) {   // 기간을 늘림 — 끝나서 닫았던 양식을 다시 연다
        let shut = []; try { shut = JSON.parse(this._meta("auto_closed") || "[]"); } catch (e) {}
        const keys = new Map(this.ctx.storage.sql.exec("SELECT form_id, admin_key FROM forms").toArray().map((f) => [f.form_id, f.admin_key]));
        let n = 0;
        for (const fid of shut) { if (!keys.has(fid)) continue; try { const r = await this.env.FORMS.getByName(fid).setClosed(keys.get(fid), false); if (!r.error) n++; } catch (e) {} }
        this._setMeta("auto_closed", ""); this._setMeta("ended_done", "");
        if (n) did.push("끝나서 닫았던 양식 " + n + "개 다시 엶");
      }
      // 끝나는 날 다음 날 0시(한국 시각)에 프로젝트 양식의 입력을 닫는다
      if (en) await this.ctx.storage.setAlarm(Math.max(Date.now() + 1000, Date.parse(en + "T15:00:00Z")));
      else await this.ctx.storage.deleteAlarm();
    }
    if (s.join_open !== undefined) did.push(s.join_open ? "가입 받기" : "가입 닫기");
    if (s.members_only !== undefined) did.push(s.members_only ? "회원만 보내기 켬" : "회원만 보내기 끔");
    if (s.rotate_join) did.push("가입 링크 새로 만듦");
    if (s.notice !== undefined) did.push(String(s.notice || "").trim() ? "공지 올림" : "공지 내림");
    if (s.join_open !== undefined) this._setMeta("join_open", s.join_open ? "1" : "0");
    if (s.rotate_join) this._setMeta("join_code", randomId(8));
    const failed = [];
    if (s.members_only !== undefined) {
      this._setMeta("members_only", s.members_only ? "1" : "0");
      for (const f of this.ctx.storage.sql.exec("SELECT form_id, admin_key FROM forms").toArray()) {
        const r = await this.env.FORMS.getByName(f.form_id).setProject(f.admin_key, this._meta("pid"), !!s.members_only);
        if (r.error) failed.push(f.form_id);
      }
    }
    if (s.notice !== undefined) {
      const text = String(s.notice || "").replace(/[\u0000-\u0008\u000b-\u001f]/g, "").trim().slice(0, 1000), at = text ? new Date().toISOString() : "";
      this._setMeta("notice", text); this._setMeta("notice_at", at);
      for (const f of this.ctx.storage.sql.exec("SELECT form_id, admin_key FROM forms").toArray()) {
        try { const r = await this.env.FORMS.getByName(f.form_id).setNotice(f.admin_key, text, at); if (r.error) failed.push(f.form_id); } catch (e) { failed.push(f.form_id); }
      }
    }
    if (did.length) this._log(n.m, "설정", "", did.join(", "));
    return { ok: true, project: this._info(), join_code: this._meta("join_code"), failed };
  }

  /** 조사 기간이 끝남(알람) — 프로젝트 양식의 입력을 모두 닫는다(닫기 전에 써 둔 기록은 양식이 7일 더 받음). */
  async alarm() {
    const en = this._meta("end");
    if (!en || this._meta("ended_done") === en) return;
    if (Date.now() < Date.parse(en + "T15:00:00Z")) { await this.ctx.storage.setAlarm(Date.parse(en + "T15:00:00Z")); return; }
    let n = 0, fail = 0;
    let shut = []; try { shut = JSON.parse(this._meta("auto_closed") || "[]"); } catch (e) {}
    for (const f of this.ctx.storage.sql.exec("SELECT form_id, admin_key FROM forms").toArray()) {
      if (shut.includes(f.form_id)) continue;
      try { const r = await this.env.FORMS.getByName(f.form_id).setClosed(f.admin_key, true); if (!r.error) { n++; shut.push(f.form_id); } else fail++; } catch (e) { fail++; }
    }
    this._setMeta("auto_closed", JSON.stringify(shut));      // 기간을 늘리면 이 양식들을 다시 연다
    if (fail) { await this.ctx.storage.setAlarm(Date.now() + 5 * 60000); return; }   // 닫지 못한 양식 — 5분 뒤 다시
    this._setMeta("ended_done", en);
    this._log(null, "조사 기간 끝", "", "양식 " + shut.length + "개 입력 닫음");
  }

  /** 만든 사람 넘기기(owner) — 활동 중인 부관리자에게. 넘긴 사람은 부관리자가 된다. */
  async transfer(token, mid) {
    const n = await this._need(token, ["owner"]);
    if (n.error) return n;
    const t = this._row(String(mid || ""));
    if (!t || t.role !== "admin" || t.status !== "active") return { error: "활동 중인 부관리자에게만 넘길 수 있습니다.", status: 400 };
    this.ctx.storage.transactionSync(() => {
      this.ctx.storage.sql.exec("UPDATE members SET role = 'owner' WHERE id = ?", t.id);
      this.ctx.storage.sql.exec("UPDATE members SET role = 'admin' WHERE id = ?", n.m.id);
      this._setMeta("owner", t.id);
    });
    this._log(n.m, "만든 사람 넘기기", t.name, n.m.name + " → 부관리자");
    return { ok: true, member: this._pub(this._row(n.m.id)) };
  }

  /** 활동 기록(관리자) — 최근부터 100건씩. before: 이 번호보다 앞의 것. */
  async audit(token, before) {
    const n = await this._need(token, ["owner", "admin"]);
    if (n.error) return n;
    const b = Number(before) > 0 ? Number(before) : 1e15;
    return { items: this.ctx.storage.sql.exec("SELECT seq, at, actor, action, target, detail FROM audit WHERE seq < ? ORDER BY seq DESC LIMIT 100", b).toArray() };
  }

  /** 조사자 일괄 등록(관리자) — [{name, org, license}] 를 조사자로 만들고 처음 PIN(6자리)을 이 응답에만 준다. 한 번에 5명(PIN 계산 시간). */
  async bulk(token, list) {
    const n = await this._need(token, ["owner", "admin"]);
    if (n.error) return n;
    if (!Array.isArray(list) || !list.length || list.length > 5) return { error: "한 번에 1~5명씩 보내 주세요.", status: 400 };
    const created = [], skipped = [];
    for (const x of list) {
      const pin = String(100000 + (crypto.getRandomValues(new Uint32Array(1))[0] % 900000));
      const r = await this._newMember(x && x.name, "surveyor", pin, { org: x && x.org, license: x && x.license, must_change: true });
      if (r.error) { skipped.push({ name: cleanName(x && x.name), reason: r.error }); continue; }
      created.push({ id: r.member.id, name: r.member.name, org: r.member.org || "", license: r.member.license || "", pin });
    }
    if (created.length) this._log(n.m, "조사자 일괄 등록", created.map((c) => c.name).join(", "), created.length + "명");
    return { created, skipped };
  }

  /** 양식 넣기(관리자) — 관리 키가 맞는지 양식에게 확인받고 맡아 둔다. */
  async addForm(token, fid, adminKey, title) {
    const n = await this._need(token, ["owner", "admin"]);
    if (n.error) return n;
    if (!/^[a-z0-9]{6,32}$/.test(fid || "")) return { error: "양식 id 가 맞지 않습니다.", status: 400 };
    const pid = this._meta("pid");
    const r = await this.env.FORMS.getByName(fid).setProject(String(adminKey || ""), pid, this._meta("members_only") === "1");
    if (r.error) return r;
    this.ctx.storage.sql.exec("INSERT OR REPLACE INTO forms (form_id, title, write_key, admin_key, added) VALUES (?, ?, ?, ?, ?)",
      fid, String(title || r.title || fid).slice(0, 120), r.write_key, String(adminKey), new Date().toISOString());
    if (this._meta("notice")) { try { await this.env.FORMS.getByName(fid).setNotice(String(adminKey), this._meta("notice"), this._meta("notice_at") || ""); } catch (e) {} }
    if (this._info().ended) {                // 조사 기간이 끝난 프로젝트 — 넣은 양식도 닫는다
      try { await this.env.FORMS.getByName(fid).setClosed(String(adminKey), true); } catch (e) {}
      let shut = []; try { shut = JSON.parse(this._meta("auto_closed") || "[]"); } catch (e) {}
      if (!shut.includes(fid)) { shut.push(fid); this._setMeta("auto_closed", JSON.stringify(shut)); }
    }
    this._log(n.m, "양식 넣기", String(title || r.title || fid).slice(0, 80), "");
    return { ok: true, form: { id: fid, write_key: r.write_key } };
  }

  /** 양식이 지워졌을 때(양식 쪽에서 부름) — 목록·맡긴 파일만 지운다. */
  dropForm(fid) {
    this.ctx.storage.sql.exec("DELETE FROM forms WHERE form_id = ?", fid);
    this.ctx.storage.sql.exec("DELETE FROM files WHERE form_id = ?", fid);
    return { ok: true };
  }

  async removeForm(token, fid) {
    const n = await this._need(token, ["owner", "admin"]);
    if (n.error) return n;
    const f = this.ctx.storage.sql.exec("SELECT admin_key FROM forms WHERE form_id = ?", fid).toArray()[0];
    if (!f) return { error: "이 프로젝트의 양식이 아닙니다.", status: 404 };
    await this.env.FORMS.getByName(fid).setProject(f.admin_key, "", false);
    try { await this.env.FORMS.getByName(fid).setNotice(f.admin_key, "", ""); } catch (e) {}
    const ft = this.ctx.storage.sql.exec("SELECT title FROM forms WHERE form_id = ?", fid).toArray()[0];
    this._log(n.m, "양식 빼기", ft ? ft.title : fid, "");
    this.ctx.storage.sql.exec("DELETE FROM forms WHERE form_id = ?", fid);
    this.ctx.storage.sql.exec("DELETE FROM files WHERE form_id = ?", fid);
    return { ok: true };
  }

  /** 관리자: 양식 목록(관리 키는 주지 않는다 — 기록은 세션으로 가져간다) + 맡겨 둔 파일 이름. */
  async forms(token) {
    const n = await this._need(token, ["owner", "admin"]);
    if (n.error) return n;
    const files = new Map();
    for (const r of this.ctx.storage.sql.exec("SELECT form_id, name, SUM(length(data)) AS size FROM files GROUP BY form_id, name").toArray()) {
      if (!files.has(r.form_id)) files.set(r.form_id, []);
      files.get(r.form_id).push({ name: r.name, size: r.size });
    }
    return { forms: this.ctx.storage.sql.exec("SELECT form_id, title, write_key, added FROM forms ORDER BY added").toArray()
      .map((f) => ({ id: f.form_id, title: f.title, write_key: f.write_key, added: f.added, files: files.get(f.form_id) || [] })) };
  }

  /** 양식 파일 맡기기(관리자) — 다른 PC 의 관리자가 엑셀·PDF 를 만들 수 있게 템플릿·조사표 PDF 를 둔다(1.5MB 조각). */
  async putFile(token, fid, name, mime, buf) {
    const n = await this._need(token, ["owner", "admin"]);
    if (n.error) return n;
    if (!this.ctx.storage.sql.exec("SELECT 1 FROM forms WHERE form_id = ?", fid).toArray().length) return { error: "이 프로젝트의 양식이 아닙니다.", status: 404 };
    if (!/^[A-Za-z0-9._-]{1,40}$/.test(name || "")) return { error: "파일 이름이 맞지 않습니다.", status: 400 };
    this.ctx.storage.sql.exec("DELETE FROM files WHERE form_id = ? AND name = ?", fid, name);
    const CH = 1500 * 1024, u = new Uint8Array(buf);
    for (let i = 0, p = 0; i < u.byteLength || p === 0; i += CH, p++) {
      this.ctx.storage.sql.exec("INSERT INTO files (form_id, name, part, mime, data) VALUES (?, ?, ?, ?, ?)", fid, name, p, mime, u.slice(i, i + CH).buffer);
      if (i + CH >= u.byteLength) break;
    }
    return { ok: true, size: u.byteLength };
  }

  async getFile(token, fid, name) {
    const n = await this._need(token, ["owner", "admin"]);
    if (n.error) return n;
    const parts = this.ctx.storage.sql.exec("SELECT mime, data FROM files WHERE form_id = ? AND name = ? ORDER BY part", fid, name).toArray();
    if (!parts.length) return { error: "맡겨 둔 파일이 없습니다.", status: 404 };
    const total = parts.reduce((a, p) => a + p.data.byteLength, 0), out = new Uint8Array(total);
    let o = 0; for (const p of parts) { out.set(new Uint8Array(p.data), o); o += p.data.byteLength; }
    return { mime: parts[0].mime, data: out.buffer };
  }

  /** 양식 API 가 묻는다: 이 세션이 이 양식의 관리자인가 → 맡아 둔 관리 키(아니면 ""). */
  async adminKeyFor(token, fid) {
    const m = await this._who(token);
    if (!m || (m.role !== "owner" && m.role !== "admin")) return "";
    const f = this.ctx.storage.sql.exec("SELECT admin_key FROM forms WHERE form_id = ?", fid).toArray()[0];
    return f ? f.admin_key : "";
  }

  /** 양식 API 가 묻는다: 이 세션이 이 양식에 기록을 보낼 수 있는 회원인가 → {id, name, role}. */
  async memberFor(token, fid) {
    const m = await this._who(token);
    if (!m) return { error: "프로젝트 로그인이 끊겼습니다 — 다시 로그인해 주세요.", status: 401 };
    if (!this.ctx.storage.sql.exec("SELECT 1 FROM forms WHERE form_id = ?", fid).toArray().length) return { error: "이 프로젝트의 양식이 아닙니다.", status: 403 };
    return { id: m.id, name: m.name, role: m.role, org: m.org || "", license: m.license || "" };
  }

  /** 프로젝트 지우기(owner) — 양식은 남기고(기록은 양식에) 프로젝트 연결만 푼다. */
  async destroy(token) {
    const n = await this._need(token, ["owner"]);
    if (n.error) return n;
    for (const f of this.ctx.storage.sql.exec("SELECT form_id, admin_key FROM forms").toArray()) {
      try { await this.env.FORMS.getByName(f.form_id).setProject(f.admin_key, "", false); } catch (e) {}
      try { await this.env.FORMS.getByName(f.form_id).setNotice(f.admin_key, "", ""); } catch (e) {}
    }
    await this.ctx.storage.deleteAlarm();
    await this.ctx.storage.deleteAll();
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
      if (path === "/api/projects" && request.method === "POST") return await createProject(request, env, url);
      if ((m = /^\/api\/projects\/([a-z0-9]{6,32})(?:\/(.*))?$/.exec(path))) return await projectApi(request, env, m[1], m[2] || "", url);
      if ((m = /^\/p\/([a-z0-9]{6,32})\/?$/.exec(path))) return portalPage(m[1]);
      if (path === "/f/sw.js") {                // 신호 없는 현장에서도 양식을 다시 열게 — 입력 페이지·쪽 그림을 기기에 보관
        return new Response(SW_SCRIPT, { headers: { "content-type": "text/javascript; charset=utf-8", "cache-control": "no-cache", "x-content-type-options": "nosniff" } });
      }
      if (path === "/edu/video.mp4" && (request.method === "GET" || request.method === "HEAD")) return await eduVideo(request);
      if (path === "/f/icon.svg") return new Response(ICON_SVG, { headers: { "content-type": "image/svg+xml", "cache-control": "public, max-age=604800" } });
      if ((m = /^\/f\/([a-z0-9]{6,32})\/manifest$/.exec(path))) return await formManifest(env, m[1], url);
      if ((m = /^\/f\/([a-z0-9]{6,32})\/?$/.exec(path))) return await formPage(env, m[1], url);
      if ((m = /^\/api\/forms\/([a-z0-9]{6,32})(?:\/(.*))?$/.exec(path))) return await formApi(request, env, m[1], m[2] || "", url);
    } catch (e) {
      return bad("서버 오류: " + (e && e.message ? e.message : String(e)), 500);
    }
    return new Response("Not found", { status: 404 });
  },
};

// 교육 영상(통합편) — 정적 파일 한도(25MiB)를 넘어 GitHub 릴리스 'edu-video' 에 두고 여기서 이어 준다.
// GitHub 은 application/octet-stream 으로 내보내므로 video/mp4 로 바꾸고, 구간 요청(Range)은 그대로 넘겨 앞뒤로 옮겨 볼 수 있게 한다.
const EDU_VIDEO = "https://github.com/circloser/fieldsurveyauto/releases/download/edu-video/autodata_edu_full.mp4";
async function eduVideo(request) {
  const h = {};
  const range = request.headers.get("range");
  if (range && /^bytes=\d*-\d*$/.test(range)) h.range = range;
  const r = await fetch(EDU_VIDEO, { method: request.method, headers: h, redirect: "follow" });
  if (r.status !== 200 && r.status !== 206) return new Response("교육 영상을 가져오지 못했습니다.", { status: 502 });
  const out = new Headers({ "content-type": "video/mp4", "cache-control": "public, max-age=3600", "x-content-type-options": "nosniff", "accept-ranges": "bytes" });
  for (const k of ["content-length", "content-range", "etag", "last-modified"]) { const v = r.headers.get(k); if (v) out.set(k, v); }
  return new Response(request.method === "HEAD" ? null : r.body, { status: r.status, headers: out });
}

async function createForm(request, env, url) {
  const local = /^(localhost|127\.0\.0\.1|\[::1\])$/.test(url.hostname);   // 이 PC 의 wrangler dev(시험)만 키 없이
  if (!env.PUBLISH_KEY && !local) return bad("양식 만들기 키가 설정되지 않은 서버입니다(관리자: PUBLISH_KEY 비밀 값).", 403);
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

/** 'ps.<프로젝트>.<세션>' — 다른 PC 의 관리자가 관리 키 대신 쓰는 값 → 프로젝트가 맡아 둔 관리 키(아니면 ""). */
async function projectAdminKey(env, fid, v) {
  const m = /^ps\.([a-z0-9]{6,32})\.([a-z0-9]{20,64})$/.exec(v || "");
  if (!m) return v;
  return await env.PROJECTS.getByName(m[1]).adminKeyFor(m[2], fid);
}

/** 휴대전화·포털의 회원 표시 'x-member: <프로젝트>.<세션>' → 그 양식이 그 프로젝트의 것일 때 회원 {id, name, role}. 없으면 null. */
async function memberOf(env, stub, fid, request) {
  const v = request.headers.get("x-member") || "";
  if (!v) return null;
  const m = /^([a-z0-9]{6,32})\.([a-z0-9]{20,64})$/.exec(v);
  if (!m) return { error: "프로젝트 로그인 정보가 맞지 않습니다 — 다시 로그인해 주세요.", status: 401 };
  if ((await stub.projectOf()) !== m[1]) return { error: "이 양식은 그 프로젝트의 양식이 아닙니다.", status: 403 };
  return await env.PROJECTS.getByName(m[1]).memberFor(m[2], fid);
}

/** 프로젝트 만들기 — 양식 만들기와 같은 키(PUBLISH_KEY: 이 서버를 쓰는 기관의 도우미만). */
async function createProject(request, env, url) {
  const local = /^(localhost|127\.0\.0\.1|\[::1\])$/.test(url.hostname);
  if (!env.PUBLISH_KEY && !local) return bad("만들기 키가 설정되지 않은 서버입니다(관리자: PUBLISH_KEY 비밀 값).", 403);
  if (env.PUBLISH_KEY && !timingSafeEqual(request.headers.get("x-publish-key") || "", env.PUBLISH_KEY)) return bad("만들기 키가 맞지 않습니다.", 403);
  let b;
  try { b = await request.json(); } catch (e) { return bad("JSON 본문이 필요합니다."); }
  b = b || {};
  const pid = randomId(10);
  const r = await env.PROJECTS.getByName(pid).init(pid, b.title, b.name, b.password, request.headers.get("user-agent"));
  if (r.error) return bad(r.error, r.status);
  return json(Object.assign({ id: pid, portal: `${url.origin}/p/${pid}`, join_url: `${url.origin}/p/${pid}?j=${r.join_code}` }, r), 201);
}

async function projectApi(request, env, pid, rest, url) {
  const stub = env.PROJECTS.getByName(pid);
  const token = request.headers.get("x-session") || "";
  const ua = request.headers.get("user-agent") || "";
  const method = request.method;
  let m;
  const body = async () => {
    if (Number(request.headers.get("content-length") || 0) > 64 * 1024) return null;
    try { return (await request.json()) || {}; } catch (e) { return {}; }
  };
  const out = (r, ok = 200) => (r && r.error ? bad(r.error, r.status) : json(r, ok));
  if (rest === "" && method === "GET") return out(await stub.info(url.searchParams.get("j") || ""));
  if (rest === "login" && method === "POST") { const b = await body(); if (!b) return bad("너무 큽니다.", 413); return out(await stub.login(b.name, b.secret, ua)); }
  if (rest === "join" && method === "POST") { const b = await body(); if (!b) return bad("너무 큽니다.", 413); return out(await stub.join(b.code, b.name, b.pin, ua, b.org), 201); }
  if (rest === "accept" && method === "POST") { const b = await body(); if (!b) return bad("너무 큽니다.", 413); return out(await stub.accept(b.code, b.name, b.password, ua), 201); }
  if (rest === "logout" && method === "POST") return out(await stub.logout(token));
  if (rest === "me" && method === "GET") {
    const r = await stub.me(token);
    if (r.error) return bad(r.error, r.status);
    r.portal = `${url.origin}/p/${pid}`;
    if (r.join_code) r.join_url = `${url.origin}/p/${pid}?j=${r.join_code}`;
    r.forms = r.forms.map((f) => Object.assign(f, { url: `${url.origin}/f/${f.id}?k=${f.write_key}` }));
    return json(r);
  }
  if (rest === "secret" && method === "POST") { const b = await body(); return out(await stub.changeSecret(token, b && b.old, b && b.new)); }
  if (rest === "members" && method === "GET") return out(await stub.members(token));
  if ((m = /^members\/([a-z0-9]{8,32})$/.exec(rest)) && method === "POST") { const b = await body(); return out(await stub.setMember(token, m[1], b)); }
  if (rest === "invite" && method === "POST") return out(await stub.invite(token));
  if (rest === "transfer" && method === "POST") { const b = await body(); return out(await stub.transfer(token, b && b.member_id)); }
  if (rest === "audit" && method === "GET") return out(await stub.audit(token, url.searchParams.get("before") || 0));
  if (rest === "members/bulk" && method === "POST") { const b = await body(); if (!b) return bad("너무 큽니다.", 413); return out(await stub.bulk(token, b.members)); }
  if (rest === "settings" && method === "POST") {
    const r = await stub.settings(token, await body());
    if (r.error) return bad(r.error, r.status);
    r.join_url = `${url.origin}/p/${pid}?j=${r.join_code}`;
    return json(r);
  }
  if (rest === "forms" && method === "GET") return out(await stub.forms(token));
  if (rest === "forms" && method === "POST") { const b = (await body()) || {}; return out(await stub.addForm(token, String(b.form_id || ""), b.admin_key, b.title)); }
  if ((m = /^forms\/([a-z0-9]{6,32})$/.exec(rest)) && method === "DELETE") return out(await stub.removeForm(token, m[1]));
  if ((m = /^forms\/([a-z0-9]{6,32})\/files\/([A-Za-z0-9._-]{1,40})$/.exec(rest))) {
    if (method === "PUT") {
      const len = Number(request.headers.get("content-length") || 0);
      if (!len || len > 20 * 1024 * 1024) return bad("파일이 비었거나 너무 큽니다(20MB 까지).", 413);
      const buf = await request.arrayBuffer();
      const mime = (request.headers.get("content-type") || "application/octet-stream").split(";")[0].trim().slice(0, 60);
      return out(await stub.putFile(token, m[1], m[2], mime, buf));
    }
    if (method === "GET") {
      const r = await stub.getFile(token, m[1], m[2]);
      if (r.error) return bad(r.error, r.status);
      return new Response(r.data, { headers: { "content-type": r.mime, "cache-control": "no-store", "x-content-type-options": "nosniff" } });
    }
  }
  if (rest === "" && method === "DELETE") return out(await stub.destroy(token));
  return bad("없는 주소입니다.", 404);
}

async function formApi(request, env, id, rest, url) {
  let m;
  const stub = env.FORMS.getByName(id);
  const rawAdmin = request.headers.get("x-admin-key") || url.searchParams.get("admin") || "";
  const viaProject = rawAdmin.startsWith("ps.");
  // 프로젝트 세션으로 온 관리자(다른 PC)는 양식 지우기·웹에서 비우기·사진 지우기를 못 한다 — 다른 PC 가 아직 못 받은 기록·사진이 웹에서 사라지지 않게
  if (viaProject && ((rest === "" && request.method === "DELETE") || rest === "archive" || rest === "photos/release"
                     || (/^sheets\//.test(rest) && request.method === "DELETE")))
    return bad("이 일은 양식을 만든 PC 에서만 할 수 있습니다(다른 관리자가 아직 받지 못한 기록·사진이 있을 수 있습니다).", 403);
  const adminKey = await projectAdminKey(env, id, rawAdmin);
  const writeKey = request.headers.get("x-write-key") || url.searchParams.get("k") || "";
  const tKey = request.headers.get("x-transcribe-key") || url.searchParams.get("t") || "";   // 옮겨 적기 링크(종이 원본)
  if (rest === "" && request.method === "GET") {              // 입력 페이지가 쓰는 공개 정의
    const r = await stub.getPublic(writeKey);
    return r.error ? bad(r.error, r.status) : json(r);
  }
  if (rest === "entries" && request.method === "POST") {      // 현장 기록 보내기
    const len = Number(request.headers.get("content-length") || 0);
    if (len > MAX_ENTRY_JSON) return bad("기록이 너무 큽니다(사진을 줄여 주세요).", 413);
    let entry;
    try { entry = await request.json(); } catch (e) { return bad("JSON 본문이 필요합니다."); }
    const mem = await memberOf(env, stub, id, request);
    if (mem && mem.error) return json({ error: mem.error, login: true }, mem.status);
    const r = await stub.submit(writeKey, entry || {}, tKey, mem);
    return r.error ? json({ error: r.error, login: !!r.login }, r.status) : json(r, r.duplicate ? 200 : 201);
  }
  if (rest === "mine" && request.method === "GET") {          // 회원: 내 기록(포털·고치기)
    const mem = await memberOf(env, stub, id, request);
    if (!mem) return bad("프로젝트에 로그인해 주세요.", 401);
    if (mem.error) return bad(mem.error, mem.status);
    const r = await stub.mine(mem.id, (url.searchParams.get("entry") || "").slice(0, 64));
    return r.error ? bad(r.error, r.status) : json(r);
  }
  if ((m = /^myphotos\/([A-Za-z0-9_-]{8,64})\/(.{1,200})$/.exec(rest)) && request.method === "GET") {
    const mem = await memberOf(env, stub, id, request);
    if (!mem) return bad("프로젝트에 로그인해 주세요.", 401);
    if (mem.error) return bad(mem.error, mem.status);
    const r = await stub.myPhoto(mem.id, m[1], decodeURIComponent(m[2]));
    if (r.error) return bad(r.error, r.status);
    return new Response(r.data, { headers: { "content-type": r.mime, "cache-control": "private, max-age=3600", "x-content-type-options": "nosniff" } });
  }
  if (rest === "reviews" && request.method === "POST") {       // 검수(보완 요청·승인) — 조사자 '내 기록'에 보인다
    if (Number(request.headers.get("content-length") || 0) > 512 * 1024) return bad("너무 큽니다.", 413);
    let b; try { b = await request.json(); } catch (e) { return bad("JSON 본문이 필요합니다."); }
    const r = await stub.setReview(adminKey, b && b.items);
    return r.error ? bad(r.error, r.status) : json(r);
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
  if (rest === "sheets" && request.method === "POST") {        // 도우미가 종이 원본 한 벌 올리기
    const len = Number(request.headers.get("content-length") || 0);
    if (len > MAX_SHEET_JSON) return bad("원본이 너무 큽니다.", 413);
    let body;
    try { body = await request.json(); } catch (e) { return bad("JSON 본문이 필요합니다."); }
    const r = await stub.addSheet(adminKey, body || {});
    return r.error ? bad(r.error, r.status) : json(r, 201);
  }
  if (rest === "sheets" && request.method === "GET") {          // 원본 목록(옮겨 적기 링크·도우미)
    const r = await stub.listSheets(writeKey, tKey, adminKey);
    return r.error ? bad(r.error, r.status) : json(r);
  }
  if ((m = /^sheets\/([a-z0-9]{8,32})$/.exec(rest)) && request.method === "GET") {
    const r = await stub.getSheet(writeKey, tKey, adminKey, m[1]);
    return r.error ? bad(r.error, r.status) : json(r);
  }
  if ((m = /^sheets\/([a-z0-9]{8,32})$/.exec(rest)) && request.method === "DELETE") {
    const r = await stub.deleteSheet(adminKey, m[1]);
    return r.error ? bad(r.error, r.status) : json(r);
  }
  if ((m = /^sheets\/([a-z0-9]{8,32})\/pages\/(\d{1,3})$/.exec(rest)) && request.method === "GET") {
    const r = await stub.getSheetPage(writeKey, tKey, adminKey, m[1], Number(m[2]));
    if (r.error) return bad(r.error, r.status);
    return new Response(r.data, { headers: { "content-type": r.mime, "cache-control": "private, max-age=3600", "x-content-type-options": "nosniff" } });
  }
  if ((rest === "zones" || rest === "species" || rest === "revoke") && request.method === "POST") {   // 도우미: 조사구역·종 목록·조사자 링크 취소
    if (Number(request.headers.get("content-length") || 0) > 2 * 1024 * 1024) return bad("너무 큽니다.", 413);
    let body;
    try { body = await request.json(); } catch (e) { return bad("JSON 본문이 필요합니다."); }
    body = body || {};
    const r = rest === "zones" ? await stub.setZones(adminKey, body.zones) : (rest === "species" ? await stub.setSpecies(adminKey, body.species) : await stub.revoke(adminKey, body.sid, body.exp));
    return r.error ? bad(r.error, r.status) : json(r);
  }
  if (rest === "species" && request.method === "GET") {        // 입력 화면: 종 목록(국명·학명)
    const r = await stub.getSpecies(writeKey);
    return r.error ? bad(r.error, r.status) : json(r, 200, { "cache-control": "private, max-age=600" });
  }
  if (rest === "wx" && request.method === "GET") {             // 입력 화면: 그 자리·그 시각의 기상 관측(Open-Meteo 중계)
    const p = await stub.getPublic(writeKey);
    if (p.error) return bad(p.error, p.status);
    if (!p.definition.weather) return bad("이 양식은 기상 자동 입력을 쓰지 않습니다.", 403);
    return await weather(url.searchParams.get("lat"), url.searchParams.get("lon"), url.searchParams.get("at"));
  }
  if (rest === "caution" && request.method === "POST") {        // 주의 칸(전사 품질)
    let body;
    try { body = await request.json(); } catch (e) { return bad("JSON 본문이 필요합니다."); }
    const r = await stub.setCaution(adminKey, body && body.keys);
    return r.error ? bad(r.error, r.status) : json(r);
  }
  if (rest === "photos/release" && request.method === "POST") {   // 저장공간 절약: 도우미가 보관을 확인한 사진 지우기
    if (Number(request.headers.get("content-length") || 0) > 256 * 1024) return bad("너무 큽니다.", 413);
    let body;
    try { body = await request.json(); } catch (e) { return bad("JSON 본문이 필요합니다."); }
    const r = await stub.releasePhotos(adminKey, body && body.items);
    return r.error ? bad(r.error, r.status) : json(r);
  }
  if (rest === "archive" && request.method === "POST") {         // 웹에서 비우기(닫은 지 7일 지난 양식)
    const r = await stub.archive(adminKey);
    return r.error ? bad(r.error, r.status) : json(r);
  }
  if ((rest === "close" || rest === "open") && request.method === "POST") {
    const r = await stub.setClosed(adminKey, rest === "close");
    return r.error ? bad(r.error, r.status) : json(r);
  }
  if (rest === "" && request.method === "DELETE") {
    const pj = await stub.projectOf();
    const r = await stub.destroy(adminKey);
    if (!r.error && pj) { try { await env.PROJECTS.getByName(pj).dropForm(id); } catch (e) {} }   // 포털에 없는 양식이 남지 않게
    return r.error ? bad(r.error, r.status) : json(r);
  }
  return bad("없는 주소입니다.", 404);
}

// ---------------------------------------------------------------- 기상 관측(Open-Meteo, 열쇠 없이 쓰는 공개 기상 자료)
// at 이 없으면 지금, 있으면 그날 그 시각(한국 시각)의 시간별 관측. 85일보다 오래되면 과거 자료(archive) API.
// 답: {code: WMO 날씨 부호, temp: 기온 ℃, precip: 강수 mm, time, src}
async function weather(latS, lonS, at) {
  const lat = Number(latS), lon = Number(lonS);
  if (!isFinite(lat) || !isFinite(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180) return bad("위치가 올바르지 않습니다.");
  const q = "latitude=" + lat.toFixed(4) + "&longitude=" + lon.toFixed(4) + "&timezone=Asia%2FSeoul";
  let api, hour = null;
  const m = /^(\d{4}-\d{2}-\d{2})(?:[T ](\d{1,2}))?/.exec(at || "");
  if (m) {
    const days = (Date.now() - Date.parse(m[1] + "T00:00:00+09:00")) / 86400000;
    if (!(days > -2)) return bad("미래 날짜의 관측은 없습니다.");
    hour = m[2] !== undefined ? Number(m[2]) : 12;
    api = (days > 85 ? "https://archive-api.open-meteo.com/v1/archive?" : "https://api.open-meteo.com/v1/forecast?") + q
      + "&hourly=temperature_2m,precipitation,weather_code&start_date=" + m[1] + "&end_date=" + m[1];
  } else api = "https://api.open-meteo.com/v1/forecast?" + q + "&current=temperature_2m,precipitation,weather_code";
  const ac = new AbortController(), t = setTimeout(() => ac.abort(), 8000);
  try {
    const r = await fetch(api, { signal: ac.signal, headers: { "user-agent": "AutoData-forms" } });
    if (!r.ok) return bad("기상 자료를 받지 못했습니다(" + r.status + ").", 502);
    const d = await r.json();
    let out;
    if (hour === null) { const c = d.current || {}; out = { code: c.weather_code, temp: c.temperature_2m, precip: c.precipitation, time: c.time }; }
    else {
      const h = d.hourly || {}, i = (h.time || []).findIndex((x) => Number(String(x).slice(11, 13)) === hour);
      if (i < 0) return bad("그 시각의 기상 자료가 없습니다.", 404);
      out = { code: h.weather_code[i], temp: h.temperature_2m[i], precip: h.precipitation[i], time: h.time[i] };
    }
    return json(Object.assign(out, { src: "Open-Meteo" }), 200, { "cache-control": "private, max-age=900" });
  } catch (e) {
    return bad("기상 자료를 받지 못했습니다(" + (e && e.name === "AbortError" ? "시간 초과" : (e && e.message)) + ").", 502);
  } finally { clearTimeout(t); }
}

// ---------------------------------------------------------------- 현장 입력 페이지(휴대전화)
async function formPage(env, id, url) {
  const stub = env.FORMS.getByName(id);
  const r = await stub.getPublic(url.searchParams.get("k") || "");
  const headers = {
    "content-type": "text/html; charset=utf-8",
    "cache-control": "no-store",
    "content-security-policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; worker-src 'self'; child-src 'self'; manifest-src 'self'; form-action 'none'; base-uri 'none'",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "x-robots-tag": "noindex, nofollow",                  // 공유 링크 — 검색에 잡히지 않게
  };
  if (r.error) {
    return new Response(shellHtml("오토다타 입력 양식", `<div class="card"><h1>양식을 열 수 없습니다</h1><p>${escapeHtml(r.error)}</p><p class="muted">링크를 보낸 담당자에게 확인해 주세요.</p></div>`),
      { status: r.status || 400, headers });
  }
  const key = url.searchParams.get("k") || "";
  const t = (url.searchParams.get("t") || "").slice(0, 40);   // 옮겨 적기 링크(종이 원본 대조) — 키는 원본을 받을 때 서버가 확인
  const tok = (url.searchParams.get("p") || "").slice(0, 1400);   // 조사자 링크 — 서명을 확인한 프로필만 페이지에 준다
  let profile = null, profileErr = "";
  if (tok) { const v = await stub.profile(key, tok); if (v.p && !v.err) profile = v.p; else profileErr = v.err || ""; }
  const payload = JSON.stringify({ id, key, t, tok: profile ? tok : "", profile, profileErr, definition: r.definition, closed: r.closed,
                                   pages: r.pages || [], caution: r.caution || [], zones: r.zones || [], species: !!r.species,
                                   project: r.project || "", members_only: !!r.members_only, notice: r.notice || "", notice_at: r.notice_at || "" }).replace(/</g, "\\u003c");
  const head = `<link rel="manifest" href="/f/${id}/manifest?k=${encodeURIComponent(key)}"><meta name="theme-color" content="#1e2126">`;
  return new Response(shellHtml(r.definition.title || "오토다타 입력 양식", FORM_BODY, `window.__FORM__ = ${payload};` + XV_CORE + CTX_CORE + FORM_SCRIPT, FORM_VIEW, head), { headers });
}

/** 홈 화면에 추가(앱처럼 열기) — 이 양식 링크를 시작 주소로. 입력 키가 맞을 때만. */
async function formManifest(env, id, url) {
  const key = url.searchParams.get("k") || "";
  const r = await env.FORMS.getByName(id).getPublic(key);
  if (r.error) return bad(r.error, r.status);
  const title = String(r.definition.title || "오토다타 입력").slice(0, 60);
  return json({
    id: `/f/${id}`, name: title, short_name: title.slice(0, 12), start_url: `/f/${id}?k=${encodeURIComponent(key)}`, scope: "/f/",
    display: "standalone", background_color: "#e6e9e2", theme_color: "#1e2126", lang: "ko",
    icons: [{ src: "/f/icon.svg", sizes: "any", type: "image/svg+xml", purpose: "any" }],
  }, 200, { "content-type": "application/manifest+json; charset=utf-8" });
}

// ---------------------------------------------------------------- 프로젝트 포털(/p/<프로젝트>) — 조사자 가입·로그인·내 기록
function portalPage(pid) {
  const headers = {
    "content-type": "text/html; charset=utf-8", "cache-control": "no-store",
    "content-security-policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; form-action 'none'; base-uri 'none'",
    "x-content-type-options": "nosniff", "referrer-policy": "no-referrer", "x-robots-tag": "noindex, nofollow",
  };
  const payload = JSON.stringify({ pid }).replace(/</g, "\\u003c");
  return new Response(shellHtml("오토다타 조사 프로젝트", PORTAL_BODY, "window.__P__ = " + payload + ";" + PORTAL_SCRIPT), { headers });
}

const PORTAL_BODY = `
<style>
  input[type=password], input.pin { width:100%; font:inherit; font-size:16px; padding:11px 12px; border:1px solid var(--line); border-radius:10px; background:#fff; letter-spacing:.1em; }
  .pf { margin:0 0 10px; } .pf label { display:block; font-size:14px; font-weight:600; margin:0 0 4px; }
  .row { display:flex; gap:8px; flex-wrap:wrap; align-items:center; }
  .tabs { display:flex; gap:6px; margin:0 0 12px; } .tabs button { flex:1; }
  .ent { border-top:1px solid var(--line); padding:9px 0; display:flex; gap:8px; justify-content:space-between; align-items:flex-start; }
  .ent:first-child { border-top:none; }
  .ent .s { font-size:14px; } .ent .t { font-size:12px; color:var(--muted); }
  .ent .b { display:flex; gap:6px; flex-shrink:0; }
  .tagx { display:inline-block; font-size:11px; padding:1px 6px; border-radius:8px; background:var(--soft); color:#2f6e18; margin-left:4px; }
  .tagx.w { background:var(--warn); color:#7a5b00; }
  .tagx.ok { background:#e6fcf5; color:#087f5b; } .tagx.fix { background:#ffe3e3; color:#b42323; }
  .fixnote { margin-top:4px; padding:6px 8px; border-radius:8px; background:#fff5f5; color:#8a1c1c; font-size:13px; white-space:pre-wrap; }
  .notice { background:#fff9db; border:1px solid #ffe066; } .notice .body { white-space:pre-wrap; font-size:15px; line-height:1.6; }
  .kv { font-size:14px; line-height:1.7; } .kv b { display:inline-block; min-width:64px; color:var(--muted); font-weight:600; }
  details > summary { cursor:pointer; font-weight:700; padding:4px 0; }
</style>
<div id="status" class="status" hidden></div>
<div id="out" class="card" hidden>
  <h1 id="ptitle">조사 프로젝트</h1>
  <div class="tabs"><button class="btn small" type="button" id="tLogin">로그인</button><button class="btn small ghost" type="button" id="tJoin" hidden>처음이면 가입</button></div>
  <div id="fLogin">
    <div class="pf"><label for="lName">이름</label><input type="text" id="lName" autocomplete="username" maxlength="30"></div>
    <div class="pf"><label for="lPin">PIN (관리자는 비밀번호)</label><input type="password" id="lPin" autocomplete="current-password" maxlength="128"></div>
    <button class="btn" type="button" id="lGo">로그인</button>
    <p class="muted">PIN 을 잊었으면 관리자에게 다시 정해 달라고 하세요.</p>
  </div>
  <div id="fJoin" hidden>
    <div class="pf"><label for="jName">이름</label><input type="text" id="jName" autocomplete="username" maxlength="30" placeholder="예: 김철수"></div>
    <div class="pf"><label for="jOrg">소속 (선택)</label><input type="text" id="jOrg" maxlength="60" placeholder="예: ○○생태연구소"></div>
    <div class="pf"><label for="jPin">PIN (숫자 4~8자리)</label><input class="pin" type="password" id="jPin" inputmode="numeric" pattern="[0-9]*" autocomplete="new-password" maxlength="8"></div>
    <div class="pf"><label for="jPin2">PIN 한 번 더</label><input class="pin" type="password" id="jPin2" inputmode="numeric" pattern="[0-9]*" autocomplete="new-password" maxlength="8"></div>
    <button class="btn" type="button" id="jGo">가입하기</button>
    <p class="muted">같은 이름이 이미 있으면 뒤에 소속이나 숫자를 붙여 주세요. 이 이름과 PIN 으로 다른 휴대전화에서도 로그인해 내 기록을 보고 고칠 수 있습니다.</p>
  </div>
</div>
<div id="in" hidden>
  <div class="card notice" id="noticeCard" hidden><div class="sec" style="margin-top:0">📢 공지</div><div class="body" id="noticeBody"></div><div class="t muted" id="noticeAt"></div></div>
  <div class="card">
    <h1 id="ptitle2"></h1>
    <div class="row"><span id="who"></span><button class="btn small ghost" type="button" id="pinBtn">PIN 바꾸기</button><button class="btn small ghost" type="button" id="outBtn">로그아웃</button></div>
    <div id="pinBox" hidden style="margin-top:10px">
      <div class="pf"><label for="pOld">지금 PIN</label><input type="password" id="pOld" maxlength="128"></div>
      <div class="pf"><label for="pNew">새 PIN</label><input type="password" id="pNew" maxlength="128"></div>
      <button class="btn small" type="button" id="pGo">바꾸기</button>
    </div>
  </div>
  <div class="card" id="todoCard" hidden><div class="sec" style="margin-top:0">내 할 일</div><div id="todo" class="kv"></div></div>
  <div class="card"><div class="sec" style="margin-top:0">조사 양식 — 눌러서 기록하기</div><div id="forms"></div></div>
  <div class="card"><div class="sec" style="margin-top:0">내 기록 — 어느 기기에서 보냈든 여기서 보고 고칩니다</div><div id="mine"><p class="muted">불러오는 중…</p></div></div>
</div>`;

const PORTAL_SCRIPT = String.raw`
(() => {
  const P = window.__P__, $ = (id) => document.getElementById(id);
  const qs = new URLSearchParams(location.search), JOIN = (qs.get("j") || "").slice(0, 40);
  const NEXT = /^\/f\/[a-z0-9]{6,32}\?/.test(qs.get("next") || "") ? qs.get("next") : "";
  const SK = "autodata_ms_" + P.pid;
  let S = null; try { S = JSON.parse(localStorage.getItem(SK) || "null"); } catch (e) {}
  let ME = null;
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
  function rid(n) { const a = "abcdefghjkmnpqrstuvwxyz23456789"; let s = ""; const b = new Uint8Array(n); crypto.getRandomValues(b); for (const x of b) s += a[x % a.length]; return s; }
  function ftime(iso) { const d = new Date(iso); if (isNaN(d)) return String(iso || ""); const p = (n) => String(n).padStart(2, "0"); return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes()); }
  let stT = null;
  function status(msg, kind, ms) { const el = $("status"); el.textContent = msg; el.className = "status " + (kind || "ok"); el.hidden = !msg; clearTimeout(stT); if (ms) stT = setTimeout(() => { el.hidden = true; }, ms); }
  async function api(path, opt) {
    opt = opt || {};
    const h = Object.assign({ "content-type": "application/json" }, opt.headers || {});
    if (S && S.token) h["x-session"] = S.token;
    const r = await fetch("/api/projects/" + P.pid + path, { method: opt.method || "GET", headers: h, body: opt.body ? JSON.stringify(opt.body) : undefined });
    let d = {}; try { d = await r.json(); } catch (e) {}
    if (r.status === 401 && S && path !== "/login") { forget(); }
    if (!r.ok) throw new Error(d.error || ("오류 " + r.status));
    return d;
  }
  function keep(d) { S = { token: d.token, id: d.member.id, name: d.member.name, role: d.member.role }; try { localStorage.setItem(SK, JSON.stringify(S)); } catch (e) {} }
  function forget() { S = null; ME = null; try { localStorage.removeItem(SK); } catch (e) {} show(); }
  function tab(join) { $("fLogin").hidden = join; $("fJoin").hidden = !join; $("tLogin").classList.toggle("ghost", join); $("tJoin").classList.toggle("ghost", !join); }
  $("tLogin").onclick = () => tab(false); $("tJoin").onclick = () => tab(true);
  $("lGo").onclick = async () => {
    try { const d = await api("/login", { method: "POST", body: { name: $("lName").value, secret: $("lPin").value } }); keep(d); $("lPin").value = ""; after(); }
    catch (e) { status(e.message, "err"); }
  };
  $("lPin").addEventListener("keydown", (e) => { if (e.key === "Enter") $("lGo").click(); });
  $("jGo").onclick = async () => {
    if ($("jPin").value !== $("jPin2").value) { status("두 번 적은 PIN 이 다릅니다.", "err"); return; }
    try { const d = await api("/join", { method: "POST", body: { code: JOIN, name: $("jName").value, pin: $("jPin").value, org: $("jOrg").value } }); keep(d); status("가입했습니다 — " + d.member.name + " 님, 이제 양식을 눌러 기록하세요.", "ok", 8000); after(); }
    catch (e) { status(e.message, "err"); }
  };
  $("outBtn").onclick = async () => {
    const ids = ME ? ME.forms.map((f) => f.id) : [];
    try { await api("/logout", { method: "POST" }); } catch (e) {}
    // 함께 쓰는 기기 — 이 프로젝트 양식의 '보낸 기록' 목록과 쓰던 기록도 지운다(다음 사람이 보지 않게. 보내지 못한 기록 대기열은 남긴다)
    for (const id of ids) { try { localStorage.removeItem("autodata_h_" + id); localStorage.removeItem("autodata_d_" + id); } catch (e) {} }
    forget(); status("로그아웃했습니다 — 이 기기에 남은 보낸 기록 목록도 지웠습니다.", "ok", 5000);
  };
  $("pinBtn").onclick = () => { $("pinBox").hidden = !$("pinBox").hidden; };
  $("pGo").onclick = async () => {
    try { await api("/secret", { method: "POST", body: { old: $("pOld").value, new: $("pNew").value } }); $("pOld").value = $("pNew").value = ""; $("pinBox").hidden = true; status("PIN 을 바꿨습니다.", "ok", 5000); show(); }
    catch (e) { status(e.message, "err"); }
  };
  function after() { if (NEXT) { location.href = NEXT; return; } show(); }

  // 고침·지우기 요청 사슬을 접어 '지금 기록'만 — 도우미 PC 의 규칙과 같게(내 기록끼리만)
  function reviewTag(rv, e) {
    if (!rv) return "";
    const after = rv.entry_id !== e.id;   // 검수한 뒤에 고쳐 보냄
    if (rv.status === "ok") return after ? '<span class="tagx w">승인 뒤 고침 — 다시 검토</span>' : '<span class="tagx ok">승인</span>';
    if (rv.status === "fix") return after ? '<span class="tagx w">보완해 보냄 — 검토 기다림</span>'
      : '<span class="tagx fix">보완 요청</span>' + (rv.note ? '<div class="fixnote">' + esc(rv.note) + (rv.by ? " — " + esc(rv.by) : "") + "</div>" : "");
    return "";
  }
  let NFIX = 0;
  function current(list) {
    const byId = new Map(list.map((e) => [e.id, e])), hidden = new Set(), latest = new Map();
    const asc = list.slice().sort((a, b) => a.seq - b.seq);
    for (const e of asc) { const t = (e.meta || {}).replaces; if (t && byId.has(t)) { hidden.add(t); latest.set(t, e.id); } }
    for (const e of asc) if ((e.meta || {}).deleted) hidden.add(e.id);
    return asc.filter((e) => !hidden.has(e.id)).reverse();
  }
  function brief(def, e) {
    const out = [];
    for (const f of (def.fields || [])) {
      const v = (e.values || {})[f.key];
      if (v === undefined || v === null || v === "" || f.type === "image" || f.type === "title" || typeof v === "object") continue;
      out.push((f.label || f.key) + " " + (v === true ? "✓" : String(v)));
      if (out.length >= 3) break;
    }
    return out.join(" · ");
  }
  async function loadMine() {
    const box = $("mine");
    if (!ME.forms.length) { box.innerHTML = '<p class="muted">아직 프로젝트에 양식이 없습니다.</p>'; return; }
    let html = "", total = 0; NFIX = 0;
    for (const f of ME.forms) {
      let d;
      try {
        const r = await fetch("/api/forms/" + f.id + "/mine", { headers: { "x-member": P.pid + "." + S.token } });
        d = await r.json(); if (!r.ok) throw new Error(d.error || ("오류 " + r.status));
      } catch (e) { html += "<details open><summary>" + esc(f.title) + '</summary><p class="muted">불러오지 못했습니다: ' + esc(e.message) + "</p></details>"; continue; }
      const cur = current(d.entries || []); total += cur.length;
      const byId = new Map((d.entries || []).map((e) => [e.id, e])), rvs = d.reviews || [];
      const rv = { get: (e) => {           // 고침 사슬의 어느 기록이든 검수의 root·검수한 기록과 맞으면(로그인 전에 보낸 원본을 고친 경우 등)
        const ids = new Set(); let c = e;
        while (c && !ids.has(c.id)) { ids.add(c.id); c = (c.meta || {}).replaces ? byId.get(c.meta.replaces) : null; }
        return rvs.find((r) => ids.has(r.root) || ids.has(r.entry_id)) || null; } };
      html += "<details" + (cur.length ? " open" : "") + "><summary>" + esc(f.title) + " — " + cur.length + "건</summary>";
      html += cur.map((e) => {
        const m = e.meta || {}, np = (e.photos || []).length;
        const can = !!m.fs && !d.closed, r = rv.get(e);
        if (r && r.status === "fix" && r.entry_id === e.id) NFIX++;
        return '<div class="ent"><div><div class="s">' + esc(brief(d.definition || {}, e) || "(값 없음)") + (m.replaces ? '<span class="tagx">고침</span>' : "") + (np ? '<span class="tagx">사진 ' + np + "</span>" : "") + reviewTag(r, e) + "</div>"
          + '<div class="t">' + esc(ftime(e.created)) + "</div></div>"
          + '<div class="b">' + (can ? '<a class="btn small ghost" href="/f/' + f.id + "?k=" + encodeURIComponent(f.write_key) + "&edit=" + encodeURIComponent(e.id) + '">고치기</a>' : "")
          + (d.closed ? "" : '<button class="btn small ghost" type="button" data-del="' + esc(e.id) + '" data-f="' + f.id + '" data-k="' + esc(f.write_key) + '">지우기 요청</button>') + "</div></div>";
      }).join("") || '<p class="muted">아직 보낸 기록이 없습니다.</p>';
      if (d.closed) html += '<p class="muted">입력이 닫힌 양식이라 고칠 수 없습니다.</p>';
      html += "</details>";
    }
    box.innerHTML = html;
    if (NFIX) status("보완 요청을 받은 기록이 " + NFIX + "건 있습니다 — 아래 ‘내 기록’에서 고쳐 보내 주세요.", "warn");
  }
  $("mine").addEventListener("click", async (ev) => {
    const b = ev.target.closest && ev.target.closest("[data-del]"); if (!b) return;
    if (!confirm("이 기록을 지워 달라고 요청할까요?\n(담당자 PC 에서 이 기록이 빠집니다)")) return;
    let cid = ""; try { cid = localStorage.getItem("autodata_client") || ""; if (!cid) { cid = rid(12); localStorage.setItem("autodata_client", cid); } } catch (e) { cid = rid(12); }
    const entry = { id: rid(16), client_id: cid, created: new Date().toISOString(), values: {}, photos: {}, meta: { replaces: b.dataset.del, deleted: true } };
    try {
      const r = await fetch("/api/forms/" + b.dataset.f + "/entries?k=" + encodeURIComponent(b.dataset.k), { method: "POST", headers: { "content-type": "application/json", "x-member": P.pid + "." + S.token }, body: JSON.stringify(entry) });
      const d = await r.json().catch(() => ({})); if (!r.ok) throw new Error(d.error || ("오류 " + r.status));
      status("지우기 요청을 보냈습니다.", "ok", 5000); loadMine();
    } catch (e) { status("보내지 못했습니다: " + e.message, "err"); }
  });

  async function show() {
    if (!S) {
      $("in").hidden = true; $("out").hidden = false;
      try {
        const info = await api(JOIN ? "?j=" + encodeURIComponent(JOIN) : "");
        $("ptitle").textContent = info.title; document.title = info.title + " · 오토다타";
        $("tJoin").hidden = !info.can_join; tab(!!info.can_join && !!JOIN);
        if (JOIN && !info.can_join) status("가입 링크가 바뀌었거나 지금은 가입을 받지 않습니다 — 이미 가입했다면 로그인하세요.", "warn");
        if (NEXT) status("이 양식은 가입한 조사자만 보낼 수 있습니다 — 로그인하면 양식으로 돌아갑니다.", "warn");
      } catch (e) { $("ptitle").textContent = "프로젝트를 열 수 없습니다"; status(e.message, "err"); }
      return;
    }
    $("out").hidden = true; $("in").hidden = false;
    try { ME = await api("/me"); } catch (e) { status(e.message, "err"); return; }
    keep({ token: S.token, member: ME.member });
    $("ptitle2").textContent = ME.project.title; document.title = ME.project.title + " · 오토다타";
    $("who").innerHTML = "<b>" + esc(ME.member.name) + "</b> " + esc(ME.member.role_ko) + (ME.member.org ? ' <span class="muted">' + esc(ME.member.org) + "</span>" : "");
    const pj = ME.project;
    $("noticeCard").hidden = !pj.notice;
    if (pj.notice) { $("noticeBody").textContent = pj.notice; $("noticeAt").textContent = ftime(pj.notice_at); }
    const a = ME.member.assign, rows = [];
    if (pj.start || pj.end) rows.push("<b>조사 기간</b>" + esc((pj.start || "…") + " ~ " + (pj.end || "…")) + (pj.ended ? ' <span class="tagx w">끝남</span>' : ""));
    if (a && a.zones) rows.push("<b>맡은 구역</b>" + esc(a.zones));
    if (a && (a.from || a.to)) rows.push("<b>내 기간</b>" + esc((a.from || "…") + " ~ " + (a.to || "…")));
    if (a && a.note) rows.push("<b>메모</b>" + esc(a.note));
    $("todoCard").hidden = !rows.length; $("todo").innerHTML = rows.join("<br>");
    if (ME.member.must_change) { $("pinBox").hidden = false; status("관리자가 정해 준 처음 PIN 입니다 — 나만 아는 PIN 으로 바꿔 주세요.", "warn"); }
    $("pinBtn").textContent = ME.member.role === "surveyor" ? "PIN 바꾸기" : "비밀번호 바꾸기";
    $("forms").innerHTML = ME.forms.map((f) => '<div class="ent"><div class="s">' + esc(f.title) + '</div><div class="b"><a class="btn small" href="/f/' + f.id + "?k=" + encodeURIComponent(f.write_key) + '">기록하기</a></div></div>').join("")
      || '<p class="muted">아직 프로젝트에 양식이 없습니다 — 관리자가 양식을 넣으면 여기에 나타납니다.</p>';
    loadMine();
  }
  show();
})();
`;

const ICON_SVG = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="#4e9f2f"/><text x="32" y="42" font-family="Arial,Helvetica,sans-serif" font-size="26" font-weight="700" fill="#fff" text-anchor="middle">AD</text></svg>`;

// 서비스 워커(범위 /f/) — 입력 페이지는 '네트워크 먼저, 안 되면 보관본', 쪽 그림은 '보관본 먼저'.
// 기록 보내기(POST)는 건드리지 않는다(보내지 못한 기록은 페이지가 기기 저장소의 대기열로 관리).
const SW_SCRIPT = String.raw`
const CACHE = "autodata-forms-v1";
const OFFLINE = '<!DOCTYPE html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
  + '<title>오토다타 입력 양식</title><body style="font-family:sans-serif;padding:24px;line-height:1.6;background:#f2f5ee">'
  + '<h2>신호가 없어 양식을 열 수 없습니다</h2><p>이 양식은 아직 이 기기에 저장되지 않았습니다. 신호가 있는 곳에서 링크를 한 번 열어 두면, 그다음부터는 신호가 없어도 열립니다.</p>'
  + '<p><button onclick="location.reload()" style="font-size:16px;padding:10px 16px">다시 시도</button></p></body></html>';
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
const isPage = (u) => /^\/f\/[a-z0-9]{6,32}\/?$/.test(u.pathname);
const isImg = (u) => /^\/api\/forms\/[a-z0-9]{6,32}\/pages\/\d{1,3}$/.test(u.pathname);
function late(ms) { return new Promise((_, rej) => setTimeout(() => rej(new Error("timeout")), ms)); }
self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;
  const u = new URL(req.url);
  if (u.origin !== self.location.origin) return;
  if (isPage(u)) {
    // 새 판을 받으면 보관본을 바꾸고, 없는 양식·키가 틀린 링크(403·404)면 보관본을 지운다.
    // 보관본이 있을 때만 6초를 기다리고, 없으면 신호가 약해도 끝까지 기다린다.
    let copy = null;
    const net = fetch(req).then((res) => { copy = res.ok ? res.clone() : null; return res; });
    e.waitUntil(net.then(async (res) => {
      const c = await caches.open(CACHE);
      if (copy) await c.put(u.href, copy); else if (res.status === 403 || res.status === 404 || res.status === 410) await c.delete(u.href);
    }).catch(() => {}));
    e.respondWith((async () => {
      const cached = await (await caches.open(CACHE)).match(u.href);
      if (!cached) { try { return await net; } catch (err) { return new Response(OFFLINE, { status: 503, headers: { "content-type": "text/html; charset=utf-8" } }); } }
      try { return await Promise.race([net, late(6000)]); } catch (err) { return cached; }
    })());
  } else if (isImg(u)) {
    e.respondWith((async () => {
      const c = await caches.open(CACHE);
      const hit = await c.match(u.href);
      if (hit) return hit;
      const res = await fetch(req);
      if (res.ok) await c.put(u.href, res.clone());
      return res;
    })());
  }
});
self.addEventListener("message", (e) => {
  const d = e.data || {};
  if (d.type !== "cache" || !Array.isArray(d.urls)) return;
  e.waitUntil((async () => {
    const c = await caches.open(CACHE);
    let ok = 0;
    for (const raw of d.urls.slice(0, 40)) {
      const href = new URL(raw, self.location.origin).href;
      try {
        if (await c.match(href)) { ok++; continue; }
        const r = await fetch(href);
        if (r.ok) { await c.put(href, r); ok++; }
      } catch (x) {}
    }
    if (e.source) e.source.postMessage({ type: "cached", ok, total: d.urls.length });
  })());
});
`;

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function shellHtml(title, body, script = "", outside = "", head = "") {
  return `<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover, interactive-widget=resizes-content">
<title>${escapeHtml(title)}</title>
<link rel="icon" href="/f/icon.svg" type="image/svg+xml">${head}
<style>
  :root { --ink:#1e2126; --line:#dfe5da; --muted:#6b7480; --green:#4e9f2f; --green-dark:#3f8425; --lime:#7dc242; --soft:#eef7e5; --warn:#fff4d6; --err:#ffe3e3; --pen:#173f9c; }
  * { box-sizing: border-box; }
  body { margin:0; background:#f2f5ee; color:var(--ink); font-family:-apple-system, "Malgun Gothic", "Apple SD Gothic Neo", "Noto Sans KR", sans-serif; font-size:16px; line-height:1.5; word-break:keep-all; }
  .band { background:#1e2126; color:#fff; padding:calc(14px + env(safe-area-inset-top)) 16px 14px; position:sticky; top:0; z-index:5; }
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
  .photo { display:flex; align-items:center; gap:10px; border-radius:12px; }
  .photo img { width:84px; height:84px; object-fit:cover; border-radius:10px; border:1px solid var(--line); background:#f6f6f6; }
  .pgps { font-size:13px; color:var(--muted); margin-top:4px; }
  .dragon { outline:3px dashed var(--green) !important; outline-offset:2px; background:rgba(78,159,47,.1) !important; }
  .drophint { font-size:12px; color:var(--muted); }
  .photo .pbtn { flex:1; }
  .btn { display:inline-flex; align-items:center; justify-content:center; gap:6px; padding:12px 16px; border-radius:12px; border:1px solid var(--green); background:var(--green); color:#fff; font:inherit; font-weight:700; cursor:pointer; }
  .btn.ghost { background:#fff; color:var(--green-dark); }
  .btn.small { padding:8px 12px; font-size:14px; }
  .btn:disabled { opacity:.5; }
  table.tbl { width:100%; border-collapse:collapse; font-size:14px; }
  table.tbl th, table.tbl td { border:1px solid var(--line); padding:4px; vertical-align:top; }
  table.tbl th { background:#f6f8f3; font-weight:600; text-align:left; font-size:12px; }
  table.tbl input { padding:8px; border-radius:6px; }
  .row-x { border:none; background:none; color:#c92a2a; font-size:20px; min-width:40px; min-height:40px; cursor:pointer; touch-action:manipulation; }
  .bar { position:fixed; left:0; right:0; bottom:0; background:#fff; border-top:1px solid var(--line); padding:10px 12px calc(10px + env(safe-area-inset-bottom)); display:flex; gap:8px; align-items:center; z-index:5; }
  .bar .btn { flex:1; }
  .status { font-size:13px; padding:8px 10px; border-radius:10px; margin:0 0 10px; }
  .status.ok { background:var(--soft); color:#2f6e18; }
  .status.warn { background:var(--warn); color:#7a5b00; }
  .status.err { background:var(--err); color:#b42323; }
  .hist { font-size:14px; list-style:none; padding:0; margin:0; }
  .hist li { padding:8px 0; border-bottom:1px solid var(--line); display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap; }
  .hist .muted { margin-left:4px; }
  .hbtns { display:flex; gap:6px; flex-wrap:wrap; }
  .hsend { font-size:14px; margin:0 0 8px; display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
  .hcopy { margin:0 0 10px; }
  .hcopy .btn { width:100%; }
  .hfail { background:var(--err); color:#b42323; border-radius:10px; padding:10px 12px; margin:0 0 8px; font-size:14px; display:flex; flex-direction:column; gap:6px; }
  .hwait { background:var(--warn); color:#7a5b00; border-radius:10px; padding:10px 12px; margin:0 0 8px; font-size:14px; }
  .tact { margin-left:10px; border:1px solid currentColor; background:#fff; color:inherit; border-radius:8px; padding:6px 10px; font:inherit; font-weight:700; cursor:pointer; }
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
  .vtb { flex:none; min-height:40px; border:1px solid #4a5058; background:#2b3036; color:#fff; border-radius:9px; padding:8px 11px; font:inherit; font-size:14px; line-height:1.2; cursor:pointer; white-space:nowrap; touch-action:manipulation; }
  .vtb.alert { background:#c92a2a; border-color:#ff8787; }
  @media (max-width: 380px) { .vtitle { display:none; } .vprog { flex:1; } }
  .vnet { flex:none; font-size:12px; font-weight:700; color:#1e2126; background:#ffd43b; border-radius:6px; padding:3px 7px; white-space:nowrap; }
  #vapp button { touch-action:manipulation; }
  .vview { position:relative; flex:1; min-height:0; overflow:hidden; touch-action:none; user-select:none; -webkit-user-select:none; -webkit-touch-callout:none; cursor:grab; }
  .vview.drag { cursor:grabbing; }
  .vstage { position:absolute; left:0; top:0; transform-origin:0 0; }
  .vstage.moving { will-change:transform; }
  .vstage.anim { transition:transform .22s ease-out; }
  .vpage { position:absolute; left:0; width:1000px; background:#fff; box-shadow:0 1px 5px rgba(0,0,0,.2); }
  .vpage img { position:absolute; left:0; top:0; width:100%; height:100%; pointer-events:none; -webkit-user-drag:none; user-select:none; }
  .vpno { position:absolute; left:2px; top:-24px; font-size:15px; color:#59615a; font-weight:700; }
  .vb { position:absolute; display:flex; align-items:center; padding:0 .22em; color:var(--pen); font-weight:600; line-height:1.15; overflow:hidden; white-space:nowrap; border-radius:2px;
        background:rgba(56,132,255,.08); box-shadow:inset 0 0 0 1.5px rgba(56,120,220,.45); }
  .vb.has { background:rgba(255,255,255,.9); box-shadow:inset 0 0 0 1.5px rgba(56,120,220,.16); }
  .vb.mk, .vb.mk.has, .vb.vtable { background:rgba(56,132,255,.05); }
  .vb.vtable { box-shadow:inset 0 0 0 1.5px rgba(56,120,220,.18); }
  .vb.multi { white-space:pre-wrap; align-items:flex-start; padding-top:.1em; word-break:break-all; }
  .vb.t-check { justify-content:center; font-weight:800; }
  .vb.t-image { justify-content:center; padding:0; }
  .vb.t-image img { width:100%; height:100%; object-fit:contain; }
  .vb.t-image .vpg, .dbox > .dphoto .vpg { position:absolute; left:0; right:0; bottom:0; padding:1px 4px; background:rgba(255,255,255,.86); color:#1f3b73;
        font-weight:600; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; text-align:center; line-height:1.3; }
  .dbox > .dphoto .vpg { font-size:12px; }
  .vb.need::after { content:"*"; position:absolute; top:-.05em; right:.18em; color:#e03131; font-weight:800; font-size:max(14px, .7em); }
  .vb.cur { background:rgba(255,212,92,.32); box-shadow:inset 0 0 0 3px #f08c00, 0 0 0 3px rgba(240,140,0,.28); z-index:3; }
  .vb.cur.has { background:rgba(255,246,219,.96); }
  .vb.vtable.cur { background:rgba(255,212,92,.10); box-shadow:inset 0 0 0 2px rgba(240,140,0,.6); z-index:1; }
  .vb.miss { background:rgba(255,90,90,.18); box-shadow:inset 0 0 0 3px #e03131; }
  .vb.off { background:repeating-linear-gradient(45deg, rgba(0,0,0,.06) 0 6px, transparent 6px 12px); box-shadow:none; color:transparent; }
  .vb.off.pick { background:transparent; }
  .vb.off::after { display:none; }
  .vmk { position:absolute; display:none; align-items:center; justify-content:center; color:var(--pen); font-weight:800; pointer-events:none; line-height:1; z-index:4; }
  .vmk.on { display:flex; }
  .vmk.circle.on { border:3px solid var(--pen); border-radius:50%; }
  .vmore { position:absolute; right:3px; bottom:3px; background:var(--pen); color:#fff; font-size:15px; font-weight:700; padding:1px 7px; border-radius:8px; z-index:4; }
  .vzoom { position:absolute; right:10px; bottom:10px; display:flex; flex-direction:column; gap:6px; z-index:6; }
  .vzoom button { width:48px; height:48px; border-radius:10px; border:1px solid #c9cfc4; background:rgba(255,255,255,.95); font-size:20px; color:var(--ink); cursor:pointer; box-shadow:0 1px 3px rgba(0,0,0,.15); touch-action:manipulation; }
  .vhelp { position:absolute; left:10px; bottom:10px; right:66px; font-size:12.5px; color:#3d4540; background:rgba(255,255,255,.92); padding:6px 10px; border-radius:8px; pointer-events:none; z-index:5; }
  .vtoast { position:absolute; left:50%; top:calc(60px + env(safe-area-inset-top)); transform:translateX(-50%); width:max-content; max-width:92%; padding:8px 12px; border-radius:10px; font-size:14px; z-index:7; box-shadow:0 2px 10px rgba(0,0,0,.18); }
  .vtoast.ok { background:#eef7e5; color:#2f6e18; } .vtoast.warn { background:#fff4d6; color:#7a5b00; } .vtoast.err { background:#ffe3e3; color:#b42323; }
  .vpanel { flex:none; display:flex; align-items:stretch; gap:6px; background:#fff; border-top:1px solid var(--line); padding:8px 6px; box-shadow:0 -2px 8px rgba(0,0,0,.06); }
  .vnav { flex:none; width:48px; border:1px solid var(--green); background:var(--soft); color:var(--green-dark); border-radius:12px; font-size:34px; line-height:1; font-weight:700; cursor:pointer; touch-action:manipulation; -webkit-tap-highlight-color:transparent; }
  .vnav:active { background:#d4ecbf; }
  .vmid { flex:1; min-width:0; display:flex; flex-direction:column; gap:6px; }
  .vlabel { font-size:15px; display:flex; align-items:baseline; gap:6px; flex-wrap:wrap; line-height:1.3; }
  .vlabel b { font-weight:700; }
  .vpos { font-size:13px; color:var(--muted); font-variant-numeric:tabular-nums; }
  .vhint { font-size:13px; color:var(--muted); }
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
  .vphoto { display:flex; gap:8px; align-items:center; flex-wrap:wrap; border-radius:10px; }
  .vphoto .pgps { flex-basis:100%; margin:0; }
  .vsel { width:100%; font:inherit; font-size:16px; padding:10px; border:1px solid var(--line); border-radius:10px; background:#fff; }
  .vphoto img { width:56px; height:56px; object-fit:cover; border-radius:8px; border:1px solid var(--line); }
  .vtbl-tools { display:flex; gap:6px; flex-wrap:wrap; }
  .vbar { flex:none; display:flex; gap:8px; padding:8px 10px calc(8px + env(safe-area-inset-bottom)); background:#fff; border-top:1px solid var(--line); }
  .vbar .btn { flex:1; padding:11px; }
  body.kbd .vbar, body.kbd .vhelp, body.kbd .vzoom { display:none; }
  .vdrawer { position:absolute; inset:0; background:rgba(0,0,0,.35); z-index:20; display:flex; align-items:flex-end; }
  .vdrawer[hidden] { display:none; }
  .vdr-in { background:#fff; width:100%; max-height:70%; overflow:auto; border-radius:14px 14px 0 0; padding:12px 14px calc(14px + env(safe-area-inset-bottom)); }
  .vdr-h { display:flex; justify-content:space-between; align-items:center; margin:0 0 8px; }
  .vtop, .vpanel, .vbar { padding-left:max(10px, env(safe-area-inset-left)); padding-right:max(10px, env(safe-area-inset-right)); }
  @media (min-width: 900px) {
    .vpanel { padding-left:max(12px, calc(50% - 440px)); padding-right:max(12px, calc(50% - 440px)); }
    .vbar { padding-left:max(12px, calc(50% - 440px)); padding-right:max(12px, calc(50% - 440px)); }
  }
  /* ---- 큰 화면(데스크톱): 조사표 칸에 바로 쓰기 ---- */
  .dview, .dinfo, .dzoom { display:none; }
  body.dmode .vview, body.dmode .vpanel { display:none; }
  body.dmode .dview { display:block; position:relative; flex:1; min-height:0; overflow:auto; background:#e6e9e2; }
  body.dmode .dinfo { display:flex; align-items:baseline; gap:8px; flex-wrap:wrap; padding:7px 18px; background:#fff; border-bottom:1px solid var(--line); font-size:15px; min-height:38px; flex:none; }
  body.dmode .dzoom { display:flex; }
  .dinfo .dkeys { margin-left:auto; font-size:12.5px; color:var(--muted); }
  .dpages { --dw:1000px; display:flex; flex-direction:column; align-items:center; gap:36px; padding:30px 20px 96px; }
  .dpage { position:relative; width:var(--dw); flex:none; background:#fff; box-shadow:0 1px 6px rgba(0,0,0,.22); }
  .dpage > img { position:absolute; left:0; top:0; width:100%; height:100%; pointer-events:none; user-select:none; -webkit-user-drag:none; }
  .dpno { position:absolute; left:0; top:-25px; font-size:14px; font-weight:700; color:#59615a; }
  .dbox { position:absolute; }
  .dbox > .dc { position:absolute; left:0; top:0; width:100%; height:100%; margin:0; border:none; border-radius:2px; padding:0 .25em; background:rgba(56,132,255,.07);
    box-shadow:inset 0 0 0 1.5px rgba(56,120,220,.42); color:var(--pen); font:inherit; font-weight:600; line-height:1.15; outline:none; cursor:text; min-width:0; }
  .dbox > textarea.dc { resize:none; padding-top:.12em; line-height:1.25; overflow:auto; }
  .dbox > select.dc, .dbox > button.dc { cursor:pointer; text-align:left; }
  .dbox > .dc:hover:not(:disabled) { background:rgba(56,132,255,.15); }
  .dbox > .dc:focus { background:rgba(255,246,219,.97); box-shadow:inset 0 0 0 2px #f08c00, 0 0 0 3px rgba(240,140,0,.3); z-index:3; }
  .dbox.has > .dc { background:rgba(255,255,255,.7); box-shadow:inset 0 0 0 1px rgba(56,120,220,.22); }
  .dbox.t-check > .dc, .dbox.t-check.has > .dc { background:transparent; }      /* 체크 칸 — 인쇄된 라벨(도보 □)이 가려지지 않게 */
  .dbox.t-check > .dc:hover:not(:disabled) { background:rgba(56,132,255,.12); }
  .dbox.off > .dc { background:repeating-linear-gradient(45deg, rgba(0,0,0,.07) 0 6px, transparent 6px 12px); box-shadow:none; color:transparent; cursor:not-allowed; }
  .dbox.off.pick > .dc { background:transparent; cursor:text; }
  .dbox.miss > .dc { background:rgba(255,90,90,.16); box-shadow:inset 0 0 0 2.5px #e03131; }
  .dbox.bad > .dc { color:#c92a2a; }
  .dbox:not(.has) > input[type=date].dc, .dbox:not(.has) > input[type=time].dc, .dbox:not(.has) > input[type=datetime-local].dc { color:rgba(23,63,156,.32); }
  .dneed { position:absolute; right:.15em; top:-.15em; color:#e03131; font-weight:800; pointer-events:none; display:none; z-index:4; font-size:max(13px, .8em); }
  .dbox.need > .dneed { display:block; }
  .dbox > .dc.half { width:38%; }
  .dbox > .dc.dother { left:40%; width:60%; }
  .dbox > .dcheck { text-align:center; font-weight:800; }
  .dbox > .dphoto { display:flex; align-items:center; justify-content:center; text-align:center; font-size:15px; color:var(--muted); font-weight:600; overflow:hidden; }
  .dbox > .dphoto img { width:100%; height:100%; object-fit:contain; }
  .dbox.dmk { pointer-events:none; box-shadow:inset 0 0 0 1px rgba(56,120,220,.25); background:rgba(56,132,255,.04); }
  .dx { position:absolute; right:4px; top:4px; z-index:5; border:1px solid var(--line); background:#fff; border-radius:8px; padding:2px 8px; cursor:pointer; font-size:14px; }
  .dtable { pointer-events:none; }
  .dmore { pointer-events:auto; position:absolute; right:0; bottom:-28px; border:1px solid var(--green); background:var(--soft); color:var(--green-dark); border-radius:8px; padding:2px 10px;
    font:inherit; font-size:13px; font-weight:700; cursor:pointer; white-space:nowrap; }
  .dmore.has { background:var(--pen); color:#fff; border-color:var(--pen); }
  .dmark { position:absolute; display:flex; align-items:center; justify-content:center; border:none; background:transparent; color:var(--pen); font-weight:800; line-height:1; padding:0; cursor:pointer; border-radius:3px; }
  .dmark:hover:not(:disabled), .dmark:focus { background:rgba(56,132,255,.2); outline:2px solid rgba(240,140,0,.75); }
  .dmark.on::before { content:"√"; }
  .dmark.circle.on::before { content:""; }
  .dmark.circle.on { box-shadow:inset 0 0 0 3px var(--pen); border-radius:50%; }
  .dmark:disabled { cursor:not-allowed; opacity:.4; }
  .dsq { position:absolute; display:none; align-items:center; justify-content:center; color:var(--pen); font-weight:800; pointer-events:none; line-height:1; }
  .dsq.on { display:flex; }
  .dzoom { position:absolute; right:22px; bottom:76px; gap:6px; z-index:6; }
  .dzoom button { min-width:46px; height:40px; border-radius:10px; border:1px solid #c9cfc4; background:rgba(255,255,255,.96); font:inherit; font-size:17px; cursor:pointer; box-shadow:0 1px 3px rgba(0,0,0,.15); }
  .dzoom #dZpct { font-size:14px; min-width:64px; }
  .dmodal { position:absolute; inset:0; background:rgba(0,0,0,.35); z-index:20; display:flex; align-items:center; justify-content:center; }
  .dmodal[hidden] { display:none; }
  .dmodal-in { background:#fff; border-radius:14px; padding:14px 16px; width:min(760px, 94vw); max-height:80vh; overflow:auto; }
  .doff { text-align:center; color:var(--muted); font-size:14px; margin:-60px 0 80px; }
  /* ---- 종이 원본 대조(옮겨 적기 링크): 손글씨 확대 미리보기 · 잉크 표시 · 대조 결과 ---- */
  .vtb.xsheet { background:#7a4b00; border-color:#f0b35a; }
  @media (max-width: 640px) { .vtb .tl { display:none; } }
  .vtb.on { background:#3f8425; border-color:#7dc242; }
  .xvprev { position:relative; flex:none; background:#fff no-repeat; border:2px solid #f08c00; border-radius:8px; box-shadow:0 2px 8px rgba(0,0,0,.18); overflow:hidden; }
  .xvprev[hidden] { display:none; }
  .xvcap { position:absolute; left:3px; top:2px; font-size:11px; line-height:1.4; background:rgba(255,255,255,.88); color:#7a4b00; padding:0 5px; border-radius:5px; font-weight:700; }
  .vmid > .xvprev { align-self:center; max-width:100%; }
  .xvfloat { position:absolute; z-index:8; pointer-events:none; }
  .vb.xink::before, .dbox.xink::before { content:"✎"; position:absolute; left:1px; top:-3px; font-size:max(12px, .62em); color:#c2410c; font-weight:800; z-index:5; pointer-events:none; }
  .vb.x-miss, .dbox.x-miss > .dc { background:rgba(255,90,90,.16) !important; box-shadow:inset 0 0 0 2.5px #e03131 !important; outline:2px dashed #e03131; outline-offset:1px; }
  .vb.x-extra, .dbox.x-extra > .dc { background:rgba(255,212,59,.22) !important; outline:2px dashed #e8a200; outline-offset:1px; }
  .vb.x-mis, .dbox.x-mis > .dc { background:rgba(255,170,60,.2) !important; box-shadow:inset 0 0 0 2.5px #f08c00 !important; }
  .vb.x-weak, .dbox.x-weak > .dc { outline:1.5px dotted #f08c00; outline-offset:1px; }
  .vb.x-ch, .dbox.x-ch { outline:2px dashed #7048e8; outline-offset:1px; }
  .vb.x-ok, .dbox.x-ok > .dc { box-shadow:inset 0 0 0 1.5px rgba(47,158,68,.6) !important; }
  .vb.xcau, .dbox.xcau > .dc { background-image:linear-gradient(225deg, #f08c00 0 8px, transparent 8px) !important; }
  .xq { position:absolute; display:none; align-items:flex-start; justify-content:flex-end; pointer-events:none; z-index:6; }
  .xq.on { display:flex; }
  .xq.on::after { content:"?"; display:flex; align-items:center; justify-content:center; width:18px; height:18px; margin:-9px -9px 0 0; border-radius:50%; background:#7048e8; color:#fff; font:800 12px/1 sans-serif; }
  .xvl { list-style:none; margin:0; padding:0; }
  .xvl li { display:flex; gap:8px; align-items:center; flex-wrap:wrap; padding:8px 0; border-bottom:1px solid var(--line); font-size:14px; }
  .xvl li.done { opacity:.55; }
  .xb { font-size:12px; font-weight:800; border-radius:6px; padding:2px 7px; color:#fff; white-space:nowrap; }
  .xb.missing { background:#e03131; } .xb.extra { background:#c98a00; } .xb.mismatch { background:#f08c00; } .xb.choice { background:#7048e8; } .xb.weak { background:#868e96; }
  .xvl .xm { flex:1; min-width:180px; line-height:1.4; }
  .xvl .xo { font-weight:700; color:var(--pen); }
  .xb.context { background:#0c8599; }
  .dbox.dlock > .dc { background:rgba(230,233,236,.85) !important; color:#343a40; cursor:not-allowed; }
  .dbox.dlock::after { content:"🔒"; position:absolute; right:2px; bottom:1px; font-size:12px; pointer-events:none; z-index:5; }
  .dbox.xauto::after { content:"⚡"; position:absolute; right:2px; bottom:1px; font-size:12px; pointer-events:none; z-index:5; }
  .vb.dlock { background:rgba(230,233,236,.9); }
  .xsl li { cursor:pointer; }
  .xsl li.cur { background:#fff8e6; }
  /* 휴대전화 가로 — 그림은 왼쪽, 입력 창은 오른쪽(세로로 쌓으면 자판이 열릴 때 그림 자리가 없다) */
  @media (orientation: landscape) and (max-height: 540px) {
    #vapp { display:grid; grid-template-columns:minmax(0, 1fr) min(380px, 46vw); grid-template-rows:auto minmax(0, 1fr) auto; }
    #vapp[hidden] { display:none; }
    .vtop { grid-column:1 / -1; }
    .vview { grid-column:1; grid-row:2 / 4; }
    .vpanel { grid-column:2; grid-row:2; border-top:none; border-left:1px solid var(--line); box-shadow:none; overflow:auto; padding-left:6px; }
    .vbar { grid-column:2; grid-row:3; border-left:1px solid var(--line); padding-left:8px; }
    body.kbd .vtop { display:none; }
    .vnav { min-height:56px; }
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
  <div id="hist"></div>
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
    <span class="vnet" id="vNet" hidden>신호 없음</span>
    <button type="button" class="vtb" id="vGps" hidden>📍 위치</button>
    <button type="button" class="vtb xsheet" id="vSheet" hidden>📄 원본</button>
    <button type="button" class="vtb" id="vOrig" hidden title="쪽 그림을 종이 원본으로 바꿔 보기" aria-label="원본 겹쳐 보기">🖼<span class="tl"> 원본 겹쳐 보기</span></button>
    <button type="button" class="vtb" id="vHistBtn">보낸 기록</button>
    <button type="button" class="vtb" id="vModeBtn" hidden></button>
    <button type="button" class="vtb" id="vListBtn">☰ 목록</button>
  </div>
  <div class="vtoast" id="vToast" hidden></div>
  <div class="dinfo" id="dInfo">칸을 누르고 바로 쓰세요 — Tab·Enter 로 다음 칸</div>
  <div class="dview" id="dView"><div class="dpages" id="dPages"></div><p class="doff" id="dOff" hidden></p></div>
  <div class="dzoom" id="dZoom"><button type="button" id="dZout" aria-label="축소">－</button><button type="button" id="dZpct" title="100%로">100%</button><button type="button" id="dZin" aria-label="확대">＋</button></div>
  <div class="vview" id="vView">
    <div class="vstage" id="vStage"></div>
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
      <div class="xvprev" id="xvPrev" hidden><span class="xvcap">종이 원본</span></div>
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
  <div class="dmodal" id="dModal" hidden><div class="dmodal-in"><div class="vdr-h"><b id="dModalTitle"></b><button type="button" class="vmini" id="dModalClose">닫기</button></div><div id="dModalBody"></div></div></div>
  <div class="vdrawer" id="vDrawer" hidden>
    <div class="vdr-in"><div class="vdr-h"><b>보낸 기록</b><button type="button" class="vmini" id="vDrClose">닫기</button></div><div id="vHist"></div></div>
  </div>
  <div class="vdrawer" id="xsDrawer" hidden>
    <div class="vdr-in"><div class="vdr-h"><b>종이 원본 — 옮겨 적을 조사표</b><button type="button" class="vmini" id="xsClose">닫기</button></div>
      <p class="vhint" style="margin:0 0 8px">원본을 보며 칸마다 옮겨 적고 '기록 보내기'를 누르면, 칸마다 종이 원본과 대조해 빠뜨리거나 다르게 적은 칸을 알려 줍니다.</p>
      <ul class="hist xsl" id="xsList"></ul></div>
  </div>
  <div class="vdrawer" id="xvDrawer" hidden>
    <div class="vdr-in"><div class="vdr-h"><b id="xvTitle">원본 대조 결과</b><button type="button" class="vmini" id="xvClose">닫기</button></div>
      <p class="vhint" id="xvHint" style="margin:0 0 6px"></p><ul class="xvl" id="xvList"></ul></div>
  </div></div>`;

const FORM_SCRIPT = String.raw`
(() => {
  const F = window.__FORM__;
  const def = F.definition, fields = def.fields || [];
  const KEYQ = "k=" + encodeURIComponent(F.key || "");
  const API = "/api/forms/" + F.id + "/entries?" + KEYQ + (F.t ? "&t=" + encodeURIComponent(F.t) : "");   // 옮겨 적기 링크면 전사 키도(원본 표시 확인)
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

  // ==================================================================== 기기 저장소
  // 대기열·보내지 못한 기록·사진은 IndexedDB(수백 MB) — localStorage(약 5MB)는 사진 몇 장이면 찬다.
  // IndexedDB 를 못 쓰는 브라우저(일부 앱 안 브라우저)는 localStorage 로(키 'autodata_' + k — 예전 대기열 키와 같다).
  const IDB = (() => {
    let dbp = null, worked = false;
    function open() {
      if (dbp) return dbp;
      dbp = new Promise((res, rej) => {
        if (!window.indexedDB) { rej(new Error("IndexedDB 없음")); return; }
        const t = setTimeout(() => rej(new Error("기기 저장소가 응답하지 않습니다")), 5000);   // 열기가 멈추면 대기열이 멈추지 않게
        const r = indexedDB.open("autodata", 1);
        r.onupgradeneeded = () => r.result.createObjectStore("kv");
        r.onsuccess = () => { clearTimeout(t); const db = r.result; db.onclose = () => { dbp = null; }; db.onversionchange = () => { db.close(); dbp = null; }; res(db); };
        r.onerror = () => { clearTimeout(t); rej(r.error); };
      });
      dbp.catch(() => { dbp = null; });
      return dbp;
    }
    async function tx(mode, fn, again) {
      let db;
      try { db = await open(); } catch (e) { throw Object.assign(e, { noIdb: !worked }); }
      try {
        const out = await new Promise((res, rej) => {
          const t = db.transaction("kv", mode), req = fn(t.objectStore("kv"));
          t.oncomplete = () => res(req ? req.result : undefined);
          t.onerror = () => rej(t.error); t.onabort = () => rej(t.error || new Error("저장 취소"));
        });
        worked = true;
        return out;
      } catch (e) {
        if (!again && e && e.name === "InvalidStateError") { dbp = null; return tx(mode, fn, true); }   // iOS: 연결이 끊긴 뒤 다시 열기
        throw e;
      }
    }
    return { get: (k) => tx("readonly", (st) => st.get(k)), set: (k, v) => tx("readwrite", (st) => st.put(v, k)), del: (k) => tx("readwrite", (st) => st.delete(k)) };
  })();
  const LS = (k) => "autodata_" + k;
  const store = {
    // IndexedDB 를 처음부터 못 쓰는 환경만 localStorage 로 대신한다. 쓰던 IndexedDB 가 잠깐 실패한 것이면 오류를 그대로 올려
    // 부르는 쪽이 '빈 대기열'로 착각해 덮어쓰지 않게 한다.
    async get(k, dflt) {
      try { const v = await IDB.get(k); if (v !== undefined) return v; }
      catch (e) { if (!e.noIdb) throw e; }
      try { const s = localStorage.getItem(LS(k)); return s ? JSON.parse(s) : dflt; } catch (x) { return dflt; }
    },
    async list(k) {                                   // 목록 — IndexedDB 와 (쓰기 실패로 남은) localStorage 를 합친다
      let a = [], b = [];
      try { a = (await IDB.get(k)) || []; } catch (e) { if (!e.noIdb) throw e; }
      try { b = JSON.parse(localStorage.getItem(LS(k)) || "[]"); } catch (x) {}
      if (!b.length) return a;
      const ids = new Set(a.map((x) => x.id));
      return a.concat(b.filter((x) => !ids.has(x.id)));
    },
    async set(k, v, noLS) {                           // 저장했으면 true — 실패하면 부르는 쪽이 입력을 지우지 않는다. noLS: 사진처럼 큰 값은 localStorage 에 넣지 않는다
      try { await IDB.set(k, v); try { localStorage.removeItem(LS(k)); } catch (x) {} return true; }
      catch (e) { if (noLS) return false; try { localStorage.setItem(LS(k), JSON.stringify(v)); return true; } catch (x) { return false; } }
    },
    async del(k) { try { await IDB.del(k); } catch (e) {} try { localStorage.removeItem(LS(k)); } catch (x) {} },
  };

  // ==================================================================== 값(두 화면 공통)
  // S.v[key]: 글·숫자·날짜는 문자열, 체크는 true/false, 고르기는 고른 선택지 배열, 표는 줄 배열(빈 줄 포함 — 종이의 줄 자리)
  // S.ot[key]: '직접 입력'을 골랐을 때 적은 글(고르지 않았으면 없음), S.photos[key]: 사진(dataURL)
  // S.id: 이 기록의 id(쓰기 시작할 때 정해 임시 저장 — 다시 열어 보내도 서버가 같은 기록으로 안다), S.rep: 고쳐 보내는 원래 기록 id
  // S.keep: 고칠 때 기기에 없는 원래 사진 칸(담당자 PC 가 원래 사진을 쓴다), S.drop: 고칠 때 지운 원래 사진 칸, S.orig: 원래 기록의 사진 칸
  // S.sheet: 옮겨 적는 종이 원본 id(옮겨 적기 링크), S.st: 그 원본을 연 시각(전사 시간 기록)
  const FINE = !!(window.matchMedia && window.matchMedia("(pointer: fine)").matches);   // 마우스(컴퓨터) — 사진 끌어 놓기 안내
  // S.pg[key]: 사진의 촬영 위치(EXIF GPS — {lat, lon, alt?, t?}). 사진 아래에 글로 보이고 기록에는 meta.photo_gps 로 따로 간다
  const S = { v: {}, ot: {}, photos: {}, pg: {}, id: null, rep: null, repT: "", keep: [], drop: [], orig: [], sheet: null, st: 0, tx: {} };
  // S.tx[칸]: 종명 칸의 분류군 — {o: 원래 적은 이름(이명을 정명으로 바꾼 경우), k: KTSN(같은 이름이 여럿일 때 고른 것)}
  let gps = null;
  const colsOf = (f) => (f.columns && f.columns.length ? f.columns : ["값"]);
  // 표 열의 목록(담당자가 정한 값만 — 예: 행동 열 '휴식·먹이·비행') → 그 열은 고르는 칸
  function colOpts(f, c) { const o = (f.col_opts || {})[c]; return Array.isArray(o) && o.length ? o : null; }
  function optsHtml(list, v) {                        // 값이 목록에 없으면(예전 기록·원본 대조로 채운 값) 그 값도 남겨 보인다
    const cur = cellStr(v), all = cur && list.indexOf(cur) < 0 ? list.concat([cur]) : list;
    return '<option value=""></option>' + all.map((o) => '<option value="' + esc(o) + '"' + (o === cur ? " selected" : "") + ">" + esc(o) + "</option>").join("");
  }
  function selSet(el, v) {                            // 고르는 칸에 값 넣기(목록에 없는 값이면 칸에 더한다)
    const cur = cellStr(v);
    if (cur && !Array.from(el.options).some((o) => o.value === cur)) { const o = document.createElement("option"); o.value = cur; o.textContent = cur; el.appendChild(o); }
    el.value = cur;
  }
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
    if (f.type === "image") return !!S.photos[f.key] || (!!S.rep && S.keep.includes(f.key));
    if (f.type === "choice" && S.ot[f.key] !== undefined && !cellStr(S.ot[f.key])) return false;   // '직접 입력'을 골랐는데 비워 둠
    const v = valOf(f);
    return Array.isArray(v) ? v.length > 0 : (typeof v === "number" || v === true || !!v);
  }
  function shown(f, depth) {                          // 조건 항목 — 조건을 건 항목이 숨어 있으면 이 항목도 숨긴다
    if (!f.show_if) return true;
    const b = byKey.get(f.show_if.field);
    if (!b) return true;
    if ((depth || 0) < 5 && !shown(b, (depth || 0) + 1)) return false;
    const v = valOf(b);
    return Array.isArray(v) ? v.includes(f.show_if.value) : v === f.show_if.value;
  }
  function pickFor(f) {                               // 칸 묶음의 글 칸 — 그 칸에 쓰려고 누르면 그 선택지를 고른 것으로(고른 묶음 항목을 돌려준다)
    if (!f.pick || !f.show_if || shown(f)) return null;
    const b = byKey.get(f.show_if.field);
    if (!b || b.type !== "choice" || !shown(b)) return null;
    const v = f.show_if.value, now = Array.isArray(S.v[b.key]) ? S.v[b.key] : (S.v[b.key] ? [S.v[b.key]] : []);
    S.v[b.key] = b.multiple ? now.filter((x) => x !== v).concat([v]) : [v];
    if (!b.multiple) delete S.ot[b.key];
    return b;
  }
  function pickCell(f, v) { return NAV.find((d) => d.pick && d.show_if && d.show_if.field === f.key && d.show_if.value === v) || null; }   // 묶음에서 선택지 v 를 쓰는 글 칸
  function implied(f) {                               // 글 칸만 묶은 묶음 — 선택지마다 쓰는 칸이 조사표 그림에 있으면 따로 자리가 없어도 된다
    const o = f.type === "choice" ? f.options || [] : [];
    return o.length > 0 && o.every((v) => { const d = pickCell(f, v); return !!(d && itemOf(d)); });
  }
  // 잠긴 칸(조사자 링크)·자동으로 채운 칸만 있으면 쓴 내용이 없는 것으로 본다
  function hasContent() { return fields.some((f) => f.type !== "title" && !LOCK.has(f.key) && !AUTO.has(f.key) && filled(f)) || Object.keys(S.photos).length > 0; }
  function collect() {
    const values = {};
    for (const f of fields) if (f.type !== "title" && f.type !== "image" && shown(f)) values[f.key] = valOf(f);
    return values;
  }
  // 쓰던 기록 임시 저장 — 화면이 꺼지거나 탭이 다시 열려도 이어 쓰기. 글·위치는 localStorage, 사진은 기기 저장소
  let draftT = null;
  function draftNow() {
    clearTimeout(draftT);
    try { localStorage.setItem(DKEY, JSON.stringify({ v: S.v, ot: S.ot, id: S.id, rep: S.rep, repT: S.repT, keep: S.keep, drop: S.drop, orig: S.orig, sheet: S.sheet, st: S.st, tx: S.tx,
                                                     auto: Object.fromEntries(AUTO), started: ctxStarted, gps, t: Date.now() })); } catch (e) {}
  }
  function saveDraft() { if (!S.id) S.id = rid(16); clearTimeout(draftT); draftT = setTimeout(draftNow, 300); }
  function savePhotos() { if (!S.id) S.id = rid(16); draftNow(); store.set("dp_" + F.id, { id: S.id, p: S.photos, g: S.pg }, true); }
  function loadDraft() {
    try {
      const d = JSON.parse(localStorage.getItem(DKEY) || "null");
      if (d && d.v && typeof d.v === "object") {
        S.v = d.v; S.ot = d.ot || {}; S.id = d.id || null; S.rep = d.rep || null; S.repT = d.repT || "";
        S.keep = d.keep || []; S.drop = d.drop || []; S.orig = d.orig || [];
        S.sheet = typeof d.sheet === "string" ? d.sheet : null; S.st = Number(d.st) || 0;
        S.tx = d.tx && typeof d.tx === "object" ? d.tx : {};
        AUTO.clear(); if (d.auto && typeof d.auto === "object") for (const [k, v] of Object.entries(d.auto)) if (byKey.get(k)) AUTO.set(k, String(v));
        ctxStarted = !!d.started;
        // 잠긴 칸(조사자 링크)·자동으로 채운 칸만 있으면 '쓰던 기록'이 아니다
        const any = !!S.rep || Object.keys(d.v).some((k) => { const f = byKey.get(k); return f && !LOCK.has(k) && !AUTO.has(k) && filled(f); });
        if (d.gps && (any || Date.now() - (d.t || 0) < 3600000)) gps = d.gps;   // 쓴 것도 없이 오래된 위치는 다음 기록에 붙이지 않는다
        return any;
      }
    } catch (e) {}
    return false;
  }
  function clearDraft() { clearTimeout(draftT); try { localStorage.removeItem(DKEY); } catch (e) {} store.del("dp_" + F.id); }

  // ==================================================================== 화면 고르기
  // 조사표 그림이 쪽마다 다 올라와 있을 때만(예전 웹에서 만든 양식 등 그림이 빠진 양식은 목록 입력)
  const have = new Set((F.pages || []).map(Number));
  const VIEW = def.view && Array.isArray(def.view.pages) && def.view.pages.length && def.view.items
    && def.view.pages.every((p) => Number.isInteger(p.page) && have.has(p.page) && p.w > 0 && p.h > 0) ? def.view : null;
  let viewOk = !!VIEW;
  // 큰 화면(마우스·폭 900px 이상)은 조사표 칸에 바로 쓰기, 휴대전화·태블릿은 조사표 + 아래 입력 창. 고른 화면은 기기에 기억
  let mode = viewOk ? (deskWide() ? "desk" : "view") : "list";
  try { const m = localStorage.getItem(MKEY + "2"); if (viewOk && (m === "view" || m === "list" || m === "desk")) mode = m; } catch (e) {}

  function actBtn(act, after) {                       // 알림 안의 단추(되돌리기 등)
    const b = document.createElement("button"); b.type = "button"; b.className = "tact"; b.textContent = act.label;
    b.addEventListener("click", () => { after(); act.fn(); });
    return b;
  }
  function status(msg, kind, ms, act) {
    if (mode === "view" || mode === "desk") return toast(msg, kind, ms, act);
    const el = $("status"); if (!msg) { el.hidden = true; return; } el.hidden = false; el.className = "status " + (kind || "ok"); el.textContent = msg;
    if (act) el.appendChild(actBtn(act, () => { el.hidden = true; }));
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
    if (!multi && (opts.length > 8 || f.display === "list")) {   // 목록에서 고르기(담당자가 정한 값만) · 선택지가 많을 때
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
      else if (f.type === "image") inner = labelHtml(f) + '<div class="photo" data-pdrop="' + k + '"><img data-prev="' + k + '" alt="">'
        + '<label class="btn ghost small pbtn">📷 촬영<input type="file" accept="image/*" capture="environment" data-photo="' + k + '" hidden></label>'
        + '<label class="btn ghost small pbtn">🖼 앨범<input type="file" accept="image/*" data-photo="' + k + '" hidden></label></div>'
        + (FINE ? '<div class="drophint">컴퓨터에서는 사진 파일을 여기에 끌어 놓아도 됩니다</div>' : "")
        + '<div class="pgps" data-pg="' + k + '" hidden></div>';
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
    form.querySelectorAll("[data-pdrop]").forEach((el) => photoDrop(el, el.dataset.pdrop));
    const tv = $("toView"); if (tv) tv.addEventListener("click", () => setMode(deskWide() ? "desk" : "view"));
    const g = $("gpsBtn"); if (g) g.addEventListener("click", getGps);
    listShowIf();
  }
  function addRow(key) {
    const f = byKey.get(key), ct = f.col_types || {};
    const tb = qk("data-table", key).querySelector("tbody");
    const tr = document.createElement("tr");
    tr.innerHTML = colsOf(f).map((c) => colOpts(f, c)
      ? '<td><select data-col="' + esc(c) + '">' + optsHtml(colOpts(f, c), "") + "</select></td>"
      : ct[c] === "number"
      ? '<td><input type="number" inputmode="decimal" step="any" data-col="' + esc(c) + '"></td>'
      : '<td><input type="text" data-col="' + esc(c) + '"></td>').join("") + '<td><button type="button" class="row-x" title="줄 삭제">✕</button></td>';
    tr.querySelector(".row-x").addEventListener("click", () => undoable("줄을 지웠습니다.", key, () => { tr.remove(); readList(f); }));
    tb.appendChild(tr);
  }
  function fillList() {
    for (const f of fields) {
      if (f.type === "title") continue;
      const v = S.v[f.key];
      if (f.type === "table") {
        const rows = tableArr(f);
        qk("data-table", f.key).querySelectorAll("tbody tr").forEach((tr, i) => tr.querySelectorAll("[data-col]").forEach((inp) => {
          const t = rows[i] ? cellStr(rows[i][inp.dataset.col]) : "";
          if (inp.tagName === "SELECT") selSet(inp, t); else inp.value = t;
        }));
      } else if (f.type === "choice") {
        const sel = Array.isArray(v) ? v : (v ? [v] : []);
        const ot = S.ot[f.key];
        const s = q('select[data-k="' + CSS.escape(f.key) + '"]');
        if (s) { if (ot !== undefined) s.value = OTHER; else selSet(s, sel[0] || ""); }
        form.querySelectorAll('[data-c="' + CSS.escape(f.key) + '"]').forEach((inp) => { inp.checked = inp.value === OTHER ? ot !== undefined : sel.includes(inp.value); inp.dataset.on = inp.checked ? "1" : ""; });
        const o = qk("data-o", f.key); if (o) { o.hidden = ot === undefined; o.value = ot || ""; }
      } else if (f.type === "image") {
        const im = q('img[data-prev="' + CSS.escape(f.key) + '"]'); if (im) { if (S.photos[f.key]) im.src = S.photos[f.key]; else im.removeAttribute("src"); }
        const cap = qk("data-pg", f.key); if (cap) { const t = S.photos[f.key] ? pgText(S.pg[f.key]) : ""; cap.textContent = t; cap.hidden = !t; }
      } else {
        const el = qk("data-k", f.key); if (!el) continue;
        if (f.type === "check") el.checked = v === true; else el.value = v == null ? "" : String(v);
        el.readOnly = LOCK.has(f.key);                 // 조사자 링크로 잠근 칸
      }
    }
  }
  function readList(f) {                              // 목록 화면의 입력 → 값
    if (!f) return;
    if (f.type === "table") {
      const rows = [];
      qk("data-table", f.key).querySelectorAll("tbody tr").forEach((tr) => { const r = {}; tr.querySelectorAll("[data-col]").forEach((i) => { r[i.dataset.col] = i.value; }); rows.push(r); });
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
    const f = key && byKey.get(key); if (!f || LOCK.has(f.key)) return;
    readList(f);                                      // 먼저 사람이 쓴 값을 읽고
    if (!ctxStarted) { ctxOnStart(); fillList(); }   // 처음 쓰기 시작 — 비어 있는 날짜·시작 시각만 자동
    AUTO.delete(f.key);                               // 사람이 쓴 칸은 자동 값이 아니다
    spAutoSci(f);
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
        box.className = "vb t-" + f.type + (multi ? " multi" : "") + (it.marks ? " mk" : "") + (f.pick ? " pick" : "");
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
          me.style.fontSize = Math.min(40, Math.max(14, (m.r[3] - m.r[1]) * P.h * 1.25)) + "px";   // 칸 전체를 고르는 자리(묶은 칸)도 √ 가 너무 커지지 않게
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
      E.box.textContent = sel.filter((x) => !E.marks.some((me) => me.dataset.label === x) && !pickCell(f, x)).join(", ");   // 글 칸 선택지는 그 칸에 글이 보인다
    } else if (f.type === "image") {
      E.box.textContent = "";
      if (S.photos[f.key]) {
        const im = document.createElement("img"); im.alt = ""; im.src = S.photos[f.key]; E.box.appendChild(im);
        const t = pgText(S.pg[f.key]);
        if (t) {                                        // 촬영 위치 — 사진 아래에 글로
          const it = itemOf(f), cap = document.createElement("div"); cap.className = "vpg"; cap.textContent = t;
          if (it) cap.style.fontSize = Math.max(8, Math.min(16, (it.r[2] - it.r[0]) * 1000 / 30)) + "px";
          E.box.appendChild(cap);
        }
      }
      else if (S.rep && S.keep.includes(f.key)) E.box.textContent = "원래 사진";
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
    xvMark(f);
  }
  function drawAll() { if (!V.built) return; for (const f of NAV) drawField(f); markCur(); progress(); }
  function progress() {
    const live = NAV.filter((x) => shown(x));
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
  // 칸이 작게 보이면 읽을 만큼 키운다 — ‹ › 로 옮길 때는 18px 미만이면 24px 로, 칸을 눌렀을 때는 14px 미만이면 22px 로
  const NAV_MIN = 18, NAV_TO = 24, TAP_MIN = 14, TAP_TO = 22;
  function ensureVisible(anim, noZoom, minPx, toPx) {
    const R = curRect(); if (!R) return;
    const { w, h } = vsize(), m = 26, ch = R.y1 - R.y0;
    if (!noZoom && ch * V.s < (minPx || NAV_MIN)) {
      V.s = clampS(Math.min((toPx || NAV_TO) / ch, (w - 2 * m) / Math.max(1, R.x1 - R.x0)) || V.s);   // 칸 폭이 화면을 넘지 않게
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
      const s0 = lastTap.s0; lastTap = null;
      if (s0 < fitS() * 1.7) zoomAt(fitS() * 2.6, px, py, true); else fitWidth(true);   // 첫 탭이 작은 칸을 확대했어도 그 전 배율로 판단
      return;
    }
    lastTap = { t: now, x: px, y: py, s0: V.s };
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
    if (!shown(f)) {
      const p = pickFor(f);                           // 묶음의 글 칸을 누름 = 그 선택지를 고름
      if (p) changed(p);
      else { const b = byKey.get(f.show_if.field); toast("'" + ((b && b.label) || f.show_if.field) + "'에서 '" + f.show_if.value + "'를 고르면 쓰는 칸입니다.", "warn"); return; }
    }
    if (f.type === "check" && i === cur.i) { S.v[f.key] = !valOf(f); changed(f); showPanel(); return; }   // 체크 칸은 한 번 더 누르면 바로 √
    go(i, best.h.row || 0, best.h.col || 0, { focus: true, pan: false });
    if (best.h.table) return;                         // 표 전체 테두리를 누른 경우는 그대로
    ensureVisible(true, false, TAP_MIN, TAP_TO);      // 작은 칸을 눌렀으면 그 칸으로 확대(잘못 고른 줄을 바로 알아보게)
  }
  $("vZin").addEventListener("click", () => { const { w, h } = vsize(); zoomAt(V.s * 1.5, w / 2, h / 2, true); hideHelp(); });
  $("vZout").addEventListener("click", () => { const { w, h } = vsize(); zoomAt(V.s / 1.5, w / 2, h / 2, true); hideHelp(); });
  function fitPage(anim) {                            // 지금 칸이 있는 쪽 전체가 한 화면에(태블릿·가로 화면)
    const it = NAV[cur.i] && itemOf(NAV[cur.i]), P = (it && pageOf(it)) || V.pages[0]; if (!P) return;
    const { w, h } = vsize(), s = clampS(Math.min(fitS(), (h - 20) / P.h));
    V.s = s; V.tx = (w - BASE * s) / 2; V.ty = 10 - P.top * s; clampT(); apply(anim);
  }
  $("vFit").addEventListener("click", () => {        // ⤢ : 폭 맞춤 ↔ 쪽 전체
    if (Math.abs(V.s - fitS()) < 0.01) fitPage(true); else fitWidth(true);
    hideHelp();
  });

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
    const f = NAV[cur.i]; if (!f || LOCK.has(f.key)) return;
    if (f.type === "table") { const rows = tableArr(f); while (rows.length <= cur.row) rows.push({}); if (!rows[cur.row]) rows[cur.row] = {}; rows[cur.row][colsOf(f)[cur.col]] = val; }
    else S.v[f.key] = val;
    changed(f);
  }
  function changed(f) {
    AUTO.delete(f.key);                               // 사람이 고친 칸은 자동 값이 아니다(출처 기록)
    if (!ctxStarted) { ctxOnStart(); drawAll(); }   // 처음 쓰기 시작 — 날짜·시작 시각 자동(현장 입력)
    spAutoSci(f);
    saveDraft();
    xvTouched(f);
    drawField(f);
    for (const d of NAV) if (d.show_if) drawField(d);   // 조건 항목 보이기·숨기기(조건이 이어진 항목까지)
    progress();
  }
  function showPanel(focus) {
    const f = NAV[cur.i]; if (!f) return;
    const live = NAV.filter((x) => shown(x)), pos = live.indexOf(f) + 1;
    $("vName").textContent = f.type === "table" ? (f.label || f.key) + " · " + (cur.row + 1) + "줄 · " + colsOf(f)[cur.col] : (f.label || f.key);
    $("vPos").textContent = pos + "/" + live.length;
    $("vReq").hidden = !f.required || f.type === "check";
    $("vHint").textContent = f.hint || (f.type === "choice" && f.multiple ? "여러 개 고를 수 있습니다" : (f.type === "table" ? "빈 줄에서 › 를 누르면 표 다음 항목으로" : ""));
    const dyn = $("vDyn"); dyn.innerHTML = ""; show(null);
    let el = null;
    ctlEl = null;
    if (f.type === "table") {
      const num = (f.col_types || {})[colsOf(f)[cur.col]] === "number", co = colOpts(f, colsOf(f)[cur.col]);
      if (co) {                                       // 목록으로 정한 열 — 정해 둔 값에서 고른다
        const s = document.createElement("select"); s.className = "vsel"; s.setAttribute("aria-label", colsOf(f)[cur.col]);
        s.innerHTML = optsHtml(co, curVal()); s.addEventListener("change", () => setCur(s.value));
        dyn.appendChild(s); ctlEl = s;
      } else { show(num ? "vRowNum" : "vRowText"); el = $(num ? "vNum" : "vText"); el.value = curVal(); el.placeholder = ""; $(num ? "vUnitN" : "vUnitT").textContent = ""; }
      const tools = document.createElement("div"); tools.className = "vtbl-tools";
      tools.innerHTML = '<button type="button" class="vmini" data-a="clr">이 줄 지우기</button><button type="button" class="vmini" data-a="out">⤵ 표 다음 항목</button>'
        + (cur.row + 1 >= paperRows(f) ? '<span class="vhint">종이 칸보다 많은 줄은 조사표 PDF 의 표 아래에 작게 적힙니다</span>' : "");
      tools.addEventListener("click", (e) => {
        const a = e.target.dataset && e.target.dataset.a;
        if (a === "clr") undoable((cur.row + 1) + "줄을 지웠습니다.", f.key, () => { const rows = tableArr(f); if (rows[cur.row]) rows[cur.row] = {}; changed(f); showPanel(); });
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
    } else if (f.type === "choice" && !f.multiple && f.display === "list" && !(itemOf(f) || {}).marks) {   // 목록에서 고르기 — 정해 둔 값만
      const s = document.createElement("select"); s.className = "vsel"; s.setAttribute("aria-label", f.label || f.key);
      s.innerHTML = '<option value="">— 고르세요 —</option>' + (f.options || []).map((o) => '<option value="' + esc(o) + '">' + esc(o) + "</option>").join("")
        + (hasOther(f) ? '<option value="' + OTHER + '">' + esc(f.other) + "…</option>" : "");
      const sv = Array.isArray(S.v[f.key]) ? S.v[f.key][0] : S.v[f.key];
      if (S.ot[f.key] !== undefined) s.value = OTHER; else selSet(s, sv || "");   // 목록에 없는 값(예전 기록 등)도 보이게
      s.addEventListener("change", () => {
        const v = s.value;
        if (v === OTHER) { S.v[f.key] = []; if (S.ot[f.key] === undefined) S.ot[f.key] = ""; }
        else { S.v[f.key] = v ? [v] : []; delete S.ot[f.key]; }
        changed(f); showPanel(v === OTHER);
      });
      dyn.appendChild(s); ctlEl = s;
      if (S.ot[f.key] !== undefined) { show("vRowText"); el = $("vText"); el.value = S.ot[f.key]; el.placeholder = "직접 적기"; $("vUnitT").textContent = ""; }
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
      const has = !!S.photos[f.key], kept = !has && !!S.rep && S.keep.includes(f.key);
      w.innerHTML = (has ? '<img alt="">' : (kept ? '<span class="vhint">원래 사진을 그대로 씁니다</span>' : ""))
        + '<label class="btn ghost small">📷 ' + (has || kept ? "다시 촬영" : "촬영") + '<input type="file" accept="image/*" capture="environment" hidden></label>'
        + '<label class="btn ghost small">🖼 앨범<input type="file" accept="image/*" hidden></label>'
        + (has || kept ? '<button type="button" class="vmini" data-a="del">지우기</button>' : "")
        + (has && pgText(S.pg[f.key]) ? '<div class="pgps"></div>' : "");
      if (has) w.querySelector("img").src = S.photos[f.key];
      const pc = w.querySelector(".pgps"); if (pc) pc.textContent = pgText(S.pg[f.key]);
      w.querySelectorAll("input").forEach((inp) => inp.addEventListener("change", (e) => takePhoto(f.key, e.target)));
      photoDrop(w, f.key);
      const del = w.querySelector('[data-a="del"]');
      if (del) del.addEventListener("click", () => undoable("사진을 지웠습니다.", f.key, () => {
        delete S.photos[f.key]; delete S.pg[f.key];
        S.keep = S.keep.filter((k) => k !== f.key);
        if (S.rep && S.orig.includes(f.key) && !S.drop.includes(f.key)) S.drop.push(f.key);   // 고칠 때 지운 원래 사진 — 담당자 PC 에서도 뺀다
        savePhotos(); changed(f); showPanel();
      }));
      dyn.appendChild(w);
    } else {
      const multi = !!f.multiline;
      if (multi) { show("vArea"); el = $("vArea"); } else { show("vRowText"); el = $("vText"); $("vUnitT").textContent = f.unit || ""; }
      el.value = curVal(); el.placeholder = f.hint || "";
    }
    if (el) ctlEl = el;
    if (el) el.readOnly = LOCK.has(f.key);
    if (LOCK.has(f.key)) $("vHint").textContent = "🔒 조사자 링크로 채운 칸 — 바꿀 수 없습니다";
    else if (AUTO.has(f.key) && !xvBlank(valOf(f))) $("vHint").textContent = "⚡ 자동으로 채운 값 — 다르면 고치세요";
    if (el && (el.id === "vText")) spChips(f, cur.row, cur.col, el.value); else { const sg = $("vSugg"); if (sg) sg.remove(); }
    ctxOffer(f);
    const a = document.activeElement;                 // 숨겨진 입력 칸에 초점이 남아 있으면 뺀다(보이지 않는 칸에 글이 써지지 않게)
    if (a && a !== ctlEl && a.closest && a.closest("#vCtl") && !a.offsetParent) a.blur();
    if (focus && el) { el.focus({ preventScroll: true }); try { el.select(); } catch (x) {} }
    xvPreview(f, cur.row, cur.col);
  }
  function onCtl(e) {
    const f = NAV[cur.i]; if (!f || e.target !== ctlEl) return;
    if (f.type === "choice") { if (e.target.id === "vText") { S.ot[f.key] = e.target.value; changed(f); } return; }
    let v = e.target.value;
    if (e.target.id === "vDt") v = v.replace("T", " ");
    setCur(v);
    if (e.target.id === "vText" && e.type === "input") spChips(f, cur.row, cur.col, v);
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
  function toast(msg, kind, ms, act) {
    const t = $("vToast"); clearTimeout(toastT);
    if (!msg) { t.hidden = true; return; }
    t.hidden = false; t.className = "vtoast " + (kind || "ok"); t.textContent = msg;
    if (act) t.appendChild(actBtn(act, () => { t.hidden = true; }));
    toastT = setTimeout(() => { t.hidden = true; }, ms || (kind === "err" ? 9000 : 3500));
  }
  $("vHistBtn").addEventListener("click", () => { hist(); $("vDrawer").hidden = false; });
  $("vDrClose").addEventListener("click", () => { $("vDrawer").hidden = true; });
  $("vDrawer").addEventListener("click", (e) => { if (e.target.id === "vDrawer") $("vDrawer").hidden = true; });
  $("vListBtn").addEventListener("click", () => setMode("list"));
  // 위치 단추 — 위치 넣기를 켠 양식, 또는 위치로 채우는 칸(조사구역·좌표)·기상 자동 입력이 있는 현장 입력 링크
  const WANT_GPS = def.gps || (!F.t && (def.weather || NAV.some((f) => ["zone", "zone_code", "lat", "lon", "coord"].includes(f.ctx))));
  if (WANT_GPS) { $("vGps").hidden = false; $("vGps").addEventListener("click", getGps); }

  // 휴대전화 자판이 열려도 입력 창이 자판 위에 보이게(보이는 화면 높이에 맞춘다)
  let maxH = 0, lastW = 0;
  function fitVV() {
    if (mode !== "view") return;
    const vv = window.visualViewport, h = vv ? vv.height : window.innerHeight;
    if (Math.abs(window.innerWidth - lastW) > 60) { maxH = 0; lastW = window.innerWidth; }
    maxH = Math.max(maxH, h);
    const app = $("vapp"); app.style.height = h + "px"; app.style.top = (vv ? vv.offsetTop : 0) + "px";
    if (vv && vv.scale > 1.05) return;                // 화면 전체를 손가락으로 확대한 것 — 자판으로 보지 않는다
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

  // ==================================================================== 큰 화면(데스크톱) — 조사표 칸에 바로 쓰기
  // 쪽 그림 위 입력 칸 자리에 진짜 입력란을 놓는다. 쪽 폭은 CSS 변수 --dw(확대·축소), 칸 위치는 %, 글자 크기는 --dw 에 비례.
  // Tab·Enter 로 종이 읽는 순서(NAV)대로 옮겨 가고, 인쇄된 네모는 눌러서 √, 사진 칸은 눌러서 파일을 고른다.
  const D = { built: false, zoom: 1, boxes: new Map(), order: [], pages: new Map() };
  const dview = $("dView"), dpages = $("dPages");
  const DZKEY = "autodata_dzoom";
  try { const z = Number(localStorage.getItem(DZKEY)); if (z >= 0.5 && z <= 2.5) D.zoom = z; } catch (e) {}
  function deskWide() { return window.innerWidth >= 900 && !!(window.matchMedia && window.matchMedia("(pointer: fine)").matches); }
  function deskW() { return Math.round(Math.max(420, Math.min(dview.clientWidth - 56, 1100)) * D.zoom); }
  function deskZoom(z) {
    if (z) { D.zoom = Math.max(0.5, Math.min(2.5, z)); try { localStorage.setItem(DZKEY, String(D.zoom)); } catch (e) {} }
    dpages.style.setProperty("--dw", deskW() + "px");
    $("dZpct").textContent = Math.round(D.zoom * 100) + "%";
    if (X.at && mode === "desk") xvPreview(X.at.f, X.at.row, X.at.col);   // 쪽 크기가 바뀌면 손글씨 미리보기 자리도
  }
  function dfont(pg, r, multi) {                      // 칸 높이에 맞춘 글자 — 확대·축소를 따라간다
    const k = (r[3] - r[1]) * pg.h / pg.w * (multi ? 0.3 : 0.56);
    return "clamp(11px, calc(var(--dw) * " + k.toFixed(5) + "), " + (multi ? 22 : 28) + "px)";
  }
  function dbox(P, r, cls) { const b = document.createElement("div"); b.className = "dbox" + (cls ? " " + cls : ""); place(b, r); P.el.appendChild(b); return b; }
  function dneed(box) { const n = document.createElement("span"); n.className = "dneed"; n.textContent = "*"; box.appendChild(n); }
  function dreg(el, f, row, col) {                    // 입력란 등록 — Enter 로 옮겨 갈 순서, 지금 칸 안내
    D.order.push(el);
    el.addEventListener("focus", () => deskFocus(f, row, col));
    return el;
  }
  function buildDesk() {
    dpages.innerHTML = ""; D.boxes = new Map(); D.order = []; D.pages = new Map();
    for (const pg of VIEW.pages) {
      const d = document.createElement("div"); d.className = "dpage"; d.style.aspectRatio = pg.w + " / " + pg.h;
      const img = document.createElement("img"); img.alt = (pg.page + 1) + "쪽 양식"; img.draggable = false;
      img.addEventListener("error", pageFail, { once: true });
      img.src = "/api/forms/" + F.id + "/pages/" + pg.page + "?" + KEYQ;
      d.appendChild(img);
      if (VIEW.pages.length > 1) { const t = document.createElement("span"); t.className = "dpno"; t.textContent = (pg.page + 1) + "쪽"; d.appendChild(t); }
      dpages.appendChild(d); D.pages.set(pg.page, { el: d, pg });
    }
    let off = 0;
    for (const f of NAV) {
      const it = itemOf(f), P = it && D.pages.get(it.p);
      if (!P) { if (!implied(f)) off++; continue; }
      const B = { box: null, ctl: null, cells: [], marks: [], sq: null, more: null, other: null, del: null };
      if (f.type === "table" && it.cells) deskTable(f, it, P, B); else deskBox(f, it, P, B);
      D.boxes.set(f.key, B);
    }
    const note = $("dOff"); note.hidden = !off; note.textContent = "조사표 그림에 자리가 없는 항목 " + off + "개는 '☰ 목록'에서 쓰세요.";
    for (const [k] of LOCK) { const B = D.boxes.get(k); if (B && B.ctl) { B.ctl.readOnly = true; B.ctl.title = "조사자 링크로 채운 칸"; } }
    D.built = true;
    for (const f of NAV) spAttach(f);
  }
  function deskBox(f, it, P, B) {
    const multi = f.type === "text" && (!!f.multiline || (it.r[3] - it.r[1]) * 1000 * P.pg.h / P.pg.w > 62);
    const box = dbox(P, it.r, "t-" + f.type); box.style.fontSize = dfont(P.pg, it.r, multi); B.box = box;
    if (f.type === "choice" && it.marks && it.marks.length) {   // 인쇄된 네모·선택지를 눌러 고른다
      box.classList.add("dmk"); dneed(box);
      for (const m of it.marks) {
        const r = m.circle ? [m.r[0] - 0.006, m.r[1] - 0.004, m.r[2] + 0.006, m.r[3] + 0.004] : m.r;
        const b = document.createElement("button"); b.type = "button"; b.className = "dmark" + (m.circle ? " circle" : "");
        b.dataset.label = m.label; b.title = m.label; b.setAttribute("aria-label", (f.label || f.key) + " — " + m.label);
        place(b, r); b.style.fontSize = "clamp(12px, calc(var(--dw) * " + ((m.r[3] - m.r[1]) * P.pg.h / P.pg.w * 1.25).toFixed(5) + "), 34px)";
        b.addEventListener("click", () => deskPick(f, m.label));
        P.el.appendChild(b); dreg(b, f); B.marks.push(b);
      }
      return;
    }
    let ctl;
    if (f.type === "choice") {
      if (f.multiple) { ctl = document.createElement("button"); ctl.type = "button"; ctl.addEventListener("click", () => deskPop(f)); }
      else {
        ctl = document.createElement("select");
        ctl.innerHTML = '<option value=""></option>' + (f.options || []).map((o) => '<option value="' + esc(o) + '">' + esc(o) + "</option>").join("")
          + (hasOther(f) ? '<option value="' + OTHER + '">' + esc(f.other) + "…</option>" : "");
        ctl.addEventListener("change", () => {
          const v = ctl.value;
          if (v === OTHER) { S.v[f.key] = []; if (S.ot[f.key] === undefined) S.ot[f.key] = ""; }
          else { S.v[f.key] = v ? [v] : []; delete S.ot[f.key]; }
          deskChanged(f);
          if (v === OTHER && B.other) B.other.focus();
        });
      }
    } else if (f.type === "check") {
      ctl = document.createElement("button"); ctl.type = "button"; ctl.className = "dcheck";
      ctl.addEventListener("click", () => { S.v[f.key] = !valOf(f); deskChanged(f); });
      if (it.sq) {
        const me = document.createElement("div"); me.className = "dsq"; place(me, it.sq); me.textContent = "√";
        me.style.fontSize = "clamp(12px, calc(var(--dw) * " + ((it.sq[3] - it.sq[1]) * P.pg.h / P.pg.w * 1.25).toFixed(5) + "), 34px)";
        P.el.appendChild(me); B.sq = me;
      }
    } else if (f.type === "image") {
      ctl = document.createElement("button"); ctl.type = "button"; ctl.className = "dphoto";
      const inp = document.createElement("input"); inp.type = "file"; inp.accept = "image/*"; inp.hidden = true;
      inp.addEventListener("change", () => takePhoto(f.key, inp));
      ctl.addEventListener("click", () => inp.click());
      box.appendChild(inp);
      photoDrop(box, f.key);                          // 사진 파일을 칸에 끌어 놓기
      const x = document.createElement("button"); x.type = "button"; x.className = "dx"; x.textContent = "✕"; x.title = "사진 지우기"; x.hidden = true;
      x.addEventListener("click", (e) => {
        e.stopPropagation();
        undoable("사진을 지웠습니다.", f.key, () => {
          delete S.photos[f.key]; delete S.pg[f.key]; S.keep = S.keep.filter((k) => k !== f.key);
          if (S.rep && S.orig.includes(f.key) && !S.drop.includes(f.key)) S.drop.push(f.key);
          savePhotos(); deskChanged(f);
        });
      });
      box.appendChild(x); B.del = x;
    } else if (f.type === "table") {                  // 칸 선을 못 찾은 표 — 누르면 줄 쓰기 창
      ctl = document.createElement("button"); ctl.type = "button"; ctl.addEventListener("click", () => deskRows(f, 0));
    } else if (multi) { ctl = document.createElement("textarea"); ctl.rows = 2; }
    else {
      ctl = document.createElement("input");
      ctl.type = f.type === "date" ? "date" : (f.type === "time" ? "time" : (f.type === "datetime" ? "datetime-local" : "text"));
      if (f.type === "number") ctl.inputMode = "decimal";
      ctl.autocomplete = "off";
    }
    ctl.classList.add("dc");
    if (f.hint && (ctl.tagName === "INPUT" || ctl.tagName === "TEXTAREA")) ctl.placeholder = f.hint;
    if (ctl.tagName === "INPUT" || ctl.tagName === "TEXTAREA") {
      ctl.addEventListener("input", () => { let v = ctl.value; if (f.type === "datetime") v = v.replace("T", " "); S.v[f.key] = v; deskChanged(f); });
    }
    if (f.pick) {                                     // 칸 묶음의 글 칸 — 눌러 쓰기 시작하면 그 선택지를 고른 것으로
      box.classList.add("pick");
      ctl.addEventListener("pointerdown", (e) => {
        if (shown(f)) return;
        const p = pickFor(f);
        if (p) deskChanged(p); else { e.preventDefault(); toast("'" + ((byKey.get(f.show_if.field) || {}).label || f.show_if.field) + "'에서 '" + f.show_if.value + "'를 고르면 쓰는 칸입니다.", "warn"); }
      });
      ctl.addEventListener("input", () => { if (!shown(f)) { const p = pickFor(f); if (p) deskChanged(p); } });   // 창을 다녀와 초점만 남은 채 쓴 경우에도
      ctl.addEventListener("blur", () => {          // 눌렀다가 아무것도 쓰지 않고 다른 칸으로 가면 고르지 않은 것으로(잘못 누른 칸 되돌리기)
        const b = byKey.get(f.show_if.field);
        if (!document.hasFocus() || !b || !shown(f) || String(S.v[f.key] == null ? "" : S.v[f.key]).trim()) return;   // 다른 창으로 간 것은 그대로
        const now = Array.isArray(S.v[b.key]) ? S.v[b.key] : (S.v[b.key] ? [S.v[b.key]] : []);
        if (!now.includes(f.show_if.value)) return;
        S.v[b.key] = now.filter((x) => x !== f.show_if.value); deskChanged(b);
      });
    }
    box.insertBefore(ctl, box.firstChild); B.ctl = ctl; dreg(ctl, f);
    if (f.type === "choice" && !f.multiple && hasOther(f)) {   // '직접 입력'을 고르면 옆에 적는 칸
      const o = document.createElement("input"); o.type = "text"; o.className = "dc dother"; o.placeholder = "직접 적기"; o.hidden = true; o.autocomplete = "off";
      o.addEventListener("input", () => { S.ot[f.key] = o.value; deskChanged(f); });
      box.appendChild(o); B.other = o; dreg(o, f);
    }
    dneed(box);
  }
  function deskTable(f, it, P, B) {
    const box = dbox(P, it.r, "dtable"); B.box = box;
    const ct = f.col_types || {}, cols = colsOf(f);
    it.cells.rows.forEach((ry, ri) => {
      const rowEls = [];
      it.cells.cols.forEach((cx, ci) => {
        if (!cols[ci]) return;
        const r = [cx[0], ry[0], cx[1], ry[1]];
        const cb = dbox(P, r, "dcellbox"); cb.style.fontSize = dfont(P.pg, r);
        const co = colOpts(f, cols[ci]);
        const inp = document.createElement(co ? "select" : "input"); inp.className = "dc";
        if (co) inp.innerHTML = optsHtml(co, ""); else { inp.type = "text"; inp.autocomplete = "off"; }
        inp.setAttribute("aria-label", (f.label || f.key) + " " + (ri + 1) + "줄 " + cols[ci]);
        if (ct[cols[ci]] === "number" && !co) inp.inputMode = "decimal";
        inp.addEventListener(co ? "change" : "input", () => {
          const rows = tableArr(f); while (rows.length <= ri) rows.push({}); if (!rows[ri]) rows[ri] = {};
          rows[ri][cols[ci]] = inp.value; deskChanged(f);
        });
        cb.appendChild(inp); dreg(inp, f, ri, ci); rowEls.push(inp);
      });
      B.cells.push(rowEls);
    });
    const more = document.createElement("button"); more.type = "button"; more.className = "dmore"; more.title = "종이 칸보다 많은 줄 쓰기";
    more.addEventListener("click", () => deskRows(f, it.cells.rows.length));
    box.appendChild(more); B.more = more; dneed(box);
  }
  function deskPick(f, o) {                           // 인쇄된 선택지 누르기 — 하나 고르기는 다시 누르면 취소
    let s = Array.isArray(S.v[f.key]) ? S.v[f.key].slice() : (S.v[f.key] ? [S.v[f.key]] : []);
    if (f.multiple) s = s.includes(o) ? s.filter((x) => x !== o) : s.concat([o]);
    else { s = s.includes(o) ? [] : [o]; delete S.ot[f.key]; }
    S.v[f.key] = s; deskChanged(f);
  }
  function deskModal(title) {
    $("dModalTitle").textContent = title;
    const body = $("dModalBody"); body.oninput = null; body.onchange = null;
    $("dModal").hidden = false;
    return body;
  }
  function deskPop(f) {                               // 여러 개 고르기(인쇄된 네모가 없는 경우)
    const body = deskModal((f.label || f.key) + " — 여러 개 고를 수 있습니다");
    const sel = new Set(Array.isArray(S.v[f.key]) ? S.v[f.key] : (S.v[f.key] ? [S.v[f.key]] : []));
    body.innerHTML = '<div class="chips">' + (f.options || []).map((o) => '<label class="chip"><input type="checkbox" value="' + esc(o) + '"' + (sel.has(o) ? " checked" : "") + "><span>" + esc(o) + "</span></label>").join("") + "</div>"
      + (hasOther(f) ? '<input type="text" class="other-in" id="dPopOther" placeholder="' + esc(f.other) + ' — 직접 적기" value="' + esc(S.ot[f.key] || "") + '">' : "");
    const upd = () => {
      S.v[f.key] = Array.from(body.querySelectorAll("input[type=checkbox]:checked")).map((x) => x.value);
      const o = $("dPopOther"); if (o) { if (o.value.trim()) S.ot[f.key] = o.value; else delete S.ot[f.key]; }
      deskChanged(f);
    };
    body.onchange = upd; body.oninput = upd;
  }
  function deskRows(f, from) {                        // 종이 칸보다 많은 줄(또는 칸 선이 없는 표) 쓰기
    const cols = colsOf(f), ct = f.col_types || {};
    const body = deskModal((f.label || f.key) + (from ? " — 종이 칸보다 많은 줄(" + (from + 1) + "줄부터)" : " — 줄 쓰기"));
    function render() {
      const rows = tableArr(f), n = Math.max(rows.length, from + 1);
      let h = '<table class="tbl"><thead><tr><th>#</th>' + cols.map((c) => "<th>" + esc(c) + "</th>").join("") + "</tr></thead><tbody>";
      for (let i = from; i < n; i++) {
        h += "<tr><td>" + (i + 1) + "</td>" + cols.map((c) => colOpts(f, c)
          ? '<td><select data-r="' + i + '" data-c="' + esc(c) + '">' + optsHtml(colOpts(f, c), rows[i] ? rows[i][c] : "") + "</select></td>"
          : '<td><input type="text" data-r="' + i + '" data-c="' + esc(c) + '"' + (ct[c] === "number" ? ' inputmode="decimal"' : "")
          + ' value="' + esc(rows[i] ? cellStr(rows[i][c]) : "") + '"></td>').join("") + "</tr>";
      }
      body.innerHTML = h + '</tbody></table><button type="button" class="btn ghost small" id="dAddRow" style="margin-top:8px">＋ 줄 추가</button>';
      $("dAddRow").addEventListener("click", () => { tableArr(f).push({}); render(); const ins = body.querySelectorAll("input[data-r], select[data-r]"); const el = ins[Math.max(0, ins.length - cols.length)]; if (el) el.focus(); });
    }
    body.oninput = (e) => {
      const t = e.target; if (!t.dataset || t.dataset.r === undefined) return;
      const rows = tableArr(f), i = Number(t.dataset.r);
      while (rows.length <= i) rows.push({}); if (!rows[i]) rows[i] = {};
      rows[i][t.dataset.c] = t.value; deskChanged(f);
    };
    render();
    const first = body.querySelector("input"); if (first) first.focus();
  }
  function deskClose() { $("dModal").hidden = true; }
  $("dModalClose").addEventListener("click", deskClose);
  $("dModal").addEventListener("click", (e) => { if (e.target.id === "dModal") deskClose(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("dModal").hidden) deskClose(); });
  function deskChanged(f) {
    AUTO.delete(f.key);
    if (!ctxStarted) { ctxOnStart(); fillDesk(); }
    spAutoSci(f);
    saveDraft(); xvTouched(f); deskDraw(f);
    for (const d of NAV) if (d.show_if) deskDraw(d);   // 조건 항목 열기·닫기
    progress();
  }
  function deskDraw(f) {                              // 상태(S) → 칸 모양. 지금 쓰고 있는 입력란의 글은 건드리지 않는다
    const B = D.boxes.get(f.key); if (!B) return;
    const on = shown(f), a = document.activeElement;
    const setVal = (el, v) => { if (el && el !== a && el.value !== v) { if (el.tagName === "SELECT") selSet(el, v); else el.value = v; } };
    if (f.type === "table" && B.cells.length) {
      const rows = tableArr(f), cols = colsOf(f), ct = f.col_types || {};
      B.cells.forEach((rowEls, ri) => rowEls.forEach((el, ci) => {
        const t = rows[ri] ? cellStr(rows[ri][cols[ci]]) : "";
        setVal(el, t); el.disabled = !on;
        el.parentNode.classList.toggle("has", !!t); el.parentNode.classList.toggle("off", !on);
        el.parentNode.classList.toggle("bad", ct[cols[ci]] === "number" && t !== "" && isNaN(Number(t)));
      }));
      const extra = rows.filter((r, i) => i >= B.cells.length && rowAny(f, r)).length;
      B.more.textContent = extra ? "+" + extra + "줄" : "＋ 줄"; B.more.classList.toggle("has", !!extra); B.more.disabled = !on;
    } else if (B.marks.length) {
      const v = valOf(f), sel = Array.isArray(v) ? v : (v ? [v] : []);
      B.marks.forEach((b) => { b.classList.toggle("on", sel.includes(b.dataset.label)); b.disabled = !on; });
    } else if (f.type === "choice") {
      if (f.multiple) B.ctl.textContent = (valOf(f) || []).join(", ");
      else {
        const otherOn = S.ot[f.key] !== undefined, sv = Array.isArray(S.v[f.key]) ? S.v[f.key][0] : S.v[f.key];
        if (B.ctl !== a) { if (otherOn) B.ctl.value = OTHER; else selSet(B.ctl, sv || ""); }
        B.ctl.classList.toggle("half", otherOn);
        if (B.other) { B.other.hidden = !otherOn; setVal(B.other, S.ot[f.key] || ""); B.other.disabled = !on; }
      }
      B.ctl.disabled = !on;
    } else if (f.type === "check") {
      const v = valOf(f);
      B.ctl.textContent = B.sq ? "" : (v ? "√" : ""); if (B.sq) B.sq.classList.toggle("on", v);
      B.ctl.setAttribute("aria-pressed", v ? "true" : "false"); B.ctl.disabled = !on;
    } else if (f.type === "image") {
      B.ctl.textContent = "";
      if (S.photos[f.key]) {
        const im = document.createElement("img"); im.alt = ""; im.src = S.photos[f.key]; B.ctl.appendChild(im);
        const t = pgText(S.pg[f.key]);
        if (t) { const cap = document.createElement("span"); cap.className = "vpg"; cap.textContent = t; B.ctl.appendChild(cap); }   // 촬영 위치
      }
      else B.ctl.textContent = S.rep && S.keep.includes(f.key) ? "원래 사진" : "📷 사진 넣기 · 파일 끌어 놓기";
      B.del.hidden = !(S.photos[f.key] || (S.rep && S.keep.includes(f.key))); B.ctl.disabled = !on;
    } else if (f.type === "table") {
      const n = valOf(f).length; B.ctl.textContent = n ? n + "줄 — 눌러서 고치기" : "표 쓰기…";
    } else {
      let v = S.v[f.key]; v = v == null ? "" : String(v); if (f.type === "datetime") v = v.replace(" ", "T");
      setVal(B.ctl, v); B.ctl.disabled = !on && !f.pick;   // 묶음의 글 칸은 숨어 있어도 눌러서 고를 수 있게(Tab 으로는 건너뜀)
      if (f.pick) B.ctl.tabIndex = on ? 0 : -1;
      B.box.classList.toggle("bad", f.type === "number" && v.trim() !== "" && isNaN(Number(v)));
    }
    B.box.classList.toggle("has", filled(f)); B.box.classList.toggle("off", !on);
    B.box.classList.toggle("need", !!f.required && f.type !== "check" && on && !filled(f));
    if (filled(f) || !on) B.box.classList.remove("miss");
    xvMark(f);
  }
  function fillDesk() { if (!D.built) return; for (const f of NAV) deskDraw(f); progress(); }
  function deskFocus(f, row, col) {                   // 지금 칸 안내(맨 위 막대 아래)
    const live = NAV.filter((x) => shown(x)), pos = live.indexOf(f) + 1;
    let name = f.label || f.key;
    if (f.type === "table" && row !== undefined) name += " · " + (row + 1) + "줄 · " + colsOf(f)[col];
    const tip = f.type === "choice" && (itemOf(f) || {}).marks ? "인쇄된 네모를 누르면 √" : (f.type === "check" ? "누르면 √" : (f.type === "image" ? "누르면 사진 파일 고르기" : ""));
    $("dInfo").innerHTML = '<span class="vpos">' + pos + "/" + live.length + "</span> <b>" + esc(name) + "</b>"
      + (f.required && f.type !== "check" ? ' <b class="req">*</b>' : "") + (f.unit ? ' <span class="vhint">(' + esc(f.unit) + ")</span>" : "")
      + (f.hint ? ' <span class="vhint">' + esc(f.hint) + "</span>" : "") + (tip ? ' <span class="vhint">' + esc(tip) + "</span>" : "")
      + '<span class="dkeys">Tab·Enter 다음 칸 · Shift+Tab 이전 칸 · Ctrl+휠 확대</span>';
    xvPreview(f, row || 0, col || 0);
    ctxOffer(f);
  }
  function deskMove(from, dir) {
    const list = D.order.filter((el) => !el.disabled && !el.hidden && el.offsetParent !== null && !el.closest(".dbox.pick.off"));   // 고르지 않은 묶음의 글 칸은 건너뜀
    const n = list[list.indexOf(from) + dir];
    if (n) n.focus(); else toast(dir > 0 ? "마지막 칸입니다 — 다 썼으면 '기록 보내기'를 누르세요." : "첫 칸입니다.", "ok");
  }
  dpages.addEventListener("keydown", (e) => {          // Enter = 다음 칸(여러 줄 칸은 Shift 없이 줄바꿈), Shift+Enter = 이전 칸
    const t = e.target;
    if (e.key !== "Enter" || e.isComposing || !t || t.tagName === "BUTTON" || t.tagName === "SELECT") return;
    if (t.tagName === "TEXTAREA" && !e.shiftKey && !e.ctrlKey) return;
    e.preventDefault(); deskMove(t, e.shiftKey && t.tagName !== "TEXTAREA" ? -1 : 1);
  });
  dview.addEventListener("wheel", (e) => { if (!(e.ctrlKey || e.metaKey)) return; e.preventDefault(); deskZoom(D.zoom * Math.exp(-e.deltaY * 0.0015)); }, { passive: false });
  $("dZin").addEventListener("click", () => deskZoom(D.zoom * 1.15));
  $("dZout").addEventListener("click", () => deskZoom(D.zoom / 1.15));
  $("dZpct").addEventListener("click", () => deskZoom(1));
  window.addEventListener("resize", () => { if (mode === "desk") deskZoom(); });
  $("vModeBtn").addEventListener("click", () => setMode(mode === "desk" ? "view" : "desk"));

  // ==================================================================== 종이 원본 대조(옮겨 적기 링크 ?t=)
  // 담당자 PC 가 작성된 종이 조사표를 양식 좌표로 펴서 올린 원본(쪽 그림 + 칸별 원본 신호)을 받아,
  //   · 지금 칸의 손글씨를 확대해 입력 창 위(휴대전화) · 입력란 위(데스크톱)에 보여 주고
  //   · 손글씨가 있는데 비어 있는 칸에 ✎ 를 표시하며(판독값은 보여 주지 않는다 — 사람이 먼저 스스로 옮겨 적게)
  //   · '기록 보내기'를 누르면 칸마다 원본과 대조(xvCompare — PC 의 core/cross_check 와 같은 규칙)해
  //     누락·종이에 없는 값·불일치·선택 불일치를 그 칸에 표시하고, 강한 판정을 확인(고치기·채택·그대로)할 때까지 보내지 않는다.
  //   · 보낸 기록에는 원본 id 와 칸별 대조 기록(meta.xv)이 붙어 담당자 PC 가 전사 품질(칸별 오류율·주의 칸)을 낸다.
  const TQ = F.t ? "&t=" + encodeURIComponent(F.t) : "";
  const CAUTION = new Set(Array.isArray(F.caution) ? F.caution : []);
  // list: 원본 목록 · sid/sheet: 지금 원본 · img: 쪽 번호 → 그림 주소 · res: 마지막 대조(칸 → 판정) · items: 표시한 칸의 기록
  // kept: '그대로' 확인한 칸 → 그때 값 · at: 미리보기 중인 칸 · orig: 쪽 그림을 원본으로 바꿔 보는 중
  const X = { on: !!F.t && !!VIEW, list: [], sid: null, sheet: null, img: new Map(), res: null, items: {}, kept: new Map(), at: null, orig: false, float: null, q: new Map() };
  function xvSig(f, row, col) {
    const s = X.sheet && X.sheet.signals && X.sheet.signals.cells ? X.sheet.signals.cells[f.key] : null;
    if (!s) return null;
    if (f.type === "table") return Array.isArray(s.cells) && s.cells[row] ? s.cells[row][col] || null : null;
    return s;
  }
  function xvType(f, col) { return f.type === "table" ? ((f.col_types || {})[colsOf(f)[col]] === "number" ? "number" : "text") : f.type; }
  function xvTyped(f, row, col) {
    if (f.type === "table") { const r = tableArr(f)[row]; return r ? cellStr(r[colsOf(f)[col]]) : ""; }
    return valOf(f);
  }
  function xvStr(v) { return v === true ? "√" : (v === false ? "" : (Array.isArray(v) ? v.join(", ") : String(v == null ? "" : v))).slice(0, 60); }
  function xvCells(f) {                               // 이 항목의 대조 칸 [칸 키, 줄, 열]
    const s = X.sheet && X.sheet.signals && X.sheet.signals.cells ? X.sheet.signals.cells[f.key] : null;
    if (!s || f.type === "title" || f.type === "image") return [];
    if (f.type === "table") {
      if (!Array.isArray(s.cells)) return [];
      const out = [], nc = colsOf(f).length;
      s.cells.forEach((row, ri) => (row || []).forEach((c, ci) => { if (ci < nc) out.push([f.key + "#" + ri + "," + ci, ri, ci]); }));
      return out;
    }
    return [[f.key, 0, 0]];
  }
  function xvRun() {                                  // 지금 값으로 칸마다 대조
    const out = {};
    for (const f of NAV) {
      if (!shown(f)) continue;
      for (const [ck, ri, ci] of xvCells(f)) { const r = xvCompare(xvType(f, ci), xvTyped(f, ri, ci), xvSig(f, ri, ci), spKind(f, ci) === "species" ? spKeyOf : undefined); if (r) out[ck] = Object.assign(r, { f, row: ri, col: ci }); }
    }
    return out;
  }
  function xvKeptOk(ck, r) { return X.kept.has(ck) && X.kept.get(ck) === xvStr(xvTyped(r.f, r.row, r.col)); }
  function xvStrong(v) { return v === "context" || XV_STRONG.includes(v); }
  function xvOpenItems() { return Object.entries(X.res || {}).filter(([ck, r]) => xvStrong(r.v) && !xvKeptOk(ck, r)); }
  async function xvGate(withSheet) {                  // 보내기 전 — 원본 대조(옮겨 적는 중이면) + 현장 맥락 검증. true 면 보내도 된다
    const res = withSheet ? xvRun() : {};
    Object.assign(res, await ctxRun());
    for (const [ck, r] of Object.entries(res)) {
      const cur = xvStr(xvTyped(r.f, r.row, r.col)), it = X.items[ck];
      if (it && cur !== it.last) { it.e = (it.e || 0) + 1; it.last = cur; }   // 표시한 뒤 값을 고쳤다
      if (r.v !== "ok" && !it) {
        const s = xvSig(r.f, r.row, r.col) || {};
        X.items[ck] = { v: r.v, t: cur, last: cur, o: r.o === undefined ? undefined : xvStr(r.o), c: s.conf, ink: s.ink, a: 0, k: 0, e: 0 };
      }
    }
    X.res = res;
    refreshMarks();
    const open = xvOpenItems();
    if (!open.length) return true;
    xvShow();
    const n = (v) => open.filter(([, r]) => r.v === v).length;
    status("확인할 칸 " + open.length + "개 — " + [["missing", "누락"], ["extra", "종이에 없는 값"], ["mismatch", "불일치"], ["choice", "선택 다름"], ["context", "현장 맥락"]]
      .filter(([v]) => n(v)).map(([v, t]) => t + " " + n(v)).join(" · ") + ". 확인한 뒤 다시 '기록 보내기'를 누르세요.", "err", 9000);
    return false;
  }
  function xvLog() {                                  // 보낼 기록에 붙는 대조 기록(담당자 PC 의 전사 품질)
    const res = X.res || xvRun(), n = { cells: Object.keys(res).length, missing: 0, extra: 0, mismatch: 0, weak: 0, choice: 0 }, items = {};
    for (const [ck, it] of Object.entries(X.items)) {
      if (n[it.v] !== undefined) n[it.v]++;
      const r = res[ck];
      items[ck] = { v: it.v, t: it.t, f: r ? xvStr(xvTyped(r.f, r.row, r.col)) : it.last, o: it.o, c: it.c, a: it.a || 0, k: X.kept.has(ck) ? 1 : 0, e: it.e || 0 };
    }
    const fieldsSeen = [...new Set(Object.values(res).map((r) => r.f.key))];
    return { sid: X.sid, ms: S.st ? Math.max(0, Date.now() - S.st) : 0, fields: fieldsSeen, n, items };
  }
  function xvEls(f) {                                 // 칸 키 → 화면 요소(지금 화면)
    const out = new Map();
    if (mode === "view") {
      const E = V.els.get(f.key); if (!E) return out;
      if (f.type === "table" && E.cells.length) E.cells.forEach((row, ri) => row.forEach((el, ci) => out.set(f.key + "#" + ri + "," + ci, el)));
      else out.set(f.key, E.box);
    } else if (mode === "desk") {
      const B = D.boxes.get(f.key); if (!B) return out;
      if (f.type === "table" && B.cells.length) B.cells.forEach((row, ri) => row.forEach((el, ci) => out.set(f.key + "#" + ri + "," + ci, el.parentNode)));
      else if (B.box) out.set(f.key, B.box);
    }
    return out;
  }
  const XCLS = { missing: "x-miss", extra: "x-extra", mismatch: "x-mis", weak: "x-weak", choice: "x-ch", context: "x-mis" };
  function xvMark(f) {                                // 칸 모양: ✎(손글씨 있는데 비움) · 대조·맥락 판정 · 주의 칸 · 자동·잠금
    if (mode !== "view" && mode !== "desk") return;
    const els = xvEls(f);
    for (const [ck, el] of els) {
      el.classList.remove("xink", "x-miss", "x-extra", "x-mis", "x-weak", "x-ch", "x-ok");
      el.classList.toggle("xcau", CAUTION.has(f.key));
      el.classList.toggle("dlock", LOCK.has(f.key));
      el.classList.toggle("xauto", AUTO.has(f.key) && !xvBlank(valOf(f)));
      if (!shown(f)) continue;
      const m = /#(\d+),(\d+)$/.exec(ck), ri = m ? Number(m[1]) : 0, ci = m ? Number(m[2]) : 0;
      const rc = X.res && X.res["ctx:" + ck], r = (X.res && X.res[ck]) || (rc && rc.v !== "ok" && !xvKeptOk("ctx:" + ck, rc) ? rc : null);
      const key = r === rc ? "ctx:" + ck : ck;
      if (r) { if (r.v !== "ok" && !xvKeptOk(key, r)) el.classList.add(XCLS[r.v]); else if (X.items[key]) el.classList.add("x-ok"); }
      else if (X.sheet) { const s = xvSig(f, ri, ci); if (s && typeof s.ink === "number" && xvBlank(xvTyped(f, ri, ci)) && xvHas(s)) el.classList.add("xink"); }
    }
    if (X.sheet) xvQ(f);
  }
  function xvQ(f) {                                   // 선택이 다른 인쇄 네모에 '?'
    const it = itemOf(f), r = X.res && X.res[f.key];
    const want = new Set(), on = r && r.v === "choice" && !xvKeptOk(f.key, r);
    if (on && it) {
      if (f.type === "check") { if (it.sq) want.add("__sq"); }
      else if (it.marks) { const a = new Set(xvList(valOf(f))), b = new Set(xvList(r.o)); for (const mk of it.marks) if (a.has(mk.label) !== b.has(mk.label)) want.add(mk.label); }
    }
    const P = it && (mode === "view" ? pageOf(it) : (D.pages.get(it.p) || null));
    const host = P && P.el, key = mode + ":" + f.key;
    let els = X.q.get(key);
    if (!els) { if (!want.size || !host) return; els = new Map(); X.q.set(key, els); }
    for (const [lab, el] of els) el.classList.toggle("on", want.has(lab));
    for (const lab of want) {
      if (els.has(lab) || !host) continue;
      const r0 = lab === "__sq" ? it.sq : ((it.marks || []).find((x) => x.label === lab) || {}).r;
      if (!r0) continue;
      const el = document.createElement("div"); el.className = "xq on"; place(el, r0); host.appendChild(el); els.set(lab, el);
    }
  }
  function refreshMarks() { for (const f of NAV) xvMark(f); }
  function xvTouchedCell(ck) {                        // 후보·원본대로로 바꾼 칸 하나의 판정만 지운다(같은 표의 다른 줄 판정은 남긴다)
    if (!X.res) return;
    const cell = ck.startsWith("ctx:") ? ck.slice(4) : ck;
    for (const k2 of Object.keys(X.res)) if ((k2.startsWith("ctx:") ? k2.slice(4) : k2) === cell) delete X.res[k2];
  }
  function xvTouched(f) {                             // 고친 칸은 판정 표시를 지운다(다음 '기록 보내기'에서 다시 대조)
    if (!X.res) return;
    for (const ck of Object.keys(X.res)) { const k = ck.startsWith("ctx:") ? ck.slice(4) : ck; if (k === f.key || k.startsWith(f.key + "#")) delete X.res[ck]; }
  }
  function xvRect(f, row, col) {
    const it = itemOf(f); if (!it) return null;
    if (f.type === "table" && it.cells && it.cells.rows[row] && it.cells.cols[col]) { const ry = it.cells.rows[row], cx = it.cells.cols[col]; return [cx[0], ry[0], cx[1], ry[1]]; }
    return it.r;
  }
  function xvCropTo(el, p, r, maxW, maxH) {           // 원본 쪽 그림의 칸 둘레를 el 크기에 맞춰 보여 준다
    const url = X.img.get(p), pg = VIEW && VIEW.pages.find((x) => x.page === p);
    if (!url || !pg || !r) { el.hidden = true; return false; }
    const ar = pg.h / pg.w;
    const gx = (r[2] - r[0]) * 0.12 + 0.004, gy = (r[3] - r[1]) * 0.3 + 0.003;   // 칸 밖으로 삐친 글씨까지
    const c = [Math.max(0, r[0] - gx), Math.max(0, r[1] - gy), Math.min(1, r[2] + gx), Math.min(1, r[3] + gy)];
    const cw = c[2] - c[0], chh = (c[3] - c[1]) * ar;
    const z = Math.min(maxW / cw, maxH / chh, 4800);   // 쪽 폭 1 → 픽셀(원본 그림 1600px 의 3배까지)
    el.style.width = Math.round(cw * z) + "px"; el.style.height = Math.round(chh * z) + "px";
    el.style.backgroundImage = 'url("' + url + '")';
    el.style.backgroundSize = Math.round(z) + "px " + Math.round(z * ar) + "px";
    el.style.backgroundPosition = (-c[0] * z).toFixed(1) + "px " + (-c[1] * ar * z).toFixed(1) + "px";
    el.hidden = false;
    return true;
  }
  function xvPreview(f, row, col) {                   // 지금 칸의 손글씨 확대
    X.at = f ? { f, row: row || 0, col: col || 0 } : null;
    const strip = $("xvPrev");
    if (!X.sheet || !f || !itemOf(f)) { strip.hidden = true; if (X.float) X.float.hidden = true; return; }
    const it = itemOf(f), r = xvRect(f, row, col);
    if (mode === "view") {
      if (X.float) X.float.hidden = true;
      const land = window.matchMedia && window.matchMedia("(orientation: landscape) and (max-height: 540px)").matches;
      xvCropTo(strip, it.p, r, Math.max(160, strip.parentNode.clientWidth - 4), land ? 64 : 92);
      strip.firstChild.textContent = "종이 원본";
    } else if (mode === "desk") {
      strip.hidden = true;
      const P = D.pages.get(it.p); if (!P) return;
      if (!X.float) { X.float = document.createElement("div"); X.float.className = "xvprev xvfloat"; X.float.innerHTML = '<span class="xvcap">종이 원본</span>'; }
      const fl = X.float;
      if (fl.parentNode !== P.el) P.el.appendChild(fl);
      const pw = P.el.clientWidth, ph = P.el.clientHeight;
      if (!xvCropTo(fl, it.p, r, Math.min(640, pw * 0.92), 170)) return;
      const w = parseFloat(fl.style.width), h = parseFloat(fl.style.height);
      let top = r[1] * ph - h - 10; if (top < 0) top = r[3] * ph + 10;
      fl.style.left = Math.max(0, Math.min(pw - w, r[0] * pw)) + "px"; fl.style.top = top + "px";
    }
  }
  function xvSetOrig(on) {                            // 쪽 그림 ↔ 종이 원본
    X.orig = !!on && !!X.sheet;
    $("vOrig").classList.toggle("on", X.orig);
    $("vOrig").innerHTML = X.orig ? '🖼<span class="tl"> 양식으로 보기</span>' : '🖼<span class="tl"> 원본 겹쳐 보기</span>';
    const swap = (img, p) => { if (!img) return; const u = X.orig ? X.img.get(p) : null; img.src = u || ("/api/forms/" + F.id + "/pages/" + p + "?" + KEYQ); };
    for (const P of V.pages) swap(P.el.querySelector("img"), P.page);
    for (const [p, P] of D.pages) swap(P.el.querySelector("img"), p);
  }
  function xvBadge() {
    const b = $("vSheet"); b.hidden = !X.on;
    const done = X.list.filter((s) => s.done).length;
    const cur = X.sheet ? X.list.findIndex((s) => s.sid === X.sid) + 1 : 0;
    b.textContent = "📄 원본" + (cur ? " " + cur + "/" + X.list.length : (X.list.length ? " " + done + "/" + X.list.length : ""));
    $("vOrig").hidden = !X.sheet || !(mode === "view" || mode === "desk");
  }
  async function xvFetch(path) {
    const r = await fetch("/api/forms/" + F.id + "/" + path + (path.includes("?") ? "&" : "?") + KEYQ + TQ);
    if (!r.ok) { let d = {}; try { d = await r.json(); } catch (e) {} throw Object.assign(new Error(d.error || ("오류 " + r.status)), { status: r.status }); }
    return r;
  }
  async function xvLoadList() {
    try { X.list = (await (await xvFetch("sheets")).json()).sheets || []; }
    catch (e) { if (e.status === 403) { X.on = false; status("옮겨 적기 링크의 키가 맞지 않습니다 — 담당자에게 새 링크를 받으세요.", "err", 9000); } else status("종이 원본 목록을 받지 못했습니다(" + e.message + ").", "warn"); }
    xvBadge();
  }
  function xvRenderList() {
    $("xsList").innerHTML = X.list.map((s, i) => '<li data-sid="' + esc(s.sid) + '" class="' + (s.sid === X.sid ? "cur" : "") + '"><span>' + (s.done ? "✅" : (s.sid === X.sid ? "✎" : "⬜")) + " " + (i + 1) + ". " + esc(s.name)
      + '<span class="muted">' + (s.done ? " · 보냄" : (s.sid === X.sid ? " · 쓰는 중" : "")) + "</span></span></li>").join("") || '<li class="muted">담당자가 올린 원본이 아직 없습니다.</li>';
  }
  async function xvOpen(sid, keepValues) {             // 원본 열기 — 쪽 그림을 받아 미리보기·대조 준비
    try {
      const d = await (await xvFetch("sheets/" + encodeURIComponent(sid))).json();
      const img = new Map();
      for (const p of d.pages || []) img.set(p, URL.createObjectURL(await (await xvFetch("sheets/" + encodeURIComponent(sid) + "/pages/" + p)).blob()));
      for (const u of X.img.values()) URL.revokeObjectURL(u);
      X.sheet = d; X.sid = sid; X.img = img; X.res = null; X.items = {}; X.kept = new Map();
      if (!keepValues || S.sheet !== sid) S.st = Date.now();
      S.sheet = sid; draftNow();
      xvSetOrig(X.orig);
      xvBadge(); refreshMarks();
      const f = mode === "view" ? NAV[cur.i] : (X.at && X.at.f);
      xvPreview(f, X.at ? X.at.row : cur.row, X.at ? X.at.col : cur.col);
      const i = X.list.findIndex((s) => s.sid === sid) + 1;
      toast("원본 " + (i || "") + (X.list.length ? "/" + X.list.length : "") + " · " + d.name + " — 칸을 누르면 그 칸의 손글씨가 크게 보입니다.", "ok", 5000);
      if (d.done && !keepValues) status("이미 옮겨 적어 보낸 원본입니다 — 다시 보내면 기록이 하나 더 생깁니다. 고치려면 '보낸 기록'에서 고치세요.", "warn", 9000);
      return true;
    } catch (e) {
      status("종이 원본을 열지 못했습니다(" + e.message + ").", "err");
      return false;
    }
  }
  function xvClose() {
    for (const u of X.img.values()) URL.revokeObjectURL(u);
    X.sheet = null; X.sid = null; X.img = new Map(); X.res = null; X.items = {}; X.kept = new Map();
    S.sheet = null; S.st = 0;
    xvSetOrig(false); xvBadge(); refreshMarks(); xvPreview(null);
  }
  async function xvNext() {                           // 보낸 뒤 — 다음 옮겨 적을 원본
    const was = X.sid;
    await xvLoadList();
    const i = X.list.findIndex((s) => s.sid === was);
    const nx = X.list.slice(i + 1).find((s) => !s.done) || X.list.find((s) => !s.done && s.sid !== was);
    if (nx && await xvOpen(nx.sid)) return true;
    xvClose();                                        // 못 열었으면 앞 원본을 남겨 두지 않는다(다음 기록이 엉뚱한 원본에 붙지 않게)
    if (!nx) status("올라온 종이 원본을 모두 옮겨 적었습니다.", "ok", 8000);
    return false;
  }
  async function xvPick(sid) {
    if (sid === X.sid) { $("xsDrawer").hidden = true; return; }
    if (hasContent() && !confirm("지금 쓰던 내용을 지우고 다른 원본을 옮겨 적을까요?")) return;
    $("xsDrawer").hidden = true;
    reset(true);
    await xvOpen(sid);
  }
  function xvShow() {                                 // 대조 결과 목록(보내기 전 확인)
    const order = (ck) => { const r = X.res[ck]; return NAV.indexOf(r.f) * 100000 + r.row * 100 + r.col; };
    const rows = Object.keys(X.res || {}).filter((ck) => X.res[ck].v !== "ok").sort((a, b) => order(a) - order(b));
    const MSG = { missing: "종이에는 적혀 있는데 비어 있습니다", extra: "종이에는 비어 있는데 값이 있습니다(다른 칸에 적었는지 확인)",
                  mismatch: "원본 판독과 다릅니다", weak: "원본 판독과 다를 수 있습니다(판독 신뢰도가 낮아 확인만 권합니다)", choice: "" };
    const NAME = { missing: "누락", extra: "종이에 없음", mismatch: "불일치", weak: "확인 권장", choice: "선택 다름", context: "현장 맥락" };
    $("xvList").innerHTML = rows.map((ck) => {
      const r = X.res[ck], f = r.f, kept = xvKeptOk(ck, r);
      const name = (f.label || f.key) + (f.type === "table" ? " · " + (r.row + 1) + "줄 · " + colsOf(f)[r.col] : "");
      let msg = r.v === "context" ? r.msg : MSG[r.v], cand = "";
      if (r.v === "choice") msg = f.type === "check" ? (r.o ? "종이에는 √ 가 있습니다" : "종이에는 √ 가 없습니다") : "종이에서 고른 것: " + (xvList(r.o).join(", ") || "없음");
      else if (r.o !== undefined && r.o !== "") cand = ' — 원본 판독: <span class="xo">' + esc(xvStr(r.o)) + "</span>";
      const adopt = r.v !== "context" && r.o !== undefined && r.o !== "";
      const cands = r.v === "context" ? (r.cands || []).map((c, i) => '<button type="button" class="vmini" data-a="cand" data-i="' + i + '">' + esc(c.label) + "</button>").join("") : "";
      return '<li data-ck="' + esc(ck) + '" class="' + (kept ? "done" : "") + '"><span class="xb ' + r.v + '">' + NAME[r.v] + '</span><span class="xm"><b>' + esc(name) + "</b> " + esc(msg) + cand + (kept ? " · 그대로 두기로 함" : "") + "</span>"
        + '<span class="hbtns"><button type="button" class="vmini" data-a="go">이동</button>' + (adopt ? '<button type="button" class="vmini" data-a="adopt">원본대로</button>' : "") + cands
        + (xvStrong(r.v) && !kept ? '<button type="button" class="vmini" data-a="keep">그대로</button>' : "") + "</span></li>";
    }).join("") || '<li class="muted">다른 칸이 없습니다.</li>';
    const open = xvOpenItems().length, sheet = rows.some((ck) => X.res[ck].v !== "context");
    $("xvTitle").textContent = (sheet ? "원본 대조 결과" : "보내기 전 확인") + " — " + (open ? "확인할 칸 " + open + "개" : "모두 확인함");
    $("xvHint").textContent = open ? "칸을 고치거나 " + (sheet ? "'원본대로'(원본 판독 값으로 바꾸기)·" : "") + "후보를 누르거나 '그대로'(내가 쓴 값이 맞음)를 고른 뒤 '기록 보내기'를 다시 누르세요."
      : "모두 확인했습니다 — '기록 보내기'를 다시 누르면 보냅니다.";
    $("xvDrawer").hidden = false;
  }
  function xvGo(r) {
    $("xvDrawer").hidden = true;
    const f = r.f, i = NAV.indexOf(f);
    if (mode === "view") { if (i >= 0) go(i, r.row, r.col, { focus: false }); return; }
    if (mode === "desk") {
      const B = D.boxes.get(f.key); if (!B) return;
      const el = f.type === "table" && B.cells.length ? (B.cells[r.row] || [])[r.col] : (B.ctl || B.marks[0]);
      (el || B.box).scrollIntoView({ block: "center", behavior: "smooth" });
      if (el) setTimeout(() => el.focus({ preventScroll: true }), 250);
      return;
    }
    const el = qk("data-f", f.key); if (el) el.scrollIntoView({ block: "center", behavior: "smooth" });
  }
  function xvAdopt(ck, r) {                           // 원본 판독 값으로 바꾸기
    const f = r.f;
    const g = xvInts(r.o).map(Number), p2 = (n) => String(n).padStart(2, "0");
    if (r.v === "choice") S.v[f.key] = f.type === "check" ? !!r.o : xvList(r.o);
    else if (f.type === "table") { const rows = tableArr(f); while (rows.length <= r.row) rows.push({}); if (!rows[r.row]) rows[r.row] = {}; rows[r.row][colsOf(f)[r.col]] = String(r.o); }
    else if (f.type === "choice") {                   // 판독 글이 아니라 선택지로(원본 신호의 sel)
      const sel = xvList((xvSig(f, 0, 0) || {}).sel).filter((o) => (f.options || []).includes(o));
      if (!sel.length) { toast("원본 판독이 선택지와 맞지 않아 바꾸지 않았습니다 — 직접 고르세요.", "warn"); return; }
      S.v[f.key] = f.multiple ? sel : sel.slice(0, 1); delete S.ot[f.key];
    }
    else if (f.type === "date" && g.length === 3 && g[0] > 1900) S.v[f.key] = g[0] + "-" + p2(g[1]) + "-" + p2(g[2]);   // 입력란 형식(2026-05-13)
    else if (f.type === "time" && g.length >= 2) S.v[f.key] = p2(g[0]) + ":" + p2(g[1]);
    else if (f.type === "time" && g.length === 1 && String(g[0]).length >= 3) S.v[f.key] = p2(Math.floor(g[0] / 100)) + ":" + p2(g[0] % 100);
    else if (f.type === "datetime" && g.length >= 5) S.v[f.key] = g[0] + "-" + p2(g[1]) + "-" + p2(g[2]) + " " + p2(g[3]) + ":" + p2(g[4]);
    else if (["date", "time", "datetime"].includes(f.type)) { toast("원본 판독을 날짜·시각으로 읽지 못했습니다 — 직접 고치세요.", "warn"); return; }
    else S.v[f.key] = f.type === "number" ? String(xvNum(r.o) === null ? r.o : xvNum(r.o)) : String(r.o);
    if (X.items[ck]) X.items[ck].a = 1;
    X.kept.delete(ck);
    xvTouchedCell(ck);                                 // 판정은 다시 대조할 때까지 '바꿈'으로 둔다(표의 다른 줄 판정은 그대로)
    X.res[ck] = Object.assign({}, r, { v: "ok" });
    refreshAll(true);
  }
  $("xvList").addEventListener("click", (e) => {
    const b = e.target.closest && e.target.closest("[data-a]"); if (!b) return;
    const li = b.closest("[data-ck]"), ck = li && li.dataset.ck, r = ck && X.res && X.res[ck]; if (!r) return;
    if (b.dataset.a === "go") xvGo(r);
    else if (b.dataset.a === "adopt") { xvAdopt(ck, r); xvShow(); }
    else if (b.dataset.a === "cand") {                // 현장 맥락 후보(고친 좌표·구역 이름·관측 날씨·종명)
      const c = (r.cands || [])[Number(b.dataset.i)]; if (!c) return;
      c.apply();
      if (X.items[ck]) X.items[ck].a = 1;
      X.kept.delete(ck);
      xvTouchedCell(ck);
      X.res[ck] = Object.assign({}, r, { v: "ok" });
      saveDraft(); refreshAll(true); xvShow();
    }
    else if (b.dataset.a === "keep") { X.kept.set(ck, xvStr(xvTyped(r.f, r.row, r.col))); if (X.items[ck]) X.items[ck].k = 1; refreshMarks(); xvShow(); }
  });
  $("xvClose").addEventListener("click", () => { $("xvDrawer").hidden = true; });
  $("xvDrawer").addEventListener("click", (e) => { if (e.target.id === "xvDrawer") $("xvDrawer").hidden = true; });
  $("vSheet").addEventListener("click", async () => { await xvLoadList(); xvRenderList(); $("xsDrawer").hidden = false; });
  $("xsClose").addEventListener("click", () => { $("xsDrawer").hidden = true; });
  $("xsDrawer").addEventListener("click", (e) => { if (e.target.id === "xsDrawer") { $("xsDrawer").hidden = true; return; } const li = e.target.closest && e.target.closest("[data-sid]"); if (li) xvPick(li.dataset.sid); });
  $("vOrig").addEventListener("click", () => xvSetOrig(!X.orig));
  async function xvInit() {
    if (!X.on) return;
    await xvLoadList();
    if (!X.on) return;
    const want = S.sheet && X.list.some((s) => s.sid === S.sheet) ? S.sheet : null;
    if (want) { await xvOpen(want, true); return; }
    if (S.rep) return;                                // 보낸 기록을 고치는 중 — 원본은 그대로 두지 않는다
    const nx = X.list.find((s) => !s.done);
    if (nx && !hasContent()) await xvOpen(nx.sid);
    else if (!X.list.length) status("옮겨 적기 링크입니다 — 담당자가 종이 원본을 올리면 '📄 원본'에서 고를 수 있습니다.", "warn", 8000);
  }

  // ==================================================================== 현장 맥락(조사구역·좌표·날짜·날씨·조사자·종명) — 특허 기술설명자료 12절
  // 항목의 맥락 출처(f.ctx — PC 의 core/context.py 가 라벨로 정함)대로
  //   · 현장 입력: 처음 쓰기 시작하면 날짜·시작 시각, 위치를 받으면 조사구역(다각형 안·경계)·좌표(종이 표기)·기상 관측을 칸에 채운다
  //     (사람이 쓴 칸은 덮지 않는다). 조사자 링크(?p=서명 토큰)로 열면 조사자·조사 기관 칸을 프로필로 채우고 잠근다(서버도 확인).
  //   · 옮겨 적기·현장 모두: 보내기 전에 좌표가 조사구역 밖(한 자리 고친 후보)·목록에 없는 조사구역·종명·미래 날짜·관측과 다른 날씨를
  //     '현장 맥락' 항목으로 대조 결과에 함께 보여 준다(고치기·후보 채택·그대로).
  const ZONES = Array.isArray(F.zones) ? F.zones : [];
  const PKEY = "autodata_prof_" + F.id;
  let PROF = F.profile && F.tok ? { p: F.profile, tok: F.tok } : null;
  try {
    if (PROF) localStorage.setItem(PKEY, JSON.stringify(PROF));
    else if (!F.profileErr) { const s = JSON.parse(localStorage.getItem(PKEY) || "null"); if (s && s.tok && s.p) PROF = s; }
  } catch (e) {}
  // 프로젝트 회원(포털 /p/<프로젝트> 에서 로그인한 이 기기) — 보낸 사람·조사자 칸은 회원 이름, 기록은 '내 기록'으로 어느 기기에서든 고친다
  const MSK = F.project ? "autodata_ms_" + F.project : "";
  let MS = null;
  try { if (MSK) { const v = JSON.parse(localStorage.getItem(MSK) || "null"); if (v && v.token && v.name) MS = v; } } catch (e) {}
  const PORTAL = F.project ? "/p/" + F.project : "";
  function toPortal(next) { location.href = PORTAL + (next ? "?next=" + encodeURIComponent(location.pathname + "?" + KEYQ) : ""); }
  const ctxF = (k) => NAV.filter((f) => f.ctx === k);
  const LOCK = new Map();                             // 조사자 링크로 잠근 칸 → 값(옮겨 적기 링크에서는 잠그지 않는다 — 종이의 조사자가 따로 있다)
  if (PROF && !X.on) for (const [k, v] of [["surveyor", PROF.p.n], ["org", PROF.p.o], ["license", PROF.p.l]]) {   // 잠글 칸은 PC 가 정한 것(서버와 같게)
    const key = (def.locks || {})[k]; if (key && byKey.get(key) && v) LOCK.set(key, v);
  }
  if (!PROF && MS && MS.role === "surveyor" && !X.on) { const key = (def.locks || {}).surveyor; if (key && byKey.get(key)) LOCK.set(key, MS.name); }
  const AUTO = new Map();                             // 이 기록에서 자동으로 채운 칸 → 출처(위치·구역·기상·시계·종 목록) — 사람이 고치면 빠진다
  const OFFER = new Set();                            // 이 기록에서 '위치로 채우기'를 권한 칸(한 번만)
  let ctxStarted = false;
  function ctxLock() { for (const [k, v] of LOCK) S.v[k] = v; }
  function ctxEmpty(f) { return xvBlank(valOf(f)) || AUTO.has(f.key); }
  function ctxPut(f, v, src) { if (!f || LOCK.has(f.key)) return false; S.v[f.key] = v; AUTO.set(f.key, src || "자동"); return true; }
  function ctxMatchOpt(f, name) { const t = xvNorm(name); return (f.options || []).find((o) => xvNorm(o) === t) || (f.options || []).find((o) => xvDist(o, name) <= 1) || ""; }
  function ctxNameVal(f, name) { if (f.type !== "choice") return name; const o = ctxMatchOpt(f, name); return o ? [o] : null; }
  function ctxFmtOf(f) { return f.ctx_fmt === "dms" ? "dms" : "dec"; }
  function ctxRedraw() { saveDraft(); refreshAll(true); }
  function ctxCenter(z) {
    if (z.kind === "point") return { lat: z.pt[0], lon: z.pt[1] };
    const pts = z.kind === "line" ? z.line : ((z.polys || [])[0] || [])[0] || [];
    if (!pts.length) return null;
    if (z.kind === "line") { const m = pts[Math.floor(pts.length / 2)]; return { lat: m[0], lon: m[1] }; }
    return { lat: pts.reduce((a, p) => a + p[0], 0) / pts.length, lon: pts.reduce((a, p) => a + p[1], 0) / pts.length };
  }
  function ctxOnStart() {                             // 새 기록에 처음 쓰기 시작할 때 — 날짜·시작 시각(현장 입력만, 비어 있을 때만)
    if (ctxStarted) return;
    ctxStarted = true;
    if (X.on || S.rep) return;
    const d = ctxF("date")[0], t = ctxF("time")[0];
    if (d && xvBlank(valOf(d))) ctxPut(d, d.type === "datetime" ? today() + " " + nowHM() : today(), "기기 시계");
    if (t && xvBlank(valOf(t))) ctxPut(t, t.type === "datetime" ? today() + " " + nowHM() : nowHM(), "기기 시계");
  }
  function ctxOnGps(g, loud) {                        // 위치를 받을 때마다(더 정확해지면 자동 칸을 다시) — 조사구역·좌표·날씨
    if (X.on || S.rep || !g) return;
    if (!ctxStarted) ctxOnStart();                    // 위치를 받으면 기록을 시작한 것으로 — 날짜·시작 시각도
    const said = [];
    const la = ctxF("lat")[0], lo = ctxF("lon")[0], co = ctxF("coord")[0], zf = ctxF("zone")[0], zc = ctxF("zone_code")[0];
    const src = "기기 위치 ±" + (g.acc || "?") + "m";
    if (la && ctxEmpty(la) && ctxPut(la, ctxFmt(g.lat, ctxFmtOf(la)), src)) said.push(la.label || la.key);
    if (lo && ctxEmpty(lo) && ctxPut(lo, ctxFmt(g.lon, ctxFmtOf(lo)), src)) said.push(lo.label || lo.key);
    if (co && ctxEmpty(co) && ctxPut(co, ctxFmt(g.lat, ctxFmtOf(co)) + ", " + ctxFmt(g.lon, ctxFmtOf(co)), src)) said.push(co.label || co.key);
    if (ZONES.length && (zf || zc)) {
      const at = ctxZonesAt(g.lat, g.lon, g.acc || 0, ZONES);
      if (at.length) {
        const z = at[0].zone, v = zf ? ctxNameVal(zf, z.name) : null;
        if (zf && v && ctxEmpty(zf) && ctxPut(zf, v, "조사구역(" + (at[0].state === "edge" ? "경계" : "안") + ")")) said.push(z.name + (at[0].state === "edge" ? "(경계 — 확인)" : ""));
        if (zc && z.code && ctxEmpty(zc)) ctxPut(zc, z.code, "조사구역");
        if (loud && at.length > 1) toast("조사구역이 겹칩니다: " + at.map((x) => x.zone.name).join(", ") + " — 맞는 구역을 고르세요.", "warn", 8000);
      } else if (loud) said.push("조사구역 밖(±" + (g.acc || "?") + "m)");
    }
    if (said.length) { ctxRedraw(); if (loud) toast("📍 위치로 채움: " + said.join(" · "), "ok", 6000); }
    if (loud && def.weather) ctxFillWx(g.lat, g.lon);
  }
  async function ctxWx(lat, lon, at) {               // 5초 안에 못 받으면 포기(신호는 잡히는데 데이터가 안 될 때 보내기가 멈추지 않게)
    if (navigator.onLine === false) throw new Error("신호 없음");
    const ac = window.AbortController ? new AbortController() : null, tm = ac ? setTimeout(() => ac.abort(), 5000) : null;
    let r;
    try { r = await fetch("/api/forms/" + F.id + "/wx?" + KEYQ + "&lat=" + lat + "&lon=" + lon + (at ? "&at=" + encodeURIComponent(at) : ""), { signal: ac ? ac.signal : undefined }); }
    finally { clearTimeout(tm); }
    let d = {}; try { d = await r.json(); } catch (e) {}
    if (!r.ok) throw new Error(d.error || ("오류 " + r.status));
    return d;
  }
  async function ctxFillWx(lat, lon) {                // 지금 그 자리의 관측 → 양식의 날씨 선택지·기온
    const wf = ctxF("weather")[0], tf = ctxF("temp")[0];
    if (!(wf && ctxEmpty(wf)) && !(tf && ctxEmpty(tf))) return;
    try {
      const w = await ctxWx(lat, lon);
      const opt = wf ? (wf.type === "choice" ? ctxWeatherOpt(w.code, wf.options) : ctxWmo(w.code)) : "";
      const wsrc = "기상 관측 " + (w.src || "") + " " + String(w.time || "").replace("T", " ");
      if (wf && opt && ctxEmpty(wf)) ctxPut(wf, wf.type === "choice" ? [opt] : opt, wsrc);
      if (tf && typeof w.temp === "number" && ctxEmpty(tf)) ctxPut(tf, String(Math.round(w.temp * 10) / 10), wsrc);
      ctxRedraw();
      toast("🌤 날씨 자동: " + (opt || ctxWmo(w.code) || "-") + (typeof w.temp === "number" ? " · " + w.temp + "℃" : "") + " (Open-Meteo 관측 — 다르면 고치세요)", "ok", 7000);
    } catch (e) { toast("기상 자료를 받지 못했습니다(" + e.message + ") — 날씨를 직접 고르세요.", "warn"); }
  }
  function ctxOffer(f) {                              // 비어 있는 맥락 칸에 처음 오면 '위치로 채우기'를 한 번 권한다
    if (X.on || S.rep || !f || OFFER.has(f.key) || !ctxEmpty(f)) return;
    if (["zone", "zone_code", "lat", "lon", "coord"].includes(f.ctx) && navigator.geolocation) {
      OFFER.add(f.key);
      toast("이 칸은 위치로 채울 수 있습니다.", "ok", 6000, { label: "📍 위치로 채우기", fn: getGps });
    } else if (f.ctx === "weather" && def.weather) {
      OFFER.add(f.key);
      const z = ctxF("zone")[0], zn = z ? ctxFind(xvList(valOf(z))[0] || "", ZONES) : null, c = gps || (zn && ctxCenter(zn));
      toast("날씨를 그 자리의 기상 관측으로 채울 수 있습니다.", "ok", 6000, { label: "🌤 관측으로 채우기", fn: () => { if (c) ctxFillWx(c.lat, c.lon); else getGps(); } });
    }
  }
  // ---- 종 목록(국명·학명) — 종명 칸 추천·학명 자동·목록에 없는 이름 확인
  // SP.list[i] = [국명, 학명, KTSN, 계급(0 종·1 아종·2 변종·3 품종)] — 예전 종 목록([국명, 학명])은 KTSN 없이
  const SP_RARE_MIN = 20;                            // 그 자리·그 철 기록이 이만큼 쌓여야 '기록된 적 없는 종'을 확인한다
  const SP = { list: null, set: null, cho: null, sci: null, norm: null, jamo: null, idx: null, alias: null, aliasList: null, byKey: null, ver: "" };
  const NEED_SP = !!F.species && NAV.some((f) => f.ctx === "species" || Object.values(f.col_ctx || {}).includes("species"));
  function spCho(s) { let o = ""; for (const ch of xvNorm(s)) { const c = ch.codePointAt(0) - 0xAC00; o += c >= 0 && c < 11172 ? XV_CHO[Math.floor(c / 588)] : ch; } return o; }
  async function spLoad() {
    if (!NEED_SP) return;
    let list = null;                                  // 기기 저장소(IndexedDB)에 하루 보관 — localStorage 는 임시 저장(쓰던 기록)에 남겨 둔다
    try { const c = await store.get("sp_" + F.id, null); if (c && Date.now() - c.t < 86400000) list = c.l; } catch (e) {}
    if (!list) {
      try { const r = await fetch("/api/forms/" + F.id + "/species?" + KEYQ); if (r.ok) list = (await r.json()).species || []; } catch (e) {}
      if (list) store.set("sp_" + F.id, { t: Date.now(), l: list }, true);
    }
    const v2 = !!(list && !Array.isArray(list) && list.v === 2);   // 종 사전(국가생물종목록): {taxa: [[KTSN, 국명, 학명, 계급]], alias: [[이름, KTSN]]}
    const rawAlias = v2 && Array.isArray(list.alias) ? list.alias : [];
    SP.occ = new Map();                               // 출현 기록: 자리 → 달 → KTSN → 건수
    if (v2 && list.occ && typeof list.occ === "object") for (const [site, rows] of Object.entries(list.occ)) {
      const ms = new Map(); SP.occ.set(site, ms);
      for (const r of rows || []) { let m = ms.get(r[0]); if (!m) { m = new Map(); ms.set(r[0], m); } m.set(r[1], (m.get(r[1]) || 0) + (Number(r[2]) || 0)); }
    }
    if (v2) { SP.ver = list.ver || ""; list = (list.taxa || []).map((t) => [t[1] || t[2], t[2] || "", t[0], Number(t[3]) || 0]); }   // 국명이 없으면 학명으로
    else if (Array.isArray(list)) list = list.map((x) => [x[0], x[1] || "", "", 0]);
    if (!list || !list.length) return;
    SP.list = list;
    SP.norm = list.map((x) => xvNorm(x[0]));          // 한 번만 정리해 둔다(글자를 칠 때마다 4만 개를 다시 정리하지 않게)
    SP.jamo = SP.norm.map((k) => xvJamo(k));
    SP.set = new Set(SP.norm); SP.cho = list.map((x) => spCho(x[0])); SP.sci = new Map(list.map((x, i) => [SP.norm[i], x[1] || ""]));
    SP.idx = new Map(); SP.byKey = new Map(); SP.alias = new Map(); SP.aliasList = [];
    const put = (n, i) => { if (!n) return; const a = SP.idx.get(n); if (!a) SP.idx.set(n, [i]); else if (!a.includes(i)) a.push(i); };
    list.forEach((x, i) => { put(SP.norm[i], i); put(xvNorm(x[1]), i); put(spSci(x[1]), i); if (x[2]) SP.byKey.set(x[2], i); });
    for (const a of rawAlias) {                       // 이명 — 정명과 같은 글자면 정명이 먼저
      const i = SP.byKey.get(a[1]); if (i === undefined) continue;
      for (const n of [xvNorm(a[0]), spSci(a[0])]) if (n && !SP.idx.has(n) && !SP.alias.has(n)) SP.alias.set(n, i);
      if (/[가-힣]/.test(a[0])) SP.aliasList.push([a[0], xvNorm(a[0]), spCho(a[0]), i]);   // 추천에는 한글 이명만(학명 모양 차이는 찾기만)
    }
    const dl = document.createElement("datalist"); dl.id = "spList";
    dl.innerHTML = list.slice(0, 20000).map((x) => '<option value="' + esc(x[0]) + '">' + esc(x[1] || "") + "</option>").join("");
    document.body.appendChild(dl);
    if (D.built) for (const f of NAV) spAttach(f);
  }
  function spKind(f, col) { return f.type === "table" ? (f.col_ctx || {})[colsOf(f)[col]] : f.ctx; }
  function spSci(s) {                                 // 학명 비교 — 아속 괄호·명명자를 빼고 속·종(·아종…)만(core/species.sci_key 와 같은 규칙)
    const src = String(s || ""); if (!/[A-Za-z]/.test(src)) return "";
    const w = src.replace(/\([^)]*\)/g, " ").trim().split(/\s+/).filter(Boolean), mk = ["subsp.", "var.", "f.", "ssp."], keep = [];
    let author = false, nxt = false;                  // 명명자 뒤의 var.·subsp.·f. 도 따라간다('Rosa multiflora Thunb. var. adenochaeta')
    for (let i = 0; i < w.length; i++) {
      const x = w[i];
      if (i === 0) keep.push(x);
      else if (mk.includes(x)) { author = false; nxt = true; }
      else if (nxt || (!author && /^[a-z]/.test(x))) { keep.push(x); nxt = false; }
      else author = true;
    }
    return xvNorm(keep.join(" "));
  }
  function spResolve(name) {                          // 이름 → {i, row, alias(이명), many(같은 이름 여럿), cands} — 종 단위가 하나면 그것으로
    if (!SP.list || !SP.idx) return null;
    const n = xvNorm(name), s = spSci(name);
    let c = SP.idx.get(n) || null, alias = false;
    if (!c) { const a = SP.alias.get(n); if (a !== undefined) { c = [a]; alias = true; } }
    if (!c && s) { c = SP.idx.get(s) || null; if (!c) { const a = SP.alias.get(s); if (a !== undefined) { c = [a]; alias = true; } } }
    if (!c || !c.length) return null;
    const sp = c.filter((i) => !SP.list[i][3]);
    const i = sp.length === 1 ? sp[0] : c.slice().sort((a, b) => SP.list[a][3] - SP.list[b][3])[0];
    return { i, row: SP.list[i], alias, many: sp.length > 1 || (!sp.length && c.length > 1), cands: c.slice(0, 6) };
  }
  function spCommonNear(v, site, month, key) {       // 이름이 비슷하거나 같은 속이면서 그 자리·그 철에 기록된 종(이름 가까운 순·건수 순, 셋)
    const out = [], ms = SP.occ.get(site); if (!ms) return out;
    const qj = xvJamo(xvNorm(v)), lim = Math.max(2, Math.floor(qj.length / 3)), ki = SP.byKey.get(key);
    const gen = ki !== undefined ? String(SP.list[ki][1] || "").split(/\s+/)[0] : "", counts = new Map();
    for (const m of [((month + 10) % 12) + 1, month, (month % 12) + 1]) { const mm = ms.get(m); if (mm) for (const [k, c] of mm) counts.set(k, (counts.get(k) || 0) + c); }
    for (const [k, c] of counts) {
      const i = SP.byKey.get(k); if (i === undefined || k === key || !c) continue;
      const d = xvEdit(SP.jamo[i], qj), same = gen && String(SP.list[i][1] || "").split(/\s+/)[0] === gen;
      if (d <= lim || same) out.push({ i, row: SP.list[i], n: c, d });
    }
    return out.sort((a, b) => a.d - b.d || b.n - a.n).slice(0, 3);
  }
  function spSite() {                                 // 지금 기록의 자리 — 조사구역 칸, 없으면 좌표(0.1° 칸, core/species.site_key 와 같은 규칙)
    const zf = ctxF("zone")[0], z = zf && shown(zf) ? xvNorm(xvList(valOf(zf))[0] || "") : "";
    if (z) return "z:" + z;
    let la = null, lo = null;
    const lf = ctxF("lat")[0], of = ctxF("lon")[0];
    if (lf && of && !xvBlank(valOf(lf)) && !xvBlank(valOf(of))) { la = Number(valOf(lf)); lo = Number(valOf(of)); }
    else if (gps && !X.on) { la = gps.lat; lo = gps.lon; }   // 옮겨 적기(종이 원본)에서는 기기 위치가 조사 자리가 아니다
    if (!isFinite(la) || !isFinite(lo) || la === null || lo === null || (la === 0 && lo === 0)) return "";
    return "g:" + (Math.floor(la * 10) / 10).toFixed(1) + "," + (Math.floor(lo * 10) / 10).toFixed(1);
  }
  function spMonth() { const df = ctxF("date")[0], m = /(\d{4})\D{0,3}(\d{1,2})\D{0,3}(\d{1,2})/.exec(df ? String(valOf(df) || "") : ""); const n = m ? Number(m[2]) : 0; return n >= 1 && n <= 12 ? n : new Date().getMonth() + 1; }
  function spOcc(key, site, month) {                  // [그 종 건수, 전체 건수] — 그 자리(없으면 모든 자리)·앞뒤 한 달
    if (!SP.occ || !SP.occ.size) return [0, 0];
    const months = [((month + 10) % 12) + 1, month, (month % 12) + 1];
    let n = 0, tot = 0;
    for (const [s, ms] of SP.occ) {
      if (site && s !== site) continue;
      for (const m of months) { const mm = ms.get(m); if (!mm) continue; for (const [k, c] of mm) { tot += c; if (k === key) n += c; } }
    }
    return [n, tot];
  }
  function spKeyOf(name) { const r = spResolve(name); return r ? (r.row[2] || "i" + r.i) : ""; }   // 원본 대조용 분류군 식별자
  function spSciOf(name) { const r = spResolve(name); return r ? r.row[1] || "" : ""; }
  function spCell(f, row, col) { return f.key + (row !== undefined && row !== null ? "#" + row + "," + col : ""); }
  function spConvert(f, row, col, orig, i) {          // 이명 → 정명(원래 적은 이름은 S.tx 에 남겨 엑셀 원기재명으로)
    S.tx[spCell(f, row, col)] = { o: orig, k: SP.list[i][2] };
    spPick(f, row, col, SP.list[i][0], i);
  }
  function spTaxa(values) {                           // 보낼 때 — 종명 칸마다 분류군(KTSN)과 원래 적은 이름
    const out = {};
    if (!SP.list || !SP.byKey || !SP.byKey.size) return out;
    const one = (v, ck, outKey) => {                  // ck: 화면의 칸(S.tx 열쇠), outKey: 보내는 값의 칸(표는 빈 줄을 뺀 줄 번호 — PC 엑셀과 같게)
      if (!v) return;
      const t = S.tx[ck], r = spResolve(v);
      const keep = t && t.k && SP.byKey.has(t.k) && (t.o === v || SP.list[SP.byKey.get(t.k)][0] === v);
      const k = keep ? t.k : (r ? r.row[2] : "");
      if (!k) return;
      out[outKey] = t && keep && t.o && t.o !== v ? { k, o: String(t.o).slice(0, 80) } : { k };
    };
    for (const f of NAV) {
      if (!(f.key in values)) continue;
      if (f.type === "table") {
        const cols = colsOf(f); let n = 0;
        tableArr(f).forEach((r, ri) => { if (!r || !rowAny(f, r)) return; const at = n++; cols.forEach((c, ci) => { if (spKind(f, ci) === "species") one(cellStr(r[c]), spCell(f, ri, ci), spCell(f, at, ci)); }); });
      }
      else if (f.ctx === "species") one(cellStr(values[f.key]), f.key, f.key);
    }
    return out;
  }
  function spAutoSci(f) {                             // 종명이 목록과 같으면 비어 있는 학명 칸을 채운다
    if (!SP.list || !f) return;
    if (f.type === "table") {
      const cc = f.col_ctx || {}, sc = colsOf(f).find((c) => cc[c] === "sci"), spc = colsOf(f).find((c) => cc[c] === "species");
      if (!sc || !spc) return;
      for (const r of tableArr(f)) if (r && cellStr(r[spc]) && !cellStr(r[sc])) { const s = spSciOf(cellStr(r[spc])); if (s) r[sc] = s; }
    } else if (f.ctx === "species") {
      const sf = ctxF("sci")[0], s = spSciOf(cellStr(valOf(f)));
      if (sf && s && ctxEmpty(sf) && valOf(sf) !== s) { ctxPut(sf, s, "종 목록"); if (mode === "desk") deskDraw(sf); else if (mode === "view") drawField(sf); else fillList(); }
    }
  }
  function spSuggest(q, n) {                          // 앞글자·초성(ㅈㄷㅂㄹ)·자모 앞부분으로 찾기
    if (!SP.list) return [];
    const t = xvNorm(q); if (!t) return [];
    const onlyCho = /^[ㄱ-ㅎ]+$/.test(t), tj = xvJamo(t), out = [], seen = new Set();
    const occOn = !!(SP.occ && SP.occ.size), want = occOn ? n * 4 : n;   // 출현 기록이 있으면 넉넉히 찾아 그 자리·그 철에 흔한 종부터
    const push = (i) => { if (!seen.has(i) && out.length < want) { seen.add(i); out.push(SP.list[i]); } };
    for (let i = 0; i < SP.list.length && out.length < want; i++) { if (onlyCho ? SP.cho[i].startsWith(t) : SP.norm[i].startsWith(t)) push(i); }
    for (let i = 0; i < SP.list.length && out.length < want; i++) { if (!onlyCho && (SP.norm[i].includes(t) || SP.jamo[i].startsWith(tj))) push(i); }
    if (occOn && out.length > 1) {
      const site = spSite(), month = spMonth(), sc = new Map(out.map((x, j) => [x, [spOcc(x[2], site, month)[0], spOcc(x[2], "", month)[0], -j]]));
      out.sort((a, b) => { const p = sc.get(a), q = sc.get(b); return q[0] - p[0] || q[1] - p[1] || q[2] - p[2]; });
      out.length = Math.min(out.length, n);
    }
    for (const a of SP.aliasList || []) {             // 이명(옛 이름)으로 찾아도 정명을 — '옛 이름 → 정명' 으로 보인다
      if (out.length >= n) break;
      if ((onlyCho ? a[2] : a[1]).startsWith(t) && !seen.has(a[3])) { seen.add(a[3]); const r = SP.list[a[3]]; out.push([r[0], (r[1] ? r[1] + " · " : "") + "이명 " + a[0], r[2], r[3]]); }
    }
    return out;
  }
  function spNear(q) {                                // 자모 거리로 가까운 종명 셋 — 길이 차가 크면 거리를 재지 않는다
    if (!SP.list) return [];
    const qj = xvJamo(xvNorm(q)), lim = Math.max(2, Math.floor(qj.length / 3)), out = [];
    for (let i = 0; i < SP.list.length; i++) {
      if (Math.abs(SP.jamo[i].length - qj.length) > lim) continue;
      const d = xvEdit(SP.jamo[i], qj);
      if (d <= lim) out.push([d, SP.list[i]]);
    }
    return out.sort((a, b) => a[0] - b[0]).slice(0, 3).map((a) => a[1]);
  }
  function spPick(f, row, col, name, i) {             // 종명을 고르면 학명 칸도(비어 있으면) — i: 고른 분류군(같은 이름이 여럿일 때)
    const sci = i !== undefined && SP.list[i] ? SP.list[i][1] || "" : spSciOf(name);
    if (f.type === "table") {
      const rows = tableArr(f); while (rows.length <= row) rows.push({}); if (!rows[row]) rows[row] = {};
      rows[row][colsOf(f)[col]] = name;
      const sc = colsOf(f).find((c) => (f.col_ctx || {})[c] === "sci");
      if (sc && sci && !cellStr(rows[row][sc])) rows[row][sc] = sci;
    } else {
      S.v[f.key] = name;
      const sf = ctxF("sci")[0]; if (sf && sci && ctxEmpty(sf)) ctxPut(sf, sci, "종 목록");
    }
  }
  function spAttach(f) {                              // 데스크톱: 종명 입력란에 목록(브라우저가 글자로 걸러 보여 줌)
    if (!SP.list) return;
    const B = D.boxes.get(f.key); if (!B) return;
    if (f.type === "table") B.cells.forEach((row) => row.forEach((el, ci) => { if (spKind(f, ci) === "species") el.setAttribute("list", "spList"); }));
    else if (f.ctx === "species" && B.ctl && B.ctl.tagName === "INPUT") B.ctl.setAttribute("list", "spList");
  }
  function spChips(f, row, col, q) {                  // 휴대전화: 입력 창 아래 추천
    let box = $("vSugg");
    if (!SP.list || spKind(f, col) !== "species") { if (box) box.remove(); return; }
    if (!box) { box = document.createElement("div"); box.id = "vSugg"; box.className = "vchips"; $("vDyn").appendChild(box); }
    const got = spSuggest(q, 6).filter((x) => xvNorm(x[0]) !== xvNorm(q));
    box.innerHTML = got.map((x, i) => '<button type="button" class="vchip" data-i="' + i + '">' + esc(x[0]) + (x[1] ? ' <i class="muted">' + esc(x[1]) + "</i>" : "") + "</button>").join("");
    box.onclick = (e) => { const b = e.target.closest("[data-i]"); if (!b) return; const x = got[Number(b.dataset.i)]; spPick(f, row, col, x[0], x[2] && SP.byKey ? SP.byKey.get(x[2]) : undefined); changed(f); showPanel(true); };
  }
  // ---- 보내기 전 맥락 검증 → 대조 결과에 '현장 맥락' 항목(r.v = "context", r.msg, r.cands: [{label, apply}])
  function ctxSplit(s) { const m = String(s).split(/\s*[,/;]\s*|\s{2,}/).filter(Boolean); return m.length === 2 ? m : null; }
  function ctxM(d) { const a = Math.abs(d); return a >= 1000 ? (a / 1000).toFixed(1) + "km" : Math.round(a) + "m"; }
  async function ctxRun() {
    const out = {};
    const add = (f, msg, cands, row, col) => { out["ctx:" + f.key + (row !== undefined ? "#" + row + "," + col : "")] = { f, row: row || 0, col: col || 0, v: "context", msg, cands: cands || [] }; };
    const la = ctxF("lat")[0], lo = ctxF("lon")[0], co = ctxF("coord")[0], zf = ctxF("zone")[0], df = ctxF("date")[0];
    let latS = "", lonS = "", cf = null, pt = null;
    if (la && lo && shown(la) && shown(lo) && !xvBlank(valOf(la)) && !xvBlank(valOf(lo))) { latS = String(valOf(la)); lonS = String(valOf(lo)); cf = la; }
    else if (co && shown(co) && !xvBlank(valOf(co))) { const p = ctxSplit(valOf(co)); if (p) { [latS, lonS] = p; cf = co; } else add(co, "좌표를 읽을 수 없습니다 — '위도, 경도' 순으로 적어 주세요."); }
    const setLL = (a, b) => () => { if (cf === co) S.v[co.key] = a + ", " + b; else { S.v[la.key] = a; S.v[lo.key] = b; } };
    const zName = zf && shown(zf) ? (xvList(valOf(zf))[0] || "") : "";
    const zNamed = zName && ZONES.length ? ctxFind(zName, ZONES) : null;
    if (zName && ZONES.length && !zNamed) {
      const near = ZONES.map((z) => [xvDist(z.name, zName), z]).sort((a, b) => a[0] - b[0]).slice(0, 3).map((a) => a[1]);
      add(zf, "등록된 조사구역에 없는 이름입니다.", near.map((z) => ({ label: z.name, apply: () => { const v = ctxNameVal(zf, z.name); if (v) S.v[zf.key] = v; } })));
    }
    if (cf) {
      const lat = ctxParse(latS, "lat"), lon = ctxParse(lonS, "lon");
      if (lat === null || lon === null) add(cf, "좌표를 읽을 수 없습니다(도·분·초 또는 십진수로).");
      else if (!ctxKorea(lat, lon)) {
        const sw = ctxParse(lonS, "lat"), sl = ctxParse(latS, "lon");
        add(cf, "좌표가 한국 범위 밖입니다(" + lat.toFixed(4) + ", " + lon.toFixed(4) + ").", sw !== null && sl !== null && ctxKorea(sw, sl) ? [{ label: "위도·경도 바꾸기", apply: setLL(lonS, latS) }] : []);
      } else {
        pt = { lat, lon };
        if (ZONES.length) {
          const fixes = (z) => ctxFix(latS, lonS, z, 3).map((c) => ({ label: c.lat + ", " + c.lon + " (" + c.why + ")", apply: setLL(c.lat, c.lon) }));
          if (zNamed) {
            const [st, d] = ctxState(lat, lon, 30, zNamed);
            if (st === "out") { const other = ctxZonesAt(lat, lon, 30, ZONES)[0]; add(cf, "좌표가 '" + zNamed.name + "' 밖입니다(경계에서 약 " + ctxM(d) + ")" + (other ? " — 좌표는 '" + other.zone.name + "' 안입니다" : "") + ".", fixes(zNamed)); }
          } else if (!ctxZonesAt(lat, lon, 30, ZONES).length) {
            const near = ZONES.map((z) => [ctxState(lat, lon, 0, z)[1], z]).sort((a, b) => a[0] - b[0])[0];
            add(cf, "좌표가 어느 조사구역에도 들지 않습니다(가장 가까운 '" + near[1].name + "'에서 약 " + ctxM(near[0]) + ").", fixes(near[1]));
          }
        }
      }
    }
    if (!cf && zNamed && gps && !X.on) {
      const [st, d] = ctxState(gps.lat, gps.lon, gps.acc || 0, zNamed);
      if (st === "out") add(zf, "기기 위치(±" + gps.acc + "m)가 '" + zNamed.name + "'에서 약 " + ctxM(d) + " 떨어져 있습니다.", []);
    }
    if (df && shown(df)) {
      const v = String(valOf(df) || "").slice(0, 10);
      if (/^\d{4}-\d{2}-\d{2}$/.test(v) && v > today()) add(df, "조사일자가 오늘보다 뒤입니다.", [{ label: "오늘(" + today() + ")", apply: () => { S.v[df.key] = df.type === "datetime" ? today() + " " + nowHM() : today(); } }]);
    }
    const wf = ctxF("weather")[0];
    if (def.weather && wf && shown(wf) && !xvBlank(valOf(wf)) && !AUTO.has(wf.key)) {
      const loc = pt || (gps && !X.on ? gps : null) || (zNamed ? ctxCenter(zNamed) : null);
      const dv = df && /^\d{4}-\d{2}-\d{2}/.test(String(valOf(df) || "")) ? String(valOf(df)).slice(0, 10) : today();
      const tf = ctxF("time")[0], tm = tf ? /(\d{1,2}):(\d{2})/.exec(String(valOf(tf) || "")) : null;
      const tv = tm ? tm[1].padStart(2, "0") + ":" + tm[2] : (dv === today() ? nowHM() : "12:00");
      if (loc && dv <= today()) {
        try {
          const w = await ctxWx(loc.lat, loc.lon, dv + " " + tv);
          const why = ctxWeatherConflict(xvList(valOf(wf)).join(" "), w.code, w.precip);
          if (why) {
            const opt = wf.type === "choice" ? ctxWeatherOpt(w.code, wf.options) : ctxWmo(w.code);
            add(wf, "그날 그 시각의 기상 관측과 다릅니다(" + dv + " " + tv + " · " + why + ").", opt ? [{ label: opt, apply: () => { S.v[wf.key] = wf.type === "choice" ? [opt] : opt; } }] : []);
          }
        } catch (e) { /* 관측을 못 받으면 확인하지 않는다 */ }
      }
    }
    if (SP.list) for (const f of NAV) {
      if (!shown(f)) continue;
      const check = (v, row, col) => {
        if (!v) return;
        const r = spResolve(v), t = S.tx[spCell(f, row, col)];
        if (r && r.alias) {                           // 이명(옛 이름) — 정명으로 바꾸면 원래 적은 이름은 원기재명으로 남는다
          add(f, "이명(옛 이름)입니다 — 국가생물종목록" + (SP.ver ? "(" + SP.ver + ")" : "") + "의 정명은 ‘" + r.row[0] + "’" + (r.row[1] ? " (" + r.row[1] + ")" : "") + "입니다.",
            [{ label: "정명 ‘" + r.row[0] + "’ 으로 바꾸기(원기재명 ‘" + v + "’ 남김)", apply: () => spConvert(f, row, col, v, r.i) }], row, col);
          return;
        }
        if (r && r.many && SP.byKey.size && !(t && t.k && t.o === v)) {   // 같은 이름의 분류군이 여럿(종이 둘 이상) — 학명으로 고른다(KTSN 있는 종 사전만)
          add(f, "같은 이름의 분류군이 여럿입니다(‘" + v + "’) — 학명으로 고르세요.",
            r.cands.map((i) => ({ label: SP.list[i][0] + " (" + SP.list[i][1] + ")", apply: () => { S.tx[spCell(f, row, col)] = { o: v, k: SP.list[i][2] }; spPick(f, row, col, v, i); } })), row, col);
          return;
        }
        if (r) {                                      // 그 자리·그 철에 기록된 적 없는 종 — 이름이 비슷하거나 같은 속인 흔한 종을 후보로
          const key = t && t.k && t.o === v && SP.byKey.has(t.k) ? t.k : r.row[2];   // 같은 이름 중에 고른 분류군이면 그것으로
          const site = SP.occ && SP.occ.size && key ? spSite() : "";
          if (site) {
            const month = spMonth(), [nk, tot] = spOcc(key, site, month);
            if (tot >= SP_RARE_MIN && nk === 0) {
              const near = spCommonNear(v, site, month, key);
              add(f, "이 조사구역·" + month + "월 전후에 기록된 적이 없는 종입니다(‘" + v + "’, 같은 곳 기록 " + tot + "건) — 다른 종을 적지 않았는지 확인하세요.",
                near.map((x) => ({ label: x.row[0] + (x.row[1] ? " (" + x.row[1] + ")" : "") + " · 기록 " + x.n + "건", apply: () => spPick(f, row, col, x.row[0], x.i) })), row, col);
            }
          }
          return;
        }
        add(f, "종 목록에 없는 이름입니다(‘" + v + "’).", spNear(v).map((x) => ({ label: x[0] + (x[1] ? " (" + x[1] + ")" : ""), apply: () => spPick(f, row, col, x[0]) })), row, col);
      };
      if (f.type === "table") { const cols = colsOf(f); tableArr(f).forEach((r, ri) => cols.forEach((c, ci) => { if (spKind(f, ci) === "species" && r) check(cellStr(r[c]), ri, ci); })); }
      else if (f.ctx === "species") check(cellStr(valOf(f)), undefined, undefined);
    }
    return out;
  }

  // ==================================================================== 화면 바꾸기
  function setMode(m, persist) {
    if ((m === "view" || m === "desk") && !viewOk) m = "list";
    mode = m;
    if (persist !== false) { try { localStorage.setItem(MKEY + "2", m); } catch (e) {} }
    const paper = m === "view" || m === "desk";
    document.body.classList.toggle("vmode", paper);
    document.body.classList.toggle("dmode", m === "desk");
    $("vapp").hidden = !paper;
    $("vModeBtn").hidden = !(m === "desk" || (m === "view" && window.innerWidth >= 700));
    $("vModeBtn").textContent = m === "desk" ? "📱 한 칸씩 쓰기" : "🖥 양식에 바로 쓰기";
    if (m === "desk") {
      $("vTitle").textContent = def.title || "";
      document.body.classList.remove("kbd");
      $("vapp").style.height = ""; $("vapp").style.top = "";
      if (!D.built) buildDesk();
      deskZoom(); fillDesk();
    } else if (m === "view") {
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
    if (X.sheet) { xvSetOrig(X.orig); if (m !== "view") xvPreview(null); else xvPreview(NAV[cur.i], cur.row, cur.col); }
    xvBadge();
  }

  // ==================================================================== 사진 · 위치 · 보내기 · 대기열
  function takePhoto(key, inp) {
    const file = inp.files && inp.files[0];
    inp.value = "";
    return takePhotoFile(key, file);
  }
  async function takePhotoFile(key, file) {
    if (!file) return;
    if (file.type && !/^image\//i.test(file.type)) { status("사진(이미지) 파일이 아닙니다: " + file.name, "warn"); return; }
    try {
      const [url, g] = await Promise.all([shrink(file, 1280, 0.8), exifGps(file)]);   // 촬영 위치는 줄이기 전 원본에서(줄인 JPEG 에는 없다)
      S.photos[key] = url;
      if (g) S.pg[key] = g; else delete S.pg[key];
      if (S.drop) S.drop = S.drop.filter((k) => k !== key);
      savePhotos();
      const f = byKey.get(key);
      if (mode === "view") { changed(f); showPanel(); }
      else if (mode === "desk") deskChanged(f);
      else {
        const im = q('img[data-prev="' + CSS.escape(key) + '"]'); if (im) im.src = S.photos[key];
        const cap = qk("data-pg", key); if (cap) { const t = pgText(S.pg[key]); cap.textContent = t; cap.hidden = !t; }
        const box = qk("data-f", key); if (box) box.classList.remove("missing");
      }
      if (S.pg[key]) status("사진의 촬영 위치를 읽었습니다 — " + pgText(S.pg[key]), "ok", 4000);
    } catch (e) { status("사진을 읽지 못했습니다: " + e.message, "err"); }
  }
  function pgText(g) {                                // 사진 아래에 적는 촬영 위치
    if (!g || typeof g.lat !== "number" || typeof g.lon !== "number") return "";
    return "📍 " + g.lat.toFixed(6) + ", " + g.lon.toFixed(6) + (typeof g.alt === "number" ? " · " + Math.round(g.alt) + "m" : "") + (g.t ? " · " + g.t : "");
  }
  // 사진의 촬영 위치(EXIF GPS) — JPEG 의 APP1(Exif) → TIFF IFD0 → GPS IFD(0x8825). 촬영 시각은 Exif IFD(0x8769)의 DateTimeOriginal.
  // 휴대전화 브라우저는 앨범 사진의 위치를 지우고 넘기기도 한다 — 그때는 위치 없이(사진만) 넣는다.
  async function exifGps(file) {
    try {
      if (file.type && !/jpe?g/i.test(file.type)) return null;
      const d = new DataView(await file.slice(0, 262144).arrayBuffer());
      if (d.byteLength < 12 || d.getUint16(0) !== 0xFFD8) return null;
      let p = 2;
      while (p + 4 <= d.byteLength) {
        const mk = d.getUint16(p), len = d.getUint16(p + 2);
        if ((mk & 0xFF00) !== 0xFF00 || mk === 0xFFDA || len < 2) return null;
        if (mk === 0xFFE1 && p + 10 <= d.byteLength && d.getUint32(p + 4) === 0x45786966 && d.getUint16(p + 8) === 0) return tiffGps(d, p + 10);
        p += 2 + len;
      }
    } catch (e) {}
    return null;
  }
  function tiffGps(d, t) {
    const le = d.getUint16(t) === 0x4949;
    const u8 = (o) => d.getUint8(t + o), u16 = (o) => d.getUint16(t + o, le), u32 = (o) => d.getUint32(t + o, le);
    const ifd = (o) => { const n = u16(o), out = {}; for (let i = 0; i < n && i < 200; i++) { const e = o + 2 + i * 12; out[u16(e)] = { type: u16(e + 2), n: u32(e + 4), at: e + 8 }; } return out; };
    const sz = { 1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 9: 4, 10: 8 };
    const off = (tg) => (tg.n * (sz[tg.type] || 1) <= 4 ? tg.at : u32(tg.at));
    const ascii = (tg) => { if (!tg || tg.type !== 2) return ""; const o = off(tg); let s = ""; for (let i = 0; i < tg.n && i < 64; i++) { const c = u8(o + i); if (!c) break; s += String.fromCharCode(c); } return s.trim(); };
    const rats = (tg) => { if (!tg || (tg.type !== 5 && tg.type !== 10)) return null; const o = off(tg), a = []; for (let i = 0; i < tg.n && i < 4; i++) { const den = u32(o + i * 8 + 4); a.push(den ? u32(o + i * 8) / den : NaN); } return a; };
    const dms = (a) => (a && a.length >= 3 ? a[0] + a[1] / 60 + a[2] / 3600 : (a && a.length ? a[0] : NaN));
    const ifd0 = ifd(u32(4));
    if (!ifd0[0x8825]) return null;
    const g = ifd(u32(ifd0[0x8825].at));
    let lat = dms(rats(g[2])), lon = dms(rats(g[4]));
    if (ascii(g[1]).toUpperCase() === "S") lat = -lat;
    if (ascii(g[3]).toUpperCase() === "W") lon = -lon;
    if (!isFinite(lat) || !isFinite(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180 || (lat === 0 && lon === 0)) return null;
    const out = { lat: Math.round(lat * 1e6) / 1e6, lon: Math.round(lon * 1e6) / 1e6 };
    const alt = rats(g[6]);
    if (alt && isFinite(alt[0])) out.alt = Math.round((g[5] && u8(off(g[5])) === 1 ? -alt[0] : alt[0]) * 10) / 10;
    let when = "";
    if (ifd0[0x8769]) when = ascii(ifd(u32(ifd0[0x8769].at))[0x9003]);   // DateTimeOriginal "2026:10:21 10:31:05"(카메라 시각)
    if (!when) when = ascii(ifd0[0x0132]);
    const m = /^(\d{4}):(\d{2}):(\d{2})[ T](\d{2}):(\d{2})/.exec(when);
    if (m) out.t = m[1] + "-" + m[2] + "-" + m[3] + " " + m[4] + ":" + m[5];
    return out;
  }
  // 컴퓨터 — 사진 파일을 사진 칸에 끌어 놓기(탐색기·사진 앱에서). 여러 장이면 첫 장만
  const hasFiles = (e) => !!(e.dataTransfer && Array.from(e.dataTransfer.types || []).indexOf("Files") >= 0);
  function photoDrop(el, key) {
    el.addEventListener("dragover", (e) => { if (!hasFiles(e)) return; e.preventDefault(); e.stopPropagation(); e.dataTransfer.dropEffect = "copy"; el.classList.add("dragon"); });
    el.addEventListener("dragleave", (e) => { if (!el.contains(e.relatedTarget)) el.classList.remove("dragon"); });
    el.addEventListener("drop", (e) => {
      el.classList.remove("dragon");
      if (!hasFiles(e)) return;
      e.preventDefault(); e.stopPropagation();
      const f = byKey.get(key);
      if (f && !shown(f)) { status("'" + (f.label || f.key) + "' 은 조건에 맞을 때만 쓰는 칸입니다.", "warn"); return; }
      const files = Array.from(e.dataTransfer.files || []), file = files.find((x) => !x.type || /^image\//i.test(x.type));
      if (!file) { status("사진(이미지) 파일을 끌어 놓으세요.", "warn"); return; }
      if (files.length > 1) status("사진은 칸마다 한 장 — 첫 사진(" + file.name + ")을 넣었습니다.", "warn", 5000);
      takePhotoFile(key, file);
    });
  }
  // 사진 칸 밖에 떨어뜨린 파일이 이 페이지를 덮어 열지 않게(쓰던 내용이 사라지지 않게)
  window.addEventListener("dragover", (e) => { if (hasFiles(e)) e.preventDefault(); });
  window.addEventListener("drop", (e) => { if (hasFiles(e)) { e.preventDefault(); status("사진 파일은 사진 칸 위에 끌어 놓으세요.", "warn"); } });
  async function shrink(file, max, qq) {              // 원본을 다 풀지 않고 처음부터 작게 푼다(오래된 휴대전화에서 탭이 죽지 않게)
    if (window.createImageBitmap) {
      try {
        const probe = await createImageBitmap(file);
        const s = Math.min(1, max / Math.max(probe.width, probe.height)), w = Math.round(probe.width * s), h = Math.round(probe.height * s);
        probe.close && probe.close();
        const bm = s < 1 ? await createImageBitmap(file, { resizeWidth: w, resizeHeight: h, resizeQuality: "high" }) : await createImageBitmap(file);
        const c = document.createElement("canvas"); c.width = w; c.height = h;
        c.getContext("2d").drawImage(bm, 0, 0, w, h); bm.close && bm.close();
        return c.toDataURL("image/jpeg", qq);
      } catch (e) { /* 아래 방법으로 */ }
    }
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

  // 위치 — 계곡·숲에서는 한 번에 안 잡히므로 90초까지 계속 받으며 가장 정확한 값을 쓴다.
  // 새 기록으로 넘어가면(보내기·새로 쓰기) 받던 것을 멈춘다 — 앞 지점의 좌표가 다음 기록에 붙지 않게(gpsGen).
  let gpsWatch = null, gpsStopT = null, gpsGen = 0;
  function gpsSay(t, kind) { const o = $("gpsOut"); if (o) o.textContent = t; if (mode === "view" || mode === "desk") toast(t, kind || "ok"); }
  function gpsLabel() { $("vGps").textContent = gps ? "📍 ±" + gps.acc + "m" : "📍 위치"; }
  function stopGps() { if (gpsWatch !== null && navigator.geolocation) navigator.geolocation.clearWatch(gpsWatch); gpsWatch = null; clearTimeout(gpsStopT); }
  function getGps() {
    if (!navigator.geolocation) { gpsSay("이 기기에서 위치를 쓸 수 없습니다", "err"); return; }
    if (gpsWatch !== null) { gpsSay("위치를 찾는 중입니다 — 하늘이 트인 곳에서 잠시 기다리세요", "warn"); return; }
    gpsSay("위치 찾는 중… 하늘이 트인 곳에서 잠시 기다리세요", "warn");
    const t0 = Date.now(), gen = ++gpsGen; let best = null, gpsLoud = false;
    gpsWatch = navigator.geolocation.watchPosition((p) => {
      if (gen !== gpsGen) return;
      const acc = Math.round(p.coords.accuracy || 9999);
      if (!best || acc < best.acc) {
        best = { lat: +p.coords.latitude.toFixed(6), lon: +p.coords.longitude.toFixed(6), acc, t: new Date(p.timestamp || Date.now()).toISOString() };
        gps = best; if (!S.id) S.id = rid(16); draftNow(); gpsLabel();
        const loud = !gpsLoud && (acc <= 30 || Date.now() - t0 > 20000);   // 맥락 칸 채우기 — 처음 쓸 만한 정확도에서 알리고, 그 뒤엔 조용히 다듬기
        if (loud) gpsLoud = true;
        ctxOnGps(best, loud);
        gpsSay("📍 " + gps.lat + ", " + gps.lon + " (±" + acc + "m)" + (acc > 30 ? " — 더 정확해지는 중…" : ""), acc > 30 ? "warn" : "ok");
      }
      if (acc <= 15 || Date.now() - t0 > 90000) stopGps();
    }, (e) => { if (gen === gpsGen && !best) { stopGps(); gpsSay("위치를 얻지 못했습니다(" + e.message + ") — 다시 눌러 보세요", "err"); } },
    { enableHighAccuracy: true, timeout: 90000, maximumAge: 30000 });
    gpsStopT = setTimeout(stopGps, 95000);
  }

  // ---- 대기열(보낼 기록)과 보내지 못한 기록
  // 목록(작은 색인)과 기록 내용(사진 포함, 기록마다 한 키)을 따로 둔다 — 한 건 보낼 때마다 사진 전체를 다시 쓰지 않게.
  //   qi_<양식>: [{id, created, summary, rep, del}] · fi_<양식>: [{id, created, summary, rep, del, reason, at}] · qe_<기록 id>: 기록
  // 같은 기기의 다른 탭(설치한 앱 포함)과도 겹치지 않게 Web Locks, 없으면 이 탭 안에서만 차례로.
  const QI = "qi_" + F.id, FI = "fi_" + F.id, SKEY = "autodata_sender";
  let qlock = Promise.resolve();
  function withQ(fn) {
    if (navigator.locks && navigator.locks.request) return navigator.locks.request("autodata_q_" + F.id, fn);
    const p = qlock.then(fn); qlock = p.catch(() => {}); return p;
  }
  const loadQ = () => store.list(QI);
  const loadF = () => store.list(FI);
  const head = (e) => ({ id: e.id, created: e.created, summary: e.summary || "", rep: (e.meta || {}).replaces || "", del: !!(e.meta || {}).deleted });
  function addQ(entry) {
    return withQ(async () => {
      if (!(await store.set("qe_" + entry.id, entry))) return -1;
      const qq = await loadQ();
      if (!qq.some((x) => x.id === entry.id)) qq.push(head(entry));
      return (await store.set(QI, qq)) ? qq.length : -1;
    });
  }
  function dropQ(id) { return withQ(async () => { await store.set(QI, (await loadQ()).filter((x) => x.id !== id)); await store.del("qe_" + id); }); }
  function failQ(h, reason) {                       // 서버가 받지 않는 기록 — 버리지 않고 '보내지 못한 기록'으로 옮긴다
    return withQ(async () => {
      const ff = await loadF();
      if (!ff.some((x) => x.id === h.id)) ff.push(Object.assign({}, h, { reason, at: new Date().toISOString() }));
      if (await store.set(FI, ff)) await store.set(QI, (await loadQ()).filter((x) => x.id !== h.id));
    });
  }
  function retryFailed() {
    return withQ(async () => {
      const ff = await loadF(); if (!ff.length) return;
      const qq = await loadQ(), ids = new Set(qq.map((x) => x.id));
      for (const x of ff) if (!ids.has(x.id)) qq.push({ id: x.id, created: x.created, summary: x.summary, rep: x.rep, del: x.del });
      if (await store.set(QI, qq)) await store.set(FI, []);
    }).then(() => flush(true));
  }
  async function saveFailed() {                     // 기록을 파일로 — 담당자에게 따로 전할 수 있게
    const ff = await loadF(), qq = await loadQ(), out = { failed: [], waiting: [] };
    for (const x of ff) out.failed.push({ reason: x.reason, at: x.at, entry: await store.get("qe_" + x.id, null) });
    for (const x of qq) out.waiting.push(await store.get("qe_" + x.id, null));
    const data = Object.assign({ form: F.id, title: def.title || "", saved: new Date().toISOString() }, out);
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([JSON.stringify(data)], { type: "application/json" }));
    a.download = "오토다타_보내지못한기록_" + today() + ".json";
    document.body.appendChild(a); a.click(); setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 2000);
  }
  async function migrateQ() {                       // 예전 판(localStorage 에 기록을 통째로) 대기열 → 기기 저장소
    let old = []; try { old = JSON.parse(localStorage.getItem("autodata_q_" + F.id) || "[]"); } catch (e) {}
    if (!Array.isArray(old) || !old.length) return;
    const qq = await loadQ();
    for (const e of old) {
      if (!e || !e.id || qq.some((x) => x.id === e.id)) continue;
      if (!(await store.set("qe_" + e.id, e))) return;
      qq.push(head(e));
    }
    if (await store.set(QI, qq)) { try { localStorage.removeItem("autodata_q_" + F.id); } catch (e) {} }
  }

  // ---- 보낸 기록(이 기기) — 고쳐 보내기·지우기 요청에 쓰도록 쓴 값(sv·sot)·위치·사진 칸도 남긴다. 사진은 최근 10건만
  function histList() { try { return JSON.parse(localStorage.getItem(HKEY) || "[]"); } catch (e) { return []; } }
  function histSave(h) {
    h = h.slice(0, 30);
    for (let keep = h.length; keep >= 0; keep -= 5) {   // 기기 공간이 모자라면 오래된 기록의 값부터 덜어 낸다(마지막엔 모두)
      const hh = h.map((x, i) => (i >= keep ? Object.assign({}, x, { sv: undefined, sot: undefined }) : x));
      try { localStorage.setItem(HKEY, JSON.stringify(hh)); return; } catch (e) {}
    }
  }
  async function remember(e) {
    const m = e.meta || {};
    let h = histList().filter((x) => x.id !== e.id);
    const item = { id: e.id, t: ftime(e.created), created: e.created, s: e.summary || "", sender: m.sender || "", rep: m.replaces || "", del: !!m.deleted,
                   gps: m.gps || null, pk: Object.keys(e.photos || {}).concat(e._keep || []), sv: e._sv, sot: e._sot, sh: m.sheet || "",
                   pg: m.photo_gps || undefined, tx: e._tx || undefined };
    if (m.replaces) h = h.map((x) => (x.id === m.replaces ? Object.assign({}, x, m.deleted ? { deleted: true } : { fixed: e.id }) : x));
    h.unshift(item);
    if (e.photos && Object.keys(e.photos).length) await store.set("ph_" + e.id, e.photos, true);
    for (const old of h.slice(10)) if (old.ph !== false) { store.del("ph_" + old.id); old.ph = false; }
    histSave(h);
  }
  function sender() { try { return localStorage.getItem(SKEY) || ""; } catch (e) { return ""; } }
  function askSender(force) {
    let asked = false; try { asked = localStorage.getItem(SKEY) !== null; } catch (e) {}
    if (asked && !force) return;
    const v = prompt("보낸 사람 이름을 적어 주세요 — 기록에 함께 남아 담당자가 누가 보냈는지 압니다(비워 두어도 됩니다).", sender());
    if (v === null) { if (!asked) { try { localStorage.setItem(SKEY, ""); } catch (e) {} } return; }
    try { localStorage.setItem(SKEY, v.trim().slice(0, 40)); } catch (e) {}
    hist();
  }
  async function pendingFor() {                     // 고침·지우기 요청이 아직 대기 중인 원래 기록 id → 다시 고치면 기록이 둘이 된다
    const [qq, ff] = await Promise.all([loadQ(), loadF()]);
    return new Set(qq.concat(ff).map((x) => x.rep).filter(Boolean));
  }
  async function hist() {
    let qq = [], ff = [];
    try { [qq, ff] = await Promise.all([loadQ(), loadF()]); } catch (e) {}
    const pend = new Set(qq.concat(ff).map((x) => x.rep).filter(Boolean));
    const h = histList();
    let html = MS && !(PROF && !X.on)
      ? '<div class="hsend">프로젝트 회원: <b>' + esc(MS.name) + '</b> <button type="button" class="vmini" data-act="portal">내 기록 · 로그아웃</button></div>'
      : F.project && !(PROF && !X.on) && F.members_only
      ? '<div class="hsend">프로젝트에 로그인하지 않았습니다 <button type="button" class="vmini" data-act="login">로그인</button></div>'
      : PROF && !X.on
      ? '<div class="hsend">조사자 링크: <b>' + esc(PROF.p.n) + "</b>" + (PROF.p.o ? " · " + esc(PROF.p.o) : "") + ' <button type="button" class="vmini" data-act="forget">이 기기에서 지우기</button></div>'
      : '<div class="hsend">보낸 사람: <b>' + (sender() ? esc(sender()) : "이름 없음") + '</b> <button type="button" class="vmini" data-act="who">바꾸기</button></div>';
    if (ff.length) html += '<div class="hfail"><b>⚠ 보내지 못한 기록 ' + ff.length + "건</b><div>" + esc(ff[ff.length - 1].reason || "") + '</div><div class="hbtns"><button type="button" class="vmini" data-act="retry">다시 보내기</button><button type="button" class="vmini" data-act="save">파일로 저장</button></div></div>';
    if (qq.length) html += '<div class="hwait">⏳ 전송 대기 ' + qq.length + '건 — 신호가 잡히면 자동으로 보냅니다 <button type="button" class="vmini" data-act="flush">지금 보내기</button></div>';
    const ls = X.on ? null : lastSent();             // 옮겨 적기 링크는 종이 원본마다 따로 — 앞 기록 복사는 두지 않는다
    if (ls) html +='<div class="hcopy"><button type="button" class="btn ghost small" data-act="copy" data-id="' + esc(ls.id) + '">↺ 직전 기록(' + esc(ls.t) + (ls.s ? " " + esc(ls.s) : "") + ') 값으로 새로 쓰기</button></div>';
    html += '<ul class="hist">' + (h.map((x) => {
      const ic = x.del ? "🗑" : (x.rep ? "✏️" : "✅");
      const st = x.del ? " · 지우기 요청" : (x.deleted ? " · 지우기 요청함" : (x.fixed ? " · 고침" : (pend.has(x.id) ? " · 고침·지우기 대기 중" : (x.rep ? " · 고친 기록" : ""))));
      const copy = !X.on && !x.del && !x.deleted && x.sv ? '<button type="button" class="vmini" data-act="copy" data-id="' + esc(x.id) + '" title="이 기록의 값으로 새 기록을 씁니다">복사해 쓰기</button>' : "";
      const tools = !x.del && !x.deleted && !x.fixed && !pend.has(x.id) && x.sv ? '<span class="hbtns">' + copy + '<button type="button" class="vmini" data-act="edit" data-id="' + esc(x.id) + '">고치기</button><button type="button" class="vmini" data-act="delreq" data-id="' + esc(x.id) + '">지우기 요청</button></span>'
        : (copy ? '<span class="hbtns">' + copy + "</span>" : "");
      return "<li><span>" + ic + " " + esc(x.t) + " " + esc(x.s || "") + '<span class="muted">' + esc(st) + "</span></span>" + tools + "</li>";
    }).join("") || '<li class="muted">아직 없음</li>') + "</ul>";
    $("hist").innerHTML = html; $("vHist").innerHTML = html;
    $("vHistBtn").textContent = "보낸 기록" + (h.length ? " " + h.length : "") + (qq.length ? " ⏳" + qq.length : "") + (ff.length ? " ⚠" + ff.length : "");
    $("vHistBtn").classList.toggle("alert", ff.length > 0);
  }
  function onHistClick(e) {
    const b = e.target.closest && e.target.closest("[data-act]"); if (!b) return;
    const a = b.dataset.act, x = histList().find((y) => y.id === b.dataset.id);
    if (a === "who") askSender(true);
    else if (a === "portal") toPortal(false);
    else if (a === "login") toPortal(true);
    else if (a === "forget") {                        // 함께 쓰는 기기 — 조사자 링크 정보를 지운다(다음부터 이 양식은 일반 링크로)
      if (!confirm("이 기기에 기억한 조사자 링크(" + PROF.p.n + ")를 지울까요?\n지운 뒤에는 이름을 직접 적어 보내고, 조사자 칸도 잠기지 않습니다.")) return;
      try { localStorage.removeItem(PKEY); } catch (x) {}
      location.replace(location.pathname + "?k=" + encodeURIComponent(F.key || ""));
    }
    else if (a === "flush") flush(true);
    else if (a === "retry") retryFailed();
    else if (a === "save") saveFailed();
    else if (a === "edit") startEdit(x);
    else if (a === "copy") startCopy(x);
    else if (a === "delreq") askDelete(x);
  }
  $("hist").addEventListener("click", onHistClick); $("vHist").addEventListener("click", onHistClick);
  function summary(values) {
    const first = NAV.find((f) => f.type === "text" && values[f.key]);
    return first ? String(values[first.key]).slice(0, 20) : "";
  }

  // ---- 보내기
  async function post(entry) {
    if (F.project && entry._mid && (!MS || MS.id !== entry._mid)) {   // 함께 쓰는 기기 — 다른 회원의 이름으로 올라가지 않게, 쓴 사람이 로그인할 때까지 둔다
      throw Object.assign(new Error("쓴 회원이 로그인해야 보냅니다"), { hold: entry._mn || "다른 회원" });
    }
    const body = {}; for (const k of ["id", "client_id", "created", "values", "photos", "meta"]) body[k] = entry[k];
    const txt = JSON.stringify(body);
    const ac = window.AbortController ? new AbortController() : null;
    const tm = ac ? setTimeout(() => ac.abort(), Math.min(600000, 45000 + txt.length / 8)) : null;   // 사진이 많으면 오래 기다린다(약 8KB/초 기준, 최대 10분)
    let r;
    const hd = { "content-type": "application/json" };
    if (MS) hd["x-member"] = F.project + "." + MS.token;
    try { r = await fetch(API, { method: "POST", headers: hd, body: txt, signal: ac ? ac.signal : undefined }); }
    finally { clearTimeout(tm); }
    let d = {}; try { d = await r.json(); } catch (e) {}
    if (r.status === 401 && d.login) {               // 로그인이 끊겼거나 가입한 조사자만 받는 양식 — 버리지 않고 기기에 두었다가 로그인 뒤 보낸다
      if (MS) { MS = null; try { localStorage.removeItem(MSK); } catch (e) {} }
      if (PORTAL) status("프로젝트에 로그인해야 보낼 수 있습니다 — 기록은 이 기기에 두었습니다.", "err", 0, { label: "로그인하러 가기", fn: () => toPortal(true) });
      throw new Error(d.error || "로그인이 필요합니다");
    }
    if ([400, 403, 404, 409, 410, 413].includes(r.status)) throw Object.assign(new Error(d.error || ("오류 " + r.status)), { fatal: true });
    if (!r.ok) throw new Error(d.error || ("오류 " + r.status));
    if (!d.ok) throw new Error("서버 응답을 확인하지 못했습니다");   // 와이파이 로그인 화면 등
    return d;
  }
  async function deliver(entry) {                   // 보내 보고, 신호가 없으면 대기열 — {r: "sent"|"queued"|"fatal"|"nostore"}
    try { const d = await post(entry); await remember(entry); return { r: "sent", dup: !!d.duplicate }; }
    catch (err) {
      if (err.fatal) return { r: "fatal", msg: err.message };
      const n = await addQ(entry);
      return n < 0 ? { r: "nostore" } : { r: "queued", n };
    }
  }
  let flushing = false;
  async function flush(manual) {
    if (flushing) return;
    flushing = true;
    let sent = 0, bad = 0;
    const held = new Set(), who = new Set();       // 다른 회원이 쓴 기록 — 건너뛰고 뒤의 기록은 보낸다
    try {
      let qq = await loadQ();
      if (!qq.length) { if (manual) status("보낼 기록이 없습니다.", "ok"); return; }
      status("대기 중인 기록 " + qq.length + "건을 보내는 중…", "warn");
      for (; ; qq = await loadQ()) {
        const h = qq.find((x) => !held.has(x.id));
        if (!h) break;
        const e = await store.get("qe_" + h.id, null);
        if (!e) { await failQ(h, "기기에서 기록 내용을 찾지 못했습니다"); bad++; continue; }
        try { await post(e); await remember(e); await dropQ(h.id); sent++; }
        catch (err) {
          if (err.hold) { held.add(h.id); who.add(err.hold); continue; }
          if (err.fatal) { await failQ(h, err.message); bad++; continue; }
          status("신호가 잡히면 자동으로 보냅니다 (대기 " + qq.length + "건)", "warn"); return;
        }
      }
      if (held.size) {
        status((sent ? "보냈습니다 " + sent + "건 · " : "") + [...who].join(", ") + " 님이 쓴 기록 " + held.size + "건은 그 사람이 로그인해야 보냅니다(이 기기에 둠).", "warn", 0,
               PORTAL ? { label: "로그인하러 가기", fn: () => toPortal(true) } : undefined);
        return;
      }
      if (bad) status("보냈습니다 " + sent + "건 · ⚠ 보내지 못한 기록 " + bad + "건 — '보낸 기록'에서 다시 보내거나 파일로 저장하세요.", "err", 12000);
      else status("대기 중이던 기록 " + sent + "건을 모두 보냈습니다.", "ok");
    } catch (e) {
      status("기기 저장소를 읽지 못했습니다 — 잠시 뒤 다시 시도합니다.", "warn");
    } finally { flushing = false; hist(); }
  }
  function validate() {
    const miss = NAV.filter((f) => f.required && f.type !== "check" && shown(f) && !filled(f));
    if (mode === "view") {
      stage.querySelectorAll(".vb.miss").forEach((el) => el.classList.remove("miss"));
      for (const f of miss) { const E = V.els.get(f.key); if (E) { E.box.classList.add("miss"); E.cells.forEach((r) => r.forEach((el) => el.classList.add("miss"))); } }
      if (miss.length) enter(NAV.indexOf(miss[0]), 1, false);
    } else if (mode === "desk") {
      dpages.querySelectorAll(".dbox.miss").forEach((el) => el.classList.remove("miss"));
      for (const f of miss) { const B = D.boxes.get(f.key); if (B && B.box) B.box.classList.add("miss"); }
      const B0 = miss.length ? D.boxes.get(miss[0].key) : null;
      if (B0) {
        const el = B0.ctl || B0.marks[0] || (B0.cells[0] || [])[0];
        B0.box.scrollIntoView({ block: "center", behavior: "smooth" });
        if (el) setTimeout(() => el.focus({ preventScroll: true }), 300);
      }
    } else {
      form.querySelectorAll(".f.missing").forEach((el) => el.classList.remove("missing"));
      let first = null;
      for (const f of miss) { const el = qk("data-f", f.key); if (el) { el.classList.add("missing"); if (!first) first = el; } }
      if (first) first.scrollIntoView({ behavior: "smooth", block: "center" });
    }
    return miss;
  }
  let sending = false;
  function busy(on) { sending = on; $("sendBtn").disabled = on || !!F.closed; $("vSend").disabled = on || !!F.closed; }
  async function send() {
    if (sending) return;
    if (F.closed) { status("입력이 닫힌 양식입니다. 담당자에게 문의하세요.", "err"); return; }
    const xv = !!X.sheet && S.sheet === X.sid;        // 종이 원본을 옮겨 적는 중 — 칸마다 대조하고, 다른 칸을 확인해야 보낸다
    if (xv) {
      busy(true);
      let ok = false;
      try { ok = await xvGate(true); } finally { busy(false); }   // 종이에 적혀 있는데 비운 필수 칸은 여기서 '누락'으로 잡힌다
      if (!ok) return;
      const miss = NAV.filter((f) => f.required && f.type !== "check" && shown(f) && !filled(f));
      // 남은 빈 필수 칸 = 종이 원본에도 비어 있는 칸 — 옮겨 적는 사람이 지어낼 수 없으니 확인만 받는다
      if (miss.length && !confirm("필수 항목 " + miss.length + "개가 비어 있습니다 — " + miss.slice(0, 4).map((f) => f.label || f.key).join(", ")
        + (miss.length > 4 ? " …" : "") + "\n종이 원본에도 비어 있으면 그대로 보낼까요?\n(취소를 누르면 그 칸으로 갑니다)")) { validate(); return; }
    } else {
      const miss = validate();
      if (miss.length) { status("필수 항목 " + miss.length + "개를 채워 주세요 — " + miss.slice(0, 3).map((f) => f.label || f.key).join(", ") + (miss.length > 3 ? " …" : ""), "err"); return; }
      busy(true);
      let ok = false;
      try { ok = await xvGate(false); } finally { busy(false); }  // 현장 맥락(구역 밖 좌표·목록에 없는 이름·관측과 다른 날씨 등)
      if (!ok) return;
    }
    const values = collect();
    const any = Object.values(values).some((v) => v === true || typeof v === "number" || (typeof v === "string" && v) || (Array.isArray(v) && v.length));
    const photos = {};
    for (const [k, v] of Object.entries(S.photos)) { const f = byKey.get(k); if (!f || shown(f)) photos[k] = v; }   // 숨은 조건 항목의 사진은 빼고
    const kept = (S.keep || []).filter((k) => !photos[k]);
    if (!any && !Object.keys(photos).length && !kept.length) { status("입력한 내용이 없습니다.", "warn"); return; }
    if (Object.keys(photos).length > 8) { status("사진은 기록 하나에 8장까지 보낼 수 있습니다.", "err"); return; }
    if (def.gps && !gps && !S.rep && !confirm("위치를 넣지 않았습니다. 위치 없이 보낼까요?\n(취소를 누르면 지금 위치를 찾습니다)")) { getGps(); return; }
    if ((!PROF || X.on) && !MS) askSender(false);      // 조사자 링크·프로젝트 회원이면 이름을 묻지 않는다
    const meta = {};
    if (gps) meta.gps = gps;
    if (PROF && PROF.p.n && !X.on) meta.sender = PROF.p.n; else if (MS) meta.sender = MS.name; else if (sender()) meta.sender = sender();
    if (S.rep) meta.replaces = S.rep;
    if (MS) meta.fs = { sv: S.v, sot: S.ot, tx: S.tx, sh: S.sheet || "" };   // 다른 기기에서도 이 기록을 고칠 수 있게 입력 상태를 함께(회원 기록만 서버가 보관)
    if (S.rep && S.drop && S.drop.length) meta.drop_photos = S.drop.slice();   // 고칠 때 지운 원래 사진
    const pgs = {}; for (const k of Object.keys(photos)) if (S.pg[k]) pgs[k] = S.pg[k];
    if (Object.keys(pgs).length) meta.photo_gps = pgs;  // 사진마다 촬영 위치 — 담당자 PC 의 엑셀 열·조사표 PDF 사진 아래 글
    if (S.sheet) meta.sheet = S.sheet;                 // 옮겨 적은 종이 원본
    if (PROF && PROF.tok && !X.on) meta.tok = PROF.tok;   // 조사자 링크 — 서버가 서명을 확인해 보낸 사람을 인증(옮겨 적기 링크에서는 보내지 않는다)
    const auto = {}; for (const [k, src] of AUTO) { const f = byKey.get(k); if (f && shown(f) && !xvBlank(valOf(f))) auto[k] = String(src).slice(0, 60); }
    if (Object.keys(auto).length) meta.auto = auto;    // 칸별 출처 — 기기·외부 자료로 채운 칸(증빙 PDF 의 '자' 표시)
    if (xv) meta.xv = xvLog();                         // 칸별 대조 기록 — 담당자 PC 의 전사 품질
    const tx = spTaxa(values); if (Object.keys(tx).length) meta.taxa = tx;   // 종명 칸의 분류군(KTSN)·원래 적은 이름 — 엑셀의 원기재명·학명·KTSN
    const fixing = !!S.rep, wasSheet = xv;
    const entry = { id: S.id || rid(16), client_id: clientId, created: new Date().toISOString(), values, photos, meta, summary: summary(values),
                    _mid: MS && MS.id ? MS.id : "", _mn: MS ? MS.name : "",
                    _sv: JSON.parse(JSON.stringify(S.v)), _sot: JSON.parse(JSON.stringify(S.ot)), _keep: kept, _tx: JSON.parse(JSON.stringify(S.tx)) };
    busy(true);
    try {
      let d = await deliver(entry);
      if (d.r === "sent" && d.dup) {                  // 앞서 보낸 같은 기록(탭이 닫히기 직전에 들어간 것)이 이미 있다 — 지금 값으로 고쳐 보낸다
        const again = Object.assign({}, entry, { id: rid(16), meta: Object.assign({}, meta, { replaces: entry.id }) });
        d = await deliver(again);
      }
      if (d.r === "sent" || d.r === "queued") {
        reset();
        // 같은 지점·같은 조건이 이어지는 기록 — 방금 보낸 값으로 이어 쓰기(바뀐 칸만 고쳐 보낸다)
        const again = fixing || wasSheet ? null : { label: "같은 값으로 이어 쓰기", fn: () => startCopy({ sv: entry._sv, sot: entry._sot, t: "방금 보낸 기록", s: entry.summary }) };
        if (d.r === "sent") status(fixing ? "고친 기록을 보냈습니다." : "보냈습니다. 다음 기록을 쓰세요.", "ok", again ? 9000 : 0, again);
        else status("신호가 없어 이 기기에 저장했습니다 — 신호가 잡히면 자동으로 보냅니다 (대기 " + d.n + "건)", "warn", again ? 9000 : 0, again);
        if (wasSheet) {                               // 다음 원본으로(고친 기록이면 원본 닫기)
          if (fixing) xvClose();
          else if (await xvNext()) status((d.r === "sent" ? "보냈습니다" : "이 기기에 저장했습니다") + " — 다음 원본을 열었습니다.", d.r === "sent" ? "ok" : "warn");
        }
      }
      else if (d.r === "nostore") alert("기기에 저장하지 못했습니다 — 입력한 내용은 지우지 않았습니다.\n사진 수를 줄이거나 신호가 있는 곳에서 다시 보내세요.");
      else status(d.msg, "err");
    } catch (e) {
      status("보내지 못했습니다(" + e.message + ") — 입력한 내용은 그대로 있습니다.", "err");
    } finally { busy(false); hist(); }
  }
  async function askDelete(x) {                     // 보낸 기록을 지워 달라는 요청 — 담당자 PC 에서 그 기록이 빠진다
    if (!x) return;
    if ((await pendingFor()).has(x.id)) { status("이 기록의 고침·지우기 요청이 아직 대기 중입니다 — 보내진 뒤에 다시 하세요.", "warn"); return; }
    if (!confirm("이 기록을 지워 달라고 요청할까요?\n" + x.t + " " + (x.s || "") + "\n(담당자 PC에서 이 기록이 빠집니다)")) return;
    askSender(false);
    const meta = { replaces: x.id, deleted: true }; if (sender()) meta.sender = sender();
    const entry = { id: rid(16), client_id: clientId, created: new Date().toISOString(), values: {}, photos: {}, meta, summary: "지우기 요청: " + (x.s || x.t) };
    const d = await deliver(entry);
    if (d.r === "sent") status("지우기 요청을 보냈습니다.", "ok");
    else if (d.r === "queued") status("신호가 없어 지우기 요청을 기기에 저장했습니다 — 신호가 잡히면 보냅니다.", "warn");
    else if (d.r === "nostore") status("기기에 저장하지 못했습니다 — 신호가 있는 곳에서 다시 요청하세요.", "err");
    else status(d.msg, "err");
    hist();
  }
  async function startEdit(x) {                     // 보낸 기록 고치기 — 그 기록의 값·위치·사진을 불러와 고친 뒤 '고쳐 보내기'
    if (!x || !x.sv) return;
    if ((await pendingFor()).has(x.id)) { status("이 기록의 고침·지우기 요청이 아직 대기 중입니다 — 보내진 뒤에 다시 고치세요.", "warn"); return; }
    if (hasContent() && !confirm("지금 쓰던 내용을 지우고 보낸 기록을 고칠까요?")) return;
    stopGps(); gpsGen++;
    S.v = JSON.parse(JSON.stringify(x.sv)); S.ot = JSON.parse(JSON.stringify(x.sot || {})); S.photos = {};
    S.tx = JSON.parse(JSON.stringify(x.tx || {}));   // 원기재명·고른 분류군도 그대로
    S.id = rid(16); S.rep = x.id; S.repT = x.t + (x.s ? " " + x.s : ""); S.drop = [];
    gps = x.gps || null;                            // 위치는 처음 기록 그대로(사무실에서 고쳐도 바뀌지 않게)
    const ph = await store.get("ph_" + x.id, null);
    if (ph && typeof ph === "object") S.photos = Object.assign({}, ph);
    S.pg = {}; for (const k of Object.keys(S.photos)) if (x.pg && x.pg[k]) S.pg[k] = x.pg[k];   // 다시 보내는 사진은 그 촬영 위치도
    S.keep = (x.pk || []).filter((k) => !S.photos[k]);   // 기기에 없는 원래 사진 — 담당자 PC 가 원래 기록의 사진을 그대로 쓴다
    S.orig = (x.pk || []).slice();
    S.sheet = x.sh || null; S.st = Date.now();           // 종이 원본을 옮겨 적은 기록이면 그 원본을 다시 열어 대조
    AUTO.clear(); OFFER.clear(); ctxStarted = true;      // 고치는 기록은 날짜·시각을 다시 채우지 않고, 자동 표시도 처음부터
    if (X.on && S.sheet) await xvOpen(S.sheet, true); else if (X.sheet) { const s = S.sheet; xvClose(); S.sheet = s; }
    draftNow(); savePhotos();
    $("vDrawer").hidden = true;
    editLabels(); refreshAll(false);
    if (def.gps) gpsLabel();
    status("보낸 기록(" + S.repT + ")을 고치는 중 — 고친 뒤 '고쳐 보내기'를 누르세요." + (S.keep.length ? " 사진을 다시 찍지 않으면 원래 사진이 그대로 쓰입니다." : ""), "warn", 8000);
  }
  // 포털 '내 기록'의 고치기(?edit=<기록 id>) — 서버에 둔 입력 상태로 불러온다(사진은 다시 찍지 않으면 원래 사진 그대로)
  async function editFromServer(eid) {
    try { history.replaceState(null, "", location.pathname + "?" + KEYQ); } catch (e) {}
    let d;
    try {
      const r = await fetch("/api/forms/" + F.id + "/mine?entry=" + encodeURIComponent(eid), { headers: { "x-member": F.project + "." + MS.token } });
      d = await r.json(); if (!r.ok) throw new Error(d.error || ("오류 " + r.status));
    } catch (e) { status("고칠 기록을 불러오지 못했습니다: " + e.message, "err"); return; }
    const e = (d.entries || [])[0], m = (e && e.meta) || {};
    if (!e || !m.fs) { status("이 기록은 고칠 수 있는 정보가 없습니다(예전 방식으로 보낸 기록).", "warn"); return; }
    const pk = (e.photos || []).map((p) => p.field);
    await startEdit({ id: e.id, t: ftime(e.created), s: summary(e.values || {}), sv: m.fs.sv || {}, sot: m.fs.sot || {}, tx: m.fs.tx || {},
                      gps: m.gps || null, pk, pg: m.photo_gps || undefined, sh: m.fs.sh || "" });
    const rv = (d.reviews || []).find((r) => r.entry_id === e.id && r.status === "fix");
    if (rv) {                                          // 보완 요청 메모 — 다른 알림에 덮이지 않게 따로 둔다
      const nb = document.createElement("div");
      nb.className = "status err"; nb.style.whiteSpace = "pre-wrap";
      nb.textContent = "✏️ 보완 요청" + (rv.by ? "(" + rv.by + ")" : "") + ": " + (rv.note || "확인해 고쳐 보내 주세요.");
      const st = document.getElementById("status"); st.parentNode.insertBefore(nb, st);
    }
  }
  // 직전(또는 고른) 기록의 값으로 새 기록 — 바뀐 칸만 고쳐 '새 기록'으로 보낸다(고쳐 보내기가 아님).
  // 날짜·시각·좌표·확인자처럼 기록마다 새로 넣는 칸과 사진, 잠긴 칸(조사자 링크)은 가져오지 않는다(날짜·시각은 쓰기 시작하면 자동으로 다시).
  // 조사지역·날씨 같은 칸은 이어지는 기록에서 같을 때가 많아 그대로 가져온다 — 다르면 고친다.
  const FRESH = new Set(["date", "time", "lat", "lon", "coord", "approver"]);
  function lastSent() { return histList().find((x) => x.sv && !x.del && !x.deleted) || null; }
  function startCopy(x) {
    if (!x || !x.sv) { status("불러올 보낸 기록이 없습니다 — 이 기기에서 보낸 기록만 불러올 수 있습니다.", "warn"); return; }
    if ((hasContent() || S.rep) && !confirm("지금 쓰던 내용을 지우고 이 기록의 값으로 새로 쓸까요?")) return;
    const sv = JSON.parse(JSON.stringify(x.sv)), sot = JSON.parse(JSON.stringify(x.sot || {}));
    reset(true);
    let n = 0;
    for (const f of fields) {
      if (!(f.key in sv) || f.type === "title" || f.type === "image" || LOCK.has(f.key) || FRESH.has(f.ctx)
          || f.type === "date" || f.type === "time" || f.type === "datetime") continue;   // 날짜·시각 칸은 새 기록마다 새로
      S.v[f.key] = sv[f.key]; if (sot[f.key] !== undefined) S.ot[f.key] = sot[f.key];
      if (filled(f)) n++;
    }
    S.id = rid(16); draftNow();
    $("vDrawer").hidden = true;
    refreshAll(false);
    status("'" + (x.t || "직전 기록") + (x.s ? " " + x.s : "") + "' 의 값 " + n + "칸을 불러왔습니다 — 바뀐 칸만 고쳐 새 기록으로 보내세요(날짜·시각·좌표·사진은 새로).", "ok", 8000);
  }
  function editLabels() {
    const t = S.rep ? "고쳐 보내기" : "기록 보내기", r = S.rep ? "고치기 취소" : "새로 쓰기";
    $("sendBtn").textContent = t; $("vSend").textContent = t; $("resetBtn").textContent = r; $("vReset").textContent = r;
  }
  function refreshAll(keep) {
    if (mode === "view") {
      drawAll();
      if (keep) showPanel(false);
      else { go(Math.max(0, visible(0, 1)), 0, 0, { focus: false, pan: false }); V.s = fitS(); V.ty = 0; clampT(); apply(true); }   // 새 기록은 쪽 전체가 보이게
    }
    else if (mode === "desk") { fillDesk(); if (!keep) dview.scrollTo({ top: 0, behavior: "smooth" }); }
    else { renderList(); if (!keep) window.scrollTo({ top: 0, behavior: "smooth" }); }
  }
  function undoable(msg, key, doIt) {               // 지우기 뒤 '되돌리기' — 지운 항목만 되돌린다(그사이 다른 칸에 쓴 값은 그대로)
    const before = { v: JSON.parse(JSON.stringify(S.v[key] === undefined ? null : S.v[key])), had: key in S.photos, photo: S.photos[key], pg: S.pg[key], drop: (S.drop || []).slice() };
    doIt();
    status(msg, "ok", 7000, { label: "되돌리기", fn: () => {
      if (before.v === null) delete S.v[key]; else S.v[key] = before.v;
      if (before.had) { S.photos[key] = before.photo; if (before.pg) S.pg[key] = before.pg; }
      S.drop = before.drop;
      savePhotos(); refreshAll(true);
    } });
  }
  function reset(keepSheet) {                       // keepSheet: 같은 종이 원본을 처음부터 다시 옮겨 적기
    stopGps(); gpsGen++;
    S.v = {}; S.ot = {}; S.photos = {}; S.pg = {}; S.id = null; S.rep = null; S.repT = ""; S.keep = []; S.drop = []; S.orig = []; S.sheet = null; S.st = 0; S.tx = {}; gps = null; clearDraft();
    X.res = null; X.items = {}; X.kept = new Map();
    ctxStarted = false; AUTO.clear(); OFFER.clear(); ctxLock();   // 새 기록 — 잠긴 칸은 다시 프로필 값으로
    if (keepSheet && X.sheet) { S.sheet = X.sid; S.st = Date.now(); draftNow(); }
    if (WANT_GPS) gpsLabel();
    editLabels(); refreshAll(false);
  }
  function askReset() {
    if (S.rep) { if (confirm("고치기를 그만둘까요? (보낸 기록은 그대로 남습니다)")) { reset(); if (X.sheet) xvClose(); } return; }
    if (!hasContent() || confirm("입력한 내용을 지우고 새로 쓸까요?" + (X.sheet ? "\n(같은 종이 원본을 처음부터 다시 옮겨 적습니다)" : ""))) reset(true);
  }
  $("sendBtn").addEventListener("click", send); $("vSend").addEventListener("click", send);
  $("resetBtn").addEventListener("click", askReset); $("vReset").addEventListener("click", askReset);

  // ---- 신호 · 기기 보관
  function netBadge() {
    const off = navigator.onLine === false;
    $("vNet").hidden = !off;
    if (off) status("신호 없음 — 쓰는 기록은 이 기기에 저장했다가 신호가 잡히면 보냅니다.", "warn", 5000);
  }
  window.addEventListener("online", () => { netBadge(); flush(); });
  window.addEventListener("offline", netBadge);
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") flush(); else draftNow(); });
  window.addEventListener("pagehide", draftNow);
  setInterval(() => { if (navigator.onLine !== false) flush(); }, 60000);   // '신호는 잡히는데 데이터가 안 되던' 상태에서 풀렸을 때
  function offlineSetup() {                         // 서비스 워커가 이 페이지와 쪽 그림을 기기에 보관 → 신호 없이도 링크가 열린다
    if (!("serviceWorker" in navigator) || !window.isSecureContext) return;
    const urls = [location.pathname + location.search];
    if (VIEW) for (const p of VIEW.pages) urls.push("/api/forms/" + F.id + "/pages/" + p.page + "?" + KEYQ);
    const OKEY = "autodata_off_" + F.id;
    navigator.serviceWorker.addEventListener("message", (e) => {
      const d = e.data || {};
      if (d.type !== "cached" || d.ok !== d.total) return;
      let first = true; try { first = !localStorage.getItem(OKEY); localStorage.setItem(OKEY, String(Date.now())); } catch (x) {}
      if (first) status("이 양식을 기기에 저장했습니다 — 신호가 없는 곳에서도 이 링크로 다시 열 수 있습니다.", "ok", 6000);
    });
    navigator.serviceWorker.register("/f/sw.js", { scope: "/f/" }).then(() => navigator.serviceWorker.ready)
      .then((reg) => { const w = navigator.serviceWorker.controller || reg.active; if (w) w.postMessage({ type: "cache", urls }); }).catch(() => {});
    if (navigator.storage && navigator.storage.persist) navigator.storage.persist().catch(() => {});
  }
  function inAppNotice() {                          // 카카오톡 등 앱 안 브라우저 — 기록이 그 앱 안에만 남을 수 있다
    const ua = navigator.userAgent || "";
    const kakao = /KAKAOTALK/i.test(ua);
    if (!kakao && !/NAVER\(inapp|Line\/|Instagram|FBAN|FBAV|DaumApps|everytimeApp/i.test(ua)) return false;
    const act = kakao ? { label: "다른 브라우저로 열기", fn: () => { location.href = "kakaotalk://web/openExternal?url=" + encodeURIComponent(location.href); } } : null;
    status("앱 안의 브라우저로 열렸습니다 — 보내지 못한 기록이 이 앱 안에만 남을 수 있으니 크롬이나 사파리로 여세요.", "warn", 15000, act);
    return true;
  }

  (async () => {
    const restored = loadDraft();
    ctxLock();                                        // 조사자 링크 — 잠긴 칸은 늘 프로필 값
    setMode(mode);
    spLoad();
    if (F.profileErr) status("조사자 링크를 확인하지 못했습니다(" + F.profileErr + ") — 담당자에게 새 링크를 받으세요. 지금은 보낸 사람이 인증되지 않습니다.", "warn", 12000);
    else if (PROF && !X.on) status("조사자: " + PROF.p.n + (PROF.p.o ? " · " + PROF.p.o : "") + " — 조사자 칸은 이 링크로 채우고 잠갔습니다.", "ok", 6000);
    editLabels();
    if (def.gps) gpsLabel();
    try { await withQ(migrateQ); } catch (e) {}
    hist(); flush();
    offlineSetup();
    const dp = await store.get("dp_" + F.id, null);   // 쓰던 기록의 사진(그사이 새로 찍은 사진이 있으면 덮지 않는다)
    if (dp && dp.id && dp.id === S.id && dp.p && Object.keys(dp.p).length && !Object.keys(S.photos).length) {
      S.photos = dp.p; S.pg = dp.g && typeof dp.g === "object" ? dp.g : {}; refreshAll(true);
    }
    if (X.on) xvInit();                               // 옮겨 적기 링크 — 종이 원본 목록·이어 쓰던 원본
    const editId = new URLSearchParams(location.search).get("edit");
    if (editId && MS) await editFromServer(editId);
    if (inAppNotice()) return;
    if (F.closed) { busy(false); status("이 양식은 입력이 닫혔습니다. 담당자에게 문의하세요.", "warn", 8000); }
    else if (S.rep) status("보낸 기록(" + S.repT + ")을 고치던 중입니다 — 이어서 고치거나 '고치기 취소'를 누르세요.", "warn", 6000);
    else if (restored) status("쓰던 기록을 불러왔습니다 — 이어서 쓰거나 '새로 쓰기'로 지우세요.", "ok", 5000);
    if (navigator.onLine === false) netBadge();
    if (F.members_only && !MS) status("이 양식은 프로젝트에 가입한 조사자만 보낼 수 있습니다 — 먼저 로그인하세요.", "err", 0, { label: "로그인하러 가기", fn: () => toPortal(true) });
    if (F.notice) {                                    // 프로젝트 공지 — 닫으면 같은 공지는 다시 띄우지 않는다
      let seen = ""; try { seen = localStorage.getItem("autodata_nt_" + F.id) || ""; } catch (e) {}
      if (seen !== F.notice_at) {
        const nb = document.createElement("div");
        nb.className = "status warn"; nb.style.whiteSpace = "pre-wrap";
        nb.textContent = "📢 " + F.notice + "  ";
        const x = document.createElement("button"); x.type = "button"; x.className = "vmini"; x.textContent = "닫기";
        x.onclick = () => { nb.remove(); try { localStorage.setItem("autodata_nt_" + F.id, F.notice_at); } catch (e) {} };
        nb.appendChild(x);
        const st = document.getElementById("status"); st.parentNode.insertBefore(nb, st);
      }
    }
  })();
})();
`;
