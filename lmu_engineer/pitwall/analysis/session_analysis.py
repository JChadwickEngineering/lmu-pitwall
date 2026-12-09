"""Offline analysis arithmetic on session summaries and lap traces (no Qt here, so it is testable).

A summary is the dict lmu_files.LmuFile.summarise or recorder.summarise returns; a trace is a
dict of numpy arrays on a distance grid ("d" metres, "t" seconds into the lap, channels, x/y).
"""
import math
from statistics import median
from typing import Dict, List, Optional, Tuple

import numpy as np

FUEL_DENSITY = 0.75          # kg per litre of race fuel
DEFAULT_FUEL_EFFECT = {"Hypercar": 0.035, "LMP2": 0.035, "LMP3": 0.035, "GT3": 0.03, "LMGT3": 0.03, "GTE": 0.03}
WHEELS = ("FL", "FR", "RL", "RR")


def fuel_effect_default(klass):
    """Lap time per kg of fuel per lap, a typical figure for the class (editable in the tool)."""
    for k, v in DEFAULT_FUEL_EFFECT.items():
        if k.lower() in (klass or "").lower():
            return v
    return 0.03


# ---------------------------------------------------------------------- laps and runs
def clean_laps(laps: List[dict], slow_pct=3.0) -> List[dict]:
    """Valid laps, leaving out any more than slow_pct % slower than the median valid lap."""
    ok = [x for x in laps if x.get("valid") and x.get("time")]
    if not ok:
        return []
    med = median(x["time"] for x in ok)
    return [x for x in ok if x["time"] <= med * (1 + slow_pct / 100.0)]


def corrected(lap: dict, effect_s_per_kg: float, on=True) -> Optional[float]:
    """Lap time with the fuel load taken out: as if the car carried no fuel."""
    t = lap.get("time")
    if t is None or not on:
        return t
    f = lap.get("fuel0")
    if f is None:
        return t
    return t - effect_s_per_kg * FUEL_DENSITY * f


def fit_line(xs, ys) -> Tuple[Optional[float], Optional[float]]:
    """Least squares slope and intercept; None with fewer than three points."""
    if len(xs) < 3:
        return None, None
    a = np.polyfit(np.asarray(xs, float), np.asarray(ys, float), 1)
    return float(a[0]), float(a[1])


def run_stats(summary: dict, run: int, effect=0.03, correct=True, slow_pct=3.0) -> dict:
    """Figures for one run (laps between pit visits)."""
    laps = [x for x in summary["laps"] if x["run"] == run]
    clean = clean_laps(laps, slow_pct)
    first = laps[0]["n"] if laps else 0
    xs = [x["n"] - first for x in clean]
    ys = [corrected(x, effect, correct) for x in clean]
    raw = [x["time"] for x in clean]
    slope, icpt = fit_line(xs, ys)
    rslope, ricpt = fit_line(xs, raw)
    fuel = [x["fuel_used"] for x in laps if x.get("fuel_used") and not x["kind"]]
    ve = [x["ve_used"] for x in laps if x.get("ve_used") and not x["kind"]]
    wear = []
    for w in range(4):
        v = [x["wear_used"][w] for x in laps if not x["kind"] and x["wear_used"][w] is not None]
        wear.append(sum(v) / len(v) if v else None)
    temps = []
    for w in range(4):
        v = [x["tyre_lcr"][w][1] for x in clean if x["tyre_lcr"][w][1] is not None]
        temps.append(sum(v) / len(v) if v else None)
    press = []
    for w in range(4):
        v = [x["tyre_p"][w] for x in clean if x["tyre_p"][w] is not None]
        press.append(sum(v) / len(v) if v else None)
    return {
        "run": run, "laps": len(laps), "clean": len(clean), "first_lap": first,
        "compound": laps[0]["compound"] if laps else "", "driver": laps[0]["driver"] if laps else "",
        "best": min(raw) if raw else None, "avg": sum(raw) / len(raw) if raw else None,
        "spread": float(np.std(raw)) if len(raw) > 1 else None,
        "deg": slope, "intercept": icpt, "trend": rslope, "trend_icpt": ricpt,
        "fuel_per_lap": sum(fuel) / len(fuel) if fuel else None, "ve_per_lap": sum(ve) / len(ve) if ve else None,
        "wear_per_lap": wear, "tyre_t": temps, "tyre_p": press,
        "fuel0": laps[0].get("fuel0") if laps else None,
        "xs": xs, "ys": ys, "raw": raw, "ns": [x["n"] for x in clean],
    }


TREND_MIN_LAPS = 5


def reference_figures(runs: List[Tuple[dict, dict]], effect=0.03, slow_pct=3.0) -> dict:
    """Race setup figures from the runs tagged as race reference: [(summary, run_stats)].

    start_lap_s is the fresh-tyre lap at the runs' fuel loads: the raw average less the raw lap time
    trend times the average lap of the run it came from; deg per compound is the raw trend (tyres
    and fuel burn together, which is what a race stint does). A trend needs TREND_MIN_LAPS clean laps:
    over fewer it is noise, so those runs give their plain average.
    """
    fuel = [r["fuel_per_lap"] for _s, r in runs if r["fuel_per_lap"]]
    ve = [r["ve_per_lap"] for _s, r in runs if r["ve_per_lap"]]
    starts, by_comp = [], {}
    for _s, r in runs:
        if r["avg"] is None:
            continue
        long_run = r["clean"] >= TREND_MIN_LAPS
        trend = (r["trend"] or 0.0) if long_run else 0.0
        mean_x = sum(r["xs"]) / len(r["xs"]) if r["xs"] else 0.0
        starts.append(r["avg"] - trend * mean_x)
        if long_run and r["trend"] is not None and r["compound"]:
            by_comp.setdefault(r["compound"], []).append(r["trend"])
    names = sorted({f"{s['track']} {s['type']} {s['start'][:10]} run {r['run']}" for s, r in runs})
    return {
        "fuel_per_lap": sum(fuel) / len(fuel) if fuel else None,
        "ve_per_lap": sum(ve) / len(ve) if ve else None,
        "start_lap_s": sum(starts) / len(starts) if starts else None,
        "deg": {k: sum(v) / len(v) for k, v in by_comp.items()},
        "source": (names[0] if len(names) == 1 else f"{len(names)} reference runs"), "runs": names,
    }


def session_stats(summary: dict, slow_pct=3.0) -> dict:
    laps = summary["laps"]
    clean = clean_laps(laps, slow_pct)
    t = [x["time"] for x in clean]
    sec = [[x["sectors"][i] for x in laps if x["valid"] and x["sectors"][i]] for i in range(3)]
    best_sec = [min(s) if s else None for s in sec]
    return {
        "laps": len(laps), "valid": sum(1 for x in laps if x["valid"]), "clean": len(clean),
        "best": min(t) if t else None, "avg": sum(t) / len(t) if t else None,
        "spread": float(np.std(t)) if len(t) > 1 else None, "best_sectors": best_sec,
        "theoretical": sum(best_sec) if all(best_sec) else None,
        "runs": len(summary["runs"]), "stops": sum(1 for x in laps if "IN" in x["kind"]),
    }


# ---------------------------------------------------------------------- corners and traces
def detect_corners(x, y, L, min_radius=320.0, min_sep=70.0) -> List[Tuple[float, str]]:
    """Corners as curvature peaks along a lap's path, numbered from the line."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    ok = ~(np.isnan(x) | np.isnan(y))
    if ok.sum() < 50:
        return []
    n = len(x)
    idx = np.arange(n)
    x = np.interp(idx, idx[ok], x[ok])
    y = np.interp(idx, idx[ok], y[ok])
    ds = L / n
    w = max(3, int(25 / ds)) | 1
    k = np.ones(w) / w

    def sm(a):
        p = np.r_[a[-w:], a, a[:w]]
        return np.convolve(p, k, "same")[w:-w]
    xs, ys = sm(x), sm(y)
    hd = np.unwrap(np.arctan2(np.gradient(ys), np.gradient(xs)))
    curv = sm(np.gradient(hd) / ds)
    a = np.abs(curv)
    sep = max(1, int(min_sep / ds))
    peaks = []
    for i in range(n):
        if a[i] < 1.0 / min_radius:
            continue
        win = np.take(a, range(i - sep // 2, i + sep // 2 + 1), mode="wrap")
        if a[i] >= win.max() and (not peaks or i - peaks[-1] > sep):
            peaks.append(i)
    return [(float(i * ds), f"T{j}") for j, i in enumerate(peaks, 1)]


def corner_windows(corners, L):
    """(start, apex, end) distance per corner: from midway after the previous corner to midway to the next."""
    out = []
    ds = [d for d, _ in corners]
    for i, (d, lab) in enumerate(corners):
        prev = ds[i - 1] - (L if i == 0 else 0)
        nxt = ds[(i + 1) % len(ds)] + (L if i == len(ds) - 1 else 0)
        a = max(d - 300.0, (prev + d) / 2)
        b = min(d + 200.0, (d + nxt) / 2)
        out.append((lab, a, d, b))
    return out


def _at(tr, key, d):
    return float(np.interp(d % max(tr["d"][-1], 1), tr["d"], tr[key]))


def corner_metrics(tr: dict, corners, L) -> List[dict]:
    """Per corner: minimum speed and where, braking point, throttle pick-up and the time through it."""
    out = []
    d = tr["d"]
    for lab, a, apex, b in corner_windows(corners, L):
        m = (d >= max(a, 0)) & (d <= min(b, d[-1]))
        if m.sum() < 5 or "speed" not in tr:
            continue
        seg_d = d[m]
        spd = tr["speed"][m]
        i_min = int(np.nanargmin(spd))
        d_min = float(seg_d[i_min])
        brake_pt = thr_pt = None
        if "brake" in tr:
            br = tr["brake"][m][: i_min + 1]
            on = np.where(br > 10.0)[0]
            if len(on):
                brake_pt = float(seg_d[on[0]])
        if "throttle" in tr:
            th = tr["throttle"][m][i_min:]
            on = np.where(th > 20.0)[0]
            if len(on):
                thr_pt = float(seg_d[i_min + on[0]])
        t = tr["t"]
        ta, tb = _at(tr, "t", max(a, 0)), _at(tr, "t", min(b, d[-1]))
        out.append({"corner": lab, "apex": apex, "start": a, "end": b, "min_speed": float(spd[i_min]),
                    "min_at": d_min, "brake_at": brake_pt, "throttle_at": thr_pt,
                    "time": tb - ta if not (math.isnan(ta) or math.isnan(tb)) else None,
                    "max_brake": float(np.nanmax(tr["brake"][m])) if "brake" in tr else None})
    return out


def delta_trace(tr: dict, ref: dict) -> np.ndarray:
    """Time gained (-) or lost (+) against the reference lap along the lap."""
    return tr["t"] - np.interp(tr["d"], ref["d"], ref["t"])


def segment_times(tr: dict, step=50.0) -> Tuple[np.ndarray, np.ndarray]:
    """Mini-sector edges and the time spent in each."""
    edges = np.arange(0.0, tr["d"][-1] + 1e-6, step)
    t = np.interp(edges, tr["d"], tr["t"])
    return edges, np.diff(t)


def fastest_by_segment(traces: List[dict], step=50.0):
    """For each mini-sector, which trace (index) was quickest there."""
    if not traces:
        return np.zeros(0), np.zeros(0, int)
    L = min(tr["d"][-1] for tr in traces)
    edges = np.arange(0.0, L + 1e-6, step)
    seg = np.array([np.diff(np.interp(edges, tr["d"], tr["t"])) for tr in traces])
    seg = np.where(np.isnan(seg), np.inf, seg)
    return edges, np.argmin(seg, axis=0)


# ---------------------------------------------------------------------- race summary
def race_summary(meta, drivers, field, crossings, car_id) -> dict:
    """Stops, stint lengths, gaps after each stop and places over each stint for the engineered car.

    field rows: (et, id, place, laps, dist, lane, pit_state, stops, gap); crossings: (et, id, lap, time,
    driver, lane, stops, place, gap).
    """
    L = float(meta.get("track_len") or 0) or 1.0
    names = {}
    for et, cid, drv, veh, klass, num, team in drivers:
        names[cid] = {"driver": drv, "vehicle": veh, "klass": klass, "number": num, "team": team}
    mine = [r for r in field if r[1] == car_id]
    if not mine:
        return {"stints": [], "stops": [], "names": names}
    klass = names.get(car_id, {}).get("klass")
    by_et: Dict[float, list] = {}
    for r in field:
        by_et.setdefault(r[0], []).append(r)
    stops, stints = [], []
    lane_prev = mine[0][5]
    entry = None
    stint_start = mine[0]
    for r in mine:
        et, _id, place, laps, dist, lane = r[:6]
        if lane and not lane_prev:
            entry = r
        elif lane_prev and not lane and entry is not None:
            stops.append({"entry_et": entry[0], "exit_et": et, "lap": entry[3] + 1, "lane_s": et - entry[0]})
            stints.append(_stint(stint_start, entry, len(stints) + 1))
            stint_start = r
            entry = None
        lane_prev = lane
    stints.append(_stint(stint_start, mine[-1], len(stints) + 1))
    for s in stops:
        # a lap after the stop: who is around the car in its class, and the gaps to them
        t_look = s["exit_et"] + 60.0
        rows = by_et.get(_nearest(by_et, t_look), [])
        me = next((r for r in rows if r[1] == car_id), None)
        around = []
        if me:
            prog_me = me[3] + me[4] / L
            same = [r for r in rows if r[1] != car_id and names.get(r[1], {}).get("klass") == klass]
            for r in same:
                gap_laps = (r[3] + r[4] / L) - prog_me
                around.append((gap_laps, r[1]))
            around.sort(key=lambda g: abs(g[0]))
            s["place_after"] = me[2]
        s["around"] = [{"car": names.get(cid, {}).get("number", str(cid)), "driver": names.get(cid, {}).get("driver", ""),
                        "gap_laps": round(g, 3)} for g, cid in around[:4]]
    return {"stints": stints, "stops": stops, "names": names, "klass": klass}


def _stint(a, b, n):
    return {"stint": n, "start_et": a[0], "end_et": b[0], "laps": b[3] - a[3], "place_start": a[2], "place_end": b[2],
            "gained": a[2] - b[2]}


def _nearest(by_et, t):
    keys = list(by_et)
    if not keys:
        return None
    return min(keys, key=lambda k: abs(k - t))
