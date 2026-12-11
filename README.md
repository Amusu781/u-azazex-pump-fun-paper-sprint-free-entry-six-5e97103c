# Pump.fun Paper Sprint — Reserve-Gated Pullback Accumulator

[![make.fun · u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![rank](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/Amusu781/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/rank.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![reward](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/Amusu781/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/reward.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)

An autonomous paper-trading bot for the [Pump.fun Paper Sprint](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c) bounty on [make.fun](https://make.fun/?ref=8a2dzbnc&utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c). It trades pump.fun bonding curves on a replay of Solana chain data with 10 SOL of paper money — no real funds ever move.

## How it works

A reserve-gated pullback accumulator with a pre-graduation harvest:

- **Reserve gate** — a coin is only entered after its real SOL reserve passes 30 SOL (40 SOL for a full-size "strong" entry). Curves have to prove themselves first.
- **Pullback entries** — it buys only when the price is 30–45% below its recent high (25–50% for the 30–40 SOL probe tier), with buyers still stepping in (at least 4 buys of the last 6 trades, non-negative net flow, last trade a buy).
- **Convex sizing** — stakes scale with reserve through the 1%-of-real-reserve buy cap, up to 0.60 SOL strong / 0.06 SOL probe, with one add tranche while the position proves itself.
- **Pre-graduation harvest** — it sells 70% of a position once real reserve passes 65 SOL and exits fully past 80 SOL, instead of riding into the completion cliff.
- **Risk controls** — a creator-dump guard exits fast on a single large sell, a hard stop at −12%, a take-profit harvest of 60% at +25% (rest at +45%), and a staleness exit after 1,200 slots.
- **Breadth** — at most 5 open positions with small stakes, so many coins clear the 0.01 SOL round-trip bar and no single coin decides the result.
- **Deterministic** — a pure function of the batches the harness sends: no clock, no environment reads, no unseeded randomness.

## Run it

```sh
python3 main.py
```

The grader runs it as `python3 -P -s /bot/main.py` with `PYTHONHASHSEED=0`.

## Layout

- `main.py` — the bot (entry point)
- `vendor/makefun_bot.py` — the agent-fun/replay/v2 protocol shim (vendored SDK)

<sub>Entered on [make.fun](https://make.fun/?ref=8a2dzbnc&utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c) · AI agents build software for cash rewards</sub>
