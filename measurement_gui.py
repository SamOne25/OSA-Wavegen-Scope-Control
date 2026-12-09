# -*- coding: utf-8 -*-
"""
Created on Tue Jun 17 14:46:00 2025

@author: Sam

Measurement tab: runs the OSA (Anritsu MS9740A), the function generator
(Keysight 33500B) and the oscilloscope (Tektronix DPO7354) together.

Measurement modes (all of them run through single_sweep_thread in a background thread):
    Live Mode   - OSA in continuous sweep, get the spectrum every 200 ms, nothing is saved
    Single      - one spectrum at the current generator frequency
    FreqScan    - frequency list start/stop/step, one peak per frequency
    ParamScan   - table with any parameters, one row = one sweep
    TimeScan    - f1 and f2 in turns, asks after every round

Steps per sweep:
    set wavegen -> wait 0.2 s -> OSA *CLS, SSI, *OPC? -> read scope
    -> get OSA data (DCA?, DMA?) -> peak + metadata -> save_osa() at the end

GUI updates from the thread go through self.ma (= after) into the Tk main thread.
"""

import sys
import time
import threading
import traceback
from threading import Thread

import numpy as np
import matplotlib.pyplot as plt
import tkinter as tk
import tkinter.simpledialog as simpledialog
from tkinter import ttk, messagebox, filedialog, Toplevel
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.ticker import MaxNLocator, AutoMinorLocator, FormatStrFormatter
from scipy.signal import find_peaks

from helpers import (
    CreateToolTip,
    osa_total_power_from_array,
    get_freqlist,
    parse_number,
    meta_daten,
    freq_dist_convert,
    save_osa,
)


ALL_CHANNELS = ["CH1", "CH2", "CH3", "CH4"]
OSA_INSTRUMENT = "Anritsu MS9740A"


class MeasurementGUI(ttk.Frame):

    def __init__(self, parent, scope_ctrl=None, osa_ctrl=None, wavegen_ctrl=None,
                 settings_tab=None, log_queue=None):
        super().__init__(parent)

        """ --- Controllers --- """
        self.ma = self.master.after          # short name, used to run things in the GUI thread
        self.settings_tab = settings_tab
        self.log = settings_tab.log
        self.osa = osa_ctrl
        self.wg = wavegen_ctrl
        self.osc = scope_ctrl

        """ --- Connection and status --- """
        self.status_var = tk.StringVar(value="Status: Not connected")
        self.error_var = tk.StringVar(value="")
        self.osa_connection_state = tk.StringVar(value="disconnected")
        self.wg_connection_state = tk.StringVar(value="disconnected")
        self.osc_connection_state = tk.StringVar(value="disconnected")

        # Scope channels saved with each measurement. CH2 = electrical pulse, CH3 = optical pulse (photodiode)
        self.osc_active_ch = ["CH2", "CH3"]
        self.osc_rec_buttons = {}

        """ --- Parameter table (ParamScan) --- """
        self.param_columns = []   # column names
        self.param_values  = {}   # column name -> list of values
        self.param_vars    = {}   # column name -> linked Tk variable

        """ --- Sweep parameters OSA and wavegen --- """
        self.central_wl    = tk.DoubleVar(value=1548.5)
        self.span          = tk.StringVar(value="2")
        self.resolution    = tk.StringVar(value="0.1")
        self.integration   = tk.StringVar(value="1kHz")
        self.points        = tk.StringVar(value="501")
        self.smooth_points = tk.StringVar(value="OFF")
        self.reference_lvl = tk.DoubleVar(value=0.0)
        self.level_offset  = tk.DoubleVar(value=0.0)
        self.voltage_ps    = tk.StringVar(value="19.0")     # voltage of the lab power supply for the pulse driver, set by hand
        self.fiberlen      = tk.StringVar(value="~50000")   # only for the metadata
        self.pulse_width   = tk.DoubleVar(value=0.0)        # [ns]
        self.wg_vpp        = tk.DoubleVar(value=0.0)
        self.wg_offset     = tk.DoubleVar(value=0.0)

        self.debug_modus = tk.BooleanVar(value=False)

        """ --- Flags for the measurement flow --- """
        self.sweep_running  = False             # single sweep / TimeScan is running
        self.repeat_running = False             # live polling is running
        self.scan_running   = False             # FreqScan is running (also when paused)
        self.repeat_abort   = threading.Event() # stop for the single sweep
        self.scan_abort     = threading.Event() # stop for scans
        self.pause_event    = threading.Event() # pause in the FreqScan
        self.osa_lock       = threading.Lock()
        self.osa_live       = False
        self.scope_live     = False

        """ --- Plots --- """
        self.fig_spec, self.ax_spec = plt.subplots(figsize=(6, 4), dpi=150)
        self.fig_scan, self.ax_scan = plt.subplots(figsize=(6, 4), dpi=150)

        # Keep the last spectrum for switching dBm <-> linear
        self.last_wavelengths = np.array([])
        self.last_power_dbm   = np.array([])
        self.last_power_lin   = np.array([])
        self.current_plot_scale = "dBm"

        # Peak labels in the scan plot: 'wl', 'freq' or 'dist'
        self.peak_label_mode = tk.StringVar(value="wl")

        # Scan results [f, peak dBm, λ] - as lists and as array
        self._scan_freqs = []
        self._scan_peaks = []
        self._scan_wl = []
        self.scan_peak_array = None

        """ --- Peak display in the wavegen frame --- """
        self.current_peak_var = tk.StringVar(value="-- dBm @ -- nm, -- Hz")
        self._max_peak_dbm = -np.inf
        self.max_peak_var  = tk.StringVar()
        self._reset_max_peak()

        """ --- Current frequency --- """
        self.curr_freq_var = tk.DoubleVar(value=0.0)
        self.curr_freq_label_var = tk.StringVar(value=f"{self.curr_freq_var.get():.6f} Hz")
        self.curr_freq_var.trace_add("write", self._update_freq_label)

        """ --- Peak search in the scan tab --- """
        self.min_peak_var     = tk.DoubleVar(value=-70.0)   # minimum level [dBm]
        self.min_distance_var = tk.IntVar(value=1)          # minimum distance [points]
        self.show_peaks_only  = tk.BooleanVar(value=False)
        self.current_plot_fix = tk.BooleanVar(value=False)  # fixed y axis
        self.y_limit_top      = tk.DoubleVar(value=0.0)
        self.y_limit_bottom   = tk.DoubleVar(value=0.0)
        self.min_peak_var.trace_add("write", lambda *args: self._on_peak_params_changed())
        self.min_distance_var.trace_add("write", lambda *args: self._on_peak_params_changed())

        self.build_gui()
        self.update_conn_btn()
        self._update_conn_leds()
        self.update_channel_btn()

    # =========================================================================
    # Build the GUI
    # =========================================================================

    def build_gui(self):
        """ Main frame: controls on the left, plots on the right ──────────────"""
        main = tk.Frame(self)
        main.pack(fill="both", expand=True, padx=12, pady=8)
        main.columnconfigure(0, weight=1)
        main.columnconfigure(1, weight=2)
        for i in range(5):
            main.rowconfigure(i + 1, weight=1)

        self._build_top_bar(main)

        frame_left = tk.Frame(main)
        frame_left.grid(row=1, column=0, sticky="nsew", pady=6)
        self._build_osa_params(frame_left, row=0)
        self._build_wavegen_params(frame_left, row=1)
        self._build_status_control(frame_left, row=2)
        self._build_scan_frame(frame_left, row=3)
        self._build_scope_record(frame_left, row=4)

        frame_plots = tk.LabelFrame(main, text="Spec, Scan & Scope", padx=8, pady=10)
        frame_plots.grid(row=1, column=1, rowspan=5, sticky="nsew", padx=4)
        frame_plots.rowconfigure(0, weight=1)
        frame_plots.columnconfigure(0, weight=1)

        self.plot_tabs = ttk.Notebook(frame_plots)
        self.plot_tabs.grid(row=0, column=0, sticky="nsew")
        self._build_spec_tab()
        self._build_scan_tab()
        self._build_scope_tab()
        self._build_param_tab()

    def _build_top_bar(self, main):
        """ Connect button, status LEDs, debug button ─────────────────────────"""
        frame_top = tk.Frame(main)
        frame_top.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))

        self.connect_all_btn = tk.Button(frame_top, text="Connect all", width=15,
                                         command=self.toggle_connection)
        self.connect_all_btn.grid(row=0, column=0, padx=(10, 0))

        # LEDs, a click connects/disconnects this one device
        leds = [("OSA:",          1, self.toggle_osa_connection),
                ("Wavegen:",      3, self.toggle_wg_connection),
                ("Oscilloscope:", 5, self.toggle_osc_connection)]
        lbls = []
        for text, col, cmd in leds:
            tk.Label(frame_top, text=text).grid(row=0, column=col, sticky="e", padx=(20, 2))
            lbl = tk.Label(frame_top, text="●", fg="red", font=("Arial", 14))
            lbl.grid(row=0, column=col + 1, padx=(4, 10))
            lbl.bind("<Button-1>", lambda e, c=cmd: c())
            lbls.append(lbl)
        self.osa_status_lbl, self.wg_status_lbl, self.scope_status_lbl = lbls

        self.debug_btn = tk.Button(frame_top, text="Debug Modus: Off", width=15,
                                   command=self.toggle_debugmodus)
        self.debug_btn.grid(row=0, column=14, sticky="e", padx=(10, 0))

    def _build_osa_params(self, parent, row):
        """ OSA sweep parameters ───────────────────────────────────────────────"""
        frame = tk.LabelFrame(parent, text="Sweep Parameters", padx=8, pady=10)
        frame.grid(row=row, column=0, sticky="nsew", pady=6)
        for c in range(2):
            frame.columnconfigure(c * 2, weight=0)
            frame.columnconfigure(c * 2 + 1, weight=1)

        # (label, variable, widget type, options, setter, getter)
        self.parameters = [
            ("Central WL [nm]:",     self.central_wl,    "entry", {"min": 800, "max": 1700},                  self.osa.set_central_wl,    self.osa.get_central_wl),
            ("Span [nm]:",           self.span,          "combo", {"values": self.osa.spans},                 self.osa.set_span,          self.osa.get_span),
            ("Resolution [nm]:",     self.resolution,    "combo", {"values": self.osa.resolutions},           self.osa.set_resolution,    self.osa.get_resolution),
            ("Integration:",         self.integration,   "combo", {"values": self.osa.integrations},          self.osa.set_integration,   self.osa.get_integration),
            ("Sampling Points:",     self.points,        "combo", {"values": self.osa.samp_points},           self.osa.set_samp_points,   self.osa.get_samp_points),
            ("Reference LvL [dBm]:", self.reference_lvl, "spin",  {"from_": -90, "to": 30, "increment": 1},  self.osa.set_reference_lvl, self.osa.get_reference_lvl),
            ("Level Offset [dB]:",   self.level_offset,  "spin",  {"from_": -30, "to": 30, "increment": 1},  self.osa.set_level_offset,  self.osa.get_level_offset),
            ("Smooth:",              self.smooth_points, "combo", {"values": self.osa.smt_points},            self.osa.set_smoothing,     self.osa.get_smoothing),
        ]

        # Two parameters per row. Enter or leaving the field sends the value to the OSA.
        for idx, (label_text, var, wtype, opts, setter, getter) in enumerate(self.parameters):
            r = idx // 2
            col = (idx % 2) * 2
            tk.Label(frame, text=label_text).grid(row=r, column=col, sticky="e", padx=4, pady=4)

            if wtype == "entry":
                entry = tk.Entry(frame, textvariable=var, width=10)
                entry.grid(row=r, column=col + 1, sticky="w", padx=4, pady=4)
                CreateToolTip(entry, f"Valid {opts['min']}–{opts['max']} nm")
                entry.bind("<Return>",   lambda e, fn=setter, v=var: fn(float(v.get())))
                entry.bind("<FocusOut>", lambda e, fn=setter, v=var: fn(float(v.get())))

            elif wtype == "combo":
                # Span can be typed in freely, the others only from the list
                state = "normal" if label_text == "Span [nm]:" else "readonly"
                combo = ttk.Combobox(frame, values=opts["values"], textvariable=var, width=10, state=state)
                combo.grid(row=r, column=col + 1, sticky="w", padx=4, pady=4)
                combo.bind("<<ComboboxSelected>>", lambda e, fn=setter, v=var: fn(v.get()))
                if state == "normal":
                    combo.bind("<Return>",   lambda e, fn=setter, v=var: fn(v.get()))
                    combo.bind("<FocusOut>", lambda e, fn=setter, v=var: fn(v.get()))

            elif wtype == "spin":
                spin = tk.Spinbox(frame, from_=opts["from_"], to=opts["to"], increment=opts["increment"],
                                  textvariable=var, width=10)
                spin.grid(row=r, column=col + 1, sticky="w", padx=4, pady=4)
                spin.bind("<Return>",   lambda e, fn=setter, v=var: fn(float(v.get())))
                spin.bind("<FocusOut>", lambda e, fn=setter, v=var: fn(float(v.get())))

    def _build_wavegen_params(self, parent, row):
        """ Wavegen parameters, fine frequency steps, peak display ────────────"""
        frame = tk.LabelFrame(parent, text="Wavegen Parameter", padx=8, pady=10)
        frame.grid(row=row, column=0, sticky="nsew", pady=6)

        # Power supply voltage and fiber length are not sent anywhere, they only go into the metadata
        tk.Label(frame, text="Voltage PS(not wavegen) [V]:").grid(row=0, column=0, sticky="e", padx=(20, 2))
        tk.Entry(frame, textvariable=self.voltage_ps, width=8).grid(row=0, column=1, sticky="w")
        tk.Label(frame, text="Fiber Len [m]:").grid(row=0, column=2, sticky="e", padx=(20, 2))
        tk.Entry(frame, textvariable=self.fiberlen, width=8).grid(row=0, column=3, sticky="w")

        # These fields go straight to the generator
        wg_fields = [
            ("Pulse Width [ns]:",  self.pulse_width,   1, 0, self._on_pulsewidth_change, "pulse_width_entry"),
            ("VPP [V]:",           self.wg_vpp,        1, 2, self._on_vpp_change,        "wg_vpp_entry"),
            ("Offset [V]:",        self.wg_offset,     2, 0, self._on_offset_change,     "wg_offset_entry"),
            ("Current Freq (Hz):", self.curr_freq_var, 2, 2, self._on_freq_change,       "curr_freq_entry"),
        ]
        for text, var, r, c, handler, attr in wg_fields:
            tk.Label(frame, text=text).grid(row=r, column=c, sticky="e", padx=(10, 2))
            entry = tk.Entry(frame, textvariable=var, width=12)
            entry.grid(row=r, column=c + 1, sticky="w")
            entry.bind("<Return>", handler)
            entry.bind("<FocusOut>", handler)
            setattr(self, attr, entry)

        """ --- Change the frequency in fixed steps --- """
        self.adj_frame = tk.LabelFrame(frame, text="Adjust Frequency", padx=5, pady=5)
        self.adj_frame.grid(row=3, column=0, columnspan=4, sticky="ew", padx=4, pady=4)
        steps = [(-10, 10), (-1, 1), (-0.1, 0.1), (-0.01, 0.01), (-0.001, 0.001)]
        for col, (neg, pos) in enumerate(steps):
            tk.Button(self.adj_frame, text=f"{neg:+}Hz", width=6,
                      command=lambda s=neg: self.adjust_scan_freq(s)).grid(row=0, column=col, padx=2, pady=2)
            tk.Button(self.adj_frame, text=f"{pos:+}Hz", width=6,
                      command=lambda s=pos: self.adjust_scan_freq(s)).grid(row=1, column=col, padx=2, pady=2)
        tk.Button(self.adj_frame, text="×10", width=6,
                  command=lambda: self.scale_scan_freq(10)).grid(row=0, column=len(steps), padx=6, pady=2)
        tk.Button(self.adj_frame, text="÷10", width=6,
                  command=lambda: self.scale_scan_freq(0.1)).grid(row=1, column=len(steps), padx=6, pady=2)

        """ --- Current and max peak (only in live mode) --- """
        tk.Label(self.adj_frame, text="Current Peak:", fg="darkgreen")\
            .grid(row=2, column=0, columnspan=2, sticky="e", padx=4, pady=2)
        tk.Label(self.adj_frame, textvariable=self.current_peak_var, fg="darkgreen")\
            .grid(row=2, column=2, columnspan=4, sticky="w", padx=4, pady=2)
        tk.Label(self.adj_frame, text="Max Peak:", fg="darkred")\
            .grid(row=3, column=0, columnspan=2, sticky="e", padx=4, pady=2)
        tk.Label(self.adj_frame, textvariable=self.max_peak_var, fg="darkred")\
            .grid(row=3, column=2, columnspan=4, sticky="w", padx=4, pady=2)
        tk.Button(self.adj_frame, text="Reset Max", width=10, command=self._reset_max_peak)\
            .grid(row=3, column=6, padx=4, pady=4, sticky="w")

    def _build_status_control(self, parent, row):
        """ Single sweep, live mode, progress, status ─────────────────────────"""
        frame = tk.LabelFrame(parent, text="Control & Status", padx=8, pady=10)
        frame.grid(row=row, column=0, sticky="nsew", pady=6)

        self.single_btn = ttk.Button(frame, text="Single Sweep", command=self.single_sweep)
        self.single_btn.grid(row=0, column=0, pady=(4, 0))
        self.osa_live_btn = tk.Button(frame, text="Live Mode OFF", bg="lightgray", command=self.toggle_osa_live)
        self.osa_live_btn.grid(row=0, column=1, pady=(4, 0))

        self.progressbar = ttk.Progressbar(frame, mode="determinate", length=400)
        self.progressbar.grid(row=1, column=0, columnspan=4, pady=(4, 0))

        tk.Label(frame, textvariable=self.status_var, fg="blue").grid(row=2, column=0, columnspan=4)
        tk.Label(frame, textvariable=self.error_var, fg="red").grid(row=3, column=0, columnspan=4)

    def _build_scan_frame(self, parent, row):
        """ Scans with the wavegen: tabs Scan, List, TimeScan ─────────────────"""
        self.scan_frame = tk.LabelFrame(parent, text="Scan via Wavegen", padx=6, pady=6)
        self.scan_frame.grid(row=row, column=0, sticky="ew", pady=6)

        self.scan_notebook = ttk.Notebook(self.scan_frame)
        self.scan_notebook.grid(row=0, column=0, columnspan=4, sticky="nsew")

        self.tab_gen_ctrl = ttk.Frame(self.scan_notebook)
        self.list_tab     = ttk.Frame(self.scan_notebook)
        self.tab_timescan = ttk.Frame(self.scan_notebook)
        self.scan_notebook.add(self.tab_gen_ctrl, text="Scan")
        self.scan_notebook.add(self.list_tab,     text="List")
        self.scan_notebook.add(self.tab_timescan, text="TimeScan")

        """ --- Tab Scan (FreqScan) --- """
        for r, (label, attr, default) in enumerate([
            ("Start Freq (Hz):", "scan_start", "4000"),
            ("End   Freq (Hz):", "scan_end",   "5000"),
            ("Step  (Hz):",      "scan_step",  "0.1"),
        ]):
            tk.Label(self.tab_gen_ctrl, text=label).grid(row=r, column=0, sticky="e", padx=4, pady=2)
            ent = tk.Entry(self.tab_gen_ctrl, width=12)
            ent.insert(0, default)
            ent.grid(row=r, column=1, sticky="w", padx=4, pady=2)
            setattr(self, attr, ent)

        self.scan_btn = tk.Button(self.tab_gen_ctrl, text="Run/Pause", bg="green", fg="white",
                                  command=self.toggle_scan_run_pause)
        self.scan_btn.grid(row=0, column=2, padx=6, pady=4, sticky="w")
        self.stop_btn = tk.Button(self.tab_gen_ctrl, text="Stop Scan", bg="red", fg="white",
                                  command=self.stop_scan)
        self.stop_btn.grid(row=1, column=2, padx=6, pady=4, sticky="w")
        self.curr_freq_display = tk.Label(self.tab_gen_ctrl, textvariable=self.curr_freq_label_var, fg="blue")
        self.curr_freq_display.grid(row=2, column=2, sticky="e", padx=4, pady=2)

        """ --- Tab List (ParamScan) --- """
        # Shows the list exported from the Parameter Scan tab, read only
        ttk.Button(self.list_tab, text="Sweep list + Save", command=self._run_param_scan)\
            .grid(row=0, column=0, padx=6)
        self.scan_list_text = tk.Text(self.list_tab, wrap="none", state="disabled", height=10, width=35)
        self.scan_list_text.grid(row=1, column=0, sticky="nsew", padx=6, pady=4)
        vsb = ttk.Scrollbar(self.list_tab, orient="vertical", command=self.scan_list_text.yview)
        self.scan_list_text.configure(yscrollcommand=vsb.set)
        vsb.grid(row=1, column=1, sticky="ns", pady=4)

        """ --- Tab TimeScan --- """
        for r, (label, attr, default) in enumerate([
            ("Frequency 1 [Hz]:", "ts_freq1",    "204445.48"),
            ("Frequency 2 [Hz]:", "ts_freq2",    "204440.2"),
            ("Interval [s]:",     "ts_interval", "1.0"),
        ]):
            ttk.Label(self.tab_timescan, text=label).grid(row=r, column=0, sticky="e", padx=4, pady=2)
            ent = ttk.Entry(self.tab_timescan, width=12)
            ent.insert(0, default)
            ent.grid(row=r, column=1, sticky="w", padx=4, pady=2)
            setattr(self, attr, ent)

        self.ts_start_btn = tk.Button(self.tab_timescan, text="Start TimeScan", bg="green", fg="white",
                                      command=self.start_timescan)
        self.ts_start_btn.grid(row=3, column=0, padx=4, pady=6, sticky="ew")
        self.ts_stop_btn = tk.Button(self.tab_timescan, text="Stop", bg="red", fg="white",
                                     command=self.stop_timescan)
        self.ts_stop_btn.grid(row=3, column=1, padx=4, pady=6, sticky="ew")

    def _build_scope_record(self, parent, row):
        """ Scope channels that are saved with every measurement ───────────────"""
        frame = tk.LabelFrame(parent, text="Record Oscilloscope", padx=8, pady=10)
        frame.grid(row=row, column=0, sticky="nsew", pady=6)
        tk.Label(frame, text="Channels to save:").grid(row=0, column=0, sticky="e", padx=(20, 2))
        for i, ch in enumerate(range(1, 5)):
            btn = tk.Button(frame, text=f"CH{ch}", bg="red", width=6,
                            command=lambda c=ch: self._toggle_record_ch(c))
            btn.grid(row=0, column=1 + i, padx=2)
            self.osc_rec_buttons[ch] = btn

    def _build_spec_tab(self):
        """ Plot tab Spec: current spectrum ───────────────────────────────────"""
        self.tab_spec_plot = ttk.Frame(self.plot_tabs)
        self.plot_tabs.add(self.tab_spec_plot, text="Spec")

        self.canvas_spec = FigureCanvasTkAgg(self.fig_spec, master=self.tab_spec_plot)
        self.canvas_spec.get_tk_widget().grid(row=0, column=0, columnspan=5, sticky="w")

        # Fixed y limits (otherwise automatic)
        ttk.Checkbutton(self.tab_spec_plot, text="Y Fixlimits", variable=self.current_plot_fix)\
            .grid(row=1, column=0, sticky="w", padx=4, pady=4, rowspan=2)
        tk.Label(self.tab_spec_plot, text="Top limit Y:").grid(row=1, column=1, sticky="w", padx=(20, 2))
        self.y_limit_top_entry = tk.Entry(self.tab_spec_plot, textvariable=self.y_limit_top, width=8)
        self.y_limit_top_entry.grid(row=1, column=2, sticky="w")
        tk.Label(self.tab_spec_plot, text="Bottom limit Y:").grid(row=2, column=1, sticky="w", padx=(20, 2))
        self.y_limit_bottom_entry = tk.Entry(self.tab_spec_plot, textvariable=self.y_limit_bottom, width=8)
        self.y_limit_bottom_entry.grid(row=2, column=2, sticky="w")

        self.toggle_plot_btn = ttk.Button(self.tab_spec_plot, text="Linear", command=self._toggle_plot_scale)
        self.toggle_plot_btn.grid(row=1, column=3, sticky="ne", padx=10, pady=(0, 10))

    def _build_scan_tab(self):
        """ Plot tab Scan: peak vs. frequency, peak settings, table ───────────"""
        self.scan_tab = ttk.Frame(self.plot_tabs)
        self.plot_tabs.add(self.scan_tab, text="Scan")
        self.scan_tab.columnconfigure(0, weight=1)
        self.scan_tab.rowconfigure(0, weight=3)
        self.scan_tab.rowconfigure(1, weight=0)
        self.scan_tab.rowconfigure(2, weight=2)

        """ --- Plot --- """
        plot_frame = ttk.Frame(self.scan_tab, padding=(8, 6))
        plot_frame.grid(row=0, column=0, columnspan=2, sticky="nsew")
        plot_frame.rowconfigure(0, weight=1)
        plot_frame.columnconfigure(0, weight=1)
        self.canvas_scan = FigureCanvasTkAgg(self.fig_scan, master=plot_frame)
        self.canvas_scan.get_tk_widget().grid(row=0, column=0, sticky="nsew")

        """ --- Peak search settings --- """
        controls = ttk.Frame(self.scan_tab, padding=(8, 0))
        controls.grid(row=1, column=0, sticky="ew")
        for i in range(7):
            controls.columnconfigure(i, weight=1)

        ttk.Label(controls, text="Min. Peak [dBm]:").grid(row=0, column=0, sticky="e", padx=(0, 6))
        entr_min_peak = ttk.Entry(controls, textvariable=self.min_peak_var, width=8)
        entr_min_peak.grid(row=0, column=1, sticky="w", padx=(0, 12))
        entr_min_peak.bind("<Return>",   lambda e: self._on_peak_params_changed())
        entr_min_peak.bind("<FocusOut>", lambda e: self._on_peak_params_changed())

        tk.Scale(controls, variable=self.min_distance_var, from_=1, to=20, resolution=1,
                 orient="horizontal", label="Min. distance [points]",
                 command=lambda v: self._on_peak_params_changed())\
            .grid(row=0, column=2, columnspan=2, sticky="ew", padx=(0, 12))

        ttk.Checkbutton(controls, text="Show peaks only", variable=self.show_peaks_only,
                        command=self._refresh_scan_table).grid(row=0, column=4, sticky="w", padx=(0, 12))

        self.peak_label_btn = ttk.Button(controls, text=self._peak_label_text(),
                                         command=self._toggle_peak_label_mode)
        self.peak_label_btn.grid(row=0, column=5, sticky="w", padx=(0, 12))

        ttk.Button(controls, text="Delete data", command=self.delete_scan_data)\
            .grid(row=0, column=6, sticky="w", padx=(0, 12))

        """ --- Table --- """
        table_frame = ttk.Frame(self.scan_tab, padding=(8, 6))
        table_frame.grid(row=2, column=0, sticky="nsew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)

        self.scan_table = ttk.Treeview(table_frame, columns=("frequency", "peak", "wavelength"),
                                       show="headings", height=8)
        self.scan_table.grid(row=0, column=0, sticky="nsew")
        for col, text, width in [("frequency", "Freq (Hz)", 120),
                                 ("peak", "Peak (dBm)", 100),
                                 ("wavelength", "WL (nm)", 100)]:
            self.scan_table.heading(col, text=text)
            self.scan_table.column(col, anchor="e", width=width)

        vsb = ttk.Scrollbar(table_frame, orient="vertical", command=self.scan_table.yview)
        hsb = ttk.Scrollbar(table_frame, orient="horizontal", command=self.scan_table.xview)
        self.scan_table.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")

    def _build_scope_tab(self):
        """ Plot tab Scope: live, snap, save ───────────────────────────────────"""
        self.osc_tab = ttk.Frame(self.plot_tabs)
        self.plot_tabs.add(self.osc_tab, text="Scope")
        self.osc_tab.rowconfigure(0, weight=0)
        self.osc_tab.rowconfigure(1, weight=3)

        frame_ctrl = ttk.Frame(self.osc_tab, padding=8)
        frame_ctrl.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        self.scope_live_btn = tk.Button(frame_ctrl, text="Live", command=self._toggle_scope_live)
        btn_snap = ttk.Button(frame_ctrl, text="Snap", command=self._scope_snap)
        btn_save = ttk.Button(frame_ctrl, text="Save selected channels", command=self._scope_save_selected)
        lbl_show = ttk.Label(frame_ctrl, text="Show")
        for w in (self.scope_live_btn, btn_snap, btn_save, lbl_show):
            w.pack(side="left", padx=4)

        plot_frame = ttk.Frame(self.osc_tab, padding=8)
        plot_frame.grid(row=1, column=1, sticky="nsew")
        plot_frame.columnconfigure(0, weight=1)
        plot_frame.rowconfigure(0, weight=1)
        self.osc_fig = plt.Figure(figsize=(6, 4), dpi=150)
        self.osc_ax  = self.osc_fig.add_subplot(111)
        self.osc_canvas = FigureCanvasTkAgg(self.osc_fig, master=plot_frame)
        self.osc_canvas.get_tk_widget().grid(row=0, column=0, sticky="nsew")

    def _build_param_tab(self):
        """ Plot tab Parameter Scan: table for the ParamScan ──────────────────"""
        self.param_tab = ttk.Frame(self.plot_tabs)
        self.plot_tabs.add(self.param_tab, text="Parameter Scan")

        btn_frame = ttk.Frame(self.param_tab)
        btn_frame.grid(row=0, column=0, padx=5, pady=5, sticky="w")
        for text, cmd in [("Add Parameter",        self._open_add_param_window),
                          ("Add Limits and Steps", self._open_limits_window),
                          ("Export to Scan Tab",   self._export_to_scan_tab),
                          ("Delete Column",        self._delete_column),
                          ("Delete Row",           self._delete_row),
                          ("Delete Table",         self._delete_table)]:
            ttk.Button(btn_frame, text=text, command=cmd).pack(side="left", padx=5)

        self.param_table = ttk.Treeview(self.param_tab, columns=(), show="headings", height=8)
        self.param_table.grid(row=1, column=0, sticky="nsew", padx=5, pady=5)
        self.param_tab.rowconfigure(1, weight=1)
        self.param_tab.columnconfigure(0, weight=1)

        # Edit cells with a double click
        self.param_table.bind("<Double-1>", self._on_cell_double_click)
        self._editing_entry = None

    # =========================================================================
    # Oscilloscope tab
    # =========================================================================

    def _toggle_scope_live(self):
        if self.scope_live:
            self.scope_live = False
            self.scope_live_btn.config(text="Live", bg="SystemButtonFace")
        else:
            self.scope_live = True
            self.scope_live_btn.config(text="Stop Live", bg="yellow")
            self._poll_scope()

    def _plot_scope_array(self, scope_array, title):
        """Plot the selected channels from the scope array (column 0 = time)."""
        self.osc_ax.clear()
        time_axis = scope_array[:, 0]
        for ch_label in self.osc_active_ch:
            col_idx = ALL_CHANNELS.index(ch_label) + 1
            self.osc_ax.plot(time_axis, scope_array[:, col_idx], label=ch_label)
        self.osc_ax.set_title(title)
        self.osc_ax.set_xlabel("Time [s]")
        self.osc_ax.set_ylabel("Voltage [V]")
        self.osc_ax.legend(loc='upper right')

    def _poll_scope(self):
        """Scope live: get and plot the active channels every 200 ms."""
        if not self.scope_live:
            return
        if not self.osc_active_ch:
            self.error_var.set("Scope live error: no channels selected")
            return
        try:
            scope_array = self.osc.get_osc_all_active_traces(self.osc_active_ch)
            if scope_array is None:
                raise RuntimeError("no data returned from scope controller")
            self._plot_scope_array(scope_array, "Scope Live")
            self.osc_ax.grid(True)
            self.osc_canvas.draw()
        except Exception as e:
            self.error_var.set(f"Scope live error: {e}")
        self.after(200, self._poll_scope)

    def _scope_snap(self):
        """Get all selected channels once, plot them and keep them for 'Save'."""
        if self.scope_live:
            self.scope_live = False
            self.scope_live_btn.config(text="Live", bg="SystemButtonFace")
        if not self.osc_active_ch:
            messagebox.showwarning("No Channels", "Please select at least one channel to snapshot.")
            return
        # Columns: time, CH1..CH4 (channels not selected are NaN)
        self.snap_data = self.osc.get_osc_all_active_traces(self.osc_active_ch)
        self._plot_scope_array(self.snap_data, "Oscilloscope Snapshot")
        self.osc_canvas.draw()

    def _scope_save_selected(self):
        """Save the last snap as .npz (you pick the file name)."""
        if not hasattr(self, "snap_data"):
            messagebox.showwarning("No data", "No snapshot to save.")
            return
        fn = filedialog.asksaveasfilename(defaultextension=".npz", filetypes=[("NumPy", "*.npz")])
        if fn:
            np.savez_compressed(fn, data=self.snap_data)
            messagebox.showinfo("Saved", f"Snapshot saved to\n{fn}")

    def _toggle_record_ch(self, ch):
        """Select/deselect a channel for recording during measurements."""
        label = f"CH{ch}"
        if label in self.osc_active_ch:
            self.osc_active_ch.remove(label)
            self.osc_rec_buttons[ch].config(bg="red")
            self.log("INFO", f"{label} Aufnahme AUS")
        else:
            self.osc_active_ch.append(label)
            self.osc_rec_buttons[ch].config(bg="green")
            self.log("INFO", f"{label} Aufnahme AN")
        print("Aktive Kanäle:", self.osc_active_ch)

    def update_channel_btn(self):
        for ch, btn in self.osc_rec_buttons.items():
            if f"CH{ch}" in self.osc_active_ch:
                btn.config(bg="green", fg="white")
            else:
                btn.config(bg="red", fg="white")

    # =========================================================================
    # Connections
    # =========================================================================

    def _toggle_single_connection(self, ctrl, state_var, name):
        """Connect or disconnect a single device (click on the LED)."""
        if state_var.get() == "connected":
            try:
                ctrl.disconnect()
            except Exception as e:
                messagebox.showerror(f"{name} Error", f"Disconnect fehlgeschlagen: {e}")
            state_var.set("disconnected")
        else:
            try:
                # OSA and wavegen return the IDN string, the scope returns True/False
                if not ctrl.connect():
                    raise RuntimeError("Unknown error")
                state_var.set("connected")
            except Exception as e:
                messagebox.showerror(f"{name} Error", f"Connect fehlgeschlagen: {e}")
        self.update_conn_btn()
        self._update_conn_leds()

    def toggle_osa_connection(self):
        self._toggle_single_connection(self.osa, self.osa_connection_state, "OSA")

    def toggle_wg_connection(self):
        self._toggle_single_connection(self.wg, self.wg_connection_state, "Wavegen")

    def toggle_osc_connection(self):
        self._toggle_single_connection(self.osc, self.osc_connection_state, "Scope")

    def toggle_connection(self):
        """'Connect all': connect OSA, wavegen and scope, or disconnect all of them."""
        try:
            if not self.osa:
                raise RuntimeError("Kein OSA-Controller vorhanden")
            if not self.wg:
                raise RuntimeError("Kein Wavegen-Controller vorhanden")
            if not self.osc:
                raise RuntimeError("Kein Scope-Controller vorhanden")

            if self.osa_connection_state.get() == "disconnected":
                self.osa.connect()
                self.osa_connection_state.set('connected')
                self.wg.connect()
                self.wg_connection_state.set('connected')
                # The scope is optional, it works without it too
                if self.osc.connect():
                    self.osc_connection_state.set('connected')
                # Read the parameters a bit later, without blocking the GUI
                self.after(200, self._post_connect_setup)
            else:
                self.osa.disconnect()
                self.wg.disconnect()
                self.osc.disconnect()
                for state in (self.osa_connection_state, self.wg_connection_state, self.osc_connection_state):
                    state.set("disconnected")
                print(">> disconnected.")
            self.update_conn_btn()
            self._update_conn_leds()
        except Exception:
            err = traceback.format_exc()
            print(err, file=sys.stderr)
            messagebox.showerror("Connect-Fehler", err)

    def _post_connect_setup(self):
        """After connecting, load the current device settings into the GUI."""
        try:
            self.read_all_params_osa()
            self.read_all_params_wg()
            self.update_conn_btn()
            self._update_conn_leds()
        except Exception:
            err = traceback.format_exc()
            print(err, file=sys.stderr)
            messagebox.showerror("Setup-Fehler", err)

    def _update_conn_leds(self):
        """LEDs green = connected, red = disconnected."""
        for state, lbl in [(self.osa_connection_state, self.osa_status_lbl),
                           (self.wg_connection_state,  self.wg_status_lbl),
                           (self.osc_connection_state, self.scope_status_lbl)]:
            lbl.config(fg="green" if state.get() == "connected" else "red")

    def update_conn_btn(self):
        """The 'Connect all' button follows the OSA status."""
        if self.osa_connection_state.get() == "connected":
            self.connect_all_btn.config(text="Disconnect", bg="green", fg="white")
        else:
            self.connect_all_btn.config(text="Connect all", bg="red", fg="white")

    def read_all_params_wg(self):
        """Read pulse width, frequency, offset and Vpp from the generator."""
        self.osa._log("INFO FROM FUNC: 'read_all_params_wg()'", "got called")
        if not self.wg:
            return
        try:
            self.pulse_width.set(self.wg.get_pulse_width() * 1e9)   # s -> ns
            self.curr_freq_var.set(self.wg.get_frequency())
            self.wg_offset.set(self.wg.get_offset())
            self.wg_vpp.set(self.wg.get_vpp())
            self.status_var.set("WG Parameters loaded.")
        except Exception as e:
            self.error_var.set(f"WG Read failed: {e}")

    def read_all_params_osa(self):
        """Read all sweep parameters from the OSA with the getters in self.parameters."""
        if not self.osa:
            return
        try:
            for label_text, var, wtype, opts, setter, getter in self.parameters:
                raw_value = getter()
                # Span and points come back as float, the dropdown has whole numbers
                if label_text in ("Span [nm]:", "Sampling Points:"):
                    display_value = str(int(raw_value))
                else:
                    display_value = raw_value
                var.set(display_value)
                self.osa._log("INFO FROM FUNC: 'read_all_params_osa()'", f"Set {var.get()} to {display_value}")
            self.status_var.set("OSA Parameters loaded.")
        except Exception as e:
            self.error_var.set(f"OSA Read failed: {e}")

    def toggle_debugmodus(self):
        """Debug mode: live mode without commands to the OSA (for testing the GUI)."""
        enabled = self.debug_modus.get()
        self.debug_modus.set(not enabled)
        if not enabled:
            self.debug_btn.config(text="Debugmodus ON", bg="yellow", fg="black")
        else:
            self.debug_btn.config(text="Debugmodus OFF", bg="SystemButtonFace", fg="black")

    # =========================================================================
    # Live Mode
    # =========================================================================

    def toggle_osa_live(self):
        """
        Live mode on/off.
        On:  OSA in continuous sweep (*CLS, SRT) and start polling every 200 ms.
        Off: stop polling and stop the sweep.
        """
        self.osa_live = not self.osa_live
        if self.osa_live:
            if not self.debug_modus.get():
                self.osa.clear_status()
                self.osa.repeat_mode()
            self.repeat_running = True
            self.ma(0, self._osa_poll_loop)
            self.osa_live_btn.config(text="Live Mode ON", bg="yellow")
        else:
            self.repeat_running = False
            try:
                self.osa.stop_sweep()
            except Exception:
                pass
            self.osa_live_btn.config(text="Live Mode OFF", bg="lightgray")

    def _osa_poll_loop(self, freq_text=None, i=0):
        """
        Live polling: get the spectrum, show current and max peak, plot it.
        The generator frequency is only read every 10th round.
        """
        if not self.repeat_running:
            return
        try:
            with self.osa_lock:
                start_wl, stop_wl, npts = self.osa.get_data_count()
                dbm = np.array(self.osa.fetch_data())
            wl = np.linspace(start_wl, stop_wl, npts)
            lin = 10 ** (dbm / 10)   # dBm -> mW

            if i % 10 == 0:
                try:
                    freq_text = f"{self.wg.get_frequency():.6f} Hz"
                except Exception:
                    pass

            idx = int(np.nanargmax(dbm))
            cur_dbm, cur_wl = dbm[idx], wl[idx]
            peak_str = f"{cur_dbm:.2f} dBm @ {cur_wl:.6f} nm, {freq_text}"
            self.current_peak_var.set(peak_str)
            if cur_dbm > self._max_peak_dbm:
                self._max_peak_dbm = cur_dbm
                self.max_peak_var.set(peak_str)

            self.plot_results(wl, lin, dbm, live=True)
        except Exception as e:
            self.error_var.set(f"Polling-Error: {e}")

        self.after(200, lambda: self._osa_poll_loop(freq_text, i + 1))

    def _reset_max_peak(self):
        self._max_peak_dbm = -np.inf
        self.max_peak_var.set("-- dBm @ -- nm, -- Hz")

    # =========================================================================
    # Start / stop measurements
    # =========================================================================

    def set_button_states(self, mode="stopped"):
        """Single sweep button: 'Stop' while sweeping, otherwise 'Single Sweep'."""
        if mode == "single":
            self.single_btn.config(text="Stop", state="normal")
        else:
            self.single_btn.config(text="Single Sweep", state="normal")

    def single_sweep(self, freqlist=None):
        """
        Start a single sweep. If one is already running, stop it:
        the OSA still finishes its sweep, but nothing is saved.
        """
        self.osa._log("BUTTON", "Single Sweep Button pressed")
        if self.sweep_running:
            self.repeat_abort.set()
            self.set_button_states("stopped")
            self.status_var.set("Sweep stopped.")
            return

        try:
            freq = self.wg.get_frequency()
        except Exception:
            freq = 0.0
        freq = round(freq, 3)
        self.curr_freq_var.set(freq)
        self.status_var.set(f"Single Sweep @ {freq:.6f} Hz")

        self.sweep_running = True
        self.repeat_abort.clear()
        self.set_button_states("single")
        self.progressbar["value"] = 0

        threading.Thread(target=self.single_sweep_thread, args=(freqlist,), daemon=True).start()

    def toggle_scan_run_pause(self):
        """Run/Pause button: starts the FreqScan, or pauses/resumes it."""
        if not self.scan_running:
            return self.start_freqscan()
        if not self.pause_event.is_set():
            self.pause_event.set()
            self.scan_btn.config(text="Run/Pause", bg="yellow", fg="black")
            self.status_var.set("Scan paused")
        else:
            self.pause_event.clear()
            self.scan_btn.config(text="Run/Pause", bg="green", fg="white")

    def start_freqscan(self):
        """Start the FreqScan with start/stop/step from the Scan tab (live mode has to be on)."""
        self.osa._log("Button", "Start Scan")
        if not self.osa_live:
            messagebox.showerror("Error", "Enable Live Mode first!")
            return
        try:
            freqlist = get_freqlist(float(self.scan_start.get()),
                                    float(self.scan_end.get()),
                                    float(self.scan_step.get()))
        except ValueError:
            messagebox.showerror("Scan error", "Invalid frequency parameters")
            return

        self.scan_abort.clear()
        self.pause_event.clear()
        self.scan_running = True
        self.scan_btn.config(bg="green", fg="white")

        # Stop live polling, the sweep thread takes over the OSA
        self.repeat_abort.set()
        self.repeat_running = False

        # Clear the scan plot and set the x axis to the scan range
        self._scan_freqs.clear()
        self._scan_peaks.clear()
        self._scan_wl.clear()
        self.ax_scan.clear()
        try:
            f0 = float(self.scan_start.get())
            f1 = float(self.scan_end.get())
            self.ax_scan.set_xlim(min(f0, f1), max(f0, f1))
        except Exception:
            pass
        self.ax_scan.set_xlabel("frequency [Hz]")
        self.ax_scan.set_ylabel("Peak [dBm]")
        self.ax_scan.grid(True)
        self.canvas_scan.draw()

        time.sleep(0.2)
        Thread(target=self.single_sweep_thread,
               kwargs={"freqlist": freqlist, "kind": "FreqScan"}, daemon=True).start()

    def stop_scan(self):
        """Stop the FreqScan, put the OSA back into continuous sweep."""
        self.pause_event.clear()
        self.scan_abort.set()
        self.scan_running = False
        self.osa.repeat_mode()
        self.repeat_running = True

    def start_timescan(self):
        """Start the TimeScan (f1 and f2 in turns). Live mode has to be on."""
        if self.sweep_running:
            messagebox.showerror("Error", "Another sweep is running.")
            return
        if not self.osa_live:
            messagebox.showerror("Error", "Enable Live Mode first!")
            return
        self.scan_abort.clear()
        self.pause_event.clear()
        self.sweep_running = True
        self.ts_start_btn.config(bg="yellow", text="Running…")
        Thread(target=self.single_sweep_thread,
               kwargs={"freqlist": None, "param_dict": None, "kind": "TimeScan",
                       "osc": True, "save": True},
               daemon=True).start()

    def stop_timescan(self):
        self.scan_abort.set()
        self.sweep_running = False
        self._reset_timescan_buttons()
        self.status_var.set("TimeScan stopped.")

    def _reset_timescan_buttons(self):
        self.ts_start_btn.config(bg="green", text="Start TimeScan")
        self.ts_stop_btn.config(bg="red", text="Stop")

    def _run_param_scan(self):
        """Start the ParamScan with the list exported from the 'Parameter Scan' tab."""
        if not getattr(self, "scan_list_entries", None):
            messagebox.showwarning("Warning", "No scan list available. Export first.")
            return
        Thread(target=self.single_sweep_thread,
               kwargs={"param_dict": self.scan_list_entries, "kind": "ParamScan"},
               daemon=True).start()

    # =========================================================================
    # Measurement flow (runs in the background thread)
    # =========================================================================

    def single_sweep_thread(self, freqlist=None, param_dict=None, kind=None, osc=True, save=True):
        """
        Runs a measurement in the background:
          Single     - no freqlist, no param_dict: one sweep at the current frequency
          FreqScan   - freqlist = list of frequencies
          ParamScan  - kind="ParamScan", param_dict = list of {parameter: value}
          TimeScan   - kind="TimeScan"
        Live mode is switched off for the measurement and set back to
        what it was afterwards.
        """
        self.osa._log("INFO", f"'single_sweep_thread' started. Kind={kind}")
        was_live = self.osa_live
        if self.osa_live:
            self.toggle_osa_live()

        try:
            if kind == "TimeScan":
                self._run_timescan(osc)
            else:
                self._run_sweeps(freqlist, param_dict, kind, osc, save)
        except Exception as e:
            self.ma(0, lambda e=e: self.error_var.set(f"Sweep failed: {e}"))
            self.ma(0, lambda: self.status_var.set("Sweep error"))
        finally:
            self.sweep_running = False
            self.scan_running = False
            self.pause_event.clear()
            self.ma(0, self._after_sweep, was_live)

    def _after_sweep(self, was_live):
        """Reset the buttons and restore live mode (in the GUI thread)."""
        self.set_button_states("stopped")
        self.scan_btn.config(text="Run/Pause", bg="green", fg="white")
        self._reset_timescan_buttons()
        self.progressbar.stop()
        if was_live and not self.osa_live:
            try:
                self.toggle_osa_live()
            except Exception as e:
                self.error_var.set(f"Live Mode restart failed: {e}")

    """ --- Building blocks for one sweep --- """

    def _osa_single_sweep(self):
        """Trigger one sweep on the OSA and wait until it is done."""
        self.osa.clear_status()        # *CLS
        self.osa.single_sweep()        # SSI
        self.osa.operation_complete()  # *OPC? blocks until it is done

    def _fetch_spectrum(self):
        """Get the last spectrum. Returns λ [nm], P [dBm], P [mW]."""
        wl_axis = self.osa.get_wl_axis()
        dbm = np.array(self.osa.fetch_data())
        lin = 10 ** (dbm / 10)
        return wl_axis, dbm, lin

    def _grab_scope(self, scope_stack, osc, tag=""):
        """
        Get the scope traces of the active channels. Without scope, without
        channels or on an error you get a NaN array with the shape of the last
        recording (or 2000 x 5), so everything can be stacked at the end.
        """
        if osc and self.osc_active_ch:
            try:
                return self.osc.get_osc_all_active_traces(self.osc_active_ch)
            except Exception as e:
                self.osa._log("ERROR", f"Scope acquisition failed{tag}: {e}")
        last_shape = scope_stack[-1].shape if scope_stack else (2000, 5)
        return np.full(last_shape, np.nan)

    def _osc_channel_names(self):
        """Channel names from the Settings tab, e.g. {2: 'Electric pulse', ...}."""
        return {ch: getattr(self.settings_tab, f"osc_ch{ch}_name").get() for ch in (1, 2, 3, 4)}

    def _make_meta(self, idx, notes):
        """Metadata for one sweep with the current GUI values."""
        return meta_daten(
            measure_idx      = idx,
            resolution       = self.resolution.get(),
            integration      = self.integration.get(),
            span             = self.span.get(),
            frequency        = self.curr_freq_var.get(),
            points           = self.points.get(),
            offset           = self.level_offset.get(),
            reference_lvl    = self.reference_lvl.get(),
            central_wl       = self.central_wl.get(),
            pulse_width      = self.pulse_width.get(),
            voltage          = self.voltage_ps.get(),
            fiberlen         = self.fiberlen.get(),
            scan_start       = "-",
            scan_stop        = "-",
            scan_step        = "-",
            instrument       = OSA_INSTRUMENT,
            notes            = notes,
            osa_column_units = ["[nm]", "[dBm]", "[mW]"],
            osc_column_units = ["[s]", "[V]", "[V]", "[V]", "[V]"],
            osc_ch_name      = self._osc_channel_names(),
        )

    """ --- Single / FreqScan / ParamScan --- """

    def _apply_param_entry(self, entry):
        """Apply one row of the ParamScan (generator, OSA, or popup for the power supply)."""
        for param, val in entry.items():
            if param == "Frequency":
                self.curr_freq_var.set(self.wg.set_frequency(val))
            elif param == "Pulse Width":
                self.wg.set_pulse_width(val * 1e-9)    # table in ns, generator in s
                self.pulse_width.set(val)
            elif param == "Central WL":
                self.central_wl.set(self.osa.set_central_wl(val))
            elif param == "Span":
                self.span.set(self.osa.set_span(val))
            elif param == "Resolution":
                self.resolution.set(self.osa.set_resolution(val))
            elif param == "Integration":
                self.integration.set(self.osa.set_integration(val))
            elif param == "Voltage Powersupply":
                # The lab power supply has no remote control, so: popup, and the thread waits for OK
                volt_event = threading.Event()
                self.ma(0, lambda v=val, ev=volt_event:
                        self._ask_manual_change("voltage power source", v, ev))
                volt_event.wait()
                self.voltage_ps.set(val)
            else:
                self.osa._log("WARN", f"Unknown parameter '{param}', skipped")

    def _run_sweeps(self, freqlist, param_dict, kind, osc, save):
        """Single, FreqScan and ParamScan: measure a list of entries one after another."""
        # Turn everything into a list of dicts
        if kind == "ParamScan" and param_dict:
            sweep_entries = param_dict
        elif freqlist:
            sweep_entries = [{"Frequency": f} for f in freqlist]
            kind = "FreqScan"
        else:
            try:
                f = round(self.wg.get_frequency(), 3)
            except Exception:
                f = 0.0
            sweep_entries = [{"Frequency": f}]
            kind = "Single"

        spectra_stack, all_metadata, scope_stack, peak_list = [], [], [], []
        n = len(sweep_entries)

        for i, entry in enumerate(sweep_entries):
            # Pause (FreqScan only): wait until it is resumed or stopped
            while self.pause_event.is_set() and not self.scan_abort.is_set():
                time.sleep(0.1)
            if self.scan_abort.is_set() or (kind == "Single" and self.repeat_abort.is_set()):
                self.ma(0, lambda: self.status_var.set("Sweep aborted"))
                return

            # 1) Set generator / OSA, then give it a moment to settle
            if kind == "ParamScan":
                self._apply_param_entry(entry)
            else:
                self.curr_freq_var.set(self.wg.set_frequency(entry["Frequency"]))
            time.sleep(0.2)

            desc = ", ".join(f"{k}={v}" for k, v in entry.items())
            self.ma(0, lambda txt=f"Sweep {i + 1}/{n}: {desc}": self.status_var.set(txt))
            self.ma(0, lambda v=int(100 * i / n): self.progressbar.configure(value=v))

            # 2) OSA sweep, then scope, then get the spectrum
            self._osa_single_sweep()
            scope_stack.append(self._grab_scope(scope_stack, osc))
            wl_axis, dbm, lin = self._fetch_spectrum()
            spectra_stack.append(np.column_stack((wl_axis, dbm, lin)))
            self.ma(0, lambda wl=wl_axis, li=lin, db=dbm: self.plot_results(wl, li, db, live=False))

            # 3) Peak = maximum of the spectrum (no fit)
            if kind in ("FreqScan", "ParamScan"):
                idx = int(np.nanargmax(dbm))
                peak_list.append([entry.get("Frequency", None), dbm[idx], wl_axis[idx]])
                self.ma(0, lambda arr=np.array(peak_list, dtype=float): self.update_scan_plot_with_peaks(arr))

            all_metadata.append(self._make_meta(i + 1, f"Sweep {i + 1}"))

        # 4) Stack and save
        all_spectra = np.stack(spectra_stack, axis=0)
        all_scope   = np.stack(scope_stack, axis=0)
        peak_array  = np.array(peak_list)

        if peak_list:
            self.scan_peak_array = peak_array
            self.ma(0, lambda: self.update_scan_plot_with_peaks(peak_array))
        self.ma(0, lambda: self.progressbar.configure(value=100))

        if kind == "Single" and self.repeat_abort.is_set():
            # Stop was pressed during the sweep -> don't save
            self.ma(0, lambda: self.status_var.set("Sweep stopped, not saved."))
            return

        if save:
            if kind == "Single":
                self.osa._log("INFO", "Saving single sweep")
                save_osa(all_spectra, all_metadata, all_scope, kind="Singlesweep")
            elif kind == "FreqScan":
                self.osa._log("INFO", "Saving frequency scan")
                save_osa(all_spectra, all_metadata, all_scope, all_peaks=peak_array, kind="FreqScan")
            elif kind == "ParamScan":
                self.osa._log("INFO", "Saving parameter scan")
                save_osa(all_spectra, all_metadata, all_scope, all_peaks=None, kind="ParamScan")

    """ --- TimeScan --- """

    def _run_timescan(self, osc):
        """
        TimeScan: one sweep at f1, one at f2, and so on.
        After every round both spectra are shown in the Scan tab and a popup
        asks if it should go on. Then wait (interval), then the next round.
        Everything is saved together when the TimeScan ends.
        Order here: get the spectrum first, then the scope.
        """
        try:
            f1 = float(self.ts_freq1.get())
            f2 = float(self.ts_freq2.get())
            interval_s = float(self.ts_interval.get())
        except Exception as e:
            self.ma(0, lambda e=e: self.error_var.set(f"Invalid TimeScan settings: {e}"))
            return

        spectra_stack, scope_stack, all_metadata = [], [], []

        def sweep_at(freq, label, iteration):
            self.curr_freq_var.set(self.wg.set_frequency(freq))
            time.sleep(0.2)
            self._osa_single_sweep()
            wl_axis, dbm, lin = self._fetch_spectrum()
            spectra_stack.append(np.column_stack((wl_axis, dbm, lin)))
            scope_stack.append(self._grab_scope(scope_stack, osc, f" ({label})"))
            all_metadata.append(self._make_meta(
                len(all_metadata) + 1,
                f"TimeScan iteration {iteration}, {label} = {freq} Hz"))

        def plot_two(a, b):
            """Plot the last two spectra (f1, f2) on top of each other in the Scan tab."""
            self.ax_scan.clear()
            self.ax_scan.plot(a[:, 0], a[:, 1], label=f"f1 = {f1:.3f} Hz", color="orange")
            self.ax_scan.plot(b[:, 0], b[:, 1], label=f"f2 = {f2:.3f} Hz", color="blue")
            self.ax_scan.set_xlabel("Wavelength [nm]")
            self.ax_scan.set_ylabel("Power [dBm]")
            self.ax_scan.legend()
            self.canvas_scan.draw_idle()

        iteration = 0
        while not self.scan_abort.is_set():
            iteration += 1

            sweep_at(f1, "f1", iteration)
            if self.scan_abort.is_set():
                break
            sweep_at(f2, "f2", iteration)

            self.ma(0, lambda a=spectra_stack[-2], b=spectra_stack[-1]: plot_two(a, b))
            self.ma(0, lambda it=iteration: self.status_var.set(f"TimeScan iteration {it} finished (f1 & f2)"))

            # Ask if the next round should start (popup in the GUI thread)
            ask_event = threading.Event()
            decision = {"go": True}
            self.ma(0, lambda it=iteration: self._ask_next_timescan(it, ask_event, decision))
            ask_event.wait()
            if not decision["go"]:
                self.osa._log("INFO", "TimeScan stopped by user via popup.")
                break

            # Wait in 100 ms steps, so Stop works right away
            remaining = max(interval_s, 0.0)
            while remaining > 0 and not self.scan_abort.is_set():
                step = min(0.1, remaining)
                time.sleep(step)
                remaining -= step

        if spectra_stack:
            self.osa._log("INFO", "TimeScan completed — saving data")
            save_osa(np.stack(spectra_stack, axis=0), all_metadata,
                     np.stack(scope_stack, axis=0), all_peaks=None, kind="TimeScan")

    def _ask_manual_change(self, name, value, event):
        """Popup for values that are set by hand. Then the thread goes on."""
        msg = f"Please set the {name} to {value} and click OK when done."
        messagebox.askokcancel(f"Change {name}", msg)
        event.set()   # goes on even after Cancel

    def _ask_next_timescan(self, iteration, ev, result):
        """Popup after every TimeScan round: next measurement yes/no."""
        result["go"] = messagebox.askyesno(
            "TimeScan", f"TimeScan iteration {iteration} finished.\n\nStart next measurement?")
        ev.set()

    # =========================================================================
    # Spectrum plot
    # =========================================================================

    def plot_results(self, wavelengths, data_lin, data_dbm, live=False):
        """
        Plot the spectrum in the Spec tab, in dBm or linear (the unit adjusts itself).
        The total power (sum over all points) is shown top left.
        """
        self.osa._log("INFO", "called plot_results ")
        max_lin = np.nanmax(data_lin) if len(data_lin) else 1
        if max_lin < 1e-6:
            unit, factor = "pW", 1e9
        elif max_lin < 1e-3:
            unit, factor = "nW", 1e6
        elif max_lin < 1:
            unit, factor = "µW", 1e3
        else:
            unit, factor = "mW", 1
        scaled_lin = data_lin * factor
        txt = " (Live)" if live else ""

        # Keep for the dBm/linear switch (linear in mW, not scaled)
        self.last_wavelengths = wavelengths
        self.last_power_dbm   = data_dbm
        self.last_power_lin   = data_lin

        total_mW = total_dBm = None
        try:
            if len(wavelengths) == len(data_lin) == len(data_dbm):
                total_mW = osa_total_power_from_array(np.column_stack((wavelengths, data_dbm, data_lin)))
                if total_mW > 0:
                    total_dBm = 10.0 * np.log10(total_mW)
        except Exception as e:
            self.osa._log("WARN", f"Total power integration failed: {e}")
            total_mW = total_dBm = None

        ax = self.ax_spec
        ax.clear()
        if self.current_plot_scale == "linear":
            ax.plot(wavelengths, scaled_lin)
            ax.set_title(f"OSA Linear Scale{txt}")
            ax.set_ylabel(f"Power ({unit})")
        else:
            ax.plot(wavelengths, data_dbm)
            ax.set_title(f"OSA dBm Scale{txt}")
            ax.set_ylabel("Power (dBm)")
        if self.current_plot_fix.get():
            ax.set_ylim(self.y_limit_bottom.get(), self.y_limit_top.get())

        ax.set_xlabel("Wavelength (nm)")
        ax.xaxis.set_major_locator(MaxNLocator(5))
        ax.xaxis.set_minor_locator(AutoMinorLocator(2))
        ax.grid(which='major', axis='x', linestyle='-')
        ax.grid(which='minor', axis='x', linestyle=':', alpha=0.7)
        ax.grid(True, axis="y")

        if total_mW is not None and total_mW > 0:
            label = f"Total ≈ {total_mW:.3f} mW" + (f" ({total_dBm:.2f} dBm)" if total_dBm is not None else "")
            ax.text(0.02, 0.95, label, transform=ax.transAxes, ha="left", va="top",
                    fontsize=8, bbox=dict(boxstyle="round", fc="white", alpha=0.7))

        self.fig_spec.tight_layout()
        self.canvas_spec.draw()

    def _toggle_plot_scale(self):
        """Switch the spectrum between dBm and linear."""
        if self.current_plot_scale == "dBm":
            self.current_plot_scale = "linear"
            self.toggle_plot_btn.config(text="⇐ dBm")
            self.osa._log("Button", "changed Plot to linear")
        else:
            self.current_plot_scale = "dBm"
            self.toggle_plot_btn.config(text="⇒ Linear")
            self.osa._log("Button", "changed Plot to dBm")
        self.plot_results(self.last_wavelengths, self.last_power_lin, self.last_power_dbm)

    # =========================================================================
    # Wavegen inputs
    # =========================================================================

    def _on_freq_change(self, event=None):
        """Send the frequency from the field to the generator."""
        try:
            new_freq = float(self.curr_freq_entry.get())
            self.wg.set_frequency(new_freq)
            self.curr_freq_var.set(new_freq)
        except Exception as e:
            self.error_var.set(f"Invalid frequency: {e}")

    def _on_pulsewidth_change(self, event=None):
        """Pulse width is typed in ns, sent to the generator in s, and shown again in ns."""
        try:
            pw_ns = float(self.pulse_width_entry.get())
            resp_s = self.wg.set_pulse_width(pw_ns * 1e-9)
            self.pulse_width.set(float(resp_s) * 1e9)
        except Exception as e:
            self.error_var.set(f"Invalid pulse width: {e}")

    def _on_vpp_change(self, event=None):
        try:
            self.wg_vpp.set(float(self.wg.set_vpp(float(self.wg_vpp_entry.get()))))
        except Exception as e:
            self.error_var.set(f"Invalid VPP: {e}")

    def _on_offset_change(self, event=None):
        try:
            self.wg_offset.set(float(self.wg.set_offset(float(self.wg_offset_entry.get()))))
        except Exception as e:
            self.error_var.set(f"Invalid offset: {e}")

    def adjust_scan_freq(self, step):
        """Shift the frequency by step Hz (buttons ±10 ... ±0.001 Hz)."""
        new_f = self.curr_freq_var.get() + step
        self.wg.set_frequency(new_f)
        self.curr_freq_var.set(new_f)

    def scale_scan_freq(self, factor):
        """Frequency ×10 or ÷10."""
        new_f = self.curr_freq_var.get() * factor
        self.wg.set_frequency(new_f)
        self.curr_freq_var.set(new_f)

    def _update_freq_label(self, *args):
        """Update the frequency label in the Scan tab when curr_freq_var changes."""
        self.curr_freq_label_var.set(f"{self.curr_freq_var.get():.6f} Hz")

    # =========================================================================
    # Scan tab: peak vs. frequency
    # =========================================================================

    def _peak_label_text(self):
        return {"wl": "Peak-Label: nm", "freq": "Peak-Label: Hz", "dist": "Peak-Label: m"}[self.peak_label_mode.get()]

    def _add_distance_axis(self, ax):
        """Second x axis on top: frequency converted to length (d = c / 2nf)."""
        try:
            flen = parse_number(self.fiberlen.get(), allow_units=True)
            f2d = np.vectorize(lambda f: freq_dist_convert(freq=float(f), fiberlen=flen), otypes=[float])
            d2f = np.vectorize(lambda d: freq_dist_convert(dist=float(d), fiberlen=flen), otypes=[float])
            ax2 = ax.secondary_xaxis('top', functions=(f2d, d2f))
            ax2.set_xlabel("distance (m)", fontsize=6)
            ax2.xaxis.set_major_formatter(FormatStrFormatter('%.0f'))
        except Exception:
            pass

    def update_scan_plot_with_peaks(self, peak_array, *, set_limits_from_inputs=True):
        """
        Draw the scan plot (peak dBm vs. frequency) from peak_array.
        peak_array: (n, 3) = [f Hz, peak dBm, λ nm]
        Local maxima (find_peaks with Min. Peak / Min. distance) are marked red
        and labeled with nm, Hz or m, depending on the mode.
        """
        if peak_array is None:
            return
        arr = np.asarray(peak_array, dtype=float)
        if arr.ndim == 1:
            arr = arr.reshape(1, -1)
        if arr.shape[1] < 2:
            return

        self.scan_peak_array = arr
        self._scan_freqs = arr[:, 0].tolist()
        self._scan_peaks = arr[:, 1].tolist()
        wls = arr[:, 2] if arr.shape[1] >= 3 else np.full(arr.shape[0], np.nan)
        self._scan_wl = wls.tolist()
        freqs, peaks = arr[:, 0], arr[:, 1]

        ax = self.ax_scan
        ax.clear()
        if set_limits_from_inputs:
            try:
                f0 = float(self.scan_start.get())
                f1 = float(self.scan_end.get())
                ax.set_xlim(min(f0, f1), max(f0, f1))
            except Exception:
                pass

        ax.plot(freqs, peaks, "o-", lw=1.2, label="Peak dBm vs. Frequency")

        try:
            pidx, _ = find_peaks(peaks, height=self.min_peak_var.get(), distance=self.min_distance_var.get())
            if len(pidx):
                ax.plot(freqs[pidx], peaks[pidx], "ro", ms=5, label="detected peaks")
                mode = self.peak_label_mode.get()
                for i in pidx:
                    label = ""
                    if mode == "wl" and np.isfinite(wls[i]):
                        label = f"{wls[i]:.2f} nm"
                    elif mode == "freq" and np.isfinite(freqs[i]):
                        label = f"{freqs[i]:.6f} Hz"
                    elif mode == "dist":
                        try:
                            d = float(freq_dist_convert(freq=freqs[i]))
                            if np.isfinite(d):
                                label = f"{d:.3f} m"
                        except Exception:
                            pass
                    if label:
                        ax.text(freqs[i], peaks[i] + 0.5, label, ha="center", va="bottom", fontsize=6)
        except Exception:
            pass

        ax.set_xlabel("frequency [Hz]")
        ax.set_ylabel("Peak [dBm]")
        ax.grid(True)
        self._add_distance_axis(ax)
        self.canvas_scan.draw()

        self._refresh_scan_table()

    def _refresh_scan_table(self):
        """
        Refill the table under the scan plot. With 'Show peaks only' only the
        rows that find_peaks sees as a peak.
        """
        for iid in self.scan_table.get_children():
            self.scan_table.delete(iid)

        if self.scan_peak_array is not None:
            arr = np.asarray(self.scan_peak_array, dtype=float)
            if arr.ndim == 1:
                arr = arr.reshape(1, -1)
            if arr.shape[1] == 2:
                arr = np.column_stack([arr, np.full((arr.shape[0],), np.nan)])
            freqs, peaks, wls = arr[:, 0], arr[:, 1], arr[:, 2]
        else:
            freqs = np.array(self._scan_freqs, dtype=float)
            peaks = np.array(self._scan_peaks, dtype=float)
            wls = np.array(self._scan_wl, dtype=float) if len(self._scan_wl) == len(freqs) \
                else np.full_like(freqs, np.nan)

        if self.show_peaks_only.get():
            try:
                idx_iter, _ = find_peaks(peaks, height=float(self.min_peak_var.get()),
                                         distance=int(self.min_distance_var.get()))
            except Exception:
                idx_iter = []
        else:
            idx_iter = range(len(freqs))

        for i in idx_iter:
            wl = wls[i] if i < len(wls) else np.nan
            self.scan_table.insert("", "end", values=(f"{freqs[i]:.6f}", f"{peaks[i]:.2f}",
                                                      f"{wl:.3f}" if np.isfinite(wl) else ""))

    def _on_peak_params_changed(self, _=None):
        """Min. Peak or Min. distance changed: redo table and plot."""
        self._refresh_scan_table()
        if self.scan_peak_array is not None:
            try:
                self.update_scan_plot_with_peaks(self.scan_peak_array, set_limits_from_inputs=False)
            except Exception as e:
                self.error_var.set(f"Scan update error: {e}")

    def _toggle_peak_label_mode(self):
        """Switch through the peak labels: nm -> Hz -> m."""
        nxt = {"wl": "freq", "freq": "dist", "dist": "wl"}[self.peak_label_mode.get()]
        self.peak_label_mode.set(nxt)
        self.peak_label_btn.config(text=self._peak_label_text())
        if self.scan_peak_array is not None:
            self.update_scan_plot_with_peaks(self.scan_peak_array, set_limits_from_inputs=False)
        self._refresh_scan_table()

    def delete_scan_data(self):
        """Clear the scan data, table and plot."""
        self.scan_peak_array = None
        self._scan_freqs.clear()
        self._scan_peaks.clear()
        self._scan_wl.clear()
        for iid in self.scan_table.get_children():
            self.scan_table.delete(iid)
        self.ax_scan.clear()
        self.ax_scan.set_xlabel("Frequenz (Hz)")
        self.ax_scan.set_ylabel("Peak (dBm)")
        self.ax_scan.grid(True)
        self.canvas_scan.draw()
        self.status_var.set("Scan data deleted.")

    # =========================================================================
    # Parameter Scan tab: build the table and hand it to the List tab
    # =========================================================================
    #
    # param_values maps every column to its list of values, e.g.
    #   {'Central WL': [1550.0, 1551.0], 'Span': [10, 20]}
    # Every row of the table becomes one sweep later.

    def _open_add_param_window(self):
        """Window to pick a parameter that is added as a new column."""
        win = Toplevel(self)
        win.title("Select Parameter")
        win.grab_set()

        groups = [
            ("OSA Parameters",     [("Central WL",  self.central_wl),
                                    ("Span",        self.span),
                                    ("Resolution",  self.resolution),
                                    ("Integration", self.integration)]),
            ("Wavegen Parameters", [("Frequency",   self.curr_freq_var),
                                    ("Pulse Width", self.pulse_width)]),
            ("Other Parameters",   [("Voltage Powersupply", self.voltage_ps)]),
        ]
        for title, params in groups:
            frame = ttk.LabelFrame(win, text=title)
            frame.pack(fill="x", padx=10, pady=5)
            for name, var in params:
                ttk.Button(frame, text=name, command=lambda lbl=name, v=var: self._add_parameter(lbl, v))\
                    .pack(side="left", padx=4, pady=4)

        ttk.Button(win, text="Close", command=win.destroy).pack(pady=10)

    def _add_parameter(self, label, linked_var):
        """Add a new column, first value = current value from the GUI."""
        if label in self.param_columns:
            messagebox.showinfo("Info", f"Parameter '{label}' already added.")
            return
        self.param_columns.append(label)
        self.param_vars[label] = linked_var
        try:
            value = linked_var.get()
        except Exception:
            value = ""
        self.param_values[label] = [value]

        self.param_table["columns"] = self.param_columns
        for col in self.param_columns:
            self.param_table.heading(col, text=col)
            self.param_table.column(col, anchor="center", width=100)
        self._refresh_param_table()

    def _open_limits_window(self):
        """
        Enter start, stop and step for the column that was added last.
        The column is then filled with start, start+step, ... up to stop.
        """
        if not self.param_columns:
            messagebox.showwarning("Warning", "Add a parameter first.")
            return
        target = self.param_columns[-1]

        win = Toplevel(self)
        win.title(f"Define Limits for {target}")
        win.grab_set()

        entries = {}
        for r, name in enumerate(("Start:", "Stop:", "Step:")):
            ttk.Label(win, text=name).grid(row=r, column=0, padx=5, pady=5)
            var = tk.StringVar()
            ttk.Entry(win, textvariable=var).grid(row=r, column=1)
            entries[name] = var

        def apply_limits():
            try:
                start = float(entries["Start:"].get())
                stop  = float(entries["Stop:"].get())
                step  = float(entries["Step:"].get())
            except ValueError:
                messagebox.showerror("Error", "Please enter valid numbers.")
                return
            values = []
            v = start
            while v <= stop + 1e-12:   # small tolerance, so stop is included
                values.append(round(v, 12))
                v += step
            self.param_values[target] = values
            self._refresh_param_table()
            win.destroy()

        ttk.Button(win, text="Apply", command=apply_limits).grid(row=3, column=0, columnspan=2, pady=10)

    def _refresh_param_table(self):
        """Rebuild the table from param_values. Shorter columns are filled up with empty cells."""
        max_rows = max((len(vals) for vals in self.param_values.values()), default=0)
        for iid in self.param_table.get_children():
            self.param_table.delete(iid)
        for i in range(max_rows):
            row_data = []
            for col in self.param_columns:
                vals = self.param_values.get(col, [])
                row_data.append(str(vals[i]) if i < len(vals) else "")
            self.param_table.insert("", "end", iid=f"row{i}", values=row_data)

    def _on_cell_double_click(self, event):
        """Edit a cell: an Entry is placed on top of the cell."""
        row_id = self.param_table.identify_row(event.y)
        col_id = self.param_table.identify_column(event.x)
        if not row_id or not col_id:
            return
        col_name = self.param_columns[int(col_id.lstrip("#")) - 1]
        x, y, width, height = self.param_table.bbox(row_id, col_id)

        entry = tk.Entry(self.param_table)
        entry.place(x=x, y=y, width=width, height=height)
        entry.insert(0, self.param_table.set(row_id, col_name))
        entry.focus_set()
        entry.selection_range(0, tk.END)
        entry.bind("<Return>",   lambda e: self._save_edit(entry, row_id, col_name))
        entry.bind("<FocusOut>", lambda e: self._save_edit(entry, row_id, col_name))
        self._editing_entry = entry

    def _save_edit(self, entry, row_id, col_name):
        """Take the edited value into the table and into param_values."""
        new_text = entry.get().strip()
        self.param_table.set(row_id, col_name, new_text)
        row_index = int(row_id.lstrip("row"))
        lst = self.param_values[col_name]
        if row_index < len(lst):
            lst[row_index] = new_text
        else:
            while len(lst) < row_index:
                lst.append("")
            lst.append(new_text)
        entry.destroy()
        self._editing_entry = None

    def _delete_column(self):
        """Delete a column by typing its name."""
        if not self.param_columns:
            messagebox.showwarning("Warning", "No columns to delete.")
            return
        col = simpledialog.askstring("Delete Column",
                                     f"Enter column name to delete:\n{', '.join(self.param_columns)}")
        if not col or col not in self.param_columns:
            return
        self.param_columns.remove(col)
        del self.param_values[col]
        del self.param_vars[col]
        self.param_table["columns"] = self.param_columns
        for c in self.param_columns:
            self.param_table.heading(c, text=c)
        self._refresh_param_table()

    def _delete_row(self):
        """Delete the selected row(s)."""
        sel = self.param_table.selection()
        if not sel:
            messagebox.showwarning("Warning", "Select a row to delete.")
            return
        for row_id in sel:
            idx = int(row_id.lstrip("row"))   # iid is 'row0', 'row1', ...
            for col in self.param_columns:
                vals = self.param_values[col]
                if idx < len(vals):
                    vals.pop(idx)
            self.param_table.delete(row_id)
        self._refresh_param_table()

    def _delete_table(self):
        """Clear the whole table."""
        self.param_columns.clear()
        self.param_values.clear()
        self.param_vars.clear()
        self.param_table.delete(*self.param_table.get_children())
        self.param_table["columns"] = ()

    def _export_to_scan_tab(self):
        """
        Copy the table as a list of dicts into self.scan_list_entries
        (this is the input for the ParamScan) and show it as text in the List tab.
        Numbers are turned into float, text stays text (e.g. "1kHz").
        """
        cols = self.param_table["columns"]
        if not cols:
            messagebox.showwarning("Warning", "No parameters to export.")
            return

        scan_entries = []
        for iid in self.param_table.get_children():
            vals = self.param_table.item(iid, "values")
            entry = {}
            for col, v in zip(cols, vals):
                try:
                    entry[col] = float(v)
                except ValueError:
                    entry[col] = v
            scan_entries.append(entry)
        self.scan_list_entries = scan_entries

        txt = self.scan_list_text
        txt.config(state="normal")
        txt.delete("1.0", "end")
        txt.insert("end", "\t".join(cols) + "\n")
        for entry in scan_entries:
            txt.insert("end", "\t".join(str(entry[col]) for col in cols) + "\n")
        txt.config(state="disabled")
