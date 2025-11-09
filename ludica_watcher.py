#!/usr/bin/env python3
"""
ludica_watcher_pushmark.py

- Detects new training cards on https://www.leden.ludica.nl/training/free
- Sends push notifications via Pushmark for new trainings
- Persists seen training ids in known_trainings.json
- Automatically logs in to refresh cookies
"""

import os
import json
import hashlib
import time
import requests
from pathlib import Path
from bs4 import BeautifulSoup
import re
from typing import List, Dict, Optional

# ---------- CONFIG ----------
LOGIN_URL = "https://www.leden.ludica.nl/login"
TRAINING_URL = "https://www.leden.ludica.nl/training/free"
USERNAME = os.environ.get("LUDICA_MAIL")
PASSWORD = os.environ.get("LUDICA_PASS")
PUSHMARK_WEBHOOK = os.environ.get("PUSHMARK_WEBHOOK")
WATCH_INTERVAL = int(os.environ.get("WATCH_INTERVAL", "300"))
KNOWN_PATH = Path("known_trainings.json")

if not USERNAME or not PASSWORD or not PUSHMARK_WEBHOOK:
    raise ValueError("Set LUDICA_USER, LUDICA_PASS, and PUSHMARK_WEBHOOK environment variables")

# ---------- UTIL ----------
def sha1_hex(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()

def load_known() -> List[str]:
    if KNOWN_PATH.exists():
        if KNOWN_PATH.is_dir():
            raise ValueError(f"{KNOWN_PATH} exists as a directory, expected a file")
        try:
            return json.loads(KNOWN_PATH.read_text(encoding="utf-8"))
        except Exception:
            return []
    # Create the file if it doesn't exist yet
    KNOWN_PATH.write_text("[]", encoding="utf-8")
    return []

def save_known(ids: List[str]):
    KNOWN_PATH.write_text(json.dumps(ids, indent=2), encoding="utf-8")

# ---------- LOGIN ----------
def login_session() -> requests.Session:
    """Logs in to Ludica and returns a session with valid cookies."""
    session = requests.Session()
    headers = {"User-Agent": "Mozilla/5.0", "Referer": LOGIN_URL}
    r = session.get(LOGIN_URL, headers=headers)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    csrf_input = soup.find("input", {"name": "_token"})
    if not csrf_input:
        raise ValueError("Could not find CSRF token on login page")
    csrf_token = csrf_input["value"]
    payload = {"email": USERNAME, "password": PASSWORD, "_token": csrf_token}
    r = session.post(LOGIN_URL, data=payload, headers=headers)
    r.raise_for_status()
    cookies = session.cookies.get_dict()
    if "ludica_session" not in cookies:
        raise ValueError("Login failed. Check credentials or site changes.")
    return session

# ---------- FETCH & PARSE ----------
SCHEDULE_RE = re.compile(r"""
    (?P<weekday>\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun|Ma|Di|Wo|Do|Vr|Za|Zo)\b)
    \s+
    (?P<day>\d{1,2})
    \s+
    (?P<month>[A-Za-z]{3,9})
    (?:\s+Training)?
    \s+
    (?P<time>\d{1,2}:\d{2}\s*-\s*\d{1,2}:\d{2})
    [\s\S]*?
    Type\s*[:]\s*(?P<type>.*?)(?=\s+Level\b)
    [\s\S]*?
    Level\s*[:]?\s*(?P<level_from>\d+)\s*-\s*(?P<level_to>\d+)
""", re.IGNORECASE | re.VERBOSE)

def fetch_trainings(session: requests.Session) -> List[str]:
    r = session.get(TRAINING_URL, timeout=20)
    r.raise_for_status()
    soup = BeautifulSoup(r.content, "html.parser")
    cards = soup.find_all("div", class_="training--card")
    trainings = []
    for card in cards:
        text = ' '.join(card.get_text(separator=' ', strip=True).split())
        trainings.append(text)
    return trainings

def extract_schedule(text: str) -> Optional[Dict]:
    m = SCHEDULE_RE.search(text)
    if not m:
        return None
    data = {k: (v.strip() if v else "") for k, v in m.groupdict().items()}
    data['month'] = data['month'].capitalize()[:3]
    wd_map = {
        "ma": "Mon", "di": "Tue", "wo": "Wed", "do": "Thu", "vr": "Fri", "za": "Sat", "zo": "Sun",
        "mon": "Mon", "tue": "Tue", "wed": "Wed", "thu": "Thu", "fri": "Fri", "sat": "Sat", "sun": "Sun"
    }
    wd_key = data['weekday'][:3].lower()
    data['weekday'] = wd_map.get(wd_key, data['weekday'].capitalize()[:3])
    data['raw'] = text
    return data

def normalize_id(parsed: Dict) -> str:
    if parsed and parsed.get("weekday") and parsed.get("day") and parsed.get("month") and parsed.get("time"):
        s = f"{parsed['weekday']}|{parsed['day']}{parsed['month']}|{parsed['time']}|{parsed.get('type','')}"
        return sha1_hex(s)
    return sha1_hex(parsed.get("raw",""))

def format_for_notification(parsed: Dict) -> str:
    if not parsed:
        return ""
    parts = [f"{parsed['weekday']} {parsed['day']} {parsed['month']}", parsed['time']]
    if parsed.get('type'):
        parts.append(f"Type: {parsed['type']}")
    if parsed.get('level_from'):
        parts.append(f"Level: {parsed['level_from']} - {parsed['level_to']}")
    return " · ".join(parts)

# ---------- PUSHMARK ----------
def notify_pushmark(message: str, title: str = "New Ludica training", type_: str = "info") -> bool:
    data = {"message": f"{title}: {message}", "type": type_}
    try:
        r = requests.post(PUSHMARK_WEBHOOK, json=data, timeout=8)
        if 200 <= r.status_code < 300:
            print("📲 Pushmark notification sent!")
            return True
        else:
            print("Pushmark failed:", r.status_code, r.text)
            return False
    except Exception as e:
        print("Pushmark exception:", e)
        return False

# ---------- MAIN ----------
def run_once():
    try:
        session = login_session()
    except Exception as e:
        print("Login failed:", e)
        notify_pushmark(f"Login failed: {e}", title="Ludica watcher error", type_="error")
        return

    try:
        cards = fetch_trainings(session)
    except Exception as e:
        print("Failed to fetch trainings:", e)
        notify_pushmark(f"Error fetching trainings: {e}", title="Ludica watcher error", type_="error")
        return

    parsed_list = []
    ids = []
    for card in cards:
        parsed = extract_schedule(card)
        if parsed:
            parsed_list.append(parsed)
            ids.append(normalize_id(parsed))

    known = load_known()
    new_count = 0

    for parsed, id_ in zip(parsed_list, ids):
        if id_ not in known:
            new_count += 1
            body = format_for_notification(parsed)
            title = "New Ludica training"
            print("New training ->", body)
            ok = notify_pushmark(body, title=title)
            if ok:
                print("Pushmark: sent")
            else:
                print("Pushmark: failed")

    save_known(ids)
    print(f"Done. {new_count} new trainings notified. Stored {len(ids)} known ids.")

if __name__ == "__main__":
    while True:
        try:
            print(time.strftime("%Y-%m-%d %H:%M:%S"), "Fetching training cards...")
            run_once()
        except Exception as e:
            print(time.strftime("%Y-%m-%d %H:%M:%S"), "Unexpected error:", e)
            notify_pushmark(f"Unexpected error: {e}", title="Ludica watcher error", type_="error")
        time.sleep(WATCH_INTERVAL)

