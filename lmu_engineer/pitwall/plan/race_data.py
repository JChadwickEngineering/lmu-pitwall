"""Reference data for Race setup: circuit layouts with their 104% lap time per class, the cars in each
class and their fuel tank.

Lap times and car names come from resources/laptimes_104.json (written by tools/oni_laptimes.py from Ohne Speed's
spreadsheet). The planner keeps LMU's own track name (plan.track) for matching sessions; the layout is
the spreadsheet's name for it (plan.layout), matched from LMU's name where that is unambiguous.

Fuel tanks: LMU's setup files show them for the classes that fill in litres (the last Fuel Level step:
LMP2 63 L, LMP2 ELMS 75 L, LMP3 100 L). Hypercar, LMGT3 and GTE fill by Virtual Energy, so no tank shows
there; the game's own figure is learned when the car is on track, and a figure typed in Race setup is
remembered for that car (userdata/tanks.json).
"""
import json
import os
import re
import time
from typing import Dict, List, Optional

from pitwall import paths

DATA = paths.resource("laptimes_104.json")

# litres, from the Fuel Level options in LMU's setups (the last step of the range)
CLASS_TANK = {"LMP2": 63.0, "LMP2 (ELMS)": 75.0, "LMP3": 100.0}

# LMU's class codes -> the planner's class names
_CLASS_ALIASES = {"hyper": "Hypercar", "hypercar": "Hypercar", "lmh": "Hypercar", "lmdh": "Hypercar",
                  "lmp2": "LMP2", "lmp2wec": "LMP2", "lmp2elms": "LMP2 (ELMS)", "lmp2_elms": "LMP2 (ELMS)",
                  "lmp3": "LMP3", "gt3": "LMGT3", "lmgt3": "LMGT3", "gte": "GTE", "lmgte": "GTE"}

# words in LMU's track name -> the spreadsheet's circuit (the part of a layout name before any bracket)
_CIRCUIT_WORDS = [
    ("monza", "Monza"), ("bahrain", "Bahrain"), ("sebring", "Sebring"), ("spa", "Spa"), ("fuji", "Fuji"),
    ("algarve", "Portimao"), ("portim", "Portimao"), ("americas", "COTA"), ("cota", "COTA"),
    ("lusail", "Qatar"), ("qatar", "Qatar"), ("losail", "Qatar"), ("imola", "Imola"), ("enzo", "Imola"),
    ("interlagos", "Interlagos"), ("carlos pace", "Interlagos"), ("sarthe", "Circuit de la Sarthe"),
    ("le mans", "Circuit de la Sarthe"), ("silverstone", "Silverstone"), ("catalunya", "Barcelona"),
    ("barcelona", "Barcelona"), ("ricard", "Paul Ricard"), ("castellet", "Paul Ricard"),
    ("daytona", "Daytona"), ("laguna", "Laguna Seca"), ("long beach", "Long Beach"),
    ("road atlanta", "Road Atlanta"), ("indianapolis", "Indianapolis"), ("watkins", "Watkins Glen"),
]
# words that pick a variant layout: (circuit, word in LMU's name, layout)
_VARIANTS = [("Bahrain", "paddock", "Bahrain (paddock)"), ("Bahrain", "outer", "Bahrain (outer)"),
             ("Bahrain", "endurance", "Bahrain (endurance)"), ("Sebring", "school", "Sebring (school)"),
             ("Monza", "curva", "Monza (curvagrande)"), ("COTA", "national", "COTA (national)"),
             ("Qatar", "short", "Qatar (short)"), ("Circuit de la Sarthe", "straight", "Circuit de la Sarthe (straight)"),
             ("Silverstone", "national", "Silverstone (National)"),
             ("Silverstone", "international", "Silverstone (International)"),
             ("Fuji", "classic", "Fuji (classic)"), ("Fuji", "chicane", "Fuji (chicane)")]
# the layout a circuit's plain name means, where the spreadsheet has no plain entry
_DEFAULT = {"Bahrain": "Bahrain (wec)", "Silverstone": "Silverstone (GP)", "Fuji": "Fuji (chicane)"}

# LMU circuits the spreadsheet has no lap times for yet: listed, but with no 104% lap time to offer
_EXTRA_LAYOUTS = ["Indianapolis", "Watkins Glen"]

_cache: Dict[str, dict] = {}


def data() -> dict:
    if "d" not in _cache:
        try:
            with open(DATA, encoding="utf-8") as f:
                _cache["d"] = json.load(f)
        except (OSError, ValueError):
            _cache["d"] = {"classes": [], "layouts": {}, "cars": {}}
    return _cache["d"]


def classes() -> List[str]:
    return list(data().get("classes") or ["Hypercar", "LMP2", "LMP2 (ELMS)", "LMP3", "LMGT3", "GTE"])


def layouts() -> List[str]:
    return sorted(set(data().get("layouts", {})) | set(_EXTRA_LAYOUTS))


def cars(klass: str) -> List[str]:
    return list(data().get("cars", {}).get(klass, []))


def class_name(code: str) -> str:
    """The planner's class for LMU's class code (GT3 -> LMGT3, LMP2_ELMS -> LMP2 (ELMS)); unknown kept."""
    if not code:
        return ""
    if code in classes():
        return code
    key = re.sub(r"[^a-z0-9_]", "", code.lower())
    return _CLASS_ALIASES.get(key, _CLASS_ALIASES.get(key.replace("_", ""), code))


def lap_104(layout: str, klass: str) -> Optional[float]:
    return (data().get("layouts", {}).get(layout) or {}).get(class_name(klass))


def layout_for(track: str) -> str:
    """The spreadsheet layout for LMU's track name, or "" when it cannot be told."""
    if not track:
        return ""
    if track in layouts():
        return track
    t = track.lower()
    circuit = next((c for w, c in _CIRCUIT_WORDS if w in t), None)
    if circuit is None:
        return ""
    for c, word, lay in _VARIANTS:
        if c == circuit and word in t:
            return lay
    lay = _DEFAULT.get(circuit, circuit)
    return lay if lay in layouts() else ""


def same_layout(track_a: str, layout_a: str, track_b: str, layout_b: str) -> bool:
    """Two races at the same layout: by layout when both are known, else by LMU's track name."""
    la, lb = layout_a or layout_for(track_a), layout_b or layout_for(track_b)
    if la and lb:
        return la == lb
    return bool(track_a) and track_a == track_b


# ---------------------------------------------------------------------- fuel tanks
def _tanks_path(root):
    return os.path.join(root, "tanks.json")


def learned_tanks(root) -> Dict[str, float]:
    try:
        with open(_tanks_path(root)) as f:
            return {k: float(v) for k, v in json.load(f).items()}
    except (OSError, ValueError, TypeError):
        return {}


def learn_tank(root, car: str, litres: float):
    """Remember a car's tank (from the game, or typed in Race setup)."""
    if not car or not litres or litres <= 0:
        return
    t = learned_tanks(root)
    if abs(t.get(car, 0.0) - litres) < 0.05:
        return
    t[car] = round(float(litres), 1)
    os.makedirs(root, exist_ok=True)
    tmp = _tanks_path(root) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(t, f, indent=1, sort_keys=True)
    os.replace(tmp, _tanks_path(root))


def tank(root, car: str, klass: str, models: Optional[Dict[str, str]] = None) -> Optional[float]:
    """The car's tank in litres: learned for this car, else the class's figure from LMU, else None.
    models (entry_models) also finds a tank learned under a team entry before its car was known."""
    learned = learned_tanks(root) if car else {}
    if car in learned:
        return learned[car]
    for name, litres in learned.items():
        if models and name not in cars(class_name(klass)) and car_name(name, klass, models) == car:
            return litres
    return CLASS_TANK.get(class_name(klass))


# ---------------------------------------------------------------------- car models
# LMU's telemetry names the car by its entry ("Garage 59 2026 #10:WEC"); its results XML gives the model
# of each entry (VehName -> CarType), which is matched to the spreadsheet's car names.
_models: Dict[str, tuple] = {}
_NOISE = {"lmgt3", "gt3", "lmh", "lmdh", "lmp2", "lmp3", "p3", "r", "the"}


def entry_models(results_dir) -> Dict[str, str]:
    """{entry name: LMU model} from every results XML in the folder (re-read when the folder changes;
    the folder is looked at no more than every few seconds)."""
    hit = _models.get(results_dir)
    if hit and time.time() - hit[2] < 5.0:
        return hit[1]
    try:
        files = sorted(f for f in os.listdir(results_dir) if f.lower().endswith(".xml"))
        stamp = (len(files), max((os.path.getmtime(os.path.join(results_dir, f)) for f in files), default=0))
    except OSError:
        return {}
    if hit and hit[0] == stamp:
        _models[results_dir] = (stamp, hit[1], time.time())
        return hit[1]
    out = {}
    pair = re.compile(r"<VehName>([^<]*)</VehName>.*?<CarType>([^<]*)</CarType>", re.S)
    for f in files:
        try:
            with open(os.path.join(results_dir, f), encoding="utf-8", errors="replace") as fh:
                for veh, car in pair.findall(fh.read()):
                    out[veh.strip()] = car.strip()
        except OSError:
            continue
    _models[results_dir] = (stamp, out, time.time())
    return out


def car_name(name: str, klass: str, models: Dict[str, str]) -> str:
    """The spreadsheet's car for a car or team entry name ("Garage 59 2026 #10:WEC", with or without
    the number), or "" while no results file says which car the entry runs."""
    if name in cars(class_name(klass)):
        return name
    model = models.get(name)
    if model is None and name:               # a plan LMU started holds the entry without its number
        found = {sheet_car(m, klass) for veh, m in models.items() if veh.split("#")[0].strip() == name}
        return found.pop() if len(found) == 1 else ""
    return sheet_car(model or "", klass)


def _tokens(name):
    return {t for t in re.split(r"[^a-z0-9]+", name.lower()) if t and t not in _NOISE}


def sheet_car(model: str, klass: str) -> str:
    """The spreadsheet's car for an LMU model in this class (most shared words), or "" if none share one."""
    if not model:
        return ""
    want = _tokens(model)
    best, score = "", 0
    for c in cars(class_name(klass)):
        s = len(want & _tokens(c))
        if s > score:
            best, score = c, s
    return best
