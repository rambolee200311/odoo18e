# Dashboard Builder

## 7.2.0 - 2026-11-09 (Odoo 18, 19 and 20)

- Charts follow their widget in both directions. Bar, column, line, area, scatter and funnel charts lay themselves out in the widget's real size whenever it is resized, instead of letterboxing a fixed drawing.
- Clear filters: one button in the filter bar resets the date range, every field filter and every cross-filter. It appears only while something narrows the board. Board defaults apply once, when a board is first opened, and are no longer re-imposed on later reloads.
- Returning from records through the breadcrumb restores the same board, date range, filters, cross-filters and drill levels. Previously the board reopened on the first dashboard with every filter cleared.
- Present and Download sit next to Refresh in the fixed header row, so a long filter bar can no longer scroll them out of view.
- Drop-down lists follow the board's light or dark theme, including the open list on Windows.
- A KPI widget's CSV holds its title and its number, without a technical "value" label.
- Numbers use the separators of each user's Odoo language (Settings > Languages) instead of the browser locale, matching the rest of Odoo.
- Bar, column and horizontal bar charts with "Sub group by" now draw one bar per category with one series per sub-group, so Stacked charts really stack. The busiest eleven sub-groups keep their own series and an additive tail is shown as Other. Clicking a segment opens exactly its records.
- New "100% stacked" option: each category fills the axis and every segment shows its share, with value and share in the tooltip. Horizontal stacked bars and mixed positive and negative values stack correctly.

Upgrade the module after updating: this release adds a field.

## 6.1.0 — 2026-09-22 (Odoo 16–20)

- Horizontal bar charts display complete category names in a responsive label area. Long names wrap, dense charts scroll vertically, and wider widgets allow fewer line breaks. SVG text, drill targets and right-to-left layouts remain intact.
- Export very tall charts as a complete PNG, scaling dimensions within browser canvas limits. Ordinary charts retain their existing export resolution.
- Slicers automatically use a compact scrollable list above ten values. The widget builder offers Automatic, Compact list and Chips. Search, multiple selection, Clear and keyboard navigation remain available; the setting survives edits and portable exports.
- Refresh every translation catalog from the current source of each Odoo version. Complete all nineteen languages and add the supplied Spanish (Argentina) catalog. Preserve its current-source translations except a correction to literal tokens in a JSON example.
- Translate previously hardcoded builder controls, date presets, messages, dynamic buttons, tooltips and chart legends. Format translated placeholders correctly on Odoo 16.
- Retain the released app-level overlay fix for the export menu and its browser regression coverage.
- Add catalog completeness and source-freshness checks, strict placeholder/markup validation, focused chart/slicer tests, and a browser regression covering thirty long category names and thirty slicer choices.

Upgrade the module and restart Odoo workers so Python and JavaScript code translations are reloaded from disk. Regenerate browser assets or refresh the browser after the upgrade. The release includes complete translation files; importing a PO through Settings alone does not replace the module code catalogs.
