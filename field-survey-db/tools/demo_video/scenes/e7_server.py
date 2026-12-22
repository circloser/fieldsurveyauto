# -*- coding: utf-8 -*-
"""교육 영상 파트 4 — 기관 입력 양식 서버 세우기(계정 → Node.js → 서버_세우기.cmd → 환경설정에 주소·키 넣기 → 확인).

클라우드플레어·탐색기·까만 창은 실제 계정·키가 찍히지 않게 우리 모양의 '화면 예시'로 다시 그린다(글은 setup_server.ps1 출력과 같게).
환경설정은 실제 화면이다. 예시 주소를 넣고 누르면 확인 요청만 로컬 양식 서버로 돌려 진짜로 검사한다(설정은 저장하지 않는다).
"""
import asyncio
import json

from . import _edu as E

CHIP = "파트 4 · 기관 서버 세우기"
TITLE = "파트 4 · 기관 서버 세우기"
TITLE_LINES = ["기관(팀)에서 한 사람이, 처음 한 번만", "계정 만들기 → Node.js 설치 → 더블클릭 → 주소와 키 넣기", "걸리는 시간 15~20분 · 무료 요금제로 시작"]
ORIGIN = "https://autodata-forms.nie-team.workers.dev"        # 예시 주소(실제 서버 아님)
KEY = "EXAMPLE-KEY-FOR-VIDEO-ONLY-0000000000000"             # 예시(실제 키 아님)

LINES = [
    "휴대전화로 입력한 기록이 모일 서버를 세웁니다.\n기관에서 한 사람이 처음 한 번만 하면 됩니다.",
    "서버는 하나면 됩니다.\n사업이 늘어나면 그 안에 조사 프로젝트만 더 만듭니다.",
    ("1단계, 클라우드플레어 누리집에서 계정을 만듭니다.\n담당자가 바뀌어도 되도록 기관 공용 메일을 권합니다.", None),
    ("받은 메일에서 인증을 마치고, 무료 요금제를 고릅니다.", None),
    ("[Workers & Pages] 메뉴를 한 번 열어\n주소에 들어갈 기관 이름을 영문으로 정합니다.",
     "워커스 앤 페이지스 메뉴를 한 번 열어, 주소에 들어갈 기관 이름을 영문으로 정합니다."),
    ("2단계, Node.js 를 설치합니다.\nLTS 판을 받아 [다음]만 누르면 됩니다.", "2단계, 노드 제이에스를 설치합니다. 엘티에스 판을 받아 다음만 누르면 됩니다."),
    ("3단계, 오토다타 폴더의 '기관서버' 폴더를 열고\n'서버_세우기.cmd' 를 더블클릭합니다.", "3단계, 오토다타 폴더의 기관서버 폴더를 열고, 서버 세우기 파일을 더블클릭합니다."),
    ("파란 보호 창이 뜨면 [추가 정보], [실행]을 차례로 누릅니다.", None),
    ("까만 창이 열리면 나머지는 자동으로 진행됩니다.", None),
    ("브라우저가 열리면 1단계에서 만든 계정으로 로그인하고\n[Allow](허용)를 누릅니다.", "브라우저가 열리면 1단계에서 만든 계정으로 로그인하고, 얼라우, 허용을 누릅니다."),
    ("창에 나온 계정이 기관 계정인지 꼭 확인하세요.", None),
    ("서버 이름은 그냥 엔터를 누르면 됩니다.\n잠시 뒤 서버 주소가 나옵니다.", None),
    ("양식 만들기 키도 자동으로 만들어 넣고,\n서버가 키를 받아들이는지까지 확인합니다.", None),
    ("이 두 줄, 서버 주소와 양식 만들기 키를 복사해 둡니다.", None),
    ("키는 이 창에서만 보입니다. 안전한 곳에 보관하고,\n단체 대화방이나 공유 폴더에는 올리지 마세요.", None),
    ("4단계, 오토다타의 [환경설정]을 열고\n'6. 디지털 입력 양식 서버'로 내려갑니다.", "4단계, 오토다타의 환경설정을 열고, 6번 디지털 입력 양식 서버로 내려갑니다."),
    ("첫째 칸에 서버 주소를 붙여 넣습니다.", None),
    ("둘째 칸에 양식 만들기 키를 붙여 넣습니다.\n앞뒤에 빈칸이 들어가지 않게 합니다.", None),
    ("[연결 확인 후 저장]을 누릅니다.", None),
    ("'연결됨'으로 바뀌면 끝입니다.\n양식을 만드는 다른 PC 에도 같은 주소와 키를 넣습니다.", None),
    ("마지막으로 시험 양식을 하나 만들어 휴대전화로 보내 보세요.\n기록이 들어오면 준비가 끝났습니다.", None),
    ("업무망에서 막히면 전산 담당에게 주소 허용을 요청하세요.\n키를 잃어버리면 다시 실행해 새 키로 바꿀 수 있습니다.", None),
]

HTML = """<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>서버 세우기</title><style>
@font-face{font-family:"Pretendard Variable";src:url("/static/fonts/PretendardVariable.woff2") format("woff2-variations");font-weight:45 920;font-display:block}
*{box-sizing:border-box} html,body{margin:0;height:100%;overflow:hidden}
body{background:linear-gradient(160deg,#eaf3e4,#dfe9e4);font-family:"Pretendard Variable","Malgun Gothic",sans-serif;color:#1e2126;word-break:keep-all}
.pane{display:none;position:absolute;inset:0;align-items:center;justify-content:center;padding:26px 60px}
.pane.on{display:flex}
.ex{position:absolute;right:22px;top:16px;background:rgba(30,33,38,.72);color:#fff;border-radius:99px;font-size:14px;font-weight:600;padding:5px 14px;z-index:5}
.sheet{width:1000px;background:#fff;border-radius:18px;box-shadow:0 18px 50px rgba(30,60,20,.18);padding:34px 44px}
.st{color:#3f8425;font-weight:800;font-size:19px} h1{font-size:36px;letter-spacing:-.03em;margin:4px 0 18px}
.url{display:inline-block;background:#f0f4ee;border:1px solid #d3dfcb;border-radius:10px;font:600 20px Consolas,monospace;padding:9px 16px;margin-bottom:14px}
.row{display:flex;gap:18px;align-items:center;font-size:23px;font-weight:600;padding:13px 16px;border-radius:12px;border:2px solid transparent;opacity:.5;transition:all .35s}
.row b{flex:none;width:36px;height:36px;border-radius:50%;background:#7dc242;color:#fff;display:flex;align-items:center;justify-content:center;font-size:19px}
.row small{display:block;font-size:17px;font-weight:500;color:#5d6771;margin-top:2px}
.row.now{opacity:1;background:#eef7e5;border-color:#7dc242} .row.ok{opacity:1}
.win{width:1060px;border-radius:12px;overflow:hidden;box-shadow:0 18px 50px rgba(0,0,0,.28);background:#fff}
.bar{height:42px;display:flex;align-items:center;padding:0 18px;font-size:16px;background:#eef1f4;color:#333;font-weight:600}
.path{padding:12px 20px;border-bottom:1px solid #e6e9ec;font-size:17px;color:#4a545d}
.f{display:flex;gap:14px;align-items:center;padding:11px 22px;font-size:20px;border-bottom:1px solid #f1f3f5}
.f i{font-style:normal;font-size:22px} .f.key{font-weight:800}
.prot{position:absolute;display:none;width:560px;background:#1f5fa8;color:#fff;padding:30px 34px;border-radius:6px;box-shadow:0 22px 60px rgba(0,0,0,.4)}
.prot h2{margin:0 0 12px;font-size:28px} .prot p{font-size:18px;margin:0 0 18px} .prot u{font-weight:700;font-size:19px;cursor:pointer}
.prot button{float:right;font:700 18px "Malgun Gothic";padding:9px 34px;background:#fff;border:0;color:#1f5fa8;visibility:hidden}
.con .bar{background:#2b2b2b;color:#ddd} #log{background:#0c0c0c;height:480px;padding:22px 28px;font:23px/1.62 Consolas,"Malgun Gothic",monospace;overflow:hidden;color:#d6d6d6;display:flex;flex-direction:column}
#log div{white-space:pre;flex:none} .g{color:#6fe06f;font-weight:700}.y{color:#f0cd7d}.c{color:#66dfe8;font-weight:700}
.login{width:560px;background:#fff;border-radius:16px;box-shadow:0 18px 50px rgba(0,0,0,.22);padding:34px 40px;text-align:center}
.login p{font-size:20px;line-height:1.6;margin:8px 0 20px} .login button{font:700 21px "Malgun Gothic";border:0;border-radius:10px;background:#4e9f2f;color:#fff;padding:13px 46px}
</style></head><body><div class="ex">화면 예시 — 실제와 모양이 조금 다를 수 있습니다</div>
<div class="pane on" id="acc"><div class="sheet"><div class="st">1단계</div><h1>클라우드플레어 계정 만들기</h1><div class="url">dash.cloudflare.com/sign-up</div>
<div class="row" id="a1"><b>1</b><div>기관 공용 메일과 비밀번호로 가입<small>예: wetland-team@기관주소</small></div></div>
<div class="row" id="a2"><b>2</b><div>받은 메일에서 인증 → 무료(Free) 요금제</div></div>
<div class="row" id="a3"><b>3</b><div>Workers &amp; Pages 열기 → 기관 이름을 영문으로<small>예: nie-team → 서버 주소가 autodata-forms.<b style="all:unset;font-weight:800;color:#3f8425">nie-team</b>.workers.dev</small></div></div></div></div>
<div class="pane" id="node"><div class="sheet"><div class="st">2단계</div><h1>Node.js 설치하기</h1><div class="url">nodejs.org/ko/download</div>
<div class="row" id="n1"><b>1</b><div>LTS(권장) Windows 설치 파일 받기</div></div>
<div class="row" id="n2"><b>2</b><div>실행해서 [다음(Next)]만 눌러 설치<small>서버를 세우는 컴퓨터에만 설치하면 됩니다</small></div></div></div></div>
<div class="pane" id="dir"><div class="win"><div class="bar">기관서버</div><div class="path">AutoData_Windows › <b>기관서버</b></div>
<div class="f"><i>📁</i>org_assets</div><div class="f"><i>📄</i>ctx_core.js</div><div class="f"><i>📄</i>index.js</div><div class="f"><i>📄</i>setup_server.ps1</div><div class="f"><i>📄</i>wrangler.org.jsonc</div><div class="f"><i>📄</i>xv_core.js</div><div class="f key" id="cmd"><i>⚙️</i>서버_세우기.cmd</div></div>
<div class="prot" id="prot"><h2>Windows의 PC 보호</h2><p>인식할 수 없는 앱의 시작을 막았습니다.</p><u id="more">추가 정보</u><button id="go">실행</button></div></div>
<div class="pane con" id="con"><div class="win"><div class="bar">서버_세우기</div><div id="log"></div></div></div>
<div class="pane" id="login"><div class="login"><h1>로그인 · 허용</h1><p>1단계에서 만든 <b>기관 계정</b>으로 로그인한 뒤<br>서버를 올릴 수 있게 허용합니다</p><button id="allow">Allow (허용)</button></div></div>
<script>
const $ = (i) => document.getElementById(i);
window.pane = (id) => document.querySelectorAll('.pane').forEach((p) => p.classList.toggle('on', p.id === id));
window.row = (id) => { const r = $(id); r.parentNode.querySelectorAll('.now').forEach((x) => { x.classList.remove('now'); x.classList.add('ok'); }); r.classList.add('now'); };
window.clearLog = () => { $('log').textContent = ''; };
window.log = (cls, t, id) => { const d = document.createElement('div'); d.className = cls; d.textContent = t || ' '; if (id) d.id = id; $('log').appendChild(d); };
$('cmd').addEventListener('dblclick', () => { $('prot').style.display = 'block'; });
$('more').addEventListener('click', () => { $('go').style.visibility = 'visible'; });
$('go').addEventListener('click', () => pane('con'));
$('allow').addEventListener('click', () => pane('con'));
</script></body></html>"""


async def run(studio):
    T = E.Talk(studio)

    def say(i):
        x = LINES[i]
        T.say(*(x if isinstance(x, tuple) else (x,)))

    async with studio.paused():
        await asyncio.to_thread(E.warm, LINES)
        pc = await studio.pc()

        async def page(route):
            await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=HTML)

        async def server_api(route):
            """설정 화면의 서버 요청 — 읽기는 '연결 안 됨', 저장은 로컬 양식 서버로 진짜 연결 확인만 하고 예시 주소로 답한다."""
            if route.request.method != "POST":
                await route.fulfill(json={"origin": "", "publish_key_set": False, "source": "none"})
                return
            body = json.loads(route.request.post_data or "{}")
            chk = await asyncio.to_thread(E.http, "POST", studio.base + "/api/forms/server/test",
                                          {"origin": studio.forms_origin, "publish_key": body.get("publish_key")})
            if body.get("origin") != ORIGIN or not chk[1].get("ok"):
                raise RuntimeError(f"로컬 양식 서버 연결 확인 실패: {chk}")
            await route.fulfill(json={"ok": True, "origin": ORIGIN, "publish_key_set": True, "source": "settings"})

        await pc.page.route("**/__server_demo__", page)
        await pc.page.route("**/api/forms/server", server_api)
        await pc.goto("/__server_demo__")
        await pc.page.evaluate("document.fonts.ready.then(() => true)")
        await E.opening(studio, TITLE, TITLE_LINES, theme="green")

    async def js(code, *a):
        await pc.page.evaluate(code, *a)

    async def log(*rows, gap=0.35):
        for r in rows:
            await js("(r) => log(...r)", list(r))
            await asyncio.sleep(gap)

    studio.chip(CHIP)
    await E.card(studio, T, LINES[0], TITLE, TITLE_LINES, theme="green")
    await E.card(studio, T, LINES[1], "기관 서버 하나 + 사업별 프로젝트",
                 ["기관 서버 — 우리 기관의 계정에 하나", "그 안에 조사 프로젝트 — 사업마다 하나씩", "엑셀 정리(파트 1)만 쓸 때는 서버가 필요 없습니다"])
    studio.layout("pc")
    for i, r in ((2, "a1"), (3, "a2"), (4, "a3")):
        await js("(r) => row(r)", r)
        say(i)
        await T.done()
    await js("() => { pane('node'); row('n1'); }")
    say(5)
    await studio.wait(3.2)
    await js("() => row('n2')")
    await T.done()

    await js("() => pane('dir')")
    say(6)
    await pc.highlight("#cmd", seconds=3.0, label="더블클릭")
    await studio.wait(2.6)
    await pc.click("#cmd", double=True)
    await T.done()
    say(7)
    await studio.wait(0.8)
    await pc.click("#more")
    await studio.wait(0.7)
    await pc.click("#go")
    await T.done()

    say(8)
    await log(("g", "오토다타 — 기관 입력 양식 서버 세우기"), ("", ""), ("g", "[1/5] Node.js 확인"), ("", "Node.js 확인"), ("", ""),
              ("g", "[2/5] 클라우드플레어 로그인 확인"), ("y", "브라우저가 열리면 기관 계정으로 로그인하고 [Allow] 를 누르세요."))
    await T.done()
    await js("() => pane('login')")
    say(9)
    await studio.wait(3.4)
    await pc.click("#allow")
    await T.done()
    await log(("c", "로그인된 계정: wetland-team@example.go.kr", "acct"))
    say(10)
    await pc.highlight("#acct", seconds=2.8)
    await T.done()
    await js("() => clearLog()")
    await log(("g", "[3/5] 서버 올리기"), ("y", "서버 이름 — 그냥 엔터면 autodata-forms: ", "nm"))
    say(11)
    await pc.highlight("#nm", seconds=2.4)
    await studio.wait(2.6)
    await log(("c", "서버 주소: " + ORIGIN))
    await T.done()
    say(12)
    await log(("", ""), ("g", "[4/5] 양식 만들기 키"), ("", "새 양식 만들기 키를 만들어 서버에 넣었습니다."), ("", ""), ("g", "[5/5] 연결 확인"),
              ("", "새 키가 퍼질 때까지 확인합니다(보통 30초~2분)..."), gap=0.5)
    await studio.wait(1.2)
    await log(("g", "서버가 키를 받아들입니다. 정상입니다."))
    await T.done()
    await js("() => clearLog()")
    await log(("g", "완료 — 아래 두 가지를 오토다타 환경설정 › 6 에 넣으세요"), ("", ""), ("c", "서버 주소 : " + ORIGIN, "o1"), ("", ""),
              ("c", "양식 만들기 키 : (40자 키 — 영상에서는 가렸습니다)", "k1"), gap=0.12)
    say(13)
    await pc.highlight("#o1", seconds=3.0)
    await pc.highlight("#k1", seconds=3.0)
    await T.done()
    say(14)
    await pc.highlight("#k1", seconds=3.6)
    await T.done()

    async with studio.paused():
        await pc.goto("/settings")
        await pc.page.wait_for_function("document.getElementById('pill_srv').textContent === '연결 안 됨'", timeout=15000)
        # 작은 글씨가 잘 보이게 이 카드만 키우고, 다른 칸의 예시 경로는 비운다(표시만)
        await pc.page.add_style_tag(content="#formsrv{zoom:1.5;margin-left:-13%!important;margin-right:-13%!important} #formsrv .pname{white-space:nowrap}")
        await js("() => document.querySelectorAll('input').forEach((i) => { if (i.placeholder.includes(':\\\\')) i.placeholder = ''; })")
    say(15)
    await pc.scroll_to("#formsrv", align="center")
    await pc.highlight("#formsrv h2", seconds=2.6)
    await T.done()
    say(16)
    await pc.click("#srv_origin")
    await studio.wait(0.4)
    await pc.page.fill("#srv_origin", ORIGIN)
    await T.done()
    say(17)
    await pc.click("#srv_key")
    await studio.wait(0.4)
    await pc.page.fill("#srv_key", KEY)
    await T.done()
    say(18)
    await pc.click("#srv_save")
    await pc.page.wait_for_function("document.getElementById('pill_srv').textContent === '연결됨'", timeout=20000)
    await T.done()
    say(19)
    await pc.highlight("#pill_srv", seconds=3.4)
    await T.done()
    await E.card(studio, T, LINES[20][0], "시험해 보기", ["데이터 입력 관리 → 시험 양식 만들기", "휴대전화로 열어 [기록 보내기]", "실시간 기록에 들어오면 준비 끝"], kicker=CHIP)
    await E.card(studio, T, LINES[21][0], "막혔을 때", ["업무망 차단 → 전산 담당에게 *.workers.dev 허용 요청", "키 분실 → '서버_세우기.cmd' 다시 실행 → 새 키", "자세한 방법은 사용 설명서 8.5절"], kicker=CHIP)
