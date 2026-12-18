# -*- coding: utf-8 -*-
"""take t3 — 흐름 3(휴대전화로 입력): s11_card3 · s12_f3_create · s13_f3_phone · s14_f3_live · s15_f3_offline · s16_f3_export · s17_f3_pdf

    PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tools/demo_video/make_demo.py --scenes t3_flow3 --preview

PC(데이터 입력 관리)와 휴대전화(조사표 보며 입력)를 한 take 에서 함께 찍는다. 상태 'tpl'(화면으로 저장한 템플릿 17개)을 이어받는다.

가리는 것(가장 중요)
  · 공유 링크 칸(#shareLink)은 /entry 를 열기 전에 건 초기 스크립트가 값이 들어가는 순간 시연용 주소
    (https://autodata.singlena.workers.dev/f/demo2026ab?k=demoKey0demoKey0)로 바꿔 넣는다 — 로컬 주소·실제 id·키는 한 프레임도 안 보인다.
  · QR(#qrImg)은 /api/forms/<id>/qr.svg 응답을 공개 시작 페이지 주소를 담은 QR 그림으로 바꿔 친다(요청은 보내지 않는다).
  · 휴대전화로 링크를 열 때와 기록을 보낼 때는 화면의 글자가 아니라 도우미가 준 실제 로컬 share_url 만 쓴다.
  · 끝나면(실패해도) 시험 양식을 도우미 API 로 지우고 양식 서버에서 404 를 확인한다.
  · [열어 보기]·[복사]·[QR 인쇄]·'웹 저장공간'·[승인]·위치 링크·[증빙판 PDF]·[지금 가져오기]·[양식 삭제]는 누르지 않는다.

두 화면의 시점: PC 는 5초마다 가져온다(POST …/sync). 그 요청을 지켜보다가 s14 의 [기록 보내기]는 요청 0.3초 뒤에,
s15 의 신호 잇기는 요청 약 3.5초 뒤에 맞춘다. 맞추느라 기다리는 시간은 잘라 낸다(studio.paused).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import statistics
import time
import urllib.error
import urllib.request

from tools.demo_video.common import require_local
from tools.demo_video.script import Script
from core.net import http_open  # http·https 전용(file:// 등 열지 않음)

STATE_IN = "tpl"

TEMPLATE = "야생조류 현장 조사표"
PRETTY = "https://autodata.singlena.workers.dev"          # 화면에만 보이는 공개 주소(요청은 보내지 않는다)
FAKE_ID, FAKE_KEY = "demo2026ab", "demoKey0demoKey0"      # 시연용 가짜 값 — 형식만 같다(id 10자 · 키 16자)
FAKE_LINK = f"{PRETTY}/f/{FAKE_ID}?k={FAKE_KEY}"
CHIP = "흐름 3 · 휴대전화로 입력"
EDU = os.environ.get("AUTODATA_EDU") == "1"                      # 교육 영상판: 공모전 도입 카드를 빼고 표지를 '파트'로
if EDU:
    CHIP = "파트 2 · 디지털 입력 양식"
KICKER = "앱 설치 없음 · 휴대전화 크기 브라우저의 실제 화면"
PC_LABEL = "사무실 · PC"
CPS = 7                                                   # 휴대전화 입력 속도(초당 글자) — 한글도 조합 단계 없이 한 글자씩(ime=False): 부하가 큰 PC 에서 조합 단계마다 CDP 호출이 0.3~0.4초씩 걸려 beat 가 넘쳤다

# ---------------------------------------------------------------- PC 쪽 초기 스크립트
# 입력 칸에 값이 들어가는 순간 로컬 양식 주소를 시연용 주소로 바꾼다(다시 그려도 로컬 주소가 한 프레임도 안 보인다).
# map_entry_pc.py 의 PRETTY_SETTER_JS 를 넓힌 것: 주소뿐 아니라 양식 id 와 ?k= 뒤 16자도 가짜 값으로.
# '웹 저장공간'의 백업 폴더 칸(#wsDir — 접혀 있어 안 보이지만 절대 경로가 들어간다)은 아예 비운다.
PRETTY_JS = r"""
(() => {
  if (window.__t3) return;
  window.__t3 = 1;
  const PRETTY = "__PRETTY__", FAKE = "__FAKE__";
  const RE_LINK = /https?:\/\/(?:127\.0\.0\.1|localhost)(?::\d+)?\/f\/[A-Za-z0-9]+\?k=[A-Za-z0-9_-]+(&t=[A-Za-z0-9_-]+)?/g;
  const RE_HOST = /https?:\/\/(?:127\.0\.0\.1|localhost)(?::\d+)?/g;
  const d = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value");
  Object.defineProperty(HTMLInputElement.prototype, "value", {
    configurable: true, enumerable: d.enumerable,
    get() { return d.get.call(this); },
    set(v) {
      if (typeof v === "string") {
        if (this.id === "wsDir") v = "";
        else if (v.indexOf("://") >= 0) v = v.replace(RE_LINK, (m, t) => FAKE + (t ? "&t=demoT2026" : "")).replace(RE_HOST, PRETTY);
      }
      d.set.call(this, v);
    },
  });
  // 깜빡임 검사 — 링크 칸에 보인 값이 바뀔 때마다 적어 둔다(녹화 뒤 로컬 주소가 한 번도 없었는지 확인)
  const log = (window.__linkLog = []);
  let last = null;
  const tick = () => {
    const a = document.getElementById("shareLink"), t = document.getElementById("tLink");
    if (a) { const cur = (a.value || "") + " | " + ((t && t.value) || ""); if (cur !== last) { last = cur; log.push(cur); } }
    requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
})();
""".replace("__PRETTY__", PRETTY).replace("__FAKE__", FAKE_LINK)

# 보이는 글자·보이는 입력 칸의 값에 금지 문자열이 있는지(속성·숨은 요소는 화면에 안 보이므로 보지 않는다)
SCAN_JS = r"""(bad) => {
  const vis = (el) => (el.checkVisibility ? el.checkVisibility() : el.getClientRects().length > 0);
  const hay = [document.body ? document.body.innerText : ""];
  for (const el of document.querySelectorAll("input, textarea, select")) if (vis(el)) hay.push(String(el.value || "") + " " + String(el.placeholder || ""));
  const hits = [];
  for (const b of bad) for (const h of hay) { const i = h.indexOf(b); if (i >= 0) hits.push(b + " ← …" + h.slice(Math.max(0, i - 24), i + b.length + 24).replace(/\s+/g, " ") + "…"); }
  return hits;
}"""

# 실시간 표의 새 줄(맨 위) 가운데 화면에 보이는 부분만 덮는 투명 표지 — 강조 테두리를 여기에 건다.
# (줄 자체는 표 안 가로 스크롤 밖까지 이어져 테두리가 화면 밖으로 나가고, 5초마다 표를 다시 그려 줄 요소가 바뀐다)
ROW_MARK_JS = r"""() => {
  let m = document.getElementById("__t3_row"); if (m) m.remove();
  const tr = document.querySelector("#entryTable tbody tr"), sc = document.querySelector("#entriesCard .entry-scroll");
  if (!tr || !sc) return null;
  const a = tr.getBoundingClientRect(), b = sc.getBoundingClientRect();
  const l = Math.max(a.left, b.left) + 1, r = Math.min(a.right, b.right) - 1;
  m = document.createElement("div"); m.id = "__t3_row"; m.setAttribute("aria-hidden", "true");
  m.style.cssText = `position:absolute;left:${l + window.scrollX}px;top:${a.top + window.scrollY}px;width:${r - l}px;height:${a.height}px;pointer-events:none;`;
  document.body.appendChild(m);
  return [Math.round(l), Math.round(a.top), Math.round(r - l), Math.round(a.height), tr.innerText.replace(/\s+/g, " ").slice(0, 90)];
}"""

ZOOM_JS = r"""() => { const m = /scale\(([\d.]+)\)/.exec(document.getElementById("vStage").style.transform || "");
  const w = document.getElementById("vView").getBoundingClientRect().width; return [m ? Number(m[1]) : 0, (w - 16) / 1000]; }"""
STAGE_JS = r"""(() => { const r = document.getElementById("vStage").getBoundingClientRect(); return [r.x, r.y, r.width].map((v) => Math.round(v * 10)).join(","); })()"""
PHONE_STATE_JS = r"""() => { const $ = (id) => document.getElementById(id); const t = $("vToast"); const a = document.activeElement;
  return { prog: $("vProg").textContent, pos: $("vPos").textContent, name: $("vName").textContent, hist: $("vHistBtn").textContent,
           toast: t.hidden ? "" : t.textContent, net: !$("vNet").hidden, active: a ? (a.id || a.tagName) : "" }; }"""


# ---------------------------------------------------------------- 작은 도구
def _http(method: str, url: str, body=None, timeout: float = 60.0):
    """로컬(도우미·양식 서버)로만 보내는 요청 → (상태 코드, JSON 또는 {})."""
    require_local(url, "요청 주소")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"content-type": "application/json", "User-Agent": "AutoData-demo"})
    try:
        with http_open(req, timeout=timeout) as r:
            raw = r.read()
            try:
                return r.status, json.loads(raw.decode("utf-8"))
            except ValueError:
                return r.status, {}
    except urllib.error.HTTPError as e:
        return e.code, {}


class SyncWatch:
    """PC 의 5초 주기 가져오기(POST …/sync) 요청 시각 — 두 화면의 시점을 맞추는 기준."""

    def __init__(self, page):
        self.req: list[float] = []
        self.done: list[float] = []
        page.on("request", self._on_req)
        page.on("requestfinished", self._on_done)
        page.on("requestfailed", self._on_done)

    @staticmethod
    def _is(r) -> bool:
        return r.method == "POST" and r.url.endswith("/sync")

    def _on_req(self, r) -> None:
        if self._is(r):
            self.req.append(time.perf_counter())

    def _on_done(self, r) -> None:
        if self._is(r):
            self.done.append(time.perf_counter())

    def period(self) -> float:
        d = [b - a for a, b in zip(self.req, self.req[1:]) if 4.6 < b - a < 5.4]
        return statistics.median(d[-5:]) if d else 5.0

    def phase(self) -> float:
        """마지막 요청으로부터 지난 시간(주기로 접은 값)."""
        return (time.perf_counter() - self.req[-1]) % self.period()

    def wait_for(self, target: float) -> float:
        """요청 뒤 target 초가 되는 다음 시점까지 남은 시간."""
        return (target - self.phase()) % self.period()

    async def next_request(self, timeout: float = 9.0) -> float:
        n, t0 = len(self.req), time.perf_counter()
        while len(self.req) == n:
            await asyncio.sleep(0.01)
            if time.perf_counter() - t0 > timeout:
                raise TimeoutError("PC 의 가져오기(sync) 요청이 보이지 않습니다")
        return self.req[-1]

    async def finished(self, n: int, timeout: float = 6.0) -> None:
        t0 = time.perf_counter()
        while len(self.done) < n:
            await asyncio.sleep(0.01)
            if time.perf_counter() - t0 > timeout:
                return


async def settle_scroll(page, quiet: float = 0.4, timeout: float = 6.0) -> int:
    """부드러운 스크롤이 멈출 때까지(scrollY 가 quiet 초 그대로) → 마지막 scrollY."""
    t0 = changed = time.perf_counter()
    last = await page.evaluate("window.scrollY")
    while True:
        await asyncio.sleep(0.04)
        y = await page.evaluate("window.scrollY")
        t = time.perf_counter()
        if y != last:
            last, changed = y, t
        elif t - changed >= quiet or t - t0 > timeout:
            return int(round(y))


async def stage_still(page, quiet: float = 0.1, timeout: float = 1.2) -> None:
    """휴대전화 조사표의 확대·이동 애니메이션(0.22초)이 멎을 때까지 — 그 뒤에 칸 좌표를 잰다."""
    t0 = changed = time.perf_counter()
    last = await page.evaluate(STAGE_JS)
    while True:
        await asyncio.sleep(0.035)
        cur = await page.evaluate(STAGE_JS)
        t = time.perf_counter()
        if cur != last:
            last, changed = cur, t
        elif t - changed >= quiet or t - t0 > timeout:
            return


async def center(page, sel: str) -> tuple[float, float]:
    b = await page.locator(sel).first.bounding_box()
    if not b or b["width"] <= 0 or b["height"] <= 0:
        raise RuntimeError(f"화면에 보이지 않는 요소: {sel}")
    return b["x"] + b["width"] / 2, b["y"] + b["height"] / 2


_T = {"t": time.perf_counter()}


def lap(studio, tag: str) -> None:
    """조작 단계마다 걸린 실제 시간(부하로 beat 가 넘칠 때 어디서 걸리는지 보려고)."""
    t = time.perf_counter()
    studio.log(f"  · {tag} {t - _T['t']:.2f}초")
    _T["t"] = t


async def tap_el(phone, sel: str, pause: float = 0.25) -> None:
    """요소 한가운데를 터치 — 좌표는 누르기 직전에 잰다."""
    await phone.tap(await center(phone.page, sel), pause=pause)
    lap(phone.studio, f"터치 {sel[:28]}")


async def fit_if_zoomed(phone) -> bool:
    """확대되어 있을 때만 ⤢(#vFit)로 화면 폭에 맞춘다(폭 맞춤 상태에서 누르면 '쪽 전체'로 바뀐다)."""
    s = await phone.page.evaluate(ZOOM_JS)
    if abs(s[0] - s[1]) <= 0.01:
        return False
    await tap_el(phone, "#vFit", pause=0.12)
    await stage_still(phone.page)
    return True


async def tap_box(phone, sel: str, pause: float = 0.25) -> None:
    """조사표 그림의 칸을 터치(map_phone.py 의 tap_box 방식 — 애니메이션이 멎은 뒤 좌표를 재고 누른다)."""
    await stage_still(phone.page)
    lap(phone.studio, "멎기 기다림")
    await tap_el(phone, sel, pause=pause)


def _cut_head(studio) -> None:
    """도구 결함 우회(t4_outro 와 같은 방식) — take 시계가 돌기 시작해 첫 paused() 에 들어가기까지의 짧은 틈이 '보통 속도' 구간으로
    남으면, 합성이 영상의 0번 프레임(앞 take 와 교차 전환할 때 쓰는 화면)을 카드가 아니라 막 띄운 빈 PC 쪽으로 그린다.
    아무것도 열기 전에 맨 앞 구간을 '잘라 내는 구간'으로 바꿔 둔다(바로 이어 paused() 에 들어간다)."""
    segs = getattr(studio, "_segs", None)
    if isinstance(segs, list) and len(segs) == 1 and list(segs[0]) == [0.0, 1.0] and not studio.tracks:
        segs[0][1] = 0.0


# ---------------------------------------------------------------- 장면
async def run(studio):
    _cut_head(studio)
    S = Script(studio)
    ex = studio.examples
    form: dict = {}                       # 만든 양식(도우미가 준 실제 id · share_url) — 화면에는 보이지 않는다
    leaks: list[str] = []
    scans = {"n": 0}
    qr_hits: list[str] = []
    qr_reqs: list[str] = []
    outside: list[str] = []               # 로컬 밖으로 나가려던 요청(있으면 안 된다)

    def beat_need(beat_id: str) -> float:
        return S.need(S.get(beat_id))

    try:
        # ============================================================ 준비(모두 잘라 내는 구간)
        async with studio.paused():
            pc = await studio.pc()
            phone = await studio.phone()
            phone.dialog_show = 0                                   # 이름 묻는 창은 영상에 그리지 않고 바로 답한다
            phone.answer("보낸 사람 이름", text="홍길동")

            # 도우미 데우기 — 갓 켠 도우미의 첫 환경 점검·첫 화면 요청은 느리다
            for path in ("/api/pdf/ai_status", "/api/env_status", "/api/ocr/runtime", "/extract", "/entry"):
                try:
                    await asyncio.to_thread(_http, "GET", studio.base + path, None, 120.0)
                except Exception as e:  # noqa: BLE001 — 데우기일 뿐
                    studio.log(f"데우기 {path}: {type(e).__name__}")
            if (await asyncio.to_thread(_http, "GET", studio.forms_origin + "/api/forms/abcdefghij?k=x", None, 10.0))[0] != 404:
                raise RuntimeError("로컬 양식 서버(127.0.0.1:8787)가 응답하지 않습니다")
            st, d = await asyncio.to_thread(_http, "GET", studio.base + "/api/forms")
            if st != 200 or d.get("forms"):
                raise RuntimeError(f"시작할 때 양식 목록이 비어 있어야 합니다: {st} {len(d.get('forms') or [])}개")
            require_local(d.get("origin") or "", "도우미가 쓰는 양식 서버")

            # PC: 공개 주소로 보이기 · QR 응답 바꿔치기 · 로컬 밖 요청 막기 · 가져오기 요청 지켜보기
            from core.forms import qr_svg                          # QR 그림 만들기(요청은 보내지 않는다)
            qr_body = qr_svg(PRETTY + "/")                         # 공개 시작 페이지 주소를 담은 QR
            local = re.compile(r"^(https?://(127\.0\.0\.1|localhost)(:\d+)?/|data:|blob:|about:)")

            async def qr_route(route):
                qr_hits.append(route.request.url)
                await route.fulfill(status=200, content_type="image/svg+xml", headers={"Cache-Control": "no-store"}, body=qr_body)

            async def block(route):
                outside.append("pc(막음) " + route.request.url[:100])
                await route.abort()

            def watch(tag):
                def on_request(req):
                    if not local.match(req.url):
                        outside.append(f"{tag} {req.url[:100]}")
                    if "/qr.svg" in req.url:
                        qr_reqs.append(req.url)
                return on_request

            await pc.context.route(re.compile(r"^(?!https?://(127\.0\.0\.1|localhost)(:\d+)?/|data:|blob:|about:)"), block)
            await pc.page.route(re.compile(r".*/api/forms/[a-z0-9]+/qr\.svg.*"), qr_route)
            await pc.page.add_init_script(PRETTY_JS)
            pc.context.on("request", watch("pc"))
            phone.context.on("request", watch("phone"))
            sync = SyncWatch(pc.page)
            for tr in (pc, phone):
                tr.page.on("pageerror", lambda e, n=tr.name: studio.log(f"[{n}] 쪽 오류: {str(e)[:160]}"))
                tr.page.on("console", lambda m, n=tr.name: studio.log(f"[{n}] console.{m.type}: {m.text[:160]}") if m.type == "error" else None)
            helper_port = studio.base.rsplit(":", 1)[-1]

        async def scan(tag: str) -> None:
            """보이는 글자·입력 값에 노출 금지 문자열이 없는지(DOM 검사)."""
            bad = ["127.0.0.1", "localhost", "8787", helper_port, "C:\\", "C:/", "\\Users\\", "/Users/", "AppData", "demo_video"]
            if form:
                bad += [form["id"], form["key"]]
            for tr in (pc, phone):
                if tr.page.url in ("", "about:blank"):
                    continue
                try:
                    hits = await tr.page.evaluate(SCAN_JS, bad)
                except Exception as e:  # noqa: BLE001 — 쪽이 바뀌는 중
                    studio.log(f"노출 검사 건너뜀({tag}/{tr.name}): {type(e).__name__}")
                    continue
                scans["n"] += 1
                for h in hits:
                    leaks.append(f"{tag}/{tr.name}: {h}")
                    studio.log(f"!! 노출 검사에 걸림({tag}/{tr.name}): {h}")

        async def open_extract():
            await pc.goto("/extract")
            await pc.page.wait_for_selector("#tplUsed li.tpl-item", timeout=30000)
            await pc.page.evaluate("document.fonts.ready.then(() => true)")
            await pc.page.evaluate("window.scrollTo(0, 0)")

        # ============================================================ s11 흐름 카드 3
        studio.chip(CHIP)
        async with S.beat("s11_card3.1"):
            await studio.card("휴대전화로 입력", ["[데이터 입력 관리] · 시작 화면의 2번 메뉴 · 인터넷 필요"], kicker="파트 2" if EDU else "흐름 3", theme="green",
                              seconds=beat_need("s11_card3.1") - 0.03, prepare=open_extract())

        # ============================================================ s12 저장된 템플릿으로 디지털 양식 만들기
        async with S.beat("s12_f3_create.1"):                       # [데이터 입력 관리] 탭
            await asyncio.sleep(1.0)
            await pc.click("nav.tabbar a[href='/entry']", scroll=False)
            await pc.page.wait_for_url("**/entry", timeout=30000)
            await pc.page.wait_for_selector("#tplSel option", state="attached", timeout=30000)
            await pc.page.wait_for_function("document.querySelector('#formList li') !== null", timeout=30000)
            await pc.page.evaluate("document.fonts.ready.then(() => true)")
            tpl = await pc.page.evaluate("[...document.querySelectorAll('#tplSel option')].map((o) => o.value)")
            if tpl != [TEMPLATE]:
                raise RuntimeError(f"템플릿 목록이 예상과 다릅니다: {tpl}")
            await scan("s12.1")

        async with S.beat("s12_f3_create.2"):                       # 이 흐름은 인터넷이 필요합니다
            await pc.highlight(".security-badge", seconds=2.5, scroll=False)

        async with S.beat("s12_f3_create.3"):                       # 템플릿 확인 → [검토 없이 바로 만들기]
            g = await pc.page.evaluate("""() => { const r = (s) => { const b = document.querySelector(s).getBoundingClientRect(); return [b.top + scrollY, b.bottom + scrollY]; };
                return { title: r('#titleInput'), pub: r('#publishBtn'), vh: innerHeight, alt: document.getElementById('tplAlt').open,
                         gps: document.getElementById('gpsChk').checked, wx: document.getElementById('wxChk').checked, titleVal: document.getElementById('titleInput').value }; }""")
            if not g["alt"] or g["gps"] or g["wx"] or g["titleVal"]:
                raise RuntimeError(f"만들기 칸의 기본값이 예상과 다릅니다: {g}")
            y_make = int(round(g["pub"][1] - g["vh"] + 19))          # '양식 제목' 칸 ~ [검토 없이 바로 만들기]가 한 화면에(조사 값 398)
            studio.log(f"만들기 구도 scrollY {y_make} (제목 칸 위 {g['title'][0] - y_make:.0f}px · 단추 아래 {g['vh'] - (g['pub'][1] - y_make):.0f}px)")
            await pc.scroll_to(y_make, duration=0.75)
            await pc.highlight("#tplAlt", seconds=1.3, scroll=False)
            await asyncio.sleep(1.0)
            await pc.click("#publishBtn", scroll=False)
            await asyncio.sleep(0.9)                                  # 덮개 '오토다타 웹에 양식을 만드는 중…'을 잠깐 보여 주고
            pause_cm = studio.paused()                                # 만드는 처리 대기는 잘라 낸다(부하에 따라 수 초~십수 초)
            await pause_cm.__aenter__()
            await pc.page.wait_for_selector("#formDetail:not([hidden])", timeout=60000)
            await pc.page.wait_for_selector("#overlay", state="hidden", timeout=60000)
            y_share = await settle_scroll(pc.page)                    # 앱이 스스로 공유 상자로 내려가 멈출 때까지 건드리지 않는다
            await pc.page.wait_for_function("(() => { const i = document.getElementById('qrImg'); return i.complete && i.naturalWidth > 0; })()", timeout=20000)
            st, d = await asyncio.to_thread(_http, "GET", studio.base + "/api/forms")
            fs = d.get("forms") or []
            if st != 200 or len(fs) != 1:
                raise RuntimeError(f"양식이 하나 만들어져야 합니다: {st} {len(fs)}개")
            share = require_local(fs[0]["share_url"], "공유 링크")       # 도우미가 준 실제 로컬 주소 — 휴대전화는 이것으로만 연다
            m = re.match(r"^http://127\.0\.0\.1:8787/f/([a-z0-9]+)\?k=([A-Za-z0-9_-]+)$", share)
            if not m or m.group(1) != fs[0]["id"]:
                raise RuntimeError("공유 링크의 모양이 예상과 다릅니다")
            form.update(id=fs[0]["id"], key=m.group(2), share=share, gps=bool(fs[0].get("gps")), title=fs[0].get("title"))
            shown = await pc.page.input_value("#shareLink")
            if shown != FAKE_LINK or form["gps"] or form["title"] != TEMPLATE:
                raise RuntimeError(f"공유 상자가 예상과 다릅니다: 링크 칸 시연용 주소={shown == FAKE_LINK} · gps={form['gps']} · 제목={form['title']!r}")
            studio.log(f"양식 만듦 — 공유 상자 scrollY {y_share} · 링크 칸은 시연용 주소 · QR 응답 바꿔치기 {len(qr_hits)}회")
            geo = await pc.page.evaluate("""() => { const o = {}; for (const s of ['.share-box', '#qrImg', '#shareLink', '#openLink', '#deleteBtn', '#wsBox', '#entriesCard', '#countPill', '.sync-row', '#entryTable', '#sheetCard']) {
                const e = document.querySelector(s); if (!e) continue; const b = e.getBoundingClientRect(); o[s] = [Math.round(b.left), Math.round(b.top), Math.round(b.right), Math.round(b.bottom)]; } return o; }""")
            studio.log("공유 화면 자리(왼·위·오른·아래): " + json.dumps(geo, ensure_ascii=False))
            await scan("s12.3")
            await pause_cm.__aexit__(None, None, None)               # 공유 상자가 멈춘 화면부터 다시 찍는다

        async with S.beat("s12_f3_create.4"):                       # QR · [열어 보기]
            await pc.highlight("#qrImg", seconds=2.9, label="QR · 시연용 예시 주소", scroll=False)
            await asyncio.sleep(3.2)
            await pc.highlight("#openLink", seconds=2.9, scroll=False)
            await scan("s12.4")

        # ============================================================ s13 휴대전화 — 조사표 보며 입력
        async with studio.paused():
            await pc.page.wait_for_function("document.querySelectorAll('.__dv_hl').length === 0", timeout=8000)
            # PC 커서는 표·단추 밖(3번 카드 제목 줄의 빈 곳)에 둔다 — 지금은 PC 가 화면에 없다
            park = await pc.page.evaluate("""() => { const p = document.getElementById('countPill').getBoundingClientRect(); return [Math.round(p.right + 420), Math.round(p.top + p.height / 2)]; }""")
            await pc.page.mouse.move(park[0], park[1])
            pc.cursor_at(park[0], park[1])
            # 휴대전화로 공유 링크 열기(도우미가 준 로컬 주소)
            await phone.goto(form["share"])
            await phone.page.wait_for_selector("#vapp:not([hidden])", timeout=30000)
            await phone.page.wait_for_function("(() => { const a = [...document.querySelectorAll('.vpage img')]; return a.length > 0 && a.every((i) => i.complete && i.naturalWidth > 0); })()", timeout=30000)
            await phone.page.evaluate("document.fonts.ready.then(() => true)")
            try:                                                    # 처음 여는 기기 알림('이 양식을 기기에 저장했습니다 …' 6초)이 뜬 뒤 사라질 때까지
                await phone.page.wait_for_function("(k) => !!localStorage.getItem(k)", arg="autodata_off_" + form["id"], timeout=15000)
            except Exception:  # noqa: BLE001
                studio.log("주의: 기기 보관 알림이 15초 안에 뜨지 않았습니다")
            await phone.page.wait_for_function("document.getElementById('vToast').hidden && document.getElementById('vHelp').hidden", timeout=30000)
            await phone.page.evaluate("document.querySelectorAll('#vCtl input, #vCtl textarea').forEach((e) => { e.spellcheck = false; })")   # 맞춤법 밑줄 끄기
            keys = await phone.page.evaluate("[...new Set([...document.querySelectorAll('#vStage .vb')].map((e) => e.dataset.k))]")
            K = {re.sub(r"\s+", "", k): k for k in keys}             # 띄어쓰기 없는 이름 → 실제 칸 이름
            st0 = await phone.page.evaluate(PHONE_STATE_JS)
            studio.log(f"휴대전화 열림 — {st0['prog']} · {st0['pos']} {st0['name']} · 칸 {len(keys)}개: {', '.join(keys)}")
            if not st0["prog"].startswith("0/16") or "필수 3" not in st0["prog"]:
                raise RuntimeError(f"휴대전화 진행 표시가 예상(0/16 · 필수 3)과 다릅니다: {st0['prog']}")
            await asyncio.sleep(0.4)

        def box(name: str) -> str:
            return f'.vb[data-k="{K[name]}"]'

        async def box_text(name: str) -> str:
            return (await phone.page.locator(box(name)).first.text_content() or "").strip()

        def side(title: str, lines=None) -> None:
            studio.layout("phone", title=title, lines=lines or [], kicker=KICKER, side="left")

        async with S.beat("s13_f3_phone.1"):                        # 종이 조사표와 같은 모양
            side("조사표 보며 입력")
            await scan("s13.1")

        async with S.beat("s13_f3_phone.2"):                        # 칸을 누르고 아래 입력 칸에 쓴다
            side("눌러서 쓰기", ["조사지역: 가온천 하류 습지", "조사자: 홍길동"])
            await asyncio.sleep(0.45)
            await tap_box(phone, box("조사지역"))
            await phone.page.wait_for_function("document.activeElement && document.activeElement.id === 'vText'", timeout=5000)
            await phone.type(None, "가온천 하류 습지", cps=CPS, ime=False)
            lap(studio, "글자 입력")
            await asyncio.sleep(0.15)
            await tap_box(phone, box("조사자"))
            await phone.page.wait_for_function("document.getElementById('vName').textContent === '조사자' && document.activeElement.id === 'vText'", timeout=5000)
            await phone.type(None, "홍길동", cps=CPS, ime=False)
            lap(studio, "글자 입력")
            got = [await box_text("조사지역"), await box_text("조사자")]
            if got != ["가온천 하류 습지", "홍길동"]:
                raise RuntimeError(f"휴대전화 입력 값이 다릅니다: {got}")

        async with S.beat("s13_f3_phone.3"):                        # 조사일자 · 시작 시각 자동 입력
            side("자동 입력", ["조사일자 · 시작 시각(기기 시계)"])
            auto = [await box_text("조사일자"), await box_text("시작시각")]
            st1 = await phone.page.evaluate(PHONE_STATE_JS)
            studio.log(f"자동 입력 — 조사일자 {auto[0]!r} · 시작 시각 {auto[1]!r} · 진행 {st1['prog']}")
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", auto[0]) or not re.match(r"^\d{2}:\d{2}$", auto[1]) or not st1["prog"].startswith("4/16"):
                raise RuntimeError(f"자동 입력이 예상과 다릅니다: {auto} · {st1['prog']}")
            await asyncio.sleep(0.3)
            await phone.highlight(box("조사일자"), seconds=3.0, scroll=False, pad=3)
            await phone.highlight(box("시작시각"), seconds=3.0, scroll=False, pad=3)
            await scan("s13.3")

        async with S.beat("s13_f3_phone.4"):                        # 날씨 · 조사 방법은 눌러서
            side("눌러서 고르기", ["날씨: 맑음", "조사 방법: 도보 √"])
            await phone.page.wait_for_function("document.querySelectorAll('.__dv_hl').length === 0", timeout=5000)
            await asyncio.sleep(0.1)
            await tap_el(phone, "#vNext", pause=0.15)                # › → 날씨(조사표가 확대된다)
            await phone.page.wait_for_function("document.getElementById('vName').textContent === '날씨' && document.querySelectorAll('#vDyn .vchip').length > 0", timeout=5000)
            await stage_still(phone.page)
            await asyncio.sleep(0.15)
            chip = phone.page.locator("#vDyn .vchip", has_text="맑음").first
            b = await chip.bounding_box()
            await phone.tap((b["x"] + b["width"] / 2, b["y"] + b["height"] / 2), pause=0.2)
            await phone.page.wait_for_function("(() => { const c = document.querySelector('#vDyn .vchip.on'); return !!c && c.textContent.includes('맑음'); })()", timeout=5000)
            await asyncio.sleep(0.3)
            await fit_if_zoomed(phone)                              # 도보 칸이 화면 밖 — 폭 맞춤으로 되돌린다
            await asyncio.sleep(0.15)
            await tap_box(phone, box("도보"), pause=0.15)            # 작은 체크 칸 — 누르면 그 칸으로 확대된다
            await phone.page.wait_for_selector("#vDyn .vbig", timeout=5000)
            await stage_still(phone.page)
            await asyncio.sleep(0.2)
            await tap_el(phone, "#vDyn .vbig", pause=0.2)
            await phone.page.wait_for_selector("#vDyn .vbig.on", timeout=5000)
            n_mk = await phone.page.locator("#vStage .vmk.on").count()
            studio.log(f"날씨 {await box_text('날씨')!r} · 도보 √ {n_mk}개")
            if await box_text("날씨") != "맑음" or n_mk != 1:
                raise RuntimeError("날씨·도보 고르기가 예상과 다릅니다")

        cell0 = f'.vb.vcell[data-k="{K["관찰기록"]}"][data-row="0"][data-col="0"]'
        async with S.beat("s13_f3_phone.5"):                        # 관찰 기록 표는 한 칸씩
            side("관찰 기록 표", ["흰뺨검둥오리 · 12"])
            await asyncio.sleep(0.3)
            await fit_if_zoomed(phone)
            await asyncio.sleep(0.15)
            await tap_box(phone, cell0)
            await phone.page.wait_for_function("document.getElementById('vName').textContent.endsWith('종명') && document.activeElement.id === 'vText'", timeout=5000)
            await phone.type(None, "흰뺨검둥오리", cps=CPS, ime=False)
            lap(studio, "글자 입력")
            await phone.press("Enter", pause=0.1)                    # Enter → 옆 칸(개체수)
            await phone.page.wait_for_function("document.getElementById('vName').textContent.endsWith('개체수')", timeout=5000)
            num = await phone.page.evaluate("document.activeElement ? document.activeElement.id : ''")
            await stage_still(phone.page)
            await phone.type(None, "12", cps=7, ime=False)
            lap(studio, "글자 입력")
            row = await phone.page.evaluate("""(k) => [...document.querySelectorAll('.vb.vcell[data-row="0"]')].filter((e) => e.dataset.k === k).map((e) => e.textContent.trim())""", K["관찰기록"])
            studio.log(f"표 1줄 {row} · 개체수 입력 칸 #{num} · {(await phone.page.evaluate(PHONE_STATE_JS))['name']}")
            if row[:2] != ["흰뺨검둥오리", "12"]:
                raise RuntimeError(f"표 입력 값이 다릅니다: {row}")

        async with S.beat("s13_f3_phone.6"):                        # 사진은 [촬영]이나 [앨범]으로
            side("현장사진", ["예제 사진 한 장"])
            await asyncio.sleep(0.3)
            await fit_if_zoomed(phone)
            await asyncio.sleep(0.15)
            await tap_box(phone, box("현장사진"))
            await phone.page.wait_for_selector("#vDyn .vphoto label", timeout=5000)
            await stage_still(phone.page)
            await asyncio.sleep(0.55)
            album = phone.page.locator("#vDyn .vphoto label").nth(1)   # 🖼 앨범
            b = await album.bounding_box()
            photo = str(ex / "현장사진_예제.jpg")
            via = "파일 고르기"
            try:                                                    # 앨범 단추를 실제로 누르고, 뜨는 파일 고르기에 예제 사진을 준다(창은 화면에 없다)
                async with phone.page.expect_file_chooser(timeout=2500) as fc:
                    await phone.tap((b["x"] + b["width"] / 2, b["y"] + b["height"] / 2), pause=0.1)
                await (await fc.value).set_files(photo)
            except Exception as e:  # noqa: BLE001 — 파일 고르기가 안 잡히면 입력에 바로 넣는다
                via = f"입력에 바로({type(e).__name__})"
                await phone.page.locator("#vDyn .vphoto input[type=file]").nth(1).set_input_files(photo)
            await phone.page.wait_for_selector(box("현장사진") + " img", timeout=15000)
            await phone.page.wait_for_function("""(s) => { const i = document.querySelector(s); return !!i && i.complete && i.naturalWidth > 0; }""", arg=box("현장사진") + " img", timeout=15000)
            st2 = await phone.page.evaluate(PHONE_STATE_JS)
            studio.log(f"사진 넣음({via}) · 진행 {st2['prog']}")
            await scan("s13.6")

        # ============================================================ s14 [기록 보내기] → PC 의 '실시간 기록'
        def split(phone_label: str, focus=None) -> None:
            studio.layout("split", phone_label=phone_label, pc_label=PC_LABEL, focus=focus)

        async def pc_count(n: int, timeout: float = 20000) -> None:
            await pc.page.wait_for_function(f"document.getElementById('countPill').textContent.trim().startsWith('{n}건')", polling="raf", timeout=timeout)

        async def mark_arrival() -> None:
            """도착한 새 줄(맨 위)과 건수 알약에 강조 3초 — 앱에는 새 줄 강조가 없다."""
            info = await pc.page.evaluate(ROW_MARK_JS)
            await pc.highlight("#countPill", seconds=3.0, scroll=False, pad=5)
            await pc.highlight("#__t3_row", seconds=3.0, scroll=False, pad=2)
            studio.log(f"PC 새 줄: {info}")

        LEAD = 1.3                                                  # beat 시작은 PC 의 가져오기 요청 1.3초 전 → 누르기는 요청 0.3초 뒤
        async with studio.paused():
            if len(sync.req) < 2:
                await sync.next_request()
            # 실시간 기록 표가 화면 안에 보이게(0.9.0 에서 위에 '조사 프로젝트' 칸이 생겨 표가 화면 밖으로 밀렸다)
            await pc.page.evaluate("document.getElementById('entriesCard').scrollIntoView({block: 'start', behavior: 'instant'})")
            await settle_scroll(pc.page)
            y_now = await pc.page.evaluate("Math.round(window.scrollY)")
            studio.log(f"가져오기 주기 {sync.period():.2f}초 · 요청 {len(sync.req)}회 · PC scrollY {y_now}(공유 상자 {y_share})")
            await asyncio.sleep(sync.wait_for(sync.period() - LEAD))  # 시점 맞추기(잘라 낸다)
        async with S.beat("s14_f3_live.1"):                         # [기록 보내기]
            split("처음 한 번은 보낸 사람 이름을 묻습니다")
            n0 = len(sync.req)
            t_req = await sync.next_request(timeout=4.0)
            await sync.finished(n0 + 1, timeout=2.0)                # 그 가져오기가 끝난 뒤에 보낸다(이번 주기에 딸려 오지 않게)
            await asyncio.sleep(max(0.0, t_req + 0.3 - time.perf_counter()))
            t_tap = time.perf_counter()
            await tap_el(phone, "#vSend", pause=0.1)
            await phone.page.wait_for_function("document.getElementById('vToast').textContent.includes('보냈습니다')", timeout=30000)
            st3 = await phone.page.evaluate(PHONE_STATE_JS)
            studio.log(f"보냄 — 요청 {t_tap - t_req:+.2f}초 뒤에 누름 · {st3['hist']} · {st3['prog']} · 알림 {st3['toast'][:24]!r}")
        async with S.beat("s14_f3_live.2"):                         # 몇 초 안에 PC 에
            split("현장 · 휴대전화", focus="pc")
            await pc_count(1)
            t_arr = time.perf_counter()
            await mark_arrival()
            studio.log(f"PC 도착 — 누른 뒤 {t_arr - t_tap:.2f}초 · {await pc.page.inner_text('#syncMsg')}")
            await scan("s14.2")

        # ============================================================ s15 신호가 없는 현장
        async with studio.paused():                                 # 앞의 '보냈습니다' 알림·강조가 사라진 뒤
            await phone.page.wait_for_function("document.getElementById('vToast').hidden", timeout=15000)
            await pc.page.wait_for_function("document.querySelectorAll('.__dv_hl').length === 0", timeout=8000)
        async with S.beat("s15_f3_offline.1"):                      # 신호가 없는 현장
            split("시연: 휴대전화의 네트워크를 끊었습니다", focus="phone")
            await asyncio.sleep(0.35)
            await phone.context.set_offline(True)
            await phone.page.wait_for_function("!document.getElementById('vNet').hidden", timeout=10000)
            await scan("s15.1")
        async with studio.paused():                                 # '신호 없음' 알림(5초)이 사라질 때까지 + 시점 맞추기
            await phone.page.wait_for_function("document.getElementById('vToast').hidden", timeout=15000)
            # s15.4 의 시작이 PC 요청 2.7초 뒤가 되게: 지금부터 beat 둘(5.0 + 3.8초)이 지나면 그 시점이 되도록 맞춘다
            ahead = beat_need("s15_f3_offline.2") + beat_need("s15_f3_offline.3")
            await asyncio.sleep(sync.wait_for(2.7 - ahead))
        async with S.beat("s15_f3_offline.2"):                      # 그대로 쓰고 [기록 보내기]
            split("신호 없음 · 입력은 그대로", focus="phone")
            await asyncio.sleep(0.3)
            await tap_box(phone, box("조사지역"))
            await phone.page.wait_for_function("document.activeElement && document.activeElement.id === 'vText'", timeout=5000)
            await phone.type(None, "새들 저수지", cps=CPS, ime=False)
            lap(studio, "글자 입력")
            await asyncio.sleep(0.15)
            await tap_box(phone, box("조사자"))
            await phone.page.wait_for_function("document.getElementById('vName').textContent === '조사자' && document.activeElement.id === 'vText'", timeout=5000)
            await phone.type(None, "홍길동", cps=CPS, ime=False)
            lap(studio, "글자 입력")
            got = [await box_text("조사지역"), await box_text("조사자")]
            if got != ["새들 저수지", "홍길동"]:
                raise RuntimeError(f"휴대전화 입력 값이 다릅니다: {got}")
            await asyncio.sleep(0.2)
            await tap_el(phone, "#vSend", pause=0.1)
            await phone.page.wait_for_function("document.getElementById('vToast').textContent.includes('이 기기에 저장했습니다')", timeout=20000)
            st4 = await phone.page.evaluate(PHONE_STATE_JS)
            studio.log(f"신호 없이 보냄 — {st4['hist']} · 알림 {st4['toast'][:60]!r}")
        async with S.beat("s15_f3_offline.3"):                      # 대기 1건
            split("신호 없음 · 대기 1건", focus="phone")
            await asyncio.sleep(0.3)
            await phone.highlight("#vHistBtn", seconds=3.0, scroll=False, pad=4)
            cnt = (await pc.page.inner_text("#countPill")).strip()
            if not cnt.startswith("1건"):
                raise RuntimeError(f"신호가 없는 동안 PC 는 1건 그대로여야 합니다: {cnt}")
            await scan("s15.3")
        async with studio.paused():                                 # 남은 어긋남만 맞춘다(보통 0초)
            await phone.page.wait_for_function("document.querySelectorAll('.__dv_hl').length === 0", timeout=8000)
            w = sync.wait_for(2.7)
            studio.log(f"신호 잇기 전 시점: 요청 뒤 {sync.phase():.2f}초 (맞추려고 {w if w < sync.period() - 0.3 else 0:.2f}초 잘라 냄)")
            if w < sync.period() - 0.3:
                await asyncio.sleep(w)
        async with S.beat("s15_f3_offline.4"):                      # 신호가 잡히면 자동으로 보내고 PC 에도
            await asyncio.sleep(0.8)
            t_on = time.perf_counter()
            ph_on = sync.phase()
            await phone.context.set_offline(False)
            split("신호가 잡힘 · 자동 전송", focus="pc")
            await phone.page.wait_for_function("(document.getElementById('vToast').textContent || '').includes('모두 보냈습니다')", timeout=30000)
            st5 = await phone.page.evaluate(PHONE_STATE_JS)
            await pc_count(2)
            t_arr2 = time.perf_counter()
            await mark_arrival()
            studio.log(f"신호 이음(요청 {ph_on:.2f}초 뒤) → 휴대전화 {st5['hist']} · {st5['toast'][:30]!r} → PC 도착 {t_arr2 - t_on:.2f}초 뒤 · {await pc.page.inner_text('#syncMsg')}")
            await scan("s15.4")

        # ============================================================ s16 내보내기와 뒷정리
        async def click_download(sel: str, done_text: str):
            """단추를 누르는 모습은 찍고, 파일을 만드는 서버 처리 대기는 잘라 낸다(안내 글이 바뀐 화면부터 이어진다)."""
            cm = pc.page.expect_download(timeout=120000)
            info = await cm.__aenter__()
            try:
                await pc.click(sel, scroll=False, pause=0.1)
                await asyncio.sleep(0.3)
            finally:
                async with studio.paused():
                    await cm.__aexit__(None, None, None)
                    dl = await info.value
                    dest = studio.take_dir / "downloads" / (dl.suggested_filename or "download.bin")
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    await dl.save_as(str(dest))
                    studio.log(f"[pc] 내려받음: {dest.name} ({dest.stat().st_size:,} 바이트)")
                    await pc.page.wait_for_function("(t) => document.getElementById('exportMsg').textContent.includes(t)", arg=done_text, timeout=30000)
            return dest

        async with studio.paused():
            await pc.page.wait_for_function("document.querySelectorAll('.__dv_hl').length === 0", timeout=8000)
        async with S.beat("s16_f3_export.1"):                       # '4. 내보내기'에서 엑셀과 PDF
            studio.layout("pc")
            await asyncio.sleep(0.35)
            await pc.scroll_to("#exportCard", align="end", duration=0.8)
            xlsx = await click_download("#excelBtn", ".xlsx 을(를) 내려받았습니다")
            await asyncio.sleep(0.6)
            pdf = await click_download("#pdfBtn", ".pdf 을(를) 내려받았습니다")
            await asyncio.sleep(0.4)
            studio.log("내보내기 안내: " + (await pc.page.inner_text("#exportMsg")).strip())
            await scan("s16.1")
        async with S.beat("s16_f3_export.2"):                       # 끝나면 [양식 삭제]
            d0 = await pc.page.evaluate("""() => { const b = document.getElementById('deleteBtn').getBoundingClientRect(); return [b.right, b.top + b.height / 2 + scrollY]; }""")
            near = (d0[0] + 46, d0[1] - y_share + 20)                # 올라간 뒤 [양식 삭제] 오른쪽 아래 빈 곳 — 커서는 단추 밖에 둔다
            await asyncio.gather(pc.scroll_to(y_share, duration=0.8), pc.move_to(near, duration=0.8))
            await pc.highlight("#deleteBtn", seconds=2.5, scroll=False)
            await scan("s16.2")

        # ============================================================ s17 값이 채워진 현장조사표 PDF
        async with studio.paused():
            import fitz
            doc = fitz.open(str(pdf))
            try:
                texts = [pg.get_text() for pg in doc]
                idx = next((i for i, t in enumerate(texts) if "가온천 하류 습지" in t), 0)
                rect = doc[idx].rect
                top_row = [r for r in doc[idx].search_for("조사 방법")]
                top_tbl = [r for r in doc[idx].search_for("관찰 기록")]
                studio.log(f"PDF {len(doc)}쪽 · 첫 기록은 {idx + 1}쪽 · 쪽 크기 {rect.width:.0f}×{rect.height:.0f}pt · '조사 방법' y {[round(r.y1) for r in top_row]} · '관찰 기록' y {[round(r.y0) for r in top_tbl]}")
                studio.log("PDF 1쪽 글자: " + " / ".join(x.strip() for x in texts[idx].splitlines() if x.strip())[:420])
            finally:
                doc.close()
            png = studio.still_from_pdf(pdf, page=idx, dpi=190)
            from openpyxl import load_workbook
            wb = load_workbook(str(xlsx))
            ws = wb[wb.sheetnames[0]]
            studio.log(f"엑셀 {ws.dimensions} · 머리줄: " + " · ".join(str(c.value) for c in ws[1]))
            for r in ws.iter_rows(min_row=2, values_only=True):
                studio.log("   " + " | ".join("" if v is None else str(v) for v in r)[:300])
            wb.close()
        title = "받은 현장조사표 PDF · 기록마다 한 쪽"
        async with S.beat("s17_f3_pdf.1"):
            studio.layout("still", image=png, title=title)                      # 쪽 전체 2초
            await asyncio.sleep(2.0)
            studio.layout("still", image=png, zoom=(1.0, 1.9), pan=((0.5, 0.5), (0.5, PDF_PAN_Y)), seconds=1.5, title=title)   # 관찰 기록 표~현장 사진

        # ============================================================ 뒷정리 — 시험 양식 삭제 · 검사
        async with studio.paused():
            link_log = await pc.page.evaluate("window.__linkLog || []")
            bad_links = [x for x in link_log if x.strip(" |") and not x.startswith(FAKE_LINK)]
            studio.log(f"링크 칸에 보인 값 {len(link_log)}가지: {link_log} → 시연용 주소가 아닌 것 {len(bad_links)}개")
            studio.log(f"QR 요청 {len(qr_reqs)}회 · 바꿔친 응답 {len(qr_hits)}회 · 로컬 밖 요청 {len(outside)}건 {outside[:3]}")
            studio.log(f"노출 검사(DOM) {scans['n']}회 · 걸린 것 {len(leaks)}건")
            await delete_form(studio, form)
        S.summary()
        if leaks or bad_links or outside or len(qr_hits) != len(qr_reqs):
            raise RuntimeError(f"노출 검사 실패 — DOM {len(leaks)}건 · 링크 {len(bad_links)}건 · 로컬 밖 요청 {len(outside)}건 · QR {len(qr_hits)}/{len(qr_reqs)}")
    finally:
        if form.get("id") and not form.get("deleted"):               # 중간에 실패해도 시험 양식은 남기지 않는다
            try:
                await delete_form(studio, form)
            except Exception as e:  # noqa: BLE001
                studio.log(f"!! 시험 양식을 지우지 못했습니다: {type(e).__name__}: {e}")


PDF_PAN_Y = 0.525           # 확대(1.9배)했을 때 화면 가운데에 올 쪽의 세로 위치(0~1) — 보이는 범위 0.262~0.788:
                            # 관찰 기록 표 머리줄(0.268)~현장 사진 아래(0.783), '조사 방법'(0.225)은 밖


async def delete_form(studio, form: dict) -> None:
    """시험 양식을 도우미 API 로 지우고 양식 서버에서 404 가 되는지 확인한다."""
    if not form.get("id"):
        return
    st, d = await asyncio.to_thread(_http, "POST", f"{studio.base}/api/forms/{form['id']}/delete", {})
    gone = (await asyncio.to_thread(_http, "GET", f"{studio.forms_origin}/api/forms/{form['id']}?k={form['key']}", None, 15.0))[0]
    left = len(d.get("forms") or []) if st == 200 else "?"
    studio.log(f"시험 양식 삭제: 도우미 {st}(남은 양식 {left}개) · 양식 서버 {gone}")
    if st != 200 or gone != 404:
        raise RuntimeError(f"시험 양식이 지워지지 않았습니다: 도우미 {st} · 양식 서버 {gone}")
    form["deleted"] = True
