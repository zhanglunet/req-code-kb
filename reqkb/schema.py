"""The columns and keys of each table, from the models of the code and
the SQL that makes the tables (docs/ontology.md).

Knows Django, SQLAlchemy, SQLModel, Prisma, Drizzle and SQL written out.
What is not declared is left open: no database is asked.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator

from .atoms import MAX_MD_BYTES, Snapshot, _Blobs, _list_files
from .chain import FRAMEWORK_MODELS, Table, _find_models, _texts
from .ddl import BOOLEAN, DATE, DATETIME, INTEGER, NUMBER, STRING, Column, Made, Reader, Schema, \
    _in_order, joins_in, kind_of, read_files
from .interfaces import DYNAMIC
from .parse import decode_text
from .sqltables import HOLE
from .treesitter import SCRIPTS
from .tsproject import TsProject, read_config
from .tstables import Tables
from .values import Key, Project, tail
from .words import is_test_path

_DJANGO = ((re.compile(r"(?:Big|Small|Positive|Auto)\w*(?:Integer|Auto)?Field$|IntegerField$|AutoField$"), INTEGER),
           (re.compile(r"DecimalField$|FloatField$"), NUMBER), (re.compile(r"(?:Null)?BooleanField$"), BOOLEAN),
           (re.compile(r"DateTimeField$"), DATETIME), (re.compile(r"DateField$"), DATE),
           (re.compile(r"Field$"), STRING))
_LINKS = {"ForeignKey", "OneToOneField", "ParentalKey"}
_PYTHON = {"int": INTEGER, "float": NUMBER, "Decimal": NUMBER, "bool": BOOLEAN, "date": DATE,
           "datetime": DATETIME, "str": STRING}
_PRISMA = {"Int": INTEGER, "BigInt": INTEGER, "Float": NUMBER, "Decimal": NUMBER, "Boolean": BOOLEAN,
           "DateTime": DATETIME, "String": STRING, "Json": STRING, "Bytes": STRING}
_COLUMN_CALLS = {"Column", "mapped_column"}
_MAKES_RE = re.compile(r"^\s*create\s+(?:temp\w*\s+)?table\b", re.I | re.M)
_CHANGES_RE = re.compile(r"^\s*(?:alter\s+table|create\s+unique\s+index|drop\s+index|comment\s+on)\b", re.I)
_BACK_RE = re.compile(r"(?:^|[._])(?:down|downgrade|rollback|backwards?|revert|undo)$", re.I)


def read_schema(repo: str, snapshot: Snapshot, chains: dict) -> Schema:
    """All that the commit says of its tables. Models come before SQL,
    as they say more; what they leave out is taken from the SQL."""
    sql, prisma = _files(repo, snapshot.info["commit"])
    texts, copies = _texts(snapshot)
    texts = {path: text for path, text in texts.items() if not is_test_path(path)}
    project = Project(texts, copies)
    schema = Schema()
    for made in (*_python_models(project), *_core_tables(project), *_drizzle(snapshot),
                 *(m for path, text in prisma.items() for m in _prisma(path, text))):
        # A migration may have a class of its own, with the few columns it needs.
        known = schema.tables.get(made.name)
        if known is None or len(made.columns) > len(known.columns):
            schema.tables[made.name] = made
    readers = read_files(sql)
    readers += _in_code([*_in_python(project), *(
        (step["path"], part["line"], part["text"]) for step in chains["steps"] for part in step["sql"]
        if not step["path"].endswith(".py") and not _BACK_RE.search(step["name"]))])
    for reader in readers:
        schema.views |= {name: place for name, place in reader.views.items() if name not in schema.views}
        for made in reader.tables.values():
            _add(schema.tables, made)
    schema.views = {name: place for name, place in schema.views.items() if name not in schema.tables}
    _joins(schema, chains)
    return schema


def _in_code(texts: list[tuple[str, int, str]]) -> list[Reader]:
    """SQL written in code: each text that makes tables on its own, then
    what later texts change in them, by the names of the files."""
    readers: list[Reader] = []
    for path, first, text in sorted(texts, key=lambda t: (_in_order(t[0]), t[1])):
        if _MAKES_RE.search(text):
            readers.append(Reader())
            readers[-1].read(text, path, first)
        elif _CHANGES_RE.search(text):
            for reader in readers:
                reader.read(text, path, first)
    return readers


def _files(repo: str, commit: str) -> tuple[dict[str, str], dict[str, str]]:
    sql, prisma = {}, {}
    blobs = _Blobs(repo)
    try:
        for mode, record in _list_files(repo, commit):
            into = sql if record.path.lower().endswith(".sql") else \
                prisma if record.path.endswith(".prisma") else None
            if into is not None and mode.startswith("100") and record.size <= MAX_MD_BYTES \
                    and not is_test_path(record.path) and "node_modules/" not in record.path:
                into[record.path] = decode_text(blobs.read(record.blob))[0]
    finally:
        blobs.close()
    return sql, prisma


def _add(tables: dict[str, Made], made: Made) -> None:
    """The same table, told of a second time."""
    if not (known := tables.get(made.name) or next(
            (t for n, t in tables.items() if n.rpartition(".")[2] == made.name.rpartition(".")[2]
             and "" in (n.rpartition(".")[0], made.name.rpartition(".")[0])), None)):
        tables[made.name] = made
        return
    known.label, known.says = known.label or made.label, known.says or made.says
    known.key = known.key or made.key
    ours, theirs = known.columns.keys(), made.columns.keys()
    if ours and theirs and ours != theirs and not known.problems:
        known.problems.append(
            f"{made.path}:{made.line} 也定义了这张表，字段不一样：" + "；".join(
                f"{where}{'、'.join(sorted(names)[:8])}{' 等' if len(names) > 8 else ''}" for where, names in (
                    ("只有这里有 ", theirs - ours), ("这里没有 ", ours - theirs)) if names))
    if not ours:
        known.columns, known.path, known.line = made.columns, made.path, made.line
    for name in ours & theirs:
        one, other = known.columns[name], made.columns[name]
        one.says, one.to, one.enum = one.says or other.says, one.to or other.to, one.enum or other.enum
        one.unique = one.unique or other.unique


def _joins(schema: Schema, chains: dict) -> None:
    for step in chains["steps"]:
        for part in step["sql"]:
            for pair in joins_in(part["text"]):
                sides = []
                for table, column in pair:
                    made = schema.tables.get(table) or schema.tables.get(table.rpartition(".")[2])
                    if made and column in made.columns:
                        sides.append((made.name, column))
                if len(sides) == 2 and sides[0] != sides[1]:
                    places = schema.joins.setdefault((min(sides), max(sides)), [])
                    if (place := (step["path"], part["line"])) not in places:
                        places.append(place)


# --- Python -----------------------------------------------------------------------

def _python_models(project: Project) -> Iterator[Made]:
    models = _find_models(project)
    for key, table in models.items():
        if table.name == DYNAMIC or key[0] in project.outside:
            continue
        if key[1] < 0:  # of the framework: only its key is sure
            if not project.settings:
                continue
            yield Made(table.name, "", 0, key=["session_key" if table.name == "django_session" else
                                               "key" if table.name == "authtoken_token" else "id"], model=table.model)
            continue
        made = Made(table.name, table.path, table.line, model=table.model.rpartition(".")[2],
                    says=(ast.get_docstring(project.node(key)) or "").partition("\n\n")[0])
        owners, outside = project.bases(key)
        django = any("django" in base or base in FRAMEWORK_MODELS for base in outside)
        for owner in reversed(owners):
            if owner != key and owner in models and models[owner].name != table.name:
                if django:  # a table of its own, that this one points to
                    pointer = models[owner].model.rpartition(".")[2].lower() + "_ptr_id"
                    made.columns[pointer] = Column(pointer, INTEGER, table.path, table.line,
                                                   to=(models[owner].name, "id"))
                    made.key = [pointer]
                continue
            for name, given in project.class_of(owner).attributes.items():
                value, annotation = given[0]  # what methods set comes later
                column = _django(project, models, key, owner, name, value) if django else \
                    _sqlalchemy(project, models, owner[0], name, value, annotation)
                if column:
                    made.columns[column[0].name] = column[0]
                    if column[1]:
                        made.key = [*(k for k in made.key if not django and k != column[0].name), column[0].name]
        if django:
            if not made.key:
                made.columns = {"id": Column("id", INTEGER, table.path, table.line)} | made.columns
                made.key = ["id"]
            meta = project.class_of(key).methods.get("Meta")
            named = project.class_of((key[0], meta)).attributes.get("verbose_name") if meta is not None else None
            made.many = [(one.field, models[one.to].name, one.path, one.call.lineno) for one in project.relations
                         if one.model == key and one.kind == "ManyToManyField" and one.to in models]
            if named and (said := _said(project, named[0][0], key[0])):
                made.label = said
        yield made


def _said(project: Project, node: ast.expr | None, path: str) -> str:
    """A text, also one marked for translation."""
    if isinstance(node, ast.Call) and node.args and tail(node.func) in (
            "_", "gettext", "gettext_lazy", "ugettext_lazy", "pgettext_lazy"):
        node = node.args[-1]
    found = project.texts(node, path) or []
    return found[0].strip() if len(found) == 1 and HOLE not in found[0] else ""


def _stored(project: Project, node: ast.expr | None, path: str) -> str:
    """A value that a column may hold, also a whole number."""
    try:
        value = ast.literal_eval(node)
    except (ValueError, TypeError):
        value = None
    return str(value) if type(value) is int else _said(project, node, path)


def _keywords(call: ast.Call) -> dict[str, ast.expr]:
    return {k.arg: k.value for k in call.keywords if k.arg}


def _true(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def _django(project: Project, models: dict[Key, Table], key: Key, owner: Key, name: str,
            value: ast.expr | None) -> tuple[Column, bool] | None:
    if not isinstance(value, ast.Call):
        return None
    called, given, path = tail(value.func), _keywords(value), owner[0]
    link = called in _LINKS or called.endswith("ForeignKey")
    kind = next((kind for pattern, kind in _DJANGO if pattern.search(called)), None)
    if not link and (kind is None or called in ("ManyToManyField", "GenericForeignKey")):
        return None
    stored = _said(project, given.get("db_column"), path) or (name + "_id" if link else name)
    column = Column(stored, kind or STRING, path, value.lineno, called, unique=_true(given.get("unique"))
                    or called == "OneToOneField", says=_said(project, given.get("verbose_name"), path)
                    or ("" if link or not value.args else _said(project, value.args[0], path)))
    if help_ := _said(project, given.get("help_text"), path):
        column.says = "；".join(filter(None, (column.says, help_)))
    if link:
        to = given.get("to") or (value.args[0] if value.args else None)
        found = {models[k].name for k in project.model_named(to, path, key) if k in models} if to else set()
        if len(found) == 1:
            column.to = found.pop(), _said(project, given.get("to_field"), path)
    elif "choices" in given:
        column.meanings = dict(_choices(project, given["choices"], path))
        column.enum = list(column.meanings)
        column.meanings = {k: v for k, v in column.meanings.items() if v}
    return column, _true(given.get("primary_key"))


def _choices(project: Project, node: ast.expr, path: str) -> Iterator[tuple[str, str]]:
    """Values with what they mean: a list of pairs, or a class of them."""
    if isinstance(node, ast.Attribute) and node.attr == "choices":
        node = node.value
    if isinstance(node, ast.Name | ast.Attribute):
        for value in project.eval(node, path):
            if project.is_class(value):
                yield from _members(project, value.key)
                return
        node, path = project.alias(node, path)
        if isinstance(node, ast.Name):
            bound = [b for b in project.files[path].names.bindings(node) if isinstance(b, ast.expr)]
            node = bound[0] if len(bound) == 1 else node
    for part in node.elts if isinstance(node, ast.Tuple | ast.List) else ():
        if isinstance(part, ast.Tuple | ast.List) and len(part.elts) == 2:
            if isinstance(part.elts[1], ast.Tuple | ast.List):
                yield from _choices(project, part.elts[1], path)
            elif stored := _stored(project, part.elts[0], path):
                yield stored, _said(project, part.elts[1], path)


def _members(project: Project, key: Key) -> Iterator[tuple[str, str]]:
    for name, given in project.class_of(key).attributes.items():
        value = given[0][0]
        parts = value.elts if isinstance(value, ast.Tuple) else [value]
        if not name.startswith("_") and parts and (stored := _stored(project, parts[0], key[0])):
            yield stored, _said(project, parts[1], key[0]) if len(parts) > 1 else ""


def _sqlalchemy(project: Project, models: dict[Key, Table], path: str, name: str, value: ast.expr | None,
                annotation: ast.expr | None) -> tuple[Column, bool] | None:
    """A column of a class, by its call or, with SQLModel, its annotation."""
    called = tail(value.func) if isinstance(value, ast.Call) else ""
    if name.startswith("__") or called in ("relationship", "Relationship", "association_proxy", "synonym",
                                           "column_property", "backref"):
        return None
    written = [n.id for n in ast.walk(annotation) if isinstance(n, ast.Name)] if annotation else []
    if called not in _COLUMN_CALLS and (annotation is None or any(w in written for w in (
            "ClassVar", "Relationship", "relationship", "WriteOnlyMapped", "DynamicMapped"))):
        return None
    line = (value or annotation).lineno
    if called not in (*_COLUMN_CALLS, "Field") and value is None and "Mapped" not in written \
            and not {*written} & _PYTHON.keys():
        return None
    return _column(project, models, path, name, line, value if called in (*_COLUMN_CALLS, "Field") else None, written)


def _column(project: Project, models: dict[Key, Table], path: str, name: str, line: int,
            call: ast.Call | None, written: list[str]) -> tuple[Column, bool]:
    kind = next((_PYTHON[w] for w in written if w in _PYTHON), STRING)
    column = Column(name, kind, path, line, " ".join(w for w in written if w not in ("Mapped", "Optional")))
    for word in written:
        _enum_of(project, column, ast.Name(word), path)
    if call is None:
        return column, False
    given, parts = _keywords(call), list(call.args)
    if "sa_column" in given and isinstance(given["sa_column"], ast.Call):
        return _column(project, models, path, name, line, given["sa_column"], written)
    if tail(call.func) != "Field":
        if parts and isinstance(parts[0], ast.Constant) and isinstance(parts[0].value, str):
            column.name = parts.pop(0).value
        for part in [*parts, *([given["type_"]] if "type_" in given else [])]:
            inner = tail(part.func) if isinstance(part, ast.Call) else tail(part)
            if inner == "ForeignKey" and isinstance(part, ast.Call) and part.args:
                column.to = _target(project, models, part.args[0], path)
            elif inner == "Enum" and isinstance(part, ast.Call):
                if texts := [said for a in part.args if isinstance(a, ast.Constant)
                             and (said := _said(project, a, path))]:
                    column.enum = texts
                elif part.args:
                    _enum_of(project, column, part.args[0], path)
                column.written = "Enum"
            elif inner and inner not in ("Computed", "Identity", "Sequence", "CheckConstraint"):
                column.written = inner
                # A type of the project's own says less than the annotation.
                if kind_of(inner) != STRING or not written:
                    column.kind = kind_of(inner)
    elif to := _said(project, given.get("foreign_key"), path):
        column.to = to.rpartition(".")[0], to.rpartition(".")[2]
    column.unique = _true(given.get("unique"))
    column.says = _said(project, given.get("comment") or given.get("doc") or given.get("description"), path)
    return column, _true(given.get("primary_key"))


def _enum_of(project: Project, column: Column, node: ast.expr, path: str) -> None:
    """The values of a class of the project that is an Enum. SQLAlchemy
    keeps the names of the members, not their values: both are only
    taken when they are the same."""
    if isinstance(node, ast.Name) and not hasattr(node, "lineno"):  # out of an annotation
        file = project.files[path]
        found = [v for v in project.member(path, node.id)] if node.id not in _PYTHON and file else []
    else:
        found = list(project.eval(node, path))
    for value in found:
        if project.is_class(value) and any(base.rpartition(".")[2] in ("Enum", "StrEnum", "TextChoices")
                                           for base in project.bases(value.key)[1]):
            names = [n for n in project.class_of(value.key).attributes if not n.startswith("_")]
            values = [stored for stored, _ in _members(project, value.key)]
            if names == values:
                column.enum = values
            elif values:
                column.says = f"取值见 {value.path} 的 {project.qualname(value.key)}：{'、'.join(values)}"


def _target(project: Project, models: dict[Key, Table], node: ast.expr, path: str) -> tuple[str, str] | None:
    if said := _said(project, node, path):
        return (said.rpartition(".")[0], said.rpartition(".")[2]) if "." in said else None
    if isinstance(node, ast.Attribute):
        found = {models[v.key].name for v in project.eval(node.value, path) if v.kind == "def" and v.key in models}
        if len(found) == 1:
            return found.pop(), node.attr
    return None


def _core_tables(project: Project) -> Iterator[Made]:
    """``Table("users", metadata, Column(...))``"""
    for path, file in project.files.items():
        if path in project.outside:
            continue
        for call in file.calls:
            if tail(call.func) != "Table" or len(call.args) < 2 or not (name := _said(project, call.args[0], path)):
                continue
            made = Made(name, path, call.lineno)
            for part in call.args[2:]:
                if isinstance(part, ast.Call) and tail(part.func) == "Column" and part.args \
                        and (inner := _said(project, part.args[0], path)):
                    column, key = _column(project, {}, path, inner, part.lineno, part, [])
                    made.columns[inner] = column
                    made.key += [inner] if key else []
            if made.columns:
                yield made


def _in_python(project: Project) -> Iterator[tuple[str, int, str]]:
    """SQL that makes or changes tables, written in Python, but not what
    a migration does to go back."""
    for path, file in project.files.items():
        if path in project.outside:
            continue
        look = [file.tree]
        while look:
            node = look.pop()
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and _BACK_RE.search(node.name):
                continue
            if isinstance(node, ast.Call) and tail(node.func) == "RunSQL":  # Django: there, and back
                look += [*node.args[:1], *(k.value for k in node.keywords if k.arg == "sql")]
                continue
            look += ast.iter_child_nodes(node)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                    and (_MAKES_RE.search(node.value) or _CHANGES_RE.search(node.value)):
                yield path, node.lineno, node.value


# --- JavaScript and TypeScript ------------------------------------------------------

def _prisma(path: str, text: str) -> Iterator[Made]:
    enums = {m[1]: [stored or name for name, stored in re.findall(
        r'^[ \t]*([A-Za-z]\w*)(?:[^\n/]*?[^@\n/]@map\(\s*(?:name:\s*)?"([^"]+)")?', m[2], re.M)]
             for m in re.finditer(r"^enum\s+(\w+)\s*\{(.*?)^\s*\}", text, re.M | re.S)}
    blocks = list(re.finditer(r"((?:^[ \t]*///[^\n]*\n)*)^model\s+(\w+)\s*\{(.*?)^\s*\}", text, re.M | re.S))
    mapped, columns = {}, {}
    for block in blocks:
        given = re.search(r'@@map\(\s*(?:name:\s*)?"([^"]+)"', block[3])
        mapped[block[2]] = given[1] if given else block[2]
        columns[block[2]] = {m[1]: m[2] for m in re.finditer(
            r'^\s*(\w+)\s.*?[^@]@map\(\s*(?:name:\s*)?"([^"]+)"', block[3], re.M)}
    for block in blocks:
        model, start = block[2], text.count("\n", 0, block.start(2)) + 1
        made = Made(mapped[model], path, start, model=model,
                    says="\n".join(line.strip().strip("/").strip() for line in block[1].splitlines()))
        stored, links, above = columns[model], [], []
        for number, line in enumerate(block[3].split("\n"), start):
            line = line.strip()
            if line.startswith("///"):
                above.append(line.strip("/ "))
                continue
            field = re.match(r"(\w+)\s+(\w+)(\[\])?(\?)?(.*)", line)
            if key := re.match(r"@@id\(\s*(?:fields:\s*)?\[([^\]]+)\]", line):
                made.key = [stored.get(n.strip(), n.strip()) for n in key[1].split(",")]
            elif field and not line.startswith("//") and field[2] in mapped:
                ends = re.search(r"fields:\s*\[([^\]]+)\].*?references:\s*\[([^\]]+)\]", field[5])
                if ends:
                    links.append((ends[1].split(",")[-1].strip(), field[2], ends[2].split(",")[-1].strip()))
            elif field and not line.startswith("//") and not field[3]:
                name = stored.get(field[1], field[1])
                column = Column(name, _PRISMA.get(field[2], STRING), path, number, field[2],
                                enum=list(enums.get(field[2], ())), unique="@unique" in field[5],
                                says=" ".join(filter(None, (*above, field[5].partition("//")[2].strip("/ ")))))
                made.columns[name] = column
                if re.search(r"@id\b", field[5]):
                    made.key = [name]
            above = []
        for name, other, to in links:
            if column := made.columns.get(stored.get(name, name)):
                column.to = mapped[other], columns[other].get(to, to)
        yield made


def _drizzle(snapshot: Snapshot) -> Iterator[Made]:
    if not {*SCRIPTS} & {*snapshot.info["languages"]}:
        return
    modules, settings = snapshot.scripts()
    project = TsProject(modules, {p: read_config(t) for p, t in settings.items()})
    tables = Tables(project, settings)
    calls = {(path, number): name for (path, number), name in tables.made.items()
             if name != DYNAMIC and not is_test_path(path)}
    named: dict[tuple[str, int], dict[str, str]] = {}  # property -> column
    found, waiting = {}, []
    for (path, number), name in calls.items():
        node = project.node(path, number)
        if len(node[2]) < 2:
            continue
        table = tables.known[name]
        made = found[path, number] = Made(name, path, table.line, model=table.model)
        shape = project.node(path, node[2][1])
        named[path, number] = {}
        for property_, part in shape[1].items() if shape[0] == "o" else ():
            chain, at = {}, part  # integer("user_id").notNull().references(() => users.id)
            while (step := project.node(path, at))[0] == "c":
                callee = project.node(path, step[1])
                if callee[0] == ".":
                    chain[callee[2]], at = step, callee[1]
                    continue
                kind = callee[2] if callee[0] == "i" else ""
                first = project.node(path, step[2][0]) if step[2] else ["u"]
                stored = first[1] if first[0] == "s" else property_
                column = Column(stored, kind_of(kind), path, step[3], kind, unique="unique" in chain)
                options = [project.node(path, p) for p in step[2] if project.node(path, p)[0] == "o"]
                for option in options:
                    mode = project.node(path, option[1]["mode"]) if "mode" in option[1] else ["u"]
                    if mode[0] == "s" and mode[1] in ("boolean", "timestamp", "timestamp_ms"):
                        column.kind = BOOLEAN if mode[1] == "boolean" else DATETIME
                    listed = project.node(path, option[1]["enum"]) if "enum" in option[1] else ["u"]
                    if listed[0] == "a":
                        column.enum = [n[1] for p in listed[1] if (n := project.node(path, p))[0] == "s"]
                made.columns[stored] = column
                named[path, number][property_] = stored
                if "primaryKey" in chain:
                    made.key = [stored]
                if "references" in chain and chain["references"][2]:
                    waiting.append((column, path, chain["references"][2][0]))
                break
    for column, path, given in waiting:
        for value in project.eval(path, given):
            for at in (project.unit_of(value) or {"returns": ()})["returns"]:
                node = project.node(value.path, at)
                if node[0] != ".":
                    continue
                for to in project.eval(value.path, node[1]):
                    if (place := (to.path, to.index)) in found:
                        column.to = found[place].name, named[place].get(node[2], node[2])
    yield from found.values()
