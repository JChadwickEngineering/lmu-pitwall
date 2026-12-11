# Virtual Pit Wall

A pit wall for [Le Mans Ultimate](https://lemansultimate.com) (LMU).

I engineer cars in a team race series: my team-mates drive and I run the strategy. I keep an Excel stint planner for
each round, and this app reads the race straight from the game to keep the plan up to date. It also shows where we
would come out if we boxed this lap.

It needs no game plugin, and the driver installs nothing.

![The Pit wall tab: the ring and track map, with the predicted rejoin point in pink](docs/images/pit_wall.png)

*The Pit wall tab during a simulated race.*

## What it does

### During the race (Live)

The Pit wall tab draws the field on a ring, a track map or both. It puts a pink marker where the car would rejoin and
gives the class position it would hold. The stop loss is timed from stops in the same session, or typed in. Sectors under a
yellow flag turn yellow, and the car in trouble is ringed on the map.

Telemetry plots the current lap over a reference lap. Timing has sector times and gaps for each class. LMU doesn't
send its race control messages to other programs, so the Race control tab works out its own log from the timing data.
Weather shows how the track has changed over the last ten minutes.

### The stint plan (Plan)

Each stint is a row with a driver, tyres and a lap count. Every lap, the app compares the plan with the pace and fuel
burn it has measured, then suggests changes. I choose which to accept. The plan also exports to the Excel
planner, so there is a backup if the app stops mid-race.

Car setups are kept here too, and any two can be compared side by side.

### After the race (Analysis)

LMU saves telemetry and results files after a session. The app reads those and can overlay up to six laps on a track
map. The results file also has fuel and tyre wear for rival cars, which the game doesn't send during the race.

![The Telemetry tab, with traces against the driver's best lap](docs/images/telemetry.png)

*The Telemetry tab, also simulated. This is your own car, where LMU sends everything.*

## Getting started

You need Windows, Python 3.10 or newer, and LMU on the same PC.

```powershell
git clone https://github.com/JChadwickEngineering/lmu-pitwall.git
cd lmu-pitwall\lmu_engineer
pip install -r requirements.txt
python app.py
```

Join an LMU session as a driver or an engineer, then pick the car in the **Car** box if the app hasn't found it.

To try it without the game, run a simulated race:

```powershell
python app.py --mock
```

### Building the exe

This makes `Virtual Pit Wall.exe` in the `lmu_engineer` folder. The script uses a virtual environment in `.venv` at
the top of the repository, with the requirements and PyInstaller installed.

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build_exe.ps1
```

## Limits

LMU treats a car you are engineering like any rival's. In an online race at Watkins Glen, this is what came through:

| Sent for another driver's car | Not sent |
|---|---|
| Speed, pedals, steering, gear, rpm and g | Fuel |
| Brake bias, and whether TC is working | Tyre wear, pressures and temperatures |
| Virtual energy | Brake temperatures |
| Position and lap times | TC, ABS and engine map settings |

Fuel for those cars is estimated as virtual energy times the plan's fuel ratio. At Watkins Glen it was within 0.8 L of
five readings typed in during the race. The ratio has to be right, so check it after each stop.

LMU gives no forecast either, so the Weather tab only knows what has already happened. Cars reported off track are
judged on position alone, so they won't always match the game's track limits calls.

## Your data

Race plans, setups, recordings and settings are saved in `lmu_engineer/userdata`, which Git ignores. Tick **Record**
beside the Car box to save another driver's telemetry to LMU's telemetry folder.

## Project layout

| Folder | Contents |
|---|---|
| `lmu_engineer/pitwall/game` | Reading LMU's shared memory, and recording |
| `lmu_engineer/pitwall/live` | The Live workspace |
| `lmu_engineer/pitwall/plan` | The Plan workspace and Excel export |
| `lmu_engineer/pitwall/analysis` | The Analysis workspace |
| `lmu_engineer/resources` | Circuit data, lap times, icon and workbook template |
| `lmu_engineer/tests` | Tests |
| `lmu_engineer/tools` | Scripts for checking the shared memory and refreshing data |

The [manual](lmu_engineer/README.md) covers every tab in detail.

## Running the tests

From `lmu_engineer`, run each file in `tests`:

```powershell
python tests\test_planner.py
```

## Credits

The reference lap times come from Ohne Speed's LMU lap time sheet.
