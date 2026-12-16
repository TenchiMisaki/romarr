"""Issue #35: on Alpine, `pip install playwright` can never work.

The error used to say "pip install playwright", which is exactly the command
that fails there. Name the cause and the way out instead.
"""

import builtins

import pytest

from romarr import browser


def _no_playwright(monkeypatch):
    real = builtins.__import__

    def fake(name, *a, **k):
        if name.startswith("playwright"):
            raise ImportError("no playwright")
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)


def test_musl_installs_are_told_to_use_the_browser_edition(monkeypatch):
    _no_playwright(monkeypatch)
    monkeypatch.setattr(browser, "_is_musl", lambda: True)
    with pytest.raises(browser.Unavailable) as err:
        browser._playwright()
    text = str(err.value)
    assert "musl" in text and "romarr:browser" in text
    assert "pip install playwright" in text   # named as the thing that fails


def test_glibc_installs_keep_the_ordinary_instruction(monkeypatch):
    _no_playwright(monkeypatch)
    monkeypatch.setattr(browser, "_is_musl", lambda: False)
    with pytest.raises(browser.Unavailable) as err:
        browser._playwright()
    assert "musl" not in str(err.value)


def test_remote_browser_refuses_unsafe_windows_mapped_download(tmp_path):
    class Download:
        suggested_filename = "download.bin"
        def save_as(self, _):
            raise RuntimeError("remote only")
        def path(self):
            return r"D:\Downloads\..\download.bin"
    with pytest.raises(browser.Unavailable, match="unsafe mapped"):
        browser._keep(Download(), tmp_path, r"D:\Downloads",
                      [{"remote": r"D:\Downloads", "local": str(tmp_path)}])
    assert not (tmp_path / "download.bin").exists()

def test_remote_browser_accepts_normal_windows_mapped_download(tmp_path):
    mapped = tmp_path / "mapped"
    (mapped / "Complete").mkdir(parents=True)
    (mapped / "Complete" / "download.bin").write_bytes(b"fixture data")
    output = tmp_path / "output"
    output.mkdir()

    class Download:
        suggested_filename = "download.bin"
        def save_as(self, _):
            raise RuntimeError("remote only")
        def path(self):
            return r"D:\Downloads\Complete\download.bin"

    saved = browser._keep(Download(), output, r"D:\Downloads",
                          [{"remote": r"D:\Downloads", "local": str(mapped)}])
    assert saved == output / "download.bin"
    assert saved.read_bytes() == b"fixture data"
    assert (mapped / "Complete" / "download.bin").read_bytes() == b"fixture data"
