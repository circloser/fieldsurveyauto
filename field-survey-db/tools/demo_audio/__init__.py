# -*- coding: utf-8 -*-
"""시연 영상 내레이션 도구 — 자막 문장을 음성으로 합성해(Azure 신경망 TTS) 한 줄의 음성 트랙으로 만들고 영상에 얹는다.

    from tools.demo_audio import Narrator, build_track, mux

쓰는 법은 README.md 를 본다. 무거운 모듈은 실제로 쓸 때 불러온다.
"""
from __future__ import annotations

__all__ = ["Narrator", "Clip", "SpeechError", "to_spoken", "build_track", "narrate", "Track", "mux", "transcode_silent",
           "mp4info", "extract_audio", "measure_sync", "compare_video"]

_WHERE = {"Narrator": "tts", "Clip": "tts", "SpeechError": "tts", "to_spoken": "tts", "build_track": "mix", "narrate": "mix",
          "Track": "mix", "mux": "mux", "transcode_silent": "mux", "mp4info": "check", "extract_audio": "check",
          "measure_sync": "check", "compare_video": "check"}


def __getattr__(name: str):
    if name in _WHERE:
        import importlib
        return getattr(importlib.import_module(f"{__name__}.{_WHERE[name]}"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
