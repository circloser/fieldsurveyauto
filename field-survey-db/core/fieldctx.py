"""현장 맥락(PC 쪽) — 조사구역·종 목록 올리기, 조사자 링크(서명 토큰) 발급·취소, 확인자 승인. 특허 기술설명자료 12절.

  upload_zones      GeoJSON·KML → core.context.load_zones → 오토다타 웹(입력 화면이 위치로 조사구역 칸을 채우고 좌표를 검증)
  upload_species    종 목록(CSV·엑셀: 국명·학명) → 웹(입력 화면 종명 추천·학명 자동·목록에 없는 이름 확인)
  issue_surveyor    조사자마다 '조사자 링크' = 공유 링크 + '&p=<토큰>'. 토큰 = base64url(프로필 JSON) + '.' + HMAC-SHA256(관리 키)
                    — 관리 키는 이 PC 와 웹만 알므로 PC 가 인터넷 없이 발급하고, 웹이 기록마다 서명을 확인해 보낸 사람을 인증한다.
  approve           PC 담당자가 기록을 승인 — 승인자·시각·기록 값의 해시를 남기고, 현장조사표 PDF·엑셀의 확인자 칸에 넣는다.
                    승인 뒤 값이 바뀌면(고쳐 보낸 기록) 해시가 달라 '승인 무효'.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import json
import secrets
import time
from datetime import datetime
from pathlib import Path

from core.forms import CloudClient, FormRegistry, FormsError, _atomic_write, _read_text


def _form(registry: FormRegistry, form_id: str) -> dict:
    f = registry.get(form_id)
    if not f:
        raise FormsError("없는 양식입니다.", 404)
    return f


# ------------------------------------------------------------------ 조사구역 · 종 목록

def upload_zones(registry: FormRegistry, client: CloudClient, form_id: str, data: bytes, name: str) -> dict:
    from core.context import load_zones
    form = _form(registry, form_id)
    try:
        zones = load_zones(data, name)
    except (ValueError, json.JSONDecodeError) as e:
        raise FormsError(f"조사구역 파일을 읽지 못했습니다: {e}") from None
    except Exception as e:  # noqa: BLE001 (XML 오류 등)
        raise FormsError(f"조사구역 파일을 읽지 못했습니다(GeoJSON·KML): {e}") from None
    client.set_zones(form_id, form["admin_key"], zones)
    _atomic_write(registry.folder(form_id) / "zones.json", json.dumps(zones, ensure_ascii=False))
    summary = [{"name": z["name"], "code": z.get("code", ""), "kind": z["kind"]} for z in zones]
    registry.update(form_id, zones=summary)
    return {"zones": summary}


def load_species(data: bytes, name: str) -> list[list[str]]:
    """종 목록 파일 → [[국명, 학명]]. 머리글에서 국명(국명·종명·한글명·국문명)·학명(학명·scientific) 열을 찾고, 없으면 앞의 두 열."""
    rows: list[list[str]] = []
    if name.lower().endswith((".xlsx", ".xlsm")):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        ws = wb.worksheets[0]
        rows = [["" if c is None else str(c).strip() for c in r] for r in ws.iter_rows(values_only=True)]
        wb.close()
    else:
        for enc in ("utf-8-sig", "cp949"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise FormsError("종 목록 파일의 글자를 읽지 못했습니다(UTF-8·CP949 CSV 또는 엑셀).")
        dialect = csv.Sniffer().sniff(text[:4000], delimiters=",\t;") if text.strip() else csv.excel
        rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), dialect)]
    rows = [r for r in rows if any(r)]
    if not rows:
        raise FormsError("종 목록이 비어 있습니다.")
    ko = sci = None
    for i, h in enumerate(rows[0]):
        t = h.replace(" ", "")
        if ko is None and any(k in t for k in ("국명", "종명", "한글명", "국문명", "한국명")):
            ko = i
        elif sci is None and ("학명" in t or "scientific" in t.lower()):
            sci = i
    body = rows[1:] if ko is not None else rows
    ko = 0 if ko is None else ko
    sci = (1 if ko == 0 else 0) if sci is None else sci
    out, seen = [], set()
    for r in body:
        k = r[ko].strip() if ko < len(r) else ""
        if not k or k in seen:
            continue
        seen.add(k)
        out.append([k[:60], (r[sci].strip() if sci < len(r) else "")[:80]])
    if not out:
        raise FormsError("종 목록에서 국명을 찾지 못했습니다(국명·학명 머리글이 있는 CSV·엑셀).")
    return out[:40000]


def upload_species(registry: FormRegistry, client: CloudClient, form_id: str, data: bytes, name: str) -> dict:
    form = _form(registry, form_id)
    sp = load_species(data, name)
    client.set_species(form_id, form["admin_key"], sp)
    registry.update(form_id, species_n=len(sp))
    return {"species": len(sp), "sample": sp[:5]}


# ------------------------------------------------------------------ 조사자 링크(서명 토큰)

def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode("ascii").rstrip("=")


def sign_token(admin_key: str, profile: dict) -> str:
    body = _b64(json.dumps(profile, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    sig = _b64(hmac.new(admin_key.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{sig}"


def verify_token(admin_key: str, token: str) -> dict | None:
    try:
        body, sig = token.split(".", 1)
        want = _b64(hmac.new(admin_key.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(want, sig):
            return None
        return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None


def issue_surveyor(registry: FormRegistry, form_id: str, name: str, org: str = "", license_no: str = "", days: int = 90) -> dict:
    form = _form(registry, form_id)
    name = " ".join(str(name or "").split())[:40]
    if not name:
        raise FormsError("조사자 이름을 적으세요.")
    days = max(1, min(int(days or 90), 730))
    prof = {"v": 1, "s": secrets.token_hex(6), "n": name, "o": " ".join(str(org or "").split())[:60],
            "l": " ".join(str(license_no or "").split())[:40], "e": int(time.time()) + days * 86400}
    tok = sign_token(form["admin_key"], prof)
    item = {"sid": prof["s"], "name": prof["n"], "org": prof["o"], "license": prof["l"],
            "expires": datetime.fromtimestamp(prof["e"]).strftime("%Y-%m-%d"), "exp": prof["e"],
            "url": f"{form['share_url']}&p={tok}", "revoked": False}
    registry.update(form_id, surveyors=[*(form.get("surveyors") or []), item])
    return item


def revoke_surveyor(registry: FormRegistry, client: CloudClient, form_id: str, sid: str) -> dict:
    form = _form(registry, form_id)
    lst = form.get("surveyors") or []
    item = next((s for s in lst if s.get("sid") == sid), None)
    if not item:
        raise FormsError("없는 조사자 링크입니다.", 404)
    client.revoke(form_id, form["admin_key"], sid, int(item.get("exp") or 0))   # 웹은 토큰 기한까지 취소 목록에 둔다
    for s in lst:
        if s.get("sid") == sid:
            s["revoked"] = True
    registry.update(form_id, surveyors=lst)
    return {"ok": True}


# ------------------------------------------------------------------ 확인자 승인

def value_hash(e: dict) -> str:
    """기록 값의 해시 — 값·사진 칸이 하나라도 바뀌면 달라진다(승인 무효 판정)."""
    body = json.dumps({"v": e.get("values") or {}, "p": sorted(k for k, v in (e.get("photos") or {}).items() if v)},
                      ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:20]


def _approvals_path(registry: FormRegistry, form_id: str) -> Path:
    return registry.folder(form_id) / "approvals.json"


def load_approvals(registry: FormRegistry, form_id: str) -> dict:
    try:
        d = json.loads(_read_text(_approvals_path(registry, form_id)))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError, FormsError):
        return {}


def approve(registry: FormRegistry, form_id: str, entry_id: str, name: str) -> dict:
    from core.forms import current_records
    _form(registry, form_id)
    name = " ".join(str(name or "").split())[:40]
    if not name:
        raise FormsError("승인자 이름을 적으세요.")
    cur, _ = current_records(registry.load_entries(form_id))
    e = next((x for x in cur if x.get("id") == entry_id), None)
    if not e:
        raise FormsError("현재 기록이 아닙니다(고쳐 보냈거나 삭제 요청을 받은 기록).", 404)
    ap = load_approvals(registry, form_id)
    ap[e.get("root") or e["id"]] = {"name": name, "at": datetime.now().strftime("%Y-%m-%d %H:%M"), "hash": value_hash(e), "id": e["id"]}
    _atomic_write(_approvals_path(registry, form_id), json.dumps(ap, ensure_ascii=False, indent=1))
    return approval_of(e, ap)


def unapprove(registry: FormRegistry, form_id: str, entry_id: str) -> None:
    from core.forms import current_records
    cur, _ = current_records(registry.load_entries(form_id))
    e = next((x for x in cur if x.get("id") == entry_id), None)
    ap = load_approvals(registry, form_id)
    if e and ap.pop(e.get("root") or e["id"], None) is not None:
        _atomic_write(_approvals_path(registry, form_id), json.dumps(ap, ensure_ascii=False, indent=1))


def approval_of(e: dict, ap: dict) -> dict | None:
    """현재 기록의 승인 — {name, at, valid}. 승인 뒤 값이 바뀌었으면 valid=False(승인 무효)."""
    a = ap.get(e.get("root") or e.get("id"))
    if not isinstance(a, dict):
        return None
    return {"name": a.get("name", ""), "at": a.get("at", ""), "valid": a.get("hash") == value_hash(e)}


# ------------------------------------------------------------------ 칸별 출처(증빙판 PDF)

_FIX = ("missing", "extra", "mismatch", "choice")


def provenance_of(definition: dict, e: dict) -> dict:
    """기록의 칸별 출처 글자 — 고(원본 대조 뒤 고침) > 확(대조 뒤 쓴 값 확인) > 인(조사자 링크 인증) > 자(기기·외부 자료) > 대(원본과 맞음)."""
    from core.sheets import _num
    m = e.get("meta") or {}
    out: dict = {}
    xv = m.get("xv") if isinstance(m.get("xv"), dict) else {}
    for k in xv.get("fields") if isinstance(xv.get("fields"), list) else []:
        out[str(k)] = "대"
    auto = m.get("auto") if isinstance(m.get("auto"), dict) else {}
    for k in auto:
        out[str(k)] = "자"
    if isinstance(m.get("auth"), dict) and not m.get("sheet"):
        seen = set()
        for f in definition.get("fields", []):
            if f.get("ctx") in ("surveyor", "org", "license") and f["ctx"] not in seen:
                seen.add(f["ctx"])
                out[f["key"]] = "인"
    for ck, it in (xv.get("items") if isinstance(xv.get("items"), dict) else {}).items():
        if not isinstance(it, dict) or str(ck).startswith("ctx:") or it.get("v") not in _FIX:
            continue
        k = str(ck).split("#", 1)[0]
        if it.get("a") or _num(it.get("e")) > 0:
            out[k] = "고"
        elif it.get("k") and out.get(k) != "고":
            out[k] = "확"
    return out


def proof_pages(registry: FormRegistry, form_id: str, definition: dict, e: dict) -> list[dict]:
    """종이 원본을 옮겨 적은 기록이면 원본 대조 증빙 쪽 — 펴 놓은 원본 + 같은 칸 좌표의 대조 결과."""
    from core import sheets
    from core.sheets import _num
    m = e.get("meta") or {}
    sid = m.get("sheet")
    xv = m.get("xv") if isinstance(m.get("xv"), dict) else {}
    if not isinstance(sid, str) or not sid:
        return []
    if not isinstance(xv.get("items"), dict):
        xv = {**xv, "items": {}}
    if not isinstance(xv.get("fields"), list):
        xv = {**xv, "fields": []}
    items = (definition.get("view") or {}).get("items") or {}
    marks_by_page: dict[int, list] = {}
    prov = provenance_of(definition, e)
    by_cell = {str(ck): it for ck, it in (xv.get("items") or {}).items() if isinstance(it, dict) and not str(ck).startswith("ctx:")}
    for k in xv["fields"]:
        it = items.get(str(k))
        if not it:
            continue
        cells = it.get("cells")
        flagged = [ck for ck in by_cell if ck == k or ck.startswith(k + "#")]
        if cells and flagged:
            for ck in flagged:
                try:
                    ri, ci = (int(x) for x in ck.split("#", 1)[1].split(","))
                except (IndexError, ValueError):
                    continue                               # 형식이 틀린 칸 키(휴대전화가 보낸 값)는 건너뜀
                if 0 <= ri < len(cells["rows"]) and 0 <= ci < len(cells["cols"]):
                    ry, cx = cells["rows"][ri], cells["cols"][ci]
                    x = by_cell[ck]
                    lab = "고" if x.get("a") or _num(x.get("e")) > 0 else ("확" if x.get("k") else "대")
                    marks_by_page.setdefault(int(it["p"]), []).append(([cx[0], ry[0], cx[1], ry[1]], lab))
            continue
        marks_by_page.setdefault(int(it["p"]), []).append((it["r"], prov.get(k, "대")))
    out = []
    for pno in sorted({int(it["p"]) for it in items.values()} or {0}):
        p = sheets.sheet_page(registry, form_id, sid, pno)
        if p:
            out.append({"title": f"종이 원본 대조 증빙 — 기록 {e.get('seq', '')} · {pno + 1}쪽 · 원본 {sid}", "image": str(p),
                        "marks": marks_by_page.get(pno, [])})
    return out


# ------------------------------------------------------------------ 기록 사이 시각·위치 연속성

def _when(definition: dict, e: dict) -> datetime | None:
    vals = e.get("values") or {}
    d = next((str(vals.get(f["key"]) or "") for f in definition.get("fields", []) if f.get("ctx") == "date"), "")
    t = next((str(vals.get(f["key"]) or "") for f in definition.get("fields", []) if f.get("ctx") == "time"), "")
    import re
    md, mt = re.search(r"(\d{4})-(\d{2})-(\d{2})", d), re.search(r"(\d{1,2}):(\d{2})", t or d)
    if md and mt:
        try:
            return datetime(int(md[1]), int(md[2]), int(md[3]), int(mt[1]), int(mt[2]))
        except ValueError:                             # '24:00'·'2026-02-30' 같은 값은 시각을 모르는 것으로
            return None
    try:
        from core.forms import _utc
        u = _utc(e.get("created"))
        return u.astimezone().replace(tzinfo=None) if u else None
    except Exception:  # noqa: BLE001
        return None


def _where(definition: dict, e: dict) -> tuple[float, float] | None:
    from core.context import in_korea, parse_coord
    vals = e.get("values") or {}
    by = {f.get("ctx"): f["key"] for f in definition.get("fields", []) if f.get("ctx")}
    if "lat" in by and "lon" in by:
        la, lo = parse_coord(vals.get(by["lat"]), "lat"), parse_coord(vals.get(by["lon"]), "lon")
        if in_korea(la, lo):
            return la, lo
    g = (e.get("meta") or {}).get("gps")
    if isinstance(g, dict) and isinstance(g.get("lat"), (int, float)) and isinstance(g.get("lon"), (int, float)):
        return float(g["lat"]), float(g["lon"])
    return None


def continuity(definition: dict, records: list[dict], max_kmh: float = 80.0, min_km: float = 2.0) -> list[dict]:
    """같은 조사자의 기록을 시각 순으로 놓고, 이어진 두 기록 사이를 그 시간에 갈 수 없는 거리면 표시한다
    (예: 10:00 가온천 → 10:05 20km 떨어진 탄천 — 시각·좌표 중 하나를 잘못 적었을 가능성)."""
    import math
    by: dict[str, list] = {}
    for e in records:
        m = e.get("meta") or {}
        who = (m.get("auth") or {}).get("s") if isinstance(m.get("auth"), dict) else None
        who = who or str(m.get("sender") or "") or str(e.get("client_id") or "")
        t, p = _when(definition, e), _where(definition, e)
        if t and p:
            by.setdefault(who, []).append((t, p, e))
    out = []
    for who, lst in by.items():
        lst.sort(key=lambda x: x[0])
        for (t1, p1, e1), (t2, p2, e2) in zip(lst, lst[1:]):
            km = math.hypot((p2[1] - p1[1]) * math.cos(math.radians((p1[0] + p2[0]) / 2)) * 111.32, (p2[0] - p1[0]) * 110.54)
            hours = max((t2 - t1).total_seconds() / 3600, 1 / 60)
            if km >= min_km and km / hours > max_kmh:
                out.append({"sender": str((e2.get("meta") or {}).get("sender") or who)[:40], "a": e1.get("seq"), "b": e2.get("seq"),
                            "km": round(km, 1), "minutes": round((t2 - t1).total_seconds() / 60), "kmh": round(km / hours)})
    return out


def with_approvals(definition: dict, entries: list[dict], ap: dict) -> list[dict]:
    """내보내기용 — 승인이 살아 있는 기록은 확인자 칸(맥락 approver)에 '이름 (승인 날짜)'를 넣은 사본."""
    keys = [f["key"] for f in definition.get("fields", []) if f.get("ctx") == "approver"]
    out = []
    for e in entries:
        a = approval_of(e, ap)
        if a and a["valid"] and keys:
            vals = dict(e.get("values") or {})
            if not str(vals.get(keys[0]) or "").strip():
                vals[keys[0]] = f"{a['name']} (승인 {a['at'][:10]})"
            e = {**e, "values": vals}
        out.append(e)
    return out
