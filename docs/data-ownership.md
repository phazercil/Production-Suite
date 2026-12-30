# Data ownership

Who owns each important piece of information in Production-Suite: where it's edited, where it's kept, and who reads it.
Written from the code on main at 1.9.49 r70 (December 2026). "Open PR" marks changes waiting to merge.

Rule: **one owner, one place to edit, one lookup.** Every other screen reads it. An import or an outside system
changes it only through its owner's own path (see `docs/engineering-checklist.md`).

## Filters (products)

| Information | Owner (where it's edited) | Kept in | Shared lookup | Read by |
|---|---|---|---|---|
| Filter design: pleats, pitch, media width, pleat height, bands, foam, materials, glue, info sheet | Quality › Filter catalog / 3D viewer | `FilterModel3D.data` (+ `data["db"]`, the asset database's row) | `quality.viewer.resolved()` → `dims()` | QC specs (`plant.specs`), Filter catalog, scheduler parts, work-instruction values |
| Customer / OE numbers of a filter | 3D viewer information sheet (`info.cust`) | `FilterModel3D.data["info"]["cust"]` (comma list) | `hmi.commands.parts.filter_numbers()`, `quality.viewer.find()` | Catalog, scheduler parts, spec keys (`plant.specs.numbers`) |
| Part number normal form (1MG/2MG → MG) | Code | `plant.models.part_key()` | `part_key()` | Everything keyed by part |
| QC specification (the sizes QC checks against) | The filter's 3D design, read live (no copy); a size typed for the filter is used only where its design has none. A part with no 3D design yet keeps typed sizes (Filter catalog › Parts with no 3D design yet). With Admin › Part data set to the asset database, its copy on the filter comes first. On a machine, the length, width and side band height are the filter's as it leaves that machine's stage (3D viewer › Production stages, `config.stages`; `part_spec(stage=…)`); a check keeps the stage it was judged at (`values["sizesAt"]`, `qc.check_spec`). | `FilterModel3D.data` + `FilterModel3D.spec` (`typed`, `db`) | `plant.util.part_spec()` → `plant.specs` | Kiosk QC, Reports, filter goal, SPC, scheduler pleats (open PR) |
| QC tolerances | Information sheet tolerances, else Quality › Tolerances, else the part's Tol ± (documented order) | `FilterModel3D` info sheet / `PlantSettings.settings` / `FilterModel3D.spec["tol"]` (the old Tol ±: no editor, cleared in the Filter catalog) | `hmi.qc.tol_for()` | QC judging, SPC |
| Speed goal per filter, every line and per machine | Quality › Filter catalog (only editor after open PR "one speed editor") | `PartSpec.speed`, `PartSpec.extra["speedBy"]` (machine **name** keys), written under every number of the filter | `plant.util.own_speed()`; scheduler `own_speed()` (30 s cache) | Kiosk goal, Reports, scheduler |
| Scheduling values: pieces, Stage 2/3 rates, mask (open PR) | Quality › Filter catalog › Scheduling | `PartSpec.extra["plan"]` | `plant.util.library_items()` | Scheduler |
| Cost sheet (legacy parts list) | Planning › Scheduler › Parts import | `CostItem` | `plant.util.Catalog` (only when the library is empty, after open PR) | Scheduler, Labor Budget line rates |
| Recipe ↔ filter | Machine data (the PLC) and Admin recipe table | `hmi.recipes` (settings) | `hmi.recipes.part_for_recipe()`, `recipe_for()`, `runs_on()`; when it changed: `recipe_changes()` | Kiosk, History builder, changeover |
| Filter an order is for, when several share its AQ number | Planner (Scheduler); no HP at the end = Particulate | `MO.part` (`ordered_part` keeps S2K's) | `plant.mofamily.pick_filter()`, `pick_by_name()` | Every screen of the order |

## Machines and time

| Information | Owner | Kept in | Shared lookup | Read by |
|---|---|---|---|---|
| Machine identity, name, stage, rated speed, unit, in service | Maintenance › Machines | `Machine` | `engine.line_of()`, `Machine.kiosk_q()` | Everything |
| Machine name used as a key in other records | Same | Strings in 36 fields (`RENAMED`, `RENAMED_ONCE`, `RENAMED_LISTS` in `hmi/engine.py`), plus `PlantSettings.config` maps, `PartSpec.extra["speedBy"]` | `engine.rename_machine_records()` (coverage test: `tests/test_rename_machine.py`) | Everything |
| Machine parameters (values, limits) | Maintenance › Machine parameters | `PlantSettings.config["machineParams"]` by machine name | `hmi.machineparams` (`for_filter()`: with the changeover instruction's, which win) | Kiosk run screen and Part Info, work instructions |
| Live machine values, counts, recipe, alarms | Machine data feeds (Admin › Connections) | `PpmReading`, feed cache | `hmi.machinedata`, `hmi.ticker` | Kiosk, Reports, Supervisor |
| Shifts, breaks, holidays | Planning › Plant Calendar | `Shift`, `ShiftBreak`, day overrides | `engine.planned_windows()`, `hmi.engine` window helpers | Kiosk, Reports, scheduler calendar |
| Crew and wages | Labor Budget | `LaborPlan` | `labor.sync` | Labor Budget, scheduler (crew) |
| A budget line's hourly production rate (what the plan intends to make) | Labor Budget › Manufacturing Lines | `LaborPlan.data["lines"][].hourlyRate` | — (the suite's speed for the machine is kept beside it as `suiteRate` / `rateBasis`, shown, never written over it) | Labor Budget totals and Labor $ / unit |
| Where a run is on the board (line, requested start, split) | Planning › Scheduler board (and the kiosk, when an MO is run on another line) | `scheduler.Job` | `scheduler.engine.compute(load_world())`; its version: `scheduler.changes.version()` | Board, kiosk queue and Schedule page, Stations |
| Record of schedule changes | Nobody: written by `scheduler.changes.recording()` around every change, never edited | `scheduler.ScheduleChange` (`sched_change`) | `scheduler.changes.recent()` | Scheduler › Changes |
| What is wrong with the plan (errors, warnings, information) | Worked out, not stored | — | `scheduler.conflicts.conflicts(world, sch)` | Board, Preview, kiosk Schedule page |
| Which stages an order still needs, and where each stands | Worked out, not stored | — | `scheduler.stagetags.tags()` | Scheduler order cards |
| How much belt one filter takes on an mm/s line | Maintenance › Machines (width or length); the gap: Admin › Connections › Machine data (maximum gap); the size: Filter catalog | `Machine.travel_side`, `Machine.feed_src["belt"]["maxGap"]`, optional fixed `Machine.mm_per_part` | `plant.units.mm_per_part()` | Scheduler, throughput, counts from speed, Labor Budget note |
| Which stage an S2K MO is for | Its part number (1MG… Stage 1, 2MG… end bands, MG… the finished part) | `MO.stage`, `MO.parent` | `plant.mofamily.stage_of()`, `group()`, `classify_on_file()` | Scheduler orders, S2K posting, `part_spec()` (sizes at that stage) |
| Which screw and helix set a filter needs | 3D viewer information sheet (Screw #, Helix #) | `FilterModel3D.data["info"]["screw"]`, `["helix"]` | `scheduler.tooling.needs()` | Scheduler tooling check, run tooltips |
| How many of each tooling set there are | Planning › Scheduler › Lines & Shifts › Tooling sets | `PlantSettings.planner["toolSets"]` | `load_world()["cfg"]["toolSets"]` | `scheduler.tooling.conflicts()` |
| Asset tree, numbers, settings by filter | Maintenance › Assets | `Asset`; settings in `PlantSettings.config["assetSettings"]` (open PR) | `maintenance.assets`, `maintenance.assetsettings` | Maintenance, work instructions |

## Orders, people, production

| Information | Owner | Kept in | Shared lookup | Read by |
|---|---|---|---|---|
| Orders (MO number, part, qty, due) | S2K where connected; else workbook import or the Scheduler's order form | `MO` | `plant.mofamily.upsert()` | Scheduler, kiosk, Reports |
| What was made (counts) | Machine counter; operator and supervisor corrections | `ShiftRun.count`, `MoRun`, `MO.produced` | `hmi.engine`, `supervisor.build` | Reports, S2K posting |
| Pi dropouts (when a line's logger stopped), and what's loaded from its file | `<LINE>_run_seconds` in the report table; the Pi's CSV | `MachineError` source "dropout" (not an error: `machineerrors.HIDDEN`); the values: `PpmReading`, only in minutes with none | `hmi.dropouts`, commands `dropImport`, `dropIgnore` | Supervisor › Pi dropouts, Line status |
| What was made with no MO | Machine minute readings no MO run or log has | not stored; assigned: `MoRun` + `MO.produced` + `HistoryEdit` | `scheduler.unassigned.stretches()`, command `ranAssign` | Scheduler › Ran without an MO |
| Corrections to history | Supervisor › History builder / edits | `HistoryEdit` (who, when, why, before/after) | `supervisor.edit` | Reports |
| People, PINs, roles | Paycom import (identity), Team page (roles, PINs) | `Person` | `apply_paycom()`, `apply_people()` | Everything |
| Permissions | Admin › Permissions | `PlantSettings` | `plant.perms.can()` | Everything |
| Roll / lot traceability | Kiosk roll tags | `RollTag` | `hmi.trace` | Quality traceability |
| QC results | Kiosk QC | `QCCheck` (measurements, verdict, fails) | `hmi.qc` | Quality, SPC, Reports |
| Spare parts and stock | Maintenance › Parts | `InventoryItem`, `InventoryMove` | `maintenance.parts` | Maintenance |
| Scrap by reason | Kiosk QC checks (every 30 min); History builder (Machine operator log, MO run corrections) | `QCCheck.values["scrapBy"]`; `MoRun.scrap_by` when entered with the run | `hmi.scrapby.of_run()`, `total()` (a run's own replaces its checks') | Quality report, History builder |
| Stops and error codes of a maintenance request | Kiosk Call maintenance | `Downtime.ticket`, `Ticket.codes`, `Ticket.stop_from` | `hmi.ticketstops`, `maintenance.cmms.ticket_down()` | Maintenance requests, Error log |
| Parts that fix a machine error code | Maintenance › Error log, the code's page | `maintenance.ErrorPart` (code, machine or any, part, how many) | `maintenance.errorlog.parts_for()` | Error log, kiosk Downtime screen |
| Values recorded at work instruction steps (measurement, yes/no, serial/lot, sign-off) | Kiosk, at the step | `instructions.Capture` (with the limits as they were, line, shift, MO, part, who) | `instructions.capture` | Work instruction page, changeover steps |
| Skills and certifications | Quality › Work instructions › Skills | `instructions.Skill`, `PersonSkill` (revoked rows kept); skills an instruction needs in `Instruction.extra["skills"]` | `instructions.skills.held()`, `missing()` | Kiosk warnings, rule `skillsBlock` |
| Troubleshooting guide and its use | Quality › Work instructions › Troubleshooting guide; the kiosk's Troubleshoot | `instructions.TsNode` (tree), `TsRun` (path taken, outcome, request or issue made) | `instructions.troubleshoot` | Kiosk, guide editor |
| Work instruction second language | Admin › Rules › Screens (setting `wiLang`); the text typed per step | `Revision.steps[*]["tr"]` | `instructions.translate` | Kiosk |

## Calculated, not kept

| Figure | Where it's worked out | Note |
|---|---|---|
| OEE, availability, performance, quality | **Four places**: `reports.engine.oee_parts`, `hmi.logoee.for_logs`, `datakiosk.screen`, `scheduler.runhist` | Not the same formula: see the audit, finding D1 |
| Filter goal (how many should have been made) | `hmi.filtergoal` | Kiosk and Reports share it |
| Run time of an order | `scheduler.engine.rate_for` | Pleats and speed from the shared lookups (open PR) |
| Missing machine data | `reports.engine.missing_data` | |
