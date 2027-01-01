def val_get(url: str, headers: dict, max_retries: int = 5):
    for _ in range(max_retries):
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code == 429:
            retry_after = int(resp.headers.get("Retry-After", 15)) + 1
            print(f"[VAL] Rate limited (429). Sleeping {retry_after}s...", flush=True)
            time.sleep(retry_after)
            continue
        return resp
    return resp


def fetch_val_matches(player: dict, history: dict):
    if not HENRIK_API_KEY:
        return
    key = f"{player['riot_name']}#{player['riot_tag']}"
    region = player.get("val_region", "na")
    headers = {"Authorization": HENRIK_API_KEY}

    now_local = datetime.now(LOCAL_TZ)
    year_start_ts = int(datetime(now_local.year, 1, 1, tzinfo=LOCAL_TZ).timestamp())
    target_name = player["riot_name"].lower()
    target_tag = player["riot_tag"].lower()

    start = 0
    page_size = 10
    added_total = 0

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
            if entry_key in history["matches"]:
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
            new_in_batch += 1
            added_total += 1

        if hit_older_year or len(batch) < page_size or new_in_batch == 0:
            break

        start += page_size
        time.sleep(2.5)

    if added_total:
        print(f"[VAL] Added {added_total} new matches for {key}.", flush=True)
