#!/usr/bin/env python3
"""Generate proof-first terminal SVGs and update README PRs & stats.

Fetches live public data from the GitHub GraphQL API using GITHUB_TOKEN
(with a --public unauthenticated REST/calendar fallback for local previews).
Uses only Python's standard library.
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT_DIR / "assets"
README_PATH = ROOT_DIR / "README.md"

GRAPHQL_ENDPOINT = "https://api.github.com/graphql"
REST_SEARCH_ENDPOINT = "https://api.github.com/search/issues"
DEFAULT_USERNAME = "IcodeHZShreyashGZ"
MARKER_START = "<!--PRS:START-->"
MARKER_END = "<!--PRS:END-->"

DISPLAY_NAME = "Shreyash Chandra"
TAGLINE = "3rd-year CSE | AI/ML + DSA | open to SWE/AI-ML internships"

FONT_MONO = (
    "ui-monospace, SFMono-Regular, 'JetBrains Mono', 'Cascadia Code', "
    "Menlo, Monaco, Consolas, 'Liberation Mono', monospace"
)
FONT_SANS = (
    "-apple-system, BlinkMacSystemFont, 'Segoe UI', "
    "'Helvetica Neue', Arial, sans-serif"
)

THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#0D1117",
        "surface": "#161B22",
        "bar": "#1C2128",
        "border": "#30363D",
        "divider": "#21262D",
        "text": "#F0F6FC",
        "cmd": "#E6EDF3",
        "muted": "#8B949E",
        "prompt": "#3FB950",
        "accent": "#58A6FF",
        "amber": "#D29922",
        "dot_red": "#FF5F56",
        "dot_yellow": "#FFBD2E",
        "dot_green": "#27C93F",
    },
    "light": {
        "bg": "#FFFFFF",
        "surface": "#F6F8FA",
        "bar": "#EEF1F5",
        "border": "#D0D7DE",
        "divider": "#D8DEE4",
        "text": "#1F2328",
        "cmd": "#24292F",
        "muted": "#656D76",
        "prompt": "#1A7F37",
        "accent": "#0969DA",
        "amber": "#9A6700",
        "dot_red": "#CF222E",
        "dot_yellow": "#BF8700",
        "dot_green": "#1A7F37",
    },
}

CONTRIB_QUERY = """
query($login: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $login) {
    login
    contributionsCollection(from: $from, to: $to) {
      contributionCalendar {
        totalContributions
      }
    }
  }
}
"""

PR_SEARCH_QUERY = """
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
        createdAt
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
    merged: bool
    merged_at: dt.datetime | None
    created_at: dt.datetime
    is_own_repo: bool


@dataclass(frozen=True)
class ProfileStats:
    username: str
    updated_at: dt.datetime
    merged_prs_total: int
    open_prs_total: int
    contributions_last_year: int
    latest_merged_prs: list[PullRequestItem]
    has_external_merged: bool


def _sanitize_xml(value: str) -> str:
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


def _format_count(n: int) -> str:
    return f"{n:,}"


def _http_get(url: str, headers: dict[str, str] | None = None) -> str:
    req_headers = {"User-Agent": "IcodeHZShreyashGZ-profile-updater/5.0"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8")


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
            "User-Agent": "IcodeHZShreyashGZ-profile-updater/5.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub GraphQL HTTP {exc.code}: {detail[:400]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Network error calling GitHub API: {exc.reason}") from exc

    data = json.loads(body)
    if data.get("errors"):
        messages = "; ".join(err.get("message", str(err)) for err in data["errors"])
        raise RuntimeError(f"GitHub GraphQL error: {messages}")
    return data["data"]


def _search_prs_graphql(
    token: str,
    username: str,
    search_query: str,
    now: dt.datetime,
) -> tuple[int, list[PullRequestItem]]:
    items: list[PullRequestItem] = []
    seen_urls: set[str] = set()
    cursor: str | None = None
    total_count = 0

    for _ in range(10):
        data = _graphql_request(
            token,
            PR_SEARCH_QUERY,
            {"searchQuery": search_query, "cursor": cursor},
        )
        conn = data["search"]
        total_count = int(conn.get("issueCount") or 0)
        for node in conn.get("nodes") or []:
            if not node:
                continue
            repo_info = node.get("repository") or {}
            if repo_info.get("isPrivate"):
                continue
            repo_name = str(repo_info.get("nameWithOwner") or "")
            if "/" not in repo_name:
                continue
            url = str(node.get("url") or "")
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            owner = repo_name.split("/", 1)[0]
            items.append(
                PullRequestItem(
                    repo=repo_name,
                    number=int(node["number"]),
                    title=str(node.get("title") or "").strip(),
                    url=url,
                    merged=bool(node.get("merged")),
                    merged_at=_parse_iso(node.get("mergedAt")),
                    created_at=_parse_iso(node.get("createdAt")) or now,
                    is_own_repo=owner.lower() == username.lower(),
                )
            )
        page_info = conn["pageInfo"]
        if not page_info["hasNextPage"]:
            break
        cursor = page_info["endCursor"]

    return max(total_count, len(items)), items


def _order_latest_merged(
    merged_prs: list[PullRequestItem],
) -> tuple[list[PullRequestItem], bool]:
    external = sorted(
        [p for p in merged_prs if not p.is_own_repo],
        key=lambda p: p.merged_at or p.created_at,
        reverse=True,
    )
    own = sorted(
        [p for p in merged_prs if p.is_own_repo],
        key=lambda p: p.merged_at or p.created_at,
        reverse=True,
    )
    return (external + own)[:5], len(external) > 0


def fetch_profile_stats_graphql(token: str, username: str) -> ProfileStats:
    now = dt.datetime.now(dt.timezone.utc)
    one_year_ago = now - dt.timedelta(days=365)

    contrib_data = _graphql_request(
        token,
        CONTRIB_QUERY,
        {
            "login": username,
            "from": one_year_ago.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "to": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
    )
    user = contrib_data.get("user")
    if not user:
        raise RuntimeError(f"GitHub user '{username}' not found.")

    contributions_1y = int(
        user["contributionsCollection"]["contributionCalendar"]["totalContributions"]
    )

    merged_total, merged_prs = _search_prs_graphql(
        token, username, f"author:{username} is:pr is:merged is:public", now
    )
    open_total, _ = _search_prs_graphql(
        token, username, f"author:{username} is:pr is:open is:public", now
    )

    latest_5, has_external_merged = _order_latest_merged(merged_prs)

    return ProfileStats(
        username=username,
        updated_at=now,
        merged_prs_total=merged_total,
        open_prs_total=open_total,
        contributions_last_year=contributions_1y,
        latest_merged_prs=latest_5,
        has_external_merged=has_external_merged,
    )


def fetch_profile_stats_public(username: str) -> ProfileStats:
    """Fallback using public GitHub REST search + public contributions page."""
    now = dt.datetime.now(dt.timezone.utc)
    headers = {"Accept": "application/vnd.github+json"}

    merged_q = urllib.parse.quote(f"author:{username} is:pr is:merged is:public")
    merged_json = json.loads(
        _http_get(
            f"{REST_SEARCH_ENDPOINT}?q={merged_q}&sort=updated&order=desc&per_page=100",
            headers=headers,
        )
    )
    open_q = urllib.parse.quote(f"author:{username} is:pr is:open is:public")
    open_json = json.loads(
        _http_get(
            f"{REST_SEARCH_ENDPOINT}?q={open_q}&per_page=1",
            headers=headers,
        )
    )

    merged_prs: list[PullRequestItem] = []
    for item in merged_json.get("items") or []:
        repo_url = str(item.get("repository_url") or "")
        repo_name = repo_url.split("/repos/", 1)[-1] if "/repos/" in repo_url else ""
        if "/" not in repo_name:
            continue
        owner = repo_name.split("/", 1)[0]
        pr_meta = item.get("pull_request") or {}
        merged_at = _parse_iso(pr_meta.get("merged_at"))
        created_at = _parse_iso(item.get("created_at")) or now
        merged_prs.append(
            PullRequestItem(
                repo=repo_name,
                number=int(item["number"]),
                title=str(item.get("title") or "").strip(),
                url=str(item.get("html_url") or ""),
                merged=True,
                merged_at=merged_at,
                created_at=created_at,
                is_own_repo=owner.lower() == username.lower(),
            )
        )

    contrib_html = _http_get(f"https://github.com/users/{username}/contributions")
    match = re.search(r"([\d,]+)\s+contributions?\s+in\s+the\s+last\s+year", contrib_html)
    if not match:
        raise RuntimeError("Could not parse 1-year contribution count from public page.")
    contributions_1y = int(match.group(1).replace(",", ""))

    latest_5, has_external_merged = _order_latest_merged(merged_prs)

    return ProfileStats(
        username=username,
        updated_at=now,
        merged_prs_total=int(merged_json.get("total_count") or len(merged_prs)),
        open_prs_total=int(open_json.get("total_count") or 0),
        contributions_last_year=contributions_1y,
        latest_merged_prs=latest_5,
        has_external_merged=has_external_merged,
    )


def _step_values(start: float, step: float, count: int) -> str:
    return ";".join(f"{start + i * step:.2f}" for i in range(count + 1))


def _step_key_times(count: int) -> str:
    return ";".join(f"{i / count:.4f}" for i in range(count + 1))


def render_hero_svg(username: str, theme_name: str) -> str:
    """Render terminal hero SVG with a one-shot typing sequence (<3s) and blinking cursor."""
    t = THEMES[theme_name]
    w, h = 640, 184
    pid = f"hero-{theme_name}"

    pad_x = 26
    cmd_text = "$ whoami"
    cmd_chars = len(cmd_text)
    cmd_char_w = 9.0
    cmd_w = cmd_chars * cmd_char_w

    name_chars = len(DISPLAY_NAME)
    name_char_w = 15.6
    name_w = name_chars * name_char_w

    tag_chars = len(TAGLINE)
    tag_char_w = 8.4
    tag_w = tag_chars * tag_char_w

    # Timeline (all lines visible by 2.25s; plays once and stays on final frame)
    cmd_begin, cmd_dur = 0.15, 0.35
    name_begin, name_dur = 0.60, 0.50
    tag_begin, tag_dur = 1.20, 1.05
    final_at = tag_begin + tag_dur

    cmd_x_end = pad_x + cmd_w + 3
    name_x_end = pad_x + name_w + 3
    tag_x_end = pad_x + tag_w

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-labelledby="{pid}-title {pid}-desc">
  <title id="{pid}-title">{_sanitize_xml(DISPLAY_NAME)} — Terminal Profile</title>
  <desc id="{pid}-desc">$ whoami — {_sanitize_xml(DISPLAY_NAME)}: {_sanitize_xml(TAGLINE)}</desc>
  <style>
    @media (prefers-reduced-motion: reduce) {{
      .clip-rect {{ width: 640px !important; }}
      .cursor-active {{ display: none; }}
      .cursor-static {{ opacity: 1 !important; }}
    }}
  </style>
  <defs>
    <clipPath id="{pid}-clip-cmd">
      <rect class="clip-rect" x="{pad_x}" y="50" width="0" height="28">
        <animate attributeName="width" calcMode="discrete"
          values="{_step_values(0, cmd_char_w, cmd_chars)}"
          keyTimes="{_step_key_times(cmd_chars)}"
          begin="{cmd_begin}s" dur="{cmd_dur}s" fill="freeze" />
      </rect>
    </clipPath>
    <clipPath id="{pid}-clip-name">
      <rect class="clip-rect" x="{pad_x}" y="82" width="0" height="40">
        <animate attributeName="width" calcMode="discrete"
          values="{_step_values(0, name_char_w, name_chars)}"
          keyTimes="{_step_key_times(name_chars)}"
          begin="{name_begin}s" dur="{name_dur}s" fill="freeze" />
      </rect>
    </clipPath>
    <clipPath id="{pid}-clip-tag">
      <rect class="clip-rect" x="{pad_x}" y="124" width="0" height="28">
        <animate attributeName="width" calcMode="discrete"
          values="{_step_values(0, tag_char_w, tag_chars)}"
          keyTimes="{_step_key_times(tag_chars)}"
          begin="{tag_begin}s" dur="{tag_dur}s" fill="freeze" />
      </rect>
    </clipPath>
  </defs>

  <rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="10" fill="{t["bg"]}" stroke="{t["border"]}" stroke-width="1" />

  <!-- Terminal title bar -->
  <path d="M 1 10 Q 1 1 10 1 L {w - 10} 1 Q {w - 1} 1 {w - 1} 10 L {w - 1} 34 L 1 34 Z" fill="{t["bar"]}" />
  <line x1="1" y1="34" x2="{w - 1}" y2="34" stroke="{t["divider"]}" stroke-width="1" />
  <circle cx="20" cy="17.5" r="5" fill="{t["dot_red"]}" />
  <circle cx="36" cy="17.5" r="5" fill="{t["dot_yellow"]}" />
  <circle cx="52" cy="17.5" r="5" fill="{t["dot_green"]}" />
  <text x="{w // 2}" y="21.5" text-anchor="middle" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="11.5">{_sanitize_xml(username)}@github: ~</text>

  <!-- Line 1: $ whoami -->
  <g clip-path="url(#{pid}-clip-cmd)">
    <text x="{pad_x}" y="70" textLength="{cmd_w:.1f}" lengthAdjust="spacing" font-family="{FONT_MONO}" font-size="15" font-weight="600">
      <tspan fill="{t["prompt"]}">$</tspan><tspan fill="{t["cmd"]}"> whoami</tspan>
    </text>
  </g>

  <!-- Line 2: Name -->
  <g clip-path="url(#{pid}-clip-name)">
    <text x="{pad_x}" y="110" textLength="{name_w:.1f}" lengthAdjust="spacing" fill="{t["text"]}" font-family="{FONT_MONO}" font-size="26" font-weight="700">{_sanitize_xml(DISPLAY_NAME)}</text>
  </g>

  <!-- Line 3: Tagline -->
  <g clip-path="url(#{pid}-clip-tag)">
    <text x="{pad_x}" y="143" textLength="{tag_w:.1f}" lengthAdjust="spacing" fill="{t["accent"]}" font-family="{FONT_MONO}" font-size="14" font-weight="500">{_sanitize_xml(TAGLINE)}</text>
  </g>

  <!-- Typing cursor: moves across each line and stays blinking on the final frame -->
  <rect class="cursor-active" x="{pad_x}" y="55" width="8.5" height="17" rx="1" fill="{t["prompt"]}">
    <animate attributeName="x" calcMode="discrete"
      values="{_step_values(pad_x, cmd_char_w, cmd_chars)}"
      keyTimes="{_step_key_times(cmd_chars)}"
      begin="{cmd_begin}s" dur="{cmd_dur}s" fill="freeze" />
    <animate attributeName="y" calcMode="discrete" values="88" begin="{name_begin}s" dur="0.01s" fill="freeze" />
    <animate attributeName="height" calcMode="discrete" values="26" begin="{name_begin}s" dur="0.01s" fill="freeze" />
    <animate attributeName="x" calcMode="discrete"
      values="{_step_values(pad_x, name_char_w, name_chars)}"
      keyTimes="{_step_key_times(name_chars)}"
      begin="{name_begin}s" dur="{name_dur}s" fill="freeze" />
    <animate attributeName="y" calcMode="discrete" values="129" begin="{tag_begin}s" dur="0.01s" fill="freeze" />
    <animate attributeName="height" calcMode="discrete" values="17" begin="{tag_begin}s" dur="0.01s" fill="freeze" />
    <animate attributeName="x" calcMode="discrete"
      values="{_step_values(pad_x, tag_char_w, tag_chars)}"
      keyTimes="{_step_key_times(tag_chars)}"
      begin="{tag_begin}s" dur="{tag_dur}s" fill="freeze" />
    <animate attributeName="opacity" values="1;1;0;0" keyTimes="0;0.49;0.5;1"
      begin="{final_at:.2f}s" dur="1.05s" repeatCount="indefinite" />
  </rect>

  <!-- Static fallback cursor for reduced-motion preference -->
  <rect class="cursor-static" x="{tag_x_end:.1f}" y="129" width="8.5" height="17" rx="1" fill="{t["prompt"]}" opacity="0" />
</svg>
'''


def render_stats_svg(stats: ProfileStats, theme_name: str) -> str:
    """Render proof-strip SVG with sequential fade-in numbers and no other motion."""
    t = THEMES[theme_name]
    w, h = 640, 102
    pid = f"stats-{theme_name}"

    cards = [
        ("MERGED PRS", _format_count(stats.merged_prs_total), "public merged", t["prompt"], "0.15s"),
        ("OPEN PRS", _format_count(stats.open_prs_total), "under review", t["accent"], "0.45s"),
        ("CONTRIBUTIONS", _format_count(stats.contributions_last_year), "last 365 days", t["amber"], "0.75s"),
    ]

    col_w = w / 3.0
    cells_svg: list[str] = []
    for idx, (label, value, sub, col, delay) in enumerate(cards):
        cx = idx * col_w + col_w / 2.0
        if idx > 0:
            dx = idx * col_w
            cells_svg.append(
                f'<line x1="{dx:.1f}" y1="18" x2="{dx:.1f}" y2="{h - 18}" stroke="{t["divider"]}" stroke-width="1" />'
            )
        cells_svg.append(
            f'<text x="{cx:.1f}" y="27" text-anchor="middle" fill="{t["muted"]}" font-family="{FONT_MONO}" font-size="10.5" font-weight="700" letter-spacing="0.9">{_sanitize_xml(label)}</text>'
            f'<text class="stat-num" x="{cx:.1f}" y="66" text-anchor="middle" fill="{col}" font-family="{FONT_MONO}" font-size="30" font-weight="700" opacity="0">'
            f'{_sanitize_xml(value)}'
            f'<animate attributeName="opacity" from="0" to="1" begin="{delay}" dur="0.45s" fill="freeze" />'
            f"</text>"
            f'<text x="{cx:.1f}" y="86" text-anchor="middle" fill="{t["muted"]}" font-family="{FONT_SANS}" font-size="11">{_sanitize_xml(sub)}</text>'
        )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-labelledby="{pid}-title {pid}-desc">
  <title id="{pid}-title">GitHub Proof Strip for {_sanitize_xml(stats.username)}</title>
  <desc id="{pid}-desc">{stats.merged_prs_total} merged PRs, {stats.open_prs_total} open PRs, {stats.contributions_last_year} contributions in the last year.</desc>
  <style>
    @media (prefers-reduced-motion: reduce) {{
      .stat-num {{ opacity: 1 !important; }}
    }}
  </style>

  <rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="10" fill="{t["surface"]}" stroke="{t["border"]}" stroke-width="1" />
  {"".join(cells_svg)}
</svg>
'''


def render_pr_markdown(stats: ProfileStats) -> str:
    sync_date = stats.updated_at.strftime("%Y-%m-%d")
    status_line = (
        f"> `git log --prs` · **{stats.merged_prs_total}** merged · "
        f"**{stats.open_prs_total}** open · "
        f"**{_format_count(stats.contributions_last_year)}** contributions (1y) "
        f"*(synced {sync_date} UTC)*"
    )

    if not stats.latest_merged_prs:
        return "\n".join(
            [
                status_line,
                "",
                "No merged pull requests found yet.",
            ]
        )

    rows = [
        "| Repository | Pull Request | Merged |",
        "| :--- | :--- | :---: |",
    ]
    for pr in stats.latest_merged_prs:
        repo_label = f"[{pr.repo}](https://github.com/{pr.repo})"
        if pr.is_own_repo:
            repo_label += " *(own repo)*"
        title = _escape_md_cell(_truncate(pr.title, 66))
        merged_str = (pr.merged_at or pr.created_at).strftime("%Y-%m-%d")
        rows.append(f"| {repo_label} | [#{pr.number} {title}]({pr.url}) | `{merged_str}` |")

    lines = [status_line, ""]
    if not stats.has_external_merged:
        lines.extend(
            [
                "*No merged PRs to external repositories yet; showing own-repo merged PRs:*",
                "",
            ]
        )
    lines.extend(rows)
    return "\n".join(lines).strip()


def _normalize_for_diff(text: str) -> str:
    return re.sub(r"synced \d{4}-\d{2}-\d{2}", "synced YYYY-MM-DD", text)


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
    parser = argparse.ArgumentParser(description="Update GitHub profile SVGs and PR list.")
    parser.add_argument(
        "--public",
        action="store_true",
        help="Use unauthenticated public REST/calendar fallback when no token is set.",
    )
    args = parser.parse_args()

    username = (
        os.environ.get("GITHUB_USERNAME", DEFAULT_USERNAME).strip() or DEFAULT_USERNAME
    )
    github_token = os.environ.get("GITHUB_TOKEN", "").strip()

    if github_token:
        stats = fetch_profile_stats_graphql(github_token, username)
    elif args.public and os.environ.get("CI", "").lower() != "true":
        stats = fetch_profile_stats_public(username)
    else:
        print(
            "Error: GITHUB_TOKEN is required (pass --public for local unauthenticated fallback).",
            file=sys.stderr,
        )
        return 1

    changed_files: list[str] = []
    for theme_name in ("dark", "light"):
        outputs = {
            ASSETS_DIR / f"hero-{theme_name}.svg": render_hero_svg(username, theme_name),
            ASSETS_DIR / f"stats-{theme_name}.svg": render_stats_svg(stats, theme_name),
        }
        for out_path, svg in outputs.items():
            if _write_if_changed(out_path, svg):
                changed_files.append(str(out_path.relative_to(ROOT_DIR)))

    if update_readme(README_PATH, render_pr_markdown(stats)):
        changed_files.append(str(README_PATH.relative_to(ROOT_DIR)))

    print(f"Profile sync complete for @{stats.username}")
    print(
        f"  Stats: {stats.merged_prs_total} merged PRs, "
        f"{stats.open_prs_total} open PRs, "
        f"{stats.contributions_last_year} contributions (1y)"
    )
    print(
        f"  Files updated: {', '.join(changed_files) if changed_files else 'none (unchanged)'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
