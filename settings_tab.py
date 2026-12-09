# -*- coding: utf-8 -*-
"""
Created on Fri Jul 18 17:46:34 2025

@author: Sam

Settings tab: IP addresses, scope channel names and the event log.

The settings (IPs, channel names) are stored in settings.json in the program
folder. The event log is also written to logs/eventlog_YYYYMMDD.txt.
"""

import json
from datetime import datetime
from pathlib import Path
from queue import Empty, Queue

import tkinter as tk
from tkinter import ttk


PROGRAM_DIR   = Path(__file__).parent
SETTINGS_FILE = PROGRAM_DIR / "settings.json"
LOG_DIR       = PROGRAM_DIR / "logs"

# %% Settings tab ----------------------------------------------------------

class SettingsGUI(ttk.Frame):
    """
    IP addresses of the three devices, names of the scope channels and the event log.
    main.py gives the IP variables to the controllers.
    """

    DEFAULTS = {
        "osa_ip":   "192.168.1.112",
        "wg_ip":    "192.168.1.122",
        "scope_ip": "192.168.1.133",
        "ch1_name": "Ch 1",
        "ch2_name": "Electric pulse",   # current pulse to the amplifier
        "ch3_name": "Optical pulse",    # photodiode signal
        "ch4_name": "Ch 4",
    }

    def __init__(self, parent, log_queue: Queue):
        super().__init__(parent)
        self.log_queue = log_queue
        self.event_log = []       # all entries, also while paused
        self.log_paused = False

        self.osa_ip_var   = tk.StringVar(value=self.DEFAULTS["osa_ip"])
        self.wg_ip_var    = tk.StringVar(value=self.DEFAULTS["wg_ip"])
        self.scope_ip_var = tk.StringVar(value=self.DEFAULTS["scope_ip"])
        self.osc_ch1_name = tk.StringVar(value=self.DEFAULTS["ch1_name"])
        self.osc_ch2_name = tk.StringVar(value=self.DEFAULTS["ch2_name"])
        self.osc_ch3_name = tk.StringVar(value=self.DEFAULTS["ch3_name"])
        self.osc_ch4_name = tk.StringVar(value=self.DEFAULTS["ch4_name"])

        self.load_settings()
        self._build_ui()
        self.master.after(100, self._poll_log)

    def _settings_vars(self):
        """Which key in settings.json belongs to which Tk variable."""
        return {
            "osa_ip":   self.osa_ip_var,
            "wg_ip":    self.wg_ip_var,
            "scope_ip": self.scope_ip_var,
            "ch1_name": self.osc_ch1_name,
            "ch2_name": self.osc_ch2_name,
            "ch3_name": self.osc_ch3_name,
            "ch4_name": self.osc_ch4_name,
        }

    def _build_ui(self):
        frame_settings = tk.LabelFrame(self, text="Settings", padx=8, pady=10)
        frame_settings.grid(row=0, column=0, sticky="nsew", pady=6)
        frame_settings.columnconfigure(1, weight=1)   # log column grows with the window

        """ --- IP addresses --- """
        frame_ip = tk.LabelFrame(frame_settings, text="IP", padx=8, pady=10)
        frame_ip.grid(row=0, column=0, sticky="nsew", pady=6)
        for r, (text, var) in enumerate([("OSA IP:", self.osa_ip_var),
                                         ("Wavegen IP:", self.wg_ip_var),
                                         ("Scope IP:", self.scope_ip_var)]):
            ttk.Label(frame_ip, text=text).grid(row=r, column=0, sticky="ne")
            ttk.Entry(frame_ip, textvariable=var, width=16).grid(row=r, column=1, sticky="w")

        """ --- Scope channel names --- """
        frame_ch = tk.LabelFrame(frame_settings, text="Scope Channel names", padx=8, pady=10)
        frame_ch.grid(row=1, column=0, sticky="nsew", pady=6)
        for r, var in enumerate([self.osc_ch1_name, self.osc_ch2_name,
                                 self.osc_ch3_name, self.osc_ch4_name]):
            ttk.Label(frame_ch, text=f"Channel {r + 1}:").grid(row=r, column=0, sticky="ne")
            ttk.Entry(frame_ch, textvariable=var, width=16).grid(row=r, column=1, sticky="w")

        ttk.Button(frame_settings, text="Save Settings", command=self.save_settings)\
            .grid(row=2, column=0, sticky="w", pady=6)

        """ --- Event log (right side) --- """
        log_frame = ttk.LabelFrame(frame_settings, text="Event Log")
        log_frame.grid(row=0, column=1, rowspan=3, sticky="nsew", padx=(10, 0), pady=5)

        self.filter_var = tk.StringVar()
        ttk.Label(log_frame, text="Filter:").pack(anchor="nw", padx=5, pady=(5, 0))
        ttk.Entry(log_frame, textvariable=self.filter_var).pack(fill="x", padx=5)
        self.filter_var.trace_add("write", self.apply_filter_eventlog)

        self.log_text = tk.Text(log_frame, wrap="none", state="disabled")
        self.log_text.pack(fill="both", expand=True)

        self.pause_log_btn = tk.Button(log_frame, text="Pause Log", command=self.toggle_log_pause)
        self.pause_log_btn.pack(anchor="ne", padx=8, pady=(0, 4))

    """ --- Load / save settings --- """

    def load_settings(self):
        """Read settings.json if it exists. Missing entries keep their default."""
        if not SETTINGS_FILE.exists():
            return
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            for key, var in self._settings_vars().items():
                if key in data:
                    var.set(str(data[key]))
        except Exception as e:
            print(f"Could not load settings: {e}")

    def save_settings(self):
        """Write the current IPs and channel names to settings.json."""
        data = {key: var.get() for key, var in self._settings_vars().items()}
        try:
            with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            self.log("INFO", f"Settings saved to {SETTINGS_FILE}")
        except Exception as e:
            self.log("ERROR", f"Settings could not be saved: {e}")

    """ --- Event log --- """

    def log(self, level: str, message: str) -> None:
        """Put an entry with timestamp into the queue (used by the GUI)."""
        if self.log_queue is not None:
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self.log_queue.put((timestamp, level, message))

    def _poll_log(self):
        """
        Empty the queue every 100 ms. Accepts
          (timestamp, level, msg), (level, msg) or a plain string.
        """
        try:
            while True:
                item = self.log_queue.get_nowait()
                timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                level = "INFO"
                if isinstance(item, tuple):
                    if len(item) == 3:
                        timestamp, level, msg = item
                    elif len(item) == 2:
                        level, msg = item
                    else:
                        msg = item[0] if item else ""
                else:
                    msg = str(item)
                self._log_event(timestamp, level, msg)
        except Empty:
            pass
        finally:
            self.master.after(100, self._poll_log)

    def _log_event(self, timestamp: str, level: str, message: str) -> None:
        """Keep the entry, write it to the daily file and show it (if not paused)."""
        entry = f"[{timestamp}] [{level}] {message}\n"
        self.event_log.append(entry)
        self._write_log_file(entry)

        if not self.log_paused:
            self.log_text.config(state="normal")
            self.log_text.insert("end", entry)
            self.log_text.see("end")
            self.log_text.config(state="disabled")

    def _write_log_file(self, entry: str) -> None:
        """Append the entry to logs/eventlog_YYYYMMDD.txt."""
        try:
            LOG_DIR.mkdir(exist_ok=True)
            log_file = LOG_DIR / f"eventlog_{datetime.now().strftime('%Y%m%d')}.txt"
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(entry)
        except Exception as e:
            print(f"Could not write log file: {e}")

    def apply_filter_eventlog(self, *args):
        """Rebuild the view with only the entries that contain the filter text."""
        term = self.filter_var.get().lower()
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        for entry in self.event_log:
            if term in entry.lower():
                self.log_text.insert("end", entry)
        self.log_text.see("end")
        self.log_text.config(state="disabled")

    def toggle_log_pause(self):
        """Pause/resume the view. Entries are still collected in the background."""
        self.log_paused = not self.log_paused
        self.pause_log_btn.config(
            text=("Resume" if self.log_paused else "Pause") + " Log",
            bg=("orange" if self.log_paused else "SystemButtonFace"),
        )
        if not self.log_paused:
            # Rebuild everything after resume, so there are no double lines
            self.apply_filter_eventlog()
