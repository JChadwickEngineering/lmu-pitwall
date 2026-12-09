"""Checks for the stint planner: arithmetic, the replan suggestion, stop measurements, and the
workbook export and import. Run with: python test_planner.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the lmu_engineer folder, for pitwall

import tempfile
from types import SimpleNamespace

from pitwall.plan import planner as P
from pitwall.plan import planner_xlsx as X


def base_plan(n=10, laps=13.0):
    p = P.Plan()
    p.settings.update(duration_s=6 * 3600.0, start_lap_s=110.0, fuel_per_lap=3.4, ve_per_lap=6.4, tank_l=100.0,
                      pit_loss_s=25.0, refuel_lps=3.0, tyre_s=20.0, driver_s=8.0, fair_share=40)
    p.settings["drivers"] = ["Ana", "Ben"]
    p.stints = [P.Stint(driver="Ana" if i % 2 == 0 else "Ben", tyre="Medium", laps=laps, fuel_ratio=0.92, ve=100.0,
                        corners=[i > 0] * 4) for i in range(n)]
    return p


def test_arithmetic():
    p = base_plan()
    rows, summ, tally, _ = p.compute()
    r1, r2 = rows[0], rows[1]
    assert r1.inout == 1 and r2.inout == 2, "first stint has an in lap only, later ones an out and an in lap"
    assert abs(r1.stint_time - 14 * 110.0) < 1e-6, "in and out laps count in stint time"
    # stop before stint 2: 25 lane + max(92 L / 3 L/s, 20 s tyres) + 8 s driver change
    assert abs(r2.stop_s - (25 + 92 / 3.0 + 8)) < 1e-6, r2.stop_s
    assert r1.limit == "VE", "100 % VE at 6.4 %/lap runs out before 92 L at 3.4 L/lap"
    assert abs(r2.target - 100 / 15) < 1e-6 and r2.target_unit == "%/lap"
    assert summ["coverage"] == "SHORT"
    assert "NO TYRES LEFT" in rows[5].flags and "NO TYRES LEFT" not in rows[4].flags, "20 tyres = stints 1 to 5"
    assert tally[0]["laps"] == 65 and tally[0]["vs_fair"] == 25
    print("arithmetic ok")


def test_suggestion_prerace():
    p = base_plan()
    sug = p.suggest()
    assert sug is not None and sug.covered
    assert sug.n_stints == 13, sug
    caps = [x for x in sug.laps if x is not None]
    assert all(x + 2 <= 15 for x in caps[1:-1]), "no middle stint exceeds 15 distance laps of VE"
    assert sug.ve[12] is not None and sug.ve[12] < 100, "short fill on the final stint"
    p.apply_suggestion(sug)
    rows, summ, _t, _c = p.compute()
    assert summ["coverage"] == "COVERED", summ
    assert len(p.stints) == 13
    # an over-long plan loses stops
    q = base_plan(n=20, laps=10.0)
    s2 = q.suggest()
    assert s2.n_stints < 20 and "fewer" in s2.note, s2
    print("pre-race suggestion ok:", sug.n_stints, "stints, final fill", sug.ve[12])


def test_suggestion_live():
    p = base_plan()
    p.apply_suggestion(p.suggest())
    # an hour in, stint 3 running, burning more VE than expected
    for k in range(1, 41):
        st = 1 if k <= 14 else (2 if k <= 29 else 3)
        p.laps.append(P.Lap(lap=k, stint=st, time=111.0, fuel=60.0 - 0.1 * k, ve=100.0 - 7.0 * ((k - 1) % 15),
                            kind=""))
    live = P.Live(now=3600.0, stint=2, racing_done=10, frac=0.5, fuel=40.0, ve=30.0)
    sug = p.suggest(live)
    assert sug is not None and sug.covered, sug
    assert sug.laps[0] == 13 and sug.laps[1] == 13, "finished stints keep their laps"
    assert "7.00 %/lap" in sug.burn, sug.burn
    print("live suggestion ok:", sug.n_stints, "stints,", sug.note or "same stops", "|", sug.burn)


def test_measured_stops():
    stops = [
        {"stationary": 30.0, "fuel_added": 75.0, "corners": [False] * 4, "driver_change": False},   # 2.5 L/s
        {"stationary": 32.0, "fuel_added": 30.0, "corners": [True] * 4, "driver_change": False},    # tyres 32 s
        {"stationary": 40.0, "fuel_added": 80.0, "corners": [False] * 4, "driver_change": True},    # 32 + 8
        {"stationary": 50.0, "fuel_added": 90.0, "corners": [True] * 4, "driver_change": True},     # unknown rate case ok
    ]
    m = P.measured_stop_settings(stops)
    assert abs(m["refuel_lps"] - 2.5) < 1e-9
    assert abs(m["tyre_s"] - 32.0) < 1e-9
    assert 7.0 < m["driver_s"] < 19.0, m
    # without a refuel rate nothing that involves fuel can be split
    m2 = P.measured_stop_settings([{"stationary": 38.0, "fuel_added": 54.0, "corners": [True] * 4,
                                    "driver_change": True}])
    assert m2 == {}, m2
    print("stop measurements ok:", {k: round(v, 2) for k, v in m.items()})


def test_stop_observer():
    ob = P.StopObserver()
    own = lambda fuel, ve, wear: SimpleNamespace(source="telemetry", fuel=fuel, ve=ve, tyre_wear=wear,
                                                 compound_f="Medium", compound_r="Medium")
    car = lambda lane, speed, drv: SimpleNamespace(in_lane=lane, speed=speed, driver=drv)
    assert ob.update(0.0, car(False, 60, "Ana"), own(10, 5, [0.6] * 4)) is None
    ob.update(1.0, car(True, 20, "Ana"), own(10, 5, [0.6] * 4))
    for t in range(2, 32):
        ob.update(float(t), car(True, 0.0, "Ben"), own(10 + 2.5 * (t - 1), 100, [1.0, 1.0, 0.6, 0.6]))
    done = ob.update(40.0, car(False, 25, "Ben"), own(85, 100, [1.0, 1.0, 0.6, 0.6]))
    assert done is not None and done["corners"] == [True, True, False, False], done
    assert done["driver_change"] and abs(done["stationary"] - 30.0) < 1.01, done
    assert abs(done["fuel_added"] - 75.0) < 1e-6
    print("stop observer ok: stationary", done["stationary"], "corners", done["corners"])


def test_box_lap():
    p = base_plan(n=3)
    assert p.box_lap(0) == 14, "13 racing laps, then the in lap is lap 14"
    assert p.box_lap(1) == 14 + 1 + 13 + 1, "out lap, 13 racing laps, in lap"
    assert p.box_lap(2) is None, "the last stint has no stop"
    print("box lap ok")


def test_xlsx_roundtrip():
    p = base_plan(n=3)
    p.track, p.car, p.klass = "Monza", "BMW M4", "LMGT3"
    p.settings.update(race_name="Monza 6h", quali="Dry", race_temps="24-30", clock_start_s=13.5 * 3600)
    p.settings["forecast"] = ["Dry", "Dry", "Light rain", "Rain", "Dry"]
    p.laps = [P.Lap(1, 1, 112.3, 88.6, 93.6), P.Lap(2, 1, 110.1, 85.2, 87.2), P.Lap(3, 1, 125.0, 81.8, 80.8),
              P.Lap(4, 1, None, 78.4, 74.4, "IN"), P.Lap(5, 2, 140.0, 75.0, 99.0, "OUT")]
    cells = [c for c in X.setup_cells() if not c["fixed"]]
    setups = {"Race": {cells[0]["cell"]: "Medium", cells[1]["cell"]: 172.0, "_notes": "kerbs"},
              "Quali": {cells[1]["cell"]: 168.0}}
    p.setup_current, p.setup_compared = "Race", "Quali"
    out = os.path.join(tempfile.gettempdir(), "pitwall_test_export.xlsx")
    warn = X.export(p, out, setups)
    assert warn == [], warn
    q, su, w = X.import_xlsx(out)
    for k in ("duration_s", "start_lap_s", "pit_loss_s", "refuel_lps", "clock_start_s", "fair_share", "quali"):
        assert abs(float(q.settings[k]) - float(p.settings[k])) < 1e-6 if not isinstance(p.settings[k], str) \
            else q.settings[k] == p.settings[k], (k, p.settings[k], q.settings[k])
    assert q.settings["race_name"] == "Monza 6h"
    assert q.settings["forecast"] == p.settings["forecast"]
    assert [(s.driver, s.laps, s.ve, s.corners) for s in q.stints] == [(s.driver, s.laps, s.ve, s.corners)
                                                                         for s in p.stints]
    assert [(x.stint, x.kind) for x in q.laps] == [(x.stint, x.kind) for x in p.laps]
    assert abs(q.laps[4].time - 140.0) < 1e-6, "out lap time comes back from the note"
    assert "not counted" in q.laps[2].note, "the slow lap is marked as left out"
    assert su["Race"][cells[1]["cell"]] == 172.0 and su["Race"]["_notes"] == "kerbs" and q.setup_compared == "Quali"
    big = base_plan(n=12)
    w2 = X.export(big, out)
    assert any("12 stints" in x for x in w2), w2
    print("xlsx round trip ok")


def test_json_roundtrip():
    p = base_plan(n=3)
    p.laps = [P.Lap(1, 1, 112.3, 88.6, 93.6, counted=False)]
    p.sources["pit_loss_s"] = P.SRC_YOU
    path = os.path.join(tempfile.gettempdir(), "pitwall_test_race.json")
    p.save(path)
    q = P.Plan.load(path)
    assert q.to_json() == p.to_json()
    assert not q.offer("pit_loss_s", 30.0, P.SRC_MEASURED), "a typed value is never overwritten"
    assert q.offer("tank_l", 110.0, P.SRC_GAME) and q.get("tank_l") == 110.0
    seeded = q.seeded_copy()
    assert seeded.laps == [] and len(seeded.stints) == 3 and seeded.sources == {"pit_loss_s": P.SRC_YOU}
    print("json round trip ok")


if __name__ == "__main__":
    test_arithmetic()
    test_suggestion_prerace()
    test_suggestion_live()
    test_measured_stops()
    test_stop_observer()
    test_box_lap()
    test_xlsx_roundtrip()
    test_json_roundtrip()
    print("all planner checks passed")
