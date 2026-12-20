# Autonomous Crypto Trading Agent — Resources

All links verified live during session 1 (2026-11-09) unless marked otherwise.

## Knowledge

- [Repo findings: Open-source agents to adopt or borrow — `research/open-source-agents.md`](research/open-source-agents.md)
  Primary-source-verified 2026-11-09: **freqtrade = adopt-and-configure recommendation** (matches v0.1 point-for-point: Python, 1h, single-pair whitelist, Bybit spot officially supported with `exchange.demo_trading: true`, unattended dry-run documented, monthly releases, GPL-3.0 acceptable for private use, FreqAI ships the later model phase). Hummingbot: no Bybit spot candles feed (fatal). Jesse: live/paper gated behind a license-keyed plugin. OctoBot: Bybit currently impaired. CryptoTrade/FinRL: inspiration-only (stale / non-commercial license). Use for: the adopt-vs-build decision and v0.1 shape.
- [Repo findings: Risk rails fact-finding — `research/freqtrade-risk-rails.md`](research/freqtrade-risk-rails.md)
  Primary-source-verified 2026-11-09: stoploss mechanics (negative fee-inclusive ratio, mandatory, config-overrides-strategy; **Bybit spot ❌ exchange-side stoploss** — futures-only), config-level protections removed 2024.10 (strategy-only), per-protection params/defaults, DB-persisted locks block entries only, REST `/pause`=`/stopentry`=`/stopbuy` + `/stop` + `/locks` semantics (in-memory vs persisted), shutdown/`cancel_open_orders_on_exit` behavior. Use for: rails wiring and the kill-switch surface.
- [Repo findings: Trigger baseline fact-finding — `research/trigger-strategy-baseline.md`](research/trigger-strategy-baseline.md)
  Primary-source-verified 2026-11-09: minimal strategy anatomy (interface v3, ROI-disable via `minimal_roi = {}`, closed-candle → next-open execution), EMA 12/26 grounding (TA-Lib MACD conventions; 9/21 & 50/200 = community lore), survey-cited MA-rule baseline framing (Fang et al. §3.2/§6.1) and v0.2-classifier seam, freqtrade-strategies Strategy001 asymmetry note. Use for: the v0.1 strategy file.
- [Repo findings: News & sentiment sources — `research/news-sentiment-sources.md`](research/news-sentiment-sources.md)
  Primary-source-verified 2026-11-09: free-first news stack (Alpha Vantage NEWS_SENTIMENT pre-scores 25 req/day; GDELT free 15-min archive since 2015; CryptoPanic live-only with no history API), backtestability verdict per source, freqtrade `bot_loop_start`/informative-merge hooks, survey §7.2.4 quote. Use for: v0.2 news features.
- [Repo findings: On-chain data sources — `research/onchain-data-sources.md`](research/onchain-data-sources.md)
  Primary-source-verified 2026-11-09: no free hourly aggregated BTC on-chain feed (hourly tiers $584–799/mo), free feeds daily-native with revision hygiene, none of the cited papers uses on-chain features. Use for: the stretch-source case.
- [Repo findings: Stocks — inputs vs venue — `research/stocks-input-feasibility.md`](research/stocks-input-feasibility.md)
  Primary-source-verified 2026-11-09: FRED/yfinance input path (LOW difficulty; `merge_asof` LKV joins; Stooq unusable unattended), Ireland venue reality (IBKR-only viable tier, PDT = US-margin territory, equities hours conflict 24/7 autonomy). Use for: macro ablation features and the venue question.
- [Repo findings: Multi-pair + FreqAI — `research/freqtrade-multipair-freqai.md`](research/freqtrade-multipair-freqai.md)
  Primary-source-verified 2026-11-09: capital formula (`stake × max_open_trades`), StoplossGuard global scope quote, FreqAI adapters (LightGBM/XGBoost/SKLearn-RF/PyTorch; CatBoost removed), retrain cadence knobs, per-pair models + `include_corr_pairlist`, cost-filter λ·c mapping (verified). Use for: v0.2 Decide architecture.
- [Repo findings: Bybit pair shortlist — `research/pair-shortlist.md`](research/pair-shortlist.md)
  Verified live 2026-11-09 via CCXT public API: 6-pair candidate set (BTC/ETH/SOL/XRP/LINK/DOGE) with liquidity + correlation evidence (0.78–0.92 BTC-beta), tick-size spread traps, ccxt API quirks, auth-gated withdrawal status open item. Use for: the v0.2 whitelist decision.
- [Repo findings: Fact-check — Alpha Vantage / CryptoPanic / FreqAI config — `research/fact-check-av-cryptopanic-freqai.md`](research/fact-check-av-cryptopanic-freqai.md)
  Primary-source-verified 2026-11-09: AV NEWS_SENTIMENT ticker/score schema + time formats (live demo call), CryptoPanic auth_token + plan-qualified URL (no model sentiment — crowd votes), `include_corr_pairlist` spot naming, minimal freqai config block verbatim, Bybit spot 0.1% fee. Use for: v0.2 spec §4/§8.
- [Repo findings: Vector stores + embeddings — `research/vector-stores-experiments.md`](research/vector-stores-experiments.md)
  Primary-source-verified 2026-11-10 (versions dry-run-checked in the repo venv): SQLite + sqlite-vec (one file, zero services; pre-v1 caveat, delete+insert writes) vs Postgres + pgvector (ACID upserts, ops cost); all-MiniLM-L6-v2 384-dim Apache-2.0 local embedding recommendation; structured-metric-vs-text-embedding trade-off noted. Use for: the v0.3 results store.
- [Repo findings: Venue selection for Ireland — `research/venue-ireland.md`](research/venue-ireland.md)
  Primary-source-verified 2026-11-09: **Bybit EU** recommended (FMA/MiCA CASP 2025-05-28; official demo API `api-demo.bybit.com` + CCXT sandbox wiring); OKX runner-up; Kraken licensed in Ireland but CLI-only paper; Coinbase sandbox = canned mocks; **Binance blocked from EU operations May 2026**. Use for: venue wiring, paper path, and the signup verification checklist.

- [Survey: *Cryptocurrency Trading: A Comprehensive Survey* — Fang et al., arXiv 2003.11352](https://arxiv.org/abs/2003.11352)
  Maps 146 research papers: platforms, trading signals, strategies, risk management. The field map. Use for: deciding what to adopt and citing any claim in the Decide module.
- [Paper: *ML-Based Bitcoin Trading Under Transaction Costs: Walk-Forward Forecasting* — Bysik & Ślepaczuk, arXiv 2606.00060](https://arxiv.org/abs/2606.00060)
  ~70k hourly observations; XGBoost/LSTM/iTransformer under 27-fold walk-forward. Naive sign strategies die once fees hit; a cost-aware execution filter restores profitability. Use for: designing the buy/sell trigger and the cost model. XGBoost descriptively strongest.
- [Paper: *A Comprehensive Analysis of ML Models for Algorithmic Trading of Bitcoin* — Jabbar & Jalil, arXiv 2407.18334](https://arxiv.org/abs/2407.18334)
  41 classifiers/regressors benchmarked with both ML and trading metrics (P&L, Sharpe); Random Forest and SGD stand out. Use for: shortlisting classifier candidates for the Decide module.
- [Paper: *CryptoTrade — A Reflective LLM-based Agent to Guide Zero-shot Cryptocurrency Trading* — Li et al., arXiv 2407.09546 (EMNLP 2024)](https://arxiv.org/abs/2407.09546)
  LLM agent combining on-chain + off-chain data, with a reflection mechanism that reviews past decisions to refine the next ones. Use for: the Evaluate module and LLM-agent design patterns.
- [Paper: *An Ensemble Method of Deep RL for Automated Cryptocurrency Trading* — Wang & Klabjan, arXiv 2309.00626](https://arxiv.org/abs/2309.00626)
  Deep RL ensemble for intraday crypto portfolios; periodic retraining for non-stationarity. Use for: later, if the RL route ever opens.
- [Paper: *Trading cryptocurrencies using algorithmic average true range systems* — Cohen, Journal of Forecasting 42(2):212–222 (2023)](https://doi.org/10.1002/for.2906)
  Live-verified 2026-12-20: PSO-optimized ATR and Keltner Channel systems on five cryptocurrencies; Keltner improves on standalone ATR trend forecasts, net profits, and profit factor; both perform better on long trades than short. Use for: KeltnerAtrBreakout grounding.
- [Paper: *Technical Analysis for Cryptocurrency Trading on Mobile Phones* — Kamrat, Suesangiamsakul & Marukatat, TIMES-iCON 2018 (IEEE)](https://doi.org/10.1109/TIMES-iCON.2018.8621823)
  Live-verified 2026-12-20: backtests original vs Extended Turtle systems on major cryptocurrencies; the Extended system averaged 114.41% net profit (52.75% profitable trades), beating the original. Use for: TurtleBreakout grounding alongside Fang et al. §5.3.
- [Paper: *Technical trading and cryptocurrencies* — Hudson & Urquhart, Annals of Operations Research 297(1):191–220 (2021)](https://doi.org/10.1007/s10479-019-03357-1)
  Live-verified 2026-12-20: comprehensive test of ~15,000 technical trading rules across five classes (including channel breakout) on two Bitcoin markets; channel breakout rules appear among the tested rule set. Use for: channel-breakout grounding.
- [Paper: *Are simple technical trading rules profitable in bitcoin markets?* — Deprez & Frömmel, International Review of Economics & Finance 93:858–874 (2024)](https://doi.org/10.1016/j.iref.2024.05.003)
  Live-verified 2026-12-20: 75,360 rules across 6 commonly used rule classes at daily and intraday frequencies, screened after transaction costs with multiple-hypothesis control; selected rules can beat buy-and-hold out-of-sample. Use for: realistic-cost framing of technical rules.
- [Reference: *The Original Turtle Trading Rules* — Curtis Faith / OriginalTurtles.org (2003)](https://www.tradingblox.com/originalturtles/originalturtlerules.htm)
  Live-verified 2026-12-20: complete original Turtle rule set (20/55-day Donchian breakout entries, 10/20-day channel exits, N-based sizing). Use for: TurtleBreakout Donchian entry/exit grounding.
- [Reference: *Keltner Channels* — StockCharts ChartSchool](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-overlays/keltner-channels)
  Live-verified 2026-12-20: modern Keltner definition — 20-period EMA middle band ± 2 × ATR(10); trend-following channel-breakout interpretation. Use for: KeltnerAtrBreakout parameters.
- [Docs: CCXT manual](https://docs.ccxt.com/)
  Unified TypeScript/JS-first API for 100+ exchanges (markets, tickers, OHLCV, orders, balances; also CCXT Pro WebSockets). Use for: the Observe and Execute layers. `npm install ccxt`.
- [Docs: Freqtrade](https://www.freqtrade.io/en/stable/)
  Most battle-tested open-source crypto bot (Python): dry-run mode, strategy callbacks, backtesting, hyperopt, FreqAI. **Now first-class (2026-11-09 language flip)**: the build is Python — read freqtrade source as a working reference, not just docs.
- [Repo: freqtrade-strategies](https://github.com/freqtrade/freqtrade-strategies/)
  Open collection of example strategies. Use for: Decide-module inspiration from working, community-tested signals.

## Wisdom (Communities)

- [Freqtrade Discord](https://discord.gg/p7nuUNVfP7)
  Active bot-building community; strategy critique, dry-run debugging, realistic expectations. The user's primary community.
- [CCXT Discord](https://discord.gg/dhzSKYU)
  Exchange-API implementation help with the library maintainers.

## Gaps

- Vet [r/algotrading](https://www.reddit.com/r/algotrading/) — fetch returned an empty shell this session; content unverified.
- Free historical OHLCV data for backtesting — **resolved 2026-11-10** (`research/historical-data-sources.md`): Bybit public OHLCV reaches 2021-07-05 (covers the v0.3 paper protocol); Binance public dumps verified key-free and EU-reachable (spot 1h back to 2017-08-17) via freqtrade's native `download-data --exchange binance`; CryptoCompare/OKX unsuitable (401-gated / shallow 1H history).
- Survey of Python backtesting options beyond freqtrade's built-in backtester — only worth researching if the built-in fails a need.
