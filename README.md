# RomM Wrapped

A self-hosted static web dashboard and Python generator for monthly play recaps and Year-End Wrapped summaries built from a RomM library, with optional RetroAchievements unlock tracking and badge links.

## Features

* **Monthly & Year-End Wrapped Reports:** Generates `data/YYYY-MM.json`, `data/YYYY-wrapped.json`, and `data/manifest.json` from `romm_wrapped.py`.
* **Stacked Monthly Playtime Chart:** Displays monthly totals with colored segments for the top 10 games and hover/tap tooltips showing game shares and cover art (without navigating away when tapping bars on mobile).
* **Top 5 Game Spotlights:** Highlights the top 5 games of the year with total/session/streak stats, a 12-month mini bar chart, and earned RetroAchievements badges.
* **Device & Platform Breakdown:** Filter the Most Played Games list by device (`All Devices` or individual devices) and inspect session/platform totals.
* **RetroAchievements Integration (Optional):** When `RA_USER` and `RA_API_KEY` are configured, queries RetroAchievements progress (`API_GetGameInfoAndUserProgress.php`) to attach monthly/annual earned counts, points, 100% completion tags, badge thumbnails, and direct links to `retroachievements.org/achievement/<id>`.

## Quick Start (Interactive Installer)

The easiest way to set up RomM Wrapped is with the included `install.sh` script. It automatically detects an existing virtual environment (or offers to create a `.venv`), resolves the exact `python3` interpreter for installing `requests`, walks you through creating a `.env` file (with `chmod 600`), installs idempotent `crontab` entries pointing to that interpreter, and optionally runs a backfill for the current year.

```bash
chmod +x install.sh
./install.sh
```

If you prefer to configure everything manually, follow the sections below.

## Environment Variables

Set these environment variables before running `romm_wrapped.py` (using a `.env` file is recommended, see below):

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `ROMM_URL` | **Yes** | `""` | Base URL of your RomM instance (e.g. `https://your-romm.example.com`) |
| `ROMM_TOKEN` | Yes (for `monthly` / `backfill`) | `""` | Bearer token or API credential for RomM |
| `ROMM_DATA_DIR` | No | `./data` | Output directory for generated JSON reports and `manifest.json` |
| `MOBILE_IPS` | No | `""` | Comma-separated IPs mapped to mobile device classification |
| `DESKTOP_IPS` | No | `""` | Comma-separated IPs mapped to desktop device classification |
| `RA_USER` | No | `""` | RetroAchievements username (enables RA lookups when paired with `RA_API_KEY`) |
| `RA_API_KEY` | No | `""` | RetroAchievements Web API key (enables RA lookups when paired with `RA_USER`) |
| `RA_API_BASE` | No | `https://retroachievements.org/API` | RetroAchievements API base URL |

### Manual `.env` Setup

Create a `.env` file in your project directory (make sure it is listed in `.gitignore` so you don't commit your credentials):

```bash
ROMM_URL="https://your-romm.example.com"
ROMM_TOKEN="your-romm-token"
ROMM_DATA_DIR="./data"

# Optional: classify web browser sessions by client IP
# MOBILE_IPS="192.168.1.50,192.168.1.51"
# DESKTOP_IPS="192.168.1.10"

# Optional: RetroAchievements integration
RA_USER="your-ra-username"
RA_API_KEY="your-ra-web-api-key"
```

Lock down permissions so only your user can read it:

```bash
chmod 600 .env
```

To load it in your current shell before running the script manually:

```bash
set -a && source .env && set +a
```

## Usage

Run `romm_wrapped.py` from the project directory (if you used `.venv`, activate it first or call `.venv/bin/python3`):

```bash
# Generate report for the previous calendar month (default)
python3 romm_wrapped.py --mode monthly

# Generate report for a specific month
python3 romm_wrapped.py --mode monthly --month 2026-12

# Backfill all months for a target year
python3 romm_wrapped.py --mode backfill --year 2026

# Compile Year-End Wrapped from saved monthly JSONs
python3 romm_wrapped.py --mode wrapped --year 2026
```

## Automating with Cron

Because `romm_wrapped.py` is a short-lived batch script designed to run the **day after** a month or year ends, `cron` is the simplest way to keep reports updated automatically. (`./install.sh` can set these up for you automatically.)

To add them manually, open your crontab with `crontab -e` and add the following entries (replace `/path/to/` with your actual directory, and use `/path/to/.venv/bin/python3` if running inside a virtual environment):

```bash
# Monthly report: runs at 3:00 AM on the 1st of every month for the previous month
0 3 1 * * /bin/bash -c 'set -a && source /path/to/.env && set +a && python3 /path/to/romm_wrapped.py --mode monthly >> /path/to/romm_wrapped.log 2>&1'

# Year-End Wrapped: runs at 3:15 AM on January 1st for the previous year
15 3 1 1 * /bin/bash -c 'set -a && source /path/to/.env && set +a && python3 /path/to/romm_wrapped.py --mode wrapped --year $(date -d "yesterday" +\%Y) >> /path/to/romm_wrapped.log 2>&1'
```

*(Note the backslash in `\%Y`—`crontab` requires escaping `%` characters.)*

## Serving the Frontend

Because the dashboard fetches `data/manifest.json` and individual report JSONs over HTTP, serve the folder with a local or self-hosted web server rather than opening `index.html` via `file://`:

```bash
python3 -m http.server 8080
```

---

*Coded with Gemini.*
