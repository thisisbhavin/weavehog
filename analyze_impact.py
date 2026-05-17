#!/usr/bin/env python3
"""Score PostHog engineering impact from fetched GitHub PR data."""

import argparse
import json
import math
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path


WEIGHTS = {
    "shipped_outcome": 0.45,
    "risk_reduction": 0.35,
    "force_multiplier": 0.20,
}

BOT_MARKERS = (
    "[bot]",
    "bot",
    "github-actions",
    "renovate",
    "dependabot",
    "posthog-bot",
    "vercel",
)

OUTCOME_RULES = [
    (
        "security",
        8.5,
        (
            "security",
            "permission",
            "permissions",
            "auth",
            "oauth",
            "saml",
            "csrf",
            "xss",
            "vulnerab",
            "secret",
        ),
    ),
    (
        "performance",
        8.0,
        (
            "performance",
            "perf",
            "optimize",
            "optimise",
            "slow",
            "latency",
            "speed",
            "cache",
            "caching",
        ),
    ),
    (
        "reliability/infra",
        7.5,
        (
            "reliability",
            "infra",
            "incident",
            "oncall",
            "deploy",
            "deployment",
            "ci",
            "flake",
            "celery",
            "kafka",
            "worker",
            "queue",
            "retry",
            "timeout",
            "terraform",
            "helm",
            "kubernetes",
        ),
    ),
    (
        "migration/data correctness",
        7.2,
        (
            "migration",
            "migrate",
            "backfill",
            "schema",
            "correctness",
            "deduplicate",
            "dedupe",
            "consistency",
            "data loss",
        ),
    ),
    (
        "feature/customer outcome",
        7.0,
        (
            "add",
            "new",
            "support",
            "enable",
            "introduce",
            "implement",
            "feat",
            "feature",
            "launch",
            "dashboard",
            "insight",
            "experiment",
            "flag",
            "billing",
            "api",
        ),
    ),
    (
        "bug fix",
        6.2,
        (
            "fix",
            "bug",
            "broken",
            "regression",
            "incorrect",
            "error",
            "crash",
            "failure",
            "fail",
            "issue",
            "edge case",
        ),
    ),
    (
        "refactor/quality",
        4.2,
        (
            "refactor",
            "cleanup",
            "clean up",
            "simplify",
            "rename",
            "typing",
            "types",
            "deprecate",
            "remove dead",
        ),
    ),
    (
        "maintenance",
        3.0,
        (
            "chore",
            "bump",
            "upgrade",
            "dependency",
            "dependencies",
            "version",
            "lint",
            "format",
        ),
    ),
    (
        "docs",
        2.0,
        (
            "docs",
            "documentation",
            "readme",
            "handbook",
        ),
    ),
]

AREA_RULES = [
    (
        "analytics/query engine",
        1.35,
        (
            "hogql",
            "queries",
            "query",
            "clickhouse",
            "insight",
            "trends",
            "funnels",
            "retention",
            "persons",
            "events",
            "cohort",
        ),
    ),
    (
        "ingestion/events pipeline",
        1.35,
        (
            "plugin-server",
            "ingestion",
            "capture",
            "kafka",
            "batch_exports",
            "events_pipeline",
            "consumer",
            "producer",
        ),
    ),
    (
        "feature flags/experiments",
        1.30,
        (
            "feature_flag",
            "feature flag",
            "flags",
            "experiment",
            "experiments",
            "early_access",
        ),
    ),
    (
        "data correctness/migrations",
        1.30,
        (
            "migration",
            "migrations",
            "backfill",
            "schema",
            "models",
            "data loss",
            "correctness",
        ),
    ),
    (
        "infra/reliability",
        1.25,
        (
            ".github",
            "docker",
            "helm",
            "terraform",
            "kubernetes",
            "ci",
            "celery",
            "worker",
            "deploy",
            "infra",
        ),
    ),
    (
        "session replay",
        1.25,
        (
            "session_replay",
            "session replay",
            "recording",
            "recordings",
            "rrweb",
        ),
    ),
    (
        "billing/revenue",
        1.20,
        (
            "billing",
            "stripe",
            "subscription",
            "license",
            "plans",
            "revenue",
        ),
    ),
    (
        "product frontend",
        1.10,
        (
            "frontend/src/scenes",
            "frontend/src/lib",
            "lemon",
            "dashboard",
            "insight",
        ),
    ),
    (
        "testing/developer experience",
        1.05,
        (
            "test",
            "tests",
            "pytest",
            "jest",
            "playwright",
            "storybook",
            "mypy",
        ),
    ),
    (
        "docs/education",
        0.75,
        (
            "docs",
            "documentation",
            "readme",
            "handbook",
        ),
    ),
]

URGENCY_TERMS = (
    "customer",
    "support",
    "urgent",
    "incident",
    "oncall",
    "regression",
    "broken",
    "escalat",
    "hotfix",
)


def as_nodes(connection):
    if not isinstance(connection, dict):
        return []
    return connection.get("nodes") or []


def total_count(connection):
    if not isinstance(connection, dict):
        return 0
    return connection.get("totalCount") or 0


def login_of(actor):
    if not actor:
        return None
    return actor.get("login")


def is_bot(login):
    if not login:
        return True
    lower = login.lower()
    return any(marker in lower for marker in BOT_MARKERS)


def labels(pr):
    return [node["name"] for node in as_nodes(pr.get("labels")) if node.get("name")]


def files(pr):
    return [node["path"] for node in as_nodes(pr.get("files")) if node.get("path")]


def combined_text(pr):
    parts = [
        pr.get("title") or "",
        pr.get("body") or "",
        " ".join(labels(pr)),
        " ".join(files(pr)),
    ]
    return " ".join(parts).lower()


def semantic_text(pr):
    parts = [
        pr.get("title") or "",
        pr.get("body") or "",
        " ".join(labels(pr)),
    ]
    return " ".join(parts).lower()


def short_semantic_text(pr):
    parts = [
        pr.get("title") or "",
        " ".join(labels(pr)),
    ]
    return " ".join(parts).lower()


def docs_only(changed_files):
    if not changed_files:
        return False
    doc_extensions = (".md", ".mdx", ".rst", ".txt")
    doc_prefixes = ("docs/", "handbook/", "contents/", "readme", "frontend/src/lib/components/Docs")
    code_like = 0
    for path in changed_files:
        lower = path.lower()
        if lower.endswith(doc_extensions) or lower.startswith(doc_prefixes):
            continue
        code_like += 1
    return code_like == 0


def keyword_matches(text, terms):
    matches = set()
    for term in terms:
        escaped = re.escape(term)
        if re.search(r"(?<![a-z0-9_]){}(?![a-z0-9_])".format(escaped), text):
            matches.add(term)
    return sorted(matches)


def classify_outcome(pr):
    text = short_semantic_text(pr)
    changed_files = files(pr)
    if docs_only(changed_files):
        return {
            "type": "docs",
            "points": 2.0,
            "matched_terms": ["docs-only files"],
        }

    candidates = []
    for outcome_type, points, terms in OUTCOME_RULES:
        matches = keyword_matches(text, terms)
        if matches:
            candidates.append((points, outcome_type, matches))

    if not candidates:
        return {
            "type": "unclassified maintenance",
            "points": 3.5,
            "matched_terms": [],
        }

    points, outcome_type, matches = max(candidates, key=lambda item: item[0])
    return {
        "type": outcome_type,
        "points": points,
        "matched_terms": matches[:8],
    }


def classify_area(pr):
    text = combined_text(pr)
    changed_files = files(pr)
    matched = []
    for area, multiplier, terms in AREA_RULES:
        matches = keyword_matches(text, terms)
        if matches:
            matched.append({"area": area, "multiplier": multiplier, "matched_terms": matches[:6]})

    if not matched:
        return {
            "areas": [{"area": "general product/codebase", "multiplier": 1.0, "matched_terms": []}],
            "multiplier": 1.0,
        }

    matched.sort(key=lambda row: row["multiplier"], reverse=True)
    multiplier = matched[0]["multiplier"]
    if docs_only(changed_files):
        multiplier = min(multiplier, 0.75)
    return {"areas": matched[:4], "multiplier": multiplier}


def demand_signal(pr):
    text = combined_text(pr)
    label_text = " ".join(labels(pr)).lower()
    comments_count = total_count(pr.get("comments"))
    reviews_count = total_count(pr.get("reviews"))

    multiplier = 1.0
    reasons = []

    if re.search(r"(fixes|closes|resolves)\s+#\d+", text) or "github.com/posthog/posthog/issues/" in text:
        multiplier += 0.10
        reasons.append("linked issue")
    elif re.search(r"#\d+", pr.get("body") or ""):
        multiplier += 0.05
        reasons.append("issue reference")

    if any(term in label_text for term in ("bug", "regression", "high priority", "customer", "support")):
        multiplier += 0.10
        reasons.append("priority/customer label")

    urgency = keyword_matches(text, URGENCY_TERMS)
    if urgency:
        multiplier += 0.10
        reasons.append("urgency terms: {}".format(", ".join(urgency[:3])))

    if reviews_count >= 4 or comments_count >= 6:
        multiplier += 0.08
        reasons.append("high review/discussion activity")
    elif reviews_count >= 2 or comments_count >= 3:
        multiplier += 0.04
        reasons.append("moderate review/discussion activity")

    return {"multiplier": min(multiplier, 1.35), "reasons": reasons}


def confidence_score(pr, outcome, area):
    score = 0.55
    reasons = []

    if outcome["matched_terms"]:
        score += 0.12
        reasons.append("title/body/file keywords")
    if labels(pr):
        score += 0.08
        reasons.append("labels")
    if (pr.get("body") or "").strip() and len(pr.get("body") or "") > 120:
        score += 0.08
        reasons.append("descriptive PR body")
    if files(pr):
        score += 0.09
        reasons.append("changed file paths")
    if area["areas"] and area["areas"][0]["area"] != "general product/codebase":
        score += 0.08
        reasons.append("clear product/system area")

    return {"score": min(score, 1.0), "reasons": reasons}


def risk_weight(pr, outcome, area):
    outcome_type = outcome["type"]
    area_names = {row["area"] for row in area["areas"]}
    high_risk_areas = {
        "analytics/query engine",
        "ingestion/events pipeline",
        "feature flags/experiments",
        "data correctness/migrations",
        "infra/reliability",
        "session replay",
        "billing/revenue",
    }

    if outcome_type in {"security", "performance", "reliability/infra", "migration/data correctness"}:
        return 1.0
    if outcome_type == "bug fix" and area_names & high_risk_areas:
        return 0.70
    if outcome_type in {"refactor/quality", "maintenance"} and area_names & high_risk_areas:
        return 0.35
    if outcome_type == "bug fix":
        return 0.45
    return 0.0


def classify_pr(pr):
    outcome = classify_outcome(pr)
    area = classify_area(pr)
    demand = demand_signal(pr)
    confidence = confidence_score(pr, outcome, area)
    value = outcome["points"] * area["multiplier"] * demand["multiplier"] * confidence["score"]
    risk = risk_weight(pr, outcome, area)

    return {
        "number": pr["number"],
        "title": pr.get("title") or "",
        "url": pr.get("url"),
        "author": login_of(pr.get("author")),
        "merged_at": pr.get("mergedAt"),
        "outcome_type": outcome["type"],
        "outcome_points": outcome["points"],
        "outcome_terms": outcome["matched_terms"],
        "areas": area["areas"],
        "product_area_multiplier": area["multiplier"],
        "demand_signal_multiplier": demand["multiplier"],
        "demand_signal_reasons": demand["reasons"],
        "confidence": confidence["score"],
        "confidence_reasons": confidence["reasons"],
        "risk_weight": risk,
        "pr_value": value,
        "review_count": total_count(pr.get("reviews")),
        "comment_count": total_count(pr.get("comments")),
        "changed_files_total": total_count(pr.get("files")) or pr.get("changedFiles"),
        "sample_files": files(pr)[:8],
    }


def review_credit(review):
    state = review.get("state") or ""
    body = (review.get("body") or "").strip()
    comment_count = total_count(review.get("comments"))
    body_len = len(body)

    if state == "CHANGES_REQUESTED":
        credit = 0.20
    elif state in {"APPROVED", "COMMENTED"}:
        credit = 0.12
    else:
        credit = 0.05

    if body_len > 250 or comment_count >= 3:
        credit = max(credit, 0.25)
    elif body_len > 80 or comment_count >= 1:
        credit = max(credit, 0.18)

    if state == "APPROVED" and body_len < 40 and comment_count == 0:
        credit = 0.05

    return min(credit, 0.30)


def engineer_record(login):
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


def normalize_component(engineers, component):
    values = {login: record["raw"][component] for login, record in engineers.items()}
    max_value = max((math.log1p(value) for value in values.values()), default=0.0)
    if max_value <= 0:
        return {login: 0.0 for login in values}
    return {login: 100.0 * math.log1p(value) / max_value for login, value in values.items()}


def summarize_why(record):
    top_areas = [area for area, _ in record["area_counter"].most_common(3)]
    top_outcomes = [outcome for outcome, _ in record["outcome_counter"].most_common(2)]
    raw = record["raw"]
    parts = []

    if raw["shipped_outcome"] > 0:
        parts.append(
            "shipped {} evidence-weighted merged PRs".format(record["authored_pr_count"])
        )
    if top_areas:
        parts.append("concentrated in {}".format(", ".join(top_areas)))
    if raw["risk_reduction"] > raw["shipped_outcome"] * 0.35:
        parts.append("with a strong risk-reduction signal")
    if raw["force_multiplier"] > 0:
        parts.append(
            "and multiplied others' work through {} meaningful reviewed PRs".format(
                record["reviewed_pr_count"]
            )
        )
    if top_outcomes:
        parts.append("main outcomes: {}".format(", ".join(top_outcomes)))

    if not parts:
        return "Insufficient qualifying evidence in this 90-day window."
    sentence = "; ".join(parts)
    return sentence[0].upper() + sentence[1:] + "."


def build_analysis(raw):
    engineers = {}
    pr_scores = []
    review_contributions = []
    review_impacts = defaultdict(lambda: {"credit": 0.0, "states": set(), "comments": 0, "body_chars": 0})

    for pr in raw["pull_requests"]:
        pr_info = classify_pr(pr)
        author = pr_info["author"]
        if author and not is_bot(author):
            record = engineers.setdefault(author, engineer_record(author))
            record["raw"]["shipped_outcome"] += pr_info["pr_value"]
            record["raw"]["risk_reduction"] += pr_info["pr_value"] * pr_info["risk_weight"]
            record["authored_pr_count"] += 1
            record["authored_prs"].append(pr_info)
            for area in pr_info["areas"]:
                record["area_counter"][area["area"]] += pr_info["pr_value"]
            record["outcome_counter"][pr_info["outcome_type"]] += pr_info["pr_value"]

        for review in as_nodes(pr.get("reviews")):
            reviewer = login_of(review.get("author"))
            if not reviewer or is_bot(reviewer) or reviewer == author:
                continue
            credit = review_credit(review)
            key = (reviewer, pr_info["number"])
            item = review_impacts[key]
            item["credit"] = min(0.30, item["credit"] + credit)
            item["states"].add(review.get("state") or "UNKNOWN")
            item["comments"] += total_count(review.get("comments"))
            item["body_chars"] += len((review.get("body") or "").strip())
            item["pr"] = pr_info

        pr_scores.append(pr_info)

    for (reviewer, _pr_number), impact in review_impacts.items():
        record = engineers.setdefault(reviewer, engineer_record(reviewer))
        pr_info = impact["pr"]
        weighted_value = pr_info["pr_value"] * impact["credit"]
        record["raw"]["force_multiplier"] += weighted_value
        record["reviewed_pr_count"] += 1
        reviewed = {
            "number": pr_info["number"],
            "title": pr_info["title"],
            "url": pr_info["url"],
            "author": pr_info["author"],
            "reviewer": reviewer,
            "merged_at": pr_info["merged_at"],
            "outcome_type": pr_info["outcome_type"],
            "areas": pr_info["areas"],
            "pr_value": pr_info["pr_value"],
            "review_credit": impact["credit"],
            "force_value": weighted_value,
            "states": sorted(impact["states"]),
            "review_comments": impact["comments"],
            "review_body_chars": impact["body_chars"],
        }
        record["reviewed_prs"].append(reviewed)
        review_contributions.append(reviewed)
        for area in pr_info["areas"]:
            record["area_counter"][area["area"]] += weighted_value

    normalized = {
        component: normalize_component(engineers, component)
        for component in WEIGHTS
    }

    output_engineers = []
    for login, record in engineers.items():
        component_scores = {
            component: normalized[component][login]
            for component in WEIGHTS
        }
        overall = sum(component_scores[component] * weight for component, weight in WEIGHTS.items())
        authored = sorted(record["authored_prs"], key=lambda item: item["pr_value"], reverse=True)
        reviewed = sorted(record["reviewed_prs"], key=lambda item: item["force_value"], reverse=True)
        area_breakdown = [
            {"area": area, "value": value}
            for area, value in record["area_counter"].most_common(6)
        ]
        outcome_breakdown = [
            {"outcome": outcome, "value": value}
            for outcome, value in record["outcome_counter"].most_common(6)
        ]
        output_engineers.append(
            {
                "login": login,
                "overall_score": overall,
                "component_scores": component_scores,
                "raw": record["raw"],
                "authored_pr_count": record["authored_pr_count"],
                "reviewed_pr_count": record["reviewed_pr_count"],
                "top_authored_prs": authored[:8],
                "top_reviewed_prs": reviewed[:8],
                "area_breakdown": area_breakdown,
                "outcome_breakdown": outcome_breakdown,
                "why": summarize_why(record),
            }
        )

    output_engineers.sort(key=lambda item: item["overall_score"], reverse=True)
    for idx, engineer in enumerate(output_engineers, start=1):
        engineer["rank"] = idx

    pr_scores.sort(key=lambda item: item["pr_value"], reverse=True)
    return {
        "metadata": {
            **raw["metadata"],
            "analyzed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "engineer_count": len(output_engineers),
            "scoring_weights": WEIGHTS,
            "methodology": {
                "pr_value": "outcome_type_points * product_area_multiplier * demand_signal_multiplier * confidence",
                "shipped_outcome_raw": "sum(pr_value for authored merged PRs)",
                "risk_reduction_raw": "sum(pr_value * risk_weight for authored merged PRs)",
                "force_multiplier_raw": "sum(reviewed_pr_value * review_credit for meaningful non-self reviews)",
                "normalization": "Each raw component uses log1p normalization to a 0-100 scale before weighted averaging.",
                "caveat": "This is an evidence-weighted GitHub model, not a complete measure of human impact.",
            },
        },
        "engineers": output_engineers,
        "scored_pull_requests": pr_scores,
        "review_contributions": sorted(
            review_contributions,
            key=lambda item: item["force_value"],
            reverse=True,
        ),
        "top_prs": pr_scores[:25],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="data/posthog_prs_raw.json")
    parser.add_argument("--output", default="data/impact_analysis.json")
    args = parser.parse_args()

    raw = json.loads(Path(args.input).read_text())
    analysis = build_analysis(raw)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(analysis, indent=2))
    print(
        "wrote {} engineers and {} PRs to {}".format(
            analysis["metadata"]["engineer_count"],
            analysis["metadata"]["kept_merged_prs"],
            output,
        )
    )


if __name__ == "__main__":
    main()
