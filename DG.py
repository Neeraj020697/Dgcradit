import time
import random
import subprocess
import socket
import difflib
import re
from urllib.parse import urlsplit
import platform
import shutil
import json
import sys
from datetime import datetime
from botasaurus.browser import Driver
import requests
import urllib3
from requests.adapters import HTTPAdapter

# Browser engine = Botasaurus (undetected Chrome). Imported lazily in main()
# so the API/proxy helpers can be imported without a browser install.

import csv
import os


def load_local_env(path=".env"):
    """Load simple KEY=value settings without overriding real OS variables."""
    if not os.path.isfile(path):
        return
    try:
        with open(path, encoding="utf-8") as env_file:
            for raw_line in env_file:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key:
                    os.environ.setdefault(key, value)
    except OSError as exc:
        print(f"[CONFIG] Could not read .env: {exc}")


# Local secrets/config belong in .env, which is intentionally git-ignored.
load_local_env()


# ═══════════════════════════════════════════════════
# FORCE IPv4
# ═══════════════════════════════════════════════════
class IPv4Adapter(HTTPAdapter):
    def send(self, *args, **kwargs):
        old = urllib3.util.connection.allowed_gai_family
        try:
            urllib3.util.connection.allowed_gai_family = lambda: socket.AF_INET
            result = super().send(*args, **kwargs)
        finally:
            urllib3.util.connection.allowed_gai_family = old
        return result

session = requests.Session()
session.mount("https://", IPv4Adapter())
session.mount("http://",  IPv4Adapter())


# ═══════════════════════════════════════════════════
# PLATFORM DETECTION  (macOS / Windows / Linux — same script chalta hai)
# ═══════════════════════════════════════════════════
PLATFORM = platform.system()   # "Windows" | "Darwin" | "Linux"


def detect_chrome_binary():
    """OS ke hisaab se Chrome/Chromium ka binary dhundo.
    Env var CHROME_BINARY sabse pehle check hota hai.
    Kuch na mile to None → Selenium Manager system default use karega."""
    env = os.environ.get("CHROME_BINARY", "").strip()
    if env and os.path.isfile(env):
        return env

    if PLATFORM == "Windows":
        candidates = [
            r"C:\Users\sachi\Downloads\chrome-win\chrome-win\chrome.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
            r"C:\Program Files\Chromium\Application\chrome.exe",
        ]
    elif PLATFORM == "Darwin":
        candidates = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            os.path.expanduser("~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        ]
    else:  # Linux / others
        candidates = [
            shutil.which("google-chrome"),
            shutil.which("google-chrome-stable"),
            shutil.which("chromium"),
            shutil.which("chromium-browser"),
            "/usr/bin/google-chrome",
            "/usr/bin/chromium",
        ]

    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return None


def detect_adb():
    """`adb` binary dhundo — pehle env/PATH, phir OS-specific SDK locations."""
    env = os.environ.get("ADB_PATH", "").strip()
    if env and os.path.isfile(env):
        return env

    found = shutil.which("adb")
    if found:
        return found

    if PLATFORM == "Windows":
        candidates = [
            os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"),
            r"C:\platform-tools\adb.exe",
        ]
    elif PLATFORM == "Darwin":
        candidates = [
            os.path.expanduser("~/Library/Android/sdk/platform-tools/adb"),
            "/opt/homebrew/bin/adb",
            "/usr/local/bin/adb",
        ]
    else:
        candidates = [
            os.path.expanduser("~/Android/Sdk/platform-tools/adb"),
            "/usr/bin/adb",
        ]

    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return "adb"  # last resort — PATH me hua to chalega, warna clear error dega


# ═══════════════════════════════════════════════════
# CONFIG
# ═══════════════════════════════════════════════════
CHROMIUM_PATH     = detect_chrome_binary()   # None ho sakta hai → Selenium Manager default
ADB               = detect_adb()
CLI_ARGS          = [arg.lower() for arg in sys.argv[1:]]


def print_usage() -> None:
    """Show the small, presentation-friendly command-line interface."""
    print("""Usage: python DG.py [--csv | --api] [adb | proxy] [--android | --desktop] [--once]

Data source:
  --csv     Read test records from lead.csv (default).
  --api     Read and update records through the configured standard API.

Network mode:
  adb       Use the connected Android device network.
  proxy     Use the configured proxy service (default).

Examples:
  python DG.py --csv adb
  python DG.py --csv proxy
  python DG.py --api adb
  python DG.py --api proxy

`--max-app` remains a separate registrations-app integration and cannot be
combined with --csv or --api.""")


def resolve_data_mode() -> str:
    """Select exactly one record source, with CSV as the safe default."""
    aliases = {
        "csv": "csv", "--csv": "csv",
        "api": "api", "--api": "api",
    }
    selected = [aliases[arg] for arg in CLI_ARGS if arg in aliases]
    if len(set(selected)) > 1:
        raise SystemExit("Use only one data mode: either '--csv' or '--api'.")

    mode = selected[0] if selected else os.environ.get("DATA_MODE", "csv").strip().lower()
    if mode not in {"csv", "api"}:
        raise SystemExit("DATA_MODE must be 'csv' or 'api'.")
    if ("--max-app" in CLI_ARGS or os.environ.get("MAX_APP_MODE", "").strip() == "1") and selected:
        raise SystemExit("--max-app is a separate API mode; do not combine it with --csv or --api.")
    return mode


if "--help" in CLI_ARGS or "-h" in CLI_ARGS:
    print_usage()
    raise SystemExit(0)


DATA_MODE = resolve_data_mode()

# Use `python DG.py --android` (or FORM_LAYOUT=android) for a mobile
# viewport and Android user agent. Desktop remains the default.
def resolve_form_layout() -> str:
    requested = [arg.lower() for arg in sys.argv[1:]
                 if arg.lower() in {"--android", "android", "--desktop", "desktop"}]
    if len(set(requested)) > 1:
        raise SystemExit("Use only one form layout: desktop or android.")
    if requested:
        return "android" if requested[0] in {"--android", "android"} else "desktop"
    layout = os.environ.get("FORM_LAYOUT", "desktop").strip().lower()
    if layout not in {"desktop", "android"}:
        raise SystemExit("FORM_LAYOUT must be 'desktop' or 'android'.")
    return layout


FORM_LAYOUT = resolve_form_layout()
IS_ANDROID_LAYOUT = FORM_LAYOUT == "android"
ANDROID_USER_AGENT = os.environ.get(
    "ANDROID_USER_AGENT",
    "Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36",
).strip()
BROWSER_WINDOW_SIZE = [412, 915] if IS_ANDROID_LAYOUT else [1050, 950]

# Target lead form — Mahindra Blazo i-TRK campaign.
# Har record ke saath API "Link" bhej sakta hai; na ho to yeh default use hoga.
FORM_URL          = os.environ.get("FORM_URL", os.environ.get("form url", "")).strip()

# API numbers may be E.164 (+919876543210), while most Indian lead forms
# accept only the 10-digit local number after their country picker.
PHONE_COUNTRY_CODE = re.sub(r"\D", "", os.environ.get("PHONE_COUNTRY_CODE", "91"))
PHONE_LOCAL_LENGTH = max(1, int(os.environ.get("PHONE_LOCAL_LENGTH", "10") or "10"))

# Mahindra Blazo form me city ki jagah City field use hoti hai.
API_BASE_URL      = os.environ.get("API_BASE_URL", "").strip()
API_TOKEN         = os.environ.get("API_TOKEN", "").strip()

API_HEADERS = {
    "x-api-token": API_TOKEN,
}

# ── Optional Max/App campaign API configuration ────────────────────────────
# These are deliberately environment variables: do not put a real API key in
# DG.py or commit it to a repository.  The API integration can be enabled only
# after the campaign schema and upload route have been supplied.
#
# PowerShell example:
#   $env:MAX_APP_API_KEY = "your-key"
#   $env:MAX_APP_CAMPAIGN_ID = "1234"   # optional reference only
MAX_APP_API_BASE        = os.environ.get("MAX_APP_API_BASE", "https://max.phx.co.in/app-api").rstrip("/")
MAX_APP_API_KEY         = os.environ.get("MAX_APP_API_KEY", "").strip()
MAX_APP_CAMPAIGN_ID     = os.environ.get("MAX_APP_CAMPAIGN_ID", "").strip()
MAX_APP_UPLOAD_URL      = os.environ.get("MAX_APP_UPLOAD_URL", "").strip()
MAX_APP_UPLOAD_FIELD    = os.environ.get("MAX_APP_UPLOAD_FIELD", "").strip()
MAX_APP_OUTPUT_MAP_JSON = os.environ.get("MAX_APP_OUTPUT_MAP_JSON", "").strip()
# Enable the documented registrations API explicitly.  Default remains local
# CSV testing, so a normal run cannot accidentally claim a live lead.
MAX_APP_MODE            = (
    os.environ.get("MAX_APP_MODE", "").strip() == "1" or "--max-app" in CLI_ARGS
)
OTP_NUMBER_ATTEMPTS     = max(
    1, int(os.environ.get("OTP_NUMBER_ATTEMPTS", "3").strip() or "3")
)
POST_OTP_NEXT_STEP_TIMEOUT = max(
    1, int(os.environ.get("POST_OTP_NEXT_STEP_TIMEOUT", "20").strip() or "20")
)
POST_OTP_SETTLE_SECONDS = max(
    0, int(os.environ.get("POST_OTP_SETTLE_SECONDS", "10").strip() or "10")
)
# Keep mobile/OTP input visibly sequential, but avoid a sluggish form flow.
MOBILE_OTP_KEY_DELAY_MIN = max(
    0.01, float(os.environ.get("MOBILE_OTP_KEY_DELAY_MIN", "0.03") or "0.03")
)
MOBILE_OTP_KEY_DELAY_MAX = max(
    MOBILE_OTP_KEY_DELAY_MIN,
    float(os.environ.get("MOBILE_OTP_KEY_DELAY_MAX", "0.06") or "0.06"),
)
RETRY_WITH_FRESH_OTP_NUMBER = "retry_with_fresh_otp_number"

# API routes from reg-app-api.html.  OTP_STATUS is a template: replace
# {rental_id} with the value returned by the OTP acquire response.
MAX_APP_CAMPAIGN_URL    = f"{MAX_APP_API_BASE}/campaign"
MAX_APP_CLAIM_URL       = f"{MAX_APP_API_BASE}/claim"
MAX_APP_OTP_ACQUIRE_URL = f"{MAX_APP_API_BASE}/otp/acquire"
MAX_APP_OTP_STATUS_URL  = f"{MAX_APP_API_BASE}/otp/{{rental_id}}"
MAX_APP_OTP_CANCEL_URL  = f"{MAX_APP_API_BASE}/otp/{{rental_id}}/cancel"
MAX_APP_COMPLETE_URL    = f"{MAX_APP_API_BASE}/complete"
MAX_APP_RELEASE_URL     = f"{MAX_APP_API_BASE}/release"

# Reference order for a single lead. OTP routes are optional and are used only
# when the campaign response says `provides.mobile_otp: true`.
MAX_APP_API_SEQUENCE = [
    ("campaign schema", "GET", MAX_APP_CAMPAIGN_URL),
    ("claim lead", "POST", MAX_APP_CLAIM_URL),
    ("acquire OTP number (optional)", "POST", MAX_APP_OTP_ACQUIRE_URL),
    ("poll OTP (optional)", "GET", MAX_APP_OTP_STATUS_URL),
    ("cancel OTP number (optional)", "POST", MAX_APP_OTP_CANCEL_URL),
    ("complete successful lead", "POST", MAX_APP_COMPLETE_URL),
    ("release failed/skipped lead", "POST", MAX_APP_RELEASE_URL),
]

MAX_APP_HEADERS = {
    "X-Api-Key": MAX_APP_API_KEY,
    "Content-Type": "application/json",
}


def max_app_request(method: str, url: str, payload: dict | None = None) -> dict:
    """Call the documented Registrations App API and return its JSON body."""
    if not MAX_APP_API_KEY:
        raise RuntimeError("MAX_APP_API_KEY is required when MAX_APP_MODE=1.")
    response = session.request(
        method, url, headers=MAX_APP_HEADERS,
        json=payload, timeout=20,
    )
    try:
        data = response.json()
    except ValueError:
        data = {"raw": response.text[:500]}
    if not response.ok:
        error = data.get("error", data) if isinstance(data, dict) else data
        raise RuntimeError(f"App API {method} {url} failed ({response.status_code}): {error}")
    if not isinstance(data, dict):
        raise RuntimeError(f"App API {method} {url} returned non-object JSON.")
    return data


def get_max_app_campaign() -> dict:
    campaign = max_app_request("GET", MAX_APP_CAMPAIGN_URL)
    details = campaign.get("campaign") or {}

    print("[APP API] RAW CAMPAIGN RESPONSE:")
    print(json.dumps(campaign, indent=2, ensure_ascii=False))
    print(f"[APP API] Campaign ID: {details.get('id', '?')}")
    print(f"[APP API] Campaign Name: {details.get('name', '?')}")

    url_like_fields = []

    def find_url_like_fields(value, path="$"):
        """Collect URL/link/form-named fields from arbitrary JSON nesting."""
        if isinstance(value, dict):
            for key, item in value.items():
                item_path = f"{path}.{key}"
                key_name = str(key).lower()
                is_url_like_key = any(term in key_name for term in ("url", "link", "form"))
                is_http_url = isinstance(item, str) and re.match(r"^https?://", item.strip(), re.I)
                if is_url_like_key or is_http_url:
                    url_like_fields.append((item_path, item))
                find_url_like_fields(item, item_path)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                find_url_like_fields(item, f"{path}[{index}]")

    find_url_like_fields(campaign)
    if url_like_fields:
        print("[APP API] URL-LIKE FIELDS:")
        for key_path, value in url_like_fields:
            print(f"  {key_path}: {value}")
    else:
        print("[APP API] NO CAMPAIGN URL FIELD FOUND IN /campaign RESPONSE")

    print(f"[APP API] Campaign loaded: {details.get('id', '?')} | {details.get('name', '?')}")
    return campaign


def claim_max_app_lead(ip: str) -> dict | None:
    ua = ANDROID_USER_AGENT if IS_ANDROID_LAYOUT else ""
    claimed = max_app_request("POST", MAX_APP_CLAIM_URL, {
        "ip": ip,
        "ua": ua,
        "is_desktop": not IS_ANDROID_LAYOUT,
    })
    status = str(claimed.get("status") or "").lower()
    if status == "leased":
        return claimed
    if status == "empty":
        print("[APP API] No leads available in this campaign.")
        return None
    if status == "blocked":
        code = str(claimed.get("code") or "").lower()
        if code == "unique_ip":
            # This IP has already been used for the campaign. No lead was
            # leased, so rotate/retry rather than terminating the script.
            print("[APP API] Current IP is already used; rotating IP and retrying.")
            return {"__ip_blocked__": True}
        raise RuntimeError(f"Claim blocked: {claimed.get('code') or claimed.get('reason') or claimed}")
    raise RuntimeError(f"Unexpected claim response: {claimed}")


def acquire_max_app_otp() -> dict:
    rental = max_app_request("POST", MAX_APP_OTP_ACQUIRE_URL)
    if not rental.get("rental_id") or not rental.get("number"):
        raise RuntimeError(f"OTP acquire returned incomplete data: {rental}")
    print("[APP API] OTP mobile number leased.")
    return rental


def acquire_different_max_app_otp(previous_phone: str, used_numbers=None, attempts=3) -> dict:
    """Acquire a number not used by any earlier attempt for this lead."""
    used_numbers = set(used_numbers or [])
    previous_digits = re.sub(r"\D", "", str(previous_phone or ""))
    if previous_digits:
        used_numbers.add(previous_digits)
    for attempt in range(1, attempts + 1):
        rental = acquire_max_app_otp()
        _, local_phone = split_phone_number(rental.get("number", ""))
        if local_phone and local_phone not in used_numbers:
            print("[APP API] A different OTP number was leased.")
            return rental
        print(f"[APP API] Previously used OTP number returned ({attempt}/{attempts}); releasing it.")
        cancel_max_app_otp(rental)
    raise RuntimeError("OTP API kept returning the same number; no fresh number was available.")


def cancel_max_app_otp(rental: dict):
    """Release an unused OTP number once; safe to call from every failure path."""
    if not rental or rental.get("_cancelled"):
        return
    rental_id = str(rental.get("rental_id") or "").strip()
    if not rental_id:
        return
    max_app_request("POST", MAX_APP_OTP_CANCEL_URL.format(rental_id=rental_id))
    rental["_cancelled"] = True
    print("[APP API] Unused OTP number released.")


def poll_max_app_otp(rental: dict, timeout=120) -> str | None:
    """Poll the documented OTP endpoint only after the site displays its OTP UI."""
    deadline = time.time() + timeout
    rental_id = str(rental.get("rental_id") or "").strip()
    url = MAX_APP_OTP_STATUS_URL.format(rental_id=rental_id)
    while time.time() < deadline:
        data = max_app_request("GET", url)
        otp = str(data.get("otp") or "").strip()
        if re.fullmatch(r"\d{4,8}", otp):
            print("[APP API] OTP received.")
            return otp
        time.sleep(3)
    print("[APP API] OTP not received within 2 minutes; releasing number.")
    rental["_timed_out"] = True
    cancel_max_app_otp(rental)
    return None


def max_app_record_from_claim(claim: dict, otp_rental: dict | None = None) -> dict:
    """Flatten claim fields into the record format used by the form helpers."""
    raw = {str(item.get("key")): item.get("value", "")
           for item in claim.get("fields", []) if isinstance(item, dict) and item.get("key")}
    gmail = claim.get("gmail") or {}
    if gmail.get("email"):
        raw["email"] = gmail["email"]
    if otp_rental:
        raw["phone"] = otp_rental["number"]
    raw["row_id"] = claim.get("lease_id")
    record = normalize_record(raw)
    record["_lease_id"] = claim.get("lease_id")
    record["_claim_fields"] = raw
    return record


def max_app_output_values(campaign: dict, record: dict) -> dict:
    """Build /complete values from configured map, claim data, and known aliases."""
    configured = {}
    if MAX_APP_OUTPUT_MAP_JSON:
        try:
            configured = json.loads(MAX_APP_OUTPUT_MAP_JSON)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"MAX_APP_OUTPUT_MAP_JSON is not valid JSON: {exc}") from exc
    aliases = {
        "mobile_number": "phone", "mobile_no": "phone", "mobile": "phone", "phone": "phone",
        "full_name": "fullName", "name": "fullName", "email": "email",
        "pan": "pan", "loan_amount": "loan_amount", "company_name": "company_name",
        "alternate_mobile": "alternate_mobile", "monthly_income": "monthly_income",
        "pincode": "pincode", "city": "city",
    }
    claim_fields = record.get("_claim_fields", {})
    values = {}
    for field in campaign.get("output_fields", []):
        key = str(field.get("key") or "")
        if not key:
            continue
        source = configured.get(key, aliases.get(key, key))
        value = record.get(source, claim_fields.get(key, ""))
        if value is not None and str(value).strip() != "":
            # Forms use the local 10-digit mobile number, but Max requires
            # mobile_number in international form. Country code is always 91
            # for this campaign unless PHONE_COUNTRY_CODE is configured.
            if key.lower() == "mobile_number":
                local_number = re.sub(r"\D", "", str(value))
                country_code = record.get("phone_country_code") or PHONE_COUNTRY_CODE or "91"
                values[key] = f"{country_code}{local_number}"
            else:
                values[key] = str(value).strip()
    return values


def complete_max_app_lead(campaign: dict, record: dict, otp_rental: dict | None) -> bool:
    payload = {
        "lease_id": record.get("_lease_id"),
        "output_values": max_app_output_values(campaign, record),
        "is_desktop": not IS_ANDROID_LAYOUT,
    }
    if otp_rental:
        payload["otp_number"] = otp_rental.get("number")
    result = max_app_request("POST", MAX_APP_COMPLETE_URL, payload)
    return result.get("ok") is True


def release_max_app_lead(record: dict, bad=False):
    if record.get("_lead_released"):
        return
    lease_id = record.get("_lease_id")
    if not lease_id:
        return
    result = max_app_request("POST", MAX_APP_RELEASE_URL, {
        "lease_id": lease_id, "bad": bool(bad),
    })
    if result.get("ok") is not True:
        raise RuntimeError(f"Release was not acknowledged: {result}")
    record["_lead_released"] = True

# ── IP ROTATION MODE ────────────────────────────────────────────────
#   "proxy" → rotate IP by pulling a fresh mobile proxy from the proxy
#             service (get-proxy.asp); set it on the browser; reset after use.
#   "adb"   → rotate the phone's own IP via ADB airplane-mode toggle.
# Run modes (default proxy):
#   python DG.py          -> proxy mode
#   python DG.py proxy    -> proxy mode explicitly
#   python DG.py adb      -> ADB airplane-mode rotation
# `--proxy` and `--adb` are also accepted.
def resolve_ip_mode() -> str:
    """Choose IP mode from one optional CLI flag, keeping proxy as default."""
    requested_modes = {
        "adb": "adb",
        "--adb": "adb",
        "proxy": "proxy",
        "--proxy": "proxy",
    }
    selected = [requested_modes[arg.lower()] for arg in sys.argv[1:]
                if arg.lower() in requested_modes]

    if len(set(selected)) > 1:
        raise SystemExit("Use only one IP mode: either 'adb' or 'proxy'.")

    # Environment value is useful for scheduled runs; CLI has priority.
    mode = selected[0] if selected else os.environ.get("IP_MODE", "proxy").strip().lower()
    if mode not in {"proxy", "adb"}:
        raise SystemExit("IP_MODE must be 'proxy' or 'adb'.")
    return mode


IP_MODE           = resolve_ip_mode()

# Old direct authenticated proxy disabled/removed. Fresh proxy lease API is used.
DIRECT_PROXY_URL  = ""

# ── PROXY SERVICE (only used when IP_MODE == "proxy") ───────────────
#   ⚠ SET THIS to your real proxy endpoint (you gave get-proxy.asp).
#   The service handles proxy uniqueness itself ("unique within last 3 min").
#   systemToken = this system's API_TOKEN (reused).
PROXY_API_URL     = "https://auto.phx.co.in/api/proxy/lease"
PROXY_API_TOKEN   = "7c515179cc126ae288d6095f3215c3dec099456961adcbfe"
PROXY_CLIENT      = "blazo"
PROXY_COUNTRY     = "IN"
# Browser proxy scheme for socketIP:socketPort. "http" or "socks5".
# (No username/password for now — auth is skipped.)
PROXY_SCHEME      = os.environ.get("PROXY_SCHEME", "http").strip().lower()

AIRPLANE_ON_WAIT  = 3
AIRPLANE_OFF_WAIT = 5
MAX_IP_ATTEMPTS   = 5

CURRENT_IP        = None
TEST_FORM_URL     = None
TEST_RECORDS      = None
TEST_RECORD_INDEX = 0
SUCCESS_OUTPUT_DIR = "success_submissions"
SUBMISSION_ATTEMPT_DIR = "submission_attempts"
USED_PROXY_IPS    = set()

# Test mode — ek hi cycle chala ke exit ho jao (proxy → lead → fill → reset).
# Enable: `python foster.py --once`  ya  `RUN_ONCE=1 python foster.py`
RUN_ONCE          = os.environ.get("RUN_ONCE", "").strip() == "1" or "--once" in sys.argv

# `--csv` local lead.csv use karta hai; `--api` standard records API se
# records fetch/status update karta hai. CSV is intentionally the default.
TEST_CSV_MODE      = DATA_MODE == "csv"
TEST_CSV_PATH      = "lead.csv"

# Images + videos block karo taaki slow proxy pe page jaldi load ho.
# Disable karna ho to: BLOCK_MEDIA=0
BLOCK_MEDIA       = os.environ.get("BLOCK_MEDIA", "1").strip() != "0"

# block_urls() ke liye patterns — video / audio / fonts / 360° pano tiles /
# analytics. reCAPTCHA (google.com/recaptcha), jQuery/SweetAlert CDN aur
# submit.php AJAX ko NAHI block karte (warna form toot jaayega).
BLOCK_URL_PATTERNS = [
    # video / audio
    "*.mp4", "*.webm", "*.m4v", "*.mov", "*.avi", "*.mkv",
    "*.mp3", "*.ogg", "*.wav",
    # web fonts (form ko chahiye nahi)
    "*.woff", "*.woff2", "*.ttf", "*.otf", "*.eot",
    # 360° interior viewer (krpano) — bahut saari tiles
    "*interior360*", "*krpano*", "*/pano*",
    # analytics / tag managers (recaptcha ko affect nahi karte)
    "*google-analytics.com*", "*googletagmanager.com*",
    "*doubleclick.net*", "*facebook.net*", "*hotjar*",
]

# Android-specific selectors supplied for the mobile layout. Keep both the
# original XPath and its CSS equivalent because the current form helper polls
# CSS selectors with document.querySelector.
ANDROID_SELECTOR_PROFILE = {
    "mobile_input_xpath": "//input[@placeholder='Enter Mobile Number' and @type='tel']",
    "mobile_input_css": "input[placeholder='Enter Mobile Number'][type='tel']",
    "next_cta_xpath": "//span[normalize-space()='Get Your Loan Now']",
    "otp_input_xpaths": [
        "//input[@id='otp-input-0']", "//input[@id='otp-input-1']",
        "//input[@id='otp-input-2']", "//input[@id='otp-input-3']",
        "//input[@id='otp-input-4']", "//input[@id='otp-input-5']",
    ],
    "otp_input_css": [
        "#otp-input-0", "#otp-input-1", "#otp-input-2",
        "#otp-input-3", "#otp-input-4", "#otp-input-5",
    ],
    "pan_input_xpath": "//input[@placeholder='ABCDE1234F']",
    "pan_input_css": "input[placeholder='ABCDE1234F']",
    "loan_amount_xpath": "//input[@placeholder='Enter loan amount']",
    "loan_amount_css": "input[placeholder='Enter loan amount']",
    "email_input_xpath": "//input[@placeholder='joe\\@gmail.com']",
    "email_input_css": "input[placeholder='joe@gmail.com']",
    "company_input_xpath": "//input[@placeholder='ABC Pvt Ltd']",
    "company_input_css": "input[placeholder='ABC Pvt Ltd']",
    "alternate_mobile_xpath": "//input[@placeholder='9876543211' and @type='tel']",
    "alternate_mobile_css": "input[placeholder='9876543211'][type='tel']",
    "employment_select_xpath": "//select[option[normalize-space()='Select Employment Type']]",
    "employment_select_css": "select:has(option[value='Salaried'])",
    "employment_salaried_xpath": "//select[option[normalize-space()='Select Employment Type']]//option[@value='Salaried']",
    "employment_salaried_css": "option[value='Salaried']",
    # Calendar day buttons in the Android date-picker.  Keep each XPath
    # explicit: this avoids selecting other numbered buttons elsewhere on
    # the page (for example an OTP keypad or a pagination control).
    "calendar_day_xpaths": [
        f"//button[normalize-space()='{day}']" for day in range(1, 32)
    ],
    "monthly_income_xpath": "//input[@placeholder='Enter monthly income']",
    "salary_bank_xpath": "//button[@type='button' and normalize-space()='Bank']",
    "pincode_xpath": "//input[@placeholder='Enter pincode']",
    "pincode_css": "input[placeholder='Enter pincode']",
    "agreement_xpath": "//input[@id='agreement']",
    "agreement_css": "input#agreement",
    "check_eligibility_xpath": (
        "//button[@name='primary-cta' and "
        ".//span[normalize-space()='Check Eligibility']]"
    ),
}


def selector_for_layout(android_key: str, desktop_fallback: str) -> str:
    """Use Android-specific DOM selectors only in Android layout mode."""
    return ANDROID_SELECTOR_PROFILE[android_key] if IS_ANDROID_LAYOUT else desktop_fallback


# ═══════════════════════════════════════════════════
# HUMAN-LIKE HELPERS
# ═══════════════════════════════════════════════════
#   Botasaurus khud human-like typing/mouse karta hai (enable_human_mode),
#   isliye per-char human_type ki zaroorat nahi. Sirf random pauses rakhte hain.
def human_pause(min_sec=0.3, max_sec=0.7):
    time.sleep(random.uniform(min_sec, max_sec))


# ═══════════════════════════════════════════════════
# FRESH SESSION HELPER
# ═══════════════════════════════════════════════════
def make_fresh_session():
    """IP change ke baad fresh connection pool."""
    s = requests.Session()
    s.mount("https://", IPv4Adapter())
    s.mount("http://",  IPv4Adapter())
    return s


def save_to_csv(record, status, ip):
    file_name = "results.csv"

    file_exists = os.path.exists(file_name)

    with open(file_name, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)

        if not file_exists:
            writer.writerow([
                "Full Name",
                "Email",
                "Phone",
                "City",
                "Status",
                "IP"
            ])

        writer.writerow([
            record.get("fullName", ""),
            record.get("email", ""),
            record.get("phone", ""),
            record.get("city", ""),
            status,
            ip
        ])


def capture_submission_snapshot(driver, record):
    """Submit click se just pehle filled form ka screenshot lo."""
    os.makedirs(SUBMISSION_ATTEMPT_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    row_id = str(record.get("row_id") or "no-row-id")
    image_name = f"lead_{row_id}_{stamp}.png"
    image_path = os.path.join(SUBMISSION_ATTEMPT_DIR, image_name)
    try:
        driver.save_screenshot(image_path)
        record["_submission_screenshot"] = image_name
        print(f"[PROOF] Filled form screenshot saved before Submit: {image_path}")
    except Exception as e:
        print(f"[PROOF] Pre-submit screenshot save failed: {e}")


def capture_validation_snapshot(driver, record):
    """Submit ke baad visible validation error ka screenshot save karo."""
    os.makedirs(SUBMISSION_ATTEMPT_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    row_id = str(record.get("row_id") or "no-row-id")
    path = os.path.join(SUBMISSION_ATTEMPT_DIR, f"lead_{row_id}_{stamp}_validation_error.png")
    try:
        driver.save_screenshot(path)
        print(f"[PROOF] Validation-error screenshot saved: {path}")
    except Exception as e:
        print(f"[PROOF] Validation-error screenshot failed: {e}")


def capture_stage_snapshot(driver, record, stage):
    """Save a labelled proof screenshot without changing the submission flow."""
    os.makedirs(SUBMISSION_ATTEMPT_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    row_id = re.sub(r"[^A-Za-z0-9_-]+", "_", str(record.get("row_id") or "no-row-id"))
    safe_stage = re.sub(r"[^A-Za-z0-9_-]+", "_", stage)
    path = os.path.join(SUBMISSION_ATTEMPT_DIR, f"lead_{row_id}_{stamp}_{safe_stage}.png")
    try:
        driver.save_screenshot(path)
        print(f"[PROOF] {stage} screenshot saved: {path}")
        return path
    except Exception as e:
        print(f"[PROOF] {stage} screenshot failed: {e}")
        return ""


def save_success_proof(record, ip):
    """Successful submission ki details aur pre-submit screenshot ka link save karo."""
    os.makedirs(SUCCESS_OUTPUT_DIR, exist_ok=True)
    submitted_at = datetime.now()
    image_name = record.get("_submission_screenshot", "")
    if image_name:
        attempt_path = os.path.join(SUBMISSION_ATTEMPT_DIR, image_name)
        success_path = os.path.join(SUCCESS_OUTPUT_DIR, image_name)
        try:
            if os.path.exists(attempt_path):
                os.replace(attempt_path, success_path)
                print(f"[PROOF] Pre-submit screenshot moved to: {success_path}")
        except Exception as e:
            print(f"[PROOF] Screenshot move failed: {e}")

    log_path = os.path.join(SUCCESS_OUTPUT_DIR, "successful_leads.csv")
    file_exists = os.path.exists(log_path)
    with open(log_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not file_exists:
            writer.writerow([
                "Submitted At", "Row ID", "Full Name", "Email", "Phone",
                "City", "Product", "IP", "Screenshot"
            ])
        writer.writerow([
            submitted_at.strftime("%Y-%m-%d %H:%M:%S"),
            record.get("row_id", ""), record.get("fullName", ""),
            record.get("email", ""), record.get("phone", ""),
            record.get("city", ""), record.get("product", ""), ip, image_name,
        ])
    print(f"[PROOF] Lead data saved: {log_path}")


def clear_browser_session_data(driver):
    """Clear cookies and web storage before closing a browser instance."""
    try:
        driver.delete_cookies_and_local_storage()
        print("[BROWSER] Cookies and local/session storage cleared.")
    except Exception as e:
        print(f"[BROWSER] Session cleanup failed: {e}")


# ═══════════════════════════════════════════════════
# API HELPERS
# ═══════════════════════════════════════════════════
def get_next_record():
    """
    Lead fetch. Return values:
      • record dict                         → lead mila
      • {"__rate_limited__": <seconds>}     → system rate limit hit (429);
                                              caller ko proxy release kar ke
                                              itne seconds wait karna chahiye.
    Empty/error par andar hi 3s retry.
    """
    global TEST_RECORDS, TEST_RECORD_INDEX

    if TEST_CSV_MODE:
        try:
            # CSV sirf pehli baar load hoti hai. Har call par next row return
            # hoti hai, so same lead repeat nahi hoti.
            if TEST_RECORDS is None:
                with open(TEST_CSV_PATH, newline="", encoding="utf-8-sig") as f:
                    TEST_RECORDS = list(csv.DictReader(f))
                TEST_RECORD_INDEX = 0
                print(f"[TEST] Loaded {len(TEST_RECORDS)} lead(s) from {TEST_CSV_PATH}")

            if TEST_RECORD_INDEX >= len(TEST_RECORDS):
                print(f"[TEST] All {len(TEST_RECORDS)} CSV lead(s) processed.")
                return None

            TEST_RECORD_INDEX += 1
            record = dict(TEST_RECORDS[TEST_RECORD_INDEX - 1])
            record["row_id"] = record.get("row_id") or f"test-{TEST_RECORD_INDEX:03d}"
            record["_test_csv"] = True
            print(
                f"[TEST] Local CSV lead {TEST_RECORD_INDEX}/{len(TEST_RECORDS)} loaded: "
                f"{record}"
            )
            return record
        except Exception as e:
            print(f"[TEST] {TEST_CSV_PATH} read error: {e}")
            return None

    while True:
        try:
            r = session.get(
                f"{API_BASE_URL}/run",
                headers=API_HEADERS,
                timeout=8
            )

            # Rate limit → back off (proxy waste na ho isliye caller ko wapas do)
            if r.status_code == 429:
                wait = 30
                try:
                    wait = int(r.json().get("retry_after_seconds") or 30)
                except Exception:
                    pass
                wait = max(5, min(wait, 900))
                print(f"[API] Rate limit hit — {wait}s wait (proxy release)...")
                return {"__rate_limited__": wait}

            r.raise_for_status()
            data = r.json()

            if data:
                print(f"[API] Row fetched: {data}")
                return data

            print("[API] Empty response — 3 sec baad retry...")

        except Exception as e:
            print(f"[API] get_next_record error: {e} — 3 sec baad retry...")

        time.sleep(3)


def update_api_status(row_id: int, status: str):
    if TEST_CSV_MODE:
        print(f"[TEST] API status update skipped: row_id={row_id}, status={status}")
        return
    payload = {
        "row_id": row_id,
        "status": status,
    }
    # Proxy exit IP (jis IP se form actually bhara gaya) — panel isko record
    # karega. API call system ke apne IP se jaati hai (proxy se nahi), isliye
    # proxy IP body me bhejna zaroori hai.
    if CURRENT_IP:
        payload["ip"] = CURRENT_IP
    print(f"[API] Submitting result: {payload}")

    # Fresh session — IP change ke baad purana connection reset ho jaata hai
    fresh_session = make_fresh_session()

    for attempt in range(1, 4):  # 3 retries
        try:
            r = fresh_session.post(
                f"{API_BASE_URL}/run",
                json=payload,
                headers={**API_HEADERS, "Content-Type": "application/json"},
                timeout=8
            )
            r.raise_for_status()
            print(f"[API] Result submitted → {r.status_code} | Response: {r.text}")
            return
        except requests.exceptions.ConnectionError as e:
            print(f"[API] CONNECTION ERROR (attempt {attempt}/3): {e}")
            time.sleep(1)
        except requests.exceptions.Timeout:
            print(f"[API] TIMEOUT (attempt {attempt}/3)")
            time.sleep(1)
        except requests.exceptions.HTTPError as e:
            print(f"[API] HTTP ERROR: {e.response.status_code} | Response: {e.response.text}")
            return
        except Exception as e:
            print(f"[API] update_api_status error: {e}")
            return

    print("[API] 3 attempts ke baad bhi POST fail — status save nahi hua!")


# ═══════════════════════════════════════════════════
# PROXY SERVICE (IP_MODE == "proxy")
# ═══════════════════════════════════════════════════
def get_proxy():
    """
    Ek unique proxy le aao proxy service se.
    Success → proxy dict return, warna None.
    Service khud uniqueness handle karti hai (last 3 min me unique).
    """
    # Direct proxy mode: supplied proxy se actual exit IPv4 verify karo. Isme
    # API-based temporary-proxy service call nahi hoti.
    if DIRECT_PROXY_URL:
        try:
            parsed = urlsplit(DIRECT_PROXY_URL)
            safe_host = f"{parsed.hostname}:{parsed.port or ''}".rstrip(":")
            response = session.get(
                "https://api.ipify.org?format=json",
                proxies={"http": DIRECT_PROXY_URL, "https": DIRECT_PROXY_URL},
                timeout=20,
            )
            response.raise_for_status()
            exit_ip = str(response.json().get("ip") or "").strip()
            if not exit_ip:
                raise RuntimeError("proxy response mein public IP nahi mili")
            if exit_ip in USED_PROXY_IPS:
                print(f"[PROXY] Duplicate exit IP {exit_ip} from {safe_host}; unique IP nahi mili.")
                return None
            USED_PROXY_IPS.add(exit_ip)
            print(f"[PROXY] Direct proxy verified: {safe_host} | exit={exit_ip}")
            return {"proxy_url": DIRECT_PROXY_URL, "ipaddress": exit_ip, "direct": True}
        except Exception as e:
            print(f"[PROXY] Direct proxy verify error: {e}")
            return None

    try:
        r = session.get(
            PROXY_API_URL,
            headers={"x-api-token": PROXY_API_TOKEN},
            params={"client": PROXY_CLIENT, "country": PROXY_COUNTRY},
            timeout=20,
        )
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        print(f"[PROXY] get_proxy error: {e}")
        return None

    p = data.get("data") if isinstance(data, dict) else None
    if not isinstance(p, dict) and isinstance(data, dict):
        p = data.get("proxy") or data
    if isinstance(p, dict) and p.get("socketIP") and p.get("socketPort"):
        proxy_url = f"http://{p.get('socketIP')}:{p.get('socketPort')}"
        try:
            # Document ke hisaab se ipaddress stale ho sakta hai; live exit
            # IP hamesha claimed proxy ke through check karte hain.
            live = session.get(
                "https://api.ipify.org?format=json",
                proxies={"http": proxy_url, "https": proxy_url},
                timeout=20,
            )
            live.raise_for_status()
            p["live_ipaddress"] = str(live.json().get("ip") or "").strip()
        except Exception as e:
            print(f"[PROXY] Lease mila, but live exit-IP verify fail: {e}")
            reset_proxy(p)
            return None
        if not p.get("live_ipaddress"):
            print("[PROXY] Lease mila, but live exit-IP empty; release kar raha hoon.")
            reset_proxy(p)
            return None
        print(
            f"[PROXY] Got #{p.get('proxyId')} "
            f"{p.get('socketIP')}:{p.get('socketPort')} "
            f"exit={p.get('live_ipaddress')} | {p.get('city')}, {p.get('state')} | ISP={p.get('isp')}"
        )
        return p

    print(f"[PROXY] No proxy: {data.get('message') if isinstance(data, dict) else data}")
    return None


def reset_proxy(proxy_or_id):
    """Release a proxy lease, including the lease token required by the API."""
    proxy = proxy_or_id if isinstance(proxy_or_id, dict) else {}
    proxy_id = proxy.get("proxyId") if proxy else proxy_or_id
    if not proxy_id:
        return
    lease_token = str(proxy.get("leaseToken") or proxy.get("lease_token") or "").strip()
    if not lease_token and isinstance(proxy, dict):
        print(f"[PROXY] Reset #{proxy_id} skipped: leaseToken missing from lease response.")
        return
    try:
        params = {"reset": 1, "proxyId": proxy_id, "client": PROXY_CLIENT}
        if lease_token:
            params["leaseToken"] = lease_token
        r = session.get(
            PROXY_API_URL,
            headers={"x-api-token": PROXY_API_TOKEN},
            params=params,
            timeout=15,
        )
        print(f"[PROXY] Reset #{proxy_id} → {r.status_code}: {r.text[:150]}")
    except Exception as e:
        print(f"[PROXY] reset_proxy error: {e}")


# ═══════════════════════════════════════════════════
# RECORD NORMALISER
# ═══════════════════════════════════════════════════
def split_phone_number(value, country_code="", local_length=PHONE_LOCAL_LENGTH):
    """Return (country_code, local_number) without altering normal local numbers."""
    raw = str(value or "").strip()
    digits = re.sub(r"\D", "", raw)
    configured_code = re.sub(r"\D", "", str(country_code or ""))
    has_international_prefix = raw.startswith("+") or digits.startswith("00")

    if digits.startswith("00"):
        digits = digits[2:]

    # An API country-code column is authoritative. Otherwise, remove the
    # configured code only when there are more than local_length digits.
    code = configured_code or PHONE_COUNTRY_CODE
    if code and len(digits) > local_length and digits.startswith(code):
        return code, digits[len(code):]
    if has_international_prefix and len(digits) > local_length:
        # Unknown international prefix: keep the input's expected local part.
        return configured_code, digits[-local_length:]
    return configured_code, digits


def normalize_record(raw: dict) -> dict:
    """
    API alag-alag campaigns ke liye alag keys bhejta hai
    (e.g. name/mobile/product ya fullName/phone/model).
    Yahan sab ko form-friendly keys me map karte hain.
    """
    # Case-insensitive lookup — API kabhi 'Dealer'/'Name' (capital) bhejta hai.
    def normalise_key(key):
        return re.sub(r"[^a-z0-9]", "", str(key).lower())

    lower_map = {normalise_key(k): v for k, v in raw.items()}

    def pick(*keys):
        for k in keys:
            v = lower_map.get(normalise_key(k))
            if v is not None and str(v).strip() != "":
                return str(v).strip()
        return ""

    full_name = pick("fullName", "full_name", "name")
    if not full_name:
        fn = pick("firstName", "first_name")
        ln = pick("lastName", "last_name")
        full_name = (fn + " " + ln).strip()

    raw["fullName"] = full_name
    raw["email"]    = pick("email", "email_id", "email id", "gmail")
    raw_phone = pick(
        "phone", "mobile", "mobile_no", "mobile no", "mobile_number", "number"
    )
    api_country_code = pick(
        "country_code", "country code", "dial_code", "dial code",
        "phone_country_code", "mobile_country_code",
    )
    phone_country_code, local_phone = split_phone_number(raw_phone, api_country_code)
    raw["phone_raw"] = raw_phone
    raw["phone_country_code"] = phone_country_code
    raw["phone"] = local_phone
    raw["pan"]      = pick(
        "pan", "pan_number", "pan number", "pan_no", "pan no", "panno",
        "panNo", "pan_card", "pan card", "pan_card_no", "pan card no",
        "pan_card_number", "pan card number",
    )
    raw["loan_amount"] = pick("loan_amount", "loan amount", "amount")
    raw["company_name"] = pick("company_name", "company name", "company")
    raw["alternate_mobile"] = pick(
        "alternate_mobile", "alternate mobile", "alternate mobile number", "alt_mobile"
    )
    raw["employment_type"] = pick("employment_type", "employment type", "employment")
    raw["monthly_income"] = pick(
        "monthly_income", "monthly income", "monthly_salary", "monthly salary",
        "montly_salary", "montly salary", "income",
    )
    raw["pincode"] = pick("pincode", "pin code", "postal_code", "postal code")
    raw["date_of_birth"] = pick("date_of_birth", "date of birth", "dob")
    raw["address"] = pick("address", "adress")
    raw["city"]     = pick("city", "town")
    raw["product"]  = pick("product", "model", "vehicle", "vehicle_model")
    return raw


def get_form_url(record: dict) -> str:
    """Use the API URL first; in local mode, ask once for a test URL."""
    global TEST_FORM_URL

    url = (record.get("Link", "") or "").strip() or FORM_URL
    if url:
        return url

    if not TEST_CSV_MODE:
        return ""

    if TEST_FORM_URL is None:
        entered = input("[TEST] Paste the form URL to test: ").strip()
        parsed = urlsplit(entered)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            print("[TEST] Valid http:// or https:// URL required.")
            TEST_FORM_URL = ""
        else:
            TEST_FORM_URL = entered

    return TEST_FORM_URL


# ═══════════════════════════════════════════════════
# IP MANAGER
# ═══════════════════════════════════════════════════
def get_ip() -> str | None:
    """Sirf IPv4 fetch karo."""
    try:
        resp = session.get("https://api.ipify.org?format=json", timeout=10)
        ip = resp.json().get("ip", "").strip()
        if ip and ":" not in ip:
            return ip
        print(f"[IP] IPv6 mili ({ip}) — ignore kar raha hun")
        return None
    except Exception as e:
        # print(f"[IP] get_ip error: {e}")
        return None


def force_airplane_off():
    """Airplane mode forcefully OFF karo."""
    print("  [ADB] Force airplane OFF...")
    try:
        result = subprocess.run(
            [ADB, "shell", "cmd", "connectivity", "airplane-mode", "disable"],
            timeout=10
            , capture_output=True, text=True
        )
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or result.stdout.strip() or f"adb exit {result.returncode}")
        print("  [ADB] Force OFF command successful")
    except Exception as e:
        print(f"  [ADB] Force OFF error: {e}")


def toggle_airplane(on: bool):
    state     = "enable" if on else "disable"
    wait_time = AIRPLANE_ON_WAIT if on else AIRPLANE_OFF_WAIT

    try:
        result = subprocess.run(
            [ADB, "shell", "cmd", "connectivity", "airplane-mode", state],
            timeout=10, capture_output=True, text=True
        )
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or result.stdout.strip() or f"adb exit {result.returncode}")
        label = "ON" if on else "OFF"
        print(f"  [ADB] Airplane {label} successful → {wait_time}s wait...")
        time.sleep(wait_time)

        # Airplane OFF ke baad verify karo
        if not on:
            deadline = time.time() + AIRPLANE_OFF_WAIT
            ip = get_ip()
            while not ip and time.time() < deadline:
                print("  [ADB] Still no connectivity, waiting...")
                time.sleep(3)
                ip = get_ip()
            if not ip:
                print("  [ADB] Double wait ke baad bhi offline — force airplane OFF!")
                force_airplane_off()
                time.sleep(AIRPLANE_OFF_WAIT)

    except Exception as e:
        print(f"  [ADB] toggle_airplane error: {e}")
        if not on:
            force_airplane_off()
            time.sleep(AIRPLANE_OFF_WAIT)


def _change_ip_adb():
    """ADB airplane-toggle se naya IP. Returns {"ip", "proxy":None} or None."""
    global session

    old_ip = get_ip()
    print(f"[IP] Current IP: {old_ip}")

    for attempt in range(1, MAX_IP_ATTEMPTS + 1):
        print(f"\n[IP] Change attempt {attempt}/{MAX_IP_ATTEMPTS}...")
        try:
            toggle_airplane(True)
            toggle_airplane(False)
        except Exception as e:
            print(f"[IP] ADB error: {e}")
            continue

        # IP change ke baad global session bhi refresh karo
        session = make_fresh_session()

        new_ip = get_ip()

        if not new_ip:
            print("[IP] IP fetch nahi hua — retry...")
            continue

        if new_ip == old_ip:
            print(f"[IP] Same IP ({new_ip}) — retry...")
            continue

        print(f"[IP] Unique IPv4 mili: {new_ip}")
        return {"ip": new_ip, "proxy": None}

    print(f"[IP] {MAX_IP_ATTEMPTS} attempts ke baad bhi naya IP nahi mila!")
    return None


def change_ip():
    """
    Mode-aware IP rotation — LEAD FETCH SE PEHLE call hota hai.
      IP_MODE == "proxy" → proxy service se unique proxy lo.
      IP_MODE == "adb"   → phone ka IP airplane-toggle se badlo.
    Returns {"ip": <str>, "proxy": <dict|None>} on success, warna None.
    """
    if IP_MODE == "proxy":
        for attempt in range(1, MAX_IP_ATTEMPTS + 1):
            p = get_proxy()
            if p:
                exit_ip = (str(p.get("live_ipaddress") or p.get("ipaddress") or "")).strip() \
                    or f"{p.get('socketIP')}:{p.get('socketPort')}"
                return {"ip": exit_ip, "proxy": p}
            print(f"[PROXY] Unique proxy nahi mila (attempt {attempt}/{MAX_IP_ATTEMPTS}) — 5s baad retry...")
            time.sleep(5)
        return None

    # default: ADB mode
    return _change_ip_adb()


# ═══════════════════════════════════════════════════
# FORM FILL
# ═══════════════════════════════════════════════════
def visible_dropdown_options(driver, field):
    """Visible autocomplete options ke text return karo."""
    return driver.run_js(f"""
        return (function() {{
            var field = document.querySelector({json.dumps(field)});
            var nodes = Array.from(document.querySelectorAll(
                '[role="option"], li, .ui-menu-item, .autocomplete-item, '
                + '.suggestion, .suggestions > *, .dropdown-menu > *, .dropdown-list > *'
            ));
            return Array.from(new Set(nodes.map(function(el) {{
                var text = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
                var visible = !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
                return visible && el !== field ? text : '';
            }}).filter(Boolean))).slice(0, 20);
        }})();
    """) or []


def type_city_slowly(driver, field, city):
    """City ko paste/instant input nahi, keyboard-style slow typing se enter karo."""
    driver.run_js(f"""
        var el = document.querySelector({json.dumps(field)});
        if (el) {{
            el.focus();
            el.value = '';
            el.dispatchEvent(new Event('input', {{bubbles:true}}));
            el.dispatchEvent(new Event('change', {{bubbles:true}}));
        }}
    """)
    for index, char in enumerate(city):
        driver.type(field, char, wait=5)
        # Autocomplete API ko har keystroke process karne ka time mile.
        time.sleep(random.uniform(0.16, 0.30))
        if index == 2:
            time.sleep(0.45)


def commit_autocomplete_selection(driver, field, is_city=False):
    """Dropdown click ke baad widget/form ke expected selected state ko commit karo."""
    time.sleep(0.5)
    return driver.run_js(f"""
        var el = document.querySelector({json.dumps(field)});
        if (!el) return null;
        el.dispatchEvent(new Event('input', {{bubbles:true}}));
        if ({str(is_city).lower()}) {{
            // Campaign validator checks this exact jQuery UI state against
            // #city.value. Do not dispatch synthetic change/blur here: jQuery
            // UI interprets change without ui.item as an invalid selection.
            if (window.jQuery) {{
                window.jQuery(el).data('selected-city', el.value);
            }}
            return el.value;
        }}
        el.dispatchEvent(new Event('change', {{bubbles:true}}));
        el.dispatchEvent(new Event('blur', {{bubbles:true}}));
        return el.value;
    """)


def select_city_with_jquery_ui(driver, field, option_text):
    """Campaign ke jQuery UI autocomplete ko uske own select state ke saath commit karo."""
    return driver.run_js(f"""
        return (function() {{
            var el = document.querySelector({json.dumps(field)});
            if (!el || !window.jQuery) return null;
            var $city = window.jQuery(el);
            var wanted = {json.dumps(option_text)};
            var instance = $city.autocomplete && $city.autocomplete('instance');
            if (instance) {{
                // Read the exact item object returned by this campaign's AJAX
                // source. Its `value` must not be guessed/rewritten.
                var norm = function(text) {{
                    return String(text || '').replace(/[()]/g, ' ').replace(/\\s+/g, ' ').trim().toLowerCase();
                }};
                var $menuItem = instance.menu.element.children().filter(function() {{
                    return norm(window.jQuery(this).text()) === norm(wanted);
                }}).first();
                if ($menuItem.length) {{
                    var item = $menuItem.data('ui-autocomplete-item');
                    if (!item || !item.value) return null;
                    // This is jQuery UI's actual menu-select handler: it sets
                    // element.value + selectedItem and triggers the campaign's
                    // select callback, which writes selected-city.
                    instance._menuSelect(window.jQuery.Event('click'), {{item: $menuItem}});
                }} else {{
                    return null;
                }}
            }} else {{
                return null;
            }}
            var value = el.value;
            var selectedCity = $city.data('selected-city');
            return {{
                value: value,
                selectedCity: selectedCity,
                widget: !!instance,
                selectedItem: instance && instance.selectedItem ? instance.selectedItem.value : null,
                usedMenuItem: !!(instance && $menuItem && $menuItem.length)
            }};
        }})();
    """)


def read_city_widget_state(driver, field):
    """Actual suggestion click ke baad campaign ke city state ko read karo."""
    return driver.run_js(f"""
        var el = document.querySelector({json.dumps(field)});
        var $city = window.jQuery && el ? window.jQuery(el) : null;
        var instance = $city && $city.autocomplete ? $city.autocomplete('instance') : null;
        return el ? {{
            value: el.value,
            selectedCity: $city ? $city.data('selected-city') : null,
            selectedItem: instance && instance.selectedItem ? instance.selectedItem.value : null
        }} : null;
    """)


def try_city_spelling_correction(driver, field, city):
    """Minor city typo ko high-confidence dropdown option se correct karo."""
    city_key = re.sub(r"[^a-z0-9]", "", city.lower())
    if len(city_key) < 4:
        return None

    # Agar normal typing ke baad dropdown visible hai, usi suggestion list se
    # match karo. Valid city ko clear/retype karna nahi chahiye.
    candidates = visible_dropdown_options(driver, field)
    if candidates:
        print(f"  [FORM] City suggestions already visible; selecting from current list: {candidates[:6]}")
    else:
        # Dropdown bilkul empty ho tabhi typo recovery ke liye shorter search.
        # Example: Delhii -> Delhi/Delh.
        for remove_count in range(1, min(4, len(city) - 2) + 1):
            query = city[:-remove_count].strip()
            if len(query) < 3:
                break
            try:
                type_city_slowly(driver, field, query)
                time.sleep(0.8)
                candidates.extend(visible_dropdown_options(driver, field))
            except Exception:
                continue

    scored = []
    for option in dict.fromkeys(candidates):
        # New Delhi (Delhi) mein bracket wala alias bhi compare hota hai.
        variants = re.findall(r"[a-z0-9]+(?:\s+[a-z0-9]+)*", option.lower())
        score = max([difflib.SequenceMatcher(None, city_key, re.sub(r"[^a-z0-9]", "", part)).ratio()
                     for part in variants] or [0])
        scored.append((score, option))
    scored.sort(reverse=True)
    if not scored or scored[0][0] < 0.78:
        return None
    if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.08:
        print(f"  [FAILED][City] Spelling correction ambiguous: {scored[:3]}")
        return None

    score, option = scored[0]
    try:
        state = select_city_with_jquery_ui(driver, field, option)
        if not state or not state.get("value"):
            raise RuntimeError("jQuery UI city selection state empty")
        print(f"  [FORM] City spelling corrected: '{city}' -> '{option}' (field: '{state.get('value')}', confidence {score:.0%})")
        return option
    except Exception as e:
        print(f"  [FAILED][City] Corrected option real-click nahi hua: {e}")
        return None


def fill_autocomplete(driver, label, value, selectors) -> bool:
    """Type into a dropdown field, then click its visible matching suggestion."""
    value = (value or "").strip()
    if not value:
        print(f"  [FAILED][{label}] API se value blank/missing aayi hai")
        return False

    field = None
    for selector in selectors:
        try:
            if driver.wait_for_element(selector, wait=3):
                field = selector
                break
        except Exception:
            pass
    if not field:
        print(f"  [FAILED][{label}] Field nahi mila. Tried selectors: {selectors}")
        return False

    is_native_select = driver.run_js(f"""
        var el = document.querySelector({json.dumps(field)});
        return !!(el && el.tagName === 'SELECT');
    """)
    if is_native_select:
        selected = driver.run_js(f"""
            var el = document.querySelector({json.dumps(field)});
            var wanted = {json.dumps(value)}.trim().toLowerCase();
            var option = Array.from(el.options).find(function(o) {{
                var text = (o.text || '').trim().toLowerCase();
                var words = wanted.split(/[^a-z0-9]+/).filter(Boolean);
                return text === wanted || text.indexOf(wanted) === 0 ||
                    words.every(function(word) {{
                        return new RegExp('(^|[^a-z0-9])' + word.replace(/[.*+?^${{}}()|[\\]\\\\]/g, '\\$&') + '([^a-z0-9]|$)').test(text);
                    }});
            }});
            if (!option) return null;
            el.value = option.value;
            el.dispatchEvent(new Event('input', {{bubbles:true}}));
            el.dispatchEvent(new Event('change', {{bubbles:true}}));
            return option.text.trim();
        """)
        if selected:
            committed_value = commit_autocomplete_selection(driver, field, is_city=(label == "City"))
            print(f"  [FORM] {label} selected: {selected} (field: '{committed_value}', native select)")
            return True
        options = driver.run_js(f"""
            var el = document.querySelector({json.dumps(field)});
            return el ? Array.from(el.options).map(function(o) {{ return (o.text || '').trim(); }}).filter(Boolean) : [];
        """) or []
        close = difflib.get_close_matches(value, options, n=3, cutoff=0.45)
        print(f"  [FAILED][{label}] Native dropdown mein '{value}' option nahi mila.")
        print(f"  [FAILED][{label}] Available options: {options[:12] or 'none'}")
        if close:
            print(f"  [FAILED][{label}] Possible spelling/value match: {close}")
        return False

    if label == "City":
        type_city_slowly(driver, field, value)
        print(f"  [FORM] {label} slow-typed: {value}; dropdown option ka wait...")
    else:
        # Click + keyboard typing; clipboard paste/direct JS value assignment nahi.
        focus_and_type(driver, field, value, wait=10)
        print(f"  [FORM] {label} typed: {value}; dropdown option ka wait...")

    deadline = time.time() + 10
    while time.time() < deadline:
        selected = driver.run_js(f"""
            return (function() {{
                var wanted = {json.dumps(value)}.trim().toLowerCase();
                var field = document.querySelector({json.dumps(field)});
                var nodes = Array.from(document.querySelectorAll(
                    '[role="option"], li, .ui-menu-item, .autocomplete-item, '
                    + '.suggestion, .suggestions > *, .dropdown-menu > *, .dropdown-list > *'
                ));
                var choices = nodes.map(function(el) {{
                    var text = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
                    return {{el: el, text: text, visible: !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length)}};
                }}).filter(function(item) {{
                    var text = item.text.toLowerCase();
                    var words = wanted.split(/[^a-z0-9]+/).filter(Boolean);
                    item.score = 0;
                    if (text === wanted) item.score = 100;
                    else if (text.indexOf(wanted + ' ') === 0 || text.indexOf(wanted + '(') === 0) item.score = 95;
                    else if (words.length && words.every(function(word) {{
                        return new RegExp('(^|[^a-z0-9])' + word.replace(/[.*+?^${{}}()|[\\]\\\\]/g, '\\$&') + '([^a-z0-9]|$)').test(text);
                    }})) item.score = 90;
                    else if (text.indexOf(wanted) !== -1) item.score = 80;
                    return item.visible && item.el !== field && text && item.score > 0;
                }}).sort(function(a, b) {{ return b.score - a.score || a.text.length - b.text.length; }});
                if (!choices.length) return null;
                var choice = choices[0];
                choice.el.scrollIntoView({{block: 'nearest'}});
                return {{text: choice.text, matchScore: choice.score}};
            }})();
        """)
        if selected:
            try:
                if label == "City":
                    # First choice: visible dropdown option par real mouse click.
                    # Campaign ka jQuery UI `select` callback isi click par
                    # selected-city state set karta hai.
                    option_element = driver.get_element_with_exact_text(selected.get("text"), wait=5)
                    option_element.click()
                    time.sleep(0.7)
                    state = read_city_widget_state(driver, field)
                    if not state or not state.get("value"):
                        raise RuntimeError("real city suggestion click ke baad field blank hai")
                    if str(state.get("value")).strip().lower() != str(state.get("selectedCity")).strip().lower():
                        raise RuntimeError(
                            f"real click ke baad city state mismatch: value={state.get('value')!r}, "
                            f"selected-city={state.get('selectedCity')!r}"
                        )
                    print(f"  [FORM] City selected by real dropdown click: {selected.get('text')} (field: '{state.get('value')}', selectedItem: '{state.get('selectedItem')}', match score {selected.get('matchScore')})")
                    return True
                # JS click se text dikh sakta hai but widget ka hidden selected ID set
                # nahi hota. Botasaurus ka actual click widget ka original handler chalata hai.
                option_element = driver.get_element_with_exact_text(selected.get("text"), wait=5)
                option_element.click()
                committed_value = commit_autocomplete_selection(driver, field, is_city=(label == "City"))
                if committed_value:
                    print(f"  [FORM] {label} selected: {selected.get('text')} (field: '{committed_value}', match score {selected.get('matchScore')})")
                    return True
                print(f"  [FAILED][{label}] Option par real click hua, par field value blank rahi.")
            except Exception as e:
                print(f"  [FAILED][{label}] Dropdown option '{selected.get('text')}' par real click failed: {e}")
        time.sleep(0.4)

    if label == "City" and try_city_spelling_correction(driver, field, value):
        return True

    diagnostic = driver.run_js(f"""
        return (function() {{
            var field = document.querySelector({json.dumps(field)});
            var nodes = Array.from(document.querySelectorAll(
                '[role="option"], li, .ui-menu-item, .autocomplete-item, '
                + '.suggestion, .suggestions > *, .dropdown-menu > *, .dropdown-list > *'
            ));
            var visible = nodes.map(function(el) {{
                return (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
            }}).filter(function(text, index) {{
                var el = nodes[index];
                return text && el !== field && !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
            }});
            return {{fieldValue: field ? field.value : null, suggestions: Array.from(new Set(visible)).slice(0, 12)}};
        }})();
    """) or {"fieldValue": None, "suggestions": []}
    suggestions = diagnostic.get("suggestions") or []
    field_value = diagnostic.get("fieldValue")
    if not suggestions:
        print(f"  [FAILED][{label}] Dropdown suggestion open nahi hui for '{value}'. Field value: '{field_value}'")
    else:
        close = difflib.get_close_matches(value, suggestions, n=3, cutoff=0.45)
        print(f"  [FAILED][{label}] Dropdown open hui, but '{value}' ka matching option nahi mila.")
        print(f"  [FAILED][{label}] Visible suggestions: {suggestions}")
        if close:
            print(f"  [FAILED][{label}] Possible spelling/value match: {close}")
    return False


def fill_city(driver, record) -> bool:
    return fill_autocomplete(driver, "City", record.get("city"), [
        "#city", "#form_city", "input[name='city']", "input[name='City']",
        "input[placeholder*='City' i]", "input[placeholder*='city' i]",
    ])


def fill_product(driver, record) -> bool:
    return fill_autocomplete(driver, "Product", record.get("product"), [
        "#product", "#form_product", "#model", "#vehicle",
        "select[name='product']", "select[name='model']", "select[name='vehicle']",
        "input[name='product']", "input[name='model']", "input[name='vehicle']",
        "input[placeholder*='Product' i]", "input[placeholder*='Model' i]",
    ])


def wait_form_js_ready(driver, timeout=40) -> dict:
    """
    Submit se PEHLE wait karo jab tak form ka JS bind na ho jaaye:
      • jQuery load ho gaya
      • jquery.validate ne #contact-form pe validator bind kar diya
      • grecaptcha.execute available hai (invisible reCAPTCHA ready)

    Warna submit ek NATIVE form submit ban jaata hai (GET), jo bina reCAPTCHA
    ke agle page pe redirect kar deta hai — na success, na error.
    Returns {"jq","validator","recaptcha"} bool flags.
    """
    deadline = time.time() + timeout
    last = {"jq": False, "validator": False, "recaptcha": False}
    while time.time() < deadline:
        try:
            last = driver.run_js("""
                return (function() {
                    var out = {jq:false, validator:false, recaptcha:false};
                    try { out.jq = !!window.jQuery; } catch(e){}
                    try { out.validator = !!(window.jQuery &&
                          jQuery('#contact-form').data('validator')); } catch(e){}
                    try { out.recaptcha = !!(window.grecaptcha &&
                          typeof grecaptcha.execute === 'function'); } catch(e){}
                    return out;
                })();
            """) or last
        except Exception:
            pass
        # This campaign has no CAPTCHA. Only wait until its normal JS handler loads.
        if last.get("jq"):
            return last
        time.sleep(0.5)
    return last


def fill_legacy_form(driver, record) -> bool:
    """Mahindra Blazo i-TRK campaign form fill karo."""
    try:
        # Common selectors — exact DOM selector milne par first matching selector use hoga.
        name_selectors = [
            "#form_name",
            "#name",
            "input[name='name']",
            "input[name='fullName']",
            "input[name='fullname']",
            "input[placeholder*='Name' i]",
        ]
        phone_selectors = [
            # New form primary field: placeholder="Enter Mobile Number".
            "input[placeholder='Enter Mobile Number' i]",
            "#form_mobile",
            "#mobile",
            "#phone",
            "input[name='mobile']",
            "input[name='phone']",
            "input[type='tel']",
            "input[placeholder*='Mobile' i]",
        ]
        email_selectors = [
            "#form_email",
            "#email",
            "input[name='email']",
            "input[type='email']",
            "input[placeholder*='Email' i]",
        ]

        def first_existing(selectors):
            for selector in selectors:
                try:
                    if driver.wait_for_element(selector, wait=3):
                        return selector
                except Exception:
                    pass
            return None

        name_sel = first_existing(name_selectors)
        phone_sel = first_existing(phone_selectors)
        email_sel = first_existing(email_selectors)

        if not name_sel or not phone_sel or not email_sel:
            print("[FORM] Name/Phone/Email selector nahi mila")
            return False

        try:
            driver.scroll_into_view(name_sel)
        except Exception:
            pass

        focus_and_type(driver, name_sel, record["fullName"], wait=10)
        print(f"  [FORM] Name: {record['fullName']}")
        human_pause()

        focus_and_type(driver, phone_sel, record["phone"], wait=10)
        print(f"  [FORM] Phone: {record['phone']}")
        human_pause()

        focus_and_type(driver, email_sel, record["email"], wait=10)
        print(f"  [FORM] Email: {record['email']}")
        human_pause()

        if not fill_city(driver, record):
            return False
        human_pause()

        if not fill_product(driver, record):
            return False
        human_pause()

        # Required consent checkbox — common selectors try karo.
        consent_selectors = [
            "#form_agree",
            "#agree",
            "#consent",
            "input[name='agree']",
            "input[name='consent']",
            "input[type='checkbox']",
        ]
        consent_done = False
        for selector in consent_selectors:
            try:
                exists = driver.run_js(f"""
                    return !!document.querySelector({json.dumps(selector)});
                """)
                if exists:
                    driver.run_js(f"""
                        var cb = document.querySelector({json.dumps(selector)});
                        if (cb && !cb.checked) {{
                            cb.checked = true;
                            cb.dispatchEvent(new Event('input', {{bubbles:true}}));
                            cb.dispatchEvent(new Event('change', {{bubbles:true}}));
                            cb.dispatchEvent(new Event('click', {{bubbles:true}}));
                        }}
                    """)
                    print("  [FORM] Consent checked")
                    consent_done = True
                    break
            except Exception:
                continue

        if not consent_done:
            print("  [FORM] Consent checkbox nahi mila")
            return False

        ready = wait_form_js_ready(driver, timeout=15)
        print(f"  [FORM] JS ready → jQuery={ready.get('jq')} "
              f"validator={ready.get('validator')} recaptcha={ready.get('recaptcha')}")

        # Existing readiness check retained; if campaign uses different validation,
        # exact DOM can be adjusted after HTML inspection.
        if not ready.get("jq"):
            print("[FAILED] Form JS/reCAPTCHA ready nahi hua — submit skip.")
            return False

        submit_selectors = [
            "#submitBtn",
            "#submit",
            "button[type='submit']",
            "input[type='submit']",
        ]
        submit_sel = first_existing(submit_selectors)
        clicked = False
        if submit_sel:
            try:
                driver.scroll_into_view(submit_sel)
            except Exception:
                pass
            try:
                disabled = driver.run_js(f"""
                    var el = document.querySelector({json.dumps(submit_sel)});
                    return !el || !!el.disabled || el.getAttribute('aria-disabled') === 'true';
                """)
                if disabled:
                    print("[FORM] Submit button disabled hai")
                    return False
                capture_submission_snapshot(driver, record)
                driver.click(submit_sel, wait=10)
                print(f"[FORM] Submit clicked via {submit_sel}.")
                clicked = True
            except Exception as e:
                print(f"[FORM] Normal submit click failed: {e}")

        # Some campaign pages use type='button', so select a visible element
        # labelled SUBMIT if the standard CSS selectors did not match.
        if not clicked:
            if not record.get("_submission_screenshot"):
                capture_submission_snapshot(driver, record)
            fallback = driver.run_js("""
                return (function() {
                    var buttons = Array.from(document.querySelectorAll('button, input[type="button"], input[type="submit"], [role="button"]'));
                    var el = buttons.find(function(item) {
                        var text = (item.innerText || item.value || item.textContent || '').trim().toLowerCase();
                        var visible = !!(item.offsetWidth || item.offsetHeight || item.getClientRects().length);
                        return visible && !item.disabled &&
                            (text === 'get your loan now' || text === 'submit');
                    });
                    if (!el) return false;
                    el.scrollIntoView({block: 'center'});
                    el.click();
                    return true;
                })();
            """)
            if fallback:
                print("[FORM] Submit clicked via visible-text fallback.")
                clicked = True

        if not clicked:
            print("[FORM] Submit button nahi mila ya click nahi hua")
            return False

        print("[FORM] Submit handler triggered. Success ka wait...")

        deadline = time.time() + 30
        city_submit_retry_done = False
        while time.time() < deadline:
            try:
                cur = (getattr(driver, "current_url", "") or "").lower()
                if not cur:
                    cur = (driver.run_js("return window.location.href") or "").lower()

                # Campaign-specific success signals + common thank-you redirects.
                if any(x in cur for x in [
                    "thank", "thankyou", "thank-you",
                    "success", "completed", "status=completed"
                ]):
                    print("[SUCCESS] Lead submitted.")
                    return True

                success_text = driver.run_js("""
                    return (document.body && document.body.innerText || '').toLowerCase();
                """) or ""

                # Page ne city ko display kar diya ho, par widget ka internal
                # selected value accept na hua ho. Is exact validation error par
                # lead ko failed mark karne se pehle ek real dropdown reselect
                # aur one-time submit retry karo.
                validation_text = driver.run_js("""
                    return Array.from(document.querySelectorAll(
                        '.error, label.error, .invalid-feedback, .field-error, '
                        + '.help-block, [aria-live="assertive"], [role="alert"]'
                    )).filter(function(el) {
                        return !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
                    }).map(function(el) {
                        return (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
                    }).filter(Boolean).join(' | ').toLowerCase();
                """) or ""
                city_error_text = validation_text or success_text
                city_error = (
                    "city" in city_error_text and
                    any(word in city_error_text for word in [
                        "select", "correct", "valid", "list", "please choose", "required"
                    ])
                )
                if city_error and not city_submit_retry_done:
                    city_submit_retry_done = True
                    print(f"[FORM] City validation error after submit: {validation_text or success_text[:250]}")
                    capture_validation_snapshot(driver, record)
                    print("[FORM] City reselect + one retry...")
                    if not fill_city(driver, record):
                        print("[FAILED][City] Retry ke liye City dobara select nahi hui.")
                        return False
                    human_pause(0.5, 0.9)
                    if submit_sel:
                        driver.scroll_into_view(submit_sel)
                        driver.click(submit_sel, wait=10)
                    else:
                        retried = driver.run_js("""
                            var buttons = Array.from(document.querySelectorAll('button, input[type="button"], input[type="submit"], [role="button"]'));
                            var el = buttons.find(function(item) {
                                var text = (item.innerText || item.value || item.textContent || '').trim().toLowerCase();
                                return !!(item.offsetWidth || item.offsetHeight || item.getClientRects().length) && !item.disabled &&
                                    (text === 'get your loan now' || text === 'submit');
                            });
                            if (!el) return false;
                            el.click(); return true;
                        """)
                        if not retried:
                            print("[FAILED][City] Retry Submit button nahi mila.")
                            return False
                    print("[FORM] Submit retried after City reselect.")
                    time.sleep(1)
                    continue

                if any(x in success_text for x in [
                    "thank you", "thankyou", "successfully submitted",
                    "thank you for registering"
                ]):
                    print("[SUCCESS] Lead submitted (success message found).")
                    return True
            except Exception:
                pass
            time.sleep(1)

        capture_validation_snapshot(driver, record)
        print("[FAILED] Success signal nahi mila (timeout).")
        return False

    except Exception as e:
        print(f"  [FORM] Error: {e}")
        return False


# ═══════════════════════════════════════════════════
# MAIN LOOP — kabhi band nahi hoga
# ═══════════════════════════════════════════════════
def focus_and_type(driver, selector, value, wait=10):
    """Focus an input and send one actual key at a time (never paste a full value)."""
    try:
        driver.scroll_into_view(selector)
    except Exception:
        pass
    driver.click(selector, wait=wait)
    selector_name = str(selector).lower()
    is_mobile_or_otp = any(token in selector_name for token in ("mobile", "phone", "otp"))
    human_pause(0.08, 0.16) if is_mobile_or_otp else human_pause(0.2, 0.4)
    # A single driver.type(selector, "9876543210") call is dispatched very
    # quickly by the driver. Sending each character separately makes the
    # browser visibly receive normal sequential keystrokes instead.
    for char in str(value):
        driver.type(selector, char, wait=wait)
        if is_mobile_or_otp:
            time.sleep(random.uniform(MOBILE_OTP_KEY_DELAY_MIN, MOBILE_OTP_KEY_DELAY_MAX))
        else:
            time.sleep(random.uniform(0.10, 0.22))
    # Controlled form libraries often enable the next CTA a moment after the
    # final input event. This is short, but prevents a visible value from being
    # submitted before its validation state has updated.
    if is_mobile_or_otp:
        time.sleep(0.15)


def wait_for_first_selector(driver, selectors, timeout=30):
    """Find a real mobile input; never mistake an OTP digit box for it."""
    deadline = time.time() + timeout
    print(f"[FORM] Searching for the mobile field (up to {timeout}s)...")

    while time.time() < deadline:
        for selector in selectors:
            try:
                found = driver.run_js(f"""
                    var element = document.querySelector({json.dumps(selector)});
                    if (!element || !(element.offsetWidth || element.offsetHeight ||
                        element.getClientRects().length) || element.disabled) return false;
                    var details = [element.id, element.name, element.placeholder,
                        element.autocomplete, element.getAttribute('aria-label')]
                        .filter(Boolean).join(' ').toLowerCase();
                    if (details.includes('otp') || element.maxLength === 1) return false;
                    var isGenericTel = {json.dumps(selector)} === "input[type='tel']";
                    if (isGenericTel && !/(mobile|phone)/.test(details)) return false;
                    return true;
                """)
                if found:
                    print(f"[FORM] Mobile field found: {selector}")
                    return selector
            except Exception:
                pass
        time.sleep(0.5)

    return None


def click_verify_otp(driver) -> bool:
    """Click the OTP verification CTA using the exact provided XPath."""
    verify_button_xpath = (
        "//button[@name='primary-cta' and "
        ".//span[normalize-space()='Verify OTP']]"
    )
    try:
        found = driver.run_js(f"""
            var result = document.evaluate(
                {json.dumps(verify_button_xpath)}, document, null,
                XPathResult.FIRST_ORDERED_NODE_TYPE, null
            );
            var button = result.singleNodeValue;
            if (!button || button.disabled) return false;
            button.setAttribute('data-dg-verify-otp', 'true');
            button.scrollIntoView({{block: 'center'}});
            return true;
        """)
        if not found:
            raise RuntimeError("XPath button not found or disabled")
        driver.click("button[data-dg-verify-otp='true']", wait=10)
        print("[OTP] 'Verify OTP' clicked via XPath.")
        return True
    except Exception as e:
        print(f"[OTP] 'Verify OTP' XPath click failed: {e}")
        return False


def wait_for_page_load(driver, timeout=30) -> bool:
    """Give a newly opened URL up to 30 seconds to finish loading."""
    started = time.time()
    deadline = started + timeout
    last_state = "unknown"
    print(f"[BROWSER] Waiting up to {timeout}s for page load...")

    while time.time() < deadline:
        try:
            last_state = driver.run_js("return document.readyState") or "unknown"
            if last_state == "complete":
                print(f"[BROWSER] Page loaded in {time.time() - started:.1f}s.")
                return True
        except Exception:
            pass
        time.sleep(0.5)

    print(f"[BROWSER] Page load wait timed out after {timeout}s (state={last_state}); continuing.")
    return False


def fill_otp_if_present(driver, otp_supplier=None, timeout=20) -> bool:
    """Fill an OTP from the authorised API supplier, or prompt in test mode."""
    otp_selector = "input[placeholder='Enter 6 Digit OTP' i]"
    otp_box_selectors = [f"#otp-input-{index}" for index in range(6)]
    deadline = time.time() + timeout

    while time.time() < deadline:
        try:
            exact_otp_boxes_ready = driver.run_js(f"""
                return {json.dumps(otp_box_selectors)}.every(function(selector) {{
                    var element = document.querySelector(selector);
                    return !!(element && (element.offsetWidth || element.offsetHeight ||
                        element.getClientRects().length) && !element.disabled);
                }});
            """)
            if exact_otp_boxes_ready:
                otp = ((otp_supplier() or "") if otp_supplier else input(
                    "[OTP] Enter the 6-digit OTP shown on your phone: "
                )).strip()
                if not re.fullmatch(r"\d{6}", otp):
                    print("[OTP] OTP must contain exactly 6 digits.")
                    return False
                for selector, digit in zip(otp_box_selectors, otp):
                    focus_and_type(driver, selector, digit, wait=5)
                print("[OTP] OTP filled in #otp-input-0 through #otp-input-5.")
                return click_verify_otp(driver)

            if driver.run_js(
                f"return !!document.querySelector({json.dumps(otp_selector)})"
            ):
                otp = ((otp_supplier() or "") if otp_supplier else input(
                    "[OTP] Enter the 6-digit OTP shown on your phone: "
                )).strip()
                if not re.fullmatch(r"\d{6}", otp):
                    print("[OTP] OTP must contain exactly 6 digits.")
                    return False
                focus_and_type(driver, otp_selector, otp, wait=10)
                print("[OTP] OTP filled in the single OTP field.")
                return click_verify_otp(driver)

            # Dummy form convention for six individual OTP inputs.
            count = driver.run_js("""
                var inputs = Array.from(document.querySelectorAll(
                    'input[data-otp-digit], input[maxlength="1"]'
                )).filter(function(el) {
                    return !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length) &&
                        !el.disabled;
                });
                if (inputs.length !== 6) return 0;
                inputs.forEach(function(el, index) {
                    el.setAttribute('data-dg-otp-index', String(index));
                });
                return inputs.length;
            """)
            if count == 6:
                otp = ((otp_supplier() or "") if otp_supplier else input(
                    "[OTP] Enter the 6-digit OTP shown on your phone: "
                )).strip()
                if not re.fullmatch(r"\d{6}", otp):
                    print("[OTP] OTP must contain exactly 6 digits.")
                    return False
                for index, digit in enumerate(otp):
                    focus_and_type(
                        driver, f"input[data-dg-otp-index='{index}']", digit, wait=5
                    )
                print("[OTP] OTP filled one digit at a time.")
                return click_verify_otp(driver)
        except Exception as e:
            print(f"[OTP] OTP field check failed: {e}")
            return False
        time.sleep(0.5)

    # No OTP screen appeared after the loan CTA; continue with normal success check.
    return True


def wait_for_post_otp_step(driver, timeout=POST_OTP_NEXT_STEP_TIMEOUT) -> bool:
    """Wait for a post-OTP control; no next control means retry a new number."""
    next_step_selectors = [
        "input[placeholder='ABCDE1234F']",
        "input[name*='pan' i]", "input[id*='pan' i]",
        "input[placeholder*='pan' i]",
        "input[placeholder='Enter loan amount']",
        "input[name*='loan' i]", "input[name*='amount' i]",
        "input[placeholder='joe@gmail.com']",
        "input[type='email']", "input[name*='email' i]",
        "input[placeholder='ABC Pvt Ltd']",
        "input[name*='company' i]",
        "input[type='tel'][placeholder='9876543211']",
        "input[placeholder='Enter monthly income']",
        "input[name*='income' i]",
        "input[placeholder='Enter pincode']",
        "input[name*='pincode' i]", "input[name*='pin' i]",
        "select", "input[type='radio']",
        "input#agreement",
        "input[type='checkbox']",
    ]
    deadline = time.time() + timeout
    print(f"[OTP] Searching for the PAN/next-step screen (up to {timeout}s)...")
    while time.time() < deadline:
        try:
            advanced = driver.run_js(f"""
                var selectors = {json.dumps(next_step_selectors)};
                return selectors.some(function(selector) {{
                    var element = document.querySelector(selector);
                    return !!(element && (element.offsetWidth || element.offsetHeight ||
                        element.getClientRects().length) && !element.disabled);
                }});
            """)
            if advanced:
                print("[OTP] Post-OTP form step detected.")
                return True
            duplicate_message = driver.run_js("""
                var text = (document.body && document.body.innerText || '')
                    .replace(/\\s+/g, ' ').toLowerCase();
                return /(mobile|phone|number).{0,80}(already|exist|used)|(already|exist|used).{0,80}(mobile|phone|number)/.test(text);
            """)
            if duplicate_message:
                print("[OTP] The page displayed a duplicate/already-used mobile message.")
                return False
        except Exception as exc:
            print(f"[OTP] Post-OTP screen check failed: {exc}")
            return False
        time.sleep(0.5)

    print("[OTP] Duplicate number detected.")
    return False


def return_to_mobile_step(driver, url="", timeout=20) -> bool:
    """Return to a clean mobile step; reload the original URL only as fallback."""
    try:
        driver.run_js("window.history.back();")
    except Exception as exc:
        print(f"[OTP] Browser back failed: {exc}")
        return False

    mobile_selectors = [
        "input[type='tel'][placeholder='Enter Mobile Number']",
        "input[placeholder='Enter Mobile Number' i]",
        "input[name='mobile']", "input[name='phone']", "#mobile", "#phone",
        "input[type='tel']",
    ]
    def mobile_step_ready(wait_seconds):
        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            mobile_selector = wait_for_first_selector(driver, mobile_selectors, timeout=1)
            try:
                otp_still_open = driver.run_js("""
                    return Array.from(document.querySelectorAll('input')).some(function(input) {
                        var details = [input.id, input.name, input.placeholder,
                            input.getAttribute('aria-label')].filter(Boolean).join(' ').toLowerCase();
                        var visible = !!(input.offsetWidth || input.offsetHeight || input.getClientRects().length);
                        return visible && (details.includes('otp') || input.maxLength === 1);
                    });
                """)
                if mobile_selector and not otp_still_open:
                    return True
            except Exception:
                pass
            time.sleep(0.5)
        return False

    # First use browser history, as requested. Give SPA routing a little time.
    if mobile_step_ready(min(timeout, 10)):
        print("[OTP] Mobile step restored; filling a fresh number.")
        return True

    # Some forms keep OTP in a modal without adding a history entry. In that
    # case a clean reload is the only reliable way to avoid typing on OTP UI.
    if url:
        print("[OTP] Browser back did not restore the mobile step; reloading the form.")
        try:
            driver.get(url)
            wait_for_page_load(driver, timeout=30)
            if mobile_step_ready(timeout):
                print("[OTP] Clean mobile step is ready; filling a fresh number.")
                return True
        except Exception as exc:
            print(f"[OTP] Clean form reload failed: {exc}")
    print("[OTP] Mobile step was not found after navigating back.")
    return False


def fill_pan_if_present(driver, record, timeout=20) -> bool:
    """Fill the exact PAN field that appears after OTP verification."""
    pan_selector = "input[placeholder='ABCDE1234F']"
    deadline = time.time() + timeout
    print(f"[FORM] Searching for the PAN field (up to {timeout}s)...")

    while time.time() < deadline:
        try:
            found = driver.run_js(
                f"return !!document.querySelector({json.dumps(pan_selector)})"
            )
            if found:
                pan = (record.get("pan") or "").strip().upper()
                if not pan:
                    print("[FORM] PAN field found, but the current API/CSV record has no PAN number.")
                    return False
                if not re.fullmatch(r"[A-Z]{5}[0-9]{4}[A-Z]", pan):
                    print("[FORM] PAN format invalid. Expected example: ABCDE1234F")
                    return False
                focus_and_type(driver, pan_selector, pan, wait=10)
                filled_value = driver.run_js(
                    f"return document.querySelector({json.dumps(pan_selector)}).value"
                ) or ""
                if str(filled_value).strip().upper() != pan:
                    print(f"[FORM] PAN field fill verify failed: {filled_value!r}")
                    return False
                print(f"[FORM] PAN number filled: {pan}")
                return True
        except Exception as e:
            print(f"[FORM] PAN field check/fill failed: {e}")
            return False
        time.sleep(0.5)

    print("[FORM] PAN field was not found; continuing with the normal success check.")
    return True


def fill_loan_amount_if_present(driver, record, timeout=20) -> bool:
    """Fill the exact loan amount field shown after the PAN step."""
    amount_selector = "input[placeholder='Enter loan amount']"
    deadline = time.time() + timeout
    print(f"[FORM] Searching for the loan amount field (up to {timeout}s)...")

    while time.time() < deadline:
        try:
            found = driver.run_js(
                f"return !!document.querySelector({json.dumps(amount_selector)})"
            )
            if found:
                amount = (record.get("loan_amount") or "").strip()
                if not amount:
                    print("[FORM] Loan amount field found, but the current record has no loan amount.")
                    return False
                focus_and_type(driver, amount_selector, amount, wait=10)
                filled_value = driver.run_js(
                    f"return document.querySelector({json.dumps(amount_selector)}).value"
                ) or ""
                if str(filled_value).strip() != amount:
                    print(f"[FORM] Loan amount fill verify failed: {filled_value!r}")
                    return False
                print("[FORM] Loan amount filled.")
                return True
        except Exception as e:
            print(f"[FORM] Loan amount field check/fill failed: {e}")
            return False
        time.sleep(0.5)

    print("[FORM] Loan amount field was not found; continuing with the normal success check.")
    return True


def fill_email_if_present(driver, record, timeout=20) -> bool:
    """Fill the exact email field shown after the loan amount step."""
    email_selector = "input[placeholder='joe@gmail.com']"
    deadline = time.time() + timeout
    print(f"[FORM] Searching for the email field (up to {timeout}s)...")

    while time.time() < deadline:
        try:
            found = driver.run_js(
                f"return !!document.querySelector({json.dumps(email_selector)})"
            )
            if found:
                email = (record.get("email") or "").strip()
                if not email:
                    print("[FORM] Email field found, but the current record has no email address.")
                    return False
                focus_and_type(driver, email_selector, email, wait=10)
                filled_value = driver.run_js(
                    f"return document.querySelector({json.dumps(email_selector)}).value"
                ) or ""
                if str(filled_value).strip().lower() != email.lower():
                    print(f"[FORM] Email field fill verify failed: {filled_value!r}")
                    return False
                print("[FORM] Email filled.")
                return True
        except Exception as e:
            print(f"[FORM] Email field check/fill failed: {e}")
            return False
        time.sleep(0.5)

    print("[FORM] Email field was not found; continuing with the normal success check.")
    return True


def fill_company_name_if_present(driver, record, timeout=20) -> bool:
    """Fill the exact company name field shown after the email step."""
    company_selector = "input[placeholder='ABC Pvt Ltd']"
    deadline = time.time() + timeout
    print(f"[FORM] Searching for the company name field (up to {timeout}s)...")

    while time.time() < deadline:
        try:
            found = driver.run_js(
                f"return !!document.querySelector({json.dumps(company_selector)})"
            )
            if found:
                company_name = (record.get("company_name") or "").strip()
                if not company_name:
                    print("[FORM] Company name field found, but the current record has no company name.")
                    return False
                focus_and_type(driver, company_selector, company_name, wait=10)
                filled_value = driver.run_js(
                    f"return document.querySelector({json.dumps(company_selector)}).value"
                ) or ""
                if str(filled_value).strip() != company_name:
                    print(f"[FORM] Company name fill verify failed: {filled_value!r}")
                    return False
                print("[FORM] Company name filled.")
                return True
        except Exception as e:
            print(f"[FORM] Company name field check/fill failed: {e}")
            return False
        time.sleep(0.5)

    print("[FORM] Company name field was not found; continuing with the normal success check.")
    return True


def fill_alternate_mobile_if_present(driver, record, timeout=20) -> bool:
    """Fill the exact alternate-mobile field shown after company name."""
    alternate_mobile_selector = "input[type='tel'][placeholder='9876543211']"
    deadline = time.time() + timeout
    print(f"[FORM] Searching for the alternate mobile field (up to {timeout}s)...")

    while time.time() < deadline:
        try:
            found = driver.run_js(
                f"return !!document.querySelector({json.dumps(alternate_mobile_selector)})"
            )
            if found:
                # This campaign does not provide a separate alternate number.
                # Reuse the currently leased/OTP-verified mobile number.
                alternate_mobile = (
                    record.get("alternate_mobile") or record.get("phone") or ""
                ).strip()
                if not alternate_mobile:
                    print("[FORM] Alternate mobile field found, but the current record has no mobile number.")
                    return False
                focus_and_type(driver, alternate_mobile_selector, alternate_mobile, wait=10)
                filled_value = driver.run_js(
                    f"return document.querySelector({json.dumps(alternate_mobile_selector)}).value"
                ) or ""
                expected_digits = re.sub(r"\D", "", alternate_mobile)
                filled_digits = re.sub(r"\D", "", str(filled_value))
                if expected_digits not in filled_digits:
                    print(f"[FORM] Alternate mobile fill verify failed: {filled_value!r}")
                    return False
                print("[FORM] Alternate mobile number filled using the OTP mobile number.")
                return True
        except Exception as e:
            print(f"[FORM] Alternate mobile field check/fill failed: {e}")
            return False
        time.sleep(0.5)

    print("[FORM] Alternate mobile field was not found; continuing with the normal success check.")
    return True


def select_employment_type_if_present(driver, record, timeout=20) -> bool:
    """Select Salaried from the exact Employment Type dropdown."""
    employment_xpath = "//div[./label[normalize-space()='Employment Type']]//select"
    salaried_option_xpath = "//select[option[@value='Salaried']]//option[@value='Salaried']"
    deadline = time.time() + timeout
    print(f"[FORM] Searching for the Employment Type dropdown (up to {timeout}s)...")

    while time.time() < deadline:
        try:
            found = driver.run_js(f"""
                var result = document.evaluate(
                    {json.dumps(employment_xpath)}, document, null,
                    XPathResult.FIRST_ORDERED_NODE_TYPE, null
                );
                var select = result.singleNodeValue;
                if (!select || select.disabled) return false;
                select.setAttribute('data-dg-employment-type', 'true');
                select.scrollIntoView({{block: 'center'}});
                return true;
            """)
            if found:
                driver.click("select[data-dg-employment-type='true']", wait=10)
                human_pause(0.2, 0.4)
                selected = driver.run_js(f"""
                    var result = document.evaluate(
                        {json.dumps(salaried_option_xpath)}, document, null,
                        XPathResult.FIRST_ORDERED_NODE_TYPE, null
                    );
                    var option = result.singleNodeValue;
                    if (!option || !option.parentElement) return false;
                    var select = option.parentElement;
                    select.value = option.value;
                    option.selected = true;
                    select.dispatchEvent(new Event('input', {{bubbles: true}}));
                    select.dispatchEvent(new Event('change', {{bubbles: true}}));
                    return select.value;
                """)
                if selected != "Salaried":
                    print(f"[FORM] Employment Type select failed: {selected!r}")
                    return False
                selected_value = driver.run_js("""
                    var select = document.querySelector("select[data-dg-employment-type='true']");
                    return select ? select.value : '';
                """) or ""
                if selected_value.strip() != "Salaried":
                    print(f"[FORM] Employment Type select verify failed: {selected_value!r}")
                    return False
                print("[FORM] Employment Type selected: Salaried")
                return True
        except Exception as e:
            print(f"[FORM] Employment Type dropdown check/select failed: {e}")
            return False
        time.sleep(0.5)

    print("[FORM] Employment Type dropdown was not found; continuing with the normal success check.")
    return True


def select_random_calendar_day_if_present(driver, timeout=20) -> bool:
    """Pick one visible, enabled day from the Android calendar (1–31)."""
    option_xpath = (
        " | ".join(ANDROID_SELECTOR_PROFILE["calendar_day_xpaths"])
        if IS_ANDROID_LAYOUT
        else "//div[contains(@class,'grid-cols-7')]//button[@type='button']"
    )
    deadline = time.time() + timeout
    print(f"[FORM] Searching for calendar day buttons (up to {timeout}s)...")

    while time.time() < deadline:
        try:
            candidates = driver.run_js(f"""
                var result = document.evaluate(
                    {json.dumps(option_xpath)}, document, null,
                    XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null
                );
                var buttons = [];
                for (var index = 0; index < result.snapshotLength; index++) {{
                    var button = result.snapshotItem(index);
                    var visible = !!(button.offsetWidth || button.offsetHeight || button.getClientRects().length);
                    if (visible && !button.disabled && button.getAttribute('aria-disabled') !== 'true') {{
                        buttons.push({{
                            index: index,
                            text: (button.innerText || button.textContent || '').replace(/\\s+/g, ' ').trim()
                        }});
                    }}
                }}
                return buttons;
            """) or []
            if candidates:
                selected = random.choice(candidates)
                marked = driver.run_js(f"""
                    var result = document.evaluate(
                        {json.dumps(option_xpath)}, document, null,
                        XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null
                    );
                    var button = result.snapshotItem({int(selected['index'])});
                    if (!button) return false;
                    button.setAttribute('data-dg-random-calendar-day', 'true');
                    button.scrollIntoView({{block: 'center'}});
                    return true;
                """)
                if not marked:
                    raise RuntimeError("selected option disappeared")
                driver.click("button[data-dg-random-calendar-day='true']", wait=10)
                print(f"[FORM] Calendar day selected: {selected.get('text') or '(no label)'}")
                return True
        except Exception as e:
            print(f"[FORM] Calendar day select failed: {e}")
            return False
        time.sleep(0.5)

    print("[FORM] Calendar day buttons were not found; continuing with the normal flow.")
    return True


def fill_monthly_income_if_present(driver, record, timeout=20) -> bool:
    """Fill the monthly income field revealed after the random grid option."""
    income_xpath = selector_for_layout(
        "monthly_income_xpath", "//input[@placeholder='Enter monthly income']"
    )
    income_selector = "input[data-dg-monthly-income='true']"
    deadline = time.time() + timeout
    print(f"[FORM] Searching for the monthly income field (up to {timeout}s)...")

    while time.time() < deadline:
        try:
            found = driver.run_js(f"""
                var result = document.evaluate(
                    {json.dumps(income_xpath)}, document, null,
                    XPathResult.FIRST_ORDERED_NODE_TYPE, null
                );
                var input = result.singleNodeValue;
                if (!input || input.disabled) return false;
                input.setAttribute('data-dg-monthly-income', 'true');
                input.scrollIntoView({{block: 'center'}});
                return true;
            """)
            if found:
                monthly_income = (record.get("monthly_income") or "").strip()
                if not monthly_income:
                    print("[FORM] Monthly income field found, but the current record has no monthly income.")
                    return False
                focus_and_type(driver, income_selector, monthly_income, wait=10)
                filled_value = driver.run_js(
                    f"return document.querySelector({json.dumps(income_selector)}).value"
                ) or ""
                if str(filled_value).strip() != monthly_income:
                    print(f"[FORM] Monthly income fill verify failed: {filled_value!r}")
                    return False
                print("[FORM] Monthly income filled.")
                return True
        except Exception as e:
            print(f"[FORM] Monthly income field check/fill failed: {e}")
            return False
        time.sleep(0.5)

    print("[FORM] Monthly income field was not found; continuing with the normal success check.")
    return True


def click_salary_received_in_bank_if_present(driver, timeout=20) -> bool:
    """Click the Bank option in the Salary Received In section."""
    bank_xpath = selector_for_layout(
        "salary_bank_xpath",
        "//div[./label[normalize-space()='Salary Received In']]//button[normalize-space()='Bank']",
    )
    deadline = time.time() + timeout
    print(f"[FORM] Searching for the Salary Received In: Bank button (up to {timeout}s)...")

    while time.time() < deadline:
        try:
            found = driver.run_js(f"""
                var result = document.evaluate(
                    {json.dumps(bank_xpath)}, document, null,
                    XPathResult.FIRST_ORDERED_NODE_TYPE, null
                );
                var button = result.singleNodeValue;
                if (!button || button.disabled || button.getAttribute('aria-disabled') === 'true') return false;
                button.setAttribute('data-dg-salary-bank', 'true');
                button.scrollIntoView({{block: 'center'}});
                return true;
            """)
            if found:
                driver.click("button[data-dg-salary-bank='true']", wait=10)
                print("[FORM] Salary Received In: Bank selected.")
                return True
        except Exception as e:
            print(f"[FORM] Salary Received In: Bank click failed: {e}")
            return False
        time.sleep(0.5)

    print("[FORM] Salary Received In: Bank button was not found or is disabled.")
    return False


def fill_pincode_if_present(driver, record, timeout=20) -> bool:
    """Fill the exact pincode field shown after Employment Type."""
    pincode_selector = selector_for_layout(
        "pincode_css", "input[placeholder='Enter pincode']"
    )
    deadline = time.time() + timeout
    print(f"[FORM] Searching for the pincode field (up to {timeout}s)...")

    while time.time() < deadline:
        try:
            found = driver.run_js(
                f"return !!document.querySelector({json.dumps(pincode_selector)})"
            )
            if found:
                pincode = (record.get("pincode") or "").strip()
                if not pincode:
                    print("[FORM] Pincode field found, but the current record has no pincode.")
                    return False
                focus_and_type(driver, pincode_selector, pincode, wait=10)
                filled_value = driver.run_js(
                    f"return document.querySelector({json.dumps(pincode_selector)}).value"
                ) or ""
                if str(filled_value).strip() != pincode:
                    print(f"[FORM] Pincode fill verify failed: {filled_value!r}")
                    return False
                print("[FORM] Pincode filled.")
                return True
        except Exception as e:
            print(f"[FORM] Pincode field check/fill failed: {e}")
            return False
        time.sleep(0.5)

    print("[FORM] Pincode field was not found; continuing with the normal success check.")
    return True


def accept_agreement_if_present(driver, timeout=20) -> bool:
    """Check the exact agreement checkbox before final submission."""
    agreement_selector = selector_for_layout("agreement_css", "input#agreement")
    deadline = time.time() + timeout
    print(f"[FORM] Searching for the agreement checkbox (up to {timeout}s)...")

    while time.time() < deadline:
        try:
            state = driver.run_js(f"""
                var checkbox = document.querySelector({json.dumps(agreement_selector)});
                if (!checkbox) return null;
                return {{
                    visible: !!(checkbox.offsetWidth || checkbox.offsetHeight || checkbox.getClientRects().length),
                    disabled: !!checkbox.disabled,
                    checked: !!checkbox.checked
                }};
            """)
            if state and state.get("visible"):
                if state.get("disabled"):
                    print("[FORM] Agreement checkbox is disabled.")
                    return False
                if not state.get("checked"):
                    try:
                        driver.scroll_into_view(agreement_selector)
                    except Exception:
                        pass
                    driver.click(agreement_selector, wait=10)
                checked = driver.run_js(
                    f"return !!document.querySelector({json.dumps(agreement_selector)}).checked"
                )
                if not checked:
                    print("[FORM] Agreement checkbox was not checked after clicking it.")
                    return False
                print("[FORM] Agreement accepted.")
                return True
        except Exception as e:
            print(f"[FORM] Agreement checkbox check/click failed: {e}")
            return False
        time.sleep(0.5)

    print("[FORM] Agreement checkbox was not found; continuing with the normal success check.")
    return True


def click_check_eligibility_if_present(driver, timeout=20) -> bool:
    """Click the final Check Eligibility CTA using the exact provided XPath."""
    eligibility_xpath = selector_for_layout(
        "check_eligibility_xpath", "//span[normalize-space()='Check Eligibility']"
    )
    deadline = time.time() + timeout
    print(f"[FORM] Searching for the Check Eligibility button (up to {timeout}s)...")

    while time.time() < deadline:
        try:
            found = driver.run_js(f"""
                var result = document.evaluate(
                    {json.dumps(eligibility_xpath)}, document, null,
                    XPathResult.FIRST_ORDERED_NODE_TYPE, null
                );
                var target = result.singleNodeValue;
                if (!target) return false;
                if (target.disabled || target.getAttribute('aria-disabled') === 'true') return false;
                target.setAttribute('data-dg-check-eligibility', 'true');
                target.scrollIntoView({{block: 'center'}});
                return true;
            """)
            if found:
                driver.click("[data-dg-check-eligibility='true']", wait=10)
                print("[FORM] 'Check Eligibility' clicked via XPath.")
                return True
        except Exception as e:
            print(f"[FORM] Check Eligibility click failed: {e}")
            return False
        time.sleep(0.5)

    print("[FORM] Check Eligibility button was not found or is disabled.")
    return False


def fill_form(driver, record, otp_supplier=None) -> bool:
    """Current test form: mobile field followed by the loan CTA only."""
    phone_selectors = [
        *([ANDROID_SELECTOR_PROFILE["mobile_input_css"]] if IS_ANDROID_LAYOUT else []),
        'input[type="tel"][placeholder="Enter Mobile Number"]',
        "input[type='tel'][placeholder='Enter Mobile Number'][maxlength='10']",
        "input[placeholder='Enter Mobile Number' i]",
        "input[name='mobile']",
        "input[name='phone']",
        "#mobile",
        "#phone",
        "input[type='tel']",
    ]

    phone_selector = wait_for_first_selector(driver, phone_selectors, timeout=30)

    if not phone_selector:
        print("[FORM] 'Enter Mobile Number' field was not found.")
        return False

    try:
        driver.scroll_into_view(phone_selector)
    except Exception:
        pass

    try:
        # Back-navigation can retain the previous (already-used) number. Use
        # the native setter so React/Vue controlled inputs update reliably.
        cleared = driver.run_js(f"""
            var input = document.querySelector({json.dumps(phone_selector)});
            if (!input) return false;
            var setter = Object.getOwnPropertyDescriptor(
                window.HTMLInputElement.prototype, 'value'
            ).set;
            setter.call(input, '');
            input.dispatchEvent(new Event('input', {{bubbles: true}}));
            input.dispatchEvent(new Event('change', {{bubbles: true}}));
            return input.value === '';
        """)
        if not cleared:
            raise RuntimeError("Could not clear the previous mobile number")
        focus_and_type(driver, phone_selector, record["phone"], wait=10)
        filled_value = driver.run_js(
            f"return document.querySelector({json.dumps(phone_selector)}).value"
        ) or ""
        expected_digits = re.sub(r"\D", "", record["phone"])
        filled_digits = re.sub(r"\D", "", str(filled_value))
        if expected_digits not in filled_digits:
            print(f"[FORM] Mobile field fill verify failed: {filled_value!r}")
            return False
        print(f"[FORM] Mobile number filled: {record['phone']}")
    except Exception as e:
        print(f"[FORM] Mobile number fill failed: {e}")
        return False

    loan_button_xpath = selector_for_layout(
        "next_cta_xpath", "//span[normalize-space()='Get Your Loan Now']"
    )
    try:
        found = driver.run_js(f"""
            var result = document.evaluate(
                {json.dumps(loan_button_xpath)}, document, null,
                XPathResult.FIRST_ORDERED_NODE_TYPE, null
            );
            var found = result.singleNodeValue;
            if (!found) return false;
            var target = found.closest('button, a, [role="button"]') || found;
            target.setAttribute('data-dg-loan-cta', 'true');
            target.scrollIntoView({{block: 'center'}});
            return true;
        """)
        if not found:
            raise RuntimeError("XPath element not found")
        driver.click("[data-dg-loan-cta='true']", wait=10)
        clicked = True
        print("[FORM] 'Get Your Loan Now' clicked via XPath.")
    except Exception as e:
        clicked = False
        print(f"[FORM] 'Get Your Loan Now' XPath click failed: {e}")

    if not clicked:
        return False

    print("[FORM] Loan CTA clicked. Waiting for the success/OTP screen...")
    if not fill_otp_if_present(driver, otp_supplier=otp_supplier):
        return False
    if otp_supplier and POST_OTP_SETTLE_SECONDS:
        print(f"[OTP] Waiting {POST_OTP_SETTLE_SECONDS}s after verification...")
        time.sleep(POST_OTP_SETTLE_SECONDS)
    if otp_supplier and not wait_for_post_otp_step(driver):
        return RETRY_WITH_FRESH_OTP_NUMBER
    if not fill_pan_if_present(driver, record):
        return False
    if not fill_loan_amount_if_present(driver, record):
        return False
    if not fill_email_if_present(driver, record):
        return False
    if not fill_company_name_if_present(driver, record):
        return False
    if not fill_alternate_mobile_if_present(driver, record):
        return False
    if not select_employment_type_if_present(driver, record):
        return False
    if not select_random_calendar_day_if_present(driver):
        return False
    if not fill_monthly_income_if_present(driver, record):
        return False
    if not click_salary_received_in_bank_if_present(driver):
        return False
    if not fill_pincode_if_present(driver, record):
        return False
    if not accept_agreement_if_present(driver):
        return False

    # OTP ke baad ke PAN/amount/email/etc. fields fill hone ka proof.
    capture_stage_snapshot(driver, record, "post_otp_fields_filled")

    if not click_check_eligibility_if_present(driver):
        return False

    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            url = (driver.run_js("return window.location.href") or "").lower()
            text = (driver.run_js(
                "return (document.body && document.body.innerText || '').toLowerCase()"
            ) or "")
            # This loan flow ends on the KYC gateway, not a thank-you page.
            # Do not click Verify Aadhaar: reaching this page alone is the
            # successful completion point for the automation.
            reached_kyc = (
                "kyc verification" in text and "verify aadhaar" in text
            )
            if reached_kyc:
                capture_stage_snapshot(driver, record, "final_page")
                print("[SUCCESS] Final KYC Verification page reached.")
                return True
        except Exception:
            pass
        time.sleep(1)

    capture_validation_snapshot(driver, record)
    print("[FAILED] Success signal was not found (timeout).")
    return False


def main():
    global CURRENT_IP
    campaign_schema = get_max_app_campaign() if MAX_APP_MODE else None

    print(f"\n[START] {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"[ENV] Platform : {PLATFORM} ({platform.machine()})")
    print(f"[ENV] Engine   : Botasaurus (undetected Chrome)")
    print(f"[ENV] Chrome   : {CHROMIUM_PATH or 'auto (Botasaurus default)'}")
    print(f"[ENV] Window   : {BROWSER_WINDOW_SIZE[0]}x{BROWSER_WINDOW_SIZE[1]}")
    print(f"[ENV] Layout   : {FORM_LAYOUT}")
    if IS_ANDROID_LAYOUT:
        print(f"[ENV] Android UA: {ANDROID_USER_AGENT}")
    print(f"[ENV] IP Mode  : {IP_MODE}")
    if MAX_APP_MODE:
        print("[ENV] Lead mode: Registrations App API")
    else:
        print(f"[ENV] Data mode: {DATA_MODE.upper()}")
    if TEST_CSV_MODE:
        print(f"[ENV] Test CSV : {TEST_CSV_PATH} (API fetch/status disabled, one cycle)")
    if RUN_ONCE:
        print("[ENV] Test mode: --once (exit after one cycle)")
    if IP_MODE == "proxy":
        if DIRECT_PROXY_URL:
            parsed = urlsplit(DIRECT_PROXY_URL)
            print(f"[ENV] Direct proxy: {parsed.hostname}:{parsed.port or ''}")
        else:
            print(f"[ENV] Proxy API: {PROXY_API_URL}  (scheme={PROXY_SCHEME})")
        if not DIRECT_PROXY_URL and "REPLACE-WITH-PROXY-DOMAIN" in PROXY_API_URL:
            print("[CONFIG] ⚠ PROXY_API_URL is not configured. Set PROXY_API_URL before running.")
    else:
        print(f"[ENV] ADB      : {ADB}")

    total_success = 0
    total_failed  = 0
    cycles        = 0

    while True:
        # Test mode → sirf ek cycle chala ke ruk jao
        if RUN_ONCE and cycles >= 1:
            print(f"\n[TEST] --once complete → Success={total_success} Failed={total_failed}. Exit.")
            break
        cycles += 1

        print(f"\n{'#'*55}")
        print(f"  Success={total_success}  Failed={total_failed}")
        print(f"{'#'*55}")

        # ── 1. IP / PROXY PEHLE — lead claim karne se PEHLE ───────
        acq = None
        try:
            acq = change_ip()
        except Exception as e:
            print(f"[IP] change_ip unexpected error: {e}")

        if not acq or not acq.get("ip"):
            # IP/proxy nahi mila → lead claim mat karo, retry karo
            print("[MAIN] IP/proxy is unavailable; retrying in 5 seconds...")
            time.sleep(5)
            continue

        CURRENT_IP = acq["ip"]
        proxy      = acq.get("proxy")
        print(f"[IP] Using: {CURRENT_IP}" + (f" (proxy #{proxy.get('proxyId')})" if proxy else ""))

        try:
            # ── 2. LEAD FETCH ────────────────────────────────────
            otp_rental = None
            if MAX_APP_MODE:
                claim = claim_max_app_lead(CURRENT_IP)
                if not claim:
                    break
                if claim.get("__ip_blocked__"):
                    # `finally` below releases the proxy lease. The next loop
                    # rotates IP and tries to claim again without marking a lead
                    # as failed (because no lead was leased).
                    time.sleep(2)
                    continue
                if (campaign_schema.get("provides") or {}).get("mobile_otp"):
                    otp_rental = acquire_max_app_otp()
                record = max_app_record_from_claim(claim, otp_rental)
            else:
                fetched = get_next_record()

            # Rate limit → proxy release ho jayega finally me; itne der wait karo
            if not MAX_APP_MODE and isinstance(fetched, dict) and fetched.get("__rate_limited__"):
                wait = fetched["__rate_limited__"]
                print(f"[MAIN] Rate limited; waiting {wait}s before using a new proxy...")
                time.sleep(wait)
                continue  # finally proxy reset kar dega

            if not MAX_APP_MODE and not fetched:
                print(f"[MAIN] No record available in {TEST_CSV_PATH}. Exit.")
                break

            if not MAX_APP_MODE:
                record = normalize_record(fetched)

            row_id = record.get("row_id")
            campaign_url = (
                (campaign_schema or {}).get("url") or
                ((campaign_schema or {}).get("campaign") or {}).get("url")
            )
            url = str(campaign_url or "").strip() if MAX_APP_MODE else get_form_url(record)
            url = url or FORM_URL

            if not row_id:
                print(f"[MAIN] row_id missing — skip: {record}")
                time.sleep(5)
                continue  # finally proxy reset kar dega

            if not url:
                print("[ERROR] FORM_URL or CSV 'Link' field is required. Lead was not submitted.")
                if MAX_APP_MODE:
                    cancel_max_app_otp(otp_rental)
                    release_max_app_lead(record)
                save_to_csv(record, "not_submitted_missing_url", CURRENT_IP)
                total_failed += 1
                continue

            # Current test form needs only the mobile number.
            if not record.get("phone"):
                print(f"[ERROR] Required field missing (phone): {record}")
                if MAX_APP_MODE:
                    cancel_max_app_otp(otp_rental)
                    release_max_app_lead(record)
                else:
                    update_api_status(row_id, "failed")
                save_to_csv(record, "failed", CURRENT_IP)
                total_failed += 1
                continue

            print(f"\n[ROW] id={row_id} | {record.get('fullName')} | {record.get('email')}")
            if not MAX_APP_MODE:
                print(f"[ROW] Source fields: {', '.join(sorted(map(str, fetched.keys())))}")

            # ── 3. BROWSER (Botasaurus, + proxy) → FILL ──────────
            from botasaurus.browser import Driver

            driver_kwargs = {
                # Media-heavy page (360° viewer) kabhi `load` fire nahi karta —
                # DOM interactive hote hi aage badho, warna readiness timeout.
                "wait_for_complete_page_load": False,
                "window_size": BROWSER_WINDOW_SIZE,
            }
            if IS_ANDROID_LAYOUT:
                driver_kwargs["user_agent"] = ANDROID_USER_AGENT
            # Images block karo (360° tiles + hero images = slow proxy pe bhaari)
            if BLOCK_MEDIA:
                driver_kwargs["block_images"] = True
            # Note: Botasaurus khud Chrome dhundh leta hai. Custom binary chahiye
            # to env var BOTASAURUS_CHROME / system Chrome install use karo —
            # chrome_executable_path kwarg is version me supported nahi hai.

            # Proxy mode → browser ko socketIP:socketPort pe route karo (no auth)
            if proxy:
                if proxy.get("proxy_url"):
                    driver_kwargs["proxy"] = proxy["proxy_url"]
                    parsed = urlsplit(proxy["proxy_url"])
                    print(f"[BROWSER] Direct proxy set: {parsed.hostname}:{parsed.port or ''}")
                else:
                    proxy_ep  = f"{proxy.get('socketIP')}:{proxy.get('socketPort')}"
                    driver_kwargs["proxy"] = (
                        f"{PROXY_SCHEME}://{proxy_ep}" if PROXY_SCHEME else proxy_ep
                    )
                    print(f"[BROWSER] Proxy set: {driver_kwargs['proxy']} (no auth)")

            driver  = None
            success = False
            try:
                driver = Driver(**driver_kwargs)
                driver.enable_human_mode()
                # Video / fonts / pano tiles / analytics ko URL pattern se block
                # karo — get() se PEHLE, taaki heavy requests jaayein hi na.
                if BLOCK_MEDIA:
                    try:
                        driver.block_urls(BLOCK_URL_PATTERNS)
                        print(f"[BROWSER] Blocked media/fonts/analytics ({len(BLOCK_URL_PATTERNS)} patterns)")
                    except Exception as be:
                        print(f"[BROWSER] block_urls skip: {be}")
                print("[BROWSER] Botasaurus Chrome launched")

                print(f"[BROWSER] Opening URL: {url}")
                driver.get(url)
                print("[BROWSER] URL opened; checking page load state...")
                wait_for_page_load(driver, timeout=30)
                if MAX_APP_MODE and otp_rental:
                    success = False
                    attempted_phone_numbers = {
                        re.sub(r"\D", "", str(record.get("phone") or ""))
                    }
                    attempted_phone_numbers.discard("")
                    for otp_attempt in range(1, OTP_NUMBER_ATTEMPTS + 1):
                        print(f"[OTP] Number attempt {otp_attempt}/{OTP_NUMBER_ATTEMPTS}.")
                        form_result = fill_form(
                            driver, record,
                            otp_supplier=lambda: poll_max_app_otp(otp_rental),
                        )
                        if form_result is True:
                            success = True
                            break

                        retry_after_used_number = (
                            form_result == RETRY_WITH_FRESH_OTP_NUMBER
                        )
                        retry_after_timeout = (
                            form_result is False and otp_rental.get("_timed_out")
                        )
                        if retry_after_used_number:
                            # Release both the duplicate number and this lead.
                            # The next outer cycle will claim a new lead and
                            # acquire a fresh number for that new lead.
                            cancel_max_app_otp(otp_rental)
                            release_max_app_lead(record)
                            record["_duplicate_number"] = True
                            print("[APP API] Duplicate number: released the number and current lead.")
                            break

                        if not retry_after_timeout:
                            break
                        if otp_attempt == OTP_NUMBER_ATTEMPTS:
                            print("[OTP] Fresh-number retry limit reached.")
                            break

                        # Release the old lease first. Do not acquire another
                        # number until the browser is confirmed back at the
                        # mobile step; otherwise an OTP modal can overlap it.
                        previous_phone = record.get("phone", "")
                        cancel_max_app_otp(otp_rental)
                        # A timed-out OTP may leave the UI on its OTP page.
                        driver.get(url)
                        wait_for_page_load(driver, timeout=30)

                        otp_rental = acquire_different_max_app_otp(
                            previous_phone, used_numbers=attempted_phone_numbers,
                        )
                        country_code, local_phone = split_phone_number(otp_rental["number"])
                        record["phone_raw"] = otp_rental["number"]
                        record["phone_country_code"] = country_code
                        record["phone"] = local_phone
                        attempted_phone_numbers.add(local_phone)
                        print(f"[OTP] Fresh number acquired: {local_phone}")
                else:
                    success = fill_form(driver, record)

                if success:
                    save_success_proof(record, CURRENT_IP)
                    if MAX_APP_MODE:
                        success = complete_max_app_lead(campaign_schema, record, otp_rental)
                    else:
                        update_api_status(row_id, "success")
                    if success:
                        save_to_csv(record, "success", CURRENT_IP)
                        total_success += 1
                    else:
                        if MAX_APP_MODE:
                            cancel_max_app_otp(otp_rental)
                            release_max_app_lead(record)
                        save_to_csv(record, "complete_failed", CURRENT_IP)
                        total_failed += 1
                else:
                    if MAX_APP_MODE:
                        if record.get("_duplicate_number"):
                            save_to_csv(record, "released_duplicate", CURRENT_IP)
                            print("[MAIN] Duplicate number: lead released; requesting a new lead next.")
                        else:
                            cancel_max_app_otp(otp_rental)
                            release_max_app_lead(record)
                            save_to_csv(record, "failed", CURRENT_IP)
                            total_failed += 1
                    else:
                        update_api_status(row_id, "failed")
                        save_to_csv(record, "failed", CURRENT_IP)
                        total_failed += 1

            except Exception as e:
                print(f"[ERROR] {e}")
                if driver:
                    capture_stage_snapshot(driver, record, "browser_error")
                if MAX_APP_MODE:
                    try:
                        cancel_max_app_otp(otp_rental)
                        release_max_app_lead(record)
                    except Exception as release_error:
                        print(f"[APP API] Release after error failed: {release_error}")
                else:
                    update_api_status(row_id, "failed")
                save_to_csv(record, "failed", CURRENT_IP)
                total_failed += 1

            finally:
                if driver:
                    try:
                        # This finally block runs for success, form failure,
                        # and unexpected browser errors.
                        clear_browser_session_data(driver)
                    finally:
                        try:
                            driver.close()
                        except Exception:
                            pass

            print(f"\n  [ROW {row_id}] {record.get('fullName')}: {'SUCCESS' if success else 'FAILED'} | IP: {CURRENT_IP} | {datetime.now().strftime('%H:%M:%S')}")

        finally:
            # ── 4. RESET PROXY — har cycle ke aakhir me (proxy mode) ──
            if proxy:
                reset_proxy(proxy)

        time.sleep(random.uniform(2, 4))


if __name__ == "__main__":
    main()
    
