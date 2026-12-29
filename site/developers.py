"""The page for developers (developers/): what reqkb does, how to install it,
what to trust. The knowledge pages and the prompt for AI tools are passed in
by sitegen.py. Links are written as from the root of the site."""

import html
import json
import re
from pathlib import Path

from figures import figures_html

ROOT = Path(__file__).resolve().parent.parent
REPO_URL = "https://github.com/zhanglunet/req-code-kb"
DEMO_ENTRY = "POST /follow/<username>"

HERO_FIGURE = (
    '<figure class="hero-fig"><svg viewBox="0 0 420 318" role="img" '
    'aria-label="从提交里的需求编号找到函数，从函数往上找到接口，往下找到数据表">'
    '<defs><marker id="tip" markerWidth="8" markerHeight="8" refX="6" refY="4" orient="auto">'
    '<path d="M0,0L8,4L0,8z" fill="context-stroke"/></marker></defs>'
    '<g class="hf-req"><rect x="14" y="14" width="176" height="62" rx="12"/>'
    '<text x="102" y="40" class="hf-h">需求 PRD-31</text>'
    '<text x="102" y="60" class="hf-s">写在提交标题里的编号</text></g>'
    '<g class="hf-entry"><rect x="230" y="14" width="176" height="62" rx="12"/>'
    '<text x="318" y="40" class="hf-h">接口 · 页面 · 任务</text>'
    '<text x="318" y="60" class="hf-s">POST /reports/export</text></g>'
    '<g class="hf-code"><rect x="105" y="126" width="210" height="66" rx="12"/>'
    '<text x="210" y="153" class="hf-h">你要改的函数</text>'
    '<text x="210" y="174" class="hf-s">src/app/export.py:save</text></g>'
    '<g class="hf-table"><rect x="14" y="242" width="176" height="62" rx="12"/>'
    '<text x="102" y="268" class="hf-h">数据表</text>'
    '<text x="102" y="288" class="hf-s">哪一行读、哪一行写</text></g>'
    '<g class="hf-test"><rect x="230" y="242" width="176" height="62" rx="12"/>'
    '<text x="318" y="268" class="hf-h">用到它的代码和测试</text>'
    '<text x="318" y="288" class="hf-s">改完至少跑这些</text></g>'
    '<path d="M102 76L160 122" class="hf-l-req"/><path d="M318 76L260 122" class="hf-l-entry"/>'
    '<path d="M160 192L102 238" class="hf-l-table"/><path d="M318 242L260 196" class="hf-l-test"/>'
    '<text x="88" y="106" class="hf-s">改过它</text><text x="334" y="106" class="hf-s">会走到它</text>'
    '<text x="88" y="222" class="hf-s">读、写</text><text x="334" y="222" class="hf-s">在用它</text>'
    '</svg></figure>'
)

SECTIONS = (
    ("why", "为什么"), ("overview", "三张图"), ("features", "能做什么"), ("demo", "真实输出"),
    ("ontology", "业务名称"), ("scenarios", "场景"), ("languages", "语言和框架"), ("accuracy", "准不准"), ("rules", "使用规则"),
    ("install", "安装"), ("use", "让 AI 接入"), ("compare", "和搜索对比"), ("faq", "常见问题"),
    ("catalog", "知识页"), ("feedback", "反馈"),
)


def _head(id_: str, title: str, lead: str = "") -> str:
    return f'<h2 id="{id_}">{title}</h2>' + (f'<p class="sub">{lead}</p>' if lead else "")


def _tile(tag: str, kind: str, title: str, text: str, code: str = "") -> str:
    return (f'<div class="tile"><span class="tag t-{kind}">{tag}</span><h3>{title}</h3><p>{text}</p>'
            + (f'<p class="tile-code">{html.escape(code)}</p>' if code else "") + "</div>")


def _table(head: tuple, rows: list[tuple]) -> str:
    return ('<div class="table-wrap"><table><thead><tr>'
            + "".join(f"<th>{cell}</th>" for cell in head) + "</tr></thead><tbody>"
            + "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
            + "</tbody></table></div>")


def _hero() -> str:
    nav = "".join(f'<a href="#{id_}">{name}</a>' for id_, name in SECTIONS)
    badges = ("默认安装零依赖", "不调用大模型", "不上传源码", "不运行你的程序", "每步都有文件和行号",
              "命令行 · 网页 · AI 技能 · MCP")
    return (
        '<section class="hero"><div>'
        '<p class="kicker">给开发人员 · 不写代码的人请看<a href="index.html">首页</a></p>'
        '<h1>码需知 <span>reqkb</span><br>需求代码知识库</h1>'
        '<p class="fullname"><span lang="en">Requirement Code Knowledge Base</span></p>'
        '<p class="lead">改一行代码之前，要先知道它为哪些需求写的、现在被谁用到、会动到哪些接口和表。'
        '这些事通常靠翻提交、全文搜索和问人。reqkb 从 Git 提交和源码里直接算出来，'
        '<b>一条命令列清楚，每一步都写明文件和行号</b>。</p>'
        '<p class="formula">需求 → 提交 → 函数 → 接口 → 数据表</p>'
        '<pre class="install-line"><code>pipx install reqkb</code></pre>'
        '<div class="hero-actions"><a class="btn btn-primary" href="demo/index.html">在线演示</a>'
        '<a class="btn btn-secondary" href="#install">其他安装方式</a>'
        '<a class="btn btn-secondary" href="docs/index.html">使用文档</a></div>'
        '<div class="badges">' + "".join(f'<span class="badge">{b}</span>' for b in badges)
        + f'</div></div>{HERO_FIGURE}</section><nav class="page-nav" aria-label="本页目录">{nav}</nav>')


def _why() -> str:
    return (
        '<section>' + _head("why", "为什么需要它：改代码前的两个盲区")
        + '<div class="grid g3">'
        + _tile("不知道为什么", "stop", "代码在，理由丢了",
                "一个函数前后为三条需求改过。只看现在的代码，看不出哪一行是为了谁，一改就破坏了以前的目的。")
        + _tile("不知道波及谁", "stop", "搜到名字，搜不到影响",
                "全文搜索能找到同名的地方，但看不出哪个接口、哪个定时任务最后会走到这里，又会写哪张表。")
        + _tile("reqkb", "ok", "从提交和源码里算出关系",
                "需求来自提交里的编号，调用关系来自源码分析。都有出处，不靠模型猜；看不清的地方会标出来。")
        + "</div></section>")


def _features() -> str:
    return (
        '<section>' + _head("features", "能做什么", "最常用的是前三项。其余按需要用。")
        + '<div class="grid g3">'
        + _tile("改之前查", "code", "改它会波及哪里",
                "查文件、函数、需求或数据表：为哪些需求改过，被哪些代码和测试用到，会影响哪些接口。",
                "reqkb impact src/app/export.py")
        + _tile("调用链", "entry", "从接口一路查到数据表",
                "逐层列出经过的函数、SQL 和表。也能反过来，从一张表查到所有读写它的接口和任务。",
                'reqkb chain "POST /posts"')
        + _tile("图谱网页", "table", "用一个网页看全局",
                "按业务能力列出需求，标出代码有没有接进程序。单个 HTML 文件，不联网也能打开。",
                "reqkb trace --out map.html")
        + _tile("前端", "entry", "从页面和按钮查起",
                "从 React、Vue、Next.js 的页面，经过它们发出的请求，一直查到后端的接口和表。",
                "reqkb chain --kind page")
        + _tile("自动更新", "table", "合并后网页自己更新",
                "用现成的 GitHub Action，每次合并后重新生成图谱网页，放在运行记录里。",
                "uses: zhanglunet/req-code-kb@main")
        + _tile("给智能体", "req", "让 AI 查已上线的版本",
                "把一个上线版本导出成一个文件，再用只读的 MCP 服务提供查询。文件里不含源码。",
                "reqkb export · reqkb mcp")
        + _tile("业务名称", "req", "说“订单”就能查",
                "项目里有本体（ontology/ 目录）时，直接按业务对象查表、接口、代码和需求。",
                "reqkb impact 订单")
        + _tile("本体初稿", "code", "从代码生成本体初稿",
                "从模型和建表语句写出对象、属性、取值和关系，并列出要人确认的地方。",
                "reqkb ontology --out ontology-draft")
        + _tile("AI 技能", "req", "让 AI 工具自己去查",
                "装进 Claude Code、Cursor 或 Codex，用平常的话提问就行。",
                "npx reqkb install")
        + '</div><p class="sub after">全部命令和判断规则见<a href="docs/index.html">使用文档</a>。</p></section>')


def _demo(demo: dict) -> str:
    answer = next(item for item in demo["items"] if item["name"] == DEMO_ENTRY)["chain"]["text"]
    return (
        '<section>' + _head("demo", "真实输出：“关注”功能动了哪些表",
                            "在公开项目 microblog 上查一个接口，下面是命令的原样输出。"
                            "在线演示里还可以查 healthchecks 和 linkding。")
        + f'<pre><code><span class="c">$ reqkb chain "{html.escape(DEMO_ENTRY)}"</span>\n'
        + html.escape(answer) + '</code></pre>'
        '<div class="hero-actions after"><a class="btn btn-primary" href="demo/index.html">'
        "在线演示：自己查</a>"
        '<a class="btn btn-secondary" href="demo/chain.html">打开它的调用链网页</a>'
        '<a class="btn btn-secondary" href="demo/map.html">打开它的图谱网页</a></div></section>')


ONTOLOGY_COMMANDS = """\
# 1. 从代码写出初稿，不连数据库
reqkb ontology --out ontology-draft

# 2. 照着 ontology-draft/review.md 删掉技术表，补上业务名称：
#    在 mappings.json 里给对象加 "label": "动态"

# 3. 改名为 ontology/ 放进项目，然后按业务名称查
reqkb impact 动态
reqkb chain 动态
reqkb trace --out map.html --chain chain.html   # 两个网页也会写上业务名称"""

# Cut from the draft for microblog; the label is what a person adds.
ONTOLOGY_FILES = """\
// model.json：有哪些对象，各有什么属性和关系
"Post": {
  "attributes": {"body": {"type": "string"}, "timestamp": {"type": "datetime"}, …},
  "relations": {"user": "User"}
}

// mappings.json：对象存在哪张表，业务上叫什么（label 由人补上）
"Post": {"label": "动态", "table": "post", "fields": {"user": "user_id"}}"""

# Part of the real output on microblog, with "动态" as the label of Post.
ONTOLOGY_OUTPUT = """\
业务对象 动态（Post）
存在表 post「动态」（模型 Post，app/models.py:287）
直接读写它的代码：6 处
  app/main/routes.py:54  explore（读）
  …
读写它的接口：10 个
  GET /explore  [读]
  …"""


def _ontology() -> str:
    return (
        '<section>' + _head("ontology", "按业务名称查，从代码生成本体初稿",
                            "业务人员说“动态”，代码里是 post 表。项目里有 ontology/ 目录时，两边就接得起来。"
                            "还没有的话，先从代码生成初稿，再请人确认。")
        + "<h3>长什么样</h3><p>一个文件夹，里面是 JSON 文本文件，格式由 ontology-core 规定。最要紧的是两个，以 microblog 的“动态”为例，有删节：</p>"
        + f"<pre><code>{html.escape(ONTOLOGY_FILES)}</code></pre>"
        '<p class="sub after">初稿里还有 <code>manifest.json</code>（名称和版本）、<code>aliases.json</code>（别的叫法）、'
        "<code>capabilities.json</code>（对外提供的操作）、<code>probes.json</code>（验收问题），"
        "以及给人看的 <code>review.md</code>（要确认的地方和代码出处）。</p>"
        + "<h3>怎么生成</h3>"
        + f"<pre><code>{html.escape(ONTOLOGY_COMMANDS)}</code></pre>"
        + "<h3>怎么调用</h3>"
        + _table(("谁来用", "怎么用"), [
            ("人，在命令行", "<code>reqkb impact 动态</code>、<code>reqkb chain 动态</code>"),
            ("人，在网页", "<code>reqkb trace</code> 生成的两个网页，表名旁边写着业务名称"),
            ("AI 助手", "装好技能后直接问“改动态会影响谁？”"),
            ("脚本和程序", "<code>reqkb impact 动态 --json</code>，<code>kind</code> 是 <code>object</code>"),
            ("AI 工具，用 MCP", "导出时加 <code>--ontology</code>，再问“改动态会影响谁？”。默认不写进发布包"),
        ])
        + '<p class="sub after">在公开项目 microblog 上查“动态”的真实输出，有删节：</p>'
        + f'<pre><code><span class="c">$ reqkb impact 动态</span>\n{html.escape(ONTOLOGY_OUTPUT)}</code></pre>'
        '<p class="sub after"><b>初稿要先删再补。</b>代码用到的每张表都会列出来，其中很多不是业务对象。'
        "没有声明外键、只从联表查询看出来的关系会标“待确认”。"
        "真实的对应关系不要放进公开仓库，可以放在别处，用 <code>--ontology</code> 指明。</p>"
        '<div class="hero-actions after"><a class="btn btn-secondary" href="docs/ontology.html">'
        "文件格式、规则和限制</a></div></section>")


def _scenarios() -> str:
    def scene(title: str, text: str, code: str) -> str:
        return (f'<div class="tile"><h3>{title}</h3><p>{text}</p>'
                f'<p class="tile-code">{html.escape(code)}</p></div>')
    return (
        '<section>' + _head("scenarios", "什么时候用")
        + '<div class="grid g3">'
        + scene("接手一段旧代码", "先看它为哪些需求改过，再决定哪些行为不能动。", "reqkb impact 文件路径")
        + scene("改一个公用函数", "列出会受影响的接口和任务，改完跑列出的测试。", "reqkb impact 函数名")
        + scene("改表、删字段", "从表反查所有读写它的起点，再搜索字段名逐个确认。", "reqkb chain 表名")
        + scene("排查一个接口", "看它经过哪些函数，在哪一行写了哪张表。", 'reqkb chain "方法 路径"')
        + scene("评审一条需求", "看它改了哪些代码，又和哪些需求共用代码。", "reqkb impact 需求编号")
        + scene("让 AI 改代码", "在项目说明里写上“改之前先查”，AI 拿到 JSON 后逐个检查。", "reqkb impact … --json")
        + "</div></section>")


def _languages() -> str:
    return (
        '<section>' + _head("languages", "认得哪些语言和框架",
                            "Python 装好就能用。Java、TypeScript 和 JavaScript 要装带解析器的版本，再在项目里启用。")
        + _table(("", "Python", "Java", "TypeScript 和 JavaScript"), [
            ("接口", "Flask、FastAPI、Django、Django REST framework 的常见写法", "Spring MVC 和 WebFlux",
             "Hono、Express、Koa、Fastify、itty-router、NestJS、Next.js，以及自己判断路径的写法"),
            ("数据表", "SQLAlchemy、SQLModel、Django ORM，代码里直接写的 SQL",
             "MyBatis（XML 和注解）、MyBatis-Plus、JPA、JdbcTemplate",
             "Prisma、Drizzle、TypeORM、MikroORM、Mongoose、Knex、Kysely、Supabase，代码里直接写的 SQL"),
            ("定时和后台任务", "Celery、APScheduler、schedule、RQ、Dramatiq",
             "@Scheduled、Quartz、XXL-JOB，Kafka、RabbitMQ、RocketMQ 等的监听方法",
             "Cloudflare Workers、NestJS、node-cron、node-schedule、croner、BullMQ"),
            ("页面", "没有", "没有", "React Router、Vue Router、Next.js、普通 HTML"),
        ])
        + '<p class="sub after">Go、PHP 等其他语言，只能查一个文件为哪些需求改过。'
        '完整清单见<a href="docs/chain.html">调用链</a>。</p></section>')


def _accuracy() -> str:
    """The table of tools/selfeval: always the scores of this commit."""
    folder = ROOT / "tools" / "selfeval"
    results = json.loads((folder / "results.json").read_text(encoding="utf-8"))
    projects = json.loads((folder / "repos.json").read_text(encoding="utf-8"))

    def rate(name: str, kind: str, key: str) -> float | None:
        count = results[name].get(kind) or {}
        return 100 * count.get(key, 0) / count["real"] if count.get("real") else None

    kinds = (("routes", "found"), ("tables", "sure"), ("calls", "sure"))
    projects = [project for project in projects if project["name"] in results]
    spans = []
    for kind in kinds:
        values = [v for project in projects if (v := rate(project["name"], *kind)) is not None]
        spans.append(f"{min(values):.0f}% 到 {max(values):.0f}%")
    return (
        '<section>' + _head(
            "accuracy", "准不准：用开源项目打分",
            f"{len(projects)} 个开源项目，标准答案来自它们自己的路由表、测试和编译器，不来自 reqkb。")
        + '<div class="grid g3 spans">'
        + "".join(f'<div class="tile"><p class="span-n">{span}</p><p>{text}</p></div>'
                  for span, text in zip(spans, ("的接口能找到", "用到的表能确定地找到", "的函数调用能找到")))
        + '</div><p class="sub after"><b>各项目差别很大，表漏得最多。</b>'
        "所以没列出来只能说“没有查到”，不能说“没有”。</p>"
        '<div class="hero-actions after"><a class="btn btn-secondary" href="evaluation/index.html">'
        "看每个项目的分数、说错的数量和每轮的变化</a></div></section>")


def _rules() -> str:
    rules = (
        ("先查再改。", "改一个文件之前，先运行 <code>reqkb impact</code>。"),
        ("没查到不等于没有。", "删代码、改表之前，再用文本搜索确认一遍。"),
        ("看清标记。", "写着“不一定走到”“可能”的，打开那一行看。"),
        ("提交写上编号。", "标题和分支名里都没有需求编号，就对不上需求。"),
        ("提交之后才查得到。", "查的是最近一次提交，没提交的改动不算。"),
        ("网页别公开。", "调用链网页里有源码，私有项目不要放到公开的地方。"),
    )
    return ('<section>' + _head("rules", "六条使用规则") + '<div class="grid g3">'
            + "".join(f'<div class="rule"><span class="n">{i}</span><p><b>{head}</b>{text}</p></div>'
                      for i, (head, text) in enumerate(rules, 1)) + "</div></section>")


def _install() -> str:
    # One entry for each way to install: id, tab, what it is for, commands.
    ways = (
        ("python", "只有 Python", "需要 Python 3.10 以上，没有其他依赖。",
         "pipx install reqkb\n\n# 在项目目录里试一下\nreqkb impact <文件路径>"),
        ("typescript", "有 Java、TypeScript 或 JavaScript", "连同解析器一起装，再启用要分析的语言，Java 写 java。",
         'pipx install "reqkb[languages]"\n\n'
         "# 每次加参数，或在 reqkb.json 里写 \"languages\"\n"
         "reqkb chain --language typescript --language javascript"),
        ("mcp", "MCP", "给智能体查已上线的版本，需要 Python 3.11 以上。",
         'pipx install "reqkb[languages,mcp]"\n\n'
         "# 导出一个上线版本，再接进 Claude Code\n"
         "mkdir -p releases\n"
         "reqkb export --system shop --release 2027.01.1 --commit <上线的提交> \\\n"
         "  --out releases/shop-2027.01.1.jsonl\n"
         'claude mcp add reqkb -- reqkb mcp --store "$PWD/releases"'),
        ("skills", "AI 技能", "教 AI 编程工具什么时候该查、怎么查，也能让它给项目接入图谱。",
         "# 技能和 reqkb 命令一起装，需要 Node.js 18 以上\n"
         "npx reqkb install                     # Claude Code\n"
         "npx reqkb install --target cursor     # Cursor\n"
         "npx reqkb install --target codex      # Codex\n\n"
         "# 或者装成 Claude Code 插件，依次输入，命令要另外装\n"
         "/plugin marketplace add zhanglunet/req-code-kb\n"
         "/plugin install reqkb@req-code-kb\n\n"
         "# 装好后可以这样问\n"
         "改 save 这个函数会影响谁？\n哪些接口在用 post 表？\n给这个项目接入 reqkb"),
        ("action", "GitHub Action", "每次合并后更新图谱网页，放在 .github/workflows/ 里。",
         "name: 需求和代码图谱\non:\n  push:\n    branches: [main]\npermissions:\n  contents: read\n"
         "jobs:\n  page:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v7\n"
         "        with:\n          fetch-depth: 0   # 要有完整历史\n"
         "      - uses: zhanglunet/req-code-kb@main"),
        ("update", "更新", "正常升级就能拿到新版。",
         "pipx upgrade reqkb\nreqkb --version"),
    )
    tabs = "".join(
        f'<button type="button" role="tab" id="tab-{id_}" aria-controls="way-{id_}" '
        f'aria-selected="{str(not i).lower()}">{name}</button>' for i, (id_, name, _, _) in enumerate(ways))
    panes = "".join(
        f'<div class="pane" role="tabpanel" id="way-{id_}" aria-labelledby="tab-{id_}">'
        f"<h3>{name}</h3><p>{about}</p><pre><code>{html.escape(text)}</code></pre></div>"
        for id_, name, about, text in ways)
    return ('<section>' + _head("install", "安装", "没有 pipx 时，在虚拟环境里用 <code>pip install</code>，后面的名字一样。")
            + f'<div class="tabs"><div class="tab-list" role="tablist" aria-label="安装方式" hidden>{tabs}</div>{panes}</div>'
            '<p class="sub after">从安装到自动更新网页，一共四步：<a href="docs/use-in-your-project.html">在你的项目里用</a>。</p>'
            "</section>")


def _use(prompt: str) -> str:
    return (
        '<section class="use-panel">'
        + _head("use", "让 AI 帮你接入",
                "在你的项目里打开 Claude Code 等 AI 编程工具，把这段话发给它。它会装好命令、起草图谱文件、加工作流，等你过目。")
        + f'<pre><code>{html.escape(prompt)}</code></pre></section>')


def _compare() -> str:
    return (
        '<section>' + _head("compare", "和全文搜索对比", "两种都要用：先用 reqkb 看关系，再用搜索补上它看不到的。")
        + _table(("想知道", "全文搜索", "reqkb"), [
            ("这段代码为什么这样写", "看不到，要另外翻提交", "列出改过它的需求"),
            ("谁在用这个函数", "列出所有同名的地方，自己分辨", "列出能确定的，同名但不确定的另外列"),
            ("哪些接口会受影响", "要一层层往上搜", "直接列出，并写明经过哪个函数"),
            ("一张表谁在写", "用 ORM 时常常搜不到表名", "认得常见 ORM，标出读和写"),
            ("按名字动态调用的代码", "搜字符串可能找到", "看不到"),
            ("配置、模板和文案", "能搜到", "不分析"),
        ]) + "</section>")


def _faq() -> str:
    items = (
        ("提交里没有需求编号，还能用吗？",
         "能。谁在用、调用链和数据表都不受影响，只是看不到需求。每个改动都走 PR 的项目，可以用 <code>--id '#\\d+'</code> 把 PR 号当作需求编号。"),
        ("它会把代码发到别处吗？", "不会。分析全部在本机或你的流水线上完成，不调用大模型，也不连数据库。"),
        ("图谱能让 AI 把代码改得更好吗？",
         f'目前没有证据。两轮对比都分不出差别，见<a href="{REPO_URL}/blob/main/docs/e2e-comparison.md">端到端对比</a>。它能做的是把关系列出来，方便核对。'),
        ("大项目要跑多久？", "第一次要分析整个仓库，小项目几秒，大的项目要几分钟。之后同一个提交直接用存下来的结果。"),
        ("能证明一段代码没人用吗？", "不能。按名字动态调用、跨仓库的网络调用和没分析的语言都看不到。"),
        ("前端和后端不在一个仓库怎么办？", "目前连不起来。页面发出的请求会列出来，并注明没有找到后端接口。"),
    )
    return ('<section>' + _head("faq", "常见问题")
            + "".join(f'<details class="fold"><summary>{q}</summary><p>{a}</p></details>' for q, a in items)
            + "</section>")


def _feedback() -> str:
    return (
        '<section>' + _head("feedback", "反馈", "查漏了、查错了，或者有个框架认不出来，都可以提。附上命令和输出最有用。")
        + f'<div class="hero-actions"><a class="btn btn-primary" href="{REPO_URL}/issues/new">提一个问题</a>'
        f'<a class="btn btn-secondary" href="{REPO_URL}">GitHub 仓库</a>'
        f'<a class="btn btn-secondary" href="{REPO_URL}/commits/main">最近的改动</a></div></section>')


def developers_html(*, prompt: str, catalog: str, demo: dict) -> str:
    page = "".join((_hero(), _why(), figures_html(), _features(), _demo(demo), _ontology(), _scenarios(), _languages(),
                    _accuracy(), _rules(), _install(), _use(prompt), _compare(), _faq(), catalog, _feedback()))
    return re.sub(r'href="(?!https?:|#)', 'href="../', page)
