# RomM Wrapped — Example Data

This folder contains fictional sample reports and local SVG artwork so the main [index.html](../index.html) dashboard can be showcased on GitHub Pages (or locally) without a RomM server, API token, external image hosts, or a duplicated HTML file.

## Preview Locally

Serve the **repository root** over HTTP (rather than opening `index.html` via `file://`):

```bash
python3 -m http.server 8080
```

Then open:

```
http://localhost:8080/?data=example/reports
```

Without the `?data=` query parameter, `index.html` continues to default to `data/manifest.json` as usual.

## Host on GitHub Pages

1. Push this repository (including the `example/` folder) to GitHub.
2. Open **Settings → Pages** in your GitHub repository.
3. Under **Build and deployment**, set **Source** to **Deploy from a branch**, select `master` (or your default branch) and `/ (root)`, then click **Save**.
4. Once deployed, open the demo webpage at:

   ```
   https://<your-username>.github.io/<repo-name>/?data=example/reports
   ```

   For this repository (`zaren171/Romm_wrapped`):

   ```
   https://zaren171.github.io/Romm_wrapped/?data=example/reports
   ```

## Custom Data Directories

The `?data=` parameter on `index.html` accepts any safe relative directory path (e.g., `?data=example/reports` or `?data=archive/2025`), making it easy to preview alternate report directories while keeping `data/` as the default.

## What's Inside

- `reports/` — Fictional `2026-wrapped.json`, 12 monthly reports (`2026-01.json`–`2026-12.json`), and `manifest.json`. (Named `reports/` instead of `data/` so it isn't excluded by the root `.gitignore`.)
- `assets/covers/` — Retro-styled local SVG box art for the 12 played titles and 4 suggested titles.
- `assets/badges/` — Local SVG achievement badge icons for the RetroAchievements showcase.
