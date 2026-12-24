import hashlib
import os
import tempfile
import sys
from pathlib import Path

import pandas as pd

def check_issuer_limits(weights):
    tolerance = 1e-12
    clustered = weights[weights > 0.05 + tolerance].sum()
    return weights.max() <= 0.10 + tolerance, clustered, clustered <= 0.40 + tolerance


def test_issuer_limits():
    # Weights are percentages of total NAV; the remaining allocation is cash.
    cases = [
        ("Exactly 5% excluded", [5, 5], True, 0, True),
        ("Above 5% counts in full", [5.01, 5], True, 5.01, True),
        ("Exactly 10% and 40%", [10, 10, 10, 10, 5], True, 40, True),
        ("Single issuer above 10%", [10.01], False, 10.01, True),
        ("Six issuers at 6%", [6] * 6, True, 36, True),
        ("Seven issuers at 6%", [6] * 7, True, 42, False),
    ]
    for name, percentages, issuer_ok, combined, aggregate_ok in cases:
        actual_issuer, actual_weight, actual_aggregate = check_issuer_limits(pd.Series(percentages) / 100)
        if (actual_issuer != issuer_ok or abs(actual_weight * 100 - combined) > 1e-9
                or actual_aggregate != aggregate_ok):
            raise AssertionError(f"{name}: unexpected result {(actual_issuer, actual_weight, actual_aggregate)}")
        print(f"PASS | {name} | combined {actual_weight:.2%}")
    print(f"All {len(cases)} synthetic scenarios matched expectations.")


if __name__ == "__main__" and sys.argv[1:] == ["--check-51040"]:
    test_issuer_limits()
    sys.exit(0)


# Fundamentals and executed fills define the Yahoo ticker universe.
workbook = Path(__file__).resolve().parent / "data" / "market_data.xlsx"
trade_path = workbook.parent / "trades.csv"
trades = (pd.read_csv(trade_path) if trade_path.exists() else
          pd.DataFrame(columns=["Date", "Ticker", "Operation", "Quantity"]))
trades["Date"] = pd.to_datetime(trades["Date"], format="%Y-%m-%d", errors="raise")
if trades[["Date", "Ticker", "Operation", "Quantity"]].isna().any().any():
    raise ValueError("A trade is missing its date, ticker, operation or quantity.")
direction = trades["Operation"].map({"Buy": 1, "Gift": 1, "Sell": -1})
if direction.isna().any() or not trades["Quantity"].gt(0).all():
    raise ValueError("Trades require Buy, Sell or Gift and a positive quantity.")
trades["Signed quantity"] = trades["Quantity"] * direction

sector_sheets = ["industrial", "technology", "health care", "energy", "consumer", "utilities", "others"]
fundamentals = {
    sector: pd.read_excel(workbook, sheet_name=sector, header=2, index_col="Ticker").T
    for sector in [*sector_sheets, "financial", "insurance"]
}
universe = sorted(set(trades["Ticker"]).union(*(data.index for data in fundamentals.values())))
now = pd.Timestamp.now(tz="Europe/Rome")
# European cash markets have a half session on Christmas Eve.
# Allow a publication buffer after the early close before requesting today's bar.
close_buffer_hour = 16 if (now.month, now.day) == (12, 24) else 19
end = now.normalize().tz_localize(None) + pd.Timedelta(days=int(now.hour >= close_buffer_hour))
first_fill = trades["Date"].min()
start = min(end, first_fill) - pd.Timedelta(days=240)

import yfinance as yf

import time


def download_adjusted(tickers):
    quotes = yf.download(
        tickers, start=start.date(), end=end.date(), interval="1d",
        auto_adjust=False, group_by="column", ignore_tz=True, progress=False, threads=2,
    )
    if quotes.empty or "Adj Close" not in quotes.columns.get_level_values(0):
        return pd.DataFrame(columns=tickers, dtype=float)
    return quotes["Adj Close"].reindex(columns=tickers).dropna(how="all").sort_index()


prices = download_adjusted(universe)
for delay in (10, 30):
    missing = universe if prices.empty else prices.columns[
        ~prices.iloc[-1].between(0, float("inf"), inclusive="neither")
    ].tolist()
    if not missing:
        break
    print(f"Retrying {len(missing)} Yahoo symbols in {delay}s: {', '.join(missing)}", flush=True)
    time.sleep(delay)
    recovered = download_adjusted(missing)
    prices = recovered.combine_first(prices).reindex(columns=universe).sort_index()

# Keep the raw Yahoo observations for the daily CSV. For calculations,
# carry each ticker's last valid close forward across missing sessions.
market_prices = prices.where(prices.gt(0) & prices.lt(float("inf"))).dropna(how="all")
if market_prices.empty or not market_prices.index.is_unique:
    raise ValueError("Yahoo returned an empty or duplicate equity session calendar.")
if market_prices.index[-1] >= end:
    raise ValueError("Yahoo returned an unfinished session.")

prices = market_prices.ffill()
latest = prices.iloc[-1]
unpriced = latest.index[latest.isna()].tolist()
if unpriced:
    raise ValueError(f"No valid Yahoo close available for: {unpriced}")
today = now.normalize().tz_localize(None)
if today - prices.index[-1] > pd.Timedelta(days=7):
    raise ValueError(f"Latest Yahoo session {prices.index[-1].date()} is more than 7 days old.")
if len(prices) < 100:
    raise ValueError("Yahoo returned insufficient history.")

carried_tickers = market_prices.columns[market_prices.iloc[-1].isna()].tolist()
if carried_tickers:
    source_dates = {ticker: market_prices[ticker].last_valid_index().date() for ticker in carried_tickers}
    print(f"Carried closes to {prices.index[-1].date()}: {source_dates}")
    stale = [ticker for ticker, date in source_dates.items()
             if (prices.index[-1].date() - date).days > 7]
    if stale:
        print(f"Warning: closes older than 7 days for {', '.join(stale)}")

for data in fundamentals.values():
    data["ADJ CLOSE"] = latest.reindex(data.index)

snapshot = market_prices.rename_axis("Date")
snapshot_path = workbook.parent / "yahoo_daily.csv"
with tempfile.NamedTemporaryFile(dir=workbook.parent, delete=False, mode="w") as tmp:
    snapshot.to_csv(tmp)
os.replace(tmp.name, snapshot_path)
print(f"Latest trading date: {latest.name:%d %B %Y}")
print(f"Trading dates: {len(prices)}")
print(f"Prices available: {latest.count()} of {len(latest)}")

# daily returns, SMA100, Vol60

daily_returns = prices.pct_change(fill_method=None)
sma_100 = prices.rolling(window=100).mean()
vol_60 = daily_returns.rolling(window=60).std(ddof=1) * (252 ** 0.5)

summary = pd.DataFrame({
    "Adjusted close | ": prices.iloc[-1],
    "Daily return | ": daily_returns.iloc[-1],
    "100-day SMA | ": sma_100.iloc[-1],
    "Distance from SMA | ": prices.iloc[-1] / sma_100.iloc[-1] - 1,
    "Annualised volatility | ": vol_60.iloc[-1],
})
summary.index.name = "Ticker"

print(f"\nMarket summary | {prices.index[-1]:%d %B %Y}")
print(summary.to_string(formatters={
    "Adjusted close": "{:.2f}".format,
    "Daily return": "{:.2%}".format,
    "100-day SMA": "{:.2f}".format,
    "Distance from SMA": "{:+.2%}".format,
    "Annualised volatility": "{:.2%}".format,
}))

if "--market-only" in sys.argv[1:]:
    sys.exit(0)

benchmark = pd.read_csv(workbook.parent / "benchmark.csv", parse_dates=["Date"]).set_index("Date")["Close"]
if not benchmark.index.is_unique:
    raise ValueError("Duplicate dates in data/benchmark.csv.")
if pd.notna(first_fill):
    prior_dates = prices.index[prices.index < first_fill]
    if prior_dates.empty:
        raise ValueError("Yahoo history does not cover the pre-inception baseline.")
    required = prices.index[prices.index >= prior_dates[-1]]
    invalid = ~benchmark.reindex(required).between(0, float("inf"), inclusive="neither")
    if invalid.any():
        raise ValueError(f"Investing.com benchmark closes missing or invalid in data/benchmark.csv: {list(required[invalid].date)}")

def calculate_standard_ratios(data):
    price = pd.to_numeric(data["ADJ CLOSE"], errors="raise")
    trailing_eps = pd.to_numeric(data["trailing EPS"], errors="raise")
    forward_eps = pd.to_numeric(data["forward EPS"], errors="raise")

    data["Trailing P/E"] = price / trailing_eps.where(trailing_eps > 0)
    data["Forward P/E"] = price / forward_eps.where(forward_eps > 0)

    enterprise_value = pd.to_numeric(data["Enterprise Value"])
    ebit = pd.to_numeric(data["EBIT"])
    ebitda = pd.to_numeric(data["EBITDA"])
    net_income = pd.to_numeric(data["NET INCOME"])
    common_equity = pd.to_numeric(data["COMMON SH. EQUITY"])
    eps_growth = pd.to_numeric(data["Yearly EPS growth"])

    data["EV/EBIT"] = enterprise_value / ebit.replace(0, float("nan"))
    data["EV/EBITDA"] = enterprise_value / ebitda.replace(0, float("nan"))
    data["ROE"] = net_income / common_equity.replace(0, float("nan"))
    # The workbook uses trailing P/E and expresses growth in percentage points.
    data["PEG"] = data["Trailing P/E"] / (100 * eps_growth.replace(0, float("nan")))

    data.columns.name = None
    data.index.name = "Ticker"
    return data


ratio_columns = ["Trailing P/E", "Forward P/E", "EV/EBIT", "EV/EBITDA", "ROE", "PEG"]

sector_ratios = {}
for sector in sector_sheets:
    data = fundamentals[sector]
    sector_ratios[sector] = calculate_standard_ratios(data)[ratio_columns]
    print(f"\n{sector.title()} ratios")
    print(sector_ratios[sector].to_string(
        float_format="{:.2f}".format,
        formatters={"ROE": "{:.2%}".format},
        na_rep="n.a.",
    ))


# Bank capital benchmark used in the reference workbook (RATIOS!C47).
cet1_benchmark = 0.112


def calculate_bank_ratios(data):
    price = pd.to_numeric(data["ADJ CLOSE"])
    tbv_per_share = pd.to_numeric(data["Tangible Book Value xSh"])
    net_income = pd.to_numeric(data["NET INCOME"])
    tangible_equity = pd.to_numeric(data["tangible common equity"])
    cet1 = pd.to_numeric(data["CET1 ratio (latest)"])

    ratios = pd.DataFrame(index=data.index)
    ratios.index.name = "Ticker"
    ratios["P/TBV"] = price / tbv_per_share.replace(0, float("nan"))
    ratios["ROTE"] = net_income / tangible_equity.replace(0, float("nan"))
    ratios["CET1"] = cet1
    ratios["CET1 headroom (pp)"] = (cet1 - cet1_benchmark) * 100
    return ratios


banks = fundamentals["financial"]
sector_ratios["financial"] = calculate_bank_ratios(banks)

print("\nBank ratios")
print(sector_ratios["financial"].to_string(
    float_format="{:.2f}".format,
    formatters={"ROTE": "{:.2%}".format, "CET1": "{:.2%}".format},
    na_rep="n.a.",
))


def calculate_insurance_ratios(data):
    price = pd.to_numeric(data["ADJ CLOSE"])
    book_value_per_share = pd.to_numeric(data["Book Value x Share"])
    net_income = pd.to_numeric(data["NET INCOME"])
    common_equity = pd.to_numeric(data["COMMON SH. EQUITY"])
    tangible_equity = pd.to_numeric(data["tangible common equity"])

    ratios = pd.DataFrame(index=data.index)
    ratios.index.name = "Ticker"
    ratios["P/B"] = price / book_value_per_share.replace(0, float("nan"))
    ratios["ROE"] = net_income / common_equity.replace(0, float("nan"))
    ratios["ROTE"] = net_income / tangible_equity.replace(0, float("nan"))
    return ratios


insurers = fundamentals["insurance"]
sector_ratios["insurance"] = calculate_insurance_ratios(insurers)

print("\nInsurance ratios")
print(sector_ratios["insurance"].to_string(
    float_format="{:.2f}".format,
    formatters={"ROE": "{:.2%}".format, "ROTE": "{:.2%}".format},
    na_rep="n.a.",
))


# Peer groups used only for fundamental screening.
other_peers = {"AI.PA": "industrial", "ORA.PA": "utilities", "KPN.AS": "utilities"}
screen_inputs = pd.concat(sector_ratios, names=["Sheet", "Ticker"]).reset_index("Sheet")
screen_inputs["Peer group"] = screen_inputs["Sheet"]
other = screen_inputs["Sheet"].eq("others")
screen_inputs.loc[other, "Peer group"] = [other_peers[ticker] for ticker in screen_inputs.index[other]]

screen_tables = []
peer_z_scores = {}
for peer, members in screen_inputs.groupby("Peer group", sort=False):
    valuation = ["Trailing P/E", "Forward P/E", "EV/EBIT", "EV/EBITDA", "PEG"]
    quality = ["ROE"]
    if peer == "financial":
        valuation, quality = ["P/TBV"], ["ROTE"]
    elif peer == "insurance":
        valuation, quality = ["P/B"], ["ROE", "ROTE"]

    inputs = members[valuation + quality].copy()
    if "PEG" in inputs:
        inputs["PEG"] = inputs["PEG"].where(inputs["PEG"] > 0)

    deviations = inputs - inputs.median()
    mad = deviations.abs().median()
    z = (deviations / (1.4826 * mad.replace(0, float("nan")))).clip(-3, 3)
    peer_z_scores[peer] = z

    scores = members[["Sheet", "Peer group"]].copy()
    scores["Valuation"] = z[valuation].mean(axis=1)
    scores["Quality"] = z[quality].mean(axis=1)
    eligible = (scores["Valuation"] <= 0.5) & (scores["Quality"] >= -1)
    if peer == "financial":
        eligible &= members["CET1 headroom (pp)"] >= 1.0
    scores["Eligible"] = eligible.astype("boolean").mask(scores[["Valuation", "Quality"]].isna().any(axis=1))
    scores["Peer rank"] = scores["Valuation"].rank(method="min").astype("Int64")
    screen_tables.append(scores)

fundamental_screen = pd.concat(screen_tables)
print("\nFundamental entry screen")
print(fundamental_screen.to_string(float_format="{:.3f}".format, na_rep="n.a."))



# Individual dividend payouts accrue to portfolio cash on their payment date.
dividend_path = workbook.parent / "dividends.csv"
dividend_transactions = pd.read_csv(dividend_path, dtype={"Ticker": "string"})
required_dividend_columns = ["Date", "Ticker", "Amount"]
if dividend_transactions.columns.tolist() != required_dividend_columns:
    raise ValueError(f"Dividend register columns must be {required_dividend_columns}.")
dividend_transactions["Date"] = pd.to_datetime(
    dividend_transactions["Date"], format="%Y-%m-%d", errors="raise"
)
dividend_transactions["Ticker"] = dividend_transactions["Ticker"].str.strip()
dividend_transactions["Amount"] = pd.to_numeric(dividend_transactions["Amount"], errors="raise")
if (dividend_transactions[["Date", "Ticker", "Amount"]].isna().any().any()
        or dividend_transactions["Ticker"].eq("").any()
        or not dividend_transactions["Amount"].between(0, float("inf"), inclusive="neither").all()):
    raise ValueError("Dividend entries require a date, ticker and finite positive amount.")
daily_dividends = dividend_transactions.groupby("Date")["Amount"].sum()
dividends = (
    daily_dividends.reindex(prices.index.union(daily_dividends.index))
    .fillna(0.0).sort_index().cumsum()
    .reindex(prices.index, method="ffill").fillna(0.0)
)
dividend_income = dividends.iloc[-1]

executed = trades.loc[trades["Date"] <= prices.index[-1]]
quantities = executed.groupby("Ticker")["Signed quantity"].sum()
if quantities.lt(0).any():
    raise ValueError("The trade register contains a negative net position.")

signals = fundamental_screen.copy()
signals["Quantity"] = quantities.reindex(signals.index, fill_value=0)
signals["Close"] = prices.iloc[-1]
signals["SMA100"] = sma_100.iloc[-1]
signals["Lower"] = 0.99 * signals["SMA100"]
signals["Upper"] = 1.01 * signals["SMA100"]
above = signals["Close"] > signals["Upper"]
below = signals["Close"] < signals["Lower"]
held = signals["Quantity"] > 0
hold_ok = (signals["Valuation"] <= 1.0) & (signals["Quality"] >= -1.5)
bank = signals["Sheet"] == "financial"
headroom = sector_ratios["financial"]["CET1 headroom (pp)"].reindex(signals.index)
hold_ok &= ~bank | headroom.ge(0)

signals["Signal"] = "Stay Out"
signals.loc[~held & signals["Eligible"] & above, "Signal"] = "Eligible"
signals.loc[held, "Signal"] = "Stay In"
signals.loc[held & above, "Signal"] = "Retain and Size"
signals.loc[held & (~hold_ok | below), "Signal"] = "Sell All"
missing = signals[["Close", "SMA100", "Eligible"]].isna().any(axis=1)
signals.loc[missing | (bank & headroom.isna()), "Signal"] = "Check data"

if not trade_path.exists():
    signals["Quantity"] = pd.NA
    signals["Signal"] = "Load trade register"

print(f"\nEntry and exit signals | {prices.index[-1]:%d %B %Y}")
print(signals[["Quantity", "Close", "Lower", "Upper", "Signal"]].to_string(
    float_format="{:.2f}".format, na_rep="n.a."
))


# Weekly execution settings from PORTFOLIO and VOL. SIZING.
phase_in = 0.50 # Portfolio-wide decision for held positions: 0.50 or 1.00.
starting_cash = 50_000
equity_budget = 0.90
stock_cap = 0.06
sector_cap = 0.20
no_trade_tolerance = 0.005


def weekly_order_sheet(book, sector, positions, marks, cash, nav):
    # Include out-of-universe holdings in projected issuer and sector exposures.
    sheet = book.join(signals[["Valuation", "Quality", "Eligible", "Peer group"]])
    outside = positions.index.difference(sheet.index)
    for ticker in outside:
        sheet.loc[ticker, ["Quantity", "Close", "Trade shares", "Action"]] = [
            positions[ticker], marks[ticker], 0, "Outside pool"
        ]
    sheet.index.name = "Ticker"
    sheet["Sector"] = sector.reindex(sheet.index)
    sheet.loc[sheet.index == "ENX.PA", "Sector"] = "financial"
    if sheet["Sector"].isna().any():
        raise ValueError("Assign a platform sector to every holding before checking limits.")
    trade_value = sheet["Trade shares"] * sheet["Close"]
    sheet["Projected quantity"] = sheet["Quantity"] + sheet["Trade shares"]
    weight = sheet["Projected quantity"] * sheet["Close"] / nav
    sheet["Projected issuer weight"] = weight
    sector_weight = weight.groupby(sheet["Sector"]).transform("sum")
    sheet["Projected sector weight"] = sector_weight
    sheet["Above stock cap"] = weight > stock_cap + 1e-12
    sheet["Above sector cap"] = sector_weight > sector_cap + 1e-12
    issuer_ok, clustered, aggregate_ok = check_issuer_limits(weight)
    projected_cash = cash - trade_value.sum()
    sheet["Projected cash EUR"] = projected_cash
    sheet["Cash sufficient"] = projected_cash >= -0.005
    sheet["Largest issuer within 10%"] = issuer_ok
    sheet["Weight in issuers above 5%"] = clustered
    sheet["Within 40% limit"] = aggregate_ok
    sheet["5/10/40 result"] = "PASS" if issuer_ok and aggregate_ok else "BREACH"
    sheet["Trade value EUR"] = trade_value
    order = sheet["Trade shares"].map(lambda qty: 0 if qty < 0 else 1 if qty > 0 else 2)
    sheet = sheet.loc[order.sort_values(kind="stable").index]
    sheet.insert(0, "Review date", prices.index[-1].date())
    for label, path in [("Yahoo prices", snapshot_path), ("Workbook", workbook), ("Fills", trade_path), ("Dividends", dividend_path), ("Code", Path(__file__))]:
        sheet[label + " SHA256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    payload = sheet.to_csv().encode()
    revision = hashlib.sha256(payload).hexdigest()[:16]
    folder = workbook.parent.parent / "reports" / "decisions"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{prices.index[-1]:%Y-%m-%d}_{revision}.csv"
    if not target.exists():
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
            tmp.write(payload)
        try:
            os.replace(tmp.name, target)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    print(f"Decision sheet: {target}")
    print("Projected 5/10/40:", "PASS" if issuer_ok and aggregate_ok else "BREACH")
    print(f"Projected cash EUR {projected_cash:,.2f} | largest issuer {weight.max():.2%} | "
          f"largest sector {sector_weight.max():.2%} | issuers above 5% combined {clustered:.2%}")
    if (not sheet["Cash sufficient"].all() or sheet["Above stock cap"].any()
            or sheet["Above sector cap"].any() or not sheet["Largest issuer within 10%"].all()
            or not sheet["Within 40% limit"].all()):
        print("Review projected limit breaches before execution.")


def size_tranche():
    if not trade_path.exists() or signals["Signal"].eq("Check data").any():
        print("Sizing pending: check the trade register and signal inputs.")
        return
    positions = quantities[quantities > 0]
    marks = latest.reindex(positions.index).copy()
    gift_fills = executed.loc[executed["Operation"].eq("Gift") & executed["Ticker"].eq("ENX.PA")]
    if "ENX.PA" in positions and pd.isna(marks["ENX.PA"]) and not gift_fills.empty:
        marks["ENX.PA"] = gift_fills["Price"].iloc[-1]
        print(f"ENX.PA valued at gift reference price: EUR {marks['ENX.PA']:.2f}")
    fills = executed.loc[executed["Operation"].ne("Gift")]
    if marks.isna().any() or marks.le(0).any() or fills["Price"].isna().any() or fills["Price"].le(0).any():
        print("Sizing pending: missing or invalid holding or execution price.")
        return
    cash = starting_cash + dividend_income - (fills["Signed quantity"] * fills["Price"]).sum()
    nav = cash + (positions * marks).sum()
    if nav <= 0:
        print("Sizing pending: portfolio value must be positive.")
        return

    book = signals[["Signal", "Quantity", "Close"]].copy()
    active = book["Signal"].isin(["Eligible", "Retain and Size", "Stay In"])
    vol = vol_60.iloc[-1].reindex(book.index)
    if (active & (vol.isna() | vol.le(0))).any() or book["Close"].le(0).any():
        print("Sizing pending: check prices and active-stock volatility.")
        return
    inverse_vol = 1 / vol.where(active)
    capped = (equity_budget * inverse_vol / inverse_vol.sum()).fillna(0).clip(upper=stock_cap)
    sector = signals["Sheet"].replace({"others": "communications"}).copy()
    sector.loc[sector.index == "AI.PA"] = "materials"
    sector_total = capped.groupby(sector).transform("sum")
    book["Full weight"] = capped * (sector_cap / sector_total.where(sector_total > 0)).fillna(1).clip(upper=1)

    current = book["Quantity"] * book["Close"] / nav
    full = book["Full weight"]
    held_position = book["Quantity"].gt(0)
    fraction = pd.Series(0.50, index=book.index).where(~held_position, phase_in)
    book["Tranche fraction"] = fraction.where(active)
    phased = (fraction * full).clip(lower=current).clip(upper=full)
    book["Phased weight"] = phased
    target_qty = (phased * nav / book["Close"]).astype("int64")
    within_tolerance = book["Quantity"].gt(0) & phased.gt(0) & (current - phased).abs().lt(no_trade_tolerance)
    book["Trade shares"] = (target_qty - book["Quantity"]).where(~within_tolerance, 0)
    trade = book["Trade shares"]
    book["Action"] = "No trade"
    book.loc[trade.gt(0) & ~held_position, "Action"] = "First tranche"
    book.loc[trade.gt(0) & held_position, "Action"] = "Top-up" if phase_in == 1 else "Add to first tranche"
    book.loc[trade.lt(0), "Action"] = "Reduce"
    book.loc[trade.lt(0) & book["Signal"].eq("Sell All"), "Action"] = "Sell all"
    print(f"\nNew entries 50% | held target {phase_in:.0%} | portfolio EUR {nav:,.2f} | cash EUR {cash:,.2f}")
    print(book.to_string(formatters={"Full weight": "{:.2%}".format, "Phased weight": "{:.2%}".format}))
    weekly_order_sheet(book, sector, positions, marks, cash, nav)
    return book


tranche_orders = size_tranche()


def build_portfolio_history(prices, fills, initial_cash):
    """Value executed positions at each session close from the first fill."""
    if fills.empty:
        return pd.DataFrame()
    dates = prices.index[prices.index >= fills["Date"].min()]
    if not dates.is_unique or not fills["Date"].isin(dates).all():
        raise ValueError("Check the price calendar: each fill needs a unique trading session.")
    if fills["Price"].isna().any() or fills["Price"].le(0).any():
        raise ValueError("Portfolio history requires a positive execution or gift price for each fill.")

    changes = fills.pivot_table(index="Date", columns="Ticker", values="Signed quantity", aggfunc="sum")
    holdings = changes.reindex(dates).fillna(0).cumsum()
    if holdings.lt(0).any().any():
        raise ValueError("Trade history produces a negative end-of-day position.")
    marks = prices.reindex(index=dates, columns=holdings.columns).copy()
    gifts = fills["Operation"].eq("Gift")
    gift_reference_used = pd.Series(False, index=dates)
    if "ENX.PA" in holdings:
        gift_prices = fills.loc[gifts & fills["Ticker"].eq("ENX.PA")].groupby("Date")["Price"].last()
        reference = gift_prices.reindex(dates).ffill()
        gift_reference_used = holdings["ENX.PA"].gt(0) & marks["ENX.PA"].isna() & reference.notna()
        marks["ENX.PA"] = marks["ENX.PA"].fillna(reference)
    unavailable = holdings.gt(0) & (marks.isna() | marks.le(0))
    if unavailable.any().any():
        date, ticker = unavailable.stack().loc[lambda missing: missing].index[0]
        raise ValueError(f"Missing closing price for held position {ticker} on {date:%Y-%m-%d}.")

    amounts = fills["Signed quantity"] * fills["Price"]
    cash_flow = -amounts.where(~gifts, 0).groupby(fills["Date"]).sum()
    contributions = amounts.where(gifts, 0).groupby(fills["Date"]).sum()
    history = pd.DataFrame(index=dates)
    history["Cumulative dividends EUR"] = dividends.reindex(dates)
    history["Cash"] = history["Cumulative dividends EUR"] + initial_cash + cash_flow.reindex(dates, fill_value=0).cumsum()
    history["Securities"] = (holdings * marks).sum(axis=1)
    history["Total value"] = history["Cash"] + history["Securities"]
    history["Gift contribution"] = contributions.reindex(dates, fill_value=0)
    history["Contributed capital"] = initial_cash + history["Gift contribution"].cumsum()
    history["P&L"] = history["Total value"] - history["Contributed capital"]
    # Treat gifts as contributions available at the start of the session.
    previous_value = history["Total value"].shift(1, fill_value=initial_cash)
    history["Daily return"] = history["Total value"] / (previous_value + history["Gift contribution"]) - 1
    history["Cumulative return"] = (1 + history["Daily return"]).cumprod() - 1
    history["Gift reference price used"] = gift_reference_used
    sector_map = screen_inputs["Sheet"].to_dict()
    sector_map.update({"AI.PA": "materials", "ORA.PA": "communications", "KPN.AS": "communications", "ENX.PA": "financial"})
    market_values = (holdings * marks).fillna(0)
    weights = market_values.div(history["Securities"].replace(0, float("nan")), axis=0)
    sectors = weights.T.groupby([sector_map[t] for t in weights.columns]).sum().T
    concentration = weights.pow(2).sum(axis=1, min_count=1)
    history["Stock HHI"] = 10_000 * concentration
    history["Effective holdings"] = 1 / concentration
    history["Sector HHI"] = (10_000 * sectors.pow(2).sum(axis=1)).where(history["Securities"] > 0)
    history["Holdings"] = holdings.gt(0).sum(axis=1)
    history["Sectors held"] = sectors.gt(0).sum(axis=1)

    # PF RISK models screened equities only, using each valuation date's weights.
    risk_returns = prices.pct_change(fill_method=None)
    ratios = []
    risk_paths = []
    for date, allocation in weights.iterrows():
        active = allocation[allocation.gt(0) & allocation.index.isin(screen_inputs.index)]
        window = risk_returns.loc[:date, active.index].tail(60)
        ratio = float("nan")
        risk = [float("nan")] * 3
        if not active.empty and len(window) == 60 and window.notna().all().all():
            invested_returns = window @ active
            basket_vol = invested_returns.std()
            portfolio_returns = invested_returns * history.at[date, "Securities"] / history.at[date, "Total value"]
            path = (1 + portfolio_returns).cumprod()
            risk = [portfolio_returns.std() * 252 ** 0.5, path.iloc[-1] - 1,
                    (path / path.cummax().clip(lower=1) - 1).min()]
            if basket_vol > 0:
                ratio = window.std().dot(active) / basket_vol
        ratios.append(ratio)
        risk_paths.append(risk)
    history[["Pro forma volatility", "Pro forma 60d return", "Pro forma 60d max drawdown"]] = risk_paths
    history["Diversification ratio"] = ratios
    return history


portfolio_history = build_portfolio_history(prices, executed, starting_cash)
if not portfolio_history.empty:
    history_path = workbook.parent.parent / "reports" / "portfolio_history.csv"
    history_path.parent.mkdir(exist_ok=True)
    portfolio_history.to_csv(history_path, index_label="Date")
    print("\nDaily portfolio history")
    print(portfolio_history[["Cash", "Securities", "Total value", "P&L", "Cumulative return"]].to_string(
        float_format="{:,.2f}".format, formatters={"Cumulative return": "{:.2%}".format}
    ))
    print(f"Saved {history_path}")



def build_position_tracker(fills, closing_prices, portfolio_value):
    balances = {}
    sales = []
    marks = closing_prices.copy()
    for fill in fills.sort_values("Date", kind="stable").itertuples():
        ticker = fill.Ticker
        shares, basis = balances.get(ticker, (0, 0.0))
        if fill.Operation == "Sell":
            if fill.Quantity > shares:
                raise ValueError(f"Sale exceeds shares held: {ticker} on {fill.Date:%Y-%m-%d}")
            sold_basis = basis * (fill.Quantity / shares)
            proceeds = fill.Price * fill.Quantity
            sales.append([ticker, fill.Date, fill.Quantity, fill.Price, sold_basis, proceeds - sold_basis])
            shares -= fill.Quantity
            basis = basis - sold_basis if shares else 0.0
        else:
            shares += fill.Quantity
            basis += fill.Quantity * fill.Price
            if fill.Operation == "Gift" and ticker == "ENX.PA" and pd.isna(closing_prices.get(ticker)):
                marks[ticker] = fill.Price
        balances[ticker] = shares, basis

    positions = []
    for ticker, (shares, basis) in balances.items():
        if shares > 0:
            price = marks[ticker]
            value = price * shares
            positions.append([ticker, shares, basis / shares, price, value, value / portfolio_value, value - basis])

    open_positions = pd.DataFrame(positions, columns=[
        "Ticker", "Quantity", "Average cost", "Latest price", "Market value", "Weight", "Unrealised P&L"
    ]).set_index("Ticker")
    closed_trades = pd.DataFrame(sales, columns=[
        "Ticker", "Sale date", "Quantity sold", "Sale price", "Cost basis sold", "Realised P&L"
    ])
    return open_positions, closed_trades


if not portfolio_history.empty:
    closing = portfolio_history.iloc[-1]
    open_positions, closed_trades = build_position_tracker(executed, latest, closing["Total value"])
    realised = closed_trades["Realised P&L"].sum()
    unrealised = open_positions["Unrealised P&L"].sum()
    if abs(realised + unrealised + dividend_income - closing["P&L"]) > 0.005:
        raise ValueError("Position tracker P&L does not reconcile to portfolio history.")
    open_positions.to_csv(history_path.with_name("open_positions.csv"))
    closed_trades.to_csv(history_path.with_name("closed_trades.csv"), index=False)
    print(f"\nOpen positions | {closing.name:%d %B %Y}")
    print(open_positions.to_string(float_format="{:,.2f}".format, formatters={"Weight": "{:.2%}".format}))
    print("\nClosed trades")
    print(closed_trades.to_string(index=False, float_format="{:,.2f}".format))
    print(f"Realised EUR {realised:,.2f} | Unrealised EUR {unrealised:,.2f} | Dividends EUR {dividend_income:,.2f} | Total EUR {realised + unrealised + dividend_income:,.2f}")


if not portfolio_history.empty:
    returns = portfolio_history["Daily return"]
    wealth_index = 100 * (1 + portfolio_history["Cumulative return"])
    peak = wealth_index.cummax().clip(lower=100)
    drawdown = wealth_index / peak - 1
    weeks = returns.index.to_period("W-FRI")
    weekly = pd.DataFrame({
        "Through date": returns.index.to_series().groupby(weeks).last(),
        "Sessions this week": returns.groupby(weeks).count(),
        "Weekly return": (1 + returns).groupby(weeks).prod() - 1,
        "Since inception return": portfolio_history["Cumulative return"].groupby(weeks).last(),
        "Closing drawdown": drawdown.groupby(weeks).last(),
        "Maximum drawdown to date": drawdown.cummin().groupby(weeks).last(),
    }).set_index("Through date")
    annualisation = 252 ** 0.5
    weekly["Realised volatility since inception"] = returns.expanding(min_periods=2).std() * annualisation
    weekly["Realised volatility 60 sessions"] = returns.rolling(60).std() * annualisation
    compounded = (1 + weekly["Weekly return"]).cumprod() - 1
    if (compounded - weekly["Since inception return"]).abs().max() > 1e-10:
        raise ValueError("Weekly returns do not reconcile to daily portfolio history.")
    diversification_columns = ["Holdings", "Sectors held", "Stock HHI", "Sector HHI", "Effective holdings", "Diversification ratio"]
    risk_columns = ["Pro forma volatility", "Pro forma 60d return", "Pro forma 60d max drawdown"]
    weekly = weekly.join(portfolio_history[diversification_columns + risk_columns], how="left")
    weekly.to_csv(history_path.with_name("weekly_performance.csv"))
    print("\nWeekly portfolio performance and risk")
    print(weekly.drop(columns=diversification_columns).to_string(float_format="{:.2%}".format, na_rep="n.a."))
    print("\nWeekly diversification")
    print(weekly[diversification_columns].to_string(float_format="{:.2f}".format, na_rep="n.a."))

    readme_path = workbook.parent.parent / "README.md"
    start_marker = "<!-- portfolio:start -->"
    end_marker = "<!-- portfolio:end -->"
    readme = readme_path.read_text(encoding="utf-8") if readme_path.exists() else ""
    if readme.count(start_marker) == readme.count(end_marker) == 1 and readme.index(start_marker) < readme.index(end_marker):
        first = portfolio_history.iloc[0]
        last_week = weekly.iloc[-1]
        import matplotlib.pyplot as plt
        import matplotlib.dates as mdates

        curve = portfolio_history["Cumulative return"] * 100
        baseline_date = prices.index[prices.index < curve.index[0]].max()
        dates = curve.index.insert(0, baseline_date)
        levels = benchmark.reindex(dates)
        if levels.isna().any() or not levels.between(0, float("inf"), inclusive="neither").all():
            raise ValueError("Check data/benchmark.csv for missing or invalid closes on portfolio dates.")
        benchmark_return = 100 * (levels / levels.iloc[0] - 1)
        curve = curve.reindex(dates, fill_value=0)
        chart_path = history_path.with_name("portfolio_vs_benchmark.svg")
        with plt.rc_context({"svg.hashsalt": "euronext-performance", "svg.fonttype": "none",
                             "font.family": "DejaVu Sans", "font.size": 10}):
            fig, ax = plt.subplots(figsize=(10, 2.8), layout="constrained")
            fig.patch.set_facecolor("#f5f8f7")
            ax.set_facecolor("#f5f8f7")
            ax.axhline(0, color="#71857f", linewidth=0.9)
            ax.plot(dates, benchmark_return, color="#677584", linestyle="-", linewidth=1.0, label=f"STOXX Europe 600 EUR Net Return  {benchmark_return.iloc[-1]:+.2f}%")
            ax.plot(curve.index, curve, color="#146751", linewidth=2.3, label=f"Portfolio  {curve.iloc[-1]:+.2f}%")
            ax.legend(frameon=False)
            ax.scatter(curve.index[-1], curve.iloc[-1], color="#146751", s=30, zorder=3)
            ax.set_title("Cumulative return since inception", loc="left", weight="bold", color="#183d33")
            ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda value, _: f"{value:g}%"))
            locator = mdates.AutoDateLocator(minticks=3, maxticks=7)
            ax.xaxis.set_major_locator(locator)
            ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator))
            ax.grid(axis="y", color="#d9e3df", linewidth=0.7)
            ax.set_axisbelow(True)
            ax.spines[:].set_visible(False)
            ax.tick_params(length=0, pad=6, colors="#405c53")
            fig.savefig(chart_path, format="svg", metadata={"Date": None})
            plt.close(fig)

        nav = closing["Total value"]
        sectors = screen_inputs["Sheet"].to_dict()
        sectors.update({"AI.PA": "materials", "ORA.PA": "communications",
                        "KPN.AS": "communications", "ENX.PA": "financial"})
        sector_pct = open_positions["Market value"].groupby(
            [sectors[t] for t in open_positions.index]
        ).sum().sort_values() * 100 / nav
        cash_pct = 100 * closing["Cash"] / nav
        attribution = open_positions["Unrealised P&L"].add(
            closed_trades.groupby("Ticker")["Realised P&L"].sum(), fill_value=0
        ).sort_values()
        losses = attribution[attribution < 0].head(4)
        gains = attribution[attribution > 0].tail(4)
        shown = pd.concat([losses, gains])
        remainder = attribution.drop(shown.index)
        if not remainder.empty:
            shown.loc["Other"] = remainder.sum()
        if dividend_income:
            shown.loc["Dividends"] = dividend_income
        if abs(cash_pct + sector_pct.sum() - 100) > 1e-7 or abs(shown.sum() - closing["P&L"]) > 0.005:
            raise ValueError("Dashboard allocation or P&L does not reconcile.")

        with plt.rc_context({"svg.hashsalt": "portfolio-charts", "svg.fonttype": "none",
                             "font.size": 10, "axes.spines.top": False, "axes.spines.right": False,
                             "axes.spines.left": False, "axes.spines.bottom": False,
                             "figure.facecolor": "#f5f8f7", "axes.facecolor": "#f5f8f7"}):
            fig = plt.figure(figsize=(11, 4.5), layout="constrained")
            panels = fig.add_gridspec(2, 2, height_ratios=[1, 5], wspace=0.15)
            mix = fig.add_subplot(panels[0, 0])
            invested = sector_pct.sum()
            mix.set_title(f"Invested {invested:.1f}%   /   Cash {cash_pct:.1f}%", loc="left", weight="bold")
            mix.barh(0, invested, color="#146751")
            mix.barh(0, cash_pct, left=invested, color="#a9bcb6")
            mix.set_xlim(0, 100)
            mix.set_axis_off()
            ax = fig.add_subplot(panels[1, 0])
            bars = ax.barh(sector_pct.index.str.title(), sector_pct, color="#438675")
            ax.bar_label(bars, labels=[f"{v:.1f}%" for v in sector_pct], padding=3)
            ax.axvline(sector_cap * 100, color="#a46746", linestyle="--")
            ax.set_xlim(0, max(sector_cap * 100, sector_pct.max(), 1) * 1.20)
            ax.set_xlabel(f"Share of total portfolio · dashed line = {sector_cap:.0%} cap")
            pnl_ax = fig.add_subplot(panels[:, 1])
            shown = shown.sort_values()
            bars = pnl_ax.barh(shown.index, shown, color=["#ad6557" if v < 0 else "#146751" for v in shown])
            pnl_ax.axvline(0, color="#53675f", linewidth=0.8)
            pnl_ax.bar_label(bars, labels=[f"€{v:,.2f}" for v in shown], padding=3, fontsize=9)
            pnl_ax.margins(x=0.32)
            pnl_ax.set_title("Stock P&L since inception", loc="left", weight="bold")
            pnl_ax.set_xlabel("Trading P&L and dividends · EUR")
            fig.savefig(history_path.with_name("allocation_and_pnl.svg"), metadata={"Date": None})
            plt.close(fig)

            fig, ax = plt.subplots(figsize=(8, 3.4), layout="constrained")
            ax.plot(weekly.index, weekly["Stock HHI"], "o-", color="#146751", label="Portfolio")
            equal_hhi = 10_000 / weekly["Holdings"].replace(0, float("nan"))
            ax.plot(weekly.index, equal_hhi, "s--", color="#976449", label="Equal-weight equivalent")
            ax.set_title("Stock concentration at each weekly close", loc="left", weight="bold")
            ax.set_ylabel("HHI · invested assets")
            ax.legend(frameon=False)
            if len(weekly) <= 8:
                ax.set_xticks(weekly.index)
            ax.xaxis.set_major_formatter(mdates.DateFormatter("%d %b"))
            ax.grid(axis="y", alpha=0.2)
            fig.savefig(history_path.with_name(f"stock_hhi_{closing.name:%Y-%m-%d}.svg"), metadata={"Date": None})
            plt.close(fig)

        def euros(value):
            return f"{'−' if value < 0 else ''}€{abs(value):,.2f}"

        vol = last_week["Realised volatility since inception"]
        vol_label = f"{vol:.2%}" if pd.notna(vol) else "Pending second session"
        hhi = closing["Stock HHI"]
        hhi_label = f"{hhi:,.2f}" if pd.notna(hhi) else "No invested holdings"
        lines = [
            f"**Snapshot at market close · {closing.name:%A, %d %B %Y}** · {len(returns)} trading sessions",
            *([f"Prices for {len(carried_tickers)} tickers use their last available close."] if carried_tickers else []),
            "",
            "| Portfolio value | Securities | Cash | Total P&L | Return |",
            "| ---: | ---: | ---: | ---: | ---: |",
            f"| **{euros(closing['Total value'])}** | **{euros(closing['Securities'])}** | **{euros(closing['Cash'])}** | **{euros(closing['P&L'])}** | **{closing['Cumulative return']:.2%}** |",
            "",
            "![Portfolio and STOXX Europe 600 EUR Net Return since inception](reports/portfolio_vs_benchmark.svg)",
            "",
            "![Capital allocation by sector and realised plus unrealised P&L by stock](reports/allocation_and_pnl.svg)",
            "",
            "| Capital and earnings | EUR | Risk and diversification | Value |",
            "| --- | ---: | --- | ---: |",
            f"| Total capital | {euros(first['Contributed capital'])} | Annualised realised volatility | {vol_label} |",
            f"| Cumulative dividends | {euros(dividend_income)} | Current drawdown | {last_week['Closing drawdown']:.2%} |",
            f"| Realised P&L | {euros(realised)} | Maximum drawdown | {last_week['Maximum drawdown to date']:.2%} |",
            f"| Unrealised P&L | {euros(unrealised)} | Stock HHI | {hhi_label} |",
            "",
        ]
        before = readme.split(start_marker, 1)[0]
        after = readme.split(end_marker, 1)[1]
        updated = before + start_marker + "\n" + "\n".join(lines) + "\n" + end_marker + after
        if updated != readme:
            readme_path.write_text(updated, encoding="utf-8")
