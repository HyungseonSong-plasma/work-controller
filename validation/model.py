"""Shared contract parsing and GitHub data helpers."""
import hashlib
import json
import re
import subprocess

SHA = re.compile(r"[0-9a-f]{40}")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
HEADING = re.compile(r"^### ([^\n]+?)\s*$", re.MULTILINE)
ISSUE_HEADING = re.compile(r"^### (.+?)\s*$", re.MULTILINE)
PLACEHOLDERS = {"_no response_", "n/a", "tbd", "todo", "- [ ]"}


def normalize(body):
    return (body or "").replace("\r\n", "\n")


def without_comments(body):
    return re.sub(r"<!--.*?-->", "", body, flags=re.S)


def sections(body, heading=HEADING):
    matches = list(heading.finditer(body))
    return [(h.group(1), body[h.end():matches[k + 1].start() if k + 1 < len(matches) else len(body)])
            for k, h in enumerate(matches)]


def api(path, *args):
    result = subprocess.run(["gh", "api", "--hostname", "github.com", path, *args],
                            check=True, capture_output=True, text=True)
    return json.loads(result.stdout)


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def pages(path):
    return [item for page in api(path, "--paginate", "--slurp") for item in page]


def path_valid(path):
    if not isinstance(path, str) or not path or path.startswith("/") or "\\" in path or "\x00" in path:
        return False
    return all(p not in ("", ".", "..") for p in path.split("/"))


def repository_owner(repo):
    """Read the personal repository owner from live GitHub metadata."""
    if not isinstance(repo, str) or not REPO.fullmatch(repo):
        raise ValueError("Invalid repository")
    meta = api(f"repos/{repo}")
    owner = meta.get("owner") or {}
    login = owner.get("login")
    if (meta.get("full_name", "").casefold() != repo.casefold()
            or not isinstance(login, str) or login.casefold() != repo.split("/")[0].casefold()
            or type(owner.get("id")) is not int or owner["id"] < 1
            or owner.get("type") != "User" or meta.get("default_branch") != "main"):
        raise ValueError("Unexpected repository owner or default branch")
    return login.casefold()
