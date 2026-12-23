"""The grouped call graph must behave exactly like the edges it stands for.

    python3 tests/test_graph.py
"""

import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from reqkb.graph import CallGraph, pagerank  # noqa: E402
from reqkb.parse import FileInfo  # noqa: E402


def make(files):
    """{path: {qualname: [called names]}} -> parsed files."""
    out = {}
    for path, symbols in files.items():
        info = out[path] = FileInfo(path, "")
        info.symbols = {name: line for line, name in enumerate(symbols, 1)}
        info.calls = {name: [(c, 1) for c in calls] for name, calls in symbols.items()}
    return out


def written_out(files):
    """Reference: every call linked to every definition, one by one."""
    nodes = [(p, q) for p, info in files.items() for q in info.symbols]
    edges = {n: set() for n in nodes}
    for path, info in files.items():
        for caller, calls in info.calls.items():
            for name, _ in calls:
                same = [n for n in nodes if n[1].split(".")[-1] == name
                        and files[n[0]].language == info.language]
                local = [n for n in same if n[0] == path]
                edges[path, caller].update(set(local or same) - {(path, caller)})
    return edges


def written_out_rank(edges, damping=0.85):
    n = len(edges)
    rank = dict.fromkeys(edges, 1.0 / n)
    for _ in range(100):
        dangling = sum(rank[v] for v in edges if not edges[v])
        new = dict.fromkeys(edges, (1 - damping) / n + damping * dangling / n)
        for src, dsts in edges.items():
            for dst in dsts:
                new[dst] += damping * rank[src] / len(dsts)
        delta = max(abs(new[v] - rank[v]) for v in edges)
        rank = new
        if delta < 1e-6:
            break
    return rank


class GraphTest(unittest.TestCase):
    def test_same_as_edges_written_out(self):
        rng = random.Random(32)
        for round_ in range(150):
            names = ["a", "b", "c", "d"][:rng.randint(1, 4)]
            symbols = names + [f"K.{n}" for n in names] + [f"L.{n}" for n in names]
            files = make({
                f"f{i}.{rng.choice(['py', 'py', 'js'])}": {
                    s: rng.choices(names + ["missing"], k=rng.randint(0, 3))
                    for s in rng.sample(symbols, rng.randint(1, len(symbols)))
                } for i in range(rng.randint(1, 6))
            })
            graph, edges = CallGraph(files), written_out(files)
            reverse = {n: {s for s in edges if n in edges[s]} for n in edges}
            rank, expected = pagerank(graph), written_out_rank(edges)
            self.assertEqual(set(graph.nodes), set(edges))
            for node in edges:
                self.assertEqual(graph.callees(node), edges[node])
                self.assertEqual(graph.callers(node), reverse[node])
                self.assertEqual(graph.callee_names(node),
                                 {n[1].split(".")[-1] for n in edges[node]})
                self.assertAlmostEqual(rank[node], expected[node], places=12)
            frontier = sorted(rng.sample(sorted(edges), rng.randint(1, len(edges))))
            first = {}
            for node, neighbour in graph.walk(frontier):
                self.assertIn(neighbour, edges[node] | reverse[node])
                first.setdefault(neighbour, node)
            self.assertEqual(first, {
                nb: next(n for n in frontier if nb in edges[n] | reverse[n])
                for nb in set().union(*(edges[n] | reverse[n] for n in frontier))
            }, round_)

    def test_same_named_definitions_do_not_multiply_links(self):
        for size in (50, 200):
            files = {f"def{i}.py": {"worker": []} for i in range(size)}
            files.update({f"use{i}.py": {f"caller_{i}": ["worker"]} for i in range(size)})
            graph = CallGraph(make(files))
            self.assertEqual(graph.link_count, size)
            self.assertEqual(len(graph.callees(("use0.py", "caller_0"))), size)
            self.assertLessEqual(
                len(list(graph.walk(sorted(graph.nodes)))), 2 * size)
            # Many same-named methods in one file, calling each other.
            graph = CallGraph(make({"one.py": {f"C{i}.run": ["run"] for i in range(size)}}))
            self.assertEqual(graph.link_count, size)
            self.assertLessEqual(len(list(graph.walk(sorted(graph.nodes)))), 2 * size)

    def test_candidates_say_what_was_kept_and_why(self):
        graph = CallGraph(make({
            "a.py": {"main": ["save", "load", "only", "print"], "save": []},
            "b.py": {"save": [], "Store.load": [], "only": []},
            "c.py": {"load": []},
        }))
        self.assertEqual(graph.candidates(("a.py", "main")), [
            {"name": "load", "reason": "same-name",
             "kept": [("b.py", "Store.load"), ("c.py", "load")], "excluded": []},
            {"name": "only", "reason": "unique-name",
             "kept": [("b.py", "only")], "excluded": []},
            {"name": "save", "reason": "same-file",
             "kept": [("a.py", "save")], "excluded": [("b.py", "save")]},
        ])

    def test_empty(self):
        self.assertEqual(pagerank(CallGraph({})), {})


if __name__ == "__main__":
    unittest.main()
