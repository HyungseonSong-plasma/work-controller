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


class ConsumerTransportContract(unittest.TestCase):
    def test_json_request_binding(self):
        from validation import model
        env = {"GITHUB_API_URL": "https://api.github.com", "GH_TOKEN": "fixture"}
        calls = []

        def send(request, timeout):
            calls.append((request, timeout))
            return io.BytesIO(b'{"id": 17}')

        with patch.dict(os.environ, env, clear=True), patch.object(model, "CLIENT", GitHubClient(send=send)), patch.object(model.subprocess, "run") as cli:
            for method, payload in (("GET", None), ("POST", {"body": "x\n=y"}),
                                    ("PUT", {"sha": "a"*40, "merge_method": "squash"}),
                                    ("PATCH", {"state": "closed", "state_reason": "completed"})):
                self.assertEqual(model.api("repos/example/test", method=method, payload=payload), {"id":17})
                request, timeout = calls[-1]
                self.assertEqual(request.get_method(), method)
                self.assertEqual(request.full_url, "https://api.github.com/repos/example/test")
                self.assertEqual(json.loads(request.data) if request.data is not None else None, payload)
                self.assertEqual(timeout, 30)
            self.assertEqual(len(calls), 4)
            cli.assert_not_called()

    def test_transport_errors_no_retry(self):
        from validation import model
        from urllib.error import HTTPError, URLError
        env = {"GITHUB_API_URL": "https://api.github.com", "GH_TOKEN": "fixture"}
        for error, message in ((HTTPError("https://api.github.com",403,"denied",None,None),"HTTP 403"),
                               (HTTPError("https://api.github.com",404,"missing",None,None),"HTTP 404"),
                               (URLError("offline"),"URLError"),
                               (json.JSONDecodeError("bad","",0),"JSONDecodeError")):
            with self.subTest(message=message), patch.dict(os.environ, env, clear=True), patch.object(model.CLIENT,"request",side_effect=error) as call, patch.object(model.subprocess,"run") as cli:
                with self.assertRaisesRegex(ValueError,message):
                    model.api("repos/example/test",method="POST",payload={"body":"fixture"})
                call.assert_called_once()
                cli.assert_not_called()
        with patch.dict(os.environ, env, clear=True), patch.object(model.CLIENT,"request",return_value=None) as call:
            with self.assertRaisesRegex(ValueError,"Expected JSON"):
                model.api("repos/example/test")
            call.assert_called_once()

    def test_invalid_request_stops_before_transport(self):
        from validation import model
        env = {"GITHUB_API_URL": "https://api.github.com", "GH_TOKEN": "fixture"}
        with patch.dict(os.environ, env, clear=True), patch.object(model.CLIENT,"request") as call:
            for path, method, payload in (("https://example.test","GET",None),
                                          ("repos/example/test","DELETE",None),
                                          ("repos/example/test","GET",{}),
                                          ("repos/example/test","POST",None)):
                with self.assertRaises(ValueError):
                    model.api(path,method=method,payload=payload)
            call.assert_not_called()
        with patch.dict(os.environ, {}, clear=True), patch.object(model.CLIENT,"request") as call:
            with self.assertRaisesRegex(ValueError,"GH_TOKEN"):
                model.api("repos/example/test")
            call.assert_not_called()

    def test_unmigrated_pagination_is_explicit(self):
        from validation import model
        import subprocess
        with patch.object(model.subprocess,"run",return_value=subprocess.CompletedProcess([],0,'[[{"id":1}],[{"id":2}]]')) as cli, patch.object(model.CLIENT,"request") as request:
            self.assertEqual(model.pages("repos/example/test/issues"),[{"id":1},{"id":2}])
            cli.assert_called_once_with(["gh","api","--hostname","github.com","repos/example/test/issues","--paginate","--slurp"],check=True,capture_output=True,text=True)
            request.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
