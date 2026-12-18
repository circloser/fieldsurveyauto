# -*- coding: utf-8 -*-
"""교육 영상 2편 — 현장 조사자: 가입 → 공지·내 할 일 → 기록하기 → 보내기 → 보완 요청 고치기.

    python tools/demo_video/make_demo.py --scenes e2_field --preview
"""
import asyncio
from datetime import date

from . import _edu as E

SEED_TEMPLATE = True
CHIP = "파트 3 · ② 조사자 화면"
STEPS = ["① 가입 링크로 가입", "② 공지 · 내 할 일 확인", "③ 조사표 보며 기록", "④ 보완 요청 고치기"]
NOTE = "관찰 시각(시작·종료)을 다시 확인해 주세요."

LINES = [
    "현장 조사자는 휴대전화 하나면 됩니다.",
    "관리자에게 받은 가입 링크나 QR 을 엽니다.",
    "이름과 소속을 적습니다.",
    "PIN 은 숫자 4~8자리로, 두 번 적습니다.",
    "[가입하기]를 누르면 바로 로그인됩니다.",
    "맨 위에는 관리자가 올린 공지가 보입니다.",
    "'내 할 일'에는 맡은 구역과 기간이 나옵니다.",
    "[기록하기]를 누르면 조사표가 열립니다.",
    "종이 조사표와 같은 모양입니다.\n칸을 누르고 아래 입력 칸에 적습니다.",
    "다 적었으면 [기록 보내기]를 누릅니다.",
    "포털로 돌아오면 '내 기록'에\n방금 보낸 기록이 있습니다.",
    "관리자가 보완을 요청하면\n빨간 메모로 알려 줍니다.",
    "[고치기]를 누르면 보낸 값이 채워진 채 열립니다.",
    "위에 보완 요청 내용이 계속 보입니다.",
    "고칠 칸을 바로잡고 다시 보냅니다.",
    "기록에 '보완해 보냄'이 붙고,\n관리자가 다시 검토합니다.",
    "다른 휴대전화에서도 같은 이름과 PIN 으로\n로그인하면 내 기록을 보고 고칠 수 있습니다.",
    "함께 쓰는 휴대전화라면\n다 쓴 뒤 [로그아웃]을 누릅니다.",
]


async def run(studio):
    T = E.Talk(studio)
    async with studio.paused():                         # 음성 미리 만들기(영상에서 잘라 낸다)
        await asyncio.to_thread(E.warm, LINES)
    b, o = studio.base, studio.forms_origin
    async with studio.paused():
        ctx = await asyncio.to_thread(E.setup_project, studio)
        pid, form = ctx["pid"], ctx["form"]
        await asyncio.to_thread(E.http, "POST", f"{b}/api/projects/{pid}/settings",
                                {"start": "2026-12-01", "end": "2027-02-28", "goal": 60,
                                 "notice": "비 예보가 있는 날은 조사를 쉽니다.\n사진은 개체가 잘 보이게 찍어 주세요."})
        phone = await studio.phone()
        await phone.goto(f"{o}/p/{pid}?j={ctx['code']}")
        await phone.wait_for("#fJoin:not([hidden])")
        await E.opening(studio, '② 조사자가 보는 화면', ['휴대전화로 가입하고, 조사표를 보며 기록하고,', '보완 요청을 받아 고쳐 보냅니다'], kicker='파트 3')
    studio.chip(CHIP)
    await studio.card("② 조사자가 보는 화면", ["휴대전화로 가입하고, 조사표를 보며 기록하고,", "보완 요청을 받아 고쳐 보냅니다"], kicker="파트 3")
    studio.layout("phone", title="현장 조사자", lines=STEPS, kicker="파트 3 · ②")
    await T.line(LINES[0])
    T.say(LINES[1])
    await phone.highlight("#fJoin", seconds=2.2, label="가입 화면")
    await T.done()
    T.say(LINES[2])
    await phone.tap("#jName")
    await phone.type(None, "김하늘")
    await phone.tap("#jOrg")
    await phone.type(None, "가온생태연구소")
    await T.done()
    T.say(LINES[3])
    await phone.tap("#jPin")
    await phone.type(None, "2468", ime=False)
    await phone.tap("#jPin2")
    await phone.type(None, "2468", ime=False)
    await T.done()
    T.say(LINES[4])
    await phone.tap("#jGo")
    await phone.wait_for("#in:not([hidden])", timeout=30000)
    await T.done()

    # 관리자가 배정을 해 둔 상태로(PC 에서 하는 일 — 5편)
    async with studio.paused():
        _, d = await asyncio.to_thread(E.http, "GET", f"{b}/api/projects/{pid}")
        mid = next(m["id"] for m in d["members"] if m["name"] == "김하늘")
        await asyncio.to_thread(E.http, "POST", f"{b}/api/projects/{pid}/members/{mid}",
                                {"assign": {"zones": "북쪽 여울, 동쪽 갈대밭", "from": "2026-12-15", "to": "2027-01-31", "note": "오전 조사"}})
        await phone.page.reload()
        await phone.wait_for("#todoCard:not([hidden])", timeout=20000)
    studio.layout("phone", title="현장 조사자", lines=STEPS, kicker="파트 3 · ②")
    T.say(LINES[5])
    await phone.highlight("#noticeCard", seconds=2.5, label="공지")
    await T.done()
    T.say(LINES[6])
    await phone.highlight("#todoCard", seconds=2.5, label="내 할 일")
    await T.done()

    studio.layout("phone", title="현장 조사자", lines=STEPS, kicker="파트 3 · ②")
    T.say(LINES[7])
    await phone.tap("#forms a.btn")
    await phone.wait_for("#vapp:not([hidden])", timeout=30000)
    values = dict(E.entries()[0]["values"])
    values.update({"조사지역": "", "조사자": "김하늘", "조사일자": date.today().isoformat()})
    async with studio.paused():
        await phone.page.evaluate("""([k, v]) => { const s = JSON.stringify({v, ot: {}, t: Date.now()}); localStorage.setItem(k, s);
            const put = () => localStorage.setItem(k, s);
            window.addEventListener('pagehide', put); document.addEventListener('visibilitychange', put); }""",
                                  ["autodata_d_" + form["id"], values])
        await phone.page.reload()
        await phone.wait_for("#vapp:not([hidden])")
        await phone.page.wait_for_function("[...document.querySelectorAll('.vpage img')].every(i => i.complete && i.naturalWidth > 0)")
        await phone.page.evaluate("const h = document.getElementById('vHelp'); if (h) h.hidden = true;")
    await T.done()
    T.say(LINES[8])
    await phone.tap('.vb[data-k="조사지역"]')
    await phone.page.wait_for_selector("#vText", state="visible", timeout=5000)
    await phone.type(None, "○○습지 북쪽 여울")
    await T.done()
    T.say(LINES[9])
    await phone.tap("#vSend")
    await phone.page.wait_for_function("document.body.innerText.includes('보냈습니다')", timeout=30000)
    await T.done()

    T.say(LINES[10])
    await phone.goto(f"{o}/p/{pid}")
    await phone.wait_for("#mine .ent", timeout=30000)
    await phone.scroll_to("#mine", align="center")
    await phone.highlight("#mine .ent", seconds=2.2, label="내 기록")
    await T.done()

    # 관리자 PC 에서 보완 요청(6편에서 자세히)
    async with studio.paused():
        tok = await phone.page.evaluate(f"JSON.parse(localStorage.getItem('autodata_ms_{pid}')).token")
        _, mine = await asyncio.to_thread(E.http, "GET", f"{o}/api/forms/{form['id']}/mine", None, {"x-member": f"{pid}.{tok}"})
        eid = mine["entries"][0]["id"]
        await asyncio.to_thread(E.http, "POST", f"{b}/api/forms/{form['id']}/sync")
        await asyncio.to_thread(E.http, "POST", f"{b}/api/forms/{form['id']}/approve", {"entry": eid, "fix": True, "name": "박담당", "note": NOTE})
        await phone.page.reload()
        await phone.wait_for("#mine .fixnote", timeout=30000)
        await phone.page.evaluate("document.getElementById('mine').scrollIntoView({block: 'center'})")
    studio.layout("phone", title="현장 조사자", lines=STEPS, kicker="파트 3 · ②")
    T.say(LINES[11])
    await phone.highlight("#mine .fixnote", seconds=2.5, label="보완 요청")
    await T.done()
    T.say(LINES[12])
    await phone.tap("#mine a.btn")
    await phone.wait_for("#vapp:not([hidden])", timeout=30000)
    await phone.page.wait_for_function("[...document.querySelectorAll('.vpage img')].every(i => i.complete && i.naturalWidth > 0)")
    await T.done()
    T.say(LINES[13])
    note = phone.page.locator("div", has_text="보완 요청(").last
    await phone.highlight(note, seconds=2.4, label="고칠 점")
    await T.done()
    T.say(LINES[14])
    await phone.tap('.vb[data-k="특이사항"]')
    await studio.wait(0.4)
    await phone.type(None, "관찰 09:05~11:20, 갈대밭에서 어린 새 2마리", clear=True)
    await phone.tap("#vSend")
    await phone.page.wait_for_function("document.body.innerText.includes('보냈습니다')", timeout=30000)
    await T.done()

    T.say(LINES[15])
    await phone.goto(f"{o}/p/{pid}")
    await phone.page.wait_for_function("document.getElementById('mine').innerText.includes('보완해 보냄')", timeout=30000)
    await phone.scroll_to("#mine", align="center")
    await phone.highlight(phone.page.locator("#mine .tagx", has_text="보완해 보냄").first, seconds=2.4, label="다시 검토")
    await T.done()
    T.say(LINES[16])
    await phone.scroll_to("#who", align="center")
    await phone.highlight("#who", seconds=2.4, label="로그인한 사람")
    await T.done()
    T.say(LINES[17])
    await phone.highlight("#outBtn", seconds=2.2, label="로그아웃")
    await T.done()
    await studio.card("② 정리", ["가입 링크로 가입 → [기록하기] → [기록 보내기]", "보완 요청은 '내 기록'에서 [고치기]",
                               "신호 없는 곳에서는 기기에 저장했다가 자동으로 보냅니다"], kicker="파트 3", seconds=6)
    async with studio.paused():
        await asyncio.to_thread(E.http, "POST", f"{b}/api/forms/{form['id']}/delete", {})
