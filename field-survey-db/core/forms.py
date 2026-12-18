"""데이터 입력 관리 — 템플릿을 현장 입력용 디지털 양식으로 바꿔 오토다타 웹에 올리고, 모인 기록을 이 PC로 가져온다.

흐름
  템플릿(박스) → 양식 정의(항목 이름·유형·표 열) → POST {웹}/api/forms → 공유 링크(/f/<id>?k=입력키) + 관리 키
  현장 조사자: 링크를 휴대전화로 열어 기록한다(사진은 기기에서 줄여 보내고, 인터넷이 없으면 기기에 저장했다가 보냄)
  이 PC: 관리 키로 '아직 안 받은 기록'(seq 기준)만 받아 data/forms/<id>/ 에 쌓고 → 엑셀·현장조사표 PDF

무엇이 어디에 있나
  · 오토다타 웹(클라우드플레어 Durable Object): 양식 정의·기록·사진 — 양식을 지울 때까지 남는다. 저장공간 절약
    (core/web_storage): 이 PC 가 받아 보관을 확인하고 백업까지 한 사진은 정한 날 뒤 웹에서 지우고, 닫은 지 7일 지난
    양식은 '웹에서 비우기'로 기록·사진·그림을 모두 지울 수 있다(이 PC 에는 그대로).
  · 이 PC(data/): forms.json(양식 목록 + 입력 키·관리 키), forms/<id>/template.json(박스 스냅숏)·template.pdf·entries.json·photos/
    기록의 photo_sha·photo_saved = 받은 사진의 SHA-256·받은 시각, photo_released = 웹에서 지운 시각
  관리 키는 만든 PC에만 있다 — 링크를 아는 사람은 기록을 보낼 수만 있고 남의 기록을 볼 수 없다.
  템플릿을 나중에 고쳐도 이미 만든 양식은 만들 때의 박스(스냅숏)로 PDF 를 채운다.

고쳐 보내기·삭제 요청 (휴대전화가 meta 에 실어 보냄)
  · meta.replaces = 앞선 기록 id → 그 기록을 고친 새 기록(값은 통째로 새로). 앞선 기록은 '현재 기록'에서 빠진다
  · meta.deleted = true + meta.replaces = id → 그 기록의 삭제 요청. 대상과 요청 자신이 '현재 기록'에서 빠진다
  · meta.sender = 보낸 사람(조사자가 휴대전화에 한 번 적은 이름)
  받은 기록은 entries.json 에 전부 남기고(이력), 엑셀·PDF·건수·실시간 표는 current_records() 의 '현재 기록'만 쓴다.
서버 주소: 기본 서버는 없다 — 기관마다 자기 클라우드플레어 계정에 worker/ 를 배포하고(조사 기록이 다른 사람의 계정을
  거치지 않게) 환경설정 화면(forms_server.enc, 만들기 키는 DPAPI 암호화)에 주소·키를 넣는다. 환경변수 AUTODATA_FORMS_ORIGIN·
  AUTODATA_FORMS_PUBLISH_KEY 와 exe 옆 forms_config.txt(ORIGIN=, PUBLISH_KEY=)도 된다(우선순위: 환경변수 → 화면 → 파일).
  이미 만든 양식은 만들 때의 서버(form["origin"])로 계속 통신한다 — 서버를 바꿔도 예전 양식의 기록을 받을 수 있다.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from core.net import http_open  # http·https 전용(file:// 등 열지 않음)


CONFIG_FILE = "forms_config.txt"
_ID = re.compile(r"^[a-z0-9]{6,32}$")
_ENTRY_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_UNSAFE = re.compile(r'[\\/:*?"<>|\s]+')
_TYPE = {"text": "text", "bold": "text", "number": "number", "check": "check",
         "image": "image", "table": "table", "title": "title"}
_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
PAGE = 500          # 웹이 한 번에 주는 기록 수(worker/index.js 의 LIMIT 와 같음)


class FormsError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 실패 이유."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


def valid_id(form_id: str) -> bool:
    return bool(form_id) and _ID.match(form_id) is not None


SERVER_FILE = "forms_server.enc"     # 환경설정 화면에서 저장한 '입력 양식 서버'(만들기 키는 DPAPI 암호화)
NOT_CONNECTED = ("입력 양식 서버가 연결되지 않았습니다 — 환경설정의 '6. 디지털 입력 양식 서버'에 기관의 서버 주소와 "
                 "양식 만들기 키를 넣으세요(서버 세우는 법은 사용 설명서 참고).")


def _read_config_file(base_dir) -> dict[str, str]:
    cfg: dict[str, str] = {}
    try:
        for line in (Path(base_dir) / CONFIG_FILE).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                cfg[k.strip().upper()] = v.strip()
    except OSError:
        pass
    return cfg


def load_server(base_dir) -> dict:
    """환경설정 화면에서 저장한 서버 → {origin, publish_key}. 없으면 빈 값."""
    from core import settings_store
    try:
        raw = json.loads((Path(base_dir) / SERVER_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"origin": "", "publish_key": ""}
    return {"origin": str(raw.get("origin") or "").rstrip("/"),
            "publish_key": settings_store._decrypt(str(raw.get("publish_key") or ""), bool(raw.get("encrypted", True)))}


def normalize_origin(origin: str) -> str:
    """서버 주소 검사·정리 — https://주소 (이 PC 시험용 http://127.0.0.1·localhost 허용). 틀리면 FormsError."""
    o = (origin or "").strip().rstrip("/")
    if not o:
        return ""
    u = urllib.parse.urlsplit(o)
    local = u.hostname in ("127.0.0.1", "localhost", "::1")
    if u.scheme not in ("https", "http") or not u.hostname or (u.scheme == "http" and not local):
        raise FormsError("서버 주소는 https:// 로 시작해야 합니다(예: https://autodata.기관.workers.dev).")
    if u.path or u.query or u.fragment:
        raise FormsError("서버 주소에는 경로를 붙이지 않습니다(예: https://autodata.기관.workers.dev).")
    return f"{u.scheme}://{u.netloc}"


def save_server(base_dir, origin: str, publish_key: str | None = None, clear_key: bool = False) -> dict:
    """서버 주소·만들기 키 저장. publish_key 가 비면 기존 키 유지(clear_key 면 지움). 주소를 비우면 연결 해제."""
    from core import settings_store
    origin = normalize_origin(origin)
    cur = load_server(base_dir)
    key = "" if clear_key else ((publish_key or "").strip() or (cur["publish_key"] if cur["origin"] == origin else ""))
    path = Path(base_dir) / SERVER_FILE
    if not origin:
        path.unlink(missing_ok=True)
        return {"origin": "", "publish_key": ""}
    stored, enc = settings_store._encrypt(key)
    path.write_text(json.dumps({"origin": origin, "publish_key": stored, "encrypted": enc}, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    return {"origin": origin, "publish_key": key}


def settings(base_dir) -> dict:
    """서버 주소·양식 만들기 키 — 환경변수 → 환경설정 화면(forms_server.enc) → forms_config.txt. 기본 서버는 없다
    (기관마다 자기 클라우드플레어 계정에 서버를 세워 쓴다 — 조사 기록이 다른 사람의 계정을 거치지 않게)."""
    cfg = _read_config_file(base_dir)
    ui = load_server(base_dir)
    if os.environ.get("AUTODATA_FORMS_ORIGIN"):
        origin, key, source = os.environ["AUTODATA_FORMS_ORIGIN"], os.environ.get("AUTODATA_FORMS_PUBLISH_KEY") or "", "env"
    elif ui["origin"]:
        origin, key, source = ui["origin"], ui["publish_key"], "settings"
    elif cfg.get("ORIGIN"):
        origin, key, source = cfg["ORIGIN"], cfg.get("PUBLISH_KEY") or "", "file"
    else:
        origin, key, source = "", "", "none"
    key = os.environ.get("AUTODATA_FORMS_PUBLISH_KEY") or key
    return {"origin": origin.rstrip("/"), "publish_key": key, "source": source}


def check_server(origin: str, publish_key: str = "", user_agent: str | None = None, timeout: float = 15.0) -> dict:
    """서버가 오토다타 입력 양식 서버인지·만들기 키가 맞는지 확인 → {ok, server, key, message}.
    양식은 만들지 않는다(없는 양식 조회 → 404, 빈 본문 만들기 → 키가 맞으면 400 '본문 필요', 틀리면 403)."""
    origin = normalize_origin(origin)
    if not origin:
        return {"ok": False, "server": False, "key": False, "message": "서버 주소를 넣으세요."}
    ua = user_agent or USER_AGENT

    def call(method, path, headers=None, data=None):
        h = {"User-Agent": ua, **(headers or {})}
        req = urllib.request.Request(origin + path, data=data, method=method, headers=h)
        try:
            with http_open(req, timeout=timeout) as r:
                return r.status, r.read(4096)
        except urllib.error.HTTPError as e:
            return e.code, e.read(4096)

    try:
        st, body = call("GET", "/api/forms/zzzzzz0000/entries?k=x")
    except (urllib.error.URLError, OSError) as e:
        return {"ok": False, "server": False, "key": False, "message": f"서버에 연결할 수 없습니다 — 주소와 인터넷 연결을 확인하세요. ({getattr(e, 'reason', e)})"}
    is_json = body[:1] in (b"{", b"[")
    if st != 404 or not is_json:
        return {"ok": False, "server": False, "key": False, "message": f"오토다타 입력 양식 서버가 아닌 것 같습니다(응답 {st})."}
    st, body = call("POST", "/api/forms", {"Content-Type": "application/json", "X-Publish-Key": publish_key}, b"")
    text = body.decode("utf-8", "replace")
    if st == 400:
        return {"ok": True, "server": True, "key": True, "message": "연결했습니다 — 이 서버에 양식을 만들 수 있습니다."}
    if st == 403:
        msg = "양식 만들기 키가 맞지 않습니다." if "맞지 않" in text else "서버에 양식 만들기 키(PUBLISH_KEY)가 설정되지 않았습니다 — 서버 관리자에게 문의하세요."
        return {"ok": False, "server": True, "key": False, "message": msg}
    return {"ok": False, "server": True, "key": False, "message": f"키를 확인하지 못했습니다(응답 {st})."}


# ---------------------------------------------------------------- 템플릿 → 양식 정의

def field_label(box: dict) -> str:
    """현장 조사자가 보는 이름 — 라벨 기준 박스면 양식에 인쇄된 라벨, 아니면 박스 이름(쪽 접두어 제거)."""
    anchor = box.get("anchor") or {}
    if box.get("use_anchor") and str(anchor.get("label") or "").strip():
        return str(anchor["label"]).strip()
    name = re.sub(r"^P\d+_", "", str(box.get("field") or "").strip())
    return name or "항목"


_PLACEHOLDER = {"새 항목", "항목", "제목", "title"}


def dedup_boxes(boxes: list[dict]) -> list[dict]:
    """박스 이름을 유일하게(일괄 처리와 같은 규칙: 두 번째부터 '이름 (2)'). 복사본을 돌려준다."""
    import copy
    out = copy.deepcopy(boxes)
    seen: dict[str, int] = {}
    for b in sorted(out, key=lambda z: z.get("order", 0)):
        f = str(b.get("field") or "항목").strip() or "항목"
        if f in seen:
            seen[f] += 1
            b["field"] = f"{f} ({seen[f]})"
        else:
            seen[f] = 1
    return out


def build_definition(name: str, boxes: list[dict], *, title: str = "", gps: bool = False, weather: bool = False) -> dict:
    """박스 목록 → 휴대전화 입력 페이지가 그리는 양식 정의. 좌표는 넣지 않는다(PDF 채우기는 이 PC의 스냅숏으로).

    박스 이름은 dedup_boxes 로 먼저 유일하게 해 두어야 기록값이 박스와 1:1 로 맞는다.
    박스의 box["form"](core/form_auto — 필수·고르기 목록·날짜 등)을 항목에 옮기고, skip 인 박스는 뺀다.
    """
    from core.form_auto import definition_attrs
    fields: list[dict] = []
    seen: set[str] = set()
    for b in sorted(boxes, key=lambda z: z.get("order", 0)):
        key = str(b.get("field") or "").strip()
        if not key or key in seen:
            continue
        ftype = _TYPE.get(b.get("mode") or "text", "text")
        attrs = definition_attrs(b, ftype)
        if attrs.pop("skip", False):
            continue
        f = {"key": key, "label": field_label(b), "type": ftype, "page": int(b.get("page", 0) or 0), **attrs}
        ftype = f["type"]
        if ftype == "title":       # 인쇄된 제목 — 입력 페이지에서는 쪽 머리글로만 보인다
            value = (str((b.get("form") or {}).get("label") or "").strip()
                     or str((b.get("anchor") or {}).get("label") or "").strip() or re.sub(r"^P\d+_", "", key))
            if re.sub(r"\s*\(\d+\)$", "", value).strip() in _PLACEHOLDER:   # 이름 없는 제목 박스('새 항목')는 머리글로 쓸 게 없다
                continue
            f["value"] = value
        seen.add(key)
        if ftype == "table":
            cols = [str(c).strip() for c in (b.get("columns") or []) if str(c).strip()]
            f["columns"] = cols or ["값"]
            if "col_types" in f:
                f["col_types"] = {c: t for c, t in f["col_types"].items() if c in f["columns"]}
            if "col_opts" in f:
                f["col_opts"] = {c: o for c, o in f["col_opts"].items() if c in f["columns"]}
                if not f["col_opts"]:
                    del f["col_opts"]
        fields.append(f)
    keys = {f["key"] for f in fields}
    for f in fields:                 # 조건 항목은 기준 항목이 양식에 있을 때만
        if f.get("show_if") and f["show_if"]["field"] not in keys:
            del f["show_if"]
            f.pop("pick", None)
    if not any(f["type"] != "title" for f in fields):
        raise FormsError("템플릿에 입력할 항목(박스)이 없습니다. 템플릿 디자이너에서 박스를 지정해 저장하세요.")
    from core.context import annotate
    d = {"title": (title or name).strip() or name, "template": name, "gps": bool(gps),
         "fields": fields, "created": time.strftime("%Y-%m-%dT%H:%M:%S")}
    if weather:
        d["weather"] = True        # 날씨 칸을 위치·시각의 기상 관측(Open-Meteo, 웹이 중계)으로 자동 선택·검증
    return annotate(d)             # 항목마다 맥락 출처(조사구역·좌표·날짜·날씨·조사자…) — core/context.py


# ---------------------------------------------------------------- 오토다타 웹(클라우드) 호출

USER_AGENT = "AutoData-helper"      # 클라우드플레어가 파이썬 기본 UA(Python-urllib)를 봇으로 막는다(403, error code 1010)


def client_for(form: dict | None, default: "CloudClient") -> "CloudClient":
    """이 양식을 만든 서버의 클라이언트 — 서버를 바꾼 뒤에도 예전 양식은 만들 때의 서버로 통신한다(관리 키는 양식마다 따로라
    만들기 키는 필요 없다). 서버가 같거나 기록이 없으면 default 그대로."""
    o = str((form or {}).get("origin") or "").rstrip("/")
    if not o or o == default.origin:
        return default
    return CloudClient(o, "", timeout=default.timeout, user_agent=default.user_agent)


class CloudClient:
    def __init__(self, origin: str, publish_key: str = "", timeout: float = 30.0, user_agent: str = USER_AGENT):
        self.origin = origin.rstrip("/")
        self.publish_key = publish_key
        self.timeout = timeout
        self.user_agent = user_agent or USER_AGENT

    def _request(self, method: str, path: str, body=None, headers: dict | None = None,
                 raw: bytes | None = None, raw_type: str = "") -> tuple[int, str, bytes]:
        if not self.origin:
            raise FormsError(NOT_CONNECTED, 400)
        data = None
        h = {"accept": "application/json", "user-agent": self.user_agent, **(headers or {})}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")   # 빈칸 없이(종 사전처럼 큰 본문)
            h["content-type"] = "application/json"
        elif raw is not None:                     # 쪽 그림처럼 JSON 이 아닌 본문
            data = raw
            h["content-type"] = raw_type or "application/octet-stream"
        req = urllib.request.Request(self.origin + path, data=data, method=method, headers=h)
        try:
            with http_open(req, timeout=self.timeout) as r:
                return r.status, r.headers.get("content-type", ""), r.read()
        except urllib.error.HTTPError as e:
            payload = e.read()
            try:
                msg = json.loads(payload.decode("utf-8")).get("error") or f"오토다타 웹 오류 {e.code}"
            except Exception:  # noqa: BLE001
                msg = f"오토다타 웹 오류 {e.code}"
            raise FormsError(str(msg), e.code) from None
        except (urllib.error.URLError, OSError) as e:
            reason = getattr(e, "reason", None) or e
            raise FormsError(f"오토다타 웹({self.origin})에 연결할 수 없습니다 — 인터넷 연결을 확인하세요. ({reason})") from None

    def _json(self, method: str, path: str, body=None, headers: dict | None = None) -> dict:
        _, _, payload = self._request(method, path, body, headers)
        try:
            return json.loads(payload.decode("utf-8"))
        except Exception:  # noqa: BLE001
            raise FormsError("오토다타 웹의 응답을 읽을 수 없습니다(서버 주소가 맞는지 확인하세요).") from None

    def create(self, definition: dict) -> dict:
        h = {"x-publish-key": self.publish_key} if self.publish_key else {}
        return self._json("POST", "/api/forms", {"definition": definition}, h)

    def put_page(self, form_id: str, admin_key: str, page: int, data: bytes, mime: str = "image/png") -> dict:
        """'조사표 보며 입력' 화면의 쪽 그림 올리기(관리 키)."""
        _, _, payload = self._request("PUT", f"/api/forms/{form_id}/pages/{int(page)}",
                                      headers={"x-admin-key": admin_key}, raw=data, raw_type=mime)
        try:
            return json.loads(payload.decode("utf-8"))
        except Exception:  # noqa: BLE001
            return {"ok": True}

    def entries(self, form_id: str, admin_key: str, since: int = 0) -> dict:
        return self._json("GET", f"/api/forms/{form_id}/entries?since={int(since)}",
                          headers={"x-admin-key": admin_key})

    def photo(self, form_id: str, admin_key: str, entry_id: str, field: str) -> tuple[str, bytes]:
        _, ct, payload = self._request("GET", f"/api/forms/{form_id}/photos/{entry_id}/{urllib.parse.quote(field)}",
                                       headers={"x-admin-key": admin_key})
        return ct.split(";")[0].strip(), payload

    # ---- 종이 원본 대조(core/sheets.py)
    def add_sheet(self, form_id: str, admin_key: str, body: dict) -> dict:
        return self._json("POST", f"/api/forms/{form_id}/sheets", body, {"x-admin-key": admin_key})

    def sheets(self, form_id: str, admin_key: str) -> dict:
        return self._json("GET", f"/api/forms/{form_id}/sheets", headers={"x-admin-key": admin_key})

    def delete_sheet(self, form_id: str, admin_key: str, sid: str) -> dict:
        return self._json("DELETE", f"/api/forms/{form_id}/sheets/{sid}", headers={"x-admin-key": admin_key})

    def set_caution(self, form_id: str, admin_key: str, keys: list[str]) -> dict:
        return self._json("POST", f"/api/forms/{form_id}/caution", {"keys": keys}, {"x-admin-key": admin_key})

    # ---- 현장 맥락(core/fieldctx.py)
    def set_zones(self, form_id: str, admin_key: str, zones: list) -> dict:
        return self._json("POST", f"/api/forms/{form_id}/zones", {"zones": zones}, {"x-admin-key": admin_key})

    def set_reviews(self, form_id: str, admin_key: str, items: list) -> dict:
        return self._json("POST", f"/api/forms/{form_id}/reviews", {"items": items}, {"x-admin-key": admin_key})

    def set_species(self, form_id: str, admin_key: str, species: list) -> dict:
        return self._json("POST", f"/api/forms/{form_id}/species", {"species": species}, {"x-admin-key": admin_key})

    def revoke(self, form_id: str, admin_key: str, sid: str, exp: int = 0) -> dict:
        return self._json("POST", f"/api/forms/{form_id}/revoke", {"sid": sid, "exp": int(exp or 0)}, {"x-admin-key": admin_key})

    # ---- 저장공간 절약(core/web_storage.py)
    def release_photos(self, form_id: str, admin_key: str, items: list[dict]) -> dict:
        return self._json("POST", f"/api/forms/{form_id}/photos/release", {"items": items}, {"x-admin-key": admin_key})

    def archive(self, form_id: str, admin_key: str) -> dict:
        return self._json("POST", f"/api/forms/{form_id}/archive", headers={"x-admin-key": admin_key})

    def set_closed(self, form_id: str, admin_key: str, closed: bool) -> dict:
        return self._json("POST", f"/api/forms/{form_id}/{'close' if closed else 'open'}",
                          headers={"x-admin-key": admin_key})

    def delete(self, form_id: str, admin_key: str) -> dict:
        try:
            return self._json("DELETE", f"/api/forms/{form_id}", headers={"x-admin-key": admin_key})
        except FormsError as e:
            if e.code == 404:            # 이미 없음 — 지운 것과 같다
                return {"ok": True, "already_gone": True}
            raise


# ---------------------------------------------------------------- 이 PC의 양식 목록·기록 보관

# 쓰기를 한 번에 하나씩 — 5초 자동 가져오기와 '지금 가져오기'가 겹쳐도 같은 파일을 동시에 쓰지 않게(프로세스 전체).
# 읽는 쪽도 같은 자물쇠를 잡으므로 바꿔치는 순간의 파일을 열다가 실패하지 않는다.
_WRITE_LOCK = threading.RLock()
_FORM_LOCKS: dict[str, threading.RLock] = {}      # 양식별 '가져오기·닫기·삭제' 자물쇠
_FORM_LOCKS_GUARD = threading.Lock()
# 윈도우에서 백신·검색 색인이 막 쓴 파일을 잠깐 잡으면 PermissionError — 이 간격(초)으로 다시 해 본다(합계 약 2초)
_RETRY_SLEEPS = (0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5)


def _form_lock(form_id: str) -> threading.RLock:
    """같은 양식의 가져오기(sync)·닫기·삭제를 차례로 — 겹친 가져오기가 같은 기록을 두 번 받거나, 지운 폴더를 되살리지 않게."""
    with _FORM_LOCKS_GUARD:
        return _FORM_LOCKS.setdefault(form_id, threading.RLock())


class FormRegistry:
    """data/forms.json(목록) + data/forms/<id>/(스냅숏·기록·사진)."""

    def __init__(self, path, root):
        self.path = Path(path)
        self.root = Path(root)
        self._forms: list[dict] = []
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self._forms = [f for f in raw.get("forms", []) if isinstance(f, dict) and valid_id(str(f.get("id", "")))]
        except (OSError, ValueError):
            self._forms = []

    def _save(self) -> None:
        with _WRITE_LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(self.path, json.dumps({"forms": self._forms}, ensure_ascii=False, indent=1))

    def list(self) -> list[dict]:
        with _WRITE_LOCK:
            return [dict(f) for f in self._forms]

    def get(self, form_id: str) -> dict | None:
        with _WRITE_LOCK:
            return next((dict(f) for f in self._forms if f["id"] == form_id), None)

    def add(self, form: dict) -> None:
        with _WRITE_LOCK:
            self._forms.insert(0, dict(form))
            self._save()

    def update(self, form_id: str, **changes) -> dict | None:
        with _WRITE_LOCK:
            for f in self._forms:
                if f["id"] == form_id:
                    f.update(changes)
                    self._save()
                    return dict(f)
        return None

    def remove(self, form_id: str) -> None:
        with _WRITE_LOCK:
            self._forms = [f for f in self._forms if f["id"] != form_id]
            self._save()
            shutil.rmtree(self.root / form_id, ignore_errors=True)

    def folder(self, form_id: str) -> Path:
        p = self.root / form_id
        p.mkdir(parents=True, exist_ok=True)
        return p

    def snapshot_path(self, form_id: str) -> Path:
        return self.root / form_id / "template.json"

    def template_pdf(self, form_id: str) -> Path | None:
        p = self.root / form_id / "template.pdf"
        return p if p.exists() else None

    def load_snapshot(self, form_id: str) -> dict:
        try:
            return json.loads(_read_text(self.snapshot_path(form_id)))
        except (OSError, ValueError):
            return {}

    def load_entries(self, form_id: str) -> list[dict]:
        """받아 둔 기록 전부(이력 포함). 파일을 못 읽는 일시 오류는 FormsError — 빈 목록으로 착각해 덮어쓰지 않게."""
        with _WRITE_LOCK:
            try:
                data = json.loads(_read_text(self.root / form_id / "entries.json"))
            except FileNotFoundError:
                return []
            except ValueError as e:                    # 손상된 파일 — 빈 목록으로 보고 덮어쓰면 이력을 잃는다
                raise FormsError(f"받아 둔 기록 파일(entries.json)을 읽지 못했습니다: {e}") from e
            return data if isinstance(data, list) else []

    def save_entries(self, form_id: str, entries: list[dict]) -> None:
        with _WRITE_LOCK:
            _atomic_write(self.folder(form_id) / "entries.json", json.dumps(entries, ensure_ascii=False, indent=1))

    def photo_path(self, form_id: str, entry_id: str, field: str, mime: str = "image/jpeg") -> Path:
        d = self.folder(form_id) / "photos"
        d.mkdir(exist_ok=True)
        return d / f"{entry_id}__{_UNSAFE.sub('_', field)[:40]}{_EXT.get(mime, '.jpg')}"


def _read_text(path: Path) -> str:
    """파일 읽기 — 다른 프로그램이 잠깐 잡고 있으면(PermissionError) 조금씩 기다려 다시. 계속 안 되면 FormsError."""
    for delay in (0.0, *_RETRY_SLEEPS):
        if delay:
            time.sleep(delay)
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            continue
    raise FormsError(f"파일을 읽지 못했습니다({path.name}) — 다른 프로그램(백신 등)이 잡고 있는 것 같습니다. 잠시 뒤 다시 시도하세요.")


def _atomic_write(path: Path, data: str | bytes) -> None:
    """임시 파일에 쓴 뒤 바꿔치기 — 화면이 5초마다 가져오는 동안 내보내기가 같은 파일을 읽어도 반쯤 쓰인 파일을 보지 않게.
    임시 파일 이름은 매번 다르게(겹친 쓰기가 같은 .tmp 를 건드리지 않게), PermissionError 는 잠깐 기다려 다시 한다."""
    for delay in (0.0, *_RETRY_SLEEPS):
        if delay:
            time.sleep(delay)
        tmp = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
        try:
            if isinstance(data, bytes):
                tmp.write_bytes(data)
            else:
                tmp.write_text(data, encoding="utf-8")
            os.replace(tmp, path)
            return
        except PermissionError:
            try:
                tmp.unlink()
            except OSError:
                pass
    raise FormsError(f"파일을 저장하지 못했습니다({path.name}) — 다른 프로그램(백신 등)이 잡고 있는 것 같습니다. 잠시 뒤 다시 시도하세요.")


def is_project_copy(form: dict | None) -> bool:
    """다른 PC 에서 만든 프로젝트 양식을 받아 온 것인가 — 관리 키 대신 프로젝트 세션('ps.<프로젝트>.<세션>')으로 통신한다."""
    return str((form or {}).get("admin_key") or "").startswith("ps.")


def public_dto(form: dict) -> dict:
    """화면에 주는 정보 — 관리 키는 빼고(가져오기 권한은 이 PC 안에서만)."""
    return {k: v for k, v in form.items() if k != "admin_key"}


# ---------------------------------------------------------------- 만들기 · 가져오기

def publish(registry: FormRegistry, client: CloudClient, name: str, boxes: list[dict],
            template_pdf: str | Path | None, *, title: str = "", gps: bool = False, weather: bool = False) -> dict:
    from core.form_auto import enrich_light
    boxes = enrich_light(dedup_boxes(boxes))     # 유형·필수가 비어 있는 박스만 라벨로 채운다(정해 둔 값은 그대로)
    definition = build_definition(name, boxes, title=title, gps=gps, weather=weather)
    images: list = []
    if template_pdf and Path(template_pdf).exists():
        # 조사표 보며 입력 — 종이 양식 쪽 그림 + 입력 칸 자리(스캔 양식도 그림 그대로). 못 만들면 목록 입력만
        from core.form_view import build_view
        try:
            view, images = build_view(str(template_pdf), boxes, definition)
        except Exception:  # noqa: BLE001
            view, images = None, []
        if view and images and len(json.dumps(view, ensure_ascii=False)) < 300 * 1024:
            definition["view"] = view
        else:
            images = []
    r = client.create(definition)
    if not all(r.get(k) for k in ("id", "write_key", "admin_key", "share_url")) or not valid_id(str(r["id"])):
        raise FormsError("오토다타 웹의 응답이 올바르지 않습니다(서버가 아직 새 버전이 아닐 수 있습니다).")
    view_pages = 0
    try:
        for pno, data, mime in images:
            client.put_page(r["id"], r["admin_key"], pno, data, mime)
            view_pages += 1
    except FormsError as e:
        if e.code not in (404, 405):
            try:                               # 그림 없는 반쪽 양식이 남지 않게 지우고 알린다
                client.delete(r["id"], r["admin_key"])
            except FormsError:
                pass
            raise FormsError(f"조사표 그림을 오토다타 웹에 올리지 못해 양식을 만들지 않았습니다 — 다시 시도하세요. ({e})",
                             e.code) from None
        # 404·405: 쪽 그림을 모르는 예전 웹 — 양식은 그대로 쓴다. 휴대전화는 쪽 그림이 다 올라와 있을 때만 조사표 화면을
        # 쓰므로(웹이 올라온 쪽 번호를 알려 줌) 이 양식은 웹을 새로 배포한 뒤에도 목록 입력. 조사표 화면은 양식을 다시 만들면 된다.
    form = {"id": r["id"], "title": definition["title"], "template": name, "gps": bool(gps),
            "origin": client.origin, "share_url": r["share_url"], "write_key": r["write_key"],
            "admin_key": r["admin_key"], "created": definition["created"], "closed": False,
            "count": 0, "last_seq": 0, "synced": "", "definition": definition,
            "has_pdf": bool(template_pdf and Path(template_pdf).exists()),
            "view_pages": view_pages}               # 휴대전화 '조사표 보며 입력'에 올린 쪽 그림 수(0 이면 목록 입력)
    folder = registry.folder(form["id"])
    (folder / "template.json").write_text(
        json.dumps({"name": name, "boxes": boxes, "definition": definition}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    if form["has_pdf"]:
        shutil.copyfile(template_pdf, folder / "template.pdf")
    registry.save_entries(form["id"], [])
    registry.add(form)
    return public_dto(form)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _utc(iso) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(iso).strip().replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _arrived_after(received: str, closed_at: str) -> bool:
    a, b = _utc(received), _utc(closed_at)
    return bool(a and b and a >= b)                    # 닫은 바로 그 순간(같은 밀리초)에 받은 것도 닫은 뒤로 본다


def _meta(e: dict) -> dict:
    return _clean_meta(e.get("meta"))


def _clean_meta(m) -> dict:
    """휴대전화가 보낸 meta — 쓰는 키는 형식을 맞춘다(형식이 틀린 값 하나로 가져오기·내보내기가 멈추지 않게).
    gps 는 유한한 위도·경도가 있을 때만, sender·replaces 는 글자, deleted 는 True 일 때만, drop_photos 는 글자 목록."""
    if not isinstance(m, dict):
        return {}
    out = {k: v for k, v in m.items() if k not in ("gps", "sender", "replaces", "deleted", "drop_photos")}
    g = m.get("gps")
    if isinstance(g, dict):
        try:
            lat, lon = float(g.get("lat")), float(g.get("lon"))
        except (TypeError, ValueError):
            lat = lon = float("nan")
        if math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180:
            gg: dict = {"lat": lat, "lon": lon}
            try:
                acc = float(g.get("acc"))
                if math.isfinite(acc) and acc >= 0:
                    gg["acc"] = acc
            except (TypeError, ValueError):
                pass
            if isinstance(g.get("t"), str):
                gg["t"] = g["t"][:40]
            out["gps"] = gg
    if isinstance(m.get("sender"), str):
        out["sender"] = m["sender"].strip()[:40]
    if isinstance(m.get("replaces"), str):
        out["replaces"] = m["replaces"][:64]
    if m.get("deleted") is True:
        out["deleted"] = True
    if isinstance(m.get("drop_photos"), list):
        out["drop_photos"] = [k for k in m["drop_photos"] if isinstance(k, str)][:20]
    return out


def _member_id(e: dict) -> str:
    """프로젝트 회원이 보낸 기록이면 서버가 붙인 회원 id(meta.member.id — 휴대전화가 보낸 값은 서버가 버린다)."""
    m = (e.get("meta") or {}).get("member") if isinstance(e.get("meta"), dict) else None
    return str(m.get("id") or "") if isinstance(m, dict) else ""


def _reaches(edge: dict[str, str], cur: str, goal: str) -> bool:
    """고침 사슬을 cur 에서 거슬러 오르다 goal 을 만나는가(순환 검사)."""
    seen: set[str] = set()
    while cur and cur not in seen:
        if cur == goal:
            return True
        seen.add(cur)
        cur = edge.get(cur, "")
    return False


def current_records(entries: list[dict]) -> tuple[list[dict], dict]:
    """받은 기록 전부(이력) → '현재 기록'과 건수 요약. 엑셀·PDF·건수·실시간 표는 이것만 쓴다.

    · 다른 기록을 고친 기록(meta.replaces)이 오면 고쳐진 앞선 기록은 빠진다. A→B→C 면 C 만 남는다.
    · 삭제 요청(meta.deleted=true + meta.replaces=대상 id)은 대상과 요청 자신이 함께 빠진다.
      대상이 이미 다른 기록으로 고쳐졌다면 그 고친 기록은 남는다(모르는 새 값을 함부로 지우지 않는다).
    · 사진: 고친 기록이 다시 보내지 않은 사진 칸은 앞선 기록(사슬을 거슬러)의 사진을 쓴다(meta.drop_photos 에 적은 칸은 빼고).
      위치(meta.gps)가 없으면 앞선 기록의 위치를, 기록일시(created)는 처음 기록의 시각을 쓴다(고친 시각은 corrected_at).
    · 다른 기기(client_id 가 다름)가 보낸 고침·삭제 요청은 무시한다. 단 프로젝트 회원의 기록(meta.member)은 기기와 상관없이
      같은 회원만 고치고 지울 수 있다(다른 기기에서 로그인해 '내 기록'을 고침 — 같은 기기라도 다른 회원은 못 고친다).
    · 받은 순서와 상관없이 같은 결과(대상이 요청보다 늦게 도착해도 됨). 서로를 가리키는 순환이면 그 고침은 무시해 둘 다 남긴다.
    현재 기록은 복사본이다 — photos 는 위 대체를 반영한 {칸: 상대 경로}, photo_src 는 {칸: 그 사진을 가진 기록 id},
    corrected 는 고쳐 보낸 기록인지. 이 PC 의 entries.json 은 그대로 둔다.
    요약: received 받은 전체 수, count 현재 기록 수, corrected 고쳐 보낸 현재 기록 수, deleted 삭제 요청 수,
    late 닫은 뒤에 도착한 현재 기록 수.
    """
    by_id = {e["id"]: e for e in entries if e.get("id")}
    edge: dict[str, str] = {}
    for e in entries:
        t = _meta(e).get("replaces")
        if isinstance(t, str) and e.get("id") and t != e["id"] and _ENTRY_ID.match(t):
            a, b = str(e.get("client_id") or ""), str((by_id.get(t) or {}).get("client_id") or "")
            mb = _member_id(by_id.get(t) or {})
            if mb:
                if _member_id(e) != mb:
                    continue                           # 회원의 기록은 그 회원만
            elif b and a != b:
                continue                               # 다른 기기(또는 기기 표시가 없는 요청)는 그 기록을 고치거나 지울 수 없다
            edge[e["id"]] = t
    for eid in [k for k, t in edge.items() if _reaches(edge, t, k)]:
        del edge[eid]
    # 같은 기록을 두 번 고쳤으면(이력이 지워진 기기에서 다시 고침 등) 나중에 받은 것만 — 앞선 고침은 지난 판으로 숨긴다
    order = {e.get("id"): i for i, e in enumerate(entries)}
    latest: dict[str, str] = {}
    for src, t in edge.items():
        if t not in latest or order.get(src, -1) > order.get(latest[t], -1):
            latest[t] = src
    stale = {src for src, t in edge.items() if latest.get(t) != src}
    hidden = set(edge.values()) | stale                # 고쳐졌거나 삭제 요청을 받은 기록, 지난 판의 고침
    deletions = 0
    for e in entries:
        if _meta(e).get("deleted") is True:
            deletions += 1
            hidden.add(e.get("id"))                    # 삭제 요청 자신
    out: list[dict] = []
    for e in entries:
        eid = e.get("id")
        if eid in hidden:
            continue
        photos = dict(e.get("photos") or {})
        src = {k: eid for k, v in photos.items() if v}
        meta = dict(_meta(e))
        dp = meta.get("drop_photos")                   # 휴대전화가 보낸 값 — 목록이 아니면 무시(가져오기가 멈추지 않게)
        drop = {k for k in dp if isinstance(k, str)} if isinstance(dp, list) else set()
        root = e
        seen, cur = {eid}, eid
        while cur in edge:
            cur = edge[cur]
            if cur in seen or cur not in by_id:
                break
            seen.add(cur)
            root = by_id[cur]
            for k, v in (root.get("photos") or {}).items():
                if v and not photos.get(k) and k not in drop:
                    photos[k] = v
                    src[k] = cur
            if not meta.get("gps") and _meta(root).get("gps"):
                meta["gps"] = _meta(root)["gps"]
        pg = {}                                        # 사진 촬영 위치(meta.photo_gps) — 그 사진을 보낸 기록의 것
        for k, sid in src.items():
            g = _meta(by_id.get(sid) or {}).get("photo_gps")
            if isinstance(g, dict) and isinstance(g.get(k), dict):
                pg[k] = g[k]
        rec = {**e, "meta": meta, "photos": photos, "photo_src": src, "photo_gps": pg, "corrected": eid in edge, "root": root.get("id")}
        if root is not e and root.get("created"):
            rec["corrected_at"] = e.get("created")
            rec["created"] = root["created"]
        out.append(rec)
    summary = {"received": len(entries), "count": len(out), "deleted": deletions,
               "corrected": sum(1 for r in out if r["corrected"]), "late": sum(1 for r in out if r.get("late"))}
    return out, summary


PHOTO_RETRY_MAX = 30   # 가져오기 한 번에 다시 받아 볼 사진 수 — 나머지는 다음 가져오기로


def _refetch_photos(registry: FormRegistry, client: CloudClient, form_id: str, admin_key: str,
                    entries: list[dict], skip: set) -> tuple[int, bool]:
    """앞선 가져오기에서 못 받은 사진(경로 "")을 다시 받는다 → (받은 수, 기록을 고쳤는지).

    그대로 두면 엑셀·PDF 에서 빠지고, 고쳐 보낸 기록이면 앞선 기록의 옛 사진이 대신 쓰인다(current_records).
    웹에 없는 사진(404)은 photo_gone 에 적어 다시 묻지 않고, 그 밖의 오류(연결 끊김 등)가 나면 이번에는 그만둔다
    — 신호가 없을 때 가져오기마다 시간 제한만큼 기다리지 않게. skip: 이번에 처음 받은 기록(방금 실패했으니 다음에)."""
    fixed, changed, tried = 0, False, 0
    for rec in entries:
        photos = rec.get("photos")
        if rec.get("id") in skip or not isinstance(photos, dict):
            continue
        gone = rec.get("photo_gone") if isinstance(rec.get("photo_gone"), list) else []
        for field in [k for k, v in photos.items() if not v and k not in gone]:
            if tried >= PHOTO_RETRY_MAX:
                return fixed, changed
            tried += 1
            try:
                ct, data = client.photo(form_id, admin_key, rec["id"], field)
            except FormsError as ex:
                if ex.code in (404, 410):              # 웹에 없음(410 = PC 에 보관했다며 웹에서 지운 사진)
                    gone = gone + [field]
                    rec["photo_gone"] = gone
                    changed = True
                    continue
                return fixed, changed
            path = registry.photo_path(form_id, rec["id"], field, ct or "image/jpeg")
            _atomic_write(path, data)
            photos[field] = "photos/" + path.name
            _note_saved(rec, field, data)
            fixed += 1
            changed = True
    return fixed, changed


def _note_saved(rec: dict, field: str, data: bytes) -> None:
    """받은 사진의 내용 해시·받은 시각 — 웹에서 지울 때 웹의 사진과 같은지 맞춰 본다(core/web_storage)."""
    rec.setdefault("photo_sha", {})[field] = hashlib.sha256(data).hexdigest()
    rec.setdefault("photo_saved", {})[field] = _utc_now()


def sync(registry: FormRegistry, client: CloudClient, form_id: str) -> dict:
    """아직 안 받은 기록(seq > last_seq)과 그 사진을 받아 이 PC에 보탠다(이력은 전부 보관).

    반환: new 새 기록(고쳐 보낸 것 포함, 삭제 요청 제외)·corrections 그중 고쳐 보낸 수·deletions 새 삭제 요청·
    late 닫은 뒤에 도착한 것·total 현재 기록 수·received 받은 전체 수·closed 닫힘 여부.
    같은 양식의 가져오기는 차례로 — 자동 새로고침과 '지금 가져오기'가 겹쳐도 기록이 두 번 쌓이지 않는다.
    """
    with _form_lock(form_id):
        form = registry.get(form_id)
        if not form:
            raise FormsError("없는 양식입니다.")
        entries = registry.load_entries(form_id)
        if form.get("web_cleared"):                    # 웹에서 비운 양식 — 받을 것이 없다(기록은 이 PC 에)
            _, s = current_records(entries)
            return {"new": 0, "corrections": 0, "deletions": 0, "late": 0, "photos_fixed": 0,
                    "total": s["count"], "received": s["received"], "closed": True, "web_cleared": form["web_cleared"]}
        known = {e["id"] for e in entries}
        last = int(form.get("last_seq") or 0)
        closed = bool(form.get("closed"))
        closed_at = str(form.get("closed_at") or "")
        added: list[dict] = []
        web_bytes = form.get("web_bytes")
        reviews = None
        while True:
            try:
                r = client.entries(form_id, form["admin_key"], since=last)
            except FormsError as ex:
                if ex.code == 410:                     # 웹에서 이미 비운 양식(이 PC 가 비운 뒤 기록을 잃었다가 되살린 경우 등)
                    registry.update(form_id, web_cleared=_utc_now(), closed=True)
                raise
            if isinstance(r.get("storage_bytes"), (int, float)):
                web_bytes = int(r["storage_bytes"])
            closed = bool(r.get("closed"))
            if not closed:
                closed_at = ""
            elif r.get("closed_at"):
                closed_at = str(r["closed_at"])          # 웹이 적어 둔 닫은 시각(이 PC 시계보다 정확)
            batch = r.get("entries") or []
            if isinstance(r.get("reviews"), list):
                reviews = r["reviews"]                   # 검수(보완 요청·승인) — 다른 관리자 PC 가 한 것도
            for e in batch:
                last = max(last, int(e.get("seq") or 0))
                if e.get("id") in known or not _ENTRY_ID.match(str(e.get("id") or "")):
                    continue
                rec = {"seq": int(e.get("seq") or 0), "id": e["id"], "created": str(e.get("created") or ""),
                       "received": str(e.get("received") or ""), "client_id": str(e.get("client_id") or ""),
                       "values": e.get("values") if isinstance(e.get("values"), dict) else {},
                       "meta": e.get("meta") if isinstance(e.get("meta"), dict) else {}, "photos": {}}
                rec["meta"].pop("fs", None)              # 휴대전화의 입력 상태(다른 기기에서 고치기용) — 이 PC 에는 필요 없다
                if closed and _arrived_after(rec["received"], closed_at):
                    rec["late"] = True                   # 닫기 전에 써 둔 기록이 신호가 잡힌 뒤 도착
                for p in e.get("photos") or []:
                    field = str(p.get("field") or "")
                    if p.get("released"):                # 웹에서 지운 사진(앞서 이 PC 가 보관) — 받을 수 없다
                        rec["photos"][field] = ""
                        rec.setdefault("photo_gone", []).append(field)
                        rec.setdefault("photo_released", {})[field] = str(p["released"])
                        continue
                    try:
                        ct, data = client.photo(form_id, form["admin_key"], e["id"], field)
                    except FormsError:
                        rec["photos"][field] = ""        # 사진만 못 받음 — 기록은 보관
                        continue
                    path = registry.photo_path(form_id, e["id"], field, p.get("mime") or ct)
                    _atomic_write(path, data)            # 쓰기 실패는 가져오기 전체를 실패로 — 다음에 처음부터 다시 받는다
                    rec["photos"][field] = "photos/" + path.name
                    _note_saved(rec, field, data)
                entries.append(rec)
                known.add(e["id"])
                added.append(rec)
            if len(batch) < PAGE:
                break
        fixed, changed = _refetch_photos(registry, client, form_id, form["admin_key"], entries, {x["id"] for x in added})
        if added or changed:
            entries.sort(key=lambda z: z.get("seq", 0))
            registry.save_entries(form_id, entries)
        if reviews is not None:
            from core.fieldctx import merge_server_reviews, push_pending
            pushed = push_pending(registry, client, form_id)      # 알리지 못한 이 PC 의 검수부터 — 웹의 옛 값에 덮이지 않게
            merge_server_reviews(registry, form_id, reviews, entries, pushed)
        _, s = current_records(entries)
        registry.update(form_id, last_seq=last, count=s["count"], received=s["received"], corrected=s["corrected"],
                        deleted=s["deleted"], late=s["late"], closed=closed, closed_at=closed_at,
                        synced=time.strftime("%Y-%m-%dT%H:%M:%S"), web_bytes=web_bytes)
    n_del = sum(1 for x in added if _meta(x).get("deleted") is True)
    n_fix = sum(1 for x in added if _meta(x).get("replaces") and _meta(x).get("deleted") is not True)
    return {"new": len(added) - n_del, "corrections": n_fix, "deletions": n_del,
            "late": sum(1 for x in added if x.get("late")), "photos_fixed": fixed,
            "total": s["count"], "received": s["received"], "closed": closed}


def set_closed(registry: FormRegistry, client: CloudClient, form_id: str, closed: bool) -> dict:
    with _form_lock(form_id):
        form = registry.get(form_id)
        if not form:
            raise FormsError("없는 양식입니다.")
        if form.get("web_cleared"):
            raise FormsError("웹에서 비운 양식은 다시 열거나 닫을 수 없습니다(기록은 이 PC 에 보관되어 있습니다).", 409)
        if not closed and form.get("closed"):
            try:       # 다시 열면 웹이 닫은 시각을 지우므로, 닫혀 있는 동안 늦게 온 기록은 먼저 '닫은 뒤 도착'으로 받아 둔다
                sync(registry, client, form_id)
            except FormsError:
                pass
            form = registry.get(form_id) or form
        client.set_closed(form_id, form["admin_key"], closed)
        # 닫은 시각 — 웹이 정한 값은 다음 가져오기 때 받아 오고, 그 전까지는 이 PC 시계로
        at = (form.get("closed_at") if form.get("closed") and form.get("closed_at") else _utc_now()) if closed else ""
        return public_dto(registry.update(form_id, closed=closed, closed_at=at) or form)


def delete(registry: FormRegistry, client: CloudClient, form_id: str) -> None:
    """웹의 양식·기록을 지우고 이 PC의 보관 폴더도 지운다(내보낸 엑셀·PDF 는 output 에 남음)."""
    with _form_lock(form_id):          # 가져오는 중이면 끝나길 기다린다 — 지운 폴더에 기록이 되살아나지 않게
        form = registry.get(form_id)
        if not form:
            raise FormsError("없는 양식입니다.")
        if not is_project_copy(form):            # 프로젝트에서 받아 온 양식은 이 PC 의 사본만 지운다(웹의 양식은 만든 PC 가 관리)
            client.delete(form_id, form["admin_key"])
        registry.remove(form_id)
    with _FORM_LOCKS_GUARD:
        _FORM_LOCKS.pop(form_id, None)


# ---------------------------------------------------------------- 내보내기

def local_time(iso: str) -> str:
    """웹이 준 UTC 시각 → 이 PC 시간대의 'YYYY-MM-DD HH:MM'."""
    try:
        s = str(iso).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError, OverflowError):
        return str(iso or "")


def _photo_file(registry: FormRegistry, form_id: str, entry: dict, field: str) -> str | None:
    rel = (entry.get("photos") or {}).get(field)
    if not rel:
        return None
    p = registry.root / form_id / rel
    return str(p) if p.exists() else None


def entry_rows(registry: FormRegistry, form_id: str, definition: dict,
               entries: list[dict], approvals: dict | None = None) -> tuple[list[str], list[dict], list[str]]:
    # approvals: {기록 id: 승인(core/fieldctx.approval_of — 확인자 칸을 채우기 전 값으로 판정한 것)} — 승인이 하나라도 있으면 '승인' 열
    """기록 → 엑셀 행. 표(여러 행) 값은 일괄 처리와 같은 방식으로 줄마다 한 행으로 펼친다.
    entries 는 current_records() 가 준 '현재 기록'이어야 한다(고쳐진·삭제된 기록이 행으로 나가지 않게)."""
    from core.form_fill import photo_gps_of
    from core.table_rows import TABLE_MARK, explode_rows
    from core.template.writer import IMG_PREFIX

    gps = bool(definition.get("gps"))
    base = ["기록일시"] + (["위도", "경도", "위치오차m"] if gps else [])
    # '보낸 사람'은 맨 끝 — 예전 엑셀의 열 자리(매크로·수식)가 밀리지 않게
    approvals = {k: v for k, v in (approvals or {}).items() if v}
    # 사진의 촬영 위치(EXIF GPS) 열 — 위치가 든 사진 칸만, 맨 끝에(예전 엑셀의 열 자리가 밀리지 않게)
    pg_keys = [f["key"] for f in definition.get("fields", []) if f.get("type") == "image"
               and any(photo_gps_of(e, f["key"]) and _photo_file(registry, form_id, e, f["key"]) for e in entries)]
    pg_cols = [f"{k} {x}" for k in pg_keys for x in ("위도", "경도", "촬영시각")]
    # 종명 칸(국가생물종목록을 쓰는 양식) — 정명·학명·원기재명·KTSN 열(맨 끝, 표는 그 종명 열 바로 뒤)
    from core.species import TAXON_COLS, taxon_info
    tinfo = taxon_info(registry, registry.get(form_id) or {})
    sp_keys = [f["key"] for f in definition.get("fields", []) if tinfo and f.get("ctx") == "species" and f.get("type") != "table"]
    sp_cols = [f"{k} {x}" for k in sp_keys for x in TAXON_COLS]
    fields = base + [f["key"] for f in definition.get("fields", [])] + ["보낸 사람"] + (["승인"] if approvals else []) + pg_cols + sp_cols
    num_fields = ["위도", "경도", "위치오차m"] if gps else []
    num_fields += [f["key"] for f in definition.get("fields", []) if f.get("type") == "number"]
    num_fields += [f"{k} {x}" for k in pg_keys for x in ("위도", "경도")]
    out_fields: list[str] = []
    rows: list[dict] = []
    for e in entries:
        values = e.get("values") or {}
        row: dict = {"_파일명": f"기록 {e.get('seq', '')}", "기록일시": local_time(e.get("created", "")),
                     "보낸 사람": _text(_meta(e).get("sender"))[:40] + (" (인증)" if isinstance(_meta(e).get("auth"), dict) else "")}
        if approvals:                                  # 확인자 승인(core/fieldctx) — 승인 뒤 고쳐진 기록은 '무효'
            a = approvals.get(e.get("id"))
            row["승인"] = "" if not a else (f"{a['name']} {a['at']}" if a["valid"] else f"무효(승인 뒤 고쳐짐 · {a['name']})")
        if gps:
            g = _meta(e).get("gps") or {}
            row["위도"] = "" if g.get("lat") is None else str(g["lat"])
            row["경도"] = "" if g.get("lon") is None else str(g["lon"])
            row["위치오차m"] = "" if g.get("acc") is None else str(g["acc"])
        for f in definition.get("fields", []):
            k, t = f["key"], f.get("type")
            v = values.get(k)
            if t == "title":
                row[k] = f.get("value", "")
            elif t == "check":
                row[k] = f.get("label", k) if v is True or str(v).lower() in ("true", "1") else ""
            elif t == "image":
                p = _photo_file(registry, form_id, e, k)
                row[k] = (IMG_PREFIX + p) if p else ""
                if k in pg_keys:
                    g = photo_gps_of(e, k) if p else None
                    row[f"{k} 위도"] = "" if not g else f"{g['lat']:.6f}"
                    row[f"{k} 경도"] = "" if not g else f"{g['lon']:.6f}"
                    row[f"{k} 촬영시각"] = (g or {}).get("t", "")
            elif t == "table":
                cols = list(f.get("columns") or ["값"])
                trs = [{c: _text(r.get(c)) for c in cols} for r in (v or []) if isinstance(r, dict)]
                spc = [c for c in cols if tinfo and (f.get("col_ctx") or {}).get(c) == "species"]
                if spc:                                 # 표의 종명 열 — 그 열 바로 뒤에 정명·학명·원기재명·KTSN
                    tx = _meta(e).get("taxa") if isinstance(_meta(e).get("taxa"), dict) else {}
                    for ri, tr in enumerate(trs):
                        for c in spc:
                            got = tinfo(tr.get(c), tx.get(f"{k}#{ri},{cols.index(c)}"))
                            for x in TAXON_COLS:
                                tr[f"{c} {x}"] = got[x]
                    cols = [y for c in cols for y in ([c] + [f"{c} {x}" for x in TAXON_COLS] if c in spc else [c])]
                row[k] = {TABLE_MARK: True, "columns": cols, "rows": trs}
            else:
                row[k] = _text(v)
                if k in sp_keys:
                    tx = _meta(e).get("taxa") if isinstance(_meta(e).get("taxa"), dict) else {}
                    got = tinfo(v, tx.get(k))
                    for x in TAXON_COLS:
                        row[f"{k} {x}"] = got[x]
        exploded, ef = explode_rows(row, fields)
        for x in exploded[1:]:                     # 표 줄마다 펼친 행 — 사진은 첫 행에만(파일이 커지지 않게)
            for k, v in list(x.items()):
                if isinstance(v, str) and v.startswith(IMG_PREFIX):
                    x[k] = ""
        for x in ef:
            if x not in out_fields:
                out_fields.append(x)
        rows.extend(exploded)
    return out_fields or list(fields), rows, num_fields


def _text(v) -> str:
    if v is None or v is False:
        return ""
    if v is True:
        return "√"
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(v)
    if isinstance(v, list) and all(isinstance(x, (str, int, float)) for x in v):
        return ", ".join(str(x).strip() for x in v if str(x).strip())      # 여러 개 고르기
    if isinstance(v, (list, dict)):
        return json.dumps(v, ensure_ascii=False)
    return str(v).strip()


def export_excel(registry: FormRegistry, form_id: str, out_path: str | Path) -> str:
    from core.template.writer import write_bundle_excel
    form = registry.get(form_id)
    if not form:
        raise FormsError("없는 양식입니다.")
    definition = form.get("definition") or registry.load_snapshot(form_id).get("definition") or {}
    entries, _ = current_records(registry.load_entries(form_id))       # 고쳐진·삭제된 기록은 빼고
    from core.fieldctx import approval_of, load_approvals, with_approvals
    ap = load_approvals(registry, form_id)
    info = {e.get("id"): approval_of(e, ap) for e in entries}          # 확인자 칸을 채우기 전 값으로 판정
    fields, rows, nums = entry_rows(registry, form_id, definition, with_approvals(definition, entries, ap), info)
    write_bundle_excel([{"label": form.get("title") or "디지털입력", "fields": fields, "rows": rows,
                         "num_fields": nums}], str(out_path), first_col="기록")
    return str(out_path)


def export_pdf(registry: FormRegistry, form_id: str, out_path: str | Path, entry_id: str | None = None,
               proof: bool = False) -> dict:
    """기록마다 양식 한 벌씩 채운 현장조사표 PDF. entry_id 를 주면 그 기록 하나만.
    proof: 증빙판 — 칸 모서리에 출처(자·인·대·고·확), 종이 원본을 옮겨 적은 기록은 원본 대조 쪽을 뒤에 붙인다."""
    from core.form_fill import fill_pdf
    form = registry.get(form_id)
    if not form:
        raise FormsError("없는 양식입니다.")
    tpl_pdf = registry.template_pdf(form_id)
    if tpl_pdf is None:
        raise FormsError("이 양식에는 함께 저장된 양식 PDF 가 없어 조사표 PDF 를 만들 수 없습니다 — "
                         "템플릿 디자이너에서 양식 PDF 를 연 채로 템플릿을 저장한 뒤 양식을 다시 만드세요. (엑셀은 됩니다)")
    snap = registry.load_snapshot(form_id)
    boxes = snap.get("boxes") or []
    received = registry.load_entries(form_id)
    entries, _ = current_records(received)                             # 고쳐진·삭제된 기록은 빼고
    if entry_id:
        picked = [e for e in entries if e.get("id") == entry_id]
        if not picked and any(e.get("id") == entry_id for e in received):
            raise FormsError("그 기록은 고쳐서 다시 보냈거나 삭제 요청을 받아 현재 기록이 아닙니다.")
        entries = picked
    if not entries:
        raise FormsError("아직 받은 기록이 없습니다.")
    from core.fieldctx import load_approvals, with_approvals      # 승인된 기록은 확인자 칸에 승인자
    definition = form.get("definition") or snap.get("definition") or {}
    entries = with_approvals(definition, entries, load_approvals(registry, form_id))
    from core.fieldctx import proof_pages, provenance_of
    return fill_pdf(str(tpl_pdf), boxes, entries, str(out_path),
                    photo_path=lambda e, field: _photo_file(registry, form_id, e, field),
                    gps=bool(form.get("gps")),
                    provenance=(lambda e: provenance_of(definition, e)) if proof else None,
                    appendix=(lambda e: proof_pages(registry, form_id, definition, e)) if proof else None)


def qr_svg(url: str) -> str:
    """공유 링크 QR(SVG 문자열) — 현장 조사자가 휴대전화 카메라로 찍어 연다."""
    import io as _io
    import segno
    buf = _io.BytesIO()          # svg_inline 은 xmlns 를 빼므로 <img src> 로는 안 그려진다 — 온전한 문서로
    segno.make(url, error="m").save(buf, kind="svg", scale=6, border=2, dark="#1e2126", xmldecl=False, svgns=True)
    return buf.getvalue().decode("utf-8")


def safe_name(s: str) -> str:
    return _UNSAFE.sub("_", str(s or "")).strip("_")[:40] or "양식"
