# 按业务对象查

业务人员说“订单”，代码里写的是一张表。项目里有一份 [ontology-core](https://github.com/zhanglunet/ontology-core) 格式的 `ontology/` 目录时，
`reqkb` 用它把两边接起来：直接按业务对象查影响，不用先知道表名。没有这个目录的项目不受影响。

```bash
reqkb impact 决定              # 存在哪张表，哪些函数和接口读写它，为哪些需求改过
reqkb chain 决定               # 哪些接口、任务和命令会用到它
reqkb trace --out map.html --chain chain.html    # 两个网页的表名旁边都写上业务名称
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

## 查的时候

- 可以用业务名称、别的叫法、对象名（`Decision`、`core:Decision`、`meeting:Decision`）查。
- 对象名和代码里的类或函数重名时，先当作代码。写成 `object:Decision` 就只查业务对象。
- 对象没有对上表时会写明原因。那只说明 `reqkb` 没有查到，不等于没有影响，要用文本搜索确认。
  `chain` 和 `trace` 会列出全部没对上的对象。
- `--json` 里 `kind` 为 `object`。`table` 和查一张表的结果相同，没对上时是空值，`problem` 是原因；`code` 是直接读写它的函数。
- 和 `reqkb.json` 一样，读的是项目文件夹里现在的内容，没提交的改动也算。代码仍然只看提交过的。

## 真实的对应关系放在哪里

ontology-core 要求真实的对应关系放在私有的地方，不放进公开仓库。代码仓库是公开的，就把目录放在别处，查的时候指明：

```bash
reqkb impact 订单 --ontology ../private/shop/ontology
```

生成的网页里有业务名称和表名，也不要放到公开的地方。

## 目前的限制

- 只通过表来连。存在接口、文件或别的系统里的对象，对不上代码。
- 只到表，不到字段：`fields` 不看。对象之间的关系也不看，不会从“决定”连到它派出的“任务”。
- 能查到哪些表，和[调用链](chain.md)相同。
- [发布包](facts.md)和 [MCP](mcp.md) 里还没有业务对象。

## 实测

2026-12-29 用 ontology-core 0.4.0 自带的虚构会议例子核对。它没有应用代码，另配了一小段虚构的 Flask 代码。
6 个对象里 4 个对上了表，读写、接口和需求都和代码一致；另外两个的表，这段代码没有用到，都列了出来。
原样的例子和加了 `label` 的都试过。还没有在真实的业务项目上试过。
