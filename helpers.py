# -*- coding: utf-8 -*-
"""
Created on Tue Jun 17 14:46:00 2025

@author: Sam

Helper functions: build metadata, save measurements, frequency list for the
FreqScan, convert frequency <-> fiber length, and a small tooltip.
"""

import re
import json
from datetime import datetime
from pathlib import Path

import numpy as np
import tkinter as tk
from scipy.constants import c as c0


# All measurements go here (subfolder per day and per measurement type)
# Measurements are saved in the folder "measurements" next to the program files
DEFAULT_BASE_SAVE_DIR = Path(__file__).parent / "measurements"

# Group index for the conversion frequency <-> length
N_FIBER = 1.462


# %% Tooltip -----------------------------------------------------------------

class CreateToolTip:
    """Small yellow hint window that shows up when the mouse is over a widget."""

    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self.tipwindow = None
        widget.bind("<Enter>", self.showtip)
        widget.bind("<Leave>", self.hidetip)

    def showtip(self, _=None):
        if self.tipwindow or not self.text:
            return
        bbox = self.widget.bbox("insert")
        if bbox:
            x, y, cx, cy = bbox
            x = x + self.widget.winfo_rootx() + 25
            y = y + cy + self.widget.winfo_rooty() + 25
        else:
            x = self.widget.winfo_rootx() + 20
            y = self.widget.winfo_rooty() + 20
        self.tipwindow = tw = tk.Toplevel(self.widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{x}+{y}")
        tk.Label(tw, text=self.text, background="#ffffe0", relief="solid",
                 borderwidth=1, font=("tahoma", 8), justify="left").pack(ipadx=4, ipady=2)

    def hidetip(self, _=None):
        if self.tipwindow:
            self.tipwindow.destroy()
            self.tipwindow = None


# %% Evaluation --------------------------------------------------------------

def osa_total_power_from_array(trace: np.ndarray, col_linear: int = 2) -> float:
    """
    Total power of a spectrum in mW.
    Just sums up the linear column (default: column 2 = mW), NaNs are ignored.
    This is the sum over the points, not an integral over the wavelength.
    """
    if trace is None or trace.size == 0:
        return 0.0
    p_lin_mw = np.asarray(trace[:, col_linear], dtype=float)
    return float(np.nansum(p_lin_mw))


def get_freqlist(start_freq, end_freq, step):
    """
    Frequency list for the FreqScan from start to end (inclusive) in steps of step.
    The step is added up as a float, so the last point can be missing because
    of rounding. The frequency that was really set is still correct in the
    metadata (read back from the wavegen).
    """
    freqlist = []
    current = start_freq
    while current <= end_freq:
        freqlist.append(current)
        current += step
    return freqlist


def freq_dist_convert(fiberlen=None, freq=None, dist=None):
    """
    Convert frequency <-> length:  d = c0 / (2 * n * f)  or  f = c0 / (2 * n * d)
    Give exactly one of freq or dist. Strings like "~57" or "≈57.2"
    are cut down to the number. fiberlen is not used.
    """
    def to_float_array(x):
        if isinstance(x, str):
            x = re.sub(r"[^0-9.\-eE]", "", x) or "nan"
        return np.asarray(x, dtype=float)

    if (freq is None) == (dist is None):
        raise ValueError("Gib genau eines von 'freq' oder 'dist' an.")

    if freq is not None:
        f = to_float_array(freq)
        with np.errstate(divide="ignore", invalid="ignore"):
            return c0 / (2.0 * N_FIBER * f)

    d = to_float_array(dist)
    with np.errstate(divide="ignore", invalid="ignore"):
        return c0 / (2.0 * N_FIBER * d)


def parse_number(value, allow_units=True, default=np.nan):
    """
    Get the first number out of a string, e.g. "~57", "50 km", "1,2 m".
    A comma works as decimal separator. With allow_units the value is
    converted to meters if a length unit is in the string.
    """
    if value is None:
        return default
    if isinstance(value, (int, float, np.floating)):
        return float(value)

    s = str(value).strip().replace(",", ".")
    m = re.search(r'[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?', s)
    if not m:
        return default
    num = float(m.group(0))

    if allow_units:
        s_lower = s.lower()
        # 'mm' has to be checked before 'm'
        unit_map = [("km", 1e3), ("cm", 1e-2), ("mm", 1e-3),
                    ("µm", 1e-6), ("um", 1e-6), ("nm", 1e-9), ("m", 1.0)]
        for u, scale in unit_map:
            if u in s_lower:
                num *= scale
                break
    return num


# %% Metadata and saving ----------------------------------------------------

def meta_daten(measure_idx, resolution, integration, span, frequency, points,
               offset, reference_lvl, central_wl, pulse_width, *,
               voltage=None, fiberlen=None, scan_start=None, scan_stop=None,
               scan_step=None, osa_column_units, osc_column_units, osc_ch_name,
               instrument=None, notes=None, **additional) -> dict:
    """
    Metadata for one sweep as a dict. All values are stored as strings.
    Optional fields are only added if they are not None.
    """
    meta = {
        "measurement nr": str(measure_idx),
        "timestamp":      datetime.now().isoformat(sep=" "),
        "resolution":     str(resolution),
        "central_wl":     str(central_wl),
        "pulse width":    str(pulse_width),
        "integration":    str(integration),
        "span":           str(span),
        "frequency":      str(frequency),
        "points":         str(points),
        "offset":         str(offset),
        "reference_lvl":  str(reference_lvl),
    }

    for key, val in [
        ("voltage",          voltage),
        ("fiberlen",         fiberlen),
        ("scan_start",       scan_start),
        ("scan_stop",        scan_stop),
        ("scan_step",        scan_step),
        ("instrument",       instrument),
        ("notes",            notes),
        ("osa_column_units", osa_column_units),
        ("osc_column_units", osc_column_units),
        ("osc_ch_name",      osc_ch_name),
    ]:
        if val is not None:
            meta[key] = str(val)

    meta["param_units"] = {
        "measurement":   "",
        "resolution":    "nm",
        "integration":   "Hz",
        "span":          "nm",
        "frequency":     "Hz",
        "points":        "",
        "offset":        "dB",
        "reference_lvl": "dBm",
        "central_wl":    "nm",
        "voltage":       "V",
        "fiberlen":      "m",
        "scan_start":    "Hz",
        "scan_stop":     "Hz",
        "scan_step":     "Hz",
        "pulse width":   "ns",
    }

    for key, val in additional.items():
        if val is not None:
            meta[key] = str(val)

    return meta


def _get_next_index(folder: Path, kind: str, ext: str = ".npz") -> int:
    """Next free running number in the folder (based on the existing file names)."""
    idxs = []
    for fn in folder.glob(f"*_{kind}_*{ext}"):
        first_part = fn.stem.split("_", 1)[0]
        if first_part.isdigit():
            idxs.append(int(first_part))
    return max(idxs, default=0) + 1


def save_osa(all_spectra: np.ndarray, all_meta, all_scope: np.ndarray, kind: str,
             base_dir: Path = DEFAULT_BASE_SAVE_DIR, all_peaks: np.ndarray = None) -> Path:
    """
    Save a measurement to  <base_dir>/YYYYMMDD/<folder>/
        NNNN_<folder>_HHMMSS.npz   (compressed)
        NNNN_<folder>_HHMMSS.json  (same metadata, easy to look at)

    all_spectra  (Sweeps, Punkte, 3)   λ [nm], P [dBm], P [mW]
    all_scope    (Sweeps, Samples, 5)  t [s], CH1..CH4 [V]
    all_peaks    (Sweeps, 3)           f [Hz], Peak [dBm], λ_peak [nm] (FreqScan only)
    all_meta     one dict or a list of dicts (one per sweep)
    """
    folder_map = {"Singlesweep": "Spectra", "FreqScan": "FreqScan", "ParamScan": "ParamScan"}
    folder_name = folder_map.get(kind, kind)   # TimeScan -> "TimeScan"

    # With several sweeps the metadata goes under "individual_sweeps"
    if isinstance(all_meta, list):
        meta = all_meta[0] if len(all_meta) == 1 else {"individual_sweeps": all_meta}
    else:
        meta = all_meta

    today = datetime.now().strftime("%Y%m%d")
    subfolder = base_dir / today / folder_name
    subfolder.mkdir(parents=True, exist_ok=True)

    next_idx = _get_next_index(subfolder, folder_name, ".npz")
    base_name = f"{next_idx:04d}_{folder_name}_{datetime.now().strftime('%H%M%S')}"
    npz_path  = subfolder / f"{base_name}.npz"
    json_path = subfolder / f"{base_name}.json"

    meta.setdefault("date", datetime.now().strftime("%Y-%m-%d"))
    meta.setdefault("time", datetime.now().strftime("%H:%M:%S"))
    if all_peaks is not None:
        meta["peaks"] = all_peaks.tolist()

    with open(json_path, "w", encoding="utf-8") as jf:
        json.dump(meta, jf, indent=2)

    # Metadata also goes into the npz as a JSON string
    np.savez_compressed(
        npz_path,
        spectra=all_spectra,
        scope=all_scope,
        metadata=json.dumps(meta),
        **({"peaks": all_peaks} if all_peaks is not None else {})
    )

    print(f"Saved OSA data to {npz_path}")
    return npz_path
