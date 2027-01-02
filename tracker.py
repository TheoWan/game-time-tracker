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
