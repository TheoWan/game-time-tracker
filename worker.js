const SUMMARY_URL = "https://theowan.github.io/game-time-tracker/summary.json";
const GITHUB_REPO = "theowan/game-time-tracker";

const fromB64 = s => new TextDecoder().decode(Uint8Array.from(atob(s.replace(/\n/g, "")), c => c.charCodeAt(0)));
const toB64 = s => btoa(String.fromCharCode(...new TextEncoder().encode(s)));

function hexToBytes(hex) {
  const bytes = new Uint8Array(hex.length / 2);
  for (let i = 0; i < bytes.length; i++) bytes[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
  return bytes;
}

async function verifyDiscord(request, publicKeyHex, rawBody) {
  const sig = request.headers.get("X-Signature-Ed25519");
  const ts = request.headers.get("X-Signature-Timestamp");
  if (!sig || !ts) return false;
  const key = await crypto.subtle.importKey("raw", hexToBytes(publicKeyHex), { name: "Ed25519" }, false, ["verify"]);
  const msg = new TextEncoder().encode(ts + rawBody);
  return crypto.subtle.verify("Ed25519", key, hexToBytes(sig), msg);
}

function jsonResp(data, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } });
}

function ghHeaders(env) {
  return {
    "Authorization": `Bearer ${env.GITHUB_TOKEN}`,
    "Accept": "application/vnd.github+json",
    "User-Agent": "game-time-tracker-bot",
  };
}

async function loadBets(env) {
  const url = `https://api.github.com/repos/${GITHUB_REPO}/contents/bets.json`;
  const res = await fetch(url, { headers: ghHeaders(env) });
  if (res.status === 404) return { data: { bets: {} }, sha: null };
  if (!res.ok) throw new Error(`Failed to read bets.json (${res.status})`);
  const fileData = await res.json();
  return { data: JSON.parse(fromB64(fileData.content)), sha: fileData.sha };
}

async function saveBets(env, data, sha, message) {
  const url = `https://api.github.com/repos/${GITHUB_REPO}/contents/bets.json`;
  const payload = {
    message,
    content: toB64(JSON.stringify(data, null, 2) + "\n"),
  };
  if (sha) payload.sha = sha;
  const res = await fetch(url, {
    method: "PUT",
    headers: { ...ghHeaders(env), "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`Failed to save bets.json (${res.status})`);
}

function getDiscordUser(body) {
  const user = body.member?.user || body.user || {};
  const id = String(user.id || "");
  const name = body.member?.nick || user.global_name || user.username || "Unknown";
  return { id, name };
}

const BET_BUTTON_ROW = {
  type: 1,
  components: [
    {
      type: 2,
      style: 3, // Green
      label: "Place / Update Bet",
      emoji: { name: "💰" },
      custom_id: "open_bet_modal",
    },
  ],
};

function buildBetBoardEmbed(betsData) {
  const entries = Object.values(betsData.bets || {}).sort((a, b) => b.amount - a.amount);
  const totalPot = entries.reduce((sum, b) => sum + Number(b.amount || 0), 0);
  const lines = entries.length
    ? entries.map((b, i) => `**${i + 1}. ${b.name}** — \`$${Number(b.amount).toLocaleString()}\``)
    : ["*No challengers yet. Click the button below or use `/bet` to join!*"];

  return {
    title: "💰 Theo's 1h/Day Bet — Challenger Pool",
    url: "https://theowan.github.io/game-time-tracker/",
    description: [
      `**Total Pot:** \`±$${totalPot.toLocaleString()}\` • **Challengers:** \`${entries.length}\``,
      "",
      ...lines,
    ].join("\n"),
    color: 15844367,
    footer: { text: "Theo wins the pot if he stays ≤ 1h/day • Enter 0 to remove your bet" },
  };
}

export default {
  async fetch(request, env) {
    if (request.method !== "POST") return new Response("OK", { status: 200 });
    const rawBody = await request.text();
    if (!(await verifyDiscord(request, env.DISCORD_PUBLIC_KEY, rawBody))) {
      return new Response("Bad signature", { status: 401 });
    }

    const body = JSON.parse(rawBody);
    if (body.type === 1) return jsonResp({ type: 1 }); // Discord PING

    // Dynamic autocomplete for /stats and /last
    if (body.type === 4) {
      const focused = (body.data?.options?.find(o => o.focused)?.value || "").toLowerCase();
      const summary = await fetch(`${SUMMARY_URL}?t=${Date.now()}`).then(r => r.json());
      const choices = Object.values(summary.players || {})
        .map(p => p.name)
        .filter(name => name.toLowerCase().includes(focused))
        .slice(0, 25)
        .map(name => ({ name, value: name }));
      return jsonResp({ type: 8, data: { choices } });
    }

    // Button click -> open popup modal
    if (body.type === 3 && body.data?.custom_id === "open_bet_modal") {
      return jsonResp({
        type: 9, // MODAL
        data: {
          custom_id: "submit_bet_modal",
          title: "Bet Against Theo (1h/Day)",
          components: [
            {
              type: 1,
              components: [
                {
                  type: 4, // TEXT_INPUT
                  custom_id: "bet_amount",
                  label: "Amount in USD (enter 0 to remove bet)",
                  style: 1,
                  placeholder: "1000",
                  required: true,
                  max_length: 10,
                },
              ],
            },
          ],
        },
      });
    }

    // Modal submit -> save to bets.json & update the board message live
    if (body.type === 5 && body.data?.custom_id === "submit_bet_modal") {
      const rawVal = body.data?.components?.[0]?.components?.[0]?.value || "";
      const amount = parseInt(rawVal.replace(/[$,\s]/g, ""), 10);
      if (Number.isNaN(amount) || amount < 0 || amount > 100000) {
        return jsonResp({
          type: 4,
          data: { content: "Please enter a valid whole dollar amount between `0` and `100000`.", flags: 64 },
        });
      }

      try {
        const { id, name } = getDiscordUser(body);
        const { data, sha } = await loadBets(env);
        data.bets = data.bets || {};
        if (amount === 0) {
          delete data.bets[id];
        } else {
          data.bets[id] = { name, amount };
        }
        await saveBets(env, data, sha, `Update bet for ${name} ($${amount})`);

        return jsonResp({
          type: 7, // UPDATE_MESSAGE
          data: {
            embeds: [buildBetBoardEmbed(data)],
            components: [BET_BUTTON_ROW],
          },
        });
      } catch (err) {
        return jsonResp({ type: 4, data: { content: `Error saving bet: ${err.message}`, flags: 64 } });
      }
    }

    const cmd = body.data?.name;
    const opts = Object.fromEntries((body.data?.options || []).map(o => [o.name, o.value]));

    if (cmd === "betboard") {
      try {
        const { data } = await loadBets(env);
        return jsonResp({
          type: 4,
          data: {
            embeds: [buildBetBoardEmbed(data)],
            components: [BET_BUTTON_ROW],
          },
        });
      } catch (err) {
        return jsonResp({ type: 4, data: { content: `Error loading bets: ${err.message}`, flags: 64 } });
      }
    }

    if (cmd === "bet") {
      const amount = Number(opts.amount ?? 0);
      try {
        const { id, name } = getDiscordUser(body);
        const { data, sha } = await loadBets(env);
        data.bets = data.bets || {};
        let msg;
        if (amount <= 0) {
          delete data.bets[id];
          msg = `🗑️ Removed **${name}**'s bet from the pool.`;
        } else {
          data.bets[id] = { name, amount };
          msg = `💰 **${name}** locked in **$${amount.toLocaleString()}** against Theo!`;
        }
        await saveBets(env, data, sha, `Update bet for ${name} ($${amount})`);

        return jsonResp({
          type: 4,
          data: {
            content: msg,
            embeds: [buildBetBoardEmbed(data)],
            components: [BET_BUTTON_ROW],
          },
        });
      } catch (err) {
        return jsonResp({ type: 4, data: { content: `Error saving bet: ${err.message}`, flags: 64 } });
      }
    }

    if (cmd === "addplayer") {
      const displayName = (opts.name || "").trim();
      const riotId = (opts.riot_id || "").trim();
      if (!riotId.includes("#")) {
        return jsonResp({ type: 4, data: { content: "Use the format `Name#Tag` (e.g., `racks99#NA1`).", flags: 64 } });
      }
      const [riotName, riotTag] = riotId.split("#").map(s => s.trim());
      const ghUrl = `https://api.github.com/repos/${GITHUB_REPO}/contents/players.json`;
      const headers = ghHeaders(env);

      const fileRes = await fetch(ghUrl, { headers });
      if (!fileRes.ok) {
        return jsonResp({ type: 4, data: { content: "Failed to read `players.json` from GitHub.", flags: 64 } });
      }
      const fileData = await fileRes.json();
      const players = JSON.parse(fromB64(fileData.content));

      const exists = players.some(
        p => p.riot_name.toLowerCase() === riotName.toLowerCase() && p.riot_tag.toLowerCase() === riotTag.toLowerCase()
      );
      if (exists) {
        return jsonResp({ type: 4, data: { content: `**${riotName}#${riotTag}** is already being tracked!`, flags: 64 } });
      }

      players.push({
        display_name: displayName,
        riot_name: riotName,
        riot_tag: riotTag,
        lol_routing: "americas",
        lol_platform: "na1",
        val_region: "na",
        opgg_region: "na",
      });

      const putRes = await fetch(ghUrl, {
        method: "PUT",
        headers: { ...headers, "Content-Type": "application/json" },
        body: JSON.stringify({
          message: `Add ${displayName} (${riotName}#${riotTag}) via Discord`,
          content: toB64(JSON.stringify(players, null, 2) + "\n"),
          sha: fileData.sha,
        }),
      });
      if (!putRes.ok) {
        return jsonResp({ type: 4, data: { content: "Failed to save to GitHub.", flags: 64 } });
      }

      return jsonResp({
        type: 4,
        data: { content: `✅ Added **${displayName}** (\`${riotName}#${riotTag}\`)! Syncing now — their stats will be live in a couple of minutes.` }
      });
    }

    const summary = await fetch(`${SUMMARY_URL}?t=${Date.now()}`).then(r => r.json());

    if (cmd === "leaderboard") {
      const lines = summary.leaderboard.map((p, i) => `**${i + 1}. ${p.name}** — \`${p.ytd}\` YTD (7d: \`${p.week}\`)`);
      return jsonResp({
        type: 4,
        data: {
          embeds: [{
            title: `🏆 ${summary.year} Leaderboard`,
            url: summary.dashboard_url,
            description: lines.join("\n"),
            color: 5763719,
            footer: { text: `Updated ${summary.updated_at}` }
          }]
        }
      });
    }

    const target = (opts.player || "").toLowerCase();
    const p = summary.players[target];
    if (!p) {
      const names = Object.values(summary.players).map(x => x.name).join(", ");
      return jsonResp({ type: 4, data: { content: `Player not found. Try: **${names}**`, flags: 64 } });
    }

    if (cmd === "last") {
      const m = p.last_match;
      if (!m) return jsonResp({ type: 4, data: { content: `No matches recorded yet for **${p.name}**.` } });
      const res = m.won === true ? "✅ WIN" : m.won === false ? "❌ LOSS" : "—";
      const mins = Math.floor(m.duration_sec / 60);
      return jsonResp({
        type: 4,
        data: {
          embeds: [{
            title: `${p.name}'s Last Match (${m.game.toUpperCase()})`,
            description: `**Result:** ${res}\n**Champ/Agent:** ${m.champ} (${m.kda})\n**Duration:** ${mins}m`,
            color: m.won ? 5763719 : 15548997,
            footer: { text: `Updated ${summary.updated_at}` }
          }]
        }
      });
    }

    const lines = [
      `**Today:** ${p.today} • **Last 7d:** \`${p.week}\``,
      `🏆 **LoL Ranked WR:** ${p.lol_wr}`,
      `🎯 **Val Comp WR:** ${p.val_wr}`,
      `**LoL:** ${p.lol_time} • **Val:** ${p.val_time}`,
    ];
    if (p.bet) lines.unshift(`📅 **1h/day Bet:** ${p.bet}`);

    return jsonResp({
      type: 4,
      data: {
        embeds: [{
          title: `${p.name} — ${p.ytd} YTD`,
          url: summary.dashboard_url,
          description: lines.join("\n"),
          color: 3447003,
          footer: { text: `Updated ${summary.updated_at}` }
        }]
      }
    });
  }
};
