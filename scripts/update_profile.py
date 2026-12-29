#!/usr/bin/env python3
"""Generate adaptive Midnight-Terminal profile SVGs and update README PR index.

Queries the GitHub GraphQL API using PROFILE_TOKEN (falling back to
GITHUB_TOKEN), strictly scoped to public repositories and external open-source
pull requests. Uses only Python's standard library.
"""

from __future__ import annotations

import datetime as dt
import html
import json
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
    "'Segoe UI', -apple-system, BlinkMacSystemFont, "
    "'Helvetica Neue', Arial, sans-serif"
)
FONT_MONO = (
    "'JetBrains Mono', 'Cascadia Code', ui-monospace, "
    "SFMono-Regular, Menlo, Monaco, Consolas, monospace"
)

DISPLAY_NAME = "Shreyash Chandra"
BANNER_ROLE = "AI Systems, Text-to-SQL & Predictive ML Engineer"
BANNER_SUBTITLE = (
    "Building execution-guided LLM pipelines & open-source infra (Python · Rust)"
)
BANNER_EYEBROW = "B.TECH CSE @ COEP TECH '28  ·  PUNE, INDIA"
TERMINAL_CMD = 'whoami --focus "agentic-ai, text-to-sql, fleet-telematics"'

STACK_GROUPS: list[tuple[str, str, list[str]]] = [
    (
        "LANGUAGES",
        "primary",
        ["Python", "TypeScript", "C / C++", "SQL", "Java", "Rust"],
    ),
    (
        "AI & ML",
        "secondary",
        ["LangGraph", "PyTorch", "QLoRA", "Scikit-Learn", "Gemini", "Ollama"],
    ),
    (
        "WEB & DATA",
        "accent",
        ["FastAPI", "Next.js", "React", "PostgreSQL", "BigQuery", "Supabase"],
    ),
    (
        "INFRA",
        "amber",
        ["Docker", "AWS", "Git", "Linux", "n8n"],
    ),
]

THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#0D1117",
        "surface": "#161B22",
        "surface_alt": "#1C2331",
        "primary": "#38BDF8",
        "secondary": "#A78BFA",
        "accent": "#3FB950",
        "amber": "#F59E0B",
        "text": "#E6EDF3",
        "muted": "#8B949E",
        "border": "#30363D",
        "border_strong": "#484F58",
        "track": "#21262D",
        "danger": "#F87171",
        "pill_merged_bg": "#122B1D",
        "pill_open_bg": "#0E253A",
        "pill_draft_bg": "#2B2110",
        "pill_closed_bg": "#21262D",
        "grid": "#1B2230",
        "glow_opacity": "0.16",
    },
    "light": {
        "bg": "#FFFFFF",
        "surface": "#F6F8FA",
        "surface_alt": "#EEF2F6",
        "primary": "#0969DA",
        "secondary": "#8250DF",
        "accent": "#1A7F37",
        "amber": "#9A6700",
        "text": "#1F2328",
        "muted": "#656D76",
        "border": "#D0D7DE",
        "border_strong": "#AFB8C1",
        "track": "#EAEFF5",
        "danger": "#CF222E",
        "pill_merged_bg": "#DAFBE1",
        "pill_open_bg": "#DDF4FF",
        "pill_draft_bg": "#FFF8C5",
        "pill_closed_bg": "#F6F8FA",
        "grid": "#EDF1F5",
        "glow_opacity": "0.10",
    },
}

FALLBACK_LANG_COLORS = [
    "#38BDF8",
    "#A78BFA",
    "#3FB950",
    "#F59E0B",
    "#EC4899",
    "#94A3B8",
]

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
        stargazerCount
        languages(first: 20, orderBy: { field: SIZE, direction: DESC }) {
          edges {
            size
            node {
              name
              color
            }
          }
        }
      }
    }
    contributionsCollection(from: $from, to: $to) {
      totalCommitContributions
      totalIssueContributions
      contributionCalendar {
        weeks {
          contributionDays {
            date
            contributionCount
          }
        }
      }
    }
    issues(states: CLOSED) {
      totalCount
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
        updatedAt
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
class LanguageStat:
    name: str
    size: int
    percentage: float
    color: str


@dataclass(frozen=True)
class ProfileStats:
    username: str
    year: int
    updated_at: dt.datetime
    total_public_repos: int
    original_repos: int
    forked_repos: int
    total_stars: int
    commits_current_year: int
    issues_closed: int
    daily_contributions_30d: list[int]
    merged_prs_total: int
    merged_last_30d: int
    merged_last_90d: int
    closed_unmerged_prs: int
    open_external_prs: int
    open_additions: int
    open_deletions: int
    total_external_prs: int
    acceptance_rate: float | None
    external_repos_total: int
    external_repos_merged: int
    external_repos_open: int
    recent_merged_prs: list[PullRequestItem]
    recent_open_prs: list[PullRequestItem]
    recent_closed_prs: list[PullRequestItem]
    languages: list[LanguageStat]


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


def _format_bytes(num_bytes: int) -> str:
    if num_bytes >= 1_000_000:
        return f"{num_bytes / 1_000_000:.1f} MB"
    if num_bytes >= 1_000:
        return f"{num_bytes / 1_000:.1f} KB"
    return f"{num_bytes} B"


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
            "User-Agent": "profile-readme-updater/2.0",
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

    # 1. Fetch public owner repositories, commits, calendar, and language bytes
    repos: list[dict[str, Any]] = []
    seen_repos: set[str] = set()
    cursor: str | None = None
    total_public_repos = 0
    commits_current_year = 0
    issues_closed = 0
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
            issues_closed = int(user["issues"]["totalCount"])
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
    forked_repos = len(repos) - len(original_repos)
    total_stars = sum(int(r.get("stargazerCount") or 0) for r in repos)

    # Byte-weighted language breakdown across original (non-fork) public repos
    lang_totals: dict[str, int] = {}
    lang_colors: dict[str, str] = {}
    for repo in original_repos:
        edges = (repo.get("languages") or {}).get("edges") or []
        for edge in edges:
            size = int(edge.get("size") or 0)
            lang_node = edge.get("node") or {}
            name = lang_node.get("name")
            if not name or size <= 0:
                continue
            lang_totals[name] = lang_totals.get(name, 0) + size
            if name not in lang_colors and lang_node.get("color"):
                lang_colors[name] = lang_node["color"]

    total_lang_bytes = sum(lang_totals.values())
    sorted_langs = sorted(lang_totals.items(), key=lambda kv: kv[1], reverse=True)
    top_langs: list[LanguageStat] = []
    if total_lang_bytes > 0:
        primary_slice = sorted_langs[:5]
        remainder_bytes = sum(sz for _, sz in sorted_langs[5:])
        for idx, (name, sz) in enumerate(primary_slice):
            pct = (sz / total_lang_bytes) * 100.0
            color = lang_colors.get(name) or FALLBACK_LANG_COLORS[
                idx % len(FALLBACK_LANG_COLORS)
            ]
            top_langs.append(
                LanguageStat(
                    name=name,
                    size=sz,
                    percentage=pct,
                    color=color,
                )
            )
        if remainder_bytes > 0:
            remainder_pct = (remainder_bytes / total_lang_bytes) * 100.0
            if remainder_pct >= 0.1:
                top_langs.append(
                    LanguageStat(
                        name="Other",
                        size=remainder_bytes,
                        percentage=remainder_pct,
                        color="#94A3B8",
                    )
                )

    # 2. Fetch external public pull requests authored by user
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

    cutoff_30d = now - dt.timedelta(days=30)
    cutoff_90d = now - dt.timedelta(days=90)
    merged_30d = sum(1 for p in merged_prs if p.merged_at and p.merged_at >= cutoff_30d)
    merged_90d = sum(1 for p in merged_prs if p.merged_at and p.merged_at >= cutoff_90d)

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
        forked_repos=forked_repos,
        total_stars=total_stars,
        commits_current_year=commits_current_year,
        issues_closed=issues_closed,
        daily_contributions_30d=daily_30d,
        merged_prs_total=len(merged_prs),
        merged_last_30d=merged_30d,
        merged_last_90d=merged_90d,
        closed_unmerged_prs=len(closed_unmerged_prs),
        open_external_prs=len(open_prs),
        open_additions=sum(p.additions for p in open_prs),
        open_deletions=sum(p.deletions for p in open_prs),
        total_external_prs=len(external_prs),
        acceptance_rate=acceptance_rate,
        external_repos_total=len({p.repo for p in external_prs}),
        external_repos_merged=len({p.repo for p in merged_prs}),
        external_repos_open=len({p.repo for p in open_prs}),
        recent_merged_prs=merged_prs[:6],
        recent_open_prs=open_prs,
        recent_closed_prs=closed_unmerged_prs,
        languages=top_langs,
    )


def render_banner_svg(username: str, theme_name: str) -> str:
    t = THEMES[theme_name]
    w, h = 920, 214
    pid = f"banner-{theme_name}"

    dots: list[str] = []
    for gx in range(620, w - 12, 22):
        for gy in range(52, h - 10, 22):
            dots.append(f'<circle cx="{gx}" cy="{gy}" r="1" fill="{t["grid"]}" />')

    arch_nodes = [
        ("AGENTIC AI", "LangGraph · QLoRA · RAG", t["primary"], 58),
        ("ML & DATA", "PyTorch · Scikit · BigQuery", t["secondary"], 108),
        ("SYSTEMS", "FastAPI · Rust · Docker", t["accent"], 158),
    ]
    node_svg: list[str] = [
        f'<line x1="654" y1="78" x2="654" y2="178" stroke="{t["border_strong"]}" '
        f'stroke-width="1.5" stroke-dasharray="3 3" />'
    ]
    for label, sub, dot_color, ny in arch_nodes:
        node_svg.append(
            f'<g transform="translate(636, {ny})">'
            f'<rect x="0" y="0" width="260" height="40" rx="8" '
            f'fill="{t["surface"]}" stroke="{t["border"]}" stroke-width="1" />'
            f'<circle cx="18" cy="20" r="4.5" fill="{dot_color}" />'
            f'<text x="32" y="16" fill="{t["text"]}" font-family="{FONT_MONO}" '
            f'font-size="10" font-weight="700" letter-spacing="0.6">{_sanitize_xml(label)}</text>'
            f'<text x="32" y="31" fill="{t["muted"]}" font-family="{FONT_SANS}" '
            f'font-size="10.5">{_sanitize_xml(sub)}</text>'
            f"</g>"
        )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-labelledby="{pid}-title {pid}-desc">
  <title id="{pid}-title">{_sanitize_xml(DISPLAY_NAME)} — GitHub Profile Banner</title>
  <desc id="{pid}-desc">{_sanitize_xml(BANNER_ROLE)} · {_sanitize_xml(BANNER_SUBTITLE)}</desc>
  <style>
    @keyframes pulseDot {{
      0%, 100% {{ opacity: 1; }}
      50% {{ opacity: 0.35; }}
    }}
    @keyframes blinkCursor {{
      0%, 49% {{ opacity: 1; }}
      50%, 100% {{ opacity: 0; }}
    }}
    .live-dot {{ animation: pulseDot 2.2s ease-in-out infinite; }}
    .term-cursor {{ animation: blinkCursor 1.1s steps(1) infinite; }}
  </style>
  <defs>
    <linearGradient id="{pid}-accent" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="{t["primary"]}" />
      <stop offset="55%" stop-color="{t["secondary"]}" />
      <stop offset="100%" stop-color="{t["accent"]}" />
    </linearGradient>
    <radialGradient id="{pid}-glow-l" cx="12%" cy="30%" r="55%">
      <stop offset="0%" stop-color="{t["primary"]}" stop-opacity="{t["glow_opacity"]}" />
      <stop offset="100%" stop-color="{t["primary"]}" stop-opacity="0" />
    </radialGradient>
    <radialGradient id="{pid}-glow-r" cx="92%" cy="85%" r="48%">
      <stop offset="0%" stop-color="{t["secondary"]}" stop-opacity="{t["glow_opacity"]}" />
      <stop offset="100%" stop-color="{t["secondary"]}" stop-opacity="0" />
    </radialGradient>
    <clipPath id="{pid}-clip">
      <rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="14" />
    </clipPath>
  </defs>

  <g clip-path="url(#{pid}-clip)">
    <rect x="0" y="0" width="{w}" height="{h}" fill="{t["bg"]}" />
    <rect x="0" y="0" width="{w}" height="{h}" fill="url(#{pid}-glow-l)" />
    <rect x="0" y="0" width="{w}" height="{h}" fill="url(#{pid}-glow-r)" />
    <g>{"".join(dots)}</g>

    <!-- Terminal Window Chrome -->
    <rect x="0" y="0" width="{w}" height="38" fill="{t["surface"]}" />
    <rect x="0" y="0" width="{w}" height="2.5" fill="url(#{pid}-accent)" />
    <line x1="0" y1="38" x2="{w}" y2="38" stroke="{t["border"]}" stroke-width="1" />
    <circle cx="24" cy="20" r="5" fill="#FF5F56" />
    <circle cx="42" cy="20" r="5" fill="#FFBD2E" />
    <circle cx="60" cy="20" r="5" fill="#27C93F" />
    <text x="82" y="24" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="11">~/{_sanitize_xml(username)}/README.md</text>

    <!-- Availability Pill -->
    <rect x="692" y="9" width="206" height="22" rx="11" fill="{t["pill_merged_bg"]}" stroke="{t["accent"]}" stroke-width="0.9" />
    <circle cx="707" cy="20" r="3.5" fill="{t["accent"]}" class="live-dot" />
    <text x="718" y="23.5" fill="{t["accent"]}" font-family="{FONT_MONO}" font-size="9.5" font-weight="700" letter-spacing="0.4">OPEN TO INTERNSHIPS &amp; OSS</text>

    <!-- Left Editorial Hero -->
    <text x="32" y="72" fill="{t["primary"]}" font-family="{FONT_MONO}" font-size="11" font-weight="700" letter-spacing="0.8">{_sanitize_xml(BANNER_EYEBROW)}</text>
    <text x="32" y="114" fill="{t["text"]}" font-family="{FONT_SANS}" font-size="36" font-weight="800" letter-spacing="-0.8">{_sanitize_xml(DISPLAY_NAME)}</text>
    <text x="32" y="143" fill="{t["text"]}" font-family="{FONT_SANS}" font-size="15.5" font-weight="600">{_sanitize_xml(BANNER_ROLE)}</text>
    <text x="32" y="166" fill="{t["muted"]}" font-family="{FONT_SANS}" font-size="12.5">{_sanitize_xml(BANNER_SUBTITLE)}</text>

    <!-- Interactive Prompt Strip -->
    <rect x="32" y="179" width="572" height="24" rx="6" fill="{t["surface"]}" stroke="{t["border"]}" stroke-width="1" />
    <text x="44" y="195" font-family="{FONT_MONO}" font-size="11">
      <tspan fill="{t["accent"]}" font-weight="700">$ </tspan>
      <tspan fill="{t["text"]}">{_sanitize_xml(TERMINAL_CMD)}</tspan>
    </text>
    <rect x="440" y="185" width="7" height="12" rx="1" fill="{t["primary"]}" class="term-cursor" />

    <!-- Right Architecture Nodes -->
    {"".join(node_svg)}
  </g>

  <rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="14" fill="none" stroke="{t["border"]}" stroke-width="1.2" />
</svg>
'''


def render_stats_card_svg(stats: ProfileStats, theme_name: str) -> str:
    t = THEMES[theme_name]
    w, h = 490, 304
    pid = f"stats-{theme_name}"

    if stats.merged_prs_total > 0:
        rate_value = (
            f"{stats.acceptance_rate:.1f}%"
            if stats.acceptance_rate is not None
            else "—"
        )
        resolved = stats.merged_prs_total + stats.closed_unmerged_prs
        tiles = [
            (
                "MERGED PRs",
                _format_number(stats.merged_prs_total),
                f"30d: {stats.merged_last_30d} · 90d: {stats.merged_last_90d}",
                t["accent"],
            ),
            (
                "ACCEPTANCE",
                rate_value,
                f"{stats.merged_prs_total}/{resolved} resolved",
                t["primary"],
            ),
            (
                "OPEN OSS PRs",
                _format_number(stats.open_external_prs),
                f"Across {stats.external_repos_open} repos",
                t["secondary"],
            ),
            (
                f"COMMITS ({stats.year})",
                _format_number(stats.commits_current_year),
                f"{sum(stats.daily_contributions_30d)} in last 30d",
                t["accent"],
            ),
            (
                "PUBLIC REPOS",
                _format_number(stats.total_public_repos),
                f"{stats.original_repos} original · {stats.forked_repos} forks",
                t["primary"],
            ),
            (
                "OSS REPOS",
                _format_number(stats.external_repos_total),
                f"{stats.total_external_prs} external PRs",
                t["secondary"],
            ),
        ]
    else:
        open_diff = f"+{_format_number(stats.open_additions)} / -{_format_number(stats.open_deletions)}"
        tiles = [
            (
                f"COMMITS ({stats.year})",
                _format_number(stats.commits_current_year),
                f"{sum(stats.daily_contributions_30d)} in last 30d",
                t["accent"],
            ),
            (
                "ACTIVE OSS PRs",
                _format_number(stats.open_external_prs),
                f"Across {stats.external_repos_open} repos",
                t["primary"],
            ),
            (
                "UPSTREAM REPOS",
                _format_number(stats.external_repos_total),
                f"{stats.total_external_prs} PRs submitted",
                t["secondary"],
            ),
            (
                "OPEN DIFF",
                f"+{_format_number(stats.open_additions)}",
                open_diff,
                t["accent"],
            ),
            (
                "PUBLIC REPOS",
                _format_number(stats.total_public_repos),
                f"{stats.original_repos} original · {stats.forked_repos} forks",
                t["primary"],
            ),
            (
                "ORIGINAL BUILDS",
                _format_number(stats.original_repos),
                f"{stats.issues_closed} issues closed",
                t["secondary"],
            ),
        ]

    pad_x = 18
    header_h = 52
    gap = 10
    cols = 3
    tile_w = (w - 2 * pad_x - (cols - 1) * gap) / cols
    tile_h = 78

    tile_markup: list[str] = []
    for idx, (label, value, sub, bar_color) in enumerate(tiles):
        col = idx % cols
        row = idx // cols
        tx = pad_x + col * (tile_w + gap)
        ty = header_h + row * (tile_h + gap)
        tile_markup.append(
            f'<g transform="translate({tx:.1f}, {ty:.1f})">'
            f'<rect x="0" y="0" width="{tile_w:.1f}" height="{tile_h}" rx="9" '
            f'fill="{t["surface"]}" stroke="{t["border"]}" stroke-width="1" />'
            f'<rect x="11" y="10" width="22" height="2.5" rx="1.25" fill="{bar_color}" />'
            f'<text x="11" y="27" fill="{t["muted"]}" font-family="{FONT_MONO}" '
            f'font-size="9" font-weight="700" letter-spacing="0.5">{_sanitize_xml(label)}</text>'
            f'<text x="11" y="53" fill="{t["text"]}" font-family="{FONT_SANS}" '
            f'font-size="22" font-weight="800">{_sanitize_xml(value)}</text>'
            f'<text x="11" y="69" fill="{t["muted"]}" font-family="{FONT_SANS}" '
            f'font-size="9.5">{_sanitize_xml(_truncate(sub, 23))}</text>'
            f"</g>"
        )

    # 30-day contribution sparkline
    days = stats.daily_contributions_30d
    max_c = max(days) if days else 0
    commits_30d = sum(days)
    active_days_30d = sum(1 for c in days if c > 0)

    spark_x = pad_x + 12
    spark_w = w - 2 * (pad_x + 12)
    bar_count = len(days) or 30
    bar_gap = 4.0
    bar_w = (spark_w - bar_gap * (bar_count - 1)) / bar_count
    bars_svg: list[str] = []
    for idx, count in enumerate(days):
        bx = spark_x + idx * (bar_w + bar_gap)
        if count <= 0 or max_c <= 0:
            bh = 3.0
            fill = t["track"]
        else:
            ratio = count / max_c
            bh = 4.0 + ratio * 18.0
            fill = t["accent"] if ratio >= 0.6 else t["primary"]
        by = 274.0 - bh
        bars_svg.append(
            f'<rect x="{bx:.2f}" y="{by:.2f}" width="{bar_w:.2f}" height="{bh:.2f}" '
            f'rx="2" fill="{fill}" />'
        )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-labelledby="{pid}-title {pid}-desc">
  <title id="{pid}-title">Live GitHub Telemetry for {_sanitize_xml(stats.username)}</title>
  <desc id="{pid}-desc">Commits ({stats.year}): {stats.commits_current_year}, Open external PRs: {stats.open_external_prs}, Merged external PRs: {stats.merged_prs_total}, Public repos: {stats.total_public_repos}</desc>
  <defs>
    <linearGradient id="{pid}-bar" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="{t["primary"]}" />
      <stop offset="55%" stop-color="{t["secondary"]}" />
      <stop offset="100%" stop-color="{t["accent"]}" />
    </linearGradient>
    <clipPath id="{pid}-clip">
      <rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="14" />
    </clipPath>
  </defs>

  <g clip-path="url(#{pid}-clip)">
    <rect x="0" y="0" width="{w}" height="{h}" fill="{t["bg"]}" />
    <rect x="0" y="0" width="{w}" height="3" fill="url(#{pid}-bar)" />

    <circle cx="24" cy="27" r="4" fill="{t["primary"]}" />
    <text x="36" y="31" fill="{t["text"]}" font-family="{FONT_SANS}" font-size="14" font-weight="700">Live GitHub Telemetry</text>
    <text x="{w - 18}" y="30" text-anchor="end" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9.5">GRAPHQL · LIVE</text>

    {"".join(tile_markup)}

    <!-- 30d Sparkline -->
    <rect x="{pad_x}" y="226" width="{w - 2 * pad_x}" height="56" rx="9" fill="{t["surface"]}" stroke="{t["border"]}" stroke-width="1" />
    <text x="{pad_x + 12}" y="242" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9" font-weight="700" letter-spacing="0.5">30-DAY ACTIVITY</text>
    <text x="{w - pad_x - 12}" y="242" text-anchor="end" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9">{commits_30d} contributions · {active_days_30d} active days</text>
    {"".join(bars_svg)}

    <text x="{pad_x}" y="{h - 10}" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9">PUBLIC NON-PRIVATE SCOPE</text>
    <text x="{w - pad_x}" y="{h - 10}" text-anchor="end" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9">SYNC {stats.updated_at.strftime("%Y-%m-%d")}</text>
  </g>

  <rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="14" fill="none" stroke="{t["border"]}" stroke-width="1.2" />
</svg>
'''


def _badge_svg(
    x: float,
    y: float,
    label: str,
    fg: str,
    bg: str,
    border: str,
    width: float = 64,
) -> str:
    return (
        f'<g transform="translate({x:.1f}, {y:.1f})">'
        f'<rect x="0" y="0" width="{width:.1f}" height="20" rx="10" '
        f'fill="{bg}" stroke="{border}" stroke-width="0.9" />'
        f'<text x="{width / 2:.1f}" y="13.5" text-anchor="middle" '
        f'fill="{fg}" font-family="{FONT_MONO}" font-size="9.5" '
        f'font-weight="700" letter-spacing="0.4">{_sanitize_xml(label)}</text>'
        f"</g>"
    )


def _render_pr_row(
    pr: PullRequestItem,
    y: float,
    w: int,
    t: dict[str, str],
    show_connector: bool,
    row_h: int = 54,
) -> str:
    pad_x = 22
    card_x = 44
    card_w = w - card_x - pad_x
    rail_x = pad_x + 7

    if pr.merged:
        badge_label, fg, bg = "MERGED", t["accent"], t["pill_merged_bg"]
    elif pr.state == "OPEN":
        if pr.is_draft:
            badge_label, fg, bg = "DRAFT", t["amber"], t["pill_draft_bg"]
        else:
            badge_label, fg, bg = "OPEN", t["primary"], t["pill_open_bg"]
    else:
        badge_label, fg, bg = "CLOSED", t["muted"], t["pill_closed_bg"]

    repo_label = f"{_truncate(pr.repo, 38)} #{pr.number}"
    title_label = _truncate(pr.title, 70)
    date_label = pr.sort_date.strftime("%Y-%m-%d")
    diff_add = f"+{_format_number(pr.additions)}"
    diff_del = f"-{_format_number(pr.deletions)}"

    connector = ""
    if show_connector:
        connector = (
            f'<line x1="{rail_x}" y1="{y + 26}" x2="{rail_x}" y2="{y + row_h + 26}" '
            f'stroke="{t["border_strong"]}" stroke-width="1.5" stroke-dasharray="3 3" />'
        )

    return (
        f"{connector}"
        f'<circle cx="{rail_x}" cy="{y + 26}" r="4.5" fill="{fg}" stroke="{t["bg"]}" stroke-width="2" />'
        f'<rect x="{card_x}" y="{y + 4}" width="{card_w}" height="{row_h - 8}" rx="9" '
        f'fill="{t["surface"]}" stroke="{t["border"]}" stroke-width="1" />'
        f"{_badge_svg(card_x + 12, y + 17, badge_label, fg, bg, fg, width=64)}"
        f'<text x="{card_x + 88}" y="{y + 22}" fill="{t["primary"]}" '
        f'font-family="{FONT_MONO}" font-size="11.5" font-weight="700">{_sanitize_xml(repo_label)}</text>'
        f'<text x="{card_x + 88}" y="{y + 39}" fill="{t["text"]}" '
        f'font-family="{FONT_SANS}" font-size="12">{_sanitize_xml(title_label)}</text>'
        f'<text x="{card_x + card_w - 14}" y="{y + 22}" text-anchor="end" '
        f'fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="10.5">{_sanitize_xml(date_label)}</text>'
        f'<text x="{card_x + card_w - 14}" y="{y + 39}" text-anchor="end" '
        f'font-family="{FONT_MONO}" font-size="10.5" font-weight="600">'
        f'<tspan fill="{t["accent"]}">{_sanitize_xml(diff_add)}</tspan>'
        f'<tspan fill="{t["muted"]}"> / </tspan>'
        f'<tspan fill="{t["danger"]}">{_sanitize_xml(diff_del)}</tspan>'
        f"</text>"
    )


def render_pr_tracker_svg(stats: ProfileStats, theme_name: str) -> str:
    t = THEMES[theme_name]
    w = 920
    pid = f"pr-{theme_name}"
    row_h = 54

    merged_rows = stats.recent_merged_prs[:6]
    open_rows = stats.recent_open_prs[:6]
    closed_rows = stats.recent_closed_prs[:3]

    y = 68
    body_parts: list[str] = []

    if merged_rows:
        body_parts.append(
            f'<text x="22" y="{y + 12}" fill="{t["muted"]}" font-family="{FONT_MONO}" '
            f'font-size="10" font-weight="700" letter-spacing="0.8">ACCEPTED (MERGED) EXTERNAL PRs</text>'
        )
        y += 22
        for idx, pr in enumerate(merged_rows):
            body_parts.append(
                _render_pr_row(
                    pr,
                    y,
                    w,
                    t,
                    show_connector=idx < len(merged_rows) - 1,
                    row_h=row_h,
                )
            )
            y += row_h

        if open_rows:
            y += 12
            body_parts.append(
                f'<text x="22" y="{y + 12}" fill="{t["muted"]}" font-family="{FONT_MONO}" '
                f'font-size="10" font-weight="700" letter-spacing="0.8">ACTIVE OPEN EXTERNAL PRs</text>'
            )
            y += 22
            for idx, pr in enumerate(open_rows[:4]):
                body_parts.append(
                    _render_pr_row(
                        pr,
                        y,
                        w,
                        t,
                        show_connector=idx < min(len(open_rows), 4) - 1,
                        row_h=row_h,
                    )
                )
                y += row_h
    elif open_rows:
        body_parts.append(
            f'<text x="22" y="{y + 12}" fill="{t["muted"]}" font-family="{FONT_MONO}" '
            f'font-size="10" font-weight="700" letter-spacing="0.8">ACTIVE UPSTREAM PRs IN REVIEW</text>'
        )
        y += 22
        for idx, pr in enumerate(open_rows):
            body_parts.append(
                _render_pr_row(
                    pr,
                    y,
                    w,
                    t,
                    show_connector=idx < len(open_rows) - 1,
                    row_h=row_h,
                )
            )
            y += row_h
    elif closed_rows:
        body_parts.append(
            f'<text x="22" y="{y + 12}" fill="{t["muted"]}" font-family="{FONT_MONO}" '
            f'font-size="10" font-weight="700" letter-spacing="0.8">RECENT EXTERNAL PRs</text>'
        )
        y += 22
        for idx, pr in enumerate(closed_rows):
            body_parts.append(
                _render_pr_row(
                    pr,
                    y,
                    w,
                    t,
                    show_connector=idx < len(closed_rows) - 1,
                    row_h=row_h,
                )
            )
            y += row_h

    h = y + 36

    # Summary pills in header (only show MERGED when > 0, always show OPEN & REPOS)
    pills: list[tuple[str, str, str, float]] = []
    if stats.merged_prs_total > 0:
        pills.append(
            (
                f"{stats.merged_prs_total} MERGED",
                t["accent"],
                t["pill_merged_bg"],
                88.0,
            )
        )
    pills.append(
        (
            f"{stats.open_external_prs} OPEN",
            t["primary"],
            t["pill_open_bg"],
            76.0,
        )
    )
    pills.append(
        (
            f"{stats.external_repos_total} REPOS",
            t["secondary"],
            t["pill_closed_bg"],
            80.0,
        )
    )

    header_pills = ""
    cursor_x = float(w - 22)
    for label, fg, bg, pw in reversed(pills):
        cursor_x -= pw
        header_pills += _badge_svg(cursor_x, 19, label, fg, bg, fg, width=pw)
        cursor_x -= 8

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-labelledby="{pid}-title {pid}-desc">
  <title id="{pid}-title">Open-Source Contributions for {_sanitize_xml(stats.username)}</title>
  <desc id="{pid}-desc">{stats.open_external_prs} open and {stats.merged_prs_total} merged external pull requests across {stats.external_repos_total} repositories.</desc>
  <defs>
    <linearGradient id="{pid}-bar" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="{t["accent"]}" />
      <stop offset="50%" stop-color="{t["primary"]}" />
      <stop offset="100%" stop-color="{t["secondary"]}" />
    </linearGradient>
    <clipPath id="{pid}-clip">
      <rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="14" />
    </clipPath>
  </defs>

  <g clip-path="url(#{pid}-clip)">
    <rect x="0" y="0" width="{w}" height="{h}" fill="{t["bg"]}" />
    <rect x="0" y="0" width="{w}" height="3" fill="url(#{pid}-bar)" />

    <circle cx="28" cy="29" r="4" fill="{t["accent"]}" />
    <text x="41" y="33" fill="{t["text"]}" font-family="{FONT_SANS}" font-size="15" font-weight="700">Open-Source Contributions</text>
    {header_pills}
    <line x1="22" y1="52" x2="{w - 22}" y2="52" stroke="{t["border"]}" stroke-width="1" />

    {"".join(body_parts)}

    <line x1="22" y1="{h - 28}" x2="{w - 22}" y2="{h - 28}" stroke="{t["border"]}" stroke-width="1" />
    <text x="22" y="{h - 11}" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9.5">EXTERNAL PUBLIC REPOS ONLY (EXCLUDES {_sanitize_xml(stats.username.upper())}/*)</text>
    <text x="{w - 22}" y="{h - 11}" text-anchor="end" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9.5">TOTAL {stats.total_external_prs} PRs  ·  SYNC {stats.updated_at.strftime("%Y-%m-%d")}</text>
  </g>

  <rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="14" fill="none" stroke="{t["border"]}" stroke-width="1.2" />
</svg>
'''


def render_languages_card_svg(stats: ProfileStats, theme_name: str) -> str:
    t = THEMES[theme_name]
    w, h = 440, 276
    pid = f"langs-{theme_name}"
    langs = stats.languages[:6]

    pad_x = 22
    bar_w = w - 2 * pad_x
    bar_y = 58
    bar_h = 14

    segments: list[str] = []
    if langs:
        pct_sum = sum(l.percentage for l in langs) or 100.0
        raw_widths = [(l.percentage / pct_sum) * bar_w for l in langs]
        min_seg = 2.0
        adjusted = [max(min_seg, rw) for rw in raw_widths]
        excess = sum(adjusted) - bar_w
        if excess > 0:
            widest_idx = max(range(len(adjusted)), key=lambda i: adjusted[i])
            adjusted[widest_idx] = max(min_seg, adjusted[widest_idx] - excess)
        cursor_x = float(pad_x)
        for idx, (lang, seg_w) in enumerate(zip(langs, adjusted)):
            if idx == len(langs) - 1:
                seg_w = max(0.0, (pad_x + bar_w) - cursor_x)
            if seg_w > 0:
                segments.append(
                    f'<rect x="{cursor_x:.2f}" y="{bar_y}" width="{seg_w:.2f}" '
                    f'height="{bar_h}" fill="{_sanitize_xml(lang.color)}" />'
                )
            cursor_x += seg_w
    else:
        segments.append(
            f'<rect x="{pad_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" fill="{t["track"]}" />'
        )

    legend_parts: list[str] = []
    col_w = (w - 2 * pad_x - 16) / 2
    row_step = 46
    if langs:
        for idx, lang in enumerate(langs):
            col = idx % 2
            row = idx // 2
            lx = pad_x + col * (col_w + 16)
            ly = 98 + row * row_step
            legend_parts.append(
                f'<g transform="translate({lx:.1f}, {ly:.1f})">'
                f'<rect x="0" y="0" width="{col_w:.1f}" height="36" rx="8" '
                f'fill="{t["surface"]}" stroke="{t["border"]}" stroke-width="1" />'
                f'<circle cx="14" cy="14" r="4.5" fill="{_sanitize_xml(lang.color)}" />'
                f'<text x="25" y="17.5" fill="{t["text"]}" font-family="{FONT_SANS}" '
                f'font-size="11.5" font-weight="600">{_sanitize_xml(_truncate(lang.name, 16))}</text>'
                f'<text x="{col_w - 10:.1f}" y="17.5" text-anchor="end" fill="{t["primary"]}" '
                f'font-family="{FONT_MONO}" font-size="10.5" font-weight="700">'
                f"{lang.percentage:.1f}%</text>"
                f'<text x="25" y="30" fill="{t["muted"]}" font-family="{FONT_MONO}" '
                f'font-size="9">{_sanitize_xml(_format_bytes(lang.size))}</text>'
                f"</g>"
            )
    else:
        legend_parts.append(
            f'<text x="{pad_x}" y="114" fill="{t["muted"]}" font-family="{FONT_SANS}" '
            f'font-size="12">No language data found across public original repositories.</text>'
        )

    summary_desc = (
        ", ".join(f"{l.name} {l.percentage:.1f}%" for l in langs) or "No languages"
    )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-labelledby="{pid}-title {pid}-desc">
  <title id="{pid}-title">Language Footprint for {_sanitize_xml(stats.username)}</title>
  <desc id="{pid}-desc">Byte-weighted languages across public non-fork repos: {_sanitize_xml(summary_desc)}</desc>
  <defs>
    <linearGradient id="{pid}-bar" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="{t["secondary"]}" />
      <stop offset="100%" stop-color="{t["primary"]}" />
    </linearGradient>
    <clipPath id="{pid}-clip">
      <rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="14" />
    </clipPath>
    <clipPath id="{pid}-track">
      <rect x="{pad_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="7" />
    </clipPath>
  </defs>

  <g clip-path="url(#{pid}-clip)">
    <rect x="0" y="0" width="{w}" height="{h}" fill="{t["bg"]}" />
    <rect x="0" y="0" width="{w}" height="3" fill="url(#{pid}-bar)" />

    <circle cx="26" cy="29" r="4" fill="{t["secondary"]}" />
    <text x="38" y="33" fill="{t["text"]}" font-family="{FONT_SANS}" font-size="14" font-weight="700">Language Footprint</text>
    <text x="{w - pad_x}" y="32" text-anchor="end" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9.5">ORIGINAL · {stats.original_repos} REPOS</text>

    <rect x="{pad_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="7" fill="{t["track"]}" />
    <g clip-path="url(#{pid}-track)">
      {"".join(segments)}
    </g>

    {"".join(legend_parts)}

    <text x="{pad_x}" y="{h - 12}" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9">BYTE-WEIGHTED · EXCLUDES FORKS</text>
    <text x="{w - pad_x}" y="{h - 12}" text-anchor="end" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9">SYNC {stats.updated_at.strftime("%Y-%m-%d")}</text>
  </g>

  <rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="14" fill="none" stroke="{t["border"]}" stroke-width="1.2" />
</svg>
'''


def render_stack_card_svg(theme_name: str) -> str:
    t = THEMES[theme_name]
    w, h = 480, 276
    pid = f"stack-{theme_name}"
    pad_x = 18

    rows_svg: list[str] = []
    for row_idx, (cat_label, color_key, items) in enumerate(STACK_GROUPS):
        ry = 56 + row_idx * 49
        accent = t[color_key]
        rows_svg.append(
            f'<rect x="{pad_x}" y="{ry}" width="{w - 2 * pad_x}" height="40" rx="9" '
            f'fill="{t["surface"]}" stroke="{t["border"]}" stroke-width="1" />'
            f'<rect x="{pad_x}" y="{ry + 9}" width="3" height="22" rx="1.5" fill="{accent}" />'
            f'<text x="{pad_x + 11}" y="{ry + 24}" fill="{t["muted"]}" '
            f'font-family="{FONT_MONO}" font-size="9" font-weight="700" '
            f'letter-spacing="0.5">{_sanitize_xml(cat_label)}</text>'
        )
        px = float(pad_x + 84)
        for item in items:
            pw = max(34.0, len(item) * 5.6 + 11.0)
            if px + pw > w - pad_x - 6:
                raise ValueError(
                    f"Stack pill {item!r} overflows row {cat_label!r} in stack card"
                )
            rows_svg.append(
                f'<rect x="{px:.1f}" y="{ry + 9}" width="{pw:.1f}" height="22" rx="6" '
                f'fill="{t["surface_alt"]}" stroke="{t["border"]}" stroke-width="0.9" />'
                f'<text x="{px + pw / 2:.1f}" y="{ry + 23.5}" text-anchor="middle" '
                f'fill="{t["text"]}" font-family="{FONT_MONO}" font-size="9" '
                f'font-weight="600">{_sanitize_xml(item)}</text>'
            )
            px += pw + 4.0

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-labelledby="{pid}-title {pid}-desc">
  <title id="{pid}-title">Core Engineering Stack</title>
  <desc id="{pid}-desc">Languages, AI/ML frameworks, web/data systems, and infrastructure tools.</desc>
  <defs>
    <linearGradient id="{pid}-bar" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="{t["primary"]}" />
      <stop offset="50%" stop-color="{t["secondary"]}" />
      <stop offset="100%" stop-color="{t["amber"]}" />
    </linearGradient>
    <clipPath id="{pid}-clip">
      <rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="14" />
    </clipPath>
  </defs>

  <g clip-path="url(#{pid}-clip)">
    <rect x="0" y="0" width="{w}" height="{h}" fill="{t["bg"]}" />
    <rect x="0" y="0" width="{w}" height="3" fill="url(#{pid}-bar)" />

    <circle cx="26" cy="29" r="4" fill="{t["primary"]}" />
    <text x="38" y="33" fill="{t["text"]}" font-family="{FONT_SANS}" font-size="14" font-weight="700">Core Engineering Stack</text>
    <text x="{w - pad_x}" y="32" text-anchor="end" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9.5">DAILY DRIVERS</text>

    {"".join(rows_svg)}

    <text x="{pad_x}" y="{h - 12}" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9">PYTHON · TYPESCRIPT · RUST (LEARNING)</text>
    <text x="{w - pad_x}" y="{h - 12}" text-anchor="end" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9">ZERO EXTERNAL BADGES</text>
  </g>

  <rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="14" fill="none" stroke="{t["border"]}" stroke-width="1.2" />
</svg>
'''


def render_pr_markdown(stats: ProfileStats) -> str:
    summary_bits: list[str] = []
    if stats.merged_prs_total > 0:
        rate_str = (
            f"{stats.acceptance_rate:.1f}%"
            if stats.acceptance_rate is not None
            else "—"
        )
        summary_bits.append(
            f"**{stats.merged_prs_total}** merged (30d: `{stats.merged_last_30d}` · 90d: `{stats.merged_last_90d}`)"
        )
        summary_bits.append(f"Acceptance: **`{rate_str}`**")
    summary_bits.append(f"**{stats.open_external_prs}** open")
    summary_bits.append(f"**{stats.external_repos_total}** external repos")

    lines = [
        f"> **Live Snapshot ({stats.updated_at.strftime('%Y-%m-%d')} UTC):** "
        + " · ".join(summary_bits)
        + f" · Scope: external public repos only (excludes `{stats.username}/*`).",
        "",
        "<details>",
        f"<summary><strong>View clickable PR index ({stats.total_external_prs} external PRs)</strong></summary>",
        "",
    ]

    if stats.recent_merged_prs:
        lines.extend(
            [
                "#### Accepted (Merged)",
                "",
                "| Status | Repository | Pull Request | Diff | Merged |",
                "| :---: | :--- | :--- | :---: | :---: |",
            ]
        )
        for pr in stats.recent_merged_prs:
            title = _escape_md_cell(_truncate(pr.title, 80))
            merged_date = pr.merged_at.strftime("%Y-%m-%d") if pr.merged_at else "—"
            lines.append(
                f"| `MERGED` | [{pr.repo}](https://github.com/{pr.repo}) | "
                f"[#{pr.number} {title}]({pr.url}) | "
                f"`+{pr.additions} / -{pr.deletions}` | {merged_date} |"
            )
        lines.append("")

    active_rows = (
        stats.recent_open_prs
        if stats.recent_merged_prs
        else (stats.recent_open_prs + stats.recent_closed_prs)[:10]
    )
    if active_rows:
        lines.extend(
            [
                "#### Active & Recent External PRs",
                "",
                "| Status | Repository | Pull Request | Diff | Date |",
                "| :---: | :--- | :--- | :---: | :---: |",
            ]
        )
        for pr in active_rows:
            title = _escape_md_cell(_truncate(pr.title, 80))
            status = "DRAFT" if pr.is_draft and pr.state == "OPEN" else pr.state
            date_str = pr.sort_date.strftime("%Y-%m-%d")
            lines.append(
                f"| `{status}` | [{pr.repo}](https://github.com/{pr.repo}) | "
                f"[#{pr.number} {title}]({pr.url}) | "
                f"`+{pr.additions} / -{pr.deletions}` | {date_str} |"
            )

    lines.extend(["", "</details>"])
    return "\n".join(lines).strip()


def _normalize_for_diff(text: str) -> str:
    """Ignore only date stamps so unchanged metrics don't cause noisy commits."""
    text = re.sub(r"SYNC \d{4}-\d{2}-\d{2}", "SYNC YYYY-MM-DD", text)
    text = re.sub(
        r"Live Snapshot \(\d{4}-\d{2}-\d{2} UTC\)",
        "Live Snapshot (YYYY-MM-DD UTC)",
        text,
    )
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
            ASSETS_DIR / f"banner-{theme_name}.svg": render_banner_svg(
                username, theme_name
            ),
            ASSETS_DIR / f"stats-card-{theme_name}.svg": render_stats_card_svg(
                stats, theme_name
            ),
            ASSETS_DIR / f"pr-tracker-{theme_name}.svg": render_pr_tracker_svg(
                stats, theme_name
            ),
            ASSETS_DIR / f"languages-card-{theme_name}.svg": render_languages_card_svg(
                stats, theme_name
            ),
            ASSETS_DIR / f"stack-card-{theme_name}.svg": render_stack_card_svg(
                theme_name
            ),
        }
        for out_path, svg in outputs.items():
            if _write_if_changed(out_path, svg):
                changed_files.append(str(out_path.relative_to(ROOT_DIR)))

    if update_readme(README_PATH, render_pr_markdown(stats)):
        changed_files.append(str(README_PATH.relative_to(ROOT_DIR)))

    rate_str = (
        f"{stats.acceptance_rate:.1f}%" if stats.acceptance_rate is not None else "N/A"
    )
    print(f"Profile sync complete for @{stats.username}")
    print(
        f"  Public repos : {stats.total_public_repos} "
        f"({stats.original_repos} original, {stats.forked_repos} forks)"
    )
    print(f"  Total stars  : {stats.total_stars}")
    print(f"  Commits {stats.year} : {stats.commits_current_year}")
    print(f"  Issues closed: {stats.issues_closed}")
    print(
        f"  External PRs : {stats.merged_prs_total} merged "
        f"(30d={stats.merged_last_30d}, 90d={stats.merged_last_90d}), "
        f"{stats.open_external_prs} open, {stats.closed_unmerged_prs} closed unmerged, "
        f"rate={rate_str}"
    )
    print(
        f"  Languages    : "
        + (
            ", ".join(f"{l.name} {l.percentage:.1f}%" for l in stats.languages)
            or "none"
        )
    )
    print(
        f"  Files updated: {', '.join(changed_files) if changed_files else 'none (unchanged)'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
