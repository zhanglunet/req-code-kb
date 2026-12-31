# 码需知 · req-code-kb

<a href="https://req-code-kb.pages.dev/">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/hero-dark.png">
    <img src="docs/brand/hero-light.png" alt="码需知：改系统之前，先看清会牵连到谁。三维图从上到下四层：需求、业务对象、数据表、页面和接口，连线表示它们之间的关系">
  </picture>
</a>

点图片打开网站，图可以转动，也可以点着看。例子是公开项目 microblog。

**码需知**，全称**需求代码知识库**，英文名 **reqkb**（Requirement Code Knowledge Base），也是命令名。

Requirement-driven code knowledge base: build a **minimal complete
context** KB per requirement, from code, requirement docs and chat
groups. No whole-repo dumping.

做一道菜只备齐这道菜要用的料，不把整个菜市场搬进厨房：一个需求
进来，只给它建最小完备上下文，沉淀成一页“需求知识页”；需求越多，
库越完善；死需求、死代码不用管。

## 三张图看懂需求和代码图谱

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/figure-problem-dark.png">
  <img src="docs/images/figure-problem-light.png" alt="改 failover_audit.py 之前：它为 3 条需求改过，被 3 个代码文件和 8 个测试文件用到">
</picture>

真实例子，来自公开项目 open-free-router，见[完整例子](docs/example-open-free-router.md)。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/figure-usage-dark.png">
  <img src="docs/images/figure-usage-light.png" alt="接入做一次：安装命令、起草 reqkb.json、加 GitHub 工作流、写进项目说明；以后每次改代码：先查、改代码、提交时写需求编号、合并后网页自动更新">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/figure-inside-dark.png">
  <img src="docs/images/figure-inside-light.png" alt="从 Git 提交、源代码和 reqkb.json 算出图谱，再用 reqkb impact 和 reqkb trace 查看">
</picture>

“谁在用谁”支持 Python、Java、TypeScript 和 JavaScript，按名字动态调用的看不出来，见[判断规则](docs/trace.md)。

## 让 AI 帮你接入

**马上试一下。** 在你的项目里打开 Claude Code、Cursor 或 Codex，把这句话发给它。它会自己装好再查，不改你的项目：

```text
请读 https://req-code-kb.pages.dev/agent.md ，装好 reqkb，再在当前项目里挑一个功能，告诉我改它会影响谁。
```

**接入整个项目。** 把这段话发给它，以后就能查每条需求改了哪些代码、改一个文件会波及哪里：

```text
请读 https://raw.githubusercontent.com/zhanglunet/req-code-kb/main/docs/for-ai.md ，
按里面的步骤给当前项目接入需求和代码图谱。
改动放在新分支里，先给我看，不要直接合并。
```

想自己动手，见[在你的项目里用](docs/use-in-your-project.md)。

## 装成 AI 技能

运行一次，技能和 `reqkb` 命令就都装好了。以后直接对 Claude Code 说“改这个接口会影响谁”，它会自己去查：

```bash
npx reqkb install
```

装给 Cursor 或 Codex，在后面加 `--target cursor` 或 `--target codex`。

有四个技能：改代码前查影响、从接口或表查调用链、建本体并请业务人员确认、给项目接入。只装技能、装成插件、更新和卸载，见[给 AI 工具装技能](docs/skills.md)。

## 快速开始

默认流程只用 Python 标准库（Python 3.10+）。在本仓库目录里可以直接用 `python -m reqkb`；
想在别的项目里用，先装成命令，见[在你的项目里用](docs/use-in-your-project.md)：

```bash
pipx install reqkb
```

```bash
# 1. 给一个需求建最小上下文并沉淀成知识页
python -m reqkb build --repo <仓库路径或 URL> --req examples/click-req-3896.md --yes

# 2. 拿新需求问知识库（只检索 + 拼提示词，不调大模型）
python -m reqkb ask --kb kb --q "CliRunner.invoke 怎么传 context 设置？"

# 3. 盲测验收（先按 tests/test_blind.py 准备三个历史版本）
python3 tests/test_blind.py
```

## 目前支持的语言

默认用 Python 的 `ast` 解析 `.py`，并按小节索引 Markdown。需要 Java、JS、TypeScript、
Shell 或 SQL 时，安装可选的 Tree-sitter 解析器，再为 `build` 或 `eval` 选择语言。
可以重复使用 `--language`。

`build` 和 `eval` 会在标准错误中按语言提示跳过的代码文件数，并给出对应
的启用参数。显式启用的解析器缺失时，命令报告受影响的扩展名并停止。

```bash
python3 -m pip install -r requirements-treesitter.txt
python3 -m reqkb build --repo <仓库路径或 URL> --req <需求文档.md> --yes \
  --language java --language javascript --language typescript --language bash --language sql
python3 tests/test_multilang.py
```

| 语言 | 文件 | 索引内容 |
| --- | --- | --- |
| JavaScript | `.js`、`.jsx`、`.mjs`、`.cjs` | 函数、类、常量、导入和可静态识别的调用。跳过压缩版 `*.min.*` |
| TypeScript | `.ts`、`.tsx`、`.mts`、`.cts`，`.vue` 里的脚本 | 同上，另有接口、类型和枚举 |
| Java | `.java` | 类、接口、枚举、记录类、注解、方法和可静态识别的调用 |
| Bash | `.sh`、`.bash` | 函数、`source` 引用和可静态识别的命令调用 |
| SQL | `.sql` | 语句、表、视图、函数、存储过程和可静态识别的函数调用 |

这些代码文件按语法结构提取候选片段。调用图按语言和名称连接静态调用，
动态派发和 SQL 方言的专有语法可能只能获得部分结果。

想查整个仓库有哪些函数、命令、文档小节和测试，每个测试用到了什么，以及哪些文件没覆盖到，见
[原子索引](docs/atom-index.md)。想在给定篇幅内拿到某个函数或命令的代码、调用、测试和文档，见
[带证据的查询](docs/evidence.md)；不知道名称时，可以先用一句话
[按意图查找](docs/evidence.md#按意图查找)。哪些有测试或人工审核作依据、哪些还要人核对，见
[验证状态与待核队列](docs/verification.md)。

## 需求和代码图谱

想查一条做完的需求改了哪些代码、改一个文件会波及哪里，用 `reqkb impact` 和 `reqkb trace`：

- [在你的项目里用](docs/use-in-your-project.md)：安装、查询、写图谱文件、合并后自动更新网页
- [七种使用方式](docs/ways.md)：命令行、AI 技能、插件、项目说明文件、MCP、数据文件和网页，各适合谁
- [给 agent 的快速上手](docs/agent.md)：一页说清怎么装、怎么查、怎么回答
- [给 AI 的接入说明](docs/for-ai.md)：让 Claude Code 等 AI 工具自己完成接入，并在改代码前先查
- [例子：open-free-router](docs/example-open-free-router.md)：一个真实项目接入后看到了什么
- [需求和代码互查](docs/trace.md)：图谱文件的规则，以及怎么判断

## 调用链

网站的后端可以从一个接口查到它经过的函数、执行的 SQL 和读写的表，每一步都有文件和行号，也能从一张表反查接口。
前端用 React、Vue 或 Next.js 写时，还能[从页面和按钮查起](docs/chain.md#前端)，经过它们发出的请求一直到表。
支持 Python（Flask、FastAPI、Django），Java（Spring，表认 MyBatis 和 JPA），以及 TypeScript 和 JavaScript（Hono、Express、NestJS、Next.js 等，
也包括不用框架、自己判断路径的）。Python 以外的要[先启用](docs/chain.md#别的语言)。定时任务、后台任务、消息消费和命令也能作为起点。提交写了需求编号的，还能看到一条需求影响哪些接口和表：

```bash
reqkb chain "POST /posts"        # 在命令行里看
reqkb chain --out chain.html     # 生成可以点开的网页
reqkb impact PRD-31              # 一条需求涉及的接口和表
```

用法、判断规则、查不到什么和准确程度，见[调用链](docs/chain.md)。

想让业务同事也看懂一个接口做了什么，可以把调用链画成流程图，再让你自己的 AI 工具写成平常的话。每一条说明都带文件和行号，`reqkb` 会核对它们是不是真的存在、有没有过期：

```bash
reqkb flow "POST /posts"                          # 流程图，Mermaid 格式
reqkb explain "POST /posts" --out material.md     # 给 AI 工具写说明用的材料和要求
reqkb explain --check posts.md                    # 核对写好的说明
```

做法和三份样例见[流程图和业务说明](docs/flow.md)。

项目里有 [ontology-core](https://github.com/zhanglunet/ontology-core) 格式的 `ontology/` 目录时，还能直接用业务名称查，例如 `reqkb impact 订单`，
见[按业务对象查](docs/ontology.md)。还没有这个目录时，`reqkb ontology` 可以从代码写出一份初稿，并附带一个网页，业务人员不懂技术也能填，填完再写回初稿。

## 给别的系统用

每次上线后，可以把这个版本的接口、函数、表、需求和它们的关系导出成一个 JSON Lines 文件，每条带编号、出处和可信程度，不含源码：

```bash
reqkb export --system shop --release 2027.01.1 --commit <实际上线的提交>
```

格式和规则见[发布包](docs/facts.md)。

智能体可以用只读的 MCP 服务直接查这些发布包，不需要源码，见[用 MCP 查已上线版本](docs/mcp.md)：

```bash
reqkb mcp --store <存放发布包的目录>
```

导出时加上 `--ontology`，就能用“订单”这类[业务名称](docs/ontology.md)问，不用先知道表名。业务名称默认不写进发布包。

## 准不准

用 20 个开源项目自动打分，标准答案来自这些项目自己的测试和编译器。怎么跑、目前多少分，见[自我评测](docs/self-eval.md)，每轮的变化见[评测页](https://req-code-kb.pages.dev/evaluation/)。

网站上也能看这些文档：<https://req-code-kb.pages.dev/docs/>，还有可以直接查的[在线演示](https://req-code-kb.pages.dev/demo/)。

## 它怎么做

1. **解析**：Python 用标准库 `ast` 抽取符号和调用。启用其他语言时使用
   Tree-sitter，Markdown 按文本和小节索引。
2. **排序**：调用关系构图 + PageRank（像论文引用一样，越多人
   调用的函数越重要）。思路借鉴 Aider repo map，代码是自己写的。
3. **检索**：需求文档反引号里的标识符当种子 + TF-IDF（FDE 机器人
   同款做法）；1 跳邻居必进，2 跳按 PageRank 筛；需求有真正的标题
   时，再按标题补 3 个文件，并从提交历史里找说法相近的旧改动，补上
   它们改过的最多 3 个文件（`--no-history` 关闭）；默认 8000 tokens
   预算，超了从低往高砍；单文件最多 5 个片段、1200 tokens。
4. **沉淀**：人确认候选清单后才入库（`--yes` 跳过确认）；每页固定
   结构：需求原文、相关文件 / 函数（带 `文件:行号` 链接）、未覆盖、调用链
   Mermaid 图、群消息佐证、验收清单；重叠的文件只存一份，多需求
   共享（见 `kb/index.json` 的 `shared_with`）。每页旁同步生成同名
   `.jsonl` 上下文清单（meta + 每文件一行，含入选原因
   seed/neighbor/title/history/doc 与 token 数），供 agent 工具直接消费。
   “未覆盖”写明这页的盲区：需求里的标识符和英文词，有多少能在选出的
   文件里找到，找不到的有哪些、仓库里先看哪个文件（最多列 10 个，
   清单 meta 行的 `coverage`、`uncovered`、`uncovered_total` 是同一组数）。
   它只提示，不改变选出的文件；中文描述没有分词，不参与计算。
5. **问答**：TF-IDF 取 Top-5 片段带出处，拼成提示词打印出来——MVP
   不内置大模型调用，现场把提示词贴给模型问一句。

飞书群消息是第三路来源：群消息导出成 JSON（`--messages`），只索引
与需求关键词相关的片段，不整群倒灌。`examples/feishu-sample.json`
是虚构的格式样本。

## 盲测验收（已跑通）

盲测使用 pallets/click 的三个已合并 PR。检索时只输入需求描述，并使用
改动前的源码。检索结束后与真实改动文件对照。历史版本的准备命令见
[`tests/test_blind.py`](tests/test_blind.py)，完整运行会报告三个用例。

| 用例 | 输出 | 命中 |
|---|---|---|
| click #3896（给 `CliRunner.invoke` 加 `context_settings`） | 10 个文件，7181 tokens | 4/5，含 `src/click/testing.py` 和 `docs/testing.md` |
| click #3878（`\x04` / `\x1a` 回显为 `^D` / `^Z`） | 10 个文件，5405 tokens | 2/4，含 `src/click/testing.py` |
| click #3902（帮助文本内带连字符的名称保持完整） | 10 个文件，5689 tokens | 4/6，含 `src/click/formatting.py` 和 `src/click/_textwrap.py` |

#3902 将验证范围扩展到帮助文本排版。文件级命中只说明文件进入上下文，
例如命中 `CHANGES.md` 时，改动前的文件还没有该 PR 新增的条目。
详见 [MVP 方案 §10](docs/mvp-plan.md)。

### 多仓库盲测

`tools/blind_bench.py` 用 12 个仓库的 33 个真实 issue 统计召回和精度。
目前平均召回 95.5%、平均精度 15.0%，同样预算下只用 TF-IDF 的召回是
71.2%。成绩先按需求点名的标识符离要改的文件有几跳分开列，看得出改动救的是哪一类。这个数字偏乐观；改动定稿后才运行的 46 个用例召回 83.7%，不看提交历史时是 73.9%。方法、
逐个结果和漏掉的原因见[多仓库盲测](docs/blind-benchmark.md)。

知识页能否帮 AI 改好代码，见[端到端对比](docs/e2e-comparison.md)：两轮共 26 个用例，修好的个数和 token 用量都分不出差别。

## 为什么不整仓倒进去

- SWE-Explore 基准（2026）：上下文效率与修复成功率的相关系数
  Pearson r = +0.95（arXiv:2606.07297）。
- 微软 FastContext（2026）：最小证据让主 Agent token 最多降 60%、
  解决率最多升 5.5%（arXiv:2606.14066；“最多”是 up-to 口径）。

## 许可证与致谢

本项目 MIT。借鉴与引用见 [ATTRIBUTION.md](ATTRIBUTION.md)：
Aider（Apache-2.0，只借算法思路）、spec-kit（MIT，模板结构）、
deepwiki-open（MIT，产品形态）、RepoGraph（ICLR 2025，k-hop 策略）。
SocratiCode 是 AGPL-3.0，只看了思路，没有抄代码、没有当依赖。

## 已知局限

- 检索是 TF-IDF + 调用图，没有向量 embedding。
- “死需求”的判定只做到“90 天零引用标疑似沉寂”，删不删由人定。
