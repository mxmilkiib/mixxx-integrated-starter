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
        history = ""
        for mark, ref, content in [
            (1, "refs/heads/main", "base"),
            (2, "refs/pull/10/head", "first"),
            (3, "refs/pull/20/head", "second"),
        ]:
            history += (
                f"commit {ref}\nmark :{mark}\n"
                f"committer Fixture <test@localhost> {1700000000 + mark} +0000\n"
                "data 4\ntest\n"
            )
            if mark != 1:
                history += "from :1\n"
            history += f"M 100644 inline track\ndata {len(content)}\n{content}\n\n"
        subprocess.run(
            ["git", "-C", self.upstream, "fast-import", "--quiet"],
            input=history, text=True, check=True, env={**os.environ, "GIT_PAGER": "cat"},
        )

    def assemble(self):
        integrate(self.manifest, self.output, str(self.upstream))

    def test_success_and_no_reuse(self):
        self.manifest["pull_requests"] = [{"number": 10}]
        self.assemble()
        self.assertEqual((self.output / "source/track").read_text(), "first")
        self.assertIn("tree", json.loads((self.output / "revisions.json").read_text()))
        with self.assertRaises(FileExistsError):
            self.assemble()

    def test_conflict_records_inputs_but_no_candidate(self):
        self.manifest["pull_requests"] = [{"number": 10}, {"number": 20, "depends_on": [10]}]
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            self.assemble()
        self.assertIn("could not apply", failure.exception.output)
        record = json.loads((self.output / "revisions.json").read_text())
        self.assertEqual([pr["number"] for pr in record["pull_requests"]], [10, 20])
        self.assertNotIn("tree", record)

    def test_dependency_order_before_checkout(self):
        self.manifest["pull_requests"] = [{"number": 20, "depends_on": [10]}, {"number": 10}]
        with self.assertRaises(ValueError):
            self.assemble()
        self.assertFalse(self.output.exists())
