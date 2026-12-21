#!/usr/bin/env bash
set -euo pipefail

# RomM Wrapped — Interactive Setup Script
# Walks through .env configuration, installs crontab entries, and optionally runs a backfill.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${SCRIPT_DIR}/.env"
PY_SCRIPT="${SCRIPT_DIR}/romm_wrapped.py"
LOG_FILE="${SCRIPT_DIR}/romm_wrapped.log"

if [[ ! -f "$PY_SCRIPT" ]]; then
  echo "Error: Could not find romm_wrapped.py in ${SCRIPT_DIR}" >&2
  exit 1
fi

echo "=== RomM Wrapped Setup ==="
echo "Directory: ${SCRIPT_DIR}"
echo

# 1. Check Python & venv / resolved python3 binary
if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 is required but not installed." >&2
  exit 1
fi

VENV_DIR=""
for candidate in "${SCRIPT_DIR}/.venv" "${SCRIPT_DIR}/venv" "${VIRTUAL_ENV:-}"; do
  if [[ -n "$candidate" && -x "${candidate}/bin/python3" ]]; then
    VENV_DIR="$candidate"
    break
  fi
done

if [[ -z "$VENV_DIR" ]]; then
  read -r -p "No virtual environment found. Create a .venv in ${SCRIPT_DIR}? [Y/n]: " create_venv
  if [[ ! "$create_venv" =~ ^[Nn]$ ]]; then
    VENV_DIR="${SCRIPT_DIR}/.venv"
    echo "Creating virtual environment at ${VENV_DIR}..."
    python3 -m venv "$VENV_DIR"
  fi
fi

if [[ -n "$VENV_DIR" ]]; then
  # shellcheck disable=SC1091
  source "${VENV_DIR}/bin/activate"
fi

PYTHON_BIN="$(which python3)"
echo "Using Python interpreter: ${PYTHON_BIN}"

if ! "$PYTHON_BIN" -c "import requests" >/dev/null 2>&1; then
  echo "Warning: Python package 'requests' is not installed in ${PYTHON_BIN}."
  read -r -p "Install 'requests' now using '${PYTHON_BIN} -m pip'? [y/N]: " install_req
  if [[ "$install_req" =~ ^[Yy]$ ]]; then
    if [[ -n "$VENV_DIR" ]]; then
      "$PYTHON_BIN" -m pip install requests
    else
      "$PYTHON_BIN" -m pip install --user requests
    fi
  else
    echo "Please install 'requests' for ${PYTHON_BIN} before running romm_wrapped.py."
  fi
fi

# 2. Load existing .env if present
if [[ -f "$ENV_FILE" ]]; then
  echo "Found existing ${ENV_FILE}. Loading current values as defaults."
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

prompt_var() {
  local var_name="$1"
  local prompt_text="$2"
  local is_secret="${3:-false}"
  local current_val="${!var_name:-}"
  local input_val=""

  if [[ -n "$current_val" ]]; then
    if [[ "$is_secret" == "true" ]]; then
      read -r -s -p "${prompt_text} [already set, press Enter to keep]: " input_val
      echo
    else
      read -r -p "${prompt_text} [${current_val}]: " input_val
    fi
    if [[ -n "$input_val" ]]; then
      printf -v "$var_name" '%s' "$input_val"
    fi
  else
    if [[ "$is_secret" == "true" ]]; then
      read -r -s -p "${prompt_text}: " input_val
      echo
    else
      read -r -p "${prompt_text}: " input_val
    fi
    printf -v "$var_name" '%s' "$input_val"
  fi
}

echo
echo "--- Environment Configuration ---"

# Required: ROMM_URL
while [[ -z "${ROMM_URL:-}" ]]; do
  prompt_var ROMM_URL "RomM URL (required, e.g. https://your-romm.example.com)"
  if [[ -z "${ROMM_URL:-}" ]]; then
    echo "ROMM_URL is required."
  fi
done
ROMM_URL="${ROMM_URL%/}"

# Required for monthly/backfill: ROMM_TOKEN
while [[ -z "${ROMM_TOKEN:-}" ]]; do
  prompt_var ROMM_TOKEN "RomM API Token (required)" true
  if [[ -z "${ROMM_TOKEN:-}" ]]; then
    echo "ROMM_TOKEN is required."
  fi
done

# Optional: ROMM_DATA_DIR
ROMM_DATA_DIR="${ROMM_DATA_DIR:-./data}"
prompt_var ROMM_DATA_DIR "Output data directory"

# Optional: IP classifications
prompt_var MOBILE_IPS "Optional comma-separated Mobile IPs (blank to skip)"
prompt_var DESKTOP_IPS "Optional comma-separated Desktop IPs (blank to skip)"

# Optional: RetroAchievements
echo
read -r -p "Enable optional RetroAchievements integration? [y/N]: " enable_ra
if [[ "$enable_ra" =~ ^[Yy]$ || -n "${RA_USER:-}" || -n "${RA_API_KEY:-}" ]]; then
  prompt_var RA_USER "RetroAchievements Username"
  prompt_var RA_API_KEY "RetroAchievements Web API Key" true
  RA_API_BASE="${RA_API_BASE:-https://retroachievements.org/API}"
  prompt_var RA_API_BASE "RetroAchievements API Base URL"
fi

prompt_bool() {
  local var_name="$1"
  local prompt_text="$2"
  local default_val="${3:-true}"
  local current_val="${!var_name:-$default_val}"
  local hint="[y/N]"
  local input_val=""

  case "${current_val,,}" in
    1|true|yes|on)
      current_val="true"
      hint="[Y/n]"
      ;;
    *)
      current_val="false"
      hint="[y/N]"
      ;;
  esac

  read -r -p "${prompt_text} ${hint}: " input_val
  if [[ -z "$input_val" ]]; then
    printf -v "$var_name" '%s' "$current_val"
  elif [[ "$input_val" =~ ^[Yy] ]]; then
    printf -v "$var_name" '%s' "true"
  else
    printf -v "$var_name" '%s' "false"
  fi
}

# Optional: ntfy notifications
echo
ntfy_configured_before="false"
ntfy_prompt_hint="y/N"
if [[ -n "${NTFY_URL:-}" || -n "${NTFY_TOPIC:-}" || "${NTFY_NOTIFY_MONTHLY:-}" == "true" || "${NTFY_NOTIFY_WRAPPED:-}" == "true" ]]; then
  ntfy_configured_before="true"
  ntfy_prompt_hint="Y/n"
fi
read -r -p "Enable optional ntfy notifications? [${ntfy_prompt_hint}]: " enable_ntfy
if [[ "$enable_ntfy" =~ ^[Yy]$ ]] || { [[ -z "$enable_ntfy" ]] && [[ "$ntfy_configured_before" == "true" ]]; }; then
  NTFY_URL="${NTFY_URL:-https://ntfy.sh}"
  prompt_var NTFY_URL "ntfy Server URL"
  NTFY_URL="${NTFY_URL%/}"
  prompt_var NTFY_TOPIC "ntfy Topic (e.g. romm-wrapped-alerts)"
  NTFY_TOPIC="${NTFY_TOPIC#/}"
  NTFY_TOPIC="${NTFY_TOPIC%/}"
  if [[ -z "${NTFY_TOPIC:-}" ]]; then
    echo "Warning: NTFY_TOPIC is blank; notifications will be skipped until it is set."
  fi
  prompt_var NTFY_TOKEN "Optional ntfy Access Token (blank if not required)" true
  prompt_var DASHBOARD_URL "Optional Dashboard Base URL for click links (blank to skip)"
  DASHBOARD_URL="${DASHBOARD_URL%/}"
  prompt_bool NTFY_NOTIFY_MONTHLY "Send ntfy notification for monthly reports?" "${NTFY_NOTIFY_MONTHLY:-true}"
  prompt_bool NTFY_NOTIFY_WRAPPED "Send ntfy notification for yearly wrapped reports?" "${NTFY_NOTIFY_WRAPPED:-true}"
elif [[ "$ntfy_configured_before" == "true" ]]; then
  NTFY_NOTIFY_MONTHLY="false"
  NTFY_NOTIFY_WRAPPED="false"
fi

# 3. Write .env file
{
  printf 'ROMM_URL="%s"
' "$ROMM_URL"
  printf 'ROMM_TOKEN="%s"
' "$ROMM_TOKEN"
  printf 'ROMM_DATA_DIR="%s"
' "$ROMM_DATA_DIR"
  [[ -n "${MOBILE_IPS:-}" ]] && printf 'MOBILE_IPS="%s"
' "$MOBILE_IPS"
  [[ -n "${DESKTOP_IPS:-}" ]] && printf 'DESKTOP_IPS="%s"
' "$DESKTOP_IPS"
  [[ -n "${RA_USER:-}" ]] && printf 'RA_USER="%s"
' "$RA_USER"
  [[ -n "${RA_API_KEY:-}" ]] && printf 'RA_API_KEY="%s"
' "$RA_API_KEY"
  [[ -n "${RA_API_BASE:-}" ]] && printf 'RA_API_BASE="%s"
' "$RA_API_BASE"
  [[ -n "${NTFY_URL:-}" ]] && printf 'NTFY_URL="%s"
' "$NTFY_URL"
  [[ -n "${NTFY_TOPIC:-}" ]] && printf 'NTFY_TOPIC="%s"
' "$NTFY_TOPIC"
  [[ -n "${NTFY_TOKEN:-}" ]] && printf 'NTFY_TOKEN="%s"
' "$NTFY_TOKEN"
  [[ -n "${DASHBOARD_URL:-}" ]] && printf 'DASHBOARD_URL="%s"
' "$DASHBOARD_URL"
  [[ -n "${NTFY_NOTIFY_MONTHLY:-}" ]] && printf 'NTFY_NOTIFY_MONTHLY="%s"
' "$NTFY_NOTIFY_MONTHLY"
  [[ -n "${NTFY_NOTIFY_WRAPPED:-}" ]] && printf 'NTFY_NOTIFY_WRAPPED="%s"
' "$NTFY_NOTIFY_WRAPPED"
} > "$ENV_FILE"

chmod 600 "$ENV_FILE"
echo
echo "Saved configuration to ${ENV_FILE} (chmod 600)."

# 4. Crontab setup
echo
read -r -p "Install/update crontab entries for automatic monthly & yearly runs? [Y/n]: " install_cron
if [[ ! "$install_cron" =~ ^[Nn]$ ]]; then
  if ! command -v crontab >/dev/null 2>&1; then
    echo "Warning: 'crontab' command not found. Skipping cron setup."
  else
    MONTHLY_CMD="0 3 1 * * /bin/bash -c 'set -a && source "${ENV_FILE}" && set +a && "${PYTHON_BIN}" "${PY_SCRIPT}" --mode monthly >> "${LOG_FILE}" 2>&1' # romm-wrapped-monthly"
    WRAPPED_CMD="15 3 1 1 * /bin/bash -c 'set -a && source "${ENV_FILE}" && set +a && "${PYTHON_BIN}" "${PY_SCRIPT}" --mode wrapped --year \$(date -d "yesterday" +\%Y) >> "${LOG_FILE}" 2>&1' # romm-wrapped-wrapped"

    existing_cron="$(crontab -l 2>/dev/null || true)"
    cleaned_cron="$(printf '%s
' "$existing_cron" | grep -v '# romm-wrapped-monthly' | grep -v '# romm-wrapped-wrapped' || true)"

    {
      [[ -n "$cleaned_cron" ]] && printf '%s
' "$cleaned_cron"
      printf '%s
' "$MONTHLY_CMD"
      printf '%s
' "$WRAPPED_CMD"
    } | crontab -

    echo "Installed crontab entries using ${PYTHON_BIN}:"
    echo "  - Monthly report: 3:00 AM on the 1st of every month"
    echo "  - Yearly wrapped: 3:15 AM on January 1st"
    echo "Logs will be written to: ${LOG_FILE}"
  fi
fi

# 5. Optional backfill
echo
read -r -p "Run a backfill now to generate reports for this year? [y/N]: " run_backfill
if [[ "$run_backfill" =~ ^[Yy]$ ]]; then
  default_year="$(date +%Y)"
  read -r -p "Target year for backfill [${default_year}]: " target_year
  target_year="${target_year:-$default_year}"

  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a

  echo "Running backfill for ${target_year}..."
  "$PYTHON_BIN" "$PY_SCRIPT" --mode backfill --year "$target_year"
  echo "Building wrapped summary for ${target_year}..."
  "$PYTHON_BIN" "$PY_SCRIPT" --mode wrapped --year "$target_year"
  echo "Backfill and wrapped summary complete!"
fi

echo
echo "Setup complete! You can now serve ${SCRIPT_DIR} over HTTP (e.g. '${PYTHON_BIN} -m http.server 8080')."
