"""Who uses what in Java, for the atom index: the links of every class and
method, tests included, as testlinks.py gives them for Python."""

from __future__ import annotations

from collections import Counter

from .javaproject import SURE, JavaProject, JType
from .javaread import JavaModule
from .testlinks import Link

_Key = tuple[str, int]


def link_java(modules: dict[str, JavaModule]) -> tuple[dict[_Key, list[Link]], Counter]:
    """By file and definition, what it uses; and the calls this explains."""
    links: dict[_Key, dict[_Key, Link]] = {}
    explained: Counter = Counter()
    project = JavaProject(modules)

    def add(source: _Key, key: _Key, line: int, via: str, candidates: int = 1) -> None:
        if source == key:
            return
        found = links.setdefault(source, {})
        old = found.get(key)
        if old is None or (candidates, via == "reference", line) < (
                old.candidates, old.via == "reference", old.line):
            found[key] = Link(key, line, via, candidates)

    for key, made in project.types.items():
        path = project.paths[key]
        if made["def"] is None:
            continue
        own = path, made["def"]
        for parent in project.parents(key):
            if parent.ours and (to := project.types[parent.name]["def"]) is not None:
                add(own, (project.paths[parent.name], to), made["line"], "reference")
        for field in made["fields"]:
            _types(project, path, made["name"], field["type"], field["line"], own, add)
        # What the values of fields use counts for the class.
        first = [] if made["start"] is None else project.method(path, made["start"])["uses"]
        for method in ({"def": made["def"], "returns": None, "params": [], "at": made["line"],
                        "uses": first + made["static"]}, *(project.method(path, n) for n in made["methods"])):
            if method["def"] is None:
                continue
            source = path, method["def"]
            for type_ in (method["returns"], *(p[0] for p in method["params"])):
                _types(project, path, made["name"], type_, method["at"], source, add)
            for use in method["uses"]:
                node = project.node(path, use)
                line = node[4] if node[0] == "c" else node[3]
                targets = project.targets(path, use, JType(key))
                sure = [t for t, how in targets if how == SURE] or [t for t, _ in targets]
                for target in sure:
                    to = project.of(target)["def"]
                    if to is not None:
                        add(source, (target.path, to), line, "reference" if node[0] == "ref" else "call", len(sure))
                if node[0] == "new" and node[1]:
                    _types(project, path, made["name"], node[1], line, source, add)
                    name = node[1][0].rpartition(".")[2]
                elif node[0] == "c":
                    name = node[2]
                    if node[1] is not None and (owner := project.class_named(path, node[1], JType(key))) \
                            and owner.ours and (to := project.types[owner.name]["def"]) is not None:
                        add(source, (project.paths[owner.name], to), line, "reference")
                else:
                    continue
                if sure:
                    explained[path, method["def"], line, name] += 1
    return {source: sorted(found.values(), key=lambda link: link.line) for source, found in links.items()}, explained


def _types(project: JavaProject, path: str, around: str, type_: list | None, line: int, source: _Key, add) -> None:
    if type_ is None:
        return
    key = project.named(type_[0], path, around)
    if ":" in key and (to := project.types[key]["def"]) is not None:
        add(source, (project.paths[key], to), line, "reference")
    for arg in type_[1]:
        _types(project, path, around, arg, line, source, add)
