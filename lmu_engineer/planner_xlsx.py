"""Export a plan into a copy of the LMU stint planner workbook, and import one back.

The export fills only the workbook's input cells, so every formula, flag and validation list
keeps working and the file stands on its own as a fallback. The import reads the same cells.
The car setup sheet layout is read from the template, so the Car setup tab follows it.
"""
import os
import re
import shutil
from typing import Dict, List

import openpyxl

from planner import Lap, Plan, Stint, SRC_IMPORT

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "templates", "LMU_Stint_Planner_Template.xlsx")

STINT_ROW0, STINT_ROWS = 19, 10          # Stints!19:28
LAP_ROW0, LAP_ROWS = 19, 260             # Laptimes!19:278
TALLY_ROW0, TALLY_ROWS = 34, 4           # Stints!C34:C37
DAY = 86400.0

# setting key -> Stints cell, and how the value is stored there
CELLS = {
    "duration_s": ("E5", "day"), "fair_share": ("E6", "num"), "tank_l": ("E7", "num"),
    "pace_alert_s": ("E9", "num"), "start_lap_s": ("E13", "day"), "pit_loss_s": ("K5", "num"),
    "tyre_s": ("K6", "num"), "driver_s": ("K7", "num"), "refuel_lps": ("K8", "num"),
    "clock_start_s": ("P11", "day"), "clock_speed": ("P12", "num"), "quali": ("P13", "text"),
    "quali_air": ("S13", "num"), "quali_track": ("T13", "num"), "race_temps": ("P14", "text"),
    "notes": ("B2", "text"),
}
FORECAST = ["Q6", "Q7", "Q8", "Q9", "Q10"]
COMPOUNDS = [("G14", "I14"), ("G15", "I15")]
PANELS = [("B", "C", "D"), ("G", "J", "K"), ("N", "O", "P")]   # label, current, compared columns
FILL_SECTION, FILL_SUB, FILL_INPUT, FILL_FIXED = "FF002050", "FF595959", "FFDCEBFF", "FFD9D9D9"


def _fill(c):
    try:
        return c.fill.fgColor.rgb if c.fill is not None and c.fill.fill_type else None
    except Exception:
        return None


# ---------------------------------------------------------------------- setup sheet layout

_layout_cache = {}


def setup_layout(template=TEMPLATE):
    """The Setup sheet as panels of sections: [[{"title", "rows": [{label, cell, cmp, fixed, value, options}]}]].

    Sections are the dark header cells, sub-headings the grey ones; a parameter is a row whose
    current-value cell is pale blue (input) or grey (fixed by the car).
    """
    if template in _layout_cache:
        return _layout_cache[template]
    wb = openpyxl.load_workbook(template)
    ws = wb["Setup"]
    options = {}
    for dv in ws.data_validations.dataValidation:
        f = (dv.formula1 or "").strip()
        if dv.type == "list" and f.startswith('"'):
            opts = [o.strip() for o in f.strip('"').split(",")]
            for rng in str(dv.sqref).split():
                options[rng] = opts
    panels = []
    for lab, cur, cmp_ in PANELS:
        sections = []
        sec = None
        for r in range(6, ws.max_row + 1):
            lc = ws[f"{lab}{r}"]
            text = lc.value if isinstance(lc.value, str) else None
            if not text or text in ("Parameter",):
                continue
            if text.upper() == "NOTES":
                break
            fl = _fill(lc)
            cc = ws[f"{cur}{r}"]
            cf = _fill(cc)
            if fl == FILL_SECTION:
                sec = {"title": text.strip(), "rows": []}
                sections.append(sec)
            elif fl == FILL_SUB and sec is not None:
                sec["rows"].append({"label": text.strip(), "heading": True})
            elif sec is not None and cf in (FILL_INPUT, FILL_FIXED):
                v = cc.value
                formula = isinstance(v, str) and v.startswith("=")
                sec["rows"].append({"label": text.strip(), "cell": f"{cur}{r}", "cmp": f"{cmp_}{r}",
                                    "fixed": cf == FILL_FIXED or formula,
                                    "value": None if formula else v, "formula": v if formula else None,
                                    "options": options.get(f"{cur}{r}")})
        panels.append(sections)
    _layout_cache[template] = panels
    return panels


def setup_cells(template=TEMPLATE):
    return [row for panel in setup_layout(template) for sec in panel for row in sec["rows"] if "cell" in row]


# ---------------------------------------------------------------------- export

def _put(ws, ref, value, how="num"):
    if value is None or value == "":
        return
    if how == "day":
        value = float(value) / DAY
    ws[ref].value = value


def export(plan: Plan, out_path, setups: Dict[str, dict] = None, template=TEMPLATE) -> List[str]:
    """Write the plan into a copy of the template. Returns warnings (things that did not fit)."""
    warn = []
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    tmp = out_path + ".tmp.xlsx"
    shutil.copyfile(template, tmp)
    wb = openpyxl.load_workbook(tmp)
    st, lt, su = wb["Stints"], wb["Laptimes"], wb["Setup"]
    s = plan.settings
    race = s.get("race_name") or plan.track or "[RACE NAME]"
    car = s.get("car_name") or (f"{plan.car} / {plan.klass}" if plan.car else "[CAR / CLASS]")
    st["B1"].value = f"LMU STINT PLANNER & TRACKER  -  {race}  -  {car}"
    lt["B1"].value = f"LAPTIMES LOG  -  {race}  -  {car}"
    su["B1"].value = f"SETUP SHEET  -  {car}  -  {plan.track or '[TRACK]'}"
    for key, (ref, how) in CELLS.items():
        v = s.get(key)
        if key == "tank_l" and not v:
            continue                             # keep =Setup!C62 when no tank figure is known
        if how == "num" and (v is None or v == 0) and key not in ("pace_alert_s", "clock_speed"):
            continue
        _put(st, ref, v, how)
    for ref, v in zip(FORECAST, s.get("forecast") or []):
        if v:
            st[ref].value = v
    stock = list((s.get("tyre_stock") or {}).items())
    for (name_ref, n_ref), (name, n) in zip(COMPOUNDS, stock):
        st[name_ref].value = name
        st[n_ref].value = n
    if len(stock) > len(COMPOUNDS):
        warn.append(f"Only the first {len(COMPOUNDS)} tyre compounds fit the workbook")
    drivers = list(s.get("drivers") or [])
    for x in plan.stints:
        if x.driver and x.driver not in drivers:
            drivers.append(x.driver)
    for i, d in enumerate(drivers[:TALLY_ROWS]):
        st[f"C{TALLY_ROW0 + i}"].value = d
    if len(drivers) > TALLY_ROWS:
        warn.append(f"{len(drivers)} drivers: the workbook tally holds {TALLY_ROWS}")
    for i, x in enumerate(plan.stints[:STINT_ROWS]):
        r = STINT_ROW0 + i
        laps = x.laps_done if (x.locked and x.laps_done is not None) else x.laps
        if x.driver:
            st[f"C{r}"].value = x.driver
        if x.tyre:
            st[f"D{r}"].value = x.tyre
        for col, on in zip("EFGH", x.corners):
            st[f"{col}{r}"].value = "Y" if on else None
        if laps:
            st[f"J{r}"].value = float(laps)
        if x.fuel_ratio:
            st[f"K{r}"].value = float(x.fuel_ratio)
        if x.ve is not None:
            st[f"L{r}"].value = float(x.ve)
    if len(plan.stints) > STINT_ROWS:
        warn.append(f"{len(plan.stints)} stints: the workbook holds {STINT_ROWS}, the rest are left out")
    calcs = plan.lap_calcs()
    rows = list(zip(plan.laps, calcs))
    for i, (x, c) in enumerate(rows[:LAP_ROWS]):
        r = LAP_ROW0 + i
        lt[f"B{r}"].value = x.stint
        if x.time and not x.kind:
            lt[f"E{r}"].value = x.time / DAY
        if x.fuel is not None:
            lt[f"G{r}"].value = round(x.fuel, 2)
        if x.ve is not None:
            lt[f"H{r}"].value = round(x.ve, 1)
        note = []
        if x.kind:
            note.append({"IN": "IN (fuel and VE at pit entry)", "OUT": "OUT", "OUT/IN": "OUT/IN"}.get(x.kind, x.kind)
                        + (f", {int(x.time // 60)}:{x.time % 60:06.3f}" if x.time else ""))
        elif x.time and not c.counted:
            note.append("not counted in the tool's averages")
        if x.manual:
            note.append("entered by hand")
        if x.note:
            note.append(x.note)
        if note:
            lt[f"P{r}"].value = "; ".join(note)
    if len(rows) > LAP_ROWS:
        warn.append(f"{len(rows)} laps: the workbook holds {LAP_ROWS}, the rest are left out")
    setups = setups or {}
    cur, cmp_ = setups.get(plan.setup_current) or {}, setups.get(plan.setup_compared) or {}
    if plan.setup_current:
        su["D3"].value = plan.setup_current
    if plan.setup_compared:
        su["N3"].value = plan.setup_compared
    for row in setup_cells(template):
        if row["fixed"]:
            continue
        if row["cell"] in cur and cur[row["cell"]] not in (None, ""):
            su[row["cell"]].value = cur[row["cell"]]
        if row["cell"] in cmp_ and cmp_[row["cell"]] not in (None, ""):
            su[row["cmp"]].value = cmp_[row["cell"]]
    notes = (setups.get(plan.setup_current) or {}).get("_notes")
    if notes:
        su["B79"].value = notes
    wb.calculation.fullCalcOnLoad = True      # openpyxl stores no results: Excel works them out on open
    wb.save(tmp)
    os.replace(tmp, out_path)
    return warn


# ---------------------------------------------------------------------- import

def _num(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    return None


def _seconds(v):
    """A duration cell as seconds: openpyxl hands back a fraction of a day, a time or a timedelta."""
    if hasattr(v, "total_seconds"):
        return v.total_seconds()
    if hasattr(v, "hour") and hasattr(v, "minute"):
        return v.hour * 3600 + v.minute * 60 + v.second + getattr(v, "microsecond", 0) / 1e6
    n = _num(v)
    return n * DAY if n is not None else None


_NOTE_TIME = re.compile(r"(\d+):(\d{1,2}(?:\.\d+)?)")


def import_xlsx(path) -> (Plan, dict, List[str]):
    """Read a filled planner workbook. Returns (plan, setups {name: {cell: value}}, warnings)."""
    warn = []
    wb = openpyxl.load_workbook(path, data_only=True)
    st, lt, su = wb["Stints"], wb["Laptimes"], wb["Setup"]
    p = Plan()
    s = p.settings
    for key, (ref, how) in CELLS.items():
        v = st[ref].value
        if v in (None, ""):
            continue
        if how == "day":
            n = _seconds(v)
            if n is not None:
                s[key] = round(n, 3)
                p.sources[key] = SRC_IMPORT
        elif how == "num":
            n = _num(v)
            if n is not None:
                s[key] = int(n) if key == "fair_share" else n
                p.sources[key] = SRC_IMPORT
        else:
            if isinstance(v, str) and v.startswith("["):  # template placeholder
                continue
            s[key] = str(v)
            p.sources[key] = SRC_IMPORT
    title = st["B1"].value or ""
    parts = [x.strip() for x in str(title).split("  -  ")]
    if len(parts) >= 3:
        if not parts[1].startswith("["):
            s["race_name"] = parts[1]
        if not parts[2].startswith("["):
            s["car_name"] = parts[2]
    s["forecast"] = [str(st[r].value) if st[r].value not in (None, "") else "" for r in FORECAST]
    stock = {}
    for name_ref, n_ref in COMPOUNDS:
        name = st[name_ref].value
        if name:
            stock[str(name)] = int(_num(st[n_ref].value) or 0)
    if stock:
        s["tyre_stock"] = stock
    s["drivers"] = [str(st[f"C{TALLY_ROW0 + i}"].value) for i in range(TALLY_ROWS)
                    if st[f"C{TALLY_ROW0 + i}"].value not in (None, "")]
    stints = []
    for i in range(STINT_ROWS):
        r = STINT_ROW0 + i
        vals = {c: st[f"{c}{r}"].value for c in "CDEFGHJKL"}
        if all(v in (None, "") for v in vals.values()):
            continue
        stints.append(Stint(driver=str(vals["C"] or ""), tyre=str(vals["D"] or ""),
                            corners=[str(vals[c] or "").strip().upper() == "Y" for c in "EFGH"],
                            laps=_num(vals["J"]), fuel_ratio=_num(vals["K"]), ve=_num(vals["L"])))
    p.stints = stints or [Stint()]
    lap_no = 0
    for i in range(LAP_ROWS):
        r = LAP_ROW0 + i
        stint = _num(lt[f"B{r}"].value)
        if stint is None:
            continue
        note = str(lt[f"P{r}"].value or "")
        kind = ""
        up = note.upper()
        if up.startswith("OUT/IN"):
            kind = "OUT/IN"
        elif up.startswith("OUT"):
            kind = "OUT"
        elif up.startswith("IN"):
            kind = "IN"
        t = _seconds(lt[f"E{r}"].value) if lt[f"E{r}"].value not in (None, "") else None
        if t is None and kind:
            m = _NOTE_TIME.search(note)
            if m:
                t = int(m.group(1)) * 60 + float(m.group(2))
        lap_no += 1
        p.laps.append(Lap(lap=lap_no, stint=int(stint), time=t, fuel=_num(lt[f"G{r}"].value),
                          ve=_num(lt[f"H{r}"].value), kind=kind, driver="", note="" if kind else note))
    if p.laps:
        warn.append("Lap numbers are counted from the first row: the workbook does not store them")
    # setups: current and compared columns become two named setups
    setups = {}
    cur_name = str(su["D3"].value or "Imported current").strip()
    cmp_name = str(su["N3"].value or "Imported compared").strip()
    cur, cmp_ = {}, {}
    for row in setup_cells():
        if row["fixed"]:
            continue
        v, w = su[row["cell"]].value, su[row["cmp"]].value
        if v == row["value"]:
            v = None                       # the template's own default, not a choice
        if w == row["value"]:
            w = None
        if v not in (None, ""):
            cur[row["cell"]] = v
        if w not in (None, ""):
            cmp_[row["cell"]] = w
    if su["B79"].value:
        cur["_notes"] = str(su["B79"].value)
    if cur:
        setups[cur_name] = cur
        p.setup_current = cur_name
    if cmp_:
        if cmp_name == cur_name:
            cmp_name += " (compared)"
        setups[cmp_name] = cmp_
        p.setup_compared = cmp_name
    return p, setups, warn
