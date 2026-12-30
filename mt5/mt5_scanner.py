"""
Gold scanner — MT5 version (runs on your Windows PC with MetaTrader 5 open).
Same strategy as the GitHub bot (scanner.py), but prices come live from YOUR broker via MT5.
Signals to Telegram. Optional auto-trading (AUTO_TRADE=yes in config.txt), demo accounts only by default.
"""
import os
import sys
import time
import json
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, os.path.dirname(HERE))   # scanner.py in the repo root (GitHub)
sys.path.insert(0, HERE)                    # or scanner.py next to this file (zip download)
try:
    sys.stdout.reconfigure(errors="replace")
except Exception:
    pass

# ---------- settings from config.txt ----------
cfg = {}
with open("config.txt", encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            cfg[k.strip()] = v.strip()
for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
    if not cfg.get(key) or cfg[key].startswith("PASTE"):
        sys.exit(f"Please fill in {key} in config.txt")
os.environ["TELEGRAM_BOT_TOKEN"] = cfg["TELEGRAM_BOT_TOKEN"]
os.environ["TELEGRAM_CHAT_ID"] = cfg["TELEGRAM_CHAT_ID"]
SYMBOL = cfg.get("SYMBOL", "XAUUSD")
TAG = cfg.get("TAG", "🖥 MT5")
AUTO_TRADE = cfg.get("AUTO_TRADE", "no").lower() in ("yes", "y", "true", "1")
LOT = float(cfg.get("LOT", "0.01") or 0.01)
MAX_OPEN = int(cfg.get("MAX_OPEN", "3") or 3)          # Setup A: max signals open
MAX_OPEN_B = int(cfg.get("MAX_OPEN_B", "3") or 3)      # Setup B: max signals open
SETUP_A_ON = cfg.get("SETUP_A", "no").lower() in ("yes", "y", "true", "1")
SETUP_B_ON = cfg.get("SETUP_B", "no").lower() in ("yes", "y", "true", "1")
ALLOW_LIVE = cfg.get("ALLOW_LIVE", "no").lower() in ("yes", "y", "true", "1")
GRID_ALLOW_REAL = cfg.get("GRID_ALLOW_REAL", "no").lower() in ("yes", "y", "true", "1")   # e.g. a cent account
GRID_BALANCE_GUARD = cfg.get("GRID_BALANCE_GUARD", "yes").lower() in ("yes", "y", "true", "1")
MARTINGALE = cfg.get("MARTINGALE", "no").lower() in ("yes", "y", "true", "1")
MART_MULT = float(cfg.get("MART_MULT", "2") or 2)
MART_STEPS = int(cfg.get("MART_STEPS", "2") or 2)
GRID_ON = cfg.get("GRID", "no").lower() in ("yes", "y", "true", "1")
GRID_GAP = float(cfg.get("GRID_GAP", "30") or 30)            # $ between layers (30 = 300 pips)
GRID_TP = float(cfg.get("GRID_TP", "6") or 6)                # $ basket TP from the average price (6 = 60 pips)
GRID_TP_ATR = float(cfg.get("GRID_TP_ATR", "0") or 0)        # smart TP: max(GRID_TP, this x 1H ATR14); 0 = off
GRID_LOTS = [float(x) for x in (cfg.get("GRID_LOTS", "0.01,0.02,0.04,0.08,0.16,0.32,0.64,1.28") or "0.01").split(",")]
GRID_EMA = int(cfg.get("GRID_EMA", "50") or 50)              # 1H EMA for the trend direction
GRID_CUT_LAYERS = int(cfg.get("GRID_CUT_LAYERS", "5") or 5)  # close the basket on a 1H trend flip once it has this many layers
GRID_HARD_STOP = cfg.get("GRID_HARD_STOP", "no").lower() in ("yes", "y", "true", "1")   # far stop on the orders
MAGIC_G = 151228                         # Setup G (grid) trades
TRADE_HOURS = (cfg.get("TRADE_HOURS", "") or "").strip()     # e.g. 12:00-23:00 (Malaysia time); empty = all day
MAGIC = 151226                           # Setup A trades
MAGIC_B = 151227                         # Setup B trades
MAGICS = (MAGIC, MAGIC_B)               # grid trades (MAGIC_G) are managed separately

# ---------- settings changed from Telegram (saved in settings.json, override config.txt) ----------
SETTINGS_FILE = os.path.join(HERE, "settings.json")
try:
    _ov = json.load(open(SETTINGS_FILE, encoding="utf-8"))
except Exception:
    _ov = {}
TRADE_HOURS = _ov.get("TRADE_HOURS", TRADE_HOURS)
SETUP_A_ON = _ov.get("SETUP_A_ON", SETUP_A_ON)
PAUSED = _ov.get("PAUSED", False)


def save_settings():
    json.dump({"TRADE_HOURS": TRADE_HOURS, "SETUP_A_ON": SETUP_A_ON, "PAUSED": PAUSED},
              open(SETTINGS_FILE, "w", encoding="utf-8"))


import MetaTrader5 as mt5   # noqa: E402
import scanner              # noqa: E402  (same strategy file as the GitHub bot)

# ---------- MT5 connection ----------
def connect():
    kwargs = {}
    if cfg.get("MT5_LOGIN"):
        kwargs = dict(login=int(cfg["MT5_LOGIN"]), password=cfg.get("MT5_PASSWORD", ""),
                      server=cfg.get("MT5_SERVER", ""))
    if cfg.get("MT5_PATH"):                       # which MT5 app to use, if the PC has more than one
        kwargs["path"] = cfg["MT5_PATH"]
    if not mt5.initialize(**kwargs):
        raise RuntimeError(f"Could not connect to MT5: {mt5.last_error()} (is MetaTrader 5 open and logged in?)")
    if not mt5.symbol_select(SYMBOL, True):
        names = [s.name for s in (mt5.symbols_get() or []) if "XAU" in s.name.upper()]
        raise RuntimeError(f"Symbol {SYMBOL} not found. Gold symbols on this broker: {names}")
    print(f"Connected to MT5: {mt5.account_info().server if mt5.account_info() else '?'} · {SYMBOL}")


_conn = {"lost": None, "alerted": False}


def ensure_connected():
    """Check MT5 every 10s. If MT5 closed or logged out, try to reconnect and tell Telegram."""
    ok = mt5.terminal_info() is not None and mt5.account_info() is not None
    if not ok:
        try:
            mt5.shutdown()
            connect()
            ok = mt5.account_info() is not None
        except Exception as e:
            print("reconnect failed:", repr(e))
    if ok:
        if _conn["alerted"]:
            mins = int((time.time() - _conn["lost"]) / 60)
            _send_text(f"{TAG} · ✅ MT5 reconnected (was down about {mins} min). Grid is managed again.")
        _conn["lost"], _conn["alerted"] = None, False
        return True
    if _conn["lost"] is None:
        _conn["lost"] = time.time()
    if not _conn["alerted"] and time.time() - _conn["lost"] > 60:
        _send_text(f"{TAG} · ⚠️ MT5 not connected. Open MetaTrader 5 on the PC and log in to the demo account. "
                   f"Open grid trades are NOT being managed until it reconnects (their TP is still at the broker).")
        _conn["alerted"] = True
    return False


_offset = {"sec": None}


def server_offset():
    """MT5 candle times are in broker server time; find its offset from UTC using a fresh tick."""
    tick = mt5.symbol_info_tick(SYMBOL)
    if tick is not None:
        diff = tick.time - time.time()
        rounded = round(diff / 1800) * 1800
        if abs(diff - rounded) < 180:          # fresh tick -> reliable offset
            _offset["sec"] = rounded
            try:
                json.dump({"offset": rounded}, open("mt5_offset.json", "w"))
            except Exception:
                pass
    if _offset["sec"] is None:
        try:
            _offset["sec"] = json.load(open("mt5_offset.json"))["offset"]
        except Exception:
            _offset["sec"] = 2 * 3600            # most brokers: GMT+2 in winter
    return _offset["sec"]


def fetch_5m_mt5():
    rates = mt5.copy_rates_from_pos(SYMBOL, mt5.TIMEFRAME_M5, 0, 5000)
    if rates is None or len(rates) == 0:
        raise RuntimeError(f"MT5 gave no candles: {mt5.last_error()}")
    off = server_offset()
    bars = []
    for r in rates:
        t = datetime.fromtimestamp(int(r["time"]) - off, tz=timezone.utc)
        if scanner.market_open(t.replace(tzinfo=None)):
            bars.append(dict(time=t, open=float(r["open"]), high=float(r["high"]),
                             low=float(r["low"]), close=float(r["close"])))
    return bars


# ---------- plug MT5 into the scanner ----------
scanner.fetch_5m = fetch_5m_mt5
scanner.SETUP_A = SETUP_A_ON
scanner.SETUP_B = SETUP_B_ON
scanner.B_MAX_OPEN = MAX_OPEN_B
_raw_text, _raw_photo, _fmt = scanner.send_telegram, scanner.send_photo, scanner.format_msg


def _safe(fn, label):
    """Telegram can be slow or the internet can drop: retry 3 times, never crash the bot."""
    def wrapper(*a, **k):
        for i in range(3):
            try:
                return fn(*a, **k)
            except Exception as e:
                print(f"Telegram {label} failed (try {i + 1}/3):", repr(e)[:120])
                time.sleep(5)
        print(f"Telegram {label} skipped - bot keeps running.")
    return wrapper


_send_text = _safe(_raw_text, "message")
_send_photo = _safe(_raw_photo, "photo")
scanner.send_telegram = lambda text: _send_text(f"{TAG} · {text}")
scanner.send_photo = lambda path, caption: _send_photo(path, f"{TAG} · {caption}")
_fmt_b = scanner.format_msg_b
_feed = lambda txt: txt.replace("Twelve Data (may differ ~$1–2 from your broker)", "MT5 live (your broker)")
scanner.format_msg = lambda s: _feed(_fmt(s))
scanner.format_msg_b = lambda s: _feed(_fmt_b(s))


# ---------- auto-trading (demo) ----------
def bot_positions(magic=None):
    keep = MAGICS if magic is None else (magic,)
    return [p for p in (mt5.positions_get(symbol=SYMBOL) or []) if p.magic in keep]


def open_signals(magic):
    """Number of signals of one setup with at least one trade still open (each signal = 2 trades)."""
    return len({p.comment.split()[0] for p in bot_positions(magic) if p.comment.startswith("G")})


def send_order(sell, volume, price, sl, tp, comment, filling, magic=MAGIC):
    request = dict(action=mt5.TRADE_ACTION_DEAL, symbol=SYMBOL, volume=volume,
                   type=mt5.ORDER_TYPE_SELL if sell else mt5.ORDER_TYPE_BUY, price=price,
                   sl=sl, tp=tp, deviation=50, magic=magic, comment=comment,
                   type_time=mt5.ORDER_TIME_GTC, type_filling=filling)
    return mt5.order_send(request)


def in_trading_hours():
    """True if now (Malaysia time, UTC+8) is inside TRADE_HOURS (e.g. 12:00-23:00; overnight like 20:00-02:00 works)."""
    if not TRADE_HOURS or "-" not in TRADE_HOURS:
        return True
    try:
        a, b = [x.strip() for x in TRADE_HOURS.split("-", 1)]
        to_min = lambda s: int(s.split(":")[0]) * 60 + (int(s.split(":")[1]) if ":" in s else 0)
        start, end = to_min(a), to_min(b)
    except Exception:
        return True
    now = datetime.now(timezone.utc) + timedelta(hours=8)
    t = now.hour * 60 + now.minute
    return start <= t < end if start <= end else (t >= start or t < end)


def martingale_step():
    """Consecutive Setup A losses (SL before TP1) among the latest CLOSED signals, capped at MART_STEPS."""
    log = [e for e in scanner.LAST_STATE.get("log", []) if e.get("setup", "A") == "A" and "result" in e]
    streak = 0
    for e in reversed(log):
        r = e["result"]
        if "SL" in r and "TP" not in r:
            streak += 1
        elif "TP" in r:
            break
        # 'expired' without TP: neutral, keep looking back
    return min(streak, MART_STEPS)


def place_trade(sig):
    """Split trade for a new signal: trade A closes at TP1, trade B runs to TP2.
    When A hits TP1, manage_breakeven() moves B's SL to its entry."""
    if not AUTO_TRADE:
        return
    say = lambda t: _send_text(f"{TAG} · 🤖 {t}")
    acc = mt5.account_info()
    if acc is None:
        return say("Not trading: no MT5 account connected.")
    if acc.trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO and not ALLOW_LIVE:
        return say("Not trading: this is a REAL account. Auto-trading is set to demo only.")
    term = mt5.terminal_info()
    if term is not None and not term.trade_allowed:
        return say("Not trading: turn ON the <b>Algo Trading</b> button in MT5.")
    setup = sig.get("setup", "A")
    magic, limit = (MAGIC, MAX_OPEN) if setup == "A" else (MAGIC_B, MAX_OPEN_B)
    say = lambda t: _send_text(f"{TAG} · 🤖 [Setup {setup}] {t}")
    if PAUSED:
        return say("Bot is paused (/resume to start again) → not traded.")
    if not in_trading_hours():
        return say(f"Signal outside trading hours ({TRADE_HOURS} MYT) → not traded.")
    n_open = open_signals(magic)
    if n_open >= limit:
        return say(f"Skipped: already {n_open} Setup {setup} signals open (max {limit}).")

    info = mt5.symbol_info(SYMBOL)
    tick = mt5.symbol_info_tick(SYMBOL)
    sell = sig["side"].startswith("SELL")
    price = tick.bid if sell else tick.ask
    sl = round(sig["sl"], info.digits)
    tp1, tp2 = round(sig["tp1"], info.digits), round(sig["tp2"], info.digits)
    min_dist = (info.trade_stops_level or 0) * info.point
    if (sell and not (sl - price > min_dist and price - tp1 > min_dist)) or \
       (not sell and not (price - sl > min_dist and tp1 - price > min_dist)):
        return say(f"Skipped: price {price:.2f} already too close to/past SL {sl:.2f} or TP1 {tp1:.2f}.")

    lot, mart_txt = LOT, ""
    if setup == "A" and MARTINGALE:
        if acc.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO:
            k = martingale_step()
            lot = LOT * (MART_MULT ** k)
            mart_txt = (f"\nMartingale step {k}/{MART_STEPS}: " +
                        (f"{k} loss(es) in a row → lot ×{MART_MULT ** k:g}" if k else "last signal won → base lot"))
        else:
            mart_txt = "\nMartingale is demo-only → base lot on this real account"
    step = info.volume_step or 0.01
    volume = max(info.volume_min, round(round(lot / step) * step, 2))
    filling = mt5.ORDER_FILLING_FOK if info.filling_mode & 1 else (
        mt5.ORDER_FILLING_IOC if info.filling_mode & 2 else mt5.ORDER_FILLING_RETURN)
    sid = f"G{setup}{int(time.time()) % 100000}"
    done = []
    for label, tp in (("TP1", tp1), ("TP2", tp2)):
        r = send_order(sell, volume, price, sl, tp, f"{sid} {label}", filling, magic)
        if r is None or r.retcode != mt5.TRADE_RETCODE_DONE:
            err = mt5.last_error() if r is None else f"{r.retcode} {r.comment}"
            say(f"Order {label} failed: {err}")
        else:
            done.append((label, r))
    if done:
        mode = "DEMO" if acc.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO else "REAL"
        lines = "\n".join(f"{lab}: ticket {r.order} @ {r.price:.2f} → TP {tp1 if lab == 'TP1' else tp2:.2f}" for lab, r in done)
        say(f"<b>Opened {'SELL' if sell else 'BUY'} 2 × {volume} lot</b> · SL {sl:.2f}\n{lines}\n"
            f"When TP1 hits, I move the TP2 trade's SL to entry.\nSetup {setup} signals open: {n_open + 1}/{limit} · {mode}{mart_txt}")


def manage_breakeven():
    """If a signal's TP1 trade is gone (TP1 hit) but its TP2 trade is open, move the TP2 trade's SL to entry."""
    pos = bot_positions()
    open_ids = {p.comment.split()[0] for p in pos if p.comment.endswith("TP1")}
    for p in pos:
        if not p.comment.endswith("TP2"):
            continue
        sid = p.comment.split()[0]
        sell = p.type == mt5.POSITION_TYPE_SELL
        at_entry = abs(p.sl - p.price_open) < 1e-6 or (sell and p.sl <= p.price_open) or (not sell and p.sl >= p.price_open)
        if sid in open_ids or at_entry:
            continue
        tick = mt5.symbol_info_tick(SYMBOL)
        now_price = tick.ask if sell else tick.bid
        if (sell and now_price >= p.price_open) or (not sell and now_price <= p.price_open):
            # price already back at/through entry -> close the rest at market (breakeven-ish)
            r = mt5.order_send(dict(action=mt5.TRADE_ACTION_DEAL, symbol=SYMBOL, volume=p.volume,
                                    type=mt5.ORDER_TYPE_BUY if sell else mt5.ORDER_TYPE_SELL, position=p.ticket,
                                    price=now_price, deviation=50, magic=p.magic, comment=f"{sid} BE",
                                    type_time=mt5.ORDER_TIME_GTC))
            _send_text(f"{TAG} · 🤖 TP1 hit, price already back at entry → closed the TP2 trade ({p.ticket}) @ {now_price:.2f}")
            continue
        r = mt5.order_send(dict(action=mt5.TRADE_ACTION_SLTP, symbol=SYMBOL, position=p.ticket,
                                sl=p.price_open, tp=p.tp))
        if r is not None and r.retcode == mt5.TRADE_RETCODE_DONE:
            _send_text(f"{TAG} · 🤖 TP1 hit → SL of the TP2 trade ({p.ticket}) moved to entry {p.price_open:.2f}")
        else:
            print("breakeven move failed:", None if r is None else (r.retcode, r.comment))


scanner.ON_SIGNAL = place_trade


# ---------- Setup G: grid (demo only) ----------
GRID_FILE = "grid_state.json"


def grid_state():
    try:
        return json.load(open(GRID_FILE))
    except Exception:
        return {}


def save_grid_state(g):
    json.dump(g, open(GRID_FILE, "w"))


def grid_worst_loss():
    """Loss if the basket fills every layer and then hits the hard stop (1 lot = 100 oz)."""
    n = len(GRID_LOTS)
    return sum(l * 100 * (GRID_GAP * n - GRID_GAP * i) for i, l in enumerate(GRID_LOTS))


def grid_trend():
    """BUY if the last CLOSED 1H candle is above the 1H EMA, else SELL."""
    rates = mt5.copy_rates_from_pos(SYMBOL, mt5.TIMEFRAME_H1, 1, 400)
    if rates is None or len(rates) < GRID_EMA + 5:
        return None
    e = None
    for r in rates:
        c = float(r["close"])
        e = c if e is None else e + (c - e) * 2 / (GRID_EMA + 1)
    return "BUY" if float(rates[-1]["close"]) > e else "SELL"


def grid_atr():
    """Average size of recent 1H candles (ATR 14) from MT5's own H1 data."""
    rates = mt5.copy_rates_from_pos(SYMBOL, mt5.TIMEFRAME_H1, 1, 200)
    if rates is None or len(rates) < 20:
        return None
    a, prev = None, None
    for r in rates:
        h, l, c = float(r["high"]), float(r["low"]), float(r["close"])
        tr = h - l if prev is None else max(h, prev) - min(l, prev)
        a = tr if a is None else a + (tr - a) / 14
        prev = c
    return a


def grid_tp_distance():
    """Basket TP distance for a NEW basket: GRID_TP, or bigger when gold moves fast (smart TP)."""
    if GRID_TP_ATR <= 0:
        return GRID_TP, None
    a = grid_atr()
    if a is None:
        return GRID_TP, None
    return max(GRID_TP, GRID_TP_ATR * a), a


def grid_send(sell, volume, sl, tp, comment):
    info = mt5.symbol_info(SYMBOL)
    tick = mt5.symbol_info_tick(SYMBOL)
    price = tick.bid if sell else tick.ask
    step = info.volume_step or 0.01
    volume = max(info.volume_min, round(round(volume / step) * step, 2))
    filling = mt5.ORDER_FILLING_FOK if info.filling_mode & 1 else (
        mt5.ORDER_FILLING_IOC if info.filling_mode & 2 else mt5.ORDER_FILLING_RETURN)
    r = send_order(sell, volume, price, round(sl, info.digits), round(tp, info.digits), comment, filling, MAGIC_G)
    if r is None or r.retcode != mt5.TRADE_RETCODE_DONE:
        raise RuntimeError(f"grid order failed: {mt5.last_error() if r is None else (r.retcode, r.comment)}")
    return r


def manage_grid():
    """One grid basket at a time, in the 1H trend direction:
    layer 1 at market; a new layer every GRID_GAP against the last one (lots GRID_LOTS);
    basket TP = average price + GRID_TP (set on every order at the broker);
    hard stop = one gap beyond the last possible layer (set on every order at the broker)."""
    if not (AUTO_TRADE and GRID_ON):
        return
    acc = mt5.account_info()
    if acc is None or (acc.trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO and not GRID_ALLOW_REAL):
        return                                                  # grid is DEMO ONLY unless GRID_ALLOW_REAL=yes
    term = mt5.terminal_info()
    if term is not None and not term.trade_allowed:
        return
    say = lambda t: _send_text(f"{TAG} · 🧱 <b>[Grid]</b> {t}")
    g = grid_state()
    pos = sorted([p for p in (mt5.positions_get(symbol=SYMBOL) or []) if p.magic == MAGIC_G],
                 key=lambda p: (getattr(p, "time_msc", 0), p.ticket))
    tick = mt5.symbol_info_tick(SYMBOL)
    if tick is None or abs(tick.time - server_offset() - time.time()) > 180:
        return                                                  # market closed / no fresh price

    # basket just closed (TP or hard stop at the broker) -> report the result
    if not pos and g.get("open"):
        deals = mt5.history_deals_get(datetime.fromtimestamp(g["started"] - 60), datetime.now()) or []
        pnl = sum(d.profit + d.swap + d.commission for d in deals if d.magic == MAGIC_G)
        say(f"Basket closed: {'✅ profit' if pnl >= 0 else '❌ loss'} <b>{pnl:+.2f}</b> "
            f"({g.get('layers', 1)} layer(s), {g.get('side')})")
        g = {"open": False}
        save_grid_state(g)

    if not pos:
        if PAUSED or not in_trading_hours():
            return                                              # no new basket when paused / outside TRADE_HOURS
        blocked = scanner.news_block(datetime.now(timezone.utc))
        if blocked:
            return                                              # no new basket around big news
        worst = grid_worst_loss()
        if GRID_BALANCE_GUARD and acc.balance < worst:
            if not g.get("warned_balance"):
                say(f"Not starting a basket: balance {acc.balance:,.0f} is below the full-basket risk "
                    f"{worst:,.0f} (8 layers + one more gap). Use a bigger demo balance or smaller GRID_LOTS.")
                g["warned_balance"] = True
                save_grid_state(g)
            return
        side = grid_trend()
        if side is None:
            return
        sell = side == "SELL"
        price = tick.bid if sell else tick.ask
        n = len(GRID_LOTS)
        stop = (price + GRID_GAP * n if sell else price - GRID_GAP * n) if GRID_HARD_STOP else 0.0
        tpd, atr_now = grid_tp_distance()
        tp = price - tpd if sell else price + tpd
        r = grid_send(sell, GRID_LOTS[0], stop, tp, "GG L1")
        g = {"open": True, "side": side, "first": r.price, "stop": stop, "layers": 1,
             "started": int(time.time()), "tp_dist": tpd}
        save_grid_state(g)
        stop_txt = f"hard stop {stop:.2f}" if GRID_HARD_STOP else "no hard stop"
        tp_txt = (f" (smart TP ${tpd:.2f}, 1H ATR {atr_now:.1f})" if atr_now is not None else "")
        say(f"Basket started: <b>{side}</b> L1 {GRID_LOTS[0]} @ {r.price:.2f}\n"
            f"TP {tp:.2f}{tp_txt} · next layer {'+' if sell else '-'}{GRID_GAP:g} · {stop_txt}\n"
            f"Closes on a 1H trend flip once it has {GRID_CUT_LAYERS}+ layers")
        return

    # basket open: add a layer if price moved one gap against the last layer
    sell = pos[0].type == mt5.POSITION_TYPE_SELL
    if not g.get("open"):                                       # bot restarted: rebuild from positions
        first = pos[0].price_open
        g = {"open": True, "side": "SELL" if sell else "BUY", "first": first, "layers": len(pos),
             "stop": pos[0].sl, "started": int(getattr(pos[0], "time", time.time()))}
        try:                                                    # keep the TP distance the basket already has
            v = sum(p.volume for p in pos)
            av = sum(p.price_open * p.volume for p in pos) / v
            if pos[0].tp:
                g["tp_dist"] = max(GRID_TP, abs(pos[0].tp - av))
        except Exception:
            pass
    # hard stop switched off -> remove any stop left on open grid trades (e.g. from an older version)
    if not GRID_HARD_STOP and any(p.sl for p in pos):
        for p in pos:
            if p.sl:
                mt5.order_send(dict(action=mt5.TRADE_ACTION_SLTP, symbol=SYMBOL, position=p.ticket, sl=0.0, tp=p.tp))
        g["stop"] = None
        save_grid_state(g)
        say(f"Removed the hard stop from {len(pos)} open grid trade(s) (GRID_HARD_STOP=no). TP stays.")
    # trend-flip cut: basket deep enough and the 1H trend turned against it -> close everything
    if len(pos) >= GRID_CUT_LAYERS:
        tr = grid_trend()
        if tr is not None and tr != ("SELL" if sell else "BUY"):
            floating = sum(getattr(p, "profit", 0) + getattr(p, "swap", 0) for p in pos)
            for p in pos:
                close_price = tick.ask if sell else tick.bid
                mt5.order_send(dict(action=mt5.TRADE_ACTION_DEAL, symbol=SYMBOL, volume=p.volume,
                                    type=mt5.ORDER_TYPE_BUY if sell else mt5.ORDER_TYPE_SELL, position=p.ticket,
                                    price=close_price, deviation=50, magic=MAGIC_G, comment="GG trendcut",
                                    type_time=mt5.ORDER_TIME_GTC))
            say(f"⚠️ 1H trend flipped to {tr} with {len(pos)} layers open → closing the whole basket "
                f"(about {floating:+,.2f})")
            save_grid_state(g)
            return
    last = pos[-1].price_open
    price = tick.ask if sell else tick.bid
    nxt = last + GRID_GAP if sell else last - GRID_GAP
    if len(pos) < len(GRID_LOTS) and ((sell and price >= nxt) or (not sell and price <= nxt)):
        k = len(pos)
        grid_send(sell, GRID_LOTS[k], (g.get("stop") or 0.0) if GRID_HARD_STOP else 0.0, pos[0].tp, f"GG L{k + 1}")
        pos = sorted([p for p in (mt5.positions_get(symbol=SYMBOL) or []) if p.magic == MAGIC_G],
                     key=lambda p: (getattr(p, "time_msc", 0), p.ticket))
        vol = sum(p.volume for p in pos)
        avg = sum(p.price_open * p.volume for p in pos) / vol
        tpd = g.get("tp_dist") or GRID_TP
        tp = avg - tpd if sell else avg + tpd
        info = mt5.symbol_info(SYMBOL)
        for p in pos:                                           # same basket TP on every layer
            mt5.order_send(dict(action=mt5.TRADE_ACTION_SLTP, symbol=SYMBOL, position=p.ticket,
                                sl=round((g.get("stop") or 0.0) if GRID_HARD_STOP else 0.0, info.digits),
                                tp=round(tp, info.digits)))
        g["layers"] = len(pos)
        save_grid_state(g)
        cut_txt = (f"⚠️ trend-flip cut now ACTIVE ({len(pos)} layers)" if len(pos) >= GRID_CUT_LAYERS
                   else f"trend-flip cut from layer {GRID_CUT_LAYERS}")
        say(f"Layer {k + 1} added: {GRID_LOTS[k]} lot · {len(pos)}/{len(GRID_LOTS)} layers · {vol:.2f} lot total\n"
            f"Average {avg:.2f} → new basket TP {tp:.2f} · {cut_txt}")


# ---------- Telegram commands: /pnl /status /help ----------
_tg = {"offset": None}
NAMES = {MAGIC: "Setup A · 1H line", MAGIC_B: "Setup B · EMA scalp", MAGIC_G: "Grid"}


def pnl_report():
    acc = mt5.account_info()
    if acc is None and ensure_connected():
        acc = mt5.account_info()
    if acc is None:
        return (f"⚠️ MT5 not connected ({mt5.last_error()}). Open MetaTrader 5 on the PC and log in to the demo account "
                "(File → Login to Trade Account). The bot reconnects by itself within 10 seconds.")
    pos = [p for p in (mt5.positions_get(symbol=SYMBOL) or []) if p.magic in NAMES]
    lines = [f"💰 <b>Account</b> ({'DEMO' if acc.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO else 'REAL'})"
             + (f" · {'🟢 inside' if in_trading_hours() else '⏸ outside'} trading hours {TRADE_HOURS}" if TRADE_HOURS else ""),
             f"Balance: {acc.balance:,.2f} · Equity: {acc.equity:,.2f}",
             f"Open P&amp;L: <b>{acc.equity - acc.balance:+,.2f}</b> · Free margin: {acc.margin_free:,.2f}"]
    for mg, name in NAMES.items():
        ps = [p for p in pos if p.magic == mg]
        if not ps:
            continue
        fl = sum(p.profit + p.swap for p in ps)
        vol = sum(p.volume for p in ps)
        side = "BUY" if ps[0].type == mt5.POSITION_TYPE_BUY else "SELL"
        extra = ""
        if mg == MAGIC_G:
            avg = sum(p.price_open * p.volume for p in ps) / vol
            extra = f" · {len(ps)}/{len(GRID_LOTS)} layers · avg {avg:.2f} · TP {ps[0].tp:.2f} · stop {ps[0].sl:.2f}"
        lines.append(f"\n<b>{name}</b>: {len(ps)} trades {side} · {vol:.2f} lot · <b>{fl:+,.2f}</b>{extra}")
    if not pos:
        lines.append("\nNo bot trades open.")
    closed = closed_trades(1)
    if closed:
        lines.append("\n📅 <b>Closed today</b>")
        for mg, name in NAMES.items():
            cs = [c for c in closed if c["magic"] == mg]
            if cs:
                lines.append(f"{name}: <b>{sum(c['pnl'] for c in cs):+,.2f}</b> ({len(cs)} closed)")
        lines.append(f"Total: <b>{sum(c['pnl'] for c in closed):+,.2f}</b>")
    else:
        lines.append("\n📅 No closed bot trades today yet.")
    return "\n".join(lines)


def closed_trades(days):
    """Bot trades CLOSED in the last `days` Malaysia days (1 = today). Grid layers closed together = 1 basket."""
    off = server_offset()
    now_utc = datetime.now(timezone.utc)
    deals = mt5.history_deals_get(datetime.now() - timedelta(days=days + 2), datetime.now() + timedelta(days=1)) or []
    deals = [d for d in deals if d.magic in NAMES]
    myt_today = (now_utc + timedelta(hours=8)).date()
    first_day = myt_today - timedelta(days=days - 1)
    to_myt = lambda d: datetime.fromtimestamp(d.time - off, tz=timezone.utc) + timedelta(hours=8)
    opens = {d.position_id: d for d in deals if d.entry == 0}
    pos = {}
    for d in deals:
        p = pos.setdefault(d.position_id, {"pnl": 0.0, "out": None})
        p["pnl"] += d.profit + d.swap + d.commission
        if d.entry in (1, 2, 3):
            p["out"] = d
    out = []
    for pid, p in pos.items():
        d = p["out"]
        if d is None or to_myt(d).date() < first_day:
            continue
        o = opens.get(pid)
        out.append(dict(magic=d.magic, time=to_myt(d), side="SELL" if d.type == 0 else "BUY",
                        lots=d.volume, open=o.price if o else None, close=d.price, pnl=p["pnl"]))
    # grid: layers that closed in the same minute = one basket
    baskets = {}
    rest = []
    for c in out:
        if c["magic"] == MAGIC_G:
            k = c["time"].strftime("%Y%m%d%H%M")
            b = baskets.setdefault(k, dict(magic=MAGIC_G, time=c["time"], side=c["side"], lots=0.0,
                                           open=None, close=c["close"], pnl=0.0, layers=0))
            b["lots"] += c["lots"]
            b["pnl"] += c["pnl"]
            b["layers"] += 1
        else:
            rest.append(c)
    return sorted(rest + list(baskets.values()), key=lambda c: c["time"])


def history_report(days):
    cs = closed_trades(days)
    title = "today" if days == 1 else f"last {days} days"
    if not cs:
        return f"📜 <b>History ({title})</b>\nNo closed bot trades."
    lines = [f"📜 <b>History ({title})</b>"]
    short = {MAGIC: "A", MAGIC_B: "B", MAGIC_G: "Grid"}
    shown = cs[-25:]
    if len(cs) > 25:
        lines.append(f"<i>(showing the last 25 of {len(cs)})</i>")
    for c in shown:
        icon = "✅" if c["pnl"] > 0 else ("➖" if abs(c["pnl"]) < 0.5 else "❌")
        if c["magic"] == MAGIC_G:
            what = f"Grid basket {c['side']} · {c['layers']} layer(s) · {c['lots']:.2f} lot · closed {c['close']:.2f}"
        else:
            what = (f"{short[c['magic']]} {c['side']} {c['lots']:.2f} · "
                    f"{c['open']:.2f} → {c['close']:.2f}" if c["open"] else f"{short[c['magic']]} {c['side']} {c['lots']:.2f}")
        lines.append(f"{icon} {c['time']:%d %b %H:%M} · {what} · <b>{c['pnl']:+,.2f}</b>")
    lines.append("")
    for mg, name in NAMES.items():
        g = [c for c in cs if c["magic"] == mg]
        if g:
            w = sum(1 for c in g if c["pnl"] > 0.5)
            l = sum(1 for c in g if c["pnl"] < -0.5)
            lines.append(f"<b>{name}</b>: {len(g)} closed · {w} win · {l} loss · <b>{sum(c['pnl'] for c in g):+,.2f}</b>")
    lines.append(f"<b>Total: {sum(c['pnl'] for c in cs):+,.2f}</b>")
    return "\n".join(lines)


def settings_text():
    return (f"⚙️ <b>Settings</b>\n"
            f"Status: {'⏸ PAUSED (/resume)' if PAUSED else '▶️ running'}\n"
            f"Trading hours: {TRADE_HOURS + ' MYT' if TRADE_HOURS else 'all day (24h)'}\n"
            f"Grid: {'ON' if GRID_ON else 'OFF'} · gap {GRID_GAP:g} · TP {GRID_TP:g}{f' (smart: {GRID_TP_ATR:g}×ATR)' if GRID_TP_ATR > 0 else ''} · {len(GRID_LOTS)} layers · cut from layer {GRID_CUT_LAYERS}\n"
            f"Setup A: {'ON' if SETUP_A_ON else 'OFF'}")


def set_paused(v):
    global PAUSED
    PAUSED = v
    save_settings()


def cmd_hours(arg):
    global TRADE_HOURS
    arg = arg.strip().lower()
    if arg in ("24", "24h", "all", "allday", "off", "0"):
        TRADE_HOURS = ""
    elif "-" in arg:
        try:
            a, b = [x.strip() for x in arg.split("-", 1)]
            fix = lambda t: (f"{int(t.split(':')[0]):02d}:{int(t.split(':')[1]):02d}" if ":" in t else f"{int(t):02d}:00")
            a, b = fix(a), fix(b)
            if not (0 <= int(a[:2]) <= 24 and 0 <= int(b[:2]) <= 24 and int(a[3:]) < 60 and int(b[3:]) < 60):
                raise ValueError
            TRADE_HOURS = f"{a}-{b}"
        except Exception:
            return "❌ Format: /hours 12:00-23:00 or /hours 24"
    else:
        return f"Trading hours now: {TRADE_HOURS + ' MYT' if TRADE_HOURS else 'all day'}.\nChange: /hours 12:00-23:00 or /hours 24"
    save_settings()
    return f"✅ Trading hours set to <b>{TRADE_HOURS + ' MYT' if TRADE_HOURS else 'all day (24h)'}</b>. Open trades are always managed."


def cmd_setup_a(arg):
    global SETUP_A_ON
    arg = arg.strip().lower()
    if arg not in ("on", "off"):
        return f"Setup A is {'ON' if SETUP_A_ON else 'OFF'}. Change: /setupa on or /setupa off"
    SETUP_A_ON = arg == "on"
    scanner.SETUP_A = SETUP_A_ON
    save_settings()
    return f"✅ Setup A <b>{'ON' if SETUP_A_ON else 'OFF'}</b>." + (" Open Setup A trades are still managed." if not SETUP_A_ON else "")


def check_commands():
    """Answer /pnl, /status, /help sent from YOUR chat (other chats are ignored)."""
    params = {"timeout": 0}
    if _tg["offset"] is not None:
        params["offset"] = _tg["offset"]
    r = scanner.requests.get(f"https://api.telegram.org/bot{cfg['TELEGRAM_BOT_TOKEN']}/getUpdates",
                             params=params, timeout=20).json()
    for u in r.get("result", []):
        _tg["offset"] = u["update_id"] + 1
        msg = u.get("message") or {}
        if str(msg.get("chat", {}).get("id")) != str(cfg["TELEGRAM_CHAT_ID"]):
            continue
        text = (msg.get("text") or "").strip().lower()
        parts = text.split()
        cmd = parts[0].split("@")[0] if parts else ""
        if cmd in ("/pnl", "/status", "pnl", "status"):
            _send_text(f"{TAG} · {pnl_report()}")
        elif cmd in ("/history", "history"):
            days = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
            _send_text(f"{TAG} · {history_report(max(1, min(days, 90)))}")
        elif cmd in ("/hours", "hours"):
            _send_text(f"{TAG} · {cmd_hours(parts[1] if len(parts) > 1 else '')}")
        elif cmd in ("/pause", "pause"):
            set_paused(True)
            _send_text(f"{TAG} · ⏸ <b>Paused.</b> No new trades or grid baskets. "
                       f"Open trades are still managed (layers, TP). Send /resume to start again.")
        elif cmd in ("/resume", "resume"):
            set_paused(False)
            _send_text(f"{TAG} · ▶️ <b>Resumed.</b> New trades and baskets allowed again.")
        elif cmd in ("/setupa", "setupa"):
            _send_text(f"{TAG} · {cmd_setup_a(parts[1] if len(parts) > 1 else '')}")
        elif cmd in ("/settings", "settings"):
            _send_text(f"{TAG} · {settings_text()}")
        elif cmd in ("/help", "/start", "help"):
            _send_text(f"{TAG} · Commands:\n/pnl: balance, open P&amp;L per setup, today's closed P&amp;L\n"
                       f"/history: today's closed trades\n/history 7: last 7 days (any number up to 90)\n"
                       f"/settings: current settings\n"
                       f"/hours 24: trade all day\n/hours 12:00-23:00: trade only these hours (MYT)\n"
                       f"/pause: stop new trades (open ones still managed)\n/resume: start again\n"
                       f"/setupa on or /setupa off: Setup A on/off\n/help: this list")


def main():
    connect()
    print("Gold scanner (MT5) running. Checks 5s after every 5m candle closes. Close this window to stop.")
    acc = mt5.account_info()
    mode = "DEMO" if acc and acc.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO else "REAL"
    auto = (f"Auto-trading ON: 2 × {LOT} lot per signal (TP1 + TP2) · "
            f"Setup A {'max ' + str(MAX_OPEN) + ' open' if SETUP_A_ON else 'OFF'}"
            f"{f' · martingale ×{MART_MULT:g} max {MART_STEPS} steps (demo only)' if MARTINGALE else ''}"
            f" · Setup B {'max ' + str(MAX_OPEN_B) + ' open' if SETUP_B_ON else 'OFF'}"
            f" · Grid {'ON (' + ('REAL ALLOWED' if GRID_ALLOW_REAL else 'demo only') + '): gap ' + format(GRID_GAP, 'g') + ' · TP ' + format(GRID_TP, 'g') + (' (smart ' + format(GRID_TP_ATR, 'g') + '×ATR)' if GRID_TP_ATR > 0 else '') + ' · lots ' + '/'.join(format(x, 'g') for x in GRID_LOTS) + ' · trend cut from layer ' + str(GRID_CUT_LAYERS) + (' · hard stop' if GRID_HARD_STOP else ' · no hard stop') if GRID_ON else 'OFF'}"
            if AUTO_TRADE else "Auto-trading OFF (signals only)")
    if AUTO_TRADE and mode == "REAL" and not ALLOW_LIVE:
        auto = ("Setup A/B BLOCKED on real account · Grid ON (GRID_ALLOW_REAL=yes)" if (GRID_ON and GRID_ALLOW_REAL)
                else "Auto-trading BLOCKED: real account (demo only)")
    if AUTO_TRADE and GRID_ON and not GRID_BALANCE_GUARD and acc:
        auto += (f"\n⚠️ Balance guard OFF: worst full basket about {grid_worst_loss():,.0f} vs balance "
                 f"{acc.balance:,.0f} - one strong trend can wipe the account.")
    hours = f"Trading hours: {TRADE_HOURS} MYT (open trades are managed all day)" if TRADE_HOURS else "Trading hours: all day"
    if PAUSED:
        hours += "\n⏸ PAUSED from Telegram: no new trades. Send /resume to start again."
    _send_text(f"{TAG} · ✅ <b>Gold bot (MT5) started</b> on this PC · {SYMBOL} · {mode}\n{auto}\n{hours}\n"
               f"Send /pnl or /history anytime (/help for all commands).")
    print(auto)
    try:                                           # ignore commands sent while the bot was off
        r = scanner.requests.get(f"https://api.telegram.org/bot{cfg['TELEGRAM_BOT_TOKEN']}/getUpdates",
                                 params={"offset": -1, "timeout": 0}, timeout=20).json()
        if r.get("result"):
            _tg["offset"] = r["result"][-1]["update_id"] + 1
    except Exception:
        pass
    first = True
    while True:
        if not first:
            nxt = (int(time.time()) // 300 + 1) * 300 + 5
            while time.time() < nxt:                  # every 10s: breakeven after TP1 + grid basket
                try:
                    connected = ensure_connected()
                except Exception as e:
                    connected = False
                    print("connection check error:", repr(e))
                if AUTO_TRADE and connected:
                    try:
                        manage_breakeven()
                    except Exception as e:
                        print("breakeven check error:", repr(e))
                    try:
                        manage_grid()
                    except Exception as e:
                        print("grid error:", repr(e))
                try:
                    check_commands()
                except Exception as e:
                    print("telegram command error:", repr(e))
                time.sleep(max(1, min(10, nxt - time.time())))
        first = False
        try:
            if not ensure_connected():
                time.sleep(10)
                continue
            print(datetime.now().strftime("%d %b %H:%M:%S"), end=" · ")
            scanner.main()
        except SystemExit:
            pass                                  # error already counted / alerted by scanner
        except Exception as e:
            print("ERROR:", repr(e))


if __name__ == "__main__":
    main()
