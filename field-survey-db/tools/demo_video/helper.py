# -*- coding: utf-8 -*-
"""시연 녹화용 도우미(작업 화면 서버) — 녹화 프로세스와 따로 띄운다.

    python -m tools.demo_video.helper --home <작업 폴더> --port <포트> [--seed-template] [--parent <PID>]

tools/manual_shots.py 의 start_helper() 와 같은 방식이다: app.config 의 경로를 작업 폴더로 바꾸고 app.main 의 저장소
객체를 그 폴더의 것으로 갈아 끼운 뒤 uvicorn 을 돌린다. 여기서는 한 걸음 더 나아가 app.config 를 불러올 때부터
작업 폴더를 설치 폴더로 알게 해서, 실제 ai_config.txt · ai_settings.enc · forms_config.txt · data/ 를 읽지도 쓰지도 않는다.

  · 작업 폴더는 build/demo_video 아래여야 한다(다른 곳이면 시작하지 않는다).
  · 양식 서버는 로컬(http://127.0.0.1:8787)로 고정 — 로컬 주소가 아니면 시작하지 않는다.
  · AI 키 환경변수는 지우고 시작한다(외부 AI 로 아무것도 보내지 않는다).
  · 백업 폴더 기본값도 작업 폴더 옆으로 돌린다(실제 '문서\\AutoData 백업'에 쓰지 않게).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.demo_video.common import (BUILD, EXAMPLES, FORMS_ORIGIN, SEED_TEMPLATE_NAME, proc_start,  # noqa: E402
                                     require_local, utf8_console)

_AI_ENV = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "FIELD_SURVEY_PROXY_URL", "FIELD_SURVEY_APP_TOKEN",
           "FIELD_SURVEY_AI_PROVIDER", "FIELD_SURVEY_VISION_MODEL", "FIELD_SURVEY_LLM_MODEL",
           "AUTODATA_FORMS_PUBLISH_KEY")


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _load_config(home: Path):
    """app.config 를 '설치 폴더 = home' 으로 불러온다 — 모듈이 제 위치(__file__)에서 BASE_DIR 을 정하므로,
    실행 전에 __file__ 만 home 아래로 바꿔 준다(파일은 고치지 않는다). 화면 파일(static)은 원래 자리에서 읽는다."""
    import app  # noqa: F401  (빈 패키지)
    spec = importlib.util.spec_from_file_location("app.config", ROOT / "app" / "config.py")
    mod = importlib.util.module_from_spec(spec)
    mod.__file__ = str(home / "app" / "config.py")
    sys.modules["app.config"] = mod
    spec.loader.exec_module(mod)
    app.config = mod
    mod.BUNDLE_DIR = ROOT
    mod.STATIC_DIR = ROOT / "static"
    return mod


def build_app(home: Path, seed_template: bool = False):
    """작업 폴더(home)만 쓰는 도우미 앱을 만든다."""
    if not _inside(home, BUILD):
        raise SystemExit(f"작업 폴더는 {BUILD} 아래여야 합니다: {home}")
    os.environ["AUTODATA_FORMS_ORIGIN"] = require_local(FORMS_ORIGIN, "양식 서버")
    for k in _AI_ENV:
        os.environ.pop(k, None)
    data = home / "data"
    for name in ("uploads", "output", "pdf_cache", "report_cache", "template_pdfs"):
        (data / name).mkdir(parents=True, exist_ok=True)
    config = _load_config(home)
    for attr in ("BASE_DIR", "DATA_DIR", "UPLOAD_DIR", "OUTPUT_DIR", "PDF_CACHE_DIR", "REPORT_CACHE_DIR",
                 "TEMPLATE_PDF_DIR", "SETTINGS_PATH", "SCE_CONFIG_PATH"):
        if not _inside(Path(getattr(config, attr)), home):
            raise SystemExit(f"설정 경로 {attr} 가 작업 폴더 밖입니다: {getattr(config, attr)}")
    from core import web_storage
    backup = home.parent / "backup"
    web_storage.default_backup_dir = lambda: backup          # '지금 백업'을 눌러도 작업 폴더 옆에
    import app.main as app_main
    from core import forms
    for store in (app_main._TEMPLATES, app_main._FORMS, app_main._STORE, app_main._ACCUM):
        if not _inside(Path(store.path), home):
            raise SystemExit(f"저장소가 작업 폴더 밖을 가리킵니다: {store.path}")
    origin = forms.settings(config.BASE_DIR)["origin"]
    require_local(origin, "도우미가 쓰는 양식 서버")
    if seed_template and not app_main._TEMPLATES.get(SEED_TEMPLATE_NAME):
        boxes = json.loads((EXAMPLES / "template_boxes.json").read_text(encoding="utf-8"))
        app_main._TEMPLATES.save(SEED_TEMPLATE_NAME, boxes)
        shutil.copyfile(EXAMPLES / "야생조류_현장조사표_빈양식.pdf", app_main._tpl_pdf_path(SEED_TEMPLATE_NAME))
    return app_main.app


def _watch_parent(pid: int) -> None:
    """녹화 프로세스가 죽으면 같이 끝낸다(남는 서버가 없게)."""
    start = proc_start(pid)
    if start is None:
        os._exit(0)

    def loop():
        while True:
            time.sleep(1.0)
            if proc_start(pid) != start:
                os._exit(0)
    threading.Thread(target=loop, daemon=True).start()


def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description="시연 녹화용 도우미")
    ap.add_argument("--home", required=True, help="작업 폴더(build/demo_video 아래) — 이 안의 data/ 만 쓴다")
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--seed-template", action="store_true", help="예제 템플릿(야생조류 현장 조사표)을 미리 넣는다")
    ap.add_argument("--parent", type=int, default=0, help="이 PID 가 사라지면 함께 끝난다")
    a = ap.parse_args()
    home = Path(a.home).resolve()
    home.mkdir(parents=True, exist_ok=True)
    if a.parent:
        _watch_parent(a.parent)
    app = build_app(home, a.seed_template)
    import uvicorn
    print(f"demo helper: http://127.0.0.1:{a.port} home={home}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
