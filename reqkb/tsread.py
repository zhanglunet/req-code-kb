"""What one JavaScript or TypeScript file says, for following it across files.

The syntax tree is read once. What is kept can be written as JSON, so a
file that did not change need not be read again. tsproject.py works out
what the names in it mean.

Expressions and types become numbered nodes, each a list with its kind
first. A type stands for a value of that type.

    s text | t [part or node, ...] | k           string, template, other constant
    v number | d number | f number               variable, definition, function
    i module name | g name                       import ("*" for all of it), name not declared here
    . node name | x node node                    property, element
    c node [node, ...] line | new, the same      call; ``new Name(...)``
    o {name: node} [spread, ...] | a [node, ...] object, array
    ... node                                     what a list in a list holds
    ? [node, ...] | + node node                  one of several; joined
    && node node | || node node | not node       as in a condition, and
    eq node node | ne node node                  whether two are the same
    this n | super n                             of definition n, -1 for none
    j node {name: node} line                     <Name attribute=...>
    of node [argument, ...] | list node          a type by its name; a list of it
    ft node | u                                  a function giving that; unknown
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .treesitter import JS_FUNCTIONS, ParsedCode, js_bare, js_decorators, js_key

_FUNCTIONS = JS_FUNCTIONS | {
    "function_declaration", "generator_function_declaration", "method_definition"}
_CLASSES = {"class_declaration", "abstract_class_declaration", "class"}
_BLOCKS = {"statement_block", "for_statement", "for_in_statement", "catch_clause", "switch_body"}
_PATTERNS = {"object_pattern", "array_pattern", "assignment_pattern", "rest_pattern"}
_LISTS = {"Array", "ReadonlyArray", "Set", "ReadonlySet", "Iterable", "AsyncIterable",
          "IterableIterator", "AsyncGenerator", "Generator"}
# Types standing for what they are given.
_SAME = {"Promise", "PromiseLike", "Readonly", "Partial", "Required", "NonNullable", "Awaited",
         "DeepPartial", "Pick", "Omit"}
_PLAIN_CALLS = {"call_expression", "new_expression"}


@dataclass
class TsModule:
    """One file. Lines are counted from 1; indexes into the lists of the
    module stand for their entries."""

    nodes: list[list] = field(default_factory=list)
    # name, [value, ...], type or None, whether it is a parameter
    variables: list[list] = field(default_factory=list)
    # name, type, line, end, unit or None, then by kind (``more``)
    definitions: list[dict] = field(default_factory=list)
    # Functions and whatever else runs; the first is the file itself.
    # ``answered`` has the lines of what is in ``returns``. A
    # use is a node, a line, "call", "reference", "base" or "decorator",
    # and the name called.
    units: list[dict] = field(default_factory=list)
    # What an ``if`` or a case of a ``switch`` depends on, see ``branch``.
    branches: list[dict] = field(default_factory=list)
    exports: dict[str, int] = field(default_factory=dict)  # -> node
    # Names that need no import: those of a file that is no module, and
    # what is put on ``window``. -> node
    globals: dict[str, int] = field(default_factory=dict)
    stars: list[str] = field(default_factory=list)  # modules exported from as a whole
    imports: list[list] = field(default_factory=list)  # module, [name, ...], line, types only


class _Scope:
    __slots__ = ("parent", "names", "function")

    def __init__(self, parent: "_Scope | None", function: bool = False) -> None:
        self.parent, self.function = parent, function or parent is None
        self.names: dict[str, tuple[str, int]] = {}  # -> "v", "d" or "i", index

    def find(self, name: str) -> tuple[str, int] | None:
        scope = self
        while scope is not None:
            if name in scope.names:
                return scope.names[name]
            scope = scope.parent
        return None

    def home(self) -> "_Scope":
        scope = self
        while not scope.function:
            scope = scope.parent
        return scope


class _Reader:
    def __init__(self, parsed: ParsedCode) -> None:
        self.defined = parsed.defined
        self.module = TsModule(definitions=[
            {"name": name, "type": type_, "line": start, "end": end, "unit": None}
            for name, type_, start, end in parsed.definitions])
        self.top = _Scope(None)
        self.links: list[list] = []  # import nodes, by the index in a scope
        self.known: dict[tuple[int, bool], int] = {}
        self.scopes: dict[int, _Scope] = {}  # of functions, by node id
        self.units: dict[int, int] = {}  # the same
        self.waiting: list[tuple] = []  # work for when all names are declared
        self._declared: set[int] = set()
        self.handed: dict[int, list[int]] = {}  # to a function called where it is written

    # --- small helpers

    def text(self, node) -> str:
        return node.text.decode("utf-8", "replace") if node is not None else ""

    def add(self, *entry) -> int:
        self.module.nodes.append(list(entry))
        return len(self.module.nodes) - 1

    def unit(self, kind: str, node, parent: int | None, owner: int | None, this: int,
             definition: int | None = None) -> int:
        """``owner`` is the definition that uses in it count for."""
        self.module.units.append({
            "kind": kind, "def": definition, "owner": owner, "parent": parent,
            "line": node.start_point.row + 1, "end": node.end_point.row + 1,
            "params": [], "returns": [], "answered": [], "gives": None, "uses": [], "this": this})
        return len(self.module.units) - 1

    def variable(self, scope: _Scope, name: str, values: list[int], type_: int | None = None,
                 given: bool = False) -> int:
        """A name declared again, as ``var`` may be, keeps its values."""
        old = scope.names.get(name)
        if old and old[0] == "v":
            self.module.variables[old[1]][1] += values
            return old[1]
        self.module.variables.append([name, values, type_, given])
        number = len(self.module.variables) - 1
        if not old:
            scope.names[name] = "v", number
        return number

    # --- the walk

    def read(self, root) -> TsModule:
        self.unit("module", root, None, None, -1)
        # node, scope, unit, definition around, class around
        work = [(root, self.top, 0, None, -1)]
        while work:
            node, scope, unit, owner, this = work.pop()
            children = self.visit(node, scope, unit, owner, this)
            work.extend(reversed(children))
        for step in self.waiting:
            step[0](*step[1:])
        if not self.module.exports and not self.module.stars and not self.links \
                and not self.module.imports:
            for name, found in self.top.names.items():
                self.module.globals.setdefault(name, self.named(found))
        return self.module

    def later(self, *step) -> None:
        self.waiting.append(step)

    def visit(self, node, scope: _Scope, unit: int, owner: int | None, this: int) -> list[tuple]:
        """Declares the names of one node and notes its uses; gives the
        nodes to go on with."""
        kind = node.type
        if kind in ("comment", "import_statement"):
            if kind == "import_statement":
                self.imported(node)
            return []
        if kind == "variable_declarator":
            return self.declarator(node, scope, unit, owner, this)
        number = self.defined.get(node.id)
        if number is not None:
            made = self.module.definitions[number]
            if kind in ("pair", "assignment_expression", "export_statement",
                        "public_field_definition", "field_definition"):
                return self.defining(node, scope, unit, owner, this, number)
            if made["type"] in ("interface", "type", "enum"):
                scope.names[self.text(node.child_by_field_name("name"))] = "d", number
                own = self.unit("type", node, unit, number, -1, number)
                made["unit"] = own
                self.later(self.shape, node, scope, number)
                return [(c, scope, own, number, -1) for c in node.named_children
                        if c != node.child_by_field_name("name")]
        if kind in _FUNCTIONS:
            return self.function(node, scope, unit, owner, this, number)
        if kind in _CLASSES:
            return self.klass(node, scope, unit, owner, number)
        if kind == "export_statement":
            return self.exported(node, scope, unit, owner, this)
        if kind in _BLOCKS:
            inner = _Scope(scope)
            if kind == "for_in_statement" and node.child_by_field_name("kind"):
                left, right = (node.child_by_field_name(name) for name in ("left", "right"))
                self.later(self.pattern_in, left, inner, scope, right, this)
                self.declare(left, inner)
                return [(c, inner, unit, owner, this) for c in node.named_children if c != left]
            if kind == "catch_clause" and (caught := node.child_by_field_name("parameter")):
                self.declare(caught, inner)
                return [(c, inner, unit, owner, this) for c in node.named_children if c != caught]
            return [(c, inner, unit, owner, this) for c in node.named_children]
        if kind == "return_statement":
            if node.named_child_count and node.named_child(0).type != "comment":
                self.later(self.returned, node.named_child(0), scope, unit, this)
        elif kind == "assignment_expression":
            self.assigned(node, scope, unit, this)
            self.later(self.listened, node, scope, unit, this)
        elif kind == "if_statement":
            self.later(self.branch, node, scope, unit, this)
        elif kind == "switch_statement":
            self.later(self.cases, node, scope, unit, this)
        return self.used(node, scope, unit, owner, this)

    def used(self, node, scope: _Scope, unit: int, owner: int | None, this: int) -> list[tuple]:
        """Notes the use a node is, if any."""
        kind = node.type
        within = [(c, scope, unit, owner, this) for c in node.named_children]

        def note(what, via: str, line_of=None, as_type: bool = False) -> None:
            at = (line_of or what).end_point.row + 1
            self.later(self.note, what, scope, unit, this, at, via, as_type)

        def inside(target) -> list:
            """What is left to look at of ``a.b(c).d``: the call."""
            while target is not None and target.type in ("member_expression", "non_null_expression"):
                target = target.child_by_field_name("object") or target.named_child(0)
            return [] if target is None or target.type in ("identifier", "this", "super", "import") \
                else [(target, scope, unit, owner, this)]

        if kind in _PLAIN_CALLS:
            called = node.child_by_field_name("function") or node.child_by_field_name("constructor")
            note(node, "call", called)
            self.asked(node, called)
            return [*inside(called), *(w for w in within if w[0] != called)]
        if kind == "member_expression":
            note(node, "reference")
            return inside(node)
        if kind in ("identifier", "shorthand_property_identifier"):
            if node.id not in self._declared:
                note(node, "reference")
            return []
        if kind in ("type_identifier", "nested_type_identifier"):
            if node.id not in self._declared:
                note(node, "reference", as_type=True)
            return []
        if kind == "generic_type":
            name = node.child_by_field_name("name")
            note(name, "reference", as_type=True)
            return [w for w in within if w[0] != name]
        if kind == "decorator":
            what = node.named_child(0)
            called = what.child_by_field_name("function") if what.type == "call_expression" else what
            note(what, "decorator", called)
            return [(what.child_by_field_name("arguments"), scope, unit, owner, this)] \
                if what.type == "call_expression" else []
        if kind in ("jsx_opening_element", "jsx_self_closing_element"):
            name = node.child_by_field_name("name")
            note(node, "call", name)
            return [w for w in within if w[0] != name]
        if kind == "jsx_closing_element":
            return []
        if kind in ("extends_clause", "extends_type_clause", "implements_clause", "class_heritage"):
            found = []
            for part in node.named_children:
                if part.type in ("extends_clause", "implements_clause"):
                    found.append((part, scope, unit, owner, this))
                elif part.type == "type_arguments":
                    found.append((part, scope, unit, owner, this))
                elif part.type in ("identifier", "member_expression", "type_identifier",
                                   "nested_type_identifier", "generic_type"):
                    name = part.child_by_field_name("name") if part.type == "generic_type" else part
                    note(name, "base", as_type=name.type in ("type_identifier",
                                                             "nested_type_identifier"))
                    found += [(c, scope, unit, owner, this) for c in part.named_children
                              if part.type == "generic_type" and c != name]
                else:
                    found.append((part, scope, unit, owner, this))
            return found
        if kind in ("labeled_statement", "break_statement", "continue_statement"):
            return [w for w in within if w[0].type != "statement_identifier"]
        if kind == "type_parameter" and (name := node.child_by_field_name("name")):
            scope.names.setdefault(self.text(name), ("u", 0))
            return [w for w in within if w[0] != name]
        if kind in ("function_type", "constructor_type", "method_signature", "function_signature",
                    "call_signature", "construct_signature", "abstract_method_signature"):
            for part in _parameters(node):
                self.quiet(part.child_by_field_name("pattern"))
            if kind == "function_signature" and scope.find(
                    self.text(node.child_by_field_name("name"))) is None:
                scope.names[self.text(node.child_by_field_name("name"))] = "u", 0
            return [(c, _Scope(scope), unit, owner, this) for c in node.named_children
                    if c != node.child_by_field_name("name")]
        if kind in ("type_predicate", "asserts"):
            return [w for w in within if w[0].type != "identifier"]
        if kind == "ambient_declaration" and any(c.type == "global" for c in node.children):
            for part in _declared_in(node):
                if (number := self.defined.get(part.id)) is not None:
                    self.module.globals[self.text(part.child_by_field_name("name"))] = \
                        self.add("d", number)
        if kind == "internal_module" or kind == "module":
            name = node.child_by_field_name("name")
            return [w for w in within if w[0] != name]
        if kind in ("index_signature", "mapped_type_clause"):
            return [w for w in within if w[0].type not in ("identifier", "type_identifier")
                    or w[0] != node.child_by_field_name("name")]
        return within

    def note(self, what, scope: _Scope, unit: int, this: int, line: int, via: str,
             as_type: bool) -> None:
        number = self.type(what, scope, this) if as_type else self.expression(what, scope, this)
        if self.module.nodes[number][0] not in ("u", "k"):
            called = what.child_by_field_name("function") or what.child_by_field_name("constructor") \
                if what.type in _PLAIN_CALLS else None
            called = called.child_by_field_name("property") or called if called is not None else None
            self.module.units[unit]["uses"].append([number, line, via, self.text(called)[:80]])

    def quiet(self, node) -> None:
        """A name that is only declared."""
        if node is not None:
            self._declared.add(node.id)

    def asked(self, node, called) -> None:
        """A module loaded by a call."""
        if called is None or called.type not in ("import", "identifier") \
                or called.text not in (b"import", b"require"):
            return
        given = node.child_by_field_name("arguments")
        first = given.named_child(0) if given is not None and given.named_child_count else None
        if first is None or first.type != "string":
            return
        names = [""]
        around = node.parent
        if around is not None and around.type == "await_expression":
            around = around.parent
        if around is not None and around.type == "variable_declarator" \
                and (pattern := around.child_by_field_name("name")).type == "object_pattern":
            names = [name for part in pattern.named_children if (name := js_key(
                part.child_by_field_name("key") or part.child_by_field_name("left") or part))]
        self.module.imports.append([self.text(first)[1:-1], names, node.start_point.row + 1, False, True])

    def imported(self, node) -> None:
        source = self.text(node.child_by_field_name("source"))[1:-1]
        only_types = any(c.type == "type" for c in node.children)
        names, types = [], []
        clause = next((c for c in node.named_children if c.type == "import_clause"), None)
        for part in clause.named_children if clause is not None else ():
            if part.type == "identifier":
                self.link(self.text(part), source, "default")
                names.append("default")
            elif part.type == "namespace_import":
                self.link(self.text(part.named_child(0)), source, "*")
                names.append("")
            elif part.type == "named_imports":
                for item in part.named_children:
                    if item.type == "import_specifier":
                        name = self.text(item.child_by_field_name("name")).strip("\"'")
                        self.link(self.text(item.child_by_field_name("alias")) or name, source, name)
                        (types if any(c.type == "type" for c in item.children) else names).append(name)
        required = next((c for c in node.named_children if c.type == "import_require_clause"), None)
        if required is not None:  # import x = require("y")
            source = self.text(required.child_by_field_name("source"))[1:-1]
            self.link(self.text(required.named_child(0)), source, "*")
        line = node.start_point.row + 1
        if source and (names or not types):
            self.module.imports.append([source, names or [""], line, only_types,
                                        clause is None and required is None])
        if source and types:  # import { type A }
            self.module.imports.append([source, types, line, True, False])

    def link(self, name: str, source: str, wanted: str) -> None:
        self.links.append([source, wanted])
        self.top.names[name] = "i", len(self.links) - 1

    def exported(self, node, scope: _Scope, unit: int, owner: int | None, this: int) -> list[tuple]:
        source = node.child_by_field_name("source")
        line = node.start_point.row + 1
        if source is not None:
            source = self.text(source)[1:-1]
            names = []
            for part in node.named_children:
                if part.type == "namespace_export":
                    self.module.exports[self.text(part.named_child(0))] = self.add("i", source, "*")
                    names.append("")
                elif part.type == "export_clause":
                    for item in part.named_children:
                        if item.type == "export_specifier":
                            name = self.text(item.child_by_field_name("name"))
                            alias = self.text(item.child_by_field_name("alias")) or name
                            self.module.exports[alias] = self.add("i", source, name)
                            names.append(name)
            if not names:
                self.module.stars.append(source)
            self.module.imports.append([source, names or ["*"], line,
                                        any(c.type == "type" for c in node.children), True])
            return []
        default = any(c.type == "default" for c in node.children)
        found = []
        for part in node.named_children:
            if part.type == "decorator":
                continue  # goes with the class
            if part.type == "export_clause":
                for item in part.named_children:
                    if item.type == "export_specifier":
                        name = item.child_by_field_name("name")
                        alias = self.text(item.child_by_field_name("alias")) or self.text(name)
                        self.later(self.export, alias, name, scope, this)
                continue
            found.append((part, scope, unit, owner, this))
            if part == node.child_by_field_name("value") or \
                    part.type == "identifier" and not default:  # export = name
                self.later(self.export, "default" if default else "=", part, scope, this)
            elif part == node.child_by_field_name("declaration"):
                if part.type in ("lexical_declaration", "variable_declaration"):
                    for item in part.named_children:
                        if item.type == "variable_declarator":
                            for name in _names_in(item.child_by_field_name("name")):
                                self.later(self.export, self.text(name), name, scope, this)
                elif name := part.child_by_field_name("name"):
                    self.later(self.export, "default" if default else self.text(name),
                               name, scope, this)
        return found

    def export(self, name: str, node, scope: _Scope, this: int) -> None:
        found = scope.find(self.text(node)) if node.type in (
            "identifier", "type_identifier", "shorthand_property_identifier_pattern") else None
        self.module.exports[name] = self.named(found) if found else self.expression(node, scope, this)

    def branch(self, node, scope: _Scope, unit: int, this: int) -> None:
        """An ``if``: its lines, those of its ``else``, and where what
        follows ends, if that only runs when the condition does not hold."""
        then, other = (node.child_by_field_name(name) for name in ("consequence", "alternative"))
        around = node.parent
        self.module.branches.append({
            "unit": unit, "if": self.expression(node.child_by_field_name("condition"), scope, this),
            "line": node.start_point.row + 1, "end": then.end_point.row + 1,
            "else": [other.start_point.row + 1, other.end_point.row + 1] if other is not None else None,
            "leaves": _leaves(then),
            "rest": around.end_point.row + 1 if _leaves(then) and other is None
            and around.type in ("statement_block", "program") else None})

    def cases(self, node, scope: _Scope, unit: int, this: int) -> None:
        value = node.child_by_field_name("value")
        always = js_bare(value).type == "true"
        asked, waiting = self.expression(value, scope, this), []
        for case in node.child_by_field_name("body").named_children:
            if case.type != "switch_case":
                continue
            wanted = self.expression(case.child_by_field_name("value"), scope, this)
            waiting.append(wanted if always else self.add("eq", asked, wanted))
            if case.child_by_field_name("body") is None:
                continue  # goes on with the next
            condition = waiting[0]
            for one in waiting[1:]:
                condition = self.add("||", condition, one)
            waiting = []
            self.module.branches.append({
                "unit": unit, "if": condition, "line": case.start_point.row + 1,
                "end": case.end_point.row + 1, "else": None, "rest": None,
                "leaves": _leaves(case.named_children[-1])})

    # --- things that define something

    def defining(self, node, scope: _Scope, unit: int, owner: int | None, this: int,
                 number: int) -> list[tuple]:
        """A definition that is a value given to a name."""
        made = self.module.definitions[number]
        value = js_bare(node.child_by_field_name("value") or node.child_by_field_name("right"))
        if node.type == "export_statement":
            self.module.exports["default"] = self.add("d", number)
        elif node.type == "assignment_expression":
            self.assigned(node, scope, unit, this, number)
            self.later(self.listened, node, scope, unit, this)
        if value.type in JS_FUNCTIONS:
            found = self.function(value, scope, unit, owner, this, number)
        elif value.type in _CLASSES:
            found = self.klass(value, scope, unit, owner, number)
        else:
            made["unit"] = self.unit("value", node, unit, number, this, number)
            self.later(self.valued, number, value, scope, this)
            found = [(value, scope, made["unit"], number, this)]
        types = _types_around(node.child_by_field_name("value") or node.child_by_field_name("right"))
        if declared := node.child_by_field_name("type"):
            types.append(declared)
        return [*((c, scope, made["unit"], number, this) for c in types), *found]

    def valued(self, number: int, value, scope: _Scope, this: int) -> None:
        self.module.definitions[number]["value"] = self.expression(value, scope, this)

    def declarator(self, node, scope: _Scope, unit: int, owner: int | None,
                   this: int) -> list[tuple]:
        name, value = node.child_by_field_name("name"), node.child_by_field_name("value")
        type_ = node.child_by_field_name("type")
        home = scope.home() if node.parent.type == "variable_declaration" else scope
        number = self.defined.get(node.id)
        if number is not None:
            home.names[self.text(name)] = "d", number
            if type_ is not None:
                self.later(self.typed, number, type_, scope, this)
            return self.defining(node, scope, unit, owner, this, number)
        rest = [(type_, scope, unit, owner, this)] if type_ is not None else []
        self.declare(name, home)
        if value is None and node.parent.parent is not None \
                and node.parent.parent.type == "for_in_statement":
            return rest
        self.later(self.pattern, name, home, scope, value, type_, this)
        return [*rest, *self.defaults(name, scope, unit, owner, this),
                *([(value, scope, unit, owner, this)] if value is not None else [])]

    def typed(self, number: int, type_, scope: _Scope, this: int) -> None:
        self.module.definitions[number]["is"] = self.type(type_, scope, this)

    def declare(self, pattern, scope: _Scope) -> None:
        for name in _names_in(pattern):
            self.quiet(name)
            self.variable(scope, self.text(name), [])

    def defaults(self, pattern, scope: _Scope, unit: int, owner: int | None,
                 this: int) -> list[tuple]:
        """Values in a pattern, for when none is given."""
        found, work = [], [pattern] if pattern is not None else []
        while work:
            part = work.pop()
            if part.type in ("assignment_pattern", "object_assignment_pattern"):
                found.append((part.child_by_field_name("right"), scope, unit, owner, this))
                work.append(part.child_by_field_name("left"))
            elif part.type == "pair_pattern":
                work.append(part.child_by_field_name("value"))
            elif part.type in _PATTERNS:
                work += part.named_children
        return [f for f in found if f[0] is not None]

    def pattern_in(self, pattern, scope: _Scope, outer: _Scope, source, this: int) -> None:
        whole = self.expression(source, outer, this) if source is not None else self.add("u")
        self.bind(pattern, scope, self.add("x", whole, self.add("k")), None, this)

    def pattern(self, pattern, scope: _Scope, outer: _Scope, value, type_, this: int) -> None:
        whole = self.expression(value, outer, this) if value is not None else None
        self.bind(pattern, scope, whole, self.type(type_, outer, this)
                  if type_ is not None else None, this)

    def bind(self, pattern, scope: _Scope, value: int | None, type_: int | None, this: int) -> None:
        """Gives the names of a pattern their part of a value."""
        if pattern is None:
            return
        kind = pattern.type
        if kind in ("identifier", "shorthand_property_identifier_pattern"):
            found = scope.names.get(self.text(pattern))
            if found and found[0] == "v":
                entry = self.module.variables[found[1]]
                entry[1] += [value] if value is not None else []
                entry[2] = entry[2] if type_ is None else type_
            return
        whole = value if type_ is None else type_
        if kind in ("assignment_pattern", "object_assignment_pattern"):
            given = self.expression(pattern.child_by_field_name("right"), scope, this)
            self.bind(pattern.child_by_field_name("left"), scope,
                      given if value is None else self.add("||", value, given), type_, this)
        elif kind == "array_pattern":
            at = 0
            for part in pattern.children[1:-1]:
                if part.type == ",":
                    at += 1
                    continue
                if part.type == "rest_pattern" and whole is not None:
                    line = part.start_point.row + 1
                    self.bind(part.named_child(0), scope, self.add(
                        "c", self.add(".", whole, "slice"), [self.add("n", at)], line), None, this)
                    continue
                self.bind(part, scope, None if whole is None else self.add(
                    "x", whole, self.add("n", at)), None, this)
        elif kind == "object_pattern":
            for part in pattern.named_children:
                inner = part.child_by_field_name("value") if part.type == "pair_pattern" else part
                name = part.child_by_field_name("key") if part.type == "pair_pattern" else \
                    part.child_by_field_name("left") if part.type == "object_assignment_pattern" \
                    else part
                if part.type == "rest_pattern":
                    self.bind(part.named_child(0), scope, whole, None, this)
                    continue
                key = js_key(name)
                self.bind(inner, scope, None if whole is None or not key else self.add(
                    ".", whole, key), None, this)
        elif kind == "rest_pattern" and pattern.named_child_count:
            self.bind(pattern.named_child(0), scope, value, type_, this)

    def function(self, node, scope: _Scope, unit: int, owner: int | None, this: int,
                 number: int | None) -> list[tuple]:
        kind = node.type
        method = kind == "method_definition"
        if method and node.parent.type != "class_body":
            this = -1
        elif kind not in ("arrow_function", "method_definition"):
            this = -1
        if number is not None and node.parent.type in ("public_field_definition", "field_definition"):
            this = self._class(number)
        own = self.unit("function", node, unit, owner if number is None else number, this, number)
        self.units[node.id] = own
        if number is not None:
            self.module.definitions[number]["unit"] = own
            if kind in ("function_declaration", "generator_function_declaration"):
                scope.names[self.text(node.child_by_field_name("name"))] = "d", number
        inner = _Scope(scope, function=True)
        if kind == "function_expression" and (name := node.child_by_field_name("name")):
            self.quiet(name)
            if number is not None:
                inner.names[self.text(name)] = "d", number
        inner_owner = owner if number is None else number
        found = []
        if kind == "arrow_function" and (single := node.child_by_field_name("parameter")):
            self.declare(single, inner)
            self.parameter(own, single, inner)
        for part in _parameters(node):
            pattern = part.child_by_field_name("pattern") if part.type in (
                "required_parameter", "optional_parameter") else part
            if pattern is None or pattern.type == "this":
                continue
            type_, given = part.child_by_field_name("type"), part.child_by_field_name("value")
            self.declare(pattern, inner)
            self.parameter(own, pattern, inner)
            self.later(self.pattern, pattern, inner, inner, given, type_, this)
            found += [(c, inner, own, inner_owner, this) for c in
                      (*(d for d in part.named_children if d.type == "decorator"), type_, given)
                      if c is not None]
            found += self.defaults(pattern, inner, own, inner_owner, this)
            if this >= 0 and pattern.type == "identifier" and any(
                    c.type in ("accessibility_modifier", "readonly", "override_modifier")
                    for c in part.children):
                self.later(self.kept, this, self.text(pattern), inner)
        around = node.parent
        while around is not None and around.type == "parenthesized_expression":
            around = around.parent
        if around is not None and around.type == "call_expression" and js_bare(
                around.child_by_field_name("function")) == node \
                and around.child_by_field_name("arguments").type == "arguments":
            self.later(self.called_here, own, around, scope, this)
        if gives := node.child_by_field_name("return_type"):
            self.later(self.gives, own, gives, inner, this)
            found.append((gives, inner, own, inner_owner, this))
        if params := node.child_by_field_name("type_parameters"):
            found.insert(0, (params, inner, own, inner_owner, this))
        body = node.child_by_field_name("body")
        if body is not None:
            if body.type != "statement_block":
                self.later(self.returned, body, inner, own, this)
                found.append((body, inner, own, inner_owner, this))
            else:
                found += [(c, inner, own, inner_owner, this) for c in body.named_children]
        return found

    def _class(self, number: int) -> int:
        """The class a method is written in."""
        name = self.module.definitions[number]["name"].rpartition(".")[0]
        return max((i for i, d in enumerate(self.module.definitions[:number])
                    if d["name"] == name and d["type"] == "class"), default=-1)

    def parameter(self, unit: int, pattern, scope: _Scope) -> None:
        name = pattern
        while name is not None and name.type == "assignment_pattern":
            name = name.child_by_field_name("left")
        found = scope.names.get(self.text(name)) if name.type == "identifier" else None
        if found is None:  # a pattern: what is given still has a place
            self.module.variables.append(["", [], None, True])
            found = "v", len(self.module.variables) - 1
        self.module.variables[found[1]][3] = True
        self.module.units[unit]["params"].append(found[1])
        if name.type == "object_pattern":
            self.later(self.whole, found[1], name, scope)

    def whole(self, number: int, pattern, scope: _Scope) -> None:
        """Names taken out of a parameter also follow what is given."""
        self.bind(pattern, scope, self.add("v", number), None, -1)

    def kept(self, number: int, name: str, scope: _Scope) -> None:
        """``constructor(private name: Type)`` makes a field as well."""
        self._field(number, name, self.named(scope.names[name]))

    def _field(self, number: int, name: str, value: int) -> None:
        fields = self.module.definitions[number].setdefault("fields", {})
        fields.setdefault(name, []).append(value)

    def gives(self, unit: int, type_, scope: _Scope, this: int) -> None:
        self.module.units[unit]["gives"] = self.type(type_, scope, this)

    def returned(self, node, scope: _Scope, unit: int, this: int) -> None:
        self.module.units[unit]["returns"].append(self.expression(node, scope, this))
        self.module.units[unit]["answered"].append(node.start_point.row + 1)

    def klass(self, node, scope: _Scope, unit: int, owner: int | None,
              number: int | None) -> list[tuple]:
        name = node.child_by_field_name("name")
        if name is not None:
            self.quiet(name)
        if number is None:  # made in passing: its methods stand for themselves
            return [(c, _Scope(scope), unit, owner, -1) for c in node.named_children if c != name]
        made = self.module.definitions[number]
        made["unit"] = own = self.unit("class", node, unit, number, number, number)
        inner = _Scope(scope)
        if name is not None:
            (scope if node.type != "class" else inner).names[self.text(name)] = "d", number
        self.later(self.heritage, node, inner, number)
        found = [(c, inner, own, number, number) for c in (
            *js_decorators(node), *(c for c in node.named_children
                                    if c.type in ("class_heritage", "type_parameters")))]
        body = node.child_by_field_name("body")
        for part in body.named_children if body is not None else ():
            if part.type == "decorator":
                continue
            key = part.child_by_field_name("name") or part.child_by_field_name("property")
            field_name = js_key(key)
            own_number = self.defined.get(part.id)
            marks = js_decorators(part)
            if marks:
                self.later(self.marked, number, field_name, own_number, marks, inner)
            if own_number is not None:
                made.setdefault("members", {}).setdefault(field_name, own_number)
                static = any(c.type == "static" for c in part.children)
                self.module.definitions[own_number]["static"] = static
                if part.type == "method_definition" and any(c.type == "get" for c in part.children):
                    self.module.definitions[own_number]["get"] = True
            elif part.type in ("public_field_definition", "field_definition"):
                self.later(self.shaped, number, field_name, part, inner)
            elif part.type == "abstract_method_signature":
                made.setdefault("abstract", []).append(field_name)
            if own_number is None:
                found += [(part, inner, own, number, number)] if part.type.endswith("signature") \
                    else [(c, inner, own, number, number) for c in part.named_children if c != key]
            else:
                found += self.function(part, inner, own, number, number, own_number) \
                    if part.type == "method_definition" else \
                    self.defining(part, inner, own, number, number, own_number)
                where = self.module.definitions[own_number]["unit"]
                found += [(m, inner, where, own_number, number) for m in marks]
        return found

    def marked(self, number: int, name: str, method: int | None, marks: list, scope: _Scope) -> None:
        """Decorators of a method or field."""
        nodes = [self.expression(m.named_child(0), scope, number) for m in marks]
        where = self.module.definitions[number if method is None else method]
        if method is None:
            where.setdefault("field_marks", {})[name] = nodes
        else:
            where["marks"] = nodes

    def heritage(self, node, scope: _Scope, number: int) -> None:
        made = self.module.definitions[number]
        made["marks"] = [self.expression(c.named_child(0), scope, number)
                         for c in js_decorators(node)]
        bases, promised = [], []
        for part in node.named_children:
            if part.type != "class_heritage":
                continue
            for clause in part.named_children:
                if clause.type == "extends_clause":
                    bases.append(self.expression(clause.child_by_field_name("value"), scope, number))
                elif clause.type == "implements_clause":
                    promised += [self.type(c, scope, number) for c in clause.named_children]
                else:
                    bases.append(self.expression(clause, scope, number))
        made["bases"], made["promised"] = bases, promised

    def shaped(self, number: int, name: str, node, scope: _Scope) -> None:
        """A field of a class: its type, or else what it starts with."""
        type_, value = node.child_by_field_name("type"), node.child_by_field_name("value")
        if type_ is not None:
            self._field(number, name, self.type(type_, scope, number))
        if value is not None:
            self._field(number, name, self.expression(value, scope, number))

    def shape(self, node, scope: _Scope, number: int) -> None:
        made = self.module.definitions[number]
        if made["type"] == "type":
            made["value"] = self.type(node.child_by_field_name("value"), scope, -1)
        elif made["type"] == "interface":
            made["fields"] = {name: [value] for name, value in self.members(
                node.child_by_field_name("body"), scope, -1).items()}
            made["bases"] = [self.type(part, scope, -1) for clause in node.named_children
                             if clause.type == "extends_type_clause" for part in clause.named_children]
        else:
            body = node.child_by_field_name("body")
            made["fields"] = {self.text(part.child_by_field_name("name")).strip("\"'"): [
                self.expression(part.child_by_field_name("value"), scope, -1)]
                for part in body.named_children if part.type == "enum_assignment"}

    def members(self, body, scope: _Scope, this: int) -> dict[str, int]:
        found = {}
        for part in body.named_children if body is not None else ():
            name = part.child_by_field_name("name")
            if name is None:
                continue
            key = self.text(name).strip("\"'")
            if part.type == "property_signature":
                found[key] = self.type(part.child_by_field_name("type"), scope, this)
            elif part.type == "method_signature":
                found[key] = self.add("ft", self.type(
                    part.child_by_field_name("return_type"), scope, this))
        return found

    def assigned(self, node, scope: _Scope, unit: int, this: int, number: int | None = None) -> None:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        name = self.text(left)
        if left.type == "identifier":
            self.later(self.given_again, name, right, scope, this, node.parent.type == "expression_statement")
        elif left.type == "member_expression" and len(name) < 200:
            if re.fullmatch(r"(?:window|globalThis|self)\.[\w$]+", name):
                self.later(self.common, name.partition(".")[2], right, scope, this, number,
                           self.module.globals)
            elif left.child_by_field_name("object").type == "identifier" and re.fullmatch(r"[\w$]+\.[\w$]+", name) \
                    and not name.startswith(("module.", "exports.")):
                self.later(self.put, name, right, scope, this, number)
            elif name == "module.exports":
                self.later(self.common, "=", right, scope, this, number)
            elif name.startswith(("module.exports.", "exports.")):
                self.later(self.common, name.rpartition(".")[2], right, scope, this, number)
            elif name.startswith("this.") and name.count(".") == 1 and this >= 0 and number is None:
                self.later(self.field_given, this, name[5:], right, scope)
            elif number is not None and ".prototype." in name:
                self.later(self.prototype, name, scope, number)

    def listened(self, node, scope: _Scope, unit: int, this: int) -> None:
        """``button.onclick = save`` is ``button.addEventListener("click", save)``."""
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        if left.type == "member_expression" and (m := re.fullmatch(
                r"on([a-z]+)", self.text(left.child_by_field_name("property")))):
            called = self.add(".", self.expression(left.child_by_field_name("object"), scope, this), "addEventListener")
            line, given = left.end_point.row + 1, self.expression(right, scope, this)
            number = self.add("c", called, [self.add("s", m[1]), given], line)
            self.module.units[unit]["uses"].append([number, line, "call", "addEventListener"])
            if js_bare(right).type in JS_FUNCTIONS:  # no name in it is a use of its own
                self.module.units[unit]["uses"].append([given, line, "reference", ""])

    def common(self, name: str, node, scope: _Scope, this: int, number: int | None,
               into: dict[str, int] | None = None) -> None:
        """An export as Node.js used to write them, or a global name."""
        (self.module.exports if into is None else into)[name] = \
            self.expression(node, scope, this) if number is None else self.add("d", number)

    def put(self, name: str, node, scope: _Scope, this: int, number: int | None) -> None:
        """``root.App = ...`` where ``root`` is ``window``."""
        owner, _, name = name.partition(".")
        found = scope.find(owner)
        if found and found[0] == "v" and self._is_window(self.named(found)):
            self.common(name, node, scope, this, number, self.module.globals)

    def _is_window(self, number: int, depth: int = 0) -> bool:
        node = self.module.nodes[number]
        if node[0] == "g":
            return node[1] in ("window", "globalThis", "self")
        if node[0] == "v" and depth < 5:
            return any(self._is_window(n, depth + 1) for n in (
                *self.module.variables[node[1]][1], *self.handed.get(node[1], ())))
        return node[0] in ("?", "||") and depth < 5 and any(
            self._is_window(n, depth + 1) for n in (node[1] if node[0] == "?" else node[1:]))

    def called_here(self, unit: int, call, scope: _Scope, this: int) -> None:
        """``(function (root) { ... })(window)``"""
        given = [c for c in call.child_by_field_name("arguments").named_children if c.type != "comment"]
        for variable, part in zip(self.module.units[unit]["params"], given):
            self.handed.setdefault(variable, []).append(self.expression(part, scope, this))

    def prototype(self, name: str, scope: _Scope, number: int) -> None:
        owner, _, method = name.partition(".prototype.")
        if (found := scope.find(owner)) and found[0] == "d":
            self.module.definitions[found[1]].setdefault("members", {})[method] = number

    def given_again(self, name: str, node, scope: _Scope, this: int, statement: bool) -> None:
        found = scope.find(name)
        if statement and scope is not self.top and scope.names.get(name) == found and found \
                and found[0] == "v" and self.module.variables[found[1]][1]:
            # From here on it is only this: the statement is always run.
            _, _, type_, given = self.module.variables[found[1]]
            value = self.expression(node, scope, this)
            self.module.variables.append([name, [value], type_, given])
            scope.names[name] = "v", len(self.module.variables) - 1
            return
        if found and found[0] == "v" and len(self.module.variables[found[1]][1]) < 8:
            self.module.variables[found[1]][1].append(self.expression(node, scope, this))

    def field_given(self, number: int, name: str, node, scope: _Scope) -> None:
        fields = self.module.definitions[number].get("fields", {})
        if len(fields.get(name, ())) < 4:
            self._field(number, name, self.expression(node, scope, number))

    # --- expressions

    def named(self, found: tuple[str, int] | None, name: str = "") -> int:
        if found is None:
            return self.add("g", name)
        kind, number = found
        if kind == "i":
            return self.add("i", *self.links[number])
        return self.add("u") if kind == "u" else self.add(kind, number)

    def expression(self, node, scope: _Scope, this: int) -> int:
        node = js_bare(node)
        if node is None:
            return self.add("u")
        known = self.known.get((node.id, False))
        if known is None:
            known = self.known[node.id, False] = self._expression(node, scope, this)
        return known

    def _expression(self, node, scope: _Scope, this: int) -> int:
        kind = node.type

        def of(part) -> int:
            return self.expression(part, scope, this)

        def field_of(name: str) -> int:
            return of(node.child_by_field_name(name))

        if kind in ("identifier", "shorthand_property_identifier"):
            name = self.text(node)
            return self.named(scope.find(name), name)
        if kind == "string":
            return self.add("s", _unescaped(self.text(node)[1:-1]))
        if kind == "template_string":
            return self.add("t", [
                _unescaped(self.text(c)) if c.type in ("string_fragment", "escape_sequence")
                else of(c.named_child(0)) for c in node.named_children])
        if kind == "number":
            text = self.text(node)
            return self.add("n", int(text)) if text.isdecimal() else self.add("k")
        if kind in ("true", "false", "null", "undefined", "regex"):
            return self.add("k", self.text(node)[:300])
        if kind == "member_expression":
            return self.add(".", field_of("object"), self.text(node.child_by_field_name("property")))
        if kind == "subscript_expression":
            return self.add("x", field_of("object"), field_of("index"))
        if kind in _PLAIN_CALLS:
            called = node.child_by_field_name("function") or node.child_by_field_name("constructor")
            given = node.child_by_field_name("arguments")
            if called.type in ("import", "identifier") and called.text in (b"import", b"require") \
                    and given is not None and given.named_child_count \
                    and given.named_child(0).type == "string" \
                    and scope.find(self.text(called)) is None:
                return self.add("i", self.text(given.named_child(0))[1:-1], "*")
            parts = [] if given is None else [given] if given.type == "template_string" else [
                c for c in given.named_children if c.type != "comment"]
            return self.add("c" if kind == "call_expression" else "new", of(called),
                            [of(p) for p in parts], called.end_point.row + 1)
        if kind in _FUNCTIONS:
            number = self._number(node)
            return self.add("d", number) if number is not None else \
                self.add("f", self.units[node.id]) if node.id in self.units else self.add("u")
        if kind == "class":
            number = self._number(node)
            return self.add("u") if number is None else self.add("d", number)
        if kind == "object":
            found, spread = {}, []
            for part in node.named_children:
                if part.type == "spread_element":
                    spread.append(of(part.named_child(0)))
                elif part.type == "pair":
                    if key := js_key(part.child_by_field_name("key")):
                        found[key] = of(part.child_by_field_name("value"))
                elif part.type == "shorthand_property_identifier":
                    found[self.text(part)] = of(part)
                elif part.type == "method_definition":
                    found[self.text(part.child_by_field_name("name")).strip("\"'")] = of(part)
            return self.add("o", found, spread)
        if kind == "array":
            return self.add("a", [self.add("...", of(c.named_child(0))) if c.type == "spread_element" else of(c)
                                  for c in node.named_children if c.type != "comment"])
        if kind == "await_expression":
            return of(node.named_child(0))
        if kind == "ternary_expression":
            return self.add("?", [field_of("consequence"), field_of("alternative")])
        if kind == "binary_expression":
            sign = node.child_by_field_name("operator").type
            if sign == "??":
                return self.add("||", field_of("left"), field_of("right"))
            if sign in ("||", "&&", "===", "==", "!==", "!="):
                return self.add({"=": "eq", "!": "ne"}.get(sign[0], sign),
                                field_of("left"), field_of("right"))
            if sign == "+":
                return self.add("+", field_of("left"), field_of("right"))
            return self.add("k")
        if kind == "unary_expression" and node.child_by_field_name("operator").type == "!":
            return self.add("not", field_of("argument"))
        if kind == "assignment_expression":
            number = self.defined.get(node.id)
            return self.add("d", number) if number is not None else field_of("right")
        if kind == "sequence_expression":
            return of(node.named_children[-1])
        if kind in ("this", "super"):
            return self.add(kind, this)
        if kind in ("jsx_element", "jsx_self_closing_element", "jsx_opening_element"):
            tag = node.child_by_field_name("open_tag") if kind == "jsx_element" else node
            name = tag.child_by_field_name("name")
            if name is None:
                return self.add("k")
            text = self.text(name)
            given = {}
            for part in tag.children_by_field_name("attribute"):
                if part.type == "jsx_attribute":
                    value = part.named_child(1) if part.named_child_count > 1 else None
                    if value is not None and value.type == "jsx_expression":
                        value = value.named_child(0) if value.named_child_count else None
                    given[self.text(part.named_child(0))] = of(value)
            what = self.add("s", text) if name.type == "identifier" and text[:1].islower() \
                else of(name)
            if kind == "jsx_element":
                inside = _inside(node)
                given["#children"] = self.add("a", [of(c) for c in inside if c.type != "jsx_text"])
                if any(name.startswith("on") for name in given):  # what is written on a button
                    said = " ".join(self.text(c).strip() for c in inside if c.type in ("jsx_text", "string"))
                    given["#text"] = self.add("s", " ".join(said.replace('"', "'").split()).strip("' ")[:40])
            return self.add("j", what, given, name.end_point.row + 1)
        return self.add("u")

    def _number(self, node) -> int | None:
        """The definition a function or class is the value of."""
        while node is not None:
            if node.id in self.defined:
                return self.defined[node.id]
            node = node.parent
            if node is None or node.type not in (
                    "parenthesized_expression", "as_expression", "satisfies_expression", "pair",
                    "non_null_expression", "variable_declarator", "assignment_expression",
                    "export_statement", "public_field_definition", "field_definition"):
                return None
        return None

    # --- types

    def type(self, node, scope: _Scope, this: int) -> int:
        while node is not None and node.type in ("type_annotation", "parenthesized_type",
                                                 "readonly_type", "optional_type", "rest_type"):
            node = node.named_child(0)
        if node is None:
            return self.add("u")
        known = self.known.get((node.id, True))
        if known is None:
            known = self.known[node.id, True] = self._type(node, scope, this)
        return known

    def _type(self, node, scope: _Scope, this: int) -> int:
        kind = node.type
        if kind == "type_identifier" or kind == "identifier":
            name = self.text(node)
            return self.add("of", self.named(scope.find(name), name), [])
        if kind == "nested_type_identifier":
            name = node.child_by_field_name("module")
            base = self.named(scope.find(self.text(name)), self.text(name)) \
                if name.type == "identifier" else self.add("u")
            return self.add("of", self.add(".", base, self.text(node.child_by_field_name("name"))), [])
        if kind == "generic_type":
            name = node.child_by_field_name("name")
            text = self.text(name)
            given = node.child_by_field_name("type_arguments")
            parts = [self.type(c, scope, this) for c in given.named_children] if given else []
            if scope.find(text) is None and parts:
                if text in _SAME:
                    return parts[0]
                if text in _LISTS:
                    return self.add("list", parts[0])
                if text in ("Record", "Map", "WeakMap"):
                    return self.add("list", parts[-1])
                if text == "ReturnType":
                    return self.add("c", parts[0], [], node.start_point.row + 1)
            base = self.type(name, scope, this)
            self.module.nodes.append(["of", self.module.nodes[base][1], parts]
                                     if self.module.nodes[base][0] == "of" else ["u"])
            return len(self.module.nodes) - 1
        if kind == "array_type":
            return self.add("list", self.type(node.named_child(0), scope, this))
        if kind in ("union_type", "intersection_type"):
            return self.add("?", [self.type(c, scope, this) for c in node.named_children])
        if kind == "object_type":
            return self.add("o", self.members(node, scope, this), [])
        if kind == "function_type":
            return self.add("ft", self.type(node.child_by_field_name("return_type"), scope, this))
        if kind == "type_query" and node.named_child_count:
            return self.expression(node.named_child(0), scope, this)
        if kind == "literal_type" and node.named_child_count and node.named_child(0).type == "string":
            return self.expression(node.named_child(0), scope, this)
        return self.add("k") if kind == "predefined_type" else self.add("u")


def _parameters(node) -> list:
    given = node.child_by_field_name("parameters")
    return [c for c in given.named_children if c.type != "comment"] if given is not None else []


def _leaves(node) -> bool:
    """Whether a statement ends the function or the round of a loop."""
    if node.type == "statement_block":
        last = [c for c in node.named_children if c.type != "comment"][-1:]
        return bool(last) and _leaves(last[0])
    return node.type in ("return_statement", "throw_statement", "continue_statement")


def _types_around(node) -> list:
    """Of ``value satisfies Type`` the type."""
    found, inner = [], js_bare(node)
    while node is not None and node != inner:
        named = [c for c in node.named_children if c.type != "comment"]
        value = named[-1] if node.type == "type_assertion" else named[0]
        found += [c for c in named if c != value]
        node = value
    return found


def _declared_in(node) -> list:
    """The declarations in ``declare global { ... }``."""
    body = next((c for c in node.named_children if c.type == "statement_block"), None)
    return [] if body is None else [
        d for c in body.named_children for d in (
            c.named_children if c.type in ("lexical_declaration", "variable_declaration",
                                           "export_statement") else [c])
        if d.child_by_field_name("name") is not None]


def _names_in(pattern) -> list:
    """The names a pattern declares."""
    found, work = [], [pattern] if pattern is not None else []
    while work:
        node = work.pop()
        if node is None:
            continue
        if node.type in ("identifier", "shorthand_property_identifier_pattern"):
            found.append(node)
        elif node.type in ("assignment_pattern", "object_assignment_pattern"):
            work.append(node.child_by_field_name("left"))
        elif node.type == "pair_pattern":
            work.append(node.child_by_field_name("value"))
        elif node.type in _PATTERNS:
            work += reversed(node.named_children)
    return found


def _unescaped(text: str) -> str:
    if "\\" not in text:
        return text
    return text.replace("\\n", "\n").replace("\\t", "\t").replace("\\`", "`") \
        .replace('\\"', '"').replace("\\'", "'").replace("\\\n", "")


def read_module(parsed: ParsedCode) -> TsModule:
    return _Reader(parsed).read(parsed.root)


def _inside(node) -> list:
    """The elements and texts right inside an element, also those that
    code in it picks."""
    found, work = [], node.named_children[:0:-1]
    while work:
        part = work.pop()
        if part.type in ("jsx_element", "jsx_self_closing_element", "jsx_text"):
            found.append(part)
        elif part.type == "string":
            found.append(part)
        elif part.type != "jsx_closing_element" and len(found) < 500:
            work += reversed(part.named_children)
    return found
