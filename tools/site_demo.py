"""Answers for the site's online demo (site/demo/), from real projects.

The demo has no server: every question it can answer is asked here once and
the output of reqkb is stored word for word. Run again after a change to what
reqkb prints, and commit the result:

    python tools/site_demo.py <directory for the checkouts> [project ...]

The projects are listed in site/demo/projects.json. Each takes about a minute.
Run on a Python as new as the projects need: linkding is written for 3.14.
reqkb reads a project once; all questions are then asked of that one reading,
with the functions behind ``reqkb impact`` and ``reqkb chain``.
"""

import json
import os
import re
import subprocess
import sys
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "site" / "demo"
ENV = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONHASHSEED": "0"}
sys.path.insert(0, str(ROOT))

from reqkb import byname, chain, impact  # noqa: E402


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout


def ask_project(project: dict, repo: Path) -> None:
    def reqkb(*args: str) -> str:
        done = subprocess.run([sys.executable, "-m", "reqkb", *args, "--id", project["pattern"]],
                              cwd=repo, env=ENV, capture_output=True, text=True)
        if done.returncode not in (0, 2):
            raise SystemExit(done.stderr)
        return done.stdout.rstrip()

    if not (repo / ".git").exists():
        subprocess.run(["git", "clone", "-q", project["url"], str(repo)], check=True)
    git(repo, "checkout", "-q", project["commit"])
    out = OUT / project["id"]
    out.mkdir(parents=True, exist_ok=True)

    chains = json.loads(reqkb("chain", "--json"))
    reqkb("impact", "README.md")  # leaves what it read beside the index
    trace = json.loads((repo / ".reqkb" / "atoms.trace.json").read_text(encoding="utf-8"))["trace"]
    if unread := [p for p, f in trace["files"].items() if f["unread"] and p.endswith(".py")]:
        raise SystemExit(f"这个版本的 Python 读不了 {'、'.join(unread)}，换新一点的版本再跑。")
    by_name = partial(byname.places, str(repo), trace["commit"])

    def ask_impact(what: str) -> str | None:
        answer = impact.look_up(trace, what, by_name)
        return None if answer["kind"] == "unclear" else impact.render(answer).rstrip()

    def ask_chain(what: str) -> str | None:
        answer = chain.look_up(chains, what)
        return None if answer["kind"] == "none" else chain.render(chains, answer).rstrip()

    items = []

    def add(kind: str, name: str, title: str = "", *others: str) -> None:
        """A question; others are longer names for the same thing, for when
        reqkb needs more than the short one."""
        item = {"kind": kind, "name": name, "title": title}
        for command, ask in (("impact", ask_impact), ("chain", ask_chain)):
            for what in (name, *others):
                if (text := ask(what)) is not None:
                    item[command] = {"what": what, "text": text}
                    break
        if "impact" in item or "chain" in item:
            items.append(item)

    if "subject" in project:
        for subject in reversed(git(repo, "log", "--format=%s").splitlines()):
            if match := re.match(project["subject"], subject):
                add("requirement", match[1].upper(), match[2])
    else:  # those that changed the code of the chains, the newest first
        for requirement in chains["requirements"].values():
            add("requirement", requirement["name"], requirement["title"])
    listed = set()
    for route in chains["routes"]:
        name = f"{route['method']} {route['url']}"
        if name in listed:  # one address of two views is one question
            continue
        listed.add(name)
        if route["kind"] == "command":
            add("command", name.removeprefix("命令 "))
        else:
            add("entry", name)
    for name in chains["tables"]:
        add("table", name, "", f"table:{name}")
    for path in git(repo, "ls-files", "*.py").splitlines():
        if "subject" in project or not re.search(r"(^|/)(tests?|migrations)/", path):
            add("file", path)
    names = [step["name"] for step in chains["steps"]]
    for step in chains["steps"]:
        name = step["name"]
        full = f"{step['path']}:{name}"
        # A name used twice, or also the name of a table, needs its file.
        clear = names.count(name) == 1 and name not in chains["tables"]
        add("code", name if clear else full, step["path"], full)

    data = {"commit": project["commit"],
            "made_with": git(ROOT, "rev-parse", "--short=7", "HEAD").strip(),
            "overview": reqkb("chain"), "items": items}
    (out / "answers.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    if project.get("map"):
        # outline.json says in plain words what each requirement is for.
        reqkb("trace", "--map", str(out / "outline.json"),
              "--out", str(out / "map.html"), "--chain", str(out / "chain.html"))
    else:
        reqkb("chain", "--out", str(out / "chain.html"))
    (out / "LICENSE.txt").write_text(
        next(repo.glob("LICENSE*")).read_text(encoding="utf-8"), encoding="utf-8")
    print(f"{project['name']}：{len(items)} 个问题，写到 {out}")


def main() -> None:
    folder = Path(sys.argv[1]).resolve()
    for project in json.loads((OUT / "projects.json").read_text(encoding="utf-8")):
        if not sys.argv[2:] or project["id"] in sys.argv[2:]:
            ask_project(project, folder / project["id"])


if __name__ == "__main__":
    if os.environ.get("PYTHONHASHSEED") != "0":  # the order of some lists depends on it
        os.execve(sys.executable, [sys.executable, *sys.argv], ENV)
    main()
