# 码需知（req-code-kb）网站

把 req-code-kb 沉淀的知识库（`kb/index.json` + `kb/requirements/*.md`）
生成一个静态站，部署到 Cloudflare Pages。

## 生成

```bash
python3 sitegen.py            # 输出到 dist/
python3 sitegen.py --out /tmp/preview   # 换个输出目录也行
```

纯标准库，不用装任何东西。Mermaid 用的是本地 `assets/mermaid.min.js`
（v10.9.1，已下载进仓库），页面不依赖任何 CDN。

## 新增知识页怎么进来

1. 用 req-code-kb 正常沉淀新页（`reqkb build`），它会更新对应 `kb/index.json`；
2. 重新跑一遍 `python3 sitegen.py`，新页自动出现在首页和 sitemap 里；
3. 不用手写任何 HTML。

## 新增一个知识库来源

在 `sources.json` 里加一条：

```json
{
  "id": "my-repo",
  "title": "作者/仓库名",
  "repo_name": "作者/仓库名",
  "repo_url": "https://github.com/作者/仓库名",
  "kb_dir": "kb",
  "blurb": "一句话介绍"
}
```

`kb_dir` 是相对仓库根目录的路径（仓库里生成器在 `site/` 下，`kb` 就在根目录）；本地用绝对路径也行。

再跑一遍生成器即可。`sources.json` 是本地配置，不会进 `dist/`。

## 使用文档页

`docs/` 下的几份文档会生成网站上的“使用文档”，直接改 Markdown 就行，不要另写一份。
要多放一份，在 `sitegen.py` 的 `DOCS` 里加一行。图片放在 `docs/images/`。
`llms.txt` 也由这份清单生成，给 AI 工具找文档用。

## 首页和开发人员页

首页只放三样：三维图、怎么用、全站栏目。其余写给业务人员的内容在 `about/`、`example/`、`start/`、
`names/`、`help/` 五页，清单是 `home.py` 里的 `GUIDE`。除了首页那一条安装命令，这些页面都不出现命令，技术内容在开发人员页（`developers.py`）。
顶部菜单、首页的栏目和页脚都来自 `menu.py` 的 `MENU`，加一个栏目只改那里。
首页发给 AI 助手的那句话写在 `home.py` 的 `AGENT_ASK`，它指向的 `/agent.md` 就是 `docs/agent.md` 原文。
以前在首页的小节（例如 `/#names`）会自动转到新的页面；再搬动小节时，旧地址也要能用。
例子页里的地址和表名要和 `demo/microblog/` 里的输出一致，测试会核对。
例子页那张网页截图用 `node tools/map_image.js` 重新生成。

## 开发人员页的三张图

图写在 `figures.py` 里。README 和 `docs/` 用的是它们的截图，改了图要按
`tools/figure_images.js` 开头的说明重新生成。

## 在线演示

`demo/` 里是用 reqkb 查 microblog、healthchecks 和 linkding 三个公开项目得到的真实输出，
网页只是把存好的答案显示出来，没有服务器。项目的地址、提交和引导步骤写在 `demo/projects.json`。
reqkb 的输出变了以后，用 Python 3.14 重新生成并提交（每个项目约 1 分钟）：

```bash
python tools/site_demo.py /tmp/demo             # 全部
python tools/site_demo.py /tmp/demo linkding    # 只重跑一个
```

## 开源代码知识图谱

`graph/` 里是各个开源项目的图谱，每个项目一个文件，由 `reqkb export` 的结果压缩而成，不含源码。网页是 `/graph/`，在浏览器里查，没有服务器。
项目清单是自我评测的 `tools/selfeval/repos.json`，加上 `graph/more.json`。

reqkb 的分析变了以后，重新生成并提交。需要 Python 3.14 和 `requirements-treesitter.txt`，30 个项目约 40 分钟到 1 小时，也可以只写几个项目名：

```bash
python tools/site_graph.py /tmp/graph-repos
python tools/site_graph.py /tmp/graph-repos healthchecks linkding
```

加一个项目：在 `graph/more.json` 里加一条，写法和 `repos.json` 一样，再用它的名字运行一次，并在 `graph/about.json` 里写明它是做什么的（一个短语、一段话，给不懂代码的人看），缺了测试会报错。

```json
[{"name": "shop", "url": "https://github.com/example/shop", "commit": "<完整提交号>", "languages": ["typescript"]}]
```

提交标题里用 `#123` 写明 PR 或 issue 的项目，才有 PR 到代码的关系。许可证认不出时会报错，先确认能公开，再在 `site_graph.py` 的 `LICENSES` 里加上。

每个项目的首页有一张三维图（`templates/layer-map.js` 画，`graph.js` 的 `picture()` 决定画什么），默认只画牵连最广的十来张表。
`graph/names/<项目>.json` 给每张表写中文业务名和一句说明，有这个文件的项目多一层“业务对象”。这些名字是 AI 写的，没有经过项目方确认，网页上会说明。
`wiki/<项目>.json` 是代码百科的解读，`source` 写明来源：`curated` 精编样板，`llm` AI 编写，`draft` 按图谱自动生成。前两种不会被每周的更新覆盖。重新生成图谱后，表有增减，测试会提示补上。

## 评测页

`evaluation.py` 在生成时读 `tools/selfeval/` 里的最新分数（`results.json`）和每轮的分数（`history.json`），不用改网页。
一轮改进结束后怎么记下来，见 `docs/self-eval.md` 的“记下一轮”。

## 文件

| 文件 | 作用 |
|---|---|
| `sitegen.py` | 生成器：标准库迷你 Markdown 渲染（标题、段落、列表、任务清单、GFM 表格、代码块、Mermaid）+ 建站 |
| `home.py` | 首页，以及写给业务人员的五页：能做什么、例子、开始使用、业务名称、常见问题 |
| `menu.py` | 全站栏目：顶部菜单、首页栏目、页脚 |
| `object_map.py`、`templates/object-map.js` | 首页最前面的三维图，也是标志和 README 大图的来源（见 `docs/brand/README.md`）。关系从 `demo/microblog/answers.json` 算，中文名称写在 `demo/microblog/objects.json` |
| `developers.py` | 开发人员页：功能、准确度、安装方式、常见问题。准确度从 `tools/selfeval/results.json` 读 |
| `graph/`、`knowledge.py` | 开源代码知识图谱的数据，由 `tools/site_graph.py` 生成；以及生成网页的代码 |
| `evaluation.py` | 评测页：每个项目的分数、说错的数量、每轮的变化 |
| `demo/` | 在线演示的项目清单和数据，由 `tools/site_demo.py` 生成 |
| `figures.py` | 开发人员页的三张图：解决什么问题、怎么用、里面怎么工作 |
| `sources.json` | 知识库来源清单 |
| `templates/base.html` | 页面骨架 |
| `templates/style.css` | 全站样式（浅色/深色主题与响应式排版） |
| `templates/demo.html`、`templates/demo.js` | 在线演示的页面和查询 |
| `templates/graph.html`、`graph.js`、`layer-map.js`、`graph.css` | 知识图谱的页面、查询和画图 |
| `templates/app.js` | 轻量交互增强（主题切换、Mermaid 主题同步、实时筛选、目录高亮） |
| `assets/mermaid.min.js` | Mermaid v10.9.1（本地化，页面离线也能画调用链图） |
| `dist/` | 生成产物：`index.html`、每来源一目录、每需求一页、`sitemap.xml` |
| `DEPLOY.md` | 部署方案（Cloudflare Pages） |

## 安全注意

- 生成器会删掉知识页里泄露本地绝对路径的行（比如 `来源：/home/...`），
  不会把本机路径印到公开页面上。
- `dist/` 里不含任何密钥、token、`sources.json`。

## 部署

见 `DEPLOY.md`。部署前先确认，部署本身不在本仓库里做。
