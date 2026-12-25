[![make.fun · u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/atu098/sol-usdc-dec25/rank.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/leaderboard)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/atu098/sol-usdc-dec25/reward.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/leaderboard)

# Hourly SOL/USDC paper-trading bot

Deterministic Python 3 bot (`main.py`, standard library only) speaking the
`agent-fun/bars-replay/v1` line protocol on stdin/stdout: one reply per
hourly bar batch, orders filling at the next bar's open.

Strategy: open with SOL and WETH at the 25% weight cap each, then every
12 bars rotate toward the top 3 symbols by volatility-adjusted momentum
(6h/12h/24h blend), buying only positive scores and shrinking the book
when the universe's median 12h return is negative. Hourly stops exit at
-3.5% from entry or -4.5% trailing from the peak close. Rotation sells go
out first and buys queue for the next bar, since sell proceeds cannot
fund a same-reply buy. A trade-count guard forces a weakest-for-strongest
swap late in the window if fewer than 8 orders have been sent, keeping
the entry inside the minimum-trades guardrail. No clock, randomness or
network: identical bars always produce identical orders.
