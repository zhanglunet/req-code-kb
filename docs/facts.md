# 发布包

`export` 把一个已上线版本的代码事实写成一个文件，给别的系统读：有哪些接口、函数、表和需求，它们之间是什么关系，依据在哪个文件的哪一行。
适合拿去和数据库结构、文档比对，或者存档后比较两个版本。智能体可以[用 MCP](mcp.md) 直接查。

```bash
reqkb export --system shop --release 2027.01.1 --commit <实际上线的提交> --out facts.jsonl
```

只读源码和 Git 历史，不运行程序，不连数据库，也不调用大模型。同一个提交、同样的参数，用同一版 `reqkb` 导出的内容逐字相同；用 `--ontology <目录>` 时，那个目录的内容也要相同。

| 参数 | 作用 |
| --- | --- |
| `--system` | 系统的名字。各个版本要写得一样 |
| `--release` | 上线的版本号 |
| `--commit` | 实际上线的提交，必须写明 |
| `--out` | 写到哪个文件，默认 `facts.jsonl` |
| `--repo` | 本地路径或 URL，默认当前目录。要有完整历史，浅克隆会报错 |
| `--id` | 提交里需求编号的写法，默认认 `PRD-12` 和 `REQ-12`，也可以写在 `reqkb.json` 里 |
| `--language` | Python 以外要分析的语言，也可以写在 `reqkb.json` 里 |
| `--ontology` | 把[业务对象](ontology.md)也写进去，默认不写。不写目录时用这个提交里的 `ontology/`，放在别处时写 `--ontology <目录>` |
| `--repo-url` | 写进文件的仓库地址，默认从 `origin` 得到 |

**什么时候导出。** 部署成功之后，用实际上线的那个提交。`reqkb.json` 也从那个提交里读，没有提交的改动和别的分支都不会混进来。

**谁能看。** 文件里没有源码，但有文件名、函数名、表名、接口地址、提交标题和图谱里的说明。加了 `--ontology` 时，还有业务名称和对应的表。私有仓库的发布包不要放到公开的地方。

## 格式

文件是 JSON Lines，一行一条，UTF-8 编码。第一行是文件头，后面依次是东西、关系和没查清的地方。每行都有 `type`。

```json
{"type":"header","schema":"reqkb.facts/1","system":"shop","release":"2027.01.1","repo":"https://github.com/example/shop","commit":"<完整提交号>","commit_date":"2027-01-08","generator":"reqkb 0.1.0","languages":["python"],"counts":{"code":2,"entry":1,"reads":2,"runs":1,"table":1}}
{"type":"entry","id":"endpoint:GET /posts","at":["app/views.py:6"],"basis":"certain","kind":"http","name":"/posts","framework":"Flask","method":"GET"}
{"type":"table","id":"table:post","at":["app/models.py:5"],"basis":"certain","name":"post","model":"Post","named_by_rule":true}
{"type":"reads","from":"endpoint:GET /posts","to":"table:post","at":["app/store.py:6"],"basis":"certain"}
```

上面是节选。`counts` 是后面每种 `type` 各有几行，读的一方可以用它确认文件完整。

### 依据

每条都有 `basis`，说明能信到什么程度：

| `basis` | 意思 | 建议 |
| --- | --- | --- |
| `certain` | 从源码或提交记录能确定 | 可以直接采用 |
| `possible` | 有这种可能，但不一定走到，或看不出是读还是写 | 交给人确认 |
| `unknown` | 查不到，`detail` 写明是什么 | 交给人确认 |
| `unconfirmed` | 人或 AI 写在 `reqkb.json` 或 `ontology/` 里的说明，不是从代码得出的 | 交给人确认 |

`certain` 说的是源码里这样写，不保证运行时每次都执行，也不保证数据库里真有这张表。

`at` 是出处的列表，写成 `文件:行号`，路径相对仓库根目录。从图谱或整段提交历史得出的关系没有具体的行，`at` 是空的。

### 东西

| `type` | `id` | 其他字段 |
| --- | --- | --- |
| `entry` 起点 | `endpoint:GET /posts`；别的起点是 `page:`、`schedule:`、`task:`、`message:`、`command:` 加名字 | `kind`、`name`、`framework`，接口有 `method`，定时任务有 `trigger` |
| `code` 函数、类，或文件里不在函数里的代码 | `implementation:app/store.py::load`，没有名字的函数以 `unnamed:` 开头 | `name`、`path`、`end`（最后一行） |
| `table` 表 | `table:post` | `name`、`model`（对应的类），`named_by_rule` 为 `true` 表示表名按框架的规则推出，代码里没有写明 |
| `requirement` 需求 | `requirement:PRD-31` | `name`、`title`、`commits`（提交数），图谱里写了的还有 `goal` |
| `capability` 业务能力 | `capability:reports` | `name`、`about` |
| `object` 业务对象 | `object:core:Order` | 加了 `--ontology` 才有。`name`（对象名）、`label`（业务名称，没写时是空的）、`aliases`（别的叫法）、`namespace` |
| `file` 文件 | `file:app/store.py` | `kind`（`code` 或 `doc`）、`about`，`analysed` 为 `false` 表示没分析它的调用 |

### 关系

都有 `from` 和 `to`，值是上面的 `id`。同一对东西的同一种关系只有一行。

| `type` | 从哪里到哪里 | 意思 |
| --- | --- | --- |
| `runs` | 起点到函数 | 起点执行它。`way` 为 `handler` 是处理它的函数，其他是先执行的检查、依赖等 |
| `calls` | 函数到函数 | 调用链上的一步，`way` 是[怎么走到的](chain.md#怎么看结果) |
| `reads`、`writes`、`alters` | 起点或函数到表 | 读、写、改表结构。从起点出发的，`at` 是真正读写的那些行 |
| `mentions` | 起点或函数到表 | 用到了这张表，看不出是读还是写 |
| `uses` | 函数或文件到函数 | 调用链以外，源码里确定用到它的地方 |
| `changed` | 需求到函数、文件、起点或表 | 这条需求改过它。对函数和起点，指现在还有它写的行；对表，指改过模型或读写它的代码 |
| `belongs_to` | 需求到业务能力 | 来自图谱 |
| `relates_to` | 需求到需求 | 来自图谱，`why` 是原因，`at` 是文档里的依据 |
| `stored_in` | 业务对象到表 | 它存在这张表里，来自 `ontology/` |

### 没查清的地方

`type` 为 `unknown`。`reason` 是类别，`detail` 是说明，知道属于谁时有 `from`：

| `reason` | 意思 |
| --- | --- |
| `call` | 一处调用查不到去向 |
| `request` | 页面发出的请求没对上接口 |
| `entry` | 起点有一部分看不懂，例如没找到处理它的函数 |
| `declaration` | 一处接口或任务的声明看不懂，没有收录 |
| `framework` | 用到了还不支持的框架，或者用到了支持的框架却没有找到接口 |
| `file` | 这个代码文件没有分析 |
| `language` | 有一种语言没有启用 |
| `map` | `reqkb.json` 里有一处对不上这个提交 |
| `object` | 业务对象没有对上表，或者 `ontology/` 的格式版本不认得 |

没有关系不等于没有影响。判断一处没人用之前，先看这一类。

## 编号能不能跨版本对照

编号里不含行号，代码挪了位置编号不变。下面几种情况会变：

- 文件改名，或函数、接口、表改名：旧编号消失，出现新编号，不会标明是同一个。
- 同一个文件里有同名的函数：按先后加 `@2`、`@3`，前面插入一个同名的，后面的会顺延。
- 两个文件声明了同一个接口地址：编号后面加 `@文件`。只剩一个时，后缀就没有了。
- 没有名字的函数：同一个文件里按先后编号，前面增减一个，后面的会顺延。

以 `implementation:` 开头的编号和[原子索引](atom-index.md)、`evidence`、`review` 用的是同一套，可以直接拿去查：

```bash
reqkb evidence --db .reqkb/atoms.sqlite --q "implementation:app/store.py::load" --json
```

## 格式怎么变

`schema` 里的数字是格式的版本。增加字段、`type`、`reason` 或 `way` 的取值不改数字，读的一方要忽略不认识的内容。
删除或改名字段、改变编号的写法或已有取值的意思时，数字加一。

## 目前的限制

- 表只收录起点能走到的代码用到的。只有建表语句或模型、没有代码在用的表不在里面，所以“数据库里有、发布包里没有”不一定是问题。
- 不含表的字段和业务规则。[业务对象](ontology.md)只有名称和对应的表，不含属性、取值和对象之间的关系。
- 测试代码不在里面。
- 需求和接口、表之间只写直接改过的。只是路过的可以顺着 `calls` 推出来，或用 `reqkb impact` 查。
- 能分析哪些语言和框架，见[调用链](chain.md)。Java 等不支持的语言，只有文件和需求的关系。

## 实测

2026-12-28 在三个公开项目上导出：

| 项目 | 语言 | 行数 | 起点 | 函数和类 | 表 | 没查清 |
| --- | --- | --- | --- | --- | --- | --- |
| [healthchecks](https://github.com/healthchecks/healthchecks) | Python | 7298 | 195 | 1233 | 15 | 49 |
| [cloudflare_temp_email](https://github.com/dreamhunter2333/cloudflare_temp_email) | TypeScript、Vue | 26077 | 157 | 3069 | 15 | 36 |
| [open-free-router](https://github.com/zhanglunet/open-free-router) | Python | 2641 | 0 | 692 | 0 | 26 |

- 编号没有重复，关系的两头都在文件里。前两个项目的每个起点，读写的表都和 `reqkb chain` 的结果一致。
- healthchecks 导出三次，其中一次重新建索引，内容逐字相同。第一次约 22 秒。
- 这只说明导出时没有走样。关系本身的准确程度见[调用链](chain.md#准确程度)。
