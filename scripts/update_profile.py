#!/usr/bin/env python3
"""Generate animated adaptive GitHub profile SVGs and update README PR index.

Queries the GitHub GraphQL API using PROFILE_TOKEN (falling back to
GITHUB_TOKEN), strictly scoped to public repositories and external open-source
pull requests. Uses only Python's standard library.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import math
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT_DIR / "assets"
README_PATH = ROOT_DIR / "README.md"

GRAPHQL_ENDPOINT = "https://api.github.com/graphql"
DEFAULT_USERNAME = "IcodeHZShreyashGZ"
MARKER_START = "<!-- PR_TABLE:START -->"
MARKER_END = "<!-- PR_TABLE:END -->"

FONT_SANS = (
    "-apple-system, BlinkMacSystemFont, 'Segoe UI', "
    "'Helvetica Neue', Arial, sans-serif"
)
FONT_MONO = (
    "ui-monospace, SFMono-Regular, 'JetBrains Mono', 'Cascadia Code', "
    "Menlo, Monaco, Consolas, monospace"
)

DISPLAY_NAME = "Shreyash Chandra"
HERO_EYEBROW = "COEP TECH '28 · PUNE, INDIA"
HERO_ROLE = "AI Systems, Text-to-SQL & Predictive ML"
HERO_SUBTITLE = (
    "Execution-guided LLM pipelines, fleet telematics ML, and open-source fixes."
)
HERO_STATUS = "OPEN TO SWE & ML INTERNSHIPS"

THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#0D1117",
        "surface": "#161B22",
        "surface_alt": "#1C2331",
        "text": "#E6EDF3",
        "muted": "#8B949E",
        "subtle": "#30363D",
        "border": "#21262D",
        "track": "#1E242E",
        "accent": "#38BDF8",
        "secondary": "#A78BFA",
        "live": "#3FB950",
        "amber": "#F59E0B",
        "pill_live_bg": "#11281B",
        "pill_open_bg": "#0E2438",
        "pill_closed_bg": "#1C2128",
        "glow": "0.14",
    },
    "light": {
        "bg": "#FFFFFF",
        "surface": "#F6F8FA",
        "surface_alt": "#EEF2F6",
        "text": "#1F2328",
        "muted": "#656D76",
        "subtle": "#D0D7DE",
        "border": "#E5E7EB",
        "track": "#EAEFF5",
        "accent": "#0969DA",
        "secondary": "#8250DF",
        "live": "#1A7F37",
        "amber": "#9A6700",
        "pill_live_bg": "#DAFBE1",
        "pill_open_bg": "#DDF4FF",
        "pill_closed_bg": "#F3F4F6",
        "glow": "0.08",
    },
}

REPOS_QUERY = """
query($login: String!, $cursor: String, $from: DateTime!, $to: DateTime!) {
  user(login: $login) {
    login
    repositories(
      first: 100
      after: $cursor
      ownerAffiliations: OWNER
      privacy: PUBLIC
      orderBy: { field: UPDATED_AT, direction: DESC }
    ) {
      totalCount
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        nameWithOwner
        isFork
        isPrivate
      }
    }
    contributionsCollection(from: $from, to: $to) {
      totalCommitContributions
      contributionCalendar {
        weeks {
          contributionDays {
            date
            contributionCount
          }
        }
      }
    }
  }
}
"""

EXTERNAL_PRS_QUERY = """
query($searchQuery: String!, $cursor: String) {
  search(query: $searchQuery, type: ISSUE, first: 100, after: $cursor) {
    issueCount
    pageInfo {
      hasNextPage
      endCursor
    }
    nodes {
      ... on PullRequest {
        number
        title
        url
        state
        merged
        mergedAt
        closedAt
        createdAt
        additions
        deletions
        isDraft
        repository {
          nameWithOwner
          isPrivate
        }
      }
    }
  }
}
"""


@dataclass(frozen=True)
class PullRequestItem:
    repo: str
    number: int
    title: str
    url: str
    state: str
    merged: bool
    merged_at: dt.datetime | None
    closed_at: dt.datetime | None
    created_at: dt.datetime
    additions: int
    deletions: int
    is_draft: bool

    @property
    def sort_date(self) -> dt.datetime:
        return self.merged_at or self.closed_at or self.created_at


@dataclass(frozen=True)
class ProfileStats:
    username: str
    year: int
    updated_at: dt.datetime
    total_public_repos: int
    original_repos: int
    commits_current_year: int
    daily_contributions_30d: list[int]
    merged_prs_total: int
    closed_unmerged_prs: int
    open_external_prs: int
    total_external_prs: int
    acceptance_rate: float | None
    external_repos_total: int
    recent_merged_prs: list[PullRequestItem]
    recent_open_prs: list[PullRequestItem]
    recent_closed_prs: list[PullRequestItem]


def _sanitize_xml(value: str) -> str:
    """Strip disallowed XML 1.0 control characters and escape XML entities."""
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value)
    return html.escape(cleaned, quote=True)


def _truncate(text: str, max_chars: int) -> str:
    text = " ".join(text.split())
    if len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return text[:max_chars]
    return text[: max_chars - 1].rstrip() + "…"


def _escape_md_cell(text: str) -> str:
    return (
        " ".join(text.split())
        .replace("|", "\\|")
        .replace("[", "\\[")
        .replace("]", "\\]")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _parse_iso(ts: str | None) -> dt.datetime | None:
    if not ts:
        return None
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _format_number(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 10_000:
        return f"{n / 1_000:.1f}k"
    return f"{n:,}"


class _GraphQLAuthError(RuntimeError):
    """Raised when GitHub GraphQL rejects the bearer token with HTTP 401."""


def _graphql_request(
    token: str,
    query: str,
    variables: dict[str, Any],
) -> dict[str, Any]:
    payload = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    req = urllib.request.Request(
        GRAPHQL_ENDPOINT,
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/vnd.github+json",
            "User-Agent": "profile-readme-updater/4.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        message = f"GitHub GraphQL HTTP {exc.code}: {detail[:500]}"
        if exc.code == 401:
            raise _GraphQLAuthError(message) from exc
        raise RuntimeError(message) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Network error calling GitHub API: {exc.reason}") from exc

    data = json.loads(body)
    if data.get("errors"):
        messages = "; ".join(err.get("message", str(err)) for err in data["errors"])
        raise RuntimeError(f"GitHub GraphQL error: {messages}")
    return data["data"]


def fetch_profile_stats(token: str, username: str) -> ProfileStats:
    now = dt.datetime.now(dt.timezone.utc)
    year = now.year
    year_start = f"{year}-01-01T00:00:00Z"
    year_end = f"{year}-12-31T23:59:59Z"

    repos: list[dict[str, Any]] = []
    seen_repos: set[str] = set()
    cursor: str | None = None
    total_public_repos = 0
    commits_current_year = 0
    daily_30d: list[int] = []

    for _ in range(20):
        data = _graphql_request(
            token,
            REPOS_QUERY,
            {
                "login": username,
                "cursor": cursor,
                "from": year_start,
                "to": year_end,
            },
        )
        user = data.get("user")
        if not user:
            raise RuntimeError(f"GitHub user '{username}' not found.")

        repo_conn = user["repositories"]
        total_public_repos = repo_conn["totalCount"]
        if cursor is None:
            contrib = user["contributionsCollection"]
            commits_current_year = int(contrib["totalCommitContributions"])
            today_str = now.date().isoformat()
            all_days: list[tuple[str, int]] = []
            for week in (contrib.get("contributionCalendar") or {}).get("weeks") or []:
                for day in week.get("contributionDays") or []:
                    d_str = str(day.get("date") or "")
                    if d_str and d_str <= today_str:
                        all_days.append((d_str, int(day.get("contributionCount") or 0)))
            all_days.sort(key=lambda item: item[0])
            daily_30d = [count for _, count in all_days[-30:]]

        for node in repo_conn["nodes"]:
            if not node or node.get("isPrivate"):
                continue
            name = node["nameWithOwner"]
            if name in seen_repos:
                continue
            seen_repos.add(name)
            repos.append(node)

        page_info = repo_conn["pageInfo"]
        if not page_info["hasNextPage"]:
            break
        cursor = page_info["endCursor"]

    if len(daily_30d) < 30:
        daily_30d = ([0] * (30 - len(daily_30d))) + daily_30d

    original_repos = [r for r in repos if not r["isFork"]]

    search_query = f"author:{username} is:pr is:public -user:{username}"
    external_prs: list[PullRequestItem] = []
    seen_pr_urls: set[str] = set()
    pr_cursor: str | None = None

    for _ in range(10):
        data = _graphql_request(
            token,
            EXTERNAL_PRS_QUERY,
            {"searchQuery": search_query, "cursor": pr_cursor},
        )
        search_conn = data["search"]
        for node in search_conn.get("nodes") or []:
            if not node:
                continue
            repo_info = node.get("repository") or {}
            if repo_info.get("isPrivate"):
                continue
            repo_name = repo_info.get("nameWithOwner", "")
            if not repo_name or "/" not in repo_name:
                continue
            owner = repo_name.split("/", 1)[0]
            if owner.lower() == username.lower():
                continue
            url = node["url"]
            if url in seen_pr_urls:
                continue
            seen_pr_urls.add(url)

            merged = bool(node.get("merged"))
            state = "MERGED" if merged else str(node.get("state", "OPEN")).upper()
            external_prs.append(
                PullRequestItem(
                    repo=repo_name,
                    number=int(node["number"]),
                    title=str(node.get("title") or "").strip(),
                    url=url,
                    state=state,
                    merged=merged,
                    merged_at=_parse_iso(node.get("mergedAt")),
                    closed_at=_parse_iso(node.get("closedAt")),
                    created_at=_parse_iso(node.get("createdAt")) or now,
                    additions=int(node.get("additions") or 0),
                    deletions=int(node.get("deletions") or 0),
                    is_draft=bool(node.get("isDraft")),
                )
            )

        page_info = search_conn["pageInfo"]
        if not page_info["hasNextPage"]:
            break
        pr_cursor = page_info["endCursor"]

    merged_prs = sorted(
        [p for p in external_prs if p.merged],
        key=lambda p: p.sort_date,
        reverse=True,
    )
    open_prs = sorted(
        [p for p in external_prs if not p.merged and p.state == "OPEN"],
        key=lambda p: p.created_at,
        reverse=True,
    )
    closed_unmerged_prs = sorted(
        [p for p in external_prs if not p.merged and p.state == "CLOSED"],
        key=lambda p: p.sort_date,
        reverse=True,
    )

    resolved_count = len(merged_prs) + len(closed_unmerged_prs)
    acceptance_rate = (
        (len(merged_prs) / resolved_count) * 100.0 if resolved_count > 0 else None
    )

    return ProfileStats(
        username=username,
        year=year,
        updated_at=now,
        total_public_repos=total_public_repos,
        original_repos=len(original_repos),
        commits_current_year=commits_current_year,
        daily_contributions_30d=daily_30d,
        merged_prs_total=len(merged_prs),
        closed_unmerged_prs=len(closed_unmerged_prs),
        open_external_prs=len(open_prs),
        total_external_prs=len(external_prs),
        acceptance_rate=acceptance_rate,
        external_repos_total=len({p.repo for p in external_prs}),
        recent_merged_prs=merged_prs,
        recent_open_prs=open_prs,
        recent_closed_prs=closed_unmerged_prs,
    )


def render_hero_svg(stats: ProfileStats, theme_name: str) -> str:
    t = THEMES[theme_name]
    w, h = 900, 210
    pid = f"hero-{theme_name}"

    grid_lines: list[str] = []
    for gx in range(520, w, 28):
        grid_lines.append(
            f'<line x1="{gx}" y1="0" x2="{gx}" y2="{h}" stroke="{t["border"]}" stroke-width="0.75" opacity="0.55" />'
        )
    for gy in range(28, h, 28):
        grid_lines.append(
            f'<line x1="520" y1="{gy}" x2="{w}" y2="{gy}" stroke="{t["border"]}" stroke-width="0.75" opacity="0.55" />'
        )

    nodes = [
        ("01 · SCHEMA RAG", "Hybrid table & cell retrieval", t["accent"], 28, "0s"),
        ("02 · AGENT REPAIR", "LangGraph execution loop", t["secondary"], 84, "1.3s"),
        ("03 · AST GUARD", "50/50 adversarial safety", t["live"], 140, "2.6s"),
    ]
    node_markup: list[str] = []
    for title, sub, color, ny, delay in nodes:
        node_markup.append(
            f'<g transform="translate(566, {ny})">'
            f'<rect x="0" y="0" width="276" height="42" rx="9" fill="{t["surface"]}" stroke="{t["subtle"]}" stroke-width="1" />'
            f'<circle cx="18" cy="21" r="4" fill="none" stroke="{color}" stroke-width="1.2">'
            f'<animate attributeName="r" values="4;10;10" keyTimes="0;0.55;1" begin="{delay}" dur="3.9s" repeatCount="indefinite" />'
            f'<animate attributeName="opacity" values="0.75;0;0" keyTimes="0;0.55;1" begin="{delay}" dur="3.9s" repeatCount="indefinite" />'
            f"</circle>"
            f'<circle cx="18" cy="21" r="3.5" fill="{color}" />'
            f'<text x="32" y="17.5" fill="{t["text"]}" font-family="{FONT_MONO}" font-size="10" font-weight="700" letter-spacing="0.5">{_sanitize_xml(title)}</text>'
            f'<text x="32" y="32" fill="{t["muted"]}" font-family="{FONT_SANS}" font-size="10.5">{_sanitize_xml(sub)}</text>'
            f"</g>"
        )

    spine_path = "M 544 49 L 544 161"
    loop_path = "M 842 105 C 874 105, 874 49, 842 49"

    chips = [
        ("1,000+", "Blue Energy · prod", t["live"]),
        ("54.8% EX", "BIRD Text-to-SQL", t["accent"]),
        (f"{stats.external_repos_total} repos", "upstream OSS", t["secondary"]),
    ]
    chip_markup: list[str] = []
    cx = 36
    for idx, (val, lbl, col) in enumerate(chips):
        cw = 144 if idx < 2 else 148
        chip_markup.append(
            f'<g transform="translate({cx}, 152)" class="chip-in" style="animation-delay: {0.15 + idx * 0.08:.2f}s">'
            f'<rect x="0" y="0" width="{cw}" height="34" rx="8" fill="{t["surface"]}" stroke="{t["border"]}" stroke-width="1" />'
            f'<rect x="0" y="7" width="2.5" height="20" rx="1.25" fill="{col}" />'
            f'<text x="11" y="15" fill="{t["text"]}" font-family="{FONT_MONO}" font-size="11" font-weight="700">{_sanitize_xml(val)}</text>'
            f'<text x="11" y="27.5" fill="{t["muted"]}" font-family="{FONT_SANS}" font-size="9.5">{_sanitize_xml(lbl)}</text>'
            f"</g>"
        )
        cx += cw + 10

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-labelledby="{pid}-title {pid}-desc">
  <title id="{pid}-title">{_sanitize_xml(DISPLAY_NAME)} — {_sanitize_xml(HERO_ROLE)}</title>
  <desc id="{pid}-desc">{_sanitize_xml(HERO_SUBTITLE)}</desc>
  <style>
    @keyframes fadeUp {{
      from {{ opacity: 0; transform: translateY(6px); }}
      to {{ opacity: 1; transform: translateY(0); }}
    }}
    @keyframes dashFlow {{
      to {{ stroke-dashoffset: -24; }}
    }}
    .hero-in {{ animation: fadeUp 0.55s cubic-bezier(0.22, 1, 0.36, 1) both; }}
    .chip-in {{ animation: fadeUp 0.55s cubic-bezier(0.22, 1, 0.36, 1) both; }}
    .flow-line {{ stroke-dasharray: 4 4; animation: dashFlow 1.4s linear infinite; }}
    @media (prefers-reduced-motion: reduce) {{
      .hero-in, .chip-in, .flow-line {{ animation: none; opacity: 1; transform: none; }}
    }}
  </style>
  <defs>
    <radialGradient id="{pid}-glow-a" cx="10%" cy="20%" r="55%">
      <stop offset="0%" stop-color="{t["accent"]}" stop-opacity="{t["glow"]}" />
      <stop offset="100%" stop-color="{t["accent"]}" stop-opacity="0" />
    </radialGradient>
    <radialGradient id="{pid}-glow-b" cx="92%" cy="85%" r="50%">
      <stop offset="0%" stop-color="{t["secondary"]}" stop-opacity="{t["glow"]}" />
      <stop offset="100%" stop-color="{t["secondary"]}" stop-opacity="0" />
    </radialGradient>
    <clipPath id="{pid}-clip">
      <rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="12" />
    </clipPath>
  </defs>

  <g clip-path="url(#{pid}-clip)">
    <rect x="0" y="0" width="{w}" height="{h}" fill="{t["bg"]}" />
    <rect x="0" y="0" width="{w}" height="{h}" fill="url(#{pid}-glow-a)" />
    <rect x="0" y="0" width="{w}" height="{h}" fill="url(#{pid}-glow-b)" />
    <g>{"".join(grid_lines)}</g>

    <g class="hero-in">
      <text x="36" y="34" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="10.5" font-weight="600" letter-spacing="1.1">{_sanitize_xml(HERO_EYEBROW)}</text>

      <rect x="306" y="20" width="194" height="20" rx="10" fill="{t["pill_live_bg"]}" stroke="{t["live"]}" stroke-width="0.8" />
      <circle cx="319" cy="30" r="3" fill="none" stroke="{t["live"]}" stroke-width="1">
        <animate attributeName="r" values="3;7;7" keyTimes="0;0.7;1" dur="2.4s" repeatCount="indefinite" />
        <animate attributeName="opacity" values="0.75;0;0" keyTimes="0;0.7;1" dur="2.4s" repeatCount="indefinite" />
      </circle>
      <circle cx="319" cy="30" r="2.8" fill="{t["live"]}" />
      <text x="328" y="33.5" fill="{t["live"]}" font-family="{FONT_MONO}" font-size="9" font-weight="700" letter-spacing="0.3">{_sanitize_xml(HERO_STATUS)}</text>

      <text x="36" y="76" fill="{t["text"]}" font-family="{FONT_SANS}" font-size="34" font-weight="800" letter-spacing="-0.8">{_sanitize_xml(DISPLAY_NAME)}</text>
      <text x="36" y="105" fill="{t["accent"]}" font-family="{FONT_SANS}" font-size="15.5" font-weight="600">{_sanitize_xml(HERO_ROLE)}</text>
      <text x="36" y="128" fill="{t["muted"]}" font-family="{FONT_SANS}" font-size="12.5">{_sanitize_xml(HERO_SUBTITLE)}</text>
    </g>

    {"".join(chip_markup)}

    <!-- Right Execution Pipeline -->
    <line x1="544" y1="49" x2="566" y2="49" stroke="{t["subtle"]}" stroke-width="1.2" />
    <line x1="544" y1="105" x2="566" y2="105" stroke="{t["subtle"]}" stroke-width="1.2" />
    <line x1="544" y1="161" x2="566" y2="161" stroke="{t["subtle"]}" stroke-width="1.2" />
    <path d="{spine_path}" fill="none" stroke="{t["accent"]}" stroke-width="1.5" class="flow-line" />
    <path d="{loop_path}" fill="none" stroke="{t["secondary"]}" stroke-width="1.4" class="flow-line" />

    {"".join(node_markup)}

    <circle r="6" fill="{t["accent"]}" opacity="0.22">
      <animateMotion dur="3.9s" repeatCount="indefinite" path="{spine_path}" />
    </circle>
    <circle r="2.8" fill="{t["accent"]}">
      <animateMotion dur="3.9s" repeatCount="indefinite" path="{spine_path}" />
    </circle>

    <circle r="5.5" fill="{t["secondary"]}" opacity="0.22">
      <animateMotion dur="2.6s" repeatCount="indefinite" path="{loop_path}" />
    </circle>
    <circle r="2.5" fill="{t["secondary"]}">
      <animateMotion dur="2.6s" repeatCount="indefinite" path="{loop_path}" />
    </circle>
  </g>

  <rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="12" fill="none" stroke="{t["border"]}" stroke-width="1" />
</svg>
'''


def _widget_assay(t: dict[str, str]) -> str:
    return (
        f'<rect x="0" y="0" width="132" height="88" rx="8" fill="{t["bg"]}" stroke="{t["border"]}" stroke-width="1" />'
        f'<text x="10" y="16" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="8.5" font-weight="700">BIRD EX SCORE</text>'
        f'<text x="122" y="16" text-anchor="end" fill="{t["accent"]}" font-family="{FONT_MONO}" font-size="9" font-weight="700">54.8%</text>'
        f'<rect x="10" y="23" width="112" height="6" rx="3" fill="{t["track"]}" />'
        f'<rect x="10" y="23" width="0" height="6" rx="3" fill="{t["accent"]}">'
        f'<animate attributeName="width" from="0" to="61.4" dur="1s" fill="freeze" calcMode="spline" keySplines="0.22 1 0.36 1" keyTimes="0;1" />'
        f"</rect>"
        f'<text x="10" y="47" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="8.5" font-weight="700">AST SAFETY</text>'
        f'<text x="122" y="47" text-anchor="end" fill="{t["live"]}" font-family="{FONT_MONO}" font-size="9" font-weight="700">50/50</text>'
        f'<rect x="10" y="54" width="112" height="6" rx="3" fill="{t["track"]}" />'
        f'<rect x="10" y="54" width="0" height="6" rx="3" fill="{t["live"]}">'
        f'<animate attributeName="width" from="0" to="112" begin="0.18s" dur="1s" fill="freeze" calcMode="spline" keySplines="0.22 1 0.36 1" keyTimes="0;1" />'
        f"</rect>"
        f'<circle cx="15" cy="74" r="3" fill="{t["live"]}">'
        f'<animate attributeName="opacity" values="1;0.35;1" dur="2.2s" repeatCount="indefinite" />'
        f"</circle>"
        f'<text x="23" y="77" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="8.5">REPAIR LOOP ACTIVE</text>'
    )


def _widget_sanjeevani(t: dict[str, str]) -> str:
    curve = "M 10 62 C 28 58, 42 42, 60 44 C 76 46, 86 24, 102 22 C 110 21, 117 26, 122 30"
    return (
        f'<rect x="0" y="0" width="132" height="88" rx="8" fill="{t["bg"]}" stroke="{t["border"]}" stroke-width="1" />'
        f'<text x="10" y="16" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="8.5" font-weight="700">48H FORECAST</text>'
        f'<line x1="10" y1="36" x2="122" y2="36" stroke="{t["amber"]}" stroke-width="1" stroke-dasharray="3 3" opacity="0.7" />'
        f'<path d="{curve}" fill="none" stroke="{t["live"]}" stroke-width="2" stroke-linecap="round" class="draw-curve" />'
        f'<circle cx="102" cy="22" r="3.5" fill="none" stroke="{t["live"]}" stroke-width="1.2">'
        f'<animate attributeName="r" values="3.5;9;9" keyTimes="0;0.7;1" dur="2.4s" repeatCount="indefinite" />'
        f'<animate attributeName="opacity" values="0.8;0;0" keyTimes="0;0.7;1" dur="2.4s" repeatCount="indefinite" />'
        f"</circle>"
        f'<circle cx="102" cy="22" r="3" fill="{t["live"]}" />'
        f'<text x="10" y="79" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="8.5">EN · HI · MR BOT</text>'
    )


def _widget_fleet(t: dict[str, str]) -> str:
    ecg = (
        "M 10 50 L 32 50 L 40 38 L 48 64 L 56 26 L 64 58 L 72 50 "
        "L 92 50 L 100 40 L 108 58 L 114 50 L 122 50"
    )
    return (
        f'<rect x="0" y="0" width="132" height="88" rx="8" fill="{t["bg"]}" stroke="{t["border"]}" stroke-width="1" />'
        f'<text x="10" y="16" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="8.5" font-weight="700">TELEMETRY</text>'
        f'<text x="122" y="16" text-anchor="end" fill="{t["secondary"]}" font-family="{FONT_MONO}" font-size="8.5" font-weight="700">1,000+</text>'
        f'<line x1="10" y1="50" x2="122" y2="50" stroke="{t["border"]}" stroke-width="1" />'
        f'<path d="{ecg}" fill="none" stroke="{t["secondary"]}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" class="ecg-trace" />'
        f'<circle r="2.8" fill="{t["secondary"]}">'
        f'<animateMotion dur="2.8s" repeatCount="indefinite" path="{ecg}" />'
        f"</circle>"
        f'<text x="10" y="79" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="8.5">30D RISK MODEL</text>'
    )


def _widget_email(t: dict[str, str]) -> str:
    heights = [(14, 24), (22, 34), (30, 18), (38, 42), (24, 36)]
    bars: list[str] = []
    for idx, (h1, h2) in enumerate(heights):
        bx = 16 + idx * 21
        col = t["amber"] if idx >= 3 else t["accent"]
        y1 = 64 - h1
        y2 = 64 - h2
        dur = 1.6 + idx * 0.25
        bars.append(
            f'<rect x="{bx}" y="{y1}" width="12" height="{h1}" rx="2.5" fill="{col}" opacity="0.9">'
            f'<animate attributeName="height" values="{h1};{h2};{h1}" dur="{dur:.2f}s" repeatCount="indefinite" />'
            f'<animate attributeName="y" values="{y1};{y2};{y1}" dur="{dur:.2f}s" repeatCount="indefinite" />'
            f"</rect>"
        )
    return (
        f'<rect x="0" y="0" width="132" height="88" rx="8" fill="{t["bg"]}" stroke="{t["border"]}" stroke-width="1" />'
        f'<text x="10" y="16" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="8.5" font-weight="700">TRIAGE SCORE</text>'
        f'<text x="122" y="16" text-anchor="end" fill="{t["amber"]}" font-family="{FONT_MONO}" font-size="8.5" font-weight="700">1–5</text>'
        f"{''.join(bars)}"
        f'<text x="10" y="79" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="8.5">TF-IDF · RF API</text>'
    )


def render_projects_svg(theme_name: str) -> str:
    t = THEMES[theme_name]
    w, h = 900, 312
    pid = f"projects-{theme_name}"

    cards = [
        (
            "01",
            "Assay",
            "Execution-guided Text-to-SQL agent",
            "with schema RAG & LangGraph repair",
            "54.8% EX · 50/50 AST Guard",
            "Python · LangGraph · QLoRA",
            t["accent"],
            _widget_assay(t),
        ),
        (
            "02",
            "Sanjeevani AI",
            "District healthcare forecasting &",
            "surplus routing + EN/HI/MR bot",
            "48h Stock-Out Prediction",
            "FastAPI · React · BigQuery",
            t["live"],
            _widget_sanjeevani(t),
        ),
        (
            "03",
            "Predictive Fleet",
            "Telematics & workshop analytics",
            "for 30-day breakdown risk scoring",
            "1,000+ Trucks · Blue Energy",
            "Scikit-Learn · Flask · React",
            t["secondary"],
            _widget_fleet(t),
        ),
        (
            "04",
            "AI Email Assistant",
            "Inbox triage & urgency scorer",
            "via TF-IDF + Random Forest API",
            "Urgency 1–5 · Live on Vercel",
            "Next.js · FastAPI · Scikit-Learn",
            t["amber"],
            _widget_email(t),
        ),
    ]

    pad_x = 20
    gap_x = 16
    card_w = (w - 2 * pad_x - gap_x) // 2
    card_h = 120
    gap_y = 14
    start_y = 42

    card_markup: list[str] = []
    for idx, (num, title, line1, line2, metric, stack, accent_col, widget) in enumerate(
        cards
    ):
        col = idx % 2
        row = idx // 2
        cx = pad_x + col * (card_w + gap_x)
        cy = start_y + row * (card_h + gap_y)
        delay = idx * 0.08
        card_markup.append(
            f'<g transform="translate({cx}, {cy})" class="card-in" style="animation-delay: {delay:.2f}s">'
            f'<rect x="0" y="0" width="{card_w}" height="{card_h}" rx="11" fill="{t["surface"]}" stroke="{t["border"]}" stroke-width="1" />'
            f'<rect x="16" y="0" width="32" height="2.5" rx="1.25" fill="{accent_col}" />'
            f'<text x="18" y="25" font-family="{FONT_SANS}" font-size="14.5" font-weight="700">'
            f'<tspan fill="{accent_col}" font-family="{FONT_MONO}" font-size="11.5">{_sanitize_xml(num)} </tspan>'
            f'<tspan fill="{t["text"]}">{_sanitize_xml(title)}</tspan>'
            f"</text>"
            f'<text x="18" y="45" fill="{t["muted"]}" font-family="{FONT_SANS}" font-size="11">{_sanitize_xml(line1)}</text>'
            f'<text x="18" y="60" fill="{t["muted"]}" font-family="{FONT_SANS}" font-size="11">{_sanitize_xml(line2)}</text>'
            f'<text x="18" y="84" fill="{t["text"]}" font-family="{FONT_MONO}" font-size="10.5" font-weight="700">{_sanitize_xml(metric)}</text>'
            f'<text x="18" y="103" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9.5">{_sanitize_xml(stack)}</text>'
            f'<g transform="translate(274, 16)">{widget}</g>'
            f"</g>"
        )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-labelledby="{pid}-title {pid}-desc">
  <title id="{pid}-title">Featured Engineering Systems</title>
  <desc id="{pid}-desc">Assay, Sanjeevani AI, Predictive Fleet Management, and AI Email Assistant.</desc>
  <style>
    @keyframes cardIn {{
      from {{ opacity: 0; transform: translateY(6px); }}
      to {{ opacity: 1; transform: translateY(0); }}
    }}
    @keyframes drawLine {{
      from {{ stroke-dashoffset: 180; }}
      to {{ stroke-dashoffset: 0; }}
    }}
    @keyframes ecgSweep {{
      from {{ stroke-dashoffset: 200; }}
      to {{ stroke-dashoffset: 0; }}
    }}
    .card-in {{ animation: cardIn 0.55s cubic-bezier(0.22, 1, 0.36, 1) both; }}
    .draw-curve {{ stroke-dasharray: 180; stroke-dashoffset: 180; animation: drawLine 1.4s ease-out forwards; }}
    .ecg-trace {{ stroke-dasharray: 200; stroke-dashoffset: 200; animation: ecgSweep 2.8s linear infinite; }}
    @media (prefers-reduced-motion: reduce) {{
      .card-in, .draw-curve, .ecg-trace {{ animation: none; opacity: 1; stroke-dashoffset: 0; transform: none; }}
    }}
  </style>

  <rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="12" fill="{t["bg"]}" stroke="{t["border"]}" stroke-width="1" />
  <text x="22" y="27" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="10.5" font-weight="700" letter-spacing="1.1">FEATURED SYSTEMS</text>
  <text x="{w - 22}" y="27" text-anchor="end" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="10">4 PRODUCTION &amp; RESEARCH BUILDS</text>

  {"".join(card_markup)}
</svg>
'''


def render_activity_svg(stats: ProfileStats, theme_name: str) -> str:
    t = THEMES[theme_name]
    w, h = 900, 214
    pid = f"activity-{theme_name}"

    days = stats.daily_contributions_30d
    max_c = max(days) if days else 0
    commits_30d = sum(days)
    active_days_30d = sum(1 for c in days if c > 0)

    ring_r = 34.0
    circ = 2.0 * math.pi * ring_r
    fill_ratio = min(0.92, max(0.35, active_days_30d / 18.0))
    dash_target = circ * (1.0 - fill_ratio)

    chart_x = 372.0
    chart_w = 500.0
    baseline_y = 120.0
    bar_count = len(days) or 30
    bar_gap = 5.0
    bar_w = (chart_w - bar_gap * (bar_count - 1)) / bar_count

    bars_svg: list[str] = []
    spark_pts: list[tuple[float, float]] = []
    for idx, count in enumerate(days):
        bx = chart_x + idx * (bar_w + bar_gap)
        cx_pt = bx + bar_w / 2.0
        if count <= 0 or max_c <= 0:
            bars_svg.append(
                f'<rect x="{bx:.2f}" y="{baseline_y - 2:.2f}" width="{bar_w:.2f}" '
                f'height="2.00" rx="1" fill="{t["track"]}" />'
            )
            spark_pts.append((cx_pt, baseline_y - 2.0))
            continue

        ratio = count / max_c
        bh = 6.0 + ratio * 58.0
        by = baseline_y - bh
        fill = t["live"] if ratio >= 0.6 else t["accent"]
        delay = idx * 0.015
        spark_pts.append((cx_pt, by))
        bars_svg.append(
            f'<rect x="{bx:.2f}" y="{baseline_y:.2f}" width="{bar_w:.2f}" '
            f'height="0" rx="2" fill="{fill}" opacity="0.88">'
            f'<animate attributeName="height" from="0" to="{bh:.2f}" '
            f'begin="{delay:.3f}s" dur="0.55s" fill="freeze" '
            f'calcMode="spline" keySplines="0.22 1 0.36 1" keyTimes="0;1" />'
            f'<animate attributeName="y" from="{baseline_y:.2f}" to="{by:.2f}" '
            f'begin="{delay:.3f}s" dur="0.55s" fill="freeze" '
            f'calcMode="spline" keySplines="0.22 1 0.36 1" keyTimes="0;1" />'
            f"</rect>"
        )

    poly_points = " ".join(f"{px:.1f},{py:.1f}" for px, py in spark_pts)
    last_x, last_y = spark_pts[-1] if spark_pts else (872.0, baseline_y)

    # Deduplicated upstream repo pills ordered by merged -> open -> closed
    ordered_prs = (
        stats.recent_merged_prs + stats.recent_open_prs + stats.recent_closed_prs
    )
    repo_badges: list[tuple[str, str]] = []
    seen_badge_repos: set[str] = set()
    for pr in ordered_prs:
        if pr.repo in seen_badge_repos:
            continue
        seen_badge_repos.add(pr.repo)
        state = "MERGED" if pr.merged else pr.state
        repo_badges.append((pr.repo, state))

    pills_svg: list[str] = []
    px = 98.0
    for repo_name, state in repo_badges:
        short = repo_name.split("/", 1)[-1]
        pw = max(68.0, len(short) * 6.4 + 28.0)
        if px + pw > w - 26:
            break
        if state == "MERGED":
            dot_col, bg_col, txt_col = t["live"], t["pill_live_bg"], t["live"]
        elif state == "OPEN":
            dot_col, bg_col, txt_col = t["accent"], t["pill_open_bg"], t["accent"]
        else:
            dot_col, bg_col, txt_col = t["muted"], t["pill_closed_bg"], t["muted"]

        pulse = (
            f'<circle cx="{px + 12:.1f}" cy="175" r="3" fill="none" stroke="{dot_col}" stroke-width="1">'
            f'<animate attributeName="r" values="3;6.5;6.5" keyTimes="0;0.7;1" dur="2.2s" repeatCount="indefinite" />'
            f'<animate attributeName="opacity" values="0.8;0;0" keyTimes="0;0.7;1" dur="2.2s" repeatCount="indefinite" />'
            f"</circle>"
            if state == "MERGED"
            else ""
        )
        pills_svg.append(
            f'<rect x="{px:.1f}" y="163" width="{pw:.1f}" height="24" rx="12" fill="{bg_col}" stroke="{dot_col}" stroke-width="0.7" />'
            f"{pulse}"
            f'<circle cx="{px + 12:.1f}" cy="175" r="2.8" fill="{dot_col}" />'
            f'<text x="{px + 21:.1f}" y="178.5" fill="{txt_col}" font-family="{FONT_MONO}" font-size="10" font-weight="600">{_sanitize_xml(short)}</text>'
        )
        px += pw + 8.0

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-labelledby="{pid}-title {pid}-desc">
  <title id="{pid}-title">GitHub Activity &amp; Open-Source Velocity for {_sanitize_xml(stats.username)}</title>
  <desc id="{pid}-desc">{stats.commits_current_year} commits in {stats.year}, {stats.merged_prs_total} merged and {stats.open_external_prs} open external PRs, {commits_30d} contributions in the last 30 days.</desc>
  <style>
    @keyframes sparkDraw {{
      from {{ stroke-dashoffset: 800; }}
      to {{ stroke-dashoffset: 0; }}
    }}
    .spark-line {{ stroke-dasharray: 800; stroke-dashoffset: 800; animation: sparkDraw 1.3s ease-out 0.35s forwards; }}
    @media (prefers-reduced-motion: reduce) {{
      .spark-line {{ animation: none; stroke-dashoffset: 0; }}
    }}
  </style>

  <rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="12" fill="{t["bg"]}" stroke="{t["border"]}" stroke-width="1" />

  <text x="28" y="32" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="10" font-weight="700" letter-spacing="1.1">ACTIVITY &amp; OSS</text>

  <!-- Animated Velocity Ring -->
  <circle cx="72" cy="92" r="{ring_r:.0f}" fill="none" stroke="{t["track"]}" stroke-width="6" />
  <circle cx="72" cy="92" r="{ring_r:.0f}" fill="none" stroke="{t["accent"]}" stroke-width="6" stroke-linecap="round"
          stroke-dasharray="{circ:.2f}" stroke-dashoffset="{circ:.2f}" transform="rotate(-90 72 92)">
    <animate attributeName="stroke-dashoffset" from="{circ:.2f}" to="{dash_target:.2f}"
             dur="1.1s" fill="freeze" calcMode="spline" keySplines="0.22 1 0.36 1" keyTimes="0;1" />
  </circle>
  <text x="72" y="94" text-anchor="middle" fill="{t["text"]}" font-family="{FONT_SANS}" font-size="18" font-weight="800">{_sanitize_xml(_format_number(stats.commits_current_year))}</text>
  <text x="72" y="107" text-anchor="middle" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="8.5">COMMITS</text>

  <!-- Key Metrics -->
  <text x="128" y="72">
    <tspan fill="{t["text"]}" font-family="{FONT_SANS}" font-size="23" font-weight="800">{_sanitize_xml(_format_number(stats.total_external_prs))}</tspan>
    <tspan dx="6" dy="-1" fill="{t["muted"]}" font-family="{FONT_SANS}" font-size="12">external PRs</tspan>
  </text>
  <text x="128" y="95" fill="{t["live"]}" font-family="{FONT_MONO}" font-size="11" font-weight="700">{stats.merged_prs_total} merged · {stats.open_external_prs} open</text>
  <text x="128" y="116" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="10.5">{stats.external_repos_total} upstream repos · {stats.original_repos} builds</text>

  <line x1="348" y1="22" x2="348" y2="136" stroke="{t["border"]}" stroke-width="1" />

  <!-- 30-Day Contribution Rhythm -->
  <text x="372" y="32" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="10" font-weight="700" letter-spacing="1.1">30-DAY RHYTHM</text>
  <text x="872" y="32" text-anchor="end" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="10.5">{commits_30d} contributions · {active_days_30d} active days</text>

  <line x1="372" y1="88" x2="872" y2="88" stroke="{t["border"]}" stroke-width="1" stroke-dasharray="2 4" opacity="0.8" />
  <line x1="372" y1="{baseline_y:.0f}" x2="872" y2="{baseline_y:.0f}" stroke="{t["border"]}" stroke-width="1" />
  {"".join(bars_svg)}
  <polyline points="{poly_points}" fill="none" stroke="{t["secondary"]}" stroke-width="1.4" stroke-linejoin="round" stroke-linecap="round" opacity="0.7" class="spark-line" />
  <circle cx="{last_x:.1f}" cy="{last_y:.1f}" r="3" fill="{t["secondary"]}">
    <animate attributeName="opacity" values="1;0.35;1" dur="2.2s" repeatCount="indefinite" />
  </circle>

  <text x="372" y="136" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9.5">30d ago</text>
  <text x="872" y="136" text-anchor="end" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9.5">today · synced {stats.updated_at.strftime("%Y-%m-%d")}</text>

  <!-- Upstream Ecosystem Strip -->
  <line x1="28" y1="150" x2="872" y2="150" stroke="{t["border"]}" stroke-width="1" />
  <text x="28" y="178.5" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="10" font-weight="700" letter-spacing="0.9">UPSTREAM</text>
  {"".join(pills_svg)}
</svg>
'''


def _pr_table_rows(prs: list[PullRequestItem]) -> list[str]:
    rows = [
        "| Status | Repository | Pull Request | Diff |",
        "| :---: | :--- | :--- | :---: |",
    ]
    for pr in prs:
        status = (
            "MERGED"
            if pr.merged
            else ("DRAFT" if pr.is_draft and pr.state == "OPEN" else pr.state)
        )
        title = _escape_md_cell(_truncate(pr.title, 76))
        rows.append(
            f"| `{status}` | [{pr.repo}](https://github.com/{pr.repo}) | "
            f"[#{pr.number} {title}]({pr.url}) | `+{pr.additions} / -{pr.deletions}` |"
        )
    return rows


def render_pr_markdown(stats: ProfileStats) -> str:
    summary_bits: list[str] = []
    if stats.merged_prs_total > 0:
        summary_bits.append(f"**{stats.merged_prs_total}** merged")
    summary_bits.append(f"**{stats.open_external_prs}** open")
    summary_bits.append(f"**{stats.external_repos_total}** external repositories")

    ordered = stats.recent_merged_prs + stats.recent_open_prs + stats.recent_closed_prs
    featured = ordered[:6]
    remainder = ordered[6:]

    lines = [
        " · ".join(summary_bits)
        + f" *(synced {stats.updated_at.strftime('%Y-%m-%d')} UTC)*",
        "",
    ]
    if featured:
        lines.extend(_pr_table_rows(featured))
    if remainder:
        lines.extend(
            [
                "",
                "<details>",
                f"<summary>Show {len(remainder)} earlier external PRs</summary>",
                "",
                *_pr_table_rows(remainder),
                "",
                "</details>",
            ]
        )
    return "\n".join(lines).strip()


def _normalize_for_diff(text: str) -> str:
    """Ignore only date stamps so unchanged metrics don't cause noisy commits."""
    text = re.sub(r"synced \d{4}-\d{2}-\d{2}", "synced YYYY-MM-DD", text)
    return text


def _write_if_changed(path: Path, content: str) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        existing = path.read_text(encoding="utf-8")
        if _normalize_for_diff(existing) == _normalize_for_diff(content):
            return False
    path.write_text(content, encoding="utf-8", newline="\n")
    return True


def update_readme(readme_path: Path, pr_block: str) -> bool:
    if not readme_path.exists():
        raise RuntimeError(f"README not found at {readme_path}")
    text = readme_path.read_text(encoding="utf-8")
    start_idx = text.find(MARKER_START)
    end_idx = text.find(MARKER_END)
    if start_idx == -1 or end_idx == -1 or end_idx < start_idx:
        raise RuntimeError(
            f"Missing or malformed {MARKER_START} / {MARKER_END} markers in {readme_path}"
        )
    replacement = f"{MARKER_START}\n{pr_block}\n{MARKER_END}"
    updated = text[:start_idx] + replacement + text[end_idx + len(MARKER_END) :]
    return _write_if_changed(readme_path, updated)


def main() -> int:
    profile_token = os.environ.get("PROFILE_TOKEN", "").strip()
    github_token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not profile_token and not github_token:
        print(
            "Error: Set PROFILE_TOKEN (or GITHUB_TOKEN) before running this script.",
            file=sys.stderr,
        )
        return 1

    username = (
        os.environ.get("GITHUB_USERNAME", DEFAULT_USERNAME).strip() or DEFAULT_USERNAME
    )
    if profile_token:
        try:
            stats = fetch_profile_stats(profile_token, username)
        except _GraphQLAuthError:
            if not github_token or github_token == profile_token:
                raise
            print(
                "::warning::PROFILE_TOKEN was rejected with HTTP 401; "
                "falling back to GITHUB_TOKEN. Update or delete the PROFILE_TOKEN repository secret.",
                flush=True,
            )
            stats = fetch_profile_stats(github_token, username)
    else:
        stats = fetch_profile_stats(github_token, username)

    changed_files: list[str] = []
    for theme_name in ("dark", "light"):
        outputs = {
            ASSETS_DIR / f"hero-{theme_name}.svg": render_hero_svg(stats, theme_name),
            ASSETS_DIR / f"projects-{theme_name}.svg": render_projects_svg(theme_name),
            ASSETS_DIR / f"activity-{theme_name}.svg": render_activity_svg(
                stats, theme_name
            ),
        }
        for out_path, svg in outputs.items():
            if _write_if_changed(out_path, svg):
                changed_files.append(str(out_path.relative_to(ROOT_DIR)))

    if update_readme(README_PATH, render_pr_markdown(stats)):
        changed_files.append(str(README_PATH.relative_to(ROOT_DIR)))

    print(f"Profile sync complete for @{stats.username}")
    print(
        f"  Commits {stats.year} : {stats.commits_current_year} "
        f"(30d={sum(stats.daily_contributions_30d)})"
    )
    print(
        f"  External PRs : {stats.merged_prs_total} merged, "
        f"{stats.open_external_prs} open, {stats.closed_unmerged_prs} closed"
    )
    print(
        f"  Files updated: {', '.join(changed_files) if changed_files else 'none (unchanged)'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
