# 在你的项目里用

装一次命令，在项目里放一份图谱文件，再加一个工作流，就能查一处改动牵连哪些需求和代码，
并在每次合并后得到新的图谱网页。目前“被谁用到”和“有没有接进程序”只支持 Python。

## 1. 安装

```bash
pipx install git+https://github.com/zhanglunet/req-code-kb
```

也可以用 `pip install`，需要 Python 3.10+，没有其他依赖。

## 2. 改代码之前先查

在项目目录里运行：

```bash
reqkb impact src/app/export.py     # 文件：为哪些需求改过，现在被谁用到
reqkb impact save                  # 函数；重名时写成 src/app/export.py:save
reqkb impact PRD-31                # 需求：要解决什么，改了哪些代码，再改会波及哪里
```

加 `--json` 输出完整结果，给脚本或 AI 工具用。第一次要分析整个仓库，之后同一个提交直接用存下来的结果。
查的是最近一次提交，还没提交的改动不算。结果存在项目的 `.reqkb/` 里，不会进 Git。

有多个条目符合或没找到时，退出码是 2。

想让 AI 改代码前自己查，在项目的 `CLAUDE.md` 或 `AGENTS.md` 里加一句：

```markdown
改一个文件之前，先运行 `reqkb impact <文件路径>`，看它为哪些需求改过、改了会波及哪里。
```

## 3. 写图谱文件

提交里要有需求编号（默认认 `PRD-12` 和 `REQ-12`）。只有编号也能用，但看不出需求是为了什么。
在仓库根目录放一份 `reqkb.json`，写明业务能力和每条需求要解决什么，格式见[图谱](trace.md#图谱)。
可以让 AI 读设计文档起草，再由人改。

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

每次运行的摘要里有“打开需求和代码图谱”的链接，点开就是网页，也可以从运行页面底部的 Artifacts 打开。

**谁能看到。** 网页只放在这次运行的 Artifacts 里，不会发布成网站：私有仓库的只有能看这个仓库的人才能打开，
公开仓库的任何登录了 GitHub 的人都能打开。网页里有提交标题、文件名和函数名。

**保留多久。** 按仓库的设置，默认 90 天，可以用 `retention-days` 改。每次合并都会生成新的一份。

`@main` 会跟着本仓库更新。想固定版本，换成某个提交号。
