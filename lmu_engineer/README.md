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

## Stint planner tab (Excel live-write)
- Open the stint planner in Excel, pick it in the tab and connect.
- On each line crossing it writes to Laptimes:
  - B: stint;
  - E: lap time;
  - G: fuel left;
  - H: VE left.
- In and out laps get fuel and VE, a blank lap time and an IN/OUT note in P. The in-lap fuel and VE are taken at pit entry.
- The driver for each stint goes into Stints!C.
- Writes queue and retry while Excel is busy, for example while you are editing a cell.

## Other tools
- `capture.py --minutes 10 [--car "text"]`: records which shared memory fields are live, constant or always zero, plus update rates, into `captures/<time>/`. Run it in the first online session.
- `check_layout.py`: builds a C++ probe against the SDK header with MSVC and checks every ctypes size and offset (280 checks, all matching).
- `test_pit.py`: checks the pit prediction against the simulated race.

## Files written
- `logs/`: CSV of all channels per session.
- `settings.json` and `tracks.json`: written on close.
- `tracks/`, `refs/` and `captures/`.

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
