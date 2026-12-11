"""Reserve-gated pullback accumulator with pre-graduation harvest.

Paper-trades pump.fun bonding curves on a replay of Solana chain data.

Idea (the pattern that won the 8 Dec sprint on this same dev-dataset family):
accumulate only as a curve proves itself (real SOL reserve rising), enter only on
a pullback from a recent high at HIGH reserve (runway gate), scale stakes convexly
with reserve, and harvest most of each position BEFORE the curve graduates (the
completion cliff), with a creator-dump guard, a hard stop and a fast take-profit.

Rules, in brief:
- A coin becomes a candidate on its CreateEvent batch and is only ever entered
  after its real SOL reserve passes the gate (>= 30 SOL; >= 40 SOL is "strong"),
  and the recent high itself was reached on a proven curve (>= 40 SOL reserve).
- Entry needs a deep pullback: price 30-45% below its recent high (2000-slot
  window) for strong coins, 25-50% for the 30-40 SOL probe tier, with buyers
  still stepping in (at least 4 buys of the last 6 trades, positive net flow,
  last trade a buy, price ticking up off the dip). Shallow dips and
  momentum-chasing both lost on this dataset; only deep, proven pullbacks
  earned their fees. The 20-30 SOL probes were cut: they lost money.
- Stakes scale with reserve (convex): the per-reply buy cap is 1% of real reserve,
  so a bigger proven curve takes a bigger stake, up to 0.60 SOL (strong) or a
  0.06 SOL probe (weak, 30-40 SOL reserve). One add tranche only while the
  position proves itself (price above entry and reserve up 10%): averaging up,
  never down. A coin stopped out once is never re-entered.
- Exits: take-profit harvests 60% at +25% (rest at +60%), pre-graduation harvest
  sells 70% once real reserve passes 65 SOL and the rest past 80 SOL, a hard stop
  at -12%, a creator-dump guard (a single sell of >= 2 SOL or >= 8% of real
  reserve exits immediately), and a staleness exit after 1800 slots.
- Breadth: at most 5 open positions, small equal-ish stakes, so no single coin
  decides the result and many coins clear the 0.01 SOL round-trip bar.

Everything here is a pure function of the batches the harness sends: no clock,
no environment reads, no unseeded randomness, so the two graded executions
produce byte-identical action logs.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script directory off sys.path)

LAMPORTS_PER_SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry gates -----------------------------------------------------------
HIGH_WINDOW_SLOTS = 2000       # lookback for the recent high (~13 min)
MIN_REAL_SOL = 30 * LAMPORTS_PER_SOL       # reserve gate: the 20-30 SOL probes
# lost money, but 30-40 SOL coins are kept for breadth toward the 20-coin bar
STRONG_REAL_SOL = 40 * LAMPORTS_PER_SOL   # "strong" tier
DD_MIN = 0.30                  # pullback must be at least 30% off the high
DD_MAX = 0.45                  # ...and at most 45% (a collapse, not a dip)
WEAK_DD_MIN = 0.25  # weak tier (30-40 SOL) admits slightly shallower pullbacks
# for breadth toward the 20-coin bar; strong tier keeps the 30% floor
WEAK_DD_MAX = 0.50
FLOW_TRADES = 6                # last-N trades checked for buyer flow
MIN_BUYS = 4                   # ...at least this many buys
MIN_NET_FLOW = 1               # net SOL bought over the window must be positive

# --- sizing (convex with reserve: the 1%-of-real-reserve buy cap does the work) --
STRONG_STAKE = 600_000_000    # 0.60 SOL desired strong stake
WEAK_STAKE = 60_000_000       # 0.06 SOL weak probe
MAX_POSITION = 750_000_000    # 0.75 SOL most committed to one position
WEAK_MAX_POSITION = 90_000_000
MIN_BUY = 20_000_000          # 0.02 SOL smallest buy worth sending
ADD_TRANCHE = 100_000_000     # 0.10 SOL add (averaging up only, see below)

# --- exits -----------------------------------------------------------------
TAKE_PROFIT = 0.25             # harvest 60% at +25%
TAKE_PROFIT_REST = 0.60        # sell the rest at +60%: let runners run
HARVEST_SHARE = 0.60
STOP_LOSS = 0.12               # hard stop at -12% of cost
MAX_HOLD_SLOTS = 1800          # staleness exit (~12 min)
COOLDOWN_SLOTS = 400
PREGRAD_SOL = 65 * LAMPORTS_PER_SOL   # harvest 70% before graduation
PREGRAD_FULL_SOL = 80 * LAMPORTS_PER_SOL  # exit fully as graduation nears
DUMP_MIN_SOL = 2 * LAMPORTS_PER_SOL   # creator-dump guard: one sell this big...
DUMP_FRAC_OF_RESERVE = 0.08           # ...or this share of real reserve -> exit now

BUY_SLIPPAGE_BPS = 500
SELL_SLIPPAGE_BPS = 10000  # sells must land: a stop on a crashing coin is
# worthless if slippage rejects it every retry; accept any proceeds above zero
MAX_ENTRIES_PER_BATCH = 2

FEE_BPS = 125  # protocol 95 + creator 30, charged on the trade value


class Tick:
    __slots__ = ("slot", "price", "real_sol", "is_buy", "sol")

    def __init__(self, slot, price, real_sol, is_buy, sol):
        self.slot = slot
        self.price = price
        self.real_sol = real_sol
        self.is_buy = is_buy
        self.sol = sol


class Book:
    """Per-mint memory: recent ticks plus the live position's entry facts."""

    __slots__ = (
        "ticks", "entry_price", "entry_slot", "entry_high", "committed",
        "cool_until", "exiting", "strong", "harvested", "adds",
        "sell_rejects", "dead", "banned", "entry_real",
    )

    def __init__(self):
        self.ticks = []
        self.entry_price = 0.0
        self.entry_slot = -1
        self.entry_high = 0.0
        self.committed = 0
        self.cool_until = -1
        self.exiting = False
        self.strong = False
        self.harvested = False   # take-profit harvest already taken
        self.adds = 0
        self.sell_rejects = 0    # consecutive rejected sells on this position
        self.dead = False        # sells keep being rejected (e.g. proceeds are
        # zero on a rugged coin): stop retrying; the replay flattens at the end
        self.banned = False      # stopped out once: the thesis failed, never re-enter
        self.entry_real = 0      # real SOL reserve when the position opened


books = {}


def book(mint):
    b = books.get(mint)
    if b is None:
        b = Book()
        books[mint] = b
    return b


def buy_cap(state, mint):
    """Per-reply buy cap with a small margin: the harness checks it against
    reserves shifted by our own earlier flow, which can sit slightly below the
    recorded ones the SDK keeps."""
    return state.max_buy_lamports(mint) * 97 // 100


def liquidation_value(state, mint, tokens):
    """What selling `tokens` would pay, curve fees deducted, against the
    reserves the harness marks for the mint."""
    curve = state.curves.get(mint)
    if curve is None:
        return 0
    vq = curve.virtual_quote_reserves
    vt = curve.virtual_token_reserves
    rq = curve.real_quote_reserves
    if vt + tokens <= 0:
        return 0
    q = tokens * vq // (vt + tokens)
    if q > rq:
        q = rq
    return q - (q * FEE_BPS + 9999) // 10000


def on_batch(state, batch):
    slot = batch["slot"]
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    orders = []

    # --- fold this batch's trades into per-mint tick history -----------------
    touched = []
    dump_mints = set()
    for e in batch["events"]:
        if e["event"] != "TradeEvent":
            continue
        mint = e["mint"]
        b = book(mint)
        vt = int(e["virtual_token_reserves"])
        price = int(e["virtual_quote_reserves"]) / vt if vt else 0.0
        real_sol = int(e["real_quote_reserves"])
        sol = int(e["sol_amount"])
        b.ticks.append(Tick(slot, price, real_sol, bool(e["is_buy"]), sol))
        if len(b.ticks) > 300:
            del b.ticks[: len(b.ticks) - 300]
        if mint not in touched:
            touched.append(mint)
        # creator-dump guard: one very large sell on this coin
        if not e["is_buy"] and (sol >= DUMP_MIN_SOL or sol >= int(real_sol * DUMP_FRAC_OF_RESERVE)):
            dump_mints.add(mint)

    # --- a sell that resolved (or a buy that never filled) resets book state -
    for f in batch["fills"]:
        b = books.get(f["mint"])
        if b is None:
            continue
        if f["side"] == "sell":
            b.exiting = False
            if f.get("status") == "rejected":
                # A sell the market refuses (e.g. zero proceeds on a rugged
                # coin) will be refused again next batch: count it, and after
                # three in a row stop wasting orders on this position.
                b.sell_rejects += 1
                if b.sell_rejects >= 3:
                    b.dead = True
            elif f.get("status") == "filled":
                b.sell_rejects = 0
            if f["mint"] not in state.positions:
                b.committed = 0
                b.entry_slot = -1
                b.harvested = False
                b.adds = 0
                b.sell_rejects = 0
                b.dead = False
                b.cool_until = slot + COOLDOWN_SLOTS
        elif f.get("status") != "filled" and f["mint"] not in state.positions:
            still_pending = any(
                p.order["mint"] == f["mint"] for p in state.pending.values()
            )
            if not still_pending:
                b.committed = 0
                b.entry_slot = -1
                b.harvested = False
                b.adds = 0

    pending_mints = {p.order["mint"] for p in state.pending.values()}

    def sell(mint, tokens, why):
        if tokens <= 0 or len(orders) >= caps["max_orders_per_batch"]:
            return False
        orders.append(
            {"side": "sell", "mint": mint, "token_amount": tokens,
             "max_slippage_bps": SELL_SLIPPAGE_BPS}
        )
        return True

    # --- 1. manage held positions (deterministic mint order) -----------------
    for mint in sorted(state.positions):
        if len(orders) >= caps["max_orders_per_batch"]:
            break
        holding = state.positions[mint]
        b = book(mint)
        curve = state.curves.get(mint)
        if curve is None or curve.complete or b.exiting or b.dead:
            continue
        if mint in pending_mints:
            continue
        tokens = holding.token_amount
        cost = holding.cost_lamports
        value = liquidation_value(state, mint, tokens)
        gain = (value - cost) / cost if cost > 0 else 0.0
        entry_slot = b.entry_slot if b.entry_slot >= 0 else slot
        real_sol = curve.real_quote_reserves

        # creator-dump guard: exit fast, whole position
        if mint in dump_mints:
            if sell(mint, tokens, "creator-dump"):
                b.exiting = True
            continue
        # pre-graduation harvest: do not ride into the completion cliff
        if real_sol >= PREGRAD_FULL_SOL:
            if sell(mint, tokens, "pre-grad-full"):
                b.exiting = True
            continue
        if real_sol >= PREGRAD_SOL:
            part = tokens * 70 // 100
            if sell(mint, part, "pre-grad-harvest"):
                b.exiting = True
            continue
        # hard stop: ban the coin, the thesis failed
        if gain <= -STOP_LOSS:
            if sell(mint, tokens, "stop"):
                b.exiting = True
                b.banned = True
            continue
        # take-profit: harvest most, let the rest run to the higher target
        if gain >= TAKE_PROFIT_REST:
            if sell(mint, tokens, "take-profit-rest"):
                b.exiting = True
            continue
        if gain >= TAKE_PROFIT and not b.harvested:
            part = tokens * int(HARVEST_SHARE * 100) // 100
            if sell(mint, part, "take-profit-harvest"):
                b.harvested = True
            continue
        # staleness
        if slot - entry_slot >= MAX_HOLD_SLOTS:
            if sell(mint, tokens, "stale"):
                b.exiting = True
            continue
        # add one tranche only while the position is proving itself:
        # price above entry (averaging up, never down) and reserve grown
        # at least 10% since entry -- accumulation on proof, not on hope.
        max_pos = MAX_POSITION if b.strong else WEAK_MAX_POSITION
        if b.adds >= 1 or b.committed >= max_pos:
            continue
        ticks = b.ticks
        if not ticks:
            continue
        price = ticks[-1].price
        if b.entry_price <= 0 or price <= b.entry_price:
            continue
        if ticks[-1].real_sol < int(b.entry_real * 1.10):
            continue
        amount = min(ADD_TRANCHE, max_pos - b.committed, buy_cap(state, mint))
        if amount < MIN_BUY:
            continue
        if state.free_cash_lamports() - amount - tx < 0:
            continue
        orders.append(
            {"side": "buy", "mint": mint, "quote_lamports": amount,
             "max_slippage_bps": BUY_SLIPPAGE_BPS}
        )
        b.committed += amount
        b.adds += 1
        pending_mints.add(mint)

    # --- 2. new entries on coins that traded this batch ----------------------
    entries = 0
    open_count = state.committed_position_count()
    for mint in touched:
        if len(orders) >= caps["max_orders_per_batch"]:
            break
        if entries >= MAX_ENTRIES_PER_BATCH:
            break
        if open_count >= caps["max_open_positions"]:
            break
        if mint in state.positions or mint in pending_mints:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        b = book(mint)
        if slot < b.cool_until or b.banned:
            continue
        ticks = b.ticks
        if len(ticks) < FLOW_TRADES:
            continue
        last = ticks[-1]
        if last.real_sol < MIN_REAL_SOL:
            continue
        # recent high within the window, and the reserve it came with: the
        # high must have been reached on a proven curve, not a thin spike
        hi = 0.0
        hi_real = 0
        for t in reversed(ticks):
            if slot - t.slot > HIGH_WINDOW_SLOTS:
                break
            if t.price > hi:
                hi = t.price
                hi_real = t.real_sol
        if hi <= 0 or hi_real < STRONG_REAL_SOL:
            continue
        dd = 1.0 - last.price / hi
        strong = last.real_sol >= STRONG_REAL_SOL
        dd_min = DD_MIN if strong else WEAK_DD_MIN
        dd_max = DD_MAX if strong else WEAK_DD_MAX
        if dd < dd_min or dd > dd_max:
            continue
        # buyers still stepping in
        buys = 0
        net = 0
        for t in ticks[-FLOW_TRADES:]:
            if t.is_buy:
                buys += 1
                net += t.sol
            else:
                net -= t.sol
        if buys < MIN_BUYS or net < MIN_NET_FLOW:
            continue
        if not last.is_buy:
            continue
        # the bounce must have started: price ticking up off the dip
        if len(ticks) >= 2 and last.price < ticks[-2].price:
            continue
        # convex sizing: desired stake, capped by the 1%-of-reserve size cap
        desired = STRONG_STAKE if strong else WEAK_STAKE
        amount = min(desired, buy_cap(state, mint))
        if amount < MIN_BUY:
            continue
        if state.free_cash_lamports() - amount - tx < 0:
            continue
        orders.append(
            {"side": "buy", "mint": mint, "quote_lamports": amount,
             "max_slippage_bps": BUY_SLIPPAGE_BPS}
        )
        b.entry_price = last.price
        b.entry_slot = slot
        b.entry_high = hi
        b.entry_real = last.real_sol
        b.committed = amount
        b.exiting = False
        b.strong = strong
        b.harvested = False
        b.adds = 0
        pending_mints.add(mint)
        entries += 1
        open_count += 1

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
