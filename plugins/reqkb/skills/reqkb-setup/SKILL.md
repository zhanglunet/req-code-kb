---
name: reqkb-setup
description: 给一个项目接入 reqkb 的需求和代码图谱。用户说“给这个项目接入 reqkb”“建需求和代码图谱”“把需求和代码对应起来”，或要起草、修改 reqkb.json 时使用。只是查影响或调用链时不用。Use to set up reqkb in a repository, draft or fix reqkb.json, or add the workflow that rebuilds the requirements map after each merge.
---

# 给项目接入 reqkb

接入后，能查每条需求改了哪些代码、改一个文件会波及哪里，每次合并后还会得到一份新的图谱网页。

完整步骤在 [setup.md](references/setup.md)。先读完它，再按第 1 到第 7 步做。

## 先守住这几条

- **装东西之前先问。** 没有 `reqkb` 时，说明要运行哪条安装命令，用户同意了再装。
- **在新分支上做。** 做完给用户看，不要自己合并，也不要改写历史提交。
- **已经接入过的就在上面改。** 先看有没有 `reqkb.json` 和用到 `zhanglunet/req-code-kb` 的工作流。
- **不猜需求。** 每条 `goal` 都要有仓库里的文档作依据。没有依据的先不写，最后告诉用户。
- **提交里没有需求编号就停下来问。** 没有编号对不上需求，由用户决定以后怎么写。
- **不公开网页。** 图谱网页里有提交标题、文件名和函数名，不要提交进仓库，也不要发布。

## 做到哪里算完

- `reqkb trace` 不再提示图谱文件有对不上的地方；
- 抽查了 3 条需求，文件和 `git log --stat` 一致；
- 工作流和项目说明（`CLAUDE.md` 或 `AGENTS.md`）已经写好，或者说明了为什么跳过；
- 按第 7 步告诉用户结果，并请用户看一遍你归纳的 `goal`。
