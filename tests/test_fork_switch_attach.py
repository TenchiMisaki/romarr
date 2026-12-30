"""Exercise upstream symlink protections on every capable fork runner."""
from __future__ import annotations

import pytest
import test_switch_attach as shared_tests


@pytest.mark.usefixtures("symlink_capability")
def test_a_linked_game_folder_is_never_followed(tmp_path):
    shared_tests.test_a_linked_game_folder_is_never_followed(tmp_path)


@pytest.mark.usefixtures("symlink_capability")
def test_a_linked_update_folder_is_refused(tmp_path):
    shared_tests.test_a_linked_update_folder_is_refused(tmp_path)


@pytest.mark.usefixtures("symlink_capability")
def test_folder_swapped_for_a_link_before_publication_is_refused(tmp_path, monkeypatch):
    shared_tests.test_folder_swapped_for_a_link_before_publication_is_refused(tmp_path, monkeypatch)
