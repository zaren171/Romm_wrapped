#!/usr/bin/env python3
"""
RomM Wrapped — Monthly & Year-End Data Collector

Pulls play sessions, registered devices, and game metadata from a RomM instance,
optionally queries RetroAchievements (when RA_USER and RA_API_KEY are set) for
exact unlock timestamps and badge images per month, writes monthly JSON archives,
compiles a Year-End Wrapped JSON from the saved monthly archives, and updates
data/manifest.json.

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

# Optional RetroAchievements credentials (enables timestamped monthly unlocks)
RA_USER = os.getenv("RA_USER", "").strip()
RA_API_KEY = os.getenv("RA_API_KEY", "").strip()
RA_API_BASE = os.getenv("RA_API_BASE", "https://retroachievements.org/API").rstrip("/")
RA_BADGE_BASE = "https://media.retroachievements.org/Badge"


def _parse_bool_env(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None or val.strip() == "":
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


# Optional ntfy notification settings
NTFY_URL = os.getenv("NTFY_URL", "").rstrip("/")
NTFY_TOPIC = os.getenv("NTFY_TOPIC", "").strip().strip("/")
NTFY_TOKEN = os.getenv("NTFY_TOKEN", "").strip()
NTFY_NOTIFY_MONTHLY = _parse_bool_env("NTFY_NOTIFY_MONTHLY", False)
NTFY_NOTIFY_WRAPPED = _parse_bool_env("NTFY_NOTIFY_WRAPPED", False)
DASHBOARD_URL = os.getenv("DASHBOARD_URL", "").rstrip("/")

HEADERS = {
    "Authorization": f"Bearer {ROMM_TOKEN}",
    "Accept": "application/json",
}


def ra_enabled() -> bool:
    return bool(RA_USER and RA_API_KEY)


def ntfy_configured() -> bool:
    return bool(NTFY_URL and NTFY_TOPIC)


def send_ntfy_notification(report: dict[str, Any]) -> bool:
    """
    Sends a notification via ntfy for a generated monthly or wrapped report
    when the corresponding NTFY_NOTIFY_* toggle is enabled.
    """
    report_type = report.get("type")
    if report_type == "monthly":
        if not NTFY_NOTIFY_MONTHLY:
            return False
    elif report_type == "wrapped":
        if not NTFY_NOTIFY_WRAPPED:
            return False
    else:
        return False

    if not ntfy_configured():
        print(
            f"Warning: NTFY_NOTIFY_{report_type.upper()} is enabled, "
            "but NTFY_URL or NTFY_TOPIC is not set. Skipping notification.",
            file=sys.stderr,
        )
        return False

    title = f"RomM Wrapped: {report.get('title', report_type.capitalize())} Ready"
    lines = [
        f"Total playtime: {report.get('total_formatted', '0m')} across "
        f"{report.get('unique_games', 0)} games ({report.get('total_sessions', 0)} sessions)."
    ]
    games = report.get("games") or []
    if games:
        top_game = games[0]
        lines.append(f"Top game: {top_game.get('name', 'Unknown')} ({top_game.get('formatted_time', '0m')}).")
    if report_type == "wrapped" and report.get("peak_month") and report.get("peak_month") != "N/A":
        lines.append(f"Peak month: {report['peak_month']}.")
    ra_summary = report.get("ra_summary")
    if isinstance(ra_summary, dict) and int(ra_summary.get("achievements_earned") or 0) > 0:
        lines.append(
            f"Achievements: {ra_summary['achievements_earned']} earned "
            f"({ra_summary.get('points_earned', 0)} pts)."
        )

    payload: dict[str, Any] = {
        "topic": NTFY_TOPIC,
        "title": title,
        "message": "\n".join(lines),
        "tags": ["video_game"] if report_type == "monthly" else ["video_game", "tada"],
    }
    slug = report.get("slug")
    if DASHBOARD_URL and slug:
        payload["click"] = f"{DASHBOARD_URL}/#{slug}"

    headers = {"Accept": "application/json"}
    if NTFY_TOKEN:
        headers["Authorization"] = f"Bearer {NTFY_TOKEN}"

    try:
        resp = requests.post(NTFY_URL, json=payload, headers=headers, timeout=15)
        resp.raise_for_status()
        print(f"Sent ntfy notification for {slug or report_type} to topic '{NTFY_TOPIC}'.")
        return True
    except Exception as exc:
        print(f"Warning: Failed to send ntfy notification: {exc}", file=sys.stderr)
        return False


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


def parse_ra_timestamp(ts: str | None) -> dt.datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    cleaned = ts.strip()
    if not cleaned or cleaned.startswith("0000-00-00"):
        return None
    try:
        parsed = dt.datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return dt.datetime.strptime(cleaned, fmt).replace(tzinfo=dt.timezone.utc)
            except ValueError:
                continue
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


def compute_longest_streak(date_strings: list[str] | set[str]) -> int:
    """Returns the longest consecutive day streak from a collection of YYYY-MM-DD strings."""
    if not date_strings:
        return 0
    dates = sorted({dt.date.fromisoformat(d) for d in date_strings})
    best = 1
    current = 1
    for i in range(1, len(dates)):
        if (dates[i] - dates[i - 1]).days == 1:
            current += 1
            if current > best:
                best = current
        else:
            current = 1
    return best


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
    ra_id = rom.get("ra_id")
    raw_genres = (
        (rom.get("metadatum") or {}).get("genres")
        or rom.get("genres")
        or []
    )
    genres = []
    if isinstance(raw_genres, list):
        for g_item in raw_genres:
            if isinstance(g_item, str) and g_item.strip():
                genres.append(g_item.strip())
            elif isinstance(g_item, dict):
                g_name = g_item.get("name") or g_item.get("title") or ""
                if isinstance(g_name, str) and g_name.strip():
                    genres.append(g_name.strip())
    return rid, {
        "name": name,
        "platform": platform,
        "cover": cover,
        "ra_id": int(ra_id) if ra_id is not None and str(ra_id).isdigit() else None,
        "genres": genres,
    }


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


def fetch_ra_game_progress(ra_game_id: int) -> dict[str, Any] | None:
    """
    Calls RetroAchievements API_GetGameInfoAndUserProgress.php for a given RA game ID.
    """
    try:
        resp = requests.get(
            f"{RA_API_BASE}/API_GetGameInfoAndUserProgress.php",
            params={
                "u": RA_USER,
                "y": RA_API_KEY,
                "g": ra_game_id,
                "a": 1,
            },
            timeout=20,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        if not isinstance(data, dict) or not data.get("ID"):
            return None
        return data
    except Exception as exc:
        print(f"Warning: RA lookup failed for game {ra_game_id}: {exc}", file=sys.stderr)
        return None


def compute_monthly_ra_for_roms(
    roms: dict[int, dict[str, Any]],
    start_dt: dt.datetime,
    end_dt: dt.datetime,
) -> dict[int, dict[str, Any]]:
    """
    For each played ROM with an ra_id, queries RetroAchievements and filters
    earned achievements whose DateEarnedHardcore or DateEarned falls inside
    [start_dt, end_dt], including badge image URLs for display in Wrapped.
    """
    if not ra_enabled():
        return {}

    ra_cache: dict[int, dict[str, Any] | None] = {}
    results_by_rom: dict[int, dict[str, Any]] = {}

    for rid, info in roms.items():
        ra_game_id = info.get("ra_id")
        if not ra_game_id:
            continue

        if ra_game_id not in ra_cache:
            ra_cache[ra_game_id] = fetch_ra_game_progress(ra_game_id)

        payload = ra_cache[ra_game_id]
        if not payload:
            continue

        achs_raw = payload.get("Achievements") or {}
        ach_entries = list(achs_raw.values()) if isinstance(achs_raw, dict) else (achs_raw if isinstance(achs_raw, list) else [])

        total_ach = len(ach_entries)
        total_unlocked_all_time = 0
        earned_in_month: list[dict[str, Any]] = []
        points_in_month = 0

        for ach in ach_entries:
            if not isinstance(ach, dict):
                continue
            hc_dt = parse_ra_timestamp(ach.get("DateEarnedHardcore"))
            sc_dt = parse_ra_timestamp(ach.get("DateEarned"))
            earned_dt = hc_dt or sc_dt

            if earned_dt is not None:
                total_unlocked_all_time += 1
                if start_dt <= earned_dt <= end_dt:
                    pts = int(ach.get("Points") or 0)
                    points_in_month += pts
                    badge_name = str(ach.get("BadgeName") or "").strip()
                    badge_url = f"{RA_BADGE_BASE}/{badge_name}.png" if badge_name else ""
                    earned_in_month.append({
                        "id": ach.get("ID"),
                        "title": ach.get("Title") or "",
                        "points": pts,
                        "hardcore": hc_dt is not None,
                        "earned_at": earned_dt.isoformat(),
                        "badge_url": badge_url,
                    })

        completed_100_this_month = False
        if total_ach > 0 and total_unlocked_all_time >= total_ach and earned_in_month:
            prior_unlocks = sum(
                1
                for ach in ach_entries
                for dt_cand in [parse_ra_timestamp(ach.get("DateEarnedHardcore")) or parse_ra_timestamp(ach.get("DateEarned"))]
                if dt_cand is not None and dt_cand < start_dt
            )
            if prior_unlocks < total_ach:
                completed_100_this_month = True

        earned_in_month.sort(key=lambda e: e["earned_at"], reverse=True)

        results_by_rom[rid] = {
            "ra_game_id": ra_game_id,
            "total_achievements": total_ach,
            "total_unlocked_all_time": total_unlocked_all_time,
            "earned_this_month": len(earned_in_month),
            "points_this_month": points_in_month,
            "completed_100_this_month": completed_100_this_month,
            "earned_ids_this_month": [e["id"] for e in earned_in_month if e.get("id") is not None],
            "earned_achievements": earned_in_month,
        }

    return results_by_rom


def generate_monthly_report(year: int, month: int, devices: dict[str, str]) -> dict[str, Any]:
    start_dt, end_dt, label, slug = get_month_bounds(year, month)
    sessions = fetch_play_sessions(start_dt, end_dt)

    rom_ids = list({int(s["rom_id"]) for s in sessions if s.get("rom_id") is not None})
    roms = fetch_roms_metadata(rom_ids)
    ra_by_rom = compute_monthly_ra_for_roms(roms, start_dt, end_dt)

    total_seconds = 0
    valid_sessions = 0
    by_device: dict[str, dict[str, Any]] = defaultdict(lambda: {"seconds": 0, "sessions": 0, "games": defaultdict(int)})
    by_game: dict[int, dict[str, Any]] = defaultdict(
        lambda: {"seconds": 0, "sessions": 0, "devices": defaultdict(int), "dates": set()}
    )
    by_platform: dict[str, int] = defaultdict(int)
    by_genre: dict[str, dict[str, Any]] = defaultdict(lambda: {"seconds": 0, "sessions": 0, "games": defaultdict(int)})
    by_weekday: dict[str, int] = defaultdict(int)
    by_day: dict[str, int] = defaultdict(int)
    by_time_of_day: dict[str, int] = defaultdict(int)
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
        for g_tag in rom_info.get("genres") or []:
            by_genre[g_tag]["seconds"] += dur
            by_genre[g_tag]["sessions"] += 1
            by_genre[g_tag]["games"][rom_id] += dur

        if parsed_dt:
            day_str = parsed_dt.strftime("%Y-%m-%d")
            by_weekday[calendar.day_name[parsed_dt.weekday()]] += dur
            by_day[day_str] += dur
            by_game[rom_id]["dates"].add(day_str)
            hr = parsed_dt.hour
            if 5 <= hr < 12:
                tod = "Morning"
            elif 12 <= hr < 17:
                tod = "Afternoon"
            elif 17 <= hr < 22:
                tod = "Evening"
            else:
                tod = "Late Night"
            by_time_of_day[tod] += dur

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
    earned_this_month_total = 0
    points_this_month_total = 0
    completed_100_games: list[dict[str, Any]] = []
    ra_games_detail: list[dict[str, Any]] = []

    for rid, gdata in sorted(by_game.items(), key=lambda x: x[1]["seconds"], reverse=True):
        info = roms.get(rid, {"name": f"ROM #{rid}", "platform": "Unknown", "cover": ""})
        primary_dev = max(gdata["devices"].items(), key=lambda x: x[1])[0] if gdata["devices"] else "Unknown"
        ra_info = ra_by_rom.get(rid)
        active_dates = sorted(gdata["dates"])

        if ra_info:
            earned_this_month_total += int(ra_info.get("earned_this_month") or 0)
            points_this_month_total += int(ra_info.get("points_this_month") or 0)
            if ra_info.get("completed_100_this_month"):
                completed_100_games.append({
                    "rom_id": rid,
                    "name": info["name"],
                    "platform": info["platform"],
                    "cover": info["cover"],
                    "unlocked": ra_info["total_unlocked_all_time"],
                    "total": ra_info["total_achievements"],
                })
            if ra_info.get("total_achievements", 0) > 0:
                ra_games_detail.append({
                    "rom_id": rid,
                    "name": info["name"],
                    "platform": info["platform"],
                    "cover": info["cover"],
                    "unlocked_all_time": ra_info["total_unlocked_all_time"],
                    "total_achievements": ra_info["total_achievements"],
                    "earned_in_period": ra_info["earned_this_month"],
                })

        game_list.append({
            "rom_id": rid,
            "name": info["name"],
            "platform": info["platform"],
            "cover": info["cover"],
            "genres": info.get("genres") or [],
            "seconds": gdata["seconds"],
            "formatted_time": format_duration(gdata["seconds"]),
            "sessions": gdata["sessions"],
            "primary_device": primary_dev,
            "devices": dict(gdata["devices"]),
            "active_dates": active_dates,
            "longest_streak": compute_longest_streak(active_dates),
            "pct": round((gdata["seconds"] / total_seconds) * 100, 1) if total_seconds else 0,
            "ra": ra_info,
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

    genre_list = []
    for g_name, ginfo in sorted(by_genre.items(), key=lambda x: x[1]["seconds"], reverse=True):
        top_g_rom = max(ginfo["games"].items(), key=lambda x: x[1])[0] if ginfo["games"] else None
        top_g_name = roms.get(top_g_rom, {}).get("name", "N/A") if top_g_rom is not None else "N/A"
        top_g_sec = ginfo["games"][top_g_rom] if top_g_rom is not None else 0
        genre_list.append({
            "genre": g_name,
            "seconds": ginfo["seconds"],
            "hours": round(ginfo["seconds"] / 3600, 1),
            "formatted_time": format_duration(ginfo["seconds"]),
            "sessions": ginfo["sessions"],
            "game_count": len(ginfo["games"]),
            "pct": round((ginfo["seconds"] / total_seconds) * 100, 1) if total_seconds else 0,
            "top_game": top_g_name,
            "top_game_time": format_duration(top_g_sec),
        })

    peak_day = max(by_weekday.items(), key=lambda x: x[1])[0] if by_weekday else "N/A"

    ra_summary = None
    if ra_enabled() and ra_by_rom:
        ra_summary = {
            "ra_enabled_games": len(ra_by_rom),
            "achievements_earned": earned_this_month_total,
            "points_earned": points_this_month_total,
            "completed_100_games": completed_100_games,
            "games_with_achievements": sorted(
                ra_games_detail,
                key=lambda x: (x["earned_in_period"], x["unlocked_all_time"]),
                reverse=True,
            )[:10],
        }

    return {
        "type": "monthly",
        "romm_url": ROMM_URL,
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
        "genres": genre_list,
        "games": game_list,
        "suggestions": build_wrapped_suggestions(game_list, genre_list, ROMM_URL),
        "ra_summary": ra_summary,
        "daily_activity": dict(sorted(by_day.items())),
        "weekday_activity": dict(by_weekday),
        "time_of_day_activity": dict(by_time_of_day),
    }



def _normalize_game_title(title: str) -> str:
    return "".join(ch.lower() for ch in (title or "") if ch.isalnum())


def _extract_similar_names(rom_payload: dict[str, Any]) -> list[str]:
    meta = rom_payload.get("metadatum") if isinstance(rom_payload.get("metadatum"), dict) else {}
    raw_lists = [
        meta.get("similar_games"),
        rom_payload.get("similar_games"),
        meta.get("related_games"),
    ]
    names: list[str] = []
    seen: set[str] = set()
    for raw in raw_lists:
        if not isinstance(raw, list):
            continue
        for item in raw:
            name = ""
            if isinstance(item, str):
                name = item.strip()
            elif isinstance(item, dict):
                name = str(item.get("name") or item.get("title") or "").strip()
            norm = _normalize_game_title(name)
            if norm and norm not in seen:
                seen.add(norm)
                names.append(name)
    return names


def fetch_romm_library_catalog() -> list[dict[str, Any]]:
    """Fetches a lightweight catalog of ROMs in RomM for library-matched recommendations."""
    if not ROMM_URL or not ROMM_TOKEN:
        return []
    catalog: list[dict[str, Any]] = []
    offset = 0
    limit = 500
    while True:
        try:
            resp = requests.get(
                f"{ROMM_URL}/api/roms",
                headers=HEADERS,
                params={"limit": limit, "offset": offset, "with_provider_metadata": "false"},
                timeout=30,
            )
            if resp.status_code != 200:
                break
            payload = resp.json()
            items = (
                payload.get("items")
                or payload.get("data")
                or payload.get("results")
                or (payload if isinstance(payload, list) else [])
            )
            if not items:
                break
            for rom in items:
                parsed = _parse_rom_item(rom)
                if not parsed:
                    continue
                rid, info = parsed
                catalog.append({
                    "rom_id": rid,
                    "name": info["name"],
                    "norm_name": _normalize_game_title(info["name"]),
                    "platform": info["platform"],
                    "cover": info["cover"],
                    "genres": info.get("genres") or [],
                    "similar_names": _extract_similar_names(rom),
                })
            if len(items) < limit:
                break
            offset += limit
        except Exception:
            break
    return catalog


def build_wrapped_suggestions(
    game_list: list[dict[str, Any]],
    genre_list: list[dict[str, Any]],
    romm_url: str,
) -> list[dict[str, Any]]:
    """
    Builds library-matched game recommendations for Year in Review:
    1. Prefers unplayed ROMs in RomM matching similar_games or top genres of played games.
    2. If no unplayed games are available, falls back to top played ROMs in RomM.
    """
    played_ids = {int(g["rom_id"]) for g in game_list if g.get("rom_id") is not None}
    played_norms = {_normalize_game_title(g.get("name", "")) for g in game_list if g.get("name")}
    top_games = game_list[:12]

    # Map normalized similar-game names -> list of played game titles that recommend them
    similar_sources: dict[str, list[str]] = defaultdict(list)
    played_genres_count: dict[str, int] = defaultdict(int)
    for g in top_games:
        g_name = g.get("name", "")
        for tag in g.get("genres") or []:
            played_genres_count[str(tag).lower()] += 1
        rid = g.get("rom_id")
        if rid and ROMM_URL and ROMM_TOKEN:
            try:
                resp = requests.get(f"{ROMM_URL}/api/roms/{rid}", headers=HEADERS, timeout=10)
                if resp.status_code == 200:
                    for sim_name in _extract_similar_names(resp.json()):
                        sn = _normalize_game_title(sim_name)
                        if sn and g_name not in similar_sources[sn]:
                            similar_sources[sn].append(g_name)
            except Exception:
                continue

    for g_entry in genre_list[:4]:
        played_genres_count[str(g_entry.get("genre", "")).lower()] += 2

    catalog = fetch_romm_library_catalog()
    base_url = (romm_url or "").rstrip("/")

    def _to_suggestion(item: dict[str, Any], reasons: list[str], score: int, is_fallback: bool = False) -> dict[str, Any]:
        rid = int(item["rom_id"])
        return {
            "rom_id": rid,
            "name": item["name"],
            "platform": item["platform"],
            "cover": item["cover"],
            "url": f"{base_url}/rom/{rid}" if base_url else "",
            "reasons": reasons[:2],
            "score": score,
            "is_fallback": is_fallback,
        }

    unplayed_scored: list[tuple[int, dict[str, Any]]] = []
    for item in catalog:
        rid = int(item["rom_id"])
        norm = item["norm_name"]
        if rid in played_ids or (norm and norm in played_norms):
            continue

        reasons: list[str] = []
        score = 0

        if norm in similar_sources:
            srcs = similar_sources[norm]
            score += 50 + len(srcs) * 20
            reasons.append(f"Similar to {', '.join(srcs[:2])}")

        matched_genres = [
            tag for tag in (item.get("genres") or [])
            if played_genres_count.get(str(tag).lower(), 0) > 0
        ]
        if matched_genres:
            score += sum(played_genres_count[str(t).lower()] for t in matched_genres) * 5
            reasons.append(f"Matches {', '.join(matched_genres[:2])}")

        if score > 0:
            unplayed_scored.append((score, _to_suggestion(item, reasons, score, is_fallback=False)))

    unplayed_scored.sort(key=lambda x: (-x[0], x[1]["name"].lower()))
    suggestions = [entry for _, entry in unplayed_scored[:8]]

    # Fallback: if no unplayed games exist in RomM, recommend from most played games
    if not suggestions and game_list:
        for g in game_list[:8]:
            rid = g.get("rom_id")
            if rid is None:
                continue
            genres = g.get("genres") or []
            reason = f"Matches {', '.join(genres[:2])}" if genres else "One of your most played games"
            suggestions.append({
                "rom_id": int(rid),
                "name": g.get("name", ""),
                "platform": g.get("platform", "Unknown"),
                "cover": g.get("cover", ""),
                "url": f"{base_url}/rom/{rid}" if base_url else "",
                "reasons": [reason],
                "score": int(g.get("seconds") or 0),
                "is_fallback": True,
            })

    return suggestions


def build_wrapped_from_months(year: int, data_dir: Path) -> dict[str, Any]:
    """
    Aggregates all saved YYYY-MM.json files for the given year into a single
    Year-End Wrapped JSON summary, including per-game monthly playtime series,
    day streaks, and earned RetroAchievements badge icons for the Top 3 Spotlights.
    """
    monthly_files = sorted(data_dir.glob(f"{year}-[0-1][0-9].json"))
    if not monthly_files:
        raise FileNotFoundError(f"No monthly JSON archives found for {year} in {data_dir}")

    total_seconds = 0
    total_sessions = 0
    active_days = 0
    by_device: dict[str, dict[str, Any]] = defaultdict(lambda: {"seconds": 0, "sessions": 0, "games": defaultdict(int)})
    by_game: dict[int, dict[str, Any]] = defaultdict(
        lambda: {
            "name": "",
            "platform": "",
            "cover": "",
            "genres": [],
            "seconds": 0,
            "sessions": 0,
            "devices": defaultdict(int),
            "monthly_seconds": defaultdict(int),
            "dates": set(),
            "best_month_streak": 0,
            "ra_total": 0,
            "ra_unlocked_all_time": 0,
            "ra_earned_year": 0,
            "ra_earned_achievements": [],
        }
    )
    by_platform: dict[str, int] = defaultdict(int)
    by_genre: dict[str, dict[str, Any]] = defaultdict(lambda: {"seconds": 0, "sessions": 0, "games": defaultdict(int)})
    by_weekday: dict[str, int] = defaultdict(int)
    by_time_of_day: dict[str, int] = defaultdict(int)
    monthly_trend: list[dict[str, Any]] = []
    months_seen_nums: list[int] = []
    longest_session: dict[str, Any] = {"seconds": 0, "game": None, "device": None, "date": None}

    ra_earned_year_total = 0
    ra_points_year_total = 0
    ra_games_seen: set[int] = set()
    completed_100_by_rom: dict[int, dict[str, Any]] = {}

    for mf in monthly_files:
        mdata = json.loads(mf.read_text(encoding="utf-8"))
        m_sec = int(mdata.get("total_seconds", 0))
        total_seconds += m_sec
        total_sessions += int(mdata.get("total_sessions", 0))
        active_days += int(mdata.get("active_days", 0))

        month_num = int(mdata.get("month", 1))
        months_seen_nums.append(month_num)
        month_game_secs: dict[int, int] = defaultdict(int)
        for g in mdata.get("games", []):
            g_sec = int(g.get("seconds") or 0)
            if g_sec > 0:
                month_game_secs[int(g["rom_id"])] += g_sec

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
            if g.get("genres"):
                entry["genres"] = g.get("genres")
            entry["seconds"] += g["seconds"]
            entry["sessions"] += g["sessions"]
            entry["monthly_seconds"][month_num] += g["seconds"]
            for d_str in g.get("active_dates", []):
                entry["dates"].add(d_str)
            entry["best_month_streak"] = max(entry["best_month_streak"], int(g.get("longest_streak") or 0))
            for dev_name, d_sec in g.get("devices", {}).items():
                entry["devices"][dev_name] += d_sec
                by_device[dev_name]["games"][rid] += d_sec
            for g_tag in g.get("genres") or []:
                by_genre[g_tag]["seconds"] += g["seconds"]
                by_genre[g_tag]["sessions"] += g.get("sessions", 0)
                by_genre[g_tag]["games"][rid] += g["seconds"]

            ra_g = g.get("ra")
            if isinstance(ra_g, dict):
                ra_games_seen.add(rid)
                earned_m = int(ra_g.get("earned_this_month") or 0)
                pts_m = int(ra_g.get("points_this_month") or 0)
                ra_earned_year_total += earned_m
                ra_points_year_total += pts_m
                entry["ra_earned_year"] += earned_m
                entry["ra_total"] = max(entry["ra_total"], int(ra_g.get("total_achievements") or 0))
                entry["ra_unlocked_all_time"] = max(
                    entry["ra_unlocked_all_time"], int(ra_g.get("total_unlocked_all_time") or 0)
                )
                for ach_obj in ra_g.get("earned_achievements", []):
                    entry["ra_earned_achievements"].append(ach_obj)
                if ra_g.get("completed_100_this_month"):
                    completed_100_by_rom[rid] = {
                        "rom_id": rid,
                        "name": g["name"],
                        "platform": g["platform"],
                        "cover": g.get("cover", ""),
                        "unlocked": int(ra_g.get("total_unlocked_all_time") or 0),
                        "total": int(ra_g.get("total_achievements") or 0),
                    }

        for p in mdata.get("platforms", []):
            by_platform[p["platform"]] += p["seconds"]

        for wd, w_sec in mdata.get("weekday_activity", {}).items():
            by_weekday[wd] += w_sec

        for tod, tod_sec in mdata.get("time_of_day_activity", {}).items():
            by_time_of_day[tod] += tod_sec

        ls = mdata.get("longest_session", {})
        if ls.get("seconds", 0) > longest_session["seconds"]:
            longest_session = ls

        sorted_m_games = [
            {"rom_id": rid, "seconds": sec}
            for rid, sec in sorted(month_game_secs.items(), key=lambda x: x[1], reverse=True)
        ]
        monthly_trend.append({
            "slug": mdata.get("slug"),
            "month_num": month_num,
            "month": calendar.month_abbr[month_num],
            "seconds": m_sec,
            "hours": round(m_sec / 3600, 1),
            "formatted_time": format_duration(m_sec),
            "games": sorted_m_games,
        })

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

    # Always generate a 12-month array (Jan-Dec) for per-game sparklines
    month_nums = list(range(1, 13))

    game_list = []
    ra_games_list = []
    for rid, gdata in sorted(by_game.items(), key=lambda x: x[1]["seconds"], reverse=True):
        primary_dev = max(gdata["devices"].items(), key=lambda x: x[1])[0] if gdata["devices"] else "Unknown"
        streak_days = compute_longest_streak(gdata["dates"]) if gdata["dates"] else gdata["best_month_streak"]

        monthly_breakdown = [
            {
                "month": calendar.month_abbr[m],
                "month_num": m,
                "seconds": int(gdata["monthly_seconds"].get(m, 0)),
                "hours": round(gdata["monthly_seconds"].get(m, 0) / 3600, 1),
                "formatted_time": format_duration(int(gdata["monthly_seconds"].get(m, 0))),
            }
            for m in month_nums
        ]

        # Deduplicate earned achievement badges by ID, keep newest first
        seen_ach_ids: set[Any] = set()
        deduped_achs: list[dict[str, Any]] = []
        for ach_obj in sorted(
            gdata["ra_earned_achievements"],
            key=lambda x: x.get("earned_at") or "",
            reverse=True,
        ):
            aid = ach_obj.get("id")
            if aid is not None and aid in seen_ach_ids:
                continue
            if aid is not None:
                seen_ach_ids.add(aid)
            deduped_achs.append(ach_obj)

        ra_meta = None
        if gdata["ra_total"] > 0:
            ra_meta = {
                "total_achievements": gdata["ra_total"],
                "total_unlocked_all_time": gdata["ra_unlocked_all_time"],
                "earned_this_year": gdata["ra_earned_year"],
                "earned_achievements": deduped_achs[:16],
            }
            ra_games_list.append({
                "rom_id": rid,
                "name": gdata["name"],
                "platform": gdata["platform"],
                "cover": gdata["cover"],
                "unlocked_all_time": gdata["ra_unlocked_all_time"],
                "total_achievements": gdata["ra_total"],
                "earned_in_period": gdata["ra_earned_year"],
            })

        game_list.append({
            "rom_id": rid,
            "name": gdata["name"],
            "platform": gdata["platform"],
            "cover": gdata["cover"],
            "genres": gdata.get("genres") or [],
            "seconds": gdata["seconds"],
            "formatted_time": format_duration(gdata["seconds"]),
            "sessions": gdata["sessions"],
            "longest_streak": streak_days,
            "monthly_playtime": monthly_breakdown,
            "primary_device": primary_dev,
            "devices": dict(gdata["devices"]),
            "pct": round((gdata["seconds"] / total_seconds) * 100, 1) if total_seconds else 0,
            "ra": ra_meta,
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

    genre_list = []
    for g_name, ginfo in sorted(by_genre.items(), key=lambda x: x[1]["seconds"], reverse=True):
        top_g_rom = max(ginfo["games"].items(), key=lambda x: x[1])[0] if ginfo["games"] else None
        top_g_name = by_game[top_g_rom]["name"] if top_g_rom in by_game else "N/A"
        top_g_sec = ginfo["games"][top_g_rom] if top_g_rom is not None else 0
        genre_list.append({
            "genre": g_name,
            "seconds": ginfo["seconds"],
            "hours": round(ginfo["seconds"] / 3600, 1),
            "formatted_time": format_duration(ginfo["seconds"]),
            "sessions": ginfo["sessions"],
            "game_count": len(ginfo["games"]),
            "pct": round((ginfo["seconds"] / total_seconds) * 100, 1) if total_seconds else 0,
            "top_game": top_g_name,
            "top_game_time": format_duration(top_g_sec),
        })

    ra_summary = None
    if ra_games_seen:
        ra_summary = {
            "ra_enabled_games": len(ra_games_seen),
            "achievements_earned": ra_earned_year_total,
            "points_earned": ra_points_year_total,
            "completed_100_games": list(completed_100_by_rom.values()),
            "games_with_achievements": sorted(
                ra_games_list,
                key=lambda x: (x["earned_in_period"], x["unlocked_all_time"]),
                reverse=True,
            )[:10],
        }

    peak_day = max(by_weekday.items(), key=lambda x: x[1])[0] if by_weekday else "N/A"
    peak_month = max(monthly_trend, key=lambda x: x["seconds"])["month"] if monthly_trend else "N/A"

    # --- Session Highlights (Wrapped) ---
    avg_session_sec = int(round(total_seconds / total_sessions)) if total_sessions else 0
    top_streak_game = max(game_list, key=lambda g: g.get("longest_streak") or 0, default=None)

    one_and_done_candidates = [g for g in game_list if int(g.get("sessions") or 0) == 1 and int(g.get("seconds") or 0) > 0]
    one_and_done_game = max(one_and_done_candidates, key=lambda g: g["seconds"], default=None)

    # Hidden gem: multi-session game with shortest average session time (frequent quick-pick favorite)
    hidden_gem_candidates = [g for g in game_list if int(g.get("sessions") or 0) >= 2 and int(g.get("seconds") or 0) > 0]
    hidden_gem_game = min(
        hidden_gem_candidates,
        key=lambda g: (g["seconds"] / max(g["sessions"], 1)),
        default=None,
    )

    tod_total = sum(by_time_of_day.values())
    time_of_day_summary = None
    if tod_total > 0:
        peak_tod, peak_tod_sec = max(by_time_of_day.items(), key=lambda x: x[1])
        time_of_day_summary = {
            "peak_label": peak_tod,
            "peak_pct": round((peak_tod_sec / tod_total) * 100, 1),
            "peak_formatted": format_duration(peak_tod_sec),
            "breakdown": dict(by_time_of_day),
        }

    session_highlights = {
        "marathon": longest_session if longest_session.get("seconds") else None,
        "average_session": {
            "seconds": avg_session_sec,
            "formatted_time": format_duration(avg_session_sec),
        },
        "best_streak": {
            "days": int(top_streak_game.get("longest_streak") or 0),
            "game": top_streak_game.get("name"),
            "platform": top_streak_game.get("platform"),
        } if top_streak_game and (top_streak_game.get("longest_streak") or 0) > 0 else None,
        "one_and_done": {
            "name": one_and_done_game.get("name"),
            "platform": one_and_done_game.get("platform"),
            "formatted_time": one_and_done_game.get("formatted_time"),
        } if one_and_done_game else None,
        "hidden_gem": {
            "name": hidden_gem_game.get("name"),
            "platform": hidden_gem_game.get("platform"),
            "sessions": hidden_gem_game.get("sessions"),
            "formatted_time": hidden_gem_game.get("formatted_time"),
            "avg_session_formatted": format_duration(int(round(hidden_gem_game["seconds"] / max(hidden_gem_game["sessions"], 1)))),
        } if hidden_gem_game else None,
        "time_of_day": time_of_day_summary,
    }

    return {
        "type": "wrapped",
        "romm_url": ROMM_URL,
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
        "genres": genre_list,
        "games": game_list,
        "suggestions": build_wrapped_suggestions(game_list, genre_list, ROMM_URL),
        "ra_summary": ra_summary,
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
    parser = argparse.ArgumentParser(description="RomM Wrapped JSON Generator")
    parser.add_argument("--mode", choices=["monthly", "wrapped", "backfill"], default="monthly")
    parser.add_argument("--month", help="Target month in YYYY-MM format (default: previous calendar month)")
    parser.add_argument("--year", type=int, help="Target year for wrapped or backfill (default: current year)")
    args = parser.parse_args()

    if not ROMM_URL:
        raise SystemExit("Error: ROMM_URL environment variable is required (e.g. https://your-romm.example.com).")

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    notify_report: dict[str, Any] | None = None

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
        notify_report = report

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
        notify_report = wrapped

    update_manifest(DATA_DIR)
    print(f"Updated manifest: {DATA_DIR / 'manifest.json'}")

    if notify_report is not None:
        send_ntfy_notification(notify_report)


if __name__ == "__main__":
    main()
