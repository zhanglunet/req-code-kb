# 流程图和业务说明

[调用链](chain.md)是给写代码的人看的。这一页的两个命令把它变成业务同事、产品和测试也能看的东西：
`flow` 画图，`explain` 帮你的 AI 工具写说明，再核对它写的每一条有没有依据。

reqkb 自己不调用大模型。画图和核对都只看源码，写说明由你自己的 AI 工具来做。

## 做出来是什么样

公开项目 [healthchecks](https://github.com/healthchecks/healthchecks) 里“暂停一个监控项”的接口：

```mermaid
flowchart TD
  start(["接口 POST /〈运行时确定〉checks/＜uuid:code＞/pause/"])
  ahead[["每次都先经过的公共步骤（3 个中间件）"]]
  n1["① 确认这个人已经登录。<br/>hc/front/views.py:831"]
  n2["② 找到监控项，并确认这个人能看到它。<br/>hc/front/views.py:129"]
  n3["③ 只有只读权限的，不让操作。<br/>hc/front/views.py:142"]
  n4["④ 已经是暂停状态的，直接回到详情页。<br/>hc/front/views.py:836"]
  n5["⑤ 记一条状态变化，用来统计故障时长。<br/>hc/api/models.py:665"]
  n6["⑥ 把监控项改成暂停，并清空告警时间。<br/>hc/front/views.py:842"]
  n7["⑦ 找出项目里开了定期提醒的成员。<br/>hc/accounts/models.py:520"]
  n8["⑧ 没有别的故障了，就取消这个成员的下次提醒。<br/>hc/accounts/models.py:376"]
  t6[("监控项<br/>api_check")]
  t3[("项目<br/>accounts_project")]
  t11[("用户<br/>auth_user")]
  t7[("状态变化记录<br/>api_flip")]
  t1[("项目成员<br/>accounts_member")]
  t2[("成员的提醒设置<br/>accounts_profile")]
  start --> ahead
  ahead --> n1
  n1 --> n2
  n2 --> n3
  n3 --> n4
  n4 --> n5
  n5 --> n6
  n6 --> n7
  n7 --> n8
  n6 -->|"写"| t6
  n6 -->|"提到"| t3
  n1 -->|"读"| t11
  n5 -->|"写"| t7
  n7 -->|"读"| t11
  n7 -->|"读"| t1
  n7 -->|"读"| t2
  n2 -->|"读"| t6
  n2 -->|"提到"| t3
  n2 -->|"读"| t1
  n8 -->|"读"| t6
  n8 -->|"写"| t2
  n8 -->|"读"| t3
  n8 -->|"读"| t1
  classDef tableBox fill:#d9f2e6,stroke:#116149,color:#0b3d2e
  class t6,t3,t11,t7,t1,t2 tableBox
  classDef startBox fill:#e8eefc,stroke:#1d4ed8,color:#1e3a8a
  class start startBox
```

图下面是说明，每一条后面都有出处，例如：

- 成员里“普通成员”和“管理者”能操作，“只读”的不能。`hc/accounts/models.py:651`
- 一个成员参加了几个项目时，要这些项目都没有故障才取消提醒。`hc/accounts/models.py:206-216`

三份完整的样例：

| 样例 | 项目 |
| --- | --- |
| [暂停一个监控项](../examples/flow/healthchecks-pause.md) | healthchecks，Django |
| [给别人发私信](../examples/flow/microblog-send-message.md) | [microblog](https://github.com/miguelgrinberg/microblog)，Flask |
| [给宠物预约就诊](../examples/flow/petclinic-book-visit.md) | [spring-petclinic](https://github.com/spring-projects/spring-petclinic)，Java |

## 四步做一份

可以把这四步直接交给能运行命令的 AI 工具。接口换成项目里真实的，不知道有哪些时运行 `reqkb chain`：

```bash
reqkb explain "POST /orders" --out material.md             # 1. 取材料：要求、格式、调用链和代码
# 2. 让 AI 工具读 material.md，照里面的要求写成 orders.md
reqkb explain --check orders.md                            # 3. 核对出处，有问题就改，改完再查
reqkb flow --words orders.md --out orders.md               # 4. 按说明里的步骤画图，放进同一个文件
```

最后由懂业务的人看一遍。材料里有源码，不要发到公司外面。

`orders.md` 是普通的 Markdown。图用 [Mermaid](https://mermaid.js.org) 的写法，GitHub 和 GitLab 会直接显示成图。
别的地方看到的是文字时，把图那一段贴到支持 Mermaid 的工具里。
图里的 `<`、`>`、`#`、`&` 和引号等写成了全角，例如 `/posts/＜id＞`，因为有的工具（例如飞书画板）会把它们的转义显示成乱码。
从图里复制带全角尖括号的地址，也能直接用来查。

## 只画图

不写说明也能画，框里是函数名，适合开发人员：

```bash
reqkb flow "POST /orders"                          # 流程图，输出图的文字
reqkb flow "POST /orders" --sequence               # 时序图：谁调用谁，按源码里的行号排
reqkb flow "POST /orders" --out flow.md            # 写成带图的 Markdown，.mmd 结尾的只有图
```

起点的写法和 `chain` 一样，可以是接口、页面、定时任务、后台任务、消息消费和命令。同一个地址有几个起点时会列出来，照着写全，或者写它声明的位置，例如 `app/orders.py:31`。 `explain` 遇到这种情况会把位置一起写进起点：`GET /health（app/main.py:12）`，照抄就行。

| 图上 | 意思 |
| --- | --- |
| 实线、虚线 | 确定会走到，不一定走到 |
| 绿色的圆柱 | 数据表，线上写着读、写或提到。“读、可能写”是一定会读，不一定会写 |
| 黄色的虚线框 | 没有查清：查不到去向的调用、对不上接口的请求、运行时才知道的表，或者没有画出的部分 |
| 双边框 | 每个请求都先经过的中间件，合成一个框。`--middleware` 展开 |

- 图上只有调用链里有的东西，什么都不补。不碰数据表的函数不画，图下面写明有几个。
- 最多画 40 个函数，用 `--most` 改。没画完时，图上有一个框写明还有几个、会用到哪些表。
- 条件和分支不画。例如“标题为空就不保存”，图上看不出来，要写在说明里。

按说明画的图有一点不同：**步骤和先后来自说明，读写哪些表来自调用链。** 一张表归到代码位置最近的那一步。几步都用到同一个函数时，它的表只归到一步。

## 核对说明

```bash
reqkb explain --check docs/orders.md docs/refund.md
```

| 会报告的问题 | |
| --- | --- |
| 没有写出处 | 除了“没有查清的”一节，每一段、每一条、表格的每一行都要有 |
| 出处不存在 | 没有这个文件，行号超出，或者那里是空行 |
| 出处太宽 | 一处超过 80 行，看不出依据是哪几行 |
| 名字对不上 | 反引号里的名字没有出现在写明的那几行里 |
| 过期了 | 那几行后来改过，或者文件、起点没有了 |

有问题时退出码是 1，可以放进持续集成。`--json` 给程序读。

- 出处按说明开头写的提交算。后来只是挪了位置、内容没变的，不算过期。
- 另外有几种只提醒，不算问题：出处不在这条调用链上、有一定会写的表没提到、有没查清的却没写出来。
- 说明开头写的提交必须还在仓库里。合并时压缩成一个提交的分支，删掉后就找不到了，所以最好对着主分支写。

**核对通过不等于说得对。** 它只知道那几行代码存在、没变、写到的名字在里面，不知道话的意思对不对。

## 出处怎么写

放在反引号里，写在这句话的后面：`` `app/orders.py:31` `` 或 `` `app/orders.py:31-40` ``。一句话可以有几处。

文件开头要有起点和提交，`explain` 给的格式里已经填好：

```markdown
# 提交订单

- 起点：`POST /orders`
- 提交：`3f2a9c1`
```

“步骤”“用到的数据”“没有查清的”这三节的标题不要改，画图和核对靠它们。别的节可以自己加。

## 参数

| 参数 | 作用 |
| --- | --- |
| `--budget` | 材料里的代码最多放多少 tokens，按字数估算，默认 20000。放不下的列出位置 |
| `--repo`、`--commit`、`--language`、`--id`、`--ontology`、`--db` | 和 [`chain`](chain.md) 一样 |

有[业务对象目录](ontology.md)时，图上的表会带上业务名称。说明里写了叫法的，用说明里的。

## 样例怎么来的

2026-12-30 由 Claude 照上面四步写成，三份都通过了核对，Claude 又对着源码逐条看过。没有运行这些项目，也还没有别人复核。
三张图在 Mermaid 13.0 和 10.9 上都能画出来。

另外给 healthchecks、microblog、spring-petclinic 和 [full-stack-fastapi-template](https://github.com/fastapi/full-stack-fastapi-template) 的全部 277 个起点各画了三张图，
两个版本的 Mermaid 都读得懂。不限制函数个数时，每张流程图上的表和没有查清的地方，都和调用链一一对上了。

没有试过别的 AI 工具写出来的说明质量如何。
