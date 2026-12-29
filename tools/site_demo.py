"""Answers for the site's online demo (site/demo/), from a real project.

The demo has no server: every question it can answer is asked here once and
the output of reqkb is stored word for word. Run again after a change to what
reqkb prints, and commit the result:

    python tools/site_demo.py <empty directory for the checkout>

The project is miguelgrinberg/microblog (MIT). Its history has one commit for
each chapter of a tutorial, and each chapter adds one feature, so the chapter
number serves as the requirement number.
"""

import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "site" / "demo"
URL = "https://github.com/miguelgrinberg/microblog"
COMMIT = "a975ef64864354867c88e0ed3a17ba7d17dca752"
ID = r"Chapter \d+"
ENV = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONHASHSEED": "0"}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout


def reqkb(repo: Path, *args: str) -> str | None:
    """What the command prints, or None when it finds nothing."""
    done = subprocess.run([sys.executable, "-m", "reqkb", *args, "--id", ID], cwd=repo,
                          env=ENV, capture_output=True, text=True)
    if done.returncode not in (0, 2):
        raise SystemExit(done.stderr)
    return done.stdout.rstrip() if done.returncode == 0 else None


def main() -> None:
    repo = Path(sys.argv[1]).resolve()
    if not (repo / ".git").exists():
        subprocess.run(["git", "clone", "-q", URL, str(repo)], check=True)
    git(repo, "checkout", "-q", COMMIT)

    chain = json.loads(reqkb(repo, "chain", "--json"))
    questions = []

    def add(kind: str, name: str, title: str = "", *others: str) -> None:
        """A question; others are longer names for the same thing, for when
        reqkb needs more than the short one."""
        questions.append((kind, name, title, others))

    def ask(question: tuple) -> dict | None:
        kind, name, title, others = question
        item = {"kind": kind, "name": name, "title": title}
        for command in ("impact", "chain"):
            for what in (name, *others):
                if (text := reqkb(repo, command, what)) is not None:
                    item[command] = {"what": what, "text": text}
                    break
        return item if "impact" in item or "chain" in item else None

    for subject in reversed(git(repo, "log", "--format=%s").splitlines()):
        if match := re.match(rf"({ID}): (.*?)(?: \(v[\d.]+\))?$", subject):
            add("requirement", match[1].upper(), match[2])
    for route in chain["routes"]:
        name = f"{route['method']} {route['url']}"
        if route["kind"] == "command":
            add("command", name.removeprefix("命令 "))
        else:
            add("entry", name)
    for name in chain["tables"]:
        add("table", name, "", f"table:{name}")
    for path in git(repo, "ls-files", "*.py").splitlines():
        add("file", path)
    names = [step["name"] for step in chain["steps"]]
    for step in chain["steps"]:
        name = step["name"]
        full = f"{step['path']}:{name}"
        # A name used twice, or also the name of a table, needs its file.
        clear = names.count(name) == 1 and name not in chain["tables"]
        add("code", name if clear else full, step["path"], full)

    with ThreadPoolExecutor(os.cpu_count()) as pool:
        items = [item for item in pool.map(ask, questions) if item]

    OUT.mkdir(exist_ok=True)
    data = {"commit": COMMIT, "made_with": git(ROOT, "rev-parse", "--short=7", "HEAD").strip(),
            "overview": reqkb(repo, "chain"), "items": items}
    (OUT / "answers.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    reqkb(repo, "trace", "--out", str(OUT / "map.html"), "--chain", str(OUT / "chain.html"))
    (OUT / "LICENSE-microblog.txt").write_text(
        (repo / "LICENSE").read_text(encoding="utf-8"), encoding="utf-8")
    print(f"{len(items)} 个问题，写到 {OUT}")


if __name__ == "__main__":
    main()
