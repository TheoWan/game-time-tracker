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


def fmt_games(count: int) -> str:
    return f"{count} game" if count == 1 else f"{count} games"


def get_lol_puuid(name: str, tag: str, routing: str) -> str | None:
    if not RIOT_API_KEY:
        return None
    url = f"https://{routing}.api.riotgames.com/riot/account/v1/accounts/by-riot-id/{quote(name)}/{quote(tag)}"
    resp = requests.get(url, headers={"X-Riot-Token": RIOT_API_KEY}, timeout=15)
    if resp.status_code == 200:
        return resp.json().get("puuid")
    print(f"[LoL] PUUID lookup failed for {name}#{tag}: {resp.status_code} | {resp.text}")
    print(f"[LoL] Key check: starts_with_RGAPI={RIOT_API_KEY.startswith('RGAPI-')}, length={len(RIOT_API_KEY)}")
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


def post_leaderboard(players: list[dict], history: dict):
    if not DISCORD_WEBHOOK_URL:
        print("DISCORD_WEBHOOK_URL is not set; skipping post.")
        return

    now_local = datetime.now(LOCAL_TZ)
    year = now_local.year
    year_start = datetime(year, 1, 1, tzinfo=LOCAL_TZ)
    year_start_ts = int(year_start.timestamp())
    week_cutoff_ts = int(time.time()) - (7 * 86400)

    days_elapsed = (now_local.date() - year_start.date()).days + 1
    is_leap = (year % 4 == 0 and year % 100 != 0) or (year % 400 == 0)
    days_in_year = 366 if is_leap else 365

    pace_budget_sec = days_elapsed * DAILY_LIMIT_SEC
    annual_budget_sec = days_in_year * DAILY_LIMIT_SEC

    # Group all accounts sharing the same display_name, while keeping per-account totals
    stats = {}
    account_to_owner = {}
    for p in players:
        key = f"{p['riot_name']}#{p['riot_tag']}"
        owner = p["display_name"].strip()
        account_to_owner[key] = owner
        if owner not in stats:
            stats[owner] = {
                "name": owner,
                "lol_sec": 0,
                "lol_games": 0,
                "val_sec": 0,
                "val_games": 0,
                "week_sec": 0,
                "accounts": {},
            }
        stats[owner]["accounts"][key] = {
            "lol_sec": 0,
            "lol_games": 0,
            "val_sec": 0,
            "val_games": 0,
        }

    for m in history["matches"].values():
        acc_key = m["player"]
        owner = account_to_owner.get(acc_key)
        if not owner:
            continue
        s = stats[owner]
        a = s["accounts"][acc_key]
        if m["started_at"] >= year_start_ts:
            if m["game"] == "lol":
                s["lol_sec"] += m["duration_sec"]
                s["lol_games"] += 1
                a["lol_sec"] += m["duration_sec"]
                a["lol_games"] += 1
            elif m["game"] == "valorant":
                s["val_sec"] += m["duration_sec"]
                s["val_games"] += 1
                a["val_sec"] += m["duration_sec"]
                a["val_games"] += 1
        if m["started_at"] >= week_cutoff_ts:
            s["week_sec"] += m["duration_sec"]

    ranked = sorted(
        stats.values(),
        key=lambda x: x["lol_sec"] + x["val_sec"],
        reverse=True,
    )

    any_over_pace = False
    lines = []
    for s in ranked:
        total_sec = s["lol_sec"] + s["val_sec"]
        avg_per_day = total_sec // days_elapsed
        diff_sec = pace_budget_sec - total_sec
        annual_left_sec = annual_budget_sec - total_sec

        if diff_sec >= 0:
            pace_status = f"✅ **Under pace** (`+{fmt_duration(diff_sec)}` banked)"
        else:
            any_over_pace = True
            pace_status = f"🚨 **Over pace** (`-{fmt_duration(abs(diff_sec))}` over limit)"

        block = (
            f"### {s['name']} — `{fmt_duration(total_sec)}` YTD (`{fmt_duration(avg_per_day)}`/day)\n"
            f"> {pace_status}\n"
            f"> **League of Legends:** `{fmt_duration(s['lol_sec'])}` ({fmt_games(s['lol_games'])}) • "
            f"**Valorant:** `{fmt_duration(s['val_sec'])}` ({fmt_games(s['val_games'])})\n"
            f"> **Last 7 Days:** `{fmt_duration(s['week_sec'])}` • "
            f"**{year} Budget Left:** `{fmt_duration(annual_left_sec)}` / `{days_in_year}h`"
        )

        # Show individual account breakdown when a player has multiple accounts
        if len(s["accounts"]) > 1:
            acc_lines = ["\n**Accounts**"]
            sorted_accs = sorted(
                s["accounts"].items(),
                key=lambda item: item[1]["lol_sec"] + item[1]["val_sec"],
                reverse=True,
            )
            for acc_key, a in sorted_accs:
                acc_total = a["lol_sec"] + a["val_sec"]
                acc_lines.append(
                    f"> **{acc_key}** — `{fmt_duration(acc_total)}`\n"
                    f"> \u2003League of Legends: `{fmt_duration(a['lol_sec'])}` ({fmt_games(a['lol_games'])}) • "
                    f"Valorant: `{fmt_duration(a['val_sec'])}` ({fmt_games(a['val_games'])})"
                )
            block += "\n" + "\n".join(acc_lines)

        lines.append(block)

    embed = {
        "title": f"📅 {year} Game Time Tracker (Day {days_elapsed}/{days_in_year} • 1h/day Cap)",
        "description": "\n\n".join(lines) if lines else "No players configured.",
        "color": 15548997 if any_over_pace else 5763719,
        "footer": {
            "text": f"True in-game time only • Updated {now_local.strftime('%Y-%m-%d %I:%M %p %Z')}"
        },
    }

    resp = requests.post(DISCORD_WEBHOOK_URL, json={"embeds": [embed]}, timeout=15)
    resp.raise_for_status()
    print("Yearly tracker posted to Discord.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--post", action="store_true", help="Post yearly tracker to Discord")
    args = parser.parse_args()

    players = load_json(PLAYERS_FILE, [])
    history = load_json(HISTORY_FILE, {"puuids": {}, "matches": {}})

    for p in players:
        fetch_lol_matches(p, history)
        fetch_val_matches(p, history)

    save_json(HISTORY_FILE, history)

    if args.post:
        post_leaderboard(players, history)


if __name__ == "__main__":
    main()
