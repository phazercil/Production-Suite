# Feature inventory

Where every part of the suite lives now, who changes it, where it's going, and what overlaps. This is the map for
the navigation work (Plant Calendar / Production Scheduler renames, grouped tabs, one home for each setting). Keep it
current when a page moves.

**The rule:** each thing has **one editor** (one model, one permission check). Other pages may show it read-only
and link to that editor.

Permissions are Admin › Permissions names. "Section" means the permission that opens that section (Open Quality and
so on); the Operator Kiosk, Scheduler, Schedule, Reports and Data Kiosk have no section permission.

## Top bar

| Group | Now | Proposed |
|---|---|---|
| Production | Operator Kiosk, Packaging Kiosk, Stations | same |
| Planning | Scheduler, Schedule | **Production Scheduler**, **Plant Calendar** |
| Oversight | Supervisor, Reports, Data Kiosk, Labor Budget | Supervisor, Reports, **Live Production Board**, Labor Budget |
| Quality | Quality | same, tabs grouped |
| Maintenance | Maintenance | same, tabs grouped |
| Admin | Admin | same |

Only the names change. The URLs (`/schedule/`, `/scheduler/`, `/data/`) and the permissions stay as they are.

## Overlaps: one thing, more than one editor

| # | What | Edited in now | One home | Notes |
|---|---|---|---|---|
| 1 | Machine name, rated speed, changeover minutes | Admin › Machines (`lineSet`, Machines permission); Scheduler › Lines & Shifts (`save_config`) | **Admin › Machines** | Scheduler keeps planning fields only: stage, shifts it runs, lunch run-through, planning scrap % and downtime %. Scheduler edits are only guarded when `SCHEDULER_REQUIRE_LEAD` is on, so today anyone on the plant network can rename a machine or change its rated speed there. |
| 2 | Shifts: times, days, breaks, lunch | Admin › Machine schedule (Day-to-day lists); Scheduler › Lines & Shifts; Schedule page (Change the schedule) | **Schedule page (Plant Calendar)** | Admin has authorized downtime (start-up, shut-down) and seasonal variants. Those move to the Plant Calendar first. |
| 3 | Pleats per filter and a part's speed | Quality › Filter catalog (PartSpec pleats, own speed); Scheduler › Parts (cost-sheet import: pleats, P/m); 3D viewer (pleats in the design) | Quality › Filter catalog for the suite's own values | The cost sheet is an import source, not an editor. To be settled: which one the Scheduler's run times use when they differ. |
| 4 | Maintenance lists (issue types, failure, cause and remedy codes, other equipment) | Admin › Maintenance lists | **Maintenance › Maintenance Setup** | Same records and permission (Day-to-day lists), new place. |
| 5 | Checklists | Admin › Checklists (QC/safety, shift PM, end of order, changeover, inkjet) | Production: changeover, inkjet, end of order. Maintenance: shift PM. Quality: QC/safety | Split by owner; same records. |
| 6 | People | Operator Kiosk › Team (names, PINs, roles, training); Admin › Permissions; Admin › Connections (Paycom, people import) | **Admin › People & access** | The kiosk Team page uses the same editor for shift leads. |
| 7 | QC check review | Kiosk › QC log; History builder | both (kept) | Floor approval vs correcting afterwards. Every change is kept in the history. |
| 8 | Close / reopen an MO | Kiosk › End order; Scheduler › Orders | both (kept) | Day-to-day actions, not settings. |
| 9 | Planned stop time | Kiosk › Schedule (extra breaks); Maintenance › Windows; History builder › Not scheduled to run | separate (kept) | Different jobs: a one-day break, maintenance, after the fact. |
| 10 | Connections and network | Admin; Suite Admin desktop program | both (kept) | The program is how you get back in if the network lock shuts you out. |

## Every page

### Production
| Feature | URL | App | Used by | Changes need |
|---|---|---|---|---|
| Run screen (order, goal, charts, controls) | `/operator/` (kiosk view `controls`) | hmi | operators | logged in; Supervisor override for some |
| Changeover, End order, Start/End shift | kiosk dialogs | hmi | operators | logged in |
| QC check, QC log | kiosk `qc-log` | hmi | operators, quality | Edit finished QC checks; Approve out-of-spec QC |
| Downtime reasons | kiosk `downtime` | hmi | operators | Any downtime reason for others' stops |
| Schedule (line queue, extra breaks) | kiosk `schedule` | hmi | operators, leads | Change the schedule |
| Part info, drawings, 3D model | kiosk `part-info` | hmi | operators | none |
| Instructions | kiosk `instructions` | hmi | operators | none |
| Maintenance requests | kiosk `maintenance` | hmi | operators | logged in |
| Team (people, PINs, training) | kiosk `team` | hmi | leads | Manage the team |
| Status of every line | kiosk `status` | hmi | leads | none |
| Packaging Kiosk, pallet tags | `/packaging/` | packkiosk | packers | section; Verify pallet tags |
| Stations (End Band, A&C, Glue Bead) | `/stations/` | hmi | station operators | section |

### Planning
| Feature | URL | App | Used by | Changes need |
|---|---|---|---|---|
| Board | `/scheduler/` | scheduler | planner | Change the schedule (only with `SCHEDULER_REQUIRE_LEAD`) |
| Lines & Shifts | `/scheduler/lines/` | scheduler | planner | as above. See overlaps 1 and 2. |
| Orders | `/scheduler/orders/` | scheduler | planner | as above; Close and reopen orders |
| Parts (cost sheet) | `/scheduler/parts/` | scheduler | planner | as above. See overlap 3. |
| S2K posting | `/scheduler/s2k/` | scheduler | planner | as above |
| Schedule (plant calendar, shifts by day) | `/schedule/` | plant (calview) | planner, leads | Change the schedule |

### Oversight
| Feature | URL | App | Used by | Changes need |
|---|---|---|---|---|
| Line status, Review & approve, Red flags, Timeline | `/supervisor/?tab=` | supervisor | supervisors | section; approving needs Correct history |
| Shift logs, QC checks, Downtime, Changeovers, MO runs (history) | `/supervisor/?tab=` | supervisor | supervisors | read only; Edit opens the History builder |
| History builder (one page per shift log) | `/supervisor/build/` | supervisor | supervisors | Correct history |
| Reports | `/reports/` | reports | managers | See operators' numbers |
| Data Kiosk (wall screen) | `/data/` | datakiosk | everyone | none |
| Labor Budget | `/labor/` | labor | managers | Open / Change the Labor Budget; See labor costs |

### Quality (proposed groups in brackets)
| Feature | URL | Used by | Changes need |
|---|---|---|---|
| Quality report [Performance] | `/quality/?tab=report` | quality | section; Quality settings for red-flag limits |
| SPC [Performance] | `?tab=spc` | quality | section |
| Traceability [Performance] | `?tab=trace` | quality | Quality settings for roll tags |
| QC checks: items, scrap reasons, issue list [Inspection setup] | `?tab=checks` | quality | Quality settings |
| Tolerances [Inspection setup] | `?tab=tol` | quality | Quality settings |
| Filter catalog: Parts & specs [Product & specs] | `?tab=parts` | quality | Quality settings |
| 3D viewer and part library, including Machine recipe [Product & specs] | `?tab=viewer` | quality, engineering | section (library edits) |
| Work instructions [Documentation] | `/instructions/` | quality, engineering | Write / Approve work instructions |

### Maintenance (proposed groups in brackets)
| Feature | URL `?tab=` | Changes need |
|---|---|---|
| Work orders, Board, Workload, Completed [Work management] | requests, board, workload, done | Work maintenance requests; Plan maintenance |
| PM schedule, PM history, Windows [Preventive maintenance] | pm, history, windows | PM schedule; Plan maintenance |
| Assets, Meters & readings, Calibration, Error log [Equipment] | assets, meters, calibration, errors | Assets, meters and calibration |
| Inventory, Parts by machine [Parts & inventory] | inventory, machines | Maintenance inventory |
| Procedures (repair guides) [Maintenance setup] | procedures | Work maintenance requests |
| Issue types and failure, cause and remedy codes [Maintenance setup] | now Admin › Maintenance lists | Day-to-day lists |
| Reliability [Reliability] | reliability | section |

### Admin (`/admin/`)
| Group | Tabs | Changes need | Proposed |
|---|---|---|---|
| Plant setup | Machines | Machines | stays: the one editor for machines |
| | Machine schedule | Day-to-day lists | moves to the Plant Calendar (overlap 2) |
| | Part data | Connections | rename **Part-data integrations** |
| | Downtime reasons, Rules | Day-to-day lists | stays |
| | Checklists | Day-to-day lists | split by owner (overlap 5) |
| | Maintenance lists | Day-to-day lists | moves to Maintenance › Maintenance Setup (overlap 4) |
| Integrations | Connections, Connector builder | Connections | stays |
| People & access | Permissions | Manage permissions | becomes **People & access** with the people editor (overlap 6) |
| Monitoring | Health, Sensors & alarms, Cameras, Audit log | Connections, Sensors, Cameras, Manage permissions | stays; Sensors and Cameras link to their full pages |
| Notifications | Alerts | Alerts | stays |
| System | Network, Updates, Backup | Network, Updates, Backup | stays |

## Order of work

One pull request at a time:
1. **This inventory**, plus one home for **Machines** (overlap 1) and **Shifts** (overlap 2), and the Plant Calendar / Production Scheduler / Live Production Board names.
2. **Maintenance:** grouped tabs, and Maintenance Setup (overlap 4).
3. **Checklists split by owner** (overlap 5).
4. **Quality and Supervisor grouped tabs.**
5. **People & access** (overlap 6).
6. **Ctrl+K across the suite**, building on Admin's search.

Still open: overlap 3 (which pleat count and speed the Scheduler uses), and whether maintenance repair guides
should become controlled work instructions.
