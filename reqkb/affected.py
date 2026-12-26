"""Requirements on the call chains: which endpoints and tables each one
touches, and the other way round (docs/chain.md).

A requirement belongs to a function because a commit of it wrote lines
still there; nothing is predicted. That it changed something, or that
its changes are only on the way there, is always told apart.
"""

from __future__ import annotations

from collections import defaultdict

from .chain import MENTION, OPERATIONS, READ, SCHEMA, WRITE, certain, noun, reach, tables_of

Wrote = dict[str, dict[int, str]]  # path -> line -> requirement that last wrote it


def lines_needed(data: dict) -> set[str]:
    """The files whose authors ``mark`` asks for."""
    return {place["path"] for kind in (data["routes"], data["steps"]) for place in kind} \
        | {part[0] for table in data["tables"].values() for part in table["body"]}


def mark(data: dict, wrote: Wrote, requirements: dict[str, dict]) -> dict:
    """The chains, with the requirements of every endpoint, function and
    table. ``requirements`` has the name and title of each by its key."""
    steps = data["steps"]
    # A line belongs to the innermost function around it.
    inner: dict[tuple[str, int], int] = {}
    for at in sorted(range(len(steps)), key=lambda i: steps[i]["line"] - steps[i]["end"]):
        inner.update({(steps[at]["path"], line): at
                      for line in range(steps[at]["line"], steps[at]["end"] + 1)})
    own = defaultdict(set)
    for (path, line), at in inner.items():
        if key := wrote.get(path, {}).get(line):
            own[at].add(key)
    for at, step in enumerate(steps):
        step["reqs"] = sorted(own[at], key=_newest)
    for route in data["routes"]:
        route["reqs"] = _of_lines(wrote, route["path"], route["line"], route["line"])
    for table in data["tables"].values():
        table["reqs"] = sorted({key for path, _, start, end in table["body"]
                                for key in _of_lines(wrote, path, start, end)})

    view = Affected(data)
    by_route, by_table = defaultdict(list), defaultdict(list)
    for key in sorted({k for place in (*steps, *data["routes"], *data["tables"].values())
                       for k in place["reqs"]}, key=_newest):
        found = view.requirement(key)
        for entry in found["routes"]:
            by_route[entry["route"]].append(
                {"key": key, **{k: entry[k] for k in ("changed", "sure", "via")}})
        for entry in found["tables"]:
            by_table[entry["name"]].append(
                {"key": key, "changed": entry["changed"], "sure": entry["sure"]})
    for number, route in enumerate(data["routes"]):
        route["requirements"] = _changed_first(by_route[number])
    for name, table in data["tables"].items():
        table["requirements"] = _changed_first(by_table[name])
    named = {entry["key"] for entries in (*by_route.values(), *by_table.values())
             for entry in entries}
    data["requirements"] = {key: requirements[key] for key in sorted(named, key=_newest)}
    return data


def _of_lines(wrote: Wrote, path: str, start: int, end: int) -> list[str]:
    lines = wrote.get(path, {})
    return sorted({lines[n] for n in range(start, end + 1) if n in lines})


def _newest(key: str) -> tuple[str, int]:
    """PRD-12 before PRD-3: the later of a kind first."""
    kind, _, number = key.rpartition("-")
    return kind, -int(number)


def _changed_first(entries: list[dict]) -> list[dict]:
    return sorted(entries, key=lambda e: (not e["changed"], not e["sure"]))


class Affected:
    """Questions to chains whose requirements are marked."""

    def __init__(self, data: dict) -> None:
        self.data, self.steps = data, data["steps"]
        self.reached = [reach(data, route) for route in data["routes"]]

    def _own(self, route: dict) -> set[int]:
        """The function answering an endpoint; of a class, its methods too."""
        if route["handler"] is None:
            return set()
        handler = self.steps[route["handler"]]
        return {route["handler"], *(call["to"] for call in handler["calls"]
                                    if self.steps[call["to"]]["path"] == handler["path"]
                                    and self.steps[call["to"]]["name"].startswith(handler["name"] + "."))}

    def endpoints(self, steps: set[int], tables: set[str] = frozenset(),
                  declared: set[int] = frozenset()) -> list[dict]:
        """The endpoints that may run one of the steps, use one of the
        tables, or are among those ``declared``. ``via`` names the steps."""
        found = []
        for number, (route, reached) in enumerate(zip(self.data["routes"], self.reached)):
            via = [at for at in reached if at in steps]
            using = {access["table"]: False for at in reached
                     for access in self.steps[at]["tables"] if access["table"] in tables}
            for at, (_, sure) in reached.items():
                for access in self.steps[at]["tables"]:
                    if access["table"] in using:
                        using[access["table"]] |= sure
            if via or using or number in declared:
                found.append({
                    "route": number,
                    **{k: route[k] for k in ("method", "url", "kind", "path", "line")},
                    "changed": number in declared or bool(self._own(route) & steps),
                    "sure": number in declared or any(reached[at][1] for at in via)
                            or any(using.values()),
                    "via": sorted({self.steps[at]["name"] for at in via}),
                    "tables": sorted(using)})
        return found

    def requirement(self, key: str) -> dict:
        """``changed``: it wrote the endpoint's own function or line, or
        code using the table. Otherwise what it wrote is on the way."""
        own = {at for at, step in enumerate(self.steps) if key in step["reqs"]}
        declared = {n for n, route in enumerate(self.data["routes"]) if key in route["reqs"]}
        below = dict.fromkeys(own, True)
        for only_sure in (True, False):
            waiting = list(below)
            for at in waiting:
                for call in self.steps[at]["calls"]:
                    if call["to"] not in below and (not only_sure or certain(call)):
                        below[call["to"]] = only_sure
                        waiting.append(call["to"])
        tables: dict[str, dict] = {}
        for name, table in self.data["tables"].items():
            if key in table["reqs"]:
                tables[name] = {"changed": True, "sure": True, "model": True, "how": set()}
        for at, sure in below.items():
            for access in self.steps[at]["tables"]:
                entry = tables.setdefault(access["table"], {
                    "changed": False, "sure": False, "model": False, "how": set()})
                entry["changed"] |= at in own
                entry["sure"] |= sure
                entry["how"].add(access["how"])
        return {"routes": [{k: v for k, v in entry.items() if k != "tables"}
                           for entry in _changed_first(self.endpoints(own, declared=declared))],
                "tables": _changed_first([
                    {"name": name, **entry, "how": in_order(entry["how"])}
                    for name, entry in sorted(tables.items())])}

    def place(self, path: str, name: str = "") -> list[dict]:
        """The endpoints a change to a file, or one definition in it, may
        reach: they run it, or use the table it is the model of."""
        def meant(found: str) -> bool:
            return not name or found == name or found.startswith(name + ".")

        return self.endpoints(
            {at for at, s in enumerate(self.steps) if s["path"] == path and meant(s["name"])},
            {t for t, table in self.data["tables"].items()
             if any(part[0] == path and meant(part[1]) for part in table["body"])},
            {n for n, route in enumerate(self.data["routes"]) if route["path"] == path}
            if not name else frozenset())

    def table(self, name: str) -> dict:
        table = self.data["tables"][name]
        users = []
        for route, reached in zip(self.data["routes"], self.reached):
            uses = [(access["how"], sure) for at, (_, sure) in reached.items()
                    for access in self.steps[at]["tables"] if access["table"] == name]
            if uses:
                users.append({**{k: route[k] for k in ("method", "url", "kind", "path", "line")},
                              "how": in_order({how for how, _ in uses}),
                              "sure": any(sure for _, sure in uses)})
        return {"name": name, **{k: table[k] for k in ("model", "path", "line", "requirements")},
                "routes": users}


def in_order(how: set[str]) -> list[str]:
    """The uses of a table; that it is named says nothing beside others."""
    return [h for h in (READ, WRITE, SCHEMA) if h in how] or [MENTION] * (MENTION in how)


def in_words(entry: dict) -> str:
    """读、写，不一定走到"""
    parts = ["、".join(OPERATIONS[h] for h in entry["how"])] if entry["how"] else []
    return "，".join([*parts, *([] if entry["sure"] else ["不一定走到"])])


def for_page(data: dict) -> dict:
    """What the page about requirements shows of the chains."""
    view = Affected(data)

    def endpoint(route: dict) -> dict:
        # Addresses with one handler are one endpoint to a reader.
        handler = None if route["handler"] is None else data["steps"][route["handler"]]
        return {"url": f"{route['method']} {route['url']}",
                "handler": f"{handler['path']}:{handler['name']}" if handler else "",
                "tables": {name: in_order(table["how"])
                           for name, table in sorted(tables_of(data, route).items())}}

    return {
        "noun": noun(data),
        "routes": [endpoint(route) for route in data["routes"]],
        "requirements": {key: view.requirement(key) for key in data["requirements"]},
        "files": {path: [{k: entry[k] for k in ("route", "sure", "via", "tables")}
                         for entry in found]
                  for path in sorted(lines_needed(data)) if (found := view.place(path))}}
