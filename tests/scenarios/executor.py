"""Executor scenarios: all publication calls are mocked."""
import unittest
from unittest.mock import patch
from controller import executor
from controller.executor import run, prepare


class ExecutorTests(unittest.TestCase):
    repo = "owner/repo"
    work = 4
    base = "a"*40
    tree = "b"*40
    commit = "c"*40
    issue = {"number": 4, "state": "open", "title": "Work",
             "body": "### Work type\n\nImplementation\n\n### Objective\n\nX\n\n### Scope\n\n#### Constraints\n\n- X only\n\n#### Actions\n\n- Implement X\n\n### Acceptance criteria\n\nX passes", "labels": []}

    def plan(self, path="README.md", content="new"):
        return {"title": "Change", "body": "### Work\n\nRefs #4\n\n### Changes\n\nX\n\n### Verification\n\nTests pass",
                "files": [{"path": path, "content": content}]}

    def read(self, path):
        if path.endswith("/branches/main"):
            return {"commit": {"sha": self.base, "commit": {"tree": {"sha": self.tree}}}}
        if path.endswith("/issues/4"):
            return self.issue
        if "/git/trees/" in path:
            return {"truncated": False, "tree": []}
        raise AssertionError(path)

    def test_dry_run_no_writes(self):
        for path in ("README.md", "app/cli.py", ".github/workflows/test.yml"):
            with patch.object(executor, "api", side_effect=self.read), patch.object(executor, "pages", return_value=[]), patch.object(executor, "write_json") as write:
                result = run(self.repo, self.work, self.plan(path))
                self.assertTrue(result["allowed"])
                self.assertEqual(result["state"], "READY")
                write.assert_not_called()


    def test_publish_and_stale(self):
        plan = self.plan()
        with patch.object(executor, "api",side_effect=self.read), patch.object(executor, "pages",return_value=[]):
            prepared = prepare(self.repo,self.work,plan)
            d = prepared["plan_digest"]
            branch = f"work/4-{d[:16]}"
            responses = [{"sha":self.tree},{"sha":self.commit},{"ref":"refs/heads/"+branch,"object":{"sha":self.commit}},
                         {"number":5,"head":{"sha":self.commit},"base":{"ref":"main"}}]
            with patch.object(executor, "write_json",side_effect=responses) as write:
                self.assertEqual(run(self.repo,self.work,plan,True,d)["state"],"PUBLISHED")
                self.assertEqual([c.args[0] for c in write.call_args_list],
                                 [f"repos/{self.repo}/git/trees",f"repos/{self.repo}/git/commits",f"repos/{self.repo}/git/refs",f"repos/{self.repo}/pulls"])
            with patch.object(executor, "write_json") as write:
                self.assertEqual(run(self.repo,self.work,self.plan(content="changed"),True,d)["state"],"HUMAN_REVIEW")
                write.assert_not_called()
            with patch.object(executor, "write_json",side_effect=[{"sha":self.tree},RuntimeError("failed")]) as write:
                result=run(self.repo,self.work,plan,True,d)
                self.assertEqual(result["phase"],"create_commit")
                self.assertTrue(result["partial_write_possible"])
                self.assertEqual(write.call_count,2)

    def test_recheck_drift_and_api_failure(self):
        plan = self.plan("app/cli.py")
        with patch.object(executor, "api", side_effect=self.read), patch.object(executor, "pages", return_value=[]):
            d = prepare(self.repo, self.work, plan)["plan_digest"]
            def drift(path):
                result = self.read(path)
                if path.endswith("/branches/main") and write.call_count:
                    return {"commit": {"sha": "d"*40, "commit": {"tree": self.tree}}}
                return result
            with patch.object(executor, "api", side_effect=drift), patch.object(executor, "write_json", side_effect=[{"sha":self.tree},{"sha":self.commit}]) as write:
                result = run(self.repo, self.work, plan, True, d)
                self.assertEqual(result["phase"], "pre_ref_recheck")
                self.assertEqual(write.call_count, 2)
        with patch.object(executor, "api", side_effect=RuntimeError("unavailable")), patch.object(executor, "write_json") as write:
            self.assertEqual(run(self.repo, self.work, plan)["state"], "HUMAN_REVIEW")
            write.assert_not_called()


    def test_tree_is_read_once_and_context_rechecked(self):
        plan = self.plan()
        with patch.object(executor, "api",side_effect=self.read) as read, patch.object(executor, "pages",return_value=[]):
            d = prepare(self.repo,self.work,plan)["plan_digest"]
            read.reset_mock()
            branch = f"work/4-{d[:16]}"
            with patch.object(executor, "write_json",side_effect=[{"sha":self.tree},{"sha":self.commit},
                        {"ref":"refs/heads/"+branch,"object":{"sha":self.commit}},
                        {"number":5,"head":{"sha":self.commit},"base":{"ref":"main"}}]):
                self.assertEqual(run(self.repo,self.work,plan,True,d)["state"],"PUBLISHED")
            self.assertEqual(sum("/git/trees/" in c.args[0] for c in read.call_args_list),1)
            self.assertEqual(sum(c.args[0].endswith("/branches/main") for c in read.call_args_list),3)
