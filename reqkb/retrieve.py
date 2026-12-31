"""TF-IDF retrieval + requirement seeds + budget cut.

Same retrieval family as the FDE bot (TF-IDF, no embeddings, no
network): a word that is rare across the repo but common in one file
is a strong pointer to that file -- like shouting a full name plus
employee ID in a crowd instead of shouting "Zhang Wei".
"""

from __future__ import annotations

import math
import re
from collections import Counter
from functools import lru_cache
from typing import TYPE_CHECKING

from .graph import CallGraph, Group, Node, file_scores, pagerank
from .parse import FileInfo
from .treesitter import normalize_sql_identifier

if TYPE_CHECKING:
    from .coverage import Coverage
    from .history import Change, History

STOPWORDS = {
    "the", "a", "an", "and", "or", "to", "of", "in", "for", "with",
    "on", "is", "are", "be", "by", "as", "at", "from", "this", "that",
    "it", "its", "can", "should", "will", "would", "not", "no", "use",
    "used", "using", "into", "when", "then", "than", "also", "more",
    "such", "was", "were", "have", "has", "had", "if", "else", "but",
    "do", "does", "did", "so", "we", "you", "they", "them", "their",
    "there", "here", "which", "what", "how", "why", "all", "any",
    "each", "both", "between", "over", "under", "out", "up", "down",
    "new", "old", "one", "two", "first", "second", "may", "might",
}

_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_IDENTIFIER_PART_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+")
_BACKTICK_RE = re.compile(r"`([^`]+)`")
_QUALIFIED_REF_RE = re.compile(r"([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)(?:\(\))?")
_SQL_CODE_SPAN_RE = re.compile(r"(?<!`)(`+)(?!`)([^\n]*?)(?<!`)\1(?!`)")
_SQL_IDENTIFIER = r'[A-Za-z_]\w*|"(?:[^"]|"")+"|`(?:[^`]|``)+`|\[(?:[^\]]|\]\])+\]'
_SQL_IDENTIFIER_RE = re.compile(_SQL_IDENTIFIER)
_SQL_REF_RE = re.compile(rf"((?:(?:{_SQL_IDENTIFIER})\s*\.\s*)*(?:{_SQL_IDENTIFIER}))(?:\s*\(.*\))?")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
# A fence run, after any quote or list markers it is nested in.
_FENCE_RUN_RE = re.compile(
    r"^((?:\s|>|[-*+]\s|\d{1,9}[.)]\s)*)(`{3,}|~{3,})(.*)$")
_FILE_NAME_SCORE = 5.0
# Ceiling on what seeds from fenced code blocks add to one file: as much
# as a perfect text match (cosine 1.0 x 10). A pasted script can hold
# over a hundred identifiers nobody singled out; uncapped, the ranking
# follows how many of them a file happens to mention, and the file the
# text is about drops out. Seeds named in inline code are deliberate
# and stay uncapped (docs/blind-benchmark.md).
_FENCED_SEED_CAP = 10.0
# Files found by the title alone, and the places they are given: the two
# best by score stay, then the two kinds alternate.
_TITLE_FILES = 3
_TITLE_PLACES = (2, 4, 6)
# Files that earlier changes like this one touched take the last places.
_HISTORY_FILES = 3


def split_markdown_sections(lines: list[str]) -> list[dict]:
    """Split Markdown lines into h2 sections (issue #12).

    One section per ``## `` heading: the heading line plus everything
    up to (not including) the next ``## `` heading. Each section
    carries its title path (h1 + h2, e.g. "Testing Click
    Applications / Context Settings") and 1-based start/end lines,
    so a hit can point back at the exact section -- the survey's
    borrow #1 ("chunks carry title path + start/end line numbers").

    Rules, kept deliberately small:
    - ``# `` sets the title-path prefix only; it does not start a
      section. ``### `` and deeper stay inside their h2 section.
    - Headings inside fenced code blocks (``` / ~~~) are ignored.
    - Text before the first ``## `` is not a section: the whole-file
      cosine still covers it, so nothing is ever lost from scoring.
    - A file with no ``## `` heading has no sections.
    """
    h1 = ""
    sections: list[dict] = []
    cur: dict | None = None
    in_fence = False
    for i, line in enumerate(lines, 1):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
        if not in_fence:
            m = _HEADING_RE.match(line)
            if m:
                level = len(m.group(1))
                title = m.group(2).strip()
                if level == 1:
                    h1 = title
                    if cur is not None:
                        cur["text"] += line + "\n"
                    continue
                if level == 2 and title:
                    if cur is not None:
                        cur["end_line"] = i - 1
                        sections.append(cur)
                    cur = {
                        "heading": title,
                        "title_path": f"{h1} / {title}" if h1 else title,
                        "start_line": i,
                        "end_line": len(lines),
                        "text": line + "\n",
                    }
                    continue
        if cur is not None:
            cur["text"] += line + "\n"
    if cur is not None:
        cur["end_line"] = len(lines)
        sections.append(cur)
    return sections


def _identifier_tokens(identifier: str) -> tuple[str, ...]:
    tokens = []
    for part in identifier.split("_"):
        for piece in _IDENTIFIER_PART_RE.findall(part):
            token = piece.lower()
            if len(token) >= 2 and token not in STOPWORDS:
                tokens.append(token)
    return tuple(tokens)


_cached_identifier_tokens = lru_cache(maxsize=8192)(_identifier_tokens)


def tokenize(text: str) -> list[str]:
    """Split identifiers on underscores and camelCase humps.

    ASCII identifiers split as before. Chinese runs contribute single
    characters and bigrams (prefixed so they never collide with ASCII
    tokens): without them a Chinese question tokenizes to nothing and
    retrieval scores only the backticked identifiers, so a plain
    Chinese question ("这个仓库有哪些主要模块？") finds no hits at all
    (observed on CLI-Anything, 2026-11-24).
    """
    out: list[str] = []
    for raw in _TOKEN_RE.findall(text):
        # Reuse ordinary identifier splits without retaining long source blobs.
        split = _cached_identifier_tokens if len(raw) <= 128 else _identifier_tokens
        out.extend(split(raw))
    for run in _CJK_RE.findall(text):
        for ch in run:
            out.append("zh_" + ch)
        for i in range(len(run) - 1):
            out.append("zh_" + run[i:i + 2])
    return out


def extract_seed_identifiers(req_text: str) -> list[str]:
    """Identifiers the requirement names in backticks, in order.

    A dotted span like `CliRunner.invoke` yields *both* parts: the
    class is as much a seed as the method, and dropping it (keeping
    only the last part) loses the most specific signal in the doc.
    """
    seeds: list[str] = []
    for span in _BACKTICK_RE.findall(req_text):
        for token in re.findall(r"[A-Za-z_][A-Za-z0-9_.]*", span):
            for part in token.split("."):
                if len(part) >= 2 and part not in seeds:
                    seeds.append(part)
    return seeds


def _outside_fences(text: str) -> str:
    """The text without its fenced code blocks (CommonMark delimiters).

    A block closes on a line holding only its own delimiter character,
    at least as many times as the opening line. It also ends with the
    blockquote it sits in; otherwise an unclosed block runs to the end.
    """
    kept, fence, depth = [], "", 0
    for line in text.splitlines():
        if fence:
            quote = re.match(r"(?:\s*>){%d}" % depth, line)
            if quote:
                body = line[quote.end():].strip()
                if body.startswith(fence) and not body.strip(fence[0]):
                    fence = ""
                continue
            fence = ""
        match = _FENCE_RUN_RE.match(line)
        if match and not (match[2][0] == "`" and "`" in match[3]):
            fence, depth = match[2], match[1].count(">")
        else:
            kept.append(line)
    return "\n".join(kept)


def _sql_seed_identifiers(req_text: str) -> set[str]:
    return {
        ".".join(normalize_sql_identifier(part) for part in _SQL_IDENTIFIER_RE.findall(match[1]))
        for _, span in _SQL_CODE_SPAN_RE.findall(req_text)
        if (match := _SQL_REF_RE.fullmatch(span.strip()))
    }


def _qualified_references(text: str) -> set[str]:
    """Preserve dotted API names in inline code, ignoring empty call parentheses."""
    return {
        match[1]
        for span in _BACKTICK_RE.findall(text)
        if (match := _QUALIFIED_REF_RE.fullmatch(span.strip()))
    }


class TfIdfIndex:
    def __init__(self, files: dict[str, FileInfo]) -> None:
        self.files = files
        self.doc_tokens: dict[str, Counter] = {}
        self.idf: dict[str, float] = {}
        # h2 sections of Markdown files, precomputed once: each section
        # carries its title path + line range + token counter, so
        # scoring a section is a cheap vector lookup, not a re-tokenize.
        self.sections: dict[str, list[dict]] = {}
        # Per-query winners, filled by score_files: path -> section
        # (heading, title_path, start_line, end_line) when the section
        # is what made the file score.
        self.section_hits: dict[str, dict] = {}
        doc_count = len(files)
        df: Counter = Counter()
        for path, info in files.items():
            tokens = tokenize(info.text)
            # Symbol names count triple: a file defining CliRunner *is*
            # about CliRunner more than a file merely mentioning it.
            for qualname in info.symbols:
                tokens += tokenize(qualname) * 3
            counter = Counter(tokens)
            self.doc_tokens[path] = counter
            for token in counter:
                df[token] += 1
            if not info.is_code:
                self.sections[path] = [
                    {
                        "heading": sec["heading"],
                        "title_path": sec["title_path"],
                        "start_line": sec["start_line"],
                        "end_line": sec["end_line"],
                        "counter": Counter(tokenize(sec["text"])),
                        "api_refs": _qualified_references(sec["text"]),
                    }
                    for sec in split_markdown_sections(info.lines)
                ]
        for token, freq in df.items():
            self.idf[token] = math.log((1 + doc_count) / (1 + freq)) + 1.0

    def vector(self, tokens: list[str]) -> dict[str, float]:
        counter = Counter(tokens)
        total = sum(counter.values()) or 1
        return {
            token: (count / total) * self.idf.get(token, 1.0)
            for token, count in counter.items()
        }

    def cosine(self, query_vec: dict[str, float], path: str) -> float:
        doc_vec = self.vector(list(self.doc_tokens[path].elements()))
        common = set(query_vec) & set(doc_vec)
        if not common:
            return 0.0
        dot = sum(query_vec[t] * doc_vec[t] for t in common)
        qnorm = math.sqrt(sum(v * v for v in query_vec.values())) or 1.0
        dnorm = math.sqrt(sum(v * v for v in doc_vec.values())) or 1.0
        return dot / (qnorm * dnorm)

    def chunk_cosine(self, query_vec: dict[str, float], path: str) -> float:
        """Best 50-line window cosine.

        Whole-file cosine dilutes long files: a 1500-line test module
        whose CliRunner colour tests sit in one dense region scores
        lower than a short file that merely mentions the same words.
        The context is fragments, so the file score should reflect
        its densest region, not its average.
        """
        info = self.files[path]
        best = 0.0
        window = 50
        lines = info.lines or [""]
        for start in range(0, len(lines), window):
            chunk_tokens = tokenize("\n".join(lines[start:start + window]))
            if not chunk_tokens:
                continue
            chunk_vec = self.vector(chunk_tokens)
            common = set(query_vec) & set(chunk_vec)
            if not common:
                continue
            dot = sum(query_vec[t] * chunk_vec[t] for t in common)
            qnorm = math.sqrt(sum(v * v for v in query_vec.values())) or 1.0
            cnorm = math.sqrt(sum(v * v for v in chunk_vec.values())) or 1.0
            best = max(best, dot / (qnorm * cnorm))
        return best

    def section_cosine(self, query_vec: dict[str, float], path: str,
                       api_refs: set[str] | None = None) -> tuple[float, dict | None]:
        """Best h2-section cosine for a Markdown file (issue #12).

        Whole-file cosine dilutes long docs: a 300-line doc whose
        answer sits in one 30-line section scores like the average of
        the whole file. The best section is the densest region *with a
        topic boundary*, so it beats both the whole file and the
        arbitrary 50-line window when the answer is section-shaped.
        Returns (best cosine, winning section) or (0.0, None) when the
        file has no h2 sections or no section shares a token with the
        query. Code files have no sections and always return (0.0,
        None). A qualified API reference breaks a lexical score tie.
        """
        best = 0.0
        best_sec: dict | None = None
        best_key = (-1.0, False)
        for sec in self.sections.get(path, ()):
            sec_vec = self.vector(list(sec["counter"].elements()))
            common = set(query_vec) & set(sec_vec)
            if not common:
                continue
            dot = sum(query_vec[t] * sec_vec[t] for t in common)
            qnorm = math.sqrt(sum(v * v for v in query_vec.values())) or 1.0
            snorm = math.sqrt(sum(v * v for v in sec_vec.values())) or 1.0
            cos = dot / (qnorm * snorm)
            key = (round(cos, 9), bool(api_refs and api_refs & sec["api_refs"]))
            if key > best_key:
                best = cos
                best_sec = sec
                best_key = key
        if best_sec is None:
            return 0.0, None
        return best, {
            "heading": best_sec["heading"],
            "title_path": best_sec["title_path"],
            "start_line": best_sec["start_line"],
            "end_line": best_sec["end_line"],
        }


def score_files(files: dict[str, FileInfo], index: TfIdfIndex,
                req_text: str, seeds: list[str]) -> dict[str, float]:
    """File score = seed-symbol bonus + TF-IDF cosine."""
    query_vec = index.vector(tokenize(req_text))
    scores: dict[str, float] = {}
    seed_set = set(seeds)
    sql_seeds = _sql_seed_identifiers(req_text) if any(
        info.language == "sql" for info in files.values()
    ) else set()
    # Seeds the author named in running text, not in pasted code.
    prose = _outside_fences(req_text)
    inline = set(extract_seed_identifiers(prose))
    if sql_seeds:
        inline |= _sql_seed_identifiers(prose)
    api_refs = _qualified_references(req_text)
    # Fresh query, fresh section winners: a second call with a
    # different requirement must not keep the previous query's anchors.
    index.section_hits = {}
    for path, info in files.items():
        # The file score reflects its densest region, not its average:
        # for Markdown that region is a whole h2 section, which beats
        # both the whole file and the arbitrary 50-line window when
        # the answer is section-shaped (issue #12).
        whole = index.cosine(query_vec, path)
        chunk = index.chunk_cosine(query_vec, path)
        section, sec_hit = index.section_cosine(query_vec, path, api_refs)
        sim = max(whole, chunk, section)
        section_bonus = 0.0
        # A reference in a diffuse section (e.g. release notes covering
        # many APIs) should keep its ordinary file/50-line-window score.
        if sec_hit is not None and api_refs and round(section, 9) == round(sim, 9):
            lines = info.lines[sec_hit["start_line"] - 1:sec_hit["end_line"]]
            if api_refs & _qualified_references("\n".join(lines)):
                # One exact API reference is comparable to a seed definition.
                # Count it once so repeated examples cannot multiply the boost.
                section_bonus = 5.0
        if sec_hit is not None and (section_bonus or section > max(whole, chunk)):
            # The section is what made the file score: carry its
            # anchor so the page can point at the exact section.
            index.section_hits[path] = sec_hit
        score = sim * 10.0 + section_bonus
        defined = {q.split(".")[-1] for q in info.symbols}
        symbol_seeds = sql_seeds if info.language == "sql" else seed_set
        if info.language == "sql":
            defined.update(info.symbols)
        hits = symbol_seeds & defined
        mentions = [(5.0, hits)]
        # The file *uses* a seed symbol (calls it): test files exercise
        # CliRunner.invoke without defining it, so they need credit too.
        called = {name for calls in info.calls.values() for name, _ in calls}
        mentions.append((2.0, symbol_seeds & called))
        # Backtick identifiers inside the file (docs quote `CliRunner.invoke()`)
        # count as a mention of the seed.
        quoted = set(extract_seed_identifiers(info.text))
        mentions.append((3.0, seed_set & quoted))
        score += sum(weight * len(names & inline) for weight, names in mentions)
        score += min(sum(weight * len(names - inline) for weight, names in mentions),
                     _FENCED_SEED_CAP)
        if _file_stem(path) in seed_set:
            score += _FILE_NAME_SCORE
        scores[path] = score
    return scores


class Context:
    """The minimal complete context for one requirement."""

    def __init__(self, req_id: str, req_text: str) -> None:
        self.req_id = req_id
        self.req_text = req_text
        self.seeds: list[str] = extract_seed_identifiers(req_text)
        self.files: list[dict] = []  # {path, score, symbols, tokens}
        self.total_tokens = 0
        self.budget = 0  # token budget the cut was made against
        self.hops: dict[str, int] = {}  # file -> hop distance from a seed
        # Neighbour file -> qualname of the symbol whose edge first
        # reached it (provenance for the JSONL manifest, issue #27).
        self.via: dict[str, str] = {}
        # Files that only the title led to.
        self.by_title: set[str] = set()
        # The files that history speaks for, and the ones only it led to.
        self.history: dict[str, list[Change]] = {}
        self.by_history: set[str] = set()
        self.level = "full"
        # Impact analysis: seed file -> top callers of its seed symbols
        # ("caller_path:caller_symbol"), i.e. what breaks if you touch it.
        self.impact: dict[str, list[str]] = {}
        # What the requirement asks about and the files do not contain.
        self.coverage: Coverage | None = None

    def file_paths(self) -> list[str]:
        return [f["path"] for f in self.files]


# Demand levels (borrowed from the AIspec article's Full/Lite/Vibe
# classification, adapted to this tool): how deep the retrieval goes
# depends on how big the change is, so a one-line fix doesn't pay the
# full-context price. full is exactly the old default behaviour.
LEVELS: dict[str, dict] = {
    "full": {"budget": 8000, "max_files": 10, "per_file_symbols": 5,
             "per_file_tokens": 1200, "max_hops": 2,
             "label": "完整（跨多文件、核心逻辑）"},
    "lite": {"budget": 4000, "max_files": 6, "per_file_symbols": 4,
             "per_file_tokens": 1000, "max_hops": 1,
             "label": "轻量（单模块小修、简单 CRUD）"},
    "vibe": {"budget": 2000, "max_files": 4, "per_file_symbols": 3,
             "per_file_tokens": 800, "max_hops": 0,
             "label": "随手（文字、配置、UI 样式）"},
}


def _file_stem(path: str) -> str:
    """Filename without directory or extension ("" for extensionless).

    Every package has an ``__init__.py``, so that name says nothing: such a
    file goes by its package. The slash in front keeps it from matching a
    seed, which would be the method ``__init__`` or a word like the package.
    """
    folder, _, name = path.rpartition("/")
    if name == "__init__.py":
        return f"/{folder.rpartition('/')[2]}/__init__"
    return name.rsplit(".", 1)[0] if "." in name else name


def _stem_matches_seed(stem: str, seeds: set[str]) -> bool:
    """Does the requirement name this file -- exactly, or by prefix?

    Exact: `skill_generator.py` for the seed `skill_generator`.
    Prefix: `installer.py` for the seed `install` -- the requirement
    names the `install` command, the file is the thing that installs.
    The 6-character minimum keeps generic seeds (`test`, `docs`,
    `SKILL`, `cli`) from matching everything.
    """
    return any(len(s) >= 6 and stem.startswith(s) for s in seeds)


def _is_special(name: str) -> bool:
    return name.startswith("__") and name.endswith("__")


def _defined_seeds(info: FileInfo, seeds: set[str]) -> set[str]:
    """Seed symbols this file defines, specific ones only.

    Short seeds (`cli`, `test`) match half the repo -- every CLI module
    defines a `cli` object -- so a defined symbol only counts when it
    is at least 6 characters (`ReplSkin`, `invoke`, `preview`).
    """
    names = {q.rsplit(".", 1)[-1] for q in info.symbols}
    if info.language == "sql":
        names.update(info.symbols)
    return {name for name in names & seeds if len(name) >= 6}


def build_context(files: dict[str, FileInfo], req_id: str, req_text: str,
                  budget_tokens: int | None = None,
                  level: str = "full", history: History | None = None) -> Context:
    """Seeds -> 1-hop neighbours (always) -> 2-hop by PageRank -> budget cut.

    level picks the depth: full goes 2 hops, lite 1 hop, vibe seeds only.
    budget_tokens overrides the level's budget when given explicitly.
    history adds what past changes with a similar message touched.
    """
    from . import history as past  # these need this module itself
    from .coverage import measure
    from .topic import nearest, title_of

    if level not in LEVELS:
        raise ValueError(f"unknown level {level!r} (full/lite/vibe)")
    cfg = LEVELS[level]
    budget = budget_tokens if budget_tokens is not None else cfg["budget"]
    max_files = cfg["max_files"]
    per_file_symbols = cfg["per_file_symbols"]
    per_file_tokens = cfg["per_file_tokens"]
    max_hops = cfg["max_hops"]
    ctx = Context(req_id, req_text)
    ctx.level = level
    ctx.budget = budget
    seed_set = set(ctx.seeds)
    sql_seeds = _sql_seed_identifiers(req_text) if any(
        info.language == "sql" for info in files.values()
    ) else set()

    def symbol_seeds(path: str) -> set[str]:
        return sql_seeds if files[path].language == "sql" else seed_set

    defined = {
        path: names for path, info in files.items()
        if (names := _defined_seeds(info, symbol_seeds(path)))
    }
    # Nearly every class has an `__init__`: defining such a method makes a
    # file a candidate, but neither a copy of another file nor a better one.
    defining_files = {
        path for path, names in defined.items() if not all(map(_is_special, names))
    }
    index = TfIdfIndex(files)
    scores = score_files(files, index, req_text, ctx.seeds)
    graph = CallGraph(files)
    rank = pagerank(graph)
    fscores = file_scores(files, rank)

    # Seed files: files that define a seed symbol, plus top TF-IDF hits,
    # plus files whose name is a seed -- exactly (`repl_skin.py` for
    # `ReplSkin`, `docs/PREVIEW_PROTOCOL.md` for `PREVIEW_PROTOCOL`) or
    # by prefix (`installer.py` for the `install` command). Short seeds
    # like `test`, `docs`, `SKILL` match dozens of unrelated files and
    # would flood the list, so the name rule needs a 6-character seed.
    # vibe keeps only seed files (defining + name-matched), no TF-IDF
    # top-5: a one-line fix shouldn't drag in "probably relevant" files.
    named_paths = {span.strip().removeprefix("./") for span in _BACKTICK_RE.findall(req_text)}

    def named_package(path: str) -> bool:
        """An ``__init__.py`` is named by its path only (see _file_stem)."""
        return path.endswith("__init__.py") and path in named_paths

    def is_named(path: str) -> bool:
        return named_package(path) or _stem_matches_seed(_file_stem(path), seed_set)

    seed_files = set(defined)
    seed_files.update(path for path in files if is_named(path))
    if level != "vibe":
        top_tfidf = sorted(scores, key=lambda p: (-scores[p], p))[:5]
        seed_files.update(p for p in top_tfidf if scores[p] > 0)
    for path in seed_files:
        ctx.hops[path] = 0

    # Symbol-level neighbourhoods.
    seed_nodes = {
        node for node in graph.nodes
        if node[1].rsplit(".", 1)[-1] in symbol_seeds(node[0])
        or (files[node[0]].language == "sql" and node[1] in sql_seeds)
    }

    def neighbour_files(
        seed_set: set[Node], hops: int
    ) -> tuple[dict[str, int], dict[str, str]]:
        """Files within `hops` edges of the seeds, plus provenance.

        Returns (file -> hop distance, file -> qualname of the symbol
        whose edge first reached it). Frontier and neighbours are
        walked in sorted order so the recorded `via` is the same on
        every run -- set iteration order must not leak into the
        manifest (issue #27 determinism).
        """
        found: dict[str, int] = {}
        via: dict[str, str] = {}
        frontier = set(seed_set)
        for distance in range(1, hops + 1):
            nxt: set[Node] = set()
            for node, nb in graph.walk(sorted(frontier)):
                nxt.add(nb)
                if nb[0] not in found and nb[0] not in ctx.hops:
                    found[nb[0]] = distance
                    via[nb[0]] = node[1]
            frontier = nxt
        return found, via

    if max_hops >= 1:
        one_hop, one_via = neighbour_files(seed_nodes, 1)
        ctx.hops.update(one_hop)
        ctx.via.update(one_via)
    if max_hops >= 2:
        two_hop, two_via = neighbour_files(seed_nodes, 2)
        two_hop = {p: d for p, d in two_hop.items() if p not in ctx.hops}
        if two_hop:
            # 2-hop files only survive if their PageRank is above the median
            # of the 2-hop candidates.
            ranked = sorted(two_hop, key=lambda p: (-round(fscores.get(p, 0.0), 9), p))
            keep = set(ranked[: max(1, len(ranked) // 2)])
            two_hop = {p: d for p, d in two_hop.items() if p in keep}
        ctx.hops.update(two_hop)
        ctx.via.update({p: two_via[p] for p in two_hop if p in two_via})

    # Like the TF-IDF hits, "probably relevant" files are not for vibe.
    title_symbols: dict[str, list[str]] = {}
    if level != "vibe" and (title := title_of(req_id, req_text)):
        title_symbols = nearest(files, title, _TITLE_FILES)
        ctx.by_title = title_symbols.keys() - ctx.hops.keys()
        ctx.hops.update(dict.fromkeys(ctx.by_title, 0))
        if history is not None:
            ctx.history = past.nearest(files, history, title, _HISTORY_FILES)
            ctx.by_history = ctx.history.keys() - ctx.hops.keys()
            ctx.hops.update(dict.fromkeys(ctx.by_history, 0))

    # Rank every candidate file by retrieval score, then cut by budget.
    # Fragments are the file's seed / neighbour symbols, not whole files:
    # a whole testing.py alone would eat the budget. Per file we keep
    # at most 8 symbols / 2500 tokens, seed symbols first, then the
    # highest-PageRank neighbours; at most 10 files in total.
    # Seed-named files get a bonus in the walk, not an absolute tier.
    # Without a floor a file that *defines* the seed loses to test
    # files that merely call it -- in one real run on CLI-Anything,
    # `repl_skin.py` (defines `ReplSkin`) ranked 388th by score and
    # never made the cut, while its callers did. But strict tiers
    # misorder the other way: a low-scoring exact-name file (such as
    # `eth2/.../install.py`) can outrank evidence from the hub itself.
    # Cap that bonus using evidence beyond the filename match.
    # One file per stem in the floor group: a monorepo holds dozens of
    # copies of the same named file (63 repl_skin.py, 7 HARNESS.md);
    # keep the shallowest (the plugin's own, not an app's copy), then
    # the highest score. The copies are dropped from the walk, not
    # demoted: a demoted copy would re-enter right behind on score
    # (safari's HARNESS.md scores 47) and eat the budget again.
    floor_set = {p for p in ctx.hops if p in defining_files or is_named(p)}
    keep_floor: dict[tuple[str | None, str], str] = {}

    def name_priority(path: str) -> int:
        if path in named_paths:
            return 0
        if path.rsplit("/", 1)[-1] in named_paths:
            return 1
        return 2

    def floor_priority(path: str) -> tuple[int, int, float, str]:
        return (name_priority(path), path.count("/"), -round(scores[path], 9), path)

    for p in floor_set:
        # Hand-written code in different languages can intentionally
        # share a stem (for example a deployment script and its SQL).
        language = files[p].language
        key = (None if language == "python" else language, _file_stem(p))
        current = keep_floor.get(key)
        if current is None or floor_priority(p) < floor_priority(current):
            keep_floor[key] = p
    keep_floor_set = set(keep_floor.values())

    def _floor_tier(path: str) -> int:
        """How strongly does the requirement name this file?

        0 -- the filename *is* a seed (`skill_generator.py`).
        1 -- the file *defines* a seed symbol (`ui.py` defines
             `ReplSkin`).
        2 -- the filename merely *starts with* a seed
             (`installer.py` for `install`, `matrix_skill.py` for
             `matrix`). A prefix is a weak signal: `search_members.py`
             also starts with `search`, and it is just an app command.
        """
        stem = _file_stem(path)
        if named_package(path) or stem in seed_set and len(stem) >= 6:
            return 0
        if path in defining_files:
            return 1
        if _stem_matches_seed(stem, seed_set):
            return 2
        return 3

    candidates = [
        p for p in ctx.hops if p not in floor_set or p in keep_floor_set
    ]
    # Every sort below ends in a name tiebreak (and ranks are rounded
    # to 9 decimals first): the graph is built from sets, so PageRank
    # ties and even last-bit float noise would otherwise make the same
    # input produce a different page on the next run -- the demo
    # rehearsal caught it (same file list, different symbols, 7445 vs
    # 7951 tokens). A build must be reproducible byte for byte.
    def _walk_bonus(path: str) -> float:
        """Reward exact names in proportion to their independent evidence."""
        if path not in keep_floor_set:
            return 0.0
        tier = _floor_tier(path)
        if tier == 0:
            if name_priority(path) < 2:
                return 55.0
            # Keep the full +55 for repl_skin.py (raw 10.7) while giving
            # install.py (raw 5.06) almost no additional boost.
            evidence = max(0.0, scores[path] - _FILE_NAME_SCORE)
            return min(55.0, 10.0 * evidence)
        return {1: 10.0, 2: 5.0}.get(tier, 0.0)

    candidates.sort(
        key=lambda p: (-(scores.get(p, 0.0) + _walk_bonus(p)), p),
    )
    # Scores of these rankings do not compare, so go by place. Only
    # upwards: a file that ranks higher anyway stays there.
    last = range(max_files - _HISTORY_FILES, max_files)
    for found, places in ((title_symbols, _TITLE_PLACES), (ctx.history, last)):
        for path, place in zip([p for p in found if p in candidates], places):
            if candidates.index(path) > place:
                candidates.remove(path)
                candidates.insert(place, path)
    # Translated copies of the same document (README.md / README_CN.md /
    # README_DE.md / ...) say the same thing in different languages and
    # each scores as high as the original; without dedup they crowd the
    # budget out (5 variants x 1500 tokens = 7500 of 8000 in one real
    # run on CLI-Anything, 2026-11-24). Keep only the best-scoring file
    # per doc family (same directory, same stem before a language suffix).
    def _doc_family(path: str) -> str | None:
        if not path.endswith(".md"):
            return None
        directory, _, filename = path.rpartition("/")
        stem = filename[:-3]
        base = re.sub(r"_[A-Za-z]{2}$", "", stem)
        return f"{directory}/{base}"

    seen_families: set[str] = set()
    deduped: list[str] = []
    for path in candidates:
        family = _doc_family(path)
        if family is None or family not in seen_families:
            deduped.append(path)
            if family is not None:
                seen_families.add(family)
    candidates = deduped
    sql_query_terms = set(tokenize(req_text)) if any(
        files[path].language == "sql" for path in candidates
    ) else set()
    near_seeds = seed_nodes | {nb for _, nb in graph.walk(sorted(seed_nodes))}
    for path in candidates:
        if len(ctx.files) >= max_files:
            break
        if ctx.total_tokens >= budget:
            break
        info = files[path]
        titled = title_symbols.get(path, ())
        wanted = {q for q in info.symbols if (path, q) in near_seeds or q in titled}
        statement_scores: dict[str, int] = {}
        if info.language == "sql":
            # Statements such as SELECT have synthetic names. Include
            # relevant statements even if a named DDL symbol already matched.
            for q in info.symbols:
                _, _, snippet = info.snippet(q)
                matches = len(sql_query_terms.intersection(tokenize(snippet)))
                if matches:
                    statement_scores[q] = matches
            best_statements = sorted(statement_scores, key=lambda q: (-statement_scores[q], q))
            wanted.update(best_statements[:3])
        if not wanted:
            if info.is_code:
                # Seed file with no matching symbol (e.g. a test module
                # that gets its runner from a fixture): contribute its
                # highest-PageRank symbols instead of nothing.
                ranked_all = sorted(
                    info.symbols,
                    key=lambda q: (-round(rank.get((path, q), 0.0), 9), q),
                )
                wanted = set(ranked_all[:3])
            else:
                wanted = set()
        ranked_syms = sorted(
            wanted,
            key=lambda q: (
                0 if (path, q) in seed_nodes or q in titled else 1,
                -statement_scores.get(q, 0),
                -round(rank.get((path, q), 0.0), 9),
                q,
            ),
        )[:per_file_symbols]
        symbols = []
        tokens = 0
        for qualname in ranked_syms:
            start, end, text = info.snippet(qualname)
            frag_tokens = max(1, len(text) // 4)
            if tokens + frag_tokens > per_file_tokens:
                continue
            if ctx.total_tokens + tokens + frag_tokens > budget:
                continue
            tokens += frag_tokens
            callees = sorted(graph.callee_names((path, qualname)))[:5]
            symbols.append({
                "name": qualname, "line": start, "end_line": end,
                "snippet": text, "tokens": frag_tokens,
                "callees": callees,
            })
        if not info.is_code:
            tokens = min(info.token_estimate, 1500)
        if ctx.total_tokens + tokens > budget:
            continue
        if not symbols and tokens == 0:
            continue  # contributes nothing to the context; skip it
        entry = {
            "path": path, "score": round(scores.get(path, 0.0), 3),
            "hop": ctx.hops[path], "symbols": symbols, "tokens": tokens,
        }
        sec = index.section_hits.get(path)
        if sec is not None:
            # The winning h2 section: the page points at it, not at
            # the top of the file (issue #12).
            entry["section"] = sec
        ctx.files.append(entry)
        ctx.total_tokens += tokens
    _compute_impact(ctx, seed_nodes, graph, rank)
    # A heading that is only the id of the document asks for nothing.
    heading, _, rest = req_text.lstrip().partition("\n")
    asked = rest if heading.strip("# ") == req_id else req_text
    ctx.coverage = measure(files, index, asked, ctx.file_paths(), scores)
    return ctx


def _compute_impact(ctx: Context, seed_nodes: set[Node],
                    graph: CallGraph,
                    rank: dict[Node, float]) -> None:
    """For each seed file, who calls its seed symbols (blast radius).

    Only seed files get an impact list: they are the files the change
    touches first, so their callers are the first thing that can break.
    Top 3 caller files per seed file, ranked by the caller's PageRank.
    """
    def order(caller: Node) -> tuple[float, Node]:
        return (-round(rank.get(caller, 0.0), 9), caller)

    # Four per group: enough for three after leaving out the callee itself.
    top_callers: dict[Group, list[Node]] = {}
    per_file: dict[str, set[Node]] = {}
    for callee in sorted(seed_nodes):
        for group in graph.groups_of(callee):
            if group not in top_callers:
                top_callers[group] = sorted(graph.callers_of.get(group, ()), key=order)[:4]
            found = [c for c in top_callers[group] if c != callee]
            if found:
                per_file.setdefault(callee[0], set()).update(found)
    for path, found in per_file.items():
        ctx.impact[path] = [f"{c[0]}:{c[1]}" for c in sorted(found, key=order)[:3]]
