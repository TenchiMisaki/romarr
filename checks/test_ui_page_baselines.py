"""Capture comparable representative layout views for two ROMarr revisions."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from test_general_and_plugins_browser import plugin_catalogue
from test_ui_browser import origin, page
from ui_layout_fixtures import (
    CAPTURE_VIEWS, mock_clients, mock_queue, mock_status, open_palette, set_compact_french_view,
)


@pytest.mark.parametrize("view", CAPTURE_VIEWS)
def test_capture_page_baseline(page, origin, plugin_catalogue, request, view):
    output = Path(os.environ["ROMARR_UI_CAPTURE_DIR"])
    output.mkdir(parents=True, exist_ok=True)
    slug, ready = CAPTURE_VIEWS[view]
    path = output / f"{view}-{request.node.callspec.params['page']}"
    if slug == "queue":
        mock_queue(page, origin)
    if slug == "clients":
        mock_clients(page, origin)
    if view.endswith("-compact-fr"):
        set_compact_french_view(page)
    if slug == "status":
        mock_status(page, origin)
    page.goto(f"{origin}/#{slug}")
    expect(page.locator(ready).first).to_be_visible()
    page.evaluate("document.fonts.ready")
    page.evaluate("scrollTo(0, 0)")
    if view == "dialog":
        # Capture the shared command palette open over General.
        expect(open_palette(page)).to_be_visible()
    page.screenshot(path=path.with_suffix(".png"), animations="disabled", caret="hide", scale="css")
    page.add_script_tag(path=os.environ["ROMARR_AXE_JS"])
    violations = page.evaluate("""async selector => {
        const result = await axe.run(selector, {
            runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']},
            resultTypes: ['violations']
        });
        return result.violations.map(({id, impact, nodes}) => ({
            id, impact, targets: nodes.map(node => node.target)
        }));
    }""", ".cmd-box" if view == "dialog" else "#page")
    path.with_suffix(".json").write_text(json.dumps(violations, indent=2) + "\n", encoding="utf-8")
