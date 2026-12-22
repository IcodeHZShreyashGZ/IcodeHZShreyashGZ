#!/usr/bin/env python3
"""Generate adaptive Cyber-Formal profile SVGs and update README PR table.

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
    "'Cascadia Code', 'JetBrains Mono', ui-monospace, "
    "SFMono-Regular, Menlo, Monaco, Consolas, monospace"
)

DISPLAY_NAME = "Shreyash Chandra"
BANNER_SUBTITLE = (
    "B.Tech CSE @ COEP Tech, Pune  ·  Agentic AI, Text-to-SQL & Local LLM Systems"
)
BANNER_TAGLINE = "OPEN-SOURCE CONTRIBUTOR  //  PYTHON  ·  RUST (LEARNING)  ·  SYSTEMS"

THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#0A0E17",
        "surface": "#121826",
        "primary": "#0DF5E3",
        "secondary": "#7B61FF",
        "accent": "#39FF14",
        "text": "#E2E8F0",
        "muted": "#94A3B8",
        "border": "#1E293B",
        "border_strong": "#334155",
        "track": "#1B2436",
        "danger": "#F87171",
        "pill_merged_bg": "#0D2B1D",
        "pill_open_bg": "#0A2A31",
        "pill_closed_bg": "#1F1D35",
        "grid": "#182235",
        "glow_opacity": "0.18",
    },
    "light": {
        "bg": "#F8FAFC",
        "surface": "#FFFFFF",
        "primary": "#00A8CC",
        "secondary": "#6D28D9",
        "accent": "#059669",
        "text": "#0F172A",
        "muted": "#64748B",
        "border": "#CBD5E1",
        "border_strong": "#94A3B8",
        "track": "#E2E8F0",
        "danger": "#DC2626",
        "pill_merged_bg": "#ECFDF5",
        "pill_open_bg": "#ECFEFF",
        "pill_closed_bg": "#F5F3FF",
        "grid": "#E2E8F0",
        "glow_opacity": "0.12",
    },
}

FALLBACK_LANG_COLORS = [
    "#0DF5E3",
    "#7B61FF",
    "#39FF14",
    "#38BDF8",
    "#F59E0B",
    "#EC4899",
    "#10B981",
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
    merged_prs_total: int
    merged_last_30d: int
    merged_last_90d: int
    closed_unmerged_prs: int
    open_external_prs: int
    acceptance_rate: float | None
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
    return " ".join(text.split()).replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")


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
            "User-Agent": "profile-readme-updater/1.0",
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

    # 1. Fetch public owner repositories, commits, issues, and language bytes
    repos: list[dict[str, Any]] = []
    seen_repos: set[str] = set()
    cursor: str | None = None
    total_public_repos = 0
    commits_current_year = 0
    issues_closed = 0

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
        primary_slice = sorted_langs[:7]
        remainder_bytes = sum(sz for _, sz in sorted_langs[7:])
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

    for _ in range(10):  # GitHub Search API caps at 1,000 results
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
        merged_prs_total=len(merged_prs),
        merged_last_30d=merged_30d,
        merged_last_90d=merged_90d,
        closed_unmerged_prs=len(closed_unmerged_prs),
        open_external_prs=len(open_prs),
        acceptance_rate=acceptance_rate,
        external_repos_merged=len({p.repo for p in merged_prs}),
        external_repos_open=len({p.repo for p in open_prs}),
        recent_merged_prs=merged_prs[:8],
        recent_open_prs=open_prs,
        recent_closed_prs=closed_unmerged_prs,
        languages=top_langs,
    )


def render_banner_svg(username: str, theme_name: str) -> str:
    t = THEMES[theme_name]
    w, h = 920, 178
    pid = f"banner-{theme_name}"

    grid_lines: list[str] = []
    for x in range(36, w, 44):
        grid_lines.append(
            f'<line x1="{x}" y1="0" x2="{x}" y2="{h}" stroke="{t["grid"]}" stroke-width="1" />'
        )
    for y in range(28, h, 36):
        grid_lines.append(
            f'<line x1="0" y1="{y}" x2="{w}" y2="{y}" stroke="{t["grid"]}" stroke-width="1" />'
        )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-labelledby="{pid}-title {pid}-desc">
  <title id="{pid}-title">{_sanitize_xml(DISPLAY_NAME)} — GitHub Profile Banner</title>
  <desc id="{pid}-desc">{_sanitize_xml(BANNER_SUBTITLE)}</desc>
  <defs>
    <linearGradient id="{pid}-accent" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="{t["primary"]}" />
      <stop offset="55%" stop-color="{t["secondary"]}" />
      <stop offset="100%" stop-color="{t["accent"]}" />
    </linearGradient>
    <linearGradient id="{pid}-bg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{t["bg"]}" />
      <stop offset="100%" stop-color="{t["surface"]}" />
    </linearGradient>
    <radialGradient id="{pid}-glow-l" cx="14%" cy="22%" r="48%">
      <stop offset="0%" stop-color="{t["primary"]}" stop-opacity="{t["glow_opacity"]}" />
      <stop offset="100%" stop-color="{t["primary"]}" stop-opacity="0" />
    </radialGradient>
    <radialGradient id="{pid}-glow-r" cx="88%" cy="82%" r="46%">
      <stop offset="0%" stop-color="{t["secondary"]}" stop-opacity="{t["glow_opacity"]}" />
      <stop offset="100%" stop-color="{t["secondary"]}" stop-opacity="0" />
    </radialGradient>
    <clipPath id="{pid}-clip">
      <rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="16" />
    </clipPath>
  </defs>

  <g clip-path="url(#{pid}-clip)">
    <rect x="0" y="0" width="{w}" height="{h}" fill="url(#{pid}-bg)" />
    <g opacity="0.55">
      {"".join(grid_lines)}
    </g>
    <rect x="0" y="0" width="{w}" height="{h}" fill="url(#{pid}-glow-l)" />
    <rect x="0" y="0" width="{w}" height="{h}" fill="url(#{pid}-glow-r)" />
    <rect x="0" y="0" width="{w}" height="4" fill="url(#{pid}-accent)" />

    <!-- Decorative terminal brackets -->
    <g opacity="0.8">
      <path d="M 852 38 L 876 38 L 876 62" fill="none" stroke="{t["primary"]}" stroke-width="2" />
      <path d="M 44 140 L 44 116 L 68 116" fill="none" stroke="{t["secondary"]}" stroke-width="2" />
      <circle cx="842" cy="38" r="3" fill="{t["accent"]}" />
      <circle cx="78" cy="140" r="3" fill="{t["primary"]}" />
    </g>

    <!-- Handle chip -->
    <rect x="355" y="28" width="210" height="24" rx="12" fill="{t["surface"]}" stroke="{t["border_strong"]}" stroke-width="1" />
    <circle cx="372" cy="40" r="4" fill="{t["accent"]}" />
    <text x="467" y="44" text-anchor="middle" fill="{t["primary"]}" font-family="{FONT_MONO}" font-size="11.5" font-weight="600" letter-spacing="0.4">@{_sanitize_xml(username)}</text>

    <!-- Display Name -->
    <text x="{w // 2}" y="98" text-anchor="middle" fill="{t["text"]}" font-family="{FONT_SANS}" font-size="38" font-weight="800" letter-spacing="-0.6">{_sanitize_xml(DISPLAY_NAME)}</text>

    <!-- Headline -->
    <text x="{w // 2}" y="128" text-anchor="middle" fill="{t["muted"]}" font-family="{FONT_SANS}" font-size="14.5" font-weight="500">{_sanitize_xml(BANNER_SUBTITLE)}</text>

    <!-- Tagline -->
    <text x="{w // 2}" y="152" text-anchor="middle" fill="{t["secondary"]}" font-family="{FONT_MONO}" font-size="11" font-weight="600" letter-spacing="1.2">{_sanitize_xml(BANNER_TAGLINE)}</text>
  </g>

  <rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="16" fill="none" stroke="{t["border"]}" stroke-width="1.5" />
</svg>
'''


def render_stats_card_svg(stats: ProfileStats, theme_name: str) -> str:
    t = THEMES[theme_name]
    w, h = 540, 294
    pid = f"stats-{theme_name}"

    rate_value = f"{stats.acceptance_rate:.1f}%" if stats.acceptance_rate is not None else "—"
    resolved = stats.merged_prs_total + stats.closed_unmerged_prs
    rate_sub = f"{stats.merged_prs_total} merged / {resolved} resolved" if resolved else "No resolved PRs yet"

    tiles = [
        (
            "MERGED PRs",
            _format_number(stats.merged_prs_total),
            f"30d: {stats.merged_last_30d}  ·  90d: {stats.merged_last_90d}",
            t["accent"],
        ),
        (
            "ACCEPTANCE RATE",
            rate_value,
            rate_sub,
            t["primary"],
        ),
        (
            "TOTAL STARS",
            _format_number(stats.total_stars),
            f"Across {stats.original_repos} original repos",
            t["secondary"],
        ),
        (
            "PUBLIC REPOS",
            _format_number(stats.total_public_repos),
            f"{stats.original_repos} original  ·  {stats.forked_repos} forks",
            t["primary"],
        ),
        (
            f"COMMITS ({stats.year})",
            _format_number(stats.commits_current_year),
            f"{stats.issues_closed} issues closed",
            t["accent"],
        ),
        (
            "EXTERNAL REPOS",
            _format_number(stats.external_repos_merged),
            f"{stats.open_external_prs} open PRs in {stats.external_repos_open} repos",
            t["secondary"],
        ),
    ]

    pad_x = 20
    header_h = 56
    gap = 12
    cols = 3
    tile_w = (w - 2 * pad_x - (cols - 1) * gap) / cols
    tile_h = 96

    tile_markup: list[str] = []
    for idx, (label, value, sub, bar_color) in enumerate(tiles):
        col = idx % cols
        row = idx // cols
        tx = pad_x + col * (tile_w + gap)
        ty = header_h + 6 + row * (tile_h + gap)
        tile_markup.append(
            f'<g transform="translate({tx:.1f}, {ty:.1f})">'
            f'<rect x="0" y="0" width="{tile_w:.1f}" height="{tile_h}" rx="10" '
            f'fill="{t["surface"]}" stroke="{t["border"]}" stroke-width="1" />'
            f'<rect x="12" y="12" width="24" height="3" rx="1.5" fill="{bar_color}" />'
            f'<text x="12" y="32" fill="{t["muted"]}" font-family="{FONT_MONO}" '
            f'font-size="9.5" font-weight="600" letter-spacing="0.6">{_sanitize_xml(label)}</text>'
            f'<text x="12" y="64" fill="{t["text"]}" font-family="{FONT_SANS}" '
            f'font-size="25" font-weight="800">{_sanitize_xml(value)}</text>'
            f'<text x="12" y="83" fill="{t["muted"]}" font-family="{FONT_SANS}" '
            f'font-size="10">{_sanitize_xml(_truncate(sub, 25))}</text>'
            f"</g>"
        )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-labelledby="{pid}-title {pid}-desc">
  <title id="{pid}-title">GitHub Stats Dashboard for {_sanitize_xml(stats.username)}</title>
  <desc id="{pid}-desc">Merged PRs: {stats.merged_prs_total}, Acceptance rate: {rate_value}, Stars: {stats.total_stars}, Public repos: {stats.total_public_repos}, Commits ({stats.year}): {stats.commits_current_year}, External repos contributed: {stats.external_repos_merged}</desc>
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
    <rect x="0" y="0" width="{w}" height="3.5" fill="url(#{pid}-bar)" />

    <circle cx="26" cy="31" r="4.5" fill="{t["primary"]}" />
    <text x="39" y="35" fill="{t["text"]}" font-family="{FONT_SANS}" font-size="14.5" font-weight="700">Live GitHub Telemetry</text>
    <text x="{w - 20}" y="34" text-anchor="end" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="10">PUBLIC · GRAPHQL</text>

    {"".join(tile_markup)}

    <text x="20" y="{h - 14}" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9.5">SCOPE: EXTERNAL OSS PRs  ·  NON-PRIVATE METRICS ONLY</text>
    <text x="{w - 20}" y="{h - 14}" text-anchor="end" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9.5">SYNC {stats.updated_at.strftime("%Y-%m-%d")}</text>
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
        f'fill="{bg}" stroke="{border}" stroke-width="1" />'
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
    row_h: int = 50,
) -> str:
    pad_x = 24
    card_x = 46
    card_w = w - card_x - pad_x
    rail_x = pad_x + 7

    if pr.merged:
        badge_label, fg, bg = "MERGED", t["accent"], t["pill_merged_bg"]
    elif pr.state == "OPEN":
        badge_label, fg, bg = ("DRAFT" if pr.is_draft else "OPEN"), t["primary"], t["pill_open_bg"]
    else:
        badge_label, fg, bg = "CLOSED", t["secondary"], t["pill_closed_bg"]

    repo_label = f"{_truncate(pr.repo, 36)} #{pr.number}"
    title_label = _truncate(pr.title, 66)
    date_label = pr.sort_date.strftime("%Y-%m-%d")
    diff_add = f"+{_format_number(pr.additions)}"
    diff_del = f"-{_format_number(pr.deletions)}"

    connector = ""
    if show_connector:
        connector = (
            f'<line x1="{rail_x}" y1="{y + 25}" x2="{rail_x}" y2="{y + row_h + 25}" '
            f'stroke="{t["border_strong"]}" stroke-width="1.5" stroke-dasharray="3 3" />'
        )

    return (
        f"{connector}"
        f'<circle cx="{rail_x}" cy="{y + 25}" r="4.5" fill="{fg}" stroke="{t["bg"]}" stroke-width="2" />'
        f'<rect x="{card_x}" y="{y + 4}" width="{card_w}" height="{row_h - 8}" rx="8" '
        f'fill="{t["surface"]}" stroke="{t["border"]}" stroke-width="1" />'
        f"{_badge_svg(card_x + 12, y + 15, badge_label, fg, bg, fg, width=64)}"
        f'<text x="{card_x + 88}" y="{y + 22}" fill="{t["primary"]}" '
        f'font-family="{FONT_MONO}" font-size="11.5" font-weight="700">{_sanitize_xml(repo_label)}</text>'
        f'<text x="{card_x + 88}" y="{y + 38}" fill="{t["text"]}" '
        f'font-family="{FONT_SANS}" font-size="12">{_sanitize_xml(title_label)}</text>'
        f'<text x="{card_x + card_w - 14}" y="{y + 22}" text-anchor="end" '
        f'fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="10.5">{_sanitize_xml(date_label)}</text>'
        f'<text x="{card_x + card_w - 14}" y="{y + 38}" text-anchor="end" '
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

    merged_rows = stats.recent_merged_prs[:8]
    if merged_rows:
        secondary_rows = stats.recent_open_prs[:3]
    else:
        secondary_rows = (stats.recent_open_prs + stats.recent_closed_prs)[:6]

    y = 70
    body_parts: list[str] = []

    # Primary section: Accepted (Merged) PRs
    body_parts.append(
        f'<text x="24" y="{y + 12}" fill="{t["muted"]}" font-family="{FONT_MONO}" '
        f'font-size="10" font-weight="700" letter-spacing="0.8">ACCEPTED (MERGED) EXTERNAL PRs</text>'
    )
    y += 22

    if merged_rows:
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
    else:
        body_parts.append(
            f'<rect x="24" y="{y + 4}" width="{w - 48}" height="52" rx="10" '
            f'fill="{t["surface"]}" stroke="{t["border_strong"]}" stroke-width="1" stroke-dasharray="5 4" />'
            f'<circle cx="46" cy="{y + 30}" r="5" fill="{t["muted"]}" opacity="0.6" />'
            f'<text x="64" y="{y + 26}" fill="{t["text"]}" font-family="{FONT_SANS}" '
            f'font-size="12.5" font-weight="600">No merged external PRs yet — tracking live</text>'
            f'<text x="64" y="{y + 43}" fill="{t["muted"]}" font-family="{FONT_SANS}" '
            f'font-size="11">Automatically promotes newly merged pull requests here every 6 hours via GitHub GraphQL.</text>'
        )
        y += 66

    # Secondary section: live open / recent closed external PRs
    if secondary_rows:
        y += 14
        sec_title = (
            "CURRENTLY OPEN EXTERNAL PRs"
            if merged_rows
            else "LIVE STATUS  ·  RECENT EXTERNAL PRs (OPEN / CLOSED)"
        )
        body_parts.append(
            f'<text x="24" y="{y + 12}" fill="{t["muted"]}" font-family="{FONT_MONO}" '
            f'font-size="10" font-weight="700" letter-spacing="0.8">{_sanitize_xml(sec_title)}</text>'
        )
        y += 22
        for idx, pr in enumerate(secondary_rows):
            body_parts.append(
                _render_pr_row(
                    pr,
                    y,
                    w,
                    t,
                    show_connector=idx < len(secondary_rows) - 1,
                    row_h=row_h,
                )
            )
            y += row_h

    h = y + 36

    # Summary pills in header
    p_merged_x = w - 24 - 92 - 8 - 76 - 8 - 88
    p_open_x = w - 24 - 92 - 8 - 76
    p_closed_x = w - 24 - 92
    header_pills = (
        _badge_svg(
            p_merged_x,
            23,
            f"{stats.merged_prs_total} MERGED",
            t["accent"],
            t["pill_merged_bg"],
            t["accent"],
            width=88,
        )
        + _badge_svg(
            p_open_x,
            23,
            f"{stats.open_external_prs} OPEN",
            t["primary"],
            t["pill_open_bg"],
            t["primary"],
            width=76,
        )
        + _badge_svg(
            p_closed_x,
            23,
            f"{stats.closed_unmerged_prs} CLOSED",
            t["secondary"],
            t["pill_closed_bg"],
            t["secondary"],
            width=92,
        )
    )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-labelledby="{pid}-title {pid}-desc">
  <title id="{pid}-title">External Open-Source PR Tracker for {_sanitize_xml(stats.username)}</title>
  <desc id="{pid}-desc">{stats.merged_prs_total} merged, {stats.open_external_prs} open, {stats.closed_unmerged_prs} closed external pull requests.</desc>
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
    <rect x="0" y="0" width="{w}" height="3.5" fill="url(#{pid}-bar)" />

    <circle cx="30" cy="33" r="4.5" fill="{t["accent"]}" />
    <text x="43" y="37" fill="{t["text"]}" font-family="{FONT_SANS}" font-size="15.5" font-weight="700">External Open-Source PR Tracker</text>
    {header_pills}
    <line x1="24" y1="56" x2="{w - 24}" y2="56" stroke="{t["border"]}" stroke-width="1" />

    {"".join(body_parts)}

    <line x1="24" y1="{h - 28}" x2="{w - 24}" y2="{h - 28}" stroke="{t["border"]}" stroke-width="1" />
    <text x="24" y="{h - 11}" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9.5">EXCLUDES {_sanitize_xml(stats.username.upper())}/*  ·  LIVE GITHUB GRAPHQL</text>
    <text x="{w - 24}" y="{h - 11}" text-anchor="end" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9.5">30d: {stats.merged_last_30d}  ·  90d: {stats.merged_last_90d}  ·  SYNC {stats.updated_at.strftime("%Y-%m-%d")}</text>
  </g>

  <rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="14" fill="none" stroke="{t["border"]}" stroke-width="1.2" />
</svg>
'''


def render_languages_card_svg(stats: ProfileStats, theme_name: str) -> str:
    t = THEMES[theme_name]
    w = 460
    pid = f"langs-{theme_name}"
    langs = stats.languages

    pad_x = 22
    bar_w = w - 2 * pad_x
    bar_y = 62
    bar_h = 16

    rows = (len(langs) + 1) // 2 if langs else 1
    row_step = 34
    h = 104 + rows * row_step + 32

    # Segmented horizontal bar (proportional widths guaranteed to sum to bar_w)
    segments: list[str] = []
    if langs:
        pct_sum = sum(l.percentage for l in langs) or 100.0
        raw_widths = [(l.percentage / pct_sum) * bar_w for l in langs]
        # Give tiny visible slices a minimum 1.5px floor, taking slack from the widest slice
        min_seg = 1.5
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

    # 2-column legend
    legend_parts: list[str] = []
    col_w = (w - 2 * pad_x - 18) / 2
    if langs:
        for idx, lang in enumerate(langs):
            col = idx % 2
            row = idx // 2
            lx = pad_x + col * (col_w + 18)
            ly = 108 + row * row_step
            legend_parts.append(
                f'<g transform="translate({lx:.1f}, {ly:.1f})">'
                f'<circle cx="6" cy="-4" r="5" fill="{_sanitize_xml(lang.color)}" '
                f'stroke="{t["border_strong"]}" stroke-width="0.6" />'
                f'<text x="18" y="0" fill="{t["text"]}" font-family="{FONT_SANS}" '
                f'font-size="11.5" font-weight="600">{_sanitize_xml(_truncate(lang.name, 18))}</text>'
                f'<text x="{col_w:.1f}" y="0" text-anchor="end" fill="{t["muted"]}" '
                f'font-family="{FONT_MONO}" font-size="11">'
                f'{lang.percentage:.1f}%</text>'
                f'<text x="18" y="13" fill="{t["muted"]}" font-family="{FONT_MONO}" '
                f'font-size="9">{_sanitize_xml(_format_bytes(lang.size))}</text>'
                f"</g>"
            )
    else:
        legend_parts.append(
            f'<text x="{pad_x}" y="114" fill="{t["muted"]}" font-family="{FONT_SANS}" '
            f'font-size="12">No language data found across public original repositories.</text>'
        )

    summary_desc = ", ".join(f"{l.name} {l.percentage:.1f}%" for l in langs) or "No languages"

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-labelledby="{pid}-title {pid}-desc">
  <title id="{pid}-title">Top Languages for {_sanitize_xml(stats.username)}</title>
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
      <rect x="{pad_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="8" />
    </clipPath>
  </defs>

  <g clip-path="url(#{pid}-clip)">
    <rect x="0" y="0" width="{w}" height="{h}" fill="{t["bg"]}" />
    <rect x="0" y="0" width="{w}" height="3.5" fill="url(#{pid}-bar)" />

    <circle cx="28" cy="33" r="4.5" fill="{t["secondary"]}" />
    <text x="41" y="37" fill="{t["text"]}" font-family="{FONT_SANS}" font-size="14.5" font-weight="700">Top Languages</text>
    <text x="{w - pad_x}" y="36" text-anchor="end" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9.5">BYTE-WEIGHTED · {stats.original_repos} REPOS</text>

    <rect x="{pad_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="8" fill="{t["track"]}" />
    <g clip-path="url(#{pid}-track)">
      {"".join(segments)}
    </g>

    {"".join(legend_parts)}

    <text x="{pad_x}" y="{h - 12}" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9">EXCLUDES FORKS &amp; PRIVATE REPOS  ·  SYNC {stats.updated_at.strftime("%Y-%m-%d")}</text>
  </g>

  <rect x="1" y="1" width="{w - 2}" height="{h - 2}" rx="14" fill="none" stroke="{t["border"]}" stroke-width="1.2" />
</svg>
'''


def render_pr_markdown(stats: ProfileStats) -> str:
    rate_str = f"{stats.acceptance_rate:.1f}%" if stats.acceptance_rate is not None else "—"
    lines = [
        f"> **Live Snapshot ({stats.updated_at.strftime('%Y-%m-%d')} UTC):** "
        f"**{stats.merged_prs_total}** merged (30d: `{stats.merged_last_30d}` · 90d: `{stats.merged_last_90d}`) · "
        f"Acceptance rate: **`{rate_str}`** · "
        f"**{stats.open_external_prs}** open · "
        f"**{stats.closed_unmerged_prs}** closed (unmerged) · "
        f"Scope: external public repos only (excludes `{stats.username}/*`).",
        "",
    ]

    if stats.recent_merged_prs:
        lines.extend(
            [
                "| Status | Repository | Pull Request | Diff | Merged |",
                "| :---: | :--- | :--- | :---: | :---: |",
            ]
        )
        for pr in stats.recent_merged_prs:
            title = _escape_md_cell(_truncate(pr.title, 84))
            merged_date = pr.merged_at.strftime("%Y-%m-%d") if pr.merged_at else "—"
            lines.append(
                f"| `MERGED` | [{pr.repo}](https://github.com/{pr.repo}) | "
                f"[#{pr.number} {title}]({pr.url}) | "
                f"`+{pr.additions} / -{pr.deletions}` | {merged_date} |"
            )
        lines.append("")
    else:
        lines.extend(
            [
                "_No accepted (merged) external pull requests yet — this section updates automatically every 6 hours as PRs are merged._",
                "",
            ]
        )

    active_rows = stats.recent_open_prs if stats.recent_merged_prs else (
        stats.recent_open_prs + stats.recent_closed_prs
    )[:6]
    if active_rows:
        heading = (
            "#### Currently Open External PRs"
            if stats.recent_merged_prs
            else "#### Live Status of Recent External PRs"
        )
        lines.extend(
            [
                heading,
                "",
                "| Status | Repository | Pull Request | Diff | Date |",
                "| :---: | :--- | :--- | :---: | :---: |",
            ]
        )
        for pr in active_rows:
            title = _escape_md_cell(_truncate(pr.title, 84))
            status = "DRAFT" if pr.is_draft and pr.state == "OPEN" else pr.state
            date_str = pr.sort_date.strftime("%Y-%m-%d")
            lines.append(
                f"| `{status}` | [{pr.repo}](https://github.com/{pr.repo}) | "
                f"[#{pr.number} {title}]({pr.url}) | "
                f"`+{pr.additions} / -{pr.deletions}` | {date_str} |"
            )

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

    username = os.environ.get("GITHUB_USERNAME", DEFAULT_USERNAME).strip() or DEFAULT_USERNAME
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
            ASSETS_DIR / f"banner-{theme_name}.svg": render_banner_svg(username, theme_name),
            ASSETS_DIR / f"stats-card-{theme_name}.svg": render_stats_card_svg(stats, theme_name),
            ASSETS_DIR / f"pr-tracker-{theme_name}.svg": render_pr_tracker_svg(stats, theme_name),
            ASSETS_DIR / f"languages-card-{theme_name}.svg": render_languages_card_svg(stats, theme_name),
        }
        for out_path, svg in outputs.items():
            if _write_if_changed(out_path, svg):
                changed_files.append(str(out_path.relative_to(ROOT_DIR)))

    if update_readme(README_PATH, render_pr_markdown(stats)):
        changed_files.append(str(README_PATH.relative_to(ROOT_DIR)))

    rate_str = f"{stats.acceptance_rate:.1f}%" if stats.acceptance_rate is not None else "N/A"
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
        + (", ".join(f"{l.name} {l.percentage:.1f}%" for l in stats.languages) or "none")
    )
    print(f"  Files updated: {', '.join(changed_files) if changed_files else 'none (unchanged)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
