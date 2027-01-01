#!/usr/bin/env python3
"""Resolve upstream inputs and decide whether an automated build is needed."""

import argparse
import base64
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


UPSTREAM = "https://github.com/mixxxdj/mixxx.git"
STATE_BRANCH = "automation-state"
STATE_PATH = "state/build-automation.json"
PROCESS_FILES = [
    ".github/workflows/build.yml",
    "integrate.py",
    "ci/build-linux.sh",
    "ci/render-build-report.py",
]


def parse_bool(value):
    return str(value).lower() == "true"


def run(command, **kwargs):
    return subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True, **kwargs).stdout


def resolve_refs(base, numbers):
    refs = [f"refs/heads/{base}", *[f"refs/pull/{number}/head" for number in numbers]]
    output = run(["git", "ls-remote", UPSTREAM, *refs])
    resolved = {}
    for line in output.splitlines():
        sha, ref = line.split("\t", 1)
        resolved[ref] = sha
    missing = [ref for ref in refs if ref not in resolved]
    if missing:
        raise SystemExit(f"Unable to resolve upstream refs: {', '.join(missing)}")
    return resolved


def process_digest(root):
    digest = hashlib.sha256()
    for name in PROCESS_FILES:
        path = root / name
        if not path.is_file():
            continue
        digest.update(name.encode())
        digest.update(b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def input_key_object(manifest, pinned, root, release_enabled, pages_enabled):
    process = process_digest(root)
    pull_requests = []
    for original, pinned_pr in zip(manifest["pull_requests"], pinned["pull_requests"]):
        pull_requests.append(
            {
                "number": pinned_pr["number"],
                "sha": pinned_pr["sha"],
                "method": original.get("method", "auto"),
                "depends_on": original.get("depends_on", []),
                "patches": original.get("patches", []),
            }
        )
    return {
        "base": manifest["base"],
        "base_sha": pinned["base_sha"],
        "pull_requests": pull_requests,
        "process": process,
        "release": release_enabled,
        "pages": pages_enabled,
    }


def input_key(data):
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def gh_api(endpoint):
    result = subprocess.run(
        ["gh", "api", endpoint],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode != 0:
        if "HTTP 404" in result.stderr or "404" in result.stderr:
            return None
        raise SystemExit(result.stderr.strip() or f"gh api failed for {endpoint}")
    return json.loads(result.stdout)


def state_path(slug):
    return f"state/build-automation-{slug}.json"


def read_state(repository, path):
    endpoint = f"repos/{repository}/contents/{path}?ref={STATE_BRANCH}"
    data = gh_api(endpoint)
    if not data:
        return None
    try:
        content = base64.b64decode(data["content"]).decode()
        return json.loads(content)
    except (KeyError, ValueError) as error:
        print(f"Ignoring unreadable automation state: {error}", file=sys.stderr)
        return None


def parse_time(value):
    if not value:
        return None
    try:
        return datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def write_output(name, value):
    value = str(value).lower() if isinstance(value, bool) else str(value)
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as output:
            output.write(f"{name}={value}\n")
    print(f"{name}={value}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", default="manifest.json")
    parser.add_argument("--repository", required=True)
    parser.add_argument("--output", type=Path, default=Path("automation"))
    parser.add_argument("--event-name", required=True)
    parser.add_argument("--release-enabled", required=True)
    parser.add_argument("--pages-enabled", required=True)
    args = parser.parse_args()

    release_enabled = parse_bool(args.release_enabled)
    pages_enabled = release_enabled and parse_bool(args.pages_enabled)
    manifest_path = Path(args.manifest)
    manifest = json.loads(manifest_path.read_text())
    numbers = [pr["number"] for pr in manifest["pull_requests"]]
    refs = resolve_refs(manifest["base"], numbers)

    pinned = {
        "base": manifest["base"],
        "base_sha": refs[f"refs/heads/{manifest['base']}"],
        "pull_requests": [],
    }
    for pr in manifest["pull_requests"]:
        pinned_pr = dict(pr)
        pinned_pr["sha"] = refs[f"refs/pull/{pr['number']}/head"]
        pinned["pull_requests"].append(pinned_pr)

    key_object = input_key_object(manifest, pinned, Path.cwd(), release_enabled, pages_enabled)
    key = input_key(key_object)

    slug_source = manifest_path.name
    slug = re.sub(r"[^A-Za-z0-9]+", "-", slug_source).strip("-").lower() or "manifest"
    state = read_state(args.repository, state_path(slug))

    force = args.event_name == "workflow_dispatch"
    should_build = True
    reason = "manual dispatch"
    if not force:
        now = datetime.datetime.now(datetime.timezone.utc)
        if state is None:
            reason = "no previous automation state"
        elif state.get("input_key") != key:
            reason = "upstream inputs or build process changed"
        elif state.get("status") == "success":
            should_build = False
            reason = "exact inputs already built successfully"
        else:
            retry_at = parse_time(state.get("next_retry_after"))
            if retry_at and now < retry_at:
                should_build = False
                reason = f"failure retry is deferred until {retry_at.isoformat()}"
            else:
                reason = "retrying after the failure backoff"

    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "pinned-manifest.json").write_text(
        json.dumps(pinned, indent=2) + "\n",
        encoding="utf-8",
    )
    # Compat patch bits are inputs too: copy referenced patches next to the
    # pinned manifest so assembly resolves them from the pinned inputs alone.
    import shutil
    for original in manifest["pull_requests"]:
        for patch in original.get("patches", []):
            source = Path.cwd() / patch["path"]
            target = args.output / patch["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    resolved = {
        "input_key": key,
        "key_object": key_object,
        "decision": {
            "should_build": should_build,
            "reason": reason,
            "event_name": args.event_name,
        },
    }
    (args.output / "resolved-inputs.json").write_text(
        json.dumps(resolved, indent=2) + "\n",
        encoding="utf-8",
    )

    write_output("artifact_slug", slug)
    write_output("state_path", state_path(slug))
    write_output("input_key", key)
    write_output("should_build", should_build)
    write_output("reason", reason)
    write_output("release_enabled", release_enabled)
    write_output("pages_enabled", pages_enabled)


if __name__ == "__main__":
    main()
