"""Extract symbols and source ranges from optional Tree-sitter grammars."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import import_module

from .javaread import JAVA_METHODS, JAVA_TYPES


EXTENSIONS = {
    "javascript": (".js", ".jsx", ".mjs", ".cjs"),
    "typescript": (".ts", ".tsx", ".mts", ".cts", ".vue"),
    "bash": (".sh", ".bash"),
    "sql": (".sql",),
    "java": (".java",),
}
MODULE = "<module>"
SCRIPTS = ("javascript", "typescript")  # read by the same rules


class OptionalLanguageError(RuntimeError):
    """The requested Tree-sitter parser could not be loaded."""


@lru_cache(maxsize=None)
def load_language(name: str, dialect: str = ""):
    if name not in EXTENSIONS:
        raise ValueError(f"Unknown optional language: {name}")
    try:
        from tree_sitter import Language

        grammar = import_module(f"tree_sitter_{name}")
        # The one for .tsx takes a type in front, <T>value, for an element.
        return Language(grammar.language() if name != "typescript"
                        else grammar.language_tsx() if dialect == "tsx" else grammar.language_typescript())
    except (ImportError, ValueError) as exc:
        extensions = ", ".join(EXTENSIONS[name])
        raise OptionalLanguageError(
            f"Could not load the {name} parser for {extensions} files. "
            f"Indexing stopped. These files will be skipped if you rerun without --language {name}. "
            "Install the optional parsers with "
            "'python -m pip install -r requirements-treesitter.txt'."
        ) from exc


@dataclass
class SqlTable:
    type: str  # table or view
    columns: list[dict[str, str]]  # name, definition as written
    constraints: str  # table constraints as written
    complete: bool  # whether the columns could all be read

    def signature(self, qualname: str) -> str | None:
        columns = ", ".join(column["name"] for column in self.columns)
        return f"{qualname}({columns})" if self.complete else None


@dataclass
class ParsedCode:
    ranges: dict[str, tuple[int, int]] = field(default_factory=dict)
    calls: dict[str, list[tuple[str, int]]] = field(default_factory=dict)
    imports: list[str] = field(default_factory=list)
    # Every occurrence, for the atom index: the mappings above keep one
    # range per name and only calls whose target can be read.
    # (qualified name, syntax node type, first line, last line)
    definitions: list[tuple[str, str, int, int]] = field(default_factory=list)
    # (index of the enclosing definition, called name, line)
    call_sites: list[tuple[int | None, str | None, int]] = field(default_factory=list)
    import_sites: list[tuple[str, None, int]] = field(default_factory=list)
    # index into definitions -> the SQL table or view created there
    tables: dict[int, "SqlTable"] = field(default_factory=dict)
    # Of JavaScript, TypeScript and Java: the syntax tree's root, and the index of
    # the definition each defining node made, by the node's id.
    root: object = None
    defined: dict[int, int] = field(default_factory=dict)
    has_error: bool = False  # part of the text did not match the grammar


def _text(node, source: bytes) -> str:
    if node is None:
        return ""
    return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _lines(node) -> tuple[int, int]:
    start = node.start_point.row + 1
    end = node.end_point.row + int(node.end_point.column > 0)
    return start, max(start, end)


_JS_DEFINITIONS = {
    "class_declaration": "class", "abstract_class_declaration": "class", "class": "class",
    "function_declaration": "function", "generator_function_declaration": "function",
    "method_definition": "method", "interface_declaration": "interface",
    "type_alias_declaration": "type", "enum_declaration": "enum",
}
JS_FUNCTIONS = {"arrow_function", "function_expression", "generator_function"}
_JS_FIELDS = {"public_field_definition", "field_definition"}
_JS_WRAPPERS = {"parenthesized_expression", "as_expression", "satisfies_expression",
                "non_null_expression", "type_assertion"}


def js_bare(node):
    """An expression without the brackets and types around it."""
    while node is not None and node.type in _JS_WRAPPERS:
        named = [c for c in node.named_children if c.type != "comment"]
        node = (named[-1] if node.type == "type_assertion" else named[0]) if named else None
    return node


def js_key(node) -> str:
    """The name of a property, unless it is computed."""
    if node is None or node.type not in (
            "property_identifier", "private_property_identifier", "number", "string",
            "shorthand_property_identifier", "shorthand_property_identifier_pattern", "identifier"):
        return ""
    return node.text.decode("utf-8", "replace").strip("\"'")


def _js_is_import(node) -> bool:
    """``require("x")`` or ``await import("x")``."""
    if node.type == "await_expression" and node.named_child_count:
        node = node.named_child(0)
    function = node.child_by_field_name("function") if node.type == "call_expression" else None
    return function is not None and function.text in (b"require", b"import")


def js_definition(node, source: bytes) -> tuple[str, str]:
    """Name and type of what a node defines, ("", "") for nothing."""
    kind = node.type
    if kind in _JS_DEFINITIONS:
        if name := node.child_by_field_name("name"):
            key = js_key(name) or (
                _text(name, source) if name.type == "type_identifier" else "")
            return (key, _JS_DEFINITIONS[kind]) if key else ("", "")
        return "", ""
    if kind == "variable_declarator":
        name, value = node.child_by_field_name("name"), js_bare(node.child_by_field_name("value"))
        if value is None or name.type != "identifier":
            return "", ""
        if value.type in JS_FUNCTIONS or value.type == "class":
            return _text(name, source), "class" if value.type == "class" else "function"
        home = node.parent.parent
        if home is not None and home.type == "export_statement":
            home = home.parent
        if home is not None and home.type == "program" and not _js_is_import(value):
            return _text(name, source), "constant"
    elif kind == "pair" or kind in _JS_FIELDS:
        value = js_bare(node.child_by_field_name("value"))
        if value is not None and value.type in JS_FUNCTIONS:
            name = node.child_by_field_name("key") or node.child_by_field_name("name") \
                or node.child_by_field_name("property")
            if key := js_key(name):
                return key, "function" if kind == "pair" else "method"
    elif kind == "assignment_expression":
        left, value = node.child_by_field_name("left"), js_bare(node.child_by_field_name("right"))
        if left.type == "member_expression" and value is not None and (
                value.type in JS_FUNCTIONS or value.type == "class"):
            name = _text(left, source).replace(".prototype.", ".")
            name = re.sub(r"^(?:(?:module\.)?exports|window|globalThis|self)\.", "", name)
            if name == "module.exports":
                name = "default"
            if re.fullmatch(r"(?:this\.)?[\w$]+(?:\.[\w$]+)?", name):
                return name.removeprefix("this."), "class" if value.type == "class" else "function"
    elif kind == "export_statement":
        value = js_bare(node.child_by_field_name("value"))
        if value is not None and value.type not in ("identifier", "member_expression"):
            named = value.child_by_field_name("name")
            return _text(named, source) if named is not None and value.type in (
                "class", *JS_FUNCTIONS) else "default", \
                "function" if value.type in JS_FUNCTIONS else \
                "class" if value.type == "class" else "constant"
    return "", ""


def js_decorators(node) -> list:
    """The decorators of a class or a member of one, which may stand
    before ``export`` or, of a method, before the method itself."""
    found = [c for c in node.children if c.type == "decorator"]
    if node.parent is not None and node.parent.type == "export_statement":
        found = [c for c in node.parent.children if c.type == "decorator"] + found
    before = node.prev_sibling if node.type == "method_definition" else None
    while before is not None and before.type in ("decorator", "comment"):
        found = ([before] if before.type == "decorator" else []) + found
        before = before.prev_sibling
    return found


def _js_definition(node, source: bytes) -> str:
    # A class that is a value goes by what it is given to.
    if node.type == "class":
        return ""
    return js_definition(node, source)[0]


def _js_action(node, source: bytes) -> tuple[str, str]:
    if node.type in {"import_statement", "export_statement"}:
        return "", _text(node.child_by_field_name("source"), source)[1:-1]
    field = {"call_expression": "function", "new_expression": "constructor"}.get(node.type)
    if field is None:
        return "", ""
    target = node.child_by_field_name(field)
    if target and target.type == "member_expression":
        target = target.child_by_field_name("property")
    if target is None or target.type not in {"identifier", "property_identifier", "import"}:
        return "", ""
    name = _text(target, source)
    if name in {"require", "import"}:
        arguments = node.child_by_field_name("arguments")
        argument = arguments.named_child(0) if arguments and arguments.named_child_count else None
        if argument and argument.type == "string":
            return "", _text(argument, source)[1:-1]
    return name, ""


def _bash_definition(node, source: bytes) -> str:
    if node.type == "function_definition":
        return _text(node.child_by_field_name("name"), source)
    return ""


def _bash_word(node, source: bytes) -> str:
    if node is None:
        return ""
    if node.type == "word":
        return _text(node, source)
    if node.type == "raw_string" or (
        node.type == "string"
        and all(child.type == "string_content" for child in node.named_children)
    ):
        return _text(node, source)[1:-1]
    return ""


def _bash_action(node, source: bytes) -> tuple[str, str]:
    if node.type != "command":
        return "", ""
    command = node.child_by_field_name("name")
    name = _bash_word(command.named_child(0) if command else None, source)
    if name in {"source", "."}:
        return "", _bash_word(node.child_by_field_name("argument"), source)
    return name, ""


_SQL_DEFINITIONS = {"create_table", "create_view", "create_materialized_view",
                    "create_function", "create_procedure"}


def normalize_sql_identifier(text: str) -> str:
    """Fold unquoted SQL names while preserving quoted identifier case."""
    if len(text) > 1:
        closing = {'"': '"', "`": "`", "[": "]"}.get(text[0])
        if closing is not None and text[-1] == closing:
            return text[1:-1].replace(closing * 2, closing)
    return text.lower()


def _sql_object(node, source: bytes) -> str:
    return ".".join(
        normalize_sql_identifier(_text(child, source))
        for field in ("schema", "name")
        if (child := node.child_by_field_name(field)) is not None
    )


def _sql_definition(node, source: bytes) -> str:
    if node.type != "statement" or node.parent.type != "program":
        return ""
    for statement in node.named_children:
        if statement.type in _SQL_DEFINITIONS:
            for child in statement.named_children:
                if child.type == "object_reference":
                    return _sql_object(child, source)
    point = node.start_point
    return f"statement_{point.row + 1}_{point.column + 1}"


_SQL_TABLES = {"create_table": "table", "create_view": "view",
               "create_materialized_view": "view"}


def _sql_table(statement, source: bytes) -> SqlTable | None:
    created = next((c for c in statement.named_children if c.type in _SQL_TABLES), None)
    if created is None:
        return None

    def written(node, start: int | None = None) -> str:
        raw = source[node.start_byte if start is None else start:node.end_byte]
        return raw.decode("utf-8", errors="replace").strip()

    columns, constraints = [], ""
    body = next((c for c in created.named_children if c.type == "column_definitions"), None)
    for child in body.named_children if body else ():
        if child.type == "column_definition":
            name = child.child_by_field_name("name") or child.named_child(0)
            columns.append({"name": normalize_sql_identifier(_text(name, source)),
                            "definition": written(child, name.end_byte)})
        elif child.type == "constraints":
            constraints = written(child).lstrip(", \t\r\n")
    return SqlTable(_SQL_TABLES[created.type], columns, constraints,
                    bool(columns) and not statement.has_error)


def _sql_action(node, source: bytes) -> tuple[str, str]:
    if node.type == "invocation":
        target = node.named_child(0)
        if target and target.type == "object_reference":
            return _sql_object(target, source).rsplit(".", 1)[-1], ""
    return "", ""


def _java_definition(node, source: bytes) -> str:
    if node.type in JAVA_TYPES or node.type in JAVA_METHODS:
        return _text(node.child_by_field_name("name"), source)
    return ""


def _java_action(node, source: bytes) -> tuple[str, str]:
    if node.type == "import_declaration":
        return "", _text(node, source).removeprefix("import").strip().rstrip(";").removeprefix("static ").strip()
    if node.type == "method_invocation":
        return _text(node.child_by_field_name("name"), source), ""
    if node.type == "object_creation_expression":
        made = node.child_by_field_name("type")
        return re.sub(r"<.*", "", _text(made, source), flags=re.S).rpartition(".")[2], ""
    return "", ""


_VISITORS = {
    "java": (_java_definition, _java_action),
    "javascript": (_js_definition, _js_action),
    "typescript": (_js_definition, _js_action),
    "bash": (_bash_definition, _bash_action),
    "sql": (_sql_definition, _sql_action),
}


_CALL_NODES = {"call_expression", "new_expression", "command", "invocation", "method_invocation",
               "object_creation_expression"}


_VUE_SCRIPT_RE = re.compile(r"^<script\b([^>]*)>(.*?)</script\s*>", re.S | re.M)


def vue_scripts(text: str) -> tuple[str, str]:
    """The scripts of a Vue component where they stand, all else blank,
    and the dialect they are written in."""
    kept, at, dialect = [], 0, "tsx"
    for match in _VUE_SCRIPT_RE.finditer(text):
        kept += [re.sub(r"[^\r\n]", " ", text[at:match.start(2)]), match[2]]
        at = match.end(2)
        if re.search(r"""\blang=["']ts["']""", match[1]):
            dialect = "ts"
    return "".join([*kept, re.sub(r"[^\r\n]", " ", text[at:])]), dialect


def _call_line(node, language: str) -> int:
    """Where the name called stands; a chain may start lines above it."""
    called = node.child_by_field_name("function") if language in SCRIPTS else \
        node.child_by_field_name("name") if node.type == "method_invocation" else None
    return (node.start_point if called is None else called.end_point).row + 1


def parse_code(text: str, language: str, path: str = "") -> ParsedCode:
    """Walk recovered syntax nodes without executing or sourcing any file."""
    dialect = "tsx" if path.endswith(".tsx") else ""
    if path.endswith(".vue"):
        text, dialect = vue_scripts(text)
    grammar = load_language(language, dialect)
    from tree_sitter import Parser

    source = text.encode("utf-8")
    root = Parser(grammar).parse(source).root_node
    definition, action = _VISITORS[language]
    result = ParsedCode(has_error=root.has_error)
    is_script = language in SCRIPTS
    has_tree = is_script or language == "java"
    if has_tree:
        result.root = root
    # The scope is the definition around; the prefix names the objects
    # in it as well.
    work = [(root, MODULE, "", None)]
    while work:
        node, scope, prefix, owner = work.pop()
        if name := definition(node, source):
            scope = prefix = f"{prefix}.{name}" if prefix else name
            start, end = _lines(node)
            if is_script and (marks := js_decorators(node)):
                start = min(start, marks[0].start_point.row + 1)
            result.ranges[scope] = start, end
            value = node.child_by_field_name("value")
            owner = len(result.definitions)
            result.definitions.append(
                (scope, js_definition(node, source)[1] if is_script
                 else (JAVA_TYPES | JAVA_METHODS)[node.type] if language == "java"
                 else value.type if value else node.type, start, end))
            if has_tree:
                result.defined[node.id] = owner
            if language == "sql" and (table := _sql_table(node, source)):
                result.tables[owner] = table
        elif is_script and node.type == "pair" and prefix:
            value = js_bare(node.child_by_field_name("value"))
            if value is not None and value.type == "object" and (
                    key := js_key(node.child_by_field_name("key"))):
                prefix = f"{prefix}.{key}"
        callee, imported = action(node, source)
        line = _call_line(node, language)
        if callee:
            result.calls.setdefault(scope, []).append((callee, line))
        if imported:
            result.imports.append(imported)
            result.import_sites.append((imported, None, node.start_point.row + 1))
        elif node.type in _CALL_NODES:
            result.call_sites.append((owner, callee or None, line))
        work.extend((child, scope, prefix, owner) for child in reversed(node.named_children))

    if root.named_child_count and (not result.ranges or MODULE in result.calls):
        result.ranges[MODULE] = _lines(root)
    return result
