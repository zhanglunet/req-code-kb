# 七种使用方式

码需知（`reqkb`）可以由人用，也可以由 AI 工具或别的系统用。底子都是同一个命令行工具，查出来的关系一样。
只想马上试一下，把[给 agent 的快速上手](agent.md)发给 AI 工具就行。

| 方式 | 适合谁 | 怎么开始 | 要知道的 |
| --- | --- | --- | --- |
| [命令行](use-in-your-project.md) | 开发人员，能运行命令的 AI 工具 | `reqkb impact` | 查最近一次提交，没提交的改动不算 |
| [AI 技能](skills.md) | 用 Claude Code、Cursor 或 Codex 的人 | `npx reqkb install` | 命令一起装好，用平常的话提问 |
| [Claude Code 插件](skills.md#安装) | 只用 Claude Code 的人 | `/plugin install` | 只装技能，命令要另外装。和 AI 技能选一种 |
| [项目说明文件](for-ai.md) | 整个团队的 AI 工具 | 写一句“改代码前先查” | 每个人的 AI 都会读到，各自的电脑要装命令 |
| [MCP 服务](mcp.md) | 支持 MCP 的 AI 工具，没有源码也能查 | `reqkb mcp` | 只查导出的版本，看不到没上线的改动。**没有登录控制** |
| [数据文件](facts.md) | 别的系统、图数据库、脚本 | `reqkb export` | 不含源码，但有文件名、表名和提交标题 |
| [网页](trace.md) | 不装东西的人，例如业务同事 | `reqkb trace` | 一个网页文件，用浏览器打开。里面有内部信息，不要发到公司外面 |

## 完整的命令

**命令行**，例子里的名字换成项目里真实的：

```bash
pipx install "reqkb[languages]"            # 装一次
reqkb impact src/app/models.py             # 改这个文件会影响谁
reqkb impact src/app/models.py --json      # 给程序读
```

**AI 技能**，装好后直接问“改这个接口会影响谁”。Cursor 或 Codex 在后面加 `--target cursor` 或 `--target codex`：

```bash
npx reqkb install
```

**Claude Code 插件**，在 Claude Code 里依次输入，`reqkb` 命令照上面另外装：

```text
/plugin marketplace add zhanglunet/req-code-kb
/plugin install reqkb@req-code-kb
```

**项目说明文件**，加进 `CLAUDE.md` 或 `AGENTS.md`。更完整的写法见[给 AI 的接入说明](for-ai.md)第 6 步：

```text
改一个文件之前，先运行 `reqkb impact <文件路径> --json`，看它为哪些需求改过、谁在用它。没列出来不等于没有。
```

**数据文件**，每次上线后导出一份，每行一条 JSON，写明出处：

```bash
reqkb export --system shop --release 1.0 --commit <上线的提交号> --out releases/shop-1.0.jsonl
```

**MCP 服务**，读上面导出的文件，需要 Python 3.11 以上。多人共用要放在有登录的网关后面，设置见[用 MCP 查](mcp.md)：

```bash
pipx install --force "reqkb[languages,mcp]"     # 已经装过命令的，会重装一次
reqkb mcp --store releases
```

**网页**，生成后把文件发给对方：

```bash
reqkb trace --out map.html
```

## 怎么选

- **自己在改代码**：装 AI 技能，最省事。不用 AI 工具，就用命令行。
- **想让团队的 AI 每次都先查**：再写进项目说明文件。
- **没有源码，或要查已上线的版本**：用 MCP 服务。它读的就是导出的数据文件，每次上线后导出一份。要按“订单”这类业务名称问，导出时加 `--ontology`，见[用 MCP 查](mcp.md#按业务名称查)。
- **接到自己的平台**：读数据文件，或在脚本里运行命令并加 `--json`。
- **给业务同事看**：发网页，或[合并后自动更新](use-in-your-project.md)。

## 目前没有的

没有普通的网络接口（REST API）、在线托管的服务和编辑器插件。

不管用哪种方式，**没有查到不等于没有**，按名字动态调用的代码都看不出来。
