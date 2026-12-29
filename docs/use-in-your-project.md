# 在你的项目里用

**码需知**（需求代码知识库，Requirement Code Knowledge Base）的命令名是 `reqkb`，下文都用这个名字。

装一次命令，在项目里放一份图谱文件，再加一个工作流，就能：

- 改代码之前查一个文件为哪些需求改过，现在被谁用到；
- 查一条需求改了哪些代码，再改会波及哪里；
- 每次合并后得到一份新的图谱网页。

只做前两步就能查。后两步补上“需求是为了什么”和自动更新。
真实项目接入后是什么样，见[例子：open-free-router](example-open-free-router.md)。

![接入做一次：安装命令、起草 reqkb.json、加 GitHub 工作流、写进项目说明；以后每次改代码：先查、改代码、提交时写需求编号、合并后网页自动更新](images/figure-usage-light.png)

## 让 AI 帮你接入

在你的项目里打开 Claude Code 或别的 AI 编程工具，把这段话发给它：

```text
请读 https://raw.githubusercontent.com/zhanglunet/req-code-kb/main/docs/for-ai.md ，
按里面的步骤给当前项目接入需求和代码图谱。
改动放在新分支里，先给我看，不要直接合并。
```

它会安装命令、起草图谱文件、加工作流，并把“改之前先查”写进项目说明。
每条需求“要解决什么”是 AI 归纳的，合并前请看一遍。想自己动手，就照下面四步做。

## 1. 安装

需要 Python 3.10 以上，没有其他依赖：

```bash
pipx install reqkb
```

项目里有 Java、TypeScript 或 JavaScript 时，连同它们的解析器一起装，再在 `reqkb.json` 里写上 `"languages"`，见下面的字段说明：

```bash
pipx install "reqkb[languages]"
```

没有 `pipx` 时，可以在虚拟环境里用 `pip install`，后面的名字一样。
已经在用 `uv` 的，把 `pipx install` 换成 `uv tool install`。

以后想更新，运行 `pipx upgrade reqkb`；用 `pip` 装的，在安装命令里加 `--upgrade` 再运行一次。

想用还没发布的最新代码，从 GitHub 安装：`pipx install git+https://github.com/zhanglunet/req-code-kb`。
这样装的，`reqkb --version` 末尾带提交号，例如 `0.2.80+g1a2b3c4` 就是提交 `1a2b3c4`；以后升级也从 GitHub 取。
显示 `0.1.0` 的是旧版，照上面更新一次。

## 2. 改代码之前先查

在项目目录里运行：

```bash
reqkb impact src/app/export.py     # 文件：为哪些需求改过，现在被谁用到
reqkb impact save                  # 函数；重名时写成 src/app/export.py:save
reqkb impact PRD-31                # 需求：要解决什么，改了哪些代码，再改会波及哪里
```

第一次要分析整个仓库，之后同一个提交直接用存下来的结果。结果存在项目的 `.reqkb/` 里，不会进 Git。

- 查的是最近一次提交，还没提交的改动不算。
- 仓库要有完整历史。浅克隆会漏掉旧提交，先运行 `git fetch --unshallow`。
- 有多个条目符合或没找到时，退出码是 2，并列出可能要找的。
- 加 `--json` 输出完整结果，给脚本或 AI 工具用。

**提交里要有需求编号。** 默认认 `PRD-12` 和 `REQ-12`，写在提交标题里。
标题没写，但合并提交里的分支名或标题有编号，也能对上。
用别的写法就加 `--id`，例如 `--id 'JOB-\d+'`。没有需求编号、但每个改动都走 PR 的项目，
可以用 PR 号代替：`--id '#\d+'`，再查 `reqkb impact '#54'`。

**两种编号混着用时要小心。** 标题里既有 `PRD-12` 又有 `#12` 时，先弄清 `#12` 是什么。GitHub 合并 PR 时会自动在标题里加 PR 号，例如 `(#12)`，
写上 `#\d+` 就会把每个 PR 都算成一条需求，包括升级依赖这类改动。

- 需求都有 PRD 编号，`#12` 只是 PR 号：用默认写法，不要加 `#`。
- 没写 PRD 编号的 PR 也想各算一条：`--id 'PRD-\d+|#\d+'`。标题里两种都有时，写在开头的优先。
- `#12` 是 issue 号，只想认它、不认 PR 号：写法见[给 AI 的接入说明](for-ai.md)的第 2 步。

网站还可以查一个接口（或前端的一个页面）经过哪些函数、读写哪些表，以及一条需求涉及哪些接口和表，见[调用链](chain.md)。

想马上看网页，运行 `reqkb trace --out map.html`，用浏览器打开 `map.html`。别把它提交进仓库。

想让 AI 改代码前自己查，可以[装技能](skills.md)，也可以在项目的 `CLAUDE.md` 或 `AGENTS.md` 里加一段：

```markdown
改一个文件之前，先运行 `reqkb impact <文件路径>`，看它为哪些需求改过，不要破坏这些需求。
结果列出了用到它的代码和测试时，逐个检查，改完跑这些测试。
结果说“没有分析”时，用文本搜索文件名和函数名，确认谁在用它。
没有这个命令时，先运行 `pipx install reqkb`。
没列出来不等于没人用，而且漏掉时不一定有提示。删代码、改接口或改表之前，另外用文本搜索确认。
```

## 3. 写图谱文件

只有编号也能查，但看不出需求是为了什么。在仓库根目录放一份 `reqkb.json`，补上这一层：

```json
{
  "id": "PRD-\\d+",
  "entries": {"src/app/cli.py": "app 命令"},
  "capabilities": [
    {"id": "reports", "name": "报表", "about": "生成和发送报表"}
  ],
  "requirements": {
    "PRD-31": {
      "capability": "reports",
      "goal": "把报表导出成文件",
      "source": "docs/plans/prd-31.md"
    },
    "PRD-32": {
      "capability": "reports",
      "goal": "按时把报表发给订阅的人",
      "source": "docs/plans/prd-32.md",
      "relations": [{"to": "PRD-31", "why": "发送前用它导出", "lines": [12]}]
    }
  }
}
```

| 字段 | 写什么 |
| --- | --- |
| `id` | 需求编号的写法，用正则表达式。编号是 `PRD-12` 或 `REQ-12` 时可以不写 |
| `languages` | Python 以外要分析的语言，例如 `["typescript", "javascript"]` 或 `["java"]`。只有 Python 时不写 |
| `entries` | 程序从哪个文件启动，用来判断代码有没有接进程序 |
| `capabilities` | 几项业务能力，每条需求归到其中一项。三个字段都要写 |
| `goal` | 这条需求要解决什么，用没参与的人也能懂的一句话 |
| `source` | 依据哪份文档，必须是已经提交进仓库的文件 |
| `relations` | 和别的需求有什么关系。`lines` 是 `source` 里的行号，那几行要写出对方的编号 |

没有文档可依据的需求先不写，照样能查，只是没有“要解决什么”。
写好后运行 `reqkb trace --out map.html`，对不上仓库的地方会逐条列出来。更细的规则见[需求和代码互查](trace.md#图谱)。

## 4. 合并后自动更新网页

新建 `.github/workflows/requirements-map.yml`：

```yaml
name: 需求和代码图谱
on:
  push:
    branches: [main]
  workflow_dispatch:
permissions:
  contents: read
jobs:
  page:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0   # 要有完整历史
      - uses: zhanglunet/req-code-kb@main
```

主干不叫 `main` 时，改成你的分支名。

**在哪里看。** 打开仓库的 Actions，点“需求和代码图谱”最近一次运行，摘要里有“打开需求和代码图谱”的链接，点开就是网页。
也可以从运行页面底部的 Artifacts 打开。

**谁能看到。** 网页只放在这次运行的 Artifacts 里，不会发布成网站：私有仓库的只有能看这个仓库的人才能打开，
公开仓库的任何登录了 GitHub 的人都能打开。网页里有提交标题、文件名和函数名。

**保留多久。** 按仓库的设置，默认 90 天，可以用 `retention-days` 改。每次合并都会生成新的一份。

`reqkb.json` 里写了 `languages` 时，工作流会自己装需要的解析器。

`@main` 会跟着本仓库更新。想固定版本，换成某个提交号。

## 目前的限制

- “被谁用到”和“有没有接进程序”支持 Python、Java、TypeScript 和 JavaScript，后三种[要启用](trace.md#别的语言)。
  别的语言能查到为哪些需求改过，查不到被谁用到，结果和网页里会写“没有分析”。
- 只看得出写明的导入、调用、继承和引用。按名字动态加载的、通过命令行或网络调用的都看不到，实际波及面可能更大。
- 没写编号的提交对不上需求，查文件时会说明有几个。
- `reqkb.json` 要由人或 AI 起草，没有自动生成的命令。文档改了，里面的行号也要跟着改。
- 目前只在 open-free-router 这一个项目上完整用过。它能不能让 AI 改代码改得更好，还没有测过。

## 常见问题

**没有一条需求。** 编号的写法不对。看看 `git log --oneline` 里编号长什么样，用 `--id` 或 `reqkb.json` 里的 `id` 写明。

**工作流报“需要完整历史”。** `actions/checkout` 里少了 `fetch-depth: 0`。

**提示“图谱文件里有几处对不上现在的仓库”。** 文档移走了，或者行号变了。按列出的编号改 `reqkb.json`，其余内容照常显示。

**一条需求显示“写好了，但程序没用到”。** 从 `entries` 顺着导入走不到它的代码。先看入口有没有写全，再看是不是动态加载的，都不是才说明真的没接上。
