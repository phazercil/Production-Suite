## What's new in 1.9.92

**Hide old records** (Supervisor › Rules › Old records). Pick a day, and records from before it are left out of the shift logs, History builder, reports, quality, S2K posting, machine errors, and the averages the Scheduler and targets use. Pages say when something is hidden. Nothing is deleted: clear the date and everything is back. Quality › Trace still finds older MOs, rolls and pallets, and an order's made count stays as it is.

**Reports: any dates.** Pick From and To and press Show. The chart goes by day up to 5 weeks, by week up to half a year, then by month. The arrows move by the same number of days, and the CSV follows.

**A machine that was switched off isn't "missing data".** Where a shift log says the machine sent no data, and on Pi dropouts, there are two more choices: "Log it as downtime" with a reason (No operator, for one), or Ignore with why. Either one clears the warning on the log and the ⚠ in Reports. Downtime is added for the missing minutes only, breaks left out. Ignore logs nothing, and the time still counts as not running.

**Schedule Board viewer** (Scheduler › Board viewer, `/scheduler/viewer/`). The board by itself, for a TV or a kiosk: no menus, no orders list, and nothing on it can be changed. It keeps to the current time and refreshes every minute. Scroll it to look around; it goes back to now after two minutes. Add `?scale=day` to open on today instead of the week. It needs no login.

**Time gained or lost is under the "ran" blocks on the board**, so it isn't cut off on narrow ones. When two are close together the second goes on a line below. If there's still no room, hover over the block to see it.

**A shift log shows what was made with no MO.** It's under MO runs and counts, with the recipe, how many and when, and a box to give it to an MO. The On MO runs figure says how many have none.

**OEE and scrap rate on the shift log page**, worked out the same way as on the Shift logs list.

## What's new in 1.9.91

**Pi dropouts** (Supervisor › Pi dropouts). A line whose Pi sends nothing for 2 minutes is listed with when it stopped, when it came back and how long it was. The limit is in Supervisor › Rules. Each line is watched by itself. If all of them stop together, the page points at aps.dev or the network. If Tone's or Salvatore's inkjet keeps counting, it says the machine is probably off. The Line status page shows a notice while one is down.

- **Once the line is back**, each dropout has two commands with Copy buttons: "Get the missing values", and "See everything from this dropout" with its times filled in (5 minutes added at each end).
- **Import CSV** loads the file the Pi makes. Only minutes with no data are filled in, so loading a file twice adds nothing. Each value goes to the shift it was read in, and that shift's units, uptime, downtime and MO runs are worked out again. A shift that has no log gets one. The page lists how many rows went to each shift.
- **Filters aren't counted twice.** When a line comes back, its counter's whole jump is counted in the first minute. Importing moves those filters to the minutes they were made in.
- **Ignore**, with a reason, for a machine that was switched off. Its shift log no longer asks for that time.
- The Pis kept no record before 12:52 pm on 12/30/2026, so earlier dropouts can't be recovered this way.

**The Filters made chart in Reports is easier to read.** Each bar has its number on top and its uptime written underneath, so nothing needs hovering.

## What's new in 1.9.90

**Unscheduling an end-band run that's partly made keeps its count.** Taking one off the board threw away what the machine or station had made, so the whole order came back as still to make. The same went for Arts & Crafts and Glue Bead. Now what's made stays, and the rest goes to Orders › On hold. Put back on the board, or scheduled again, it makes only the rest. If all of it was made, the stage is completed.

**Crop to recipe has an answer when the run already ends at the recipe change.** It said there was nothing to crop to. Now it asks what to do with the rest: next on the line, or off the board for now.

**Already made.** Each order card that isn't on the board has a new button for a stage that ran before. Enter how many were made and they count on the order, with no run added to the schedule. If that's all of them, the stage is finished. If it's fewer, the rest of a Stage 1 stays to be scheduled, and the rest of a later stage goes on hold. Undo is offered right after. It doesn't add a run to the machine's history or to any shift's count.

**Orders by part.** The "Toggle By Part/Stage" button above the order list switches between a list for each stage and one card for each order. That card has a line for every stage with its MO, quantity and where it is. Drag it onto any line: the line decides which stage goes on the board. Click a stage to open it, or use its buttons to schedule it, split it or mark it as already made. The Scheduler remembers which way you left it.

**S2K posting: pick what to mark.** Tick one entry, a whole MO or everything shown, then Mark as posted. Only what's ticked is marked. There's a search box (MO, part or line) that the CSV follows, and Toggle By Part/Stage puts each order's stages together or lists by stage.

**History builder**
- **The right MO number.** Pleating shows its Stage 1 S2K MO (315522, 1MG3047) instead of the finished part's (315523, MG3047), and end bands show their 2MG one. The shift report and Reports do the same. Type any of an order's numbers: they're kept as one order, so its counts still add up.
- **MO and Part boxes open a list as you type.** The MOs open at that time, the ones for the row's recipe first, and the Filter catalog's filters on that recipe. Picking an MO fills in its part.
- **Another operator took over.** Split a row at a time (change its To, press Split), or split a log that's already saved with "Another operator took over". Each person gets their own units, uptime and stops.
- **A saved run or stop can be split right on the page.** It was behind a small link before.
- **Saving one box no longer wipes what's typed in the others.** It comes back outlined, and leaving the page asks first.
- **No machine data for part of a shift.** The page says how much is missing instead of showing 0% uptime. "Fill in the missing time" works it out from the log's MO runs and stops, and the history says so.
- **No operator / Planned shutdown** buttons on a log where nothing was made. No operator makes the whole shift unplanned downtime with that reason. Planned shutdown marks it as not scheduled to run.
- **A stop counts in full when the machine was switched off.** A 480 minute stop showed as 42 min of downtime, because only the minutes the machine sent were counted.
- **The shift's graphs are on the log's page**, above the operator log: speed against the rated speed with the stops and recipe changes, and filters made against the goal.
- Logs open faster.

**Reports count changeovers**, by line, shift and operator, with a table by machine and shift, and in the CSV. Each counts once, on the shift it finished in.

**A changeover that runs over a shift change is Changeover on both shifts.** When the recipe changed with nobody at the kiosk, the part before the shift change was left as "Not entered", and so was the rest.

**The totals at the top of each stage show what really ran.** They read "8.4k / 28k": what the machines counted, of that plus what's still planned for that day. Day view shows it by the hour. Every filter counted is in it, with an MO or without.

- An order whose rest is on hold says so on its card ("1,099 on hold"), with a button to put it back on the board. It's in the Not on board list too, so a search there finds it.
- **S2K posting listed an end-band order twice** when it was run and completed at the kiosk: once as its MO run and again as "End bands". Its count shows once now. If both were already marked as posted, a correction for the extra shows, to take back out of S2K. A stage marked as already made isn't listed to post.
- "Behind" on a running MO no longer counts a closed night as run time. A log left open overnight with a few filters on it added all its hours. Now off shift only the minutes the machine made something count, and time recorded twice counts once.
- Dragging the MO a machine is running now back to an earlier time says why it stays at now: what's left can only be made from here, and what it made is the blocks behind it. What the machine made on its recipe before the MO was on it is given to it right then.
- A red stage tag says what to do when no MO was found for that stage.
- A later stage that's finished no longer counts the order as "need scheduling".
- What's on hold for an end-band order no longer shows in the kiosk's Up next or at the station.
- What's made after an end-band rest is put back comes off that rest.

## What's new in 1.9.89

**"MO import skipped 1 rows" no longer fills Server errors.** The S2K pull runs every few minutes and logged the same row each time, with a message to the planner each time too, which pushed real messages off the list.
- An MO closed here that S2K still lists isn't an error, and neither is one with nothing left to make. Both are left out quietly. Admin › Overview › Connections names them beside S2K ("closed here, still open in S2K: 306556-003").
- A row that really is wrong (no item, no usable quantity) is logged once, with its MO number and what's wrong. It's logged again only when the bad rows change.

**Scheduler: nothing planned sits on top of what really ran.** A machine makes one thing at a time.
- A run left in the past only takes time nothing else had. Dropped on something that ran, it goes to the next free time after it, and the board says so.
- When other MOs really ran through all of a run's planned time, it didn't run then, so it goes after what's planned next. Two runs left in the past don't overlap either.

**Crop to recipe.** On a run planned in the past (point at it, or click it), pick the two recipe changes it ran between. What the machine made then, that no other MO has, becomes that MO's run. The rest of the order goes next on the line, or off the board until you want it.

**Runs snap to recipe changes.** Dragging a run near a recipe line starts it exactly there.

**An MO gets what ran just before it on its recipe, by itself.** When a machine changed to an MO's recipe on an earlier shift and ran with no MO, those filters go to that MO once it's picked there. Its run on the board then starts at the recipe change.
- Only when the recipe is known to be that MO's filter's and nothing else ran in between. It looks back 3 days, and the planner is told each time.
- What was left out on the MO's own shift isn't touched: the operator was asked about it then.
- Delete the run in Supervisor and it isn't added again. To turn it off: Supervisor › Rules › Give an MO what ran just before it on its recipe.

**The board goes by part number.** Blocks, order cards, what ran, due dates and windows show the part number first with its AQ number small after it, MG4128 (AQ1290), then the MO. An order placed by AQ number shows AQ1290 (Particulate). The search finds MO, part and AQ numbers.

**A small run never disappears.** One too short for its label was drawn empty, so it looked as if it wasn't scheduled. It now shows its part number up its side, in front of the block after it.

**An MO taken off the schedule stays off.** On a machine running it with nobody logged in, the next filter counted put it back. Now the machine lets go of it too, and it keeps only what it made on its own recipe. With an operator logged in on a later-stage machine, the board says to end the order at the kiosk first.
- An MO on a machine that's running another filter's recipe is let go when the recipe is an AQ number several filters share too (MG4107HP on AQ1251). The scheduled MO for that recipe takes over.

**A slow start no longer pushes the finish out by days.** The rest of a running MO was planned at its real speed after 20 minutes. Now the real speed counts for as much of the plan as the share of the run that's behind it: an hour into a 30 hour run it hardly moves the finish, halfway through it counts for half. Point at the block to see both speeds and what it's planned at.

**S2K's smaller quantity comes off what's on hold.** When S2K has less open for an order than the suite has left to make, the difference comes off the rest that's on hold. If that uses up what's on hold, the split goes and part 1 makes what's left. A higher quantity changes nothing. The planner is told each time.

**The board stays where you scrolled it.** Near the end of what's loaded it loads more, and when that finished it went back to where it had been. It no longer does.

**Drag near either end of the board to scroll it.** The closer to the edge, the faster.

**Ran without an MO lists more.**
- What was counted to an MO while the machine was on another filter's recipe. Assign moves that part of the count, with its QC checks, scrap, stops and roll tags, to the right MO.
- What's waiting for the next MO to be picked at the kiosk, to look at only.
- Supervisor › MO runs shows the same list, for the last 14 days.
- **Clear** takes a run by filter number (NOMO-…) off the list without an MO. Its records stay in the history and it counts to no order.

**Previous and Next on a shift log in the History builder.** They go by time, within the line and Needs you picked in the list, and say which log each one is. The way back keeps the list's filters.

**Click a finished run on the board to see it**: when, how many, scrap and reasons, operator, recipe, downtime, QC checks, the whole order, and every other run of the MO. With permission to correct history there's a button to correct it.

- Recipe lines no longer get in the way of clicking or dragging a run under them.
- What's on hold for a later-stage MO no longer counts what its machine has made.

## What's new in 1.9.88

**The Scheduler's piece totals no longer flicker.** Clicking All, Not on board or On the board made the totals under the lines and stages jump to another number for a moment, then back. The other number was the total for everything loaded, off screen included. The totals now show the part on screen from the start. Nothing about the schedule itself changed.

**Ran without an MO, on the Scheduler board.** A new button above the board lists what each machine made with no MO on it: the recipe, when, and how many. Type the MO and press Assign.
- The run shows on the board as what ran, and in Reports and Supervisor. Its count, and any QC checks, scrap, stops and roll tags from that time, go to the MO, so what's left to make drops to match.
- Open orders for that recipe's filter are offered. If the recipe is another filter's, it asks first.
- What the machine is making right now can be assigned too. The line runs that MO from then on.
- A run from before the day S2K first sent the MO is kept as history only. S2K's quantity was already what was left after it.
- Filters held after a recipe change, waiting for the next MO at the kiosk, aren't listed, so they can't be counted twice.
- Runs entered at the kiosk by filter number, or under an MO number S2K doesn't have, are listed here as well as in Supervisor › MO runs.

**A line on the board where each machine changed recipe**, with the recipe's name. Point at it for the time.

**Plan a run by its start or its end.** The window has a choice of Requested start or Requested end. The one you pick is yours to set, and the other shows what it works out to. Place start on the board and Place end on the board close the window and show a line under the pointer ("Place end here"). Click, and the window opens again with that time and line filled in, to check and save. The line catches on a recipe change when it's close.

**A run the line went past stays where it was planned.** It used to jump to after whatever the machine was running, as if it hadn't run at all. Now it stays in place, striped, with how many it still has to make, and nothing after it waits for it. Point at it or click it to choose:
- **Move it forward** puts it next after the MO the machine is running.
- **Give it what ran** opens Ran without an MO for that line and that MO. What ran comes off what's left, and a run with nothing left leaves the board.
- "Went past" means it was planned to start before the MO running there now began. A run planned after that one is only waiting, and still moves with the line.
- A button above the board counts these runs and shows only them. They are a warning in the errors and warnings list.
- The kiosk no longer shows them as the next MO. They're at the end of the line's list, so an operator can still pick one.
- You can drag a run back to before the running MO, and it stays there.

**AQ numbers without HP at the end are Particulate.** When several filters share an AQ number, an order without HP gets the Particulate one by itself. Open orders already on file get it with this update, except those running now. A filter you picked by hand stays. It still asks when none, or more than one, of the filters is Particulate.

## What's new in 1.9.87

**Changeover steps come only from approved work instructions.** The old Changeover steps list isn't used anywhere any more. Write the steps in Quality › Work instructions, kind Changeover (or Inkjet change, Same-recipe changeover, End of order).
- An earlier update turned each old list into a work instruction ("Changeover checklist"). When it fitted as well as one you wrote, the lower number won, so the old list could show instead of yours. Now one a person wrote always comes first. A converted list only counts as written by a person once someone revises it.
- With nothing approved for the machine and filter, the kiosk says so and there are no steps to tick.

**The changeover instruction's settings show beside the filter.** The run screen (under the current order) and Part Info list the parameters of the instruction for that filter on that machine: target, range and what the machine reads now, marked when it's outside the range. Tap the instruction's number to open it. The machine's own parameters (Maintenance › Machine parameters) follow in the same table; where both have a name, the instruction's is used. A value the filter doesn't have on file shows as "not on file".
- A target typed as a fraction, like a 24/32 helix, shows as typed. It used to be worked out as a sum (0.75), on the changeover screen too.

**The kiosk asks when an MO doesn't match the recipe loaded.** At the start of a shift, in Pick MO, in Wrong MO? Change it and at the end of a changeover: "Salvatore is on recipe AQ1126HP, but MO 315963 is MG4107HP. Is this the right MO?" Saying yes goes on, and it's logged. It asks when the recipe is another filter in the catalog, or isn't the Recipe set for the MO's filter. A recipe the filter last ran on isn't questioned.

**The next changeover's tooling always shows on the kiosk.** It only showed when the changeover was planned within 24 hours. When several filters share the order's number (AQ1251) and nobody has picked which one it is in the Scheduler, the kiosk says so and names them, instead of saying no tooling is listed.

**With nobody logged in, the next MO takes over as soon as its recipe is loaded.** It used to wait until the machine ran again, so during the changeover the kiosk still showed the MO before. Now it switches after two minutes on the new recipe, running or stopped, from the time the recipe changed. A recipe that's loaded and changed back before anything is made leaves no MO run behind.

**Screens reconnect by themselves.** A tablet or phone that slept, or moved to another access point, could stay on "Server offline" until someone refreshed the page: it was waiting for an answer that never came. It now gives up after 10 seconds and asks again, and asks at once when the screen wakes or the network is back. Parts of the page that didn't load meanwhile load then.

**Faster kiosk pages.**
- **The inkjet's values** are looked for in the newest rows of the report table only. A value an inkjet never sends (Salvatore has no prints_as) made the database read the whole table when it has no index on the source column, every 30 seconds and while pages waited. It could also hold up the machine readings. On a 12 million row copy this went from 4 seconds to 0.04.
- **The run screen** looked the filter up again for every minute of the shift, so it got slower as the shift went on. It's looked up once now.

- No database change in this update.

## What's new in 1.9.86

**The kiosk fits an iPad, upright and sideways.** The buttons along the bottom no longer run into each other (two rows of five when the iPad is upright). The menu is an icon with its name under it, so the page gets more room. What needs doing (QC check due, instructions to read) has its own line in the header. Times are no longer cut off. On Downtime each stop shows its errors, reason and notes with room to use them. Part Info shows the filter and its dimensions without a tall empty box, and its hint is for fingers, not a mouse.

**A supervisor confirms an inkjet that doesn't match the filter.** The operator can't tap Verified any more: **Confirm - Supervisor** asks for a supervisor's PIN. It's logged with the supervisor's and the operator's name. Fixing it at the printer still clears the check by itself.

**With nobody logged in, an MO that isn't what the machine is running is taken off it.** When the machine is on another filter's recipe and nothing scheduled on the line uses it, the MO comes off. It keeps what it made before the recipe changed and stays on the schedule. What's made meanwhile counts for the shift, and goes to the right MO once it's scheduled or picked. This needs the recipe to be a filter in the catalog, or a Recipe set for the MO's filter; an unknown recipe name changes nothing.

**An MO picked by hand can start when its recipe was loaded.**
- At a changeover, when the machine was already on another filter's recipe before End order, the kiosk asks: start the new MO at that time and count what was made since to it?
- **Wrong MO? Change it** offers "Since the machine changed to recipe … at …" first.
- **Pick MO** shows since when the machine has been on its recipe and how many it made.

**An operator who doesn't log out is logged out 5 minutes after the shift change.** It's noted on their shift and in the audit log, and their screen signs out. The line has no operator from the shift change until someone starts their shift. Tapping "Yes, I'm staying" keeps them on. Change the minutes, or turn it off with 0, in Supervisor › Rules › Downtime: Log an operator out after the shift change.

- Starting a shift on a line with no MO no longer gives the new MO filters that an earlier MO in the same shift already has.
- No database change in this update.

## What's new in 1.9.85

**The changeover button is always in view on the kiosk.** It was at the very end of the Up next column, below the charts, so operators had to scroll down the whole page to find it. It now stays just above the bottom row of buttons, with Pick MO beside it when no order is loaded, and reads **End order: changeover** (it only said End order). On a phone it's at the top of the page. As before, it shows once the operator has started the shift, not from logging in alone.

**Wrong MO? Change it.** A button next to the current order on the kiosk changes the MO a line is running to another one, with no changeover. Pick or type the right MO, say whether all of the filters made belong to it or only the last ones, and why. The count, QC checks, scrap, stops and roll tags move to it.
- The first MO stays open on the schedule. The new one goes on this line in the Scheduler.
- Any operator running the line can do it. An MO scheduled on another line needs the Supervisor button.
- The change is kept with the old and new MO, who, when and why, and the planners get a notice.
- Only this shift's log changes. Pallet tags already printed aren't changed: the kiosk says how many to void and print again.

**End order no longer wipes the form when something is missing.** With Media rolls used left blank, the screen cleared the ticks a moment later, along with the message saying what was missing. Now everything typed and ticked stays, and the message stays in view at the bottom of the form. The same goes for every other kiosk form.

**A changeover is no longer held up by a counter nobody can clear.** The changeover waited for the parts counter to read 0 even on lines whose counter is the machine's lifetime total, so it had to be force ended. A count read from a tag named lifetime (SALV_lifetime_count) is now treated as one, with no clear-the-counter step. For any other counter that can't be cleared, set **The counter value is** to A lifetime total in Admin › Integrations › Connections, under Machine data.

**The inkjet set-up button uses the line's own tags.** In Maintenance › Machines › Inkjet it offered the line's S2K code (STAGE1_inkjet_…), which several lines share. It now takes the tag from the line's machine wiring (SALV_ppm gives SALV_inkjet_…), with the same table and columns, and only shows when that inkjet has sent data. Lines already set up aren't changed.

- No database change in this update.

## What's new in 1.9.84

**The inkjet is matched to the order the way your labels are printed:** the number without the letters in front, and the letters at the end exactly. 3047 is MG3047, 1247C is AQ1247C, 4062HP is MG4062HP. 1247 is never taken for AQ1247C, nor 1247C for AQ1247. The full number (MG4062HP) still matches too.
- **Dividing the count:** the minute the inkjet changes to the next order's number is now recognized. Before, it looked for the number with its letters in front, so on these labels it never matched and the tap on changeover decided.
- **The kiosk's inkjet check:** a job name that is a part number but not this order's (1247 while running AQ1247C) is now flagged, even when the filter has no Print job name set in the 3D viewer. A Print job name set with its letters (AQ1247C) accepts 1247C.
- A number followed by one or two loose letters (1247 C) isn't taken as a match for 1247, because the letters could be its ending.
**Operators only see what the filter has.** When a feature is switched off in a filter's 3D design (side bands, end bands, pull tab, glue beads, inkjet, foam, scoring, fold-over), its values no longer show on Part Info and aren't used anywhere for that filter. They stay in the design, so switching the feature back on brings them back.

**QC checks follow the filter too.** Measurements of a feature the filter doesn't have aren't asked: no side band heights on a filter with no side bands, for example. For your own checks, and Glue and Cut, pick which filters they're for in Quality › QC check setup (Every filter, With pull tab…). A filter with no 3D design, or whose switch still needs review, is asked everything. Checks already saved keep what they recorded.

**The wall screen's graphs share one time window:** the whole current shift, for every line, with a line at the time now. Before, each graph started when that line's log started. With no line in a shift they show the last 8 hours.

**The inkjet data in the report table can be read.** That table has one row per value (TONE_inkjet_label, TONE_inkjet_count…), and the inkjet set-up only knew tables with everything in one row. In Maintenance › Machines › Inkjet, open the line and press **Read TONE_inkjet_… from report** (it uses the machine's process code), or fill in the boxes yourself.
- Ink and makeup are read on their 0 to 8 scale. Status 200 shows as "On, not printing", not as a fault; 1xx shows as a warning.
- When the inkjet is offline, or sends nothing for 3 minutes, it says so on the kiosk. Nothing is checked against what it last printed, no misprint alert is given, and the line itself isn't affected.
- For a printer mounted upside down, swap the two values: right side up when it reads 1, upside down when it reads 0.

**A minute with no machine data is recorded as missing.** Before, the last value was used again for up to 3 minutes, so a 2 minute stop could be saved as 5. Minutes the server missed are no longer given the reading of now.

**After a network outage** the filters made meanwhile still count. On the kiosk and wall screen they no longer show as speed gained against the goal.

**Alarms**
- The Error log keeps each line's codes apart: the same code can mean something else on another line. A reply shows on the line it was written for; replies for no one line show on every line. The Alarms report does the same.
- Every code shows the newest description.
- Time in alarm stops when the data stops, and alarms shorter than a minute now have their time.

**Machine data page:** a line that finds its newest row by time gets a button to use the table's id instead, for every line on that table. Rows arriving in the same second can't be missed or mixed up then. **Press it once after installing.**
- New inputs in the Connector builder: Auto mode (the kiosk and wall screen say "In manual") and Cycles per minute (shown on the kiosk).
- The Data stream reads each input's own rows, so it stays quick on a very large table.
- The wall screen shows a dash for uptime when nothing has been measured yet, not 100%.

**Reports open much faster.** A month's report asked the database thousands of questions, one set for every day and every MO run. It now reads the records once and adds them up. The figures are the same as before.
- A period you've opened before shows its last figures straight away, with the time they're from, and "updating…" until the new ones are in.
- Past days are kept added up. Each is checked against the database every time, so a correction to an old day shows in the next report.
- Reports broken down by operator: minutes with no log and minutes with nobody logged in are now added together in "Nobody logged in". Before, one of them was left out of that row, so the rows could add up to less than the total.

- No database change in this update.

## What's new in 1.9.83

**Take a backup before installing: this update adds one column to the schedule table.**

**The schedule moves up when a line gets ahead.** When an order finishes early, the runs lined up behind it move up to fill the time. Before, they only ever moved later.
- A run placed right after another one follows it. A run put at a time of its own, with a gap in front of it, keeps that time.
- The run window has **Hold this start**: tick it to keep a run where it is, untick it to let it move up.
- Taking a run off the board, or dragging it away, still leaves its time free. Only a line that gets ahead moves runs up.
- Runs already on the board are sorted out from where they are when the update is installed. Nothing moves at that point; gaps already on the board stay until you drag the run or untick Hold this start.

**Stage 2 lines are followed like pleaters.** The order running on a line such as JSR now goes first on the board, from now, with what's left to make, and after 20 minutes at its real pace. An order that was started and put aside goes back to its own place, with what's left.

**Fixed:** an order running on a Stage 2 line could be taken out of its pleater's queue when its pleating was still to do.

## What's new in 1.9.82

**The filters made chart and shift goal show again on a belt line at Stage 2.** When JSR (John Sr) was set to Stage 2, its kiosk and the wall screen stopped showing filters made against the goal. A belt line's goal is its set speed ÷ (filter size + maximum gap), so it now shows at any stage, with or without an MO. Nothing was lost: the counts and goal rate were recorded all along, so the chart covers the whole shift.

- No database change in this update.

## What's new in 1.9.81

**Take a backup before installing: this update adds one column to the orders table.**

**Pick which filter an order is for.** When an order's number is the base number of several filters (AQ1251 is a Particulate and a HEPA filter), the run window and Scheduler › Orders have a list to pick the one it's for. The order then uses that filter's pleats, sizes, tooling, speed and recipe everywhere.
- Screens show the order as AQ1251-PARTICULATE, so the floor can see which one it is.
- Pallet tags, S2K posting and the inkjet check keep using the number S2K has, AQ1251.
- The pick is kept for that order, stays through S2K updates, and can be changed or taken back. Runs already finished aren't changed.

**Correct a wrong recipe name in the logs** (Supervisor › Recipe names). It lists every recipe each line has recorded. Pick the line, the wrong name and the right one, and a time range if only part of it was wrong. Counts, times and MOs stay as they are, and the old name is kept with who, when and why.
- Fix the name on the machine first: this only changes what's already recorded.
- If the fix looked like a change of recipe to a shift running now, the filters held since go back to its MO.

**Recipe check.** A machine running a filter's base number (AQ1293 for MG4127) is no longer flagged as maybe the wrong recipe, unless the filter has its own Recipe set.

## What's new in 1.9.80

**Schedule report** (Scheduler › Report): the time each finished MO run saved or lost against the plan, for any dates and line, with totals by line and by part and a CSV.
- The plan is the filters the run made at the planned speed, less the line's downtime %.
- The difference is split in two: **from speed** (running faster or slower than planned) and **from stops** (stopped less or more than the downtime % allows).
- It uses the speeds set today. Changeovers and the runs going on now aren't in it.

**Splitting Stage 1 asks about the later stages.** In the Split window, "Split the later stages too" is ticked when the order has later stages on the board. Each one makes what part 1 leaves ready, filters already made included, and its rest goes where this rest goes: on hold with Split and park the rest, or right after part 1. A split by time uses the quantity planned until then.

**Scheduler board.** A run's MO and part stay in view when its start is scrolled off the left side.

**The order list beside the board** has a switch: All, Not on board, or On the board. On the board lists every scheduled MO by stage, in the order they run.

**Orders.** Open orders can be searched by MO, part, customer number or media, and filtered by stage, scheduled or not, due date and not on cost sheet.

**A number that means more than one filter says so.** An order for AQ1251, when several filters have AQ1251 as their base number, showed "No pleat count for this filter". It now names the filters that share the number.

**Run history is shared by every number of one design.** Runs of AQ1293 now count toward how MG4127 is timed.

- No database change in this update.

## What's new in 1.9.79

**Machines find their scheduled MO by themselves.** A machine running with "No MO" is linked to the MO scheduled on it once the recipe it reports is that filter's, two minutes in a row. MG4127 is made on AQ1293, so Barbara running AQ1293 takes the MG4127 order.
- **What was already made counts:** everything this shift made on that recipe with no MO goes to it, back to when the recipe was loaded.
- **Only on a matching recipe.** A machine that reports no recipe, or one that belongs to nothing scheduled on it, stays as it is. A Recipe set for the filter in the 3D viewer decides over the part number; otherwise it goes by the filter's own numbers, its base number, or the recipe its last run on the line used.
- **When the recipe changes and nobody is logged in,** the line moves on to the scheduled MO for the new recipe at the minute it changed. With an operator logged in, the changeover stays theirs, as before.
- **Two MOs on the same recipe with nobody logged in** (an AQ and an MG number of one filter): what the inkjet prints decides, when it is read for the line and names one of the orders. Otherwise the first MO on the board fills up to its quantity and the rest goes to the next one. That is logged as "assumed", so correct it if the line changed over at another count.
- Every link is in the audit log and told to the line, with what it was decided from.

**The count is divided when the inkjet changes, not when changeover is tapped.** On a line whose inkjet is read (Maintenance › Machines › Inkjet, Job name or Printed message), the suite sees the minute it starts printing the next order's part number.
- **Changed before the tap:** the first MO ends at that minute and what's made after it is held for the next one. The operator is told, and End order shows the right count.
- **Changed after the tap:** what was made until the inkjet changed goes back to the first MO at Finish.
- **Nobody logged in:** the line moves to the next MO at that minute.
- The print has to name the order's own part number, or the job name set for its filter in the 3D viewer, two minutes in a row. If it doesn't, the tap on changeover decides, as before. Filters still on the way to the inkjet at that minute aren't allowed for.

**Move part of an MO run to another MO.** Supervisor › History › MO runs, open a run's changes page: enter the other MO and how many of the last filters belong to it, or the time it changed over. The run is cut there and both MOs' counts follow. A shift that linked its MO by itself leaves a run to correct even if nobody logged in.

- No database change in this update.

## What's new in 1.9.78

**Scheduler: dragging a run onto a line.**
- **Its real size shows as you drag.** The block has the length the run takes on that line, changeover, shifts and breaks included, with its start and finish written on it.
- **It snaps to the runs already there.** Bring it close to a run, or onto it, and it turns green and butts up against it: on the left half it goes right before, on the right half right after, with no gap and no overlap. The final time is worked out again when you drop it.
- **When there isn't room** in front of a run, it goes in between and the runs after it move later. The block says so before you drop it.
- **Smoother.** The block follows the pointer without lag on a board with hundreds of orders, and the board no longer redraws under a run you're dragging.

**Typing in several boxes quickly:** on Admin, Connections and the machine cards, when one box finished saving the
page moved the cursor to another box or put the old value back, so what you typed next was lost or went into the wrong
box. The cursor now stays where you are, and a refresh never replaces what you're typing. If you filled in Connections
or a machine card quickly on an older version, look over those values once. The Labor Budget also waits until you've
finished typing before it reloads after the suite corrects a line.

**Lines & Shifts:** the Tooling sets table is narrow now, so each count sits next to its set.

- No database change in this update.

## What's new in 1.9.77

**Lines measured in mm per second (John Sr) are timed by the filter on the belt.** One filter now takes its **width plus the gap** instead of the media folded inside it, so runs on John Sr are no longer planned several times too long. MG4107HP at 260 mm wide with a 20 mm gap takes 280 mm of belt, not 1,176 mm.
- **Width or length:** Maintenance › Machines has a Width / Length switch under the speed unit of an mm/s machine. Width is the default.
- **The gap** is the machine's maximum gap from Admin › Connections › Machine data, the same one its goal uses (20 mm unless changed).
- **At any stage:** the Scheduler uses the belt speed for an mm/s machine set to Stage 2 as well. Its filters-per-hour rate in Lines & Shifts is no longer used, and the page shows how it is timed instead.
- A fixed mm per part can still be typed. It is the whole travel, gap included. Clear it to go back to the filter's own size.
- A filter with no width (or length) in the Filter catalog shows an error on its run instead of a guessed time.
- Throughput in Reports for an mm/s machine follows the same rule, for past dates too. Recorded counts and goals are not changed.

**Scheduler: every order shows its stages, colored by where they stand.** Each order card has a tag for every stage it goes through (S1, EB, A&C, GB, PK). Hold the pointer over a tag for the line and times.
- **Green:** on the board, or finished (✓).
- **Yellow:** the order has this stage, but it isn't scheduled yet, or the rest of its split is on hold.
- **Red (!):** the filter needs this stage next and no MO for it was found. Every order needs packaging. End bands are needed when the filter's 3D design has them added after Stage 1; a part with no design goes by its Stage 2 rate or mask quantity on the cost sheet. A part on neither is not flagged for end bands.
- Stages before the first one an order has are not flagged: a finished-part MO on its own shows only PK.

**Scheduler: the run window.**
- **Requested end:** pick when a run should be finished and its start is worked back through the line's shifts, breaks and changeover. If it can't finish by then, it says when it would. Use a start or an end, not both.
- **Split** is now a button in the run window too.
- **Split and park the rest** splits a run and puts the rest in Orders › On hold in one step.

**Fixes.**
- **Lines & Shifts kept putting numbers back.** Typing scrap % (or any number) on one line while the line before it was still saving lost the second one. Every number is now kept and saved in turn.
- **"Not in the Labor Budget (deleted there)"** no longer shows for a machine that took over a budget line's name, such as JohnSR renamed to JSR.
- **Machine schedule** is gone from the Planning menu: it only showed the shifts. They are on the Plant Calendar, and the old address goes there.

- This update adds one column to the machines table. Take a backup first.

## What's new in 1.9.76

**Scheduler: tooling sets (Phase 2 of the Scheduler plan).** The Scheduler now knows how many of each screw set and helix set the plant has.
- **What a filter needs** is the Screw # and Helix # on its information sheet (Quality › Filter catalog). 1MG…, 2MG… and customer numbers use their filter's sheet.
- **How many there are:** Scheduler › Lines & Shifts has a new **Tooling sets** table listing every set the filters name, with a count beside each. Leave a count blank for a set that isn't limited.
- **The check:** a set is in use from the start of a run's changeover to its end. When more Stage 1 runs need a set at the same time than there are, those runs turn red on the board and show as errors in the conflict list, naming the set, the count, the time and the runs. Preview shows the clash before you drop the run. Nothing is blocked.
- A run whose filter names no set says *Tooling not on file* in its details, and is counted as needing none. A bar's tooltip shows the sets its filter needs.

- **Tooling on a run comes from the Filter catalog.** The run dialog on the board, the kiosk's Tooling panel and the line display show the filter's Screw # and Helix # from its information sheet. The asset database is still used for what the sheet doesn't name (media, side bands).

**Labor Budget: a line keeps the rate you planned.** The suite used to replace each line's Hourly Production Rate with the machine's speed, so an imported plan showed a different Labor $ / unit. A line's rate is now the plan's own; the machine's speed in the suite is shown under it when it differs. A line's name, stage and color still follow the suite. Import your plan again after updating to get its rates back.

**Fixes.**
- **Changing a line's stage.** The Stage box in Lines & Shifts used to jump back for any machine that sends data, because the run the suite keeps recording with nobody logged in counted as a shift. The stage is now locked only while someone is logged in on the line or an MO is running there, and the box says so. A pleater moved to a later stage stays on the Operator Kiosk as a machine with operators, instead of becoming a station.
- **Machines and stations.** Maintenance › Machines lists every machine with operators in the Machines table, whatever its stage, with a new Stage column. The section below is now **Stations**: lines with no Operator Kiosk. Tick *Machine with operators* on one to move it into Machines.
- **Removing a station.** Stations now have a **Remove** button. Its runs come off the Scheduler board, on record in Scheduler › Changes. A line that came from the Labor Budget stays in the budget as "no longer in the suite" until you move its crew and delete it there.
- **Practice plant after being signed out.** Shift leads and admins are signed out after the idle time in Rules, while a page left open still shows the name. Opening or resetting the practice plant from such a page now returns to the page with the sign-in open and says why, instead of a bare refusal.
- No database change in this update.

## What's new in 1.9.75

**Incoming MOs go to the stage their part number says, including the ones already on file.** A part number that starts with 1 is Stage 1, one that starts with 2 is Stage 2 (end bands), and one with no number in front is the finished part, for packaging. New MOs already worked this way; MOs that were on file from before did not, and sat under Stage 1.
- After this update, every open S2K MO that had no stage takes the one its part number says, and the stage MOs of one order (numbered next to each other, same part) become one order. A 2MG… MO is no longer listed under Stage 1, and a finished-part MO on its own is listed under Packaging.
- An MO with filters already made, running now, or with a run on the board is left as it stands until it is closed. MOs typed in the Scheduler, made at the kiosk and Pending MOs are not changed.
- **1MG4062, 2MG4062 and MG4062 are the same filter** in the Filter catalog, each at its own stage: where no machine says otherwise, sizes for 1MG4062 are MG4062's as it leaves Stage 1.

**Scheduler: correctness and trust (Phase 1 of the Scheduler plan).**
- **Conflicts in one list, with levels.** A new button on the board, *errors · warnings*, opens every problem on the board: **Error** (the run can't be right as planned, shown red on its bar until fixed), **Warning** (a guess or a risk) and **Information** (why a run sits where it does). Nothing is blocked. Click a row to go to its run. The kiosk's Schedule page marks the same runs.
- **A guess now says it is a guess.** A run planned at the line's rated speed because the filter has none on file, or with a pleat count from the cost sheet or the MO because the Filter catalog has none, gets a warning saying so. A run with no pleat count at all is an error.
- **Changes page.** Scheduler › Changes lists every change to a run's line, start or split: who, when, from where to where. Changes are recorded from this version on, including an MO run on another line at the kiosk.
- **Two planners can't undo each other unseen.** A change made on a board that someone else has changed since is refused with *The board changed; reloaded*, and the board reloads.
- **Split by quantity counts down.** While part 1 of a Stage 1 split runs, it now shows what it still has to make, and the rest keeps its own share. Splits made before this update keep working as they did; merge and split again to get the new count.
- **Kiosk times keep up.** Up next and the MO list follow the live plan every 5 minutes, so a running MO that is ahead or behind moves the times after it without anyone touching the board.
- **Maintenance windows** (Maintenance › Windows) already took time off the board. A run that pauses for one now says so.
- This update adds one table and one column to the Scheduler's own tables. Take a backup first.

## What's new in 1.9.74

**Filters by production stage.** In the 3D viewer, each part of a filter is now tied to the stage where it is added. A new **Production stages** section names the filter's stages and sets the stage for side bands, score flaps, end bands, fold-overs, pull tab, glue beads and inkjet; each foam strip has its own **Added at stage**. **View production stage** at the top shows the filter as it leaves any stage.
- **Operators see their own stage.** On a machine's kiosk (Part Info, Submit quality issue) and on its line display, the 3D model shows only what has been added by that machine's stage. A **Current stage / Final product** switch on the model shows the finished filter and back.
- **QC measures the filter at the machine's stage.** On a Stage 1 pleater, the length is the pleat pack without the end bands when the end bands are added at Stage 2. The QC check, Part Info, the line display's dimensions and the SPC limits all use the stage's sizes. The QC check, Part Info and the line display say so in a line above the sizes.
- **Which stage a machine shows** goes by order: Stage 1 · Pleating shows the filter's stage 1, Stage 2 · End Bands its stage 2, Arts & Crafts 3, Glue Bead 4. Packaging, and any machine at or past the filter's last stage, shows the finished filter.
- **Check your filters after updating.** A filter saved before this update takes the default: side bands, their score flaps and the inkjet at Stage 1; end bands, fold-overs, pull tab and glue beads at Stage 2. If a filter's end bands go on at the pleater, open it in the 3D viewer and set **End bands** to Stage 1, or its Stage 1 length check will be the pack length.
- A size that the 3D design can't work out at a stage shows as not on file there. A size typed by hand is the finished filter's, and is not used for an earlier stage that is built differently.
- Past QC checks are not changed. Each new check keeps the stage it was judged at, and a change of stages is written to the filter's revision history.
- Not changed: machine vision checks, setup checks and work instruction values still use the finished filter. Filter sizes read from the asset database have one size per part, so they are the same at every stage.

## What's new in 1.9.73

**Everything about a filter is on the filter.** The separate *Parts & QC specs* table under Quality › Filter catalog is gone. QC checks, the kiosk, Reports and the Scheduler now read a filter's pleats and sizes straight from its design in the Filter catalog / 3D viewer, so a design change shows everywhere at once, with no Refresh and no second copy to disagree.
- **Nothing is lost on update.** Each row of the old table is moved onto its filter: sizes that were typed, the Speed goal and planning rates, added measurements, the old Tol ±, and the drawing's rev and link.
- **Drawing rev and Drawing link** are now rows on the filter's information sheet (3D viewer).
- **Parts with no 3D design yet.** A part number that was in the old table but has no filter in the catalog is listed under the catalog with the sizes typed for it. QC keeps using them. Press **+ Add new model** and give the filter that part number (or list it as a customer / OE number): the typed values move onto the filter and it leaves the list.
- **Old Tol ±.** A filter that had a single Tol ± keeps it as the last fallback, so no QC result changes with this update. It is listed under the catalog with a **Clear** button, for when the tolerance rows on its information sheet are filled in.
- With filter dimensions read from the asset database (Admin › Part data), the asset database's values are kept on the filter in the same way, and its Import, Refresh and Units are under **Asset database** on the same page.

**Filters are found by their numbers, not their part name.** A part number now means a filter by its **customer / OE numbers** first (MG4090, also as 1MG4090 or 2MG4090), then by its **base number** when only one filter has it. The part name in the library, such as *AQ1241-Particulate*, is only a label.
- A base number shared by several filters (the Particulate and HEPA versions of AQ1241) never picks one by guessing. With an MO on the line, the MO's part number decides. With no MO, the line display says the loaded recipe is the base number of more than one filter and names them.
- Screens name a filter by the number MOs run it under, not its part name.

## What's new in 1.9.72

**An MO only counts once the machine is on its recipe.** When an MO starts on a line that reports its recipe, and the filter's **Machine recipe** is set on its information sheet (Quality › 3D viewer), the kiosk now checks the loaded recipe before anything counts for the MO. The recipe is right when it is the one on the sheet, or the filter's own part number.
- If the machine is on another recipe, the top bar says *Wrong recipe*, nothing counts for the MO, and what's made meanwhile is held.
- When the right recipe is loaded, the held filters go to the MO and it counts as normal. If another MO is scanned instead, they go to that one, as after a recipe change.
- A filter with no Machine recipe on its sheet counts straight away, as before, and the first recipe it runs on is learned. A recipe that was only learned is still a hint: the kiosk says *Check the recipe* when it differs, but the MO keeps counting.

**Later stages can be scheduled before Stage 1.** End Band, Arts & Crafts, Glue Bead and Packaging can now go on the board when Stage 1 isn't on it, for example when you plan Stage 2 first, or start using the Scheduler while Stage 1 is already running on the floor. The run is planned as if its parts are ready and says so in its details. Once Stage 1 is on the board, the run is held back behind it again as before.

**Start of shift shows the part number first.** The *Next on this line* buttons show the part number in bold with the MO number under it. When an MO is scanned or typed, its part number and quantity show under the box, or a note that no open MO has that number.

**The kiosk's Schedule page follows the live plan.** The timeline and the Runs column now come from the Scheduler's plan as it stands that minute, including the running MO's real progress. Before, they used times saved at the last schedule change, so runs could sit on top of each other or show two changeovers back to back.

## What's new in 1.9.71

**Practice plant after an update.** After a server update, the practice plant now brings its own database up to date the first time it is used. Before, a practice screen could get stuck (the Scheduler on "Loading the plan…") after 1.9.70 until **Start practice over** was pressed.

**Split an MO before it goes on the board.** Run only part of an MO and decide about the rest, before scheduling it.
- **＋ Schedule** on an order card has a new **Make now** box. Leave it blank to schedule everything, as before. Type a number to schedule only that many, then pick what happens to the rest: **On hold until you decide** (Orders › On hold) or **Right after it on the same line**.
- To drag instead, tap **✂ Split first** on the order card, set how many to make now and what happens to the rest, then drag the card onto a line. The card shows the split until it lands; ✕ takes it off.
- The same rules apply as for splitting from the run's bar. The number must be less than what the stage has to make, and you can still change, park or undo the split from the run's bar afterwards.

**Park the rest of a split at a time of day.** Parking the rest of a run split at a time of day now keeps part 1 stopping at that time, and On hold shows the right number left to make. Before, part 1 went back to making everything and On hold showed 0.

**Scheduler board easier to read.**
- The MO number, part number and quantity on each run are bigger and bolder.
- The machine rows now share the board's height, so there's no empty space at the bottom when there are only a few lines.
- A **Late warnings** tick box at the end of the legend turns the red outline on late runs (and the red due-date marks) on or off for that screen. The *finish after due date* count stays.

## What's new in 1.9.70

**Tap In.** Keep a machine running through the operator's lunch or break with someone else covering it.
- On the Operator Kiosk, the top bar has a **Tap In** button next to the line operator. The person covering picks their name and enters their PIN.
- From then on, counts, QC checks and stops are under the name of the person covering. The MO and any changeover carry straight on, and the operator keeps everything up to that point.
- While someone is covering, the top bar says *Covering for* the operator's name, with a **tap back in** button. Only that operator's PIN takes the line back. Anyone else taking over for good uses Change operator, as before.
- If a second person takes over the cover, the original operator is still the one who taps back in.

**Park the rest of a split MO.** Run part of an MO now and save the rest for later, without planning a time for it.
- On the Scheduler, split the run by quantity or at a time of day, then use **Park the rest** in the split dialog.
- Part 1 stays on the board and stops where it was split. The rest goes to **On hold** at the top of the Orders page, with how many are left to make. It isn't planned and doesn't show in the kiosk's Up next.
- **Put back on the board** puts it right after part 1 on the same line. You can drag it anywhere from there.
- A split that ends when the operator ends the MO can't be parked: split it by quantity or by time instead.

## What's new in 1.9.69

**No crew wages on the scheduler for now.** The Scheduler no longer shows crew wages for a run (the *Crew wages* line in a run's details) or the crew cost per hour on the Labor plan table, for anyone. Wages still show in the Labor Budget and reports for people with the labor permission.

## What's new in 1.9.68

**Practice plant.** Try the floor before going live, without touching the real records. A shift lead or admin signs in, opens the person menu at the top right and taps **Open the practice plant on this screen**.
- That screen gets a purple **PRACTICE PLANT** stripe across the top of every page. Other screens and the real machines stay on the live plant.
- Everything works as normal: operators sign in with their own PINs, start shifts, do QC checks, log downtime, call maintenance and do End shift.
- The practice plant is a copy of your setup: machines, shifts, people, parts, work instructions, PM tasks, settings and open MOs. It has no shift logs or production history.
- The practice machines run on simulated readings, like the demo.
- Nothing in practice reaches the live records, S2K, Paycom, email or texts. Updates, network and backup settings can't be changed from a practice screen.
- **Back to the live plant**, on the stripe, switches the screen back. Anyone can tap it.
- **Start practice over (copy today's setup again)**, in the same menu on a live screen, wipes the practice plant and copies the setup again.
- The practice plant is kept in its own file on the server (practice.sqlite3 in the suite folder), separate from the live database.

**Error log links.** On Maintenance › Error log, a code's maintenance requests now open that request.

## What's new in 1.9.67

**The wall screen's clock no longer flickers.** On the Live Production Board and other screens that refresh themselves, the clock's am/pm switched between bold *PM* and small *pm* every few seconds, because two parts of the page were both keeping the clock. One part keeps it now, with a small *pm*.

## What's new in 1.9.66

**PM in a scheduled break.** A PM task's *Who does it* has a new choice, **Operator, in a scheduled break**, with **In which break** (Shut-down, Lunch, or any break name on your shifts in Planning › Machine schedule).
- When that break starts on the shift, a bar on the operator's kiosk says *PM during Shut-down*. Tapping it lists the tasks to tick off.
- If one still isn't done, it's also on that shift's End shift list.
- *Which shifts* still applies: tick 2nd Shift and it only comes up in 2nd shift's shut-down.

**Daily PMs come due every day.** A PM every 1 day (or any whole number of days) now counts by calendar day, not 24 hours from when it was ticked. Before, an end-of-shift PM could skip a night when End shift was pressed a few minutes earlier than the night before.
- For the operator's tasks, End shift pressed just after midnight counts as the day the shift started.
- Part days (every 0.5 days) still count by the clock.

**One PM task on several machines.** In the PM task form, tick **Also on these machines**. Each ticked machine gets its own copy, counted from today, with its parts, on the asset of the same name there if it has one. A machine that already has a task of that title is left as it is.

**Copy to: just the PM tasks.** On an asset, **Copy to…** now asks what to copy:
- **Only its PM tasks, onto an asset that's already there.** Copy the P7 Pleater's PM tasks onto the P3 Pleater, without making a new asset.
- **The asset itself**, as before.

**Deleting an asset copied by mistake.** An asset can now be deleted when the only things on it came with it and were never used: PM tasks never done, meters never read, spare parts listed for it (the parts stay in stock). Assets with requests, done PM tasks, readings or history still can't be deleted: set them to Out of service or Retired.

**Special note cards for one machine.** A note card placed as a step inside a changeover instruction now shows only on the machines ticked on the card; a card with no machines ticked shows everywhere, as before. A card can now be made for certain machines without a Show when condition, so each machine can have its own card at the top of the shared changeover instruction.

**One place to enter a finished log's MO runs.** In the History builder, a finished log's MO runs are entered only in the **Machine operator log**: *MO runs and counts* no longer has its own *Add an MO run* form there.
- Once a log has its MO runs (from the kiosk, or saved from the operator log), the operator log says so and points to *MO runs and counts*, where each run's MO, quantity, scrap and times are corrected.
- To enter a log again from the paper sheet, delete its runs there first, so nothing is counted twice.
- An MO run added by hand (on a log still running) is also refused when it overlaps one already on the line.

**Scrap by reason in the History builder.** When scrap is sorted by reason (Quality › QC checks › Scrap reasons), the **Machine operator log** has one scrap box per reason in each row instead of one Scrap box. The row's scrap is their total.
- Each MO run keeps its breakdown. **MO runs and counts** shows it (*54 scrap (Poor Glue/Adhesion 40, Splices 14)*) and corrects it, reason by reason.
- A run from the kiosk shows the breakdown its operator entered on the 30-minute QC checks. Correcting it in the History builder keeps the corrected one with the run.
- The Quality page's scrap-by-reason chart counts each run's own breakdown in place of its QC checks', so nothing is counted twice.

**Stops and error codes on a maintenance request.** The kiosk's **Call maintenance** window lists this shift's stops on the line, to tick the ones the request is about. If the line is stopped now, that stop is ticked to start.
- Ticked stops are attached to the request. The stop going on now is attached when the line runs again.
- A stop with no reason yet gets one: the request's type if it's a downtime reason, else *Maintenance*. A reason already given is kept.
- The error codes the machine showed during those stops, or is showing now, go with the request.
- In **Maintenance › Requests**, each request shows its error codes (each opens that code in the Error log) and its stops. Its *down* time counts its attached stops whole, plus the machine's other stops while it was open, each stop once.
- An error code's page in the Error log lists the maintenance requests sent with it.

**Parts that fix an error code.** In **Maintenance › Error log**, open a code: **Parts that fix it** lists parts from the parts list, how many, and for which machine (or any machine).
- While a machine shows that code, the kiosk's Downtime screen lists those parts with how many are in stock and where they are. A part with too few in stock shows in red.
## What's new in 1.9.65

**Rejoin a shift the calendar cut short.** When a shift runs longer than the calendar said (2nd shift was set to end at 8 pm but ran to midnight), the kiosk closes the shift's log at 8 pm and starts a *No shift* log for the rest of the night. Fixing the calendar afterwards doesn't change logs that have already closed. Now, on the shift's log in **Supervisor › History builder**, **Rejoin the shift** puts it back together:
- The log after it is cut at the shift's real end (filled in from the calendar as it is now; you can change it). What's after that stays a log of its own.
- The time up to the real end joins the shift's log, with its count, minute readings, stops, MO runs, QC checks, rolls, notes, requests and recorded values.
- Stops in the joined time that weren't logged (it wasn't scheduled time when they happened) are added from the machine's minute readings, with no reason yet, for you to fill in.
- Uptime, downtime and planned time are worked out again for both logs, and every change is kept in the history with who, when and why.
- It won't join a log someone else was logged in on, or one marked *not scheduled to run*.

**Splitting a log keeps every record with its piece.** Splitting a log (at a hand-over in the History builder, or when rejoining) now also moves roll photos, quality issues, recorded step values and troubleshooting runs with the piece they fall in. Before, these stayed on the first piece.

## What's new in 1.9.64

**Troubleshooting guide.** A new **Troubleshoot** button on the kiosk's run screen. The operator picks *The machine* or *The filter*, then narrows the problem down one tap at a time until they reach the fix: what to do, and the work instruction that shows how.
- **It's fixed** keeps a record that the fix worked.
- **Still not fixed** sends it on with the path they took and their notes. A machine problem becomes a maintenance request and a filter problem a quality issue, unless a step says to send it somewhere else.
- **None of these** sends it on from any point, with a note.
- Build the guide in **Quality › Work instructions › Troubleshooting guide**. A step can be limited to some machines. The page also shows how often each problem came up in the last 30 days, how many were sent on, and the latest times the guide was used.

**Skills and certifications.** **Quality › Work instructions › Skills**: add skills, certify people from a date, and set when a certification runs out (or let each skill's *Lasts* days set it). Ones running out within 30 days show amber.
- A work instruction can list the skills it needs (its Details). The kiosk warns when the person on the line isn't certified, or their certification has run out.
- New rule **Only certified people sign off steps** (Supervisor › Rules › Changeovers). With it on, changeover steps, recorded values and timed checks for that instruction need someone certified. It's off after this update.
- Taking a certification away keeps the record of when and who.

**Record values in work instruction steps.** A step can ask the operator for a measurement (with lowest and highest OK), a yes / no, a serial or lot number (typed or scanned), or a sign-off.
- Each value is kept with the line, shift, MO, part, who and when, and the limits as they were. The latest 50 are listed on the instruction's page.
- A value outside the limits is kept, marked out of limits, and the operator is told to tell their lead.
- In a changeover, a step that asks for a value can't be ticked until the value is recorded.

**Safety signs and photo markup.** A step can show *must wear* (blue), *warning* (yellow) and *not allowed* (red) signs above it, on the kiosk and in the editor: glasses, gloves, hearing protection, safety shoes, lockout, pinch point, hot surface, electrical, sharp blade, moving parts, don't reach in, no loose clothing.
- **Mark up** on a step's photo draws arrows, circles and boxes in red or yellow. The marked-up copy goes on the step when you save the draft; the original is kept.

**A second language for work instructions.** Pick it in **Supervisor › Rules › Screens › Second language for work instructions** (Off to start).
- Each step then gets boxes for its text and caution in that language, and the kiosk shows it under the English. Nothing is translated automatically: the plant network has no internet, so the writer types it.
- When you compare revisions, a step whose English changed but whose translation didn't is marked *translation not updated*.

**Compare any two revisions.** Each revision in an instruction's Revisions list has **Compare with rev N**. It shows what changed, step by step, between that revision and the one you're looking at.

**Shift goal bar on every line.** Each line on the Live Production Board, and the kiosk's order panel, shows filters made against the shift goal so far (e.g. *465 / 916 · 451 behind*). It turns amber when the line is behind.

**History builder: one form for the operator's log.** The paper-log form now sits where the *By recipe* summary was, called **Machine operator log**. The separate *Fill in from the paper log* section is gone.

## What's new in 1.9.63

**Reports show each machine's speed in its own unit.** The **Avg P/m** column is now **Avg speed**, in the unit the machine is set to: pleats per minute, mm per second or parts per minute. A total that mixes machines with different units shows **—** (hover it to see why) instead of adding numbers that don't belong together.

- New column **Filters/hr**: filters made per running hour, the throughput average.
- The operator table and the CSV download have both: *Avg speed*, *Speed unit* and *Filters per running hour*.

## What's new in 1.9.62

**Recipe names on the speed chart no longer overlap.** When the recipe changes twice close together, the second name moves down a row instead of sitting on top of the first, so both stay readable and neither covers the line.

## What's new in 1.9.61

**Set the OEE colours yourself.** Two new rules in **Supervisor › Rules**: **OEE shown green at** (75% to start) and **OEE shown red below** (55% to start). Between the two, OEE is amber.

- Reports colour the OEE figure at the top and now each row's OEE in the table too.
- The wall screen shows a line's OEE red below the same setting. Before, it used 60% while Reports used 55%.

## What's new in 1.9.60

**A stop with a recipe change is logged as a changeover.** When a machine stops and starts running again on a different recipe, the whole stop, from the minute it went down to the minute it ran again, is logged as **Changeover** with the note *Recipe X → Y while stopped*. Nobody is asked for a reason.

- Scheduled breaks and lunch inside it are left out, as with every changeover.
- Something else happened in it as well (maintenance, waiting on material)? Split it on the kiosk or in Supervisor and give each part its own reason, or change its times.
- Turn it off in **Supervisor › Rules › Changeover**: *A stop with a recipe change is a changeover*. It's on after this update.
- Stops that end on the same recipe ask for a reason as before. Machines that don't send their recipe aren't affected.

## What's new in 1.9.59

**History builder: the log's totals by recipe, filled in for you.** Open a closed log in Oversight › Supervisor › History builder:

- A **By recipe loaded in the machine** card right under the totals shows each recipe the machine ran, its filter, from–to, what the machine counted and the MO.
- **The MO is filled in** when only one open MO fits that filter, preferring one planned on that line. With two or more, it's left for you to pick.
- **Fill in from the paper log** opens by itself while none of the log's units are on an MO yet, with the rows already filled. Check the MO, add scrap and Save, or press **Split** for two filters on one recipe.
- When the machine sent no recipe for the log, the card says so: the recipe is read once it's wired in Admin › Connections › Machine data.

## What's new in 1.9.58

**RACI: who does what.** A new page under **Oversight › Supervisor › Setup › RACI** shows, for each of the plant's tasks, who is **R**esponsible (does the work), **A**ccountable (owns the outcome), **C**onsulted (asked before) and **I**nformed (told after).

- Tasks go down the side, with the area they belong to; roles go across the top. It starts with the suite's own roles (Operator, Maintenance, Shift lead, Admin): rename them or add your own, separated by commas.
- Each cell is R, A, A/R (accountable and does it), C or I. A task needs exactly one A and at least one R, or it isn't saved.
- Five blank rows are added each time: save, and more appear. Clear a task's name to remove it.
- Anyone in Supervisor sees it. Changing it needs the **Manage the team** permission. Each save is in the audit log.

## What's new in 1.9.57

**A reminder to pull for the next order.** A set time before the running MO is predicted to finish, the kiosk reminds the operator to pull what the next MO needs, until they tap **Pulled**.

- **Set it in Supervisor › Rules › Pulling for the next order:** **Pull materials** and **Pull tooling**, each in minutes before the running MO finishes. Both start at 0, which is off.
- **On the kiosk** the banner shows *Pull materials and tooling · MO …: this MO finishes in about N min.* Tapping it lists the next filter's materials from the Filter catalog (media, side band, end band and foam material numbers, and glue) and its tooling from the asset database.
- **Pulled** records who pulled it and when, for that MO; the audit log keeps it too. The reminder only comes when the next MO is another filter.
- **On the Scheduler**, the dialog for scheduling an order lists the same materials and tooling.
- A filter with no material numbers in the catalog, or the asset database not connected, is said so plainly in the dialog.

## What's new in 1.9.56

**Assets in work instructions.** A step can name one of the machine's assets or show its setting for the filter being run.

- **`{Asset · Glue Head LH}`** in a step shows that machine's asset of that name with its number, for example "Glue Head LH (BAR-M07)". On a machine without it, the step says so.
- **`{Asset · Glue pressure dial}`** shows the dial's setting for the filter being run, for example "4.5 bar", when the asset has **Settings by filter**. Add `:name` (`{Asset · Glue pressure dial:name}`) to always show its name.
- **Settings by filter** is a new section on each asset's page in **Maintenance › Assets**: a unit, a setting for any other filter, and one line per filter (`AQ1042 = 4.5`). Changing it needs the Assets, meters and calibration permission.
- The step editor lists every asset name under **Assets** with the other values you can put in a step.
- Limiting an instruction to machines that have a named asset works as before.

## What's new in 1.9.55

**Admin › Data check.** A new page under Admin › Monitoring lists where the suite's filter and machine data disagree with itself, so it's found before it shows up in a plan, a goal or a report. It changes nothing: each check says where to fix it.

- **Pleat counts that disagree** between the Filter catalog and Parts & specs.
- **Part numbers on more than one filter** in the catalog (an MO for that number could get either).
- **Filters whose numbers have different speeds** or scheduling values.
- **Speeds for machines that don't exist** (a machine renamed before 1.9.54, or removed).
- **Open MOs missing filter data:** not in the catalog, or no pleat count.
- **Cost sheet rows that disagree** with the catalog, while both are there.

Up to 50 rows are shown per check, with the full count.

## What's new in 1.9.54

**Renaming a machine keeps each filter's speed on it.** A filter's own speed goal on a machine (Quality › Filter catalog) moves to the machine's new name when the machine is renamed. Before, it stayed under the old name and the filter quietly fell back to its every-line speed or the machine's rated speed.

A speed left under a name from an earlier rename can be found in Admin › Data check (coming in the next update) and fixed by saving the filter's Speed goal again.

## What's new in 1.9.53

**QC checks against the sizes the 3D viewer shows.** When a filter has a row in the asset database's 3D filter data, the viewer shows it laid over the saved design. The sizes Parts & specs copies from the catalog (for QC, goals and Reports) now include that row in the same way. Before, they were worked out from the saved design alone and could differ from what the viewer showed.

- Values in inches in that row are converted the same way the viewer converts them.
- A value the row gives is a real value, so it no longer waits as "needs review".
- The saved design isn't changed. Press **Refresh** in Parts & specs (What QC checks use) to copy the sizes again for filters that have a row.

## What's new in 1.9.52

**One place to set a filter's speed.** A filter's speed goal (every line and each machine) is set only in **Quality › Filter catalog** (pick the filter, then Speed goal). The catalog saves the same speed under every number the filter goes by, so an MO on any of them runs to the same goal.

- **Parts & specs** (What QC checks use) still shows each part's speeds, read-only. Saving that table leaves them as they are.
- Before, the table could change one number's speed and leave the filter's other numbers different.

## What's new in 1.9.51

**Charts: the recipe name no longer covers the lines.** On the kiosk's Line rate and Filters made charts, the gold recipe name now sits at the top of its dotted line, under the shift's name, on a dark backing. Before, it sat at the bottom, where the speed and count lines start.

## What's new in 1.9.50

**The scheduler's parts come from the 3D filter catalog.** Once the catalog has filters, **Planning › Scheduler › Parts** lists them instead of the cost sheet: AQ number, each customer number, media and pleat count. The cost sheet isn't read while the catalog has filters.

- **Enter the rest on each filter.** In **Quality › Filter catalog**, a filter's panel has a new **Scheduling** section under Speed goal: **Pieces**, **Stage 2 /hr**, **Mask qty** and **Stage 3 (A&C) /hr**. Press **Save speed and scheduling**. Until they're entered, Stage 2 and Stage 3 plan at each line's own fixed rate.
- **Stage 1 speed.** The machine's rated speed (Maintenance › Machines), unless the filter has its own speed goal for that line in the catalog. The catalog has no PPM per part, so a line set to *Cost sheet PPM* runs at its rated speed too.
- The Parts page's per-line rates use each filter's own speed goal.
- **One pleat count.** The scheduler plans with the pleat count from Parts & specs (filled from the catalog), the same one the kiosk's goal, Reports and QC use. Before, it used the cost sheet's, which could differ.
- A filter listing a customer number with a stage prefix (2MG7002) is found when an MO is for MG7002.
- No catalog filters yet: the cost sheet is used as before, and it can still be re-imported there.

## What's new in 1.9.49

**History builder: no more empty "No shift" logs in the list.** The time between shifts with nobody on and nothing made (nights, and the minutes before a shift when a machine is switched on early) is no longer listed, as History already does. Tick **Include time between shifts with nobody on and nothing made** to see it. A scheduled shift is always listed, even with nothing made, so it can be marked *Not scheduled to run*.

## What's new in 1.9.48

**Speed goals in the Filter catalog.** Pick a filter in **Quality › Filter catalog**. Its panel has a **Speed goal** section with a box for every line and one for each machine, in that machine's speed unit. Press **Save speed goal**.

- Blank on a machine: the every-line value is used. Blank there too: the machine's rated speed (Maintenance › Machines).
- The speed is saved under every number the filter goes by: its AQ number and each customer number. An MO on any of them gets that speed for the kiosk's goal and Reports. A number not yet in Parts & specs is added from the 3D library.
- Changing it needs the Tolerances permission. Everyone else sees the values but can't change them.
- **Fixed:** a filter whose customer number is listed with a stage prefix (2MG7002) is now found when looking up MG7002. 1MG and 2MG share the MG spec everywhere else already.

## What's new in 1.9.47

**Reports: where a line's machine data is missing.** When a line's readings cover too little of its planned time, the ⚠ *Incomplete machine data* note now lists the stretches with no readings, for example "Mon 12/14 11:10 am – 2:30 pm (3.3 h)". Open the line's own report and a **Where the machine data is missing** card shows the same list.

- A stretch is 5 minutes or more of planned production time with no minute reading from the line. Breaks, time off the schedule and time after now aren't counted.
- The longest 8 are listed in time order, with a count of any shorter ones.
- Use the times to check the line's data Pi and the connection in Admin › Connections. If the machine was off on purpose (no operator), mark that time as not planned: an extra break on the Plant Calendar, or *Not scheduled to run* in the History builder.

## What's new in 1.9.46

**History builder: filling in a log by the machine's recipe.** On a closed log, *Fill in from the paper log* now starts with one row per recipe the machine had loaded. Each row has the times that recipe ran, the filter that recipe is for, and what the machine counted then. A shift of 2,580 that ran 1,000 on one recipe and 1,580 on another shows as two rows, ready to save as two MO runs.

- **Two filters on the same recipe** (the machine doesn't stop, and nobody pressed changeover): type how many of the first filter were made in its row's Qty and press **Split**. The suite finds the minute the machine's count reached that number and ends the row there. A new row after it gets the rest of the time and the rest of the count. Enter the second filter's part number, then Save. Split saves nothing by itself.
- A recipe whose filter isn't known shows a blank Part: enter it before saving.
- Logs from machines that don't send a recipe start with one row for the whole log, as before.
- The paper-log table now uses the full width of the page, so Part, Qty and Scrap no longer need sideways scrolling.

## What's new in 1.9.45

**Changeover checklists are work instructions now.** The four lists that used to live in Admin › Changeover steps (end of order, changeover, inkjet change, same-recipe changeover) are written, revised and approved in **Quality › Work instructions**, like any other instruction. Two new kinds are there to pick from: **End of order** and **Same-recipe changeover**.

- **Nothing to retype.** This update turns each list into an approved work instruction (revision 1). A machine that had its own copy of a list gets its own instruction, set to that machine. If you had already written a general work instruction of that kind, that one is kept and the list isn't added.
- **Which one the kiosk uses.** The most specific approved instruction for the machine and filter, as for other work instructions. A machine's own instruction wins over the plant-wide one.
- **Same recipe, different filter number.** The same-recipe changeover shows its own steps, then the inkjet steps, so the date code and part number still get changed.
- **If there's no instruction of a kind,** the kiosk says so on the changeover screen and points to Quality › Work instructions. The End order button then has no items to tick.
- **Admin › Changeover steps is gone.** Its old address opens Quality › Work instructions.

## What's new in 1.9.44

**Plant setup moved out of Admin, to the people who use it.** Admin keeps what connects the suite to other systems (Connections, Connector builder, Part data, Permissions, monitoring, system). The settings that change over the life of the plant now live in their sections, in each one's tab bar:
- **Maintenance › Setup:** **Machines** (name, S2K code, rated speed, unit, in service, screen address), **Machine parameters** and **Maintenance lists**.
- **Oversight › Supervisor › Setup:** **Downtime reasons** and **Rules**.
- **Quality › Documentation:** **Setup checks**, beside Work instructions.
- **Planning › Machine schedule**.

Each page works as it did and needs the same permission as before to change anything; anyone who can open the section can look. The old Admin addresses (and bookmarks) open the new pages. Help text across the suite names the new places. **Changeover steps** stay in Admin for now: they're becoming work instructions in the next update.

**Fixed: Reports stuck on "Loading…".** A script error from 1.9.42's *By filter number* table stopped the Reports page from drawing. It opens again.

**Machine parameters: the machine's actual value.** Each machine parameter now has its own input on the machine's box in **Admin › Connector builder** (*Parameter: Glue temperature*, under *more inputs you can wire*). Once wired, the kiosk's Machine parameters panel shows **Machine now** beside the target, in red with ▲ or ▼ when it's outside the limits.

## What's new in 1.9.43

**Same-recipe changeover: a short one.** When the next MO on the schedule runs on the same recipe as the one running (each filter's Recipe in the 3D viewer, or what the line ran it on before), the kiosk's green button reads **End order: short changeover**, with the next MO and the recipe. After End order it reads **Start short changeover**.
- The changeover uses the new **Same-recipe changeover** checklist (Admin › Changeover steps; each machine can have its own). The inkjet-only steps follow when the part number changes.
- As on an inkjet changeover, the machine's recipe can't tell old from new, so the count switches at the tap on changeover.
- If either filter's recipe isn't known, it's an ordinary changeover.

**A filter's own speed on each line.** Quality › Filter catalog has a **Speed on <line>** column for each line, in that line's own unit, beside **Own speed, all lines**. A line uses its own value first, then the all-lines value, then the machine's rated speed. It sets the filter goal, the speed chart's goal line (kiosk and wall screen, now following the running filter), reports, setup checks and the Scheduler's run times.

**Filters lost to downtime and to speed.** Under the Filters made chart (kiosk and End of Shift report): *Lost 100 to downtime, 100 to speed*. Downtime is the goal of the minutes stopped. Speed is what the running minutes fell short of the goal, or *gained back by speed* when the line beat it. Together they're the goal less filters made. Reports' Downtime Pareto adds what running below the target speed cost.

**Reports: by filter number, slow filters and recipes.**
- **By filter number**: filters made, scrap, running time, per running hour, and average speed against each filter's speed goal.
- **Filters running slower than their speed goal**: the ones below their goal, most filters lost first.
- **Filters made by recipe**: the recipe the machine had loaded each minute, with the filters made then.

**Recipe changes on the charts.** The speed and Filters made charts (kiosk, wall screen, End of Shift report) draw a gold dotted line where the machine's recipe changed, with the new recipe named at the bottom. Each shift start in view gets one too, with the recipe the line carried on with.

**Machine parameters.** In **Admin › Machine parameters**, each machine gets its own settings for its operators, like a work instruction's process parameters: a name, target, minimum, maximum, unit and a description. Target and limits can be numbers or formulas on the filter's data, e.g. `[Pleat height (mm)] + 1`.
- Operators see them on the kiosk's **Controls** screen, worked out for the filter being run.
- Work instructions can use them as `[Machine · Glue temperature]` in a formula and `{Machine · Glue temperature}` in a step, for whichever machine the instruction is shown on. One instruction can then say *Set the tank to 350 °F* on Barbara and *330 °F* on Salvatore.
- They're kept in the plant settings: no table changes.

**Error log: every code, by machine, and codes you can switch off.** In Maintenance › Error log, set Show to **Every code, by machine** to list each code each machine has sent as it comes in, with how many times and when it was first and last seen. Switch a code **Off** (with machine-edit permission) to stop it being attached to downtime or shown anywhere: kiosk, wall screen, reports, timeline and the Error log lists. It's still recorded, and **On** brings it back.

## What's new in 1.9.42

**Connector builder, easier to see at a glance.** Each machine's box now lists only the inputs it has wired (and the ones it needs). The rest are folded under *N more inputs you can wire*: open it, or drag a wire over it, to wire one.
- An input that reads its own rows (*rows where source = BARB_ppm*) shows the tag in its line: **BARB_ppm**. Click ⚑ to change it.
- **Belt inputs** (set speed, filter size, gap, filters per report, seconds in cycle) only show on a belt line. A line becomes a belt line when **Goal worked out from** is set to **Belt** in Admin › Connections › Machine data. A belt input that's already wired stays visible.
- *Copy the wires of* takes one line.
- **Current error code** and **Current error text** are renamed from *Error / alarm code* and *Error / alarm text*, to set them apart from the **Alarm** inputs. Use them only for a column that always holds the machine's error right now. For the Mec-Vil loggers' rows (one per alarm), use the Alarm inputs.

**John Sr and Barbara: no more doubled alarms.** Any line whose `<M>_alarm_on` and `<M>_alarm_text` rows were wired to the error inputs has them moved to **Alarm: code** and **Alarm: code and text** by the update. Read as a "current error", those rows kept the last alarm open after it cleared, and the same alarm showed twice. Any error left open that way is closed. No table changes.

**Data kiosk: "Production lines", in each line's own unit.** The board's heading now reads *Production lines*. Each line shows its own speed unit (John Sr: *linear mm per second · rated 30*), and the built-in chart is titled *Line rate · this shift*.

**A slow line's speed chart fits its speed.** A line rated under 75 in its own unit (John Sr's mm per second) gets a chart top of about its speed ÷ 0.75, so 32 mm/s sits about three-quarters of the way up instead of near the bottom of a 0–100 scale. Pleaters are drawn as before.

**No goal on a belt line, explained.** When a line has its belt inputs wired but its goal is still worked out from pleats, the Filters made chart now says to set **Goal worked out from** to **Belt** in Admin › Connections › Machine data.

## What's new in 1.9.41

**More fixes from the code check.**
- **Windows servers:** S2K posting, maintenance notes and dates, the daily email and the goal line no longer fail on dates like "Mar 5".
- **Schedule a break** late in the evening suggests tomorrow's date with tomorrow's time, and a one-day break whose time has already passed is refused.
- **Pull MOs now** from S2K needs the Change the schedule permission, like Import MOs.
- **Force-ending a changeover** gives the new MO the filters made before it was picked, as Finish does. With no MO to run, the old recipe's filters still go to the old MO.
- **Back** from a picked MO in Set up no longer carries that MO's count to the next MO picked.
- **End shift** after the machine has run on a changeover (only Finish left) passes the changeover over to the next operator instead of losing it.
- **Renaming a machine** keeps its own checklists, inkjet set-up and target.
- **A QC check done while setting up** is saved on the MO being set up, so its scrap counts on that MO.

**Fixes from the code check.**
- **Employee codes stay private.** The kiosk's live data, which needs no sign-in, no longer carries Paycom employee codes (by default also the PIN), departments or positions. Team managers still see them.
- **Restore default settings** puts back only the lists and rules it names. Permissions, QC items and tolerances, inkjet set-up, targets and per-machine checklists stay as they are.
- **A counter glitch isn't counted.** When a machine's total counter drops (a logger restarting sends 0) and then comes back to its old total, only the filters made since count, not the whole lifetime total.
- **Updates on Linux:** the root-owned updater and keys are taken from the update file only after each file is checked again against the signed list.
- **Production Suite Admin's control service** runs only the commands it sends, with no extra options.
- **S2K Mark these as posted** marks only the entries the page showed, at the quantity shown. Anything tagged or changed after the page loaded stays to post.
- **Supervisor › History:** correcting or deleting a later-stage machine's MO run moves that stage's progress, not the pleated count. Runs added from a paper log no longer move the MO's totals when edited or deleted.
- **Meter PMs** keep coming due after the machine's counter resets.

**Line Display with no MO: the filter from the recipe.** When no MO is running or queued on a line, the Line Display now shows the filter for the recipe loaded in the machine, with a **FROM RECIPE** tag: its 3D model or drawing, the tooling and the dimensions.
- **The recipe is the filter's part number** (an AQ number, or any part the 3D library, the specs or an MO knows): that filter.
- **A recipe number:** the filter whose **Recipe** is set to it in the 3D filter builder's info sheet, else the filter of the last MO run on that line with that recipe loaded.
- **Not matched to a filter:** the screen says which recipe is loaded and that it isn't matched yet.
- A running, changing-over or queued MO still comes first.

**End shift in four steps.** The **End shift** dialog now walks the operator through ending the shift, in order, then **Submit shift report and end shift**:
1. **Finish logging downtime:** every stop this shift still without a reason is listed with what the machine reported, and a reason can be picked right there. One left blank shows as not entered on the report, as before.
2. **The roll you left off on:** when the MO carries on into the next shift, the operator enters the roll on the machine (the roll tag scanned last is filled in). It's required while **Rolls logged** is on in Admin › Rules. The media rolls used and the roll pictures are here too.
3. **Review your shift report:** time, units made, uptime, downtime, scrap, QC checks and the MOs run, with the PM due at shift end and the counter reading when the line asks for one.
4. **Issues or notes:** anything the next shift or the supervisor should know.

The End of Shift report and its copied text show the roll left off on.

**Scheduler: run times from each part's real runs.** A part with 3 or more runs in the last 180 days, on any line, is now planned at the rate those runs really made: their downtime, speed and scrap carried in, instead of the rated speed less the line's flat downtime %.
- **Why each run is timed as it is:** its details say so, e.g. *Past runs: 7 runs of MG4062 (Barbara, Salvatore) · OEE 72% · 168 PPM → 412/hr*.
- **Turn it off** in Lines & Shifts: *Use how long each part really ran*.
- **The kiosk's finish time** uses the same rate.

**Reports: filters made and machine throughput by stage.** The *Filters made* tile lists each stage when a report covers more than one. *Average speed* is now *Machine throughput*: filters per running hour, by stage.

**Shift logs: OEE and scrap %.** Supervisor › Shift logs shows each log's **OEE** (uptime × speed × good) and **Scrap %** in place of uptime. Uptime shows when you point at the OEE. The CSV has all three.

**Shift report: when the line first ran.** The End of Shift report shows *First running* and how late or early that was against the shift's scheduled start, e.g. *56 min late against the 7:00 am start (26 min after start-up ended at 7:30 am)*. A line already running when the shift began shows how early it started.

**Setup checks: the machine's setup against the filter it's making.** In Admin › Setup checks, pick a machine value already wired (recipe loaded, pleats, PPM, set speed, filter size, gap, inkjet job, print orientation or message) and the design value it should match (from the 3D viewer, the part spec or the recipe on file), with a tolerance and mm-to-inch conversion where needed.
- **A mismatch warns on the kiosk**, e.g. *Pleat count: the machine has 52, the filter (MG4062) says 54*. It stays until the operator taps **Verified** (they checked it and it's right) or the machine changes to match.
- **During a changeover** the new MO is checked, not the one finishing.
- **Every mismatch is logged** with how long it lasted: Maintenance › Error log and the reports show it as *Setup: <check name>*.

**End of Shift report, rearranged for review.** Supervisor › a shift log now opens with what needs attention:
- **NEEDS REVIEW or NOTHING TO REVIEW** beside the title.
- **Supervisor review** counts what's still open: failed QC checks with no decision yet, stops with no reason, operator notes nobody has acknowledged, maintenance requests still open and an unfinished changeover. These come from the records themselves, so each count goes to 0 once it's dealt with; each one jumps to its section.
- **A jump list** (Overview, Production, Downtime, Quality, Changeovers, Materials, Maintenance & notes, Corrections) stays at the top as you scroll.
- **Production:** the Line rate and Filters made charts side by side, then the MOs run.
- **Downtime:** total, stops and how many have no reason, the reasons chart, then every stop in time order with the ones missing a reason marked.
- **Quality:** failed checks first, marked.
- **Maintenance & operator notes:** each request with its status, who and when, and a link to it in Maintenance; each note with who acknowledged it.
- **Corrections** print with the report now.
The numbers are the same ones as before: nothing is worked out a second way.

**Work instructions on the kiosk are grouped by kind:** Changeover, Maintenance, Operation and the others each get a heading, with a jump list at the top.

**Work instructions: more ways to say when they apply.** In the instruction's details:
- **Only on machines with the asset:** e.g. *Glue Head*. It shows only on machines that have that asset in Maintenance › Assets.
- **Machine errors that bring it up:** error or alarm codes, e.g. *1005*. When one shows on the machine, the operator's attention list says *Error 1005 on Barbara: see WI-012 Cleaning Inkjet*, and the instruction itself says *The machine is showing error 1005: this is what to do*.
- **Who does it** (Maintenance instructions): the operator, or the operator asks Maintenance. The second gives the operator a **Request maintenance** button that opens a maintenance request naming the instruction and the error.
- **Every N minutes:** due again that often while the line runs (5 minutes or more). The operator taps **Done** to restart the timer; when it's due, it shows in the attention list. Each Done is kept with who, which machine and when.
- **Tools and consumables** from Inventory are listed on the instruction, with where they're kept.
These are set on the instruction, not on each revision, so changing them doesn't need a new approval.

**Inventory: tools and consumables.** Each item in Maintenance › Inventory now has a **Kind**: Spare part, Consumable or Tool. Filter the list by kind; existing items are spare parts.

**Database changes in this update:** four, applied by the update on its own: shift logs keep the roll left off on (hmi 0036) and a counter drop being watched (hmi 0037), work instructions get the extra details above and a record of each Done (instructions 0004), and inventory items get a kind (maintenance 0010).

## What's new in 1.9.40

**Alarms from the Mec-Vil lines.** Wire them in Admin › Integrations › Connector builder (rows where `source =` …):
- **Alarm active** reads `<M>_alarm`. Time in alarm runs from the row where it changed to 1 until it changes back to 0.
- **Alarm code and text** reads `<M>_alarm_text` (Barbara, John Sr). **Alarm code** reads `<M>_alarm_on` (Salvatore, Anthony: the code only, no descriptions borrowed from another line).
- **Code 0 is a real alarm.** An alarm already on when a logger starts has no code inside it, so it shows as *Alarm (no code reported)*.
- **Where they show:**
  - The operator screen says *Barbara is in alarm since 12:31: 1005: REPAIR OPEN 74FC1*, and the Live Production Board's line card shows the same.
  - Each downtime lists the alarms during it. The operator still picks the reason.
  - **Maintenance › Error log › Show: In time order** lists time, line, code, description and how long.
  - **Reports** has a **Machine alarms** card: alarms and time in alarm by line, and the most frequent codes.
- **Tick *The newest-row column's times are UTC*** on each line in Admin › Machines. The loggers write `reporteddatetime` in UTC; without it, alarm times are 5 hours off.

**John Sr: a goal line with no MO or part data.** In Admin › Machines › John Sr, set **Goal worked out from: Belt**.
- **Goal** = set speed × 60 ÷ (filter size + maximum gap), e.g. 30 × 60 ÷ (249 + 20) = 6.69 filters a minute. Any gap in range can reach 100%. The *Filters made* chart and its efficiency work like the other lines'.
- **Wire the Belt inputs** in the Connector builder: `JSR_set_speed_mm_s`, `JSR_filter_mm`, `JSR_gap_mm`, `JSR_filters_made` and `JSR_run_seconds`. Filters made comes from `JSR_lifetime_count` as now.
- **No set speed or filter size:** the count goes on, with no goal, and the screen says what's missing.
- **The gap:**
  - The run screen shows it against the range (15 to 20 mm by default; set the minimum and maximum on the line).
  - **5 or more filters in a row out of range** warns the operator, and the warning clears as soon as a gap is back in range. One double-size gap (a missed filter) doesn't warn.
  - The time run with the gap out of range is in Reports and the Error log.
- **Filter size check:** the belt travelled per filter, less the gap, over the last 5 minutes, against the recipe's filter size. It's flagged when off by more than the line's setting; blank is off.
- **Counter jumps aren't filters made:** a one-minute step far beyond what John Sr could make (like the logger switching to the machine's own counter) isn't counted. Counting goes on from the new value, and a notice says so. The other lines count as before.
- **Is the feed alive:** on a belt line, this is judged from the counter's 10-second reports, since the speed may be sent only when it changes.

**Recipe against the MO.** The run screen flags when the recipe the machine has loaded (`<M>_recipe`, Recipe loaded in the Connector builder) doesn't match the running MO's filter, or the recipe on file for it.

**Plant network list stays on screen.** In Admin › Network, the allowed ranges disappeared from the list after saving or reopening the page, though they were still saved (the Firewall panel showed them). Every saved range is now listed, each one editable with its ✕.

**Adding a person waits for Add.** In Team › Add person and Edit, tapping a PIN on the number pad no longer saves the person at the last digit: it waits for **Add** or **Save**. Signing in still goes in at the last digit.

**Daily report email, your way.** The daily digest is now a report builder in **Admin › Alerts › Daily report**:
- **Send at:** the time it goes out each day; blank is off.
- **It covers:** the 24 hours before it's sent, yesterday (midnight to midnight), or today so far.
- **What's in it:** tick any of plant summary, by line, by line and shift, top downtime reasons, MO runs, quality, running during start-up, and needs attention.
- **Subject and note:** your own subject line, and an optional note at the top.
- **Preview:** opens the email as it will look.
- **Send:** **Send it now to everyone ticked**, or **Send a test** to one address.
- It's a formatted email with tables, plus a plain-text copy. The numbers are the same as in Reports.

## What's new in 1.9.39

**Line Display: a screen at the line that follows its changeovers.** Each line has a page with the filter being run: its 3D model (or its drawing, when the filter isn't in the 3D library), the MO, the tooling and the dimensions.
- **Open it** from the Live Production Board: pick a line, then **Line display**. The address is `/display/<line>/`, for example `/display/Barbara/`.
- **Put it on a screen at the machine** with **TV / share › Copy link**. That's the view-only link, with no menu.
- **It changes over by itself.** As soon as a changeover picks the next MO, the screen shows that filter, with a *Changing over to MO …* banner, so the setup can be done from it. Before the next MO is picked, it says the screen will switch once it is.
- **When nothing is running,** it shows the first MO queued for the line as *Up next*. Under the tooling, it lists the next two MOs.

## What's new in 1.9.38

**Pending MOs: schedule before S2K sends the real MO.** S2K only updates overnight, so production no longer has to wait until the next day.
- **Create one:** Production Scheduler › Orders › **+ Create Pending MO**. Enter the part, how many, and optionally the rolls planned and the due date. It gets a placeholder number (PEND-1, PEND-2, …) and a **Pending** tag, and you can schedule it and run it like any order.
- **When S2K sends the real MO:** after the nightly import, any new S2K order for the same part is offered as a match. The planner gets a notice, and the Scheduler asks *New MOs from S2K for your Pending MOs*.
- **Merge** moves everything to the S2K MO: the filters made and scrapped, the MO runs, QC checks, downtime, roll tags, pallet tags, the shift logs, and its place on the board. The Pending MO is then removed. If a line is running the Pending MO, it carries on under the S2K MO.
- **Not this one** stops offering that S2K MO for that Pending MO. **Later** closes the question; the **Review Pending MOs** button on the Orders tab brings it back.

## What's new in 1.9.37

**Quality and Supervisor tabs in groups**, like Maintenance's.
- **Quality:** Performance (Quality report, SPC, Traceability), Inspection setup (QC check setup, Tolerances), Product & specs (Filter catalog, 3D viewer), Documentation (Work instructions).
- **Supervisor:** Now (Line status, Review & approve, Red flags, Timeline) and Shift history (Shift logs, QC records, Downtime, Changeovers, MO runs, History builder).
- **New names:** Quality's *QC checks* is now *QC check setup* (where checks are set up), and Supervisor's is now *QC records* (the checks that were done).

**Misprint indicator from the inkjet's count.** For a line whose inkjet print count is connected, set *Misprint alert: filters between the cutter and the inkjet* (Admin › Machines › Inkjet).
- **What it watches:** whether the machine counts more filters than the inkjet prints, beyond that number.
- **When it alerts:** if that lasts 2 minutes, the line is told, e.g. *2 filters counted but not printed by the inkjet since 10:42*, so someone can check for unprinted filters or ones pulled off in a jam.
- **It's an indicator only:** no count moves. Blank turns it off.

**Charts: the goal stays off the data, and each shows its efficiency.** On the Operator Kiosk, the Live Production Board and the shift report, the green *Speed – Goal* and *QTY – Goal* callouts now sit in a strip above the chart, top right, next to the chart's **Efficiency**.
- **Line rate:** the average speed while running this shift, against the goal speed. Stopped minutes count as downtime, not slow running.
- **Filters made:** filters made against the goal so far.

**Running during start-up counts, and is reported.** Start-up is still planned time, so a stop in it isn't downtime.
- **Counted as normal:** when a line runs during its start-up, those minutes and the filters made in them count towards the filters goal.
- **Reported:** the shift report says how many start-up minutes the line ran, e.g. *Ran 10 of the 15 start-up minutes, making 100 filters*. Reports shows the start-up minutes run under Availability and a **Ran in start-up** column by line, shift or day.
- **Before the line runs:** the Filters made card says *Start-up until 4:15 pm: planned time, so the goal starts counting then, or as soon as the line runs*. Before, it wrongly said to scan an MO.
- **Pleats per filter carries over:** a machine that sends its pleats per filter only when it changes now keeps its last count into the next shift. A line that never sends one is told so: scan an MO to get a goal.

**Breaks can be removed on a phone.** Each break, lunch, start-up and shut-down in the Plant Calendar now has a **✕** to remove it. Before, it needed its times cleared, which a phone's time list can't do.

## What's new in 1.9.36

**Charts on the shift report.** The End of Shift report (Supervisor) now shows the shift's **Line rate** (*Speed – Goal*) and **Filters made** (*QTY – Goal*) charts for reference, the same as on the Operator Kiosk, over that shift's own time.

**Checklists are kept with the people who use them.** Same checklists, same permission (Day-to-day lists).
- **QC and safety checklist** (ticked at Start shift): now in **Quality › QC checks**, next to the scrap reasons and quality issues.
- **Shift PM checklist:** now in **Maintenance › Maintenance setup**.
- **Admin › Checklists** is renamed **Changeover steps**. It keeps the end-of-order, changeover and inkjet-only changeover steps (each machine can have its own) and links to the two above.

## What's new in 1.9.35

**Maintenance, organized.**
- **Grouped tab bar:** Work (work orders, board, workload, completed), Preventive (PM schedule, PM history, windows), Equipment (assets, meters & readings, calibration, error log), Parts (inventory, parts by machine), Reliability, and Setup.
- **Maintenance setup (new tab):** the lists people pick from on requests and work orders. That's issue types, other equipment, and failure, cause and remedy codes, one item per line.
  - These used to be in Admin › Maintenance lists, which now shows them and links here.
  - Same lists, same permission (Day-to-day lists). Records that used an item keep its text.
- **Procedures renamed *Repair guides*,** so they aren't confused with Quality's controlled work instructions.

## What's new in 1.9.34

**One home for each setting.** Machines and shifts are each edited in one place now, and shown read-only elsewhere with a link to it.
- **Machines: Admin › Machines.** It's the one place for a line's name, rated speed and changeover minutes, and for adding or removing a line.
  - Scheduler › Lines & Shifts shows those values. It keeps what's about planning: stage, speed basis, rate per hour for later stages, planning scrap % and downtime %, which shifts a line runs and through which lunches, and the changeover options.
  - Before, anyone on the plant network could rename a line or change its rated speed there.
- **Shifts: the Plant Calendar** (the Schedule page). It's the one place for shift times, days, breaks and lunch.
  - **New on it:** + Lunch, + Start-up and + Shut-down (authorized downtime), + Break, and **seasonal variants** (a shift's own times for a range of dates). These used to be only in Admin.
  - Admin › Machine schedule and the Scheduler show the shifts at a glance and link there.
  - Shift edits need **Change the schedule** (they used to need Day-to-day lists in Admin).
- **New names in the menu:**
  - Schedule is now **Plant Calendar**.
  - Scheduler is now **Production Scheduler**.
  - Data Kiosk is now **Live Production Board**.
  - Their addresses haven't changed.
- **Feature inventory:** `docs/feature-inventory.md` lists every page, who changes it, what overlapped, and the order of the next steps.

**Filters made chart with no MO:** a line making filters without an MO is still producing.
- **Its shift goal counts every minute,** at the pleats per filter the machine sends. Stops count as downtime.
- **When no goal can be worked out,** the chart's panel says why (no MO and no pleats from the machine, or no rated speed) instead of not showing.

**Corrections show everywhere.** A correction in the History builder now carries through to the reports, the MO and the shift log.
- **Shift log Units:** the minute readings the reports, charts and hour-by-hour tables add up are scaled to the corrected count, keeping their shape across the hours (0 clears them). Logs corrected before this update are fixed once when it installs, such as a lifetime counter read as filters made.
- **MO run quantity and scrap:** the MO's produced and scrap totals follow. A quantity change also scales that run's minute readings and moves the log's count by the same amount.
- **QC check scrap (corrected, added or deleted):** the MO's scrap, and the finished run the check belongs to, follow. The reports read that run's scrap.
- **Downtime (added, moved, shortened or deleted):** minutes no longer in a stop count as running in the reports' uptime and availability, and minutes newly in a stop count as stopped.

## What's new in 1.9.33

**Changeovers: every filter counted goes to an MO, and two trackers decide where the count switches.**
- **Full changeover:** the machine's recipe decides.
  - Filters on the old recipe after End order (running out the old filter) go to the old MO and its run record.
  - Filters on the new recipe go to the new MO, and its time starts when the recipe changed.
  - If the machine doesn't report a recipe, End order decides.
  - Short runs during a changeover now count too. They used to be thrown away as test pieces.
- **Inkjet changeover:** the tap decides (the line keeps running, on the same recipe).
  - The old MO gets the count the operator types at End order.
  - Anything the machine counted beyond that, and everything made since, goes to the new MO.
  - The new MO's time and goal start at the tap.
- **Count check on the changeover screen:** what each MO has so far, the recipe the machine is on, and how the count switched.
- **Count check kept with the changeover's record:** for example *Count switched by the machine's recipe change R12 → R15 at 10:42 am. MO 309215 1,270; MO 306785 50 before Finish.*
- **Right-recipe check:** each filter's recipe comes from its new **Machine recipe** row in the 3D filter builder (info sheet, batch sheet and search). Without one, it's the recipe the filter ran on last time on that line.
  - If the machine is on a different recipe, the changeover screen says so.
  - The line gets an alert at Finish, and the record notes it.

**Filters made chart on the Operator Kiosk:** a second chart under *Line rate*, on the same time axis.
- **It shows the shift's filters made climbing against the goal**, drawn as the same bold green dashed line.
- **Its label reads like *QTY 1,250 – Goal 1,300*,** next to the speed chart's *Speed 172 – Goal 180*.
- **Stops show as the gap opening between the two lines.**

**Filters vs goal:** a minute making filters always counts.
- **Inkjet changeover:** its time is part of the new MO's run.
- **Full changeover:** filters made between End order and Finish count in the shift's goal.

**Admin › Overview:** the server errors card reads like *4 Errors!* and has a **Clear** button.
- **Updates no longer add an error:** the "another plant ticker is already running" line was the new server waiting for the old one to hand over. It's no longer logged as a warning.

## What's new in 1.9.32

**Filters vs goal on the Operator Kiosk.** The run screen shows the filters made on this MO against the goal so far, such as *580 / 600 · 20 behind*, with the goal per minute. The shift line has the same for the whole shift (*Shift goal*).
- **The goal is the target speed ÷ pleats per filter:** 300 P/m at 30 pleats is 10 filters a minute, or 600 an hour.
- **Target speed:** the part's own speed (Quality › Parts & specs), or else the machine's rated speed (Admin › Machines).
- **Pleats per filter:** what the machine reports each minute when it's connected. Otherwise it's the part's pleats, or the number typed on the kiosk for the run.
- **Stopped minutes count towards the goal,** so downtime and slow running both show as filters behind. Breaks, lunch, start-up and other planned time don't count, and neither does a changeover, which has its own goal.
- **No guessing:** a minute with no pleat count is left out, and a machine with no rated speed shows no goal.

## What's new in 1.9.31

**One place to check and correct a shift log: the History builder.** Open any shift log (Supervisor › History builder, or Open on Review & approve) and everything on it is on one page.
- **Each record opens into its form:** the log's details, MO runs and counts, downtime, QC checks and scrap (scrap by reason too), roll tags and changeovers. Change it, delete it, or (for a stop) split it.
- **Add what the operator missed:** a stop, an MO run (its part comes from the MO), a QC check or a roll tag. Each is kept in the history as added, with who, when and why.
- **Also on the page:** approve the log or take the approval back, fill it in from the paper log, see hour by hour what the machine recorded, and see every change to the log and its records.
- **Counter at End shift:** the operator's reading can now be corrected on a finished log.
- **The builder lists every log:** *Show* picks the ones missing an operator or parts, or waiting for approval.
- **Edit opens the record on its log's page:** this applies to Supervisor's History tabs (Downtime, QC checks, MO runs, Changeovers, Shift logs), the shift report and the Quality report.
- **Removed:** the tick-and-change bars on the Downtime and Shift logs tabs. Review & approve keeps its tick-and-approve bar.

**Not scheduled to run.** For a machine that sat shut down for a whole shift (no orders, no people, a holiday), open its log in the History builder and choose *Not scheduled to run*.
- **The whole log becomes planned time,** the same as time outside the shift schedule.
- **Its stops are removed,** each kept in the history.
- **Uptime, OEE, the reports and Grafana leave the time out.** The shift report lists it under *Breaks and planned time*.
- **It can be taken back,** but the stops it removed don't come back.

## What's new in 1.9.30

**Scrap by reason.** List your scrap reasons in **Quality › QC checks › Scrap reasons** (e.g. Glue skip, Bad pleats, Media tear). "Other" is added at the end.
- **QC check:** the scrap box becomes one count per reason. The check keeps the breakdown, and its scrap is the total, which still comes off the MO's good count as before. Correcting a check (QC Log › Edit) corrects the breakdown too.
- **Quality report:** a new *Scrap by reason* summary for the period and line. Scrap logged before reasons were set, or with none, shows as "No reason given".
- **No reasons listed:** the check asks for one scrap count, as before.

**Line rate chart: the goal line stands out more.** It's now a bolder green dashed line, with a label at its right end that reads like *Speed 172 – Goal 180*.

**Admin › Connections › Machine data is laid out in four numbered sections:** 1 Where the readings are, 2 Values from the machine, 3 Uptime, 4 Errors and alarms.
- **Shorter labels**, with the details in notes under each field.
- **Each value shows its own filter** from the Connector builder (e.g. *rows where source = BARB_ppm*), so a tag-per-row set-up reads correctly on this page.
- **Pleats per filter is shown** when it's read.
- **A separate table for the run signal or the alarm log** is picked before its columns.
- **"Count filters from the speed"** only shows when the machine has no counter.

**Pleats per filter can have its own filter** in the Connector builder (e.g. `source` = `BARB_pleats_per_filter`), like the other inputs. Without one, it read the same rows as the speed, and the machine's readings weren't counted.

## What's new in 1.9.29

**OEE uses throughput, with speed beside it.** Performance now has two parts, shown side by side in Reports (the OEE box, a *Throughput* column next to *Speed*, and the CSV) and on the wall screen:
- **Speed %:** how fast the machine ran while running, against its rated speed (as before).
- **Throughput %:** filters made while running, against what the rated speed makes of each filter. That's its pleats per filter (pleats per minute), or its mm per part (mm per second). At 300 P/m, a 20-pleat filter's ideal is 15 a minute and a 30-pleat filter's is 10, so more pleats isn't counted as a loss.

OEE now uses throughput. When it can't be worked out (no counter, or a part without a pleat count in Part data), OEE uses speed, and the OEE box says so.

**Reading the two together:**
- Both lower by the same amount: the machine was slowed on purpose.
- Speed fine but throughput lower: filters didn't come out at the speed it ran.

**Each filter can have its own speed.** Quality › Parts & specs has an *Own speed* column, in the machine's speed unit. Set it for a filter that's meant to run slower (or faster) than the machine's rated speed. It then sets that filter's:
- Scheduler run time (instead of the rated speed or the cost sheet's speed);
- Speed and Throughput targets, so a filter run at its own speed scores 100%.

Leave it blank to use the machine's rated speed.

**The machine's own pleat count.** Admin › Integrations › Connector builder has a new optional input, *Pleats per filter*, for a machine that reports its recipe's pleat count (e.g. `BARB_pleats_per_filter`). Each minute keeps it, and Throughput and counting filters from speed use it instead of Part data's pleat count. A machine that doesn't report it just leaves the input empty.

**Filters per minute in Reports:** a *Filters/min* column (filters made per running minute), also in the CSV and under *Average speed*.

**Split a stop on the kiosk.** On the Downtime page, maintenance and shift leads have a **Split** button on each stop. Use it when part of a stop had another cause (part changeover, part maintenance): pick the time the cause changed. The first part keeps its reason and the second part gets its own.

**Reports:**
- The picked period button (Today, This week, This month, This year) is highlighted.
- Hovering or tapping the ⚠ next to an OEE explains it: the machine data covers too little of the planned time, so minutes with no readings counted as not running and the OEE reads too low.

**Scrap in OEE's quality:**
- Scrap logged during a run (QC checks, disapprovals) now counts in Reports before the run is closed.
- A run closed by **End shift** now keeps its scrap. It was recorded with none, so that scrap never reached Reports.

## What's new in 1.9.28

**Scheduled breaks and lunch no longer count toward a changeover.** A changeover's time now leaves out the breaks, lunch and authorized downtime scheduled during it, the same way stops already did. A changeover from 11:30 to 12:40 with lunch at 11:45–12:15 is 40 minutes, not 70.
- **Where it applies:** the changeover downtime, the changeover's time in Supervisor › Changeovers (against the line's target), Red flags, the Scheduler's estimates from past changeovers, and the live "over by" on the kiosk.
- **Lunch the line runs through still counts:** the line is meant to be working then.
- **The start-up allowance at the start of a shift counts too:** setting up then is changeover work.
- **Earlier changeovers keep the times they were recorded with.**

**The changeover goal can be set in Admin › Machines.** A *Changeover (min)* column sits next to Rated speed. It's the same number as on Scheduler › Lines & Shifts: the time the Scheduler reserves between different parts and the target in Supervisor › Changeovers.

## What's new in 1.9.27

**Submit quality issue.** The run screen has a **Quality issue** button. The operator picks what's wrong (from Quality › QC checks › Quality issues), takes pictures of the filter, and taps where the problem is on the running part's 3D model: the spot is marked, and the feature there (media and pleats, band, glue bead, foam or inkjet print) is filled in. It can also be picked from a list, which includes size and pleat count. The issue:
- is listed in **Quality › Quality report** (Show: *Submitted quality issues*) with its pictures, and **Mark reviewed** clears it;
- shows in the line's alarms until Quality reviews it (or for 12 hours).

**Operator counts beside the machine's, and a supervisor's approval.**
- **End order:** the operator's final count for the run is kept beside what the machine data counted.
- **End shift:** on a machine whose counter the suite reads, the operator types what the machine's counter reads. It's kept beside what the machine data last read, as a backup if the logger misses data.
- **Supervisor › Review & approve:** the day's closed shift logs with the operator's numbers beside the machine's. A difference shows in red. Correct a log with **Edit**, then tick it and **Approve them**. Who approved and when is kept on the log. Approved logs leave the *Waiting for approval* list, and an approval can be taken back.

**Supervisor › Red flags.** Shift logs with high downtime, long changeovers, and stops close together, listed by line and one by one, with a link to each shift. Set the limits in **Quality › Quality report › Red flag limits**: downtime % of a shift log, changeover minutes, and minutes between stops. A limit left blank turns that flag off.

**Data stream viewer.** Admin › Connections › Machine data has a **Data stream** section on each machine read from a database table. Open it to see that machine's newest rows as they come in, newest first, with every column of the table. Each row is marked with the input that reads it (speed, filters cut, run signal…). It refreshes every 10 seconds while open and stays open when the page refreshes.

**Maintenance on the kiosk shows only the line's own requests.** Each line's Maintenance page, its counts, the menu badge and the alarm list now show only the requests for that line. The Maintenance section (Maintenance › Work orders) still shows every line.

**Stops logged before 1.9.26 across a run-through lunch are split too.** When the server starts after this update, stops that cross a lunch the line runs through and have no reason yet are split where lunch starts and ends, like new stops. Stops that already have a reason are left as they are. This happens once.

**Line rate chart.**
- **Scale:** the top of the chart follows the machine's rated speed (Admin › Machines). A reading more than 3 times the rated speed is a bad one (a wrong row, or a counter read as the speed), so it's drawn at the top edge instead of flattening every real reading. Hovering over it still shows its real value.
- **Unit:** the chart, its heading and its readings use the machine's own speed unit, e.g. *Parts per minute* on John Sr, instead of always *Pleats per minute*.

## What's new in 1.9.26

**The kiosk menu can shrink to icons.** Each page in the menu has an icon. On a wide screen the menu button (☰) switches the menu between icons only and icons with names. Each screen remembers its choice. On a phone the button still slides the menu in and out.

**Downtime during a lunch the line runs through is kept apart.** On a line set to run through lunch, a stop is split where lunch starts and ends. A stop from 11:45 to 1:00 with lunch at 11:45–12:15 becomes two downtimes, 11:45–12:15 (marked *During lunch (run through)*) and 12:15–1:00, each with its own reason. Lines that stop for lunch are unchanged: lunch isn't downtime.

**Machine data from the Mec-Vil PLC loggers.**
- **Lifetime counters:** Admin › Machines › *The counter value is* has a new choice, **A lifetime total (operators can't clear it)**. It counts like a running total, but the changeover has no *Clear the parts counter* step for that machine and Finish doesn't wait for it. Barbara's counter is one.
- **Counter resets:** when a running total goes down (reset or rolled over), what it reads now is counted as made since the reset. Before, those filters were lost.
- **Speed and counter mixed up:** a machine card warns when pleats per minute and filters cut read the same column of the same row. In a table that keeps one value per row (`source = BARB_ppm`, `BARB_filter_count`…), each value needs its own filter, set in Admin › Integrations › Connector builder; without it the counter read the speed's rows and counted millions of filters.
- **Nothing is logged from mixed rows:** while a machine's values share a column with no filter of their own (part way through setting it up on Admin › Connections, for example), its readings aren't counted. It shows as no data, with the reason, until each value reads its own rows.
- **Connector builder keeps each machine on its own card:** when every machine is in one table, a machine without a card of its own takes the card named for it, or one no other machine uses, not simply the first card that matches.
- **Rewiring the counter** (another column, table, filter or kind) starts its counting afresh, so the first value from the new place isn't counted as filters made.
- **Connector builder lays its cards out so wires don't cross:** source cards sit in the order of the boxes they feed, and each card's wired columns come first, in the order of the inputs they go to.
- **Admin › Connections no longer flickers** when the page refreshes: the other sections showed for a moment each time.
- **Alarm code 0:** in a machine's alarm log table every row is an alarm, so code 0 (word 0, bit 0) is kept. Only a row with no code and no message is skipped, plus any codes listed under *Rows to skip*.

## What's new in 1.9.25

**Maintenance, redesigned along the lines of MaintainX.**
- **Work orders** (was Pending requests): a compact list on the left (status, assigned, due, how long it's been open, line-down first) and the work order picked open on the right, with everything you do to it. Completed works the same way.
- **Board:** a column per status (Open, Reviewed, In progress, Waiting on parts, Completed in the last 7 days), a card per work order. Drag a card to another column to change its status. A work order that can't be completed yet, such as one with checklist steps left, says why. Cards show who it's assigned to, when it's due, and parts readiness.
- **Procedures:** reusable step lists.
  - **Fix guides:** step-by-step instructions for fixing a problem. A work order shows the fix guides for its issue, its equipment (or the equipment type it follows) or an error code in its notes.
  - **Checklists:** for a PM or an inspection.
  - **Adding one:** **Add its steps to the checklist** puts the steps on the work order. A step can be a tick, **Pass / Fail**, a **reading** (e.g. psi) or a note to read.
- **Parts readiness:** a PM that needs parts shows **parts 2/3 ready** on the PM schedule, on its work order (part by part: Available, Short or Out of stock) and on the board. It counts what's on hand less what other work orders have reserved, so a missing part shows before the downtime is scheduled.
- **A part, opened:** click a part's name in Inventory for its page beside the list.
  - **Details:** number, maker's part number, location, cost, value on hand, what it goes on (its bill of materials), the PM tasks that use it, and the work orders it's reserved for.
  - **Usage history:** every use, receipt and count, with use over 30 days, 90 days and 12 months, the monthly average, and about how many days the stock will last.
- **An asset's spare parts:** its Parts tab lists the spare parts that go on it (its bill of materials) with their stock.

**Maintenance › Assets: equipment types.** Set up a kind of equipment once, such as a Mec-Vil Bander, and keep every one like it the same.
- **Make a type:** on an asset, open **Equipment type** › **Make a type from this**. It copies the asset and everything under it, with their PM tasks, meters, calibration settings and spare parts, as the type. The asset then follows it.
- **Put it on a line:** open the type (listed under **Equipment types** at the bottom of the equipment list) and use **Copy to…**. The copy follows the type.
- **Link existing ones:** for one already on a line, **Link it to a type**. Pieces under it are matched by name. Nothing on it changes.
- **Change the type, then push:** edit the type, then **Push to everything that follows it**. This covers its calibration interval and range, make and model, notes, PM tasks and their parts, meters, spare parts, and new pieces added under it. Every asset that follows it gets the change.
- **An asset's own values:** a field changed by hand on one asset is kept as its own and isn't pushed. The asset shows what it keeps; **Follow the type again** drops those. **Stop following** unlinks it.
- **Never pushed:** what belongs to the one physical piece: tag, serial, install date, calibration results, history and meter readings.
- **Kept off the lines:** a type's own PM tasks and meters never come due, and it isn't counted with the equipment or shown in the machine pickers.

**In-house numbers.** Look up equipment and spare parts by your own number instead of the exact name or model.
- **Assets** get a number in their Tag: line, kind and count, such as BAR-M01 (Barbara's first machine), BAR-A07 (an assembly), BAR-C112 (a component) or BAR-G03 (a gauge). New assets and copies get one by themselves. **Assets › Assign numbers** gives one to every asset that has no tag yet; tags already set are kept. The number stays with the piece if it moves to another line.
- **Spare parts** get an SP number (SP-00042), shown before the name. Parts already on file are numbered when this update installs.
- **Searching:** type the number in the Assets or Inventory search. The kiosk's machine list shows asset numbers too.

**Assets › Information.** Each asset keeps its ratings and details on hand: air flow, air pressure, watts, amps, volts, phase, frequency, power supply, motor HP, breaker or fuse, air fitting, lubricant, weight, dimensions, and manuals. You can also add your own rows (e.g. belt size). Fill them in on **Edit asset**; they show on the asset's Overview.

**Each asset's own issue list.** On **Edit asset**, list the issues a request can pick for it, e.g. a bander: Air / pneumatics, Band not sealing (no Pleater jam).
- **What's under it:** pieces under an asset use its list unless they have their own.
- **Without a list:** an asset with no list anywhere above it uses the plant's list.
- **On the kiosk:** **Call maintenance** switches the Issue list to the picked equipment's.
- **Equipment types:** they push Information and the issue list to everything that follows them.

**Call maintenance (kiosk and Maintenance): pick exactly what's broken.** The machine list now shows everything in service on the line, not only its machines. That includes assemblies, components and gauges, as their path (Barbara › Bander › Glue Head RH). The request is filed against that asset and shows in its history.

**Inkjet on the line screen, with an automatic check against the filter.** Set up each line's inkjet in **Admin › Machines › Inkjet**: the database its data goes into, the table, the column that marks the newest row, and which column holds each value.
- **What operators see:** the printed message, job name, print orientation, print count, ink and makeup levels (with a low warning), status and faults.
- **The check:** the job name and orientation the printer reports are compared with the running MO's filter in the 3D viewer (Inkjet: **Print job name**, a new field, and Orientation).
- **When they don't match:** the line screen says what's different and asks the operator to check the printer and the parts. **Verified** is logged with their name and clears it until the job, the orientation or the MO changes.
- **Faults and low ink or makeup** show as warnings on the line screen.

## What's new in 1.9.24

**Maintenance › Error log.** Every error code the machines report, in one place.
- **The list:** each code with how many times it showed, on which lines, when last, and for how long. A code showing right now is at the top. Filter by machine, period or a code or word.
- **One code:** open it to see each time it showed.
- **Replies:** say what you found and how you fixed it, for one of those times or the code in general.
- **Suggested fix:** the latest reply shows at the top of the code whenever it comes up again, on any line, so the next person starts from what worked last time.
- **Who can reply:** replying and removing a reply need the permission to work maintenance requests. Replies are kept in a new table, `hmi_error_fixes`.

**Reports: availability counts only running time inside planned time.** Running between shifts (No shift) or through a break or lunch was counted as running against the planned hours, so a line could show more hours running than planned (61.6 h of 60.5 h) and 100% availability. Availability now counts only the running minutes inside planned time. The Availability tile shows any running outside it separately ("… more running outside it"). The Running column still shows all the time the line ran.

## What's new in 1.9.23

**Maintenance › Assets: Copy to….** Copy a machine, assembly or component, with everything under it, to another line or under an asset there, instead of adding it all again by hand.
- **What's copied:** names, types, make and model, notes and the calibration interval, in the same tree.
- **Also copy (ticked by default):** its meters (starting at 0), its PM tasks with their parts (counted from today, with the same shifts and who does them), and the spare parts that go on it.
- **Not copied:** the tag, serial number, install date, calibrations and history. Those belong to the one piece of equipment, so add the tag and serial on the copy. Retired assets under it are left out.

**Reports: today's availability is right.** A report for a period still under way (today, this week) counted the planned time for the whole period, hours still to come included, so at 11 am a line running well showed about 22% availability. It now counts the planned time up to now.

**A line with no machine data stops getting empty shift logs.** A line with no machine feed (Admin › Connections: Not connected) and nobody logged in kept getting a new log every shift, at 0 made and 100% uptime. Now its log closes at the end of the shift and the next one starts only when readings come in or someone starts a shift. A log with no machine readings shows — for uptime and downtime instead of 100% and 0 min.

**History › Edit: the shift is picked from a list.** The shift of a shift log or changeover is chosen from the plant's shifts (and No shift), so it can't be mistyped.

**Changeover: clear the parts counter.** When the next MO is picked, the changeover screen reminds the operator to reset the machine's parts counter to 0.
- **Checked:** on a machine whose counter the suite reads, **Finish changeover** waits until it sees the counter cleared (within a minute of the reset). It says what the counter still reads.
- **Never stuck:** with no machine data coming in, it can't be checked and doesn't hold up Finish.
- **Admin › Rules › Clear the parts counter at a changeover:** Check it's cleared (the default), Remind only, or Off.

**Line status: choose how each line's "target so far" is worked out.** In Admin › Rules › **Target so far**, each line picks one:
- **Rated speed × efficiency:** as before. **Expected efficiency** is now on the Rules tab too, under Line status targets (85% unless changed).
- **Its average (last 30 days):** what the line made per scheduled minute over the last 30 days, stops included. The Rules tab shows each line's average.
- **A rate I set:** the filters per minute you type.

**Filter Catalog: a flagged filter shows Needs review** in its status until the flag is cleared.

**History › Shift logs: change or delete many at once.** Tick shift logs (the box at the top ticks the whole page, Shift-click ticks a range), then:
- **Change them:** set the operator and/or the shift on every ticked log, such as the operator who ran without logging in.
- **Delete them:** remove old or bad data from every report.
- **Why:** each change and deletion is kept in that log's history with the reason you give. A log that's still running is left alone.

**Maintenance › Assets: the mouse wheel scrolls the page** when the pointer is over the equipment list or the asset panel and that panel has nothing more to scroll.

**History: changing a date shows the list for it.** Picking a date, a line or the tick box updates the list at once. Typed words (operator, MO) still wait for Enter or **Show**.

## What's new in 1.9.22

**Admin: Remove and the other "Are you sure?" buttons work again.** Confirming Remove on a machine (and every other Admin action that asks first) said **Unknown action.** and did nothing: the button sent the dialog without the action. It now removes the machine.

**Closing an order that's running on two machines keeps each machine's count.** The Close order window shows one running machine. The numbers typed there (made, scrap, rolls) are now that machine's only. Any other machine running the same order ends its run with what it counted and the scrap logged. Before, both runs got the typed numbers, so one stage's total could lose parts.

**Renaming a machine carries everything over.** Its maintenance assets and meters, work-instruction read marks, inventory **Goes on** ticks, alert contacts' lines and notices' lines now follow the new name. Before, those stayed under the old name and the alerts for that line stopped.

**Admin lists: an edit from a screen that wasn't refreshed is refused.** If two screens have Checklists or Downtime reasons open and one removes or moves an item, the other's ✕, ↑ ↓ or rename says **The list changed on another screen. Refresh and try again.** Before, it changed whichever item had moved into that place.

**PM tasks: which shift does it, and when.** In Maintenance › PM schedule, **Who does it** replaces the "Operator does it at shift start" box:
- **Maintenance (a request):** a request opens when it's due, as before.
- **Operator, at shift start:** it's on the line's Start shift checklist when due (tasks that had the box ticked are set to this).
- **Operator, at shift end:** it's on the End shift window when due. Ticking it there logs it done, like at the start.
- **Which shifts:** tick the shifts it's for, such as only 2nd shift. None ticked means any shift.

**Maintenance › Assets is an equipment workspace.**
- **Equipment on the left, the asset on the right.** The equipment is listed by machine, with what is under each asset; open and close each level. Pick an asset and its details load beside the list, without leaving the page. Each side scrolls by itself.
- **Search and filters:** search by name, tag, serial number, manufacturer or model; show only In service, Out of service, Retired, PM due or Calibration due. A match stays in its place, with the assets above it shown greyed.
- **Counts above the list:** total assets, in service, out of service, with open requests, with PM due, and instruments with calibration overdue or failed. A warning belongs to the asset it is on: a machine is not marked failed because something under it needs attention.
- **Tabs for each asset:** Overview, Work history (requests with status, who it is assigned to, dates and cost), Preventive maintenance, Parts, Events and, for instruments, Calibration. An asset's lists include what is under it.
- **Add / Edit asset** opens in a panel at the side, in sections. What is wrong shows under the field, and what you typed is kept. **New maintenance request** on an asset opens a request that names it.
- **Status: In service, Out of service or Retired** (with the date). Taking an asset out of service or retiring it asks you to confirm, keeps all of its history, and is noted in its Events.

**Maintenance › Meters & readings: a tab of its own.** The meters moved here from under the asset list. Each shows its machine, asset, reading, whether it is read by hand or automatically, when it was last read and a status. Pick a meter for its reading history, a chart, its resets and the PMs that go by it. A reading that is missing, stale (not read by hand in 30 days) or was not a number says so, and is never shown as zero. An automatic meter says when the machine has stopped sending its field.

**Calibration hold.** An instrument that fails calibration goes **on calibration hold** until it passes again. Passing lifts the hold and nothing else: an instrument that was taken out of service or retired for another reason stays that way. Before, any passing calibration put the instrument back in use. Instruments that are out of use today because of a failed calibration become "on calibration hold" with this update.

**Assets: safer records.**
- An asset cannot be put under itself or under something that is under it, and an asset under another is always on that asset's machine (the machine fills itself in). Moving an asset moves what is under it. Two assets cannot have the same tag.
- An asset already in the wrong place is listed with what is wrong, so it can be put right.
- **Delete** (Edit asset) is only for an asset added by mistake: one with nothing under it and no history. Otherwise it says what the asset has, and nothing is removed.

**Maintenance › Meters & readings: change a meter.** Each meter has **Change** under it: its machine, name, unit, asset, how it's read (by hand or from a machine data field) and **In use**. Its reading and the PMs on it stay as they are. Before, a meter could only be added.

**Behind the scenes:** the server's command code is split into one file per topic (shifts, changeovers, QC and maintenance, parts, people, machines, shifts and breaks, settings, connections, alerts). Nothing changes on the screens.

## What's new in 1.9.21

**Reports load in a second.** A month's report took about 16 seconds and a year's about 40 while it worked out the planned time again for every bar. It now works it out once per day, with identical figures, so a month comes up in about half a second.

**Reports: clearer tiles, and when the figures are from.** The Availability and OEE tiles show their number full size again, in red / amber / green (they had shrunk to caption-size grey). A line above the tiles says **Figures as of** the time the report was worked out.

**Filter Catalog: Download CSV, and a proper empty library.**
- **Download CSV** above the list saves exactly the rows showing, as searched, filtered and sorted.
- With no filters in the library yet, the list says so and where filters come from (the 3D viewer, one at a time or from Excel). Before, it said "No filter matches. Clear the search", with nothing searched.

**Admin › Audit log.** Every change made in the suite, in one place: who, when and what.
- **Filter it:** by date range, person, kind (Settings, People & permissions, Orders & schedule, Maintenance, Work instructions…) and words.
- **Page through it:** 100 entries a page.
- **Download CSV:** every entry for those filters.
- New entries record their kind; older ones show as Other. Admin › Overview's "Recent changes" has a **See all** link to it.

**Work instructions: what changed between revisions.**
- **What changed · rev 1 → rev 2** shows the steps added, removed and moved, the wording changed word by word, and the parameters changed.
- **When it's open:** an approver looking at a draft sees it open, comparing the draft with the approved one. For an old revision, it compares with the one before.
- **Start a draft from rev N:** on each revision, a button starts a new draft from that one's steps, photos and parameters. The approved one stays in effect until the draft is approved.

**Scheduler: due dates on the board.** Each scheduled MO has a dashed **Due** marker on its line at its due date. It's red when the run finishes after it.

**Pending requests: line down first, and several at once.**
- **Line down first:** high-priority requests sit at the top under **Line down · high priority**, above the others.
- **Several at once:** tick requests, and a bar sets one status (and note) for all of them, such as Completed or Cancelled (entered by mistake). Each is still checked on its own; any that can't change are listed.

**Work instructions:** the floating Save bar no longer covers the last step's buttons.

## What's new in 1.9.20

**Speed charts show the reading under the mouse.** Hover over a speed chart (the Operator Kiosk's run screen and the Data Kiosk) to see the time and pleats per minute at that point. On a touch screen, tap the chart. Nothing shows over gaps where no readings came in.

**Machines on a line in the machine lists.** Add each machine a line is made of (pleater, bander, L-sealer…) in **Maintenance › Assets**, with Kind **Machine / equipment** under the line. New request (here and on the kiosk), PM tasks and Use on a machine then list them under the line as **Barbara › P7 Pleater**. Picking one records the line and that machine (the request's or task's asset), so each machine keeps its own history.

**Cancel a request entered by mistake.** On a request, set the status to **Cancelled (entered by mistake)** for tests and duplicates. It drops out of every list, count and report (Pending, Completed, reliability, the kiosk, the Data Kiosk, the Supervisor). **Completed › Show: Cancelled** lists them, to put one back.

**PM tasks the operator does at shift start.** On a PM task, tick **Operator does it at shift start**.
- **When it falls due:** no maintenance request opens. It shows on that line's Start shift screen under **PM due on Barbara**, with its steps.
- **Ticked at Start shift:** it's logged done by the operator, the same as completing its request, and it shows in PM history.
- **Not ticked:** it stays due and shows at the next shift start.

**Maintenance: New request from Pending requests.** **+ New request** at the top of Pending requests makes the same request the Operator Kiosk sends: machine, issue, priority, what's wrong and pictures.

**Inventory: what each part goes on.** Add an item and Edit have a **Goes on** checklist: each machine (and the other equipment Maintenance lists) with its equipment, assemblies and components from the Assets tab under it. Tick where the part fits.
- **In the list:** the item shows "Goes on" with those machines and assemblies.
- **Find:** also searches by machine or assembly name.
- **Use on a machine:** lists the machines it goes on first, marked ✓.

**Filter Catalog search suggests as you type.** Start typing in the search box and it lists what you can use: sizes to compare (pleats, ph, length, width, height, sb, rev, each with its range in the library), and media, features, glue, screws, helix, part numbers and "flagged". Use the up and down arrows, then Enter or Tab, or click a suggestion.

**Work instructions: cases you can add and remove, and where each goes next.**
- **Cases:** a step that's "only if it changes" has as many cases as you need. Use **+ Add case** and each case's **✕**.
- **Then:** each case can carry on to the next step, **go to a later step** (the steps between are left out), or **carry on in another work instruction** (its approved steps replace the rest of this one). Moving steps around keeps "go to step" pointing at the same step.
- **Why it reads that way:** the preview and the kiosk say which case fit, or that everything compared stayed the same, and where it went next. Before, the note always said "Same as the filter before".
- **Typos in names are corrected:** a mistyped name in a step's `{…}`, a compared name, a parameter's Target / Min / Max formula, or a Show when / Not for condition is changed to the one meant when it's close to just one (`{Hlix #}` → `{Helix #}`). Saving tells you what it corrected, and the preview shows it first.
- **Yes / no questions:** **❓ + Add yes / no question** puts a question among the steps ("Is the helix worn?"). For **If Yes** and **If No**, pick where it goes: carry on, go to a later step, carry on in another work instruction, or skip the rest of this instruction. On the kiosk the operator taps **Yes** or **No**. The steps for that answer appear, steps after an unanswered question stay hidden, and only the steps that show count toward finishing. The answer can be changed. In the preview, answer it to walk each way through.
- **Variables down the left:** in the editor, the variable list sits in its own column on the left, with search at the top. The mouse wheel over it scrolls just the list, and it moves down with the page as you scroll the steps. Click a variable to put it where you were typing, or **drag it** into a step, a compare box, or a Target / Min / Max box. It's written the way that box takes it.
- **Text from formulas:** `[Pleat height (mm)] + [Media type]` gives **23 Particulate** (+ joins text with a space), and `[Pleat height (mm)] & "mm"` gives **23mm** (& joins with no space). This works in parameters and in `{…}` in steps. Text that's a number, like a Screw # of 8.1, still adds as a number.
- **Also read suggests as you type:** in the New dialog and in Details, typing a WI number or part of a title lists the matching instructions that are in effect.
- **A refused save keeps your work:** if a save is refused (for example a name that can't be found), the editor comes back with everything you typed and says why. Before, it went back to the last saved draft.

**Reports by operator.** Reports has **Break down by: Operator** for people with the new **See operators' numbers** permission (shift leads and Admins to start with; change it on the Permissions page).
- **Each row is a person:** filters made, running hours, rate, uptime, speed, downtime and its top reason, scrap, QC pass and MOs finished, for the lines, shift or MO and period you're looking at. Records from shifts nobody logged into are **Nobody logged in**.
- **Click a person** for their own report. It works like the usual one (chart, downtime reasons, drill into lines, shifts and MOs) using only what was logged while they were on the machine. ✕ goes back to everyone.
- **Wages** are never shown per person.

## What's new in 1.9.19

**End Band, Arts & Crafts and Glue Bead machines on the Operator Kiosk.**
- **The setting:** Admin › Machines › **Lines after the pleater** has a **Machine with operators** box for each line. Ticked lines (JSR and William, for example) leave Stations and run from the Operator Kiosk like a pleater. Each gets its own screen address, and they have shifts, downtime, their stage's QC check, changeovers, rolls and reports.
- **Their orders** are their stage's jobs on the Scheduler, including orders whose pleating is already finished.
- **What they make** counts toward that stage's progress on the order, the same number Stations used to log. It never adds to the pleated count.
- **End order** has **End Bands complete for this order** in place of Close this MO. It finishes the stage and leaves the order open for its other stages.
- **Training:** train operators on these machines on the Team page. Every line starts as a station, so nothing changes until you tick it.

**Change one day in the Machine schedule.** Open a day in the calendar, then **More for (shift) that day**:
- **Breaks & lunch:** different times that day only.
- **Planned downtime:** e.g. a safety meeting or maintenance. It isn't counted as downtime, and the Scheduler plans around it.
- **Machines running:** untick a machine that won't run that shift that day.

**Run without an MO when nothing is scheduled.**
- **Operators:** when a line has nothing on its schedule, they can type the filter number they're running at Start shift or at a changeover's Next MO. It runs as NOMO-…. With MOs lined up it's still a supervisor's call.
- **Supervisors:** Supervisor › MO runs › **Runs without an MO** lists these runs, running or finished, each with **Assign MO**. Everything made moves to that MO: count, scrap, rolls, QC checks, downtime and run records. A line still running it runs the MO from then on.

**Work instructions: "Only if it changes" with cases.**
- **Several values:** a step can compare several values, e.g. Helix # and Screw #.
- **Cases:** each says which values stay the same and which change, and what to say then. For example, "helix changes, screws stay the same: keep the screws, change the helix".
- **Insert variable** adds to what a step compares instead of replacing it.
- **New work instruction:** it has the searchable Insert variable picker.

**Scheduler Day view shows one day at a time.** ‹ and › go to the day before or after, and the heading names the day (Today, Tomorrow or Yesterday). The scroll bar no longer jumps to the middle.

**3D viewer:** each mouse-wheel click zooms a steady step, and the view can't zoom through the filter or lose it.

## What's new in 1.9.18

**Admin opens on an Overview.**
- **What needs a look:** a list at the top, each item with a button to the page that fixes it. When nothing does, it says everything the suite checks is working.
- **At a glance:** the minute ticker, backups, the version and any waiting or failed update, sensors and cameras, server errors in the last 24 hours, and disk space.
- **Machines and connections:** each machine's data feed, and every connection and data source with its last answer and any error.
- **Quick actions:** **Back up now**, and shortcuts to Machines, Connections, Permissions, Alerts, Updates and Health. You only see the ones you're allowed to use.
- **Layout:** the pages list sits against the left edge of the screen with the page centred beside it, and pages are indented under their group.

**Close an order as a supervisor.**
- **Close (cancel) an order** from Scheduler › Orders or the operator kiosk, even when no shift is started on its machine. It needs the new **Close and reopen orders** permission (shift leads and Admins).
- **If it's running,** that run ends with the machine's count, which you can correct, plus scrap and optional rolls used. The machine keeps recording with no order.
- **What closes:** the order and its stage MOs, and all of its jobs come off the Scheduler board. The reason is logged.
- **Reopen** brings an order back, unscheduled. Scheduler › Orders lists the recently closed ones.

**Sizes in mm.** Admin › Rules › **Show filter sizes in mm** shows filter sizes in mm on the run screen, Part Info, the drawing, QC checks and the QC log. Operators type QC measurements in mm too. Part data itself stays in inches.

**Rules page.** The rules are grouped into Downtime, Changeovers, QC checks, Media rolls, Maintenance and Screens, one setting per row with its unit. The 0/1/2 settings are now plain choices (Off / Ask / Require).

**Part Info shows the filter in 3D** where the drawing was, with its information sheet under Dimensions. Filters that aren't in the 3D library still show the drawing. The separate 3D Model page is gone; its address opens Part Info.

**Filter Catalog.**
- **Status cards:** Complete, Needs review, Incomplete and Flagged. Click one to show only those filters.
- **Search:** part, customer, media or feature, and sizes like `pleats>28` or `height:25-30`. There are also Media and Feature pickers.
- **Columns:** every column sorts, and a new **Features** column lists foam, glue beads, pull tab, scoring, fold-over, end bands and inkjet.
- **Details panel:** click a filter for its specifications, tolerances, information sheet, 3D model and revisions.

**3D viewer.**
- **Full width:** on a wide screen, the part library and info sheet open beside the model instead of under it.
- **Flags:** flag a filter with what needs changing. Anyone signed in can flag; clearing a flag needs Quality settings. Flags show in the catalog, the library and over the model.
- **Revisions:** each saved design change adds 1 to the filter's revision and records what changed (e.g. "Pleat count 28 → 30"). The viewer asks for a note on why right after the save. Existing filters start at Rev 0.

**QC checks.**
- **From the 3D library:** a QC item can measure any number in the filter's 3D library, with a tolerance in mm. The operator sees that filter's value as the target.
- **Names:** every QC item has an editable name, which is what operators see.

## What's new in 1.9.17

**Admin has a sidebar.**
- **Grouped pages:** Plant setup, Integrations, People & access, Monitoring, Notifications and System. Each group opens and closes, and the page you're on is marked.
- **More room:** **Pages** hides the sidebar on a desktop. On a tablet it slides in as a drawer. This screen remembers your choice.
- **Find a setting:** type in the box at the top of the sidebar (or press **Ctrl+K**, or **/**). It searches page names, what each page is for and common words like "timeout", "PIN" or "rollback". Arrow keys and Enter go straight to the page.
- **Where you are:** each page shows a "you are here" line (Admin › Plant setup › Rules), its name and a line on what it's for.
- **People & PINs:** under People & access, it goes to the Team page, where people and their PINs are set.
- **Same as before:** every address works (/admin/backup/ and the rest), and every page is still there with the same permissions.

**Work instructions.**
- **Insert variable:** a button beside Save replaces the separate dropdowns. It opens one searchable list with this instruction's parameters and the filter's data, and puts your pick into the field you were last in, written the way that field takes it:
  - `[Pleat height (mm)]` in a Target, Min or Max box or a condition;
  - `{Screw height}` or `{[Pleat height (mm)]}` in a step.
- **Lists in conditions:** Show when and Not for filters where take comma lists.
  - `[Side A thickness (mm)] = 2, 2.5, 3` means any of them.
  - `[Glue] <> "PUR", "hot melt"` means none of them.
  - Parts, Except parts and Also read already took commas.
- **Special cards between steps:** **⚑ + Add special card** places one of your Special note cards at a point in the steps.
  - **When it shows:** only for filters that meet the card's own Show when; otherwise that step is skipped.
  - **On the kiosk:** it's ticked in place and not repeated at the top of the checklist.
- **What was on the machine before:**
  - **The old value:** in a step, `{Screw #:was}` is the value for the filter the machine is changing from, so "Pull out the {Screw #:was} screws and install the {Screw #} screws" reads "Pull out the 8.1 screws and install the 9.2 screws".
  - **Only if it changes:** each step has this option. Pick what to compare (e.g. Screw # or Side A height (mm)) and what to say when it's the same ("Leave the {Side A height (mm)} side bands on the machine"). Leave that blank and the step is skipped when nothing changes.
  - **Preview:** it has a **Changing from** box to check all this.
- **Filter values by name:** `{Screw #}`, `{Helix #}` and the filter's other values can go straight into a step.
- **Animated GIFs:** they stay animated on steps, the kiosk and the preview. Their thumbnail in the editor is the first frame.
- **Preview layout:** the step comes first and bigger (larger text and pictures), with the settings below it.
- **Text settings:** a parameter can be text from the filter (Helix Size = `[Helix #]` → 24/32), which used to show an error.

**Media rolls per order.**
- **Scheduler › Orders:** each order has a **Rolls** box for how many media rolls it should take. Under it is how many the operators have logged so far ("6 of 10 used"); it turns red when they've used more than planned. You can also set it when adding an order by hand.
- **Operators log what they use:**
  - **End order** (at a changeover) and **End shift** with an order running ask "Media rolls used this run".
  - The note beside it shows how many are already logged against the plan, and how many roll tags were scanned during that run, as a check.
  - Each entry adds to the order's total, so an order run over several shifts or lines adds up.
- **Where it shows:** the run screen ("rolls 6 / 10 planned" by Good parts), the End of shift report (rolls for each order run) and the Supervisor data.
- **Required by default:** Admin › Rules › **Rolls used at End order and End shift** (1 required · 0 optional).
- **Not asked:** a shift closed automatically, or an order moved by the supervisor, records the run without rolls.

## What's new in 1.9.16

**Work instructions.**
- **Nothing you type is lost:**
  - the part-number check no longer leaves the page (it used to throw away unsaved edits);
  - the Save button shows **Unsaved changes**, with **Discard changes** next to it;
  - the browser asks before leaving the page while changes aren't saved.
- **Preview:** type a part number and press **Preview** to step through the instruction as the kiosk shows it, with its settings worked out for that filter. Use Next and Previous, the arrow keys, or "Show all steps".
  - **In the editor:** it previews what's there now, saved or not, and nothing is saved.
  - **On a revision:** it previews that revision.
- **Parameters in steps:**
  - **Values:** write `{Screw height}` in a step to show that parameter's value for the filter being run, with its unit (e.g. "Set the screws to 31.5 mm").
  - **Limits:** `{Screw height:min}`, `{Screw height:max}` and `{Screw height:range}` give its limits.
  - **Formulas:** `{[Pleat height (mm)] + 1}` works a formula out right there.
  - **Picking one:** "Insert a parameter" puts one into the step you were last in.
  - **Typos:** a misspelled parameter name is caught when the draft is saved.
  - **Where it shows:** the kiosk's changeover checklist and its Instructions page show the values.

- **Special note cards:** a new kind for short call-outs about something particular to some filters.
  - **When it shows:** give it a **Show when** condition on the filter's 3D-viewer data, e.g. `[Side A thickness (mm)] = 2`.
  - **On the changeover:** every changeover to a matching filter puts the card (its text and photo) at the top of the checklist. It must be ticked "I've read this note" before Start running, and ticking counts as reading it.
  - **Missing data:** if the filter's data isn't on file, the card still shows, marked as unchecked, so it's never missed.
- **Conditions:** any instruction can have **Show when** and **Not for filters where** conditions, plus **Except parts**.
  - **Comparisons:** conditions use = <> < > <= >=, and / or / not, yes/no settings (`[Side bands] = 1`) and text (`[Media type] = "carbon"`).
  - **Changeover checklists:** a changeover instruction with a condition is used only for filters that meet it.
  - **Preview:** it says whether an instruction shows for the part you type.
- **Also read:** an instruction can name others to read with it (WI numbers).
  - **On the changeover screen:** the list shows those, plus the Safety, Quality check and Operation instructions for the new part.
  - **Opening one:** each opens over the changeover, with Read and understood and Back to the changeover.
- **Variables come only from the 3D filter library.** The drawing is just a picture, so the Parts & specs values are no longer in the variable list.
- **The list:**
  - **What it shows:** the instructions in effect; drafts not yet approved are on their own tab.
  - **Adding one:** **New +** opens the new-instruction form and goes straight to the editor.
  - **If creating fails:** the form comes back with what you typed.

- **The editor:**
  - **Details at the top:** title, kind, machines, parts, when it shows and Also read.
  - **One Save:** it saves the details and the steps together, or neither if something's wrong.
  - **Always in reach:** the Save button stays in the bottom-right corner as you scroll.
- **Information sheet fields as variables:**
  - **Text fields:** glue, screw #, helix #, notes and every row you added to a filter's information sheet are variables, e.g. `[Glue] = "hot melt"` or `[Screw #] = 8.1`.
  - **Tolerances as numbers:** each tolerance also gives its plus and minus in mm, e.g. `[Tolerance – length minus (mm)]`.
  - **Values to review:** a setting the viewer still flags for review isn't used.

**Filter catalog** (Quality › Filter catalog, where Parts & specs was):
- **What it lists:** every filter in the 3D viewer's library, with its size, its information sheet (tolerances, glue, screw #, helix #) and how many values are left to review.
- **Opening one:** **Open** shows the filter in the 3D viewer.
- **Adding one:** **Add new model** opens the viewer's New filter form.
- **QC values:** the Parts & specs table that QC checks use is under "What QC checks use".

**3D viewer:** it fills the screen, so its bottom bar is in view, and the paragraph above it is gone.

**A tidier top bar, grouped by what you're doing.**
- **The groups:** Production (Operator, Packaging, Stations), Planning (Scheduler, Schedule), Oversight (Supervisor, Reports, Data Kiosk, Labor Budget), Quality, Maintenance and Admin.
- **Menus:** a group with several pages opens a menu and shows which one you're on.
- **Same as before:**
  - every address works as it did;
  - people only see what they may open;
  - machine screens locked to one page still show no bar.
- **Plant clock:** the bar shows the plant's time (the server's clock).
- **Ticker warning:** if machine data stops being read (the minute ticker hasn't run for 3 minutes or more), Admins and supervisors get a warning under the bar with a link to Admin › Health.
- **Groundwork for the Admin redesign:**
  - shared colours, spacing and touch sizes;
  - one set of status labels (OK, WARNING, STALE, OFFLINE, FAILED, HELD, RUNNING, DISABLED), each with an icon and a word, not colour alone.

## What's new in 1.9.15

**Changeover steps and settings now live in Quality › Work instructions, inside the suite.**
- **Where they come from:**
  - A changeover now uses the approved **Changeover** work instruction for the machine and the part being changed to.
  - An inkjet-only change uses an approved **Inkjet change** instruction.
  - When several apply, the one aimed most closely wins: an exact part over a pattern, and a named machine over every machine.
  - With no approved instruction, the standard checklists in Admin › Checklists are used as before.
- **No outside database:** the asset database is no longer used for changeover steps or machine settings. Admin › Changeover data is now **Part data** and covers part specs, drawings, tooling and 3D data only.
- **Saved steps become drafts:** steps the suite last read from the asset database can be turned into draft instructions with one button on the Work instructions list, then checked and approved.
- **On the kiosk changeover:**
  - Each step shows its caution, photos and videos.
  - The process parameters show as the settings to set.
  - The screen says which instruction and revision the steps come from.
  - Finishing the changeover counts as reading that revision.

**Formulas from the filter's own data.**
- Target, Min and Max can be a formula worked out for the filter being run, e.g. `[Pleat height (mm)] + 1` for a screw height 1 mm above the pleat height.
- **Where the values come from:**
  - the 3D viewer's part library (in mm);
  - Parts & specs (the drawing, in inches).
- **Writing formulas:**
  - Pick variables from **Insert variable**.
  - Each parameter has a **Description** ("1mm above pleat height") shown with the result.
  - A typo in a variable name is caught when the draft is saved.
- **Checking them:** **Check with a part number** shows what every formula works out to for a part.
- **When data is missing:** if a part has no value for a variable, the setting shows as missing, with the variable named. No value is guessed.

**One kind for changeovers.** The Setup kind is gone: every Setup instruction is now a Changeover instruction, with nothing else about it changed.

**Filter dimensions come from the 3D filter library.**
- **What's read:** Parts & specs reads each filter's numbers from its filter in Quality › 3D viewer, worked out as the viewer works them out and converted to inches:
  - pleats;
  - overall length (pleats × pitch, plus end bands and foam);
  - width (media width, plus side bands and foam);
  - pleat height;
  - side band height.
- **Values never entered:** a value the viewer still flags for review, or one that was never entered, isn't used. What was typed in Parts & specs stays; otherwise it's left blank.
- **The switch:** Admin › Part data › Filter dimensions switches between the 3D filter library (the new default) and the asset database.
- **Still from the asset database:** the drawing file link and rev, when Drawing file is wired.
- **Formulas:** they can use the filter's size too: [Overall length (mm)], [Filter width (mm)], [Filter height (mm)], [Pack length (mm)].

**Each filter's own tolerances.**
- **Read from the sheet:** the tolerances on a filter's information sheet (Tolerance – length, width, pleat height, e.g. "+1 / -2 mm" or "±0.5 mm") are read with its dimensions and used for its QC checks.
- **Fallbacks:** filters without one use Quality › Tolerances, then the part's Tol ±.
- **Where to see them:** Parts & specs shows each filter's sheet tolerances.

**Admin › Connections is easier to get around.**
- **Section buttons:** buttons at the top (Status, Machine data, Databases & accounts, S2K schedule, Paycom…) show just that section.
- **One machine at a time:** Machine data shows one machine's card, picked by name.
- **Status table:** it can be searched, filtered by type (machines, databases, other) and sorted with problems first.
- **Jump to a machine:** clicking a machine's row opens its machine data settings.
- **Remembered:** the choice is kept in the address (e.g. /admin/connections/?sec=machines&mach=Salvatore).

**Editing instructions.**
- Steps can be added, removed, inserted below another step and moved up or down. Parameters can be added and removed.
- **📷 Add photo / video** on each step: pick photos or videos (or take them on a tablet). They're shown on the step right away and saved with the draft.

**The most specific instruction wins.** When several Changeover instructions match, the kiosk uses the one aimed most closely; they aren't combined. Order: an exact part number (MG4062HP), then the longest pattern (MG4062* before MG*), then one for the machine before one for every machine.

## What's new in 1.9.14

**Maintenance is now a full work-order system (CMMS).**
- **Assets** (Maintenance › Assets):
  - Each machine's assemblies and components as a tree, plus gauges and instruments.
  - Each asset has its history: the requests on it, parts used, replacements, rebuilds and calibrations.
- **Work orders:**
  - **Planning:** each request can be assigned to a technician, with a due date and estimated hours.
  - **Workload** shows each person's open work, what's late and the hours they logged.
  - **Recording the work:**
    - Hours worked are logged on the request.
    - Failure code, root cause and remedy are picked from lists (Admin › Maintenance lists).
    - Outside (contractor) costs can be added.
  - **Cost:** each request shows parts at their cost when used, labor at one plant maintenance rate (Admin › Rules; no one's wage is used) and outside costs.
  - **Downtime:** each request shows how long the machine was down while it was open.
- **Checklists:** a PM's steps become the request's checklist, ticked off as they're done. The request can't be completed until every step is ticked.
- **Meter PMs:** a PM can fall due on a meter (knife cycles, glue-gun hours…), read by hand or from a machine data field. This is besides days, run hours and filters.
- **Calibration** (Maintenance › Calibration):
  - Each instrument's interval, as found and as left, result, the standard used and the certificate number.
  - A failed instrument is taken out of use until it passes again.
- **Spare-part reservations:**
  - Parts can be set aside for a request, and a PM's parts list reserves itself when its request opens.
  - Inventory shows what's reserved and what's free.
  - Using the parts on the request uses the reservation; completing the request releases what's left.
- **Maintenance windows** (Maintenance › Windows): planned maintenance time on a machine. The Scheduler plans no production in it, and the kiosk counts it as planned time, not downtime.
- **Repeat failures:**
  - When a machine fails the same way 3 times in 90 days (Admin › Rules), Maintenance suggests a **corrective action**: one request to fix the cause.
  - Once it's open, new requests for that failure are attached to it instead of standing alone.
- **Reliability** adds downtime, hours and cost by machine and asset, with each one's top failures.

**Digital work instructions** (Quality › Work instructions).
- **Documents:**
  - Numbered (WI-001…), for chosen machines and parts (`MG40*`, `AQ12*`…).
  - Kinds: setup, changeover, operation, quality check, safety or maintenance.
- **Contents:** steps with cautions, photos and videos, and the approved process parameters (target, min, max, unit).
- **Revision control:**
  - Every change is a draft with a note on what changed and why.
  - Someone other than its author approves it (an Admin may approve their own). The revision before then becomes obsolete, kept read-only.
  - Every revision stays viewable.
- **On the kiosk:**
  - A new **Instructions** page shows the approved instructions for the machine and the part it runs (or is changing over to).
  - The banner says when there's one to read, and operators tap **Read and understood** for each revision.
  - Who read which revision can be downloaded.
- **Storage:** photos are kept in the database. Videos are saved as files in `media/instructions` in the suite's folder, so include that folder in your backups.

## What's new in 1.9.13

- **S2K posting posts each entry to the S2K MO of its stage.** S2K keeps one MO per stage of an order.
  - A pleater's MO runs go to the order's Stage 1 MO (1MG…).
  - End Band and foam Glue Bead lines (John Sr, William, the glue beads) go to its Stage 2 MO (2MG…/2AQ…). Packaging lines go to the finished MG…/AQ… MO.
  - Packed pallets go to the finished-part (packaging) MO, even when the tag carries another of the order's numbers.
  - Each stage MO is checked against S2K's own quantity and "still to make" for that MO.
  - Packaging is checked against what Stage 1 made good, allowing for products that use two stage units per finished filter.
  - The CSV has a Stage column and the S2K MO number with its current revision.
  - **Postings are kept as a record that's never edited.** If a station job, pallet or MO run changes after it was marked as posted (a new quantity, a completion undone, a pallet voided, a run deleted), the difference shows as a **correction** or **reversal** to post, even outside the dates shown.
  - When an order has stage MOs but not the one a line posts to (no 2MG… MO yet, say), its entries are flagged and held back, never posted to another stage's MO.
- **Counting without a counter is a per-machine switch** (Admin › Connections › Machine data): "Count filters from the speed when no counter is hooked up".
  - On (as before): filters = pleats ÷ pleats per filter.
  - Off: nothing is counted until a counter is connected, and the operator enters the count at End order.
  - A machine with a counter always uses its counter.
- **Counters that give filters per minute.** Machine data has a new setting, "The counter value is":
  - **A running total**, as before: each minute counts what the counter went up by.
  - **Filters made per minute**: each minute's reading is that minute's filters.
  - A per-minute value read as a total only counted when the rate went up (Salvatore showed 50 instead of ~860).
- **The machine's recipe times the MOs.** With the recipe coming from the machine's telemetry, an MO's run is tied to the recipe the machine was on when it began.
  - If the machine runs another recipe for 2 minutes in a row, the old filter can't still be running. The MO's time ends at the change, and what's made from then on is held for the next MO.
  - The kiosk shows "Recipe changed" until End order. The next MO gets the held filters and starts at the change.
  - At Start of shift on a line nobody was logged in to, the recipe change answers "when did it change over?" by itself.
  - An inkjet-only change keeps the same recipe, so it's timed as before (by the operator). A glance at another recipe (one minute) doesn't count.
- **A changeover done with nobody logged in.** When Start of shift finds the line ran another MO with nobody on it, it asks when it changed over:
  - **One of this shift's stops:** that stop becomes the changeover. What was made before it stays on the old MO, and what was made after goes to the new one.
  - **Now:** the line is still stopped for the changeover.
  - **Before this shift:** a supervisor is told to sort out the earlier logs.
- **Stations:** two screens starting work on one station at the same moment can't both start; the database allows one MO under way per station. Quantity updates no longer overwrite each other.
- **Maintenance inventory:**
  - A take-back pressed twice at once only credits the stock once.
  - A PM's parts list is only used once per request.
  - Requests now keep when they were completed. MTTR, PM on-time and "completed this week" use it, so a note added later no longer moves them.
- **Reports, OEE:**
  - Availability is now running time against **planned production time** (the Schedule's shifts less breaks) for the plant and each line, not against the minutes that happened to have readings.
  - When readings cover less than 90% of the planned time, the report says so.
  - An MO run spanning two days puts each day's share of its scrap and output on that day.
- **Quality, SPC:**
  - Cp/Cpk now use the within-process spread (average moving range ÷ 1.128). Pp/Ppk (overall spread) are shown beside them.
  - Capability from under 25 measurements is marked preliminary.
- **Admin › Health:**
  - "All good" now also checks data sources, sensors in fault or alarm, live video and the off-server backup copy.
  - The page lists what needs a look.
  - MariaDB off-server copies are labelled as a dump check, not a test restore.
- **Supervisor › Timeline:** when a busy period has more events than it can load, it says from when the list is complete instead of leaving some out silently.
- **Switch person:** the list of names is only given to a screen where someone is signed in.
- **Fixes:**
  - **Machine counts:** a push-feed machine with no counter now counts from its speed instead of recording 0.
  - **Ticker:**
    - A reading isn't stamped onto minutes being caught up.
    - A ticker that lost its lease no longer runs pulls, backups or video.
  - **Downtime:**
    - No more downtime entries that end before they start.
    - A stop, the QC due after a changeover and a pleats override carry into the next log at a shift or operator change.
  - **Changeovers:**
    - End order needs the count, as a whole number, and locks the MO while it updates it.
    - Picking up a passed-over changeover with an MO scanned keeps the line in the changeover.
    - Passing over a changeover in the first seconds of a shift names the new shift.
  - **Shifts:** shift names follow each machine's own schedule.
  - **Sign-in:**
    - Wrong-PIN limits count per address even without cookies.
    - The kiosk's automatic ping no longer keeps an idle shift lead signed in.
  - **Scheduler:**
    - Pacing weighs each upstream line by what it makes, not by time.
    - A time split before part 1 can start keeps part 1 on the board, flagged.
  - **Updates:** state writes and the waiting file are now safe when the web server and the ticker act at once.
  - **Settings:** a `.env` value with a comment after it is read correctly.

## What's new in 1.9.12

- **Every page and tab has its own address**, so it can be bookmarked or sent: /admin/backup/, /supervisor/down/, /quality/trace/, /maintenance/inventory/, /scheduler/orders/ and so on. Older links still work and switch to the new address.
- **S2K posting moved to the Scheduler** (Scheduler › S2K posting). Old Supervisor links forward there. Planners (Change the schedule) and supervisors can open it.
- **Switching person needs your name and your PIN.** This covers the top bar's Switch person, logging in on a kiosk while someone else is on it, and Change operator. Logging in on an empty kiosk still takes just a PIN or badge.
- **Labor Budget:**
  - Plans over 2.5 MB failed to save (a server error), so a large imported plan was lost on leaving the page. Plans up to 12 MB now save.
  - Import JSON saves right away and says whether the server has it.
- **Scheduler › Lines & Shifts** no longer shows the Labor Budget plan panel. Crews and costs still apply.
- **The suite's icon** shows on the browser tab of every page.

## What's new in 1.9.11

- **A changeover ends when the machine runs.**
  - Once the line has stopped for the changeover and then runs for 3 minutes in a row, the changeover's time ends at the minute it started running. This is set in Admin › Rules › "A changeover is done once the machine runs for". Running out the old MO's last parts before that first stop doesn't end it.
  - Stops after that are ordinary downtime needing a reason; they're no longer tagged Changeover.
  - Shorter test runs don't end it.
  - The operator still finishes the changeover (steps, next MO) on the kiosk. Finishing later keeps the time as it was, and the filters made since it started running go to the new MO.
- **Roll pictures at the start and end of each shift.**
  - Start of shift asks for a picture of the roll on the machine and one of its tag; End shift asks for the same of the roll left for the next shift.
  - Start of shift also shows the pictures the last shift left, to compare.
  - The pictures are kept with the shift: End of Shift report and Supervisor › Shift logs.
  - Admin › Rules › Roll pictures: 2 requires them (the default), 1 asks but allows skipping, 0 turns it off.
- **Schedule** (More › Schedule): the plant's shifts and calendar on one page.
  - Shifts: times, the weekdays each one works, breaks and lunch.
  - Calendar: each day as it will be worked. Any day can be closed (holiday), off, no production, an extra working day, or have one shift off, added or at other times that day.
  - The kiosks' shift windows and planned time, the Scheduler and Reports all follow it. A change for today is picked up at once.
  - The Labor Budget's holidays can be copied in with one button. The Scheduler no longer takes its working days from the Labor Budget, only crews and costs.
- **Nights and weekends:**
  - A changeover left open between shifts with nobody on it no longer counts that time as changeover or downtime (the 420-minute midnight-to-7 am entries).
  - Supervisor › Shift logs always lists every scheduled shift's log, with or without an operator.
- **Deleting a changeover** (Supervisor › Changeovers) clears the Changeover reason from the stops in its time, so the right reason can be given. The stops themselves stay, since the line really was stopped.
- **Supervisor › Downtime: change many reasons at once.**
  - Tick the stops (or tick the box in the header for every stop on the page; Shift-click ticks a range), pick the reason, say why, and press Change them. Delete them removes stops that shouldn't be there (with why).
  - Each stop keeps its change in its history, the same as editing it alone.- End of Shift › Downtime by reason no longer runs past its box.

## What's new in 1.9.10

- **Reliability:**
  - Fixed: parts were lost at every log boundary (shift change, operator change, pass-over): a new log now carries on the machine counter from the log that just ended.
  - The database itself now allows only one active log per machine and one open request per PM task. The update settles any duplicates already there: older logs are ended where the next one started, and extra PM requests are completed with a note.
  - The minute ticker is fenced: a ticker that stalls past its lease and is replaced can't write a minute.
  - Webhook events carry a stable id (the same on every retry), and each event's retries and last error are kept.
  - Maintenance › Inventory: a setting to stop uses from taking an item below zero. "Take back" now keeps the use in the stock history instead of deleting it.
  - Incoming data keeps the time the source sent, and why it was replaced when it couldn't be used. A record whose id was already received is skipped.
  - Machine feeds and data sources: size limits, rate limits and constant-time key checks.
  - The PIN limiter keeps working when the shared cache is down.
  - Database queries are checked the way each database reads them (quotes, comments, `#`), and more side-effect functions are refused.
  - Live video only plays on the suite's own pages: go2rtc no longer accepts any website's request.
  - Camera logins never show in error messages.
  - The station key now guards the suite's Admin page; Django's table editor (/db-admin/) keeps its own login.
  - The kiosk's Today board always shows now, overnight included.
- **Visibility:**
  - **Admin › Health:** ticker, each machine (stopped vs. *not reporting*), connections, data sources, webhook queue, cameras, sensors, backups, disk space, sign-in failures and recent server warnings.
  - **Supervisor › Timeline:** one searchable history of logs, downtime, errors, QC fails, changeovers, alarms, maintenance, parts, corrections (before → after, why) and settings changes. It can be downloaded as CSV.
  - **OEE and speed loss** in Reports, the CSV and the Data Kiosk.
  - **Downtime Pareto, repeat stops** and the filters and crew wages stops cost.
  - **Daily digest email** (Admin › Alerts).
  - **Must-read handoff notes:** the next operator ticks each one before starting.
  - **Scheduled database backups with a copy on another machine**, each copy checked and test-restored (Admin › Backup).
  - **Live updates** (Admin › Network, off by default): screens hear about changes as they happen instead of asking every few seconds.
  - Supervisor line cards show target so far, with buttons for the kiosk, downtime, maintenance and cameras, plus a strip of what needs someone now.
- **Quality and planning:**
  - **Quality › SPC:** control charts against the drawing, Cp / Cpk by machine and part, and drift warnings sent to the line before scrap.
  - **Recall:** a supplier lot to every MO, shift, QC check and pallet tag to quarantine. A pallet tag back to its rolls and lots.
  - **Reconciliation:** made vs. counted on MOs and rolls; filters counted twice are shown, never hidden.
  - **Changeover report:** actual vs. target, handoff wait, slowest steps, part-to-part times. The Scheduler can plan with the real part-to-part times.
  - **Scheduler › Suggest order** (⇅ on a Stage 1 line): groups parts and base parts to save changeovers without making more runs late. Nothing changes until Apply.
  - **Stations** (/stations/): End Band, Arts & Crafts and Glue Bead check in work (Start, Log qty, Complete), and the Scheduler plans what's really left.
  - **Supervisor › S2K posting:** finished runs and pallets against S2K's numbers, with what doesn't agree flagged. A CSV of what isn't posted yet and a Posted mark (nothing is ever sent to S2K).
- **Maintenance:**
  - PM parts lists (with "parts short" warnings and one-tap use).
  - Low-stock notices and alerts, plus a reorder list CSV.
  - Lockout and return to service from a request.
  - **Reliability:** MTBF, MTTR, repeat failures, PM done on time, PM coming up, and parts usage.
- **Screens:**
  - One-row top bar, with Reports, Labor Budget and Admin under More, and only the sections the person signed in can open.
  - One sign-in pill top right on every screen, with the version in it.
  - On-screen PIN keypad (sends by itself when all PINs are one length).
  - The kiosk's action buttons sit in one row.
  - The operator badge switches operator.
  - "Machine data 12 s ago" instead of a bare number.
  - Schedule notices have Show on schedule.
  - Scheduler:
    - ＋ Schedule on each order;
    - details on hover or tap (Inspect, Split, Zoom to day);
    - the KPI chips filter the board;
    - dragging while view-only asks for a PIN;
    - narrow runs don't show cut-off text.
  - Packaging:
    - "Same as last" makes the next pallet in one tap;
    - a two-row form;
    - Find filters as you type, with quick filters.
  - Data Kiosk: sharing under TV / share; the Grafana note is smaller and only for people who can set it up.
  - Undo for scheduler moves, downtime reasons and voided pallet tags.
  - "/" jumps to the page's search box.

## What's new in 1.9.9

- **Linux updates now refresh the server's root helpers:**
  - Since the Linux install was added, every update tried to refresh the root-owned updater and network helper (/usr/libexec/production-suite) only after it had deleted the update file they come from, so they stayed at their first version. That's why live camera video wasn't passed on: the old network helper never wrote Apache's live-video rules.
  - Updates now refresh them before deleting the file.
  - **A server updated before 1.9.9 needs this once, as root**, because its old updater can't refresh itself:
    `install -m 644 /opt/production-suite/tools/updater.py /opt/production-suite/tools/linux_apply.py /opt/production-suite/plant/updatefile.py /opt/production-suite/plant/ed25519.py /usr/libexec/production-suite/`
    then `/usr/bin/python3 /usr/libexec/production-suite/linux_apply.py --dir /opt/production-suite network`.
- **Cameras:**
  - Each tile says **LIVE** when it plays live video, or **PICTURES** and why it isn't live: the server isn't passing live video on yet, the screen can't play the camera's video, or no video came from the stream.
  - The **Live video** box on Admin › Cameras stays current while live video runs (it used to fall back to "STARTING" after a minute).
  - It now tells apart "Apache's rules aren't in place yet", "Apache refused them" and "the ticker hasn't checked in".
- **Fixes from a code review:**
  - Maintenance › Inventory: editing an item no longer changes its stock (stock only changes through Add stock, Count and Use, so every change is logged). After saving, the page keeps its tab and filters.
  - Quality: approving a check that was first disapproved puts its scrapped pieces back on the count.
  - Shift times, breaks, extra breaks and pallet numbering follow the wall clock on the days the clocks change.
  - Planned time for Grafana is looked up again as soon as shifts, breaks or rules change, not up to 10 minutes later.
  - Renaming a machine now renames it everywhere: PM tasks, roll tag photos, data sources, auto QC, inbound records, alerts, planned time, changeovers, supervisor history edits, inventory use, pallet tags and sensors.
  - The minute ticker reads the machines outside the database transaction, so a slow PLC no longer holds the database.
  - Sensors: each alarm rule is checked under its own lock; "not equal" rules use a tiny tolerance; `round(x, n)` and Modbus answers are checked, and "NaN"/"inf" text is no reading. Suite values for uptime and downtime are live during the shift.
  - Data Viewer and saved queries: `:name` inside quotes, `::` casts and `--` comments are left alone, and filters only take real column names. SQL Server "DISTINCT" previews work. Database backups write binary columns correctly.
  - Scheduler: dragging part 2 of a split job previews part 2; runs started before the MO on the same shift are shown; split markers line up.
  - "Machine back up" alerts wait while the shift is paused and say so when the shift ends without the line running again.
  - Inbound data: a part's specs come from its own key or the longest matching prefix; a dimension with no target isn't judged.
  - PM schedule: a due date more than 10 years away isn't shown (it used to error).
  - Cameras: a camera's redirect is only followed to another plant-network address; typing only a new password keeps the saved user name; a stream that hangs without closing is dropped after 20 seconds and reconnected.
  - Supervisor › History: a log from the paper log can't end in the future, and changing a log's start or end recomputes its planned time.
  - Updates: two uploads at once no longer share a file; a failed update keeps its "what was put back" details; a waiting "go back" isn't reported as a new update.
  - The labor page's current-tab marker and the weekly report's day labels work on every server.

## What's new in 1.9.8

- **Maintenance requests are only completed on the Maintenance page:**
  - The Operator Kiosk's Maintenance page still shows every request with its status, pictures and repair notes, and operators can still make a new request, add pictures and (with permission) add repair notes.
  - Its status picker, **Start work** and **Mark complete** are gone, and the kiosk can't change a request's status at all.
  - Starting, waiting on parts and completing are done on the Maintenance page (top bar › Maintenance), which the kiosk links to (except on a locked station).
  - Adding a repair note no longer switches a request to In progress.
- **Planned maintenance completed on the Maintenance page restarts its count:** completing a PM request with the status form now starts the task's count again, as completing it from the kiosk used to.

## What's new in 1.9.7

**Back up before installing:** this update changes the database (Admin › Backup › Back up the database now).

- **Live camera video at the camera's own frame rate (25 fps and up):**
  - RTSP cameras now play as real video on Operator Kiosk › Cameras, about half a second behind live, instead of a picture at a time. It's on by default for RTSP cameras (**Live video** in Admin › Cameras).
  - **How it works:** the suite runs go2rtc (open source, MIT licence, included in the update) on the server. It connects to each camera once and passes its video to the tablets untouched, and the tablet plays it. The server decodes nothing, so its CPU stays low, and the camera's H.264 profile doesn't matter (no RPM Fusion ffmpeg needed for live video).
  - **Network:** go2rtc listens on the server itself only (127.0.0.1:8009) and its own RTSP and WebRTC servers are off. Apache passes on only a camera the suite set up (/video/ws?src=cam<number>), and only to the plant network. Camera logins stay in .env, and go2rtc's settings file is readable by the suite only.
  - **After the update:** Apache's live-video rules are put in place by the server's network helper, which can take up to 10 minutes. Admin › Cameras shows whether live video is running and passed on. Until then, and on any tablet that can't play the camera's video (H.265 on some tablets), the tile shows pictures.
  - Live video needs the Linux server (x86-64). Windows installs keep pictures.
- **Cameras up to 10 pictures a second:** RTSP and MJPEG cameras now stay connected while a screen watches. The server keeps one connection per camera, however many screens watch, holds only the newest picture, and lets go 30 seconds after the last screen stops. Before, each RTSP picture started ffmpeg again, so it was held to 1 a second. Picture (JPEG) addresses go up to 5 a second (each one is a request to the camera). **Test** still takes a single picture.
- **Cameras (RTSP):** when the server's ffmpeg can't decode a camera's H.264 (Fedora's own ffmpeg-free decodes with OpenH264, which only reads the simplest H.264), the camera says so in plain words with the fix: install the full ffmpeg from RPM Fusion, set the camera's stream to H.264 Baseline, or use its picture (JPEG) address. Before, it showed ffmpeg's raw error.
- Admin › Cameras: on a phone, each camera's Test and Change buttons sit side by side under its machines.

## What's new in 1.9.6

**Back up before installing:** this update changes the database (Admin › Backup › Back up the database now).

- **Cameras:**
  - **Operator Kiosk › Cameras** shows the cameras set up for that machine, updating live. Tap one to fill the screen; tap again (or Esc) to go back.
  - **Admin › Cameras › Set up cameras** (/cameras/) adds each camera and picks the machines that show it. A camera can be:
    - a picture (JPEG snapshot) address, which most IP cameras have;
    - an MJPEG stream;
    - or RTSP, which needs ffmpeg on the server (`sudo dnf install ffmpeg`, with RPM Fusion for H.264).
  - Each camera has its own pictures a second, a turn (90° / 180° / 270°) and **Test**.
  - **How the pictures get to the screens:** the server gets each picture from the camera and every screen shares it, so the tablets never connect to a camera. A camera answers at most its pictures a second, however many screens watch, and isn't asked at all when nobody does.
  - **Logins and the plant network:** a camera's user name and password are kept in the server's .env, never in the database. Only cameras on the plant network can be added.
  - A camera that isn't answering says why on its tile (wrong password, wrong address…) and is asked again every 5 seconds.
  - The new **Cameras** permission (shift leads and admins) sets them up. Watching needs nothing more than being on the plant network.
- **Supervisor › Line status: No machine data.** A machine with no readings for 3 minutes was still shown as Running (or Stopped), which was only the last state known. It now shows **No machine data** with the time of the last reading, and isn't counted as running.
- **Pages no longer get stuck sideways on a phone:** a phone browser could shift a page (Admin, Supervisor, Maintenance…) left, with Log out half off the screen and no way to swipe it back. Wide tables now scroll in their own box, and a shifted page goes back the next time the screen updates.
- **Packaging Kiosk › New pallet tag:** the MO list only has the MOs running today, never every open MO: what the Scheduler has on a line today (any stage), what is running on a line now and what ran earlier today. It lists each order and its finished-part MO, not the Stage 1 or end band MOs. With nothing on today's schedule it says so, and a tag can still be made without an MO.

## What's new in 1.9.5

**Back up before installing:** this update changes the database (Admin › Backup › Back up the database now).

- **Sensors & alarms (Admin › Sensors & alarms):** add your own sensors to a machine or the whole plant and alarm on them.
  - **Connections:** Modbus TCP (PLC, remote I/O block or IO-Link master: registers, coils, 16/32-bit, float, one bit, 40001-style addresses), a web address that answers JSON, a database table, an InfluxDB query, an extra field of the machine's own reading, pushed to the server (`POST /api/sensors` with the machine feed key), an Incoming data source, values the suite already has (speed, filters made, MO left, uptime, minutes stopped, minutes since QC), a formula over other sensors, or typed in. The **Connection types** tab lists them all, and how MQTT, OPC UA, EtherNet/IP and S7 come in through Node-RED.
  - **Scaling:** turn the raw reading into real units with two points (0–5 V = 0–500 mm), with ready-made ranges (0–10 V, 4–20 mA, Siemens 0–27648, 16/12/10-bit), an offset, averaging and fault limits (below 3.6 mA = broken wire). On / off sensors get their own words.
  - **Alarm rules:** below, above, between, outside, equals, turns on / off, changes faster than X per minute, doesn't change, no new reading, faulty; with a delay, a deadband, only while the machine runs or is stopped, a severity and your own text.
  - **What an alarm does:** shows in the machine's kiosk Alarms (or every kiosk), can stay until acknowledged, emails or texts people from Admin › Alerts (after N minutes, repeating, and when it clears), opens a maintenance request and goes to the webhook. Live values can show on the kiosk's Status page. Grafana tables: `sensor_values` and `sensor_alarms`.
  - New permission **Sensors & custom alarms** (shift leads and Admin).
- **Packaging Kiosk: pallet tags.** The Packaging tab is open: make and print a pallet tag with the part number (or pick the MO), manufacturing line, pallet number (the next one is filled in), quantity and description. The person logged in is the packer; **Verify** (another person's PIN) and **Sign off** (a shift lead's PIN) add names, otherwise the printed tag has lines to sign by hand. Prints full page, landscape letter. A pallet number that already has a tag is refused until the old tag is voided. New permissions: **Verify pallet tags** and **Supervisor sign-off on pallet tags**.
- **Alarms: Acknowledge clears it right away.** Acknowledging in the Alarms dialog used to leave the alarm showing until the page was reloaded.

## What's new in 1.9.4

**Back up before installing:** this update changes the database (Admin › Backup › Back up the database now).

- **Maintenance › PM schedule and PM history:** two new tabs beside Pending requests, Completed, Inventory and Parts by machine. A request opened by the PM schedule shows a **PM** tag under Pending requests.
- **Planned maintenance (PM schedule):** add jobs for each machine or piece of equipment, done every so many **days**, **run hours** or **filters made** (run hours and filters come from the machine's own readings). The schedule shows how much of each interval is used, what is due, due soon or open, and an estimate of when each one falls due. When a job falls due, the server opens a maintenance request for it (**PM · job**), so it shows on every line's Maintenance page; completing that request starts the count again. **Log done** records a job done early; **Open request** opens it before it's due. Changing the schedule needs the new **PM schedule** permission (maintenance, shift leads and Admin by default).
- **Alerts for QC and planned maintenance (Admin › Alerts):** besides line-down messages, each person can be told when a **QC check is overdue** by their number of minutes (re-checks too), when a **QC check fails** and waits for a supervisor, and when **planned maintenance falls due**. Each is one message per check or request. A person can now get only these (line down set to 0).
- **Traceability (Quality › Traceability):** search a roll, lot, material, MO or part and see which media rolls went into which MOs, with the filters each roll made for each MO, the QC checks while the roll was on, and the picture of its tag. A roll counts from when its tag is scanned until the next roll's tag on that line. Download it as CSV.
- **Roll off:** Roll tags shows the roll on the line now and has **Roll off**, for a roll taken off (used up or put away part-used) before the next one goes on.
- **Read a roll tag from a picture:** Roll tags › **Take a picture of the tag**. The tablet reads the tag itself (nothing leaves the plant network) and fills in the roll ID, lot, material and footage for the operator to check, and the picture is kept with the roll. It finds each field by the label printed next to it; Quality › Traceability › **Reading roll tags** sets the labels your suppliers' tags use, a pattern for a value with no label, and which field a plain barcode fills (GS1 barcodes fill the lot and roll themselves). A material that isn't the MO's media is pointed out.

## What's new in 1.9.3

**Back up before installing:** this update changes the database (Admin › Backup › Back up the database now).

- **Maintenance section:** the Maintenance tab in the top bar is now open (Admin › Permissions › Open Maintenance; maintenance, shift leads and admins have it).
  - **Pending requests:** every request from the lines that isn't completed, on every machine, high priority first. Filter by machine or status.
  - **Status form:** each request has a status form (Open, Reviewed, In progress, Waiting on parts, Completed) with a note on why. Every change goes in the request's history with who made it, and the lines get a notice.
  - **Completed** lists the last 30 days of completed requests; a request can be set back to Open from there.
  - The Operator Kiosk's Maintenance page shows the new statuses and has the same status picker.
- **Inventory (Maintenance › Inventory):** the parts and supplies maintenance keeps: name, part #, location, unit, what's on hand and the reorder level (low or out shows in colour).
  - **Add stock** when parts come in, and **Count** to set what's on the shelf; every change is logged.
  - **Use on a machine** records parts used, with or without a request. On a request, **Parts used** does the same from the request's card. The parts come off the stock, are linked to the machine (and the request), and the request's history says what was used. **Take back** undoes one recorded by mistake.
  - **Parts by machine** shows everything used on each machine: totals per item and every use.
  - The new **Maintenance inventory** permission adds and changes items and stock. Recording parts used needs **Work maintenance requests**.
- **Connector builder in pages:** Admin › Connector builder is split into **Machines**, **MOs & schedule**, **Filter dimensions** and **Changeover & tooling**, each with how many of its boxes are connected. Each page shows the source cards its boxes use and the cards nothing uses yet. A **Still needed** chip opens the page its box is on.
- **3D filter data has every viewer setting:** the box now has an input for each of the 3D viewer's batch-sheet settings: pleats, media, side and end bands (height, thickness, offset below and above the pleat, score flaps), fold-overs, pull tab, glue beads, inkjet, foam strips 1–4 and the info sheet, plus a unit of measure for the (mm) ones. B bands copy A when the database has no B. A setting the database doesn't have keeps what's saved in the viewer.
- **The 3D viewer's part library is a source:** in the Connector builder, add a source card from the **3D viewer part library** (table filter_parts: the part number and every setting of each filter in Quality › 3D viewer). Wire it to Tooling for the part (its screw, helix and media material numbers), Part specs, Changeover steps or Machine settings: no outside database needed, and an edit in the viewer shows up straight away. Filters saved before this update are added when someone with Quality settings opens Quality › 3D viewer.

## What's new in 1.9.2

**Back up before installing:** this update changes the database (Admin › Backup › Back up the database now).

- **QC re-check after a failed check:** as soon as a failed QC check is disapproved or processed out (its scrap taken off the count), a QC check is due on that line right away, even with QC reminders off. Once the issue is fixed, the operator does the re-check: the Run screen alert and the QC Log say **QC re-check due**, and the QC check screen says it's the re-check after the failed check. The next check saved on the line is the re-check: if it passes, the failed check shows **Re-check passed** with the time; if it fails, it goes to a supervisor again, and disapproving it makes another re-check due. A failed check that's approved needs no re-check.
- The re-check (due, passed or failed) shows on the failed check in the kiosk QC Log, Supervisor › QC checks and the shift report, Process Out and the Quality report. Supervisor › Line status shows **Re-check due** on a line still waiting for one, and a re-check that fails again sends a notice.
- **End order:** the run screen's Start changeover button is now **End order**: the run's total made, its total scrap (what QC checks already logged is filled in) and an **end-of-order checklist** to tick off, then the changeover opens to pick the next MO. Closed by mistake? The run screen shows **Start changeover**.
- **Each machine has its own checklists** (Admin › Checklists): the end-of-order checklist, the changeover steps and the inkjet checklist. Pick a machine to give it its own copy; the standard lists are for every machine without one.
- **Inkjet-only changeovers:** going between filters with the same base part (AQ1278 → AQ1278C) only changes the inkjet branding. The kiosk shows the short inkjet checklist, the line keeps running and its filters count to the new MO; any stop still counts as changeover downtime. The Scheduler plans no changeover time for it (Lines & Shifts sets the part prefixes, AQ by default, and the minutes, 0 by default).
- **Emergency switch:** in the changeover, **Not on the schedule? Type the MO - Supervisor** changes over to an MO that isn't lined up for the line: one on another line moves here, one the suite doesn't have yet is added with its filter number and quantity. Once it runs, the Scheduler shows it on this line.
- **Full screen:** a button at the right end of the top bar fills the display with the suite (for a kiosk or a TV); Esc or the button again leaves it. Screens without the top bar (the view-only Data Kiosk) have it in the bottom-right corner, and the Operator Kiosk has it in its left rail under the alarms.
- **Quality › 3D viewer:** the Pleated Filter 3D Viewer is part of the suite, with everything it had (the model, the filter info sheet, the part library, batch sheets, STL and Excel export). Its part library is kept in the suite's own database, so every screen sees the same filters; anyone can look, saving needs **Quality settings**. It runs on the plant network alone (three.js and the Excel reader are served by the suite). To bring in filters you already have, use its **Batch sheet › Import filled sheet** with your exported parts sheet.
- **Filter dimensions from another database later:** Admin › Connector builder has a new **3D filter data** entry (pleat height, pleat count, pitch, length, media width and thickness, fold radius, with a unit-of-measure column). Once it's set up, a filter's stored dimensions are updated from it whenever the filter is opened (at most every "Pulls every" minutes), and Quality › 3D viewer has **Refresh from the asset database**. Anything that database doesn't have stays as saved.
- **Operator Kiosk › 3D Model:** a view-only 3D model of the filter the line is running (or setting up for), with its info sheet. Operators can turn, zoom, change the view and show dimensions; nothing can be changed or saved. It finds the filter by its part number or a customer / OE number listed on it, and follows the line through changeovers.
- **Operator Kiosk › Schedule shows only its own line:** the Today timeline has just this screen's machine, the new **Week** view lays out its runs and changeovers day by day (Monday to Sunday), and the MO list is the MOs on this line this week (or **Next week**), in run order with when each one starts. A machine's locked screen (/station/<machine>/) no longer has the Plan in the Scheduler link, so operators can't leave it from there.
- **Force end a changeover:** a changeover nobody finished can be ended by a supervisor, from Supervisor › Line status (**Force end** on the machine's card) or at the kiosk (**Force end - Supervisor** in the changeover, with a supervisor's PIN). Its time so far stays on the record as changeover with who ended it and why, unchecked steps are skipped, and the line runs the MO that was picked (or is left without one, for Pick MO).
- **Pick MO:** a line running without an MO (or by filter number) has a **Pick MO** button by the changeover button: pick the MO it's making, no changeover needed; the filters already made, the scrap and the QC checks move to it.
- **Run by filter number:** Set up has a **Back** button to fix the filter number or pick another MO, and a filter number that isn't in the cost sheet, Parts & specs or the asset database is refused.
- **Scheduler scrolls on and on:** scroll the board forward and back through the dates without stopping. Day, Week and Month set how much fits on the screen (keeping the middle of the screen where it was); ‹ › scroll a screenful; Today and the date box scroll to that day. The heading and the date box follow what's on screen, and the pieces totals beside each line are for what's on screen. In Day view each day's first hour shows its date.
- **Dragging an MO onto the Scheduler** shows it at its real length on the line under the pointer (its changeover and run over that line's working hours, with the start and end), and it stays there at that size when dropped until the board redraws.
- **Scheduler, what really happened:** each line shows what ran on it (from the kiosks), with gross, net and scrap and the time saved or lost against the planned speed. The MO running now is re-planned at the speed it's really running (after 20 minutes of run time), and the board shows how far ahead or behind it is. Order cards show **gross, net and scrap**, and what's left to make is good filters.
- **Gross, net and scrap:** a disapproved or processed-out QC check now takes the filters off the MO's net once (before, it was taken off twice). The shift's count still drops.
- **Parts & specs:** a value the asset database doesn't have is left blank, never guessed (a blank isn't judged in QC checks until it's filled in); values typed in are kept. Press **Refresh from the asset database** to connect again and re-read every part. Parts already on file lose values that weren't typed in and the database doesn't have, the next time they're read.
- **Add a measurement (Quality › Tolerances):** a dimension every filter has (frame thickness, gasket width…) gets a column in Parts & specs, a tolerance, a role in Admin › Connector builder › Part specs and a place in a stage's QC check. Until the asset database connection reads it, Parts & specs and Tolerances say so (and a notice goes out).
- **Connections save even when they don't connect yet:** the database, InfluxDB and GitHub logins are kept with the reason they aren't connecting, so a fix on the server side doesn't mean typing them again.
- **Data Kiosk:** `/data/<machine>/` shows one machine (e.g. /data/Salvatore/), with a line picker on the page. **Copy link** gives a view-only link (no menu, nothing to press) for a TV or someone on the plant network. Speed charts have a line at every hour and a dotted line at every half hour.

## What's new in 1.9.1

**Back up before installing:** this update changes the database (Admin › Backup › Back up the database now).

- **S2K orders with one MO per stage are one order on the Scheduler.** S2K's MOs for one order (for example 312151 1MG4107HP for pleating, 312152 2MG4107HP for end bands and 312153 MG4107HP for the finished part) are merged into one order card, the finished part's MO. Each stage shows its own S2K MO number and makes what that MO says, so a filter where two stage units make one finished part (400 1MG3012 and 2MG3012 for 200 MG3012) is planned at 400 on the pleater and end bands and 200 at packaging. Stage MOs are matched by part number and consecutive MO numbers, in whatever order S2K lists them.
- **Packaging Kiosk** is in the top bar, ready for the packaging lines' own kiosk in a later update (permission **Open Packaging Kiosk**).
- **Packaging stage:** the Scheduler has a Packaging stage after the end bands. Add your packaging line or lines in Admin › Machines (stage Packaging), and set a filters-per-hour rate in Lines & Shifts. An order whose only open MO is the finished part is a packaging-only order.
- **S2K revisions:** when S2K moves an MO to a new revision (306556 → 306556-001) with the quantity still to make, the MO on file is updated: the screens show the new revision and S2K's "still to make", while the suite's quantity, made count, records and schedule stay. An older revision changes nothing.
- **The pleater shows the MO it posts against:** the run screen, queue, changeover and schedule show the Stage 1 MO's number with its latest revision (312151-031), and scanning that label (any revision) starts the order.
- **Cost sheet:** stage part numbers (1AQ1102, 2MG3041…) now match their finished part's cost sheet row.
- **A changeover no longer stops the line's record:** while a changeover is under way the Run screen's line rate, run state and part count keep showing what the machine really does. Only the time the line is actually stopped during the changeover is Changeover downtime, including a stop that was already going when Change MO was pressed, instead of the whole changeover from start to finish.
- **"Why did the line stop?" is about this shift:** on the operator screens (Run screen, Downtime and the stop prompt) everyone, shift leads and admins included, is only asked about stops in the shift running now. Earlier shifts' stops still without a reason are listed on Admin › Downtime reasons to fill in there.
- **Pull intervals (Admin › Connections › Connection status):** a new **Pulls every** column sets, in minutes, how often the server reads each connection on a timer: S2K, the people list and Paycom; how old a part's drawing may get before the asset database is read again (0 = every time); and how often records are copied to InfluxDB. Machine data is read every minute, because each minute is what's counted.

## What's new in 1.9.0

**Back up before installing:** this update changes the database (Admin › Backup › Back up the database now).

- **Quality (new section in the top bar)**
  - **Quality report:** every quality problem from the floor in one list: QC checks out of spec (what was out and by how much against the drawing and its tolerance, the scrap, the review or Process Out), machine vision fails and quality holds. It shows totals (fail rate, waiting for review, processed out), the measurements most often out, the parts with the most problems and processed-out filters by quality issue. Filter by line, dates, kind and part, or download a CSV.
  - **QC checks** (moved from Admin): what each stage's QC check asks, plus the list of quality issues Process Out offers.
  - **Parts & specs** (moved from Admin): the whole table is edited and saved at once. **Paste a list of part numbers to import them from the asset database**; each part's dimensions, rev and drawing link are read through the Connector builder, and parts it doesn't have are named.
  - **Tolerances:** how far under and over the drawing each measurement (length, width, pleat height, side band height) may be, the same for every filter. Under and over can differ (e.g. −0.06 / +0.03). A blank row keeps each part's own tolerance. Operator QC checks, the in/out marks as values are typed, machine vision results, the drawing and Part Info all use them; past checks keep their result.
  - New permissions **Open Quality** and **Quality settings** (shift leads and Admins by default; Admin › Permissions).
- **Always the latest dimensions:** a part's drawing is read from the asset database again whenever a QC check is saved or corrected, and when the QC check, drawing, changeover or Part Info screens open (at most once a minute per part). If the database can't be reached, the dimensions on file are used.
- **Units of measure:** Part specs (Connector builder) has a **Unit of measure** input. Wire the asset database's unit column (e.g. `uom`) and each dimension is converted from its own row's unit (mm, cm or in) to inches. Without one, Quality › Parts & specs says which dimensions the asset database keeps in millimetres.
- **No more QC checks against made-up dimensions:** a QC check needs a part. With no MO running, the screen says so instead of judging against estimates. Supervisor › Edit can now set the part of a past check that was saved without one, and it's judged again against that part's drawing.
- **Process Out (Supervisor and Quality):** a failed QC check has a **Process out** button that asks how many failed the QC and what the quality issue was (from a list, with details). Those filters come off the shift's and MO's count onto the MO's scrap, the line is told, and it shows in the History, the shift report, the kiosk QC log and the quality report.
- **Supervisor › Line status** (the first tab): a card for each line, showing running, stopped or in a changeover, who's logged in, the MO with its quantity made of the order, the speed, and this shift's count, uptime and downtime. It refreshes every 30 seconds.
- **Part Info (Operator Kiosk, under Schedule):** the drawing and the filter's dimensions, each with its tolerance and the smallest and largest it may measure, for the part running now. You can switch to the next parts on the line's schedule or type any filter number. It has **Open drawing** and **Get updated drawing**.
- **No MO? Run by filter number:** when a line has no MO to run, Change over › Next MO has **No MO? Run by filter number - Supervisor**. A supervisor (using the Supervisor button's PIN if the operator can't) enters the filter number, how many if known, and why. It runs as an MO of its own, numbered NOMO-<line>-<date>-<time>, so counts, QC and reports work as usual. The planners are told and it's kept in the audit log. It needs the new **Run without an MO** permission (maintenance, shift leads and Admins by default).
- **Downtime alerts:** each person has an **On / Off** switch in Admin › Alerts.
- **S2K open MOs from the S2K API:** Admin › Connections › S2K schedule › Read open MOs from › **The S2K API**. Enter the address, Company and Location (sent as `company=` and `location=`), and the token, which is kept in the server's `.env` and sent as `X-Api-Token`. **Test** shows what it sends. It's one opt-in internet connection, used only for that address. Each open MO and sequence comes in as an MO (e.g. 318555-002) with the quantity still due and the current due date.
- **S2K process, MFG and hot flag removed:** which line runs an MO is set in the Scheduler, so the S2K query builder and the Schedule page no longer show them.

## What's new in 1.8.9

**Back up before installing:** this update changes the database (Admin › Backup › Back up the database now).

- **Drawing file (Admin › Connector builder)**
  - A new **Drawing file** box reads the part's drawing rev and a link to the drawing (PDF or image, e.g. on AWS) from its own table, so it can live somewhere other than Part specs. When a part has a row per rev, wire **Newest first by** to a date (or rev) column and the newest one is used. Its rev wins over Part specs' rev.
  - **Get updated drawing** keeps the link with the part, and operators get an **Open drawing** button on the drawing, changeover and QC screens and next to the drawing rev on the run screen. It opens in a new tab. Only web addresses (http/https) are kept; signed AWS links are refreshed every time the drawing is fetched again.
- **Connector builder**
  - **Drawing rev** is no longer required to save Part specs (it can come from Drawing file instead).
  - Fixed: when a Save was refused (something still missing or wrong), the box came back as if saved, and the next automatic refresh wiped the wires. It now stays unsaved with its wires and the reason, until it's fixed and saved or undone.

## What's new in 1.8.8

- **Part specs from an attribute table (Admin › Connector builder)**
  - Part specs (drawing) can now read a table that keeps one value per row with a code saying which spec it is, like the asset database's `part_attribute` (`value`, with `PAID` telling length, width and so on apart). Wire `value` to each spec, then click ⚑ on it and pick the rows it reads, e.g. `PAID = 30` for Length. Once one spec has its column, the next ⚑ offers the same one, so you only type the codes. The suite folds those rows into one row for the part.
  - **Get updated drawing** now reads numbers stored as text with units (e.g. "9.25 in"), and skips values with no number in them instead of failing.
  - Fixed: clicking **Test data** on a box with unsaved wires could let the next automatic refresh wipe them.

## What's new in 1.8.7

- **Database connection tests (Admin › Connections)**
  - Fixed: repeated **Test connection** clicks could make a MariaDB server block the suite's server ("Packet sequence number wrong - got 1 expected 0"). Each test opened extra connections to see what kind of database it was and closed them without signing in, which MariaDB counts toward blocking a host. On the standard ports (3306, 1433, 5432) the test now just signs in.
  - A blocked server now says so plainly, with how to unblock it (`mariadb-admin flush-hosts` on the database server).
  - Fixed: the page no longer jumps down and loses its place after **Test connection** (or any other part of a page that's sent again); it stays where it was, with the button still focused.
  - Fixed: an asset, S2K or machine-data database on an older MariaDB (before 10.5, e.g. 10.3) failed with "MariaDB 10.5 or later is required". That minimum only matters for the suite's own records database, which the suite writes to and upgrades; the outside databases are only read, so any MariaDB version works for them now.

## What's new in 1.8.6

**Back up before installing:** this update changes the database (Admin › Backup › Back up the database now).

- **Run screen speed chart**
  - Operators see their whole shift, start to end, plus the last half of the shift before it (shaded), with the shift's start marked and a line at the current time.
  - Shift leads and admins (Shift lead / Admin mode) see the whole day, midnight to midnight, with every shift's start marked.
  - The chart shows the machine's readings whatever log they were in, and leaves gaps empty instead of drawing a line across them.
- **Scheduler board:** hours with no shift on any line are left out of each day (e.g. midnight to 7 am), even when a shift ends at midnight or runs past it. A day can show two stretches (00:00–02:00 · 07:00–24:00 around an overnight shift); a dotted line marks where hours were left out. Crewed overtime and scheduled runs outside the shifts still show.
- **Machine schedule (Admin)**
  - Each shift has **Mon–Sun** buttons for the days it runs.
  - **Add seasonal variant** puts a copy of the shift for a range of dates (e.g. 2nd shift an hour longer in July): its own times, days, lunch, breaks and authorized downtime, without changing the main schedule. The kiosk, downtime and planned time, and the Scheduler use it on those dates.
  - **Past days keep their schedule:** a change counts from today on. The first change to a shift on a day keeps how it was, so the days before are still judged by the schedule they ran. A removed shift is kept for the days before it was removed; a new shift doesn't count for the days before it was added.
- **Machine tags in other systems:** Admin › Machines › **Add system** (e.g. PIM, asset or maintenance) adds a column to fill in each machine's tag in that system, next to its S2K process code. Saved queries (Changeover data, tooling) use `:tag_pim`, the way they use `:line_code` for the S2K code.
- **Supervisor › History: corrections.** People with the new **Correct history** permission (shift leads and admins by default; Admin › Permissions) get an **Edit** link on every shift log, downtime entry, QC check, changeover and MO run, in the lists and in a shift's report.
  - Change the fields: times, reason, notes, operator, units, QC values (pass or fail follows the specs), review, and so on.
  - **Split** a downtime entry in two at a time (e.g. a stop left open overnight), or **delete** a record.
  - Every change is kept with who, when, the old and new value and why. It shows on the record's page and the shift's report, and in Admin › Recent changes.
  - A closed shift's downtime and uptime follow its corrected downtime.
  - New **MO runs** tab.
- **Kiosk banner:** next to the clock, a running count of milliseconds since the last machine data pull (it starts again from 0 each time the server reads the machine).
- **Scheduled breaks on record:** every shift report (kiosk End of Shift and Supervisor) lists the breaks and planned time in the shift, including breaks added with **Schedule a break** and who added them. Cancelling a break that already started keeps its past times (stops then stay planned, not downtime); only the ones still to come are cancelled.
- Fixed: the End of Shift and Downtime pages failed when a shift's only stops were 0 minutes long.
- **Lines are the suite's own, not the Labor Budget's**
  - Saving the Labor Budget no longer changes the suite's lines. A line added in the budget starts in the suite with the budget's shifts and lunch; after that its name, stage, shifts, lunch and being in service are set in the suite (Admin › Machines, the Scheduler's Lines & Shifts), which are no longer locked.
  - Lines & Shifts marks where the budget plans a line differently (e.g. "⚠ Labor Budget: 1st shift only"). A line deleted from the budget stays in service and shows as not in the Labor Budget.
  - On the Labor Budget page, a machine's name and stage are locked like its color and speed.
- **Running through lunch is set per shift:** each shift a line runs has its own **through lunch** box on Lines & Shifts (e.g. relief cover on 1st shift only). Lines that ran through lunch keep doing so on every shift they run.
- **Downtime list:** each stop shows its date as well as its time.
- **Downtime for operators** covers only their own shift: the Downtime page, the "stops need a reason" alert, the badge and the pop-up leave out earlier shifts' stops. Shift leads and admins still see every stop on the line without a reason, under **Earlier shifts**.

## What's new in 1.8.5

**Back up before installing:** this update changes the database (Admin › Backup › Back up the database now).

- **Scheduler board**
  - A dragged MO now starts where its left edge (the blue line) is, not where the mouse pointer is.
  - Days with no shift on any line (weekends, holidays) shrink to a thin strip, so the board is mostly production time. Week and month view stretch to fill the screen.
  - Easier to read: one line of detail per machine (hover the name for speed, scrap, downtime and crew), part counts only on the stage rows, flat shading for off-shift time, and short breaks left out of week and month view (the day view still shows them). Lines with nothing scheduled are dimmed.
- **Supervisor › History** (the Supervisor tab, for people with Open Supervisor): every shift log, QC check, downtime entry and changeover, filtered by line, dates, operator, MO and result (failed QC, waiting for review, downtime with no reason, ...). Each list downloads as a CSV. A shift log opens as its full End of Shift report (MOs, QC checks with every value, downtime, changeovers with who did what, rolls, tickets and notes), with Print and Copy report.
- **Changeover pass over:** at the end of a shift, **Pass over** on the changeover screen hands a changeover to the next operator or shift with a note ("where you left off"). Each person's and shift's part is kept: their time, the steps they checked off (every step shows who checked it and when), and any wait with nobody logged in. The next operator sees the note and picks up where it was left; the End of Shift report lists every piece. Ending a shift in the middle of a changeover passes it over, so it's never lost. The changeover timer shows the whole changeover's time.
- **Shift logs:** an operator who clocks in a few minutes early for the next shift is no longer split off at the shift change and asked "working into 2nd shift?".

## What's new in 1.8.4

**Back up before installing:** this update changes the database (Admin › Backup › Back up the database now).

- **Connector builder**
  - **Source cards:** each card has a title, the columns you pick and its own row filter. A table can have several cards, e.g. one per machine.
  - **Test data** on every box shows what its wires read now, without saving.
  - **Tag tables** (one value per row with a tag, e.g. Salvatore_Speed / Salvatore_Count): the ⚑ on a machine input reads only its tag's rows.
  - Filter values offer a dropdown of the values in the column.
  - Taking every wire off a box and saving disconnects it.
  - A **second run signal**, named on the box, for two machines that run together: the line runs only while both do.
- **Scheduler**
  - Every shift shows on the board, shaded (1st lighter than 2nd).
  - The Orders list has a section per stage.
  - A dropped MO lands with its start where you drop it.
  - **Split** an MO run at a time of day, when the operator ends it, or by quantity.
- **Machines**
  - Speed in pleats per minute, linear mm per second or parts per minute.
  - With a counter, parts count only when the counter goes up.
  - **The log always runs**, with or without a shift or an operator. It splits at each shift's start and end, so every stretch of time belongs to a shift (or "No shift", which is logged but never counted as downtime). The operator who starts their shift takes over what was logged in it.
- **Kiosk**
  - A pop-up when one of the operator's machines stops.
  - When a shift ends with the operator still running, the kiosk asks "[Name], working into 2nd shift?" — Yes keeps them on the new shift's log.
  - **Change operator** hands the machine to the next person who logs in; the previous operator keeps everything up to that moment.
- **Admin › Machine schedule** (was Shifts & breaks) owns the shifts: times, days, lunch and authorized downtimes (Add start-up, Add shut-down). The Labor Budget keeps lines and crews but no longer changes shift times.
- **Downtime fix:** another shift's lunch, authorized downtime and hours with no shift scheduled are no longer logged as downtime when a run stays open across shifts or overnight.
- **Admin › Backup › Back up the database now**, with downloads.

## What's new in 1.8.3

- **Updates on Linux servers:** Admin › Updates › Check for updates now finds new releases on a Linux server. Releases carry a signed Linux update file (with the Python packages when they changed) when the repository has the UPDATE_SIGNING_KEY secret.
- **Connector builder:** every table in use has its own card on the left, so saved wires always show, also after switching tabs (fixes a table showing as picked with no columns). Add a source shows another table's columns. Saving a box keeps the other boxes' unsaved wires.
- **One table for every machine:** a machine box can copy another machine's wires; machines sharing a table each need "Which machine" and their own value.

## What's new in 1.8.2

- **Labor Budget is the master of lines and shifts:** Admin › Machines/Shifts and the Scheduler follow the Labor Budget's lines, shifts, times and breaks (budget A). Those fields are locked there while it's on.
- **Labor Calculator updates from GitHub:** Admin › Updates › Labor Calculator installs a newer calculator straight from its own repository (offline build), with Undo and a way back to the shipped one. The GitHub token needs read access to both repositories.
- **Databases other than MySQL/MariaDB:** the database type (MySQL/MariaDB, SQL Server, PostgreSQL) is detected when you test a connection, and queries, the column list and the connector builder use that database's own syntax. New drivers: pymssql and pg8000 (this update includes Python packages).
- **Connector builder wire view:** every column is a dot on the left, every value the suite needs is a dot on the right; drag a wire between them to link, click a wire to unlink.
- **Admin › Connections:** a typed password stays in the box after **Test**, so it can be saved without typing it again.

## What's new in 1.8.1

- **Scheduler:** every shift ticked for a line in Lines & Shifts counts. The Labor Budget no longer switches off a shift it has no crew for, which made 2nd shift show as off-shift.
- **Scheduler:** the board leaves out hours no shift covers (e.g. shows 06:00–23:00 instead of midnight to midnight).
- **Scheduler:** drag an order by its whole card, not just the stage chip.
- Screens pick up new styles and scripts right after an update. In 1.8.0 a browser could keep the old style file, which stopped the Admin page from scrolling.

## What's new in 1.8.0

**Operator Kiosk**
- **Supervisor button** (bottom left): a shift lead, Admin or maintenance person takes over the screen for 10 minutes to fix finished entries such as downtime reasons or QC checks.
- **QC checks** set per stage in Admin › QC checks. The first check is due as soon as the machine runs after a changeover. A check more than 10 minutes late needs a reason. Out-of-spec checks wait for a supervisor to Approve or Disapprove; disapproving takes the scrapped filters off the count.
- **Run screen:** the next changeover within a day with its screws, helix, media and side bands; the current MO's tooling and how the part has run before (scrap rate, pieces/hr, speed, downtime) on this machine and on any machine; the last 24 hours of shift reports.
- **Schedule:** a checkered-flag finish time on every MO. A live changeover shows "Currently Changing Over" and turns red when it runs over. Lunch shows whether each line runs through it.
- **Scheduled extra breaks** (e.g. 2:00 pm for 15 min on a hot day): the schedule pauses for them and stops during them aren't downtime.
- **Notification bar:** each machine's screen shows what changed for that machine (its queue, breaks, maintenance, QC).
- **Maintenance:** repair notes, Start work / Mark complete, and open / in progress / completed counts.
- **Downtime:** shift running time and overall shift downtime at the top.
- **Team:** an Edit dialog that saves only on Save.

**Admin**
- **Permission manager:** allow or deny each feature by role or by person.
- **Connector builder:** drag database columns onto what the suite needs (machine speed, counts, run signal, S2K MOs, changeover data, tooling).
- Databases outside the plant network can be allowed one at a time (Connections).
- Paycom: import only the position titles you pick.
- Supervisor and Maintenance sections in the top bar (Maintenance to be built out later).

**Labor Budget:** the new calculator with A/B budgets, and its own address (/budget/) for people who only have labor permission.

**Scheduler:** per-line "Runs through lunch" setting.

**Windows server:** ProductionSuite-Setup.zip (extract, run Setup.exe). An existing install can upload ProductionSuite-Update-….zip in Operator Kiosk › Admin › Updates.

**Linux server** (Fedora, Rocky / Alma / CentOS Stream / RHEL 9): install or update straight from this release with `packaging/linux/get.sh`. See README-LINUX.txt, or download ProductionSuite-Linux.tar.gz and run `sudo ./install.sh`.
