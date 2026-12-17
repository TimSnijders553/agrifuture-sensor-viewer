# App bug test report

Tested: 24 November 2026, Windows, Python 3.13, Node.js 25.2.1, headless Google Chrome.

The initial audit below records the original failures. Fixes have now been applied; see the resolution table. Tests use isolated account/database fixtures and simulated serial/browser API responses; production accounts and saved readings were not edited.

## Fix verification

| Finding | Resolution |
|---|---|
| BUG-001 | Fixed: live air differences require valid contributing values for each metric. |
| BUG-002 | Fixed: startup messages clear previous readings and timestamps while preserving the connection and selected baud. |
| BUG-003 | Fixed: a successful state response clears its polling error; unrelated errors remain visible. |
| BUG-004 | Fixed: only invalid credentials consume the failed-login allowance. Ten failed attempts still trigger throttling. |
| BUG-005 | Fixed for the reproduced stale-port case: manual Connect rescans ports, preserves an available selection, and requires a choice if the old selection vanished and multiple ports exist. |
| Account picker | Fixed: school labels accompany suggestions while the submitted value remains the username. |
| Password reveal | Fixed: passwords initially appear masked; Show/Hide controls reveal or mask them. |
| Mac/Linux installer | Fixed: dependency installation failure exits with failure and does not print setup success. Native Mac/Linux verification remains outstanding. |
| Missing graph buckets | Fixed: one or more missing buckets break the plotted line. |

Validation: 32 Python tests pass, including new parser/reset and successful-login regressions. `node tests/probe_reconnect.cjs` passes checks for unchanged/changed ports, absent/ambiguous boards, manual disconnect behavior, and polling recovery. The Chrome suite additionally checks graph gaps, school labels, password reveal, and polling recovery. Hardware and real MySQL acceptance checks remain outstanding; the user's exact hardware reconnect sequence has not been independently verified.

## Original audit results and coverage (before fixes)

`python -m unittest discover -s tests -v`: **29 passed**.

`node tests/test_dashboard.cjs`: **passed**. Screenshots are generated in `data/dashboard-history-desktop.png` and `data/dashboard-live-mobile.png`.

| Feature | Checks performed | Result / limit |
|---|---|---|
| First admin setup | One-time setup, forced admin role, browser setup form | Passed with fixtures |
| Sign-in and sessions | Valid/invalid passwords, salted hashes, expiry, logout, reset revocation, throttling | Existing checks pass; BUG-004 found by additional probe |
| Account picker | Suggestions, typed admin name, unavailable list fallback | Passed; school labels absent (see discrepancy below) |
| Account administration | Separate create page, editing, school/role changes, password reset, legacy passwords, last-admin protection | Passed with fixtures |
| Permissions | User/admin HTTP restrictions, CSRF protection, private files and public assets | Covered by existing HTTP checks; no penetration test claim |
| Live sensor readings | Parsing, partial invalid data, startup text, offline rendering, differences | Existing checks pass; BUG-001/002 found by additional probes |
| USB connection | Recognizable port detection, manual baud selection, invalid baud preservation, automatic connection/reconnection, disconnect persistence | Original checks pass; additional changed-port probe reproduces BUG-005; physical hardware unverified |
| Serial monitor | Raw/incomplete lines, buffer limit, clearing, selected user, offline user | Passed with fixtures |
| Recording | Valid values, error rejection, timestamps, queue restart, retry, school/account ownership | Passed with isolated storage; real MySQL unverified |
| History | Nine graphs, recorded/sample selection, school filtering, all-time bounds, selected date, lazy loading, refresh | Passed with fixtures; real MySQL unverified |
| Navigation and layout | Live/history tabs, keyboard switching, Dev mode, admin links, 390px mobile overflow | Browser checks passed |
| Languages | Language changes and reuse of loaded history exercised | Existing browser checks passed; complete translation accuracy not manually verified |
| Error recovery | State endpoint failure and subsequent healthy state | Failure display passes; BUG-003 found by additional probe |
| Installation and launch | Windows/Mac/Linux scripts reviewed | Not installed/launched on fresh OS environments |
| Database setup and seed tools | Source reviewed; sample determinism covered by Python suite | Not executed against real MySQL to avoid altering existing data |

Every feature area was assessed, but this is not complete end-to-end certification. Hardware, fresh installation, real database integration, and Mac/Linux behavior require further testing.

## Original confirmed bugs (fixed as described above)

### BUG-001 — Air comparison can show a value when a contributing sensor failed

Priority: medium. Location: `server.py:249`, `web/js/app.js:271`.

Reproduce with `SensorReader()._parse_line()` using:

```text
Air #1: nan C 50 % #2: 23 C 55 % difference: 0.7 C -5 %
```

Actual: `air1.temperature` is `None`, but `airDifference.temperature` is `0.7`; the live renderer displays that comparison. The recorder correctly excludes it, so live and stored results disagree.

Expected: suppress the temperature comparison when either temperature is invalid. Independently suppress the humidity comparison when either humidity is invalid.

Suggested fix: apply the same contributing-value checks to live air differences as to recorded differences and live water differences. Add partial-failure parser assertions for both metrics.

### BUG-002 — ESP32 restart leaves previous sensor readings visible temporarily

Priority: medium. Location: `server.py:216`.

Reproduce: parse a valid water or air line, then call `_parse_boot_line('rst:0x10 (RTCWDT_RTC_RESET)')` immediately, without sending fresh measurements.

Actual: the message changes to sensors offline, but values and freshness timestamps remain unchanged. Probe confirmed water temperature stayed `20.0` and its timestamp was unchanged. The browser can continue displaying old values and OK badges until the existing 10-second freshness timeout expires.

Expected: recognized board restart invalidates previous readings immediately; fresh values reappear only after new sensor data arrives.

Suggested fix: clear sensor values and freshness timestamps when restart is detected. Test a restart after valid readings, rather than only startup before readings.

### BUG-003 — Reader error banner remains after state polling recovers

Priority: medium. Location: `web/js/app.js:279`, `refreshState()`.

Reproduce: keep a board connected; make `/api/state` fail once, then restore successful responses with current readings. Avoid clicking Connect or another action that clears notices.

Actual: the connected indicator/readings recover, but the error notice still tells the user to restart the reader. Confirmed by executing the application code in a Node VM with DOM stubs: set the reader failure notice, then paint a healthy connected state; the notice and error class remain.

Expected: successful state polling clears the transient state-polling error. Preserve unrelated errors where appropriate.

Suggested fix: track which operation produced a notice, and clear a polling failure when that operation recovers. Add a browser assertion after the existing `failState=false` step.

### BUG-004 — Successful sign-ins exhaust the failed-login allowance

Priority: medium. Location: `accounts.py:140`.

Reproduce: sign in successfully ten times within a minute, then attempt another correct sign-in. Additional isolated account probe performed this sequence without any wrong passwords.

Actual: ten sign-ins succeeded, then the next returned `Too many login attempts. Wait one minute and try again.` Attempts are added to `failures` before credentials are checked and successful attempts are never removed. This allowance is shared across accounts.

Expected: successful sign-ins should not exhaust a failed-login allowance. If all-attempt rate limiting is intentional, make that policy explicit and avoid describing the bucket as failures.

Suggested fix: separate failed authentication tracking from any intentional overall request limit. Test repeated valid sign-ins and multiple accounts alongside repeated invalid passwords.

### BUG-005 — Reconnect can target a stale port after automatic connection and disconnect

Priority: high (blocks reconnecting until the port list is refreshed). User reported an automatically connected Arduino could not reconnect after disconnection.

Locations: `web/js/app.js` — `refreshPorts()`, the Connect/Disconnect click handler, and `tryAutoConnect()`.

Investigation: reproduced one concrete failure path using the real dashboard JavaScript with simulated DOM and USB API responses. This does not establish that a changed port caused the user's exact hardware failure. A control with the port unchanged successfully reconnected.

Reproduction:

1. Let automatic connection connect the Arduino on `COM7`.
2. Click **Disconnect**. This also disables automatic connection, as documented.
3. Unplug/replug the board so the operating system assigns `COM8`.
4. Click **Connect** without first clicking **Find Arduino**.

Actual: the dropdown retains `COM7`; Connect sends `COM7` and fails even though the board is available on `COM8`. Further manual retries reuse the stale selection. Automatic retries are disabled by the explicit Disconnect action.

Expected: the reconnect flow detects an unavailable selected port and refreshes available ports, allowing the user to reconnect to the board at its current port. Explicit Disconnect disabling automatic connection is intentional and is not itself a bug.

Verified workaround for this reproduced case: click **Find Arduino**, select the board's current port, then **Connect**. Re-enabling **Connect automatically** is another option for a single recognized board in normal view, but was not exercised by this probe.

Original evidence: the diagnostic reproduced unchanged-port success, changed-port failure using stale `COM7`, and successful recovery using Find Arduino. It has now been converted into a regression test that expects automatic port refresh on manual Connect. The Chrome fixture now also rejects stale port requests and changes the port during its reconnect check.

Suggested fix: refresh ports during reconnect or after a port-open failure; preserve a selection only while it is available. Avoid silently selecting another board when multiple boards exist. Add browser cases that reject stale ports, change the available port after disconnect, and cover both manual Disconnect and physical USB loss.

Still to verify with hardware: failure with the same port, delayed driver release, and immediate unplug/replug. Automatic connection failures also impose a 30-second retry delay; a temporary port-open failure can therefore appear unresponsive during that interval. No physical board sequence was run during this investigation.

## Original additional implementation/documentation discrepancies (addressed above)

These were found by source review, not reproduced as full browser failures:

- `README.md` says the username picker shows each account's school. `web/js/auth.js:54` renders only usernames, even though the API supplies schools. Existing browser tests explicitly expect no option label. Decide the desired behavior and align UI, documentation, and tests.
- `README.md` describes a Show control for account passwords; `web/js/auth.js:137` writes passwords directly into table cells. Password availability to admins is intentional, but the documented reveal interaction is absent.
- `install.command` prints “Setup complete” even if pip fails because it does not check the exit status. Verify on Mac/Linux with a failing installer command and add a failure branch before reporting success.
- `web/js/graphs.js:75` breaks a graph only when point separation exceeds two buckets. Exactly one missing bucket produces a two-bucket separation and is connected, despite the README saying missing buckets break the line. Add a fixture with points at bucket 0 and bucket 2 to verify the intended gap behavior.

## Remaining acceptance checks

Use an actual ESP32 and local test MySQL database to verify installation, initial setup, real recording/history, database outage and recovery, USB unplug/replug, a port occupied by Arduino IDE, all supported baud selections, physically detached sensors, board restarts, and browser-closed recording. Repeat launch/install checks on Mac/Linux. Review all translated screens and serial controls visually, including mobile and keyboard access. Do not run database setup or seed scripts against valuable data merely to complete QA.
