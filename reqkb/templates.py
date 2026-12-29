"""Templates of Django, read as if they were Python.

A template becomes a class: ``{% extends %}`` is its base, each block a
method, and the text around the blocks the method ``render``. What a
name of the template stands for is asked of ``self`` (values.py), so
that a template many views share is read for each of them. The lines are
those of the template.
"""

from __future__ import annotations

import ast
import copy
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from functools import cached_property
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from .values import Key, Project, Value

RENDER = "render"
BLOCKS = "blocks"  # in place of it with {% extends %}: only for a base that is not there
TEMPLATE, INCLUDED, TAG, FILTER, SHOWN = "_template", "_included", "_tag", "_filter", "_shown"
_TOKEN = re.compile(r"\{%(.*?)%\}|\{\{(.*?)\}\}|\{#.*?#\}")
# A text, or anything up to a space outside of one.
_WORD = re.compile(r"""(?:[^\s"']*(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')[^\s"']*)+|\S+""")
_PART = re.compile(r"""\|(\w+)(?::(_\(\s*)?("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|[\w.+-]+)\)?)?""")
_FIRST = re.compile(r"""\s*(?:_\(\s*)?("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|[\w.@+-]+)\)?""")
_OPERATORS = {"and", "or", "not", "in", "is", "==", "!=", "<", ">", "<=", ">=", "=", "(", ")"}
# What a query is asked, which a template does without brackets.
_ASKED = {"all", "count", "exists", "first", "last"}
# Tags that read nothing a table could be behind.
_PLAIN = {"load", "csrf_token", "static", "now", "lorem", "templatetag", "debug", "trans", "translate",
          "get_current_language", "get_available_languages", "get_static_prefix", "get_media_prefix",
          "autoescape", "endautoescape", "spaceless", "endspaceless", "else", "empty", "plural"}
# Those that only pass on what they are given.
_PASSING = {"url", "cycle", "firstof", "widthratio", "ifchanged", "regroup", "resetcycle", "cache", "get_language_info",
            "localize", "localtime", "timezone", "language", "blocktrans", "blocktranslate", "filter", "querystring"}


def is_template(path: str) -> bool:
    """Whether Django finds a file as a template, by where it is."""
    return "templates" in path.split("/")[:-1] and path.endswith((".html", ".htm", ".txt", ".xml", ".svg", ".js"))


def as_module(path: str, text: str) -> ast.Module:
    """The template as a module that has one class."""
    return _Reader(path, text).module()


class _Method:
    """What is written between two tags, for now a flat list."""

    def __init__(self, name: str, line: int) -> None:
        self.name, self.line, self.end = name, line, line
        self.body: list[ast.stmt] = []


class _Reader:
    def __init__(self, path: str, text: str) -> None:
        self.name = path.rpartition("/")[2]
        self.lines = text.count("\n") + 1
        self.tokens = list(self._tokens(text))
        self.base: ast.expr | None = None
        self.base_line = 1
        self.methods = {RENDER: _Method(RENDER, 1)}
        self.methods[RENDER].end = self.lines
        self.inside = [self.methods[RENDER]]
        self.bodies = [self.methods[RENDER].body]
        self.names: list[set[str]] = [set()]  # of loops and {% with %}
        # What gave them: a loop, or a name with its value.
        self.bound: list[list[ast.For | tuple[str, ast.expr]]] = [[]]
        self.line = 1
        self.loaded: list[str] = []  # libraries of tags

    def _tokens(self, text: str) -> Iterator[tuple[int, str, str]]:
        line, at, until = 1, 0, ""
        for found in _TOKEN.finditer(text):
            line += text.count("\n", at, found.start())
            at = found.start()
            tag, shown = found.groups()
            if tag is not None:
                name, _, rest = tag.strip().partition(" ")
                if until:
                    until = "" if name == until else until
                elif name in ("comment", "verbatim"):
                    until = "end" + name
                elif name:
                    yield line, name, rest.strip()
            elif shown is not None and not until:
                yield line, "", shown

    # --- making nodes ---------------------------------------------------

    def _me(self) -> ast.expr:
        return ast.Name("self", ast.Load())

    def _of_me(self, name: str) -> ast.expr:
        return ast.Attribute(self._me(), name, ast.Load())

    def _call(self, name: str, /, *given: ast.expr, **named: ast.expr) -> ast.Call:
        return ast.Call(ast.Name(name, ast.Load()), list(given), [ast.keyword(k, v) for k, v in named.items()])

    def _add(self, node: ast.expr | ast.stmt) -> None:
        self.bodies[-1].append(self._placed(node if isinstance(node, ast.stmt) else ast.Expr(node)))

    def _placed(self, node: ast.stmt) -> ast.stmt:
        node.lineno = node.end_lineno = self.line
        node.col_offset = node.end_col_offset = 0
        return ast.fix_missing_locations(node)

    def _known(self, name: str) -> bool:
        return any(name in names for names in self.names)

    def _path(self, text: str) -> ast.expr:
        """``plan.meals.all``."""
        if text[0] in "\"'":
            return ast.Constant(text[1:-1])
        first, *rest = text.split(".")
        if not first.isidentifier():
            return ast.Constant(None)
        if self._known(first):
            node: ast.expr = ast.Name(first, ast.Load())
        elif first in ("True", "False", "None", "forloop"):
            return ast.Constant(None)
        elif first == "block" and rest == ["super"]:
            return ast.Call(ast.Attribute(ast.Call(ast.Name("super", ast.Load()), [], []),
                                          self.inside[-1].name, ast.Load()), [], [])
        elif first in ("user", "perms"):
            node = ast.Attribute(self._of_me("request"), "user", ast.Load())
            if first == "perms":
                return ast.Call(ast.Attribute(node, "has_perm", ast.Load()), [], [])
        else:
            node = self._of_me(first)
        for part in rest:
            if not part.isidentifier():
                node = ast.Subscript(node, ast.Constant(0), ast.Load())
                continue
            node = ast.Attribute(node, part, ast.Load())
            if part in _ASKED:
                node = ast.Call(node, [], [])
        return node

    def _value(self, text: str) -> ast.expr:
        """``plans|first|title:"x"``."""
        found = _FIRST.match(text)
        if not found:
            return ast.Constant(None)
        node = self._path(found[1])
        for name, _, given in _PART.findall(text, found.end()):
            if name in ("first", "last"):
                node = ast.Subscript(node, ast.Constant(0), ast.Load())
            else:
                node = self._call(FILTER, ast.Constant(name), node, *([self._path(given)] if given else []))
        return node

    def _named(self, words: list[str]) -> dict[str, ast.expr]:
        return {name: self._value(value) for word in words
                for name, sign, value in [word.partition("=")] if sign and value and name.isidentifier()}

    def _bind(self, name: str, value: ast.expr) -> None:
        self._add(ast.Assign([ast.Name(name, ast.Store())], value))
        self.names[-1].add(name)
        self.bound[-1].append((name, value))

    def _again(self, body: list[ast.stmt]) -> list[ast.stmt]:
        """Gives a block, which is a method of its own, the names of the
        ``with`` and ``for`` around it; where its content goes."""
        for one in [one for bound in self.bound for one in bound]:
            if isinstance(one, ast.For):
                node = ast.For(copy.deepcopy(one.target), copy.deepcopy(one.iter), [ast.Pass()], [])
            else:
                node = ast.Assign([ast.Name(one[0], ast.Store())], copy.deepcopy(one[1]))
            body.append(self._placed(node))
            if isinstance(node, ast.For):
                body = node.body
        return body

    # --- tags -------------------------------------------------------------

    def module(self) -> ast.Module:
        opened: list[str] = []  # the tags that wait for their end
        for self.line, name, rest in self.tokens:
            if not name:
                self._add(self._call(SHOWN, self._value(rest)))
                continue
            words = _WORD.findall(rest)
            if name.startswith("end"):
                if name.removeprefix("end") in opened:
                    while opened and opened[-1] != name.removeprefix("end"):
                        self._close(opened.pop())
                    self._close(opened.pop())
            elif self._opens(name, words):
                opened.append(name)
        while opened:
            self._close(opened.pop())
        if self.base:
            self.methods[RENDER].name = BLOCKS
        methods = [self._method(one) for one in self.methods.values()]
        self.line = self.base_line
        class_ = ast.ClassDef(self.name, [self.base] if self.base else [], [], methods, [], **_TYPES)
        self._placed(class_)
        class_.lineno, class_.end_lineno = 1, self.lines
        module = ast.Module([class_], [])
        module.loaded = self.loaded
        return module

    def _method(self, one: _Method) -> ast.stmt:
        self.line = one.line
        given = ast.arguments([], [ast.arg("self")], None, [], [], None, [])
        node = ast.FunctionDef(one.name, given, one.body or [ast.Pass()], [], None, **_TYPES)
        self._placed(node)
        node.end_lineno = one.end
        return node

    def _opens(self, name: str, words: list[str]) -> bool:
        """Takes in a tag; gives whether an end belongs to it."""
        if name == "block" and words:
            one = _Method(f"block {words[0]}", self.line)
            self._add(ast.Call(self._of_me(one.name), [], []))
            self.methods[one.name] = one
            self.inside.append(one)
            self.bodies.append(self._again(one.body))
            self.names.append(set())
            self.bound.append([])
            return True
        if name == "load":  # some libraries, or: some tags from a library
            self.loaded += [word.rpartition(".")[2] for word in (words[-1:] if "from" in words else words)]
        elif name == "extends" and words:
            self.base, self.base_line = self._call(TEMPLATE, self._value(words[0])), self.line
        elif name == "include" and words:
            alone = "only" in words[1:]  # sees none of the names here
            seen = {} if alone else {n: ast.Name(n, ast.Load()) for names in self.names for n in sorted(names)}
            self._add(self._call(INCLUDED, self._value(words[0]), self._me(), *([ast.Constant("only")] if alone else []),
                                 **seen | self._named(words[1:])))
        elif name == "for" and "in" in words:
            at = words.index("in")
            names = re.findall(r"\w+", " ".join(words[:at]))
            over = self._value(words[at + 1]) if len(words) > at + 1 else ast.Constant(None)
            target = ast.Name(names[0], ast.Store()) if len(names) == 1 else ast.Tuple(
                [ast.Name(n, ast.Store()) for n in names], ast.Store())
            loop = ast.For(target, over, [ast.Pass()], [])
            self._add(loop)
            self.bodies.append(loop.body)
            self.names.append(set(names))
            self.bound.append([loop])
            return True
        elif name in ("if", "elif"):
            for word in words:
                for part in [word] if word[0] in "\"'" else word.strip("()").split():
                    if part not in _OPERATORS:
                        self._add(self._value(part))
            return name == "if"
        elif name == "with":
            self.names.append(set())
            self.bound.append([])
            if "as" in words[1:]:
                self._bind(words[-1], self._value(words[0]))
            for one, value in self._named(words).items():
                self._bind(one, value)
            return True
        elif name in _PASSING or name not in _PLAIN:
            self._other(name, words)
        return False

    def _other(self, name: str, words: list[str]) -> None:
        """A tag of the project, or one that is given something."""
        into = ""
        if len(words) > 1 and words[-2] == "as" and words[-1].isidentifier():
            into, words = words[-1], words[:-2]
        given = [self._value(word) for word in words if not re.match(r"\w+=", word)
                 and word not in ("as", "with", "and", "by", "count", "trimmed", "noop", "asvar", "context")]
        node = self._call(TAG, ast.Constant(name), self._me(), *given, **self._named(words))
        if into:
            self._bind(into, node)
        else:
            self._add(node)

    def _close(self, name: str) -> None:
        if name == "block":
            self.inside.pop().end = self.line
        if name in ("block", "for"):
            self.bodies.pop()
        if name in ("block", "for", "with"):
            self.names.pop()
            self.bound.pop()


# From Python 3.12 on, definitions have these too.
_TYPES = {"type_params": []} if "type_params" in ast.ClassDef._fields else {}


# --- what templates are given ---------------------------------------------------

_MAX_INSIDE = 6  # templates included by templates included by ...
_RENDERING = {"render", "render_to_string", "TemplateResponse", "SimpleTemplateResponse"}
_NO_REQUEST = {"render_to_string", "SimpleTemplateResponse"}  # those that are given the template first
# What Django marks as changing data: a template does not call it.
_OF_ROW = {"save", "asave", "save_base", "delete", "adelete"}
_OF_ROWS = {"delete", "adelete", "create", "acreate", "update", "aupdate", "bulk_create", "abulk_create", "bulk_update",
            "abulk_update", "get_or_create", "aget_or_create", "update_or_create", "aupdate_or_create"}
# Filters that give what they are given, or a part of it.
_KEEPING = {"default", "default_if_none", "dictsort", "dictsortreversed", "slice", "random", "safe"}
_VIEWS = "django/views/generic/base.py"
_SUFFIXES = {"DetailView": "_detail", "ListView": "_list", "CreateView": "_form", "UpdateView": "_form",
             "DeleteView": "_confirm_delete"}


class Tag(NamedTuple):
    """A function that a project registers for its templates."""

    kind: str  # simple_tag, inclusion_tag, filter or tag
    function: Value
    template: ast.expr | None
    context: bool  # given before what the template gives
    library: str


class Pages:
    """The templates of a project, with who renders them and what each
    of their names stands for then."""

    def __init__(self, project: Project, paths: Iterable[str]) -> None:
        self.project, self.paths = project, frozenset(paths)
        self._stores: dict[str, dict[str, list[tuple[ast.Name, ast.expr | None, ast.expr]]]] = {}

    def __contains__(self, path: str) -> bool:
        return path in self.paths

    @cached_property
    def _by_name(self) -> dict[str, str]:
        found: dict[str, str] = {}
        for path in sorted(self.paths):
            parts = path.split("/")
            for at, part in enumerate(parts[:-1]):
                if part == "templates":
                    found.setdefault("/".join(parts[at + 1:]), path)
        return found

    @cached_property
    def tags(self) -> dict[str, list[Tag]]:
        """Tags and filters by name, whatever library they are in."""
        project, found = self.project, defaultdict(list)
        kinds = ("simple_tag", "inclusion_tag", "filter", "tag", "simple_block_tag")

        def add(call: ast.expr, function: Value, name: str, path: str) -> None:
            given = call.args if isinstance(call, ast.Call) else []
            named = {k.arg: k.value for k in call.keywords} if isinstance(call, ast.Call) else {}
            kind = tail(call.func if isinstance(call, ast.Call) else call)
            template = named.get("filename", next(iter(given), None)) if kind == "inclusion_tag" else None
            for node in (named.get("name"), *(given[:1] if kind in ("filter", "tag") else ())):
                if texts := project.texts(node, path):
                    name = texts[0]
            context = named.get("takes_context")
            found[name].append(Tag(kind, function, template,
                                   isinstance(context, ast.Constant) and context.value is True,
                                   path.rpartition("/")[2].removesuffix(".py")))

        for path, file in project.files.items():
            if path in project.outside or path in self:
                continue
            for index, (_, node, _) in enumerate(file.definitions):
                for one in node.decorator_list:
                    called = one.func if isinstance(one, ast.Call) else one
                    if isinstance(called, ast.Attribute) and called.attr in kinds:
                        add(one, project.function(path, index), node.name, path)
            for call in file.calls:  # register.filter("name", function)
                if isinstance(call.func, ast.Attribute) and call.func.attr in ("filter", "tag", "simple_tag") \
                        and tail(call.func.value) == "register":
                    for part in call.args[:2]:
                        for value in project.eval(part, path) if not isinstance(part, ast.Constant) else ():
                            if project.is_function(value):
                                add(call, value, tail(part), path)
        return found

    def _made(self, path: str, call: ast.Call, template: str) -> Value:
        """A template as it is for one call that renders it."""
        project, inside, outer = self.project, 0, self.project.me
        while outer and outer[2] and outer[0] in self:
            if outer[0] == template:  # includes itself
                return project.instance(template, 0, ())
            inside, outer = inside + 1, outer[2][2]
        made = (path, project.files[path].call_index[call], project.me) if inside < _MAX_INSIDE else ()
        return project.instance(template, 0, made)

    def rendered(self, call: ast.Call, path: str) -> list[Value]:
        """The templates a call renders."""
        project = self.project
        if not self.paths:
            return []
        name, names = tail(call.func), []
        if path in self:
            if name == INCLUDED:
                names = self._texts(call.args[0], path)
            elif name == TAG:
                names = [text for tag in self._registered(call, path) if tag.template is not None
                         for text in project.texts(tag.template, tag.function.path) or ()]
        elif path == _VIEWS:
            names = self._of_view(project.instance(*project.me)) if name == RENDER and project.me else []
        elif path not in project.outside and name in _RENDERING:
            if (loaded := self._loaded(call, path)) is not None:
                names = self._texts(loaded.args[0], path) if loaded.args else []
            elif self._is_django(call, path):
                at = 0 if name in _NO_REQUEST else 1
                given = call.args[at:at + 1] or [k.value for k in call.keywords if k.arg in ("template_name", "template")]
                names = [text for part in given for text in self._texts(part, path)]
        return [self._made(path, call, self._by_name[text]) for text in dict.fromkeys(names) if text in self._by_name]

    def _is_django(self, call: ast.Call, path: str) -> bool:
        return any(value.path.startswith("django/") and value.path in self.project.outside
                   or value.kind == "ext" and value.package == "django"
                   for value in self.project.eval(call.func, path))

    def _loaded(self, call: ast.Call, path: str) -> ast.Call | None:
        """``get_template(name)`` in ``get_template(name).render(...)``."""
        if tail(call.func) != RENDER or not isinstance(call.func, ast.Attribute):
            return None
        node, where = self.project.alias(call.func.value, path)
        return node if isinstance(node, ast.Call) and tail(node.func) in ("get_template", "select_template") \
            and self._is_django(node, where) else None

    def calls(self, function: Value) -> bool:
        """Whether a template calls a function it names: not one that is
        marked as changing data, or as not to be called."""
        project = self.project
        qualname, node, in_class = project.files[function.path].definitions[function.index]
        if not in_class:
            return True
        owner = function.path, project.files[function.path].top.get(qualname.rpartition(".")[0], -1)
        if owner[1] < 0:
            return True
        inherited, others = project.bases(owner)
        names = [base for base in others if base.startswith("django.db.models.")] + [
            project.qualname(key) for key in inherited if key[0].startswith("django/db/models/")]
        # Django gives its mark to what overrides a method of such a class.
        if names and node.name in (_OF_ROW if any(name.endswith("Model") for name in names) else _OF_ROWS):
            return False

        def marked(key: Key, kinds: tuple[str, ...]) -> bool:
            return any(isinstance(part, ast.Assign) and isinstance(part.value, ast.Constant) and part.value.value is True
                       and any(isinstance(to, ast.Attribute) and to.attr in kinds and tail(to.value) == node.name
                               for to in part.targets) for part in project.node(key).body)

        return not marked(owner, ("alters_data", "do_not_call_in_templates")) and not (
            names and any(marked(key, ("alters_data",)) for key in inherited))

    def _texts(self, node: ast.expr, path: str) -> list[str]:
        """The names of templates a node stands for: of a list, those
        of the first one that is there."""
        node, path = self.project.alias(node, path)
        if not isinstance(node, (ast.List, ast.Tuple)):
            return self.project.texts(node, path) or []
        return next((texts for part in node.elts if (texts := self.project.texts(part, path) or [])
                     and any(text in self._by_name for text in texts)), [])

    def _of_view(self, view: Value) -> list[str]:
        """The templates of a class-based view."""
        project = self.project
        for value in project.attribute(view, "get_template_names"):
            if project.is_function(value) and value.path not in project.outside:
                with project.running_for(value.made):
                    returned = project.files[value.path].returned[project.node(value.key)]
                    if names := [text for part in returned for text in self._texts(part, value.path)]:
                        return names
        for part, path in project.given(view, "template_name"):
            if names := self._texts(part, path):
                return names
        suffixes = [suffix for key in project.bases(view.key)[0] if key[0] in project.outside
                    if (suffix := _SUFFIXES.get(project.qualname(key)))]
        for part, path in project.given(view, "template_name_suffix"):
            suffixes = project.texts(part, path) or suffixes
            break
        return [f"{app}/{model}{suffixes[0]}" + ".html" for app, model in self._models(view)] if suffixes else []

    def _models(self, view: Value) -> list[tuple[str, str]]:
        """The app and the name of the model a view is about."""
        project = self.project
        keys = [v.key for v in project.attribute(view, "model") if project.is_class(v)] or [
            v.key for made in project.attribute(view, "get_queryset") for v in project.called(made) if v.kind == "rows"]
        return [(app_of(key[0]), project.qualname(key).rpartition(".")[2].lower())
                for key in sorted(set(keys)) if key[0] in project.files]

    # --- names of a template ----------------------------------------------

    def context(self, page: Value, name: str) -> Iterable[Value]:
        """What a name stands for in a template, for who renders it."""
        if not page.made or page.made[0] in self and not page.made[2]:
            return ()
        project, (path, index, me) = self.project, page.made
        call = project.files[path].calls[index]
        with project.running_for(me):
            if path == _VIEWS:
                return self._view_gives(project.instance(*me), name)
            if path not in self:
                given = [k.value for k in call.keywords if k.arg == "context"]
                at = 0 if self._loaded(call, path) else 1 if tail(call.func) in _NO_REQUEST else 2
                return {v for part in given or call.args[at:at + 1] for v in self._entry(part, path, name)}
            if tail(call.func) == INCLUDED:
                if given := [k.value for k in call.keywords if k.arg == name]:
                    return project.eval(given[0], path)
                if len(call.args) > 2:  # only
                    return ()
                return project.attribute(project.instance(*me), name)
            return {v for tag in self._registered(call, path) for v in self._tag_gives(tag, call, path, name)}

    def _tag_gives(self, tag: Tag, call: ast.Call, path: str, name: str) -> Iterator[Value]:
        """What an inclusion_tag returns, for what it was given."""
        project, function = self.project, self.project.node(tag.function.key)
        file = project.files[tag.function.path]
        plain = [*function.args.posonlyargs, *function.args.args][tag.context:]
        with project.running_for(()):
            entries = [entry for part in file.returned[function] for entry in self._entries(part, file.path, name)]
            for node, where in entries:
                yield from project.eval(node, where)
        for node, _ in entries:
            for arg in file.names.bindings(node) if isinstance(node, ast.Name) else ():
                if arg in plain:
                    given = call.args[2:][plain.index(arg):][:1] or [
                        k.value for k in call.keywords if k.arg == arg.arg]
                    for part in given:
                        yield from project.eval(part, path)

    def _view_gives(self, view: Value, name: str) -> set[Value]:
        """The context of a class-based view."""
        project = self.project
        if name == "view":
            return {view}
        found: set[Value] = set()
        for value in project.attribute(view, "get_context_data"):
            if project.is_function(value) and value.path not in project.outside:
                found |= self._returned(value, name, set())
        for owner in project.bases(view.key)[0]:
            if owner[0] in project.outside:
                continue
            for index in project.class_of(owner).methods.values():
                for call in ast.walk(project.node((owner[0], index))):
                    if isinstance(call, ast.Call) and tail(call.func) in ("get_context_data", "render_to_response"):
                        with project.running_for((*view.key, view.made)):
                            for part in [k.value for k in call.keywords if k.arg == name]:
                                found |= project.eval(part, owner[0])
                            for part in call.args[:1]:
                                found |= self._entry(part, owner[0], name)
        for part, path in project.given(view, "extra_context"):
            found |= self._entry(part, path, name)
        if found:
            return found
        if name == "form":
            return {v for made in project.attribute(view, "get_form") for v in project.called(made)}
        called = {text for part, path in project.given(view, "context_object_name")
                  for text in project.texts(part, path) or ()}
        models = {model for _, model in self._models(view)}
        for kept, own in (("object", models), ("object_list", {f"{model}_list" for model in models})):
            if name == kept or name in own or name in called:
                found |= project.attribute(view, kept)
        return found

    def _returned(self, function: Value, name: str, seen: set) -> set[Value]:
        """An entry of the dictionary a function returns."""
        project = self.project
        if function.runs in seen:
            return set()
        with project.running_for(function.made):
            return {v for part in project.files[function.path].returned[project.node(function.key)]
                    for v in self._entry(part, function.path, name, seen | {function.runs})}

    def _entry(self, node: ast.expr, path: str, name: str, seen: set = frozenset()) -> set[Value]:
        """An entry of a dictionary, wherever it was put there."""
        project = self.project
        found = {v for part, where in self._entries(node, path, name) for v in project.eval(part, where)}
        for call in self._sources(node, path):
            for value in project.eval(call.func, path):
                if project.is_function(value) and value.path not in project.outside:
                    found |= self._returned(value, name, set(seen))
        return found

    def _parts(self, node: ast.expr, path: str) -> Iterator[ast.expr]:
        """Everything a dictionary is put together from."""
        work, seen, names = [node], set(), self.project.files[path].names
        while work:
            part = work.pop()
            if part in seen:
                continue
            seen.add(part)
            yield part
            if isinstance(part, ast.Dict):
                work += [value for key, value in zip(part.keys, part.values) if key is None]
            elif isinstance(part, ast.BinOp):
                work += [part.left, part.right]
            elif isinstance(part, ast.IfExp):
                work += [part.body, part.orelse]
            elif isinstance(part, ast.Call) and tail(part.func) in ("RequestContext", "Context", "dict", "copy"):
                work += part.args
            elif isinstance(part, ast.Name):
                bindings = names.bindings(part)
                work += [b for b in bindings if isinstance(b, ast.expr) and not (
                    isinstance(b, ast.Name) and not isinstance(b.ctx, ast.Load))]
                for target, key, value in self._stored(path).get(part.id, ()):
                    if key is None and names.bindings(target) == bindings:  # context.update(...)
                        work.append(value)

    def _entries(self, node: ast.expr, path: str, name: str) -> Iterator[tuple[ast.expr, str]]:
        names = self.project.files[path].names
        for part in self._parts(node, path):
            if isinstance(part, ast.Dict):
                for key, value in zip(part.keys, part.values):
                    if isinstance(key, ast.Constant) and key.value == name:
                        yield value, path
            elif isinstance(part, ast.Call):
                yield from ((k.value, path) for k in part.keywords if k.arg == name)
            elif isinstance(part, ast.Name):
                for target, key, value in self._stored(path).get(part.id, ()):
                    if isinstance(key, ast.Constant) and key.value == name \
                            and names.bindings(target) == names.bindings(part):
                        yield value, path

    def _sources(self, node: ast.expr, path: str) -> list[ast.Call]:
        return [part for part in self._parts(node, path) if isinstance(part, ast.Call)]

    def _stored(self, path: str) -> dict[str, list[tuple[ast.Name, ast.expr | None, ast.expr]]]:
        """``context["name"] = value`` and ``context.update(...)``."""
        if path not in self._stores:
            found = self._stores[path] = defaultdict(list)
            for part in ast.walk(self.project.files[path].tree):
                if isinstance(part, ast.Assign):
                    for target in part.targets:
                        if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
                            found[target.value.id].append((target.value, target.slice, part.value))
                elif isinstance(part, ast.Call) and isinstance(part.func, ast.Attribute) \
                        and part.func.attr == "update" and isinstance(part.func.value, ast.Name):
                    base = part.func.value
                    found[base.id] += [(base, None, given) for given in part.args[:1]]
                    found[base.id] += [(base, ast.Constant(k.arg), k.value) for k in part.keywords if k.arg]
        return self._stores[path]

    # --- what the calls of a template give ----------------------------------

    def called(self, node: ast.Call, path: str) -> Iterable[Value] | None:
        """What a tag, filter or the like gives; None for other calls."""
        project, name = self.project, node.func.id if isinstance(node.func, ast.Name) else ""
        if name == TEMPLATE:
            return [project.function(self._by_name[text], 0) for text in self._texts(node.args[0], path)[:1]
                    if text in self._by_name and self._by_name[text] != path]
        if name in (TAG, FILTER):
            tags = self._registered(node, path)
            found = {v for tag in tags if tag.kind != "inclusion_tag" for v in project.called(tag.function)}
            if not tags and name == FILTER and node.args[0].value in _KEEPING:
                found |= {v for part in node.args[1:] for v in project.eval(part, path)}
            return found
        return () if name in (INCLUDED, SHOWN) else None

    def _registered(self, node: ast.Call, path: str) -> list[Tag]:
        """The tags or filters of that name: from the library that the
        template loads last, if more than one has it."""
        found = [tag for tag in self.tags.get(node.args[0].value, ())
                 if (tag.kind == "filter") == (node.func.id == FILTER)]
        for library in reversed(self.project.files[path].tree.loaded):
            if one := [tag for tag in found if tag.library == library]:
                return one
        return found

    def runs(self, node: ast.Call, path: str) -> Iterator[Value]:
        """The functions of the project that a tag, a filter or showing
        an object runs."""
        project, name = self.project, tail(node.func)
        if name in (TAG, FILTER):
            for tag in self._registered(node, path):
                yield tag.function
                if tag.kind == "tag":  # gives a node, which renders
                    for made in project.called(tag.function):
                        yield from (v for v in project.attribute(made, RENDER) if project.is_function(v))
        elif name == SHOWN:
            for value in project.eval(node.args[0], path):
                if value.kind == "instance" and value.path in project.files and value.path not in self:
                    yield from (v for v in project.attribute(value, "__str__") if project.is_function(v))


def app_of(path: str) -> str:
    """The app of Django that a file with models belongs to."""
    parts = path.removesuffix(".py").split("/")
    return parts[parts.index("models") - 1] if "models" in parts[1:] else parts[-2:][0]


def tail(node: ast.expr) -> str:
    """The last part of a dotted name; "" if it is none."""
    if isinstance(node, ast.Subscript):
        return tail(node.value)
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""
