"""Target asset allocation: configuration format and rebalancing arithmetic.

Deliberately self-contained (stdlib, beancount, PyYAML), to ease sharing among multiple
asset allocation tools.

The configuration file format::

    asset-class-key: asset-class  # optional; commodity metadata key holding the
                                  # (hierarchical, ':'-separated) asset class
    divergence-threshold:         # optional; the default divergence band. Can
      of-portfolio: 5%            # be overridden per portfolio and per target
      of-target: 25%              # (both below)
    portfolios:
      - name: My Portfolio
        accounts:                 # one or more account regexes
          - "^Assets:Broker:Investments:"
        divergence-threshold:     # optional; overrides the top-level one, for
          of-portfolio: 3%        # this portfolio only
        allocation:               # the target asset allocation, by...
          commodities:            # ... per-commodity target, summing to 100%
            - commodity: ETF_FOO
              target: 60%
              divergence-threshold:   # optional; overrides the portfolio's,
                of-target: 10%        # for this commodity only
            - commodity: ETF_BAR
              target: rest            # what the others leave: 40%
          classes:                # ... per-asset-class target, summing to 100%
            - asset-class: stocks
              target: 70%
              classes:            # optional; shares OF STOCKS, summing to 100%
                - asset-class: stocks:factors
                  target: 1/3     # = 70% * 1/3 of the portfolio
                - asset-class: stocks   # catch-all: every other stocks:* commodity
                  target: rest
            - asset-class: bonds
              target: 30%

Every target -- and both sides of a divergence band -- is written either as a percentage
(`25%`) or as a fraction (`1/4`); a bare number is refused, as `1` would read just as
well as 1% or as 100%. `rest` stands for what the other targets of its group leave, and
may be used once per group.

Asset classes form a TREE. A class may split itself further in its own `classes`, whose
targets are shares of that class (not of the portfolio) and sum to 100% among
themselves. A child is named by its full class path, under its parent; a child named
like its parent is a CATCH-ALL, holding the commodities of the parent that no sibling
claims. A class has a single place in the tree: it is not targeted twice, nor does it
sit outside a class that is split into sub-classes, whose figures would then miss it.
Commodities are bucketed into the leaves of the tree, by most specific match, and
only leaves are traded; `PortfolioConfig.class_targets` lists them with their absolute
targets, while `class_tree` keeps the whole tree for reporting. A flat list of classes is
simply a tree of depth one.

A divergence band caps how far a target may drift before it is flagged, from two sides:
`of-portfolio` in percentage points of the portfolio, `of-target` as a fraction of the
target itself. They combine with min(), so the band of a small sleeve is tight without
the large ones being held to the same absolute figure.

The two sides are resolved SEPARATELY and most-specific-first: the individual target's
own `divergence-threshold`, the portfolio's, the top-level one, and finally
DEFAULT_BAND.  A block that sets only one side keeps inheriting the other. Every band is
worked out against its own target, so the configuration states a rule, not a number.
Every node of the class tree has its own band, worked out against its own absolute
target; a band set on a class does not carry over to its children.

"""

# pylint: disable=too-many-lines

import math
import re
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from decimal import ROUND_HALF_EVEN
from decimal import Decimal
from fractions import Fraction
from typing import Any
from typing import Iterable
from typing import Iterator
from typing import NamedTuple
from typing import Optional

import yaml
from beancount.core.data import Commodity

__version__ = "2.0.0"

# how close to 100% a target allocation must sum (rounding tolerance)
SUM_TOLERANCE = Decimal("0.1")

# default commodity metadata key holding the (hierarchical) asset class
DEFAULT_ASSET_CLASS_KEY = "asset-class"

# target block name under a portfolio's 'allocation', per report kind
ALLOC_BLOCKS = {"commodity": "commodities", "class": "classes"}

# the per-entry key naming the item, per report kind
ITEM_KEYS = {"commodity": "commodity", "class": "asset-class"}

# the two sides of a divergence band, as named in the configuration file
BAND_KEYS = ("of-portfolio", "of-target")

# the target standing for what the other targets of its group leave
REST = "rest"

# the two ways of writing a share: a percentage, or a fraction of integers
_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)%")
_FRACTION_RE = re.compile(r"(\d+)/(\d+)")

# separates the class names along a node's path, in `ClassNode.node_id`
NODE_ID_SEP = "/"

# name given to a portfolio that does not state one, in reports and messages
UNNAMED = "<unnamed>"

# type aliases for the shapes that recur across the module
AmountMap = dict[str, Decimal]  # commodity/class -> amount or percentage
Members = dict[str, AmountMap]  # class -> its {commodity: value} holdings
Assignment = tuple[str, Decimal, Decimal]  # (commodity, value, trade amount)


class AssetAllocationError(ValueError):
    """One or more problems with an asset allocation configuration.

    Carries every message found rather than just the first, because a
    configuration is usually fixed in one pass and a tool reporting one typo at
    a time makes that needlessly slow. Consumers that can only show one thing
    take `errors[0]`; those that can, print them all.
    """

    def __init__(self, errors: "str | list[str]") -> None:
        self.errors = [errors] if isinstance(errors, str) else list(errors)
        super().__init__("; ".join(self.errors))


class Band(NamedTuple):
    """A divergence band, as two caps on how far a target may drift.

    `of_portfolio` is an absolute cap in percentage points of the portfolio; `of_target`
    a relative one, as a fraction of the target itself. They COMBINE WITH min():
    whichever is the smaller at a given target is the one that binds, so each is an
    independent upper bound on the band. An unset (None) side imposes no cap of its own.

    """

    of_portfolio: Optional[Decimal] = None  # percentage points of the portfolio
    of_target: Optional[Decimal] = None  # per cent of the target

    def merge(self, outer: "Band") -> "Band":
        """Return this band's set sides laid over `outer`'s, side by side.

        Merging rather than replacing is what lets one target tighten only its relative
        side while still inheriting the absolute cap from above.

        """
        return Band(
            self.of_portfolio if self.of_portfolio is not None else outer.of_portfolio,
            self.of_target if self.of_target is not None else outer.of_target,
        )

    def _check_set(self) -> None:
        """Guard the invariant that at least one side of the band is set.

        Callers reach a band through `resolve_band`, which merges it against
        DEFAULT_BAND, and the parser rejects a configured band with neither side set; so
        an all-unset one here is a programming error, not a user's. Refusing it beats
        treating it as "no cap at all", which is the one answer that would let a target
        drift unwatched in silence.

        """
        if self.of_portfolio is None and self.of_target is None:
            raise AssetAllocationError("divergence band has neither side set.")

    def width(self, target_pct: Decimal) -> Decimal:
        """The band this works out to, in percentage points, at `target_pct`."""
        self._check_set()
        caps = []
        if self.of_portfolio is not None:
            caps.append(self.of_portfolio)
        if self.of_target is not None:
            caps.append(self.of_target * target_pct / 100)
        return min(caps)

    def describe(self) -> str:
        """Spell the band out as the rule it is, for a report header."""
        self._check_set()
        caps = [
            f"{cap}% of {denominator}"
            for cap, denominator in (
                (self.of_portfolio, "portfolio"),
                (self.of_target, "target"),
            )
            if cap is not None
        ]
        return f"min({', '.join(caps)})" if len(caps) > 1 else caps[0]


# Larry Swedroe's 5/25 rule: rebalance when a holding drifts by more than an absolute 5
# percentage points or 25% of its own target, "whichever is less" -- Think, Act, and
# Invest Like Warren Buffett, ISBN 978-0-07-180995-5, quoted at
# https://awealthofcommonsense.com/2014/03/larry-swedroe-525-rebalancing-rule/
DEFAULT_BAND = Band(of_portfolio=Decimal(5), of_target=Decimal(25))


@dataclass(frozen=True)
class ClassNode:
    """One asset class of a portfolio's class tree.

    `share` is the target as written, a share of the parent (of the portfolio, for a
    root); `target_pct` the resulting absolute target, in percent of the portfolio.
    A node without children is a leaf: leaves are what commodities are bucketed into
    and what gets traded, while inner nodes only aggregate them for reporting.

    """

    asset_class: str
    # unique within the tree, unlike `asset_class`: a catch-all is named like its parent
    node_id: str
    share: Fraction
    target_pct: Decimal
    # the node's own band, all-unset when it states none; never inherited by children
    band: Band = Band()
    # named like its parent, so holding what no sibling claims
    catch_all: bool = False
    children: tuple["ClassNode", ...] = ()

    @property
    def is_leaf(self) -> bool:
        return not self.children

    def leaves(self) -> Iterator["ClassNode"]:
        """The leaves under this node (the node itself, for a leaf), in order."""
        if self.is_leaf:
            yield self
            return
        for child in self.children:
            yield from child.leaves()

    def value(self, class_values: "AmountMap") -> Decimal:
        """Sum `class_values` (leaf asset class -> amount) over this node's leaves."""
        return sum(
            (class_values.get(leaf.asset_class, Decimal(0)) for leaf in self.leaves()),
            Decimal(0),
        )


def iter_nodes(
    nodes: Iterable[ClassNode], depth: int = 0
) -> Iterator[tuple[ClassNode, int]]:
    """Walk a class tree in pre-order, yielding ``(node, depth)``; roots are depth 0."""
    for node in nodes:
        yield node, depth
        yield from iter_nodes(node.children, depth + 1)


@dataclass(frozen=True)
class PortfolioConfig:  # pylint: disable=too-many-instance-attributes
    """One portfolio's target asset allocation, parsed and validated.

    A portfolio may define per-commodity targets, per-asset-class targets, or both; each
    block (when present) should sum to 100%, which `target_sum` reports on and each
    consumer acts on in its own way.

    """

    name: str
    # account regexes (OR-combined), matched unanchored like Beanquery's `~`
    accounts: list[str]
    # commodity -> target allocation in percent (insertion-ordered)
    commodity_targets: AmountMap = field(default_factory=dict)
    # LEAF asset class -> absolute target allocation in percent (in tree order): the
    # disjoint buckets commodities fall into, whatever the depth of the class tree
    class_targets: AmountMap = field(default_factory=dict)
    # the portfolio's own band, laid over the file-level one; sides it leaves unset are
    # inherited, so an all-unset band changes nothing
    divergence_band: Band = Band()
    # own bands of individual commodity targets, laid over the portfolio's the same way;
    # commodities absent from it inherit it whole
    commodity_bands: dict[str, Band] = field(default_factory=dict)
    # likewise for individual LEAF asset-class targets; inner nodes keep theirs in the
    # tree
    class_bands: dict[str, Band] = field(default_factory=dict)
    # the whole class tree, as configured; empty when built without one (see
    # `class_nodes`)
    class_tree: tuple[ClassNode, ...] = ()

    def class_nodes(self) -> tuple[ClassNode, ...]:
        """The roots of the class tree.

        A config built by hand, with `class_targets` but no `class_tree`, reads as the
        flat tree those targets make: one root leaf per class.

        """
        if self.class_tree or not self.class_targets:
            return self.class_tree
        return tuple(
            ClassNode(
                asset_class=asset_class,
                node_id=asset_class,
                share=Fraction(target_pct) / 100,
                target_pct=target_pct,
                band=self.class_bands.get(asset_class, Band()),
            )
            for asset_class, target_pct in self.class_targets.items()
        )

    def targets(self, kind: str) -> AmountMap:
        """The target percentages of report `kind` ('commodity' or 'class')."""
        return self.commodity_targets if kind == "commodity" else self.class_targets

    def bands(self, kind: str) -> dict[str, Band]:
        """The per-target band overrides of report `kind`."""
        return self.commodity_bands if kind == "commodity" else self.class_bands


@dataclass(frozen=True)
class LoadedConfig:
    """A whole configuration file, parsed and validated."""

    portfolios: list[PortfolioConfig]
    # commodity metadata key holding the (hierarchical, ':'-separated) asset class
    asset_class_key: str
    # the file-level divergence band, all-unset when the file states none
    default_band: Band


def parse_share(value: Any) -> Fraction:
    """Parse a share, written as a percentage ('25%') or a fraction ('1/4'), exactly.

    Nothing else is accepted: not a bare number, which YAML hands over as an int or a
    float and which would read just as well as 1% or as 100%; not '1/3%', nor a fraction
    of non-integers. Surrounding whitespace is allowed. Range checks are left to the
    caller, which knows what the share is of.

    Raise ValueError, with a message telling how to write the value instead.

    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if math.isfinite(value):  # a number all right, but missing its unit
            if 0 < value < 1:
                # most likely a share of the whole written as a decimal: 0.25 for 25%
                pct = f"{(Decimal(repr(value)) * 100).normalize():f}"
                raise ValueError(
                    f"it has no unit; write '{pct}%' if it is a share of the whole, "
                    f"or '{value}%' if it is a percentage"
                )
            raise ValueError(
                f"it has no unit; write '{value}%' or a fraction such as '1/4'"
            )
    if isinstance(value, str):
        text = value.strip()
        if match := _PERCENT_RE.fullmatch(text):
            return Fraction(match.group(1)) / 100
        if match := _FRACTION_RE.fullmatch(text):
            numerator, denominator = int(match.group(1)), int(match.group(2))
            if denominator == 0:
                raise ValueError("its denominator is zero")
            return Fraction(numerator, denominator)
    raise ValueError("write a percentage such as '25%' or a fraction such as '1/4'")


def to_pct(share: Fraction) -> Decimal:
    """Turn an exact share into a percentage, as the Decimal used downstream."""
    return Decimal(share.numerator * 100) / Decimal(share.denominator)


def fmt_share(share: Fraction) -> str:
    """Format a share as a percentage for a message: exact when it can be, else ~2dp."""
    pct = share * 100
    denominator = pct.denominator
    for factor in (2, 5):
        while denominator % factor == 0:
            denominator //= factor
    if denominator == 1:  # a terminating decimal: spell it out in full
        return f"{to_pct(share).normalize():f}%"
    return f"~{to_pct(share):.2f}%"


def parse_pct(value: Any) -> Decimal:
    """Parse a share, as `parse_share` does, into a percentage: '1/4' -> 25."""
    return to_pct(parse_share(value))


def quantize(amount: Decimal) -> Decimal:
    """Round a currency amount to cents (banker's rounding)."""
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)


def target_sum(targets: AmountMap) -> tuple[Decimal, bool]:
    """Return ``(total, ok)`` for a target block, `ok` within SUM_TOLERANCE.

    Deliberately not part of validation: a block that does not sum to 100% is an error
    to a tool that must refuse to act on it, but merely something to flag to one that
    renders a report either way.

    """
    total = sum(targets.values(), Decimal(0))
    return total, abs(total - Decimal(100)) <= SUM_TOLERANCE


def _band_keys() -> str:
    return " and/or ".join(f"'{key}'" for key in BAND_KEYS)


def parse_band(value: Any) -> Band:
    """Parse and range-check a 'divergence-threshold' setting into a `Band`.

    The setting is a mapping of one or both of 'of-portfolio' and 'of-target'; a bare
    percentage is rejected, as it would silently mean "cap the absolute side and keep
    inheriting the relative one", which is not how a lone number reads. Raise
    `AssetAllocationError`, with a message the caller prefixes with the setting's
    location, on anything unparseable or out of range.

    """
    if not isinstance(value, dict):
        raise AssetAllocationError(
            f"divergence-threshold must be a mapping of {_band_keys()}, not '{value}'."
        )
    unknown = sorted(set(value) - set(BAND_KEYS))
    if unknown:
        raise AssetAllocationError(
            "unknown divergence-threshold key(s) "
            + ", ".join(f"'{key}'" for key in unknown)
            + f"; expected {_band_keys()}."
        )

    caps: dict[str, Optional[Decimal]] = {}
    for key in BAND_KEYS:
        if value.get(key) is None:
            caps[key] = None
            continue
        try:
            cap = parse_pct(value[key])
        except (ArithmeticError, ValueError) as ex:
            raise AssetAllocationError(
                f"invalid divergence-threshold {key} '{value[key]}': {ex}."
            ) from ex
        if not Decimal(0) <= cap <= Decimal(100):
            raise AssetAllocationError(
                f"divergence-threshold {key} {cap}% is out of range [0, 100]."
            )
        caps[key] = cap

    # An empty mapping, or one whose only side was written without a value
    # ("of-portfolio:" and nothing after it), states no cap at all. It would merge away
    # to pure inheritance -- the setting silently doing nothing, which is the failure
    # this whole shape exists to prevent.
    if all(cap is None for cap in caps.values()):
        raise AssetAllocationError(
            f"empty divergence-threshold; set {_band_keys()} to a percentage."
        )
    return Band(caps["of-portfolio"], caps["of-target"])


def own_band(block: dict) -> Band:
    """Return a config block's own divergence band, all-unset when it has none.

    Works for any block that may carry the setting: the file itself, a portfolio, or a
    single commodity/class entry of its target allocation. An all-unset band merges away
    to nothing, so callers need no special case for the common absence.

    Absent is fine; present but empty is not. 'divergence-threshold:' with nothing after
    it reads as an intent to set one, and inheriting silently would be the same failure
    `parse_band` rejects an empty mapping for.

    """
    if "divergence-threshold" not in block:
        return Band()
    value = block["divergence-threshold"]
    if value is None:
        raise AssetAllocationError(
            f"empty divergence-threshold; set {_band_keys()} to a percentage."
        )
    return parse_band(value)


def resolve_band(portfolio: PortfolioConfig, default_band: Band) -> Band:
    """Resolve the divergence band applying to one portfolio.

    Precedence, most specific first: the portfolio's own band, the file-level one, and
    finally DEFAULT_BAND — resolved SIDE BY SIDE, so a portfolio that sets only one of
    them keeps inheriting the other. Individual targets can tighten or loosen this in
    turn, see `resolve_item_thresholds`.

    """
    return portfolio.divergence_band.merge(default_band).merge(DEFAULT_BAND)


def resolve_item_thresholds(
    portfolio: PortfolioConfig, kind: str, fallback: Band
) -> AmountMap:
    """Map each target of report `kind` to the divergence threshold it uses.

    This is where a band becomes a number: each target's own band is laid over the
    portfolio-level `fallback` (itself already resolved by `resolve_band`) and then
    worked out against that target's own percentage, so a target and its band cannot
    fall out of step. Everything downstream sees plain percentage points.

    """
    bands = portfolio.bands(kind)
    return {
        item: bands.get(item, Band()).merge(fallback).width(target_pct)
        for item, target_pct in portfolio.targets(kind).items()
    }


def resolve_node_thresholds(portfolio: PortfolioConfig, fallback: Band) -> AmountMap:
    """Map each node of the class tree, by `node_id`, to its divergence threshold.

    The tree counterpart of `resolve_item_thresholds`, covering the inner nodes too:
    each node's own band laid over `fallback` and worked out against the node's own
    absolute target. A leaf gets the same threshold from either.

    """
    return {
        node.node_id: node.band.merge(fallback).width(node.target_pct)
        for node, _depth in iter_nodes(portfolio.class_nodes())
    }


def _alloc_entries(portfolio: dict, kind: str) -> Any:
    """Return a raw portfolio's target list for `kind`, as written in the file.

    Returns whatever the file holds, list or not; validation is what turns a wrong shape
    into a message. An absent 'allocation' yields an empty list.

    """
    allocation = portfolio.get("allocation")
    if not isinstance(allocation, dict):
        return []
    return allocation.get(ALLOC_BLOCKS[kind]) or []


class _GroupEntry(NamedTuple):
    """One validated entry of a target group: the item, its share and its own band."""

    item: str
    share: Fraction
    band: Band
    # the raw entry, for the caller to read what is specific to its kind (sub-classes)
    raw: dict


def _validate_group(
    name: str, entries: Any, kind: str, require_sum: bool, parent: Optional[str] = None
) -> tuple[list[_GroupEntry], list[_GroupEntry], list[str]]:
    """Validate one group of sibling targets, returning ``(entries, invalid, errors)``.

    A group is a whole `commodities` block, or the classes at one level of the class
    tree: the top level, or the sub-classes of `parent`. Their shares are of the whole
    the group splits (the portfolio, or `parent`), so they must sum to 100%; `rest`
    stands for what the others leave. The returned shares are exact, `rest` resolved.

    `kind` selects the per-entry key naming the item ('commodity' or 'asset-class') and
    the word used in messages. Every problem is collected rather than raised, so one
    pass over a file reports all of them.

    `require_sum` turns a group that does not sum to 100% into one more error, for
    callers that must refuse to act on it; see `target_sum`.

    `invalid` holds the entries that name their item but whose target is unusable
    (missing, malformed, or a second 'rest'), with a zero share: they are left out
    of `entries`, but a caller can still look into them, e.g. to check sub-classes.

    """
    item_key = ITEM_KEYS[kind]
    label = kind
    allowed = {item_key, "target", "divergence-threshold"}
    if kind == "class":
        allowed.add(ALLOC_BLOCKS["class"])
    group = f" under '{parent}'" if parent is not None else ""
    parsed: list[_GroupEntry] = []
    invalid: list[_GroupEntry] = []
    seen: set[str] = set()
    errors: list[str] = []
    # summed over every entry parsed rather than over unique items, so that a
    # duplicated item is counted as many times as it is written
    total = Fraction(0)
    rest_index: Optional[int] = None  # where in `parsed` the 'rest' entry is
    unparsed = False  # whether some target could not be parsed, so 'rest' cannot be

    for i, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            errors.append(f"portfolio '{name}': {label} #{i} is not a mapping.")
            unparsed = True
            continue
        if item_key not in entry:
            errors.append(f"portfolio '{name}': {label} #{i} is missing '{item_key}'.")
            unparsed = True
            continue
        item = entry[item_key]
        if not isinstance(item, str):
            errors.append(
                f"portfolio '{name}': {label} #{i} has a non-string "
                f"'{item_key}': '{item}'. Quote it."
            )
            unparsed = True
            continue

        if item in seen:
            errors.append(f"portfolio '{name}': duplicate {label} '{item}'.")
        seen.add(item)

        try:
            band = own_band(entry)
        except AssetAllocationError as exc:
            errors.append(f"portfolio '{name}': {label} '{item}': {exc.errors[0]}")
            band = Band()

        unknown = sorted(set(entry) - allowed)
        if unknown:
            errors.append(
                f"portfolio '{name}': {label} '{item}' has unknown key(s): "
                + ", ".join(f"'{key}'" for key in unknown)
                + "."
            )

        if "target" not in entry:
            errors.append(f"portfolio '{name}': {label} '{item}' is missing 'target'.")
            invalid.append(_GroupEntry(item, Fraction(0), band, entry))
            unparsed = True
            continue
        target = entry["target"]
        if isinstance(target, str) and target.strip() == REST:
            if rest_index is not None:
                errors.append(
                    f"portfolio '{name}': {label} '{item}': 'rest' is already the "
                    f"target of {label} '{parsed[rest_index].item}'{group}; "
                    "use it once per group."
                )
                invalid.append(_GroupEntry(item, Fraction(0), band, entry))
                unparsed = True
                continue
            rest_index = len(parsed)
            parsed.append(_GroupEntry(item, Fraction(0), band, entry))
            continue
        try:
            share = parse_share(target)
        except ValueError as exc:
            problem = str(exc)
            if isinstance(target, str) and target.strip().lower() == REST:
                problem = f"write it '{REST}', in lower case"
            errors.append(
                f"portfolio '{name}': {label} '{item}' has an invalid target "
                f"'{target}': {problem}."
            )
            invalid.append(_GroupEntry(item, Fraction(0), band, entry))
            unparsed = True
            continue
        if not 0 <= share <= 1:
            errors.append(
                f"portfolio '{name}': {label} '{item}' target '{target.strip()}' "
                "is out of range [0%, 100%]."
            )
        parsed.append(_GroupEntry(item, share, band, entry))
        total += share

    if rest_index is not None and not unparsed:
        rest = 1 - total
        if rest < 0:
            errors.append(
                f"portfolio '{name}': {label} '{parsed[rest_index].item}' has target "
                f"'rest', but the other {label} targets{group} already sum to "
                f"{fmt_share(total)}."
            )
        else:
            parsed[rest_index] = parsed[rest_index]._replace(share=rest)
            total = Fraction(1)

    # 'rest' always makes the group whole, unless it could not be worked out: then the
    # reason is already reported, and a sum computed without it would only add noise
    if require_sum and rest_index is None and abs(total * 100 - 100) > SUM_TOLERANCE:
        errors.append(
            f"portfolio '{name}': {label} target allocation{group} sums to "
            f"{fmt_share(total)}, expected 100%."
        )

    return parsed, invalid, errors


def _validate_commodities(
    name: str, entries: Any, require_sum: bool
) -> tuple[AmountMap, dict[str, Band], list[str]]:
    """Validate a `commodities` block, returning ``(targets, bands, errors)``."""
    parsed, _, errors = _validate_group(name, entries, "commodity", require_sum)
    targets = {entry.item: to_pct(entry.share) for entry in parsed}
    bands = {entry.item: entry.band for entry in parsed if entry.band != Band()}
    return targets, bands, errors


def _validate_class_tree(
    name: str,
    entries: Any,
    require_sum: bool,
    errors: list[str],
    parent: Optional[ClassNode] = None,
    parent_share: Fraction = Fraction(1),
) -> tuple[ClassNode, ...]:
    """Validate a `classes` block, recursively, into the nodes of one tree level.

    `parent` is the node whose sub-classes `entries` are (None at the top level) and
    `parent_share` its exact share of the portfolio, which the children's shares
    multiply. Problems are appended to `errors`. How classes sit in the tree as a whole
    is checked once the tree is built, by `_check_class_placement`.

    An entry whose own target is unusable gives no node, but its sub-classes are still
    validated, so that one pass reports their problems too.

    """
    parent_class = parent.asset_class if parent is not None else None
    parsed, invalid, group_errors = _validate_group(
        name, entries, "class", require_sum, parent_class
    )
    errors.extend(group_errors)
    sub_key = ALLOC_BLOCKS["class"]
    valid_ids = {id(entry) for entry in parsed}

    nodes = []
    for entry in parsed + invalid:
        item = entry.item
        node_id = item if parent is None else parent.node_id + NODE_ID_SEP + item
        catch_all = item == parent_class
        if parent_class is not None and not (
            catch_all or item.startswith(parent_class + ":")
        ):
            errors.append(
                f"portfolio '{name}': class '{item}' is not under its parent "
                f"'{parent_class}'; name it '{parent_class}:...', or '{parent_class}' "
                "for a catch-all."
            )
        share = parent_share * entry.share
        node = ClassNode(
            asset_class=item,
            node_id=node_id,
            share=entry.share,
            target_pct=to_pct(share),
            band=entry.band,
            catch_all=catch_all,
        )

        children: tuple[ClassNode, ...] = ()
        if sub_key in entry.raw:
            sub_entries = entry.raw[sub_key]
            if catch_all:
                errors.append(
                    f"portfolio '{name}': class '{item}' is the catch-all of its "
                    f"parent, so it cannot have '{sub_key}' of its own."
                )
            elif not sub_entries:
                errors.append(
                    f"portfolio '{name}': class '{item}' has empty '{sub_key}'."
                )
            elif not isinstance(sub_entries, list):
                errors.append(
                    f"portfolio '{name}': class '{item}': '{sub_key}' is not a list."
                )
            else:
                children = _validate_class_tree(
                    name, sub_entries, require_sum, errors, node, share
                )

        if id(entry) in valid_ids:
            nodes.append(replace(node, children=children) if children else node)
    return tuple(nodes)


def _check_class_placement(
    name: str, roots: tuple[ClassNode, ...], errors: list[str]
) -> None:
    """Check that every class has one place in the class tree, appending to `errors`.

    A class must not be targeted twice: by a leaf and an inner node alike, it would be
    two buckets, or two splits, of the same commodities. The only class written twice
    is a split class and its catch-all child. Duplicates among siblings are reported by
    the group already.

    Nor may a class lie outside a class that is split into sub-classes, e.g. a
    top-level 'stocks:a' next to a 'stocks' with sub-classes: its commodities would not
    count towards 'stocks', whose figures would then be wrong.

    """
    nodes = [node for node, _ in iter_nodes(roots)]
    parent_of: dict[int, Optional[ClassNode]] = {id(node): None for node in roots}
    for node in nodes:
        for child in node.children:
            parent_of[id(child)] = node

    first: dict[str, ClassNode] = {}
    twice: set[str] = set()
    for node in nodes:
        item = node.asset_class
        other = first.setdefault(item, node)
        if other is node or item in twice:
            continue
        parent = parent_of[id(node)]
        if parent is parent_of[id(other)] or (node.catch_all and parent is other):
            continue
        twice.add(item)
        errors.append(
            f"portfolio '{name}': class '{item}' is targeted twice in the class tree."
        )

    outside: set[int] = set()
    for group in nodes:
        if not group.children or group.asset_class in twice:  # reported already
            continue
        inside = {id(node) for node, _ in iter_nodes(group.children)}
        prefix = group.asset_class + ":"
        for node in nodes:
            if (
                node.asset_class.startswith(prefix)
                and id(node) not in inside
                and id(node) not in outside
                and node.asset_class not in twice  # reported already
            ):
                outside.add(id(node))
                errors.append(
                    f"portfolio '{name}': class '{node.asset_class}' is outside class "
                    f"'{group.asset_class}', which is split into sub-classes; move it "
                    f"under '{group.asset_class}'."
                )


def _validate_accounts(name: str, accounts: Any, errors: list[str]) -> list[str]:
    """Validate a portfolio's `accounts`, appending to `errors`.

    The shape is checked, not just the presence. A bare string would be list()-ed into
    one regex per character, each matched unanchored, quietly selecting most of the
    ledger; an account written without quotes but ending in a colon parses as a mapping,
    which is the foot-gun the documentation warns about. Caught here, both get a message
    instead of a wrong report or a TypeError out of `re.compile`.

    Return the accounts to use, empty when they cannot be trusted.

    """
    if not accounts:
        errors.append(f"portfolio '{name}': no 'accounts' defined.")
        return []
    if not isinstance(accounts, list):
        errors.append(f"portfolio '{name}': 'accounts' is not a list.")
        return []
    bad = [
        f"portfolio '{name}': account #{i} is not a string: '{account}'."
        " Quote patterns ending in a colon."
        for i, account in enumerate(accounts, start=1)
        if not isinstance(account, str)
    ]
    errors.extend(bad)
    return [] if bad else list(accounts)


def _validate_portfolio(
    portfolio: Any, index: int, require_sum: bool
) -> tuple[Optional[PortfolioConfig], list[str]]:
    """Validate one raw portfolio, returning ``(config, errors)``.

    `index` is its 1-based position in the file, used to point at one that has no name
    to be called by. `config` is None when the portfolio is too broken to build one;
    `errors` is empty exactly when it is not.

    """
    if not isinstance(portfolio, dict):
        return None, [f"portfolio #{index} is not a mapping."]

    errors: list[str] = []

    name = portfolio.get("name")
    if name is not None and not isinstance(name, str):
        errors.append(f"portfolio #{index}: non-string 'name': '{name}'. Quote it.")
        name = UNNAMED
    elif not name or not name.strip():
        errors.append(f"portfolio #{index}: no 'name' defined.")
        name = UNNAMED

    accounts = _validate_accounts(name, portfolio.get("accounts"), errors)

    try:
        band = own_band(portfolio)
    except AssetAllocationError as exc:
        errors.append(f"portfolio '{name}': {exc.errors[0]}")
        band = Band()

    legacy = [key for key in ALLOC_BLOCKS.values() if portfolio.get(key)]
    if legacy:
        errors.append(
            f"portfolio '{name}': "
            + " and ".join(f"'{key}'" for key in legacy)
            + " must be nested under an 'allocation:' key."
        )

    known = {"name", "accounts", "divergence-threshold", "allocation"}
    unknown = sorted(set(portfolio) - known - set(ALLOC_BLOCKS.values()))
    if unknown:
        errors.append(
            f"portfolio '{name}': unknown key(s): "
            + ", ".join(f"'{key}'" for key in unknown)
            + "."
        )

    allocation = portfolio.get("allocation")
    if allocation is None:
        if not legacy:
            errors.append(f"portfolio '{name}': no 'allocation' defined.")
        return None, errors
    if not isinstance(allocation, dict):
        errors.append(f"portfolio '{name}': 'allocation' is not a mapping.")
        return None, errors
    unknown = sorted(set(allocation) - set(ALLOC_BLOCKS.values()))
    if unknown:
        errors.append(
            f"portfolio '{name}': allocation has unknown key(s): "
            + ", ".join(f"'{key}'" for key in unknown)
            + "."
        )

    commodities = _alloc_entries(portfolio, "commodity")
    classes = _alloc_entries(portfolio, "class")
    if not commodities and not classes:
        errors.append(
            f"portfolio '{name}': allocation defines no 'commodities' or 'classes'."
        )
        return None, errors

    # each block is validated only when present: an absent one is not an empty
    # allocation that fails to sum to 100%, it is simply not configured
    commodity_targets: AmountMap = {}
    commodity_bands: dict[str, Band] = {}
    class_targets: AmountMap = {}
    class_bands: dict[str, Band] = {}
    class_tree: tuple[ClassNode, ...] = ()
    if commodities:
        commodity_targets, commodity_bands, block_errors = _validate_commodities(
            name, commodities, require_sum
        )
        errors.extend(block_errors)
    if classes:
        class_tree = _validate_class_tree(name, classes, require_sum, errors)
        _check_class_placement(name, class_tree, errors)
        # the leaves are the buckets: the flat view every consumer trades on
        for node, _depth in iter_nodes(class_tree):
            if node.is_leaf:
                class_targets[node.asset_class] = node.target_pct
                if node.band != Band():
                    class_bands[node.asset_class] = node.band
    if errors:
        return None, errors

    return (
        PortfolioConfig(
            name=name,
            accounts=list(accounts),
            commodity_targets=commodity_targets,
            class_targets=class_targets,
            divergence_band=band,
            commodity_bands=commodity_bands,
            class_bands=class_bands,
            class_tree=class_tree,
        ),
        [],
    )


def parse_config(raw: Any, require_target_sum: bool = False) -> LoadedConfig:
    """Parse and validate a whole configuration, already loaded from YAML.

    Every portfolio is validated eagerly, so a typo anywhere in the file is reported
    even by a caller that goes on to use only one of them. Raise `AssetAllocationError`
    carrying every message found.

    `require_target_sum` makes a target block that does not sum to 100% an error rather
    than something for the caller to flag; see `target_sum`.

    """
    if not isinstance(raw, dict) or "portfolios" not in raw:
        raise AssetAllocationError("missing top-level 'portfolios' key.")

    portfolios = raw["portfolios"]
    if not portfolios:
        raise AssetAllocationError("no portfolios defined.")
    if not isinstance(portfolios, list):
        raise AssetAllocationError("'portfolios' must be a list of portfolios.")

    # reject duplicate names
    names = [
        p["name"]
        for p in portfolios
        if isinstance(p, dict) and isinstance(p.get("name"), str)
    ]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise AssetAllocationError("duplicate portfolio name(s): " + ", ".join(dupes))

    errors: list[str] = []

    # reject unknown keys
    unknown = sorted(
        set(raw) - {"portfolios", "asset-class-key", "divergence-threshold"}
    )
    if unknown:
        errors.append(
            "unknown top-level key(s): "
            + ", ".join(f"'{key}'" for key in unknown)
            + "."
        )

    try:
        default_band = own_band(raw)
    except AssetAllocationError as exc:
        errors.extend(exc.errors)
        default_band = Band()  # unused: `errors` is non-empty, so this raises below

    parsed: list[PortfolioConfig] = []
    for index, portfolio in enumerate(portfolios, start=1):
        config, portfolio_errors = _validate_portfolio(
            portfolio, index, require_target_sum
        )
        errors.extend(portfolio_errors)
        if config is not None:
            parsed.append(config)
    if errors:
        raise AssetAllocationError(errors)

    return LoadedConfig(
        portfolios=parsed,
        # `or` rather than a default: 'asset-class-key:' with nothing after it parses as
        # None, and looking metadata up under None would silently leave every commodity
        # without an asset class, emptying the whole class report
        asset_class_key=raw.get("asset-class-key") or DEFAULT_ASSET_CLASS_KEY,
        default_band=default_band,
    )


def load_config(path: Any, require_target_sum: bool = False) -> LoadedConfig:
    """Load, parse and validate a configuration file.

    Raise `AssetAllocationError` on an unreadable or unparseable file, or on any problem
    `parse_config` finds.

    """
    try:
        with open(path, encoding="utf-8") as f:
            raw = yaml.safe_load(f)
    except OSError as ex:
        raise AssetAllocationError(
            f"cannot read asset allocation configuration file {path}: {ex}"
        ) from ex
    except yaml.YAMLError as ex:
        raise AssetAllocationError(
            f"cannot parse asset allocation configuration file {path}: {ex}"
        ) from ex
    return parse_config(raw, require_target_sum)


def commodity_asset_classes(entries: Iterable[Any], key: str) -> dict[str, str]:
    """Map commodity -> its asset-class metadata value.

    Built from the ledger's Commodity directives, reading metadata key `key`.
    Commodities without that metadata are omitted.

    """
    classes: dict[str, str] = {}
    for entry in entries:
        if isinstance(entry, Commodity):
            value = entry.meta.get(key)
            if value is not None:
                classes[entry.currency] = str(value)
    return classes


def match_class(asset_class: str, targets: Iterable[str]) -> Optional[str]:
    """Return the most-specific configured target matching `asset_class`.

    A target ``T`` matches if ``asset_class == T`` or ``asset_class`` starts with ``T +
    ':'`` (asset classes are hierarchical, ':'-separated). Among all matching targets
    the longest (most specific) one wins. Return None if none matches.

    """
    best = None
    for target in targets:
        if asset_class == target or asset_class.startswith(target + ":"):
            if best is None or len(target) > len(best):
                best = target
    return best


def bucket_commodities(
    values: AmountMap, asset_classes: dict[str, str], class_names: list[str]
) -> tuple[Members, list[tuple[str, Decimal, str]]]:
    """Group held commodities into their most-specific configured asset class.

    Return ``(members, unconfigured)`` where `members` maps each class in `class_names`
    to its ``{commodity: value}`` holdings, and `unconfigured` is a list of
    ``(commodity, value, reason)`` for held commodities that could not be bucketed (no
    asset-class metadata, or a class that is not targeted).  Callers format their own
    warning around each `reason`.

    """
    members: Members = {t: {} for t in class_names}
    unconfigured: list[tuple[str, Decimal, str]] = []
    for commodity, value in values.items():
        asset_class = asset_classes.get(commodity)
        if asset_class is None:
            unconfigured.append((commodity, value, "has no asset-class metadata"))
            continue
        bucket = match_class(asset_class, class_names)
        if bucket is None:
            unconfigured.append(
                (commodity, value, f"asset class '{asset_class}' is not targeted")
            )
            continue
        members[bucket][commodity] = value
    return members, unconfigured


def compile_account_patterns(accounts: list[str]) -> list[re.Pattern]:
    """Compile a portfolio's account regexes, reporting the offending one.

    Matched unanchored, like Beanquery's `~` operator.
    """
    patterns = []
    for account in accounts:
        try:
            patterns.append(re.compile(account))
        except re.error as ex:
            raise AssetAllocationError(
                f"invalid account pattern '{account}': {ex}"
            ) from ex
    return patterns


def apply_residual(
    assignments: list[Assignment], target_total: Decimal
) -> list[Assignment]:
    """Nudge the first assignment so the (cent-rounded) amounts sum exactly.

    Public because splitting a total into rounded parts is needed by any caller building
    trades, not only by the two strategies below.

    `assignments` is a list of ``(commodity, value, amount)`` ordered with the largest
    trade first; the rounding residual against `target_total` is added to that first
    trade.

    """
    if not assignments:
        return assignments
    residual = quantize(target_total) - sum((a for _, _, a in assignments), Decimal(0))
    commodity, value, amount = assignments[0]
    assignments[0] = (commodity, value, amount + residual)
    return assignments


def proportional_split(
    dev_value: Decimal, members: AmountMap, cur_value: Decimal
) -> list[Assignment]:
    """Split a class gap across all members proportional to current value.

    Return a list of ``(commodity, value, amount)`` (largest value first) whose amounts
    sum exactly to `dev_value` (rounded to cents). Each amount carries the sign of
    `dev_value` (positive => sell, negative => buy).

    """
    members_sorted = sorted(members.items(), key=lambda kv: kv[1], reverse=True)
    assignments = [
        (commodity, value, quantize(dev_value * value / cur_value))
        for commodity, value in members_sorted
    ]
    return apply_residual(assignments, dev_value)


def minimal_split(
    dev_value: Decimal,
    members: AmountMap,
    commodity_targets: AmountMap,
    total_value: Decimal,
    thresholds: AmountMap,
    max_trades: Optional[int] = None,
) -> tuple[list[Assignment], Decimal]:
    """Close a class gap using the fewest commodities.

    Greedily allocate ``abs(dev_value)`` to the members with the most tradeable
    *capacity* first; each member's capacity is bounded so the trade does not push its
    own allocation beyond ±threshold of its commodity target (when `commodity_targets`
    lists it; otherwise unbounded). Each commodity's own threshold is looked up in
    `thresholds`, which must therefore cover every commodity `commodity_targets` has a
    target for. Selling is bounded below by ``(target - threshold)`` of the portfolio,
    buying above by ``(target + threshold)``. When `max_trades` is given, at most that
    many commodities are used (the highest-capacity ones), which may increase the
    reported shortfall.

    Return ``(assignments, shortfall)`` where `assignments` is a list of ``(commodity,
    value, amount)`` for the traded commodities only (amounts signed like `dev_value`,
    summing to the covered amount), and `shortfall` is the amount left uncovered when
    capacities cannot reach the full gap.

    """
    selling = dev_value > 0
    gap = abs(dev_value)

    capacities = []
    for commodity, value in members.items():
        target_pct = commodity_targets.get(commodity)
        if selling:
            if target_pct is None:
                floor = Decimal(0)
            else:
                band = (target_pct - thresholds[commodity]) / 100
                floor = max(Decimal(0), band * total_value)
            cap = min(max(value - floor, Decimal(0)), value)
        else:
            if target_pct is None:
                cap = Decimal("Infinity")
            else:
                ceil = (target_pct + thresholds[commodity]) / 100 * total_value
                cap = max(ceil - value, Decimal(0))
        if cap > 0:
            capacities.append((commodity, value, cap))

    # most capacity first => fewest commodities; deterministic tie-breaks
    capacities.sort(key=lambda cvc: (cvc[2], cvc[1], cvc[0]), reverse=True)
    if max_trades is not None:
        capacities = capacities[:max_trades]

    assignments = []
    remaining = gap
    sign = Decimal(1) if selling else Decimal(-1)
    for commodity, value, cap in capacities:
        if remaining <= 0:
            break
        take = min(remaining, cap)
        assignments.append((commodity, value, sign * quantize(take)))
        remaining -= take

    shortfall = max(remaining, Decimal(0))
    if shortfall <= 0:
        # exact reconciliation: absorb cent residual into the largest trade
        assignments = apply_residual(assignments, dev_value)
    return assignments, quantize(shortfall)
