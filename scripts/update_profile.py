#!/usr/bin/env python3
"""Generate minimalist adaptive GitHub profile SVGs and update README PR index.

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
    "-apple-system, BlinkMacSystemFont, 'Segoe UI', "
    "'Helvetica Neue', Arial, sans-serif"
)
FONT_MONO = (
    "ui-monospace, SFMono-Regular, 'JetBrains Mono', 'Cascadia Code', "
    "Menlo, Monaco, Consolas, monospace"
)

DISPLAY_NAME = "Shreyash Chandra"
HERO_EYEBROW = "COEP TECH '28 · PUNE, INDIA"
HERO_ROLE = "AI systems, text-to-SQL, and predictive ML"
HERO_STATUS = "Blue Energy Motors '26 · Open to SWE & ML internships"

THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#0D1117",
        "text": "#E6EDF3",
        "muted": "#8B949E",
        "subtle": "#30363D",
        "border": "#21262D",
        "track": "#161B22",
        "accent": "#58A6FF",
        "live": "#3FB950",
    },
    "light": {
        "bg": "#FFFFFF",
        "text": "#1F2328",
        "muted": "#656D76",
        "subtle": "#D0D7DE",
        "border": "#E5E7EB",
        "track": "#F3F4F6",
        "accent": "#0969DA",
        "live": "#1A7F37",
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
            "User-Agent": "profile-readme-updater/3.0",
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


def render_hero_svg(theme_name: str) -> str:
    t = THEMES[theme_name]
    w, h = 900, 154
    pid = f"hero-{theme_name}"
    wave_primary = "M 568 77 C 618 112, 668 42, 717 77 C 766 112, 816 42, 866 77"
    wave_secondary = "M 568 77 C 618 42, 668 112, 717 77 C 766 42, 816 112, 866 77"

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-labelledby="{pid}-title {pid}-desc">
  <title id="{pid}-title">{_sanitize_xml(DISPLAY_NAME)}</title>
  <desc id="{pid}-desc">{_sanitize_xml(HERO_ROLE)}</desc>
  <style>
    @keyframes fadeSlide {{
      from {{ opacity: 0; transform: translateY(5px); }}
      to {{ opacity: 1; transform: translateY(0); }}
    }}
    @keyframes drawWave {{
      from {{ stroke-dashoffset: 380; }}
      to {{ stroke-dashoffset: 0; }}
    }}
    .hero-copy {{ animation: fadeSlide 0.55s cubic-bezier(0.22, 1, 0.36, 1) both; }}
    .wave-draw {{ stroke-dasharray: 380; stroke-dashoffset: 380; animation: drawWave 1.1s cubic-bezier(0.22, 1, 0.36, 1) forwards; }}
    @media (prefers-reduced-motion: reduce) {{
      .hero-copy, .wave-draw {{ animation: none; opacity: 1; stroke-dashoffset: 0; transform: none; }}
    }}
  </style>

  <rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="10" fill="{t["bg"]}" stroke="{t["border"]}" stroke-width="1" />

  <g class="hero-copy">
    <text x="34" y="39" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="10.5" font-weight="600" letter-spacing="1.2">{_sanitize_xml(HERO_EYEBROW)}</text>
    <text x="34" y="78" fill="{t["text"]}" font-family="{FONT_SANS}" font-size="30" font-weight="700" letter-spacing="-0.6">{_sanitize_xml(DISPLAY_NAME)}</text>
    <text x="34" y="103" fill="{t["muted"]}" font-family="{FONT_SANS}" font-size="13.5" font-weight="400">{_sanitize_xml(HERO_ROLE)}</text>

    <circle cx="39" cy="126.5" r="3.2" fill="none" stroke="{t["live"]}" stroke-width="1.2">
      <animate attributeName="r" values="3.2;8.5;8.5" keyTimes="0;0.7;1" dur="2.6s" repeatCount="indefinite" />
      <animate attributeName="opacity" values="0.7;0;0" keyTimes="0;0.7;1" dur="2.6s" repeatCount="indefinite" />
    </circle>
    <circle cx="39" cy="126.5" r="3" fill="{t["live"]}" />
    <text x="51" y="130" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="11">{_sanitize_xml(HERO_STATUS)}</text>
  </g>

  <g>
    <line x1="568" y1="77" x2="866" y2="77" stroke="{t["border"]}" stroke-width="1" />
    <path d="{wave_secondary}" fill="none" stroke="{t["subtle"]}" stroke-width="1" opacity="0.6" />
    <path d="{wave_primary}" fill="none" stroke="{t["accent"]}" stroke-width="1.5" stroke-linecap="round" class="wave-draw" />

    <circle cx="568" cy="77" r="2.6" fill="{t["bg"]}" stroke="{t["muted"]}" stroke-width="1.2" />
    <circle cx="717" cy="77" r="2.6" fill="{t["bg"]}" stroke="{t["muted"]}" stroke-width="1.2" />
    <circle cx="866" cy="77" r="2.6" fill="{t["bg"]}" stroke="{t["muted"]}" stroke-width="1.2" />

    <circle r="6.5" fill="{t["accent"]}" opacity="0.2">
      <animateMotion dur="5.2s" repeatCount="indefinite" path="{wave_primary}" />
    </circle>
    <circle r="2.8" fill="{t["accent"]}">
      <animateMotion dur="5.2s" repeatCount="indefinite" path="{wave_primary}" />
    </circle>
  </g>
</svg>
'''


def render_activity_svg(stats: ProfileStats, theme_name: str) -> str:
    t = THEMES[theme_name]
    w, h = 900, 154
    pid = f"activity-{theme_name}"

    days = stats.daily_contributions_30d
    max_c = max(days) if days else 0
    commits_30d = sum(days)
    active_days_30d = sum(1 for c in days if c > 0)

    if stats.merged_prs_total > 0:
        oss_summary = (
            f"{stats.merged_prs_total} merged · "
            f"{stats.open_external_prs} open · "
            f"{stats.external_repos_total} repos"
        )
    else:
        oss_summary = (
            f"{stats.open_external_prs} open · "
            f"{stats.external_repos_total} repos · "
            f"{stats.original_repos} original"
        )

    chart_x = 356.0
    chart_w = 510.0
    baseline_y = 122.0
    bar_count = len(days) or 30
    bar_gap = 5.0
    bar_w = (chart_w - bar_gap * (bar_count - 1)) / bar_count

    bars_svg: list[str] = []
    for idx, count in enumerate(days):
        bx = chart_x + idx * (bar_w + bar_gap)
        if count <= 0 or max_c <= 0:
            bars_svg.append(
                f'<rect x="{bx:.2f}" y="{baseline_y - 2:.2f}" width="{bar_w:.2f}" '
                f'height="2.00" rx="1" fill="{t["track"]}" />'
            )
            continue

        ratio = count / max_c
        bh = 6.0 + ratio * 60.0
        by = baseline_y - bh
        fill = t["live"] if ratio >= 0.6 else t["accent"]
        delay = idx * 0.015
        bars_svg.append(
            f'<rect x="{bx:.2f}" y="{baseline_y:.2f}" width="{bar_w:.2f}" '
            f'height="0" rx="2" fill="{fill}">'
            f'<animate attributeName="height" from="0" to="{bh:.2f}" '
            f'begin="{delay:.3f}s" dur="0.5s" fill="freeze" '
            f'calcMode="spline" keySplines="0.22 1 0.36 1" keyTimes="0;1" />'
            f'<animate attributeName="y" from="{baseline_y:.2f}" to="{by:.2f}" '
            f'begin="{delay:.3f}s" dur="0.5s" fill="freeze" '
            f'calcMode="spline" keySplines="0.22 1 0.36 1" keyTimes="0;1" />'
            f"</rect>"
        )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-labelledby="{pid}-title {pid}-desc">
  <title id="{pid}-title">GitHub Activity for {_sanitize_xml(stats.username)}</title>
  <desc id="{pid}-desc">{stats.commits_current_year} commits in {stats.year}, {stats.total_external_prs} external PRs, {commits_30d} contributions in the last 30 days.</desc>

  <rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="10" fill="{t["bg"]}" stroke="{t["border"]}" stroke-width="1" />

  <text x="34" y="34" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="10" font-weight="600" letter-spacing="1.1">ACTIVITY</text>

  <text x="34" y="73" fill="{t["text"]}" font-family="{FONT_SANS}" font-size="26" font-weight="700" letter-spacing="-0.5">{_sanitize_xml(_format_number(stats.commits_current_year))}</text>
  <text x="34" y="91" fill="{t["muted"]}" font-family="{FONT_SANS}" font-size="11.5">commits in {stats.year}</text>

  <text x="176" y="73" fill="{t["text"]}" font-family="{FONT_SANS}" font-size="26" font-weight="700" letter-spacing="-0.5">{_sanitize_xml(_format_number(stats.total_external_prs))}</text>
  <text x="176" y="91" fill="{t["muted"]}" font-family="{FONT_SANS}" font-size="11.5">external PRs</text>

  <text x="34" y="124" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="10.5">{_sanitize_xml(oss_summary)}</text>

  <line x1="330" y1="24" x2="330" y2="130" stroke="{t["border"]}" stroke-width="1" />

  <text x="356" y="34" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="10" font-weight="600" letter-spacing="1.1">LAST 30 DAYS</text>
  <text x="866" y="34" text-anchor="end" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="10.5">{commits_30d} contributions · {active_days_30d} active days</text>

  <line x1="356" y1="89" x2="866" y2="89" stroke="{t["border"]}" stroke-width="1" stroke-dasharray="2 4" opacity="0.8" />
  <line x1="356" y1="{baseline_y:.0f}" x2="866" y2="{baseline_y:.0f}" stroke="{t["border"]}" stroke-width="1" />
  {"".join(bars_svg)}

  <text x="356" y="139" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9.5">30d ago</text>
  <text x="866" y="139" text-anchor="end" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="9.5">today · synced {stats.updated_at.strftime("%Y-%m-%d")}</text>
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
    text = re.sub(
        r"synced \d{4}-\d{2}-\d{2} UTC",
        "synced YYYY-MM-DD UTC",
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
            ASSETS_DIR / f"hero-{theme_name}.svg": render_hero_svg(theme_name),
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
