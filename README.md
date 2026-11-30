# BTC scalp race bot — btc-race-4h-20261129-1500

[![make.fun · btc-race-4h-20261129-1500](https://make.fun/badge/btc-race-4h-20261129-1500.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)
[![rank](https://make.fun/badge/btc-race-4h-20261129-1500/brendley224der/btc-race-4h-20261129-1500/rank.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)
[![reward](https://make.fun/badge/btc-race-4h-20261129-1500/brendley224der/btc-race-4h-20261129-1500/reward.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)
[![license: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

A trading bot for the [make.fun](https://make.fun/bounty/btc-race-4h-20261129-1500)
BTC scalp race: it trades Coinbase Wrapped BTC (cbBTC) against USDC on 1-minute
bars from the Orca Whirlpool, starting with $1,000 of paper money. Simulation
only — no real money is traded.

## Strategy

Two dip-ladder layers, long only, in $100 clips (see `main.py` for the full
description):

- **Fixed grid.** An anchor starts at the first close and only ratchets up
  (100 bps). Eight buy lines sit 4 bps apart below it; a clip sells 18 bps
  above its fill price, or after 240 bars.
- **Micro scalp.** Two $100 clips in separate slots, each with its own dip
  threshold below the trailing 20-bar high (6 bps and 14 bps); a clip sells
  16 bps above its fill, or after 30 bars. The two slots cycle
  independently, so the bot keeps trading in quiet stretches where the grid
  lines rarely trigger.
- **Stop-loss.** Sells everything if the close falls 150 bps below the
  cheapest grid entry.
- **No refused orders.** A sell is only sent when it is worth at least $100
  at the close or empties the position: the first version's floor-division
  top-up valued losing clips a hair under $100, and the replay refused
  1,371 of its 1,525 orders for that reason. The revised version sends
  zero refused orders.

A $100 round trip costs about 15 bps (4 bps fee + 2 bps slippage + ~1.5 bps
impact a side), so the 16–18 bps take-profits clear the costs. No shorts, no
leverage, no clock, no randomness: the bot is a pure function of the closes
seen so far, so two runs on the same bars send the same orders.

## Files

- `main.py` — the bot (Python 3.13, standard library only)
- `vendor/makefun_bars.py` — byte-identical copy of the kit's
  `agent-fun/bars-replay/v1` Python shim

## Dev-window result

Graded locally with the kit (`grade-local --driver process`): net PnL
**+$3.83** on the frozen 24 h dev window (141 trades, 0 refused orders,
max drawdown 1.81%, win rate 83%), clearing the dev gate (net PnL > $0).
On twelve 4-hour slices of the dev window the bot makes 15–46 trades
(median ~23), so the race window's 20-trade bar is usually met but not
guaranteed in the quietest stretches.
