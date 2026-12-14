"""Generated sequences for persisted updater state and queue operations."""

from pathlib import Path
from tempfile import TemporaryDirectory

from hypothesis import given, settings, strategies as st

from romarr.app import ROMarr
from romarr.store import QueueItem, Store


@settings(max_examples=35, deadline=None)
@given(st.lists(st.sampled_from(["stable", "rc", "beta", "alpha", "nightly"]), min_size=1, max_size=12))
def test_update_channel_changes_invalidate_the_persisted_check(channels):
    with TemporaryDirectory() as directory:
        path = Path(directory) / "state.json"
        service = ROMarr({"ROMARR_DATA": str(path)})
        previous = "stable"
        for channel in channels:
            service._record_update_check("current", "checked", checked_channel=previous)
            service.store.update_settings({"update_channel": channel})
            saved = Store(path).settings
            assert saved["update_channel"] == channel
            assert saved.get("_update_checked_channel") == (previous if previous == channel else None)
            previous = channel


@settings(max_examples=35, deadline=None)
@given(st.lists(st.tuples(st.sampled_from(["add", "remove", "restart"]), st.integers(0, 50)), max_size=20))
def test_queue_history_survives_restarts(operations):
    with TemporaryDirectory() as directory:
        path = Path(directory) / "state.json"
        store = Store(path)
        expected = []
        for operation, index in operations:
            if operation == "add":
                title = f"Game {index}"
                store.enqueue(QueueItem(title, "nes", title, index, "grabbed"))
                expected.append((title, index))
            elif operation == "remove" and expected:
                position = index % len(expected)
                expected.pop(position)
                store.set_queue(row for offset, row in enumerate(store.queue) if offset != position)
            elif operation == "restart":
                store = Store(path)
            assert [(row.game, row.seeders) for row in Store(path).queue] == expected
