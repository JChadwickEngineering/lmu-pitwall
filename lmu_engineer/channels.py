"""Telemetry channel registry: what can be plotted, with units, colours and plot groups.

Every source fills ``Own.ch`` with values keyed by the names in CHANNELS. A plot shows
one or more channels; the user turns plots on and off in the Telemetry tab. Channels
that never move while the car is running are treated as dead and their plots hide.
"""
import math

WHEELS = ("FL", "FR", "RL", "RR")

# key: (label, unit)
CHANNELS = {
    "speed": ("Speed", "km/h"),
    "throttle": ("Throttle", "%"),
    "brake": ("Brake", "%"),
    "steer": ("Steering", "%"),
    "gear": ("Gear", ""),
    "rpm": ("Engine speed", "rpm"),
    "clutch": ("Clutch", "%"),
    "tc": ("TC", ""), "tc_slip": ("TC slip", ""), "tc_cut": ("TC cut", ""),
    "abs": ("ABS", ""), "motor_map": ("Motor map", ""), "migration": ("Brake migration", ""),
    "tc_active": ("TC active", ""), "abs_active": ("ABS active", ""),
    "bias": ("Brake bias (front)", "%"),
    "fuel": ("Fuel", "L"),
    "ve": ("Virtual energy", "%"),
    "soc": ("State of charge", "%"),
    "regen": ("Regen", "kW"),
    "motor_torque": ("Electric motor torque", "Nm"),
    "lat_g": ("Lateral acceleration", "g"),
    "long_g": ("Longitudinal acceleration", "g"),
    "ride_f": ("Front ride height", "mm"), "ride_r": ("Rear ride height", "mm"),
    "water": ("Water temperature", "C"), "oil": ("Oil temperature", "C"),
    "lift_coast": ("Lift and coast progress", ""),
    "track_limits": ("Track limit steps", ""),
    "arb_f": ("Front anti-roll bar", ""), "arb_r": ("Rear anti-roll bar", ""),
}
for _w in WHEELS:
    CHANNELS[f"tyre_t_{_w}"] = (f"Tyre temperature {_w} (centre)", "C")
    CHANNELS[f"tyre_p_{_w}"] = (f"Tyre pressure {_w}", "kPa")
    CHANNELS[f"tyre_w_{_w}"] = (f"Tyre life left {_w}", "%")   # mWear 1.0 = new (seen live)
    CHANNELS[f"brake_t_{_w}"] = (f"Brake temperature {_w}", "C")

W_COL = ("#4cc2ff", "#f5a524", "#30a46c", "#e5484d")

# Plot groups. (id, title, unit, [(channel, colour)], step, y range or None, default on)
PLOTS = [
    ("speed", "Speed", "km/h", [("speed", "#4cc2ff")], False, None, True),
    ("pedals", "Throttle / brake", "%", [("throttle", "#30a46c"), ("brake", "#e5484d")], False, (0, 105), True),
    ("gear", "Gear", "", [("gear", "#ab4aba")], True, (-0.5, 8.5), True),
    ("steer", "Steering", "%", [("steer", "#d5dbe3")], False, (-100, 100), True),
    ("rpm", "Engine speed", "rpm", [("rpm", "#f5a524")], False, None, True),
    ("aids", "TC / ABS / motor map", "", [("tc", "#4cc2ff"), ("abs", "#e5484d"), ("motor_map", "#f5a524")], True, None, False),
    ("aids_active", "TC / ABS intervention", "", [("tc_active", "#4cc2ff"), ("abs_active", "#e5484d")], True, (-0.1, 1.2), False),
    ("tc_detail", "TC slip / cut", "", [("tc_slip", "#4cc2ff"), ("tc_cut", "#12a594")], True, None, False),
    ("fuel", "Fuel", "L", [("fuel", "#f5a524")], False, None, False),
    ("ve", "Virtual energy", "%", [("ve", "#30a46c")], False, None, False),
    ("hybrid", "State of charge / regen", "", [("soc", "#30a46c"), ("regen", "#4cc2ff")], False, None, False),
    ("motor", "Electric motor torque", "Nm", [("motor_torque", "#ab4aba")], False, None, False),
    ("g", "Lateral / longitudinal g", "g", [("lat_g", "#4cc2ff"), ("long_g", "#e5484d")], False, None, False),
    ("tyre_t", "Tyre temperature (centre)", "C", [(f"tyre_t_{w}", c) for w, c in zip(WHEELS, W_COL)], False, None, False),
    ("tyre_p", "Tyre pressure", "kPa", [(f"tyre_p_{w}", c) for w, c in zip(WHEELS, W_COL)], False, None, False),
    ("tyre_w", "Tyre life left", "%", [(f"tyre_w_{w}", c) for w, c in zip(WHEELS, W_COL)], False, None, False),
    ("brake_t", "Brake temperature", "C", [(f"brake_t_{w}", c) for w, c in zip(WHEELS, W_COL)], False, None, False),
    ("ride", "Ride height", "mm", [("ride_f", "#4cc2ff"), ("ride_r", "#f5a524")], False, None, False),
    ("bias", "Brake bias / migration", "", [("bias", "#e5484d"), ("migration", "#f5a524")], True, None, False),
    ("arb", "Anti-roll bars", "", [("arb_f", "#4cc2ff"), ("arb_r", "#f5a524")], True, None, False),
    ("temps", "Water / oil", "C", [("water", "#4cc2ff"), ("oil", "#f5a524")], False, None, False),
    ("lico", "Lift and coast progress", "", [("lift_coast", "#30a46c")], False, None, False),
    ("tl", "Track limit steps", "", [("track_limits", "#e5484d")], True, None, False),
    ("clutch", "Clutch", "%", [("clutch", "#d5dbe3")], False, (0, 105), False),
]
PLOT_IDS = [p[0] for p in PLOTS]
DEFAULT_PLOTS = [p[0] for p in PLOTS if p[6]]


def ve_percent(v):
    """mVirtualEnergy scale is unconfirmed: treat <= 1 as a fraction, otherwise as percent."""
    if v is None:
        return None
    return v * 100.0 if v <= 1.0001 else v


def from_telem(t):
    """Channel dict from an lmu_structs.TelemInfo."""
    v = t.mLocalVel
    W = t.mWheel
    thr = t.mUnfilteredThrottle or t.mFilteredThrottle
    brk = t.mUnfilteredBrake or t.mFilteredBrake
    st = t.mUnfilteredSteering or t.mFilteredSteering
    ch = {
        "speed": math.sqrt(v.x * v.x + v.y * v.y + v.z * v.z) * 3.6,
        "throttle": thr * 100, "brake": brk * 100, "steer": st * 100,
        "clutch": (t.mUnfilteredClutch or t.mFilteredClutch) * 100,
        "gear": t.mGear, "rpm": t.mEngineRPM,
        "tc": t.mTC, "tc_slip": t.mTCSlip, "tc_cut": t.mTCCut, "abs": t.mABS,
        "motor_map": t.mMotorMap, "migration": t.mMigration,
        "tc_active": float(t.mTCActive), "abs_active": float(t.mABSActive),
        "bias": (1.0 - t.mRearBrakeBias) * 100,
        "fuel": t.mFuel, "ve": ve_percent(t.mVirtualEnergy), "soc": t.mSoC * 100 if t.mSoC <= 1.0001 else t.mSoC,
        "regen": t.mRegen, "motor_torque": t.mElectricBoostMotorTorque,
        "lat_g": t.mLocalAccel.x / 9.81, "long_g": -t.mLocalAccel.z / 9.81,
        "ride_f": t.mFrontRideHeight * 1000, "ride_r": t.mRearRideHeight * 1000,
        "water": t.mEngineWaterTemp, "oil": t.mEngineOilTemp,
        "lift_coast": t.mLiftAndCoastProgress, "track_limits": t.mTrackLimitsSteps,
        "arb_f": t.mFrontAntiSway, "arb_r": t.mRearAntiSway,
    }
    for i, w in enumerate(WHEELS):
        k = W[i].mTemperature[1]
        ch[f"tyre_t_{w}"] = k - 273.15 if k > 1 else None   # 0 K means no data (remote cars)
        ch[f"tyre_p_{w}"] = W[i].mPressure
        ch[f"tyre_w_{w}"] = W[i].mWear * 100
        ch[f"brake_t_{w}"] = W[i].mBrakeTemp - 273.15   # Kelvin in LMU (cold car = ambient + 273.15)
    return ch


class ChannelHealth:
    """Marks a channel dead if it gave no real data while the car has been running.

    Remote cars in online sessions may arrive with some channels zeroed. A dead plot is
    hidden rather than drawn as a flat line.
    """
    WINDOW = 15.0          # seconds of running needed before judging

    def __init__(self):
        self.reset()

    def reset(self):
        self.lo, self.hi, self.run_t, self.last_et = {}, {}, 0.0, None

    def update(self, et, ch, moving):
        if self.last_et is not None and et > self.last_et and moving:
            self.run_t += min(et - self.last_et, 1.0)
        self.last_et = et
        if not moving:
            return
        for k, v in ch.items():
            if v is None:
                continue
            if k not in self.lo:
                self.lo[k] = self.hi[k] = v
            else:
                if v < self.lo[k]:
                    self.lo[k] = v
                if v > self.hi[k]:
                    self.hi[k] = v

    # settings may legitimately sit at one value all stint; measured channels must move
    SETTINGS = {"gear", "tc", "tc_slip", "tc_cut", "abs", "motor_map", "migration", "bias", "arb_f",
                "arb_r", "tc_active", "abs_active", "lift_coast", "track_limits", "clutch", "regen"}

    def judged(self):
        return self.run_t >= self.WINDOW

    def alive(self, key):
        if not self.judged():
            return True
        if key not in self.lo:
            return False
        moved = (self.hi[key] - self.lo[key]) > 1e-6
        if key in self.SETTINGS:      # TC 4 all stint is real data; stuck at zero is not
            return moved or abs(self.hi[key]) > 1e-6
        return moved                  # e.g. a remote car's brakes fixed at 20 C
