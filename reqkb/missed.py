"""Whether endpoints may be missing from what was found, and how to say so.

An endpoint reqkb does not know looks like one that nothing affects. So
every answer about endpoints says where others are declared that could not
be read, and which frameworks in use are not supported.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterable

from .entries import HTTP
from .values import Project

# What starts or declares a server, by the package it is imported from.
_UNSUPPORTED = {
    "aiohttp": ("aiohttp", {"web.Application", "web.RouteTableDef"}),
    "ariadne": ("GraphQL（ariadne）", {"make_executable_schema"}),
    "blacksheep": ("BlackSheep", {"Application"}),
    "bottle": ("Bottle", {"Bottle", "route", "get", "post"}),
    "cherrypy": ("CherryPy", {"quickstart", "tree.mount"}),
    "connexion": ("Connexion", {"App", "FlaskApp", "AsyncApp"}),
    "falcon": ("Falcon", {"App", "API", "asgi.App"}),
    "graphene": ("GraphQL（graphene）", {"ObjectType", "Mutation", "Schema"}),
    "grpc": ("gRPC", {"server", "aio.server"}),
    "litestar": ("Litestar", {"Litestar", "Router"}),
    "ninja": ("Django Ninja", {"NinjaAPI", "Router"}),
    "pyramid": ("Pyramid", {"config.Configurator"}),
    "quart": ("Quart", {"Quart", "Blueprint"}),
    "robyn": ("Robyn", {"Robyn"}),
    "sanic": ("Sanic", {"Sanic", "Blueprint"}),
    "starlette": ("Starlette 的路由表", {"routing.Route", "routing.WebSocketRoute"}),
    "strawberry": ("GraphQL（strawberry）", {"Schema", "federation.Schema"}),
    "tornado": ("Tornado", {"web.Application", "web.RequestHandler"}),
}
_KNOWN = {"django": "Django", "fastapi": "FastAPI", "flask": "Flask"}
_SHOWN = 5


def unsupported(project: Project, is_test: Callable[[str], bool]) -> list[dict]:
    """The frameworks in use whose endpoints are not read, each with the
    first place that shows it."""
    found: dict[str, dict] = {}
    for path, file in sorted(project.files.items()):
        packages = file.names.modules & _UNSUPPORTED.keys()
        if not packages or is_test(path) or path in project.outside:
            continue
        used = [(call.func, call.lineno) for call in file.calls]
        used += [(base, node.lineno) for _, node, _ in file.definitions
                 if isinstance(node, ast.ClassDef) for base in node.bases]
        for node, line in sorted(used, key=lambda one: one[1]):
            for value in project.eval(node, path):
                package, _, name = value.name.partition(".")
                if value.kind == "ext" and package in packages and name in _UNSUPPORTED[package][1]:
                    title = _UNSUPPORTED[package][0]
                    found.setdefault(title, {"name": title, "path": path, "line": line})
    return [found[title] for title in sorted(found)]


def without_any(project: Project, is_test: Callable[[str], bool]) -> list[str]:
    """The supported frameworks a project uses. Where no endpoint was
    found, that is worth a word."""
    return sorted({_KNOWN[name] for path, file in project.files.items()
                   if path not in project.outside and not is_test(path)
                   for name in file.names.modules & _KNOWN.keys()})


def incomplete(chains: dict) -> dict | None:
    """What an answer says of endpoints that may be missing; None where
    nothing tells of any."""
    silent = [] if any(route["kind"] == HTTP for route in chains["routes"]) else chains.get("frameworks", ())
    return _said([f"{path}:{line}" for path, line in chains["unclear"]], [
        *(f"用到了 {one['name']}，还不支持，它的接口没有收录（{one['path']}:{one['line']}）"
          for one in chains.get("unsupported", ())),
        *(f"用到了 {name}，但没有找到接口" for name in silent)])


def of_release(unknown: Iterable[dict]) -> dict | None:
    """The same from what a release does not know."""
    rows = list(unknown)
    return _said([at for row in rows if row["reason"] == "declaration" for at in row["at"]], [
        row["detail"] + "".join(f"（{at}）" for at in row["at"]) for row in rows if row["reason"] == "framework"])


def _said(declarations: list[str], frameworks: list[str]) -> dict | None:
    parts = [*([f"有 {len(declarations)} 处接口或任务的声明看不懂，没有收录："
                + "、".join(declarations[:_SHOWN]) + (" 等" if len(declarations) > _SHOWN else "")]
               if declarations else []), *frameworks]
    if not parts:
        return None
    return {"text": f"接口可能没找全。{'；'.join(parts)}。没列出不等于没有影响，请在源码里搜索确认。",
            "declarations": {"total": len(declarations), "places": declarations[:_SHOWN]},
            "frameworks": frameworks}
