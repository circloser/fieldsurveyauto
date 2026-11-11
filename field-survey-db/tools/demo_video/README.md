# 시연 영상 도구 (tools/demo_video)

오토다타의 **실제 화면을 구동·녹화**해 자막이 달린 구동 시연 영상(1920×1080 · 30fps · H.264 mp4 · 음성 없음)을 만드는 도구다.
위 1920×960 이 화면 영역, 아래 120px 이 자막 띠다. 장면(scene)마다 파이썬 스크립트를 쓰고, 마지막에 장면들을 이어 한 편으로 만든다.

- 자료는 `examples/`(가상의 야생조류 조사표)만 쓴다. 실제 `data/` · `dist/` · 설정 파일은 읽지도 쓰지도 않는다.
- 양식 서버는 이미 켜져 있는 **로컬** `http://127.0.0.1:8787`(wrangler dev)만 쓴다. 로컬 주소가 아니면 시작하지 않는다.
- 산출물은 모두 `build/demo_video/` 아래에 생긴다(경로는 ASCII — OpenCV 가 한글 경로를 못 읽는다).
- 설치할 것은 없다: `.venv` 의 playwright(Edge 채널) · OpenCV · numpy · Pillow · PyMuPDF 와 Windows 내장 인코더만 쓴다.

```
tools/demo_video/
  make_demo.py     실행기 — 장면 녹화 → 합성(미리 보기 / 최종)
  rec.py           녹화 라이브러리 — Studio(장면 하나의 녹화), Track(화면이 찍히는 쪽)
  compose.py       합성 — take → 1920×1080 프레임(배치·자막·커서) → H.264
  review.py        검수 — 모아 보기 PNG(sheet) · 한 장(frame) · 수치(info)
  stills.py        내려받은 PDF·엑셀 → PNG (still 배치용)
  capture.py       프레임 받는 프로세스(브라우저 디버깅 포트에 직접 연결)
  helper.py        시연 녹화용 도우미(작업 화면 서버) 프로세스
  encode.py / encode.ps1 / transcode.ps1    H.264 인코딩(Windows 내장 인코더)
  page_tools.js    쪽에 넣는 화면 도구(강조 테두리 · 목록 펼친 모습 · 부드러운 스크롤)
  scenes/<id>.py   장면 스크립트   (s99_smoke · s98_extras = 도구 점검용 예제)
```

---

## 1. 빨리 시작

```python
# tools/demo_video/scenes/s20_flow1.py
STATE_OUT = "after_flow1"          # 끝난 뒤 도우미 data 를 이 이름으로 저장(다음 장면이 STATE_IN 으로 이어받는다)

async def run(studio):
    pc = await studio.pc()                                   # PC 작업 화면(1280×640 CSS 픽셀 → 1920×960 프레임)
    await studio.card("흐름 1 · 템플릿 만들기",                # 제목 카드 — 떠 있는 동안 쪽을 미리 연다
                      ["빈 양식을 올리면 추출할 칸을 자동으로 잡습니다", "이름을 붙여 템플릿으로 저장합니다"],
                      kicker="FLOW 1", prepare=pc.goto("/pdf-designer"))
    studio.chip("흐름 1 · 템플릿 만들기")                      # 자막 띠 왼쪽에 계속 떠 있는 단계 표시

    studio.caption("빈 양식 PDF 를 끌어다 놓습니다")            # 자막을 바꾼다(기다리지 않는다)
    await pc.drop_file("#dropzone", studio.examples / "야생조류_현장조사표_빈양식.pdf")
    await pc.page.wait_for_function("document.querySelectorAll('.pbox').length >= 5")   # 원래 Playwright page
    await pc.highlight("#pageHost", seconds=2.5, label="자동으로 잡은 칸")
    await studio.hold()                                      # 자막을 읽을 시간이 찰 때까지 기다린다

    studio.caption("이름을 적고 저장합니다")
    await pc.type("#tplName", "야생조류 현장 조사표", clear=True)
    await pc.click("#saveBtn")
    await studio.hold()
```

```bash
# 그 장면만 녹화해 미리 보기 mp4 + 모아 보기 PNG 를 만든다 (장면을 쓰는 동안 이것만 반복)
PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tools/demo_video/make_demo.py --scenes s20_flow1 --preview
#   → build/demo_video/preview/s20_flow1/s20_flow1.mp4
#   → build/demo_video/preview/s20_flow1/s20_flow1_sheet_01.png …   (2초 간격 9칸 — Read 로 본다)

# 여러 장면을 차례로 녹화해 한 편으로
.venv/Scripts/python.exe tools/demo_video/make_demo.py --scenes s10_intro,s20_flow1,s30_flow2,s40_flow3,s90_outro --out "build/demo_video/out/오토다타_시연.mp4"

# 녹화는 그대로 두고 합성만 다시(자막 띠 모양·인코딩만 바꿨을 때, 한 장면만 다시 찍은 뒤)
.venv/Scripts/python.exe tools/demo_video/make_demo.py --scenes s10_intro,s20_flow1,s30_flow2 --compose-only
```

명령은 `field-survey-db` 폴더에서 실행한다. 파이썬은 반드시 `.venv/Scripts/python.exe`.

### make_demo.py 인자

| 인자 | 뜻 |
|---|---|
| `--scenes a,b,c` | 장면 id 들(순서대로). `scenes/<id>.py`. id 는 영문·숫자·`_`·`-` 만 |
| `--preview` | 장면마다 따로 `build/demo_video/preview/<id>/<id>.mp4` + 모아 보기 PNG. 실패한 장면도 **찍힌 데까지** 미리 보기를 만든다(어디서 멈췄는지 볼 수 있다) |
| `--compose-only` | 녹화하지 않고 기존 take 로 합성만 |
| `--out 경로.mp4` | 최종 영상 경로(기본 `build/demo_video/out/demo.mp4`). 한글 경로도 된다 |
| `--quality N` | H.264 품질 기준 0~100(기본 75). `0` 이면 `--bitrate`(평균 비트레이트) 기준 |
| `--max-mb N` | 최종 영상이 N MB(기본 60)를 넘으면 품질을 5~15씩(60까지) 낮춰 다시 인코딩. `0` 이면 끔. 미리 보기에는 적용하지 않는다 |
| `--encoder auto\|direct\|intermediate` | 인코딩 경로(아래 8절). 기본 auto = direct, 안 되면 intermediate |
| `--hw` | 하드웨어 인코더 사용(기본은 소프트웨어 — 결과가 일정하다) |
| `--sheet-every 초` · `--no-sheet` | 모아 보기 간격 · 만들지 않기 |
| `--timeout 초` | 장면 하나의 녹화 제한 시간(기본 900) |

끝나면 `결과: h264 1920x1080 30.0fps · … (예상 …초, 차이 …초) · …MB · 정지 화면 PSNR …dB` 한 줄과, 자막마다 표시 시간·글자 수(읽을 시간이
모자라면 경고)가 찍힌다. 규격(h264·1920×1080·30fps·길이 차이 ±0.2초)에 맞지 않으면 종료 코드가 1 이다.

---

## 2. 장면 모듈

```python
STATE_IN = None            # 이어받을 상태 이름 — build/demo_video/state/<이름>/data 를 복사해 시작한다
STATE_OUT = None           # 장면이 예외 없이 끝나면 도우미 data 를 이 이름으로 저장한다
SEED_TEMPLATE = False      # True 면 예제 템플릿 '야생조류 현장 조사표'(examples/template_boxes.json + 빈 양식 PDF)를 미리 넣고 시작한다

async def run(studio): ...
```

- 장면마다 **새 도우미 프로세스**(임시 작업 폴더 `build/demo_video/work/<id>/home`)와 **새 브라우저**로 시작한다.
  앞 장면에서 이어지는 것은 `STATE_IN` 으로 받은 **data 폴더뿐**이다(템플릿·양식 목록·받은 기록).
  도우미의 메모리 상태(방금 불러온 양식, 마지막 추출 결과), 열려 있던 쪽, 브라우저 저장소(localStorage)는 이어지지 않는다 — 필요한 화면은
  `async with studio.paused():` 안에서 다시 만든다.
- 디지털 입력 양식을 만들면 로컬 양식 서버(8787)에 양식이 생긴다. 다음 장면이 이어 쓰지 않는 양식은 장면 끝에서 지우는 편이 좋다
  (`scenes/s98_extras.py` 맨 끝의 `POST {studio.base}/api/forms/<id>/delete` 참고).
- 공개 서버(autodata.singlena.workers.dev)로는 어떤 요청도 보내지 않는다. `track.goto()` 는 로컬 주소가 아니면 거부한다.
  웹 시작 페이지(`http://127.0.0.1:8787/`)는 이 PC 의 실제 도우미 포트(8765~)를 훑으니 열지 않는 편이 좋다(`/manual`, `/f/…` 는 괜찮다).

---

## 3. Studio — 장면 하나의 녹화

`make_demo.py` 가 만들어 `run(studio)` 에 넘긴다. (직접 쓸 때: `async with Studio("id", state_in=None, seed_template=False) as studio:`)

### 쪽 열기

| 호출 | 설명 |
|---|---|
| `pc = await studio.pc()` | PC 작업 화면 쪽. 1280×640 CSS 픽셀 @1.5 → **1920×960** 프레임. 처음 부를 때 브라우저를 띄우고(그 시간은 영상에서 잘린다), 다시 부르면 같은 쪽을 돌려준다 |
| `phone = await studio.phone(geolocation=None, user_agent=None)` | 휴대전화 쪽. 390×844 @2 → **780×1688** 프레임, 터치. `geolocation=(위도, 경도)` 를 주면 위치 권한을 허용한다(안 주면 거부 상태) |

한 장면에서 PC 와 휴대전화를 **동시에** 찍는다(각자 브라우저). 쪽은 빈 화면으로 시작하니 `await pc.goto("/…")` 로 연다.

### 자막 · 시간

| 호출 | 설명 |
|---|---|
| `studio.caption("문장\n둘째 줄", say=None)` | 지금부터 자막을 바꾼다(최대 2줄, 가운데). 기다리지 않는다. `caption(None)` 은 지움. 한 줄이 넘치면 두 줄로 나누고, 그래도 넘치면 글자를 줄이고(26px 까지), 끝내 넘치면 `…`. `say=` 는 내레이션이 자막과 다르게 읽을 문장(자막 시각표에 함께 적힌다) |
| `await studio.hold(extra=0, at_least=None)` | 지금 자막이 **표시된 뒤로** 읽는 시간 `max(2.5초, 글자 수÷7초)` 이 찰 때까지 기다린다(+extra). 자막을 띄운 뒤에 한 조작 시간은 이미 읽은 시간으로 친다. 글자 수는 공백·줄바꿈을 뺀 수. `at_least=초` 를 주면 적어도 그만큼 띄워 둔다(내레이션 길이에 맞출 때) |
| `await studio.wait(초)` | 그냥 기다린다 |
| `studio.chip("흐름 1 · 템플릿 만들기")` | 자막 띠 왼쪽에 계속 떠 있는 현재 단계 표시. `chip(None)` 지움 |
| `async with studio.fast(4):` | 이 구간은 4배속으로 줄이고 화면 오른쪽 위에 `▶▶ 4배속` 을 표시한다(긴 처리 대기를 정직하게 줄이기) |
| `async with studio.paused():` | 이 구간은 영상에서 **잘라 낸다**(준비 동작). 구간이 끝난 순간의 화면부터 이어진다 |
| `studio.mark("이름")` | 표지 — `review.py info` 에 영상 시각이 찍힌다 |
| `studio.now()` · `studio.out_now()` | take 시작부터의 원본 시간 · 지금까지의 영상 길이(초) |
| `studio.log("…")` | 콘솔과 take.json 에 남는 기록 |

시계는 `time.perf_counter` 하나다. 자막·배치·구간·커서·프레임 시각이 모두 같은 시계로 기록된다.

### 배치 — `studio.layout(kind, **옵션)`

그 시각부터 화면 배치를 바꾼다(0.3초 교차 전환). 기본은 `"pc"`.

| kind | 모습 | 옵션 |
|---|---|---|
| `"pc"` | PC 화면 전체 | `track="pc"` |
| `"split"` | 왼쪽 휴대전화(기기 테두리, 높이 880) + 오른쪽 PC(0.7배) + 이름표 | `phone_label="휴대전화(현장)"`, `pc_label="PC 작업 화면"`, `focus="phone"\|"pc"`(그쪽에 연두색 테두리) , `phone="phone"`, `pc="pc"` |
| `"phone"` | 휴대전화를 크게(높이 924) + 옆에 설명 글(둘을 한 덩어리로 가운데에 둔다) | `title=`, `lines=[…]`, `kicker=`, `side="left"\|"right"`(휴대전화 자리). 글이 없으면 휴대전화만 가운데 |
| `"still"` | 그림 파일을 화면에 맞춰 | `image=`(필수) , `zoom=1.3` 또는 `(처음, 끝)` , `pan=((x0, y0), (x1, y1))` 0~1(가운데에 올 지점) , `seconds=`(움직이는 시간, 기본 6) , `fit="contain"\|"cover"\|"width"` , `title=`(왼쪽 위 이름표) , `bg="#rrggbb"` |

`still` 의 그림은 take 폴더로 복사되므로 나중에 원본이 없어도 합성된다. 그림 만드는 도우미:

```python
png = studio.still_from_pdf(pdf, page=0, dpi=150)                       # PDF 한 쪽 → PNG
png = studio.still_from_xlsx(xlsx, sheet=0, max_rows=28, max_cols=12, title=None)   # 엑셀 시트 → 표 그림(열 머리글·줄 번호·시트 탭)
studio.layout("still", image=png, zoom=(1.0, 1.3), pan=((0.5, 0.2), (0.5, 0.4)), seconds=4, title="내려받은 엑셀")
```

### 카드 — `await studio.card(title, lines=[…], seconds=None, kicker=None, theme="dark"|"green", foot=None, prepare=None)`

제목·요약 카드를 화면 가득 보여 준다(앱과 같은 Pretendard 글꼴·색, 줄마다 살짝 올라오며 나타남). 흐름 제목·도입·마무리에 쓴다.
`seconds` 를 안 주면 글자 수로 정한다(최소 3초). `prepare=` 에 코루틴(예: `pc.goto("/entry")`)을 주면 카드가 떠 있는 동안 그 일을 하고,
그 일이 끝나야 카드가 내려간다. 끝나면 이전 배치로 돌아간다. 카드에는 커서가 없다.

### 그 밖

| 이름 | 설명 |
|---|---|
| `studio.base` | 도우미 주소(`http://127.0.0.1:885x`) |
| `studio.forms_origin` | 양식 서버 주소(`http://127.0.0.1:8787`) |
| `studio.examples` | `examples/` 폴더(Path) |
| `studio.take_dir` | 이 장면의 take 폴더(내려받은 파일은 `take_dir/downloads/`) |
| `studio.save_state("이름")` | 끝난 뒤 data 를 저장(모듈의 `STATE_OUT` 과 같다) |

---

## 4. Track — 화면이 찍히는 쪽 (`pc`, `phone`)

조작은 사람처럼 보이게 한다. `target` 은 **선택자 문자열**(여럿이면 첫 번째) · **Playwright Locator** · **`(x, y)` 좌표** 중 하나.
요소가 화면 밖이면 먼저 부드럽게 스크롤한다. 원래 Playwright 객체는 `track.page`(Page) · `track.context` 로 꺼내 쓴다.

| 호출 | 설명 |
|---|---|
| `await t.goto("/extract")` | 쪽 이동 — 도우미 기준 상대 경로, 또는 로컬 주소 전체(`studio.forms_origin + "/f/…"`). `wait="load"`, `timeout=30000` |
| `await t.wait_for(selector, state="visible", timeout=30000)` | 요소가 나타날 때까지(= `page.wait_for_selector`) |
| `await t.move_to(target, duration=None, at=None)` | 커서 이동. 살짝 휜 길을 가속·감속하며 0.4~0.9초(거리에 따라). 실제 마우스도 같은 길로 움직여 hover 가 반응한다. `at=(가로 비율, 세로 비율)` 로 요소 안의 지점 |
| `await t.click(target, at=None, double=False, button="left", modifiers=None, real=True, pause=0.22)` | 이동 → 잠깐 멈춤 → 누름(물결 표시). `modifiers=["Shift"]`. `real=False` 면 누르는 모습만 보여 주고 실제로는 안 누른다. 휴대전화 쪽에서는 `tap` |
| `await t.drag(source, dest, at=None, to_at=None, duration=None, hold=0.15, modifiers=None)` | 끌기 — 누른 채 옮겨 놓는다(빈 곳에 박스 그리기 등) |
| `await t.type(target, "글자", cps=11, clear=False, ime=True, enter=False)` | `target` 을 눌러(None 이면 지금 칸에) 한 글자씩 친다. `cps` = 초당 글자 수(영문 기준). 한글은 입력기처럼 자모를 조합해 보인다(ㄱ→가→강, 한 글자에 2~3배). `ime=False` 면 조합 없이 한 글자씩. `clear=True` 면 먼저 전체 선택해 지운다 |
| `await t.press("Enter")` | 키 누르기(`"Control+Z"`, `"Delete"` …) |
| `await t.select(target, label=None, value=None, index=None)` | `<select>` 고르기 — 목록이 펼쳐지고 커서가 선택지로 가서 누르는 모습 뒤에 실제 값을 고른다. `label` 은 부분 일치 허용 |
| `await t.scroll_to(target, align="center", duration=None, container=None)` | 요소가 보이게 부드럽게 스크롤(`center`·`start`·`end`·`nearest`). 감싸고 있는 스크롤 영역을 안쪽부터 쪽 전체까지 차례로 움직인다. `target` 이 숫자면 쪽의 그 세로 위치. `container="#sel"` 이면 그 영역만 |
| `await t.scroll_by(dy, dx=0, duration=None, container=None)` | 지금 자리에서 그만큼 |
| `await t.highlight(target, seconds=2.5, label=None, color="#c2255c", pad=6, dim=False, wait=False)` | 요소 둘레에 강조 테두리(짧은 라벨). `dim=True` 면 나머지를 살짝 어둡게. **기다리지 않고 바로 돌아온다**(`wait=True` 면 사라질 때까지) |
| `await t.clear_highlights()` | 강조 모두 지움 |
| `await t.drop_file(target, 파일 또는 [파일…], input=None)` | 커서가 화면 밖에서 파일 이름표를 들고 들어와 `target` 에 놓는 모습 뒤에 실제로 파일을 넣는다(`set_input_files`). 파일 입력은 `target` 안의 `input[type=file]`(target 이 입력이면 그것), 다른 곳이면 `input="#sel"` |
| `path = await t.download(target)` | 눌러서 내려받은 파일을 `take_dir/downloads/` 에 저장하고 경로를 돌려준다 |
| `await t.tap(target, at=None, pause=0.3)` | (휴대전화) 터치 — 닿는 자리에 원을 표시하고 누른다 |
| `t.answer("메시지 일부", text=None, accept=True)` | 대화 상자 응답을 미리 정한다(아래 6절) |
| `t.cursor_hide()` · `t.cursor_show()` · `t.cursor_at(x, y)` | 커서 숨김·보임·그 자리로 바로 옮김 |
| `await t.use_page(page)` | 찍는 대상을 같은 창의 다른 쪽(새 탭·팝업)으로 바꾼다. 이후 조작도 그 쪽에 한다 |
| `await t.point(target, at=None)` | 요소 안 한 점의 화면 좌표(CSS 픽셀) |

새 탭으로 열리는 링크(`target=_blank`):

```python
home = pc.page
async with pc.context.expect_page() as info:
    await pc.click("a.help")
manual = await info.value
await manual.wait_for_load_state("load")
await pc.use_page(manual)          # 이제 설명서 탭이 찍힌다
...
await pc.use_page(home)
await manual.close()
```

---

## 5. 좌표 · 배율

- 좌표는 모두 **CSS 픽셀**(쪽이 아는 크기)이다. PC 는 가로 1280 × 세로 640, 휴대전화는 390 × 844.
  영상 프레임은 PC ×1.5(1920×960), 휴대전화 ×2(780×1688)로 찍힌다 — 좌표에 배율을 곱하지 않는다.
- PC 화면은 세로가 640 CSS 픽셀로 **낮다**(16:9 영상에서 자막 띠 120px 을 뺀 2:1). 한 화면에 덜 들어오니 보여 줄 곳으로 `scroll_to` 한다.
- 창 크기를 바꾸지 않는다(`set_viewport_size` 금지) — 프레임 크기가 달라지면 찌그러진다.
- 화면 12px 글자는 영상에서 18px 로 찍힌다(또렷하다). `split` 배치의 PC 는 0.7배(12px → 12.6px)라 작은 글자는 겨우 읽힌다 — 자세히 보여 줄 때는 `pc` 배치로.

---

## 6. 흔한 함정

**기다림**
- 조작 뒤 화면이 바뀌기를 기다릴 때는 조건으로 기다린다: `await pc.wait_for("#formDetail:not([hidden])")`,
  `await pc.page.wait_for_function("document.querySelectorAll('.pbox').length >= 5")`. 무작정 `wait(3)` 은 느린 날 실패한다.
- 그림이 다 그려질 때까지: `await pc.page.wait_for_function("[...document.querySelectorAll('#pageHost img')].every(i => i.complete && i.naturalWidth > 0)")`.
- 오래 걸리는 처리(추출·OCR)는 `async with studio.fast(4):` 안에서 기다린다. 화면에 `▶▶ 4배속` 이 찍힌다.
- `hold()` 는 **영상 시간**으로 센다. `fast(n)` 안에서는 실제로 n배 오래 기다리고, `paused()` 안에서는 기다리지 않는다.
- 장면 끝에는 `await studio.hold()` 를 둔다 — `run()` 이 끝나는 순간 take 가 끝난다.

**잘라 내기**
- 첫 쪽 열기·로그인 같은 준비는 `async with studio.paused():` 안에. 그 안에서 바꾼 자막·배치는 구간이 끝나는 지점에 한꺼번에 나타난다.
- 카드를 쓰면 `prepare=pc.goto(...)` 로 카드 뒤에서 쪽을 여는 편이 자연스럽다.

**대화 상자**(alert · confirm · prompt)
- 헤드리스 브라우저에는 대화 상자 창이 없다. 기본은 **확인**(prompt 는 기본값)으로 처리하고, 처리하기 전 1.4초 동안 영상 위에 대화 상자를
  그려 보여 준다(메시지·버튼, 고른 버튼이 눌리는 모습). 콘솔에 `[pc] 대화 상자(confirm): '…' → 확인` 이 찍힌다.
- 응답을 바꾸려면 **누르기 전에** 정해 둔다: `pc.answer("모두 지울까요", accept=False)`, `phone.answer("보낸 사람 이름", text="홍길동")`.
- 보여 주지 않고 바로 처리: `pc.dialog_show = 0`. 기본을 취소로: `pc.dialogs = "dismiss"`.
- 대화 상자가 떠 있는 동안 그 쪽의 자바스크립트는 멈춘다(강조 테두리도 그대로 멈춰 있다).
- 예상하지 못한 alert(오류 메시지)도 영상에 찍힌다 — 미리 보기에서 확인한다.

**CSP**
- 양식 서버 쪽에는 CSP 가 있다. 이 도구는 모든 쪽을 `bypass_csp=True` 로 열어 `page.evaluate` 가 막히지 않는다.

**쪽 이동 뒤**
- 화면 도구(강조·목록·스크롤)는 쪽마다 다시 들어간다(`add_init_script`) — 쪽이 바뀌어도 `highlight`·`select`·`scroll_to` 는 그대로 된다.
  커서는 영상 위에 따로 그리므로 쪽이 바뀌어도 그 자리에 있다.
- 켜 둔 강조 테두리는 쪽이 바뀌면 사라진다. 새 쪽에서 다시 `highlight` 한다.
- 누르자마자 쪽이 바뀌면 누름 물결이 새 쪽 위에 0.5초 남는다(실제 화면 녹화와 같다).

**커서**
- 커서는 화면에 찍히지 않고 **합성할 때 그린다**(헤드리스 캡처에는 커서가 없다). 그래서 `pc.page.click()` · `pc.page.hover()` 처럼
  Playwright 를 직접 부르면 실제 마우스는 움직이지만 영상의 커서는 그대로다 — 보이는 조작은 `pc.click()` · `pc.move_to()` 로 한다.
  준비 동작(`paused()` 안)은 `pc.page.…` 를 직접 써도 된다.
- `<select>` 를 `pc.click()` 으로 누르지 않는다(헤드리스에서는 목록 창이 안 찍힌다) — `pc.select()` 를 쓴다.
- 파일 선택 창도 안 찍힌다 — `drop_file()` 을 쓴다.

**휴대전화**
- `phone.click()` 은 `tap()` 과 같다. 가상 키보드는 나오지 않는다. 입력 칸을 터치한 뒤 `await phone.type(None, "글자")` 로 지금 칸에 친다.
- 필수 칸이 비면 양식이 보내지 않는다. 여러 칸을 다 치기 길면 `tools/manual_shots.py` 의 `_phone_values` 처럼 '쓰던 기록'(localStorage)으로
  미리 채우고 한두 칸만 화면에서 친다(`scenes/s98_extras.py` 에 예가 있다).

**자료·경로**
- 내려받은 파일 이름은 한글일 수 있다. PDF·엑셀은 `still_from_pdf`·`still_from_xlsx` 로 PNG 를 만들어 `still` 배치에 넘긴다(이 PNG 는 ASCII 경로).
- 장면 id · 상태 이름은 ASCII 만.

**동시에 돌리기**
- 같은 PC 에서 **동시에 2개까지만** 녹화한다(`build/demo_video/locks/slot_*.lock`). 셋째는 `녹화 자리 2개가 모두 쓰이는 중…` 을 찍고 기다린다.
- 도우미·브라우저 포트는 8851~8899 에서 빈 것을 잠금 파일과 함께 잡는다. 남의 프로세스를 이름으로 죽이지 않는다 — 이 도구는 자기가 띄운 것만 정리한다.

---

## 7. 미리 보기 · 검수

```bash
# 모아 보기 PNG — 영상 파일 또는 장면 id(take 를 인코딩 없이 바로 그린다)
.venv/Scripts/python.exe tools/demo_video/review.py sheet build/demo_video/preview/s20_flow1/s20_flow1.mp4 --every 2
.venv/Scripts/python.exe tools/demo_video/review.py sheet s20_flow1 --at 9.6,10.0,10.4,10.8 --cols 2 --rows 2 --out build/demo_video/preview/s20_flow1/detail
# 한 시각의 원본 크기(1920×1080) 프레임
.venv/Scripts/python.exe tools/demo_video/review.py frame build/demo_video/preview/s20_flow1/s20_flow1.mp4 10.2
# 수치: 영상은 코덱·크기·fps·길이·비트레이트 / take 는 구간·자막 표시 시간·프레임 통계
.venv/Scripts/python.exe tools/demo_video/review.py info build/demo_video/out/demo.mp4
.venv/Scripts/python.exe tools/demo_video/review.py info s20_flow1
```

- 모아 보기 한 장은 640×360 칸 9개(3×3), 칸 왼쪽 위에 영상 시각. `--every` 간격, `--at` 으로 시각 지정, `--cell 960x540` 으로 칸 크기.
- `info <장면 id>` 의 자막 줄: `자막 00:08.5 표시 4.57초 · 32자(필요 4.6초) · '…'` — 표시 시간이 모자라면 `← 읽을 시간이 모자랍니다`.
- 미리 보기 결과 줄의 `5분이면 약 …MB` 는 그 장면의 밀도로 5분을 채웠을 때의 크기다(움직임이 많은 장면일수록 크다).

---

## 8. 합성 · 인코딩

- 출력 시각 → (take, 원본 시각) 대응(잘라 낸 구간·배속 반영) → 쪽마다 그 시각 이전의 가장 최근 프레임 → 배치 → 커서·누름 물결·터치·파일 이름표·
  대화 상자 → 자막 띠(어두운 바탕, 흰 글자 Pretendard, 최대 2줄) + 단계 표시 + 배속 표시. 바뀐 것이 없으면 앞 프레임을 그대로 쓴다.
- 장면 사이 0.4초 교차 전환(앞 장면의 마지막 화면 ↔ 뒤 장면의 첫 화면), 배치 0.3초 · 자막 0.2초 페이드, 영상 맨 끝 1초 정지.
  예상 길이 = Σ(장면 길이) + 0.4초 ×(장면 수 − 1) + 1초.
- 인코딩(ffmpeg 없음 — Windows 내장 Media Foundation):
  - **direct(기본)**: 프레임을 NV12(BT.709, 제한 범위)로 바꿔 이름 있는 파이프로 `encode.ps1` 에 흘린다 → WinRT MediaTranscoder 가 바로 H.264 로.
    중간 파일이 없고 손실이 한 번뿐이다.
  - **intermediate(대체)**: `cv2.VideoWriter('mp4v')` 중간 파일 → `transcode.ps1`(하드웨어 가속, 실패하면 `-NoHardware`) → H.264.
    direct 가 시작하지 못할 때만 쓴다(화질이 1~2dB 낮다).
  - 인코더 설정: **품질 기준**(CODECAPI_AVEncCommonQuality, 기본 75) · 키프레임 5초 간격 · CABAC · Main 프로파일 · 소프트웨어 인코더.
    기본값(평균 비트레이트 + 키프레임 1초)은 정지 화면이 많은 화면 녹화에서 비트의 절반을 키프레임에 쓰고, 움직임 직후 정지 화면이 뭉개진다.
- 끝나면 cv2 로 다시 열어 코덱·해상도·fps·프레임 수·길이를 검사하고, 합성 중에 잡아 둔 정지 화면(20프레임째 그대로인 화면, 최대 8곳)을
  영상에서 다시 풀어 **PSNR** 을 잰다(36dB 아래면 경고).
- 영상 옆에 **자막 시각표** `<영상 이름>.events.json` 을 쓴다: `[{"t": 뜨는 시각(최종 영상 기준 초), "text": 자막, "say": 읽기용(있을 때), "mark": 같은 순간의 표지(있을 때), "end": 내려가는 시각, "take": 장면 id}, …]`.

### 내레이션 도구(tools/demo_audio)와 잇기

이 도구가 만드는 것은 **무음판**(H.264 영상 트랙만)이다. 음성은 `tools/demo_audio` 가 붙인다 — 그쪽이 받는 것은 "언제 어떤 문장"(위 `events.json` 꼴 그대로)과 무음판이다.

```python
# (장면 안) 자막을 내레이션 길이만큼은 띄워 둔다
from tools.demo_audio import Narrator
nar = Narrator()
text = "QR 코드를 휴대전화로 찍으면 입력 화면이 열립니다."
studio.caption(text)                      # 다르게 읽히려면 studio.caption(text, say="읽기용 문장")
...조작...
await studio.hold(at_least=nar.duration(text) + 0.3)

# (합성 뒤) 무음판 + 자막 시각표 → 음성판.  영상 트랙은 다시 인코딩하지 않는다(무음판과 화면이 비트 단위로 같다)
import json
from tools.demo_audio import narrate
from tools.demo_audio.mux import mux
events = json.load(open("build/demo_video/out/demo.events.json", encoding="utf-8"))
track = narrate(events, total_s=영상_길이, out_wav="build/demo_video/out/narration.wav", narrator=nar)
r = mux(None, track.path, "build/demo_video/out/demo_narrated.mp4", fps=30, method="remux", silent="build/demo_video/out/demo.mp4")
```

이 PC 에서 스모크 미리 보기(direct 인코더 결과)에 시험 음을 `mux(…, method="remux", silent=…)` 로 붙여 보았다: `ok`, 영상 트랙 해시 동일, 1.1초.

---

## 9. 내부 구조

```
make_demo.py ── Studio(rec.py) ─┬─ helper.py   도우미(작업 화면 서버) 프로세스  ← 임시 data 폴더만
   (asyncio + Playwright)      ├─ msedge (헤드리스, --force-device-scale-factor, --remote-debugging-port)  PC / 휴대전화
                               └─ capture.py  쪽마다 하나 — 디버깅 포트(웹소켓)에서 화면 전송 프레임을 직접 받아 디스크에
compose.py ── take 읽기 → 프레임 그리기 → encode.py → powershell encode.ps1 (Media Foundation H.264)
```

- **왜 프레임을 따로 받나**: 화면 전송(CDP `Page.startScreencast`)은 프레임마다 받았다는 응답을 보내야 다음 프레임이 온다(밀린 프레임은 브라우저가 버린다).
  녹화 프로세스가 Playwright 호출로 0.1~0.3초씩 멈추면 그 사이 움직임이 끊겼다. `capture.py` 는 받자마자 응답하고 쓰기만 한다.
- **왜 커서를 합성 때 그리나**: 헤드리스 캡처에는 커서가 없다. 쪽 안에 가짜 커서를 그리면 커서가 움직일 때마다 화면 전체 프레임이 오고(디스크·부하),
  받는 쪽이 밀리면 커서가 끊긴다. 좌표·시각만 기록해 두고 합성할 때 그리면 항상 매끄럽고 또렷하다. 실제 마우스도 같은 길로 보내므로 hover 는 그대로 반응한다.
- **Playwright 호출 가볍게**: Playwright(파이썬)는 API 호출마다 `inspect.stack()` 으로 호출 위치를 찾는데, 이 PC 에서는 그 안의 파일 확인(os.stat)이
  가끔 수 ms 씩 걸려 호출 하나가 0.1~0.4초로 늘어졌다. `rec.speed_up_playwright()` 가 이 프로세스 안에서만 같은 정보를 파일 확인 없이 만드는 함수로 바꿔 끼운다
  (호출 2~3ms 로 안정). Playwright 파일은 고치지 않는다.
- **디버깅 포트**: 브라우저마다 `--remote-debugging-port`(8851~8899 중 빈 것, 127.0.0.1 전용)를 열어 `capture.py` 가 붙는다. 녹화가 끝나면 브라우저와 함께 닫힌다.
- **도우미**: `tools/manual_shots.py` 의 `start_helper()` 와 같은 방식(설정 경로를 임시 폴더로, 저장소 객체 갈아 끼우기)인데, `app.config` 를 불러올 때부터
  임시 폴더를 설치 폴더로 알게 해서 실제 `ai_config.txt` · `ai_settings.enc` · `forms_config.txt` · `data/` 를 읽지도 쓰지도 않는다.
  AI 키 환경변수는 지우고, 백업 폴더 기본값도 작업 폴더 옆으로 돌린다. 녹화 프로세스가 죽으면 함께 끝난다(부모 PID 감시 + Windows 작업 개체).
- **take 폴더** `build/demo_video/takes/<id>/`:
  - `<쪽>.bin` 프레임(PNG, 카드는 JPEG)을 이어 붙인 파일 · `<쪽>.idx` JSON 줄 `{i, t(받은 시각), ts(브라우저가 찍은 시각), o(위치), n(크기), k(c 화면 전송 | s 정지 화면)}`
  - `take.json` — `duration`(원본 초) · `segments`[[시각, 배속(0=잘라냄)]] · `events`(caption / chip / layout) · `marks` · `tracks`{쪽: 크기·커서 이동·누름·터치·이름표·대화 상자} · `log`
  - `stills/` 그림 · `downloads/` 내려받은 파일 · `helper.log`
  - 프레임 저장 간격: 보통 속도 12.5ms(초당 80장 이하 — 화면이 120~240Hz 면 프레임이 그만큼 많이 온다), 배속 구간은 그 n배, 잘라 내는 구간은 마지막 한 장만.
    화면이 0.15초 멎으면 정지 화면(PNG)을 한 장 더 받아, 화면 전송이 마지막 프레임을 놓쳐도 정지 화면은 항상 최신이다.
- **상태** `build/demo_video/state/<이름>/data` · **잠금** `build/demo_video/locks/` (`slot_1.lock`·`slot_2.lock` 녹화 자리, `port_<n>.lock` 포트 — 주인 PID 와 시작 시각을 적고,
  주인이 죽은 잠금은 다음 사람이 회수한다) · **임시** `build/demo_video/work/<id>/`(성공하면 지운다) · `build/demo_video/tmp/`(인코딩 임시 파일).

---

## 10. 이 PC 에서 잰 값 (2026-11-10)

**중간 파일 방식 비교**(10초 시험 영상: 정지 → 스크롤 → 정지 → 커서 이동, 합성 원본 프레임 대비 PSNR)

| 방식 | 중간 파일 | 중간 파일 PSNR | 최종 H.264 PSNR(정지 화면) | 판단 |
|---|---|---|---|---|
| cv2 FFMPEG `mp4v` | 4.9 Mbps(5분 ≈ 180MB) | 35.9~37.1dB | 35.9~37.1dB | `OPENCV_FFMPEG_WRITER_OPTIONS`(qmin/qmax, qscale, 비트레이트, g)는 이 OpenCV(5.0) 빌드에서 **효과가 없었다**(결과 파일이 바이트까지 같다). 대체 경로로만 쓴다 |
| MJPG AVI(cv2 내장, 품질 95·100) | 58.6 Mbps(5분 ≈ 2.2GB) | 40.3~40.9dB | **27.8~28.8dB** | Media Foundation 이 JPEG 의 전체 범위(0~255) 밝기를 제한 범위로 잘못 다뤄 명암이 틀어진다. 쓰지 않는다 |
| **직접(NV12 → encode.ps1)** | 없음 | — | 37.9~38.8dB(2.5Mbps 평균 비트레이트) | 채택 |

- 4:2:0 색 표본의 한계: 같은 화면을 NV12 로 바꿨다 되돌리기만 해도 40~41dB(cv2 로 푼 영상 기준으로는 약 37.5~39dB)다. 색 글자·초록 박스가 많은 화면일수록 낮다.
- 품질 기준 인코딩(스모크 take 39초, 소프트웨어 인코더, 키프레임 5초, CABAC): 품질 70 → 7.7MB(1.56Mbps) · 75 → 8.25MB(1.67Mbps) · 80 → 8.8MB(1.79Mbps) · 90 → 10.7MB.
  정지 화면 PSNR 은 70 에서 36.1~38.3dB, 75 에서 36.3~38.4dB, 80 에서 36.5~38.6dB(분할 화면이 가장 낮다). 품질 60 은 분할 화면이 35.4dB 로 내려간다
  (이 수치는 움직임을 39초에 몰아 넣은 첫 스모크 take 기준이다).
  같은 take 를 기본 설정(평균 2.5Mbps, 키프레임 1초)으로 인코딩하면 10.4MB 인데 분할 화면이 32.8dB 였다.
- **스모크 미리 보기**(`s99_smoke`, 품질 75): h264 · 1920×1080 · 30fps · 955프레임 31.83초(예상 31.82초, 차이 +0.015초) · 6.48MB(1.63Mbps) · 정지 화면 PSNR 최소 38.5dB(4곳).
  녹화할 때마다 조작 시간이 조금씩 달라 길이는 30~32초 사이로 나온다.
  점검 장면 `s98_extras`(41.6초, 분할 화면이 길다)는 9.33MB(1.79Mbps) · PSNR 최소 36.3dB.
- **5분 예상 크기**: 스모크의 비트레이트(1.63Mbps)로는 약 61MB. 스모크는 모든 움직임을 39초에 몰아 넣은 것이라 실제 장면(자막 읽는 정지 화면이 많다)은 더 작다.
  take 8개를 이어 붙인 317초 시험은 품질 75 에서 72.3MB → `--max-mb 60` 이 품질을 60 까지 낮춰 56.9MB(1.44Mbps), 정지 화면 PSNR 최소 36.6dB 로 끝났다.
- 합성·인코딩 속도: 9514프레임(317초)에 147초(초당 약 65프레임).
- 녹화 중 프레임률: 화면 전송은 움직일 때 초당 100~120장이 온다(이 PC 의 화면이 240Hz). 저장은 12.5ms 간격으로 솎아 초당 48~60장.
  브라우저가 찍은 뒤 받기까지의 지연은 중간 4~5ms · 95% 15~20ms. 영상은 30fps 이므로 여유가 있다.

---

## 11. 알려진 한계

- **헤드리스 화면에 없는 것**: 브라우저 창 틀·주소 표시줄, 운영체제 파일 선택 창, `<select>` 목록 창, 대화 상자, `title` 풍선 도움말은 찍히지 않는다.
  목록과 대화 상자는 비슷한 모양을 그려 넣은 것이다(실제 Edge 의 모양과 조금 다르다). 파일 선택은 끌어 놓기 모습으로 대신한다.
- **커서는 화살표 하나**다. 링크 위에서 손 모양, 입력 칸에서 I 모양으로 바뀌지 않는다.
- **휴대전화**: 가상 키보드가 없고, 손가락으로 미는 모습은 그리지 않는다(스크롤은 화면만 움직인다). 실제 기기가 아니라 Edge 의 모바일 에뮬레이션이다.
- **분할 화면의 PC 글자**는 0.7배라 작다.
- **쪽 일부를 확대하는 배치는 없다**(그림 `still` 만 확대·이동).
- **상태 이어받기는 data 폴더만**이다(2절).
- **실패한 장면**은 찍힌 데까지 미리 보기가 나오지만, 최종 합성은 앞 장면이 실패하면 멈춘다(`--compose-only` 로 억지로 합칠 수는 있다 — 경고가 찍힌다).
- **색**: BT.709 제한 범위 4:2:0. 작은 색 글자의 가장자리는 색이 조금 번진다(PSNR 상한 약 38~40dB).
- **탐색**: 키프레임이 5초 간격이라 재생기에서 건너뛸 때 5초 단위로 걸린다.
- **프레임 받기**는 화면이 바뀔 때만 프레임이 온다. 아주 짧은 변화 직후 장면을 끝내면 마지막 변화가 0.15초 늦게 잡힐 수 있다 — 장면 끝에 `hold()` 를 둔다.
- `iframe` 안의 요소는 부드러운 스크롤 대신 바로 스크롤된다.
- **이 PC 전용**: Edge(`msedge` 채널), `.venv`, PowerShell 5.1 + .NET Framework 의 C# 컴파일러(encode.ps1 이 실행 중에 컴파일), `C:\Windows\Fonts`.
  Playwright 버전이 바뀌면 `speed_up_playwright()` 가 효과를 잃을 수 있다(기능은 그대로, 조금 느려질 뿐).
- 음성은 없다.
