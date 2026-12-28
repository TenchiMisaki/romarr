"""Focused CPU benchmark for version comparison; no timing gate."""
from romarr.version import compare_key


def test_version_ordering_benchmark(benchmark):
    versions = [f"1.{minor}.{patch}{suffix}" for minor in range(20)
                for patch in range(10) for suffix in ("", "-rc.1", ".post1")]
    result = benchmark(sorted, versions, key=compare_key)
    assert len(result) == len(versions)
    assert result[0] == "1.0.0-rc.1"
    assert result[-1] == "1.19.9.post1"
