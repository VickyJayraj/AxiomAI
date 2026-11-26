"""Reconcile the retail fixture and optionally compare an app's exported benchmark results."""

import argparse
import csv
import hashlib
import json
import sqlite3
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEXT = ("order_line_id", "order_date", "region", "category", "channel", "currency")
NUMBERS = (
    "units", "returned_units", "list_price_cents", "discount_per_unit_cents",
    "unit_cost_cents", "return_handling_per_unit_cents",
)
FIELDS = (*TEXT, *NUMBERS, "campaign")
TOTALS = (
    "lines", "units", "returned_units", "gross_sales_cents", "discounts_cents",
    "refunds_cents", "net_revenue_cents", "cogs_cents", "return_handling_cents",
    "profit_cents",
)
RATE_EFFECTS = {
    "list_price": ("gross_sales_cents", 1),
    "discount": ("discounts_cents", -1),
    "refund": ("refunds_cents", -1),
    "product_cost": ("cogs_cents", -1),
    "return_handling": ("return_handling_cents", -1),
}
DIMENSIONS = {"region": "region", "category": "category", "channel": "channel"}
BASELINE = "2025-Q1"
CURRENT = "2025-Q2"


def rounded(value, places):
    if value is None:
        return None
    fraction = Fraction(value)
    number = Decimal(fraction.numerator) / Decimal(fraction.denominator)
    return str(number.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP))


def ratio(numerator, denominator):
    return Fraction(100 * numerator, denominator) if denominator else None


def read_fixture(db, path):
    columns = [f"{field} TEXT NOT NULL" for field in TEXT]
    columns.extend(f"{field} INTEGER NOT NULL" for field in NUMBERS)
    columns.extend(("campaign TEXT", "PRIMARY KEY (order_line_id)"))
    db.execute(f"CREATE TABLE sales ({', '.join(columns)})")

    def records(reader):
        for row in reader:
            if len(row) != len(FIELDS):
                raise ValueError(f"Wrong field count on CSV line {reader.line_num}")
            ordered = date.fromisoformat(row[1])
            if not date(2025, 1, 1) <= ordered < date(2025, 7, 1) or row[5] != "USD":
                raise ValueError(f"Unexpected date or currency on CSV line {reader.line_num}")
            units, returned, price, discount, cost, handling = values = tuple(map(int, row[6:12]))
            if not (units > 0 and 0 <= returned <= units and 0 <= discount <= price and min(cost, handling) >= 0):
                raise ValueError(f"Invalid retail amounts on CSV line {reader.line_num}")
            yield (*row[:6], *values, row[12] or None)

    with path.open(encoding="utf-8", newline="") as source:
        reader = csv.reader(source, strict=True)
        if tuple(next(reader)) != FIELDS:
            raise ValueError("Unexpected CSV header")
        placeholders = ", ".join("?" for _ in FIELDS)
        db.executemany(f"INSERT INTO sales VALUES ({placeholders})", records(reader))

    db.execute("""
        CREATE VIEW line_metrics AS
        WITH amounts AS (
            SELECT *, substr(order_date, 1, 7) AS month,
                CASE WHEN order_date < '2025-04-01'
                     THEN '2025-Q1' ELSE '2025-Q2' END AS quarter,
                units * list_price_cents AS gross,
                units * discount_per_unit_cents AS discounts,
                returned_units * (list_price_cents - discount_per_unit_cents) AS refunds,
                units * unit_cost_cents AS cogs,
                returned_units * return_handling_per_unit_cents AS handling
            FROM sales
        )
        SELECT *, gross - discounts - refunds AS revenue,
            gross - discounts - refunds - cogs - handling AS profit
        FROM amounts
    """)


def aggregates(db, *groups):
    dimensions = ", ".join(groups)
    grouped = f"GROUP BY {dimensions} ORDER BY {dimensions}" if groups else ""
    prefix = f"{dimensions}, " if groups else ""
    rows = db.execute(f"""
        SELECT {prefix}count(*), sum(units), sum(returned_units),
            sum(gross), sum(discounts), sum(refunds), sum(revenue),
            sum(cogs), sum(handling), sum(profit)
        FROM line_metrics
        {grouped}
    """)
    return {tuple(row[:len(groups)]): dict(zip(TOTALS, row[len(groups):])) for row in rows}


def reported(totals):
    return {
        **totals,
        "margin_pct": rounded(ratio(totals["profit_cents"], totals["net_revenue_cents"]), 6),
        "return_rate_pct": rounded(ratio(totals["returned_units"], totals["units"]), 6),
    }


def bridge(db, quarters):
    segments = aggregates(db, "quarter", "region", "category", "channel")
    baseline = {key[1:]: item for key, item in segments.items() if key[0] == BASELINE}
    current = {key[1:]: item for key, item in segments.items() if key[0] == CURRENT}
    if baseline.keys() != current.keys():
        raise ValueError("Benchmark requires matched segments")
    effects = dict.fromkeys(("volume_mix", *RATE_EFFECTS), Fraction(0))
    concentrations = {"discount": {}, "refund": {}, "product_cost": {}}
    for (region, category, channel), prior in baseline.items():
        latest = current[(region, category, channel)]
        prior_units, latest_units = prior["units"], latest["units"]
        scale = Fraction(latest_units, prior_units)
        effects["volume_mix"] += (scale - 1) * prior["profit_cents"]
        segment = {"discount": region, "refund": channel, "product_cost": category}
        for name, (metric, sign) in RATE_EFFECTS.items():
            change = sign * (latest[metric] - scale * prior[metric])
            effects[name] += change
            if name in segment:
                parts = concentrations[name]
                label = segment[name]
                parts[label] = parts.get(label, Fraction(0)) + change
    delta = quarters[CURRENT]["profit_cents"] - quarters[BASELINE]["profit_cents"]
    if sum(effects.values()) != delta:
        raise ValueError("Exact profit bridge failed to reconcile")
    adverse = sorted((value, name) for name, value in effects.items() if value < 0)
    return {
        "profit_delta_cents": delta,
        "effects_cents": {name: rounded(value, 2) for name, value in effects.items()},
        "top_three_adverse_effects": [name for _, name in adverse[:3]],
        "concentrations_cents": {
            name: {label: rounded(value, 2) for label, value in sorted(parts.items())}
            for name, parts in concentrations.items()
        },
    }


def calculate(path):
    with sqlite3.connect(":memory:") as db:
        read_fixture(db, path)
        quarters = {key[0]: totals for key, totals in aggregates(db, "quarter").items()}
        old, new = quarters[BASELINE], quarters[CURRENT]
        margin_change = ratio(new["profit_cents"], new["net_revenue_cents"]) - ratio(
            old["profit_cents"], old["net_revenue_cents"]
        )
        return_change = ratio(new["returned_units"], new["units"]) - ratio(
            old["returned_units"], old["units"]
        )
        null_count = db.execute("SELECT count(*) FROM sales WHERE campaign IS NULL").fetchone()[0]
        return {
            "schema_version": 1,
            "profile": {
                "rows": sum(period["lines"] for period in quarters.values()),
                "columns": list(FIELDS),
                "date_min": db.execute("SELECT min(order_date) FROM sales").fetchone()[0],
                "date_max": db.execute("SELECT max(order_date) FROM sales").fetchone()[0],
                "duplicate_rows": 0,  # The primary key and successful import exclude duplicates.
                "campaign_null_count": null_count,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            },
            "overall": reported(aggregates(db)[()]),
            "quarters": {key: reported(value) for key, value in quarters.items()},
            "comparison": {
                "net_revenue_change_pct": rounded(ratio(
                    new["net_revenue_cents"] - old["net_revenue_cents"], old["net_revenue_cents"]
                ), 6),
                "profit_change_pct": rounded(ratio(
                    new["profit_cents"] - old["profit_cents"], old["profit_cents"]
                ), 6),
                "margin_change_pp": rounded(margin_change, 6),
                "return_rate_change_pp": rounded(return_change, 6),
            },
            "months": {key[0]: reported(value) for key, value in aggregates(db, "month").items()},
            "segments": {
                name: {
                    quarter: {key[1]: reported(value) for key, value in grouped.items() if key[0] == quarter}
                    for quarter in quarters
                }
                for name, column in DIMENSIONS.items()
                for grouped in [aggregates(db, "quarter", column)]
            },
            "profit_bridge": bridge(db, quarters),
        }


def differences(expected, actual, path=""):
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in sorted(expected.keys() | actual.keys()):
            child = f"{path}/{key}"
            if key not in actual:
                yield f"{child} missing"
            elif key not in expected:
                yield f"{child} unexpected"
            else:
                yield from differences(expected[key], actual[key], child)
    elif type(expected) is not type(actual) or expected != actual:
        yield f"{path or '/'} expected {expected!r}, got {actual!r}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--actual", type=Path, help="Compare a normalized application export")
    options = parser.parse_args()
    expected = json.loads((HERE / "expected.json").read_text(encoding="utf-8"))
    sources = [("CSV and independent SQLite results", calculate(HERE / "retail_sales.csv"))]
    if options.actual:
        sources.append(("Application export", json.loads(options.actual.read_text(encoding="utf-8"))))
    failed = False
    for name, actual in sources:
        errors = list(differences(expected, actual))
        if errors:
            failed = True
            print(f"FAIL {name} ({len(errors)} differences)")
            print("\n".join(errors[:20]))
        else:
            print(f"PASS {name}")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
