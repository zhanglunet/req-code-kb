# 码需知 reqkb

全称“需求代码知识库”。装好以后，直接对 Claude Code、Cursor 或 Codex 说“改这个接口会影响谁”，它会自己去查再回答。
在本地运行，不调用大模型，不上传代码。

Agent skills and the `reqkb` command: which code each requirement changed, and what a change affects.

## 安装

需要 Node.js 18 以上。电脑上有 `uv` 或 `pipx` 就用它装命令，都没有时要有 Python 3.10 以上。

```bash
npx reqkb install                     # 装给 Claude Code
npx reqkb install --target cursor     # 或 codex、agents
```

它做两件事：把三个技能放进 AI 工具的技能目录；电脑上还没有 `reqkb` 命令时，从 PyPI 装好。

| 选项 | 作用 |
| --- | --- |
| `--project [目录]` | 只装到这个项目，不写目录就是当前目录 |
| `--skills-only` | 只装技能，不装命令 |
| `--force` | 覆盖不是它装的同名技能 |
| `--dry-run` | 只说会做什么，不改任何文件 |

更新技能：运行 `npx reqkb@latest install`，选项和安装时一样。更新命令：`uv tool upgrade reqkb` 或 `pipx upgrade reqkb`。
卸载技能：`npx reqkb uninstall`，选项和安装时一样。

- [三个技能分别做什么](https://github.com/zhanglunet/req-code-kb/blob/main/docs/skills.md)
- [网站和在线演示](https://req-code-kb.pages.dev)
