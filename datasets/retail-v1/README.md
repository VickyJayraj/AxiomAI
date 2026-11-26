# Retail profitability benchmark

Upload [retail_sales.csv](retail_sales.csv) as a single table and select the Retail Contribution Profit metric profile. It contains 4,644 fictional USD sales lines across January–June 2025, four regions, three categories, and three channels. Each row represents one order line. All returns are attributed to its order date. The generator creates three known signals in Q2, with higher Furniture unit costs, deeper West discounts, and more Marketplace returns. `campaign` is nullable. The data contains no customer identifiers or real transactions.

Ask **“Compare Q2 2025 with Q1 2025. Analyze overall performance, identify the three biggest negative contributors to profit, visualize trends, and suggest actions.”**

- Net revenue increased from $2,690,625 to $2,844,618, up 5.72%.
- Contribution profit fell from $1,063,605 to $761,298, down 28.42%.
- Contribution margin fell 12.77 percentage points to 26.76%. Unit return rate rose 2.82 percentage points to 7.15%.
- The matched-segment profit bridge ranks product costs (−$207,000, all Furniture), discounts (−$170,775, all West), and refunds (−$78,825.75 total, including −$83,463.15 from Marketplace). Other channels partly offset the Marketplace effect. The complete bridge reconciles to −$302,307.

## Reproduce the reference

```sh
python3 datasets/retail-v1/verify.py
python3 datasets/retail-v1/verify.py --actual path/to/app-benchmark-export.json
```

The first command imports the CSV into SQLite, independently computes aggregates and an exact rational profit bridge, and compares against [expected.json](expected.json), including the file digest. The optional command also compares an app export normalized to the reference schema. The adapter belongs in the app's evaluation runner and must map actual typed evidence and profile values. Keep fixture answers outside the planner, application runtime, and provider context. A full comparison includes profile, quarter totals, monthly series, grouped totals, and bridge. One user run can cover the flagship question. A suite export may combine several runs to populate every section.

[Cases](cases.json) defines ten acceptance prompts. JSON pointers refer to the frozen reference. `compare_fields` projects a metric object or a set of metric objects to the specified fields. `transform` applies to the projected reference. Human review covers the recommendation topics, narrative limitations, and visual appropriateness. Rates in the reference are percent or percentage-point decimal strings with six places. Bridge components are cent-denominated strings with two places. Monetary totals and counts are integer values. Round only at export or display. The dataset checks defined business calculations and selected analyst behavior for these scenarios. Add out-of-distribution fixtures before making broader accuracy claims.

`python3 datasets/retail-v1/generate.py` regenerates the upload bytes. Run the verifier after regeneration. A changed benchmark definition requires a new fixture version and reviewed expected results.
