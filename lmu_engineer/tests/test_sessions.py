"""Practice, qualifying and race kept apart by the planner, and pit lane loss from visits to the pits."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the lmu_engineer folder, for pitwall

import tempfile
import time
from types import SimpleNamespace as NS

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pyqtgraph.Qt import QtWidgets

from pitwall.game.sources import Own, Session
from pitwall.live import pit_analysis as A
from pitwall.plan import planner as P
from pitwall.plan.planner_ui import PlannerHub

L, LAP = 5440.0, 100.0
PRACTICE, QUALI, RACE = 1, 5, 10


class Rig:
    """The planner hub fed the way app.step feeds it, one car at 5 Hz."""

    def __init__(self):
        self.hub = PlannerHub(tempfile.mkdtemp(prefix="vpw_ses_"), headless=True)
        self.hub.timer.stop()
        p = self.hub.plan
        p.track = p.layout = "Watkins Glen"
        p.car, p.klass = "BMW M Hybrid V8", "Hypercar"
        p.stints = [P.Stint(), P.Stint(), P.Stint()]
        self.tr, self.line = A.StintTracker(), A.LineLogger()
        self.lap_rec = NS(per_lap=lambda k: (3.0, True), ref_lap_time=lambda: LAP)
        self.end_et, self.driver, self.in_garage = 0.0, "Jude", False
        self.et, self.wall, self.ses, self.n_stops, self.n_pen = 0.0, 0.0, None, 0, 0
        self.fin = 0

    def start(self, session):
        self.session, self.et, self.laps_done, self.last, self.n_stops = session, 0.0, 0, 0.0, 0
        return self

    def tick(self, dist, lane=False, speed=50.0, phase=5):
        ses = Session("Watkins Glen", self.session, self.et, self.end_et, 0, L, phase, 0, 0, 0, 0, 1)
        me = NS(id=1, vehicle="Team WRT 2026 #20:LM", klass="Hyper", laps=self.laps_done, lap_dist=dist, in_lane=lane,
                speed=speed, last_lap=self.last, n_stops=self.n_stops, driver=self.driver, n_penalties=self.n_pen, finish_status=self.fin, fuel_frac=None, in_garage=self.in_garage)
        snap = NS(session=ses, cars=[me])
        if self.ses != self.session:
            self.ses = self.session
            self.tr.new_session()
            self.line.reset()
        if ses.before_green:
            self.tr.new_session()
            self.line.reset()
        self.tr.update(snap)
        self.wall += 0.2
        for ev in self.line.update(self.wall, me, None):
            self.hub.on_lap_event(ev)
        self.hub.on_snapshot(snap, me, None, self.lap_rec, self.tr, LAP, self.line)
        self.et += 0.2

    def run_laps(self, n):
        for _ in range(n):
            for i in range(500):
                self.tick(i / 500 * L)
            self.laps_done += 1
            self.last = LAP + 0.001 * self.laps_done
        for i in range(20):
            self.tick(i * 10)
        return self

    def garage(self, seconds=20, phase=5):
        for _ in range(int(seconds * 5)):
            self.tick(100, lane=True, speed=0.0, phase=phase)
        return self

    def pit(self, stopped, lane_time=38.0):
        """Through the pit lane after the line, standing still for a while in the middle of it."""
        for i in range(int((lane_time + stopped) * 5)):
            t = i * 0.2
            still = lane_time / 2 <= t < lane_time / 2 + stopped
            self.tick(200 + 10 * min(t, max(lane_time / 2, t - stopped)), lane=True, speed=0.0 if still else 16.0)
        self.n_stops += 1
        self.tick(600)
        return self


def test_pit_loss():
    for stopped in (0.0, 5.0, 30.0):
        r = Rig().start(PRACTICE).run_laps(3).pit(stopped)
        got = r.hub.plan.get("pit_loss_s")
        assert 29.0 < got < 32.0, (stopped, got)
        assert r.hub.plan.sources["pit_loss_s"] == P.SRC_MEASURED and not r.hub.plan.laps


def test_expectations():
    r = Rig().start(QUALI).run_laps(3)
    assert r.hub.session_kind == "qualifying" and not r.hub.plan.laps
    assert not r.hub.plan.get("start_lap_s") and not r.hub.plan.get("fuel_per_lap")
    r.start(PRACTICE).run_laps(1)
    assert r.hub.plan.get("start_lap_s") == LAP and r.hub.plan.get("fuel_per_lap") == 3.0


def race_after(before, garage_phase):
    r = Rig().start(before).run_laps(4).garage()
    r.start(RACE)
    if garage_phase is not None:
        r.garage(phase=garage_phase)
        for i in range(50):
            r.tick(L - 300 + i, speed=0.0, phase=max(garage_phase, 2))
    return r.run_laps(3)


def test_race_start():
    for before in (PRACTICE, QUALI):
        for phase in (None, 0, 1, 5):            # straight onto the grid; garage before the race; already green
            h = race_after(before, phase).hub
            what = (before, phase, h.cur_stint, [(x.lap, x.stint, x.kind) for x in h.plan.laps])
            assert h.cur_stint == 0 and not h.plan.stops and not h.plan.stints[0].locked, what
            assert [(x.lap, x.stint) for x in h.plan.laps] == [(1, 1), (2, 1), (3, 1)], what
            if phase != 5:
                assert all(x.kind == "" for x in h.plan.laps), what


def test_race_stop_still_counts():
    r = race_after(QUALI, 0).pit(10.0)
    h = r.hub
    assert h.cur_stint == 1 and len(h.plan.stops) == 1 and h.plan.stints[0].locked
    assert 9.0 < h.plan.stops[0]["stationary"] < 11.0


def through(r):
    """A drive-through with the line part way along the lane, as at Watkins Glen; the game counts no stop."""
    for i in range(485):
        r.tick(i / 500 * L)
    for i in range(140):
        d = 485 / 500 * L + i * 0.2 * 16
        if d >= L and not r.crossed:
            r.crossed, r.laps_done = True, r.laps_done + 1
            r.last = LAP + 10
        r.tick(d % L, lane=True, speed=16.0)
    for i in range(30, 500):
        r.tick(i / 500 * L)
    r.laps_done += 1
    r.last = LAP + 11
    for i in range(20):
        r.tick(i * 10)


def test_drive_through():
    r = Rig().start(RACE).run_laps(2)
    r.hub.plan.stints[0].laps, r.crossed = 10, False
    through(r)
    r.run_laps(2)
    h, p = r.hub, r.hub.plan
    got = [(x.lap, x.stint, x.kind) for x in p.laps]
    assert got == [(n, 1, "") for n in range(1, 7)], got
    assert h.cur_stint == 0 and not p.stops and not p.stints[0].locked and p.stints[0].ended_et is None
    assert p.box_lap(0) == 11 and h.live.stint == 0 and h.live.racing_done == 6
    r.pit(20.0)                                  # a real stop after it still counts, and box laps follow it
    r.run_laps(1)
    assert h.cur_stint == 1 and len(p.stops) == 1 and p.stints[0].locked
    p.stints[1].laps = 10
    assert (p.laps[-1].lap, p.laps[-1].kind) == (7, "IN") and p.box_lap(1) == 7 + 1 + 10 + 1, (p.box_lap(1), p.laps[-1])


def test_stop_and_go():
    r = Rig().start(RACE).run_laps(2)
    r.pit(10.0)                                  # no energy known, no penalty counted: a stop, as before
    assert r.hub.cur_stint == 1 and not r.hub.plan.penalties
    r.run_laps(1)
    r.n_pen = 1
    r.tick(150)
    assert r.hub.live.owed_s > 0
    r.n_pen, pit = 1, r.pit
    r.tick(160, lane=True, speed=16.0)           # goes in owing one, comes out owing none
    r.n_pen = 0
    pit(10.0)
    h, p = r.hub, r.hub.plan
    r.run_laps(2)
    assert h.cur_stint == 1 and len(p.stops) == 1 and [x["kind"] for x in p.penalties] == ["SG"], p.penalties
    assert p.pen_ticks() == 1 and p.penalties[0]["lost"] > 5 and h.live.owed_s == 0
    assert {x.stint for x in p.laps if x.lap > 3} == {2}, [(x.lap, x.stint, x.kind) for x in p.laps]
    assert p.laps[-1].kind == "" and P.Plan.from_json(p.to_json()).penalties == p.penalties
    r.pit(30.0)                                  # the next real stop starts stint 3, not 4
    assert h.cur_stint == 2 and len(p.stops) == 2
    k = lambda **kw: P.penalty_kind(dict(dict(stationary=9.8, ve_in=65.5, ve_out=65.5), **kw))
    assert k() == "SG" and k(stationary=0.2) == "DT" and k(ve_out=70.0) == "" and k(stationary=40.0) == ""
    assert k(stationary=30.0, pen_in=1, pen_out=0) == "SG" and k(ve_in=None) == ""
    # put right by hand afterwards: the last stint joins the one before
    r.run_laps(2)
    n = len(p.stints)
    assert h.stop_was_penalty(2) and len(p.stints) == n - 1 and h.cur_stint == 1
    assert max(x.stint for x in p.laps) == 2 and len(p.penalties) == 2 and not p.stints[1].locked
    assert not h.stop_was_penalty(0)


def test_fuel_estimate():
    h = Rig().hub
    h.plan.stints[0].fuel_ratio = 0.82
    own = lambda: Own(et=0, lap_number=1, lap_start_et=0, speed=0, ch={}, fuel_cap=110.0, ve=50.0)
    o = own()
    h.estimate_fuel(o)
    assert abs(o.fuel - 41.0) < 1e-6 and o.fuel_est and o.ch["fuel"] == o.fuel
    o = own()
    o.fuel = 60.0                                # sent by the game: left alone
    h.estimate_fuel(o)
    assert o.fuel == 60.0 and not o.fuel_est


def test_finished_stints():
    """A finished stint is filled in: its laps (invalid ones too), burn and pace."""
    p = P.Plan()
    p.set_user("tank_l", 110.0)
    p.stints = [P.Stint(laps=5.0, ve=100.0, fuel_ratio=0.82, fuel_start=55.0), P.Stint(laps=5.0, ve=100.0, fuel_ratio=0.82)]
    for n in range(1, 7):                        # 55 L of 110 all race is not a reading; lap 3 was invalid
        p.add_lap(P.Lap(n, 1, None if n == 3 else 96.0, 55.0, 100.0 - 3 * n, "IN" if n == 6 else ""))
    for n in range(7, 11):
        p.add_lap(P.Lap(n, 2, 95.0, 55.0, 100.0 - 3 * (n - 6), "OUT" if n == 7 else ""))
    rows, _s, _t, calcs = p.compute()
    assert abs(rows[0].burn_ve - 3.0) < 1e-6 and rows[0].burn_fuel is None and rows[0].limit == "VE", rows[0]
    assert abs(rows[0].fuel_l - 82.0) < 1e-6 and [c.stint_lap for c in calcs[:5]] == [1, 2, 3, 4, 5]
    assert abs(rows[1].pace_delta - 1.0) < 1e-6
    assert abs(rows[0].target_ve - 100.0 / 6) < 1e-6
    # the game gives an invalid lap no time: it is worked out, and logged under the plan's own stint
    ln, t = A.LineLogger(), []
    me = lambda n, start, last: NS(id=1, laps=n, lap_start_et=start, last_lap=last, in_lane=False, n_stops=0,
                                   driver="Jude", in_garage=False)
    ln.update(0.0, me(1, 100.0, 96.0), None)
    ln.update(1.0, me(2, 197.5, -1.0), None)
    t = ln.update(4.0, me(2, 197.5, -1.0), None)
    assert len(t) == 1 and abs(t[0].time - 97.5) < 1e-6 and t[0].invalid
    ln.update(5.0, me(3, 293.0, 95.5), None)
    t = ln.update(5.2, me(3, 293.0, 95.5), None)
    assert not t or not t[0].invalid


def test_custom_teams():
    from pitwall.analysis import results_xml as RX
    from pitwall.game.sources import MockSource
    c = MockSource().poll().cars[0]
    c.vehicle, c.number, c.driver = "BMWMH Custom Team 2026 #397", "397", "martin hollywood"
    assert c.label == "HOL" == c.short
    c.vehicle, c.number = "Team WRT 2026 #20:LM", "20"
    assert c.label == "#20" and c.short == "20"
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "a.xml"), "w") as f:
        f.write("<x><Driver><Name>A B</Name><VehName>BMWMH Custom Team 2026 #397</VehName><TeamName>Fish &amp; Co</TeamName>"
                "</Driver><Driver><Name>C</Name><VehName>Real #4:LM</VehName><TeamName>Real #4</TeamName></Driver></x>")
    assert RX.custom_teams(d) == {"A B": "Fish & Co"} and RX.custom_teams(d, now=9e9) == {}


def test_chosen_car():
    """A car picked by hand is followed when LMU gives it another id, and through a driver change."""
    from types import SimpleNamespace as N
    from pitwall.app import MainWindow as M
    car = lambda i, d, v="BMW", p=False: N(id=i, driver=d, vehicle=v, is_player=p)
    w = N(car_choice=None, _choice=None, _choice_lost=False, _moved=False)
    w._chosen = lambda s: M._chosen(w, s)
    go = lambda *cars: M._resolve_car(w, N(cars=list(cars), player_tel_id=1, telem=lambda i: None))
    M._choose_car(w, 17)
    assert go(car(17, "Ann"), car(3, "Bob"))[0].driver == "Ann" and not w._moved
    assert go(car(17, "Bob"), car(3, "Ann"))[0].id == 3 and w._moved          # renumbered
    assert go(car(3, "Cat"), car(17, "Bob"))[0].driver == "Cat"                # driver change
    assert go(car(3, "Bob", "Ford"), car(1, "Dee"))[0] is None and w._choice_lost   # gone: nobody else's data
    assert go(car(3, "Bob", "Ford"), car(1, "Dee", p=True))[0].driver == "Dee"
    assert go(car(9, "Cat"))[0].id == 9 and not w._choice_lost                 # and back again


def test_record_tick():
    """Only ticked drivers are recorded, through a look at another car and a driver change."""
    from types import SimpleNamespace as N
    from pitwall.app import MainWindow as M
    car = lambda i, d, p=False: N(id=i, driver=d, vehicle=f"V{i}", is_player=p)
    rec = N(key=None, done=0)
    rec.is_recording = lambda c, s=None: c.id == rec.key
    rec.finish = lambda: (setattr(rec, "key", None), setattr(rec, "done", rec.done + 1))
    w = N(s={}, tel_rec=rec, me=None)
    w._record_this = lambda c: M._record_this(w, c)

    def look(me, *cars):
        w.me = me
        t = M._record_target(w, N(cars=list(cars), session=None, telem=lambda i: f"t{i}"), me, "own")
        rec.key = t[0].id if t[0] is not None else None
        return t
    a, b = car(1, "Ann"), car(2, "Bob")
    assert look(a, a, b) == (None, None)                 # nobody ticked
    M._record_ticked(w, True)
    assert look(a, a, b) == (a, "own") and w.s["record_drivers"] == ["Ann"]
    assert look(b, a, b) == (a, "t1")                    # looking at Bob: still Ann, never Bob
    M._record_ticked(w, True)
    assert look(b, a, b) == (b, "own")                   # both ticked: the one on show
    M._record_ticked(w, False)
    assert rec.done == 1 and look(b, a, b) == (None, None) and w.s["record_drivers"] == ["Ann"]
    look(a, a, b)
    cy = car(1, "Cy")
    assert look(cy, cy, b) == (cy, "own")                # driver change
    M._record_ticked(w, False)
    assert rec.done == 2 and look(cy, cy, b) == (None, None)
    me = car(1, "Ann", True)
    assert look(me, me, b) == (None, None)               # driving it yourself: LMU records that


def test_watchdog():
    import tempfile
    from pitwall.watchdog import Watchdog
    path = os.path.join(tempfile.mkdtemp(), "freezes.log")
    d = Watchdog(path, after=0.3)
    for _ in range(10):
        d.beat()
        time.sleep(0.05)
    assert not os.path.exists(path)
    time.sleep(0.8)
    d.beat()
    time.sleep(0.4)
    d.stop()
    t = open(path, encoding="utf-8").read()
    assert "not responding" in t and "test_watchdog" in t and "responding again" in t, t


def test_race_end():
    r = Rig().start(RACE).run_laps(3)
    h, p, out = r.hub, r.hub.plan, []
    h.export = lambda why="": out.append((why, len(p.laps)))
    for i in range(400):                         # the leader has finished, my last lap is still being driven
        r.tick(200 + i * 10, phase=8)
    assert not out and not p.stints[0].locked
    r.laps_done, r.last, r.fin = r.laps_done + 1, LAP + 1, 1
    for i in range(20):
        r.tick(i * 10, phase=8)
    r.garage(5, phase=8)                         # back to the pits: not a stop
    assert out == [("race end", 4)], out
    assert p.stints[0].locked and p.stints[0].laps_done == 4 and not p.stops and h.cur_stint == 0


def test_driver_name():
    r = Rig().start(RACE)
    r.driver, r.hub.plan.stints[1].driver = "martin hollywood", "Martin"
    r.run_laps(2).pit(20.0)
    assert r.hub.plan.stints[1].driver == "Martin"
    assert P.same_driver("Martin", "martin hollywood") and not P.same_driver("Martin", "Jude Chadwick")
    assert not P.same_driver("", "Jude")


def test_race_clock():
    assert P.race_clock(195, 8835, 8640) == 0 and P.race_clock(8835, 8835, 8640) == 8640
    assert P.race_clock(500, 8640, 8640) == 500          # no wait before the green
    assert P.race_clock(500, 8640, 3600) == 500          # a typed length nothing like the session: as before
    assert P.race_clock(500, -2147483648, 8640, 195.0) == 305
    r = Rig().start(RACE)
    r.hub.plan.set_user("duration_s", 3600.0)
    r.end_et = -2147483648
    r.garage(195, phase=3)
    r.end_et = 3600 + 195
    r.run_laps(2)
    assert r.hub.plan.get("duration_s") == 3600.0 and abs(r.hub.live.now - 204) < 2, r.hub.live
    r.hub.plan.reset_source("duration_s")
    r.tick(300)
    assert abs(r.hub.plan.get("duration_s") - 3600) <= 1, r.hub.plan.get("duration_s")


def test_garage_lap():
    r = Rig().start(RACE).run_laps(2)
    n = len(r.hub.plan.laps)
    r.in_garage, r.laps_done = True, r.laps_done + 1
    r.garage(5)
    r.in_garage = False
    assert len(r.hub.plan.laps) == n


def test_suggestion_rebalances():
    """The race as it stood live: a fourth stint used to be refused and the race called uncoverable."""
    p = P.Plan()
    for k, v in dict(duration_s=8640.0, start_lap_s=94.0, fuel_per_lap=2.95, ve_per_lap=3.16, pit_loss_s=23.0,
                     tyre_s=12.0, refuel_lps=2.5, tank_l=110.0).items():
        p.set_user(k, v)
    p.stints = [P.Stint(laps=30.0, fuel_ratio=0.9, ve=100.0) for _ in range(3)]
    s = p.suggest()
    assert s.covered and all(x is None or x >= 1 for x in s.laps), (s.laps, s.note)
    assert sum(s.laps) + 2 * (s.n_stints - 1) >= 89, s.laps


def fake_telem(fuel=55.0, wear=1.0):
    from pitwall.game import lmu_structs as ls
    t = ls.TelemInfo()
    t.mFuel, t.mFuelCapacity, t.mVirtualEnergy = fuel, 110.0, 0.8
    t.mFrontTireCompoundName = b"Hard"
    for w in t.mWheel:
        w.mWear = wear
    return t


def test_placeholders():
    from pitwall.game import sources as S
    o = S.own_from_telem(fake_telem(), False)            # another driver's car
    assert o.fuel is None and o.fuel_cap == 110.0 and not o.tyre_wear and not o.compound_f and abs(o.ve - 80) < 1e-3
    assert "fuel" not in o.ch and "ve" in o.ch
    assert "bias" in o.ch and not {"tc", "soc", "water", "oil", "clutch", "ride_FL", "susp_FL"} & set(o.ch)
    for o in (S.own_from_telem(fake_telem()), S.own_from_telem(fake_telem(50.0), False),
              S.own_from_telem(fake_telem(55.0, 0.98), False)):
        assert o.fuel and o.tyre_wear and o.compound_f == "Hard"


def test_pit_states():
    from pitwall.game.sources import MockSource
    c = MockSource().poll().cars[0]
    for in_pits, state, lane in ((False, 5, False), (True, 5, True), (False, 2, True), (False, 1, False), (True, 0, True)):
        c.in_pits, c.pit_state = in_pits, state
        assert c.in_lane is lane


def test_trace_after_garage():
    rec = A.LapRecorder()
    rec.reset(L)
    own = lambda et, v, n: NS(et=et, lap_number=n, lap_start_et=0.0, speed=v, fuel=None, ve=90.0, ch={"speed": v})
    me = lambda d, lane: NS(id=1, lap_dist=d, driver="Jude", n_stops=0, in_lane=lane)
    for i in range(1500):                                # five minutes stood in the garage
        rec.update(i * 0.2, me(0.0, True), own(i * 0.2, 0.0, 1))
    for i in range(50):                                  # drives away before the line, distance still held at 0
        rec.update(300 + i * 0.2, me(0.0, False), own(300 + i * 0.2, 20.0, 1))
    assert rec.cd[-1] < 50, rec.cd[-1]


if __name__ == "__main__":
    qa = QtWidgets.QApplication([])
    test_pit_loss()
    test_expectations()
    test_race_start()
    test_race_stop_still_counts()
    test_drive_through()
    test_stop_and_go()
    test_fuel_estimate()
    test_finished_stints()
    test_custom_teams()
    test_chosen_car()
    test_record_tick()
    test_watchdog()
    test_race_end()
    test_driver_name()
    test_race_clock()
    test_garage_lap()
    test_suggestion_rebalances()
    test_placeholders()
    test_pit_states()
    test_trace_after_garage()
    print("all session tests ok")
