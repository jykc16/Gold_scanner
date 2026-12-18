GOLD SCANNER - MT5 VERSION (Windows PC)
=======================================
Same strategy as the GitHub bot, but uses LIVE prices from your broker in MetaTrader 5.
It sends signals to Telegram and can AUTO-TRADE on a DEMO account (2 x 0.01 lot per signal, max 3 signals open).

ONE-TIME SETUP (about 10 minutes)
1. MetaTrader 5
   - Install MT5 for Windows from your broker's website.
   - Log in to your (demo) account and open the gold chart once, so the symbol is loaded.
   - Check the exact gold symbol name in Market Watch (e.g. XAUUSD_h).

2. Python
   - Download Python 3.12 (64-bit) from python.org.
   - IMPORTANT: on the first install screen, tick "Add python.exe to PATH".

3. This folder
   - Unzip it somewhere easy, e.g. C:\GoldScanner
   - Double-click install.bat (installs MetaTrader5, requests, matplotlib).
   - Open config.txt with Notepad, fill in:
       TELEGRAM_BOT_TOKEN = your gold bot token
       TELEGRAM_CHAT_ID   = your chat ID
       SYMBOL             = gold symbol exactly as in MT5
     Save.

4. Keep the PC awake
   - Windows Settings > System > Power > Screen and sleep: set "When plugged in, put my device to sleep" to NEVER.
   - Windows Update > Advanced options > Active hours: set to your trading hours, so it doesn't restart in the middle.

AUTO-TRADING (DEMO ONLY)
- In config.txt: AUTO_TRADE=yes, LOT=0.01, MAX_OPEN=3 (already set). AUTO_TRADE=no = signals only.
- In MT5, turn ON the "Algo Trading" button in the top toolbar (it turns green).
- On each new signal the bot opens 2 trades (0.01 lot each) with the same SL:
    trade 1 closes at TP1 (1:1), trade 2 runs to TP2 (1:2).
  When TP1 hits, the bot moves trade 2's SL to entry (checked every 10 seconds), so it can't lose.
- It skips a signal if 3 Setup A signals (or 3 Setup B signals) are already open,
  or if price has already moved past SL/TP1.
- Two setups run together: Setup A (1H line + R1/R2 or S1/S2) and Setup B (EMA 9/21 + RSI pullback, 5m scalp).
  Each message says which setup it is. SETUP_B=no in config.txt turns Setup B off.
- Martingale (Setup A, demo only): after a losing signal the next one uses 0.02, then 0.04 (max);
  back to 0.01 after a win. MARTINGALE=no in config.txt switches it off.
- Grid (Setup G, demo only): one basket at a time in the 1H trend direction, a new layer every $30
  (lots 0.01, 0.02, 0.04 ... 1.28), basket TP $6 from the average price (TP is on every order at the broker).
  From layer 5 the bot closes the whole basket when the 1H trend flips. No far stop at the broker unless
  GRID_HARD_STOP=yes - so keep this PC on while a basket is open. Demo balance at least ~$20,000.
  GRID=no in config.txt switches it off.
- Safety: it REFUSES to trade on a real account. Only change ALLOW_LIVE=yes after a long demo test.
- The bot's trades are marked with comment "GoldScanner" (magic 151226). Your own manual trades are not touched.

TRADING HOURS
- TRADE_HOURS=12:00-23:00 in config.txt (Malaysia time): no new trades or grid baskets outside these hours.
  Open trades/baskets keep being managed. Leave empty for all day.

TELEGRAM COMMANDS (send to your gold bot)
- /pnl or /status: balance, equity, open P&L per setup (A / B / Grid), today's closed P&L
- /history: today's closed trades (time, setup, side, lots, entry -> exit, profit) + totals per setup
- /history 7: the last 7 days (any number up to 90)
- /help: list of commands
Only your own chat (TELEGRAM_CHAT_ID) gets answers. Replies come within ~10 seconds while the bot runs.

DAILY USE
- Open MT5 (logged in), then double-click start.bat.
- You get "Gold bot (MT5) started ... DEMO / Auto-trading ON" on Telegram.
- Leave the black window open. Closing it stops the bot.
- Signals arrive about 5 seconds after the R2/S2 candle closes, with a chart picture.
- Messages start with "MT5" so you can tell them apart from the GitHub bot.

IF SOMETHING GOES WRONG
- "Could not connect to MT5": open MT5 and log in first, then start.bat again.
- "Symbol ... not found": copy one of the gold names it lists into SYMBOL in config.txt.
- "python is not recognized": reinstall Python and tick "Add python.exe to PATH".
- Demo account expired: open a new demo in MT5 and log in. Nothing else to change.

Files: mt5_scanner.py (MT5 connection), scanner.py (strategy - same as GitHub bot),
config.txt (your settings), state.json (created automatically - remembers sent signals).
