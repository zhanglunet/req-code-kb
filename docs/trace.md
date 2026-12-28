# 需求和代码互查

`trace` 生成一个网页，给人查两件事：

- 一条需求改了哪些代码，再改它会波及哪里；
- 一个文件为哪些需求改过，现在被哪些代码和测试用到。

已经做完的需求不靠预测，直接看写了需求编号的 Git 提交。

```bash
python -m reqkb trace --repo <仓库路径或 URL> --out trace.html
```

![从 Git 提交、Python 代码和 reqkb.json 算出图谱，再用 reqkb impact 和 reqkb trace 查看](images/figure-inside-light.png)

装成命令、在命令行里查一个文件、合并后自动更新网页，见[在你的项目里用](use-in-your-project.md)。

用浏览器打开 `trace.html`。它是单个文件，不联网也能用。仓库要有完整历史，浅克隆会漏掉旧提交。
网页里有提交标题、文件名和函数名，私有仓库的网页不要放到公开的地方。

| 参数 | 作用 |
| --- | --- |
| `--id` | 需求编号的写法，用正则表达式，默认认 `PRD-12` 和 `REQ-12`。编号就是 PR 号时可以用 `--id '#\d+'` |
| `--map` | 图谱文件，见下一节。默认用仓库根目录的 `reqkb.json`，没有就不画图谱 |
| `--commit` | 看哪个提交时的代码，默认 `HEAD` |
| `--chain` | 另外写一个[调用链](chain.md#相关需求)的网页，和这个网页互相跳转。只对 Python 网站有用 |
| `--kb` | 知识库目录。里面还没有提交的需求单独列出，并标明文件是预测的 |
| `--language` | 除 Python 外还读哪些语言，要先装可选解析器，见[别的语言](#别的语言)。也可以写在 `reqkb.json` 的 `languages` 里 |

## 图谱

只有编号和文件，看不出一条需求是为了什么。图谱文件补上这一层，由人或 AI 读仓库里的设计文档后写成：

```json
{
  "entries": {"src/app/cli.py": "app 命令"},
  "capabilities": [{"id": "reports", "name": "报表", "about": "生成和发送报表"}],
  "requirements": {
    "PRD-32": {
      "capability": "reports",
      "goal": "按时把报表发给订阅的人",
      "source": "docs/plans/prd-32.md",
      "relations": [{"to": "PRD-31", "why": "发送前用它导出", "lines": [12]}]
    }
  }
}
```

`source` 是归纳目标时依据的文档。只依据提交标题的需求可以不写，网页上会注明，也就不能写 `relations`。

放在仓库根目录、取名 `reqkb.json`，就不用每次写 `--map`。编号的写法也可以写在里面：`"id": "JOB-\\d+"`。

网页按“业务能力、需求、代码文件、从哪里运行”连线。`relations` 要给出 `source` 里的行号，
那几行必须写出对方的完整编号（`PRD-31`）或带任务号（`031/T2`），只写 31 不算；网页上能看到原句。
文档改了、行号对不上时，那一处不画出来，`trace` 会列出是哪些。以“分工”开头的关系只表示各管各的，单独收起。

Python 网站还会接着连到接口和数据表，不用另外写：首页画“业务能力、数据表”，能力页和需求页画“需求、接口、数据表”。

![一项业务能力的需求，连到它们改过的接口和数据表](images/map-endpoints.png)

其余的连线从代码里来，不用写：

- **文件做什么**：Python 文件开头说明的第一段，TypeScript 和 JavaScript 文件开头注释的第一段。
- **接进了程序**：从 `entries` 顺着导入能走到这个文件。只说明文件会被加载，不保证每个函数都会执行。
  网站里声明接口的文件也算入口；设置里用名字写出的模块，以及 Django 会自己加载的迁移、管理命令、`models.py` 等也算，
  网页上会写明是哪一种。
- **只能单独运行**：走不到，但它或者导入它的文件带 `if __name__ == "__main__"`。TypeScript 和 JavaScript 看 `package.json` 的
  `scripts`、`bin` 有没有写到它，或者它是 `vite.config.ts` 这样由工具加载的设置。
- **写好了，但程序没用到**：两样都不是。按名字动态加载的会被误算进这一类。
- **不知道怎么运行**：文件不在 `entries` 所在的包里，也没有自己的入口。TypeScript 和 JavaScript 的包指最近的 `package.json` 所在的目录。
- **代码没有分析**：改的是不支持或没启用的语言，或者解析不了的文件，所以不知道有没有接进程序。
- **不含程序代码**：只改了文档、网页、样式或配置。
- **需求之间的代码关系**：一条需求写的函数，用到了另一条需求写的函数。看的是调用那一行是谁写的，所以会偏少。

## 怎么判断

**提交属于哪条需求。** 标题可能提到好几个编号，只算一个：先看标题开头的，再看带任务号的（如 `PRD-12/T3`），
再看第一个。其余的算“提到”，网页里另列，不算这条需求的改动。`PRD-079` 和 `prd79` 是同一条。
但仓库里同时有 `PRD-04` 和 `PRD-004` 时，说明是两套编号，`PRD` 开头的都要连同前面的 0 完全一样才算同一条。

提交里没有编号，但合并它的分支名，或者合入主线那次合并的标题里有，就归到那条需求，网页上会注明编号来自合并记录。
合并提交本身不算，所以解决冲突时才写的改动看不到。

**文件。** 改过名的文件用现在的名字。已经删掉的标明“现在已没有”。

**函数属于哪条需求。** 看现在每一行是哪个提交写的（`git blame`）。一条需求写的行后来全被改掉，
函数名下就不再有它，但文件的记录还在。

**涉及的接口和表。** 仓库是 Python 网站时，需求页和文件页会列出它们，见[相关需求](chain.md#相关需求)。

**被谁用到。** 只列能确定的：沿导入关系找到的调用、继承和引用，以及导入了这个文件的文件。
`reqkb impact` 还会加上[调用链](chain.md)里找到的调用，所以比网页上多。
查 Python 类里的一个方法或属性时，它把可能用到它的地方单独列出来，写明行号：名字相同，但看不出对象是哪个类的，要打开确认。
按名字动态调用的、通过命令行或网络调用的都看不到，所以“没找到”不等于没人用。

**标题。** 取自第一个任务（`T1`）的提交标题，去掉编号和“设计”之类的词，保留“模块名: 做了什么”这样的写法，可能不如需求原文准确。

## 别的语言

默认只分析 Python。TypeScript 和 JavaScript 要装可选解析器，再启用：

```bash
pipx install "reqkb[languages] @ git+https://github.com/zhanglunet/req-code-kb"
reqkb impact src/lib/save.ts --language typescript --language javascript
```

写进仓库根目录的 `reqkb.json`，以后就不用每次加 `--language`：

```json
{"languages": ["typescript", "javascript"]}
```

`typescript` 包括 `.ts`、`.tsx` 和 `.vue` 里的脚本，`javascript` 包括 `.js`、`.jsx`、`.mjs`、`.cjs`。两种都有的项目要都写上，
只写一种时，另一种文件里的使用看不到。

**怎么找到被导入的文件。** 看相对路径、`tsconfig.json` 的 `paths` 和 `baseUrl`（包括 `extends`）、`package.json` 的 `imports`，
以及同一个仓库里别的包。包的入口指向构建后的 `dist` 时，改找它的源码。没有设置时，`@/` 当作 `src/`。经过 `index.ts` 转手导出的会连到真正的定义。
只为类型写的导入（`import type`，或导入的只是接口、类型）运行时不存在：查影响时照样列出，判断一个文件有没有接进程序时不算。

**怎么找到被调用的方法。** 看写明的类型、变量的初始值、`new`、构造函数的参数和函数的返回值。看不出是哪个类的不列。

**看不到的：**

- 第三方包推导出的类型，例如经过校验库、查询库得到的对象。
- 只按接口调用的方法会连到接口，不会连到实现它的类。
- 模板里的使用。`.vue` 和 `.html` 的标签没有分析，只看脚本。
- 调用时传进来、没有写类型的参数。

**准确程度。** 2026-12-26 用 TypeScript 5.9 编译器的结果对照，比的是“哪个文件用到了别的文件里的哪个定义”：

| 项目 | 编译器找到的 | 其中也找到了的 |
| --- | --- | --- |
| [documenso](https://github.com/documenso/documenso)，多个包，约 34 万行 | 16148 | 98.8% |
| [umami](https://github.com/umami-software/umami)，约 19 万行 | 7252 | 99.1% |
| [cloudflare_temp_email](https://github.com/dreamhunter2333/cloudflare_temp_email) 的 `worker` | 846 | 93.6% |
| [nestjs-realworld-example-app](https://github.com/lujakob/nestjs-realworld-example-app) | 95 | 100% |
| [node-express-realworld-example-app](https://github.com/gothinkster/node-express-realworld-example-app) | 59 | 96.6% |

没找到的几乎都是只读取某个类型的一个字段，没有写出类型名。
反过来，前三个项目里有约 1000 处编译器没有列出。多数是顺着 `export default { 函数 }` 或返回的对象找到了真正的函数，编译器只算到对象为止。
用文字搜索筛过一遍，再抽看其余的，没有发现指错的。编译器运行时没有安装第三方包，没有别人复核。
分析 documenso 约 24 秒，以后只重读改过的文件。
