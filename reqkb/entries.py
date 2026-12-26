"""What starts code besides an HTTP request: schedules, background
tasks, message consumers and commands (docs/chain.md).

Only declarations of known libraries count. When something runs, and
the queue it listens on, are shown as the source has them; what is only
known at run time is said to be.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from .interfaces import DYNAMIC, _command_name, _commands
from .names import CLICK
from .routes import Route
from .sqltables import HOLE
from .values import FUNCTIONS, Key, Project, SourceFile, Value, tail

HTTP, SCHEDULE, TASK, MESSAGE, COMMAND = "http", "schedule", "task", "message", "command"
PAGE = "page"  # of a front end
KINDS = {PAGE: "页面", HTTP: "接口", SCHEDULE: "定时任务", TASK: "后台任务", MESSAGE: "消息消费", COMMAND: "命令"}
# Shown where an endpoint has its method.
LABELS = {PAGE: "页面", SCHEDULE: "定时", TASK: "任务", MESSAGE: "消息", COMMAND: "命令"}
# How a function is handed over; everything else is a call as usual.
ASYNC, PREPARED, CALL = "async", "prepared", "call"
# Methods of a task that send it to a worker, and those that only prepare it.
SENDING = {"delay", "apply_async", "send", "send_with_options"}
PREPARING = {"s", "si", "signature", "message", "message_with_options"}
_TASK_DECORATORS = {
    ("celery", "task"): "Celery", ("celery", "shared_task"): "Celery",
    ("celery", "periodic_task"): "Celery", ("dramatiq", "actor"): "Dramatiq",
    ("rq", "job"): "RQ", ("django_rq", "job"): "RQ"}
_BEAT = {"beat_schedule", "celery_beat_schedule", "celerybeat_schedule"}
_ENQUEUE = {"enqueue": 0, "enqueue_call": 0, "enqueue_at": 1, "enqueue_in": 1}
_JOB_SETTINGS = {"func", "trigger", "args", "kwargs", "id", "name", "misfire_grace_time", "coalesce",
                 "max_instances", "next_run_time", "jobstore", "executor", "replace_existing"}
_MANAGEMENT_RE = re.compile(r"(?:^|/)management/commands/([^_/]\w*)\.py$")
# Calls that say no more than their arguments do.
_PLAIN = {"crontab", "solar", "schedule", "timedelta", "datetime", "CronTrigger", "IntervalTrigger",
          "DateTrigger", "CalendarIntervalTrigger", "OrTrigger", "AndTrigger", "from_crontab", "dict",
          "int", "float", "str", "every", "at", "to", "until", "tag"}
_WHEN_UNKNOWN = "触发时间不能从源码确定"
_QUEUE_UNKNOWN = "队列名不能从源码确定"
_MAX_DEPTH = 12
_Node = tuple[str, str, int]  # a command or group: "def" or "ext", then its place


@dataclass
class Found:
    routes: list[Route] = field(default_factory=list)
    unclear: set[tuple[str, int]] = field(default_factory=set)
    tasks: dict[Key, str] = field(default_factory=dict)  # function -> its name
    # A call handing functions to something that runs them, and how.
    posted: dict[ast.Call, list[tuple[Key, str]]] = field(default_factory=dict)


class _Finder:
    def __init__(self, project: Project, is_test: Callable[[str], bool]) -> None:
        self.project, self.found = project, Found()
        self.files = [file for path, file in project.files.items() if not is_test(path)]
        self.declared: dict[Key, Route] = {}  # tasks, until a schedule names them

    # --- helpers -------------------------------------------------------

    def module(self, path: str) -> str:
        """The dotted name a file is imported by: packages begin below
        the last directory without an ``__init__.py``."""
        parts = path.removesuffix(".py").split("/")
        start = len(parts) - 1
        while start and "/".join([*parts[:start], "__init__.py"]) in self.project.files:
            start -= 1
        if parts[-1] == "__init__" and len(parts) > 1:
            parts.pop()
        return ".".join(parts[start:])

    def dotted(self, key: Key) -> str:
        return f"{self.module(key[0])}.{self.project.qualname(key)}"

    def kinds(self, node: ast.expr, path: str) -> set[str]:
        """Names from other packages an object is, or inherits from."""
        found = set()
        for value in self.project.eval(node, path):
            if value.kind == "ext":
                found.add(value.name)
            elif value.kind == "instance" and value.path in self.project.files:
                found |= {f"{name}()" for name in self.project.bases(value.key)[1]}
        return found

    def of(self, node: ast.expr, path: str, *packages: str) -> bool:
        return any(name.partition(".")[0].removesuffix("()") in packages
                   for name in self.kinds(node, path))

    def unresolved(self, node: ast.expr, path: str) -> bool:
        """Nothing is known of an object, not even that it is the
        project's own."""
        return not self.project.eval(node, path)

    @staticmethod
    def argument(call: ast.Call, at: int, *names: str) -> ast.expr | None:
        if 0 <= at < len(call.args):
            return call.args[at]
        return next((k.value for k in call.keywords if k.arg in names), None)

    def text(self, node: ast.expr | None, path: str) -> str | None:
        """A text, with ``<dynamic>`` for what is not in the source."""
        if node is None or isinstance(node, ast.Constant) and node.value is None:
            return None
        found = self.project.texts(node, path)
        return found[0].replace(HOLE, DYNAMIC) if found and len(found) == 1 else DYNAMIC

    def functions(self, node: ast.expr | None, path: str) -> list[Key]:
        """The functions handed over: by name, bound, or as text."""
        for _ in range(_MAX_DEPTH):
            if isinstance(node, ast.Call) and tail(node.func) == "partial" and node.args:
                node = node.args[0]
        if node is None:
            return []
        values = set(self.project.eval(node, path))
        if not values:
            for text in self.project.texts(node, path) or ():
                if HOLE not in text and re.search(r"\w[.:]\w", text):
                    values |= self.project.lookup(text.replace(":", "."), path)
        return sorted(v.key for v in values if self.project.is_function(v))

    def shown(self, node: ast.expr, path: str) -> tuple[str, bool]:
        """An expression with its settings filled in, and whether nothing
        in it is left open."""
        target, where = self.project.alias(node, path)
        if isinstance(target, ast.Constant):
            return repr(target.value), True
        if isinstance(target, (ast.List, ast.Tuple, ast.Set)):
            parts = [self.shown(part, where) for part in target.elts]
            return f"[{', '.join(text for text, _ in parts)}]", all(sure for _, sure in parts)
        if isinstance(target, ast.BinOp):
            left, right = self.shown(target.left, where), self.shown(target.right, where)
            sign = {ast.Mult: "*", ast.Add: "+", ast.Sub: "-", ast.Div: "/"}.get(type(target.op))
            if sign:
                return f"{left[0]} {sign} {right[0]}", left[1] and right[1]
        if isinstance(target, ast.Call):
            head = tail(target.func)
            sure = head in _PLAIN or any(  # crontab as cron
                v.kind == "ext" and v.last in _PLAIN for v in self.project.eval(target.func, where))
            if isinstance(target.func, ast.Attribute) and any(
                    isinstance(part, ast.Call) for part in ast.walk(target.func.value)):
                before, known = self.shown(target.func.value, where)
                sure = sure and known
                head = f"{before}.{head}"
            parts = [self.shown(part, where) for part in target.args]
            parts += [(f"{k.arg}={text}" if k.arg else f"**{text}", inner and bool(k.arg))
                      for k in target.keywords for text, inner in [self.shown(k.value, where)]]
            return f"{head}({', '.join(text for text, _ in parts)})", \
                sure and all(inner for _, inner in parts)
        if isinstance(target, ast.Attribute) and any(
                isinstance(part, ast.Call) for part in ast.walk(target.value)):
            before, sure = self.shown(target.value, where)
            return f"{before}.{target.attr}", sure  # schedule.every().day
        return ast.unparse(target), False

    def when(self, node: ast.expr | None, path: str) -> tuple[str, list[str]]:
        if node is None:
            return "", [_WHEN_UNKNOWN]
        text, sure = self.shown(node, path)
        if sure and re.fullmatch(r"[\d.]+(?: [*+/-] [\d.]+)*", text):
            text = f"每 {text} 秒"
        return text, [] if sure else [_WHEN_UNKNOWN]

    def add(self, kind: str, name: str, framework: str, handler: Key | None, path: str, line: int,
            trigger: str = "", unknown: list[str] = (), before: list = ()) -> Route:
        route = Route(LABELS[kind], name, framework, handler, path, line, unknown=list(unknown),
                      kind=kind, trigger=trigger, before=list(before))
        self.found.routes.append(route)
        return route

    def post(self, call: ast.Call, keys: list[Key], way: str = ASYNC) -> None:
        self.found.posted.setdefault(call, []).extend((key, way) for key in keys)

    # --- background tasks -------------------------------------------------

    def tasks(self) -> None:
        for file in self.files:
            for index, (_, node, _) in enumerate(file.definitions):
                key = file.path, index
                if isinstance(node, ast.ClassDef):
                    self._task_class(key, node)
                    continue
                for decorator in node.decorator_list:
                    self._task(key, decorator)

    def _task(self, key: Key, decorator: ast.expr) -> None:
        call = decorator if isinstance(decorator, ast.Call) else None
        function, path = call.func if call else decorator, key[0]
        base = function.value if isinstance(function, ast.Attribute) else None
        made, where = self.project.alias(function, path)
        if isinstance(made, ast.Call) and tail(made.func) == "partial" and made.args:
            names = self.kinds(made.args[0], where)  # job = partial(rq_job, queue_class=...)
        else:
            names = self.kinds(function, path)
            if base is not None:
                names |= {f"{name}.{function.attr}" for name in self.kinds(base, path)}
        if not names and base is not None and "celery" in tail(base).lower() \
                and self.unresolved(base, path):
            names = {f"celery.{function.attr}"}
        # By its own name, whatever it is imported as.
        framework = last = ""
        for name in sorted(names):
            package, own = name.partition(".")[0], name.rpartition(".")[2]
            if wanted := _TASK_DECORATORS.get((package, own)):
                framework, last = wanted, own
        if not framework:
            return
        given = {k.arg: k.value for k in call.keywords} if call else {}
        name = self.text(given.get("actor_name" if framework == "Dramatiq" else "name"), path)
        queue = given.get("queue_name" if framework == "Dramatiq" else "queue")
        if framework == "RQ" and call and call.args:
            queue = call.args[0]
        if last == "periodic_task":
            when, unknown = self.when(given.get("run_every"), path)
            self.add(SCHEDULE, name or self.dotted(key), framework, key, path, decorator.lineno,
                     when, unknown)
            self.found.tasks[key] = name or self.dotted(key)
            return
        self._declare(key, name, framework, decorator.lineno, queue)

    def _declare(self, key: Key, name: str | None, framework: str, line: int,
                 queue: ast.expr | None = None) -> None:
        name = name or self.dotted(key).removesuffix(".run" if framework == "Celery" and
                                                     self._is_run(key) else "")
        self.found.tasks[key] = name
        trigger, unknown = "", []
        if queue is not None:
            text = self.text(queue, key[0])
            trigger, unknown = f"队列 {text}", [_QUEUE_UNKNOWN] * (DYNAMIC in (text or ""))
        self.declared[key] = Route(LABELS[TASK], name, framework, key, key[0], line, unknown=unknown,
                                   kind=TASK, trigger=trigger)

    def _is_run(self, key: Key) -> bool:
        return self.project.files[key[0]].definitions[key[1]][2] \
            and self.project.node(key).name == "run"

    def _task_class(self, key: Key, node: ast.ClassDef) -> None:
        """``class Send(Task): def run(...)`` of Celery."""
        run = next((part for part in node.body if isinstance(part, FUNCTIONS)
                    and part.name == "run"), None)
        if run is None or not any(name.startswith("celery") and name.endswith("Task")
                                  for name in self.project.bases(key)[1]):
            return
        named = self.project.class_of(key).attributes.get("name")
        self._declare((key[0], self.project.files[key[0]].index[run]),
                      self.text(named[0][0], key[0]) if named else None, "Celery", node.lineno)

    def named_task(self, name: str, path: str) -> Key | None:
        """The task of a name; a file may be imported by a longer or
        shorter name than its place in the repository says."""
        tasks = self.found.tasks
        exact = [key for key, known in tasks.items() if known == name]
        near = exact or [key for key, known in tasks.items()
                         if known.endswith("." + name) and "." in name or name.endswith("." + known)
                         and "." in known]
        if len(near) == 1:
            return near[0]
        found = [v.key for v in self.project.lookup(name, path) if self.project.is_function(v)] \
            if not exact and "." in name else []
        return found[0] if len(found) == 1 else None

    def sending(self) -> None:
        """Calls that hand a function to a worker by some other way than
        a method of its own."""
        for file in self.files:
            path = file.path
            for call in file.calls:
                name = tail(call.func)
                base = call.func.value if isinstance(call.func, ast.Attribute) else None
                if name == "send_task" and base is not None or name == "signature" and call.args:
                    text = self.text(self.argument(call, 0, "name", "varies"), path)
                    if text and DYNAMIC not in text and (key := self.named_task(text, path)):
                        self.post(call, [key])
                elif name == "add_task" and base is not None \
                        and self.of(base, path, "fastapi", "starlette"):
                    self.post(call, self.functions(self.argument(call, 0, "func"), path))
                elif name in _ENQUEUE and base is not None:
                    self._enqueued(call, name, base, file)
                elif name == "call_command" and call.args and any(
                        kind.startswith("django.") for kind in self.kinds(call.func, path)):
                    wanted = self.text(call.args[0], path)
                    self.post(call, [key for label, key in self.management.items()
                                     if label == wanted], CALL)

    def _enqueued(self, call: ast.Call, name: str, base: ast.expr, file: SourceFile) -> None:
        path = file.path
        given = self.argument(call, _ENQUEUE[name], "func", "f")
        known = self.of(base, path, "rq", "django_rq")
        if given is None or not known and not (
                self.unresolved(base, path) and file.names.modules & {"rq", "django_rq"}):
            return
        keys = self.functions(given, path)
        if not keys:
            self.found.unclear.add((path, call.lineno))
            return
        self.post(call, keys)
        for key in keys:
            if key not in self.found.tasks:
                self._declare(key, None, "RQ", self.project.node(key).lineno)

    # --- schedules -----------------------------------------------------------

    def schedules(self) -> None:
        self._seen: set[ast.AST] = set()
        for file in self.files:
            self._beat(file)
            for call in file.calls:
                if not isinstance(call.func, ast.Attribute):
                    continue
                name, base, path = call.func.attr, call.func.value, file.path
                if name == "add_periodic_task" and call.args:
                    self._periodic(call, path)
                elif name == "add_job" and self._schedules(base, path):
                    given = self.argument(call, 0, "func")
                    self._job(call, 1, given, self.functions(given, path), path)
                elif name == "do" and call.args and any(
                        kind.startswith("schedule.") for kind in self.kinds(call.func, path)):
                    keys = self.functions(call.args[0], path)
                    when, unknown = self.when(base, path)
                    self._scheduled(keys, call.args[0], "schedule", path, call.lineno, when, unknown)
                    self.post(call, keys)
            for index, (_, node, _) in enumerate(file.definitions):
                for decorator in node.decorator_list:
                    if isinstance(decorator, ast.Call) and tail(decorator.func) in (
                            "scheduled_job", "task") and isinstance(decorator.func, ast.Attribute) \
                            and self._schedules(decorator.func.value, file.path) \
                            and isinstance(node, FUNCTIONS):
                        # Flask-APScheduler has @scheduler.task("cron", id=...)
                        self._job(decorator, 0, None, [(file.path, index)], file.path)

    def _schedules(self, node: ast.expr, path: str) -> bool:
        """Whether an object is a scheduler of APScheduler."""
        return self.of(node, path, "apscheduler", "flask_apscheduler") \
            or self.unresolved(node, path) and "scheduler" in tail(node).lower() \
            and bool(self.project.files[path].names.modules & {"apscheduler", "flask_apscheduler"})

    def _scheduled(self, keys: list[Key], given: ast.expr | None, framework: str, path: str,
                   line: int, when: str, unknown: list[str], name: str | None = None) -> None:
        for key in keys or [None]:
            shown = self.dotted(key) if key else name if name and DYNAMIC not in name \
                else ast.unparse(given)[:80] if given else DYNAMIC
            self.add(SCHEDULE, shown, framework, key, path, line, when, unknown)

    def _job(self, call: ast.Call, at: int, given: ast.expr | None, keys: list[Key],
             path: str) -> None:
        trigger = self.argument(call, at, "trigger")
        settings = [k for k in call.keywords if k.arg not in _JOB_SETTINGS]
        if trigger is None and not settings:
            when, unknown = "只运行一次", []
        else:
            parts = [self.shown(trigger, path)] if trigger is not None else []
            if parts and isinstance(self.project.alias(trigger, path)[0], ast.Constant):
                parts = [(parts[0][0].strip("'"), True)]
            parts += [(f"{k.arg}={text}" if k.arg else f"**{text}", sure and bool(k.arg))
                      for k in settings for text, sure in [self.shown(k.value, path)]]
            when = " ".join(text for text, _ in parts)
            unknown = [] if all(sure for _, sure in parts) else [_WHEN_UNKNOWN]
        self._scheduled(keys, given, "APScheduler", path, call.lineno, when, unknown,
                        self.text(self.argument(call, -1, "id"), path))
        if given is not None:
            self.post(call, keys)

    def _periodic(self, call: ast.Call, path: str) -> None:
        when, unknown = self.when(call.args[0], path)
        given = self.argument(call, 1, "sig")
        inner = given.func.value if isinstance(given, ast.Call) \
            and isinstance(given.func, ast.Attribute) and given.func.attr in SENDING | PREPARING else given
        keys = [key for v in (self.project.eval(inner, path) if inner is not None else ())
                if (key := self.task_of(v))]
        self._celery(keys, given, path, call.lineno, when, unknown)

    def _celery(self, keys: list[Key], given: ast.expr | None, path: str, line: int, when: str,
                unknown: list[str], name: str = "") -> None:
        for key in keys or [None]:
            shown = self.found.tasks.get(key) or name or (ast.unparse(given)[:80] if given else DYNAMIC)
            self.add(SCHEDULE, shown, "Celery", key, path, line, when, unknown)

    def task_of(self, value: Value) -> Key | None:
        """The function a task runs, given the task."""
        return task_of(self.project, self.found.tasks, value)

    def _beat(self, file: SourceFile) -> None:
        if "beat_schedule" not in file.text.lower():
            return

        def is_beat(node: ast.AST | None) -> bool:
            return isinstance(node, (ast.Name, ast.Attribute)) and tail(node).lower() in _BEAT

        for node in ast.walk(file.tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and node.value is not None:
                for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                    if is_beat(target):
                        self._table(node.value, file.path)
                    elif isinstance(target, ast.Subscript):
                        if is_beat(target.value):
                            self._planned(node.value, file.path)
                        elif isinstance(target.slice, ast.Constant) \
                                and str(target.slice.value).lower() in _BEAT:
                            self._table(node.value, file.path)
            elif isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if isinstance(key, ast.Constant) and str(key.value).lower() in _BEAT:
                        self._table(value, file.path)
            elif isinstance(node, ast.Call):
                for keyword in node.keywords:
                    if keyword.arg and keyword.arg.lower() in _BEAT:
                        self._table(keyword.value, file.path)
                if isinstance(node.func, ast.Attribute) and node.func.attr == "update" \
                        and is_beat(node.func.value) and node.args:
                    self._table(node.args[0], file.path)

    def _table(self, node: ast.expr, path: str) -> None:
        """A whole schedule: name -> what to run, and when."""
        node, path = self.project.alias(node, path)
        if node in self._seen or isinstance(node, (ast.Name, ast.Attribute)) \
                and tail(node).lower() in _BEAT:
            return  # settings handed on; their own assignment is read too
        self._seen.add(node)
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                self._table(value, path) if key is None else self._planned(value, path)
        elif isinstance(node, ast.BinOp):
            self._table(node.left, path)
            self._table(node.right, path)
        else:
            # Put together by a function: the tasks it names are known,
            # not always when they run.
            bodies = [(self.project.node(v.key), v.path) for v in (
                self.project.eval(node.func, path) if isinstance(node, ast.Call) else ())
                if self.project.is_function(v)]
            entries = [(part, where) for body, where in bodies for part in ast.walk(body)
                       if isinstance(part, ast.Dict) and self.project.texts(
                           self._entry(part, "task"), where)]
            for part, where in entries:
                self._planned(part, where)
            if not entries:
                self.found.unclear.add((path, node.lineno))

    @staticmethod
    def _entry(node: ast.Dict, name: str) -> ast.expr | None:
        return next((v for k, v in zip(node.keys, node.values)
                     if isinstance(k, ast.Constant) and k.value == name), None)

    def _planned(self, node: ast.expr, path: str) -> None:
        node, path = self.project.alias(node, path)
        if isinstance(node, ast.Call) and tail(node.func) == "dict":
            node = ast.copy_location(ast.Dict(
                [ast.Constant(k.arg) for k in node.keywords], [k.value for k in node.keywords]), node)
        given = self._entry(node, "task") if isinstance(node, ast.Dict) else None
        if given is None:
            self.found.unclear.add((path, node.lineno))
            return
        if node in self._seen:
            return
        self._seen.add(node)
        when, unknown = self.when(self._entry(node, "schedule"), path)
        if isinstance(given, ast.Attribute) and given.attr == "name":
            keys = [key for v in self.project.eval(given.value, path) if (key := self.task_of(v))]
            name = ""
        else:
            name = self.text(given, path) or DYNAMIC
            keys = [key for key in [self.named_task(name, path)] if key]
            if not keys and name.startswith("celery."):
                return  # comes with Celery itself
        self._celery(keys, given, path, node.lineno, when, unknown, name)

    # --- messages ------------------------------------------------------------

    def messages(self) -> None:
        for file in self.files:
            path = file.path
            for call in file.calls:
                name = tail(call.func)
                if name == "basic_consume" and isinstance(call.func, ast.Attribute):
                    self._consume(call, path)
                elif name == "Consumer" and "kombu" in file.names.modules:
                    self._kombu(call, path)
            if not file.names.modules & {"faststream", "faust"} and not any(
                    tail(d.func) in ("subscriber", "agent") for _, node, _ in file.definitions
                    for d in node.decorator_list if isinstance(d, ast.Call)):
                continue
            for index, (_, node, _) in enumerate(file.definitions):
                for decorator in node.decorator_list if isinstance(node, FUNCTIONS) else ():
                    self._subscribed((path, index), decorator, file)

    def _message(self, queues: list[str], word: str, framework: str, keys: list[Key], path: str,
                 line: int) -> None:
        name = "、".join(queues) or DYNAMIC
        for key in keys or [None]:
            self.add(MESSAGE, name, framework, key, path, line, "",
                     [f"{word}名不能从源码确定"] if DYNAMIC in name else [])

    def _consume(self, call: ast.Call, path: str) -> None:
        """``channel.basic_consume(queue, callback)`` of pika, whose
        older versions take the callback first."""
        callback = self.argument(call, -1, "on_message_callback", "consumer_callback", "callback")
        queue = self.argument(call, -1, "queue")
        for part in call.args[:2]:
            if callback is None and self.functions(part, path):
                callback = part
            elif queue is None:
                queue = part
        self._message([self.text(queue, path) or DYNAMIC], "队列", "RabbitMQ",
                      self.functions(callback, path), path, call.lineno)

    def _kombu(self, call: ast.Call, path: str) -> None:
        listed = self.argument(call, -1, "callbacks")
        handlers = listed.elts if isinstance(listed, (ast.List, ast.Tuple)) else []
        handlers = [*handlers, *filter(None, [self.argument(call, -1, "on_message")])]
        if not handlers:
            return
        queues = self.argument(call, -1, "queues")
        if queues is None:
            queues = next((a for a in call.args if "queue" in ast.unparse(a).lower()), None)
        self._message(self._queues(queues, path), "队列", "Kombu",
                      [key for part in handlers for key in self.functions(part, path)],
                      path, call.lineno)

    def _queues(self, node: ast.expr | None, path: str) -> list[str]:
        """The names in ``[Queue("a"), "b"]``."""
        if node is None:
            return [DYNAMIC]
        node, path = self.project.alias(node, path)
        if isinstance(node, (ast.List, ast.Tuple)):
            return [name for part in node.elts for name in self._queues(part, path)]
        if isinstance(node, ast.Call):  # Queue("a"), RabbitQueue("a"), app.topic("a")
            return [self.text(self.argument(node, 0, "name"), path) or DYNAMIC]
        return [self.text(node, path) or DYNAMIC]

    def _subscribed(self, key: Key, decorator: ast.expr, file: SourceFile) -> None:
        if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
            return
        name, base, path = decorator.func.attr, decorator.func.value, file.path
        for wanted, package, framework, word in (("subscriber", "faststream", "FastStream", "主题或队列"),
                                                 ("agent", "faust", "Faust", "主题")):
            if name == wanted and (self.of(base, path, package) or self.unresolved(base, path)
                                   and package in file.names.modules):
                given = decorator.args or [k.value for k in decorator.keywords
                                           if k.arg in ("queue", "channel", "topic", "subject", "list",
                                                        "stream")]
                if given:
                    queues = [q for part in given for q in self._queues(part, path)]
                    self._message(queues, word, framework, [key], path, decorator.lineno)
                else:
                    self._message([self.dotted(key)], word, framework, [key], path, decorator.lineno)

    # --- commands --------------------------------------------------------------

    def django_commands(self) -> None:
        self.management: dict[str, Key] = {}
        for file in self.files:
            named = _MANAGEMENT_RE.search(file.path)
            if not named or (index := file.top.get("Command")) is None:
                continue
            owner = file.path, index
            key = next((k for name in ("handle", "handle_noargs", "handle_app_config", "handle_label")
                        if (k := self.project.method(owner, name))), owner)
            self.management[named[1]] = key
            self.add(COMMAND, f"manage.py {named[1]}", "Django", key, file.path,
                     self.project.node(owner).lineno)

    def commands(self) -> None:
        """Commands of click, Flask and Typer, by their whole name."""
        self.names: dict[_Node, tuple[str, bool]] = {}
        self.parents: dict[_Node, _Node | str] = {}
        self.groups: set[_Node] = set()  # functions that are a group of click
        listed: list[tuple[_Node, str, int, bool]] = []
        using = []
        for file in self.files:
            uses = bool(file.names.modules & (CLICK | {"flask"})) or any(
                tail(call.func) in ("command", "callback", "group") for call in file.calls)
            if not uses:
                continue
            using.append(file)
            for item in _commands(file.definitions, file.names):
                me = "def", file.path, item.owner
                self.names[me] = item.name, "name" not in item.missing
                if item.parent is not None and (above := self._group(item.parent, file.path)):
                    self.parents[me] = above
                if item.type == "group":
                    self.groups.add(me)
                alone = item.details["settings"].get("invoke_without_command") == "True"
                line = min(d.lineno for d in file.definitions[item.owner][1].decorator_list)
                listed.append((me, "click", line, item.type == "command" or alone))
        found = -1
        while found != len(listed):  # a group found in one file has commands in others
            found = len(listed)
            for file in using:
                self._on_objects(file, listed)
        for file in self.files:
            for call in file.calls:
                if isinstance(call.func, ast.Attribute) and call.func.attr in (
                        "add_command", "add_typer") and (call.args or call.keywords):
                    self._attached(call, file.path)
        for me, framework, line, runs in listed:
            if not runs:
                continue
            name, before = self._whole(me)
            key = me[1:]
            self.add(COMMAND, name, framework, key, me[1], line, "",
                     [] if self.names[me][1] else ["命令名按 click 的规则推出，不同版本可能不同"]
                     if DYNAMIC not in name else ["命令名要运行时才知道"], before)

    def _group(self, node: ast.expr, path: str) -> _Node | str | None:
        """The group a command is declared on."""
        if isinstance(node, ast.Attribute) and node.attr == "cli":
            for value in self.project.eval(node.value, path):
                if value.kind == "ext" and value.path and value.last == "Blueprint":
                    call = self.project.files[value.path].calls[value.index]
                    named = self.argument(call, -1, "cli_group")
                    if isinstance(named, ast.Constant) and named.value is None:
                        return "flask"
                    return f"flask {self.text(named or self.argument(call, 0, 'name'), value.path)}"
            return "flask"
        for value in self.project.eval(node, path):
            if self.project.is_function(value):
                return "def", *value.key
            if value.kind == "ext" and value.path and value.last in (
                    "Group", "AppGroup", "FlaskGroup", "Typer"):
                me = "ext", *value.key
                if me not in self.names:
                    call = self.project.files[value.path].calls[value.index]
                    at = -1 if value.last == "Typer" else 0
                    self.names[me] = self.text(self.argument(call, at, "name"), value.path) or "", True
                return me
        return None

    def _attached(self, call: ast.Call, path: str) -> None:
        typer = call.func.attr == "add_typer"
        child = self._group(self.argument(call, 0, "cmd", "typer_instance"), path) \
            if self.argument(call, 0, "cmd", "typer_instance") is not None else None
        above = self._group(call.func.value, path)
        if not isinstance(child, tuple) or child not in self.names or above is None or child == above:
            return
        self.parents[child] = above
        if name := self.text(self.argument(call, -1 if typer else 1, "name"), path):
            self.names[child] = name, DYNAMIC not in name

    def _whole(self, me: _Node) -> tuple[str, list[tuple[Key, int, str]]]:
        """A command with the groups in front, without the outermost: its
        place is taken by the name of the program. Then the functions of
        the groups, which run first."""
        parts, before = [self.names[me][0]], []
        above, seen = self.parents.get(me), {me}
        while above is not None and above not in seen:
            seen.add(above)
            if isinstance(above, str):
                parts.append(above)
                break
            if above[0] == "def":
                before.append((above[1:], self.project.node(above[1:]).lineno, above[1]))
            elif above in self.callbacks:
                key = self.callbacks[above]
                before.append((key, self.project.node(key).lineno, key[0]))
            up = self.parents.get(above)
            if up is not None and above in self.names:
                parts.append(self.names[above][0])
            above = up
        return " ".join(part for part in reversed(parts) if part), before[::-1]

    def _on_objects(self, file: SourceFile, listed: list) -> None:
        """Commands on a ``Typer()``, or a group of click or Flask, wherever
        it was made."""
        known = {me for me, *_ in listed}
        for index, (_, node, _) in enumerate(file.definitions):
            me = "def", file.path, index
            for decorator in node.decorator_list if isinstance(node, FUNCTIONS) else ():
                if me in known or not (
                        isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)
                        and decorator.func.attr in ("command", "callback", "group")):
                    continue
                above = self._group(decorator.func.value, file.path)
                if not above or above[0] != "ext" and above not in self.groups:
                    continue
                typer = self.of(decorator.func.value, file.path, "typer")
                if decorator.func.attr == "callback":
                    if typer:
                        self.callbacks[above] = file.path, index
                    continue
                if typer:
                    given = self.text(self.argument(decorator, 0, "name"), file.path)
                    self.names[me] = given or node.name.lower().replace("_", "-"), given != DYNAMIC
                else:
                    self.names[me] = _command_name(node.name, decorator.args, decorator.keywords,
                                                   file.names)
                self.parents[me] = above
                if decorator.func.attr == "group":
                    self.groups.add(me)
                alone = self.argument(decorator, -1, "invoke_without_command")
                listed.append((me, "Typer" if typer else "click", decorator.lineno,
                               decorator.func.attr == "command"
                               or isinstance(alone, ast.Constant) and alone.value is True))

    # --- the whole ----------------------------------------------------------------

    def run(self) -> Found:
        self.callbacks: dict[_Node, Key] = {}  # of a group of Typer
        self.django_commands()
        self.commands()
        self.tasks()
        self.sending()
        self.schedules()
        self.messages()
        planned = {route.handler for route in self.found.routes if route.kind == SCHEDULE}
        for route in self.found.routes:
            if route.kind == SCHEDULE and (task := self.declared.get(route.handler)):
                route.trigger = "，".join(filter(None, [route.trigger, task.trigger]))
                route.unknown += task.unknown
        self.found.routes += [r for key, r in self.declared.items() if key not in planned]
        return self.found


def task_of(project: Project, tasks: dict[Key, str], value: Value) -> Key | None:
    """The function a value runs if it is a task: one itself, or a class
    with a method ``run``."""
    if value.kind == "def" and value.key in tasks:
        return value.key
    if value.path in project.files and (project.is_class(value) or value.kind == "instance"):
        key = project.method(value.key, "run")
        return key if key in tasks else None
    return None


def find_entries(project: Project, is_test: Callable[[str], bool]) -> Found:
    """All of them, by kind and name. Those in tests are left out."""
    found = _Finder(project, is_test).run()
    unique = {(r.kind, r.url, r.handler, r.path, r.line): r for r in found.routes}
    order = list(KINDS)
    found.routes = sorted(unique.values(), key=lambda r: (order.index(r.kind), r.url, r.path, r.line))
    return found
