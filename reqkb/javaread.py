"""What one Java file declares, and the expressions the call chains need.

Reading stays within the file: names are kept as written, and javaproject.py
finds out what they mean. Everything is plain lists and dicts, so that a
snapshot can keep it (records.py). An expression is a list with its kind
first, and is referred to by its place in ``nodes``:

    ["l", local] ["n", name] [".", object, name] ["s", text] ["k", type]
    ["c", object or None, name, arguments, line, type arguments]
    ["new", type, arguments, line] ["ref", object or type, name, line]
    ["lam", locals, results] ["cls", type] ["cast", type, value]
    ["+", parts] ["?", choices] ["arr", parts] ["i", array]
    ["this", outer class or ""] ["super", ""] ["x"]

A type is [name, arguments, dimensions].
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Settings of one environment, such as application-dev.yml, are not taken for all.
OF_ONE_PROFILE_RE = re.compile(r"-[\w-]+\.(?:ya?ml|properties)$")
SETTINGS_RE = re.compile(r"(?:^|/)(?:application|bootstrap)[\w-]*\.(?:ya?ml|properties)$")
JAVA_TYPES = {
    "class_declaration": "class", "interface_declaration": "interface", "enum_declaration": "enum",
    "record_declaration": "record", "annotation_type_declaration": "annotation"}
JAVA_METHODS = {"method_declaration": "method", "constructor_declaration": "constructor",
                "compact_constructor_declaration": "constructor"}
_SCOPES = {"block", "for_statement", "constructor_body", "switch_block_statement_group", "switch_rule",
           "catch_clause", "class_body"}
_NUMBERS = {"decimal_integer_literal": "int", "hex_integer_literal": "int", "octal_integer_literal": "int",
            "binary_integer_literal": "int", "decimal_floating_point_literal": "double",
            "hex_floating_point_literal": "double", "true": "boolean", "false": "boolean",
            "character_literal": "char"}
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "s": " ", "0": "\0"}


@dataclass
class JavaModule:
    package: str = ""
    imports: list = field(default_factory=list)  # [name, is static, is all of it]
    types: list = field(default_factory=list)
    methods: list = field(default_factory=list)
    nodes: list = field(default_factory=list)
    # [type or None, how it is given, by what]; how: "e" expression, "each" of
    # one, "p" parameter, "lp" [call, argument, position] of a lambda, "x"
    locals: list = field(default_factory=list)
    java: bool = True  # tells it from others in what is kept


def _text(node) -> str:
    return node.text.decode("utf-8", "replace") if node is not None else ""


def _line(node) -> int:
    return node.start_point.row + 1


def _named(node) -> list:
    return [c for c in node.named_children if c.type not in ("line_comment", "block_comment")]


def java_string(node) -> str:
    raw = _text(node)
    if raw.startswith('"""'):
        lines = raw[3:-3].split("\n")[1:]
        margins = [len(line) - len(line.lstrip()) for line in lines if line.strip()]
        raw = "\n".join(line[min(margins, default=0):] for line in lines)
    else:
        raw = raw[1:-1]
    out, at = [], 0
    while at < len(raw):
        char = raw[at]
        if char == "\\" and at + 1 < len(raw):
            at += 1
            char = "" if raw[at] == "\n" else _ESCAPES.get(raw[at], raw[at])
        out.append(char)
        at += 1
    return "".join(out)


def read_java(root, defined: dict[int, int]) -> JavaModule:
    """``defined`` has the definition that a node of the tree makes."""
    return _Reader(defined).read(root)


class _Reader:
    def __init__(self, defined: dict[int, int]) -> None:
        self.module, self.defined = JavaModule(), defined
        self.scopes: list[dict[str, int]] = []
        self.method: dict | None = None
        self.returns: list[list[int]] = []

    def read(self, root) -> JavaModule:
        for node in _named(root):
            if node.type == "package_declaration":
                self.module.package = _text(_named(node)[-1])
            elif node.type == "import_declaration":
                words = {c.type for c in node.children}
                self.module.imports.append([_text(next(
                    (c for c in _named(node) if c.type in ("scoped_identifier", "identifier")), None)),
                    "static" in words, "asterisk" in words])
            elif node.type in JAVA_TYPES:
                self._type(node, "")
        return self.module

    # --- declarations -----------------------------------------------------------

    def _type(self, node, around: str) -> None:
        name = _text(node.child_by_field_name("name"))
        qualname = f"{around}.{name}" if around else name
        mods, annotations = self._modifiers(node)
        made = {"name": qualname, "kind": JAVA_TYPES[node.type], "around": around, "line": _line(node),
                "at": _line(node.child_by_field_name("name") or node),
                "end": node.end_point.row + 1, "mods": mods, "annotations": annotations,
                "params": self._type_params(node), "extends": [], "implements": [], "fields": [],
                "methods": [], "def": self.defined.get(node.id), "nodes": [len(self.module.nodes), 0],
                # What runs for each new object before its constructor, as a method, and what runs once.
                "start": None, "static": []}
        first = {"name": "<fields>", "line": 0, "at": 0, "end": 0, "mods": [], "annotations": [], "types": [],
                 "params": [], "returns": None, "body": True, "uses": [], "adds": {}, "results": [], "def": None}
        self.module.types.append(made)
        for child in _named(node):
            if child.type == "superclass":
                made["extends"] = [self._type_of(_named(child)[0])]
            elif child.type in ("super_interfaces", "extends_interfaces"):
                listed = [t for c in _named(child) for t in (_named(c) if c.type == "type_list" else [c])]
                made["extends" if child.type == "extends_interfaces" else "implements"] = [
                    self._type_of(t) for t in listed]
            elif child.type == "formal_parameters" and node.type == "record_declaration":
                for param in _named(child):
                    if param.type == "formal_parameter":
                        made["fields"].append(self._field(
                            _text(param.child_by_field_name("name")), self._type_of(
                                param.child_by_field_name("type")), self._modifiers(param), None, param))
        body = node.child_by_field_name("body")
        members = _named(body) if body is not None else []
        for child in list(members):
            if child.type == "enum_body_declarations":
                members += _named(child)
        for child in members:
            if child.type in JAVA_TYPES:
                self._type(child, qualname)
            elif child.type in JAVA_METHODS:
                made["methods"].append(self._method(child, name, node))
            elif child.type in ("field_declaration", "constant_declaration"):
                kept = self._modifiers(child)
                for part in child.children_by_field_name("declarator"):
                    self._begin(None)
                    value = part.child_by_field_name("value")
                    number = self._expr(value) if value is not None else None
                    self._starts(made, first, child, "static" in kept[0] or made["kind"] in ("interface", "annotation"))
                    made["fields"].append(self._field(
                        _text(part.child_by_field_name("name")),
                        self._type_of(child.child_by_field_name("type")), kept, number, part))
            elif child.type in ("block", "static_initializer"):
                self._begin(None)
                self._walk(child)
                self._starts(made, first, child, child.type != "block")
            elif child.type == "annotation_type_element_declaration":
                made["fields"].append(self._field(
                    _text(child.child_by_field_name("name")), self._type_of(child.child_by_field_name("type")),
                    self._modifiers(child), None, child))
            elif child.type == "enum_constant":
                made["fields"].append(self._field(_text(child.child_by_field_name("name")), [name, [], 0],
                                                  (["static"], []), None, child))
        made["nodes"][1] = len(self.module.nodes)
        if first["uses"]:
            made["start"] = len(self.module.methods)
            self.module.methods.append(first)

    def _starts(self, made: dict, first: dict, node, once: bool) -> None:
        """Keeps what the value of a field, or a block outside methods, does."""
        uses = self.method["uses"]
        if once:
            made["static"] += uses
        elif uses:
            first["uses"] += uses
            first["adds"].update(self.method["adds"])
            first["line"] = first["at"] = first["line"] or _line(node)
            first["end"] = node.end_point.row + 1

    @staticmethod
    def _field(name: str, type_: list, modifiers: tuple[list, list], value: int | None, node) -> dict:
        return {"name": name, "type": type_, "mods": modifiers[0], "annotations": modifiers[1],
                "value": value, "line": _line(node)}

    def _begin(self, method: dict | None) -> None:
        self.method = method if method is not None else {"uses": [], "adds": {}}
        self.scopes, self.returns = [{}], [[]]

    def _method(self, node, class_name: str, owner) -> int:
        mods, annotations = self._modifiers(node)
        name = node.child_by_field_name("name")
        is_new = node.type != "method_declaration"
        body = node.child_by_field_name("body")
        made = {"name": "<init>" if is_new else _text(name), "line": _line(node), "at": _line(name),
                "end": node.end_point.row + 1, "mods": mods, "annotations": annotations,
                "types": self._type_params(node), "params": [],
                "returns": [class_name, [], 0] if is_new else self._type_of(node.child_by_field_name("type")),
                "body": body is not None, "uses": [], "adds": {}, "results": [],
                "def": self.defined.get(node.id)}
        self._begin(made)
        for param in _named(node.child_by_field_name("parameters") or node):
            many = param.type == "spread_parameter"
            if param.type != "formal_parameter" and not many:
                continue
            named = param.child_by_field_name("name") or next(
                (c.child_by_field_name("name") for c in _named(param) if c.type == "variable_declarator"), None)
            type_node = param.child_by_field_name("type") or next(
                (c for c in _named(param) if c.type not in ("modifiers", "variable_declarator")), None)
            type_ = self._type_of(type_node)
            if many:
                type_ = [type_[0], type_[1], type_[2] + 1]
            made["params"].append([type_, _text(named), self._modifiers(param)[1], many])
            self._local(_text(named), type_, "p", len(made["params"]) - 1)
        if body is not None:
            self._walk(body)
            made["results"] = self.returns[0]
            # Code of "new Thing() {{ … }}" and the like stays with the method.
        self.module.methods.append(made)
        return len(self.module.methods) - 1

    def _modifiers(self, node) -> tuple[list[str], list]:
        mods, annotations = [], []
        for child in node.children:
            if child.type != "modifiers":
                continue
            for part in child.children:
                if part.type in ("annotation", "marker_annotation"):
                    annotations.append(self._annotation(part))
                elif not part.is_named:
                    mods.append(_text(part))
        return mods, annotations

    def _annotation(self, node) -> list:
        """[name, {key: expression}, line]"""
        given = {}
        listed = node.child_by_field_name("arguments")
        scopes, self.scopes = self.scopes, [{}]
        method, self.method = self.method, {"uses": [], "adds": {}}
        for part in _named(listed) if listed is not None else ():
            if part.type == "element_value_pair":
                given[_text(part.child_by_field_name("key"))] = self._expr(part.child_by_field_name("value"))
            else:
                given["value"] = self._expr(part)
        self.scopes, self.method = scopes, method
        return [_text(node.child_by_field_name("name")), given, _line(node)]

    def _type_params(self, node) -> list:
        """[name, bound or None] each"""
        found = node.child_by_field_name("type_parameters")
        out = []
        for part in _named(found) if found is not None else ():
            names = [c for c in _named(part) if c.type in ("type_identifier", "identifier")]
            bound = next((c for c in _named(part) if c.type == "type_bound"), None)
            out.append([_text(names[0]) if names else "",
                        self._type_of(_named(bound)[0]) if bound is not None else None])
        return out

    def _type_of(self, node) -> list | None:
        if node is None:
            return None
        if node.type == "generic_type":
            parts = _named(node)
            args = next((c for c in parts if c.type == "type_arguments"), None)
            return [_text(parts[0]), [self._type_of(c) for c in _named(args)] if args is not None else [], 0]
        if node.type == "array_type":
            inner = self._type_of(node.child_by_field_name("element")) or ["?", [], 0]
            return [inner[0], inner[1], inner[2] + _text(node.child_by_field_name("dimensions")).count("[")]
        if node.type == "wildcard":
            parts = _named(node)
            return self._type_of(parts[-1]) if parts else ["?", [], 0]
        if node.type in ("annotated_type", "catch_type"):
            return self._type_of(_named(node)[-1])
        return ["".join(_text(node).split()), [], 0]

    # --- the inside of methods ----------------------------------------------------

    def _local(self, name: str, type_: list | None, how: str, by) -> int:
        self.module.locals.append([None if type_ and type_[0] == "var" else type_, how, by])
        number = len(self.module.locals) - 1
        self.scopes[-1][name] = number
        return number

    def _node(self, *parts) -> int:
        self.module.nodes.append(list(parts))
        return len(self.module.nodes) - 1

    def _use(self, *parts) -> int:
        number = self._node(*parts)
        self.method["uses"].append(number)
        return number

    def _walk(self, node) -> None:
        """Statements; what is no statement is an expression."""
        kind = node.type
        if kind in ("line_comment", "block_comment"):
            return
        if kind in _SCOPES:
            self.scopes.append({})
            if kind == "catch_clause":
                caught = next((c for c in _named(node) if c.type == "catch_formal_parameter"), None)
                if caught is not None:
                    self._local(_text(caught.child_by_field_name("name")), self._type_of(
                        next((c for c in _named(caught) if c.type == "catch_type"), None)), "x", None)
            for child in _named(node):
                if child.type != "catch_formal_parameter":
                    self._walk(child)
            self.scopes.pop()
        elif kind == "local_variable_declaration":
            type_ = self._type_of(node.child_by_field_name("type"))
            for part in node.children_by_field_name("declarator"):
                value = part.child_by_field_name("value")
                number = self._expr(value) if value is not None else None
                self._local(_text(part.child_by_field_name("name")), type_,
                            "x" if number is None else "e", number)
        elif kind == "resource":
            value = node.child_by_field_name("value")
            number = self._expr(value) if value is not None else None
            if name := node.child_by_field_name("name"):
                self._local(_text(name), self._type_of(node.child_by_field_name("type")),
                            "x" if number is None else "e", number)
        elif kind == "enhanced_for_statement":
            value = self._expr(node.child_by_field_name("value"))
            self.scopes.append({})
            self._local(_text(node.child_by_field_name("name")), self._type_of(
                node.child_by_field_name("type")), "each", value)
            self._walk(node.child_by_field_name("body"))
            self.scopes.pop()
        elif kind in ("return_statement", "yield_statement"):
            for child in _named(node):
                self.returns[-1].append(self._expr(child))
        elif kind in JAVA_TYPES:  # a class in a method: its code counts as the method's
            body = node.child_by_field_name("body")
            if body is not None:
                self._inner(body)
        elif kind.endswith("_statement") or kind in (
                "program", "switch_block", "switch_label", "finally_clause", "resource_specification",
                "labeled_statement", "explicit_constructor_invocation"):
            if kind == "explicit_constructor_invocation":
                called = _text(node.child_by_field_name("constructor"))
                args = [self._expr(a) for a in _named(node.child_by_field_name("arguments"))]
                self._use("c", None, f"<{called}>", args, _line(node), [])
                return
            for child in _named(node):
                self._walk(child)
        elif kind in ("identifier", "type_identifier", "modifiers"):  # a label
            return
        else:
            self._expr(node)

    def _inner(self, body) -> None:
        """The members of a class without a name."""
        self.scopes.append({})
        members = _named(body)
        for child in members:
            if child.type == "field_declaration":
                self._walk_fields(child)
        for child in members:
            if child.type in JAVA_METHODS and (inside := child.child_by_field_name("body")) is not None:
                self.scopes.append({})
                self.returns.append([])
                for param in _named(child.child_by_field_name("parameters") or child):
                    if param.type == "formal_parameter":
                        self._local(_text(param.child_by_field_name("name")),
                                    self._type_of(param.child_by_field_name("type")), "x", None)
                self._walk(inside)
                self.returns.pop()
                self.scopes.pop()
            elif child.type == "block":
                self._walk(child)
        self.scopes.pop()

    def _walk_fields(self, node) -> None:
        type_ = self._type_of(node.child_by_field_name("type"))
        for part in node.children_by_field_name("declarator"):
            value = part.child_by_field_name("value")
            number = self._expr(value) if value is not None else None
            self._local(_text(part.child_by_field_name("name")), type_, "x" if number is None else "e", number)

    def _find(self, name: str) -> int | None:
        return next((scope[name] for scope in reversed(self.scopes) if name in scope), None)

    def _expr(self, node) -> int:
        if node is None:
            return self._node("x")
        kind = node.type
        if kind == "identifier":
            name = _text(node)
            local = self._find(name)
            return self._node("n", name) if local is None else self._node("l", local)
        if kind == "string_literal":
            return self._node("s", java_string(node))
        if kind in _NUMBERS:
            text, type_ = _text(node), _NUMBERS[kind]
            if type_ == "int" and text[-1] in "lL":
                type_ = "long"
            elif type_ == "double" and text[-1] in "fF":
                type_ = "float"
            return self._node("k", type_, text)
        if kind in ("parenthesized_expression", "condition"):
            parts = _named(node)
            return self._expr(parts[0]) if parts else self._node("x")
        if kind == "method_invocation":
            return self._call(node)
        if kind == "object_creation_expression":
            outer = next((c for c in _named(node) if c.type not in ("type_arguments",)), None)
            type_node = node.child_by_field_name("type")
            if outer is not None and type_node is not None and outer.start_byte < type_node.start_byte \
                    and outer.type != "argument_list":
                self._expr(outer)
            args = [self._expr(a) for a in _named(node.child_by_field_name("arguments"))]
            number = self._use("new", self._type_of(type_node), args, _line(type_node or node))
            self._given(number, args)
            if (body := next((c for c in _named(node) if c.type == "class_body"), None)) is not None:
                self._inner(body)
            return number
        if kind == "field_access":
            inner = node.child_by_field_name("object")
            name = _text(node.child_by_field_name("field"))
            if name == "this":
                return self._node("this", _text(inner))
            return self._node(".", self._expr(inner), name)
        if kind == "this":
            return self._node("this", "")
        if kind == "super":
            return self._node("super", "")
        if kind == "lambda_expression":
            return self._lambda(node)
        if kind == "method_reference":
            parts = [c for c in node.children if c.is_named or c.type == "new"]
            target = parts[0]
            name = _text(parts[-1]) if len(parts) > 1 else "new"
            what = ["this", ""] if target.type == "this" else ["super", ""] if target.type == "super" else None
            if what is not None:
                inner = self._node(*what)
            elif target.type in ("identifier", "field_access", "method_invocation", "object_creation_expression",
                                 "parenthesized_expression", "array_access"):
                inner = self._expr(target)
            else:
                inner = self._node("cls", self._type_of(target))
            return self._use("ref", inner, "<init>" if name == "new" else name, _line(parts[-1]))
        if kind == "class_literal":
            return self._node("cls", self._type_of(_named(node)[0]))
        if kind == "cast_expression":
            return self._node("cast", self._type_of(node.child_by_field_name("type")),
                              self._expr(node.child_by_field_name("value")))
        if kind == "binary_expression":
            return self._binary(node)
        if kind == "ternary_expression":
            self._expr(node.child_by_field_name("condition"))
            return self._node("?", [self._expr(node.child_by_field_name(f)) for f in ("consequence", "alternative")])
        if kind == "assignment_expression":
            return self._assigned(node)
        if kind == "instanceof_expression":
            parts = _named(node)
            value = self._expr(parts[0])
            if name := node.child_by_field_name("name"):
                self._local(_text(name), self._type_of(node.child_by_field_name("right")), "e", value)
            for part in parts[1:]:
                self._patterns(part)
            return self._node("k", "boolean")
        if kind in ("array_initializer", "element_value_array_initializer"):
            return self._node("arr", [self._expr(c) for c in _named(node)])
        if kind == "array_creation_expression":
            value = node.child_by_field_name("value")
            for child in _named(node):
                if child.type == "dimensions_expr":
                    for part in _named(child):
                        self._expr(part)
            if value is not None:
                return self._expr(value)
            type_ = self._type_of(node.child_by_field_name("type"))
            return self._node("cast", [type_[0], type_[1], type_[2] + 1], self._node("x"))
        if kind == "array_access":
            self._expr(node.child_by_field_name("index"))
            return self._node("i", self._expr(node.child_by_field_name("array")))
        if kind == "switch_expression":
            self._expr(node.child_by_field_name("condition"))
            self.returns.append([])
            for part in _named(node.child_by_field_name("body")):
                self.scopes.append({})
                for child in _named(part):
                    if child.type == "expression_statement" and part.type == "switch_rule":
                        self.returns[-1].append(self._expr(_named(child)[0]))
                    elif child.type == "switch_label":
                        for one in _named(child):
                            self._patterns(one)
                    else:
                        self._walk(child)
                self.scopes.pop()
            found = self.returns.pop()
            # A switch that is a statement returns for the method around it.
            if node.parent is not None and node.parent.type not in (
                    "return_statement", "variable_declarator", "argument_list", "assignment_expression",
                    "parenthesized_expression", "yield_statement", "lambda_expression"):
                self.returns[-1] += found
            return self._node("?", found)
        if kind in ("annotation", "marker_annotation"):
            return self._node("@", self._annotation(node))
        if kind == "template_expression":
            return self._node("x")
        for child in _named(node):  # !a, a++, -b and what is not known
            if child.type not in ("type_identifier", "modifiers"):
                self._walk(child) if child.type.endswith("_statement") or child.type == "block" else self._expr(child)
        return self._node("x")

    def _patterns(self, node) -> None:
        if node.type == "type_pattern" or node.type == "record_pattern_component":
            parts = _named(node)
            if len(parts) > 1:
                self._local(_text(parts[-1]), self._type_of(parts[0]), "x", None)
        elif "pattern" in node.type:
            for child in _named(node):
                self._patterns(child)

    def _binary(self, node) -> int:
        """A long text put together is one list, not hundreds of pairs."""
        if _text(node.child_by_field_name("operator")) != "+":
            for part in ("left", "right"):
                self._expr(node.child_by_field_name(part))
            return self._node("k", "?")
        parts = []
        while node.type == "binary_expression" and _text(node.child_by_field_name("operator")) == "+":
            parts.append(node.child_by_field_name("right"))
            node = node.child_by_field_name("left")
        return self._node("+", [self._expr(p) for p in (node, *reversed(parts))])

    def _assigned(self, node) -> int:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        value = self._expr(right)
        target = self._expr(left)
        kind, *rest = self.module.nodes[target]
        if kind == "l":
            local = self.module.locals[rest[0]]
            if local[1] == "x" and _text(node.child_by_field_name("operator")) == "=":
                local[1:] = ["e", value]
            else:
                # One that is replaced is told from one that is added to.
                more = _text(node.child_by_field_name("operator")) == "+="
                self.method["adds"].setdefault(str(rest[0]), []).append(value if more else [value])
        return value

    def _call(self, node) -> int:
        inner = node.child_by_field_name("object")
        given = node.child_by_field_name("type_arguments")
        named = node.child_by_field_name("name")
        name = _text(named)
        obj = self._expr(inner) if inner is not None else None
        if inner is None and any(c.type == "super" for c in node.children):
            obj = self._node("super", "")
        args = [self._expr(a) for a in _named(node.child_by_field_name("arguments"))]
        number = self._use("c", obj, name, args, _line(named),
                           [self._type_of(t) for t in _named(given)] if given is not None else [])
        self._given(number, args)
        if name in ("append", "insert") and args:
            root = obj
            while root is not None and self.module.nodes[root][0] == "c":
                root = self.module.nodes[root][1]
            if root is not None and self.module.nodes[root][0] == "l":
                self.method["adds"].setdefault(str(self.module.nodes[root][1]), []).append(args[-1])
        return number

    def _given(self, call: int, args: list[int]) -> None:
        for at, arg in enumerate(args):
            if self.module.nodes[arg][0] == "lam":
                for place, local in enumerate(self.module.nodes[arg][1]):
                    if self.module.locals[local][0] is None:
                        self.module.locals[local][1:] = ["lp", [call, at, place]]

    def _lambda(self, node) -> int:
        self.scopes.append({})
        self.returns.append([])
        params = node.child_by_field_name("parameters")
        found = []
        if params.type == "identifier":
            found.append(self._local(_text(params), None, "x", None))
        for part in _named(params):
            if part.type == "identifier":
                found.append(self._local(_text(part), None, "x", None))
            elif part.type == "formal_parameter":
                found.append(self._local(_text(part.child_by_field_name("name")),
                                         self._type_of(part.child_by_field_name("type")), "x", None))
        body = node.child_by_field_name("body")
        if body.type == "block":
            self._walk(body)
        else:
            self.returns[-1].append(self._expr(body))
        self.scopes.pop()
        return self._node("lam", found, self.returns.pop())


def is_setting(path: str) -> bool:
    """Files besides .java that the chains of Java need."""
    return bool(SETTINGS_RE.search(path)) or path.endswith(".xml")
