# Data lineage

How the important information moves through Production-Suite, from where it comes from to the screens and reports
that use it. Written from the code on main at 1.9.49 r70; "open PR" marks changes waiting to merge. Ownership is in
`docs/data-ownership.md`; known gaps are in `docs/data-audit-2026-12.md`.

## Filter data

```mermaid
flowchart LR
  V[3D viewer<br/>Quality › Filter catalog] -->|saves| L[(FilterModel3D.data)]
  A[(Asset database<br/>filter_3d row)] -->|refresh_from_db| D[(FilterModel3D.data.db)]
  L --> R[viewer.resolved<br/>row laid over design]
  D --> R
  R --> DM[viewer.dims]
  DM -->|pull_specs_3d / Refresh| PS[(PartSpec<br/>per part number)]
  CAT[Filter catalog panel<br/>Speed goal · Scheduling] -->|partSpeeds, every number| PS
  PS --> SPEC[plant.util.part_spec]
  SPEC --> QC[Kiosk QC · SPC]
  SPEC --> GOAL[hmi.filtergoal<br/>kiosk goal, Reports]
  SPEC --> SCH[scheduler rate_for<br/>pleats, open PR]
  DM --> LIB[plant.util.library_items<br/>open PR]
  LIB --> SCH
  CS[(CostItem<br/>cost sheet)] -.->|only with no library| SCH
```

| Step | Where | Notes |
|---|---|---|
| Design saved | `quality.viewer.part_set` | Records a design revision when sizes change (`record_revision`). |
| Asset database row | `quality.viewer.refresh_from_db` | Kept beside the design in `data["db"]`; a change is a design revision "asset database". |
| Resolved design | `quality.viewer.resolved` (open PR "QC sizes as the viewer") | The viewer's merge rules (`__fvMerge`) on the server; before it, `dims()` ignored the row. |
| Sizes | `quality.viewer.dims` | Unknown or still-flagged values are `None`, never a default. |
| QC spec copy | `hmi.commands.parts.pull_specs_3d` | Library values replace the copy; values the library lacks keep what was typed. |
| Part number lookup | `plant.models.part_key`; `quality.viewer.find` | 1MG/2MG prefixes share the MG spec. |
| Pleats for planning | `scheduler.engine.spec_pleats` (open PR) | The filter's own count (`plant.specs`) first, then the parts list, then the MO: the same order the kiosk uses. |

Historical snapshot: **none**. A QC check keeps its measurements and verdict (`QCCheck.values`, `passed`, `fails`), not
the target or tolerance it was judged against. A shift log keeps the counts, not the pleat count or speed goal its goal
used. Reports worked out again later use today's specs. See audit finding H1.

## Machine data

```mermaid
flowchart LR
  PLC[PLC / data Pi] -->|push, URL, Influx, DB table| F[hmi.machinedata<br/>feed]
  F --> T[hmi.ticker<br/>every minute]
  T --> P[(PpmReading<br/>one row a minute)]
  T --> S[(ShiftRun<br/>count, state)]
  T --> DT[(Downtime)]
  P --> REP[reports.engine]
  P --> SUP[supervisor timeline / builder]
  P --> KIO[kiosk charts]
  S --> REP
```

Minutes with no reading are not running time: Reports list them (`missing_data`), and the kiosk pauses counts and
downtime while the feed is stale. A supervisor's correction goes through `supervisor.edit` / `supervisor.build` and is
recorded in `HistoryEdit` with who, when, why and the values before.

## Orders

| Source | Path | Kept in |
|---|---|---|
| S2K (where connected) | `hmi.integrations` → `orders_people.s2k_rows` → `plant.mofamily.upsert` | `MO` |
| Workbook import | `scheduler.imports.orders` → `mofamily.upsert` | `MO` |
| Typed on the Scheduler | `scheduler.views` | `MO` |
| Counts back to S2K | Supervisor › S2K posting | S2K |

`mofamily.upsert` is the one path that matches an imported row to an existing order.

## People

Paycom (`apply_paycom`) and the people list (`apply_people`) add and update `Person`; roles, PINs and permissions are
the suite's own (Team page, Admin › Permissions).

## Shifts and calendar

The Plant Calendar edits `Shift`, `ShiftBreak` and day overrides; `engine.planned_windows` is the one lookup for planned
time. The Labor Budget plans crews and can suggest shifts (`labor.sync`). `labor.sync.master_on()` describes the Labor
Budget as master of lines and shifts, but nothing outside its test calls it (audit finding L1).

## OEE

Worked out in four places with different inputs (audit finding D1):

| Where | Availability | Performance | Quality |
|---|---|---|---|
| `reports.engine.oee_parts` (Reports, digest) | Running time against planned time (else observed uptime) | Throughput against the goal, else speed against rated | Good of made |
| `hmi.logoee.for_logs` (History, Supervisor lists) | The log's uptime | Average speed against the machine's rated speed | Good of made |
| `datakiosk.screen` (wall screen) | The shift's uptime | Throughput, else speed against the filter's own speed | MO's good of produced |
| `scheduler.runhist` (planning from past runs) | Running minutes of observed minutes | Average speed against the machine's rated speed | Good of made |
