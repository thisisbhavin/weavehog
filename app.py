#!/usr/bin/env python3
"""Streamlit dashboard for PostHog engineering impact analysis."""

import html
import json
import math
from collections import Counter
from datetime import datetime
from pathlib import Path

import streamlit as st


DATA_PATH = Path("data/impact_analysis.json")
DEFAULT_WEIGHTS = {
    "shipped_outcome": 0.45,
    "risk_reduction": 0.35,
    "force_multiplier": 0.20,
}
COMPONENT_HELP = {
    "shipped_outcome": "Value of merged PRs this engineer authored.",
    "risk_reduction": "Credit for work that reduced reliability, security, performance, data, or infra risk.",
    "force_multiplier": "Credit for meaningful non-self reviews that helped important PRs ship.",
}


st.set_page_config(
    page_title="PostHog Engineering Impact",
    layout="wide",
    initial_sidebar_state="collapsed",
)


CSS = """
<style>
    .block-container {
        padding-top: 3.4rem;
        padding-bottom: 1.2rem;
        max-width: 1400px;
    }
    h1, h2, h3 {
        letter-spacing: 0;
    }
    .impact-header {
        display: flex;
        justify-content: space-between;
        gap: 1rem;
        align-items: flex-start;
        border-bottom: 1px solid #e7e2d9;
        padding-bottom: .75rem;
        margin-bottom: .8rem;
    }
    .impact-title {
        font-size: 1.9rem;
        line-height: 1.1;
        font-weight: 760;
        color: #231f20;
    }
    .impact-subtitle {
        color: #5d5550;
        font-size: .95rem;
        max-width: 820px;
        margin-top: .35rem;
    }
    .meta-pill {
        display: inline-block;
        border: 1px solid #ddd4c8;
        border-radius: 7px;
        padding: .32rem .48rem;
        margin: .1rem .12rem;
        font-size: .78rem;
        color: #4c4641;
        background: #fbfaf7;
        white-space: nowrap;
    }
    .rank-card {
        border: 1px solid #ded8cf;
        border-radius: 8px;
        padding: .75rem;
        background: #fffdf9;
        min-height: 138px;
    }
    .rank-line {
        display: flex;
        justify-content: space-between;
        gap: .75rem;
        align-items: baseline;
    }
    .rank-name {
        font-size: 1.05rem;
        font-weight: 740;
        color: #241f1d;
    }
    .rank-score {
        font-size: 1.4rem;
        font-weight: 780;
        color: #0d5c63;
    }
    .component {
        display: grid;
        grid-template-columns: 7.2rem 1fr 2.7rem;
        gap: .45rem;
        align-items: center;
        margin: .48rem 0;
        font-size: .76rem;
        color: #4b4642;
    }
    .component-label {
        display: inline-flex;
        align-items: center;
        gap: .3rem;
        white-space: nowrap;
    }
    .info-icon {
        position: relative;
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: .92rem;
        height: .92rem;
        border: 1px solid #b9afa4;
        border-radius: 999px;
        color: #5f5750;
        background: #fbfaf7;
        font-size: .62rem;
        font-weight: 760;
        cursor: help;
    }
    .info-tooltip {
        position: relative;
        display: inline-flex;
    }
    .tooltip-text {
        visibility: hidden;
        opacity: 0;
        position: absolute;
        z-index: 1000;
        left: 50%;
        bottom: 1.35rem;
        transform: translateX(-50%);
        width: 12rem;
        border: 1px solid #d5cabe;
        border-radius: 7px;
        padding: .45rem .5rem;
        background: #231f20;
        color: #fffdf9;
        box-shadow: 0 8px 24px rgba(35, 31, 32, .18);
        font-size: .72rem;
        line-height: 1.25;
        white-space: normal;
        text-align: left;
        transition: opacity .12s ease;
    }
    .info-tooltip:hover .tooltip-text {
        visibility: visible;
        opacity: 1;
    }
    div[data-testid="stSelectbox"] div[data-baseweb="select"] > div {
        border-radius: 8px !important;
        border-color: #231f20 !important;
    }
    div[data-testid="stSelectbox"] div[data-baseweb="select"] input {
        border-radius: 8px !important;
    }
    .bar-bg {
        height: .5rem;
        background: #eee7de;
        border-radius: 999px;
        overflow: hidden;
    }
    .bar-fill {
        height: 100%;
        background: linear-gradient(90deg, #0d5c63, #43a08d);
        border-radius: 999px;
    }
    .evidence-link {
        font-size: .78rem;
        line-height: 1.28;
        margin: .25rem 0;
    }
    .small-muted {
        color: #776e67;
        font-size: .76rem;
    }
    .method-box {
        border: 1px solid #ded8cf;
        border-radius: 8px;
        padding: .75rem;
        background: #fbfaf7;
    }
    .method-box ul {
        margin: .15rem 0 .15rem 1rem;
        padding: 0;
    }
    .method-box li {
        margin: .35rem 0;
        line-height: 1.35;
    }
</style>
"""


def load_data():
    if not DATA_PATH.exists():
        st.error("Missing data/impact_analysis.json. Run fetch_posthog_data.py, then analyze_impact.py.")
        st.stop()
    return json.loads(DATA_PATH.read_text())


def esc(value):
    return html.escape(str(value or ""))


def fmt(value, digits=1):
    return f"{float(value):.{digits}f}"


def norm_weights(shipped, risk, force):
    total = shipped + risk + force
    if total <= 0:
        return DEFAULT_WEIGHTS
    return {
        "shipped_outcome": shipped / total,
        "risk_reduction": risk / total,
        "force_multiplier": force / total,
    }


def parse_date(value):
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).date()


def data_date_bounds(data):
    dates = [
        parse_date(pr.get("merged_at"))
        for pr in data.get("scored_pull_requests", [])
        if pr.get("merged_at")
    ]
    dates = [item for item in dates if item is not None]
    if dates:
        return min(dates), max(dates)
    since = parse_date(data["metadata"]["since"])
    analyzed = parse_date(data["metadata"]["analyzed_at"])
    return since, analyzed


def empty_record(login):
    return {
        "login": login,
        "raw": {
            "shipped_outcome": 0.0,
            "risk_reduction": 0.0,
            "force_multiplier": 0.0,
        },
        "authored_pr_count": 0,
        "reviewed_pr_count": 0,
        "authored_prs": [],
        "reviewed_prs": [],
        "area_counter": Counter(),
        "outcome_counter": Counter(),
    }


def normalize_records(records, component):
    max_value = max(
        (math.log1p(record["raw"][component]) for record in records.values()),
        default=0.0,
    )
    if max_value <= 0:
        return {login: 0.0 for login in records}
    return {
        login: 100.0 * math.log1p(record["raw"][component]) / max_value
        for login, record in records.items()
    }


def summarize_window_record(record):
    top_areas = [area for area, _ in record["area_counter"].most_common(3)]
    top_outcomes = [outcome for outcome, _ in record["outcome_counter"].most_common(2)]
    raw = record["raw"]
    parts = []

    if record["authored_pr_count"]:
        parts.append(f"shipped {record['authored_pr_count']} evidence-weighted merged PRs")
    if top_areas:
        parts.append("concentrated in " + ", ".join(top_areas))
    if raw["shipped_outcome"] and raw["risk_reduction"] > raw["shipped_outcome"] * 0.35:
        parts.append("with a strong risk-reduction signal")
    if record["reviewed_pr_count"]:
        parts.append(f"and multiplied others' work through {record['reviewed_pr_count']} meaningful reviewed PRs")
    if top_outcomes:
        parts.append("main outcomes: " + ", ".join(top_outcomes))

    if not parts:
        return "Insufficient qualifying evidence in this window."
    sentence = "; ".join(parts)
    return sentence[0].upper() + sentence[1:] + "."


def aggregate_engineers_for_window(data, start_date, end_date, weights):
    if not data.get("scored_pull_requests"):
        return with_interactive_scores(data["engineers"], weights), data["metadata"]["kept_merged_prs"]

    records = {}
    window_pr_count = 0

    for pr in data["scored_pull_requests"]:
        merged_date = parse_date(pr.get("merged_at"))
        if not merged_date or merged_date < start_date or merged_date > end_date:
            continue
        window_pr_count += 1
        author = pr.get("author")
        if not author:
            continue
        record = records.setdefault(author, empty_record(author))
        pr_value = float(pr.get("pr_value") or 0)
        risk_weight = float(pr.get("risk_weight") or 0)
        record["raw"]["shipped_outcome"] += pr_value
        record["raw"]["risk_reduction"] += pr_value * risk_weight
        record["authored_pr_count"] += 1
        record["authored_prs"].append(pr)
        record["outcome_counter"][pr.get("outcome_type") or "unknown"] += pr_value
        for area in pr.get("areas", []):
            record["area_counter"][area["area"]] += pr_value

    for review in data.get("review_contributions", []):
        merged_date = parse_date(review.get("merged_at"))
        if not merged_date or merged_date < start_date or merged_date > end_date:
            continue
        reviewer = review.get("reviewer")
        if not reviewer:
            continue
        record = records.setdefault(reviewer, empty_record(reviewer))
        force_value = float(review.get("force_value") or 0)
        record["raw"]["force_multiplier"] += force_value
        record["reviewed_pr_count"] += 1
        record["reviewed_prs"].append(review)
        for area in review.get("areas", []):
            record["area_counter"][area["area"]] += force_value

    normalized = {
        component: normalize_records(records, component)
        for component in DEFAULT_WEIGHTS
    }
    engineers = []
    for login, record in records.items():
        component_scores = {
            component: normalized[component][login]
            for component in DEFAULT_WEIGHTS
        }
        authored = sorted(record["authored_prs"], key=lambda item: item["pr_value"], reverse=True)
        reviewed = sorted(record["reviewed_prs"], key=lambda item: item["force_value"], reverse=True)
        overall = sum(component_scores[key] * DEFAULT_WEIGHTS[key] for key in DEFAULT_WEIGHTS)
        interactive = sum(component_scores[key] * weights[key] for key in weights)
        engineers.append(
            {
                "login": login,
                "overall_score": overall,
                "interactive_score": interactive,
                "component_scores": component_scores,
                "raw": record["raw"],
                "authored_pr_count": record["authored_pr_count"],
                "reviewed_pr_count": record["reviewed_pr_count"],
                "top_authored_prs": authored[:8],
                "top_reviewed_prs": reviewed[:8],
                "area_breakdown": [
                    {"area": area, "value": value}
                    for area, value in record["area_counter"].most_common(6)
                ],
                "outcome_breakdown": [
                    {"outcome": outcome, "value": value}
                    for outcome, value in record["outcome_counter"].most_common(6)
                ],
                "why": summarize_window_record(record),
            }
        )

    engineers.sort(key=lambda item: item["interactive_score"], reverse=True)
    for idx, engineer in enumerate(engineers, start=1):
        engineer["rank"] = idx
    return engineers, window_pr_count


def with_interactive_scores(engineers, weights):
    scored = []
    for engineer in engineers:
        scores = engineer["component_scores"]
        overall = sum(scores[key] * weights[key] for key in weights)
        row = dict(engineer)
        row["interactive_score"] = overall
        scored.append(row)
    return sorted(scored, key=lambda item: item["interactive_score"], reverse=True)


def component_bar(label, value, help_text):
    width = max(0, min(100, float(value)))
    return (
        '<div class="component">'
        '<span class="component-label">'
        f"<span>{esc(label)}</span>"
        '<span class="info-tooltip">'
        '<span class="info-icon">i</span>'
        f'<span class="tooltip-text">{esc(help_text)}</span>'
        "</span>"
        "</span>"
        '<span class="bar-bg">'
        f'<span class="bar-fill" style="display:block;width:{width:.1f}%"></span>'
        "</span>"
        f"<span>{width:.0f}</span>"
        "</div>"
    )


def why_bullet_items(engineer):
    bullets = []
    areas = [row["area"] for row in engineer.get("area_breakdown", [])[:3]]
    outcomes = [row["outcome"] for row in engineer.get("outcome_breakdown", [])[:2]]
    raw = engineer.get("raw", {})

    if engineer.get("authored_pr_count"):
        bullets.append(f"Shipped {engineer['authored_pr_count']} evidence-weighted merged PRs.")
    if areas:
        bullets.append("Concentrated in " + ", ".join(areas) + ".")
    if raw.get("shipped_outcome") and raw.get("risk_reduction", 0) > raw["shipped_outcome"] * 0.35:
        bullets.append("Had a strong risk-reduction signal.")
    if engineer.get("reviewed_pr_count"):
        bullets.append(f"Multiplied others' work through {engineer['reviewed_pr_count']} meaningful reviewed PRs.")
    if outcomes:
        bullets.append("Main outcomes: " + ", ".join(outcomes) + ".")

    return bullets or ["Insufficient qualifying evidence in this window."]


def render_bullets(items):
    return "\n".join(f"- {item}" for item in items)


def top_pr_links(prs, limit=2):
    if not prs:
        return '<div class="small-muted">No authored PR evidence in this window.</div>'
    chunks = []
    for pr in prs[:limit]:
        title = esc(pr["title"])
        number = esc(pr["number"])
        url = esc(pr["url"])
        outcome = esc(pr["outcome_type"])
        value = fmt(pr["pr_value"])
        chunks.append(
            '<div class="evidence-link">'
            f'<a href="{url}" target="_blank">#{number} {title}</a>'
            f'<div class="small-muted">{outcome} · PR value {value}</div>'
            "</div>"
        )
    return "".join(chunks)


def rank_card(engineer, rank):
    scores = engineer["component_scores"]
    html_card = f"""
    <div class="rank-card">
        <div class="rank-line">
            <div class="rank-name">#{rank} {esc(engineer["login"])}</div>
            <div class="rank-score">{fmt(engineer["interactive_score"])}</div>
        </div>
        {component_bar("Shipped", scores["shipped_outcome"], COMPONENT_HELP["shipped_outcome"])}
        {component_bar("Risk", scores["risk_reduction"], COMPONENT_HELP["risk_reduction"])}
        {component_bar("Multiplier", scores["force_multiplier"], COMPONENT_HELP["force_multiplier"])}
    </div>
    """
    st.markdown(html_card, unsafe_allow_html=True)


def pr_markdown(pr):
    areas = ", ".join(area["area"] for area in pr.get("areas", [])[:2])
    demand = ", ".join(pr.get("demand_signal_reasons") or ["no extra demand signal"])
    confidence = ", ".join(pr.get("confidence_reasons") or ["limited evidence"])
    return (
        f"[#{pr['number']} {pr['title']}]({pr['url']})  \n"
        f"`{pr['outcome_type']}` · value `{fmt(pr['pr_value'])}` · risk weight `{fmt(pr['risk_weight'])}`  \n"
        f"Area: {areas or 'general'} · Demand: {demand} · Confidence: {confidence}"
    )


def reviewed_markdown(pr):
    areas = ", ".join(area["area"] for area in pr.get("areas", [])[:2])
    states = ", ".join(pr.get("states") or [])
    return (
        f"[#{pr['number']} {pr['title']}]({pr['url']}) by `{pr['author']}`  \n"
        f"Review credit `{fmt(pr['review_credit'], 2)}` · force value `{fmt(pr['force_value'])}` · states `{states}`  \n"
        f"Area: {areas or 'general'}"
    )


data = load_data()
metadata = data["metadata"]
min_data_date, max_data_date = data_date_bounds(data)

st.markdown(CSS, unsafe_allow_html=True)

with st.sidebar:
    st.header("Controls")
    selected_dates = st.date_input(
        "Merged PR date range",
        value=(min_data_date, max_data_date),
        min_value=min_data_date,
        max_value=max_data_date,
    )
    if isinstance(selected_dates, tuple) and len(selected_dates) == 2:
        start_date, end_date = selected_dates
    elif isinstance(selected_dates, tuple) and len(selected_dates) == 1:
        start_date = end_date = selected_dates[0]
    elif isinstance(selected_dates, tuple):
        start_date, end_date = min_data_date, max_data_date
    else:
        start_date = end_date = selected_dates
    if start_date > end_date:
        start_date, end_date = end_date, start_date
    shipped_weight = st.slider("Shipped outcome emphasis", 0, 100, 45)
    risk_weight = st.slider("Risk reduction emphasis", 0, 100, 35)
    force_weight = st.slider("Force multiplier emphasis", 0, 100, 20)
    weights = norm_weights(shipped_weight, risk_weight, force_weight)
    min_confidence = st.slider("Minimum PR confidence shown in evidence", 0.55, 1.0, 0.55, 0.05)
    st.caption("Date range and emphasis recompute the ranking from scored PR/review evidence.")

engineers, window_pr_count = aggregate_engineers_for_window(data, start_date, end_date, weights)
top_five = engineers[:5]

meta_html = "".join(
    [
        f'<span class="meta-pill">Repo: {esc(metadata["repo"])}</span>',
        f'<span class="meta-pill">Window PRs: {window_pr_count}</span>',
        f'<span class="meta-pill">All PRs: {metadata["kept_merged_prs"]}</span>',
        f'<span class="meta-pill">Window: {esc(start_date)} to {esc(end_date)}</span>',
        f'<span class="meta-pill">Generated: {esc(metadata["analyzed_at"][:10])}</span>',
    ]
)

st.markdown(
    f"""
    <div class="impact-header">
        <div>
            <div class="impact-title">PostHog engineering impact by selected window</div>
            <div class="impact-subtitle">
                Evidence-weighted ranking from merged PR outcomes, risk reduction in core systems,
                and meaningful non-self PR review leverage. Scores are explainable by PR evidence,
                not lines of code or commit volume.
            </div>
        </div>
        <div>{meta_html}</div>
    </div>
    """,
    unsafe_allow_html=True,
)

if not engineers:
    st.warning("No qualifying PR or review evidence in this selected date range.")
    st.stop()

cols = st.columns(5)
for idx, engineer in enumerate(top_five, start=1):
    with cols[idx - 1]:
        rank_card(engineer, idx)

left, right = st.columns([1.25, 1])

with left:
    selected_login = st.selectbox(
        "Inspect engineer evidence",
        [engineer["login"] for engineer in engineers],
        index=0,
    )
    selected = next(engineer for engineer in engineers if engineer["login"] == selected_login)
    st.subheader(f"Why {selected_login} ranked #{engineers.index(selected) + 1}")
    st.markdown(render_bullets(why_bullet_items(selected)))

    authored = [
        pr for pr in selected["top_authored_prs"]
        if float(pr.get("confidence", 0)) >= min_confidence
    ]
    st.markdown("**Strongest shipped PR evidence**")
    if authored:
        for pr in authored[:5]:
            st.markdown(pr_markdown(pr))
    else:
        st.caption("No authored PRs meet the current confidence filter.")

    if selected["top_reviewed_prs"]:
        with st.expander("Force multiplier review evidence", expanded=False):
            for pr in selected["top_reviewed_prs"][:5]:
                st.markdown(reviewed_markdown(pr))

with right:
    st.subheader("Score breakdown")
    st.metric("Current weighted score", fmt(selected["interactive_score"]))
    st.progress(selected["component_scores"]["shipped_outcome"] / 100, text="Shipped outcome")
    st.progress(selected["component_scores"]["risk_reduction"] / 100, text="Risk reduction")
    st.progress(selected["component_scores"]["force_multiplier"] / 100, text="Force multiplier")

    areas = selected["area_breakdown"][:5]
    if areas:
        st.markdown("**Impacted areas**")
        max_area = max(area["value"] for area in areas) or 1
        for area in areas:
            st.progress(area["value"] / max_area, text=area["area"])

    with st.expander("Methodology and audit notes", expanded=False):
        st.markdown(
            """
            <div class="method-box">
            <ul>
                <li><b>Shipped</b> rewards merged PRs that appear to deliver product or customer value.</li>
                <li><b>Risk</b> rewards work that makes core systems safer: reliability, performance, security, migrations, infra, and data correctness.</li>
                <li><b>Multiplier</b> rewards meaningful reviews on other people's important PRs. Bots and self-reviews are ignored.</li>
                <li>Scores are normalized inside the selected date window, so volume helps but does not automatically win.</li>
                <li>This is GitHub evidence, not a complete judgment of someone's total impact.</li>
            </ul>
            </div>
            """,
            unsafe_allow_html=True,
        )
