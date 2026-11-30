"""Unified CLI. Invoke from repository root: python3 -m app.cli."""
import argparse
import json
import os
import subprocess
import sys
import unittest

from validation import issue, pr, merge, completion
from validation.model import REPO, SHA, api, digest
from validation.merge import read_snapshot, verify
from validation.completion import read_assessment, approved_close, guard_closed
from controller import cleanup, decision_engine, executor, operation, review
from controller.decision_engine import discover


def issue_command(argv):
    parser = argparse.ArgumentParser(prog="issue")
    parser.parse_args(argv)
    return int(not issue.validate(sys.stdin.read()))


def pr_command(argv):
    parser = argparse.ArgumentParser(prog="pr")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--work-number", action="store_true")
    mode.add_argument("--issue-json", type=int)
    args = parser.parse_args(argv)
    if args.work_number:
        print(pr.work_number(sys.stdin.read()))
        return 0
    problems = (pr.work_errors(args.issue_json, json.load(sys.stdin))
                if args.issue_json is not None else pr.errors(sys.stdin.read()))
    for problem in problems:
        print(problem, file=sys.stderr)
    return int(bool(problems))


def merge_command(argv):
    parser = argparse.ArgumentParser(description=None)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--approved-snapshot", help="Digest of metadata and code revision reviewed for scope and evidence")
    parser.add_argument("--expected-head")
    parser.add_argument("--merge", action="store_true", help="Explicitly request a squash merge after verification")
    args = parser.parse_args(argv)
    if not REPO.fullmatch(args.repo) or args.pr < 1:
        parser.error("Expected owner/repo and a positive PR number")
    if not args.approved_snapshot:
        if args.merge or args.expected_head:
            parser.error("Merge/verification requires an approved snapshot and expected head")
        data, _ = read_snapshot(args.repo, args.pr)
        print(json.dumps({"snapshot": data, "review_digest": digest(data)}, indent=2, ensure_ascii=False))
        return
    if not args.expected_head or not SHA.fullmatch(args.expected_head):
        parser.error("Verification requires --expected-head")
    if args.merge:
        print(json.dumps(merge.merge_approved(args.repo, args.pr, args.approved_snapshot,
                                             args.expected_head)))
    else:
        data = merge.verify_full(args.repo, args.pr, args.approved_snapshot,
                                 args.expected_head)
        print("Merge preflight passed for reviewed snapshot " + digest(data))



def completion_command(argv):
    parser = argparse.ArgumentParser(description=None)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--work", required=True, type=int)
    parser.add_argument("--approved-snapshot")
    parser.add_argument("--evidence")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--close", action="store_true")
    mode.add_argument("--guard-closed", action="store_true")
    args = parser.parse_args(argv)
    if not REPO.fullmatch(args.repo) or args.work < 1:
        parser.error("Expected owner/repo and positive issue number")
    if args.guard_closed:
        if args.approved_snapshot or args.evidence:
            parser.error("Guard mode does not accept review arguments")
        blockers = guard_closed(args.repo, args.work)
        if blockers:
            raise ValueError("; ".join(blockers))
        print("Structural completion guard passed or not applicable")
    elif args.approved_snapshot:
        approved_close(args.repo, args.work, args.approved_snapshot, args.evidence, args.close)
        print("Work completion preflight passed" + ("; closed as completed" if args.close else ""))
    else:
        if args.close or args.evidence:
            parser.error("Closure requires --approved-snapshot and --evidence")
        data, blockers = read_assessment(args.repo, args.work)
        print(json.dumps({"snapshot": data, "review_digest": digest(data), "blockers": blockers},
                         indent=2, ensure_ascii=False))
        sys.exit(bool(blockers) or data["state"] != "open")



def controller_command(argv):
    parser = argparse.ArgumentParser(description=None)
    parser.add_argument("--repo", required=True)
    args = parser.parse_args(argv)
    if not REPO.fullmatch(args.repo):
        parser.error("Expected owner/repo")
    print(json.dumps(discover(args.repo), indent=2, ensure_ascii=False))



def executor_command(argv):
    parser = argparse.ArgumentParser(prog="executor")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--work", required=True, type=int)
    parser.add_argument("--plan", required=True, help="JSON file containing title, body and files; - for stdin")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--reviewed-plan", help="Digest returned by a reviewed dry-run")
    args = parser.parse_args(argv)
    if args.execute != bool(args.reviewed_plan):
        parser.error("Execution requires --execute and --reviewed-plan; dry-run uses neither")
    if args.plan == "-":
        plan = json.load(sys.stdin)
    else:
        with open(args.plan, encoding="utf-8") as stream:
            plan = json.load(stream)
    result = executor.run(args.repo, args.work, plan, args.execute, args.reviewed_plan)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return int(result["state"] not in {"READY", "PUBLISHED"})


def executor_live_ci_command(argv):
    parser = argparse.ArgumentParser(prog="executor-live-ci")
    parser.parse_args(argv)
    from tests.live_executor import live_ci
    live_ci()
    return 0


def operation_command(argv):
    parser = argparse.ArgumentParser(prog="operation")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--work", type=int)
    parser.add_argument("--plan", help="Prepared JSON plan; - for stdin")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--reviewed-plan")
    parser.add_argument("--summary", action="store_true", help="Write GitHub Actions step summary")
    parser.add_argument("--comment-request", action="store_true", help="Validate a read-only Actions issue_comment request")
    args = parser.parse_args(argv)
    if bool(args.plan) != (args.work is not None) or args.execute != bool(args.reviewed_plan) or (args.execute and not args.plan):
        parser.error("Work and plan are paired; execute requires a reviewed plan digest")
    if args.comment_request and (args.plan or args.work is not None or args.execute or args.reviewed_plan):
        parser.error("Comment requests are read-only and cannot supply a plan")
    plan = None
    if args.plan == "-":
        plan = json.load(sys.stdin)
    elif args.plan:
        with open(args.plan, encoding="utf-8") as stream:
            plan = json.load(stream)
    if args.plan and not isinstance(plan, dict):
        parser.error("Plan must be a JSON object")
    if args.comment_request:
        result = operation.comment_request(args.repo)
    else:
        result = operation.run(args.repo, args.work, plan, args.execute, args.reviewed_plan)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if args.summary:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
            stream.write(operation.summary(result))
    return int(result["state"] not in {"REPORTED", "READY", "PUBLISHED"})


def review_command(argv):
    parser = argparse.ArgumentParser(prog="review")
    parser.add_argument("--repo", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--comment-request", action="store_true")
    mode.add_argument("--execute-request", action="store_true")
    args = parser.parse_args(argv)
    if not REPO.fullmatch(args.repo):
        parser.error("Expected owner/repo")
    result = review.comment_request(args.repo) if args.comment_request else review.execute_request(args.repo)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return int(result["state"] == "BLOCKED")


def cleanup_command(argv):
    parser = argparse.ArgumentParser(prog="cleanup", description="Read-only manifest unless an approved digest is provided by trusted cleanup CI.")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--kind", choices=("branches", "runs"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--approved-manifest", help="Exact reviewed SHA-256; owner dispatch for history. Set POST_WORK_CLEANUP_SINCE for automatic cleanup.")
    mode.add_argument("--comment-plan", action="store_true", help="Trusted read-only /cleanup plan request")
    mode.add_argument("--execute-request", action="store_true", help="Trusted opt-in /execute-cleanup request")
    args = parser.parse_args(argv)
    if args.comment_plan:
        if args.kind:
            parser.error("Comment plan inventories both kinds")
        result = cleanup.delegated_plan(args.repo)
    else:
        if not args.kind:
            parser.error("--kind required")
        result = (cleanup.delegated_execute(args.repo, args.kind) if args.execute_request
                  else cleanup.run(args.repo, args.kind, args.approved_manifest))
    print(json.dumps(result, indent=2, ensure_ascii=False))


COMMANDS = {"cleanup": cleanup_command, "review": review_command, "operation": operation_command, "executor-live-ci": executor_live_ci_command, "executor": executor_command, "issue": issue_command, "pr": pr_command, "merge": merge_command,
            "completion": completion_command, "controller": controller_command}
MODULES = {"cleanup": cleanup, "operation": operation, "executor": executor, "issue": issue, "pr": pr, "merge": merge, "completion": completion,
           "controller": decision_engine}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=[*COMMANDS, "test"])
    args, rest = parser.parse_known_args(argv)
    if args.command == "test":
        tests = argparse.ArgumentParser(prog="test")
        tests.add_argument("module", nargs="?", choices=[*MODULES, "all"], default="all")
        selection = tests.parse_args(rest).module
        from tests import runner
        names = list(MODULES) if selection == "all" else [selection]
        suite = unittest.TestSuite()
        for name in names:
            if name in runner.FILES:
                # The shared runner loads JSON and every registered Python scenario class.
                suite.addTests(runner.load_suite(name))
            else:
                suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(MODULES[name]))
        if selection in ("all", "issue"):
            suite.addTests(runner.self_suite())
        return int(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
    return COMMANDS[args.command](rest) or 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, TypeError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"Contract command failed: {exc}", file=sys.stderr)
        sys.exit(1)
