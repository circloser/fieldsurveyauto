# -*- coding: utf-8 -*-
"""교육 영상 1편 — 시작하기: 시리즈 소개 → 내려받기 → 실행 → 시작 화면 → 시스템 점검 → 설명서."""
import asyncio
from pathlib import Path

from . import _edu as E

CHIP = "1편 · 시작하기"

LINES = [
    "오토다타 교육 영상입니다.\n생태조사 자료를 종이 없이 모으고 정리하는 법을 배웁니다.",
    "조사자는 2편, 사업 담당자는 1편부터 6편까지 보시면 됩니다.",
    "웹 시작 페이지에서 오토다타 도우미를 내려받습니다.",
    "스캔 조사표를 많이 다루면\n글자 인식이 들어 있는 판을 받습니다.",
    "압축을 풀고 FieldSurveyDB.exe 를 실행하면\n이 시작 화면이 열립니다.",
    "조사표에서 읽을 칸을 정하는 [템플릿 디자이너],",
    "작성된 조사표를 엑셀로 만드는 [데이터 추출 관리],",
    "휴대전화 입력과 조사 프로젝트를 다루는\n[데이터 입력 관리]가 핵심 메뉴입니다.",
    "처음 한 번은 [시스템 점검]을 엽니다.",
    "도우미, 한글 변환, 글자 인식, AI 키 상태를 한 줄씩 확인합니다.",
    "조사 파일과 결과 엑셀은 모두 이 PC 에만 저장됩니다.",
    "막히면 오른쪽 위 [사용 설명서]를 엽니다.",
]


async def run(studio):
    T = E.Talk(studio)
    async with studio.paused():                         # 음성 미리 만들기(영상에서 잘라 낸다)
        await asyncio.to_thread(E.warm, LINES)
    img = Path(__file__).resolve().parents[3] / "docs" / "manual_img"
    async with studio.paused():
        pc = await studio.pc()
        await pc.goto("/")
        await pc.wait_for("a.card[href='/pdf-designer']")
        pc.cursor_at(1180, 600)
        await E.opening(studio, '오토다타 교육 영상', ['1편 시작하기', '2편 현장 조사자 · 3편 디지털 양식 · 4편 조사표를 엑셀로', '5편 조사 프로젝트 운영 · 6편 검수와 보고'], kicker='국립생태원 습지복원팀')
    studio.chip(CHIP)
    await E.card(studio, T, LINES[0], "오토다타 교육 영상", ["1편 시작하기", "2편 현장 조사자 · 3편 디지털 양식 · 4편 조사표를 엑셀로",
                                                       "5편 조사 프로젝트 운영 · 6편 검수와 보고"], kicker="국립생태원 습지복원팀")
    await E.card(studio, T, LINES[1], "누가 무엇을 보나", ["현장 조사자 → 2편", "자료 정리 담당 → 1 · 3 · 4편", "사업 담당자 → 1~6편 모두"], theme="green")
    studio.layout("still", image=str(img / "web_start.png"), zoom=(1.0, 1.15), pan=((0.5, 0.3), (0.5, 0.45)), seconds=8, title="웹 시작 페이지")
    await T.line(LINES[2])
    await T.line(LINES[3])
    studio.layout("pc")
    await T.line(LINES[4])
    T.say(LINES[5])
    await pc.highlight("a.card[href='/pdf-designer']", seconds=2.6, label="1")
    await T.done()
    T.say(LINES[6])
    await pc.highlight("a.card[href='/extract']", seconds=2.6, label="2")
    await T.done()
    T.say(LINES[7])
    await pc.highlight("a.card[href='/entry']", seconds=3.2, label="3")
    await T.done()
    T.say(LINES[8])
    await pc.click("a[href='/system']")
    await pc.wait_for("#rows tr", timeout=120000)
    await pc.page.evaluate(r"""() => {
      const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      for (let n = w.nextNode(); n; n = w.nextNode())
        if (/vibecoding|demo_video/.test(n.nodeValue)) n.nodeValue = n.nodeValue.replace(/[A-Za-z]:\\[^\s,)]*/g, 'C:\\오토다타\\data');
    }""")
    await T.done()
    T.say(LINES[9])
    await pc.highlight("#tbl", seconds=3.0, label="상태 확인")
    await T.done()
    await T.line(LINES[10])
    T.say(LINES[11])
    await pc.goto("/")
    await pc.wait_for("#manualLink")
    await pc.highlight("#manualLink", seconds=2.4, label="사용 설명서")
    await T.done()
    await E.card(studio, T, "다음 편부터 실제 조사 흐름을 따라 해 봅니다.", "1편 정리",
                 ["웹 시작 페이지에서 내려받아 압축 풀고 실행", "핵심 메뉴 셋 · 처음엔 [시스템 점검]", "자료는 모두 이 PC 에 저장"])
