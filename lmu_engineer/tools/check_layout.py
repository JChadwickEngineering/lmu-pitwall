"""Check lmu_structs.py against the SDK headers that ship with Le Mans Ultimate.

Compiles a small probe with MSVC that includes the game's own SharedMemoryInterface.hpp
and prints sizeof and offsetof for every field mirrored in Python, then compares.
Run after each game update:

    python check_layout.py [--lmu "D:\\Steam\\steamapps\\common\\Le Mans Ultimate"]

Needs Visual Studio Build Tools (C++). The headers are read in place, never copied.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the lmu_engineer folder, for pitwall

import argparse
import ctypes
import glob
import subprocess
import tempfile

from pitwall.game import lmu_structs as ls

C_NAMES = {
    ls.Vec3: "TelemVect3", ls.TelemWheel: "TelemWheelV01", ls.TelemInfo: "TelemInfoV01",
    ls.VehicleScoring: "VehicleScoringInfoV01", ls.ScoringInfo: "ScoringInfoV01",
    ls.ApplicationState: "ApplicationStateV01", ls.SMGeneric: "SharedMemoryGeneric",
    ls.SMPaths: "SharedMemoryPathData", ls.SMScoring: "SharedMemoryScoringData",
    ls.SMTelemetry: "SharedMemoryTelemetryData", ls.SharedMemoryObjectOut: "SharedMemoryObjectOut",
}
DEFAULT_LMU = [r"D:\Steam\steamapps\common\Le Mans Ultimate",
               r"C:\Program Files (x86)\Steam\steamapps\common\Le Mans Ultimate"]


def find_vcvars():
    pats = [r"C:\Program Files*\Microsoft Visual Studio\*\*\VC\Auxiliary\Build\vcvars64.bat"]
    for p in pats:
        hits = sorted(glob.glob(p))
        if hits:
            return hits[-1]
    return None


def python_layout():
    out = {}
    for cls, cname in C_NAMES.items():
        out[(cname, "__size__")] = ctypes.sizeof(cls)
        for name, _ in cls._fields_:
            out[(cname, name)] = getattr(cls, name).offset
    return out


def probe_source():
    lines = ['#include <cstdio>', '#include <cstddef>', '#include <cstdint>', '#include <cmath>', '#include <utility>','#include "SharedMemoryInterface.hpp"', "int main() {"]
    for cls, cname in C_NAMES.items():
        lines.append(f'  printf("{cname} __size__ %zu\\n", sizeof({cname}));')
        for name, _ in cls._fields_:
            lines.append(f'  printf("{cname} {name} %zu\\n", offsetof({cname}, {name}));')
    lines.append("  return 0;\n}")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lmu", help="Le Mans Ultimate install folder")
    args = ap.parse_args()
    roots = [args.lmu] if args.lmu else DEFAULT_LMU
    inc = next((os.path.join(r, "Support", "SharedMemoryInterface") for r in roots
                if r and os.path.isfile(os.path.join(r, "Support", "SharedMemoryInterface", "SharedMemoryInterface.hpp"))), None)
    if inc is None:
        sys.exit("SDK headers not found; pass --lmu with the game folder")
    vcvars = find_vcvars()
    if vcvars is None:
        sys.exit("vcvars64.bat not found; install Visual Studio Build Tools (C++)")
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "probe.cpp")
        with open(src, "w") as f:
            f.write(probe_source())
        bat = os.path.join(tmp, "build.bat")
        with open(bat, "w") as f:      # a batch file avoids cmd /c quoting problems
            f.write(f'@call "{vcvars}" >nul 2>&1\r\n@cd /d "%~dp0"\r\n@cl/nologo /std:c++17 /EHsc /I "{inc}" probe.cpp /Fe:probe.exe 1>build.log 2>&1 || (type build.log & exit /b 1)\r\n@if not exist probe.exe (type build.log & dir & exit /b 1)\r\n@"%~dp0probe.exe"\r\n')
        res = subprocess.run([bat], cwd=tmp, capture_output=True, text=True, shell=True)
        if res.returncode != 0:
            sys.exit("probe failed:\n" + res.stdout + res.stderr)
    c = {}
    for line in res.stdout.splitlines():
        s, f, v = line.split()
        c[(s, f)] = int(v)
    py = python_layout()
    bad = [(k, py[k], c.get(k)) for k in py if py[k] != c.get(k)]
    for k, p, cv in bad:
        print(f"MISMATCH {k[0]}.{k[1]}: python {p}, header {cv}")
    print(f"checked {len(py)} sizes and offsets against {inc}: "
          f"{'all match' if not bad else f'{len(bad)} mismatches'}")
    print(f"SharedMemoryObjectOut is {c[('SharedMemoryObjectOut', '__size__')]} bytes")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
