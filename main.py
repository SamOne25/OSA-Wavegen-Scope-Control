# -*- coding: utf-8 -*-
"""
Created on Tue Jun 17 14:46:00 2025

@author: Sam

AIO Control - start file.
Builds the main window with the two tabs Measurement and Settings
and connects the device controllers to the IP fields in the Settings tab.

Files:
    main.py            start and main window
    devices.py         OSA, function generator, oscilloscope
    measurement_gui.py measurement tab with all measurement modes
    settings_tab.py    settings tab with the event log
    helpers.py         saving, metadata, conversions
"""

import tkinter as tk
from tkinter import ttk
from queue import Queue

from devices import OSAController, WavegenController, ScopeController
from measurement_gui import MeasurementGUI
from settings_tab import SettingsGUI


class MainGUI(ttk.Frame):
    """Main window: one notebook with all tabs."""

    def __init__(self, parent, scope_ctrl, wavegen_ctrl, osa_ctrl, log_queue: Queue):
        super().__init__(parent)
        self.pack(fill="both", expand=True)

        notebook = ttk.Notebook(self)
        notebook.pack(fill="both", expand=True)

        # Settings first, because the IP variables live there
        self.settings_tab = SettingsGUI(notebook, log_queue=log_queue)
        osa_ctrl.ip_var     = self.settings_tab.osa_ip_var
        wavegen_ctrl.ip_var = self.settings_tab.wg_ip_var
        scope_ctrl.ip_var   = self.settings_tab.scope_ip_var

        measurement_tab = MeasurementGUI(
            notebook,
            settings_tab = self.settings_tab,
            scope_ctrl   = scope_ctrl,
            osa_ctrl     = osa_ctrl,
            wavegen_ctrl = wavegen_ctrl,
            log_queue    = log_queue,
        )

        notebook.add(measurement_tab,   text="Measurement")
        notebook.add(self.settings_tab, text="Settings")


def main():
    root = tk.Tk()
    root.title("AIO Control Modular")
    root.geometry("1200x900")
    root.state("zoomed")

    # Shared queue for the event log (controllers -> settings tab)
    log_queue = Queue()

    # Create the controllers, connecting happens later via the buttons
    scope_ctrl   = ScopeController(log_queue=log_queue)
    wavegen_ctrl = WavegenController(log_queue=log_queue)
    osa_ctrl     = OSAController(log_queue=log_queue)

    app = MainGUI(root, scope_ctrl=scope_ctrl, wavegen_ctrl=wavegen_ctrl,
                  osa_ctrl=osa_ctrl, log_queue=log_queue)
    app.pack(fill="both", expand=True)

    def on_close():
        """Save the settings when the window is closed."""
        app.settings_tab.save_settings()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
