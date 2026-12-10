"""Records the engineered car's live telemetry as a .duckdb file laid out like LMU's own.

LMU only writes a telemetry file for the car driven on this PC. When the engineered car is driven by
somebody else, this writes one for it: the same tables, names and units (see lmu_files.py), so that the
Analysis workspace reads it like any other. It goes to a working folder as the session runs, written out every
few seconds (a crash loses at most that), and is moved to the telemetry folder when the session ends.

Two differences from LMU's files: channels are sampled at 20 Hz, about as fast as the app sees them, and
channels the game does not send for another driver's car are left out instead of stored as zeros.

All of the file work is done by a background thread, so the window never waits for the disk.
"""
import datetime as dt
import math
import os
import queue
import shutil
import threading
import time
from typing import Dict, List, Optional

import numpy as np

from pitwall.game.channels import WHEELS
from pitwall.game.recorder import session_letter

try:
    import duckdb
except ImportError:                 # recording is off without it; the rest of the live tool is not affected
    duckdb = None

HZ = 20                             # sampled channels; a divisor of GPS_HZ
GPS_HZ = 100                        # LMU's GPS Time rate, which every other channel is lined up with
FLUSH_S = 5.0                       # how often the rows seen so far are handed to the writer
MIN_S = 30.0                        # shorter recordings are thrown away
GONE_S = 10.0                       # the car away for this long ends the recording (one read can just fail)
# the game's map projection: lat 60, lon 0 at the world's origin, on a sphere of the Earth's polar radius
M_PER_DEG = math.radians(1.0) * 6356752.0

# table -> ((channel key per column), scale from the live unit to LMU's, unit)
SAMPLED = {
    "Ground Speed": (("speed",), 1.0, "km/h"),
    "Throttle Pos": (("throttle",), 1.0, "%"),
    "Throttle Pos Unfiltered": (("throttle",), 1.0, "%"),
    "Brake Pos": (("brake",), 1.0, "%"),
    "Brake Pos Unfiltered": (("brake",), 1.0, "%"),
    "Steering Pos": (("steer",), 1.0, "%"),
    "Clutch Pos": (("clutch",), 1.0, "%"),
    "Engine RPM": (("rpm",), 1.0, "RPM"),
    "Fuel Level": (("fuel",), 1.0, "l"),
    "Virtual Energy": (("ve",), 1.0, "%"),
    "SoC": (("soc",), 1.0, "%"),
    "Regen Rate": (("regen",), 1.0, "kW"),
    "G Force Lat": (("lat_g",), 1.0, "G"),
    "G Force Long": (("long_g",), 1.0, "G"),
    "G Force Vert": (("vert_g",), 1.0, "G"),
    "FrontRideHeight": (("ride_f",), 0.001, "m"),
    "RearRideHeight": (("ride_r",), 0.001, "m"),
    "Front3rdDeflection": (("third_f",), 0.001, "m"),
    "Rear3rdDeflection": (("third_r",), 0.001, "m"),
    "Engine Water Temp": (("water",), 1.0, "C"),
    "Engine Oil Temp": (("oil",), 1.0, "C"),
    "Steering Shaft Torque": (("steer_torque",), 1.0, "Nm"),
    "TC": (("tc_active",), 1.0, ""),
    "TyresTempLeft": (tuple(f"tyre_l_{w}" for w in WHEELS), 1.0, "C"),
    "TyresTempCentre": (tuple(f"tyre_t_{w}" for w in WHEELS), 1.0, "C"),
    "TyresTempRight": (tuple(f"tyre_r_{w}" for w in WHEELS), 1.0, "C"),
    "TyresCarcassTemp": (tuple(f"tyre_carcass_{w}" for w in WHEELS), 1.0, "C"),
    "TyresPressure": (tuple(f"tyre_p_{w}" for w in WHEELS), 1.0, "kPa"),
    "Tyres Wear": (tuple(f"tyre_w_{w}" for w in WHEELS), 1.0, "%"),
    "Brakes Temp": (tuple(f"brake_t_{w}" for w in WHEELS), 1.0, "C"),
    "Susp Pos": (tuple(f"susp_{w}" for w in WHEELS), 0.001, "m"),
    "RideHeights": (tuple(f"ride_{w}" for w in WHEELS), 0.001, "m"),
    "GPS Latitude": (("@lat",), 1.0, "deg"),
    "GPS Longitude": (("@lon",), 1.0, "deg"),
}
SCORED = {                          # from the timing data, which the game refreshes five times a second
    "Lap Dist": (("@dist",), 1.0, "m"),
    "Path Lateral": (("@lateral",), 1.0, "m"),
    "Track Edge": (("@edge",), 1.0, "m"),
    "Track Temperature": (("@track_t",), 1.0, "C"),
    "Ambient Temperature": (("@air_t",), 1.0, "C"),
    "Rain": (("@rain",), 1.0, "%"),
}
TABLES = {**SAMPLED, **SCORED}
STEPPED = {"TC"}                    # held between samples, not drawn as a slope
# kept even when they never move; anything else that stays at one value all session was never sent
KEEP = {"Ground Speed", "Throttle Pos", "Throttle Pos Unfiltered", "Brake Pos", "Brake Pos Unfiltered",
        "GPS Latitude", "GPS Longitude", "Fuel Level", "Virtual Energy", *SCORED}
# event table -> (SQL type, unit)
EVENTS = {"Lap": ("USMALLINT", ""), "Lap Time": ("FLOAT", "s"), "Last Sector1": ("FLOAT", "s"),
          "Last Sector2": ("FLOAT", "s"), "Current Sector": ("UTINYINT", ""), "In Pits": ("UTINYINT", ""),
          "Gear": ("TINYINT", ""), "TCLevel": ("UTINYINT", ""), "ABSLevel": ("UTINYINT", ""),
          "ABS": ("BOOLEAN", ""), "Brake Bias Rear": ("FLOAT", ""), "Finish Status": ("UTINYINT", ""),
          "Yellow Flag State": ("UTINYINT", "")}
TYPES = {"P": "Practice", "Q": "Qualifying", "R": "Race", "W": "Warm-up"}
CLASSES = {"Hypercar": "Hyper", "LMGT3": "GT3"}        # the app's names -> the ones in LMU's files


def available():
    return duckdb is not None


def _safe(s):
    return "".join(c if c.isalnum() or c in "-. " else " " for c in (s or "")).strip() or "session"


def _num(v):
    return float("nan") if v is None else float(v)


# ---------------------------------------------------------------------- the file, on the writer's thread
class _File:
    """One recording being written. Sampled channels go onto a fixed time grid from the first sample."""

    def __init__(self, path, meta: dict, L: float):
        self.path, self.L = path, L
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.con = duckdb.connect(path)
        c = self.con
        c.execute("create table metadata (key varchar, value varchar)")
        c.executemany("insert into metadata values (?, ?)", [(k, str(v)) for k, v in meta.items()])
        c.execute("create table channelsList (channelName varchar, frequency integer, unit varchar)")
        c.execute("create table eventsList (eventName varchar, unit varchar)")
        c.execute('create table "GPS Time" (value double)')
        c.execute("insert into channelsList values ('GPS Time', ?, 's')", [GPS_HZ])
        for name, (typ, unit) in EVENTS.items():
            c.execute(f'create table "{name}" (ts double, value {typ})')
            c.execute("insert into eventsList values (?, ?)", [name, unit])
        self.made = set()                      # sampled tables created so far
        self.t0: Optional[float] = None
        self.n = 0                             # grid samples written
        self.tel: List[tuple] = []             # (et, {key: value}) not yet wholly on the grid
        self.sco: List[tuple] = []

    @staticmethod
    def _cols(keys):
        return ["value"] if len(keys) == 1 else [f"value{i}" for i in range(1, len(keys) + 1)]

    def write(self, tel, sco, events, final=False):
        self.tel += tel
        self.sco += sco
        c, made, n = self.con, set(self.made), self.n
        c.execute("begin")
        try:
            for name, ts, v in events:
                c.execute(f'insert into "{name}" values (?, ?)', [ts, v])
            self._grid(final)
            c.execute("commit")
        except Exception:
            c.execute("rollback")
            self.made, self.n = made, n
            raise

    def _grid(self, final):
        if not self.tel or not self.sco:
            return
        if self.t0 is None:
            self.t0 = max(self.tel[0][0], self.sco[0][0])
        end = self.tel[-1][0] if final else min(self.tel[-1][0], self.sco[-1][0])
        n_new = int(math.floor((end - self.t0) * HZ + 1e-6)) + 1 - self.n
        if n_new <= 0:
            return
        g = self.t0 + np.arange(self.n, self.n + n_new) / HZ
        k = GPS_HZ // HZ
        fine = self.t0 + np.arange(self.n * k, (self.n + n_new) * k) / GPS_HZ
        self.con.execute('insert into "GPS Time" select unnest(?::double[])', [fine.tolist()])
        for rows, tables in ((self.tel, SAMPLED), (self.sco, SCORED)):
            t = np.array([r[0] for r in rows])
            for name, (keys, scale, unit) in tables.items():
                cols = [np.array([_num(r[1].get(key)) for r in rows]) for key in keys]
                if name not in self.made and all(np.isnan(v).all() for v in cols):
                    continue
                self._append(name, keys, unit, [self._at(g, t, v, name) * scale for v in cols], n_new)
        self.n += n_new
        for attr in ("tel", "sco"):            # keep the sample before the next grid point, to slope from
            rows = getattr(self, attr)
            i = int(np.searchsorted([r[0] for r in rows], g[-1], side="right"))
            setattr(self, attr, rows[max(0, i - 1):])

    def _at(self, g, t, v, name):
        ok = ~np.isnan(v)
        if not ok.any():
            return np.full(len(g), np.nan)
        t, v = t[ok], v[ok]
        if name in STEPPED:
            return v[np.clip(np.searchsorted(t, g, side="right") - 1, 0, len(v) - 1)]
        if name == "Lap Dist" and self.L > 0:  # runs on over the line, where it drops to zero
            return np.mod(np.interp(g, t, np.unwrap(v, period=self.L)), self.L)
        return np.interp(g, t, v)

    def _append(self, name, keys, unit, cols, n_new):
        c, names = self.con, self._cols(keys)
        if name not in self.made:
            typ = "BOOLEAN" if name == "TC" else ("DOUBLE" if name.startswith("GPS") else "FLOAT")
            c.execute(f'create table "{name}" (' + ", ".join(f"{x} {typ}" for x in names) + ")")
            c.execute("insert into channelsList values (?, ?, ?)", [name, HZ, unit])
            self.made.add(name)
            if self.n:                         # a channel that starts late lines up with the rest
                nothing = "false" if typ == "BOOLEAN" else "'nan'::float"
                c.execute(f'insert into "{name}" select ' + ", ".join([nothing] * len(names)) + " from range(?)",
                          [self.n])
        if name == "TC":
            cols = [np.nan_to_num(x) > 0.5 for x in cols]
        c.execute(f'insert into "{name}" select ' + ", ".join("unnest(?)" for _ in names), [x.tolist() for x in cols])

    def close(self):
        tidy(self.con)
        self.con.close()


def tidy(con):
    """Drop channels that never moved (the game does not send them for another driver's car) and empty events."""
    have = {r[0] for r in con.execute("select table_name from duckdb_tables()").fetchall()}
    for name, (keys, _s, _u) in TABLES.items():
        if name not in have or name in KEEP:
            continue
        spans = [con.execute(f'select min("{x}"::float), max("{x}"::float) from "{name}" where not isnan("{x}"::float)').fetchone()
                 for x in _File._cols(keys)]
        if all(lo is None or lo == hi for lo, hi in spans):
            con.execute(f'drop table "{name}"')
            con.execute("delete from channelsList where channelName = ?", [name])
    for name in EVENTS:
        if name in have and not con.execute(f'select count(*) from "{name}"').fetchone()[0]:
            con.execute(f'drop table "{name}"')
            con.execute("delete from eventsList where eventName = ?", [name])
    con.execute("checkpoint")


def worth_keeping(con):
    try:
        n = con.execute('select count(*) from "Ground Speed"').fetchone()[0]
        top = con.execute('select max(value) from "Ground Speed"').fetchone()[0]
    except Exception:
        return False
    return n >= MIN_S * HZ and (top or 0) > 40.0


# ---------------------------------------------------------------------- the recorder, on the window's thread
class TelemetryWriter:
    """update() once per snapshot. Records while the engineered car is another driver's and the game sends its
    telemetry; LMU itself records the car driven on this PC."""

    def __init__(self, work_dir, save_dir, fallback_dir, venue=None, recover=True):
        """work_dir: where a file is kept while it is written. save_dir(): the telemetry folder, asked for when a
        file is done. fallback_dir: used if that folder is missing. venue(track): LMU's name for the place."""
        self.work_dir, self.save_dir, self.fallback_dir = work_dir, save_dir, fallback_dir
        self.venue = venue or (lambda track: track)
        self.enabled = available()
        self.recording = False
        self.messages: "queue.Queue[str]" = queue.Queue()     # for the window to show
        self.saved: "queue.Queue[str]" = queue.Queue()        # paths of finished files, for the library
        self._q: "queue.Queue" = queue.Queue()
        self._key = None
        self._reset()
        self._th = None
        if self.enabled:
            self._th = threading.Thread(target=self._run, daemon=True)
            self._th.start()
            if recover:
                self._q.put(("recover",))

    def _reset(self):
        self._tel, self._sco, self._events = [], [], []
        self._last: Dict[str, object] = {}
        self._t_flush = 0.0
        self._et = None
        self._gone = None
        self._sco_et = -1e9
        self._lap = None
        self._due = None                                      # a lap done whose time is still to come
        self._drivers: List[str] = []

    # ------------------------------------------------------------------ live
    def update(self, snap, me=None, own=None):
        if not self.enabled:
            return
        if snap is None or me is None or own is None or own.source != "telemetry" or me.is_player:
            if self.recording and (snap is None or me is None or me.is_player):
                if self._gone is None:
                    self._gone = time.monotonic()
                elif time.monotonic() - self._gone > GONE_S:
                    self.finish()
            return
        self._gone = None
        s = snap.session
        key = (s.track, s.session, me.id, me.vehicle)
        if self.recording and (key != self._key or (self._et is not None and own.et < self._et - 5.0)):
            self.finish()
        if not self.recording:
            self._start(snap, me, own, key)
        if self._et is not None and own.et <= self._et:
            return                                            # no new telemetry since the last look
        self._et = own.et
        if me.driver and me.driver not in self._drivers:
            self._drivers.append(me.driver)
        ch = dict(own.ch)
        for w, v in zip(WHEELS, own.tyre_t or []):
            ch[f"tyre_l_{w}"], ch[f"tyre_r_{w}"] = v[0], v[2]
        x, z = getattr(own, "pos", None) or me.pos
        ch["@lat"] = 60.0 + z / M_PER_DEG
        ch["@lon"] = x / (M_PER_DEG * 0.5)                    # cos 60
        self._tel.append((own.et, ch))
        if not self._sco or s.et > self._sco_et:
            self._sco_et = s.et
            self._sco.append((s.et, {"@dist": me.lap_dist, "@lateral": me.path_lat, "@edge": me.track_edge,
                                     "@track_t": s.track_temp, "@air_t": s.ambient_temp, "@rain": s.rain * 100.0}))
        self._laps(s, me, own)
        ev = self._event
        ev("Current Sector", s.et, {1: 1, 2: 2, 3: 0}.get(me.sector, 1))
        ev("In Pits", s.et, int(me.in_lane or me.in_garage))
        ev("Finish Status", s.et, int(me.finish_status))
        ev("Yellow Flag State", s.et, int(any(s.sector_flags)))
        for name, k in (("Gear", "gear"), ("TCLevel", "tc"), ("ABSLevel", "abs")):
            if ch.get(k) is not None:
                ev(name, own.et, int(ch[k]))
        if ch.get("abs_active") is not None:
            ev("ABS", own.et, bool(ch["abs_active"]))
        if ch.get("bias") is not None:
            ev("Brake Bias Rear", own.et, round(1.0 - ch["bias"] / 100.0, 4))
        if time.monotonic() - self._t_flush > FLUSH_S:
            self._flush()

    def is_recording(self, car, session=None):
        """Whether this car is the one being recorded (in this session, if given)."""
        return self.recording and (car.id, car.vehicle) == self._key[2:] and (
            session is None or (session.track, session.session) == self._key[:2])

    @property
    def driver(self):
        return self._drivers[-1] if self._drivers else ""

    def _event(self, name, et, v):
        if self._last.get(name) != v:
            self._last[name] = v
            self._events.append((name, float(et), v))

    def _laps(self, s, me, own):
        n = max(0, own.lap_number - 1)                        # LMU's files count the laps done
        start = own.lap_start_et
        if me.finish_status and me.laps > n:                  # should the telemetry's count lag at the flag
            n, start = me.laps, me.lap_start_et or s.et
        if self._lap is None:
            self._lap = n
            self._events.append(("Lap", float(own.et), n))
        elif n != self._lap:
            t = start if own.et - 5.0 < start <= own.et else min(s.et, own.et)
            self._events.append(("Lap", float(t), n))
            if n > self._lap:
                self._due = (t, n)
            self._lap = n
        if self._due is not None:
            t, done = self._due
            if me.laps >= done or s.et > t + 3.0:             # the timing data has caught up
                counted = me.laps >= done
                for name, v in (("Lap Time", me.last_lap), ("Last Sector1", me.last_s1), ("Last Sector2", me.last_s2)):
                    # 0 for a lap whose time the game does not give (track limits), as in LMU's files
                    self._events.append((name, float(t), float(v) if counted and v and v > 0 else 0.0))
                self._due = None

    def _start(self, snap, me, own, key):
        s = snap.session
        self._reset()
        self._key = key
        self._t_flush = time.monotonic()
        letter = session_letter(s.session)
        stamp = dt.datetime.fromtimestamp(snap.wall, dt.timezone.utc).strftime("%Y-%m-%dT%H_%M_%SZ")
        meta = {"Version": "1", "DriverName": me.driver, "RecordingTime": stamp, "SessionTime": "",
                "SessionType": TYPES.get(letter, "Practice"), "TrackName": self.venue(s.track), "TrackLayout": s.track,
                "WeatherConditions": "", "CarName": me.vehicle, "CarClass": CLASSES.get(me.klass, me.klass),
                "CarSetup": "{}", "RecordedBy": "Virtual Pit Wall"}
        name = f"{_safe(s.track)} - {_safe(me.driver)}_{letter}_{stamp}.duckdb"
        self._q.put(("open", os.path.join(self.work_dir, name), meta, s.track_len))
        self.recording = True

    def _flush(self, final=False):
        self._t_flush = time.monotonic()
        tel, sco, events = self._tel, self._sco, self._events
        self._tel, self._sco, self._events = [], [], []
        self._q.put(("rows", tel, sco, events, final))

    def finish(self):
        """The session is over: save what there is. Returns at once; the writer does the work."""
        if not self.recording:
            return
        self._flush(final=True)
        self._q.put(("done", ", ".join(self._drivers)))
        self.recording = False
        self._key = None
        self._reset()

    def close(self, timeout=30.0):
        """Finish and wait for the file to be saved: the app is closing."""
        self.finish()
        if self._th is not None:
            self._q.put(None)
            self._th.join(timeout)

    # ------------------------------------------------------------------ the writer's thread
    def _run(self):
        f: Optional[_File] = None
        while True:
            job = self._q.get()
            if job is None:
                return
            try:
                if job[0] == "open":
                    f = _File(*job[1:])
                elif job[0] == "rows" and f is not None:
                    f.write(*job[1:])
                elif job[0] == "done" and f is not None:
                    path, file, f = f.path, f, None
                    if job[1]:
                        file.con.execute("update metadata set value = ? where key = 'DriverName'", [job[1]])
                    keep = worth_keeping(file.con)
                    file.close()
                    self._save(path, keep)
                elif job[0] == "recover":
                    self._recover()
            except Exception as e:
                self.messages.put(f"Telemetry recording: {e}")
                if job[0] == "open":
                    f = None

    def _save(self, path, keep):
        if not keep:
            os.remove(path)
            return
        folder = self.save_dir()
        if not folder or not os.path.isdir(folder):
            folder = self.fallback_dir
        os.makedirs(folder, exist_ok=True)
        dst = os.path.join(folder, os.path.basename(path))
        shutil.copyfile(path, dst + ".part")                  # copied, then renamed: never half a file there
        os.replace(dst + ".part", dst)
        os.remove(path)
        self.saved.put(dst)
        self.messages.put(f"Telemetry saved: {dst}")

    def _recover(self):
        """Files left by a run that did not close properly."""
        try:
            names = [n for n in os.listdir(self.work_dir) if n.endswith(".duckdb")]
        except OSError:
            return
        for n in names:
            path = os.path.join(self.work_dir, n)
            try:
                con = duckdb.connect(path)                    # fails while another copy of the app writes it
            except Exception:
                continue
            try:
                keep = worth_keeping(con)
                if keep:
                    tidy(con)
            finally:
                con.close()
            self._save(path, keep)
