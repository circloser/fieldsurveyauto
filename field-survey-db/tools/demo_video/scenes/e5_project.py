# -*- coding: utf-8 -*-
"""교육 영상 5편 — 조사 프로젝트 운영: 만들기 → 양식 넣기 → 가입 링크 → 명단 일괄 등록 → 기간·목표 → 공지 → 배정 → 부관리자 → 넘기기."""
import asyncio

from . import _edu as E

SEED_TEMPLATE = True
CHIP = "파트 3 · ① 프로젝트 만들기와 운영"
ROSTER = "이름,소속,자격번호\n김하늘,가온생태연구소,조류-2031\n이나래,가온생태연구소,\n최바다,○○대학교 생태학과,\n정우람,시민조사단,\n"

LINES = [
    "여러 사람이 함께 조사하면 조사 프로젝트를 만듭니다.",
    "[데이터 입력 관리]의 '조사 프로젝트' 칸에서 시작합니다.",
    "프로젝트 이름, 내 이름, 비밀번호를 적고 [만들기]를 누릅니다.",
    "만든 사람이 가장 큰 권한을 갖습니다.",
    "만들어 둔 양식을 고르고 [프로젝트에 넣기]를 누릅니다.",
    "조사자에게는 이 가입 링크나 QR 을 보냅니다.",
    "조사자가 많으면 명단 엑셀로 한꺼번에 등록합니다.",
    "이름, 소속, 자격번호를 확인하고 [등록]을 누릅니다.",
    "계정마다 처음 PIN 이 만들어집니다.\nPIN 표를 받아 각자에게 알려 줍니다.",
    "처음 로그인하면 나만 아는 PIN 으로 바꾸라고 안내합니다.",
    "조사 기간과 목표 건수를 정하고 저장합니다.",
    "끝나는 날 다음 날 0시에 입력이 자동으로 닫힙니다.\n기간을 늘리면 다시 열립니다.",
    "공지를 올리면 조사자 포털과 입력 화면 위에 보입니다.",
    "[배정]으로 조사자마다 맡을 구역과 기간을 정합니다.",
    "조사자 포털의 '내 할 일'에 그대로 보입니다.",
    "소속과 자격번호는 조사표의 해당 칸에 자동으로 들어갑니다.",
    "다른 PC 의 담당자는 초대 코드로 부관리자가 됩니다.",
    "인사이동 때는 [만든 사람 넘기기]로 권한을 넘깁니다.",
]


async def remask(pc, studio):
    await pc.page.wait_for_timeout(300)
    await E.mask(pc, studio)


async def run(studio):
    T = E.Talk(studio)
    async with studio.paused():                         # 음성 미리 만들기(영상에서 잘라 낸다)
        await asyncio.to_thread(E.warm, LINES)
    b, o = studio.base, studio.forms_origin
    roster = studio.take_dir / "조사자명단.csv"
    roster.write_text(ROSTER, encoding="utf-8-sig")
    async with studio.paused():
        await asyncio.to_thread(E.http, "POST", f"{b}/api/forms/publish", {"template": E.TEMPLATE, "title": "○○습지 조류 조사표"})
        pc = await studio.pc()
        await pc.goto("/entry")
        await pc.wait_for("#projPick [data-pid]", state="attached")
        await pc.page.evaluate("document.getElementById('projCard').scrollIntoView({block: 'start'})")
        await E.opening(studio, '① 프로젝트 만들기와 운영', ['프로젝트 만들기 · 조사자 등록', '기간 · 목표 · 공지 · 배정', '부관리자 · 권한 넘기기'], kicker='파트 3')
    studio.chip(CHIP)
    await E.card(studio, T, LINES[0], "① 프로젝트 만들기와 운영", ["프로젝트 만들기 · 조사자 등록", "기간 · 목표 · 공지 · 배정", "부관리자 · 권한 넘기기"], kicker="파트 3")
    studio.layout("pc")
    T.say(LINES[1])
    await pc.highlight("#projCard", seconds=2.6, label="조사 프로젝트")
    await T.done()
    T.say(LINES[2])
    await pc.click('#projPick [data-pid="+"]')
    await pc.type("#pjTitle", "○○습지 식생·조류 조사 (예제)")
    await pc.type("#pjName", "박담당")
    await pc.type("#pjPw", "demo-pass-2026", ime=False)
    await pc.click("#pjCreateBtn")
    await pc.wait_for("#pjDash", timeout=30000)
    await remask(pc, studio)
    await T.done()
    T.say(LINES[3])
    await pc.scroll_to("#pjMemTbl", align="center")
    await pc.highlight("#pjMemTbl", seconds=2.4, label="만든 사람")
    await T.done()
    T.say(LINES[4])
    await pc.scroll_to("#pjAdd", align="center")
    await pc.click("#pjAdd")
    await pc.page.wait_for_function("!document.getElementById('pjAdd')", timeout=60000)
    await remask(pc, studio)
    await T.done()
    T.say(LINES[5])
    await pc.scroll_to("#projView .share-box", align="center")
    await pc.highlight("#projView .share-box", seconds=2.6, label="가입 링크 · QR")
    await T.done()

    T.say(LINES[6])
    await pc.scroll_to("#pjMemTbl", align="center")
    await pc.drop_file("#projView label.mini-btn:has(#pjRoster)", roster, input="#pjRoster")
    await pc.wait_for("#pjBulkGo", timeout=30000)
    await T.done()
    T.say(LINES[7])
    await pc.scroll_to("#pjBulkOut", align="center")
    await pc.click("#pjBulkGo")
    await pc.wait_for("#pjPinCsv", timeout=60000)
    await remask(pc, studio)
    await T.done()
    T.say(LINES[8])
    await pc.scroll_to("#pjBulkOut", align="center")
    await pc.highlight("#pjBulkOut", seconds=3.0, label="처음 PIN")
    await T.done()
    T.say(LINES[9])
    await pc.click("#pjBulkDone")
    await pc.page.wait_for_function("document.querySelectorAll('#pjMemTbl tr').length >= 6", timeout=30000)
    await remask(pc, studio)
    await pc.scroll_to("#pjMemTbl", align="center")
    await pc.highlight(pc.page.locator("#pjMemTbl .badge", has_text="처음 PIN").first, seconds=2.4, label="아직 안 바꿈")
    await T.done()

    T.say(LINES[10])
    await pc.scroll_to("#pjStart", align="center")
    await pc.move_to("#pjStart")
    await pc.page.fill("#pjStart", "2026-12-01")
    await pc.move_to("#pjEnd")
    await pc.page.fill("#pjEnd", "2027-02-28")
    await pc.type("#pjGoal", "60", ime=False, clear=True)
    await pc.click("#pjPlanSave")
    await pc.page.wait_for_function("document.getElementById('projMsg').textContent.includes('저장')", timeout=30000)
    await remask(pc, studio)
    await T.done()
    await T.line(LINES[11])
    T.say(LINES[12])
    await pc.scroll_to("#pjNotice", align="center")
    await pc.type("#pjNotice", "비 예보가 있는 날은 조사를 쉽니다.")
    await pc.click("#pjNoticeSave")
    await pc.page.wait_for_function("document.getElementById('projMsg').textContent.includes('공지')", timeout=30000)
    await remask(pc, studio)
    await T.done()

    T.say(LINES[13])
    await pc.scroll_to("#pjMemTbl", align="center")
    row = pc.page.locator("#pjMemTbl tr", has_text="김하늘")
    await pc.click(row.locator('[data-a="assign"]'))
    await pc.wait_for("#peZones")
    await pc.type("#peZones", "북쪽 여울, 동쪽 갈대밭")
    await pc.page.fill("#peFrom", "2026-12-15")
    await pc.page.fill("#peTo", "2027-01-31")
    await pc.type("#peNote", "오전 조사")
    await pc.click("#peSave")
    await pc.page.wait_for_function("document.getElementById('pjMemTbl').innerText.includes('북쪽 여울')", timeout=30000)
    await remask(pc, studio)
    await T.done()
    T.say(LINES[14])
    await pc.scroll_to("#pjMemTbl", align="center")
    await pc.highlight(pc.page.locator("#pjMemTbl tr", has_text="김하늘"), seconds=2.4, label="배정")
    await T.done()
    T.say(LINES[15])
    await pc.highlight(pc.page.locator("#pjMemTbl tr", has_text="김하늘").locator('[data-a="org"]'), seconds=2.4, label="소속·자격")
    await T.done()

    T.say(LINES[16])
    await pc.scroll_to("#pjInvite", align="center")
    await pc.click("#pjInvite")
    await pc.page.wait_for_function("document.getElementById('pjInviteOut').innerText.includes('한 번만')", timeout=30000)
    await remask(pc, studio)
    await pc.highlight("#pjInviteOut", seconds=2.6, label="초대 코드")
    await T.done()
    # 다른 PC 의 담당자가 초대 코드로 들어온 상태(그 PC 의 화면은 생략)
    async with studio.paused():
        code = await pc.page.evaluate("document.querySelectorAll('#pjInviteOut b')[1].textContent")
        _, lst = await asyncio.to_thread(E.http, "GET", f"{b}/api/projects")
        pid = lst["projects"][0]["id"] if isinstance(lst, dict) and lst.get("projects") else None
        await asyncio.to_thread(E.http, "POST", f"{o}/api/projects/{pid}/accept", {"code": code, "name": "최부관", "password": "demo-pass-3030"})
        await pc.page.click("#pjRefresh")
        await pc.wait_for('[data-a="transfer"]', timeout=30000)
        await E.mask(pc, studio)
        await pc.page.evaluate("document.getElementById('pjMemTbl').scrollIntoView({block: 'center'})")
    T.say(LINES[17])
    await pc.highlight('[data-a="transfer"]', seconds=2.8, label="만든 사람 넘기기")
    await T.done()
    await E.card(studio, T, "이렇게 준비하면 조사자는 가입 링크로 들어와 기록합니다.\n다음은 조사자가 보는 화면입니다.", "① 정리",
                 ["프로젝트 만들기 → 양식 넣기 → 가입 링크", "명단 일괄 등록 · 기간 · 목표 · 공지 · 배정", "부관리자 초대 · 만든 사람 넘기기"], kicker="파트 3")
