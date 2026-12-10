"""Stint planner: the race plan, the lap log, the planner arithmetic and the replan suggestion.

One race is one JSON file in races/. The arithmetic follows the LMU stint planner workbook
(Stints and Laptimes sheets) with one deliberate difference: in and out laps are full laps of
distance, so they are counted in stint time and fuel. The workbook leaves them out of stint
time, which makes its planned race time about two laps per stop short.

Terms used throughout:
    racing laps   a stint's laps without its out lap and in lap (the workbook's "Laps")
    distance laps line crossings: racing laps plus the out lap and the in lap
    VE taken      Virtual Energy the car leaves the box with (the workbook's "Start VE")
    fuel ratio    litres of fuel per 1 % of VE, so fuel in the car = ratio x VE taken
"""
import json
import math
import os
import time
from dataclasses import asdict, dataclass, field
from statistics import median
from typing import Dict, List, Optional

WHEELS = ("FL", "FR", "RL", "RR")

# key, label, unit, default, kind   (kind: hms, lap, clock, float, int, text)
SETTINGS = [
    ("race_name", "Race name", "", "", "text"),
    ("car_name", "Car / class", "", "", "text"),
    ("notes", "Series notes", "", "", "text"),
    ("duration_s", "Race duration", "h:mm:ss", 0.0, "hms"),
    ("fair_share", "Fair share (min laps per driver)", "laps", 0, "int"),
    ("tank_l", "Tank capacity", "L", 0.0, "float"),
    ("pace_alert_s", "Pace delta alert", "s", 0.5, "float"),
    ("start_lap_s", "Start average lap", "m:ss.000", 0.0, "lap"),
    ("fuel_per_lap", "Expected fuel use", "L/lap", 0.0, "float"),
    ("ve_per_lap", "Expected VE use", "%/lap", 0.0, "float"),
    ("slow_pct", "Leave out laps slower than median by", "%", 3.0, "float"),
    ("ve_margin_laps", "Margin on a short fill", "laps", 1.0, "float"),
    ("pit_loss_s", "Pit lane loss", "s", 0.0, "float"),
    ("tyre_s", "Tyre change time", "s", 0.0, "float"),
    ("driver_s", "Driver change time", "s", 0.0, "float"),
    ("refuel_lps", "Refuel rate", "L/s", 0.0, "float"),
    ("clock_start_s", "Race start (in-game clock)", "h:mm", 0.0, "clock"),
    ("clock_speed", "Clock speed (x real time)", "x", 1.0, "float"),
    ("quali", "Qualifying conditions", "", "", "text"),
    ("quali_air", "Qualifying air", "C", 0.0, "float"),
    ("quali_track", "Qualifying track", "C", 0.0, "float"),
    ("race_temps", "Race temperatures", "", "", "text"),
]
SPEC = {s[0]: s for s in SETTINGS}
SRC_DEFAULT, SRC_GAME, SRC_MEASURED, SRC_PRACTICE, SRC_YOU, SRC_IMPORT, SRC_REFERENCE = (
    "default", "game", "measured", "practice", "you", "import", "reference")
SRC_LAP104, SRC_CAR = "104pct", "car"     # the layout's 104% lap time; the car's known tank
# a source never replaces one ranked above it: what you type beats tagged reference runs, which beat
# whatever the live practice session measures
RANK = {SRC_YOU: 3, SRC_IMPORT: 3, SRC_REFERENCE: 2}


def default_settings():
    s = {k: d for k, _l, _u, d, _k in SETTINGS}
    s["forecast"] = ["", "", "", "", ""]
    s["tyre_stock"] = {"Medium": 20, "Wet": 20}
    s["deg"] = {}                      # compound -> lap time trend through a stint, s/lap
    s["deg_src"] = {}
    s["drivers"] = []
    return s


@dataclass
class Stint:
    driver: str = ""
    tyre: str = ""
    corners: List[bool] = field(default_factory=lambda: [False] * 4)
    laps: Optional[float] = None          # planned racing laps
    fuel_ratio: Optional[float] = None    # L per % VE
    ve: Optional[float] = None            # VE taken (start VE), %
    locked: bool = False                  # completed: holds actual figures
    # actual figures, filled in live
    started_et: Optional[float] = None    # race time at pit exit (0 for the first stint)
    ended_et: Optional[float] = None      # race time at pit entry
    stop_s: Optional[float] = None        # actual loss of the stop before this stint
    stationary_s: Optional[float] = None  # time stood in the box before this stint
    fuel_start: Optional[float] = None    # litres at pit exit
    laps_done: Optional[int] = None       # racing laps completed (actual)
    auto: Dict[str, str] = field(default_factory=dict)   # field -> "detected" for values the tool set

    def racing(self):
        """Racing laps that count: the actual figure once the stint is finished, else the plan."""
        if self.locked and self.laps_done is not None:
            return float(self.laps_done)
        return self.laps

    def fuel_l(self, tank=0.0):
        stand_in = tank and self.fuel_start is not None and abs(self.fuel_start - tank / 2) < 0.005
        if self.fuel_start is not None and not stand_in:      # half a tank to the drop is LMU's stand-in
            return self.fuel_start
        if self.fuel_ratio and self.ve is not None:
            return self.fuel_ratio * self.ve
        return tank or None


@dataclass
class Lap:
    lap: int                    # race lap number (laps completed after the crossing)
    stint: int                  # 1-based
    time: Optional[float]       # s, None for an unknown time
    fuel: Optional[float]       # litres at the line
    ve: Optional[float]         # % at the line
    kind: str = ""              # "", "IN", "OUT", "OUT/IN"
    driver: str = ""
    counted: Optional[bool] = None   # None = automatic
    note: str = ""
    manual: bool = False
    excel: str = ""


@dataclass
class StintCalc:
    taken: int = 0
    fuel_l: Optional[float] = None
    limit: str = ""                 # "fuel" or "VE"
    target: Optional[float] = None  # per racing-or-distance lap of the limiting quantity
    target_unit: str = ""
    target_ve: Optional[float] = None    # VE per lap that makes the stint's VE last its laps, %
    burn_fuel: Optional[float] = None    # measured this stint
    burn_ve: Optional[float] = None
    laps_fuel: Optional[float] = None    # distance laps the energy allows
    laps_ve: Optional[float] = None
    avg_lap: Optional[float] = None      # measured this stint (counted laps)
    lap_used: Optional[float] = None     # lap time the plan uses for this stint
    pace_delta: Optional[float] = None
    stint_time: Optional[float] = None
    stop_s: Optional[float] = None       # planned loss of the stop before this stint
    start: Optional[float] = None
    end: Optional[float] = None
    left: Optional[float] = None
    weather: str = ""
    corner_laps: List[Optional[float]] = field(default_factory=lambda: [None] * 4)
    flags: List[str] = field(default_factory=list)
    inout: int = 0                       # in and out laps in this stint


@dataclass
class LapCalc:
    stint_lap: Optional[int] = None
    fuel_used: Optional[float] = None
    ve_used: Optional[float] = None
    counted: bool = False
    auto_counted: bool = False
    vs_target: Optional[float] = None     # use minus target of the limiting quantity, per lap
    vs_unit: str = ""
    laps_to_go: Optional[float] = None
    fuel_proj: Optional[float] = None    # laps over (+) or short (-) of the planned laps on fuel
    ve_proj: Optional[float] = None


@dataclass
class Live:
    """Where the engineered car is now, for the suggestion."""
    now: float                 # race time elapsed, s
    stint: int                 # 0-based index of the current stint
    racing_done: int           # racing laps completed in it
    frac: float                # fraction of the current lap done
    fuel: Optional[float]
    ve: Optional[float]
    in_lane: bool = False
    out_lap: bool = False      # the current lap is the out lap
    owed_s: float = 0.0        # time that penalties still to be served will cost


@dataclass
class Suggestion:
    laps: List[Optional[int]]          # racing laps per stint (index matches the plan, extras appended)
    ve: List[Optional[float]]          # suggested VE taken (short fill), None = keep
    n_stints: int
    covered: bool
    margin_s: float                    # finish time minus race duration at the last crossing
    note: str = ""
    lap_t: Optional[float] = None
    burn: str = ""


class Plan:
    def __init__(self):
        self.settings = default_settings()
        self.sources: Dict[str, str] = {}
        self.stints: List[Stint] = [Stint()]
        self.laps: List[Lap] = []
        self.track = ""
        self.layout = ""                   # the circuit layout as Race setup lists it (race_data)
        self.car = ""
        self.klass = ""
        self.created = time.strftime("%Y-%m-%d %H:%M")
        self.setup_current = ""
        self.setup_compared = ""
        self.stops: List[dict] = []        # own stops observed: stationary, fuel added, tyres, driver change
        self.penalties: List[dict] = []    # served: kind (DT, SG), stint (1-based), lap, stationary, lost, ticks
        self.path = None
        self.dirty = False

    # ------------------------------------------------------------------ settings
    def get(self, key):
        return self.settings.get(key, SPEC[key][3] if key in SPEC else None)

    def set_user(self, key, value):
        self.settings[key] = value
        self.sources[key] = SRC_YOU
        self.dirty = True

    def offer_deg(self, compound, value, source):
        """Lap time trend for a compound, under the same rules as offer."""
        deg = self.settings.setdefault("deg", {})
        src = self.settings.setdefault("deg_src", {})
        if value is None or RANK.get(src.get(compound), 0) > RANK.get(source, 0):
            return False
        value = round(float(value), 4)
        if deg.get(compound) == value and src.get(compound) == source:
            return False
        deg[compound], src[compound] = value, source
        self.dirty = True
        return True

    def offer(self, key, value, source):
        """Fill a setting from the game or a measurement unless the user has typed one."""
        if value is None:
            return False
        if RANK.get(self.sources.get(key), 0) > RANK.get(source, 0):
            return False
        if isinstance(value, float):
            value = round(value, 3)
        if self.settings.get(key) == value and self.sources.get(key) == source:
            return False
        self.settings[key] = value
        self.sources[key] = source
        self.dirty = True
        return True

    def reset_source(self, key):
        """Let the game or measurements fill this setting again."""
        self.sources.pop(key, None)
        self.dirty = True

    # ------------------------------------------------------------------ persistence
    def to_json(self):
        return {"version": 1, "track": self.track, "layout": self.layout, "car": self.car, "class": self.klass,
                "created": self.created,
                "settings": self.settings, "sources": self.sources,
                "stints": [asdict(s) for s in self.stints], "laps": [asdict(x) for x in self.laps],
                "setup_current": self.setup_current, "setup_compared": self.setup_compared, "stops": self.stops,
                "penalties": self.penalties}

    @classmethod
    def from_json(cls, j):
        p = cls()
        p.track, p.car, p.klass = j.get("track", ""), j.get("car", ""), j.get("class", "")
        p.layout = j.get("layout", "")
        p.created = j.get("created", p.created)
        p.settings.update(j.get("settings", {}))
        p.sources = dict(j.get("sources", {}))
        p.stints = [Stint(**s) for s in j.get("stints", [])] or [Stint()]
        p.laps = [Lap(**x) for x in j.get("laps", [])]
        p.setup_current, p.setup_compared = j.get("setup_current", ""), j.get("setup_compared", "")
        p.stops = list(j.get("stops", []))
        p.penalties = list(j.get("penalties", []))
        return p

    def save(self, path=None):
        path = path or self.path
        if not path:
            return None
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.to_json(), f, indent=1)
        os.replace(tmp, path)          # a crash mid-write never leaves a half file
        self.path = path
        self.dirty = False
        return path

    @classmethod
    def load(cls, path):
        with open(path) as f:
            p = cls.from_json(json.load(f))
        p.path = path
        return p

    def seeded_copy(self):
        """A new race carrying this one's settings, drivers and stint layout, without actuals or laps."""
        p = Plan()
        p.settings = json.loads(json.dumps(self.settings))
        p.sources = {k: v for k, v in self.sources.items() if v in (SRC_YOU, SRC_IMPORT)}
        p.stints = [Stint(driver=s.driver, tyre=s.tyre, corners=list(s.corners), laps=s.laps,
                          fuel_ratio=s.fuel_ratio, ve=s.ve) for s in self.stints] or [Stint()]
        p.track, p.car, p.klass, p.layout = self.track, self.car, self.klass, self.layout
        p.setup_current, p.setup_compared = self.setup_current, self.setup_compared
        return p

    # ------------------------------------------------------------------ penalties
    def pen_ticks(self):
        """How many of the game's count of the car's pit stops were penalties."""
        return sum(int(x.get("ticks") or 0) for x in self.penalties)

    def stop_was_penalty(self, i):
        """Stint i (0-based) began with a penalty, not a stop: join it to the one before. True if it did."""
        if not 0 < i < len(self.stints) or (self.stints[i].started_et is None and not self.stint_laps(i)):
            return False
        s, prev = self.stints[i], self.stints[i - 1]
        still = s.stationary_s or 0.0
        kind = "SG" if still >= 1.0 else "DT"
        # the game counts a stop-and-go as a stop but not a drive-through, and the lap log follows the game:
        # in a file that took drive-throughs for stops the laps are numbered that many stints behind
        started = sum(1 for k, x in enumerate(self.stints) if k == 0 or x.started_et is not None)
        dts = sum(1 for x in self.stints[1:i + 1] if x.stationary_s is not None and x.stationary_s < 1.0)
        behind = min(dts, max(0, started - max((x.stint for x in self.laps), default=started)))
        lap = None
        if kind == "SG" or not behind:
            j = i - behind                     # the lap log's 0-based number for this stint
            before, after = self.stint_laps(j - 1), self.stint_laps(j)
            if before:
                lap = before[-1].lap
                if before[-1].kind.endswith("IN"):
                    before[-1].kind, before[-1].note = before[-1].kind[:-2].rstrip("/"), before[-1].note or "penalty"
            if after and after[0].kind.startswith("OUT"):
                after[0].kind, after[0].note = after[0].kind[3:].lstrip("/"), after[0].note or "penalty"
            for x in self.laps:
                if x.stint > j:
                    x.stint -= 1
        else:
            same = self.stint_laps(i - 1)      # one stint already: only its in and out laps are wrong
            for x, y in zip(same, same[1:]):
                if x.kind == "IN" and y.kind == "OUT":
                    x.kind, y.kind, lap = "", "", x.lap
                    x.note, y.note = x.note or "penalty", y.note or "penalty"
                    break
        self.penalties.append({"kind": kind, "stint": i, "lost": s.stop_s, "lap": lap, "stationary": still,
                               "ticks": 1 if kind == "SG" else 0})
        for x in self.penalties[:-1]:
            if x.get("stint", 0) > i:
                x["stint"] -= 1
        self.stops = [x for x in self.stops if x.get("stint") != i + 1]
        for x in self.stops:
            if x.get("stint", 0) > i + 1:
                x["stint"] -= 1
        prev.locked, prev.ended_et = s.locked, s.ended_et
        del self.stints[i]
        for k, x in enumerate(self.stints):
            if x.locked:
                x.laps_done = sum(1 for y in self.stint_laps(k) if not y.kind)
        if not prev.locked:
            prev.laps_done = None
        self.dirty = True
        return True

    # ------------------------------------------------------------------ lap log
    def add_lap(self, lap: Lap):
        self.laps.append(lap)
        self.laps.sort(key=lambda x: x.lap)
        self.dirty = True

    def stint_laps(self, i):
        """Log rows of stint i (0-based)."""
        return [x for x in self.laps if x.stint == i + 1]

    def lap_calcs(self) -> List[LapCalc]:
        """Derived Laptimes columns for every log row, in log order."""
        slow = 1.0 + float(self.get("slow_pct") or 0) / 100.0
        med = {}
        for st in {x.stint for x in self.laps}:
            ts = [x.time for x in self.laps if x.stint == st and x.time and not x.kind]
            if ts:
                med[st] = median(ts)
        out = []
        count = {}
        prev = None
        for x in self.laps:
            c = LapCalc()
            racing = not x.kind and x.time is not None
            fuel, fuel_prev = self._real_fuel(x), self._real_fuel(prev)
            if not x.kind:                     # a lap with no time, an invalid one, was still driven
                count[x.stint] = count.get(x.stint, 0) + 1
                c.stint_lap = count[x.stint]
            same = prev is not None and prev.stint == x.stint and prev.lap == x.lap - 1
            if same and fuel is not None and fuel_prev is not None and fuel_prev - fuel >= 0:
                c.fuel_used = fuel_prev - fuel
            if same and x.ve is not None and prev.ve is not None and prev.ve - x.ve >= 0:
                c.ve_used = prev.ve - x.ve
            c.auto_counted = racing and x.stint in med and x.time <= med[x.stint] * slow
            c.counted = c.auto_counted if x.counted is None else (bool(x.counted) and x.time is not None)
            st = self.stints[x.stint - 1] if 0 < x.stint <= len(self.stints) else None
            if st is not None:
                fuel0 = st.fuel_l(self.get("tank_l"))
                dist_plan = (st.laps or 0) + self._inout(x.stint - 1)
                # the quantity that is closest to running out sets the target, as in the plan
                opts = []
                if c.fuel_used is not None and st.laps and fuel0:
                    t = fuel0 / dist_plan
                    opts.append((c.fuel_used / t, c.fuel_used - t, "L"))
                if c.ve_used is not None and st.laps and st.ve:
                    t = st.ve / dist_plan
                    opts.append((c.ve_used / t, c.ve_used - t, "%"))
                if opts:
                    _r, c.vs_target, c.vs_unit = max(opts)
                if st.laps and c.stint_lap is not None:
                    c.laps_to_go = st.laps - c.stint_lap
                if c.stint_lap and st.laps:
                    if fuel0 and fuel is not None and fuel0 - fuel > 0:
                        dist = self._dist_into(x)
                        c.fuel_proj = dist * fuel0 / (fuel0 - fuel) - (st.laps + self._inout(x.stint - 1))
                    if st.ve and x.ve is not None and st.ve - x.ve > 0:
                        dist = self._dist_into(x)
                        c.ve_proj = dist * st.ve / (st.ve - x.ve) - (st.laps + self._inout(x.stint - 1))
            out.append(c)
            prev = x
        return out

    def _real_fuel(self, x):
        """A lap's fuel, None when it is LMU's stand-in for another driver's car: half a tank to the drop."""
        if x is None or x.fuel is None:
            return None
        tank = self.get("tank_l") or 0.0
        return None if (tank and not x.manual and abs(x.fuel - tank / 2) < 0.005) else x.fuel

    def _dist_into(self, x):
        """Line crossings since the stint started (out lap included)."""
        return sum(1 for y in self.laps if y.stint == x.stint and y.lap <= x.lap)

    def _inout(self, i, n=None):
        n = len(self.stints) if n is None else n
        return (1 if i > 0 else 0) + (1 if i < n - 1 else 0)

    # ------------------------------------------------------------------ burns and lap times
    def burns(self, i, calcs=None):
        """Measured fuel and VE use per lap in stint i (racing laps, every one counts)."""
        calcs = self.lap_calcs() if calcs is None else calcs
        f = [c.fuel_used for x, c in zip(self.laps, calcs) if x.stint == i + 1 and not x.kind and c.fuel_used]
        v = [c.ve_used for x, c in zip(self.laps, calcs) if x.stint == i + 1 and not x.kind and c.ve_used]
        return (sum(f) / len(f) if f else None), (sum(v) / len(v) if v else None)

    def recent_burns(self, calcs=None, n=5):
        calcs = self.lap_calcs() if calcs is None else calcs
        rows = [(x, c) for x, c in zip(self.laps, calcs) if not x.kind]
        f = [c.fuel_used for _x, c in rows if c.fuel_used][-n:]
        v = [c.ve_used for _x, c in rows if c.ve_used][-n:]
        fpl = sum(f) / len(f) if f else (self.get("fuel_per_lap") or None)
        vpl = sum(v) / len(v) if v else (self.get("ve_per_lap") or None)
        return fpl, vpl, bool(f or v)

    def recent_lap(self, calcs=None, n=5):
        calcs = self.lap_calcs() if calcs is None else calcs
        t = [x.time for x, c in zip(self.laps, calcs) if c.counted][-n:]
        if t:
            return sum(t) / len(t)
        return self.get("start_lap_s") or None

    # ------------------------------------------------------------------ planner arithmetic
    def stop_time(self, i, fuel_l=None):
        """Planned loss of the stop before stint i (i >= 1): lane loss + longer of refuel and tyres + driver change."""
        if i <= 0:
            return 0.0
        s, prev = self.stints[i], self.stints[i - 1]
        fuel = fuel_l if fuel_l is not None else s.fuel_l(self.get("tank_l"))
        rate = self.get("refuel_lps") or 0
        refuel = (fuel / rate) if (rate > 0 and fuel) else 0.0
        tyres = self.get("tyre_s") if self.taken(i) > 0 else 0.0
        drv = self.get("driver_s") if (s.driver and prev.driver and s.driver != prev.driver) else 0.0
        return float(self.get("pit_loss_s") or 0) + max(refuel, tyres or 0.0) + (drv or 0.0)

    def taken(self, i):
        s = self.stints[i]
        if i == 0:
            return 4                           # every race starts on a fresh set
        if s.tyre and self.stints[i - 1].tyre and s.tyre != self.stints[i - 1].tyre:
            return 4                           # a change of compound is all four
        return sum(1 for c in s.corners if c)

    def forecast_at(self, t):
        dur = self.get("duration_s") or 0
        fc = self.settings.get("forecast") or []
        if dur <= 0 or not fc:
            return ""
        return fc[min(len(fc) - 1, max(0, int(t / (dur / len(fc)))))] or ""

    def compute(self):
        """Every Stints sheet column for every stint, plus the race summary."""
        calcs = self.lap_calcs()
        tank = self.get("tank_l") or 0.0
        dur = self.get("duration_s") or 0.0
        n = len(self.stints)
        rows: List[StintCalc] = []
        t_end = 0.0
        last_lap_used = None
        used_by_compound: Dict[str, int] = {}
        stock = self.settings.get("tyre_stock") or {}
        corner = [0.0] * 4
        fpl_any, vpl_any, _ = self.recent_burns(calcs)
        for i, s in enumerate(self.stints):
            r = StintCalc()
            r.inout = self._inout(i, n)
            r.taken = 4 if i == 0 else self.taken(i)
            r.fuel_l = s.fuel_l(tank)
            r.burn_fuel, r.burn_ve = self.burns(i, calcs)
            ts = [x.time for x, c in zip(self.laps, calcs) if x.stint == i + 1 and c.counted]
            r.avg_lap = sum(ts) / len(ts) if ts else None
            r.lap_used = r.avg_lap or last_lap_used or (self.get("start_lap_s") or None)
            if r.avg_lap:
                last_lap_used = r.avg_lap
            if i > 0 and r.avg_lap and rows[-1].avg_lap:
                r.pace_delta = rows[-1].avg_lap - r.avg_lap
            fb = r.burn_fuel or fpl_any
            vb = r.burn_ve or vpl_any
            if r.fuel_l and fb:
                r.laps_fuel = r.fuel_l / fb
            if s.ve and vb:
                r.laps_ve = s.ve / vb
            if r.laps_fuel is not None and (r.laps_ve is None or r.laps_fuel <= r.laps_ve):
                r.limit = "fuel"
            elif r.laps_ve is not None:
                r.limit = "VE"
            laps = s.racing()
            dist = (laps or 0) + r.inout
            if laps and s.ve:
                r.target_ve = s.ve / dist
            if laps:
                if r.limit == "VE" and s.ve:
                    r.target, r.target_unit = s.ve / dist, "%/lap"
                elif r.fuel_l:
                    r.target, r.target_unit = r.fuel_l / dist, "L/lap"
            if laps:
                r.stint_time = dist * r.lap_used if r.lap_used else None
                deg = (self.settings.get("deg") or {}).get(s.tyre)
                if r.stint_time and deg and not r.avg_lap:
                    # planned stint: each lap slower than the last by the compound's trend
                    r.stint_time += deg * dist * (dist - 1) / 2.0
                if r.stint_time:                        # penalties served in it lengthen the stint
                    r.stint_time += sum(x.get("lost") or 0.0 for x in self.penalties if x.get("stint") == i + 1)
                r.stop_s = self.stop_time(i) if i > 0 else 0.0
                if s.locked and s.started_et is not None and s.ended_et is not None:
                    r.start, r.end = s.started_et, s.ended_et
                    r.stint_time = r.end - r.start
                    if i > 0 and s.stop_s is not None:
                        r.stop_s = s.stop_s
                else:
                    r.start = (s.started_et if s.started_et is not None else t_end + (r.stop_s or 0.0))
                    r.end = r.start + (r.stint_time or 0.0)
                prev_end = t_end
                t_end = r.end
                r.left = max(0.0, dur - r.end) if dur else None
                r.weather = self.forecast_at(r.start)
            # tyres: each corner counts laps since it was last changed (compound change resets all)
            reset_all = i == 0 or (s.tyre and self.stints[i - 1].tyre and s.tyre != self.stints[i - 1].tyre) \
                or not self.stints[i - 1].tyre
            for w in range(4):
                if reset_all or s.corners[w]:
                    corner[w] = 0.0
                corner[w] += (laps or 0) + r.inout
                r.corner_laps[w] = corner[w] if laps else None
            if s.tyre:
                used_by_compound[s.tyre] = used_by_compound.get(s.tyre, 0) + r.taken
            # flags, as the workbook raises them, plus fuel and VE range
            f = r.flags
            if laps:
                if not s.driver and self.settings.get("drivers"):
                    f.append("NO DRIVER")
                if not s.tyre:
                    f.append("NO TYRE")
                if tank and r.fuel_l and r.fuel_l > tank + 0.05:
                    f.append("OVER CAP")
                if not r.fuel_l and not s.ve:
                    f.append("NO FUEL OR VE")
                live = not s.locked                    # a finished stint is history: no save calls
                if live and r.target and r.limit == "fuel" and r.burn_fuel and r.burn_fuel > r.target + 0.005:
                    f.append(f"SAVE {r.burn_fuel - r.target:.2f} L/LAP")
                if live and r.target and r.limit == "VE" and r.burn_ve and r.burn_ve > r.target + 0.005:
                    f.append(f"SAVE {r.burn_ve - r.target:.2f} %/LAP")
                cap = min(x for x in (r.laps_fuel, r.laps_ve) if x is not None) if (r.laps_fuel or r.laps_ve) else None
                if cap is not None and cap < dist - 0.05 and not s.locked:
                    f.append(f"{r.limit.upper()} SHORT {dist - cap:.1f} LAPS")
                if s.tyre:
                    wet_fc = "rain" in r.weather.lower() or "wet" in r.weather.lower()
                    if s.tyre.lower() == "wet" and r.weather and not wet_fc:
                        f.append("WET IN DRY")
                    elif s.tyre.lower() != "wet" and wet_fc:
                        f.append("SLICK IN RAIN")
                    if s.tyre in stock and used_by_compound[s.tyre] > int(stock[s.tyre] or 0):
                        f.append("NO TYRES LEFT")
                if dur and r.start is not None:
                    if i > 0 and prev_end >= dur:
                        f.append("AFTER FINISH")
                    elif r.end >= dur:
                        f.append("FINISH")
            rows.append(r)
        planned = [(s, r) for s, r in zip(self.stints, rows) if s.racing()]
        end = max((r.end for _s, r in planned if r.end is not None), default=0.0)
        summ = {
            "stints": len(planned), "stops": max(0, len(planned) - 1),
            "racing_laps": sum(s.racing() for s, _r in planned),
            "distance_laps": sum(s.racing() + r.inout for s, r in planned),
            "fuel_l": sum((r.fuel_l or 0) for s, r in planned[1:]),
            "stop_time": sum((r.stop_s or 0) for _s, r in planned),
            "race_time": end, "vs_duration": (end - dur) if dur else None,
            "coverage": ("" if not planned or not dur else ("COVERED" if end >= dur else "SHORT")),
            "flags": sum(1 for _s, r in planned if r.flags),
            "tyres_used": used_by_compound,
        }
        tally = []
        fair = self.get("fair_share") or 0
        names = list(self.settings.get("drivers") or [])
        for s in self.stints:
            if s.driver and s.driver not in names:
                names.append(s.driver)
        for d in names:
            mine = [(s, r) for s, r in planned if s.driver == d]
            laps = sum(s.racing() for s, _r in mine)
            drove = sum((r.stint_time or 0) for _s, r in mine)
            tally.append({"driver": d, "stints": len(mine), "laps": laps,
                          "pct": (drove / dur) if dur else 0.0, "time": drove,
                          "vs_fair": (laps - fair) if fair else None})
        summ["below_fair"] = sum(1 for t in tally if t["vs_fair"] is not None and t["vs_fair"] < 0)
        return rows, summ, tally, calcs

    # ------------------------------------------------------------------ the suggestion
    def suggest(self, live: Optional[Live] = None) -> Optional[Suggestion]:
        """Re-plan the stints that are not finished so the car covers the race with the fewest stops.

        Drivers, tyres, fuel ratio and VE taken stay as planned: only laps per stint and the
        number of stints change. The final stint also gets the smallest VE fill that reaches
        the flag with ve_margin_laps to spare, when that is below what is planned.
        """
        dur = self.get("duration_s") or 0.0
        calcs = self.lap_calcs()
        lap_t = self.recent_lap(calcs)
        fpl, vpl, measured = self.recent_burns(calcs)
        if dur <= 0 or not lap_t:
            return None
        if live is None:
            s0 = self.stints[0]
            live = Live(now=0.0, stint=0, racing_done=0, frac=0.0, fuel=s0.fuel_l(self.get("tank_l")), ve=s0.ve)
        cur = min(max(0, live.stint), len(self.stints) - 1)
        tank = self.get("tank_l") or 0.0
        margin = float(self.get("ve_margin_laps") or 0.0)

        def energy_laps(fuel, ve):
            caps = []
            if fpl and fuel:
                caps.append(fuel / fpl)
            if vpl and ve is not None:
                caps.append(ve / vpl)
            return min(caps) if caps else math.inf

        def stint_energy(j):
            s = self.stints[j] if j < len(self.stints) else self.stints[-1]
            ve = s.ve if s.ve is not None else (100.0 if vpl else None)
            fuel = (s.fuel_ratio * ve) if (s.fuel_ratio and ve is not None) else (tank or None)
            return energy_laps(fuel, ve)

        def stop_loss(j):
            if j < len(self.stints):
                return self.stop_time(j)
            k = len(self.stints) - 1
            return self.stop_time(k) if k > 0 else float(self.get("pit_loss_s") or 0)

        # line crossings still reachable on what is in the car now
        cap0 = energy_laps(live.fuel, live.ve)
        cap0 = math.floor(cap0 + live.frac) if math.isfinite(cap0) else 10 ** 6
        remaining = dur - live.now - live.owed_s
        if remaining <= 0:
            return None

        def need(n_after):
            """Line crossings from now to the flag when n_after stops are still to come."""
            losses = sum(stop_loss(cur + 1 + j) for j in range(n_after))
            return max(1, math.ceil((remaining - losses) / lap_t + live.frac))

        def planned_dist(j, last):
            s = self.stints[j] if j < len(self.stints) else None
            laps = s.laps if (s is not None and s.laps) else None
            if laps is None:
                return None
            return laps + (1 if j > 0 else 0) + (0 if last else 1)

        best = None
        for n_after in range(0, 40):
            total = need(n_after)
            caps = [cap0] + [math.floor(stint_energy(cur + 1 + j)) for j in range(n_after)]
            if sum(caps) < total:
                continue
            idx = list(range(cur, cur + 1 + n_after))
            # start from the plan, clipped to what the energy allows
            x = []
            for k, j in enumerate(idx):
                last = k == len(idx) - 1
                if k == 0:
                    done = live.racing_done + (1 if cur > 0 and not live.out_lap else 0)   # crossings so far
                    pd = planned_dist(j, last)
                    want = (pd - done) if pd is not None else caps[0]
                    x.append(max(1, min(caps[0], want)))
                else:
                    pd = planned_dist(j, last)
                    x.append(max(2, min(caps[k], pd if pd is not None else caps[k])))
            diff = total - sum(x)
            # too short: lengthen from the final stint backwards; too long: shorten the final stint
            for k in range(len(x) - 1, -1, -1):
                if diff <= 0:
                    break
                room = caps[k] - x[k]
                add = min(room, diff)
                x[k] += add
                diff -= add
            for k in range(len(x) - 1, -1, -1):
                if diff >= 0:
                    break
                floor_k = 1 if k == 0 else 2
                cut = min(x[k] - floor_k, -diff)
                x[k] -= cut
                diff += cut
            if diff != 0:
                continue
            # a final stint of under one racing lap: hand it laps from the stints before
            for k in range(len(x) - 2, -1, -1):
                if x[-1] >= 3:
                    break
                give = min(3 - x[-1], x[k] - (1 if k == 0 else 2), caps[-1] - x[-1])
                if give > 0:
                    x[k] -= give
                    x[-1] += give
            if n_after > 0 and x[-1] < 3:
                continue
            best = (n_after, x, total)
            break
        if best is None:
            return Suggestion([s.laps for s in self.stints], [None] * len(self.stints), len(self.stints),
                              False, 0.0, "cannot cover the race on the planned energy", lap_t)
        n_after, x, total = best
        n_st = cur + 1 + n_after
        laps: List[Optional[int]] = []
        ves: List[Optional[float]] = []
        for j in range(max(n_st, len(self.stints))):
            if j < cur:
                s = self.stints[j]
                laps.append(int(s.racing() or 0))
                ves.append(None)
                continue
            if j >= n_st:
                laps.append(None)            # stint no longer needed
                ves.append(None)
                continue
            k = j - cur
            last = j == n_st - 1
            inout = (1 if j > 0 else 0) + (0 if last else 1)
            if k == 0:
                done = live.racing_done + (1 if cur > 0 and not live.out_lap else 0)   # crossings so far
                laps.append(int(done + x[0] - inout))
            else:
                laps.append(int(x[k] - inout))
            ve_s = None
            if last and k > 0:
                s = self.stints[j] if j < len(self.stints) else self.stints[-1]
                planned_ve = s.ve if s.ve is not None else 100.0
                want_ve = (x[k] + margin) * vpl if vpl else None
                if want_ve is not None and s.fuel_ratio and fpl:
                    want_ve = max(want_ve, (x[k] + margin) * fpl / s.fuel_ratio)
                if want_ve is not None and want_ve < planned_ve - 0.5:
                    ve_s = float(min(100.0, math.ceil(want_ve)))
            ves.append(ve_s)
        finish = (total - live.frac) * lap_t + sum(stop_loss(cur + 1 + j) for j in range(n_after))
        old = sum(1 for s in self.stints if s.racing())
        note = []
        if n_st > old:
            note.append(f"{n_st - old} more stop{'s' if n_st - old > 1 else ''}")
        elif n_st < old:
            note.append(f"{old - n_st} stop{'s' if old - n_st > 1 else ''} fewer")
        burn = ("measured" if measured else "expected") + (f" {fpl:.2f} L/lap" if fpl else "") + \
            (f" {vpl:.2f} %/lap" if vpl else "")
        return Suggestion(laps, ves, n_st, True, finish - remaining, ", ".join(note), lap_t, burn)

    def apply_suggestion(self, sug: Suggestion, rows=None):
        """Take the suggested laps (and short fills) for the given stint indices, or all of them."""
        rows = range(len(sug.laps)) if rows is None else rows
        for j in sorted(rows):
            if j >= len(sug.laps):
                continue
            while j >= len(self.stints):
                last = self.stints[-1]
                self.stints.append(Stint(driver="", tyre=last.tyre, fuel_ratio=last.fuel_ratio, ve=last.ve))
            s = self.stints[j]
            if s.locked:
                continue
            if sug.laps[j] is None:
                s.laps = None
            else:
                s.laps = float(sug.laps[j])
            if sug.ve[j] is not None:
                s.ve = sug.ve[j]
        while len(self.stints) > 1 and self.stints[-1].laps is None and not self.stints[-1].locked \
                and self.stints[-1].started_et is None:
            self.stints.pop()
        self.dirty = True

    # ------------------------------------------------------------------ pit wall
    def box_lap(self, i):
        """Race lap on which stint i (0-based) is planned to come in (its in lap), or None."""
        s = self.stints[i] if 0 <= i < len(self.stints) else None
        if s is None or not s.laps or i == len(self.stints) - 1:
            return None
        start_lap = 0
        if i > 0:
            outs = [x.lap for x in self.laps if x.stint == i + 1 and x.kind.startswith("OUT")]
            ins = [x.lap for x in self.laps if x.stint == i and "IN" in x.kind]
            if outs:
                start_lap = outs[0] - 1
            elif ins:                          # it came in, whatever lap the plan had it stopping on
                start_lap = ins[-1]
            else:
                prev = self.box_lap(i - 1)
                if prev is None:
                    return None
                start_lap = prev
        return int(start_lap + (1 if i > 0 else 0) + s.laps + 1)


# ---------------------------------------------------------------------- stop observation

class StopObserver:
    """Watches the engineered car through its stops: stationary time, fuel and VE added,
    corners changed (tyre life jumps back up) and compound, and driver change.

    Each completed stop becomes a dict; Plan.stops keeps them and the planner settings
    (refuel rate, tyre change time, driver change time) are measured from them.
    """
    WEAR_JUMP = 0.02

    def __init__(self):
        self.reset()

    def reset(self):
        self.cur = None
        self.prev_lane = False
        self.last_et = None

    def update(self, et, me, own):
        """Returns a finished stop dict when the car leaves the pit lane, else None."""
        lane = me.in_lane
        done = None
        tel = own is not None and own.source == "telemetry"
        if lane and not self.prev_lane:
            self.cur = {"entry_et": et, "stationary": 0.0, "driver_in": me.driver,
                        "pen_in": getattr(me, "n_penalties", 0),
                        "fuel_in": own.fuel if tel else None, "ve_in": own.ve if tel else None,
                        "wear_in": list(own.tyre_wear) if (tel and own.tyre_wear) else None,
                        "compound_in": (own.compound_f, own.compound_r) if tel else None}
        elif lane and self.cur is not None and self.last_et is not None:
            if me.speed < 0.5:
                self.cur["stationary"] += max(0.0, et - self.last_et)
        if self.cur is not None and tel:
            # keep the lowest fuel seen before the refuel and the latest after it
            self.cur["fuel_out"], self.cur["ve_out"] = own.fuel, own.ve
            if own.tyre_wear:
                self.cur["wear_out"] = list(own.tyre_wear)
            self.cur["compound_out"] = (own.compound_f, own.compound_r)
        if not lane and self.prev_lane and self.cur is not None:
            c = self.cur
            c["exit_et"] = et
            c["driver_out"], c["pen_out"] = me.driver, getattr(me, "n_penalties", 0)
            c["fuel_est"] = bool(tel and getattr(own, "fuel_est", False))
            c["driver_change"] = bool(c["driver_in"] and me.driver and me.driver != c["driver_in"])
            if c.get("fuel_in") is not None and c.get("fuel_out") is not None:
                c["fuel_added"] = max(0.0, c["fuel_out"] - c["fuel_in"])
            wi, wo = c.get("wear_in"), c.get("wear_out")
            c["corners"] = [bool(wo[k] - wi[k] > self.WEAR_JUMP) for k in range(4)] if (wi and wo) else None
            cin, cout = c.get("compound_in"), c.get("compound_out")
            c["compound"] = (cout[0] or cout[1]) if cout else ""
            c["compound_changed"] = bool(cin and cout and cin != cout)
            done = {k: v for k, v in c.items() if not isinstance(v, tuple)}
            self.cur = None
        self.prev_lane = lane
        self.last_et = et
        return done


def penalty_kind(stop):
    """"DT", "SG" or "" (a real stop) for a finished StopObserver stop.

    Nothing may be done to the car while it serves a penalty. With nothing seen done, it was a drive-through
    if it never stood still, and a stop-and-go if the game's count of penalties owed went down, or the car
    stood for the ten seconds a stop-and-go takes and is known to have taken no energy."""
    ve0, ve1 = stop.get("ve_in"), stop.get("ve_out")
    known = ve0 is not None and ve1 is not None
    if (stop.get("fuel_added") or 0.0) > 0.5 or (known and ve1 > ve0 + 0.5) or any(stop.get("corners") or []) \
            or stop.get("compound_changed") or stop.get("driver_change"):
        return ""
    still = stop.get("stationary", 0.0)
    if still < 1.0:
        return "DT"
    if (stop.get("pen_out") or 0) < (stop.get("pen_in") or 0) or (known and 9.0 <= still <= 11.5):
        return "SG"
    return ""


def same_driver(planned, name):
    """The plan's short name ("Martin") for the driver the game calls by a full one ("martin hollywood")."""
    a, b = (planned or "").lower().split(), (name or "").lower().split()
    return bool(a and b) and (a == b or set(a) <= set(b) or set(b) <= set(a))


def race_clock(et, end_et, duration, green_et=None):
    """Seconds of racing done. The game's clock also counts the wait and formation lap before the green, so
    it is set back by the part of the session that is not race."""
    pre = (end_et - duration) if (duration and 0 < end_et < 100 * 3600) else -1.0
    if not 0.0 <= pre <= 900.0:
        pre = green_et or 0.0
    return max(0.0, et - pre)


def measured_stop_settings(stops, refuel_rate=None):
    """Refuel rate, tyre change and driver change times from the engineered car's own stops."""
    out = {}
    rates = [s["fuel_added"] / s["stationary"] for s in stops
             if s.get("fuel_added", 0) > 5 and s.get("stationary", 0) > 2 and not s.get("driver_change")
             and not s.get("fuel_est") and not any(s.get("corners") or [])]
    if rates:
        out["refuel_lps"] = median(rates)
    rate = out.get("refuel_lps") or refuel_rate

    def refuel_time(s):
        """Seconds of refuelling in a stop, None when it cannot be known (fuel went in, rate unknown)."""
        added = s.get("fuel_added") or 0.0
        if added <= 0.5:
            return 0.0
        return added / rate if rate else None
    # a component is only measurable when everything else in that stop is known
    tyre = [s["stationary"] for s in stops if any(s.get("corners") or []) and not s.get("driver_change")
            and s.get("stationary", 0) > 2 and refuel_time(s) is not None
            and refuel_time(s) < s["stationary"] - 1.0]
    if tyre:
        out["tyre_s"] = median(tyre)
    drv = []
    for s in stops:
        if s.get("driver_change") and s.get("stationary", 0) > 2:
            work = refuel_time(s)
            if work is None:
                continue
            if any(s.get("corners") or []):
                if not out.get("tyre_s"):
                    continue
                work = max(work, out["tyre_s"])
            if s["stationary"] - work > 1.0:
                drv.append(s["stationary"] - work)
    if drv:
        out["driver_s"] = median(drv)
    return out


# ---------------------------------------------------------------------- race files

def race_filename(track, duration_s, date=None):
    date = date or time.strftime("%Y-%m-%d")
    h = duration_s / 3600.0 if duration_s else 0
    length = (f"{h:.0f}h" if abs(h - round(h)) < 0.05 else f"{h:.1f}h") if h else "race"
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in (track or "track"))[:60]
    return f"{date}_{safe}_{length}.json"


def list_races(folder):
    try:
        names = [n for n in os.listdir(folder) if n.endswith(".json")]
    except OSError:
        return []
    paths = [os.path.join(folder, n) for n in names]
    return sorted(paths, key=os.path.getmtime, reverse=True)


def latest_for(folder, track, car=""):
    """Most recent race file for this track (and car, when given)."""
    for p in list_races(folder):
        try:
            with open(p) as f:
                j = json.load(f)
        except Exception:
            continue
        if j.get("track") == track and (not car or not j.get("car") or j.get("car") == car):
            return p
    return None


def unique_path(folder, name):
    path = os.path.join(folder, name)
    base, ext = os.path.splitext(path)
    k = 2
    while os.path.exists(path):
        path = f"{base}_{k}{ext}"
        k += 1
    return path


# ---------------------------------------------------------------------- formatting

def fmt_hms(t):
    if t is None:
        return "-"
    neg = t < 0
    t = abs(int(round(t)))
    return ("-" if neg else "") + f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}"


def fmt_lap(t):
    if not t or t <= 0:
        return "-"
    m, s = divmod(t, 60)
    return f"{int(m)}:{s:06.3f}"


def fmt_clock(t):
    t = int(round(t or 0)) % 86400
    return f"{t // 3600:02d}:{t % 3600 // 60:02d}"


def parse_time(text):
    """'1:52.345', '6:00:00', '95.2' or '13:30' to seconds; None when empty or not a time."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        parts = [float(p) for p in text.split(":")]
    except ValueError:
        return None
    v = 0.0
    for p in parts:
        v = v * 60 + p
    return v
