"""Verifiable DeepWiki-style code wiki (/wiki/) built on top of site/graph/.

Each project with a narrative overlay in site/wiki/<project>.json gets:
- /wiki/<project>/index.html  (3-column wiki: sidebar, 6 chapters, right rail)
- /wiki/<project>/llms.txt    (structured summary for AI agents)

Every directory, file, table and entry cited by an overlay is checked against
the static graph JSON before rendering. Missing citations fail the build so
the narrative layer cannot silently drift from the verified code facts.
"""

from __future__ import annotations

import html
import json
import re
import shutil
from collections import Counter, defaultdict
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote

import knowledge

ROOT = Path(__file__).resolve().parent
WIKI_DIR = ROOT / "wiki"
KINDS = ("file", "requirement", "code", "table", "entry")
ENTRY_KIND_LABEL = {
    "http": "HTTP 接口",
    "page": "页面",
    "task": "后台任务",
    "schedule": "定时任务",
    "message": "消息",
    "command": "命令行",
}
CHAPTERS = (
    ("section-overview", "01", "项目总览"),
    ("section-architecture", "02", "架构与模块地图"),
    ("section-models", "03", "业务对象与数据模型"),
    ("section-chains", "04", "入口与关键调用链"),
    ("section-evolution", "05", "历史演化与风险点"),
    ("section-agent", "06", "给 AI Agent 的用法"),
)


def _esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def _mermaid_label(text: str, limit: int = 44) -> str:
    """Sanitize label text for Mermaid v10 node labels inside double quotes."""
    s = str(text)
    s = s.replace('"', "'").replace("<", "‹").replace(">", "›")
    s = s.replace("[", "(").replace("]", ")").replace("{", "(").replace("}", ")")
    s = s.replace("\n", " ").replace("\r", " ")
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > limit:
        s = s[: limit - 1] + "…"
    return s


def _safe_json_for_script(data: object) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def _entry_label(row: list) -> str:
    path, method, kind = row[0], row[1], row[2]
    if method:
        return f"{method} {path}"
    return f"{ENTRY_KIND_LABEL.get(kind, kind)} {path}"


def _short_entry(row: list, limit: int = 24) -> str:
    path, method, kind = row[0], row[1], row[2]
    clean = path.replace("/<dynamic>", "/")
    if kind == "command":
        label = clean.replace("manage.py ", "")
    elif method and method != "ANY":
        label = f"{method} {clean}"
    else:
        label = clean
    return label if len(label) <= limit else label[: limit - 1] + "…"


def layer_of(path: str, layers: list[list[str]]) -> int:
    """Which layer's directories hold the file, the deepest one first; -1 for none."""
    found = [(len(d), i) for i, dirs in enumerate(layers) for d in dirs
             if path == d or path.startswith(d.rstrip("/") + "/")]
    return max(found)[1] if found else -1


class GraphIndex:
    """Read-only indexed view over one packed site/graph/<project>.json."""

    def __init__(self, data: dict) -> None:
        self.data = data
        self.name = data["name"]
        self.url = data["url"].rstrip("/")
        self.commit = data["commit"]
        self.date = data["date"]
        self.license = data["license"]
        self.names: dict[str, list[str]] = data.get("names", {})
        self.ways: list[str] = data.get("ways", [""])

        self.offsets: dict[str, int] = {}
        self.counts: dict[str, int] = {}
        cur = 0
        for kind in KINDS:
            self.offsets[kind] = cur
            rows = data.get(kind, [])
            self.counts[kind] = len(rows)
            cur += len(rows)

        self.file_paths: list[str] = [row[0] for row in data.get("file", [])]
        self.file_set: set[str] = set(self.file_paths)
        self.table_by_name: dict[str, tuple[int, list]] = {}
        for ti, row in enumerate(data.get("table", [])):
            self.table_by_name[row[0]] = (ti, row)
        self.entry_by_id: dict[str, tuple[int, list]] = {}
        for ei, row in enumerate(data.get("entry", [])):
            self.entry_by_id[row[7]] = (ei, row)

        self.out_edges: dict[int, list[tuple[str, int, int, str, list]]] = defaultdict(list)
        self.in_edges: dict[int, list[tuple[str, int, int, str, list]]] = defaultdict(list)
        for etype, elist in data.get("edges", {}).items():
            for e in elist:
                src, dst, sure, way_idx = e[0], e[1], e[2], e[3]
                places = e[4] if len(e) > 4 else []
                way = self.ways[way_idx] if way_idx < len(self.ways) else ""
                self.out_edges[src].append((etype, dst, sure, way, places))
                self.in_edges[dst].append((etype, src, sure, way, places))

        self.dir_counts = self._count_dirs()
        self.frameworks = [
            fw for fw, _ in Counter(e[3] for e in data.get("entry", [])).most_common()
            if fw not in knowledge.NO_FRAMEWORK
        ]
        self.total_edges = sum(len(v) for v in data.get("edges", {}).values())
        self._table_stats_cache: dict[int, dict] = {}
        self._tables_reached_cache: dict[int, dict[tuple[str, str], int]] = {}

    def _count_dirs(self) -> dict[str, int]:
        counts: dict[str, int] = Counter()
        for path in self.file_paths:
            parts = path.split("/")
            counts[parts[0]] += 1
            if len(parts) >= 2:
                counts["/".join(parts[:2])] += 1
        return counts

    def dir_file_count(self, prefix: str) -> int:
        clean = prefix.strip("/")
        if clean in self.dir_counts:
            return self.dir_counts[clean]
        needle = clean + "/"
        return sum(1 for p in self.file_paths if p.startswith(needle))

    def github_blob(self, path: str, line: int = 0) -> str:
        encoded = "/".join(quote(seg) for seg in path.split("/"))
        suffix = f"#L{line}" if line else ""
        return f"{self.url}/blob/{self.commit}/{encoded}{suffix}"

    def graph_href(self, kind: str = "", key: str = "", prefix: str = "../../graph/index.html") -> str:
        parts = [self.name]
        if kind:
            parts.append(kind)
        if key:
            parts.append(key)
        return f"{prefix}#/" + "/".join(quote(p, safe="") for p in parts)

    def file_path(self, file_idx: int) -> str:
        if 0 <= file_idx < len(self.file_paths):
            return self.file_paths[file_idx]
        return ""

    def biz_name(self, table_name: str) -> tuple[str, str]:
        info = self.names.get(table_name)
        if info and len(info) >= 2:
            return info[0], info[1]
        if info and len(info) == 1:
            return info[0], ""
        return table_name, ""

    def table_stats(self, table_idx: int) -> dict:
        cached = self._table_stats_cache.get(table_idx)
        if cached is not None:
            return cached
        nid = self.offsets["table"] + table_idx
        e_start = self.offsets["entry"]
        r_start = self.offsets["requirement"]
        r_end = r_start + self.counts["requirement"]

        readers: set[int] = set()
        writers: set[int] = set()
        reqs: set[int] = set()
        for et, src, _, _, _ in self.in_edges[nid]:
            if et == "reads" and src >= e_start:
                readers.add(src)
            elif et == "writes" and src >= e_start:
                writers.add(src)
            if et in ("reads", "writes"):
                for et2, r, _, _, _ in self.in_edges[src]:
                    if et2 == "changed" and r_start <= r < r_end:
                        reqs.add(r)
        result = {
            "readers": len(readers),
            "writers": len(writers),
            "entries": len(readers | writers),
            "reqs": len(reqs),
            "reader_nodes": readers,
            "writer_nodes": writers,
        }
        self._table_stats_cache[table_idx] = result
        return result

    def entry_chain(self, entry_idx: int) -> dict:
        """What one entry runs, what that calls, and the tables it touches.

        The graph keeps an entry's tables on the entry itself. ``table_steps``
        says which of the functions it runs get to each one, certain ones first,
        so that a page never credits a table to a function that cannot.
        """
        nid = self.offsets["entry"] + entry_idx
        c_off = self.offsets["code"]
        t_off = self.offsets["table"]
        e_off = self.offsets["entry"]

        handlers: list[dict] = []
        depends: list[dict] = []
        middleware: list[dict] = []
        seen_code: set[int] = set()

        for et, dst, sure, way, _ in self.out_edges[nid]:
            if et != "runs" or not (c_off <= dst < t_off):
                continue
            ci = dst - c_off
            if ci in seen_code:
                continue
            seen_code.add(ci)
            crow = self.data["code"][ci]
            fpath = self.file_path(crow[1])
            calls: list[dict] = []
            for et2, dst2, sure2, way2, _ in self.out_edges[dst]:
                if et2 == "calls" and c_off <= dst2 < t_off:
                    ci2 = dst2 - c_off
                    cr2 = self.data["code"][ci2]
                    calls.append({
                        "ci": ci2,
                        "name": cr2[0],
                        "file": self.file_path(cr2[1]),
                        "line": cr2[2],
                        "sure": bool(sure2),
                        "way": way2,
                    })
            calls.sort(key=lambda c: (not c["sure"], c["name"]))
            item = {
                "ci": ci,
                "name": crow[0],
                "file": fpath,
                "line": crow[2],
                "sure": bool(sure),
                "way": way,
                "calls": calls[:6],
            }
            if way == "middleware":
                middleware.append(item)
            elif way == "depends":
                depends.append(item)
            else:
                handlers.append(item)
        handlers.sort(key=lambda h: h["way"] != "handler")

        reads: list[tuple[str, int]] = []
        writes: list[tuple[str, int]] = []
        seen_r: dict[str, int] = {}
        seen_w: dict[str, int] = {}
        for et, dst, sure, _, _ in self.out_edges[nid]:
            if not (t_off <= dst < e_off):
                continue
            tname = self.data["table"][dst - t_off][0]
            if tname == "<dynamic>":
                continue
            if et == "reads":
                seen_r[tname] = max(seen_r.get(tname, 0), int(sure))
            elif et == "writes":
                seen_w[tname] = max(seen_w.get(tname, 0), int(sure))
        reads = sorted(seen_r.items(), key=lambda x: (-x[1], x[0]))
        writes = sorted(seen_w.items(), key=lambda x: (-x[1], x[0]))

        steps = [(h["ci"], self.tables_reached(c_off + h["ci"]))
                 for h in handlers + depends + middleware]
        table_steps: dict[tuple[str, str], list[tuple[int, int]]] = {}
        for et, seen in (("reads", seen_r), ("writes", seen_w)):
            for tname, entry_sure in seen.items():
                table_steps[et, tname] = sorted(
                    ((ci, min(entry_sure, reached[et, tname]))
                     for ci, reached in steps if (et, tname) in reached),
                    key=lambda step: -step[1])

        return {
            "handlers": handlers,
            "depends": depends,
            "middleware": middleware,
            "reads": reads,
            "writes": writes,
            "table_steps": table_steps,
        }

    def layer_links(self, layers: list[list[str]]) -> Counter:
        """(from, to) -> certain edges where code of one layer runs, calls or uses another's."""
        f_off, c_off, t_off, e_off = (self.offsets[k] for k in ("file", "code", "table", "entry"))
        of_file = [layer_of(path, layers) for path in self.file_paths]

        def layer(nid: int) -> int:
            if f_off <= nid < f_off + self.counts["file"]:
                fi = nid - f_off
            elif c_off <= nid < t_off:
                fi = self.data["code"][nid - c_off][1]
            elif e_off <= nid < e_off + self.counts["entry"]:
                fi = self.data["entry"][nid - e_off][4]
            else:
                return -1
            return of_file[fi] if fi >= 0 else -1

        links: Counter = Counter()
        for et in ("runs", "calls", "uses"):
            for src, dst, sure, *_ in self.data.get("edges", {}).get(et, []):
                a, b = layer(src), layer(dst)
                if sure and a != b and -1 not in (a, b):
                    links[a, b] += 1
        return links

    def tables_reached(self, start: int) -> dict[tuple[str, str], int]:
        """(reads or writes, table) -> 1 when every step there is certain, else 0."""
        cached = self._tables_reached_cache.get(start)
        if cached is not None:
            return cached
        c_off, t_off, e_off = (self.offsets[k] for k in ("code", "table", "entry"))
        found: dict[tuple[str, str], int] = {}
        for certain in (1, 0):
            seen, todo = {start}, [start]
            while todo:
                for et, dst, sure, _, _ in self.out_edges[todo.pop()]:
                    if sure < certain:
                        continue
                    if et == "calls" and c_off <= dst < t_off and dst not in seen:
                        seen.add(dst)
                        todo.append(dst)
                    elif et in ("reads", "writes") and t_off <= dst < e_off:
                        found.setdefault((et, self.data["table"][dst - t_off][0]), certain)
        self._tables_reached_cache[start] = found
        return found

    def top_prs(self, limit: int = 12) -> list[dict]:
        r_start = self.offsets["requirement"]
        r_count = self.counts["requirement"]
        hits: Counter = Counter()
        for e in self.data.get("edges", {}).get("changed", []):
            if r_start <= e[0] < r_start + r_count:
                hits[e[0] - r_start] += 1
        out: list[dict] = []
        for ri, count in hits.most_common(limit):
            row = self.data["requirement"][ri]
            pr_id, title = row[0], row[1]
            num = pr_id.lstrip("#")
            pr_url = f"{self.url}/issues/{num}" if num.isdigit() else ""
            out.append({"id": pr_id, "title": title, "edges": count, "url": pr_url})
        return out

    def top_changed_files(self, limit: int = 10) -> list[dict]:
        r_start = self.offsets["requirement"]
        r_end = r_start + self.counts["requirement"]
        f_count = self.counts["file"]
        c_off = self.offsets["code"]
        t_off = self.offsets["table"]

        file_reqs: dict[int, set[int]] = defaultdict(set)
        for e in self.data.get("edges", {}).get("changed", []):
            src, dst = e[0], e[1]
            if not (r_start <= src < r_end):
                continue
            if dst < f_count:
                file_reqs[dst].add(src)
            elif c_off <= dst < t_off:
                fi = self.data["code"][dst - c_off][1]
                if fi >= 0:
                    file_reqs[fi].add(src)
        ranked = sorted(file_reqs.items(), key=lambda kv: (-len(kv[1]), self.file_path(kv[0])))[:limit]
        return [{"path": self.file_path(fi), "reqs": len(rset)} for fi, rset in ranked if self.file_path(fi)]


SOURCE_LABELS = {
    "curated": "精编样板",
    "llm": "AI 编写 · 引用已核验",
    "draft": "图谱自动生成",
}


# Texts kept in site/wiki/: written for the project by a person or an AI, not made from the graph.
WRITTEN = ("curated", "llm")


def overlay_source(overlay: dict) -> str:
    src = overlay.get("source", "curated")
    return src if src in SOURCE_LABELS else "curated"


def load_overlays() -> list[dict]:
    if not WIKI_DIR.is_dir():
        return []
    items = [json.loads(p.read_text(encoding="utf-8")) for p in WIKI_DIR.glob("*.json")]
    items.sort(key=lambda ov: (0 if overlay_source(ov) == "curated" else 1, ov["project"].lower()))
    return items


def verify_overlay(graph: dict, overlay: dict) -> dict:
    """Strictly validate every directory, file, table and entry citation."""
    idx = GraphIndex(graph)
    missing: list[str] = []
    counts = {"dirs": 0, "files": 0, "tables": 0, "entries": 0}

    def check_dir(d: str, where: str) -> None:
        counts["dirs"] += 1
        if idx.dir_file_count(d) == 0:
            missing.append(f"dir:{d} ({where})")

    def check_file(f: str, where: str) -> None:
        counts["files"] += 1
        if f not in idx.file_set:
            missing.append(f"file:{f} ({where})")

    def check_table(t: str, where: str) -> None:
        counts["tables"] += 1
        if t not in idx.table_by_name:
            missing.append(f"table:{t} ({where})")

    def check_entry(eid: str, where: str) -> None:
        counts["entries"] += 1
        if eid not in idx.entry_by_id:
            missing.append(f"entry:{eid} ({where})")

    for layer in overlay.get("architecture", {}).get("layers", []):
        where = f"architecture.{layer.get('name', '?')}"
        for d in layer.get("dirs", []):
            check_dir(d, where)
        for f in layer.get("key_files", []):
            check_file(f, where)

    for dom in overlay.get("domains", []):
        where = f"domain.{dom.get('name', '?')}"
        for t in dom.get("tables", []):
            check_table(t, where)
        for f in dom.get("key_files", []):
            check_file(f, where)

    for chain in overlay.get("featured_chains", []):
        where = f"chain.{chain.get('title', '?')}"
        check_entry(chain["entry_id"], where)

    for note in overlay.get("risk_notes", []):
        where = f"risk.{note.get('title', '?')}"
        for f in note.get("files", []):
            check_file(f, where)
        for t in note.get("tables", []):
            check_table(t, where)

    if missing:
        raise ValueError(
            f"Wiki overlay '{overlay.get('project', '?')}' failed citation verification against "
            f"graph '{idx.name}': {', '.join(missing)}"
        )

    total = sum(counts.values())
    return {"total": total, "passed": total, **counts}


def _build_layer_map_data(idx: GraphIndex, overlay: dict) -> dict:
    """Compact 4-layer interactive map payload consumed by LayerMap in wiki.js."""
    layers = [
        ["req", "演化热点", "改动波及最广的 PR"],
        ["object", "业务领域", "按功能归组的模块"],
        ["table", "数据表", "中文业务名与原表"],
        ["page", "核心入口", "接口或后台命令"],
    ]
    nodes: list[dict] = []
    links: list[dict] = []
    node_id_by_table: dict[str, int] = {}
    node_id_by_entry: dict[str, int] = {}

    # Layer 1: Business domains (up to 5)
    domains = overlay.get("domains", [])[:5]
    domain_node_ids: list[tuple[int, dict]] = []
    for dom in domains:
        nid = len(nodes)
        nodes.append({
            "layer": 1,
            "label": dom["name"][:10],
            "title": dom["name"],
            "kind": "领域",
            "desc": dom["desc"],
            "meta": f"覆盖 {len(dom['tables'])} 张数据表",
            "href": "#section-models",
        })
        domain_node_ids.append((nid, dom))

    # Layer 2: Most-connected tables inside those domains (up to 7)
    candidates: list[tuple[int, str, int, int]] = []
    seen_tbl: set[str] = set()
    for di, (_, dom) in enumerate(domain_node_ids):
        for tname in dom["tables"]:
            if tname in seen_tbl or tname not in idx.table_by_name:
                continue
            seen_tbl.add(tname)
            ti, _ = idx.table_by_name[tname]
            st = idx.table_stats(ti)
            candidates.append((st["entries"], tname, di, ti))
    candidates.sort(key=lambda x: (-x[0], x[1]))

    for ec, tname, di, ti in candidates[:7]:
        bname, bdesc = idx.biz_name(tname)
        nid = len(nodes)
        node_id_by_table[tname] = nid
        nodes.append({
            "layer": 2,
            "label": bname[:8],
            "title": f"{bname}（{tname}）",
            "kind": "数据表",
            "desc": bdesc or f"数据表 {tname}",
            "meta": f"关联 {ec} 个入口",
            "href": idx.graph_href("table", tname),
        })
        links.append({"a": domain_node_ids[di][0], "b": nid, "maybe": False})

    # Layer 3: Featured entries (up to 4) + edges to visible tables
    for chain in overlay.get("featured_chains", [])[:4]:
        eid = chain["entry_id"]
        if eid not in idx.entry_by_id:
            continue
        ei, erow = idx.entry_by_id[eid]
        nid = len(nodes)
        node_id_by_entry[eid] = nid
        nodes.append({
            "layer": 3,
            "label": _short_entry(erow, 20),
            "title": _entry_label(erow),
            "kind": ENTRY_KIND_LABEL.get(erow[2], erow[2]),
            "desc": chain["summary"],
            "meta": f"{idx.file_path(erow[4])}:{erow[5]}" if erow[4] >= 0 else "",
            "href": idx.graph_href("entry", eid),
        })
        info = idx.entry_chain(ei)
        for tname, sure in info["writes"]:
            if tname in node_id_by_table:
                links.append({"a": node_id_by_table[tname], "b": nid, "maybe": not bool(sure)})
        for tname, sure in info["reads"]:
            if tname in node_id_by_table and not any(
                lk["a"] == node_id_by_table[tname] and lk["b"] == nid for lk in links
            ):
                links.append({"a": node_id_by_table[tname], "b": nid, "maybe": not bool(sure)})

    # Layer 0: Top PRs linked to matching domains (fallback to first domain if no direct edge)
    top_prs = idx.top_prs(limit=4)
    r_start = idx.offsets["requirement"]
    r_map = {row[0]: r_start + i for i, row in enumerate(idx.data.get("requirement", []))}
    file_to_domain: list[tuple[str, int]] = []
    for nid, dom in domain_node_ids:
        for kf in dom.get("key_files", []):
            file_to_domain.append((kf, nid))
        for tname in dom["tables"]:
            if tname in idx.table_by_name:
                ti, trow = idx.table_by_name[tname]
                fp = idx.file_path(trow[2])
                if fp:
                    file_to_domain.append((fp, nid))

    for pr in top_prs:
        nid = len(nodes)
        short_title = pr["title"][:16] + ("…" if len(pr["title"]) > 16 else "")
        nodes.append({
            "layer": 0,
            "label": f"{pr['id']} {short_title[:10]}",
            "title": f"{pr['id']} {pr['title']}",
            "kind": "PR / issue",
            "desc": f"静态图谱共记录 {pr['edges']} 处现存代码归属边。",
            "meta": pr["url"],
            "href": pr["url"] or idx.graph_href("requirement", pr["id"]),
        })
        rnid = r_map.get(pr["id"])
        linked_domains: set[int] = set()
        if rnid is not None:
            f_count = idx.counts["file"]
            c_off = idx.offsets["code"]
            t_off = idx.offsets["table"]
            changed_files: set[str] = set()
            for et, dst, _, _, _ in idx.out_edges[rnid]:
                if et != "changed":
                    continue
                if dst < f_count:
                    changed_files.add(idx.file_path(dst))
                elif c_off <= dst < t_off:
                    fp = idx.file_path(idx.data["code"][dst - c_off][1])
                    if fp:
                        changed_files.add(fp)
            for fp, dnid in file_to_domain:
                if fp in changed_files:
                    linked_domains.add(dnid)
        if not linked_domains and domain_node_ids:
            linked_domains.add(domain_node_ids[0][0])
        for dnid in sorted(linked_domains)[:3]:
            links.append({"a": nid, "b": dnid, "maybe": True})

    return {"layers": layers, "nodes": nodes, "links": links}


def _arch_mermaid(idx: GraphIndex, overlay: dict) -> str:
    layers = overlay.get("architecture", {}).get("layers", [])
    domains = overlay.get("domains", [])
    lines = ["flowchart TB"]
    for i, layer in enumerate(layers):
        lid = f"L{i}"
        total_f = sum(idx.dir_file_count(d) for d in layer.get("dirs", []))
        lbl = _mermaid_label(f"{layer['name']} ({total_f} 文件)", 40)
        lines.append(f'  {lid}["{lbl}"]')
    links = idx.layer_links([layer.get("dirs", []) for layer in layers])
    for a in range(len(layers)):
        for b in range(a + 1, len(layers)):
            there, back = links[a, b], links[b, a]
            if there or back:
                src, dst = (a, b) if there >= back else (b, a)
                less = min(there, back)
                label = f"{max(there, back)} 条" + (f"，反向 {less} 条" if less else "")
                lines.append(f'  L{src} -->|"{label}"| L{dst}')
    if domains:
        lines.append('  subgraph DOM["核心业务域与数据表"]')
        for j, dom in enumerate(domains):
            did = f"D{j}"
            lbl = _mermaid_label(f"{dom['name']} ({len(dom['tables'])} 表)", 32)
            lines.append(f'    {did}["{lbl}"]')
        lines.append("  end")
        for j, dom in enumerate(domains):
            files = {idx.file_path(idx.table_by_name[t][1][2]) for t in dom["tables"] if t in idx.table_by_name}
            owners = {layer_of(f, [layer.get("dirs", []) for layer in layers]) for f in files}
            lines += [f"  L{i} -.-> D{j}" for i in sorted(owners - {-1})]
    return "\n".join(lines)


# Middleware and dependencies drawn in one diagram; the table under it has them all.
CHAIN_SIDE_STEPS = 3


def _chain_mermaid(idx: GraphIndex, entry_row: list, info: dict) -> str:
    lines = ["flowchart LR"]
    lines.append(f'  E0(["{_mermaid_label(_short_entry(entry_row, 30), 34)}"])')

    drawn: dict[int, str] = {}
    for mi, mw in enumerate(info["middleware"][:CHAIN_SIDE_STEPS]):
        drawn[mw["ci"]] = mid = f"M{mi}"
        lines.append(f'  {mid}["{_mermaid_label("中间件: " + mw["name"], 30)}"]')
        lines.append(f"  E0 {'-->' if mw['sure'] else '-.->'} {mid}")
    for di, dep in enumerate(info["depends"][:CHAIN_SIDE_STEPS]):
        drawn[dep["ci"]] = did = f"P{di}"
        lines.append(f'  {did}["{_mermaid_label("依赖: " + dep["name"], 30)}"]')
        lines.append(f"  E0 {'-->' if dep['sure'] else '-.->'} {did}")

    for hi, h in enumerate(info["handlers"][:3]):
        drawn[h["ci"]] = hid = f"H{hi}"
        lines.append(f'  {hid}["{_mermaid_label(h["name"], 40)}"]')
        arrow = "-->" if h["sure"] else "-.->"
        lines.append(f"  E0 {arrow} {hid}")
        for ci, c in enumerate(h["calls"][:3]):
            cid = f"C{hi}_{ci}"
            lines.append(f'  {cid}["{_mermaid_label(c["name"], 26)}"]')
            c_arrow = "-->" if c["sure"] else "-.->"
            lines.append(f"  {hid} {c_arrow} {cid}")

    shown_tables: list[tuple[str, str, int]] = []
    seen: set[str] = set()
    for tname, sure in info["writes"][:4]:
        seen.add(tname)
        shown_tables.append(("写", tname, sure))
    for tname, sure in info["reads"][:4]:
        if tname not in seen:
            shown_tables.append(("读", tname, sure))

    for ti, (mode, tname, sure) in enumerate(shown_tables):
        tid = f"T{ti}"
        bname, _ = idx.biz_name(tname)
        lbl = _mermaid_label(f"{mode}: {bname} ({tname})", 32)
        lines.append(f'  {tid}[("{lbl}")]')
        # From a drawn function that gets to the table; from the entry
        # when only functions left out of the diagram do.
        way = "writes" if mode == "写" else "reads"
        source, t_sure = next(
            ((drawn[ci], s) for ci, s in info["table_steps"][way, tname] if ci in drawn),
            ("E0", sure))
        lines.append(f"  {source} {'-->' if t_sure else '-.->'} {tid}")

    return "\n".join(lines)


def _badge_fact() -> str:
    return '<span class="wiki-badge is-fact" title="由 reqkb export 从源码与 Git 历史静态提取">源码事实</span>'


def _badge_guide() -> str:
    return '<span class="wiki-badge is-guide" title="基于静态图谱整理，引用的文件/表/入口已在构建期核验">业务解读</span>'


def _mermaid_card(caption: str, code: str) -> str:
    return (
        '<div class="mermaid-card">'
        f'<div class="mermaid-bar"><span>{_esc(caption)}</span>'
        '<button type="button" class="mermaid-expand" aria-expanded="false">宽屏展开</button></div>'
        f'<pre class="mermaid">{html.escape(code)}</pre></div>'
    )


def _render_project_page(
    idx: GraphIndex,
    overlay: dict,
    verif: dict,
    all_overlays: list[dict],
    generated: str,
    render: Callable[..., str],
    base_url: str,
) -> tuple[str, str]:
    """Return (html_page, llms_txt)."""
    name = idx.name
    tagline = overlay["tagline"]
    short_sha = idx.commit[:7]
    lic_name, lic_path = idx.license[0], idx.license[1]
    lic_url = idx.github_blob(lic_path)
    repo_tree_url = f"{idx.url}/tree/{idx.commit}"
    graph_url = idx.graph_href()

    # ----- Section 1: Overview -----
    ov = overlay["overview"]
    how_items = "".join(f"<li>{_esc(step)}</li>" for step in ov.get("how_it_works", []))
    reader_cards = "".join(
        f'<a class="wiki-reader-card" href="{_esc(r["target"])}">'
        f'<strong>{_esc(r["role"])}</strong><span>{_esc(r["desc"])}</span></a>'
        for r in ov.get("readers", [])
    )
    stats_strip = (
        '<div class="wiki-stats">'
        f'<div><b>{idx.counts["entry"]:,}</b><span>入口（接口/命令）</span></div>'
        f'<div><b>{idx.counts["code"]:,}</b><span>函数与类</span></div>'
        f'<div><b>{idx.counts["table"]:,}</b><span>数据表</span></div>'
        f'<div><b>{idx.counts["requirement"]:,}</b><span>PR / issue</span></div>'
        f'<div><b>{idx.total_edges:,}</b><span>静态关系边</span></div>'
        f'<div><b>{len(idx.data.get("unknown", [])):,}</b><span>未知 / 动态边界</span></div>'
        "</div>"
    )
    libs = idx.data.get("libraries", [])
    lib_chips = "".join(
        f'<a class="chip" href="../../graph/index.html#/library/{quote(lib[0], safe="")}/{quote(lib[1], safe="")}">'
        f'{_esc(lib[1])}</a>'
        for lib in libs[:18]
    )
    lib_more = f'<span class="muted">等共 {len(libs)} 个直接依赖</span>' if len(libs) > 18 else ""
    sec_overview = (
        '<section id="section-overview" class="wiki-chapter">'
        f'<div class="wiki-ch-head"><h2><span class="wiki-ch-num">01</span>项目总览</h2>{_badge_guide()}</div>'
        f'<p class="wiki-prose">{_esc(ov["summary"])}</p>'
        f'<div class="wiki-callout"><h3>核心工作闭环</h3><ol>{how_items}</ol></div>'
        f'<div class="wiki-reader-grid">{reader_cards}</div>'
        f'<div class="wiki-subhead"><h3>代码库静态规模</h3>{_badge_fact()}</div>'
        f'{stats_strip}'
        + (f'<div class="wiki-libs"><span class="muted">主要直接依赖：</span>{lib_chips}{lib_more}</div>' if lib_chips else "") +
        "</section>"
    )

    # ----- Section 2: Architecture & Map -----
    arch = overlay["architecture"]
    layer_cards = []
    for layer in arch.get("layers", []):
        fcount = sum(idx.dir_file_count(d) for d in layer.get("dirs", []))
        dir_chips = "".join(f'<span class="chip"><code>{_esc(d)}</code></span>' for d in layer.get("dirs", []))
        file_links = "".join(
            f'<a class="wiki-file-link" href="{_esc(idx.github_blob(fp))}" target="_blank" rel="noopener noreferrer">'
            f'<code>{_esc(fp)}</code></a>'
            for fp in layer.get("key_files", [])
        )
        files_row = f'<div class="wiki-key-files"><span class="muted">代表文件：</span>{file_links}</div>' if file_links else ""
        layer_cards.append(
            '<div class="wiki-layer-card">'
            f'<div class="wiki-layer-top"><h3>{_esc(layer["name"])}</h3><span class="pill">{fcount} 个文件</span></div>'
            f'<p>{_esc(layer["role"])}</p>'
            f'<div class="wiki-dir-row">{dir_chips}</div>'
            f'{files_row}</div>'
        )

    map_payload = _build_layer_map_data(idx, overlay)
    map_box = (
        '<div class="omap wiki-map" id="wiki-layer-map" data-view="3d">'
        '<div class="omap-bar">'
        '<div class="omap-modes" role="group" aria-label="视图切换">'
        '<button type="button" data-mode="3d" aria-pressed="true">三维分层</button>'
        '<button type="button" data-mode="flat" aria-pressed="false">平面展开</button>'
        "</div>"
        '<p class="omap-tip">悬停看连线，点击节点看说明与源码入口<span>；按住空白处可拖动旋转</span></p>'
        "</div>"
        '<div class="omap-stage"><svg aria-hidden="true"></svg></div>'
        '<div class="omap-about" id="wiki-map-about"><p>点击任意节点，查看它对应的业务说明、静态统计和全量图谱入口。</p></div>'
        f'<script type="application/json" id="wiki-map-data">{_safe_json_for_script(map_payload)}</script>'
        "</div>"
    )

    top_dirs = Counter()
    for p in idx.file_paths:
        parts = p.split("/")
        key = "/".join(parts[:2]) if len(parts) >= 2 else "(root)"
        top_dirs[key] += 1
    dir_rows = "".join(
        f'<tr><td><code>{_esc(d)}</code></td><td class="num">{cnt}</td></tr>'
        for d, cnt in top_dirs.most_common(12)
    )
    sec_arch = (
        '<section id="section-architecture" class="wiki-chapter">'
        f'<div class="wiki-ch-head"><h2><span class="wiki-ch-num">02</span>架构与模块地图</h2>{_badge_guide()}</div>'
        f'<p class="wiki-prose">{_esc(arch["summary"])}</p>'
        f'<div class="wiki-layer-grid">{"".join(layer_cards)}</div>'
        f'<div class="wiki-subhead"><h3>交互式分层关系图</h3>{_badge_fact()}</div>'
        f'{map_box}'
        f'<div class="wiki-subhead"><h3>模块层级图（Mermaid）</h3>{_badge_fact()}</div>'
        f'{_mermaid_card("模块分层与核心业务域 · Mermaid 本地渲染", _arch_mermaid(idx, overlay))}'
        '<p class="muted">实线从调用方指向被调用方，数字是图谱里两层之间确定的运行、调用和引用关系；'
        '虚线指向在这一层定义的数据表。两层之间没有线，表示图谱没有查到这类关系，不等于没有。</p>'
        f'<details class="wiki-group"><summary>高频目录分布（Top 12 目录）</summary>'
        f'<div class="table-wrap"><table><thead><tr><th>目录路径</th><th class="num">文件数</th></tr></thead>'
        f'<tbody>{dir_rows}</tbody></table></div></details>'
        "</section>"
    )

    # ----- Section 3: Data Models -----
    domain_cards = []
    for dom in overlay.get("domains", []):
        t_chips = "".join(
            f'<a class="chip" href="{_esc(idx.graph_href("table", t))}">'
            f'{_esc(idx.biz_name(t)[0])} <span class="muted">{_esc(t)}</span></a>'
            for t in dom["tables"]
        )
        f_links = "".join(
            f'<a class="wiki-file-link" href="{_esc(idx.github_blob(f))}" target="_blank" rel="noopener noreferrer">'
            f'<code>{_esc(f)}</code></a>'
            for f in dom.get("key_files", [])
        )
        domain_cards.append(
            '<div class="wiki-domain-card">'
            f'<h3>{_esc(dom["name"])} <span class="wiki-count-inline">{len(dom["tables"])} 表</span></h3>'
            f'<p>{_esc(dom["desc"])}</p>'
            f'<div class="wiki-chip-wrap">{t_chips}</div>'
            + (f'<div class="wiki-key-files"><span class="muted">模型/路由：</span>{f_links}</div>' if f_links else "")
            + "</div>"
        )

    table_rows_data = []
    for ti, trow in enumerate(idx.data.get("table", [])):
        tname, model_name, f_idx, line_no = trow[0], trow[1], trow[2], trow[3]
        if tname == "<dynamic>":
            continue
        bname, bdesc = idx.biz_name(tname)
        st = idx.table_stats(ti)
        fp = idx.file_path(f_idx)
        search_txt = f"{tname} {bname} {bdesc} {model_name} {fp}".lower()
        loc_cell = (
            f'<a href="{_esc(idx.github_blob(fp, line_no))}" target="_blank" rel="noopener noreferrer">'
            f'<code>{_esc(fp)}:{line_no}</code></a>'
            if fp else '<span class="muted">—</span>'
        )
        table_rows_data.append((
            -st["entries"],
            f'<tr data-filter-row="{_esc(search_txt)}">'
            f'<td><strong>{_esc(bname)}</strong>'
            + (f'<br><span class="muted">{_esc(bdesc)}</span>' if bdesc else "")
            + '</td>'
            f'<td><code>{_esc(tname)}</code></td>'
            f'<td>{f"<code>{_esc(model_name)}</code>" if model_name else "<span class=muted>—</span>"}</td>'
            f'<td class="num">{st["readers"]} / {st["writers"]}</td>'
            f'<td class="num">{st["reqs"]}</td>'
            f'<td>{loc_cell}</td>'
            f'<td><a href="{_esc(idx.graph_href("table", tname))}">影响面 →</a></td>'
            "</tr>",
        ))
    table_rows_data.sort(key=lambda x: x[0])
    real_table_count = len(table_rows_data)
    sec_models = (
        '<section id="section-models" class="wiki-chapter">'
        f'<div class="wiki-ch-head"><h2><span class="wiki-ch-num">03</span>业务对象与数据模型</h2>{_badge_guide()}</div>'
        f'<p class="wiki-prose">按业务领域归组核心数据表，中文业务名来自图谱注解；点击任意表名可跳到全量图谱反查谁在读写它。</p>'
        f'<div class="wiki-domain-grid">{"".join(domain_cards)}</div>'
        f'<div class="wiki-subhead"><h3>全部数据表目录（共 {real_table_count} 张）</h3>{_badge_fact()}</div>'
        '<div class="wiki-filter-bar">'
        '<input type="search" id="wiki-table-filter" class="wiki-filter-input" '
        'placeholder="筛选表名、中文业务名或 Model 类…" aria-label="筛选数据表">'
        f'<span id="wiki-table-count" class="muted">共 {real_table_count} 张表</span></div>'
        '<div class="table-wrap"><table class="wiki-data-table">'
        '<thead><tr><th>业务名称</th><th>数据表</th><th>Model</th>'
        '<th class="num">读/写入口</th><th class="num">关联 PR</th><th>定义位置</th><th>图谱</th></tr></thead>'
        f'<tbody>{"".join(r for _, r in table_rows_data)}</tbody></table></div>'
        "</section>"
    )

    # ----- Section 4: Featured Chains & Entry Directory -----
    chain_blocks = []
    for chain in overlay.get("featured_chains", []):
        eid = chain["entry_id"]
        ei, erow = idx.entry_by_id[eid]
        info = idx.entry_chain(ei)
        epath = idx.file_path(erow[4])
        eloc = f'{epath}:{erow[5]}' if epath else ""
        step_rows = []
        steps = ([("处理函数", h) for h in info["handlers"]]
                 + [("依赖", d) for d in info["depends"]]
                 + [("中间件", m) for m in info["middleware"]])
        for role, h in steps:
            sub = "、".join(f'<code>{_esc(c["name"])}</code>' for c in h["calls"][:4]) or '<span class="muted">—</span>'
            badge = '<span class="wiki-sure">确定</span>' if h["sure"] else '<span class="wiki-maybe">可能</span>'
            hloc = (
                f'<a href="{_esc(idx.github_blob(h["file"], h["line"]))}" target="_blank" rel="noopener noreferrer">'
                f'<code>{_esc(h["file"])}:{h["line"]}</code></a>'
                if h["file"] else "—"
            )
            step_rows.append(
                f'<tr><td>{role}</td><td><code>{_esc(h["name"])}</code></td><td>{badge}</td><td>{hloc}</td><td>{sub}</td></tr>'
            )
        table_chips = "".join(
            f'<a class="chip is-write" href="{_esc(idx.graph_href("table", t))}">写 · {_esc(idx.biz_name(t)[0])} ({_esc(t)})</a>'
            for t, _ in info["writes"][:6]
        ) + "".join(
            f'<a class="chip is-read" href="{_esc(idx.graph_href("table", t))}">读 · {_esc(idx.biz_name(t)[0])} ({_esc(t)})</a>'
            for t, _ in info["reads"][:6]
            if t not in {w[0] for w in info["writes"][:6]}
        )
        chain_blocks.append(
            '<article class="wiki-chain-card">'
            f'<div class="wiki-chain-head"><div><h3>{_esc(chain["title"])}</h3>'
            f'<p class="wiki-entry-sig"><code>{_esc(_entry_label(erow))}</code>'
            + (f' · <a href="{_esc(idx.github_blob(epath, erow[5]))}" target="_blank" rel="noopener noreferrer">{_esc(eloc)}</a>' if eloc else "")
            + '</p></div>'
            f'<a class="pill pill-accent" href="{_esc(idx.graph_href("entry", eid))}">在图谱追踪 →</a></div>'
            f'<p class="wiki-prose">{_badge_guide()} {_esc(chain["summary"])}</p>'
            f'<p class="wiki-impact"><strong>改动影响提示：</strong>{_esc(chain["impact"])}</p>'
            f'{_mermaid_card("静态调用链与读写表 · 实线=确定 / 虚线=可能", _chain_mermaid(idx, erow, info))}'
            + f'<p class="muted">图中最多画 {CHAIN_SIDE_STEPS} 个依赖、{CHAIN_SIDE_STEPS} 个中间件和读写各 4 张表；'
            '表从能查到它的函数连出，中间可能隔着没画出的调用。全部函数见下表，全部数据表见图谱。</p>'
            + (f'<div class="wiki-chip-wrap">{table_chips}</div>' if table_chips else "")
            + (
                '<div class="table-wrap"><table><thead><tr><th>角色</th><th>符号</th><th>依据</th><th>源码位置</th><th>下游调用</th></tr></thead>'
                f'<tbody>{"".join(step_rows)}</tbody></table></div>'
                if step_rows else ""
            )
            + "</article>"
        )

    # Group all entries by prefix/kind
    groups: dict[str, list[list]] = defaultdict(list)
    for erow in idx.data.get("entry", []):
        if erow[2] == "command":
            gname = "命令行与后台任务"
        else:
            clean = erow[0].replace("/<dynamic>", "/").strip("/")
            segs = [s for s in clean.split("/") if s]
            gname = f"/{'/'.join(segs[:2])}" if len(segs) >= 2 else (f"/{segs[0]}" if segs else "/")
        groups[gname].append(erow)

    entry_group_html = []
    for gname, erows in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        items = []
        for erow in sorted(erows, key=lambda r: r[0]):
            lbl = _entry_label(erow)
            efp = idx.file_path(erow[4])
            eloc = f"{efp}:{erow[5]}" if efp else ""
            sblob = f"{gname} {lbl} {efp} {erow[3]}".lower()
            items.append(
                f'<li data-entry-item="{_esc(sblob)}">'
                f'<a href="{_esc(idx.graph_href("entry", erow[7]))}"><code>{_esc(lbl)}</code></a>'
                f'<span class="muted">{_esc(erow[3])}</span>'
                + (
                    f'<a class="wiki-entry-loc" href="{_esc(idx.github_blob(efp, erow[5]))}" target="_blank" rel="noopener noreferrer">'
                    f'{_esc(eloc)}</a>'
                    if eloc else ""
                )
                + "</li>"
            )
        entry_group_html.append(
            f'<details class="wiki-group" data-entry-group>'
            f'<summary><span><code>{_esc(gname)}</code></span><span class="pill">{len(erows)} 个入口</span></summary>'
            f'<ul class="wiki-entry-list">{"".join(items)}</ul></details>'
        )

    sec_chains = (
        '<section id="section-chains" class="wiki-chapter">'
        f'<div class="wiki-ch-head"><h2><span class="wiki-ch-num">04</span>入口与关键调用链</h2>{_badge_fact()}</div>'
        f'<p class="wiki-prose">精选最具代表性的核心入口展示端到端调用链（中间件 → 处理函数 → 下游调用 → 读写表）；实线为静态确定边，虚线为可能边。</p>'
        f'{"".join(chain_blocks)}'
        f'<div class="wiki-subhead"><h3>全部入口分组目录（共 {idx.counts["entry"]} 个）</h3>{_badge_fact()}</div>'
        '<div class="wiki-filter-bar">'
        '<input type="search" id="wiki-entry-filter" class="wiki-filter-input" '
        'placeholder="筛选接口路径、命令或文件路径…" aria-label="筛选全部入口">'
        f'<span id="wiki-entry-count" class="muted">共 {idx.counts["entry"]} 个入口</span></div>'
        f'<div class="wiki-groups">{"".join(entry_group_html)}</div>'
        "</section>"
    )

    # ----- Section 5: Evolution & Risks -----
    risk_cards = []
    for note in overlay.get("risk_notes", []):
        rf = "".join(
            f'<a class="wiki-file-link" href="{_esc(idx.github_blob(f))}" target="_blank" rel="noopener noreferrer"><code>{_esc(f)}</code></a>'
            for f in note.get("files", [])
        )
        rt = "".join(
            f'<a class="chip" href="{_esc(idx.graph_href("table", t))}">{_esc(idx.biz_name(t)[0])} ({_esc(t)})</a>'
            for t in note.get("tables", [])
        )
        risk_cards.append(
            '<div class="wiki-risk-card">'
            f'<h3>{_esc(note["title"])}</h3>'
            f'<p>{_esc(note["body"])}</p>'
            f'<div class="wiki-chip-wrap">{rt}{rf}</div></div>'
        )

    pr_row_items = []
    for p in idx.top_prs(10):
        if p["url"]:
            id_cell = (
                f'<a href="{_esc(p["url"])}" target="_blank" rel="noopener noreferrer">'
                f'<code>{_esc(p["id"])}</code></a>'
            )
        else:
            id_cell = f'<code>{_esc(p["id"])}</code>'
        pr_row_items.append(
            f'<tr><td>{id_cell}</td>'
            f'<td>{_esc(p["title"])}</td>'
            f'<td class="num">{p["edges"]}</td>'
            f'<td><a href="{_esc(idx.graph_href("requirement", p["id"]))}">查波及 →</a></td></tr>'
        )
    pr_rows = "".join(pr_row_items)
    hot_file_rows = "".join(
        f'<tr><td><a href="{_esc(idx.github_blob(hf["path"]))}" target="_blank" rel="noopener noreferrer">'
        f'<code>{_esc(hf["path"])}</code></a></td><td class="num">{hf["reqs"]}</td></tr>'
        for hf in idx.top_changed_files(10)
    )
    unknown_reasons = Counter(u[0] for u in idx.data.get("unknown", []))
    unknown_summary = "、".join(f"{_esc(k)} {v} 处" for k, v in unknown_reasons.most_common()) or "无记录"
    if not pr_rows:  # titles of commits without numbers
        pr_rows = '<tr><td colspan="4" class="muted">这个仓库的提交标题没有写 PR 或 issue 编号，所以没有这项数据，不代表没有改动过。</td></tr>'
        hot_file_rows = hot_file_rows or '<tr><td colspan="2" class="muted">同上，没有这项数据。</td></tr>'
    sec_evolution = (
        '<section id="section-evolution" class="wiki-chapter">'
        f'<div class="wiki-ch-head"><h2><span class="wiki-ch-num">05</span>历史演化与风险点</h2>{_badge_guide()}</div>'
        f'<div class="wiki-risk-grid">{"".join(risk_cards)}</div>'
        f'<div class="wiki-subhead"><h3>变更波及最广的 PR / Issue（Top 10）</h3>{_badge_fact()}</div>'
        '<div class="table-wrap"><table><thead><tr><th>编号</th><th>标题</th><th class="num">关联归属边</th><th>图谱</th></tr></thead>'
        f'<tbody>{pr_rows}</tbody></table></div>'
        f'<div class="wiki-subhead"><h3>最多需求改动过的核心文件（Top 10）</h3>{_badge_fact()}</div>'
        '<div class="table-wrap"><table><thead><tr><th>文件路径</th><th class="num">关联 PR / issue 数</th></tr></thead>'
        f'<tbody>{hot_file_rows}</tbody></table></div>'
        '<div class="wiki-callout is-warn">'
        f'<h3>未知与动态边界（{len(idx.data.get("unknown", []))} 处）</h3>'
        f'<p>静态分析不会伪造“找不到就等于没有”的结论。本提交共记录 {len(idx.data.get("unknown", []))} 处动态或未解析边界（{_esc(unknown_summary)}），'
        '涉及环境变量路径前缀、动态派发或反射调用时，请在修改前结合源码与测试确认。</p></div>'
        "</section>"
    )

    # ----- Section 6: For AI Agents -----
    prompts_html = "".join(
        f'<pre><code>{_esc(q)}</code></pre>' for q in overlay.get("agent_prompts", [])
    )
    llms_abs = f"{base_url.rstrip('/')}/wiki/{name}/llms.txt"
    sec_agent = (
        '<section id="section-agent" class="wiki-chapter">'
        f'<div class="wiki-ch-head"><h2><span class="wiki-ch-num">06</span>给 AI Agent 的用法</h2>{_badge_fact()}</div>'
        '<p class="wiki-prose">本页已同时生成精简机器可读版 <code>llms.txt</code>，可直接喂给 Claude Code、Cursor、Codex 等工具作为项目背景：</p>'
        '<div class="wiki-agent-links">'
        f'<a class="btn btn-primary" href="llms.txt">打开 {name}/llms.txt</a>'
        f'<a class="btn btn-secondary" href="{_esc(graph_url)}">打开全量图谱</a>'
        '<a class="btn btn-secondary" href="../../docs/mcp.html">了解只读 MCP</a></div>'
        f'<p class="muted">公网地址：<code>{_esc(llms_abs)}</code></p>'
        '<h3>即贴即用提问示例</h3>'
        f'{prompts_html}'
        '<h3>本地复现本项目的图谱</h3>'
        f'<pre><code>git clone {_esc(idx.url)}.git\n'
        f'cd {_esc(name)} && git checkout {_esc(short_sha)}\n'
        f'reqkb export --repo . --commit {_esc(short_sha)} --system {_esc(name)} --release {_esc(short_sha)} --id "#\\d+" --out facts.jsonl\n'
        'reqkb mcp --store .</code></pre>'
        "</section>"
    )

    # ----- 3-Column Shell -----
    src_kind = overlay_source(overlay)
    src_label = SOURCE_LABELS[src_kind]
    src_cls = "wiki-badge is-source is-draft" if src_kind == "draft" else "wiki-badge is-source"
    switcher = "".join(
        f'<a href="../{_esc(o["project"])}/index.html"'
        + (' aria-current="page"' if o["project"] == name else "")
        + f'>{_esc(o["project"])}</a>'
        for o in all_overlays
    )
    chapter_links = "".join(
        f'<a href="#{cid}"><span>{num}</span>{_esc(lbl)}</a>' for cid, num, lbl in CHAPTERS
    )
    sidebar = (
        '<aside class="wiki-sidebar">'
        '<details class="wiki-nav-drawer" open>'
        '<summary class="wiki-drawer-toggle">章节目录与项目信息</summary>'
        '<div class="wiki-side-card">'
        '<div class="wiki-switcher-head">'
        '<p class="wiki-side-label">切换项目</p>'
        f'<a class="wiki-switcher-all" href="../index.html">全部 {len(all_overlays)} 个 →</a>'
        '</div>'
        f'<div class="wiki-switcher wiki-switcher-list">{switcher}</div>'
        '</div>'
        '<div class="wiki-side-card">'
        f'<p class="wiki-repo-slug"><a href="{_esc(idx.url)}" target="_blank" rel="noopener noreferrer">{_esc(overlay["repo_slug"])}</a></p>'
        f'<div class="wiki-meta-kv">'
        f'<span>快照提交</span><code>{_esc(short_sha)}</code>'
        f'<span>代码日期</span><span>{_esc(idx.date)}</span>'
        f'<span>主要框架</span><span>{_esc("、".join(idx.frameworks) or "—")}</span>'
        f'<span>许可证</span><a href="{_esc(lic_url)}" target="_blank" rel="noopener noreferrer">{_esc(lic_name)}</a>'
        '</div>'
        f'<p class="wiki-verified-pill">✓ 已核验 {verif["passed"]}/{verif["total"]} 处引用</p>'
        '</div>'
        '<nav class="wiki-chapters" aria-label="百科章节">'
        '<p class="wiki-side-label">本页章节</p>'
        f'{chapter_links}</nav>'
        '</details></aside>'
    )

    rail = (
        '<aside class="wiki-rail">'
        '<div class="wiki-rail-card">'
        '<p class="wiki-side-label">快捷入口</p>'
        f'<a href="{_esc(graph_url)}">全量交互图谱 →</a>'
        '<a href="llms.txt">项目 llms.txt →</a>'
        f'<a href="{_esc(repo_tree_url)}" target="_blank" rel="noopener noreferrer">GitHub 固定提交 ↗</a>'
        '<a href="../../docs/repo-wiki-plan.html">架构与路线规划 →</a>'
        '</div>'
        '<div class="wiki-rail-card">'
        '<p class="wiki-side-label">构建期引用核验</p>'
        '<dl class="wiki-verif-dl">'
        f'<dt>目录前缀</dt><dd>{verif["dirs"]} ✓</dd>'
        f'<dt>代表文件</dt><dd>{verif["files"]} ✓</dd>'
        f'<dt>数据表</dt><dd>{verif["tables"]} ✓</dd>'
        f'<dt>入口 ID</dt><dd>{verif["entries"]} ✓</dd>'
        '</dl>'
        '<p class="wiki-rail-note">所有叙述引用均已在建站时与静态图谱比对，缺失即拦截构建。</p>'
        '</div></aside>'
    )

    header = (
        '<header class="wiki-page-header">'
        '<nav class="crumb" aria-label="面包屑导航">'
        '<a href="../../index.html">首页</a><span class="crumb-sep">/</span>'
        '<a href="../index.html">代码百科</a><span class="crumb-sep">/</span>'
        f'<span>{_esc(name)}</span></nav>'
        f'<h1>{_esc(name)} 代码百科</h1>'
        f'<p class="wiki-tagline">{_esc(tagline)}</p>'
        '<div class="wiki-legend-row">'
        f'{_badge_fact()}<span>静态抽取，零大模型，带固定提交行号</span>'
        f'{_badge_guide()}<span>基于图谱整理的中文说明，已通过出处核验</span>'
        f'<span class="{src_cls}">{_esc(src_label)}</span>'
        f'<span class="wiki-verified-pill">✓ {verif["passed"]}/{verif["total"]} 核验通过</span>'
        '</div></header>'
    )

    body = (
        '<link rel="stylesheet" href="../../assets/wiki.css">'
        '<div class="wiki-shell">'
        f'{sidebar}'
        f'<article class="wiki-main doc-main">{header}{sec_overview}{sec_arch}{sec_models}{sec_chains}{sec_evolution}{sec_agent}</article>'
        f'{rail}'
        '</div>'
    )

    page_html = render(
        "base.html",
        title=f"{name} 代码百科",
        description=f"{overlay['repo_slug']} 可核验代码百科：{tagline}。包含架构分层图、业务数据表、核心调用链与 llms.txt。",
        body_class="page-wiki",
        root="../../",
        content=body,
        generated=generated,
        mermaid=(
            '<script src="../../assets/mermaid.min.js"></script>'
            '<script src="../../assets/layer-map.js" defer></script>'
            '<script src="../../assets/wiki.js" defer></script>'
        ),
    )

    # ----- Per-project llms.txt -----
    llms_lines = [
        f"# {name} ({overlay['repo_slug']}) 代码百科",
        "",
        f"> {tagline}",
        "",
        f"- 仓库：{idx.url}",
        f"- 快照提交：{idx.commit}（{idx.date}）",
        f"- 许可证：{lic_name}",
        f"- 静态规模：{idx.counts['entry']} 个入口，{idx.counts['code']} 个函数/类，{idx.counts['table']} 张数据表，{idx.counts['requirement']} 个 PR/issue，{idx.total_edges} 条关系",
        f"- 出处核验：{verif['passed']}/{verif['total']} 处引用全部命中图谱",
        f"- 在线百科：{base_url.rstrip('/')}/wiki/{name}/index.html",
        f"- 全量图谱：{base_url.rstrip('/')}/graph/index.html#/{name}",
        "",
        "## 核心业务域与数据表",
        "",
    ]
    for dom in overlay.get("domains", []):
        tlist = ", ".join(f"{t}（{idx.biz_name(t)[0]}）" for t in dom["tables"])
        llms_lines.append(f"- **{dom['name']}**：{tlist}")
    llms_lines.extend(["", "## 核心调用链", ""])
    for chain in overlay.get("featured_chains", []):
        _, erow = idx.entry_by_id[chain["entry_id"]]
        llms_lines.append(f"- **{_entry_label(erow)}** — {chain['title']}：{chain['summary']}")
    llms_lines.extend(["", "## 已知动态边界", "", f"- 本提交静态图谱共记录 {len(idx.data.get('unknown', []))} 处未知或动态边界，请勿将“未查到”等同于“不存在”。", ""])

    return page_html, "\n".join(llms_lines)


def _portal_card(idx: GraphIndex, ov: dict, verif: dict, heading_tag: str = "h3", filterable: bool = False) -> str:
    src_kind = overlay_source(ov)
    src_label = SOURCE_LABELS[src_kind]
    src_cls = "wiki-badge is-source is-draft" if src_kind == "draft" else "wiki-badge is-source"
    ch_links = "".join(
        f'<a class="chip" href="{_esc(idx.name)}/index.html#{cid}">{_esc(lbl)}</a>'
        for cid, _, lbl in CHAPTERS[:4]
    )
    attrs = ""
    if filterable:
        langs = " ".join(idx.data.get("languages", []))
        hay = " ".join([
            idx.name,
            ov["repo_slug"],
            ov["tagline"],
            " ".join(idx.frameworks),
            langs,
            src_label,
        ])
        attrs = (
            f' data-project="{_esc(idx.name)}"'
            f' data-wiki-card="{_esc(hay)}"'
            f' data-langs="{_esc(langs)}"'
            f' data-source="{_esc(src_kind)}"'
        )
    return (
        f'<article class="wiki-portal-card"{attrs}>'
        f'<div class="wiki-portal-top"><div><p class="wiki-repo-slug">{_esc(ov["repo_slug"])}</p>'
        f'<{heading_tag}><a href="{_esc(idx.name)}/index.html">{_esc(idx.name)}</a></{heading_tag}></div>'
        f'<div class="wiki-portal-badges">'
        f'<span class="{src_cls}">{_esc(src_label)}</span>'
        f'<span class="wiki-verified-pill">✓ {verif["passed"]}/{verif["total"]} 已核验</span>'
        '</div></div>'
        f'<p class="wiki-prose">{_esc(ov["tagline"])}</p>'
        '<div class="wiki-portal-stats">'
        f'<span><b>{idx.counts["entry"]}</b> 入口</span>'
        f'<span><b>{idx.counts["table"]}</b> 数据表</span>'
        f'<span><b>{idx.counts["requirement"]}</b> PR</span>'
        f'<span><b>{idx.total_edges:,}</b> 关系</span>'
        f'<span><b>{idx.commit[:7]}</b> 提交</span></div>'
        f'<div class="wiki-chip-wrap">{ch_links}</div>'
        '<div class="wiki-portal-actions">'
        f'<a class="btn btn-primary" href="{_esc(idx.name)}/index.html">阅读代码百科 →</a>'
        f'<a class="btn btn-secondary" href="{_esc(idx.name)}/llms.txt">llms.txt</a>'
        f'<a class="btn btn-secondary" href="../graph/index.html#/{_esc(idx.name)}">全量图谱</a>'
        '</div></article>'
    )


def _render_portal(
    overlays_info: list[tuple[GraphIndex, dict, dict]],
    all_projects: list[dict],
    generated: str,
    render: Callable[..., str],
) -> str:
    covered_names = {idx.name for idx, _, _ in overlays_info}
    curated_items = [item for item in overlays_info if overlay_source(item[1]) == "curated"]
    curated_section = ""
    if curated_items:
        curated_cards = "".join(
            _portal_card(idx, ov, verif, heading_tag="h2", filterable=False)
            for idx, ov, verif in curated_items
        )
        curated_section = (
            '<section class="wiki-portal-section">'
            f'<h2>精编样板（{len(curated_items)} 个仓库）</h2>'
            f'<div class="wiki-portal-grid">{curated_cards}</div></section>'
        )

    catalog_cards = "".join(
        _portal_card(idx, ov, verif, heading_tag="h3", filterable=True)
        for idx, ov, verif in overlays_info
    )

    other_rows = []
    about = json.loads((knowledge.DATA / "about.json").read_text(encoding="utf-8"))
    for p in all_projects:
        if p["name"] in covered_names:
            continue
        c = knowledge.counts(p)
        short = about.get(p["name"], ["", ""])[0]
        other_rows.append(
            f'<tr><td><a href="../graph/index.html#/{_esc(p["name"])}"><strong>{_esc(p["name"])}</strong></a>'
            + (f'<br><span class="muted">{_esc(short)}</span>' if short else "")
            + '</td>'
            f'<td class="num">{c["entry"]}</td><td class="num">{c["table"]}</td>'
            f'<td class="num">{c["requirement"]}</td>'
            '<td><span class="wiki-badge is-fact">已建静态图谱 · 待生成</span></td>'
            f'<td><a href="../graph/index.html#/{_esc(p["name"])}">看图谱 →</a></td></tr>'
        )

    if other_rows:
        tail_section = (
            '<section class="wiki-portal-section">'
            f'<h2>已建好静态图谱、待扩展百科的项目（{len(other_rows)} 个）</h2>'
            '<p class="muted">这些仓库已完成 <code>reqkb export</code> 静态图谱抽取，运行 <code>tools/wiki_gen.py</code> 即可批量补齐。</p>'
            '<div class="table-wrap"><table><thead><tr><th>项目</th><th class="num">入口</th><th class="num">数据表</th>'
            '<th class="num">PR / issue</th><th>状态</th><th>入口</th></tr></thead>'
            f'<tbody>{"".join(other_rows)}</tbody></table></div></section>'
        )
    else:
        tail_section = (
            '<section class="wiki-portal-section">'
            '<div class="wiki-callout">'
            f'<h3>已覆盖全部 {len(all_projects)} 个静态图谱项目</h3>'
            '<p>收录的公开项目都已生成百科，页面引用的文件、表和入口在构建时逐一核对过，并每周跟进各项目的最新代码。'
            '接下来按计划扩展到 100–300 个热门仓库（见 <a href="../docs/repo-wiki-plan.html">三阶段架构规划</a>）。</p>'
            '</div></section>'
        )

    hero_links = "".join(
        f'<a class="btn btn-primary" href="{_esc(idx.name)}/index.html">看 {_esc(idx.name)} 百科</a>'
        if i == 0
        else f'<a class="btn btn-secondary" href="{_esc(idx.name)}/index.html">看 {_esc(idx.name)} 百科</a>'
        for i, (idx, _, _) in enumerate((curated_items or overlays_info)[:2])
    )
    content = (
        '<link rel="stylesheet" href="../assets/wiki.css">'
        '<section class="wiki-portal-hero">'
        '<p class="hero-kicker">Code Wiki · Phase 2 Batch Catalog</p>'
        '<h1>开源代码百科</h1>'
        '<p class="lead">类似 DeepWiki 的分章阅读体验，但底层由 <strong>reqkb 静态图谱</strong> 驱动：'
        '每个章节明确区分「源码事实」与「业务解读」，所有文件、表和入口引用都在构建期自动核验，并同步输出给 AI Agent 使用的 <code>llms.txt</code> 与索引清单 <code>manifest.json</code>。</p>'
        '<div class="wiki-portal-actions">'
        f'{hero_links}'
        '<a class="btn btn-secondary" href="manifest.json">manifest.json</a>'
        '<a class="btn btn-secondary" href="../docs/repo-wiki-plan.html">架构与三阶段规划</a>'
        '</div></section>'
        f'{curated_section}'
        '<section class="wiki-portal-section" id="catalog">'
        f'<h2>全部开源代码百科（{len(overlays_info)} 个项目）</h2>'
        '<div class="wiki-portal-controls">'
        '<input type="search" id="wiki-portal-search" class="wiki-filter-input" '
        'placeholder="搜索项目名、仓库、框架或关键词…" aria-label="搜索开源代码百科">'
        '<div class="wiki-filter-pills" role="group" aria-label="筛选代码百科">'
        '<button type="button" class="wiki-filter-pill is-active" data-wiki-filter="all" aria-pressed="true">全部</button>'
        '<button type="button" class="wiki-filter-pill" data-wiki-filter="python" aria-pressed="false">Python</button>'
        '<button type="button" class="wiki-filter-pill" data-wiki-filter="typescript" aria-pressed="false">TypeScript</button>'
        '<button type="button" class="wiki-filter-pill" data-wiki-filter="java" aria-pressed="false">Java</button>'
        '<button type="button" class="wiki-filter-pill" data-wiki-filter="curated" aria-pressed="false">精编样板</button>'
        '<button type="button" class="wiki-filter-pill" data-wiki-filter="llm" aria-pressed="false">AI 编写</button>'
        '<button type="button" class="wiki-filter-pill" data-wiki-filter="draft" aria-pressed="false">图谱自动生成</button>'
        '</div>'
        f'<span id="wiki-portal-count" class="muted">共 {len(overlays_info)} 个项目</span>'
        '</div>'
        f'<div class="wiki-portal-grid-3" id="wiki-portal-grid">{catalog_cards}</div>'
        '<p id="wiki-portal-empty" class="wiki-portal-empty" hidden>没有匹配的代码百科，换个关键词或筛选条件试试。</p>'
        '</section>'
        f'{tail_section}'
    )
    return render(
        "base.html",
        title="代码百科",
        description=f"基于码需知静态图谱构建的类 DeepWiki 可核验开源代码百科：覆盖 {len(overlays_info)} 个开源项目的六章百科、交互式分层图谱、llms.txt 与 manifest.json。",
        body_class="page-wiki page-wiki-portal",
        root="../",
        content=content,
        generated=generated,
        mermaid='<script src="../assets/wiki.js" defer></script>',
    )


def prune_overlay(graph: dict, overlay: dict) -> tuple[dict, list[str]]:
    """Take out of a hand-written overlay what the graph no longer has.

    For following a project's new commits, where a renamed file must not stop
    the page. Returns the overlay and what was taken out. A layer, domain or
    note is left out once nothing that it cited is there; the text of those
    that stay is not changed."""
    idx = GraphIndex(graph)
    known = {
        "dirs": lambda d: idx.dir_file_count(d) > 0,
        "key_files": idx.file_set.__contains__,
        "files": idx.file_set.__contains__,
        "tables": idx.table_by_name.__contains__,
    }
    gone: list[str] = []

    def keep(items: list[dict], label: str) -> list[dict]:
        kept = []
        for item in items:
            cited = {key: item[key] for key in known if key in item}
            left = {key: [x for x in values if known[key](x)] for key, values in cited.items()}
            gone.extend(x for key, values in cited.items() for x in values if x not in left[key])
            if any(cited.values()) and not any(left.values()):
                gone.append(f"{label}：{item.get('name') or item.get('title', '?')}")
                continue
            kept.append({**item, **left})
        return kept

    def has_handler(chain: dict) -> bool:
        if chain["entry_id"] not in idx.entry_by_id:
            return False
        handlers = idx.entry_chain(idx.entry_by_id[chain["entry_id"]][0])["handlers"]
        return bool(handlers) and handlers[0]["way"] == "handler"

    result = dict(overlay)
    if "architecture" in overlay:
        architecture = overlay["architecture"]
        result["architecture"] = {**architecture, "layers": keep(architecture.get("layers", []), "分层")}
    result["domains"] = keep(overlay.get("domains", []), "业务域")
    result["risk_notes"] = keep(overlay.get("risk_notes", []), "风险点")
    chains = overlay.get("featured_chains", [])
    result["featured_chains"] = [c for c in chains if has_handler(c)]
    gone.extend(f"调用链：{c.get('title', c['entry_id'])}" for c in chains if not has_handler(c))
    return result, list(dict.fromkeys(gone))


def render_single_project(
    graph: dict,
    overlay: dict,
    all_overlays: list[dict],
    out_dir: Path,
    generated: str,
    render: Callable[..., str],
    base_url: str = "https://req-code-kb.pages.dev",
) -> dict:
    """Verify, render, and write one project's wiki page, llms.txt, and compacted graph.

    Shared by build_wiki() (full static site) and tools/wiki_batch.py (isolated CI builds).
    Returns the manifest entry dict for this project.
    """
    verif = verify_overlay(graph, overlay)
    idx = GraphIndex(graph)
    pdir = out_dir / "wiki" / idx.name
    pdir.mkdir(parents=True, exist_ok=True)
    page_html, llms_txt = _render_project_page(
        idx, overlay, verif, all_overlays, generated, render, base_url
    )
    (pdir / "index.html").write_text(page_html, encoding="utf-8")
    (pdir / "llms.txt").write_text(llms_txt, encoding="utf-8")

    graph_dir = out_dir / "graph"
    graph_dir.mkdir(parents=True, exist_ok=True)
    graph_out = graph_dir / f"{idx.name}.json"
    if not graph_out.exists():
        graph_out.write_text(knowledge._dump(graph), encoding="utf-8")

    return {
        "project": idx.name,
        "repo_slug": overlay["repo_slug"],
        "url": idx.url,
        "commit": idx.commit,
        "date": idx.date,
        "license": idx.license[0],
        "languages": idx.data.get("languages", []),
        "frameworks": idx.frameworks,
        "source": overlay_source(overlay),
        "tagline": overlay["tagline"],
        "counts": {**idx.counts, "relations": idx.total_edges, "unknown": len(idx.data.get("unknown", []))},
        "verified": verif,
        "wiki_path": f"wiki/{idx.name}/index.html",
        "llms_path": f"wiki/{idx.name}/llms.txt",
        "graph_path": f"graph/{idx.name}.json",
    }


def build_wiki(
    out_dir: Path,
    generated: str,
    render: Callable[..., str],
    base_url: str = "https://req-code-kb.pages.dev",
) -> list[str]:
    """Build /wiki/ portal, verified per-project wiki pages, llms.txt, and manifest.json."""
    overlays = load_overlays()
    if not overlays:
        return []

    projects = knowledge.load()
    by_name = {p["name"]: p for p in projects}
    wiki_root = out_dir / "wiki"
    wiki_root.mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / "templates" / "wiki.css", out_dir / "assets" / "wiki.css")
    shutil.copy(ROOT / "templates" / "wiki.js", out_dir / "assets" / "wiki.js")

    overlays_info: list[tuple[GraphIndex, dict, dict]] = []
    for ov in overlays:
        pname = ov["project"]
        if pname not in by_name:
            raise ValueError(f"Wiki overlay '{pname}' has no matching graph in site/graph/{pname}.json")
        graph = by_name[pname]
        verif = verify_overlay(graph, ov)
        overlays_info.append((GraphIndex(graph), ov, verif))

    urls = ["wiki/"]
    manifest_projects: list[dict] = []
    for idx, ov, _ in overlays_info:
        entry = render_single_project(
            by_name[idx.name], ov, overlays, out_dir, generated, render, base_url
        )
        urls.append(f"wiki/{idx.name}/")
        manifest_projects.append(entry)

    manifest = {
        "generated": generated,
        "base_url": base_url.rstrip("/"),
        "count": len(manifest_projects),
        "projects": manifest_projects,
    }
    (wiki_root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (wiki_root / "index.html").write_text(
        _render_portal(overlays_info, projects, generated, render), encoding="utf-8"
    )
    return urls
