"""Bring what the Java recorder wrote into the form of evtrace.py.

Class files do not tell where a method is declared, which methods Lombok or
the compiler added, and nothing at all runs in a mapper or a repository, which
have no body. All three are looked up in the text of the project's source.
Used by pack.py; knows nothing about reqkb.
"""
import collections
import functools
import re
from pathlib import Path

CLASS = r"\b(?:class|interface|enum|record)\s+{}\b"

NOT_IT = re.compile(r"(^|/)(target|build|src/test)/")


class Sources:
    def __init__(self, root: str) -> None:
        self.root = Path(root)
        self.statements = collections.defaultdict(dict)   # (mapper, method) of a MyBatis file: its lines
        self.files = collections.defaultdict(list)        # shop/Orders, as class files say it: its file
        for path in self.root.rglob("*.java"):
            at = path.relative_to(self.root).as_posix()
            if not NOT_IT.search(at):
                self.files[path.stem].append(at)
        for path in self.root.rglob("*.xml"):
            at = path.relative_to(self.root).as_posix()
            if NOT_IT.search(at):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if not (space := re.search(r"<mapper\b[^>]*\bnamespace\s*=\s*\"([^\"]+)\"", text)):
                continue
            for one in re.finditer(r"<(select|insert|update|delete)\b[^>]*\bid\s*=\s*\"([^\"]+)\".*?(</\1>|/>)", text, re.S):
                first = text.count("\n", 0, one.start()) + 1
                self.statements[space[1].replace(".", "/"), one[2]].setdefault(at, []).append((first, text.count("\n", 0, one.end()) + 1))

    @functools.lru_cache(None)
    def lines(self, path: str) -> list[str]:
        return [""] + (self.root / path).read_text(encoding="utf-8", errors="replace").split("\n")

    @functools.lru_cache(None)
    def declared(self, path: str, line: int, name: str) -> int | None:
        """The line that names a method, from its first line with code; None
        when the source has no such method. For a constructor nobody wrote:
        the line of its class."""
        lines, (owner, _, last) = self.lines(path), name.rpartition(".")
        kind = owner.rpartition(".")[2]
        word = kind if last == "<init>" else last
        pattern = re.compile(r"(?<![\w.@])" + re.escape(word) + r"\s*(\(|$)")
        for n in range(min(line, len(lines) - 1), max(0, line - 60), -1):
            text = re.sub(r"//.*|\"(\\.|[^\"])*\"", "", lines[n])
            if (m := pattern.search(text)) and not re.search(r"\b(new|return|throw)\s*$|=\s*$", text[:m.start()]):
                return n
        if last != "<init>":
            return None
        found = [n for n, text in enumerate(lines) if re.search(CLASS.format(re.escape(kind)), text)]
        return found[0] if found else None

    @functools.lru_cache(None)
    def above(self, owner: str) -> list[str]:
        """The project's classes and interfaces right over one, by their names."""
        name = owner.rpartition("/")[2]
        text = "\n".join("\n".join(self.lines(p)) for p in self.files[name] if p.endswith(owner + ".java"))
        if not (m := re.search(CLASS.format(re.escape(name)) + r"([^{]*)\{", text)):
            return []
        while (bare := re.sub(r"<[^<>]*>", " ", m[1])) != m[1]:
            m = re.match(r"([^{]*)", bare)
        found = []
        for one in re.findall(r"[A-Z]\w*", re.sub(r"\b[a-z][\w.]*\.", "", m[1])):
            where = re.search(rf"^import\s+([\w.]+\.{one})\s*;", text, re.M)
            full = where[1].replace(".", "/") if where else owner.rpartition("/")[0] + "/" + one
            if any(p.endswith(full + ".java") for p in self.files[one]):
                found.append(full)
        return found

    def home(self, owner: str, name: str, args: int, body: dict, written: dict, depth: int = 0) -> str | None:
        """The interface or abstract class whose method without a body a call
        names; "" when it names one that has a body, None for neither."""
        if (owner, name, args) in body:
            return owner
        if (owner, name, args) in written:
            return ""
        for one in self.above(owner) if depth < 5 else ():
            if (found := self.home(one, name, args, body, written, depth + 1)) is not None:
                return found
        return None

    @functools.lru_cache(None)
    def abstract(self, path: str, owner: str, name: str, args: int) -> tuple[int, int] | None:
        """The lines of a method without a body, its annotations included."""
        lines = self.lines(path)
        kind = owner.rpartition("/")[2].rpartition("$")[2]
        start = next((n for n, text in enumerate(lines) if re.search(CLASS.format(re.escape(kind)), text)), None)
        if start is None:
            return None
        text = "\n".join(lines[start:])
        best = None
        for m in re.finditer(r"(?<![\w.@])" + re.escape(name) + r"\s*\(", text):
            at, depth, given, commas = m.end(), 1, False, 0
            while at < len(text) and depth:            # to the end of its parameters
                c = text[at]
                depth += (c in "(<[{") - (c in ")>]}")
                commas += c == "," and depth == 1
                given = given or not c.isspace() and depth > 0
                at += 1
            if not re.match(r"[^;{]*;", text[at:]):
                continue
            here = start + text.count("\n", 0, m.start())
            if best is None or (commas + 1 if given else 0) == args:
                best = here
                if (commas + 1 if given else 0) == args:
                    break
        if best is None:
            return None
        first = best
        while first > start + 1 and lines[first - 1].strip() and not re.search(r"[;}]\s*$|\*/\s*$|^\s*(//|\*)", lines[first - 1]):
            first -= 1
        return first, best


def tidy(seen: dict, root: str) -> None:
    source = Sources(root)
    known = {row[1] for row in seen["lines"]}
    classes = {re.sub(r".*?src/main/java/", "", p) for p in known}

    # Routes tell the class of their handler; the others are of a library or a test.
    def ours(name: str) -> bool:
        name = name.split("$$")[0].replace(".", "/")
        return name.split("$")[0] + ".java" in classes
    seen["routes"] = {(methods, route, ours(owner)) for methods, route, owner in seen["routes"]}

    # The interface or abstract class a call names, where it is the project's.
    body = {(owner, name, args): path for owner, name, args, path in seen["declared"]}
    written = {(owner, name.rpartition(".")[2], args): (path, first, name) for owner, name, args, path, first in seen["written"]}
    asked = collections.defaultdict(set)
    for path, line, _, owner, name, args in seen["asked"]:
        asked[path, line, name].add((source.home(owner, name, args, body, written) or owner, args))
    edges, followed = set(), set()
    for path, line, caller, to, first, name, straight in seen["edges"]:
        last = name.rpartition(".")[2]
        if last == "<lambda>" or not line or not (at := source.declared(to, first, name)):
            continue
        if caller.endswith(".<init>") and not re.search(re.escape(caller.split(".")[-2]) + r"\s*\(", "\n".join(source.lines(path)[max(1, line - 60):line + 1])):
            continue                                    # a constructor nobody wrote
        if last == "<init>":
            kind = name.split(".")[-2]
            near = " ".join(source.lines(path)[line:line + 4])
            straight = straight and bool(re.search(rf"\bnew\s+[\w.]*{kind}\b|\b(super|this)\s*\(|\b{kind}::new", near))
            name = name.removesuffix("<init>") + "__init__"
        caller = caller.replace("<init>", "__init__")
        if not straight:
            edges.add((path, line, caller, to, at, name, False))
            continue
        followed.add((path, line, last))
        between = [(owner, args) for owner, args in asked[path, line, last] if (owner, last, args) in body]
        if len(asked[path, line, last]) == 1 and between and (where := source.abstract(body[between[0][0], last, between[0][1]], between[0][0], last, between[0][1])):
            # The source calls an interface; what stands behind it is not in the source.
            owner, middle = between[0][0], body[between[0][0], last, between[0][1]]
            inner = f"{owner.rpartition('/')[2].replace('$', '.')}.{last}"
            edges |= {(path, line, caller, middle, where[1], inner, True), (middle, where[1], inner, to, at, name, False),
                      (path, line, caller, to, at, name, False)}
        else:
            edges.add((path, line, caller, to, at, name, True))

    # A call where no function of the project came next: a mapper or a
    # repository, or a stand-in of the test.
    ran = collections.defaultdict(set)
    for context, path, line in seen["lines"]:
        ran[path, line].add(context)
    more = set()
    for path, line, caller, owner, name, args in seen["asked"]:
        if (path, line, name) in followed or not line or caller.endswith("<init>") and name == "<init>":
            continue
        caller = caller.replace("<init>", "__init__")
        if (owner, name, args) in written:
            to, first, whole = written[owner, name, args]
            if name != "<init>" and (at := source.declared(to, first, whole)):
                edges.add((path, line, caller, to, at, whole, False))
        mapper, owner = owner, source.home(owner, name, args, body, written)
        if not owner:
            continue
        to = body[owner, name, args]
        if not (at := source.abstract(to, owner, name, args)):
            continue
        kind = owner.rpartition("/")[2].replace("$", ".")
        edges.add((path, line, caller, to, at[1], f"{kind}.{name}", True))
        places = [(to, at)] + [(xml, span) for xml, spans in source.statements.get((mapper, name), {}).items() for span in spans]
        more |= {(context, p, n) for context in ran[path, line] for p, (a, b) in places for n in range(a, b + 1)}
    seen["edges"], seen["lines"] = edges, seen["lines"] | more
