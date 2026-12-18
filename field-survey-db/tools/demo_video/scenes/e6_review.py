# -*- coding: utf-8 -*-
"""교육 영상 6편 — 검수와 보고: 실시간 기록 → 승인 · 보완 요청(조사자 휴대전화에 보임) → 보완해 보냄 → 진행 현황 → 실적표 → 활동 기록."""
import asyncio
import json
from datetime import date, timedelta

from . import _edu as E

SEED_TEMPLATE = True
CHIP = "파트 3 · ③ 검수와 보고"
NOTE = "사진이 흐립니다 — 다시 찍어 주세요."

LINES = [
    "조사가 진행되는 동안 관리자는 기록을 검수하고 진행을 살핍니다.",
    "현장에서 보낸 기록은 '실시간 기록' 표에 모입니다.",
    "내용이 맞으면 [승인]을 누릅니다.\n승인자 이름은 조사표의 확인자 칸에 들어갑니다.",
    "고칠 점이 있으면 [보완 요청]을 누르고 고칠 내용을 적습니다.",
    "조사자의 휴대전화 '내 기록'에\n빨간 메모로 바로 보입니다.",
    "조사자가 고쳐 보내면 '보완해 보냄'으로 바뀌고,\n다시 검토해 승인합니다.",
    "[진행 현황]은 승인, 검토 기다림, 보완 요청 수와\n목표 달성률을 보여 줍니다.",
    "조사자별 실적과 날짜별 기록 수도 한눈에 봅니다.",
    "[실적표 엑셀]은 조사자별, 날짜별, 구역별 실적과\n통합 기록을 한 파일로 만듭니다.",
    "중간 점검과 결과 보고서에 그대로 씁니다.",
    "[활동 기록]에는 누가 언제 무엇을 했는지 남습니다.",
]


async def run(studio):
    T = E.Talk(studio)
    async with studio.paused():                         # 음성 미리 만들기(영상에서 잘라 낸다)
        await asyncio.to_thread(E.warm, LINES)
    b, o = studio.base, studio.forms_origin
    today = date.today()
    async with studio.paused():
        ctx = await asyncio.to_thread(E.setup_project, studio, members=[("김하늘", "2468", "가온생태연구소"), ("이나래", "1357", "가온생태연구소"),
                                                                        ("최바다", "8642", "○○대학교 생태학과")])
        pid, form = ctx["pid"], ctx["form"]
        await asyncio.to_thread(E.http, "POST", f"{b}/api/projects/{pid}/settings", {"start": (today - timedelta(days=17)).isoformat(),
                                                                                   "end": (today + timedelta(days=72)).isoformat(), "goal": 30})
        base = E.entries()
        plan = [("김하늘", "북쪽 여울", 6), ("이나래", "동쪽 갈대밭", 5), ("김하늘", "동쪽 갈대밭", 4), ("최바다", "남쪽 수로", 3),
                ("이나래", "북쪽 여울", 2), ("김하늘", "남쪽 수로", 1), ("최바다", "서쪽 둑", 0)]
        for i, (who, zone, ago) in enumerate(plan):
            d = (today - timedelta(days=ago)).isoformat()
            v = dict(base[i % len(base)]["values"])
            v.update({"조사지역": f"○○습지 {zone}", "조사자": who, "조사일자": d, "확인자": ""})
            await asyncio.to_thread(E.member_submit, studio, ctx, who, f"eduent{i:08d}", v, f"{d}T01:{10 + i}:00.000Z")
        await asyncio.to_thread(E.http, "POST", f"{b}/api/forms/{form['id']}/sync")
        await asyncio.to_thread(E.http, "POST", f"{b}/api/forms/{form['id']}/approve", {"entry": "eduent00000000", "name": "박담당"})
        await asyncio.to_thread(E.http, "POST", f"{b}/api/forms/{form['id']}/approve", {"entry": "eduent00000002", "name": "박담당"})
        pc = await studio.pc()
        await E.open_project(pc, pid)
        await E.mask(pc, studio)
        await pc.page.evaluate("localStorage.setItem('autodata_approver', '박담당')")
        await pc.page.click('[data-a="sel"]')
        await pc.wait_for("#entryTable tr td", timeout=60000)
        await pc.page.evaluate("document.getElementById('entriesCard').scrollIntoView({block: 'start'})")
        # 이나래의 휴대전화(로그인해 둔 포털)
        phone = await studio.phone()
        await phone.goto(f"{o}/p/{pid}")
        m = ctx["sess"]["이나래"]
        await phone.page.evaluate("([k, v]) => localStorage.setItem(k, v)",
                                  [f"autodata_ms_{pid}", json.dumps({"token": m["token"], "id": m["member"]["id"], "name": "이나래", "role": "surveyor"})])
        await phone.page.reload()
        await phone.wait_for("#mine .ent", timeout=30000)
        await E.opening(studio, '③ 검수와 보고', ['승인 · 보완 요청', '진행 현황 · 실적표 엑셀', '활동 기록'], kicker='파트 3')
    studio.chip(CHIP)
    await E.card(studio, T, LINES[0], "③ 검수와 보고", ["승인 · 보완 요청", "진행 현황 · 실적표 엑셀", "활동 기록"], kicker="파트 3")
    studio.layout("pc")
    T.say(LINES[1])
    await pc.highlight("#entryTable", seconds=2.6, label="실시간 기록")
    await T.done()
    T.say(LINES[2])
    row = pc.page.locator("#entryTable tr", has_text="이나래").filter(has_text="북쪽 여울")
    await pc.scroll_to(row, align="center")
    await pc.click(row.locator("[data-approve]:not([data-fix])"))
    await pc.page.wait_for_function("document.getElementById('entryTable').innerText.split('승인 박담당').length > 3", timeout=30000)
    await T.done()
    T.say(LINES[3])
    pc.answer("보완 내용", text=NOTE)
    row2 = pc.page.locator("#entryTable tr", has_text="이나래").filter(has_text="동쪽 갈대밭")
    await pc.scroll_to(row2, align="center")
    await pc.click(row2.locator('[data-fix="1"]'))
    await pc.page.wait_for_function("document.querySelector('#entryTable .badge.bad')", timeout=30000)
    await T.done()

    studio.layout("split", focus="phone", phone_label="조사자 휴대전화", pc_label="관리자 PC")
    T.say(LINES[4])
    await phone.page.reload()
    await phone.wait_for("#mine .fixnote", timeout=30000)
    await phone.scroll_to("#mine .fixnote", align="center")
    await phone.highlight("#mine .fixnote", seconds=2.6, label="보완 요청")
    await T.done()
    async with studio.paused():                     # 조사자가 고쳐 보냄(2편에서 본 흐름)
        v = dict(base[1 % len(base)]["values"])
        d = (today - timedelta(days=5)).isoformat()
        v.update({"조사지역": "○○습지 동쪽 갈대밭", "조사자": "이나래", "조사일자": d, "확인자": "", "사진설명": "갈대밭 전경(다시 촬영)"})
        await asyncio.to_thread(E.member_submit, studio, ctx, "이나래", "eduentfix0001", v, f"{today.isoformat()}T02:00:00.000Z", "eduent00000001")
        await pc.page.click("#syncBtn")
        await pc.page.wait_for_function("document.querySelector('#entryTable .badge.late')", timeout=60000)
    studio.layout("split", focus="pc", phone_label="조사자 휴대전화", pc_label="관리자 PC")
    T.say(LINES[5])
    await pc.scroll_to("#entryTable .badge.late", align="center")
    await pc.highlight("#entryTable .badge.late", seconds=2.6, label="보완해 보냄")
    await T.done()

    studio.layout("pc")
    T.say(LINES[6])
    await pc.scroll_to("#pjDash", align="center")
    await pc.click("#pjDash")
    await pc.wait_for("#pjDashOut .pj-tiles", timeout=60000)
    await E.mask(pc, studio)
    await pc.scroll_to("#pjDashOut .pj-tiles", align="start")
    await pc.highlight("#pjDashOut .pj-tiles", seconds=2.8, label="검수 현황")
    await T.done()
    T.say(LINES[7])
    await pc.scroll_to("#pjDashOut table.pj-tbl", align="center")
    await pc.highlight("#pjDashOut table.pj-tbl", seconds=2.4, label="조사자별")
    await asyncio.sleep(1.2)
    await pc.scroll_to("#pjDashOut .pj-days", align="center")
    await pc.highlight("#pjDashOut .pj-days", seconds=2.0, label="날짜별")
    await T.done()
    T.say(LINES[8])
    await pc.scroll_to("#pjReport", align="center")
    xlsx = await pc.download("#pjReport")
    png = studio.still_from_xlsx(xlsx, sheet=0, max_rows=12, max_cols=10, title="실적표 엑셀 — 조사자별 실적")
    studio.layout("still", image=png, zoom=(1.0, 1.1), seconds=6, title="실적표 엑셀")
    await T.done()
    png2 = studio.still_from_xlsx(xlsx, sheet=3, max_rows=12, max_cols=9, title="실적표 엑셀 — 통합 기록")
    studio.layout("still", image=png2, zoom=(1.0, 1.08), seconds=6, title="실적표 엑셀")
    await T.line(LINES[9])
    studio.layout("pc")
    T.say(LINES[10])
    await pc.scroll_to("#pjAudit", align="center")
    await pc.click("#pjAudit")
    await pc.wait_for("#pjAuditTbl", timeout=30000)
    await E.mask(pc, studio)
    await pc.scroll_to("#pjAuditTbl", align="center")
    await pc.highlight("#pjAuditTbl", seconds=2.6, label="활동 기록")
    await T.done()
    await E.card(studio, T, "검수와 보고까지 오토다타 안에서 끝납니다.", "③ 정리",
                 ["[승인] · [보완 요청] → 조사자 '내 기록'", "[진행 현황] · [실적표 엑셀]", "[활동 기록]으로 누가 무엇을 했는지 확인"], kicker="파트 3")
