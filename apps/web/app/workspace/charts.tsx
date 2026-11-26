"use client";

import {
  Bar, BarChart, CartesianGrid, Cell as BarCell, Line, LineChart, ReferenceLine,
  ResponsiveContainer, Scatter, ScatterChart, Tooltip, XAxis, YAxis,
} from "recharts";
import type { Row, Widget } from "./contracts";
import { format } from "./format";

const names: Record<string, string> = {
  net_revenue_cents: "Net revenue", profit_cents: "Contribution profit",
  profit_delta: "Profit change", contribution: "Contribution", value: "Value",
  metric_delta: "Change", label: "Period", cogs_cents: "Product costs", discounts_cents: "Discounts", refunds_cents: "Refunds",
  gross_sales_cents: "Gross sales", return_handling_cents: "Return handling",
  margin_pct: "Contribution margin", return_rate_pct: "Unit return rate",
};

export function Table({ rows, title = "Result rows", columns, raw = false }: {
  rows: Row[]; title?: string; columns?: string[]; raw?: boolean;
}) {
  const keys = columns ?? Array.from(new Set(rows.flatMap(row => Object.keys(row))));
  if (!rows.length) return <p className="muted">No rows.</p>;
  return <div className="table-wrap" tabIndex={0} aria-label={title}><table>
    <thead><tr>{keys.map(key => <th key={key} scope="col">{(raw ? undefined : names[key]) ?? key.replaceAll("_", " ")}</th>)}</tr></thead>
    <tbody>{rows.map((row, index) => <tr key={index}>{keys.map(key => <td key={key}>{format(row[key], raw ? undefined : key.endsWith("_cents") ? "currency" : key.endsWith("_pct") ? "percent" : undefined)}</td>)}</tr>)}</tbody>
  </table></div>;
}

export function WidgetBody({ widget }: { widget: Widget }) {
  if (widget.kind === "kpis") return <div className="kpi-grid">{widget.cards?.map(card =>
    <div className="kpi" key={card.label}>
      <span>{card.label}</span><strong title={format(card.value, card.unit)}>{format(card.value, card.unit, card.unit === "currency")}</strong>
      {card.change != null && <small className={(Number(card.change) < 0) !== (card.label.includes("return")) ? "negative" : "positive"}>
        {Number(card.change) > 0 ? "+" : ""}{format(card.change, card.delta_unit)}
        <span className="muted"> vs. prior period</span>
      </small>}
    </div>)}</div>;
  const rows = widget.rows ?? [];
  if (widget.kind === "table") return <Table rows={rows} title={widget.title} columns={widget.keys} />;
  const keys = widget.keys ?? ["value"];
  const data = rows.map(row => ({
    ...row,
    ...Object.fromEntries(keys.map(key => [key, row[key] === null ? null : Number(row[key])])),
    label: row.label == null ? "Unspecified" : String(row.label),
  }));
  const line = widget.kind === "line";
  const multipleYears = new Set(data.map(row => row.label.slice(0, 4))).size > 1;
  const monthLabel = new Intl.DateTimeFormat("en-US", {
    month: "short", ...(multipleYears ? { year: "2-digit" } : {}), timeZone: "UTC",
  });
  return <>
    <div className="chart-stage" role="img" aria-label={widget.title}>
      <ResponsiveContainer width="100%" height={238}>
        {widget.kind === "scatter" ? <ScatterChart margin={{ top: 10, right: 15, bottom: 12, left: 5 }}>
          <CartesianGrid stroke="#35343a" strokeDasharray="3 4"/>
          <XAxis type="number" dataKey="x" name={widget.axis_labels?.[0] ?? "X"} tick={{ fill: "#a8a6b0", fontSize: 11 }}/>
          <YAxis type="number" dataKey="y" name={widget.axis_labels?.[1] ?? "Y"} tick={{ fill: "#a8a6b0", fontSize: 11 }}/>
          <Tooltip contentStyle={{ background: "#222127", border: "1px solid #47454d", borderRadius: 8 }}/>
          <Scatter data={data} fill="#f3a864" isAnimationActive={false}/>
        </ScatterChart> : line ? <LineChart data={data} margin={{ top: 14, right: 15, bottom: 0, left: 4 }}>
          <CartesianGrid vertical={false} stroke="#35343a" strokeDasharray="3 4"/>
          <XAxis dataKey="label" tickLine={false} axisLine={false} tick={{ fill: "#a8a6b0", fontSize: 11 }} tickFormatter={(label: string) => /^\d{4}-\d{2}$/.test(label) ? monthLabel.format(new Date(label + "-01T00:00:00Z")) : label}/>
          <YAxis tickLine={false} axisLine={false} tick={{ fill: "#a8a6b0", fontSize: 11 }} tickFormatter={v => format(v, widget.unit, true)} width={65} />
          <Tooltip contentStyle={{ background: "#222127", border: "1px solid #47454d", borderRadius: 8 }} formatter={(v, name) => [format(Number(v), widget.unit), names[String(name)] ?? String(name)]} />
          {keys.map((key, index) => <Line key={key} dataKey={key} type="monotone" stroke={index ? "#9bc4b5" : "#f3a864"} strokeWidth={2.5} dot={false} isAnimationActive={false}/>)}
        </LineChart> : <BarChart data={data} layout="vertical" margin={{ top: 4, right: 15, bottom: 2, left: 6 }}>
          <CartesianGrid horizontal={false} stroke="#35343a" strokeDasharray="3 4"/>
          <XAxis type="number" tickLine={false} axisLine={false} tick={{ fill: "#a8a6b0", fontSize: 11 }} tickFormatter={v => format(v, widget.unit, true)} />
          <YAxis type="category" dataKey="label" tickLine={false} axisLine={false} tick={{ fill: "#c4c3ca", fontSize: 11 }} width={100} />
          <ReferenceLine x={0} stroke="#726d76"/>
          <Tooltip contentStyle={{ background: "#222127", border: "1px solid #47454d", borderRadius: 8 }} formatter={(v) => [format(Number(v), widget.unit), names[keys[0]] ?? keys[0]]}/>
          <Bar dataKey={keys[0]} radius={4} barSize={17} isAnimationActive={false}>{data.map((row, index) =>
            <BarCell key={index} fill={Number((row as Row)[keys[0]]) < 0 ? "#ed9a75" : "#9bc4b5"}/>
          )}</Bar>
        </BarChart>}
      </ResponsiveContainer>
    </div>
    {line && <div className="chart-legend">{keys.map((key, index) => <span key={key}><i className={index ? "mint" : ""}/>{names[key] ?? key}</span>)}</div>}
    <details className="data-alternative"><summary>View chart data</summary><Table rows={rows} title={widget.title}/></details>
  </>;
}
