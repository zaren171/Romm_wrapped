# RomM Replay

A lightweight Python data collector and zero-build static web viewer that turns your self-hosted [RomM](https://github.com/rommapp/romm) play session history into monthly recaps and a Steam Replay-style **Year in Review ("Wrapped")** page.

## Features

- **Monthly JSON Archives (`data/YYYY-MM.json`):** Fetches play sessions (`start_time`, `end_time`, `duration_ms`), registered devices, and game cover art via the RomM REST API and saves clean monthly snapshots.
- **Device & Browser Breakdown:** Maps paired handhelds and consoles (such as muOS handhelds or Steam Deck) by their RomM `device_id`, and classifies browser sessions (`device_id: null`) via optional `MOBILE_IPS` / `DESKTOP_IPS` mappings or `"Web Browser"`.
- **Year-End Wrapped (`data/YYYY-wrapped.json`):** Compiles your saved monthly JSON files into an annual summary with monthly playtime trend bars, top games, platform totals, and marathon session highlights.
- **Single Static Viewer (`index.html`):** Reads `data/manifest.json` dynamically—no HTML regeneration required when new months are added. Includes a top period switcher (`←` / dropdown / `→`), clickable monthly trend bars, and interactive per-device game filtering.

## Repository Structure

```text
romm-replay/
├── romm_wrapped.py      # API collector, Wrapped aggregator, and manifest updater
├── index.html           # Standalone static frontend (dark-mode Steam Replay UI)
├── requirements.txt     # Python dependencies (requests)
├── .gitignore           # Ignores generated data/*.json and local env files
└── data/                # Generated JSON archives + manifest.json
```

## Setup

### 1. Create a RomM API Token
In your RomM web UI, go to **Settings → API Tokens** and create a token with:
- `roms.user.read`
- `devices.read`
- `roms.read`

### 2. Install Dependencies
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 3. Configure Environment Variables
```bash
export ROMM_URL=""
export ROMM_TOKEN="rmm_your_client_api_token_here"
export ROMM_DATA_DIR="./data"
# Optional browser IP groupings if client IP is present on browser sessions:
# export MOBILE_IPS="192.168.1.50"
# export DESKTOP_IPS="192.168.1.10"
```

## Usage

```bash
# Generate report for the previous calendar month (ideal for monthly cron)
python3 romm_wrapped.py --mode monthly

# Generate or refresh a specific month (e.g. current month in December)
python3 romm_wrapped.py --mode monthly --month 2026-12

# Backfill all months of a year up to the current month
python3 romm_wrapped.py --mode backfill --year 2026

# Build the Year-End Wrapped summary from saved monthly JSONs
python3 romm_wrapped.py --mode wrapped --year 2026
```

Every run automatically updates `data/manifest.json`, which populates the dropdown menu at the top of `index.html`.

## Hosting & Automation

### Serving the Static Page
Serve the repository root with Nginx, Caddy, or a lightweight container alongside RomM (note: `index.html` fetches `data/manifest.json` via `fetch()`, so it must be served over HTTP rather than opened as a `file://` URL).

### Cron Schedule Example
```cron
# 1st of every month at 2:00 AM — archive the previous month
0 2 1 * * ROMM_URL="" ROMM_TOKEN="rmm_xxx" /opt/romm-replay/.venv/bin/python /opt/romm-replay/romm_wrapped.py --mode monthly

# December 15 at 2:00 AM — generate the Year-End Wrapped summary
0 2 15 12 * ROMM_URL="" ROMM_TOKEN="rmm_xxx" /opt/romm-replay/.venv/bin/python /opt/romm-replay/romm_wrapped.py --mode wrapped
```
