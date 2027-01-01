import requests

APP_ID = "YOUR_APPLICATION_ID"
BOT_TOKEN = "YOUR_BOT_TOKEN"
PLAYERS = [{"name": n, "value": n} for n in ["Theo", "Kenji", "Ryan", "Wes", "Alan"]]

commands = [
    {
        "name": "stats",
        "description": "Get YTD playtime, win rates & bet status",
        "options": [{"name": "player", "description": "Player name", "type": 3, "required": True, "choices": PLAYERS}],
    },
    {
        "name": "last",
        "description": "Get a player's most recent match",
        "options": [{"name": "player", "description": "Player name", "type": 3, "required": True, "choices": PLAYERS}],
    },
    {
        "name": "leaderboard",
        "description": "Show the group YTD leaderboard",
    },
]

r = requests.put(
    f"https://discord.com/api/v10/applications/{APP_ID}/commands",
    headers={"Authorization": f"Bot {BOT_TOKEN}"},
    json=commands,
    timeout=15,
)
print(r.status_code, r.text)
