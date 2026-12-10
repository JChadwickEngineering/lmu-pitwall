"""Live timing and race control from the game's scoring, for the LIVE workspace.

TimingBoard keeps, per car, the sector and lap times as they come in (the game gives sector times
cumulative from the line: S2 means S1 + S2) with personal and class bests, and builds timing-screen rows
per class: position, gap, interval, last and best lap, the three sectors coloured like a timing screen
(purple class best, green personal best), pit stops and penalties.

RaceControl turns changes in the scoring into a log of race events: local yellows per sector, cars stopped
on track, penalties given and served, laps whose time will not count, track limits strikes (only for cars
whose telemetry we receive), retirements and disqualifications, new class best laps and session phases.
The game exposes no race control messages as text, so every event here is inferred from those fields.
"""
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

LOOPS = 400                                  # timing points round the lap for the gaps (14 m at 5.5 km)

PHASES = {0: "Before session", 1: "Reconnaissance laps", 2: "Grid walk", 3: "Formation lap", 4: "Countdown",
          5: "Green flag", 6: "Full course yellow", 7: "Session stopped", 8: "Chequered flag", 9: "Paused"}

PURPLE, GREEN, NORMAL, OLD, INVALID = "purple", "green", "normal", "old", "invalid"


def fmt_lap(t: Optional[float]) -> str:
    if t is None or t <= 0:
        return "-"
    m, s = divmod(t, 60.0)
    return f"{int(m)}:{s:06.3f}" if m else f"{s:.3f}"


def fmt_sec(t: Optional[float]) -> str:
    return "-" if t is None or t <= 0 else f"{t:.3f}"


@dataclass
class CarTiming:
    """What the board remembers about one car between snapshots."""
    laps: int = -1
    last_lap: float = 0.0
    lap_valid: bool = True                    # the last completed lap counts
    count_now: int = 2                        # count flag seen during the lap under way
    cur: List[Optional[float]] = field(default_factory=lambda: [None, None, None])   # this lap's sectors
    last: List[Optional[float]] = field(default_factory=lambda: [None, None, None])  # the last lap's sectors
    pb: List[Optional[float]] = field(default_factory=lambda: [None, None, None])    # personal best sectors
    pb_lap: Optional[float] = None
    out_lap: bool = False
    # when the car last passed each timing point round the lap, for gaps measured like timing loops
    pass_t: np.ndarray = field(default_factory=lambda: np.full(LOOPS, np.nan))
    prev: Optional[Tuple[float, float]] = None   # (session time, progress in laps) at the last update


@dataclass
class Row:
    car: object
    pos: int                                  # position in class
    gap: str
    interval: str
    last: str
    last_state: str                           # purple / green / normal / invalid
    best: str
    best_state: str
    sectors: List[Tuple[str, str]]            # (text, state) for S1, S2, S3
    status: str                               # PIT, OUT, STOP, GAR, DNF, DQ or ""


class TimingBoard:
    def __init__(self):
        self.reset()

    def reset(self):
        self.cars: Dict[int, CarTiming] = {}
        self.class_best_sec: Dict[str, List[Optional[float]]] = {}
        self.class_best_lap: Dict[str, Tuple[float, int]] = {}   # class -> (time, car id)
        self.new_class_best: List[Tuple[object, float]] = []     # (car, lap) since the last update

    def _cb(self, klass) -> List[Optional[float]]:
        return self.class_best_sec.setdefault(klass, [None, None, None])

    def _sector_done(self, ct: CarTiming, klass, i, t):
        if t is None or t <= 0:
            return
        ct.cur[i] = t
        if ct.count_now == 2:
            if ct.pb[i] is None or t < ct.pb[i]:
                ct.pb[i] = t
            cb = self._cb(klass)
            if cb[i] is None or t < cb[i]:
                cb[i] = t

    def update(self, snap):
        """Fold one snapshot in. Call at the scoring rate or slower; sector and lap ends are picked up from the
        game's own sector times, so a missed snapshot loses nothing."""
        self.new_class_best = []
        for c in snap.cars:
            ct = self.cars.get(c.id)
            if ct is None:
                ct = self.cars[c.id] = CarTiming(laps=c.laps, last_lap=c.last_lap)
                if c.best_lap and c.best_lap > 0:
                    ct.pb_lap = c.best_lap
                    self._class_lap(c, c.best_lap, announce=False)
                if c.best_lap_s1 > 0 and c.best_lap_s2 > c.best_lap_s1:
                    ct.pb[0], ct.pb[1] = c.best_lap_s1, c.best_lap_s2 - c.best_lap_s1
                    if c.best_lap > c.best_lap_s2:
                        ct.pb[2] = c.best_lap - c.best_lap_s2
                    cb = self._cb(c.klass)
                    for i in range(3):
                        if ct.pb[i] is not None and (cb[i] is None or ct.pb[i] < cb[i]):
                            cb[i] = ct.pb[i]
            ct.count_now = min(ct.count_now, c.count_lap) if c.count_lap in (0, 1, 2) else ct.count_now
            self._loops(ct, c, snap.session.et, snap.session.track_len or 1.0)
            # sectors of the lap under way
            if c.sector >= 2 and ct.cur[0] is None and c.cur_s1 > 0:
                self._sector_done(ct, c.klass, 0, c.cur_s1)
            if c.sector == 3 and ct.cur[1] is None and c.cur_s2 > 0 and c.cur_s1 > 0:
                self._sector_done(ct, c.klass, 1, c.cur_s2 - c.cur_s1)
            # a lap completed
            if c.laps > ct.laps >= 0:
                valid = ct.count_now == 2 and c.last_lap > 0
                s1 = c.last_s1 if c.last_s1 > 0 else None
                s2 = (c.last_s2 - c.last_s1) if (c.last_s2 > 0 and c.last_s1 > 0) else None
                s3 = (c.last_lap - c.last_s2) if (c.last_lap > 0 and c.last_s2 > 0) else None
                if ct.cur[0] is None and s1:
                    self._sector_done(ct, c.klass, 0, s1)
                if ct.cur[1] is None and s2:
                    self._sector_done(ct, c.klass, 1, s2)
                self._sector_done(ct, c.klass, 2, s3)
                ct.last = [s1, s2, s3]
                ct.cur = [None, None, None]
                ct.lap_valid = valid
                ct.last_lap = c.last_lap
                ct.out_lap = False
                if valid and (ct.pb_lap is None or c.last_lap < ct.pb_lap):
                    ct.pb_lap = c.last_lap
                if valid:
                    self._class_lap(c, c.last_lap, announce=True)
                ct.count_now = 2
            if c.in_lane:
                ct.out_lap = True
            ct.laps = c.laps

    @staticmethod
    def _loops(ct: CarTiming, c, et, L):
        """Stamp the timing points passed since the last update, interpolating the time between updates."""
        prog = c.laps + min(max(c.lap_dist, 0.0), L) / L
        if ct.prev is not None:
            t0, p0 = ct.prev
            if 0 < prog - p0 < 0.5 and et > t0:
                k0, k1 = math.floor(p0 * LOOPS) + 1, math.floor(prog * LOOPS)
                for k in range(k0, k1 + 1):
                    ct.pass_t[k % LOOPS] = t0 + (et - t0) * (k / LOOPS - p0) / (prog - p0)
        ct.prev = (et, prog)

    def gap(self, c, ahead, et, L) -> str:
        """Time from car c back to the car ahead: how long ago the car ahead passed the timing point c has
        just passed (as timing loops measure it), or whole laps when more than a lap down."""
        pa = ahead.laps + ahead.lap_dist / L
        pc = c.laps + c.lap_dist / L
        diff = pa - pc
        if diff >= 1.0:
            n = int(math.floor(diff))
            return f"+{n} L"
        ca = self.cars.get(ahead.id)
        k = math.floor(pc * LOOPS) % LOOPS
        if ca is not None and not math.isnan(ca.pass_t[k]):
            g = et - ca.pass_t[k]
            if 0 <= g < 1000:
                return f"+{g:.3f}"
        lap = ahead.last_lap if ahead.last_lap > 0 else (ahead.est_lap or 0.0)
        return f"+{max(0.0, diff) * lap:.1f}" if lap > 0 else ""

    def _class_lap(self, c, t, announce):
        best = self.class_best_lap.get(c.klass)
        if best is None or t < best[0] - 1e-6:
            self.class_best_lap[c.klass] = (t, c.id)
            if announce and best is not None:
                self.new_class_best.append((c, t))

    # -- display
    def _state(self, t, pb, cb):
        if t is None:
            return NORMAL
        if cb is not None and t <= cb + 1e-6:
            return PURPLE
        if pb is not None and t <= pb + 1e-6:
            return GREEN
        return NORMAL

    def best(self, c) -> Optional[float]:
        """The car's fastest lap: the game's own figure, else the best counted lap seen here."""
        if c.best_lap and c.best_lap > 0:
            return c.best_lap
        ct = self.cars.get(c.id)
        return ct.pb_lap if ct is not None else None

    def rows(self, snap, klass: Optional[str] = None) -> List[Row]:
        """Timing rows for one class (or every car when klass is None): in race order with gaps in a race,
        by fastest lap without them in any other session."""
        race = snap.session.is_race
        cars = [c for c in snap.cars if klass is None or c.klass == klass]
        cars.sort(key=lambda c: (c.place if c.place > 0 else 999))
        if not race:                             # no time set yet: last, in the game's order
            cars.sort(key=lambda c: self.best(c) or math.inf)
        L = snap.session.track_len or 1.0
        out = []
        lead_by_class: Dict[str, object] = {}
        prev_by_class: Dict[str, object] = {}
        pos_by_class: Dict[str, int] = {}
        for c in cars:
            ct = self.cars.get(c.id) or CarTiming()
            lead = lead_by_class.setdefault(c.klass, c)
            prev = prev_by_class.get(c.klass)
            pos = pos_by_class[c.klass] = pos_by_class.get(c.klass, 0) + 1
            gap = "" if c is lead or not race else self.gap(c, lead, snap.session.et, L)
            interval = "" if prev is None or not race else self.gap(c, prev, snap.session.et, L)
            prev_by_class[c.klass] = c
            cb = self._cb(c.klass)
            cbl = self.class_best_lap.get(c.klass)
            secs = []
            for i in range(3):
                if ct.cur[i] is not None:
                    t, old = ct.cur[i], False
                else:
                    t, old = ct.last[i], True
                st = self._state(t, ct.pb[i], cb[i]) if t is not None else NORMAL
                if old:
                    st = OLD if st == NORMAL else st
                secs.append((fmt_sec(t), st))
            if ct.last_lap > 0 and not ct.lap_valid:
                last_state = INVALID
            else:
                last_state = self._state(ct.last_lap if ct.last_lap > 0 else None, ct.pb_lap,
                                         cbl[0] if cbl else None)
            best = ct.pb_lap if race else self.best(c)
            fastest = best is not None and ((cbl is not None and best <= cbl[0] + 1e-6) if race else pos == 1)
            best_state = PURPLE if fastest else NORMAL
            out.append(Row(c, pos, gap, interval, fmt_lap(ct.last_lap), last_state, fmt_lap(best), best_state,
                           secs, _status(c, ct)))
        return out


def _status(c, ct: CarTiming) -> str:
    if c.finish_status == 2:
        return "DNF"
    if c.finish_status == 3:
        return "DQ"
    if c.in_garage:
        return "GAR"
    if c.in_lane:
        return "PIT"
    if c.speed < 2.0:
        return "STOP"
    if ct.out_lap:
        return "OUT"
    return ""


@dataclass
class SectorFlag:
    sector: int               # 1 to 3
    yellow: bool
    corner: str = ""          # nearest corner to the car in trouble, or the corners of the sector
    car: object = None        # the car in trouble, when one can be seen
    dist: float = 0.0         # its place on the lap, m


def sector_flags(snap, corners, SLOW=16.0) -> List[SectorFlag]:
    """The state of each sector, and for a yellow one the corner nearest the slowest car in it."""
    ses, L = snap.session, snap.session.track_len or 1.0
    out = []
    for i, yellow in enumerate(ses.sector_flags):
        f = SectorFlag(i + 1, bool(yellow) or ses.phase == 6)
        if f.yellow:
            slow = [c for c in snap.cars if c.sector == f.sector and c.speed < SLOW and not c.in_lane
                    and not c.in_garage and c.finish_status == 0]
            if slow:
                f.car = min(slow, key=lambda c: c.speed)
                f.dist = f.car.lap_dist
                if corners:
                    f.corner = min(corners, key=lambda k: abs((k[0] - f.dist + L / 2) % L - L / 2))[1]
        out.append(f)
    return out


# One colour per kind of race event, for LIVE race control and the results files in ANALYSIS alike
EVENT_COL = {"yellow": "#ffd60a", "clear": "#3ddc84", "stopped": "#ffb224", "penalty": "#ff6b6b",
             "served": "#9aa5b1", "invalid": "#ff9b9b", "limits": "#ff9b6b", "offtrack": "#e0a96d",
             "retired": "#9aa5b1", "dq": "#ff6b6b", "best": "#c77dff", "phase": "#4cc2ff",
             "contact": "#f76b15", "damage": "#d6409f", "driver_change": "#12a594", "chat": "#7d8794"}


@dataclass
class Event:
    et: float
    kind: str                 # yellow, clear, stopped, penalty, served, invalid, limits, offtrack, retired, dq,
                              # best, phase
    text: str
    car: object = None        # the car it concerns, or None for track-wide events
    sector: int = 0


class RaceControl:
    """A log of race events inferred from successive snapshots."""
    STOP_S = 3.0              # stopped on track this long before it is reported
    # Off track, for every car, from mPathLateral against mTrackEdge (the half-width on the car's side). The
    # car's centre must be past the edge by OFF_M, about half a car's width, so all four wheels are out.
    # This is not the game's track-limits ruling (some kerbs and run-offs are allowed, and the game counts
    # steps per corner), so it is reported as off track, not as a track-limits strike.
    OFF_M = 1.0
    KINDS = {"yellow": "Yellow flag", "clear": "Track clear", "stopped": "Car stopped", "penalty": "Penalty",
             "served": "Penalty served", "invalid": "Lap time deleted", "limits": "Track limits",
             "offtrack": "Off track", "retired": "Retired", "dq": "Disqualified", "best": "Class best lap",
             "phase": "Session"}

    def __init__(self):
        self.reset()

    def reset(self):
        self.events: List[Event] = []
        self._flags = None
        self._phase = None
        self._car: Dict[int, dict] = {}
        self.corners: List[tuple] = []        # [(lap distance, label)] to say where a car went off

    def _corner_at(self, d, L):
        best = None
        for cd, lab in self.corners:
            gap = abs((d - cd + L / 2) % L - L / 2)
            if gap < 150 and (best is None or gap < best[0]):
                best = (gap, lab)
        return best[1] if best else None

    def update(self, snap, board: Optional[TimingBoard] = None) -> List[Event]:
        ses, et = snap.session, snap.session.et
        new: List[Event] = []
        if ses.phase != self._phase:
            if self._phase is not None and ses.phase in PHASES:
                new.append(Event(et, "phase", PHASES[ses.phase]))
            self._phase = ses.phase
        flags = tuple(ses.sector_flags)
        if self._flags is not None:
            for i, (was, now) in enumerate(zip(self._flags, flags)):
                if now and not was:
                    new.append(Event(et, "yellow", f"Yellow flag in sector {i + 1}", sector=i + 1))
                elif was and not now:
                    new.append(Event(et, "clear", f"Sector {i + 1} clear", sector=i + 1))
        self._flags = flags
        racing = ses.phase in (5, 6)          # green or full-course yellow
        L = ses.track_len or 1.0
        for c in snap.cars:
            s = self._car.get(c.id)
            if s is None:
                self._car[c.id] = {"pen": c.n_penalties, "fin": c.finish_status, "tl": c.tl_steps,
                                   "count": c.count_lap, "laps": c.laps, "still": None, "told_stop": False,
                                   "off": False, "n_off": 0}
                continue
            # off track (every car)
            edge = c.track_edge
            if edge > 0.5 and not c.in_lane and not c.in_garage and abs(c.path_lat) < 60:
                past = abs(c.path_lat) - edge
                if not s["off"] and past > self.OFF_M and c.speed > 10.0 and racing:
                    s["off"] = True
                    s["n_off"] += 1
                    where = self._corner_at(c.lap_dist, L)
                    side = "right" if c.path_lat > 0 else "left"
                    new.append(Event(et, "offtrack", f"{_who(c)} off track{' at ' + where if where else ''}, "
                                     f"{side} side ({c.lap_dist:.0f} m), {_nth(s['n_off'])} time", c, c.sector))
                elif s["off"] and past < 0:
                    s["off"] = False
            # stopped on track
            if racing and c.speed < 1.0 and not c.in_lane and not c.in_garage and c.finish_status == 0:
                if s["still"] is None:
                    s["still"] = et
                elif not s["told_stop"] and et - s["still"] >= self.STOP_S:
                    s["told_stop"] = True
                    new.append(Event(et, "stopped", f"{_who(c)} stopped on track, sector {c.sector} "
                                     f"({c.lap_dist:.0f} m)", c, c.sector))
            elif c.speed > 5.0:
                s["still"], s["told_stop"] = None, False
            # penalties
            if c.n_penalties > s["pen"]:
                n = c.n_penalties - s["pen"]
                new.append(Event(et, "penalty", f"{_who(c)} given {'a penalty' if n == 1 else f'{n} penalties'}"
                                 f" ({c.n_penalties} to serve)", c))
            elif c.n_penalties < s["pen"]:
                new.append(Event(et, "served", f"{_who(c)} served a penalty ({c.n_penalties} left)", c))
            s["pen"] = c.n_penalties
            # lap time not counted, reported once per lap
            if c.laps != s["laps"]:
                s["laps"], s["count"] = c.laps, 2
            if c.count_lap < 2 and s["count"] == 2 and not c.in_lane:
                new.append(Event(et, "invalid", f"{_who(c)} lap {c.laps + 1}: time will not count "
                                 f"(sector {c.sector}, {c.lap_dist:.0f} m)", c, c.sector))
            s["count"] = min(s["count"], c.count_lap)
            # track limits steps (cars with telemetry only)
            if c.tl_steps is not None and s["tl"] is not None and c.tl_steps > s["tl"]:
                per = ses.tl_per_penalty
                new.append(Event(et, "limits", f"{_who(c)} track limits: {c.tl_steps} step"
                                 f"{'s' if c.tl_steps != 1 else ''}" + (f" (penalty every {per})" if per else ""),
                                 c, c.sector))
            if c.tl_steps is not None:
                s["tl"] = c.tl_steps
            # retirements and disqualifications
            if c.finish_status != s["fin"]:
                if c.finish_status == 2:
                    new.append(Event(et, "retired", f"{_who(c)} retired", c))
                elif c.finish_status == 3:
                    new.append(Event(et, "dq", f"{_who(c)} disqualified", c))
                s["fin"] = c.finish_status
        if board is not None:
            for c, t in board.new_class_best:
                new.append(Event(et, "best", f"{_who(c)} class best lap {fmt_lap(t)} ({c.klass})", c))
        self.events.extend(new)
        if len(self.events) > 5000:
            del self.events[:1000]
        return new


class WeatherLog:
    """Weather through the session, sampled every SAMPLE_S, with trends over the last TREND_S."""
    SAMPLE_S = 10.0
    TREND_S = 600.0
    KEYS = ("track_temp", "ambient_temp", "rain", "wetness", "wet_min", "wet_max", "cloud", "dark_cloud")

    def __init__(self):
        self.reset()

    def reset(self):
        self.t: List[float] = []
        self.v: Dict[str, List[float]] = {k: [] for k in self.KEYS}

    def update(self, ses):
        et = ses.et
        if self.t and et < self.t[-1] - 1.0:
            self.reset()                      # a new session
        if self.t and et - self.t[-1] < self.SAMPLE_S:
            return
        self.t.append(et)
        for k in self.KEYS:
            self.v[k].append(float(getattr(ses, k, 0.0) or 0.0))

    def trend(self, key) -> Optional[float]:
        """Change per 10 minutes over the last TREND_S (least squares), None with under 3 minutes of data."""
        t = self.t
        if len(t) < 3 or t[-1] - t[0] < 180.0:
            return None
        i = next(j for j in range(len(t)) if t[j] >= t[-1] - self.TREND_S)
        xs, ys = t[i:], self.v[key][i:]
        if len(xs) < 3:
            return None
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        sxx = sum((x - mx) ** 2 for x in xs)
        if sxx <= 0:
            return None
        return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx * 600.0

    def summary(self) -> List[str]:
        """Plain lines on where the weather is heading."""
        if not self.t:
            return []
        out = []
        wet, rain = self.v["wetness"][-1], self.v["rain"][-1]
        dw, dr, dt = self.trend("wetness"), self.trend("rain"), self.trend("track_temp")
        if rain > 0.02:
            out.append(f"Raining {rain * 100:.0f} %" + (f", {'heavier' if dr > 0 else 'easing'} "
                                                         f"({dr * 100:+.0f} %/10 min)" if dr and abs(dr) > 0.02 else ""))
        elif dr and dr > 0.02:
            out.append("Rain starting")
        if wet > 0.02 or (dw and abs(dw) > 0.01):
            word = "getting wetter" if dw and dw > 0.01 else ("drying" if dw and dw < -0.01 else "steady")
            out.append(f"Track {word}: wetness {wet * 100:.0f} % (racing line {self.v['wet_min'][-1] * 100:.0f}"
                       f" to {self.v['wet_max'][-1] * 100:.0f} %)" + (f", {dw * 100:+.0f} %/10 min" if dw else ""))
        else:
            out.append("Track dry")
        if dt and abs(dt) >= 0.5:
            out.append(f"Track temperature {'rising' if dt > 0 else 'falling'} {dt:+.1f} C/10 min")
        dc = self.trend("cloud")
        if dc and dc > 0.05 and rain <= 0.02:
            out.append(f"Cloud building ({self.v['cloud'][-1] * 100:.0f} %, {dc * 100:+.0f} %/10 min)")
        return out


def _nth(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _who(c) -> str:
    return f"{c.label} {c.driver}"
