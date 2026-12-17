# RomM Replay

A self-hosted static web dashboard and Python generator for monthly play recaps and Year-End Wrapped summaries built from a RomM library, with optional RetroAchievements unlock tracking and badge links.

## Features

* **Monthly & Year-End Wrapped Reports:** Generates `data/YYYY-MM.json`, `data/YYYY-wrapped.json`, and `data/manifest.json` from `romm_wrapped.py`.

* **Stacked Monthly Playtime Chart:** Displays monthly totals with colored segments for the top 10 games and hover/tap tooltips showing game shares and cover art (without navigating away when tapping bars on mobile).

* **Top 5 Game Spotlights:** Highlights the top 5 games of the year with total/session/streak stats, a 12-month mini bar chart, and earned RetroAchievements badges.

* **Device & Platform Breakdown:** Filter the Most Played Games list by device (`All Devices` or individual devices) and inspect session/platform totals.

* **RetroAchievements Integration (Optional):** When `RA_USER` and `RA_API_KEY` are configured, queries RetroAchievements progress (`API_GetGameInfoAndUserProgress.php`) to attach monthly/annual earned counts, points, 100% completion tags, badge thumbnails, and direct links to `retroachievements.org/achievement/<id>`.

## Environment Variables

Set these environment variables before running `romm_wrapped.py` (for example in your shell, cron job, or `.env`/systemd environment):

| Variable | Required | Default | Description | 
| ----- | ----- | ----- | ----- | 
| `ROMM_URL` | Yes | `""` | Base URL of your RomM instance | 
| `ROMM_TOKEN` | Yes (if auth required) | `""` | Bearer token or API credential for RomM | 
| `ROMM_DATA_DIR` | No | `./data` | Output directory for generated JSON reports and `manifest.json` | 
| `MOBILE_IPS` | No | `""` | Comma-separated IPs mapped to mobile device classification | 
| `DESKTOP_IPS` | No | `""` | Comma-separated IPs mapped to desktop device classification | 
| `RA_USER` | No | `""` | RetroAchievements username (enables RA lookups when paired with `RA_API_KEY`) | 
| `RA_API_KEY` | No | `""` | RetroAchievements Web API key (enables RA lookups when paired with `RA_USER`) | 
| `RA_API_BASE` | No | `https://retroachievements.org/API` | RetroAchievements API base URL | 

### Example Setup with RetroAchievements

```bash
export ROMM_URL="https://your-romm.example.com"
export ROMM_TOKEN="your-romm-token"
export ROMM_DATA_DIR="./data"
export RA_USER="your-ra-username"
export RA_API_KEY="your-ra-web-api-key"
```

## Usage

Run `romm_wrapped.py` from the project directory:

```bash
# Generate report for the current month (or a specific YYYY-MM)
python3 romm_wrapped.py --mode monthly
python3 romm_wrapped.py --mode monthly --month 2026-12

# Backfill all months for a target year
python3 romm_wrapped.py --mode backfill --year 2026

# Compile Year-End Wrapped from saved monthly JSONs (includes December by default)
python3 romm_wrapped.py --mode wrapped --year 2026
```

## Serving the Frontend

Because the dashboard fetches `data/manifest.json` and individual report JSONs over HTTP, serve the folder with a local or self-hosted web server rather than opening `index.html` via `file://`:

```bash
python3 -m http.server 8080
```

*Coded with Gemini.*
