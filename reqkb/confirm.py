"""Questions about a drafted ontology for people who do not read code
(docs/ontology.md): a page they fill in, and their answers written back.

Only what a person of the business can know is asked: what a thing is
called, what its states mean, what belongs to what, and which questions
the result must answer. How it is stored (units, keys) stays in review.md.
The page works offline and sends nothing. confirm.json holds what it
asks; an AI may put plain words there, which stay suggestions until a
person has agreed.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re

from .atoms import SnapshotError
from .chain import _snake
from .ddl import INTEGER, NUMBER

QUESTIONS, PAGE_FILE, REVIEW = "confirm.json", "业务确认页.html", "review.md"
MODEL, MAPPINGS, ALIASES, PROBES = "model.json", "mappings.json", "aliases.json", "probes.json"
FORMAT = "reqkb-confirm/1"
OPEN = "待确认"
JOINED, GUESSED = "joined", "guess"
YES, NO = "yes", "no"
_CORE = "core:"
_TEMPLATE = os.path.join(os.path.dirname(__file__), "confirm.html")
_MOST_OBJECTS, _MOST_STATES, _MOST_VALUES, _MOST_LINKS = 20, 2, 12, 3
_LONGEST = 2000
# Tables with such a word in the name are seldom something people talk about.
_TECHNICAL = {
    "attempt", "audit", "cache", "checkpoint", "config", "credential", "cursor", "embedding", "event", "fingerprint",
    "idempotency", "index", "job", "key", "lease", "lock", "log", "migration", "nonce", "outbox", "queue", "revision",
    "run", "schema", "secret", "session", "setting", "snapshot", "sync", "token", "trace", "webhook"}
_HOW = ("给业务确认页用的问题。name、about、say 和 values 里的空白可以由 AI 用大白话填上建议，页面会请业务人员确认；"
        "没有依据就留空。ask 为 false 的对象不问。改完运行 reqkb confirm <这个目录> 重新生成页面。")


def joined_note(name: str) -> str:
    return f"关系 {name} 是从联表查询看出来的，{OPEN}。"


# --- the questions --------------------------------------------------------------------

def questions(found: dict) -> dict:
    """What to ask about a draft (draft.py), the likeliest objects first."""
    kept = {one["type"] for one in found["entities"]}
    entities = sorted(found["entities"], key=lambda one: (not one["known"], _technical(one)))
    objects, asked = [], 0
    for one in entities:
        ask = asked < _MOST_OBJECTS and (one["known"] or not _technical(one))
        asked += ask
        core = one["type"].startswith(_CORE)  # its states and relations are the core's
        states = [] if core else [
            {"field": a["name"], "say": "", "values": dict.fromkeys(a["enum"], "")}
            for a in one["attributes"] if a["enum"] and not a["meanings"] and len(a["enum"]) <= _MOST_VALUES]
        links = [] if core else [
            *({"name": r["name"], "to": r["to"], "say": "", "why": JOINED, "column": r["column"], "type": r["type"]}
              for r in one["relations"] if r["to"] in kept and r["why"] == JOINED),
            *({"name": g["name"], "to": g["to"], "say": "", "why": GUESSED, "column": g["column"], "type": g["type"]}
              for g in one["guesses"] if g["to"] in kept)]
        objects.append({"type": one["type"], "ask": bool(ask), "name": one["label"], "about": "",
                        "states": states[:_MOST_STATES], "links": links[:_MOST_LINKS]})
    made = hashlib.sha256(f"{found['namespace']}\n{found['commit']}\n{sorted(kept)}".encode()).hexdigest()[:12]
    return {"format": FORMAT, "id": made, "title": found["repo"].rstrip("/").rpartition("/")[2], "notes": _HOW,
            "objects": objects}


def _technical(one: dict) -> bool:
    words = {w.removesuffix("s") for w in _snake(one["table"].rpartition(".")[2]).split("_")}
    return bool(words & _TECHNICAL)


def english(type_: str) -> str:
    return _snake(type_.rpartition(":")[2]).replace("_", " ").strip()


def page(asked: dict) -> str:
    """The page, as one file that needs nothing else."""
    shown = {one["type"] for one in asked["objects"] if one["ask"]}
    objects = [one | {"english": english(one["type"]), "links": [
                   link | {"english": english(link["name"])} for link in one["links"] if link["to"] in shown]}
               for one in asked["objects"] if one["ask"]]
    names = {one["type"]: one["name"] or english(one["type"]) for one in asked["objects"]}
    data = {key: asked[key] for key in ("format", "id", "title")} | {"objects": objects, "names": names}
    with open(_TEMPLATE, encoding="utf-8") as fh:
        template = fh.read()
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return template.replace("/*DATA*/null", text, 1)


def in_english(asked: dict) -> int:
    """How many of the objects asked about have no name in plain words."""
    return sum(one["ask"] and not one["name"] for one in asked["objects"])


def read_questions(text: str, documents: dict[str, dict]) -> dict:
    """confirm.json, checked, without objects that have since been removed."""
    try:
        asked = json.loads(text)
    except ValueError as exc:
        raise SnapshotError(f"读不了 {QUESTIONS}：{exc}") from exc
    if not isinstance(asked, dict) or asked.get("format") != FORMAT:
        raise SnapshotError(f"{QUESTIONS} 不是这个版本的 reqkb 写的，请重新生成初稿。")
    try:
        objects = [{"type": _str(one["type"]), "ask": one["ask"] is True, "name": _str(one["name"]),
                    "about": _str(one["about"]),
                    "states": [{"field": _str(s["field"]), "say": _str(s["say"]),
                                "values": {_str(k): _str(v) for k, v in s["values"].items()}} for s in one["states"]],
                    "links": [{key: _str(link[key]) for key in ("name", "to", "say", "why", "column", "type")}
                              for link in one["links"]]} for one in asked["objects"]]
        head = {key: _str(asked[key]) for key in ("format", "id", "title")}
    except (KeyError, TypeError, AttributeError) as exc:
        raise SnapshotError(f"{QUESTIONS} 的格式不对（{exc}）。只改里面的文字，不要改字段名。") from exc
    there = documents[MAPPINGS]["mappings"]
    objects = [one | {"links": [link for link in one["links"] if link["to"] in there]}
               for one in objects if one["type"] in there]
    return head | {"objects": objects}


def _str(value) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{value!r} 应该是文字")
    return value


def read_documents(read) -> dict[str, dict]:
    """The files that answers change. ``read`` gives the text of one."""
    found = {}
    for name, key, kind in ((MODEL, "entities", dict), (MAPPINGS, "mappings", dict), (ALIASES, "aliases", dict),
                            (PROBES, "probes", list)):
        try:
            document = json.loads(read(name))
        except ValueError as exc:
            raise SnapshotError(f"读不了 {name}：{exc}") from exc
        if not isinstance(document, dict) or not isinstance(document.get(key), kind) or kind is dict and key != "aliases" \
                and not all(isinstance(one, dict) for one in document[key].values()):
            raise SnapshotError(f"读不了 {name}：里面的 {key} 格式不对。")
        found[name] = document
    return found


# --- the answers ----------------------------------------------------------------------

def read_answers(text: str) -> dict:
    """What the page gives, which is a summary to read and then JSON. It
    may have come through a chat, with other text around it."""
    decoder = json.JSONDecoder()
    for start in re.finditer(r"\{", text):
        try:
            found, _ = decoder.raw_decode(text, start.start())
        except ValueError:
            continue
        if isinstance(found, dict) and found.get("format") == FORMAT:
            return found
    raise SnapshotError("没有在里面找到业务确认页的答案。要从“答案开始”一直到最后，完整地复制。")


def _clean(value) -> str:
    """Text of a person on one line; "" for anything else."""
    if not isinstance(value, str):
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())[:_LONGEST]


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _key(text: str) -> str:
    return " ".join(text.split()).casefold()


def apply(documents: dict[str, dict], asked: dict, answers: dict) -> tuple[dict[str, dict], dict[str, list[str]]]:
    """The documents with the answers in them, and what to tell. Only
    what was asked is taken, and what was not answered stays as it is."""
    if answers.get("id") != asked["id"]:
        raise SnapshotError("这份答案不是给这份初稿的。请找到当时发出去的那份初稿目录再写入。")
    documents = copy.deepcopy(documents)
    told: dict[str, list[str]] = {"done": [], "open": [], "problems": []}
    given = _dict(answers.get("answers"))
    objects = {one["type"]: one for one in asked["objects"]}
    told["problems"] += [f"答案里的 {_clean(type_)} 已经不在初稿里，没有写入。" for type_ in given if type_ not in objects]
    said = {type_: answer for type_ in objects if (answer := _dict(given.get(type_)))}
    for type_ in [t for t, answer in said.items() if answer.get("use") == NO]:
        _remove(documents, type_, told)
    for type_, answer in said.items():
        if answer.get("use") != NO:
            _one(documents, objects[type_], answer, told)
    _probes(documents[PROBES], answers.get("probes"), told)
    if missing := _clean(answers.get("missing")):
        told["open"].append(f"业务上还有、但初稿里没有的：{missing}")
    return documents, told


def _title(documents: dict, type_: str) -> str:
    label = documents[MAPPINGS]["mappings"].get(type_, {}).get("label")
    return f"{label}（{type_}）" if label else type_


def _targets(value) -> list:
    return value if isinstance(value, list) else [value]


def _remove(documents: dict, type_: str, told: dict) -> None:
    entities, mappings = documents[MODEL]["entities"], documents[MAPPINGS]["mappings"]
    title = _title(documents, type_)
    if type_ not in mappings:
        return
    if users := [name for name, spec in entities.items() if spec.get("extends") == type_]:
        told["problems"].append(f"{title} 答的是用不到，但 {'、'.join(users)} 扩展了它，没有删。")
        return
    if any(_dict(_dict(probe).get("query")).get("entity") == type_ for probe in documents[PROBES]["probes"]):
        told["problems"].append(f"{title} 答的是用不到，但有验收问题在查它，没有删。")
        return
    entities.pop(type_, None)
    del mappings[type_]
    aliases = documents[ALIASES]["aliases"]
    for alias in [a for a, to in aliases.items() if to == type_]:
        del aliases[alias]
    lost = []
    for name, spec in entities.items():
        relations = _dict(spec.get("relations"))
        for relation, to in list(relations.items()):
            if type_ not in _targets(to):
                continue
            if rest := [t for t in _targets(to) if t != type_]:
                relations[relation] = rest
                continue
            _drop_relation(spec, mappings.get(name, {}), relation)
            lost.append(f"{name}.{relation}")
    told["done"].append(f"{title}：用不到，已删掉" + (f"，指向它的关系 {'、'.join(lost)} 也删了" if lost else ""))


def _drop_relation(spec: dict, mapping: dict, name: str) -> None:
    _pop(spec, "relations", name)
    _pop(mapping, "fields", name)
    _drop_note(spec, name)


def _pop(owner: dict, key: str, name: str) -> None:
    if isinstance(owner.get(key), dict):
        owner[key].pop(name, None)
        if not owner[key]:
            del owner[key]


def _drop_note(spec: dict, relation: str) -> None:
    if isinstance(spec.get("notes"), str):
        spec["notes"] = "\n".join(line for line in spec["notes"].split("\n") if line != joined_note(relation))
        if not spec["notes"]:
            del spec["notes"]


def _one(documents: dict, one: dict, answer: dict, told: dict) -> None:
    type_ = one["type"]
    spec, mapping = documents[MODEL]["entities"].get(type_), documents[MAPPINGS]["mappings"][type_]
    if answer.get("use") != YES:
        told["open"].append(f"{_title(documents, type_)}：是不是业务上会用到的，答的是不知道")
        return
    if name := _clean(answer.get("name")):
        same = [t for t, m in documents[MAPPINGS]["mappings"].items()
                if t != type_ and _key(str(m.get("label") or "")) == _key(name)]
        same += [str(to) for alias, to in documents[ALIASES]["aliases"].items()
                 if _key(alias) == _key(name) and to != type_ and to not in same]
        if same:
            told["problems"].append(f"{type_} 和 {'、'.join(same)} 都叫“{name}”，{type_} 的没有写，要问清楚怎么区分。")
        else:
            before = mapping.get("label")
            mapping["label"] = name
            told["done"].append(f"{type_}：叫“{name}”" + (f"（原来写的是“{before}”）" if before and before != name else ""))
    else:
        told["open"].append(f"{_title(documents, type_)}：平时叫什么")
    for alias in dict.fromkeys(filter(None, map(_clean, re.split(r"[、,，;；\n]", str(answer.get("also") or ""))))):
        _alias(documents, type_, alias, told)
    if spec is None:  # a concept of the core: nothing else of it is ours
        if note := _clean(answer.get("note")):
            told["open"].append(f"{_title(documents, type_)}：业务人员补充：{note}")
        return
    title = _title(documents, type_)
    for state in one["states"]:
        _meanings(spec, state, _dict(_dict(answer.get("states")).get(state["field"])), title, told)
    for link in one["links"]:
        _link(spec, mapping, link, _dict(answer.get("links")).get(link["name"]),
              documents[MAPPINGS]["mappings"], title, told)
    if note := _clean(answer.get("note")):
        line = f"业务人员补充：{note}"
        lines = [*filter(None, str(spec.get("notes") or "").split("\n"))]
        if line not in lines:
            spec["notes"] = "\n".join([*lines, line])
        told["done"].append(f"{title}：补充说明“{note}”")


def _alias(documents: dict, type_: str, alias: str, told: dict) -> None:
    aliases, mappings = documents[ALIASES]["aliases"], documents[MAPPINGS]["mappings"]
    if _key(alias) in {_key(type_), _key(str(mappings[type_].get("label") or ""))}:
        return
    if any(isinstance(to, str) and to.lower().startswith("urn") for to in aliases.values()):
        told["problems"].append(f"{type_} 的别的叫法“{alias}”没有写：{ALIASES} 里用的是编号，不能混写名称。")
        return
    others = [str(to) for a, to in aliases.items() if _key(a) == _key(alias) and to != type_]
    others += [t for t, m in mappings.items() if t != type_ and _key(str(m.get("label") or "")) == _key(alias)]
    if others:
        told["problems"].append(f"“{alias}”既指 {type_}，又指 {'、'.join(others)}，没有写，要问清楚。")
    elif not any(_key(a) == _key(alias) for a in aliases):
        aliases[alias] = type_
        told["done"].append(f"{type_}：也叫“{alias}”")


def _meanings(spec: dict, state: dict, answer: dict, title: str, told: dict) -> None:
    attribute = _dict(_dict(spec.get("attributes")).get(state["field"]))
    values = [v for v in state["values"] if v in (attribute.get("enum") or [])]
    said = {value: text for value in values if (text := _clean(answer.get(value)))}
    if said:
        attribute["meanings"] = _dict(attribute.get("meanings")) | said
        told["done"].append(f"{title}的 {state['field']}：" + "，".join(f"{v} 是“{text}”" for v, text in said.items()))
    if rest := [v for v in values if v not in said and v not in _dict(attribute.get("meanings"))]:
        told["open"].append(f"{title}的 {state['field']}：{'、'.join(rest)} 是什么意思")


def _link(spec: dict, mapping: dict, link: dict, answer, kept: dict, title: str, told: dict) -> None:
    name, to, column = link["name"], link["to"], link["column"]
    relations, attributes = _dict(spec.get("relations")), _dict(spec.get("attributes"))
    there = name in relations if link["why"] == JOINED else column in attributes
    if not there or to not in kept:  # settled in the meantime, or no longer there
        return
    if answer not in (YES, NO):
        told["open"].append(f"{title}的 {name} 是不是指向 {to}")
    elif link["why"] == JOINED:
        if answer == YES:
            _drop_note(spec, name)
            told["done"].append(f"{title}的 {name} 指向 {to}：对")
            return
        _drop_relation(spec, mapping, name)
        attribute = {"type": link["type"]} | ({"unit": "none"} if link["type"] in (INTEGER, NUMBER) else {})
        spec.setdefault("attributes", {}).setdefault(column, attribute)
        told["done"].append(f"{title}的 {name} 指向 {to}：不对，已改回普通属性 {column}")
    elif answer == YES:
        if name in relations or name in attributes and name != column:
            told["problems"].append(f"{title}的 {name} 已经有了，{column} 指向 {to} 没有写。")
            return
        _pop(spec, "attributes", column)
        spec.setdefault("relations", {})[name] = to
        if name != column:
            mapping.setdefault("fields", {})[name] = column
        told["done"].append(f"{title}的 {name} 指向 {to}：对，已加上这条关系")
    else:
        told["done"].append(f"{title}的 {column} 不指向 {to}")


def _probes(document: dict, answers, told: dict) -> None:
    probes = document["probes"]
    for one in map(_dict, answers if isinstance(answers, list) else []):
        question, expect, where = (_clean(one.get(key)) for key in ("question", "expect", "where"))
        if not question:
            continue
        # One that was asked before without an answer can still get one.
        settled = [text for p in map(_dict, probes) if p.get("question") == question
                   and not (text := str(p.get("expect") or "")).startswith(OPEN)]
        if settled:
            if expect and settled[0].partition("（在这里核对：")[0] != expect:
                told["problems"].append(f"验收问题“{question}”已经有答案“{settled[0]}”，这次答的是“{expect}”，没有改。")
            continue
        probes[:] = [p for p in probes if _dict(p).get("question") != question]
        probes.append({"question": question, "expect": (expect or OPEN) + (f"（在这里核对：{where}）" if where else "")})
        told["done"].append(f"验收问题：{question}")
        if not expect:
            told["open"].append(f"验收问题“{question}”的正确答案")
    if any(not str(_dict(p).get("question")).startswith(OPEN) for p in probes):
        probes[:] = [p for p in probes if not str(_dict(p).get("question")).startswith(OPEN)]


def report(told: dict, answers: dict) -> str:
    """A section for review.md."""
    who = "，".join(filter(None, (_clean(answers.get("by")), _clean(answers.get("on")))))
    lines = ["", "## 业务人员的回答" + (f"（{who}）" if who else "")]
    for key, head in (("done", "已经写进本体的："), ("problems", "没有写进去、要处理的："), ("open", f"仍然{OPEN}的：")):
        if told[key]:
            lines += ["", head, "", *(f"- {line}" for line in told[key])]
    return "\n".join(lines) + "\n"
