<!-- 由 tools/skill_docs.py 从 docs/for-ai.md 生成，不要直接改这里。 -->

# 改代码之前先查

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
  为 `false` 是只经过。`reqkb impact <表名> --json` 列出读写一张表的接口和相关需求。见[调用链](https://github.com/zhanglunet/req-code-kb/blob/main/docs/chain.md)。
- 项目里有 `ontology/manifest.json` 时，用户说的业务对象可以直接查：`reqkb impact 订单 --json`。`kind` 为 `object`，`table` 是它的表和读写表的接口、需求，
  `code` 是直接读写它的函数。`table` 为空时看 `problem`，再用文本搜索。见[按业务对象查](https://github.com/zhanglunet/req-code-kb/blob/main/docs/ontology.md)。
- 用户要建本体，或项目里还没有 `ontology/`：`reqkb ontology --out ontology-draft` 从代码写出初稿。里面的 `review.md` 列出了代码定不了的地方，
  要逐条查业务资料或问用户，查不到就保留“待确认”，不要自己编。
  用户不懂技术时，一次问一个大白话的问题；或者在 `confirm.json` 里补上中文建议，运行 `reqkb confirm ontology-draft` 生成网页给业务人员填，
  再用 `--answers` 写回。见[从代码生成初稿](https://github.com/zhanglunet/req-code-kb/blob/main/docs/ontology.md#从代码生成初稿)。
- 查的是最近一次提交，你还没提交的改动不在里面。
- **没列出来不等于没有，而且漏掉时不一定有提示。** 只能说“reqkb 没有查到”，不能说“没有”“没用到”或“不受影响”：
  - 接口查不到，用文本搜索路由地址，再打开处理它的代码看。
  - 接口下没列出某张表，不说明它不读写这张表。改表、删字段之前，搜索表名、模型名和字段名，逐个打开确认。
  - `unknown` 和 `unmatched` 为空，不代表查全了。
- `used_by`、`endpoints` 为空不等于没人用。按名字动态加载的、通过命令行或网络调用的都看不到，删代码前要另外用文本搜索确认。
- 默认只有 Python 有 `used_by` 和 `chain` 的结果。Java、TypeScript 和 JavaScript 要启用（见第 1 步），别的语言只能查到为哪些需求改过，
  `analysed` 是 `false`。这时用文本搜索文件名和函数名，确认谁在用它。
