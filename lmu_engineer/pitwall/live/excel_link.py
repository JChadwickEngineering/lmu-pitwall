"""Live writes into an open LMU stint planner workbook through Excel's COM interface.

Excel keeps recalculating as values arrive, so the planner stays the working view.
Only input cells are written, and only into empty rows:

    Laptimes!B  stint number          Laptimes!E  lap time (blank for in and out laps)
    Laptimes!G  fuel remaining (L)    Laptimes!H  VE remaining (%)
    Laptimes!P  note (IN, OUT)        Stints!C<18+stint>  driver of that stint

The driver name is also added to the Driver Tally (Stints!C34:C37) if it is missing and
a slot is free, so the stint's driver validation list and tally pick it up.
"""
from collections import deque

FIRST_ROW, LAST_ROW = 19, 278
STINT_ROW0 = 18                  # Stints!C19 is stint 1
TALLY = "C34:C37"


def _com():
    import pythoncom
    import win32com.client
    pythoncom.CoInitialize()
    return win32com.client


class ExcelLink:
    def __init__(self):
        self.wb = None
        self.name = ""
        self.queue = deque()
        self.log = deque(maxlen=200)
        self.error = ""

    # -- workbooks
    @staticmethod
    def open_workbooks():
        """Full names of open workbooks that look like a stint planner."""
        try:
            xl = _com().GetActiveObject("Excel.Application")
        except Exception:
            return []
        out = []
        for wb in xl.Workbooks:
            try:
                names = {ws.Name for ws in wb.Worksheets}
            except Exception:
                continue
            if {"Laptimes", "Stints"} <= names:
                out.append(wb.FullName)
        return out

    def connect(self, full_name):
        self.wb = None
        self.error = ""
        try:
            xl = _com().GetActiveObject("Excel.Application")
            for wb in xl.Workbooks:
                if wb.FullName == full_name:
                    self.wb, self.name = wb, wb.Name
                    self.log.append(f"Connected to {wb.Name}")
                    return True
        except Exception as e:
            self.error = f"Excel not reachable: {e}"
            return False
        self.error = "Workbook is no longer open"
        return False

    def disconnect(self):
        self.wb = None
        self.name = ""

    @property
    def connected(self):
        return self.wb is not None

    # -- writing
    def push(self, ev):
        self.queue.append(ev)

    def flush(self):
        """Write queued lap events. Excel refuses calls while a cell is being edited; those stay queued."""
        if self.wb is None:
            return
        while self.queue:
            ev = self.queue[0]
            try:
                self._write(ev)
            except Exception as e:
                msg = str(e)
                self.error = "Excel busy (cell being edited?), will retry" if "rejected" in msg.lower() or "-2147418111" in msg \
                    else f"Write failed: {msg[:120]}"
                if "disconnected" in msg.lower() or "RPC" in msg:
                    self.wb = None
                return
            self.queue.popleft()
            self.error = ""

    def _next_row(self, ws):
        vals = ws.Range(f"B{FIRST_ROW}:H{LAST_ROW}").Value
        last = FIRST_ROW - 1
        for i, row in enumerate(vals):
            # B stint, E lap time, G fuel, H VE are the input cells
            if any(row[j] not in (None, "") for j in (0, 3, 5, 6)):
                last = FIRST_ROW + i
        return last + 1

    def _write(self, ev):
        ws = self.wb.Worksheets("Laptimes")
        r = self._next_row(ws)
        if r > LAST_ROW:
            self.error = "Laptimes sheet is full"
            ev.status = "sheet full"
            return
        ws.Range(f"B{r}").Value = ev.stint
        if ev.time and not ev.kind:
            ws.Range(f"E{r}").Value = ev.time / 86400.0     # Excel time, shown as m:ss.000
        if ev.fuel is not None:
            ws.Range(f"G{r}").Value = round(ev.fuel, 2)
        if ev.ve is not None:
            ws.Range(f"H{r}").Value = round(ev.ve, 1)
        if ev.kind:
            note = {"IN": "IN (fuel and VE at pit entry)", "OUT": "OUT", "OUT/IN": "OUT/IN"}[ev.kind]
            if ev.time:
                note += f", {int(ev.time // 60)}:{ev.time % 60:06.3f}"
            ws.Range(f"P{r}").Value = note
        self._driver(ev)
        ev.row, ev.status = r, f"row {r}"
        t = f"{int(ev.time // 60)}:{ev.time % 60:06.3f}" if ev.time else "-"
        self.log.append(f"row {r}: stint {ev.stint} lap {ev.lap} {ev.kind or 'lap'} {t} "
                        f"fuel {ev.fuel if ev.fuel is None else round(ev.fuel, 1)} "
                        f"VE {ev.ve if ev.ve is None else round(ev.ve, 1)} {ev.driver}")

    def _driver(self, ev):
        if not ev.driver or not (1 <= ev.stint <= 10):
            return
        st = self.wb.Worksheets("Stints")
        cell = st.Range(f"C{STINT_ROW0 + ev.stint}")
        if cell.Value != ev.driver:
            cell.Value = ev.driver
        tally = [v[0] for v in st.Range(TALLY).Value]
        if ev.driver not in tally:
            for i, v in enumerate(tally):
                if v in (None, ""):
                    st.Range(f"C{34 + i}").Value = ev.driver
                    break
