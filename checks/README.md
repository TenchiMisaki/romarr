# UI changes

Keep shared styling and component changes in a separate pull request from page-specific behavior. For table and row-action changes, use Queue and Download Clients as representative pages. Keep test data populated and include long labels.

Production uses existing upstream browser tests. Do not introduce private
fixture tests or capture scripts here; use an authorized isolated test fork
for experimental interaction, screenshot or accessibility testing.

## Native preview for major UI changes

Use a disposable ROMarr preview with English data. Record the source commit, device, and result in the PR.

| Surface | Check |
| --- | --- |
| iPhone Safari | Open a populated table and scroll it sideways. Open a long editor, show the on-screen keyboard, and reach the bottom actions with the keyboard open and dismissed. |
| Windows WebView2 | Resize the ROMarr desktop window. Tab through a populated page, open an editor, cancel a confirmation, and check that focus stays visible and window resizing leaves the main actions reachable. |
