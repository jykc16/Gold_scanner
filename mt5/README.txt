GOLD SCANNER - MT5 VERSION (Windows PC)
=======================================
Same strategy as the GitHub bot, but uses LIVE prices from your broker in MetaTrader 5.
It only READS prices - it never opens trades. A demo account is fine.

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

DAILY USE
- Open MT5 (logged in), then double-click start.bat.
- You get "Gold bot (MT5) started" on Telegram.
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
