# tools/demo_audio — 시연 영상 내레이션

자막 문장을 **Azure 신경망 음성(ko-KR-YuJinNeural)** 으로 합성해 한 줄의 음성 트랙으로 만들고, 영상에 얹어
H.264(avc1) + AAC 48kHz mp4 를 만든다. 화면 녹화·합성 도구(`tools/demo_video`)가 "언제(초) 어떤 문장"만 넘겨주면 된다.
영상은 내레이션 있는 판과 없는 판 두 가지로 나가고, 두 판은 화면·길이가 같고 음성 트랙만 다르다.

- 파이썬: `.venv\Scripts\python.exe`(표준 라이브러리 + numpy, 검증에만 cv2). ffmpeg 를 쓰지 않는다 — 인코딩은 Windows 내장 변환기(WinRT, PowerShell 5.1).
- 산출물: `build/demo_video/tts_cache`(클립 캐시), `build/demo_video/audio_tmp`(중간 파일, 끝나면 지움), `build/demo_video/audio_test`(자체 검증).
- 실행 위치: `field-survey-db` 폴더에서 `python -m tools.demo_audio …`.

## 영상 도구에서 부르는 법

```python
from tools.demo_audio import Narrator, build_track, narrate, mux, mp4info, measure_sync

nar = Narrator()                                  # voice="ko-KR-YuJinNeural", rate=None(기본 속도), cache_dir=build/demo_video/tts_cache

# 1) 녹화 전에: 자막을 모두 합성해 캐시에 넣는다(녹화 중에 Azure 를 기다리며 멈추지 않게)
nar.warm(["자막 1", ("자막 2", "읽기용 2"), {"text": "자막 3", "say": "읽기용 3"}])

# 2) 녹화 중에: 이 자막을 얼마나 띄워 둘지
hold = nar.duration("QR 코드를 휴대전화로 찍으면 입력 화면이 열립니다.")       # 초(앞 0.04 + 말소리 + 뒤 0.12). 캐시에 없으면 합성해서 잰다
# → 다음 자막은 (이 자막 시작 + hold + 0.25~0.4초) 뒤에 띄우면 문장 사이 숨이 자연스럽다. 더 일찍 띄우면 앞 문장이 잘린다(아래 '겹침').

# 3) 합성 뒤에: 자막 시각표 → 음성 트랙
events = [{"t": 1.2, "text": "자막", "say": "읽기용(선택)"}, …]             # t = 자막이 뜨는 시각(초, 최종 영상 기준)
track = narrate(events, total_s=영상_길이, out_wav="build/demo_video/out/narration.wav", narrator=nar)
for w in track.warnings: print("경고:", w)                                   # 겹침·영상 끝 넘김

# 4) 얹기 — 이미 만든 무음판(transcode.ps1 결과)에 음성만 붙인다(권장)
r = mux(중간_파일, track.path, "build/demo_video/out/demo_narrated.mp4", bitrate=4_000_000, fps=30, silent="…/demo_silent.mp4")
assert r["ok"], r["problems"]

# 5) 확인
s = measure_sync("…/demo_narrated.mp4", events, narrator=nar)                 # 각 클립의 실제 시작 시각 − 의도한 시각
assert s["ok"], s
```

### `tts.py` — 합성과 캐시

| 이름 | 하는 일 |
|---|---|
| `Narrator(voice="ko-KR-YuJinNeural", rate=None, cache_dir=None, pronounce=None, offline=False)` | `rate`: `"+8%"`·`"-5%"`·`1.08`. `offline=True` 면 캐시에 없는 문장에서 Azure 를 부르지 않고 `SpeechError`. |
| `.clip(text, say=None) -> Clip` | `Clip(path, duration, text, spoken, cached, lead=0.04, rms_db, peak_db, key)`. `path` 는 48kHz 16bit mono WAV. |
| `.duration(text, say=None) -> float` | 클립 길이(초). 캐시에 없으면 합성해서 잰다. |
| `.estimate(text, say=None) -> float` | Azure 없이 어림(글자 수 ÷ 5.5 + 0.16). 계획 단계용. |
| `.spoken(text, say=None) -> str` | 실제로 읽을 문장(자동 변환 결과). `.cached(text, say)` 는 캐시에 있는지. |
| `.warm(items) -> list[Clip]` | 여러 문장을 미리 합성. |
| `.verify(clip_or_text, say=None, force=False, threshold=0.9) -> dict` | Azure 받아쓰기로 되읽어 비교: `{transcript, lexical, similarity, diff, numbers, ok}`. |
| `.verify_trim(clip_or_text) -> dict` | 다듬은 클립과 다듬기 전 원음을 각각 받아써 첫·끝 3음절이 같은지: `{head_same, tail_same, ok}`. |
| `.stats` | `{"synth_calls", "synth_chars", "cache_hits", "stt_calls"}` — 이번 실행에서 Azure 를 몇 번 불렀나. |
| `to_spoken(text)` | 자막 → 읽기용 문장(함수만 따로). |
| `tts.have_credentials()` | 환경변수의 키·지역이 쓸 수 있는 꼴인지(값은 보여 주지 않는다). 없으면 캐시에 있는 문장만 된다. |

- **캐시 키 = 목소리 + 속도 + 읽기용 문장(spoken)**. 캐시에 있으면 Azure 를 부르지 않는다. 문장·사전·속도를 바꾸면 그 문장만 다시 합성된다.
  파일: `<키>.wav`(다듬은 클립) · `<키>.raw.wav`(Azure 원음) · `<키>.json`(길이·음량·받아쓰기 결과). 다듬기 기준이 바뀌면 원음에서 다시 다듬는다(재합성 없음).
- **음질 다듬기**: 앞뒤 무음을 잘라 앞 0.04초·뒤 0.12초만 남기고(가장 큰 소리 −50dB 를 넘는 데까지를 말소리로 본다), 말소리 구간 RMS 를
  −20dBFS 로 맞춘다(문장 안 쉼은 빼고 잰다). 피크가 −1dBFS 를 넘으면 2ms 리미터로 그 피크만 누른다.
- **실패 처리**: 네트워크 오류·429·5xx 는 2·5·10초(429 는 그 3배, 서버가 Retry-After 를 주면 그만큼) 간격으로 3번까지 다시 하고,
  그래도 안 되면 `SpeechError`(메시지에 키가 들어가지 않는다). 400·401·403 은 바로 오류.

#### 자막 → 읽기용 문장(spoken)

`say` 가 있으면 **그대로** 읽는다(공백만 정리). 없으면 자막에서 자동으로:

1. 줄바꿈 → 공백
2. 화살표(`→ ⇒ -> =>` 등) → 쉼표, 가운뎃점(`· ㆍ`) → 쉼표
3. 대괄호·꺾쇠·낫표·따옴표 제거 (`[저장]` → `저장`)
4. 발음 사전 `pronounce.json` 의 `words`
5. `숫자+단위` 고유어 읽기 — 사전의 `native_counters`(장·개·건·명·곳·칸·줄·가지·마리·번째)에 있는 단위, 1~99 만:
   `3장→세 장`, `12개→열두 개`, `20장→스무 장`, `1번째→첫 번째`. `제3장`·`3개월`·`2~3장`·`1,203개`·`0.5장` 은 건드리지 않는다.

그 밖의 숫자·기호는 `say` 로 직접 준다(예: `{"text": "3~5쪽", "say": "삼 쪽에서 오 쪽"}`).

#### 발음 사전(`pronounce.json`) — 실제로 합성해 받아쓰기로 확인하고 넣은 것만

| 자막 | 그냥 두면 | 사전 | 비고 |
|---|---|---|---|
| `AutoData` | "오토 데이터" | `오토다타` | 제품 이름 |
| `√` | "루트" | `체크` | |
| `hwpx` | "에이치 더블유 피 엑스" | `한글 파일` | 틀린 읽기는 아니지만 길고 어색해서. `hwpx 파일` 도 `한글 파일` 이 된다(끝 낱말 겹침 제거). |

사전 없이도 바르게 읽는 것(확인함): `QR`(큐알) · `PDF` · `AI` · `OCR` · `DB`(디비) · `3장`(세 장) · `2건`(두 건) · `9행`(구 행) · `12개`(열두 개).
`+` 는 "플러스"로 읽는다(`[추출 + 엑셀 만들기]` → "추출 플러스 엑셀 만들기"). 다르게 읽히려면 `say` 를 준다.
영문 낱말 키는 대소문자를 가리지 않고, 더 긴 영문 낱말의 일부일 때는 바꾸지 않는다.

### `mix.py` — 음성 트랙

- `build_track(events=[(start_s, wav_path | Clip), …], total_s, out_wav) -> Track(path, total_s, warnings, events, peak_db)`
- `narrate(events=[{"t", "text", "say"?}, …], total_s, out_wav, narrator=None) -> Track` — 문장을 합성(캐시)해서 `build_track` 에 넘긴다.
- 결과는 48kHz 16bit mono WAV 한 개, 길이는 정확히 `total_s`, 빈 곳은 무음. 클립 앞뒤 8ms 페이드.
- **겹침**: 클립이 다음 클립 시작을 넘으면 앞 클립을 다음 시작에 맞춰 0.15초 페이드아웃으로 줄이고 `warnings` 에 적는다(오류를 내지 않는다).
  영상 끝을 넘는 클립은 끝에서 0.15초 페이드아웃으로 자르고, 끝 뒤에서 시작하는 클립은 뺀다 — 모두 경고.
  **경고가 하나라도 있으면 내레이션이 문장 중간에 끊긴 것이니 자막 시각을 고쳐야 한다**(`track --strict` 는 이때 종료 코드 1).
- `t` 는 클립을 놓는 시각이다. 말소리는 그보다 0.04초 뒤에 시작한다.

### `mux.py` — 영상에 얹기

`mux(video_path, wav_path, out_mp4, bitrate=4_000_000, fps=30, *, method="auto", silent=None, audio_bitrate=160_000) -> dict`

- 돌려주는 것: `{ok, out, method, duration, expected, video, audio, problems, warnings, steps, seconds, size, info}` —
  트랙이 avc1 + mp4a 인지, 영상·음성·전체 길이가 기대(프레임 수 ÷ fps)와 ±0.05초 안인지, 프레임 수가 중간 파일과 같은지 검사한 결과.
- `method="remux"`(기본): `silent`(이미 만든 무음 H.264 mp4)의 **영상 트랙을 그대로 두고** wav 만 AAC 로 인코딩해(`audio.ps1`) 파이썬으로
  묶는다(`mp4.remux`). 영상을 다시 인코딩하지 않으므로 무음판과 화면이 **비트 단위로 같고**, 5분 영상에 4초쯤 걸린다.
  `silent` 를 주지 않으면 중간 파일을 `transcode.ps1` 로 먼저 무음 H.264 로 만든다. 결과는 moov 가 앞에 있어 웹에서 바로 재생이 시작된다.
- `method="render"`: `mux.ps1`(WinRT MediaComposition)로 중간 파일 + wav 를 한 번에 렌더. 느리고 걸리는 시간이 들쭉날쭉하다(아래 측정값).
- 출력·입력 경로에 한글이 있어도 된다(PowerShell 에는 ASCII 임시 이름을 넘기고 파이썬이 옮긴다).
- 음성 트랙 길이가 영상과 다르면 맞춘다(짧으면 무음을 붙이고, 길면 자른다 — 잘린 부분에 소리가 있으면 `warnings`).
- `transcode_silent(video_path, out_mp4, bitrate, fps)` — 무음판 만들기(영상 도구의 transcode.ps1 과 같은 설정).

**권장 순서**: ① 중간 파일 → 무음판(`transcode.ps1`) 한 번 ② `mux(중간_파일, wav, 음성판, silent=무음판)`.
무음판과 음성판을 **따로 인코딩하지 않는 것**이 중요하다 — 이 PC 는 Windows 가 그때그때 다른 H.264 인코더를 골랐다(아래 '알려진 한계').

### `check.py` — 검증

- `mp4info(path)` — `{duration, tracks: [{handler: "vide"|"soun", codec, duration, samples, wh | audio, fps, …}], top, faststart}`
- `extract_audio(mp4, out_wav, channels=1)` — 음성만 48kHz 16bit WAV 로(WinRT MediaTranscoder, `audio.ps1`).
- `measure_sync(mp4, events, narrator=None, tolerance=0.06)` — 음성을 뽑아 각 클립이 실제로 시작하는 시각을 잰다.
  `error` 는 교차상관(클립 파형이 가장 잘 맞는 위치), `onset_error` 는 에너지 온셋(첫 소리). `{events, max_abs_error, mean_error, ok}`.
- `compare_video(source, silent, narrated, step=15)` — 프레임 수·영상 길이·fps, 원본 대비 PSNR, 두 판끼리 PSNR, 영상 스트림 일치, 프레임 밀림.
- `video_stream_hash(path, pictures_only=False)` — 영상 트랙 표본의 SHA-256.

## 명령줄

```
python -m tools.demo_audio say "문장" [--say "읽기용"]                      wav 경로·길이·spoken
python -m tools.demo_audio spoken "문장"                                    Azure 없이 읽기용 문장만 보기
python -m tools.demo_audio verify "문장" [--say "읽기용"] [--trim]          받아쓰기로 되읽어 비교
python -m tools.demo_audio verify --events events.json [--trim]             자막 전체 확인(확인 필요한 것이 있으면 종료 코드 1)
python -m tools.demo_audio prepare events.json                              녹화 전에 모두 합성해 캐시에 넣기
python -m tools.demo_audio track events.json --total 30 --out a.wav [--strict]
python -m tools.demo_audio mux --video v.mp4 --audio a.wav --out o.mp4 [--silent s.mp4] [--bitrate 4000000] [--fps 30] [--method remux|render]
python -m tools.demo_audio check o.mp4 [--events events.json] [--total 30] [--silent s.mp4]
python -m tools.demo_audio extract o.mp4 --out a.wav
```

- `events.json`: `[{"t": 1.2, "text": "자막", "say": "읽기용(선택)"}, …]`
- 모든 명령에 `--voice` `--rate` `--cache` `--json` 을 붙일 수 있다(명령 이름 뒤에).
- 종료 코드: 0 통과 · 1 확인 필요/검사 실패 · 2 오류.

자체 검증: `python -m tools.demo_audio.selftest speech | sync [--seconds 300] | speed --seconds 30 120 300 | compare | paths`.
상자 구조 보기: `python -m tools.demo_audio.mp4 a.mp4`.

## 주의

- **키 보안**: 키는 환경변수 `AZURE_SPEECH_KEY` / `AZURE_SPEECH_REGION` 에서만 읽는다. 명령줄 인자·파일로 받지 않고, 화면·로그·캐시·예외
  메시지에 남기지 않는다. 지역 이름은 영문·숫자만 받고(주소 조작 방지), 다른 주소로 넘기는 응답은 따라가지 않으며, PowerShell 자식
  프로세스에는 키 환경변수를 넘기지 않는다. Azure 로 가는 것은 읽을 문장(TTS)과 그 합성 음성(`verify` 의 STT)뿐이다.
- **캐시**: `build/demo_video/tts_cache` 를 지우면 전부 다시 합성한다(요금). 5분 내레이션은 1,600자 안팎이다. 동시에 여러 프로세스가 써도 된다.
- **받아쓰기도 틀린다**: 문장 첫 음절이나 드문 낱말을 다르게 듣는다(예: "빈 양식"→"긴 양식", "DB"→"디기"). 같은 문장의 원음도 똑같이
  들었다면 목소리·자르기 탓이 아니다. `verify` 의 `ok` 는 유사도 0.9 이상이고, 그 아래면 `diff` 를 보고 사람이 판단한다.
- **자막을 띄워 두는 시간**은 `nar.duration()` 보다 길게. 짧으면 겹침 경고와 함께 문장이 끊긴다.

## 측정값(이 PC: Ryzen AI 9 HX 370 · Radeon 890M + RTX 4070, 2026-11-10)

시험 영상은 1920×1080 30fps cv2 mp4v(프레임 번호 + 움직이는 막대), 영상 비트레이트 4Mbps, AAC 160kbps.

**얹기에 걸린 시간**(중간 파일 → 음성판 mp4)

| 영상 길이 | remux — 중간 파일에서(무음 변환 + AAC + 묶기) | remux — 무음판이 이미 있을 때 | render(mux.ps1) |
|---|---|---|---|
| 30초 | 6.8초(변환 4.4 + AAC 2.2 + 묶기 0.1) · 바쁠 때 18.0초 | 1.5~2.2초 | 75초 · 바쁠 때 170초 · 가장 빨랐을 때 16.7초 |
| 120초 | 12.2초(변환 10.8 + AAC 1.3 + 묶기 0.04) · 바쁠 때 17.9초 | – | 80초 · 바쁠 때 170초 |
| 300초 | 18.6초(변환 15.0 + AAC 3.4 + 묶기 0.09) · 바쁠 때 57.3초 | 4.3초(AAC 4.0 + 묶기 0.09) | 96초 · 바쁠 때 161초 |

('바쁠 때' = 다른 녹화·인코딩 작업이 같은 PC 에서 돌던 때.) render 는 영상 길이와 거의 상관없이 시작 준비에만 17~170초가 걸렸다
(그 뒤는 영상 1초에 0.07초쯤). 5분 영상이 10분을 넘지는 않았지만 remux 보다 5~40배 느리고 들쭉날쭉해서, 영상을 다시 인코딩하지 않는
remux 를 기본으로 했다. H.264 변환 자체는 5분 영상에 12초(초당 730프레임)이고 나머지는 PowerShell·변환기 준비 시간이다.

**싱크**(음성을 다시 뽑아 교차상관으로 잰 클립 시작 시각 − 의도한 시각)

| 시험 | 클립 | 최대 오차 | 전체 길이 오차 |
|---|---|---|---|
| 30초 remux (1.0·7.5·15.2·24.0초) | 4 | 0.00ms(표본 단위로 일치) | −0.03ms |
| 30초 render | 4 | 0.00ms | +16.0ms(AAC 프레임 올림) |
| 300초 remux (6.37초마다) | 46 | 0.00ms | −0.03ms |

Chromium(브라우저의 `decodeAudioData`·`<video>`, FFmpeg 계열 디코더)으로도 확인: 두 방식 모두 음성 지연 0표본, 탐색·재생 정상(프레임 누락 0).
일부러 +100ms·−80ms 어긋나게 놓은 트랙은 `measure_sync` 가 +100.0·−80.0ms 로 잡아냈다(검사 자체의 확인).

**무음판(transcode.ps1) 대 음성판** — 같은 중간 파일, 같은 4Mbps

| | 프레임 | 영상 길이 | fps | 원본 대비 PSNR(평균/최저) | 무음판과의 차이 |
|---|---|---|---|---|---|
| 무음판 | 900 | 29.99997초 | 30.0 | 56.12 / 41.48 dB | – |
| 음성판 remux | 900 | 29.99997초 | 30.0 | 56.12 / 41.48 dB | 영상 스트림이 비트 단위로 같음 |
| 음성판 render | 900 | 30.00000초 | 30.0 | 56.12 / 41.48 dB | 그림 자료는 같고 채움 자료(NAL 12)만 다름, 화소 차이 0 |

(PSNR 은 10프레임마다 90장. 프레임 밀림 없음 — 30·211·452·673번째 프레임이 원본의 같은 번호와 가장 닮음. 전체 길이는 무음판
29.99997초 · remux 29.99997초 · render 30.01598초.)

**음량·받아쓰기**(시험 문장 8개): 말소리 RMS 는 모두 −20.00dBFS(편차 0.0dB), 쉼을 포함한 전체 RMS 는 −20.5~−21.4dBFS(편차 0.87dB),
피크 최대 −6.1dBFS. 받아쓰기 유사도 평균 0.983·최저 0.941(1.0 이 아닌 3문장은 받아쓰기 쪽 오청 — 원음에서도 같게 들음).
앞뒤 자르기: 8문장 모두 다듬은 클립과 원음의 첫·끝 3음절이 같음.

## 알려진 한계

- **Windows 가 고르는 H.264 인코더가 때에 따라 달랐다.** 같은 중간 파일(30초)·같은 4Mbps 설정인데 처음 몇 번은 6.3MB(평균 1.7Mbps,
  원본 대비 PSNR 52.8dB), 십여 분 뒤부터는 15.0MB(4.0Mbps 를 채움 자료로 채우는 CBR, PSNR 56.1dB)가 나왔다. SPS 가 서로 달라
  다른 인코더다(내장·외장 그래픽 가운데 그때 쓰인 쪽으로 보인다 — 원인은 확인하지 못했다). 같은 때에 만든 것끼리는 화면이 같았다.
  그래서 무음판과 음성판을 **따로 인코딩하면 화면·파일 크기가 달라질 수 있다** → 무음판을 한 번 만들고 `silent=` 로 넘길 것.
  파일 크기는 뒤쪽 인코더에서 내용과 상관없이 비트레이트 × 길이(5분 = 약 156MB)가 된다.
- remux 결과는 이 패키지가 직접 쓴 mp4 다(MF 가 쓴 트랙 상자를 그대로 옮기고 덩어리 표만 새로 씀). Media Foundation·OpenCV(FFmpeg)·Chromium
  에서 재생·탐색·디코딩을 확인했다. 다른 재생기에서 문제가 보이면 `method="render"` 로 만든다.
- remux 는 음성이 영상보다 길어지지 않게 AAC 프레임(1024표본) 경계에서 끊는다 — 음성 트랙이 영상보다 최대 21ms 짧다(마지막은 무음).
  render 는 반대로 전체 길이가 최대 21ms 길어진다.
- 음성은 스테레오 AAC(양쪽 같은 소리)로 들어간다. 배경음·효과음 섞기는 없다.
- `숫자+단위` 자동 변환은 목록에 있는 단위·1~99 뿐이다. 그 밖(쪽·번·시간·분·%·범위·소수)은 Azure 의 기본 읽기에 맡기거나 `say` 로 준다.
  `verify` 의 `numbers` 가 숫자를 실제로 어떻게 읽었는지 보여 준다.
- `measure_sync` 의 온셋 값은 앞 클립과 0.3초 안으로 붙어 있으면 재지 않는다(교차상관 값만 본다).
- 받아쓰기(REST 짧은 오디오)는 60초 이하 클립만 된다. 자막 한 줄 단위로 쓰면 문제없다.
