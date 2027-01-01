# OSA-Wavegen-Scope-Control

(formerly AIO Control)

> [!WARNING]
> **This version contains known bugs. Please switch to the successor, the [Fiber Resonance Suite](https://github.com/SamOne25/fiber-resonance-suite).**
>
> If you run into problems, please let me know by [opening an issue](https://github.com/SamOne25/OSA-Wavegen-Scope-Control/issues).
>
> This program is a research prototype and is provided as is. The Fiber Resonance Suite combines measurement and analysis in one program. It is currently in beta: some of its newer functions have only been tested with simulated instruments so far.

Measurement software that controls an optical spectrum analyzer, a function generator and an oscilloscope together over LAN, reads out their signals and saves them.

It was written for the practical part of my master's thesis (EAH Jena) at the Pontifícia Universidade Católica do Rio de Janeiro (PUC-Rio), 2025. There it was used with a laser interrogator to measure fiber Bragg gratings (FBGs) in an optical fiber.

## Devices

| Device | Model | Interface |
|---|---|---|
| Optical spectrum analyzer (OSA) | Anritsu MS9740A | PyVISA / SCPI over LAN |
| Function generator | Keysight 33500B | PyVISA / SCPI over LAN |
| Oscilloscope | Tektronix DPO7354 | PyVISA / SCPI over LAN |

## Measurement modes

- **Live Mode** – OSA in continuous sweep, spectrum shown every 200 ms, nothing is saved
- **Single** – one spectrum at the current generator frequency
- **FreqScan** – frequency list (start / stop / step), one peak per frequency
- **ParamScan** – table with any parameters, one row = one sweep
- **TimeScan** – switches between two frequencies f1 and f2 in turns

All commands and answers of the devices are shown in an event log (Settings tab) and also written to `logs/eventlog_YYYYMMDD.txt`.

## How it works

### 1. Talking to the devices

All three devices are connected over Ethernet and addressed with **PyVISA** using SCPI commands. Their IP addresses are set in the Settings tab, which builds the VISA addresses from them (e.g. `TCPIP0::<ip>::inst0::INSTR`). Each device has its own controller class in `devices.py`:

- **`OSAController`** sets center wavelength, span, resolution, video bandwidth (integration), number of points, smoothing, reference level and level offset (`CNT`, `SPN`, `RES`, `VBW`, `MPT`, ...). It starts a sweep with `SSI` and waits for it with `*OPC?`. Then it reads the wavelength range with `DCA?` and the trace in dBm with `DMA?`.
- **`WavegenController`** sets frequency, pulse width, amplitude (Vpp) and offset on channel 1 of the function generator (`SOUR1:FREQ`, `SOUR1:PULS:WIDT`, ...). In the setup, the generator clocks the pulse driver, so its frequency sets the pulse repetition rate.
- **`ScopeController`** reads the waveforms of the selected channels as a binary block (`CURVe?`) and converts them to volts using `WFMPRE:YMULT/YZERO/YOFF`. The time axis comes from `WFMPRE:XINCR`.

Every value that is set is read back right away and compared with the set value (`write_and_query`). If they don't match, the measurement stops with an error. Each controller uses a lock, so the measurement thread and the GUI never talk to a device at the same time. Every command and every answer is written to a log queue, which the Settings tab shows as the event log and also saves to `logs/`.

### 2. One sweep

The measurement runs in a background thread, so the GUI stays usable. For every entry of the measurement, the program does the following:

1. **Set the parameters.** For a FreqScan, it sets the generator frequency. For a ParamScan, it applies the whole table row (e.g. frequency, pulse width, center wavelength, span). Values without remote control, like the lab power supply voltage, are asked for in a popup, and the thread waits until you click OK. After that, the setup gets 0.2 s to settle.
2. **Run the OSA sweep.** The program sends `*CLS`, `SSI` and `*OPC?`, which waits until the sweep is finished.
3. **Read the scope.** It reads the traces of all active channels.
4. **Read the spectrum.** It gets the wavelength axis and the power in dBm, and calculates the power in mW.
5. **Find the peak (FreqScan/ParamScan only).** It takes the maximum of the spectrum (frequency, peak power, peak wavelength). This is not a fit.
6. **Collect the metadata.** It stores all current settings for this sweep as a dict.

The results of each sweep are appended to lists. When all sweeps are done, the lists are **stacked** into 3D arrays with `np.stack`. If the scope is not used or a reading fails, the program inserts a NaN array of the same shape instead, so the stack always works.

### 3. Data format

All arrays and metadata are saved together in a compressed NumPy file (`.npz`):

| Key | Shape | Content |
|---|---|---|
| `spectra` | (sweeps, points, 3) | wavelength [nm], power [dBm], power [mW] |
| `scope` | (sweeps, samples, 5) | time [s], CH1–CH4 [V] (channels not recorded = NaN) |
| `peaks` | (sweeps, 3) | frequency [Hz], peak power [dBm], peak wavelength [nm] (FreqScan only) |
| `metadata` | string | the metadata as JSON |

**Metadata:** For every sweep, the metadata stores a timestamp, the sweep number, all OSA settings (resolution, integration, span, center wavelength, points, reference level, offset), generator frequency and pulse width, power supply voltage, fiber length, instrument, the scope channel names from the Settings tab, a note, and the units of all columns and parameters. A measurement with more than one sweep keeps one entry per sweep under `individual_sweeps`. The same metadata is also written to a `.json` file next to the `.npz`, so you can read it without Python.

**Folders and file names:**

```
measurements/
└── YYYYMMDD/
    ├── Spectra/     0001_Spectra_HHMMSS.npz   + .json   (Single)
    ├── FreqScan/    0001_FreqScan_HHMMSS.npz  + .json
    ├── ParamScan/   ...
    └── TimeScan/    ...
```

The running number counts up per day and mode.

**Loading a measurement:**

```python
import json
import numpy as np

d = np.load("measurements/20250705/FreqScan/0001_FreqScan_153012.npz")
spectra = d["spectra"]                      # (sweeps, points, 3)
meta    = json.loads(str(d["metadata"]))

wl, p_dbm = spectra[0, :, 0], spectra[0, :, 1]   # first sweep
```

## Files

| File | Content |
|---|---|
| `main.py` | start file and main window |
| `devices.py` | device controllers (OSA, function generator, oscilloscope) |
| `measurement_gui.py` | measurement tab with all measurement modes |
| `settings_tab.py` | settings tab: IP addresses, channel names, event log |
| `helpers.py` | metadata, saving, frequency list, unit conversion |

## Getting started

1. Install Python 3.11 or newer and a VISA backend (e.g. NI-VISA or Keysight IO Libraries).
2. Install the packages and start the program:

   ```bash
   pip install -r requirements.txt
   python main.py
   ```

3. Open the **Settings** tab and enter the IP addresses of your own OSA, function generator and oscilloscope. They are saved in `settings.json` and loaded again at the next start.
4. In the **Measurement** tab, click **Connect all** (or click the LED of a single device). An LED turns green when its device is connected. In the **event log** in the Settings tab you can see every SCPI command that was sent and every answer, so you can check right away whether your devices understand the commands.
5. Start with a **Single** sweep before you run a scan.

## Using other devices

The program was only tested with the three devices listed above (Anritsu MS9740A, Keysight 33500B, Tektronix DPO7354). Other models often use different SCPI commands. All commands are in `devices.py`:

| Device | Where to find the commands |
|---|---|
| OSA | `OSAController._MAP_Q` (queries) and `_MAP_W` (write commands) |
| Function generator | `WavegenController._MAP_Q` and `_MAP_W` |
| Oscilloscope | directly in the methods of `ScopeController` (`connect`, `get_osc_waveform`, `init_parameters`) |

For the OSA and the function generator you usually only need to change the command strings in the two dictionaries. The rest of the program uses the keys (e.g. `'central_wl'`, `'frequency'`), not the commands themselves.

**Tip:** An AI assistant (e.g. Claude or ChatGPT) can adapt the commands for you. Give it `devices.py` and the SCPI programming manual of your device, and ask it to rewrite the commands for your model. Afterwards, test each command and check the answers in the event log.

## Acknowledgements

Special thanks to **Dr. Bismarck Costa Lima** for providing example code for connecting the measurement instruments via PyVISA and for helping to debug the connection. I could always count on his advice and hands-on help in the lab whenever I had a question. Without his support, this program would probably not exist.

## License

[PolyForm Noncommercial 1.0.0](LICENSE): free to use, share and modify for any noncommercial purpose (personal, research, education). Commercial use and selling are not allowed.
