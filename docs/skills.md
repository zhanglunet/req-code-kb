# 给 AI 工具装技能

这些技能来自码需知（reqkb，需求代码知识库）。

装好以后不用记命令。在 Claude Code、Cursor 或 Codex 里直接说“改这个接口会影响谁”，它会自己运行 `reqkb` 再回答。

| 技能 | 什么时候用 | 可以这样说 |
| --- | --- | --- |
| `reqkb-impact` | 改代码前查影响 | “改 `save` 这个函数会影响谁？”“这个文件是为哪些需求写的？” |
| `reqkb-chain` | 从接口或表查调用链 | “`POST /posts` 会写哪些表？”“哪些接口在用 `post` 表？” |
| `reqkb-ontology` | 从代码生成本体初稿，用大白话请业务人员确认 | “给这个项目建本体，问我就行，我不懂技术” |
| `reqkb-setup` | 给项目接入图谱 | “给这个项目接入 reqkb” |

## 安装

**技能和命令一起装**，需要 Node.js 18 以上：

```bash
npx reqkb install                     # Claude Code
npx reqkb install --target cursor     # Cursor
npx reqkb install --target codex      # Codex
```

默认装给自己的所有项目，加 `--project` 只装到当前项目。已经有 `reqkb` 命令时不会动它；没有时用 `uv` 或 `pipx` 装，都没有就要有 Python 3.10 以上。
想先看看会改什么，加 `--dry-run`。

下面几种只装技能，`reqkb` 命令要另外装。

**用 `npx skills` 装到更多 AI 工具**，在项目目录里运行，需要 Node.js 22.20 以上：

```bash
npx skills add zhanglunet/req-code-kb
```

它会问装到哪些工具。默认只装到当前项目，加 `-g` 装给自己的所有项目。

**Claude Code 插件**，在 Claude Code 里依次输入：

```text
/plugin marketplace add zhanglunet/req-code-kb
/plugin install reqkb@req-code-kb
```

**Codex 插件**，在终端里运行：

```bash
codex plugin marketplace add zhanglunet/req-code-kb
codex plugin add reqkb@req-code-kb
```

**Cursor 插件**：团队管理员在 Cursor 后台的 Plugins & MCPs 里新建团队市场，填本仓库地址，成员就能在 Cursor 里装。要有团队版；个人用上面的 `npx skills`。

每个工具选一种方式就行，都装会出现两份一样的技能。

**手动安装**：把 [`plugins/reqkb/skills`](../plugins/reqkb/skills) 里的四个文件夹复制到项目的 `.claude/skills/`（Claude Code）或 `.agents/skills/`（Cursor 和 Codex）。

**Claude 网页端**：从 [Releases](https://github.com/zhanglunet/req-code-kb/releases/latest) 下载 zip，在技能页逐个上传。网页端读不到你电脑上的代码，要先让它能访问仓库。

## 技能和 reqkb 命令

技能只是教 AI 怎么用，查询由 `reqkb` 命令完成，它要 Python 3.10 以上。没装时，技能要求 AI 先征得你同意，再用 `pipx` 安装。也可以自己先装好，见[安装](use-in-your-project.md#1-安装)。

`reqkb` 在本地运行，不调用大模型。查到的结果会交给你用的 AI 工具，和它平时读你的代码一样。

想直接点名用某个技能，在 Claude Code 里输入 `/reqkb-impact`；装的是插件时，输入 `/reqkb:reqkb-impact`。

## 更新和卸载

| | `npx reqkb` | `npx skills` | Claude Code 插件 |
| --- | --- | --- | --- |
| 更新 | `npx reqkb@latest install` | `npx skills update` | `/plugin marketplace update req-code-kb` |
| 卸载 | `npx reqkb uninstall` | `npx skills remove` | `/plugin uninstall reqkb@req-code-kb` |

用 `npx reqkb` 更新和卸载时，`--target` 和 `--project` 要和安装时一样。
更新技能不会更新命令。更新命令用 `pipx upgrade reqkb`，用 `uv` 装的是 `uv tool upgrade reqkb`。

## 和写进 CLAUDE.md 的区别

[接入](for-ai.md)时会在 `CLAUDE.md` 或 `AGENTS.md` 里写一段“改代码之前先查”。那一段每次都会读到，对项目里的每个人都有效；技能是 AI 判断需要时才读，换个项目也能用。两个可以一起用。
