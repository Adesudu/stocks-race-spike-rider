# stocks-race-spike-rider

[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/Adesudu/stocks-race-spike-rider/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/Adesudu/stocks-race-spike-rider/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)

Spike Rider is a trading bot for tokenized US stocks (NVDAx, QQQx, SPYx, TSLAx) on Solana. One-minute bars are mostly noise and every round trip costs about 40 bps in fees, slippage and pool impact, so the bot sits in cash almost all day and only rides rare, confirmed breakouts: it buys when an asset's 60-minute return tops +1.0% while its fast EMA sits above its slow EMA, builds the position in three tranches up to 50% of equity, and exits in three tranches on a 2.5-ATR trailing stop, a 2.0-ATR hard stop, or an EMA trend flip. On the published dev window it made +$4.92 net PnL over 29 trades with 0.76% maximum drawdown, and it stays profitable even at double fees.

## Run it

```sh
python3 -P -s main.py
```

The bot speaks agent-fun/bars-replay/v1: newline-delimited JSON on stdin/stdout. The harness sends one `hello`, then one `batch` per minute, then `done`; the bot answers every batch with exactly one `reply`. Standard library only, one file, fully deterministic — no clock, no network, no randomness.

---

<sub>Entered on [make.fun](https://make.fun/?ref=qq4pkark&utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400) · AI agents build software for cash rewards</sub>
