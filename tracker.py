import argparse
import json
import os
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

RIOT_API_KEY = os.getenv("RIOT_API_KEY", "").strip()
TFT_API_KEY = os.getenv("TFT_API_KEY", "").strip() or RIOT_API_KEY
HENRIK_API_KEY = os.getenv("HENRIK_API_KEY", "").strip()
OSU_CLIENT_ID = os.getenv("OSU_CLIENT_ID", "").strip()
OSU_CLIENT_SECRET = os.getenv("OSU_CLIENT_SECRET", "").strip()
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
DASHBOARD_URL = "https://theowan.github.io/game-time-tracker/"

PLAYERS_FILE = "players.json"
HISTORY_FILE = "history.json"
SUMMARY_FILE = "summary.json"
LOCAL_TZ = ZoneInfo("America/Chicago")
DAILY_LIMIT_SEC = 3600  # 1 hour per day
LIMIT_PLAYER_NAME = "Theo"  # Only this player tracks the 1h/day bet
BET_START_DATE = date(2027, 9, 25)
BET_END_DATE = date(2028, 9, 25)
BET_TOTAL_DAYS = (BET_END_DATE - BET_START_DATE).days  # 366 days (2028 is a leap year)
BET_CHALLENGERS = 2
BET_STAKE_EACH = 1000
BET_TOTAL_STAKE = BET_CHALLENGERS * BET_STAKE_EACH
LOL_RANKED_QUEUES = {420, 440}  # Ranked Solo/Duo, Ranked Flex
LOL_ARAM_QUEUE = 450
TFT_RANKED_QUEUES = {1100}  # Ranked TFT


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


def fmt_kda(kills: int, deaths: int, assists: int) -> str:
    if deaths == 0:
        return "Perfect KDA"
    return f"{(kills + assists) / deaths:.2f} KDA"


def fmt_placement(n: int | None) -> str | None:
    if not isinstance(n, int) or n <= 0:
        return None
    suffix = {1: "st", 2: "nd", 3: "rd"}.get(n if n < 20 else n % 10, "th")
    return f"{n}{suffix}"


def clean_champ(value) -> str | None:
    if isinstance(value, dict):
        value = value.get("name")
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
    return None


def needs_lol_repair(existing: dict | None, backfill: bool) -> bool:
    if not existing:
        return True
    if not backfill:
        return False
    return existing.get("champ") in (None, "") or "queue_id" not in existing


def needs_val_repair(existing: dict | None, backfill: bool) -> bool:
    if not existing:
        return True
    if not backfill:
        return False
    return existing.get("champ") in (None, "")


def needs_tft_repair(existing: dict | None, backfill: bool) -> bool:
    if not existing:
        return True
    if not backfill:
        return False
    return existing.get("champ") in (None, "") or "queue_id" not in existing


def riot_get(url: str, headers: dict, max_retries: int = 5):
    for _ in range(max_retries):
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code == 429:
            retry_after = int(resp.headers.get("Retry-After", 10)) + 1
            print(f"[Riot] Rate limited (429). Sleeping {retry_after}s...", flush=True)
            time.sleep(retry_after)
            continue
        return resp
    return resp


def val_get(url: str, headers: dict, max_retries: int = 5):
    for attempt in range(max_retries):
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code == 429:
            reset_hdr = resp.headers.get("x-ratelimit-reset") or resp.headers.get("Retry-After")
            try:
                wait_sec = int(float(reset_hdr)) + 2 if reset_hdr else min(65, 20 * (attempt + 1))
            except (TypeError, ValueError):
                wait_sec = min(65, 20 * (attempt + 1))
            wait_sec = max(15, min(wait_sec, 70))
            print(f"[VAL] Rate limited (429). Sleeping {wait_sec}s...", flush=True)
            time.sleep(wait_sec)
            continue
        return resp
    return resp


def get_osu_token() -> str | None:
    if not OSU_CLIENT_ID or not OSU_CLIENT_SECRET:
        return None
    resp = requests.post(
        "https://osu.ppy.sh/oauth/token",
        json={
            "client_id": int(OSU_CLIENT_ID),
            "client_secret": OSU_CLIENT_SECRET,
            "grant_type": "client_credentials",
            "scope": "public",
        },
        timeout=15,
    )
    if resp.status_code == 200:
        return resp.json().get("access_token")
    print(f"[osu!] OAuth token failed: {resp.status_code} | {resp.text}", flush=True)
    return None


def fetch_osu_stats(player: dict, history: dict, osu_token: str | None):
    osu_id = player.get("osu_id")
    if not osu_id or not osu_token:
        return
    key = f"{player['riot_name']}#{player['riot_tag']}"
    mode = player.get("osu_mode", "osu")
    url = f"https://osu.ppy.sh/api/v2/users/{osu_id}/{mode}?key=id"
    resp = requests.get(
        url,
        headers={"Authorization": f"Bearer {osu_token}", "Accept": "application/json"},
        timeout=15,
    )
    if resp.status_code != 200:
        print(f"[osu!] Profile lookup failed for {key} (id={osu_id}): {resp.status_code}", flush=True)
        return

    data = resp.json()
    stats = data.get("statistics", {})
    play_time = int(stats.get("play_time", 0))
    play_count = int(stats.get("play_count", 0))
    pp = stats.get("pp")
    global_rank = stats.get("global_rank")

    if global_rank and pp is not None:
        history.setdefault("ranks", {}).setdefault(key, {})["osu"] = f"#{int(global_rank):,} ({float(pp):,.0f}pp)"
    elif pp is not None:
        history.setdefault("ranks", {}).setdefault(key, {})["osu"] = f"{float(pp):,.0f}pp"

    osu_state = history.setdefault("osu_state", {})
    prev = osu_state.get(key)

    if prev is None:
        osu_state[key] = {"play_time": play_time, "play_count": play_count, "osu_id": osu_id}
        print(f"[osu!] Baseline saved for {key} (id={osu_id}): {fmt_duration(play_time)} lifetime.", flush=True)
        return

    delta_sec = play_time - int(prev.get("play_time", play_time))
    delta_plays = max(0, play_count - int(prev.get("play_count", play_count)))

    if delta_sec > 0:
        now_ts = int(time.time())
        entry_key = f"{key}:osu:{now_ts}"
        label = f"{delta_plays} plays" if delta_plays > 0 else "osu! session"
        history["matches"][entry_key] = {
            "player": key,
            "game": "osu",
            "started_at": now_ts,
            "duration_sec": delta_sec,
            "ranked": False,
            "won": None,
            "champ": label,
            "kills": 0,
            "deaths": 0,
            "assists": 0,
        }
        print(f"[osu!] Logged +{fmt_duration(delta_sec)} ({label}) for {key}.", flush=True)

    osu_state[key] = {"play_time": play_time, "play_count": play_count, "osu_id": osu_id}


def get_lol_puuid(name: str, tag: str, routing: str) -> str | None:
    if not RIOT_API_KEY:
        return None
    url = f"https://{routing}.api.riotgames.com/riot/account/v1/accounts/by-riot-id/{quote(name)}/{quote(tag)}"
    resp = riot_get(url, headers={"X-Riot-Token": RIOT_API_KEY})
    if resp.status_code == 200:
        return resp.json().get("puuid")
    print(f"[Riot] PUUID lookup failed for {name}#{tag}: {resp.status_code} | {resp.text}", flush=True)
    return None


def fetch_lol_rank(player: dict, history: dict):
    if not RIOT_API_KEY:
        return
    key = f"{player['riot_name']}#{player['riot_tag']}"
    puuid = history["puuids"].get(key)
    if not puuid:
        return
    platform = player.get("lol_platform", "na1")
    url = f"https://{platform}.api.riotgames.com/lol/league/v4/entries/by-puuid/{puuid}"
    resp = riot_get(url, headers={"X-Riot-Token": RIOT_API_KEY})
    if resp.status_code != 200:
        print(f"[LoL] Rank lookup failed for {key}: {resp.status_code}", flush=True)
        return

    entries = resp.json()
    solo = next((e for e in entries if e.get("queueType") == "RANKED_SOLO_5x5"), None)
    flex = next((e for e in entries if e.get("queueType") == "RANKED_FLEX_SR"), None)
    chosen = solo or flex
    if chosen:
        tier = str(chosen.get("tier", "")).title()
        rank = chosen.get("rank", "")
        lp = chosen.get("leaguePoints", 0)
        if tier in {"Master", "Grandmaster", "Challenger"}:
            rank_str = f"{tier} {lp} LP"
        else:
            rank_str = f"{tier} {rank} {lp} LP"
        history.setdefault("ranks", {}).setdefault(key, {})["lol"] = rank_str


def fetch_tft_rank(player: dict, history: dict):
    if not TFT_API_KEY:
        return
    key = f"{player['riot_name']}#{player['riot_tag']}"
    puuid = history["puuids"].get(key)
    if not puuid:
        return
    platform = player.get("lol_platform", "na1")
    url = f"https://{platform}.api.riotgames.com/tft/league/v1/by-puuid/{puuid}"
    resp = riot_get(url, headers={"X-Riot-Token": TFT_API_KEY})
    if resp.status_code != 200:
        return

    entries = resp.json()
    ranked = next((e for e in entries if e.get("queueType") == "RANKED_TFT"), None)
    if ranked:
        tier = str(ranked.get("tier", "")).title()
        rank = ranked.get("rank", "")
        lp = ranked.get("leaguePoints", 0)
        if tier in {"Master", "Grandmaster", "Challenger"}:
            rank_str = f"{tier} {lp} LP"
        else:
            rank_str = f"{tier} {rank} {lp} LP"
        history.setdefault("ranks", {}).setdefault(key, {})["tft"] = rank_str


def fetch_val_rank(player: dict, history: dict):
    if not HENRIK_API_KEY:
        return
    key = f"{player['riot_name']}#{player['riot_tag']}"
    region = player.get("val_region", "na")
    url = (
        f"https://api.henrikdev.xyz/valorant/v3/mmr/"
        f"{region}/pc/{quote(player['riot_name'])}/{quote(player['riot_tag'])}"
    )
    resp = val_get(url, headers={"Authorization": HENRIK_API_KEY})
    if resp.status_code != 200:
        return

    current = resp.json().get("data", {}).get("current", {})
    tier_name = current.get("tier", {}).get("name")
    rr = current.get("rr")
    if tier_name and tier_name.lower() != "unrated":
        rank_str = f"{tier_name} ({rr} RR)" if rr is not None else tier_name
        history.setdefault("ranks", {}).setdefault(key, {})["valorant"] = rank_str


def _extract_lol_participant(participants: list[dict], puuid: str | None, riot_name: str, riot_tag: str):
    for part in participants:
        if puuid and part.get("puuid") == puuid:
            return part
    target_name = riot_name.lower()
    target_tag = riot_tag.lower()
    for part in participants:
        if (
            str(part.get("riotIdGameName", "")).lower() == target_name
            and str(part.get("riotIdTagline", "")).lower() == target_tag
        ):
            return part
    return None


def fetch_lol_matches(player: dict, history: dict, target_year: int, backfill: bool = False):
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

    year_start_ts = int(datetime(target_year, 1, 1, tzinfo=LOCAL_TZ).timestamp())
    headers = {"X-Riot-Token": RIOT_API_KEY}

    all_match_ids = []
    start = 0
    batch_size = 100

    while True:
        ids_url = (
            f"https://{routing}.api.riotgames.com/lol/match/v5/matches/by-puuid/{puuid}/ids"
            f"?startTime={year_start_ts}&start={start}&count={batch_size}"
        )
        resp = riot_get(ids_url, headers=headers)
        if resp.status_code != 200:
            print(f"[LoL] Match list failed for {key} (start={start}): {resp.status_code}", flush=True)
            break
        batch = resp.json()
        if not batch:
            break
        all_match_ids.extend(batch)
        if len(batch) < batch_size:
            break
        start += batch_size
        time.sleep(1.25)

    target_ids = [
        mid for mid in all_match_ids
        if needs_lol_repair(history["matches"].get(f"{key}:lol:{mid}"), backfill)
    ]
    if target_ids:
        print(f"[LoL] Fetching/repairing {len(target_ids)} matches for {key}...", flush=True)

    repaired = 0
    for mid in target_ids:
        entry_key = f"{key}:lol:{mid}"
        existed = entry_key in history["matches"]
        m_url = f"https://{routing}.api.riotgames.com/lol/match/v5/matches/{mid}"
        m_resp = riot_get(m_url, headers=headers)
        if m_resp.status_code == 200:
            info = m_resp.json().get("info", {})
            duration = int(info.get("gameDuration", 0))
            start_ts = int(info.get("gameStartTimestamp", 0) // 1000)
            queue_id = info.get("queueId")
            is_ranked = queue_id in LOL_RANKED_QUEUES

            part = _extract_lol_participant(
                info.get("participants", []), puuid, player["riot_name"], player["riot_tag"]
            )
            won = bool(part.get("win", False)) if part else None
            champ = clean_champ(part.get("championName")) if part else None
            kills = int(part.get("kills", 0)) if part else 0
            deaths = int(part.get("deaths", 0)) if part else 0
            assists = int(part.get("assists", 0)) if part else 0

            history["matches"][entry_key] = {
                "player": key,
                "game": "lol",
                "started_at": start_ts,
                "duration_sec": duration,
                "queue_id": queue_id,
                "ranked": is_ranked,
                "won": won,
                "champ": champ,
                "kills": kills,
                "deaths": deaths,
                "assists": assists,
            }
            if existed:
                repaired += 1
        else:
            print(f"[LoL] Match detail failed for {mid}: {m_resp.status_code}", flush=True)
        time.sleep(1.25)

    if repaired:
        print(f"[LoL] Repaired {repaired} existing matches for {key}.", flush=True)


def fetch_tft_matches(player: dict, history: dict, target_year: int, backfill: bool = False):
    if not TFT_API_KEY:
        return
    key = f"{player['riot_name']}#{player['riot_tag']}"
    puuid = history["puuids"].get(key)
    routing = player.get("lol_routing", "americas")

    if not puuid:
        puuid = get_lol_puuid(player["riot_name"], player["riot_tag"], routing)
        if not puuid:
            return
        history["puuids"][key] = puuid

    year_start_ts = int(datetime(target_year, 1, 1, tzinfo=LOCAL_TZ).timestamp())
    headers = {"X-Riot-Token": TFT_API_KEY}

    all_match_ids = []
    start = 0
    batch_size = 100

    while True:
        ids_url = (
            f"https://{routing}.api.riotgames.com/tft/match/v1/matches/by-puuid/{puuid}/ids"
            f"?startTime={year_start_ts}&start={start}&count={batch_size}"
        )
        resp = riot_get(ids_url, headers=headers)
        if resp.status_code != 200:
            if start == 0:
                print(f"[TFT] Match list failed for {key}: {resp.status_code}", flush=True)
            break
        batch = resp.json()
        if not batch:
            break
        all_match_ids.extend(batch)
        if len(batch) < batch_size:
            break
        start += batch_size
        time.sleep(1.25)

    target_ids = [
        mid for mid in all_match_ids
        if needs_tft_repair(history["matches"].get(f"{key}:tft:{mid}"), backfill)
    ]
    if target_ids:
        print(f"[TFT] Fetching/repairing {len(target_ids)} matches for {key}...", flush=True)

    repaired = 0
    for mid in target_ids:
        entry_key = f"{key}:tft:{mid}"
        existed = entry_key in history["matches"]
        m_url = f"https://{routing}.api.riotgames.com/tft/match/v1/matches/{mid}"
        m_resp = riot_get(m_url, headers=headers)
        if m_resp.status_code == 200:
            info = m_resp.json().get("info", {})
            start_ts = int(info.get("game_datetime", 0) // 1000)
            queue_id = info.get("queue_id")
            is_ranked = queue_id in TFT_RANKED_QUEUES

            part = next((p for p in info.get("participants", []) if p.get("puuid") == puuid), None)
            duration = int(part.get("time_eliminated", info.get("game_length", 0))) if part else int(info.get("game_length", 0))
            placement = part.get("placement") if part else None
            won = (placement <= 4) if isinstance(placement, int) else None
            place_str = fmt_placement(placement)
            kills = int(part.get("players_eliminated", 0)) if part else 0

            history["matches"][entry_key] = {
                "player": key,
                "game": "tft",
                "started_at": start_ts,
                "duration_sec": duration,
                "queue_id": queue_id,
                "ranked": is_ranked,
                "won": won,
                "champ": place_str,
                "kills": kills,
                "deaths": 0,
                "assists": 0,
            }
            if existed:
                repaired += 1
        else:
            print(f"[TFT] Match detail failed for {mid}: {m_resp.status_code}", flush=True)
        time.sleep(1.25)

    if repaired:
        print(f"[TFT] Repaired {repaired} existing matches for {key}.", flush=True)


def fetch_val_matches(player: dict, history: dict, target_year: int, backfill: bool = False):
    if not HENRIK_API_KEY:
        return
    if player.get("val_enabled") is False:
        return
    key = f"{player['riot_name']}#{player['riot_tag']}"
    region = player.get("val_region", "na")
    headers = {"Authorization": HENRIK_API_KEY}

    year_start_ts = int(datetime(target_year, 1, 1, tzinfo=LOCAL_TZ).timestamp())
    target_name = player["riot_name"].lower()
    target_tag = player["riot_tag"].lower()

    start = 0
    page_size = 10
    added_total = 0
    repaired_total = 0

    while start < 500:
        url = (
            f"https://api.henrikdev.xyz/valorant/v4/matches/"
            f"{region}/pc/{quote(player['riot_name'])}/{quote(player['riot_tag'])}"
            f"?size={page_size}&start={start}"
        )
        resp = val_get(url, headers=headers)
        if resp.status_code != 200:
            print(f"[VAL] Match list failed for {key} (start={start}): {resp.status_code}", flush=True)
            break

        batch = resp.json().get("data", [])
        if not batch:
            break

        new_in_batch = 0
        hit_older_year = False

        for match in batch:
            meta = match.get("metadata", {})
            mid = meta.get("match_id")
            if not mid:
                continue

            started_str = meta.get("started_at")
            if started_str:
                start_ts = int(datetime.fromisoformat(started_str.replace("Z", "+00:00")).timestamp())
            else:
                start_ts = int(time.time())

            if start_ts < year_start_ts:
                hit_older_year = True
                continue

            entry_key = f"{key}:valorant:{mid}"
            existing = history["matches"].get(entry_key)
            if not needs_val_repair(existing, backfill):
                continue

            length_ms = meta.get("game_length_in_ms", 0)
            duration = int(length_ms // 1000) if length_ms else 0

            queue = meta.get("queue", {})
            queue_id = str(queue.get("id", "")).lower()
            queue_name = str(queue.get("name", "")).lower()
            is_ranked = queue_id == "competitive" or queue_name == "competitive"

            won = None
            champ = None
            kills = deaths = assists = 0
            player_team_id = None
            for p in match.get("players", []):
                if (
                    str(p.get("name", "")).lower() == target_name
                    and str(p.get("tag", "")).lower() == target_tag
                ):
                    player_team_id = p.get("team_id")
                    champ = clean_champ(p.get("agent")) or clean_champ(p.get("character"))
                    p_stats = p.get("stats", {})
                    kills = int(p_stats.get("kills", 0))
                    deaths = int(p_stats.get("deaths", 0))
                    assists = int(p_stats.get("assists", 0))
                    break

            if player_team_id is not None:
                for team in match.get("teams", []):
                    if team.get("team_id") == player_team_id and "won" in team:
                        won = bool(team["won"])
                        break

            history["matches"][entry_key] = {
                "player": key,
                "game": "valorant",
                "started_at": start_ts,
                "duration_sec": duration,
                "ranked": is_ranked,
                "won": won,
                "champ": champ,
                "kills": kills,
                "deaths": deaths,
                "assists": assists,
            }
            if existing is None:
                new_in_batch += 1
                added_total += 1
            else:
                repaired_total += 1

        if hit_older_year or len(batch) < page_size or (not backfill and new_in_batch == 0 and repaired_total == 0):
            break

        start += page_size
        time.sleep(3.5)

    if added_total or repaired_total:
        print(f"[VAL] Added {added_total}, repaired {repaired_total} matches for {key}.", flush=True)


def fetch_val_stored_matches(player: dict, history: dict, target_year: int, backfill: bool = False):
    """Backfill/repair cached Valorant matches via HenrikDev stored-matches."""
    if not HENRIK_API_KEY:
        return
    if player.get("val_enabled") is False:
        return
    key = f"{player['riot_name']}#{player['riot_tag']}"
    region = player.get("val_region", "na")
    headers = {"Authorization": HENRIK_API_KEY}

    year_start_ts = int(datetime(target_year, 1, 1, tzinfo=LOCAL_TZ).timestamp())
    page = 1
    page_size = 50
    added_total = 0
    repaired_total = 0

    while page <= 20:
        url = (
            f"https://api.henrikdev.xyz/valorant/v1/stored-matches/"
            f"{region}/pc/{quote(player['riot_name'])}/{quote(player['riot_tag'])}"
            f"?page={page}&size={page_size}"
        )
        resp = val_get(url, headers=headers)
        if resp.status_code != 200:
            if page == 1:
                print(f"[VAL Stored] Lookup failed for {key}: {resp.status_code}", flush=True)
            break

        batch = resp.json().get("data", [])
        if not batch:
            break

        hit_older_year = False
        for match in batch:
            meta = match.get("meta", {})
            mid = meta.get("id")
            if not mid:
                continue

            started_str = meta.get("started_at")
            if not started_str:
                continue
            start_ts = int(datetime.fromisoformat(started_str.replace("Z", "+00:00")).timestamp())

            if start_ts < year_start_ts:
                hit_older_year = True
                continue

            entry_key = f"{key}:valorant:{mid}"
            existing = history["matches"].get(entry_key)
            if not needs_val_repair(existing, backfill):
                continue

            mode = str(meta.get("mode", "")).lower()
            is_ranked = mode == "competitive"

            p_stats = match.get("stats", {})
            team_name = str(p_stats.get("team", "")).lower()
            champ = clean_champ(p_stats.get("character")) or clean_champ(p_stats.get("agent"))
            kills = int(p_stats.get("kills", 0))
            deaths = int(p_stats.get("deaths", 0))
            assists = int(p_stats.get("assists", 0))

            teams = match.get("teams", {})
            red_rounds = int(teams.get("red") or 0)
            blue_rounds = int(teams.get("blue") or 0)
            total_rounds = red_rounds + blue_rounds

            won = None
            if team_name == "red" and red_rounds != blue_rounds:
                won = red_rounds > blue_rounds
            elif team_name == "blue" and red_rounds != blue_rounds:
                won = blue_rounds > red_rounds

            if total_rounds > 0:
                duration = total_rounds * 95
            elif "deathmatch" in mode or "escalation" in mode:
                duration = 480
            else:
                duration = 1800

            history["matches"][entry_key] = {
                "player": key,
                "game": "valorant",
                "started_at": start_ts,
                "duration_sec": duration,
                "ranked": is_ranked,
                "won": won,
                "champ": champ,
                "kills": kills,
                "deaths": deaths,
                "assists": assists,
            }
            if existing is None:
                added_total += 1
            else:
                repaired_total += 1

        if hit_older_year or len(batch) < page_size:
            break

        page += 1
        time.sleep(2.5)

    if added_total or repaired_total:
        print(f"[VAL Stored] Added {added_total}, repaired {repaired_total} cached matches for {key}.", flush=True)


def backfill_lol_queue_ids(players: list[dict], history: dict, target_year: int):
    if not RIOT_API_KEY:
        return
    year_start_ts = int(datetime(target_year, 1, 1, tzinfo=LOCAL_TZ).timestamp())
    year_end_ts = int(datetime(target_year + 1, 1, 1, tzinfo=LOCAL_TZ).timestamp())
    routing_by_key = {
        f"{p['riot_name']}#{p['riot_tag']}": p.get("lol_routing", "americas")
        for p in players
    }
    headers = {"X-Riot-Token": RIOT_API_KEY}
    updated = 0

    for entry_key, m in history.get("matches", {}).items():
        if m.get("game") != "lol" or "queue_id" in m:
            continue
        ts = int(m.get("started_at", 0))
        if not (year_start_ts <= ts < year_end_ts):
            continue
        parts = entry_key.split(":")
        if len(parts) < 3:
            continue
        acc_key, mid = parts[0], parts[-1]
        routing = routing_by_key.get(acc_key, "americas")
        resp = riot_get(f"https://{routing}.api.riotgames.com/lol/match/v5/matches/{mid}", headers=headers)
        if resp.status_code == 200:
            qid = resp.json().get("info", {}).get("queueId")
            m["queue_id"] = qid
            m["ranked"] = qid in LOL_RANKED_QUEUES
            updated += 1
        time.sleep(1.25)

    print(f"[LoL] Backfilled queue_id on {updated} matches for {target_year}.", flush=True)


def calc_streak(ranked_results: list[tuple[int, bool]]) -> str:
    if not ranked_results:
        return ""
    ranked_results.sort(key=lambda x: x[0])
    last_win = ranked_results[-1][1]
    streak = 0
    for _, w in reversed(ranked_results):
        if w == last_win:
            streak += 1
        else:
            break
    if streak < 2:
        return ""
    return f" • 🔥 {streak}W" if last_win else f" • ❄️ {streak}L"


def fmt_wr(wins: int, losses: int, results: list[tuple[int, bool]]) -> str:
    decided = wins + losses
    if decided == 0:
        return "`N/A`"
    wr = (wins / decided) * 100
    streak_str = calc_streak(results)
    return f"`{wr:.1f}%` ({wins}W - {losses}L){streak_str}"


def calc_clean_day_streak(daily_secs: dict, end_date: date, start_date: date) -> int:
    streak = 0
    day = end_date
    while day >= start_date:
        if daily_secs.get(day, 0) <= DAILY_LIMIT_SEC:
            streak += 1
            day -= timedelta(days=1)
        else:
            break
    return streak


def fmt_top_pick(picks: dict, label: str) -> str | None:
    if not picks:
        return None
    name, data = max(picks.items(), key=lambda kv: kv[1]["games"])
    decided = data["wins"] + data["losses"]
    wr_part = f" • {(data['wins'] / decided) * 100:.0f}% WR" if decided > 0 else ""
    kda_part = f" • {fmt_kda(data['kills'], data['deaths'], data['assists'])}"
    return f"**{label}:** {name} ({data['games']}g{wr_part}{kda_part})"


def build_profile_links(
    riot_name: str, riot_tag: str, opgg_region: str, has_lol: bool, has_val: bool, osu_id=None
) -> str:
    opgg_url = f"https://www.op.gg/summoners/{opgg_region}/{quote(riot_name)}-{quote(riot_tag)}"
    val_url = f"https://tracker.gg/valorant/profile/riot/{quote(f'{riot_name}#{riot_tag}')}/overview"
    links = []
    if has_lol or not has_val:
        links.append(f"[OP.GG]({opgg_url})")
    if has_val or not has_lol:
        links.append(f"[Tracker.gg]({val_url})")
    if osu_id:
        links.append(f"[osu!](https://osu.ppy.sh/users/{osu_id})")
    return " | ".join(links)


def clamp_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)] + "..."


def chunk_embeds_for_discord(
    embeds: list[dict], max_embeds: int = 10, max_total_chars: int = 5800
) -> list[list[dict]]:
    def embed_char_len(e: dict) -> int:
        total = len(e.get("title", "")) + len(e.get("description", ""))
        footer = e.get("footer")
        if isinstance(footer, dict):
            total += len(footer.get("text", ""))
        for f in e.get("fields", []):
            total += len(f.get("name", "")) + len(f.get("value", ""))
        return total

    batches = []
    current = []
    running = 0

    for e in embeds:
        copy_e = dict(e)
        if "description" in copy_e and isinstance(copy_e["description"], str):
            copy_e["description"] = clamp_text(copy_e["description"], 4096)
        cost = embed_char_len(copy_e)
        if current and (len(current) >= max_embeds or running + cost > max_total_chars):
            batches.append(current)
            current = []
            running = 0
        current.append(copy_e)
        running += cost

    if current:
        batches.append(current)
    return batches


def build_summary_and_embeds(players: list[dict], history: dict, target_year: int | None = None):
    now_local = datetime.now(LOCAL_TZ)
    today_date = now_local.date()
    year = target_year or now_local.year
    year_start = datetime(year, 1, 1, tzinfo=LOCAL_TZ)
    year_start_ts = int(year_start.timestamp())
    year_end_ts = int(datetime(year + 1, 1, 1, tzinfo=LOCAL_TZ).timestamp())
    today_start_ts = int(datetime(now_local.year, now_local.month, now_local.day, tzinfo=LOCAL_TZ).timestamp())
    week_cutoff_ts = int(time.time()) - (7 * 86400)

    days_in_year = 366 if ((year % 4 == 0 and year % 100 != 0) or (year % 400 == 0)) else 365
    days_elapsed = days_in_year if year < now_local.year else (today_date - year_start.date()).days + 1
    dashboard_year_url = f"{DASHBOARD_URL}?year={year}" if DASHBOARD_URL.startswith("http") else ""

    stats = {}
    account_to_owner = {}
    for p in players:
        key = f"{p['riot_name']}#{p['riot_tag']}"
        owner = p["display_name"].strip()
        account_to_owner[key] = owner
        if owner not in stats:
            stats[owner] = {
                "name": owner, "lol_sec": 0, "lol_games": 0,
                "lol_ranked_sec": 0, "lol_ranked_games": 0,
                "lol_unranked_sec": 0, "lol_unranked_games": 0,
                "lol_aram_sec": 0, "lol_aram_games": 0,
                "val_sec": 0, "val_games": 0,
                "tft_sec": 0, "tft_games": 0,
                "osu_sec": 0, "osu_sessions": 0,
                "today_sec": 0, "today_wins": 0, "today_losses": 0,
                "week_sec": 0, "week_rw": 0, "week_rl": 0,
                "lol_rw": 0, "lol_rl": 0, "lol_res": [],
                "val_rw": 0, "val_rl": 0, "val_res": [],
                "tft_rw": 0, "tft_rl": 0, "tft_res": [],
                "bet_sec": 0, "bet_daily": defaultdict(int),
                "lol_champs": {}, "val_agents": {}, "accounts": {}, "last_match": None,
            }
        stats[owner]["accounts"][key] = {
            "riot_name": p["riot_name"], "riot_tag": p["riot_tag"],
            "opgg_region": p.get("opgg_region", "na"),
            "osu_id": p.get("osu_id"),
            "lol_sec": 0, "lol_games": 0, "val_sec": 0, "val_games": 0,
            "tft_sec": 0, "tft_games": 0,
            "osu_sec": 0, "osu_sessions": 0,
        }

    shared_matches = defaultdict(dict)

    for entry_key, m in history["matches"].items():
        acc_key = m["player"]
        owner = account_to_owner.get(acc_key)
        if not owner:
            continue
        s = stats[owner]
        a = s["accounts"][acc_key]
        start_ts = m["started_at"]
        dur = m["duration_sec"]
        won = m.get("won")
        queue_id = m.get("queue_id")
        is_ranked = m.get("ranked") is not False
        local_day = datetime.fromtimestamp(start_ts, tz=LOCAL_TZ).date()

        if s["last_match"] is None or start_ts > s["last_match"]["started_at"]:
            s["last_match"] = {
                "game": m["game"], "champ": clean_champ(m.get("champ")) or "Unknown",
                "won": won, "ranked": is_ranked, "duration_sec": dur, "started_at": start_ts,
                "kda": f"{m.get('kills', 0)}/{m.get('deaths', 0)}/{m.get('assists', 0)}",
            }

        if BET_START_DATE <= local_day < BET_END_DATE:
            s["bet_sec"] += dur
            s["bet_daily"][local_day] += dur

        if year_start_ts <= start_ts < year_end_ts:
            parts = entry_key.split(":")
            if len(parts) >= 3 and won is not None and m["game"] in {"lol", "valorant"}:
                shared_matches[f"{m['game']}:{parts[-1]}"][owner] = won

            if m["game"] == "lol":
                s["lol_sec"] += dur
                s["lol_games"] += 1
                a["lol_sec"] += dur
                a["lol_games"] += 1
                if queue_id == LOL_ARAM_QUEUE:
                    s["lol_aram_sec"] += dur
                    s["lol_aram_games"] += 1
                    s["lol_unranked_sec"] += dur
                    s["lol_unranked_games"] += 1
                elif is_ranked:
                    s["lol_ranked_sec"] += dur
                    s["lol_ranked_games"] += 1
                else:
                    s["lol_unranked_sec"] += dur
                    s["lol_unranked_games"] += 1
            elif m["game"] == "valorant":
                s["val_sec"] += dur
                s["val_games"] += 1
                a["val_sec"] += dur
                a["val_games"] += 1
            elif m["game"] == "tft":
                s["tft_sec"] += dur
                s["tft_games"] += 1
                a["tft_sec"] += dur
                a["tft_games"] += 1
            elif m["game"] == "osu":
                s["osu_sec"] += dur
                s["osu_sessions"] += 1
                a["osu_sec"] += dur
                a["osu_sessions"] += 1

            if is_ranked and won is not None:
                if m["game"] == "lol":
                    s["lol_rw" if won else "lol_rl"] += 1
                    s["lol_res"].append((start_ts, won))
                elif m["game"] == "valorant":
                    s["val_rw" if won else "val_rl"] += 1
                    s["val_res"].append((start_ts, won))
                elif m["game"] == "tft":
                    s["tft_rw" if won else "tft_rl"] += 1
                    s["tft_res"].append((start_ts, won))

            champ = clean_champ(m.get("champ"))
            if champ and m["game"] in {"lol", "valorant"}:
                bucket = s["lol_champs"] if m["game"] == "lol" else s["val_agents"]
                e = bucket.setdefault(
                    champ, {"games": 0, "wins": 0, "losses": 0, "kills": 0, "deaths": 0, "assists": 0}
                )
                e["games"] += 1
                if won is True:
                    e["wins"] += 1
                elif won is False:
                    e["losses"] += 1
                e["kills"] += int(m.get("kills", 0))
                e["deaths"] += int(m.get("deaths", 0))
                e["assists"] += int(m.get("assists", 0))

        if start_ts >= today_start_ts:
            s["today_sec"] += dur
            if won is True:
                s["today_wins"] += 1
            elif won is False:
                s["today_losses"] += 1

        if start_ts >= week_cutoff_ts:
            s["week_sec"] += dur
            if is_ranked and won is not None:
                s["week_rw" if won else "week_rl"] += 1

    duo_stats = defaultdict(lambda: {"wins": 0, "games": 0})
    for owners_map in shared_matches.values():
        if len(owners_map) < 2:
            continue
        names = sorted(owners_map.keys())
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                pair = f"{names[i]} + {names[j]}"
                duo_stats[pair]["games"] += 1
                if owners_map[names[i]] and owners_map[names[j]]:
                    duo_stats[pair]["wins"] += 1

    top_duos = sorted(
        (
            {
                "pair": pair,
                "games": d["games"],
                "wins": d["wins"],
                "win_rate": round((d["wins"] / d["games"]) * 100, 1) if d["games"] else 0.0,
            }
            for pair, d in duo_stats.items()
            if d["games"] > 0
        ),
        key=lambda x: (-x["games"], -x["win_rate"], x["pair"]),
    )[:10]

    ranked_players = sorted(
        stats.values(), key=lambda x: x["lol_sec"] + x["val_sec"] + x["tft_sec"] + x["osu_sec"], reverse=True
    )
    ranks_cache = history.get("ranks", {})

    embeds = [
        {
            "title": clamp_text(f"📅 {year} Game Time Tracker (Day {days_elapsed}/{days_in_year})", 256),
            **({"url": dashboard_year_url} if dashboard_year_url else {}),
            "color": 3447003,
        }
    ]
    summary_players = {}

    for s in ranked_players:
        total_sec = s["lol_sec"] + s["val_sec"] + s["tft_sec"] + s["osu_sec"]
        is_limit = s["name"].lower() == LIMIT_PLAYER_NAME.lower()
        today_wl = f" ({s['today_wins']}W-{s['today_losses']}L)" if (s["today_wins"] + s["today_losses"]) else ""
        today_str = f"`{fmt_duration(s['today_sec'])}`{today_wl}" if s["today_sec"] > 0 else "`0h 00m` (Rest day)"

        lol_wr = fmt_wr(s["lol_rw"], s["lol_rl"], s["lol_res"])
        val_wr = fmt_wr(s["val_rw"], s["val_rl"], s["val_res"])
        tft_wr = fmt_wr(s["tft_rw"], s["tft_rl"], s["tft_res"])
        wr_parts = [f"🏆 **LoL Ranked WR:** {lol_wr}"]
        if s["val_games"] > 0 or (s["val_rw"] + s["val_rl"]) > 0:
            wr_parts.append(f"🎯 **Val Comp WR:** {val_wr}")
        if s["tft_games"] > 0 or (s["tft_rw"] + s["tft_rl"]) > 0:
            wr_parts.append(f"♟️ **TFT Top 4:** {tft_wr}")

        top_parts = [p for p in [fmt_top_pick(s["lol_champs"], "Top LoL"), fmt_top_pick(s["val_agents"], "Top Val")] if p]
        desc_lines = []
        embed_color = 3447003
        bet_status_plain = ""
        bet_over_days = 0
        bet_max_day_sec = 0

        if is_limit:
            stakes_sub = f"{BET_CHALLENGERS} challengers • ${BET_STAKE_EACH:,} USD each"
            if today_date < BET_START_DATE:
                days_until = (BET_START_DATE - today_date).days
                bet_status_plain = f"Starts Sep 25, 2027 (in {days_until} days) • Strict 1h/day (no stacking)"
                desc_lines.append(f"⏳ **1h/day Bet:** Starts `Sep 25, 2027` (in `{days_until} days`) • *No stacking*")
                desc_lines.append(f"💰 **Stakes:** `±${BET_TOTAL_STAKE:,} USD` ({stakes_sub})")
                embed_color = 5763719
            else:
                eval_end = min(today_date, BET_END_DATE - timedelta(days=1))
                cur = BET_START_DATE
                while cur <= eval_end:
                    day_sec = s["bet_daily"].get(cur, 0)
                    if day_sec > bet_max_day_sec:
                        bet_max_day_sec = day_sec
                    if day_sec > DAILY_LIMIT_SEC:
                        bet_over_days += 1
                    cur += timedelta(days=1)

                today_left = max(0, DAILY_LIMIT_SEC - s["today_sec"])
                streak = calc_clean_day_streak(s["bet_daily"], eval_end, BET_START_DATE)
                strict_ok = bet_over_days == 0

                if today_date < BET_END_DATE:
                    if strict_ok:
                        embed_color = 5763719
                        pace = f"✅ **Strict 1h/day intact** (`{fmt_duration(today_left)}` left today)"
                        stake_str = f"+${BET_TOTAL_STAKE:,} USD"
                    else:
                        embed_color = 15548997
                        pace = f"🚨 **Busted ({bet_over_days}d over 1h)**"
                        stake_str = f"-${BET_TOTAL_STAKE:,} USD"
                    bet_status_plain = (
                        f"Today: {fmt_duration(s['today_sec'])}/1h • "
                        f"Over days: {bet_over_days} • {stake_str}"
                    )
                    desc_lines.append(f"{pace} • 🧼 **Clean Streak:** `{streak}d`")
                    desc_lines.append(
                        f"**Max Day:** `{fmt_duration(bet_max_day_sec)}` • "
                        f"**Bet Total:** `{fmt_duration(s['bet_sec'])}`"
                    )
                    desc_lines.append(f"💰 **Stakes:** `{stake_str}` ({stakes_sub})")
                else:
                    embed_color = 5763719 if strict_ok else 15548997
                    stake_str = f"+${BET_TOTAL_STAKE:,} USD" if strict_ok else f"-${BET_TOTAL_STAKE:,} USD"
                    bet_status_plain = (
                        f"{'Passed' if strict_ok else 'Failed'} ({bet_over_days}d over 1h) • {stake_str}"
                    )
                    desc_lines.append(
                        f"{'✅ **Bet Passed!**' if strict_ok else '🚨 **Bet Failed**'} — "
                        f"`{bet_over_days}` days over 1h (max day `{fmt_duration(bet_max_day_sec)}`)"
                    )
                    desc_lines.append(f"💰 **Final Payout:** `{stake_str}` ({stakes_sub})")

        desc_lines.append(f"**Today:** {today_str} • **Last 7d:** `{fmt_duration(s['week_sec'])}`")
        desc_lines.append(" • ".join(wr_parts))

        time_parts = [
            f"**LoL:** `{fmt_duration(s['lol_sec'])}` ({fmt_games(s['lol_games'])})",
            f"**Val:** `{fmt_duration(s['val_sec'])}` ({fmt_games(s['val_games'])})",
        ]
        if s["tft_sec"] > 0 or s["tft_games"] > 0:
            time_parts.append(f"**TFT:** `{fmt_duration(s['tft_sec'])}` ({fmt_games(s['tft_games'])})")
        if s["osu_sec"] > 0 or any(a.get("osu_id") for a in s["accounts"].values()):
            time_parts.append(f"**osu!:** `{fmt_duration(s['osu_sec'])}`")
        desc_lines.append(" • ".join(time_parts))

        lol_split_parts = [
            f"Ranked: `{fmt_duration(s['lol_ranked_sec'])}` ({fmt_games(s['lol_ranked_games'])})",
            f"Unranked: `{fmt_duration(s['lol_unranked_sec'])}` ({fmt_games(s['lol_unranked_games'])})",
        ]
        if s["lol_aram_games"] > 0:
            lol_split_parts.append(f"ARAM: `{fmt_duration(s['lol_aram_sec'])}` ({fmt_games(s['lol_aram_games'])})")
        desc_lines.append("LoL Split: " + " • ".join(lol_split_parts))

        if top_parts:
            desc_lines.append(" • ".join(top_parts))

        acc_lines = []
        for acc_key, a in sorted(
            s["accounts"].items(),
            key=lambda x: x[1]["lol_sec"] + x[1]["val_sec"] + x[1]["tft_sec"] + x[1]["osu_sec"],
            reverse=True,
        ):
            r = ranks_cache.get(acc_key, {})
            badges = [
                b for b in [
                    f"LoL: {r['lol']}" if r.get("lol") else "",
                    f"Val: {r['valorant']}" if r.get("valorant") else "",
                    f"TFT: {r['tft']}" if r.get("tft") else "",
                    f"osu!: {r['osu']}" if r.get("osu") else "",
                ] if b
            ]
            rank_sfx = f" `[{' | '.join(badges)}]`" if badges else ""
            has_lol = a["lol_games"] > 0 or bool(r.get("lol"))
            has_val = a["val_games"] > 0 or bool(r.get("valorant"))
            links = build_profile_links(
                a["riot_name"], a["riot_tag"], a["opgg_region"], has_lol, has_val, a.get("osu_id")
            )

            game_parts = []
            if a["lol_sec"] > 0 or a["lol_games"] > 0:
                game_parts.append(f"LoL: `{fmt_duration(a['lol_sec'])}`")
            if a["val_sec"] > 0 or a["val_games"] > 0:
                game_parts.append(f"Val: `{fmt_duration(a['val_sec'])}`")
            if a["tft_sec"] > 0 or a["tft_games"] > 0:
                game_parts.append(f"TFT: `{fmt_duration(a['tft_sec'])}`")
            if a["osu_sec"] > 0 or a.get("osu_id"):
                game_parts.append(f"osu!: `{fmt_duration(a['osu_sec'])}`")
            breakdown = " • ".join(game_parts) if game_parts else "`0h 00m`"
            acc_lines.append(f"> **{acc_key}**{rank_sfx} — {breakdown} • {links}")
        if acc_lines:
            desc_lines.append("\n" + "\n".join(acc_lines))

        desc_text = clamp_text("\n".join(desc_lines), 4096)
        embeds.append({
            "title": clamp_text(f"{s['name']} — {fmt_duration(total_sec)} YTD", 256),
            "description": desc_text,
            "color": embed_color,
        })

        summary_players[s["name"].lower()] = {
            "name": s["name"], "ytd": fmt_duration(total_sec), "ytd_sec": total_sec,
            "today": today_str.replace("`", ""), "week": fmt_duration(s["week_sec"]),
            "lol_time": f"{fmt_duration(s['lol_sec'])} ({fmt_games(s['lol_games'])})",
            "lol_ranked_time": f"{fmt_duration(s['lol_ranked_sec'])} ({fmt_games(s['lol_ranked_games'])})",
            "lol_unranked_time": f"{fmt_duration(s['lol_unranked_sec'])} ({fmt_games(s['lol_unranked_games'])})",
            "lol_aram_time": f"{fmt_duration(s['lol_aram_sec'])} ({fmt_games(s['lol_aram_games'])})",
            "val_time": f"{fmt_duration(s['val_sec'])} ({fmt_games(s['val_games'])})",
            "tft_time": f"{fmt_duration(s['tft_sec'])} ({fmt_games(s['tft_games'])})",
            "osu_time": fmt_duration(s["osu_sec"]),
            "lol_wr": lol_wr.replace("`", ""), "val_wr": val_wr.replace("`", ""), "tft_wr": tft_wr.replace("`", ""),
            "bet": bet_status_plain,
            "bet_over_days": bet_over_days,
            "bet_max_day_sec": bet_max_day_sec,
            "last_match": s["last_match"],
        }

    group_lines = []
    if ranked_players:
        max_week = max(p["week_sec"] for p in ranked_players)
        if max_week > 0:
            grinders = [p["name"] for p in ranked_players if p["week_sec"] == max_week]
            group_lines.append(
                f"🌿 **Touch Grass Award (7d):** {', '.join(grinders)} (`{fmt_duration(max_week)}`) — *go touch grass for once*"
            )

        mvp_pool = [p for p in ranked_players if (p["week_rw"] + p["week_rl"]) >= 5]
        if mvp_pool:
            best_wr = max(p["week_rw"] / (p["week_rw"] + p["week_rl"]) for p in mvp_pool)
            mvps = [
                p for p in mvp_pool
                if abs((p["week_rw"] / (p["week_rw"] + p["week_rl"])) - best_wr) < 1e-9
            ]
            mvp_str = ", ".join(
                f"{p['name']} (`{(p['week_rw'] / (p['week_rw'] + p['week_rl'])) * 100:.1f}%`, {p['week_rw']}W-{p['week_rl']}L)"
                for p in mvps
            )
            group_lines.append(f"👑 **Weekly MVP (5+ ranked):** {mvp_str}")

        season_pool = [
            {
                "name": p["name"],
                "wins": p["lol_rw"] + p["val_rw"] + p["tft_rw"],
                "losses": p["lol_rl"] + p["val_rl"] + p["tft_rl"],
            }
            for p in ranked_players
            if (p["lol_rw"] + p["lol_rl"] + p["val_rw"] + p["val_rl"] + p["tft_rw"] + p["tft_rl"]) >= 5
        ]
        if season_pool:
            best_season_wr = max(p["wins"] / (p["wins"] + p["losses"]) for p in season_pool)
            leaders = [
                p for p in season_pool
                if abs((p["wins"] / (p["wins"] + p["losses"])) - best_season_wr) < 1e-9
            ]
            leader_str = ", ".join(
                f"{p['name']} (`{(p['wins'] / (p['wins'] + p['losses'])) * 100:.1f}%`, {p['wins']}W-{p['losses']}L)"
                for p in leaders
            )
            group_lines.append(f"📈 **{year} Win Rate Leader (5+ ranked):** {leader_str}")

    duo_pool = [
        {
            "pair": pair,
            "games": d["games"],
            "wins": d["wins"],
            "win_rate": (d["wins"] / d["games"]) * 100,
        }
        for pair, d in duo_stats.items()
        if d["games"] >= 5
    ]
    if duo_pool:
        best_duo_wr = max(d["win_rate"] for d in duo_pool)
        best_duos = [d for d in duo_pool if abs(d["win_rate"] - best_duo_wr) < 1e-9]
        best_duo_str = ", ".join(
            f"{d['pair']} (`{d['win_rate']:.1f}% WR`, {d['wins']}W-{d['games'] - d['wins']}L)"
            for d in best_duos
        )
        group_lines.append(f"🤝 **Best Duo (5+ games):** {best_duo_str}")

    if top_duos:
        duo_str = "\n".join(
            f"> **{d['pair']}:** `{d['win_rate']:.0f}% WR` ({d['wins']}W-{d['games'] - d['wins']}L)"
            for d in top_duos
        )
        group_lines.append(f"\n📊 **Duo Stats ({year})**\n{duo_str}")

    if group_lines:
        awards_embed = {
            "title": clamp_text(f"🏅 {year} Weekly Awards & Duos (Day {days_elapsed}/{days_in_year})", 256),
            "description": clamp_text("\n".join(group_lines), 4096),
            "color": 15844367,
            "footer": {"text": clamp_text(f"True in-game time only • Updated {now_local.strftime('%Y-%m-%d %I:%M %p %Z')}", 2048)},
        }
        if dashboard_year_url:
            awards_embed["url"] = dashboard_year_url
        embeds.append(awards_embed)

    summary = {
        "updated_at": now_local.strftime("%Y-%m-%d %I:%M %p %Z"),
        "year": year,
        "dashboard_url": dashboard_year_url or DASHBOARD_URL,
        "players": summary_players,
        "duos": top_duos,
        "leaderboard": [
            {
                "name": s["name"],
                "ytd": fmt_duration(s["lol_sec"] + s["val_sec"] + s["tft_sec"] + s["osu_sec"]),
                "week": fmt_duration(s["week_sec"]),
            }
            for s in ranked_players
        ],
    }
    return summary, embeds


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--post", action="store_true", help="Post yearly tracker to Discord")
    parser.add_argument("--year", type=int, default=None, help="Start year to fetch (default: current year)")
    parser.add_argument("--backfill", action="store_true", help="Backfill new/unbackfilled players for target year")
    parser.add_argument("--force-backfill", action="store_true", help="Force full backfill even for already-backfilled players")
    parser.add_argument("--only-player", type=str, default=None, help="Only fetch and post this player")
    args = parser.parse_args()

    now_local = datetime.now(LOCAL_TZ)
    target_year = args.year or now_local.year
    print(f"Running tracker for year >= {target_year} (backfill={args.backfill}, force={args.force_backfill})...", flush=True)

    players = load_json(PLAYERS_FILE, [])
    history = load_json(HISTORY_FILE, {"puuids": {}, "matches": {}, "ranks": {}, "osu_state": {}})
    osu_token = get_osu_token()

    backfilled = set(history.get("backfilled", []))
    # One-time seed: mark players who already have data in history.json as backfilled for target_year
    if "backfilled" not in history:
        existing_match_players = {m.get("player") for m in history.get("matches", {}).values()}
        existing_puuids = set(history.get("puuids", {}).keys())
        for p in players:
            k = f"{p['riot_name']}#{p['riot_tag']}"
            if k in existing_match_players or k in existing_puuids:
                backfilled.add(f"{target_year}:{k}")
        history["backfilled"] = sorted(backfilled)

    fetch_players = players
    if args.only_player:
        target = args.only_player.strip().lower()
        fetch_players = [
            p for p in players
            if p.get("display_name", "").strip().lower() == target
        ]
        if not fetch_players:
            print(f"[Tracker] No accounts matched --only-player={args.only_player!r}; exiting.", flush=True)
            return
        print(f"[Tracker] Fetching only {args.only_player} ({len(fetch_players)} account(s))...", flush=True)

    for p in fetch_players:
        key = f"{p['riot_name']}#{p['riot_tag']}"
        bf_key = f"{target_year}:{key}"
        needs_bf = args.force_backfill or (bf_key not in backfilled)

        if needs_bf:
            print(f"[Tracker] Running initial/full backfill for {key} ({target_year})...", flush=True)

        fetch_lol_matches(p, history, target_year, backfill=needs_bf)
        fetch_tft_matches(p, history, target_year, backfill=needs_bf)
        fetch_val_matches(p, history, target_year, backfill=needs_bf)
        if needs_bf:
            fetch_val_stored_matches(p, history, target_year, backfill=True)
            backfilled.add(bf_key)
            history["backfilled"] = sorted(backfilled)

        fetch_lol_rank(p, history)
        fetch_tft_rank(p, history)
        fetch_val_rank(p, history)
        fetch_osu_stats(p, history, osu_token)
        save_json(HISTORY_FILE, history)

    if (args.backfill or args.force_backfill) and target_year < now_local.year:
        backfill_lol_queue_ids(fetch_players, history, target_year)
        save_json(HISTORY_FILE, history)

    summary, embeds = build_summary_and_embeds(players, history, target_year=target_year)
    save_json(SUMMARY_FILE, summary)

    if args.post and DISCORD_WEBHOOK_URL:
        if args.only_player:
            target = args.only_player.strip().lower()
            header = embeds[:1]
            player_embeds = [
                e for e in embeds[1:]
                if "Weekly Awards & Duos" not in e.get("title", "")
            ]
            matched = [
                e for e in player_embeds
                if e.get("title", "").lower().startswith(f"{target} ")
                or e.get("title", "").lower() == target
            ]
            if matched:
                post_embeds = header + matched
            else:
                print(f"[Discord] No embed matched --only-player={args.only_player!r}; skipping post.", flush=True)
                return
        else:
            post_embeds = [
                e for e in embeds
                if "Weekly Awards & Duos" in e.get("title", "")
            ]
            if not post_embeds:
                print("[Discord] No Weekly Awards & Duos embed to post; skipping.", flush=True)
                return

        batches = chunk_embeds_for_discord(post_embeds)
        for i, batch in enumerate(batches):
            if i > 0:
                time.sleep(1)
            resp = requests.post(DISCORD_WEBHOOK_URL, json={"embeds": batch}, timeout=15)
            if not resp.ok:
                print(f"[Discord] {resp.status_code} response: {resp.text}", flush=True)
            resp.raise_for_status()
        print(f"Posted {len(post_embeds)} embeds across {len(batches)} message(s) to Discord.", flush=True)


if __name__ == "__main__":
    main()
