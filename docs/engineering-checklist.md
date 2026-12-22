# Engineering checklist

Go through the part that fits before calling a change done. The rules behind it are in `CLAUDE.md` › Data integrity.

## Every change
- [ ] Searched for an existing lookup, model or setting before adding one (`docs/data-ownership.md`).
- [ ] Named every screen and report that reads what changed, and ran their tests, not only the one touched.
- [ ] CI checks: `check`, `makemigrations --check --dry-run`, `node --check`, the tests. Full suite once at the end.
- [ ] The final report lists files changed, data affected, screens affected, tests run, migrations, risks left and
      anything not checked. Nothing is called checked that wasn't run.

## New feature
- [ ] It reads shared data through its lookup (`part_spec`, `own_speed`, `planned_windows`, `line_of`, …), not its own query.
- [ ] One place to edit each new value; every other screen shows it read-only or links there.
- [ ] Missing data is shown as missing ("not on file", "no reading"), never a guessed or default number.
- [ ] Server-side permission on every command (`@cmd(name, perm)`), never only a hidden button.
- [ ] Logic in Python; the template shows the result.

## Model change
- [ ] Owner agreed first if it touches the MariaDB schema or machine-data tables (project rule).
- [ ] Migration in the same change; expand → backfill → switch readers → remove later, never all at once.
- [ ] A field naming a machine is added to `RENAMED…` in `hmi/engine.py` (the coverage test checks it).
- [ ] No history rewritten: old rows keep the values they were made with.

## Shared lookup or calculation
- [ ] Inputs, units, rounding and missing-data behaviour written in its docstring.
- [ ] Every caller found (`git grep`) and tested; a cache says how long it keeps values and how it's cleared.
- [ ] Any fallback order written down and tested, one test per step of the order.

## Import or integration
- [ ] Validates and normalises (`part_key`), matches on a stable id, and is safe to run twice.
- [ ] Never overwrites a value a person typed or approved without saying so (a filter keeps the values typed for it).
- [ ] A failure leaves nothing half-done (one transaction) and is shown to an admin (Health, Data check).

## Manufacturing calculation
- [ ] Planned, actual and corrected figures are kept apart and labelled.
- [ ] Shift boundaries, midnight and daylight-saving handled with aware times in the plant's zone.
- [ ] Checked against the other places that work out the same figure (OEE: audit finding D1).

## Screen change
- [ ] Screenshot of the demo plant before and after; checklist-design audit for layout changes.
- [ ] Pattern library `.yaml` updated when a part's context changes.

## Release
- [ ] `VERSION`/`REVISION` in `suite/version.py` and `packaging/installer/common.ps1`; notes at the top of
      `packaging/release-notes.md` in plain words. The owner publishes.
