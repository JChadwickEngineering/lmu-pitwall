# LMU PitWall

Engineer-side pit wall for Le Mans Ultimate. Runs on the engineer's PC next to LMU (second monitor),
reading LMU's native `LMU_Data` shared memory. No plugin and no relay from the driver's PC.

## Setup
1. `pip install -r requirements.txt` (Python 3.10+, Windows)
2. Start LMU and join the session (as engineer or driver).
3. `python app.py`

Simulation, no game needed:
- `python app.py --mock`: you are the player car with full telemetry.
- `python app.py --mock --engineer`: no player car, team car found by name.
- `python app.py --mock --engineer --dead`: remote telemetry zeroed, to see the reduced view.
- `--shots DIR`: headless, runs the simulation and saves a screenshot of each tab.

## Car selection
The top bar picks the car in this order:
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
  any of them as Current or Compared, differences marked CHG. The game does not share setup values,
  so they are typed in.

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

## Files written
- `logs/`: CSV of all channels per session.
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
