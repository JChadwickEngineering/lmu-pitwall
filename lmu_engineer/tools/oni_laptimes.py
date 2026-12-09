"""Refresh resources/laptimes_104.json from Ohne Speed's LMU laptimes spreadsheet (published Google Sheet).

Takes, for every circuit layout and class, the 104% lap time from the Laptimes tab (the sheet's
"midpack race pace"), and the car list per class from the circuit tabs. Race setup offers the 104%
time as the start average lap and the cars in its Car dropdown.

Run when the sheet is updated (a new LMU patch):  ..\\.venv\\Scripts\\python.exe tools\\oni_laptimes.py
"""
import csv
import io
import json
import os
import re
import sys
import time
import urllib.request

SHEET = ("https://docs.google.com/spreadsheets/d/e/2PACX-1vTN03UvJDm99byA6vQPZHKOCYVvfxLu1zkJAzdaKyROykzEKY2-"
         "Xl1rl1q5znZEf36m88dxMKsY2eaO")
LAPTIMES_GID = "1766901750"
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "resources", "laptimes_104.json")
# the sheet's class codes -> the class names the planner shows
CLASSES = {"LMH": "Hypercar", "LMP2wec": "LMP2", "LMP2elms": "LMP2 (ELMS)", "LMP3": "LMP3",
           "LMGT3": "LMGT3", "GTE": "GTE"}
NOT_TRACKS = {"Laptimes", "Fuel calculator", "Data availability", "LMGT3 car%", "LMH car%", "LMP3 car%",
              "GTE car%", "Groups", "Calculator", "Input_raw", "Input", "Converter"}


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "lmu-pitwall"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8")


def _csv(gid):
    return list(csv.reader(io.StringIO(_get(f"{SHEET}/pub?output=csv&gid={gid}"))))


def _secs(t):
    m = re.fullmatch(r"\s*(\d+):(\d+(?:\.\d+)?)\s*", t or "")
    return round(int(m.group(1)) * 60 + float(m.group(2)), 3) if m else None


def tabs():
    """[(tab name, gid)] of the published sheet."""
    html = _get(f"{SHEET}/pubhtml")
    return re.findall(r'\{name: "([^"]*)", pageUrl: "[^"]*", gid: "(\d+)"', html)


def laptimes(rows):
    """{layout: {class: 104% lap time in seconds}} from the Laptimes tab."""
    head = next(i for i, r in enumerate(rows) if len(r) > 8 and r[1] == "Track" and r[8].strip() == "104%")
    out = {}
    for r in rows[head + 1:]:
        if len(r) < 9 or not r[1] or not r[0].startswith(r[1]):
            continue
        code = r[0][len(r[1]):]
        t = _secs(r[8])
        if code in CLASSES and t:
            out.setdefault(r[1], {})[CLASSES[code]] = t
    return out


def cars(rows):
    """{class: {car}} from one circuit tab (columns: patch, class, -, -, car)."""
    out = {}
    for r in rows:
        if len(r) > 4 and r[1].strip() in CLASSES and r[4].strip():
            out.setdefault(CLASSES[r[1].strip()], set()).add(r[4].strip())
    return out


def _unique(names):
    """Sorted, one spelling per name (the sheet has e.g. both 'Peugeot 9x8 EVO' and 'Peugeot 9x8 Evo')."""
    out = {}
    for n in sorted(names):
        out.setdefault(n.lower(), n)
    return sorted(out.values())


def main():
    times = laptimes(_csv(LAPTIMES_GID))
    all_cars = {}
    for name, gid in tabs():
        if name.strip() and name not in NOT_TRACKS:
            for k, v in cars(_csv(gid)).items():
                all_cars.setdefault(k, set()).update(v)
            time.sleep(0.2)
    data = {"source": "Ohne Speed's LMU laptimes spreadsheet, 104% column (midpack race pace)",
            "url": SHEET + "/pubhtml", "fetched": time.strftime("%Y-%m-%d"),
            "classes": list(CLASSES.values()),
            "layouts": {k: times[k] for k in sorted(times)},
            "cars": {k: _unique(all_cars.get(k, [])) for k in CLASSES.values()}}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    print(f"{len(times)} layouts, {sum(len(v) for v in data['cars'].values())} cars -> {OUT}")


if __name__ == "__main__":
    sys.exit(main())
