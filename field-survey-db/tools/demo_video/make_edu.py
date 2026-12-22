# -*- coding: utf-8 -*-
"""교육 영상(도입 · 파트 1~4) + 통합편 만들기 — make_final 로 편마다 합성(자막 영상·내레이션 영상)하고 자막을 SRT 로 따로 남긴다.

    .venv/Scripts/python.exe tools/demo_video/make_edu.py [--only 1,3] [--out-dir ../교육영상]
take 는 미리 녹화돼 있어야 한다(make_demo.py --scenes ... --preview 또는 --record).
"""
import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
FINAL = ROOT / "build" / "demo_video" / "out"

EPISODES = [
    ("0", "0 도입 - 오토다타 소개", ["e0_intro"]),
    ("1", "1 파트1 - 쌓인 조사표를 한꺼번에 엑셀로", ["p1_card", "t1_flow1", "t2_flow2"]),
    ("2", "2 파트2 - 조사표를 디지털 입력 양식으로", ["p2_card", "t3_flow3"]),
    ("3", "3 파트3 - 디지털 입력 조사 프로젝트 운영", ["p3_card", "e5_project", "e2_field", "e6_review"]),
    ("4", "4 파트4 - 기관 서버 세우기", ["e7_server"]),
    ("all", "통합편", ["e0_intro", "p1_card", "t1_flow1", "t2_flow2", "p2_card", "t3_flow3",
                       "p3_card", "e5_project", "e2_field", "e6_review", "e7_server", "e9_outro"]),
]


def ts(s: float) -> str:
    ms = int(round(max(0.0, s) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    sec, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{sec:02d},{ms:03d}"


def srt(events: list[dict]) -> str:
    out = []
    for i, e in enumerate(events, 1):
        a = float(e.get("caption_t", e["t"]))
        b = float(e.get("end", a + 3))
        out.append(f"{i}\n{ts(a)} --> {ts(max(b - 0.05, a + 0.5))}\n{e['text'].strip()}\n")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--out-dir", default=str(ROOT.parent / "교육영상"))
    ap.add_argument("--max-mb", type=float, default=0)
    a = ap.parse_args()
    only = {x.strip() for x in a.only.split(",") if x.strip()}
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    summary = []
    for key, title, takes in EPISODES:
        if only and key not in only:
            continue
        name = f"오토다타 교육영상 {title}"
        cmd = [PY, str(ROOT / "tools" / "demo_video" / "make_final.py"), "--takes", ",".join(takes), "--name", name,
               "--out-dir", str(out), "--quality", "80", "--max-mb", str(a.max_mb)]
        print(f"== {title}: {' + '.join(takes)}", flush=True)
        r = subprocess.run(cmd, cwd=ROOT)
        if r.returncode != 0:                          # 실패하면 이전 보고·자막을 덮어쓰지 않는다(열려 있는 영상 파일 등)
            print(f"!! {title}: 만들기 실패(종료 코드 {r.returncode}) — 자막·보고는 그대로 둡니다", flush=True)
            summary.append({"편": title, "ok": False})
            continue
        rep = json.loads((FINAL / "final_report.json").read_text(encoding="utf-8"))
        (out / f"{name}.srt").write_text(srt(rep.get("events", [])), encoding="utf-8-sig")
        (out / "_보고").mkdir(exist_ok=True)
        shutil.copyfile(FINAL / "final_report.json", out / "_보고" / f"{key}.json")
        summary.append({"편": title, "ok": r.returncode == 0, "길이(초)": rep["video"]["duration"], "자막": rep.get("captions"),
                        "싱크": rep.get("sync"), "음성 여유 부족": len(rep.get("narration", {}).get("tight", [])),
                        "음성 경고": len(rep.get("narration", {}).get("warnings", []))})
        print(json.dumps(summary[-1], ensure_ascii=False), flush=True)
    (out / "_보고").mkdir(exist_ok=True)
    (out / "_보고" / f"요약_{'_'.join(sorted(only)) or '전체'}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if all(s["ok"] for s in summary) else 1


if __name__ == "__main__":
    sys.exit(main())
