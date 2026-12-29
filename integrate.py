import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys


UPSTREAM = "https://github.com/mixxxdj/mixxx.git"


def validate(manifest):
    if not isinstance(manifest, dict) or manifest.keys() != {"base", "pull_requests"}:
        raise ValueError("Expected only base and pull_requests")
    base = manifest["base"]
    if not isinstance(base, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", base):
        raise ValueError("Expected an upstream branch name")
    subprocess.run(["git", "check-ref-format", "refs/heads/" + base], check=True)
    prs = manifest["pull_requests"]
    if not isinstance(prs, list):
        raise ValueError("pull_requests must be an ordered list")
    seen = set()
    for pr in prs:
        if not isinstance(pr, dict) or not pr.keys() <= {"number", "depends_on", "method"}:
            raise ValueError("Expected number, optional depends_on and optional method")
        if pr.get("method", "cherry-pick") not in ("cherry-pick", "merge"):
            raise ValueError(f"Invalid method for PR: {pr}")
        number = pr.get("number")
        if type(number) is not int or number <= 0 or number in seen:
            raise ValueError(f"Invalid or duplicate PR number: {number}")
        deps = pr.get("depends_on", [])
        if not isinstance(deps, list) or any(type(d) is not int or d not in seen for d in deps):
            raise ValueError(f"PR #{number} requires its dependencies earlier in the list")
        seen.add(number)


def integrate(manifest, output, upstream=UPSTREAM):
    validate(manifest)
    output.mkdir(parents=True)
    source = output / "source"
    subprocess.run(["git", "init", "-q", str(source)], check=True)

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(source), *args], text=True, env={**os.environ, "GIT_PAGER": "cat"}
        ).strip()

    git("remote", "add", "origin", upstream)
    base = manifest["base"]
    numbers = [pr["number"] for pr in manifest["pull_requests"]]
    refs = [f"refs/pull/{n}/head:refs/remotes/origin/pr/{n}" for n in numbers]
    git("fetch", "--tags", "--refmap=", "origin", f"refs/heads/{base}:refs/remotes/origin/base", *refs)
    # All upstream branch heads let each PR be measured against the branch
    # it actually targets rather than the manifest base.
    git("fetch", "-q", "origin",
        "+refs/heads/*:refs/remotes/origin/upstream-heads/*")
    pr_bases = git("for-each-ref", "--format=%(refname:strip=3)",
                   "refs/remotes/origin/upstream-heads").splitlines()
    revisions = {
        "upstream": upstream,
        "base": base,
        "base_sha": git("rev-parse", "refs/remotes/origin/base"),
        "pull_requests": [
            {
                "number": n,
                "sha": git("rev-parse", f"refs/remotes/origin/pr/{n}"),
                "method": pr.get("method", "cherry-pick"),
            }
            for n, pr in zip(numbers, manifest["pull_requests"])
        ],
    }
    record = output / "revisions.json"
    record.write_text(json.dumps(revisions, indent=2) + "\n")
    git("checkout", "--detach", revisions["base_sha"])
    identity = ("-c", "user.name=mixxx-integrated-starter",
                "-c", "user.email=build@localhost")
    for pr in revisions["pull_requests"]:
        if pr["method"] == "merge":
            print(f"Merging #{pr['number']} at {pr['sha']}", flush=True)
            git(*identity, "merge", "--no-ff", "--no-edit", "--no-gpg-sign", pr["sha"])
        else:
            candidates = (
                (
                    b,
                    git("rev-list", "--no-merges",
                        f"refs/remotes/origin/upstream-heads/{b}..{pr['sha']}").splitlines(),
                )
                for b in pr_bases
            )
            pr_base, commits = min(candidates, key=lambda c: len(c[1]))
            pr["pr_base"] = pr_base
            commits = commits[::-1]
            if not commits:
                sys.exit(f"PR #{pr['number']} has no commits to apply")
            pr["applied"] = commits
            print(f"Applying #{pr['number']} ({len(commits)} commits)", flush=True)
            git("cherry-pick", "-n", *commits)
            clean = subprocess.run(
                ["git", "-C", str(source), "diff", "--cached", "--quiet"]
            ).returncode == 0
            if clean:
                print(f"#{pr['number']}: no changes after applying; skipping commit")
            else:
                git(*identity, "commit", "--no-gpg-sign",
                    "-m", f"Apply upstream PR #{pr['number']}")
        record.write_text(json.dumps(revisions, indent=2) + "\n")
    revisions["tree"] = git("rev-parse", "HEAD^{tree}")
    record.write_text(json.dumps(revisions, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, default=Path(__file__).with_name("manifest.json"))
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        manifest = json.loads(args.manifest.read_text())
        if args.check:
            validate(manifest)
        else:
            integrate(manifest, args.output)
    except subprocess.CalledProcessError as error:
        sys.exit(error.output or str(error))
    except (ValueError, OSError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
