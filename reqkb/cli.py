"""Command line: build a requirement's knowledge page, ask the KB,
or run the blind-test evaluation.

Usage:
    python -m reqkb build --repo <path-or-URL> --req examples/click-req-3896.md
    python -m reqkb ask --kb kb --q "CliRunner.invoke 怎么传 context 设置？"
    python -m reqkb eval --repo <pre-PR checkout> --req <req doc>
                         --expected <comma-separated real files>
                         --core <core file> --min-recall <n>
    python -m reqkb harvest --kb kb --req click-req-3896
                            --changed-files src/click/testing.py,... --pr "#3896"
    python -m reqkb snapshot --repo <path-or-URL> --commit HEAD
    python -m reqkb atoms --q CliRunner.invoke
    python -m reqkb find --q "invoke a command with context settings"
    python -m reqkb evidence --q CliRunner.invoke --budget 4000
    python -m reqkb trace --repo <path-or-URL> --out trace.html
    python -m reqkb impact src/click/testing.py
    python -m reqkb flow "POST /posts" --out flow.md
    python -m reqkb explain "POST /posts" --out material.md
    python -m reqkb explain --check posts.md
    python -m reqkb ontology --out ontology-draft
    python -m reqkb confirm ontology-draft --answers answers.txt
    python -m reqkb export --system shop --release 2027.1 --commit <sha> --out facts.jsonl
    python -m reqkb results --report junit.xml --commit <sha> --runtime "Python 3.13"
    python -m reqkb pending --kb kb
    python -m reqkb review --q CliRunner.invoke --verdict confirmed --by <name>
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from functools import partial
from urllib.parse import quote

from . import __version__, byname, capabilities, chain, confirm, draft, explain, facts, flow, impact, ontology, \
    pending, schema
from .atoms import KINDS, Snapshot, SnapshotError, _lines, build_snapshot, one_at_a_time
from .coverage import percent
from .evidence import DEFAULT_BUDGET, MAX_DEPTH, OUTCOME_NAMES, choose, gather, render
from .harvest import carry_harvest, changed_files_from_git, harvest
from .history import is_cut_short, read_history
from .parse import decode_text, parse_repo
from .qa import ask
from .records import readers
from .render import (
    manifest_shared_map,
    refresh_manifest_shared,
    render_manifest,
    render_page,
    update_index,
)
from .releases import Store
from .results import OUTCOMES, import_results
from .retrieve import LEVELS, build_context, extract_seed_identifiers, tokenize
from .entries import KINDS
from .topic import title_of
from .trace import DEFAULT_PATTERN, is_shallow, mark_chains, render_html, trace
from .treesitter import EXTENSIONS, OptionalLanguageError
from .verify import VERDICTS, Reviews, record


def _load_req(path: str) -> tuple[str, str]:
    with open(path, "rb") as fh:
        text, decoded = decode_text(fh.read())
    if not decoded:
        raise SystemExit(f"无法识别需求文件的编码：{path}。请另存为 UTF-8 后重试。")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    req_id = os.path.splitext(os.path.basename(path))[0]
    return req_id, text


_SKIP_REASONS = {
    "oversized": "超大文件",
    "binary": "二进制文件",
    "temp": "临时/锁文件",
    "duplicate": "内容重复",
}


def _some_names(paths: list[str]) -> str:
    return "、".join(sorted(paths)[:5]) + (" 等" if len(paths) > 5 else "")


def _parse_cli_repo(root: str, languages: list[str]):
    skipped: dict[str, int] = {}
    skipped_files: dict[str, int] = {}
    skipped_dirs: dict[str, int] = {}
    files = parse_repo(root, languages=languages, skipped_languages=skipped,
                       skipped=skipped_files, skipped_dirs=skipped_dirs)
    if skipped:
        entries = ", ".join(
            f"{name}: {skipped[name]} 个 ({'/'.join(EXTENSIONS[name])})"
            for name in sorted(skipped)
        )
        flags = " ".join(f"--language {name}" for name in sorted(skipped))
        print(f"提示：已跳过未启用的代码文件（{entries}）。"
              "安装可选解析器：python -m pip install -r requirements-treesitter.txt。"
              f"重新运行时加上 {flags} 以索引这些文件。", file=sys.stderr)
    if skipped_files:
        entries = "、".join(
            f"{_SKIP_REASONS.get(reason, reason)} {skipped_files[reason]} 个"
            for reason in sorted(skipped_files)
        )
        print(f"提示：已跳过 {sum(skipped_files.values())} 个文件（{entries}），"
              "未纳入索引。", file=sys.stderr)
    if skipped_dirs:
        entries = "、".join(
            name if skipped_dirs[name] == 1 else f"{name}×{skipped_dirs[name]}"
            for name in sorted(skipped_dirs)
        )
        print(f"提示：已跳过缓存/构建/临时目录（{entries}），"
              "其中的文件未纳入索引。", file=sys.stderr)
    complex_files = [path for path, info in files.items() if info.too_complex]
    if complex_files:
        print(f"提示：{len(complex_files)} 个 Python 文件的表达式嵌套过深"
              f"（{_some_names(complex_files)}），"
              "只按文本索引，不含函数和调用关系。", file=sys.stderr)
    undecodable = [path for path, info in files.items() if info.undecodable]
    if undecodable:
        print(f"提示：{len(undecodable)} 个文件无法识别编码（{_some_names(undecodable)}），"
              "部分文字可能是乱码。请另存为 UTF-8 后重新建库。", file=sys.stderr)
    return files


def _repo_local_path(repo: str, *, history: bool = False) -> tuple[str, str | None]:
    """Return (local path, temp dir to clean up or None).

    A URL is cloned at its tip only. ``history`` fetches every commit,
    branch and tag instead, without a working tree.
    """
    if os.path.isdir(repo):
        return repo, None
    tmp = tempfile.mkdtemp(prefix="reqkb-repo-")
    subprocess.run(
        ["git", "clone", *(["--bare"] if history else ["--depth", "1"]), repo, tmp],
        check=True, capture_output=True, text=True,
    )
    return tmp, tmp


def _git_head(path: str) -> str:
    try:
        out = subprocess.run(
            ["git", "-C", path, "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True,
        )
        return out.stdout.strip()
    except Exception:
        return "main"


def _github_url(repo: str) -> str:
    if repo.startswith("http"):
        return repo[:-4] if repo.endswith(".git") else repo
    try:
        out = subprocess.run(
            ["git", "-C", repo, "config", "--get", "remote.origin.url"],
            capture_output=True, text=True, check=True,
        )
        url = out.stdout.strip()
        if url.startswith("git@"):
            url = "https://github.com/" + url.split(":", 1)[1]
        return url[:-4] if url.endswith(".git") else url
    except Exception:
        return ""


def _load_messages(path: str | None, req_text: str) -> list[dict]:
    if not path:
        return []
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    keywords = set(tokenize(req_text)) | set(extract_seed_identifiers(req_text))
    kept = []
    for msg in raw if isinstance(raw, list) else raw.get("messages", []):
        text = msg.get("text", "")
        if keywords & set(tokenize(text)):
            kept.append(msg)
    return kept[:5]


def cmd_build(args) -> int:
    req_id, req_text = _load_req(args.req)
    repo_path, tmp = _repo_local_path(args.repo)
    try:
        budget = args.budget if args.budget is not None else LEVELS[args.level]["budget"]
        files = _parse_cli_repo(repo_path, args.language)
        history = None if args.no_history else read_history(repo_path, set(files))
        ctx = build_context(files, req_id, req_text, budget_tokens=budget, level=args.level, history=history)
        print(f"需求 {req_id}：种子 {ctx.seeds}，分级 {args.level}")
        print(f"仓库共 {len(files)} 个文件；最小上下文 {len(ctx.files)} 个文件，"
              f"约 {ctx.total_tokens} tokens（预算 {budget}）")
        if history is not None and not history.changes and args.level != "vibe" \
                and title_of(req_id, req_text) and is_cut_short(repo_path):
            print("提示：没有读到以前的提交，按提交说明找文件这一步跳过了。"
                  "给 URL 时只下载最新提交；浅克隆可以先运行 git fetch --unshallow。", file=sys.stderr)
        for entry in ctx.files:
            how = ("标题" if entry["path"] in ctx.by_title else
                   "历史" if entry["path"] in ctx.by_history else f"{entry['hop']}跳")
            print(f"  [{how}] {entry['path']} "
                  f"score={entry['score']} tokens={entry['tokens']}")
        if ctx.coverage and ctx.coverage.share is not None:
            gaps = "、".join(gap.term for gap in ctx.coverage.gaps)
            more = " 等" if ctx.coverage.total > len(ctx.coverage.gaps) else ""
            print(f"需求词覆盖率 {percent(ctx.coverage.share)}"
                  + (f"，没覆盖 {ctx.coverage.total} 个：{gaps}{more}" if gaps else ""))
        if not args.yes and sys.stdin.isatty():
            answer = input("确认把这份上下文入库沉淀？[y/N] ").strip().lower()
            if answer not in ("y", "yes"):
                print("已取消，未入库。")
                return 1
        repo_url = args.repo_url or _github_url(args.repo)
        ref = args.ref or _git_head(repo_path)
        messages = _load_messages(args.messages, req_text)
        page = render_page(ctx, repo_url, ref, args.req, messages)
        out_dir = os.path.join(args.kb, "requirements")
        os.makedirs(out_dir, exist_ok=True)
        out_path = os.path.join(out_dir, f"{req_id}.md")
        if os.path.exists(out_path):
            with open(out_path, encoding="utf-8") as fh:
                page = carry_harvest(fh.read(), page)
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write(page)
        index = update_index(args.kb, ctx)
        # Machine-readable companion to the page (issue #27): same
        # directory, same stem, .jsonl. source_sha is the source
        # repo's actual HEAD (not the link ref); empty when the
        # source is not a git checkout.
        head = _git_head(repo_path)
        source_sha = head if re.fullmatch(r"[0-9a-f]{40}", head) else ""
        manifest = render_manifest(
            ctx,
            source_sha=source_sha,
            shared_map=manifest_shared_map(index, req_id),
            generated_at=datetime.now(timezone.utc).isoformat(
                timespec="seconds"),
        )
        manifest_path = os.path.join(out_dir, f"{req_id}.jsonl")
        with open(manifest_path, "w", encoding="utf-8") as fh:
            fh.write(manifest)
        refresh_manifest_shared(args.kb, index, req_id)
        print(f"已沉淀：{out_path}（清单 {manifest_path}）")
        return 0
    finally:
        if tmp:
            subprocess.run(["rm", "-rf", tmp], check=False)


def cmd_ask(args) -> int:
    result = ask(args.kb, args.q)
    if not result["hits"]:
        print("知识库里没有相关片段，我不知道。")
        return 0
    for hit in result["hits"]:
        print(f"[{hit['score']}] {hit['page']} §{hit['heading']}")
        print(f"    {hit['excerpt'][:200]}")
    print()
    print("---- 拼好的提示词（可直接贴给大模型）----")
    print(result["prompt"])
    return 0


def cmd_eval(args) -> int:
    req_id, req_text = _load_req(args.req)
    budget = args.budget if args.budget is not None else LEVELS[args.level]["budget"]
    files = _parse_cli_repo(args.repo, args.language)
    ctx = build_context(files, req_id, req_text, budget_tokens=budget, level=args.level,
                        history=None if args.no_history else read_history(args.repo, set(files)))
    expected = [p.strip() for p in args.expected.split(",") if p.strip()]
    got = ctx.file_paths()
    recalled = [p for p in expected if p in got]
    print(f"需求 {req_id}：输出 {len(got)} 个文件（上限 10），"
          f"约 {ctx.total_tokens} tokens，分级 {args.level}")
    print(f"真实改动文件 {len(expected)} 个，命中 {len(recalled)} 个：{recalled}")
    if got:
        print(f"精度：输出的 {len(got)} 个文件里有 {len(recalled)} 个真的被改"
              f"（{len(recalled) / len(got):.0%}）")
    print(f"漏掉：{[p for p in expected if p not in got]}")
    print(f"输出清单：{got}")
    ok = (args.core in got
          and len(recalled) >= args.min_recall
          and len(got) <= 10
          and ctx.total_tokens <= budget)
    print("验收：" + ("通过" if ok else "未通过"))
    return 0 if ok else 1


def cmd_harvest(args) -> int:
    if args.repo and args.base and args.head:
        changed = changed_files_from_git(args.repo, args.base, args.head)
    elif args.changed_files:
        changed = [p.strip() for p in args.changed_files.split(",") if p.strip()]
    else:
        print("harvest 需要 --changed-files，或 --repo + --base + --head。")
        return 1
    if not changed:
        print("没有改动文件，什么都没记。")
        return 1
    result = harvest(args.kb, args.req, changed, pr_ref=args.pr)
    print(f"需求 {args.req}：真实改动 {len(changed)} 个文件，"
          f"命中 {len(result['hits'])} 个，召回 {result['recall']}")
    print(f"命中：{result['hits']}")
    print(f"漏掉：{result['misses']}")
    print(f"多余：{result['extras']}")
    print(f"已记入 kb/requirements/{args.req}.md 的“回流记录”。")
    return 0


MAP_NAME = "reqkb.json"
_ATOM_DB = os.path.join(".reqkb", "atoms.sqlite")
_FILE_REASONS = {
    **_SKIP_REASONS,
    "directory": "缓存/构建/临时目录",
    "symlink": "符号链接",
    "submodule": "子模块",
    "minified": "压缩版脚本",
    "file-type": "文件类型",
    "language-disabled": "语言未启用",
    "syntax-error": "语法错误",
    "partial-parse": "部分语法无法识别",
    "too-complex": "嵌套过深",
    "undecodable": "编码无法识别",
}
_FILE_STATUSES = {"ok": "成功", "error": "出错", "ignored": "忽略", "unsupported": "不支持"}
_KIND_NAMES = {"implementation": "实现", "document": "说明", "test": "验证",
               "interface": "数据与接口"}
_VIA = {"call": "直接调用", "reference": "引用", "helper": "经辅助函数"}
_MAX_LINKS = 5  # shown per atom


def _print_coverage(snapshot: Snapshot) -> None:
    info, counts = snapshot.info, snapshot.file_counts()
    print(f"快照 {info['repo']}@{info['commit'][:12]}，范围 {info['root']}")
    print(f"文件：扫描 {counts['scanned']}，" + "，".join(
        f"{name} {counts[status]}" for status, name in _FILE_STATUSES.items()))
    for status, name in _FILE_STATUSES.items():
        entries = "、".join(f"{_FILE_REASONS[row['reason']]} {row['count']}"
                           for row in snapshot.reasons() if row["status"] == status)
        if entries:
            print(f"  {name}：{entries}")
    print("原子：" + "，".join(
        f"{_KIND_NAMES[kind]} {count}" for kind, count in snapshot.atom_counts().items()))
    for kind, note in info["partial_kinds"].items():
        print(f"  {_KIND_NAMES[kind]}：{note}")
    if frameworks := snapshot.other_frameworks():
        print("  可能有接口未收录的框架：" + "、".join(
            f"{name}（{count} 个文件）" for name, count in frameworks.items()))
    links = snapshot.link_counts()
    print(f"测试关联：{links['tests']} 个测试中 {links['linked']} 个找到了用到的定义，"
          f"共 {links['links']} 条")
    for report in snapshot.reports():
        print(f"测试结果：{report['name']}（{report['runtime'] or '运行时未知'}）"
              f"{_outcomes(report['outcomes'])}"
              + (f"，其中 {report['unmatched']} 个对不上快照里的测试"
                 if report["unmatched"] else ""))


def _outcomes(counts: dict[str, int]) -> str:
    return "，".join(f"{OUTCOME_NAMES[name]} {counts[name]}" for name in OUTCOMES if counts.get(name))


def _print_links(snapshot: Snapshot, atom: dict) -> None:
    links = snapshot.links(atom["id"])
    if not links:
        return
    is_test = atom["kind"] == "test"
    print(f"    {'用到' if is_test else '用到它的测试'}：{len(links)} 个")
    for link in links[:_MAX_LINKS]:
        doubt = f"，{link['candidates']} 个同名定义之一" if link["candidates"] > 1 else ""
        print(f"      {link['target' if is_test else 'test']}"
              f"（第 {link['line']} 行，{_VIA[link['via']]}{doubt}）")
    if len(links) > _MAX_LINKS:
        print(f"      另有 {len(links) - _MAX_LINKS} 个")


def _print_results(snapshot: Snapshot, atom: dict) -> None:
    grouped: dict[tuple, list[dict]] = {}
    for result in snapshot.results(atom["id"]):
        grouped.setdefault((result["report"], result["runtime"]), []).append(result)
    for (report, runtime), results in grouped.items():
        counts = Counter(result["outcome"] for result in results)
        print(f"    结果：{_outcomes(counts)}（{runtime or '运行时未知'}，{report}）")
        for result in results:
            if result["outcome"] in ("failed", "error"):
                print(f"      {result['name']}：{result['detail'] or OUTCOME_NAMES[result['outcome']]}")


def cmd_results(args) -> int:
    counts = import_results(args.db, args.report, commit=args.commit,
                            root=args.root, runtime=args.runtime)
    print(f"已导入：{_outcomes(counts)}，对应 {counts['tests']} 个测试")
    if counts["unmatched"]:
        print(f"  {counts['unmatched']} 个用例对不上快照里的测试；"
              "如果测试不是在仓库根目录运行的，请用 --root 给出目录")
    return 0


def _repo_name(args) -> str:
    # A remote URL can carry a login; keep it out of what is written.
    return re.sub(r"(?<=://)[^/@]*@", "", args.repo_url or _github_url(args.repo)) \
        or os.path.basename(os.path.abspath(args.repo))


def cmd_snapshot(args) -> int:
    repo_path, tmp = _repo_local_path(args.repo, history=args.commit != "HEAD")
    try:
        read = build_snapshot(repo_path, args.db, commit=args.commit,
                              languages=args.language, repo_name=_repo_name(args),
                              reuse=not args.full)
    finally:
        if tmp:
            subprocess.run(["rm", "-rf", tmp], check=False)
    with Snapshot(args.db) as snapshot:
        _print_coverage(snapshot)
        print(f"读取：解析 {read['read']} 个文件，沿用上次的结果 {read['reused']} 个")
        calls = snapshot.call_counts()
        print(f"调用：共 {calls['total']}，按名字对应到 1 个定义 {calls['one']}，"
              f"多个待确认 {calls['several']}，仓库内没有 {calls['none']}，"
              f"运行时才知道 {calls['dynamic']}")
        for entry in snapshot.files("error")[:10]:
            detail = f"，{entry['detail']}" if entry["detail"] else ""
            print(f"  出错：{entry['path']}（{_FILE_REASONS[entry['reason']]}{detail}）")
        if (rest := snapshot.file_counts()["error"] - 10) > 0:
            print(f"  另有 {rest} 个出错文件，见索引的 files 表")
    print(f"已写入：{args.db}")
    return 0


def _repo_root(repo: str) -> str:
    """The top of the checkout ``repo`` is in; a URL or bare
    repository as it is."""
    if not os.path.isdir(repo):
        return repo
    out = subprocess.run(["git", "-C", repo, "rev-parse", "--show-toplevel"],
                         capture_output=True, text=True, check=False)
    return out.stdout.strip() or repo


def _default_db(repo: str) -> str:
    """The index inside the project, kept out of its commits."""
    folder = os.path.join(repo, ".reqkb") if os.path.isdir(repo) else ".reqkb"
    os.makedirs(folder, exist_ok=True)
    ignore = os.path.join(folder, ".gitignore")
    if not os.path.exists(ignore):
        with open(ignore, "w", encoding="utf-8") as fh:
            fh.write("*\n")
    return os.path.join(folder, os.path.basename(_ATOM_DB))


def _load_map(path: str, repo: str, commit: str, *, released: bool = False) -> dict | None:
    """The map at ``path``, or else the one in the project: from its
    folder, edits not yet committed included, or without a working
    tree, or if that is not what was ``released``, from the commit."""
    committed = None
    if not path:
        path = os.path.join(repo, MAP_NAME)
        if released or not os.path.isfile(path):
            if not released and os.path.exists(os.path.join(repo, ".git")):
                return None
            shown = subprocess.run(["git", "-C", repo, "show", f"{commit}:{MAP_NAME}"],
                                   capture_output=True, check=False)
            if shown.returncode:
                return None
            committed = shown.stdout
    try:
        if committed is None:
            with open(path, "rb") as fh:
                committed = fh.read()
        outline = json.loads(committed)
    except (OSError, ValueError) as exc:
        raise SnapshotError(f"读不了图谱文件 {path}：{exc}") from exc
    if not isinstance(outline, dict) or not isinstance(outline.get("id", ""), str) \
            or not isinstance(outline.get("languages", []), list) \
            or not set(map(str, outline.get("languages", []))) <= EXTENSIONS.keys():
        raise SnapshotError(f"图谱文件 {path} 的格式不对。")
    return outline


def _load_ontology(folder: str, repo: str, commit: str, *, released: bool = False) -> dict | None:
    """The business objects in ``folder``, or else in the project, found
    there as its map is."""
    if folder and not os.path.isdir(folder):
        raise SnapshotError(f"没有业务对象目录 {folder}。")
    where = folder or os.path.join(repo, ontology.FOLDER)

    def read(name: str) -> bytes | None:
        if folder or (os.path.isdir(where) and not released):
            try:
                with open(os.path.join(where, name), "rb") as fh:
                    return fh.read()
            except FileNotFoundError:
                return None
            except OSError as exc:
                raise SnapshotError(f"读不了 {where}/{name}：{exc}") from exc
        if os.path.exists(os.path.join(repo, ".git")) and not released:
            return None
        return _committed(repo, commit, f"{ontology.FOLDER}/{name}")

    return ontology.load(read, folder or ontology.FOLDER, asked=bool(folder))


def _released_objects(folder: str | None, repo: str, commit: str) -> dict | None:
    """Those a release is to tell of. Their names can be private, so they
    are left out unless asked for."""
    if folder is None:
        try:
            manifest = json.loads(_committed(repo, commit, f"{ontology.FOLDER}/{ontology.MANIFEST}") or b"null")
        except ValueError:
            manifest = None
        if ontology.is_manifest(manifest):
            print(f"提醒：这个提交里有业务对象目录 {ontology.FOLDER}/，没有写进发布包。"
                  "要让拿到发布包的人能按业务名称查，加上 --ontology 再导出。", file=sys.stderr)
        return None
    found = _load_ontology(folder, repo, commit, released=True)
    if found is None:
        raise SnapshotError(f"这个提交里没有业务对象目录 {ontology.FOLDER}/。放在别处时用 --ontology <目录> 指明。")
    return found


def _committed(repo: str, commit: str, path: str) -> bytes | None:
    shown = subprocess.run(["git", "-C", repo, "show", f"{commit}:{path}"], capture_output=True, check=False)
    return None if shown.returncode else shown.stdout


def _with_objects(data: dict, objects: dict | None, tables: dict) -> dict:
    """The data as it was, for a project without business objects."""
    return data if objects is None else data | {"ontology": ontology.link(objects, tables)}


def _languages(args, outline: dict | None) -> list[str]:
    """Those asked for here or in the project's own file."""
    return sorted({*args.language, *(outline or {}).get("languages", ())})


def _trace(args, *, cached: bool = False, released: bool = False) -> dict:
    """The trace of a commit. ``cached`` keeps it beside the index, for
    the next question about the same commit. ``released`` takes nothing
    but what is in the commit, and all of its history."""
    args.repo = _repo_root(args.repo)
    db = args.db or _default_db(args.repo)
    repo_path, tmp = _repo_local_path(args.repo, history=True)
    try:
        if released and is_shallow(repo_path):
            raise SnapshotError("这是浅克隆，缺少旧提交，需求会对不全。先运行 git fetch --unshallow 再导出。")
        outline = _load_map(args.map, repo_path, args.commit, released=released)
        # Not kept with the trace: they are no part of the commit.
        objects = (_released_objects if released else _load_ontology)(args.ontology, repo_path, args.commit)
        pattern = args.id or (outline or {}).get("id") or DEFAULT_PATTERN
        args.language = _languages(args, outline)
        if outline is not None and not outline.keys() - {"id", "languages"}:
            outline = None
        saved = os.path.splitext(db)[0] + ".trace.json"
        name = _repo_name(args)
        commit = subprocess.run(
            ["git", "-C", repo_path, "rev-parse", "--verify", args.commit + "^{commit}"],
            capture_output=True, text=True, check=False).stdout.strip()
        read_by = readers(args.language)
        made_from = [read_by, commit, name, pattern, sorted(args.language), outline]
        # Not kept when a parser's version is unknown: it could have changed.
        cached = cached and bool(commit) and not args.kb and read_by.keys() >= set(args.language)

        def finished(data: dict) -> dict:
            return _with_objects(data, objects, (data["chains"] or {"tables": {}})["tables"])

        def kept_before() -> dict | None:
            try:
                with open(saved, encoding="utf-8") as fh:
                    found = json.load(fh)
                return found["trace"] if found["from"] == made_from else None
            except (OSError, ValueError, KeyError, TypeError):
                return None

        if cached and (data := kept_before()):
            return finished(data)
        with one_at_a_time(db):
            # Whoever was before may have answered the same.
            if cached and (data := kept_before()):
                return finished(data)
            data = None
            for _ in range(5):
                build_snapshot(repo_path, db, commit=commit or args.commit, languages=args.language,
                               repo_name=name)
                with Snapshot(db) as snapshot:
                    # Another question may have put its own commit there since.
                    if not commit or snapshot.info["commit"] == commit:
                        data = trace(repo_path, snapshot, pattern=pattern, kb_dir=args.kb,
                                     outline=outline)
                        break
            if data is None:
                raise SnapshotError(f"{db} 一直被别的查询改写，请稍后再试，或用 --db 另存一份。")
            if is_shallow(repo_path):
                print("提醒：这是浅克隆，缺少旧提交，结果不全。可以先运行 git fetch --unshallow。",
                      file=sys.stderr)
            elif cached:
                # Its own name for each writer: two questions can come at once.
                handle, part = tempfile.mkstemp(dir=os.path.dirname(saved) or ".", suffix=".tmp")
                with open(handle, "w", encoding="utf-8") as fh:
                    # Code is only for the page.
                    kept = data["chains"] and data["chains"] | {"steps": [
                        {k: v for k, v in step.items() if k not in ("code", "sql")}
                        for step in data["chains"]["steps"]]}
                    json.dump({"from": made_from, "trace": data | {"chains": kept}}, fh,
                              ensure_ascii=False)
                os.replace(part, saved)
        return finished(data)
    finally:
        if tmp:
            subprocess.run(["rm", "-rf", tmp], check=False)


def cmd_trace(args) -> int:
    data = _trace(args)
    beside = ""
    if args.chain and data["chains"]:
        beside = _link(args.out, args.chain)
        with open(args.chain, "w", encoding="utf-8") as fh:
            objects = {"ontology": data["ontology"]} if "ontology" in data else {}
            fh.write(chain.render_html(data["chains"] | objects | {"trace_page": _link(args.chain, args.out)}))
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(render_html(data | {"chain_page": beside}))
    named = sum(1 for commit in data["commits"] if commit["req"])
    print(f"{len(data['requirements'])} 条需求，来自 {len(data['commits'])} 个提交里"
          f"能对上编号的 {named} 个。")
    if problems := (data["outline"] or {}).get("problems"):
        print(f"图谱文件里有 {len(problems)} 处对不上现在的仓库，没有画出来：")
        for problem in problems:
            print(f"  {problem}")
    for line in ontology.summary(data.get("ontology")):
        print(line)
    if unread := sum(file["unread"] for file in data["files"].values()):
        print(f"有 {unread} 个代码文件没有分析，不知道被谁用到（只分析能解析的 Python、Java、JavaScript 和 TypeScript 文件）。")
        if names := impact.not_enabled((p for p, f in data["files"].items() if f["unread"]),
                                       data["languages"]):
            print(impact.how_to_enable(names))
    if missed := data["incomplete"]:
        print(f"注意：{missed['text']}")
    print(f"已写入：{args.out}（用浏览器打开）")
    if args.chain:
        print(f"已写入：{args.chain}（两个网页放在一起，可以互相跳转）" if beside
              else "没有找到接口、任务或命令，不写调用链网页。")
    return 0


def _link(page: str, to: str) -> str:
    """How one page names another that is moved together with it."""
    return quote(os.path.relpath(to, os.path.dirname(page) or ".").replace(os.sep, "/"))


def cmd_impact(args) -> int:
    data = _trace(args, cached=True)
    # A repository given by its URL is gone again by now.
    by_name = partial(byname.places, args.repo, data["commit"]) if os.path.isdir(args.repo) else None
    answer = impact.look_up(data, args.q, by_name)
    if args.json:
        print(json.dumps(answer, ensure_ascii=False, indent=2))
    else:
        print(impact.render(answer), end="")
    return 2 if answer["kind"] == "unclear" else 0


def cmd_export(args) -> int:
    data = _trace(args, cached=True, released=True)
    rows = facts.facts(data, args.system, args.release)
    folder = os.path.dirname(os.path.abspath(args.out))
    try:
        # Whoever waits for the file never sees half of it.
        handle, part = tempfile.mkstemp(dir=folder, suffix=".tmp")
        with open(handle, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(facts.write(rows))
        os.chmod(part, 0o644)
        os.replace(part, args.out)
    except OSError as exc:
        raise SnapshotError(f"写不了 {args.out}：{exc}") from exc
    head, counts = rows[0], rows[0]["counts"]
    print(f"{head['system']} {head['release']}（提交 {head['commit'][:7]}）："
          + "，".join(f"{counts.get(kind, 0)} {words}" for kind, words in (
              ("entry", "个起点"), ("code", "个函数和类"), ("table", "张表"), ("requirement", "条需求"),
              ("unknown", "处没有查清"))))
    for line in ontology.summary(data.get("ontology")):
        print(line)
    print(f"已写入：{args.out}（共 {len(rows)} 行，格式见 docs/facts.md）")
    return 0


def cmd_mcp(args) -> int:
    try:
        from . import mcpserver  # needs an optional package
    except ImportError as exc:
        raise SnapshotError(f"缺少 {exc.name}。需要 Python 3.11 以上，并安装 reqkb[mcp]，见 docs/mcp.md。") from exc
    server = mcpserver.serve(Store(args.store))
    if args.http:
        server.run("streamable-http", host=args.host, port=args.port, stateless_http=True)
    else:
        server.run()
    return 0


@contextmanager
def _chains(args):
    """The call chains of a commit, with the repository they were read
    from, and whether that lacks old commits."""
    args.repo = _repo_root(args.repo)
    db = args.db or _default_db(args.repo)
    repo_path, tmp = _repo_local_path(args.repo, history=True)
    try:
        outline = _load_map("", repo_path, args.commit)
        pattern = args.id or (outline or {}).get("id") or DEFAULT_PATTERN
        with one_at_a_time(db):
            build_snapshot(repo_path, db, commit=args.commit, repo_name=_repo_name(args),
                           languages=_languages(args, outline))
            with Snapshot(db) as snapshot:
                data = chain.build_chains(snapshot)
        data = _with_objects(data, _load_ontology(args.ontology, repo_path, args.commit), data["tables"])
        # The oldest commit of a shallow clone would pass for the author of all before it.
        if shallow := is_shallow(repo_path):
            print("提醒：这是浅克隆，缺少旧提交，没有标出相关需求。可以先运行 git fetch --unshallow。",
                  file=sys.stderr)
        else:
            mark_chains(repo_path, data, pattern, outline)
        yield data, repo_path, shallow
    finally:
        if tmp:
            subprocess.run(["rm", "-rf", tmp], check=False)


def cmd_chain(args) -> int:
    with _chains(args) as (data, _, shallow):
        pass
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(chain.render_html(data))
    summary = chain.summary(data)
    if args.kind:  # the page has a choice of its own
        data = data | {"routes": [r for r in data["routes"] if r["kind"] == args.kind]}
    if args.q:
        answer = chain.look_up(data, args.q)
        if args.json:
            print(json.dumps({"repo": data["repo"], "commit": data["commit"]}
                             | chain.details(data, answer) | {"incomplete": data["incomplete"]},
                             ensure_ascii=False, indent=2))
        else:
            print(chain.render(data, answer), end="")
            if missed := data["incomplete"]:
                print(f"注意：{missed['text']}")
    elif args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(summary, end="")
        if data["routes"] and not shallow:
            print(f"标出了 {len(data['requirements'])} 条相关需求。" if data.get("requirements") else
                  "这些代码对不上需求编号。编号的写法可以用 --id 指定。")
        if not args.out:
            print(chain.render(data, {"kind": "routes", "routes": data["routes"]},
                               most=len(data["routes"])), end="")
    if args.out:
        print(f"已写入：{args.out}（用浏览器打开）", file=sys.stderr if args.json else sys.stdout)
    return 2 if args.q and answer["kind"] == "none" else 0


def _one_start(data: dict, query: str) -> dict | None:
    """The one meant; else says what to ask for instead."""
    found = flow.starts(data, query)
    if len(found) == 1:
        return found[0]
    if not found:
        print(f"没有找到这个起点：{query}。流程图和业务说明从一个接口、页面、任务或命令开始，"
              "用 reqkb chain 列出全部。", file=sys.stderr)
    else:
        print(f"有 {len(found)} 个起点符合，请写全其中一个，或者写它声明的位置：", file=sys.stderr)
        for route in found[:20]:
            print(f"  {flow.title(route)}  {flow.place(route)}", file=sys.stderr)
        if len(found) > 20:
            print(f"  …… 还有 {len(found) - 20} 个", file=sys.stderr)
    if missed := data["incomplete"]:
        print(f"注意：{missed['text']}", file=sys.stderr)
    return None


def _write(path: str, text: str) -> None:
    if not path:
        print(text, end="")
        return
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    except OSError as exc:
        raise SnapshotError(f"写不了 {path}：{exc}") from exc
    print(f"已写入：{path}")


def _read_description(path: str) -> str:
    try:
        with open(path, "rb") as fh:
            text, decoded = decode_text(fh.read())
    except OSError as exc:
        raise SnapshotError(f"读不了 {path}：{exc}") from exc
    if not decoded:
        raise SnapshotError(f"无法识别 {path} 的编码，请另存为 UTF-8。")
    return text.replace("\r\n", "\n")


def _lines_of(repo: str, commit: str, path: str) -> list[str] | None:
    """A file of a commit; without a path, whether there is that commit."""
    if not path:
        found = subprocess.run(["git", "-C", repo, "cat-file", "-e", commit + "^{commit}"],
                               capture_output=True, check=False)
        return None if found.returncode else []
    shown = subprocess.run(["git", "-C", repo, "cat-file", "blob", f"{commit}:{path}"],
                           capture_output=True, check=False)
    return None if shown.returncode else _lines(decode_text(shown.stdout)[0])


def _positive(text: str) -> int:
    if (number := int(text)) < 1:
        raise ValueError
    return number


def cmd_flow(args) -> int:
    told = _read_description(args.words) if args.words else ""
    query = args.q or (explain.read(told).start if told else "")
    if not query:
        raise SnapshotError("要写明从哪个接口、任务或命令开始画。")
    if told and args.sequence:
        raise SnapshotError("--words 只用在流程图上，不能和 --sequence 一起用。")
    with _chains(args) as (data, repo, _):
        if (route := _one_start(data, query)) is None:
            return 2
        steps = names = checked = None
        if told:
            checked = explain.check(told, data, [route], partial(_lines_of, repo))
            asked = flow.starts(data, checked.description.start)
            if route not in asked:
                raise SnapshotError(f"{args.words} 写的是 {checked.description.start or '另一个起点'}，"
                                    f"不是 {flow.title(route)}。")
            steps, names = explain.told(checked, data)
            if not any(step.places for step in steps):
                print(explain.report(args.words, checked), end="", file=sys.stderr)
                raise SnapshotError(f"{args.words} 的“步骤”里没有出处对得上的说明，画不了。")
    if args.sequence:
        drawing, notes = flow.sequence(data, route, middleware=args.middleware, most=args.most)
    else:
        drawn = flow.story(data, route, steps, names) if steps else \
            flow.graph(data, route, middleware=args.middleware, most=args.most)
        drawing, notes = flow.flowchart(drawn), drawn.notes
    if checked and not checked.good:
        print(f"提醒：{args.words} 里有问题的步骤没有画进去。先运行 reqkb explain --check {shlex.quote(args.words)}。",
              file=sys.stderr)
    if args.out.lower().endswith((".mmd", ".mermaid")) or not args.out:
        _write(args.out, drawing + "".join(f"%% {note}\n" for note in notes))
    elif told:
        _write(args.out, flow.with_description(told, data, route, drawing, notes))
    else:
        _write(args.out, flow.document(data, route, drawing, notes, flow.ORDER if args.sequence else flow.CHAIN))
    return 0


def cmd_explain(args) -> int:
    if bool(args.q) == bool(args.check):
        raise SnapshotError("写明一个起点，给出写说明用的材料；或者用 --check 核对写好的说明。")
    if args.check:
        texts = {path: _read_description(path) for path in args.check}
        with _chains(args) as (data, repo, _):
            results = {path: explain.check(
                text, data, flow.starts(data, start) if (start := explain.read(text).start) else [],
                partial(_lines_of, repo)) for path, text in texts.items()}
        if args.json:
            print(json.dumps({"repo": data["repo"], "commit": data["commit"], "limit": explain.LIMIT,
                              "files": [explain.as_json(*one) for one in results.items()]},
                             ensure_ascii=False, indent=2))
        else:
            print("".join(explain.report(*one) for one in results.items()) + explain.LIMIT)
        return 0 if all(checked.good for checked in results.values()) else 1
    if args.json:
        raise SnapshotError("--json 只用在 --check 上。要用程序读调用链，用 reqkb chain --json。")
    with _chains(args) as (data, _, _):
        if (route := _one_start(data, args.q)) is None:
            return 2
    _write(args.out, explain.pack(data, route, args.budget))
    return 0


def cmd_ontology(args) -> int:
    if os.path.exists(args.out) and (not os.path.isdir(args.out) or os.listdir(args.out)):
        raise SnapshotError(f"{args.out} 已经有内容，不会覆盖。换一个目录，或先把它移走。")
    args.repo = _repo_root(args.repo)
    db = args.db or _default_db(args.repo)
    repo_path, tmp = _repo_local_path(args.repo)
    try:
        with one_at_a_time(db):
            build_snapshot(repo_path, db, commit=args.commit, repo_name=_repo_name(args),
                           languages=_languages(args, _load_map("", repo_path, args.commit)))
            with Snapshot(db) as snapshot:
                chains = chain.build_chains(snapshot)
                tables = schema.read_schema(repo_path, snapshot, chains)
        written = _load_ontology(args.ontology, repo_path, args.commit)
    finally:
        if tmp:
            subprocess.run(["rm", "-rf", tmp], check=False)
    known = ontology.link(written, chains["tables"]) if written else None
    namespace = args.namespace or (written or {}).get("namespace") or draft.namespace_of(chains["repo"])
    if not re.fullmatch(r"[a-z0-9-]+", namespace) or namespace == "core":
        raise SnapshotError(f"命名空间 {namespace!r} 只能用小写字母、数字和连字符，也不能叫 core。用 --namespace 指定一个。")
    found = draft.draft(tables, chains, namespace=namespace, known=known, only=args.table)
    if not found["entities"]:
        lines = [impact.how_to_enable(found["not_enabled"])] if found["not_enabled"] else []
        raise SnapshotError("\n".join(["没有查到代码用到的数据表，写不出初稿。", *lines]))
    try:
        os.makedirs(args.out, exist_ok=True)
        for name, text in draft.files(found).items():
            with open(os.path.join(args.out, name), "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
    except OSError as exc:
        raise SnapshotError(f"写不了 {args.out}：{exc}") from exc
    if args.json:
        print(json.dumps(found, ensure_ascii=False, indent=2))
        return 0
    print("\n".join(draft.summary(found)))
    print(f"已写入：{args.out}/（先看其中的 {draft.REVIEW}，里面列出了要人确认的地方）")
    _print_page(args.out, confirm.questions(found))
    print("这是初稿，不是事实。里面有真实的表名，不要放进公开仓库。")
    return 0


def _print_page(folder: str, asked: dict) -> None:
    print(f"给业务人员填的网页：{os.path.join(folder, confirm.PAGE_FILE)}（问 {sum(o['ask'] for o in asked['objects'])} 个对象）")
    if count := confirm.in_english(asked):
        print(f"  其中 {count} 个还只有英文名，业务人员可能看不懂。先让 AI 在 {confirm.QUESTIONS} 里补上大白话，"
              f"再运行 reqkb confirm {shlex.quote(folder)} 重新生成。")


def cmd_confirm(args) -> int:
    def read(name: str) -> str:
        try:
            with open(name, encoding="utf-8-sig") as fh:
                return fh.read()
        except (OSError, UnicodeDecodeError) as exc:
            raise SnapshotError(f"读不了 {name}：{exc}") from exc

    documents = confirm.read_documents(lambda name: read(os.path.join(args.folder, name)))
    asked = confirm.read_questions(read(os.path.join(args.folder, confirm.QUESTIONS)), documents)
    if not args.answers:
        _replace(args.folder, {confirm.PAGE_FILE: confirm.page(asked)})
        _print_page(args.folder, asked)
        return 0
    answers = confirm.read_answers(read(args.answers))
    changed, told = confirm.apply(documents, asked, answers)
    review = os.path.join(args.folder, confirm.REVIEW)
    text = confirm.report(told, answers)
    _replace(args.folder, {name: json.dumps(document, ensure_ascii=False, indent=2) + "\n"
                           for name, document in changed.items() if document != documents[name]}
             | {confirm.REVIEW: (read(review) if os.path.exists(review) else "") + text})
    print(text.strip())
    print(f"\n已写入 {args.folder}/，这份记录也加在 {confirm.REVIEW} 最后。")
    return 0


def _replace(folder: str, files: dict[str, str]) -> None:
    """All of them are written before the first takes its place."""
    try:
        for name, text in files.items():
            with open(os.path.join(folder, name + ".new"), "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
        for name in files:
            os.replace(os.path.join(folder, name + ".new"), os.path.join(folder, name))
    except OSError as exc:
        raise SnapshotError(f"写不了 {folder}：{exc}") from exc


def cmd_atoms(args) -> int:
    with Snapshot(args.db) as snapshot:
        found = snapshot.find(args.q, kind=args.kind, limit=args.limit)
        for atom in found:
            print(f"[{_KIND_NAMES[atom['kind']]}] {atom['signature'] or atom['qualname']}")
            print(f"    {atom['path']}#L{atom['start_line']}-L{atom['end_line']}  {atom['id']}")
            if atom["implementation"]:
                print(f"    实现：{atom['implementation']}")
            _print_links(snapshot, atom)
            _print_results(snapshot, atom)
            if atom["missing"]:
                print(f"    未知：{'、'.join(atom['missing'])}")
        if not found:
            print("快照里没有匹配的条目。")
        print("---- 覆盖范围 ----")
        _print_coverage(snapshot)
    return 0


def _json(answer: dict) -> str:
    return json.dumps(answer, ensure_ascii=False, indent=2, default=asdict) + "\n"


def cmd_find(args) -> int:
    with Snapshot(args.db) as snapshot:
        result = capabilities.search(snapshot, args.q, limit=args.limit,
                                     reviews=_reviews(args, snapshot))
        print(_json(result) if args.json else capabilities.render(result), end="")
    return 0 if result["found"] else 2


def _reviews_path(args) -> str:
    return args.reviews or os.path.join(os.path.dirname(args.db), "reviews.jsonl")


def _reviews(args, snapshot: Snapshot) -> Reviews:
    return Reviews(_reviews_path(args), snapshot.info["repo"])


def cmd_pending(args) -> int:
    with Snapshot(args.db) as snapshot:
        result = pending.collect(snapshot, _reviews(args, snapshot), args.kb)
        if args.json:
            print(_json(result | {"found": {reason: items for reason, items in result["found"].items()
                                            if not args.reason or reason in args.reason}}), end="")
        else:
            print(pending.render(result, reasons=args.reason, limit=args.limit), end="")
    return 0


def cmd_review(args) -> int:
    with Snapshot(args.db) as snapshot:
        item, mark = pending.reviewable(snapshot, args.q, args.kb)
        path = _reviews_path(args)
        entry = record(path, snapshot, item, mark, args.verdict, args.by, args.note)
    print(f"已记录 {entry['by']} 对 {item} 的审核（{args.verdict}），写入 {path}。")
    return 0


def cmd_evidence(args) -> int:
    with Snapshot(args.db) as snapshot:
        commit = snapshot.info["commit"]
        if args.commit and not (len(args.commit) >= 7 and commit.startswith(args.commit.lower())):
            raise SnapshotError(f"快照是提交 {commit[:12]} 的，不是 {args.commit}。")
        found = choose(snapshot, args.q)
        if len(found) == 1:
            result = gather(snapshot, found[0], budget=args.budget, depth=args.depth,
                            reviews=_reviews(args, snapshot))
            print(_json({"kind": "evidence"} | result) if args.json else render(result), end="")
            return 0
        if args.json:
            near = found or snapshot.find(args.q)
            print(_json({"kind": "unclear", "repo": snapshot.info["repo"], "commit": commit,
                         "query": args.q, "exact": bool(found),
                         "candidates": [{key: atom[key] for key in ("id", "path", "start_line")}
                                        for atom in near]}), end="")
            return 2
        if found:
            print(f"有 {len(found)} 个条目叫 {args.q}，请用编号指定一个：")
        else:
            found = snapshot.find(args.q)
            print(f"没有叫 {args.q} 的条目" + ("，名称或路径相近的有：" if found else "。"))
        for atom in found[:20]:
            print(f"  {atom['id']}（{atom['path']}#L{atom['start_line']}）")
        if len(found) > 20:
            print(f"  另有 {len(found) - 20} 个")
    return 2


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="reqkb")
    parser.add_argument("--version", action="version", version=f"reqkb {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build", help="build one requirement's KB page")
    p_build.add_argument("--repo", required=True)
    p_build.add_argument("--req", required=True)
    p_build.add_argument("--kb", default="kb")
    p_build.add_argument("--level", choices=["full", "lite", "vibe"],
                         default="full",
                         help="full=2跳完整上下文，lite=1跳，vibe=只给种子文件")
    p_build.add_argument("--budget", type=int, default=None,
                         help="显式覆盖分级的 token 预算")
    p_build.add_argument("--messages", default=None)
    p_build.add_argument("--repo-url", default="")
    p_build.add_argument("--ref", default="")
    p_build.add_argument("--yes", action="store_true")
    p_build.set_defaults(func=cmd_build)

    p_ask = sub.add_parser("ask", help="ask the settled KB")
    p_ask.add_argument("--kb", default="kb")
    p_ask.add_argument("--q", required=True)
    p_ask.set_defaults(func=cmd_ask)

    p_eval = sub.add_parser("eval", help="blind-test one requirement")
    p_eval.add_argument("--repo", required=True)
    p_eval.add_argument("--req", required=True)
    p_eval.add_argument("--expected", required=True)
    p_eval.add_argument("--core", required=True)
    p_eval.add_argument("--min-recall", type=int, default=3)
    p_eval.add_argument("--level", choices=["full", "lite", "vibe"],
                        default="full")
    p_eval.add_argument("--budget", type=int, default=None)
    p_eval.set_defaults(func=cmd_eval)

    p_snapshot = sub.add_parser("snapshot", help="index every atom of one commit")
    p_snapshot.add_argument("--repo", required=True)
    p_snapshot.add_argument("--commit", default="HEAD")
    p_snapshot.add_argument("--db", default=_ATOM_DB)
    p_snapshot.add_argument("--repo-url", default="")
    p_snapshot.add_argument("--full", action="store_true",
                            help="重新解析所有文件，不沿用索引里没有变化的结果")
    p_snapshot.set_defaults(func=cmd_snapshot)

    p_atoms = sub.add_parser("atoms", help="look up atoms in a snapshot")
    p_atoms.add_argument("--db", default=_ATOM_DB)
    p_atoms.add_argument("--q", required=True, help="名称或路径的一部分")
    p_atoms.add_argument("--kind", choices=KINDS, default=None)
    p_atoms.add_argument("--limit", type=int, default=20)
    p_atoms.set_defaults(func=cmd_atoms)

    p_find = sub.add_parser("find", help="find capabilities by intent")
    p_find.add_argument("--db", default=_ATOM_DB)
    p_find.add_argument("--q", required=True, help="一句话说明想做什么")
    p_find.add_argument("--limit", type=int, default=capabilities.DEFAULT_LIMIT,
                        help="最多列出多少个")
    p_find.add_argument("--reviews", help="审核记录文件，默认在索引旁边的 reviews.jsonl")
    p_find.add_argument("--json", action="store_true", help="输出 JSON")
    p_find.set_defaults(func=cmd_find)

    p_pending = sub.add_parser("pending", help="what a person should check")
    p_pending.add_argument("--db", default=_ATOM_DB)
    p_pending.add_argument("--reviews", help="审核记录文件，默认在索引旁边的 reviews.jsonl")
    p_pending.add_argument("--kb", help="知识库目录，一并核对其中的历史需求页")
    p_pending.add_argument("--reason", action="append", choices=list(pending.REASONS),
                           help="只看这类，可重复")
    p_pending.add_argument("--limit", type=int, default=pending.DEFAULT_LIMIT,
                           help="每类最多列出多少项")
    p_pending.add_argument("--json", action="store_true", help="输出 JSON")
    p_pending.set_defaults(func=cmd_pending)

    p_review = sub.add_parser("review", help="record a person's review")
    p_review.add_argument("--db", default=_ATOM_DB)
    p_review.add_argument("--reviews", help="审核记录文件，默认在索引旁边的 reviews.jsonl")
    p_review.add_argument("--kb", help="知识库目录，审核历史需求页时需要")
    p_review.add_argument("--q", required=True, help="条目编号，或完整名称")
    p_review.add_argument("--verdict", required=True, choices=VERDICTS,
                          help="confirmed 没有问题，wrong 有误")
    p_review.add_argument("--by", required=True, help="审核人")
    p_review.add_argument("--note", default="", help="说明；认为有误时必填")
    p_review.set_defaults(func=cmd_review)

    p_evidence = sub.add_parser("evidence", help="code, uses, tests and docs of one atom")
    p_evidence.add_argument("--db", default=_ATOM_DB)
    p_evidence.add_argument("--q", required=True, help="编号，或完整名称")
    p_evidence.add_argument("--commit", default="", help="要求快照是这个提交的")
    p_evidence.add_argument("--budget", type=int, default=DEFAULT_BUDGET,
                            help="输出最多多少 tokens")
    p_evidence.add_argument("--depth", type=int, default=1, choices=range(MAX_DEPTH + 1),
                            help="顺着使用关系走几层")
    p_evidence.add_argument("--reviews", help="审核记录文件，默认在索引旁边的 reviews.jsonl")
    p_evidence.add_argument("--json", action="store_true", help="输出 JSON")
    p_evidence.set_defaults(func=cmd_evidence)

    p_results = sub.add_parser("results", help="import a JUnit XML test report")
    p_results.add_argument("--db", default=_ATOM_DB)
    p_results.add_argument("--report", required=True, help="JUnit XML 文件")
    p_results.add_argument("--commit", required=True, help="运行测试时的提交号")
    p_results.add_argument("--root", default=".", help="运行测试的目录，相对仓库根目录")
    p_results.add_argument("--runtime", default=None, help='例如 "Python 3.13"')
    p_results.set_defaults(func=cmd_results)

    p_trace = sub.add_parser("trace", help="web page: code changed for each requirement")
    p_trace.add_argument("--out", default="trace.html", help="写到哪个网页文件")
    p_trace.add_argument("--chain", default="",
                         help="另外写一个调用链的网页，和上面的网页互相跳转")
    p_trace.set_defaults(func=cmd_trace)

    p_impact = sub.add_parser("impact", help="requirements and users of a file or function")
    p_impact.add_argument("q", help="文件路径、函数名（可写成 路径:函数名）、需求编号、数据表名（可写成 table:表名）"
                               "或业务对象名（可写成 object:对象名）")
    p_impact.add_argument("--json", action="store_true", help="输出 JSON，内容不截断")
    p_impact.set_defaults(func=cmd_impact)

    p_chain = sub.add_parser(
        "chain", help="from an endpoint, a task or a command to its functions, SQL and tables")
    p_chain.add_argument("q", nargs="?", default="",
                         help="接口（/posts 或 \"POST /posts\"）、任务名、命令名、表名、业务对象名或函数名；"
                              "不写就全部列出")
    p_chain.add_argument("--repo", default=".", help="本地路径或 URL，默认当前目录")
    p_chain.add_argument("--commit", default="HEAD")
    p_chain.add_argument("--db", default="", help="索引文件，默认在仓库的 .reqkb 目录里")
    p_chain.add_argument("--id", default="",
                         help="提交里需求编号的写法（正则表达式），默认认 PRD-12 和 REQ-12")
    p_chain.add_argument("--out", default="", help="写成一个可点开的网页")
    p_chain.add_argument("--kind", choices=list(KINDS), default="",
                         help="只看一类起点：" + "，".join(f"{k} {v}" for k, v in KINDS.items()))
    p_chain.add_argument("--json", action="store_true", help="输出 JSON")
    p_chain.add_argument("--repo-url", default="", help="网页里链接用的仓库地址")
    p_chain.set_defaults(func=cmd_chain)

    p_flow = sub.add_parser("flow", help="one call chain as a Mermaid diagram")
    p_flow.add_argument("q", nargs="?", default="",
                        help="接口（\"POST /posts\"）、页面、任务名、命令名，或者它声明的位置（路径:行号）")
    p_flow.add_argument("--sequence", action="store_true", help="画时序图，默认画流程图")
    p_flow.add_argument("--words", default="", metavar="FILE",
                        help="按这份业务说明里的步骤画，出处对不上的不画（见 explain）")
    p_flow.add_argument("--middleware", action="store_true", help="展开每个请求都先经过的中间件，默认合成一个框")
    p_flow.add_argument("--most", type=_positive, default=flow.MOST, help="最多画多少个函数，默认 %(default)s")
    p_flow.add_argument("--out", default="", help="写到哪个文件：.mmd 只有图，别的是 Markdown，和 --words 一起用时也带上说明。默认只输出图")
    p_flow.set_defaults(func=cmd_flow)

    p_explain = sub.add_parser(
        "explain", help="material for an AI tool to describe one call chain in plain words, and a check of the result")
    p_explain.add_argument("q", nargs="?", default="", help="起点，写法和 flow 一样")
    p_explain.add_argument("--check", nargs="+", default=[], metavar="FILE",
                           help="核对写好的说明：每条有没有出处，出处在不在、有没有过期")
    p_explain.add_argument("--budget", type=_positive, default=explain.BUDGET,
                           help="代码最多放多少 tokens（估算），默认 %(default)s")
    p_explain.add_argument("--out", default="", help="材料写到哪个文件，默认直接输出")
    p_explain.add_argument("--json", action="store_true", help="核对的结果输出成 JSON")
    p_explain.set_defaults(func=cmd_explain)

    for command in (p_flow, p_explain):
        command.add_argument("--repo", default=".", help="本地路径或 URL，默认当前目录")
        command.add_argument("--commit", default="HEAD")
        command.add_argument("--db", default="", help="索引文件，默认在仓库的 .reqkb 目录里")
        command.add_argument("--id", default="",
                             help="提交里需求编号的写法（正则表达式），默认认 PRD-12 和 REQ-12")
        command.set_defaults(repo_url="")

    p_ontology = sub.add_parser("ontology", help="a first draft of ontology/ from the tables of the code")
    p_ontology.add_argument("--out", default="ontology-draft", help="写到哪个目录，要是空的或还不存在")
    p_ontology.add_argument("--table", action="append", default=[],
                            help="只写这张表，可重复；不写就是代码用到的全部表")
    p_ontology.add_argument("--namespace", default="", help="编号里用的名字，默认用已有本体的，没有就用仓库名")
    p_ontology.add_argument("--repo", default=".", help="本地路径或 URL，默认当前目录")
    p_ontology.add_argument("--commit", default="HEAD")
    p_ontology.add_argument("--db", default="", help="索引文件，默认在仓库的 .reqkb 目录里")
    p_ontology.add_argument("--json", action="store_true", help="另外把初稿和全部依据输出成 JSON")
    p_ontology.set_defaults(func=cmd_ontology, repo_url="")

    p_confirm = sub.add_parser("confirm", help="the page on which people of the business confirm a draft, and their answers")
    p_confirm.add_argument("folder", help="reqkb ontology 写出的初稿目录")
    p_confirm.add_argument("--answers", default="", metavar="FILE",
                           help="业务人员发回的答案，写进初稿。不加时按 confirm.json 重新生成网页")
    p_confirm.set_defaults(func=cmd_confirm)

    p_export = sub.add_parser("export", help="the facts of one release as JSON Lines")
    p_export.add_argument("--system", required=True, help="系统的名字，各个版本要写得一样")
    p_export.add_argument("--release", required=True, help="上线的版本号")
    p_export.add_argument("--commit", required=True, help="实际上线的提交")
    p_export.add_argument("--repo", default=".",
                          help="本地路径或 URL，要有完整历史，默认当前目录")
    p_export.add_argument("--out", default="facts.jsonl", help="写到哪个文件")
    p_export.add_argument("--db", default="", help="索引文件，默认在仓库的 .reqkb 目录里")
    p_export.add_argument("--id", default="",
                          help="提交里需求编号的写法（正则表达式），默认认 PRD-12 和 REQ-12")
    p_export.add_argument("--repo-url", default="", help="写进文件的仓库地址，默认从 origin 得到")
    p_export.add_argument("--ontology", nargs="?", const="", metavar="DIR",
                          help="把业务名称也写进去，拿到文件的人都能看到。不写目录时用这个提交里的 "
                               f"{ontology.FOLDER}/（docs/ontology.md）")
    p_export.set_defaults(func=cmd_export, map="", kb="")

    p_mcp = sub.add_parser("mcp", help="read-only MCP server over exported releases")
    p_mcp.add_argument("--store", required=True, help="存放发布包的目录")
    p_mcp.add_argument("--http", action="store_true", help="用 HTTP 提供服务，默认用标准输入输出")
    p_mcp.add_argument("--host", default="127.0.0.1", help="HTTP 监听的地址，默认只有本机能连")
    p_mcp.add_argument("--port", type=int, default=8000)
    p_mcp.set_defaults(func=cmd_mcp)

    for command in (p_trace, p_impact):
        command.add_argument("--repo", default=".",
                             help="本地路径或 URL，要有完整历史，默认当前目录")
        command.add_argument("--commit", default="HEAD")
        command.add_argument("--db", default="", help="索引文件，默认在仓库的 .reqkb 目录里")
        command.add_argument("--id", default="",
                             help="提交里需求编号的写法（正则表达式），默认认 PRD-12 和 REQ-12")
        command.add_argument("--kb", default="", help="知识库目录，列出其中还没有提交的需求")
        command.add_argument("--map", default="",
                             help=f"图谱文件，默认用仓库根目录的 {MAP_NAME}")
        command.add_argument("--repo-url", default="", help="网页里链接用的仓库地址")

    for command in (p_trace, p_impact, p_chain, p_flow, p_explain, p_ontology):
        command.add_argument("--ontology", default="",
                             help=f"业务对象目录，默认用仓库根目录的 {ontology.FOLDER}/（docs/ontology.md）")

    for command in (p_build, p_eval):
        command.add_argument("--no-history", action="store_true",
                             help="不参考以前的提交说明（没有历史或需求没有标题时本来就不参考）")
    for command in (p_build, p_eval, p_snapshot, p_trace, p_impact, p_chain, p_flow, p_explain, p_ontology,
                    p_export):
        command.add_argument("--language", action="append", choices=EXTENSIONS, default=[],
                             help="启用一种可选代码语言，可重复传入")

    p_harvest = sub.add_parser(
        "harvest",
        help="record what a merged PR really changed (knowledge flywheel)")
    p_harvest.add_argument("--kb", default="kb")
    p_harvest.add_argument("--req", required=True)
    p_harvest.add_argument("--changed-files", default="",
                           help="comma-separated real changed files")
    p_harvest.add_argument("--repo", default="",
                           help="local repo path (with --base/--head, "
                                "diffs the range instead)")
    p_harvest.add_argument("--base", default="")
    p_harvest.add_argument("--head", default="")
    p_harvest.add_argument("--pr", default="", help="e.g. #3896")
    p_harvest.set_defaults(func=cmd_harvest)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except OptionalLanguageError as exc:
        parser.error(str(exc))
    except SnapshotError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
