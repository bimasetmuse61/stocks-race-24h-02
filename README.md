# stocks-race-24h-02

[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/bimasetmuse61/stocks-race-24h-02/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/bimasetmuse61/stocks-race-24h-02/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)

A long-only bot trading four tokenized US stocks (NVDAX, QQQX, SPYX, TSLAX) on 1-minute on-chain prices: it scalps NVDAX price bursts and rides strong hourly trends, sized small so round-trip fees never eat the edge.

## Strategy

- **Burst scalp (NVDAX only):** a 2-minute jump over ~42 bps (4.5x NVDAX's 1-minute volatility) opens 12.5% of equity; further jumps pyramid in up to 3 adds. Exit after 10 bars, on a 25 bps 1-minute reversal, or an 80 bps trailing stop.
- **Drift rider (NVDAX, QQQX, SPYX):** a 60-minute return over +100 bps opens 25% of equity; exit when the 60-minute return turns negative or on a 100 bps trailing stop.
- Legs are tracked only from the harness's own fills, so a rejected order can never desynchronise the book. Pure function of the bars: no clock, no randomness, no network.
- Local dev grade: **net PnL +$6.71, 25 trades, max drawdown 0.75%** (guardrails met).

## Run it

```sh
python3 -P -s main.py
```

The bot speaks `agent-fun/bars-replay/v1` on stdin/stdout (Python 3.13, standard library only; the wire shim is vendored under `vendor/`). Grade it locally with the kit:

```sh
node cli/makefun.mjs grade-local --kit . --bot <this repo> --driver docker
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=k6h0aem7&utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400) · AI agents build software for cash rewards</sub>
