"""Extract symbols and source ranges from optional Tree-sitter grammars."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from importlib import import_module


EXTENSIONS = {
    "javascript": (".js", ".mjs", ".cjs"),
    "bash": (".sh", ".bash"),
    "sql": (".sql",),
}
MODULE = "<module>"


class OptionalLanguageError(RuntimeError):
    """The requested Tree-sitter parser could not be loaded."""


@lru_cache(maxsize=len(EXTENSIONS))
def load_language(name: str):
    if name not in EXTENSIONS:
        raise ValueError(f"Unknown optional language: {name}")
    try:
        from tree_sitter import Language

        grammar = import_module(f"tree_sitter_{name}")
        return Language(grammar.language())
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
    "class_declaration", "function_declaration", "generator_function_declaration",
    "method_definition",
}
_JS_FUNCTION_VALUES = {"arrow_function", "function_expression", "generator_function", "class"}


def _js_definition(node, source: bytes) -> str:
    if node.type == "variable_declarator":
        value = node.child_by_field_name("value")
        name = node.child_by_field_name("name")
        if value and value.type in _JS_FUNCTION_VALUES and name and name.type == "identifier":
            return _text(name, source)
    if node.type in _JS_DEFINITIONS:
        return _text(node.child_by_field_name("name"), source)
    return ""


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
        argument = arguments.named_child(0) if arguments else None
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


_VISITORS = {
    "javascript": (_js_definition, _js_action),
    "bash": (_bash_definition, _bash_action),
    "sql": (_sql_definition, _sql_action),
}


_CALL_NODES = {"call_expression", "new_expression", "command", "invocation"}


def parse_code(text: str, language: str) -> ParsedCode:
    """Walk recovered syntax nodes without executing or sourcing any file."""
    grammar = load_language(language)
    from tree_sitter import Parser

    source = text.encode("utf-8")
    root = Parser(grammar).parse(source).root_node
    definition, action = _VISITORS[language]
    result = ParsedCode(has_error=root.has_error)
    work = [(root, MODULE, None)]
    while work:
        node, scope, owner = work.pop()
        if name := definition(node, source):
            scope = name if scope == MODULE else f"{scope}.{name}"
            result.ranges[scope] = _lines(node)
            value = node.child_by_field_name("value")
            owner = len(result.definitions)
            result.definitions.append(
                (scope, value.type if value else node.type, *_lines(node)))
            if language == "sql" and (table := _sql_table(node, source)):
                result.tables[owner] = table
        callee, imported = action(node, source)
        if callee:
            result.calls.setdefault(scope, []).append((callee, node.start_point.row + 1))
        if imported:
            result.imports.append(imported)
            result.import_sites.append((imported, None, node.start_point.row + 1))
        elif node.type in _CALL_NODES:
            result.call_sites.append((owner, callee or None, node.start_point.row + 1))
        work.extend((child, scope, owner) for child in reversed(node.named_children))

    if root.named_child_count and (not result.ranges or MODULE in result.calls):
        result.ranges[MODULE] = _lines(root)
    return result
