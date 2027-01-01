const SUMMARY_URL = "https://theowan.github.io/game-time-tracker/summary.json";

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

export default {
  async fetch(request, env) {
    if (request.method !== "POST") return new Response("OK", { status: 200 });
    const rawBody = await request.text();
    if (!(await verifyDiscord(request, env.DISCORD_PUBLIC_KEY, rawBody))) {
      return new Response("Bad signature", { status: 401 });
    }

    const body = JSON.parse(rawBody);
    if (body.type === 1) return jsonResp({ type: 1 }); // Discord PING

    const cmd = body.data?.name;
    const opts = Object.fromEntries((body.data?.options || []).map(o => [o.name, o.value]));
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
