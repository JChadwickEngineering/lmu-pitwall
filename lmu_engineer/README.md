# LMU PitWall

Engineer-side pit wall and analysis tool for Le Mans Ultimate. Runs on the engineer's PC next to LMU (second
monitor), reading LMU's native `LMU_Data` shared memory. No plugin and no relay from the driver's PC.

Three workspaces, picked from the top bar:
- **LIVE**: Telemetry and Pit wall, while a session runs.
- **PLAN**: Race setup, Stint plan and Car setup, before and during a race.
- **ANALYSIS**: past sessions from LMU's own telemetry files plus the tool's recordings.

The tool opens on LIVE when LMU is in a session, otherwise on ANALYSIS, and never switches by itself after
that. Recording carries on in the background whichever workspace is shown; the top bar flags a live session
(click it to go to LIVE).

## Setup
1. `pip install -r requirements.txt` (Python 3.10+, Windows)
2. Start LMU and join the session (as engineer or driver).
3. `python app.py`

Simulation, no game needed:
- `python app.py --mock`: you are the player car with full telemetry.
- `python app.py --mock --engineer`: no player car, team car found by name.
- `python app.py --mock --engineer --dead`: remote telemetry zeroed, to see the reduced view.
- `--shots DIR`: headless, runs the simulation and saves a screenshot of each tab.
- `--shot-seconds N`: simulated seconds before the shots (default 450).
- `--sessions DIR`: use `DIR/sessions` for the library and recordings instead of the folder next to
  `app.py` (keeps test runs out of the real library).
- `--no-log`: do not record.

## Car selection
The Car box and "Team name contains" sit in the top bar on LIVE only (they do not apply to ANALYSIS or PLAN). They pick the car in this order:
1. the car chosen in the Car box;
2. the player's car;
3. the telemetry player;
4. the first car whose team name (the vehicle name before `#`) contains the "Team name contains" text, preferring cars with live telemetry.

## Telemetry tab
- Distance traces against the reference lap: delta, speed, throttle/brake, gear, steering, RPM and TC/ABS/motor map.
- Use the Channels menu to add more plots (tyres, brakes, temperatures, energy and so on).
- Reference: the driver's best lap (default), the car's best by any driver, or a reference saved per track/car/class (`refs/`).
- Side panel: driver, fuel, VE, SoC, tyres and brakes, plus the lap table.
- Channels with no real data for 15 s are hidden and listed under HIDDEN.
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
- Stop loss is either manual, or Auto: measured from every stop in the session and saved per track in `tracks.json`.

## Analysis workspace
LMU writes one `.duckdb` file per session into `Le Mans Ultimate/UserData/Telemetry` with every own-car
channel and the car setup. The tool reads that folder in place (set it with the folder button on the
Sessions tab) and only records what LMU leaves out: the field (positions, gaps, stops) and, as engineer,
the team car. An LMU file and a tool recording of the same session are matched by track and start time
and shown as one session.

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
- Export fills a copy of `templates/LMU_Stint_Planner_Template.xlsx` next to the race file, so the workbook
  works on its own as a fallback. It runs on the button, after every stop and at the flag. The workbook
  holds 10 stints, 260 laps and 4 drivers; anything beyond that is reported and left out.
- Import reads a filled planner into a new race file.
- The live write into an open workbook (Race setup tab, Excel backup) still works alongside, as a backup.
  It writes Laptimes B, E, G, H and P and the driver into Stints C, only into empty rows, and retries while
  Excel is busy.

## Other tools
- `capture.py --minutes 10 [--car "text"]`: records which shared memory fields are live, constant or always zero, plus update rates, into `captures/<time>/`. Run it in the first online session.
- `check_layout.py`: builds a C++ probe against the SDK header with MSVC and checks every ctypes size and offset (280 checks, all matching).
- `test_pit.py`: checks the pit prediction against the simulated race.
- `test_planner.py`: checks the planner arithmetic, the suggestion, stop measurements and the workbook export and import.
- `test_analysis.py`: checks reading an LMU telemetry file (built synthetically), run statistics, race
  reference figures, the tool's recording round trip and the race summary.

## Files written
- `sessions/recorded/`: the tool's recording of each session (SQLite: field at 1 Hz, line crossings, own
  laps, and the team car's channels at 10 Hz when you are not the driver).
- `sessions/kept/`, `sessions/imported/`, `sessions/index/` (one summary per session) and
  `sessions/cache/` (copies of LMU files; the game's own files are never opened).
- `sessions/tags.json`: Keep, notes and race reference runs.
- `settings.json` and `tracks.json`: written on close.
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

## Still to check in an online session as engineer
- Which telemetry the engineer client receives for the team car (run `capture.py --car "<team>"`).
- Whether `playerVehicleIdx` / `mIsPlayer` is set in the engineer slot.
- The `mVirtualEnergy` scale.
- What `mFuelFraction` means for rival cars: it read 85/255 against 50/100 L on an AI car.
- When `mNumPitstops` increments.
