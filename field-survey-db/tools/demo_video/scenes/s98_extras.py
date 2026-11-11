# -*- coding: utf-8 -*-
"""도구 점검 2 — 스모크(s99)에 없는 기능을 실제 흐름으로 확인한다(최종 영상에는 넣지 않는다).

    python tools/demo_video/make_demo.py --scenes s98_extras --preview

  A. 데이터 추출: 파일 여러 개 끌어 놓기 → 긴 처리 배속 → 내려받기(download) → 엑셀을 표 그림으로(still_from_xlsx)
  B. 템플릿 디자이너: 끌기(drag)로 박스 그리기 → 새 탭(설명서)으로 찍는 대상 바꾸기(use_page)
  C. 데이터 입력: 디지털 양식 만들기(로컬 양식 서버) → 휴대전화에서 터치·한글 입력·보내기(대화 상자) → PC 에 기록 도착
  끝나면 만든 양식은 지우고, 도우미 data 를 상태 'extras' 로 저장한다(STATE_OUT 확인).
"""
import json
import urllib.request
from core.net import http_open  # http·https 전용(file:// 등 열지 않음)

SEED_TEMPLATE = True
STATE_OUT = "extras"
TEMPLATE = "야생조류 현장 조사표"


async def run(studio):
    pc = await studio.pc()
    ex = studio.examples
    studio.chip("점검 2 · 추가 기능")

    # ---------------- A. 추출 → 내려받기 → 엑셀 그림
    async with studio.paused():
        await pc.goto("/extract")
        await pc.wait_for("#tplUsed li")
    studio.caption("작성된 조사표 3건을 한꺼번에 올립니다")
    await pc.drop_file("#applyInput", [ex / f"작성예시_{i:02d}.pdf" for i in (1, 2, 3)])
    await studio.hold()
    studio.caption("추출이 끝날 때까지는 배속으로 줄입니다")
    await pc.click("#applyBtn")
    async with studio.fast(6):
        await pc.wait_for("#applyResult table.apply-table", timeout=180000)
    await pc.scroll_to("#applyResult", align="start")
    await studio.hold()
    xlsx = await pc.download("#applyResult .btn-download")
    png = studio.still_from_xlsx(xlsx, title=xlsx.name)
    studio.layout("still", image=png, title="내려받은 엑셀")
    studio.caption("내려받은 엑셀을 표 그림으로 보여 줍니다")
    await studio.hold(extra=0.5)
    studio.layout("pc")

    # ---------------- B. 끌어서 박스 그리기 + 새 탭
    async with studio.paused():
        await pc.goto("/pdf-designer")
        await pc.wait_for("#tplStart:not([hidden])")
        await pc.page.select_option("#startTplSel", TEMPLATE)
        await pc.page.click("#startTplBtn")
        await pc.page.wait_for_function("document.querySelectorAll('.pbox').length >= 10", timeout=30000)
        await pc.page.wait_for_function("[...document.querySelectorAll('#pageHost img')].every(i => i.complete && i.naturalWidth > 0)")
        await pc.scroll_to(".pdf-page", align="end")
    studio.caption("빈 곳을 끌어서 추출 칸을 직접 그립니다")
    n0 = await pc.page.locator(".pbox").count()
    box = await pc.page.locator(".pdf-page").bounding_box()
    y = min(600.0, box["y"] + box["height"] - 30)
    await pc.drag((box["x"] + box["width"] * 0.25, y - 26), (box["x"] + box["width"] * 0.6, y))
    n1 = await pc.page.locator(".pbox").count()
    studio.log(f"박스 수 {n0} → {n1}")
    assert n1 == n0 + 1, "끌어서 박스가 그려지지 않았습니다"
    await studio.hold()

    studio.caption("새 탭(설명서)으로 찍는 대상을 바꿉니다")
    home = pc.page
    await pc.scroll_to(0)
    async with pc.context.expect_page() as info:
        await pc.click("a.help")
    manual = await info.value
    await manual.wait_for_load_state("load")
    await pc.use_page(manual)
    await pc.scroll_to("h2#designer", align="start")
    await studio.hold()
    await pc.use_page(home)
    await manual.close()

    # ---------------- C. 디지털 양식 → 휴대전화 입력 → 기록 도착
    async with studio.paused():
        await pc.goto("/entry")
        await pc.wait_for("#tplSel option", state="attached")
        await pc.page.evaluate("document.getElementById('tplAlt').open = true")
        await pc.scroll_to("#tplSel", align="center")
    studio.caption("템플릿으로 디지털 입력 양식을 만듭니다")
    await pc.select("#tplSel", label=TEMPLATE)
    await pc.type("#titleInput", "가온천 봄철 탐조")
    await pc.click("#publishBtn")
    await pc.wait_for("#formDetail:not([hidden])", timeout=40000)
    share = await pc.page.input_value("#shareLink")
    form_id = share.split("/f/")[1].split("?")[0]
    studio.log("공유 링크:", share)
    await pc.highlight("#qrImg", seconds=2.0, label="휴대전화로 찍는 QR")
    await studio.hold()

    phone = await studio.phone()
    phone.answer("보낸 사람 이름", text="홍길동")
    values = dict(json.loads((ex / "entries.json").read_text(encoding="utf-8"))[2]["values"])
    values["조사지역"] = ""                              # 이 칸만 화면에서 직접 적는다(나머지 필수 칸은 '쓰던 기록'으로 미리 채워 둔다)
    async with studio.paused():
        await phone.goto(share)
        await phone.wait_for("#vapp:not([hidden])")
        # manual_shots.py 의 방식: 기기에 임시 저장된 '쓰던 기록'을 넣고 다시 열면 화면이 그 값을 칸에 그린다
        await phone.page.evaluate("""([k, v]) => { const s = JSON.stringify({v, ot: {}, t: Date.now()}); localStorage.setItem(k, s);
            const put = () => localStorage.setItem(k, s);
            window.addEventListener('pagehide', put); document.addEventListener('visibilitychange', put); }""",
                                  ["autodata_d_" + form_id, values])
        await phone.page.reload()
        await phone.wait_for("#vapp:not([hidden])")
        await phone.page.wait_for_function("[...document.querySelectorAll('.vpage img')].every(i => i.complete && i.naturalWidth > 0)")
        await phone.page.evaluate("const h = document.getElementById('vHelp'); if (h) h.hidden = true;")
    studio.layout("split", focus="phone")
    studio.caption("현장에서는 휴대전화로 조사표를 보며 입력합니다")
    await phone.tap('.vb[data-k="조사지역"]')
    await phone.page.wait_for_selector("#vText", state="visible", timeout=5000)
    await phone.type(None, "가온천 하류")
    await studio.hold()
    studio.caption("보내면 PC 의 실시간 기록에 바로 들어옵니다")
    await phone.tap("#vSend")
    await phone.page.wait_for_function("document.getElementById('vToast').textContent.includes('보냈습니다')", timeout=30000)
    studio.layout("split", focus="pc")
    await pc.scroll_to("#entryTable", align="center")
    await pc.page.wait_for_function("document.getElementById('countPill').textContent.startsWith('1')", timeout=40000)
    await pc.highlight("#entryTable", seconds=2.0, label="방금 보낸 기록")
    await studio.hold()

    # 시험 서버에 만든 양식은 지운다(도우미 API — manual_shots.py 와 같은 방식)
    async with studio.paused():
        req = urllib.request.Request(f"{studio.base}/api/forms/{form_id}/delete", data=b"{}", method="POST",
                                     headers={"content-type": "application/json"})
        with http_open(req, timeout=30) as r:
            studio.log("양식 삭제:", json.loads(r.read().decode("utf-8")))
    studio.layout("pc")
    studio.caption("점검 끝")
    await studio.hold()
