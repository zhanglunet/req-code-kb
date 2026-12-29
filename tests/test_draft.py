"""A first ontology/ from the tables of the code: columns, keys, relations, and what is left open."""

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path[:0] = [os.path.join(os.path.dirname(__file__), ".."), os.path.dirname(__file__)]

from test_trace import Repo

from reqkb.cli import main
from reqkb.ddl import Reader, joins_in, read_files
from reqkb.sqltables import tables_in

# Made up: a small library.
FIRST = """-- Books of the library.
CREATE TABLE books (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,          -- as on the cover
  isbn TEXT UNIQUE,
  price DECIMAL(8, 2),
  -- where it stands; empty when lent out
  shelf TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE loans (
  id INTEGER PRIMARY KEY,
  book_id INTEGER NOT NULL,
  reader_id INTEGER REFERENCES readers (id),
  status TEXT NOT NULL CHECK (status IN ('out', 'back')),
  due_at TEXT
);
CREATE TABLE readers (id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE old_stock (id INTEGER PRIMARY KEY);
"""
SECOND = """CREATE TABLE loans_new (
  id INTEGER PRIMARY KEY, book_id INTEGER NOT NULL, reader_id INTEGER REFERENCES readers (id),
  status TEXT NOT NULL CHECK (status IN ('out', 'back', 'lost')), due_at TEXT, branch_id INTEGER);
INSERT INTO loans_new SELECT id, book_id, reader_id, status, due_at, NULL FROM loans;
DROP TABLE loans;
ALTER TABLE loans_new RENAME TO loans;
ALTER TABLE books ADD COLUMN pages INTEGER;
"""
APP = '''import sqlite3
from flask import Flask

app = Flask(__name__)
db = sqlite3.connect("library.db")


@app.get("/loans")
def loans():
    return db.execute("SELECT b.title FROM loans l JOIN books b ON b.id = l.book_id").fetchall()


@app.post("/loans/<loan>/back")
def back(loan):
    db.execute("UPDATE loans SET status = 'back' WHERE id = ?", (loan,))
    return db.execute("SELECT name FROM readers").fetchone()


@app.get("/count")
def count():
    return db.execute("SELECT n FROM totals").fetchone()
'''


class Files(unittest.TestCase):
    def test_migrations_are_read_in_order(self):
        reader, = read_files({"db/10_more.sql": SECOND, "db/2_first.sql": FIRST, "db/2_first.down.sql": "DROP TABLE books;"})
        self.assertEqual({*reader.tables}, {"books", "loans", "readers", "old_stock"})
        books, loans = reader.tables["books"], reader.tables["loans"]
        self.assertEqual({c.name: c.kind for c in books.columns.values()}, {
            "id": "integer", "title": "string", "isbn": "string", "price": "number", "shelf": "string",
            "created_at": "datetime", "pages": "integer"})
        self.assertEqual((books.key, books.says, books.columns["isbn"].unique), (["id"], "Books of the library.", True))
        self.assertEqual((books.columns["title"].says, books.columns["shelf"].says),
                         ("as on the cover", "where it stands; empty when lent out"))
        self.assertEqual((loans.path, loans.columns["status"].enum), ("db/10_more.sql", ["out", "back", "lost"]))
        self.assertEqual(loans.columns["reader_id"].to, ("readers", "id"))

    def test_dialects(self):
        reader = Reader()
        reader.read("""CREATE TYPE mood AS ENUM ('good', 'bad');
            CREATE TABLE IF NOT EXISTS public."Orders" (id bigserial, buyer bigint, feel mood, at timestamptz,
              note text COMMENT '备注, 选填', state enum('new','paid') NOT NULL, ok tinyint(1),
              PRIMARY KEY (id), CONSTRAINT who FOREIGN KEY (buyer) REFERENCES users(id) ON DELETE CASCADE,
              KEY by_buyer (buyer)) ENGINE=InnoDB COMMENT='订单';
            ALTER TABLE ONLY public."Orders" ADD CONSTRAINT c CHECK ((note = ANY (ARRAY['a'::text, 'b'::text])));
            COMMENT ON COLUMN public."Orders".at IS 'when it was placed';
            CREATE UNIQUE INDEX one ON public."Orders" (note);""", "a.sql")
        made = reader.tables["public.Orders"]
        self.assertEqual((made.label, made.key), ("订单", ["id"]))
        self.assertEqual({n: (c.kind, c.enum) for n, c in made.columns.items()}, {
            "id": ("integer", []), "buyer": ("integer", []), "feel": ("string", ["good", "bad"]),
            "at": ("datetime", []), "note": ("string", ["a", "b"]), "state": ("string", ["new", "paid"]),
            "ok": ("boolean", [])})
        self.assertEqual((made.columns["buyer"].to, made.columns["at"].says, made.columns["note"].unique),
                         (("users", "id"), "when it was placed", True))

    def test_what_a_later_migration_drops(self):
        """A rule that is gone must not be told as a fact."""
        reader, = read_files({"db/1.sql": """
            CREATE TABLE shelves (id INT PRIMARY KEY, room VARCHAR(9) UNIQUE, code TEXT, label TEXT,
                state TEXT CHECK (state IN ('open', 'shut')), hall INT REFERENCES halls (id), kept TEXT UNIQUE,
                UNIQUE KEY by_label (label), CONSTRAINT to_hall FOREIGN KEY (code) REFERENCES halls (code));
            CREATE UNIQUE INDEX shelves_code ON shelves (code);""", "db/2.sql": """
            ALTER TABLE shelves DROP INDEX room, DROP KEY by_label, DROP FOREIGN KEY to_hall;
            DROP INDEX IF EXISTS shelves_code;
            ALTER TABLE shelves DROP CONSTRAINT shelves_state_check;
            ALTER TABLE shelves DROP CONSTRAINT IF EXISTS shelves_hall_fkey;
            ALTER TABLE shelves MODIFY kept VARCHAR(20) NOT NULL;"""})
        columns = reader.tables["shelves"].columns
        self.assertEqual([n for n, c in columns.items() if c.unique], ["kept"])
        self.assertEqual([n for n, c in columns.items() if c.to or c.enum], [])
        self.assertEqual(list(columns), ["id", "room", "code", "label", "state", "hall", "kept"])

    def test_a_column_named_key(self):
        reader, = read_files({"db/1.sql": """
            CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT, KEY by_value (value(9)), INDEX (value));
            CREATE TABLE more (key VARCHAR(9) NOT NULL, `index` TEXT, KEY by_key USING BTREE (key));"""})
        self.assertEqual({name: ([*made.columns], made.key) for name, made in reader.tables.items()}, {
            "settings": (["key", "value"], ["key"]), "more": (["key", "index"], [])})

    def test_a_column_told_anew(self):
        """MySQL keeps its keys, also under a new name."""
        reader, = read_files({"db/1.sql": """
            CREATE TABLE orders (id INT PRIMARY KEY, code INT UNIQUE, shop INT REFERENCES shops (id));
            ALTER TABLE orders CHANGE COLUMN id order_id BIGINT NOT NULL, CHANGE code number BIGINT, MODIFY shop BIGINT;"""})
        made = reader.tables["orders"]
        self.assertEqual((made.key, [*made.columns]), (["order_id"], ["order_id", "number", "shop"]))
        self.assertEqual((made.columns["number"].unique, made.columns["shop"].to), (True, ("shops", "id")))

    def test_what_a_column_may_hold(self):
        reader, = read_files({"db/1.sql": """
            CREATE TYPE mood AS ENUM ('sad', 'ok');
            CREATE TABLE users (id INT PRIMARY KEY, may SET('read', 'write') COMMENT 'rights', feels mood,
                kind TEXT, state TEXT, CHECK (kind = 'guest' OR state IN ('new')),
                level TEXT CHECK (level IS NULL OR level IN ('a', 'b')),
                any1 TEXT CHECK ((any1)::text = ANY ((ARRAY['x'::character varying, 'y'::character varying])::text[])),
                any2 TEXT CHECK (any2 LIKE ANY (ARRAY['x%', 'y%'])), any3 TEXT CHECK (any3 >= ANY (ARRAY['x'])),
                bad TEXT CHECK (NOT (bad IN ('x', 'y'))), worse TEXT CHECK (worse NOT IN ('x')),
                more TEXT CHECK (more = 'z' OR more IN ('x', 'y')), long TEXT CHECK (long LIKE 'z%' OR long IN ('x')),
                sure TEXT CHECK (sure IS NOT NULL AND sure IN ('x')));
            ALTER TYPE mood ADD VALUE IF NOT EXISTS 'glad' AFTER 'ok';
            ALTER TYPE mood RENAME VALUE 'sad' TO 'low';
            ALTER TABLE users DROP COLUMN id;"""})
        made = reader.tables["users"]
        self.assertEqual({n: c.enum for n, c in made.columns.items()}, {
            "may": [], "feels": ["low", "ok", "glad"], "kind": [], "state": [], "level": ["a", "b"],
            "any1": ["x", "y"], "any2": [], "any3": [], "bad": [], "worse": [], "more": [], "long": [], "sure": ["x"]})
        self.assertEqual((made.key, made.columns["may"].says), ([], "rights\n可以同时取几个：read、write"))

    def test_a_named_key_that_is_dropped(self):
        for made in ("order_id INT, CONSTRAINT pk_orders PRIMARY KEY (order_id)",
                     "order_id INT CONSTRAINT pk_orders PRIMARY KEY"):
            for name, key in (("pk_orders", []), ("other", ["order_id"])):
                reader, = read_files({"db/1.sql": f"CREATE TABLE orders ({made});"
                                                  f"ALTER TABLE orders DROP CONSTRAINT {name};"})
                self.assertEqual(reader.tables["orders"].key, key, (made, name))

    def test_two_schemas(self):
        """The schema may be left out, but two that are told are two tables."""
        reader, = read_files({"db/1.sql": """CREATE TABLE shop.orders (id INT); CREATE TABLE crm.orders (id INT);
            CREATE TABLE shop.items (id INT); ALTER TABLE crm.orders ADD COLUMN customer TEXT;
            ALTER TABLE items ADD COLUMN name TEXT; ALTER TABLE orders ADD COLUMN whose TEXT;"""})
        self.assertEqual({name: [*made.columns] for name, made in reader.tables.items()}, {
            "shop.orders": ["id"], "crm.orders": ["id", "customer"], "shop.items": ["id", "name"]})

    def test_joins(self):
        for sql, wanted in (
                ("SELECT 1 FROM loans l JOIN books AS b ON b.id = l.book_id", [("books.id", "loans.book_id")]),
                ("DELETE FROM loans WHERE book_id IN (SELECT id FROM books)", [("loans.book_id", "books.id")]),
                ("SELECT (SELECT COUNT(*) FROM loans l WHERE l.book_id = b.id) FROM books b",
                 [("loans.book_id", "books.id")]),
                ("SELECT 1 FROM a x, b x WHERE x.id = b.a_id", []),  # one name for two
                ("UPDATE loans SET status = ? WHERE id = ?", [])):
            self.assertEqual([tuple(".".join(side) for side in pair) for pair in joins_in(sql)], wanted, sql)

    def test_text_that_was_cut_off(self):
        self.assertEqual(tables_in("WITH a AS ("), [])


class Draft(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "library"
        self.root.mkdir()
        self.repo = Repo(self.root)
        self.out = Path(tmp.name) / "draft"

    def draft(self, files: dict[str, str], *args: str) -> tuple[dict, dict, str]:
        self.repo.commit("REQ-1 first", files)
        code, text = self.run_cli(*args)
        self.assertEqual(code, 0, text)
        return *(json.loads((self.out / f"{name}.json").read_text(encoding="utf-8"))[key]
                 for name, key in (("model", "entities"), ("mappings", "mappings"))), \
            (self.out / "review.md").read_text(encoding="utf-8")

    def run_cli(self, *args: str) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["ontology", "--repo", str(self.root), "--out", str(self.out), *args])
        return code, out.getvalue() + err.getvalue()

    def test_from_sql(self):
        files = {"app.py": APP, "db/001.sql": FIRST, "db/002.sql": SECOND, "tests/fixture.sql": "CREATE TABLE totals (n INT);"}
        model, mappings, review = self.draft(files)
        self.assertEqual({*model}, {"Book", "Loan", "Reader"})  # old_stock is not used, totals is not made
        self.assertEqual(model["Loan"]["relations"], {"book": "Book", "reader": "Reader"})
        self.assertIn("关系 book 是从联表查询看出来的，待确认。", model["Loan"]["notes"])
        self.assertEqual(model["Loan"]["attributes"]["status"], {"enum": ["out", "back", "lost"]})
        self.assertEqual(model["Book"]["attributes"]["price"], {"type": "number", "unit": "待确认"})
        self.assertEqual(mappings["Loan"], {"table": "loans", "fields": {"book": "book_id", "reader": "reader_id"}})
        self.assertRegex(review, r"`book_id` 是不是指向 Book？代码没有声明外键，只在联表查询里这样用。依据：`app.py:\d+`")
        self.assertIn("- `reader` → Reader，`db/002.sql:2`", review)
        self.assertRegex(review, r"- back（写）`app.py:\d+`")
        self.assertIn("名字像时间，但存成了文字，是日期（date）还是日期加时间（datetime）：`due_at`", review)
        self.assertRegex(review, r"没找到定义的.*`totals`")
        self.assertRegex(review, r"没查到代码用到的表.*`old_stock`")

    def test_only_some_tables_and_nothing_overwritten(self):
        files = {"app.py": APP, "db/001.sql": FIRST}
        model, _, review = self.draft(files, "--table", "loans")
        self.assertEqual({*model}, {"Loan"})
        self.assertNotIn("relations", model["Loan"])
        self.assertIn("那张表不在初稿里", review)
        before = (self.out / "model.json").read_bytes()
        code, text = self.run_cli()
        self.assertNotEqual(code, 0)
        self.assertIn("不会覆盖", text)
        self.assertEqual((self.out / "model.json").read_bytes(), before)
        self.out = self.out.with_name("other")
        self.assertIn("没有这张表：nothing", self.run_cli("--table", "nothing")[1])
        self.assertFalse(self.out.exists())

    def test_names_the_project_has_settled_stay(self):
        own = {"manifest.json": {"namespace": "lib", "core_version": "0.4.0"},
               "model.json": {"entities": {"Lending": {"extends": "core:Task"}}},
               "mappings.json": {"mappings": {"Lending": {"table": "loans", "label": "借阅"},
                                              "core:Person": {"table": "readers"}}}}
        model, mappings, review = self.draft({"app.py": APP, "db/001.sql": FIRST} | {
            f"ontology/{name}": json.dumps(content) for name, content in own.items()})
        self.assertEqual({*model}, {"Book", "Lending"})
        self.assertEqual((model["Lending"]["extends"], model["Lending"]["relations"]["reader"],
                          mappings["Lending"]["label"]), ("core:Task", "core:Person", "借阅"))
        self.assertIn("## 借阅（Lending）", review)
        self.assertEqual(json.loads((self.out / "manifest.json").read_text())["namespace"], "lib")

    def test_sql_in_python_that_changes_a_table(self):
        model, _, _ = self.draft({"app.py": '''from flask import Flask
app = Flask(__name__)
@app.get("/a")
def a():
    return db.execute("SELECT status FROM orders").fetchall()
''', "migrations/2_first.py": '''
def upgrade():
    op.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, code TEXT UNIQUE)")
''', "migrations/10_more.py": '''
def upgrade():
    op.execute("ALTER TABLE orders ADD COLUMN status TEXT CHECK (status IN ('new', 'paid'))")
    op.execute("ALTER TABLE orders DROP CONSTRAINT orders_code_key")

def downgrade():
    op.execute("ALTER TABLE orders DROP COLUMN status")

class Migration:
    operations = [migrations.RunSQL("ALTER TABLE orders ADD COLUMN note TEXT", "ALTER TABLE orders DROP COLUMN note")]
'''})
        self.assertEqual(model["Order"]["attributes"], {
            "code": {"type": "string"}, "status": {"enum": ["new", "paid"]}, "note": {"type": "string"}})

    def test_a_key_shared_with_a_third_table(self):
        sql = ("CREATE TABLE notes (id INTEGER PRIMARY KEY); CREATE TABLE runs (note_id INTEGER PRIMARY KEY);"
               "CREATE TABLE items (id INTEGER PRIMARY KEY, note_id INTEGER);")
        model, _, review = self.draft({"db/1.sql": sql, "app.py": '''from flask import Flask
app = Flask(__name__)
@app.get("/a")
def a():
    db.execute("SELECT 1 FROM runs r JOIN items i ON i.note_id = r.note_id")
    return db.execute("SELECT id FROM notes").fetchall()
'''})
        self.assertEqual(model["Item"]["relations"], {"note": "Note"})
        self.assertIn("只看到它和 runs 的同名列相等，再推到这张表", review)

    def test_django(self):
        model, mappings, _ = self.draft({"shop/settings.py": "INSTALLED_APPS = ['shop']\n", "shop/models.py": '''
from django.db import models
from django.utils.translation import gettext_lazy as _


class Tag(models.Model):
    name = models.CharField(max_length=9)


class Order(models.Model):
    class State(models.TextChoices):
        NEW = "new", _("新建")
        PAID = "paid", _("已付")

    class Level(models.IntegerChoices):
        LOW = -1, "低"
        HIGH = 1, "高"

    level = models.IntegerField(choices=Level.choices)
    kind = models.IntegerField(choices=[(0, "New"), (1, "Paid")])
    state = models.CharField(_("状态"), max_length=9, choices=State.choices)
    parent = models.ForeignKey("self", null=True, on_delete=models.CASCADE)
    tags = models.ManyToManyField(Tag)
    count = models.PositiveIntegerField(default=0)

    def pay(self):
        self.count = 1

    class Meta:
        verbose_name = "订单"
''', "shop/views.py": '''from shop.models import Order, Tag


def pay(request, pk):
    order = Order.objects.get(pk=pk)
    order.tags.add(Tag.objects.create(name="x"))
    order.save()
''', "shop/urls.py": '''from django.urls import path
from shop import views

urlpatterns = [path("pay/<int:pk>", views.pay)]
'''})
        self.assertEqual({*model}, {"Order", "Tag"})
        self.assertEqual(model["Order"]["attributes"], {
            "state": {"enum": ["new", "paid"], "meanings": {"new": "新建", "paid": "已付"}, "notes": "状态"},
            "level": {"enum": ["-1", "1"], "meanings": {"-1": "低", "1": "高"}},
            "kind": {"enum": ["0", "1"], "meanings": {"0": "New", "1": "Paid"}},
            "count": {"type": "integer", "unit": "待确认"}})
        self.assertEqual(model["Order"]["relations"], {"parent": "Order", "tags": "Tag"})
        self.assertEqual((mappings["Order"]["table"], mappings["Order"]["label"]), ("shop_order", "订单"))

    def test_sqlalchemy(self):
        model, _, _ = self.draft({"app.py": '''import enum
from flask import Flask
from sqlalchemy import Column, Enum, ForeignKey, Integer, String, select
from sqlalchemy.orm import Mapped, declarative_base, mapped_column, relationship

Base = declarative_base()
app = Flask(__name__)


class Same(enum.Enum):
    a = "a"
    b = "b"


class Other(enum.Enum):
    A = "one"


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    mail = Column("email", String, unique=True, comment="company mail")


class Post(Base):
    __tablename__ = "posts"
    id: Mapped[int] = mapped_column(primary_key=True)
    author: Mapped[int] = mapped_column(ForeignKey("users.id"))
    kind = Column(Enum(Same))
    other = Column(Enum(Other))
    writer = relationship(User)


@app.get("/posts")
def posts():
    return session.execute(select(Post).join(User)).all()
'''})
        self.assertEqual(model["User"]["attributes"], {"email": {"type": "string", "unique": True, "notes": "company mail"}})
        self.assertEqual(model["Post"]["relations"], {"author": "User"})
        self.assertEqual(model["Post"]["attributes"]["kind"], {"enum": ["a", "b"]})
        # The database keeps "A" or "one", depending on settings: not for us to say.
        self.assertNotIn("enum", model["Post"]["attributes"]["other"])

    def test_no_tables(self):
        self.repo.commit("REQ-1 first", {"a.py": "x = 1\n"})
        code, text = self.run_cli()
        self.assertNotEqual(code, 0)
        self.assertIn("没有查到代码用到的数据表", text)
        self.assertFalse(self.out.exists())

    @unittest.skipUnless(importlib.util.find_spec("tree_sitter_typescript"), "needs the TypeScript parser")
    def test_drizzle_and_prisma(self):
        route = '''import express from "express";
%s
const app = express();
app.get("/posts", async (req, res) => { res.json(await %s); });
'''
        drizzle = '''import { drizzle } from "drizzle-orm/d1";
import { sqliteTable, integer, text } from "drizzle-orm/sqlite-core";
export const users = sqliteTable("users", { id: integer("id").primaryKey() });
export const posts = sqliteTable("posts", {
  id: integer("id").primaryKey(),
  authorId: integer("author_id").notNull().references(() => users.id),
  state: text("state", { enum: ["draft", "live"] }),
});
const db = drizzle(env.DB);'''
        prisma = '''enum State {
  DRAFT @map("draft") // @map("no")
  LIVE
}

/// Someone who writes
model User {
  id    Int    @id
  posts Post[]
}

model Post {
  id       Int   @id
  authorId Int   @map("author_id") // who wrote it
  author   User  @relation(fields: [authorId], references: [id])
  state    State
  @@map("posts")
}
'''
        for files, table in (
                ({"a.ts": route % (drizzle, "db.select().from(posts).leftJoin(users)")}, "posts"),
                ({"a.ts": route % ('import { PrismaClient } from "@prisma/client";\nconst p = new PrismaClient();',
                                   "p.post.findMany({ include: { author: true } })"),
                  "prisma/schema.prisma": prisma}, "posts")):
            self.out = self.out.with_name(self.out.name + "x")
            model, mappings, _ = self.draft(files, "--language", "typescript")
            name = next(n for n, m in mappings.items() if m["table"] == table)
            self.assertEqual([*model[name]["relations"].values()], [next(n for n in model if n != name)])
            self.assertEqual({v.lower() for v in model[name]["attributes"]["state"]["enum"]}, {"draft", "live"})
            self.assertIn("draft", model[name]["attributes"]["state"]["enum"])  # as it is stored


if __name__ == "__main__":
    unittest.main()
