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
        def commit(ref, mark, path, content, parent=None):
            result = (
                f"commit {ref}\nmark :{mark}\n"
                f"committer Fixture <test@localhost> {1700000000 + mark} +0000\n"
                "data 4\ntest\n"
            )
            if parent is not None:
                result += f"from :{parent}\n"
            return result + f"M 100644 inline {path}\ndata {len(content)}\n{content}\n\n"

        history = (
            commit("refs/heads/main", 1, "track", "base")
            + commit("refs/pull/10/head", 2, "track", "first", parent=1)
            + commit("refs/pull/20/head", 3, "track", "second", parent=1)
            + commit("refs/heads/main", 4, "main-advance", "main", parent=1)
        )
        subprocess.run(
            ["git", "-C", self.upstream, "fast-import", "--quiet"],
            input=history, text=True, check=True, env={**os.environ, "GIT_PAGER": "cat"},
        )

    def assemble(self):
        integrate(self.manifest, self.output, str(self.upstream))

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
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            self.assemble()
        self.assertIn("CONFLICT", failure.exception.output)
        record = json.loads((self.output / "revisions.json").read_text())
        self.assertEqual([pr["number"] for pr in record["pull_requests"]], [10, 20])
        self.assertNotIn("tree", record)

    def test_dependency_order_before_checkout(self):
        self.manifest["pull_requests"] = [{"number": 20, "depends_on": [10]}, {"number": 10}]
        with self.assertRaises(ValueError):
            self.assemble()
        self.assertFalse(self.output.exists())
