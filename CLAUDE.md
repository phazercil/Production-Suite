# Production Suite: working notes for Claude

One Django 5.2 project for the pleating floor. All plant logic is Python on the server; the browser
only displays what the server sends and posts taps back. `README.md` is the user/installer manual
(37 KB): read a section of it only when a task is about installing, connections or updates.

## Never open, search or print these

They are binaries, vendored code or generated files. Reading one can use up a whole session.
Exclude them from every grep/find (`git grep ... -- ':!packaging/wheels' ':!static/vendor' ':!labor/page' ':!labor/source' ':!bin' ':!desktop/*.exe'`).

| Path | What it is |
|---|---|
| `labor/source/Labor_Calculator.html` | 1 MB single-file calculator from its own repository. Never edit. |
| `labor/page/labor.html` | 1 MB, generated from the file above by `labor/build.py`. Never edit by hand. |
| `packaging/wheels/` | Python packages for the offline installer (about 90 MB). |
| `packaging/Setup.exe`, `desktop/SuiteAdmin.exe`, `bin/` | Built programs. |
| `static/vendor/` | three.js, tesseract, SheetJS and other third-party scripts. |
| `tests/fixtures/*.gz` | Compressed test data. |
| `packaging/release-notes.md` | 86 KB. Read only the top section; add new notes at the top. |

To change the Labor Budget page, change the patches in `labor/build.py` or `labor/suite_patches.py`,
then rebuild with `tools/build_labor.py`.

## Run and check

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate && python manage.py seed_demo --yes
python manage.py runserver 0.0.0.0:8000          # also runs the machine ticker
```

Before saying a change is done, run what CI runs (`.github/workflows/checks.yml`):

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
for f in $(git ls-files 'static/**/*.js' 'labor/**/*.js'); do node --check "$f"; done
python manage.py test tests                      # one file: python manage.py test tests.test_kiosk
```

Run only the test files for the app you touched while working; run the full suite once at the end.

## Where things are

| Folder | Section | Notes |
|---|---|---|
| `suite/` | settings (reads `.env`), `urls.py`, `thin.py` (screen refresh), `version.py` | All URLs are in `suite/urls.py`. |
| `plant/` | shared models: Machine, Shift, PartSpec, CostItem, Person, MO, PlantSettings | Also permissions (`perms.py`), updates, backups, the control service, network lock. |
| `hmi/` | Operator Kiosk and Admin | See below. Biggest app. |
| `scheduler/` | Scheduler board | `engine.py` computes run times and the Stage 1 queue; `static/scheduler/scheduler.js` draws the board. |
| `supervisor/` | Supervisor: timeline, history builder, edits | |
| `quality/` | Quality report, SPC, 3D viewer | `templates/quality/fv_app.html` is the viewer as one 2,400-line page. |
| `maintenance/` | Requests, PM, CMMS, reliability | |
| `instructions/` | Work instructions and changeover documents | |
| `reports/` | Reports with drill up/down, Grafana reader | |
| `datakiosk/` | Wall screen | |
| `packkiosk/` | Packaging Kiosk, pallet tags | `packaging/` is the installer, not this. |
| `sensors/`, `cameras/` | Custom sensors and alarms; camera snapshots and live view | |
| `labor/` | Labor Budget | See the never-open list. |
| `templates/<app>/`, `static/<app>/` | Screens | `templates/hmi/k/` holds the kiosk pages, parts and dialogs. |
| `packaging/`, `desktop/`, `tools/` | Installers, Suite Admin program, update builder | PowerShell and Python. |
| `tests/` | One flat folder, about 70 files, named by feature | |

### Inside `hmi/`

- `engine.py` (about 950 lines): the shift log, lookups, `tick()`, the `cmd` registry, a few helpers the commands
  share, and `execute()`. Find a function with `grep -n "^def \|^# ---" hmi/engine.py` and read that range.
- `commands/`: the command handlers, one module per topic (`shifts`, `changeover`, `floor`, `parts`, `orders_people`,
  `machines`, `calendar`, `settings`, `connections`, `sources_alerts`). Find a command with
  `grep -rn '@cmd("coEnd"' hmi/`. A module imports the engine's names directly; it calls a name tests patch
  (`rules`, `roll_over`, `integrations`, …) as `engine.X`, and another module's names as `parts.X`. A new module is
  added to the import at the bottom of `engine.py`; names other code reaches as `engine.X` are re-exported there.
- `kviews.py`: kiosk URLs (`/kiosk/v|r|m|do/...`). `kscreen.py`: what each kiosk screen shows.
  `kadmin.py`: the Admin tabs.
- `views.py`: JSON API (`/api/hmi/...`). `ticker.py`: minute loop. `integrations.py`: S2K, Paycom,
  Grafana, asset database. `connector.py`: connection builder.
- Smaller topic modules: `pm.py`, `qc.py`, `trace.py`, `rolltag.py`, `alerts.py`, `influx.py`,
  `inbound.py`, `machinedata.py`, `stagework.py`, `photos.py`.

## Conventions

- **Commands.** A screen posts an action name and parameters. `engine.execute(name, p, ctx)` looks the
  name up in `CMD`, checks the role, and runs the handler in one transaction. A handler is
  `@cmd("name", role="...")` on `def handler(p, ctx)`. Raise `Need("message")` (or call
  `need(cond, "message")`) for a rule the user broke: the text is shown to the operator as written.
- **Thin client.** No business decisions in JavaScript or templates. Work the value out in Python
  (`kscreen.py`, `kadmin.py`, a view) and have the template display it.
- **Tests patch the engine by name**, for example `mock.patch.object(engine, "roll_over")` and
  `mock.patch("hmi.engine.tick")`. A handler in `hmi/commands/` is patched where it lives
  (`mock.patch("hmi.commands.parts.pull_drawing")`). If you move or rename a function, grep `tests/` for it.
- **Model changes** need a migration in the same change (`makemigrations --check` runs in CI).
- **Releases.** Raise `REVISION` (and `VERSION` for a release) in `suite/version.py`, keep
  `packaging/installer/common.ps1` on the same numbers (`packaging/build.py` refuses a mismatch),
  and add a section at the top of `packaging/release-notes.md`. The owner publishes releases; do not
  tag or publish.
- The plant network has no internet: nothing may load from a CDN. Third-party scripts go in `static/vendor/`.

## Data integrity

Production-Suite is a manufacturing system: a wrong count, spec or goal reaches the floor. Correctness and
traceability come before speed of delivery. The documents: `docs/data-ownership.md` (who owns what),
`docs/data-lineage.md` (how it flows), `docs/architecture-decisions.md` (why), `docs/engineering-checklist.md`
(go through it before calling a change done), `docs/data-audit-2026-12.md` (open findings).

- **One owner, one editor, one lookup.** Before adding a model, field, setting, import or calculation, find the
  existing one in `docs/data-ownership.md` and reuse it. Filter sizes: `part_spec()` (designs: `viewer.resolved()` →
  `dims()`); filter speeds: `own_speed()`; part numbers: `part_key()` / `filter_numbers()`; planned time:
  `planned_windows()`; machines: `line_of()`. A second copy of the same value is a bug.
- **No silent fallbacks.** Missing or conflicting data shows as missing ("not on file", "no reading"), never a default
  or another source's number. Any fallback order is written in the lookup's docstring and has a test per step.
- **History stays as it was.** Changing master data never rewrites past production, QC or corrections. A correction
  keeps the old value, new value, who, when and why (`HistoryEdit`).
- **Stable keys.** Records that name a machine are moved by `rename_machine_records`; a new one goes in its lists.
- **Imports** normalise (`part_key`), match on a stable id, are safe to run twice, run in one transaction, and never
  overwrite a value a person typed without saying so.
- **Calculations** document inputs, units, rounding and missing-data behaviour, and keep planned, actual and corrected
  figures apart. OEE is worked out in four places today (audit D1): don't add a fifth.
- **Schema changes** follow expand → backfill → switch readers → remove later, and need the owner's go-ahead first.
- **Finishing a change:** say which files, data and screens it touched, which tests ran, any migration, what's left
  and what wasn't checked. Never call a test passed that didn't run.

## Design reviews

`.claude/skills/checklist-design` (Checklist Design's review skill, MIT) audits a screen against their published
checklists or gives a quick critique. Use it before and after changing a screen's layout: screenshot the demo plant
(`seed_demo`, then Playwright) and audit against the matching checklist. The last full review and what's still open
are in `docs/design-review.md`.

## Pattern library

`/patterns/` (django-pattern-library, a development tool: `pip install -r requirements-dev.txt`; never on the plant
servers, and off when it isn't installed or `PATTERN_LIBRARY=0`). Each pattern in `templates/patterns/<section>/<area>/`
includes a real template part with sample data from the `.yaml` beside it and notes in the `.md`; each links the
stylesheets its real page uses. When you change a part's context, update its `.yaml`. CI renders every pattern
(`render_patterns --dry-run`, `tests.test_pattern_library`). Use it to look at a part in all its states, and for
design reviews.

## Ponytail (write less code)

`.claude/skills/ponytail` (MIT, from DietrichGebert/ponytail) is on for coding work: the smallest change that fully
solves the task, reusing what's already here, no options or abstractions nobody asked for, and a last line saying what
was skipped or not checked. Also `ponytail-review` (a change), `ponytail-audit` (the whole repo, report only) and
`ponytail-debt` (every `shortcut:` comment). **This file wins where they differ.** Ponytail never makes these smaller:
- a migration with every model change, and release notes plus the version on both files for a release;
- the logic in Python, not JavaScript or templates (thin client), even when a few lines of script would be shorter;
- a test for each behaviour a change adds, in `tests/`, and the CI checks before saying a change is done;
- operator-facing wording (`Need` messages, labels, release notes) written out in full, plain words;
- the plant network rules (no CDN, nothing loaded from the internet) and the never-open list.

## How to work in this repository

- Work in one app per session. State which files you will touch before editing.
- Edit in place with small, targeted changes. Never rewrite a whole file over 300 lines.
- Use `grep -n` to find the lines you need, then read only that range.
- Commit after each working step so an interrupted session loses nothing.