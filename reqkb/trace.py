"""Which code each finished requirement changed, and what uses it now.

Commits that name a requirement are the record of what it changed, so
nothing here is predicted. A web page shows it both ways: from a
requirement to its files, and from a file to its requirements, with
the code and tests using it today (docs/trace.md).
"""

from __future__ import annotations

import ast
import json
import os
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable
from concurrent.futures import ThreadPoolExecutor

from . import affected
from .atoms import IMPLEMENTATION, TEST, Snapshot, SnapshotError, _git
from .chain import build_chains
from .entries import COMMAND, HTTP, KINDS, MESSAGE
from .treesitter import EXTENSIONS, SCRIPTS

DEFAULT_PATTERN = r"(?<![A-Za-z])(?:PRD|REQ)[-_ ]?\d+"
_TEMPLATE = os.path.join(os.path.dirname(__file__), "trace.html")
_KEY_RE = re.compile(r"(.*?)[-_ ]?(\d+)", re.S)
_TASK_RE = re.compile(r"\s*[/·-]\s*T\d", re.I)
# "feat(prd-12): ", "[PRD-12/T3] ", "docs: PRD-12 " all lead with it.
_LEAD_RE = re.compile(r"\s*(?:\w+!?:\s*)?(?:[\w+]+\()?[\[（(【]?\s*")
_TYPE_RE = re.compile(r"^\s*[A-Za-z+]+(?:\([^)]*\))?!?[:：]\s*")
_PULL_RE = re.compile(r"\(#(\d+)\)\s*$")
# What follows a colon may be the whole of it: "export: write CSV". So may
# what follows brackets before one: "export(csv): quote commas".
_TITLE_END_RE = re.compile(r"\s*(?:——|—|--|[;；]|[(（](?![^()（）]*[)）]!?[:：])).*$")
_KIND_RE = re.compile(r"^(?:feat|fix|docs?|chore|refactor|perf|tests?|build|ci|style|revert)"
                      r"(?:\([^)]*\))?!?[:：]\s*", re.I)
_DESIGN_RE = re.compile(r"\s*(?:研究与|的)?(?:设计草稿|设计文档|设计|design)$", re.I)
_MERGE_RE = re.compile(
    r"Merge (?:pull request #\d+ from|(?:remote-tracking )?branch) '?([^\s']+)")
# "<commit> <old line> <line>", facts about the commit, "\t<text of the line>".
_BLAME_RE = re.compile(rb"^([0-9a-f]{40}|[0-9a-f]{64}) \d+ (\d+).*\n(?:[^\t].*\n)*\t[^\S\n]*\S", re.M)
_DOCUMENTS = (".md", ".rst", ".txt", ".png", ".jpg", ".svg", ".gif")
# Program code, whether or not its users can be told. Style sheets, web
# pages and settings are none.
_SOURCES = frozenset("""
    .astro .bash .c .cc .cjs .clj .cpp .cs .cts .cxx .dart .erl .ex .exs .fs .go .groovy .h .hpp
    .hrl .hs .java .jl .js .jsx .kt .kts .lua .m .mjs .ml .mm .mts .php .pl .pm .ps1 .py .pyx .r
    .rb .rs .scala .sh .sol .sql .svelte .swift .ts .tsx .vb .vue .zig .zsh""".split())
_SCRIPTS = tuple(ending for name in SCRIPTS for ending in EXTENSIONS[name])
_JAVA = EXTENSIONS["java"]
# Tools load these by their name.
_SETTINGS_RE = re.compile(r"(?:^|/)[\w.-]+\.(?:config|setup)\.[mc]?[jt]sx?$")
_HEAD_RE = re.compile(r"\s*(?:#![^\n]*\n\s*)?(?:<script[^>]*>\s*)?(?:['\"]use \w+['\"];?\s*)?"
                      r"(/\*.*?\*/|(?://[^\n]*(?:\n[ \t]*|$))+)([ \t]*\n)?(\s*)([\w@]*)", re.S)
# What stands before the class of a Java file, annotations in between.
_JAVADOC_RE = re.compile(r"/\*\*((?:(?!\*/).)*)\*/\s*(?:@[\w.]+(?:\((?:[^()]|\([^()]*\))*\))?\s*)*"
                         r"(?:(?:public|final|abstract|sealed)\s+)*(?:class|interface|enum|record|@interface)\s", re.S)
# Classes that Spring makes and runs without anything of the project naming them.
_SPRING_RE = re.compile(r"\s*@(?:SpringBootApplication|Configuration|AutoConfiguration|Component|Aspect|"
                        r"(?:Rest)?ControllerAdvice|WebFilter)\b")
_NOT_ABOUT_RE = re.compile(r"copyright|licen[sc]e|SPDX|eslint|prettier|@ts-|<reference|@jsx", re.I)


# --- requirements named by commits --------------------------------------

def key_of(name: str, exact: Collection[str] = ()) -> str:
    """One key for the spellings of an id: PRD-079, prd 79, prd079.
    For the prefixes in ``exact`` zeros in front tell ids apart."""
    match = _KEY_RE.fullmatch(name)
    if not match:
        raise SnapshotError(f"需求编号要以数字结尾，按给定的写法却认出了“{name}”。")
    prefix, number = match[1].upper(), match[2]
    if prefix not in exact:
        number = str(int(number))
    return f"{prefix}-{number}" if prefix else number


def exact_prefixes(repo: str, commit: str, pattern: re.Pattern,
                   outline: dict | None = None) -> frozenset[str]:
    """Prefixes of which one number is written with different zeros in
    front, PRD-04 and PRD-004. These are two series: nobody pads one id
    in two ways. PRD-4 beside only one of them is a short way to write it."""
    text = _git(repo, "log", "--format=%s%n%b", commit).decode("utf-8", "replace")
    named = set(pattern.findall(text))
    planned = (outline or {}).get("requirements")
    for name, entry in planned.items() if isinstance(planned, dict) else ():
        named.add(name)
        relations = entry.get("relations") if isinstance(entry, dict) else None
        named.update(r["to"] for r in relations or () if isinstance(r, dict)
                     and isinstance(r.get("to"), str))
    padded = defaultdict(set)
    for name in named:
        if (match := _KEY_RE.fullmatch(name)) and match[2][0] == "0":
            padded[match[1].upper(), int(match[2])].add(match[2])
    return frozenset(prefix for (prefix, _), spelled in padded.items() if len(spelled) > 1)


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


def read_commits(repo: str, commit: str, pattern: re.Pattern,
                 exact: Collection[str] = ()) -> list[dict]:
    """Commits reaching ``commit``, newest first, without merges. A file
    goes by the name it has now, or had last."""
    out = _git(repo, "-c", "core.quotepath=off", "log", "--no-merges", "--topo-order", "-M",
               "--name-status", "-z", "--format=%x01%H%x02%cs%x02%s%x02%b%x02", commit)
    renamed: dict[str, str] = {}
    commits = []
    for entry in out.decode("utf-8", "replace").split("\x01")[1:]:
        sha, date, subject, body, changes = entry.split("\x02", 4)
        fields = iter(changes.lstrip("\0\n").split("\0"))
        # Before this commit a name may have been another file's: what it
        # is called now holds from here on back.
        paths, before = [], {}
        for status in fields:
            if not status:
                continue
            path = next(fields)
            if status[0] in "RC":
                new = next(fields)
                before.setdefault(new, new)
                if status[0] == "R":
                    before[path] = renamed.get(new, new)
                path = new
            elif status[0] == "A":
                before.setdefault(path, path)
            paths.append(renamed.get(path, path))
        renamed.update(before)
        own = requirement_of(subject, pattern)
        named = {key_of(m, exact): None for m in pattern.findall(f"{subject}\n{body}")}
        commits.append({
            "sha": sha, "date": date, "subject": subject, "paths": sorted(set(paths)),
            "name": own, "req": key_of(own, exact) if own else None, "merge": None,
            "mentions": [key for key in named if not own or key != key_of(own, exact)]})
    _name_by_merge(repo, commit, pattern, commits, exact)
    return commits


def _name_by_merge(repo: str, commit: str, pattern: re.Pattern, commits: list[dict],
                   exact: Collection[str]) -> None:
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
                entry |= {"name": own, "req": key_of(own, exact), "merge": text}


def title_of(commits: list[dict], pattern: re.Pattern) -> str:
    """What a requirement is about, in the words of its first commit;
    the first task is usually its design. Commits are newest first."""
    subjects = [c["subject"] for c in reversed(commits)]
    subjects.sort(key=lambda s: int(m[1]) if (m := re.search(r"[/\s]T(\d+)", s)) else 99)
    return next(filter(None, (_title(s, pattern) for s in subjects)), subjects[0])


def _title(subject: str, pattern: re.Pattern) -> str:
    text = pattern.sub("\0", _TYPE_RE.sub("", _PULL_RE.sub("", subject).strip()))
    text = re.sub(r"(?:\b(?:fix(?:e[sd])?|close[sd]?|resolve[sd]?|refs?|cc)\b:?\s*)?\0", "\0", text,
                  flags=re.I)
    text = re.sub(r"[\[（(【]?\0(?:\s*[/·]\s*T\d+)?[\]）)】]?[\s:：]*", " ", text).strip()
    text = _KIND_RE.sub("", re.sub(r"^(?:T\d+\s*|设计\s*(?:——|[:：])\s*)+", "", text))
    return _DESIGN_RE.sub("", _TITLE_END_RE.sub("", text)).strip(" :：")


# --- the code as it is now ----------------------------------------------

def _authors(repo: str, commit: str, path: str) -> dict[int, str]:
    """The commit that last wrote each line. A blank one says nothing
    about the code around it."""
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
    inside = defaultdict(set)
    for link in snapshot.uses([a["id"] for a in atoms], forward=False, among=True):
        if link["candidates"] == 1:
            inside[link["target"]].add(link["line"])
    return [{"name": a["qualname"], "line": a["start_line"], "end": a["end_line"],
             "test": a["kind"] == TEST, "reqs": sorted(wrote[a["id"]]),
             "users": users[a["id"]], "inside": sorted(inside[a["id"]])} for a in atoms]


def _imports(snapshot: Snapshot) -> dict[str, dict[str, dict[str, bool]]]:
    """Files by the files importing them, with the names taken ("" for
    the module) and whether that is only for a type, gone once it runs. Constants are only seen here, as are modules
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

    importers: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(dict))
    for path, module, name in snapshot.imports():
        inner = name and resolve(module + ("" if module.endswith(".") else ".") + name, path)
        place = inner or resolve(module, path)
        if place and places[place] != path:
            importers[places[place]][path]["" if inner or not name else name] = False
    for path, target, name, only_types, _ in snapshot.script_imports():
        names = importers[target][path]
        names[name] = bool(only_types) and names.get(name, True)
    return importers


def _kind(path: str) -> str:
    parts = path.lower().split("/")
    if parts[-1].startswith("test_") or any(
            re.fullmatch(r"(?:[\w]+-)?tests?|__tests__|__mocks__", part) for part in parts[:-1]) \
            or re.search(r"[._](?:test|spec)\.\w+$", parts[-1]):
        return "test"
    return "doc" if parts[-1].endswith(_DOCUMENTS) else "code"


# --- putting it together ------------------------------------------------

def trace(repo: str, snapshot: Snapshot, *, pattern: str = DEFAULT_PATTERN,
          kb_dir: str = "", outline: dict | None = None) -> dict:
    """Everything the page shows, for the commit of ``snapshot``."""
    commit = snapshot.info["commit"]
    if snapshot.info["root"] != ".":
        raise SnapshotError("请在仓库根目录建索引，再查需求对应的代码。")
    compiled = _compile(pattern)
    exact = exact_prefixes(repo, commit, compiled, outline)
    commits = read_commits(repo, commit, compiled, exact)
    requirements = _named(commits, compiled)
    owner = {c["sha"]: c["req"] for c in commits if c["req"]}

    present = {row["path"]: row["status"] for status in ("ok", "error", "ignored", "unsupported")
               for row in snapshot.files(status)}
    changed = {path for c in commits for path in c["paths"]}
    analysed = [p for p, status in present.items() if status == "ok"
                and any(a["kind"] in (IMPLEMENTATION, TEST) for a in snapshot.in_file(p))]
    authors = _all_authors(repo, commit, analysed)

    importers = _imports(snapshot)
    # Uses are only followed in Python, Java, JavaScript and TypeScript. Of other
    # languages the definitions may be known, but never who uses them.
    read = {path for path, status in present.items() if status == "ok"
            and path.endswith((".py", *_SCRIPTS, *_JAVA))}
    files = {path: {"kind": _kind(path), "now": path in present, "read": path in read,
                    "unread": path in present and path not in read and _kind(path) == "code"
                              and os.path.splitext(path)[1].lower() in _SOURCES,
                    "defs": [], "about": "", "script": False,
                 "program": False, "way": [], "alone": [], "importers": [
                        {"path": user, "names": sorted(names), "test": _kind(user) == "test"}
                        | ({"types": True} if all(names.values()) else {})
                        for user, names in sorted(importers.get(path, {}).items())]}
             for path in sorted(changed | set(analysed))}
    # A file with nothing but types can still load others.
    loading = {path for path, *_, loads in snapshot.script_imports() if loads}
    for path in analysed:
        for definition in _definitions(snapshot, path, authors[path], owner):
            definition["users"] = [_user(snapshot, link) for link in definition["users"]]
            files[path]["defs"].append(definition)
        # Whether the index has its code outside functions, for facts.py.
        files[path]["script"] = any(a["type"] == "script" for a in snapshot.in_file(path))
        files[path]["types"] = path not in loading and _only_types(snapshot, path)
        files[path]["about"] = about(snapshot, path, compiled)
    chains = build_chains(snapshot)
    # Java imports nothing from its own package, and nobody names the class
    # that implements an interface: the uses found tell what leads where.
    for path, file in files.items():
        if path.endswith(_JAVA):
            file["led"] = {u["path"] for d in file["defs"] for u in d["users"]}
    for step in chains["steps"]:
        for call in step["calls"]:
            to = chains["steps"][call["to"]]["path"]
            if to.endswith(_JAVA) and to in files:
                files[to]["led"].add(step["path"])
    if outline is not None:
        served = _served(snapshot, chains, files, list(outline.get("entries") or ()))
        outline = apply_outline(outline, snapshot, files, set(requirements), compiled, served, exact)
    for file in files.values():
        file.pop("led", None)
    if chains["routes"]:
        # The oldest commit of a shallow clone would pass for the author of all before it.
        wrote = {} if is_shallow(repo) else _wrote(authors | _all_authors(
            repo, commit, affected.lines_needed(chains) - authors.keys()), owner)
        affected.mark(chains, wrote, requirements)
        _add_goals(chains, outline)
    return {
        "repo": snapshot.info["repo"], "commit": commit,
        "date": _git(repo, "log", "-1", "--format=%cs", commit).decode().strip(),
        "requirements": [{"key": key, **about} for key, about in requirements.items()],
        "commits": [{k: c[k] for k in ("sha", "date", "subject", "paths", "req", "mentions",
                                           "merge")}
                    | {"pull": m[1] if (m := _PULL_RE.search(c["subject"])) else None}
                    for c in commits],
        "files": files,
        "links": code_links(files, _owners(commits), {
            (path, line): owner.get(sha) for path, lines in authors.items()
            for line, sha in lines.items()}),
        "outline": outline, "exact": sorted(exact),
        "languages": snapshot.info["languages"],
        "predicted": _predicted(kb_dir, compiled, set(requirements), exact) if kb_dir else [],
        # Endpoints with their functions and tables; None where there are none.
        "chains": chains if chains["routes"] else None,
        # Said even then: endpoints that could not be read.
        "incomplete": chains["incomplete"],
        "undeclared": {k: chains[k] for k in ("unclear", "unsupported", "frameworks", "unread", "not_enabled")},
    }


def _named(commits: list[dict], pattern: re.Pattern) -> dict[str, dict]:
    """The name and title of every requirement with commits."""
    groups: dict[str, list[dict]] = defaultdict(list)
    for entry in commits:
        if entry["req"]:
            groups[entry["req"]].append(entry)
    found = {}
    for key, entries in groups.items():
        # Commits known by their merge say little about the requirement.
        own = [c for c in entries if not c["merge"]] or entries
        found[key] = {"name": Counter(c["name"].upper() for c in own).most_common(1)[0][0],
                      "title": title_of(own, pattern)}
    return found


def _all_authors(repo: str, commit: str, paths: Iterable[str]) -> dict[str, dict[int, str]]:
    paths = sorted(paths)
    with ThreadPoolExecutor() as pool:
        return dict(zip(paths, pool.map(lambda p: _authors(repo, commit, p), paths)))


def _wrote(authors: dict[str, dict[int, str]], owner: dict[str, str]) -> affected.Wrote:
    return {path: {line: owner[sha] for line, sha in lines.items() if sha in owner}
            for path, lines in authors.items()}


def mark_chains(repo: str, chains: dict, pattern: str, outline: dict | None = None) -> dict:
    """Chains with the requirements that wrote their code, as commits
    tell; as they were if no commit names one."""
    compiled = _compile(pattern)
    commits = read_commits(repo, chains["commit"], compiled,
                           exact_prefixes(repo, chains["commit"], compiled, outline))
    owner = {c["sha"]: c["req"] for c in commits if c["req"]}
    if owner and chains["routes"]:
        authors = _all_authors(repo, chains["commit"], affected.lines_needed(chains))
        affected.mark(chains, _wrote(authors, owner), _named(commits, compiled))
    return chains


def _served(snapshot: Snapshot, chains: dict, files: dict[str, dict],
            entries: list[str]) -> dict[str, str]:
    """Files of a website that no import leads to, with what loads them."""
    if all(route["kind"] in (COMMAND, MESSAGE) and route["framework"] != "Django"
           for route in chains["routes"]):
        return {}
    found = {route["path"]: "网站接口" for route in chains["routes"]
             if route["kind"] == HTTP and route["path"] in files}
    for route in chains["routes"]:  # a worker loads the files of its tasks
        if route["framework"] in ("Celery", "Dramatiq", "RQ") and route["handler"] is not None \
                and (path := chains["steps"][route["handler"]]["path"]) in files:
            found.setdefault(path, KINDS[route["kind"]])
    for route in chains["routes"]:
        if route["framework"] in ("Spring", "XXL-JOB", "Quartz") and route["path"] in files:
            found.setdefault(route["path"], KINDS[route["kind"]])
    for path, file in files.items():
        if path.endswith(_JAVA) and file["now"] and file["kind"] == "code" and any(
                map(_SPRING_RE.match, snapshot.lines(path))):
            found.setdefault(path, "框架自动加载")
    modules = {path.removesuffix(".py").replace("/", "."): path for path, file in files.items()
               if file["now"] and file["kind"] == "code" and path.endswith(".py")}
    if any(route["framework"] == "Django" for route in chains["routes"]):
        for path, file in files.items():
            if file["now"] and file["kind"] == "code":
                if re.search(r"(?:^|/)management/commands/(?!_)\w+\.py$", path):
                    found[path] = "管理命令"
                elif re.search(r"(?:^|/)migrations/(?!_)\w+\.py$", path):
                    found[path] = "数据库迁移"
                elif re.search(r"(?:^|/)(?:(?:admin|apps|models)|templatetags/(?!_)\w+)\.py$", path):
                    found.setdefault(path, "框架自动加载")
    # Settings name middleware and the like, "app.middleware.Login"; a
    # name only counts in a file that runs itself.
    starts = [*entries, *found, *(p for p in modules.values() if _has_main(snapshot, p))]
    seen: set[str] = set()
    while waiting := [p for p in _reach(files, starts) if p in modules.values() and p not in seen]:
        seen.update(waiting)
        for path in waiting:
            text = "\n".join(snapshot.lines(path))
            for name in re.findall(r"""["']((?:\w+\.)+\w+)["']""", text):
                for module in (name, name.rpartition(".")[0]):
                    if modules.get(module, path) != path:
                        starts.append(modules[module])
                        found.setdefault(modules[module], "按名字加载")
    return found


def _add_goals(chains: dict, outline: dict | None) -> None:
    """What the map says of the requirements the chains name."""
    outline = outline or {"capabilities": [], "requirements": {}}
    chains["capabilities"] = {c["id"]: c["name"] for c in outline["capabilities"]}
    for key, about_it in chains.get("requirements", {}).items():
        if entry := outline["requirements"].get(key):
            chains["requirements"][key] = about_it | {
                "goal": entry["goal"], "capability": entry["capability"]}


def _owners(commits: list[dict]) -> dict[str, set[str | None]]:
    """The requirements that changed each file; None for commits without."""
    owners = defaultdict(set)
    for commit in commits:
        for path in commit["paths"]:
            owners[path].add(commit["req"])
    return owners


# --- from requirements to what they are for -----------------------------

def about(snapshot: Snapshot, path: str, pattern: re.Pattern) -> str:
    """What a file says it does: the start of its docstring, or of the
    comment it begins with."""
    if path.endswith(_JAVA):
        match = _JAVADOC_RE.search("\n".join(snapshot.lines(path)))
        text = "\n".join(re.sub(r"^\s*\*?\s?", "", line) for line in match[1].splitlines()) if match else ""
        return _shortened(re.sub(r"<[^>]+>|\{@\w+ ([^}]*)\}", r"\1", re.split(r"(?m)^\s*@\w", text)[0]).strip(), pattern)
    if path.endswith(_SCRIPTS):
        return _shortened(_heading("\n".join(snapshot.lines(path)[:60])), pattern)
    if not path.endswith(".py"):
        return ""
    try:
        text = ast.get_docstring(ast.parse("\n".join(snapshot.lines(path)))) or ""
    except (SyntaxError, ValueError):
        return ""
    return _shortened(text, pattern)


def _heading(text: str) -> str:
    """The comment about a whole JavaScript or TypeScript file. One right
    in front of a definition is about that."""
    match = _HEAD_RE.match(text)
    if not match or _NOT_ABOUT_RE.search(match[1]):
        return ""
    blank = "\n" in match[3] or match[1].startswith("//") and match[1].count("\n") \
        and match[1].rstrip(" \t").endswith("\n\n")
    if match[4] not in ("import", "") and not blank and "@file" not in match[1]:
        return ""
    lines = [re.sub(r"^\s*(?:/\*+|\*+/|\*|//+)?\s?|\s*\*+/\s*$", "", line)
             for line in match[1].split("\n")]
    lines = [re.sub(r"^@(?:file|fileoverview|module|description)\s*", "", line) for line in lines]
    return "\n".join(lines).strip().split("\n@")[0]


def _shortened(text: str, pattern: re.Pattern) -> str:
    first = " ".join(text.split("\n\n")[0].split())
    # "PRD-12/T2 (issue #3): what it does"
    first = re.sub(rf"^(?:{pattern.pattern})(?:[/+~]T?\d+)*\s*(?:[（(][^）)]*[）)])?\s*[:：]?\s*",
                   "", first, flags=re.I)
    return first if len(first) <= 120 else first[:119] + "…"


def code_links(files: dict[str, dict], owners: dict[str, set[str | None]],
               wrote: dict[tuple[str, int], str | None]) -> list[dict]:
    """Pairs of requirements where code of one uses code of the other.
    A use belongs to the requirement that wrote its line: others may
    have changed something else in the same function. A bare import
    counts for files of one requirement only."""

    def whole(path: str) -> set[str]:
        return owners[path] if len(owners[path]) == 1 and None not in owners[path] else set()

    pairs = defaultdict(set)
    for path, file in files.items():
        if file["kind"] == "test":
            continue
        lines = [(d["reqs"], u["path"], u["line"]) for d in file["defs"]
                 for u in d["users"] if not u["test"]]
        lines += [(d["reqs"], path, line) for d in file["defs"] for line in d["inside"]]
        uses = [(used, user, {req}) for used, user, line in lines if (req := wrote.get((user, line)))]
        uses += [(whole(path), u["path"], whole(u["path"])) for u in file["importers"]
                 if not u["test"]]
        for used, user_path, users in uses:
            # Both may hold lines of one requirement; that is no link.
            if set(used) & set(users):
                continue
            for a in users:
                for b in used:
                    pairs[a, b].add((user_path, path))
    return [{"from": a, "to": b, "files": sorted(where)} for (a, b), where in sorted(pairs.items())]


def apply_outline(outline: dict, snapshot: Snapshot, files: dict[str, dict],
                  known: set[str], pattern: re.Pattern, served: dict[str, str],
                  exact: Collection[str] = ()) -> dict:
    """The hand-written part of the map, checked against the commit:
    what is quoted for a relation must name the other requirement.
    Documents move on, so what no longer fits is left out and listed
    under ``problems``. Files get the way the program reaches them, also from
    the ones ``served``, by a web framework."""
    problems: list[str] = []
    try:
        capabilities = [{key: c[key] for key in ("id", "name", "about")}
                        for c in outline["capabilities"]]
        ids = {c["id"] for c in capabilities}
        requirements = {}
        for name, entry in outline["requirements"].items():
            key, source = key_of(name, exact), entry.get("source", "")
            if entry["capability"] not in ids:
                raise SnapshotError(f"图谱里的 {name} 写了不存在的业务能力 {entry['capability']}。")
            if key not in known:
                problems.append(f"{name} 没有对应的提交")
                continue
            lines = snapshot.lines(source)
            if source and not lines:
                problems.append(f"{name} 的出处 {source} 不在这个提交里")
            relations = []
            for relation in entry.get("relations", ()) if lines else ():
                if found := _relation(relation, lines, known, pattern, exact):
                    relations.append(found)
                else:
                    problems.append(f"{name} 到 {relation['to']} 的关系，在所引的行里找不到依据")
            requirements[key] = {"capability": entry["capability"], "goal": entry["goal"],
                                 "source": source, "relations": relations}
        entries = outline.get("entries", {})
    except (KeyError, TypeError, AttributeError) as exc:
        raise SnapshotError(f"图谱文件的格式不对：{exc!r}") from exc
    for path in entries:
        if path not in files:
            raise SnapshotError(f"图谱里的程序入口 {path} 不在这个提交里。")
    entries = served | entries
    # What runs: the program itself, then files with a main of their own.
    code = [p for p, f in files.items() if f["now"] and f["read"] and f["kind"] == "code"]
    alone = [p for p in code if p not in entries and _has_main(snapshot, p)]
    for name, starts in (("way", list(entries)), ("alone", alone)):
        for path, way in _reach(files, starts).items():
            files[path][name] = way
    # All of the package an entry point is in belongs to the program,
    # and so does what it reaches elsewhere and what runs on its own.
    homes = {(_package(path, files, snapshot), _tongue(path)) for path in entries}
    for path in code:
        files[path]["program"] = bool(files[path]["way"] or files[path]["alone"]) or any(
            (not home or path.startswith(home + "/")) and _tongue(path) == tongue
            for home, tongue in homes)
    return {"capabilities": capabilities, "requirements": requirements, "entries": entries,
            "problems": problems}


def _relation(relation: dict, lines: list[str], known: set[str], pattern: re.Pattern,
              exact: Collection[str]) -> dict | None:
    target = key_of(relation["to"], exact)
    prefix, _, number = target.rpartition("-")
    quoted = [lines[n - 1].strip() for n in relation["lines"] if 0 < n <= len(lines)]
    # The whole id, or its number with a task, as in 031/T2.
    task = re.compile(rf"(?<![\w#-]){'' if prefix in exact else '0*'}{number}/T\d")
    if target not in known or not any(
            task.search(line) or target in {key_of(m[0], exact) for m in pattern.finditer(line)}
            for line in quoted):
        return None
    return {"to": target, "why": relation["why"], "quote": quoted, "line": relation["lines"][0]}


def _tongue(path: str) -> str:
    return "script" if path.endswith(_SCRIPTS) else "java" if path.endswith(_JAVA) else "python"


def _package(path: str, files: dict[str, dict], snapshot: Snapshot) -> str:
    """The directory of the outermost package a file is in; for
    JavaScript and TypeScript that of the nearest package.json, for Java
    that of the nearest pom.xml or build.gradle."""
    home = path.rpartition("/")[0]
    if path.endswith(_JAVA):
        while home and not any(snapshot.file(f"{home}/{name}") for name in (
                "pom.xml", "build.gradle", "build.gradle.kts")):
            home = home.rpartition("/")[0]
        return home
    if path.endswith(_SCRIPTS):
        while home and not snapshot.file(f"{home}/package.json"):
            home = home.rpartition("/")[0]
        return home
    while (parent := home.rpartition("/")[0]) and parent + "/__init__.py" in files:
        home = parent
    return home


def _has_main(snapshot: Snapshot, path: str) -> bool:
    """Whether a file is there to be run itself."""
    if path.endswith(_JAVA):
        return any("static void main(" in line for line in snapshot.lines(path))
    if path.endswith(_SCRIPTS):
        return path in snapshot.info["run"] or bool(_SETTINGS_RE.search(path)) \
            or "".join(snapshot.lines(path)[:1]).startswith("#!")
    return any(re.match(r"if\s+__name__\s*==\s*['\"]__main__['\"]", line)
               for line in snapshot.lines(path))


def _only_types(snapshot: Snapshot, path: str) -> bool:
    """Whether there is nothing in a file that could run."""
    atoms = snapshot.in_file(path)
    return bool(atoms) and all(a["type"] in ("interface", "type") for a in atoms)


def _reach(files: dict[str, dict], entries: list[str]) -> dict[str, list[str]]:
    """The shortest chain of imports from an entry point to each file.
    One for a type alone loads nothing, so it only leads to a file with
    nothing but types."""
    imports = defaultdict(list)
    for path, file in files.items():
        for user in file["importers"]:
            if file.get("types") or not (user.get("types") or files.get(
                    user["path"], {}).get("types")):
                imports[user["path"]].append(path)
        for user in file.get("led", ()):
            imports[user].append(path)
    ways = {path: [path] for path in entries}
    waiting = list(entries)
    for path in waiting:
        # Importing a module runs the packages around it as well.
        parts = path.split("/")
        around = ["/".join([*parts[:n], "__init__.py"]) for n in range(1, len(parts))]
        for other in [*imports[path], *(p for p in around if p in files)]:
            if other not in ways:
                ways[other] = [*ways[path], other]
                waiting.append(other)
    return ways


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


def _predicted(kb_dir: str, pattern: re.Pattern, done: set[str],
               exact: Collection[str]) -> list[dict]:
    """Requirements with a knowledge page and no commit yet."""
    index = os.path.join(kb_dir, "index.json")
    try:
        with open(index, encoding="utf-8") as fh:
            pages = json.load(fh)
    except (OSError, ValueError) as exc:
        raise SnapshotError(f"读不了知识库 {index}：{exc}") from exc
    return [{"name": name, "files": page["files"]} for name, page in pages.items()
            if not ((m := pattern.search(name)) and key_of(m[0], exact) in done)]


def render_html(data: dict) -> str:
    with open(_TEMPLATE, encoding="utf-8") as fh:
        template = fh.read()
    chains = data["chains"] and affected.for_page(data["chains"])
    data = {k: v for k, v in data.items() if k != "chains"} | {"web": chains}
    # "<" could end the script element the data sits in.
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return template.replace("/*DATA*/null", text, 1)
