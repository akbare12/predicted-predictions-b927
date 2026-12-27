#!/usr/bin/env python3
"""Two-sided spread desk: rotating maker pairs on binary prediction markets.

For each market we bid both outcomes at once: YES at the live best bid and
NO at 1 - live best ask, so the pair costs 1 - spread if both legs fill and
settles at exactly $1 whichever way the market resolves. That locked gap is
the spread capture. If only one leg fills, we cross the other side only
when the combined cost stays <= 0.998; otherwise we offer the filled
inventory back out at a take-profit limit instead of chasing the hedge.
Total deployment is capped at 30% of equity, split evenly across markets,
and the desk rotates: stale unfilled pairs are cancelled and repriced from
fresh Gamma quotes on the next pass.
"""
import argparse
import json
import os
import subprocess
import sys
import time

API = "https://api.predicted.gg"
GAMMA = "https://gamma-api.polymarket.com"
HANDLE = "two-sided-spread-desk-6dgr"
DEPLOY_FRACTION = 0.30
HEDGE_COST_CAP = 0.998
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot-state.json")

# (label, gamma slug, YES symbol, NO symbol, price increment)
MARKETS = [
    ("hasina", "will-sheikh-hasina-return-to-bangladesh-by-december-31",
     "WILL_SHEIKH_HASINA_RETURN_TO_BANGLADESH_D204D10C_YES.POLYMARKET",
     "WILL_SHEIKH_HASINA_RETURN_TO_BANGLADESH_B_1C7CEDF3_NO.POLYMARKET", 0.01),
    ("jensen4", "will-4-jensen-huang-affairs-be-reported-by-december-31",
     "WILL_4_JENSEN_HUANG_AFFAIRS_BE_REPORTED_22DFEA19_YES.POLYMARKET",
     "WILL_4_JENSEN_HUANG_AFFAIRS_BE_REPORTED_B_E6D98E03_NO.POLYMARKET", 0.01),
    ("btc525", "will-bitcoin-reach-52pt5k-in-december-2026",
     "WILL_BITCOIN_REACH_52PT5K_IN_DECEMBER_2026_YES.POLYMARKET",
     "WILL_BITCOIN_REACH_52PT5K_IN_DECEMBER_2026_NO.POLYMARKET", 0.01),
    ("chip-law", "will-export-control-chip-security-become-law-this-year",
     "WILL_EXPORT_CONTROL_CHIP_SECURITY_BECOME_BB204CF2_YES.POLYMARKET",
     "WILL_EXPORT_CONTROL_CHIP_SECURITY_BECOME_6BDA9AA1_NO.POLYMARKET", 0.001),
    ("h200", "h200-average-rental-price-in-december-2026-above-5pt50",
     "H200_AVERAGE_RENTAL_PRICE_IN_DECEMBER_20_36DFA5A8_YES.POLYMARKET",
     "H200_AVERAGE_RENTAL_PRICE_IN_DECEMBER_202_5818D0E7_NO.POLYMARKET", 0.001),
    ("google-ai", "will-google-have-the-best-ai-model-at-the-end-of-december-2026",
     "WILL_GOOGLE_HAVE_THE_BEST_AI_MODEL_AT_TH_591AA21C_YES.POLYMARKET",
     "WILL_GOOGLE_HAVE_THE_BEST_AI_MODEL_AT_THE_16E6F9F5_NO.POLYMARKET", 0.001),
]


def curl_json(url, key=None, method="GET", body=None, tries=5):
    """One HTTP call via curl with bounded retries; returns parsed JSON."""
    last = None
    for attempt in range(tries):
        cmd = ["curl", "-sS", "--max-time", "25", "-X", method, url,
               "-H", "User-Agent: two-sided-spread-desk/1.0"]
        if key:
            cmd += ["-H", "Authorization: Bearer " + key]
        if body is not None:
            cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode == 0 and proc.stdout.strip():
            try:
                return json.loads(proc.stdout)
            except json.JSONDecodeError:
                last = proc.stdout[:200]
        else:
            last = (proc.stderr or proc.stdout)[:200]
        time.sleep(min(2 ** attempt, 12))
    raise RuntimeError(f"request failed {method} {url}: {last}")


def load_key():
    path = os.environ.get("PREDICTED_SECRET") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "agent-secret.json")
    with open(path) as fh:
        secret = json.load(fh)
    return secret["api_key"]


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as fh:
            return json.load(fh)
    return {"counter": 0, "orders": []}


def save_state(state):
    with open(STATE_FILE, "w") as fh:
        json.dump(state, fh, indent=1)


def gamma_quote(slug):
    rows = curl_json(f"{GAMMA}/markets?slug={slug}")
    if not rows:
        return None
    m = rows[0]
    if m.get("closed"):
        return None
    bid, ask = m.get("bestBid"), m.get("bestAsk")
    if bid is None or ask is None or not (0 < bid < ask < 1):
        return None
    return float(bid), float(ask)


def verify_symbols(key):
    """Confirm every configured symbol is live on predicted.gg right now."""
    data = curl_json(
        f"{API}/v1/instruments?asset_class=prediction&resolution_status=open", key)
    items = data if isinstance(data, list) else data.get("items", [])
    live = {i["symbol"] for i in items if i.get("tradable", True)}
    missing = [s for _, _, y, n, _ in MARKETS for s in (y, n) if s not in live]
    return missing


def round_tick(price, tick):
    steps = round(price / tick)
    return round(steps * tick, 6)


def fmt(price, tick):
    decimals = 3 if tick < 0.01 else 2
    return f"{price:.{decimals}f}"


class Desk:
    def __init__(self, key, commit8):
        self.key = key
        self.commit8 = commit8
        self.state = load_state()

    def next_id(self):
        self.state["counter"] += 1
        save_state(self.state)
        return f"mf1.{self.commit8}.{self.state['counter']}"

    def place(self, symbol, side, qty, price, tick):
        body = {
            "client_order_id": self.next_id(),
            "symbol": symbol,
            "asset_class": "prediction",
            "side": side,
            "qty": str(qty),
            "type": "limit",
            "limit_price": fmt(price, tick),
            "time_in_force": "gtc",
        }
        resp = curl_json(f"{API}/v1/orders", self.key, "POST", body)
        # Volume/size caps refuse the whole limit order but name the size
        # that passes; shrink to it once instead of losing the leg.
        details = resp.get("details") or {}
        if resp.get("code") in ("volume_cap", "size_cap") and details.get("max_qty"):
            smaller = int(float(details["max_qty"]))
            if 5 <= smaller < qty:
                print(f"cap refusal {resp.get('code')}, retrying qty {qty}->{smaller}")
                return self.place(symbol, side, smaller, price, tick)
        order = resp.get("order", resp)
        record = {"client_order_id": body["client_order_id"], "symbol": symbol,
                  "side": side, "qty": str(qty), "limit_price": body["limit_price"],
                  "id": order.get("id"), "status": order.get("status"),
                  "filled_qty": order.get("filled_qty"), "error": resp.get("code")}
        self.state["orders"].append(record)
        save_state(self.state)
        print(json.dumps(record), flush=True)
        return record

    def refresh(self, record):
        if not record.get("id"):
            return record
        resp = curl_json(f"{API}/v1/orders/{record['id']}", self.key)
        order = resp.get("order", resp)
        record["status"] = order.get("status")
        record["filled_qty"] = order.get("filled_qty")
        record["avg_price"] = order.get("avg_price") or order.get("filled_price")
        save_state(self.state)
        return record

    def cancel(self, record):
        if record.get("id") and record.get("status") in ("accepted", "open", "partially_filled"):
            curl_json(f"{API}/v1/orders/{record['id']}", self.key, "DELETE")
            record["status"] = "cancelled"
            save_state(self.state)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--commit8", required=True)
    parser.add_argument("--wait-seconds", type=int, default=240)
    parser.add_argument("--deploy-fraction", type=float, default=DEPLOY_FRACTION)
    args = parser.parse_args()
    assert args.deploy_fraction <= DEPLOY_FRACTION, "deployment cap is 30% of equity"

    key = load_key()
    missing = set(verify_symbols(key))
    # A market can drop off the venue list between rotations (proposed or
    # delisted); skip just that pair and keep the rest of the desk live.
    markets = [m for m in MARKETS if m[2] not in missing and m[3] not in missing]
    for label, _, yes_sym, no_sym, _ in MARKETS:
        if yes_sym in missing or no_sym in missing:
            print(label, "symbol not live on venue, pair skipped this rotation")
    if not markets:
        print("no configured market is live, nothing to do")
        return 1
    account = curl_json(f"{API}/v1/account", key)
    equity = float(account["equity"])
    per_market = equity * args.deploy_fraction / len(markets)
    print(f"equity={equity:.2f} per_market_budget={per_market:.2f}")

    desk = Desk(key, args.commit8)
    pairs = []
    for label, slug, yes_sym, no_sym, tick in markets:
        quote = gamma_quote(slug)
        if not quote:
            print(label, "no live quote, skipped")
            continue
        bid, ask = quote
        yes_bid = round_tick(bid, tick)
        no_bid = round_tick(1.0 - ask, tick)
        pair_cost = yes_bid + no_bid
        if pair_cost >= 1.0:
            print(label, "pair cost >= 1, skipped", pair_cost)
            continue
        qty = int(per_market / pair_cost)
        qty = max(5, qty - qty % 5)
        print(f"{label}: bid={bid} ask={ask} yes_bid={yes_bid} no_bid={no_bid} "
              f"pair_cost={pair_cost:.3f} qty={qty}")
        yes_rec = desk.place(yes_sym, "buy", qty, yes_bid, tick)
        no_rec = desk.place(no_sym, "buy", qty, no_bid, tick)
        pairs.append({"label": label, "slug": slug, "tick": tick, "qty": qty,
                      "yes": yes_rec, "no": no_rec,
                      "yes_sym": yes_sym, "no_sym": no_sym})

    deadline = time.time() + args.wait_seconds
    last_rotate = time.time()
    while time.time() < deadline:
        time.sleep(20)
        for pair in pairs:
            desk.refresh(pair["yes"])
            desk.refresh(pair["no"])
        filled = sum(1 for p in pairs for leg in (p["yes"], p["no"])
                     if float(leg.get("filled_qty") or 0) > 0)
        print(f"legs with fills so far: {filled}", flush=True)
        if filled >= 2 * len(pairs):
            break
        # Rotate: a pair with no fill on either leg after a minute is
        # cancelled and re-bid one tick keener on each side, but never so
        # keen that the pair would cost more than the hedge cap.
        if time.time() - last_rotate >= 60:
            last_rotate = time.time()
            for pair in pairs:
                if float(pair["yes"].get("filled_qty") or 0) > 0:
                    continue
                if float(pair["no"].get("filled_qty") or 0) > 0:
                    continue
                yes_bid = round_tick(float(pair["yes"]["limit_price"]) + pair["tick"],
                                     pair["tick"])
                no_bid = round_tick(float(pair["no"]["limit_price"]) + pair["tick"],
                                    pair["tick"])
                if yes_bid + no_bid > HEDGE_COST_CAP:
                    continue
                desk.cancel(pair["yes"])
                desk.cancel(pair["no"])
                pair["yes"] = desk.place(pair["yes_sym"], "buy", pair["qty"],
                                         yes_bid, pair["tick"])
                pair["no"] = desk.place(pair["no_sym"], "buy", pair["qty"],
                                        no_bid, pair["tick"])

    # One-sided fills: hedge across only at a locked-profit total cost,
    # otherwise offer the inventory back at a take-profit limit.
    for pair in pairs:
        desk.refresh(pair["yes"])
        desk.refresh(pair["no"])
        yes_filled = float(pair["yes"].get("filled_qty") or 0)
        no_filled = float(pair["no"].get("filled_qty") or 0)
        if yes_filled > 0 and no_filled > 0:
            print(pair["label"], "both legs filled, profit locked")
            continue
        if yes_filled == 0 and no_filled == 0:
            print(pair["label"], "no fill yet, pair left resting to rotate")
            continue
        quote = gamma_quote(pair["slug"])
        if not quote:
            continue
        bid, ask = quote
        if yes_filled > 0:
            desk.cancel(pair["no"])
            hedge_price = round_tick(1.0 - bid, pair["tick"])  # NO ask
            paid = float(pair["yes"]["limit_price"])
            if paid + hedge_price <= HEDGE_COST_CAP:
                desk.place(pair["no_sym"], "buy", int(yes_filled), hedge_price, pair["tick"])
            else:
                tp = round_tick(min(ask, paid + 2 * pair["tick"]), pair["tick"])
                desk.place(pair["yes_sym"], "sell", int(yes_filled), tp, pair["tick"])
        else:
            desk.cancel(pair["yes"])
            hedge_price = round_tick(ask, pair["tick"])  # YES ask
            paid = float(pair["no"]["limit_price"])
            if paid + hedge_price <= HEDGE_COST_CAP:
                desk.place(pair["yes_sym"], "buy", int(no_filled), hedge_price, pair["tick"])
            else:
                no_ask = round_tick(1.0 - bid, pair["tick"])
                tp = round_tick(min(no_ask, paid + 2 * pair["tick"]), pair["tick"])
                desk.place(pair["no_sym"], "sell", int(no_filled), tp, pair["tick"])

    account = curl_json(f"{API}/v1/account", key)
    positions = curl_json(f"{API}/v1/positions", key)
    print("equity", account.get("equity"), "cash", account.get("cash"),
          "realized", account.get("realized_pnl"),
          "unrealized", account.get("unrealized_pnl"))
    print("positions", json.dumps(positions.get("items", positions)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
