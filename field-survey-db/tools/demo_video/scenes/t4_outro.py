# -*- coding: utf-8 -*-
"""take t4 — 환경설정(AI 는 골라서 켜는 선택 기능) → 마무리 카드.      구성안: s18_ai_optional · s19_outro

    python tools/demo_video/make_demo.py --scenes t4_outro --preview

  s18  환경설정(/settings) 첫 화면 그대로(스크롤·누르기 없음) — 강조 둘: 'API 키 세 줄이 모두 미설정' → '제공자 라디오 세 개'.
  s19  마무리 카드 — 자막 3개에 맞춰 같은 카드 위에서 내용만 3단계로 바꾼다(상표는 그대로 두고 글만 바뀐다).
       마지막 화면이 영상의 끝 정지 화면이 된다.

상태 이어받기 없음(도우미는 AI 키 없이 뜬다 — 키 세 줄의 '미설정'이 의도한 상태다). 만든 양식·내려받은 파일 없음.
"""
import asyncio
import os
import re
from pathlib import Path

from tools.demo_video.script import Script

CHIP = "환경설정 · AI 는 선택"
LABEL_KEYS = "키 세 개 모두 미설정"
LABEL_PICK = "골라서 켜는 선택 기능"

# 마무리 카드 3단계 — 구성안 card_texts '[카드 C — 마무리 · s19_outro]' 의 글자 그대로
CARD = [
    {"kicker": "다른 기관에서도", "title": "템플릿만 만들면\n다른 조사표·설문지에도 그대로",
     "lines": ["영상에서 따라 한 것 — 템플릿 만들기 · 엑셀 추출 · 휴대전화 입력"], "foot": None, "theme": "dark"},
    {"kicker": "이 밖에 있는 기능", "title": "문항 번호가 있는 설문지·리커트 척도표는\n템플릿 없이 자동 인식",
     "lines": ["국가생물종목록 종 사전 · 종이 원본 대조 · 원본 파일은 고치지 않음"], "foot": None, "theme": "dark"},
    {"kicker": "실행", "title": "오토다타 AutoData",
     "lines": ["AutoData_Windows.zip 압축 풀기 → FieldSurveyDB.exe 실행", "설치·관리자 권한 필요 없음"],
     "foot": "출품 기관 국립생태원 · 예제는 모두 가상의 자료입니다", "theme": "dark"},
]

# 화면(보이는 영역)에 나오면 안 되는 글자: 로컬 주소 · 포트 · 드라이브 경로 · 작업 폴더 · 사용자 이름
_BAD = re.compile(r"127\.0\.0\.1|localhost|[A-Za-z]:\\|demo_video|vibecoding|\\Users\\|\bsingl\b|:\d{4,5}\b|\b8787\b|\b88[5-9]\d\b", re.I)

# 지금 화면(뷰포트)에 실제로 걸쳐 있는 글자만 모은다 — 글자 마디의 자리 + 입력 칸의 값·예시 글
_VISIBLE_TEXT_JS = """() => {
  const vw = innerWidth, vh = innerHeight, out = [];
  const seen = (r) => r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < vh && r.right > 0 && r.left < vw;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let n;
  while ((n = w.nextNode())) {
    const s = (n.nodeValue || '').trim(), p = n.parentElement;
    if (!s || !p || p.tagName === 'SCRIPT' || p.tagName === 'STYLE') continue;
    const cs = getComputedStyle(p);
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    const rg = document.createRange();
    rg.selectNodeContents(n);
    if ([...rg.getClientRects()].some(seen)) out.push(s);
  }
  for (const el of document.querySelectorAll('input, textarea, select')) {
    if (!seen(el.getBoundingClientRect())) continue;
    if (el.type === 'checkbox' || el.type === 'radio') continue;
    if (el.value) out.push(el.type === 'password' ? '<입력된 키 있음>' : el.value);
    if (el.placeholder) out.push(el.placeholder);
  }
  return out;
}"""

# 환경설정 첫 화면의 상태(녹화 전에 확인)
_SETTINGS_STATE_JS = """() => {
  const $ = (id) => document.getElementById(id), P = ['claude', 'openai', 'gemini'];
  const sce = $('sce_path').getBoundingClientRect();
  return { pills: P.map((k) => $('pill_' + k).textContent.trim()), keysEmpty: P.every((k) => $('key_' + k).value === ''),
           checked: (document.querySelector('input[name=provider]:checked') || {}).value || null,
           radios: [...document.querySelectorAll('#providers label.radio')].map((l) => l.textContent.trim()),
           enc: $('enc').textContent.trim(), msgShown: getComputedStyle($('msg')).display !== 'none',
           active: $('active').textContent.trim(), scrollY: Math.round(scrollY), vh: innerHeight, sceTop: Math.round(sce.top),
           font: document.fonts.check('600 14px "Pretendard Variable"') }; }"""

# 강조 테두리를 걸 '보이지 않는 기준 상자' — 고른 요소들을 한데 묶은 영역(화면의 모습은 바꾸지 않는다)
_ANCHOR_JS = """([id, sels]) => {
  const rs = sels.flatMap((s) => [...document.querySelectorAll(s)]).map((e) => e.getBoundingClientRect()).filter((r) => r.width > 0);
  if (!rs.length) return null;
  const l = Math.min(...rs.map((r) => r.left)), t = Math.min(...rs.map((r) => r.top));
  const r = Math.max(...rs.map((r) => r.right)), b = Math.max(...rs.map((r) => r.bottom));
  let a = document.getElementById(id);
  if (!a) { a = document.createElement('div'); a.id = id; a.setAttribute('aria-hidden', 'true'); document.body.appendChild(a); }
  a.style.cssText = `position:absolute;left:${l + scrollX}px;top:${t + scrollY}px;width:${r - l}px;height:${b - t}px;` +
    'pointer-events:none;background:none;border:0;margin:0;padding:0;';
  return { x: Math.round(l), y: Math.round(t), w: Math.round(r - l), h: Math.round(b - t) };
}"""

# 카드 내용 바꾸기 — 상표(왼쪽 위)는 그대로 두고 글만: 지금 글이 0.24초에 걸쳐 사라진 뒤 새 글이 줄마다 올라온다.
# (도구의 setCard 는 상표까지 새로 그려 깜빡인다 → 같은 순간에 상표의 등장 효과만 떼어 낸다)
_SWAP_JS = """async (d) => {
  const s = document.getElementById('stage');
  const old = [...s.querySelectorAll('.wrap, .foot')];
  for (const el of old) { el.style.transition = 'opacity .24s ease'; el.style.opacity = '0'; }
  if (old.length) await new Promise((res) => setTimeout(res, 270));
  const ready = window.setCard(d);
  const brand = s.querySelector('.brand');
  if (brand) { brand.classList.remove('in'); brand.removeAttribute('style'); }
  [...s.querySelectorAll('.in')].forEach((el, i) => { el.style.transitionDelay = (0.05 + 0.11 * i).toFixed(2) + 's'; });
  await ready;
  await window.showCard();
  return [...s.querySelectorAll('.kicker, h1, li, .foot')].map((e) => e.textContent);
}"""


def _cut_head(studio) -> None:
    """도구 결함 우회 — take 시계가 돌기 시작해 첫 paused() 에 들어가기까지의 0.1ms 안팎이 '보통 속도' 구간으로 남으면,
    합성이 영상의 0번 프레임(앞 take 와 교차 전환할 때 쓰는 화면)을 그 구간의 화면, 곧 브라우저를 막 띄운 빈 쪽으로 그린다.
    아무것도 열기 전에 맨 앞 구간을 '잘라 내는 구간'으로 바꿔 둔다(바로 이어 paused() 에 들어간다)."""
    segs = getattr(studio, "_segs", None)
    if isinstance(segs, list) and len(segs) == 1 and list(segs[0]) == [0.0, 1.0] and not studio.tracks:
        segs[0][1] = 0.0


def _drop_trailing_layout(studio) -> None:
    """studio.card() 는 끝날 때 이전 배치(pc)로 돌아가는 사건을 남긴다. 이 take 는 카드에서 끝나야 하므로(끝 정지 화면)
    맨 끝에 붙은 그 사건을 지운다."""
    ev = getattr(studio, "events", None)
    if isinstance(ev, list) and ev and ev[-1].get("type") == "layout" and ev[-1].get("kind") != "card":
        ev.pop()
        if hasattr(studio, "_layout"):
            studio._layout = {"kind": "card", "track": "card"}


async def _until(studio, t: float) -> None:
    """영상 시간이 t 초가 될 때까지 기다린다."""
    while True:
        left = t - studio.out_now()
        if left <= 0:
            return
        await asyncio.sleep(min(left, 0.05))


async def _check_visible(page, what: str, studio, extra_bad: tuple = ()) -> list:
    texts = await page.evaluate(_VISIBLE_TEXT_JS)
    bad = [s for s in texts if _BAD.search(s) or any(x and x in s for x in extra_bad)]
    if bad:
        raise RuntimeError(f"{what}: 화면에 나오면 안 되는 글자가 보입니다 — {bad[:5]}")
    studio.log(f"노출 검사({what}): 보이는 글 {len(texts)}토막 — 걸리는 것 없음")
    return texts


async def run(studio):
    _cut_head(studio)
    async with studio.paused():
        S = Script(studio)
        b18 = S.get("s18_ai_optional.1")
        need18 = S.need(b18)                                   # 목표·음성 길이 가운데 긴 쪽(음성 도구도 여기서 미리 불러 둔다)
        pc = await studio.pc()
        port = studio.base.rsplit(":", 1)[-1]

        # 밖으로 나가는 요청은 모두 막는다(이 take 에는 없어야 한다)
        blocked: list = []

        async def guard(route):
            blocked.append(route.request.url[:100])
            await route.abort()

        await pc.context.route(re.compile(r"^https?://(?!127\.0\.0\.1[:/]|localhost[:/])", re.I), guard)

        # ---- s18 준비: 환경설정 첫 화면(스크롤하지 않는다 — 아래쪽 카드 3 의 입력 칸 예시 글에 개발 경로가 있다)
        await pc.goto("/settings")
        await pc.page.wait_for_function("document.getElementById('active').textContent.length > 0", timeout=60000)
        await pc.page.wait_for_function("!document.getElementById('rt_body').textContent.includes('확인 중')", timeout=60000)
        try:                                                   # 카드 3(SCE)의 상태 글까지 채워진 뒤(첫 화면 아래쪽 — 자리가 더 바뀌지 않게)
            await pc.page.wait_for_function("document.getElementById('sce_msg').textContent.trim().length > 0", timeout=10000)
        except Exception:  # noqa: BLE001 — 첫 화면에는 영향이 없다
            studio.log("주의: SCE 상태가 채워지지 않았습니다(첫 화면에는 보이지 않는 곳)")
        await pc.page.evaluate("() => document.fonts.load('600 14px \"Pretendard Variable\"').then(() => document.fonts.ready).then(() => true)")
        st = await pc.page.evaluate(_SETTINGS_STATE_JS)
        studio.log("환경설정 상태:", st)
        if st["pills"] != ["미설정"] * 3 or not st["keysEmpty"] or st["enc"] or st["msgShown"]:
            raise RuntimeError(f"환경설정이 처음 상태(키 세 줄 모두 미설정)가 아닙니다: {st}")
        if st["radios"] != ["Claude (Anthropic)", "ChatGPT (OpenAI)", "Gemini (Google)"] or st["checked"] != "claude":
            raise RuntimeError(f"제공자 라디오가 예상과 다릅니다: {st}")
        if st["scrollY"] != 0 or st["sceTop"] < st["vh"] or not st["font"]:
            raise RuntimeError(f"환경설정 화면 자리가 예상과 다릅니다(스크롤·개발 경로 칸·글꼴): {st}")
        await _check_visible(pc.page, "환경설정 첫 화면", studio, (port,))

        # 강조 대상(보이지 않는 기준 상자): ① 카드 2 의 제목 + 키 세 줄  ② 카드 1 의 제목 + 라디오 세 개
        a1 = await pc.page.evaluate(_ANCHOR_JS, ["__t4_keys", [".wrap > .card:nth-of-type(2) > h2", ".wrap > .card:nth-of-type(2) > .prow"]])
        a2 = await pc.page.evaluate(_ANCHOR_JS, ["__t4_pick", [".wrap > .card:nth-of-type(1) > h2", "#providers label.radio"]])
        studio.log("강조 자리:", a1, a2)
        if not a1 or not a2:
            raise RuntimeError("강조할 요소를 찾지 못했습니다")

        probe = os.environ.get("T4_PROBE_DIR")
        if probe:                                              # (작성 중 확인용) 강조 모양을 그림으로
            out = Path(probe)
            out.mkdir(parents=True, exist_ok=True)
            for name, target, label, pad in (("keys_anchor", "#__t4_keys", LABEL_KEYS, 8), ("keys_card", ".wrap > .card:nth-of-type(2)", LABEL_KEYS, 6),
                                             ("keys_card_pad2", ".wrap > .card:nth-of-type(2)", LABEL_KEYS, 2),
                                             ("pick_anchor", "#__t4_pick", LABEL_PICK, 8), ("pick_providers", "#providers", LABEL_PICK, 6),
                                             ("pick_card", ".wrap > .card:nth-of-type(1)", LABEL_PICK, 6)):
                await pc.highlight(target, seconds=30, label=label, pad=pad, scroll=False)
                await asyncio.sleep(0.6)
                await pc.page.screenshot(path=str(out / f"probe_{name}.png"))
                await pc.clear_highlights()
                await asyncio.sleep(0.4)

        # 커서는 카드 밖 오른쪽 여백에(줄·단추 위에 두지 않는다)
        rest1 = (1072.0, 372.0)
        rest2 = (1072.0, 150.0)
        await pc.page.mouse.move(*rest1)
        pc.cursor_at(*rest1)
        studio.chip(CHIP)
        await asyncio.sleep(0.5)                               # 화면이 멎은 뒤부터 찍는다

    # ---------------------------------------------------------------- s18 AI 는 골라서 켜는 선택 기능
    async with S.beat("s18_ai_optional.1"):
        t0 = studio.out_now()
        # 음성: 첫 문장 0.2~3.0초 · 둘째 문장 3.9~6.6초 → 강조도 그 박자로
        await _until(studio, t0 + 0.15)
        await pc.highlight("#__t4_keys", seconds=3.3, label=LABEL_KEYS, pad=8, scroll=False)
        await _until(studio, t0 + 3.30)
        glide = asyncio.ensure_future(pc.move_to(rest2, duration=0.62))
        await _until(studio, t0 + 3.62)
        await pc.highlight("#__t4_pick", seconds=max(2.4, need18 - 3.62 - 0.27), label=LABEL_PICK, pad=8, scroll=False)
        await glide
    await _check_visible(pc.page, "환경설정(강조 뒤)", studio, (port,))
    if blocked:
        studio.log("주의: 막은 바깥 요청:", blocked)

    # ---------------------------------------------------------------- s19 마무리 카드(3단계, 같은 카드 위에서)
    async def stages():
        card = studio.tracks["card"].page
        async with S.beat("s19_outro.1"):                      # 1단계는 studio.card() 가 띄운다
            pass
        async with S.beat("s19_outro.2"):
            studio.log("카드 2단계:", await card.evaluate(_SWAP_JS, CARD[1]))
        async with S.beat("s19_outro.3"):
            studio.log("카드 3단계:", await card.evaluate(_SWAP_JS, CARD[2]))
            await _check_visible(card, "마무리 카드", studio, (port,))
        S.summary()

    studio.chip(None)
    await studio.card(CARD[0]["title"], CARD[0]["lines"], kicker=CARD[0]["kicker"], theme="dark", seconds=1.0, prepare=stages())
    _drop_trailing_layout(studio)
