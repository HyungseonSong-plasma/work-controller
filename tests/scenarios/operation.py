"""Operation scenarios and fixed mocked identity adapter."""
import json
import os
import subprocess
import unittest
from unittest.mock import patch
from controller import decision_engine, executor, operation
from controller.operation import COMMAND, run, summary, request_identity, comment_request


def identity_case(event=None, current_issue=None, current_comment=None, actor="owner", base=None):
    # The fixture patches the exact read boundaries; JSON cannot select a patch target.
    return CommentRequestTests().identity(event, current_issue, current_comment, actor, base)


class OperationTests(unittest.TestCase):
    repo = "owner/repo"
    plan = {"title": "change", "body": "example", "files": []}

    def report(self, action="PLAN_WORK", kind="Implementation"):
        return {"repository": self.repo, "mode": "read-only", "works": [
            {"work": 4, "work_type": kind, "actions": [{"action": action}]},
            {"work": 5, "work_type": "Implementation", "actions": [{"action": "WAIT_CI"}]},
        ], "unassigned_prs": [{"pr": 8, "references": [], "action": "FIX_WORK_REFERENCE"}]}

    def test_report_only(self):
        with patch.object(decision_engine, "discover", return_value=self.report()) as discover, patch.object(executor, "run") as publish:
            result = run(self.repo)
            self.assertEqual(result["state"], "REPORTED")
            self.assertIsNone(result["execution"])
            self.assertIn("Work #4", summary(result))
            self.assertIn("WAIT_CI", summary(result))
            self.assertIn("PR #8", summary(result))
            discover.assert_called_once_with(self.repo)
            publish.assert_not_called()

    def test_dispatch_and_dry_run(self):
        for execute, digest, state in [(False, None, "READY"), (True, "reviewed", "PUBLISHED")]:
            with patch.object(decision_engine, "discover", return_value=self.report()) as discover, patch.object(executor, "run", return_value={"state": state}) as publish:
                result = run(self.repo, 4, self.plan, execute, digest)
                self.assertEqual(result["state"], state)
                self.assertEqual(len(result["discovery"]["works"]), 2)
                discover.assert_called_once_with(self.repo)
                publish.assert_called_once_with(self.repo, 4, self.plan, execute, digest)

    def test_blocked_and_ambiguous(self):
        duplicate = self.report()
        duplicate["works"].append(duplicate["works"][0])
        multiple = self.report()
        multiple["works"][0]["actions"].append({"action": "HUMAN_REVIEW"})
        orphan = self.report()
        orphan["unassigned_prs"][0]["references"] = [4, 7]
        reports = [duplicate, multiple, orphan, self.report("WAIT_CI"),
                   self.report("WAIT_MERGE_GATE"), self.report("REVIEW_MERGE"),
                   self.report("PLAN_WORK", "Read-only")]
        for report in reports:
            with patch.object(decision_engine, "discover", return_value=report), patch.object(executor, "run") as publish:
                result = run(self.repo, 4, self.plan, True, "reviewed")
                self.assertEqual(result["state"], "HUMAN_REVIEW")
                publish.assert_not_called()
        with patch.object(decision_engine, "discover", return_value=self.report()), patch.object(executor, "run") as publish:
            self.assertEqual(run(self.repo, 99, self.plan)["state"], "HUMAN_REVIEW")
            publish.assert_not_called()

    def test_failures_and_explicit_arguments(self):
        with patch.object(decision_engine, "discover", side_effect=RuntimeError("API unavailable")), patch.object(executor, "run") as publish:
            self.assertEqual(run(self.repo, 4, self.plan)["state"], "HUMAN_REVIEW")
            publish.assert_not_called()
        with patch.object(decision_engine, "discover", return_value=self.report()), patch.object(executor, "run", return_value={"state": "HUMAN_REVIEW", "phase": "create_pr"}):
            self.assertEqual(run(self.repo, 4, self.plan, True, "reviewed")["execution"]["phase"], "create_pr")
        with patch.object(decision_engine, "discover") as discover:
            for args in [(4, None), (None, self.plan), (4, self.plan, True), (None, None, True, "reviewed")]:
                with self.assertRaises(ValueError):
                    run(self.repo, *args)
            discover.assert_not_called()



class CommentRequestTests(unittest.TestCase):
    repo = "owner/repo"
    sha = "a" * 40
    user = {"login": "owner", "id": 12}
    issue = {"number": 4, "state": "open",
             "body": "### Work type\n\nRead-only\n\n### Objective\n\nCheck X\n\n### Scope\n\n#### Constraints\n\n- Read only\n\n#### Actions\n\n- Check X\n\n### Acceptance criteria\n\n- Report"}
    comment = {"id": 51, "user": user, "body": COMMAND,
               "issue_url": "https://api.github.com/repos/owner/repo/issues/4",
               "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z"}

    def event(self):
        return {"action": "created", "repository": {"full_name": self.repo},
                "issue": dict(self.issue), "comment": dict(self.comment), "sender": self.user}

    def identity(self, event=None, current_issue=None, current_comment=None, actor="owner", base=None):
        with patch.object(operation, "api", side_effect=[
            {"commit": {"sha": base or self.sha}},
            self.issue if current_issue is None else current_issue,
            self.comment if current_comment is None else current_comment,
        ]), patch.object(operation, "repository_owner", return_value="owner"):
            return request_identity(self.repo, event or self.event(), self.sha, actor, 99, 1)

    def test_fail_closed_and_read_only_dispatch(self):
        env = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "issue_comment",
               "GITHUB_REF": "refs/heads/main", "GITHUB_REPOSITORY": self.repo,
               "GITHUB_SHA": self.sha, "GITHUB_EVENT_PATH": "event.json",
               "GITHUB_ACTOR": "owner", "GITHUB_RUN_ID": "99", "GITHUB_RUN_ATTEMPT": "1"}
        identity = self.identity()
        result = {"repository": self.repo, "state": "REPORTED", "discovery": None, "execution": None}
        from unittest.mock import mock_open
        with patch.dict(os.environ, env, clear=True), patch.object(operation.subprocess, "run",
                return_value=subprocess.CompletedProcess([], 0, self.sha + "\n")), \
                patch("builtins.open", mock_open(read_data=json.dumps(self.event()))), \
                patch.object(operation, "request_identity", return_value=identity) as check, \
                patch.object(operation, "run", return_value=dict(result)) as cycle, \
                patch.object(executor, "run") as publish:
            actual = comment_request(self.repo)
            self.assertEqual(actual["request"], identity)
            self.assertIn("comment 51, run 99, attempt 1", summary(actual))
            cycle.assert_called_once_with(self.repo)
            publish.assert_not_called()
            cycle.reset_mock()
            check.side_effect = RuntimeError("API unavailable")
            with self.assertRaises(RuntimeError):
                comment_request(self.repo)
            cycle.assert_not_called()
        with patch.dict(os.environ, {}, clear=True), patch.object(operation, "run") as cycle:
            with self.assertRaises(ValueError):
                comment_request(self.repo)
            cycle.assert_not_called()


    def test_review_commands_and_no_write(self):
        from controller import review
        from validation import merge, completion
        from validation.model import digest
        for command in ("/review merge snapshot 0", "/review completion snapshot ", "/review merge snapshot 4; echo x", "/review execute 4", "/review completion snapshot\n"):
            with self.assertRaises(ValueError):
                review.parse_command(command)
        identity = self.identity()
        data = {"work": 4, "base": self.sha, "head": "b"*40}
        with patch.object(review, "current_main"), patch.object(merge, "read_snapshot", return_value=(data, {})), patch.object(merge, "verify_full", return_value=data) as full, patch.object(merge, "merge_approved") as write, patch.object(completion, "approved_close") as close:
            result = review.preflight(self.repo, identity, "/review merge snapshot 5")
            self.assertEqual(result["request"], dict(identity, command="/review merge snapshot 5", pr=5))
            self.assertEqual(result["review_digest"], digest(data))
            self.assertIsNone(result["execution"])
            result = review.preflight(self.repo, identity, "/review merge verify 5 " + digest(data) + " " + data["head"])
            self.assertEqual(result["state"], "VERIFIED")
            full.assert_called_once_with(self.repo, 5, digest(data), data["head"], expected_work=4)
            with self.assertRaises(ValueError):
                review.preflight(self.repo, dict(identity, work=99), "/review merge snapshot 5")
            with self.assertRaises(ValueError):
                review.preflight(self.repo, dict(identity, base="c"*40), "/review merge snapshot 5")
            write.assert_not_called()
            close.assert_not_called()

    def test_review_request_and_manual_boundary(self):
        from controller import review
        from validation import merge, completion
        command = "/review completion snapshot"
        event = self.event()
        event["comment"]["body"] = command
        identity = self.identity()
        with patch.object(operation, "event_context", return_value=(event, self.sha, "owner", 99, 1)), patch.object(operation, "request_identity", return_value=identity) as check, patch.object(review, "preflight", return_value={"state": "SNAPSHOT"}) as preflight:
            self.assertEqual(review.comment_request(self.repo), {"state": "SNAPSHOT"})
            self.assertEqual(check.call_count, 2)
            check.assert_called_with(self.repo, event, self.sha, "owner", 99, 1, command=command)
            check.side_effect = ValueError("edited or unauthorized")
            preflight.reset_mock()
            with self.assertRaises(ValueError):
                review.comment_request(self.repo)
            preflight.assert_not_called()
        manual = {"repository": {"full_name": self.repo}, "ref": "main", "sender": self.user}
        with patch.object(review, "current_main"), patch.object(review, "repository_owner", return_value="owner"), patch.dict(os.environ, {"GITHUB_TRIGGERING_ACTOR": "owner"}), patch.object(merge, "merge_approved") as write, patch.object(completion, "approved_close") as close:
            verified = review.manual_identity(self.repo, manual, self.sha, "owner", 99, 1)
            for actor, attempt in (("other", 1), ("owner", 2)):
                with self.assertRaises(ValueError):
                    review.manual_identity(self.repo, manual, self.sha, actor, 99, attempt)
            args = {"action": "close", "work": "4", "pr": "", "snapshot": "a"*64, "head": "", "evidence": ""}
            with self.assertRaises(ValueError):
                review.execute(self.repo, verified, args)
            with self.assertRaises(ValueError):
                review.execute(self.repo, verified, dict(args, action="merge", pr="5", head="bad"))
            write.assert_not_called()
            close.assert_not_called()


    def test_dispatch_optional_inputs_and_action_specific_requirements(self):
        from controller import review
        from validation import merge, completion
        identity = {"run": 99, "attempt": 1, "base": self.sha, "actor": "owner"}
        close = {"action": "close", "work": "4", "snapshot": "a"*64, "evidence": "Reviewed"}
        merge_args = {"action": "merge", "work": "4", "snapshot": "a"*64, "pr": "5", "head": "b"*40}
        merged = {"merged": True, "merge_commit_sha": "c"*40,
                  "head": {"sha": "b"*40}, "base": {"ref": "main", "repo": {"full_name": self.repo}}}
        with patch.object(review, "current_main"), patch.object(review, "api") as api, \
                patch.object(completion, "approved_close") as close_write, \
                patch.object(merge, "read_snapshot", return_value=({"work": 4, "base": self.sha}, {})), \
                patch.object(merge, "merge_approved", return_value={"sha": "c"*40}) as merge_write:
            api.return_value = {"state": "closed", "state_reason": "completed"}
            for args in (close, dict(close, pr=""), dict(close, head=""), dict(close, pr="", head="")):
                with self.subTest(close=args):
                    close_write.reset_mock()
                    self.assertEqual(review.execute(self.repo, identity, args)["state"], "CLOSED")
                    close_write.assert_called_once_with(self.repo, 4, "a"*64, "Reviewed", close=True)
            merge_write.assert_not_called()
            close_write.reset_mock()
            api.return_value = merged
            for args in (merge_args, dict(merge_args, evidence="")):
                with self.subTest(merge=args):
                    merge_write.reset_mock()
                    self.assertEqual(review.execute(self.repo, identity, args)["state"], "MERGED")
                    merge_write.assert_called_once_with(self.repo, 5, "a"*64, "b"*40, expected_work=4)
            close_write.assert_not_called()
            merge_write.reset_mock()
            close_write.reset_mock()
            api.reset_mock()
            invalid = [None, [], "", dict(close, unknown=""), dict(close, evidence=None),
                       dict(close, work=4), dict(close, pr="5"), dict(close, head="b"*40),
                       dict(close, evidence=" "), dict(merge_args, evidence="not allowed"),
                       dict(merge_args, pr="0"), dict(merge_args, head=""), dict(close, action="other"),
                       dict(close, snapshot="bad")]
            invalid.extend({k: v for k, v in close.items() if k != missing}
                           for missing in ("action", "work", "snapshot", "evidence"))
            invalid.extend({k: v for k, v in merge_args.items() if k != missing}
                           for missing in ("pr", "head"))
            for args in invalid:
                with self.subTest(invalid=args), self.assertRaises(ValueError):
                    review.execute(self.repo, identity, args)
            close_write.assert_not_called()
            merge_write.assert_not_called()
            api.assert_not_called()

    def test_execute_request_accepts_omitted_optional_inputs(self):
        from controller import review
        from validation import completion
        inputs = {"action": "close", "work": "4", "snapshot": "a"*64, "evidence": "Reviewed"}
        event = {"repository": {"full_name": self.repo}, "ref": "main", "sender": self.user, "inputs": inputs}
        with patch.object(operation, "event_context", return_value=(event, self.sha, "owner", 99, 1)) as context, \
                patch.object(review, "current_main"), patch.object(review, "repository_owner", return_value="owner"), \
                patch.dict(os.environ, {"GITHUB_TRIGGERING_ACTOR": "owner"}), \
                patch.object(completion, "approved_close") as close, \
                patch.object(review, "api", return_value={"state": "closed", "state_reason": "completed"}):
            result = review.execute_request(self.repo)
            context.assert_called_once_with(self.repo, "workflow_dispatch")
            close.assert_called_once_with(self.repo, 4, "a"*64, "Reviewed", close=True)
            self.assertEqual(result["state"], "CLOSED")
            self.assertEqual(result["request"], {"run": 99, "attempt": 1, "base": self.sha, "actor": "owner"})
            self.assertNotIn("pr", inputs)
            self.assertNotIn("head", inputs)


    def test_merge_comment_full_verifier(self):
        from controller import review
        from validation import merge
        from validation.model import digest
        identity = self.identity()
        data = {"work":4, "base":self.sha, "head":"b"*40}
        command = "/review merge verify 5 " + digest(data) + " " + data["head"]
        event = self.event()
        event["comment"]["body"] = command
        with patch.object(operation, "event_context", return_value=(event,self.sha,"owner",99,1)), patch.object(operation, "request_identity", return_value=identity) as request, patch.object(review,"current_main"), patch.object(merge,"verify_full",return_value=data) as full, patch.object(merge,"merge_approved") as write:
            result = review.comment_request(self.repo)
            self.assertEqual(result["state"], "VERIFIED")
            self.assertIsNone(result["execution"])
            self.assertEqual(request.call_count, 2)
            full.assert_called_once_with(self.repo,5,digest(data),data["head"],expected_work=4)
            write.assert_not_called()
            request.side_effect = [identity, ValueError("request edited")]
            with self.assertRaises(ValueError):
                review.comment_request(self.repo)
            write.assert_not_called()
            request.side_effect = None
            full.side_effect = ValueError("required check failed")
            with self.assertRaises(ValueError):
                review.comment_request(self.repo)
            write.assert_not_called()


    def test_delegation_grammar_and_disabled(self):
        from controller import review
        merge_text = "/execute-review merge 101 102 5 " + "a"*64 + " " + "b"*40
        close_text = "/execute-review close 101 102 " + "a"*64 + "\nEvidence: Reviewed"
        self.assertEqual(review.parse_execution(merge_text, 4)[2]["pr"], "5")
        self.assertEqual(review.parse_execution(close_text, 4)[2]["evidence"], "Reviewed")
        for bad in (merge_text + " ", merge_text.replace(" 101 ", " 0 "), close_text + "\n",
                    close_text.replace("Reviewed", " "), close_text.replace("Reviewed", "\tbad"),
                    "/execute-review close 101 102 " + "a"*64):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                review.parse_execution(bad, 4)
        with patch.dict(os.environ, {}, clear=True), patch.object(operation, "event_context") as event, \
                patch.object(review, "execute") as write:
            with self.assertRaisesRegex(ValueError, "disabled"):
                review.delegated_request(self.repo)
            event.assert_not_called()
            write.assert_not_called()

    def test_delegated_request_boundary_and_both_actions(self):
        from controller import review
        identity = self.identity()
        commands = (("/execute-review merge 101 102 5 " + "a"*64 + " " + "b"*40, "merge"),
                    ("/execute-review close 101 102 " + "a"*64 + "\nEvidence: Reviewed", "close"))
        for command, action in commands:
            event = self.event()
            event["comment"]["body"] = command
            with patch.dict(os.environ, {"AGENT_REVIEW_DELEGATION": "v1", "REVIEW_ACTION": action,
                                        "GITHUB_TRIGGERING_ACTOR": "owner", "GITHUB_EVENT_NAME": "issue_comment"}, clear=True), \
                    patch.object(operation, "event_context", return_value=(event, self.sha, "owner", 99, 1)) as context, \
                    patch.object(operation, "request_identity", return_value=identity) as check, \
                    patch.object(review, "repository_owner", return_value="owner"), \
                    patch.object(review, "verified_reference", return_value="2026-01-01T00:00:00Z") as verified, \
                    patch.object(review, "guard_prior_dispatches") as replay, \
                    patch.object(review, "execute", return_value={"state": "MERGED" if action == "merge" else "CLOSED"}) as write:
                self.assertIn(review.execute_request(self.repo)["state"], ("MERGED", "CLOSED"))
                self.assertEqual(verified.call_count, 2)
                self.assertEqual(check.call_count, 2)
                replay.assert_called_once()
                write.assert_called_once()
                self.assertEqual(write.call_args.args[1]["review_job"], 102)
                write.reset_mock()
                for target in (verified, replay):
                    target.side_effect = ValueError("blocked")
                    with self.assertRaises(ValueError):
                        review.execute_request(self.repo)
                    write.assert_not_called()
                    target.side_effect = None
                check.side_effect = ValueError("edited or unauthorized")
                with self.assertRaises(ValueError):
                    review.execute_request(self.repo)
                write.assert_not_called()
                check.side_effect = None
                context.return_value = (event, self.sha, "owner", 99, 2)
                with self.assertRaises(ValueError):
                    review.execute_request(self.repo)
                write.assert_not_called()
                context.return_value = (event, self.sha, "owner", 99, 1)
                with patch.dict(os.environ, {"REVIEW_ACTION": "other"}), self.assertRaises(ValueError):
                    review.execute_request(self.repo)
                write.assert_not_called()

    def test_delegated_verified_reference_and_artifact_binding(self):
        from datetime import datetime, timezone
        from controller import review
        from validation.model import digest
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        identity = dict(self.identity(), comment=52)
        data = {"repository": self.repo, "work": 4, "pr": 5, "base": self.sha, "head": "b"*40}
        approved = digest(data)
        inputs = {"action": "merge", "work": "4", "pr": "5", "snapshot": approved, "head": "b"*40}
        command = "/review merge verify 5 " + approved + " " + "b"*40
        run = {"id": 101, "path": ".github/workflows/review-preflight.yml", "event": "issue_comment",
               "head_sha": self.sha, "head_branch": "main", "status": "completed", "conclusion": "success",
               "actor": {"login": "owner"}, "run_attempt": 1, "created_at": now}
        job = {"id": 102, "run_id": 101, "run_attempt": 1, "name": "preflight",
               "head_sha": self.sha, "status": "completed", "conclusion": "success", "completed_at": now}
        report = {"repository": self.repo, "state": "VERIFIED", "mode": "read-only", "execution": None,
                  "blockers": [], "review_digest": approved, "snapshot": data,
                  "request": {"work": 4, "pr": 5, "run": 101, "attempt": 1, "base": self.sha,
                              "command": command, "comment": 51}}
        original = dict(self.comment, body=command, created_at=now, updated_at=now)
        args = (self.repo, identity, 101, 102, inputs, now, "owner")
        with patch.object(review, "api", side_effect=[run, {"total_count": 1, "jobs": [job]}, original]), \
                patch.object(review, "read_review_artifact", return_value=report):
            self.assertEqual(review.verified_reference(*args), now)
        for bad_run in (dict(run, head_sha="c"*40), dict(run, conclusion="failure"),
                        dict(run, path="other"), dict(run, event="workflow_dispatch")):
            with patch.object(review, "api", return_value=bad_run), self.assertRaises(ValueError):
                review.verified_reference(*args)
        for bad_job in (dict(job, run_attempt=2), dict(job, completed_at="2000-01-01T00:00:00Z"),
                        dict(job, id=103), dict(job, conclusion="failure")):
            with patch.object(review, "api", side_effect=[run, {"total_count": 1, "jobs": [bad_job]}]), self.assertRaises(ValueError):
                review.verified_reference(*args)
        for bad in (dict(report, state="SNAPSHOT"), dict(report, execution={}), dict(report, blockers=["bad"]),
                    dict(report, request=dict(report["request"], work=9)),
                    dict(report, request=dict(report["request"], attempt=2)),
                    dict(report, request=dict(report["request"], comment=52)),
                    dict(report, snapshot=dict(data, head="c"*40))):
            with patch.object(review, "api", side_effect=[run, {"total_count": 1, "jobs": [job]}]), \
                    patch.object(review, "read_review_artifact", return_value=bad), self.assertRaises(ValueError):
                review.verified_reference(*args)
        with patch.object(review, "api", side_effect=[run, {"total_count": 1, "jobs": [job]},
                                                         dict(original, updated_at="2000-01-01T00:00:00Z")]), \
                patch.object(review, "read_review_artifact", return_value=report), self.assertRaises(ValueError):
            review.verified_reference(*args)
    def test_review_artifact_archive_and_metadata(self):
        from datetime import datetime, timedelta, timezone
        import hashlib
        import io
        import zipfile
        from controller import review

        def pack(files):
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for name, value in files:
                    archive.writestr(name, value)
            return stream.getvalue()

        def checksum(raw):
            return "sha256:" + hashlib.sha256(raw).hexdigest()

        report = {"state": "VERIFIED", "request": {"run": 101, "attempt": 2}}
        raw = pack([("review.json", json.dumps(report))])
        self.assertEqual(review.decode_review_archive(raw, checksum(raw)), report)
        for bad in (b"not zip", pack([("../review.json", "{}")]),
                    pack([("review.json", "{}"), ("extra.json", "{}")]),
                    pack([("review.json", "[]")]), pack([("review.json", "not json")]),
                    pack([("review.json", '{"a":1,"a":2}')]),
                    pack([("review.json", '{"a":NaN}')]),
                    pack([("review.json", "x"*(review.MAX_REVIEW_JSON+1))])):
            with self.subTest(size=len(bad)), self.assertRaises(ValueError):
                review.decode_review_archive(bad, checksum(bad))
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            review.decode_review_archive(raw, "sha256:"+"0"*64)
        with self.assertRaisesRegex(ValueError, "size invalid"):
            review.decode_review_archive(b"x"*(review.MAX_REVIEW_ARCHIVE+1), checksum(raw))

        expires = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        run = {"id": 101, "run_attempt": 2, "head_sha": self.sha,
               "repository": {"id": 7}, "head_repository": {"id": 7}}
        item = {"id": 303, "name": "review-evidence-101-2", "size_in_bytes": len(raw),
                "digest": checksum(raw), "expired": False, "expires_at": expires,
                "workflow_run": {"id": 101, "head_sha": self.sha, "head_branch": "main",
                                 "repository_id": 7, "head_repository_id": 7}}
        def listing(entries):
            return {"total_count": len(entries), "artifacts": entries}

        with patch.object(review, "api", return_value=listing([dict(item, name="review-evidence-101-1"), item])) as api, \
                patch.object(review, "download_review_archive", return_value=raw) as download:
            self.assertEqual(review.read_review_artifact(self.repo, run), report)
            api.assert_called_once_with("repos/owner/repo/actions/runs/101/artifacts?per_page=100")
            download.assert_called_once_with(self.repo, 303)
        for bad in (listing([]), listing([item, item]), listing([dict(item, name="review-evidence-101-1")]),
                    listing([dict(item, expired=True)]), listing([dict(item, expires_at="2000-01-01T00:00:00Z")]),
                    listing([dict(item, digest=None)]), listing([dict(item, size_in_bytes=review.MAX_REVIEW_ARCHIVE+1)]),
                    listing([dict(item, workflow_run=dict(item["workflow_run"], id=999))]),
                    listing([dict(item, workflow_run=dict(item["workflow_run"], head_sha="c"*40))]),
                    listing([dict(item, workflow_run=dict(item["workflow_run"], repository_id=8))]),
                    {"total_count": 2, "artifacts": [item]}):
            with patch.object(review, "api", return_value=bad), \
                    patch.object(review, "download_review_archive") as download:
                with self.assertRaises(ValueError):
                    review.read_review_artifact(self.repo, run)
                download.assert_not_called()
        with patch.object(review, "api", side_effect=subprocess.CalledProcessError(1, ["gh"])), \
                self.assertRaisesRegex(ValueError, "listing failed"):
            review.read_review_artifact(self.repo, run)
        with patch.object(review, "api", return_value=listing([item])), \
                patch.object(review, "download_review_archive", side_effect=ValueError("download failed")), \
                self.assertRaisesRegex(ValueError, "download failed"):
            review.read_review_artifact(self.repo, run)

    def test_review_artifact_download_no_token_forwarding(self):
        import io
        from unittest.mock import MagicMock
        from controller import review
        from urllib.error import HTTPError

        def error(code, location=None):
            return HTTPError("https://api.github.com", code, "test",
                             {"Location": location} if location else {}, io.BytesIO())

        signed = "https://example.blob.core.windows.net/path?sig=private"
        response = MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.read.return_value = b"archive"
        with patch.dict(os.environ, {"GH_TOKEN": "private-token"}, clear=True), \
                patch.object(review.http_request, "build_opener") as build:
            opener = build.return_value
            opener.open.side_effect = [error(302, signed), response]
            self.assertEqual(review.download_review_archive(self.repo, 303), b"archive")
            first, second = [call.args[0] for call in opener.open.call_args_list]
            self.assertEqual(first.full_url, "https://api.github.com/repos/owner/repo/actions/artifacts/303/zip")
            self.assertEqual(first.get_header("Authorization"), "Bearer private-token")
            self.assertEqual(second.full_url, signed)
            self.assertIsNone(second.get_header("Authorization"))
            response.read.assert_called_once_with(review.MAX_REVIEW_ARCHIVE+1)
            for bad, message in (([error(403)], "API failed"), ([error(302, "http://example.blob.core.windows.net/a")], "redirect"),
                                 ([error(302, "https://example.org/a")], "redirect"),
                                 ([error(302, signed), error(404)], "storage failed"),
                                 ([error(302, signed), TimeoutError()], "storage transport failed")):
                opener.open.side_effect = bad
                with self.assertRaisesRegex(ValueError, message) as failure:
                    review.download_review_archive(self.repo, 303)
                self.assertNotIn("private", str(failure.exception))
        with patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(ValueError, "GH_TOKEN"):
            review.download_review_archive(self.repo, 303)

    def test_delegated_replay_guard(self):
        from controller import review
        identity = self.identity()
        now = "2026-01-01T00:00:05Z"
        current = {"id": 99, "run_attempt": 1, "created_at": now}
        previous = {"id": 98, "status": "completed", "created_at": "2026-01-01T00:00:04Z"}
        history = {"total_count": 2, "workflow_runs": [current, previous]}
        with patch.object(review, "api", side_effect=[history, {"total_count": 2, "jobs": [
                {"conclusion": "skipped"}, {"conclusion": "skipped"}]}]):
            review.guard_prior_dispatches(self.repo, identity, "2026-01-01T00:00:00Z")
        for entries in ([{"conclusion": "success"}], [{"conclusion": "failure"}], []):
            with patch.object(review, "api", side_effect=[history, {"total_count": len(entries), "jobs": entries}]), self.assertRaises(ValueError):
                review.guard_prior_dispatches(self.repo, identity, "2026-01-01T00:00:00Z")
        for bad in (dict(history, total_count=3), dict(history, workflow_runs=[previous], total_count=1),
                    dict(history, workflow_runs=[current, dict(previous, status="in_progress")])):
            with patch.object(review, "api", return_value=bad), self.assertRaises(ValueError):
                review.guard_prior_dispatches(self.repo, identity, "2026-01-01T00:00:00Z")


    def test_live_repository_owner_identity(self):
        from validation import model
        meta = {"full_name":self.repo,"default_branch":"main","owner":{"login":"owner","id":12,"type":"User"}}
        with patch.object(model,"api",return_value=meta):
            self.assertEqual(model.repository_owner(self.repo),"owner")
        for changed in (dict(meta,full_name="other/repo"),dict(meta,default_branch="other"),dict(meta,owner={"login":"other","id":13,"type":"User"}),dict(meta,owner={"login":"owner","id":0,"type":"User"})):
            with patch.object(model,"api",return_value=changed),self.assertRaises(ValueError):
                model.repository_owner(self.repo)
