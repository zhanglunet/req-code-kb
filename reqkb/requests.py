"""Which endpoint a request of a front end reaches.

Method and path decide, the parts of a path by their position: /users/{id}
takes /users/ followed by anything known or not. What fits no endpoint is
kept with the reason.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable

from .entries import HTTP, PAGE
from .interfaces import DYNAMIC
from .routes import ANY
from .sqltables import HOLE

ENDPOINT = "endpoint"
_MOST = 8  # endpoints one request may mean
_PARAM_RE = re.compile(r"(<[^>]+>|\{[^}]+\})")
_FILE_RE = re.compile(r"\.(?:json|svg|png|jpe?g|gif|webp|ico|wasm|m?js|css|txt|md|html?|woff2?|ttf|mp3|mp4|pdf|csv)$")
NO_ADDRESS = "地址要运行时才知道"
OTHER_SITE = "请求的是别的网站"
NO_ENDPOINT = "没有找到对应的后端接口"
NO_METHOD = "有这个路径的接口，但方法对不上"
NO_METHOD_KNOWN = "方法不确定"
A_FILE = "像是静态文件"
TOO_MANY = "路径里有一段要运行时才知道，定不下是哪个接口"
NO_SERVER = "这个仓库里没有找到后端接口"


def place(url: str) -> tuple[str, str]:
    """The path of an address, and the host in front if there is one."""
    url = re.sub(r"[?#].*", "", url, flags=re.S)
    if m := re.match(r"(?:https?:|wss?:)?//([^/]*)", url):
        host = m[1]
        if "." in host or not url.startswith("//"):  # and not "/" + "/users"
            own = HOLE in host or re.match(r"(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(?::|$)", host)
            return re.sub("//+", "/", url[m.end():]) or "/", "" if own else host
    url = re.sub("//+", "/", url)
    return url[1:] if url.startswith(HOLE + "/") else url, ""


class Endpoints:
    def __init__(self, routes: list[dict]) -> None:
        self.routes = [(index, route["method"], self._parts(route["url"]))
                       for index, route in enumerate(routes) if route["kind"] == HTTP]

    def _parts(self, url: str) -> list[tuple[str, re.Pattern | None]]:
        url = url.removeprefix(f"/{DYNAMIC}").removeprefix(DYNAMIC)
        found = []
        # "/" inside a parameter is none between parts.
        for part in re.split(r"/(?![^<{]*[>}])", url.strip("/")):
            if not _PARAM_RE.search(part) and DYNAMIC not in part:
                found.append((part, None))
            elif re.fullmatch(r"[<{][^>}]*(?:path:|:path|:\*)[^>}]*[>}]", part):
                found.append(("**", None))
            else:
                found.append((part, re.compile("".join(
                    (".+" if _PARAM_RE.fullmatch(part) else ".*") if _PARAM_RE.fullmatch(p) or p == DYNAMIC
                    else re.escape(p)
                    for p in re.split(rf"(<[^>]+>|\{{[^}}]+\}}|{DYNAMIC})", part)), re.S)))
        return found

    def _fits(self, parts: list[tuple[str, re.Pattern | None]], asked: list[str]) -> tuple[bool, int, int] | None:
        """How well a path fits, the best first: whether it takes any rest,
        how many parts are only guessed, how many are not the same."""
        guessed = other = 0
        for at, (text, pattern) in enumerate(parts):
            if text == "**":
                return True, guessed, len(asked) - at + other
            if at >= len(asked):
                return None
            part = asked[at]
            if pattern is not None:
                if not pattern.fullmatch(part):
                    return None
                other += 1
            elif text != part:
                if HOLE not in part or not re.fullmatch(".*".join(map(re.escape, part.split(HOLE))), text, re.S):
                    return None
                guessed += 1
        return (False, guessed, other) if len(asked) == len(parts) else None

    def has(self, url: str) -> bool:
        """Whether some endpoint is meant, not only one that takes anything."""
        asked = url.strip("/").split("/")
        return any(parts and parts[0][1] is None and parts[0][0] != "**" and (fit := self._fits(parts, asked))
                   and (not fit[0] or len(parts) > 2) for _, _, parts in self.routes)

    def find(self, methods: list[str], url: str) -> tuple[list[int], str]:
        """The endpoints a request may reach, or none and the reason."""
        path, host = place(url)
        if host:
            return [], OTHER_SITE
        root = path == "/" and not url.startswith(HOLE)
        if not path.strip("/" + HOLE) and not root:
            return [], NO_ADDRESS
        if not self.routes:
            return [], NO_SERVER
        asked = path.strip("/").split("/")
        best: dict[tuple[bool, int, int], list[tuple[int, str]]] = defaultdict(list)
        # "/list" + query: what is glued to the end may be no part of the path.
        for one in dict.fromkeys([path.strip("/"), path.strip("/").rstrip(HOLE).rstrip("/")]):
            if one != path.strip("/") and (path.endswith("/" + HOLE) or not path.endswith(HOLE)):
                continue
            for index, method, parts in self.routes:
                if fit := self._fits(parts, one.split("/")):
                    best[fit].append((index, method))
        if not best:
            if _FILE_RE.search(asked[-1]):
                return [], A_FILE
            return [], NO_ENDPOINT if root or any(part.strip(HOLE) for part in asked) else NO_ADDRESS
        wrong = False
        for fit in sorted(best):
            found = [index for index, method in best[fit] if method in methods or method == ANY
                     or HOLE in "".join(methods) or method == "GET" and "HEAD" in methods]
            if fit[1] and wrong:
                break
            if found:
                return (found, "") if len(found) <= _MOST else ([], TOO_MANY)
            wrong = wrong or not fit[1]
        return [], NO_METHOD if wrong else TOO_MANY


def connect(data: dict, sent: dict[int, list], asked: dict[str, set[str]],
            lines: Callable[[str], list[str]]) -> None:
    """Leads the requests of steps to steps standing for the endpoints."""
    from .chain import CANDIDATES, REQUEST  # needs this module

    endpoints = Endpoints(data["routes"])
    made: dict[int, int] = {}

    def step_of(index: int) -> int:
        if index not in made:
            route = data["routes"][index]
            made[index] = len(data["steps"])
            handler = [] if route["handler"] is None else [
                {"to": route["handler"], "line": route["line"], "way": "call"}]
            data["steps"].append({
                "name": f"{route['method']} {route['url']}", "path": route["path"], "line": route["line"],
                "end": route["line"], "code": "".join(lines(route["path"])[route["line"] - 1:route["line"]]).rstrip(),
                "kind": ENDPOINT, "calls": handler + [
                    {"to": a["to"], "line": a["line"], "way": a["way"]} for a in route["around"]],
                "tables": [], "sql": [], "unknown": []})
        return made[index]

    matched, unmatched, unseen = 0, [], _unseen(data, asked, endpoints, lines)
    for at, requests in sorted(sent.items()):
        step = data["steps"][at]
        for request in requests:
            found: dict[int, None] = {}
            sure, why = [], []
            for url in request["urls"]:
                indexes, reason = endpoints.find(request["methods"], url)
                found.update(dict.fromkeys(indexes))
                sure.append(len(indexes))
                why.append(reason)
            if found:
                matched += 1
                # Methods of one path that all fit are as good as one.
                way = REQUEST if len(found) == 1 and HOLE not in "".join(request["methods"]) else CANDIDATES
                for index in found:
                    to = step_of(index)
                    if all(call["to"] != to for call in step["calls"]):
                        step["calls"].append({"to": to, "line": request["line"], "way": way}
                                             | ({"event": request["event"]} if request.get("event") else {}))
                continue
            shown = min(zip(why, request["urls"]), key=lambda one: (one[0] != TOO_MANY, _ORDER.index(one[0])))
            entry = {"line": request["line"], "method": "、".join(
                NO_METHOD_KNOWN if HOLE in m else m for m in request["methods"]),
                "url": re.sub("(?<!:)//+", "/", shown[1]).replace(HOLE, DYNAMIC) or DYNAMIC, "why": shown[0]}
            step.setdefault("unmatched", []).append(entry)
            unmatched.append({"path": step["path"]} | entry)
        step["calls"].sort(key=lambda call: call["line"])
    data["requests"] = {"matched": matched, "unmatched": sorted(
        unmatched, key=lambda r: (_ORDER.index(r["why"]), r["path"], r["line"])), "unseen": unseen}


def _unseen(data: dict, asked: dict[str, set[str]], endpoints: Endpoints,
            lines: Callable[[str], list[str]]) -> list[dict]:
    """Addresses of endpoints written in files that pages load, where no
    request was found that uses them: a way to send one not known here."""
    waiting = [at for route in data["routes"] if route["kind"] == PAGE
               for at in (route["handler"], *(a["to"] for a in route["around"])) if at is not None]
    seen = set(waiting)
    for at in waiting:
        new = [call["to"] for call in data["steps"][at]["calls"] if call["to"] not in seen]
        seen.update(new)
        waiting += new
    known = {path: {place(url)[0] for url in urls} for path, urls in asked.items()}
    everywhere = {url for urls in known.values() for url in urls}
    servers = {route["path"] for route in data["routes"] if route["kind"] == HTTP}
    pages = {route["url"] for route in data["routes"] if route["kind"] == PAGE}
    found = []
    for path in sorted({data["steps"][at]["path"] for at in seen} - servers):
        for number, line in enumerate(lines(path), 1):
            if line.lstrip().startswith(("//", "*", "/*")) or len(line) > 2000:  # a comment; made by a tool
                continue
            for m in _WRITTEN_RE.finditer(line):
                text, before = m[1], line[:m.start()]
                known_here = everywhere if re.search(r"[\w$\"']\s*[:=]\s*$", before) else known.get(path, ())
                if text in pages or _LINK_RE.search(before) or any(url.startswith(text) for url in known_here):
                    continue
                if before.rstrip().endswith("+") and _WRITTEN_RE.search(before + '"'):
                    continue  # "/notes/" + id + "/archive": the end of one
                url = text + HOLE if text.endswith("/") or line[m.end():m.end() + 2] == "${" else text
                if endpoints.has(url):
                    found.append({"path": path, "line": number, "url": url.replace(HOLE, DYNAMIC)})
    return found


# An address written out, up to what is put in; and where one is only linked to.
_WRITTEN_RE = re.compile(r"""["'`](/[\w~.%-]+(?:/[\w~.%-]*)*)(?=["'`?#]|\$\{)""")
_LINK_RE = re.compile(r"\b(?:href|to|src|action)\s*[=:]\s*\{?$|\b(?:navigate|push|redirect|import|require|from)\s*\(?\s*$")


_ORDER = [NO_METHOD, NO_ENDPOINT, TOO_MANY, NO_SERVER, NO_ADDRESS, A_FILE, OTHER_SITE]
