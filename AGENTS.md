# Project notes for Codex

## What this project does

This is a local-only webpage for viewing four sensors connected to an ESP32/Arduino over USB. A small Python server reads the board's serial output and serves the page at `http://127.0.0.1:8765`. It does not send readings to the internet.

The page is for non-technical users: keep the readings large, labels plain, and connection or sensor problems easy to understand.

## How the pieces fit together

- `server.py` serves the page and reads the USB serial port using `pyserial`.
- `web/` contains the HTML pages, `css/style.css`, `js/` browser code, and `partials/` navigation templates.
- `tests/` holds automated checks; run `python -m unittest discover -s tests -v`.
- `scripts/` holds database tools; run them from the root with `python -m scripts.setup_database`, for example.
- `requirements.txt` lists the Python dependency.
- `install.bat` / `install.command` install that dependency.
- `START.bat` / `START.command` launch the local server and open the page.
- `README.md` has the end-user setup steps.

The server listens only on `127.0.0.1` (this computer) on port `8765`.

## Serial behavior to preserve

Default to 115200 baud for both ESP32 startup text and sensor readings. The Arduino sketch uses `Serial.begin(115200)`. The user has requested a baud-rate selector in Dev mode: allow explicit selection of common rates there. Normal-view connections still default to 115200. Never switch baud rates automatically for startup text.

The parser reads lines in this format:

```text
Air  #1: 24.5 C 50 %   #2: 23.8 C 55 %   difference: 0.7 C -5 %
Water #1: 20.1 C   #2: 19.8 C   difference: 0.30 C
```

ESP32 startup lines such as `ets ...`, `rst:...`, `load:...`, and `entry ...` are status messages, not sensor readings. Ignore them as sensor data. `nan` from a DHT22 and `-127` from a DS18B20 mean that sensor reading failed; show **Sensor offline**, as requested by the user when sensors are not attached.

## Important behavior

- Only one program can use the Arduino serial port at a time. The Arduino IDE Serial Monitor should be closed while the webpage is connected.
- Keep the page usable without an internet connection after `pyserial` is installed. Avoid external fonts, scripts, or services.
- Local mode (default) stays local-only: do not publish readings or bind the server to a network address.
- Online mode (`SENSOR_VIEWER_MODE=online`) was requested later: the browser reads USB with Web Serial (`web/js/app.js`)
  and posts raw text to `/api/browser-serial`; the server keeps parsing in `server.py`. The server still binds to
  127.0.0.1 behind Nginx. Deployment: `deploy/install-vps.sh`.
- When changing the Arduino output format, update the parser in `server.py` to match it.
