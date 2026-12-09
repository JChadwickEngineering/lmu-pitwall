"""The tool's own session recording: what LMU's telemetry files do not hold.

LMU records the car driven on this PC (lmu_files.py). The tool records, per session, into one
SQLite file in sessions/recorded/:
  - the whole field at 1 Hz (positions, gaps, pit state, stops) for race summaries;
  - every car's line crossings;
  - the engineered car's laps (time, fuel, VE, tyre life, driver, stint);
  - the engineered car's channels at 10 Hz when it is not the car driven on this PC (the engineer
    seat), since LMU's file for that car is on the driver's PC.

The file is committed every few seconds, so a crash loses at most that much.
"""
import datetime as dt
import math
import os
import sqlite3
import time
from typing import Dict, List, Optional

from pitwall.game import channels

FIELD_HZ = 1.0
OWN_HZ = 10.0
COMMIT_S = 5.0
OWN_KEYS = [k for k in channels.CHANNELS]
WHEELS = channels.WHEELS


def session_letter(session: int) -> str:
    """LMU mSession: 0 test day, 1-4 practice, 5-8 qualifying, 9 warm-up, 10-13 race."""
    if session >= 10:
        return "R"
    if session == 9:
        return "W"
    if session >= 5:
        return "Q"
    return "P"


def utc_stamp(t=None):
    return dt.datetime.fromtimestamp(time.time() if t is None else t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe(s):
    return "".join(c if c.isalnum() or c in "-_ " else "_" for c in (s or "session")).strip()


class SessionRecorder:
    def __init__(self, folder):
        self.folder = folder
        self.db: Optional[sqlite3.Connection] = None
        self.path = None
        self.key = None
        self.last_et = None
        self.t_field = self.t_own = -1e9
        self.t_commit = time.time()
        self.prev_laps: Dict[int, int] = {}
        self.drivers: Dict[int, tuple] = {}
        self.own_cols: List[str] = []
        self.enabled = True

    # ------------------------------------------------------------------ file handling
    def _open(self, snap):
        self.close()
        s = snap.session
        os.makedirs(self.folder, exist_ok=True)
        stamp = utc_stamp(snap.wall)
        name = f"{stamp.replace(':', '_')}_{_safe(s.track)}_{session_letter(s.session)}.sqlite"
        self.path = os.path.join(self.folder, name)
        self.db = sqlite3.connect(self.path)
        c = self.db
        c.execute("create table meta (key text primary key, value text)")
        c.execute("create table drivers (et real, id int, driver text, vehicle text, klass text, number text, team text)")
        c.execute("create table field (et real, id int, place int, laps int, dist real, lane int, pit_state int, "
                  "stops int, last real, best real, gap real, speed real, sector int, fuel real, x real, z real)")
        c.execute("create table crossings (et real, id int, lap int, time real, driver text, lane int, stops int, "
                  "place int, gap real)")
        c.execute("create table own_laps (et real, id int, lap int, time real, kind text, stint int, driver text, "
                  "fuel real, ve real, wear_fl real, wear_fr real, wear_rl real, wear_rr real, compound text, "
                  "track_t real)")
        self.own_cols = ["et", "id", "lap", "dist", "x", "z", "lateral", "edge"] + OWN_KEYS
        c.execute("create table own (" + ", ".join(f'"{k}" real' for k in self.own_cols) + ")")
        c.execute("create index field_et on field (et)")
        meta = {"version": "1", "track": s.track, "track_len": s.track_len, "session": s.session,
                "type": session_letter(s.session), "start_utc": stamp, "start_et": s.et, "start_wall": snap.wall,
                "end_et": s.end_et, "max_laps": s.max_laps}
        c.executemany("insert into meta values (?, ?)", [(k, str(v)) for k, v in meta.items()])
        c.commit()
        self.prev_laps, self.drivers = {}, {}
        self.t_field = self.t_own = -1e9

    def set_meta(self, key, value):
        if self.db is not None:
            self.db.execute("insert or replace into meta values (?, ?)", (key, str(value)))

    def close(self):
        if self.db is not None:
            try:
                if self.last_et is not None:
                    self.set_meta("last_et", self.last_et)
                self.db.commit()
                self.db.close()
            except Exception:
                pass
        self.db = None

    # ------------------------------------------------------------------ recording
    def update(self, snap, me=None, own=None, lap_events=()):
        """Call once per snapshot. me/own: the engineered car; lap_events: its LapEvents this tick."""
        if not self.enabled or snap is None:
            return
        s = snap.session
        key = (s.track, s.session)
        restarted = self.last_et is not None and s.et < self.last_et - 5.0
        if self.db is None or key != self.key or restarted:
            self.key = key
            self._open(snap)
        self.last_et = s.et
        c = self.db
        et = s.et
        if et - self.t_field >= 1.0 / FIELD_HZ:
            self.t_field = et
            rows = []
            for car in snap.cars:
                d = (car.driver, car.vehicle, car.klass, car.number, car.team)
                if self.drivers.get(car.id) != d:
                    self.drivers[car.id] = d
                    c.execute("insert into drivers values (?, ?, ?, ?, ?, ?, ?)", (et, car.id) + d)
                rows.append((et, car.id, car.place, car.laps, round(car.lap_dist, 1), int(car.in_lane), car.pit_state,
                             car.n_stops, car.last_lap, car.best_lap, round(car.gap_leader, 3), round(car.speed, 2),
                             car.sector, None if car.fuel_frac is None else round(car.fuel_frac, 4),
                             round(car.pos[0], 1), round(car.pos[1], 1)))
            c.executemany("insert into field values (" + ",".join("?" * 16) + ")", rows)
        for car in snap.cars:
            prev = self.prev_laps.get(car.id)
            if prev is not None and car.laps > prev:
                c.execute("insert into crossings values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                          (et, car.id, car.laps, car.last_lap if car.last_lap > 0 else None, car.driver,
                           int(car.in_lane), car.n_stops, car.place, round(car.gap_leader, 3)))
            self.prev_laps[car.id] = car.laps
        if me is not None:
            self.set_meta("car_id", me.id)
            self.set_meta("car", me.vehicle)
            self.set_meta("klass", me.klass)
            for ev in lap_events:
                wear = list(own.tyre_wear) if (own is not None and own.tyre_wear) else [None] * 4
                wear = [None if w is None else round(w * 100, 3) for w in (wear + [None] * 4)[:4]]
                c.execute("insert into own_laps values (" + ",".join("?" * 15) + ")",
                          (et, me.id, ev.lap, ev.time, ev.kind, ev.stint, ev.driver, ev.fuel, ev.ve, *wear,
                           (own.compound_f if own is not None else ""), s.track_temp))
            if own is not None and own.source == "telemetry" and not me.is_player and et - self.t_own >= 1.0 / OWN_HZ:
                self.t_own = et
                vals = [et, me.id, own.lap_number, round(me.lap_dist, 1), me.pos[0], me.pos[1],
                        round(getattr(me, "path_lat", 0.0), 2), round(getattr(me, "track_edge", 0.0), 2)]
                vals += [own.ch.get(k) for k in OWN_KEYS]
                vals = [None if (isinstance(v, float) and math.isnan(v)) else v for v in vals]
                c.execute("insert into own values (" + ",".join("?" * len(vals)) + ")", vals)
        if time.time() - self.t_commit > COMMIT_S:
            self.t_commit = time.time()
            self.set_meta("last_et", et)
            c.commit()


# ---------------------------------------------------------------------- reading a recording
def read_meta(path) -> dict:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return dict(db.execute("select key, value from meta").fetchall())
    finally:
        db.close()


def summarise(path) -> dict:
    """Summary in the same shape as lmu_files.LmuFile.summarise, for the engineered car."""
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        meta = dict(db.execute("select key, value from meta").fetchall())
        rows = db.execute("select et, lap, time, kind, stint, driver, fuel, ve, wear_fl, wear_fr, wear_rl, wear_rr, "
                          "compound, track_t from own_laps order by et").fetchall()
        n_own = db.execute("select count(*) from own").fetchone()[0]
        n_field = db.execute("select count(*) from field").fetchone()[0]
        last_et = db.execute("select max(et) from field").fetchone()[0]
    finally:
        db.close()
    laps = []
    prev = None
    for et, lap, t, kind, stint, driver, fuel, ve, *rest in rows:
        wear, compound, track_t = rest[:4], rest[4], rest[5]
        t0 = (prev[0] if prev else (et - t if t else et))
        k = {"OUT": "OUT", "IN": "IN", "OUT/IN": "OUT/IN"}.get(kind or "", "")
        valid = bool(t and t > 0 and not k)
        rec = {"n": int(lap), "t0": round(float(t0), 3), "t1": round(float(et), 3),
               "time": None if t is None else round(float(t), 3), "valid": valid, "kind": k, "run": int(stint or 1),
               "driver": driver or "", "compound": compound or "", "sectors": [None, None, None],
               "fuel0": prev[1] if prev else None, "ve0": prev[2] if prev else None,
               "fuel_used": None, "ve_used": None, "wear": wear, "wear_used": [None] * 4,
               "tyre_lcr": [[None] * 3 for _ in range(4)], "tyre_p": [None] * 4, "brake_t": [None] * 4,
               "track_t": track_t, "air_t": None, "rain": None, "dist_end": None}
        if prev:
            if prev[1] is not None and fuel is not None and 0 <= prev[1] - fuel:
                rec["fuel_used"] = round(prev[1] - fuel, 3)
            if prev[2] is not None and ve is not None and 0 <= prev[2] - ve:
                rec["ve_used"] = round(prev[2] - ve, 3)
            rec["wear_used"] = [round(a - b, 3) if (a is not None and b is not None and 0 <= a - b < 25) else None
                                for a, b in zip(prev[3], wear)]
        laps.append(rec)
        prev = (et, fuel, ve, wear)
    runs = []
    for x in laps:
        if not runs or runs[-1]["run"] != x["run"]:
            runs.append({"run": x["run"], "laps": [], "compound": x["compound"], "fuel0": x["fuel0"], "ve0": x["ve0"]})
        runs[-1]["laps"].append(x["n"])
    st = os.stat(path)
    return {
        "version": 5, "source": "tool", "path": path, "file": os.path.basename(path), "size": st.st_size,
        "mtime": int(st.st_mtime), "track": meta.get("track", ""), "layout": "", "type": meta.get("type", "?"),
        "type_name": {"P": "Practice", "Q": "Qualifying", "R": "Race", "W": "Warm-up"}.get(meta.get("type"), "?"),
        "start": meta.get("start_utc", ""), "car": meta.get("car", ""), "klass": meta.get("klass", ""),
        "driver": ", ".join(sorted({x["driver"] for x in laps if x["driver"]})), "weather": "",
        "session_time": "", "t_first": float(meta.get("start_et", 0) or 0), "t_last": float(last_et or 0),
        "start_wall": float(meta.get("start_wall", 0) or 0), "L": float(meta.get("track_len", 0) or 0),
        "origin": None, "sector_d": [], "laps": laps, "runs": runs, "setup": {}, "has_trace": n_own > 0, "has_field": n_field > 0,
    }


def own_trace(path, lap: dict, L: float, step=2.0):
    """Engineered car channels of one lap on a distance grid, from the 10 Hz engineer-seat recording."""
    import numpy as np
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        cur = db.execute("select * from own where et >= ? and et <= ? order by et", (lap["t0"] - 0.2, lap["t1"] + 0.2))
        cols = [d[0] for d in cur.description]
        rows = cur.fetchall()
        zs = dict(db.execute("select key, value from meta").fetchall()).get("z_sign")
    finally:
        db.close()
    if len(rows) < 20 or L <= 0:
        return None
    a = np.array([[np.nan if v is None else v for v in r] for r in rows], float)
    col = {k: i for i, k in enumerate(cols)}
    t, d = a[:, col["et"]], a[:, col["dist"]]
    if d[0] > L * 0.5:
        first = int(np.argmax(d < L * 0.5))
        t, d, a = t[first:], d[first:], a[first:]
    drop = np.where(np.diff(d) < -L * 0.5)[0]
    if len(drop):
        t, d, a = t[:drop[0] + 1], d[:drop[0] + 1], a[:drop[0] + 1]
    d = np.maximum.accumulate(d)
    keep = np.r_[True, np.diff(d) > 1e-3]
    t, d, a = t[keep], d[keep], a[keep]
    if len(t) < 20:
        return None
    ts = t                                  # sample times of the channel rows in a
    # the crossing is only seen at the next recorded tick: extend the lap to the line at both ends at the
    # speed of the first and last samples, and time the lap from the line rather than from that tick
    v0 = (d[1] - d[0]) / max(t[1] - t[0], 1e-3)
    v1 = (d[-1] - d[-2]) / max(t[-1] - t[-2], 1e-3)
    t_line = t[0] - d[0] / v0 if (v0 > 1.0 and d[0] < 200.0) else lap["t0"]
    t_end = t[-1] + (L - d[-1]) / v1 if (v1 > 1.0 and L - d[-1] < 200.0) else np.nan
    if not np.isnan(t_end) and L > d[-1]:
        t, d = np.r_[t, t_end], np.r_[d, L]
    if t_line < t[0] and d[0] > 0:
        t, d = np.r_[t_line, t], np.r_[0.0, d]
    grid = np.arange(0.0, L, step)
    tg = np.interp(grid, d, t, left=np.nan, right=np.nan)
    out = {"d": grid, "t": tg - t_line}
    for k in OWN_KEYS + ["x", "z", "lateral", "edge"]:
        if k not in col:
            continue                      # older recordings have no lateral or edge
        v = a[:, col[k]]
        ok = ~np.isnan(v)
        if ok.sum() >= 2:
            out[k] = np.interp(tg, ts[ok], v[ok])
    if "z" in out:                        # map y: world z, flipped if the track model found the world mirrored
        out["y"] = out.pop("z") * (-1.0 if zs in ("-1", -1) else 1.0)
    return out


def field_rows(path):
    """Everything needed for a race summary: drivers, 1 Hz field rows and crossings."""
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        meta = dict(db.execute("select key, value from meta").fetchall())
        drivers = db.execute("select et, id, driver, vehicle, klass, number, team from drivers order by et").fetchall()
        field = db.execute("select et, id, place, laps, dist, lane, pit_state, stops, gap from field order by et").fetchall()
        cross = db.execute("select et, id, lap, time, driver, lane, stops, place, gap from crossings order by et").fetchall()
    finally:
        db.close()
    return meta, drivers, field, cross
