"""Stint tracking, pit loss observation, rejoin prediction, lap recording and lap events."""
import json
import os
import time
from collections import deque
from dataclasses import dataclass, field
from statistics import median
from typing import Dict, List, Optional

import numpy as np

from pitwall.game.sources import Car, Own, Snapshot


def _clean_median(times):
    """Median of recent lap times with in/out laps and slow outliers removed."""
    t = [x for x in times if x and x > 20]
    if not t:
        return None
    lo = min(t)
    ok = [x for x in t if x < lo * 1.12]
    return median(ok) if ok else None


# ----------------------------------------------------------------------------- stints

@dataclass
class CarHist:
    in_lane: bool = False
    stint_start: int = 0
    stint_known: bool = True
    stint_lengths: List[int] = field(default_factory=list)   # stints after the first
    first_len: Optional[int] = None                          # opening stint (different fuel load)
    lap_times: deque = field(default_factory=lambda: deque(maxlen=8))
    last_seen_lap: float = 0.0
    entry_et: float = 0.0
    entry_dist: float = 0.0
    stops_seen: int = 0
    last_laps: int = -1
    frac_at_line: Optional[float] = None
    burns: deque = field(default_factory=lambda: deque(maxlen=6))   # fuel fraction used per lap
    lane_this_lap: bool = False
    stationary: float = 0.0         # time stood still in the pit lane during the current stop
    last_et: float = 0.0
    klass: str = ""
    entry_laps: int = 0             # laps done when it came into the pit lane
    garaged: bool = False           # was put in its garage during this visit to the pit lane
    pen_in: int = 0                # penalties owed on entering the pit lane

    def ref_lap(self):
        return _clean_median(list(self.lap_times))

    def burn(self):
        b = [x for x in self.burns if 0.002 < x < 0.4]
        return median(b) if len(b) >= 2 else None


class StintTracker:
    """Builds per-car stint history, fuel burn, and observes pit time loss from the field."""

    RESERVE = 0.015            # fuel fraction a car is assumed to stop with

    def __init__(self):
        self.hist: Dict[int, CarHist] = {}
        self.losses: Dict[str, List[float]] = {}
        self.lane_losses: Dict[str, List[float]] = {}   # stop loss less time stood in the box
        self.default_stint: Dict[str, int] = {}   # laps, from the planner, per class or "*"
        self.prior_loss: Dict[str, float] = {}    # cached per-track loss from earlier sessions
        self.class_prior: Dict[str, dict] = {}    # per class, from LMU's results files (results_xml.per_lap)
        self.use_fuel = True

    def new_session(self):
        """A new session at the same track: the cars start again, but the pit lane is the same length."""
        self.hist.clear()

    def reset(self):
        self.hist.clear()
        self.losses.clear()
        self.lane_losses.clear()

    def update(self, snap: Snapshot):
        L = snap.session.track_len
        et = snap.session.et
        for c in snap.cars:
            lane = c.in_lane
            h = self.hist.get(c.id)
            if h is None:
                h = CarHist(in_lane=lane, last_laps=c.laps, klass=c.klass)
                if c.n_stops == 0:
                    h.stint_start, h.stint_known = 0, True
                else:
                    h.stint_start, h.stint_known = c.laps, False
                self.hist[c.id] = h
            if c.last_lap > 20 and c.last_lap != h.last_seen_lap:
                h.last_seen_lap = c.last_lap
                h.lap_times.append(c.last_lap)
            if lane:
                h.lane_this_lap = True
            if c.laps != h.last_laps:                         # crossed the line
                if c.fuel_frac is not None:
                    if h.frac_at_line is not None and not h.lane_this_lap and c.laps == h.last_laps + 1:
                        h.burns.append(h.frac_at_line - c.fuel_frac)
                    h.frac_at_line = c.fuel_frac
                h.lane_this_lap = lane
                h.last_laps = c.laps
            if lane and h.in_lane and c.speed < 0.5 and h.last_et > 0:
                h.stationary += max(0.0, et - h.last_et)
            h.last_et = et
            if lane and not h.in_lane:
                h.entry_et, h.entry_dist, h.entry_laps = et, c.lap_dist, c.laps
                h.stationary, h.garaged, h.pen_in = 0.0, False, getattr(c, "n_penalties", 0)
            if c.in_garage:
                h.entry_et, h.garaged = 0.0, True   # put back in the garage, not driven: no lane time to measure
            if h.in_lane and not lane:
                # a drive-through or a stop-and-go is a penalty: the stint carries on
                served = getattr(c, "n_penalties", 0) < h.pen_in and h.stationary < 45.0
                stopped = h.garaged or (h.stationary >= 1.0 and not served)
                ref = h.ref_lap()
                if ref and h.entry_et > 0:
                    frac = ((c.lap_dist - h.entry_dist) % L) / L
                    loss = (et - h.entry_et) - frac * ref
                    if 5.0 < loss < 180.0:
                        if stopped:
                            self.losses.setdefault(c.klass, []).append(loss)
                        if loss - h.stationary > 3.0:      # a drive-through is all lane loss
                            self.lane_losses.setdefault(c.klass, []).append(loss - h.stationary)
                if stopped:
                    h.stops_seen += 1
                    if h.stint_known and not h.garaged:
                        n_laps = max(1, h.entry_laps - h.stint_start)
                        if h.stint_start == 0 and h.first_len is None:
                            h.first_len = n_laps
                        else:
                            h.stint_lengths.append(n_laps)
                    h.stint_start, h.stint_known = c.laps, True
                h.frac_at_line = None          # may have refuelled: start burn tracking afresh
            h.in_lane = lane

    def observed_loss(self, klass):
        """(loss seconds, number of stops seen this session). Falls back to the cached prior with n=0."""
        v = self.losses.get(klass, [])
        if v:
            return median(v), len(v)
        p = self.prior_loss.get(klass)
        return (p, 0) if p else (None, 0)

    def lane_loss(self, klass):
        """Pit lane loss without the service: median over the field's stops and drive-throughs seen at
        this track."""
        v = self.lane_losses.get(klass) or [x for vs in self.lane_losses.values() for x in vs]
        return median(v) if v else None

    def typical_stint(self, car: Car):
        """Expected length of the car's current stint in laps, and where the number came from.

        The opening stint is kept apart because the start fuel load usually makes it
        different from the stints that follow. Unknown is returned as (None, "").
        """
        h = self.hist.get(car.id)
        dflt = self.default_stint.get(car.klass) or self.default_stint.get("*")
        if h is not None and h.stops_seen == 0 and car.n_stops == 0:        # opening stint
            firsts = self._full([hh.first_len for hh in self.hist.values()
                                 if hh.first_len and hh.klass == car.klass])
            if firsts:
                return median(firsts), "field first"
            return self._history(car.klass, dflt)
        # every full stint of the class, so that a stop for damage, a penalty or a splash is left out
        pool = self._full([x for hh in self.hist.values() if hh.klass == car.klass
                           for x in hh.stint_lengths + ([hh.first_len] if hh.first_len else [])])
        own = [x for x in (h.stint_lengths[-3:] if h is not None else []) if pool and x >= 0.6 * max(pool)]
        if own:
            return median(own), "car"
        if pool:
            return median(pool), "field"
        return self._history(car.klass, dflt)

    @staticmethod
    def _full(lengths):
        """Stints run to the end of the tank: those at least 60% as long as the longest."""
        return [x for x in lengths if x >= 0.6 * max(lengths)]

    def _history(self, klass, dflt):
        """Before anything is seen this session: a stint typed in (the setting or the planner) wins, else the
        class's stints from earlier races (the laps run at this circuit, else what its fuel and VE use allows)."""
        if dflt:
            return dflt, "default"
        pr = self.class_prior.get(klass) or {}
        if pr.get("stint_laps"):
            return pr["stint_laps"], "history"
        return None, ""

    def fuel_laps_left(self, car: Car):
        """Laps of fuel left from the game's fuel fraction and the car's observed burn."""
        h = self.hist.get(car.id)
        if not self.use_fuel or h is None or car.fuel_frac is None:
            return None
        b = h.burn()
        if b is None:
            return None
        return max(0.0, (car.fuel_frac - self.RESERVE) / b)

    def window(self, car: Car, L: float):
        """(estimated stop lap, laps until stop, source) for a car, or None.

        Fuel range is preferred when the car's burn has been observed over two or more laps;
        otherwise stint length patterns are used (completed laps between pit exit and entry).
        """
        L = L or 1.0
        pit_frac = car.pit_lap_dist / L if car.pit_lap_dist > 0 else 0.95
        now = car.laps + car.lap_dist / L
        fl = self.fuel_laps_left(car)
        if fl is not None:
            # it stops at the pit entry of the last lap it can complete
            target = car.laps + int(fl + car.lap_dist / L) - 1 + pit_frac
            if target < now:
                target = now
            return target, target - now, "fuel"
        h = self.hist.get(car.id)
        if h is None or not h.stint_known:
            return None
        typ, src = self.typical_stint(car)
        if typ is None:
            return None
        target = h.stint_start + typ + pit_frac
        if target < now - 1.5:
            return None                        # it has run well past the estimate, so the estimate is wrong
        return target, target - now, src

    def pit_loss_so_far(self, car: Car, et: float, L: float, lap_s: float) -> float:
        """Time a car already in the pit lane has lost compared with racing past it."""
        h = self.hist.get(car.id)
        if h is None or h.entry_et <= 0:
            return 0.0
        frac = ((car.lap_dist - h.entry_dist) % L) / L
        return max(0.0, (et - h.entry_et) - frac * lap_s)

    def stint_laps(self, car: Car):
        h = self.hist.get(car.id)
        if h is None or not h.stint_known:
            return None
        return car.laps - h.stint_start


# ----------------------------------------------------------------------------- pit window

@dataclass
class Rejoin:
    p_seconds: float
    t_ref: float
    place_class_now: int
    place_class_after: int
    place_overall_after: int
    ghost_dist: float
    rows: list            # (Car, gap_after_s (+ahead), gap_now_s (+ahead), flags)
    ahead: list
    behind: list
    lost: int             # positions lost in class
    class_name: str
    all_rows: list = field(default_factory=list)


def predict_rejoin(me: Car, cars: List[Car], L: float, t_ref: float, p: float,
                   tracker: Optional[StintTracker] = None, assume_due: bool = False,
                   et: float = 0.0, window: float = 12.0, p_full: Optional[float] = None) -> Rejoin:
    """Where do I rejoin, in class order and on track, if I stop at my next pit entry.

    p is the total time lost to a stop in seconds. Progress is laps completed plus
    fraction of lap; time gaps use the reference lap time t_ref, which is good over a
    minute or so and degrades with pace differences. With assume_due, rivals whose
    estimated stop falls before I rejoin lose the share of p they will have spent by then.
    When I am already in the pit lane, p is only what is left of my stop and p_full is the
    whole stop, which is what rivals' stops cost them.
    """
    pf = p if p_full is None else p_full
    def prog(c):
        return c.laps + min(max(c.lap_dist, 0.0), L) / L

    lap_s = t_ref
    mine_now = prog(me)
    mine_after = mine_now - p / lap_s
    pit_d = me.pit_lap_dist if me.pit_lap_dist > 0 else 0.95 * L
    # already in the pit lane: the stop has started, p is what is left of it
    t_enter = 0.0 if me.in_lane else ((pit_d - me.lap_dist) % L) / L * lap_s
    horizon = t_enter + p + 0.1 * lap_s          # until I am back on track
    rows = []
    for c in cars:
        if c.id == me.id:
            continue
        pen, flags = 0.0, ""
        if c.in_lane:
            flags = "P"
            if assume_due:
                lost = tracker.pit_loss_so_far(c, et, L, lap_s) if tracker else 0.5 * pf
                pen = max(0.0, pf - lost)
        elif tracker is not None:
            w = tracker.window(c, L)
            if w is not None:
                eta = max(0.0, w[1]) * lap_s            # seconds until it starts its stop
                if eta < horizon:
                    flags = "D"
                    if assume_due:
                        pen = pf * min(1.0, (horizon - eta) / pf)
                elif w[1] <= 1.5:
                    flags = "d"
        pc = prog(c) - pen / lap_s
        rows.append((c, (pc - mine_after) * lap_s, (prog(c) - mine_now) * lap_s, flags))
    same = [r for r in rows if r[0].klass == me.klass]
    now_class = 1 + sum(1 for r in same if r[2] > 0)
    after_class = 1 + sum(1 for r in same if r[1] > 0)
    after_all = 1 + sum(1 for r in rows if r[1] > 0)
    near = sorted([r for r in rows if abs(r[1]) <= window], key=lambda r: -r[1])
    ahead = [r for r in near if r[1] > 0]
    behind = [r for r in near if r[1] <= 0]
    ghost = (me.lap_dist - p / lap_s * L) % L
    return Rejoin(p, lap_s, now_class, after_class, after_all, ghost, near, ahead, behind,
                  after_class - now_class, me.klass, rows)


def retired(c) -> bool:
    """Out of the race (or not in it): retired, disqualified or parked in its garage."""
    return c.finish_status in (2, 3) or c.in_garage


def road_gap(c, dist, L, t_ref):
    """Seconds on the road from a point on the lap to a car, + ahead, whatever lap either is on."""
    return (((c.lap_dist - dist) + L / 2) % L - L / 2) / L * t_ref


def relative(me: Car, cars: List[Car], L: float, t_ref: float, n: int = 5):
    """The cars nearest on the road: [(car, seconds + ahead, laps + ahead of me)], furthest ahead first."""
    out = []
    for c in cars:
        if c.id == me.id or retired(c):
            continue
        g = road_gap(c, me.lap_dist, L, t_ref)
        laps = (c.laps + c.lap_dist / L) - (me.laps + me.lap_dist / L) - g / t_ref
        out.append((c, g, int(round(laps))))
    out.sort(key=lambda r: -r[1])
    ahead = [r for r in out if r[1] > 0][-n:]
    return ahead, [r for r in out if r[1] <= 0][:n]


# ----------------------------------------------------------------------------- lap recording

REF_DRIVER, REF_CAR, REF_SAVED = "driver", "car", "saved"


class LapRecorder:
    """Distance-based lap traces for the engineered car, with reference laps and delta.

    Lap distance comes from 5 Hz scoring and is dead-reckoned with speed in between.
    Every channel present in Own.ch is recorded, then resampled onto a fixed distance
    grid when the lap ends so laps can be overlaid.
    """
    GRID = 800

    def __init__(self):
        self.saved = None                      # reference loaded from disk
        self.ref_mode = REF_DRIVER
        self.pen_ticks = 0                     # penalties the game has counted among the car's stops
        self.reset(5000.0)

    def reset(self, track_len):
        self.L = track_len
        self.laps: List[dict] = []
        self.lap_number = None
        self.lap_start_et = 0.0
        self.base_dist = 0.0
        self.base_et = 0.0
        self.last_sc = None
        self.last_accept_et = 0.0
        self.pit_this_lap = False
        self.fuel_start = self.ve_start = None
        self.fuel_now = self.ve_now = None
        self.last_et = None
        self.dist = 0.0
        self.t_into = 0.0
        self.delta = None
        self.driver = ""
        self.car_id = None
        self._clear()

    def _clear(self):
        self.cd, self.ct, self.cdl = [], [], []
        self.cch: Dict[str, list] = {}

    # -- references
    def best_for(self, driver=None):
        pool = [x for x in self.laps if x["valid"] and (driver is None or x["driver"] == driver)]
        return min(pool, key=lambda x: x["time"]) if pool else None

    def reference(self):
        if self.ref_mode == REF_SAVED and self.saved is not None:
            return self.saved
        if self.ref_mode == REF_CAR:
            return self.best_for(None)
        # a driver without a clean lap yet is compared with the car's best
        return self.best_for(self.driver) or self.best_for(None)

    # -- helpers
    def clean_laps(self):
        return [x["time"] for x in self.laps if x["valid"]]

    def ref_lap_time(self):
        return _clean_median(self.clean_laps()[-5:])

    def per_lap(self, key):
        """Average use per clean lap over the last three laps of the current stint.

        Straight after a stop the new stint has no clean lap yet, so the previous laps are
        used instead. Returns (value, from_current_stint).
        """
        stint = self.laps[-1]["stint"] if self.laps else None
        ok = [x for x in self.laps if x["valid"] and x[key] is not None and x[key] > 0]
        cur = [x[key] for x in ok if x["stint"] == stint][-3:]
        if cur:
            return sum(cur) / len(cur), True
        prev = [x[key] for x in ok][-3:]
        return (sum(prev) / len(prev), False) if prev else (None, True)

    def fuel_per_lap(self):
        return self.per_lap("fuel_used")[0]

    def ve_per_lap(self):
        return self.per_lap("ve_used")[0]

    def update(self, et_session: float, me: Car, own: Optional[Own]):
        if own is None:
            return None
        if self.car_id != me.id:
            self.reset(self.L)
            self.car_id = me.id
        if self.last_et is not None and own.et < self.last_et - 1.0:
            self.reset(self.L)                 # session restarted
            self.car_id = me.id
        if self.last_et is not None and own.et == self.last_et:
            return self.live()
        self.last_et = own.et
        L = self.L
        self.driver = me.driver
        if self.lap_number is None:
            self.lap_number = own.lap_number
            self.lap_start_et = own.lap_start_et
            self.fuel_start, self.ve_start = own.fuel, own.ve
            self.base_dist, self.base_et, self.last_sc = me.lap_dist, own.et, me.lap_dist
            self.stint = max(0, me.n_stops - self.pen_ticks) + 1
        if own.lap_number != self.lap_number:
            self._finish_lap(own)
            self.lap_number = own.lap_number
            self.lap_start_et = own.lap_start_et
            self.base_dist, self.base_et = 0.0, own.lap_start_et
            self.fuel_start, self.ve_start = own.fuel, own.ve
            self.pit_this_lap = me.in_lane
            self.stint = max(0, me.n_stops - self.pen_ticks) + 1
            self._clear()
        # scoring comes at 5 Hz: past a second without it the car is stood still (garage, grid, box)
        pred = self.base_dist + own.speed * min(max(own.et - self.base_et, 0.0), 1.0)
        if self.last_sc is None or me.lap_dist != self.last_sc:
            self.last_sc = me.lap_dist
            if abs(me.lap_dist - pred) < 0.3 * L or own.et - self.last_accept_et > 3.0:
                self.base_dist, self.base_et, self.last_accept_et = me.lap_dist, own.et, own.et
                pred = me.lap_dist
        if me.in_lane:
            self.pit_this_lap = True
        self.dist = min(max(pred, 0.0), L * 1.02)
        self.t_into = own.et - self.lap_start_et
        self.fuel_now, self.ve_now = own.fuel, own.ve
        if not self.cd or self.dist > self.cd[-1] + 1.0:
            n = len(self.cd)
            self.cd.append(self.dist)
            self.ct.append(self.t_into)
            for k, v in own.ch.items():
                lst = self.cch.get(k)
                if lst is None:
                    lst = self.cch[k] = [float("nan")] * n
                lst.append(float("nan") if v is None else float(v))
            for k, lst in self.cch.items():
                if len(lst) < n + 1:
                    lst.append(float("nan"))
            self.cdl.append(float("nan"))
        ref = self.reference()
        self.delta = None
        if ref is not None:
            self.delta = self.t_into - float(np.interp(self.dist, ref["d"], ref["t"]))
            if self.cdl:
                self.cdl[-1] = self.delta
        return self.live()

    def live(self):
        return {"dist": self.dist, "t_into": self.t_into, "delta": self.delta}

    def _finish_lap(self, own: Own):
        d = np.array(self.cd)
        lap_time = own.lap_start_et - self.lap_start_et
        if len(d) < 20 or lap_time < 20:
            return
        coverage = (d[-1] - d[0]) / self.L
        valid = coverage > 0.85 and not self.pit_this_lap
        grid = np.linspace(0, self.L, self.GRID)
        d = np.maximum.accumulate(d)
        res = {"t": np.interp(grid, d, np.array(self.ct, float))}
        for k, v in self.cch.items():
            a = np.array(v, float)
            ok = ~np.isnan(a)
            if ok.sum() >= 2:
                res[k] = np.interp(grid, d[ok], a[ok])
        res["d"] = grid

        def used(a, b):      # negative means it was refuelled or recharged during the lap
            return (a - b) if (a is not None and b is not None and a - b >= 0) else None
        rec = {"n": self.lap_number, "time": lap_time, "valid": valid, "driver": self.driver,
               "stint": self.stint, "fuel_used": used(self.fuel_start, self.fuel_now),
               "ve_used": used(self.ve_start, self.ve_now)}
        rec.update(res)
        self.laps.append(rec)

    # -- saved reference laps
    @staticmethod
    def ref_key(track, model, klass):
        return f"{track}|{model}|{klass}"

    def save_reference(self, folder, track, model, klass, lap=None):
        lap = lap or self.reference() or self.best_for(None)
        if lap is None:
            return None
        os.makedirs(folder, exist_ok=True)
        out = {"track": track, "model": model, "class": klass, "time": lap["time"],
               "driver": lap["driver"], "saved": time.strftime("%Y-%m-%d %H:%M"), "track_len": self.L,
               "channels": {k: [round(float(x), 3) for x in v] for k, v in lap.items()
                            if isinstance(v, np.ndarray)}}
        path = os.path.join(folder, _safe(self.ref_key(track, model, klass)) + ".json")
        with open(path, "w") as f:
            json.dump(out, f)
        return path

    def load_reference(self, folder, track, model, klass):
        path = os.path.join(folder, _safe(self.ref_key(track, model, klass)) + ".json")
        self.saved = None
        try:
            with open(path) as f:
                j = json.load(f)
        except Exception:
            return None
        rec = {k: np.array(v, float) for k, v in j["channels"].items()}
        rec.update(time=j["time"], driver=j.get("driver", "?"), valid=True, n=0, saved=j.get("saved", ""))
        self.saved = rec
        return path


def _safe(s):
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in s)[:150]


# ----------------------------------------------------------------------------- line crossings

@dataclass
class LapEvent:
    lap: int                 # laps completed after this crossing
    time: Optional[float]    # lap time, None for an unknown time
    fuel: Optional[float]    # litres at the line
    ve: Optional[float]      # percent at the line
    kind: str                # "", "IN", "OUT" or "OUT/IN"
    stint: int
    driver: str
    row: Optional[int] = None        # Laptimes row once written to Excel
    invalid: bool = False            # the game gave it no time, so this one was worked out
    status: str = ""                 # "queued", "not written", "sheet full" ...


class LineLogger:
    """Emits one LapEvent each time the engineered car crosses the line.

    Fuel and VE are taken at the moment the lap count changes, except on an in lap,
    where they are taken at pit entry (the stop can come before the line). The lap time
    is taken once scoring publishes it, or after 2 s, whichever is first.
    """

    def __init__(self):
        self.pen_ticks = 0             # penalties the game has counted among the car's stops
        self.reset()

    def reset(self):
        self.car_id = None
        self.laps = None
        self.started_in_lane = False   # lap began in the pit lane (out lap)
        self.entered_lane = False      # car went from track into the pit lane during the lap (in lap)
        self.was_in_lane = False
        self.stops_at_start = 0
        self.pending = None
        self.prev_last = None
        self.lap_start = None
        self.entry_levels = None       # (fuel, VE, driver) when the car entered the pit lane
        self.lap_driver = ""

    @staticmethod
    def _levels(own):
        if own is None or own.source != "telemetry":
            return None, None
        return (own.fuel if own.fuel else None), own.ve

    def update(self, wall: float, me: Car, own: Optional[Own]) -> List[LapEvent]:
        out = []
        lane = me.in_lane
        n_stops = max(0, me.n_stops - self.pen_ticks)
        if me.id != self.car_id:
            self.reset()
            self.car_id, self.laps = me.id, me.laps
            self.started_in_lane = self.was_in_lane = lane
            self.stops_at_start, self.prev_last = n_stops, me.last_lap
            self.lap_driver = me.driver
            self.lap_start = getattr(me, "lap_start_et", 0.0)
            return out
        if not self.lap_driver:
            self.lap_driver = me.driver
        fuel, ve = self._levels(own)
        if lane and not self.was_in_lane:
            self.entered_lane = True
            # the stop may happen before the line, so keep what the car came in with
            self.entry_levels = (fuel, ve, self.lap_driver)
        self.was_in_lane = lane
        if me.laps > self.laps and me.in_garage:  # the game counts a return to the garage as a lap
            self.laps = me.laps
            self.started_in_lane, self.entered_lane, self.entry_levels = True, False, None
        if me.laps > self.laps:
            if self.pending is not None:          # previous one never got its time
                out.append(self._finish(self.pending, self.pending["clock"]))
            if self.started_in_lane:
                kind = "OUT/IN" if self.entered_lane else "OUT"
            else:
                kind = "IN" if self.entered_lane else ""
            driver = me.driver if kind.startswith("OUT") else self.lap_driver
            if kind == "IN" and self.entry_levels is not None:
                fuel, ve, driver = self.entry_levels
            # an out lap belongs to the stint that starts with it; n_stops may tick at the stop
            stint = (n_stops if kind.startswith("OUT") else self.stops_at_start) + 1
            self.pending = dict(lap=me.laps, fuel=fuel, ve=ve, kind=kind, stint=stint,
                                driver=driver or me.driver, wall=wall, last_before=self.prev_last,
                                clock=self._clock(me))
            self.laps = me.laps
            self.started_in_lane = lane
            self.entered_lane = False
            self.entry_levels = None
            self.stops_at_start = n_stops
            self.lap_driver = me.driver
        elif me.laps < self.laps:                 # session reset: nothing carries over
            self.reset()
            return self.update(wall, me, own)
        if self.pending is not None:
            p = self.pending
            if me.last_lap > 0 and me.last_lap != p["last_before"]:
                out.append(self._finish(p, me.last_lap))
            elif wall - p["wall"] > 2.0:
                # an invalid lap is given no time: work it out from when it and the next one began
                t = p["clock"] or (me.last_lap if me.last_lap > 0 else None)
                out.append(self._finish(p, t))
                out[-1].invalid = not me.last_lap > 0
        self.prev_last = me.last_lap
        return out

    def _clock(self, me):
        """Seconds between the last two starts of a lap, None when there was only one."""
        start = getattr(me, "lap_start_et", 0.0)
        was, self.lap_start = self.lap_start, start
        return start - was if was is not None and was > 0 and 20.0 < start - was < 1200.0 else None

    def drove_through(self):
        """The visit to the pit lane just ended was a penalty: the stint and its laps carry on."""
        if self.entry_levels is None:          # crossed the line in the lane: the lap under way began there
            self.started_in_lane = False
            if self.pending is not None:
                self.pending["kind"] = "OUT" if self.pending["kind"].startswith("OUT") else ""
        self.entered_lane = False
        self.entry_levels = None

    def _finish(self, p, t):
        self.pending = None
        return LapEvent(p["lap"], t, p["fuel"], p["ve"], p["kind"], p["stint"], p["driver"])
