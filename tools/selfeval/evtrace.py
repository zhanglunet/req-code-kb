"""Records what really happens while a project's own tests run.

Knows nothing about reqkb. Loaded with ``-p evtrace`` (pytest) or by
``evdjango.py``. Writes one JSON file per process into $EV_OUT.
Repository code is what lies under $EV_ROOT and is not a test.
"""
import atexit
import contextvars
import functools
import inspect
import json
import os
import re
import sys
import threading

ROOT = os.path.realpath(os.environ["EV_ROOT"]) + "/"
OUT = os.environ["EV_OUT"]
TEST = re.compile(r"(^|/)(tests?|testing|e2e)(/|\.py$)|(^|/)(test_[^/]*|[^/]*_test|conftest)\.py$|(^|/)(migrations|alembic)/")
NOW = contextvars.ContextVar("ev_now", default=None)   # (method, route) being served
SQL, EDGES, ENTERED, LINES, SERVED, ROUTES = set(), set(), set(), set(), set(), set()
_seen = {}

def _path(code):
    """Path in the repository, '' for tests, None for anything else."""
    p = _seen.get(code)
    if p is None and code not in _seen:
        f = os.path.realpath(code.co_filename) if code.co_filename[:1] != "<" else ""
        p = f[len(ROOT):] if f.startswith(ROOT) and "/site-packages/" not in f else None
        if p is not None and TEST.search(p):
            p = ""
        _seen[code] = p
    return p

def _start(code, _offset=0):
    p = _path(code)
    if not p:
        return sys.monitoring.DISABLE if p is None else None
    frame = sys._getframe(1)
    _call(frame, code, p)

def _call(frame, code, p):
    now = NOW.get()
    if now is not None:
        ENTERED.add((now, p, code.co_firstlineno, code.co_qualname))
    if code.co_flags & 0x20 or code.co_name == "<module>":     # generators resume from anywhere
        return
    back, direct, steps = frame.f_back, True, 0
    while back is not None and steps < 60:
        q = _path(back.f_code)
        if q == "":
            return
        if q:
            EDGES.add((q, back.f_lineno, back.f_code.co_qualname, p, code.co_firstlineno, code.co_qualname, direct))
            return
        direct, back, steps = False, back.f_back, steps + 1

def _line(code, line):
    p = _path(code)
    if not p:
        return sys.monitoring.DISABLE
    LINES.add((NOW.get(), p, line))

def _profile(frame, event, arg):          # Python 3.11
    if event == "call":
        p = _path(frame.f_code)
        if p:
            _call(frame, frame.f_code, p)

def _trace(frame, event, arg):            # Python 3.11, lines
    p = _path(frame.f_code)
    if not p:
        return None
    now = NOW.get(); done = _left.get((now, frame.f_code))
    if done is None:
        done = _left[now, frame.f_code] = {l for _, _, l in frame.f_code.co_lines() if l}
    if not done:
        return None
    def local(f, e, a):
        if e == "line":
            LINES.add((now, p, f.f_lineno)); done.discard(f.f_lineno)
            if not done:
                return None
        return local
    return local
_left = {}

if sys.version_info >= (3, 12):
    m = sys.monitoring; T = 4
    m.use_tool_id(T, "evtrace")
    m.register_callback(T, m.events.PY_START, _start)
    m.register_callback(T, m.events.LINE, _line)
    m.set_events(T, m.events.PY_START | m.events.LINE)
else:
    sys.setprofile(_profile); threading.setprofile(_profile)
    sys.settrace(_trace); threading.settrace(_trace)

def sql(text):
    now = NOW.get()
    if now is not None:
        f, at, auto = sys._getframe(2), "", False
        while f is not None:              # the nearest line of the repository, and whether the
            name = f.f_code.co_filename   # ORM itself went to fetch a relation
            auto = auto or name.endswith("/sqlalchemy/orm/strategies.py")
            q = _path(f.f_code)
            if q: at = f"{q}:{f.f_lineno}"; break
            f = f.f_back
        SQL.add((now, str(text)[:20000], at, auto))

def serving(method, route, call):
    if NOW.get() is not None:             # a request made while serving one
        return call()
    token = NOW.set((method, route)); SERVED.add((method, route))
    try:
        return call()
    finally:
        NOW.reset(token)

def _module(view):
    while isinstance(view, functools.partial): view = view.func
    view = getattr(view, "view_class", None) or getattr(view, "cls", None) or view
    f = getattr(sys.modules.get(getattr(view, "__module__", "") or ""), "__file__", "") or ""
    f = os.path.realpath(f)
    return f[len(ROOT):] if f.startswith(ROOT) and "/site-packages/" not in f else ""

def after(name, patch):
    """Patch a module once it has been imported."""
    try:
        __import__(name)
    except ImportError:
        return
    patch(sys.modules[name])

def flask(mod):
    old = mod.Flask.dispatch_request
    def dispatch(self):
        r = mod.request
        rule = r.url_rule.rule if r.url_rule else "<none>"
        for u in self.url_map.iter_rules():
            ROUTES.add((tuple(sorted(u.methods - {"HEAD", "OPTIONS"})), u.rule, _module(self.view_functions.get(u.endpoint))))
        return serving(r.method, rule, lambda: old(self))
    mod.Flask.dispatch_request = dispatch

def fastapi(mod):
    old = mod.APIRoute.handle
    async def handle(self, scope, receive, send):
        if NOW.get() is not None:
            return await old(self, scope, receive, send)
        path = self.path_format
        if hasattr(mod, "_get_scope_effective_route_context"):   # routers are joined late in new versions
            whole = mod._get_scope_effective_route_context(scope)
            if whole is not None and whole.original_route is self:
                path = whole.path_format
        key = (scope["method"], path); token = NOW.set(key); SERVED.add(key)
        try:
            return await old(self, scope, receive, send)
        finally:
            NOW.reset(token)
    mod.APIRoute.handle = handle
    import fastapi as f
    call = f.FastAPI.__call__
    async def app(self, scope, receive, send):
        if self not in _apps:
            _apps.add(self)
            def walk(routes, pre=""):
                for r in routes:
                    if isinstance(r, mod.APIRoute):
                        ROUTES.add((tuple(sorted(r.methods - {"HEAD", "OPTIONS"})), pre + r.path_format, _module(r.endpoint)))
            if hasattr(mod, "_iter_routes_with_context"):
                for r, whole in mod._iter_routes_with_context(self.routes):
                    if isinstance(r, mod.APIRoute):
                        w = whole or r
                        ROUTES.add((tuple(sorted(w.methods - {"HEAD", "OPTIONS"})), w.path_format, _module(r.endpoint)))
            else:
                walk(self.routes)
        return await call(self, scope, receive, send)
    f.FastAPI.__call__ = app
_apps = set()

def sqlalchemy(mod):
    from sqlalchemy import event
    @event.listens_for(mod.Engine, "before_cursor_execute")
    def before(conn, cursor, statement, parameters, context, many):
        sql(statement)

def django(mod):
    from django.db.backends import utils
    for name in ("execute", "executemany"):
        def wrap(old):
            def run(self, q, *a, **k):
                sql(q); return old(self, q, *a, **k)
            return run
        setattr(utils.CursorWrapper, name, wrap(getattr(utils.CursorWrapper, name)))
    def later(response):
        """A template is rendered after the view, and that is where lists are read."""
        if callable(getattr(response, "render", None)):
            response._ev_now = NOW.get()
        return response
    from django.template.response import SimpleTemplateResponse
    render = SimpleTemplateResponse.render
    def rendered(self):
        key = getattr(self, "_ev_now", None)
        if key is None or NOW.get() is not None:
            return render(self)
        token = NOW.set(key)
        try:
            return render(self)
        finally:
            NOW.reset(token)
    SimpleTemplateResponse.render = rendered
    old = mod.BaseHandler.make_view_atomic
    def make(self, view):
        view = old(self, view)
        if inspect.iscoroutinefunction(view):
            @functools.wraps(view)
            async def awaited(request, *a, **k):   # serving until the view is done
                routes()
                if NOW.get() is not None:
                    return await view(request, *a, **k)
                key = (request.method, "/" + request.resolver_match.route)
                token = NOW.set(key); SERVED.add(key)
                try:
                    return later(await view(request, *a, **k))
                finally:
                    NOW.reset(token)
            return awaited
        def served(request, *a, **k):
            routes()
            return serving(request.method, "/" + request.resolver_match.route, lambda: later(view(request, *a, **k)))
        return functools.wraps(view)(served) if hasattr(view, "__name__") else served
    mod.BaseHandler.make_view_atomic = make
    done = []
    def routes():
        if done: return
        done.append(1)
        from django.urls import URLPattern, get_resolver
        def walk(patterns, pre):
            for p in patterns:
                here = pre + str(p.pattern)
                if isinstance(p, URLPattern):
                    ROUTES.add((("ANY",), "/" + here, _module(p.callback)))
                else:
                    walk(p.url_patterns, here)
        walk(get_resolver().url_patterns, "")

def install():
    after("flask", flask); after("fastapi.routing", fastapi)
    after("sqlalchemy.engine", sqlalchemy); after("django.core.handlers.base", django)
install()

def dump():
    if sys.version_info >= (3, 12): sys.monitoring.set_events(4, 0)
    else: sys.setprofile(None); sys.settrace(None)
    with open(f"{OUT}/{os.getpid()}.json", "w") as f:
        json.dump({k: sorted(v, key=repr) for k, v in dict(sql=SQL, edges=EDGES, entered=ENTERED,
                   lines=LINES, served=SERVED, routes=ROUTES).items()}, f)
atexit.register(dump)
def pytest_sessionfinish(session): dump()
