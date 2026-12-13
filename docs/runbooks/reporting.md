# Investigate Usage

Open **Reporting** at `/reports/usage`. The initial view covers the last 30 UTC calendar days, including the partial current day. Pick a complete range for customer comparisons. The organization picker limits all views to the selected scope. The server checks reporting access on every request, including exports and workflow SDK calls.

## Follow a change

1. Compare AI spend, logical storage, workflow CPU time and app sessions against the preceding equal-length window. Select a chart bar to isolate a single UTC day. Select a hotspot to investigate a resource.
2. In **AI Spend**, group by agent and model, initiator, workflow, conversation or organization. Open a row for provider cost, calculated cost, unpriced calls and token categories. A missing price does not mean a free call. Access restrictions and expired source history can hide identities.
3. In **Workflows**, review CPU time, elapsed time and peak memory ranges. A floor or peak describes observed runs. Older daily rollups may lack extrema. Inspect individual runs in History.
4. In **Storage**, compare Tables, Files, Knowledge Store and retained audit and workflow payload archives. Open a namespace to compare logical documents with indexed chunks and inspect searches with and without matches. Logical bytes and the physical size of Postgres measure different things. Never add them together.
5. In **Activity**, select a resource type and sort by use count or last use. For a period ending today, **Before This Period** shows resources last observed before its start. Review **Unknown Last Use** separately. Check ownership and dependencies before any cleanup. Reporting has no delete action.

## Use the same query in a workflow or terminal

**SDK & CLI** copies the current scope, period, filters and page. **CSV** fetches all result pages. The HTTP route is `GET /api/reports/explore/{report}`. Each report has the same name on all three surfaces.

```bash
bifrost reports overview --json
bifrost reports ai --group-by agent,model --sort cost_desc --json
bifrost reports workflows --sort max_memory --json
bifrost reports storage --kind knowledge --json
bifrost reports activity --resource-type table --inactive-days 90 --json
bifrost reports activity --resource-type table --coverage unknown --json
```

For a weekly workflow, choose explicit dates and page through the result. No subscription or reporting switch is required.

```python
from datetime import datetime, timedelta, timezone
from bifrost import reports

async def weekly_spend():
    end = datetime.now(timezone.utc).date() - timedelta(days=1)
    rows = []
    page = 1
    while True:
        data = await reports.ai(
            start_date=end - timedelta(days=6),
            end_date=end,
            group_by=["agent", "model"],
            page=page,
            page_size=100,
        )
        rows.extend(data["rows"])
        if not data["rows"] or len(rows) >= data["total_rows"]:
            return rows
        page += 1
```

## Interpret coverage

- Activity counters flush every 15 minutes. Collection is best effort. Published app opens are deduplicated by app and browser tab for up to 24 hours. Preview opens are excluded. Distinct users are counted from fingerprints.
- New activity history begins at rollout. Existing runs can supply limited earlier history. Missing observations cannot establish that a resource has never been used.
- The scheduler refreshes Knowledge Store at 02:00 UTC and Tables and Files at 02:10 UTC, also on startup. Averages use observed days. Check the snapshot date and coverage before comparing periods. Archive bytes include retained audit and workflow payload segments archived by the end of the selected period. Expired segments disappear from historical totals.
- With unrestricted reporting access and all organizations selected, `bifrost reports storage --kind database --json` shows current physical sizes including indexes and TOAST. A database scan cannot identify which customer Table someone used.
- `bifrost reports reconciliation --json` lists file metadata with a missing or inactive owner, a scope mismatch or an unknown size. It does not compare provider objects against the catalog. Investigate flagged locations before taking any action.
- Reports return live observations. Rows can change between pages. Missing prices, retention and activity gaps can affect historical totals. Use these views to investigate usage. An invoice needs a separately reconciled and frozen billing period.
