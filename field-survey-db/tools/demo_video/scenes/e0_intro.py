# -*- coding: utf-8 -*-
"""교육 영상 도입 — 지금의 방식(종이 → 손으로 엑셀) → 오토다타의 두 기능(① 한꺼번에 엑셀로 ② 조사표 자체를 디지털로) → 시작 화면 → 영상 순서."""
import asyncio
from pathlib import Path

from . import _edu as E

ROOT = Path(__file__).resolve().parents[3]
IMG = ROOT / "docs" / "manual_img"
ORIGINALS = ROOT / "build" / "demo_video" / "takes_contest_backup" / "t2_flow2" / "art" / "originals3.png"
CHIP = "도입 · 오토다타 소개"
TITLE = "생태조사 자료,\n아직 손으로 옮겨 적나요?"
TITLE_LINES = ["현장에서 종이 조사표에 쓰고", "사무실에서 엑셀로 다시 입력"]

LINES = [
    "지금 우리는 현장에서 종이 조사표에 쓰고,\n사무실에서 엑셀로 한 칸씩 다시 옮겨 적습니다.",
    "조사표가 수백, 수천 장이면 입력에만 며칠이 걸리고,\n오타와 누락도 생깁니다.",
    "오토다타는 이 일을 두 가지 방법으로 줄입니다.",
    "첫째, 이미 쌓인 종이·스캔 조사표를\n한꺼번에 엑셀로 정리합니다.",
    "관찰 기록은 줄마다 한 행이 되고,\n동떨어진 값은 따로 표시됩니다.",
    "둘째, 조사표 자체를 디지털 입력 양식으로 바꿉니다.",
    "조사자는 휴대전화로 바로 입력하고,\n기록은 담당자 PC 로 바로 모입니다.",
    "오토다타 도우미는 웹 시작 페이지에서 내려받아\n압축을 풀고 실행합니다.",
    "실행하면 이 시작 화면이 열립니다.\n자료는 모두 이 PC 에서 처리됩니다.",
    "파트 1에서는 [템플릿 디자이너]와\n[데이터 추출 관리]로 쌓인 조사표를 엑셀로 만듭니다.",
    "파트 2와 3에서는 [데이터 입력 관리]로\n디지털 입력 양식을 만들고 조사 프로젝트를 운영합니다.",
]

LAST = "휴대전화 입력에 필요한 기관 서버는 파트 4에서 세웁니다.\n그럼 파트 1부터 시작합니다."


async def run(studio):
    T = E.Talk(studio)
    async with studio.paused():                         # 음성 미리 만들기(영상에서 잘라 낸다)
        await asyncio.to_thread(E.warm, LINES + [LAST])
    async with studio.paused():
        pc = await studio.pc()
        await pc.goto("/")
        await pc.wait_for("a.card[href='/pdf-designer']")
        pc.cursor_at(1180, 600)
        await E.opening(studio, TITLE, TITLE_LINES, kicker="오토다타 교육 영상 · 국립생태원 습지복원팀")
    studio.chip(CHIP)
    await E.card(studio, T, LINES[0], TITLE, TITLE_LINES, kicker="오토다타 교육 영상 · 국립생태원 습지복원팀")
    studio.layout("still", image=str(ORIGINALS), fit="cover", title="작성된 종이 조사표(가상의 예제)")
    await T.line(LINES[1])
    await E.card(studio, T, LINES[2], "오토다타의 두 가지 기능",
                 ["① 쌓인 조사표를 한꺼번에 엑셀로  →  파트 1", "② 조사표 자체를 디지털 입력 양식으로  →  파트 2 · 3"], theme="green")
    studio.layout("still", image=str(IMG / "extract_result.png"), zoom=(1.0, 1.08), pan=((0.5, 0.3), (0.5, 0.5)), seconds=9,
                  title="① 조사표를 한꺼번에 엑셀로")
    await T.line(LINES[3])
    await T.line(LINES[4])
    studio.layout("still", image=str(IMG / "phone.png"), zoom=(1.0, 1.06), seconds=9, title="② 조사표를 디지털 입력 양식으로")
    await T.line(LINES[5])
    await T.line(LINES[6])
    studio.layout("still", image=str(IMG / "web_start.png"), zoom=(1.0, 1.12), pan=((0.5, 0.3), (0.5, 0.45)), seconds=6,
                  title="웹 시작 페이지")
    await T.line(LINES[7])
    studio.layout("pc")
    await T.line(LINES[8])
    T.say(LINES[9])
    await pc.highlight("a.card[href='/pdf-designer']", seconds=1.8, label="파트 1")
    await pc.highlight("a.card[href='/extract']", seconds=1.8, label="파트 1")
    await T.done()
    T.say(LINES[10])
    await pc.highlight("a.card[href='/entry']", seconds=3.2, label="파트 2 · 3")
    await T.done()
    await E.card(studio, T, LAST, "영상 순서",
                 ["파트 1  쌓인 조사표를 한꺼번에 엑셀로", "파트 2  조사표를 디지털 입력 양식으로",
                  "파트 3  조사 프로젝트 만들기 · 조사자 화면 · 검수와 보고", "파트 4  휴대전화 입력에 필요한 기관 서버 세우기(처음 한 번)"])
