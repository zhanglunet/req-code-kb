"""Which tables a piece of SQL reads and writes.

A small scanner rather than a parser: it only follows the words that
introduce a table, which are the same in the common dialects. What was
put in at run time arrives as ``HOLE`` and comes back as ``DYNAMIC``.
"""

from __future__ import annotations

import re

from .interfaces import DYNAMIC

HOLE = "\x00"
READ, WRITE, SCHEMA = "read", "write", "schema"

_TOKEN_RE = re.compile(r"""
    (?P<skip> --[^\n]* | /\*.*?\*/ | \#[^\n]* | \s+ )
  | (?P<text> [eE]?'(?:[^'\\]|''|\\.)*' | \$(\w*)\$.*?\$\3\$ )
  | (?P<name> (?: "[^"]+" | `[^`]+` | \[[A-Za-z_][^\]]*\] | [^\W\d][\w$]* | \x00 )
              (?: [\w$\x00]+ | \s*\.\s* (?: "[^"]+" | `[^`]+` | \[[^\]]+\] | [\w$\x00]+ ) )* )
  | (?P<mark> . )""", re.X | re.S)
_START_RE = re.compile(
    r"(?:\s|--[^\n]*\n|/\*.*?\*/|\()*(?:SELECT|INSERT|UPDATE|DELETE|WITH|REPLACE|MERGE|CREATE|"
    r"DROP|ALTER|TRUNCATE)\s", re.I | re.S)
# Functions whose arguments are set apart by FROM.
_FROM_FUNCTIONS = {"extract", "substring", "trim", "overlay", "position"}
_NOT_TABLES = {"select", "lateral", "only", "values", "unnest", "set", "where", "as", "if",
               "not", "exists", "into", "from", "table", "ignore", "or"}
_AFTER_TABLES = {"where", "group", "order", "limit", "having", "union", "on", "using", "set",
                 "inner", "left", "right", "full", "cross", "natural", "returning", "window",
                 "for", "offset", "fetch", "except", "intersect", "values", "select", "when"}


def looks_like_sql(text: str) -> bool:
    """A label like "Update your settings" starts like SQL, but no UPDATE is
    without SET."""
    return bool(_START_RE.match(text)) and not (
        re.match(r"\s*update\s", text, re.I) and HOLE not in text and not re.search(r"\bset\b", text, re.I))


def _plain(name: str) -> str:
    if HOLE in name:
        return DYNAMIC
    return re.sub(r"\s*\.\s*", ".", re.sub(r'["`\[\]]', "", name))


def tables_in(sql: str) -> list[tuple[str, str]]:
    """(table, ``read``, ``write`` or ``schema``), each once, in order."""
    tokens = [(m.lastgroup, m[m.lastgroup]) for m in _TOKEN_RE.finditer(sql)
              if m.lastgroup in ("name", "mark", "text")]
    words = [text.lower() if kind == "name" else text if kind == "mark" else "''"
             for kind, text in tokens]
    size = len(tokens)
    # Names given to subqueries by WITH are not tables.
    local = set()
    if "with" in words:
        for i, word in enumerate(words):
            if word != "as" or not i:
                continue
            opens = i + 1
            while opens < size and words[opens] in ("not", "materialized"):
                opens += 1
            before = i - 1
            if words[before] == ")":  # the names of its columns
                while before > 0 and words[before] != "(":
                    before -= 1
                before -= 1
            if opens + 1 < size and words[opens] == "(" and before > 0 \
                    and words[before - 1] in ("with", "recursive", ",") \
                    and words[opens + 1] in ("select", "insert", "update", "delete", "with",
                                             "values", "("):
                local.add(words[before])
    found: dict[tuple[str, str], None] = {}

    def take(at: int, how: str, called: bool = False) -> int:
        """Note the table at ``at``; the position after it."""
        while at < size and words[at] in ("only", "lateral", "if", "not", "exists", "ignore"):
            at += 1
        if at >= size or tokens[at][0] != "name" or words[at] in _NOT_TABLES:
            return at
        is_function = at + 1 < size and words[at + 1] == "(" and not called
        if words[at] not in local and not is_function:
            found[_plain(tokens[at][1]), how] = None
        return at + 1

    within: list[str] = []  # what stands before each open bracket
    statement = ""
    for i, word in enumerate(words):
        before = words[i - 1] if i else ""
        if word == "(":
            within.append(before)
        elif word == ")":
            within[-1:] = []
        elif word == ";":
            statement, within = "", []
        elif tokens[i][0] != "name":
            continue
        elif word in ("create", "drop", "alter", "truncate") and before in ("", ";"):
            statement = word
            if word == "truncate" and words[i + 1:i + 2] != ["table"]:
                take(i + 1, WRITE)
        elif word == "table" and statement:
            take(i + 1, WRITE if statement == "truncate" else SCHEMA, called=True)
        elif word == "into" and before != "select":
            take(i + 1, WRITE, called=True)
        elif word == "update" and before not in ("for", "on", "do", "key", "then", "no"):
            take(i + 1, WRITE)
        elif word == "delete" and words[i + 1:i + 2] == ["from"]:
            take(i + 2, WRITE)
        elif word == "join":
            take(i + 1, READ)
        elif word == "using" and statement != "create" and "merge" in words[:1]:
            take(i + 1, READ)
        elif word == "from" and before not in ("delete", "distinct") \
                and not (within and within[-1] in _FROM_FUNCTIONS):
            at = take(i + 1, READ)
            depth = 0
            # More tables may follow, each after a comma.
            while at < size:
                if words[at] == "(":
                    depth += 1
                elif words[at] == ")":
                    depth -= 1
                    if depth < 0:
                        break
                elif not depth and (words[at] in _AFTER_TABLES or words[at] in ("join", ";")):
                    break
                elif not depth and words[at] == ",":
                    at = take(at + 1, READ)
                    continue
                at += 1
    return list(found)
