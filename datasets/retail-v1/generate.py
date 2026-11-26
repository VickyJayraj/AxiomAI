"""Recreate the synthetic Axiom AI retail upload with no external dependencies."""

import csv
from itertools import product
from pathlib import Path

OUTPUT = Path(__file__).with_name("retail_sales.csv")
REGIONS = ("East", "North", "South", "West")
PRODUCTS = {
    "Electronics": (45_000, 26_000),
    "Furniture": (30_000, 16_000),
    "Office Supplies": (7_500, 3_000),
}
CHANNEL_DISCOUNT = {"Direct": 0, "Marketplace": 100, "Retail": 150}
LINES_PER_SEGMENT = (20, 21, 19, 22, 23, 24)
FIELDS = (
    "order_line_id", "order_date", "region", "category", "channel", "currency",
    "units", "returned_units", "list_price_cents", "discount_per_unit_cents",
    "unit_cost_cents", "return_handling_per_unit_cents", "campaign",
)


def generate():
    line_id = 0
    for month, line_count in enumerate(LINES_PER_SEGMENT, start=1):
        current = month >= 4
        for region, category, channel in product(REGIONS, PRODUCTS, CHANNEL_DISCOUNT):
            price, cost = PRODUCTS[category]
            discount = price // 20 + CHANNEL_DISCOUNT[channel]
            campaign = ""
            if current and region == "West":
                discount += price // 5
                campaign = "West Spring Promo"
            if current and category == "Furniture":
                cost += 5_000
            for index in range(line_count):
                line_id += 1
                returned = index % 5 == 0
                if current and channel == "Marketplace":
                    returned = index % 5 in (0, 1, 2)
                yield (
                    f"L{line_id:05d}", f"2025-{month:02d}-{index + 1:02d}",
                    region, category, channel, "USD", 5, int(returned),
                    price, discount, cost, 1_500, campaign,
                )


if __name__ == "__main__":
    with OUTPUT.open("w", encoding="utf-8", newline="") as output:
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(FIELDS)
        writer.writerows(generate())
