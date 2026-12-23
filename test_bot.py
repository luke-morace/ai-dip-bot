"""Offline tests with a pretend broker. Run: python test_bot.py"""
import copy
import unittest
from datetime import datetime, timedelta, timezone

import bot

CFG = bot.load_config()


class FakeBroker:
    def __init__(self, price_at, cash=100000.0):
        self.price_at, self.cash = price_at, cash
        self.cost, self.orders, self.pending = {}, [], []
        self.is_open = True
        self.today = None

    def clock(self): return {"is_open": self.is_open}
    def account(self): return {"cash": str(self.cash)}
    def positions(self): return [{"symbol": s, "cost_basis": str(c)} for s, c in self.cost.items()]
    def open_orders(self): return self.pending

    def orders_since(self, symbol, start):
        return [o for o in self.orders
                if o["symbol"] == symbol and o["submitted_at"] >= start.isoformat()]

    def closes(self, symbol, now):
        days = [now - timedelta(days=i) for i in range(365, -1, -1)]
        return [(d.date().isoformat(), self.price_at(symbol, d)) for d in days if d.weekday() < 5]

    def buy(self, symbol, dollars, price, day):
        self.cash -= dollars
        self.cost[symbol] = self.cost.get(symbol, 0) + dollars
        self.orders.append({"symbol": symbol, "side": "buy", "status": "filled",
                            "filled_qty": "1", "submitted_at": self.today.isoformat()})


START = datetime(2026, 1, 5, 16, 23, tzinfo=timezone.utc)


def flat_then(drop):
    return lambda s, d: 100.0 if d < START else 100.0 * (1 - drop)


def simulate(broker, days, cfg=CFG):
    log = []
    for i in range(days):
        now = START + timedelta(days=i)
        if now.weekday() > 4:
            continue
        broker.today = now
        _, buys, problems = bot.run(cfg, broker, now)
        assert not problems, problems
        log.append(len(buys))
    return log


class Tests(unittest.TestCase):
    def test_no_dip_no_buy(self):
        b = FakeBroker(flat_then(0.10))
        simulate(b, 30)
        self.assertEqual(b.orders, [])

    def test_only_dipped_tickers(self):
        b = FakeBroker(flat_then(0.20))
        simulate(b, 1)
        self.assertEqual(b.cost, {"DTCR": 3000, "GRID": 2000})

    def test_pacing(self):
        log = simulate(FakeBroker(flat_then(0.5)), 60)
        self.assertEqual([i for i, n in enumerate(log) if n], [0, 20, 40])

    def test_long_crash_respects_every_limit(self):
        # Falls steadily to 80% down over 300 days.
        b = FakeBroker(lambda s, d: 100 * (1 - 0.8 * min(max((d - START).days, 0), 300) / 300))
        simulate(b, 330)
        self.assertEqual(sum(b.cost.values()), 60000)
        self.assertEqual(b.cash, 40000)
        for s, c in b.cost.items():
            self.assertLessEqual(c, CFG["watchlist"][s]["max"])

    def test_cash_floor(self):
        b = FakeBroker(flat_then(0.5), cash=42000)
        simulate(b, 90)
        self.assertEqual(b.cash, 40000)

    def test_pending_orders_count(self):
        b = FakeBroker(flat_then(0.5))
        b.pending = [{"symbol": "SOXQ", "side": "buy", "notional": "59000", "filled_qty": "0"}]
        simulate(b, 1)
        self.assertEqual(sum(b.cost.values()), 1000)

    def test_total_limit(self):
        cfg = copy.deepcopy(CFG)
        cfg["max_total"] = 6000
        b = FakeBroker(flat_then(0.5))
        simulate(b, 90, cfg)
        self.assertEqual(sum(b.cost.values()), 6000)

    def test_closed_disabled_and_dry_run_send_nothing(self):
        off = dict(CFG, enabled=False)
        for cfg, is_open, dry in ((CFG, False, False), (off, True, False), (CFG, True, True)):
            b = FakeBroker(flat_then(0.5))
            b.is_open, b.today = is_open, START
            bot.run(cfg, b, START, dry_run=dry)
            self.assertEqual(b.orders, [])

    def test_one_bad_ticker_does_not_stop_the_rest(self):
        b = FakeBroker(flat_then(0.5))
        b.today, good = START, b.closes
        b.closes = lambda s, n: good(s, n) if s != "SOXQ" else 1 / 0
        _, buys, problems = bot.run(CFG, b, START)
        self.assertEqual((len(buys), len(problems)), (6, 1))


if __name__ == "__main__":
    unittest.main()
