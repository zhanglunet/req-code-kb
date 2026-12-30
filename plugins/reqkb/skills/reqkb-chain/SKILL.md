---
name: reqkb-chain
description: 从接口、页面、定时任务、命令或数据表查调用链。用户问“这个接口经过哪些代码”“它执行什么 SQL、读写哪些表”“哪些接口在读写这张表”“改这张表、这个字段会影响什么”，或要一个接口的流程图、时序图、业务说明时使用。Use to trace an endpoint, page, scheduled job or command through its functions down to SQL and tables, to find which endpoints read or write a table, or to draw or explain one endpoint for non-developers.
---

# 从接口或表查调用链

`reqkb chain` 从一个起点往下查它经过的函数、执行的 SQL 和读写的表，也能从一张表反查起点。每一步都有文件和行号。
它只读源码，不运行程序，不连数据库，也不调用大模型。

支持 Python 的 Flask、FastAPI 和 Django，Java 的 Spring（表认 MyBatis 和 JPA），以及 TypeScript 和 JavaScript 的常见框架，包括 React、Vue 和 Next.js 的页面。

## 1. 确认能用

```bash
command -v reqkb && reqkb --version
```

没有这个命令时，说明要装 `reqkb`，**征得用户同意后**再安装（需要 Python 3.10 以上）。项目里有 Java、TypeScript 或 JavaScript 就用第二条：

```bash
pipx install reqkb
pipx install "reqkb[languages]"
```

装完仍找不到命令时，运行 `pipx ensurepath` 后重开终端，或者直接用 `~/.local/bin/reqkb`。

用户不同意，就打开路由声明和处理函数逐层读，并说明没有用 `reqkb`。
有 `reqkb` 但没有 `chain` 这个子命令，说明版本太旧，征得同意后运行 `pipx upgrade reqkb`。

## 2. 查

```bash
reqkb chain "POST /posts/3/update"   # 一个接口，路径里可以写真实的值
reqkb chain post                     # 一张表：哪些起点读它、写它
reqkb chain get_post                 # 一个函数：哪些起点会走到
reqkb chain --kind schedule          # 列出一类起点：page、http、schedule、task、message、command
reqkb chain                          # 列出全部起点和它们的表
```

- 不知道准确的地址或表名时，先列出一类，再从里面找。退出码 2 表示没有找到。
- 项目里有 TypeScript 或 JavaScript，而 `reqkb.json` 里没写 `languages` 时，加 `--language typescript --language javascript`；有 Java 时加 `--language java`。
- 查的是最近一次提交，没提交的改动不在里面。
- 用户想自己点着看，加 `--out <临时目录>/chain.html` 生成网页。它包含源码，不要提交进仓库，也不要发布出去。
- 默认的文字输出就够回答大多数问题。要用程序筛选时才加 `--json`，存到临时文件再读，它可能有几百 KB。
- 想知道和哪些需求有关，用 `reqkb impact <表名或函数名>`。

## 3. 看懂结果

| 写法 | 意思 |
| --- | --- |
| 读、写 | 查询或保存的写法很明确 |
| 提到 | 用到了这张表的模型，看不出是读还是写。打开那一行看 |
| 不一定走到 | 中间有一步不确定，不要当成一定会执行 |
| 放到后台异步执行 | 这里只是投递，由后台进程另外执行 |
| 查不到去向 | 不知道这个调用去了哪里。和问题有关时打开看 |
| `<dynamic>` | 要运行时才知道的一段，例如路径前缀 |

一个接口列出的是它**可能**用到的表，不是每次请求都会用到。

## 4. 画流程图，写给业务同事看的说明

用户要流程图、时序图，或者要“用大白话说清这个接口做了什么”时：

```bash
reqkb flow "POST /orders"                          # 只要图：Mermaid 流程图，加 --sequence 是时序图
reqkb explain "POST /orders" --out <临时目录>/material.md   # 要说明：先取材料
reqkb explain --check orders.md                    # 写完核对出处，改到没有问题
reqkb flow --words orders.md --out orders.md       # 按说明里的步骤画图，放进同一个文件
```

照材料开头的要求和格式写，每一条都带出处。核对只能查出处在不在、有没有过期，不能查意思对不对：交给用户之前，自己对着每一处代码再看一遍，并告诉用户还要由懂业务的人确认。
没有 `flow` 这个子命令，说明版本太旧，征得同意后升级。

## 没列出来不等于没有

漏掉时不一定有提示。只能说“`reqkb` 没有查到”，不能说“没有接口用这张表”。

- 接口查不到：用文本搜索路由地址，再打开处理它的代码。
- 改表、删字段之前：另外搜索表名、模型名和字段名，逐个打开确认。`reqkb` 只查到表，不查到字段。
- 中间件、信号、触发器、模板里触发的查询，以及第三方包自己读写的表，都不在结果里。

## 怎么回答

先直接回答问题，例如“写这张表的有 3 个接口”，再给出从起点到表的主要几步，每步带 `文件:行号`。不要整段贴输出。不确定的单独说明。
