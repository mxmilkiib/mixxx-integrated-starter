import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys


UPSTREAM = "https://github.com/mixxxdj/mixxx.git"
SHA_PATTERN = re.compile(r"[0-9a-f]{40}")
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")


def valid_sha(value):
    return isinstance(value, str) and SHA_PATTERN.fullmatch(value) is not None


def validate_patch(entry, number, root):
    if not isinstance(entry, dict) or set(entry) != {"path", "sha256"}:
        raise ValueError(f"Expected path and sha256 for a patch of PR #{number}")
    path = entry["path"]
    parts = Path(path).parts
    if not isinstance(path, str) or not parts or parts[0] != "patches" or ".." in parts or Path(path).is_absolute():
        raise ValueError(f"Patch paths must live in the patches directory: {path}")
    if not isinstance(entry["sha256"], str) or not SHA256_PATTERN.fullmatch(entry["sha256"]):
        raise ValueError(f"Expected a full lowercase sha256 for patch {path}")
    import hashlib
    patch_file = root / path
    if not patch_file.is_file():
        raise ValueError(f"Patch file does not exist: {path}")
    digest = hashlib.sha256(patch_file.read_bytes()).hexdigest()
    if digest != entry["sha256"]:
        raise ValueError(f"Patch {path} hashes to {digest} - update the manifest pin")


def validate(manifest, root=Path.cwd()):
    if not isinstance(manifest, dict):
        raise ValueError("Expected a manifest object")
    keys = set(manifest)
    if not {"base", "pull_requests"} <= keys or not keys <= {"base", "base_sha", "pull_requests"}:
        raise ValueError("Expected base, optional base_sha and pull_requests")
    base = manifest["base"]
    if not isinstance(base, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", base):
        raise ValueError("Expected an upstream branch name")
    subprocess.run(["git", "check-ref-format", "refs/heads/" + base], check=True)
    if "base_sha" in manifest and not valid_sha(manifest["base_sha"]):
        raise ValueError("Expected base_sha to be a full lowercase commit SHA")
    prs = manifest["pull_requests"]
    if not isinstance(prs, list):
        raise ValueError("pull_requests must be an ordered list")
    seen = set()
    for pr in prs:
        if not isinstance(pr, dict) or not pr.keys() <= {"number", "sha", "depends_on", "method", "patches"}:
            raise ValueError("Expected number, optional sha, depends_on, method and patches")
        if pr.get("method", "auto") not in ("auto", "cherry-pick", "merge"):
            raise ValueError(f"Invalid method for PR: {pr}")
        number = pr.get("number")
        if type(number) is not int or number <= 0 or number in seen:
            raise ValueError(f"Invalid or duplicate PR number: {number}")
        if "sha" in pr and not valid_sha(pr["sha"]):
            raise ValueError(f"Expected sha for PR #{number} to be a full lowercase commit SHA")
        deps = pr.get("depends_on", [])
        if not isinstance(deps, list) or any(type(d) is not int or d not in seen for d in deps):
            raise ValueError(f"PR #{number} requires its dependencies earlier in the list")
        patches = pr.get("patches", [])
        if not isinstance(patches, list):
            raise ValueError(f"Expected a list of patches for PR #{number}")
        for entry in patches:
            validate_patch(entry, number, root)
        seen.add(number)


def integrate(manifest, output, upstream=UPSTREAM, patch_root=None):
    patch_root = patch_root or Path.cwd()
    validate(manifest, patch_root)
    output.mkdir(parents=True)
    source = output / "source"
    subprocess.run(["git", "init", "-q", str(source)], check=True)

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(source), *args], text=True, env={**os.environ, "GIT_PAGER": "cat"}
        ).strip()

    def is_ancestor(ancestor, descendant):
        return subprocess.run(
            ["git", "-C", str(source), "merge-base", "--is-ancestor", ancestor, descendant],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode == 0

    git("remote", "add", "origin", upstream)
    base = manifest["base"]
    numbers = [pr["number"] for pr in manifest["pull_requests"]]
    refs = [f"refs/pull/{n}/head:refs/remotes/origin/pr/{n}" for n in numbers]
    git("fetch", "--tags", "--refmap=", "origin", f"refs/heads/{base}:refs/remotes/origin/base", *refs)

    resolved_base_sha = git("rev-parse", "refs/remotes/origin/base")
    expected_base_sha = manifest.get("base_sha")
    if expected_base_sha and resolved_base_sha != expected_base_sha:
        sys.exit(f"Upstream base {base} moved from pinned {expected_base_sha} to {resolved_base_sha}")
    base_sha = expected_base_sha or resolved_base_sha

    pull_requests = []
    for n, pr in zip(numbers, manifest["pull_requests"]):
        resolved_sha = git("rev-parse", f"refs/remotes/origin/pr/{n}")
        expected_sha = pr.get("sha")
        if expected_sha and resolved_sha != expected_sha:
            sys.exit(f"PR #{n} moved from pinned {expected_sha} to {resolved_sha}")
        requested_method = pr.get("method", "auto")
        entry = {
            "number": n,
            "sha": expected_sha or resolved_sha,
            "requested_method": requested_method,
            "method": requested_method,
        }
        if "patches" in pr:
            entry["patches"] = pr["patches"]
        pull_requests.append(entry)

    revisions = {
        "upstream": upstream,
        "base": base,
        "base_sha": base_sha,
        "pull_requests": pull_requests,
    }
    record = output / "revisions.json"
    record.write_text(json.dumps(revisions, indent=2) + "\n")
    git("checkout", "--detach", revisions["base_sha"])
    identity = ("-c", "user.name=mixxx-integration-starter",
                "-c", "user.email=build@localhost")

    def merge_pr(pr):
        print(f"Merging #{pr['number']} at {pr['sha']}", flush=True)
        git(*identity, "merge", "--no-ff", "--no-edit", "--no-gpg-sign", pr["sha"])
        pr["method"] = "merge"

    def compatible_merge_commit(commit):
        parts = git("rev-list", "--parents", "-n", "1", commit).split()
        if len(parts) < 3:
            return False
        first_parent = parts[1]
        merged_parents = parts[2:]
        for parent in merged_parents:
            if is_ancestor(parent, revisions["base_sha"]):
                continue
            if is_ancestor(parent, first_parent):
                continue
            return False
        return True

    def preserved_merge_commits(pr):
        mb = git("merge-base", revisions["base_sha"], pr["sha"])
        pr["merge_base"] = mb
        merge_commits = git("rev-list", "--reverse", "--merges", f"{mb}..{pr['sha']}").splitlines()
        if merge_commits and all(compatible_merge_commit(commit) for commit in merge_commits):
            return merge_commits
        return []

    for pr in revisions["pull_requests"]:
        preserved_merges = []
        if pr["requested_method"] == "auto":
            preserved_merges = preserved_merge_commits(pr)
        if pr["requested_method"] == "merge" or preserved_merges:
            if preserved_merges:
                pr["preserved_merge_commits"] = preserved_merges
                print(f"#{pr['number']}: using the PR branch's merge resolution", flush=True)
            merge_pr(pr)
        else:
            mb = git("merge-base", revisions["base_sha"], pr["sha"])
            pr["merge_base"] = mb
            commits = git("rev-list", "--reverse", "--no-merges",
                          f"{mb}..{pr['sha']}").splitlines()
            if not commits:
                sys.exit(f"PR #{pr['number']} has no commits to apply")
            pr["applied"] = commits
            pr["method"] = "cherry-pick"
            probe = subprocess.run(
                ["git", "-C", str(source), "merge-tree", "--write-tree",
                 f"--merge-base={mb}", "HEAD", pr["sha"]],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            if probe.returncode == 1:
                conflicts = [line for line in probe.stdout.splitlines() if line.startswith("CONFLICT")]
                detail = "\n  ".join(conflicts) or "unresolvable content"
                sys.exit(f"PR #{pr['number']} conflicts with the integrated tree:\n  {detail}")
            if probe.returncode != 0:
                sys.exit(f"PR #{pr['number']} probe failed: {probe.stderr.strip()}")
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
        for entry in pr.get("patches", []):
            patch_file = str(patch_root / entry["path"])
            applies = subprocess.run(
                ["git", "-C", str(source), "apply", "--check", patch_file],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            ).returncode == 0
            record_entry = {"path": entry["path"], "sha256": entry["sha256"]}
            if applies:
                git("apply", "--index", patch_file)
                git(*identity, "commit", "--no-gpg-sign",
                    "-m", f"Apply compat patch for PR #{pr['number']}: {Path(entry['path']).name}")
                record_entry["status"] = "applied"
                print(f"#{pr['number']}: applied compat patch {entry['path']}", flush=True)
            else:
                already = subprocess.run(
                    ["git", "-C", str(source), "apply", "--reverse", "--check", patch_file],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                ).returncode == 0
                if already:
                    record_entry["status"] = "stale-upstream"
                    print(f"WARNING #{pr['number']}: patch {entry['path']} is already upstream"
                          " - drop it from the manifest", flush=True)
                else:
                    sys.exit(f"Compat patch {entry['path']} for PR #{pr['number']} neither"
                             " applies nor is already upstream - re-curate or drop it")
            pr.setdefault("applied_patches", []).append(record_entry)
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
        patch_root = args.manifest.resolve().parent
        if args.check:
            validate(manifest, patch_root)
        else:
            integrate(manifest, args.output, patch_root=patch_root)
    except subprocess.CalledProcessError as error:
        sys.exit(error.output or str(error))
    except (ValueError, OSError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
