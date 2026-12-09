"""Capture what LMU_Data really carries in a live session, for every car.

Run it while connected to a server (engineer slot or driving), ideally with a team-mate
lapping, for ten minutes or so:

    python capture.py                   10 minutes, all cars
    python capture.py --minutes 20 --car "DKR"   also log one car in detail at 10 Hz

Writes userdata/captures/<time>/report.txt (read this first), summary.json, and optionally
car.csv. For each car it reports which telemetry fields are live (change while the car
is running), stuck at zero, or constant, and the update rate of scoring and telemetry.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the lmu_engineer folder, for pitwall

import argparse
import csv
import ctypes
import json
import time
from collections import defaultdict

from pitwall.game import lmu_structs as ls
from pitwall.game.sources import LmuReader, _s, car_number, class_name, team_name

from pitwall import paths


def numeric_fields(struct, prefix=""):
    """Yield (name, getter) for every numeric leaf of a ctypes structure."""
    for name, typ in struct._fields_:
        if name.startswith("mExpansion") or name in ("mUnused",):
            continue
        full = f"{prefix}{name}"
        if isinstance(typ, type) and issubclass(typ, ctypes.Structure):
            for sub, g in numeric_fields(typ, full + "."):
                yield sub, (lambda o, n=name, g=g: g(getattr(o, n)))
        elif isinstance(typ, type) and issubclass(typ, ctypes.Array):
            et = typ._type_
            if et is ctypes.c_char:
                continue
            for i in range(typ._length_):
                if isinstance(et, type) and issubclass(et, ctypes.Structure):
                    for sub, g in numeric_fields(et, f"{full}[{i}]."):
                        yield sub, (lambda o, n=name, i=i, g=g: g(getattr(o, n)[i]))
                else:
                    yield f"{full}[{i}]", (lambda o, n=name, i=i: getattr(o, n)[i])
        else:
            yield full, (lambda o, n=name: getattr(o, n))


class Stat:
    __slots__ = ("lo", "hi", "n", "changes", "last", "nonzero")

    def __init__(self):
        self.lo = self.hi = self.last = None
        self.n = self.changes = self.nonzero = 0

    def add(self, v):
        v = float(v)
        if self.last is not None and v != self.last:
            self.changes += 1
        if v != 0:
            self.nonzero += 1
        self.lo = v if self.lo is None else min(self.lo, v)
        self.hi = v if self.hi is None else max(self.hi, v)
        self.last = v
        self.n += 1

    def verdict(self):
        if self.n == 0:
            return "no samples"
        if self.nonzero == 0:
            return "always zero"
        if self.changes == 0:
            return f"constant {self.last:g}"
        return f"live {self.lo:.4g}..{self.hi:.4g} ({self.changes} changes)"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=10.0)
    ap.add_argument("--car", default="", help="text in the vehicle or driver name to log in detail")
    args = ap.parse_args()
    out = os.path.join(paths.USER, "captures", time.strftime("%Y%m%d_%H%M%S"))
    os.makedirs(out, exist_ok=True)
    rd = LmuReader()
    print("Waiting for LMU_Data ...")
    while rd.read() is None:
        time.sleep(1.0)
    tfields = list(numeric_fields(ls.TelemInfo))
    sfields = list(numeric_fields(ls.VehicleScoring))
    tel_stats = defaultdict(lambda: defaultdict(Stat))
    sc_stats = defaultdict(lambda: defaultdict(Stat))
    names, info_seen = {}, {}
    tel_et, sc_et = defaultdict(set), set()
    pitstates = defaultdict(set)
    header = defaultdict(int)
    csvw = None
    end = time.time() + args.minutes * 60
    t0 = time.time()
    last_print = 0
    n_frames = 0
    while time.time() < end:
        r = rd.read()
        if r is None:
            time.sleep(0.2)
            continue
        info, vehs, (active, pidx, has), tel, ver = r
        n_frames += 1
        header[(active, pidx, has)] += 1
        sc_et.add(round(info.mCurrentET, 3))
        info_seen.update(track=_s(info.mTrackName), session=info.mSession, phase=info.mGamePhase,
                         game_mode=info.mGameMode, game_version=ver, track_len=info.mLapDist,
                         player=_s(info.mPlayerName), server=_s(info.mServerName),
                         yellow_states=sorted(set(info_seen.get("yellow_states", [])) | {info.mYellowFlagState}))
        running = {}
        for v in vehs:
            vn = _s(v.mVehicleName)
            names[v.mID] = dict(driver=_s(v.mDriverName), vehicle=vn, number=car_number(vn), team=team_name(vn),
                                cls=_s(v.mVehicleClass), pit_group=_s(v.mPitGroup), is_player=bool(v.mIsPlayer),
                                control=v.mControl, file=_s(v.mVehFilename))
            pitstates[v.mID].add((v.mPitState, bool(v.mInPits)))
            sp = (v.mLocalVel.x ** 2 + v.mLocalVel.y ** 2 + v.mLocalVel.z ** 2) ** 0.5
            running[v.mID] = sp > 8 and not v.mInPits
            if running[v.mID]:
                for f, g in sfields:
                    sc_stats[v.mID][f].add(g(v))
        for i, t in enumerate(tel):
            tel_et[t.mID].add(round(t.mElapsedTime, 3))
            names.setdefault(t.mID, {})["model"] = _s(t.mVehicleModel)
            names[t.mID]["tel_class"] = ls.VEHICLE_CLASS.get(t.mVehicleClass, t.mVehicleClass)
            if running.get(t.mID):
                for f, g in tfields:
                    tel_stats[t.mID][f].add(g(t))
            if args.car and csvw is None:
                n = names.get(t.mID, {})
                if args.car.lower() in (n.get("vehicle", "") + n.get("driver", "")).lower():
                    csvw = csv.writer(open(os.path.join(out, "car.csv"), "w", newline=""))
                    csvw.writerow(["wall"] + [f for f, _ in tfields])
                    csv_id, csv_last = t.mID, 0.0
            if csvw is not None and t.mID == csv_id and time.time() - csv_last >= 0.1:
                csv_last = time.time()
                csvw.writerow([f"{time.time() - t0:.2f}"] + [f"{g(t):.5g}" for _, g in tfields])
        if time.time() - last_print > 10:
            last_print = time.time()
            print(f"{(end - time.time()) / 60:5.1f} min left  frames {n_frames}  cars {len(vehs)}  telemetry {len(tel)}  torn copies {rd.torn}")
        time.sleep(0.02)
    dur = time.time() - t0

    lines = [f"LMU_Data capture, {dur / 60:.1f} min, {n_frames} frames, torn copies rejected: {rd.torn}",
             json.dumps(info_seen), f"telemetry header (active, playerIdx, playerHasVehicle): {dict(header)}",
             f"scoring update rate: {len(sc_et) / dur:.1f} Hz", ""]
    key = ["mUnfilteredThrottle", "mFilteredThrottle", "mUnfilteredBrake", "mUnfilteredSteering", "mEngineRPM",
           "mGear", "mFuel", "mVirtualEnergy", "mSoC", "mBatteryChargeFraction", "mTC", "mABS", "mMotorMap",
           "mRearBrakeBias", "mEngineWaterTemp", "mWheel[0].mTemperature[1]", "mWheel[0].mPressure",
           "mWheel[0].mWear", "mWheel[0].mBrakeTemp", "mFrontRideHeight", "mLocalAccel.x", "mTimeGapCarAhead"]
    summary = {"info": info_seen, "cars": {}}
    for cid, n in sorted(names.items(), key=lambda kv: kv[1].get("cls", "")):
        ts = tel_stats.get(cid, {})
        rate = len(tel_et.get(cid, ())) / dur
        lines.append(f"#{n.get('number')} {n.get('team')} | {n.get('driver')} | class {n.get('cls')} / {n.get('tel_class')} | "
                     f"model {n.get('model')} | player {n.get('is_player')} control {n.get('control')} | pit group {n.get('pit_group')}")
        lines.append(f"   telemetry {rate:.1f} Hz; pit states seen {sorted(pitstates[cid])}")
        ss = sc_stats.get(cid, {})
        if "mFuelFraction" in ss:
            lines.append(f"   scoring mFuelFraction: {ss['mFuelFraction'].verdict()}")
        for k in key:
            if k in ts:
                lines.append(f"   {k:28s} {ts[k].verdict()}")
        dead = [f for f, s in ts.items() if s.nonzero == 0]
        livec = [f for f, s in ts.items() if s.changes > 0]
        lines.append(f"   {len(livec)} live fields, {len(dead)} always zero of {len(tfields)}")
        summary["cars"][str(cid)] = {"names": n, "telemetry_hz": rate,
                                     "telemetry": {f: s.verdict() for f, s in ts.items()},
                                     "scoring": {f: s.verdict() for f, s in ss.items()}}
        lines.append("")
    with open(os.path.join(out, "report.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    with open(os.path.join(out, "summary.json"), "w") as f:
        json.dump(summary, f, indent=1)
    print("\n".join(lines[:40]))
    print(f"\nWritten to {out}")


if __name__ == "__main__":
    main()
