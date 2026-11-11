# -*- coding: utf-8 -*-
"""스모크 장면 — 녹화 도구의 기능을 한 번씩 쓴다(도구 점검용, 최종 영상에는 넣지 않는다).

    python tools/demo_video/make_demo.py --scenes s99_smoke --preview

카드 → 시작 화면에서 커서 이동·누르기 → 목록 고르기 → 빈 양식 PDF 끌어 놓기(초록 박스) → 강조 → 입력(한글 조합) →
대화 상자 → 스크롤 → 4배속 구간 → 잘라 내는 구간 → 휴대전화 쪽을 열어 split · phone 배치(터치·스크롤) → 그림(still).
내려받기·끌기·새 탭·실제 휴대전화 양식은 s98_extras 가 확인한다.
"""
SEED_TEMPLATE = True          # 디자이너 첫 화면의 '저장된 템플릿' 목록을 보여 주려고


async def run(studio):
    pc = await studio.pc()
    blank = studio.examples / "야생조류_현장조사표_빈양식.pdf"

    # 1) 카드 — 떠 있는 동안 시작 화면을 미리 연다
    await studio.card("녹화 도구 스모크", ["카드 · 커서 · 목록 · 끌어 놓기 · 강조 · 입력 · 대화 상자", "스크롤 · 배속 · 잘라 내기 · 분할 화면 · 그림"],
                      kicker="SMOKE TEST", seconds=2.6, prepare=pc.goto("/"))
    studio.chip("스모크 · 도구 점검")

    # 2) 시작 화면: 커서 이동 → 누르기(쪽 이동)
    studio.caption("시작 화면에서 디자이너로 들어갑니다")
    await pc.move_to('a.card[href="/extract"]')
    await pc.click('a.card[href="/pdf-designer"]')
    await pc.wait_for("#tplStart:not([hidden])")
    await studio.hold()

    # 3) 목록 고르기(펼친 모습이 보여야 한다)
    studio.caption("저장된 템플릿 목록을 펼쳐 고릅니다")
    await pc.select("#startTplSel", label="야생조류 현장 조사표")
    await studio.hold()

    # 4) 파일 끌어 놓기 → 초록 박스 + 강조
    studio.caption("빈 양식 PDF 를 끌어다 놓으면\n칸을 자동으로 잡습니다")
    await pc.drop_file("#dropzone", blank)
    await pc.page.wait_for_function("document.querySelectorAll('.pbox').length >= 5", timeout=60000)
    await pc.page.wait_for_function("[...document.querySelectorAll('#pageHost img')].every(i => i.complete && i.naturalWidth > 0)")
    studio.mark("boxes")
    await pc.highlight("#pageHost", seconds=1.6, label="자동으로 잡은 칸")
    await studio.hold()

    # 5) 입력(한글 조합) + 강조(나머지를 어둡게)
    studio.caption("템플릿 이름을 한 글자씩 적습니다")
    await pc.type("#tplName", "야생조류 A1", clear=True)
    await pc.highlight("#saveBtn", seconds=1.2, label="저장", dim=True)
    await studio.hold()

    # 6) 대화 상자(취소) — '전체 지우기'
    studio.caption("대화 상자도 영상에 보입니다")
    pc.answer("모두 지울까요", accept=False)
    await pc.click("#clearBtn")
    await studio.hold()

    # 7) 스크롤 + 배속 + 잘라 내기
    studio.caption("부드러운 스크롤, 긴 대기는 배속")
    await pc.scroll_to(".steps-bottom", align="start")
    async with studio.fast(4):
        await pc.scroll_by(-260, duration=2.4)
        await pc.scroll_by(260, duration=2.4)
    async with studio.paused():                 # 이 구간(쪽 맨 위로 돌아가기 2초)은 영상에 없다
        await pc.scroll_to(0, duration=1.0)
        await studio.wait(1.0)
    await studio.hold()

    # 8) 휴대전화: 분할 화면 → 크게
    phone = await studio.phone()
    async with studio.paused():
        await phone.goto(studio.forms_origin + "/manual")
        await phone.wait_for("h1")
    studio.layout("split", focus="phone")
    studio.caption("휴대전화와 PC 를 나란히")
    await phone.tap("h2#start")
    await phone.scroll_to("h2#install", align="start")
    await studio.hold()
    studio.layout("phone", title="휴대전화를 크게", lines=["옆에 설명 글을 붙일 수 있습니다", "터치한 자리에는 원이 표시됩니다"], kicker="PHONE")
    studio.caption("휴대전화만 크게, 옆에 설명 글")
    await phone.tap("h2#install")
    await studio.hold()

    # 9) 그림(still) — 천천히 확대
    png = studio.still_from_pdf(studio.examples / "작성예시_01.pdf", dpi=170)
    studio.layout("still", image=png, zoom=(1.0, 1.3), pan=((0.5, 0.2), (0.5, 0.36)), seconds=2.3, title="작성 예시 PDF")
    studio.caption("그림은 화면에 맞춰 천천히 확대합니다")
    await studio.hold()
