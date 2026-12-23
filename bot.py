"""AI dip bot: buys a fixed watchlist on dips in an Alpaca PAPER account. Never sells."""
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import requests
import yaml

# Paper trading only: this address cannot reach a real-money account.
TRADE = "https://paper-api.alpaca.markets/v2"
DATA = "https://data.alpaca.markets/v2"
DEAD = {"canceled", "expired", "rejected"}


def load_config(path="config.yaml"):
    with open(path) as f:
        cfg = yaml.safe_load(f)
    if not isinstance(cfg, dict):
        raise ValueError("config.yaml is empty or malformed")

    def number(value, name, low):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not value >= low:
            raise ValueError(f"config.yaml: {name} must be a number of at least {low}")

    if not isinstance(cfg.get("enabled"), bool):
        raise ValueError("config.yaml: enabled must be true or false")
    number(cfg.get("max_total"), "max_total", 1)
    number(cfg.get("cash_floor"), "cash_floor", 0)
    number(cfg.get("days_between_buys"), "days_between_buys", 1)
    if not isinstance(cfg.get("watchlist"), dict) or not cfg["watchlist"]:
        raise ValueError("config.yaml: watchlist is empty")
    for symbol, rule in cfg["watchlist"].items():
        if not isinstance(symbol, str) or not isinstance(rule, dict):
            raise ValueError(f"config.yaml: the {symbol} line is malformed")
        for key in ("dip_percent", "buy", "max"):
            number(rule.get(key), f"{symbol} {key}", 1)
        if rule["dip_percent"] >= 100:
            raise ValueError(f"config.yaml: {symbol} dip_percent must be under 100")
    return cfg


class Alpaca:
    def __init__(self, key, secret):
        self.session = requests.Session()
        self.session.headers.update(
            {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})

    def get(self, url, **params):
        for attempt in range(4):
            try:
                r = self.session.get(url, params=params, timeout=30)
            except requests.RequestException:
                if attempt == 3:
                    raise
            else:
                if r.status_code in (401, 403):
                    raise RuntimeError(
                        "Alpaca refused the request. Check that both keys are saved "
                        f"correctly and come from the PAPER account. ({r.text[:200]})")
                if r.status_code < 500 and r.status_code != 429:
                    r.raise_for_status()
                    return r.json()
                if attempt == 3:
                    r.raise_for_status()
            time.sleep(2 ** attempt)

    def clock(self):
        return self.get(f"{TRADE}/clock")

    def account(self):
        return self.get(f"{TRADE}/account")

    def positions(self):
        return self.get(f"{TRADE}/positions")

    def asset(self, symbol):
        return self.get(f"{TRADE}/assets/{symbol}")

    def open_orders(self):
        return self.get(f"{TRADE}/orders", status="open", limit=500)

    def orders_since(self, symbol, start):
        return self.get(f"{TRADE}/orders", status="all", limit=500, symbols=symbol,
                        after=start.strftime("%Y-%m-%dT%H:%M:%SZ"))

    def closes(self, symbol, now):
        """[(date, close)] for the past year, oldest first."""
        try:
            return self.closes_from("sip", symbol, now)
        except RuntimeError:
            # Some paper-only accounts may only read prices from the IEX exchange.
            return self.closes_from("iex", symbol, now)

    def closes_from(self, feed, symbol, now):
        params = dict(timeframe="1Day", adjustment="split", feed=feed, limit=1000,
                      start=(now - timedelta(days=365)).strftime("%Y-%m-%d"),
                      # The free data plan excludes the latest 15 minutes.
                      end=(now - timedelta(minutes=17)).strftime("%Y-%m-%dT%H:%M:%SZ"))
        bars = []
        while True:
            page = self.get(f"{DATA}/stocks/{symbol}/bars", **params)
            bars += page.get("bars") or []
            if not page.get("next_page_token"):
                return [(b["t"][:10], float(b["c"])) for b in bars]
            params["page_token"] = page["next_page_token"]

    def buy(self, symbol, dollars, price, day):
        order = {"symbol": symbol, "side": "buy", "type": "market", "time_in_force": "day",
                 # One ID per ticker per day: Alpaca rejects an accidental repeat.
                 "client_order_id": f"dipbot-{symbol}-{day}"}
        if self.asset(symbol).get("fractionable"):
            order["notional"] = f"{dollars:.2f}"
        else:
            shares = int(dollars / (price * 1.02))
            if shares < 1:
                raise RuntimeError(f"one share costs more than ${dollars:,.0f}")
            order["qty"] = str(shares)
        # Not retried, so a dropped connection can't place the order twice.
        r = self.session.post(f"{TRADE}/orders", json=order, timeout=30)
        if not r.ok:
            raise RuntimeError(f"order refused: {r.text[:200]}")


def order_dollars(order, price):
    """Dollars an unfilled buy order could still spend."""
    filled = float(order.get("filled_qty") or 0) * float(order.get("filled_avg_price") or 0)
    if order.get("notional"):
        return max(0.0, float(order["notional"]) - filled)
    left = float(order.get("qty") or 0) - float(order.get("filled_qty") or 0)
    return max(0.0, left * float(order.get("limit_price") or price or 0))


def run(cfg, broker, now=None, dry_run=False):
    """One check. Returns (report lines, buys, problems)."""
    now = now or datetime.now(timezone.utc)
    lines, buys, problems = [], [], []

    if not broker.clock()["is_open"]:
        return ["Market is closed. Nothing to do."], buys, problems
    account = broker.account()
    if account.get("trading_blocked") or account.get("account_blocked"):
        return lines, buys, ["Alpaca has blocked trading on this account."]

    watch = cfg["watchlist"]
    # Limits count dollars spent, not current value. Otherwise falling prices
    # would free up room and the bot would keep buying all the way down.
    spent = {p["symbol"]: float(p["cost_basis"]) for p in broker.positions()}
    cash = float(account["cash"])

    history = {}
    for symbol in watch:
        try:
            history[symbol] = broker.closes(symbol, now)
        except Exception as e:
            problems.append(f"{symbol}: could not read prices ({e})")

    for order in broker.open_orders():
        if order["side"] == "buy":
            symbol = order["symbol"]
            known = history.get(symbol)
            pending = order_dollars(order, known[-1][1] if known else 0)
            spent[symbol] = spent.get(symbol, 0) + pending
            cash -= pending

    wait = cfg["days_between_buys"]
    for symbol, rule in watch.items():
        bars = history.get(symbol)
        if bars is None:
            continue
        if len(bars) < 200:
            problems.append(f"{symbol}: only {len(bars)} days of prices, skipped")
            continue
        last_day, price = bars[-1]
        if (now.date() - datetime.fromisoformat(last_day).date()).days > 5:
            problems.append(f"{symbol}: prices are out of date ({last_day}), skipped")
            continue

        dip = 100 * (1 - price / max(c for _, c in bars))
        label = f"{symbol} ${price:,.2f}, {dip:.1f}% below its 1-year high"
        if dip < rule["dip_percent"]:
            lines.append(f"{label}: waiting for {rule['dip_percent']}%")
            continue

        try:
            orders = broker.orders_since(symbol, now - timedelta(days=wait * 2 + 10))
            bought = [o["submitted_at"][:10] for o in orders if o["side"] == "buy"
                      and (o["status"] not in DEAD or float(o.get("filled_qty") or 0) > 0)]
            if bought:
                since = sum(day > max(bought) for day, _ in bars)
                if since < wait:
                    lines.append(f"{label}: bought {since} trading days ago, waiting for {wait}")
                    continue

            room = min(rule["buy"], rule["max"] - spent.get(symbol, 0),
                       cfg["max_total"] - sum(spent.get(s, 0) for s in watch),
                       cash - cfg["cash_floor"])
            if room < 1:
                lines.append(f"{label}: a spending limit or the cash floor is reached")
                continue
            dollars = int(room * 100) / 100
            if not cfg["enabled"] or dry_run:
                lines.append(f"{label}: WOULD buy ${dollars:,.2f} (no order sent)")
            else:
                broker.buy(symbol, dollars, price, now.date().isoformat())
                lines.append(f"{label}: BUY ${dollars:,.2f} sent")
                buys.append(f"{symbol}: ${dollars:,.2f}")
            spent[symbol] = spent.get(symbol, 0) + dollars
            cash -= dollars
        except Exception as e:
            problems.append(f"{symbol}: {e}")

    total = sum(spent.get(s, 0) for s in watch)
    lines.append(f"Total spent ${total:,.2f} of ${cfg['max_total']:,.0f}. Cash ${cash:,.2f}.")
    return lines, buys, problems


def open_issue(buys, lines):
    """Open a GitHub issue for the day's buys, which GitHub emails to the owner."""
    token, repo = os.getenv("GITHUB_TOKEN"), os.getenv("GITHUB_REPOSITORY")
    if not token or not repo:
        return
    r = requests.post(f"https://api.github.com/repos/{repo}/issues", timeout=30,
                      headers={"Authorization": f"Bearer {token}"},
                      json={"title": "Paper buy: " + ", ".join(buys),
                            "body": "\n".join(f"- {x}" for x in lines)})
    r.raise_for_status()


def main():
    dry_run = os.getenv("DRY_RUN", "").lower() == "true"
    try:
        cfg = load_config()
        key, secret = os.getenv("ALPACA_KEY_ID"), os.getenv("ALPACA_SECRET_KEY")
        if not key or not secret:
            raise RuntimeError("ALPACA_KEY_ID or ALPACA_SECRET_KEY is missing")
        lines, buys, problems = run(cfg, Alpaca(key.strip(), secret.strip()), dry_run=dry_run)
    except Exception as e:
        lines, buys, problems = [], [], [str(e)]
    if buys:
        try:
            open_issue(buys, lines)
        except Exception as e:
            problems.append(f"The buys went through, but the alert failed: {e}")

    report = "\n".join([f"- {x}" for x in lines] + [f"- PROBLEM: {x}" for x in problems])
    print(report)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write("## AI dip bot (paper money)\n" + report + "\n")
    sys.exit(1 if problems else 0)  # a failed run makes GitHub email the owner


if __name__ == "__main__":
    main()
