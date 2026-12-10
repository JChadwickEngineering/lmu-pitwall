"""LMU's own telemetry recordings: UserData/Telemetry/<track>_<P|Q|R>_<UTC time>.duckdb.

LMU writes one DuckDB file per session for the car being driven on this PC (checked on game
files from Nov-Dec 2026):
  - one table per channel; sampled channels hold `value` (or value1..value4 per wheel) at the
    rate listed in `channelsList` (name, Hz, unit); events hold (ts, value) when they change;
  - every sampled channel starts with the recording, so sample i of an f Hz channel lines up
    with sample i*100/f of the 100 Hz `GPS Time` channel, which holds the session time;
  - `metadata` holds driver, track, car, class, weather and the full car setup (CarSetup, JSON);
  - Last Sector2 is cumulative (sector 1 + 2), Tyres Wear is percent left, Lap Dist is metres;
  - GPS Latitude/Longitude are the game's own projection of world position (10 Hz).

Files are always copied before they are opened, so the game's own file is never locked or touched.
"""
import json
import math
import os
import re
import shutil
from typing import Dict, List, Optional, Tuple

import numpy as np

try:
    import duckdb
except ImportError:                 # analysis of LMU files needs it; the live tool does not
    duckdb = None

WHEELS = ("FL", "FR", "RL", "RR")
DEFAULT_DIR = r"D:\Steam\steamapps\common\Le Mans Ultimate\UserData\Telemetry"
SUMMARY_VERSION = 5
GRID_STEP = 2.0                     # metres between points of a lap trace

TYPE_NAMES = {"P": "Practice", "Q": "Qualifying", "R": "Race", "W": "Warm-up"}
_NAME = re.compile(r"^(?P<track>.+)_(?P<type>[A-Z])_(?P<time>\d{4}-\d{2}-\d{2}T\d{2}_\d{2}_\d{2}Z)\.duckdb$")

# sampled channels for lap traces: our key -> (table, column, scale)
TRACE_CHANNELS = {
    "speed": ("Ground Speed", "value", 1.0),
    # the driver's pedals: the filtered channels carry the gearbox's throttle cut on every upshift
    "throttle": ("Throttle Pos Unfiltered", "value", 1.0),
    "brake": ("Brake Pos Unfiltered", "value", 1.0),
    "steer": ("Steering Pos", "value", 1.0),
    "clutch": ("Clutch Pos", "value", 1.0),
    "rpm": ("Engine RPM", "value", 1.0),
    "fuel": ("Fuel Level", "value", 1.0),
    "ve": ("Virtual Energy", "value", 1.0),
    "soc": ("SoC", "value", 1.0),
    "regen": ("Regen Rate", "value", 1.0),
    "lat_g": ("G Force Lat", "value", 1.0),
    "long_g": ("G Force Long", "value", 1.0),
    "ride_f": ("FrontRideHeight", "value", 1000.0),
    "ride_r": ("RearRideHeight", "value", 1000.0),
    "water": ("Engine Water Temp", "value", 1.0),
    "oil": ("Engine Oil Temp", "value", 1.0),
    "tc_active": ("TC", "value", 1.0),
    "lateral": ("Path Lateral", "value", 1.0),
    "edge": ("Track Edge", "value", 1.0),
}
for _i, _w in enumerate(WHEELS, 1):
    TRACE_CHANNELS[f"tyre_t_{_w}"] = ("TyresTempCentre", f"value{_i}", 1.0)
    TRACE_CHANNELS[f"tyre_p_{_w}"] = ("TyresPressure", f"value{_i}", 1.0)
    TRACE_CHANNELS[f"tyre_w_{_w}"] = ("Tyres Wear", f"value{_i}", 1.0)
    TRACE_CHANNELS[f"brake_t_{_w}"] = ("Brakes Temp", f"value{_i}", 1.0)
    TRACE_CHANNELS[f"brake_core_{_w}"] = ("Brakes Core Temp", f"value{_i}", 1.0)
    TRACE_CHANNELS[f"brake_thick_{_w}"] = ("Brake Thickness", f"value{_i}", 10.0)   # labelled %, reads as cm
    TRACE_CHANNELS[f"tyre_carcass_{_w}"] = ("TyresCarcassTemp", f"value{_i}", 1.0)
    TRACE_CHANNELS[f"tyre_rim_{_w}"] = ("TyresRimTemp", f"value{_i}", 1.0)
    TRACE_CHANNELS[f"wheel_v_{_w}"] = ("Wheel Speed", f"value{_i}", 3.6)              # m/s -> km/h
    TRACE_CHANNELS[f"susp_{_w}"] = ("Susp Pos", f"value{_i}", 1000.0)
    TRACE_CHANNELS[f"ride_{_w}"] = ("RideHeights", f"value{_i}", 1000.0)
TRACE_CHANNELS.update({
    "vert_g": ("G Force Vert", "value", 1.0),
    "steer_torque": ("Steering Shaft Torque", "value", 1.0),
    "third_f": ("Front3rdDeflection", "value", 1000.0),
    "third_r": ("Rear3rdDeflection", "value", 1000.0),
    "gap_next": ("Time Behind Next", "value", -1.0),        # the file holds it negative
})
TRACE_FALLBACK = {"Throttle Pos Unfiltered": "Throttle Pos", "Brake Pos Unfiltered": "Brake Pos"}
# event channels drawn as steps: our key -> (table, scale)
TRACE_EVENTS = {"gear": ("Gear", 1.0), "tc": ("TCLevel", 1.0), "abs": ("ABSLevel", 1.0),
                "abs_active": ("ABS", 1.0), "bias": ("Brake Bias Rear", -100.0)}


def available():
    return duckdb is not None


def parse_name(path) -> Optional[dict]:
    m = _NAME.match(os.path.basename(path))
    if not m:
        return None
    return {"track": m["track"], "type": m["type"], "start": m["time"].replace("_", ":")}


def find_files(folder=DEFAULT_DIR) -> List[str]:
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    return sorted(os.path.join(folder, n) for n in names if n.lower().endswith(".duckdb"))


def latlon_to_xy(lat, lon, origin):
    """Metres east/north of origin (equirectangular; fine over a circuit)."""
    lat0, lon0 = origin
    x = (np.asarray(lon, float) - lon0) * 111320.0 * math.cos(math.radians(lat0))
    y = (np.asarray(lat, float) - lat0) * 110540.0
    return x, y


def number_of(text):
    """'136 kPa' -> 136.0, '-2.20 deg' -> -2.2; other strings unchanged."""
    if not isinstance(text, str):
        return text
    m = re.match(r"^\s*(-?\d+(?:\.\d+)?)\s*(kPa|deg|cm|mm|kgf|N/mm|L)?\s*$", text)
    return float(m.group(1)) if m else text.strip()


class LmuFile:
    """One LMU telemetry file, opened from a private copy."""

    def __init__(self, path, cache_dir):
        if duckdb is None:
            raise RuntimeError("duckdb is not installed: pip install duckdb")
        self.path = path
        os.makedirs(cache_dir, exist_ok=True)
        st = os.stat(path)
        self.copy = os.path.join(cache_dir, f"{st.st_size}_{int(st.st_mtime)}_{os.path.basename(path)}")
        if not os.path.exists(self.copy):
            tmp = self.copy + ".part"
            shutil.copyfile(path, tmp)
            os.replace(tmp, self.copy)
        self.con = duckdb.connect(self.copy, read_only=True)
        self.tables = {r[0] for r in self.con.execute("select table_name from duckdb_tables()").fetchall()}
        self.freq = {name: float(hz) for name, hz, _u in self.con.execute("select * from channelsList").fetchall()}
        self._gps = None
        self._cache = {}

    def close(self):
        try:
            self.con.close()
        except Exception:
            pass

    # ------------------------------------------------------------------ raw access
    def meta(self) -> dict:
        return dict(self.con.execute("select * from metadata").fetchall())

    def setup(self) -> dict:
        """Every setup parameter: key -> {"caption", "value" (as shown in game), "available"}."""
        try:
            raw = json.loads(self.meta().get("CarSetup") or "{}")
        except Exception:
            return {}
        out = {}
        for k, v in raw.items():
            if isinstance(v, dict) and "stringValue" in v:
                out[k] = {"caption": (v.get("caption") or "").strip(), "value": str(v.get("stringValue")).strip(),
                          "index": v.get("value"), "available": bool(v.get("available", True))}
        return out

    def gps_time(self):
        if self._gps is None:
            self._gps = self.con.execute('select value from "GPS Time"').fetchnumpy()["value"].astype(float)
        return self._gps

    def channel(self, table, column="value") -> Tuple[np.ndarray, np.ndarray]:
        """(time, values) of a sampled channel; empty arrays if the channel is missing."""
        key = (table, column)
        if key in self._cache:
            return self._cache[key]
        if table not in self.tables or table not in self.freq:
            out = (np.zeros(0), np.zeros(0))
        else:
            v = self.con.execute(f'select "{column}" from "{table}"').fetchnumpy()[column].astype(float)
            gps = self.gps_time()
            step = 100.0 / self.freq[table] if self.freq[table] > 0 else 1.0
            idx = np.minimum((np.arange(len(v)) * step).round().astype(int), len(gps) - 1)
            out = (gps[idx] if len(gps) else np.arange(len(v)) / max(self.freq[table], 1.0), v)
        self._cache[key] = out
        return out

    def event(self, table) -> Tuple[np.ndarray, np.ndarray]:
        """(ts, value) of an event table (value1 for per-wheel events)."""
        if table not in self.tables:
            return np.zeros(0), np.zeros(0)
        cols = [c[0] for c in self.con.execute(f'describe "{table}"').fetchall()]
        vcol = "value" if "value" in cols else cols[1]
        rows = self.con.execute(f'select ts, "{vcol}"::double from "{table}" order by ts').fetchall()
        if not rows:
            return np.zeros(0), np.zeros(0)
        a = np.array(rows, float)
        return a[:, 0], a[:, 1]

    def span(self):
        g = self.gps_time()
        return (float(g[0]), float(g[-1])) if len(g) else (0.0, 0.0)

    # ------------------------------------------------------------------ summary
    def summarise(self) -> dict:
        meta = self.meta()
        name = parse_name(self.path) or {}
        setup = self.setup()
        t_first, t_last = self.span()
        lap_ts, lap_n = self.event("Lap")
        lt_ts, lt_v = self.event("Lap Time")
        s1_ts, s1_v = self.event("Last Sector1")
        s2_ts, s2_v = self.event("Last Sector2")
        pits = self._pit_intervals()
        fuel = self.channel("Fuel Level")
        ve = self.channel("Virtual Energy")
        if not (len(ve[1]) and np.nanmax(ve[1]) > 0):
            ve = (np.zeros(0), np.zeros(0))          # no virtual energy on this car
        wear = [self.channel("Tyres Wear", f"value{i}") for i in range(1, 5)]
        press = [self.channel("TyresPressure", f"value{i}") for i in range(1, 5)]
        tl = [self.channel("TyresTempLeft", f"value{i}") for i in range(1, 5)]
        tc = [self.channel("TyresTempCentre", f"value{i}") for i in range(1, 5)]
        tr = [self.channel("TyresTempRight", f"value{i}") for i in range(1, 5)]
        brk = [self.channel("Brakes Temp", f"value{i}") for i in range(1, 5)]
        track_t = self.channel("Track Temperature")
        air_t = self.channel("Ambient Temperature")
        rain = self.channel("Rain")
        ldist = self.channel("Lap Dist")
        comp_names = self._compound_names(setup)
        cp_ts, cp_v = self.event("TyresCompound")

        def at(ch, t):
            tt, vv = ch
            if len(tt) == 0:
                return None
            return float(np.interp(t, tt, vv))

        def mean(ch, t0, t1):
            tt, vv = ch
            if len(tt) == 0:
                return None
            i0, i1 = np.searchsorted(tt, t0), np.searchsorted(tt, t1)
            return float(np.mean(vv[i0:i1])) if i1 > i0 else None

        def ev_at(ts, vals, t, tol=0.5):
            """Value of an event channel as of time t: events are only written when the value changes."""
            if len(ts) == 0:
                return None
            i = np.searchsorted(ts, t + tol, side="right") - 1
            return float(vals[i]) if i >= 0 else None

        laps = []
        run = 1
        starts = list(zip(lap_ts, lap_n))
        for j, (t0, n) in enumerate(starts):
            end_known = j + 1 < len(starts)
            t1 = starts[j + 1][0] if end_known else t_last
            if t1 - t0 < 5:
                continue
            in_pit_start = any(a - 0.5 <= t0 <= b + 0.5 for a, b in pits)
            left_pit = in_pit_start or any(t0 < b < t1 for a, b in pits)
            entered = any(t0 + 1.0 < a < t1 for a, b in pits)
            kind = "OUT" if (left_pit or j == 0) else ""
            if entered:
                kind = "OUT/IN" if kind == "OUT" else "IN"
            if not end_known:
                kind = (kind + " " if kind else "") + "PART"
            lap_time = ev_at(lt_ts, lt_v, t1) if end_known else None
            valid = bool(end_known and lap_time and lap_time > 0 and not kind)
            time = lap_time if (lap_time and lap_time > 0) else (t1 - t0 if end_known else None)
            s1 = ev_at(s1_ts, s1_v, t1) if end_known else None
            s2c = ev_at(s2_ts, s2_v, t1) if end_known else None
            sec = [None, None, None]
            if s1 and s1 > 0 and s2c and s2c > s1 and time:
                sec = [s1, s2c - s1, time - s2c]
            f0, f1 = at(fuel, t0 + 0.3), at(fuel, t1 - 0.3)
            v0, v1 = at(ve, t0 + 0.3), at(ve, t1 - 0.3)
            w0 = [at(w, t0 + 0.3) for w in wear]
            w1 = [at(w, t1 - 0.3) for w in wear]
            ci = None
            if len(cp_ts):
                ci = float(cp_v[max(0, np.searchsorted(cp_ts, t0 + 1.0) - 1)])
            lmax = None
            if end_known and len(ldist[0]):
                a, b = np.searchsorted(ldist[0], t0 + 2), np.searchsorted(ldist[0], t1 - 0.2)
                lmax = float(np.max(ldist[1][a:b])) if b > a else None
            if kind.startswith("OUT") and laps:
                run += 1
            laps.append({
                "n": int(n), "t0": round(float(t0), 3), "t1": round(float(t1), 3),
                "time": None if time is None else round(float(time), 3), "valid": valid, "kind": kind,
                "run": run, "driver": meta.get("DriverName", ""),
                "compound": comp_names.get(int(ci), f"Compound {int(ci)}") if ci is not None else "",
                "sectors": [None if s is None else round(float(s), 3) for s in sec],
                "fuel0": _r(f0), "fuel_used": _r(f0 - f1) if (f0 is not None and f1 is not None and f0 - f1 >= 0) else None,
                "ve0": _r(v0), "ve_used": _r(v0 - v1) if (v0 is not None and v1 is not None and v0 - v1 >= 0) else None,
                "wear": [_r(x) for x in w1],
                "wear_used": [_r(a - b) if (a is not None and b is not None and 0 <= a - b < 25) else None
                              for a, b in zip(w0, w1)],
                "tyre_lcr": [[_r(mean(tl[i], t0, t1)), _r(mean(tc[i], t0, t1)), _r(mean(tr[i], t0, t1))] for i in range(4)],
                "tyre_p": [_r(mean(p, t0, t1)) for p in press],
                "brake_t": [_r(mean(b, t0, t1)) for b in brk],
                "track_t": _r(mean(track_t, t0, t1)), "air_t": _r(mean(air_t, t0, t1)),
                "rain": _r(mean(rain, t0, t1)), "dist_end": _r(lmax),
            })
        runs = []
        for x in laps:
            if not runs or runs[-1]["run"] != x["run"]:
                runs.append({"run": x["run"], "laps": [], "compound": x["compound"], "fuel0": x["fuel0"], "ve0": x["ve0"]})
            runs[-1]["laps"].append(x["n"])
        dists = [x["dist_end"] for x in laps if x["valid"] and x["dist_end"]]
        L = float(np.median(dists)) if dists else (float(np.max(ldist[1])) if len(ldist[1]) else 0.0)
        # sector lines: lap distance where Current Sector changes inside a valid lap, median over laps
        cs_ts, cs_v = self.event("Current Sector")
        by_val: Dict[int, list] = {}
        if len(cs_ts) and len(ldist[0]):
            for x in laps:
                if not x["valid"]:
                    continue
                for t, v in zip(cs_ts, cs_v):
                    if x["t0"] + 1 < t < x["t1"] - 1:
                        by_val.setdefault(int(v), []).append(float(np.interp(t, ldist[0], ldist[1])))
        sector_d = sorted(round(float(np.median(v)), 1) for v in by_val.values()
                          if v and 50 < np.median(v) < L - 50)
        lat, lon = self.channel("GPS Latitude"), self.channel("GPS Longitude")
        origin = None
        if len(lat[1]):
            ok = (np.abs(lat[1]) > 1e-6) | (np.abs(lon[1]) > 1e-6)
            if ok.any():
                origin = [round(float(np.median(lat[1][ok])), 2), round(float(np.median(lon[1][ok])), 2)]
        st = os.stat(self.path)
        return {
            "version": SUMMARY_VERSION, "source": "lmu", "path": self.path, "file": os.path.basename(self.path),
            "size": st.st_size, "mtime": int(st.st_mtime),
            "track": meta.get("TrackName") or name.get("track", ""), "layout": meta.get("TrackLayout", ""),
            "type": name.get("type") or (meta.get("SessionType", "?")[:1].upper()),
            "type_name": meta.get("SessionType") or TYPE_NAMES.get(name.get("type", ""), "?"),
            "start": name.get("start") or meta.get("RecordingTime", ""),
            "car": meta.get("CarName", ""), "klass": meta.get("CarClass", ""), "driver": meta.get("DriverName", ""),
            "recorded_by": meta.get("RecordedBy", ""),
            "weather": meta.get("WeatherConditions", ""), "session_time": meta.get("SessionTime", ""),
            "t_first": t_first, "t_last": t_last, "L": round(L, 1), "origin": origin, "sector_d": sector_d,
            "laps": laps, "runs": runs, "setup": setup, "has_trace": True, "has_field": False,
        }

    def _pit_intervals(self):
        """[(start, end)] times in the pit lane, from the In Pits flag (the pit limiter is no guide:
        drivers use it on formation laps)."""
        ts, v = self.event("In Pits")
        return _intervals(ts, v > 0, self.span()[1])

    @staticmethod
    def _compound_names(setup):
        out = {}
        for key in ("VM_FRONT_TIRE_COMPOUND", "VM_REAR_TIRE_COMPOUND"):
            s = setup.get(key)
            if s and s.get("index") is not None:
                out.setdefault(int(s["index"]), s["value"])
        return out

    # ------------------------------------------------------------------ lap traces
    def lap_trace(self, lap: dict, L: float, origin=None) -> Optional[dict]:
        """Every trace channel of one lap on a fixed distance grid (GRID_STEP m)."""
        t0, t1 = lap["t0"], lap["t1"]
        td, dd = self.channel("Lap Dist")
        if len(td) == 0 or L <= 0:
            return None
        i0, i1 = np.searchsorted(td, t0 - 0.05), np.searchsorted(td, t1 + 0.05)
        t, d = td[i0:i1], dd[i0:i1].copy()
        if len(t) < 20:
            return None
        # Lap Dist resets at the line; samples just before the reset still read the old lap's end
        first = int(np.argmax(d < L * 0.5)) if (d[0] > L * 0.5) else 0
        t, d = t[first:], d[first:]
        last = len(d)
        drop = np.where(np.diff(d) < -L * 0.5)[0]
        if len(drop):
            last = drop[0] + 1
        t, d = t[:last], np.maximum.accumulate(d[:last])
        if len(t) < 20:
            return None
        grid = np.arange(0.0, L, GRID_STEP)
        keep = np.r_[True, np.diff(d) > 1e-3]
        t, d = t[keep], d[keep]
        tg = np.interp(grid, d, t, left=np.nan, right=np.nan)
        out = {"d": grid, "t": tg - t0}
        for key, (table, col, scale) in TRACE_CHANNELS.items():
            if table not in self.tables and table in TRACE_FALLBACK:
                table = TRACE_FALLBACK[table]
            ct, cv = self.channel(table, col)
            if len(ct):
                out[key] = np.interp(tg, ct, cv) * scale
        for key, (table, scale) in TRACE_EVENTS.items():
            et, ev = self.event(table)
            if len(et):
                k = np.clip(np.searchsorted(et, tg, side="right") - 1, 0, len(et) - 1)
                vals = ev[k].astype(float)
                if key == "gear" and "speed" in out:
                    # the gearbox passes through neutral on every shift: hold the last gear while moving
                    moving = out["speed"] > 30.0
                    for i in range(1, len(vals)):
                        if vals[i] == 0 and moving[i]:
                            vals[i] = vals[i - 1]
                out[key] = (100.0 + vals * scale) if key == "bias" else vals * scale
        if "speed" in out:                     # wheel slip from each wheel's surface speed against the car's
            v = np.maximum(out["speed"], 1.0)
            for w in WHEELS:
                wv = out.pop(f"wheel_v_{w}", None)
                if wv is not None:
                    out[f"slip_{w}"] = np.where(out["speed"] > 20.0, (wv - v) / v * 100.0, np.nan)
        lat, lon = self.channel("GPS Latitude"), self.channel("GPS Longitude")
        if len(lat[0]) and origin:
            la = np.interp(tg, lat[0], lat[1])
            lo = np.interp(tg, lon[0], lon[1])
            out["x"], out["y"] = latlon_to_xy(la, lo, origin)
        return out


def _intervals(ts, on, t_end):
    out, start = [], None
    for t, o in zip(ts, on):
        if o and start is None:
            start = t
        elif not o and start is not None:
            out.append((float(start), float(t)))
            start = None
    if start is not None:
        out.append((float(start), float(t_end)))
    return out


def _r(v, n=3):
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else round(float(v), n)


# ---------------------------------------------------------------------- setup -> Car setup sheet
# Car setup tab labels (panel title, row label, occurrence) -> LMU setup key; {w} is the wheel
WHEEL_MAP = [("Compound", "WM_COMPOUND-W_{w}"), ("Pressure", "WM_PRESSURE-W_{w}"), ("Camber", "WM_CAMBER-W_{w}"),
             ("Brake disc", "WM_BRAKEDISC-W_{w}"), ("Spring rate", "WM_SPRING-W_{w}"),
             ("Tender spring", "WM_TENDERSPRING-W_{w}"), ("Packers", "WM_PACKERS-W_{w}"),
             ("Ride height", "WM_RIDEHEIGHT-W_{w}"), ("Spring rubber", "WM_SRUBBER-W_{w}"),
             ("Slow bump", "WM_SLOWBUMP-W_{w}"), ("Slow rebound", "WM_SLOWREBOUND-W_{w}"),
             ("Fast bump", "WM_FASTBUMP-W_{w}"), ("Fast rebound", "WM_FASTREBOUND-W_{w}")]
PANEL_MAP = {
    "ENGINE": [("Virtual Energy", "VM_VIRTUAL_ENERGY"), ("Fuel Ratio", "VM_FUEL_LEVEL"),
               ("Rev limiter", "VM_REV_LIMITER"), ("Engine mixture", "VM_ENGINE_MIXTURE"),
               ("Water radiator cover", "VM_WATER_RADIATOR"), ("Oil radiator cover", "VM_OIL_RADIATOR")],
    "BRAKES": [("Brake bias", "VM_BRAKE_BALANCE"), ("Brake migration", "VM_BRAKE_MIGRATION"),
               ("Max pedal force", "VM_BRAKE_PRESSURE"), ("Front brake duct blanking", "VM_BRAKE_DUCTS"),
               ("Rear brake duct blanking", "VM_BRAKE_DUCTS_REAR"), ("ABS", "VM_ANTILOCKBRAKESYSTEMMAP")],
    "FRONT AXLE": [("Toe-in", "VM_FRONT_TOEIN"), ("Caster", "VM_LEFT_CASTER"), ("Anti-roll bar", "VM_FRONT_ANTISWAY"),
                   ("Wheel track", "VM_FRONT_WHEEL_TRACK"), ("Wheel range (lock)", "VM_STEER_LOCK"),
                   ("Diffuser", "VM_FRONT_WING")],
    "REAR AXLE": [("Toe-in", "VM_REAR_TOEIN"), ("Anti-roll bar", "VM_REAR_ANTISWAY"),
                  ("Wheel track", "VM_REAR_WHEEL_TRACK"), ("Wing", "VM_REAR_WING")],
    "ELECTRONICS": [("Onboard TC", "VM_TRACTIONCONTROLMAP"), ("TC Power Cut", "VM_TRACTIONCONTROLPOWERCUTMAP"),
                    ("TC Slip Angle", "VM_TRACTIONCONTROLSLIPANGLEMAP"), ("Regen level", "VM_REGEN_LEVEL"),
                    ("Electric motor map", "VM_ELECTRIC_MOTOR_MAP")],
    "WEIGHT": [("Vertical", "VM_WEIGHT_VERTICAL"), ("Lateral", "VM_WEIGHT_LATERAL"),
               ("Weight distribution", "VM_WEIGHT_DISTRIB")],
    "DIFFERENTIAL & GEARING": [("Power", "VM_DIFF_POWER"), ("Coast", "VM_DIFF_COAST"), ("Preload", "VM_DIFF_PRELOAD"),
                               ("Front Power", "VM_FRONT_DIFF_POWER"), ("Front Coast", "VM_FRONT_DIFF_COAST"),
                               ("Front Preload", "VM_FRONT_DIFF_PRELOAD"), ("Ratio set", "VM_RATIO_SET")],
    "ADVANCED CHASSIS": [(f"Chassis adjustment {i}", f"VM_CHASSIS_ADJ_{i:02d}") for i in range(4)],
}


def setup_to_sheet(setup: dict, layout, laps: Optional[List[dict]] = None) -> Dict[str, object]:
    """Fill Car setup cells ({cell: value}) from an LMU setup, plus tyre readings from clean laps."""
    out = {}
    clean = [x for x in (laps or []) if x.get("valid")]
    for panel in layout:
        for sec in panel:
            title = sec["title"]
            wheel = next((w for w in WHEELS if f"({w})" in title), None)
            rows = [r for r in sec["rows"] if "cell" in r]
            if wheel:
                wi = WHEELS.index(wheel)
                seen = {}
                for r in rows:
                    n = seen.get(r["label"], 0)
                    seen[r["label"]] = n + 1
                    if n == 0:
                        key = dict(WHEEL_MAP).get(r["label"])
                        if key:
                            v = setup.get(key.format(w=wheel))
                            if v:
                                out[r["cell"]] = number_of(v["value"])
                    elif clean:            # the READINGS block: averages over clean laps
                        if r["label"] == "Pressure":
                            p = [x["tyre_p"][wi] for x in clean if x["tyre_p"][wi]]
                            if p:
                                out[r["cell"]] = round(sum(p) / len(p), 1)
                        elif r["label"] == "Brake disc":
                            b = [x["brake_t"][wi] for x in clean if x.get("brake_t") and x["brake_t"][wi]]
                            if b:
                                out[r["cell"]] = round(sum(b) / len(b))
                    if r["label"].startswith("Temps") and clean:
                        lcr = [x["tyre_lcr"][wi] for x in clean if all(x["tyre_lcr"][wi])]
                        if lcr:
                            avg = [sum(v[j] for v in lcr) / len(lcr) for j in range(3)]
                            # outside is the left of a left wheel and the right of a right wheel
                            o, m, i = (avg[0], avg[1], avg[2]) if wheel in ("FL", "RL") else (avg[2], avg[1], avg[0])
                            out[r["cell"]] = f"{o:.0f} / {m:.0f} / {i:.0f}"
            else:
                pm = dict(PANEL_MAP.get(title, []))
                for r in rows:
                    key = pm.get(r["label"])
                    if key and setup.get(key):
                        out[r["cell"]] = number_of(setup[key]["value"])
                    elif r["label"] == "VE laps (game)":
                        v = setup.get("VM_VIRTUAL_ENERGY", {}).get("value", "")
                        m = re.search(r"\(([\d.]+) laps\)", v)
                        if m:
                            out[r["cell"]] = float(m.group(1))
    return out


def setup_label(key, entry):
    """Readable name for an LMU setup key: caption if the game gives one, else the key tidied."""
    if entry.get("caption"):
        return entry["caption"].title()
    k = key.replace("VM_", "").replace("WM_", "")
    m = re.match(r"(.+)-W_(FL|FR|RL|RR)$", k)
    if m:
        k = f"{m.group(2)} {m.group(1)}"
    return k.replace("_", " ").title().replace("Fl ", "FL ").replace("Fr ", "FR ").replace("Rl ", "RL ").replace("Rr ", "RR ")
