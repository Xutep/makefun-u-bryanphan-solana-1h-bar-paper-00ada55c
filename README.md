# Regime-Scaled Dip-in-Trend Bar Bot

[![competition](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-00ada55c.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-00ada55c)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-00ada55c/Xutep/makefun-u-bryanphan-solana-1h-bar-paper-00ada55c/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-00ada55c)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-00ada55c/Xutep/makefun-u-bryanphan-solana-1h-bar-paper-00ada55c/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-00ada55c)

A deterministic, standard-library-only Python bot for make.fun's
`bars-replay/v1` hourly-bar paper-trading harness. It speaks the
hello/batch/orders line protocol on stdin/stdout: each batch of bar data
updates its history, and its reply carries the orders for that bar.

Every 12 bars it scores the universe on volatility-normalised 12h/24h
momentum and EMA trend, with a small negative 6h term that prefers buying
a dip inside an uptrend over chasing a spike. The median score sets total
exposure — mostly cash in a falling market, near fully invested in a
rising one — shared among the top four qualifying symbols, sized by score
tilt over the square root of volatility. A 3.5%-of-equity no-trade band
keeps fees from eating the edge, and small probe positions keep it
trading when nothing qualifies. Long only, no leverage, no network, no
clock or randomness: the same bars always produce the same orders.

Run it by feeding it hello/batch lines; it answers one reply per batch.
