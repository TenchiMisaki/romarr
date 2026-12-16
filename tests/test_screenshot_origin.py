"""Validate the developer screenshot helper without connecting to any host."""
from pathlib import Path
import runpy

import pytest

base_url = runpy.run_path(str(Path(__file__).resolve().parents[1] / "docs/screenshots.py"))["_base_url"]


@pytest.mark.parametrize("url", ["https://romarr.example", "https://romarr.example:7878/",
                                 "http://localhost:7878", "http://127.0.0.1:7878",
                                 "http://[::1]:7878"])
def test_screenshot_helper_accepts_secure_or_loopback_origin(url):
    assert base_url(url) == url.rstrip("/")


@pytest.mark.parametrize("url", ["http://192.0.2.1:7878", "http://romarr.example",
                                 "https://user:password@romarr.example", "https://example/path",
                                 "https://example?query", "https://example#fragment",
                                 "https://example:bad"])
def test_screenshot_helper_refuses_insecure_or_ambiguous_origin(url):
    with pytest.raises(ValueError):
        base_url(url)
