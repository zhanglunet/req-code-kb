"""Which tables Java code reads and writes: JPA and Spring Data, MyBatis
and MyBatis-Plus with their XML, and SQL handed to JDBC."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field

from .chain import MENTION, Table, _snake
from .interfaces import DYNAMIC
from .javaproject import JavaProject, JType, is_test_file
from .javaread import OF_ONE_PROFILE_RE, SETTINGS_RE
from .sqltables import HOLE, READ, WRITE, looks_like_sql, tables_in

_MAPPER_RE = re.compile(r"<mapper\b[^>]*?\bnamespace\s*=\s*[\"']([^\"']+)[\"']", re.S)
_STATEMENTS = {"select", "insert", "update", "delete"}
_TOKEN_RE = re.compile(r"<!--.*?-->|<!\[CDATA\[(.*?)\]\]>|<(/?)([\w:.-]+)((?:\s+[\w:.-]+\s*=\s*(?:\"[^\"]*\"|'[^']*'))*)\s*(/?)>",
                       re.S)
_ATTRIBUTE_RE = re.compile(r"([\w:.-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")
_READS_RE = re.compile(r"(?:select|find|get|list|query|count|exist|page|read|search|stream|one|fetch|load|lambdaQuery|"
                       r"ktQuery|obj|map|aggregate|has|check|by|scroll)")
_WRITES_RE = re.compile(r"(?:save|insert|update|delete|remove|persist|merge|lambdaUpdate|ktUpdate|batch|upsert|replace|"
                        r"logic|physical|add|create|findAnd|recover)")
_MAPPERS = {"BaseMapper", "Mapper", "MPJBaseMapper", "MySqlMapper", "MPJDeepMapper", "EasyBaseMapper",
            "InsertListMapper", "IdsMapper"}
_SERVICES = {"IService", "ServiceImpl", "MPJBaseService", "MPJBaseServiceImpl", "MPJDeepService"}
_STORES = {"EntityManager", "Session", "StatelessSession", "HibernateTemplate", "MongoTemplate", "MongoOperations",
           "ReactiveMongoTemplate", "ReactiveMongoOperations", "R2dbcEntityTemplate", "JdbcAggregateTemplate",
           "TestEntityManager", "CriteriaBuilder", "CriteriaQuery", "Root", "AbstractQuery", "Subquery",
           "CriteriaUpdate", "CriteriaDelete", "JPAQueryFactory", "JPAQuery", "SQLQueryFactory", "BaseDao",
           "ElasticsearchOperations", "ElasticsearchRestTemplate", "LambdaQueryChainWrapper", "Db"}
_NOT_STORED = {"getEntityClass", "getBaseMapper", "flush", "clear", "getMapperClass", "getSqlStatement", "getClass",
               "hashCode", "equals", "toString", "getSqlSessionFactory", "getById$", "detach", "contains"}
_SQL_RE = re.compile(r"(?:query|execute|update$|batchUpdate|prepare|createNativeQuery|createQuery|createSQLQuery|"
                     r"createSelectionQuery|createMutationQuery|sql$|nativeQuery|addBatch|createNamedQuery|select|"
                     r"insert$|delete$)")
_BUILT = {"FROM": READ, "INNER_JOIN": READ, "LEFT_OUTER_JOIN": READ, "RIGHT_OUTER_JOIN": READ, "JOIN": READ,
          "OUTER_JOIN": READ, "INSERT_INTO": WRITE, "UPDATE": WRITE, "DELETE_FROM": WRITE}
_JOINS_RE = re.compile(r"(?:left|right|inner|full|cross)?_?join$", re.I)
_ENTITIES = {"Entity", "Table", "TableName", "Document"}
_RELATIONS = {"ManyToOne": True, "OneToOne": True, "OneToMany": False, "ManyToMany": False}  # read at once
_LISTED = re.compile(r"(?:selectList|selectBatchIds|selectByIds|selectByMap|list|listByIds|listByMap|findAll|"
                     r"findAllById|saveAll|selectAll|selectByExample|selectJoinList)$")


@dataclass
class Relation:
    name: str
    to: str  # the class
    eager: bool
    cascade: set[str]
    between: str = ""  # the table between the two
    sets: bool = True  # saving this side changes the table between


@dataclass
class Statement:
    """One of a mapper's XML file."""

    path: str
    line: int
    end: int
    name: str
    kind: str
    sql: str = ""
    includes: list[str] = field(default_factory=list)
    results: list[str] = field(default_factory=list)  # names of a resultMap
    selects: list[tuple[int, str]] = field(default_factory=list)  # others it asks for more


def read_settings(text: str, path: str) -> dict[str, str]:
    """The settings of a Spring program, as far as they are plain."""
    found: dict[str, str] = {}
    if path.endswith(".properties"):
        for line in text.splitlines():
            if m := re.match(r"\s*([^#!=:\s]+)\s*[=:]\s*(.*?)\s*$", line):
                found[m[1]] = m[2]
        return found
    above: list[tuple[int, str]] = []
    for line in text.splitlines():
        if line.startswith("---") and found:
            break  # what follows is for one profile
        m = re.match(r"(\s*)([\w.\"'\[\]-]+)\s*:(?:\s+(.*?))?\s*$", line)
        if not m:
            continue
        depth = len(m[1])
        while above and above[-1][0] >= depth:
            above.pop()
        name = m[2].strip("\"'")
        value = re.sub(r"\s+#.*$", "", m[3] or "").strip()
        if value and not value.startswith("#"):
            found[".".join([*(n for _, n in above), name])] = value.strip("\"'")
        else:
            above.append((depth, name))
    return found


def read_mapper(text: str, path: str) -> tuple[str, list[Statement], dict[str, list[tuple[int, str]]]]:
    """The namespace of a mapper's XML, its statements, and by the name of a
    resultMap the statements it asks for with their lines, or with 0 other ones."""
    head = _MAPPER_RE.search(text)
    if not head:
        return "", [], {}
    found: list[Statement] = []
    maps: dict[str, list[tuple[int, str]]] = defaultdict(list)
    now: Statement | None = None
    result = ""
    at, line, seen = head.end(), text.count("\n", 0, head.end()) + 1, head.end()

    def add(piece: str) -> None:
        if now is not None:
            now.sql += piece

    for m in _TOKEN_RE.finditer(text, at):
        add(text[seen:m.start()])
        line += text.count("\n", at, m.start())
        at, seen = m.start(), m.end()
        if m[1] is not None:
            add(m[1])
            continue
        if not m[3]:
            continue
        closing, tag, given = bool(m[2]), m[3], {k: a or b for k, a, b in _ATTRIBUTE_RE.findall(m[4] or "")}
        if closing:
            if tag in _STATEMENTS | {"sql"} and now is not None:
                now.end = line
                now = None
            elif tag == "resultMap":
                result = ""
            elif tag == "selectKey":
                add(" ; ")
            else:
                add(" " + _suffix(tag))
            continue
        if tag in _STATEMENTS | {"sql"} and now is None:
            now = Statement(path, line, line, given.get("id", ""), tag)
            found.append(now)
            now.results = [n.strip() for n in given.get("resultMap", "").split(",") if n.strip()]
            if m[5]:
                now = None
        elif tag == "resultMap":
            result = "" if m[5] else given.get("id", "")
            if given.get("extends"):
                maps[given.get("id", "")].append((0, given["extends"]))
        elif tag in ("association", "collection") and result:
            if given.get("select"):
                maps[result].append((line, given["select"]))
            elif given.get("resultMap"):
                maps[result].append((0, given["resultMap"]))
        elif now is not None:
            if tag == "include":
                now.includes.append(given.get("refid", ""))
                add(f" \x01{given.get('refid', '')}\x01 ")
            elif tag == "selectKey":
                add(" ; ")
            elif tag == "where":
                add(" where ")
            elif tag == "set":
                add(" set ")
            elif tag == "trim":
                add(f" {given.get('prefix', '')} ")
            elif tag == "foreach":
                add(f" {given.get('open', '')} ")
            else:
                add(" ")
    return head[1], found, maps


def _suffix(tag: str) -> str:
    return ") " if tag == "foreach" else ""


class JavaTables:
    def __init__(self, project: JavaProject, settings: dict[str, str]) -> None:
        self.project = project
        self.settings = {p: read_settings(t, p) for p, t in settings.items() if SETTINGS_RE.search(p)}
        self.statements: dict[str, dict[str, Statement]] = defaultdict(dict)
        self.fragments: dict[str, str] = {}
        maps: dict[str, tuple[str, list[tuple[int, str]]]] = {}
        for path, text in sorted(settings.items()):
            if path.endswith(".xml") and not is_test_file(path):
                space, listed, given = read_mapper(text, path)
                for name, asked in given.items():
                    maps.setdefault(f"{space}.{name}", (path, asked))
                for one in listed:
                    if one.kind == "sql":
                        self.fragments[f"{space}.{one.name}"] = one.sql
                    else:  # the same id for another database: the first one counts
                        self.statements[space].setdefault(one.name, one)
        for space, listed in self.statements.items():
            for one in listed.values():
                one.sql = _tidy(self._whole(one.sql, space))
                self._select(one, space, maps)
        self.known: dict[str, Table] = {}
        self.by_class: dict[str, str] = {}
        self.entities: dict[str, str] = {}  # by the name queries use
        self._relations: dict[str, list[Relation]] = {}
        self.typed = self._rows_of_mappers()
        for key in project.types:
            if self._is_entity(key) and not is_test_file(project.paths[key]):
                self.table(key)
                made = project.types[key]
                named = self._given(key, "Entity").get("name")
                name = made["name"].rpartition(".")[2]
                self.entities.setdefault(named if named and HOLE not in named else name, key)
        self.mapped = {project.full[space][0] for space in self.statements if space in project.full}
        project.element_of = self.gives

    # --- tables of classes ---------------------------------------------------------

    @staticmethod
    def _select(one: Statement, space: str, maps: dict[str, tuple[str, list[tuple[int, str]]]]) -> None:
        """The statements that the resultMap of one asks for, also of other files."""
        waiting, known = [(space, name) for name in one.results], set()
        for around, name in waiting:
            full = name if name in maps else f"{around}.{name}"
            if full in known or full not in maps:
                continue
            known.add(full)
            path, listed = maps[full]
            around = full.rpartition(".")[0]
            for line, to in listed:
                if line:  # a line of another file says nothing here
                    one.selects.append((line if path == one.path else 0, to if "." in to else f"{around}.{to}"))
                else:
                    waiting.append((around, to))

    def _whole(self, sql: str, space: str, depth: int = 0) -> str:
        def fragment(m: re.Match) -> str:
            name = m[1] if m[1] in self.fragments else f"{space}.{m[1]}"
            return self._whole(self.fragments.get(name, HOLE), name.rpartition(".")[0], depth + 1) \
                if depth < 8 else HOLE
        return re.sub("\x01([^\x01]*)\x01", fragment, sql)

    def _given(self, key: str, annotation: str) -> dict[str, str]:
        """The texts that an annotation of a class has."""
        project = self.project
        found = project.annotations(project.types[key]["annotations"]).get(annotation, {})
        path = project.paths[key]
        return {name: project.text(path, value, JType(key)) for name, value in found.items()}

    def _is_entity(self, key: str) -> bool:
        made = self.project.types[key]
        return bool(_ENTITIES & self.project.annotations(made["annotations"]).keys()) or key in self.typed

    def _rows_of_mappers(self) -> set[str]:
        """Classes without an annotation, that a mapper names as its rows."""
        found = set()
        for key in self.project.types:
            for above in self.project.external(JType(key)):
                if (row := _row(above)) and row.ours and above.last in _MAPPERS | _SERVICES:
                    found.add(row.name)
        return found

    def _setting(self, name: str, path: str) -> str:
        """Of the module that a file is in, or else of any one."""
        best, value = -1, ""
        for at, found in self.settings.items():
            if name not in found or is_test_file(at) or OF_ONE_PROFILE_RE.search(at.rpartition("/")[2]):
                continue
            shared = next((n for n, (a, b) in enumerate(zip(at.split("/"), path.split("/"))) if a != b), 0)
            if shared > best:
                best, value = shared, found[name]
        return value

    def table(self, key: str) -> str | None:
        """The table of a class whose objects are rows."""
        if key in self.by_class:
            return self.by_class[key]
        project = self.project
        if key not in project.types or not self._is_entity(key):
            return None
        made, path = project.types[key], project.paths[key]
        listed = project.annotations(made["annotations"])
        plus = self._given(key, "TableName")
        given = plus or self._given(key, "Table")
        name = given.get("name") or given.get("value") or ""
        schema = given.get("schema") or ""
        if "Document" in listed:
            document = self._given(key, "Document")
            name = document.get("collection") or document.get("value") or document.get("indexName") or name
        derived = not name
        if not name:
            above = [p.name for p in project.parents(key) if p.ours and "Entity" in project.annotations(
                project.types[p.name]["annotations"])]
            if above and "Entity" in listed and not self._apart(above[0]):
                return self._keep(key, self.table(above[0]))
            short = made["name"].rpartition(".")[2]
            named = self._given(key, "Entity").get("name") or short
            if "Document" in listed:
                name = short[:1].lower() + short[1:]
            elif "Entity" in listed and "PhysicalNamingStrategyStandard" in self._setting(
                    "spring.jpa.hibernate.naming.physical-strategy", path):
                name = named
            else:
                name = _snake(named)
                if "Entity" not in listed:
                    name = self._setting("mybatis-plus.global-config.db-config.table-prefix", path) + name
        elif "Entity" in listed and name != _snake(name) and "PhysicalNamingStrategyStandard" not in self._setting(
                "spring.jpa.hibernate.naming.physical-strategy", path):
            name = _snake(name.replace("`", "").replace('"', ""))
        name = DYNAMIC if HOLE in name else name.replace("`", "").replace('"', "").strip()
        if schema and HOLE not in schema and name != DYNAMIC and "." not in name:
            name = f"{schema}.{name}"
        self._keep(key, name)
        if name not in self.known:
            above = [t for t in project.lineage(JType(key)) if t.ours]
            self.known[name] = Table(
                name, path, made["at"], made["name"].rpartition(".")[2], derived,
                tuple((project.paths[t.name], project.types[t.name]["name"], project.types[t.name]["line"],
                       project.types[t.name]["end"]) for t in above))
        return name

    def _keep(self, key: str, name: str | None) -> str | None:
        if name:
            self.by_class[key] = name
        return name

    def _apart(self, key: str) -> str:
        """How classes below an entity have tables of their own, if so."""
        for owner in self.project.lineage(JType(key)):
            if owner.ours:
                found = self.project.annotations(self.project.types[owner.name]["annotations"])
                if "Inheritance" in found and (how := found["Inheritance"].get("strategy")) is not None:
                    node = self.project.node(self.project.paths[owner.name], how)
                    return node[-1] if node[-1] in ("JOINED", "TABLE_PER_CLASS") else ""
        return ""

    def _family(self, key: str, how: str) -> Iterator[str]:
        """The tables that also have a part of an entity's rows: those above
        for JOINED, and when read those below, whose rows are its rows too."""
        if not (apart := self._apart(key)):
            return
        if apart == "JOINED":
            yield from (t for one in self.project.lineage(JType(key)) if one.ours and (t := self.table(one.name)))
        waiting = [*self.project.below[key]] if how == READ else []
        while waiting:
            waiting += self.project.below[one := waiting.pop()]
            if name := self.table(one):
                yield name

    def relations(self, key: str) -> list[Relation]:
        if key in self._relations:
            return self._relations[key]
        project, found = self.project, []
        for owner in project.lineage(JType(key)):
            if not owner.ours:
                continue
            path = project.paths[owner.name]
            for one in self._properties(owner.name):
                listed = project.annotations(one["annotations"])
                kind = next((k for k in _RELATIONS if k in listed), None)
                if kind is None:
                    continue
                type_ = project.type_of(one["type"], path, project.types[owner.name]["name"], project.bound(owner))
                to = project.element(type_) or type_
                if to is None or not to.ours or not self.table(to.name):
                    continue
                words = {w for v in listed[kind].values() for w in self._words(path, v)}
                eager = _RELATIONS[kind] and "LAZY" not in words or "EAGER" in words
                between = self._between(key, owner, one)
                if "mappedBy" in listed[kind]:  # the other side says which table is between
                    other = project.text(path, listed[kind]["mappedBy"], owner)
                    between = next((self._between(to.name, above, two) for above in project.lineage(to) if above.ours
                                    for two in self._properties(above.name) if two["name"] == other), "")
                found.append(Relation(one["name"], to.name, eager, words & {
                    "ALL", "PERSIST", "MERGE", "REMOVE"}, DYNAMIC if HOLE in between else between, "mappedBy" not in listed[kind]))
        self._relations[key] = found
        return found

    def _between(self, key: str, owner: JType, one: dict) -> str:
        """The table that joins two others for a relation, on the side that sets it."""
        listed = self.project.annotations(one["annotations"])
        if "name" in listed.get("JoinTable", {}):
            return self.project.text(self.project.paths[owner.name], listed["JoinTable"]["name"], owner)
        many = listed.get("ManyToMany", listed.get("OneToMany"))
        if many is None or "mappedBy" in many or listed.keys() & {"JoinColumn", "JoinColumns"}:
            return ""
        return f"{self.table(key)}_{_snake(one['name'])}"

    def _properties(self, key: str) -> list[dict]:
        return [*self.project.fields[key].values(), *self._getters(key)]

    def _getters(self, key: str) -> Iterator[dict]:
        """Properties whose annotations are on the method that reads them."""
        for number in self.project.types[key]["methods"]:
            made = self.project.method(self.project.paths[key], number)
            m = re.fullmatch(r"(?:get|is)([A-Z]\w*)", made["name"])
            if m and made["annotations"] and made["returns"] and not made["params"]:
                yield {"name": m[1] if m[1][:2].isupper() else m[1][0].lower() + m[1][1:],
                       "type": made["returns"], "annotations": made["annotations"]}

    def _words(self, path: str, number: int) -> list[str]:
        kind, *rest = self.project.node(path, number)
        return [rest[1]] if kind == "." else [rest[0]] if kind == "n" else \
            [w for part in rest[0] for w in self._words(path, part)] if kind == "arr" else []

    # --- what a call does --------------------------------------------------------------

    def with_rows(self, key: str, how: str, seen: tuple = (), whole: bool = True) -> Iterator[tuple[str, str]]:
        """The tables a class' rows come from or go to, with those that are
        read or changed along with them."""
        if not (name := self.table(key)) or key in seen or len(seen) > 4:
            return
        yield name, how
        yield from ((other, how) for other in dict.fromkeys(self._family(key, how)) if other != name)
        if not whole:
            return
        for one in self.relations(key):
            if how == READ and one.eager:
                if one.between:
                    yield one.between, READ
                yield from self.with_rows(one.to, READ, (*seen, key))
            elif how == WRITE and one.between and one.sets:
                yield one.between, MENTION
            if how == WRITE and one.cascade:
                yield from ((t, MENTION) for t, _ in self.with_rows(one.to, WRITE, (*seen, key)))

    def row_of(self, on: JType | None) -> tuple[str, JType] | None:
        """The class of the rows that a repository, a mapper or a service of
        MyBatis-Plus is about, with the class outside the project that makes it one."""
        for above in self.project.external(on):
            if (row := _row(above)) and row.ours and self.table(row.name):
                return row.name, above
        return None

    def ready_made(self, on: JType | None, name: str) -> Iterator[tuple[str, str]]:
        """A method that a repository or mapper has without writing it."""
        if (found := self.row_of(on)) and name not in _NOT_STORED and (how := operation(name)):
            jpa = found[1].last.endswith("Repository")
            if on.ours and self.project.types[on.name]["kind"] != "interface" and self.project.property(on, name):
                return
            yield from self.with_rows(found[0], how, whole=jpa and not name.startswith(("count", "exists")))
            if jpa and name.startswith("save"):
                yield from ((table, MENTION) for table in self._numbered_by(found[0]))

    def _numbered_by(self, key: str) -> Iterator[str]:
        """The table that JPA takes the number of a new row from."""
        for owner in self.project.lineage(JType(key)):
            for one in self._properties(owner.name) if owner.ours else ():
                given = self.project.annotations(one["annotations"]).get("TableGenerator", {})
                if "table" in given:
                    name = self.project.text(self.project.paths[owner.name], given["table"], owner)
                    if name and HOLE not in name:
                        yield _snake(name)

    def gives(self, on: JType, name: str) -> JType | None:
        """What such a method returns."""
        if (found := self.row_of(on)) is None or name in _NOT_STORED:
            return None
        row = JType(found[0])
        how = operation(name)
        if _LISTED.match(name):
            return JType("List", (row,))
        if name in ("findById", "findOne", "getOptById", "getOneOpt") and found[1].last.endswith("Repository"):
            return JType("Optional", (row,))
        if name.endswith("Page") or name in ("page", "selectPage"):
            return JType("Page", (row,))
        if re.match(r"(?:lambda|kt)?(?:[qQ]uery|[uU]pdate)(?:Chain)?$", name) and found[1].last in _SERVICES:
            return JType("LambdaQueryChainWrapper", (row,))
        return row if how == READ and not name.startswith(("count", "exist", "selectCount", "selectMaps", "selectObjs")) \
            or name in ("save", "saveAndFlush") and found[1].last.endswith("Repository") else None

    def declared(self, key: str, path: str, number: int) -> tuple[list[tuple[str, str]], list[tuple[int, str]]] | None:
        """What a method of an interface without a body does with tables, and
        its SQL; None if nothing tells."""
        project, method = self.project, self.project.method(path, number)
        listed = project.annotations(method["annotations"])
        on = JType(key)
        lines = {a[0].rpartition(".")[2]: a[2] for a in method["annotations"]}
        uses: list[tuple[str, str]] = []
        sql: list[tuple[int, str]] = []
        for kind in ("Select", "Insert", "Update", "Delete", "Query", "NativeQuery"):
            given = listed.get(kind)
            if given is None or (value := given.get("value", given.get("statement", given.get("sql")))) is None:
                continue
            text = " ".join(project.texts(path, value, on)).strip()
            native = kind not in ("Query",) or "nativeQuery" in given and project.node(
                path, given["nativeQuery"])[2:] == ["true"] or not self.entities
            if kind == "Query" and text.lstrip().startswith("{"):  # of MongoDB
                continue
            text = plain(text) if native or text.startswith("<script>") else text
            sql.append((lines[kind], text))
            found = tables_in(text) if native else self.of_query(text)
            uses += found
            if not found:
                uses += [(t, h) for t, h in self.with_rows(row[0], WRITE if "Modifying" in listed else READ, whole=False)] \
                    if (row := self.row_of(on)) and HOLE in text else []
        if sql:
            return uses, sql
        if any(k.endswith("Provider") for k in listed):
            return uses, sql
        if (row := self.row_of(on)) and row[1].last.endswith("Repository"):
            name = method["name"]
            how = WRITE if re.match(r"(?:delete|remove|save|insert|update)", name) or "Modifying" in listed else READ
            return list(self.with_rows(row[0], how, whole=not re.match(r"count|exists", name))), []
        return None

    def of_query(self, text: str) -> list[tuple[str, str]]:
        """The tables of a query that names classes (JPQL, HQL)."""
        text = re.sub(r"\bfetch\b", " ", text, flags=re.I)
        names: dict[str, str] = {}
        for m in re.finditer(r"\b(?:from|join|update|into|,)\s+([\w.]+)(?:\s+(?:as\s+)?(\w+))?", text, re.I):
            key = self.entities.get(m[1].rpartition(".")[2]) or self._along(m[1], names)
            if key and m[2]:
                names[m[2]] = key
        found: dict[tuple[str, str], None] = {}
        for name, how in tables_in(text):
            key = self._along(name, names) if "." in name and name.partition(".")[0] in names else \
                self.entities.get(name.rpartition(".")[2])
            if key:
                found.update(dict.fromkeys(self.with_rows(key, how, whole=False)))
                if "." in name and (one := self._relation(name, names)) and one.between:
                    found[one.between, READ] = None
            elif name == DYNAMIC:
                found[DYNAMIC, how] = None
        # Whole objects come with what is always read along with them.
        if m := re.match(r"\s*(?:select\s+(?:distinct\s+)?(.*?)\s+)?from\s+[\w.]+(?:\s+(?:as\s+)?(\w+))?", text, re.I | re.S):
            chosen = m[1].split(",") if m[1] else [m[2] or ""]
            for one in (re.sub(r"\s+as\s+\w+$", "", c.strip(), flags=re.I) for c in chosen):
                if key := names.get(one) or self._along(one, names):
                    found.update(dict.fromkeys(self.with_rows(key, READ)))
        # a.b.c reads what b leads to.
        for m in re.finditer(r"\b(\w+)((?:\.\w+){2,})", text):
            parts, key = m[2][1:].split("."), names.get(m[1])
            for part in parts[:-1]:
                one = next((r for r in self.relations(key) if r.name == part), None) if key else None
                key = one.to if one else None
                if key and (table := self.table(key)) and parts[-1] != "id":
                    found[table, READ] = None
        return list(found)

    def _relation(self, name: str, names: dict[str, str]) -> Relation | None:
        first, _, rest = name.partition(".")
        key, found = names.get(first), None
        for part in rest.split(".") if rest else ():
            found = next((r for r in self.relations(key) if r.name == part), None) if key else None
            key = found.to if found else None
        return found

    def _along(self, name: str, names: dict[str, str]) -> str | None:
        found = self._relation(name, names)
        return found.to if found else None

    def handed(self, path: str, number: int, inner: JType | None, name: str, args: list[int], on: JType,
               adds: dict) -> tuple[list[tuple[str, str]], list[str]]:
        """A call on something outside the project that is given SQL, a class
        or an object of one: the tables, and the SQL."""
        project = self.project
        uses: list[tuple[str, str]] = []
        texts: list[str] = []
        if args and _SQL_RE.match(name):
            for text in project.texts(path, args[0], on, 0, adds):
                jpql = name in ("createQuery", "createSelectionQuery", "createMutationQuery")
                if jpql and re.match(r"\s*(?:from|select|update|delete|insert)\b", text, re.I):
                    if found := self.of_query(text):
                        texts.append(text)
                        uses += found
                elif looks_like_sql(text):
                    texts.append(text)
                    uses += tables_in(text)
        if texts:
            return uses, texts
        if name in _BUILT and args:  # new SQL() {{ FROM("orders"); }}
            for text in project.texts(path, args[0], on, 0, adds):
                uses += [(t, _BUILT[name]) for t, _ in tables_in(f"select 1 from {text}")]
            return uses, []
        last = inner.last if inner is not None and not inner.ours else ""
        if last and (made := _row(inner)) and made.ours:  # JpaRepository<E, K> in a class for every E
            if uses := list(self.ready_made(inner, name)):
                return uses, []
        types = project.args(path, args, on)
        rows = []
        for at, type_ in enumerate(types):
            if type_ is None:
                rows += [k for k in [self._q_class(path, args[at])] if k]
                continue
            row = type_.args[0] if type_.name == "Class" and type_.args else project.element(type_) \
                if not type_.ours else type_
            if row is not None and row.ours and self.table(row.name):
                rows.append(row.name)
        if last.endswith("Wrapper") and not _JOINS_RE.search(name) and "Chain" not in last:
            return uses, []
        if last == "LambdaQueryChainWrapper" and inner.args and inner.args[0] and inner.args[0].ours and (
                how := operation(name)) == WRITE:
            return list(self.with_rows(inner.args[0].name, how, whole=False)), []
        if _JOINS_RE.search(name):
            return [u for r in rows[:1] for u in self.with_rows(r, READ, whole=False)], []
        if last in _STORES or name in ("selectFrom", "from"):
            how = READ if name in ("selectFrom", "from", "createQuery") else operation(name) or MENTION
            if name in ("refresh", "load", "getReference"):
                how = READ
            if name in ("select", "where", "and", "or", "equal", "orderBy", "groupBy", "having", "get", "on") \
                    and last not in ("EntityManager", "Session", "StatelessSession"):
                return uses, []
            if name not in _NOT_STORED:
                uses += [u for r in dict.fromkeys(rows) for u in self.with_rows(r, how, whole=last in (
                    "EntityManager", "Session", "HibernateTemplate"))]
        return uses, []

    def _q_class(self, path: str, number: int) -> str | None:
        """QUser.user, which QueryDSL writes for the entity User."""
        dotted = self.project.dotted(path, number)
        owner = dotted.rpartition(".")[0].rpartition(".")[2] if "." in dotted else \
            self.project.statics[path].get(dotted, "").rpartition(".")[2]
        return self.entities.get(owner[1:]) if owner[:1] == "Q" else None


def operation(name: str) -> str | None:
    """Whether a method reads or writes, by what it is called."""
    return WRITE if _WRITES_RE.match(name) else READ if _READS_RE.match(name) else None


def _row(above: JType) -> JType | None:
    if not above.args:
        return None
    if above.last in _MAPPERS or above.last.endswith("Repository") or above.last in (
            "JpaSpecificationExecutor", "QuerydslPredicateExecutor", "Model"):
        if above.last == "CrudRepository" and len(above.args) > 1 and above.args[0] and above.args[1] \
                and "Mapper" in above.args[0].name.rpartition(".")[2]:
            return above.args[1]  # of MyBatis-Plus
        return above.args[0]
    return above.args[-1] if above.last in _SERVICES else None


def plain(text: str) -> str:
    """The SQL of a statement in code, without the tags of a <script>."""
    text = text.strip()
    return _tidy(re.sub(r"</?\w[^>]*>", " ", text) if text.startswith("<script>") else text)


def _tidy(sql: str) -> str:
    """SQL of MyBatis with what is put in at run time."""
    for name, sign in (("lt", "<"), ("gt", ">"), ("quot", '"'), ("apos", "'"), ("amp", "&")):
        sql = sql.replace(f"&{name};", sign)
    sql = re.sub(r"\$\{[^}]*\}", HOLE, re.sub(r"#\{[^}]*\}", "?", sql))
    return "\n".join(line.strip() for line in sql.splitlines() if line.strip())
