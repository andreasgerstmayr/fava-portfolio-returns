import { Alert, Box, FormControlLabel, FormGroup, Stack, Switch, Theme, useTheme } from "@mui/material";
import { DataGrid, GridColDef, GridSortModel } from "@mui/x-data-grid";
import { createRoute } from "@tanstack/react-router";
import { Fragment, ReactNode, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  AssetAllocationAsset,
  AssetAllocationClassReport,
  AssetAllocationClassRow,
  AssetAllocationCommodityReport,
  AssetAllocationMember,
  AssetAllocationPortfolio,
  useAssetAllocation,
} from "../api/asset_allocation";
import { CollapseToggle, Dashboard, DashboardRow, Panel } from "../components/Dashboard";
import { EChart, EChartsSpec } from "../components/EChart";
import { useCurrencyFormatter, usePercentFormatter } from "../components/format";
import { useToolbarContext } from "../components/Header/ToolbarProvider";
import { Loading } from "../components/Loading";
import { PortfolioSelection } from "../components/PortfolioSelection";
import { RootRoute } from "./__root";

export const AssetAllocationRoute = createRoute({
  getParentRoute: () => RootRoute,
  path: "asset_allocation",
  staticData: {
    showInvestmentsSelection: false,
  },
  component: AssetAllocation,
});

const EXAMPLE_DIRECTIVE = `2010-01-01 custom "fava-extension" "fava_portfolio_returns" "{
  'beangrow_config': 'beangrow.pbtxt',
  'asset_allocation_config': 'asset-allocation.yaml',
}"`;

const EXAMPLE_YAML = `portfolios:
  - name: My Portfolio
    accounts:
      - "^Assets:Broker:Investments:"
    allocation:               # the target asset allocation, by...
      commodities:            # ... commodity, should sum to 100%
        - commodity: ETF_FOO
          target: 60%
        - commodity: ETF_BAR
          target: 40%
      classes:                # ... asset class, should sum to 100%
        - asset-class: stocks
          target: 70%
          classes:            # optional: shares of stocks, should sum to 100%
            - asset-class: stocks:factors
              target: 1/3     # a fraction works as well as a percentage
            - asset-class: stocks   # catch-all: every other stocks:* commodity
              target: rest          # what the others leave
        - asset-class: bonds
          target: 30%`;

const MONO = '"Fira Mono", monospace';

/** shared DataGrid styling so the commodity and asset-class tables render identically */
function gridBaseSx(theme: Theme) {
  return {
    ".MuiDataGrid-cell:not([data-field='commodity']):not([data-field='assetClass'])": {
      fontFamily: MONO,
    },
    ".diverged": {
      color: theme.pnl.loss,
      fontWeight: "bold",
    },
  };
}

const commodityLabel = (commodity: string, name: string) => (name !== commodity ? `${commodity} (${name})` : commodity);

/** a label too long for its column is cut, and shown whole on hover */
const oneLine = { whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis", minWidth: 0 } as const;

/** horizontal space per level of the class tree */
// The grid does not size columns to their content: these fit amounts up to
// the millions, with the "Sell"/"Buy" prefix for rebalance.
const VALUE_WIDTH = 130;
// the label column takes the width left, but no less: past that the grid scrolls
const LABEL_WIDTH = 240;
const REBALANCE_WIDTH = 180;
const INDENT_PX = 20;
/** distance from the top of a class row to the middle of its label line */
const LABEL_MIDDLE_PX = 14;
/** side of the button that expands or collapses a group */
const TOGGLE_PX = 18;

/**
 * What the tree lines draw in one level of a row, as in a file system tree:
 * an ancestor's line passing by (`pipe`) or not (`blank`), and the row's own
 * connector to its parent, for a middle child (`tee`) or the last one (`elbow`).
 */
type Guide = "pipe" | "blank" | "tee" | "elbow";

/**
 * A row of the class table: a class, or a commodity held in a leaf class, under
 * it. A commodity row borrows the class row's fields: its trade as `devValue`,
 * and zero for the percentages it has no figure for.
 */
interface TableRow extends AssetAllocationClassRow {
  /** set on the row of a commodity */
  member?: AssetAllocationMember;
}

/** a row as displayed: with the tree lines leading to it */
interface TreeRow extends TableRow {
  /** one guide per level above the row's own: `depth` of them */
  guides: Guide[];
  /** whether rows hang under it, which it can collapse */
  hasChildren: boolean;
}

/** the class rows of a report, each leaf followed by the rows of its commodities */
function tableRows(classes: AssetAllocationClassRow[]): TableRow[] {
  return classes.flatMap((row) => [
    row,
    ...row.members.map((member) => ({
      id: `${row.id}::${member.commodity}`,
      parent: row.id,
      depth: row.depth + 1,
      isGroup: false,
      catchAll: false,
      assetClass: commodityLabel(member.commodity, member.name),
      targetPct: 0,
      // the class's share of the portfolio, split as its value
      currentPct: row.value > 0 ? (row.currentPct * member.value) / row.value : 0,
      value: member.value,
      devPct: 0,
      devValue: member.tradeValue,
      over: false,
      members: [],
      noHoldings: false,
      shortfall: 0,
      thresholdPct: 0,
      member,
    })),
  ]);
}

/**
 * Orders the class tree for display: every row is followed by its children, and
 * `compare` sorts siblings only, so a sort never breaks the tree apart. Without
 * `compare`, siblings keep the order of the configuration. The children of the
 * groups in `collapsed` are left out.
 */
function treeOrder(
  rows: TableRow[],
  compare?: (a: TableRow, b: TableRow) => number,
  collapsed: ReadonlySet<string> = new Set(),
): TreeRow[] {
  const children = new Map<string | null, TableRow[]>();
  for (const row of rows) {
    const siblings = children.get(row.parent) ?? [];
    siblings.push(row);
    children.set(row.parent, siblings);
  }
  const ordered: TreeRow[] = [];
  // `above`: the guides of the levels above the siblings' connectors
  const visit = (parent: string | null, above: Guide[]) => {
    const siblings = [...(children.get(parent) ?? [])];
    if (compare) {
      siblings.sort(compare);
    }
    siblings.forEach((row, i) => {
      const last = i === siblings.length - 1;
      // top-level classes are not connected to one another: there is no root
      const connector: Guide[] = parent === null ? [] : [last ? "elbow" : "tee"];
      ordered.push({ ...row, guides: [...above, ...connector], hasChildren: children.has(row.id) });
      if (!collapsed.has(row.id)) {
        visit(row.id, parent === null ? [] : [...above, last ? "blank" : "pipe"]);
      }
    });
  };
  visit(null, []);
  return ordered;
}

/**
 * The tree lines of a class row, one column per level, ending with the row's
 * own column: the button expanding or collapsing the rows under it, or the end
 * of a childless row's connector. The lines span the whole height of the row, so they join those of
 * the rows above and below.
 */
function TreeLines({
  row,
  title,
  expanded,
  onToggle,
}: {
  row: TreeRow;
  /** how the row is labelled, for the toggle's accessible name */
  title: string;
  expanded: boolean;
  onToggle: () => void;
}) {
  const theme = useTheme();
  const line = `1px dotted ${theme.palette.text.disabled}`;
  const middle = INDENT_PX / 2;
  const vertical = (top: number | string, bottom: number | string) => (
    <Box sx={{ position: "absolute", left: middle, top, bottom, borderLeft: line }} />
  );
  const horizontal = (left: number, right: number) => (
    <Box sx={{ position: "absolute", top: LABEL_MIDDLE_PX, left, right, borderTop: line }} />
  );
  const column = (key: string | number, content: ReactNode) => (
    <Box key={key} sx={{ position: "relative", flex: "none", width: INDENT_PX, alignSelf: "stretch" }}>
      {content}
    </Box>
  );
  const toggleEdge = middle - TOGGLE_PX / 2;

  return (
    <>
      {row.guides.map((guide, level) =>
        column(
          level,
          <>
            {guide === "pipe" && vertical(0, 0)}
            {guide === "tee" && vertical(0, 0)}
            {guide === "elbow" && vertical(0, `calc(100% - ${LABEL_MIDDLE_PX}px)`)}
            {(guide === "tee" || guide === "elbow") && horizontal(middle, 0)}
          </>,
        ),
      )}
      {column(
        "own",
        row.hasChildren ? (
          <>
            {row.depth > 0 && horizontal(0, INDENT_PX - toggleEdge)}
            {expanded && vertical(LABEL_MIDDLE_PX + TOGGLE_PX / 2, 0)}
            <CollapseToggle
              title={title}
              collapsed={!expanded}
              onToggle={onToggle}
              sx={{
                position: "absolute",
                left: toggleEdge,
                top: LABEL_MIDDLE_PX - TOGGLE_PX / 2,
                width: TOGGLE_PX,
                height: TOGGLE_PX,
                p: 0,
                "& svg": { fontSize: TOGGLE_PX },
              }}
            />
          </>
        ) : (
          row.depth > 0 && horizontal(0, 2)
        ),
      )}
    </>
  );
}

/** compares class rows by one column of a DataGrid sort model */
function classRowComparator(sortModel: GridSortModel) {
  const [item] = sortModel;
  if (!item?.sort) {
    return undefined;
  }
  const sign = item.sort === "asc" ? 1 : -1;
  const field = item.field as keyof AssetAllocationClassRow;
  return (a: TableRow, b: TableRow) => {
    const x = a[field];
    const y = b[field];
    const order = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y));
    return sign * order;
  };
}

/** returns a formatter turning a signed deviation value into a Buy/Sell suggestion */
function useRebalanceFormatter(currency: string) {
  const { t } = useTranslation();
  const currencyFormatter = useCurrencyFormatter(currency);
  return (value: number) => {
    if (Math.abs(value) < 0.01) {
      return "—";
    }
    // positive deviation => overweight => sell; negative => underweight => buy
    return value > 0
      ? t("Sell {{amount}}", { amount: currencyFormatter(Math.abs(value)) })
      : t("Buy {{amount}}", { amount: currencyFormatter(Math.abs(value)) });
  };
}

function AssetAllocation() {
  const { t } = useTranslation();
  const { targetCurrency } = useToolbarContext();
  const [minimize, setMinimize] = useState(false);
  // empty means "show all" (the default); adding names restricts the view to them
  const [selectedPortfolios, setSelectedPortfolios] = useState<string[]>([]);
  const { isPending, error, data } = useAssetAllocation({ targetCurrency, minimize });

  if (isPending) {
    return <Loading />;
  }
  if (error) {
    return <Alert severity="error">{error.message}</Alert>;
  }

  if (data.portfolios.length === 0) {
    return (
      <Dashboard>
        <DashboardRow>
          <Panel
            title={t("Asset Allocation")}
            help={t(
              "Compares the current asset allocation of your portfolios against a target allocation. Point the 'asset_allocation_config' option to a YAML file:",
            )}
          >
            <pre>{EXAMPLE_DIRECTIVE}</pre>
            <p>{t("Example asset-allocation.yaml:")}</p>
            <pre>{EXAMPLE_YAML}</pre>
            <p>
              {t("Asset classes are read from each commodity's 'asset-class' metadata (hierarchical, ':'-separated).")}
            </p>
          </Panel>
        </DashboardRow>
      </Dashboard>
    );
  }

  const hasClassReport = data.portfolios.some((portfolio) => portfolio.classReport !== null);
  const allNames = data.portfolios.map((portfolio) => portfolio.name);
  const visiblePortfolios =
    selectedPortfolios.length === 0
      ? data.portfolios
      : data.portfolios.filter((portfolio) => selectedPortfolios.includes(portfolio.name));

  return (
    <Dashboard>
      {data.portfolios.length > 1 && (
        <DashboardRow sx={{ alignItems: "center", flexWrap: "wrap" }}>
          <PortfolioSelection
            label={t("Portfolios")}
            options={allNames}
            selected={selectedPortfolios}
            setSelected={setSelectedPortfolios}
          />
        </DashboardRow>
      )}
      {/* each allocation of a portfolio (by commodity, by class) is its own report */}
      {visiblePortfolios.map((portfolio) => (
        <Fragment key={portfolio.name}>
          {portfolio.commodityReport && (
            <DashboardRow>
              <ReportPanel
                portfolio={portfolio}
                title={t("{{portfolio}} (by commodity)", { portfolio: portfolio.name })}
              >
                <CommoditySection portfolio={portfolio} report={portfolio.commodityReport} />
              </ReportPanel>
            </DashboardRow>
          )}
          {portfolio.classReport && (
            <DashboardRow>
              <ReportPanel portfolio={portfolio} title={t("{{portfolio}} (by class)", { portfolio: portfolio.name })}>
                <ClassSection portfolio={portfolio} report={portfolio.classReport} />
              </ReportPanel>
            </DashboardRow>
          )}
        </Fragment>
      ))}
      {hasClassReport && (
        <DashboardRow>
          <FormGroup>
            <FormControlLabel
              control={<Switch checked={minimize} onChange={(e) => setMinimize(e.target.checked)} />}
              label={t("Minimize the number of trades when rebalancing asset classes")}
            />
          </FormGroup>
        </DashboardRow>
      )}
    </Dashboard>
  );
}

/** one top-level report: a single allocation of a single portfolio */
function ReportPanel({
  portfolio,
  title,
  children,
}: {
  portfolio: AssetAllocationPortfolio;
  title: string;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  const currencyFormatter = useCurrencyFormatter(portfolio.currency);
  const [collapsed, setCollapsed] = useState(false);

  // The band is per portfolio (a portfolio may tighten the file-level one, an
  // individual commodity/class the portfolio's), and states a *rule*, not a
  // number: what it works out to depends on each row's own target, hence the
  // Threshold column below.
  const accounts = portfolio.accounts.join(", ");
  const total = currencyFormatter(portfolio.totalValue);
  const help = t(
    "Accounts: {{accounts}} — Total value: {{total}} — Divergence threshold: ±min({{ofPortfolio}}% of the portfolio, {{ofTarget}}% of the target), see the Threshold column",
    { accounts, total, ofPortfolio: portfolio.band.ofPortfolio, ofTarget: portfolio.band.ofTarget },
  );

  return (
    <Panel
      title={title}
      help={help}
      sx={{ flex: 1 }}
      collapsible
      collapsed={collapsed}
      onToggleCollapsed={() => setCollapsed((c) => !c)}
    >
      <Stack sx={{ gap: 2 }}>
        {/* the portfolio's holdings, hence repeated in each of its reports */}
        {portfolio.unpriced.map((commodity) => (
          <Alert severity="warning" key={commodity}>
            {t("Held commodity {{commodity}} has no known price and is excluded from the valuation.", {
              commodity: commodity,
            })}
          </Alert>
        ))}
        {children}
      </Stack>
    </Panel>
  );
}

/** shared divergence + target-sum alerts for a sub-report */
function ReportAlerts({
  diverged,
  targetSum,
  targetSumOk,
}: {
  diverged: boolean;
  targetSum: number;
  targetSumOk: boolean;
}) {
  const { t } = useTranslation();
  return (
    <>
      {diverged && (
        <Alert severity="warning">
          {t("Some assets diverge from the target allocation beyond their own divergence threshold.")}
        </Alert>
      )}
      {!targetSumOk && (
        <Alert severity="error">
          {t("The target allocation sums to {{sum}}%, expected 100%.", { sum: targetSum })}
        </Alert>
      )}
    </>
  );
}

function AllocationChart({
  labels,
  names,
  target,
  current,
  over,
  thresholds,
  height,
}: {
  labels: string[];
  /** full name of each label (e.g. the fund name), shown in the tooltip */
  names?: string[];
  target: number[];
  current: number[];
  /** whether each label diverges beyond its own threshold (drawn bold + red) */
  over: boolean[];
  /** each label's divergence threshold in percentage points (tooltip wording) */
  thresholds: number[];
  height: string;
}) {
  const { t } = useTranslation();
  const theme = useTheme();
  const percentFormatter = usePercentFormatter();
  // reverse so the first item appears at the top of the (inverted) category axis
  const idx = labels.map((_, i) => i).reverse();
  const axisLabels = idx.map((i) => labels[i]);
  const pct = (value: number) => percentFormatter(value / 100);
  // labels of over-threshold rows, highlighted on the category axis
  const overLabels = new Set(labels.filter((_, i) => over[i]));
  // hovering an axis label pops up that row's tooltip, which spells out the full name
  const axisLabelTooltip = names !== undefined;

  const option: EChartsSpec = {
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "shadow" },
      // one bar (Current) plus a Target marker per row; show both values cleanly
      formatter: (params) => {
        const items = Array.isArray(params) ? params : [params];
        const category = items[0]?.name ?? "";
        const name = names?.[labels.indexOf(category)];
        const seriesValue = (name: string) => {
          const raw = items.find((item) => item.seriesName === name)?.value;
          return Array.isArray(raw) ? Number(raw[0]) : Number(raw);
        };
        const lines = items.map((item) => {
          const raw = item.value;
          const value = Array.isArray(raw) ? Number(raw[0]) : Number(raw);
          return `${item.marker ?? ""} ${item.seriesName ?? ""}: ${pct(value)}`;
        });
        // for a highlighted (over-threshold) row, explain the divergence and its size
        if (overLabels.has(category)) {
          const dev = seriesValue(t("Current")) - seriesValue(t("Target"));
          lines.push(
            t("⚠ Diverges by {{dev}} from target (beyond ±{{threshold}})", {
              dev: `${dev >= 0 ? "+" : ""}${pct(dev)}`,
              // derived from this row's own target, so rarely a round number
              threshold: pct(thresholds[labels.indexOf(category)]),
            }),
          );
        }
        return [name ? commodityLabel(category, name) : category, ...lines].join("<br/>");
      },
    },
    legend: { bottom: 0 },
    // extra bottom margin so the x-axis labels clear the legend below them
    grid: { left: 120, right: 20, top: 10, bottom: 55 },
    xAxis: {
      type: "value",
      axisLabel: { formatter: (value: number) => pct(value) },
    },
    yAxis: {
      type: "category",
      data: axisLabels,
      triggerEvent: axisLabelTooltip,
      axisLabel: {
        formatter: (label: string) => (overLabels.has(label) ? `{over|${label}}` : label),
        rich: { over: { color: theme.pnl.loss, fontWeight: "bold" } },
      },
    },
    series: [
      {
        type: "bar",
        name: t("Current"),
        barWidth: "55%",
        data: idx.map((i) => current[i]),
      },
      {
        // target drawn as a thin vertical marker across the bar (bullet-chart style),
        // like Fava's budget bars: the bar shows the current value, the tick the target
        type: "scatter",
        name: t("Target"),
        symbol: "rect",
        symbolSize: [3, 22],
        itemStyle: { color: theme.palette.text.primary },
        z: 3,
        data: labels.map((label, i) => [target[i], label]),
      },
    ],
    // the axis labels are outside the grid, so the axis tooltip does not cover them:
    // show/hide it by hand while the pointer is over one
    onMouseOver: axisLabelTooltip
      ? (params, chart) => {
          if (params.componentType !== "yAxis") {
            return;
          }
          const dataIndex = axisLabels.indexOf(String(params.value));
          if (dataIndex >= 0) {
            // pin it to the pointer: by default it lands on the bar, which sits at a
            // different distance from each label
            const { offsetX = 0, offsetY = 0 } = params.event ?? {};
            chart.dispatchAction({ type: "showTip", seriesIndex: 0, dataIndex, position: [offsetX + 12, offsetY] });
          }
        }
      : undefined,
    onMouseOut: axisLabelTooltip
      ? (params, chart) => {
          if (params.componentType === "yAxis") {
            chart.dispatchAction({ type: "hideTip" });
          }
        }
      : undefined,
  };

  return <EChart height={height} option={option} />;
}

function CommoditySection({
  portfolio,
  report,
}: {
  portfolio: AssetAllocationPortfolio;
  report: AssetAllocationCommodityReport;
}) {
  const { t } = useTranslation();
  const currencyFormatter = useCurrencyFormatter(portfolio.currency);
  const height = `${Math.max(140, report.assets.length * 34 + 80)}px`;

  return (
    <Stack sx={{ gap: 1 }}>
      <ReportAlerts {...report} />
      {report.unconfigured.map((holding) => (
        <Alert severity="warning" key={holding.commodity}>
          {t("Held commodity {{commodity}} ({{value}}) is not part of the target allocation.", {
            commodity: holding.commodity,
            value: currencyFormatter(holding.value),
          })}
        </Alert>
      ))}
      <AllocationChart
        labels={report.assets.map((a) => a.commodity)}
        names={report.assets.map((a) => a.name)}
        target={report.assets.map((a) => a.targetPct)}
        current={report.assets.map((a) => a.currentPct)}
        over={report.assets.map((a) => a.over)}
        thresholds={report.assets.map((a) => a.thresholdPct)}
        height={height}
      />
      <CommodityTable portfolio={portfolio} report={report} />
    </Stack>
  );
}

function CommodityTable({
  portfolio,
  report,
}: {
  portfolio: AssetAllocationPortfolio;
  report: AssetAllocationCommodityReport;
}) {
  const { t } = useTranslation();
  const theme = useTheme();
  const currencyFormatter = useCurrencyFormatter(portfolio.currency);
  const percentFormatter = usePercentFormatter({ fixed: true });
  const rebalance = useRebalanceFormatter(portfolio.currency);

  const columns: GridColDef<AssetAllocationAsset>[] = [
    {
      field: "commodity",
      headerName: t("Commodity"),
      flex: 1,
      minWidth: LABEL_WIDTH,
      renderCell: ({ row }) => {
        const label = commodityLabel(row.commodity, row.name);
        return (
          <span title={label} style={oneLine}>
            {label}
          </span>
        );
      },
    },
    {
      field: "targetPct",
      headerName: t("Target"),
      headerAlign: "center",
      align: "right",
      minWidth: 90,
      valueFormatter: (value: number) => percentFormatter(value / 100),
    },
    {
      field: "currentPct",
      headerName: t("Current"),
      headerAlign: "center",
      align: "right",
      minWidth: 90,
      valueFormatter: (value: number) => percentFormatter(value / 100),
    },
    {
      field: "value",
      headerName: t("Value"),
      headerAlign: "center",
      align: "right",
      minWidth: VALUE_WIDTH,
      valueFormatter: (value: number) => currencyFormatter(value),
    },
    {
      field: "devPct",
      headerName: t("Deviation"),
      description: t("Deviation from the target allocation in percentage points"),
      headerAlign: "center",
      align: "right",
      minWidth: 100,
      valueFormatter: (value: number) => `${value >= 0 ? "+" : ""}${percentFormatter(value / 100)}`,
      cellClassName: ({ row }) => (row.over ? "diverged" : ""),
    },
    {
      // always shown: every band is derived from its own target, so this is the
      // only place the one that applies to a row can be read
      field: "thresholdPct",
      headerName: t("Threshold"),
      description: t("Divergence threshold beyond which this row is flagged, derived from its target"),
      headerAlign: "center",
      align: "right",
      minWidth: 100,
      valueFormatter: (value: number) => `±${percentFormatter(value / 100)}`,
    },
    {
      field: "devValue",
      headerName: t("Rebalance"),
      headerAlign: "center",
      align: "right",
      minWidth: REBALANCE_WIDTH,
      valueFormatter: (value: number) => rebalance(value),
    },
  ];

  return (
    <DataGrid
      columns={columns}
      rows={report.assets}
      getRowId={(row) => row.commodity}
      density="compact"
      hideFooter
      disableColumnMenu
      rowSelection={false}
      initialState={{
        sorting: {
          sortModel: [{ field: "value", sort: "desc" }],
        },
      }}
      sx={gridBaseSx(theme)}
    />
  );
}

/** returns how a class row is labelled: a catch-all is told apart from its parent */
function useClassLabel() {
  const { t } = useTranslation();
  return (row: AssetAllocationClassRow) =>
    row.catchAll ? t("{{assetClass}} (other)", { assetClass: row.assetClass }) : row.assetClass;
}

function ClassSection({
  portfolio,
  report,
}: {
  portfolio: AssetAllocationPortfolio;
  report: AssetAllocationClassReport;
}) {
  const { t } = useTranslation();
  const currencyFormatter = useCurrencyFormatter(portfolio.currency);
  // the chart shows the leaves, which partition the portfolio; the groups are in the table
  const leaves = report.classes.filter((c) => !c.isGroup);
  const height = `${Math.max(140, leaves.length * 34 + 80)}px`;
  const label = useClassLabel();

  return (
    <Stack sx={{ gap: 1 }}>
      <ReportAlerts {...report} />
      {report.unconfigured.map((holding) => (
        <Alert severity="warning" key={holding.commodity}>
          {t("Held commodity {{commodity}} ({{value}}) is excluded from the class allocation: {{reason}}.", {
            commodity: holding.commodity,
            value: currencyFormatter(holding.value),
            reason: holding.reason ?? "",
          })}
        </Alert>
      ))}
      <AllocationChart
        labels={leaves.map(label)}
        target={leaves.map((c) => c.targetPct)}
        current={leaves.map((c) => c.currentPct)}
        over={leaves.map((c) => c.over)}
        thresholds={leaves.map((c) => c.thresholdPct)}
        height={height}
      />
      <ClassTable portfolio={portfolio} report={report} />
    </Stack>
  );
}

function ClassTable({
  portfolio,
  report,
}: {
  portfolio: AssetAllocationPortfolio;
  report: AssetAllocationClassReport;
}) {
  const { t } = useTranslation();
  const theme = useTheme();
  const currencyFormatter = useCurrencyFormatter(portfolio.currency);
  const percentFormatter = usePercentFormatter({ fixed: true });
  const rebalance = useRebalanceFormatter(portfolio.currency);
  const label = useClassLabel();

  // The classes form a tree, with the commodities of each leaf class under it,
  // which the grid's own sorting would break apart: the grid only reports the
  // sort model, and the rows are sorted here, among siblings (see treeOrder).
  // A sort thus orders classes by their own figures, and the commodities of a
  // class among themselves.
  const [sortModel, setSortModel] = useState<GridSortModel>([{ field: "value", sort: "desc" }]);
  // the rows whose children are hidden
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(new Set());
  const rows = treeOrder(tableRows(report.classes), classRowComparator(sortModel), collapsed);
  const toggle = (id: string) =>
    setCollapsed((ids) => {
      const next = new Set(ids);
      if (!next.delete(id)) {
        next.add(id);
      }
      return next;
    });
  const subLine = { opacity: 0.7 };
  // the figures a commodity row has: the others are left blank
  const classOnly =
    (format: (value: number) => string) =>
    (value: number, row: TreeRow): string =>
      row.member ? "" : format(value);

  const notes = (row: AssetAllocationClassRow) => {
    const lines: string[] = [];
    if (row.noHoldings && row.devValue !== 0) {
      lines.push(t("(no current holdings in this class)"));
    }
    if (row.shortfall > 0) {
      lines.push(
        t("(short {{amount}} — cannot reconcile within the commodity ±threshold)", {
          amount: currencyFormatter(row.shortfall),
        }),
      );
    }
    return lines;
  };

  const columns: GridColDef<TreeRow>[] = [
    {
      field: "assetClass",
      headerName: t("Asset class / Commodity"),
      flex: 1,
      minWidth: LABEL_WIDTH,
      renderCell: ({ row }) => (
        <Box sx={{ display: "flex", alignSelf: "stretch", width: "100%" }}>
          <TreeLines row={row} title={label(row)} expanded={!collapsed.has(row.id)} onToggle={() => toggle(row.id)} />
          <Stack sx={{ gap: 0.25, py: 0.5, pl: 0.5, minWidth: 0 }}>
            <span
              title={label(row)}
              style={{ lineHeight: "20px", ...oneLine, ...(row.member ? subLine : { fontWeight: "bold" }) }}
            >
              {label(row)}
            </span>
            {notes(row).map((note) => (
              <span key={note} style={{ paddingLeft: INDENT_PX, fontStyle: "italic", ...subLine }}>
                {note}
              </span>
            ))}
          </Stack>
        </Box>
      ),
    },
    {
      field: "targetPct",
      headerName: t("Target"),
      headerAlign: "center",
      align: "right",
      minWidth: 90,
      valueFormatter: classOnly((value) => percentFormatter(value / 100)),
    },
    {
      field: "currentPct",
      headerName: t("Current"),
      headerAlign: "center",
      align: "right",
      minWidth: 90,
      valueFormatter: (value: number) => percentFormatter(value / 100),
    },
    {
      field: "value",
      headerName: t("Value"),
      headerAlign: "center",
      align: "right",
      minWidth: VALUE_WIDTH,
      valueFormatter: (value: number) => currencyFormatter(value),
    },
    {
      field: "devPct",
      headerName: t("Deviation"),
      description: t("Deviation from the target allocation in percentage points"),
      headerAlign: "center",
      align: "right",
      minWidth: 100,
      valueFormatter: classOnly((value) => `${value >= 0 ? "+" : ""}${percentFormatter(value / 100)}`),
      cellClassName: ({ row }) => (row.over ? "diverged" : ""),
    },
    {
      // always shown: every band is derived from its own target, so this is the
      // only place the one that applies to a row can be read
      field: "thresholdPct",
      headerName: t("Threshold"),
      description: t("Divergence threshold beyond which this row is flagged, derived from its target"),
      headerAlign: "center",
      align: "right",
      minWidth: 100,
      valueFormatter: classOnly((value) => `±${percentFormatter(value / 100)}`),
    },
    {
      field: "devValue",
      headerName: t("Rebalance"),
      headerAlign: "center",
      align: "right",
      minWidth: REBALANCE_WIDTH,
      // a group's gap is closed by its leaves' trades
      valueFormatter: (value: number, row: TreeRow) => (row.isGroup ? "" : rebalance(value)),
    },
  ];

  return (
    <DataGrid
      columns={columns}
      rows={rows}
      getRowId={(row) => row.id}
      getRowClassName={({ row }) => (row.isGroup ? "group" : row.member ? "member" : "")}
      density="compact"
      getRowHeight={() => "auto"}
      hideFooter
      disableColumnMenu
      rowSelection={false}
      sortingMode="server"
      sortModel={sortModel}
      onSortModelChange={setSortModel}
      sx={{
        ...gridBaseSx(theme),
        // a group only sums up the rows under it
        ".group": {
          backgroundColor: theme.palette.action.hover,
        },
        // a commodity is a detail of its class
        ".member .MuiDataGrid-cell:not([data-field='assetClass'])": {
          opacity: 0.7,
        },
        ".MuiDataGrid-cell": {
          display: "flex",
          alignItems: "flex-start",
        },
      }}
    />
  );
}
