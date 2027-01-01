import datetime
import itertools
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from beancount.core import convert
from beancount.core.data import Posting
from beancount.core.inventory import Inventory
from beancount.core.number import ONE
from beancount.core.number import ZERO
from beancount.core.position import Cost
from beancount.core.position import Position

from fava_portfolio_returns._vendor.beangrow.investments import AccountData
from fava_portfolio_returns._vendor.beangrow.investments import Cat
from fava_portfolio_returns._vendor.beangrow.investments import Currency
from fava_portfolio_returns._vendor.beangrow.investments import produce_cash_flows_general
from fava_portfolio_returns.core.portfolio import FilteredPortfolio
from fava_portfolio_returns.core.utils import get_prices
from fava_portfolio_returns.core.utils import inv_to_currency
from fava_portfolio_returns.core.utils import market_value_of_inv


def portfolio_allocation(p: FilteredPortfolio, end_date: datetime.date):
    currency_by_code = {c.currency: c for c in p.portfolio.investments_config.currencies}
    account_data_by_currency: dict[Currency, list[AccountData]] = defaultdict(list)
    for account_data in p.account_data_list:
        account_data_by_currency[account_data.currency].append(account_data)

    allocations = []
    for currency_code, account_data_list in account_data_by_currency.items():
        fp = FilteredPortfolio(p.portfolio, account_data_list, p.target_currency)
        balance = fp.balance_at(end_date)
        market_value = market_value_of_inv(fp.pricer, fp.target_currency, balance, end_date)
        if market_value == ZERO:
            continue

        currency = currency_by_code[currency_code]
        allocations.append(
            {
                "id": currency.id,
                "name": currency.name,
                "currency": currency.currency,
                "marketValue": market_value,
            }
        )

    return sorted(allocations, key=lambda x: x["marketValue"], reverse=True)


@dataclass(frozen=True, slots=True)
class PortfolioValue:
    date: datetime.date
    # market value
    market: Decimal
    # cost value (excl. fees)
    cost: Decimal
    # cumulative value of cash flows, i.e. cost value incl. fees
    cash: Decimal


class MergedBalance:
    """A balance which doesn't keep track of individual lots.

    The market value of a position depends on its commodity and cost currency, but not on the cost or date of each lot.
    Merging the lots avoids looking up the same price for every lot, which is slow for portfolios with many lots.
    """

    def __init__(self) -> None:
        # one position per (commodity, cost currency), the cost number and date are placeholders
        self.units = Inventory()
        # total cost per currency
        self.cost = Inventory()

    def add_posting(self, posting: Posting) -> None:
        # postings are already booked, i.e. units and cost are complete
        assert posting.units is not None
        assert posting.cost is None or isinstance(posting.cost, Cost)

        cost = Cost(ONE, posting.cost.currency, datetime.date.min, None) if posting.cost else None
        self.units.add_amount(posting.units, cost)
        self.cost.add_amount(convert.get_cost(Position(posting.units, posting.cost)))


def portfolio_values(
    p: FilteredPortfolio,
    start_date: datetime.date,
    end_date: datetime.date,
) -> list[PortfolioValue]:
    """returns (date,market,cost,cash) for all price and volume changes"""
    # multiple metrics (e.g. TWR and MDD) are based on the same values
    key = (p.target_currency, start_date, end_date)
    if key not in p.values_cache:
        p.values_cache[key] = compute_portfolio_values(p, start_date, end_date)
    return p.values_cache[key]


def compute_portfolio_values(
    p: FilteredPortfolio,
    start_date: datetime.date,
    end_date: datetime.date,
) -> list[PortfolioValue]:
    transactions = [txn for ad in p.account_data_list for txn in ad.transactions if txn.date <= end_date]

    # Infer the list of required prices.
    currency_pairs: set[tuple[str, str]] = set()
    for transaction in transactions:
        for posting in transaction.postings:
            if (
                posting.meta
                and posting.meta["category"] is Cat.ASSET
                and posting.cost
                and posting.units
                and posting.cost.currency
            ):
                # ex. (CORP, USD)
                currency_pairs.add((posting.units.currency, posting.cost.currency))
                # also add data points for indirect conversion to target currency
                if posting.cost.currency != p.target_currency:
                    currency_pairs.add((posting.cost.currency, p.target_currency))

    def first(x):
        return x[0]

    # Get dates of transactions and price directives
    entry_dates = sorted(
        itertools.chain(
            (
                (date, None)
                for source, target in currency_pairs
                for date, _ in get_prices(p.pricer, source, target)
                if date <= end_date
            ),
            ((txn.date, txn) for txn in transactions),  # already filtered above
        ),
        key=first,
    )

    # Skip price dates before first purchase of commodity (first transaction)
    for i, entry_date in enumerate(entry_dates):
        if entry_date[1] is not None:
            entry_dates = entry_dates[i:]
            break

    # Get first date of series, either before or on start_date.
    # Example: start_date=7; entry_dates=[2, 5, 9, 10]; first_date=5 (will be clamped to 7)
    first_date = None
    for i, entry_date in enumerate(entry_dates):
        # if the next entry is still before or at start date, continue...
        if i + 1 < len(entry_dates) and entry_dates[i + 1][0] <= start_date:
            continue

        first_date = entry_date[0]
        break
    if not first_date:
        # This can only happen if entry_dates is empty.
        return []

    # Iterate computing the balance.
    values: list[PortfolioValue] = []
    balance = MergedBalance()
    cf_balance_converted = Decimal(0.0)
    for date, group in itertools.groupby(entry_dates, key=first):
        # Update balances.
        for _, entry in group:
            if entry is None:
                continue
            for posting in entry.postings:
                if posting.meta and posting.meta["category"] is Cat.ASSET:
                    balance.add_posting(posting)
            for flow in produce_cash_flows_general(entry, ""):
                # Convert flow amount to the target_currency at the date of the flow
                cash_amount_converted = p.pricer.convert_amount(flow.amount, p.target_currency, date)
                cf_balance_converted += cash_amount_converted.number or Decimal(0.0)

        if date >= first_date:
            # Clamp start_date in case we cut off data at the beginning.
            clamp_date = max(date, start_date)
            market = market_value_of_inv(p.pricer, p.target_currency, balance.units, clamp_date)
            cost = inv_to_currency(p.pricer, p.target_currency, balance.cost, clamp_date)
            cash = -cf_balance_converted  # sum of cash flows
            values.append(PortfolioValue(date=clamp_date, market=market, cost=cost, cash=cash))

    return values
