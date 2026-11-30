"""Standalone installed-package contract; no network calls or remote writes."""

import importlib
import importlib.metadata as metadata
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from work.libs.frame import FrameContract, Registry
from work.libs.github import GitHubClient, PushRunKey, WorkflowRegistry, find_push_run

PROVIDER_SHA = "699cca4cbb30e5196539a97d13a687b00e315827"
PROVIDER_URL = "https://github.com/HyungseonSong-plasma/work.git"


class InstalledPackageContract(unittest.TestCase):
    def test_provenance(self):
        self.assertNotEqual(sys.prefix, sys.base_prefix, "Require isolated venv")
        root = Path(sys.prefix).resolve()
        workspace = Path(os.environ["GITHUB_WORKSPACE"]).resolve()
        for name in ("work", "work.libs.github", "app", "controller", "validation"):
            module = importlib.import_module(name)
            path = Path(module.__file__).resolve()
            self.assertTrue(path.is_relative_to(root), (name, path))
            self.assertFalse(path.is_relative_to(workspace), (name, path))
            print(f"INSTALLED_IMPORT {name} {path}")
        provider = metadata.distribution("work-framework")
        self.assertEqual(provider.version, "0.1.0.dev0")
        source = json.loads(provider.read_text("direct_url.json"))
        self.assertEqual(source["url"], PROVIDER_URL)
        vcs = source["vcs_info"]
        self.assertEqual(vcs["vcs"], "git")
        self.assertEqual(vcs["requested_revision"], PROVIDER_SHA)
        self.assertEqual(vcs["commit_id"], PROVIDER_SHA)
        self.assertEqual(metadata.version("work-controller"), "0.1.0.dev0")
        print("PROVIDER_PROVENANCE", json.dumps(source, sort_keys=True))

    def test_transport_mocked_get(self):
        requests = []

        def send(request, timeout):
            requests.append((request, timeout))
            return io.BytesIO(b'{"id": 17}')

        with patch.dict(os.environ, {"GITHUB_API_URL": "https://api.github.com",
                                     "GH_TOKEN": "fixture-not-a-token"}):
            self.assertEqual(GitHubClient(send=send).request("GET", "repos/example/test"),
                             {"id": 17})
        self.assertEqual(len(requests), 1)
        request, timeout = requests[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.full_url, "https://api.github.com/repos/example/test")
        self.assertIsNone(request.data)
        self.assertEqual(timeout, 30)

    def test_ordered_lifecycle_and_registry(self):
        trace = []
        frame = FrameContract(("prepare", "confirm")).bind(
            confirm=lambda value: trace.append("confirm") or value * 2,
            prepare=lambda value: trace.append("prepare") or value + 1,
        )
        self.assertEqual(frame.execute(3), 8)
        self.assertEqual(trace, ["prepare", "confirm"])
        registry = Registry()
        registry.add("one", 1, duplicate="duplicate")
        self.assertEqual(registry.resolve("one", unknown="missing"), 1)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            registry.add("one", 2, duplicate="duplicate")
        routes = WorkflowRegistry()
        routes.register(("pr_merge.py", "branch_delete.py"), "serial_run.yml")
        self.assertEqual(routes.resolve(("pr_merge.py", "branch_delete.py")), "serial_run.yml")
        with self.assertRaises(ValueError):
            routes.resolve(("branch_delete.py", "pr_merge.py"))

    def test_exact_run_lookup_and_ambiguity(self):
        key = PushRunKey("example/test", 17, "serial_run.yml", "run/serial/fixture",
                         "a" * 40)
        identity = {"id": 17, "full_name": "example/test"}
        run = {"id": 42, "workflow_id": 9, "repository": identity,
               "head_repository": identity, "path": ".github/workflows/serial_run.yml",
               "head_branch": key.branch, "head_sha": key.head_sha,
               "event": "push", "run_attempt": 1}
        calls = []

        def api(method, endpoint):
            self.assertEqual(method, "GET")
            calls.append(endpoint)
            if len(calls) == 1:
                self.assertIn("head_sha=" + key.head_sha, endpoint)
                return {"total_count": 1, "workflow_runs": [run]}
            self.assertEqual(endpoint, "repos/example/test/actions/runs/42")
            return run

        self.assertEqual(find_push_run(api, key), run)
        self.assertEqual(len(calls), 2)
        self.assertIsNone(find_push_run(lambda m, e: {"total_count": 0, "workflow_runs": []}, key))
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            find_push_run(lambda m, e: {"total_count": 2, "workflow_runs": [run, run]}, key)
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            find_push_run(lambda m, e: {"total_count": 1, "workflow_runs":
                          [dict(run, run_attempt=2)]}, key)


if __name__ == "__main__":
    unittest.main(verbosity=2)
