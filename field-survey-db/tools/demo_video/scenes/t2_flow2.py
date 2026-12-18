# -*- coding: utf-8 -*-
"""take t2_flow2 — 흐름 2 · 조사표 3장을 엑셀로 (구성안 s07_card2 · s08_f2_originals · s09_f2_extract · s10_f2_excel)

    python tools/demo_video/make_demo.py --scenes t2_flow2 --preview

상태 'tpl'(화면으로 저장한 템플릿 '야생조류 현장 조사표' 17개)을 이어받는다. 예제 템플릿을 미리 넣지 않는다.
  카드 → 원본 3장 그림 → 템플릿 디자이너 맨 위에서 [데이터 추출 관리] 탭 → 보안 안내 → 파일 3개 → [추출 + 엑셀 만들기]
  → 결과(9행 · 이상치 2건) → [엑셀 다운로드] → 받은 엑셀 그림(전체 → 원본과 대조 → 현장사진 열 확대)
그림은 scenes/_t2_stills.py 가 만든다(엑셀 그림은 이 take 에서 내려받은 xlsx 로). 자막·시간은 script.Script 가 구성안에서 가져온다.
"""
import asyncio
import os
import re

from tools.demo_video.script import Script

from . import _t2_stills as stills

STATE_IN = "tpl"

CHIP = "흐름 2 · 조사표 3장을 엑셀로"
CARD = {"kicker": "흐름 2", "title": "조사표 3장을 엑셀로", "lines": ["[데이터 추출 관리] · 시작 화면의 3번 메뉴"], "theme": "green", "foot": None}
EDU = os.environ.get("AUTODATA_EDU") == "1"                      # 교육 영상판: 공모전 도입 카드를 빼고 표지를 '파트'로
if EDU:
    CHIP = "파트 1 · 조사표를 엑셀로"
    CARD = {"kicker": "파트 1 · ②", "title": "쌓인 조사표를 한꺼번에 엑셀로", "lines": ["[데이터 추출 관리] · 템플릿으로 여러 장을 한 번에"], "theme": "green", "foot": None}
TITLE_ORIGINALS = "작성예시_01~03.pdf · 작성된 조사표 3장(가상의 예제)"
TITLE_EXCEL = "받은 엑셀 · 열 너비를 맞추고 메모를 펼친 모습"
TITLE_COMPARE = "원본 작성예시_02.pdf 와 받은 엑셀"
TEMPLATE = "야생조류 현장 조사표"

# 커서가 쉬는 자리(CSS 픽셀, 1280×640) — 단추·줄·강조 테두리 밖의 빈 곳
REST_DESIGNER = (1108, 432)        # 템플릿 디자이너 맨 위: '양식 불러오기' 카드 오른쪽 바탕
REST_TOP = (1122, 226)             # 데이터 추출 관리 맨 위: 보안 안내 상자 오른쪽 바탕
REST_FILES = (438, 118)            # 파일 입력 칸 오른쪽 빈 곳
REST_RESULT = (1150, 549)          # 결과 아래 3번 카드의 빈 곳

LEAK = re.compile(r"127\.0\.0\.1|localhost|:\d{4,5}\b|[A-Za-z]:[\\/]|demo_video|\\Users\\|/Users/|singl", re.I)
NAMES_OK = {"홍길동", "김영희", "이철수"}

READY_JS = """() => document.fonts.ready.then(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true)))))"""
TEXT_JS = """() => [document.title, document.body.innerText,
    ...[...document.querySelectorAll('input,textarea,select')].map((e) => (e.type === 'file' ? '' : e.value || '')),
    ...[...document.querySelectorAll('a[href]')].filter((a) => a.offsetParent).map((a) => a.textContent)].join('\\n')"""


async def leak_check(studio, pc, where: str) -> None:
    """지금 쪽에 보이는 글자·입력 값에 주소·포트·경로가 없는지 본다(기록에 남긴다)."""
    text = await pc.page.evaluate(TEXT_JS)
    port = studio.base.rsplit(":", 1)[-1]
    hits = sorted(set(LEAK.findall(text)) | ({port} if port in text else set()))
    studio.log(f"노출 검사[{where}]: 글자 {len(text)}자 · " + ("걸린 것 없음" if not hits else f"걸림 {hits}"))
    if hits:
        raise RuntimeError(f"화면에 나오면 안 되는 글자가 있습니다({where}): {hits}")


def xlsx_check(studio, xlsx) -> dict:
    """받은 엑셀의 내용 확인 — 9행 · 주황 칸 · 사진 · 금지 글자 없음(그림에 나오는 글자는 모두 이 칸 값이다)."""
    from openpyxl import load_workbook
    wb = load_workbook(str(xlsx))
    ws = wb.worksheets[0]
    heads = [c.value for c in ws[1]]
    cells = [str(c.value) for row in ws.iter_rows() for c in row if c.value is not None]
    notes = [c.comment.text for row in ws.iter_rows() for c in row if c.comment]
    bad = sorted({m for s in cells + notes + [ws.title] for m in LEAK.findall(s)})
    marked = [c.coordinate for row in ws.iter_rows(min_row=2) for c in row if c.fill is not None and c.fill.fill_type == "solid"]
    people = {str(ws.cell(r, heads.index(h) + 1).value) for h in ("조사자", "확인자") if h in heads for r in range(2, ws.max_row + 1)}
    info = {"sheet": ws.title, "rows": ws.max_row - 1, "cols": ws.max_column, "heads": heads, "marked": marked,
            "images": len(getattr(ws, "_images", [])), "people": sorted(people), "bad": bad}
    studio.log(f"받은 엑셀: 시트 '{info['sheet']}' · 자료 {info['rows']}행 · {info['cols']}열 · 주황 칸 {marked} · 그림 {info['images']}장 · "
               f"이름 {info['people']} · 금지 글자 {'없음' if not bad else bad}")
    studio.log("  머리글: " + ", ".join(str(h) for h in heads))
    if info["rows"] != 9 or bad or not people <= NAMES_OK:
        raise RuntimeError(f"받은 엑셀이 예상과 다릅니다: {info}")
    return info


def _patient_capture():
    """도구 결함 돌아가기(보고함): rec.Track._start_capture 는 프레임 받는 프로세스의 READY 를 25초만 기다린다.
    다른 담당들이 동시에 녹화·합성하는 동안은 파이썬 프로세스가 뜨는 데만 25초를 넘기는 일이 있어(실측 16초~) 장면이 처음에
    실패한다. 이 take 동안만 같은 일을 90초 기다리고, 그래도 안 뜨면 그 프로세스를 끄고 한 번 더 띄운다."""
    import sys as _sys
    from tools.demo_video import rec

    orig = rec.Track._start_capture

    async def start(self) -> None:
        st = self.studio
        fmt = ["--format", "jpeg", "--quality", "95"] if self.kind == "card" else ["--format", st.frame_format]
        args = [_sys.executable, "-m", "tools.demo_video.capture", "--port", str(self.debug_port), "--target", self._target,
                "--out", str(st.take_dir), "--name", self.name, "--t0", repr(st._t0), *fmt]
        for attempt in (1, 2):
            t = st.now()
            self._cap = rec._Proc(args, None, st._job, stdin=True)
            line = await asyncio.to_thread(self._cap.wait_line, "READY", 90.0)
            if line is not None:
                st.log(f"[{self.name}] 프레임 받는 프로세스 준비 {st.now() - t:.1f}초(시도 {attempt})")
                self._cap.send(f"gap {st._gap()}")
                return
            st.log(f"[{self.name}] 프레임 받는 프로세스가 90초 안에 뜨지 않음(시도 {attempt}) — 끄고 다시")
            self._cap.stop(2.0)
        raise RuntimeError(f"[{self.name}] 프레임 받는 프로세스가 뜨지 않았습니다:\n{self._cap.tail()}")

    rec.Track._start_capture = start
    return lambda: setattr(rec.Track, "_start_capture", orig)


async def run(studio):
    restore = _patient_capture()
    try:
        await _run(studio)
    finally:
        restore()


async def _run(studio):
    S = Script(studio)
    ex = studio.examples
    files = [ex / f"작성예시_{i:02d}.pdf" for i in (1, 2, 3)]
    art = studio.take_dir / "art"                     # 이 take 가 만든 그림(ASCII 경로)

    # ------------------------------------------------------------ 준비(영상에서 잘린다)
    async with studio.paused():
        pc = await studio.pc()
        # 도우미 데우기 — 갓 켠 도우미는 첫 환경 점검이 오래 걸린다(그동안 다른 요청도 굼뜨다)
        for path in ("/api/env_status", "/api/pdf/ai_status", "/api/designer/templates"):
            try:                                       # PC 가 바쁠 때(다른 녹화·합성 동시 진행) 첫 환경 점검이 3분을 넘기기도 한다
                r = await pc.context.request.get(studio.base + path, timeout=300000)
                studio.log(f"데우기 {path}: {r.status}")
            except Exception as e:  # noqa: BLE001 — 데우기는 실패해도 화면은 쓸 수 있다(템플릿 확인은 아래에서 따로)
                studio.log(f"데우기 {path}: 시간 넘김({type(e).__name__}) — 계속")
        names = (await (await pc.context.request.get(studio.base + "/api/designer/templates")).json()).get("templates") or []
        if names != [TEMPLATE]:
            raise RuntimeError(f"상태 'tpl' 의 템플릿이 예상과 다릅니다: {names}")
        # 템플릿 디자이너 맨 위(카드 뒤에서 기다리는 화면)
        await pc.goto("/pdf-designer")
        await pc.wait_for("#dropzone")
        await pc.wait_for("#tplStart:not([hidden])")
        await pc.page.evaluate(READY_JS)
        try:
            await pc.page.wait_for_load_state("networkidle", timeout=20000)
        except Exception:  # noqa: BLE001 — 화면은 이미 쓸 수 있다
            pass
        await pc.page.evaluate("window.scrollTo(0, 0)")
        await leak_check(studio, pc, "템플릿 디자이너 맨 위")
        pc.cursor_at(*REST_DESIGNER)
        # 그림 ① 원본 3장
        o = await asyncio.to_thread(stills.make_originals, ex, art / "originals3.png")
        studio.log(f"원본 3장 그림: 줄 수 {o['rows']} · 쪽 {o['page_px']}px")
        if o["rows"] != [3, 2, 4]:
            raise RuntimeError(f"관찰 기록 줄 수가 구성안(3·2·4)과 다릅니다: {o['rows']}")
        # 영상 첫 프레임 — 합성은 0초에 아직 배치가 없으면 PC 쪽의 첫 프레임(빈 흰 화면)을 그린다. 카드가 뜨기 직전 모습(초록 바탕)을
        # 그림으로 받아 0초의 배치로 넣어 둔다(도구 결함 돌아가기 — 보고함).
        card = await studio._card_track()
        await card.page.evaluate("d => window.setCard(d)", CARD)
        await asyncio.sleep(0.3)
        await card.page.screenshot(path=str(art / "card_bg.png"))
        studio.layout("still", image=art / "card_bg.png", fit="cover")
        studio.events[-1]["t"] = 0.0
        # 카드가 내려가면 바로 이 그림이 보이게(카드는 끝날 때 '이전 배치'로 돌아간다). 다만 0초에 이 배치가 실제로 놓이면
        # 카드가 이 그림에서 교차 전환으로 떠올라 첫 0.3초에 원본 그림이 비친다 → 배치 기록은 빼고 '이전 배치'로만 남긴다.
        studio.layout("still", image=o["path"], fit="cover", title=TITLE_ORIGINALS)
        ev = studio.events.pop()
        assert ev.get("type") == "layout" and ev.get("kind") == "still", ev
    studio.chip(CHIP)

    # ------------------------------------------------------------ s07 흐름 카드 2
    b = S.show("s07_card2.1")
    await studio.card(CARD["title"], CARD["lines"], seconds=S.need(b), kicker=CARD["kicker"], theme=CARD["theme"])
    await S.done()

    # ------------------------------------------------------------ s08 원본 3장(그림은 카드가 내려가며 이미 떠 있다)
    async with S.beat("s08_f2_originals.1"):
        pass

    # ------------------------------------------------------------ s09 파일 3개 올려 추출
    studio.layout("pc")
    async with S.beat("s09_f2_extract.1"):
        await studio.wait(0.6)
        await pc.click("nav.tabbar a[href='/extract']", at=(0.74, 0.62), scroll=False, pause=0.1, duration=0.7)
        async with studio.paused():                    # 쪽이 다 그려질 때까지는 잘라 낸다
            await pc.page.wait_for_url("**/extract", timeout=30000)
            await pc.wait_for("#tplUsed li.tpl-item")
            await pc.page.evaluate(READY_JS)
            try:
                await pc.page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:  # noqa: BLE001
                pass
            await pc.page.evaluate(READY_JS)
            tpl = (await pc.page.inner_text("#tplUsed")).strip()
            studio.log(f"데이터 추출 관리: 템플릿 줄 '{tpl}' · scrollY {await pc.page.evaluate('Math.round(scrollY)')}")
            await leak_check(studio, pc, "데이터 추출 관리 맨 위")
            await asyncio.sleep(0.25)
        await studio.wait(0.5)
        await pc.move_to(REST_TOP, duration=0.5)

    async with S.beat("s09_f2_extract.2"):
        await studio.wait(0.3)
        await pc.highlight(".security-badge", seconds=3.5, scroll=False)

    async with S.beat("s09_f2_extract.3"):
        y = await pc.page.evaluate("Math.round(document.querySelector('.steps-bottom .step-card:nth-of-type(2)').getBoundingClientRect().top + scrollY) - 12")
        await pc.scroll_to(y, duration=0.75)
        await pc.click("#applyInput", at=(0.22, 0.58), real=False, scroll=False, duration=0.65)
        async with studio.paused():                    # 파일 고르는 창은 찍히지 않는다 — 고른 결과만 이어 붙인다
            await pc.page.set_input_files("#applyInput", [str(f) for f in files])
            await pc.page.wait_for_function("document.getElementById('applyInput').files.length === 3")
            await pc.page.evaluate(READY_JS)
            studio.log(f"파일 3개 선택 · scrollY {await pc.page.evaluate('Math.round(scrollY)')}(목표 {y})")
            await asyncio.sleep(0.25)
        await pc.highlight("#applyInput", seconds=2.5, label="작성예시_01.pdf · 02 · 03", scroll=False)
        await studio.wait(0.45)
        await pc.move_to(REST_FILES, duration=0.45)

    async with S.beat("s09_f2_extract.4"):
        await studio.wait(0.2)
        await pc.click("#applyBtn", at=(0.6, 0.62), scroll=False, pause=0.0, duration=0.5)
        t_click = studio.now()
        result = asyncio.ensure_future(_wait_result(pc))
        try:                                           # '추출하는 중…' 덮개를 1.2초쯤 보여 주고
            await asyncio.wait_for(asyncio.shield(result), 1.0)
        except asyncio.TimeoutError:
            async with studio.paused():                # 그 뒤 결과가 뜰 때까지는 잘라 낸다
                await result
                await asyncio.sleep(0.25)
        studio.log(f"추출: 누른 뒤 결과까지 {studio.now() - t_click:.1f}초(실제)")
        await studio.wait(0.3)
        await pc.move_to(REST_RESULT, duration=0.5)
        async with studio.paused():
            text = await pc.page.inner_text("#applyResult")
            studio.log("결과: " + " | ".join(s.strip() for s in text.splitlines() if s.strip()))
            fits = await pc.page.evaluate("(() => { const r = document.getElementById('applyResult').getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; })()")
            if "9행 처리" not in text or "이상치 2건" not in text or not fits:
                raise RuntimeError(f"추출 결과가 구성안과 다릅니다(화면 안에 다 보임: {fits}): {text!r}")
            await leak_check(studio, pc, "추출 결과")

    async with S.beat("s09_f2_extract.5"):
        await studio.wait(0.3)
        await pc.highlight("#applyResult > p.muted:first-child", seconds=4.0, scroll=False)

    async with S.beat("s09_f2_extract.6"):
        await studio.wait(0.3)
        await pc.highlight("#applyResult > p:not(.muted)", seconds=3.0, scroll=False)

    async with S.beat("s09_f2_extract.7"):
        await studio.wait(0.5)
        # pc.download 와 같은 일 — 다만 누른 뒤 파일이 다 오기까지(실측 ~20초)는 잘라 낸다
        async with pc.page.expect_download(timeout=180000) as dl_info:
            await pc.click("#applyResult .btn-download", at=(0.6, 0.62), scroll=False, duration=0.7)
        await studio.wait(0.4)
        await pc.move_to(REST_RESULT, duration=0.5)
        async with studio.paused():                    # 받은 xlsx 로 엑셀 그림 · 대조 그림을 만든다(Excel 은 창 없이, 새 인스턴스)
            dl = await dl_info.value
            xlsx = studio.take_dir / "downloads" / (dl.suggested_filename or "download.xlsx")
            xlsx.parent.mkdir(parents=True, exist_ok=True)
            await dl.save_as(str(xlsx))
            studio.log(f"[pc] 내려받음: {xlsx.name} ({xlsx.stat().st_size:,} 바이트)")
            xlsx_check(studio, xlsx)
            r = await asyncio.to_thread(stills.make_excel_stills, xlsx, ex, art)
            e = r["excel"]
            studio.log(f"엑셀 그림: Excel {e.get('excel_version')} · 내보내기 {e.get('t_export_ms')}ms · 남은 Excel {e.get('excel_pids_left_after_quit')} · "
                       f"PDF {r['geom']['pages']}쪽 · 글자 {r['font_px']}px · 사진 열 {r['photo_col']} · 확대 {r['zoom']:.2f}배 "
                       f"({r['from_col']}열부터, 가운데 {r['pan'][0]:.3f},{r['pan'][1]:.3f})")
            c = r["compare_info"]
            studio.log(f"대조 그림: 엑셀 {c['rows']}행 · A~{c['last_col']}열 · 주황 칸 {c['orange_cells']} · 메모 {c['notes']} · 배율 {c['px_per_pt']}")
            if c["rows"] != [5, 6] or c["orange_cells"] != 2 or r["geom"]["pages"] != 1:
                raise RuntimeError(f"엑셀 그림이 구성안과 다릅니다: {c}")

    # ------------------------------------------------------------ s10 받은 엑셀 — 원본과 나란히 확인
    studio.layout("still", image=r["full"], fit="cover", title=TITLE_EXCEL)
    async with S.beat("s10_f2_excel.1"):
        pass

    studio.layout("still", image=r["compare"], fit="cover", title=TITLE_COMPARE)
    async with S.beat("s10_f2_excel.2"):
        pass

    studio.layout("still", image=r["zoom_image"], fit="cover", title=TITLE_EXCEL, zoom=(1.0, r["zoom"]),
                  pan=((0.5, 0.5), r["pan"]), seconds=1.2)
    async with S.beat("s10_f2_excel.3"):
        pass

    S.summary()


async def _wait_result(pc) -> None:
    await pc.page.wait_for_selector("#applyResult table.apply-table", timeout=180000)
    await pc.page.wait_for_selector("#overlay", state="hidden", timeout=30000)
    await pc.page.evaluate(READY_JS)
