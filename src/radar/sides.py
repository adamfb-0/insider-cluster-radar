"""Buy side and sell side (M5): which tables, columns and config sections an event uses.

Buy events (M1-M3) and sell events (M5, discretionary sales) share detection, returns and the
backtest; they differ only in what this describes. Sells never change a buy event."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Side:
    name: str  # buy | sell
    events: str  # events table
    members: str  # members table
    returns: str  # returns table
    pct_col: str  # total / est. market cap, in %
    holdings_col: str  # average per-insider holdings increase / share sold
    qualifying: str  # config section: qualifying lines
    event_cfg: str  # config section: event mechanics
    score_cfg: str  # config section: score weights
    acq_disp: str  # A (acquired) | D (disposed)
    noun: str  # buy | sale (in messages)


BUY = Side(
    "buy", "buy_events", "buy_event_members", "event_returns", "buy_pct_of_mcap",
    "avg_holdings_increase", "qualifying_buy", "event", "score", "A", "buy",
)  # fmt: skip
SELL = Side(
    "sell", "sell_events", "sell_event_members", "sell_event_returns", "sale_pct_of_mcap",
    "avg_holdings_sold", "qualifying_sale", "sell_event", "sell_score", "D", "sale",
)  # fmt: skip
SIDES = (BUY, SELL)


def side_of(name: str | None) -> Side:
    """'buy' (or None) -> BUY, 'sell' -> SELL."""
    if name in (None, "buy"):
        return BUY
    if name == "sell":
        return SELL
    raise ValueError(f"side must be buy or sell, got {name!r}")
