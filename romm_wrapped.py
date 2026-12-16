#!/usr/bin/env python3
"""
RomM Replay — Monthly & Year-End "Wrapped" Data Collector

Pulls play sessions, registered devices, and game metadata from a RomM instance,
writes monthly JSON archives, compiles a Year-End Wrapped JSON from the saved
monthly archives, and updates data/manifest.json for the static SPA.

Usage:
  python3 romm_wrapped.py --mode monthly
  python3 romm_wrapped.py --mode monthly --month 2026-12
  python3 romm_wrapped.py --mode wrapped
  python3 romm_wrapped.py --mode wrapped --year 2026
  python3 romm_wrapped.py --mode backfill --year 2026
"""

import argparse
import calendar
import datetime as dt
import json
import os
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any
import requests

# --- CONFIGURATION (Override via Environment Variables) ---
ROMM_URL = os.getenv("ROMM_URL", "").rstrip("/")
ROMM_TOKEN = os.getenv("ROMM_TOKEN", "")
DATA_DIR = Path(os.getenv("ROMM_DATA_DIR", "./data"))
MOBILE_IPS = {ip.strip() for ip in os.getenv("MOBILE_IPS", "").split(",") if ip.strip()}
DESKTOP_IPS = {ip.strip() for ip in os.getenv("DESKTOP_IPS", "").split(",") if ip.strip()}

HEADERS = {
    "Authorization": f"Bearer {ROMM_TOKEN}",
    "Accept": "application/json",
}


def require_token() -> None:
    if not ROMM_TOKEN:
        print("Error: ROMM_TOKEN environment variable is not set.", file=sys.stderr)
        sys.exit(1)


def parse_iso(ts: str | None) -> dt.datetime | None:
    if not ts:
        return None
    try:
        parsed = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except ValueError:
        return None


def extract_duration_seconds(session: dict[str, Any]) -> int:
    if session.get("duration_ms") is not None:
        return int(round(float(session["duration_ms"]) / 1000.0))
    if session.get("duration_seconds") is not None:
        return int(round(float(session["duration_seconds"])))
    if session.get("duration") is not None:
        return int(round(float(session["duration"])))

    start_dt = parse_iso(session.get("start_time") or session.get("start") or session.get("started_at"))
    end_dt = parse_iso(session.get("end_time") or session.get("end") or session.get("ended_at"))
    if start_dt and end_dt and end_dt > start_dt:
        return int((end_dt - start_dt).total_seconds())
    return 0


def format_duration(seconds: int) -> str:
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    if hours > 0:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def get_month_bounds(year: int, month: int) -> tuple[dt.datetime, dt.datetime, str, str]:
    start_dt = dt.datetime(year, month, 1, 0, 0, 0, tzinfo=dt.timezone.utc)
    last_day = calendar.monthrange(year, month)[1]
    end_dt = dt.datetime(year, month, last_day, 23, 59, 59, tzinfo=dt.timezone.utc)
    label = start_dt.strftime("%B %Y")
    slug = start_dt.strftime("%Y-%m")
    return start_dt, end_dt, label, slug


def fetch_devices() -> dict[str, str]:
    resp = requests.get(f"{ROMM_URL}/api/devices", headers=HEADERS, timeout=20)
    resp.raise_for_status()
    payload = resp.json()
    items = payload.get("items", payload) if isinstance(payload, dict) else payload
    devices: dict[str, str] = {}
    for d in items:
        dev_id = str(d.get("id"))
        devices[dev_id] = d.get("name") or d.get("platform") or f"Device {dev_id[:6]}"
    return devices


def fetch_play_sessions(start_dt: dt.datetime, end_dt: dt.datetime) -> list[dict[str, Any]]:
    all_sessions: list[dict[str, Any]] = []
    offset = 0
    limit = 500

    while True:
        params = {
            "start_after": start_dt.isoformat(),
            "end_before": end_dt.isoformat(),
            "limit": limit,
            "offset": offset,
        }
        resp = requests.get(f"{ROMM_URL}/api/play-sessions", headers=HEADERS, params=params, timeout=30)
        resp.raise_for_status()
        payload = resp.json()

        if isinstance(payload, list):
            batch = payload
            total = None
        elif isinstance(payload, dict):
            batch = payload.get("items") or payload.get("data") or payload.get("results") or []
            total = payload.get("total")
        else:
            batch = []
            total = None

        if not batch:
            break

        all_sessions.extend(batch)
        if len(batch) < limit:
            break
        if total is not None and len(all_sessions) >= int(total):
            break
        offset += limit

    filtered: list[dict[str, Any]] = []
    for s in all_sessions:
        ts = parse_iso(
            s.get("start_time")
            or s.get("start")
            or s.get("started_at")
            or s.get("created_at")
        )
        if ts is None:
            filtered.append(s)
        elif start_dt <= ts <= end_dt:
            filtered.append(s)

    return filtered


def classify_browser_session(session: dict[str, Any]) -> str:
    ip = str(
        session.get("client_ip")
        or session.get("ip_address")
        or session.get("ip")
        or ""
    ).strip()
    if ip and ip in MOBILE_IPS:
        return "Mobile Web"
    if ip and ip in DESKTOP_IPS:
        return "Desktop Web"
    return "Web Browser"


def _parse_rom_item(rom: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    if not isinstance(rom, dict) or "id" not in rom:
        return None
    rid = int(rom["id"])
    cover = rom.get("url_cover") or rom.get("path_cover_small") or ""
    if cover.startswith("/"):
        cover = f"{ROMM_URL}{cover}"
    platform = (
        rom.get("platform_display_name")
        or rom.get("platform_custom_name")
        or rom.get("platform_name")
        or (rom.get("platform") or {}).get("name")
        or rom.get("platform_slug")
        or "Unknown"
    )
    name = (
        rom.get("name")
        or rom.get("title")
        or rom.get("fs_name_no_tags")
        or rom.get("fs_name_no_ext")
        or f"ROM #{rid}"
    )
    return rid, {"name": name, "platform": platform, "cover": cover}


def fetch_roms_metadata(rom_ids: list[int]) -> dict[int, dict[str, Any]]:
    if not rom_ids:
        return {}
    meta: dict[int, dict[str, Any]] = {}
    unique_ids = sorted({int(r) for r in rom_ids if r is not None and int(r) > 0})

    for i in range(0, len(unique_ids), 200):
        chunk = unique_ids[i : i + 200]
        for param_name in ("rom_ids", "ids"):
            missing = [rid for rid in chunk if rid not in meta]
            if not missing:
                break
            params: list[tuple[str, Any]] = [(param_name, rid) for rid in missing] + [
                ("limit", len(missing)),
                ("with_provider_metadata", "false"),
            ]
            try:
                resp = requests.get(f"{ROMM_URL}/api/roms", headers=HEADERS, params=params, timeout=30)
                if resp.status_code != 200:
                    continue
                payload = resp.json()
                items = (
                    payload.get("items")
                    or payload.get("data")
                    or payload.get("results")
                    or (payload if isinstance(payload, list) else [])
                )
                for item in items:
                    parsed = _parse_rom_item(item)
                    if parsed and parsed[0] in set(missing):
                        meta[parsed[0]] = parsed[1]
            except Exception:
                continue

    # Fallback to individual /api/roms/{id} lookups for any unresolved IDs
    for rid in unique_ids:
        if rid in meta:
            continue
        try:
            resp = requests.get(f"{ROMM_URL}/api/roms/{rid}", headers=HEADERS, timeout=15)
            if resp.status_code == 200:
                parsed = _parse_rom_item(resp.json())
                if parsed:
                    meta[parsed[0]] = parsed[1]
        except Exception:
            continue

    return meta


def generate_monthly_report(year: int, month: int, devices: dict[str, str]) -> dict[str, Any]:
    start_dt, end_dt, label, slug = get_month_bounds(year, month)
    sessions = fetch_play_sessions(start_dt, end_dt)

    rom_ids = list({int(s["rom_id"]) for s in sessions if s.get("rom_id") is not None})
    roms = fetch_roms_metadata(rom_ids)

    total_seconds = 0
    valid_sessions = 0
    by_device: dict[str, dict[str, Any]] = defaultdict(lambda: {"seconds": 0, "sessions": 0, "games": defaultdict(int)})
    by_game: dict[int, dict[str, Any]] = defaultdict(lambda: {"seconds": 0, "sessions": 0, "devices": defaultdict(int)})
    by_platform: dict[str, int] = defaultdict(int)
    by_weekday: dict[str, int] = defaultdict(int)
    by_day: dict[str, int] = defaultdict(int)
    longest_session: dict[str, Any] = {"seconds": 0, "game": None, "device": None, "date": None}

    for s in sessions:
        dur = extract_duration_seconds(s)
        if dur <= 0:
            continue
        valid_sessions += 1
        rom_id = int(s["rom_id"]) if s.get("rom_id") is not None else -1
        dev_id = s.get("device_id")

        start_raw = (
            s.get("start_time")
            or s.get("start")
            or s.get("started_at")
            or s.get("created_at")
        )
        parsed_dt = parse_iso(start_raw)

        if dev_id:
            dev_name = devices.get(str(dev_id), f"Device {str(dev_id)[:6]}")
        else:
            dev_name = classify_browser_session(s)

        rom_info = roms.get(rom_id, {"name": f"ROM #{rom_id}", "platform": "Unknown", "cover": ""})

        total_seconds += dur
        by_device[dev_name]["seconds"] += dur
        by_device[dev_name]["sessions"] += 1
        by_device[dev_name]["games"][rom_id] += dur

        by_game[rom_id]["seconds"] += dur
        by_game[rom_id]["sessions"] += 1
        by_game[rom_id]["devices"][dev_name] += dur

        by_platform[rom_info["platform"]] += dur

        if parsed_dt:
            by_weekday[calendar.day_name[parsed_dt.weekday()]] += dur
            by_day[parsed_dt.strftime("%Y-%m-%d")] += dur

        if dur > longest_session["seconds"]:
            longest_session = {
                "seconds": dur,
                "formatted_time": format_duration(dur),
                "game": rom_info["name"],
                "device": dev_name,
                "date": parsed_dt.strftime("%b %d, %Y") if parsed_dt else "Unknown",
            }

    device_list = []
    for dev, ddata in sorted(by_device.items(), key=lambda x: x[1]["seconds"], reverse=True):
        top_dev_rom = max(ddata["games"].items(), key=lambda x: x[1])[0] if ddata["games"] else None
        top_dev_game_name = roms.get(top_dev_rom, {}).get("name", "N/A") if top_dev_rom is not None else "N/A"
        device_list.append({
            "device": dev,
            "seconds": ddata["seconds"],
            "formatted_time": format_duration(ddata["seconds"]),
            "sessions": ddata["sessions"],
            "pct": round((ddata["seconds"] / total_seconds) * 100, 1) if total_seconds else 0,
            "top_game": top_dev_game_name,
        })

    game_list = []
    for rid, gdata in sorted(by_game.items(), key=lambda x: x[1]["seconds"], reverse=True):
        info = roms.get(rid, {"name": f"ROM #{rid}", "platform": "Unknown", "cover": ""})
        primary_dev = max(gdata["devices"].items(), key=lambda x: x[1])[0] if gdata["devices"] else "Unknown"
        game_list.append({
            "rom_id": rid,
            "name": info["name"],
            "platform": info["platform"],
            "cover": info["cover"],
            "seconds": gdata["seconds"],
            "formatted_time": format_duration(gdata["seconds"]),
            "sessions": gdata["sessions"],
            "primary_device": primary_dev,
            "devices": dict(gdata["devices"]),
            "pct": round((gdata["seconds"] / total_seconds) * 100, 1) if total_seconds else 0,
        })

    platform_list = [
        {
            "platform": plat,
            "seconds": sec,
            "formatted_time": format_duration(sec),
            "pct": round((sec / total_seconds) * 100, 1) if total_seconds else 0,
        }
        for plat, sec in sorted(by_platform.items(), key=lambda x: x[1], reverse=True)
    ]

    peak_day = max(by_weekday.items(), key=lambda x: x[1])[0] if by_weekday else "N/A"

    return {
        "type": "monthly",
        "slug": slug,
        "year": year,
        "month": month,
        "title": label,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "total_seconds": total_seconds,
        "total_formatted": format_duration(total_seconds),
        "total_sessions": valid_sessions,
        "unique_games": len(by_game),
        "active_days": len(by_day),
        "peak_weekday": peak_day,
        "longest_session": longest_session,
        "devices": device_list,
        "platforms": platform_list,
        "games": game_list,
        "daily_activity": dict(sorted(by_day.items())),
        "weekday_activity": dict(by_weekday),
    }


def build_wrapped_from_months(year: int, data_dir: Path) -> dict[str, Any]:
    """
    Aggregates all saved YYYY-MM.json files for the given year into a single
    Year-End Wrapped JSON summary.
    """
    monthly_files = sorted(data_dir.glob(f"{year}-[0-1][0-9].json"))
    if not monthly_files:
        raise FileNotFoundError(f"No monthly JSON archives found for {year} in {data_dir}")

    total_seconds = 0
    total_sessions = 0
    active_days = 0
    by_device: dict[str, dict[str, Any]] = defaultdict(lambda: {"seconds": 0, "sessions": 0, "games": defaultdict(int)})
    by_game: dict[int, dict[str, Any]] = defaultdict(
        lambda: {"name": "", "platform": "", "cover": "", "seconds": 0, "sessions": 0, "devices": defaultdict(int)}
    )
    by_platform: dict[str, int] = defaultdict(int)
    by_weekday: dict[str, int] = defaultdict(int)
    monthly_trend: list[dict[str, Any]] = []
    longest_session: dict[str, Any] = {"seconds": 0, "game": None, "device": None, "date": None}

    for mf in monthly_files:
        mdata = json.loads(mf.read_text(encoding="utf-8"))
        m_sec = int(mdata.get("total_seconds", 0))
        total_seconds += m_sec
        total_sessions += int(mdata.get("total_sessions", 0))
        active_days += int(mdata.get("active_days", 0))

        month_num = int(mdata.get("month", 1))
        monthly_trend.append({
            "slug": mdata.get("slug"),
            "month": calendar.month_abbr[month_num],
            "seconds": m_sec,
            "hours": round(m_sec / 3600, 1),
            "formatted_time": format_duration(m_sec),
        })

        for d in mdata.get("devices", []):
            dev = d["device"]
            by_device[dev]["seconds"] += d["seconds"]
            by_device[dev]["sessions"] += d.get("sessions", 0)

        for g in mdata.get("games", []):
            rid = int(g["rom_id"])
            entry = by_game[rid]
            entry["name"] = g["name"]
            entry["platform"] = g["platform"]
            entry["cover"] = g.get("cover", "")
            entry["seconds"] += g["seconds"]
            entry["sessions"] += g["sessions"]
            for dev_name, d_sec in g.get("devices", {}).items():
                entry["devices"][dev_name] += d_sec
                by_device[dev_name]["games"][rid] += d_sec

        for p in mdata.get("platforms", []):
            by_platform[p["platform"]] += p["seconds"]

        for wd, w_sec in mdata.get("weekday_activity", {}).items():
            by_weekday[wd] += w_sec

        ls = mdata.get("longest_session", {})
        if ls.get("seconds", 0) > longest_session["seconds"]:
            longest_session = ls

    device_list = []
    for dev, ddata in sorted(by_device.items(), key=lambda x: x[1]["seconds"], reverse=True):
        top_dev_rom = max(ddata["games"].items(), key=lambda x: x[1])[0] if ddata["games"] else None
        top_dev_game_name = by_game[top_dev_rom]["name"] if top_dev_rom in by_game else "N/A"
        device_list.append({
            "device": dev,
            "seconds": ddata["seconds"],
            "formatted_time": format_duration(ddata["seconds"]),
            "sessions": ddata["sessions"],
            "pct": round((ddata["seconds"] / total_seconds) * 100, 1) if total_seconds else 0,
            "top_game": top_dev_game_name,
        })

    game_list = []
    for rid, gdata in sorted(by_game.items(), key=lambda x: x[1]["seconds"], reverse=True):
        primary_dev = max(gdata["devices"].items(), key=lambda x: x[1])[0] if gdata["devices"] else "Unknown"
        game_list.append({
            "rom_id": rid,
            "name": gdata["name"],
            "platform": gdata["platform"],
            "cover": gdata["cover"],
            "seconds": gdata["seconds"],
            "formatted_time": format_duration(gdata["seconds"]),
            "sessions": gdata["sessions"],
            "primary_device": primary_dev,
            "devices": dict(gdata["devices"]),
            "pct": round((gdata["seconds"] / total_seconds) * 100, 1) if total_seconds else 0,
        })

    platform_list = [
        {
            "platform": plat,
            "seconds": sec,
            "formatted_time": format_duration(sec),
            "pct": round((sec / total_seconds) * 100, 1) if total_seconds else 0,
        }
        for plat, sec in sorted(by_platform.items(), key=lambda x: x[1], reverse=True)
    ]

    peak_day = max(by_weekday.items(), key=lambda x: x[1])[0] if by_weekday else "N/A"
    peak_month = max(monthly_trend, key=lambda x: x["seconds"])["month"] if monthly_trend else "N/A"

    return {
        "type": "wrapped",
        "slug": f"{year}-wrapped",
        "year": year,
        "title": f"{year} Year in Review",
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "months_included": len(monthly_files),
        "total_seconds": total_seconds,
        "total_formatted": format_duration(total_seconds),
        "total_sessions": total_sessions,
        "unique_games": len(by_game),
        "active_days": active_days,
        "peak_weekday": peak_day,
        "peak_month": peak_month,
        "longest_session": longest_session,
        "devices": device_list,
        "platforms": platform_list,
        "games": game_list,
        "monthly_trend": monthly_trend,
    }


def update_manifest(data_dir: Path) -> None:
    """
    Scans data_dir for all report JSONs and writes manifest.json so the static
    index.html dropdown stays automatically populated without code changes.
    """
    reports = []
    for path in sorted(data_dir.glob("*.json"), reverse=True):
        if path.name == "manifest.json":
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            reports.append({
                "slug": payload.get("slug", path.stem),
                "file": f"data/{path.name}",
                "type": payload.get("type", "wrapped" if "wrapped" in path.stem else "monthly"),
                "title": payload.get("title", path.stem),
                "year": payload.get("year"),
                "month": payload.get("month"),
                "total_formatted": payload.get("total_formatted", "0m"),
            })
        except Exception as exc:
            print(f"Warning: skipping malformed JSON {path.name}: {exc}", file=sys.stderr)

    reports.sort(key=lambda r: (r.get("year") or 0, 99 if r["type"] == "wrapped" else (r.get("month") or 0)), reverse=True)

    manifest = {
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "reports": reports,
    }
    (data_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="RomM Replay JSON Generator")
    parser.add_argument("--mode", choices=["monthly", "wrapped", "backfill"], default="monthly")
    parser.add_argument("--month", help="Target month in YYYY-MM format (default: previous calendar month)")
    parser.add_argument("--year", type=int, help="Target year for wrapped or backfill (default: current year)")
    args = parser.parse_args()

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)

    if args.mode == "monthly":
        require_token()
        if args.month:
            year, month = map(int, args.month.split("-"))
        else:
            first_of_this_month = now.replace(day=1)
            prev_month_last_day = first_of_this_month - dt.timedelta(days=1)
            year, month = prev_month_last_day.year, prev_month_last_day.month

        devices = fetch_devices()
        report = generate_monthly_report(year, month, devices)
        out_path = DATA_DIR / f"{report['slug']}.json"
        out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"Saved monthly report: {out_path}")

    elif args.mode == "backfill":
        require_token()
        target_year = args.year or now.year
        max_month = now.month if target_year == now.year else 12
        devices = fetch_devices()
        for m in range(1, max_month + 1):
            report = generate_monthly_report(target_year, m, devices)
            out_path = DATA_DIR / f"{report['slug']}.json"
            out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
            print(f"Backfilled: {out_path}")

    elif args.mode == "wrapped":
        target_year = args.year or now.year
        if target_year == now.year and now.month == 12 and ROMM_TOKEN:
            devices = fetch_devices()
            dec_report = generate_monthly_report(target_year, 12, devices)
            (DATA_DIR / f"{dec_report['slug']}.json").write_text(json.dumps(dec_report, indent=2), encoding="utf-8")

        wrapped = build_wrapped_from_months(target_year, DATA_DIR)
        out_path = DATA_DIR / f"{wrapped['slug']}.json"
        out_path.write_text(json.dumps(wrapped, indent=2), encoding="utf-8")
        print(f"Saved wrapped summary: {out_path}")

    update_manifest(DATA_DIR)
    print(f"Updated manifest: {DATA_DIR / 'manifest.json'}")


if __name__ == "__main__":
    main()
