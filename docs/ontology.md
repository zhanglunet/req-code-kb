# 按业务对象查

业务人员说“订单”，代码里写的是一张表。项目里有一份 [ontology-core](https://github.com/zhanglunet/ontology-core) 格式的 `ontology/` 目录时，
`reqkb` 用它把两边接起来：直接按业务对象查影响，不用先知道表名。没有这个目录的项目不受影响。

```bash
reqkb impact 决定              # 存在哪张表，哪些函数和接口读写它，为哪些需求改过
reqkb chain 决定               # 哪些接口、任务和命令会用到它
reqkb trace --out map.html --chain chain.html    # 网页里画出业务对象图，表名旁边写上业务名称
```

用下面的虚构会议例子查“决定”：

```
业务对象 决定（Decision）
存在表 decisions「决定」
直接读写它的代码：2 处
  app/store.py:11  decide（写）  [REQ-2]
  app/store.py:7  open_decisions（读）  [REQ-1]
读写它的接口：2 个
  POST /decisions/<decision>/confirm  [写]
  GET /meetings/<meeting>/decisions  [读]
改过读写它的代码或模型的需求：2 条
  REQ-2  confirm a decision and hand out its task
  REQ-1  list decisions and agendas
```

## 要写什么

目录的格式由 ontology-core 规定，见它的[说明](https://github.com/zhanglunet/ontology-core/blob/main/spec/manifest.md)。`reqkb` 只读其中四个文件，不检查另外两个：

| 文件 | 用来做什么 |
| --- | --- |
| `manifest.json` | 有 `namespace` 和 `core_version` 才当作这种目录。认得 0.x 版 |
| `mappings.json` | 每个业务对象存在哪张表 |
| `model.json` | 有哪些业务对象 |
| `aliases.json` | 别的叫法。指向对象名或业务名称的才用，例如 `"待办": "Task"` |

```json
{
  "mappings": {
    "core:Decision": {"table": "decisions", "label": "决定"},
    "Agenda": {"source": "example_db.agendas", "label": "议程"}
  }
}
```

- **表写在哪里**：`source` 和 `table` 都认，两个都写时先看 `source`。`table` 在 ontology-core 里是导出文件的名字，和数据库里的表名不同时，
  把真正的表名写在 `source` 里，例如 `"table": "orders", "source": "shop_db.shop_order"`。
- **业务名称**：`label` 是 `reqkb` 加的，可以不写。ontology-core 0.4.0 没有这个字段，它的检查会放过。
  没有 `label` 时，显示和查询都用 `Decision` 这样的对象名。
- **怎么算对上**：表名要相同，不分大小写，前面的库名可以有一边不写。`shop.orders` 对得上 `orders`，对不上 `crm.orders`，也对不上 `shop_order`。
  不按相似程度猜。几张表都对得上时，会列出来让你写全。

## 从代码生成初稿

还没有 `ontology/` 时，先从代码写出一份初稿，再由人确认：

```bash
reqkb ontology --out ontology-draft                       # 代码用到的全部表
reqkb ontology --out ontology-draft --table orders --table customers    # 只要这几张
```

写出 ontology-core 要的六个文件，另加一份 `review.md`。目录里已经有内容时不会覆盖。只读代码，不连数据库。

| 初稿里的内容 | 从哪里来 |
| --- | --- |
| 有哪些对象 | 代码读写、并且找得到定义的表。对象名来自模型类，没有类就来自表名 |
| 属性和取值 | Django、SQLAlchemy、SQLModel、Prisma、Drizzle 的模型，`.sql` 文件和 Python 里的建表语句。迁移文件按编号顺序读，改名、重建和加列都算 |
| 关系 | 声明了的外键直接写。没有声明、但联表查询里这样用的也写，并标“待确认”。只是名字像的不写，只列在 `review.md` |
| 业务名称 `label` | 数据库的表注释，或 Django 的 `verbose_name`。没有就空着 |
| 能做什么操作 | 不写进 `capabilities.json`，因为要对外提供什么由人决定。读写它的函数和接口列在 `review.md` 里当线索 |

`review.md` 逐个对象列出要人确认的地方和依据的文件、行号：业务上叫什么，是不是 ontology-core 里已有的概念，关系对不对，数字的单位，状态值的意思。

接下来：

1. **先删**。初稿有代码用到的每一张表，日志、锁这类技术表不是业务对象。只留下回答业务问题要用到的。
2. **再补**。让 AI 照着 `review.md` 和业务资料补中文名、含义和规则，查不到的留着“待确认”。代码里没有的业务概念也要加上。
3. **请业务人员确认**，填好 `probes.json` 里的验收问题。
4. **用 ontology-core 检查**：`python3 tools/validate.py ontology-draft`。初稿一般一开始就能通过，那只说明格式对，不说明内容对。
5. 改名为 `ontology/` 放进项目，就能像上面那样按业务名称查了。

项目已有 `ontology/` 时也可以用：对上表的对象沿用原来的名字、业务名称和 `extends`，正好用来看还缺哪些对象，或核对取值有没有变。

读不出的：TypeORM、Mongoose、Knex 的字段（对象会列出来，注明没有读出字段），运行时才拼出来的表名，一列指向多种对象的情况。

## 查的时候

- 可以用业务名称、别的叫法、对象名（`Decision`、`core:Decision`、`meeting:Decision`）查。
- 对象名和代码里的类或函数重名时，先当作代码。写成 `object:Decision` 就只查业务对象。
- 对象没有对上表时会写明原因。那只说明 `reqkb` 没有查到，不等于没有影响，要用文本搜索确认。
  `chain` 和 `trace` 会列出全部没对上的对象。
- `--json` 里 `kind` 为 `object`。`table` 和查一张表的结果相同，没对上时是空值，`problem` 是原因；`code` 是直接读写它的函数。
- 和 `reqkb.json` 一样，读的是项目文件夹里现在的内容，没提交的改动也算。代码仍然只看提交过的。

## 在网页里看

`reqkb trace` 生成的网页首页有一张“业务对象”图，分四层：需求、业务对象、数据表、页面和接口。

![microblog 项目的业务对象图，选中了一个对象](images/map-objects.png)

- 点一个业务对象，或者从下拉框里选，只亮和它有关的，下面写着它存在哪张表、哪些需求改过它、谁在用。
- 点需求或接口，跳到它自己的页面。接口要同时用 `--chain` 生成调用链网页才能点。
- 默认是三维的，左右拖动可以转；按“平面”换成平面图。
- 需求和接口各画最多 8 个，手机上 4 个，图下面写着一共有多少。对象多时，没选中的画成圆点。
- 需求只算改过读写代码或模型的。没对上表的对象不画，名字列在图下面。没有接口、任务或命令的项目不画这张图。

对象之间的虚线来自 `model.json` 里的 `relations`。

## 真实的对应关系放在哪里

ontology-core 要求真实的对应关系放在私有的地方，不放进公开仓库。代码仓库是公开的，就把目录放在别处，查的时候指明：

```bash
reqkb impact 订单 --ontology ../private/shop/ontology
```

生成的网页里有业务名称和表名，也不要放到公开的地方。

## 目前的限制

- 只通过表来连。存在接口、文件或别的系统里的对象，对不上代码。
- 查的时候只到表，不到字段：`fields` 不看。对象之间的关系只画在网页的图上，查的时候不看，不会从“决定”连到它派出的“任务”。
- 能查到哪些表，和[调用链](chain.md)相同。
- [发布包](facts.md)和 [MCP](mcp.md) 里还没有业务对象。

## 实测

2026-12-29 用 ontology-core 0.4.0 自带的虚构会议例子核对。它没有应用代码，另配了一小段虚构的 Flask 代码。
6 个对象里 4 个对上了表，读写、接口和需求都和代码一致；另外两个的表，这段代码没有用到，都列了出来。
原样的例子和加了 `label` 的都试过。

同一天试了从代码生成初稿：

- **公开项目**：healthchecks（Django）、CTFd 和 mealie（SQLAlchemy）、FastAPI 官方模板（SQLModel）、umami（Prisma），生成的初稿都通过了 ontology-core 0.4.0 的格式检查。没有逐个对象核对内容。
- **一个真实的私有项目**（TypeScript，SQL 迁移文件，没有声明外键）：它有一份人手写的本体，拿初稿对照。手写的 7 个对象里，存在数据库里的 5 个都有对应的候选，
  另一个在初稿里是一条关系，还有一个来自别的系统。手写的 8 条关系，初稿从联表查询里看出 5 条；漏的 3 条都指向人，代码里只存了邮箱或姓名。
  手写的 3 组取值，两组一致，另一组只写在注释里，初稿留作说明。初稿共有 57 个候选，手写的只用了其中 5 个，所以先删很重要。
