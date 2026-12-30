"""Additional fork regression coverage kept separate from shared upstream tests."""
from __future__ import annotations

import os

from test_soundtracks_library import put

from romarr import soundtracks as st


def test_names_are_made_safe_for_romm(tmp_path):
    if os.name == "nt":
        # Windows cannot create these source names, so exercise the sanitizer directly.
        name = st.header_safe(st.safe_name("Sub:Dir - Café?.mp3"))
    else:
        put(str(tmp_path / "lib" / "A" / "Sub:Dir" / "Café?.mp3"))
        name = st.collect_album(st.resolve_album(str(tmp_path / "lib"), "A"))[0][0]
    assert "/" not in name and ":" not in name and "?" not in name
