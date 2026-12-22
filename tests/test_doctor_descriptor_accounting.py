"""Check ordinary read accounting with a tiny local fixture."""
from romarr import library_doctor as doctor


def test_failed_read_still_counts(tmp_path, monkeypatch):
    path = tmp_path/"sample.cue"
    path.write_bytes(b"test")
    budget = doctor._InventoryBudget(descriptor_bytes=200)
    called = []

    def fail_after_read(base, path, expected, identity, limit):
        called.append(path.name)
        raise OSError("fixture: an error was reported after reading four bytes")

    monkeypatch.setattr(doctor, "_read_inventory_descriptor", fail_after_read)
    report = doctor.scan_library_health(tmp_path, inventory_budget=budget)
    assert called == ["sample.cue"]
    assert report["coverage_complete"] is False
    assert 0 <= budget.descriptor_bytes <= 196


def test_success_charges_actual_bytes(tmp_path):
    (tmp_path/"sample.cue").write_bytes(b"test")
    budget = doctor._InventoryBudget(descriptor_bytes=200)
    report = doctor.scan_library_health(tmp_path, inventory_budget=budget)
    assert report["coverage_complete"] is True
    assert budget.descriptor_bytes == 196


def test_file_and_bounded_parsers_agree(tmp_path):
    fixtures = {
        "cue": ('FILE "first.bin" BINARY\nFILE "second.bin" BINARY\n', ["first.bin", "second.bin"]),
        "gdi": ('2\n1 0 4 2352 "first.bin" 0\n2 10 4 2352 "second.bin" 0\n', ["first.bin", "second.bin"]),
        "m3u": ("# playlist\nfirst.bin\nsecond.bin\n", ["first.bin", "second.bin"]),
    }
    for ext, (text, names) in fixtures.items():
        path = tmp_path / f"sample.{ext}"
        path.write_text(text)
        assert getattr(doctor, f"_parse_{ext}_tracks")(path) == names
        assert getattr(doctor, f"_parse_{ext}_lines")(text.splitlines(), stop_after=1) == names[:1]
