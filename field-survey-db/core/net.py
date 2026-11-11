"""http/https 전용 URL 열기 — urllib.request.urlopen 은 file:// 같은 다른 방식도 열 수 있어, 주소가 바뀌면
이 PC 의 파일을 읽게 될 수 있다. 여기서는 http·https 처리기만 가진 opener 를 쓰고, 열기 전에 방식을 한 번 더 확인한다."""
from __future__ import annotations

import urllib.parse
import urllib.request

_OPENER = urllib.request.OpenerDirector()
for _h in (urllib.request.HTTPHandler(), urllib.request.HTTPSHandler(), urllib.request.HTTPDefaultErrorHandler(),
           urllib.request.HTTPRedirectHandler(), urllib.request.HTTPErrorProcessor()):
    _OPENER.add_handler(_h)


def http_open(req, timeout: float = 30.0):
    """urllib.request.urlopen 과 같게 쓰되 http·https 주소만 연다(다른 방식이면 ValueError)."""
    url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    if urllib.parse.urlsplit(url).scheme.lower() not in ("http", "https"):
        raise ValueError(f"http·https 주소만 열 수 있습니다: {url[:60]}")
    return _OPENER.open(req, timeout=timeout)
