# Changelog

## Unreleased
* feat: add Asset Allocation tab to compare current vs. target allocation and suggest rebalancing; targets can be set per commodity and/or per asset class (bucketed by hierarchical `asset-class` commodity metadata), with per-commodity rebalance suggestions and an optional fewest-trades strategy. The target allocation is read from a shareable YAML file (`asset_allocation_config`), under each portfolio's `allocation` key. The divergence threshold is a band capped from two sides — `of-portfolio` (percentage points of the portfolio) and `of-target` (a fraction of the target itself) — combined with `min()` and defaulting to the 5/25 rule; each side can be set file-wide, per portfolio, and on an individual commodity or asset-class target. Asset classes can nest (a class split into shares of itself, with an optional catch-all sub-class), shown as group rows in the by-class report; targets are percentages (`25%`) or fractions (`1/4`), never bare numbers, and `rest` takes what the other targets of a block leave.

## v2.8.0 (2026-12-05)
* Implement custom JSON serialization, bump Fava to 1.31 [#202](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/202) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))
* fix: return plain floats from IRR and Modified Dietz metrics [#201](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/201) ([@Boelensman1](https://github.com/Boelensman1))
* fix: clicking the already-selected currency toggle crashes the page [#195](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/195) ([@Ericyan23](https://github.com/Ericyan23))

## v2.7.0 (2026-07-04)
* feat: support multiple currencies per account [#190](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/190) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))
* Fixed investments filter [#188](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/188) ([@romamo](https://github.com/romamo))
* fix datagrid footer alignment [#187](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/187) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))
* investments table: disable row selection [#185](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/185) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))
* feat: switch from pie chart to treemap chart for portfolio allocation [#182](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/182) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))

## v2.6.0 (2026-06-07)
* fix: filter non-investment commodities from investments tab [#176](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/176) ([@armonge](https://github.com/armonge))
* feat: support FAVA_PREFIX [#174](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/174) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))
* handle case where actual_date in get_missing_prices is None [#172](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/172) ([@theaprilhare](https://github.com/theaprilhare))
* chore: refactor dividends: update date attr name [#168](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/168) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))
* add language and locale configuration settings [#167](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/167) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))
* i18n: add Turkish translation [#166](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/166) ([@hahayidu](https://github.com/hahayidu))

## v2.5.1 (2026-02-09)
* fix language code parsing [#164](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/164) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))

## v2.5.0 (2026-02-08)
* feat: internationalization support [#146](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/146) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))
* feat: add annualized volatility metric [#156](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/156) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))
* feat: add maximum drawdown (MDD) metric [#151](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/151) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))
* feat: add metrics page, show series/rolling chart [#155](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/155) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))
* feat: add TOC to help page [#152](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/152) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))
* enhancement: rename "monetary returns" to "total profit and loss" [#150](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/150) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))
* enhancement: perf chart: update series name [#149](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/149) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))
* fix: compute unrealized P&L for time period [#148](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/148) ([@theaprilhare](https://github.com/theaprilhare))
* fix: add dependency on Beancount 3 [#141](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/141) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))
* fix: fix whitespace and apply beangrow_mdm_zero_division.patch [#159](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/159) ([@jschuller](https://github.com/jschuller), [@theaprilhare](https://github.com/theaprilhare), [@andreasgerstmayr](https://github.com/andreasgerstmayr))
* fix: require two cashflows for IRR calculation [#160](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/160) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))
* fix: fix links in portfolio allocation chart [#143](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/143) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))

## v2.4.0 (2026-01-15)
* migrate to `@tanstack/router` and update URLs from `/beancount/extension/FavaPortfolioReturns/#/portfolio` to `/beancount/extension/FavaPortfolioReturns/?path=portfolio` [#134](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/134) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))
* fix: add zero guard in MDM calculation [#136](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/136) ([@jschuller](https://github.com/jschuller))

## v2.3.0 (2026-01-01)
* visual updates for Performance page [#100](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/100) ([@Evernight](https://github.com/Evernight))
* add buy/sell points visualization to performance chart [#124](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/124) ([@val3344](https://github.com/val3344))
* fix beangrow_debug_dir option [#126](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/126) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))
* dividends chart: hide legend if there are more than 10 investments [#131](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/131) ([@andreasgerstmayr](https://github.com/andreasgerstmayr))

## v2.2.0 (2025-12-03)
* update table design
* fix TWR calculation [#101](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/101) ([@Evernight](https://github.com/Evernight))
* fix annual interval calculations [#119](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/119) ([@val3344](https://github.com/val3344))
* use transaction date for market conversions [#96](https://github.com/andreasgerstmayr/fava-portfolio-returns/pull/96) ([@Evernight](https://github.com/Evernight))

## v2.1.0 (2025-10-14)
* publish releases to [PyPI](https://pypi.org/project/fava-portfolio-returns/)

## v2.0.0 (2025-01-26)
Rewrite of the plugin using React and Material UI with a REST API.

**New pages:**
* Portfolio: show portfolio performance, value and allocation
* Performance: compare performance with other groups and commodities
* Returns: show returns (IRR or TWR) in a heatmap, yearly and over periods
* Dividends: group dividends by stock and month/year

**New toolbar:**
* support investment selection based on defined groups, currencies and accounts.
* support selecting the operating currency
* support selecting predefined date ranges (3M/6M/YTD/1Y/3Y/5Y/MAX)

## v1.0.0 (2022-03-05)
* initial version
