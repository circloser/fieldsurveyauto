"""현장 맥락(PC 쪽) — 조사구역·종 목록 올리기, 조사자 링크(서명 토큰) 발급·취소, 확인자 승인. 특허 기술설명자료 12절.

  upload_zones      GeoJSON·KML → core.context.load_zones → 오토다타 웹(입력 화면이 위치로 조사구역 칸을 채우고 좌표를 검증)
  upload_species    종 목록(CSV·엑셀: 국명·학명) → 웹(입력 화면 종명 추천·학명 자동·목록에 없는 이름 확인)
  issue_surveyor    조사자마다 '조사자 링크' = 공유 링크 + '&p=<토큰>'. 토큰 = base64url(프로필 JSON) + '.' + HMAC-SHA256(관리 키)
                    — 관리 키는 이 PC 와 웹만 알므로 PC 가 인터넷 없이 발급하고, 웹이 기록마다 서명을 확인해 보낸 사람을 인증한다.
  approve           PC 담당자가 기록을 승인 — 승인자·시각·기록 값의 해시를 남기고, 현장조사표 PDF·엑셀의 확인자 칸에 넣는다.
                    승인 뒤 값이 바뀌면(고쳐 보낸 기록) 해시가 달라 '승인 무효'.
  request_fix       보완 요청(메모) — 웹에 알려 조사자 포털 '내 기록'에 보이고, 고쳐 보내면 '보완해 보냄'(review_of).
"""
from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import json
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path

from core.forms import CloudClient, FormRegistry, FormsError, client_for, _atomic_write, _read_text, _utc_now
from core.forms import is_project_copy as forms_is_copy
from core.net import http_open  # http·https 전용(file:// 등 열지 않음)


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


# 종 사전 파일(nsl·aliases·occurrence·gbif)을 읽고 고쳐 쓰는 일과 양식들에 다시 보내는 일은 한 번에 하나씩 —
# GBIF 가져오기(작업 스레드)와 화면의 이명·출현 기록 더하기·분류군 바꾸기가 겹쳐 서로의 변경을 덮어쓰지 않게.
_SPECIES_LOCK = threading.RLock()


def _species_locked(fn):
    def run(*a, **kw):
        with _SPECIES_LOCK:
            return fn(*a, **kw)
    run.__name__, run.__doc__ = fn.__name__, fn.__doc__
    return run


@_species_locked
def upload_species(registry: FormRegistry, client: CloudClient, form_id: str, data: bytes, name: str, groups=None) -> dict:
    """종 목록 올리기 — 국가생물종목록 엑셀이면 이 PC 의 종 사전으로 저장하고 조사 분류군만 웹에 보낸다(core/species).
    그 밖의 CSV·엑셀은 예전처럼 [국명, 학명] 목록."""
    from core import species
    form = _form(registry, form_id)
    if name.lower().endswith((".xlsx", ".xlsm")):
        try:
            nsl = species.parse_nsl(data, name)
        except FormsError:
            nsl = None                                   # 국가생물종목록 형식이 아니면 보통 종 목록으로
        if nsl:
            species.save_nsl(species.dir_of(registry), nsl)
            return use_nsl(registry, client, form_id, groups)
    sp = load_species(data, name)
    client.set_species(form_id, form["admin_key"], sp)
    registry.update(form_id, species_n=len(sp), sp_groups=None, sp_ver=None)
    return {"species": len(sp), "sample": sp[:5]}


@_species_locked
def use_nsl(registry: FormRegistry, client: CloudClient, form_id: str, groups=None, occ=None) -> dict:
    """이 PC 에 저장한 국가생물종목록 → 조사 분류군(관리분류군)만 골라 이 양식의 웹 종 사전으로.
    groups 를 주지 않으면 앞서 고른 것 → 양식 제목·템플릿 이름으로 짐작 → 그래도 없으면 고르라고 돌려준다(need_groups)."""
    from core import species
    form = _form(registry, form_id)
    root = species.dir_of(registry)
    nsl = species.load_nsl(root)
    if not nsl:
        raise FormsError("이 PC 에 저장된 국가생물종목록이 없습니다 — 먼저 목록 엑셀을 올리세요.", 400)
    allg = species.group_counts(nsl)
    names = {g["name"] for g in allg}
    groups = [g for g in (groups or []) if g in names]
    if not groups:
        groups = [g for g in (form.get("sp_groups") or []) if g in names] or \
            species.guess_groups(f"{form.get('title', '')} {form.get('template', '')}", nsl)
    if not groups:
        return {"need_groups": True, "groups": allg, "ver": nsl.get("ver", "")}
    aliases = species.load_aliases(root)
    if occ is None:
        occ = species_occurrence(registry, nsl, aliases)
    payload = species.web_payload(nsl, aliases, groups, occ)
    client.set_species(form_id, form["admin_key"], payload)
    n_occ = sum(r[2] for rows in (payload.get("occ") or {}).values() for r in rows)
    registry.update(form_id, species_n=len(payload["taxa"]), sp_groups=groups, sp_ver=nsl.get("ver", ""), sp_occ=n_occ)
    return {"species": len(payload["taxa"]), "groups": groups, "all_groups": allg, "ver": nsl.get("ver", ""),
            "alias": len(payload["alias"]), "occ": n_occ, "occ_sites": len(payload.get("occ") or {}),
            "sample": [[t[1], t[2]] for t in payload["taxa"][:5]]}


def species_occurrence(registry: FormRegistry, nsl: dict, aliases: dict) -> dict:
    """출현 기록 — 이 PC 에 받아 둔 기록 + 올린 출현 기록 CSV(core/species)."""
    from core import species
    idx = species.Index(nsl, aliases, None)
    return species.merge_occ(species.occurrence_from_records(registry, idx, nsl, aliases), species.load_occ(species.dir_of(registry)))


@_species_locked
def _resend_nsl(registry: FormRegistry, client: CloudClient) -> tuple[int, list[str]]:
    """국가생물종목록을 쓰는 양식들의 웹 종 사전을 다시 보낸다(출현 기록은 한 번만 센다)."""
    from core import species
    root = species.dir_of(registry)
    nsl = species.load_nsl(root)
    if not nsl:
        return 0, []
    occ = species_occurrence(registry, nsl, species.load_aliases(root))
    resent, failed = 0, []
    for f in registry.list():
        f = registry.get(f["id"]) or {}                          # 보내기 바로 전의 분류군(목록을 읽은 뒤 바뀌었을 수 있음)
        if f.get("sp_groups") and not f.get("web_cleared"):
            try:
                use_nsl(registry, client_for(f, client), f["id"], f["sp_groups"], occ)
                resent += 1
            except FormsError as e:
                failed.append(f"{f.get('title')}: {e}")
    return resent, failed


@_species_locked
def clear_occurrence(registry: FormRegistry, client: CloudClient) -> dict:
    """올린 출현 기록을 지운다(받아 둔 기록에서 센 것은 남음) → 다시 보낸다."""
    from core import species
    p = species.dir_of(registry) / "occurrence.json"
    if p.exists():
        p.unlink()
    resent, failed = _resend_nsl(registry, client)
    return {"resent": resent, "failed": failed}


@_species_locked
def add_occurrence(registry: FormRegistry, client: CloudClient, data: bytes, name: str) -> dict:
    """출현 기록 CSV·엑셀 더하기 → 이 PC 에 쌓고, 국가생물종목록을 쓰는 양식들의 웹 종 사전(출현 기록 포함)을 다시 보낸다."""
    from core import species
    root = species.dir_of(registry)
    nsl = species.load_nsl(root)
    if not nsl:
        raise FormsError("먼저 국가생물종목록을 올리세요(출현 기록의 종명을 목록의 분류군에 잇습니다).", 400)
    groups = sorted({g for f in registry.list() for g in (f.get("sp_groups") or [])}) or None   # 양식들이 쓰는 조사 분류군으로(동명이종)
    occ, used, miss, skipped = species.occurrence_from_csv(data, name, species.Index(nsl, species.load_aliases(root), groups))
    species.save_occ(root, species.merge_occ(species.load_occ(root), occ))
    resent, failed = _resend_nsl(registry, client)
    return {"used": used, "sites": len(occ), "n_unmatched": len(miss), "unmatched": miss[:20], "skipped": skipped,
            "resent": resent, "failed": failed}


def species_status(registry: FormRegistry) -> dict:
    """이 PC 의 종 사전 — 판 이름·분류군 수·관리분류군·이명 수와 출처."""
    from core import species
    root = species.dir_of(registry)
    nsl = species.load_nsl(root)
    al = species.load_aliases(root)
    return {"ver": (nsl or {}).get("ver", ""), "n": len((nsl or {}).get("taxa") or []),
            "groups": species.group_counts(nsl) if nsl else [], "aliases": len(al["items"]), "sources": al["sources"][-10:]}


@_species_locked
def add_aliases(registry: FormRegistry, client: CloudClient, data: bytes, name: str) -> dict:
    """이명 더하기 — 이전 판 국가생물종목록(같은 KTSN 의 옛 학명·옛 국명) 또는 기관 이명표(이명 → 정명).
    더한 뒤 국가생물종목록을 쓰는 양식들의 웹 종 사전을 다시 보낸다."""
    from core import species
    root = species.dir_of(registry)
    nsl = species.load_nsl(root)
    if not nsl:
        raise FormsError("먼저 지금 판 국가생물종목록을 올리세요(이명은 지금 목록의 정명에 잇습니다).", 400)
    old = None
    if name.lower().endswith((".xlsx", ".xlsm")):
        try:
            old = species.parse_nsl(data, name)
        except FormsError:
            old = None
    miss: list[str] = []
    if old:
        items, kind = species.diff_aliases(old, nsl), f"이전 판 목록({old.get('ver', '')})"
    else:
        items, miss = species.parse_alias_table(data, name, species.Index(nsl, None, None))
        kind = "이명표"
    al = species.load_aliases(root)
    have = {(species.norm_text(a[0]), a[1]) for a in al["items"]}
    new = [a for a in items if (species.norm_text(a[0]), a[1]) not in have]
    al["items"] += new
    al["sources"].append({"name": Path(name).name, "kind": kind, "n": len(new), "at": _utc_now()})
    species.save_aliases(root, al)
    resent, failed = _resend_nsl(registry, client)
    return {"added": len(new), "total": len(al["items"]), "kind": kind, "unmatched": miss[:20], "n_unmatched": len(miss),
            "resent": resent, "failed": failed}


def _gbif_get(path: str) -> dict:
    """GBIF 공개 API 한 번 — 너무 잦다(429, Retry-After 만큼)·서버 오류(5xx)·끊긴 응답이면 잠깐 쉬고 두 번 더."""
    import http.client
    import urllib.error
    import urllib.request
    from core import species
    for i in range(3):
        wait = 1.5 * (i + 1)
        req = urllib.request.Request(species.GBIF_API + path, headers={"accept": "application/json", "user-agent": "AutoData-helper"})
        try:
            with http_open(req, timeout=20) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            e.close()
            if e.code == 404:
                return {}
            if i == 2 or (e.code != 429 and e.code < 500):
                raise
            try:
                wait = min(30.0, max(wait, float(e.headers.get("Retry-After") or 0)))
            except ValueError:
                pass
        except (urllib.error.URLError, http.client.HTTPException, OSError):
            if i == 2:
                raise
        time.sleep(wait)
    return {}


def gbif_import(registry: FormRegistry, client: CloudClient, groups=None, progress=None, get=None) -> dict:
    """GBIF 에서 이명 가져오기 — 조사 분류군(없으면 양식들이 쓰는 분류군)의 종마다 GBIF 분류 체계의 학명 동의어·한글 이름을
    물어(물어 둔 것은 다시 묻지 않음, 200종마다 저장) 이명으로 더하고, 국가생물종목록을 쓰는 양식들의 웹 종 사전을 다시 보낸다.
    GBIF 이명은 물어 둔 모든 답으로 새로 만든다. 다른 출처(이전 판·이명표)에 이미 있는 이름은 더하지 않는다."""
    from core import species
    root = species.dir_of(registry)
    with _SPECIES_LOCK:
        nsl = species.load_nsl(root)
        if not nsl:
            raise FormsError("먼저 국가생물종목록을 올리세요(GBIF 이명은 목록의 분류군에 잇습니다).", 400)
        names = {g["name"] for g in species.group_counts(nsl)}
        groups = [g for g in (groups or []) if g in names] or sorted({g for f in registry.list() for g in (f.get("sp_groups") or [])})
        if not groups:
            raise FormsError("GBIF 에서 이명을 가져올 조사 분류군을 고르세요(양식에서 국가생물종목록 분류군을 먼저 보내도 됩니다).", 400)
        taxa = [t for t in nsl["taxa"] if t[1] in groups]
        cache = species.load_gbif(root)

    def prog(i, n):                                              # 묻는 동안(오래 걸림)은 잠그지 않는다 — 답은 이 스레드만 고친다
        if i % 200 == 0:
            species.save_gbif(root, cache)                       # 도우미를 닫아도 물어 둔 답은 남게
        if progress:
            progress(i, n)
    try:
        asked, net_failed = species.gbif_fetch(taxa, get or _gbif_get, cache, prog)
    finally:
        species.save_gbif(root, cache)
    with _SPECIES_LOCK:
        nsl = species.load_nsl(root) or nsl                      # 묻는 동안 새 판을 올렸으면 그 판으로
        al = species.load_aliases(root)
        keep = [a for a in al["items"] if not species.is_gbif(a)]
        have = {species.norm_text(a[0]) for a in keep} | {species.sci_key(a[0]) for a in keep}
        new = [a for a in species.gbif_items(nsl, cache)
               if (species.sci_key(a[0]) if a[2] == "GBIF" else species.norm_text(a[0])) not in have]
        before = {(a[0], a[1]) for a in al["items"] if species.is_gbif(a)}
        al["items"] = keep + new
        keys = {t[0] for t in taxa}
        mine = [a for a in new if a[1] in keys]
        al["sources"].append({"name": "GBIF Backbone Taxonomy", "kind": f"GBIF({'·'.join(groups)})", "n": len(mine), "at": _utc_now()})
        species.save_aliases(root, al)
        resent, failed = _resend_nsl(registry, client)
    got = cache["taxa"]
    return {"groups": groups, "taxa": len(taxa), "asked": asked, "net_failed": net_failed,
            "matched": sum(1 for k in keys if (got.get(k) or {}).get("m")),
            "n": len(mine), "sci": sum(1 for a in mine if a[2] == "GBIF"), "ko": sum(1 for a in mine if a[2] != "GBIF"),
            "added": sum(1 for a in new if (a[0], a[1]) not in before), "gbif_total": len(new),
            "total": len(al["items"]), "cite": species.GBIF_CITE, "resent": resent, "failed": failed}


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
    if forms_is_copy(form):
        raise FormsError("프로젝트에서 받아 온 양식은 조사자 링크를 만들 수 없습니다 — 조사자는 프로젝트 가입 링크로 받으세요.")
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


_REVIEW_LOCK = threading.Lock()


def _save_approvals(registry: FormRegistry, form_id: str, ap: dict) -> None:
    _atomic_write(_approvals_path(registry, form_id), json.dumps(ap, ensure_ascii=False, indent=1))


def _current(registry: FormRegistry, form_id: str, entry_id: str) -> dict:
    from core.forms import current_records
    cur, _ = current_records(registry.load_entries(form_id))
    e = next((x for x in cur if x.get("id") == entry_id), None)
    if not e:
        raise FormsError("현재 기록이 아닙니다(고쳐 보냈거나 삭제 요청을 받은 기록).", 404)
    return e


def _utc() -> str:
    from datetime import timezone
    t = datetime.now(timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def _push_review(registry: FormRegistry, client: CloudClient | None, form_id: str, root: str) -> str:
    """이 PC 의 검수(ap[root])를 웹에 알린다(조사자 포털 '내 기록'에 보임). 알리면 sat(웹 시각)를 적고, 지운 표시는 없앤다.
    실패하면 sat 없이 남겨 두었다가 다음 가져오기 때 다시 알린다(push_pending). 경고 문장을 돌려준다."""
    form = registry.get(form_id) or {}
    if client is None or not form.get("admin_key") or form.get("web_cleared"):
        return ""
    with _REVIEW_LOCK:
        a = dict(load_approvals(registry, form_id).get(root) or {})
    if not a:
        return ""
    st = a.get("status", "ok")
    try:
        r = client.set_reviews(form_id, form["admin_key"], [{"root": root, "entry_id": a.get("id") or root, "status": st,
                                                            "note": a.get("note", ""), "by": a.get("name", "")}])
    except FormsError as ex:
        return f"웹에 알리지 못했습니다(이 PC 에는 남김 — 다음 가져오기 때 다시 알림): {ex}"
    with _REVIEW_LOCK:                       # 알리는 사이에 같은 기록의 검수가 바뀌었으면 그대로 둔다
        ap = load_approvals(registry, form_id)
        cur = ap.get(root)
        if isinstance(cur, dict) and cur.get("uat") == a.get("uat") and cur.get("status", "ok") == st:
            if st == "":
                ap.pop(root, None)
            else:
                cur["sat"] = str(r.get("at") or cur.get("uat") or "")
            _save_approvals(registry, form_id, ap)
    return ""


def push_pending(registry: FormRegistry, client: CloudClient, form_id: str) -> set:
    """웹에 알리지 못한 검수(오프라인·로그인 끊김)를 다시 알린다. 알린 기록(root)들."""
    with _REVIEW_LOCK:
        roots = [k for k, v in load_approvals(registry, form_id).items() if isinstance(v, dict) and not v.get("sat")]
    done = set()
    for root in roots:
        if _push_review(registry, client, form_id, root):
            break                            # 웹에 닿지 않음 — 다음에
        done.add(root)
    return done


def _put(registry: FormRegistry, form_id: str, root: str, rec: dict) -> None:
    with _REVIEW_LOCK:
        ap = load_approvals(registry, form_id)
        ap[root] = {**rec, "at": datetime.now().strftime("%Y-%m-%d %H:%M"), "uat": _utc()}
        _save_approvals(registry, form_id, ap)


def approve(registry: FormRegistry, form_id: str, entry_id: str, name: str, client: CloudClient | None = None) -> dict:
    _form(registry, form_id)
    name = " ".join(str(name or "").split())[:40]
    if not name:
        raise FormsError("승인자 이름을 적으세요.")
    e = _current(registry, form_id, entry_id)
    root = e.get("root") or e["id"]
    _put(registry, form_id, root, {"status": "ok", "name": name, "hash": value_hash(e), "id": e["id"]})
    warn = _push_review(registry, client, form_id, root)
    out = approval_of(e, load_approvals(registry, form_id)) or {}
    return {**out, "warn": warn} if warn else out


def request_fix(registry: FormRegistry, form_id: str, entry_id: str, name: str, note: str, client: CloudClient | None = None) -> dict:
    """보완 요청 — 조사자가 포털 '내 기록'에서 메모를 보고 고쳐 보내면 '보완해 보냄'(review_of)이 된다."""
    _form(registry, form_id)
    name = " ".join(str(name or "").split())[:40]
    note = str(note or "").strip()[:500]
    if not name:
        raise FormsError("검토자 이름을 적으세요.")
    if not note:
        raise FormsError("무엇을 고쳐야 하는지 적어 주세요.")
    e = _current(registry, form_id, entry_id)
    root = e.get("root") or e["id"]
    _put(registry, form_id, root, {"status": "fix", "name": name, "note": note, "hash": value_hash(e), "id": e["id"]})
    warn = _push_review(registry, client, form_id, root)
    return {**review_of(e, load_approvals(registry, form_id)), "warn": warn}


def unapprove(registry: FormRegistry, form_id: str, entry_id: str, client: CloudClient | None = None) -> str:
    """승인·보완 요청 지우기(검토 전으로). 웹에 알릴 때까지 '지움' 표시(status "")를 남긴다."""
    from core.forms import current_records
    cur, _ = current_records(registry.load_entries(form_id))
    e = next((x for x in cur if x.get("id") == entry_id), None)
    if not e:
        return ""
    root = e.get("root") or e["id"]
    a = load_approvals(registry, form_id).get(root)
    if not isinstance(a, dict) or a.get("status", "ok") == "":
        return ""
    form = registry.get(form_id) or {}
    if client is None or not form.get("admin_key") or form.get("web_cleared"):   # 알릴 웹이 없음 — 바로 지운다
        with _REVIEW_LOCK:
            ap = load_approvals(registry, form_id)
            ap.pop(root, None)
            _save_approvals(registry, form_id, ap)
        return ""
    _put(registry, form_id, root, {"status": "", "id": e["id"]})
    return _push_review(registry, client, form_id, root)


def approval_of(e: dict, ap: dict) -> dict | None:
    """현재 기록의 승인 — {name, at, valid}. 승인 뒤 값이 바뀌었으면 valid=False(승인 무효). 보완 요청은 승인이 아니다."""
    a = ap.get(e.get("root") or e.get("id"))
    if not isinstance(a, dict) or a.get("status", "ok") != "ok":
        return None
    return {"name": a.get("name", ""), "at": a.get("at", ""), "valid": a.get("hash") == value_hash(e)}


REVIEW_KO = {"": "검토 전", "ok": "승인", "stale": "승인 뒤 고침", "fix": "보완 요청", "resub": "보완해 보냄"}


def review_of(e: dict, ap: dict) -> dict:
    """검수 상태 — state: ''(검토 전)·ok(승인)·stale(승인 뒤 고쳐 다시 검토)·fix(보완 요청, 조사자 차례)·resub(보완해 보냄, 검토 차례)."""
    a = ap.get(e.get("root") or e.get("id"))
    if not isinstance(a, dict) or a.get("status", "ok") == "":
        return {"state": "", "label": REVIEW_KO[""]}
    if a.get("status", "ok") == "ok":
        same = a.get("hash") == value_hash(e) if a.get("hash") else a.get("id") == e.get("id")
        st = "ok" if same else "stale"
    else:                                   # 보완 요청 — 그 뒤에 다시 보냈으면(사진만 다시 찍어도) 검토 차례
        st = "fix" if a.get("id") == e.get("id") else "resub"
    return {"state": st, "label": REVIEW_KO[st], "name": a.get("name", ""), "at": a.get("at", ""), "note": a.get("note", "")}


def merge_server_reviews(registry: FormRegistry, form_id: str, reviews: list, entries: list[dict], skip=()) -> int:
    """웹의 검수(다른 관리자 PC 가 한 것 포함)를 이 PC 에 들인다. reviews 는 웹에 있는 검수 전부.

    · 웹 쪽이 더 새로우면(웹 시각 > 이 PC 가 알린/적은 시각) 들인다 — 이 PC 에서 아직 알리지 못한 더 새 검수는 그대로.
    · 웹에서 지워진 검수(다른 PC 가 취소)는 이 PC 도 지운다 — 이 PC 가 한 번 알린 것(sat 있음)만.
    바뀐 수."""
    if not isinstance(reviews, list):
        return 0
    from core.forms import current_records, local_time
    cur, _ = current_records(entries)
    by_id = {e.get("id"): e for e in cur}            # 현재 기록(앞 기록에서 물려받은 사진 칸 포함)으로 해시
    n = 0
    with _REVIEW_LOCK:
        ap = load_approvals(registry, form_id)
        seen = set()
        for r in reviews:
            if not isinstance(r, dict) or r.get("status") not in ("ok", "fix"):
                continue
            root, at = str(r.get("root") or ""), str(r.get("at") or "")
            seen.add(root)
            if root in skip:                  # 방금 이 PC 가 알린 것 — 받은 목록은 그 전 것
                continue
            mine = ap.get(root)
            if isinstance(mine, dict) and str(mine.get("sat") or mine.get("uat") or "") >= at:
                continue
            e = by_id.get(str(r.get("entry_id") or ""))
            ap[root] = {"status": r["status"], "name": str(r.get("by") or ""), "note": str(r.get("note") or ""),
                        "at": local_time(at), "hash": value_hash(e) if e else "", "id": str(r.get("entry_id") or ""), "sat": at, "uat": at}
            n += 1
        for root in [k for k, v in ap.items() if isinstance(v, dict) and v.get("sat") and k not in seen and v.get("status", "ok") != ""]:
            ap.pop(root)
            n += 1
        if n:
            _save_approvals(registry, form_id, ap)
    return n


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
