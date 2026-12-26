# 接口调用链

`chain` 从一个接口往下查：它经过哪些函数，执行哪些 SQL，读写哪些表。每一步都有文件和行号。
反过来，也能从一张表或一个函数查到会用到它的接口。

目前支持 Python 网站：Flask、FastAPI 和 Django（含 Django REST framework 的常见写法）。
只读源码，不运行程序，不连数据库，也不调用大模型。默认安装就能用。

```bash
reqkb chain                          # 列出全部接口和它们的表
reqkb chain "POST /posts/3/update"   # 一个接口，路径里可以写真实的值
reqkb chain post                     # 一张表：哪些接口读它、写它
reqkb chain get_post                 # 一个函数：哪些接口会走到
reqkb chain --out chain.html         # 可以点开的网页
```

提交写了需求编号的仓库，调用链上还会标出[相关需求](#相关需求)。

![左边选接口，中间逐层展开函数、SQL 和表，右边看代码](images/chain-page.png)

网页是单个文件，不联网也能用。它包含调用链上的源码，私有仓库的网页不要放到公开的地方。

| 参数 | 作用 |
| --- | --- |
| `--repo` | 本地路径或 URL，默认当前目录 |
| `--commit` | 看哪个提交的代码，默认 `HEAD`。没有提交的改动不算 |
| `--out` | 写成网页 |
| `--id` | 提交里需求编号的写法，用正则表达式，默认认 `PRD-12` 和 `REQ-12`，也可以写在 `reqkb.json` 里 |
| `--json` | 输出 JSON，给程序和 AI 工具用 |
| `--repo-url` | 网页里链接用的仓库地址，默认从 `origin` 得到 |

没找到要查的接口、表或函数时，退出码是 2。

## 怎么看结果

对 [Flask 教程的示例](https://github.com/pallets/flask/tree/main/examples/tutorial)（单独放成一个仓库）查 `POST /1/update`：

```
POST /<int:id>/update  （Flask，flaskr/blog.py:86）
  → update  flaskr/blog.py:86
      SQL 第 104 行：UPDATE post SET title = ?, body = ? WHERE id = ?
      写表 post（第 104 行）
    → get_post  flaskr/blog.py:28（第 90 行调用）
        SQL 第 42 行：SELECT p.id, title, body, created, author_id, username FROM post p JOIN user u ON p.author_id = u.id WHERE p.id = ?
        读表 post（第 42 行）
        读表 user（第 42 行）
  涉及的表：post（读、写），user（读）
```

| 写法 | 意思 |
| --- | --- |
| 读、写 | 查询或保存的写法很明确 |
| 提到 | 用到了这张表的模型，但看不出是读还是写。常见于把模型传给通用的仓库类 |
| 不一定走到 | 中间有一步只是把函数传出去，或者可能是某个子类的实现 |
| 查不到去向 | 项目里有同名的方法，但看不出这里调用的是不是它 |
| `<dynamic>` | 要运行时才知道，例如从环境变量来的路径前缀、拼出来的表名 |

同一个函数处理 `GET` 和 `POST` 时，两个接口列出的表相同，因为不分析 `if request.method == "POST"` 这样的条件。
一个接口列出的是它**可能**用到的表，不是每次请求都会用到。

## 相关需求

提交里写了需求编号时，调用链会标出每个函数是为哪些需求写的，也能从需求查到接口和表。
需求只来自提交记录，不做预测；提交怎么对应到需求，见[需求和代码互查](trace.md#怎么判断)。

```bash
reqkb impact PRD-31                  # 一条需求：涉及哪些接口和表
reqkb impact post                    # 一张表：哪些接口读写它，哪些需求和它有关
reqkb impact get_post                # 一个函数或文件：改它会影响哪些接口
reqkb trace --out map.html --chain chain.html    # 两个网页，互相跳转
```

表和函数重名时写成 `table:post`。两个网页要放在一起，跳转才有效。

![接口页面列出相关需求，并把编号标在每个函数旁边](images/chain-requirements.png)

仓库里有[图谱文件](trace.md#图谱)时，图谱会从业务能力和需求一直连到接口和表，调用链网页也会写出每条需求要解决什么。

一条需求和接口、表的关系分两种，分开列：

| | 改过 | 只是经过 |
| --- | --- | --- |
| 接口 | 改了处理它的函数，或者声明它的那一行 | 没改接口本身，改的是它会走到的函数 |
| 表 | 改了读写它的那个函数，或者它的模型 | 没改读写代码，改的函数会一路走到那里 |

- “改过”看的是现在的代码：某一行最后由哪个提交写成，就算谁的。后来被重写的不再算，空行也不算。
- 只改模型的需求会列出表，不会把用到这张表的接口都算成它的。用 `impact` 查模型时才会列出这些接口。
- “改过”不等于功能相关：整理代码、改变量名的提交写了编号，也会算进来。
- 浅克隆看不到旧提交，不标需求。

## 怎么判断

- **接口**：看路由声明，把蓝图、`include_router`、`include()` 的前缀拼成完整路径。Django 从 `ROOT_URLCONF` 开始。
- **函数**：按导入、类型标注、赋值和返回值找到被调用的函数。FastAPI 的 `Depends` 和装饰器也算。
- **SQL**：只看传给 `execute`、`text`、`raw` 等调用的文字，从中找出表名。
- **ORM**：认 SQLAlchemy、Flask-SQLAlchemy、SQLModel 和 Django ORM 的模型，包括多对多的中间表。
  代码没有写表名时，按框架的默认规则推出，例如 Django 的 `应用名_模型名`。

## 查不到的

- 中间件、信号、`before_request` 等每个请求前后都会执行的代码，没有算进接口。
- 模板里触发的查询，数据库的触发器、视图和外键级联删除。
- `getattr`、字符串拼出来的函数名，以及没有类型标注的参数。项目里有同名方法时会标为“查不到去向”。
- 写在单独 `.sql` 文件里的查询，以及 Peewee、Tortoise、PyPika 等其他库。
- 表单和序列化类里由框架调用的校验方法，例如 Django 的 `clean_xxx`。
- 用自己写的函数统一注册的路由。命令行和网页会列出这些声明的位置。

## 准确程度

2026-12-26 在五个公开项目上运行：

| 项目 | 框架 | 接口 | 查到表的 | 用时 |
| --- | --- | --- | --- | --- |
| Flask 教程 flaskr | Flask，手写 SQL | 13 | 10 | 不到 1 秒 |
| [microblog](https://github.com/miguelgrinberg/microblog) | Flask，SQLAlchemy | 35 | 31 | 不到 1 秒 |
| [full-stack-fastapi-template](https://github.com/fastapi/full-stack-fastapi-template) | FastAPI，SQLModel | 23 | 22 | 不到 1 秒 |
| [healthchecks](https://github.com/healthchecks/healthchecks) | Django | 178 | 151 | 约 4 秒 |
| [mealie](https://github.com/mealie-recipes/mealie) | FastAPI，SQLAlchemy | 294 | 266 | 约 7 秒 |

由写这个功能的 Claude 读源码核对，没有实际运行这些项目，也没有别人复核：

- flaskr 13 个、full-stack-fastapi-template 23 个接口全部核对，表和读写都对。
- microblog 35 个全部核对，没有多出来的表。`/` 和 `/index` 的 4 个接口漏了中间表 `followers`，
  `/search` 只标了“提到”。`/api/tokens` 的 2 个和 `/api/users` 等 3 个列表接口有表没查全，结果里标了“查不到去向”。
- healthchecks 抽查了两批。第一批 12 个用来改进规则；改完后另抽 14 个，表都对，有 1 处读被标成“提到”，已修正。
- mealie 只看了少量接口。它的查询大多经过一个通用仓库类，所以多数表只能标“提到”。

**相关需求**在 healthchecks 上核对。它的提交常写所解决的 GitHub issue 编号，用 `--id '(?<![\w/])#\d{1,5}(?!\d)'` 运行，免得把网址里的数字当成编号，
有 61 条对得上调用链。随机抽了 20 条，对照各自提交的改动看标出的函数、接口和表。
第一批 9 条里有 2 条把空行的改动算成了改过模型，已修正；其余没有发现标错的。这同样由 Claude 核对，没有别人复核。

另外两个项目说明了边界。[flaskbb](https://github.com/flaskbb/flaskbb) 用自己的函数注册路由，一个接口也没有收录，
只列出了看不懂的位置。[fastapi-realworld-example-app](https://github.com/nsidnev/fastapi-realworld-example-app)
的 19 个接口都收录了，但查询写在 `.sql` 文件和 PyPika 里，没有查到表。
