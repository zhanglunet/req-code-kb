# 给 AI 的接入说明

这份说明写给 Claude Code 这类能运行命令的 AI 编程工具。用户让你给一个项目接入“需求和代码图谱”时，按“接入”做；
项目已经接入、你要改代码时，按“改代码之前先查”做。人看的教程在[在你的项目里用](use-in-your-project.md)。

`reqkb`（中文名“码需知”，全称“需求代码知识库”）从 Git 提交里的需求编号找出每条需求改了哪些代码，再从 Python 的导入和调用找出谁在用它们。不调用大模型，不上传代码。

## 改代码之前先查

```bash
reqkb impact src/app/export.py --json          # 文件
reqkb impact src/app/export.py:save --json     # 函数
reqkb impact PRD-31 --json                     # 需求
```

| 字段 | 意思 |
| --- | --- |
| `kind` | `file`、`definition`（函数或类）、`requirement`；`unclear` 表示没找到或有多个符合，看 `candidates`，换成完整写法再查 |
| `requirements` | 查文件或函数时，为哪些需求改过，`goal` 是要解决什么。你的改动不要破坏它们 |
| `files`、`related` | 查需求时，它改了哪些文件，和哪些需求有关 |
| `used_by.code` | 用到它的代码。改了参数、返回值或行为，要逐个检查 |
| `used_by.tests` | 用到它的测试，改完至少跑这些 |
| `maybe_used_by` | 查函数时才有。可能用到它的代码和测试，`lines` 是行号。多数只是名字相同，看不出是不是它，打开这些行确认 |
| `state` | `on` 接进了程序，`alone` 只能单独运行，`off` 写好了但程序没用到，`apart` 不知道怎么运行，`unread` 有代码但没有分析，`nil` 不含程序代码，空值表示不知道 |
| `analysed` | 查文件或函数时才有。`false` 表示没分析过它的调用关系，这时 `used_by` 为空不说明任何事 |
| `not_analysed` | 查需求时才有。它改的代码里，没分析过调用关系的文件，`used_by` 不包括谁在用它们 |

- 退出码 2 就是 `unclear`。
- `incomplete` 不为空时，接口可能没找全。把 `text` 里的原因告诉用户，并到它列出的位置和源码里搜索，不要说“没有影响”。
- 网站的后端（Python，以及启用后的 Java、TypeScript 和 JavaScript）还可以用 `reqkb chain "POST /posts" --json` 查一个接口经过的函数、SQL 和表，用 `reqkb chain <表名> --json`
  反查哪些接口读写一张表。`kind` 说明起点是前端页面（`page`）、接口（`http`）、定时任务（`schedule`）、后台任务（`task`）、消息消费（`message`）还是命令（`command`），
  可以用 `--kind` 只看一类；`way` 为 `async` 表示只是投递到后台。`sure` 为 `false` 表示不一定走到，`unknown` 列出查不到去向的调用，`unmatched` 列出没有对上接口的请求和原因。
  `reqkb impact` 的结果里，`endpoints` 是会受影响的接口，查需求时还有 `tables`；`changed` 为 `true` 是改过它，
  为 `false` 是只经过。`reqkb impact <表名> --json` 列出读写一张表的接口和相关需求。见[调用链](chain.md)。
- 项目里有 `ontology/manifest.json` 时，用户说的业务对象可以直接查：`reqkb impact 订单 --json`。`kind` 为 `object`，`table` 是它的表和读写表的接口、需求，
  `code` 是直接读写它的函数。`table` 为空时看 `problem`，再用文本搜索。见[按业务对象查](ontology.md)。
- 用户要建本体，或项目里还没有 `ontology/`：`reqkb ontology --out ontology-draft` 从代码写出初稿。里面的 `review.md` 列出了代码定不了的地方，
  要逐条查业务资料或问用户，查不到就保留“待确认”，不要自己编。
  用户不懂技术时，一次问一个大白话的问题；或者在 `confirm.json` 里补上中文建议，运行 `reqkb confirm ontology-draft` 生成网页给业务人员填，
  再用 `--answers` 写回。见[从代码生成初稿](ontology.md#从代码生成初稿)。
- 查的是最近一次提交，你还没提交的改动不在里面。
- **没列出来不等于没有，而且漏掉时不一定有提示。** 只能说“reqkb 没有查到”，不能说“没有”“没用到”或“不受影响”：
  - 接口查不到，用文本搜索路由地址，再打开处理它的代码看。
  - 接口下没列出某张表，不说明它不读写这张表。改表、删字段之前，搜索表名、模型名和字段名，逐个打开确认。
  - `unknown` 和 `unmatched` 为空，不代表查全了。
- `used_by`、`endpoints` 为空不等于没人用。按名字动态加载的、通过命令行或网络调用的都看不到，删代码前要另外用文本搜索确认。
- 默认只有 Python 有 `used_by` 和 `chain` 的结果。Java、TypeScript 和 JavaScript 要启用（见第 1 步），别的语言只能查到为哪些需求改过，
  `analysed` 是 `false`。这时用文本搜索文件名和函数名，确认谁在用它。

## 接入

在新分支上做，做完交给用户看，不要自己合并。先看仓库里有没有 `reqkb.json` 和用到
`zhanglunet/req-code-kb` 的工作流，已经有的就在上面改，不要另建一份。

### 第 1 步：安装，确认历史完整

```bash
command -v reqkb || pipx install reqkb
git rev-parse --is-shallow-repository
```

项目里有 `.java`、`.ts`、`.tsx`、`.vue`、`.js` 或 `.jsx` 时，改用下面这条安装，并在 `reqkb.json` 里写 `"languages": ["java", "typescript", "javascript"]`（只写项目里有的）：

```bash
pipx install "reqkb[languages]"
```

已经装过的，先运行 `pipx upgrade reqkb` 更新。需要 Python 3.10 以上。没有 `pipx` 就建一个虚拟环境，在里面用 `pip install`，不要改系统自带的 Python。
第二条输出 `true` 时，先运行 `git fetch --unshallow`。

### 第 2 步：找出需求编号的写法

```bash
git log --format=%s | grep -oE '[A-Za-z]+-[0-9]+|#[0-9]+' | sed -E 's/[0-9]+$//' | sort | uniq -c | sort -rn | head
```

- 多数是 `PRD-` 或 `REQ-`：默认就能认，不用设置。
- 是别的前缀，例如 `JOB-`：在 `reqkb.json` 里写 `"id": "JOB-\\d+"`。
- 只有 `#12` 这样的 PR 号：写 `"id": "#\\d+"`，把每个 PR 当一条需求。
- `PRD-12` 和 `#12` 混着用：先看下面怎么分辨 `#12` 是什么，再选写法。
- 都没有：停下来告诉用户，提交里没有编号就对不上需求，请用户决定以后怎么写。不要改写历史提交。

**注意：认 # 号会把 PR 号也算成需求。** GitHub 合并 PR 时会自动在标题末尾加 `(#12)`，或者写成 `Merge pull request #12`。
所以上面数出来的 `#` 很多，不等于项目用它记需求。看看有多少是自动加的：

```bash
git log --format=%s | grep -cE '\(#[0-9]+\)$|^Merge pull request #[0-9]+'
```

- 几乎都是自动加的，需求另有 PRD 编号：不要认 `#12`，用默认写法，不用设置。
- 有些 `#12` 是 issue 号，也是需求：用下面这种写法，它不认上面两种自动加的 PR 号。

  ```json
  {"id": "PRD-\\d+|(?<!pull request )#\\d+(?!\\d*\\)(?:\\n|$))"}
  ```

- 用户想让没写 PRD 编号的 PR 也各算一条：写 `"id": "PRD-\\d+|#\\d+"`。需求条数会变多，
  里面有升级依赖、改文字这类不是需求的 PR。选它之前先问用户，并在最后说明。

几条规则：

- 多种写法用 `|` 隔开。要用括号时写 `(?:…)`，不能写 `(…)`。
- 标题里有几个编号时只算一个，写在开头的优先。`[PRD-12] 导出报表 (#34)` 算 `PRD-12`。

然后生成一次网页，看对上了多少：

```bash
reqkb trace --id 'JOB-\d+' --out "$(mktemp -d)/map.html"
```

默认写法不用加 `--id`。换成别的写法时，这里的反斜杠只写一个。它会输出“46 条需求，来自 422 个提交里能对上编号的 274 个”这样一行，记下来，最后告诉用户。
如果还输出“有 7 个代码文件没有分析”，说明有不支持或没启用的语言。提示可以加 `--language` 时照做，其余的查不到被谁用到，告诉用户。

### 第 3 步：起草 reqkb.json

放在仓库根目录：

```json
{
  "entries": {"src/app/cli.py": "app 命令"},
  "capabilities": [
    {"id": "reports", "name": "报表", "about": "生成和发送报表"}
  ],
  "requirements": {
    "PRD-31": {
      "capability": "reports",
      "goal": "把报表导出成文件",
      "source": "docs/plans/prd-31.md"
    },
    "PRD-32": {
      "capability": "reports",
      "goal": "按时把报表发给订阅的人",
      "source": "docs/plans/prd-32.md",
      "relations": [{"to": "PRD-31", "why": "发送前用它导出", "lines": [12]}]
    }
  }
}
```

- `entries`：程序真正的启动文件，从 `pyproject.toml` 的 `[project.scripts]`、`package.json`、`wrangler.toml`、`Dockerfile`、启动脚本里找，写仓库里的路径。
  漏写会让用到的代码显示成“程序没用到”。只有 Python、Java、TypeScript 和 JavaScript 的文件能写。
- `capabilities`：从用户的角度归成几项业务能力，一般 3 到 10 项，不要照抄目录名。`id`、`name`、`about` 都要写。
- `requirements`：只写提交里出现过、又有文档可依据的需求。`capability`、`goal`、`source` 都要写。
- `goal`：读完 `source` 再写，用没参与的人也能懂的一句话说明要解决什么，不写怎么实现。
  文档里没有依据的不要猜，这条需求先不写进去，并告诉用户。
- `source`：已经提交进仓库的文档路径，不能是网址。
- `relations`：文档里明确写了和另一条需求有关才加。用 `grep -n 'PRD-31' docs/plans/prd-32.md` 找行号；
  `lines` 指的那几行必须写出对方的完整编号。只是说明各管各的，`why` 以“分工”开头。

需求很多时，先写最近的 20 条左右，请用户确认写法合适再补其余的。
仓库是公开的，就不要把别处私有文档的内容写进来。

### 第 4 步：检查

```bash
reqkb trace --out "$(mktemp -d)/map.html"
reqkb impact PRD-32
```

第一条提示“图谱文件里有几处对不上现在的仓库”时，按列出的逐条改，直到没有。报“错误”就是格式或入口路径不对。
第二条换成真实的编号，抽查 3 条：文件和 `git log --stat` 里那几个提交的改动一致，`goal` 和文档一致。

### 第 5 步：加工作流

新建 `.github/workflows/requirements-map.yml`，`main` 换成项目的主干分支名：

```yaml
name: 需求和代码图谱
on:
  push:
    branches: [main]
  workflow_dispatch:
permissions:
  contents: read
jobs:
  page:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0   # 要有完整历史
      - uses: zhanglunet/req-code-kb@main
```

网页放在每次运行的 Artifacts 里，不会发布成网站。公开仓库的，任何登录了 GitHub 的人都能打开。
不要另外把网页发布到公开的地方，也不要把生成的 HTML 提交进仓库。项目不在 GitHub 上就跳过这一步。

### 第 6 步：写进项目说明

项目有 `AGENTS.md` 或 `CLAUDE.md` 就加在里面，两个都有而且内容各自独立就都加。
都没有就新建你自己会读的那一份，Claude Code 读的是 `CLAUDE.md`：

```markdown
## 改代码之前

改一个文件之前，先运行 `reqkb impact <文件路径> --json`，看它为哪些需求改过，不要破坏这些需求。
结果里 `analysed` 是 `true` 时，再看 `used_by`：逐个检查用到它的代码，改完跑列出的测试。
`analysed` 是 `false` 时，它不知道谁在用这个文件，要用文本搜索文件名和函数名来确认。
没有这个命令时，先运行 `pipx install reqkb`。
没列出来不等于没有，而且漏掉时不一定有提示。删代码、改接口或改表之前，另外用文本搜索接口地址、表名和函数名确认。
提交标题要写需求编号，例如 `[PRD-31] 导出报表`。
```

最后一行的编号换成项目自己的写法。项目里没有 Python、Java、TypeScript 和 JavaScript 代码时，删掉 `analysed` 是 `true` 的那一行。

### 第 7 步：告诉用户

- 多少个提交对上了编号，有几条需求，其中有没有把 PR 号算成需求；
- 有没有代码文件没分析。这些文件只能查为哪些需求改过，查不到被谁用到；
- 哪些需求因为没有文档而没写 `goal`；
- `goal` 是你归纳的，请用户看一遍再合并；
- 合并后在仓库的 Actions 里打开“需求和代码图谱”最近一次运行，点摘要里的链接就能看到网页。
