"""Additional fork regression coverage kept separate from shared upstream tests."""
from __future__ import annotations

from romarr.app import QueueItem
from romarr.store import Store


def test_interrupted_queue_write_preserves_last_committed_state(tmp_path, monkeypatch):
    """Keep the last saved state readable and persist queued changes on retry."""
    path = tmp_path / "state.json"
    store = Store(path)
    store.update_settings({"preferred_regions": ["USA", "EUR"]})
    store.enqueue(QueueItem("Contra", "nes", "Contra (USA)", 3, "grabbed"))
    before = path.read_bytes()

    def fail_replacement(source, destination):
        """Interrupt the atomic write before it replaces persisted state."""
        assert destination == path
        raise OSError("simulated interruption before replacing persisted state")

    with monkeypatch.context() as patch:
        patch.setattr("romarr.store.os.replace", fail_replacement)
        store.enqueue(QueueItem("Metroid", "nes", "Metroid (USA)", 4, "grabbed"))

    assert path.read_bytes() == before
    assert list(tmp_path.glob(".romarr-*.tmp")) == []
    reopened = Store(path)
    assert reopened.settings["preferred_regions"] == ["USA", "EUR"]
    assert [item.release for item in reopened.queue] == ["Contra (USA)"]

    store.save(raise_on_error=True)
    reopened = Store(path)
    assert reopened.settings["preferred_regions"] == ["USA", "EUR"]
    assert [item.release for item in reopened.queue] == ["Contra (USA)", "Metroid (USA)"]
