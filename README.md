# Arduino Sensor Viewer

A local webpage that reads the four sensor values from the Arduino over USB. It uses 115200 baud continuously for both startup text and sensor readings. Set the Arduino sketch to `Serial.begin(115200)`. Startup lines such as `rst:0x10` are recognized and ignored as sensor data. The readings stay on this computer.

## First-time setup

1. Install Python 3 if it is not already installed.
2. Windows: double-click `install.bat`.
3. Mac: double-click `install.command`. If macOS blocks it, right-click the file and choose **Open**. Linux: run `bash install.command` in this folder.

## Each time you use it

1. Plug the Arduino into the computer with USB.
2. Close Arduino IDE's Serial Monitor if it is open.
3. Windows: double-click `START.bat`. Mac: double-click `START.command`. Linux: run `python3 server.py` in this folder.
4. Sign in (on first launch, create the admin account). A single recognized Arduino/ESP32 connects automatically. You can also choose a port and click **Connect**.
5. Leave the black terminal window open while you use the page. Close it to stop the viewer.

The page is served at `http://127.0.0.1:8765` and only listens on this computer. It does not publish readings online.

## Other sensors

Besides the fixed `Air ...` and `Water ...` lines, the board may print any other sensor as
`Name: value unit` (one per line, or several separated by `;`, `|` or `, `):

```
TDS: 420 ppm
Float switch: 1
pH: 6.8; EC: 1.2 mS/cm
```

Each name gets its own card under **Other sensors** and its own graph in **Measurement history**;
readings are saved like the air and water readings. Units are optional (`C` is shown as °C),
switches may send `1`/`0` or `ON`/`OFF`, and `nan` means "no value". A card shows *Sensor offline*
after 30 seconds without a value. Avoid printing other `text: number` lines (such as `Loop: 5`):
they would also become sensors. At most 24 other sensors per board are shown.

## Online server mode

The same code can also run on a web server (see `deploy/INSTALLEREN.md`, in Dutch, and
`deploy/install-vps.sh`). Online, the **browser** reads the Arduino with the Web Serial API
and sends the raw serial text to the server, which parses and records it for the signed-in
account's school. Nothing needs to be installed on the school computers.

- Browsers: Chrome, Edge, Opera, and Firefox 151+ on a computer (not Safari, iPad or iPhone).
  The page must be served over `https://`.
- The first time, click **Find Arduino** and choose the board in the browser's dialog.
  After that the page connects automatically when the board is plugged in.
- Recording continues only while the dashboard tab stays open.
- Port and speed: with **Baud rate** on *Auto*, the page tries every allowed port (USB boards first) and the
  common speeds when several ports are allowed or no sensor lines arrive within 8 seconds, and remembers
  what worked. **Auto-detect** searches again; the port list (numbered, the browser hides COM names) and
  the baud rate can also be chosen by hand. A yellow box then shows the last lines the board sent.
- Each account has its own board connection; admins can watch any account's raw output
  in **Serial monitor** → **View user**.
- Readable password copies are not stored or shown online.

Settings (environment variables): `SENSOR_VIEWER_MODE=online`,
`SENSOR_VIEWER_HOSTS=example.org,www.example.org` (allowed host names), and optionally
`SENSOR_VIEWER_PORT` (default 8765). The server still listens on 127.0.0.1 only; Nginx
forwards HTTPS traffic to it. Create the first admin before going public with
`python -m scripts.create_admin`. Run `node tests/test_online_browser.cjs` to check
online mode end to end with a simulated USB board.

## Automatic connection

**Connect automatically** is enabled by default while the signed-in dashboard is
open. It checks every three seconds for a recognizable Arduino, ESP32, or common
USB serial adapter, including boards plugged in after opening the page. A USB
interruption reconnects automatically when that board is detected again.
Automatic connections always use 115200 baud and the signed-in account's school.
The same Arduino can be used by every school. Signing in switches future readings to that account's school while preserving the USB connection.

If multiple recognizable boards are found, choose one and click **Connect**.
Unrecognized ports remain available for manual connection using **Find Arduino**.
Close the Arduino IDE Serial Monitor first. Failed connection attempts wait
30 seconds before retrying and leave their error visible.

Clicking **Disconnect** turns automatic connection off for this browser tab,
including after refreshing it. Check **Connect automatically** to resume.
Manual **Connect** refreshes the USB port list before reconnecting, so a board
that has moved to another port can be selected. If the old port disappeared and
several ports are available, choose the board and click **Connect** again.
Unchecking the switch leaves an active connection running and prevents future
automatic connections. In Dev mode, connections stay manual so your selected
baud rate is respected. Detecting newly plugged-in boards requires the signed-in
dashboard to remain open; an existing connection continues recording with it closed.

## Recording to MariaDB / MySQL

## Measurement graphs

The dashboard has two tabs: **Live readings** shows the four sensors with large
readings and their current differences. **Measurement history** shows all nine
graphs: temperature and humidity for each air sensor, temperature for each water
sensor, and the three recorded differences. Both views group Air and Water
separately. In History, use **Show difference graphs** to expand the comparisons.
The connection strip stays visible in both tabs. **Find Arduino** rescans USB
ports without reloading the page. A disconnected Arduino does not prevent you
from opening saved history. Arrow keys, Home, and End also switch between tabs.
Choose the last hour, 6 hours, 24 hours, 7 days, or **All time**,
then use **Refresh graphs** to load current history. Times use this computer's
local timezone. Points are averages within time buckets (up to about 600 per
graph); missing buckets break the line. History remains visible without USB.
**All time** includes readings from the earliest saved measurement for your school.
Longer histories use larger averaging buckets; original readings remain in MySQL.
No additional installation is needed beyond the existing local database setup.
Recording requires the viewer running and the Arduino connected; it cannot recover
measurements from before recording began or while the viewer was stopped.
Graphs load when you first open the History tab; changing languages reuses the
loaded data. The Sample data option and all Dev mode controls remain available.

To preview graphs without sensors, run these commands with local MySQL running:

```text
python -m scripts.setup_database
python -m scripts.seed_sample_data
```

For XAMPP with an empty root password, use `python -m scripts.setup_database --empty-password`.
Then restart the viewer, scroll to the graphs, and select **Sample data**.
The seed command adds 24 hours of generated readings to the separate
`sample_readings` table. It preserves real readings and accounts. Rerun it to
generate a fresh sample period; overlapping timestamps are not duplicated.
Graphs load from the signed-in `/api/history?source=recorded&hours=24` endpoint;
`source=sample` reads only the sample table. Recorded history is restricted to the signed-in account's school.

## Recording details

For three days of School 1 graph testing based on the Lesson 6B Arduino sketch,
run `python -m scripts.seed_school_mock_data`. This adds simulated readings every two
seconds to School 1's recorded history, using the sketch's random changes,
bounds, and printed precision. Sign into School 1, select **Recorded readings**
and **Last 7 days**, then **Refresh graphs**. Other schools and existing readings
are preserved. These mock rows have `account_id = NULL` and deterministic IDs
from the script's mock namespace; no real user's account is impersonated.
Overlapping reruns do not duplicate the same mock timestamps and series.

This computer is configured to use the local XAMPP MySQL/MariaDB service.
Keep that service running, then launch the viewer and connect the Arduino as usual.
The page shows the database connection status and number of measurements waiting to be saved.
Recording continues with the browser closed while the Python server remains running and connected.

The database is `esp32_sensors`, table `readings`. Each valid measurement has:

- `id`: unique ID, preventing duplicate entries during retries.
- `recorded_at`: the computer's UTC reception time, including microseconds (not the ESP32 measurement time).
- `school_id` and `account_id`: the school and account receiving readings when they were measured.
- `sensor`: `air1`, `air2`, `water1`, `water2`, `air_difference`, or `water_difference`.
- `measurement`: `temperature` (degrees Celsius) or `humidity` (percent).
- `value`: the numeric reading.

Every valid value is recorded, even if unchanged. Invalid/non-finite values such as `nan`,
and water temperature `-127`, are skipped. Other valid measurements from that line are
still saved. Reported differences are saved only when both contributing measurements
and the difference are valid. Startup text and sensor errors are not stored.

If MySQL is unavailable, valid measurements wait in `data/pending.sqlite3` and retry
automatically, including after restarting the viewer. This SQLite file is only a retry
queue; the history is stored in MySQL. Do not delete `data` while readings are pending.
No readings can be collected while Python is stopped or USB is disconnected.

Database credentials are generated in `data/database.json`, excluded from Git and
blocked from the local web server. The database application account can only select,
insert, and update the readings, schools, and accounts tables. Back up the MySQL
database to preserve your history.

Example history query (timestamps are UTC):

```sql
SELECT recorded_at, sensor, measurement, value
FROM esp32_sensors.readings
ORDER BY recorded_at DESC
LIMIT 100;
```

On another computer, install and start a local MariaDB/MySQL server, run the normal
dependency installer, then run `python -m scripts.setup_database`. Enter the local MySQL
root password when prompted. The setup creates the database, table, and recorder
account; it does not install the database server. To check an existing setup, run
the same command again. No ESP32 sketch changes are needed; baud stays 115200.

Run recording checks with `python -m unittest discover -s tests -p test_database.py -v`.

## Schools and accounts

The sign-in username field is a searchable dropdown of shared user accounts,
with each account's school shown beside it. Choose an account or type its name,
then enter its password. Admin usernames are typed manually. The account picker
only exposes usernames and school names; passwords remain admin-only. If the
list cannot load, you can still type a username and sign in normally.

The existing `esp32_sensors` database also contains `schools` and `accounts`.
Schools start with IDs `1`, `2`, and `3` and names `1`, `2`, and `3`.
Each account has an automatically assigned `id`, unique `username`, required
`school_id`, and a `role` of `admin` or `user` (default `user`). The school name
comes from the linked school record rather than a separate copy on each account.
An account must reference an existing school. Accounts are not seeded automatically.

Run `python -m scripts.setup_database` to add these tables to an existing installation;
use `python -m scripts.setup_database --empty-password` for XAMPP with an empty root password.
This preserves saved readings and existing school names. New readings are saved for the signed-in account and its school.
Recorded history only shows the signed-in account's school, including for admins.
Run database setup again and restart the viewer to add the required columns.
Existing readings and pending measurements without school information remain
unassigned and are excluded from school history. Generated sample data is shared.
Signing in with another account switches future readings to its school without
disconnecting the Arduino. On a shared computer, the most recent sign-in selects
the school receiving readings; viewing another open tab does not change it.
Signing out of the receiving account pauses recording and leaves USB connected.
Any signed-in school can connect the same board and view its live readings.
Retries preserve the original school and account; school changes on an account
only affect its next connection. This still uses MySQL on this laptop; a shared
service is required to collect uploads from multiple laptops centrally.

Restart the Python server after upgrading. The first visit shows **Create your
admin account** when no admin exists. Choose a username, school, and password
(10 to 128 characters). There is no default password. Then use **Manage accounts**
to edit usernames, schools or roles, or reset passwords. Use **Create account**
in the admin navigation to add users on a separate page. The last
admin cannot be demoted. Regular users cannot open administration or its API.
Both roles can use the sensor viewer. Only admins can use Serial monitor, clear raw
serial output, or change the baud rate.

Passwords are managed in **Manage accounts** by admins only. Regular users cannot
change passwords. Admins can use **Show** beside any account to view its saved
shared password, and **Edit** to set a new one (including for other admins or
themselves). Leave the password field empty to keep the current password.
Existing passwords created before this feature cannot be recovered from their
hashes: reset them once to make the new shared password viewable. Creating or
resetting a password now saves a readable copy in `accounts.shared_password`
for admin viewing, alongside the salted scrypt hash used for sign-in. This applies
to both user and admin accounts. The ordinary sign-in/session API never returns
the readable password. Use **Sign out** when finished.
Sessions expire after eight hours or a server restart. Resetting a password ends
all sessions for that account; role changes apply on the next request. Sign-in passwords
are checked against salted scrypt hashes. Existing accounts without a password cannot
sign in until an admin sets one. Create accounts through the admin page so their
passwords are hashed correctly. MySQL must be running to sign in and use accounts.

Run account and HTTP permission checks with `python -m unittest discover -s tests -p test_accounts.py -v`.
These checks use an isolated test store and do not change your MySQL accounts.

Example account lookup:

```sql
SELECT a.id, a.username, a.school_id, s.name AS school, a.role
FROM esp32_sensors.accounts AS a
JOIN esp32_sensors.schools AS s ON s.id = a.school_id;
```

## Serial monitor / Dev mode

Administrators can use **View user** in the serial monitor to choose an account.
The monitor shows raw output from the board connected by that account, or a clear
offline message when that user has no connected board. Signing in as another
account does not relabel the board's serial output. **This computer** shows the
existing local monitor. This version still reads USB boards on this computer only;
boards on other computers need a future sharing connection.

Click **Serial monitor** in the navigation bar to see raw USB output (115200 baud by default), including
startup messages, sensor errors, and text that is not recognized as a reading.
Use **Back to sensors** to return to the normal display. The same USB connection
and valid-data recording remain active in either view. Close Arduino IDE's Serial
Monitor before connecting here.

The **Baud rate** dropdown appears beside **Connect** in Serial monitor. Choose a common rate
before connecting, or change it while connected to reconnect at that speed.
Reconnecting may restart the board. The selected rate must match `Serial.begin(...)`
in the board's sketch; this selector changes the computer's connection only.
Leaving Dev mode keeps the current connection speed. New connections made from
the normal sensor view use 115200. No automatic baud switching takes place.

The monitor keeps the most recent 200,000 characters in memory, including output
received before you opened Dev mode. It updates every half second while open.
Turn off **Auto-scroll** to inspect earlier output. **Clear output** clears the
shared monitor buffer only; it does not delete database records. Restarting the
Python server clears this temporary output. Raw output is not saved to MySQL.

## If the Arduino is not listed

Check that the USB cable carries data, the board is plugged in, and the Arduino IDE Serial Monitor is closed. On some computers, the USB driver for the Arduino board may need to be installed.

If a connected sensor shows **Sensor offline**, check that sensor's power, ground, and data connections. For a DS18B20, also check its 4.7 kOhm pull-up resistor.

**Sensor offline** means no readings have arrived yet, the Arduino is disconnected, or that sensor group has stopped sending readings for more than 10 seconds. ESP32 startup text alone does not count as sensor data. Old readings are hidden until fresh readings arrive.

## Project layout and development

- `web/`: HTML pages, with styles in `css/` and browser code in `js/`.
- `web/partials/`: dashboard navigation and shared admin navigation. The server
  inserts these into pages before sending them to the browser. Edit navigation here.
- `server.py`: local HTTP routes and USB serial reader.
- `accounts.py` and `database.py`: account/session handling and reading storage.
- `scripts/`: database setup and optional sample-data tools. Run from the project
  folder using `python -m scripts.setup_database` (or the other module names).
- `tests/`: isolated Python checks and the headless Chrome dashboard checks.
- `data/`: private runtime configuration and pending readings; excluded from Git.

Keep the START and install files at the top level for easy access. Page URLs stay
unchanged; only public pages and explicitly listed assets are served. HTML partials
are internal and cannot be requested directly. No build step or internet is needed.

Run all Python checks from the project folder:

```sh
python -m unittest discover -s tests -v
node tests/test_dashboard.cjs
node tests/probe_reconnect.cjs
```

The browser check needs Node.js with WebSocket support and Google Chrome installed.
Set `CHROME_PATH` if Chrome is installed somewhere else. It uses temporary fixtures
and does not change real accounts or readings.
