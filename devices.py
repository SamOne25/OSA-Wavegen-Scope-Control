# -*- coding: utf-8 -*-
"""
Created on Tue Jun 17 14:46:00 2025

@author: Sam

Device control with PyVISA (SCPI over LAN):
    OSAController      - Anritsu MS9740A (optical spectrum analyzer)
    WavegenController  - function generator (Keysight 33500B)
    ScopeController    - oscilloscope (Tektronix DPO7354)

All three write every command and every answer into the log_queue.
The Settings tab shows it as the event log and also writes it to a file.
"""

import sys
import time
import threading
from typing import Union

import numpy as np
import pyvisa
import tkinter as tk


# %% OSA ---------------------------------------------------------------------

class OSAController:
    """
    Control for the Anritsu MS9740A.
    Every VISA call uses a lock, because the measurement runs in its own
    thread and the GUI can ask for values at the same time.
    """

    def __init__(self, log_queue=None, ip_var=None, master=None):
        self.log_queue = log_queue
        self.ip_var = ip_var            # StringVar from the Settings tab
        self.rm = pyvisa.ResourceManager()
        self.osa = None
        # RLock, not Lock: disconnect() takes the lock and then calls stop_sweep(),
        # which takes it again. With a normal Lock the program freezes there.
        self._lock = threading.RLock()
        self.osa_connection_status = tk.BooleanVar(master, value=False)

        # Values for the dropdowns in the GUI
        self.spans        = ["1200", "1000", "500", "200", "100", "50", "22", "20", "10", "5", "2", "1"]
        self.resolutions  = ["1.0", "0.5", "0.2", "0.1", "0.07", "0.05", "0.03"]
        self.integrations = ["1MHZ", "100KHZ", "10KHZ", "1KHZ", "100HZ", "10HZ"]
        self.samp_points  = ["51", "101", "201", "251", "501", "1001", "2001", "5001", "10001", "20001", "50001"]
        self.smt_points   = ["OFF", "3", "5", "7", "9", "11"]

        # Queries (full SCPI strings)
        self._MAP_Q = {
            'idn':           '*IDN?',
            'opc':           '*OPC?',   # blocks until the sweep is done
            'clear_status':  '*CLS',
            'central_wl':    'CNT?',    # center wavelength [nm]
            'span':          'SPN?',    # [nm]
            'resolution':    'RES?',    # resolution bandwidth [nm]
            'integration':   'VBW?',    # video bandwidth
            'samp_points':   'MPT?',    # number of points
            'smooth':        'SMT?',
            'reference_lvl': 'RLV?',    # [dBm]
            'level_offset':  'LOFS?',   # [dB]
            'data_count':    'DCA?',    # start WL, stop WL, number of points
            'fetch_data':    'DMA?',    # trace data in dBm
        }

        # Write commands (value is added after a space)
        self._MAP_W = {
            'clear_status':  '*CLS',
            'repeat_mode':   'SRT',     # continuous sweep
            'stop_sweep':    'SST',
            'single_sweep':  'SSI',
            'central_wl':    'CNT',
            'span':          'SPN',
            'resolution':    'RES',
            'integration':   'VBW',
            'samp_points':   'MPT',
            'smooth':        'SMT',
            'reference_lvl': 'RLV',
            'level_offset':  'LOFS',
        }

    """ --- Connection --- """

    def connect(self):
        """Open the connection to the OSA. Returns the IDN string."""
        print("connect(): start")
        ip = self.ip_var.get().strip()
        print(f"connect(): IP read from settings: '{ip}'")
        if not ip:
            raise ValueError("OSA IP is empty in settings.")
        addr = f"TCPIP0::{ip}::inst0::INSTR"
        print(f"connect(): constructed VISA address: {addr}")
        try:
            # Very long timeout (3000 s), because *OPC? waits until the sweep is done
            with self._lock:
                self.osa = self.rm.open_resource(addr, timeout=3_000_000)
            print("connect(): resource opened successfully")
            self._log('INFO', f"Connected to OSA at {addr}")
            self.osa_connection_status.set(True)
            idn = self.query('idn')
            print(f"connect(): received IDN: {idn}")
            return idn
        except Exception as e:
            print(f"connect(): exception caught: {e}")
            self.osa_connection_status.set(False)
            self._log('ERROR', f"Connect failed: {e}")
            raise

    def disconnect(self) -> None:
        """Stop the sweep and close the connection."""
        try:
            with self._lock:
                if self.osa:
                    self.stop_sweep()
                    self.osa.close()
                    self.osa = None
                    self.osa_connection_status.set(False)
            self._log('INFO', "Disconnected OSA")
        except Exception as e:
            self._log('ERROR', f"Disconnect error: {e}")

    """ --- Write / read --- """

    def write(self, key: str, value=None) -> None:
        """Send a write command from _MAP_W, with an optional value."""
        if not self.osa:
            raise RuntimeError("OSA not connected")
        if key not in self._MAP_W:
            raise KeyError(f"Invalid write key '{key}'")
        cmd = self._MAP_W[key] + (f" {value}" if value is not None else "")
        self._log('OSA_WRITE_SEND', cmd)
        with self._lock:
            try:
                self.osa.write(cmd)
            except Exception as e:
                self._log('OSA_ERROR', f"Write '{cmd}' failed: {e}")
                raise

    def query(self, key: str) -> str:
        """Send a query from _MAP_Q and return the answer as a string."""
        if not self.osa:
            raise RuntimeError("OSA not connected")
        cmd = self._MAP_Q.get(key)
        self._log('OSA_QUERY_SEND', cmd)
        with self._lock:
            try:
                resp = self.osa.query(cmd).strip()
                # Don't put the whole trace into the log, only its length
                if cmd in (self._MAP_Q['fetch_data'], self._MAP_Q['data_count']):
                    self._log('OSA_RESPONSE', f"{len(resp)} is the length of the Data array")
                elif cmd == self._MAP_Q['smooth']:
                    self._log('OSA_RESPONSE', f"Smooth: {resp}")
                else:
                    self._log('OSA_RESPONSE', resp)
                return resp
            except Exception as e:
                self._log('OSA_ERROR', f"Query '{cmd}' failed: {e}")
                raise

    def write_and_query(self, key: str, value, tol: float = 1e-3):
        """
        Set a value, read it back and compare.
        Numbers must match within tol, otherwise ValueError.
        If the OSA answers with text (e.g. "1KHZ" for the integration),
        the answer is taken as it is.
        """
        self.write(key, value)
        resp = self.query(key)
        try:
            read_val = float(resp)
            set_val = float(value)
        except (TypeError, ValueError):
            return resp

        if abs(read_val - set_val) > tol:
            msg = f"Verification failed for {key}: set {value}, read {read_val}"
            self._log('OSA_ERROR', msg)
            raise ValueError(msg)
        return read_val

    """ --- Getters / setters for the sweep parameters --- """

    def get_central_wl(self) -> float:        return float(self.query('central_wl'))
    def set_central_wl(self, nm: float):      return self.write_and_query('central_wl', nm)

    def get_span(self) -> float:              return float(self.query('span'))
    def set_span(self, nm: float):            return self.write_and_query('span', nm)

    def get_resolution(self) -> float:        return float(self.query('resolution'))
    def set_resolution(self, nm: float):      return self.write_and_query('resolution', nm)

    def get_integration(self) -> str:         return self.query('integration')
    def set_integration(self, hz: str):       return self.write_and_query('integration', hz)

    def get_samp_points(self) -> int:         return int(self.query('samp_points'))
    def set_samp_points(self, pts: int):      return self.write_and_query('samp_points', pts)

    def get_smoothing(self) -> str:           return str(self.query('smooth'))
    def set_smoothing(self, pts: str):        return self.write_and_query('smooth', pts)

    def get_reference_lvl(self) -> float:     return float(self.query('reference_lvl'))
    def set_reference_lvl(self, dBm: float):  return self.write_and_query('reference_lvl', dBm)

    def get_level_offset(self) -> float:      return float(self.query('level_offset'))
    def set_level_offset(self, dB: float):    return self.write_and_query('level_offset', dB)

    """ --- Sweep control and data --- """

    def stop_sweep(self):          self.write('stop_sweep')
    def single_sweep(self):        self.write('single_sweep')
    def repeat_mode(self):         self.write('repeat_mode')
    def clear_status(self):        self.write('clear_status')

    def operation_complete(self) -> int:
        """*OPC? - waits until the running sweep is done."""
        return int(self.query('opc'))

    def fetch_data(self) -> list:
        """Trace of the last sweep in dBm."""
        return [float(x) for x in self.query('fetch_data').split()]

    def get_data_count(self) -> tuple[float, float, int]:
        """
        Read DCA?: start WL [nm], stop WL [nm], number of points.
        The answer looks like this: '1540.000,1560.000,1001'
        """
        resp = self.query('data_count')
        parts = resp.strip().split(',')
        if len(parts) != 3:
            raise ValueError(f"Unexpected DCA? response: '{resp}'")
        start_wl = float(parts[0])
        stop_wl  = float(parts[1])
        npts     = int(float(parts[2]))
        return start_wl, stop_wl, npts

    def get_wl_axis(self):
        """Wavelength axis from DCA? (evenly spaced)."""
        start_wl, stop_wl, npts = self.get_data_count()
        return np.linspace(start_wl, stop_wl, int(npts))

    def _log(self, level: str, message: str) -> None:
        if self.log_queue:
            self.log_queue.put((level, message))


# %% Function generator ----------------------------------------------------

class WavegenController:
    """
    Keysight 33500B, channel 1. It clocks the pulse driver of the amplifier.
    Sets frequency, pulse width, amplitude (Vpp) and offset.
    """

    def __init__(self, log_queue=None, ip_var=None):
        self.log_queue = log_queue
        self.ip_var = ip_var
        self.rm = pyvisa.ResourceManager()
        self.wg = None
        self._lock = threading.Lock()
        self.connection_status_wavegen = False

        self._MAP_Q = {
            'idn':          '*IDN?',
            'frequency':    'SOUR1:FREQ?',        # [Hz]
            'pulse_width':  'SOUR1:PULS:WIDT?',   # [s]
            'offset':       'SOUR1:VOLT:OFFS?',   # [V]
            'volt_vpp':     'SOUR1:VOLT?',        # [Vpp]
        }
        self._MAP_W = {
            'frequency':    'SOUR1:FREQ',
            'pulse_width':  'SOUR1:PULS:WIDT',
            'list_mode':    'SOURce1:FREQuency:MODE LIST',
            'trigger':      'TRIGger:SOURce IMMediate',
            'initiate':     'INITiate',
            'offset':       'SOUR1:VOLT:OFFS',
            'volt_vpp':     'SOUR1:VOLT',
        }

    def connect(self):
        """Open the connection. Returns the IDN string."""
        print("connect_wavegen(): start")
        ip = self.ip_var.get().strip()
        print(f"connect_wavegen(): IP read from settings: '{ip}'")
        if not ip:
            raise ValueError("Wavegen IP is empty in settings.")
        addr = f"TCPIP0::{ip}::inst0::INSTR"
        try:
            with self._lock:
                self.wg = self.rm.open_resource(addr, timeout=5000)
            self._log('INFO', f"Connected to Wavegen at {addr}")
            idn = self.query('idn')
            print(f"connect_wavegen(): received IDN: {idn}")
            return idn
        except Exception as e:
            print(f"connect_wavegen(): connect failed: {e}", file=sys.stderr)
            self._log('ERROR', f"Wavegen connect failed: {e}")
            raise

    def disconnect(self) -> None:
        try:
            with self._lock:
                if self.wg:
                    self.wg.close()
                    self.wg = None
            self._log('INFO', "Wavegen disconnected")
        except Exception as e:
            self._log('ERROR', f"Wavegen disconnect error: {e}")

    def write(self, key: str, value: Union[float, int, None] = None) -> None:
        if not self.wg:
            raise RuntimeError("Wavegen not connected")
        cmd_base = self._MAP_W.get(key)
        if cmd_base is None:
            raise KeyError(f"Unknown write key '{key}'")
        cmd = cmd_base if value is None else f"{cmd_base} {value}"
        self._log('SEND', cmd)
        with self._lock:
            try:
                self.wg.write(cmd)
            except Exception as e:
                self._log('ERROR', f"Write '{cmd}' failed: {e}")
                raise

    def query(self, key: str):
        """Send a query. Pulse width comes back as float, everything else as string."""
        if not self.wg:
            raise RuntimeError("Wavegen not connected")
        cmd = self._MAP_Q.get(key)
        self._log('SEND', cmd)
        with self._lock:
            try:
                resp = self.wg.query(cmd).strip()
                self._log('RESPONSE', resp)
                if key == 'pulse_width':
                    resp = float(resp)
                return resp
            except Exception as e:
                self._log('ERROR', f"Query '{cmd}' failed: {e}")
                raise

    def write_and_query(self, key: str, value: Union[float, int], tolerance: float = 1e-6) -> float:
        """Set a value, wait 0.1 s, read it back and compare."""
        self.write(key, value)
        time.sleep(0.1)
        val = float(self.query(key))
        if abs(val - float(value)) > tolerance:
            msg = f"Wavegen mismatch for {key}: set {value}, read {val}"
            self._log('ERROR', msg)
            raise ValueError(msg)
        return val

    """ --- Getters / setters --- """

    def get_idn(self) -> str:                    return self.query('idn')

    def get_frequency(self) -> float:            return float(self.query('frequency'))
    def set_frequency(self, hz: float) -> float: return self.write_and_query('frequency', hz)

    def get_vpp(self) -> float:                  return float(self.query('volt_vpp'))
    def set_vpp(self, vpp: float) -> float:      return self.write_and_query('volt_vpp', vpp)

    def get_offset(self) -> float:               return float(self.query('offset'))
    def set_offset(self, offs: float) -> float:  return self.write_and_query('offset', offs)

    def get_pulse_width(self) -> float:          return float(self.query('pulse_width'))      # [s]
    def set_pulse_width(self, width_s: float):   return self.write_and_query('pulse_width', width_s)

    def _log(self, level: str, message: str) -> None:
        if self.log_queue:
            self.log_queue.put((level, message))


# %% Oscilloscope -----------------------------------------------------------

class ScopeController:
    """
    Tektronix DPO7354.
    Reads the traces of the active channels and converts them to volts.
    """

    def __init__(self, log_queue=None, ip_var=None):
        self.log_queue = log_queue
        self.rm = pyvisa.ResourceManager()
        self._lock = threading.Lock()
        self.osc = None
        self.ip_var = ip_var
        self.osc_connection_status = False

        # Values that are read once on connect
        self.channel_order     = ["CH1", "CH2", "CH3", "CH4"]
        self.wfmpre_cache      = {}
        self.trigger_levels    = {}
        self.rec_length_cached = 2000
        self.timebase_s        = 1e-8   # s/div
        self.delay_time        = 0.0
        self.xinc              = 0.0

    def connect(self):
        """Connect and set the basic settings. Returns True/False (does not raise)."""
        ip = self.ip_var.get().strip()

        try:
            self.osc = self.rm.open_resource(f"TCPIP::{ip}::INSTR")
            self.osc.timeout = 2000
            self.osc.write("HEADER OFF")            # answers without command echo
            self.osc.write("DATA:ENC RIBinary")
            self.osc.write("DATA:WIDTH 2")          # 2 bytes per sample
            self.osc.write("TRIG:A:MODE AUTO")
            self.osc.write("ACQ:STOPAFTER RUNST")   # keeps running
            self.osc.write("ACQ:STATE ON")
            self.osc_connection_status = True
            self.init_parameters()
            self._log('INFO', f"Connected to Scope at {ip}")
            return True
        except Exception as e:
            self._log('ERROR', f"Scope connect failed: {e}")
            self.osc = None
            self.osc_connection_status = False
            return False

    def disconnect(self):
        try:
            if self.osc:
                with self._lock:
                    self.osc.write("ACQ:STATE OFF")
                    self.osc.close()
        except Exception as e:
            self._log('ERROR', f"Scope disconnect error: {e}")
        self.osc = None
        self.osc_connection_status = False
        self._log('INFO', "Scope disconnected")

    def write(self, cmd: str) -> None:
        self._log('SCOPE_WRITE_SEND', cmd)
        try:
            with self._lock:
                self.osc.write(cmd)
        except Exception as e:
            self._log('SCOPE_ERROR', f"Write '{cmd}' failed: {e}")
            raise

    def query(self, cmd: str) -> str:
        self._log('SCOPE_QUERY_SEND', cmd)
        try:
            with self._lock:
                resp = self.osc.query(cmd)
        except Exception as e:
            self._log('SCOPE_ERROR', f"Query '{cmd}' failed: {e}")
            raise
        self._log('SCOPE_RESPONSE', resp.strip())
        return resp

    def query_binary_values(self, cmd: str, datatype: str = "h", is_big_endian: bool = True) -> list:
        """Read a binary block (e.g. CURVe?) and return it as a list."""
        if not self.osc:
            raise RuntimeError("Scope not connected")
        self._log('SCOPE_QUERY_SEND', cmd)
        try:
            data = self.osc.query_binary_values(cmd, datatype=datatype, is_big_endian=is_big_endian)
        except Exception as e:
            self._log('SCOPE_ERROR', f"Query '{cmd}' failed: {e}")
            raise
        self._log('SCOPE_RESPONSE', f"{len(data)} values")
        return data

    def get_osc_waveform(self, ch='CH3'):
        """
        Read one full trace from channel ch.
        Returns (time [s], voltage [V]). Time starts at 0,
        the trigger offset is ignored.
        """
        self.write(f"DATA:SOURCE {ch.upper()}")
        self.write("DATA:ENC RPBinary")     # unsigned integers
        self.write("DATA:WIDTH 2")
        self.write("DATA:START 1")
        points = int(float(self.query("HORIZONTAL:RECORDLENGTH?;*WAI")))
        self.write(f"DATA:STOP {points}")

        # 'H' = unsigned 16 bit, matches RPBinary
        raw = np.array(self.query_binary_values("CURVe?", datatype='H', is_big_endian=True))

        ymult = float(self.query("WFMPRE:YMULT?"))
        yzero = float(self.query("WFMPRE:YZERO?"))
        yoff  = float(self.query("WFMPRE:YOFF?"))
        xincr = float(self.query("WFMPRE:XINCR?"))

        volts = (raw - yoff) * ymult + yzero
        time_axis = np.arange(len(volts)) * xincr
        return time_axis, volts

    def get_osc_all_active_traces(self, ch_list):
        """
        Read all channels in ch_list (e.g. ["CH2", "CH3"]).
        Returns an array (samples, 5) with the columns
            0: time [s], 1-4: CH1-CH4 [V]
        Channels that are not recorded are NaN.
        """
        all_channels = ["CH1", "CH2", "CH3", "CH4"]
        time_axis = None
        scope_array = None

        for ch_label in ch_list:
            ch = ch_label.upper()
            t, v = self.get_osc_waveform(ch)

            # The first channel sets the time axis and the array size
            if time_axis is None:
                time_axis = t
                scope_array = np.full((len(t), 5), np.nan)
                scope_array[:, 0] = time_axis
            elif not np.allclose(time_axis, t):
                self._log('WARN', f"Scope time axis mismatch on {ch_label}")

            scope_array[:, all_channels.index(ch) + 1] = v

        self._log('INFO', f"Scope channels {ch_list}, array shape {scope_array.shape}")
        return scope_array

    def init_parameters(self):
        """On connect, read record length, time base, trigger levels and scaling once."""
        self.rec_length_cached = int(self.osc.query("HORizontal:RECordlength?"))
        self.timebase_s = float(self.osc.query("HORizontal:MAIN:SCAle?"))
        self.delay_time = float(self.osc.query("HORizontal:MAIN:DELay:TIME?"))
        self.xinc = self.timebase_s * 10 / self.rec_length_cached   # 10 divisions
        for ch in self.channel_order:
            try:
                lvl = float(self.osc.query(f"TRIGger:A:LEVel:{ch}?"))
            except Exception:
                lvl = float(self.osc.query("TRIGger:A:LEVel?"))
            self.trigger_levels[ch] = lvl
        for ch in self.channel_order:
            self.cache_channel_settings(ch)

    def cache_channel_settings(self, ch):
        """Remember YMULT, YZERO, YOFF for channel ch."""
        try:
            self.osc.write(f"DATA:SOURCE {ch}")
            self.osc.write("DATA:ENC RIBinary")
            self.osc.write("DATA:WIDTH 2")
            time.sleep(0.01)
            self.wfmpre_cache[ch] = {
                "ymult": float(self.osc.query("WFMPRE:YMULT?")),
                "yzero": float(self.osc.query("WFMPRE:YZERO?")),
                "yoff":  float(self.osc.query("WFMPRE:YOFF?")),
            }
        except Exception as e:
            self._log('SCOPE_ERROR', f"{ch} cache error: {e}")
            self.wfmpre_cache[ch] = None

    def _log(self, level: str, message: str) -> None:
        if self.log_queue:
            self.log_queue.put((level, message))
