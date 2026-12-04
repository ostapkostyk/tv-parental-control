# tv-parental-control — TV time limits for kids, controlled from Telegram

### 🇺🇦 [Батьківський контроль для телевізора через Telegram — українська версія](README.uk.md)

A small self-hosted service that keeps a **Google TV / Android TV** switched off outside the hours you allow.
You control it from a **Telegram bot**: set a daily schedule, give extra time with one tap, or allow the TV
for the rest of the day. It runs on any always-on Linux machine in your home network (a home server,
a NAS, a Raspberry Pi) and talks to the TV directly over the local network — no ADB, no developer mode,
no IR blaster, no cloud service.

## Why

Built-in parental controls on smart TVs are usually limited to app restrictions and PINs, and they are
configured on the TV itself. This project gives parents a simple remote "on/off switch with a schedule"
for the whole TV, including HDMI inputs and game consoles connected to it, from their phones.

## How it works

```mermaid
flowchart LR
    P["👨‍👩‍👧 Parents<br/>Telegram app"] -- "buttons" --> API["Telegram<br/>Bot API"]
    API <-- "long polling<br/>(outgoing HTTPS only)" --> S["tv-parental-control<br/>home server"]
    S -- "Android TV Remote protocol v2<br/>TCP 6466 / 6467, local network" --> TV["📺 Google TV /<br/>Android TV"]
    K["🧒 Remote control"] -. "switches the TV on" .-> TV
```

1. The service keeps trying to connect to the TV every few seconds. A TV in deep standby is completely
   offline, so most attempts simply time out — that is expected.
2. As soon as somebody switches the TV on, it appears in the network (2–4 seconds on the tested TV).
   The service connects and receives the TV's power state.
3. If the TV is not allowed at that moment, the service sends the **POWER** key, exactly like the
   Google TV app on a phone does. The TV switches off within about **10 seconds** after being turned on.
4. If the TV is allowed, nothing happens. When the allowed time ends while the TV is on, it is switched
   off immediately.

The TV only offers a POWER *toggle*, not a dedicated "off" command, so the service sends it only when
the TV reports that it is on, and never twice in a row.

The connection to Telegram is outgoing only: no port forwarding, no public IP, no web server.

## Features

- **Four modes**, switched with one tap: **Allowed always**, **Blocked always**, **By schedule** and
  **Allowed for 30 min / 1 h / 2 h** (temporary). See [Modes](#modes) for how they connect.
- **Schedule with up to three time windows** for all days, e.g. `15:00-17:00` and `19:00-20:30`.
  Overlapping or adjacent windows are merged; windows over midnight (`20:00-01:00`) are supported.
- **Temporary allowance** returns to the schedule if it was started from *By schedule*, otherwise the TV
  is blocked when the time is up. The durations are configurable.
- **One pinned control panel** in the chat that updates itself (mode, schedule, next change, TV on/off).
  No commands to type after the first `/start`.
- **Pairing from the bot** — *Settings → Connect to TV*, enter the code shown on the TV screen.
- Several parents can use the same bot; everyone else is ignored.
- Bot languages: English, Ukrainian, German, Spanish, French, Portuguese (Brazil), Italian, Polish, Dutch,
  Romanian and Greek (chosen in the configuration).

## Limitations

Please read these before relying on it:

- **The TV can run for ~10 seconds** after being switched on before it is turned off again.
- **If the TV is disconnected from the network** (Ethernet unplugged, Wi-Fi switched off), the service
  cannot reach it and cannot switch it off. In deep standby an offline TV looks exactly like a TV that
  is switched off, so this cannot be detected. Consider restricting access to the TV's network settings.
- **If the pairing is reset on the TV** (e.g. by clearing the data of "Android TV Remote Service"),
  the bot notifies you and you need to pair again.
- The service must run on a machine that is always on and can reach the TV's IP address.
- It cannot switch the TV *on* remotely: "Allow" means "stop switching it off".

## Requirements

- An always-on Linux machine (Debian, Ubuntu, Raspberry Pi OS, …) with **Python 3.11+** and systemd.
- Network access from that machine to the TV on **TCP ports 6466 and 6467** (same network, or routed
  and allowed by your firewall if the TV is in a separate IoT/guest network).
- A **fixed IP address for the TV** (a DHCP reservation in your router).
- A Google TV / Android TV with **Android TV Remote Service** (pre-installed on most such TVs; it is what
  the Google TV phone app uses).
- A Telegram bot token from [@BotFather](https://t.me/BotFather).

## Tested on

| TV | OS | Android TV Remote Service |
|---|---|---|
| TCL 65Q7D Pro | Google TV | 7.00.x |

Other Google TV / Android TV devices should work the same way but have not been tested yet.
Reports are welcome.

## Installation

### With an AI assistant (recommended)

The easiest way is to let an AI assistant (Claude, ChatGPT, Gemini, …) walk you through the setup.
[`docs/AI_INSTALL.md`](docs/AI_INSTALL.md) is a step-by-step guide written for AI assistants: it checks
each step with you, explains errors, and never asks you to paste your bot token into the chat.

Start a conversation like this:

> Please guide me step by step through installing tv-parental-control on my Linux server.
> Follow this guide: https://github.com/ostapkostyk/tv-parental-control/blob/main/docs/AI_INSTALL.md

### Manual installation

On the server (Debian/Ubuntu shown):

```sh
sudo apt update && sudo apt install -y git python3 python3-venv netcat-openbsd

# 1. Check that the TV is reachable (switch the TV ON first)
nc -vz 192.168.1.50 6466        # replace with your TV's IP, must print "succeeded"

# 2. Install
sudo useradd --system --home /nonexistent --shell /usr/sbin/nologin tvpc
sudo git clone https://github.com/ostapkostyk/tv-parental-control.git /opt/tv-parental-control
cd /opt/tv-parental-control
sudo python3 -m venv .venv
sudo .venv/bin/pip install .

# 3. Configure
sudo cp .env.example .env
sudo nano .env                   # set TELEGRAM_BOT_TOKEN, TELEGRAM_ALLOWED_USERS, TV_HOST
sudo chown root:tvpc .env && sudo chmod 640 .env

# 4. Run as a service
sudo cp deploy/tv-parental-control.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now tv-parental-control
journalctl -u tv-parental-control -f
```

Then, in Telegram:

1. Open your bot and press **Start**. The control panel appears and is pinned.
2. Switch the TV on, open **⚙️ Settings → 🔗 Connect to TV**, and type the code shown on the TV.
3. **⚙️ Settings → ⏰ Schedule → ➕ Set schedule (1)**, send e.g. `15:00-20:00` or `15-20`.
4. Press **📅 By schedule** in the main panel.

### Configuration

All settings live in `.env` (see [`.env.example`](.env.example)):

| Variable | Required | Default | Description |
|---|---|---|---|
| `TELEGRAM_BOT_TOKEN` | yes | — | Bot token from @BotFather |
| `TELEGRAM_ALLOWED_USERS` | yes | — | Comma-separated Telegram user IDs allowed to use the bot |
| `TV_HOST` | yes | — | IP address of the TV |
| `LANGUAGE` | no | `en` | Bot language: `en`, `uk`, `de`, `es`, `fr`, `pt-BR`, `it`, `pl`, `nl`, `ro`, `el` |
| `TIMEZONE` | no | `Europe/Berlin` | Time zone of the schedule |
| `ALLOW_DURATIONS` | no | `30m,1h,2h` | "Allow for …" buttons, up to 6 (`30m`, `1h`, `1h30m`) |
| `DATA_DIR` | no | `./data` (`/var/lib/tv-parental-control` with systemd) | State and pairing certificate |
| `CONNECT_TIMEOUT` | no | `3` | Seconds per connection attempt |
| `RETRY_INTERVAL` | no | `2` | Seconds between attempts |
| `LOG_LEVEL` | no | `INFO` | `DEBUG`, `INFO`, `WARNING` |

### Updating

```sh
cd /opt/tv-parental-control
sudo git pull
sudo .venv/bin/pip install .
sudo systemctl restart tv-parental-control
```

## Using the bot

The pinned panel shows the current mode, the schedule, the next change and whether the TV is on.

| Button | What it does |
|---|---|
| 🔄 Refresh | Re-reads the state (the panel also updates by itself) |
| 🟢 Allow | *Allowed always*: the TV is allowed, the schedule is ignored |
| 🔴 Block | *Blocked always*: switches the TV off right away and keeps it off |
| 📅 By schedule | *By schedule*: the TV is allowed only inside the schedule's time windows. If no window is set yet, the bot first asks for window 1 (cancelling changes nothing) |
| ⏱ 30 min / 1 h / … | *Allowed temporarily* from now. Pressing it again restarts the countdown |
| ⚙️ Settings | ⏰ Schedule (set, change or remove windows 1–3), 🔗 Connect to TV |

If the panel gets lost (e.g. after clearing the chat history), press **Start** again or use
**☰ Menu → /menu**.

### Modes

The four buttons on the left work from any mode. Dashed arrows are changes that happen by time.

```mermaid
flowchart LR
    subgraph buttons["Buttons — work in any mode"]
        direction TB
        bA(["🟢 Allow"])
        bS(["📅 By schedule"])
        bT(["⏱ Allow for N"])
        bB(["🔴 Block"])
    end
    A["🟢 Allowed always<br/>initial mode"]
    subgraph S["📅 By schedule — up to 3 windows, merged"]
        direction LR
        SA["🟢 Allowed<br/>inside a window"]
        SB["🔴 Blocked<br/>outside the windows"]
        SA -. "window ends" .-> SB
        SB -. "window starts" .-> SA
    end
    T["🟢 Allowed until T<br/>remembers whether it was started from By schedule"]
    B["🔴 Blocked always<br/>the TV is switched off"]
    bA --> A
    bS -- "no windows yet: enter window 1 first" --> S
    bT -- "pressed again: countdown restarts" --> T
    bB --> B
    T -. "T passed, started from By schedule and windows exist" .-> S
    T -. "T passed, all other cases" .-> B
    S -- "all windows removed" --> A
```

- Removing the last window while in *By schedule* switches to *Allowed always*.
- A temporary allowance started from *Allowed always* or *Blocked always* ends in *Blocked always*:
  when you give the TV for a limited time, it is blocked when the time is up.

## Troubleshooting

- **Panel says "off or unreachable" while the TV is on** — check `nc -vz <TV_IP> 6466` from the server,
  firewall rules between networks, and that `TV_HOST` is correct.
- **"Could not reach the TV" when connecting** — the TV must be switched on during pairing.
- **"Connection was reset on the TV"** — pair again via *Settings → Connect to TV*.
- Logs: `journalctl -u tv-parental-control -f`; set `LOG_LEVEL=DEBUG` for details.

## Security and privacy

- The bot answers only the Telegram user IDs listed in `TELEGRAM_ALLOWED_USERS`.
- The bot token is stored only in `.env` on your server (readable by root and the service user).
- The TV pairing certificate is stored in `DATA_DIR` with `0600` permissions.
- Nothing is sent anywhere except to Telegram (your own bot) and to the TV in your network.

## Development

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest
ruff check . && ruff format --check .
```

Translations live in `src/tv_parental_control/locales/*.json` — corrections and new languages are welcome.
The Spanish, French, Portuguese, Italian, Polish, Dutch, Romanian and Greek texts have not been reviewed
by native speakers yet.

## License

[GPL-3.0-or-later](LICENSE). Uses [androidtvremote2](https://github.com/tronikos/androidtvremote2)
(Apache-2.0) and [aiogram](https://github.com/aiogram/aiogram) (MIT).

This project is not affiliated with Google, TCL or Telegram.
