"""Tables, columns and keys from the SQL that makes them.

The files of a folder are read in order, as migrations are run: a table
may be made, changed, renamed and dropped. Like sqltables.py a small
scanner of the common dialects, not a parser of any one of them.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field

from .sqltables import _TOKEN_RE, HOLE, _plain, tables_in


@dataclass
class Column:
    """``kind`` is a type of ontology-core, ``written`` the one in the code."""

    name: str
    kind: str
    path: str
    line: int
    written: str = ""
    enum: list[str] = field(default_factory=list)
    meanings: dict[str, str] = field(default_factory=dict)
    unique: bool = False
    says: str = ""  # a comment or a longer name
    to: tuple[str, str] | None = None  # table and column of a foreign key


@dataclass
class Made:
    """A table with what the code says of it."""

    name: str
    path: str
    line: int
    columns: dict[str, Column] = field(default_factory=dict)
    key: list[str] = field(default_factory=list)
    key_name: str = ""  # of its constraint, where it has one
    label: str = ""  # a short name for people
    says: str = ""
    model: str = ""
    # Many-to-many relations, kept in a table of their own: name, table, path, line.
    many: list[tuple[str, str, str, int]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    # What a later migration may drop by name: "unique", "to" or "enum", the column, the names it goes by.
    rules: list[tuple[str, str, set[str]]] = field(default_factory=list)

    def rule(self, what: str, column: str, called: str = "") -> None:
        """With no name given, the one PostgreSQL or MySQL would give."""
        table = self.name.rpartition(".")[2]
        ends = {"unique": "key", "to": "fkey", "enum": "check"}[what]
        names = {called} if called else {f"{table}_{column}_{ends}"}
        if not called and what == "unique":
            names.add(column)
        elif not called and what == "to":
            names.add(f"{table}_ibfk_{1 + sum(w == 'to' for w, _, _ in self.rules)}")
        self.rules.append((what, column, {name.casefold() for name in names}))
        if what == "unique":
            self.columns[column].unique = True

    def rename(self, old: str, new: str) -> None:
        if old in self.columns:
            self.columns = {new if n == old else n: c for n, c in self.columns.items()}
            self.columns[new].name = new
            self.key = [new if n == old else n for n in self.key]
            self.rules = [(what, new if n == old else n, names) for what, n, names in self.rules]

    def drop_rule(self, name: str) -> bool:
        name = name.rpartition(".")[2].casefold()
        gone = [rule for rule in self.rules if name in rule[2]]
        self.rules = [rule for rule in self.rules if name not in rule[2]]
        for what, column, _ in gone:
            if (one := self.columns.get(column)) and not any(r[:2] == (what, column) for r in self.rules):
                setattr(one, what, {"unique": False, "to": None, "enum": []}[what])
        if name == (self.key_name or f"{self.name.rpartition('.')[2]}_pkey").casefold():
            self.key = []
        return bool(gone)

    def is_key(self, column: str) -> bool:
        """Whether one value of the column stands for one row."""
        return self.key == [column] or column in self.columns and self.columns[column].unique


@dataclass
class Schema:
    tables: dict[str, Made] = field(default_factory=dict)
    # Table and column on both sides of a join, with its places.
    joins: dict[tuple[tuple[str, str], tuple[str, str]], list[tuple[str, int]]] = field(default_factory=dict)
    views: dict[str, tuple[str, int]] = field(default_factory=dict)


INTEGER, NUMBER, BOOLEAN = "integer", "number", "boolean"
DATE, DATETIME, STRING = "date", "datetime", "string"
_KINDS = (
    (re.compile(r"(?:tinyint|bit)\s*\(\s*1\s*\)|bool", re.I), BOOLEAN),
    (re.compile(r"(?:tiny|small|medium|big)?(?:int(?:eger|\d*)?|serial\d*)\b", re.I), INTEGER),
    (re.compile(r"decimal|numeric|number|real|float|double|money", re.I), NUMBER),
    (re.compile(r"datetime|timestamp|smalldatetime", re.I), DATETIME),
    (re.compile(r"date\b", re.I), DATE))
_NOW_RE = re.compile(r"\bdefault\s*\(*\s*(?:datetime\s*\(|current_timestamp|now\s*\(|date_format\s*\()", re.I)
# Where the type of a column ends.
_AFTER_TYPE = {"not", "null", "default", "primary", "unique", "check", "references", "constraint", "comment",
               "collate", "generated", "auto_increment", "autoincrement", "identity", "on", "character",
               "charset", "as", "key", "first", "after", "using"}
_CONSTRAINTS = {"constraint", "primary", "foreign", "unique", "check", "index", "key", "exclude", "fulltext",
                "spatial", "like", "period", "projection"}
# What tools write above a table on their own.
_TOOL_RE = re.compile(r"(?i)(?:.*\bmigration \d|name: .*; type:|toc entry|table structure for|dumping|createtable|alter|"
                      r"-->|statement-breakpoint|\+goose|migrate:|create |drop |begin|commit)")
_DOWN_RE = re.compile(r"^\s*--\s*(?:\+goose\s+down|migrate:down|\+migrate\s+down|@?undo\b|down[ \t]*$).*", re.I | re.M | re.S)
_DIGITS_RE = re.compile(r"(\d+)")
_SHORT = 16  # characters of a comment that still is a name


def kind_of(written: str) -> str:
    return next((kind for pattern, kind in _KINDS if pattern.match(written.strip())), STRING)


def is_label(text: str) -> bool:
    """Whether a comment is the name of the thing, not a remark on it."""
    return 0 < len(text) <= _SHORT and not re.search(r"[,，。;；:：/=()（）]|\w \w+ \w", text)


@dataclass
class _Token:
    kind: str  # name, mark or text
    text: str
    line: int
    start: int
    end: int

    @property
    def word(self) -> str:
        return self.text.lower() if self.kind == "name" else self.text if self.kind == "mark" else "''"


class _Text:
    """One piece of SQL, with its comments by line."""

    def __init__(self, sql: str, path: str, first: int = 1) -> None:
        self.sql, self.path = sql, path
        starts = [0, *(m.end() for m in re.finditer("\n", sql))]

        def line(at: int) -> int:
            return bisect_right(starts, at) + first - 1

        self.tokens: list[_Token] = []
        self.above: dict[int, str] = {}  # the last line of a comment that has its lines to itself
        self.behind: dict[int, str] = {}
        for m in _TOKEN_RE.finditer(sql):
            text = m[0]
            if m.lastgroup != "skip":
                self.tokens.append(_Token(m.lastgroup, text, line(m.start()), m.start(), m.end()))
            elif text.startswith(("--", "#", "/*")):
                said = "\n".join(part.strip().strip("*").strip() for part in
                                 re.sub(r"^(?:--+|#+|/\*+)|\*+/$", "", text).split("\n")).strip()
                begin = starts[bisect_right(starts, m.start()) - 1]
                alone = not sql[begin:m.start()].strip()
                if alone and said and not _TOOL_RE.match(said) and re.search(r"\w", said):
                    self.above[line(m.end() - 1)] = said
                    for part in range(line(m.start()), line(m.end() - 1)):
                        self.above[part] = ""
                elif said:
                    self.behind[line(m.start())] = said

    def said_above(self, line: int) -> str:
        found = []
        while (line := line - 1) in self.above:
            found.append(self.above[line])
        return "\n".join(part for part in reversed(found) if part)

    def statements(self) -> Iterator[list[_Token]]:
        found: list[_Token] = []
        for token in self.tokens:
            if token.text == ";":
                yield found
                found = []
            else:
                found.append(token)
        yield found


def _name(token: _Token) -> str:
    return _plain(token.text)


def _quoted(token: _Token) -> str:
    return re.sub(r"^[eE]?'|'$", "", token.text).replace("''", "'").strip()


def _closing(tokens: list[_Token], at: int) -> int:
    """The bracket that closes the one at ``at``."""
    depth = 0
    for i in range(at, len(tokens)):
        depth += {"(": 1, ")": -1}.get(tokens[i].text, 0)
        if not depth:
            return i
    return len(tokens)


def _parts(tokens: list[_Token]) -> Iterator[list[_Token]]:
    """What the commas set apart."""
    found, depth = [], 0
    for token in tokens:
        depth += {"(": 1, ")": -1}.get(token.text, 0)
        if token.text == "," and not depth:
            yield found
            found = []
        else:
            found.append(token)
    if found:
        yield found


def _listed(tokens: list[_Token], at: int) -> list[str]:
    """The names in the brackets that open at ``at``."""
    if at >= len(tokens) or tokens[at].text != "(":
        return []
    return [_name(part[0]) for part in _parts(tokens[at + 1:_closing(tokens, at)]) if part and part[0].kind == "name"]


def _after(words: list[str], *skipped: str) -> int:
    """The first position whose word is none of these."""
    at = 0
    while at < len(words) and words[at] in skipped:
        at += 1
    return at


def _is_column(tokens: list[_Token], words: list[str]) -> bool:
    """``key TEXT PRIMARY KEY`` against ``KEY by_name (name)``: "key" and
    the like may also be the name of a column."""
    if tokens[0].text[0] in "\"`[":
        return True
    if len(words) < 2 or tokens[1].kind != "name":
        return False
    if words[0] in ("key", "index"):
        opens = words.index("(") if "(" in words[2:3] or words[2:3] == ["using"] and "(" in words else 0
        return not (opens and opens + 1 < len(tokens) and tokens[opens + 1].kind == "name")
    return words[0] in ("period", "like") and "(" not in words[2:4] and kind_of(words[1]) != STRING


class Reader:
    """What a row of files leaves in the database."""

    def __init__(self) -> None:
        self.tables: dict[str, Made] = {}
        self.views: dict[str, tuple[str, int]] = {}
        self.enums: dict[str, list[str]] = {}
        self._gone: dict[str, Made] = {}

    def read(self, sql: str, path: str, first: int = 1) -> None:
        text = _Text(_DOWN_RE.sub("", sql), path, first)
        for tokens in text.statements():
            words = [token.word for token in tokens]
            if words[:1] == ["create"]:
                self._create(text, tokens, words)
            elif words[:2] == ["alter", "table"]:
                at = 2 + _after(words[2:], "if", "exists", "only")
                if at < len(tokens) and (made := self._find(_name(tokens[at]))):
                    for part in _parts(tokens[at + 1:]):
                        made = self._alter(text, made, part)
            elif words[:2] == ["alter", "type"] and "value" in words:
                values = [_quoted(t) for t in tokens if t.kind == "text"]
                type_ = _name(tokens[2]).rpartition(".")[2].casefold()
                known = [self.enums.get(type_, []), *(
                    c.enum for made in self.tables.values() for c in made.columns.values()
                    if _plain(c.written).rpartition(".")[2].casefold() == type_)]
                for enum in known:
                    if words[3] == "add" and enum and values[0] not in enum:
                        enum.append(values[0])
                    elif words[3] == "rename" and len(values) == 2:
                        enum[:] = [values[1] if v == values[0] else v for v in enum]
            elif words[:2] == ["drop", "table"]:
                at = 2 + _after(words[2:], "if", "exists")
                for part in _parts(tokens[at:]):
                    if part and (made := self._find(_name(part[0]))):
                        self._gone[made.name] = self.tables.pop(made.name)
            elif words[:2] == ["drop", "view"]:
                at = 2 + _after(words[2:], "if", "exists")
                if at < len(tokens):
                    self.views.pop(_name(tokens[at]), None)
            elif words[:2] == ["drop", "index"]:
                at = 2 + _after(words[2:], "concurrently", "if", "exists")
                on = [self._find(_name(tokens[words.index("on") + 1]))] if "on" in words[at:-1] else self.tables.values()
                for part in _parts(tokens[at:]):
                    for made in on:
                        if part and made:
                            made.drop_rule(_name(part[0]))
            elif words[:2] == ["rename", "table"]:
                for part in _parts(tokens[2:]):
                    if len(part) == 3 and (made := self._find(_name(part[0]))):
                        self._rename(made, _name(part[2]))
            elif words[:2] == ["comment", "on"] and len(tokens) >= 6 and tokens[-1].kind == "text":
                self._comment(words[2], _name(tokens[3]), _quoted(tokens[-1]))

    def _find(self, name: str) -> Made | None:
        """As the code may leave out the schema; two that are told are two tables."""
        if name in self.tables:
            return self.tables[name]
        schema, _, short = name.casefold().rpartition(".")
        found = [t for n, t in self.tables.items() if n.casefold().rpartition(".")[2] == short
                 and (not schema or n.casefold().rpartition(".")[0] in ("", schema))]
        return found[0] if len(found) == 1 else None

    def _create(self, text: _Text, tokens: list[_Token], words: list[str]) -> None:
        at = 1 + _after(words[1:], "or", "replace", "temp", "temporary", "global", "local", "unlogged",
                        "unique", "materialized", "algorithm", "sql", "security", "force", "recursive")
        what = words[at:at + 1]
        at += 1 + _after(words[at + 1:], "if", "not", "exists", "concurrently")
        if at >= len(tokens) or tokens[at].kind != "name":
            return
        name = _name(tokens[at])
        if HOLE in tokens[at].text:
            return
        if what == ["view"]:
            self.views[name] = text.path, tokens[0].line
        elif what == ["type"] and words[at + 1:at + 3] == ["as", "enum"]:
            self.enums[name.rpartition(".")[2].casefold()] = [
                _quoted(t) for t in tokens[at + 3:] if t.kind == "text"]
        elif what == ["index"] and words[1] == "unique" and "where" not in words and "on" in words:
            on = words.index("on")
            on += 1 + _after(words[on + 1:], "only")
            columns = _listed(tokens, words.index("(", on)) if "(" in words[on:] else []
            if (made := self._find(_name(tokens[on]))) and len(columns) == 1 and columns[0] in made.columns:
                made.rule("unique", columns[0], name.rpartition(".")[2])
        elif what == ["table"] and words[at + 1:at + 2] == ["("] and not self._find(name):
            made = Made(name, text.path, tokens[0].line, says=text.said_above(tokens[0].line))
            self.tables[name] = made
            end = _closing(tokens, at + 1)
            for part in _parts(tokens[at + 2:end]):
                self._define(text, made, part)
            for i in range(end, len(tokens)):
                said = i + 2 if words[i + 1:i + 2] == ["="] else i + 1
                if words[i] == "comment" and said < len(tokens) and tokens[said].kind == "text":
                    self._comment("table", name, _quoted(tokens[said]))

    def _comment(self, what: str, name: str, said: str) -> None:
        if what == "table" and (made := self._find(name)):
            if is_label(said):
                made.label = said
            else:
                made.says = said
        elif what == "column" and (made := self._find(name.rpartition(".")[0])):
            if column := made.columns.get(name.rpartition(".")[2]):
                column.says = said

    def _rename(self, made: Made, to: str) -> None:
        """A table made again under its old name keeps what was said of it."""
        if "." not in to and "." in made.name:
            to = f"{made.name.rpartition('.')[0]}.{to}"
        del self.tables[made.name]
        if old := self._gone.pop(to, None):
            made.says, made.label = old.says or made.says, old.label or made.label
            for name, column in made.columns.items():
                if name in old.columns:
                    column.says = column.says or old.columns[name].says
        for other in (made, *self.tables.values()):
            for column in other.columns.values():
                if column.to and column.to[0] == made.name:
                    column.to = to, column.to[1]
        made.name = to
        self.tables[to] = made

    def _alter(self, text: _Text, made: Made, tokens: list[_Token]) -> Made:
        words = [token.word for token in tokens]
        if words[:2] in (["rename", "to"], ["rename", "as"]) and len(tokens) > 2:
            self._rename(made, _name(tokens[2]))
        elif words[:1] == ["rename"] and "to" in words and words[1] not in ("index", "key", "constraint"):
            at = 2 if words[1] == "column" else 1
            made.rename(_name(tokens[at]), _name(tokens[-1]))
        elif words[:1] in (["add"], ["modify"], ["change"]):
            at = 1 + _after(words[1:], "column", "if", "not", "exists")
            if words[0] == "change" and at + 1 < len(tokens):
                made.rename(_name(tokens[at]), _name(tokens[at + 1]))
                at += 1
            if words[at:at + 1] == ["("]:  # several at once
                for part in _parts(tokens[at + 1:_closing(tokens, at)]):
                    self._define(text, made, part)
            else:
                self._define(text, made, tokens[at:])
        elif words[:1] == ["drop"] and len(words) > 1:
            at = 1 + _after(words[1:], "column", "if", "exists")
            if words[1:3] == ["primary", "key"]:
                made.key = []
            elif words[1] in ("index", "key", "constraint", "foreign", "check") and len(tokens) > 2:
                at = 2 + _after(words[2:], "key", "if", "exists")
                if at < len(tokens):
                    made.drop_rule(_name(tokens[at]))
            elif words[1] == "column" or len(tokens) == 2:
                made.columns.pop(_name(tokens[at]), None)
                made.rules = [rule for rule in made.rules if rule[1] != _name(tokens[at])]
                if _name(tokens[at]) in made.key:
                    made.key = []
        elif words[:1] == ["alter"] and "type" in words:
            at = 2 if words[1] == "column" else 1
            if column := made.columns.get(_name(tokens[at])):
                column.written = _name(tokens[min(words.index("type") + 1, len(tokens) - 1)])
                column.kind = kind_of(column.written)
        return made

    def _define(self, text: _Text, made: Made, tokens: list[_Token]) -> None:
        """A column, or a rule for some."""
        if not tokens or tokens[0].kind != "name":
            return
        words = [token.word for token in tokens]
        if words[0] in _CONSTRAINTS and not _is_column(tokens, words):
            return self._rule(made, tokens, words)
        name = _name(tokens[0])
        ends = next((i for i, w in enumerate(words[1:], 1) if w in _AFTER_TYPE and not (
            w == "character" and i == 1)), len(tokens))
        if words[1:2] == ["enum"]:
            ends = max(ends, _closing(tokens, 2) + 1)
        written = text.sql[tokens[1].start:tokens[ends - 1].end] if ends > 1 else ""
        column = Column(name, kind_of(written), text.path, tokens[0].line, " ".join(written.split()))
        column.says = "\n".join(filter(None, (text.said_above(tokens[0].line), text.behind.get(tokens[-1].line))))
        if words[1:2] == ["enum"]:
            column.enum = [_quoted(t) for t in tokens[2:ends] if t.kind == "text"]
        elif words[1:2] == ["set"]:  # also several of them, and none
            several = "可以同时取几个：" + "、".join(_quoted(t) for t in tokens[2:ends] if t.kind == "text")
        elif tokens[1:] and tokens[1].kind == "name":
            column.enum = list(self.enums.get(_name(tokens[1]).rpartition(".")[2].casefold(), ()))
        if column.kind == STRING and _NOW_RE.search(text.sql[tokens[0].start:tokens[-1].end]):
            column.kind = DATETIME
        if before := made.columns.get(name):  # told anew, but its rules stay
            told = {rule[0] for rule in made.rules if rule[1] == name}
            column.to = before.to if "to" in told else None
            column.enum = column.enum or (before.enum if "enum" in told else [])
            column.says = column.says or before.says
        made.columns[name] = column
        rest = words[ends:]
        if "primary" in rest:
            at = ends + rest.index("primary")
            made.key, made.key_name = [name], _name(tokens[at - 1]) if words[at - 2] == "constraint" else ""
        column.unique = any(rule[:2] == ("unique", name) for rule in made.rules)
        for i in range(ends, len(tokens)):
            called = _name(tokens[i - 1]) if words[i - 2] == "constraint" else ""
            if words[i] == "unique":
                made.rule("unique", name, called)
            elif words[i] == "references" and i + 1 < len(tokens):
                column.to = _name(tokens[i + 1]), next(iter(_listed(tokens, i + 2)), "")
                made.rule("to", name, called)
            elif words[i] == "check":
                self._check(made, tokens[i + 1:], called)
            elif words[i] == "comment" and i + 1 < len(tokens) and tokens[i + 1].kind == "text":
                column.says = _quoted(tokens[i + 1])
        if words[1:2] == ["set"]:
            column.says = "\n".join(filter(None, (column.says, several)))

    def _rule(self, made: Made, tokens: list[_Token], words: list[str]) -> None:
        called = ""
        if words[0] == "constraint":
            at = 1 if words[1:2] and words[1] in _CONSTRAINTS else 2
            called = _name(tokens[1]) if at == 2 and len(tokens) > 1 else ""
            tokens, words = tokens[at:], words[at:]
        opens = words.index("(") if "(" in words else len(words)
        columns = _listed(tokens, opens)
        if words[:1] == ["primary"]:
            made.key, made.key_name = columns, called
        elif words[:1] == ["unique"] and len(columns) == 1 and columns[0] in made.columns:
            if opens > 1 and words[opens - 1] not in ("key", "index"):  # UNIQUE KEY name (column)
                called = _name(tokens[opens - 1])
            made.rule("unique", columns[0], called)
        elif words[:1] == ["foreign"] and "references" in words and columns:
            at = words.index("references") + 1
            if at < len(tokens) and columns[-1] in made.columns:
                # Of several columns the last tells the rows apart: (tenant, order).
                made.columns[columns[-1]].to = _name(tokens[at]), (_listed(tokens, at + 1) or [""])[-1]
                made.rule("to", columns[-1], called)
        elif words[:1] == ["check"]:
            self._check(made, tokens[1:], called)

    def _check(self, made: Made, tokens: list[_Token], called: str = "") -> None:
        """``status IN ('open', 'done')``: all that the column may hold."""
        tokens = tokens[:_closing(tokens, 0) + 1]
        words = [token.word for token in tokens]
        if any(word in ("case", "xor") or word == "not" and words[i - 1] != "is" for i, word in enumerate(words)):
            return  # says what it may not hold, or not for all rows
        if "or" in words and (
                len({_name(t) for t in tokens if t.kind == "name"} & made.columns.keys()) > 1
                or sum(word in ("in", "any") for word in words) != 1
                or {t.text for t in tokens if t.kind != "text"} & {"<", ">", "<>", "!=", "~"} or "like" in words
                or "any" not in words and any("=" in t.text for t in tokens if t.kind != "text")):
            return  # only "IS NULL OR ... IN (...)" is sure
        for i, word in enumerate(words):
            if tokens[i].kind != "name" or (column := made.columns.get(_name(tokens[i]))) is None:
                continue
            if words[i + 1:i + 3] == ["in", "("]:
                inside = tokens[i + 3:_closing(tokens, i + 2)]
            elif "any" in words[i + 1:i + 8]:  # as PostgreSQL writes it down
                by = {t.word for t in tokens[i + 1:i + 1 + words[i + 1:].index("any")]}
                if not {"="} <= by or by & {"<", ">", "!", "~", "like", "ilike", "similar"}:
                    continue
                inside = tokens[i + 1:]
            else:
                continue
            if values := [_quoted(t) for t in inside if t.kind == "text"]:
                column.enum = list(dict.fromkeys(values))
                made.rule("enum", column.name, called)
            elif "".join(t.text for t in inside) in ("0,1", "1,0"):
                column.kind = BOOLEAN


# --- the files of a commit ------------------------------------------------------

def _in_order(path: str) -> list:
    return [int(part) if part.isdigit() else part for part in _DIGITS_RE.split(path)]


def _together(path: str) -> str:
    """What tells one row of migrations from another: the folder, or the
    one above where each migration has a folder of its own."""
    folder, _, name = path.rpartition("/")
    return folder.rpartition("/")[0] if name in ("migration.sql", "up.sql") else folder


def read_files(texts: dict[str, str]) -> list[Reader]:
    """The tables of each folder, the one with the most first."""
    folders: dict[str, list[str]] = defaultdict(list)
    for path in texts:
        if not re.search(r"(?:^|[./_-])(?:down|rollback|undo)\.sql$", path, re.I):
            folders[_together(path)].append(path)
    found = []
    for folder in sorted(folders):
        reader = Reader()
        for path in sorted(folders[folder], key=_in_order):
            reader.read(texts[path], path)
        if reader.tables or reader.views:
            found.append(reader)
    return sorted(found, key=lambda r: -len(r.tables))


# --- joins --------------------------------------------------------------------------

_NO_ALIAS = {"on", "where", "set", "inner", "left", "right", "full", "cross", "natural", "join", "group", "order",
             "limit", "having", "union", "using", "values", "select", "returning", "as", "default", "for", "when",
             "indexed", "force", "use", "ignore", "partition", "except", "intersect", "offset", "window"}


def joins_in(sql: str) -> list[tuple[tuple[str, str], tuple[str, str]]]:
    """Which column of which table is compared with which of another:
    ``a.x = b.y`` and ``x IN (SELECT y FROM b)``."""
    known = {name.casefold(): name for name, _ in tables_in(sql) if HOLE not in name}
    tokens = _Text(sql, "").tokens
    words = [token.word for token in tokens]
    scope, above, scopes = 0, [-1], []
    named: list[dict[str, str | None]] = [{}]
    for i, token in enumerate(tokens):
        if token.text == "(":
            above.append(scope)
            named.append({})
            scope = len(above) - 1
        scopes.append(scope)
        if token.text == ")" and scope:
            scope = above[scope]
        elif token.kind == "name" and (table := known.get(_name(token).casefold())) \
                and words[i - 1:i] and words[i - 1] in ("from", "join", "update", "into", ",", "only", "delete"):
            at = i + 2 if words[i + 1:i + 2] == ["as"] else i + 1
            other = words[at] if at < len(tokens) and tokens[at].kind == "name" \
                and words[at] not in _NO_ALIAS else table.rpartition(".")[2].casefold()
            here = named[scope]
            here[other] = table if here.get(other, table) == table else None

    def of(at: int) -> tuple[str, str] | None:
        if tokens[at].kind != "name" or HOLE in tokens[at].text:
            return None
        owner, _, column = _name(tokens[at]).rpartition(".")
        look = scopes[at]
        if not owner:  # only sure if there is one table
            tables = {*named[look].values()}
            return (tables.pop(), column) if len(tables) == 1 and None not in tables else None
        owner = owner.rpartition(".")[2].casefold()
        while look >= 0:
            if owner in named[look]:
                return (named[look][owner], column) if named[look][owner] else None
            look = above[look]
        return None

    found = {}
    for i in range(1, len(tokens) - 1):
        if words[i] == "=" and words[i - 2:i - 1] != ["set"] and words[i + 2:i + 3] != ["("]:
            pair = of(i - 1), of(i + 1)
            if "." not in tokens[i - 1].text or "." not in tokens[i + 1].text:
                continue
        elif words[i] == "in" and words[i + 1:i + 3] == ["(", "select"] and i + 4 < len(tokens) \
                and words[i + 4] == "from":
            pair = of(i - 1 if words[i - 1] != "not" else i - 2), of(i + 3)
        else:
            continue
        if None not in pair and pair[0] != pair[1]:
            found[pair] = None
    return list(found)
