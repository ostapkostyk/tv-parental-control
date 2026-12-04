# tv-parental-control — installation guide for AI assistants

This document is written for an **AI assistant** that helps a person install
[tv-parental-control](../README.md): a Telegram bot running on a home Linux server that switches a
Google TV / Android TV off outside allowed hours over the local network.

If you are a human, you can follow it too — but it is easier to give it to an AI assistant and
let it guide you.

---

## Instructions for the AI assistant — read before starting

1. **Talk in the user's language.** This guide is in English; the conversation does not have to be.
2. **One step at a time.** Give the commands of one step, explain in one or two sentences what they do,
   then wait for the user to run them and paste the output. Do not move on until the step's
   **Check** passes.
3. **Never ask for secrets.** Do not ask the user to paste the Telegram bot token or the contents of
   `.env` into the chat. The user types the token into the file on the server themselves. To verify the
   file, use only the commands from this guide that hide the token. If the user pastes a token anyway,
   tell them to revoke it in @BotFather (`/revoke`) and create a new one.
4. **Assume a non-expert.** Explain where to type commands (SSH session or the server's terminal),
   how to paste, and how to save a file in `nano` (Ctrl+O, Enter, Ctrl+X).
5. **Adapt to the system.** Commands below are for Debian/Ubuntu/Raspberry Pi OS with systemd. For other
   distributions translate the package commands; the rest stays the same.
6. **When a check fails,** use the *Troubleshooting* notes of that step. Ask for the exact output
   instead of guessing.
7. If you can run commands yourself (agent with terminal access), still stop and ask before
   steps marked ⚠️, and let the user edit `.env` themselves.
8. Placeholders in this guide: `<TV_IP>` — the TV's IP address; replace them with the user's values.

### What you need from the user (collect along the way)

- Access to an always-on Linux machine in the home network, with `sudo` rights.
- The TV and its remote, physically nearby, for pairing.
- A Telegram account (on a phone or desktop).
- Ideally, access to the router's settings (to give the TV a fixed IP address).

### Step overview

| # | Step |
|---|---|
| 1 | Check the server |
| 2 | Find the TV's IP address and make it fixed |
| 3 | Check network access to the TV |
| 4 | Create the Telegram bot |
| 5 | Get the Telegram user IDs of the parents |
| 6 | Install the software |
| 7 | Configure `.env` |
| 8 | Start the service |
| 9 | Open the bot in Telegram |
| 10 | Connect the bot to the TV (pairing) |
| 11 | Test blocking and set the real schedule |
| 12 | Wrap-up |

---

## Step 1 — Check the server

**Goal:** the machine runs Linux with systemd and Python 3.11 or newer.

```sh
cat /etc/os-release | head -3
python3 --version
systemctl --version | head -1
```

**Check:** Python is `3.11` or newer and `systemctl` prints a version.

**Troubleshooting:**
- Python older than 3.11 (e.g. Debian 11): upgrade the OS, or install a newer Python
  (`deadsnakes` PPA on Ubuntu, or `pyenv`), and use that interpreter in step 6.
- No systemd (some containers): the bot can run in the foreground or under another supervisor;
  adapt step 8.

Then install the tools:

```sh
sudo apt update
sudo apt install -y git python3 python3-venv netcat-openbsd
```

**Check:** the command finishes without errors.

---

## Step 2 — Find the TV's IP address and make it fixed

**Goal:** know the TV's IP address and make sure it never changes.

Ask the user to find the IP address on the TV — usually *Settings → Network & Internet →
(Wi-Fi network or Ethernet) → IP address* — or in the router's list of connected devices.

Then ask them to create a **DHCP reservation** (also called "static lease" or "fixed IP") for the TV in
the router, so the address stays the same after restarts. Router menus differ; help them find it for
their router model if needed. If they cannot change router settings, continue, but warn that the bot
stops working if the TV's address changes.

**Check:** the user tells you the IP address, e.g. `192.168.1.50`.

---

## Step 3 — Check network access to the TV

**Goal:** the server can reach the TV on TCP ports 6466 (control) and 6467 (pairing).

Ask the user to **switch the TV on** first, then run on the server:

```sh
ping -c 3 <TV_IP>
nc -vz -w 3 <TV_IP> 6466
nc -vz -w 3 <TV_IP> 6467
```

**Check:** both `nc` commands print `succeeded` (or `open`).

**Troubleshooting:**
- **It works only while the TV is on** — this is normal. In energy-saving standby many TVs leave the
  network completely. The bot is designed for this.
- **Timeout while the TV is on, ping fails too** — wrong IP, or the server and the TV are in different
  networks. Find out whether the TV is in a guest/IoT network. Guest networks often isolate devices:
  the firewall/router needs a rule that **allows TCP 6466 and 6467 from the server to the TV**. Replies
  are handled automatically by stateful firewalls, so no rule in the other direction is needed.
- **Ping works but the ports are closed** — the TV may not have *Android TV Remote Service*. Check that
  the TV runs Google TV / Android TV, and that the Google TV app on a phone can control it as a remote.

---

## Step 4 — Create the Telegram bot

**Goal:** a new bot and its token.

Tell the user:

1. In Telegram, open [@BotFather](https://t.me/BotFather) and send `/newbot`.
2. Send a display name, e.g. `TV Control`.
3. Send a username ending with `bot`, e.g. `smith_family_tv_bot` (must be unique).
4. BotFather replies with a **token** like `123456789:AA...`. **Keep it secret and do not paste it
   here.** Keep the BotFather chat open; the token will be needed in step 7.

**Check:** the user confirms they have the token and the bot's username.

---

## Step 5 — Get the Telegram user IDs of the parents

**Goal:** the numeric Telegram user ID of every person who may control the TV.

Each person opens [@getmyidx_bot](https://t.me/getmyidx_bot) in Telegram and presses **Start**; it replies
with their ID — a number like `123456789`.

**Check:** you have one or more numeric IDs. These IDs are not secret; the user may share them.

---

## Step 6 — Install the software

**Goal:** the code in `/opt/tv-parental-control`, a Python virtual environment, and a dedicated
system user `tvpc` that runs the service without extra privileges.

```sh
sudo useradd --system --home /nonexistent --shell /usr/sbin/nologin tvpc
sudo git clone https://github.com/ostapkostyk/tv-parental-control.git /opt/tv-parental-control
cd /opt/tv-parental-control
sudo python3 -m venv .venv
sudo .venv/bin/pip install .
```

**Check:**

```sh
/opt/tv-parental-control/.venv/bin/python -c "import tv_parental_control as m; print(m.__version__)"
```

prints a version number such as `1.1.0`.

**Troubleshooting:**
- `useradd: user 'tvpc' already exists` — fine, continue.
- `destination path ... already exists` — a previous attempt; run `cd /opt/tv-parental-control && sudo git pull`.
- pip errors about building packages — install `build-essential python3-dev` and retry.

---

## Step 7 — Configure `.env`

**Goal:** the configuration file with the token, the allowed users and the TV address.

```sh
cd /opt/tv-parental-control
sudo cp .env.example .env
sudo nano .env
```

Explain the file to the user: every setting is a commented example line starting with `# `. To use a
setting, delete the `# ` at the start of the line and replace the example value. Ask them to set:

| Line | Value |
|---|---|
| `TELEGRAM_BOT_TOKEN=` | the token from step 4 (the user types/pastes it into the file, not into the chat) |
| `TELEGRAM_ALLOWED_USERS=` | the IDs from step 5, comma-separated, no spaces needed |
| `TV_HOST=` | the TV's IP from step 2 |
| `LANGUAGE=` | the bot's language: `en`, `uk` (Ukrainian), `de` (German), `es` (Spanish), `fr` (French), `pt-BR` (Portuguese, Brazil), `it` (Italian), `pl` (Polish), `nl` (Dutch), `ro` (Romanian), `el` (Greek) |
| `TIMEZONE=` | the user's time zone, e.g. `Europe/Berlin`, `Europe/Kyiv`, `America/New_York` |
| `ALLOW_DURATIONS=` | optional, buttons for extra time, e.g. `30m,1h,2h` |

Save with Ctrl+O, Enter, exit with Ctrl+X. Then protect the file:

```sh
sudo chown root:tvpc /opt/tv-parental-control/.env
sudo chmod 640 /opt/tv-parental-control/.env
```

**Check** (shows the settings but not the token):

```sh
sudo grep -E '^(TELEGRAM_ALLOWED_USERS|TV_HOST|LANGUAGE|TIMEZONE|ALLOW_DURATIONS)=' /opt/tv-parental-control/.env
sudo grep -cE '^TELEGRAM_BOT_TOKEN=[0-9]+:[A-Za-z0-9_-]{30,}$' /opt/tv-parental-control/.env
```

The first command shows the values; the second must print `1`.

**Troubleshooting:**
- Second command prints `0`: the token line is still commented, has spaces/quotes around the value, or
  the token was copied incompletely.

---

## Step 8 — Start the service ⚠️

**Goal:** the bot runs in the background and starts automatically after reboots.

Ask the user to confirm before running this step.

```sh
sudo cp /opt/tv-parental-control/deploy/tv-parental-control.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now tv-parental-control
sleep 5
systemctl is-active tv-parental-control
sudo journalctl -u tv-parental-control -n 30 --no-pager
```

**Check:** `active`, and the log has no `Configuration error` and no `Traceback`.

**Troubleshooting:**
- `Configuration error: ...` — the message names the wrong setting; fix it in `.env`, then
  `sudo systemctl restart tv-parental-control`.
- `Unauthorized` / `TelegramUnauthorizedError` — the token is wrong or was revoked; create a new one
  in @BotFather (`/token`) and update `.env`.
- Network errors to `api.telegram.org` — the server needs outgoing HTTPS access to the internet.

---

## Step 9 — Open the bot in Telegram

**Goal:** the control panel appears.

The user opens the bot (search for its username from step 4) and presses **Start**.

**Check:** a message "📺 TV" with buttons appears and gets pinned at the top of the chat.
The line "TV:" says *not connected* — that is expected before pairing.

**Troubleshooting:**
- No answer at all — the user's ID is not in `TELEGRAM_ALLOWED_USERS` (the bot silently ignores
  strangers), or the service is not running (step 8 log).

---

## Step 10 — Connect the bot to the TV (pairing)

**Goal:** the bot is allowed to control the TV.

1. Switch the TV on.
2. In the panel: **⚙️ Settings → 🔗 Connect to TV → ✅ Yes**.
3. The TV shows a 6-character code (digits and letters A–F). Type it into the bot chat.

**Check:** the intermediate messages disappear; **⚙️ Settings** shows "TV: 🔗 connected (…model…)",
and the main panel shows "TV: 🟢 on".

**Troubleshooting:**
- "Could not reach the TV" — the TV is off or unreachable; repeat step 3's check with the TV on.
- "Wrong code" — check letters and digits (only 0–9 and A–F); a new attempt is allowed.
- The code on the TV disappeared — the bot asks for the new code automatically, or start again.

---

## Step 11 — Test blocking and set the real schedule

**Goal:** prove that the TV is switched off when it is not allowed, and set the schedule.

Explain the four modes first: **🟢 Allow** (allowed always — the mode after installation),
**🔴 Block** (blocked always), **📅 By schedule** (allowed only inside up to three daily time windows) and
**⏱ 30 min / 1 h / …** (allowed for a while; afterwards back to the schedule if it was started from
*By schedule*, otherwise blocked). The README section "Modes" has a diagram.

1. Keep the TV on and press **🔴 Block**. **Expected:** the TV switches off within a few seconds.
2. Switch the TV on with its remote. **Expected:** it switches off again within about 10 seconds.
3. Press **⏱ 30 min** (or another duration) and switch the TV on. **Expected:** it stays on.
   The panel says "… then blocked".
4. Set the real schedule: **⚙️ Settings → ⏰ Schedule → ➕ Set schedule (1)**, send e.g. `15:00-20:00`
   or `15-20`, press **✅ Save**. Up to three windows can be set; overlapping ones are merged.
5. Press **📅 By schedule** in the main panel. **Expected:** the panel shows "By schedule: allowed until …"
   or "By schedule: blocked until …", and the TV is switched off if the current time is outside the windows.
6. If the user wants no restrictions for now, press **🟢 Allow**.

**Troubleshooting:**
- The TV does not switch off and the panel says "off or unreachable" while it is on — the server lost
  network access to the TV; repeat step 3.
- The TV switches off much later than 10 seconds — check the logs with `LOG_LEVEL=DEBUG` in `.env`
  (restart the service) and look for connection attempts.

---

## Step 12 — Wrap-up

Tell the user:

- Other parents from `TELEGRAM_ALLOWED_USERS` open the bot and press **Start** to get their own panel.
- The panel updates by itself; if it gets lost, **Start** or **☰ Menu → /menu** brings it back.
- Known limitations: the TV can run ~10 seconds before it is switched off, and a TV disconnected
  from the network cannot be controlled (see the README).
- Logs: `sudo journalctl -u tv-parental-control -f`.
- Update later:

  ```sh
  cd /opt/tv-parental-control && sudo git pull && sudo .venv/bin/pip install . && sudo systemctl restart tv-parental-control
  ```

- Uninstall:

  ```sh
  sudo systemctl disable --now tv-parental-control
  sudo rm /etc/systemd/system/tv-parental-control.service
  sudo rm -rf /opt/tv-parental-control /var/lib/tv-parental-control
  sudo userdel tvpc
  ```
