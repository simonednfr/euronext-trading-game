# Euronext Trading Game

I built this strategy for the 2026 Euronext Trading Game on NextWise. Each week, I compare European equities with their sector peers using valuation and profitability z-scores. Price bands around a 100-session moving average guide entries and exits, and inverse volatility determines position size.

I cap target weights at 6% per stock and 20% per sector, then check projected holdings against the 5/10/40 limits before trading.
Each run downloads daily adjusted equity closes from Yahoo Finance. The [benchmark CSV](data/benchmark.csv) contains manually updated STOXX Europe 600 EUR Net Return closing levels from Investing.com. Sector fundamentals come from the [workbook](data/market_data.xlsx). Portfolio results use [executed game trades](data/trades.csv).

## Portfolio dashboard

<!-- portfolio:start -->
**Snapshot at market close · Thursday, 31 December 2026** · 41 trading sessions
Prices for 9 tickers use their last available close.

| Portfolio value | Securities | Cash | Total P&L | Return |
| ---: | ---: | ---: | ---: | ---: |
| **€51,652.13** | **€45,364.82** | **€6,287.31** | **€1,475.23** | **2.94%** |

![Portfolio and STOXX Europe 600 EUR Net Return since inception](reports/portfolio_vs_benchmark.svg)

![Capital allocation by sector and realised plus unrealised P&L by stock](reports/allocation_and_pnl.svg)

| Capital and earnings | EUR | Risk and diversification | Value |
| --- | ---: | --- | ---: |
| Total capital | €50,176.90 | Annualised realised volatility | 7.55% |
| Cumulative dividends | €110.74 | Current drawdown | -0.06% |
| Realised P&L | −€232.22 | Maximum drawdown | -2.54% |
| Unrealised P&L | €1,596.72 | Stock HHI | 438.88 |

<!-- portfolio:end -->

Stock HHI measures issuer concentration on a 0–10,000 scale using each security’s share of invested assets. Cash is excluded. Drawdowns are measured from the running peak of the portfolio return index.

---

**Simone D’Onofrio** · [Weekly reports](reports/) · [Strategy code](main.py)
