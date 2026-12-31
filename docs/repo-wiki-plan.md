# 用码需知搭建类 DeepWiki 的可核验开源代码百科

把任意 GitHub 公开仓库变成类似 DeepWiki 的分章文档站，但多出三样东西：**可交互的业务对象与调用链图谱**、**构建期自动核验的源码出处**、以及**给 AI Agent 直接读取的 `llms.txt` 与只读 MCP**。

> 状态：阶段 1 样板与阶段 2 的第一批（30 个项目）已完成，R2 存储和每周跟进已启用。还没有接入 LLM Key：新增 16 个项目的介绍、数据表业务名和流程解读由 AI 直接写好，随仓库保存。竞品调研见 GitHub Issue #113。

## 一、定位与差异化

行业调研表明，面向开发者的“纯 LLM 整仓 Wiki”已经高度同质化（DeepWiki、Google Code Wiki、Zread、OpenDeepWiki、CodeWiki 都在做）。用码需知做公开代码百科站，不跟别人比“谁生成的文案更长”，而是占住三个空白点：

1. **双视图联动（文档 + 图谱）**：左侧按 DeepWiki 习惯提供 6 章叙事目录，正文中直接嵌入静态算出来的三维/平面分层图谱、Mermaid 架构图与调用链图，点击任意节点可跳源码或全量图谱。
2. **严格区分「源码事实」与「业务解读」**：`源码事实` 由 `reqkb export` 静态解析代码和 Git 历史得出，零大模型依赖，带固定提交的 `文件:行号` 链接，不确定之处显式标为“可能”或“未知”；`业务解读` 由 AI 或人工基于图谱事实整理成可读中文，**构建期必须通过核验**——里面提到的目录、文件、数据表、入口 ID 如果在图谱里找不到，构建直接失败。
3. **人看网页，Agent 连同一份事实**：每个项目自动生成面向大模型的 `llms.txt` 与可粘贴的排查提示词；阶段 2 起同时提供公开只读 [MCP](mcp.md)，Agent 查影响面不必整篇吞 Wiki 文本。

## 二、三阶段系统架构

阶段 1 完全零后端，复用现有 Cloudflare Pages；阶段 2 把图谱和 Wiki 产物迁出 Git 仓库存进 Cloudflare R2；阶段 3 用 Cloudflare Workers 接管 `/<owner>/<repo>` 动态路由与按需构建队列。

```mermaid
flowchart TB
  User["浏览器访客 / AI Agent"] --> Edge["Cloudflare Workers 边缘路由<br/>/&lt;owner&gt;/&lt;repo&gt; · llms.txt · 只读 MCP"]
  Edge -->|"命中 commit 缓存"| R2["Cloudflare R2 对象存储<br/>graph.json · wiki.json · HTML · llms.txt"]
  Edge -->|"未收录 / 新提交"| State["D1 / KV 任务状态与限流配额"]
  State --> Queue["异步构建流水线<br/>阶段 2: GitHub Actions 批处理<br/>阶段 3: 容器 Worker 队列"]
  Queue --> Clone["git clone 公开仓库（固定 SHA）"]
  Clone --> Export["reqkb export<br/>零 LLM 静态图谱与事实"]
  Export --> Gen["wiki_gen.py（外挂 LLM）<br/>生成 6 章业务解读覆盖层"]
  Gen --> Verify["verify_overlay 核验器<br/>校验全部目录/文件/表/入口引用"]
  Verify --> Build["sitegen 产出静态页与 llms.txt"]
  Build --> R2
```

## 三、图谱驱动的 Wiki 生成与核验流水线

为保持 `reqkb` 核心引擎“默认零依赖、不内置大模型调用”的原则，大模型写作只作为外挂生成脚本运行（延续 [调用链说明](chain.md) 与 [导出事实](facts.md) 的分工）：

1. **固定 6 章结构**：
   - `01` 项目总览（一句话定位、工作闭环、角色阅读入口、静态规模指标、直接依赖）
   - `02` 系统架构与模块地图（分层职责、三维/平面分层图谱、Mermaid 架构图、高频目录表）
   - `03` 核心业务对象与数据模型（按领域归组业务中文名与数据表、可搜索全量表目录、读写入口数与关联 PR）
   - `04` 入口目录与关键调用链（精选核心链路 Mermaid 图 + 步骤明细表 + 可筛选全部入口分组）
   - `05` 历史演化与改动风险点（图谱统计的高风险节点提醒、变更最广 PR/issue、高频修改文件、动态/未知边界）
   - `06` 给 AI Agent 的用法（项目专属 `llms.txt`、即贴即用提示词、`reqkb` 命令样例）
2. **构建期静态核验**：每次建站前对每份 `site/wiki/<project>.json` 执行 `verify_overlay(graph, overlay)`，逐条校验引用的目录前缀、关键文件、数据表与入口 ID 是否真实存在于该项目的 `graph.json`。任何幻觉路径或过期表名都会直接报错拦截。
3. **多语言分层覆盖**：
   - **第一梯队（Python / TypeScript / JavaScript / Java）**：输出码需知独有的完整链路（入口 → 函数 → SQL/ORM → 数据表）与业务对象分层图。
   - **第二梯队（Go / Rust / C / C++ 等）**：后续借助 Tree-sitter 抽取目录、文件依赖与符号，生成通用架构百科，明确标注暂无表级追踪能力。

## 四、域名、模型选型、成本预算与风控

### 域名与 URL 形态
- **阶段 1**：复用现有域名 `https://req-code-kb.pages.dev/wiki/`，零额外配置。
- **阶段 2–3**：接入独立短域名，支持与 DeepWiki 一致的 URL 替换习惯——把 GitHub 仓库地址的域名换成百科域名即可直达 `/<owner>/<repo>`。

### 模型选型（按仓库生成一次，按 commit 复用）

因为先由 `reqkb export` 把源码压成结构化图谱（接口、函数、表、依赖、PR 热点），LLM 不必通读整仓，只需读取压缩证据包与少量代表文件，token 成本大幅低于整仓直喂：

| 档位 | 代表模型 | 预估单仓成本 | 适用范围 |
| --- | --- | --- | --- |
| 经济批量档 | DeepSeek / Gemini Flash 同级 | $0.03 – $0.12 | 阶段 2–3 批量预索引、普通公开仓库 |
| 精品样板档 | Claude Sonnet / Gemini Pro 同级 | $0.30 – $0.80 | 首页推荐样板仓、复杂大型项目 |

### 三阶段月度成本估算

| 阶段 | 存储与托管 | 模型生成成本 | 预计月支出 |
| --- | --- | --- | --- |
| **阶段 1（当前样板）** | Cloudflare Pages 免费额度 | 离线手写/核验 2 个样板 | **$0** |
| **阶段 2（预索引 100–300 仓）** | Cloudflare R2 免费/低额档 + GitHub Actions | 一次性批量生成约 $15 – $40 | **$0 – $5 / 月**（不含一次性生成） |
| **阶段 3（开放按需建站）** | Workers + R2 + D1/KV + 构建队列 | 按日配额上限控制，不开免费在线问答 | **$20 – $50 / 月** |

> 降本策略：前期不提供易被刷爆账单的“免费在线流式聊天”，而是提供 **站内全文检索 + 公开只读 MCP（用户用自己的 AI 工具免费连）+ 一键复制证据提示词**；后续如需页面内问答，可优先支持用户自带 API Key（BYOK）。

### 风控与合规边界
- 仅收录 **公开仓库**，不保存源码正文，仅保存结构化事实、位置索引和中文解读，所有源码位置跳转回 GitHub 固定提交，保留原项目许可证。
- 按 `owner/repo + commit_sha` 缓存去重；限制单仓大小、文件数上限、构建超时，并对按需索引接口加 IP 限流与每日总量熔断。
- 业务中文名与解读统一标注为“业务解读（需结合代码核对）”，未解析到的动态调用与反射显式标为“未知/可能”。

## 五、三阶段里程碑与验收标准

| 阶段 | 核心交付 | 验收标准 |
| --- | --- | --- |
| **阶段 1：样板验证**（已上线） | `/wiki/` 门户、三栏阅读器、三维/平面分层图谱、Mermaid 调用链、`healthchecks` 与 `mealie` 两份核验样板、每项目 `llms.txt` | 构建期出处核验 100% 通过；`tests/test_site.py` 全绿；PC/移动端无溢出 |
| **阶段 2：批量化与 R2 外置**（进行中） | 已落地：[`tools/wiki_gen.py`](../tools/wiki_gen.py)（30/30 核验通过）、[`tools/wiki_r2.py`](../tools/wiki_r2.py) 增量 diff/merge 与原子上传序、[`tools/wiki_batch.py`](../tools/wiki_batch.py) + [`tools/wiki_catalog.json`](../tools/wiki_catalog.json)、Cloudflare Pages Functions 边缘代理（[`site/r2_edge.js`](../site/r2_edge.js)）及门户按清单渐进融合、[`.github/workflows/wiki-batch.yml`](../.github/workflows/wiki-batch.yml)。待办：扩至 100–300 个热门仓库、公开只读 MCP | 新增仓库无需手改 HTML 即可自动生成并核验；Git 仓库体积停止随项目数膨胀 |
| **阶段 3：按需建站 `/<owner>/<repo>`** | Workers 动态路由、异步索引队列、D1/KV 状态追踪、配额限流与可选 BYOK 问答 | 访问未收录仓库可排队生成并在完成后秒开；有完善的超时、缓存和每日配额熔断 |

### R2 接入与 GitHub Secrets 启用清单

在 Cloudflare 与 GitHub 仓库完成以下配置后，边缘代理和定时批处理即可直接切换为线上 R2 托管（未配置前站内全部回退到静态文件，零副作用）：

- **Cloudflare R2 桶与绑定**：创建桶 `req-code-kb-wiki`，在 Pages 控制台 `Settings → Bindings → R2 bucket` 添加绑定变量 `WIKI_R2` 指向该桶（本地调试可用 [`site/r2/wrangler.example.toml`](../site/r2/wrangler.example.toml)，切勿在建桶前将其重命名为根目录 `wrangler.toml`）。
- **GitHub Repository Variables**：`WIKI_R2_BUCKET`（桶名）、`WIKI_R2_PUBLIC_BASE`（R2 只读公共地址，供增量对比拉取 `manifest.json` / `wiki-manifest.json`）、可选 `WIKI_LLM_BASE_URL` 与 `WIKI_LLM_MODEL`。
- **GitHub Repository Secrets**：`CLOUDFLARE_API_TOKEN`（具备 R2 写权限）、`CLOUDFLARE_ACCOUNT_ID`，以及可选 `WIKI_LLM_API_KEY`（缺省时 `--fallback-draft` 自动回退为确定性草稿）。

### 每周跟进上游新代码

[`wiki-batch`](../.github/workflows/wiki-batch.yml) 每周一北京时间 11:00 查各项目默认分支的最新提交，和 R2 里的不同才重建并上传。手动运行时默认也取最新提交；关掉 `follow_upstream` 则按仓库里固定的提交重建，会把已经跟进的百科退回旧版本。

- **固定的提交不变**：`tools/selfeval/repos.json` 里的提交同时用于自我评测和随仓库发布的 `site/graph/`，跟进只改 R2 里的内容，不改这些文件，评测分数前后可比。
- **会更新**：图谱数据（入口、函数、数据表、PR、依赖库）、源码链接、统计数字、调用链图、`llms.txt`；自动生成的 12 个项目的分层、业务域、精选调用链和风险点也按新代码重算。
- **不会更新**：每个项目的介绍（`site/graph/about.json`）、数据表的中文业务名（`site/graph/names/`，新表先显示原名）、healthchecks 和 mealie 的精编解读、第一批新增 16 个项目由 AI 写好的解读（`site/wiki/` 里 `source` 为 `curated` 或 `llm` 的）。这些解读里引用的文件、表或入口在新代码中没有了，就从页面去掉，并在运行记录里给出警告；文字本身要人来改。
- **只随网站部署更新**：`/graph/` 首页的总数和跨项目搜索用的 `index.json`，仍是 `site/graph/` 的版本，可能搜不到新增的接口和表。
- 某个项目查不到最新提交或构建失败时，它保持线上现有版本，其他项目照常更新。

### 增加一批项目时怎么把关

第一批试了 40 多个候选，留下 16 个。每个候选先生成图谱，再检查这几项，有一项不过就不收：

1. **接口有没有漏**：不用码需知，另外按源码里的注解、装饰器或路由文件数一遍，和图谱对比。
2. **表有没有认错**：核心业务表要在，查询里的临时名字、界面文字不能被当成表。
3. **影响范围有没有用**：看“只读接口平均会写几张表”。正常项目接近 0 到 1；Zulip 有 75 张，等于每个接口都牵连所有表，没有参考价值。
4. **许可证**：只收常见开源许可证，不收带额外商用限制的。
5. **精选调用链**：对照源码逐条读过，再写解读。

第一批被淘汰的项目和原因，也是码需知以后可以改进的地方：

| 项目 | 原因 |
| --- | --- |
| RomM、FlaskBB | 路由包在项目自己的函数里注册，接口大多认不出 |
| Superset | 接口多由框架生成，估计认不全，没有细查 |
| Redash | 接口的路径认不出 |
| Reactive Resume | 用 oRPC，接口不是普通的网址路由 |
| Label Studio、Flagsmith、jumpserver | 缺核心数据表 |
| DefectDojo | 表名认错 |
| Halo、changedetection.io、LNbits | 数据不在能识别的数据表里 |
| MoviePilot | 图谱里的名字大多是动态的 |
| Zulip | 几乎所有表都被算到每个接口上 |
| InvenTree | 移动库存、采购收货等核心操作没有显示写了哪些表（写入藏在 Django REST framework 序列化类自己的 `save` 里） |
| NetBox | 用装饰器登记的网页（`register_model_view`）认不出，网页端的增删改大多缺失 |
| librephotos | 约五分之一的修改接口没有显示写了哪些表 |
| Docmost | 同一张表因为驼峰和下划线两种写法被算成两张 |
| MaxKB | 一张数据表都没认出来 |
| Spring PetClinic | 新增宠物、预约只显示写了主人表（JPA 级联保存没有算进去） |
| DolphinScheduler | 导出时程序出错 |
| Polar、ruoyi-vue-pro | 项目太大，分析没有在合理时间内完成，没有继续查 |
| Dify、Open WebUI、novu、formbricks、dub、ThingsBoard | 许可证带额外限制，或不是常见的开源许可证 |

新项目写在 `site/graph/more.json`，图谱放在 `site/graph/`，这样 `/graph/`、跨项目搜索和百科里的链接都能用。每个项目约 0.1 到 3 MB；到 100 个以上时要改成只存在 R2，不再放进仓库。

### 阶段 2 工具命令速查

```bash
# 批量生成缺失的百科覆盖层（零 LLM 确定性草稿），并核验全部覆盖层
python3 tools/wiki_gen.py --all --skip-existing
python3 tools/wiki_gen.py --verify-all

# 导出某项目的精简证据包与 Token 成本估算；接入 OpenAI 兼容接口润色并强制核验
python3 tools/wiki_gen.py --project linkding --emit-prompt
python3 tools/wiki_gen.py --project linkding --mode llm --fallback-draft

# 批处理隔离构建与增量 R2 同步演练（不修改仓库内 site/graph 与 site/wiki）
python3 tools/wiki_batch.py plan --source site --projects linkding,umami --limit 2
python3 tools/wiki_batch.py build --source site --project linkding --reuse-site-graph --work-dir /tmp/batch/w1
python3 tools/wiki_batch.py plan --source site --resolve-head        # 查各项目最新提交
python3 tools/wiki_batch.py build --source site --project linkding --commit <完整提交号> --work-dir /tmp/batch/w2
python3 tools/wiki_batch.py merge-publish --bundles-dir /tmp/batch --out /tmp/batch/merged --bucket req-code-kb-wiki --dry-run
python3 tools/wiki_r2.py diff --bundle /tmp/batch/merged --remote-manifest /tmp/batch/merged/manifest.json
```

## 六、相关模块与文档

- [导出事实（`reqkb export`）](facts.md) · [调用链（`reqkb chain`）](chain.md) · [业务名称（`ontology`）](ontology.md) · [只读 MCP（`reqkb mcp`）](mcp.md)
- 图谱采集脚本：[`tools/site_graph.py`](../tools/site_graph.py)
- 百科批量生成与核验器：[`tools/wiki_gen.py`](../tools/wiki_gen.py)
- 批处理清单与编排脚本：[`tools/wiki_catalog.json`](../tools/wiki_catalog.json) · [`tools/wiki_batch.py`](../tools/wiki_batch.py)
- R2 增量打包与上传脚本：[`tools/wiki_r2.py`](../tools/wiki_r2.py) · [`.github/workflows/wiki-batch.yml`](../.github/workflows/wiki-batch.yml)
- 边缘 R2 代理与配置样例：[`site/r2_edge.js`](../site/r2_edge.js) · [`site/r2/wrangler.example.toml`](../site/r2/wrangler.example.toml)
- 百科渲染与核验器：[`site/wiki.py`](../site/wiki.py)
