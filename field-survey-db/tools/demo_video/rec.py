# -*- coding: utf-8 -*-
"""녹화 라이브러리 — Studio(장면 하나의 녹화)와 Track(화면이 찍히는 쪽).

    async with Studio("s20_flow1", seed_template=False) as studio:
        pc = await studio.pc()                       # 1280×640 @1.5 → 1920×960 프레임
        async with studio.paused():
            await pc.goto("/pdf-designer")
        studio.caption("빈 양식 PDF 를 올리면 추출할 칸을 자동으로 잡아 줍니다")
        await pc.drop_file("#dropzone", studio.examples / "야생조류_현장조사표_빈양식.pdf")
        await studio.hold()

구조
  · 도우미(작업 화면 서버)는 별도 프로세스(tools.demo_video.helper) — 임시 작업 폴더의 data 만 쓴다.
  · 화면 프레임은 별도 프로세스(tools.demo_video.capture)가 브라우저 디버깅 포트에서 직접 받는다(이 프로세스가 바빠도 안 끊긴다).
  · 마우스 커서·누름 물결·터치 표시·파일 이름표·대화 상자는 화면에 그리지 않고 좌표·시각만 기록한다 → 합성(compose.py)이
    영상 위에 그린다(헤드리스 캡처에는 커서가 안 찍히고, 이렇게 해야 커서가 항상 매끄럽다).
  · 시계는 time.perf_counter 하나 — take 시작이 0 초. 자막·배치·구간(배속·잘라냄)·커서·프레임 시각이 모두 이 시계다.
자세한 사용법: tools/demo_video/README.md
"""
from __future__ import annotations

import asyncio
import inspect
import json
import math
import os
import random
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path

from .common import (EXAMPLES, FORMS_ORIGIN, PC_SCALE, PC_VIEW, PHONE_SCALE, PHONE_VIEW, PKG, ROOT, STATE, TAKES, WORK, ChildJob,
                     acquire_port, acquire_slot, bezier, check_id, ease, hangul_stages, is_hangul, lock_release, log, read_len,
                     read_time, require_local, utf8_console)
from core.net import http_open  # http·https 전용(file:// 등 열지 않음)

CHANNEL = "msedge"
CALLOUT = "#c2255c"
_INF = float("inf")


# ---------------------------------------------------------------- Playwright 호출을 가볍게
def speed_up_playwright() -> None:
    """Playwright(파이썬)는 API 를 부를 때마다 inspect.stack() 으로 호출 위치를 찾는데, 이 함수는 스택 프레임마다 파일을
    확인(os.stat)한다. 이 PC 에서는 그 확인이 가끔 수 ms 씩 걸려 호출 하나가 0.1~0.4초로 늘어진다(커서·입력이 굼떠진다).
    같은 정보를 파일 확인 없이 만드는 함수로 바꿔 끼운다 — Playwright 파일은 고치지 않고, 이 프로세스 안에서만."""
    def fast_stack(context: int = 0):
        f = sys._getframe(1)
        out = []
        while f is not None:
            out.append(inspect.FrameInfo(f, f.f_code.co_filename, f.f_lineno, f.f_code.co_name, None, None))
            f = f.f_back
        return out

    class _Inspect:
        stack = staticmethod(fast_stack)

        def __getattr__(self, name):
            return getattr(inspect, name)

    try:
        import playwright._impl._connection as c
        import playwright._impl._network as n
        import playwright._impl._sync_base as s
        for m in (c, n, s):
            if getattr(m, "inspect", None) is inspect:
                m.inspect = _Inspect()
    except Exception:  # noqa: BLE001 — 버전이 달라 못 바꿔도 녹화는 된다(조금 느릴 뿐)
        pass


def _http_ok(url: str, timeout: float = 3.0) -> int:
    try:
        with http_open(urllib.request.Request(url, headers={"User-Agent": "AutoData-demo"}), timeout=timeout) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except (urllib.error.URLError, OSError):
        return 0


class _Proc:
    """자식 프로세스 + 출력 줄 모으기."""

    def __init__(self, args: list[str], log_path: Path | None, job: ChildJob, stdin: bool = False):
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        self.p = subprocess.Popen(args, cwd=str(ROOT), env=env, stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        job.add(self.p)
        self.lines: list[str] = []
        self._cv = threading.Condition()
        self._log = open(log_path, "w", encoding="utf-8") if log_path else None
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        try:
            for line in self.p.stdout:
                with self._cv:
                    self.lines.append(line.rstrip("\n"))
                    self._cv.notify_all()
                if self._log:
                    self._log.write(line)
                    self._log.flush()
        except Exception:  # noqa: BLE001
            pass
        with self._cv:
            self.lines.append("\0EOF")
            self._cv.notify_all()
        if self._log:
            self._log.close()

    def wait_line(self, prefix: str, timeout: float) -> str | None:
        """prefix 로 시작하는 줄이 나올 때까지(스레드에서 부른다). 프로세스가 끝났거나 시간이 다 되면 None."""
        end = time.time() + timeout
        seen = 0
        with self._cv:
            while True:
                for line in self.lines[seen:]:
                    if line.startswith(prefix):
                        return line
                    if line == "\0EOF":
                        return None
                seen = len(self.lines)
                left = end - time.time()
                if left <= 0:
                    return None
                self._cv.wait(left)

    def send(self, text: str) -> None:
        try:
            self.p.stdin.write(text + "\n")
            self.p.stdin.flush()
        except (OSError, ValueError):
            pass

    def tail(self, n: int = 12) -> str:
        return "\n".join(x for x in self.lines[-n:] if x != "\0EOF")

    def stop(self, wait: float = 5.0) -> None:
        if self.p.poll() is None:
            try:
                self.p.terminate()
                self.p.wait(wait)
            except Exception:  # noqa: BLE001
                try:
                    self.p.kill()
                except Exception:  # noqa: BLE001
                    pass


_CARD_HTML = """<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>card</title><style>
@font-face{font-family:"Pretendard Variable";src:url("/static/fonts/PretendardVariable.woff2") format("woff2-variations");font-weight:45 920;font-display:block}
html,body{margin:0;height:100%;overflow:hidden}
body{color:#fff;font-family:"Pretendard Variable",Pretendard,"Segoe UI","Malgun Gothic",sans-serif;-webkit-font-smoothing:antialiased;
  font-feature-settings:"tnum";word-break:keep-all;overflow-wrap:break-word;background:#1e2126}
.stage{position:absolute;inset:0;display:flex;align-items:center;box-sizing:border-box;padding:40px 112px 0}
.dark{background:radial-gradient(980px 560px at 88% -12%,rgba(125,194,66,.26),transparent 62%),linear-gradient(160deg,#262b31 0%,#1e2126 58%,#181b1f 100%)}
.green{background:radial-gradient(900px 520px at 90% -10%,rgba(255,255,255,.16),transparent 60%),linear-gradient(160deg,#5da93c 0%,#3e8a2a 55%,#2f7020 100%)}
.brand{position:absolute;left:112px;top:52px;display:flex;align-items:center;gap:12px;font-weight:700;font-size:16.5px;color:rgba(255,255,255,.78);letter-spacing:-.01em}
.mark{width:38px;height:38px;border-radius:10px;background:#7dc242;display:flex;align-items:center;justify-content:center;font-weight:800;font-size:14px;color:#fff;letter-spacing:-.02em}
.green .mark{background:#1e2126}
.wrap{max-width:1010px}
.kicker{font-size:17px;font-weight:700;color:#a5dd6c;letter-spacing:.07em;margin-bottom:16px}
.green .kicker{color:#e3f6cf}
h1{font-size:54px;line-height:1.22;font-weight:800;letter-spacing:-.035em;margin:0 0 24px;white-space:pre-line}
h1.long{font-size:44px}
ul{list-style:none;margin:0;padding:0}
li{font-size:22.5px;line-height:1.5;color:rgba(255,255,255,.86);font-weight:500;margin:9px 0;padding-left:28px;position:relative;letter-spacing:-.012em}
li::before{content:"";position:absolute;left:2px;top:.6em;width:10px;height:10px;border-radius:3px;background:#7dc242}
.green li::before{background:#fff}
.foot{position:absolute;left:112px;bottom:40px;font-size:15px;color:rgba(255,255,255,.55);font-weight:500}
.in{opacity:0;transform:translateY(16px)}
.show .in{opacity:1;transform:none;transition:opacity .55s ease,transform .7s cubic-bezier(.2,.8,.2,1)}
</style></head><body><div class="stage dark" id="stage"></div><script>
window.setCard = (d) => {
  const s = document.getElementById('stage');
  s.className = 'stage ' + (d.theme === 'green' ? 'green' : 'dark');
  const esc = (t) => String(t).replace(/[&<>]/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
  let i = 0;
  const dl = () => `style="transition-delay:${(0.08 + 0.11 * i++).toFixed(2)}s"`;
  let h = `<div class="brand in" ${dl()}><div class="mark">AD</div><div>${esc(d.brand || '오토다타 AutoData')}</div></div><div class="wrap">`;
  if (d.kicker) h += `<div class="kicker in" ${dl()}>${esc(d.kicker)}</div>`;
  h += `<h1 class="in${String(d.title).length > 26 ? ' long' : ''}" ${dl()}>${esc(d.title)}</h1><ul>`;
  for (const l of d.lines || []) h += `<li class="in" ${dl()}>${esc(l)}</li>`;
  h += '</ul></div>';
  if (d.foot) h += `<div class="foot in" ${dl()}>${esc(d.foot)}</div>`;
  s.innerHTML = h;
  return document.fonts.ready.then(() => true);
};
window.showCard = () => new Promise((res) => requestAnimationFrame(() => requestAnimationFrame(() => {
  document.getElementById('stage').classList.add('show'); res(true); })));
</script></body></html>"""


class Track:
    """화면이 찍히는 쪽 하나(PC 작업 화면 · 휴대전화 · 카드). 조작은 사람처럼 — 커서가 움직이고, 멈췄다 누르고, 한 글자씩 친다."""

    def __init__(self, studio: "Studio", name: str, kind: str, view: tuple[int, int], scale: float):
        self.studio = studio
        self.name = name
        self.kind = kind                    # "pc" | "phone" | "card"
        self.view = tuple(view)             # CSS 픽셀(커서·좌표는 모두 이 단위)
        self.scale = scale                  # 프레임 픽셀 = CSS 픽셀 × scale
        self.browser = None
        self.context = None
        self.page = None
        self.cdp = None
        self.debug_port = 0
        self._cap: _Proc | None = None
        self.pos = (view[0] * 0.62, view[1] * 0.56)
        self.cur = {"start": list(self.pos), "vis": [[0.0, kind == "pc"]], "moves": [], "clicks": [], "taps": [], "carry": []}
        self.dialog_log: list[dict] = []
        self.dialogs = "accept"             # 대화 상자 기본 처리: "accept" | "dismiss"
        self.dialog_show = 1.4              # 대화 상자를 영상에 보여 주는 시간(초). 0 이면 바로 처리하고 안 보여 준다
        self._answers: list[tuple[str, bool, str | None]] = []
        self.rng = random.Random(f"{studio.id}:{name}")

    # ------------------------------------------------------------ 기본
    def __repr__(self) -> str:
        return f"<Track {self.name} {self.view[0]}x{self.view[1]}@{self.scale}>"

    def _now(self) -> float:
        return self.studio.now()

    def locate(self, target):
        """선택자 문자열(여럿이면 첫 번째) 또는 Playwright Locator → Locator."""
        if isinstance(target, str):
            return self.page.locator(target).first
        return target

    async def goto(self, url: str, wait: str = "load", timeout: float = 30000) -> None:
        """쪽 이동 — '/extract' 처럼 도우미 기준 상대 경로, 또는 로컬 주소(http://127.0.0.1:…) 전체."""
        if url.startswith("/"):
            url = self.studio.base + url
        require_local(url, "이동할 주소")
        await self.page.goto(url, wait_until=wait, timeout=timeout)

    async def wait_for(self, selector: str, state: str = "visible", timeout: float = 30000):
        return await self.page.wait_for_selector(selector, state=state, timeout=timeout)

    def answer(self, contains: str, text: str | None = None, accept: bool = True) -> None:
        """대화 상자(alert·confirm·prompt) 응답을 미리 정한다 — 메시지에 contains 가 들어 있으면 accept(확인/취소), prompt 는 text 입력."""
        self._answers.append((contains, accept, text))

    # ------------------------------------------------------------ 좌표
    async def _visible_info(self, loc) -> dict | None:
        try:
            return await loc.evaluate("el => window.__dv ? window.__dv.visibleRect(el) : null")
        except Exception:  # noqa: BLE001
            return None

    async def _ensure_visible(self, loc, align: str = "center") -> None:
        """요소가 화면 밖이거나 반쯤 가렸으면 부드럽게 스크롤해 보이게 한다."""
        await loc.wait_for(state="attached", timeout=30000)
        info = await self._visible_info(loc)
        if info is None:
            await loc.scroll_into_view_if_needed()
            return
        if info["w"] <= 0 or info["h"] <= 0:
            return
        cx, cy = info["x"] + info["w"] / 2, info["y"] + info["h"] / 2
        inside = (info["vx"] + 2 <= cx <= info["vx"] + info["vw"] - 2 and info["vy"] + 2 <= cy <= info["vy"] + info["vh"] - 2)
        shown = (info["vw"] * info["vh"]) / max(1.0, info["w"] * info["h"])
        fits = info["h"] <= info["ih"] - 60
        if inside and (shown >= 0.85 or not fits):
            return
        try:
            r = await loc.evaluate("(el, o) => window.__dv.scrollToEl(el, o)", {"align": align if fits else "start"})
            if r and r.get("moved", 0) > 1:
                await asyncio.sleep(0.18)
        except Exception:  # noqa: BLE001
            await loc.scroll_into_view_if_needed()

    async def point(self, target, at: tuple[float, float] | None = None) -> tuple[float, float]:
        """요소 안의 한 점(기본 한가운데, at=(가로 비율, 세로 비율))의 화면 좌표(CSS 픽셀)."""
        if isinstance(target, (tuple, list)) and len(target) == 2 and all(isinstance(v, (int, float)) for v in target):
            return float(target[0]), float(target[1])
        loc = self.locate(target)
        box = await loc.bounding_box()
        if not box or box["width"] <= 0 or box["height"] <= 0:
            raise RuntimeError(f"[{self.name}] 화면에 보이지 않는 요소입니다: {target!r}")
        fx, fy = at or (0.5, 0.5)
        return box["x"] + box["width"] * fx, box["y"] + box["height"] * fy

    # ------------------------------------------------------------ 커서
    def cursor_show(self) -> None:
        self.cur["vis"].append([self._now(), True])

    def cursor_hide(self) -> None:
        self.cur["vis"].append([self._now(), False])

    def cursor_at(self, x: float, y: float) -> None:
        """커서를 그 자리로 바로 옮긴다(움직임 없이)."""
        t = self._now()
        self.cur["moves"].append({"t0": t, "t1": t, "a": [x, y], "b": [x, y], "c": [x, y]})
        self.pos = (x, y)

    async def _glide(self, x: float, y: float, duration: float | None = None, real: bool = True) -> None:
        """커서를 지금 자리에서 (x, y) 로 — 살짝 휜 길을 가속·감속하며. 실제 마우스도 같은 길로 보낸다(hover 반응)."""
        x0, y0 = self.pos
        dist = math.hypot(x - x0, y - y0)
        if dist < 1.5:
            self.pos = (x, y)
            return
        if duration is None:
            duration = min(0.9, max(0.4, 0.3 + dist / 1500.0)) * self.rng.uniform(0.94, 1.06)
        bend = min(70.0, dist * self.rng.uniform(0.05, 0.13)) * self.rng.choice((-1, 1))
        nx, ny = -(y - y0) / dist, (x - x0) / dist
        c = [(x0 + x) / 2 + nx * bend, (y0 + y) / 2 + ny * bend]
        t0 = self._now()
        mv = {"t0": round(t0, 4), "t1": round(t0 + duration, 4), "a": [round(x0, 1), round(y0, 1)], "b": [round(x, 1), round(y, 1)],
              "c": [round(c[0], 1), round(c[1], 1)]}
        self.cur["moves"].append(mv)
        w, h = self.view
        mouse = self.page.mouse if (real and self.kind != "phone") else None
        while True:
            u = (self._now() - t0) / duration
            if u >= 1:
                break
            if mouse:
                px, py = bezier(mv["a"], mv["c"], mv["b"], ease(u))
                if 0 <= px <= w - 1 and 0 <= py <= h - 1:
                    try:
                        await mouse.move(px, py)
                    except Exception:  # noqa: BLE001 — 이동 중 쪽이 바뀌는 등: 표시만 이어 간다
                        mouse = None
                await asyncio.sleep(0.004)
            else:
                await asyncio.sleep(0.02)
        if mouse and 0 <= x <= w - 1 and 0 <= y <= h - 1:
            await mouse.move(x, y)
        self.pos = (x, y)

    async def move_to(self, target, duration: float | None = None, at: tuple[float, float] | None = None, scroll: bool = True) -> None:
        """커서를 요소(또는 (x, y) 좌표)로 옮긴다 — 0.4~0.9초, 거리에 따라."""
        if not (isinstance(target, (tuple, list)) and len(target) == 2 and isinstance(target[0], (int, float))):
            loc = self.locate(target)
            if scroll:
                await self._ensure_visible(loc)
        x, y = await self.point(target, at)
        await self._glide(x, y, duration)

    hover = move_to

    def _press_mark(self, x: float, y: float) -> None:
        self.cur["clicks"].append({"t": round(self._now(), 4), "x": round(x, 1), "y": round(y, 1)})

    async def click(self, target, at: tuple[float, float] | None = None, button: str = "left", double: bool = False,
                    modifiers: list[str] | None = None, scroll: bool = True, real: bool = True, pause: float = 0.22,
                    duration: float | None = None) -> None:
        """커서를 옮겨 → 잠깐 멈췄다 → 누른다(누름 물결 표시). 휴대전화 쪽에서는 tap 과 같다.
        real=False 면 누르는 모습만 보여 주고 실제로는 누르지 않는다(실제 동작은 track.page 로 직접)."""
        if self.kind == "phone":
            await self.tap(target, at=at, pause=pause)
            return
        is_point = isinstance(target, (tuple, list)) and len(target) == 2 and isinstance(target[0], (int, float))
        if not is_point:
            loc = self.locate(target)
            if scroll:
                await self._ensure_visible(loc)
            await loc.wait_for(state="visible", timeout=30000)
            if real:
                try:                                   # 누를 수 있는 상태(가려지지 않음·켜짐·멈춤)가 될 때까지
                    pos = None
                    if at:
                        b = await loc.bounding_box()
                        pos = {"x": b["width"] * at[0], "y": b["height"] * at[1]} if b else None
                    await loc.click(trial=True, timeout=4000, position=pos)
                except Exception as e:  # noqa: BLE001
                    self.studio.log(f"[{self.name}] 주의: {target!r} 가 가려졌거나 꺼져 있을 수 있습니다 — 좌표로 누릅니다 ({str(e).splitlines()[0][:80]})")
        x, y = await self.point(target, at)
        await self._glide(x, y, duration)
        await asyncio.sleep(self.rng.uniform(0.10, 0.17))
        mods = modifiers or []
        for m in mods:
            await self.page.keyboard.down(m)
        try:
            for n in range(2 if double else 1):
                self._press_mark(x, y)
                if real:
                    await self.page.mouse.down(button=button, click_count=n + 1)
                    await asyncio.sleep(0.06)
                    await self.page.mouse.up(button=button, click_count=n + 1)
                if double and n == 0:
                    await asyncio.sleep(0.09)
        finally:
            for m in reversed(mods):
                await self.page.keyboard.up(m)
        await asyncio.sleep(pause)

    async def drag(self, source, dest, at: tuple[float, float] | None = None, to_at: tuple[float, float] | None = None,
                   duration: float | None = None, hold: float = 0.15, modifiers: list[str] | None = None) -> None:
        """끌기 — source 에서 누른 채 dest 까지 옮겨 놓는다(둘 다 선택자 또는 (x, y))."""
        x0, y0 = await self.point(source, at)
        x1, y1 = await self.point(dest, to_at)
        await self._glide(x0, y0)
        await asyncio.sleep(0.12)
        mods = modifiers or []
        for m in mods:
            await self.page.keyboard.down(m)
        try:
            self._press_mark(x0, y0)
            await self.page.mouse.down()
            await asyncio.sleep(hold)
            await self._glide(x1, y1, duration or min(1.1, max(0.5, 0.35 + math.hypot(x1 - x0, y1 - y0) / 900.0)))
            await asyncio.sleep(hold)
            await self.page.mouse.up()
        finally:
            for m in reversed(mods):
                await self.page.keyboard.up(m)
        await asyncio.sleep(0.2)

    async def tap(self, target, at: tuple[float, float] | None = None, pause: float = 0.3) -> None:
        """터치 — 닿는 자리에 원을 표시하고 누른다(휴대전화 쪽). PC 쪽에서는 click 과 같다."""
        if self.kind != "phone":
            await self.click(target, at=at, pause=pause)
            return
        is_point = isinstance(target, (tuple, list)) and len(target) == 2 and isinstance(target[0], (int, float))
        if not is_point:
            loc = self.locate(target)
            await self._ensure_visible(loc)
            await loc.wait_for(state="visible", timeout=30000)
        x, y = await self.point(target, at)
        self.cur["taps"].append({"t": round(self._now(), 4), "x": round(x, 1), "y": round(y, 1)})
        self.pos = (x, y)
        await asyncio.sleep(0.14)                 # 원이 먼저 보이고 닿는다
        await self.page.touchscreen.tap(x, y)
        await asyncio.sleep(pause)

    # ------------------------------------------------------------ 글자 넣기
    async def type(self, target, text: str, cps: float = 11.0, clear: bool = False, ime: bool = True, enter: bool = False) -> None:
        """target 을 눌러(None 이면 지금 칸에) 한 글자씩 친다. cps = 초당 글자 수(영문·숫자 기준, 한글은 자모를 조합하므로
        한 글자에 2~3배 걸린다). ime=False 면 한글도 조합 과정 없이 한 글자씩 넣는다."""
        if target is not None:
            await self.click(target)
        if clear:
            await self.page.keyboard.press("Control+A")
            await self.page.keyboard.press("Delete")
            await asyncio.sleep(0.12)
        step = 1.0 / max(1.0, cps)
        for ch in text:
            if ch == "\n":
                await self.page.keyboard.press("Enter")
            elif ime and is_hangul(ch):
                for s in hangul_stages(ch):
                    await self.cdp.send("Input.imeSetComposition", {"text": s, "selectionStart": len(s), "selectionEnd": len(s)})
                    await asyncio.sleep(step * 0.8 * self.rng.uniform(0.75, 1.25))
                await self.cdp.send("Input.insertText", {"text": ch})
                await asyncio.sleep(step * 0.35)
                continue
            else:
                await self.page.keyboard.type(ch)
            await asyncio.sleep(step * (1.9 if ch == " " else 1.0) * self.rng.uniform(0.7, 1.3))
        if enter:
            await asyncio.sleep(0.15)
            await self.page.keyboard.press("Enter")
        await asyncio.sleep(0.15)

    async def press(self, key: str, pause: float = 0.15) -> None:
        """키 누르기 — 'Enter', 'Tab', 'Control+Z', 'Delete' …"""
        await self.page.keyboard.press(key)
        await asyncio.sleep(pause)

    async def select(self, target, label: str | None = None, value: str | None = None, index: int | None = None) -> None:
        """<select> 목록 고르기 — 목록이 펼쳐지고 커서가 선택지로 가서 누르는 모습을 보여 준 뒤 실제 값을 고른다.
        label(보이는 글자, 부분 일치 허용) · value · index 중 하나."""
        loc = self.locate(target)
        await self._ensure_visible(loc)
        await loc.wait_for(state="visible", timeout=30000)
        idx = await loc.evaluate("""(el, q) => { const o = [...el.options]; const tx = (x) => (x.label || x.text || '').trim();
            if (q.index != null) return q.index < o.length ? q.index : -1;
            if (q.value != null) return o.findIndex((x) => x.value === q.value);
            let i = o.findIndex((x) => tx(x) === q.label);
            if (i < 0) i = o.findIndex((x) => tx(x).includes(q.label));
            return i; }""", {"label": label, "value": value, "index": index})
        if idx is None or idx < 0:
            raise RuntimeError(f"[{self.name}] 목록 {target!r} 에 선택지가 없습니다: {label or value or index!r}")
        x, y = await self.point(loc, (0.5, 0.5))
        if self.kind == "phone":
            self.cur["taps"].append({"t": round(self._now(), 4), "x": round(x, 1), "y": round(y, 1)})
            await asyncio.sleep(0.2)
        else:
            await self._glide(x, y)
            await asyncio.sleep(0.12)
            self._press_mark(x, y)
        await loc.focus()
        await loc.evaluate("el => window.__dv.selectOpen(el)")
        await asyncio.sleep(0.45)
        r = await self.page.evaluate("i => window.__dv.selectReveal(i)", idx)
        await asyncio.sleep(0.3)
        ox, oy = r["x"] + min(r["w"] * 0.35, 70), r["y"] + r["h"] / 2
        if self.kind == "phone":
            await self.page.evaluate("i => window.__dv.selectHover(i)", idx)
            self.cur["taps"].append({"t": round(self._now(), 4), "x": round(ox, 1), "y": round(oy, 1)})
            await asyncio.sleep(0.3)
        else:
            await self._glide(ox, oy, real=False)
            await self.page.evaluate("i => window.__dv.selectHover(i)", idx)
            await asyncio.sleep(0.28)
            self._press_mark(ox, oy)
            await asyncio.sleep(0.1)
        await loc.select_option(index=idx)
        await self.page.evaluate("() => window.__dv.selectClose()")
        await asyncio.sleep(0.25)

    # ------------------------------------------------------------ 스크롤 · 강조
    async def scroll_to(self, target, align: str = "center", duration: float | None = None, container: str | None = None) -> None:
        """요소가 보이게 부드럽게 스크롤 — align: center | start | end | nearest. target 이 숫자면 쪽의 그 세로 위치(픽셀)로."""
        ms = None if duration is None else int(duration * 1000)
        if isinstance(target, (int, float)):
            await self.page.evaluate("""([y, ms, sel]) => { const sc = sel ? document.querySelector(sel) : (document.scrollingElement || document.documentElement);
                return window.__dv.scrollByAmount(0, y - sc.scrollTop, {ms, container: sc}); }""", [target, ms, container])
        else:
            loc = self.locate(target)
            await loc.wait_for(state="attached", timeout=30000)
            await loc.evaluate("""(el, o) => window.__dv.scrollToEl(el, {align: o.align, ms: o.ms,
                container: o.sel ? document.querySelector(o.sel) : null})""", {"align": align, "ms": ms, "sel": container})
        await asyncio.sleep(0.15)

    async def scroll_by(self, dy: float, dx: float = 0, duration: float | None = None, container: str | None = None) -> None:
        """지금 위치에서 dy(아래로 +) · dx 만큼 부드럽게 스크롤. container 는 스크롤 영역 선택자(없으면 쪽 전체)."""
        ms = None if duration is None else int(duration * 1000)
        await self.page.evaluate("""([dx, dy, ms, sel]) => window.__dv.scrollByAmount(dx, dy, {ms, container: sel ? document.querySelector(sel) : null})""",
                                 [dx, dy, ms, container])
        await asyncio.sleep(0.15)

    async def highlight(self, target, seconds: float = 2.5, label: str | None = None, color: str = CALLOUT, pad: int = 6,
                        dim: bool = False, wait: bool = False, scroll: bool = True) -> None:
        """요소 둘레에 강조 테두리를 seconds 초 동안(짧은 라벨도). dim=True 면 나머지를 살짝 어둡게. 기다리지 않고 바로 돌아온다
        (wait=True 면 사라질 때까지 기다린다). 쪽이 바뀌면 강조는 사라진다 — 새 쪽에서 다시 부른다."""
        loc = self.locate(target)
        if scroll:
            await self._ensure_visible(loc)
        await loc.evaluate("(el, o) => window.__dv.highlight(el, o)",
                           {"seconds": seconds, "label": label or "", "color": color, "pad": pad, "dim": dim})
        if wait:
            await asyncio.sleep(seconds + 0.3)

    async def clear_highlights(self) -> None:
        await self.page.evaluate("() => window.__dv && window.__dv.clearHighlights()")

    # ------------------------------------------------------------ 파일
    async def drop_file(self, target, files, input: str | None = None, hover: bool = True) -> None:  # noqa: A002
        """파일을 끌어다 놓는 모습(커서가 화면 밖에서 파일 이름표를 들고 들어와 target 에 놓는다) 뒤에 실제로 파일을 넣는다.
        input = 파일 입력 선택자(없으면 target 안의 input[type=file], target 이 입력이면 그것)."""
        if isinstance(files, (str, Path)):
            files = [files]
        paths = [str(Path(f)) for f in files]
        for p in paths:
            if not Path(p).exists():
                raise FileNotFoundError(p)
        loc = self.locate(target)
        await self._ensure_visible(loc)
        if input:
            inp = self.locate(input)
        elif await loc.evaluate("el => el.tagName === 'INPUT' && el.type === 'file'"):
            inp = loc
        else:
            inp = loc.locator("input[type=file]").first
            if await inp.count() == 0:
                raise RuntimeError(f"[{self.name}] {target!r} 안에 파일 입력이 없습니다 — input= 으로 알려 주세요")
        x, y = await self.point(loc)
        if self.kind != "phone":
            w, h = self.view
            ex = w + 90 if self.pos[0] >= w * 0.45 else -90
            ey = min(h - 70, max(70, self.pos[1] + 60))
            await self._glide(ex, ey, duration=0.5, real=False)       # 화면 밖(탐색기)으로
            await asyncio.sleep(0.45)
            label = Path(paths[0]).name + (f" 외 {len(paths) - 1}개" if len(paths) > 1 else "")
            carry = {"t0": round(self._now(), 4), "t1": None, "label": label, "n": len(paths)}
            self.cur["carry"].append(carry)
            await self._glide(x, y, duration=min(1.2, max(0.8, math.hypot(x - ex, y - ey) / 900.0)))
            if hover:
                try:
                    await loc.dispatch_event("dragenter")
                    await loc.dispatch_event("dragover")
                except Exception:  # noqa: BLE001
                    pass
            await asyncio.sleep(0.4)
            carry["t1"] = round(self._now(), 4)
            if hover:
                try:
                    await loc.dispatch_event("dragleave")
                except Exception:  # noqa: BLE001
                    pass
        await inp.set_input_files(paths)
        await asyncio.sleep(0.25)

    async def download(self, target, timeout: float = 120000, **click_opts) -> Path:
        """target 을 눌러 내려받는 파일을 take 폴더의 downloads/ 에 저장하고 그 경로를 돌려준다."""
        async with self.page.expect_download(timeout=timeout) as info:
            await self.click(target, **click_opts)
        dl = await info.value
        dest = self.studio.take_dir / "downloads" / (dl.suggested_filename or "download.bin")
        dest.parent.mkdir(parents=True, exist_ok=True)
        await dl.save_as(str(dest))
        self.studio.log(f"[{self.name}] 내려받음: {dest.name} ({dest.stat().st_size:,} 바이트)")
        return dest

    # ------------------------------------------------------------ 대화 상자
    def _on_dialog(self, dialog) -> None:
        asyncio.ensure_future(self._handle_dialog(dialog))

    async def _handle_dialog(self, dialog) -> None:
        st = self.studio
        accept, value = self.dialogs != "dismiss", dialog.default_value
        for pat, acc, val in self._answers:
            if pat in (dialog.message or ""):
                accept, value = acc, (val if val is not None else value)
                break
        rec = {"t0": round(st.now(), 4), "t1": None, "type": dialog.type, "message": dialog.message,
               "value": value if dialog.type == "prompt" else None, "accept": accept}
        show = self.dialog_show if (dialog.type != "beforeunload" and st.speed() > 0) else 0.0
        if show > 0:
            self.dialog_log.append(rec)
        st.log(f"[{self.name}] 대화 상자({dialog.type}): {dialog.message!r} → {'확인' if accept else '취소'}"
               + (f" (입력: {value!r})" if dialog.type == "prompt" and accept else ""))
        if show > 0:
            await asyncio.sleep(show)
        try:
            if accept:
                await (dialog.accept(value or "") if dialog.type == "prompt" else dialog.accept())
            else:
                await dialog.dismiss()
        except Exception:  # noqa: BLE001
            pass
        rec["t1"] = round(st.now(), 4)

    # ------------------------------------------------------------ 내부: 쪽 붙이기 · 프레임 받기
    async def _attach(self, page) -> None:
        self.page = page
        page.on("dialog", self._on_dialog)
        self.cdp = await self.context.new_cdp_session(page)
        info = await self.cdp.send("Target.getTargetInfo")
        self._target = info["targetInfo"]["targetId"]

    async def use_page(self, page) -> None:
        """이 쪽이 찍는 대상을 같은 창의 다른 쪽(새 탭·팝업)으로 바꾼다. 이후 조작도 그 쪽에 한다."""
        await self._attach(page)
        if self._cap:
            self._cap.send(f"target {self._target}")
            await asyncio.sleep(0.3)

    async def _start_capture(self) -> None:
        st = self.studio
        # 카드는 그러데이션 바탕이라 PNG 가 한 장에 0.8MB 나 된다 → JPEG(품질 95)로 받는다. 정지 화면은 어느 쪽이든 PNG 한 장.
        fmt = ["--format", "jpeg", "--quality", "95"] if self.kind == "card" else ["--format", st.frame_format]
        args = [sys.executable, "-m", "tools.demo_video.capture", "--port", str(self.debug_port), "--target", self._target,
                "--out", str(st.take_dir), "--name", self.name, "--t0", repr(st._t0), *fmt]
        self._cap = _Proc(args, None, st._job, stdin=True)
        line = await asyncio.to_thread(self._cap.wait_line, "READY", 90.0)   # PC 가 바쁘면 파이썬이 뜨는 데만 20초 넘게 걸린다
        if line is None:
            raise RuntimeError(f"[{self.name}] 프레임 받는 프로세스가 뜨지 않았습니다:\n{self._cap.tail()}")
        self._cap.send(f"gap {st._gap()}")

    async def _stop_capture(self) -> str:
        if not self._cap:
            return ""
        self._cap.send("stop")
        line = await asyncio.to_thread(self._cap.wait_line, "DONE", 9.0)
        self._cap.stop(2.0)
        return line or f"(끝 신호 없음) {self._cap.tail(3)}"


class Studio:
    """장면 하나의 녹화(take). async with 로 쓴다 — 끝나면(예외가 나도) 브라우저·도우미·프레임 프로세스·잠금을 정리한다."""

    def __init__(self, scene_id: str, state_in: str | None = None, seed_template: bool = False, frame_format: str = "png",
                 slot_wait: float = 3600.0, keep_work: bool = False):
        self.id = check_id(scene_id, "장면 id")
        self.state_in = check_id(state_in, "상태 이름") if state_in else None
        self.seed_template = seed_template
        self.frame_format = frame_format
        self.slot_wait = slot_wait
        self.keep_work = keep_work
        self.forms_origin = require_local(FORMS_ORIGIN, "양식 서버")
        self.examples = EXAMPLES
        self.take_dir = TAKES / self.id
        self.work = WORK / self.id
        self.home = self.work / "home"
        self.base = ""
        self.tracks: dict[str, Track] = {}
        self.events: list[dict] = []
        self.marks: list[list] = []
        self._segs: list[list[float]] = [[0.0, 1.0]]
        self._pause = 0
        self._fast: list[float] = []
        self._t0 = time.perf_counter()
        self._cap_t = None              # 지금 자막이 표시된 시각(출력 시간 기준)
        self._cap_text = None
        self._layout: dict = {"kind": "pc"}
        self._state_out: str | None = None
        self._locks: list[Path] = []
        self._job = ChildJob()
        self._helper: _Proc | None = None
        self._pw = None
        self._browsers: list = []
        self._still_n = 0
        self._log: list[str] = []
        self._ended = None
        self.failed: str | None = None

    # ------------------------------------------------------------ 시계 · 구간
    def now(self) -> float:
        """take 시작부터 흐른 시간(초) — 기준 시계(time.perf_counter)."""
        return time.perf_counter() - self._t0

    def speed(self) -> float:
        """지금 구간의 배속(0 = 잘라 내는 중)."""
        return 0.0 if self._pause > 0 else (self._fast[-1] if self._fast else 1.0)

    def _gap(self) -> str:
        """프레임 저장 간격 — 보통 속도에서는 초당 60장 남짓까지만(화면이 120Hz 면 프레임이 두 배로 온다), 배속 구간은 그만큼 성기게,
        잘라 내는 구간은 마지막 한 장만."""
        s = self.speed()
        return "inf" if s == 0 else f"{max(1.0, s) / 80.0:.4f}"

    def _seg_update(self) -> None:
        s = self.speed()
        if s != self._segs[-1][1]:
            self._segs.append([round(self.now(), 4), s])
            for tr in self.tracks.values():
                if tr._cap:
                    tr._cap.send(f"gap {self._gap()}")

    def out_now(self) -> float:
        """지금까지의 영상 길이(초) — 잘라 낸 구간은 빼고, 배속 구간은 줄여서."""
        t, total = self.now(), 0.0
        for i, (a, sp) in enumerate(self._segs):
            b = self._segs[i + 1][0] if i + 1 < len(self._segs) else t
            if sp > 0:
                total += max(0.0, b - a) / sp
        return total

    @asynccontextmanager
    async def paused(self):
        """이 구간은 영상에서 잘라 낸다(준비 동작). 구간이 끝난 순간의 화면부터 이어진다."""
        self._pause += 1
        self._seg_update()
        try:
            yield
        finally:
            self._pause -= 1
            self._seg_update()

    @asynccontextmanager
    async def fast(self, n: float = 4):
        """이 구간은 n 배속으로 줄이고 화면 오른쪽 위에 '▶▶ n배속' 을 표시한다(긴 처리 대기를 정직하게 줄이기)."""
        self._fast.append(float(n))
        self._seg_update()
        try:
            yield
        finally:
            self._fast.pop()
            self._seg_update()

    async def wait(self, seconds: float) -> None:
        """그냥 기다린다(실제 시간)."""
        await asyncio.sleep(max(0.0, seconds))

    # ------------------------------------------------------------ 자막 · 단계 · 표지 · 배치
    def log(self, *a) -> None:
        msg = " ".join(str(x) for x in a)
        self._log.append(f"{self.now():7.2f} {msg}")
        log(f"[{self.id} {self.now():6.1f}s] {msg}")

    def caption(self, text: str | None, say: str | None = None) -> None:
        """지금부터 자막을 바꾼다(최대 2줄, '\\n' 으로 줄바꿈). None 이면 지운다. 기다리지 않는다 — 읽을 시간은 hold() 로.
        say = 내레이션이 읽을 문장(자막과 다르게 읽을 때만) — 합성 뒤 자막 시각표(<영상>.events.json)에 함께 적힌다."""
        text = (text or "").strip() or None
        ev = {"t": round(self.now(), 4), "type": "caption", "text": text}
        if text and say:
            ev["say"] = say
        self.events.append(ev)
        self._cap_text, self._cap_t = text, self.out_now()
        if text:
            self.log("자막:", text.replace("\n", " / "))

    async def hold(self, extra: float = 0.0, at_least: float | None = None) -> None:
        """지금 자막이 표시된 뒤로 읽는 시간 max(2.5초, 글자 수÷7초)이 찰 때까지 기다린다(+extra 초).
        자막을 띄운 뒤에 한 조작 시간은 이미 읽은 시간으로 친다. 잘라 내는 구간 안에서는 기다리지 않는다.
        at_least = 이 자막을 적어도 이만큼(초) 띄워 둔다 — 내레이션 길이에 맞출 때(예: nar.duration(자막) + 0.3)."""
        need = max(read_time(self._cap_text) if self._cap_text else 0.0, at_least or 0.0) + extra
        start = self._cap_t if self._cap_text else self.out_now()
        while True:
            left = need - (self.out_now() - start)
            sp = self.speed()
            if left <= 0 or sp == 0:
                return
            await asyncio.sleep(min(left * sp, 0.25))

    def chip(self, text: str | None) -> None:
        """자막 띠 왼쪽에 계속 떠 있는 현재 단계 표시(예: '흐름 1 · 템플릿 만들기'). None 이면 지운다."""
        self.events.append({"t": round(self.now(), 4), "type": "chip", "text": (text or "").strip() or None})

    def mark(self, name: str) -> None:
        """표지 — 검수할 때 info 에 시각이 찍힌다."""
        self.marks.append([round(self.now(), 4), name])

    def layout(self, kind: str, **opts) -> None:
        """이 시각부터 화면 배치를 바꾼다(0.3초 교차 전환).
          "pc"     PC 화면 전체.                                옵션: track="pc"
          "split"  왼쪽 휴대전화(기기 테두리) + 오른쪽 PC(축소). 옵션: phone_label · pc_label · focus("phone"|"pc")
          "phone"  휴대전화를 크게 + 옆에 설명 글.               옵션: title · lines=[…] · side("left"|"right")
          "still"  그림 파일을 화면에 맞춰.                      옵션: image(필수) · zoom(끝 배율 또는 (처음, 끝)) ·
                   pan=((x0, y0), (x1, y1)) 0~1 · seconds(움직이는 시간) · fit("contain"|"cover"|"width") · title · bg
        """
        if kind not in ("pc", "split", "phone", "still"):
            raise ValueError(f"모르는 배치: {kind}")
        ev = {"kind": kind}
        if kind == "still":
            src = opts.pop("image", None)
            if not src or not Path(src).exists():
                raise FileNotFoundError(f"still 배치에는 image=그림 파일이 필요합니다: {src}")
            from PIL import Image
            self._still_n += 1
            rel = f"stills/still_{self._still_n:03d}.png"
            dst = self.take_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            Image.open(str(src)).convert("RGB").save(str(dst))
            ev["image"] = rel
        ev.update({k: v for k, v in opts.items() if v is not None})
        self._push_layout(ev)

    def _push_layout(self, fields: dict) -> None:
        self.events.append({"t": round(self.now(), 4), "type": "layout", **fields})
        self._layout = dict(fields)

    async def card(self, title: str, lines: list[str] | None = None, seconds: float | None = None, kicker: str | None = None,
                   theme: str = "dark", foot: str | None = None, prepare=None) -> None:
        """제목·요약 카드를 화면 가득 보여 준다(앱과 같은 글꼴·색, 가벼운 등장 효과). 흐름 제목·도입·마무리에.
        seconds 를 안 주면 글자 수로 읽는 시간을 정한다(최소 3초). prepare 에 코루틴(예: pc.goto("/entry"))을 주면 카드가
        떠 있는 동안 그 일을 하고, 그 일이 끝나야 카드가 내려간다 — 쪽을 미리 열어 두기 좋다. 끝나면 이전 배치로 돌아간다."""
        lines = list(lines or [])
        tr = await self._card_track()
        prev = dict(self._layout)
        if prev.get("kind") == "card":
            prev = {"kind": "pc"}
        async with self.paused():
            await tr.page.evaluate("d => window.setCard(d)", {"title": title, "lines": lines, "kicker": kicker, "theme": theme, "foot": foot})
            await asyncio.sleep(0.25)
        self._push_layout({"kind": "card", "track": tr.name})
        start = self.out_now()
        task = asyncio.ensure_future(prepare) if prepare is not None else None
        try:
            await asyncio.sleep(0.2)
            await tr.page.evaluate("() => window.showCard()")
            need = seconds if seconds is not None else max(3.0, 1.0 + read_len(title + "".join(lines)) / 7.0)
            while True:
                left = need - (self.out_now() - start)
                sp = self.speed()
                if left <= 0 or sp == 0:
                    break
                await asyncio.sleep(min(left * sp, 0.25))
            if task is not None:
                await task
        finally:
            if task is not None and not task.done():
                task.cancel()
        self._push_layout(prev)

    # ------------------------------------------------------------ 쪽(트랙) 열기
    async def _launch(self, scale: float) -> tuple[object, int]:
        port, lock = acquire_port(f"{self.id} browser")
        self._locks.append(lock)
        browser = await self._pw.chromium.launch(channel=CHANNEL, headless=True, args=[
            f"--force-device-scale-factor={scale:g}", f"--remote-debugging-port={port}", "--remote-debugging-address=127.0.0.1"])
        self._browsers.append(browser)
        return browser, port

    async def pc(self, name: str = "pc", viewport: tuple[int, int] = PC_VIEW, scale: float = PC_SCALE) -> Track:
        """PC 작업 화면 쪽(1280×640 CSS 픽셀 @1.5 → 1920×960 프레임). 처음 부를 때 브라우저를 띄운다(그 시간은 잘라 낸다)."""
        if name in self.tracks:
            return self.tracks[name]
        async with self.paused():
            tr = Track(self, name, "pc", viewport, scale)
            tr.browser, tr.debug_port = await self._launch(scale)
            tr.context = await tr.browser.new_context(viewport={"width": viewport[0], "height": viewport[1]}, device_scale_factor=scale,
                                                      locale="ko-KR", timezone_id="Asia/Seoul", bypass_csp=True, accept_downloads=True)
            await tr.context.add_init_script(path=str(PKG / "page_tools.js"))
            await tr._attach(await tr.context.new_page())
            await tr._start_capture()
            self.tracks[name] = tr
        return tr

    async def phone(self, name: str = "phone", viewport: tuple[int, int] = PHONE_VIEW, scale: float = PHONE_SCALE,
                    geolocation: tuple[float, float] | None = None, user_agent: str | None = None) -> Track:
        """휴대전화 쪽(390×844 @2 → 780×1688 프레임, 터치). geolocation=(위도, 경도)를 주면 위치 권한을 허용한다."""
        if name in self.tracks:
            return self.tracks[name]
        async with self.paused():
            tr = Track(self, name, "phone", viewport, scale)
            tr.browser, tr.debug_port = await self._launch(scale)
            kw = dict(viewport={"width": viewport[0], "height": viewport[1]}, device_scale_factor=scale, is_mobile=True, has_touch=True,
                      locale="ko-KR", timezone_id="Asia/Seoul", bypass_csp=True)
            if geolocation:
                kw.update(geolocation={"latitude": geolocation[0], "longitude": geolocation[1]}, permissions=["geolocation"])
            if user_agent:
                kw["user_agent"] = user_agent
            tr.context = await tr.browser.new_context(**kw)
            await tr.context.add_init_script(path=str(PKG / "page_tools.js"))
            await tr._attach(await tr.context.new_page())
            await tr._start_capture()
            self.tracks[name] = tr
        return tr

    async def _card_track(self) -> Track:
        if "card" in self.tracks:
            return self.tracks["card"]
        pc = await self.pc()
        async with self.paused():
            tr = Track(self, "card", "card", pc.view, pc.scale)
            tr.browser, tr.debug_port, tr.context = pc.browser, pc.debug_port, pc.context
            page = await pc.context.new_page()

            async def serve(route):
                await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=_CARD_HTML)

            await page.route("**/__dv_card__", serve)
            await page.goto(self.base + "/__dv_card__")
            await page.evaluate("() => document.fonts.load('800 54px \"Pretendard Variable\"').then(() => document.fonts.ready).then(() => true)")
            await tr._attach(page)
            await tr._start_capture()
            self.tracks["card"] = tr
        return tr

    # ------------------------------------------------------------ 그림 만들기(내려받은 PDF·엑셀 → PNG)
    def still_from_pdf(self, pdf, page: int = 0, dpi: int = 150) -> Path:
        """PDF 한 쪽을 PNG 로(still 배치에 쓴다)."""
        from .stills import pdf_to_png
        self._still_n += 1
        return pdf_to_png(pdf, self.take_dir / "stills" / f"src_{self._still_n:03d}.png", page=page, dpi=dpi)

    def still_from_xlsx(self, xlsx, sheet: str | int | None = None, max_rows: int = 28, max_cols: int = 12, title: str | None = None) -> Path:
        """엑셀 시트를 표 그림(PNG)으로(still 배치에 쓴다)."""
        from .stills import xlsx_to_png
        self._still_n += 1
        return xlsx_to_png(xlsx, self.take_dir / "stills" / f"src_{self._still_n:03d}.png", sheet=sheet, max_rows=max_rows,
                           max_cols=max_cols, title=title)

    # ------------------------------------------------------------ 상태 이어받기
    def save_state(self, name: str) -> None:
        """장면이 (예외 없이) 끝나면 도우미 data 폴더를 build/demo_video/state/<name>/ 에 저장한다 — 다음 장면이 state_in 으로 이어받는다."""
        self._state_out = check_id(name, "상태 이름")

    # ------------------------------------------------------------ 시작 · 끝
    async def __aenter__(self) -> "Studio":
        utf8_console()
        speed_up_playwright()
        try:
            slot = await asyncio.to_thread(acquire_slot, self.id, self.slot_wait)
            self._locks.append(slot)
            for d in (self.take_dir, self.work):
                if d.exists():
                    shutil.rmtree(d, ignore_errors=True)
            self.take_dir.mkdir(parents=True, exist_ok=True)
            (self.home / "data").mkdir(parents=True, exist_ok=True)
            if self.state_in:
                src = STATE / self.state_in / "data"
                if not src.is_dir():
                    raise FileNotFoundError(f"이어받을 상태가 없습니다: {src} — 그 상태를 만드는 장면을 먼저 녹화하세요.")
                shutil.copytree(src, self.home / "data", dirs_exist_ok=True)
            await self._start_helper()
            if _http_ok(self.forms_origin + "/api/forms/abcdefghij?k=x") != 404:
                log(f"[{self.id}] 주의: 양식 서버({self.forms_origin})가 응답하지 않습니다 — 디지털 입력 양식 장면은 실패합니다.")
            from playwright.async_api import async_playwright
            self._pw = await async_playwright().start()
            self._t0 = time.perf_counter()
            self._segs = [[0.0, 1.0]]
            log(f"[{self.id}] 녹화 시작 — 도우미 {self.base} · take {self.take_dir}")
            return self
        except BaseException:
            await self._cleanup(ok=False)
            raise

    async def _start_helper(self) -> None:
        last = ""
        skip: set[int] = set()
        for _ in range(4):
            port, lock = acquire_port(f"{self.id} helper", skip)
            self._locks.append(lock)
            args = [sys.executable, "-m", "tools.demo_video.helper", "--home", str(self.home), "--port", str(port), "--parent", str(os.getpid())]
            if self.seed_template:
                args.append("--seed-template")
            proc = _Proc(args, self.take_dir / "helper.log", self._job)
            ok = False
            for _ in range(480):                      # 최대 2분(처음 띄울 때 모듈을 읽느라 걸린다)
                await asyncio.sleep(0.25)
                if proc.p.poll() is not None:
                    break
                if _http_ok(f"http://127.0.0.1:{port}/health", 2.0) == 200:
                    ok = True
                    break
            if ok:
                self._helper, self.base = proc, f"http://127.0.0.1:{port}"
                return
            last = proc.tail()
            proc.stop()
            skip.add(port)
        raise RuntimeError("도우미가 뜨지 않았습니다:\n" + last)

    async def __aexit__(self, et, ev, tb) -> bool:
        self._ended = self.now()
        if et is not None:
            self.failed = "".join(traceback.format_exception_only(et, ev)).strip()
            log(f"[{self.id}] 장면 실패: {self.failed}")
        await self._cleanup(ok=et is None)
        return False

    async def _cleanup(self, ok: bool) -> None:
        cap_notes = {}
        for tr in self.tracks.values():                 # 1) 프레임 받기 끝(마지막 정지 화면까지)
            try:
                cap_notes[tr.name] = await tr._stop_capture()
            except Exception as e:  # noqa: BLE001
                cap_notes[tr.name] = f"오류: {e}"
        for b in self._browsers:                        # 2) 브라우저
            try:
                await asyncio.wait_for(b.close(), 10)
            except Exception:  # noqa: BLE001
                pass
        self._browsers.clear()
        if self._pw:
            try:
                await asyncio.wait_for(self._pw.stop(), 10)
            except Exception:  # noqa: BLE001
                pass
            self._pw = None
        if self._helper:                                # 3) 도우미(자기가 띄운 PID 만)
            self._helper.stop()
            self._helper = None
        try:
            if ok and self._state_out:                  # 4) 상태 저장
                dst = STATE / self._state_out
                if dst.exists():
                    shutil.rmtree(dst, ignore_errors=True)
                shutil.copytree(self.home / "data", dst / "data")
                (dst / "state.json").write_text(json.dumps({"scene": self.id, "at": time.strftime("%Y-%m-%d %H:%M:%S")}), encoding="utf-8")
                log(f"[{self.id}] 상태 저장: {dst}")
            if self.take_dir.exists() and self._ended is not None:
                self._write_take(cap_notes)             # 5) take.json
        finally:
            for p in self._locks:                       # 6) 잠금
                lock_release(p)
            self._locks.clear()
            if ok and not self.keep_work:
                shutil.rmtree(self.work, ignore_errors=True)

    def _write_take(self, cap_notes: dict) -> None:
        end = round(self._ended, 4)
        tracks = {}
        for tr in self.tracks.values():
            tracks[tr.name] = {"kind": tr.kind, "view": list(tr.view), "scale": tr.scale,
                               "w": int(round(tr.view[0] * tr.scale)), "h": int(round(tr.view[1] * tr.scale)),
                               "bin": f"{tr.name}.bin", "idx": f"{tr.name}.idx", "format": self.frame_format,
                               "cursor": tr.cur, "dialogs": tr.dialog_log, "capture": cap_notes.get(tr.name, "")}
        take = {"version": 1, "id": self.id, "created": time.strftime("%Y-%m-%d %H:%M:%S"), "duration": end,
                "out_duration": round(self.out_now() if self._ended is None else self._out_at(end), 4),
                "failed": self.failed, "segments": self._segs, "events": self.events, "marks": self.marks, "tracks": tracks,
                "state_in": self.state_in, "state_out": self._state_out, "log": self._log}
        (self.take_dir / "take.json").write_text(json.dumps(take, ensure_ascii=False, indent=1), encoding="utf-8")
        log(f"[{self.id}] 녹화 끝 — 원본 {end:.1f}초 → 영상 {take['out_duration']:.1f}초 · "
            + " · ".join(f"{n}: {v}" for n, v in cap_notes.items()))

    def _out_at(self, t: float) -> float:
        total = 0.0
        for i, (a, sp) in enumerate(self._segs):
            b = min(t, self._segs[i + 1][0]) if i + 1 < len(self._segs) else t
            if sp > 0 and b > a:
                total += (b - a) / sp
        return total
