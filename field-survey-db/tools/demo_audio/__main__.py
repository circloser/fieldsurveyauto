# -*- coding: utf-8 -*-
"""명령줄 — 시연 영상 내레이션.

    python -m tools.demo_audio say "문장" [--say "읽기용"]                  합성(캐시) → wav 경로·길이·읽힌 문장
    python -m tools.demo_audio spoken "문장"                                 Azure 없이 읽기용 문장만 보기
    python -m tools.demo_audio verify "문장" [--say "읽기용"] [--trim]       받아쓰기(STT)로 되읽어 비교
    python -m tools.demo_audio verify --events events.json [--trim]          자막 전체를 차례로 확인
    python -m tools.demo_audio prepare events.json                           녹화 전에 자막을 모두 합성해 캐시에 넣기
    python -m tools.demo_audio track events.json --total 30 --out a.wav      자막 시각표 → 음성 트랙(WAV)
    python -m tools.demo_audio mux --video v.mp4 --audio a.wav --out o.mp4 [--silent s.mp4]   영상에 얹기(H.264 + AAC)
    python -m tools.demo_audio check o.mp4 [--events events.json]            트랙·길이·싱크 확인
    python -m tools.demo_audio extract o.mp4 --out a.wav                     음성만 WAV 로

events.json: [{"t": 1.2, "text": "자막", "say": "읽기용(선택)"}, …]
키는 환경변수 AZURE_SPEECH_KEY / AZURE_SPEECH_REGION 에서만 읽는다(명령줄 인자로 받지 않는다).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .common import utf8_console


def _narrator(a):
    from .tts import Narrator
    return Narrator(voice=a.voice, rate=a.rate, cache_dir=a.cache, offline=getattr(a, "offline", False))


def _load_events(path) -> list[dict]:
    ev = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if isinstance(ev, dict):
        ev = ev.get("events", [])
    out = []
    for i, e in enumerate(ev):
        if not isinstance(e, dict) or "t" not in e or not (e.get("text") or e.get("say") or e.get("wav")):
            raise SystemExit(f"events.json 의 {i + 1}번째 항목이 이상합니다 — {{\"t\": 초, \"text\": \"자막\"}} 꼴이어야 합니다: {e!r}")
        out.append(e)
    return out


def _dump(a, obj) -> None:
    if a.json:
        print(json.dumps(obj, ensure_ascii=False, indent=1, default=str))


def cmd_say(a) -> int:
    nar = _narrator(a)
    c = nar.clip(a.text, a.say)
    if a.json:
        _dump(a, {"path": str(c.path), "duration": c.duration, "spoken": c.spoken, "cached": c.cached, "rms_db": c.rms_db,
                  "peak_db": c.peak_db})
    else:
        print(f"wav     {c.path}")
        print(f"길이    {c.duration:.3f}초 (앞 {c.lead:.2f}초 무음 포함)")
        print(f"spoken  {c.spoken}")
        print(f"음량    말소리 RMS {c.rms_db:.1f} dBFS · 피크 {c.peak_db:.1f} dBFS · {'캐시' if c.cached else '새로 합성'}")
    return 0


def cmd_spoken(a) -> int:
    nar = _narrator(a)
    print(nar.spoken(a.text, a.say))
    print(f"(어림 길이 {nar.estimate(a.text, a.say):.1f}초 · 캐시 {'있음' if nar.cached(a.text, a.say) else '없음'})")
    return 0


def cmd_verify(a) -> int:
    nar = _narrator(a)
    if a.events:
        items = [(e.get("text") or e.get("say"), e.get("say")) for e in _load_events(a.events)]
    elif a.text:
        items = [(a.text, a.say)]
    else:
        raise SystemExit("확인할 문장이나 --events events.json 을 주세요.")
    rows, bad, seen = [], 0, set()
    for text, say in items:
        c = nar.clip(text, say)
        if c.key in seen:
            continue
        seen.add(c.key)
        v = nar.verify(c, force=a.force, threshold=a.threshold)
        ok = v["ok"]
        line = f"{'OK  ' if ok else '확인'} {v['similarity']:.3f}  {c.spoken}"
        if a.trim:
            t = nar.verify_trim(c, force=a.force)
            v["trim"] = t
            ok = ok and t["ok"]
            line += "" if t["ok"] else "   [앞뒤가 원음과 다르게 들림]"
        rows.append(v)
        bad += 0 if ok else 1
        if not a.json:
            print(line)
            if v["diff"] or not ok:
                print(f"       들린 것: {v['lexical'] or v['transcript']}")
                for want, got in v["diff"]:
                    print(f"       다른 대목: 기대 '{want}' ↔ 들림 '{got}'")
            if v["numbers"]:
                print("       숫자 읽기: " + ", ".join(f"{n['written']}→{n['read']}" for n in v["numbers"]))
    _dump(a, rows)
    if not a.json:
        print(f"{len(rows)}문장 가운데 확인 필요 {bad}건 · 합성 {nar.stats['synth_calls']}회({nar.stats['synth_chars']}자) · 받아쓰기 {nar.stats['stt_calls']}회")
    return 1 if bad else 0


def cmd_prepare(a) -> int:
    """녹화 전에 자막을 모두 합성해 캐시에 넣는다 — 문장마다 길이를 찍는다."""
    nar = _narrator(a)
    events = _load_events(a.events)
    clips = nar.warm([e for e in events if not e.get("wav")])
    if a.json:
        _dump(a, [{"text": c.text, "spoken": c.spoken, "duration": c.duration, "path": str(c.path), "cached": c.cached} for c in clips])
    else:
        for c in clips:
            print(f"  {c.duration:6.2f}초  {'캐시' if c.cached else '합성'}  {c.spoken}")
        print(f"{len(clips)}문장 · 읽는 시간 합계 {sum(c.duration for c in clips):.1f}초 · 새로 합성 {nar.stats['synth_calls']}회({nar.stats['synth_chars']}자)")
    return 0


def cmd_track(a) -> int:
    from .mix import narrate
    nar = _narrator(a)
    events = _load_events(a.events)
    total = a.total
    if total is None and a.video:
        from .mux import video_facts
        total = video_facts(a.video)["duration"]
    if total is None:
        raise SystemExit("--total <초> 나 --video <영상> 가운데 하나를 주세요(트랙 길이).")
    tr = narrate(events, total, a.out, narrator=nar)
    if a.json:
        _dump(a, {"path": str(tr.path), "total_s": tr.total_s, "warnings": tr.warnings, "events": tr.events, "peak_db": tr.peak_db})
    else:
        for e in tr.events:
            print(f"  {e['t']:8.3f} ~ {e['end']:8.3f}초  {e['label']}" + (f"  (줄임 {e['cut']:.2f}초)" if e["cut"] else ""))
        for w in tr.warnings:
            print("경고:", w)
        print(f"트랙    {tr.path}  {tr.total_s:.3f}초 · 클립 {len(tr.events)}개 · 피크 {tr.peak_db:.1f} dBFS · 경고 {len(tr.warnings)}건"
              f" · 합성 {nar.stats['synth_calls']}회")
    return 1 if (a.strict and tr.warnings) else 0


def cmd_mux(a) -> int:
    from .mux import mux
    r = mux(a.video, a.audio, a.out, bitrate=a.bitrate, fps=a.fps, method=a.method, silent=a.silent, audio_bitrate=a.audio_bitrate)
    if a.json:
        _dump(a, {k: v for k, v in r.items() if k != "info"})
    else:
        v, au = r["video"] or {}, r["audio"] or {}
        print(f"결과    {r['out']}  ({r['size'] / 1e6:.1f}MB, {r['method']}, {r['seconds']:.1f}초 걸림 {r['steps']})")
        print(f"영상    {v.get('codec')} {v.get('wh')} {v.get('samples')}프레임 {v.get('duration', 0):.3f}초")
        print(f"음성    {au.get('codec')} {au.get('audio')} {au.get('duration', 0):.3f}초")
        print(f"길이    {r['duration']:.3f}초 (기대 {r['expected']:.3f}초)")
        for w in r["warnings"]:
            print("경고:", w)
        for p in r["problems"]:
            print("문제:", p)
    return 0 if r["ok"] else 1


def cmd_check(a) -> int:
    from .check import measure_sync, mp4info, video_stream_hash
    from . import mp4
    info = mp4info(a.mp4)
    v, au = mp4.track(info, "vide"), mp4.track(info, "soun")
    problems = []
    if not v or v.get("codec") != "avc1":
        problems.append("영상 트랙이 H.264(avc1)가 아닙니다.")
    if not au or au.get("codec") != "mp4a":
        problems.append("음성 트랙(AAC mp4a)이 없습니다.")
    if v and au and abs(v["duration"] - au["duration"]) > 0.05:
        problems.append(f"영상·음성 길이가 다릅니다({v['duration']:.3f} / {au['duration']:.3f}초).")
    if a.total is not None and abs(info["duration"] - a.total) > 0.05:
        problems.append(f"전체 길이가 기대와 다릅니다({info['duration']:.3f} / {a.total:.3f}초).")
    out = {"info": info, "problems": problems}
    if not a.json:
        print(f"{Path(a.mp4).name}  {info['size'] / 1e6:.1f}MB  길이 {info['duration']:.3f}초  상자 {info['top']}")
        for t in info["tracks"]:
            print("   ", {k: t[k] for k in ("handler", "codec", "duration", "samples", "wh", "audio", "fps", "edits") if k in t})
    if a.silent:
        sv = mp4.track(mp4info(a.silent), "vide")
        same = video_stream_hash(a.silent) == video_stream_hash(a.mp4)
        out["silent"] = {"video_s": sv["duration"], "samples": sv["samples"], "identical_stream": same}
        if not a.json:
            print(f"무음판  {sv['samples']}프레임 {sv['duration']:.3f}초 · 영상 스트림 {'비트 단위로 같음' if same else '다름'}")
        if v and (sv["samples"] != v["samples"] or abs(sv["duration"] - v["duration"]) > 0.05):
            problems.append("무음판과 프레임 수·길이가 다릅니다.")
    if a.events:
        s = measure_sync(a.mp4, _load_events(a.events), narrator=_narrator(a), tolerance=a.tolerance)
        out["sync"] = s
        if not a.json:
            for e in s["events"]:
                if e["error"] is None:
                    print(f"  t={e['t']:8.3f}초  소리를 찾지 못함  {e['name']}")
                else:
                    on = f"{e['onset_error'] * 1000:+.1f}ms" if e["onset_error"] is not None else "-"
                    print(f"  t={e['t']:8.3f}초  실제 {e['measured']:8.3f}초  오차 {e['error'] * 1000:+6.1f}ms  (온셋 {on}, 상관 {e['corr']:.2f})  {e['name']}")
            if s["max_abs_error"] is not None:
                print(f"싱크    최대 오차 {s['max_abs_error'] * 1000:.1f}ms · 평균 {s['mean_error'] * 1000:+.1f}ms · 허용 ±{a.tolerance * 1000:.0f}ms")
        if not s["ok"]:
            problems.append("싱크 오차가 허용 범위를 넘거나 소리를 찾지 못한 클립이 있습니다.")
    _dump(a, out)
    if not a.json:
        for p in problems:
            print("문제:", p)
        print("통과" if not problems else "실패")
    return 0 if not problems else 1


def cmd_extract(a) -> int:
    from .check import extract_audio
    r = extract_audio(a.mp4, a.out, channels=a.channels)
    _dump(a, r)
    if not a.json:
        print(f"음성    {r['path']}  {r['duration']:.3f}초")
    return 0


def main(argv=None) -> int:
    utf8_console()
    ap = argparse.ArgumentParser(prog="python -m tools.demo_audio", description="시연 영상 내레이션(합성·트랙·얹기·확인)")
    common = argparse.ArgumentParser(add_help=False)          # 모든 명령에 붙는 선택 사항(명령 이름 뒤에 쓴다)
    common.add_argument("--voice", default="ko-KR-YuJinNeural", help="목소리(기본 ko-KR-YuJinNeural)")
    common.add_argument("--rate", default=None, help="속도(예: +8%% · -5%% · 1.08). 기본은 목소리의 기본 속도")
    common.add_argument("--cache", default=None, help="캐시 폴더(기본 build/demo_video/tts_cache)")
    common.add_argument("--json", action="store_true", help="결과를 JSON 으로 찍는다")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("say", parents=[common], help="문장을 합성한다(캐시)")
    p.add_argument("text")
    p.add_argument("--say", default=None, help="읽기용 문장(주면 그대로 읽는다)")
    p.set_defaults(fn=cmd_say)

    p = sub.add_parser("spoken", parents=[common], help="Azure 없이 읽기용 문장만 본다")
    p.add_argument("text")
    p.add_argument("--say", default=None)
    p.set_defaults(fn=cmd_spoken)

    p = sub.add_parser("verify", parents=[common], help="받아쓰기(STT)로 되읽어 비교한다")
    p.add_argument("text", nargs="?")
    p.add_argument("--say", default=None)
    p.add_argument("--events", default=None, help="events.json 의 자막을 모두 확인")
    p.add_argument("--trim", action="store_true", help="앞뒤 무음을 자르며 음절을 잃지 않았는지도 확인(원음과 비교)")
    p.add_argument("--force", action="store_true", help="적어 둔 받아쓰기 결과를 쓰지 않고 다시 받아쓴다")
    p.add_argument("--threshold", type=float, default=0.9)
    p.set_defaults(fn=cmd_verify)

    p = sub.add_parser("prepare", parents=[common], help="녹화 전에 자막을 모두 합성해 캐시에 넣는다")
    p.add_argument("events")
    p.set_defaults(fn=cmd_prepare)

    p = sub.add_parser("track", parents=[common], help="자막 시각표 → 음성 트랙(WAV)")
    p.add_argument("events")
    p.add_argument("--total", type=float, default=None, help="트랙 길이(초) = 영상 길이")
    p.add_argument("--video", default=None, help="--total 대신: 이 영상의 길이를 쓴다")
    p.add_argument("--out", required=True)
    p.add_argument("--strict", action="store_true", help="경고(겹침·끝 넘김)가 있으면 종료 코드 1")
    p.set_defaults(fn=cmd_track)

    p = sub.add_parser("mux", parents=[common], help="영상에 음성 트랙을 얹는다(H.264 + AAC)")
    p.add_argument("--video", default=None, help="중간 파일(cv2 mp4v 등)")
    p.add_argument("--audio", required=True, help="음성 트랙 WAV")
    p.add_argument("--out", required=True)
    p.add_argument("--bitrate", type=int, default=4_000_000)
    p.add_argument("--audio-bitrate", type=int, default=160_000)
    p.add_argument("--fps", type=int, default=30)
    p.add_argument("--method", default="auto", choices=["auto", "render", "remux"])
    p.add_argument("--silent", default=None, help="이미 만든 무음 H.264 mp4 — 그 영상 트랙을 그대로 쓴다(remux)")
    p.set_defaults(fn=cmd_mux)

    p = sub.add_parser("check", parents=[common], help="만든 mp4 의 트랙·길이·싱크를 확인한다")
    p.add_argument("mp4")
    p.add_argument("--events", default=None, help="주면 각 클립의 실제 시작 시각을 잰다")
    p.add_argument("--total", type=float, default=None, help="기대하는 전체 길이(초)")
    p.add_argument("--silent", default=None, help="무음판 — 프레임 수·길이·영상 스트림이 같은지 본다")
    p.add_argument("--tolerance", type=float, default=0.06)
    p.add_argument("--offline", action="store_true", help="캐시에 없는 문장을 새로 합성하지 않는다")
    p.set_defaults(fn=cmd_check)

    p = sub.add_parser("extract", parents=[common], help="mp4 의 음성만 WAV 로 뽑는다")
    p.add_argument("mp4")
    p.add_argument("--out", required=True)
    p.add_argument("--channels", type=int, default=1)
    p.set_defaults(fn=cmd_extract)

    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except (FileNotFoundError, ValueError) as e:
        print(f"오류: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001
        from .mp4 import Mp4Error
        from .mux import MuxError
        from .tts import SpeechError
        if isinstance(e, (SpeechError, MuxError, Mp4Error, RuntimeError)):
            print(f"오류: {e}", file=sys.stderr)
            return 2
        raise


if __name__ == "__main__":
    sys.exit(main())
