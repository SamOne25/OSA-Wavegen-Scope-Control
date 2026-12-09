# OSA-Wavegen-Scope-Control

(formerly AIO Control)

Measurement software that controls an optical spectrum analyzer, a function generator and an oscilloscope together over LAN, reads out their signals and saves them.

It was written for the practical part of my master's thesis (EAH Jena) at the Pontifícia Universidade Católica do Rio de Janeiro (PUC-Rio), 2025. There it was used with a laser interrogator to measure fiber Bragg gratings (FBGs) in an optical fiber.

> **Status:** This is a research prototype and still contains known bugs. A successor program is in development that fixes these issues. Until then, this version is provided as is.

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

## Files

| File | Content |
|---|---|
| `main.py` | start file and main window |
| `devices.py` | device controllers (OSA, function generator, oscilloscope) |
| `measurement_gui.py` | measurement tab with all measurement modes |
| `settings_tab.py` | settings tab: IP addresses, channel names, event log |
| `helpers.py` | metadata, saving, frequency list, unit conversion |

## Installation

Python 3.11 or newer and a VISA backend (e.g. NI-VISA or Keysight IO Libraries) are needed.

```bash
pip install -r requirements.txt
python main.py
```

The IP addresses of the devices are set in the Settings tab and stored in `settings.json`.

## Output

Measurements are saved in the folder `measurements/` next to the program files as `.npz` (data) and `.json` (metadata).

## License

[PolyForm Noncommercial 1.0.0](LICENSE): free to use, share and modify for any noncommercial purpose (personal, research, education). Commercial use and selling are not allowed.
