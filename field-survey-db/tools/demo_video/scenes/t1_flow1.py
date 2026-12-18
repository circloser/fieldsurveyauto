# -*- coding: utf-8 -*-
"""take t1 — 도입 카드 → 시작 화면 → 흐름 1(템플릿 만들기).   구성안 s01 ~ s06 (자막 18개, 합계 약 96.6초)

    PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tools/demo_video/make_demo.py --scenes t1_flow1 --preview

  s01  도입 카드 3단계 — 같은 카드 위에서 글만 바꾼다(카드 → PC → 카드로 깜빡이지 않게). 떠 있는 동안 화면 밖에서 시작 화면을 연다
  s02  시작 화면(정지)                      s03  흐름 카드 1(초록)
  s04  [1. 템플릿 디자이너] → 빈 양식 놓기 → 자동 박스 16개를 강조로 짚기
  s05  자동 결과의 세 곳을 사람이 고치기(조작 11개)
  s06  이름을 적고 [템플릿 저장] → 저장된 템플릿을 확인한 뒤 상태 'tpl' 로 넘긴다(t2 · t3 가 이어받는다)

지키는 것(구성안 recording_notes 의 디자이너 수칙)
  · 녹화 전에 도우미를 데운다(/api/pdf/ai_status · /api/env_status) — 안 그러면 AI 단추 글자가 도중에 바뀐다.
  · 양식을 올린 뒤 작업 화면 위쪽 +6px 자리로 내리고 저장까지 창을 스크롤하지 않는다 — 그래서 작업 화면 안의 조작은 모두
    좌표로 한다(도구의 click·highlight 가 스스로 스크롤하지 않게). 양식 위의 자리는 pt → 화면 좌표를 그때그때 계산한다.
  · 박스는 꼬리표를 피한 점을 누르고(누르기 전에 그 점에 무엇이 있는지 확인), 이름 칸·유형 단추는 #boxList .box-item.primary 로 찾는다.
  · 끝나기 전에 저장된 템플릿(17개 · 이름 · 유형)을 확인하고, 다르면 예외를 내 상태가 저장되지 않게 한다.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
import urllib.request
from pathlib import Path

from tools.demo_video.script import Script
from core.net import http_open  # http·https 전용(file:// 등 열지 않음)

EDU = os.environ.get("AUTODATA_EDU") == "1"                      # 교육 영상판: 공모전 도입 카드를 빼고 표지를 '파트'로

STATE_OUT = "tpl"                      # 이 take 가 저장한 템플릿을 t2 · t3 가 이어받는다 (예제 템플릿은 미리 넣지 않는다)

TEMPLATE = "야생조류 현장 조사표"
BLANK = "야생조류_현장조사표_빈양식.pdf"
AUTO = ["제목", "조사지역", "조사일자", "조사자", "날씨", "시작 시각", "종료 시각", "조사 방법", "칸", "표", "특이사항", "칸",
        "사진 설명", "사진 설명", "조사 기관", "확인자"]                       # 올리자마자 자동으로 생기는 박스 16개(순서대로)
EXPECT = ("제목[title] 조사지역 조사일자 조사자 날씨 시작 시각 종료 시각 도보[check] 차량[check] 선박[check] 기타 "
          "관찰기록[table] 특이사항 현장사진[image] 사진 설명 조사 기관 확인자")   # 저장돼야 하는 17개(이름[유형], 일반은 유형 생략)

# ---- 카드 글(구성안 card_texts 그대로)
CARD_A1 = {"kicker": "지금까지", "title": "조사표 수천 장을\n사람이 엑셀로 옮겨 적습니다",
           "lines": ["종이에 쓰고 사무실에서 다시 입력 — 오타·누락", "조사자료는 외부 AI 에 통째로 보내기 어렵습니다"]}   # 둘째 줄은 2단계에서 띄운다
CARD_A3 = {"kicker": "오토다타는", "title": "조사표를 엑셀 DB 로,\n휴대전화 입력 양식으로",
           "lines": ["종이·한글(hwp·hwpx)·PDF·스캔본 → 엑셀 DB", "같은 조사표 → 휴대전화 입력 양식 → 실시간으로 모음"],
           "foot": "출품 기관 국립생태원 · 화면의 조사표·이름·수치는 모두 가상의 예제입니다"}
CARD_B1 = {"kicker": "흐름 1", "title": "템플릿 만들기", "lines": ["[1. 템플릿 디자이너] · 예제 폴더의 빈 양식 PDF"]}
if EDU:
    CARD_B1 = {"kicker": "파트 1 · ①", "title": "템플릿 만들기", "lines": ["[1. 템플릿 디자이너] · 빈 양식 PDF 한 장"]}

# ---- 양식(595×842pt) 위의 자리 — 화면 조사(map_designer/flow_designer.py)에서 검증한 점들
PT_METHOD = (300, 180)                 # 도보~선박을 한 칸으로 덮은 긴 박스 '조사 방법'
PT_ETC = (490, 180)                    # 기타 옆 값 칸(꼬리표 '칸')
PT_TABLE = (300, 300)                  # 관찰 기록 표(꼬리표 '표 · 줄마다 한 행 …')
PT_PHOTO = (190, 560)                  # 큰 사진 칸(꼬리표 '칸')
PT_PHOTO_HEAD = (480, 476)             # '사진 설명' 머리글 칸을 덮은 얇은 박스
PT_AREA = (235, 106)                   # '조사지역' 값 칸
CHECKS = [("도보", 142, 200), ("차량", 232, 290), ("선박", 322, 380)]   # (이름, 왼쪽, 오른쪽) — 아래 193pt 에서 위 173.6pt 로 끌어 그린다
CHECK_TOP, CHECK_BOTTOM = 173.6, 193.0  # 위쪽 끝이 '기타' 칸(174.1)보다 위여야 목록 순서가 도보·차량·선박·기타가 된다
LABEL_CELL_LEFT = 60.0                 # 양식 표의 왼쪽 끝(라벨 칸 '조사지역'의 왼쪽)

START_REST = (1190.0, 575.0)           # 시작 화면에서 커서를 가만히 둘 자리(오른쪽 아래 — 흰 판 밖의 초록 바탕)
PARK = (34.0, 470.0)                   # 작업 화면에서 강조만 하는 동안 커서를 둘 자리(왼쪽 여백 — 박스·단추 밖)
CPS = 12.0                             # 한글을 치는 속도(도구의 기준: 영문 초당 글자 수)

LIST_JS = """() => [...BOXES].sort((a, b) => a.order - b.order).map(b => ({order: b.order, field: b.field, mode: b.mode || 'text',
    rect: [b.x0, b.y0, b.x1, b.y1], columns: b.columns || null}))"""

# ---- 카드 쪽에서 쓰는 것: 도구의 카드(window.setCard / showCard)가 그린 것 위에서 글만 바꾼다(바탕 · 상표는 그대로)
CARD_HOLD_JS = """(n) => {            // n 번째 줄을 자리만 잡아 두고 숨긴다(나중에 띄워도 다른 글이 밀리지 않게)
  const li = document.querySelectorAll('#stage .wrap ul li')[n];
  if (!li) throw new Error('카드에 ' + n + '번째 줄이 없습니다(카드 구조가 바뀌었나요?)');
  li.classList.remove('in');
  li.style.cssText = 'opacity:0;transform:translateY(16px);transition:opacity .55s ease,transform .7s cubic-bezier(.2,.8,.2,1)';
  return true; }"""
CARD_REVEAL_JS = """(n) => { const li = document.querySelectorAll('#stage .wrap ul li')[n];
  if (!li) throw new Error('카드에 ' + n + '번째 줄이 없습니다');
  li.style.opacity = '1'; li.style.transform = 'none'; return true; }"""
CARD_SWAP_JS = """async (d) => {      // 지금 글을 살짝 올리며 지우고(0.26초) 새 글을 줄마다 올라오게 — setCard/showCard 와 같은 모양·속도
  const stage = document.getElementById('stage'), wrap = stage && stage.querySelector('.wrap');
  if (!wrap) throw new Error('카드 구조가 다릅니다(.wrap 없음)');
  const esc = (t) => String(t).replace(/[&<>]/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;'}[c]));
  const old = [wrap, ...stage.querySelectorAll('.foot')];
  for (const e of old) { e.style.transition = 'opacity .26s ease, transform .26s ease'; e.style.opacity = '0'; }
  wrap.style.transform = 'translateY(-10px)';
  await new Promise((r) => setTimeout(r, 290));
  let i = 0;
  const hid = () => { const dl = (0.04 + 0.11 * i++).toFixed(2);
    return `data-t1="in" style="opacity:0;transform:translateY(16px);transition:opacity .55s ease ${dl}s,transform .7s cubic-bezier(.2,.8,.2,1) ${dl}s"`; };
  let h = '';
  if (d.kicker) h += `<div class="kicker" ${hid()}>${esc(d.kicker)}</div>`;
  h += `<h1 class="${String(d.title).length > 26 ? 'long' : ''}" ${hid()}>${esc(d.title)}</h1><ul>`;
  for (const l of d.lines || []) h += `<li ${hid()}>${esc(l)}</li>`;
  h += '</ul>';
  stage.querySelectorAll('.foot').forEach((e) => e.remove());
  wrap.innerHTML = h;
  wrap.style.transition = 'none'; wrap.style.opacity = '1'; wrap.style.transform = 'none';
  if (d.foot) stage.insertAdjacentHTML('beforeend', `<div class="foot" ${hid()}>${esc(d.foot)}</div>`);
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  stage.querySelectorAll('[data-t1="in"]').forEach((e) => { e.style.opacity = '1'; e.style.transform = 'none'; });
  return true; }"""

# ---- 템플릿 디자이너 쪽에서 쓰는 것(window.__t1): 양식 위 pt ↔ 화면 좌표, 누를 점 확인, 강조(도구의 __dv.highlight + 라벨 자리)
T1_JS = r"""() => {
  if (window.__t1) return true;
  document.documentElement.spellcheck = false;       // 이름 칸·템플릿 이름 칸에 맞춤법 밑줄이 그려지지 않게(앱이 따로 정하지 않은 칸만)
  const st = document.createElement('style');       // 도구가 라벨 자리를 다시 잡아도(inline) 이 규칙이 이긴다
  st.textContent = '.__t1_lbl{left:var(--t1-l) !important;right:var(--t1-r) !important;top:var(--t1-t) !important;' +
                   'bottom:var(--t1-b) !important;margin:0 !important}';
  document.head.appendChild(st);
  const page = () => document.querySelector('#pageHost .pdf-page');
  const scale = () => zoomW / PAGES[activePage].width;
  const xy = (x, y) => { const p = page(), r = p.getBoundingClientRect(), sc = scale();
    return [r.left + p.clientLeft + x * sc, r.top + p.clientTop + y * sc]; };
  const near = (a, b) => Math.abs(a - b) < 0.75;
  const idxOfEl = (pb) => { const sc = scale();
    return BOXES.findIndex((b) => b.page === activePage && near(b.x0 * sc, parseFloat(pb.style.left)) && near(b.y0 * sc, parseFloat(pb.style.top))
      && near((b.x1 - b.x0) * sc, parseFloat(pb.style.width)) && near((b.y1 - b.y0) * sc, parseFloat(pb.style.height))); };
  const elOfIdx = (idx) => [...document.querySelectorAll('#pageHost .pdf-page .pbox')].find((e) => idxOfEl(e) === idx) || null;
  // 라벨 자리(left, right, top, bottom) — 기준은 강조 테두리 상자의 안쪽(테두리 3px 안)
  const PLACES = {
    'above-right': () => ['auto', '-3px', 'auto', 'calc(100% + 6px)'],
    'above-tight': (o) => ['-3px', 'auto', 'auto', `calc(100% + ${o.gap == null ? 2 : o.gap}px)`],
    'below': (o) => ['-3px', 'auto', `calc(100% + ${o.gap == null ? 2 : o.gap}px)`, 'auto'],
    'inside': (o) => [`${o.x == null ? 6 : o.x}px`, 'auto', `${o.y == null ? 6 : o.y}px`, 'auto'],
    'legend': (o) => [`${o.x == null ? 12 : o.x}px`, 'auto', '-15px', 'auto'],        // 위 테두리에 걸쳐서
  };
  function hl(el, o) {
    if (!window.__dv || !window.__dv.highlight) throw new Error('화면 도구(__dv.highlight)가 없습니다');
    window.__dv.highlight(el, {seconds: o.seconds, label: o.label || '', pad: o.pad == null ? 6 : o.pad, color: o.color || '#c2255c'});
    if (o.label && o.place && PLACES[o.place]) {
      const all = document.querySelectorAll('#__dv_layer .__dv_hl');
      const tag = all.length ? all[all.length - 1].firstElementChild : null;
      if (tag) {
        const [l, r, t, b] = PLACES[o.place](o);
        tag.classList.add('__t1_lbl');
        tag.style.setProperty('--t1-l', l); tag.style.setProperty('--t1-r', r);
        tag.style.setProperty('--t1-t', t); tag.style.setProperty('--t1-b', b);
      }
    }
    return true;
  }
  // 양식 위(pt)의 네모를 따라다니는 보이지 않는 요소 — 강조 테두리의 기준. pad = [왼, 위, 오른, 아래] px
  function anchor(r, pad) {
    const sc = scale(), d = document.createElement('div');
    d.className = '__t1_anchor';
    d.style.cssText = `position:absolute;pointer-events:none;z-index:0;left:${r[0] * sc - pad[0]}px;top:${r[1] * sc - pad[1]}px;` +
      `width:${(r[2] - r[0]) * sc + pad[0] + pad[2]}px;height:${(r[3] - r[1]) * sc + pad[1] + pad[3]}px;`;
    page().appendChild(d);
    return d;
  }
  window.__t1 = {
    xy,
    // 양식 위 한 점: 화면 좌표, 그 점을 품은 박스, 실제로 눌리는 것(꼬리표가 가리고 있지 않은지)
    probe: (x, y) => {
      const [cx, cy] = xy(x, y);
      const idx = BOXES.findIndex((b) => b.page === activePage && x >= b.x0 && x <= b.x1 && y >= b.y0 && y <= b.y1);
      const el = document.elementFromPoint(cx, cy), pb = el && el.closest ? el.closest('.pbox') : null;
      const h = document.getElementById('pageHost').getBoundingClientRect();
      return {cx, cy, idx, field: idx >= 0 ? BOXES[idx].field : null, hit: pb ? idxOfEl(pb) : -1,
              tag: !!(el && el.closest && el.closest('.pbox-tag, .pbox-resize')), blank: !!(el && el.classList && el.classList.contains('pdf-page')),
              inView: cx > h.left + 3 && cx < h.right - 3 && cy > h.top + 3 && cy < h.bottom - 3,
              scrollY: window.scrollY, hostTop: document.getElementById('pageHost').scrollTop};
    },
    hl: (sel, o) => { const el = document.querySelector(sel); if (!el) throw new Error('강조할 요소가 없습니다: ' + sel); return hl(el, o); },
    hlRect: (r, pad, o) => hl(anchor(r, pad), Object.assign({}, o, {pad: 0})),
    hlBox: (idx, pad, o) => {
      const b = BOXES[idx]; if (!b) throw new Error('박스가 없습니다: ' + idx);
      o = Object.assign({}, o, {pad: 0});
      if (o.place === 'legend-after-tag') {           // 꼬리표 바로 오른쪽, 위 테두리에 걸쳐서
        const el = elOfIdx(idx), tag = el && el.querySelector('.pbox-tag');
        o.x = (tag ? tag.getBoundingClientRect().width : 40) + pad[0] + 5; o.place = 'legend';
      }
      return hl(anchor([b.x0, b.y0, b.x1, b.y1], pad), o);
    },
    rectOf: (sel, within) => {
      const e = document.querySelector(sel); if (!e) return null;
      const r = e.getBoundingClientRect();
      const c = within ? document.querySelector(within).getBoundingClientRect() : {top: 0, bottom: innerHeight, left: 0, right: innerWidth};
      return {x: r.left, y: r.top, w: r.width, h: r.height,
              ok: r.width > 0 && r.height > 0 && r.top >= c.top - 0.5 && r.bottom <= c.bottom + 0.5 && r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth};
    },
  };
  return true; }"""

LEAK_JS = """() => { const t = [document.title, document.body ? document.body.innerText : ''];
  for (const e of document.querySelectorAll('input, textarea')) {   // 파일 입력의 value('C:\\fakepath\\…')는 화면에 그려지지 않는다 — 숨어 있는지만 본다
    if (e.type === 'file') { const r = e.getBoundingClientRect(), cs = getComputedStyle(e);
      if (r.width > 2 && r.height > 2 && cs.display !== 'none' && cs.visibility !== 'hidden' && +cs.opacity > 0.05) t.push(e.value || '');
      continue; }
    t.push(e.value || '', e.placeholder || ''); }
  for (const e of document.querySelectorAll('#__dv_layer *')) t.push(e.textContent || '');
  return t.join('\\n'); }"""


class Clock:
    """beat 블록 안에서 '시작 뒤 t 초'(영상 시간)에 맞춰 조작한다."""

    def __init__(self, studio):
        self.st, self.t0 = studio, studio.out_now()

    def t(self) -> float:
        return self.st.out_now() - self.t0

    async def at(self, t: float) -> None:
        while True:
            left = t - self.t()
            if left <= 0:
                return
            await asyncio.sleep(min(left, 0.2))


# ================================================================ 작은 도우미들
def _get(url: str, timeout: float = 420.0) -> int:
    with http_open(urllib.request.Request(url, headers={"User-Agent": "AutoData-demo"}), timeout=timeout) as r:
        r.read()
        return r.status


async def warm_helper(studio) -> None:
    """갓 켠 도우미는 첫 환경 점검이 11~37초 걸리고 그동안 AI 단추 글자가 바뀐다 — 녹화 전에 한 번씩 불러 둔다."""
    if not studio.base.startswith("http://127.0.0.1:"):
        raise RuntimeError(f"도우미 주소가 로컬이 아닙니다: {studio.base}")
    for path in ("/api/pdf/ai_status", "/api/env_status"):
        t = time.perf_counter()
        status = await asyncio.to_thread(_get, studio.base + path)
        studio.log(f"도우미 데우기 {path}: {status} · {time.perf_counter() - t:.1f}초")
        if status != 200:
            raise RuntimeError(f"도우미 데우기 실패: {path} → {status}")


async def leak_check(studio, track, where: str) -> None:
    """화면에 나오면 안 되는 글자(로컬 주소·포트·드라이브 경로·사용자 이름 등)가 쪽의 글·입력 값에 없는지 본다."""
    text = await track.page.evaluate(LEAK_JS)
    port = studio.base.rsplit(":", 1)[-1]
    words = {"127.0.0.1", "localhost", port, ":8787", "C:\\", "C:/", "demo_video", "vibecoding", "AppData", "\\Users\\", "/Users/"}
    user = (os.environ.get("USERNAME") or "").strip()
    if len(user) >= 3:
        words.add(user)
    words.add(Path.home().name)
    bad = sorted(w for w in words if w and w.lower() in text.lower())
    if bad:
        raise RuntimeError(f"노출 금지 글자가 화면에 있습니다({where}): {bad}")
    studio.log(f"노출 검사({where}): 이상 없음 · {len(text)}자")


async def install_t1(pc) -> None:
    await pc.page.evaluate(T1_JS)


async def probe(pc, x: float, y: float) -> dict:
    return await pc.page.evaluate("([x, y]) => window.__t1.probe(x, y)", [x, y])


_STUDIO = None      # run() 이 채운다


def quiet():
    """화면이 멈춰 있는 동안의 확인(쪽에 묻기 · 조건 기다리기)은 영상에서 잘라 낸다 — PC 가 바쁠 때 이 왕복이 0.1~1초씩 늘어나
    beat 가 넘치던 것을 막는다. 화면이 그대로인 구간이라 잘라도 이음매가 보이지 않는다."""
    return _STUDIO.paused() if _STUDIO is not None else contextlib.nullcontext()


async def click_pt(pc, x: float, y: float, shift: bool = False, pause: float = 0.22, duration: float | None = None) -> dict:
    """양식 위의 한 점(pt)을 누른다 — 그 자리의 박스가 선택된다. 누르기 전에 그 점이 박스 몸통인지(꼬리표·다른 박스가 아닌지) 확인한다."""
    async with quiet():
        p = await probe(pc, x, y)
    if p["idx"] < 0 or p["hit"] != p["idx"] or p["tag"] or not p["inView"]:
        raise RuntimeError(f"양식 ({x},{y})pt 를 누를 수 없습니다: {p}")
    await pc.click((p["cx"], p["cy"]), modifiers=["Shift"] if shift else None, pause=pause, duration=duration)
    async with quiet():
        await pc.page.wait_for_function("(i) => selected === i", arg=p["idx"], timeout=3000)
    return p


async def draw_box(pc, x0: float, y0: float, x1: float, y1: float, duration: float | None = None) -> None:
    """빈 곳 (x0, y0)pt 에서 (x1, y1)pt 까지 끌어 새 박스('새 항목')를 그린다 — 끝나면 목록의 이름 칸 글자가 선택돼 있다.
    누르기 시작하는 점은 다른 박스 밖이어야 한다(박스 위에서 누르면 그 박스가 옮겨진다)."""
    async with quiet():
        a, b = await probe(pc, x0, y0), await probe(pc, x1, y1)
        n = await pc.page.evaluate("BOXES.length")
    if a["idx"] >= 0 or not a["blank"] or not a["inView"] or not b["inView"]:
        raise RuntimeError(f"({x0},{y0})pt 에서 끌기 시작할 수 없습니다: {a}")
    await pc.move_to((a["cx"], a["cy"]), duration=0.38)             # 시작점까지는 조금 빠르게(drag 안의 이동은 이미 그 자리라 생략된다)
    await pc.drag((a["cx"], a["cy"]), (b["cx"], b["cy"]), duration=duration, hold=0.08)
    async with quiet():
        await pc.page.wait_for_function("(n) => BOXES.length === n + 1", arg=n, timeout=3000)
        await pc.page.wait_for_function("document.activeElement && document.activeElement.matches('#boxList .box-item.sel input')", timeout=3000)
        await asyncio.sleep(0.06)                       # 이름 칸 글자가 선택되기까지(앱이 30ms 뒤에 select)


async def click_sel(pc, selector: str, at: tuple[float, float] = (0.5, 0.5), within: str | None = "#boxList", pause: float = 0.22,
                    duration: float | None = None) -> None:
    """작업 화면 안의 요소를 좌표로 누른다(도구가 화면을 스크롤하지 않게). 화면(또는 목록) 밖에 있으면 멈춘다."""
    async with quiet():
        r = await pc.page.evaluate("([s, w]) => window.__t1.rectOf(s, w)", [selector, within])
    if not r or not r["ok"]:
        raise RuntimeError(f"화면 밖이거나 없는 요소입니다: {selector} {r}")
    await pc.click((r["x"] + r["w"] * at[0], r["y"] + r["h"] * at[1]), pause=pause, duration=duration)


async def type_name(pc, name: str, select_all: bool, cps: float = CPS) -> None:
    """지금 초점이 있는 이름 칸에 이름을 친다 — 양식 위 꼬리표가 글자마다 바뀐다."""
    async with quiet():
        ok = await pc.page.evaluate("!!document.activeElement && document.activeElement.matches('#boxList .box-item input')")
    if not ok:
        raise RuntimeError(f"이름 칸에 초점이 없습니다('{name}' 을 칠 수 없음)")
    if select_all:
        await pc.press("Control+A", pause=0.12)
    await pc.type(None, name, cps=cps)
    async with quiet():
        await pc.page.wait_for_function("(v) => BOXES[selected] && BOXES[selected].field === v", arg=name, timeout=3000)


async def rename_selected(pc, name: str, cps: float = CPS, pause: float = 0.18) -> None:
    """방금 고른 박스의 목록 항목(.box-item.primary)에서 이름 칸을 눌러 전체 선택 뒤 새 이름을 친다."""
    await click_sel(pc, "#boxList .box-item.primary input", at=(0.62, 0.5), pause=pause)
    await type_name(pc, name, select_all=True, cps=cps)


async def press_delete(pc) -> None:
    """Delete 는 초점이 입력 칸에 있으면 무시된다 — 확인하고 누른다."""
    tag = await pc.page.evaluate("document.activeElement ? document.activeElement.tagName : ''")
    if tag in ("INPUT", "TEXTAREA", "SELECT"):
        await pc.page.evaluate("document.activeElement.blur()")
    await pc.press("Delete")


async def hl(pc, selector: str, seconds: float, label: str | None = None, pad: int = 6, place: str | None = None, **opts) -> None:
    await pc.page.evaluate("([s, o]) => window.__t1.hl(s, o)", [selector, {"seconds": seconds, "label": label, "pad": pad, "place": place, **opts}])


async def hl_rect(pc, rect_pt, seconds: float, label: str | None = None, pad=(5, 5, 5, 5), place: str | None = None, **opts) -> None:
    await pc.page.evaluate("([r, p, o]) => window.__t1.hlRect(r, p, o)",
                           [list(rect_pt), list(pad), {"seconds": seconds, "label": label, "place": place, **opts}])


TAG = 16     # 박스 꼬리표 높이(px) — 꼬리표까지 테두리 안에 넣으려고 위쪽 여백에 더한다


async def hl_box(pc, idx: int, seconds: float, label: str | None = None, pad=(5, TAG + 3, 5, 5), place: str | None = None, **opts) -> None:
    await pc.page.evaluate("([i, p, o]) => window.__t1.hlBox(i, p, o)",
                           [idx, list(pad), {"seconds": seconds, "label": label, "place": place, **opts}])


async def box_list(pc) -> list[dict]:
    return await pc.page.evaluate(LIST_JS)


async def window_y(pc) -> float:
    return float(await pc.page.evaluate("window.scrollY"))


# ================================================================ 장면
async def run(studio):
    global _STUDIO
    _STUDIO = studio
    S = Script(studio)
    stop_after = os.environ.get("T1_STOP_AFTER", "").strip()        # (장면 작성용) 이 beat 까지만 찍고 멈춘다 — 상태는 저장되지 않는다
    dialogs: list[str] = []

    def checkpoint(beat: str) -> None:
        if dialogs:
            raise RuntimeError(f"예상하지 못한 대화 상자({beat}): {dialogs}")
        if stop_after and beat.startswith(stop_after):
            raise RuntimeError(f"(장면 작성용) {beat} 까지만 찍고 멈춥니다")

    # take 는 카드로 시작한다 — 이 표시가 없으면 영상의 0번째 프레임이 PC 쪽의 첫 프레임(빈 흰 쪽)으로 나온다(도구 보고 사항)
    studio.events.append({"t": 0.0, "type": "layout", "kind": "card", "track": "card"})

    pc = await studio.pc()
    pc.dialog_show = 0                                              # 대화 상자는 뜨면 안 된다(뜨면 그리지 않고 장면을 멈춘다)
    pc.page.on("dialog", lambda d: dialogs.append(f"{d.type}: {d.message}"))
    async with studio.paused():
        await warm_helper(studio)

    # ------------------------------------------------------------ s01 도입 카드(3단계) — 떠 있는 동안 화면 밖에서 시작 화면을 연다
    async def open_start_screen():
        await pc.goto("/")
        await pc.page.wait_for_function("document.querySelectorAll('a.card').length === 6", timeout=20000)
        await pc.page.evaluate("document.fonts.ready.then(() => true)")
        if await window_y(pc) != 0:
            raise RuntimeError("시작 화면이 맨 위가 아닙니다")
        pc.cursor_at(*START_REST)
        await pc.page.mouse.move(*START_REST)
        await leak_check(studio, pc, "시작 화면")

    async def intro():
        card = studio.tracks.get("card")
        if card is None:
            raise RuntimeError("카드 쪽이 없습니다")
        await card.page.evaluate(CARD_HOLD_JS, 1)                   # 둘째 줄은 자리만 잡아 두고 2단계에서 띄운다
        async with S.beat("s01_intro.1"):
            await open_start_screen()
        checkpoint("s01_intro.1")
        async with S.beat("s01_intro.2"):
            await asyncio.sleep(0.12)
            await card.page.evaluate(CARD_REVEAL_JS, 1)             # 같은 카드에 줄 하나만 더
        checkpoint("s01_intro.2")
        async with S.beat("s01_intro.3"):
            await card.page.evaluate(CARD_SWAP_JS, CARD_A3)         # 같은 카드 위에서 글만 3단계로
            await asyncio.sleep(1.3)
            await leak_check(studio, card, "도입 카드")
        checkpoint("s01_intro.3")

    if EDU:                                                         # 도입·시작 화면은 교육 영상의 도입 편이 맡는다
        async with studio.paused():
            await open_start_screen()
    else:
        await studio.card(CARD_A1["title"], CARD_A1["lines"], kicker=CARD_A1["kicker"], theme="dark", seconds=1.0, prepare=intro())

        # ------------------------------------------------------------ s02 시작 화면(정지 — 조작·강조·스크롤 없음)
        studio.chip("실행 · 시작 화면")
        async with S.beat("s02_start.1"):
            pass
        checkpoint("s02_start.1")

    # ------------------------------------------------------------ s03 흐름 카드 1
    studio.chip("파트 1 · 템플릿 만들기" if EDU else "흐름 1 · 템플릿 만들기")
    async with S.beat("s03_card1.1") as b:
        await studio.card(CARD_B1["title"], CARD_B1["lines"], kicker=CARD_B1["kicker"], theme="green", seconds=S.need(b) - 0.03)
    checkpoint("s03_card1.1")

    # ------------------------------------------------------------ s04 ① [1. 템플릿 디자이너] → 빈 양식 놓기 → 자동 박스
    async with S.beat("s04_f1_auto.1"):
        c = Clock(studio)
        card1 = 'a.card[href="/pdf-designer"]'
        await c.at(0.45)
        await pc.move_to(card1, scroll=False)                       # 카드가 떠오르고 연두 테두리
        await studio.wait(0.4)
        await pc.click(pc.pos, pause=0.1)                           # 그 자리에서 누른다
        await pc.page.wait_for_url("**/pdf-designer", timeout=20000)
        await pc.page.wait_for_selector("#dropzone", state="visible", timeout=20000)
        await pc.page.evaluate("document.fonts.ready.then(() => true)")
        await pc.page.wait_for_function("document.getElementById('aiBtn').textContent.includes('설정 필요')", timeout=20000)
        await install_t1(pc)
    checkpoint("s04_f1_auto.1")

    async with S.beat("s04_f1_auto.2"):
        await pc.drop_file("#dropzone", studio.examples / BLANK, input="#fileInput")
        try:                                                        # '양식을 분석하는 중…' 덮개를 잠깐 보여 준다
            await pc.page.wait_for_selector("#overlay", state="visible", timeout=1500)
            await studio.wait(0.8)
        except Exception:  # noqa: BLE001  (분석이 아주 빨리 끝나 덮개가 벌써 사라진 경우)
            pass
        async with studio.paused():                                 # 분석 시간(0.2~20초, PC 부하에 따라)은 잘라 낸다
            await pc.page.wait_for_selector("#main:not([hidden])", timeout=90000)
            await pc.page.wait_for_selector("#overlay", state="hidden", timeout=90000)
            await pc.page.wait_for_function("document.querySelectorAll('#pageHost .pbox').length > 0", timeout=30000)
            await pc.page.wait_for_function("[...document.querySelectorAll('#pageHost img')].every(i => i.complete && i.naturalWidth > 0)",
                                            timeout=30000)
            await asyncio.sleep(0.15)
        auto = await box_list(pc)
        if [b["field"] for b in auto] != AUTO:
            raise RuntimeError("자동 박스가 예상과 다릅니다: " + ", ".join(b["field"] for b in auto))
        await studio.wait(0.1)
        top = await pc.page.evaluate("Math.round(document.querySelector('.designer-grid').getBoundingClientRect().top + window.scrollY)")
        work_y = top + 6                                            # 작업 화면 위쪽 +6px — 이 자리에서 저장까지 창을 스크롤하지 않는다
        await asyncio.gather(pc.scroll_to(work_y, duration=0.6), pc.move_to(PARK, duration=0.7))
        if abs(await window_y(pc) - work_y) > 1.5:
            raise RuntimeError(f"작업 화면 자리로 스크롤되지 않았습니다: {await window_y(pc)} (목표 {work_y})")
    checkpoint("s04_f1_auto.2")
    studio.log(f"작업 화면 자리: scrollY {work_y} · 자동 박스 {len(auto)}개")
    idx = {b["field"]: i for i, b in enumerate(await pc.page.evaluate("BOXES.map(b => ({field: b.field}))"))}   # 이름이 하나뿐인 박스만 쓴다

    async with S.beat("s04_f1_auto.3"):
        c = Clock(studio)
        await c.at(0.2)
        await hl(pc, "#pageHost", 2.3, f"자동으로 생긴 박스 {len(auto)}개", pad=6, place="inside", x=8, y=8)
        await c.at(2.75)
        await hl(pc, "#aiBtn", 2.2, "AI 는 꺼진 상태", pad=3, place="above-tight", gap=2)
    checkpoint("s04_f1_auto.3")

    async with S.beat("s04_f1_auto.4"):
        c = Clock(studio)
        area = next(b["rect"] for b in auto if b["field"] == "조사지역")
        await c.at(0.2)                                            # 왼쪽 라벨 칸 + 값 박스(꼬리표까지)를 한 테두리로 — '박스 이름 = 왼쪽 칸 글자'
        await hl_rect(pc, (LABEL_CELL_LEFT, area[1], area[2], area[3]), 2.4, "박스 이름 = 왼쪽 칸 글자", pad=(5, TAG + 3, 5, 4))
        await c.at(2.8)
        await hl(pc, "#boxList .box-item:nth-child(2) input", 2.3, "엑셀 열 이름", pad=5, place="above-right")
    checkpoint("s04_f1_auto.4")

    async with S.beat("s04_f1_auto.5"):
        c = Clock(studio)
        await c.at(0.2)
        await hl_box(pc, idx["표"], 2.6)                             # 꼬리표 '표 · 줄마다 한 행 (4열: …)' 이 테두리 안에 보인다
    checkpoint("s04_f1_auto.5")

    # ------------------------------------------------------------ s05 ② 자동 결과를 사람이 고치기(조작 11개)
    method = await probe(pc, *PT_METHOD)
    photo = await probe(pc, *PT_PHOTO)
    if method["field"] != "조사 방법" or photo["field"] != "칸":
        raise RuntimeError(f"고칠 박스가 예상과 다릅니다: {method['field']} · {photo['field']}")

    async with S.beat("s05_f1_fix.1"):                              # 고칠 세 곳을 차례로 짚는다(조작 없음)
        c = Clock(studio)
        await c.at(0.1)
        await hl_box(pc, method["idx"], 0.95, "조사 방법", place="legend-after-tag")
        await c.at(1.2)
        await hl_box(pc, idx["표"], 0.95, "표 이름", place="legend-after-tag")
        await c.at(2.3)
        await pc.page.evaluate("() => window.__dv.scrollByAmount(0, 350, {ms: 420, container: document.getElementById('pageHost')})")
        await hl_box(pc, photo["idx"], 0.95, "사진 칸")
        await c.at(3.85)
        await pc.page.evaluate("() => window.__dv.scrollByAmount(0, -350, {ms: 420, container: document.getElementById('pageHost')})")
        if await pc.page.evaluate("document.getElementById('pageHost').scrollTop") != 0:
            raise RuntimeError("양식 그림이 맨 위로 돌아오지 않았습니다")
    checkpoint("s05_f1_fix.1")

    async with S.beat("s05_f1_fix.2"):                              # ① 조사 방법의 긴 박스 → Delete
        c = Clock(studio)
        await c.at(0.5)
        p = await click_pt(pc, *PT_METHOD, pause=0.3)
        await hl_box(pc, p["idx"], 1.3, "Delete", pad=(6, TAG + 4, 9, 9), place="legend-after-tag")
        await c.at(2.9)
        await press_delete(pc)
        await pc.page.wait_for_function("BOXES.length === 15 && BOXES.every(b => b.field !== '조사 방법')", timeout=3000)
    checkpoint("s05_f1_fix.2")

    async with S.beat("s05_f1_fix.3"):                              # ②~④ 빈 곳을 끌어 도보·차량·선박 칸을 그리고 이름을 친다
        c = Clock(studio)
        await c.at(0.15)
        for name, x0, x1 in CHECKS:
            await draw_box(pc, x1, CHECK_BOTTOM, x0, CHECK_TOP, duration=0.45)     # 오른쪽 아래 → 왼쪽 위
            await type_name(pc, name, select_all=False, cps=17.0)
        async with quiet():
            names = [b["field"] for b in await box_list(pc)]
        if names[7:11] != ["도보", "차량", "선박", "칸"] or len(names) != 18:
            raise RuntimeError("그린 박스의 순서가 예상과 다릅니다: " + ", ".join(names))
    checkpoint("s05_f1_fix.3")

    async with S.beat("s05_f1_fix.4"):                              # ⑤~⑦ 도보 누르고 Shift + 선박 → [체크]
        c = Clock(studio)
        await c.at(0.3)
        await click_pt(pc, CHECKS[0][1] + 20, 184, pause=0.25)
        async with quiet():
            ship = await probe(pc, CHECKS[2][1] + 20, 184)
        await hl_box(pc, ship["idx"], 1.0, "Shift + 클릭", pad=(5, TAG + 3, 5, 4), place="below", gap=2)
        await click_pt(pc, CHECKS[2][1] + 20, 184, shift=True, pause=0.3)
        async with quiet():
            await pc.page.wait_for_selector("#selBar:not([hidden])", timeout=3000)
            bar = (await pc.page.inner_text("#selBar b")).strip()
        if bar != "3개 선택":
            raise RuntimeError(f"세 박스가 함께 선택되지 않았습니다: {bar!r}")
        await studio.wait(0.35)
        await click_sel(pc, '#boxList .box-item.primary .mode[data-m="check"]')
        async with quiet():
            await pc.page.wait_for_function("['도보', '차량', '선박'].every(n => BOXES.some(b => b.field === n && b.mode === 'check'))"
                                            " && BOXES.filter(b => b.mode === 'check').length === 3", timeout=3000)
    checkpoint("s05_f1_fix.4")

    async with S.beat("s05_f1_fix.5"):                              # ⑧ 기타 칸 이름 · ⑨ 표 이름
        c = Clock(studio)
        await c.at(0.1)
        await click_pt(pc, *PT_ETC, pause=0.12)
        await rename_selected(pc, "기타", cps=19.0)
        await pc.scroll_to(250, container="#pageHost", duration=0.4)
        await click_pt(pc, *PT_TABLE, pause=0.12)
        await rename_selected(pc, "관찰기록", cps=19.0)
        async with quiet():
            mode = await pc.page.evaluate("BOXES[selected].mode")
        if mode != "table":
            raise RuntimeError("표 박스의 유형이 '표(여러 행)'가 아닙니다")
    checkpoint("s05_f1_fix.5")

    async with S.beat("s05_f1_fix.6"):                              # ⑩ 사진 칸 이름 + 유형 [이미지]
        c = Clock(studio)
        await c.at(0.1)
        await click_pt(pc, *PT_PHOTO, pause=0.12)
        await rename_selected(pc, "현장사진", cps=19.0, pause=0.12)
        await click_sel(pc, '#boxList .box-item.primary .mode[data-m="image"]', pause=0.16)
        async with quiet():
            await pc.page.wait_for_function("BOXES[selected] && BOXES[selected].field === '현장사진' && BOXES[selected].mode === 'image'",
                                            timeout=3000)
    checkpoint("s05_f1_fix.6")

    async with S.beat("s05_f1_fix.7"):                              # ⑪ 머리글 칸에 겹친 '사진 설명' 박스 → Delete
        c = Clock(studio)
        await c.at(0.2)
        p = await click_pt(pc, *PT_PHOTO_HEAD, pause=0.25)
        if p["field"] != "사진 설명":
            raise RuntimeError(f"머리글 칸의 박스가 아닙니다: {p['field']}")
        await hl_box(pc, p["idx"], 0.9, "Delete", pad=(6, TAG + 4, 9, 9), place="legend-after-tag")
        await c.at(2.3)
        await press_delete(pc)
        await pc.page.wait_for_function("BOXES.length === 17 && BOXES.filter(b => b.field === '사진 설명').length === 1", timeout=3000)
    checkpoint("s05_f1_fix.7")

    # ------------------------------------------------------------ s06 ③ 이름 적고 [템플릿 저장]
    async with studio.paused():                                     # 그림·목록을 맨 위로, 쪽 단추를 눌러 '1쪽 17개'로(잘라 낸다)
        await pc.page.evaluate("() => { document.getElementById('pageHost').scrollTop = 0; document.querySelector('#pageNav .tp-btn').click();"
                               " document.getElementById('boxList').scrollTop = 0; }")
        await pc.page.wait_for_function("document.querySelector('#pageNav .tp-btn').textContent.replace(/\\s/g, '') === '1쪽17개'", timeout=3000)
        pc.cursor_at(1252.0, 430.0)                                 # 커서가 표 위에 멈춰 있지 않게 오른쪽 여백으로(잘라 내는 구간 안)
        await pc.page.mouse.move(1252.0, 430.0)
        await asyncio.sleep(0.3)
    y_before = await window_y(pc)
    if abs(y_before - work_y) > 1.5:
        raise RuntimeError(f"저장 전에 창이 스크롤됐습니다: {y_before} (작업 화면 자리 {work_y})")

    async with S.beat("s06_f1_save.1"):
        c = Clock(studio)
        await c.at(0.2)
        await click_sel(pc, "#tplName", at=(0.3, 0.5), within=None, pause=0.15)
        await pc.type(None, TEMPLATE, cps=13.0)
        await pc.page.wait_for_function("(v) => document.getElementById('tplName').value === v", arg=TEMPLATE, timeout=3000)
        await click_sel(pc, "#saveBtn", within=None, pause=0.1)
        await pc.page.wait_for_function("document.getElementById('saveMsg').textContent.includes('저장됨')", timeout=15000)
        await pc.page.wait_for_selector("#tplList .tpl-item", state="attached", timeout=10000)
        await asyncio.sleep(0.12)                                   # 불러오기 카드가 길어져도 브라우저가 화면을 그대로 잡아 준다(+6px 자리)
        r = await pc.page.evaluate("([s, w]) => window.__t1.rectOf(s, w)", ["#saveMsg", None])
        if not r or not r["ok"]:
            raise RuntimeError(f"저장 표시가 화면 밖으로 밀렸습니다: {r} (scrollY {await window_y(pc)})")
        await hl(pc, "#saveMsg", 1.5, None, pad=4)
        await pc.move_to((1252.0, 560.0), duration=0.45)            # 커서를 단추·저장 표시에서 비켜 둔다(오른쪽 여백)
        msg = (await pc.page.inner_text("#saveMsg")).strip()
        studio.log("저장 표시:", msg)
        if "17개" not in msg or "양식 PDF 포함" not in msg:
            raise RuntimeError(f"저장 표시가 예상과 다릅니다: {msg}")
        await leak_check(studio, pc, "템플릿 디자이너")
    checkpoint("s06_f1_save.1")

    # ------------------------------------------------------------ 저장된 템플릿 확인 — 다르면 예외(상태 'tpl' 이 저장되지 않는다)
    saved = await pc.page.evaluate("async (n) => (await fetch('/api/designer/template?name=' + encodeURIComponent(n))).json()", TEMPLATE)
    boxes = sorted(saved.get("boxes") or [], key=lambda b: b.get("order", 0))
    got = " ".join(b["field"] + ("" if (b.get("mode") or "text") == "text" else f"[{b['mode']}]") for b in boxes)
    studio.log(f"저장된 템플릿({len(boxes)}개): {got}")
    if len(boxes) != 17 or got != EXPECT:
        raise RuntimeError(f"저장된 템플릿이 예상과 다릅니다.\n  저장: {got}\n  예상: {EXPECT}")
    table = next(b for b in boxes if b["field"] == "관찰기록")
    if table.get("columns") != ["종명", "개체수", "행동", "비고"]:
        raise RuntimeError(f"관찰기록 표의 열이 예상과 다릅니다: {table.get('columns')}")
    data = studio.home / "data"
    on_disk = json.loads((data / "templates.json").read_text(encoding="utf-8"))
    if list(on_disk) != [TEMPLATE] or len(on_disk[TEMPLATE]["boxes"]) != 17 or not list((data / "template_pdfs").glob("*.pdf")):
        raise RuntimeError(f"저장 폴더의 템플릿이 예상과 다릅니다: {list(on_disk)}")
    if dialogs:
        raise RuntimeError(f"예상하지 못한 대화 상자: {dialogs}")
    total = S.summary()
    studio.log(f"take 길이(자막 기준 합계) {total:.1f}초 · 영상 {studio.out_now():.1f}초")
