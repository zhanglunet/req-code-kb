"""Schedules, background tasks, consumers and commands as starting points."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path[:0] = [os.path.join(os.path.dirname(__file__), ".."), os.path.dirname(__file__)]

from test_trace import Repo

from reqkb import chain
from reqkb.cli import main

WHEN, QUEUE = "触发时间不能从源码确定", "队列名不能从源码确定"
NOBODY = "没有找到处理它的函数"
SAVE = "    db.execute('INSERT INTO log VALUES (1)')\n"


def entries(files: dict[str, str]) -> dict[str, tuple]:
    """{"定时 app.tick": (trigger, function, unknown)} for the files given."""
    data = chain.chains_of(files)
    return {f"{r['method']} {r['url']}": (
        r["trigger"], None if r["handler"] is None else data["steps"][r["handler"]]["name"],
        r["unknown"]) for r in data["routes"] if r["kind"] != "http"}


def handed_over(files: dict[str, str]) -> list[tuple[str, str, int]]:
    """(function, what it sends to the background, line)"""
    steps = chain.chains_of(files)["steps"]
    return [(s["name"], steps[c["to"]]["name"], c["line"]) for s in steps for c in s["calls"]
            if c["way"] == "async"]


class Celery(unittest.TestCase):
    TASKS = {
        "app/__init__.py": "",
        "app/worker.py": (
            "from celery import Celery\nfrom celery.schedules import crontab\n"
            "celery = Celery('app')\n"
            "HOUR = 3\n"
            "celery.conf.beat_schedule = {\n"
            "    'a': {'task': 'app.tasks.tidy', 'schedule': crontab(hour=HOUR, minute=0)},\n"
            "    'b': {'task': 'report', 'schedule': 30.0},\n"
            "    'c': {'task': 'app.tasks.gone', 'schedule': crontab(hour=pick())},\n"
            "    'd': {'task': 'celery.backend_cleanup', 'schedule': 60},\n}\n"),
        "app/tasks.py": (
            "from celery import shared_task\nfrom app.worker import celery\n"
            "@celery.task\ndef tidy():\n" + SAVE +
            "@shared_task(name='report', queue='slow')\ndef make_report(): pass\n"
            "@celery.task(queue=QUEUE)\ndef mail(to): pass\n")}

    def test_tasks_and_their_schedule(self):
        self.assertEqual(entries(self.TASKS), {
            "定时 app.tasks.gone": ("crontab(hour=pick())", None, [WHEN, NOBODY]),
            "定时 app.tasks.tidy": ("crontab(hour=3, minute=0)", "tidy", []),
            "定时 report": ("每 30.0 秒，队列 slow", "make_report", []),
            "任务 app.tasks.mail": ("队列 <dynamic>", "mail", [QUEUE])})

    def test_a_task_leads_to_its_tables(self):
        data = chain.chains_of(self.TASKS)
        route = next(r for r in data["routes"] if r["url"] == "app.tasks.tidy")
        self.assertEqual((route["path"], route["line"]), ("app/worker.py", 6))
        self.assertEqual(list(chain.tables_of(data, route)), ["log"])

    def test_a_schedule_added_in_code_or_put_together(self):
        found = entries({
            "tasks.py": (
                "from celery import Celery\napp = Celery()\n"
                "@app.task\ndef tick(): pass\n@app.task\ndef tock(): pass\n"
                "@app.on_after_configure.connect\ndef setup(sender, **kw):\n"
                "    sender.add_periodic_task(10, tick.s(), name='x')\n"),
            "settings.py": (
                "import os\ndef build():\n    found = {}\n"
                "    for one in [{'task': 'tasks.tock', 'env': 'A'}]:\n"
                "        found[one['env']] = {'task': one['task'], 'schedule': os.environ[one['env']]}\n"
                "    return found\n"
                "CELERY_BEAT_SCHEDULE = build()\n")})
        self.assertEqual(found, {"定时 tasks.tick": ("每 10 秒", "tick", []),
                                 "定时 tasks.tock": ("", "tock", [WHEN])})

    def test_a_schedule_that_cannot_be_read_is_told(self):
        data = chain.chains_of({"settings.py": "import x\nCELERY_BEAT_SCHEDULE = x.load()\n"})
        self.assertEqual(data["unclear"], [["settings.py", 2]])

    def test_handing_over_is_told_from_calling(self):
        files = self.TASKS | {"app/web.py": (
            "from fastapi import BackgroundTasks, FastAPI\nfrom functools import partial\n"
            "from app.tasks import mail, make_report, tidy\nfrom app.worker import celery\n"
            "app = FastAPI()\n"
            "@app.post('/a')\ndef a(): mail.delay(1)\n"
            "@app.post('/b')\ndef b(): (tidy.s() | make_report.si()).apply_async()\n"
            "@app.post('/c')\ndef c(): celery.send_task('report')\n"
            "@app.post('/d')\ndef d(): on_commit(partial(mail.delay, 1))\n"
            "@app.post('/e')\ndef e(): tidy()\n"
            "@app.post('/f')\ndef f(later: BackgroundTasks): later.add_task(note, 1)\n"
            "def note(x):\n" + SAVE)}
        self.assertEqual(sorted(handed_over(files)), [
            ("a", "mail", 7), ("b", "make_report", 9), ("b", "tidy", 9), ("c", "make_report", 11),
            ("d", "mail", 13), ("f", "note", 17)])
        data = chain.chains_of(files)
        self.assertIn("放到后台异步执行", chain.render(data, chain.look_up(data, "POST /f")))

    def test_preparing_a_task_is_not_sending_it(self):
        data = chain.chains_of(self.TASKS | {"app/web.py": (
            "from flask import Flask\nfrom app.tasks import tidy\napp = Flask(__name__)\n"
            "@app.get('/show')\ndef show(): return str(tidy.s())\n"
            "@app.get('/go')\ndef go():\n    sig = tidy.s()\n    sig.delay()\n")})
        self.assertEqual({r["url"]: chain.tables_of(data, r)["log"]["sure"]
                          for r in data["routes"] if r["kind"] == "http"},
                         {"/show": False, "/go": True})

    def test_decorators_under_another_name(self):
        self.assertEqual(entries({"t.py": (
            "from celery import shared_task as background\nfrom dramatiq import actor as act\n"
            "from rq.decorators import job as rq_job\n"
            "@background\ndef a(): pass\n@act\ndef b(): pass\n@rq_job('q')\ndef c(): pass\n")}), {
            "任务 t.a": ("", "a", []), "任务 t.b": ("", "b", []), "任务 t.c": ("队列 q", "c", [])})

    def test_tasks_as_classes(self):
        files = {"t.py": (
            "from celery import Celery, Task\napp = Celery()\n"
            "class Base(Task): pass\n"
            "class Send(Base):\n    name = 'send'\n    def run(self): pass\n"
            "@app.task(base=Base)\ndef go(): Send().delay()\n")}
        self.assertEqual(entries(files), {"任务 send": ("", "Send.run", []),
                                          "任务 t.go": ("", "go", [])})
        self.assertEqual(handed_over(files), [("go", "Send.run", 8)])

    def test_others_named_task_do_not_count(self):
        self.assertEqual(entries({"a.py": (
            "from invoke import task\nfrom mine import app\n@task\ndef build(c): pass\n"
            "@app.task\ndef x(): pass\n")}), {})


class Others(unittest.TestCase):
    def test_apscheduler(self):
        self.assertEqual(entries({"jobs.py": (
            "import os\nfrom apscheduler.schedulers.background import BackgroundScheduler\n"
            "from apscheduler.triggers.cron import CronTrigger\n"
            "sched = BackgroundScheduler()\nEVERY = 5\n"
            "@sched.scheduled_job('interval', minutes=EVERY, id='p')\ndef poll(): pass\n"
            "def night(): pass\ndef late(): pass\ndef once(): pass\n"
            "class Jobs:\n    def start(self):\n        sched.add_job(self.run, 'cron', hour=int(os.environ['H']))\n"
            "    def run(self): pass\n"
            "sched.add_job(night, CronTrigger(hour=2), id='n')\n"
            "sched.add_job(once)\n"
            "sched.add_job('jobs:late', trigger='interval', seconds=9)\n"
            "sched.add_job(lambda: 1, 'interval', days=1, id='daily')\n")}), {
            "定时 jobs.poll": ("interval minutes=5", "poll", []),
            "定时 jobs.night": ("CronTrigger(hour=2)", "night", []),
            "定时 jobs.late": ("interval seconds=9", "late", []),
            "定时 jobs.once": ("只运行一次", "once", []),
            "定时 jobs.Jobs.run": ("cron hour=int(os.environ['H'])", "Jobs.run", [WHEN]),
            "定时 daily": ("interval days=1", None, [NOBODY])})

    def test_schedule_dramatiq_and_rq(self):
        files = {"jobs.py": (
            "import schedule, dramatiq\nfrom rq import Queue\nfrom rq.decorators import job as rq_job\n"
            "from functools import partial\njob = partial(rq_job, result_ttl=1)\nq = Queue()\n"
            "def tick(): pass\nschedule.every().day.at('10:30').do(tick)\n"
            "@dramatiq.actor(queue_name='img')\ndef resize(): pass\n"
            "@job('mails')\ndef mail(): resize.send()\n"
            "def big(): pass\ndef go():\n    q.enqueue(big, 1)\n    mail.delay()\n")}
        self.assertEqual(entries(files), {
            "定时 jobs.tick": ("every().day.at('10:30')", "tick", []),
            "任务 jobs.resize": ("队列 img", "resize", []),
            "任务 jobs.mail": ("队列 mails", "mail", []),
            "任务 jobs.big": ("", "big", [])})
        self.assertEqual(handed_over(files), [("mail", "resize", 12)])

    def test_a_queue_of_the_project_is_not_rq(self):
        files = {"app.py": (
            "from flask import Flask\nfrom mine import make\napp = Flask(__name__)\n"
            "class Queue:\n    def enqueue(self, f): pass\n"
            "queue = Queue()\nother_queue = make()\ndef work():\n" + SAVE +
            "@app.get('/')\ndef x():\n    queue.enqueue(work)\n    other_queue.enqueue(work)\n")}
        self.assertEqual(entries(files), {})
        data = chain.chains_of(files)
        self.assertFalse(chain.tables_of(data, data["routes"][0])["log"]["sure"])

    def test_messages(self):
        self.assertEqual(entries({
            "a.py": (
                "import pika\nclass Reader:\n    QUEUE = 'orders'\n"
                "    def start(self, ch):\n"
                "        ch.basic_consume(queue=self.QUEUE, on_message_callback=self.on_order)\n"
                "        ch.basic_consume(self.on_old, 'old')\n"
                "    def on_order(self, *a):\n        self.db.execute('INSERT INTO orders VALUES (1)')\n"
                "    def on_old(self, *a): pass\n"),
            "b.py": (
                "from kombu import Queue\nfrom kombu.mixins import ConsumerMixin\n"
                "QUEUES = [Queue('x'), Queue('y')]\n"
                "class W(ConsumerMixin):\n    def get_consumers(self, Consumer, channel):\n"
                "        return [Consumer(queues=QUEUES, callbacks=[self.work])]\n"
                "    def work(self, body, message): pass\n"),
            "c.py": (
                "from faststream.kafka import KafkaBroker\nimport os\nbroker = KafkaBroker()\n"
                "@broker.subscriber('pay')\nasync def pay(m): pass\n"
                "@broker.subscriber(os.environ['T'])\nasync def other(m): pass\n"),
            "d.py": (
                "import faust\napp = faust.App('x')\nclicks = app.topic('clicks')\n"
                "@app.agent(clicks)\nasync def count(stream): pass\n")}), {
            "消息 orders": ("", "Reader.on_order", []), "消息 old": ("", "Reader.on_old", []),
            "消息 x、y": ("", "W.work", []), "消息 pay": ("", "pay", []),
            "消息 <dynamic>": ("", "other", ["主题或队列名不能从源码确定"]),
            "消息 clicks": ("", "count", [])})

    def test_tests_are_left_out(self):
        self.assertEqual(entries({"tests/test_a.py": (
            "from celery import shared_task\n@shared_task\ndef x(): pass\n")}), {})


class Commands(unittest.TestCase):
    def test_click_groups(self):
        files = {
            "cli.py": (
                "import click\nfrom users import users\nfrom data import data\n"
                "@click.group()\ndef cli(): connect()\ndef connect(): pass\n"
                "@cli.command()\ndef show_all(): pass\n"
                "cli.add_command(users)\ncli.add_command(data, 'db')\n"),
            "users.py": (
                "import click\n@click.group()\ndef users(): pass\n"
                "@users.command('add')\ndef add_user(): db.execute('INSERT INTO user VALUES (1)')\n"),
            "data.py": (
                "import click\ndata = click.Group()\n@data.command()\ndef drop(): pass\n")}
        self.assertEqual({k: v[1] for k, v in entries(files).items()}, {
            "命令 show-all": "show_all", "命令 users add": "add_user", "命令 db drop": "drop"})
        data = chain.chains_of(files)
        route = next(r for r in data["routes"] if r["url"] == "users add")
        self.assertEqual([(data["steps"][a["to"]]["name"], a["way"]) for a in route["around"]],
                         [("cli", "group"), ("users", "group")])

    def test_groups_from_another_file(self):
        """The files of the commands name neither click nor Typer."""
        files = {
            "a_deep.py": "from sub import jobs\n@jobs.command()\ndef purge(): pass\n",
            "root.py": "import click\n@click.group()\ndef cli(): pass\ndef plain(): pass\n",
            "sub.py": "from root import cli\n@cli.group()\ndef jobs():\n" + SAVE,
            "other.py": "from root import plain\n@plain.command()\ndef nothing(): pass\n",
            "app.py": "import typer\napp = typer.Typer()\n",
            "start.py": "from app import app\n@app.callback()\ndef init():\n" + SAVE,
            "work.py": "from app import app\n@app.command()\ndef work(): pass\n"}
        self.assertEqual({k: v[1] for k, v in entries(files).items()},
                         {"命令 jobs purge": "purge", "命令 work": "work"})
        data = chain.chains_of(files)
        self.assertEqual({r["url"]: list(chain.tables_of(data, r)) for r in data["routes"]},
                         {"jobs purge": ["log"], "work": ["log"]})

    def test_flask_and_typer(self):
        self.assertEqual({k: v[1] for k, v in entries({
            "app.py": (
                "from flask import Blueprint, Flask\nfrom flask.cli import AppGroup\nimport click\n"
                "app = Flask(__name__)\nbp = Blueprint('blog', __name__)\n"
                "db = AppGroup('db')\napp.cli.add_command(db)\n"
                "@app.cli.command('init')\ndef init(): pass\n"
                "@bp.cli.command('sync')\ndef sync(): pass\n"
                "@db.command('up')\ndef up(): pass\n"),
            "tool.py": (
                "import typer\nmain = typer.Typer()\nsub = typer.Typer()\n"
                "main.add_typer(sub, name='items')\n"
                "@main.command()\ndef run_all(): pass\n"
                "@sub.command('new')\ndef make(): pass\n")}).items()}, {
            "命令 flask init": "init", "命令 flask blog sync": "sync", "命令 flask db up": "up",
            "命令 run-all": "run_all", "命令 items new": "make"})

    DJANGO = {
        "app/models.py": "from django.db import models\nclass Item(models.Model): pass\n",
        "app/management/commands/_base.py": (
            "from django.core.management.base import BaseCommand\nclass Base(BaseCommand):\n"
            "    def handle(self, *a, **k): self.work()\n"),
        "app/management/commands/tidy.py": (
            "from app.models import Item\nfrom app.management.commands._base import Base\n"
            "class Command(Base):\n    def handle(self, *a, **k): Item.objects.all().delete()\n"),
        "app/management/commands/daily.py": (
            "from django.core.management import call_command\n"
            "from django.core.management.base import BaseCommand\n"
            "class Command(BaseCommand):\n    def handle(self, *a, **k): call_command('tidy')\n")}

    def test_django(self):
        data = chain.chains_of(self.DJANGO)
        self.assertEqual({r["url"]: list(chain.tables_of(data, r)) for r in data["routes"]},
                         {"manage.py tidy": ["app_item"], "manage.py daily": ["app_item"]})
        self.assertEqual([r["url"] for r in chain.look_up(data, "tidy")["routes"]],
                         ["manage.py tidy"])


class CommandLine(unittest.TestCase):
    def test_choosing_a_kind(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        repo = Repo(Path(directory.name))
        repo.commit("all", {
            "app.py": ("from flask import Flask\napp = Flask(__name__)\n"
                       "@app.get('/log')\ndef log(): db.execute('SELECT * FROM log')\n"
                       "@app.cli.command('log')\ndef write():\n" + SAVE)})

        def run(*args: str) -> str:
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                main(["chain", "--repo", str(repo.path), *args])
            return out.getvalue()

        whole = run()
        self.assertIn("1 个接口、1 个命令", whole)
        self.assertIn("命令 flask log  （click，app.py:5）", whole)
        self.assertNotIn("GET /log", run("--kind", "command"))
        self.assertEqual([r["url"] for r in json.loads(run("--kind", "http", "--json"))["routes"]],
                         ["/log"])
        table = run("log")
        self.assertIn("用到它的起点：2 个", table)
        self.assertIn("命令 flask log  [写]", table)


if __name__ == "__main__":
    unittest.main()
