import argparse
import json
import os
import time
from collections import defaultdict
from datetime import datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

RIOT_API_KEY = os.getenv("RIOT_API_KEY", "").strip()
HENRIK_API_KEY = os.getenv("HENRIK_API_KEY", "").strip()
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
DASHBOARD_URL = "https://theowan.github.io/game-time-tracker/"

PLAYERS_FILE = "players.json"
HISTORY_FILE = "history.json"
LOCAL_TZ = ZoneInfo("America/Chicago")
DAILY_LIMIT_SEC = 3600  # 1 hour per day
LIMIT_PLAYER_NAME = "Theo"  # Only this player tracks the 1h/day cap & clean-day streak
LOL_RANKED_QUEUES = {420, 440}  # Ranked Solo/Duo, Ranked Flex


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


def riot_get(url: str, headers: dict, max_retries: int = 5):
    for _ in range(max_retries):
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code == 429:
            retry_after = int(resp.headers.get("Retry-After", 10)) + 1
            print(f"[LoL] Rate limited (429). Sleeping {retry_after}s...", flush=True)
            time.sleep(retry_after)
            continue
        return resp
    return resp


def get_lol_puuid(name: str, tag: str, routing: str) -> str | None:
    if not RIOT_API_KEY:
        return None
    url = f"https://{routing}.api.riotgames.com/riot/account/v1/accounts/by-riot-id/{quote(name)}/{quote(tag)}"
    resp = riot_get(url, headers={"X-Riot-Token": RIOT_API_KEY})
    if resp.status_code == 200:
        return resp.json().get("puuid")
    print(f"[LoL] PUUID lookup failed for {name}#{tag}: {resp.status_code} | {resp.text}", flush=True)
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


def fetch_val_rank(player: dict, history: dict):
    if not HENRIK_API_KEY:
        return
    key = f"{player['riot_name']}#{player['riot_tag']}"
    region = player.get("val_region", "na")
    url = (
        f"https://api.henrikdev.xyz/valorant/v3/mmr/"
        f"{region}/pc/{quote(player['riot_name'])}/{quote(player['riot_tag'])}"
    )
    resp = requests.get(url, headers={"Authorization": HENRIK_API_KEY}, timeout=15)
    if resp.status_code != 200:
        return

    current = resp.json().get("data", {}).get("current", {})
    tier_name = current.get("tier", {}).get("name")
    rr = current.get("rr")
    if tier_name and tier_name.lower() != "unrated":
        rank_str = f"{tier_name} ({rr} RR)" if rr is not None else tier_name
        history.setdefault("ranks", {}).setdefault(key, {})["valorant"] = rank_str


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

    now_local = datetime.now(LOCAL_TZ)
    year_start_ts = int(datetime(now_local.year, 1, 1, tzinfo=LOCAL_TZ).timestamp())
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

    new_ids = [mid for mid in all_match_ids if f"{key}:lol:{mid}" not in history["matches"]]
    if new_ids:
        print(f"[LoL] Fetching {len(new_ids)} new matches for {key}...", flush=True)

    for mid in new_ids:
        entry_key = f"{key}:lol:{mid}"
        m_url = f"https://{routing}.api.riotgames.com/lol/match/v5/matches/{mid}"
        m_resp = riot_get(m_url, headers=headers)
        if m_resp.status_code == 200:
            info = m_resp.json().get("info", {})
            duration = int(info.get("gameDuration", 0))
            start_ts = int(info.get("gameStartTimestamp", 0) // 1000)
            is_ranked = info.get("queueId") in LOL_RANKED_QUEUES

            won = None
            champ = None
            kills = deaths = assists = 0
            for part in info.get("participants", []):
                if part.get("puuid") == puuid:
                    won = bool(part.get("win", False))
                    champ = part.get("championName")
                    kills = int(part.get("kills", 0))
                    deaths = int(part.get("deaths", 0))
                    assists = int(part.get("assists", 0))
                    break

            history["matches"][entry_key] = {
                "player": key,
                "game": "lol",
                "started_at": start_ts,
                "duration_sec": duration,
                "ranked": is_ranked,
                "won": won,
                "champ": champ,
                "kills": kills,
                "deaths": deaths,
                "assists": assists,
            }
        else:
            print(f"[LoL] Match detail failed for {mid}: {m_resp.status_code}", flush=True)
        time.sleep(1.25)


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
        print(f"[VAL] Match list failed for {key}: {resp.status_code}", flush=True)
        return

    target_name = player["riot_name"].lower()
    target_tag = player["riot_tag"].lower()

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
                agent = p.get("agent")
                champ = agent.get("name") if isinstance(agent, dict) else p.get("character")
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


def calc_clean_day_streak(daily_secs: dict, today_date, year_start_date) -> int:
    streak = 0
    day = today_date
    while day >= year_start_date:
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


def build_profile_links(riot_name: str, riot_tag: str, opgg_region: str, has_val: bool) -> str:
    opgg_url = f"https://www.op.gg/summoners/{opgg_region}/{quote(riot_name)}-{quote(riot_tag)}"
    links = [f"[OP.GG]({opgg_url})"]
    if has_val:
        val_url = f"https://tracker.gg/valorant/profile/riot/{quote(f'{riot_name}#{riot_tag}')}/overview"
        links.append(f"[Tracker.gg]({val_url})")
    return " | ".join(links)


def post_leaderboard(players: list[dict], history: dict):
    if not DISCORD_WEBHOOK_URL:
        print("DISCORD_WEBHOOK_URL is not set; skipping post.", flush=True)
        return

    now_local = datetime.now(LOCAL_TZ)
    year = now_local.year
    year_start = datetime(year, 1, 1, tzinfo=LOCAL_TZ)
    year_start_ts = int(year_start.timestamp())
    today_start = datetime(year, now_local.month, now_local.day, tzinfo=LOCAL_TZ)
    today_start_ts = int(today_start.timestamp())
    week_cutoff_ts = int(time.time()) - (7 * 86400)

    days_elapsed = (now_local.date() - year_start.date()).days + 1
    is_leap = (year % 4 == 0 and year % 100 != 0) or (year % 400 == 0)
    days_in_year = 366 if is_leap else 365

    pace_budget_sec = days_elapsed * DAILY_LIMIT_SEC
    annual_budget_sec = days_in_year * DAILY_LIMIT_SEC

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
                "today_sec": 0,
                "today_wins": 0,
                "today_losses": 0,
                "week_sec": 0,
                "lol_ranked_wins": 0,
                "lol_ranked_losses": 0,
                "lol_ranked_results": [],
                "val_ranked_wins": 0,
                "val_ranked_losses": 0,
                "val_ranked_results": [],
                "daily_secs": defaultdict(int),
                "lol_champs": {},
                "val_agents": {},
                "accounts": {},
            }
        stats[owner]["accounts"][key] = {
            "riot_name": p["riot_name"],
            "riot_tag": p["riot_tag"],
            "opgg_region": p.get("opgg_region", "na"),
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
        start_ts = m["started_at"]
        dur = m["duration_sec"]
        won = m.get("won")
        is_ranked = m.get("ranked") is True

        if start_ts >= year_start_ts:
            local_day = datetime.fromtimestamp(start_ts, tz=LOCAL_TZ).date()
            s["daily_secs"][local_day] += dur

            if m["game"] == "lol":
                s["lol_sec"] += dur
                s["lol_games"] += 1
                a["lol_sec"] += dur
                a["lol_games"] += 1
            elif m["game"] == "valorant":
                s["val_sec"] += dur
                s["val_games"] += 1
                a["val_sec"] += dur
                a["val_games"] += 1

            if is_ranked and won is not None:
                if m["game"] == "lol":
                    if won:
                        s["lol_ranked_wins"] += 1
                    else:
                        s["lol_ranked_losses"] += 1
                    s["lol_ranked_results"].append((start_ts, won))
                elif m["game"] == "valorant":
                    if won:
                        s["val_ranked_wins"] += 1
                    else:
                        s["val_ranked_losses"] += 1
                    s["val_ranked_results"].append((start_ts, won))

            champ = m.get("champ")
            if champ:
                bucket = s["lol_champs"] if m["game"] == "lol" else s["val_agents"]
                entry = bucket.setdefault(
                    champ, {"games": 0, "wins": 0, "losses": 0, "kills": 0, "deaths": 0, "assists": 0}
                )
                entry["games"] += 1
                if won is True:
                    entry["wins"] += 1
                elif won is False:
                    entry["losses"] += 1
                entry["kills"] += int(m.get("kills", 0))
                entry["deaths"] += int(m.get("deaths", 0))
                entry["assists"] += int(m.get("assists", 0))

        if start_ts >= today_start_ts:
            s["today_sec"] += dur
            if won is True:
                s["today_wins"] += 1
            elif won is False:
                s["today_losses"] += 1

        if start_ts >= week_cutoff_ts:
            s["week_sec"] += dur

    ranked_players = sorted(
        stats.values(),
        key=lambda x: x["lol_sec"] + x["val_sec"],
        reverse=True,
    )

    ranks_cache = history.get("ranks", {})
    theo_over_pace = False
    lines = []

    for s in ranked_players:
        total_sec = s["lol_sec"] + s["val_sec"]
        avg_per_day = total_sec // days_elapsed
        is_limit_player = s["name"].lower() == LIMIT_PLAYER_NAME.lower()

        if s["today_sec"] > 0:
            today_wl = f" ({s['today_wins']}W - {s['today_losses']}L)" if (s["today_wins"] + s["today_losses"]) > 0 else ""
            today_str = f"`{fmt_duration(s['today_sec'])}`{today_wl}"
        else:
            today_str = "`0h 00m` (Rest day)"

        lol_wr_str = fmt_wr(s["lol_ranked_wins"], s["lol_ranked_losses"], s["lol_ranked_results"])
        val_wr_str = fmt_wr(s["val_ranked_wins"], s["val_ranked_losses"], s["val_ranked_results"])
        wr_parts = [f"🏆 **LoL Ranked WR:** {lol_wr_str}"]
        if s["val_games"] > 0 or (s["val_ranked_wins"] + s["val_ranked_losses"]) > 0:
            wr_parts.append(f"🎯 **Val Comp WR:** {val_wr_str}")
        wr_line = " • ".join(wr_parts)

        top_parts = [
            p for p in [
                fmt_top_pick(s["lol_champs"], "Top LoL"),
                fmt_top_pick(s["val_agents"], "Top Val"),
            ] if p
        ]
        top_line = f"\n> {' • '.join(top_parts)}" if top_parts else ""

        if is_limit_player:
            diff_sec = pace_budget_sec - total_sec
            annual_left_sec = annual_budget_sec - total_sec
            clean_streak = calc_clean_day_streak(s["daily_secs"], now_local.date(), year_start.date())
            clean_label = "day" if clean_streak == 1 else "days"

            if diff_sec >= 0:
                pace_status = f"✅ **Under pace** (`+{fmt_duration(diff_sec)}` banked)"
            else:
                theo_over_pace = True
                pace_status = f"🚨 **Over pace** (`-{fmt_duration(abs(diff_sec))}` over limit)"

            block = (
                f"### {s['name']} — `{fmt_duration(total_sec)}` YTD (`{fmt_duration(avg_per_day)}`/day)\n"
                f"> {pace_status} • 🧼 **Clean Streak:** `{clean_streak} {clean_label}`\n"
                f"> **Today:** {today_str} • **Last 7 Days:** `{fmt_duration(s['week_sec'])}`\n"
                f"> {wr_line}\n"
                f"> **League of Legends:** `{fmt_duration(s['lol_sec'])}` ({fmt_games(s['lol_games'])}) • "
                f"**Valorant:** `{fmt_duration(s['val_sec'])}` ({fmt_games(s['val_games'])})\n"
                f"> **{year} Budget Left:** `{fmt_duration(annual_left_sec)}` / `{days_in_year}h`"
                f"{top_line}"
            )
        else:
            block = (
                f"### {s['name']} — `{fmt_duration(total_sec)}` YTD\n"
                f"> {wr_line}\n"
                f"> **Today:** {today_str} • **Last 7 Days:** `{fmt_duration(s['week_sec'])}`\n"
                f"> **League of Legends:** `{fmt_duration(s['lol_sec'])}` ({fmt_games(s['lol_games'])}) • "
                f"**Valorant:** `{fmt_duration(s['val_sec'])}` ({fmt_games(s['val_games'])})"
                f"{top_line}"
            )

        if len(s["accounts"]) >= 1:
            acc_lines = ["\n**Accounts**"]
            sorted_accs = sorted(
                s["accounts"].items(),
                key=lambda item: item[1]["lol_sec"] + item[1]["val_sec"],
                reverse=True,
            )
            for acc_key, a in sorted_accs:
                acc_total = a["lol_sec"] + a["val_sec"]
                acc_ranks = ranks_cache.get(acc_key, {})
                rank_badges = []
                if acc_ranks.get("lol"):
                    rank_badges.append(f"LoL: {acc_ranks['lol']}")
                if acc_ranks.get("valorant"):
                    rank_badges.append(f"Val: {acc_ranks['valorant']}")
                rank_suffix = f" `[{' | '.join(rank_badges)}]`" if rank_badges else ""

                has_val = a["val_games"] > 0 or bool(acc_ranks.get("valorant"))
                links_str = build_profile_links(a["riot_name"], a["riot_tag"], a["opgg_region"], has_val)

                acc_lines.append(
                    f"> **{acc_key}**{rank_suffix} — `{fmt_duration(acc_total)}` • {links_str}\n"
                    f"> \u2003League of Legends: `{fmt_duration(a['lol_sec'])}` ({fmt_games(a['lol_games'])}) • "
                    f"Valorant: `{fmt_duration(a['val_sec'])}` ({fmt_games(a['val_games'])})"
                )
            block += "\n" + "\n".join(acc_lines)

        lines.append(block)

    embed = {
        "title": f"📅 {year} Game Time Tracker (Day {days_elapsed}/{days_in_year})",
        "description": "\n\n".join(lines) if lines else "No players configured.",
        "color": 15548997 if theo_over_pace else 5763719,
        "footer": {
            "text": f"True in-game time only • Updated {now_local.strftime('%Y-%m-%d %I:%M %p %Z')}"
        },
    }
    if DASHBOARD_URL.startswith("http"):
        embed["url"] = DASHBOARD_URL

    resp = requests.post(DISCORD_WEBHOOK_URL, json={"embeds": [embed]}, timeout=15)
    resp.raise_for_status()
    print("Yearly tracker posted to Discord.", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--post", action="store_true", help="Post yearly tracker to Discord")
    args = parser.parse_args()

    players = load_json(PLAYERS_FILE, [])
    history = load_json(HISTORY_FILE, {"puuids": {}, "matches": {}, "ranks": {}})

    for p in players:
        fetch_lol_matches(p, history)
        fetch_val_matches(p, history)
        fetch_lol_rank(p, history)
        fetch_val_rank(p, history)

    save_json(HISTORY_FILE, history)

    if args.post:
        post_leaderboard(players, history)


if __name__ == "__main__":
    main()
