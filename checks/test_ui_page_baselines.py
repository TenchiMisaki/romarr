"""Capture comparable General and Plugins views for two ROMarr revisions."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from test_general_and_plugins_browser import plugin_catalogue
from test_ui_browser import origin, page


@pytest.mark.parametrize(("slug", "ready"), [("general", "#s-save"), ("hub", ".pcard")])
def test_capture_page_baseline(page, origin, plugin_catalogue, request, slug, ready):
    output = Path(os.environ["ROMARR_UI_CAPTURE_DIR"])
    output.mkdir(parents=True, exist_ok=True)
    path = output / f"{slug}-{request.node.callspec.params['page']}"
    page.goto(f"{origin}/#{slug}")
    expect(page.locator(ready).first).to_be_visible()
    page.evaluate("document.fonts.ready")
    page.evaluate("scrollTo(0, 0)")
    page.screenshot(path=path.with_suffix(".png"), animations="disabled", caret="hide", scale="css")
    page.add_script_tag(path=os.environ["ROMARR_AXE_JS"])
    violations = page.evaluate("""async () => {
        const result = await axe.run('#page', {
            runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']},
            resultTypes: ['violations']
        });
        return result.violations.map(({id, impact, nodes}) => ({
            id, impact, targets: nodes.map(node => node.target)
        }));
    }""")
    path.with_suffix(".json").write_text(json.dumps(violations, indent=2) + "\n", encoding="utf-8")
