# Virtual Pit Wall

Engineer-side pit wall and analysis tool for Le Mans Ultimate. Runs on the engineer's PC next to LMU (second
monitor), reading LMU's native `LMU_Data` shared memory. No plugin and no relay from the driver's PC.

Three workspaces, picked from the top bar:
- **LIVE**: Telemetry, Pit wall, Timing and Race control, while a session runs.
- **PLAN**: Race setup, Stint plan and Car setup, before and during a race.
- **ANALYSIS**: past sessions from LMU's own telemetry files plus the tool's recordings.

The tool opens on LIVE when LMU is in a session, otherwise on ANALYSIS, and never switches by itself after
that. Recording carries on in the background whichever workspace is shown; the top bar flags a live session
(click it to go to LIVE).

## Setup
1. `pip install -r requirements.txt` (Python 3.10+, Windows)
2. Start LMU and join the session (as engineer or driver).
3. `python app.py`, or run `Virtual Pit Wall.exe` (built with `packaging\build_exe.ps1`).

## Folders
- `app.py`: starts the app.
- `pitwall/`: the code.
  - `game/`: reading LMU's shared memory (`sources.py`, `lmu_structs.py`), the channel list and the
    session recorder.
  - `live/`: the LIVE workspace: timing, pit stop prediction (`pit_analysis.py`), the ring, track model,
    track map and the Excel live write.
  - `plan/`: the PLAN workspace: the planner, its tabs, the workbook export and import, and the lap time
    and car data for Race setup (`race_data.py`).
  - `analysis/`: the ANALYSIS workspace: the session library, LMU's telemetry and results files, run
    figures and track geometry.
  - `paths.py`: where everything below lives.
- `resources/`: what the app ships with: `circuits.json`, `laptimes_104.json`, the icon and
  `templates/LMU_Stint_Planner_Template.xlsx` (bundled inside the .exe).
- `userdata/`: what the app writes and learns (see Files written). Not in git.
- `tools/`: `oni_laptimes.py` (refresh the 104% lap times), `make_icon.py`, `capture.py`, `check_layout.py`.
- `tests/`: `python tests\test_planner.py` and so on, from this folder.
- `packaging/`: the PyInstaller spec and `build_exe.ps1`.

Simulation, no game needed:
- `python app.py --mock`: you are the player car with full telemetry.
- `python app.py --mock --engineer`: no player car, team car found by name.
- `python app.py --mock --engineer --dead`: remote telemetry zeroed, to see the reduced view.
- `--shots DIR`: headless, runs the simulation and saves a screenshot of each tab.
- `--shot-seconds N`: simulated seconds before the shots (default 450).
- `--sessions DIR`: use `DIR/sessions` for the library and recordings instead of `userdata/sessions`
  (keeps test runs out of the real library). `--shots` runs write their race files and track profiles into
  a scratch folder, never into `userdata/`.
- `--no-log`: do not record.

## Car selection
The Car box and "Team name contains" sit in the top bar on LIVE only (they do not apply to ANALYSIS or PLAN). They pick the car in this order:
1. the car chosen in the Car box;
2. the player's car;
3. the telemetry player;
4. the first car whose team name (the vehicle name before `#`) contains the "Team name contains" text, preferring cars with live telemetry.

## Telemetry tab
- Distance traces against the reference lap: delta, speed, throttle/brake, gear, steering, RPM and g.
- Use the Channels menu to add more plots (tyres, brakes, temperatures and so on).
- Reference: the driver's best lap (default), the car's best by any driver, or a reference saved per track/car/class (`refs/`).
- Side panel: driver, fuel, VE, SoC, tyres and brakes, plus the lap table.
- Everything the game sends is shown; anything it does not send for the car is left out of the traces, the panel
  and the Channels menu. For another driver's car that leaves speed, pedals, steering, gear, rpm, g, brake bias,
  TC working, virtual energy and track limit steps (fuel is estimated).
- Values that mostly stand still (fuel, VE, battery, brake bias, migration, aids, TC, ABS, anti-roll bars, track limit
  steps) are numbers in the panel, not traces. ANALYSIS still offers them as traces.
- Channels with no real data for 15 s are hidden.
  - Measured channels must change to count as live.
  - Settings channels (TC, ABS, map and so on) only need to be non-zero.
- Corner numbers are drawn on every trace.

## Pit wall tab
- The ring shows the field by lap distance, in your class by default, with a toggle for all classes. It also shows:
  - sectors and corner numbers;
  - PIT OUT and LAST CALL markers;
  - the rejoin point with ±N s markers;
  - the stop loss and the position change in the centre.
- Hover over a car to see the driver. Team cars are highlighted.
- The table lists the predicted order after the stop, with gaps and each rival's estimated stop.
  - `f`: from the rival's fuel level.
  - `*`: from the field or your planned stint.
  - `h`: from history: before any stint is seen this session and with *Rivals' stint if unseen* at 0 (a
    typed stint always wins), the class's stints on this layout in LMU's results files, else the laps its
    fuel and VE use allows on a full tank (see *Results* below). History counts stints between refuels, so
    it is about fuel and VE range; a tyre-only or penalty stop does not end one.
- Stop loss is either manual, or Auto: measured from every stop in the session and saved per track in `tracks.json`.
- *View*: **Ring**, **Track map** or **Both** side by side (kept in the settings).
  - The track map is the circuit as the field draws it (the same outline the ring's corners come from, built
    from every car's world position), with every car at its live position, coloured by class.
  - Your car is ringed in yellow, team cars in white; numbers show for your class and team cars. Hover over a
    car for the driver, team and place. *Ring: show all classes* applies to the map too.
  - It also shows S/F, S1 and S2, corner numbers on the outside of each bend, pit entry (orange) and exit
    (green), LAST CALL, and the rejoin point with the traffic window as a pink stretch of track.
  - A sector under a yellow flag is painted yellow, on the map and the ring, with the car in trouble ringed on the map.
  - Until most of the lap has been seen the map says how much of the outline it has.
  - Orientation: whether world z points up or down the map depends on the handedness of LMU's world, which no
    field states. The track model works it out from `mPathLateral` (+ is right of travel): a car right of the
    field's line has to sit right of it on the map. Until 300 samples settle it the map draws z up; the result
    is saved in the track file and in the recording, so ANALYSIS draws recorded laps the same way.

## Timing tab
- A timing screen for your class (or any class, or all): position in class, number, team, driver, laps, gap
  to the class leader, interval to the car ahead, last and best lap, the three sectors, pit stops and
  penalties to serve, and a status (PIT, OUT lap, STOP on track, GAR in the garage, DNF, DQ).
- Sectors fill in as each is completed, from the game's own sector times; until then the previous lap's time
  shows dimmed. Purple is the class best, green a personal best. A lap whose time the game will not count
  (track limits) shows struck through in red and counts for no best.
- Gaps work like timing loops: 400 points round the lap, and the gap is how long ago the car ahead passed the
  point the car has just passed. More than a lap down shows as +N L.
- Your car is highlighted in yellow, team cars in white. The S1 S2 S3 boxes turn yellow under a local yellow.

## Race control tab
- A log of race events, newest first, filtered by type and by cars (your class, all, or team cars):
  - yellow flag per sector and the sector clear again;
  - car stopped on track (3 s or more, with sector and lap distance), under green or full-course yellow;
  - penalty given and served (from each car's count of penalties to serve);
  - lap time deleted: the game's count-lap flag drops during the lap (usually track limits);
  - track limits steps, with the steps per penalty, for cars whose telemetry the game sends;
  - off track, for every car: `mPathLateral` past `mTrackEdge` (the half-width on the car's side) by more than
    1 m, so all four wheels are out; once per excursion, with the nearest corner, the side and how many times
    this session. It is not the game's track-limits ruling (some kerbs and run-offs are allowed), so it is
    reported as off track;
  - retired, disqualified, new class best lap, and session phase changes (green, chequered and so on).
- LMU gives no race control messages as text in its shared memory, so every event is read from timing data.
  Track limits steps are only known for cars with telemetry (your own when driving; as engineer, check with
  `tools/capture.py` whether the team car's come through).
- `mSectorFlag` reads 11 for a clear sector and 1 for a yellow (from LMU's own `Sector1/2/3 Flag` recordings in
  its telemetry files); 2 and 3 show briefly at the start and after the chequered flag and are not yellows.

## Weather tab
- Track and air temperature, rain, wetness of the racing line (average, driest and wettest point) and cloud
  through the session, with a line on where it is heading over the last ten minutes: raining and heavier or
  easing, the track getting wetter or drying (and how fast), track temperature rising or falling, cloud
  building. Wind and LMU's grip level show when the game gives them. LMU gives no forecast, so this is the
  trend of what has happened, not a prediction.

## Analysis workspace
LMU writes one `.duckdb` file per session into `Le Mans Ultimate/UserData/Telemetry` with every own-car
channel and the car setup. The tool reads that folder in place (set it with the folder button on the
Sessions tab) and only records what LMU leaves out: the field (positions, gaps, stops) and, as engineer,
the team car. An LMU file and a tool recording of the same session are matched by track and start time
and shown as one session.

Tick *Record* beside the Car box to record another driver's car (remembered by driver; it carries on while you
look at other cars). The tool writes its telemetry as a `.duckdb` in LMU's own
layout (20 Hz, shown as *recorded live*). It is written out every few seconds to `userdata/sessions/live/`, and
moved to the telemetry folder when the session ends or the app closes; after a crash, at the next start. REC and
the driver's name in the top bar show it is running. Channels the game does not send for another driver's car are left out, and
fuel is worked out from virtual energy.

- **Sessions**: every session with filters (track, car, type) and its runs.
  - Tick *Race reference* on a run to use it for race planning (below).
  - *Keep* copies the LMU file into `sessions/kept/`, so it survives LMU clearing its folder.
  - *Import* adds a team-mate's `.duckdb` files into `sessions/imported/`.
  - The session picked here is the one the Laps tab's lap table shows (and the other way round).
- **Stints**: per run lap time with a trend line, tyre wear, fuel, VE and tyre temperatures.
  - Fuel correction (toggle) takes away the lap time the fuel weight costs, at a fixed s per kg per lap
    (default 0.03 for GT3, 0.035 for prototypes; fuel taken as 0.75 kg/L).
  - The compound line shows degradation per compound over the race reference runs.
- **Laps**: the lap selector top left, the track map below it (the left column is as wide as the lap
  table) and the distance traces on the right.
  - Lap selector: pick the session (or pick it on Sessions), then tick Selected to compare a lap (up to 6, from any sessions); the
    box shows the order ticked. Lap 1 is the baseline and draws red, 2 blue, 3 green. Columns: Lap #,
    sectors 1 to 3, lap time, delta to the fastest lap. Sectors and lap times are purple for the session
    best, green when faster than lap 1, white when slower. *Hide invalid laps* (on by default) hides out,
    in, part and invalid laps; shown, they are grey. Untick a lap to drop it from the comparison.
  - *Corner names* shows corner names instead of turn numbers where the names are known (also on Track map).
  - The map under the selector is plain: the track drawn thin, at about its real width (14 m, never under
    3 px) so the corners stand out, start/finish and sector lines, turn numbers and each compared lap's car
    at the bar. Racing lines and map options are on the Track map tab.
  - Traces show the delta to the baseline, corner labels on the strip above and the sector lines (yellow
    dashed).
  - A white bar runs across every trace: drag it, click a trace or the map to move it, or use the arrow
    keys (Shift for 20 m steps).
  - The box above each trace shows each lap's value at the bar, in the lap's colour.
  - The map shows every lap's car where the bar is.
  - Channels menu as on the Telemetry tab, plus distance from the track centre.
- **Track map**: the compared laps on the map, with the same map controls as on Laps:
  - *Racing lines*: each lap's line in its colour; zoom in (wheel, or click a corner row) to see the
    differences.
  - *Quickest lap per mini-sector*: an underlay coloured by whichever lap was quickest there (50 m default).
  - *Colour by* a channel or the delta: one lap coloured, the others as lines.
  - The cars sit at the same lap distance, or at the same time as the reference car, so the gap shows as
    track distance (listed under the map). *Follow* keeps the map zoomed on the reference car.
  - The slider below picks the lap distance; *Play* runs through the lap at the reference lap's speed
    (x0.25 to x4).
  - Corner table: minimum speed and where, braking point, throttle pick-up and time through each corner.
    Click a row to zoom the map to the corner.
- Both maps draw the start/finish line (white, S/F) and the sector lines (yellow, S1 and S2 at the end of
  sectors 1 and 2), and label every corner with its number (1, 2, 3; one label per corner, chicanes
  included). Labels sit beside the track, never on it, and are re-placed as you zoom.
  - Sector lines come from LMU's own sector counter in the session's file (or another session on the same
    layout), else from `circuits.json`.
  - Corners come from `circuits.json` (official turn numbers, with names where known), else the live tool's
    track file, else are detected from the lap's curvature. Corners close together at the current zoom are
    laid out as a level row in number order beside the track.
- The track itself comes from LMU: every LMU lap records Path Lateral (the car's offset from the circuit's own
  centre path) and Track Edge (the distance from that path to the edge on the car's side). Stepping each sample
  back by Path Lateral gives the centre line whatever line the car took (laps agree to about 0.1 m), and Track
  Edge on each side gives the real width. Both maps draw the track between those edges, to scale at every zoom,
  with a thin band only when zoomed out too far to see the edges. Built from up to 24 clean laps of the layout
  and kept in `sessions/geometry/`; rebuilt when a new session of the layout is added. The tool's own recordings
  carry no such channels and are drawn as a band along the reference lap.
- Apexes: each turn from `circuits.json` moves to the tightest point of its bend on that centre line (within
  50 m, same direction), so the numbers sit on the geometric apex rather than one driver's steering peak.
- Laps from LMU's files are drawn on one map origin, so laps from different sessions line up. The tool's own
  recordings use the game's world coordinates and are not drawn on the same map as LMU laps.
- **Setups**: two session setups side by side, only the changes by default, with each session's best and
  average lap. *Copy A into the planned setups* makes it a typed setup on the Car setup tab.
- **Race summary**: stints, stops and places from a race. Places and gaps after stops need the tool to have
  recorded the field; with only LMU's file the stints are your own car's.
- **Results**: LMU's results files (`UserData/Log/Results`, next to the telemetry folder), written at the end
  of every session. They hold what shared memory has for nobody but your own car, for every car and lap:
  fuel and VE left and used, tyre wear on each corner and the compounds.
  - *Classification*: places, drivers (from the driver changes), laps, best lap, stops and status.
  - *Stints and energy*: every car's stints (split at a pit lap with a refuel), average lap, fuel and VE per
    lap and tyre wear per lap. Your cars (drivers matching your own LMU sessions) are in yellow.
  - *Race control*: track-limit warnings and points, penalties with the reason, contact with the other car
    and the impact, damage reports and driver changes. Track limits with no action are hidden by default.
  - *Class rates*: per class on this layout (track name and length within 2 %, so Bahrain Paddock is kept
    apart from Bahrain GP), fuel and VE per lap, which runs out first, laps on a full tank,
    the stint length actually run here and wear per lap, with how many laps they rest on. Rates come from the
    drop over runs of laps (the file rounds to three decimals) and are per km, so a circuit not raced yet
    borrows from the others; LIVE uses them as the rivals' stint length before any stint is seen.
  - The file writes placeholders (fuel 1.0 with nothing used) until it has data for a car, often until its
    first stop, and some sessions have no fuel data at all; those laps are left out.
- Extra plots on the Laps tab from LMU's files: brake core temperature, brake disc thickness (brake wear),
  tyre carcass and rim temperature, wheel slip from each wheel's speed (lock-up negative, wheelspin positive),
  suspension position and ride height at each corner, third elements, vertical g, steering shaft torque and
  the gap to the car ahead. The ones shared memory also has (suspension, ride heights, third elements,
  carcass temperature, vertical g, steering torque) show on LIVE too; the file-only ones are not offered there.
- VE and SoC: the game may give either as a fraction or as percent. A value over 1 fixes percent for that
  channel for the session, so a level ending under 1 % is never read as a fraction.

Race reference runs
- Runs ticked as race reference at the race plan's track feed Race setup: expected fuel and VE use, the
  start lap time and the lap time trend per compound. The source shows as *reference runs*, ranked under
  values you typed or imported, so it never overwrites them.

## Circuit table (`circuits.json`)
- One record per LMU layout: the names it matches (layout or track name), its length, the sector lines and
  the turns as `[distance m, number, name]`. A layout matches when the name matches and the length is
  within 150 m.
- Turn numbers follow the official F1/WEC circuit maps and the LMU track guides: Monza 1-11, Algarve 1-15,
  Bahrain 1-15, Spa 1-19, Fuji 1-16, Le Mans 1-21 (the LMU guide's numbering; its Esses 4.1 and 4.2 are one
  turn 4). The Bahrain Paddock and Sebring School layouts have no published numbering and are numbered in
  lap order.
- Distances were measured from steering peaks in LMU telemetry; the maps move each onto its bend's geometric
  apex when the layout has LMU geometry (see above). Long arcs such as 300R are labelled mid-arc. Monza, Algarve, Bahrain (GP and Paddock), Le Mans, Spa,
  Fuji and the Sebring School circuit are in it; edit a label or distance in the file and reopen the tool.

## Track files (`tracks/<track>.json`)
- Each file is learned from the field and saved on close or with Save track file. It holds:
  - the outline and sector lines;
  - pit entry and exit;
  - auto-detected corners.
- To use official corner numbers, edit `turns` (a list of `{"label": "T1", "dist": 412}`) and set `turns_checked: true`. Labels already in the file are kept.

## Stint planner (Race setup, Stint plan, Car setup tabs)
The tool is the planner. Each race is one file, `races/<date>_<track>_<length>.json`, saved on every change.
Rename (Race setup) gives the open race file a name of your own; its exported workbook follows.
New race starts from the last race at the same track and car. A different circuit, a practice session after
a race, or a race that restarts from lap 0 opens a new race file automatically.

Race setup
- Race and car, drivers, pit stop times, expected fuel and VE use, tyre allocation, forecast blocks and conditions.
- Values fill themselves where they can and show where they came from:
  - game: race duration, tank capacity;
  - measured: pit lane loss (the field's stops less the time stood in the box);
  - measured: refuel rate, tyre change and driver change time (your own stops, when the other parts of
    that stop are known);
  - practice: expected fuel and VE use and the start lap time.
- A value you type is never overwritten. The `auto` button hands it back to the tool.

Stint plan
- One row per stint: driver, tyre, corners changed, laps, fuel ratio and VE taken are yours to set. Fuel,
  limit (fuel or VE, whichever runs out first), save target, burn, average lap, stop time, start, end,
  time left, weather and flags are worked out.
- In and out laps are full laps: they count in stint time and fuel. The workbook template leaves them out
  of stint time, so its planned race time reads about two laps per stop short.
- The suggestion recomputes every lap from measured lap time and burn: laps per stint, adding or dropping
  stops, and the smallest VE fill for the final stint (with a margin). It never changes drivers, tyres or
  your VE choices. Accept all, or select rows and accept those.
- Finished stints lock to what happened: laps, driver, corners changed and compound (from tyre life jumping
  back up at the stop), VE and fuel at pit exit, stop loss. Unlock to correct them.
- The lap log fills from every line crossing in a race session. Laps more than the set % slower than the
  stint median are left out of the average lap automatically; tick or untick Counted to decide yourself.
  Edit, delete or add laps by hand (after a disconnect, for example).
- The Pit wall follows the plan: the headline names the planned box lap and Last Call shows on that lap.

Car setup
- The Setup sheet of the workbook, read from the template: named setups per track and car in `setups/`,
  any of them as Current or Compared, differences marked CHG.
- Setups from LMU's telemetry files at the track are listed as `Session: ...`, filled in with readings
  (pressures, temperatures, brake discs) from that session's clean laps. They are read-only: Duplicate one
  to plan from it.
- The tyre table's *Trend s/lap* is how much slower each lap of a stint gets. Planned stints without
  measured laps use it.

Excel
- Export fills a copy of `resources/templates/LMU_Stint_Planner_Template.xlsx` next to the race file, so the workbook
  works on its own as a fallback. It runs on the button, after every stop and at the flag. The workbook
  holds 10 stints, 260 laps and 4 drivers; anything beyond that is reported and left out.
- Import reads a filled planner into a new race file.
- The live write into an open workbook (Race setup tab, Excel backup) still works alongside, as a backup.
  It writes Laptimes B, E, G, H and P and the driver into Stints C, only into empty rows, and retries while
  Excel is busy.

## Other tools
- `tools/oni_laptimes.py`: refreshes `resources/laptimes_104.json` from Ohne Speed's lap time sheet.
- `tools/make_icon.py`: redraws the icon into `resources/`.
- `tools/capture.py --minutes 10 [--car "text"]`: records which shared memory fields are live, constant or always zero, plus update rates, into `userdata/captures/<time>/`. Run it in the first online session.
- `tools/check_layout.py`: builds a C++ probe against the SDK header with MSVC and checks every ctypes size and offset (280 checks, all matching).
- `tests/test_pit.py`: checks the pit prediction against the simulated race.
- `tests/test_planner.py`: checks the planner arithmetic, the suggestion, stop measurements and the workbook export and import.
- `tests/test_live.py`: checks live timing (sectors, bests, deleted laps, gaps), race control events (off track
  included), the sector flag values, the VE scale, map orientation from `mPathLateral` (both ways round),
  results file parsing and the rival stint fallback, the weather trend, and runs the simulated race through it.
- `tests/test_analysis.py`: checks reading an LMU telemetry file (built synthetically), run statistics, race
  reference figures, the tool's recording round trip and the race summary.

## Files written (all in `userdata/`)
- `sessions/recorded/`: the tool's recording of each session (SQLite: field at 1 Hz, line crossings, own
  laps, and the team car's channels at 10 Hz when you are not the driver).
- `sessions/kept/`, `sessions/imported/`, `sessions/index/` (one summary per session) and
  `sessions/cache/` (copies of LMU files; the game's own files are never opened).
- `sessions/tags.json`: Keep, notes and race reference runs.
- `settings.json` and `tracks.json`: written on close; `tanks.json`: fuel tanks learned per car.
- `tracks/`, `refs/` and `captures/`.
- `races/` (race files and exported workbooks) and `setups/`.

## Checked live (offline Sebring, game version 14200)
- Vehicle names look like `Team #N:Series`. The car number and team are parsed from them.
- `mPitGroup` holds an id such as `Group22`, not a team name.
- `mWear` is 1.0 for a new tyre, so the tool shows it as % life left.
- Brake temperatures are in Kelvin and converted to °C.
- On remote cars:
  - tyre temperatures read 0 K and pressures 0;
  - brakes read a fixed 20 °C.
  - Health hiding drops these channels.
- `mLapDist` is negative in the garage. `mLastLapTime` is -1 before the first lap.

## Checked live as an engineer (online race, Watkins Glen)
- LMU did not mark the engineered car as the player's, so it is picked in the Car box.
- That car came through like any rival's: speed, pedals, steering, gear, rpm, g, brake bias and virtual energy were
  real, while fuel (half a tank), tyres, brakes and the aid settings were placeholders.

## Still to check in an online session as engineer
- The `mVirtualEnergy` scale. LMU's own files hold VE as percent (`.duckdb`) and as a fraction (results XML).
  The tool reads a value over 1 as percent and keeps that scale for the session, so a stint ending under 1 %
  is not mistaken for a fraction.
- What `mFuelFraction` means for rival cars: it read 85/255 against 50/100 L on an AI car. The results file's
  per-lap `fuel` (fraction of the tank) for the same car and lap will settle it.
- When `mNumPitstops` increments.
- Live timing and race control:
  - the order of `mSectorFlag` (read as index 1 = S1, 2 = S2, 0 = S3, like `mSector`); its values are settled;
  - whether `mCountLapFlag` drops on remote cars when they exceed track limits;
  - whether `mTrackLimitsSteps` comes through for the team car;
  - the world axes: now found automatically (Pit wall, Orientation); check the map against LMU's own once.
