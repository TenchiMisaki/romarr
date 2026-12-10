# UI changes

Keep shared styling and component changes in a separate pull request from page-specific behavior. For table and row-action changes, use Queue and Download Clients as representative pages. Keep test data populated and include long labels.

The browser job checks the sidebar boundary at 700 and 701 CSS pixels, and 125% content scaling with English fixtures. At phone and desktop widths it also checks text wrapping, button size and spacing, shared toolbar alignment, and Save control stability during a pending request and a failure. Browser chrome zoom and physical device checks complement these fixture tests when a change affects input, scrolling, or the desktop shell.

For a layout change outside the existing captures, add a representative fixture and an entry in `CAPTURE_VIEWS` in `ui_layout_fixtures.py`. The browser job captures the base and candidate on the same runner. Review the job summary and the paired images in the `ui-comparison` artifact.
