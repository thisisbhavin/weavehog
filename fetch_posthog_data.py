#!/usr/bin/env python3
"""Fetch recent merged PostHog PR data from GitHub GraphQL.

The output is intentionally raw-ish JSON. Scoring lives in analyze_impact.py so
the fetch step remains auditable and easy to rerun.
"""

import argparse
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path


GRAPHQL_URL = "https://api.github.com/graphql"
REST_SEARCH_URL = "https://api.github.com/search/issues"
REPO_OWNER = "PostHog"
REPO_NAME = "posthog"


QUERY = """
query FetchMergedPRs($owner: String!, $name: String!, $cursor: String, $pageSize: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequests(
      first: $pageSize
      after: $cursor
      states: MERGED
      orderBy: { field: UPDATED_AT, direction: DESC }
    ) {
      nodes {
        number
        title
        body
        url
        createdAt
        mergedAt
        updatedAt
        changedFiles
        additions
        deletions
        author {
          login
          __typename
        }
        labels(first: 30) {
          nodes {
            name
          }
        }
        files(first: 100) {
          totalCount
          nodes {
            path
            additions
            deletions
          }
        }
        comments(first: 50) {
          totalCount
          nodes {
            author {
              login
              __typename
            }
            body
            createdAt
          }
        }
        reviews(first: 100) {
          totalCount
          nodes {
            author {
              login
              __typename
            }
            state
            body
            createdAt
            submittedAt
            comments(first: 20) {
              totalCount
              nodes {
                author {
                  login
                  __typename
                }
                body
                path
              }
            }
          }
        }
      }
      pageInfo {
        hasNextPage
        endCursor
      }
    }
  }
  rateLimit {
    cost
    remaining
    resetAt
  }
}
"""

ENRICH_FRAGMENT = """
fragment PullRequestEvidence on PullRequest {
  number
  title
  body
  url
  createdAt
  mergedAt
  updatedAt
  changedFiles
  additions
  deletions
  author {
    login
    __typename
  }
  labels(first: 30) {
    nodes {
      name
    }
  }
  files(first: 100) {
    totalCount
    nodes {
      path
      additions
      deletions
    }
  }
  comments(first: 50) {
    totalCount
    nodes {
      author {
        login
        __typename
      }
      body
      createdAt
    }
  }
  reviews(first: 100) {
    totalCount
    nodes {
      author {
        login
        __typename
      }
      state
      body
      createdAt
      submittedAt
      comments(first: 20) {
        totalCount
        nodes {
          author {
            login
            __typename
          }
          body
          path
        }
      }
    }
  }
}
"""


def parse_env(path):
    values = {}
    env_path = Path(path)
    if not env_path.exists():
        return values
    for raw_line in env_path.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip().strip('"').strip("'")
        values[key] = value
    return values


def parse_time(value):
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    return datetime.fromisoformat(value)


def default_since():
    since_date = datetime.now(timezone.utc).date() - timedelta(days=90)
    return datetime.combine(since_date, datetime.min.time(), tzinfo=timezone.utc)


def github_graphql(token, query, variables):
    payload = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    request = urllib.request.Request(
        GRAPHQL_URL,
        data=payload,
        headers={
            "Authorization": "Bearer {}".format(token),
            "Content-Type": "application/json",
            "Accept": "application/vnd.github+json",
            "User-Agent": "posthog-impact-dashboard",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError("GitHub HTTP {}: {}".format(exc.code, body[:1000]))
    except urllib.error.URLError as exc:
        raise RuntimeError("GitHub network error: {}".format(exc))

    data = json.loads(body)
    if data.get("errors"):
        raise RuntimeError("GitHub GraphQL errors: {}".format(json.dumps(data["errors"], indent=2)))
    return data["data"]


def github_rest(token, url):
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": "Bearer {}".format(token),
            "Accept": "application/vnd.github+json",
            "User-Agent": "posthog-impact-dashboard",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            body = response.read().decode("utf-8")
            headers = dict(response.headers.items())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError("GitHub HTTP {}: {}".format(exc.code, body[:1000]))
    except urllib.error.URLError as exc:
        raise RuntimeError("GitHub network error: {}".format(exc))
    return json.loads(body), headers


def fetch_all(token, since, page_size):
    cursor = None
    kept = []
    scanned = 0
    page = 0
    rate_limit = {}

    while True:
        page += 1
        variables = {
            "owner": REPO_OWNER,
            "name": REPO_NAME,
            "cursor": cursor,
            "pageSize": page_size,
        }
        data = github_graphql(token, QUERY, variables)
        connection = data["repository"]["pullRequests"]
        nodes = connection["nodes"] or []
        rate_limit = data.get("rateLimit") or {}
        scanned += len(nodes)

        for pr in nodes:
            merged_at = parse_time(pr["mergedAt"])
            if merged_at >= since:
                kept.append(pr)

        if nodes:
            newest = nodes[0]["updatedAt"]
            oldest = nodes[-1]["updatedAt"]
            print(
                "page {:03d}: scanned {:3d}, kept {:3d}, updated {} -> {}, rate remaining {}".format(
                    page,
                    len(nodes),
                    len(kept),
                    newest,
                    oldest,
                    rate_limit.get("remaining"),
                ),
                file=sys.stderr,
            )

        page_info = connection["pageInfo"]
        if not page_info["hasNextPage"] or not nodes:
            break

        oldest_updated = parse_time(nodes[-1]["updatedAt"])
        if oldest_updated < since:
            break

        remaining = rate_limit.get("remaining")
        if isinstance(remaining, int) and remaining < 100:
            reset_at = rate_limit.get("resetAt")
            raise RuntimeError("GitHub rate limit nearly exhausted; reset at {}".format(reset_at))

        cursor = page_info["endCursor"]
        time.sleep(0.2)

    kept.sort(key=lambda pr: pr["mergedAt"], reverse=True)
    return {
        "metadata": {
            "repo": "{}/{}".format(REPO_OWNER, REPO_NAME),
            "repo_url": "https://github.com/{}/{}".format(REPO_OWNER, REPO_NAME),
            "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "since": since.isoformat().replace("+00:00", "Z"),
            "scanned_merged_prs": scanned,
            "kept_merged_prs": len(kept),
            "rate_limit": rate_limit,
            "notes": [
                "PRs are fetched from the repository pullRequests connection ordered by UPDATED_AT desc.",
                "Pagination stops only after the page tail updatedAt is older than the cutoff; mergedAt is then filtered locally.",
                "Changed files are capped at the first 100 GitHub GraphQL file nodes per PR.",
                "Reviews are capped at the first 100 review nodes and 20 inline comments per review.",
            ],
        },
        "pull_requests": kept,
    }


def date_windows(start_date, end_date, days):
    current = start_date
    delta = timedelta(days=days - 1)
    while current <= end_date:
        window_end = min(current + delta, end_date)
        yield current, window_end
        current = window_end + timedelta(days=1)


def search_url(query, page):
    params = {
        "q": query,
        "per_page": "100",
        "page": str(page),
        "sort": "updated",
        "order": "desc",
    }
    return REST_SEARCH_URL + "?" + urllib.parse.urlencode(params)


def normalize_search_item(item):
    return {
        "number": item["number"],
        "title": item.get("title") or "",
        "body": item.get("body") or "",
        "url": item.get("html_url"),
        "createdAt": item.get("created_at"),
        "mergedAt": (item.get("pull_request") or {}).get("merged_at") or item.get("closed_at"),
        "updatedAt": item.get("updated_at"),
        "changedFiles": 0,
        "additions": 0,
        "deletions": 0,
        "author": {
            "login": (item.get("user") or {}).get("login"),
            "__typename": (item.get("user") or {}).get("type"),
        },
        "labels": {
            "nodes": [{"name": label.get("name")} for label in item.get("labels", []) if label.get("name")]
        },
        "files": {"totalCount": 0, "nodes": []},
        "comments": {
            "totalCount": item.get("comments") or 0,
            "nodes": [],
        },
        "reviews": {"totalCount": 0, "nodes": []},
        "enriched": False,
        "source": "rest_search",
    }


def preliminary_score(pr):
    text = " ".join(
        [
            pr.get("title") or "",
            pr.get("body") or "",
            " ".join(node.get("name", "") for node in pr.get("labels", {}).get("nodes", [])),
        ]
    ).lower()
    rules = [
        (10, ("security", "permission", "auth", "vulnerab", "token")),
        (9, ("performance", "perf", "latency", "slow", "optimize", "query", "hogql", "clickhouse")),
        (8, ("reliability", "infra", "incident", "ci", "kafka", "celery", "migration", "backfill")),
        (7, ("feature", "add", "new", "support", "enable", "experiment", "flag", "billing")),
        (6, ("fix", "bug", "regression", "broken", "crash", "incorrect")),
        (4, ("refactor", "cleanup", "simplify")),
        (2, ("docs", "documentation", "readme")),
    ]
    score = 3
    for value, terms in rules:
        if any(term in text for term in terms):
            score = max(score, value)
    comments = pr.get("comments", {}).get("totalCount") or 0
    return score * (1 + min(comments, 12) / 20.0)


def search_range(token, start_date, end_date, seen, collected):
    if start_date == end_date:
        range_expr = start_date.isoformat()
    else:
        range_expr = "{}..{}".format(start_date.isoformat(), end_date.isoformat())
    query = "repo:{}/{} is:pr is:merged merged:{}".format(REPO_OWNER, REPO_NAME, range_expr)

    first_url = search_url(query, 1)
    data, headers = github_rest(token, first_url)
    total = data.get("total_count") or 0

    if total > 900 and start_date < end_date:
        midpoint = start_date + (end_date - start_date) // 2
        search_range(token, start_date, midpoint, seen, collected)
        search_range(token, midpoint + timedelta(days=1), end_date, seen, collected)
        return

    pages = min(10, int(math.ceil(total / 100.0))) if total else 1
    items = data.get("items") or []
    for item in items:
        if item["number"] not in seen:
            seen.add(item["number"])
            collected.append(normalize_search_item(item))

    remaining = headers.get("x-ratelimit-remaining")
    reset = headers.get("x-ratelimit-reset")
    print(
        "search {}: total {}, page 1/{}, collected {}, search remaining {}".format(
            range_expr, total, pages, len(collected), remaining
        ),
        file=sys.stderr,
    )

    for page in range(2, pages + 1):
        if remaining is not None and int(remaining) <= 1 and reset:
            wait = max(1, int(reset) - int(time.time()) + 2)
            print("search rate low; sleeping {}s".format(wait), file=sys.stderr)
            time.sleep(wait)
        data, headers = github_rest(token, search_url(query, page))
        for item in data.get("items") or []:
            if item["number"] not in seen:
                seen.add(item["number"])
                collected.append(normalize_search_item(item))
        remaining = headers.get("x-ratelimit-remaining")
        reset = headers.get("x-ratelimit-reset")
        print(
            "search {}: page {}/{}, collected {}, search remaining {}".format(
                range_expr, page, pages, len(collected), remaining
            ),
            file=sys.stderr,
        )
        time.sleep(2.1)


def search_merged_prs(token, since, window_days):
    end_date = datetime.now(timezone.utc).date()
    start_date = since.date()
    seen = set()
    collected = []
    for start, end in date_windows(start_date, end_date, window_days):
        search_range(token, start, end, seen, collected)
        time.sleep(2.1)
    return collected


def build_enrich_query(numbers):
    aliases = []
    for idx, number in enumerate(numbers):
        aliases.append("pr{}: pullRequest(number: {}) {{ ...PullRequestEvidence }}".format(idx, number))
    return """
query EnrichPullRequests($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    %s
  }
  rateLimit {
    cost
    remaining
    resetAt
  }
}
%s
""" % ("\n    ".join(aliases), ENRICH_FRAGMENT)


def enrich_prs(token, prs, limit, batch_size):
    if limit <= 0:
        return prs, {"requested": 0, "completed": 0, "rate_limit": {}}

    selected = sorted(prs, key=preliminary_score, reverse=True)[:limit]
    selected_numbers = [pr["number"] for pr in selected]
    selected_set = set(selected_numbers)
    by_number = {pr["number"]: pr for pr in prs}
    completed = 0
    rate_limit = {}

    for start in range(0, len(selected_numbers), batch_size):
        batch = selected_numbers[start : start + batch_size]
        query = build_enrich_query(batch)
        data = github_graphql(
            token,
            query,
            {"owner": REPO_OWNER, "name": REPO_NAME},
        )
        rate_limit = data.get("rateLimit") or {}
        repo_data = data["repository"]
        for idx, number in enumerate(batch):
            detailed = repo_data.get("pr{}".format(idx))
            if not detailed:
                continue
            detailed["enriched"] = True
            detailed["source"] = "rest_search+graphql_enrichment"
            by_number[number] = detailed
            completed += 1
        print(
            "enriched {:4d}/{:4d}; primary remaining {}".format(
                completed, len(selected_numbers), rate_limit.get("remaining")
            ),
            file=sys.stderr,
        )
        remaining = rate_limit.get("remaining")
        if isinstance(remaining, int) and remaining < 100:
            break
        time.sleep(0.2)

    merged = [by_number[pr["number"]] for pr in prs]
    return merged, {
        "requested": len(selected_set),
        "completed": completed,
        "rate_limit": rate_limit,
    }


def fetch_search_then_enrich(token, since, window_days, enrich_limit, enrich_batch_size):
    prs = search_merged_prs(token, since, window_days)
    enriched_prs, enrichment = enrich_prs(token, prs, enrich_limit, enrich_batch_size)
    enriched_prs.sort(key=lambda pr: pr.get("mergedAt") or "", reverse=True)
    return {
        "metadata": {
            "repo": "{}/{}".format(REPO_OWNER, REPO_NAME),
            "repo_url": "https://github.com/{}/{}".format(REPO_OWNER, REPO_NAME),
            "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "since": since.isoformat().replace("+00:00", "Z"),
            "scanned_merged_prs": len(prs),
            "kept_merged_prs": len(prs),
            "enriched_prs": enrichment["completed"],
            "enrichment_requested": enrichment["requested"],
            "rate_limit": enrichment["rate_limit"],
            "notes": [
                "All merged PRs in the cutoff window are collected through GitHub REST Search split by merge date windows.",
                "The highest-signal PRs are enriched through GraphQL with changed files, reviews, and review comments.",
                "Unenriched PRs still contribute authored shipped-outcome/risk evidence through title, body, labels, and discussion counts.",
                "Force multiplier review evidence is computed only from enriched PRs because GitHub reviews are not present in REST Search results.",
            ],
        },
        "pull_requests": enriched_prs,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--env", default=".env", help="Path to .env containing GITHUB_KEY")
    parser.add_argument("--output", default="data/posthog_prs_raw.json")
    parser.add_argument("--since", default=None, help="ISO timestamp/date cutoff, default is 90 UTC days ago")
    parser.add_argument(
        "--strategy",
        choices=("search", "graphql-full"),
        default="search",
        help="search covers the full date window cheaply, then enriches high-signal PRs",
    )
    parser.add_argument("--window-days", type=int, default=3)
    parser.add_argument("--enrich-limit", type=int, default=1600)
    parser.add_argument("--enrich-batch-size", type=int, default=40)
    parser.add_argument("--page-size", type=int, default=50)
    args = parser.parse_args()

    env = parse_env(args.env)
    token = os.environ.get("GITHUB_KEY") or os.environ.get("GITHUB_TOKEN") or env.get("GITHUB_KEY")
    if not token:
        raise SystemExit("Missing GITHUB_KEY or GITHUB_TOKEN in environment/.env")

    if args.since:
        since_raw = args.since
        if len(since_raw) == 10:
            since_raw += "T00:00:00Z"
        since = parse_time(since_raw)
    else:
        since = default_since()

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    if args.strategy == "graphql-full":
        data = fetch_all(token, since, args.page_size)
    else:
        data = fetch_search_then_enrich(
            token,
            since,
            args.window_days,
            args.enrich_limit,
            args.enrich_batch_size,
        )
    output.write_text(json.dumps(data, indent=2))
    print("wrote {} merged PRs to {}".format(data["metadata"]["kept_merged_prs"], output))


if __name__ == "__main__":
    main()
