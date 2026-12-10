"""Checks for the Analysis workspace without the game: a synthetic LMU telemetry file (DuckDB, same
layout as the game's), the run statistics and race reference figures, the library matching an LMU file
to the tool's own recording, and the race summary. Run with: python test_analysis.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the lmu_engineer folder, for pitwall

import json
import math
import tempfile
from types import SimpleNamespace

import numpy as np

from pitwall.analysis import lmu_files
from pitwall.game import recorder
from pitwall.analysis import session_analysis as SA
from pitwall.analysis import track_geometry as TG
from pitwall.analysis.library import Library, _parse_utc

TRACK, L = "Test Track", 1000.0
START = "2026-12-01T10_00_00Z"            # file name time; ET 100 s is this wall time
T_ZERO = 100.0
# lap durations: out lap, five flying laps (+0.1 s each), in lap, out lap, three flying laps, part lap
DURS = [25.0, 20.0, 20.1, 20.2, 20.3, 20.4, 24.0, 26.0, 20.0, 20.1, 20.2, 10.0]
PIT_OUT_1 = 2.0                           # leaves the pits 2 s after the recording starts
R = L / (2 * math.pi)                     # the track is a circle


def lap_starts():
    t, out = T_ZERO + PIT_OUT_1, []
    for d in DURS:
        out.append(t)
        t += d
    return out, t


def make_lmu_file(path):
    import duckdb
    starts, t_end = lap_starts()
    gps = np.arange(T_ZERO, t_end, 0.01)                  # 100 Hz session time

    def lap_of(t):
        i = np.searchsorted(starts, t, side="right") - 1
        return np.clip(i, 0, len(starts) - 1)

    def lap_dist(t):
        i = lap_of(t)
        s = np.asarray(starts)[i]
        d = np.asarray(DURS)[i]
        return np.where(t < starts[0], 0.0, np.clip((t - s) / d, 0, 1) * L)

    # fuel 2.5 L and 0.5 % tyre per lap; refuelled and new tyres in the stop (before lap 8)
    def progress(t):
        i = lap_of(t)
        frac = np.clip((t - np.asarray(starts)[i]) / np.asarray(DURS)[i], 0, 1)
        run2 = i >= 7
        return np.where(run2, (i - 7) + frac, i + frac) * np.where(t < starts[0], 0, 1)

    pit_in, pit_out = starts[6] + 18.0, starts[7] + 4.0   # in the lane across the line
    con = duckdb.connect(path)
    chans = []

    def sampled(name, hz, values, wheels=False):
        cols = [np.asarray(v, float) for v in values] if wheels else [np.asarray(values, float)]
        names = [f"value{i}" for i in range(1, 5)] if wheels else ["value"]
        # bulk load: unnest of list parameters (executemany is far too slow for 100 Hz channels)
        sel = ", ".join(f"unnest(?)::double as {n}" for n in names)
        con.execute(f'create table "{name}" as select {sel}', [c.tolist() for c in cols])
        chans.append((name, hz, ""))

    def event(name, rows):
        ts, vs = zip(*rows)
        con.execute(f'create table "{name}" as select unnest(?)::double as ts, unnest(?)::double as value',
                    [list(map(float, ts)), list(map(float, vs))])

    sampled("GPS Time", 100, gps)
    t50, t10 = gps[::2], gps[::10]
    sampled("Lap Dist", 50, lap_dist(t50))
    spd = np.array([L / DURS[i] * 3.6 for i in lap_of(t50)])
    sampled("Ground Speed", 50, spd)
    sampled("Throttle Pos Unfiltered", 50, np.full(len(t50), 100.0))
    sampled("Brake Pos Unfiltered", 50, np.zeros(len(t50)))
    sampled("Fuel Level", 10, np.where(lap_of(t10) >= 7, 60.0, 50.0) - 2.5 * progress(t10))
    sampled("Virtual Energy", 10, np.zeros(len(t10)))     # a car without virtual energy
    sampled("Tyres Wear", 10, [100.0 - 0.5 * progress(t10)] * 4, wheels=True)
    sampled("TyresPressure", 10, [np.full(len(t10), 160.0)] * 4, wheels=True)
    for side in ("Left", "Centre", "Right"):
        sampled(f"TyresTemp{side}", 10, [np.full(len(t10), 80.0)] * 4, wheels=True)
    sampled("Brakes Temp", 10, [np.full(len(t10), 450.0)] * 4, wheels=True)
    # the circle, in the game's lat/lon projection around lat 60, lon 0
    ang = 2 * math.pi * lap_dist(t10) / L
    sampled("GPS Latitude", 10, 60.0 + R * np.sin(ang) / 110540.0)
    sampled("GPS Longitude", 10, (R * np.cos(ang)) / (111320.0 * math.cos(math.radians(60.0))))
    con.execute("create table channelsList (name varchar, frequency double, unit varchar)")
    con.executemany("insert into channelsList values (?, ?, ?)", chans)
    event("Lap", [(s, n) for n, s in enumerate(starts, 1)])
    ends = [s + d for s, d in zip(starts, DURS)][:-1]
    event("Lap Time", [(e, d) for e, d in zip(ends, DURS)])
    event("Last Sector1", [(e, d * 0.3) for e, d in zip(ends, DURS)])
    event("Last Sector2", [(e, d * 0.65) for e, d in zip(ends, DURS)])     # cumulative, as the game writes it
    # the game's sector counter: 1 from the line, 2 from the first sector line, 0 from the second
    event("Current Sector", sorted([(st, 1) for st in starts]
                                   + [(st + d * 0.3, 2) for st, d in zip(starts, DURS)]
                                   + [(st + d * 0.65, 0) for st, d in zip(starts, DURS)]))
    event("In Pits", [(T_ZERO, 1), (T_ZERO + PIT_OUT_1 - 0.5, 0), (pit_in, 1), (pit_out, 0)])
    event("TyresCompound", [(T_ZERO, 0)])
    # the gearbox passes through neutral mid-lap while moving
    event("Gear", [(T_ZERO, 3), (starts[1] + 5.0, 0), (starts[1] + 5.05, 4)])
    setup = {"VM_FRONT_TIRE_COMPOUND": {"stringValue": "Medium", "value": 0, "caption": "", "available": True},
             "VM_REAR_WING": {"stringValue": "P3", "value": 3, "caption": "Wing", "available": True}}
    con.execute("create table metadata (key varchar, value varchar)")
    con.executemany("insert into metadata values (?, ?)",
                    [("DriverName", "Test Driver"), ("TrackName", TRACK), ("SessionType", "Practice"),
                     ("CarName", "Test Car #1:LM"), ("CarClass", "GT3"), ("CarSetup", json.dumps(setup))])
    con.close()


def check_summary(s):
    laps = {x["n"]: x for x in s["laps"]}
    assert len(laps) == 12, len(laps)
    kinds = [laps[n]["kind"] for n in range(1, 13)]
    assert kinds == ["OUT", "", "", "", "", "", "IN", "OUT", "", "", "", "PART"], kinds
    assert [r["laps"] for r in s["runs"]] == [list(range(1, 8)), list(range(8, 13))], s["runs"]
    assert [n for n in laps if laps[n]["valid"]] == [2, 3, 4, 5, 6, 9, 10, 11]
    assert laps[3]["time"] == 20.1 and laps[3]["compound"] == "Medium"
    assert laps[2]["sectors"] == [6.0, 7.0, 7.0], laps[2]["sectors"]
    assert abs(laps[3]["fuel_used"] - 2.5) < 0.1, laps[3]["fuel_used"]
    assert laps[3]["ve_used"] is None, "a car without virtual energy reports none"
    assert all(abs(w - 0.5) < 0.03 for w in laps[3]["wear_used"]), laps[3]["wear_used"]
    assert abs(s["L"] - L) < 15, s["L"]
    assert len(s["sector_d"]) == 2 and all(abs(a - b) < 15 for a, b in zip(s["sector_d"], (0.3 * L, 0.65 * L))),         s["sector_d"]
    assert s["klass"] == "GT3" and s["track"] == TRACK and s["type"] == "P"
    assert s["setup"]["VM_REAR_WING"]["value"] == "P3"
    print("LMU file summary ok")


def check_trace(f, s):
    laps = {x["n"]: x for x in s["laps"]}
    a = f.lap_trace(laps[2], s["L"], s["origin"])
    b = f.lap_trace(laps[3], s["L"], s["origin"])
    ok = ~np.isnan(a["t"])
    assert abs(a["t"][ok][-1] - 20.0 * a["d"][ok][-1] / L) < 0.05, "time along the lap"
    assert abs(np.nanmean(a["speed"]) - 180.0) < 1.0
    assert not (a["gear"][a["speed"] > 30] == 0).any(), "neutral during a shift is held at the last gear"
    radius = np.hypot(a["x"] - np.nanmean(a["x"]), a["y"] - np.nanmean(a["y"]))
    assert abs(np.nanmedian(radius) - R) / R < 0.02, "GPS projection scale"
    dl = SA.delta_trace(b, a)
    assert abs(dl[ok][-1] - 0.1 * b["d"][ok][-1] / L) < 0.02, "lap 3 is 0.1 s slower, spread along the lap"
    _edges, who = SA.fastest_by_segment([a, b])
    assert (who == 0).all(), "lap 2 is quicker in every mini-sector"
    print("lap trace ok")


def check_stats(s):
    r1 = SA.run_stats(s, 1, effect=0.03, correct=False)
    assert r1["clean"] == 5 and r1["best"] == 20.0 and abs(r1["avg"] - 20.2) < 1e-9
    assert abs(r1["trend"] - 0.1) < 1e-6, r1["trend"]
    assert abs(r1["fuel_per_lap"] - 2.5) < 0.1 and r1["ve_per_lap"] is None
    rc = SA.run_stats(s, 1, effect=0.03, correct=True)
    # 2.5 L less fuel each lap at 0.75 kg/L and 0.03 s/kg: correcting adds 0.05625 s/lap to the trend
    assert abs(rc["deg"] - (0.1 + 2.5 * 0.75 * 0.03)) < 0.01, rc["deg"]
    r2 = SA.run_stats(s, 2, effect=0.03, correct=False)
    ref = SA.reference_figures([(s, r1), (s, r2)])
    # run 1 (5 clean laps) gives its fresh-tyre lap from the trend; run 2 is too short for a trend
    assert r2["clean"] < SA.TREND_MIN_LAPS, r2["clean"]
    assert abs(ref["start_lap_s"] - (19.9 + r2["avg"]) / 2) < 1e-6, (ref["start_lap_s"], r2["avg"])   # run 1: 20.2 - 0.1 x 3
    assert abs(ref["deg"]["Medium"] - 0.1) < 1e-6 and abs(ref["fuel_per_lap"] - 2.5) < 0.1
    st = SA.session_stats(s)
    assert st["best"] == 20.0 and abs(st["theoretical"] - 20.0) < 1e-6 and st["stops"] == 1
    print("run statistics and reference figures ok")


def car(cid, prog, lane, stops, place, klass="GT3"):
    laps = int(prog // L)
    return SimpleNamespace(id=cid, driver=f"Driver {cid}", vehicle=f"Team {cid} #{cid}:LM", klass=klass,
                           number=str(cid), team=f"Team {cid}", place=place, laps=laps, lap_dist=prog - laps * L,
                           in_lane=lane, pit_state=0, n_stops=stops, last_lap=20.0, best_lap=20.0, gap_leader=0.0,
                           speed=180.0, sector=1, fuel_frac=0.5, pos=(math.cos(prog / R) * R, math.sin(prog / R) * R),
                           is_player=False)


def record_race(folder, wall0):
    """Two GT3 cars for 300 s; car 1 (engineered, not the player) stops once from ET 160 to 190."""
    rec = recorder.SessionRecorder(folder)
    p1 = p2 = 0.0
    stops, prev_lap, stint, fuel = 0, 0, 1, 60.0
    t_cross = T_ZERO + 0.4                # the car crosses the line 0.4 s into the recording
    for i in range(3001):
        et = T_ZERO + 0.5 + i * 0.1
        lane = 160.0 <= et < 190.0
        p1 += (20.0 if lane else 50.0) * 0.1
        p2 += 49.0 * 0.1
        if et >= 190.0 and stops == 0:
            stops, stint, fuel = 1, 2, 60.0
        fuel -= 2.5 * (20.0 if lane else 50.0) * 0.1 / L
        place1 = 1 if p1 >= p2 else 2
        cars = [car(1, p1, lane, stops, place1), car(2, p2, False, 0, 3 - place1)]
        me = cars[0]
        events = []
        if me.laps > prev_lap:
            kind = "IN" if 150.0 < et <= 175.0 else ("OUT" if 175.0 < et <= 200.0 else "")
            events.append(SimpleNamespace(lap=me.laps, time=et - t_cross, kind=kind, stint=stint, driver="Driver 1",
                                          fuel=fuel, ve=None))
            prev_lap, t_cross = me.laps, et
        own = SimpleNamespace(source="telemetry", lap_number=me.laps + 1, ch={"speed": me.speed, "throttle": 100.0},
                              tyre_wear=[0.9] * 4, compound_f="Medium")
        snap = SimpleNamespace(session=SimpleNamespace(track=TRACK, session=10, et=et, track_len=L, end_et=3600.0,
                                                       max_laps=0, track_temp=30.0),
                               wall=wall0 + (et - T_ZERO), cars=cars)
        rec.update(snap, me, own, events)
    rec.close()
    return rec.path


def check_recording(path):
    s = recorder.summarise(path)
    assert s["has_field"] and s["has_trace"] and s["klass"] == "GT3" and s["L"] == L
    flying = [x for x in s["laps"] if x["valid"]]
    assert flying and all(abs(x["time"] - 20.0) < 0.2 for x in flying), [x["time"] for x in flying]
    assert any(x["kind"] == "IN" for x in s["laps"]) and len(s["runs"]) == 2
    tr = recorder.own_trace(path, flying[1], s["L"])
    assert tr is not None and abs(tr["t"][0]) < 1e-6, "lap timed from the line, not from the tick that saw it"
    assert abs(np.nanmax(tr["t"]) - flying[1]["time"]) < 0.15, (np.nanmax(tr["t"]), flying[1]["time"])
    meta, drivers, field, cross = recorder.field_rows(path)
    rs = SA.race_summary(meta, drivers, field, cross, 1)
    assert len(rs["stops"]) == 1 and len(rs["stints"]) == 2, rs
    stop = rs["stops"][0]
    assert abs(stop["lane_s"] - 30.0) < 1.5, stop
    assert stop["around"] and stop["around"][0]["car"] == "2"
    assert rs["stints"][0]["place_end"] == 1 and rs["stints"][1]["place_end"] == 2, "the stop costs the lead"
    print("recording round trip and race summary ok")


def check_library(tmp, lmu_dir):
    lib = Library(tmp, lmu_dir)
    for p in lib.pending():
        assert lib.index_one(p) is not None, lib.errors
    entries = lib.rebuild()
    assert len(entries) == 1, [e.sources() for e in entries]
    e = entries[0]
    assert e.sources() == "LMU + tool", e.sources()
    lap = next(x for x in e.main["laps"] if x["valid"])
    assert lib.trace(e, lap) is not None
    lib.set_reference(e.id, 1, True)
    assert lib.reference_runs("test track") == [(e, 1)], "track names match whatever their spelling"
    lib.keep(e.id)
    assert os.path.exists(os.path.join(lib.dirs["kept"], os.path.basename(e.lmu["path"])))
    lib.close()
    # a second library reads the summaries back from the index without opening the files
    lib2 = Library(tmp, lmu_dir)
    assert lib2.pending() == [] and len(lib2.rebuild()) == 1
    print("library matching, tags and index ok")


def check_geometry():
    """Centre line, edges and apexes from Path Lateral / Track Edge: an ellipse driven anticlockwise (left-hand
    bends, tightest at the ends of the long axis), 6 m to the left edge and 8 m to the right, by laps that
    weave across the track. The centre line must come back to within 0.3 m whatever the car's line."""
    a, b = 200.0, 100.0
    th = np.linspace(0, 2 * np.pi, 20001)
    ex, ey = a * np.cos(th), b * np.sin(th)
    s_ = np.concatenate([[0.0], np.cumsum(np.hypot(np.diff(ex), np.diff(ey)))])
    Lg = float(s_[-1])
    traces = []
    for k in range(4):
        d = np.arange(0.0, Lg, 7.0) + k * 1.3
        d = d[d < Lg]
        t = np.interp(d, s_, th)
        cx, cy = a * np.cos(t), b * np.sin(t)
        tx, ty = -a * np.sin(t), b * np.cos(t)
        n = np.hypot(tx, ty)
        lx, ly = -ty / n, tx / n                                   # left of travel (towards the middle)
        lat = 5.0 * np.sin(d / 37.0 + k)                          # + is right of the centre line
        edge = np.where(lat > 0, 8.0, -6.0)
        traces.append({"d": d, "x": cx - lat * lx, "y": cy - lat * ly, "lateral": lat, "edge": edge})
    g = TG.build(traces, Lg)
    assert g is not None and g["laps"] == 4
    r = np.hypot(g["x"] / a, g["y"] / b)                          # 1 on the true centre line
    dev = np.abs(r - 1) * b
    assert np.percentile(dev, 95) < 0.3, np.percentile(dev, 95)
    assert abs(np.median(g["lw"]) - 6.0) < 0.2 and abs(np.median(g["rw"]) - 8.0) < 0.2, (np.median(g["lw"]), np.median(g["rw"]))
    ap = TG.apexes(g)
    ends = [0.0, Lg / 2]                                           # the tight ends of the ellipse
    assert len(ap) == 2 and all(min(abs(pd - e), Lg - abs(pd - e)) < 10 for (pd, _k), e in zip(ap, ends)), ap
    assert all(k_ < 0 for _d, k_ in ap)                            # left-hand bends: negative like steering
    sn = TG.snap([(Lg / 2 + 30.0, "T1"), (Lg / 4, "T2")], g)
    assert abs(sn[0][0] - ap[1][0]) < 1e-6 and sn[1][0] == Lg / 4, sn   # onto the apex; a straight stays put
    print("track geometry ok")


def check_live_recording(tmp):
    """The engineered car's live telemetry, written as one of LMU's own files and read back."""
    import time
    from pitwall.game import sources, telemetry_file as TF
    work, save = os.path.join(tmp, "work"), os.path.join(tmp, "saved")
    os.makedirs(save)
    LT, v = 1000.0, 50.0                      # 20 s laps at 180 km/h
    TF.FLUSH_S = 0.0                          # write every sample's worth: the joins must not show

    def drive(w, t0, t1, pits=(), player=False, lost=(), flag=1e9):
        for i in range(int((t1 - t0) * 30)):
            et = t0 + i / 30.0
            if any(a <= et < b for a, b in lost):
                continue
            prog = v * (et - t0)
            lap, d = int(prog // LT), prog % LT
            set_ = int(et * 5) / 5.0          # the timing data moves five times a second
            sp = v * max(set_ - t0, 0.0)
            done = int(sp // LT)
            lane = any(a <= et < b for a, b in pits)
            a = sp / LT * 2 * math.pi
            fin = int(set_ >= flag)
            c = sources.Car(id=7, driver="Ann Other", vehicle="Team #7:LM", klass="LMGT3", place=1, laps=done,
                            lap_dist=sp % LT, in_pits=lane, pit_state=0, n_stops=0,
                            last_lap=-1.0 if done == 3 else 20.0, best_lap=20.0, gap_leader=0.0, speed=v,
                            is_player=player, pos=(100 * math.cos(a), 100 * math.sin(a)), finish_status=fin,
                            lap_start_et=t0 + done * 20.0, sector=1 + int(sp % LT / LT * 3), last_s1=6.5, last_s2=13.0)
            ses = sources.Session(track="Test Layout", session=10, et=set_, end_et=0, max_laps=0, track_len=LT, phase=5,
                                  yellow=0, rain=0.0, track_temp=30.0, ambient_temp=20.0, num_vehicles=1)
            lap = min(lap, int(v * (flag - t0) // LT) - 1) if fin else lap      # its lap count stops at the flag
            ch = {"speed": v * 3.6, "throttle": d / 10.0, "brake": 0.0, "gear": 4 + lap % 2, "rpm": 0.0,
                  "ve": 100.0 - prog / 500.0, "steer": 5.0, "tyre_t_FL": None, "susp_FL": 0.0}
            own = sources.Own(et=et, lap_number=lap + 1, lap_start_et=t0 + lap * 20.0, speed=v, ch=ch, ve=ch["ve"],
                              pos=(100 * math.cos(prog / LT * 2 * math.pi), 100 * math.sin(prog / LT * 2 * math.pi)))
            if et > t0 + 70:
                own.ch["fuel"] = 50.0          # a channel that starts late
            w.update(SimpleNamespace(session=ses, wall=1796900000.0 + et), c, own)

    w = TF.TelemetryWriter(work, lambda: save, save, venue=lambda t: "Test Venue")
    drive(w, 100.0, 221.0, pits=[(99, 103)], lost=[(150.0, 152.5)], flag=220.0)
    assert w.recording
    w.close()
    assert os.listdir(work) == [] and w.messages.get().startswith("Telemetry saved"), os.listdir(work)
    path, = [os.path.join(save, n) for n in os.listdir(save)]
    assert lmu_files.parse_name(path)["type"] == "R", path
    f = lmu_files.LmuFile(path, os.path.join(tmp, "cache2"))
    s = f.summarise()
    assert (s["track"], s["layout"], s["klass"], s["driver"]) == ("Test Venue", "Test Layout", "GT3", "Ann Other")
    assert [x["n"] for x in s["laps"]][:6] == [0, 1, 2, 3, 4, 5], [x["n"] for x in s["laps"]]
    assert [x["kind"] for x in s["laps"]][:6] == ["OUT", "", "", "", "", ""], [x["kind"] for x in s["laps"]]
    assert [x["valid"] for x in s["laps"]][:6] == [False, True, False, True, True, True]   # lap 3: track limits
    assert all(abs(x["time"] - 20.0) < 0.05 for x in s["laps"][1:6]), [x["time"] for x in s["laps"]]
    assert abs(s["laps"][4]["ve_used"] - 2.0) < 0.1 and abs(s["L"] - LT) < 15, s["L"]
    assert not {"Susp Pos", "Engine RPM", "TyresTempCentre"} & f.tables       # never sent: left out, not zeros
    n = {t: len(f.channel(t)[0]) for t in ("Ground Speed", "Lap Dist", "Fuel Level", "GPS Latitude")}
    assert len(set(n.values())) == 1 and len(f.gps_time()) == 5 * n["Lap Dist"], n
    assert np.allclose(np.diff(f.gps_time()), 0.01, atol=1e-6)
    tr = f.lap_trace(s["laps"][1], LT, [60.0, 0.0])
    assert np.nanmax(np.abs(tr["throttle"] - tr["d"] / 10.0)[20:-20]) < 1.5
    r = np.hypot(tr["x"], tr["y"])[20:-20]
    assert np.nanmax(np.abs(r - 100.0)) < 1.5, (np.nanmin(r), np.nanmax(r))
    f.close()

    w = TF.TelemetryWriter(work, lambda: save, save, recover=False)
    drive(w, 100.0, 140.0, player=True)       # the car on this PC: LMU writes its own file
    assert not w.recording
    drive(w, 100.0, 110.0)                    # too short to keep
    w.close()
    assert len(os.listdir(save)) == 1 and os.listdir(work) == []

    w = TF.TelemetryWriter(work, lambda: os.path.join(tmp, "gone"), save, recover=False)
    drive(w, 5000.0, 5060.0)                  # the app dies: what was written is saved the next time it starts
    w._q.put(None)
    w._th.join()
    import gc
    del w
    gc.collect()
    left = os.listdir(work)
    assert any(x.endswith(".duckdb") for x in left), left
    w = TF.TelemetryWriter(work, lambda: os.path.join(tmp, "gone"), save)
    w.close()
    assert len(os.listdir(save)) == 2 and os.listdir(work) == [], (os.listdir(save), os.listdir(work))
    print("live telemetry recording ok")


if __name__ == "__main__":
    check_geometry()
    if not lmu_files.available():
        raise SystemExit("duckdb is not installed: pip install duckdb")
    with tempfile.TemporaryDirectory() as tmp:
        lmu_dir = os.path.join(tmp, "Telemetry")
        os.makedirs(lmu_dir)
        path = os.path.join(lmu_dir, f"Test Track_P_{START}.duckdb")
        make_lmu_file(path)
        f = lmu_files.LmuFile(path, os.path.join(tmp, "cache"))
        s = f.summarise()
        check_summary(s)
        check_trace(f, s)
        f.close()
        check_stats(s)
        wall0 = _parse_utc(START.replace("_", ":"))
        rec_path = record_race(os.path.join(tmp, "sessions", "recorded"), wall0)
        check_recording(rec_path)
        check_library(tmp, lmu_dir)
        check_live_recording(tmp)
    print("all analysis checks passed")
