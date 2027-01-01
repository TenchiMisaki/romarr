"""Token bounds for compilation titles separated by literal plus signs."""

import pytest

from romarr.selection import _within_single_crossover_part


@pytest.mark.parametrize("separator", ["+", " + ", "\t+\u00a0", " + + "])
def test_crossover_parts_preserve_token_bounds_with_optional_spacing(separator):
    title = f"First Game{separator}Second Game"

    assert _within_single_crossover_part(title, 0, 2)
    assert _within_single_crossover_part(title, 2, 4)
    assert not _within_single_crossover_part(title, 1, 3)


def test_whitespace_only_segments_do_not_make_a_second_part():
    assert not _within_single_crossover_part("First Game +  + ", 0, 2)
