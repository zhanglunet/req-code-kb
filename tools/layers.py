"""How far a case's answer is from what its question names, in steps on a graph.

Scores are split by this distance, so that a change shows which kind of case
it helps (docs/blind-benchmark.md, docs/self-eval.md). Used by blind_bench.py
and selfeval/score.py; nothing here depends on what was retrieved.

    0     the question names the answer
    1, 2  one or two calls away
    3+    further than build_context walks
    ∞     no way there, or nothing to start from
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Iterable

LAYERS = ("0", "1", "2", "3+", "∞")
# Fewer cases than this say little about a layer.
FEW = 10

Step = Callable[[list], Iterable[tuple[Hashable, Hashable]]]


def layer(hops: int | None) -> str:
    return "∞" if hops is None else "3+" if hops > 2 else str(hops)


def distances(starts: Iterable, step: Step) -> dict:
    """Node -> (fewest steps from any start, the node before it).

    ``step`` gives (node, neighbour) pairs for a sorted list of nodes.
    """
    found = {node: (0, None) for node in starts}
    frontier = sorted(found)
    hops = 0
    while frontier:
        hops += 1
        new = {}
        for node, neighbour in step(frontier):
            if neighbour not in found and neighbour not in new:
                new[neighbour] = hops, node
        found.update(new)
        frontier = sorted(new)
    return found


def way(found: dict, node) -> list:
    """The nodes from a start to this one."""
    out = [node]
    while (node := found[node][1]) is not None:
        out.append(node)
    return out[::-1]


def label(files: dict, text: str, targets: list[str]) -> dict:
    """Hops from the identifiers a requirement names to each target file.

    Starts and edges are those of build_context: definitions whose simple name
    is a seed, callers and callees by name. A file whose own name is a seed is
    0 as well. ``why`` tells what is missing when no target can be reached:

        no-seed    no definition of the repository has a name from the text
        no-node    the targets define nothing that is in the graph
        no-path    both are there, with no way between them
    """
    from reqkb.graph import CallGraph
    from reqkb.retrieve import extract_seed_identifiers

    seeds = set(extract_seed_identifiers(text))
    graph = CallGraph(files)
    starts = [node for node in graph.nodes if node[1].rsplit(".", 1)[-1] in seeds]
    found = distances(starts, graph.walk)
    nearest: dict[str, tuple] = {}
    for node, (hops, _) in found.items():
        nearest[node[0]] = min(nearest.get(node[0], (hops, node)), (hops, node))
    for path in files:
        # A text that names the method __init__ does not name every package.
        stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        if stem in seeds and stem != "__init__":
            nearest[path] = 0, None
    hops = {path: nearest[path][0] if path in nearest else None for path in targets}
    out = {"hops": hops}
    if all(n is None for n in hops.values()):
        in_graph = {path for path, _ in graph.nodes}
        out["why"] = ("no-seed" if not starts else
                      "no-path" if in_graph & set(targets) else "no-node")
    out["way"] = {path: [f"{p}:{name}" for p, name in way(found, nearest[path][1])]
                  for path in targets if path in nearest and nearest[path][1]}
    code = [path for path, info in files.items() if info.is_code]
    out["within"] = [round(sum(path in nearest and nearest[path][0] <= n for path in code)
                           / max(1, len(code)), 3) for n in range(3)]
    return out


def nearest_layer(hops: dict[str, int | None]) -> str:
    """The layer of a case with several answers: that of the nearest one,
    since finding any of them is a hit."""
    return layer(min((n for n in hops.values() if n is not None), default=None))
