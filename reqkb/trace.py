"""Which code each finished requirement changed, and what uses it now.

Commits that name a requirement are the record of what it changed, so
nothing here is predicted. A web page shows it both ways: from a
requirement to its files, and from a file to its requirements, with
the code and tests using it today (docs/trace.md).
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

from .atoms import IMPLEMENTATION, TEST, Snapshot, SnapshotError, _git

DEFAULT_PATTERN = r"(?<![A-Za-z])(?:PRD|REQ)[-_ ]?\d+"
_TEMPLATE = os.path.join(os.path.dirname(__file__), "trace.html")
_KEY_RE = re.compile(r"(.*?)[-_ ]?0*(\d+)", re.S)
_TASK_RE = re.compile(r"\s*[/·-]\s*T\d", re.I)
# "feat(prd-12): ", "[PRD-12/T3] ", "docs: PRD-12 " all lead with it.
_LEAD_RE = re.compile(r"\s*(?:\w+!?:\s*)?(?:[\w+]+\()?[\[（(【]?\s*")
_TYPE_RE = re.compile(r"^\s*[A-Za-z+]+(?:\([^)]*\))?!?[:：]\s*")
_PULL_RE = re.compile(r"\(#(\d+)\)\s*$")
_TITLE_END_RE = re.compile(r"\s*(?:——|—|--|[:：;；(（]).*$")
_DESIGN_RE = re.compile(r"\s*(?:研究与|的)?(?:设计草稿|设计文档|设计|design)$", re.I)
_MERGE_RE = re.compile(
    r"Merge (?:pull request #\d+ from|(?:remote-tracking )?branch) '?([^\s']+)")
_BLAME_RE = re.compile(rb"^([0-9a-f]{40}|[0-9a-f]{64}) \d+ (\d+)", re.M)
_DOCUMENTS = (".md", ".rst", ".txt", ".png", ".jpg", ".svg", ".gif")


# --- requirements named by commits --------------------------------------

def key_of(name: str) -> str:
    """One key for the spellings of an id: PRD-079, prd 79, prd079."""
    match = _KEY_RE.fullmatch(name)
    if not match:
        raise SnapshotError(f"需求编号要以数字结尾，按给定的写法却认出了“{name}”。")
    prefix, number = match.groups()
    return f"{prefix.upper()}-{int(number)}" if prefix else number


def requirement_of(subject: str, pattern: re.Pattern) -> str | None:
    """The requirement a commit belongs to, as its subject spells it.

    A subject can name others it only compares itself with. The one it
    leads with counts, else the one with a task number, else the first.
    """
    found = list(pattern.finditer(subject))
    if not found:
        return None
    lead = _LEAD_RE.match(subject).end()
    tasks = [m for m in found if _TASK_RE.match(subject, m.end())]
    return next((m for m in found if m.start() <= lead), (tasks or found)[0])[0]


def is_shallow(repo: str) -> bool:
    return _git(repo, "rev-parse", "--is-shallow-repository").strip() == b"true"


def read_commits(repo: str, commit: str, pattern: re.Pattern) -> list[dict]:
    """Commits reaching ``commit``, newest first, without merges. A file
    goes by the name it has now, or had last."""
    out = _git(repo, "-c", "core.quotepath=off", "log", "--no-merges", "--topo-order", "-M",
               "--name-status", "-z", "--format=%x01%H%x02%cs%x02%s%x02%b%x02", commit)
    renamed: dict[str, str] = {}
    commits = []
    for entry in out.decode("utf-8", "replace").split("\x01")[1:]:
        sha, date, subject, body, changes = entry.split("\x02", 4)
        fields = iter(changes.lstrip("\0\n").split("\0"))
        paths = []
        for status in fields:
            if not status:
                continue
            path = next(fields)
            if status[0] in "RC":
                new = next(fields)
                if status[0] == "R":
                    renamed.setdefault(path, renamed.get(new, new))
                path = new
            paths.append(renamed.get(path, path))
        own = requirement_of(subject, pattern)
        named = {key_of(m): None for m in pattern.findall(f"{subject}\n{body}")}
        commits.append({
            "sha": sha, "date": date, "subject": subject, "paths": sorted(set(paths)),
            "name": own, "req": key_of(own) if own else None, "merge": None,
            "mentions": [key for key in named if not own or key != key_of(own)]})
    _name_by_merge(repo, commit, pattern, commits)
    return commits


def _name_by_merge(repo: str, commit: str, pattern: re.Pattern, commits: list[dict]) -> None:
    """Commits naming no requirement belong to the one named by the
    first merge they came in with: in its branch or, for a merge into
    the main line, anywhere in its subject. Other merges may bring the
    main line into a branch."""
    unnamed = {c["sha"]: c for c in commits if not c["mentions"] and not c["req"]}
    main_line = set(_git(repo, "rev-list", "--first-parent", "--merges", commit).decode().split())
    merges = _git(repo, "log", "--merges", "--topo-order", "--reverse",
                  "--format=%H%x02%P%x02%s", commit).decode("utf-8", "replace")
    for line in merges.splitlines():
        sha, parents, subject = line.split("\x02", 2)
        branch = _MERGE_RE.match(subject)
        text = branch[1] if branch else ""
        own = requirement_of(text, pattern)
        if not own and sha in main_line:
            # "into" names the branch that took the commits in.
            text = re.sub(r" into '?[^\s']+'?", "", subject)
            own = requirement_of(text, pattern)
        if not own or len(parents := parents.split()) != 2:
            continue
        merged = _git(repo, "rev-list", "--no-merges", f"{parents[0]}..{parents[1]}")
        for merged_sha in merged.decode().split():
            if entry := unnamed.pop(merged_sha, None):
                entry |= {"name": own, "req": key_of(own), "merge": text}


def title_of(commits: list[dict], pattern: re.Pattern) -> str:
    """What a requirement is about, in the words of its first commit;
    the first task is usually its design. Commits are newest first."""
    subjects = [c["subject"] for c in reversed(commits)]
    subjects.sort(key=lambda s: int(m[1]) if (m := re.search(r"[/\s]T(\d+)", s)) else 99)
    return next(filter(None, (_title(s, pattern) for s in subjects)), subjects[0])


def _title(subject: str, pattern: re.Pattern) -> str:
    text = pattern.sub("\0", _TYPE_RE.sub("", _PULL_RE.sub("", subject).strip()))
    text = re.sub(r"[\[（(【]?\0(?:\s*[/·]\s*T\d+)?[\]）)】]?[\s:：]*", " ", text).strip()
    text = re.sub(r"^(?:T\d+\s*|设计\s*(?:——|[:：])\s*)+", "", text)
    return _DESIGN_RE.sub("", _TITLE_END_RE.sub("", text)).strip()


# --- the code as it is now ----------------------------------------------

def _authors(repo: str, commit: str, path: str) -> dict[int, str]:
    """The commit that last wrote each line."""
    out = _git(repo, "blame", "--porcelain", "-w", commit, "--", path)
    return {int(line): sha.decode() for sha, line in _BLAME_RE.findall(out)}


def _definitions(snapshot: Snapshot, path: str, authors: dict[int, str],
                 owner: dict[str, str]) -> list[dict]:
    """Definitions of a file: the requirements that wrote lines still in
    them, and the code and tests elsewhere that certainly use them."""
    atoms = [a for a in snapshot.in_file(path)
             if a["kind"] in (IMPLEMENTATION, TEST) and a["type"] != "script"]
    # A line belongs to the innermost definition around it.
    inner: dict[int, str] = {}
    for atom in sorted(atoms, key=lambda a: a["start_line"] - a["end_line"]):
        inner.update(dict.fromkeys(range(atom["start_line"], atom["end_line"] + 1), atom["id"]))
    wrote = defaultdict(set)
    for line, sha in authors.items():
        if line in inner and sha in owner:
            wrote[inner[line]].add(owner[sha])
    users = defaultdict(list)
    for link in snapshot.uses([a["id"] for a in atoms], forward=False):
        if link["candidates"] == 1:
            users[link["target"]].append(link)
    return [{"name": a["qualname"], "line": a["start_line"], "end": a["end_line"],
             "test": a["kind"] == TEST, "reqs": sorted(wrote[a["id"]]),
             "users": users[a["id"]]} for a in atoms]


def _imports(snapshot: Snapshot) -> dict[str, dict[str, set[str]]]:
    """Python files by the files importing them, with the names taken
    ("" for the module). Constants are only seen here, as are modules
    imported by their bare name from a directory put on the path."""
    places = {re.sub(r"(?:/__init__)?\.py$", "", row["path"]): row["path"]
              for row in snapshot.files("ok") if row["path"].endswith(".py")}
    ending = defaultdict(list)
    for place in places:
        parts = place.split("/")
        for start in range(len(parts)):
            ending["/".join(parts[start:])].append(place)

    def resolve(module: str, path: str) -> str | None:
        level = len(module) - len(module.lstrip("."))
        parts = [part for part in module[level:].split(".") if part]
        if level:
            place = "/".join(path.split("/")[:-level] + parts)
            return place if place in places else None
        if not parts or parts[0] in sys.stdlib_module_names:
            return None
        found = ending.get("/".join(parts), [])
        # Of several by that name, one in the importing file's directory.
        near = [p for p in found if p.rpartition("/")[0] == path.rpartition("/")[0]]
        return (near if len(near) == 1 else found)[0] if len(near) == 1 or len(found) == 1 else None

    importers: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for path, module, name in snapshot.imports():
        inner = name and resolve(module + ("" if module.endswith(".") else ".") + name, path)
        place = inner or resolve(module, path)
        if place and places[place] != path:
            importers[places[place]][path].add("" if inner or not name else name)
    return importers


def _kind(path: str) -> str:
    parts = path.lower().split("/")
    if parts[-1].startswith("test_") or any(
            re.fullmatch(r"(?:[\w]+-)?tests?", part) for part in parts[:-1]) \
            or re.search(r"[._](?:test|spec)\.\w+$", parts[-1]):
        return "test"
    return "doc" if parts[-1].endswith(_DOCUMENTS) else "code"


# --- putting it together ------------------------------------------------

def trace(repo: str, snapshot: Snapshot, *, pattern: str = DEFAULT_PATTERN,
          kb_dir: str = "") -> dict:
    """Everything the page shows, for the commit of ``snapshot``."""
    commit = snapshot.info["commit"]
    if snapshot.info["root"] != ".":
        raise SnapshotError("请在仓库根目录建索引，再查需求对应的代码。")
    compiled = _compile(pattern)
    commits = read_commits(repo, commit, compiled)
    groups: dict[str, list[dict]] = defaultdict(list)
    for entry in commits:
        if entry["req"]:
            groups[entry["req"]].append(entry)
    owner = {c["sha"]: c["req"] for c in commits if c["req"]}

    present = {row["path"]: row["status"] for status in ("ok", "error", "ignored", "unsupported")
               for row in snapshot.files(status)}
    changed = {path for c in commits for path in c["paths"]}
    analysed = [p for p, status in present.items() if status == "ok"
                and any(a["kind"] in (IMPLEMENTATION, TEST) for a in snapshot.in_file(p))]
    with ThreadPoolExecutor() as pool:
        authors = dict(zip(analysed, pool.map(lambda p: _authors(repo, commit, p), analysed)))

    importers = _imports(snapshot)
    files = {path: {"kind": _kind(path), "now": path in present, "read": path in authors or (
                        path.endswith(".py") and present.get(path) == "ok"),
                    "defs": [], "importers": [
                        {"path": user, "names": sorted(names), "test": _kind(user) == "test"}
                        for user, names in sorted(importers.get(path, {}).items())]}
             for path in sorted(changed | set(analysed))}
    for path in analysed:
        for definition in _definitions(snapshot, path, authors[path], owner):
            definition["users"] = [_user(snapshot, link) for link in definition["users"]]
            files[path]["defs"].append(definition)
    return {
        "repo": snapshot.info["repo"], "commit": commit,
        "date": _git(repo, "log", "-1", "--format=%cs", commit).decode().strip(),
        "requirements": [
            {"key": key, "name": Counter(c["name"].upper() for c in own).most_common(1)[0][0],
             "title": title_of(own, compiled)}
            for key, entries in groups.items()
            # Commits known by their merge say little about the requirement.
            for own in ([c for c in entries if not c["merge"]] or entries,)],
        "commits": [{k: c[k] for k in ("sha", "date", "subject", "paths", "req", "mentions",
                                           "merge")}
                    | {"pull": m[1] if (m := _PULL_RE.search(c["subject"])) else None}
                    for c in commits],
        "files": files,
        "predicted": _predicted(kb_dir, compiled, set(groups)) if kb_dir else [],
    }


def _compile(pattern: str) -> re.Pattern:
    try:
        compiled = re.compile(pattern, re.I)
    except re.error as exc:
        raise SnapshotError(f"需求编号的写法不是有效的正则表达式：{exc}") from exc
    if compiled.groups:
        raise SnapshotError("需求编号的写法里请用 (?:…)，不要用捕获组。")
    return compiled


def _user(snapshot: Snapshot, link: dict) -> dict:
    atom = snapshot.atom(link["source"])
    return {"path": atom["path"], "name": atom["qualname"], "line": link["line"],
            "test": _kind(atom["path"]) == "test"}


def _predicted(kb_dir: str, pattern: re.Pattern, done: set[str]) -> list[dict]:
    """Requirements with a knowledge page and no commit yet."""
    index = os.path.join(kb_dir, "index.json")
    try:
        with open(index, encoding="utf-8") as fh:
            pages = json.load(fh)
    except (OSError, ValueError) as exc:
        raise SnapshotError(f"读不了知识库 {index}：{exc}") from exc
    return [{"name": name, "files": page["files"]} for name, page in pages.items()
            if not ((m := pattern.search(name)) and key_of(m[0]) in done)]


def render_html(data: dict) -> str:
    with open(_TEMPLATE, encoding="utf-8") as fh:
        template = fh.read()
    # "<" could end the script element the data sits in.
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return template.replace("/*DATA*/null", text, 1)
