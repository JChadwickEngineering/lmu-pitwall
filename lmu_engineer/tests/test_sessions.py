"""Practice, qualifying and race kept apart by the planner, and pit lane loss from visits to the pits."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the lmu_engineer folder, for pitwall

import tempfile
from types import SimpleNamespace as NS

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pyqtgraph.Qt import QtWidgets

from pitwall.game.sources import Session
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
        self.et, self.wall, self.ses, self.n_stops = 0.0, 0.0, None, 0

    def start(self, session):
        self.session, self.et, self.laps_done, self.last, self.n_stops = session, 0.0, 0, 0.0, 0
        return self

    def tick(self, dist, lane=False, speed=50.0, phase=5):
        ses = Session("Watkins Glen", self.session, self.et, 0.0, 0, L, phase, 0, 0, 0, 0, 1)
        me = NS(id=1, vehicle="Team WRT 2026 #20:LM", klass="Hyper", laps=self.laps_done, lap_dist=dist, in_lane=lane,
                speed=speed, last_lap=self.last, n_stops=self.n_stops, driver="Jude", fuel_frac=None)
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


if __name__ == "__main__":
    qa = QtWidgets.QApplication([])
    test_pit_loss()
    test_expectations()
    test_race_start()
    test_race_stop_still_counts()
    print("all session tests ok")
