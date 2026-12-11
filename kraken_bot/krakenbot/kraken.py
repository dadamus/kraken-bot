"""Private Kraken API: live balance, entry prices, deposits/withdrawals/transfers and market orders."""
import base64
import hashlib
import hmac
import json
import math
import os
import time
import urllib.parse
from datetime import datetime

import requests

from . import config, portfolio
from .i18n import t

# A buy the bot sent stays "pending" until its trade shows up in the trade history. Until then the new coins
# look like coins from outside the history and would get the manual entry price (see sync_live). An order not
# in the history after this long is taken as never filled.
PENDING_BUY_MAX_S = 1800

# Ledger entries that move money into or out of the spot balance without trading. "transfer" is a move between
# the account's own wallets: spot <-> derivatives (subtypes spottofutures / spotfromfutures), spot <-> staking.
# The bot only sees the spot balance, so such a move looks like a loss or a profit unless it is counted here.
FLOW_TYPES = ("deposit", "withdrawal", "transfer")


def kraken_private(path, data):
    key, secret = os.environ.get("KRAKEN_API_KEY"), os.environ.get("KRAKEN_API_SECRET")
    if not key or not secret:
        raise RuntimeError(t("no_kraken_keys"))
    data = dict(data, nonce=str(int(time.time() * 1000)))
    post = urllib.parse.urlencode(data)
    sha = hashlib.sha256((data["nonce"] + post).encode()).digest()
    sig = hmac.new(base64.b64decode(secret), path.encode() + sha, hashlib.sha512)
    r = requests.post(config.KRAKEN + path, data=data, timeout=20,
                      headers={**config.UA, "API-Key": key, "API-Sign": base64.b64encode(sig.digest()).decode()})
    r.raise_for_status()
    j = r.json()
    if j.get("error"):
        raise RuntimeError(f"Kraken: {j['error']}")
    return j["result"]


def kraken_pairs(pairs):
    """Pair data from Kraken: internal name, asset codes (XBTEUR -> XXBT / ZEUR), precision, minimum."""
    r = requests.get(f"{config.KRAKEN}/0/public/AssetPairs", params={"pair": ",".join(pairs)},
                     headers=config.UA, timeout=20)
    r.raise_for_status()
    data = r.json()
    if data.get("error"):
        raise RuntimeError(f"Kraken: {data['error']}")
    info = {v["altname"]: {"key": k, "base": v["base"], "quote": v["quote"],
                           "lot_decimals": int(v["lot_decimals"]), "pair_decimals": int(v["pair_decimals"]),
                           "ordermin": float(v["ordermin"])}
            for k, v in data["result"].items() if v["altname"] in pairs}
    if set(pairs) - set(info):
        raise RuntimeError(t("unknown_pairs", pairs=sorted(set(pairs) - set(info))))
    if len({i["quote"] for i in info.values()}) != 1:
        raise RuntimeError(t("mixed_quotes"))
    return info


def kraken_trades(max_pages=10):
    trades, ofs = [], 0
    for _ in range(max_pages):  # Kraken returns 50 trades per page
        res = kraken_private("/0/private/TradesHistory", {"ofs": ofs})
        page = list(res["trades"].values())
        trades += page
        ofs += len(page)
        if not page or ofs >= int(res["count"]):
            break
    return sorted(trades, key=lambda x: float(x["time"]))


def kraken_ledger(since, max_pages=10):
    """All ledger entries booked after `since` (unix time), oldest first. One query for every type ("all" is
    Kraken's default filter): apply_cash_flows picks the FLOW_TYPES, and the trades in between keep the
    window (ledger_checked) short."""
    entries, ofs = [], 0
    for _ in range(max_pages):  # Kraken returns 50 entries per page
        res = kraken_private("/0/private/Ledgers", {"type": "all", "start": since, "ofs": ofs})
        page = list(res["ledger"].values())
        entries += page
        ofs += len(page)
        if not page or ofs >= int(res["count"]):
            break
    return sorted(entries, key=lambda x: float(x["time"]))


def same_move(a, b):
    """Two cash-flow records are one money move: the same asset and amount, under the same ledger reference
    or at the same moment. Kraken books a transfer to or from the derivatives wallet as two ledger entries
    (seen 2026-12-11: two "transfer / spottofutures" entries of -50 EUR, same time, the balance down 50 once)."""
    return (a["asset"] == b["asset"] and abs(a["amount"] - b["amount"]) < 1e-9
            and ((a.get("refid") and a.get("refid") == b.get("refid")) or abs(flow_ts(a) - flow_ts(b)) < 1e-3))


def flow_ts(f):
    """A cash-flow record's unix time (records from before "ts" only have the minute)."""
    return f.get("ts") or datetime.strptime(f["time"], "%Y-%m-%d %H:%M").timestamp()


def move_reference(state, info, asset, amount, eur):
    """Moves the return reference and the "do nothing" benchmark by a flow (negative values undo one)."""
    state["start_eur"] = round(state["start_eur"] + eur, 2)
    hold = state.get("hold_start")
    if hold:  # the benchmark gets the same money, in the same asset
        pair = next((p for p, i in info.items() if i["base"] == asset), None)
        if pair:
            hold["coins"][pair] = hold["coins"].get(pair, 0.0) + amount
        else:
            hold["eur"] += amount


def flow_kind(f):
    sub = f.get("subtype") or ""  # e.g. spottofutures: kept so the log shows which wallet it went to
    return t(f"cash_flow_{f['type']}") + (f" ({sub})" if sub else "")


def undo_double_counted_flows(state, info):
    """Up to 2.14.0 both ledger entries of a transfer to the derivatives wallet were counted: the second
    record is removed and its move of the reference undone. Records from then carry no refid, so they match
    by time, asset and amount."""
    flows, kept = state.get("cash_flows") or [], []
    for f in flows:
        if any(same_move(k, f) for k in kept):
            move_reference(state, info, f["asset"], -f["amount"], -f["eur"])
            print(t("cash_flow_twice", kind=flow_kind(f), amount=f["amount"], asset=f["asset"],
                    start=state["start_eur"]))
        else:
            kept.append(f)
    if len(kept) < len(flows):
        state["cash_flows"] = kept


def apply_cash_flows(state, info, prices, entries):
    """Moves the return/drawdown reference (start_eur) by money deposited, withdrawn or moved to / from
    another wallet of the account (FLOW_TYPES), so a deposit is not counted as profit nor a transfer to the
    derivatives wallet as a loss. Coins are valued at the current price; other assets are ignored. A second
    ledger entry of a move already counted (same_move) is skipped."""
    quote = next(iter(info.values()))["quote"]
    value = {quote: 1.0, **{i["base"]: prices[p] for p, i in info.items()}}
    for x in entries:
        state["ledger_checked"] = max(state["ledger_checked"], float(x["time"]))
        if x["type"] not in FLOW_TYPES or x["asset"] not in value:
            continue
        amount = float(x["amount"]) - float(x.get("fee") or 0)  # how much the balance changed
        sub = x.get("subtype") or ""
        flow = {"time": datetime.fromtimestamp(float(x["time"])).strftime("%Y-%m-%d %H:%M"), "ts": float(x["time"]),
                "type": x["type"], **({"subtype": sub} if sub else {}), "asset": x["asset"], "amount": amount,
                **({"refid": x["refid"]} if x.get("refid") else {})}
        if any(same_move(f, flow) for f in state.get("cash_flows") or []):
            print(t("cash_flow_twice", kind=flow_kind(flow), amount=amount, asset=x["asset"], start=state["start_eur"]))
            continue
        eur = amount * value[x["asset"]]
        move_reference(state, info, x["asset"], amount, eur)
        state.setdefault("cash_flows", []).append({**flow, "eur": round(eur, 2)})
        print(t("cash_flow_line", kind=flow_kind(flow), amount=amount, asset=x["asset"], eur=eur,
                start=state["start_eur"]))


def holdings_at(state, info, trades, since):
    """What the account held at `since` (unix time): the current balance with the later trades and the
    recorded deposits / withdrawals / transfers undone. Used once, for a state from before the benchmark existed."""
    coins = {p: state["positions"][p]["coin"] for p in info}
    eur = state["eur"]
    for x in trades:
        pair = next((p for p, i in info.items() if x["pair"] in (i["key"], p)), None)
        if not pair or float(x["time"]) <= since:
            continue
        vol, cost, fee = float(x["vol"]), float(x["cost"]), float(x["fee"])
        if x["type"] == "buy":
            coins[pair] -= vol
            eur += cost + fee
        else:
            coins[pair] += vol
            eur -= cost - fee
    for f in state.get("cash_flows") or []:
        if flow_ts(f) <= since:
            continue
        pair = next((p for p, i in info.items() if i["base"] == f["asset"]), None)
        if pair:
            coins[pair] -= f["amount"]
        else:
            eur -= f["amount"]
    return {"eur": max(eur, 0.0), "coins": {p: max(q, 0.0) for p, q in coins.items()}}


def manual_entry_prices(cfg):
    """Purchase prices entered by hand (config.json "entry_prices" or the add-on option) - for coins
    bought outside the trade history, e.g. via "Buy crypto" in the app or deposited from elsewhere."""
    prices = {**cfg.get("entry_prices", {}), **json.loads(os.environ.get("BOT_ENTRY_PRICES") or "{}")}
    return {k.upper(): float(v) for k, v in prices.items() if v}


def position_from_trades(trades, info, pair, coin, manual_price, min_coin):
    """Average cost of the current position. Coins outside the trade history (bought in the app,
    deposited) are treated as bought first at the manually entered price. Buys change the average,
    sells do not. Returns (entry price, source) or (None, None); source is "history", "manual"
    or "history+manual"."""
    own = [x for x in trades if x["pair"] in (info["key"], pair)]
    net = sum(float(x["vol"]) * (1 if x["type"] == "buy" else -1) for x in own)
    outside = coin - net
    qty = outside if manual_price and outside >= min_coin else 0.0
    cost = qty * (manual_price or 0)
    for x in own:
        vol = float(x["vol"])
        if x["type"] == "buy":
            qty += vol
            cost += float(x["cost"]) + float(x["fee"])
        elif qty > 0:
            sold = min(vol, qty)
            cost *= 1 - sold / qty
            qty -= sold
    if qty < 1e-12:
        return None, None
    if outside >= min_coin and manual_price:
        return cost / qty, "history+manual" if own else "manual"
    return cost / qty, "history"


def sync_live(cfg, state, prices):
    """Overwrites free EUR and positions with the real Kraken balance. Returns pair data for orders."""
    info = kraken_pairs(cfg["pairs"])
    bal = {k: float(v) for k, v in kraken_private("/0/private/Balance", {}).items()}
    trades = kraken_trades()
    filled = {x.get("ordertxid") for x in trades}
    manual = manual_entry_prices(cfg)
    r = cfg["risk"]
    state["eur"] = bal.get(next(iter(info.values()))["quote"], 0.0)
    for pair, i in info.items():
        coin = bal.get(i["base"], 0.0)
        entry = source = None
        min_coin = r["min_trade_eur"] / prices[pair]  # dust left after a sale is ignored
        old = state["positions"].get(pair, {})  # the balance knows nothing about our stop levels
        pending = old.get("pending_buy")
        if pending and (pending["txid"] in filled or time.time() - pending["at"] > PENDING_BUY_MAX_S):
            pending = None
        # the bot's own buy not yet in the history: its coins would count as bought outside it, at the manual
        # price (a stop-loss "hit" at once when that price is far above the market) - history only until it is in
        manual_price = None if pending else manual.get(pair)
        if pending:
            print(t("pending_buy", pair=pair))
        if manual_price and not prices[pair] / 3 <= manual_price <= prices[pair] * 3:
            # the usual mistake: the total amount paid entered instead of the price per coin
            hint = t("implausible_entry_hint", manual=manual_price, per_coin=manual_price / coin) if coin else ""
            print(t("implausible_entry", pair=pair, manual=manual_price, price=prices[pair], hint=hint))
            manual_price = None
        if coin >= min_coin:
            entry, source = position_from_trades(trades, i, pair, coin, manual_price, min_coin)
        if entry:
            pnl = (prices[pair] / entry - 1) * 100
            print(t("entry_line", pair=pair, entry=entry, source=t(f"entry_source_{source}"), pnl=pnl))
            if pnl <= -r["stop_loss_pct"] or (r.get("take_profit_pct") and pnl >= r["take_profit_pct"]):
                print(t("beyond_threshold", pair=pair))
        elif coin * prices[pair] >= r["min_trade_eur"] and not pending:
            print(t("no_entry_price", pair=pair))
        state["positions"][pair] = {"coin": coin, "entry_price": entry, "entry_source": source,
                                    "stop_price": old.get("stop_price") if coin >= min_coin else None,
                                    "exchange_stop": old.get("exchange_stop"),  # reconciled by exchange_stops
                                    "peak_price": old.get("peak_price") if coin >= min_coin else None}
        for key in ("initial_stop", "breakeven"):  # the break-even rule's memory (risk.breakeven_stop)
            if coin >= min_coin and old.get(key):
                state["positions"][pair][key] = old[key]
        if pending:
            state["positions"][pair]["pending_buy"] = pending
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    if not state.get("synced_at"):  # first live start: the reference point for return and drawdown
        state["start_eur"] = round(portfolio.equity_of(state, prices), 2)
        state["hold_start"] = {"since": now, "eur": state["eur"],
                               "coins": {p: state["positions"][p]["coin"] for p in info}}
    elif "hold_start" not in state and state.get("ledger_checked"):
        # a state from before the benchmark: rebuild the holdings at the moment the reference was set
        flows = [f.get("ts") or datetime.strptime(f["time"], "%Y-%m-%d %H:%M").timestamp()
                 for f in state.get("cash_flows") or []]
        since = min([state["ledger_checked"]] + [ts - 1 for ts in flows])
        state["hold_start"] = {"since": datetime.fromtimestamp(since).strftime("%Y-%m-%d %H:%M"),
                               **holdings_at(state, info, trades, since)}
    if not state.get("ledger_checked"):  # only flows after this moment move the reference point
        state["ledger_checked"] = time.time()
    else:
        try:
            undo_double_counted_flows(state, info)
            apply_cash_flows(state, info, prices, kraken_ledger(state["ledger_checked"]))
        except Exception as e:
            print(t("ledger_failed", err=e))
    state["synced_at"] = now
    print(t("balance_line", eur=state["eur"],
            coins=", ".join(f"{p} {state['positions'][p]['coin']:.8f}" for p in info)))
    return info


def live_execute(cfg, info, order, price):
    """Market order on Kraken. Returns False when the order did not go through, else the order's txid (True in
    validation mode, where Kraken places nothing)."""
    if order["side"] == "buy":  # reserve for fee and slippage so EUR does not run short
        reserve = (cfg["fee_pct"] + cfg.get("slippage_pct", 0.1)) / 100
        volume = order["eur"] * (1 - reserve) / price
    else:
        volume = order["coin"]
    dec = info["lot_decimals"]
    volume = math.floor(volume * 10 ** dec) / 10 ** dec
    if volume < info["ordermin"]:
        print(t("volume_below_min", volume=volume, min=info["ordermin"]))
        return False
    params = {"pair": info["key"], "type": order["side"], "ordertype": "market",
              "volume": f"{volume:.{dec}f}"}
    if cfg.get("live_validate_only", True):
        params["validate"] = "true"  # Kraken checks the order but does NOT place it
    try:
        res = kraken_private("/0/private/AddOrder", params)
    except Exception as e:
        print(t("order_rejected", err=e))
        return False
    print(f"  Kraken: {res}")
    txids = res.get("txid") or []
    return txids[0] if txids else True
