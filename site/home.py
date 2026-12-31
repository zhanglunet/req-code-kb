"""The homepage and the pages for people who do not write code: what reqkb is
for, when to use it, what to have ready, and who does which step. No commands
here but the one that installs it; they are on the page for developers
(developers.py).

The homepage is short: the map, how to use it, and where everything is. The
rest is on the pages of GUIDE.

The example is the "follow" feature of the demo project microblog. What
reqkb lists for it is in EXAMPLE, checked against site/demo/ by the tests;
the business wording beside it was written by a person.
"""

import html
import json
import re

from figures import _box, _column, _lines, _steps
import knowledge
from menu import REPO_URL, directory_html
from object_map import object_map_html
import wiki

EXAMPLE_PAGE = "demo/map.html#/r/CHAPTER-8"

# What reqkb lists, what that is to a user, what to settle before the change.
EXAMPLE = (
    (("POST /follow/<username>", "POST /unfollow/<username>"), "“关注”和“取消关注”两个按钮",
     "对方还没同意时，按钮上显示什么？"),
    (("GET /", "GET /index"), "首页的动态列表，显示关注的人发的内容", "没同意之前，能不能看到对方的动态？"),
    (("GET /api/users/<int:id>", "PUT /api/users/<int:id>"), "提供给手机应用等其他程序的用户资料，里面有粉丝数",
     "等待同意的人算不算粉丝？要不要通知用这份资料的团队？"),
    (("followers", "post", "user"), "保存着的三类数据：关注关系、动态、用户", "以前已经关注的，要不要重新征求同意？"),
)

# The draft reqkb writes for the same project: the table, how many entry points
# use it, the business name and whether to keep it (both decided by a person).
OBJECTS = (
    ("user", 27, "用户", "留下"),
    ("post", 10, "动态", "留下"),
    ("followers", 7, "关注关系", "留下"),
    ("notification", 4, "消息提醒", "留下"),
    ("message", 3, "私信", "留下"),
    ("task", 1, "后台任务的进度", "删掉，这是技术记录"),
)

def _head(id_: str, title: str, lead: str = "") -> str:
    return f'<h2 id="{id_}">{title}</h2>' + (f'<p class="sub">{lead}</p>' if lead else "")


def _tile(title: str, text: str, get: str = "", tag: str = "", kind: str = "") -> str:
    return ('<div class="tile">' + (f'<span class="tag t-{kind}">{tag}</span>' if tag else "")
            + f"<h3>{title}</h3><p>{text}</p>" + (f'<p class="get">{get}</p>' if get else "") + "</div>")


def _table(head: tuple, rows: list[tuple]) -> str:
    return ('<div class="table-wrap"><table><thead><tr>' + "".join(f"<th>{c}</th>" for c in head)
            + "</tr></thead><tbody>"
            + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
            + "</tbody></table></div>")


# What to paste to an AI agent, and the one command on the homepage. The README
# has both too, and docs/agent.md is served at the address in the first.
AGENT_ASK = ("请读 https://req-code-kb.pages.dev/agent.md ，装好 reqkb，"
             "再在当前项目里挑一个功能，告诉我改它会影响谁。")
INSTALL = "npx reqkb install"


def _agent() -> str:
    return (
        '<div class="agent-strip" id="agent"><p><b>让 AI 助手马上用</b>在项目里把这句话发给它：</p>'
        f'<pre class="copy-line"><code>{AGENT_ASK}</code></pre>'
        '<p><b>自己装</b>在终端里运行：</p>'
        f'<pre class="copy-line"><code>{INSTALL}</code></pre>'
        '<p class="agent-need">要有 Node.js 18 和 Python 3.10 以上。<a href="docs/ways.html">全部七种使用方式</a></p></div>')


def _hero() -> str:
    """The 3D map is the picture of the brand, so it opens the page."""
    return (
        '<section class="hero hero-map" id="map"><div class="hero-title"><p class="kicker">写给产品、测试、项目经理和业务负责人</p>'
        "<h1>改系统之前，<br>先看清会<span>牵连到谁</span></h1></div>"
        '<div class="hero-text"><p class="fullname"><b>码需知</b>需求代码知识库<span lang="en">reqkb · Requirement Code Knowledge Base</span></p>'
        '<p class="lead">软件里的功能是连在一起的。码需知从系统的代码和修改记录里，'
        "<b>列出一个功能当初为什么做、现在连着哪些页面、任务和数据</b>，让你在动手之前就能讨论清楚。</p>"
        '<div class="hero-actions"><a class="btn btn-accent" href="wiki/index.html">开源代码百科 →</a>'
        '<a class="btn btn-primary" href="#use">怎么用</a>'
        f'<a class="btn btn-secondary" href="{EXAMPLE_PAGE}">看真实结果</a>'
        '<a class="btn btn-secondary" href="developers/index.html">我是开发人员</a></div>'
        f'{_agent()}</div>'
        f'{object_map_html()}'
        '<p class="sub hero-note">例子是一个公开的微博网站。连线是码需知从代码和修改记录里查出来的，中文名称是人写的。没连线只能说“没有查到”。</p>'
        '</section>')


def _use() -> str:
    """The shortest answer to "how do I use it", for a person and for an AI agent."""
    def way(tag: str, kind: str, title: str, steps: tuple, more: str) -> str:
        return (f'<div class="tile"><span class="tag t-{kind}">{tag}</span><h3>{title}</h3><ol class="use-steps">'
                + "".join(f"<li><b>{head}</b>{text}</li>" for head, text in steps) + f'</ol><p class="get">{more}</p></div>')
    return (
        "<section>" + _head("use", "怎么用", "人看网页，AI 助手查代码。两边的结果都从同一份代码里算出来。")
        + '<div class="grid g2">'
        + way("人", "req", "打开网页，点着看", (
            ("打开结果网页", "用浏览器就行，不用安装。开发同事会给你地址或文件。"),
            ("点你想改的功能", "先点业务能力，再点一条需求。"),
            ("照着清单讨论", "看它连着哪些页面、任务和数据，定下范围和要测的地方。"),
        ), '<a href="demo/map.html">现在就用示例网页试试</a>')
        + way("AI 助手（Agent）", "entry", "说一句话，让它去查", (
            ("发一句话", "在项目里打开 Claude Code、Cursor 或 Codex，把<a href=\"#agent\">上面那句话</a>发给它。它会自己装好，不改你的项目。"),
            ("直接问", "例如：“改【功能名】会影响谁？”"),
            ("看它的回答", "它会查完再答，并写明出处。"),
        ), '<a href="docs/agent.html">写给 AI 助手读的说明</a>')
        + '</div><p class="sub after">想让整个团队都用上、网页自动更新，要改项目里的文件，请开发同事来做：'
        '<a href="start/index.html#ask">接入整个项目</a>。</p></section>')


def _what() -> str:
    return (
        "<section>" + _head("what", "它是做什么的",
                            "像装修前先看水电图：图不会替你决定砸哪面墙，但能告诉你墙里有什么。")
        + '<div class="grid g3">'
        + _tile("“只改一个小地方”，结果别处坏了", "功能之间的联系藏在代码里，靠问人和凭经验，总有想不到的。",
                "它把连着的页面、任务和数据列出来。", "常见的麻烦", "stop")
        + _tile("没人说得清当初为什么这样做", "做这个功能的人走了，文档也找不到，改的时候怕破坏以前的约定。",
                "它找出这个功能是为哪几条需求改过的。", "常见的麻烦", "stop")
        + _tile("不知道该测哪些、通知谁", "上线前才发现漏测了一个角落，或者忘了告诉用这份数据的团队。",
                "你可以照着清单定测试范围和通知名单。", "常见的麻烦", "stop")
        + "</div></section>")


def _example() -> str:
    figure = ('<figure class="fig"><div class="fig-row fig-people">'
              + _column("有人提出", [_box("关注别人，要先经对方同意", "看起来只是改一个按钮")]) + _lines(1, 1)
              + _column("要改的功能", [_box("关注", "2024 年做的一条需求", kind="is-main")]) + _lines(1, 4)
              + _column("码需知查出它连着", [
                  _box("关注、取消关注的按钮"), _box("首页的动态列表"),
                  _box("提供给手机应用的用户资料", "里面有粉丝数", kind="is-test"),
                  _box("三类数据", "关注关系、动态、用户")])
              + "</div></figure>")
    rows = [(means, question, "<br>".join(f"<code>{html.escape(name)}</code>" for name in names))
            for names, means, question in EXAMPLE]
    return (
        "<section>" + figure
        + "<p>以为只改一个按钮，其实至少有四件事要先商量好：</p>"
        + _table(("它连着什么", "动手前要定下来的", "码需知的原话"), rows)
        + '<p class="sub after">最右边一列是码需知的真实输出，带有技术名称。左边两列是人翻译和整理的，'
        "可以请开发同事或 AI 助手来做。</p>"
        '<h2>结果网页长什么样</h2><p class="sub">不用装任何东西，用浏览器打开就能点。每条需求“要解决什么”用大白话写，按业务能力归好类。</p>'
        '<a class="shot" href="demo/map.html"><img src="assets/map-business.png" width="1200" height="1040" loading="lazy" '
        'alt="结果网页：左边是账号和登录、动态和关注等业务能力，连线连到它们用到的数据，下面列出每项能力的需求"></a>'
        '<p class="sub after">点图片打开，先点一项业务能力，再点一条需求，看它连着什么。</p></section>')


def _names() -> str:
    steps = [("从代码写出初稿", "列出系统里存了哪几类数据", "开发或 AI"),
             ("删掉不关心的", "日志、进度这类技术记录", "业务和开发一起"),
             ("起名字，确认意思", "平时怎么叫就怎么写", "业务"),
             ("直接说业务名称", "例如“改动态会影响谁”", "业务")]
    ask = ("请用码需知（reqkb）从这个项目的代码生成一份本体初稿，放在 ontology-draft 文件夹。\n"
           "先挑出日志这类技术内容，问我能不能删。再用业务的话逐个问我：平时叫什么，意思对不对。\n"
           "查不到的写“待确认”，不要自己编。先不要提交。")
    return (
        '<section class="ask-panel">'
        "<h2>它长什么样</h2><p class=\"sub\">整张图就是<a href=\"index.html#map\">首页最上面那张</a>。把其中的“动态”拆开，是这样一张卡片：</p>"
        + '<div class="tile object-card"><span class="tag t-entry">一张卡片</span><h3>动态</h3><dl>'
        + "".join(f"<dt>{head}</dt><dd>{text}</dd>" for head, text in (
            ("代码里叫", "Post，存在 post 这张数据表"),
            ("记着什么", "内容、发布时间、语言"),
            ("和谁有关", "用户（谁写的）"),
            ("谁在用它", "10 个页面和接口，例如首页、搜索、个人主页"),
            ("为什么改过", "6 条需求"),
        ))
        + '</dl><p class="get">前三行写在对照表里，后两行是查的时候从代码里算出来的。</p></div>'
        + '<p class="sub after">保存下来是一个文件夹，里面是几个文本文件，通常和代码放在一起。你不用打开它：'
        "说业务名称去问 AI 助手，或者在结果网页上看，表名旁边会写着业务名称。</p>"
        + "<h2>怎么做出来</h2>"
        + '<figure class="fig"><p class="fig-head">对照表不用从零写：代码出初稿，人来确认</p>' + _steps(steps)
        + '<p class="fig-note">前三步做一次，以后系统新增了数据再补。</p></figure>'
        + "<h2>初稿里有什么，人要定什么</h2>"
        + _table(("代码里的名字", "业务上叫什么（人来填）", "要不要留（人来定）", "多少个页面或接口在用"),
                 [(f"<code>{table}</code>", name, keep, str(count)) for table, count, name, keep in OBJECTS])
        + '<p class="sub after">第一列和最后一列是码需知查出来的，中间两列是人填的。填好以后，说“动态”就能查到那 10 个页面和接口。</p>'
        + f"<h2>把这段话发给 AI 助手</h2><pre><code>{ask}</code></pre>"
        '<p class="sub after"><b>初稿不等于事实。</b>它只看得到存进数据库的东西，业务规则和代码里没有的概念要人来补。'
        "真实系统的对照表是内部信息，不要放到公开的地方。"
        '<a href="docs/ontology.html">详细说明</a> · <a href="developers/index.html#ontology">给开发人员的命令</a></p></section>')


def _when() -> str:
    return (
        "<section>" + _head("when", "什么时候用", "只要是在一个已经有的系统上改东西，动手之前都可以查一下。")
        + '<div class="grid g3">'
        + _tile("评审一条新需求", "想改一个已有的功能，先查它连着什么，再谈范围和排期。",
                "得到：要一起考虑的页面、任务和数据。", "产品", "req")
        + _tile("定测试范围", "开发说改好了，先查这次改动会影响到哪里。",
                "得到：除了改动本身，还要再测哪些功能。", "测试", "ok")
        + _tile("排期和协调", "几条需求同时在做，看它们会不会动到同一块地方。",
                "得到：哪些需求碰到了一起，要通知哪些人。", "项目经理", "entry")
        + _tile("下线一个旧功能", "想关掉一个没什么人用的功能，先看还有谁连着它。",
                "得到：目前能查到的关联。没查到不等于没有，关掉前还要确认。", "产品和运营", "req")
        + _tile("数据口径要变", "一个字段的含义要改，先看哪些页面和任务在用这份数据。",
                "得到：会读它、会写它的功能清单。能查到哪类数据，查不到具体哪个字段。", "业务负责人", "table")
        + _tile("接手一个老系统", "没有文档，也找不到原来的人，先看它做过哪些需求。",
                "得到：一张按业务能力整理的地图。", "新同事", "entry")
        + "</div></section>")


def _prepare() -> str:
    return (
        "<section>" + _head("prepare", "要准备什么", "业务同事要准备的只有前两样，而且不用学新工具。")
        + _table(("准备什么", "谁来准备", "为什么需要", "没有会怎样"), [
            ("每条需求有一个编号", "业务同事", "例如 PRD-31。编号是把需求和代码连起来的线。",
             "还能查功能之间的联系，但看不出是为哪条需求做的"),
            ("用一句话写清每条需求要解决什么", "业务同事", "例如“忘记密码时，可以用邮件重设”。结果网页上显示的就是这句话。",
             "网页上只有开发写的标题，不容易看懂"),
            ("开发提交代码时写上需求编号", "开发同事", "码需知靠它找到每条需求改了哪些代码。只对写了编号的改动有效。",
             "没写编号的旧改动，对不上需求"),
            ("系统的代码仓库，带完整的修改记录", "开发同事", "码需知读的就是代码和修改记录。", "没法用"),
            ("确认系统用什么语言写的", "开发同事", "目前支持 Python、Java、TypeScript 和 JavaScript。",
             "Go、PHP 等语言，只能查一个文件为哪些需求改过"),
        ])
        + '<p class="sub after"><b>不需要：</b>业务数据、数据库密码、生产环境的权限、大模型账号。'
        "代码留在你们自己的电脑或服务器上，不会发到别处。</p></section>")


def _how() -> str:
    first = [("说好编号的写法", "需求用什么编号，写在哪里", "业务和开发一起"),
             ("写清要解决什么", "每条需求一句大白话", "AI 起草，业务核对"),
             ("装好并接入项目", "照着开发人员页做", "开发或 AI"),
             ("打开结果网页", "看分类和说明对不对", "业务和开发一起")]
    always = [("说出想改什么", "给出需求编号或功能名", "业务"),
              ("查会牵连到哪里", "把结果换成业务的话", "开发或 AI"),
              ("一起过清单", "定范围、测试和要通知的人", "业务和开发一起"),
              ("改完上线", "开发写上编号，网页自动更新", "开发")]
    return (
        '<section class="figs">' + _head("steps", "每一步谁来做", "准备做一次，以后每条需求重复下面四步。每步下面写着由谁来做。")
        + '<figure class="fig"><p class="fig-head">第一次：和开发同事一起准备</p>' + _steps(first)
        + '<p class="fig-head">以后：每次有新需求</p>' + _steps(always)
        + '<p class="fig-note">查询这一步要在开发的电脑上运行命令，或者让接好了的 AI 助手来查。'
        "看结果网页不需要，用浏览器打开就行。</p></figure>"
        + '<div class="grid g3">'
        + _tile("你自己就能做的", "打开结果网页，按业务能力找需求，看它连着哪些页面和数据；写编号和一句话说明；核对分类。",
                tag="不用帮忙", kind="ok")
        + _tile("要请开发帮忙的", "第一次安装和接入；把网页发给你；解释清单里的技术名称；确认标着“不一定走到”的地方。",
                tag="要帮忙", kind="table")
        + _tile("怎么拿到网页", "它是一个网页文件，可以直接发给你。接好自动更新以后，每次改完系统都会重新生成，开发会给你打开的地方。"
                "里面有内部信息，不要转发到公司外面。", tag="小提示", kind="entry")
        + "</div></section>")


def _ask() -> str:
    asks = (
        ("评审需求前", "我们想改【功能名或需求编号】，改成【想要的样子】。\n请用码需知（reqkb）查一下：它当初为哪些需求做过，现在连着哪些页面、自动任务和数据。\n"
                  "用业务的话列成清单，不确定的单独放一组，再列出动手前要我们定下来的问题。"),
        ("定测试范围前", "【需求编号】已经改完了。\n请用码需知（reqkb）查一下这次改动会影响到哪些功能，按“一定要测”和“最好也测”分成两组，写明理由。"),
        ("接入整个项目，让团队都能用", "{{prompt}}"),
    )
    return (
        '<section class="ask-panel">' + _head("ask", "可以直接问的话",
                                              "复制后把【】里的换掉，发给开发同事，或者发给已经接好码需知的 AI 助手。")
        + "".join(f"<h3>{title}</h3><pre><code>{text}</code></pre>" for title, text in asks)
        + '<p class="sub after">最后这段会改项目里的文件，请开发同事来做，或者请他们看过再合并。</p></section>')


def _limits() -> str:
    def items(*lines: str) -> str:
        return "<ul>" + "".join(f"<li>{line}</li>" for line in lines) + "</ul>"
    return (
        "<section>" + _head("limits", "能信到什么程度", "把它当成一份提醒清单，不要当成保证书。")
        + '<div class="grid g2">'
        '<div class="tile"><span class="tag t-ok">可以指望它</span>'
        + items("列出来的每一条都有出处，开发可以照着核对。",
                "拿不准的地方会标出来，例如“不一定走到”。",
                "同一份代码，每次查出的内容都一样，不是 AI 猜的。")
        + '</div><div class="tile"><span class="tag t-stop">不要指望它</span>'
        + items("<b>不保证列全。</b>尤其是数据，拿开源项目测下来，漏掉的不少。没列出来只能说“没有查到”。",
                "不会估工期，也不会判断一条需求该不该做。",
                "还没做的新需求，它不会预测要改哪里，只能查已有功能连着什么。",
                "不懂业务规则，例如折扣怎么算才对。")
        + '</div></div><p class="sub after">具体测了哪些项目、找到多少、说错多少，见<a href="evaluation/index.html">评测</a>。</p></section>')


def _words() -> str:
    return (
        "<section>" + _head("words", "名词解释", "看结果和开会时会碰到的几个词。")
        + _table(("词", "意思"), [
            ("提交", "开发每次保存代码改动的记录，写着改了什么、什么时候改的"),
            ("接口", "系统对外的一个“窗口”。你点一个按钮，页面就去找对应的窗口办事"),
            ("数据表", "系统里存放一类数据的地方，像一张 Excel 表，例如用户表、订单表"),
            ("起点", "一件事从哪里开始：有人点了按钮、到了定时的时间，或者别的系统来要数据"),
            ("图谱", "把需求、功能和数据连起来的一张图，也就是<a href=\"demo/map.html\">结果网页</a>"),
            ("本体", "一份业务名称对照表：业务上有哪些东西，各叫什么，在系统里存在哪里"),
        ]) + "</section>")


def _faq() -> str:
    items = (
        ("“码需知”是什么意思？", "全称是需求代码知识库，从代码、需求、知识库里各取一个字，读起来像“须知”：改代码之前需要知道的事。"
                         "英文名是 reqkb（Requirement Code Knowledge Base），也是它的命令名，两个是同一个东西。"),
        ("我不懂代码，能用吗？", "看结果网页、提问题、过清单都不用懂代码。查询和安装要开发同事或 AI 助手来做，"
                         "清单里的技术名称也要他们帮忙解释。"),
        ("会影响正在用的系统吗？", "不会。它只读代码，不运行你们的系统，也不碰数据库。"),
        ("会泄露我们的代码或数据吗？", "分析在你们自己的电脑或服务器上完成，不会发到别处，也接触不到业务数据。"
                            "如果让 AI 助手来查，AI 会看到查询的结果，按你们公司用 AI 的规定来。"),
        ("要花钱吗？", "码需知是开源的，可以免费使用。"),
        ("以前的需求都没有编号，怎么办？", "可以从现在开始写。旧功能之间的联系照样能查，只是看不出当初是为哪条需求做的。"),
        ("和直接问 AI 有什么不同？", "AI 可能凭印象回答。码需知从代码里算出来，每条都有出处。两个可以一起用：让 AI 去查码需知，再用业务的话讲给你听。"),
    )
    return ("<section>" + _head("faq", "常见问题")
            + "".join(f'<details class="fold"><summary>{q}</summary><p>{a}</p></details>' for q, a in items) + "</section>")


def _next() -> str:
    return (
        "<section>" + _head("next", "接下来")
        + '<div class="grid g2">'
        '<div class="tile"><h3>先自己看看</h3><p>打开示例网页点一点，看一条需求连着什么。觉得有用，再和开发同事商量要不要接入。</p>'
        '<div class="hero-actions after"><a class="btn btn-primary" href="demo/map.html">打开示例网页</a></div></div>'
        '<div class="tile"><h3>转给开发同事</h3><p>安装方法、支持的框架、全部命令和给 AI 助手的说明，都在开发人员页。</p>'
        '<div class="hero-actions after"><a class="btn btn-secondary" href="developers/index.html">开发人员页</a>'
        f'<a class="btn btn-secondary" href="{REPO_URL}/issues/new">提问题或建议</a></div></div></div></section>')


def _start_here() -> str:
    return "<section>" + _head("pages", "想看什么，从这里进") + directory_html() + "</section>"


def _wiki_spotlight() -> str:
    overlays = wiki.load_overlays()
    if not overlays:
        return ""
    all_projects = knowledge.load()
    by_name = {p["name"]: p for p in all_projects}
    curated = [ov for ov in overlays if wiki.overlay_source(ov) == "curated"]
    featured = curated[:2] if curated else overlays[:2]
    featured_names = {ov["project"] for ov in featured}
    cards = []
    for ov in featured:
        name = ov["project"]
        graph = by_name.get(name)
        if graph is None:
            continue
        verif = wiki.verify_overlay(graph, ov)
        counts = knowledge.counts(graph)
        slug = html.escape(ov["repo_slug"])
        esc_name = html.escape(name)
        tagline = html.escape(ov["tagline"])
        cards.append(
            '<article class="wiki-spot-card">'
            '<div class="wiki-spot-top">'
            f'<span class="wiki-spot-slug">{slug}</span>'
            f'<span class="wiki-spot-verified">✓ {verif["passed"]}/{verif["total"]} 已核验</span>'
            '</div>'
            f'<h3><a href="wiki/{esc_name}/index.html">{esc_name}</a></h3>'
            f'<p class="wiki-spot-desc">{tagline}</p>'
            '<div class="wiki-spot-stats">'
            f'<span><b>{counts["entry"]}</b> 入口</span>'
            f'<span><b>{counts["table"]}</b> 数据表</span>'
            f'<span><b>{counts["requirement"]}</b> PR</span>'
            f'<span><b>{counts["relations"]:,}</b> 关系</span>'
            '</div>'
            '<div class="wiki-spot-chips">'
            f'<a class="chip" href="wiki/{esc_name}/index.html#section-architecture">架构与三维图</a>'
            f'<a class="chip" href="wiki/{esc_name}/index.html#section-models">数据模型</a>'
            f'<a class="chip" href="wiki/{esc_name}/index.html#section-chains">调用链</a>'
            '</div>'
            '<div class="wiki-spot-actions">'
            f'<a class="btn btn-primary" href="wiki/{esc_name}/index.html">阅读百科 →</a>'
            f'<a class="btn btn-secondary" href="wiki/{esc_name}/llms.txt">llms.txt</a>'
            '</div>'
            '</article>'
        )
    rest = [ov for ov in overlays if ov["project"] not in featured_names and ov["project"] in by_name]
    more_html = ""
    if rest:
        chips = "".join(
            f'<a class="chip" href="wiki/{html.escape(ov["project"])}/index.html">{html.escape(ov["project"])}</a>'
            for ov in rest
        )
        more_html = (
            '<div class="wiki-spot-more">'
            f'<span class="muted">其余 {len(rest)} 个已生成开源代码百科：</span>'
            f'{chips}</div>'
        )
    graph_only_count = max(0, len(all_projects) - len(overlays))
    extra_link = (
        f'<a href="graph/index.html">浏览其余 {graph_only_count} 个已建图谱项目 →</a>'
        if graph_only_count
        else '<a href="graph/index.html">跨项目知识图谱 →</a>'
    )
    return (
        '<section class="wiki-spot" id="wiki">'
        '<div class="wiki-spot-head">'
        '<span class="wiki-spot-kicker">开源代码百科 · 类似 DeepWiki，但每处引用可核验</span>'
        '<h2>边读分章文档，边看三维图谱</h2>'
        '<p class="sub">把公开仓库整理成六章中文百科，严格区分「源码事实」与「业务解读」，'
        '所有目录、文件、数据表与入口引用都在构建期核验，并同步输出供 AI 读取的 <code>llms.txt</code>。</p>'
        '</div>'
        f'<div class="wiki-spot-grid">{"".join(cards)}</div>'
        f'{more_html}'
        '<div class="wiki-spot-foot">'
        f'<a class="btn btn-accent" href="wiki/index.html">进入全部 {len(overlays)} 个开源代码百科 →</a>'
        f'{extra_link}'
        '<a href="docs/repo-wiki-plan.html">查看三阶段架构规划 →</a>'
        '</div>'
        '</section>'
    )


def home_html() -> str:
    return _hero() + _wiki_spotlight() + _use() + _start_here()


# The pages next to the homepage: address, name, title, one line about it, the
# sections in it (id and name; none when the page is one section, whose id is
# then on the title) and what is in them.
GUIDE = (
    ("about", "能做什么", "码需知能做什么", "解决什么麻烦，什么时候用，能信到什么程度。",
     (("what", "是做什么的"), ("when", "什么时候用"), ("limits", "能信到什么程度")), (_what, _when, _limits)),
    ("example", "看一个例子", "看一个例子：“关注要对方同意”",
     "用的是一个公开的微博网站项目。改动是我们设想的，查出来的结果是真实的。", (), (_example,)),
    ("start", "开始使用", "开始使用", "要准备什么，每一步谁来做，怎么问。",
     (("prepare", "要准备什么"), ("steps", "每一步谁来做"), ("ask", "可以直接问的话"), ("next", "接下来")),
     (_prepare, _how, _ask, _next)),
    ("names", "用业务名称查", "用业务名称查",
     "你说“动态”，代码里写的是 post。给系统配一份业务名称对照表（行话叫“本体”），以后说业务名称就能查。", (), (_names,)),
    ("help", "常见问题", "常见问题和名词解释", "问得最多的几件事，以及看结果和开会时会碰到的几个词。",
     (("faq", "常见问题"), ("words", "名词解释")), (_faq, _words)),
)

# Sections that used to be on the homepage: links to them were given out.
MOVED = {id_: page for page, _, _, _, sections, _ in GUIDE for id_ in ([one for one, _ in sections] or [page])}
MOVED_SCRIPT = (
    "<script>(function(){var moved=" + json.dumps(MOVED, separators=(",", ":")) + ";function go(){var id=location.hash.slice(1);"
    "if(Object.prototype.hasOwnProperty.call(moved,id))location.replace(moved[id]+'/index.html#'+id);}"
    "go();window.addEventListener('hashchange',go);})();</script>")


def guide_html(page: str, prompt: str) -> str:
    """One page of GUIDE (prompt: for setting up a whole project), with a way to the others at the top and the next at the end."""
    at = [one[0] for one in GUIDE].index(page)
    _, _, title, lead, sections, parts = GUIDE[at]
    others = '<a href="index.html">首页</a>' + "".join(
        '<a href="' + url + '/index.html"' + (' aria-current="page"' if url == page else "") + f">{label}</a>"
        for url, label, *_ in GUIDE)
    title_id = "" if sections else f' id="{page}"'
    here = "".join(f'<a href="#{id_}">{label}</a>' for id_, label in sections)
    after = GUIDE[(at + 1) % len(GUIDE)]
    content = (
        f'<nav class="guide-tabs" aria-label="业务指南">{others}</nav>'
        f'<div class="page-header"><h1{title_id}>{title}</h1><p class="lead">{lead}</p></div>'
        + (f'<nav class="page-nav" aria-label="本页目录">{here}</nav>' if here else "")
        + "".join(part() for part in parts).replace("{{prompt}}", html.escape(prompt))
        + f'<a class="guide-next" href="{after[0]}/index.html"><span>接着看</span><b>{after[1]}</b></a>')
    return re.sub(r'(href|src)="(?!https?:|#)', r'\1="../', content)
