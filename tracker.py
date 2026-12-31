import argparse
import json
import os
import time
from datetime import datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

RIOT_API_KEY = os.getenv("RIOT_API_KEY", "").strip()
HENRIK_API_KEY = os.getenv("HENRIK_API_KEY", "").strip()
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip()

PLAYERS_FILE = "players.json"
HISTORY_FILE = "history.json"
LOCAL_TZ = ZoneInfo("America/Chicago")
DAILY_LIMIT_SEC = 3600  # 1 hour per day


def load_json(path: str, default):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: str, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def fmt_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    hours, rem = divmod(seconds, 3600)
    mins = rem // 60
    return f"{hours}h {mins:02d}m"


def get_lol_puuid(name: str, tag: str, routing: str) -> str | None:
    if not RIOT_API_KEY:
        return None
    url = f"https://{routing}.api.riotgames.com/riot/account/v1/accounts/by-riot-id/{quote(name)}/{quote(tag)}"
    resp = requests.get(url, headers={"X-Riot-Token": RIOT_API_KEY}, timeout=15)
    if resp.status_code == 200:
        return resp.json().get("puuid")
    print(f"[LoL] PUUID lookup failed for {name}#{tag}: {resp.status_code}")
    return None


def fetch_lol_matches(player: dict, history: dict):
    if not RIOT_API_KEY:
        return
    key = f"{player['riot_name']}#{player['riot_tag']}"
    puuid = history["puuids"].get(key)
    routing = player.get("lol_routing", "americas")

    if not puuid:
        puuid = get_lol_puuid(player["riot_name"], player["riot_tag"], routing)
        if not puuid:
            return
        history["puuids"][key] = puuid

    headers = {"X-Riot-Token": RIOT_API_KEY}
    ids_url = f"https://{routing}.api.riotgames.com/lol/match/v5/matches/by-puuid/{puuid}/ids?start=0&count=15"
    resp = requests.get(ids_url, headers=headers, timeout=15)
    if resp.status_code != 200:
        print(f"[LoL] Match list failed for {key}: {resp.status_code}")
        return

    for mid in resp.json():
        entry_key = f"{key}:lol:{mid}"
        if entry_key in history["matches"]:
            continue
        m_url = f"https://{routing}.api.riotgames.com/lol/match/v5/matches/{mid}"
        m_resp = requests.get(m_url, headers=headers, timeout=15)
        if m_resp.status_code == 200:
            info = m_resp.json().get("info", {})
            duration = int(info.get("gameDuration", 0))
            start_ts = int(info.get("gameStartTimestamp", 0) // 1000)
            history["matches"][entry_key] = {
                "player": key,
                "game": "lol",
                "started_at": start_ts,
                "duration_sec": duration,
            }
        time.sleep(0.2)


def fetch_val_matches(player: dict, history: dict):
    if not HENRIK_API_KEY:
        return
    key = f"{player['riot_name']}#{player['riot
