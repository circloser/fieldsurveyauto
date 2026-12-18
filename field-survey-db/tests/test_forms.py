"""데이터 입력 관리 — 템플릿 → 디지털 입력 양식 → 기록 가져오기 → 엑셀·현장조사표 PDF.

오토다타 웹(worker/index.js 의 Durable Object)은 여기서 같은 규칙의 가짜 서버로 대신한다
(양식 만들기 → 입력 키/관리 키, 기록 보내기 → seq, since 뒤의 기록만, 사진 따로, 닫기·삭제,
 닫힌 양식은 '닫기 전에 쓴 기록(created ≤ 닫은 시각 + 1분)'을 닫은 뒤 7일까지 받음, meta.* 는 그대로 보관).
"""
from __future__ import annotations

import base64
import http.server
import io
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as app_main
from core import forms
from core.template.store import TemplateStore
from core.net import http_open  # http·https 전용(file:// 등 열지 않음)

ORIGIN_RE = re.compile(r"^http://127\.0\.0\.1:\d+$")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _ts(s: str) -> datetime:
    return datetime.fromisoformat(str(s).replace("Z", "+00:00"))


class _Cloud(http.server.BaseHTTPRequestHandler):
    forms: dict = {}
    publish_key = ""
    port = 0
    put_status = None          # 쪽 그림 올리기 실패 흉내(404 = 예전 웹, 500 = 끊김)
    delay = 0.0                # 기록·사진 내려받기를 느리게(가져오기 두 개가 겹치게)
    expose_closed_at = True    # 기록 목록에 닫은 시각을 실어 주는 웹인가(False = 예전 웹)
    photo_fail = 0             # 사진 내려받기를 이만큼 끊김(503)으로 — 가져오는 중 신호가 흔들린 경우
    photo_gets = 0             # 사진 내려받기 요청 수
    late_days = 7              # 닫은 뒤 늦은 기록을 받는 기간(worker LATE_DAYS) — 웹에서 비우기는 이 기간이 지나야

    def _storage(self, f) -> int:
        return 4096 + sum(len(p[1]) for p in f["photos"].values())

    def log_message(self, *a):  # noqa: D401
        pass

    def _json(self, code, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("content-type", "application/json; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("content-length") or 0)
        return json.loads(self.rfile.read(n).decode("utf-8")) if n else {}

    def _form(self, fid):
        return self.forms.get(fid)

    def do_POST(self):  # noqa: N802
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path == "/api/forms":
            # 클라우드플레어처럼 파이썬 기본 UA 는 봇으로 막는다(실서버에서 403 error code 1010 이 났던 회귀)
            if (self.headers.get("user-agent") or "").lower().startswith("python-urllib"):
                self.send_response(403)
                self.send_header("content-type", "text/plain")
                self.end_headers()
                self.wfile.write(b"error code: 1010\n")
                return None
            if self.publish_key and self.headers.get("x-publish-key") != self.publish_key:
                return self._json(403, {"error": "양식 만들기 키가 맞지 않습니다."})
            d = self._body()
            fid = "t" + secrets.token_hex(4)
            wk, ak = secrets.token_hex(8), secrets.token_hex(16)
            self.forms[fid] = {"definition": d["definition"], "write_key": wk, "admin_key": ak,
                               "closed": False, "closed_at": "", "entries": [], "photos": {}}
            return self._json(201, {"id": fid, "write_key": wk, "admin_key": ak,
                                    "share_url": f"http://127.0.0.1:{self.port}/f/{fid}?k={wk}"})
        m = re.match(r"^/api/forms/([a-z0-9]+)/(entries|close|open|photos/release|archive)$", u.path)
        if not m or not self._form(m.group(1)):
            return self._json(404, {"error": "없는 양식입니다."})
        f = self._form(m.group(1))
        if f.get("archived") and m.group(2) != "archive":       # 웹에서 비운 양식 — worker 처럼 410
            return self._json(410, {"error": "조사가 끝나 정리된 양식입니다."})
        if m.group(2) == "entries":
            if (q.get("k") or [""])[0] != f["write_key"]:
                return self._json(403, {"error": "링크의 키가 맞지 않습니다."})
            e = self._body()
            if f["closed"]:
                # 닫기 전에 써 둔 기록은 닫은 뒤 7일까지 받는다(기기 시계 1분 오차 허용) — worker/index.js submit 과 같은 규칙
                try:
                    at, made = _ts(f.get("closed_at") or ""), _ts(e.get("created") or "")
                    ok = made <= at + timedelta(minutes=1) and _now() - at <= timedelta(days=7)
                except ValueError:
                    ok = False
                if not ok:
                    return self._json(409, {"error": "입력이 닫힌 양식입니다."})
            dup = next((x for x in f["entries"] if x["id"] == e["id"]), None)
            if dup:
                return self._json(200, {"ok": True, "seq": dup["seq"], "duplicate": True})
            seq = len(f["entries"]) + 1
            photos = []
            if len(e.get("photos") or {}) > 8:         # 사진은 기록마다 8장까지(예전엔 조용히 잘랐으나 이제 413)
                return self._json(413, {"error": "사진은 기록 하나에 8장까지 보낼 수 있습니다."})
            for field, data_url in (e.get("photos") or {}).items():
                mm = re.match(r"^data:(image/\w+);base64,(.+)$", data_url)
                raw = base64.b64decode(mm.group(2))
                f["photos"][(e["id"], field)] = (mm.group(1), raw)
                photos.append({"field": field, "mime": mm.group(1), "size": len(raw)})
            f["entries"].append({"seq": seq, "id": e["id"], "created": e.get("created"), "received": _iso(_now()),
                                 "client_id": e.get("client_id"), "values": e.get("values") or {},
                                 "meta": e.get("meta") or {}, "photos": photos})
            return self._json(201, {"ok": True, "seq": seq})
        if self.headers.get("x-admin-key") != f["admin_key"]:
            return self._json(403, {"error": "관리 키가 맞지 않습니다."})
        if m.group(2) == "photos/release":                      # worker releasePhotos — 해시가 같을 때만 지우고 표시를 남김
            import hashlib
            results = []
            for it in (self._body().get("items") or [])[:100]:
                k = (it.get("entry_id"), it.get("field"))
                p = f["photos"].get(k)
                if not p:
                    rel = f.setdefault("released", {}).get(k)
                    results.append({**it, "status": "released" if rel else "missing", "at": rel})
                    continue
                if hashlib.sha256(p[1]).hexdigest() != it.get("sha256"):
                    results.append({**it, "status": "mismatch"})
                    continue
                at = _iso(_now())
                del f["photos"][k]
                f.setdefault("released", {})[k] = at
                for e in f["entries"]:
                    if e["id"] == k[0]:
                        for ph in e["photos"]:
                            if ph["field"] == k[1]:
                                ph["released"] = at
                results.append({**it, "status": "released", "at": at})
            return self._json(200, {"ok": True, "results": results, "storage_bytes": self._storage(f)})
        if m.group(2) == "archive":                             # worker archive — 닫은 뒤 late_days 가 지나야
            if f.get("archived"):
                return self._json(200, {"ok": True, "archived": f["archived"], "already": True})
            if not f["closed"]:
                return self._json(409, {"error": "입력을 닫은 양식만 웹에서 비울 수 있습니다."})
            if _now() - _ts(f["closed_at"]) < timedelta(days=self.late_days):
                return self._json(409, {"error": "닫은 뒤 7일 동안은 비울 수 없습니다."})
            f["archived"] = _iso(_now())
            f["entries"], f["photos"], f["pages"] = [], {}, {}
            return self._json(200, {"ok": True, "archived": f["archived"], "storage_bytes": 512})
        closing = m.group(2) == "close"
        if closing and not f["closed"]:
            f["closed_at"] = _iso(_now())
        if not closing:
            f["closed_at"] = ""
        f["closed"] = closing
        return self._json(200, {"ok": True, "closed": f["closed"]})

    def do_GET(self):  # noqa: N802
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        m = re.match(r"^/api/forms/([a-z0-9]+)/entries$", u.path)
        if m:
            f = self._form(m.group(1))
            if not f:
                return self._json(404, {"error": "없는 양식입니다."})
            if self.headers.get("x-admin-key") != f["admin_key"]:
                return self._json(403, {"error": "관리 키가 맞지 않습니다."})
            if f.get("archived"):
                return self._json(410, {"error": "웹에서 비운 양식입니다."})
            since = int((q.get("since") or ["0"])[0])
            ents = [e for e in f["entries"] if e["seq"] > since]
            if self.delay:
                time.sleep(self.delay)
            return self._json(200, {"entries": ents, "total": len(f["entries"]),
                                    "last_seq": len(f["entries"]), "closed": f["closed"],
                                    "closed_at": (f.get("closed_at") or None) if self.expose_closed_at else None,
                                    "storage_bytes": self._storage(f), "definition": f["definition"]})
        m = re.match(r"^/api/forms/([a-z0-9]+)/photos/([^/]+)/(.+)$", u.path)
        if m:
            f = self._form(m.group(1))
            if not f or self.headers.get("x-admin-key") != f["admin_key"]:
                return self._json(403, {"error": "관리 키가 맞지 않습니다."})
            _Cloud.photo_gets += 1
            if _Cloud.photo_fail > 0:
                _Cloud.photo_fail -= 1
                return self._json(503, {"error": "잠시 끊김(시험)"})
            p = f["photos"].get((m.group(2), urllib.parse.unquote(m.group(3))))
            if not p:
                if (f.get("released") or {}).get((m.group(2), urllib.parse.unquote(m.group(3)))):
                    return self._json(410, {"error": "PC 에 보관되어 웹에서 지운 사진입니다."})
                return self._json(404, {"error": "사진 없음"})
            self.send_response(200)
            self.send_header("content-type", p[0])
            self.send_header("content-length", str(len(p[1])))
            self.end_headers()
            self.wfile.write(p[1])
            return None
        return self._json(404, {"error": "없는 주소입니다."})

    def do_PUT(self):  # noqa: N802
        m = re.match(r"^/api/forms/([a-z0-9]+)/pages/(\d+)$", urllib.parse.urlparse(self.path).path)
        n = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(n) if n else b""
        if self.put_status:
            return self._json(self.put_status, {"error": "쪽 그림을 받을 수 없습니다(시험)."})
        f = self._form(m.group(1)) if m else None
        if not f:
            return self._json(404, {"error": "없는 양식입니다."})
        if self.headers.get("x-admin-key") != f["admin_key"]:
            return self._json(403, {"error": "관리 키가 맞지 않습니다."})
        f.setdefault("pages", {})[int(m.group(2))] = (self.headers.get("content-type"), body)
        return self._json(200, {"ok": True})

    def do_DELETE(self):  # noqa: N802
        m = re.match(r"^/api/forms/([a-z0-9]+)$", urllib.parse.urlparse(self.path).path)
        f = self._form(m.group(1)) if m else None
        if not f:
            return self._json(404, {"error": "없는 양식입니다."})
        if self.headers.get("x-admin-key") != f["admin_key"]:
            return self._json(403, {"error": "관리 키가 맞지 않습니다."})
        del self.forms[m.group(1)]
        return self._json(200, {"ok": True})


def _phone_submit(origin, fid, wk, entry):
    """휴대전화 입력 페이지가 하듯 기록 하나를 웹에 보낸다."""
    req = urllib.request.Request(f"{origin}/api/forms/{fid}/entries?k={wk}", method="POST",
                                 data=json.dumps(entry, ensure_ascii=False).encode("utf-8"),
                                 headers={"content-type": "application/json"})
    try:
        with http_open(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


BOXES = [
    {"field": "P1_제목", "page": 0, "x0": 150, "y0": 40, "x1": 450, "y1": 70, "mode": "title", "use_anchor": False,
     "anchor": {"label": "탐조 기록표", "relation": "right"}, "order": 1},
    {"field": "조사지역", "page": 0, "x0": 150, "y0": 100, "x1": 400, "y1": 122, "mode": "text", "use_anchor": True,
     "anchor": {"label": "조사 지역", "relation": "right"}, "order": 2},
    {"field": "개체수", "page": 0, "x0": 150, "y0": 130, "x1": 250, "y1": 152, "mode": "number", "use_anchor": True,
     "anchor": {"label": "개체수(마리)", "relation": "right"}, "order": 3},
    {"field": "야간조사", "page": 0, "x0": 300, "y0": 130, "x1": 322, "y1": 152, "mode": "check", "use_anchor": False,
     "anchor": {"label": "탐조 기록표", "relation": "right"}, "order": 4},
    {"field": "현장사진", "page": 0, "x0": 100, "y0": 170, "x1": 300, "y1": 320, "mode": "image", "order": 5},
    {"field": "관찰표", "page": 0, "x0": 100, "y0": 400, "x1": 500, "y1": 500, "mode": "table",
     "columns": ["시각", "행동", "비고"], "order": 6},
]


def _make_template_pdf(path: Path) -> None:
    """라벨과 표 칸 선이 있는 양식 PDF 한 쪽(박스 좌표와 맞춤)."""
    import fitz
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    font = fitz.Font("cjk")
    tw = fitz.TextWriter(page.rect)
    tw.append((150, 62), "탐조 기록표", font=font, fontsize=16)
    tw.append((60, 116), "조사 지역", font=font, fontsize=10)
    tw.append((60, 146), "개체수(마리)", font=font, fontsize=10)
    tw.append((260, 146), "야간", font=font, fontsize=10)
    tw.append((60, 190), "현장 사진", font=font, fontsize=10)
    for j, c in enumerate(["시각", "행동", "비고"]):
        tw.append((105 + j * 133, 417), c, font=font, fontsize=10)
    tw.append((155, 116), "예시값", font=font, fontsize=9)          # '작성 예시' 양식 — 값·√ 가 이미 인쇄됨
    tw.append((306, 146), "√", font=font, fontsize=10)
    tw.write_text(page)
    for r in (fitz.Rect(150, 100, 400, 122), fitz.Rect(150, 130, 250, 152), fitz.Rect(300, 130, 322, 152),
              fitz.Rect(100, 170, 300, 320)):
        page.draw_rect(r, color=(0, 0, 0), width=0.8)
    xs = [100, 233, 366, 500]
    for i in range(4):                       # 머리글 1줄 + 데이터 3줄
        for j in range(3):
            page.draw_rect(fitz.Rect(xs[j], 400 + i * 25, xs[j + 1], 425 + i * 25), color=(0, 0, 0), width=0.8)
    doc.save(str(path))
    doc.close()


def _jpeg(color=(40, 130, 210)) -> bytes:
    from PIL import Image
    im = Image.new("RGB", (320, 240), color)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=75)
    return buf.getvalue()


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    _Cloud.forms = {}
    _Cloud.publish_key = ""
    _Cloud.delay = 0.0
    _Cloud.expose_closed_at = True
    _Cloud.photo_fail = 0
    _Cloud.photo_gets = 0
    _Cloud.late_days = 7
    monkeypatch.setattr(app_main, "_maybe_release", lambda form_id: None)   # 가져오기 뒤 사진 정리(따로 도는 일)는 시험마다 직접
    httpd =http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Cloud)
    _Cloud.port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{_Cloud.port}"
    monkeypatch.setenv("AUTODATA_FORMS_ORIGIN", origin)
    monkeypatch.delenv("AUTODATA_FORMS_PUBLISH_KEY", raising=False)
    monkeypatch.setattr(app_main, "_FORMS", forms.FormRegistry(tmp_path / "forms.json", tmp_path / "forms"))
    monkeypatch.setattr(app_main, "_TEMPLATES", TemplateStore(tmp_path / "templates.json"))
    monkeypatch.setattr(app_main.config, "TEMPLATE_PDF_DIR", tmp_path / "tpdf")
    monkeypatch.setattr(app_main.config, "OUTPUT_DIR", tmp_path / "out")
    (tmp_path / "tpdf").mkdir()
    (tmp_path / "out").mkdir()
    app_main._TEMPLATES.save("시험양식", BOXES)
    _make_template_pdf(app_main._tpl_pdf_path("시험양식"))
    yield {"origin": origin, "registry": app_main._FORMS, "tmp": tmp_path}
    httpd.shutdown()


def test_build_definition_types_labels_and_columns():
    d = forms.build_definition("시험양식", BOXES, title="", gps=True)
    assert d["title"] == "시험양식" and d["gps"] is True and d["template"] == "시험양식"
    by = {f["key"]: f for f in d["fields"]}
    assert by["P1_제목"]["type"] == "title" and by["P1_제목"]["value"] == "탐조 기록표"
    assert by["조사지역"]["label"] == "조사 지역"          # 라벨 기준 박스 → 인쇄된 라벨
    assert by["야간조사"]["label"] == "야간조사"           # 라벨을 안 쓰는 박스 → 박스 이름
    assert by["개체수"]["type"] == "number" and by["야간조사"]["type"] == "check"
    assert by["현장사진"]["type"] == "image" and by["관찰표"]["columns"] == ["시각", "행동", "비고"]
    only_title = forms.build_definition("x", [dict(BOXES[0]), dict(BOXES[5], columns=[])], gps=False)
    assert only_title["fields"][1]["columns"] == ["값"]
    with pytest.raises(forms.FormsError):
        forms.build_definition("x", [BOXES[0]])


def test_duplicate_and_placeholder_boxes():
    # 같은 이름 박스 → 일괄 처리와 같은 '이름 (2)' 규칙, 이름 없는 제목 박스('새 항목')는 입력 페이지에 안 보임
    boxes = [dict(BOXES[0], field="새 항목", anchor=None), dict(BOXES[1], field="비고", order=2),
             dict(BOXES[1], field="비고", order=3, page=1), dict(BOXES[0], field="새 항목", anchor=None, order=4, page=1)]
    dd = forms.dedup_boxes(boxes)
    assert [b["field"] for b in dd] == ["새 항목", "비고", "비고 (2)", "새 항목 (2)"]
    d = forms.build_definition("x", dd)
    assert [f["key"] for f in d["fields"]] == ["비고", "비고 (2)"]


def test_settings_from_env_and_config_file(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTODATA_FORMS_ORIGIN", raising=False)
    monkeypatch.delenv("AUTODATA_FORMS_PUBLISH_KEY", raising=False)
    # 기본 서버는 없다 — 기관이 자기 서버를 연결해야 한다
    assert forms.settings(tmp_path) == {"origin": "", "publish_key": "", "source": "none"}
    with pytest.raises(forms.FormsError, match="연결되지 않았습니다"):
        forms.CloudClient("").entries("abcdef1234", "k" * 32, 0)
    (tmp_path / forms.CONFIG_FILE).write_text("# 주석\nORIGIN = https://forms.example.org/\npublish_key=abc\n", encoding="utf-8")
    assert forms.settings(tmp_path) == {"origin": "https://forms.example.org", "publish_key": "abc", "source": "file"}
    # 화면에서 저장한 서버가 파일보다 먼저, 키는 암호화돼 파일에 평문으로 남지 않는다
    forms.save_server(tmp_path, "https://autodata.org-a.workers.dev/", "secret-key-123")
    raw = (tmp_path / forms.SERVER_FILE).read_text(encoding="utf-8")
    assert "secret-key-123" not in raw or '"encrypted": false' in raw
    assert forms.settings(tmp_path) == {"origin": "https://autodata.org-a.workers.dev", "publish_key": "secret-key-123", "source": "settings"}
    forms.save_server(tmp_path, "https://autodata.org-a.workers.dev", "")          # 빈 키 → 기존 키 유지
    assert forms.settings(tmp_path)["publish_key"] == "secret-key-123"
    forms.save_server(tmp_path, "https://other.workers.dev", "")                    # 다른 서버 → 키를 옮기지 않는다
    assert forms.settings(tmp_path)["publish_key"] == ""
    monkeypatch.setenv("AUTODATA_FORMS_ORIGIN", "http://127.0.0.1:8787")
    assert forms.settings(tmp_path)["origin"] == "http://127.0.0.1:8787"
    assert forms.settings(tmp_path)["source"] == "env"
    monkeypatch.delenv("AUTODATA_FORMS_ORIGIN")
    forms.save_server(tmp_path, "")                                                 # 비우면 연결 해제
    assert forms.settings(tmp_path)["source"] == "file"


def test_normalize_origin_rejects_bad_addresses():
    assert forms.normalize_origin(" https://a.workers.dev/ ") == "https://a.workers.dev"
    assert forms.normalize_origin("http://127.0.0.1:8787") == "http://127.0.0.1:8787"
    for bad in ("http://a.workers.dev", "ftp://a", "https://a.workers.dev/f/x", "a.workers.dev"):
        with pytest.raises(forms.FormsError):
            forms.normalize_origin(bad)


def test_client_for_uses_form_origin():
    cur = forms.CloudClient("https://new.workers.dev", "pk")
    assert forms.client_for({"origin": "https://new.workers.dev"}, cur) is cur
    assert forms.client_for(None, cur) is cur
    old = forms.client_for({"origin": "https://old.workers.dev/"}, cur)
    assert old.origin == "https://old.workers.dev" and old.publish_key == ""


def test_cloud_client_sends_own_user_agent(cloud):
    seen = {}
    orig = _Cloud.do_POST

    def spy(self):
        seen["ua"] = self.headers.get("user-agent")
        return orig(self)
    _Cloud.do_POST = spy
    try:
        forms.CloudClient(cloud["origin"]).create({"title": "x", "fields": [{"key": "a", "type": "text"}]})
    finally:
        _Cloud.do_POST = orig
    assert seen["ua"].startswith("AutoData-helper")


def test_qr_svg_and_local_time():
    svg = forms.qr_svg("https://autodata.singlena.workers.dev/f/abcdefghij?k=0123456789abcdef")
    assert svg.startswith("<svg") and "path" in svg
    assert re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$", forms.local_time("2026-09-22T10:00:00.000Z"))
    assert forms.local_time("") == "" and forms.local_time("이상한값") == "이상한값"


def test_api_rejects_bad_ids(cloud):
    c = TestClient(app_main.app)
    assert c.get("/api/forms/ZZ/entries").status_code == 404
    assert c.post("/api/forms/nope99/sync").status_code == 404
    assert c.post("/api/forms/publish", json={"template": "없는템플릿"}).status_code == 404


def test_publish_sync_export_roundtrip(cloud):
    c = TestClient(app_main.app)
    origin, reg = cloud["origin"], cloud["registry"]

    # 1. 양식 만들기 → 공유 링크(웹 주소) · 관리 키는 화면에 안 줌 · 스냅숏·양식 PDF 보관
    r = c.post("/api/forms/publish", json={"template": "시험양식", "title": "탐조 기록(시험)", "gps": True})
    assert r.status_code == 200, r.text
    form = r.json()["form"]
    fid = form["id"]
    assert form["share_url"].startswith(origin + "/f/") and "admin_key" not in form and form["has_pdf"]
    assert form["title"] == "탐조 기록(시험)" and form["definition"]["gps"] is True
    assert (reg.root / fid / "template.pdf").exists() and (reg.root / fid / "template.json").exists()
    listed = c.get("/api/forms").json()
    assert [f["id"] for f in listed["forms"]] == [fid] and listed["origin"] == origin
    qr = c.get(f"/api/forms/{fid}/qr.svg")
    assert qr.status_code == 200 and qr.headers["content-type"].startswith("image/svg+xml")

    # 2. 현장(휴대전화)에서 기록 2건 — 하나는 사진·표·위치 포함
    wk = form["write_key"]
    jpg = _jpeg()
    e1 = {"id": "entry0000000001", "client_id": "phoneA", "created": "2026-09-22T10:00:00.000Z",
          "values": {"조사지역": "남동유수지", "개체수": 12, "야간조사": True,
                     "관찰표": [{"시각": "09:10", "행동": "채식", "비고": ""},
                                {"시각": "09:40", "행동": "휴식", "비고": "둥지 근처"}]},
          "photos": {"현장사진": "data:image/jpeg;base64," + base64.b64encode(jpg).decode()},
          "meta": {"gps": {"lat": 37.4, "lon": 126.7, "acc": 8}}}
    e2 = {"id": "entry0000000002", "client_id": "phoneB", "created": "2026-09-22T10:05:00.000Z",
          "values": {"조사지역": "송도갯벌", "개체수": 3, "야간조사": False, "관찰표": []}, "photos": {}, "meta": {}}
    assert _phone_submit(origin, fid, wk, e1)[0] == 201
    assert _phone_submit(origin, fid, wk, e2)[0] == 201

    # 3. 가져오기 → 기록·사진이 이 PC에
    r = c.post(f"/api/forms/{fid}/sync")
    assert r.status_code == 200, r.text
    assert r.json()["new"] == 2 and r.json()["total"] == 2 and r.json()["form"]["count"] == 2
    d = c.get(f"/api/forms/{fid}/entries").json()
    ents = d["entries"]
    assert [e["seq"] for e in ents] == [1, 2]
    assert ents[0]["values"]["조사지역"] == "남동유수지" and ents[0]["values"]["관찰표"][1]["비고"] == "둥지 근처"
    assert re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$", ents[0]["created_local"])
    photo_url = ents[0]["photos"]["현장사진"]
    assert photo_url == f"/api/forms/{fid}/photo/entry0000000001/현장사진"
    p = c.get(photo_url)
    assert p.status_code == 200 and p.content == jpg
    assert (reg.root / fid / "photos").exists()

    # 3-1. 나눠 보기: 최근 기록부터 limit 건, 날짜별 건수, 바뀐 것이 없으면 unchanged, 작은 사진
    day = ents[0]["created_local"][:10]
    pg = c.get(f"/api/forms/{fid}/entries?limit=1").json()
    assert [e["seq"] for e in pg["entries"]] == [2] and pg["total"] == 2 and pg["matched"] == 2
    assert pg["days"] == [{"day": day, "n": 2}] and pg["rev"]
    assert [e["seq"] for e in c.get(f"/api/forms/{fid}/entries?limit=1&offset=1").json()["entries"]] == [1]
    assert c.get(f"/api/forms/{fid}/entries?limit=10&day_from=2099-01-01").json()["matched"] == 0
    assert c.get(f"/api/forms/{fid}/entries?limit=10&day_from={day}&day_to={day}").json()["matched"] == 2
    assert c.get(f"/api/forms/{fid}/entries?limit=1&rev={pg['rev']}").json() == {"unchanged": True, "rev": pg["rev"]}
    th = c.get(photo_url + "?thumb=1")
    assert th.status_code == 200 and th.headers["content-type"] == "image/jpeg" and th.content[:2] == b"\xff\xd8"
    assert list((reg.root.parent / "thumb_cache" / fid).glob("*.jpg"))      # 양식 폴더 밖(백업에 섞이지 않게)
    assert c.post(f"/api/forms/{fid}/sync").json()["new"] == 0          # 다시 가져와도 새 기록 없음

    # 4. 엑셀 — 표 기록은 줄마다 한 행, 숫자·위도는 수, 체크는 항목 이름, 사진은 그림
    r = c.get(f"/api/forms/{fid}/excel")
    assert r.status_code == 200 and "spreadsheetml" in r.headers["content-type"], r.text
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(r.content))
    ws = wb.worksheets[0]
    headers = [ws.cell(row=1, column=i).value for i in range(1, ws.max_column + 1)]
    assert headers == ["기록", "기록일시", "위도", "경도", "위치오차m", "P1_제목", "조사지역", "개체수",
                       "야간조사", "현장사진", "시각", "행동", "비고", "보낸 사람"]      # 보낸 사람은 맨 끝(예전 열 자리 유지) · 촬영 위치가 없으면 위치 열도 없음
    rows = [[ws.cell(row=r_, column=i).value for i in range(1, ws.max_column + 1)] for r_ in range(2, ws.max_row + 1)]
    assert len(rows) == 3                                        # 기록 1 = 표 2줄, 기록 2 = 1줄
    col = {h: i for i, h in enumerate(headers)}
    assert rows[0][col["기록"]] == "기록 1" and rows[1][col["기록"]] == "기록 1" and rows[2][col["기록"]] == "기록 2"
    assert rows[0][col["조사지역"]] == rows[1][col["조사지역"]] == "남동유수지"
    assert rows[0][col["개체수"]] == 12 and isinstance(rows[0][col["개체수"]], int)
    assert rows[0][col["위도"]] == 37.4 and rows[2][col["위도"]] is None
    assert rows[0][col["야간조사"]] == "야간조사" and rows[2][col["야간조사"]] is None
    assert rows[0][col["P1_제목"]] == "탐조 기록표"
    assert [rows[0][col["시각"]], rows[1][col["시각"]]] == ["09:10", "09:40"] and rows[1][col["비고"]] == "둥지 근처"
    assert rows[0][col["현장사진"]] is None and len(ws._images) == 1  # 그림으로 들어감

    # 5. 현장조사표 PDF — 기록마다 양식 한 벌, 값·체크·표·바닥글이 글자로 있음
    r = c.get(f"/api/forms/{fid}/pdf")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf", r.text
    import fitz
    pdf = fitz.open(stream=r.content, filetype="pdf")
    assert pdf.page_count == 2
    t0 = pdf[0].get_text()
    for s in ("남동유수지", "12", "√", "09:40", "휴식", "둥지 근처", "기록 1", "37.4"):
        assert s in t0, s
    assert len(pdf[0].get_images()) >= 1                         # 사진 삽입
    t1 = pdf[1].get_text()
    assert "송도갯벌" in t1 and "기록 2" in t1        # (인쇄된 예시 √ 는 글자로는 남고 눈에는 덮임 — 아래 픽셀 확인)
    one = c.get(f"/api/forms/{fid}/pdf", params={"entry": "entry0000000002"})
    assert fitz.open(stream=one.content, filetype="pdf").page_count == 1
    # 작성 예시 양식의 인쇄된 값·√ 는 흰색으로 덮인다(글자 추출에는 남지만 눈에는 안 보임) — 픽셀로 확인
    def dark(pg, x0, y0, x1, y1):
        pix = pg.get_pixmap(dpi=144, clip=fitz.Rect(x0, y0, x1, y1))
        return sum(1 for i in range(0, len(pix.samples), pix.n) if pix.samples[i] < 128)
    assert dark(pdf[1], 302, 132, 320, 150) == 0                 # 기록 2(체크 안 함): 인쇄된 √ 가 덮여 흰 칸
    assert dark(pdf[0], 302, 132, 320, 150) > 20                 # 기록 1(체크): √ 가 그려짐
    assert dark(pdf[0], 152, 102, 398, 120) > 50                 # 값 '남동유수지'는 보인다

    # 6. 입력 닫기 → 닫은 뒤에 쓴 새 기록은 못 보냄 → 다시 열기
    r = c.post(f"/api/forms/{fid}/close")
    assert r.status_code == 200 and r.json()["form"]["closed"] is True
    after = dict(e2, id="entry0000000003", created=_iso(_now() + timedelta(hours=1)))
    assert _phone_submit(origin, fid, wk, after)[0] == 409
    assert c.post(f"/api/forms/{fid}/open").json()["form"]["closed"] is False
    assert _phone_submit(origin, fid, wk, after)[0] == 201

    # 7. 삭제 → 웹·이 PC 모두 비움
    r = c.post(f"/api/forms/{fid}/delete")
    assert r.status_code == 200 and r.json()["forms"] == []
    assert fid not in _Cloud.forms and not (reg.root / fid).exists()
    assert c.get(f"/api/forms/{fid}/entries").status_code == 404


def test_publish_without_pdf_gives_excel_only(cloud):
    c = TestClient(app_main.app)
    app_main._TEMPLATES.save("PDF없음", BOXES[:4])
    r = c.post("/api/forms/publish", json={"template": "PDF없음"})
    assert r.status_code == 200 and r.json()["form"]["has_pdf"] is False
    fid = r.json()["form"]["id"]
    r = c.get(f"/api/forms/{fid}/pdf")
    assert r.status_code == 502 and "양식 PDF" in r.json()["error"]
    assert c.get(f"/api/forms/{fid}/excel").status_code == 200        # 기록이 없어도 머리글만 있는 엑셀


def test_cloud_errors_are_readable(cloud, monkeypatch):
    c = TestClient(app_main.app)
    _Cloud.publish_key = "secret"
    r = c.post("/api/forms/publish", json={"template": "시험양식"})
    assert r.status_code == 400 and "키" in r.json()["error"]
    monkeypatch.setenv("AUTODATA_FORMS_PUBLISH_KEY", "secret")
    assert c.post("/api/forms/publish", json={"template": "시험양식"}).status_code == 200
    monkeypatch.setenv("AUTODATA_FORMS_ORIGIN", "http://127.0.0.1:1")    # 아무도 없는 포트
    r = c.post("/api/forms/publish", json={"template": "시험양식"})
    assert r.status_code == 502 and "연결할 수 없습니다" in r.json()["error"]


# ---------------------------------------------------------------- 고쳐 보내기 · 삭제 요청 · 보낸 사람 · 닫은 뒤 도착 · 동시 쓰기

def _publish(c, gps=False):
    r = c.post("/api/forms/publish", json={"template": "시험양식", "title": "고침 시험", "gps": gps})
    assert r.status_code == 200, r.text
    form = r.json()["form"]
    return form["id"], form["write_key"]


def _entry(i, **kw):
    """휴대전화가 보내는 기록 하나(i 가 클수록 나중에 쓴 것)."""
    e = {"id": f"entry{i:010d}", "client_id": "phoneA", "created": _iso(_now() - timedelta(minutes=60 - i)),
         "values": {"조사지역": f"지역{i}", "개체수": i, "야간조사": False, "관찰표": []}, "photos": {}, "meta": {}}
    e.update(kw)
    return e


def _fix(i, old, **kw):
    """old(기록 id) 를 고쳐 보내는 기록."""
    meta = {"replaces": old, **kw.pop("meta", {})}
    return _entry(i, meta=meta, **kw)


def _data_url(raw: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(raw).decode()


def _excel(c, fid):
    from openpyxl import load_workbook
    r = c.get(f"/api/forms/{fid}/excel")
    assert r.status_code == 200, r.text
    ws = load_workbook(io.BytesIO(r.content)).worksheets[0]
    headers = [ws.cell(row=1, column=i).value for i in range(1, ws.max_column + 1)]
    rows = [dict(zip(headers, [ws.cell(row=r_, column=i).value for i in range(1, ws.max_column + 1)]))
            for r_ in range(2, ws.max_row + 1)]
    return headers, rows, ws


def _rec(i, **kw):
    """current_records 단위 시험용 — 받아 둔 기록 한 건."""
    return {"seq": i, "id": f"entry{i:010d}", "values": {}, "photos": {}, "meta": kw.pop("meta", {}), **kw}


def test_current_records_guards_phone_values_devices_and_double_corrections():
    # 휴대전화가 보낸 meta 형식이 틀려도 멈추지 않는다 — 쓰는 키만 형식을 맞춘다
    bad = [_rec(1, meta={"drop_photos": 1, "gps": "37,127", "sender": 5, "deleted": "yes"}),
           _rec(2, meta={"gps": {"lat": "x", "lon": 127}}), _rec(3, meta=["x"]),
           _rec(4, meta={"gps": {"lat": "37.5", "lon": 127.1, "acc": "nan"}, "drop_photos": {"a": 1}})]
    cur, s = forms.current_records(bad)
    assert s["count"] == 4 and [r["meta"].get("gps") for r in cur] == [None, None, None, {"lat": 37.5, "lon": 127.1}]
    assert "sender" not in cur[0]["meta"] and "deleted" not in cur[0]["meta"]
    # 다른 기기 — 기기 표시가 다르거나 비어 있으면 남의 기록을 고치거나 지울 수 없다
    a = _rec(5); a["client_id"] = "phoneA"
    other = _rec(6, meta={"replaces": a["id"], "deleted": True}); other["client_id"] = "phoneB"
    blank = _rec(7, meta={"replaces": a["id"], "deleted": True}); blank["client_id"] = ""
    mine = _rec(8, meta={"replaces": a["id"]}); mine["client_id"] = "phoneA"
    assert [r["id"] for r in forms.current_records([a, other, blank])[0]] == [a["id"]]
    assert [r["id"] for r in forms.current_records([a, other, blank, mine])[0]] == [mine["id"]]
    # 같은 기록을 두 번 고치면 나중에 받은 것만 남는다
    x = _rec(9)
    f1, f2 = _rec(10, meta={"replaces": x["id"]}), _rec(11, meta={"replaces": x["id"]})
    cur2, s2 = forms.current_records([x, f1, f2])
    assert [r["id"] for r in cur2] == [f2["id"]] and s2["count"] == 1


def test_excel_keeps_equals_text_as_text(tmp_path):
    from openpyxl import load_workbook
    from core.template.writer import write_bundle_excel, write_template_excel
    out = tmp_path / "a.xlsx"
    write_template_excel([{"_파일명": "a", "메모": "=1+1"}], ["메모"], str(out))
    assert [(c.value, c.data_type) for c in load_workbook(out).active[2]][1] == ("=1+1", "s")
    out2 = tmp_path / "b.xlsx"
    write_bundle_excel([{"label": "시트", "fields": ["메모"], "rows": [{"_파일명": "b", "메모": "=SUM(A1)"}]}], str(out2))
    assert load_workbook(out2).worksheets[0].cell(row=2, column=2).data_type == "s"


def test_current_records_rules():
    a, b, c_, d = (_rec(i) for i in (1, 2, 3, 4))
    b["meta"] = {"replaces": a["id"]}
    c_["meta"] = {"replaces": b["id"]}
    cur, s = forms.current_records([a, b, c_, d])
    assert [r["id"] for r in cur] == [c_["id"], d["id"]]                     # A→B→C 는 C 만
    assert [r["corrected"] for r in cur] == [True, False]
    assert s == {"received": 4, "count": 2, "deleted": 0, "corrected": 1, "late": 0}
    # 받은 순서와 상관없다 — 고친 기록이 원본보다 먼저 와도(오프라인 재전송) 같은 결과
    cur2, _ = forms.current_records([d, c_, b, a])
    assert sorted(r["id"] for r in cur2) == sorted(r["id"] for r in cur)
    # 삭제 요청 — 대상과 요청 자신이 빠지고, 요청이 대상보다 먼저 와도 같다
    dele = _rec(5, meta={"replaces": d["id"], "deleted": True})
    for order in ([a, b, c_, d, dele], [dele, d, c_, b, a]):
        cur3, s3 = forms.current_records(order)
        assert [r["id"] for r in cur3] == [c_["id"]] and s3["deleted"] == 1 and s3["received"] == 5
    # 이미 다른 기록으로 고쳐진 기록에 대한 삭제 요청은 새 값을 지우지 않는다
    old_del = _rec(6, meta={"replaces": a["id"], "deleted": True})
    assert [r["id"] for r in forms.current_records([a, b, c_, d, old_del])[0]] == [c_["id"], d["id"]]
    # 없는 기록을 고쳤다고 해도 기록은 남고 '고침' 표시, 자기 자신·순환·형식이 틀린 id 는 무시
    lone = _rec(7, meta={"replaces": "entry9999999999"})
    selfref = _rec(8, meta={"replaces": "entry0000000008"})
    loop1, loop2 = _rec(9, meta={"replaces": "entry0000000010"}), _rec(10, meta={"replaces": "entry0000000009"})
    odd = _rec(11, meta={"replaces": 123})
    cur4, _ = forms.current_records([lone, selfref, loop1, loop2, odd])
    assert [r["id"] for r in cur4] == [r["id"] for r in (lone, selfref, loop1, loop2, odd)]
    assert [r["corrected"] for r in cur4] == [True, False, False, False, False]
    # 예전 entries.json(meta 키 자체가 없음)도 그대로
    old = [{"seq": 1, "id": "entry0000000001", "values": {"a": 1}}, {"seq": 2, "id": "entry0000000002"}]
    cur5, s5 = forms.current_records(old)
    assert [r["id"] for r in cur5] == ["entry0000000001", "entry0000000002"] and s5["count"] == 2
    assert [r for r in cur5 if r["corrected"]] == []


def test_correction_chain_in_sync_excel_and_counts(cloud):
    c = TestClient(app_main.app)
    origin, reg = cloud["origin"], cloud["registry"]
    fid, wk = _publish(c)
    a = _entry(1)
    b = _fix(2, a["id"], values={**a["values"], "조사지역": "고침1"}, meta={"sender": "홍길동"})
    c3 = _fix(3, b["id"], values={**a["values"], "조사지역": "고침2", "개체수": 33}, meta={"sender": "홍길동"})
    d = _entry(4)
    for e in (a, b, c3, d):
        assert _phone_submit(origin, fid, wk, e)[0] == 201
    r = c.post(f"/api/forms/{fid}/sync").json()
    assert (r["new"], r["corrections"], r["deletions"], r["total"], r["received"]) == (4, 2, 0, 2, 4)
    assert r["form"]["count"] == 2 and r["form"]["received"] == 4 and r["form"]["corrected"] == 1

    d_ = c.get(f"/api/forms/{fid}/entries").json()                     # 실시간 표 = 현재 기록만
    assert [e["id"] for e in d_["entries"]] == [c3["id"], d["id"]]
    assert [e["corrected"] for e in d_["entries"]] == [True, False]
    assert d_["entries"][0]["values"]["조사지역"] == "고침2"
    assert d_["summary"] == {"received": 4, "count": 2, "deleted": 0, "corrected": 1, "late": 0}
    assert c.get("/api/forms").json()["forms"][0]["count"] == 2
    assert [e["id"] for e in reg.load_entries(fid)] == [a["id"], b["id"], c3["id"], d["id"]]   # 이력은 전부 남음

    headers, rows, _ = _excel(c, fid)                                  # 엑셀 = 현재 기록만
    assert [x["기록"] for x in rows] == ["기록 3", "기록 4"]
    assert rows[0]["조사지역"] == "고침2" and rows[0]["개체수"] == 33 and rows[0]["보낸 사람"] == "홍길동"
    import fitz                                                        # 현장조사표 PDF 도 두 벌
    pdf = fitz.open(stream=c.get(f"/api/forms/{fid}/pdf").content, filetype="pdf")
    assert pdf.page_count == 2 and "고침2" in pdf[0].get_text() and "지역4" in pdf[1].get_text()
    assert "지역1" not in "".join(p.get_text() for p in pdf)

    again = c.post(f"/api/forms/{fid}/sync").json()                    # 다시 가져와도 그대로
    assert again["new"] == 0 and again["total"] == 2


def test_deletion_request_hides_target_and_itself(cloud):
    c = TestClient(app_main.app)
    origin, reg = cloud["origin"], cloud["registry"]
    fid, wk = _publish(c)
    a, b, c3 = _entry(1), _entry(2), _entry(3)
    gone = _entry(4, values={}, meta={"replaces": a["id"], "deleted": True, "sender": "홍길동"})
    for e in (a, b, c3, gone):
        assert _phone_submit(origin, fid, wk, e)[0] == 201
    r = c.post(f"/api/forms/{fid}/sync").json()
    assert (r["new"], r["deletions"], r["corrections"], r["total"], r["received"]) == (3, 1, 0, 2, 4)
    assert r["form"]["count"] == 2 and r["form"]["deleted"] == 1
    d = c.get(f"/api/forms/{fid}/entries").json()
    assert [e["id"] for e in d["entries"]] == [b["id"], c3["id"]] and d["summary"]["deleted"] == 1
    assert len(reg.load_entries(fid)) == 4                                # 삭제 요청도, 대상도 이력에 남음
    _, rows, _ = _excel(c, fid)
    assert [x["기록"] for x in rows] == ["기록 2", "기록 3"]
    import fitz
    assert fitz.open(stream=c.get(f"/api/forms/{fid}/pdf").content, filetype="pdf").page_count == 2
    miss = c.get(f"/api/forms/{fid}/pdf", params={"entry": a["id"]})     # 지워진 기록 하나만 달라고 하면 이유를 알려 줌
    assert miss.status_code == 502 and "현재 기록이 아닙니다" in miss.json()["error"]
    assert fitz.open(stream=c.get(f"/api/forms/{fid}/pdf", params={"entry": b["id"]}).content,
                     filetype="pdf").page_count == 1
    # 나중에 남은 기록도 삭제 요청 → 아무것도 안 남음
    for i, t in ((5, b), (6, c3)):
        assert _phone_submit(origin, fid, wk, _entry(i, values={}, meta={"replaces": t["id"], "deleted": True}))[0] == 201
    assert c.post(f"/api/forms/{fid}/sync").json()["total"] == 0
    assert c.get(f"/api/forms/{fid}/entries").json()["entries"] == []
    assert _excel(c, fid)[1] == []
    assert "아직 받은 기록이 없습니다" in c.get(f"/api/forms/{fid}/pdf").json()["error"]


def test_photo_falls_back_along_replace_chain(cloud):
    c = TestClient(app_main.app)
    origin, reg = cloud["origin"], cloud["registry"]
    fid, wk = _publish(c)
    jpg1, jpg2 = _jpeg((200, 40, 40)), _jpeg((40, 200, 40))
    a = _entry(1, photos={"현장사진": _data_url(jpg1)})
    b = _fix(2, a["id"])                                               # 사진을 다시 안 보냄 → A 의 사진
    c3 = _fix(3, b["id"], photos={"현장사진": _data_url(jpg2)})        # 새 사진
    d = _fix(4, c3["id"])                                              # 안 보냄 → 가장 가까운 앞선 사진 = C 의 것
    e = _fix(5, d["id"], photos={})
    for x in (a, b, c3, d, e):
        assert _phone_submit(origin, fid, wk, x)[0] == 201
    assert c.post(f"/api/forms/{fid}/sync").json()["total"] == 1
    ent = c.get(f"/api/forms/{fid}/entries").json()["entries"]
    assert len(ent) == 1 and ent[0]["id"] == e["id"]
    url = ent[0]["photos"]["현장사진"]
    assert url == f"/api/forms/{fid}/photo/{c3['id']}/현장사진"
    assert c.get(url).content == jpg2
    _, rows, ws = _excel(c, fid)
    assert len(ws._images) == 1 and rows[0]["현장사진"] is None
    import fitz
    pdf = fitz.open(stream=c.get(f"/api/forms/{fid}/pdf").content, filetype="pdf")
    assert pdf.page_count == 1 and len(pdf[0].get_images()) >= 1
    # 고친 기록이 사진을 새로 보내지 않고 원본에만 있을 때는 원본까지 거슬러 올라간다
    cur, _ = forms.current_records(reg.load_entries(fid)[:2])
    assert len(cur) == 1 and cur[0]["id"] == b["id"] and cur[0]["photo_src"] == {"현장사진": a["id"]}
    assert cur[0]["photos"]["현장사진"] == reg.load_entries(fid)[0]["photos"]["현장사진"]


def test_sender_in_excel_live_table_and_pdf_footer(cloud):
    c = TestClient(app_main.app)
    origin = cloud["origin"]
    fid, wk = _publish(c, gps=True)
    long_name = "가" * 60
    a = _entry(1, meta={"sender": "홍길동", "gps": {"lat": 37.4, "lon": 126.7, "acc": 8}})
    b = _entry(2)                                                      # 보낸 사람 없음(예전 휴대전화)
    c3 = _entry(3, meta={"sender": long_name})
    for e in (a, b, c3):
        assert _phone_submit(origin, fid, wk, e)[0] == 201
    c.post(f"/api/forms/{fid}/sync")
    headers, rows, _ = _excel(c, fid)
    assert headers[:4] == ["기록", "기록일시", "위도", "경도"] and headers[-1] == "보낸 사람"
    assert [x["보낸 사람"] for x in rows] == ["홍길동", None, "가" * 40]
    ent = c.get(f"/api/forms/{fid}/entries").json()["entries"]
    assert [e["meta"].get("sender") for e in ent] == ["홍길동", None, "가" * 40]       # 실시간 표도 40자로 자름(화면은 최근순으로 뒤집어 보인다)
    import fitz
    pdf = fitz.open(stream=c.get(f"/api/forms/{fid}/pdf").content, filetype="pdf")
    t0, t1 = pdf[0].get_text(), pdf[1].get_text()
    assert "보낸 사람 홍길동" in t0 and "37.4" in t0                  # 보낸 사람 뒤에 위치
    assert "보낸 사람" not in t1


def test_closed_form_takes_records_written_before_closing(cloud):
    c = TestClient(app_main.app)
    origin, reg = cloud["origin"], cloud["registry"]
    fid, wk = _publish(c)
    assert _phone_submit(origin, fid, wk, _entry(1))[0] == 201
    assert c.post(f"/api/forms/{fid}/sync").json()["late"] == 0
    time.sleep(0.01)                                                   # 받은 시각·닫은 시각이 같은 밀리초가 되지 않게
    closed = c.post(f"/api/forms/{fid}/close").json()["form"]
    assert closed["closed"] is True and closed["closed_at"]
    at = _Cloud.forms[fid]["closed_at"]
    old = _entry(2, created=_iso(_now() - timedelta(hours=2)))         # 닫기 전에 써 두고 신호가 없어 못 보낸 기록
    new = _entry(3, created=_iso(_now() + timedelta(hours=2)))         # 닫은 뒤에 쓴 기록
    assert _phone_submit(origin, fid, wk, old)[0] == 201
    assert _phone_submit(origin, fid, wk, new)[0] == 409
    _Cloud.forms[fid]["closed_at"] = _iso(_now() - timedelta(days=8))  # 닫은 지 7일이 지나면 그런 기록도 거절
    assert _phone_submit(origin, fid, wk, _entry(4, created=_iso(_now() - timedelta(days=9))))[0] == 409
    _Cloud.forms[fid]["closed_at"] = at

    r = c.post(f"/api/forms/{fid}/sync").json()
    assert r["new"] == 1 and r["late"] == 1 and r["closed"] is True
    d = c.get(f"/api/forms/{fid}/entries").json()
    assert [e.get("late") for e in d["entries"]] == [None, True]       # 처음 기록, 닫은 뒤에 늦게 도착한 기록
    assert d["summary"]["late"] == 1 and d["form"]["late"] == 1 and d["form"]["closed_at"] == at   # 웹이 준 닫은 시각
    assert c.get("/api/forms").json()["forms"][0]["late"] == 1

    # 다시 열기 전에 닫혀 있는 동안 늦게 온 기록을 먼저 받아 '닫은 뒤 도착' 표시를 남긴다
    assert c.post(f"/api/forms/{fid}/close").json()["form"]["closed_at"] == at       # 또 닫아도 닫은 시각은 그대로
    assert _phone_submit(origin, fid, wk, _entry(5, created=_iso(_now() - timedelta(hours=1))))[0] == 201
    reopened = c.post(f"/api/forms/{fid}/open").json()["form"]
    assert reopened["closed"] is False and reopened["closed_at"] == ""
    ents = {e["id"]: e for e in reg.load_entries(fid)}
    assert ents["entry0000000005"].get("late") is True
    assert _phone_submit(origin, fid, wk, _entry(6))[0] == 201          # 열린 뒤에 온 기록은 늦게 온 것이 아님
    assert c.post(f"/api/forms/{fid}/sync").json()["late"] == 0


def test_late_records_detected_with_local_clock_when_web_hides_closed_at(cloud):
    _Cloud.expose_closed_at = False                                    # 닫은 시각을 안 알려 주는 예전 웹
    c = TestClient(app_main.app)
    origin = cloud["origin"]
    fid, wk = _publish(c)
    assert _phone_submit(origin, fid, wk, _entry(1))[0] == 201
    time.sleep(0.01)                                                   # 받은 시각·닫은 시각이 같은 밀리초가 되지 않게
    assert c.post(f"/api/forms/{fid}/close").json()["form"]["closed_at"]        # 이 PC 시계로 기록
    time.sleep(0.01)
    assert _phone_submit(origin, fid, wk, _entry(2, created=_iso(_now() - timedelta(hours=3))))[0] == 201
    r = c.post(f"/api/forms/{fid}/sync").json()
    assert r["new"] == 2 and r["late"] == 1


def test_overlapping_syncs_do_not_fail_or_duplicate(cloud):
    c = TestClient(app_main.app)
    origin, reg = cloud["origin"], cloud["registry"]
    fid, wk = _publish(c)
    jpg = _jpeg()
    for i in range(1, 7):
        assert _phone_submit(origin, fid, wk, _entry(i, photos={"현장사진": _data_url(jpg)}))[0] == 201
    _Cloud.delay = 0.15                      # 가져오기가 서로 겹치도록 서버를 느리게
    gate = threading.Barrier(4)
    results, errors = [], []

    def run():
        try:
            gate.wait(timeout=10)
            results.append(forms.sync(reg, forms.CloudClient(origin), fid))
        except Exception as ex:  # noqa: BLE001
            errors.append(repr(ex))
    ts = [threading.Thread(target=run) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=60)
    assert not errors, errors
    assert sorted(r["new"] for r in results) == [0, 0, 0, 6]           # 한 번만 받고 나머지는 이미 받은 것
    ents = reg.load_entries(fid)
    assert len(ents) == 6 and len({e["id"] for e in ents}) == 6
    assert all(e["photos"]["현장사진"] for e in ents)
    assert len(list((reg.root / fid / "photos").iterdir())) == 6
    assert reg.get(fid)["count"] == 6 and reg.get(fid)["last_seq"] == 6
    assert not list(reg.root.rglob("*.tmp")) and not list(reg.path.parent.glob("*.tmp"))
    # 가져오는 중에 삭제가 와도 차례로 처리돼 지운 폴더가 되살아나지 않는다
    assert _phone_submit(origin, fid, wk, _entry(7, photos={"현장사진": _data_url(jpg)}))[0] == 201
    _Cloud.delay = 0.3
    t = threading.Thread(target=lambda: results.append(forms.sync(reg, forms.CloudClient(origin), fid)))
    t.start()
    time.sleep(0.1)
    forms.delete(reg, forms.CloudClient(origin), fid)
    t.join(timeout=30)
    assert not (reg.root / fid).exists() and reg.get(fid) is None


def test_page_html_is_never_cached():
    """화면 주소가 주는 html 도 캐시 금지 — 다시 빌드한 뒤 브라우저가 옛 html(새 단추 없음)에 새 js 를 붙여 멈추지 않게."""
    c = TestClient(app_main.app)
    for p in ("/entry", "/pdf-designer", "/extract", "/static/entry.js"):
        r = c.get(p)
        assert r.status_code == 200 and r.headers.get("cache-control") == "no-store", p
    assert "목록에서 고르기" in c.get("/static/entry.js").text and 'id="rvGroupBtn"' in c.get("/entry").text


def test_photo_gps_follows_photo_into_records_excel_and_pdf(cloud):
    """사진의 촬영 위치(EXIF GPS → meta.photo_gps) — 기록 표·엑셀 열·조사표 PDF 사진 아래 글. 고쳐 보낸 기록이 사진을
    다시 보내지 않으면 사진과 함께 앞선 기록의 위치를 쓴다. 형식이 틀린 위치는 빼고 멈추지 않는다."""
    c = TestClient(app_main.app)
    origin, reg = cloud["origin"], cloud["registry"]
    form = c.post("/api/forms/publish", json={"template": "시험양식", "title": "사진 위치"}).json()["form"]
    fid, wk = form["id"], form["write_key"]
    jpg = _jpeg()
    g = {"lat": 37.123456, "lon": 127.654321, "alt": 35.2, "t": "2026-10-21 09:30"}
    e1 = _entry(1, photos={"현장사진": _data_url(jpg)}, meta={"photo_gps": {"현장사진": g}})
    e2 = _fix(2, e1["id"], values={"조사지역": "고친 지역", "개체수": 5, "야간조사": False, "관찰표": []})   # 사진은 다시 안 보냄
    e3 = _entry(3, photos={"현장사진": _data_url(jpg)}, meta={"photo_gps": {"현장사진": {"lat": "x", "lon": 999}}})
    for e in (e1, e2, e3):
        assert _phone_submit(origin, fid, wk, e)[0] == 201
    assert c.post(f"/api/forms/{fid}/sync").status_code == 200
    cur, _ = forms.current_records(reg.load_entries(fid))
    by = {e["id"]: e for e in cur}
    assert set(by) == {e2["id"], e3["id"]}
    assert by[e2["id"]]["photo_src"] == {"현장사진": e1["id"]} and by[e2["id"]]["photo_gps"]["현장사진"]["lat"] == 37.123456
    ents = {e["id"]: e for e in c.get(f"/api/forms/{fid}/entries").json()["entries"]}
    assert ents[e2["id"]]["photo_gps"]["현장사진"]["t"] == "2026-10-21 09:30"      # PC 기록 표가 사진 아래에 보인다

    from openpyxl import load_workbook
    ws = load_workbook(io.BytesIO(c.get(f"/api/forms/{fid}/excel").content)).worksheets[0]
    headers = [ws.cell(row=1, column=i).value for i in range(1, ws.max_column + 1)]
    col = {h: i + 1 for i, h in enumerate(headers)}
    assert headers.index("현장사진 위도") > headers.index("보낸 사람")             # 맨 끝 — 예전 열 자리가 밀리지 않게
    rows = {ws.cell(row=r_, column=col["조사지역"]).value: r_ for r_ in range(2, ws.max_row + 1)}
    r2, r3 = rows["고친 지역"], rows["지역3"]
    assert ws.cell(row=r2, column=col["현장사진 위도"]).value == 37.123456
    assert ws.cell(row=r2, column=col["현장사진 경도"]).value == 127.654321
    assert ws.cell(row=r2, column=col["현장사진 촬영시각"]).value == "2026-10-21 09:30"
    assert ws.cell(row=r3, column=col["현장사진 위도"]).value is None             # 틀린 위치는 빈칸

    import fitz
    pdf = fitz.open(stream=c.get(f"/api/forms/{fid}/pdf").content, filetype="pdf")
    texts = [p.get_text() for p in pdf]
    assert any("37.123456, 127.654321" in t and "2026-10-21 09:30" in t for t in texts)
    assert sum(len(p.get_images()) for p in pdf) == 2


def test_review_saved_template_lists_groups_and_option_sets(cloud):
    """저장된 템플릿 → 검토 화면(from_template) → 목록에서 고르기·표 열 목록·칸 묶기 → 양식 정의. 원래 템플릿은 그대로,
    고친 결과는 '… · 디지털 입력' 템플릿으로. 📋 목록은 이 PC 에 저장·삭제."""
    c = TestClient(app_main.app)
    r = c.post("/api/forms/auto/from_template", json={"template": "시험양식"})
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["name"] == "시험양식 · 디지털 입력" and a["pages"] and len(a["boxes"]) == len(BOXES)
    assert c.post("/api/forms/auto/from_template", json={"template": "없음"}).status_code == 404
    bx = {b["field"]: b for b in a["boxes"]}
    bx["조사지역"]["form"] = {"type": "choice", "display": "list", "options": ["갯벌", "습지", "하천"], "other": "직접 입력"}
    bx["관찰표"]["form"] = {"col_opts": {"행동": ["채식", "휴식", "비행"], "없는 열": ["x"]}}
    # 개체수·야간조사 두 칸을 '하나만 고르기'로 묶음(검토 화면 groupSelected 와 같은 모양)
    lead, mem = bx["개체수"], bx["야간조사"]
    marks = [{"label": "많음", "x0": lead["x0"], "y0": lead["y0"], "x1": lead["x1"], "y1": lead["y1"], "cell": True},
             {"label": "적음", "x0": mem["x0"], "y0": mem["y0"], "x1": mem["x1"], "y1": mem["y1"], "cell": True}]
    lead.update(mode="text", x1=mem["x1"], form={"type": "choice", "label": "규모", "options": ["많음", "적음"], "marks": marks, "group_of": []})
    mem["form"] = {"skip": True, "grouped": 2}
    r = c.post("/api/forms/auto/publish", json={"doc_id": a["doc_id"], "name": a["name"], "boxes": a["boxes"], "title": "검토 시험"})
    assert r.status_code == 200, r.text
    assert r.json()["template"] == "시험양식 · 디지털 입력"
    d = r.json()["form"]["definition"]
    by = {f["key"]: f for f in d["fields"]}
    assert by["조사지역"]["type"] == "choice" and by["조사지역"]["display"] == "list" and by["조사지역"]["other"] == "직접 입력"
    assert by["관찰표"]["col_opts"] == {"행동": ["채식", "휴식", "비행"]}           # 없는 열은 뺀다
    assert by["개체수"]["type"] == "choice" and by["개체수"]["label"] == "규모" and by["개체수"]["options"] == ["많음", "적음"]
    assert "야간조사" not in by                                                    # 묶음에 들어간 칸은 따로 없다
    it = d["view"]["items"]["개체수"]
    assert [m["label"] for m in it["marks"]] == ["많음", "적음"]
    assert not app_main._TEMPLATES.get("시험양식")["boxes"][1].get("form")         # 원래 템플릿(일괄 판독용)은 그대로
    # 디지털 입력용 템플릿(origin=auto)을 다시 검토 — 같은 이름에 덮고, 양식 PDF(쪽 그림)도 그대로
    r2 = c.post("/api/forms/auto/from_template", json={"template": "시험양식 · 디지털 입력"}).json()
    assert r2["name"] == "시험양식 · 디지털 입력"
    r2b = {b["field"]: b for b in r2["boxes"]}
    assert r2b["개체수"]["form"]["marks"] and r2b["야간조사"]["form"].get("grouped") is not None   # 묶음이 남아 있다
    r = c.post("/api/forms/auto/publish", json={"doc_id": r2["doc_id"], "name": r2["name"], "boxes": r2["boxes"], "title": "다시 검토"})
    assert r.status_code == 200, r.text
    assert r.json()["template"] == "시험양식 · 디지털 입력" and r.json()["form"]["has_pdf"]
    assert r.json()["form"]["definition"].get("view")                          # 조사표 보며 입력(쪽 그림)도 그대로
    # 📋 목록 저장·불러오기·지우기
    assert c.get("/api/forms/option_sets").json()["sets"] == []
    assert c.post("/api/forms/option_sets", json={"name": "", "options": ["a"]}).status_code == 400
    s = c.post("/api/forms/option_sets", json={"name": " 조사 방법 ", "options": ["도보", "차량", "도보", " "]}).json()["sets"]
    assert s == [{"name": "조사 방법", "options": ["도보", "차량"]}]
    assert c.get("/api/forms/option_sets").json()["sets"] == s
    assert c.post("/api/forms/option_sets", json={"name": "조사 방법", "options": []}).json()["sets"] == []


def test_sync_refetches_photos_that_failed_to_download(cloud):
    """가져오는 중 사진 내려받기가 끊기면 그 칸이 빈 채로 남던 문제 — 다음 가져오기에서 다시 받는다."""
    c = TestClient(app_main.app)
    origin, reg = cloud["origin"], cloud["registry"]
    fid, wk = _publish(c)
    jpg = _jpeg()
    for i in range(1, 4):
        assert _phone_submit(origin, fid, wk, _entry(i, photos={"현장사진": _data_url(jpg)}))[0] == 201
    _Cloud.photo_fail = 2                                              # 첫 두 장이 끊김
    r = forms.sync(reg, forms.CloudClient(origin), fid)
    assert r["new"] == 3 and r["photos_fixed"] == 0                    # 방금 실패한 사진은 바로 다시 묻지 않는다
    assert [bool(e["photos"]["현장사진"]) for e in reg.load_entries(fid)] == [False, False, True]
    r = forms.sync(reg, forms.CloudClient(origin), fid)
    assert r["new"] == 0 and r["photos_fixed"] == 2
    ents = reg.load_entries(fid)
    assert all(e["photos"]["현장사진"] for e in ents)
    assert len(list((reg.root / fid / "photos").iterdir())) == 3
    assert all((reg.root / fid / e["photos"]["현장사진"]).read_bytes() == jpg for e in ents)

    # 신호가 계속 없으면 첫 실패에서 멈춘다(가져오기마다 시간 제한만큼 기다리지 않게)
    for i in (4, 5, 6):
        assert _phone_submit(origin, fid, wk, _entry(i, photos={"현장사진": _data_url(jpg)}))[0] == 201
    _Cloud.photo_fail = 3
    forms.sync(reg, forms.CloudClient(origin), fid)                    # 세 장 모두 실패
    _Cloud.photo_fail, _Cloud.photo_gets = 100, 0
    r = forms.sync(reg, forms.CloudClient(origin), fid)
    assert r["photos_fixed"] == 0 and _Cloud.photo_gets == 1

    # 웹에도 없는 사진(404)은 적어 두고 다시 묻지 않는다 — 나머지는 받는다
    del _Cloud.forms[fid]["photos"][("entry0000000005", "현장사진")]
    _Cloud.photo_fail, _Cloud.photo_gets = 0, 0
    r = forms.sync(reg, forms.CloudClient(origin), fid)
    assert r["photos_fixed"] == 2 and _Cloud.photo_gets == 3
    e5 = next(e for e in reg.load_entries(fid) if e["id"] == "entry0000000005")
    assert e5["photos"]["현장사진"] == "" and e5["photo_gone"] == ["현장사진"]
    _Cloud.photo_gets = 0
    assert forms.sync(reg, forms.CloudClient(origin), fid)["photos_fixed"] == 0 and _Cloud.photo_gets == 0
    assert c.get(f"/api/forms/{fid}/entries").status_code == 200       # 표시·내보내기가 새 칸(photo_gone)에 걸리지 않는다
    assert c.get(f"/api/forms/{fid}/excel").status_code == 200


def test_registry_writes_survive_contention_and_locked_files(tmp_path, monkeypatch):
    reg = forms.FormRegistry(tmp_path / "forms.json", tmp_path / "forms")
    reg.add({"id": "abcdef12", "title": "x"})
    errors = []

    def hammer(n):
        try:
            for i in range(25):
                reg.update("abcdef12", count=n * 100 + i)
                reg.save_entries("abcdef12", [{"id": f"entry{n:03d}{i:05d}"}])
                assert reg.get("abcdef12") and isinstance(reg.load_entries("abcdef12"), list)
        except Exception as ex:  # noqa: BLE001
            errors.append(repr(ex))
    ts = [threading.Thread(target=hammer, args=(n,)) for n in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=60)
    assert not errors, errors
    assert json.loads((tmp_path / "forms.json").read_text(encoding="utf-8"))["forms"][0]["id"] == "abcdef12"
    assert not list(tmp_path.rglob("*.tmp"))

    # 자물쇠 없이 같은 파일에 동시에 써도(임시 파일 이름이 서로 다르므로) 실패하지 않는다
    target = tmp_path / "same.json"
    errors.clear()

    def raw(n):
        try:
            for i in range(25):
                forms._atomic_write(target, json.dumps({"n": n, "i": i}))
        except Exception as ex:  # noqa: BLE001
            errors.append(repr(ex))
    ts = [threading.Thread(target=raw, args=(n,)) for n in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=60)
    assert not errors, errors
    assert "n" in json.loads(target.read_text(encoding="utf-8")) and not list(tmp_path.glob("*.tmp"))

    # 백신·색인이 파일을 잠깐 잡아 PermissionError 가 나도 몇 번 다시 해서 쓴다 — 계속 막히면 알아볼 수 있는 오류
    real, calls = os.replace, {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] <= 3:
            raise PermissionError(13, "다른 프로세스가 사용 중")
        return real(src, dst)
    monkeypatch.setattr(forms, "_RETRY_SLEEPS", (0.01,) * 8)
    monkeypatch.setattr(os, "replace", flaky)
    forms._atomic_write(target, "복구")
    assert target.read_text(encoding="utf-8") == "복구" and calls["n"] == 4 and not list(tmp_path.glob("*.tmp"))

    def locked(src, dst):
        raise PermissionError(13, "다른 프로세스가 사용 중")
    monkeypatch.setattr(os, "replace", locked)
    with pytest.raises(forms.FormsError, match="저장하지 못했습니다"):
        forms._atomic_write(target, "실패")
    monkeypatch.setattr(os, "replace", real)
    assert target.read_text(encoding="utf-8") == "복구" and not list(tmp_path.glob("*.tmp"))   # 원래 내용 그대로
