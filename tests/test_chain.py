"""From an endpoint to its functions, SQL and tables."""

import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path[:0] = [os.path.join(os.path.dirname(__file__), ".."), os.path.dirname(__file__)]

from test_trace import Repo

from reqkb import chain
from reqkb.cli import main
from reqkb.sqltables import HOLE, looks_like_sql, tables_in
from reqkb.values import Project


def found(files: dict[str, str]) -> dict[str, dict[str, list[str]]]:
    """{"GET /posts": {"post": ["read"]}} for the files given."""
    data = chain.chains_of(files)
    return {f"{r['method']} {r['url']}": {
        name: sorted(t["how"] - {"mention"} or t["how"]) for name, t in chain.tables_of(data, r).items()}
        for r in data["routes"]}


class SqlTables(unittest.TestCase):
    def check(self, sql: str, *expected: tuple[str, str]) -> None:
        self.assertEqual(tables_in(sql), list(expected), sql)

    def test_statements(self):
        self.check("SELECT p.id FROM post p JOIN user u ON p.author = u.id",
                   ("post", "read"), ("user", "read"))
        self.check("INSERT INTO post (title) VALUES (?)", ("post", "write"))
        self.check("UPDATE post SET title = ? WHERE id = ?", ("post", "write"))
        self.check("DELETE FROM post WHERE id IN (SELECT id FROM old)",
                   ("post", "write"), ("old", "read"))
        self.check("CREATE TABLE IF NOT EXISTS log (id int)", ("log", "schema"))
        self.check("insert into a select * from b on conflict do update set x = 1",
                   ("a", "write"), ("b", "read"))
        self.check("select 1 from a, b as c, (select 2 from d) e where x",
                   ("a", "read"), ("b", "read"), ("d", "read"))

    def test_what_is_no_table(self):
        self.check("WITH x AS (SELECT * FROM a), y (k) AS (SELECT 1 FROM x) SELECT * FROM x, y",
                   ("a", "read"))
        self.check("SELECT extract(year FROM ts) FROM t WHERE a IS DISTINCT FROM b", ("t", "read"))
        self.check("SELECT * FROM generate_series(1, 2)")
        self.check("SELECT 'from x' FROM a -- from y\nFOR UPDATE", ("a", "read"))

    def test_names(self):
        self.check('SELECT * FROM public."Big one"', ("public.Big one", "read"))
        self.check(f"SELECT * FROM log_{HOLE}", ("<dynamic>", "read"))

    def test_prose_is_not_sql(self):
        self.assertTrue(looks_like_sql("\n  -- all\n  select 1"))
        self.assertFalse(looks_like_sql("Selected from the list"))


class Branches(unittest.TestCase):
    """What the arguments of a call keep from running is not certain."""

    LOG = ("def log():\n    db.execute('INSERT INTO log VALUES (1)')\n")

    def sure(self, function: str, *calls: str) -> list[bool]:
        """Whether each call, alone in an endpoint, certainly writes the log."""
        routes = "".join(f"@app.get('/{n}')\ndef view{n}(x):\n    {call}\n"
                         for n, call in enumerate(calls))
        data = chain.chains_of({"app.py": (
            "from flask import Flask\napp = Flask(__name__)\n" + self.LOG + function + routes)})
        return [chain.tables_of(data, r)["log"]["sure"] for r in data["routes"]]

    def test_flags(self):
        self.assertEqual(self.sure(
            "def save(x, notify=False):\n    if notify:\n        log()\n",
            "save(x)", "save(x, True)", "save(x, notify=True)", "save(x, notify=x)", "save(*x)",
            "save(x, **x)"), [False, True, True, True, True, True])

    def test_both_sides_and_what_comes_after(self):
        self.assertEqual(self.sure(
            "def save(kind):\n    if kind == 'a':\n        return 1\n    elif kind in ('b', 'c'):\n"
            "        pass\n    else:\n        raise ValueError\n    log()\n",
            "save('a')", "save('b')", "save('d')", "save(x)"), [False, True, False, True])

    def test_a_use_in_the_function_itself(self):
        self.assertEqual(self.sure(
            "def save(mode='fast'):\n    if mode != 'fast' and mode is not None:\n"
            "        db.execute('INSERT INTO log VALUES (2)')\n",
            "save()", "save(None)", "save('safe')", "save(x)"), [False, False, True, True])

    def test_members_of_a_class(self):
        mode = "class Mode(Enum):\n    FAST = 1\n    SAFE = 2\n    USUAL = 1\n    NEW = make()\n"
        save = "def save(mode=Mode.FAST):\n    if mode == Mode.FAST:\n        log()\n"
        calls = ("save()", "save(Mode.SAFE)", "save(Mode.USUAL)", "save(Mode.NEW)")
        self.assertEqual(self.sure(mode + save, *calls), [True, False, True, True])
        # Two classes of one name may give two values.
        self.assertEqual(self.sure(mode + mode + save.replace("==", "!="), "save()"), [True])
        # Nothing is known of a class from elsewhere.
        self.assertEqual(self.sure(save, *calls), [True] * 4)

    def test_a_dataclass_hands_on_only_some_arguments(self):
        box = ("from dataclasses import InitVar, dataclass\n@dataclass\nclass Box:\n"
               "    name: str\n    notify: InitVar[bool] = False\n"
               "    def __post_init__(self, notify):\n        if notify:\n            log()\n")
        self.assertEqual(self.sure(box, "Box('', True)"), [True])

    def test_being_the_same_object_is_more_than_being_equal(self):
        self.assertEqual(self.sure(
            "def save(flag):\n    if flag is True:\n        return\n    log()\n",
            "save(1)", "save(True)", "save(None)"), [True, False, True])

    def test_a_parameter_given_another_value(self):
        self.assertEqual(self.sure(
            "def save(notify=False):\n    notify = notify or ask()\n    if notify:\n        log()\n",
            "save()"), [True])

    def test_one_way_that_runs_it_is_enough(self):
        save = "def save(notify=False):\n    if notify:\n        log()\n"
        self.assertEqual(self.sure(save, "save(); other()", "save()\n    save(True)",
                                   "save(True)\n    save()"), [False, True, True])
        # Two places in one function lead to the same one.
        self.assertEqual(self.sure(
            "def save(kind):\n    if kind == 'a':\n        log()\n    if kind == 'b':\n        log()\n",
            "save('b')", "save('c')"), [True, False])

    def test_methods(self):
        box = ("class Box:\n    def __init__(self, notify=False):\n        if notify:\n            log()\n"
               "    def save(self, notify):\n        if notify:\n            log()\n"
               "    @staticmethod\n    def put(notify):\n        if notify:\n            log()\n")
        self.assertEqual(self.sure(box, "Box()", "Box(True)", "Box().save(False)", "Box().save(True)",
                                   "Box.save(x, False)", "Box.put(False)", "Box.put(True)"),
                         [False, True, False, True, False, False, True])
        self.assertEqual(self.sure(box, "put = Box.put\n    put(True)", "put = Box.put\n    put(False)",
                                   "save = Box().save\n    save(True)", "save = Box.save\n    save(x, True)"),
                         [True, False, True, True])

    def test_it_is_said_where_it_is_shown(self):
        data = chain.chains_of({"app.py": (
            "from flask import Flask\napp = Flask(__name__)\n" + self.LOG
            + "def save(notify=False):\n    if notify:\n        log()\n"
            "@app.get('/')\ndef view():\n    save()\n")})
        text = chain.render(data, {"kind": "routes", "routes": data["routes"]})
        self.assertIn("→ log  app.py:3（第 7 行调用）  [按传入的参数走不到这里，不一定执行]", text)
        self.assertIn("涉及的表：log（写，不一定走到）", text)


class Flask(unittest.TestCase):
    APP = {
        "app/__init__.py": (
            "from flask import Flask\n"
            "from app import blog\n"
            "def create_app():\n"
            "    app = Flask(__name__)\n"
            "    app.register_blueprint(blog.bp, url_prefix='/blog')\n"
            "    return app\n"),
        "app/db.py": "def get_db():\n    return connect()\n",
        "app/blog.py": (
            "from flask import Blueprint\n"
            "from .db import get_db\n"
            "bp = Blueprint('blog', __name__)\n"
            "@bp.route('/')\n"
            "def index():\n"
            "    return get_db().execute('SELECT * FROM post').fetchall()\n"
            "def get_post(id):\n"
            "    return get_db().execute('SELECT * FROM post JOIN user').fetchone()\n"
            "@bp.route('/<int:id>/update', methods=('GET', 'POST'))\n"
            "def update(id):\n"
            "    get_post(id)\n"
            "    get_db().execute('UPDATE post SET title = ?', (1,))\n")}

    def test_endpoints_to_tables(self):
        self.assertEqual(found(self.APP), {
            "GET /blog/": {"post": ["read"]},
            "GET /blog/<int:id>/update": {"post": ["read", "write"], "user": ["read"]},
            "POST /blog/<int:id>/update": {"post": ["read", "write"], "user": ["read"]}})

    def test_each_step_has_its_place(self):
        data = chain.chains_of(self.APP)
        route = next(r for r in data["routes"] if r["method"] == "POST")
        self.assertEqual((route["path"], route["line"]), ("app/blog.py", 9))
        step = data["steps"][route["handler"]]
        self.assertEqual((step["name"], step["line"], step["end"]), ("update", 9, 12))
        called = {data["steps"][c["to"]]["name"]: c["line"] for c in step["calls"]}
        self.assertEqual(called, {"get_post": 11, "get_db": 12})
        self.assertEqual(step["sql"], [{"line": 12, "text": "UPDATE post SET title = ?"}])

    def test_a_file_with_only_relative_imports(self):
        self.assertEqual(found({
            "app/__init__.py": "from flask import Flask\napp = Flask(__name__)\n",
            "app/views.py": "from . import app\n@app.get('/x')\ndef x(): pass\n"}), {"GET /x": {}})

    def test_a_blueprint_mounted_nowhere_is_kept_and_marked(self):
        data = chain.chains_of({"app/__init__.py": "", "app/blog.py": (
            "from flask import Blueprint\nbp = Blueprint('b', __name__, url_prefix='/b')\n"
            "@bp.get('/x')\ndef x(): pass\n")})
        self.assertEqual(data["routes"][0]["url"], "/b/x")
        self.assertIn("没有找到它挂在哪个应用下", data["routes"][0]["unknown"][0])

    def test_views_as_classes(self):
        self.assertEqual(found({"app.py": (
            "from flask import Flask\nfrom flask.views import MethodView\n"
            "app = Flask(__name__)\n"
            "class Items(MethodView):\n"
            "    def get(self): self.db.execute('SELECT * FROM item')\n"
            "    def post(self): self.db.execute('INSERT INTO item VALUES (1)')\n"
            "app.add_url_rule('/items', view_func=Items.as_view('items'))\n")}),
            {"GET /items": {"item": ["read"]}, "POST /items": {"item": ["write"]}})

    def test_an_api_class_handed_on_by_another_file(self):
        self.assertEqual(list(found({
            "extensions.py": "from flask_restx import Api, Resource\n",
            "api.py": ("from flask import Blueprint\nfrom extensions import Api as Rest\n"
                       "bp = Blueprint('api', __name__)\napi = Rest(bp, prefix='/v1')\n"),
            "views.py": ("from extensions import Resource\nfrom api import api\n"
                         "@api.route('/items')\nclass Items(Resource):\n    def get(self): return []\n"),
            "app.py": ("from flask import Flask\nfrom api import bp\nimport views\napp = Flask(__name__)\n"
                       "app.register_blueprint(bp, url_prefix='/api')\n")})), ["GET /api/v1/items"])

    def test_classes_of_flask_restx(self):
        urls = found({"api.py": (
            "from flask import Blueprint\nfrom flask_restx import Api\n"
            "from tags import ns\nfrom users import users\n"
            'bp = Blueprint("api", __name__, url_prefix="/api")\n'
            'api = Api(bp, prefix="/v1")\napi.add_namespace(ns)\n'
            'api.add_namespace(users, "/people")\nmine = api.namespace("mine")\n'
            '@mine.route("/")\nclass Mine:\n    def get(self): return 1\n'),
            "tags.py": (
            "from flask_restx import Namespace, Resource\nns = Namespace('tags')\n"
            '@ns.route("", "/all")\nclass Tags(Resource):\n    @ns.doc(id="x")\n'
            '    def get(self): db.execute("select * from tag")\n'
            '    def post(self): db.execute("insert into tag values (1)")\n'
            "    def helper(self): return 1\n"),
            "users.py": (
            "from flask_restx import Namespace, Resource\n"
            "users = Namespace('users', path='/users')\n"
            '@users.route("/<int:id>")\n@users.param("id", "which")\nclass User(Resource):\n'
            "    def delete(self, id): return 1\n"),
            "app.py": (
            "from flask import Flask\nfrom api import bp\n"
            "app = Flask(__name__)\napp.register_blueprint(bp)\n")})
        read, write = {"tag": ["read"]}, {"tag": ["write"]}
        self.assertEqual(urls, {
            "GET /api/v1/tags": read, "POST /api/v1/tags": write,
            "GET /api/v1/tags/all": read, "POST /api/v1/tags/all": write,
            "DELETE /api/v1/people/<int:id>": {}, "GET /api/v1/mine/": {}})

    def test_an_api_by_another_name_and_a_namespace_in_its_own_file(self):
        urls = found({
            "app.py": ("from flask import Flask, Blueprint\nfrom flask_restx import Api as RestApi\n"
                       "app = Flask(__name__)\nbp = Blueprint('b', __name__, url_prefix='/api')\n"
                       "api = RestApi(bp, prefix='/v1')\napp.register_blueprint(bp)\n"),
            "spaces.py": "from app import api\nitems = api.namespace('items')\n",
            "views.py": ("from flask_restx import Resource\nfrom spaces import items\n"
                         "@items.route('/all')\nclass All(Resource):\n    def get(self): return 1\n")})
        self.assertEqual(urls, {"GET /api/v1/items/all": {}})

    def test_resources_added_to_an_api(self):
        code = ("from flask import Flask\nfrom flask_restful import Api, Resource\n"
                "app = Flask(__name__)\nclass Post(Resource):\n"
                "    def get(self): return 1\n    def put(self): return 1\n%s")
        for made in ('api = Api(app)\napi.add_resource(Post, "/post", "/old")\n',
                     'api = Api()\napi.add_resource(Post, "/post", "/old")\napi.init_app(app)\n'):
            data = chain.chains_of({"app.py": code % made})
            self.assertEqual({f"{r['method']} {r['url']}": r["unknown"] for r in data["routes"]},
                             {"GET /post": [], "PUT /post": [], "GET /old": [], "PUT /old": []})

    def test_a_declaration_that_cannot_be_followed_is_told(self):
        data = chain.chains_of({"app.py": (
            "from flask import Blueprint\n"
            "def register(bp: Blueprint, rule, view):\n"
            "    bp.add_url_rule(rule, view_func=view)\n")})
        self.assertEqual(data["unclear"], [["app.py", 3]])
        self.assertIn("app.py:3", chain.summary(data))

    def test_a_function_its_module_makes_at_run_time_is_told(self):
        data = chain.chains_of({
            "app.py": ("from flask import Flask\nfrom lazy import work\napp = Flask(__name__)\n"
                       "@app.get('/x')\ndef x(): work()\n"),
            "lazy/__init__.py": "def __getattr__(name): return load(name)\n",
            "lazy/jobs.py": "def work(): pass\n"})
        self.assertEqual(data["steps"][data["routes"][0]["handler"]]["unknown"],
                         [{"line": 5, "what": "work()", "common": False}])

    def test_models_and_relations(self):
        models = (
            "from flask_sqlalchemy import SQLAlchemy\n"
            "import sqlalchemy as sa\nimport sqlalchemy.orm as so\n"
            "db = SQLAlchemy()\n"
            "followers = sa.Table('followers', db.metadata)\n"
            "class BlogUser(db.Model):\n"
            "    id = db.Column(db.Integer, primary_key=True)\n"
            "    name = db.Column(db.String)\n"
            "    followers: so.WriteOnlyMapped['BlogUser'] = so.relationship(secondary=followers)\n"
            "    def rename(self, name): self.name = name\n"
            "    def follow(self, user): self.followers.add(user)\n"
            "@login.user_loader\n"
            "def load(id): return db.session.get(BlogUser, id)\n")
        app = (
            "from flask import Flask\nfrom flask_login import current_user\nimport sqlalchemy as sa\n"
            "from models import BlogUser, db\napp = Flask(__name__)\n"
            "@app.get('/all')\ndef all(): return db.session.scalars(sa.select(BlogUser)).all()\n"
            "@app.get('/count')\ndef count():\n"
            "    return db.session.scalar(sa.select(sa.func.count(BlogUser.id)))\n"
            "@app.post('/new')\ndef new():\n    user = BlogUser()\n    db.session.add(user)\n"
            "@app.post('/name')\ndef name(): current_user.rename('x')\n"
            "@app.post('/follow')\ndef follow(): current_user.follow(None)\n"
            "@app.post('/gone')\ndef gone():\n"
            "    db.session.execute(sa.delete(BlogUser).where(BlogUser.id == 1))\n")
        self.assertEqual(found({"models.py": models, "app.py": app}), {
            "GET /all": {"blog_user": ["read"]},
            "GET /count": {"blog_user": ["read"]},
            "POST /new": {"blog_user": ["write"]},
            "POST /name": {"blog_user": ["write"]},
            "POST /follow": {"blog_user": ["mention"], "followers": ["write"]},
            "POST /gone": {"blog_user": ["write"]}})


class Repositories(unittest.TestCase):
    """One class doing the same to whatever model it is given."""

    MODELS = ("from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column\n"
              "class Base(DeclarativeBase): pass\n"
              "class Mixin:\n    def change(self, **new):\n"
              "        for k, v in new.items(): setattr(self, k, v)\n"
              "        self.touch()\n    def touch(self): pass\n"
              "class User(Base, Mixin):\n    __tablename__ = 'user'\n"
              "    id: Mapped[int] = mapped_column(primary_key=True)\n"
              "    def touch(self): return 1\n"
              "class Tag(Base):\n    __tablename__ = 'tag'\n"
              "    id: Mapped[int] = mapped_column(primary_key=True)\n")
    GENERIC = ("from sqlalchemy import select\n"
               "class Repo:\n    def __init__(self, session, model: type):\n"
               "        self.session = session\n        self.model = model\n"
               "    def query(self): return select(self.model)\n"
               "    def all(self): return self.session.execute(self.query()).scalars().all()\n"
               "    def create(self, data):\n        new = self.model(**data)\n"
               "        self.session.add(new)\n"
               "    def size(self): return 1\n"
               "class Scoped(Repo):\n    def __init__(self, session, model: type, *, group=None):\n"
               "        super().__init__(session, model)\n        self.group = group\n")
    APP = ("from fastapi import FastAPI\nfrom repos import Repo, Scoped\n"
           "from models import Tag, User\napp = FastAPI()\n"
           "class All:\n    def __init__(self, session): self.session = session\n"
           "    @property\n    def users(self) -> Repo: return Repo(self.session, User)\n"
           "    @property\n    def tags(self) -> Scoped:\n"
           "        return Scoped(self.session, Tag, group=1)\n"
           "class Mixin:\n    repo: Repo\n    def __init__(self, repo: Repo): self.repo = repo\n"
           "    def make(self, data): return self.repo.create(data)\n"
           "@app.get('/users')\ndef users(): return All(s).users.all()\n"
           "@app.get('/tags')\ndef tags(): return All(s).tags.all()\n"
           "@app.post('/tags')\ndef new_tag(): return Mixin(All(s).tags).make({})\n")

    def test_the_model_given_to_the_constructor(self):
        files = {"models.py": self.MODELS, "repos.py": self.GENERIC, "app.py": self.APP}
        self.assertEqual(found(files), {"GET /users": {"user": ["read"]}, "GET /tags": {"tag": ["read"]},
                                        "POST /tags": {"tag": ["write"]}})

    def test_the_same_function_is_kept_apart_only_where_it_differs(self):
        data = chain.chains_of({"models.py": self.MODELS, "repos.py": self.GENERIC, "app.py": self.APP + (
            "@app.get('/sizes')\ndef sizes(): return All(s).tags.size() + All(s).users.size()\n")})
        names = [step["name"] for step in data["steps"]]
        self.assertEqual((names.count("Repo.query"), names.count("Repo.size")), (2, 1))

    def test_the_model_named_by_a_subclass(self):
        files = {"models.py": self.MODELS, "app.py": (
            "from flask import Flask\nfrom sqlalchemy import select\nfrom models import Tag, User\n"
            "app = Flask(__name__)\n"
            "class Repo:\n    model = None\n    def all(self): return session.execute(self.query())\n"
            "    def query(self): return select(self.model)\n"
            "class Users(Repo): model = User\nclass Tags(Repo):\n    def query(self): return select(Tag)\n"
            "@app.route('/users')\ndef users(): return Users().all()\n"
            "@app.route('/tags')\ndef tags(): return Tags().all()\n")}
        self.assertEqual(found(files), {"GET /users": {"user": ["read"]}, "GET /tags": {"tag": ["read"]}})

    def test_a_row_changed_by_a_method_it_inherits(self):
        files = {"models.py": self.MODELS, "app.py": (
            "from flask import Flask\nfrom models import User\napp = Flask(__name__)\n"
            "@app.route('/users', methods=['PUT'])\ndef change():\n"
            "    user = User()\n    user.change(name='x')\n")}
        self.assertIn("write", found(files)["PUT /users"]["user"])

    def test_objects_made_with_each_other_end(self):
        files = {"app.py": (
            "from flask import Flask\napp = Flask(__name__)\nclass M: pass\n"
            "class Node:\n    def __init__(self, above, model):\n"
            "        self.above = above\n        self.model = model\n"
            "    def below(self): return Node(self, M).below()\n"
            "@app.route('/')\ndef home(): return Node(None, M).below()\n")}
        self.assertEqual(found(files), {"GET /": {}})

    def test_a_row_only_made_is_not_written(self):
        code = ("from flask import Flask\nfrom sqlalchemy.orm import DeclarativeBase\napp = Flask(__name__)\n"
                "class Base(DeclarativeBase): pass\nclass User(Base):\n    __tablename__ = 'user'\n"
                "    def __init__(self, **new):\n        for k, v in new.items(): setattr(self, k, v)\n"
                "@app.route('/')\ndef home(): return User(name='x')\n")
        self.assertNotIn("write", found({"app.py": code})["GET /"].get("user", []))

    def test_a_call_is_certain_though_another_one_is_only_named(self):
        files = {"models.py": self.MODELS, "app.py": (
            "from flask import Flask\nfrom models import Tag, User\napp = Flask(__name__)\n"
            "class Repo:\n    def __init__(self, model): self.model = model\n"
            "    def save(self): db.execute('insert into log values (1)')\n"
            "@app.route('/')\ndef home():\n    fn = Repo(User).save\n    return helper(Repo(Tag).save())\n")}
        data = chain.chains_of(files)
        self.assertTrue(chain.tables_of(data, data["routes"][0])["log"]["sure"])

    def test_a_model_kept_by_a_bare_type(self):
        for note in ("type", "Type", "typing.Type", "type | None", "type[Base]"):
            files = {"models.py": self.MODELS, "app.py": (
                "import typing\nfrom typing import Type\nfrom flask import Flask\n"
                "from sqlalchemy import select\nfrom models import Base, User\napp = Flask(__name__)\n"
                f"class Repo:\n    def __init__(self, model: {note}): self.model = model\n"
                "    def all(self): return session.execute(select(self.model))\n"
                "@app.route('/')\ndef home(): return Repo(User).all()\n")}
            self.assertEqual(found(files), {"GET /": {"user": ["read"]}}, note)

    def test_versions_that_skip_other_lines_are_kept_apart(self):
        files = {"app.py": (
            "from flask import Flask\napp = Flask(__name__)\n"
            "class Writer:\n    def save(self, flag=False):\n"
            "        if flag:\n            db.execute('insert into log values (1)')\n"
            "class Wrapper:\n    def __init__(self, target): self.target = target\n"
            "    def go(self): return self.target.save(True)\n"
            "class Holder:\n    def __init__(self, model): self.model = model\n"
            "    def save(self, flag=False):\n"
            "        if flag:\n            db.execute('insert into log values (1)')\n"
            "class A: pass\n"
            "@app.route('/a')\ndef a(): return Wrapper(Holder).go()\n"
            "@app.route('/b')\ndef b(): return Wrapper(Holder(A)).go()\n")}
        data = chain.chains_of(files)
        self.assertEqual([chain.tables_of(data, r)["log"]["sure"] for r in data["routes"]], [False, True])

    def test_relations_loaded_in_a_row(self):
        head = ("from flask import Flask\nfrom sqlalchemy import select\n"
                "from sqlalchemy.orm import DeclarativeBase, Mapped, joinedload, relationship, selectinload\n"
                "app = Flask(__name__)\nclass Base(DeclarativeBase): pass\n"
                "class Note(Base): __tablename__ = 'note'\n"
                "class Tag(Base):\n    __tablename__ = 'tag'\n    notes: Mapped[list['Note']] = relationship()\n"
                "class Post(Base):\n    __tablename__ = 'post'\n    tag: Mapped['Tag'] = relationship()\n"
                "@app.route('/')\ndef home():\n    return session.execute(select(Post).options(%s))\n")
        for one, tag, note in (("joinedload(Post.tag).selectinload(Tag.notes)", "read", "mention"),
                               ("selectinload(Post.tag).joinedload(Tag.notes)", "mention", "mention"),
                               ("joinedload(Post.tag).joinedload(Tag.notes)", "read", "read")):
            self.assertEqual(found({"app.py": head % one})["GET /"],
                             {"post": ["read"], "tag": [tag], "note": [note]}, one)

    def test_relations_loaded_with_a_query(self):
        files = {"app.py": (
            "from flask import Flask\nfrom sqlalchemy import select\n"
            "from sqlalchemy.orm import DeclarativeBase, Mapped, joinedload, relationship, selectinload\n"
            "app = Flask(__name__)\nclass Base(DeclarativeBase): pass\n"
            "class Tag(Base): __tablename__ = 'tag'\nclass Note(Base): __tablename__ = 'note'\n"
            "class Post(Base):\n    __tablename__ = 'post'\n"
            "    tag: Mapped['Tag'] = relationship()\n    notes: Mapped[list['Note']] = relationship()\n"
            "@app.route('/')\ndef home():\n    return session.execute(select(Post).options("
            "joinedload(Post.tag), selectinload(Post.notes)))\n")}
        self.assertEqual(found(files), {
            "GET /": {"post": ["read"], "tag": ["read"], "note": ["mention"]}})

    def test_relations_a_model_always_loads(self):
        head = ("from flask import Flask\nfrom flask_sqlalchemy import SQLAlchemy\napp = Flask(__name__)\n"
                "db = SQLAlchemy(app)\n"
                "tagged = db.Table('tagged', db.Column('post_id'), db.Column('tag_id'))\n"
                "class Tag(db.Model):\n    __tablename__ = 'tag'\n    id = db.Column(db.Integer)\n"
                "class Note(db.Model):\n    __tablename__ = 'note'\n"
                "    tag = db.relationship('Tag', lazy='joined')\n"
                "class Post(db.Model):\n    __tablename__ = 'post'\n    id = db.Column(db.Integer)\n"
                "    note = db.relationship('Note', lazy=%r)\n    tags = db.relationship('Tag', secondary=%s%s)\n"
                "@app.route('/')\ndef home():\n    return %s\n")
        whole, both = "Post.query.all()", {"post": ["read"], "note": ["read"], "tag": ["read"]}
        for lazy, named, more, asked, tables in (
                ("joined", "tagged", "", whole, both),
                ("joined", "tagged", "", "db.session.get(Post, 1)", both),
                ("joined", "tagged", "", "Post.query.filter_by(id=1).count()", {"post": ["read"]}),
                ("joined", "tagged", "", "Post.query.with_entities(Post.id).all()", {"post": ["read"]}),
                ("joined", "tagged", "", "Post.query.scalar()", both),
                ("joined", "tagged", "", "db.session.execute(db.select(Post).with_only_columns(Post.id))",
                 {"post": ["read"]}),
                ("selectin", "tagged", "", whole, {"post": ["read"], "note": ["mention"], "tag": ["mention"]}),
                ("select", "tagged", "", whole, {"post": ["read"]}),
                ("select", "'tagged'", ", lazy='joined'", whole, {"post": ["read"], "tagged": ["read"], "tag": ["read"]}),
                ("select", "tagged", ", lazy='selectin'", whole,
                 {"post": ["read"], "tagged": ["mention"], "tag": ["mention"]})):
            with self.subTest((lazy, named, more, asked)):
                self.assertEqual(found({"app.py": head % (lazy, named, more, asked)})["GET /"], tables)

    def test_a_query_says_how_to_load(self):
        head = ("from flask import Flask\nfrom sqlalchemy import select\n"
                "from sqlalchemy.orm import lazyload, raiseload, selectinload\n"
                "from flask_sqlalchemy import SQLAlchemy\napp = Flask(__name__)\ndb = SQLAlchemy(app)\n"
                "class Note(db.Model): __tablename__ = 'note'\n"
                "class Post(db.Model):\n    __tablename__ = 'post'\n    id = db.Column(db.Integer)\n"
                "    note = db.relationship('Note', lazy='joined')\n"
                "    other = db.relationship('Note')\n"
                "@app.route('/')\ndef home():\n    return %s\n")
        for asked, note in (("Post.query.options(lazyload(Post.note)).all()", None),
                            ("Post.query.options(raiseload('*')).filter_by(id=1).first()", None),
                            ("Post.query.options(lazyload(Post.other)).all()", ["read"]),
                            ("Post.query.options(selectinload(Post.note)).all()", ["mention"]),
                            ("db.session.execute(select(Post).options(lazyload(Post.note)))", None),
                            ("db.session.query(Post).options(lazyload(Post.note)).all()", None),
                            ("db.session.get(Post, 1, options=[lazyload(Post.note)])", None),
                            ("db.session.execute(select(Post))", ["read"])):
            with self.subTest(asked):
                self.assertEqual(found({"app.py": head % asked})["GET /"],
                                 {"post": ["read"]} | ({"note": note} if note else {}))

    def test_the_table_between_two(self):
        head = ("from flask import Flask\nfrom sqlalchemy import Column, Table, select\n"
                "from sqlalchemy.orm import DeclarativeBase, Mapped, joinedload, relationship, selectinload\n"
                "app = Flask(__name__)\nclass Base(DeclarativeBase): pass\n"
                "tagged = Table('tagged', Base.metadata, Column('post_id'))\n"
                "class Tag(Base): __tablename__ = 'tag'\n"
                "class Post(Base):\n    __tablename__ = 'post'\n"
                "    tags: Mapped[list['Tag']] = relationship(secondary=tagged)\n"
                "@app.route('/')\ndef home():\n    return session.execute(select(Post).%s)\n")
        for asked, how in (("options(joinedload(Post.tags))", "read"), ("options(selectinload(Post.tags))", "mention")):
            with self.subTest(asked):
                self.assertEqual(found({"app.py": head % asked})["GET /"],
                                 {"post": ["read"], "tagged": [how], "tag": [how]})
        self.assertEqual(found({"app.py": head % "where(Post.tags.any())"})["GET /"]["tagged"], ["read"])

    def test_a_model_with_a_table_of_its_parent(self):
        head = ("from flask import Flask\nfrom flask_sqlalchemy import SQLAlchemy\napp = Flask(__name__)\n"
                "db = SQLAlchemy(app)\n"
                "class Task(db.Model):\n    __tablename__ = 'task'\n    id = db.Column(db.Integer, primary_key=True)\n"
                "class Timed(Task):\n    __tablename__ = 'timed'\n"
                "    id = db.Column(None, db.ForeignKey('task.id'), primary_key=True)\n"
                "class Whole(Task):\n    __tablename__ = 'whole'\n    id = db.Column(db.Integer, primary_key=True)\n"
                "    __mapper_args__ = {'concrete': True}\n"
                "@app.route('/')\ndef home():\n    return %s\n")
        for asked, tables in (("Timed.query.all()", {"timed": ["read"], "task": ["read"]}),
                              ("db.session.add(Timed())", {"timed": ["write"], "task": ["write"]}),
                              ("Timed.query.update({Timed.id: 1})", {"timed": ["write"], "task": ["mention"]}),
                              ("db.session.execute(db.update(Timed).values(id=1))",
                               {"timed": ["write"], "task": ["mention"]}),
                              ("Whole.query.all()", {"whole": ["read"]}),
                              ("Task.query.all()", {"task": ["read"]})):
            with self.subTest(asked):
                self.assertEqual(found({"app.py": head % asked})["GET /"], tables)

    def test_what_a_context_manager_yields(self):
        head = ("from collections.abc import Generator, Iterator\nfrom contextlib import contextmanager\n"
                "from flask import Flask\nfrom flask_sqlalchemy import SQLAlchemy\napp = Flask(__name__)\n"
                "db = SQLAlchemy(app)\nclass Post(db.Model): __tablename__ = 'post'\n"
                "class Posts:\n    def all(self): return Post.query.all()\n"
                "@contextmanager\ndef posts() -> %s:\n    yield Posts()\n"
                "@app.route('/')\ndef home():\n    with posts() as one:\n        return one.all()\n")
        for kind in ("Generator[Posts]", "Generator[Posts, None, None]", "Iterator[Posts]"):
            with self.subTest(kind):
                self.assertEqual(found({"app.py": head % kind}), {"GET /": {"post": ["read"]}})


class FastAPI(unittest.TestCase):
    FILES = {
        "app/__init__.py": "",
        "app/main.py": (
            "from fastapi import FastAPI, APIRouter, Depends\n"
            "from app import items\nfrom app.config import settings\nfrom app.deps import admin\n"
            "api = APIRouter()\n"
            "api.include_router(items.router, prefix='/items')\n"
            "app = FastAPI()\n"
            "app.include_router(api, prefix=settings.PREFIX, dependencies=[Depends(admin)])\n"),
        "app/config.py": "class Settings:\n    PREFIX: str = '/api'\nsettings = Settings()\n",
        "app/deps.py": (
            "from typing import Annotated\nfrom fastapi import Depends\nfrom sqlmodel import Session\n"
            "from app.models import User\n"
            "def session() -> Session: ...\n"
            "SessionDep = Annotated[Session, Depends(session)]\n"
            "def current(db: SessionDep) -> User:\n    return db.get(User, 1)\n"
            "CurrentUser = Annotated[User, Depends(current)]\n"
            "def admin(user: CurrentUser): return user\n"),
        "app/models.py": (
            "from sqlmodel import SQLModel\n"
            "class ItemIn(SQLModel):\n    name: str\n"
            "class Item(SQLModel, table=True):\n    id: int\n"
            "class User(SQLModel, table=True):\n    id: int\n"),
        "app/repo.py": (
            "from sqlmodel import Session, select\nfrom app.models import Item\n"
            "class ItemRepo:\n"
            "    def __init__(self, db: Session): self.db = db\n"
            "    def save(self, item: Item): self.db.add(item)\n"
            "    def all(self): return self.db.exec(select(Item)).all()\n"),
        "app/items.py": (
            "from fastapi import APIRouter, Depends\nfrom app.models import ItemIn, Item\n"
            "from app.repo import ItemRepo\nfrom app.deps import SessionDep\n"
            "router = APIRouter()\n"
            "def repo(db: SessionDep) -> ItemRepo: return ItemRepo(db)\n"
            "@router.get('')\ndef listed(items: ItemRepo = Depends(repo)):\n    return items.all()\n"
            "@router.post('/{id}')\ndef put(id: int, body: ItemIn, items: ItemRepo = Depends(repo)):\n"
            "    items.save(Item.model_validate(body))\n")}

    def test_injected_parts_and_prefixes(self):
        self.assertEqual(found(self.FILES), {
            "GET /api/items": {"item": ["read"], "user": ["read"]},
            "POST /api/items/{id}": {"item": ["write"], "user": ["read"]}})

    def test_what_runs_before_an_endpoint(self):
        """Dependencies in a class, of a router's own class, and those
        that a function makes."""
        items = ("from fastapi import APIRouter, Depends\nfrom app.models import Item, User\n"
                 "from app.deps import SessionDep, admin, current\n"
                 "def need(role):\n    def check(user: User = Depends(current)): return user\n"
                 "    return Depends(check)\n"
                 "class Guarded(APIRouter):\n    def __init__(self, **more):\n"
                 "        super().__init__(dependencies=[Depends(admin)], **more)\n"
                 "class Base:\n    user: User = Depends(current)\n"
                 "class Free: pass\nGUARDS = [Depends(admin)]\nrouter = %s\n%s")
        view, method = "@router.get('')\ndef listed(): return 1\n", "    @router.get('')\n    def listed(self): return 1\n"
        main = self.FILES["app/main.py"].replace(", dependencies=[Depends(admin)]", "")
        for router, rest, read in (
                ("APIRouter()", view, False), ("Guarded()", view, True),
                ("APIRouter(dependencies=[need('x')])", view, True), ("APIRouter(dependencies=GUARDS)", view, True),
                ("APIRouter()", view.replace("''", "'', dependencies=[need('x')]"), True),
                ("APIRouter()", "class Items(Base):\n" + method, True),
                ("APIRouter()", "class Items(Free):\n" + method, False)):
            with self.subTest((router, rest)):
                self.assertEqual(found(self.FILES | {"app/main.py": main, "app/items.py": items % (router, rest)}),
                                 {"GET /api/items": {"user": ["read"]} if read else {}})

    def test_newer_syntax_is_read(self):
        files = self.FILES | {"app/deps.py": self.FILES["app/deps.py"]
                              + "def f():\n    try: pass\n    except KeyError, ValueError:\n        pass\n"}
        data = chain.chains_of(files)
        self.assertEqual(data["unread"], [])
        data = chain.chains_of(files | {"app/broken.py": "def (:\n"})
        self.assertEqual(data["unread"], ["app/broken.py"])


PERMISSIONS = {"auth_user", "auth_permission", "auth_group", "auth_group_permissions", "auth_user_groups",
               "auth_user_user_permissions"}


class DjangoAlone(unittest.TestCase):
    """What Django does by itself, and what its settings say."""

    SETTINGS = ("MIDDLEWARE = ['django.contrib.auth.middleware.AuthenticationMiddleware']\n"
                "ROOT_URLCONF = 'shop.urls'\n")
    MODELS = ("from django.conf import settings\nfrom django.db import models\n"
              "class Tag(models.Model): pass\n"
              "class Shop(models.Model):\n    owner = models.ForeignKey(settings.AUTH_USER_MODEL, models.CASCADE)\n"
              "    tags = models.ManyToManyField(Tag)\n"
              "class Item(models.Model):\n    shop = models.ForeignKey(Shop, models.CASCADE, related_name='items')\n"
              "class Note(models.Model):\n    item = models.ForeignKey(Item, on_delete=models.CASCADE)\n"
              "class Visit(models.Model):\n    shop = models.ForeignKey(Shop, null=True, on_delete=models.SET_NULL)\n"
              "class Log(models.Model): pass\n")

    def ran(self, views: str, url: str = "views.view", settings: str = "", **files: str) -> dict:
        """The tables of the one endpoint: how they are used for certain."""
        return self.tables(self.data(views, url, settings, **files))

    def tables(self, data: dict) -> dict:
        self.assertEqual(len({r["url"] for r in data["routes"]}), 1)
        return {(r["method"], name): sorted(t["how"]) if t["sure"] else [] for r in data["routes"]
                for name, t in chain.tables_of(data, r).items() if t["how"] != {"mention"}}

    def data(self, views: str, url: str, settings: str, templates: dict | None = None, **files: str) -> dict:
        return chain.chains_of({
            "shop/__init__.py": "", "shop/models.py": self.MODELS, "shop/settings.py": self.SETTINGS + settings,
            "shop/urls.py": ("from django.urls import path\nfrom django.contrib.auth.decorators import login_required\n"
                             f"from shop import views\nurlpatterns = [path('a/', {url})]\n"),
            "shop/views.py": "from shop.models import *\nfrom shop.models import Shop, Item, Log, Tag\n" + views,
            **{f"shop/{name}.py": text for name, text in files.items()}},
            templates={f"shop/templates/{name}": text for name, text in (templates or {}).items()})

    def shown(self, views: str, templates: dict, url: str = "views.view", settings: str = "", **files: str) -> set:
        """The tables that the one endpoint uses for certain."""
        return {name for (_, name), how in self.tables(
            self.data("from django.shortcuts import render\n" + views, url, settings, templates, **files)).items() if how}

    def test_templates(self):
        view = "def view(request): return render(request, 'a.html', {'shop': Shop(), 'tags': [Tag()]})\n"
        items = "{{ shop.items.all }}"
        for templates, tables in (
                ({"a.html": items}, {"shop_item"}),
                ({"a.html": "{# " + items + " #}{% comment %}" + items + "{% endcomment %}{{ other.items.all }}"}, set()),
                ({"a.html": "{% for i in shop.items.all %}{{ i.note_set.count }}{% endfor %}"}, {"shop_item", "shop_note"}),
                ({"a.html": "{% if perms.shop.add_item and shop %}x{% endif %}"}, PERMISSIONS),
                ({"a.html": "{% with s=shop %}{{ s.items.first }}{% endwith %}{{ s.tags.all }}"}, {"shop_item"}),
                ({"a.html": "{% include 'b.html' %}", "b.html": items}, {"shop_item"}),
                ({"a.html": "{% include 'b.html' with one=shop %}", "b.html": "{{ one.items.count }}"}, {"shop_item"}),
                ({"a.html": "{% include 'b.html' only %}", "b.html": items}, set()),
                ({"a.html": "{% include 'b.html' with shop=shop only %}", "b.html": items}, {"shop_item"}),
                ({"a.html": "{% with s=shop %}{% include 'b.html' %}{% endwith %}", "b.html": "{{ s.items.all }}"},
                 {"shop_item"}),
                ({"a.html": "{% for i in shop.items.all %}{% include 'b.html' %}{% endfor %}",
                  "b.html": "{{ i.note_set.all }}"}, {"shop_item", "shop_note"}),
                ({"a.html": "{% extends 'b.html' %}{% block x %}" + items + "{% endblock %}",
                  "b.html": "{% block x %}{{ shop.tags.all }}{% endblock %}"}, {"shop_item"}),
                ({"a.html": "{% extends 'b.html' %}{% block x %}{{ block.super }}{% endblock %}",
                  "b.html": "{% block x %}" + items + "{% endblock %}"}, {"shop_item"}),
                ({"a.html": "{% extends 'b.html' %}{% block y %}" + items + "{% endblock %}",
                  "b.html": "{% block x %}{% endblock %}"}, set()),
                ({"a.html": "{% include 'a.html' %}" + items}, {"shop_item"}),
                ({"a.html": "{% if shop.items.all %}{% endfor %}{% block %}{{ | }}{% for %}{{ shop..x }}"}, {"shop_item"}),
                ({"c.html": items}, set())):
            with self.subTest(templates):
                self.assertEqual(self.shown(view, templates), tables)

    def test_ways_to_render(self):
        for start, call in (("from django.template.loader import render_to_string", "render_to_string('a.html', C)"),
                            ("from django.template.loader import get_template", "get_template('a.html').render(C)"),
                            ("from django.template.response import TemplateResponse",
                             "TemplateResponse(request, 'a.html', C)"),
                            ("from django.template.response import SimpleTemplateResponse",
                             "SimpleTemplateResponse('a.html', C)"),
                            ("", "render(request, template_name='a.html', context=C)")):
            with self.subTest(call):
                self.assertEqual(self.shown(
                    f"{start}\ndef view(request): return {call.replace('C', '{' + repr('shop') + ': Shop()}')}\n",
                    {"a.html": "{{ shop.items.all }}"}), {"shop_item"})

    def test_one_of_several(self):
        """The first template there is, and the tag that is loaded."""
        templates = {"a.html": "{{ shop.items.all }}", "b.html": "{{ shop.tags.all }}"}
        for names in ("['no.html', 'a.html', 'b.html']", "NAMES"):
            with self.subTest(names):
                self.assertEqual(self.shown(
                    "NAMES = ('a.html', 'b.html')\n"
                    f"def view(request): return render(request, {names}, {{'shop': Shop()}})\n", templates),
                    {"shop_item"})
        library = ("from django import template\nfrom shop.models import Log, Tag\nregister = template.Library()\n"
                   "@register.simple_tag\ndef total(): return %s.objects.count()\n")
        for load, tables in (("{% load one %}", {"shop_log"}), ("{% load total from two %}", {"shop_tag"}),
                             ("{% load one two %}", {"shop_tag"}), ("", {"shop_log", "shop_tag"})):
            with self.subTest(load):
                self.assertEqual(self.shown("def view(request): return render(request, 'a.html')\n",
                                            {"a.html": load + "{% total %}"},
                                            one=library % "Log", two=library % "Tag"), tables)

    def test_what_a_template_calls(self):
        view = "def view(request):\n    context = {}\n    context['shop'] = Shop()\n    return render(request, 'a.html', context)\n"
        tags = ("from django import template\nfrom shop.models import Log, Tag, Item\nregister = template.Library()\n"
                "@register.simple_tag\ndef logs(shop): return Log.objects.all().count()\n"
                "@register.filter(name='tagged')\ndef other(shop): return Tag.objects.exists()\n"
                "@register.inclusion_tag('b.html', takes_context=True)\n"
                "def box(context, one): return {'inner': one}\n")
        models = self.MODELS + ("class Named(models.Model):\n    def __str__(self): return Log.objects.get().x\n"
                                "    def one(self): return Tag.objects.get()\n")
        for text, tables in (("{% logs shop %}", {"shop_log"}), ("{{ shop|tagged }}", {"shop_tag"}),
                             ("{% box shop %}", {"shop_item"}), ("{{ named }}", {"shop_log"}),
                             ("{{ named.one }}", {"shop_tag"}), ("logs tagged", set())):
            with self.subTest(text):
                self.assertEqual(self.shown(
                    view.replace("{}", "{'named': Named()}"), {"a.html": text, "b.html": "{{ inner.items.all }}"},
                    models=models, tags=tags), tables)

    def test_a_block_inside_a_loop(self):
        view = "def view(request): return render(request, 'a.html', {'shop': Shop()})\n"
        for text, tables in (
                ("{% with s=shop %}{% block x %}{{ s.items.all }}{% endblock %}{% endwith %}", {"shop_item"}),
                ("{% for i in shop.items.all %}{% block x %}{{ i.note_set.all }}{% endblock %}{% endfor %}",
                 {"shop_item", "shop_note"}),
                ("{% for i in shop.items.all %}{% with n=i.note_set %}{% block x %}{% block y %}{{ n.all }}"
                 "{% endblock %}{% endblock %}{% endwith %}{% endfor %}", {"shop_item", "shop_note"}),
                ("{% with s=shop %}{% endwith %}{% block x %}{{ s.items.all }}{% endblock %}", set())):
            with self.subTest(text):
                self.assertEqual(self.shown(view, {"a.html": text}), tables)

    def test_what_a_template_does_not_call(self):
        models = self.MODELS + (
            "class Base(models.Model):\n    def old(self): return Log.objects.get()\n    old.alters_data = True\n"
            "class Named(Base):\n    def one(self): return Tag.objects.get()\n"
            "    def wipe(self): return Log.objects.get()\n    wipe.alters_data = True\n"
            "    def ask(self): return Log.objects.get()\n    ask.do_not_call_in_templates = True\n"
            "    def old(self): return Log.objects.get()\n"
            "    def delete(self, *args, **kwargs): return Log.objects.get()\n"
            "    def create(self): return Tag.objects.get()\n"
            "class Plain:\n    def load(self): return Log.objects.get()\n    load.do_not_call_in_templates = True\n"
            "class Other(Plain):\n    def load(self): return Tag.objects.get()\n")
        view = "def view(request): return render(request, 'a.html', {'named': Named(), 'other': Other()})\n"
        self.assertEqual(self.shown(view, {"a.html": "{{ other.load }}"}, models=models), {"shop_tag"})
        for name, tables in (("one", {"shop_tag"}), ("create", {"shop_tag"}), ("wipe", set()), ("ask", set()), ("old", set()), ("delete", set())):
            with self.subTest(name):
                self.assertEqual(self.shown(view, {"a.html": "{{ named." + name + " }}{{ named." + name + ".x }}"},
                                            models=models), tables)

    def test_a_model_between_two_by_its_name(self):
        models = self.MODELS.replace("models.ManyToManyField(Tag)", "models.ManyToManyField(Tag, through='Link')") + (
            "class Link(models.Model):\n    shop = models.ForeignKey(Shop, models.CASCADE)\n"
            "    tag = models.ForeignKey(Tag, models.CASCADE)\n")
        self.assertEqual(self.ran("def view(request): return list(Shop().tags.all())\n", models=models),
                         {("ANY", "shop_link"): ["read"], ("ANY", "shop_tag"): ["read"]})

    def test_a_loader_of_the_project(self):
        self.assertEqual(self.shown(
            "from shop.mine import get_template\n"
            "def view(request): return get_template('a.html').render({'shop': Shop()})\n",
            {"a.html": "{{ shop.items.all }}"},
            mine="class Page:\n    def render(self, given): return ''\ndef get_template(name): return Page()\n"), set())

    def test_templates_of_views(self):
        start = "from django.views.generic import DetailView, ListView, TemplateView\nclass V("
        for view, name, text in (
                ("DetailView):\n    model = Shop\n", "shop/shop_detail.html", "{{ shop.items.all }}"),
                ("DetailView):\n    model = Shop\n    template_name = 'x.html'\n", "x.html", "{{ object.items.all }}"),
                ("ListView):\n    model = Shop\n", "shop/shop_list.html",
                 "{% for one in shop_list %}{{ one.items.all }}{% endfor %}"),
                ("TemplateView):\n    template_name = 'x.html'\n    def get_context_data(self, **kwargs):\n"
                 "        context = super().get_context_data(**kwargs)\n        context['a'] = Shop()\n"
                 "        return context\n", "x.html", "{{ a.items.all }}"),
                ("TemplateView):\n    template_name = 'x.html'\n    def mine(self): return Item.objects.get()\n",
                 "x.html", "{{ view.mine }}")):
            with self.subTest(view):
                self.assertIn("shop_item", self.shown(start + view, {name: text}, "views.V.as_view()"))

    def test_the_order_of_classes(self):
        """``super()`` goes on with the next class of the view, not with
        those above the one that says it."""
        for super_ in ("super()", "super(Mine, self)", "super(V, self)"):
            with self.subTest(super_):
                own = "    def dispatch(self, request): return super(V, self).dispatch(request)\n"
                self.assertLessEqual(PERMISSIONS, self.shown(
                    "from django.views.generic import CreateView\nfrom django.views.generic.edit import ModelFormMixin\n"
                    "from django.contrib.auth.mixins import PermissionRequiredMixin\n"
                    "class Mine(ModelFormMixin):\n    def dispatch(self, request):\n"
                    f"        return {super_.replace('V', 'Mine')}.dispatch(request)\n"
                    "class V(Mine, PermissionRequiredMixin, CreateView):\n    model = Shop\n"
                    + (own if "V" in super_ else "    title = ''\n"), {}, "views.V.as_view()"))

    def test_a_new_row_is_not_read(self):
        """Something that both kinds of views share asks for the row."""
        for view, tables in (("CreateView", set()), ("UpdateView", {"shop_shop"})):
            with self.subTest(view):
                self.assertEqual({name for (method, name) in self.ran(
                    "from django.views.generic import CreateView, UpdateView\n"
                    "from django.views.generic.edit import ModelFormMixin\nclass Mine(ModelFormMixin):\n"
                    "    def dispatch(self, request):\n        self.get_object()\n"
                    "        return super().dispatch(request)\n"
                    f"class V(Mine, {view}):\n    model = Shop\n    fields = ['name']\n", "views.V.as_view()")
                    if method == "GET"}, tables)

    def test_a_backend_that_finds_the_user(self):
        for base, own, tables in (
                ("", "get_user", {"shop_log"}), ("(ModelBackend)", "get_user", {"shop_log"}),
                ("(ModelBackend)", "other", {"auth_user"})):
            with self.subTest(base + own):
                self.assertEqual({name for _, name in self.ran(
                    "def view(request): return request.user.email\n",
                    settings="AUTHENTICATION_BACKENDS = ['shop.back.Mine']\n",
                    back="from django.contrib.auth.backends import ModelBackend\nfrom shop.models import Log\n"
                         f"class Mine{base}:\n    def {own}(self, user_id): return Log.objects.get()\n")}, tables)

    def test_a_form_checks_before_it_saves(self):
        self.assertEqual(self.ran(
            "from django import forms\nclass F(forms.ModelForm):\n    class Meta:\n        model = Shop\n"
            "        fields = ['name']\n    def clean(self): Log.objects.get()\n"
            "def view(request): F(request.POST).save()\n"),
            {("ANY", "shop_log"): ["read"], ("ANY", "shop_shop"): ["write"]})

    def test_the_user_of_a_request(self):
        user = {("ANY", "auth_user"): ["read"]}
        for views, url in (
                ("def view(request): return request.user.email\n", "views.view"),
                ("from django.contrib.auth.decorators import login_required\n"
                 "@login_required\ndef view(request): pass\n", "views.view"),
                ("def view(request): pass\n", "login_required(views.view)")):
            with self.subTest(url):
                self.assertEqual(self.ran(views, url), user)
        self.assertEqual(self.ran("def view(request): pass\n"), {})
        # A field of that name elsewhere, or no login at all.
        self.assertEqual(self.ran("def view(request): return Log().user\n"), {})
        self.assertEqual(self.ran("def view(request): return request.user\n", settings="MIDDLEWARE = []\n"), user)

    def test_no_user_without_the_middleware(self):
        self.SETTINGS = "MIDDLEWARE = []\n"
        self.assertEqual(self.ran("def view(request): return request.user\n"), {})

    def test_a_user_of_the_project(self):
        views = "def view(request): return request.user.has_perm('x')\n"
        ran = self.ran(views, settings="AUTH_USER_MODEL = 'shop.Person'\n", models=self.MODELS + (
            "from django.contrib.auth.models import AbstractUser\nclass Person(AbstractUser): pass\n"))
        self.assertEqual({name for _, name in ran}, {
            "shop_person", "shop_person_groups", "shop_person_user_permissions",
            "auth_permission", "auth_group", "auth_group_permissions"})

    def test_who_says_what_a_user_may_do(self):
        def ran(base: str) -> set[str]:
            return {name for _, name in self.ran(
                "def view(request): return request.user.has_perm('x')\n",
                settings="AUTHENTICATION_BACKENDS = ['shop.back.Rules']\n",
                back="from django.contrib.auth.backends import ModelBackend\nfrom shop.models import Log\n"
                     f"class Rules{base}:\n    def has_perm(self, user, perm): return Log.objects.exists()\n")}

        self.assertEqual(ran(""), {"auth_user", "shop_log"})
        self.assertLessEqual({"shop_log", "auth_permission", "auth_user_groups"}, ran("(ModelBackend)"))

    def test_middleware(self):
        settings = "MIDDLEWARE += ['shop.middleware.Counts', 'shop.middleware.plain']\n"
        middleware = ("from shop.models import Log, Tag, Shop\nclass Counts:\n"
                      "    def __call__(self, request):\n        request.shop = Shop.objects.get()\n"
                      "        return self.get_response(request)\n"
                      "def plain(get_response):\n    def answer(request):\n        Tag.objects.create()\n"
                      "        return get_response(request)\n    return answer\n")
        views = "def view(request): request.shop.delete()\n"
        data = self.data(views, "views.view", settings, middleware=middleware)
        self.assertEqual([(data["steps"][a["to"]]["name"], a["way"], a["path"]) for a in data["routes"][0]["around"]], [
            ("Counts.__call__", "middleware", "shop/settings.py"), ("plain", "middleware", "shop/settings.py"),
            ("plain.answer", "middleware", "shop/settings.py")])
        ran = self.ran(views, settings=settings, middleware=middleware)
        self.assertEqual(ran["ANY", "shop_tag"], ["write"])
        self.assertEqual(ran["ANY", "shop_shop"], ["read", "write"])

    def test_context_processors(self):
        settings = "TEMPLATES = [{'OPTIONS': {'context_processors': ['shop.context.logs']}}]\n"
        context = "from shop.models import Log\ndef logs(request): return {'logs': Log.objects.count()}\n"
        for views, url in (
                ("from django.shortcuts import render\ndef view(request): return render(request, 'a.html')\n",
                 "views.view"),
                ("from django.views.generic import TemplateView\nclass View(TemplateView): pass\n",
                 "views.View.as_view()"),
                ("from django.views.generic import TemplateView\n", "views.TemplateView.as_view(template_name='a')")):
            with self.subTest(url):
                ran = self.ran(views, url, settings, context=context)
                self.assertEqual({name: how for (_, name), how in ran.items()}, {"shop_log": ["read"]})
        self.assertEqual(self.ran("def view(request): pass\n", settings=settings, context=context), {})

    def test_generic_views(self):
        start = "from django import forms\nfrom django.views.generic import *\n" \
                "from django.views.generic import CreateView, DeleteView, DetailView, ListView, UpdateView\n"
        shops = {("GET", "shop_shop"): ["read"]}
        for body in ("class View(ListView): model = Shop\n",
                     "class View(DetailView): queryset = Shop.objects.all()\n",
                     "class View(DetailView):\n    def get_queryset(self): return Shop.objects.all()\n",
                     "class DetailView(DetailView): model = Shop\nView = DetailView\n"):
            with self.subTest(body):
                self.assertEqual(self.ran(start + body, "views.View.as_view()"), shops)
        made = self.ran(start + "class View(CreateView):\n    model = Shop\n    fields = ['tags']\n",
                        "views.View.as_view()")
        self.assertIn("write", made["POST", "shop_shop"])
        self.assertIn("write", made["POST", "shop_shop_tags"])
        self.assertEqual(made["GET", "shop_tag"], ["read"])
        self.assertNotIn(("POST", "auth_user"), made)  # not one of the fields
        self.assertNotIn(("GET", "shop_shop_tags"), made)
        checked = self.ran(start + "class View(CreateView):\n    model = Shop\n    fields = []\n",
                           "views.View.as_view()", models=self.MODELS.replace(
                               "class Item(", "    def clean(self): Log.objects.create()\nclass Item("))
        self.assertEqual(checked["POST", "shop_log"], ["write"])
        self.assertNotIn(("GET", "shop_log"), checked)

    def test_forms(self):
        views = ("from django import forms\nfrom django.views.generic import UpdateView\n"
                 "class ShopForm(forms.ModelForm):\n    item = forms.ModelChoiceField(queryset=Item.objects.all())\n"
                 "    class Meta:\n        model = Shop\n        fields = ['tags']\n"
                 "    def clean_tags(self): Log.objects.get()\n"
                 "class View(UpdateView):\n    model = Shop\n    form_class = ShopForm\n"
                 "class Kept(ShopForm):\n    def save(self): return super().save(commit=False)\n"
                 "class Other(UpdateView):\n    model = Shop\n    form_class = Kept\n"
                 "def view(request):\n    form = ShopForm(request.POST)\n    if form.is_valid(): form.save()\n"
                 "def later(request):\n    form = ShopForm(request.POST)\n    form.save(commit=False)\n")
        ran = self.ran(views, "views.View.as_view()")
        self.assertNotIn(("GET", "shop_log"), ran)
        self.assertEqual(ran["POST", "shop_log"], ["read"])
        self.assertIn("write", ran["POST", "shop_shop"])
        self.assertEqual(ran["GET", "shop_item"], ["read"])
        self.assertNotIn("write", self.ran(views, "views.Other.as_view()")["POST", "shop_shop"])
        written = views.replace("    item =", "    tags = forms.ModelMultipleChoiceField(queryset=Tag.objects)\n    item =")
        self.assertIn("write", self.ran(written)["ANY", "shop_shop_tags"])
        ran = self.ran(views)
        self.assertEqual(ran["ANY", "shop_log"], ["read"])
        self.assertIn("write", ran["ANY", "shop_shop"])
        self.assertNotIn("write", self.ran(views, "views.later").get(("ANY", "shop_shop"), []))
        self.assertEqual(self.ran("from django import forms\nclass F(forms.ModelForm):\n    class Meta:\n"
                                  "        model = Log\n        fields = []\n"
                                  "def view(request): F().save(commit=False)\n"), {})

    def test_views_only_for_some(self):
        start = "from django.contrib.auth.mixins import *\nfrom django.views import View\n" \
                "from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin\n" \
                "from django.contrib.auth.decorators import login_required\n" \
                "from django.utils.decorators import method_decorator\n"
        body = "    def get(self, request): pass\n"
        for views in ("class Page(LoginRequiredMixin, View):\n" + body,
                      "@method_decorator(login_required, name='dispatch')\nclass Page(View):\n" + body,
                      "class Page(View):\n    @method_decorator(login_required)\n" + body):
            with self.subTest(views):
                self.assertEqual(self.ran(start + views, "views.Page.as_view()"), {("GET", "auth_user"): ["read"]})
        ran = self.ran(start + "class Page(PermissionRequiredMixin, View):\n" + body, "views.Page.as_view()")
        self.assertEqual(ran["GET", "auth_permission"], ["read"])

    def test_rows_deleted_with_others(self):
        ran = self.ran("def view(request): Shop.objects.get().delete()\n")
        self.assertEqual({name for (_, name), how in ran.items() if "write" in how}, {
            "shop_shop", "shop_shop_tags", "shop_item", "shop_note", "shop_visit"})
        ran = self.ran("def view(request): request.user.delete()\n")
        self.assertIn("write", ran["ANY", "shop_note"])
        self.assertIn("write", ran["ANY", "auth_user_groups"])

    def test_signals_and_save(self):
        signals = ("from django.db.models.signals import post_save, post_delete\nfrom django.dispatch import receiver\n"
                   "from shop.models import Shop, Item, Log, Tag\n"
                   "@receiver([post_save], sender=Item)\ndef told(sender, **kwargs): Log.objects.create()\n"
                   "def gone(sender, **kwargs): Tag.objects.create()\npost_delete.connect(gone, sender=Item)\n")
        for body, expected in (("Item.objects.create()", {"shop_item", "shop_log"}),
                               ("Item(shop=None).save()", {"shop_item", "shop_log"}),
                               ("Item.objects.filter().delete()", {"shop_item", "shop_note", "shop_tag"}),
                               ("Item.objects.bulk_create([])", {"shop_item"}),
                               ("Tag().save()", {"shop_tag"})):
            with self.subTest(body):
                ran = self.ran(f"def view(request): {body}\n", signals=signals)
                self.assertEqual({name for (_, name), how in ran.items() if "write" in how}, expected)
        models = self.MODELS.replace("class Log(models.Model): pass", (
            "class Log(models.Model):\n    def save(self):\n        Tag.objects.create()\n        super().save()\n"))
        self.assertEqual(self.ran("def view(request): Log.objects.create()\n", models=models), {
            ("ANY", "shop_log"): ["write"], ("ANY", "shop_tag"): ["write"]})

    def test_the_save_of_an_abstract_model(self):
        models = self.MODELS.replace("class Log(models.Model): pass", (
            "class Kept(models.Model):\n    class Meta: abstract = True\n"
            "    def save(self, **more): super(Kept, self).save(**more)\n"
            "    def delete(self, soft=True):\n        if soft: self.save()\n        else: super().delete()\n"
            "class Log(Kept): pass\n"
            "class Old(Kept):\n    def save(self, **more): super(Old, self).save(**more)\n"))
        for body, written in (("Log().save()", "shop_log"), ("Log.objects.create()", "shop_log"),
                              ("Log().delete()", "shop_log"), ("Old().save()", "shop_old")):
            with self.subTest(body):
                ran = self.ran(f"from shop.models import Old\ndef view(request): {body}\n", models=models)
                self.assertEqual({name for (_, name), how in ran.items() if "write" in how}, {written})

    def test_the_other_end_of_a_relation(self):
        self.assertEqual(self.ran("def view(request): Shop().items.all()\n"), {("ANY", "shop_item"): ["read"]})
        self.assertEqual(self.ran("def view(request): Item().note_set.create()\n"), {("ANY", "shop_note"): ["write"]})
        models = self.MODELS.replace("ManyToManyField(Tag)", "ManyToManyField(Tag, related_name='shops')")
        self.assertEqual(self.ran("def view(request): Tag().shops.clear()\n", models=models),
                         {("ANY", "shop_shop_tags"): ["write"]})

    def test_a_table_of_history(self):
        models = self.MODELS.replace("class Log(models.Model): pass", (
            "from simple_history.models import HistoricalRecords\n"
            "class Log(models.Model):\n    history = HistoricalRecords()\n"))
        for body, written in (("Log().save()", True), ("Log.objects.create()", True),
                              ("Log().asave()", True), ("Log.objects.acreate()", True),
                              ("Log.objects.bulk_create([])", False), ("Log.objects.bulk_update([], [])", False)):
            with self.subTest(body):
                ran = self.ran(f"def view(request): {body}\n", models=models)
                self.assertEqual(("ANY", "shop_historicallog") in ran, written)
        for options, meta, expected in (("table_name='audit'", "", "audit"),
                                        ("", "    class Meta: db_table = 'things'\n", "shop_historicalitem")):
            with self.subTest(expected):
                models = "from simple_history.models import HistoricalRecords\n" + self.MODELS.replace(
                    "class Item(models.Model):\n",
                    f"class Item(models.Model):\n    history = HistoricalRecords({options})\n{meta}")
                ran = self.ran("def view(request): Shop().delete()\n", models=models)  # and its items
                self.assertEqual(ran["ANY", expected], ["write"])

    def test_no_history_when_nothing_is_saved(self):
        for body, written in (("pass", False), ("super().save()", True)):
            with self.subTest(body):
                models = "from simple_history.models import HistoricalRecords\n" + self.MODELS.replace(
                    "class Log(models.Model): pass", "class Log(models.Model):\n    history = HistoricalRecords()\n"
                    f"    def save(self): {body}\n")
                ran = self.ran("def view(request): Log.objects.create()\n", models=models)
                self.assertEqual(("ANY", "shop_historicallog") in ran, written)

    def test_who_may_see_a_view(self):
        start = ("from django.contrib.auth.decorators import user_passes_test\n"
                 "def check(user): return Log.objects.exists()\nchecked = user_passes_test(check)\n")
        for before, url in (("@user_passes_test(check)\n", "views.view"), ("@checked\n", "views.view"),
                            ("@user_passes_test(test_func=check)\n", "views.view"),
                            ("", "views.user_passes_test(views.check)(views.view)"), ("", "views.checked(views.view)")):
            with self.subTest(before + url):
                self.assertEqual(self.ran(f"{start}{before}def view(request): pass\n", url),
                                 {("ANY", "auth_user"): ["read"], ("ANY", "shop_log"): ["read"]})

    def test_only_fields_of_a_form_are_cleaned(self):
        for fields, extra, read in (("[]", "", False), ("['tags']", "", True), ("'__all__'", "", True),
                                    ("[]", "    tags = forms.CharField()\n", True)):
            with self.subTest(fields + extra):
                ran = self.ran("from django import forms\nclass F(forms.ModelForm):\n" + extra +
                               f"    class Meta:\n        model = Shop\n        fields = {fields}\n"
                               "    def clean_tags(self): Log.objects.get()\n"
                               "def view(request): F(request.POST).is_valid()\n")
                self.assertEqual(("ANY", "shop_log") in ran, read)

    def test_a_receiver_given_by_name(self):
        for given in ("told", "receiver=told"):
            with self.subTest(given):
                ran = self.ran("from django.db.models.signals import post_save\n"
                               "def told(**kwargs): Log.objects.create()\n"
                               f"post_save.connect({given}, sender=Item)\n"
                               "def view(request): Item.objects.create()\n")
                self.assertIn(("ANY", "shop_log"), ran)

    def test_a_form_saved_later(self):
        ran = self.ran("from django import forms\nclass F(forms.ModelForm):\n    class Meta:\n"
                       "        model = Shop\n        fields = ['tags']\n"
                       "def view(request):\n    form = F(request.POST)\n    shop = form.save(commit=False)\n"
                       "    shop.save()\n    form.save_m2m()\n")
        self.assertIn("write", ran["ANY", "shop_shop"])
        self.assertIn("write", ran["ANY", "shop_shop_tags"])

    def test_a_view_that_asks_a_function(self):
        for body in ("def test_func(self): return Log.objects.exists()",
                     "def get_test_func(self): return self.other\n    def other(self): return Log.objects.exists()"):
            with self.subTest(body):
                ran = self.ran("from django.contrib.auth.mixins import UserPassesTestMixin\n"
                               "from django.views import View\nclass V(UserPassesTestMixin, View):\n"
                               f"    {body}\n    def get(self, request): pass\n", "views.V.as_view()")
                self.assertEqual(ran["GET", "shop_log"], ["read"])

    def test_a_user_the_server_names(self):
        self.SETTINGS = "MIDDLEWARE = []\n"
        ran = self.ran(
            "from rest_framework.views import APIView\n"
            "from rest_framework.authentication import RemoteUserAuthentication\n"
            "class V(APIView):\n    authentication_classes = [RemoteUserAuthentication]\n"
            "    def get(self, request): pass\n", "views.V.as_view()",
            "AUTHENTICATION_BACKENDS = ['shop.back.Keys']\n",
            back="from django.contrib.auth.backends import RemoteUserBackend\nfrom shop.models import Log\n"
                 "class Keys(RemoteUserBackend):\n"
                 "    def authenticate(self, request, remote_user): return Log.objects.get()\n")
        self.assertEqual(ran["GET", "shop_log"], ["read"])

    def test_a_named_table_that_joins(self):
        models = self.MODELS.replace("ManyToManyField(Tag)", "ManyToManyField(Tag, db_table='links')")
        for body in ("Shop().tags.clear()", "Tag().shop_set.clear()", "Shop().delete()", "F(request.POST).save()"):
            with self.subTest(body):
                ran = self.ran("from django import forms\nclass F(forms.ModelForm):\n    class Meta:\n"
                               "        model = Shop\n        fields = ['tags']\n"
                               f"def view(request): {body}\n", models=models)
                self.assertIn("write", ran["ANY", "links"])
                self.assertNotIn(("ANY", "shop_shop_tags"), ran)

    def test_a_history_of_users(self):
        models = ("from simple_history.models import HistoricalRecords\n"
                  "from django.contrib.auth.models import AbstractUser\n") + self.MODELS + (
                  "class Person(AbstractUser):\n    history = HistoricalRecords()\n")
        for name in ("create_user", "create_superuser"):
            with self.subTest(name):
                ran = self.ran(f"from shop.models import Person\ndef view(request): Person.objects.{name}('x')\n",
                               settings="AUTH_USER_MODEL = 'shop.Person'\n", models=models)
                self.assertEqual(ran["ANY", "shop_historicalperson"], ["write"])

    def test_a_feed(self):
        self.assertEqual(self.ran(
            "from django.contrib.syndication.views import Feed\nclass Latest(Feed):\n    title = 'x'\n"
            "    def items(self): return Shop.objects.all()\n    def item_title(self, item): Log.objects.get()\n",
            "views.Latest()"), {("ANY", "shop_shop"): ["read"], ("ANY", "shop_log"): ["read"]})

    def test_what_the_settings_say_of_an_api(self):
        settings = ("REST_FRAMEWORK = {'DEFAULT_AUTHENTICATION_CLASSES': ['shop.api.Keys',\n"
                    "    'rest_framework.authentication.SessionAuthentication'],\n"
                    "    'DEFAULT_PERMISSION_CLASSES': ['shop.api.Asks']}\n")
        api = ("from rest_framework.authentication import TokenAuthentication\nfrom shop.models import Log, Tag\n"
               "class Keys(TokenAuthentication): model = Tag\n"
               "class Asks:\n    def has_permission(self, request, view): Log.objects.get()\n")
        views = ("from rest_framework.decorators import api_view, permission_classes\n"
                 "from rest_framework.views import APIView\n"
                 "class View(APIView):\n{}    def get(self, request): pass\n"
                 "@api_view(['GET'])\ndef view(request): pass\n"
                 "@api_view(['GET'])\n@permission_classes([])\ndef free(request): pass\n")
        every = {("GET", "shop_tag"): ["read"], ("GET", "shop_log"): ["read"],
                 ("GET", "auth_user"): ["read"]}  # the first class to know a user is enough
        plain = views.replace("{}", "")
        for url in ("views.View.as_view()", "views.view"):
            with self.subTest(url):
                self.assertEqual(self.ran(plain, url, settings, api=api), every)
        self.assertNotIn(("GET", "shop_log"), self.ran(plain, "views.free", settings, api=api))
        self.assertNotIn(("GET", "shop_tag"), self.ran(
            views.replace("{}", "    authentication_classes = []\n"), "views.View.as_view()", settings, api=api))

    def test_names_and_passwords_for_an_api(self):
        """They go to the backends, whether or not requests have a user."""
        self.SETTINGS = "MIDDLEWARE = []\n"
        self.assertEqual(self.ran(
            "from rest_framework.views import APIView\nclass View(APIView):\n    def get(self, request): pass\n",
            "views.View.as_view()", "AUTHENTICATION_BACKENDS = ['shop.back.Keys']\nREST_FRAMEWORK = {"
            "'DEFAULT_AUTHENTICATION_CLASSES': ['rest_framework.authentication.BasicAuthentication']}\n",
            back="from shop.models import Log\nclass Keys:\n"
                 "    def authenticate(self, request): return Log.objects.get()\n"),
            {("GET", "shop_log"): ["read"]})

    def test_the_user_of_an_api(self):
        """Found by the API itself: Django need not sign anyone in."""
        self.SETTINGS = "MIDDLEWARE = []\n"
        views = ("from rest_framework.views import APIView\n"
                 "from rest_framework.authentication import SessionAuthentication, TokenAuthentication\n"
                 "class View(APIView):\n    authentication_classes = [TokenAuthentication]\n"
                 "    def get(self, request): request.user.groups.clear()\n"
                 "class Asks(APIView):\n    authentication_classes = [SessionAuthentication]\n"
                 "    def get(self, request): pass\n")
        self.assertIn("write", self.ran(views, "views.View.as_view()")["GET", "auth_user_groups"])
        self.assertEqual(self.ran(views, "views.Asks.as_view()"), {})

    def test_signing_in(self):
        ran = self.ran("from django.contrib.auth import authenticate, login\n"
                       "def view(request): login(request, authenticate(request))\n",
                       settings="AUTHENTICATION_BACKENDS = ['shop.back.Keys']\n",
                       back="from shop.models import Log\nclass Keys:\n"
                            "    def authenticate(self, request): return Log.objects.get()\n")
        self.assertEqual(ran, {("ANY", "auth_user"): ["read", "write"], ("ANY", "shop_log"): ["read"]})

    def test_who_reads_the_users(self):
        """Not a backend of the project that asks someone else."""
        for start, base, read in (("", "", False), ("import BaseBackend", "(BaseBackend)", False),
                                  ("import ModelBackend", "(ModelBackend)", True)):
            with self.subTest(base):
                ran = self.ran(
                    "from django.contrib.auth import authenticate\ndef view(request): authenticate(request)\n",
                    settings="AUTHENTICATION_BACKENDS = ['shop.back.Keys']\n",
                    back=(start and f"from django.contrib.auth.backends {start}\n") + "from shop.models import Log\n"
                    f"class Keys{base}:\n    def authenticate(self, request): Log.objects.get()\n")
                self.assertEqual(("ANY", "auth_user") in ran, read)
                self.assertIn(("ANY", "shop_log"), ran)

    def test_relations_a_serializer_only_reads(self):
        for meta, written in (("", True), ("read_only_fields = ['tags']", False),
                              ("extra_kwargs = {'tags': {'read_only': True}}", False)):
            with self.subTest(meta):
                ran = self.ran(
                    "from rest_framework import serializers\nfrom rest_framework.views import APIView\n"
                    "class S(serializers.ModelSerializer):\n    class Meta:\n        model = Shop\n"
                    f"        fields = ['tags']\n        {meta}\n"
                    "class View(APIView):\n    def post(self, request):\n        s = S(data=request.data)\n"
                    "        s.is_valid()\n        s.save()\n        return s.data\n", "views.View.as_view()")
                self.assertEqual("write" in ran["POST", "shop_shop_tags"], written)
                self.assertIn("read", ran["POST", "shop_shop_tags"])
        ran = self.ran(  # nor can it write rows of a model of its own
            "from rest_framework import serializers\nfrom rest_framework.views import APIView\n"
            "class S(serializers.ModelSerializer):\n    class Meta:\n        model = Shop\n"
            "        fields = ['tags']\n"
            "class View(APIView):\n    def post(self, request):\n        s = S(data=request.data)\n"
            "        s.is_valid()\n        s.save()\n        return s.data\n", "views.View.as_view()",
            models=self.MODELS.replace("ManyToManyField(Tag)", "ManyToManyField(Tag, through='Link')")
            + "class Link(models.Model):\n    shop = models.ForeignKey(Shop, models.CASCADE)\n"
              "    tag = models.ForeignKey(Tag, models.CASCADE)\n")
        self.assertEqual(ran["POST", "shop_link"], ["read"])


class Django(unittest.TestCase):
    FILES = {
        "site1/__init__.py": "", "site1/settings.py": "ROOT_URLCONF = 'site1.urls'\n",
        "site1/urls.py": (
            "from django.urls import include, path\nfrom django.contrib import admin\n"
            "urlpatterns = [path('admin/', admin.site.urls), path('shop/', include('shop.urls'))]\n"),
        "shop/__init__.py": "",
        "shop/urls.py": (
            "from django.urls import path\nfrom shop import views\n"
            "urlpatterns = [path('<int:id>/', views.detail), path('all/', views.All.as_view())]\n"
            "urlpatterns += [path('buy/', views.buy)]\n"),
        "shop/models.py": (
            "from django.db import models\n"
            "class Tag(models.Model):\n    name = models.TextField()\n"
            "class Good(models.Model):\n    tags = models.ManyToManyField(Tag)\n"
            "class Order(models.Model):\n    good = models.ForeignKey(Good, models.CASCADE)\n"
            "    class Meta:\n        db_table = 'orders'\n"),
        "shop/views.py": (
            "from django.shortcuts import get_object_or_404\nfrom django.views import View\n"
            "from django.views.decorators.http import require_POST\n"
            "from functools import wraps\nfrom shop.models import Good, Order, Tag\n"
            "def counted(f):\n    @wraps(f)\n    def wrapper(request):\n"
            "        Tag.objects.create(name='x')\n        return f(request)\n    return wrapper\n"
            "def detail(request, id):\n"
            "    good = get_object_or_404(Good, id=id)\n    good.order_set.filter(id=1).delete()\n"
            "    good.tags.clear()\n"
            "class All(View):\n    def get(self, request):\n"
            "        for good in Good.objects.all():\n            good.save()\n"
            "@require_POST\n@counted\ndef buy(request):\n"
            "    order, made = Order.objects.get_or_create(id=1)\n    order.save()\n")}

    def test_urls_views_and_models(self):
        self.assertEqual(found(self.FILES), {
            "ANY /shop/<int:id>/": {"shop_good": ["read"], "orders": ["write"],
                                    "shop_good_tags": ["write"], "shop_tag": ["mention"]},
            "GET /shop/all/": {"shop_good": ["read", "write"]},
            "POST /shop/buy/": {"orders": ["write"], "shop_tag": ["write"]}})

    def test_regular_expressions_as_paths(self):
        data = chain.chains_of(self.FILES | {"shop/urls.py": (
            "from django.urls import re_path\nfrom shop import views\nurlpatterns = [\n"
            "    re_path(r'^good/(?P<id>[0-9]{1,(3)}|[)x])/v1\\.0/$', views.detail),\n"
            "    re_path(r'^any/(.*)$', views.buy)]\n")})
        self.assertEqual([r["url"] for r in data["routes"]],
                         ["/shop/any/<path:arg>", "/shop/good/<id>/v1.0/"])
        for asked, handler in (("/shop/good/3/v1.0/", "detail"), ("/shop/any/a/b", "buy")):
            route, = chain.look_up(data, asked)["routes"]
            self.assertEqual(data["steps"][route["handler"]]["name"], handler)

    def test_viewsets(self):
        self.assertEqual(found({
            "api/__init__.py": "", "api/models.py": "from django.db import models\n"
            "class Dog(models.Model): pass\n",
            "api/urls.py": (
                "from django.urls import include, path\nfrom rest_framework.routers import DefaultRouter\n"
                "from api.views import Dogs\nrouter = DefaultRouter()\nrouter.register('dogs', Dogs)\n"
                "urlpatterns = [path('v1/', include(router.urls))]\n"),
            "api/views.py": (
                "from rest_framework.viewsets import ViewSet\n"
                "from rest_framework.decorators import action\nfrom api.models import Dog\n"
                "class Dogs(ViewSet):\n"
                "    def list(self, request): return Dog.objects.all()\n"
                "    def destroy(self, request, pk): Dog.objects.get(pk=pk).delete()\n"
                "    @action(detail=True, methods=['post'])\n"
                "    def bark(self, request, pk): pass\n")}),
            {"GET /v1/dogs/": {"api_dog": ["read"]}, "DELETE /v1/dogs/<pk>/": {"api_dog": ["read", "write"]},
             "POST /v1/dogs/<pk>/bark/": {}})

    API = {
        "api/__init__.py": "", "api/models.py": (
            "from django.db import models\nclass Kennel(models.Model): pass\n"
            "class Log(models.Model): pass\n"
            "class Dog(models.Model): home = models.ForeignKey(Kennel)\n"),
        "api/serializers.py": (
            "from rest_framework import serializers\nfrom api.models import Dog, Kennel, Log\n"
            "class KennelSerializer(serializers.ModelSerializer):\n    class Meta: model = Kennel\n"
            "class DogSerializer(serializers.ModelSerializer):\n    home = KennelSerializer()\n"
            "    age = serializers.SerializerMethodField()\n    name = serializers.CharField()\n"
            "    class Meta: model = Dog\n"
            "    def get_age(self, dog): return 1\n    def validate_name(self, name): return name\n"
            "    def update(self, dog, data):\n        Log.objects.create()\n"
            "        return super().update(dog, data)\n"),
        "api/views.py": (
            "from rest_framework import generics, permissions, viewsets\n"
            "from rest_framework.decorators import action\n"
            "from api.models import Dog\nfrom api.serializers import DogSerializer\n"
            "class IsOwner(permissions.BasePermission):\n"
            "    def has_permission(self, request, view): return True\n"
            "    def has_object_permission(self, request, view, dog): return True\n"
            "class Base(viewsets.ModelViewSet):\n    permission_classes = [IsOwner]\n"
            "    def perform_create(self, serializer): serializer.save(by=self.request.user)\n"
            "class Dogs(Base):\n    queryset = Dog.objects.all()\n    serializer_class = DogSerializer\n"
            "    http_method_names = ['get', 'post', 'put', 'delete']\n    lookup_field = 'slug'\n"
            "    @action(detail=True, url_path='tag/(?P<tag>[a-z]+)')\n    def tag(self, request, slug, tag): pass\n"
            "    @tag.mapping.delete\n    def untag(self, request, slug, tag): self.get_object()\n"
            "class Listed(generics.ListAPIView):\n    serializer_class = DogSerializer\n"
            "    def get_queryset(self): return Dog.objects.filter(old=True)\n"),
        "api/urls.py": (
            "from django.conf.urls.i18n import i18n_patterns\nfrom django.urls import include, path\n"
            "from rest_framework import routers\nfrom api.views import Dogs, Listed\n"
            "class Root(routers.DefaultRouter): pass\n"
            "inner = routers.SimpleRouter()\ninner.register(viewset=Dogs, prefix='dogs')\n"
            "router = Root(trailing_slash=False)\nrouter.registry.extend(inner.registry)\n"
            "urlpatterns = [path('v1/', include(router.urls)), path('old/', Listed.as_view()),\n"
            "               path('two/<slug>/', Dogs.as_view({'get': 'retrieve'}))]\n"
            "urlpatterns += i18n_patterns(path('home/', Listed.as_view()), path('x/', Listed.as_view()))\n")}

    def test_what_django_rest_framework_does_alone(self):
        row, new = {"api_dog": ["read"], "api_kennel": ["mention"]}, {"api_dog": ["write"], "api_kennel": ["mention"]}
        self.assertEqual(found(self.API), {
            "GET /v1/dogs": row, "POST /v1/dogs": new, "GET /v1/dogs/<slug>": row,
            "PUT /v1/dogs/<slug>": {"api_dog": ["read", "write"], "api_kennel": ["mention"], "api_log": ["write"]},
            "DELETE /v1/dogs/<slug>": {"api_dog": ["read", "write"]},
            "GET /v1/dogs/<slug>/tag/<tag>": {}, "DELETE /v1/dogs/<slug>/tag/<tag>": {"api_dog": ["read"]},
            "GET /old/": row, "GET /two/<slug>/": row,
            "GET /<dynamic>/home/": row, "GET /<dynamic>/x/": row})

    def test_the_steps_of_a_framework_are_not_shown(self):
        data = chain.chains_of(self.API)
        self.assertLessEqual({step["path"] for step in data["steps"]}, set(self.API))

        def reached(start: str) -> set[str]:
            route = next(r for r in data["routes"] if f"{r['method']} {r['url']}" == start)
            return {data["steps"][at]["name"] for at, way in chain.reach(data, route).items() if way.sure}

        self.assertEqual(reached("GET /v1/dogs"), {"Dogs", "IsOwner.has_permission", "DogSerializer.get_age"})
        self.assertEqual(reached("POST /v1/dogs"), {
            "Dogs", "IsOwner.has_permission", "Base.perform_create", "DogSerializer.get_age",
            "DogSerializer.validate_name"})
        self.assertIn("IsOwner.has_object_permission", reached("PUT /v1/dogs/<slug>"))
        self.assertIn("DogSerializer.update", reached("PUT /v1/dogs/<slug>"))

    def test_a_view_of_the_framework_itself(self):
        """It has no class in the project to show as what answers."""
        files = self.API | {"api/urls.py": (
            "from django.urls import path\nfrom rest_framework import generics, views, viewsets\n"
            "from rest_framework.routers import SimpleRouter\nfrom api.models import Dog\n"
            "router = SimpleRouter()\nrouter.register('all', viewsets.ReadOnlyModelViewSet)\n"
            "urlpatterns = [path('a/', generics.ListAPIView.as_view(queryset=Dog.objects.all())),\n"
            "               path('b/', views.APIView.as_view())] + router.urls\n")}
        data = chain.chains_of(files)
        self.assertEqual({(r["method"], r["url"], r["handler"]) for r in data["routes"]}, {
            ("GET", "/a/", None), ("ANY", "/b/", None), ("GET", "/all/", None), ("GET", "/all/<pk>/", None)})
        self.assertEqual(data["steps"], [])

    def test_only_fields_that_are_written_are_validated(self):
        def ran(fields: str, meta: str = "", base: str = "ModelSerializer") -> dict:
            files = self.API | {"api/serializers.py": (
                "from rest_framework import serializers\nfrom api.models import Dog, Log\n"
                f"class DogSerializer(serializers.{base}):\n    {fields}\n"
                f"    class Meta:\n        model = Dog\n        {meta or 'pass'}\n"
                "    def validate_home(self, home): Log.objects.get()\n")}
            data = chain.chains_of(files)
            route = next(r for r in data["routes"] if r["method"] == "POST")
            return {name: t["sure"] for name, t in chain.tables_of(data, route).items() if name == "api_log"}

        runs, never, perhaps = {"api_log": True}, {}, {"api_log": False}
        for expected, *given in (
                (runs, "home = serializers.CharField()"),
                (never, "home = serializers.CharField(read_only=True)"),
                (never, "home = serializers.SerializerMethodField()"),
                (runs, "pass", "fields = '__all__'"),
                (runs, "pass", "fields = ['name'] + ['home']"),
                (never, "pass", "fields = ['name']"),
                (never, "pass", "exclude = ['home']"),
                (never, "pass", "read_only_fields = ('home',)"),
                (never, "pass", "extra_kwargs = {'home': {'read_only': True}}"),
                (runs, "pass", "extra_kwargs = {'home': {'required': True}}"),
                (perhaps, "home = made")):
            with self.subTest(given):
                self.assertEqual(ran(*given), expected)

    def test_a_view_that_changes_the_checks_of_the_framework(self):
        def ran(method: str) -> dict:
            files = self.API | {"api/views.py": (
                "from rest_framework import generics\nfrom api.models import Dog, Log\n"
                "class Asks:\n    def has_permission(self, request, view): Log.objects.get()\n"
                "class Dogs(generics.ListAPIView):\n    queryset = Dog.objects.all()\n"
                f"    permission_classes = [Asks]\n    {method}\n"),
                "api/urls.py": ("from django.urls import path\nfrom api.views import Dogs\n"
                                "urlpatterns = [path('dogs/', Dogs.as_view())]\n")}
            data = chain.chains_of(files)
            return {name: t["sure"] for name, t in chain.tables_of(data, data["routes"][0]).items()}

        for method, expected in (
                ("pass", {"api_log": True}),
                ("def check_permissions(self, request): pass", {}),
                ("def initial(self, request): pass", {}),
                ("def check_permissions(self, request): super().check_permissions(request)", {"api_log": True}),
                ("def get_permissions(self): return []", {"api_log": False}),
                ("def get_permissions(self): return super().get_permissions()", {"api_log": True})):
            with self.subTest(method):
                self.assertEqual(ran(method), {"api_dog": True} | expected)

    def test_settings_of_one_address(self):
        """``@action`` and ``as_view`` put others in place of what the
        class has."""
        files = self.API | {"api/views.py": (
            "from rest_framework import serializers, viewsets\nfrom rest_framework.decorators import action\n"
            "from api.models import Dog, Kennel, Log\n"
            "class Usual(serializers.Serializer):\n    def to_representation(self, row): Kennel.objects.get()\n"
            "class Other(serializers.Serializer):\n    def to_representation(self, row): Log.objects.get()\n"
            "class Dogs(viewsets.ReadOnlyModelViewSet):\n    queryset = Dog.objects.all()\n"
            "    serializer_class = Usual\n"
            "    @action(detail=False)\n    def usual(self, request): return self.get_serializer().data\n"
            "    @action(detail=False, serializer_class=Other)\n"
            "    def other(self, request): return self.get_serializer().data\n"),
            "api/urls.py": (
            "from django.urls import path\nfrom rest_framework.routers import SimpleRouter\n"
            "from api.models import Log\nfrom api.views import Dogs, Other\n"
            "router = SimpleRouter()\nrouter.register('dogs', Dogs)\n"
            "urlpatterns = [*router.urls, path('logs/', Dogs.as_view(\n"
            "    {'get': 'list'}, queryset=Log.objects.all(), serializer_class=Other))]\n")}
        data = chain.chains_of(files)
        tables = {r["url"]: set(chain.tables_of(data, r)) for r in data["routes"]}
        self.assertEqual(tables, {
            "/dogs/": {"api_dog", "api_kennel"}, "/dogs/<pk>/": {"api_dog", "api_kennel"},
            "/dogs/usual/": {"api_kennel"}, "/dogs/other/": {"api_log"}, "/logs/": {"api_log"}})

    def test_fields_a_serializer_changes_or_leaves_out(self):
        def used(below: str, meta: str = "fields = '__all__'") -> dict:
            files = self.API | {"api/serializers.py": (
                "from rest_framework import serializers\nfrom api.models import Dog, Kennel, Log\n"
                "class Base(serializers.ModelSerializer):\n    seen = serializers.SerializerMethodField()\n"
                "    home = serializers.CharField()\n"
                "    def get_seen(self, dog): Log.objects.get()\n"
                "    def validate_home(self, home): Kennel.objects.get()\n"
                f"class DogSerializer(Base):\n    {below}\n"
                f"    class Meta:\n        model = Dog\n        {meta}\n")}
            data = chain.chains_of(files)
            route = next(r for r in data["routes"] if r["method"] == "POST")
            return {name: t["sure"] for name, t in chain.tables_of(data, route).items() if name != "api_dog"}

        log, kennel = {"api_log": True}, {"api_kennel": True}
        for expected, *given in (
                (log | kennel, "pass"),
                (kennel, "seen = None"),
                (kennel, "seen = serializers.CharField()"),
                (kennel, "pass", "fields = ['home']"),
                (kennel, "pass", "exclude = ['seen']"),
                (log, "home = serializers.CharField(read_only=True)"),
                (log, "def to_internal_value(self, data): return data"),
                (log | kennel, "def to_internal_value(self, data): return super().to_internal_value(data)"),
                (log, "def run_validation(self): return {}")):
            with self.subTest(given):
                self.assertEqual(used(*given), expected)

    def test_a_serializer_checks_those_inside_it(self):
        def used(field: str) -> dict:
            files = self.API | {"api/serializers.py": (
                "from rest_framework import serializers\nfrom api.models import Dog, Log\n"
                "class Child(serializers.Serializer):\n    name = serializers.CharField()\n"
                "    def validate_name(self, name): Log.objects.get()\n"
                f"class DogSerializer(serializers.Serializer):\n    child = {field}\n")}
            data = chain.chains_of(files)
            route = next(r for r in data["routes"] if r["method"] == "POST")
            return {name: t["sure"] for name, t in chain.tables_of(data, route).items()}

        self.assertEqual(used("Child(write_only=True)"), {"api_log": False})
        self.assertEqual(used("Child(many=True)"), {"api_log": False})
        self.assertEqual(used("Child(read_only=True)"), {})

    def test_routers_inside_routers(self):
        files = self.API | {"api/urls.py": (
            "from rest_framework.routers import SimpleRouter\nfrom api.views import Listed\n"
            "from rest_framework_nested.routers import NestedSimpleRouter\n"
            "from rest_framework.viewsets import ViewSet\n"
            "class Items(ViewSet):\n    def list(self, request): pass\n"
            "users = SimpleRouter()\nusers.register('users', Items)\n"
            "accounts = NestedSimpleRouter(users, 'users', lookup='user')\naccounts.register('accounts', Items)\n"
            "items = NestedSimpleRouter(accounts, 'accounts')\nitems.register('items', Items)\n"
            "urlpatterns = users.urls + accounts.urls + items.urls\n")}
        self.assertLessEqual(
            {"GET /users/", "GET /users/<user_pk>/accounts/",
             "GET /users/<user_pk>/accounts/<nested_2_pk>/items/"}, set(found(files)))

    def test_what_a_save_does_shows_in_what_it_is_given(self):
        def used(given: str) -> dict:
            files = self.API | {"api/views.py": (
                "from rest_framework import generics, serializers\nfrom api.models import Dog, Kennel, Log\n"
                "class Writes(serializers.Serializer):\n"
                "    def create(self, data): Log.objects.create()\n"
                "    def update(self, row, data): Kennel.objects.create()\n"
                "class Dogs(generics.GenericAPIView):\n    serializer_class = Writes\n"
                f"    def post(self, request):\n        row = request.row\n        {given}.save()\n"),
                "api/urls.py": ("from django.urls import path\nfrom api.views import Dogs\n"
                                "urlpatterns = [path('dogs/', Dogs.as_view())]\n")}
            data = chain.chains_of(files)
            return {name: t["sure"] for name, t in chain.tables_of(data, data["routes"][0]).items()}

        self.assertEqual(used("self.get_serializer(data=1)"), {"api_log": True})
        self.assertEqual(used("Writes(data=1)"), {"api_log": True})
        self.assertEqual(used("self.get_serializer(None, data=1)"), {"api_log": True})
        self.assertEqual(used("Writes(instance=None, data=1)"), {"api_log": True})
        self.assertEqual(used("self.get_serializer(row, data=1)"), {"api_kennel": True})
        self.assertEqual(used("self.get_serializer(instance=row, data=1)"), {"api_kennel": True})
        self.assertEqual(used("(Writes(data=1) if row else Writes(row, data=1))"),
                         {"api_log": True, "api_kennel": True})

    def test_a_branch_the_framework_does_not_ask_for(self):
        files = self.API | {"api/views.py": (
            "from rest_framework import generics\nfrom api.models import Dog, Log\n"
            "class Listed(generics.ListAPIView):\n    def get_queryset(self, extra=False):\n"
            "        if extra:\n            Log.objects.get()\n        return Dog.objects.all()\n"),
            "api/urls.py": ("from django.urls import path\nfrom api.views import Listed\n"
                            "urlpatterns = [path('dogs/', Listed.as_view())]\n")}
        data = chain.chains_of(files)
        tables = chain.tables_of(data, data["routes"][0])
        self.assertEqual({name: t["sure"] for name, t in tables.items()}, {"api_dog": True, "api_log": False})

    def test_hooks_run_only_when_the_method_asks_for_them(self):
        """An object's permissions are checked by ``get_object``, and rows
        are filtered by ``filter_queryset``: neither by the address."""
        files = self.API | {"api/views.py": (
            "from rest_framework import viewsets\nfrom rest_framework.decorators import action\n"
            "from api.models import Dog, Kennel, Log\n"
            "class Owner:\n    def has_object_permission(self, request, view, dog): Log.objects.get()\n"
            "class Mine:\n    def filter_queryset(self, request, rows, view): Kennel.objects.get()\n"
            "class Dogs(viewsets.ModelViewSet):\n    queryset = Dog.objects.all()\n"
            "    permission_classes = [Owner]\n    filter_backends = [Mine]\n"
            "    @action(detail=True)\n    def bare(self, request, pk): pass\n"
            "    @action(detail=True)\n    def one(self, request, pk): self.get_object()\n"
            "    @action(detail=True, permission_classes=[])\n    def free(self, request, pk): self.get_object()\n"
            "    @action(detail=True)\n    def asks(self, request, pk): self.check_object_permissions(request, 1)\n"
            "    @action(detail=False)\n    def later(self, request): request.run(self.get_object)\n"),
            "api/urls.py": (
            "from rest_framework.routers import SimpleRouter\nfrom api.views import Dogs\n"
            "router = SimpleRouter()\nrouter.register('dogs', Dogs)\nurlpatterns = router.urls\n")}
        data = chain.chains_of(files)
        tables = {f"{r['method']} {r['url']}": {name: t["sure"] for name, t in chain.tables_of(data, r).items()}
                  for r in data["routes"]}
        self.assertEqual(tables["GET /dogs/<pk>/bare/"], {})
        self.assertEqual(tables["GET /dogs/<pk>/one/"], {"api_dog": True, "api_kennel": True, "api_log": True})
        self.assertEqual(tables["GET /dogs/<pk>/free/"], {"api_dog": True, "api_kennel": True})
        self.assertEqual(tables["GET /dogs/<pk>/asks/"], {"api_log": True})
        self.assertEqual(tables["GET /dogs/later/"], {"api_kennel": False, "api_log": False})
        self.assertEqual(tables["POST /dogs/"], {})  # no serializer to save with
        self.assertEqual(tables["GET /dogs/"], {"api_dog": True, "api_kennel": True})


class Unsure(unittest.TestCase):
    """What the source does not settle is said, not guessed."""

    def one(self, body: str, more: str = "") -> tuple[dict, dict]:
        data = chain.chains_of({"app.py": (
            f"from flask import Flask\napp = Flask(__name__)\n{more}\n"
            f"@app.get('/')\ndef view(thing, db):\n    {body}\n")})
        return data, data["steps"][data["routes"][0]["handler"]]

    def test_calls_that_lead_nowhere_known(self):
        more = "class Repo:\n    def store(self): pass\n    def get(self): pass\n"
        _, step = self.one("thing.store(); thing.get(); thing.other()", more)
        self.assertEqual([(u["what"], u["common"]) for u in step["unknown"]],
                         [("thing.store()", False), ("thing.get()", True)])

    def test_sql_made_at_run_time(self):
        data, step = self.one("db.execute(f'SELECT * FROM log_{thing}')")
        self.assertEqual(list(data["tables"]), ["<dynamic>"])
        self.assertEqual(step["sql"][0]["text"], "SELECT * FROM log_<dynamic>")
        _, step = self.one("db.execute(thing.sql)")
        self.assertIn("运行时才知道", step["unknown"][0]["what"])

        data, step = self.one("db.execute('SELECT * FROM a'); db.execute(thing)")
        self.assertEqual((list(data["tables"]), len(step["unknown"])), (["a"], 1))

    def test_only_passed_on_is_not_certain(self):
        more = "def job(db): db.execute('DELETE FROM old')\n"
        data, _ = self.one("thing.later(job)", more)
        self.assertFalse(chain.tables_of(data, data["routes"][0])["old"]["sure"])
        self.assertIn("不一定走到", chain.render(data, chain.look_up(data, "/")))

    def test_a_method_only_declared_leads_to_the_subclasses(self):
        more = ("class Base:\n    def run(self): raise NotImplementedError\n"
                "class Real(Base):\n    def run(self): self.db.execute('SELECT 1 FROM t')\n"
                "def made() -> Base: ...\n")
        data, _ = self.one("made().run()", more)
        self.assertEqual(chain.tables_of(data, data["routes"][0])["t"]["sure"], False)

    def test_circles_end(self):
        more = "def a(): return b()\ndef b(): return a()\nq = 'x'\nq = q.strip()\n"
        data, _ = self.one("a().x; db.execute(q)", more)
        self.assertIn("a", {s["name"] for s in data["steps"]})

    def test_a_query_built_in_many_steps(self):
        """Each step may follow any other, so their orders are too many to
        go through: 7 steps on another package's object took over 2 GB."""
        more = ("import sqlalchemy as sa\nengine = sa.create_engine('x')\n"
                "from flask_sqlalchemy import SQLAlchemy\ndb2 = SQLAlchemy(app)\n"
                "class Post(db2.Model):\n    id = db2.Column(db2.Integer)\n")
        steps = "".join(f"\n    if thing.a{i}: q = q.step{i}(Post.id == {i})" for i in range(30))
        data, _ = self.one(f"q = db2.session.query(Post){steps}\n    return q.all()", more)
        self.assertEqual(list(data["tables"]), ["post"])
        # The kept values still tell what was called last, and where.
        project = Project({"m.py": "import lib\ndef f(a):\n    q = lib.start()\n" + "".join(
            f"    if a: q = q.step{i}()\n" for i in range(30)) + "    return q\n"})
        self.assertEqual({v.last for v in project.returns(("m.py", 0))},
                         {"start", *(f"step{i}" for i in range(30))})

    def test_sql_put_together_in_many_steps(self):
        for way in ("sql = sql + ' AND x{}'", "sql = f'{{sql}} AND x{}'"):
            for count in (3, 12, 40):
                steps = "".join(f"\n    if thing: {way.format(i)}" for i in range(count))
                data, _ = self.one(f"sql = 'SELECT * FROM t WHERE 1'{steps}\n    db.execute(sql)")
                self.assertIn("t", data["tables"], (way, count))
        # Nothing to begin with: every order would be tried in vain.
        steps = "".join("\n    if thing: sql = sql.strip()" for _ in range(20))
        _, step = self.one(f"sql = thing.sql{steps}\n    db.execute(sql)")
        self.assertIn("运行时才知道", step["unknown"][0]["what"])


class Command(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        Repo(self.root).commit("start", Flask.APP)

    def run_cli(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["chain", *args, "--repo", str(self.root)])
        return code, out.getvalue()

    def test_from_an_endpoint(self):
        code, out = self.run_cli("POST /blog/3/update")
        self.assertEqual(code, 0)
        self.assertIn("get_post  app/blog.py:7（第 11 行调用）", out)
        self.assertIn("SQL 第 12 行：UPDATE post SET title = ?", out)
        self.assertIn("涉及的表：post（读、写），user（读）", out)
        self.assertNotIn("GET", out)

    def test_from_a_table_or_a_function(self):
        self.assertIn("用到它的接口：2 个", self.run_cli("user")[1])
        self.assertIn("用到它的接口：3 个", self.run_cli("app/db.py:get_db")[1])
        self.assertEqual(self.run_cli("nothing")[0], 2)

    def test_all_and_json(self):
        self.assertIn("3 个接口，其中 3 个查到了数据表", self.run_cli()[1])
        answer = json.loads(self.run_cli("post", "--json")[1])
        self.assertEqual([r["how"] for r in answer["found"][0]["routes"]],
                         [["read"], ["read", "write"], ["read", "write"]])

    def test_the_page_holds_the_data_safely(self):
        Repo(self.root).commit("more", {"app/blog.py": Flask.APP["app/blog.py"]
                                        + "# </script><b>\ndef end(): '</script>'\n"
                                        + "@bp.get('/e')\ndef e(): end()\n"})
        page = self.root / "chain.html"
        self.assertEqual(self.run_cli("--out", str(page))[0], 0)
        html = page.read_text(encoding="utf-8")
        data = re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S)[1]
        self.assertEqual(len(json.loads(data)["routes"]), 4)
        self.assertEqual(html.count("</script>"), 2)
        self.assertNotRegex(html, r"(?:src|href)=\"https?:")


if __name__ == "__main__":
    unittest.main()
