# 给 agent 的快速上手

你是能运行命令的 AI 编程工具，用户让你用码需知（命令名 `reqkb`）。照下面做，几分钟内就能回答“改这里会影响谁”。

`reqkb` 从 Git 提交和源码里算出一处代码为哪些需求改过、现在被谁用到、会影响哪些接口和数据表。
它在本地运行，不调用大模型，不上传代码，不运行项目里的程序。支持 Python、Java、TypeScript 和 JavaScript。

## 1. 安装

先看装过没有：

```bash
command -v reqkb || ls ~/.local/bin/reqkb
```

没有就装。需要 Node.js 18 以上；电脑上没有 `uv` 或 `pipx` 时，还要有 Python 3.10 以上。`claude` 换成你自己：`claude`、`cursor`、`codex` 或 `agents`（其他工具）。

```bash
npx -y reqkb install --target claude
```

它会把 `reqkb` 命令和几个技能装进用户目录，不改当前项目。技能要重开工具才生效，这次不用等，直接做第 2 步。

- 没有 Node.js，或用户只要命令：`uv tool install "reqkb[languages]"`，或 `pipx install "reqkb[languages]"`。
- 装完找不到命令：用完整路径 `~/.local/bin/reqkb`。

## 2. 查

在项目的 Git 仓库里运行。不知道从哪里查起，先列出全部接口、任务和命令，以及它们用到的数据表：

```bash
reqkb chain
```

再按要改的东西选一条，名字换成项目里真实的：

```bash
reqkb impact src/app/models.py            # 改一个文件会影响谁
reqkb impact src/app/models.py:User.save  # 改一个函数会影响谁
reqkb impact orders                       # 改一张数据表会影响谁
reqkb impact PRD-31                       # 一条需求改了哪些代码
reqkb chain "POST /orders"                # 一个接口经过哪些函数，读写哪些表
```

用户要流程图，或要一份给业务同事看的说明：运行 `reqkb explain "POST /orders"`，照它输出的要求写，写完用 `reqkb explain --check <文件>` 核对。

- 项目里有 TypeScript 或 JavaScript：每条命令都加 `--language typescript --language javascript`。有 Java：加 `--language java`。
- 第一次要分析整个仓库，大项目可能要几分钟。同一个提交再查就很快。结果存在仓库的 `.reqkb` 目录，Git 不会把它算作改动。
- 接口用 `chain` 查，不能用 `impact`。
- 退出码 2 表示没找到或有重名，按列出的候选换成完整写法再查。
- 提示代码对不上需求编号，不影响查谁在用它。提交里有别的编号时，用 `--id` 写明，例如 `--id 'JOB-\d+'`，只有 PR 号的用 `--id '#\d+'`。
- 要让程序读结果，加 `--json`。

## 3. 回答用户

先用一两句大白话说结论：影响大不大，主要影响哪里。再列出要检查的代码、接口、数据表和要跑的测试，写明文件和行号。

**没列出来不等于没有。** 只能说“`reqkb` 没有查到”，不能说“没人用”或“不受影响”。删代码、改接口或改表之前，再用文本搜索名字确认一遍。
查的是最近一次提交，没提交的改动不在里面。

## 接下来

- 不想用命令，或要接到别的系统：<https://raw.githubusercontent.com/zhanglunet/req-code-kb/main/docs/ways.md> 列出了全部七种使用方式，包括 MCP 和数据文件。
- 每个字段和提示的意思：<https://raw.githubusercontent.com/zhanglunet/req-code-kb/main/docs/for-ai.md>
- 用户想让整个团队都用上（起草图谱文件、合并后自动更新网页）：也照上面那一页的“接入”做。它要改项目里的文件，先问用户。
