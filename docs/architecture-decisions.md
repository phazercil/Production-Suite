# Architecture decisions

Significant decisions, newest last. Don't reverse one silently: add a new entry that says what changed and why.

## AD-1 · Thin client (before 2026-10)

- **Context.** Kiosks are cheap tablets on a plant network; logic in the browser drifted from the server's.
- **Decision.** All plant logic is Python on the server. Templates and JavaScript display values and post taps.
- **Consequences.** A calculation has one home in Python; screens can't disagree with each other by their own maths.
- **Affects.** Every screen.

## AD-2 · Commands with a role check, in one transaction

- **Decision.** Every change a screen makes is a named command (`@cmd`) run by `engine.execute`, which checks the
  permission and runs the handler in one database transaction. Rule failures raise `Need` with operator wording.
- **Consequences.** Authorization is server-side; a failed rule leaves nothing half-written.

## AD-3 · Small configuration in `PlantSettings`, not tables

- **Decision.** Settings that are a few values per machine or asset (machine parameters, recipe maps, asset settings by
  filter) live in `PlantSettings.config` JSON.
- **Alternatives.** A table each: more migrations for data with no history of its own.
- **Consequences.** No schema change to add one. Keys that name a machine must be moved by
  `rename_machine_records` (see AD-6). Not suitable for anything with history or many rows.

## AD-4 · The 3D library is the filter design master; Parts & specs is its QC copy (replaced by AD-10)

- **Context.** Filter sizes came from the asset database, the cost sheet and the 3D viewer.
- **Decision.** The 3D viewer's library (`FilterModel3D`) owns the design. Parts & specs (`PartSpec`, by part number)
  is the copy QC, goals and Reports read (`part_spec`), filled from the library (`pull_specs_3d`). Values the library
  doesn't have can be typed there; unknown values are never guessed.
- **Consequences.** Two stores for sizes, kept in step by Refresh. Admin › Data check (open PR) lists where they differ.

## AD-5 · The scheduler reads parts from the Filter catalog (2026-12, 1.9.50, open PR)

- **Problem.** The scheduler planned from the cost sheet (`CostItem`) while the kiosk used Parts & specs: the same
  filter could be planned with one pleat count and measured against another.
- **Decision.** With filters in the library, the scheduler's parts come from it (`library_items`); pieces, Stage 2/3
  rates and mask are entered on each filter (Scheduling, stored with its speed in `PartSpec.extra["plan"]`). Stage 1
  pleats come from `part_spec` first. The cost sheet is used only when the library is empty.
- **Alternatives.** A separate process/routing table (the audit's recommendation): needs a schema change; proposed in
  the audit report as a later step.
- **Consequences.** The cost sheet's PPM per part is no longer used; Stage 1 runs at the machine's rated speed unless
  the filter has a speed goal.

## AD-6 · Per-machine values are keyed by machine name and moved on rename

- **Decision.** Records and settings name the machine (`ShiftRun.line`, `Asset.machine`, `speedBy`, config maps).
  `rename_machine_records` moves every one; `tests/test_rename_machine.py` fails when a model field is added and not
  covered. Filter speeds are covered from the open PR "rename keeps speeds".
- **Alternatives.** Stable machine ids everywhere: the audit's recommendation. A schema change across 36 fields;
  proposed, not done.
- **Consequences.** A name typed in two places must match exactly; a missed key silently stops matching.
  Admin › Data check lists speeds for machines that don't exist.

## AD-7 · One editor for filter speeds and scheduling values (2026-12, open PR)

- **Decision.** Quality › Filter catalog is the only place to edit them; it writes the same values under every number
  the filter goes by. (Since AD-10 they are kept once, on the filter.)

## AD-8 · QC uses the sizes the 3D viewer shows (2026-12, open PR)

- **Problem.** The viewer laid the asset database's row over the saved design in JavaScript; `dims()` didn't.
- **Decision.** `quality.viewer.resolved` applies the same rules on the server before `dims()`.
- **Consequences.** The viewer's merge (`__fvMerge` in `fv_app.html`) and `resolved` must change together.

## AD-9 · The practice plant is a second database, chosen per screen (2026-12)

- **Problem.** People need to try the floor (sign in, run a shift, paperwork, changeovers) before going live, without
  putting practice counts, QC or stops into the live records or sending anything to S2K, Paycom or email.
- **Decision.** `plant/practice.py`: its own SQLite file (`PRACTICE_SQLITE_PATH`, default `practice.sqlite3`), whatever
  the live database is. A browser with the `practice` cookie has its requests run with Django's "default" connection
  pointed at that file, so every query, transaction, `select_for_update`, sign-in session and cache entry stays there;
  the minute ticker does the same for practice machines (demo readings) while practice was used in the last 12 hours.
  Reset copies every table from live except sessions and the largest logs, then removes the same records as Clear demo
  data (open MOs stay). Email, texts, web requests, S2K and InfluxDB check `practice.blocked()`; updates, network and
  backup commands and addresses are refused. Migrations of the practice file also run with "default" pointed at it
  (pre/post_migrate), so data migrations never touch live.
- **Alternatives.** A "practice" flag on records (every query in the suite would need it, and one missed filter mixes
  practice into live figures); a test machine in the live plant (its counts would reach reports and OEE).
- **Consequences.** In-process caches keyed by record id include `practice.on()`. Code that opens its own connection
  outside Django's (none today) would not follow the switch. Reset needs the live setup readable; a lead or admin
  signed in on the live plant presses it.

## AD-10 · Everything about a filter is on the filter; the Parts & specs table is gone (2026-12)

- **Problem.** Sizes lived twice: in the 3D design and in a copy by part number (`PartSpec`) that QC, goals, Reports
  and the Scheduler read. The copy went stale until refreshed, could disagree (Data check listed where), and gave
  the Filter catalog page a second table to keep.
- **Decision.** `PartSpec` is removed. `plant/specs.py` builds what the readers need from each filter:
  sizes from its design (`viewer.dims`, live), and from `FilterModel3D.spec` the values that aren't part of the
  design (typed sizes used where the design has none, the old Tol ±, added measurements, Speed goal and planning
  rates, the asset database's copy when dimensions are read from there, the drawing file's rev and link).
  `part_spec()` is still the one lookup. A part on file with no filter is a library entry marked `noDesign`:
  `FilterModel3D.designs` (what the viewer, catalog, scheduler parts and recipes see) leaves those out; saving a
  design for one of its numbers takes over its values (`specs.adopt`). Drawing rev and link are rows on the
  information sheet. The move is migration plant 0030 (rows copied, then the table dropped; reversible).
- **Alternatives.** Keep the table hidden as a read copy (no schema change, but still two stores to keep in step).
- **Consequences.** A design change shows in QC at once, without Refresh. The old Tol ± has no editor: it stays the
  last fallback until cleared. Caches keyed on the library (`specs.all`, scheduler parts) follow `updated`.

## AD-11 · A filter's size depends on the stage it is at (2026-12)

- **Problem.** A filter isn't finished when it leaves the pleater: end bands, pull tab and glue beads are added at
  later stages. QC on a pleater measured against the finished length, and the kiosk's 3D model showed parts the
  operator's machine doesn't make.
- **Decision.** The 3D design says at which production stage each part is added (`config.stages`: stage names and a
  stage number per part; each foam strip its own `stage`; the viewer's rules are mirrored in `quality.viewer.stages`).
  `viewer.dims(x, stage)` works the size out with only what has been added by then. `part_spec(item, stage=<machine
  stage>)` is still the one lookup: a machine's stage maps to the filter's stage by order (`viewer_stage`: Pleating 1,
  End Bands 2, Arts & Crafts 3, Glue Bead 4; Packaging, and any machine at or past the filter's last stage, is the
  finished filter). Kiosk QC, supervisor edits, SPC limits and the kiosk's Part Info use it; the embedded 3D model is
  told the same stage by the server and has a Current stage / Final product switch.
- **No silent fallbacks.** A size the design can't work out at a stage is "not on file" there; a size typed by hand is
  the finished filter's and is used at an earlier stage only when the same bands and foam make it. Sizes read from the
  asset database have no stages (one size per part).
- **History.** A check keeps the machine stage it was judged at (`sizesAt` in its values); checks saved before this
  have none and are shown against the finished filter, as they were judged. A change of stages is written to the
  design's revision history (`viewer.stage_changes`).
- **Not changed.** Machine vision checks, setup checks and work-instruction variables still use the finished filter.
  Batch-sheet columns for stages aren't in the suite's viewer yet.

## AD-12 · Scheduler Phase 1: levels, a record of changes, a board version (2026-12)

- **Problem.** Problems on the board were loose text with no severity; a move left no trace; two planners could undo
  each other's work unseen; a split by quantity miscounted while Stage 1 ran; a guessed pleat count or speed looked
  like a known one; the kiosk's stored plan times went stale between board changes.
- **Decision.**
  - *Levels.* The engine raises each issue with a level and a code (`engine.issue`): error (the run can't be right),
    warning (a guess or a risk), info (why it sits where it does). `scheduler/conflicts.py` is the one list for the
    board, Preview and the kiosk. Nothing is refused for being infeasible (the owner's rule): errors stay red.
  - *Pleats and speed.* `rate_for` documents its order (Filter catalog, then the cost sheet's parts list, then the
    MO) and labels every step that isn't the filter's own as a warning; no pleat count at all is an error. The
    fallbacks are kept, not removed: a part that isn't in the catalog yet keeps its run time, and shows why.
  - *Changes.* `scheduler.changes.recording()` compares the board before and after whatever changed it and writes
    `ScheduleChange` rows (who, when, run, from, to, why). `views.mutate` and `engine.place_on_line` use it, so a new
    endpoint is recorded without code of its own.
  - *Version.* `changes.version()` is a hash of every run's line, start and split. The board sends the version it
    loaded with each change; an older one is refused (409, "The board changed; reloaded"). A caller that sends none
    isn't checked.
  - *Split by quantity.* `Job.split_base` keeps what the stage had made when the split was set; part 1 counts down
    from there. A split saved before has none and behaves as it did.
  - *Plan times.* `engine.refresh_plan_times()` (ticker, every 5 minutes) brings the times stored on queued MOs up
    to the live plan without changing anyone's queue or sending notices.
- **Maintenance windows** (Maintenance › Windows) already took time off the board through `extra_breaks`; they now
  show on the runs they interrupt as information.
- **Schema.** scheduler 0006: table `sched_change`, column `sched_job.split_base` (both approved by the owner).
- **Not done here.** Changes made by merging a Pending MO into its S2K MO aren't recorded; there is no undo
  (snapshots are Phase 6); the reason for a change has a column but no box on the board yet.

## AD-13 · An MO's stage comes from its part number, also for MOs already on file (2026-12)

- **Problem.** Orders have gone by stage since plant 0017 (1MG… Stage 1, 2MG… end bands, MG… the finished part), but
  only for MOs that arrived afterwards. Older open MOs had no stage and sat under Stage 1 with every stage ticked.
- **Decision.** `mofamily.classify_on_file()` gives each such S2K MO its stage and groups it with its order by the
  rules a new MO follows. It runs after an update's migrations (`post_migrate`) and before every pull or import. An MO
  with filters made, running, or with a run on the board is left as it stands until it is closed. MOs typed in the
  Scheduler, made at the kiosk and Pending MOs are not touched.
- **Sizes.** With no machine given, `part_spec("1MG4062")` is MG4062 at Stage 1 and `part_spec("2MG4062")` at its end
  band stage: the same filter in the Filter catalog, at that stage. A machine's stage, when given, comes first; "pk"
  asks for the finished filter.

## AD-14 · Tooling sets: only how many runs can use one at once (2026-12)

- **Problem.** Two pleaters can be planned on filters that need the same screw or helix set at the same time.
- **Decision.** The 3D library owns what a filter needs (Screw #, Helix # on its information sheet: the owner's call).
  Lines & Shifts keeps a count per set in the plant settings (`planner.toolSets`; blank = not limited; no table).
  `scheduler/tooling.py` sweeps the Stage 1 runs after `compute()`: a set is in use from the start of a run's
  changeover to its end, the running MO from now; where more runs hold a set than there are, each gets an error
  naming the set, the count, the stretch and the runs. It is part of `conflicts.by_run()`, so the board, Preview
  (the clash a drop would cause shows before the drop) and the kiosk all see it. Nothing is refused.
- **Missing data.** A filter that names no set, or a part with no filter in the library, is counted as needing none
  and says "Tooling not on file" (information), never a guessed set.
- **One source for a run's tooling.** `hmi.runinfo.tooling()` puts the sheet's screw and helix first on every screen
  that shows a run's tooling (board dialog, kiosk, line display); the asset database's lookup fills in only what the
  sheet doesn't name.
- **Not done.** No serial numbers, locations or check-out.

## AD-15 · An mm/s line is a belt: filter width (or length) plus the gap (2026-12)

- **Problem.** An mm/s line was timed by pleats × 2 × pleat height, the media in a filter. John Sr carries finished,
  folded filters on a belt, so its runs were planned about four times too long. As a Stage 2 line its belt speed
  wasn't used at all.
- **Decision.** One filter takes its size along the belt (`Machine.travel_side`: width by default, or length) plus the
  belt's maximum gap, the figure its goal already uses (`hmi.belt.cfg`). `units.mm_per_part()` is the one place.
  `rate_for` times an mm/s line this way at any stage. A fixed mm per part, when typed, is the whole travel. A size
  that isn't on file is an error, never another size. The media formula is gone.
- **Effect on the past.** Throughput in Reports is worked out when asked, so an mm/s line's past throughput now shows by
  this rule. Recorded counts, speeds and goals aren't changed.
- **Schema.** plant 0031: column `plant_machine.travel_side` (approved by the owner).

## AD-16 · A machine's MO is linked from the schedule only on a matching recipe (2026-12)
**Decision.** `hmi/autolink.py`, once a minute from `engine.tick`. `recipes.runs_on()` is the one test that a recipe is a filter's. Nobody logged in: the log moves on when the recipe changes; two MOs on one recipe are told apart by the inkjet's job name, else by the ordered quantity (the owner's choice, logged as assumed). Somebody logged in: only a machine with no MO is linked.
**Inkjet.** `autolink.ink_watch()` takes the minute the inkjet starts printing the next order's part number as the changeover, with or without an operator: held like a recipe change, or kept on the changeover (`inkAt`) and divided at Finish. `printed_for()` is the one test that a print is an MO's.
**Why.** Machines ran for hours with "No MO" while the order was on the board, and the count had to be moved by hand. A link on anything but the recipe would put filters on the wrong order.
**Limits.** The quantity rule is a guess at when the line really changed over: it can only be as right as the ordered quantity. No reported recipe, no link.

## AD-17 · An order's filter is picked by a planner when its number is shared (2026-12)
**Decision.** `plant.mofamily.pick_filter()` sets `MO.part` to the picked filter's own library name, so the one lookup by part number (`plant.specs`) and every record of the run mean that filter. `MO.ordered_part` keeps S2K's number; `MO.asked` is the number to print, tag and post. Only offered for a base number `specs.shared()` lists; never picked by the suite.
**Why.** Specs, QC, history and Reports all look a filter up by part number. A separate "which filter" field would have needed every one of them to follow it, and a record that didn't would have been ambiguous.
**Schema.** plant 0032: column `plant_mo.ordered_part` (approved by the owner).

## AD-18 · A recipe name can be corrected in the minute log (2026-12)
**Decision.** `recipeRename` rewrites `PpmReading.recipe` for one line, one name and a time range, and writes the old name, minutes and dates to `HistoryEdit`. Counts, times and MOs aren't touched.

## AD-19 · Runs follow the one before them unless held (2026-12)
**Decision.** `Job.follow`: True, the run starts as soon as its line is free, even before its requested start; False, never before it. Empty means not decided: `engine.decide_follow()` sets it from where the run was put (no shift time in front of it: follows). Set by hand with Hold this start.
**Why.** The engine only ever pushed runs later, so a line that finished early left a gap nobody had asked for. Moving every run up would have undone starts chosen on purpose.
**How it stays put.** Before a change to the board, `settle_starts()` gives moved-up runs the start they have now, so their order holds; `unfollow_after()` keeps a removed run's time free.
**Schema.** scheduler 0007: column `sched_job.follow` (approved by the owner).

## AD-20 · What ran is given to an MO; a run the line went past stays put (2026-12)
**Decision.** `engine.passed_by()`: a run planned to start before the MO running on its line began there (`line_since()`, back through its shifts) stays at its requested start, isn't in the order ahead, and is a warning until the planner moves it forward or gives it what ran. A run planned after that MO only waits. `scheduler.unassigned` works out what was made with no MO from the minute readings, less every MO run, every log with an MO and what's held for the kiosk; `ranAssign` records it as MO runs.
**Why.** The engine put anything unfinished after "now", so an MO that really ran, uncredited, was planned a second time and pushed everything behind it (the owner's rule, Dec 29).
**S2K.** A run from before the day S2K first sent the MO is history only: the quantity sent was what was still open.
**Limits.** In an emergency switch, the MO set aside also stays put until someone moves it forward.
**AQ numbers.** `mofamily.pick_by_name()`: no HP at the end is the Particulate filter, when exactly one of those sharing the number is (the owner's rule, Dec 29).

## AD-21 · The board's past holds only what could have happened (2026-12)
**Decision.** `engine.free_place()`: a run left in the past takes only shift time no MO run on that line has; when others ran through all of its time it goes in the order ahead. With nothing running, the line's last run says what was gone past. `unassigned.runCrop` cuts a run to the time between two recipe changes by recording what was counted there, never by typing a quantity. `unassigned.fit_to_recipe()` (every 5 minutes, Rules › fitRecipe) gives an MO the unassigned stretch directly before it on its own recipe, from earlier shift logs only, once per stretch (`HistoryEdit` "Fitted to the recipe change").
**Why.** The owner's requests, Dec 29: MOs drawn over each other, and a run that began the evening before its MO was picked.
**Later stages.** `Job.wip_qty` counts against what's planned even when the stage was never started at a station or kiosk.

## AD-22 · Pace, S2K cuts and wrong recipes (2026-12)
**Pace.** A running MO's rest is planned at plan speed + (real − plan) × share, share = run time so far ÷ (run time so far + the rest at plan speed). It replaces the real speed alone, which carried a slow first hour across a week.
**S2K.** `scheduler.onhold.follow_s2k()` after each pull: where a stage's S2K quantity is below what's left to make here, the order's quantity drops by the difference, so what's on hold does. Only stages with a rest on hold; other orders keep the quantity they came in with.
**Recipes.** `recipes.names_another()` counts a base number shared by other filters as another's. A recipe learned only from an MO's own last run doesn't keep it on a machine when a scheduled MO is known to run on it. `unassigned.mismatched()` finds counts made on another filter's recipe; `ranFix` moves them.
**Unscheduling.** `autolink.unscheduled()`: taking a run off the board takes the MO off an unattended machine.
