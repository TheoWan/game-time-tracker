import requests

APP_ID = "YOUR_APPLICATION_ID"
BOT_TOKEN = "YOUR_BOT_TOKEN"
PLAYERS = [{"name": n, "value": n} for n in ["Theo", "Kenji", "Ryan", "Wes", "Alan"]]

BET_SIDES = [
    {"name": "Theo Passes (<= 1h/day)", "value": "pass"},
    {"name": "Theo Busts (> 1h/day)", "value": "fail"},
]

commands = [
    {
        "name": "stats",
        "description": "Get YTD playtime, win rates & bet status",
        "options": [
            {"name": "player", "description": "Player name", "type": 3, "required": True, "choices": PLAYERS}
        ],
    },
    {
        "name": "last",
        "description": "Get a player's most recent match",
        "options": [
            {"name": "player", "description": "Player name", "type": 3, "required": True, "choices": PLAYERS}
        ],
    },
    {
        "name": "leaderboard",
        "description": "Show the group YTD leaderboard",
    },
    {
        "name": "bet",
        "description": "Place or update your bet on Theo's 1h/day challenge",
        "options": [
            {"name": "side", "description": "Will Theo pass or bust?", "type": 3, "required": True, "choices": BET_SIDES},
            {"name": "amount", "description": "Bet amount in USD", "type": 4, "required": True, "min_value": 1, "max_value": 100000},
        ],
    },
    {
        "name": "betboard",
        "description": "Show the current 1h/day betting pool",
    },
]

r = requests.put(
    f"https://discord.com/api/v10/applications/{APP_ID}/commands",
    headers={"Authorization": f"Bot {BOT_TOKEN}"},
    json=commands,
    timeout=15,
)
print(r.status_code, r.text)
