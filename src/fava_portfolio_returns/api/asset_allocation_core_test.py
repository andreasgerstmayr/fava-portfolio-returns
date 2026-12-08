# pylint: disable=too-many-lines
import textwrap
from decimal import Decimal
from fractions import Fraction

import pytest
import yaml

from fava_portfolio_returns.api.asset_allocation_core import DEFAULT_BAND
from fava_portfolio_returns.api.asset_allocation_core import AssetAllocationError
from fava_portfolio_returns.api.asset_allocation_core import Band
from fava_portfolio_returns.api.asset_allocation_core import PortfolioConfig
from fava_portfolio_returns.api.asset_allocation_core import bucket_commodities
from fava_portfolio_returns.api.asset_allocation_core import compile_account_patterns
from fava_portfolio_returns.api.asset_allocation_core import fmt_share
from fava_portfolio_returns.api.asset_allocation_core import iter_nodes
from fava_portfolio_returns.api.asset_allocation_core import match_class
from fava_portfolio_returns.api.asset_allocation_core import minimal_split
from fava_portfolio_returns.api.asset_allocation_core import parse_config
from fava_portfolio_returns.api.asset_allocation_core import parse_pct
from fava_portfolio_returns.api.asset_allocation_core import parse_share
from fava_portfolio_returns.api.asset_allocation_core import proportional_split
from fava_portfolio_returns.api.asset_allocation_core import quantize
from fava_portfolio_returns.api.asset_allocation_core import resolve_band
from fava_portfolio_returns.api.asset_allocation_core import resolve_item_thresholds
from fava_portfolio_returns.api.asset_allocation_core import resolve_node_thresholds
from fava_portfolio_returns.api.asset_allocation_core import target_sum


def load(text: str, require_target_sum: bool = False):
    return parse_config(yaml.safe_load(textwrap.dedent(text)), require_target_sum)


def test_parse_pct():
    assert parse_pct("25%") == Decimal("25")
    assert parse_pct(" 12.5% ") == Decimal("12.5")
    assert parse_pct("1/4") == Decimal("25")
    assert parse_pct("0/1") == Decimal("0")


def test_parse_share_is_exact():
    assert parse_share("1/3") == Fraction(1, 3)
    assert parse_share("33.33%") == Fraction(3333, 10000)
    assert parse_share("2/4") == Fraction(1, 2)


@pytest.mark.parametrize("value", [25, 1, 1.5])
def test_parse_share_rejects_bare_numbers(value):
    with pytest.raises(ValueError, match=f"no unit; write '{value}%'"):
        parse_share(value)


@pytest.mark.parametrize(("value", "pct"), [(0.25, "25"), (0.1, "10"), (0.125, "12.5")])
def test_parse_share_suggests_both_readings_of_a_bare_decimal(value, pct):
    # 0.25 is most likely 25% written as a decimal, so both readings are offered
    with pytest.raises(ValueError) as excinfo:
        parse_share(value)
    assert str(excinfo.value) == (
        f"it has no unit; write '{pct}%' if it is a share of the whole, "
        f"or '{value}%' if it is a percentage"
    )


@pytest.mark.parametrize(
    "value", ["25", "1/3%", "1.5/3", "1/-3", "-5%", "25 %", "1 / 3", "%", True, None]
)
def test_parse_share_rejects_malformed(value):
    with pytest.raises(ValueError, match="write a percentage"):
        parse_share(value)


def test_parse_share_rejects_a_zero_denominator():
    with pytest.raises(ValueError, match="denominator is zero"):
        parse_share("1/0")


def test_fmt_share():
    assert fmt_share(Fraction(3, 2)) == "150%"
    assert fmt_share(Fraction(0)) == "0%"
    assert fmt_share(Fraction(1, 8)) == "12.5%"
    assert fmt_share(Fraction(2, 3)) == "~66.67%"


@pytest.mark.parametrize(
    "value", [float("nan"), "nan", "NaN%", float("inf"), "-Infinity"]
)
def test_parse_pct_rejects_non_finite(value):
    with pytest.raises(ValueError):
        parse_pct(value)


def test_quantize_rounds_to_cents_half_even():
    assert quantize(Decimal("1.005")) == Decimal("1.00")
    assert quantize(Decimal("1.015")) == Decimal("1.02")


def test_target_sum():
    assert target_sum({"A": Decimal("60"), "B": Decimal("40")}) == (
        Decimal("100"),
        True,
    )
    assert target_sum({"A": Decimal("60"), "B": Decimal("30")}) == (
        Decimal("90"),
        False,
    )
    # within SUM_TOLERANCE
    assert target_sum({"A": Decimal("99.95")})[1] is True


def test_band_merge_fills_sides_in():
    outer = Band(of_portfolio=Decimal("5"), of_target=Decimal("25"))
    # a band that tightens only one side keeps inheriting the other
    assert Band(of_target=Decimal("10")).merge(outer) == Band(
        Decimal("5"), Decimal("10")
    )
    assert Band(of_portfolio=Decimal("3")).merge(outer) == Band(
        Decimal("3"), Decimal("25")
    )
    assert Band().merge(outer) == outer


def test_band_width_takes_the_smaller_side():
    band = Band(of_portfolio=Decimal("5"), of_target=Decimal("25"))
    # on a large target the absolute cap binds, on a small one the relative one
    assert band.width(Decimal("60")) == Decimal("5")
    assert band.width(Decimal("5")) == Decimal("1.25")
    assert band.width(Decimal("20")) == Decimal("5")  # the two meet here


def test_band_width_with_one_side_unset():
    assert Band(of_portfolio=Decimal("5")).width(Decimal("4")) == Decimal("5")
    assert Band(of_target=Decimal("25")).width(Decimal("4")) == Decimal("1")


def test_all_unset_band_is_refused_not_treated_as_uncapped():
    """The one answer that would let a target drift unwatched in silence."""
    with pytest.raises(AssetAllocationError, match="neither side set"):
        Band().width(Decimal("10"))
    with pytest.raises(AssetAllocationError, match="neither side set"):
        Band().describe()


def test_band_describe():
    assert DEFAULT_BAND.describe() == "min(5% of portfolio, 25% of target)"
    assert Band(of_portfolio=Decimal("3")).describe() == "3% of portfolio"
    assert Band(of_target=Decimal("10")).describe() == "10% of target"


VALID = """\
    asset-class-key: my-class
    divergence-threshold:
      of-portfolio: 7%
      of-target: 30%
    portfolios:
      - name: p1
        accounts:
          - "Assets:Broker:"
        divergence-threshold:
          of-portfolio: 3%
        allocation:
          commodities:
            - commodity: AAA
              target: 60%
              divergence-threshold:
                of-target: 10%
            - commodity: BBB
              target: 40%
          classes:
            - asset-class: stocks
              target: 60%
            - asset-class: bonds
              target: 40%
"""


def test_parse_config_valid():
    config = load(VALID, require_target_sum=True)
    assert config.asset_class_key == "my-class"
    assert config.default_band == Band(Decimal("7"), Decimal("30"))
    [portfolio] = config.portfolios
    assert portfolio.name == "p1"
    assert portfolio.accounts == ["Assets:Broker:"]
    assert portfolio.commodity_targets == {"AAA": Decimal("60"), "BBB": Decimal("40")}
    assert portfolio.class_targets == {"stocks": Decimal("60"), "bonds": Decimal("40")}
    assert portfolio.divergence_band == Band(of_portfolio=Decimal("3"))
    assert portfolio.commodity_bands == {"AAA": Band(of_target=Decimal("10"))}
    assert portfolio.class_bands == {}


def test_parse_config_defaults():
    config = load(
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:Broker:"]
            allocation:
              commodities:
                - commodity: AAA
                  target: 100%
    """
    )
    assert config.asset_class_key == "asset-class"
    assert config.default_band == Band()
    assert config.portfolios[0].divergence_band == Band()


def test_portfolio_config_accessors():
    portfolio = load(VALID).portfolios[0]
    assert portfolio.targets("commodity") == portfolio.commodity_targets
    assert portfolio.targets("class") == portfolio.class_targets
    assert portfolio.bands("commodity") == portfolio.commodity_bands
    assert portfolio.bands("class") == portfolio.class_bands


# One row per way a configuration can be wrong, each pinning the exact messages.
# This table is the point of the module: both consumers of it report a broken
# configuration identically, and adding a case here is how that stays true.
BAD_CONFIGS = {
    "band_empty": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              commodities:
                - commodity: AAA
                  target: 100%
                  divergence-threshold: {}
        """,
        [
            "portfolio 'p1': commodity 'AAA': empty divergence-threshold; "
            "set 'of-portfolio' and/or 'of-target' to a percentage."
        ],
    ),
    # a side written with no value after it is just as empty, and used to slip
    # through as a band that silently did nothing
    "band_null_side": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            divergence-threshold:
              of-portfolio:
            allocation:
              commodities:
                - commodity: AAA
                  target: 100%
        """,
        [
            "portfolio 'p1': empty divergence-threshold; set 'of-portfolio' and/or 'of-target' to a percentage."
        ],
    ),
    "band_scalar": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            divergence-threshold: 3%
            allocation:
              commodities:
                - commodity: AAA
                  target: 100%
        """,
        [
            "portfolio 'p1': divergence-threshold must be a mapping of 'of-portfolio' and/or 'of-target', not '3%'."
        ],
    ),
    "band_unknown_key": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            divergence-threshold:
              of-portfolios: 3%
            allocation:
              commodities:
                - commodity: AAA
                  target: 100%
        """,
        [
            "portfolio 'p1': unknown divergence-threshold key(s) 'of-portfolios'; "
            "expected 'of-portfolio' and/or 'of-target'."
        ],
    ),
    "band_out_of_range": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            divergence-threshold:
              of-target: 150%
            allocation:
              commodities:
                - commodity: AAA
                  target: 100%
        """,
        [
            "portfolio 'p1': divergence-threshold of-target 150% is out of range [0, 100]."
        ],
    ),
    "band_invalid": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            divergence-threshold:
              of-portfolio: abc
            allocation:
              commodities:
                - commodity: AAA
                  target: 100%
        """,
        [
            "portfolio 'p1': invalid divergence-threshold of-portfolio 'abc': "
            "write a percentage such as '25%' or a fraction such as '1/4'."
        ],
    ),
    # a half-migrated portfolio: the stray block used to be dropped in silence
    "legacy_alongside_allocation": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            commodities:
              - commodity: ZZZ
                target: 100%
            allocation:
              commodities:
                - commodity: AAA
                  target: 100%
        """,
        ["portfolio 'p1': 'commodities' must be nested under an 'allocation:' key."],
    ),
    # pins the order: the band is reported before the target, then the sum
    "bad_band_and_bad_target": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              commodities:
                - commodity: AAA
                  target: nope
                  divergence-threshold: 5%
        """,
        [
            "portfolio 'p1': commodity 'AAA': divergence-threshold must be a mapping of "
            "'of-portfolio' and/or 'of-target', not '5%'.",
            "portfolio 'p1': commodity 'AAA' has an invalid target 'nope': "
            "write a percentage such as '25%' or a fraction such as '1/4'.",
            "portfolio 'p1': commodity target allocation sums to 0%, expected 100%.",
        ],
    ),
    "targets_not_a_list": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              commodities:
                AAA: 100%
        """,
        [
            "portfolio 'p1': commodity #1 is not a mapping.",
            "portfolio 'p1': commodity target allocation sums to 0%, expected 100%.",
        ],
    ),
    "allocation_not_a_mapping": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              - AAA
        """,
        ["portfolio 'p1': 'allocation' is not a mapping."],
    ),
    "portfolios_empty": ("portfolios: []\n", ["no portfolios defined."]),
    "portfolios_key_missing": ("foo: bar\n", ["missing top-level 'portfolios' key."]),
    "duplicate_portfolio_names": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation: {commodities: [{commodity: AAA, target: 100%}]}
          - name: p1
            accounts: ["Assets:Y"]
            allocation: {commodities: [{commodity: BBB, target: 100%}]}
        """,
        ["duplicate portfolio name(s): p1"],
    ),
    "unknown_portfolio_key": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            divergence-treshold: {of-portfolio: 3%}
            allocation: {commodities: [{commodity: AAA, target: 100%}]}
        """,
        ["portfolio 'p1': unknown key(s): 'divergence-treshold'."],
    ),
    "unknown_target_key": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation: {commodities: [{commodity: AAA, target: 100%, targt: 5%}]}
        """,
        ["portfolio 'p1': commodity 'AAA' has unknown key(s): 'targt'."],
    ),
    "no_accounts": (
        """\
        portfolios:
          - name: p1
            allocation: {commodities: [{commodity: AAA, target: 100%}]}
        """,
        ["portfolio 'p1': no 'accounts' defined."],
    ),
    # a bare string would become one regex per character, each matched
    # unanchored, and so would select most of the ledger without a word
    "accounts_not_a_list": (
        """\
        portfolios:
          - name: p1
            accounts: "Assets:X"
            allocation: {commodities: [{commodity: AAA, target: 100%}]}
        """,
        ["portfolio 'p1': 'accounts' is not a list."],
    ),
    # the documented foot-gun: unquoted and ending in a colon, so YAML makes it
    # a mapping. Used to escape re.compile as a TypeError.
    "account_not_a_string": (
        """\
        portfolios:
          - name: p1
            accounts:
              - Assets:Broker:
            allocation: {commodities: [{commodity: AAA, target: 100%}]}
        """,
        [
            "portfolio 'p1': account #1 is not a string: '{'Assets:Broker': None}'. Quote patterns ending in a colon."
        ],
    ),
    # a name selects a portfolio, titles its report and keys it in the
    # frontend, so a nameless one is indistinguishable in all three
    "no_name": (
        """\
        portfolios:
          - accounts: ["Assets:X"]
            allocation: {commodities: [{commodity: AAA, target: 100%}]}
        """,
        ["portfolio #1: no 'name' defined."],
    ),
    "blank_name": (
        """\
        portfolios:
          - name: "  "
            accounts: ["Assets:X"]
            allocation: {commodities: [{commodity: AAA, target: 100%}]}
        """,
        ["portfolio #1: no 'name' defined."],
    ),
    # present but empty: reads as an intent to set a band, and inheriting
    # silently is the failure an empty mapping is already rejected for
    "band_empty_body": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            divergence-threshold:
            allocation: {commodities: [{commodity: AAA, target: 100%}]}
        """,
        [
            "portfolio 'p1': empty divergence-threshold; set 'of-portfolio' and/or 'of-target' to a percentage."
        ],
    ),
    "unknown_top_level_key": (
        """\
        asset-class-keys: my-class
        divergence-treshold: {of-portfolio: 1%}
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation: {commodities: [{commodity: AAA, target: 100%}]}
        """,
        ["unknown top-level key(s): 'asset-class-keys', 'divergence-treshold'."],
    ),
    # an unquoted 007 parses as an int, matches no holding, and would sit in
    # the report as a permanent 0%
    "non_string_commodity": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation: {commodities: [{commodity: 007, target: 100%}]}
        """,
        [
            "portfolio 'p1': commodity #1 has a non-string 'commodity': '7'. Quote it.",
            "portfolio 'p1': commodity target allocation sums to 0%, expected 100%.",
        ],
    ),
    "no_allocation": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
        """,
        ["portfolio 'p1': no 'allocation' defined."],
    ),
    "empty_allocation": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation: {}
        """,
        ["portfolio 'p1': allocation defines no 'commodities' or 'classes'."],
    ),
    # the duplicate is the error; both entries still count toward the sum, so
    # that a bogus total does not point at the wrong thing
    "duplicate_commodity": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              commodities:
                - commodity: AAA
                  target: 50%
                - commodity: AAA
                  target: 50%
        """,
        ["portfolio 'p1': duplicate commodity 'AAA'."],
    ),
    "target_out_of_range": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation: {classes: [{asset-class: stocks, target: 150%}]}
        """,
        [
            "portfolio 'p1': class 'stocks' target '150%' is out of range [0%, 100%].",
            "portfolio 'p1': class target allocation sums to 150%, expected 100%.",
        ],
    ),
    "target_missing": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation: {commodities: [{commodity: AAA}]}
        """,
        [
            "portfolio 'p1': commodity 'AAA' is missing 'target'.",
            "portfolio 'p1': commodity target allocation sums to 0%, expected 100%.",
        ],
    ),
    "item_key_missing": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation: {commodities: [{target: 100%}]}
        """,
        [
            "portfolio 'p1': commodity #1 is missing 'commodity'.",
            "portfolio 'p1': commodity target allocation sums to 0%, expected 100%.",
        ],
    ),
    # a misspelled block name used to be ignored, dropping its report silently
    "allocation_unknown_key": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              commodities: [{commodity: AAA, target: 100%}]
              clases: [{asset-class: stocks, target: 100%}]
        """,
        ["portfolio 'p1': allocation has unknown key(s): 'clases'."],
    ),
    # NaN used to escape as a raw decimal.InvalidOperation from the range check
    "target_nan": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation: {commodities: [{commodity: AAA, target: .nan}]}
        """,
        [
            "portfolio 'p1': commodity 'AAA' has an invalid target 'nan': "
            "write a percentage such as '25%' or a fraction such as '1/4'.",
            "portfolio 'p1': commodity target allocation sums to 0%, expected 100%.",
        ],
    ),
    "band_nan": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            divergence-threshold: {of-target: "nan%"}
            allocation: {commodities: [{commodity: AAA, target: 100%}]}
        """,
        [
            "portfolio 'p1': invalid divergence-threshold of-target 'nan%': "
            "write a percentage such as '25%' or a fraction such as '1/4'."
        ],
    ),
    # non-string names used to crash the duplicate check (TypeError when
    # joining ints) before validation ran, or be reported as missing
    "name_duplicate_int": (
        """\
        portfolios:
          - name: 2024
            accounts: ["Assets:X"]
            allocation: {commodities: [{commodity: AAA, target: 100%}]}
          - name: 2024
            accounts: ["Assets:Y"]
            allocation: {commodities: [{commodity: AAA, target: 100%}]}
        """,
        [
            "portfolio #1: non-string 'name': '2024'. Quote it.",
            "portfolio #2: non-string 'name': '2024'. Quote it.",
        ],
    ),
    "name_list": (
        """\
        portfolios:
          - name: [a, b]
            accounts: ["Assets:X"]
            allocation: {commodities: [{commodity: AAA, target: 100%}]}
        """,
        ["portfolio #1: non-string 'name': '['a', 'b']'. Quote it."],
    ),
    # a bare number reads as 1% or as 100% alike, so it is refused everywhere
    "target_bare_number": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation: {commodities: [{commodity: AAA, target: 100}]}
        """,
        [
            "portfolio 'p1': commodity 'AAA' has an invalid target '100': "
            "it has no unit; write '100%' or a fraction such as '1/4'.",
            "portfolio 'p1': commodity target allocation sums to 0%, expected 100%.",
        ],
    ),
    "band_bare_number": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            divergence-threshold: {of-portfolio: 5}
            allocation: {commodities: [{commodity: AAA, target: 100%}]}
        """,
        [
            "portfolio 'p1': invalid divergence-threshold of-portfolio '5': "
            "it has no unit; write '5%' or a fraction such as '1/4'."
        ],
    ),
    "fraction_out_of_range": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation: {commodities: [{commodity: AAA, target: 3/2}]}
        """,
        [
            "portfolio 'p1': commodity 'AAA' target '3/2' is out of range [0%, 100%].",
            "portfolio 'p1': commodity target allocation sums to 150%, expected 100%.",
        ],
    ),
    "rest_twice": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              commodities:
                - {commodity: AAA, target: rest}
                - {commodity: BBB, target: rest}
        """,
        [
            "portfolio 'p1': commodity 'BBB': 'rest' is already the target of "
            "commodity 'AAA'; use it once per group."
        ],
    ),
    "rest_negative": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              classes:
                - {asset-class: stocks, target: 2/3}
                - {asset-class: bonds, target: 1/2}
                - {asset-class: gold, target: rest}
        """,
        [
            "portfolio 'p1': class 'gold' has target 'rest', but the other class "
            "targets already sum to ~116.67%."
        ],
    ),
    # 'rest' cannot be worked out next to a target that could not be read: the
    # target is reported, and the sum is not, as it would only be noise
    "rest_beside_a_bad_target": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              commodities:
                - {commodity: AAA, target: 60}
                - {commodity: BBB, target: rest}
        """,
        [
            "portfolio 'p1': commodity 'AAA' has an invalid target '60': "
            "it has no unit; write '60%' or a fraction such as '1/4'."
        ],
    ),
    "subclass_sum_names_its_group": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              classes:
                - asset-class: stocks
                  target: 100%
                  classes:
                    - {asset-class: "stocks:world", target: 1/2}
                    - {asset-class: "stocks:emerging", target: 1/3}
        """,
        [
            "portfolio 'p1': class target allocation under 'stocks' sums to "
            "~83.33%, expected 100%."
        ],
    ),
    "subclass_outside_its_parent": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              classes:
                - asset-class: stocks
                  target: 100%
                  classes:
                    - {asset-class: "stocks:world", target: 1/2}
                    - {asset-class: "bonds:world", target: 1/2}
        """,
        [
            "portfolio 'p1': class 'bonds:world' is not under its parent 'stocks'; "
            "name it 'stocks:...', or 'stocks' for a catch-all."
        ],
    ),
    # a prefix is not enough: 'stocksx' is not under 'stocks'
    "subclass_sharing_a_prefix_only": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              classes:
                - asset-class: stocks
                  target: 100%
                  classes: [{asset-class: stocksx, target: 100%}]
        """,
        [
            "portfolio 'p1': class 'stocksx' is not under its parent 'stocks'; "
            "name it 'stocks:...', or 'stocks' for a catch-all."
        ],
    ),
    "subclasses_empty": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              classes:
                - asset-class: stocks
                  target: 100%
                  classes: []
        """,
        ["portfolio 'p1': class 'stocks' has empty 'classes'."],
    ),
    "subclasses_not_a_list": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              classes:
                - asset-class: stocks
                  target: 100%
                  classes: {asset-class: "stocks:world", target: 100%}
        """,
        ["portfolio 'p1': class 'stocks': 'classes' is not a list."],
    ),
    "catch_all_with_subclasses": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              classes:
                - asset-class: stocks
                  target: 100%
                  classes:
                    - {asset-class: "stocks:world", target: 1/2}
                    - asset-class: stocks
                      target: rest
                      classes: [{asset-class: "stocks:japan", target: 100%}]
        """,
        [
            "portfolio 'p1': class 'stocks' is the catch-all of its parent, so it "
            "cannot have 'classes' of its own."
        ],
    ),
    # two buckets for the same commodities, in different branches of the tree
    "leaf_twice_in_the_tree": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              classes:
                - {asset-class: "stocks:europe", target: 10%}
                - asset-class: stocks
                  target: 90%
                  classes:
                    - {asset-class: "stocks:europe", target: 1/3}
                    - {asset-class: stocks, target: rest}
        """,
        ["portfolio 'p1': class 'stocks:europe' is targeted twice in the class tree."],
    ),
    "duplicate_subclass": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              classes:
                - asset-class: stocks
                  target: 100%
                  classes:
                    - {asset-class: "stocks:world", target: 1/2}
                    - {asset-class: "stocks:world", target: 1/2}
        """,
        ["portfolio 'p1': duplicate class 'stocks:world'."],
    ),
    # 'stocks:a:z' would be a bucket of its own, left out of the 'stocks' figures
    "class_outside_its_split": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              classes:
                - asset-class: stocks
                  target: 100%
                  classes:
                    - {asset-class: "stocks:a", target: 1/2}
                    - {asset-class: "stocks:b", target: 1/2}
                - {asset-class: "stocks:a:z", target: 0%}
        """,
        [
            "portfolio 'p1': class 'stocks:a:z' is outside class 'stocks', which is "
            "split into sub-classes; move it under 'stocks'."
        ],
    ),
    "class_outside_a_nested_split": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              classes:
                - asset-class: stocks
                  target: 100%
                  classes:
                    - asset-class: "stocks:a"
                      target: 1/2
                      classes:
                        - {asset-class: "stocks:a:x", target: 1/2}
                        - {asset-class: "stocks:a", target: rest}
                    - {asset-class: "stocks:a:y", target: rest}
        """,
        [
            "portfolio 'p1': class 'stocks:a:y' is outside class 'stocks:a', which is "
            "split into sub-classes; move it under 'stocks:a'."
        ],
    ),
    "split_twice": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              classes:
                - asset-class: stocks
                  target: 50%
                  classes:
                    - asset-class: "stocks:a"
                      target: 100%
                      classes:
                        - {asset-class: "stocks:a:x", target: 100%}
                - asset-class: "stocks:a"
                  target: 50%
                  classes:
                    - {asset-class: "stocks:a:y", target: 100%}
        """,
        [
            "portfolio 'p1': class 'stocks:a' is targeted twice in the class tree.",
            "portfolio 'p1': class 'stocks:a:y' is outside class 'stocks', which is "
            "split into sub-classes; move it under 'stocks'.",
        ],
    ),
    # one pass reports them all: a bad target does not hide its sub-classes
    "subclass_errors_under_a_bad_target": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              classes:
                - asset-class: stocks
                  target: 60
                  classes:
                    - {asset-class: "stocks:a", target: 1/0}
                    - {asset-class: stocks, target: rest}
                - {asset-class: bonds, target: 40%}
        """,
        [
            "portfolio 'p1': class 'stocks' has an invalid target '60': it has no "
            "unit; write '60%' or a fraction such as '1/4'.",
            "portfolio 'p1': class target allocation sums to 40%, expected 100%.",
            "portfolio 'p1': class 'stocks:a' has an invalid target '1/0': its "
            "denominator is zero.",
        ],
    ),
    # 'rest' is a keyword, spelled one way only
    "rest_capitalized": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              classes:
                - {asset-class: stocks, target: 60%}
                - {asset-class: bonds, target: Rest}
        """,
        [
            "portfolio 'p1': class 'bonds' has an invalid target 'Rest': write it "
            "'rest', in lower case.",
            "portfolio 'p1': class target allocation sums to 60%, expected 100%.",
        ],
    ),
    # sub-classes are a class thing: a commodity has no hierarchy to split
    "subcommodities": (
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              commodities:
                - commodity: AAA
                  target: 100%
                  classes: [{asset-class: stocks, target: 100%}]
        """,
        ["portfolio 'p1': commodity 'AAA' has unknown key(s): 'classes'."],
    ),
}


@pytest.mark.parametrize("case", sorted(BAD_CONFIGS))
def test_rejected_configs_report_exactly(case):
    text, expected = BAD_CONFIGS[case]
    with pytest.raises(AssetAllocationError) as excinfo:
        load(text, require_target_sum=True)
    assert excinfo.value.errors == expected


def test_asset_class_key_written_without_a_value_falls_back():
    """Otherwise metadata is looked up under None and every class report empties."""
    config = load(
        """\
        asset-class-key:
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation: {commodities: [{commodity: AAA, target: 100%}]}
    """
    )
    assert config.asset_class_key == "asset-class"


def test_target_sum_is_not_an_error_by_default():
    """The sum is an error only for callers that must refuse to act on it."""
    text = """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation: {commodities: [{commodity: AAA, target: 60%}]}
    """
    [portfolio] = load(text).portfolios  # accepted
    assert target_sum(portfolio.commodity_targets) == (Decimal("60"), False)
    with pytest.raises(AssetAllocationError, match="sums to 60%"):
        load(text, require_target_sum=True)


def test_every_portfolio_is_validated_not_just_the_first():
    """A typo in a portfolio the caller never selects is still reported."""
    with pytest.raises(AssetAllocationError) as excinfo:
        load(
            """\
            portfolios:
              - name: good
                accounts: ["Assets:X"]
                allocation: {commodities: [{commodity: AAA, target: 100%}]}
              - name: bad
                accounts: ["Assets:Y"]
                allocation: {commodities: [{commodity: BBB, target: 100%, oops: 1}]}
        """
        )
    assert excinfo.value.errors == [
        "portfolio 'bad': commodity 'BBB' has unknown key(s): 'oops'."
    ]


def test_errors_accumulate_across_portfolios():
    with pytest.raises(AssetAllocationError) as excinfo:
        load(
            """\
            portfolios:
              - name: p1
                allocation: {commodities: [{commodity: AAA, target: 100%}]}
              - name: p2
                allocation: {commodities: [{commodity: BBB, target: 100%}]}
        """
        )
    assert excinfo.value.errors == [
        "portfolio 'p1': no 'accounts' defined.",
        "portfolio 'p2': no 'accounts' defined.",
    ]


def test_unnamed_portfolio_is_still_identifiable_in_later_messages():
    """A missing name is an error, but must not make the rest unattributable."""
    with pytest.raises(AssetAllocationError) as excinfo:
        load(
            """\
            portfolios:
              - accounts: ["Assets:X"]
        """
        )
    assert excinfo.value.errors == [
        "portfolio #1: no 'name' defined.",
        "portfolio '<unnamed>': no 'allocation' defined.",
    ]


def test_two_nameless_portfolios_are_both_reported():
    """They used to collapse to one '<unnamed>' and pass the duplicate check."""
    with pytest.raises(AssetAllocationError) as excinfo:
        load(
            """\
            portfolios:
              - accounts: ["Assets:X"]
                allocation: {commodities: [{commodity: AAA, target: 100%}]}
              - accounts: ["Assets:Y"]
                allocation: {commodities: [{commodity: BBB, target: 100%}]}
        """
        )
    assert excinfo.value.errors == [
        "portfolio #1: no 'name' defined.",
        "portfolio #2: no 'name' defined.",
    ]


def test_resolve_band_precedence():
    portfolio = PortfolioConfig(
        name="p", accounts=[], divergence_band=Band(of_portfolio=Decimal("3"))
    )
    # the portfolio's side wins, the unset one falls through to the file, and
    # the file's unset side falls through to the built-in 5/25
    assert resolve_band(portfolio, Band(of_portfolio=Decimal("15"))) == Band(
        Decimal("3"), Decimal("25")
    )
    assert resolve_band(portfolio, Band(of_target=Decimal("10"))) == Band(
        Decimal("3"), Decimal("10")
    )
    assert resolve_band(PortfolioConfig(name="p", accounts=[]), Band()) == DEFAULT_BAND


def test_resolve_item_thresholds_derives_from_each_target():
    portfolio = PortfolioConfig(
        name="p",
        accounts=[],
        commodity_targets={"BIG": Decimal("60"), "SMALL": Decimal("8")},
        commodity_bands={"SMALL": Band(of_target=Decimal("50"))},
    )
    band = resolve_band(portfolio, Band())
    thresholds = resolve_item_thresholds(portfolio, "commodity", band)
    # BIG: min(5pp, 25% of 60) = 5pp; SMALL overrides only the relative side,
    # so min(5pp, 50% of 8) = 4pp
    assert thresholds == {"BIG": Decimal("5"), "SMALL": Decimal("4")}


def test_match_class_hierarchical():
    targets = ["stocks", "stocks:health", "bonds"]
    assert match_class("stocks", targets) == "stocks"
    assert (
        match_class("stocks:health", targets) == "stocks:health"
    )  # most specific wins
    assert match_class("stocks:world", targets) == "stocks"  # falls back to parent
    assert match_class("cash", targets) is None


def test_bucket_commodities():
    values = {"AAA": Decimal("10"), "BBB": Decimal("20"), "CCC": Decimal("30")}
    classes = {"AAA": "stocks:world", "BBB": "cash"}
    members, unconfigured = bucket_commodities(values, classes, ["stocks", "bonds"])
    assert members == {"stocks": {"AAA": Decimal("10")}, "bonds": {}}
    assert unconfigured == [
        ("BBB", Decimal("20"), "asset class 'cash' is not targeted"),
        ("CCC", Decimal("30"), "has no asset-class metadata"),
    ]


def test_compile_account_patterns():
    assert len(compile_account_patterns(["Assets:A", "Assets:B"])) == 2
    with pytest.raises(AssetAllocationError, match="invalid account pattern"):
        compile_account_patterns(["Assets:[Broker"])


def test_proportional_split_sums_exactly():
    members = {"AAA": Decimal("70"), "BBB": Decimal("30")}
    shares = proportional_split(Decimal("10.00"), members, Decimal("100"))
    assert sum(amount for _, _, amount in shares) == Decimal("10.00")
    assert shares[0][0] == "AAA"  # largest holding first


def test_minimal_split_respects_capacity_and_reports_shortfall():
    members = {"AAA": Decimal("70"), "BBB": Decimal("30")}
    commodity_targets = {"AAA": Decimal("65"), "BBB": Decimal("35")}
    five = {"AAA": Decimal("5"), "BBB": Decimal("5")}
    # sell 10 from a 100 total; AAA capacity down to (65-5)% = 60 => 10 capacity
    assignments, shortfall = minimal_split(
        Decimal("10"), members, commodity_targets, Decimal("100"), five
    )
    assert shortfall == Decimal("0.00")
    assert sum(a for _, _, a in assignments) == Decimal("10.00")

    # tiny capacities => cannot cover the whole gap
    tight = {"AAA": Decimal("66"), "BBB": Decimal("34")}
    _assignments, shortfall = minimal_split(
        Decimal("20"), members, tight, Decimal("100"), five
    )
    assert shortfall > Decimal("0")


def test_minimal_split_per_commodity_threshold():
    members = {"AAA": Decimal("70"), "BBB": Decimal("30")}
    commodity_targets = {"AAA": Decimal("65"), "BBB": Decimal("35")}
    # AAA's own threshold is tighter (2pp): it can only be sold down to 63,
    # i.e. a capacity of 7 against the gap of 10, where 5pp allowed the full 10.
    # BBB is already under its own floor (30 at 5pp), so it cannot take the rest.
    thresholds = {"AAA": Decimal("2"), "BBB": Decimal("5")}
    assignments, shortfall = minimal_split(
        Decimal("10"), members, commodity_targets, Decimal("100"), thresholds
    )
    assert [(c, a) for c, _, a in assignments] == [("AAA", Decimal("7.00"))]
    assert shortfall == Decimal("3.00")


def test_minimal_split_max_trades_caps_the_commodities_used():
    members = {"AAA": Decimal("50"), "BBB": Decimal("30"), "CCC": Decimal("20")}
    assignments, _shortfall = minimal_split(
        Decimal("10"), members, {}, Decimal("100"), {}, max_trades=1
    )
    assert len(assignments) == 1


NESTED = """\
    portfolios:
      - name: p1
        accounts: ["Assets:X"]
        allocation:
          commodities:
            - {commodity: AAA, target: rest}
            - {commodity: BBB, target: 1/4}
          classes:
            - asset-class: stocks
              target: 60%
              divergence-threshold: {of-portfolio: 2%}
              classes:
                - asset-class: "stocks:factors"
                  target: 1/3
                  divergence-threshold: {of-target: 10%}
                - {asset-class: "stocks:emerging", target: 1/12}
                - {asset-class: "stocks:europe", target: 1/12}
                - {asset-class: stocks, target: rest}
            - {asset-class: bonds, target: 20%}
            - {asset-class: gold, target: rest}
"""


def test_nested_classes_flatten_to_absolute_leaves():
    [portfolio] = load(NESTED, require_target_sum=True).portfolios
    assert portfolio.class_targets == {
        "stocks:factors": Decimal(20),
        "stocks:emerging": Decimal(5),
        "stocks:europe": Decimal(5),
        "stocks": Decimal(30),
        "bonds": Decimal(20),
        "gold": Decimal(20),
    }
    assert target_sum(portfolio.class_targets) == (Decimal(100), True)
    # only the leaves' own bands: the inner 'stocks' keeps its band in the tree
    assert portfolio.class_bands == {"stocks:factors": Band(of_target=Decimal(10))}


def test_rest_in_the_commodities_block():
    [portfolio] = load(NESTED).portfolios
    assert portfolio.commodity_targets == {"AAA": Decimal(75), "BBB": Decimal(25)}


def test_class_tree_keeps_shares_ids_and_catch_alls():
    [portfolio] = load(NESTED).portfolios
    rows = [
        (node.node_id, depth, node.share, node.target_pct, node.catch_all)
        for node, depth in iter_nodes(portfolio.class_tree)
    ]
    assert rows == [
        ("stocks", 0, Fraction(3, 5), Decimal(60), False),
        ("stocks/stocks:factors", 1, Fraction(1, 3), Decimal(20), False),
        ("stocks/stocks:emerging", 1, Fraction(1, 12), Decimal(5), False),
        ("stocks/stocks:europe", 1, Fraction(1, 12), Decimal(5), False),
        ("stocks/stocks", 1, Fraction(1, 2), Decimal(30), True),
        ("bonds", 0, Fraction(1, 5), Decimal(20), False),
        ("gold", 0, Fraction(1, 5), Decimal(20), False),
    ]
    stocks = portfolio.class_tree[0]
    assert not stocks.is_leaf
    assert stocks.band == Band(of_portfolio=Decimal(2))
    assert [leaf.asset_class for leaf in stocks.leaves()] == [
        "stocks:factors",
        "stocks:emerging",
        "stocks:europe",
        "stocks",
    ]
    values = {"stocks:factors": Decimal(10), "stocks": Decimal(5), "bonds": Decimal(7)}
    assert stocks.value(values) == Decimal(15)


def test_catch_all_holds_what_no_sibling_claims():
    [portfolio] = load(NESTED).portfolios
    members, unconfigured = bucket_commodities(
        {"W": Decimal(1), "J": Decimal(1), "F": Decimal(1), "B": Decimal(1)},
        {"W": "stocks:world", "J": "stocks:japan", "F": "stocks:factors:value"},
        list(portfolio.class_targets),
    )
    assert members["stocks"] == {"W": Decimal(1), "J": Decimal(1)}
    assert members["stocks:factors"] == {"F": Decimal(1)}
    assert [commodity for commodity, _, _ in unconfigured] == ["B"]


def test_rest_on_a_named_child_leaves_the_others_untargeted():
    [portfolio] = load(
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              classes:
                - asset-class: stocks
                  target: 100%
                  classes:
                    - {asset-class: "stocks:factors", target: 1/4}
                    - {asset-class: "stocks:world", target: rest}
        """,
        require_target_sum=True,
    ).portfolios
    assert portfolio.class_targets == {
        "stocks:factors": Decimal(25),
        "stocks:world": Decimal(75),
    }
    _members, unconfigured = bucket_commodities(
        {"J": Decimal(1)}, {"J": "stocks:japan"}, list(portfolio.class_targets)
    )
    assert [commodity for commodity, _, _ in unconfigured] == ["J"]


def test_flat_classes_are_a_tree_of_depth_one():
    portfolio = load(VALID).portfolios[0]
    assert [(n.node_id, d, n.is_leaf) for n, d in iter_nodes(portfolio.class_tree)] == [
        ("stocks", 0, True),
        ("bonds", 0, True),
    ]


def test_class_nodes_of_a_config_built_without_a_tree():
    portfolio = PortfolioConfig(
        name="p",
        accounts=[],
        class_targets={"stocks": Decimal(60), "bonds": Decimal(40)},
        class_bands={"bonds": Band(of_target=Decimal(10))},
    )
    nodes = portfolio.class_nodes()
    assert [(n.node_id, n.share, n.target_pct) for n in nodes] == [
        ("stocks", Fraction(3, 5), Decimal(60)),
        ("bonds", Fraction(2, 5), Decimal(40)),
    ]
    assert nodes[1].band == Band(of_target=Decimal(10))
    assert not PortfolioConfig(name="p", accounts=[]).class_nodes()


def test_subclass_sum_is_not_an_error_by_default():
    text = """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              classes:
                - asset-class: stocks
                  target: 100%
                  classes: [{asset-class: "stocks:world", target: 90%}]
    """
    [portfolio] = load(text).portfolios
    # the leaves fall short of the portfolio, which is how a report flags it
    assert target_sum(portfolio.class_targets) == (Decimal(90), False)


def test_rounded_percentages_sum_within_tolerance():
    [portfolio] = load(
        """\
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation:
              classes:
                - {asset-class: a, target: 33.33%}
                - {asset-class: b, target: 33.33%}
                - {asset-class: c, target: 33.33%}
        """,
        require_target_sum=True,
    ).portfolios
    assert sum(portfolio.class_targets.values()) == Decimal("99.99")


def test_fractional_bands():
    config = load(
        """\
        divergence-threshold: {of-portfolio: 1/20, of-target: 1/4}
        portfolios:
          - name: p1
            accounts: ["Assets:X"]
            allocation: {commodities: [{commodity: AAA, target: 100%}]}
        """
    )
    assert config.default_band == Band(Decimal(5), Decimal(25))


def test_resolve_node_thresholds_covers_inner_nodes():
    [portfolio] = load(NESTED).portfolios
    thresholds = resolve_node_thresholds(portfolio, DEFAULT_BAND)
    # stocks: its own of-portfolio 2 beats 25% of 60 = 15
    assert thresholds["stocks"] == Decimal(2)
    # not inherited: factors gets its own of-target over the portfolio's 5/25
    assert thresholds["stocks/stocks:factors"] == Decimal(2)  # 10% of 20
    assert thresholds["stocks/stocks:emerging"] == Decimal("1.25")  # 25% of 5
    assert thresholds["stocks/stocks"] == Decimal(5)  # min(5, 25% of 30)
    # a leaf gets the same threshold from either resolver
    leaves = resolve_item_thresholds(portfolio, "class", DEFAULT_BAND)
    assert leaves["stocks:factors"] == thresholds["stocks/stocks:factors"]
    assert leaves["stocks"] == thresholds["stocks/stocks"]
