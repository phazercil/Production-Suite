# Design review: Production Suite against Checklist Design

Reviewed 2026-12-06 with the `checklist-design` skill (`.claude/skills/checklist-design`), from screenshots of the
demo plant at 1440 × 900 plus the source. Markers: 🟢 present · 🟡 partly there · 🔴 missing · ⚪ not needed here ·
❔ can't tell. "Fixed" means changed in the same branch as this review.

## Filter Catalog (Quality › Filter Catalog) — [Data Table](https://www.checklist.design/web-app/data-table)

| | Item | Why |
|---|---|---|
| 🟢 | **Sortable columns** — Column headers that sort rows by that value on click, toggling ascending and descending | Every header sorts, with ▲ / ▼ on the one in use. |
| 🔴 | **Column visibility and order** — Controls to show or hide individual columns and drag to reorder them | Nine fixed columns. Low cost today; matters if people want, say, glue and screw columns instead of side band. |
| ⚪ | **Row selection and bulk actions** — Checkboxes on each row and a persistent action bar appearing when rows are selected | Nothing in the catalog is done to many filters at once yet; worth adding with bulk flagging if that comes. |
| 🟡 | **Row actions on hover** — Contextual actions (edit, delete, view) appearing when hovering over a row | Clicking a row opens its panel, but edit and flag live in the panel or the 3D viewer, not on the row (already on the to-do list). |
| 🟢 | **Search and filter** — A search input for quick lookup alongside filter controls for narrowing by specific attributes. | Search with `key:value` sizes and suggestions as you type, media and feature filters, status chips. |
| 🟡 | **Pagination** — Controls to navigate between pages of results, with an option to choose how many rows show per page | Shows "Showing 24 of 24" but renders every row. Fine at 160 filters; needed if the library reaches thousands. |
| ⚪ | **Frozen columns** — The first column pinned so it remains visible when the user scrolls horizontally | The table fits the width; nothing scrolls sideways. |
| 🟢 | **Export action** — A way to download the visible or selected rows as CSV, spreadsheet, or another format | **Fixed:** Download CSV exports exactly the rows showing, as filtered and sorted. |
| 🟢 | **Empty and loading states** — The states shown when the table has no rows or when data is being fetched | **Fixed:** an empty library said "No filter matches. Clear the search…" with nothing searched; it now says the library is empty and where filters come from. |

## Filter Catalog, nothing to show — [Empty State](https://www.checklist.design/web-app/empty-state)

| | Item | Why |
|---|---|---|
| ⚪ | **Illustration or icon** — A visual that signals the empty state and gives the screen some personality, rather than feeling broken | A plant-floor tool; plain text fits the rest of the suite. |
| 🟢 | **Clear heading** — A short, plain-language title naming what's missing | **Fixed:** "No filters in the library yet." |
| 🟢 | **Supporting description** — A brief explanation of what belongs in this space, most useful for first-time users | **Fixed:** says filters come from the 3D viewer, one at a time or from Excel. |
| 🟢 | **Primary action** — A CTA pointing toward the next step: creating, importing, connecting etc | "+ Add new model" sits top right of the same screen. |
| 🟢 | **Zero state vs. no-results state** — A distinction between a screen that is empty because nothing has been created versus one that returned no search or filter results | **Fixed:** the two now read differently. |
| 🔴 | **Error state variant** — A separate variant for when content failed to load, as opposed to genuinely being empty | The data comes with the page, so a failure shows as the empty library. Rare, since there's no separate fetch. |

## Reports — [Report View](https://www.checklist.design/web-app/report-view)

| | Item | Why |
|---|---|---|
| 🟢 | **Report metadata** — The title, author, date range, and when it was generated, providing enough context to make sense of the data outside the platform | Scope title and period were there; **fixed:** "Figures as of Sun 12/6/2026 10:39 pm" (no author: it's generated). |
| 🟢 | **Summary or key findings section** — A brief narrative or set of highlights at the top, before the detailed data | The KPI row: filters, availability, downtime with top reason, OEE, speed loss, QC, MOs. |
| 🟢 | **Data visualisations** — Charts, tables, and graphs that make the data easier to interpret | Bar chart with uptime dots, tables by line, downtime Pareto. |
| 🟢 | **Filter capabilities** — The ability to click into a chart or row to explore the underlying data in more detail | Click a bar or a row to drill down; crumbs to drill back up. |
| 🟡 | **Export to PDF, CSV, or spreadsheet** — Download options for sharing or further analysis outside the platform | CSV yes; no PDF or print layout for passing a report on. |
| ⚪ | **Table of contents** — Sections and headings laid out for readers to navigate to specific areas of the report if needed | One screen of sections; a contents list would be noise. |

Beyond the checklist:
- **Fixed:** the Availability and OEE tiles showed their headline number in caption-size grey capitals. A label style was catching the coloured value too.
- **Fixed:** the page sat on "Loading…" for 18 s on a month (42 s on a year) with the demo data. Planned time was recomputed for every bucket; it's now worked out once per day span, and the month loads in about 0.5 s with identical figures.

## Scheduler board — [Timeline / Gantt View](https://www.checklist.design/web-app/timeline-gantt-view)

| | Item | Why |
|---|---|---|
| 🟢 | **Time axis** — A horizontal axis representing time, with clear date markers (days, weeks, or months depending on the zoom level) | Day / week / month with dated columns and shift hours. |
| 🟢 | **Task bars** — Horizontal bars representing each task or milestone, positioned according to their start and end dates | Each MO is a bar on its line, changeover hatched. |
| 🟡 | **Dependencies** — Visual connectors between tasks that must be completed in sequence, showing which items are blocked by others | Stage order (pleating before end bands) is enforced and shown in the card text, but not drawn between bars. |
| 🟢 | **Today indicator** — A vertical line marking the current date so users can immediately see what is on track and what is overdue | Red now-line. |
| 🟢 | **Milestones** — Distinct markers for key dates or deliverables that are not duration-based tasks | **Fixed:** a dashed "Due <MO>" marker on the line at each scheduled MO's due date, red when the run finishes after it. |
| 🟢 | **Drag to reschedule** — The ability to move or resize task bars by dragging to update dates directly on the timeline | Drag from the queue onto a line and between lines. |
| 🟢 | **Row grouping** — The ability to organise tasks by assignee, team, project phase, or another dimension | Lines grouped by stage, with stage totals. |

## Maintenance › Pending requests — [List View](https://www.checklist.design/web-app/list-view)

| | Item | Why |
|---|---|---|
| 🟢 | **Primary info hierarchy** — The primary identifier for each item prominent enough to scan without reading every detail. | "Barbara · Pleater jam" leads each card, status pill top right. |
| 🟢 | **Secondary metadata without clutter** — Supporting details — date, category, owner — present but visually subordinate. | Number, who, when and how long open in one small line. |
| ⚪ | **Item actions on hover** — Actions like edit, delete, or open appear when the user hovers over a list item. | Cards carry their actions openly (status, lock out, work order); this is used on shared floor PCs where hover-only actions get missed. |
| 🟢 | **Bulk selection mode** — A way to select multiple items and act on them together. | **Fixed:** tick requests and a bar sets one status (and note) for all of them, each with its own checks. |
| 🟡 | **Sort and filter controls** — Controls for ordering the list and narrowing it to specific items. | Machine and status filters; the order is fixed (no oldest / priority sort). |
| ⚪ | **Infinite scroll or load more** — A way to see additional items beyond the initial load. | Pending requests are a short list by nature. |
| 🟢 | **Group or section headers** — Visual dividers and labels when items are organised into categories or time buckets. | **Fixed:** "Line down · high priority" first, then "Other requests". |
| 🟢 | **Empty and first-use states** — Helpful messages and actions when there are no items to display. | "No pending maintenance requests", and "…for these filters" when a filter is why. |

## Work instructions — [Version History](https://www.checklist.design/web-app/version-history)

| | Item | Why |
|---|---|---|
| 🟢 | **Version timeline** — A list of saved versions in reverse chronological order, each labelled with a timestamp and the user who saved it | Revisions card with each rev, status and author. |
| 🟢 | **Named versions** — The ability to give a version a name (a milestone, a submission date, a phase label) so it is findable without scrolling through timestamps | Each revision carries its "What changed and why" note. |
| 🟢 | **Version preview** — A read-only preview of any past version, visible without committing to a restore | Each rev opens read-only. |
| 🟢 | **Diff or change summary** — A visual indication of what changed between two versions (added, removed, or modified content) | **Fixed:** "What changed · rev 1 → rev 2": steps added, removed, moved and changed word by word, and parameters; open for the approver. |
| 🟢 | **Restore action** — A clear way to make a past version the current one, with a confirmation step that sets expectations about what will happen to the current content | **Fixed:** "Start a draft from rev N" on each revision; the approved one stays in effect until the draft is approved, which is the confirmation step. |
| 🟢 | **Autosave indicator** — A persistent, subtle indicator of when the document was last saved automatically, visible without being disruptive | The save bar says "All changes saved" / unsaved, and a refused save keeps the work. |

Beyond the checklist: **fixed** the floating Save bar covering the last step's buttons, and a loose colon in "Details :".

## Data Kiosk wall screen — [Dashboard](https://www.checklist.design/web-app/dashboard)

| | Item | Why |
|---|---|---|
| ⚪ | **Welcome state** — A brief summary of what's happened since the last visit immediately re-orients returning users | A wall screen with no visits to come back to. |
| 🟢 | **Key metrics** — The numbers most relevant to the user's goals, readable without leaving the home screen | Pleats per minute large, count, uptime, down, OEE per line. |
| 🟡 | **Recent activity** — The most recently created or updated items, enabling users to resume work without hunting | Speed chart for the shift; no recent stops or requests on the screen. |
| 🟡 | **Needs attention** — Time-sensitive items requiring a decision, surfaced here instead of buried in another view | Colour on OEE and status, but an open line-down request or overdue QC doesn't show. |
| ⚪ | **Quick actions** — Shortcuts to the most common tasks, accessible without navigating away. | Watch-only screen. |
| 🟢 | **Empty state** — The state shown when there is nothing to show yet, with a clear first action | Idle line: "No shift running", "No readings this shift". |
| 🟢 | **Layout control (if applicable)** — Controls to show, hide, or reorder widgets so the home screen matches how the user works | Line filter and TV / share layout. |

## Admin › Audit log — [Audit Log](https://www.checklist.design/web-app/audit-log)

| | Item | Why |
|---|---|---|
| 🟢 | **Event list** — A table of logged events showing the action performed, the user who performed it, and a timestamp | **Fixed:** Admin › Audit log lists every entry, 100 a page, newest first. |
| 🟢 | **Actor identification** — The name and identifier of the user who triggered each event, including system-generated actions | Each entry has who; "(the server)" when nobody was signed in. |
| 🟢 | **Event type** — A categorised label for what kind of action was taken (login, permission change, deletion, export) | **Fixed:** each new entry keeps the command it came from and a kind (Settings, People & permissions, Orders, Maintenance…). Entries from before show as Other. |
| 🟡 | **Affected resource** — The specific record, file, or setting that was changed and what had been changed | Still in the sentence ("Rule stopPpm set to 6"), not its own column; searchable with Words. |
| 🟢 | **Date range filter** — The ability to narrow the log to a specific time period. | **Fixed:** From and To. |
| 🟢 | **Search and filter** — The ability to filter by user, event type, or affected resource to narrow down | **Fixed:** who, kind and words, shown as chips. |
| 🟢 | **Export** — The ability to download the audit log as a CSV for compliance reporting or external review | **Fixed:** Download CSV, every entry for the filters. |

## Not audited

The Operator Kiosk's PIN sign-in doesn't fit the Login checklist (email, password, sign-up, SSO are all deliberate
non-goals on a shared floor PC). Admin isn't a SaaS admin panel (billing, plans, workspace deletion). Both would
read as a column of ⚪.

## Done after the review

The four gaps it found were fixed in the same pull request: Admin › Audit log; what changed between work instruction
revisions and a draft from an old one; due dates on the scheduler board; Pending requests with line down first and
several changed at once. Still open: column choice and paging in the Filter Catalog, a PDF of a report, and the
Data Kiosk showing open line-down requests.
