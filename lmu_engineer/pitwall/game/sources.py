"""Data model and data sources: LMU native shared memory (LMU_Data) and a simulated race.

LmuReader copies the game's shared memory without taking the SDK's spin lock (Python
has no atomic compare-exchange) and without waiting on its update events (they may be
auto-reset, so waiting could steal updates from any other program reading them).
Instead each region is copied twice back to back and accepted only when
both copies are identical, which rejects a frame the game was writing mid-copy.
"""
import ctypes
import math
import random
import re
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

import numpy as np

from pitwall.game import channels
from pitwall.game import lmu_structs as ls


@dataclass
class Car:
    id: int
    driver: str
    vehicle: str
    klass: str
    place: int
    laps: int
    lap_dist: float
    in_pits: bool
    pit_state: int          # 0 none, 1 request, 2 entering, 3 stopped, 4 exiting
    n_stops: int
    last_lap: float
    best_lap: float
    gap_leader: float
    speed: float            # m/s
    is_player: bool
    est_lap: float = 0.0
    pit_lap_dist: float = 0.0
    finish_status: int = 0
    number: str = ""
    team: str = ""
    sector: int = 1         # 1, 2, 3
    fuel_frac: Optional[float] = None   # 0..1, fuel or battery as the game reports it
    pos: tuple = (0.0, 0.0)  # world x, z
    lap_start_et: float = 0.0
    control: int = 2
    n_penalties: int = 0
    # timing, as the game's scoring gives it: sector times are cumulative from the line (S2 = S1 + S2),
    # zero or negative when not set
    cur_s1: float = 0.0
    cur_s2: float = 0.0
    last_s1: float = 0.0
    last_s2: float = 0.0
    best_s1: float = 0.0             # best first sector of the session
    best_lap_s1: float = 0.0         # sectors of the best lap (cumulative)
    best_lap_s2: float = 0.0
    laps_behind_leader: int = 0
    # race control
    flag: int = 0                    # 6 = blue flag shown to this car
    under_yellow: bool = False
    count_lap: int = 2               # 0 lap and time not counted, 1 lap counted but not its time, 2 both
    in_garage: bool = False
    tl_steps: Optional[int] = None   # track limits steps; only for cars whose telemetry we receive
    # where the car is across the track (every car): metres from the game's centre path, + to the right,
    # and the half-width of the track on that side
    path_lat: float = 0.0
    track_edge: float = 0.0

    @property
    def in_lane(self):
        """In the pit lane by either flag (mInPits is not always accurate for remote cars).

        Pit state 5 (garage) is not trusted on its own: it sticks on some remote cars all race (seen live
        on cars running at 260 km/h)."""
        return self.in_pits or self.pit_state in (2, 3, 4)

    @property
    def code(self):
        return driver_code(self.driver)

    @property
    def custom(self):
        """A custom team's car. LMU calls every one of them #397, so the number says nothing."""
        return "custom team" in (self.vehicle or "").lower()

    @property
    def short(self):
        """What to mark the car with on the ring and map: its number, or its driver's code."""
        return self.code if self.custom else (self.number or str(self.id))

    @property
    def label(self):
        return self.short if self.custom else (f"#{self.number}" if self.number else f"id{self.id}")


@dataclass
class Own:
    """Telemetry of the car being engineered (from telemetry, or reduced from scoring)."""
    et: float
    lap_number: int
    lap_start_et: float
    speed: float            # m/s
    ch: Dict[str, float]    # plot channels, see channels.CHANNELS
    fuel: Optional[float] = None
    fuel_cap: Optional[float] = None
    ve: Optional[float] = None          # percent
    soc: Optional[float] = None         # percent
    tyre_t: List[tuple] = field(default_factory=list)   # per wheel (left, centre, right) C
    tyre_p: List[float] = field(default_factory=list)   # kPa
    tyre_wear: List[float] = field(default_factory=list)  # raw mWear 0..1
    brake_t: List[float] = field(default_factory=list)  # C
    compound_f: str = ""
    compound_r: str = ""
    source: str = "telemetry"           # "telemetry" or "scoring"
    fuel_est: bool = False              # fuel worked out from virtual energy, not sent by the game
    pos: Optional[tuple] = None         # world x, z


@dataclass
class Session:
    track: str
    session: int
    et: float
    end_et: float
    max_laps: int
    track_len: float
    phase: int
    yellow: int
    rain: float
    track_temp: float
    ambient_temp: float
    num_vehicles: int
    time_remaining: float = 0.0
    wetness: float = 0.0
    sector_flags: tuple = (0, 0, 0)  # local yellow per sector, S1, S2, S3: 1 = yellow, 0 = clear
    tl_per_penalty: int = 0          # track limits steps that make a penalty (0 = not given)
    # weather beyond rain, temperatures and average wetness (all 0..1 unless stated)
    wet_min: float = 0.0             # driest and wettest points of the racing line
    wet_max: float = 0.0
    dark_cloud: float = 0.0
    cloud: float = 0.0               # cloud coverage
    grip: int = 0                    # mTrackGripLevel, raw
    wind: float = 0.0                # m/s

    @property
    def is_race(self):
        return self.session >= 10

    @property
    def is_quali(self):
        return 5 <= self.session <= 8

    @property
    def kind(self):
        """practice, qualifying, warm-up or race."""
        if self.is_race:
            return "race"
        return "qualifying" if self.is_quali else ("warm-up" if self.session == 9 else "practice")

    @property
    def before_green(self):
        """A race that has not started: garage, reconnaissance, grid, formation lap or countdown."""
        return self.is_race and self.phase < 5


@dataclass
class Snapshot:
    session: Session
    cars: List[Car]
    telem: Callable[[int], Optional[Own]] = lambda _id: None
    player_tel_id: Optional[int] = None    # id the telemetry block marks as the player's
    wall: float = field(default_factory=time.time)


# --------------------------------------------------------------------------- helpers

def _s(b):
    return b.decode("utf-8", "replace").split("\x00")[0].strip()


_NUM = re.compile(r"#\s*(\d{1,3})\b")


def car_number(vehicle_name):
    """LMU vehicle names look like 'DKR Engineering #4:ELMS25' (checked live)."""
    m = _NUM.search(vehicle_name or "")
    return m.group(1) if m else ""


def team_name(vehicle_name):
    """Team from the vehicle name; mPitGroup holds 'Group22' style ids in LMU, not teams."""
    return (vehicle_name or "").split("#")[0].strip() or (vehicle_name or "")


def driver_code(name):
    """Three letter code from the surname, broadcast style."""
    parts = [p for p in re.split(r"[\s._-]+", name or "") if p]
    if not parts:
        return "???"
    sur = parts[-1] if len(parts) > 1 else parts[0]
    return re.sub(r"[^A-Za-z]", "", sur)[:3].upper() or sur[:3].upper()


def class_name(raw, code=None):
    """Normalise a class string; fall back to the telemetry class enum."""
    r = (raw or "").lower()
    if "hyper" in r or r in ("lmh", "lmdh"):
        return "Hypercar"
    if "lmp2" in r or r == "p2":
        return "LMP2"
    if "lmp3" in r:
        return "LMP3"
    if "gt3" in r or "lmgt3" in r:
        return "LMGT3"
    if "gte" in r:
        return "GTE"
    if code is not None and code in ls.VEHICLE_CLASS and code != 0xFF:
        return ls.VEHICLE_CLASS[code]
    return raw or "?"


def placeholder_telem(t) -> bool:
    """True for another driver's car, whose fuel, tyres and settings the game does not send: exactly half
    a tank and four unworn tyres, on every car, all race (seen live). Its virtual energy is real."""
    return t.mFuelCapacity > 0 and abs(t.mFuel - t.mFuelCapacity / 2) < 0.01 \
        and all(w.mWear == 1.0 for w in t.mWheel)


# channels that hold a fixed placeholder on another driver's car
PLACEHOLDERS = ("fuel", "tc", "tc_slip", "tc_cut", "abs", "motor_map", "migration") + tuple(
    f"{k}_{w}" for k in ("tyre_w", "tyre_p", "brake_t", "ride") for w in channels.WHEELS)
# channels that read zero all race on one: not sent, unless something does come through
UNSENT = ("clutch", "soc", "regen", "motor_torque", "ride_f", "ride_r", "water", "oil", "lift_coast", "arb_f", "arb_r",
          "steer_torque", "third_f", "third_r") + tuple(f"susp_{w}" for w in channels.WHEELS)


def own_from_telem(t, player=True) -> Own:
    """player: this is our own car, so nothing in it is a placeholder."""
    ch = channels.from_telem(t)
    W = t.mWheel
    if not player and placeholder_telem(t):
        for k in PLACEHOLDERS:
            ch.pop(k, None)
        for k in UNSENT:
            if not ch.get(k):
                ch.pop(k, None)
        return Own(
            et=t.mElapsedTime, lap_number=t.mLapNumber + 1,   # the game counts laps done
            lap_start_et=t.mLapStartET, pos=(t.mPos.x, t.mPos.z),
            speed=ch["speed"] / 3.6, ch=ch, fuel_cap=t.mFuelCapacity, ve=ch["ve"], soc=ch.get("soc"),
            tyre_t=[tuple(w.mTemperature[j] - 273.15 for j in range(3)) for w in W] if W[0].mTemperature[1] > 1 else [])
    return Own(
        et=t.mElapsedTime, lap_number=t.mLapNumber + 1,   # the game counts laps done
            lap_start_et=t.mLapStartET, pos=(t.mPos.x, t.mPos.z),
        speed=ch["speed"] / 3.6, ch=ch, fuel=t.mFuel, fuel_cap=t.mFuelCapacity,
        ve=ch["ve"], soc=ch["soc"],
        # remote cars arrive with tyre temperatures of 0 K and pressures of 0 (seen live)
        tyre_t=[tuple(w.mTemperature[j] - 273.15 for j in range(3)) for w in W] if W[0].mTemperature[1] > 1 else [],
        tyre_p=[w.mPressure for w in W] if any(w.mPressure > 0 for w in W) else [],
        tyre_wear=[w.mWear for w in W],
        brake_t=[w.mBrakeTemp - 273.15 for w in W] if any(w.mBrakeTemp > 0 for w in W) else [],  # Kelvin in LMU
        compound_f=_s(t.mFrontTireCompoundName), compound_r=_s(t.mRearTireCompoundName))


SECTOR_FLAG_YELLOW = 1   # LMU mSectorFlag: 11 = clear, 1 = yellow (from the game's own Sector1/2/3 Flag
                         # recordings); 2 and 3 show briefly at the start and after the chequered flag


def _byte_frac(v) -> float:
    """A 0..1 fraction from a byte field: read as percent, or as 0..255 when it goes above 100 (scale
    unconfirmed). A byte cannot hold a fraction, so 1 is 1 %, not 100 %."""
    v = float(v)
    return v / 100.0 if v <= 100.0 else v / 255.0


def sector_yellow(raw) -> int:
    """1 when a raw mSectorFlag value means a local yellow, else 0."""
    return int(int(raw) == SECTOR_FLAG_YELLOW)


def own_from_scoring(c: Car, et: float) -> Own:
    """Reduced telemetry when the engineered car's telemetry is not available."""
    return Own(et=et, lap_number=c.laps + 1, lap_start_et=c.lap_start_et, speed=c.speed,
               ch={"speed": c.speed * 3.6}, source="scoring")


# --------------------------------------------------------------------------- LMU reader

_k32 = ctypes.WinDLL("kernel32", use_last_error=True) if hasattr(ctypes, "WinDLL") else None
FILE_MAP_READ = 0x0004
if _k32 is not None:
    _k32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.OpenFileMappingW.restype = wintypes.HANDLE
    _k32.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
    _k32.MapViewOfFile.restype = ctypes.c_void_p
    _k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]


class LmuReader:
    """Opens LMU_Data read-only (never creates it) and returns consistent raw copies."""

    SZ_VS = ctypes.sizeof(ls.VehicleScoring)
    SZ_TI = ctypes.sizeof(ls.TelemInfo)
    SZ_SI = ctypes.sizeof(ls.ScoringInfo)

    def __init__(self):
        self.h = None
        self.base = None
        self.status = "Waiting for Le Mans Ultimate"
        self.torn = 0          # rejected copies, for diagnostics

    def open(self):
        if self.base:
            return True
        if _k32 is None:
            self.status = "Shared memory needs Windows"
            return False
        h = _k32.OpenFileMappingW(FILE_MAP_READ, False, ls.MAP_NAME)
        if not h:
            self.status = "Waiting for Le Mans Ultimate (LMU_Data not found)"
            return False
        base = _k32.MapViewOfFile(h, FILE_MAP_READ, 0, 0, ls.SIZE_TOTAL)
        if not base:
            _k32.CloseHandle(h)
            self.status = f"LMU_Data found but could not be mapped (error {ctypes.get_last_error()})"
            return False
        self.h, self.base = h, base
        self.status = "Connected"
        return True

    def close(self):
        if self.base:
            _k32.UnmapViewOfFile(self.base)
        if self.h:
            _k32.CloseHandle(self.h)
        self.h = self.base = None

    def _stable(self, off, size, tries=6):
        a = self.base + off
        for _ in range(tries):
            x = ctypes.string_at(a, size)
            y = ctypes.string_at(a, size)
            if x == y:
                return x
            self.torn += 1
        return None

    def read(self):
        """Returns (scoring_info, vehicles, (active, player_idx, has_vehicle), telem_list, game_version) or None."""
        if not self.open():
            return None
        try:
            n = ctypes.c_int32.from_address(self.base + ls.OFF_SCORING_INFO + ls.ScoringInfo.mNumVehicles.offset).value
            n = max(0, min(n, ls.MAX_VEHICLES))
            sc = self._stable(ls.OFF_SCORING_INFO, ls.OFF_VEH_SCORING - ls.OFF_SCORING_INFO + n * self.SZ_VS)
            active = ctypes.c_ubyte.from_address(self.base + ls.OFF_TELEMETRY).value
            active = max(0, min(active, ls.MAX_VEHICLES))
            tl = self._stable(ls.OFF_TELEMETRY, ls.OFF_TELEM_INFO - ls.OFF_TELEMETRY + active * self.SZ_TI)
            ver = ctypes.c_int32.from_address(self.base + ls.SMGeneric.gameVersion.offset).value
        except OSError as e:          # mapping vanished (game closed)
            self.close()
            self.status = f"Lost LMU_Data ({e})"
            return None
        if sc is None or tl is None:
            return None
        info = ls.ScoringInfo.from_buffer_copy(sc[:self.SZ_SI])
        vo = ls.OFF_VEH_SCORING - ls.OFF_SCORING_INFO
        vehs = [ls.VehicleScoring.from_buffer_copy(sc, vo + i * self.SZ_VS) for i in range(n)]
        hdr = (tl[0], tl[1], bool(tl[2]))
        to = ls.OFF_TELEM_INFO - ls.OFF_TELEMETRY
        tel = [ls.TelemInfo.from_buffer_copy(tl, to + i * self.SZ_TI) for i in range(active)]
        return info, vehs, hdr, tel, ver


class LmuSource:
    """Live source. A background thread polls LMU_Data; poll() converts the latest frame."""
    name = "LMU"

    def __init__(self, hz=60.0):
        self.reader = LmuReader()
        self.status = self.reader.status
        self._latest = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._period = 1.0 / hz
        self._th = threading.Thread(target=self._run, daemon=True)
        self._th.start()

    def _run(self):
        while not self._stop.is_set():
            r = self.reader.read()
            with self._lock:
                self._latest = r
                self.status = self.reader.status
            time.sleep(self._period if r is not None else 1.0)

    def close(self):
        self._stop.set()
        self._th.join(timeout=2)
        self.reader.close()

    def poll(self) -> Optional[Snapshot]:
        with self._lock:
            r = self._latest
        if r is None:
            return None
        info, vehs, (active, pidx, has), tel, _ver = r
        if not vehs:
            self.status = "Connected, no session running"
            return None
        self.status = "Connected"
        L = info.mLapDist or 1.0
        tel_by_id = {t.mID: t for t in tel}
        cars = []
        for v in vehs:
            sp = math.sqrt(v.mLocalVel.x ** 2 + v.mLocalVel.y ** 2 + v.mLocalVel.z ** 2)
            t = tel_by_id.get(v.mID)
            vname = _s(v.mVehicleName)
            cars.append(Car(
                id=v.mID, driver=_s(v.mDriverName), vehicle=vname,
                klass=class_name(_s(v.mVehicleClass), t.mVehicleClass if t is not None else None),
                place=v.mPlace, laps=v.mTotalLaps, lap_dist=max(0.0, v.mLapDist), in_pits=bool(v.mInPits),
                pit_state=v.mPitState, n_stops=v.mNumPitstops, last_lap=v.mLastLapTime,
                best_lap=v.mBestLapTime, gap_leader=v.mTimeBehindLeader, speed=sp,
                is_player=bool(v.mIsPlayer), est_lap=v.mEstimatedLapTime,
                pit_lap_dist=float(v.mPitLapDist), finish_status=v.mFinishStatus,
                number=car_number(vname), team=team_name(vname),
                sector={1: 1, 2: 2, 0: 3}.get(v.mSector, 1), fuel_frac=v.mFuelFraction / 255.0,
                pos=(v.mPos.x, v.mPos.z), lap_start_et=v.mLapStartET, control=v.mControl,
                n_penalties=v.mNumPenalties,
                cur_s1=v.mCurSector1, cur_s2=v.mCurSector2, last_s1=v.mLastSector1, last_s2=v.mLastSector2,
                best_s1=v.mBestSector1, best_lap_s1=float(v.mBestLapSector1), best_lap_s2=float(v.mBestLapSector2),
                laps_behind_leader=v.mLapsBehindLeader, flag=v.mFlag, under_yellow=bool(v.mUnderYellow),
                count_lap=v.mCountLapFlag, in_garage=bool(v.mInGarageStall),
                tl_steps=int(t.mTrackLimitsSteps) if t is not None else None,
                path_lat=float(v.mPathLateral), track_edge=float(v.mTrackEdge)))
        ses = Session(
            track=_s(info.mTrackName), session=info.mSession, et=info.mCurrentET,
            end_et=info.mEndET, max_laps=info.mMaxLaps, track_len=L, phase=info.mGamePhase,
            yellow=info.mYellowFlagState, rain=info.mRaining, track_temp=info.mTrackTemp,
            ambient_temp=info.mAmbientTemp, num_vehicles=len(cars),
            time_remaining=info.mSessionTimeRemaining, wetness=info.mAvgPathWetness,
            # the game indexes sectors 0 = S3, 1 = S1, 2 = S2, as in mSector
            sector_flags=tuple(sector_yellow(info.mSectorFlag[i]) for i in (1, 2, 0)),
            tl_per_penalty=int(info.mTrackLimitsStepsPerPenalty),
            wet_min=info.mMinPathWetness, wet_max=info.mMaxPathWetness, dark_cloud=info.mDarkCloud,
            cloud=_byte_frac(info.mCloudCoverage), grip=int(info.mTrackGripLevel),
            wind=math.sqrt(info.mWind.x ** 2 + info.mWind.y ** 2 + info.mWind.z ** 2))
        player_tel = tel[pidx].mID if (has and 0 <= pidx < len(tel)) else None

        def telem(cid, _t=tel_by_id):
            t = _t.get(cid)
            return own_from_telem(t, cid == player_tel) if t is not None else None
        return Snapshot(ses, cars, telem, player_tel)


# --------------------------------------------------------------------------- simulation

def _make_track(L, seed=3, n=4000):
    """A closed circuit outline with a mix of corners, scaled to length L.

    Returns lap distance samples, world x/z, curvature (1/m) and a speed profile (m/s)
    for a car with 2.6 g lateral, 3 g braking and speed-dependent traction.
    """
    rng = np.random.default_rng(seed)
    th = np.linspace(0, 2 * np.pi, n, endpoint=False)
    r = np.ones_like(th)
    for k, a in ((2, 0.24), (3, 0.14), (5, 0.08), (7, 0.05), (9, 0.035), (12, 0.02)):
        r += a * np.cos(k * th + rng.uniform(0, 2 * np.pi))
    x, z = r * np.cos(th), r * np.sin(th)
    seg = np.hypot(np.diff(x, append=x[0]), np.diff(z, append=z[0]))
    scale = L / seg.sum()
    x, z, seg = x * scale, z * scale, seg * scale
    s = np.concatenate([[0], np.cumsum(seg)[:-1]])
    dx, dz = np.gradient(np.r_[x[-2:], x, x[:2]]), np.gradient(np.r_[z[-2:], z, z[:2]])
    ddx, ddz = np.gradient(dx), np.gradient(dz)
    k = ((dx * ddz - dz * ddx) / np.power(dx * dx + dz * dz, 1.5))[2:-2]
    k = np.convolve(np.r_[k[-15:], k, k[:15]], np.ones(31) / 31, "same")[15:-15]
    v = np.minimum(88.0, np.sqrt(25.5 / np.maximum(np.abs(k), 1e-5)))
    ds = L / n
    for _ in range(2):                       # forward traction and backward braking passes
        for i in range(1, 2 * n):
            j, p = i % n, (i - 1) % n
            a = max(1.5, 9.0 * (1 - v[p] / 95.0))
            v[j] = min(v[j], math.sqrt(v[p] ** 2 + 2 * a * ds))
        for i in range(2 * n - 2, -1, -1):
            j, q = i % n, (i + 1) % n
            v[j] = min(v[j], math.sqrt(v[q] ** 2 + 2 * 29.0 * ds))
    return s, x, z, k, v


class _SimCar:
    def __init__(self, cid, driver, team, number, klass, factor, stint_len, first_stint, service, rng):
        self.id, self.drivers, self.team, self.number, self.klass = cid, driver, team, number, klass
        self.driver_i = 0
        self.factor, self.stint_len, self.service = factor, stint_len, service
        self.dist = 0.0
        self.state = "RUN"               # RUN, LANE_IN, SERVICE, LANE_OUT
        self.laps_at_exit = 0
        self.first_stint = first_stint
        self.n_stops = 0
        self.lap_start_t = 0.0
        self.last_lap = 0.0
        self.best_lap = 0.0
        self.svc_left = 0.0
        self.speed = 0.0
        self.force_pit = False
        self.rng = rng
        self.cur_s1 = self.cur_s2 = -1.0          # this lap's sectors (cumulative), -1 until reached
        self.last_s1 = self.last_s2 = 0.0
        self.best_s1 = 0.0
        self.best_lap_s1 = self.best_lap_s2 = 0.0
        self.count_lap = 2
        self.penalties = 0
        self.stopped_left = 0.0                  # seconds left stopped on track (an incident)
        self.tl_steps = 0
        self.wide_left = 0.0                     # seconds left off the track (all four wheels out)
        self.wide_side = 1.0

    @property
    def driver(self):
        return self.drivers[self.driver_i % len(self.drivers)]


FIRST = ["Lewis", "Ana", "Marco", "Kenji", "Sofia", "Tom", "Lea", "Niko", "Iris", "Jon", "Raul", "Mia",
         "Pavel", "Eva", "Sam", "Ola", "Dario", "Zoe", "Ben", "Kai", "Ines", "Leo", "Ruth", "Ivan"]
LAST = ["Gasly", "Ricci", "Varga", "Sato", "Hartmann", "Stroud", "Raikov", "Grosjean", "Vettori", "Magnus",
        "Sirotkin", "Harlow", "Bianchi", "Okafor", "Lindqvist", "Moreau", "Tanaka", "Novak", "Duarte",
        "Keller", "Brandt", "Costa", "Weber", "Nilsen"]


class MockSource:
    """A three class endurance race with the same interface as LmuSource.

    engineer=True mimics joining as an engineer (no car marked as the player);
    dead_remote=True also zeroes most telemetry channels, as an online remote car might.
    """
    name = "Simulated race"
    status = "Simulation"
    TEAM = "PitWall Racing"
    PIT_IN, PIT_BOX, PIT_OUT, PIT_V = 5250.0, 5400.0, 250.0, 22.0
    EDGE = 7.0                               # half-width of the simulated track, m
    S1_FRAC, S2_FRAC = 0.33, 0.68              # sector lines as a share of the lap

    def __init__(self, timescale=1.0, seed=7, track_len=5500.0, engineer=False, dead_remote=False):
        self.L = track_len
        self.S1, self.S2 = self.S1_FRAC * track_len, self.S2_FRAC * track_len
        self.rng = random.Random(seed)
        self._s, self._x, self._z, self._k, self._vp = _make_track(track_len)
        # one sample either side of the lap so plain np.interp wraps like period=L without its per-call sort
        self._sw = np.r_[self._s[-1] - track_len, self._s, self._s[0] + track_len]
        self._w = {k: np.r_[a[-1], a, a[0]] for k, a in
                   (("x", self._x), ("z", self._z), ("k", self._k), ("vp", self._vp))}
        self.timescale = timescale
        self.t = 0.0
        self.cloud, self.rain, self.wet, self.track_temp, self.air_temp = 0.0, 0.0, 0.0, 31.0, 22.0
        self._wall = None
        self.engineer, self.dead_remote = engineer, dead_remote
        r = self.rng
        names = [f"{a} {b}" for a, b in zip(r.sample(FIRST, 24), r.sample(LAST, 24))]
        nums = r.sample(range(2, 99), 24)
        self.cars: List[_SimCar] = []
        spec = [("Hypercar", 7, 1.0, 13, 33), ("LMP2", 6, 0.955, 14, 36), ("LMGT3", 11, 0.9, 15, 38)]
        i = 0
        for klass, count, fac, stint, svc in spec:
            for j in range(count):
                team = f"{klass} Team {j + 1}"
                if klass == "LMGT3" and j in (2, 7):
                    team = self.TEAM
                drivers = [names[i], names[(i + 12) % 24]]
                self.cars.append(_SimCar(i, drivers, team, str(nums[i]), klass, fac * (1 + r.uniform(-0.012, 0.012)),
                                         stint + r.randint(-1, 1), r.randint(stint - 6, stint), svc + r.uniform(-3, 3), r))
                i += 1
        for c in self.cars:
            c.dist = -r.uniform(0, 30) - 8 * c.id
        self._sc_t = -1.0
        self._sc = {}
        self.player = next(c for c in self.cars if c.team == self.TEAM)
        self.player.stint_len, self.player.first_stint = 15, 15
        self._own_fuel, self._own_ve, self._tyre_wear = 92.0, 100.0, 0.0
        self._brk_t = [350.0] * 4
        self._tyre_t = [88.0] * 4
        self._prev_v, self._own_t = 0.0, 0.0
        self.track_name = "Simulated Circuit"

    def _v(self, c, d):
        return self._at("vp", d) * c.factor

    def _at(self, key, d):
        """A track profile (x, z, k or vp) at lap distance d, wrapping round the lap."""
        return float(np.interp(d % self.L, self._sw, self._w[key]))

    def request_player_pit(self):
        self.player.force_pit = True

    def _laps(self, c):
        return max(0, int(c.dist // self.L))

    def _step(self, dt):
        L = self.L
        for c in self.cars:
            prev = c.dist
            if c.state == "RUN":
                if c.stopped_left > 0:                 # stopped on track: a yellow in that sector
                    c.stopped_left -= dt
                    c.speed = 0.0
                    continue
                c.wide_left = max(0.0, c.wide_left - dt)
                if c is not self.player and c.dist > L and c.rng.random() < dt / 12000.0:
                    c.stopped_left = c.rng.uniform(15.0, 40.0)
                v = self._v(c, c.dist)
                c.speed = v
                c.dist += v * dt
                lb, la = int(prev // L), int(c.dist // L)
                m0, m1 = prev % L, c.dist % L
                if la == lb and m0 < self.S1 <= m1 and c.dist > 0:
                    c.cur_s1 = self.t - c.lap_start_t
                    if c.best_s1 <= 0 or c.cur_s1 < c.best_s1:
                        c.best_s1 = c.cur_s1
                if la == lb and m0 < self.S2 <= m1 and c.dist > 0:
                    c.cur_s2 = self.t - c.lap_start_t
                if la == lb and c.count_lap == 2 and c.dist > L and c.rng.random() < dt / 1800.0:
                    c.count_lap = 1                   # off the track: this lap's time will not count
                    c.wide_left, c.wide_side = 1.5, c.rng.choice((-1.0, 1.0))
                    if c is self.player:
                        c.tl_steps += 1
                if c.dist > L and c.rng.random() < dt / 9000.0:
                    c.penalties += 1
                if la > lb and la >= 1:
                    c.last_lap = self.t - c.lap_start_t if la > 1 else 0.0
                    c.last_s1, c.last_s2 = c.cur_s1, c.cur_s2
                    c.lap_start_t = self.t
                    if c.last_lap > 0 and c.count_lap == 2 and (c.best_lap == 0 or c.last_lap < c.best_lap):
                        c.best_lap = c.last_lap
                        c.best_lap_s1, c.best_lap_s2 = c.last_s1, c.last_s2
                    c.cur_s1 = c.cur_s2 = -1.0
                    c.count_lap = 2
                m0, m1 = prev % L, c.dist % L
                if m0 < self.PIT_IN <= m1:
                    stint = self._laps(c) - c.laps_at_exit
                    target = c.first_stint if c.n_stops == 0 else c.stint_len
                    if stint >= target or c.force_pit:
                        c.state, c.force_pit = "LANE_IN", False
                        c.dist = (c.dist // L) * L + self.PIT_IN
            elif c.state == "LANE_IN":
                c.speed = self.PIT_V
                c.dist += self.PIT_V * dt
                if c.dist % L >= self.PIT_BOX:
                    c.state, c.svc_left = "SERVICE", c.service
                    c.dist = (c.dist // L) * L + self.PIT_BOX
            elif c.state == "SERVICE":
                c.speed = 0.0
                c.svc_left -= dt
                if c.svc_left <= 0:
                    c.state = "LANE_OUT"
                    c.n_stops += 1
                    c.penalties = max(0, c.penalties - 1)
                    c.driver_i += 1
                    if c is self.player:
                        self._own_fuel, self._own_ve, self._tyre_wear = 92.0, 100.0, 0.0
            elif c.state == "LANE_OUT":
                c.speed = self.PIT_V
                c.dist += self.PIT_V * dt
                lb, la = int(prev // L), int(c.dist // L)
                if la > lb:
                    c.last_lap = self.t - c.lap_start_t
                    c.last_s1, c.last_s2 = c.cur_s1, c.cur_s2
                    c.cur_s1 = c.cur_s2 = -1.0
                    c.lap_start_t = self.t
                if self.PIT_OUT <= c.dist % L < self.PIT_IN - 500:
                    c.state = "RUN"
                    c.laps_at_exit = self._laps(c)
            if c is self.player:
                self._own_step(dt)
        self._weather_step(dt)
        self.t += dt

    def _weather_step(self, dt):
        """A slow cloud cycle with a shower at its darkest, so the weather view has something to show."""
        self.cloud = 0.5 + 0.48 * math.sin(2 * math.pi * self.t / 7200.0 - 0.6)
        self.rain = min(1.0, max(0.0, (self.cloud - 0.82) / 0.12))
        dry = 0.00012 * (1.0 - self.rain) * (1.0 - self.cloud * 0.6)
        self.wet = min(1.0, max(0.0, self.wet + (0.0009 * self.rain - dry) * dt))
        self.track_temp = 33.0 - 9.0 * self.cloud - 6.0 * self.wet
        self.air_temp = 23.0 - 3.0 * self.cloud

    def advance(self, dt, step=0.05):
        n = max(1, int(math.ceil(dt / step)))
        for _ in range(n):
            self._step(dt / n)

    def poll(self):
        now = time.time()
        if self._wall is None:
            self._wall = now
        dt = (now - self._wall) * self.timescale
        self._wall = now
        if dt > 0:
            self.advance(min(dt, 60.0))
        return self.snapshot()

    def close(self):
        pass

    def _xz(self, d, lat=0.0):
        """World x, z at lap distance d, lat metres right of the centre path. The simulated world is
        left-handed like LMU's (y up): seen from above with x to the right, z points up, so left of
        travel is the tangent turned anticlockwise."""
        d = d % self.L
        x, z = self._at("x", d), self._at("z", d)
        if lat:
            x2, z2 = self._at("x", d + 2.0), self._at("z", d + 2.0)
            tx, tz = x2 - x, z2 - z
            n = math.hypot(tx, tz) or 1.0
            x, z = x + lat * tz / n, z - lat * tx / n          # right = tangent turned clockwise
        return x, z

    def snapshot(self) -> Snapshot:
        L = self.L
        if self.t - self._sc_t >= 0.2:       # scoring at 5 Hz like the game
            self._sc_t = self.t
            self._sc = {c.id: (c.dist, c.state, c.speed, self._laps(c), c.lap_start_t,
                               (c.cur_s1, c.cur_s2, c.last_s1, c.last_s2, c.best_s1, c.best_lap_s1, c.best_lap_s2,
                                c.count_lap, c.penalties, c.tl_steps)) for c in self.cars}
        order = sorted(self.cars, key=lambda c: -self._sc[c.id][0])
        lead = self._sc[order[0].id][0] / L
        cars = []
        flags = [0, 0, 0]
        for c in self.cars:
            if c.stopped_left > 0:
                flags[{1: 0, 2: 1, 3: 2}[self._sector(c.dist % L)]] = 1
        for place, c in enumerate(order, 1):
            d, state, spd, laps, lst, tm = self._sc[c.id]
            cs1, cs2, ls1, ls2, bs1, bl1, bl2, cnt, pen, tl = tm
            ld = max(0.0, d % L if d >= 0 else 0.0)
            stint = laps - c.laps_at_exit if state == "RUN" else 0
            lat = (c.wide_side * (self.EDGE + 2.0) if c.wide_left > 0
                   else 3.0 * math.sin(ld / 140.0 + c.id))     # + right of the centre path
            tgt = c.first_stint if c.n_stops == 0 else c.stint_len
            ff = max(0.02, 1.0 - (stint + ld / L) / (tgt + 1.2))
            cars.append(Car(
                id=c.id, driver=c.driver, vehicle=f"{c.team} #{c.number}", klass=c.klass, place=place,
                laps=max(0, laps), lap_dist=ld, in_pits=state != "RUN",
                pit_state={"RUN": 0, "LANE_IN": 2, "SERVICE": 3, "LANE_OUT": 4}[state],
                n_stops=c.n_stops, last_lap=c.last_lap, best_lap=c.best_lap,
                gap_leader=max(0.0, (lead - d / L) * 100.0), speed=spd,
                is_player=(c is self.player) and not self.engineer,
                est_lap=L / 55.0 / c.factor, pit_lap_dist=self.PIT_BOX, number=c.number, team=c.team,
                sector=self._sector(ld), fuel_frac=ff,
                pos=self._xz(ld, lat), lap_start_et=lst, control=0 if c is self.player and not self.engineer else 2,
                n_penalties=pen, cur_s1=cs1, cur_s2=cs2, last_s1=ls1, last_s2=ls2, best_s1=bs1,
                best_lap_s1=bl1, best_lap_s2=bl2,
                laps_behind_leader=max(0, int(math.floor(lead - d / L))) if d > 0 else 0,
                under_yellow=bool(flags[self._sector(ld) - 1]), count_lap=cnt,
                tl_steps=tl if c is self.player else None, path_lat=lat, track_edge=self.EDGE))
        ses = Session(self.track_name, 10, self.t, 6 * 3600.0, 0, L, 5, 0, self.rain, self.track_temp,
                      self.air_temp, len(cars),
                      time_remaining=6 * 3600.0 - self.t, sector_flags=tuple(flags), tl_per_penalty=4,
                      wetness=self.wet, wet_min=self.wet * 0.7, wet_max=min(1.0, self.wet * 1.3),
                      dark_cloud=max(0.0, self.cloud - 0.5) * 2, cloud=self.cloud, grip=0, wind=4.0)
        own = self._own()
        return Snapshot(ses, cars, lambda cid, _o=own: _o if cid == self.player.id else None,
                        None if self.engineer else self.player.id)

    def _sector(self, ld):
        return 1 if ld < self.S1 else (2 if ld < self.S2 else 3)

    def _own_step(self, dt):
        c = self.player
        v = c.speed
        if c.state in ("RUN", "LANE_IN"):
            self._own_fuel = max(0.0, self._own_fuel - 3.4 / self.L * v * dt)
            self._own_ve = max(0.0, self._own_ve - 6.4 / self.L * v * dt)
        self._tyre_wear = min(1.0, self._tyre_wear + 0.0000035 * v * dt)

    def _own(self) -> Own:
        c = self.player
        L = self.L
        d = c.dist % L if c.dist >= 0 else 0.0
        v = c.speed
        dt = max(1e-3, self.t - self._own_t)
        self._own_t = self.t
        a = (v - self._prev_v) / dt if c.state == "RUN" else 0.0
        self._prev_v = v
        k = self._at("k", d)
        run = c.state == "RUN"
        brake = float(np.clip(-a / 25.0, 0, 1)) if (run and a < -2.0) else 0.0
        thr = (1.0 if a > 0.3 else float(np.clip(0.35 + a * 0.2, 0, 1))) if (run and a >= -2.0) else 0.0
        if not run:
            thr, brake = (0.15 if v > 1 else 0.0), 0.0
        gear = int(np.clip(v // 12 + 1, 1, 7)) if v > 0.5 else 0
        rpm = 4200 + 4300 * ((v % 12) / 12.0) if v > 0.5 else 1100
        lat = v * v * k / 9.81
        for i in range(4):
            tgt = 330 + 650 * brake * (1.4 if i < 2 else 1.0)
            self._brk_t[i] += (tgt - self._brk_t[i]) * min(1.0, 0.4 * dt)
            ttgt = 82 + 14 * min(1, v / 80) + 5 * abs(lat) + 4 * (1 if i % 2 else 0) + 10 * self._tyre_wear
            self._tyre_t[i] += (ttgt - self._tyre_t[i]) * min(1.0, 0.2 * dt)
        tt = [(t - 3, t, t + 2.5) for t in self._tyre_t]
        tp = [170 + 6 * (t[1] - 86) / 25 for t in tt]
        wear = [1 - self._tyre_wear * (1.1 if i < 2 else 0.9) for i in range(4)]
        ch = {"speed": v * 3.6, "throttle": thr * 100, "brake": brake * 100, "steer": float(np.clip(-k * 900, -100, 100)),
              "clutch": 0.0, "gear": gear, "rpm": rpm, "tc": 4, "tc_slip": 3, "tc_cut": 2, "abs": 3, "motor_map": 2,
              "migration": 1, "tc_active": float(thr > 0.9 and abs(lat) > 1.2), "abs_active": float(brake > 0.8),
              "bias": 54.5, "fuel": self._own_fuel, "ve": self._own_ve, "soc": 0.0, "regen": 0.0, "motor_torque": 0.0,
              "lat_g": lat, "long_g": a / 9.81, "ride_f": 48 - 0.0008 * v * v, "ride_r": 62 - 0.001 * v * v,
              "water": 86.0 + 3 * min(1, v / 80), "oil": 101.0 + 4 * min(1, v / 80), "lift_coast": 0, "track_limits": 0, "arb_f": 3, "arb_r": 2}
        for i, w in enumerate(channels.WHEELS):
            ch[f"tyre_t_{w}"] = tt[i][1]
            ch[f"tyre_p_{w}"] = tp[i]
            ch[f"tyre_w_{w}"] = wear[i] * 100
            ch[f"brake_t_{w}"] = self._brk_t[i]
        if self.dead_remote:
            for key in list(ch):
                if key not in ("speed", "gear", "rpm", "fuel"):
                    ch[key] = 0.0
        return Own(
            et=self.t, lap_number=self._laps(c) + 1, lap_start_et=c.lap_start_t, speed=v, ch=ch,
            fuel=self._own_fuel, fuel_cap=100.0, ve=None if self.dead_remote else self._own_ve, soc=None,
            tyre_t=tt if not self.dead_remote else [], tyre_p=tp if not self.dead_remote else [],
            tyre_wear=wear if not self.dead_remote else [], brake_t=list(self._brk_t) if not self.dead_remote else [],
            compound_f="Medium", compound_r="Medium")
