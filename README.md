# PostHog Engineering Impact Dashboard

One-page Streamlit dashboard ranking the top 5 most impactful PostHog engineers from recent merged PR and review evidence.

## Method

Impact is modeled as evidence-weighted GitHub impact, not raw activity:

- `45%` shipped outcome value
- `35%` risk reduction / hard problem solving
- `20%` force multiplier from meaningful non-self PR reviews

Each merged PR receives:

```text
pr_value = outcome_type_points * product_area_multiplier * demand_signal_multiplier * confidence
```

The dashboard shows the strongest PR evidence, impacted areas, and score breakdown for each top engineer so the ranking is auditable.
Use the sidebar date range filter to recompute the leaderboard for a specific merge window.

The included analysis currently covers `7,528` merged PRs from `2026-02-16` onward. The full PR population is collected with GitHub Search; the highest-signal `1,400` PRs are enriched with file-path and review evidence for stronger explanations and force-multiplier scoring. The deployed JSON includes compact scored PR rows and review-contribution rows so date filtering does not call GitHub at page load.

## Reproduce

```bash
python3.10 fetch_posthog_data.py --since 2026-02-16T00:00:00Z
python3.10 analyze_impact.py
python3.10 -m streamlit run app.py
```

`fetch_posthog_data.py` expects `GITHUB_KEY` in `.env` or the shell environment.

## Streamlit Cloud

Deploy this folder as a Streamlit app with:

- main file: `app.py`
- Python: `runtime.txt`
- dependencies: `requirements.txt`

The app reads `data/impact_analysis.json` at startup and does not call GitHub during page load.
