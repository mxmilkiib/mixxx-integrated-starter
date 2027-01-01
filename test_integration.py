import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from integrate import integrate


class IntegrationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.upstream = self.root / "upstream.git"
        self.output = self.root / "run"
        self.manifest = {"base": "main", "pull_requests": []}
        subprocess.run(["git", "init", "--bare", "-q", self.upstream], check=True)
        def commit(ref, mark, path, content, parent=None, extra=None):
            result = (
                f"commit {ref}\nmark :{mark}\n"
                f"committer Fixture <test@localhost> {1700000000 + mark} +0000\n"
                "data 4\ntest\n"
            )
            if parent is not None:
                result += f"from :{parent}\n"
            result += f"M 100644 inline {path}\ndata {len(content)}\n{content}\n"
            if extra is not None:
                xpath, xcontent = extra
                result += f"M 100644 inline {xpath}\ndata {len(xcontent)}\n{xcontent}\n"
            return result + "\n"

        history = (
            commit("refs/heads/main", 1, "track", "base")
            + commit("refs/pull/10/head", 2, "track", "first", parent=1)
            + commit("refs/pull/20/head", 3, "track", "second", parent=1)
            + commit("refs/heads/main", 4, "main-advance", "main", parent=1,
                     extra=("compat-marker", "patched\n"))
        )
        subprocess.run(
            ["git", "-C", self.upstream, "fast-import", "--quiet"],
            input=history, text=True, check=True, env={**os.environ, "GIT_PAGER": "cat"},
        )

    def assemble(self):
        integrate(self.manifest, self.output, str(self.upstream), patch_root=self.root)

    def add_patch(self, filename, body):
        import hashlib
        patches_dir = self.root / "patches"
        patches_dir.mkdir(exist_ok=True)
        (patches_dir / filename).write_text(body)
        digest = hashlib.sha256(body.encode()).hexdigest()
        return {"path": f"patches/{filename}", "sha256": digest}

    def test_compat_patch_applied(self):
        entry = self.add_patch("extra.patch", (
            "diff --git a/compat-extra b/compat-extra\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/compat-extra\n"
            "@@ -0,0 +1 @@\n"
            "+extra\n"
        ))
        self.manifest["pull_requests"] = [{"number": 10, "patches": [entry]}]
        self.assemble()
        self.assertEqual((self.output / "source/compat-extra").read_text(), "extra\n")
        record = json.loads((self.output / "revisions.json").read_text())
        patch_record = record["pull_requests"][0]["applied_patches"][0]
        self.assertEqual(patch_record["status"], "applied")
        self.assertIn("tree", record)

    def test_compat_patch_stale_upstream_warns_and_continues(self):
        entry = self.add_patch("stale.patch", (
            "diff --git a/compat-marker b/compat-marker\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/compat-marker\n"
            "@@ -0,0 +1 @@\n"
            "+patched\n"
        ))
        self.manifest["pull_requests"] = [{"number": 10, "patches": [entry]}]
        self.assemble()
        record = json.loads((self.output / "revisions.json").read_text())
        patch_record = record["pull_requests"][0]["applied_patches"][0]
        self.assertEqual(patch_record["status"], "stale-upstream")
        self.assertIn("tree", record)

    def test_compat_patch_rotted_fails(self):
        entry = self.add_patch("rotted.patch", (
            "diff --git a/track b/track\n"
            "--- a/track\n"
            "+++ b/track\n"
            "@@ -1 +1 @@\n"
            "-nonexistent-context\n"
            "+replacement\n"
        ))
        self.manifest["pull_requests"] = [{"number": 10, "patches": [entry]}]
        with self.assertRaises(SystemExit) as failure:
            self.assemble()
        self.assertIn("re-curate or drop", str(failure.exception))

    def test_patch_hash_mismatch_reports_correct_digest(self):
        entry = self.add_patch("extra.patch", (
            "diff --git a/compat-extra b/compat-extra\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/compat-extra\n"
            "@@ -0,0 +1 @@\n"
            "+extra\n"
        ))
        entry["sha256"] = "0" * 64
        self.manifest["pull_requests"] = [{"number": 10, "patches": [entry]}]
        with self.assertRaises(ValueError) as failure:
            self.assemble()
        self.assertIn("update the manifest pin", str(failure.exception))

    def test_stale_pr_success_and_no_reuse(self):
        self.manifest["pull_requests"] = [{"number": 10}]
        self.assemble()
        self.assertEqual((self.output / "source/track").read_text(), "first")
        self.assertEqual((self.output / "source/main-advance").read_text(), "main")
        record = json.loads((self.output / "revisions.json").read_text())
        self.assertIn("tree", record)
        pr_record = record["pull_requests"][0]
        expected_merge_base = subprocess.check_output(
            ["git", f"--git-dir={self.upstream}", "rev-parse", "refs/pull/10/head^"],
            text=True,
        ).strip()
        self.assertEqual(pr_record["merge_base"], expected_merge_base)
        self.assertEqual(len(pr_record["applied"]), 1)
        with self.assertRaises(FileExistsError):
            self.assemble()

    def test_conflict_records_inputs_but_no_candidate(self):
        self.manifest["pull_requests"] = [{"number": 10}, {"number": 20, "depends_on": [10]}]
        with self.assertRaises(SystemExit) as failure:
            self.assemble()
        message = str(failure.exception)
        self.assertIn("conflicts with the integrated tree", message)
        self.assertIn("track", message)
        record = json.loads((self.output / "revisions.json").read_text())
        self.assertEqual([pr["number"] for pr in record["pull_requests"]], [10, 20])
        self.assertNotIn("tree", record)
        unmerged = subprocess.check_output(
            ["git", "-C", self.output / "source", "ls-files", "-u"], text=True
        )
        self.assertEqual(unmerged, "")

    def test_auto_uses_compatible_merge_resolution(self):
        work = self.root / "work"
        subprocess.run(["git", "clone", "-q", self.upstream, work], check=True)

        def wgit(*args, capture=False):
            result = subprocess.run(
                [
                    "git", "-C", work,
                    "-c", "user.name=Fixture",
                    "-c", "user.email=test@localhost",
                    *args,
                ],
                stdout=subprocess.PIPE if capture else None,
                stderr=subprocess.STDOUT if capture else None,
                text=True,
            )
            if capture:
                return result
            self.assertEqual(result.returncode, 0)
            return result

        base = subprocess.check_output(
            ["git", f"--git-dir={self.upstream}", "rev-parse", "refs/pull/10/head^"],
            text=True,
        ).strip()
        wgit("checkout", "-q", "-B", "pr30", base)
        (work / "track").write_text("pr")
        wgit("add", "track")
        wgit("commit", "-q", "-m", "pr change")

        wgit("checkout", "-q", "-B", "main", "origin/main")
        (work / "track").write_text("main-change")
        wgit("add", "track")
        wgit("commit", "-q", "-m", "conflicting main change")
        main_sha = wgit("rev-parse", "HEAD", capture=True).stdout.strip()
        wgit("push", "-q", "origin", "HEAD:refs/heads/main")

        wgit("checkout", "-q", "pr30")
        conflicted = wgit("merge", main_sha, capture=True)
        self.assertNotEqual(conflicted.returncode, 0)
        (work / "track").write_text("merged")
        wgit("add", "track")
        wgit("commit", "-q", "--no-edit")
        wgit("push", "-q", "origin", "HEAD:refs/pull/30/head")

        self.manifest["pull_requests"] = [{"number": 30}]
        self.assemble()
        self.assertEqual((self.output / "source/track").read_text(), "merged")
        record = json.loads((self.output / "revisions.json").read_text())
        pr_record = record["pull_requests"][0]
        self.assertEqual(pr_record["requested_method"], "auto")
        self.assertEqual(pr_record["method"], "merge")
        self.assertEqual(len(pr_record["preserved_merge_commits"]), 1)

    def test_dependency_order_before_checkout(self):
        self.manifest["pull_requests"] = [{"number": 20, "depends_on": [10]}, {"number": 10}]
        with self.assertRaises(ValueError):
            self.assemble()
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
