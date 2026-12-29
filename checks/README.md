# UI changes

Keep shared styling and component changes in a separate pull request from page-specific behavior. For table and row-action changes, use Queue and Download Clients as representative pages. Keep test data populated and include long labels.

The browser job checks the sidebar boundary at 700 and 701 CSS pixels, and 125% content scaling with English fixtures. At phone and desktop widths it also checks text wrapping, button size and spacing, shared toolbar alignment, and Save control stability during a pending request and a failure. Browser chrome zoom and physical device checks complement these fixture tests when a change affects input, scrolling, or the desktop shell.

For a layout change outside the existing captures, add a representative fixture and an entry in `CAPTURE_VIEWS` in `ui_layout_fixtures.py`. The browser job captures the base and candidate on the same runner. Review the job summary and the paired images in the `ui-comparison` artifact.

The full sidebar navigation check starts with Repairs enabled; the upstream Repairs browser test covers switching that setting on. The cross-page checks sweep sidebar routes at 320 CSS pixels, increase line, word, letter and paragraph spacing on representative layouts, and exercise touch where supported. Short-screen checks cover the sidebar drawer, command palette and a scrollable editor. Direct game links also exercise browser Back and Forward between a detail route and settings.

Theme checks cover the dark, light and sepia settings and keyboard focus. The advisory comparison captures those themes on a form, a populated table, the plugin catalogue and the command palette. Inspect new axe findings alongside the screenshots.

The populated workflow checks use a 32-row Queue, a 25-card Plugins catalogue, and a shared editor with a deep folder path. They verify which row or plugin receives a keyboard action, that cancelling Delete sends no write, and that Save keeps the full edited path.

## Native preview for major UI changes

Use a disposable ROMarr preview with English data. Record the source commit, device, and result in the PR.

| Surface | Check |
| --- | --- |
| iPhone Safari | Open a populated table and scroll it sideways. Open a long editor, show the on-screen keyboard, and reach the bottom actions with the keyboard open and dismissed. |
| Windows WebView2 | Resize the ROMarr desktop window. Tab through a populated page, open an editor, cancel a confirmation, and check that focus stays visible and window resizing leaves the main actions reachable. |
