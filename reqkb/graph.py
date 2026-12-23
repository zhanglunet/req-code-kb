"""Call graph + PageRank ranking.

The Aider repo-map idea in miniature: symbols are nodes, calls are
edges, and PageRank says which symbols matter most -- like academic
citations, the more a function is called, the more important it is.
Reimplemented here; no code copied from Aider.

A call names a function, not a definition, so N same-named definitions
and N calls mean N x N edges. They are never stored one by one: a
caller points at a *group* of definitions sharing a name, and the group
lists its members. The ranking and the neighbours are the same as with
the edges written out, at a cost linear in definitions plus calls.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from .parse import FileInfo

Node = tuple[str, str]  # (file path, qualified symbol name)
# (file path or None for the whole repo, language, simple name)
Group = tuple[str | None, str | None, str]


class CallGraph:
    """Calls resolved to definitions by simple name within a language.

    Same-file definitions win; otherwise every same-named definition
    in the repo is linked (PageRank tolerates the noise, and the
    retrieval score -- not the graph -- does the precise localisation).
    """

    def __init__(self, files: dict[str, FileInfo]) -> None:
        self.members: dict[Group, list[Node]] = {}
        self._groups_of: dict[Node, tuple[Group, Group]] = {}
        for path, info in files.items():
            for qualname in info.symbols:
                node = (path, qualname)
                name = qualname.split(".")[-1]
                groups = ((path, info.language, name), (None, info.language, name))
                self._groups_of[node] = groups
                for group in groups:
                    self.members.setdefault(group, []).append(node)

        self.calls: dict[Node, set[Group]] = {}
        for path, info in files.items():
            for caller, calls in info.calls.items():
                src = (path, caller)
                if src not in self._groups_of:
                    src = (path, "<module>")
                    if src not in self._groups_of:
                        continue
                for name, _lineno in calls:
                    group = (path, info.language, name)
                    if group not in self.members:
                        group = (None, info.language, name)
                        if group not in self.members:
                            continue
                    self.calls.setdefault(src, set()).add(group)
        self.callers_of: dict[Group, list[Node]] = {}
        for src in sorted(self.calls):
            for group in self.calls[src]:
                self.callers_of.setdefault(group, []).append(src)

    @property
    def nodes(self) -> Iterable[Node]:
        return self._groups_of.keys()

    @property
    def link_count(self) -> int:
        """Stored caller -> group links; the edges they stand for can
        outnumber them by the size of each group."""
        return sum(map(len, self.calls.values()))

    def groups_of(self, node: Node) -> tuple[Group, Group]:
        """The groups a definition belongs to: its file's, the repo's."""
        return self._groups_of[node]

    def callees(self, node: Node) -> set[Node]:
        return {
            target for group in self.calls.get(node, ())
            for target in self.members[group]
        } - {node}

    def callee_names(self, node: Node) -> set[str]:
        """Simple names called, leaving out plain recursion."""
        return {group[2] for group in self.calls.get(node, ())
                if self.members[group] != [node]}

    def callers(self, node: Node) -> set[Node]:
        return {
            src for group in self._groups_of[node]
            for src in self.callers_of.get(group, ())
        } - {node}

    def walk(self, frontier: Iterable[Node]) -> Iterator[tuple[Node, Node]]:
        """(node, neighbour) for every callee and caller of the frontier.

        Each neighbour is reported at least once, by the first frontier
        node that reaches it. A group is expanded only once, so many
        same-named nodes do not multiply the work.
        """
        # Expanded group -> the frontier node left out as its own neighbour.
        left_out: tuple[dict[Group, Node | None], ...] = ({}, {})
        for node in frontier:
            for table, groups, seen in (
                (self.members, self.calls.get(node, ()), left_out[0]),
                (self.callers_of, self._groups_of[node], left_out[1]),
            ):
                for group in groups:
                    if group in seen:
                        other = seen[group]
                        if other is not None and other != node:
                            seen[group] = None
                            yield node, other
                        continue
                    seen[group] = None
                    for neighbour in table.get(group, ()):
                        if neighbour == node:
                            seen[group] = node
                        else:
                            yield node, neighbour

    def candidates(self, node: Node) -> list[dict]:
        """How each name called by ``node`` was resolved.

        ``kept`` are the linked definitions, ``excluded`` the same-named
        ones left out, ``reason`` why. More than one kept candidate means
        the call is ambiguous.
        """
        out = []
        for group in sorted(self.calls.get(node, ()), key=lambda g: g[2]):
            path, language, name = group
            kept = self.members[group]
            excluded = [] if path is None else [
                n for n in self.members[(None, language, name)] if n[0] != path
            ]
            if path is not None:
                reason = "same-file"
            else:
                reason = "same-name" if len(kept) > 1 else "unique-name"
            out.append({"name": name, "reason": reason,
                        "kept": sorted(kept), "excluded": sorted(excluded)})
        return out


def pagerank(graph: CallGraph, damping: float = 0.85, iters: int = 100,
             tol: float = 1e-6) -> dict[Node, float]:
    """Classic power-iteration PageRank with dangling-node redistribution.

    A caller gives every member of a group the same share, so shares are
    summed per group; a caller inside its own group (recursion, or a
    same-named definition in its file) takes its share back.
    """
    nodes = sorted(graph.nodes)
    n = len(nodes)
    if n == 0:
        return {}
    index = {node: i for i, node in enumerate(nodes)}
    out_degree = [0] * n
    own_calls = [0] * n  # how many of the called groups contain the caller
    for src, groups in graph.calls.items():
        i = index[src]
        own_calls[i] = sum(group in graph.groups_of(src) for group in groups)
        out_degree[i] = sum(len(graph.members[g]) for g in groups) - own_calls[i]
    dangling_nodes = [i for i in range(n) if out_degree[i] == 0]
    called = [
        ([index[src] for src in srcs], [index[dst] for dst in graph.members[group]])
        for group, srcs in graph.callers_of.items()
    ]
    recursive = [i for i in range(n) if own_calls[i] and out_degree[i]]

    rank = [1.0 / n] * n
    for _ in range(iters):
        share = [r / d if d else 0.0 for r, d in zip(rank, out_degree)]
        incoming = [0.0] * n
        for srcs, dsts in called:
            total = sum([share[i] for i in srcs])
            for i in dsts:
                incoming[i] += total
        for i in recursive:
            incoming[i] -= own_calls[i] * share[i]
        base = (1.0 - damping) / n + damping * sum([rank[i] for i in dangling_nodes]) / n
        new_rank = [base + damping * value for value in incoming]
        delta = max(abs(a - b) for a, b in zip(new_rank, rank))
        rank = new_rank
        if delta < tol:
            break
    return dict(zip(nodes, rank))


def file_scores(files: dict[str, FileInfo],
                rank: dict[Node, float]) -> dict[str, float]:
    """Aggregate symbol PageRank into a per-file score (sum)."""
    scores: dict[str, float] = {path: 0.0 for path in files}
    for (path, _qualname), value in rank.items():
        scores[path] += value
    return scores
