import argparse
import json
import os
import time
from datetime import datetime, timezone
from urllib.parse import quote

import requests

RIOT_API_KEY = os.getenv("RIOT_API_KEY", "").strip()
HENRIK_API_KEY = os.getenv("HENRIK_API_KEY", "").strip()
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip()

PLAYERS_FILE = "players.json"
HISTORY_FILE = "history.json"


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
    key = f"{player['riot_name']}#{player['riot_tag']}"
    region = player.get("val_region", "na")
    url = (
        f"https://api.henrikdev.xyz/valorant/v4/matches/"
        f"{region}/pc/{quote(player['riot_name'])}/{quote(player['riot_tag'])}?size=10"
    )
    resp = requests.get(url, headers={"Authorization": HENRIK_API_KEY}, timeout=15)
    if resp.status_code != 200:
        print(f"[VAL] Match list failed for {key}: {resp.status_code}")
        return

    for match in resp.json().get("data", []):
        meta = match.get("metadata", {})
        mid = meta.get("match_id")
        if not mid:
            continue
        entry_key = f"{key}:valorant:{mid}"
        if entry_key in history["matches"]:
            continue

        length_ms = meta.get("game_length_in_ms", 0)
        duration = int(length_ms // 1000) if length_ms else 0

        started_str = meta.get("started_at")
        if started_str:
            start_ts = int(datetime.fromisoformat(started_str.replace("Z", "+00:00")).timestamp())
        else:
            start_ts = int(time.time())

        history["matches"][entry_key] = {
            "player": key,
            "game": "valorant",
            "started_at": start_ts,
            "duration_sec": duration,
        }


def post_leaderboard(players: list[dict], history: dict, days: int = 7):
    if not DISCORD_WEBHOOK_URL:
        print("DISCORD_WEBHOOK_URL is not set; skipping post.")
        return

    cutoff = int(time.time()) - (days * 86400)
    stats = {}
    for p in players:
        key = f"{p['riot_name']}#{p['riot_tag']}"
        stats[key] = {
            "name": p["display_name"],
            "lol_sec": 0,
            "lol_games": 0,
            "val_sec": 0,
            "val_games": 0,
        }

    for m in history["matches"].values():
        if m["started_at"] < cutoff or m["player"] not in stats:
            continue
        s = stats[m["player"]]
        if m["game"] == "lol":
            s["lol_sec"] += m["duration_sec"]
            s["lol_games"] += 1
        elif m["game"] == "valorant":
            s["val_sec"] += m["duration_sec"]
            s["val_games"] += 1

    ranked = sorted(
        stats.values(),
        key=lambda x: x["lol_sec"] + x["val_sec"],
        reverse=True,
    )

    lines = []
    for idx, s in enumerate(ranked, start=1):
        total_sec = s["lol_sec"] + s["val_sec"]
        lines.append(
            f"**{idx}. {s['name']}** — `{fmt_duration(total_sec)}` total\n"
            f"   • LoL: `{fmt_duration(s['lol_sec'])}` ({s['lol_games']} games) | "
            f"VAL: `{fmt_duration(s['val_sec'])}` ({s['val_games']} games)"
        )

    embed = {
        "title": f"🏆 Weekly Game Time Leaderboard (Last {days} Days)",
        "description": "\n\n".join(lines) if lines else "No matches recorded this week.",
        "color": 5793266,
        "footer": {
            "text": f"True in-game time only • Updated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"
        },
    }

    resp = requests.post(DISCORD_WEBHOOK_URL, json={"embeds": [embed]}, timeout=15)
    resp.raise_for_status()
    print("Leaderboard posted to Discord.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--post", action="store_true", help="Post weekly leaderboard to Discord")
    parser.add_argument("--days", type=int, default=7, help="Lookback window in days")
    args = parser.parse_args()

    players = load_json(PLAYERS_FILE, [])
    history = load_json(HISTORY_FILE, {"puuids": {}, "matches": {}})

    for p in players:
        fetch_lol_matches(p, history)
        fetch_val_matches(p, history)

    save_json(HISTORY_FILE, history)

    if args.post:
        post_leaderboard(players, history, days=args.days)


if __name__ == "__main__":
    main()
