"""LMU's results XML (UserData/Log/Results): what every car did, lap by lap, written when a session ends.

Shared memory gives nothing about rivals' fuel, virtual energy or tyres. The results file does, for every car
and every lap: fuel and VE left as fractions of the tank, used this lap, wear on each tyre and the compounds.
Its event stream also holds what shared memory never shows: track-limit warnings and points, penalties with
the reason, contact between cars, damage reports and driver changes.

parse() reads one file. class_priors() turns many files into per-class consumption, wear and stint length,
per km so a race at one circuit can borrow from others, and per circuit where the circuit has been raced.
"""
import glob
import html
import os
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from statistics import median
from typing import Dict, List, Optional

from pitwall.game.sources import class_name

DEFAULT_DIR = r"D:\Steam\steamapps\common\Le Mans Ultimate\UserData\Log\Results"
SESSION_TAGS = {"Race": "R", "Qualify": "Q", "Practice1": "P", "Practice2": "P", "Practice3": "P",
                "Practice4": "P", "Warmup": "W"}
TYPE_NAMES = {"R": "Race", "Q": "Qualifying", "P": "Practice", "W": "Warm-up"}
WHEELS = ("fl", "fr", "rl", "rr")
REFILL = 0.04                 # fuel or VE fraction going up by more than this between laps = a refuel


@dataclass
class Lap:
    num: int
    et: float
    pos: int
    time: Optional[float]             # None when the game shows no time (lap not completed or deleted)
    s1: Optional[float] = None
    s2: Optional[float] = None
    s3: Optional[float] = None
    top_speed: float = 0.0
    fuel: Optional[float] = None      # fraction of the tank left at the end of the lap
    fuel_used: Optional[float] = None
    ve: Optional[float] = None        # fraction of virtual energy left
    ve_used: Optional[float] = None
    wear: tuple = ()                  # fraction of tread left, FL FR RL RR
    compound_f: str = ""
    compound_r: str = ""
    pit: bool = False                 # the lap the car came into the pits


@dataclass
class Entry:
    driver: str
    team: str
    vehicle: str
    car: str
    klass: str
    number: str
    is_player: bool
    position: int
    class_position: int
    finish_status: str
    best_lap: Optional[float]
    pitstops: int
    laps: List[Lap] = field(default_factory=list)
    drivers: List[str] = field(default_factory=list)   # everyone who drove it, from the driver changes

    def stints(self) -> List[dict]:
        """Stints split at a pit lap followed by a refuel (fuel or VE going up), so a stop for tyres only or a
        penalty does not end one. Each: first and last lap number, laps, and whether a refuel ended it (the
        last one does not)."""
        out, start = [], None
        prev = None
        for lp in self.laps:
            if start is None:
                start = lp.num
            if prev is not None and (prev.pit or lp.pit) and _refilled(prev, lp):
                out.append({"first": start, "last": prev.num, "laps": prev.num - start + 1, "ended_by_stop": True})
                start = lp.num
            prev = lp
        if prev is not None and start is not None:
            out.append({"first": start, "last": prev.num, "laps": prev.num - start + 1, "ended_by_stop": False})
        return out


@dataclass
class Event:
    et: float
    kind: str                 # contact, limits, penalty, served, damage, driver_change, chat, other
    text: str
    driver: str = ""
    other: str = ""
    value: Optional[float] = None    # contact: impact magnitude; limits: points; penalty: seconds
    detail: dict = field(default_factory=dict)


@dataclass
class Result:
    path: str
    venue: str
    course: str
    event: str
    track_len: float
    session: str              # R, Q, P or W
    start: str                # local time string from the file
    multiplayer: bool
    fuel_mult: float
    tyre_mult: float
    minutes: float
    entries: List[Entry]
    events: List[Event]

    @property
    def type_name(self):
        return TYPE_NAMES.get(self.session, "?")


def _f(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _refilled(a: Lap, b: Lap) -> bool:
    for x, y in ((a.fuel, b.fuel), (a.ve, b.ve)):
        if x is not None and y is not None and y > x + REFILL:
            return True
    return False


def _text(el, tag, default=""):
    c = el.find(tag)
    return (c.text or "").strip() if c is not None and c.text else default


_CONTACT = re.compile(r"^(?P<a>.+?)\((?P<ida>\d+)\) reported contact \((?P<mag>[\d.]+)\) with (?P<rest>.+)$")
_OTHER = re.compile(r"^another vehicle (?P<b>.+?)\((?P<idb>\d+)\)$")
_KV = re.compile(r'(\w+)="([^"]*)"')


def _event(el) -> Event:
    tag, et, txt = el.tag, _f(el.get("et"), 0.0), (el.text or "").strip()
    if tag == "Incident":
        m = _CONTACT.match(txt)
        if m:
            o = _OTHER.match(m["rest"])
            return Event(et, "contact", txt, m["a"], o["b"] if o else m["rest"], _f(m["mag"]))
        return Event(et, "contact", txt)
    if tag == "TrackLimits":
        return Event(et, "limits", txt, el.get("Driver", ""), value=_f(el.get("CurrentPoints")),
                     detail={"lap": int(_f(el.get("Lap"), 0)), "warning_points": _f(el.get("WarningPoints")),
                             "points": _f(el.get("CurrentPoints")), "resolution": el.get("Resolution", ""),
                             "id": el.get("ID", "")})
    if tag == "Penalty":
        if el.get("Driver"):
            return Event(et, "penalty", txt, el.get("Driver", ""), value=_f(el.get("Time")),
                         detail={"penalty": el.get("Penalty", ""), "reason": el.get("Reason", ""),
                                 "laps": el.get("Laps", "")})
        return Event(et, "served" if " served " in txt else "penalty", txt, txt.split(" served ")[0]
                     if " served " in txt else "")
    if tag == "Sector":
        m = re.match(r"^(.+?)\((\d+)\) reports (.+)$", txt)
        return Event(et, "damage", txt, m[1] if m else "", detail={"what": m[3]} if m else {})
    if tag == "DriverChange":
        kv = dict(_KV.findall(txt.replace("&quot;", '"')))
        return Event(et, "driver_change", txt, kv.get("New", ""), kv.get("Old", ""),
                     detail={"vehicle": kv.get("Vehicle", ""), "slot": txt.split()[0].split("=")[-1]})
    if tag == "ChatMessage":
        return Event(et, "chat", txt)
    return Event(et, "other", f"{tag}: {txt}")


def _lap(el) -> Lap:
    a = el.get
    wear = tuple(_f(a(f"tw{w}")) for w in WHEELS)
    fuel, fuel_used, ve, ve_used = _f(a("fuel")), _f(a("fuelUsed")), _f(a("ve")), _f(a("veUsed"))
    # Until the game has data for a car (the opening laps of remote cars, often up to their first stop) it
    # writes a placeholder: fuel 1.0 or the start load with exactly zero used. A real lap always uses some.
    if not fuel_used:
        fuel = fuel_used = None
    if not ve_used:
        ve = ve_used = None
    return Lap(num=int(_f(a("num"), 0)), et=_f(a("et"), 0.0), pos=int(_f(a("p"), 0)),
               time=_f(el.text if el.text and el.text.strip()[:1].isdigit() else None),
               s1=_f(a("s1")), s2=_f(a("s2")), s3=_f(a("s3")), top_speed=_f(a("topspeed"), 0.0),
               fuel=fuel, fuel_used=fuel_used, ve=ve, ve_used=ve_used,
               wear=wear if all(w is not None for w in wear) else (),
               compound_f=(a("fcompound") or "").split(",")[-1], compound_r=(a("rcompound") or "").split(",")[-1],
               pit=a("pit") == "1")


def parse(path) -> Optional[Result]:
    """One results file, or None when it cannot be read or holds no session."""
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return None
    rr = root.find("RaceResults")
    if rr is None:
        return None
    sess = None
    for tag in SESSION_TAGS:
        sess = rr.find(tag)
        if sess is not None:
            break
    if sess is None:
        return None
    entries = []
    for d in sess.findall("Driver"):
        laps = sorted((_lap(l) for l in d.findall("Lap")), key=lambda l: l.num)
        entries.append(Entry(
            driver=_text(d, "Name"), team=_text(d, "TeamName"), vehicle=_text(d, "VehName"), car=_text(d, "CarType"),
            klass=class_name(_text(d, "CarClass")), number=_text(d, "CarNumber"),
            is_player=_text(d, "isPlayer") == "1", position=int(_f(_text(d, "Position"), 0)),
            class_position=int(_f(_text(d, "ClassPosition"), 0)), finish_status=_text(d, "FinishStatus"),
            best_lap=_f(_text(d, "BestLapTime")), pitstops=int(_f(_text(d, "Pitstops"), 0)), laps=laps))
    stream = sess.find("Stream")
    events = [_event(e) for e in stream] if stream is not None else []
    for e in events:
        if e.kind == "driver_change":
            veh = e.detail.get("vehicle", "")
            for en in entries:
                if en.vehicle == veh:
                    for who in (e.other, e.driver):
                        if who and who not in en.drivers:
                            en.drivers.append(who)
    return Result(path=path, venue=_text(rr, "TrackVenue"), course=_text(rr, "TrackCourse"),
                  event=_text(rr, "TrackEvent"), track_len=_f(_text(rr, "TrackLength"), 0.0),
                  session=SESSION_TAGS.get(sess.tag, "?"), start=_text(sess, "TimeString") or _text(rr, "TimeString"),
                  multiplayer=_text(rr, "Setting") == "Multiplayer", fuel_mult=_f(_text(rr, "FuelMult"), 1.0),
                  tyre_mult=_f(_text(rr, "TireMult"), 1.0), minutes=_f(_text(sess, "Minutes"), 0.0),
                  entries=entries, events=events)


_CACHE: Dict[str, tuple] = {}


def load(path) -> Optional[Result]:
    """parse() with a cache keyed on the file's modification time."""
    try:
        mt = os.path.getmtime(path)
    except OSError:
        return None
    hit = _CACHE.get(path)
    if hit and hit[0] == mt:
        return hit[1]
    r = parse(path)
    _CACHE[path] = (mt, r)
    return r


def folder_from_telemetry(tel_dir) -> str:
    """The results folder next to LMU's telemetry folder (UserData/Telemetry -> UserData/Log/Results)."""
    return os.path.join(os.path.dirname(os.path.normpath(tel_dir or "")), "Log", "Results") if tel_dir else DEFAULT_DIR


def custom_teams(folder, now=None, hours=6.0) -> Dict[str, str]:
    """{driver: team} from the last few hours' results files, for custom teams: the live data calls each of
    them after its car model, and only these files hold the name its owner gave it."""
    out = {}
    now = time.time() if now is None else now
    for path in files(folder)[:4]:
        if now - os.path.getmtime(path) > hours * 3600:
            break
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        for block in re.findall(r"<Driver>(.*?)</Driver>", text, re.S):
            name, veh, team = (re.search(rf"<{k}>([^<]*)</{k}>", block) for k in ("Name", "VehName", "TeamName"))
            if name and veh and team and "custom team" in veh.group(1).lower() and team.group(1).strip():
                out.setdefault(html.unescape(name.group(1)), html.unescape(team.group(1)).split(" #")[0].strip())
    return out


def files(folder=DEFAULT_DIR) -> List[str]:
    return sorted(glob.glob(os.path.join(folder, "*.xml")), key=os.path.getmtime, reverse=True)


# ---------------------------------------------------------------------------------------------- priors
# The file rounds fuel, VE and wear to three decimals, so one lap's use flips between neighbouring values
# (0.027, 0.031, ...). The drop across a run of laps is exact to that rounding however long the run, so rates
# come from runs: consecutive laps with no pit lap and no refuel, counted from the end of the first one.
MIN_RUN = 3


def _runs(e: Entry):
    """Lists of consecutive laps with no pit lap and no refuel inside, the opening lap left out."""
    run = []
    for lp in e.laps[1:]:
        if run and (lp.num != run[-1].num + 1 or _refilled(run[-1], lp)):
            yield run
            run = []
        if lp.pit:
            if run:
                yield run
            run = []
            continue
        run.append(lp)
    if run:
        yield run


def _rate(run, get):
    a, b = get(run[0]), get(run[-1])
    n = run[-1].num - run[0].num
    if a is None or b is None or n < MIN_RUN or not (0.0 <= a - b):
        return None
    return (a - b) / n, n


def _wmedian(pairs):
    """Median of values weighted by laps."""
    if not pairs:
        return None
    pairs = sorted(pairs)
    half, acc = sum(w for _, w in pairs) / 2.0, 0.0
    for v, w in pairs:
        acc += w
        if acc >= half:
            return v
    return pairs[-1][0]


def _norm(t):
    return "".join(c for c in (t or "").lower() if c.isalnum())


def same_layout(r: Result, name: Optional[str], track_len: Optional[float]) -> bool:
    """The file is from this layout: the name matches its venue or its course (LMU's live track name can be
    either), and the length is within 2 %, so Bahrain Paddock is not taken for Bahrain GP, nor Sebring School
    for the full Sebring."""
    if not name or r is None:
        return False
    if _norm(name) not in (_norm(r.venue), _norm(r.course)):
        return False
    return not track_len or abs(r.track_len - track_len) <= 0.02 * track_len


def class_priors(results: List[Result], venue: Optional[str] = None,
                 track_len: Optional[float] = None) -> Dict[str, dict]:
    """Per class, from many sessions, rates per km so circuits can lend to each other:
      fuel_km, ve_km: fraction of the tank used per km, from this layout (venue or course name, and length
        within 2 %, see same_layout) when it has 20 laps or more, else from every circuit;
      wear_km: tread fraction lost per km, FL FR RL RR, the same way;
      stint_laps: median laps of race stints ended by a refuel, at this layout only (None elsewhere);
      lap_time: median green lap at this layout;
      laps, laps_here, sessions, n_stints: how much it rests on."""
    acc: Dict[str, dict] = {}
    keys = ["fuel", "ve"] + [f"w{i}" for i in range(4)]
    for r in results:
        if r is None or r.track_len <= 0:
            continue
        km = r.track_len / 1000.0
        here = same_layout(r, venue, track_len)
        for e in r.entries:
            a = acc.setdefault(e.klass, {"all": {k: [] for k in keys}, "here": {k: [] for k in keys},
                                         "stints": [], "times": [], "sessions": set(), "laps": 0, "laps_here": 0})
            a["sessions"].add(r.path)
            for run in _runs(e):
                got = {}
                if r.fuel_mult == 1.0:
                    got["fuel"] = _rate(run, lambda l: l.fuel)
                    got["ve"] = _rate(run, lambda l: l.ve)
                if r.tyre_mult == 1.0:
                    for i in range(4):
                        got[f"w{i}"] = _rate(run, lambda l, i=i: l.wear[i] if l.wear else None)
                for k, v in got.items():
                    if v and 0.0 < v[0] < 0.3:
                        a["all"][k].append((v[0] / km, v[1]))
                        if here:
                            a["here"][k].append((v[0] / km, v[1]))
                n = len(run)
                a["laps"] += n
                if here:
                    a["laps_here"] += n
                    a["times"] += [lp.time for lp in run if lp.time]
            if here and r.session == "R":
                a["stints"] += [st["laps"] for st in e.stints() if st["ended_by_stop"] and st["laps"] >= 3]
    out = {}
    for k, a in acc.items():
        def pick(key):
            here = a["here"][key]
            src = here if sum(w for _, w in here) >= 20 else a["all"][key]
            return _wmedian(src) if sum(w for _, w in src) >= 5 else None
        out[k] = {
            "fuel_km": pick("fuel"), "ve_km": pick("ve"), "wear_km": [pick(f"w{i}") for i in range(4)],
            "stint_laps": median(a["stints"]) if a["stints"] else None, "n_stints": len(a["stints"]),
            "lap_time": _clean_median(a["times"]),
            "laps": a["laps"], "laps_here": a["laps_here"], "sessions": len(a["sessions"]),
        }
    return out


def _clean_median(v):
    if len(v) < 5:
        return None
    m = median(v)
    v = [x for x in v if x < m * 1.07]
    return median(v) if v else m


def per_lap(prior: dict, track_len: float, reserve=0.015) -> dict:
    """A class prior at a circuit: fuel and VE per lap, the laps a full tank lasts (whichever of fuel and VE
    runs out first), and the stint length to expect (seen at this circuit, else what the tank allows)."""
    km = track_len / 1000.0
    fuel = prior["fuel_km"] * km if prior.get("fuel_km") else None
    ve = prior["ve_km"] * km if prior.get("ve_km") else None
    use = max([x for x in (fuel, ve) if x], default=None)
    tank = int((1.0 - reserve) / use) if use else None
    return {"fuel": fuel, "ve": ve, "limited_by": ("VE" if ve and fuel and ve > fuel else "fuel") if use else "",
            "tank_laps": tank, "stint_laps": prior.get("stint_laps") or tank,
            "stint_seen": bool(prior.get("stint_laps")),
            "wear": [w * km if w else None for w in prior.get("wear_km", [])]}


def priors_for(venue: str, track_len: float, folder=DEFAULT_DIR, limit=120) -> Dict[str, dict]:
    """Per-class per-lap priors for a session on this layout (track name and length), from the newest
    results files."""
    rs = [load(p) for p in files(folder)[:limit]]
    return {k: per_lap(v, track_len) for k, v in class_priors(rs, venue, track_len).items()}
