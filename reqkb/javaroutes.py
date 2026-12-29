"""Where Java programs start: endpoints of Spring MVC and WebFlux,
schedules and message listeners."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field

from .entries import HTTP, LABELS, MESSAGE, SCHEDULE, TASK
from .interfaces import DYNAMIC
from .javaproject import STRING, JavaProject, JType, Target, is_test_file
from .javaread import OF_ONE_PROFILE_RE
from .javatables import JavaTables
from .routes import ANY
from .sqltables import HOLE

_MAPPINGS = {"GetMapping": "GET", "PostMapping": "POST", "PutMapping": "PUT", "DeleteMapping": "DELETE",
             "PatchMapping": "PATCH", "RequestMapping": ""}
_CONTROLLERS = {"Controller", "RestController"}
# The queue or topic, and what it is a part of.
_LISTENERS = {"KafkaListener": ("Kafka", ("topics", "value", "topicPattern")),
              "RabbitListener": ("RabbitMQ", ("queues", "value", "queuesToDeclare", "bindings")),
              "JmsListener": ("JMS", ("destination",)), "SqsListener": ("SQS", ("value", "queueNames")),
              "PulsarListener": ("Pulsar", ("topics", "value")), "StreamListener": ("Spring Cloud Stream", ("value", "target")),
              "MessageMapping": ("WebSocket", ("value",))}
_JOBS = {"Job", "QuartzJobBean", "InterruptableJob"}
_VERBS = {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"}
_UNSUPPORTED = {"javax.ws.rs.": "JAX-RS", "jakarta.ws.rs.": "JAX-RS", "javax.servlet.annotation.WebServlet": "Servlet",
                "jakarta.servlet.annotation.WebServlet": "Servlet", "io.micronaut.http.annotation.": "Micronaut",
                "com.netflix.graphql.dgs.": "GraphQL（DGS）", "graphql.kickstart.": "GraphQL（Java）",
                "org.springframework.graphql.data.": "GraphQL（Spring）", "net.devh.boot.grpc.server.": "gRPC（Java）",
                "io.vertx.ext.web.Router": "Vert.x", "io.javalin.": "Javalin", "org.apache.struts2.": "Struts"}
NO_PREFIX = "程序用 addPathPrefix 统一加了路径前缀，这里没有写出"
_TIME = "触发时间不能从源码确定"


@dataclass
class JavaRoute:
    method: str
    url: str
    path: str
    line: int
    handler: Target | None
    kind: str = HTTP
    trigger: str = ""
    framework: str = "Spring"
    unknown: list[str] = field(default_factory=list)
    before: list[Target] = field(default_factory=list)  # what runs for each request to the class


def joined(*parts: str) -> str:
    """/api + users/ + {id:\\d+}, as one path with {id}."""
    text = "/" + "/".join(p.strip("/") for p in parts if p.strip("/"))
    text = re.sub(r"\{\*(\w+)\}", r"{\1:path}", text)
    text = re.sub(r"\{(\w+):(?!path\})(?:[^{}]|\{[^{}]*\})*\}", r"{\1}", text)
    return re.sub(r"(?<=/)\*(?=/|$)", "{param}", re.sub(r"(?<=/)\*\*(?=/|$)", "{path:path}", text))


class JavaRoutes:
    def __init__(self, project: JavaProject, tables: JavaTables) -> None:
        self.project, self.tables = project, tables
        self.routes: list[JavaRoute] = []
        self.unclear: set[tuple[str, int]] = set()
        self.remote: dict[tuple[str, int], list[tuple[str, str]]] = {}  # of Feign: method and path
        self.prefixed = any(node[0] == "c" and node[2] == "addPathPrefix" for path, module in
                            project.modules.items() if not is_test_file(path) for node in module.nodes)

    def find(self) -> None:
        for key, made in self.project.types.items():
            path = self.project.paths[key]
            if is_test_file(path):
                continue
            names = self.project.annotations(made["annotations"]).keys()
            if "FeignClient" in names or "HttpExchange" in names:
                self._client(key)
            if made["kind"] != "class" or self.project.is_abstract(key):
                continue
            if self._controls(key):
                self._endpoints(key)
            self._others(key)
        for path, module in self.project.modules.items():
            if not is_test_file(path) and any(n.startswith("org.springframework.web.") and ".function.server" in n
                                              for n, _, _ in module.imports):
                self._functional(path)
        self.routes.sort(key=lambda r: (r.path, r.line))

    def frameworks(self) -> tuple[list[dict], list[str]]:
        """Those in use that are not read, and those that are."""
        found, known = {}, set()
        for path, module in sorted(self.project.modules.items()):
            if is_test_file(path):
                continue
            for name, _, all_ in module.imports:
                full = name + "." if all_ else name
                for start, title in _UNSUPPORTED.items():
                    if full.startswith(start) and title not in found:
                        found[title] = {"name": title, "path": path, "line": 1}
                if name.startswith("org.springframework.web.bind.annotation"):
                    known.add("Spring")
        return [found[t] for t in sorted(found)], sorted(known)

    # --- Spring MVC -----------------------------------------------------------------

    def _controls(self, key: str) -> bool:
        for owner in self.project.lineage(JType(key)):
            if not owner.ours:
                continue
            for name, *_ in self.project.types[owner.name]["annotations"]:
                if name.rpartition(".")[2] in _CONTROLLERS:
                    return True
                made = self.project.named(name, self.project.paths[owner.name])
                if ":" in made and _CONTROLLERS & self.project.annotations(
                        self.project.types[made]["annotations"]).keys():
                    return True
        return False

    def _paths(self, path: str, given: dict, on: JType) -> list[str]:
        value = given.get("value", given.get("path"))
        found = self.project.texts(path, value, on) if value is not None else [""]
        return [self._settled(text, path) for text in found] or [""]

    def _settled(self, text: str, path: str) -> str:
        """${api.prefix:/api} from the settings, or else as said there."""
        def fill(m: re.Match) -> str:
            value = self.tables._setting(m[1], path)
            return value if value and "${" not in value else m[2] if m[2] is not None and not value else HOLE
        return re.sub(r"\$\{([\w.-]+)(?::([^}]*))?\}", fill, text).replace(HOLE, DYNAMIC)

    def front(self, path: str) -> str:
        """The path that the server itself puts in front, by the settings
        closest to a file; nothing if several are as close."""
        best, found = -1, set()
        for at, settings in self.tables.settings.items():
            if is_test_file(at) or OF_ONE_PROFILE_RE.search(at.rpartition("/")[2]):
                continue
            shared = next((n for n, (a, b) in enumerate(zip(at.split("/"), path.split("/"))) if a != b), 0)
            text = joined(settings.get("server.servlet.context-path") or settings.get("server.context-path")
                          or settings.get("spring.webflux.base-path") or "", settings.get(
                              "spring.mvc.servlet.path") or "")
            if shared > best:
                best, found = shared, set()
            if shared == best:
                found.add(text)
        return self._settled(found.pop(), path) if len(found) == 1 else ""

    def _mapping(self, path: str, mark: list, on: JType, depth: int = 0) -> tuple[list[str], list[str]] | None:
        """The methods and paths an annotation declares, itself or by way
        of one that the project made of a mapping; None if it is neither."""
        name = mark[0].rpartition(".")[2]
        if name in _MAPPINGS:
            return self._methods(path, mark), self._paths(path, mark[1], on)
        made = self.project.named(mark[0], path)
        if ":" not in made or depth > 3:
            return None
        home, found = self.project.paths[made], None
        for above in self.project.types[made]["annotations"]:
            if found := self._mapping(home, above, JType(made), depth + 1):
                break
        if not found:
            return None
        verbs, urls = found
        for given, number in mark[1].items():
            to = self._alias(made, given)
            if to in ("value", "path"):
                urls = self._paths(path, {"value": number}, on)
            elif to == "method":
                verbs = self.tables._words(path, number)
        return verbs, urls

    def _alias(self, made: str, name: str) -> str:
        """What an element of an annotation sets on the one it is made of."""
        for _ in range(3):
            field = self.project.fields[made].get(name)
            alias = field and self.project.annotations(field["annotations"]).get("AliasFor")
            if alias is None:
                return ""
            to = alias.get("attribute", alias.get("value"))
            name = self.project.text(self.project.paths[made], to, JType(made)) if to is not None else name
            if "annotation" in alias:
                return name
        return ""

    def _mapped(self, key: str) -> Iterator[tuple[str, int, dict, list, JType]]:
        """The methods of a class that answer, those it takes over from
        interfaces and classes above included."""
        seen = set()
        for owner in self.project.lineage(JType(key, exact=True)):
            if not owner.ours:
                continue
            path = self.project.paths[owner.name]
            for number in self.project.types[owner.name]["methods"]:
                method = self.project.method(path, number)
                for mark in method["annotations"]:
                    if self._mapping(path, mark, owner):
                        name = method["name"], len(method["params"]), tuple(
                            p[0][0] if p[0] else "" for p in method["params"])
                        if name not in seen:
                            seen.add(name)
                            yield path, number, method, mark, owner

    def _above(self, key: str) -> tuple[list[str], list[str]]:
        """The methods and paths that a class declares for all its endpoints."""
        for owner in self.project.lineage(JType(key)):
            if owner.ours:
                for mark in self.project.types[owner.name]["annotations"]:
                    if found := self._mapping(self.project.paths[owner.name], mark, JType(key, exact=True)):
                        return found
        return [ANY], [""]

    @staticmethod
    def _both(above: list[str], own: list[str]) -> list[str]:
        """The methods of a class and an endpoint in it, as Spring joins them."""
        return list(dict.fromkeys(v for v in above + own if v != ANY)) or [ANY]

    def _methods(self, path: str, mark: list) -> list[str]:
        name = mark[0].rpartition(".")[2]
        return [_MAPPINGS[name]] if _MAPPINGS[name] else self.tables._words(
            path, mark[1]["method"]) if "method" in mark[1] else [ANY]

    def _asked(self, path: str, marks: list, on: JType, depth: int = 0) -> list[Target] | None:
        """The methods that @PreAuthorize("@bean.may('x')") calls, also by way
        of an annotation of the project; None without one."""
        for mark in marks:
            if mark[0].rpartition(".")[2] != "PreAuthorize":
                made = self.project.named(mark[0], path)
                if ":" in made and depth < 3 and (found := self._asked(
                        self.project.paths[made], self.project.types[made]["annotations"], JType(made), depth + 1)) is not None:
                    return found
                continue
            found = []
            for text in self.project.texts(path, mark[1]["value"], on) if "value" in mark[1] else []:
                # What is quoted may hold anything, also brackets and commas.
                text = re.sub(r"'(?:[^']|'')*'", "''", text)
                for m in re.finditer(r"@(\w+)\s*\.\s*(\w+)\s*\(", text):
                    args, open_ = [""], 1
                    for c in text[m.end():]:
                        open_ += (c in "([{") - (c in ")]}")
                        if not open_:
                            break
                        if c == "," and open_ == 1:
                            args.append("")
                        else:
                            args[-1] += c
                    given = [STRING if a.strip() == "''" else None for a in args] if "".join(args).strip() else []
                    for bean in self.project.beans(m[1]):
                        found += self.project.look_up(bean, m[2], given)
            return list(dict.fromkeys(found))
        return None

    def _guards(self, key: str, target: Target, path: str, method: dict) -> list[Target]:
        """What is asked before an endpoint runs; its own annotation counts
        instead of the one of the class."""
        on = JType(key, exact=True)
        places = [(target.path, self.project.of(target)["annotations"]), (path, method["annotations"])]
        places += [(self.project.paths[o.name], self.project.types[o.name]["annotations"])
                   for o in self.project.lineage(on) if o.ours]
        return next((found for at, marks in places if (found := self._asked(at, marks, on)) is not None), [])

    def _endpoints(self, key: str) -> None:
        on = JType(key, exact=True)
        shared, fronts = self._above(key)
        before = self.front(self.project.paths[key])
        mapped = list(self._mapped(key))
        if not mapped and self.project.external(on):
            # Its endpoints are in an interface made when the program is built.
            self.unclear.add((self.project.paths[key], self.project.types[key]["at"]))
        first = [Target(self.project.paths[o.name], n, o.name, on) for o in self.project.lineage(on) if o.ours
                 for n in self.project.types[o.name]["methods"]
                 if "ModelAttribute" in (names := self.project.annotations(self.project.method(
                     self.project.paths[o.name], n)["annotations"])) and not names.keys() & _MAPPINGS.keys()]
        for path, number, method, mark, owner in mapped:
            target = Target(path, number, owner.name, on)
            if owner.name != key and (own := self.project._same_method(key, target)):
                target = own[0]
            handler = target if self.project.of(target)["body"] else None
            asked = [*first, *(t for t in self._guards(key, target, path, method) if t not in first)]
            verbs, urls = self._mapping(path, mark, on)
            for verb in self._both(shared, verbs):
                for front in fronts:
                    for url in urls:
                        self.routes.append(JavaRoute(
                            verb, joined(before, front, url), path, mark[2], handler,
                            unknown=[NO_PREFIX] if self.prefixed else [], before=asked))

    def _client(self, key: str) -> None:
        """The endpoints that an interface of Feign asks."""
        project = self.project
        path, on = project.paths[key], JType(key)
        given = project.annotations(project.types[key]["annotations"]).get("FeignClient", {})
        front = project.text(path, given["path"], on) if "path" in given else ""
        shared, fronts = self._above(key)
        for at, number, _, mark, _ in self._mapped(key):
            verbs, urls = self._mapping(at, mark, on)
            self.remote[at, number] = [(verb, joined(self._settled(front, path), one, url))
                                       for verb in self._both(shared, verbs) for one in fronts for url in urls]

    # --- WebFlux and the like: route().GET("/x", handler::get) ---------------------------

    def _functional(self, path: str) -> None:
        module = self.project.modules[path]
        for made in module.types:
            key = f"{path}:{made['name']}"
            for number in made["methods"]:
                method = module.methods[number]
                if not method["returns"] or method["returns"][0].rpartition(".")[2] != "RouterFunction":
                    continue
                on = JType(key, exact=True)
                nested = any(module.nodes[u][0] == "c" and module.nodes[u][2] in ("nest", "path")
                             for u in method["uses"])
                for use in method["uses"]:
                    node = module.nodes[use]
                    if node[0] != "c":
                        continue
                    verb, where = node[2], node[3]
                    if verb in ("route", "andRoute") and len(where) > 1:
                        inner = module.nodes[where[0]]
                        while inner[0] == "c" and inner[2] in ("and", "or") and inner[1] is not None:
                            inner = module.nodes[inner[1]]
                        if inner[0] != "c" or inner[2] not in _VERBS or not inner[3]:
                            self.unclear.add((path, node[4]))
                            continue
                        verb, text, last = inner[2], inner[3][0], where[-1]
                    elif verb in _VERBS and len(where) > 1:
                        text, last = where[0], where[-1]
                    else:
                        continue
                    handler = [t for t, _ in self.project.targets(path, last, on)] \
                        if module.nodes[last][0] == "ref" else []
                    self.routes.append(JavaRoute(
                        verb, joined(self.front(path), self.project.text(path, text, on).replace(HOLE, DYNAMIC)),
                        path, node[4], handler[0] if handler else None,
                        unknown=["外面还有一层路径前缀，这里没有写出"] if nested else []))

    # --- what else starts code -----------------------------------------------------------

    def _others(self, key: str) -> None:
        project = self.project
        made, path, on = project.types[key], project.paths[key], JType(key, exact=True)
        for target, path, listed, again in project.marked(key):
            name = self._name(target, key)
            for mark in listed:
                word, given = mark[0].rpartition(".")[2], mark[1]
                if again and word in ("Scheduled", "XxlJob"):
                    continue  # written again without it, it does not run by itself
                if word == "Scheduled":
                    when = self._when(path, given, on)
                    self._start(SCHEDULE, name, "Spring", path, mark[2], target, when, [] if when else [_TIME])
                elif word == "XxlJob":
                    self._start(SCHEDULE, name, "XXL-JOB", path, mark[2], target, "", [
                        f"触发时间在 XXL-JOB 的管理后台里，任务名 {self._text(path, given.get('value'), on)}"])
                elif word in _LISTENERS:
                    title, keys = _LISTENERS[word]
                    where = [t for k in keys if k in given for t in self._listed(path, given[k], on)]
                    self._start(MESSAGE, name, title, path, mark[2], target, "、".join(dict.fromkeys(where)),
                                [] if where and DYNAMIC not in "".join(where) else ["队列名不能从源码确定"])
        path = project.paths[key]
        above = {t.last for t in project.external(on)}
        listed = project.annotations(made["annotations"])
        if above & _JOBS:
            for name in ("execute", "executeInternal"):
                for target in project.look_up(on, name, None):
                    if project.of(target)["body"]:
                        self._start(TASK, self._name(target, key), "Quartz", target.path, project.of(target)["at"],
                                    target, "", [_TIME])
        if "RocketMQMessageListener" in listed or "RabbitListener" in listed:
            topic = {**listed.get("RabbitListener", {}), **listed.get("RocketMQMessageListener", {})}
            topic = topic.get("topic", topic.get("queues"))
            for target in project.look_up(on, "onMessage", None) or [
                    Target(path, n, key, on) for n in made["methods"] if "RabbitHandler" in project.annotations(
                        project.method(path, n)["annotations"])]:
                where = self._text(path, topic, on)
                self._start(MESSAGE, project.qualname(target.path, target.method),
                            "RocketMQ" if "RocketMQMessageListener" in listed else "RabbitMQ", path,
                            project.of(target)["at"] if target.path == path else made["at"], target, where,
                            ["队列名不能从源码确定"] if DYNAMIC in where else [])

    def _name(self, target: Target, key: str) -> str:
        """Child.run also for what a class above writes."""
        return f"{self.project.types[key]['name']}.{self.project.of(target)['name']}"

    def _start(self, kind: str, name: str, framework: str, path: str, line: int, target: Target, trigger: str,
               unknown: list[str]) -> None:
        self.routes.append(JavaRoute(LABELS[kind], name, path, line, target, kind, trigger, framework, unknown))

    def _text(self, path: str, number: int | None, on: JType) -> str:
        return self._settled(self.project.text(path, number, on), path) if number is not None else DYNAMIC

    def _listed(self, path: str, number: int, on: JType) -> list[str]:
        kind, *rest = self.project.node(path, number)
        if kind == "@":  # @Queue("orders"), @QueueBinding(value = @Queue(…))
            for key in ("value", "name"):
                if key in rest[0][1]:
                    return self._listed(path, rest[0][1][key], on)
            return [DYNAMIC]
        if kind == "arr":
            return [t for part in rest[0] for t in self._listed(path, part, on)]
        return [self._settled(t, path) for t in self.project.texts(path, number, on)]

    def _when(self, path: str, given: dict, on: JType) -> str:
        said = []
        for key in ("cron", "fixedRate", "fixedRateString", "fixedDelay", "fixedDelayString"):
            if key in given:
                text = self._text(path, given[key], on)
                if self.project.node(path, given[key])[0] != "s" and DYNAMIC in text:
                    line = self._source(path, given[key])
                    text = line or DYNAMIC
                if DYNAMIC not in text:
                    said.append(f'cron = "{text}"' if key == "cron" else f"{key.removesuffix('String')} = {text}")
        return "，".join(said)

    def _source(self, path: str, number: int) -> str:
        kind, *rest = self.project.node(path, number)
        return rest[1] if kind == "k" and len(rest) > 1 else ""
