# Data integrity audit · December 2026

Against the rules in `CLAUDE.md` › Data integrity, on main at 1.9.49 r70 (commit d5c2d7f) plus the pull requests
waiting to merge. Source-code findings only: no live plant data was read. "Confirmed" means the code shows it;
"risk" means it can go wrong but nothing shows it has.

## Fixed in pull requests waiting to merge

| # | Severity | Finding | Fix (PR) | Test |
|---|---|---|---|---|
| F1 | High · confirmed | The scheduler planned with the cost sheet's pleat count (`scheduler/engine.py rate_for`) while the kiosk goal, Reports and QC use Parts & specs (`plant.util.part_spec`). | Scheduler reads the catalog and takes pleats from `part_spec` first (#136, 1.9.50) | `test_catalog_speeds.SchedulerFromCatalog.test_same_pleats_as_the_kiosk` |
| F2 | High · confirmed | The 3D viewer lays the asset database's row over a design (`__fvMerge`, JavaScript); `quality.viewer.dims` didn't, so QC's copy could differ from what the viewer shows. | `viewer.resolved` on the server (queued) | `test_viewer_resolved` |
| F3 | Medium · confirmed | Speed goals editable in the Filter catalog and in the Parts & specs table; the table edits one number at a time, so a filter's numbers could disagree. | Catalog only; table read-only (queued) | `test_line_speed`, `test_throughput` |
| F4 | Medium · confirmed | `rename_machine_records` didn't move `PartSpec.extra["speedBy"]`. | Moved on rename (queued) | `test_rename_machine.test_filter_speeds_follow_the_new_name` |
| F5 | Medium | No place listed data that disagrees. | Admin › Data check, read-only (queued) | `test_data_check` |

## Open findings

### D1 · OEE is worked out four ways · Medium · confirmed

- **Where.** `reports.engine.oee_parts` (Reports, digest), `hmi.logoee.for_logs` (History, Supervisor lists),
  `datakiosk.screen` (wall screen), `scheduler.runhist` (planning from past runs).
- **Now.** History and the scheduler compare average speed with the machine's rated speed. Reports use throughput
  against the filter's goal and planned-time availability. The wall screen uses the filter's own speed and the MO's
  scrap. The same shift can show a different OEE on each screen.
- **Owner.** One shared function in `reports.engine` (inputs: running and planned minutes, filters made and good,
  filters the goal says) that all four call.
- **Consequence.** A supervisor and a plant manager looking at the same shift see different numbers.
- **Fix.** Make `hmi.logoee`, `datakiosk.screen` and `scheduler.runhist` call `oee_parts` with their own sums; show the
  basis ("throughput" / "speed", "planned" / "observed") where it's shown.
- **Tests.** One shift through all four gives the same OEE.

### H1 · No snapshot of the spec a check or a goal used · Medium · risk

- **Where.** `hmi/commands/floor.py qc_save` keeps the measurements, verdict and fails (`QCCheck.values`, `passed`,
  `fails`), not the target sizes or tolerances. Shift logs keep counts, not the pleats or speed goal behind their goal.
- **Consequence.** After a filter's spec changes, SPC and any report that works a check out again uses today's spec; a
  past goal can't be reproduced.
- **Fix without a schema change.** Store `{"target": …, "tol": …, "rev": …}` in `QCCheck.values`; store the goal's
  pleats and speed in `ShiftRun.override` (both JSON already). Reports read the stored values when present.
- **Tests.** Change a spec after a check; the check's targets and verdict don't move.

### A1 · A customer number can belong to two filters · Medium · confirmed possible

- **Where.** `info.cust` is free text on each library filter; `quality.viewer.find` returns the first filter listing it.
- **Consequence.** An MO for that number gets whichever filter happens to come first.
- **Now.** Admin › Data check lists them (queued). **Fix proposed (schema):** a product alias table with a unique
  number (below).

### L1 · The Labor Budget's ownership is described two ways · Low · confirmed

- `labor/sync.py` says the suite's machines and shifts are its own, while `master_on()` says the Labor Budget is the
  master once saved. Nothing calls `master_on()` outside its test. **Fix.** Delete it or document that shifts are owned
  by the Plant Calendar and the Labor Budget only suggests (AD to record).

### N1 · Machine names as keys · Medium · risk (mitigated)

- 36 model fields (`RENAMED`, `RENAMED_ONCE`, `RENAMED_LISTS`) and several settings maps name a machine. `rename_machine_records` and its coverage test keep them
  in step. A free-typed name that doesn't match (a work instruction's asset machine, a settings map typed by hand)
  silently stops matching. Data check lists speeds for machines that don't exist. **Fix proposed (schema):** machine ids.

### E1 · Broad exception handlers · Low · reviewed

- 126 `except Exception` outside tests and migrations; 25 swallow without logging. The ones looked at (ticker pulls,
  formula variables before the first migration, the banner's unread instructions) are deliberate and commented.
  Not each one was reviewed. **Fix.** Review the 25 silent ones; log at warning where a workflow is critical.

### C1 · Cost sheet still in the code · Low

- After #136 the cost sheet is used only when the library is empty (`plant.util.Catalog`), and by Labor Budget line
  rates through the same `Catalog`. Data check lists cost rows that disagree with the catalog. **Remove** the cost
  sheet path once every plant has its filters in the library (a later contract step).

## Not covered by this audit

Concurrency and permissions were audited earlier (station starts, inventory undo, PM parts) and are not re-checked
here. Imports beyond the filter path (S2K, Paycom, people) were read for ownership only, not for idempotency.

## Schema changes proposed (owner's approval needed first: project rule 6)

1. **Product and alias tables.** One product per filter (linked to `FilterModel3D`), one row per number with a unique
   key. Replaces free-text `info.cust` lookups (A1). Expand: add tables and backfill from `info.cust`; switch `find`,
   `filter_numbers` and `Catalog`; keep `info.cust` for display until all readers move.
2. **Process (routing) table.** Per product: stages required, Stage 2/3 rates, pieces, mask, speed per machine id.
   Replaces `PartSpec.speed`, `PartSpec.extra["speedBy"]` and `["plan"]` (AD-5, AD-7).
3. **Machine ids in per-machine settings.** `speedBy`, `machineParams`, `assetSettings` keyed by `Machine.pk` (N1).
   Settings only, no tables; can be done with a data migration, no schema change.
4. **Spec snapshot.** Optional: if JSON (H1) isn't enough, a `spec_rev` on `MoRun`.

## Recommended next releases

1. Merge the queued PRs (F1–F5) and the assets in work instructions.
2. D1: one OEE function (no schema change).
3. H1: snapshot targets and goal inputs in the existing JSON fields (no schema change).
4. Item 3 above: machine ids in settings maps (data migration only).
5. With the owner's go-ahead: product/alias tables, then the process table (expand and contract over several releases).
