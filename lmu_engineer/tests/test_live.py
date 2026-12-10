"""Checks for live timing and race control (live_timing.py) on hand-made snapshots, and a run of the simulated
race through both. Run with: python test_live.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the lmu_engineer folder, for pitwall

from pitwall.live import live_timing as LT
from pitwall.live import pit_analysis as A
from pitwall.game import sources
from pitwall.game.sources import Car, Session, Snapshot

L = 3000.0


def car(cid, klass="LMGT3", **kw):
    base = dict(id=cid, driver=f"Driver {cid}", vehicle=f"Team {cid} #{cid}", klass=klass, place=cid, laps=0,
                lap_dist=10.0, in_pits=False, pit_state=0, n_stops=0, last_lap=0.0, best_lap=0.0, gap_leader=0.0,
                speed=60.0, is_player=False, number=str(cid), team=f"Team {cid}", sector=1)
    base.update(kw)
    return Car(**base)


def snap(et, cars, flags=(0, 0, 0), phase=5):
    ses = Session("Test", 10, et, 3600.0, 0, L, phase, 0, 0.0, 30.0, 20.0, len(cars), sector_flags=flags,
                  tl_per_penalty=4)
    return Snapshot(ses, cars)


def check_timing():
    b = LT.TimingBoard()
    # car 1 runs a lap: S1 30 s, S2 31 s, S3 29 s = 90 s, then a second lap with a faster S1
    b.update(snap(0.0, [car(1, lap_dist=10.0)]))
    b.update(snap(30.5, [car(1, lap_dist=1100.0, sector=2, cur_s1=30.0)]))
    r = b.rows(snap(30.5, [car(1, lap_dist=1100.0, sector=2, cur_s1=30.0)]))[0]
    assert r.sectors[0] == ("30.000", LT.PURPLE), r.sectors
    b.update(snap(61.5, [car(1, lap_dist=2100.0, sector=3, cur_s1=30.0, cur_s2=61.0)]))
    done = car(1, laps=1, lap_dist=20.0, sector=1, last_lap=90.0, last_s1=30.0, last_s2=61.0, best_lap=90.0)
    b.update(snap(90.3, [done]))
    r = b.rows(snap(90.3, [done]))[0]
    assert [t for t, _s in r.sectors] == ["30.000", "31.000", "29.000"], r.sectors
    assert all(st == LT.PURPLE for _t, st in r.sectors)         # all from the previous lap, all class bests
    assert r.last == "1:30.000" and r.last_state == LT.PURPLE and r.best == "1:30.000"
    # second car in class: slower S1 (normal), then its lap is deleted (count flag drops)
    b.update(snap(90.3, [done, car(2, lap_dist=10.0, place=2)]))
    c2 = car(2, lap_dist=1100.0, sector=2, cur_s1=31.0, place=2)
    b.update(snap(121.0, [done, c2]))
    rows = b.rows(snap(121.0, [done, c2]))
    assert rows[1].sectors[0] == ("31.000", LT.GREEN), rows[1].sectors   # its own best, not the class best
    c2 = car(2, lap_dist=1500.0, sector=2, cur_s1=31.0, place=2, count_lap=1)
    b.update(snap(135.0, [done, c2]))
    c2 = car(2, laps=1, lap_dist=15.0, sector=1, last_lap=88.0, last_s1=31.0, last_s2=60.0, place=2)
    b.update(snap(178.0, [done, c2]))
    rows = b.rows(snap(178.0, [done, c2]))
    assert rows[1].last_state == LT.INVALID and rows[1].best == "-", (rows[1].last_state, rows[1].best)
    assert b.class_best_lap["LMGT3"][0] == 90.0                 # the deleted 1:28 does not count
    print("timing ok")


def check_gaps():
    """Gaps from timing points: the car behind passes the point the leader passed 4 s earlier."""
    b = LT.TimingBoard()
    for k in range(0, 200):
        et = k * 0.2
        lead = car(1, lap_dist=100.0 + 50.0 * et, place=1)
        back = car(2, lap_dist=100.0 + 50.0 * (et - 4.0), place=2) if et >= 4.0 else car(2, lap_dist=0.0, place=2,
                                                                                           speed=0.0)
        s = snap(et, [lead, back])
        b.update(s)
    r = b.rows(s)
    assert abs(float(r[1].gap) - 4.0) < 0.05, r[1].gap
    # more than a lap down
    lapped = car(2, laps=0, lap_dist=100.0, place=2)
    lead = car(1, laps=1, lap_dist=500.0, place=1)
    assert b.gap(lapped, lead, 50.0, L) == "+1 L"
    print("gaps ok")


def check_sector_flag_values():
    # LMU writes 11 for a clear sector and 1 for a yellow; 2, 3 and 0 are not yellows
    assert [sources.sector_yellow(v) for v in (11, 1, 2, 3, 0)] == [0, 1, 0, 0, 0]


def check_off_track():
    rc = LT.RaceControl()
    rc.corners = [(1000.0, "T4")]
    on, off = dict(path_lat=-3.0, track_edge=6.0), dict(path_lat=-7.5, track_edge=6.0)
    rc.update(snap(0.0, [car(1, lap_dist=980.0, **on)]))
    rc.update(snap(0.2, [car(1, lap_dist=990.0, path_lat=-6.5, track_edge=6.0)]))   # wheels on the line
    assert not rc.events
    ev = rc.update(snap(0.4, [car(1, lap_dist=1000.0, **off)]))
    assert [e.kind for e in ev] == ["offtrack"] and "T4" in ev[0].text and "left" in ev[0].text, ev
    assert not rc.update(snap(0.6, [car(1, lap_dist=1010.0, **off)]))                  # once per excursion
    rc.update(snap(0.8, [car(1, lap_dist=1020.0, **on)]))
    ev = rc.update(snap(1.0, [car(1, lap_dist=1030.0, path_lat=8.0, track_edge=6.0)]))
    assert "2nd" in ev[0].text and "right" in ev[0].text
    # the pit lane is far from the centre path, never off track
    assert not rc.update(snap(1.2, [car(1, lap_dist=1040.0, in_pits=True, path_lat=20.0, track_edge=6.0)]))
    print("off track ok")


def check_results_xml():
    """A hand-made results file: parsing, stints split at refuels, run-based rates and the stint fallback."""
    import os
    import tempfile
    from pitwall.live import pit_analysis as analysis
    from pitwall.analysis import results_xml as RX
    laps, fuel, ve = [], 0.90, 0.95
    for n in range(1, 25):
        pit = n == 12
        fuel, ve = fuel - 0.03, ve - 0.04
        laps.append(f'<Lap num="{n}" p="1" et="{n * 100}" s1="30" s2="30" s3="40" topspeed="300" '
                    f'fuel="{fuel:.3f}" fuelUsed="0.030" ve="{ve:.3f}" veUsed="0.040" twfl="{1 - n * 0.01:.3f}" '
                    f'twfr="{1 - n * 0.01:.3f}" twrl="{1 - n * 0.01:.3f}" twrr="{1 - n * 0.01:.3f}" '
                    f'fcompound="0,Medium" rcompound="0,Medium"' + (' pit="1"' if pit else '') + '>100.0</Lap>')
        if pit:
            fuel, ve = 0.90, 0.95
    xml = ("<?xml version=\"1.0\"?><rFactorXML><RaceResults><Setting>Multiplayer</Setting>"
           "<TrackVenue>Test Ring</TrackVenue><TrackCourse>Test Ring</TrackCourse><TrackLength>5000.0</TrackLength>"
           "<FuelMult>1</FuelMult><TireMult>1</TireMult><Race><Minutes>60</Minutes><Stream>"
           '<TrackLimits Driver="A" ID="1" Lap="3" WarningPoints="1.5" CurrentPoints="1.5" Resolution="4" et="5.0">'
           "Warning</TrackLimits>"
           '<Penalty Driver="A" ID="1" Penalty="Drive Thru" Time="0" Laps="3" Reason="Track Limits" et="9.0">x'
           "</Penalty><Incident et=\"7.0\">A(1) reported contact (300.5) with another vehicle B(2)</Incident>"
           "</Stream><Driver><Name>A</Name><VehName>Team #1</VehName><CarType>Car</CarType><CarClass>GT3</CarClass>"
           "<CarNumber>1</CarNumber><TeamName>Team</TeamName><isPlayer>1</isPlayer><Position>1</Position>"
           "<ClassPosition>1</ClassPosition><FinishStatus>Finished Normally</FinishStatus>"
           + "".join(laps) + "</Driver></Race></RaceResults></rFactorXML>")
    folder = tempfile.mkdtemp()
    with open(os.path.join(folder, "2026_01_01_00_00_00-01R1.xml"), "w") as f:
        f.write(xml)
    r = RX.parse(os.path.join(folder, "2026_01_01_00_00_00-01R1.xml"))
    e = r.entries[0]
    assert r.session == "R" and e.klass == "LMGT3" and len(e.laps) == 24
    assert [(s["laps"], s["ended_by_stop"]) for s in e.stints()] == [(12, True), (12, False)], e.stints()
    kinds = [x.kind for x in r.events]
    assert kinds == ["limits", "penalty", "contact"] and r.events[2].other == "B" and r.events[2].value == 300.5
    assert RX.priors_for("Test Ring", 3500.0, folder)["LMGT3"]["stint_seen"] is False   # another layout
    pr = RX.priors_for("Test Ring", 5000.0, folder)["LMGT3"]
    assert abs(pr["fuel"] - 0.03) < 1e-6 and abs(pr["ve"] - 0.04) < 1e-6 and pr["limited_by"] == "VE"
    assert pr["stint_laps"] == 12 and pr["stint_seen"] and abs(pr["wear"][0] - 0.01) < 1e-6
    tr = analysis.StintTracker()
    tr.class_prior = {"LMGT3": pr}
    c = car(1, klass="LMGT3")
    tr.update(snap(0.0, [c]))
    assert tr.typical_stint(c) == (12, "history")
    print("results xml ok")


def check_weather():
    """The simulated race's shower: the log sees rain, the track getting wetter, then drying."""
    m = sources.MockSource(seed=1)
    w = LT.WeatherLog()
    said = set()
    for _ in range(7200 // 10):
        m.advance(10.0)
        w.update(m.snapshot().session)
        said |= {line.split(":")[0].split(" (")[0] for line in w.summary()}
    assert max(w.v["rain"]) > 0.3 and max(w.v["wetness"]) > 0.2, (max(w.v["rain"]), max(w.v["wetness"]))
    assert {"Track getting wetter", "Track drying"} <= said and any(x.startswith("Raining") for x in said), said
    print("weather ok")


def check_ve_scale():
    from pitwall.game import channels
    channels.reset_scales()
    assert abs(channels.ve_percent(0.42) - 42.0) < 1e-9          # a fraction until shown otherwise
    assert channels.ve_percent(55.0) == 55.0
    assert channels.ve_percent(0.8) == 0.8                      # percent from then on, even below 1
    assert abs(channels.percent("soc", 0.8) - 80.0) < 1e-9      # each channel keeps its own scale
    assert sources._byte_frac(1) == 0.01 and sources._byte_frac(50) == 0.5
    channels.reset_scales()


def check_fastest_laps():
    """Practice and qualifying rank by fastest lap with no gaps; a race goes back to race order."""
    cars = [car(1, place=1, laps=3, best_lap=0.0, lap_dist=90.0, last_lap=95.0), car(2, place=2, laps=3, best_lap=91.0),
            car(3, place=3, laps=3, best_lap=89.5), car(4, "LMP2", place=4, laps=3, best_lap=85.0)]
    b = LT.TimingBoard()
    s = snap(300.0, cars)
    b.update(s)
    for session, kind in ((1, "practice"), (5, "qualifying"), (9, "warm-up")):
        s.session.session = session
        assert s.session.kind == kind
        rows = b.rows(s)
        assert [r.car.id for r in rows] == [4, 3, 2, 1] and [r.pos for r in rows] == [1, 1, 2, 3], rows
        assert all(r.gap == "" and r.interval == "" for r in rows)
        assert [r.best for r in rows] == ["1:25.000", "1:29.500", "1:31.000", "-"]
        assert [r.best_state for r in rows] == [LT.PURPLE, LT.PURPLE, LT.NORMAL, LT.NORMAL]
    s.session.session = 10
    rows = b.rows(s)
    assert s.session.kind == "race" and [r.car.id for r in rows] == [1, 2, 3, 4] and rows[1].gap
    print("fastest laps ok")


def check_traffic():
    """The relative table, retired cars and the sector flags with the nearest corner."""
    L = 5000.0
    me = car(1, laps=20, lap_dist=2500.0, speed=60.0)
    gt3 = car(2, "LMGT3", laps=17, lap_dist=2600.0, speed=60.0)          # just ahead, three laps down
    leader = car(3, laps=20, lap_dist=4950.0, speed=60.0)
    lapping = car(4, laps=21, lap_dist=2400.0, speed=60.0)               # just behind, about to lap me
    out = car(5, laps=20, lap_dist=2510.0, finish_status=2)
    gar = car(6, laps=20, lap_dist=2490.0, in_garage=True)
    ahead, behind = A.relative(me, [me, gt3, leader, lapping, out, gar], L, 100.0)
    assert [r[0].id for r in ahead] == [3, 2] and [r[0].id for r in behind] == [4]
    assert abs(ahead[-1][1] - 2.0) < 1e-6 and ahead[-1][2] == -3 and behind[0][2] == 1
    assert abs(A.road_gap(car(7, lap_dist=50.0), 4950.0, L, 100.0) - 2.0) < 1e-6      # across the line
    stopped = car(8, lap_dist=2950.0, sector=2, speed=0.0)
    s = snap(100.0, [me, stopped, car(9, lap_dist=3000.0, sector=2, speed=0.0, finish_status=2)], (0, 1, 0))
    fl = LT.sector_flags(s, [(400.0, "T1"), (2900.0, "T6"), (4000.0, "T8")])
    assert [f.yellow for f in fl] == [False, True, False] and fl[1].corner == "T6" and fl[1].car.id == 8
    s.session.phase = 6
    assert all(f.yellow for f in LT.sector_flags(s, []))
    print("traffic ok")


def check_outline():
    """A noisy learned outline comes out smooth, and Watkins Glen has its eleven official turns."""
    import numpy as np
    from pitwall.live import track as T
    import tempfile
    tm = T.TrackModel(tempfile.mkdtemp())
    tm.load("Watkins Glen International", 5454.87)
    assert [lab for _d, lab in tm.corners if lab != "BS"] == [f"T{i}" for i in range(1, 12)]
    tm.L = 5000.0
    a = np.linspace(0, 2 * np.pi, T.BINS, endpoint=False)
    r = 5000.0 / (2 * np.pi)
    tm.sx, tm.sz, tm.n = r * np.cos(a), r * np.sin(a), np.ones(T.BINS)
    tm.sx[100] += 60.0
    tm.sx[500:503] += 25.0
    x, z, _ok = tm.outline()
    off = np.abs(np.hypot(x, z) - r)
    assert off.max() < 4.0, off.max()
    print("outline ok")


def check_race_control_speed():
    """A long race's events: one more must not hold the window up (it took seconds past 500 rows)."""
    import time
    from pyqtgraph.Qt import QtWidgets
    from pitwall.live.live_ui import RaceControlTab
    qa = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    rc, w = LT.RaceControl(), RaceControlTab()
    w.resize(1400, 900)
    w.show()
    add = lambda: rc.events.append(LT.Event(len(rc.events) * 5.0, "offtrack", f"event {len(rc.events)}"))
    for _ in range(700):
        add()
    w.refresh(rc, None, None, set())
    qa.processEvents()
    t = time.time()
    for _ in range(5):
        add()
        w.refresh(rc, None, None, set())
        qa.processEvents()
    assert time.time() - t < 2.0, time.time() - t
    assert w.table.rowCount() == 500 and w.table.item(0, 2).text() == "event 704"
    w.close()
    print("race control speed ok")


def check_race_control():
    rc = LT.RaceControl()
    b = LT.TimingBoard()
    cars = [car(1), car(2, tl_steps=0)]
    rc.update(snap(0.0, cars), b)
    # a yellow in sector 2 with car 1 stopped in it, then penalties, a deleted lap and a track limits strike
    stopped = car(1, speed=0.0, lap_dist=1500.0, sector=2)
    rc.update(snap(1.0, [stopped, car(2, tl_steps=0)], flags=(0, 1, 0)), b)
    rc.update(snap(4.5, [stopped, car(2, tl_steps=0)], flags=(0, 1, 0)), b)
    rc.update(snap(5.0, [stopped, car(2, n_penalties=1, count_lap=1, tl_steps=1)], flags=(0, 1, 0)), b)
    rc.update(snap(6.0, [stopped, car(2, n_penalties=1, count_lap=1, tl_steps=1)], flags=(0, 1, 0)), b)
    rc.update(snap(9.0, [car(1, speed=40.0), car(2, n_penalties=0, tl_steps=1)], phase=8), b)
    kinds = [e.kind for e in rc.events]
    assert kinds == ["yellow", "stopped", "penalty", "invalid", "limits", "phase", "clear", "served"], kinds
    assert "sector 2" in rc.events[1].text and "penalty every 4" in rc.events[4].text
    assert rc.events[5].text == "Chequered flag"
    print("race control ok")


def check_mock():
    """The simulated race through both for an hour: every kind of event it makes shows up."""
    m = sources.MockSource()
    b, rc = LT.TimingBoard(), LT.RaceControl()
    for _ in range(3600):
        m.advance(1.0)
        s = m.snapshot()
        b.update(s)
        rc.update(s, b)
    kinds = {e.kind for e in rc.events}
    assert {"yellow", "clear", "stopped", "penalty", "invalid", "offtrack"} <= kinds, kinds
    rows = b.rows(s, "LMGT3")
    assert len(rows) == 11 and rows[0].pos == 1 and rows[0].gap == "" and all(r.gap for r in rows[1:])
    assert all(r.best != "-" for r in rows)
    print("simulated race ok")


def check_orientation():
    """The track model finds which way world z points from mPathLateral, and the mirror image of it."""
    import tempfile
    from pitwall.live import track
    for flip in (1, -1):
        m = sources.MockSource(seed=3)
        tm = track.TrackModel(tempfile.mkdtemp())
        tm.load(m.track_name, m.L)
        for _ in range(900):
            m.advance(1.0)
            s = m.snapshot()
            if flip < 0:
                for c in s.cars:
                    c.pos = (c.pos[0], -c.pos[1])
            tm.update(s)
        assert tm.z_sign_found() == flip, (flip, tm.hand, tm.hand_n)
    print("orientation ok")


if __name__ == "__main__":
    check_timing()
    check_gaps()
    check_fastest_laps()
    check_traffic()
    check_outline()
    check_sector_flag_values()
    check_ve_scale()
    check_off_track()
    check_results_xml()
    check_weather()
    check_race_control()
    check_race_control_speed()
    check_orientation()
    check_mock()
    print("all live checks passed")
