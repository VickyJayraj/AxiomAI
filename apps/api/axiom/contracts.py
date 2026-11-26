from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Intent = Literal["retail", "profile", "aggregate", "association", "unsupported", "clarification"]
Group = Literal["overall", "month", "region", "category", "channel", "bridge"]
Metric = Literal["net_revenue", "profit", "margin", "returns", "all"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Window(Strict):
    start: date
    end: date
    label: str = Field(max_length=40)


class Filter(Strict):
    column: str
    op: Literal["eq", "gte", "lte"]
    value: str


class Plan(Strict):
    intent: Intent
    group: Group = "overall"
    metric: Metric = "all"
    windows: list[Window] = Field(default_factory=list, max_length=2)
    filters: list[Filter] = Field(default_factory=list, max_length=6)
    column: str | None = None
    group_column: str | None = None
    aggregate: Literal["count", "sum", "mean", "min", "max", "distinct"] = "count"
    reason: str | None = Field(default=None, max_length=250)


RETAIL_COLUMNS = {
    "order_line_id", "order_date", "region", "category", "channel", "currency",
    "units", "returned_units", "list_price_cents", "discount_per_unit_cents",
    "unit_cost_cents", "return_handling_per_unit_cents",
}


class MetricMapping(Strict):
    mapping: dict[str, str]
