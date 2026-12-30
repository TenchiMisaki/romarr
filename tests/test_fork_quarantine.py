"""Additional fork regression coverage kept separate from shared upstream tests."""
from __future__ import annotations

from test_quarantine import _fixture

from romarr.quarantine import manifests, quarantine


def test_quarantine_rehashes_both_files_moves_atomically_and_persists(
        tmp_path):
    library, platform, keeper, duplicate, rows, sha = _fixture(tmp_path)
    result = quarantine(library, platform, [{"file": rows[0]["file"]}], rows)
    assert result["ok"]
    assert keeper.exists()
    assert not duplicate.exists()
    entry = result["entries"][0]
    assert entry["original"] == "copies/Game backup.zip"
    quarantined = library / ".romarr-quarantine" / entry["object"]
    assert quarantined.read_bytes() == keeper.read_bytes()
    recorded = manifests(library)
    assert len(recorded) == 1
    assert recorded[0]["entries"][0]["sha1"] == sha
    assert recorded[0]["entries"][0]["status"] == "quarantined"
