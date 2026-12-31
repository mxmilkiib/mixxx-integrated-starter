#!/usr/bin/env python3
"""Render the static GitHub Pages report for an integrated build."""

import argparse
import datetime
import html
import json
import pathlib
import subprocess
import sys


UPSTREAM_REPOSITORY = "mixxxdj/mixxx"

OPEN_PRS_QUERY = """
query($cursor: String) {
  repository(owner: "mixxxdj", name: "mixxx") {
    pullRequests(first: 100, states: OPEN, after: $cursor) {
      nodes {
        number
        title
        url
        createdAt
        updatedAt
        isDraft
        baseRefName
        author {
          login
        }
        comments {
          totalCount
        }
        commits(first: 1) {
          totalCount
        }
        labels(first: 20) {
          nodes {
            name
          }
        }
      }
      pageInfo {
        hasNextPage
        endCursor
      }
    }
  }
}
"""


def gh_json(args):
    result = subprocess.run(
        ["gh", *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "gh API request failed")
    return json.loads(result.stdout)


def date_only(value):
    return value[:10] if value else "unknown"


def fetch_open_prs():
    pull_requests = []
    cursor = None
    while True:
        args = ["api", "graphql", "-f", f"query={OPEN_PRS_QUERY}"]
        if cursor:
            args.extend(["-f", f"cursor={cursor}"])
        response = gh_json(args)
        connection = response["data"]["repository"]["pullRequests"]
        for node in connection["nodes"]:
            author = node.get("author") or {}
            pull_requests.append(
                {
                    "number": node["number"],
                    "title": node["title"],
                    "url": node["url"],
                    "author": author.get("login") or "unknown",
                    "base": node["baseRefName"],
                    "created": date_only(node["createdAt"]),
                    "updated": date_only(node["updatedAt"]),
                    "draft": node["isDraft"],
                    "comments": node["comments"]["totalCount"],
                    "commits": node["commits"]["totalCount"],
                    "labels": [label["name"] for label in node["labels"]["nodes"]],
                }
            )
        page_info = connection["pageInfo"]
        if not page_info["hasNextPage"]:
            return pull_requests
        cursor = page_info["endCursor"]


def fetch_selected_prs(numbers):
    selected = []
    for number in numbers:
        details = gh_json(["api", f"repos/{UPSTREAM_REPOSITORY}/pulls/{number}"])
        user = details.get("user") or {}
        base = details.get("base") or {}
        state = "merged" if details.get("merged_at") else details.get("state", "unknown")
        if state == "open" and details.get("draft"):
            state = "draft"
        issue_comments = details.get("comments") or 0
        review_comments = details.get("review_comments") or 0
        selected.append(
            {
                "number": number,
                "title": details.get("title") or "untitled",
                "url": details.get("html_url") or f"https://github.com/{UPSTREAM_REPOSITORY}/pull/{number}",
                "author": user.get("login") or "unknown",
                "base": base.get("ref") or "unknown",
                "created": date_only(details.get("created_at")),
                "updated": date_only(details.get("updated_at")),
                "state": state,
                "comments": issue_comments,
                "issue_comments": issue_comments,
                "review_comments": review_comments,
                "commits": details.get("commits") or 0,
            }
        )
    return selected


def fetch_release_assets(repository, tag):
    release = gh_json(["api", f"repos/{repository}/releases/tags/{tag}"])
    return release.get("assets", [])


def escape(value):
    return html.escape(str(value), quote=True)


def format_size(size):
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MiB"
    if size >= 1024:
        return f"{size / 1024:.1f} KiB"
    return f"{size} B"


def selected_pr_rows(selected_prs):
    rows = []
    if not selected_prs:
        return '<tr><td colspan="10">None</td></tr>'
    for pr in selected_prs:
        rows.append(
            "<tr>"
            f"<td><a href=\"{escape(pr['url'])}\">#{pr['number']}</a></td>"
            f"<td>{escape(pr['title'])}</td>"
            f"<td>{escape(pr['author'])}</td>"
            f"<td><code>{escape(pr['base'])}</code></td>"
            f"<td>{escape(pr['created'])}</td>"
            f"<td>{escape(pr['updated'])}</td>"
            f"<td>{escape(pr['state'])}</td>"
            f"<td class=\"number\">{pr['comments']}</td>"
            f"<td class=\"number\">{pr['review_comments']}</td>"
            f"<td class=\"number\">{pr['commits']}</td>"
            "</tr>"
        )
    return "\n".join(rows)


def asset_items(assets):
    package_assets = [asset for asset in assets if asset["name"] != "revisions.json"]
    if not package_assets:
        return "<li>No release assets were found.</li>"
    items = []
    for asset in sorted(package_assets, key=lambda item: item["name"]):
        items.append(
            f"<li><a href=\"{escape(asset['browser_download_url'])}\">{escape(asset['name'])}</a> "
            f"<span class=\"muted\">{format_size(asset['size'])}</span></li>"
        )
    revision_asset = next((asset for asset in assets if asset["name"] == "revisions.json"), None)
    if revision_asset:
        items.append(
            f"<li><a href=\"{escape(revision_asset['browser_download_url'])}\">revisions.json</a> "
            "<span class=\"muted\">exact input revision record</span></li>"
        )
    return "\n".join(items)


def render_html(args, revisions, metadata, selected_prs, open_prs, assets):
    generated_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    release_url = f"https://github.com/{args.repository}/releases/tag/{args.release_tag}"
    run_url = f"https://github.com/{args.repository}/actions/runs/{args.run_id}"
    base_url = f"https://github.com/{UPSTREAM_REPOSITORY}/commit/{revisions['base_sha']}"
    selected_numbers = {pr["number"] for pr in selected_prs}
    other_prs = [pr for pr in open_prs if pr["number"] not in selected_numbers]
    other_prs_json = json.dumps(other_prs, separators=(",", ":")).replace("<", "\\u003c")
    package_list = asset_items(assets)
    selected_rows = selected_pr_rows(selected_prs)
    title = args.release_title or "Mixxx integrated test build"

    style = """
:root {
  color-scheme: light;
  --background: #f6f8fa;
  --panel: #ffffff;
  --border: #d0d7de;
  --text: #1f2328;
  --muted: #59636e;
  --accent: #0b5fff;
  --selected: #fff8c5;
  --header-background: #121417;
  --header-text: #ffffff;
  --header-muted: #c8d0d8;
  --code-background: #eff1f3;
  --control-background: #ffffff;
  --notice-border: #9a6700;
  --notice-background: #fff8c5;
  --table-header-background: #f0f2f5;
  --badge-background: #ddf4e4;
  --badge-draft-background: #e8ebee;
}
@media (prefers-color-scheme: dark) {
  :root {
    color-scheme: dark;
    --background: #0d1117;
    --panel: #151b23;
    --border: #3d444d;
    --text: #f0f6fc;
    --muted: #9198a1;
    --accent: #4493f8;
    --selected: #3b2f04;
    --header-background: #010409;
    --header-text: #f0f6fc;
    --header-muted: #9198a1;
    --code-background: #2a3139;
    --control-background: #0d1117;
    --notice-border: #bb8009;
    --notice-background: #2d2300;
    --table-header-background: #21262d;
    --badge-background: #12361f;
    --badge-draft-background: #3d444d;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--background);
  color: var(--text);
  font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  line-height: 1.5;
}
header {
  background: var(--header-background);
  color: var(--header-text);
  padding: 2rem max(1rem, calc((100vw - 1180px) / 2));
}
header h1 { margin: 0 0 0.35rem; font-size: clamp(1.6rem, 3vw, 2.4rem); }
header p { margin: 0; color: var(--header-muted); }
main { max-width: 1180px; margin: 0 auto; padding: 1rem; }
section {
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 0.6rem;
  margin: 1rem 0;
  padding: 1rem;
}
h2 { margin-top: 0; }
a { color: var(--accent); }
code { background: var(--code-background); border-radius: 0.25rem; padding: 0.1rem 0.3rem; }
dl {
  display: grid;
  grid-template-columns: minmax(9rem, 13rem) 1fr;
  gap: 0.35rem 1rem;
}
dt { color: var(--muted); font-weight: 600; }
dd { margin: 0; overflow-wrap: anywhere; }
ul.assets { padding-left: 1.3rem; }
.muted { color: var(--muted); }
.notice {
  border-left: 0.3rem solid var(--notice-border);
  background: var(--notice-background);
  padding: 0.75rem 1rem;
}
.controls {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem;
  align-items: end;
  margin-bottom: 0.8rem;
}
.controls label { display: grid; gap: 0.2rem; font-weight: 600; }
.controls input[type="search"], .controls select {
  background: var(--control-background);
  border: 1px solid var(--border);
  border-radius: 0.35rem;
  color: var(--text);
  font: inherit;
  padding: 0.45rem 0.55rem;
}
.controls input[type="search"] { min-width: min(28rem, 100%); }
.controls .checkbox { display: flex; align-items: center; gap: 0.4rem; padding-bottom: 0.55rem; }
.table-wrap { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; }
th, td {
  border-bottom: 1px solid var(--border);
  padding: 0.5rem 0.55rem;
  text-align: left;
  vertical-align: top;
}
th { background: var(--table-header-background); white-space: nowrap; }
th button {
  appearance: none;
  background: none;
  border: 0;
  color: inherit;
  cursor: pointer;
  font: inherit;
  font-weight: 700;
  padding: 0;
}
th button:hover { color: var(--accent); }
td.number { text-align: right; }
tr.used { background: var(--selected); }
.badge {
  background: var(--badge-background);
  border-radius: 999px;
  display: inline-block;
  font-size: 0.8rem;
  margin: 0.1rem 0.15rem 0.1rem 0;
  padding: 0.05rem 0.45rem;
}
.badge.draft { background: var(--badge-draft-background); }
footer { color: var(--muted); padding: 1rem; text-align: center; }
@media (max-width: 700px) {
  dl { grid-template-columns: 1fr; }
  dt { margin-top: 0.4rem; }
}
"""

    interactive_script = """
const pullRequests = JSON.parse(document.getElementById("other-prs-json").textContent);
const tableBody = document.getElementById("pr-table-body");
const filterInput = document.getElementById("filter");
const baseFilter = document.getElementById("base-filter");
const draftToggle = document.getElementById("hide-drafts");
const resultCount = document.getElementById("result-count");
const sortState = { key: "updated", direction: -1 };

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>\"']/g, character => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;"
  }[character]));
}

function compareRows(left, right) {
  const a = left[sortState.key];
  const b = right[sortState.key];
  if (typeof a === "number" && typeof b === "number") {
    return (a - b) * sortState.direction;
  }
  return String(a ?? "").localeCompare(String(b ?? ""), undefined, {
    numeric: true,
    sensitivity: "base"
  }) * sortState.direction;
}

function rowHtml(pr) {
  const labels = pr.labels.map(label => `<span class="badge">${escapeHtml(label)}</span>`).join(" ");
  const draft = pr.draft ? ' <span class="badge draft">draft</span>' : "";
  return `<tr>
    <td><a href="${escapeHtml(pr.url)}">#${pr.number}</a></td>
    <td>${escapeHtml(pr.title)}${draft}<div>${labels}</div></td>
    <td>${escapeHtml(pr.author)}</td>
    <td><code>${escapeHtml(pr.base)}</code></td>
    <td>${escapeHtml(pr.created)}</td>
    <td>${escapeHtml(pr.updated)}</td>
    <td class="number">${pr.comments}</td>
    <td class="number">${pr.commits}</td>
  </tr>`;
}

function renderSortIndicators() {
  document.querySelectorAll("th button[data-sort]").forEach(button => {
    const active = button.dataset.sort === sortState.key;
    const marker = active ? (sortState.direction === 1 ? " ▲" : " ▼") : "";
    button.textContent = button.dataset.label + marker;
  });
}

function renderTable() {
  const query = filterInput.value.trim().toLowerCase();
  const selectedBase = baseFilter.value;
  const rows = pullRequests.filter(pr => {
    if (selectedBase && pr.base !== selectedBase) return false;
    if (draftToggle.checked && pr.draft) return false;
    if (!query) return true;
    const searchable = [pr.number, pr.title, pr.author, pr.base, ...pr.labels].join(" ").toLowerCase();
    return searchable.includes(query);
  });
  rows.sort(compareRows);
  tableBody.innerHTML = rows.map(rowHtml).join("");
  resultCount.textContent = `Showing ${rows.length} of ${pullRequests.length} other open pull requests`;
  renderSortIndicators();
}

const bases = [...new Set(pullRequests.map(pr => pr.base))].sort();
for (const base of bases) {
  const option = document.createElement("option");
  option.value = base;
  option.textContent = base;
  baseFilter.appendChild(option);
}

document.querySelectorAll("th button[data-sort]").forEach(button => {
  button.addEventListener("click", () => {
    if (sortState.key === button.dataset.sort) {
      sortState.direction *= -1;
    } else {
      sortState.key = button.dataset.sort;
      sortState.direction = ["created", "updated", "comments", "commits"].includes(sortState.key) ? -1 : 1;
    }
    renderTable();
  });
});
filterInput.addEventListener("input", renderTable);
baseFilter.addEventListener("change", renderTable);
draftToggle.addEventListener("change", renderTable);
renderTable();
"""

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<style>{style}</style>
</head>
<body>
<header>
  <h1>{escape(title)}</h1>
  <p>Unofficial Mixxx test build report and upstream pull request index.</p>
</header>
<main>
  <section>
    <h2>Build</h2>
    <p class="notice">This is an unofficial test build. It is not an official Mixxx release. Use a disposable environment for testing rather than replacing a working DJ setup.</p>
    <dl>
      <dt>Prerelease</dt>
      <dd><a href="{escape(release_url)}"><code>{escape(args.release_tag)}</code></a></dd>
      <dt>Workflow run</dt>
      <dd><a href="{escape(run_url)}">{escape(args.run_id)}</a></dd>
      <dt>Manifest input</dt>
      <dd><code>{escape(metadata.get('manifest', 'manifest.json'))}</code></dd>
      <dt>Upstream base</dt>
      <dd><code>{escape(revisions['base'])}</code> at <a href="{escape(base_url)}"><code>{escape(revisions['base_sha'][:12])}</code></a></dd>
      <dt>Result tree</dt>
      <dd><code>{escape(revisions['tree'])}</code></dd>
      <dt>Assembled</dt>
      <dd>{escape(metadata.get('assembled_at', 'unknown'))}</dd>
      <dt>Report generated</dt>
      <dd>{escape(generated_at)}</dd>
      <dt>Tests</dt>
      <dd>CTest passed before packaging in each package job.</dd>
    </dl>
  </section>

  <section>
    <h2>Packages</h2>
    <ul class="assets">
      {package_list}
    </ul>
    <p class="muted">Manjaro users should choose the package matching the branch reported by <code>pacman-mirrors --get-branch</code>.</p>
  </section>

  <section>
    <h2>Pull requests used in this build</h2>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>PR</th>
            <th>Title</th>
            <th>Author</th>
            <th>Base</th>
            <th>Created</th>
            <th>Updated</th>
            <th>State</th>
            <th>Issue comments</th>
            <th>Review comments</th>
            <th>Commits</th>
          </tr>
        </thead>
        <tbody>
          {selected_rows}
        </tbody>
      </table>
    </div>
  </section>

  <section>
    <h2>Other open upstream pull requests</h2>
    <p class="muted">Pull requests already used in this build are excluded from this table. Select a column heading to sort; use the controls to filter.</p>
    <div class="controls">
      <label>Filter
        <input id="filter" type="search" placeholder="Number, title, author, branch or label">
      </label>
      <label>Base branch
        <select id="base-filter">
          <option value="">All branches</option>
        </select>
      </label>
      <label class="checkbox">
        <input id="hide-drafts" type="checkbox">
        Hide drafts
      </label>
    </div>
    <p id="result-count" class="muted"></p>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th><button type="button" data-sort="number" data-label="PR">PR</button></th>
            <th><button type="button" data-sort="title" data-label="Title">Title</button></th>
            <th><button type="button" data-sort="author" data-label="Author">Author</button></th>
            <th><button type="button" data-sort="base" data-label="Base">Base</button></th>
            <th><button type="button" data-sort="created" data-label="Created">Created</button></th>
            <th><button type="button" data-sort="updated" data-label="Updated">Updated</button></th>
            <th><button type="button" data-sort="comments" data-label="Issue comments">Issue comments</button></th>
            <th><button type="button" data-sort="commits" data-label="Commits">Commits</button></th>
          </tr>
        </thead>
        <tbody id="pr-table-body"></tbody>
      </table>
    </div>
  </section>
</main>
<footer>
  Generated by the build workflow. Data reflects the GitHub API at report generation time.
</footer>
<script id="other-prs-json" type="application/json">{other_prs_json}</script>
<script>{interactive_script}</script>
</body>
</html>
"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--revisions", type=pathlib.Path, required=True)
    parser.add_argument("--metadata", type=pathlib.Path, required=True)
    parser.add_argument("--output", type=pathlib.Path, required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--release-tag", required=True)
    parser.add_argument("--release-title", default="")
    args = parser.parse_args()

    revisions = json.loads(args.revisions.read_text(encoding="utf-8"))
    metadata = json.loads(args.metadata.read_text(encoding="utf-8"))
    selected_numbers = [pr["number"] for pr in revisions.get("pull_requests", [])]

    try:
        selected_prs = fetch_selected_prs(selected_numbers)
        open_prs = fetch_open_prs()
        assets = fetch_release_assets(args.repository, args.release_tag)
    except (RuntimeError, KeyError, json.JSONDecodeError) as error:
        sys.exit(f"Unable to collect report data: {error}")

    args.output.mkdir(parents=True, exist_ok=True)
    output_file = args.output / "index.html"
    output_file.write_text(
        render_html(args, revisions, metadata, selected_prs, open_prs, assets),
        encoding="utf-8",
    )
    print(output_file)


if __name__ == "__main__":
    main()
