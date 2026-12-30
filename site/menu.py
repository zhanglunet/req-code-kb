"""What is on the site: the menu at the top, the directory on the homepage and
the list at the foot of every page all come from MENU.

Links are written as from the root of the site; {{root}} is filled in by
sitegen.py."""

REPO_URL = "https://github.com/zhanglunet/req-code-kb"

# Group, what it is for, and its pages: name, address, one line about it.
MENU = (
    ("了解", "它能帮上什么忙", (
        ("能做什么", "about/index.html", "解决什么麻烦，什么时候用，能信到什么程度"),
        ("看一个例子", "example/index.html", "“关注要对方同意”会牵连到哪里"),
        ("评测", "evaluation/index.html", "用开源项目打分，找到多少，说错多少"),
    )),
    ("试用", "不用安装，打开就能点", (
        ("代码百科", "wiki/index.html", "图谱驱动的可核验开源项目百科样板"),
        ("结果网页", "demo/map.html", "一个真实项目的结果，按业务能力点着看"),
        ("在线演示", "demo/index.html", "挑一个问题，看它怎么回答"),
        ("开源图谱", "graph/index.html", "搜索多个开源项目的功能和数据"),
    )),
    ("上手", "给业务同事", (
        ("开始使用", "start/index.html", "要准备什么，每一步谁来做，怎么问"),
        ("七种使用方式", "docs/ways.html", "网页、AI 技能、MCP 等，各适合谁，怎么开始"),
        ("用业务名称查", "names/index.html", "说“动态”就能查，不用知道代码里叫什么"),
        ("常见问题", "help/index.html", "要不要花钱，会不会泄露代码，名词解释"),
    )),
    ("开发", "给开发同事和 AI 助手", (
        ("开发人员", "developers/index.html", "安装方法、支持的语言和框架、准确度"),
        ("使用文档", "docs/index.html", "接入步骤、全部命令和判断规则"),
        ("GitHub", REPO_URL, "源代码、问题和建议"),
    )),
)


def _link(url: str, inner: str) -> str:
    if url.startswith("https:"):
        return f'<a href="{url}" target="_blank" rel="noopener noreferrer">{inner}</a>'
    return f'<a href="{{{{root}}}}{url}">{inner}</a>'


def menu_html() -> str:
    return "".join(
        f'<details class="menu"><summary>{group}</summary><div class="menu-list">'
        + "".join(_link(url, f"<b>{name}</b><span>{text}</span>") for name, url, text in pages)
        + "</div></details>" for group, _, pages in MENU)


def directory_html() -> str:
    return '<div class="grid g4 directory">' + "".join(
        f'<div class="tile"><h3>{group}</h3><p>{what}</p><ul>'
        + "".join(f'<li>{_link(url, f"<b>{name}</b><span>{text}</span>")}</li>' for name, url, text in pages)
        + "</ul></div>" for group, what, pages in MENU) + "</div>"


def footer_html() -> str:
    return '<nav class="wrap footer-map" id="site-map" aria-label="全站栏目">' + "".join(
        f'<div><p>{group}</p>' + "".join(_link(url, name) for name, url, _ in pages) + "</div>"
        for group, _, pages in MENU) + "</nav>"
