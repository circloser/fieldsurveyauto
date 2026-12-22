# -*- coding: utf-8 -*-
"""사용 설명서 그림 만들기 — 예제 자료로 도우미를 띄워 화면을 찍고 설명 번호를 그려 넣는다.

    python tools/manual_shots.py [--forms-origin http://127.0.0.1:8787]      → docs/manual_img/*.png

준비
  · Edge 또는 Chrome 이 설치된 Windows, .venv 에 playwright (pip install -r requirements-docs.txt)
  · 휴대전화 입력 페이지 그림과 데이터 입력 관리 그림은 오토다타 웹 서버가 필요하다 — 저장소 루트에서
    `npx wrangler@4 dev --config wrangler.jsonc --port 8787` 를 켜 두면 실서버 없이 만든다(끝나면 만든 양식을 지운다).
실제 data/ 는 건드리지 않는다: 임시 작업 폴더에 예제 템플릿·양식·기록을 만든다. 그림의 번호는 docs/manual.md 의
{{1}}, {{2}} … 설명과 순서가 같아야 한다.
"""
from __future__ import annotations

import argparse
import base64
import http.server
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.net import http_open  # noqa: E402  (http·https 전용)
OUT = ROOT / "docs" / "manual_img"
EXAMPLES = ROOT / "examples"
WORK = Path(tempfile.mkdtemp(prefix="autodata_manual_"))
CALLOUT = (194, 37, 92)
WIDTH = 1180                       # 작업 화면 그림 너비
PRETTY_ORIGIN = "https://autodata.singlena.workers.dev"
TEMPLATE = "야생조류 현장 조사표"
FORM_TITLE = "가온천 봄철 탐조 (예제)"


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def free_port(start: int) -> int:
    for p in range(start, start + 30):
        with socket.socket() as s:
            s.settimeout(0.2)
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    raise SystemExit("빈 포트가 없습니다")


def http_json(method, url, body=None, headers=None, timeout=60):
    data = None
    h = {"User-Agent": "AutoData-manual", **(headers or {})}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        h["content-type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with http_open(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, OSError) as e:          # 아직 안 뜬 서버 등 — 상태 0
        return 0, str(e).encode("utf-8")


# ---------------------------------------------------------------- 도우미(임시 자료로) 띄우기
def start_helper(forms_origin: str) -> int:
    os.environ["AUTODATA_FORMS_ORIGIN"] = forms_origin
    from app import config
    data = WORK / "data"
    for name in ("uploads", "output", "pdf_cache", "report_cache", "template_pdfs"):
        (data / name).mkdir(parents=True, exist_ok=True)
    config.BASE_DIR = WORK                      # ai_config.txt·forms_config.txt 등 실제 설정을 읽지 않게
    config.DATA_DIR = data
    config.UPLOAD_DIR, config.OUTPUT_DIR = data / "uploads", data / "output"
    config.PDF_CACHE_DIR, config.REPORT_CACHE_DIR = data / "pdf_cache", data / "report_cache"
    config.TEMPLATE_PDF_DIR = data / "template_pdfs"
    config.SETTINGS_PATH, config.SCE_CONFIG_PATH = WORK / "ai_settings.enc", WORK / "sce_config.json"
    for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "FIELD_SURVEY_PROXY_URL", "FIELD_SURVEY_APP_TOKEN"):
        os.environ.pop(k, None)
    config.reload_ai_settings()
    import app.main as app_main
    from core import forms
    from core.accumulate import AccumulateStore
    from core.review.store import CorrectionStore
    from core.template.store import TemplateStore
    app_main._TEMPLATES = TemplateStore(data / "templates.json")
    app_main._FORMS = forms.FormRegistry(data / "forms.json", data / "forms")
    app_main._STORE = CorrectionStore(data / "corrections.json")
    app_main._ACCUM = AccumulateStore(data / "output" / "누적DB.json")
    # 예제 템플릿(양식 PDF 포함)
    boxes = json.loads((EXAMPLES / "template_boxes.json").read_text(encoding="utf-8"))
    app_main._TEMPLATES.save(TEMPLATE, boxes)
    shutil.copyfile(EXAMPLES / "야생조류_현장조사표_빈양식.pdf", app_main._tpl_pdf_path(TEMPLATE))
    import uvicorn
    port = free_port(8765)
    server = uvicorn.Server(uvicorn.Config(app_main.app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        time.sleep(0.2)
        st, _ = http_json("GET", f"http://127.0.0.1:{port}/health", timeout=3)
        if st == 200:
            return port
    raise SystemExit("도우미가 뜨지 않았습니다")


def start_web_page() -> str | None:
    """웹 시작 페이지(web/)를 8788 에서 — 도우미가 이 주소의 상태 읽기를 허용한다."""
    handler = partial(http.server.SimpleHTTPRequestHandler, directory=str(ROOT / "web"))
    handler.log_message = lambda *a, **k: None
    try:
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 8788), handler)
    except OSError:
        return None
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return "http://localhost:8788"


# ---------------------------------------------------------------- 그림 저장(번호 표시)
def _font(size: int):
    from PIL import ImageFont
    fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for name in ("malgunbd.ttf", "arialbd.ttf"):
        try:
            return ImageFont.truetype(str(fonts / name), size)
        except OSError:
            continue
    return ImageFont.load_default()


class Shooter:
    def __init__(self, page, width: int = WIDTH):
        self.page = page
        self.width = width
        self.scale = float(page.evaluate("window.devicePixelRatio") or 1)   # 그림 픽셀 = CSS 픽셀 × 배율
        self.font = _font(int(17 * self.scale))
        self.r = int(15 * self.scale)
        OUT.mkdir(parents=True, exist_ok=True)

    def fit(self, cap: int = 3200) -> None:
        """스크롤 없이 문서 전체가 보이게 창 높이를 맞춘다(좌표 = 문서 좌표)."""
        js = """() => Math.ceil(Math.max(0, ...[...document.body.children]
                   .filter(e => e.tagName !== 'SCRIPT' && !e.hidden && getComputedStyle(e).display !== 'none'
                                && getComputedStyle(e).position !== 'fixed')
                   .map(e => e.getBoundingClientRect().bottom + window.scrollY))) + 28"""
        last = -1
        for _ in range(6):        # 창 높이를 바꾸면 늘어나는 칸(flex)이 있어 높이가 안정될 때까지 반복
            h = int(min(max(self.page.evaluate(js), 500), cap))
            if abs(h - last) <= 2:
                break
            self.page.set_viewport_size({"width": self.width, "height": h})
            self.page.wait_for_timeout(250)
            last = h

    def rect(self, selector, pad: int = 4, nth: int = 0):
        loc = self.page.locator(selector)
        if loc.count() <= nth:
            log(f"경고: '{selector}' 를 찾지 못했습니다")
            return None
        b = loc.nth(nth).bounding_box()
        if not b:
            return None
        k = self.scale
        return ((b["x"] - pad) * k, (b["y"] - pad) * k, (b["x"] + b["width"] + pad) * k, (b["y"] + b["height"] + pad) * k)

    @staticmethod
    def union(*rects):
        rects = [r for r in rects if r]
        return (min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects))

    def grab(self):
        from PIL import Image
        return Image.open(io.BytesIO(self.page.screenshot())).convert("RGB")

    def shot(self, name: str, marks=(), crop=None, img=None, start: int = 1, save: bool = True):
        from PIL import ImageDraw
        img = img or self.grab()
        d = ImageDraw.Draw(img)
        W, H = img.size
        for i, m in enumerate(marks, start):
            if m is None:         # 못 찾은 대상 — 번호는 건너뛰지 않는다(설명 번호와 맞추기 위해)
                log(f"경고: {name} 의 {i}번 표시 대상을 찾지 못했습니다 — 그림에 번호가 빠집니다.")
                continue
            l, t, r, b = m
            l, t, r, b = max(l, 3), max(t, 3), min(r, W - 4), min(b, H - 4)
            if r - l < 8 or b - t < 8:
                log(f"경고: {name} 의 {i}번 표시 대상이 화면 밖에 있습니다 — 그림과 설명 번호가 어긋납니다.")
                continue
            rr = self.r
            d.rounded_rectangle((l, t, r, b), radius=6, outline=CALLOUT, width=int(3 * self.scale))
            cx, cy = min(max(l, rr + 2), W - rr - 2), min(max(t, rr + 2), H - rr - 2)
            d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), fill=CALLOUT, outline="white", width=2)
            d.text((cx, cy), str(i), fill="white", font=self.font, anchor="mm")
        if crop:
            img = img.crop((int(max(0, crop[0])), int(max(0, crop[1])), int(min(W, crop[2])), int(min(H, crop[3]))))
        if save:
            img.save(OUT / f"{name}.png", optimize=True)
            log("그림:", f"{name}.png", img.size)
        return img


# ---------------------------------------------------------------- 각 화면
def shot_web_start(s: Shooter, web: str | None, port: int):
    if not web:
        log("웹 시작 페이지(8788)를 열 수 없어 web_start.png 를 건너뜁니다")
        return
    p = s.page
    p.goto(f"{web}/?port={port}")
    try:
        p.wait_for_selector('li[data-key="helper"][data-state="ok"]', timeout=15000)
    except Exception:  # noqa: BLE001
        log("경고: 시작 페이지가 도우미를 찾지 못한 채로 찍습니다")
    p.wait_for_timeout(800)
    s.fit()
    s.shot("web_start", [s.rect(".checks"), s.rect("#open"), s.rect("#install"), s.rect("#manual")])


def shot_start(s: Shooter, base: str):
    p = s.page
    p.goto(base + "/")
    p.wait_for_selector("a.card")
    s.fit()
    marks = [s.rect(".tabs")] + [s.rect("a.card", nth=i) for i in range(6)] + [s.rect("#manualLink")]
    s.shot("start", marks)


def shot_designer(s: Shooter, base: str):
    p = s.page
    p.goto(base + "/pdf-designer")
    p.wait_for_selector("#tplStart:not([hidden])", timeout=15000)
    s.fit()
    s.shot("designer_load", [s.rect("#dropzone"), s.rect("#tplStart")], crop=(0, 0, WIDTH, s.rect("#loadCard", 16)[3]))
    p.select_option("#startTplSel", TEMPLATE)
    p.click("#startTplBtn")
    p.wait_for_selector("#main:not([hidden])", timeout=20000)
    p.wait_for_function("document.querySelectorAll('.pbox').length >= 10", timeout=30000)
    p.wait_for_function("[...document.querySelectorAll('#pageHost img')].every(i => i.complete && i.naturalWidth > 0)", timeout=30000)
    p.wait_for_timeout(600)
    s.fit()
    canvas = s.rect("#pageHost")
    marks = [s.rect(".tools-row"), s.rect("#pageNav"),
             (canvas[0], canvas[1], canvas[2], min(canvas[3], canvas[1] + 620)),
             s.union(s.rect(".box-pane .pane-head"), s.rect("#boxList")), s.rect(".save-row"),
             s.rect(".steps-bottom .step-card", nth=0), s.rect(".next-step")]
    top = s.rect(".grid-pane .pane-head", 24)
    s.shot("designer", marks, crop=(0, top[1], WIDTH, 99999))
    # 여러 박스 선택 → 선택 막대
    boxes = p.locator(".pbox")
    boxes.nth(1).click()
    boxes.nth(4).click(modifiers=["Shift"])
    p.wait_for_selector("#selBar:not([hidden])", timeout=5000)
    p.wait_for_timeout(300)
    s.fit()
    pane = s.rect(".box-pane", 8)
    crop = (pane[0], pane[1], pane[2], min(pane[3], pane[1] + 560))
    s.shot("designer_selbar", [s.rect("#selBar"), s.rect("#boxList li.sel", nth=0)], crop=crop)


def _entries():
    return json.loads((EXAMPLES / "entries.json").read_text(encoding="utf-8"))


def _photo_data_url() -> str:
    return "data:image/jpeg;base64," + base64.b64encode((EXAMPLES / "현장사진_예제.jpg").read_bytes()).decode("ascii")


def phone_submit(share_url: str, entry: dict, photo: bool):
    origin, rest = share_url.split("/f/")
    fid, key = rest.split("?k=")
    body = {"id": entry["id"], "client_id": entry["client_id"], "created": entry["created"], "values": entry["values"],
            "photos": {"현장사진": _photo_data_url()} if photo else {}, "meta": entry.get("meta") or {}}
    st, payload = http_json("POST", f"{origin}/api/forms/{fid}/entries?k={key}", body)
    if st not in (200, 201):
        raise SystemExit(f"기록 보내기 실패 {st} {payload[:200]!r}")


def shot_entry_auto(s: Shooter, base: str) -> None:
    """조사표를 올린 뒤의 검토 화면(자동으로 찾은 입력 칸 · 유형 · 필수 · 선택지) — 만들지는 않고 취소한다."""
    p = s.page
    p.goto(base + "/entry")
    p.set_input_files("#autoFile", str(EXAMPLES / "야생조류_현장조사표_빈양식.pdf"))
    try:
        p.wait_for_selector("#autoReview:not([hidden])", timeout=60000)
    except Exception:  # noqa: BLE001
        log("경고: 조사표를 분석하지 못해 검토 화면 그림을 건너뜁니다 —", p.locator("#autoMsg").inner_text())
        return
    p.wait_for_function("[...document.querySelectorAll('#rvPages img')].every(i => i.complete && i.naturalWidth > 0)")
    s.fit()
    card = s.rect(".steps-bottom .step-card", 16, nth=0)
    s.shot("entry_auto", [s.rect("#rvPages"), s.rect("#rvTable"), s.rect("#autoPublishBtn")],
           crop=(card[0], card[1], card[2], card[3]))
    p.click("#autoCancelBtn")


def shot_entry(s: Shooter, base: str) -> dict | None:
    p = s.page
    p.goto(base + "/entry")
    p.wait_for_selector("#tplSel option", state="attached")
    p.evaluate("document.getElementById('tplAlt').open = true")      # '저장된 템플릿으로 만들기' 펼치기
    s.fit()
    card = s.rect(".steps-bottom .step-card", 16, nth=0)
    s.shot("entry_publish", [s.rect("#tplSel"), s.rect("#titleInput"), s.rect("#gpsChk", 6), s.rect("#publishBtn")],
           crop=(card[0], card[1], card[2], card[3]))
    p.select_option("#tplSel", TEMPLATE)
    p.fill("#titleInput", FORM_TITLE)
    p.check("#gpsChk")
    p.click("#publishBtn")
    try:
        p.wait_for_selector("#formDetail:not([hidden])", timeout=40000)
    except Exception:  # noqa: BLE001
        msg = p.locator("#publishMsg").inner_text()
        log("경고: 양식을 만들지 못해 데이터 입력 관리 그림을 건너뜁니다 —", msg)
        return None
    form = p.evaluate("FORMS[0]")
    share = form["share_url"]
    # 현장(휴대전화)에서 보낸 기록 — 예제 3건 중 2건은 여기서 미리 보내고, 1건은 휴대전화 화면에서 보낸다
    ents = _entries()
    phone_submit(share, ents[0], photo=True)
    phone_submit(share, ents[1], photo=False)
    return {"form": form, "share": share, "third": ents[2]}


def _phone_values(p, fid: str, values: dict) -> None:
    """휴대전화 화면에 값을 넣는다 — '쓰던 기록'(기기에 임시 저장)으로 넣고 다시 열면 화면이 그 값을 칸에 그린다."""
    # 화면을 떠날 때(새로 고침) 입력 페이지가 지금 상태를 임시 저장하므로, 그 뒤에 넣은 값으로 다시 덮어 둔다
    p.evaluate("""([k, v]) => { const s = JSON.stringify({v, ot: {}, t: Date.now()}); localStorage.setItem(k, s);
                                const put = () => localStorage.setItem(k, s);
                                window.addEventListener('pagehide', put); document.addEventListener('visibilitychange', put); }""", ["autodata_d_" + fid, values])
    p.reload()
    p.wait_for_selector("#vapp:not([hidden])")
    p.wait_for_function("[...document.querySelectorAll('.vpage img')].every(i => i.complete && i.naturalWidth > 0)")
    p.wait_for_timeout(400)


def shot_phone(pw, share: str, entry: dict):
    """휴대전화 '조사표 보며 입력' 화면 — 종이 양식 축소판 + 아래 입력 창(‹ 이전 · 다음 ›)."""
    ctx = pw.chromium.launch(channel=CHANNEL, headless=True).new_context(
        viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True, locale="ko-KR",
        bypass_csp=True)   # 입력 페이지의 CSP 가 Playwright 의 평가 스크립트를 막지 않게
    p = ctx.new_page()
    p.on("dialog", lambda d: d.accept())   # 보낸 사람 이름(비워 둠) · '위치 없이 보낼까요?' → 예
    p.goto(share)
    p.wait_for_selector("#vapp:not([hidden])")
    fid = share.split("/f/")[1].split("?")[0]
    # 먼저 한 건을 보내(보낸 기록에 남게) — 실제로 웹에 저장된다
    _phone_values(p, fid, entry["values"])
    p.click("#vSend")
    p.wait_for_function("document.getElementById('vToast').textContent.includes('보냈습니다')", timeout=20000)
    # 다음 기록을 종이에서 옮겨 적는 중 — 표 2줄째 개체수 칸을 눌러 쓰는 화면
    _phone_values(p, fid, {"조사지역": "가온천 하류 습지", "조사일자": "2026-04-15", "조사자": "홍길동", "날씨": "맑음",
                           "시작시각": "09:10", "도보": True,
                           "관찰기록": [{"종명": "중대백로", "개체수": "4", "행동": "채식"}, {"종명": "왜가리"}]})
    b = p.locator('.vb[data-k="관찰기록"][data-row="1"][data-col="1"]').bounding_box()
    p.touchscreen.tap(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2)
    p.wait_for_timeout(500)
    p.locator("#vNum").fill("2")
    p.evaluate("document.getElementById('vToast').hidden = true; const h = document.getElementById('vHelp'); if (h) h.hidden = true;")
    p.wait_for_timeout(300)
    s = Shooter(p)
    marks = [s.rect("#vView", -6), s.rect(".vb.vcell.cur", 3), s.rect(".vmid", 2), s.rect("#vPrev", 2), s.rect(".vzoom", 3),
             s.union(s.rect("#vProg", 2), s.rect("#vListBtn", 2)), s.rect(".vbar", -2)]
    s.shot("phone", marks)
    ctx.close()


def shot_desk(pw, share: str, entry: dict):
    """컴퓨터(큰 화면) '조사표에 바로 쓰기' — 조사표 그림의 칸에 바로 입력."""
    ctx = pw.chromium.launch(channel=CHANNEL, headless=True).new_context(
        viewport={"width": WIDTH, "height": 860}, device_scale_factor=1, locale="ko-KR", bypass_csp=True)
    p = ctx.new_page()
    p.on("dialog", lambda d: d.accept())
    p.goto(share)
    p.wait_for_selector("body.dmode #vapp:not([hidden])")
    fid = share.split("/f/")[1].split("?")[0]
    _phone_values(p, fid, {"조사지역": "가온천 하류 습지", "조사일자": "2026-04-15", "조사자": "홍길동", "날씨": "맑음",
                           "시작시각": "09:10", "도보": True,
                           "관찰기록": [{"종명": "중대백로", "개체수": "4", "행동": "채식"}, {"종명": "왜가리"}]})
    p.wait_for_function("[...document.querySelectorAll('.dpage img')].every(i => i.complete && i.naturalWidth > 0)")
    cell = p.locator(".dcellbox .dc").nth(5)          # 관찰 기록 2줄 · 개체수
    cell.click()
    p.keyboard.type("2")
    p.evaluate("document.getElementById('vToast').hidden = true")
    p.wait_for_timeout(300)
    s = Shooter(p)
    marks = [s.rect("#dView", -6), s.rect(".dcellbox:has(.dc:focus)", 3), s.rect("#dInfo", -2), s.rect("#dZoom", 3),
             s.union(s.rect("#vHistBtn", 2), s.rect("#vModeBtn", 2), s.rect("#vListBtn", 2)), s.rect(".vbar", -2)]
    s.shot("desk", marks)
    ctx.close()


def shot_entry_live(s: Shooter, base: str, form: dict):
    p = s.page
    p.goto(base + "/entry")
    p.wait_for_selector("#formList .tpl-load")
    p.click("#formList .tpl-load")
    p.wait_for_selector("#formDetail:not([hidden])")
    p.wait_for_function("document.getElementById('countPill').textContent.startsWith('3')", timeout=30000)
    p.wait_for_function("[...document.querySelectorAll('.thumb')].every(i => i.complete)", timeout=15000)
    # 그림에는 실서버 주소로(로컬 시험 서버 주소 대신) — QR 도 그 주소로 다시 만든다
    pretty = f"{PRETTY_ORIGIN}/f/{form['id']}?k={form['write_key']}"
    from core.forms import qr_svg
    qr = "data:image/svg+xml;base64," + base64.b64encode(qr_svg(pretty).encode("utf-8")).decode("ascii")
    p.evaluate("""([u, q]) => { document.getElementById('shareLink').value = u; document.getElementById('openLink').href = u;
                                document.getElementById('qrImg').src = q; }""", [pretty, qr])
    p.wait_for_timeout(500)
    s.fit()
    p.evaluate("() => { const el = document.querySelector('.entry-scroll'); el.scrollLeft = el.scrollWidth; }")
    p.wait_for_timeout(200)
    card2 = s.rect(".steps-bottom .step-card", 16, nth=1)
    s.shot("entry_share", [s.rect("#formList"), s.rect("#qrImg"), s.rect(".share-link-row"), s.rect(".share-actions")],
           crop=(0, card2[1], WIDTH, card2[3]))
    live = s.union(s.rect("#entriesCard", 16), s.rect("#exportCard", 16))
    s.shot("entry_live", [s.rect(".sync-row"), s.rect("#entryTable"), s.rect(".thumb", 3, nth=0), s.rect(".export-row")],
           crop=(0, live[1], WIDTH, live[3]))


def shot_project(pw, s: Shooter, base: str, form: dict, origin: str):
    """조사 프로젝트 — 도우미의 프로젝트 카드(관리자)와 휴대전화 포털(조사자). 예제 이름·가상 기록만."""
    st, raw = http_json("POST", f"{base}/api/projects", {"title": "가온천 생태 모니터링 (예제)", "name": "박담당", "password": "manual-pass-1"})
    if st != 200:
        log("경고: 프로젝트를 만들지 못해 프로젝트 그림을 건너뜁니다 —", raw[:200])
        return None
    pid = json.loads(raw)["id"]
    http_json("POST", f"{base}/api/projects/{pid}/forms", {"form_id": form["id"]})
    st, me = http_json("GET", f"{base}/api/projects/{pid}")
    join = json.loads(me)["join_url"]
    code = join.split("j=")[1]
    # 조사자 두 사람 가입 + 한 사람이 기록 두 건(하나는 다른 기기에서 고침)
    sess = {}
    for name, pin in (("김하늘", "2468"), ("이나래", "1357")):
        st, r = http_json("POST", f"{origin}/api/projects/{pid}/join", {"code": code, "name": name, "pin": pin})
        sess[name] = json.loads(r)
    tok = sess["김하늘"]["token"]
    fid, wk = form["id"], form["write_key"]
    vals = dict(_entries()[0]["values"])
    for i, (eid, extra) in enumerate((("manualpj000001", {}), ("manualpj000002", {"조사지역": "가온천 상류 여울"}))):
        v = {**vals, **extra}
        http_json("POST", f"{origin}/api/forms/{fid}/entries?k={wk}",
                  {"id": eid, "client_id": "manual-phone", "created": f"2026-04-1{6 + i}T00:30:00.000Z", "values": v,
                   "photos": {}, "meta": {"fs": {"sv": v, "sot": {}, "tx": {}, "sh": ""}}}, {"x-member": f"{pid}.{tok}"})
    # 부관리자 한 사람(초대 코드로 수락)
    st, inv = http_json("POST", f"{base}/api/projects/{pid}/invite")
    http_json("POST", f"{origin}/api/projects/{pid}/accept", {"code": json.loads(inv)["code"], "name": "최부관", "password": "manual-pass-2"})
    # 사업관리 — 기간·목표·공지, 배정, 검수(하나는 승인, 하나는 보완 요청)
    http_json("POST", f"{base}/api/projects/{pid}/settings", {"start": "2026-04-01", "end": "2027-10-31", "goal": 40,
                                                            "notice": "4월 20일은 비 예보로 조사를 쉽니다.\n사진은 개체가 잘 보이게 찍어 주세요."})
    http_json("POST", f"{base}/api/projects/{pid}/members/{sess['김하늘']['member']['id']}",
              {"assign": {"zones": "상류 여울, 중류 소", "from": "2026-04-15", "to": "2026-05-15", "note": "오전 조사"}, "org": "가온생태연구소"})
    http_json("POST", f"{base}/api/forms/{fid}/sync")
    http_json("POST", f"{base}/api/forms/{fid}/approve", {"entry": "manualpj000001", "name": "박담당"})
    http_json("POST", f"{base}/api/forms/{fid}/approve", {"entry": "manualpj000002", "fix": True, "name": "박담당",
                                                         "note": "관찰 시각을 적어 주세요."})
    # 1) 도우미 — 프로젝트 카드
    p = s.page
    p.goto(base + "/entry")
    p.wait_for_selector("#projPick [data-pid]")
    p.click(f'#projPick [data-pid="{pid}"]')
    p.wait_for_selector("#pjInvite", timeout=30000)
    p.wait_for_function("document.querySelector('.pj-qr') && document.querySelector('.pj-qr').complete")
    pretty = f"{PRETTY_ORIGIN}/p/{pid}?j={code}"
    from core.forms import qr_svg
    qr = "data:image/svg+xml;base64," + base64.b64encode(qr_svg(pretty).encode("utf-8")).decode("ascii")
    p.evaluate("""([u, q, o]) => { document.getElementById('pjJoinUrl').value = u; document.querySelector('.pj-qr').src = q;
                  document.querySelectorAll('#projView .muted b').forEach((b) => { b.textContent = b.textContent.replace(/^https?:\/\/[^/]+/, o); }); }""",
               [pretty, qr, PRETTY_ORIGIN])
    p.click("#pjInvite")
    p.wait_for_function("document.getElementById('pjInviteOut').innerText.includes('한 번만')")   # 안내 글에도 '초대 코드'가 있어 결과 글로 기다린다
    p.evaluate("""(o) => { const el = document.getElementById('pjInviteOut'); el.innerHTML = el.innerHTML.replace(/https?:\/\/[^/ <]+/, o); }""", PRETTY_ORIGIN)
    p.wait_for_timeout(400)
    s.fit()
    card = s.rect("#projCard", 16)
    s.shot("project_admin", [s.rect("#projPick"), s.rect("#projView .share-box"), s.rect("label:has(#pjOpen)", 3), s.rect("label:has(#pjOnly)", 3),
                             s.rect("#projView table.pj-tbl", 4, nth=0), s.rect("#projView table.pj-tbl", 4, nth=1),
                             s.rect("#pjInvite", 4)],
           crop=(card[0], card[1], card[2], card[3]))
    # 1-1) 진행 현황
    p.click("#pjDash")
    p.wait_for_selector("#pjDashOut .pj-tiles", timeout=60000)
    p.wait_for_timeout(300)
    s.fit()
    top = s.rect("#pjStart", 10)
    out = s.rect("#pjDashOut", 10)
    s.shot("project_dash", [s.union(s.rect("#pjStart", 2), s.rect("#pjPlanSave", 2)), s.union(s.rect("#pjNotice", 2), s.rect("#pjNoticeSave", 2)),
                            s.union(s.rect("#pjDash", 2), s.rect("#pjAudit", 2)), s.rect("#pjDashOut .pj-tiles", 3),
                            s.rect("#pjDashOut table.pj-tbl", 3), s.rect("#pjDashOut .pj-days", 3)],
           crop=(0, top[1] - 30, WIDTH, out[3]))
    # 2) 휴대전화 — 조사자 포털(로그인한 화면)
    ctx = pw.chromium.launch(channel=CHANNEL, headless=True).new_context(
        viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True, locale="ko-KR", bypass_csp=True)
    q = ctx.new_page()
    q.goto(f"{origin}/p/{pid}")
    m = sess["김하늘"]["member"]
    q.evaluate("([k, v]) => localStorage.setItem(k, v)",
               [f"autodata_ms_{pid}", json.dumps({"token": tok, "id": m["id"], "name": m["name"], "role": m["role"]})])
    q.reload()
    q.wait_for_selector("#in:not([hidden])")
    q.wait_for_function("document.querySelectorAll('#mine .ent').length >= 2", timeout=20000)
    q.wait_for_timeout(300)
    ps = Shooter(q, width=390)
    ps.fit()
    ps.shot("project_portal", [ps.rect("#in .card:has(#who)", -2), ps.rect("#forms", 4), ps.rect("#mine .ent", 2, nth=0),
                               ps.rect("#mine .ent .b", 2, nth=0), ps.rect("#noticeCard", -2), ps.rect("#todoCard", -2),
                               ps.rect("#mine .fixnote", 2)])
    ctx.close()
    return pid


def shot_filled_pdf(base: str, form: dict):
    """현장조사표 PDF 로 내보낸 첫 기록 — 도우미가 만든 PDF 의 첫 쪽."""
    import fitz
    st, pdf = http_json("GET", f"{base}/api/forms/{form['id']}/pdf?entry={_entries()[0]['id']}")
    if st != 200:
        log("경고: 조사표 PDF 를 만들지 못했습니다", st, pdf[:120])
        return
    doc = fitz.open(stream=pdf, filetype="pdf")
    dpi = 110
    pix = doc[0].get_pixmap(dpi=dpi)
    from PIL import Image, ImageDraw
    img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
    k = dpi / 72
    boxes = {b["field"]: b for b in json.loads((EXAMPLES / "template_boxes.json").read_text(encoding="utf-8"))}

    def R(f, pad=3):
        b = boxes[f]
        return (b["x0"] * k - pad, b["y0"] * k - pad, b["x1"] * k + pad, b["y1"] * k + pad)
    marks = [R("조사지역"), R("도보"), R("관찰기록"), R("현장사진"), (22 * k, (842 - 18) * k, 380 * k, (842 - 2) * k)]
    d = ImageDraw.Draw(img)
    font = _font(17)
    for i, (l, t, r, b) in enumerate(marks, 1):
        d.rounded_rectangle((l, t, r, b), radius=6, outline=CALLOUT, width=3)
        d.ellipse((l - 15, t - 15, l + 15, t + 15), fill=CALLOUT, outline="white", width=2)
        d.text((l, t), str(i), fill="white", font=font, anchor="mm")
    img = img.crop((int(18 * k), int(25 * k), int(560 * k), int(842 * k)))
    img.save(OUT / "filled_pdf.png", optimize=True)
    log("그림: filled_pdf.png", img.size)


def shot_extract(s: Shooter, base: str):
    p = s.page
    p.goto(base + "/extract")
    p.wait_for_selector("#tplUsed li")
    files = [str(EXAMPLES / f"작성예시_{i:02d}.pdf") for i in (1, 2, 3)]
    p.set_input_files("#applyInput", files)
    p.wait_for_timeout(300)
    s.fit()
    top = s.union(s.rect(".steps-bottom .step-card", 16, nth=0), s.rect(".steps-bottom .step-card", 16, nth=1))
    s.shot("extract", [s.rect("#tplUsed"), s.rect(".sheetname-row"), s.rect("#applyInput"), s.rect("#applyBtn")],
           crop=(0, top[1], WIDTH, top[3]))
    p.click("#applyBtn")
    p.wait_for_selector("#applyResult table.apply-table", timeout=180000)
    p.wait_for_timeout(500)
    s.fit()
    res = s.rect("#applyResult", 10)
    marks = [s.rect("#applyResult > p.muted", 2, nth=0), s.rect("#applyResult .btn-download"),
             s.rect("#applyResult table.apply-table", 2, nth=0)]
    extra = s.rect("#applyResult p.muted", 2, nth=1)
    if extra:
        marks.append(extra)
    s.shot("extract_result", marks, crop=(0, res[1], WIDTH, min(res[3], res[1] + 760)))
    # 보고서 출력 양식 — 자리표시자를 넣은 엑셀 양식을 올린 편집 화면
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "조사 결과"
    ws["A1"] = "야생조류 조사 결과 보고"
    for r, (k, v) in enumerate([("조사지역", "{조사지역}"), ("조사일자", "{조사일자}"), ("조사자", "{조사자}"),
                                ("날씨", "{날씨}"), ("특이사항", "{특이사항}")], start=3):
        ws.cell(row=r, column=1, value=k)
        ws.cell(row=r, column=2, value=v)
    ws["A9"], ws["B9"], ws["C9"] = "종명", "개체수", "행동"
    ws["A10"], ws["B10"], ws["C10"] = "{종명}", "{개체수}", "{행동}"
    ws.column_dimensions["A"].width = 14
    ws.column_dimensions["B"].width = 28
    tpl = WORK / "보고서양식_예제.xlsx"
    wb.save(tpl)
    p.set_input_files("#reportInput", str(tpl))
    p.wait_for_selector("#reportEditor:not([hidden])", timeout=30000)
    p.wait_for_selector("#rptGrid td", timeout=30000)
    p.wait_for_timeout(400)
    s.fit()
    card3 = s.rect(".steps-bottom .step-card", 16, nth=2)
    s.shot("report_form", [s.rect(".rpt-draft-row"), s.rect("#reportInput"), s.rect(".rpt-toolbar"), s.rect("#rptGrid"),
                           s.rect("#rptRunRow")], crop=(0, card3[1], WIDTH, min(card3[3], card3[1] + 900)))


def shot_ai(s: Shooter, base: str):
    p = s.page
    p.goto(base + "/ai")
    p.wait_for_function("!document.getElementById('status').textContent.includes('확인 중')", timeout=15000)
    p.wait_for_timeout(500)
    s.fit()
    s.shot("ai", [s.rect("#status"), s.union(s.rect("#files"), s.rect("#run")), s.rect("#accumCard")])


def shot_settings(s: Shooter, base: str):
    p = s.page
    p.goto(base + "/settings")
    p.wait_for_function("document.getElementById('active').textContent.length > 0", timeout=15000)
    p.wait_for_function("!document.getElementById('rt_body').textContent.includes('확인 중')", timeout=20000)
    p.wait_for_timeout(500)
    s.fit()
    s.shot("settings", [s.rect(".card", nth=0), s.rect(".card", nth=1), s.rect(".card", nth=2), s.rect(".card", nth=3),
                        s.rect("#ocr")])


def shot_system(s: Shooter, base: str):
    p = s.page
    p.goto(base + "/system")
    p.wait_for_function("document.querySelectorAll('#rows tr').length > 3", timeout=60000)
    p.wait_for_function("!document.getElementById('overall').textContent.includes('점검하는 중')", timeout=60000)
    p.wait_for_timeout(500)
    # 그림에 임시 작업 폴더 경로가 보이지 않게(표시만 바꾼다)
    p.evaluate("""(work) => { for (const td of document.querySelectorAll('#rows td'))
                     if (td.textContent.includes(work)) td.textContent = td.textContent.split(work).join('C:\AutoData'); }""", str(WORK))
    s.fit()
    s.shot("system", [s.rect("#overall"), s.rect("#tbl"), s.rect(".btns"), s.rect(".card", nth=1)])


SAMPLE_ORIGIN = "https://autodata-forms.nie-team.workers.dev"   # 설명서 그림용 예시 주소(실제 서버 아님)
SAMPLE_KEY = "Xq7Hk2…(예시 — 실제 키는 실행할 때마다 새로 만들어짐)…9mPa"


def shot_settings_server(s: Shooter, base: str):
    """환경설정 › 6 — 서버 주소·키를 넣고 [연결 확인 후 저장] 을 누르는 자리(예시 주소만 채워 둔다, 저장하지 않음)."""
    p = s.page
    p.goto(base + "/settings#formsrv")
    p.wait_for_function("document.getElementById('pill_srv').textContent !== '확인 중'", timeout=15000)
    # 그림용 도우미는 시험 서버를 환경변수로 받아 '연결됨·환경변수로 정함'이 보인다 → 처음 연결하는 모습으로(표시만)
    p.evaluate("""() => { const pl = document.getElementById('pill_srv'); pl.textContent = '연결 안 됨'; pl.className = 'pill';
                         document.getElementById('srv_src').textContent = ''; document.getElementById('srv_msg').textContent = ''; }""")
    p.fill("#srv_origin", SAMPLE_ORIGIN)
    p.fill("#srv_key", "x" * 40)
    s.fit()
    card = s.rect("#formsrv", 8)
    s.shot("settings_server", [s.rect("#srv_origin"), s.rect("#srv_key"), s.rect("#srv_save")],
           crop=(card[0], card[1], card[2], card[3]))


SETUP_CONSOLE = [
    ("g", "============================================="),
    ("g", "  오토다타 — 기관 입력 양식 서버 세우기"),
    ("g", "============================================="),
    ("", "휴대전화로 입력한 조사 기록이 모이는 서버를 기관의 클라우드플레어 계정에 세웁니다."),
    ("", ""), ("g", "[1/5] Node.js 확인"), ("", "Node.js v24.12.0 확인"),
    ("", ""), ("g", "[2/5] 클라우드플레어 로그인 확인"), ("", "로그인된 계정: wetland-team@example.go.kr"),
    ("", ""), ("g", "[3/5] 서버 올리기"),
    ("y", "서버 이름(영문 소문자·숫자·-) — 그냥 엔터면 autodata-forms: "),
    ("", "Uploaded autodata-forms"), ("c", "서버 주소: " + SAMPLE_ORIGIN),
    ("", ""), ("g", "[4/5] 양식 만들기 키"), ("", "새 양식 만들기 키를 만들어 서버에 넣었습니다."),
    ("", ""), ("g", "[5/5] 연결 확인"), ("g", "서버가 키를 받아들입니다. 정상입니다."),
    ("", ""),
    ("g", "============================================="),
    ("g", "  완료 — 아래 두 가지를 오토다타 환경설정 › 6 에 넣으세요"),
    ("g", "============================================="),
    ("c", "  서버 주소       : " + SAMPLE_ORIGIN),
    ("c", "  양식 만들기 키  : " + SAMPLE_KEY),
    ("", "  (키를 클립보드에 복사해 두었습니다 — 붙여넣기 하면 됩니다)"),
]


def shot_setup_console(s: Shooter):
    """서버_세우기.cmd 를 실행했을 때의 창(설명서용 재현 — 예시 계정·주소·키)."""
    import html as _h
    col = {"g": "#5fd75f", "y": "#e5c07b", "c": "#56d4dd", "": "#d6d6d6"}
    rows = "".join(f'<div style="white-space:pre;color:{col[k]}">{_h.escape(t) or "&nbsp;"}</div>' for k, t in SETUP_CONSOLE)
    doc = ('<html><body style="margin:0;background:#e9ecef;padding:24px;font-family:Malgun Gothic,sans-serif">'
           '<div style="width:880px;border-radius:8px;overflow:hidden;box-shadow:0 8px 24px rgba(0,0,0,.25)">'
           '<div style="background:#2b2b2b;color:#ccc;font-size:13px;padding:8px 12px">C:\\WINDOWS\\system32\\cmd.exe — 서버_세우기</div>'
           '<div id="con" style="background:#0c0c0c;padding:14px 16px;font:14px/1.55 Consolas,\'D2Coding\',\'Malgun Gothic\',monospace">'
           + rows + '</div></div></body></html>')
    p = s.page
    p.set_content(doc)
    p.wait_for_timeout(200)
    s.fit()
    box = s.rect("#con", 0)
    s.shot("setup_console", [], crop=(0, 0, 940, box[3] + 30))


CHANNEL = "msedge"


def main():
    global CHANNEL
    ap = argparse.ArgumentParser(description="사용 설명서 그림 만들기")
    ap.add_argument("--forms-origin", default="http://127.0.0.1:8787", help="디지털 입력 양식 서버(wrangler dev)")
    ap.add_argument("--browser", default="msedge", choices=["msedge", "chrome"])
    ap.add_argument("--only", default="", help="이 그림만(쉼표로): settings_server,setup_console")
    a = ap.parse_args()
    only = {x.strip() for x in a.only.split(",") if x.strip()}
    CHANNEL = a.browser
    if not (EXAMPLES / "template_boxes.json").exists():
        from tools.make_examples import main as make
        make(EXAMPLES)
    st, _ = http_json("GET", a.forms_origin + "/api/forms/abcdefghij?k=x", timeout=5)
    if st != 404:
        log(f"경고: 양식 서버({a.forms_origin})가 없어 데이터 입력 관리·휴대전화 그림은 건너뜁니다 — "
            "저장소 루트에서 `npx wrangler@4 dev --config wrangler.jsonc --port 8787` 를 켜 두세요")
        forms_ok = False
    else:
        forms_ok = True
    port = start_helper(a.forms_origin)
    base = f"http://127.0.0.1:{port}"
    web = start_web_page()
    log("도우미", base, "· 웹 시작 페이지", web, "· 작업 폴더", WORK)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=CHANNEL, headless=True)
        ctx = browser.new_context(viewport={"width": WIDTH, "height": 900}, device_scale_factor=1, locale="ko-KR")
        page = ctx.new_page()
        s = Shooter(page)
        if only:
            if "settings_server" in only:
                shot_settings_server(s, base)
            if "setup_console" in only:
                shot_setup_console(s)
            browser.close()
            log("완료:", OUT)
            return
        shot_web_start(s, web, port)
        shot_start(s, base)
        shot_designer(s, base)
        shot_entry_auto(s, base)
        made = shot_entry(s, base) if forms_ok else None
        if made:
            shot_phone(pw, made["share"], made["third"])
            shot_desk(pw, made["share"], made["third"])
            shot_entry_live(s, base, made["form"])
            shot_filled_pdf(base, made["form"])
            made["pid"] = shot_project(pw, s, base, made["form"], a.forms_origin)
        shot_extract(s, base)
        shot_ai(s, base)
        shot_settings(s, base)
        shot_settings_server(s, base)
        shot_setup_console(s)
        shot_system(s, base)
        if made:   # 시험 서버의 양식·프로젝트는 지운다
            if made.get("pid"):
                http_json("DELETE", f"{base}/api/projects/{made['pid']}")
            http_json("POST", f"{base}/api/forms/{made['form']['id']}/delete")
        browser.close()
    log("완료:", OUT)


if __name__ == "__main__":
    main()
