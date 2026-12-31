# 调用链

`chain` 从程序的一个起点往下查：它经过哪些函数，执行哪些 SQL，读写哪些表。每一步都有文件和行号。
反过来，也能从一张表或一个函数查到会用到它的起点。

起点可以是网站的接口、[前端的页面](#前端)，也可以是[定时任务、后台任务、消息消费和命令](#接口以外的起点)。支持 Python、Java、TypeScript 和 JavaScript。
Python 的接口认 Flask（含 Flask-RESTX、Flask-RESTful 的资源类）、FastAPI 和 Django（含 Django REST framework 的常见写法），默认安装就能用。
TypeScript 和 JavaScript 认常见框架，也认自己判断路径的写法，要先[启用](#别的语言)。
Java 认 Spring 的接口，以及 MyBatis、JPA 的表，同样要先启用，见 [Java](#java)。
只读源码，不运行程序，不连数据库，也不调用大模型。

```bash
reqkb chain                          # 列出全部起点和它们的表
reqkb chain --kind schedule          # 只看一类，这里是定时任务
reqkb chain "POST /posts/3/update"   # 一个接口，路径里可以写真实的值
reqkb chain post                     # 一张表：哪些起点读它、写它
reqkb chain get_post                 # 一个函数：哪些起点会走到
reqkb chain app.tasks.send_mail      # 一个任务；命令写 "manage.py 命令名" 或只写命令名
reqkb chain --out chain.html         # 可以点开的网页
```

提交写了需求编号的仓库，调用链上还会标出[相关需求](#相关需求)。
想画成流程图，或者写成业务同事能看懂的说明，见[流程图和业务说明](flow.md)。

![左边选起点，中间逐层展开函数、SQL 和表，右边看代码](images/chain-page.png)

网页是单个文件，不联网也能用。它包含调用链上的源码，私有仓库的网页不要放到公开的地方。

| 参数 | 作用 |
| --- | --- |
| `--repo` | 本地路径或 URL，默认当前目录 |
| `--commit` | 看哪个提交的代码，默认 `HEAD`。没有提交的改动不算 |
| `--out` | 写成网页 |
| `--id` | 提交里需求编号的写法，用正则表达式，默认认 `PRD-12` 和 `REQ-12`，也可以写在 `reqkb.json` 里 |
| `--kind` | 只看一类起点：`page` 页面，`http` 接口，`schedule` 定时任务，`task` 后台任务，`message` 消息消费，`command` 命令。网页里有同样的选项 |
| `--language` | Python 以外要分析的语言，可以写多次，也可以写在 `reqkb.json` 里 |
| `--json` | 输出 JSON，给程序和 AI 工具用。带提交号，也带源码；不要源码的整份数据用[发布包](facts.md) |
| `--repo-url` | 网页里链接用的仓库地址，默认从 `origin` 得到 |

没找到要查的起点、表或函数时，退出码是 2。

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
| 放到后台异步执行 | 这里只是投递，函数由后台进程另外执行，什么时候跑、跑没跑成，这一步看不到 |
| 不一定走到 | 中间有一步只是把函数传出去，或者可能是某个子类的实现，或者按这次调用传入的参数走不到 |
| 先执行 | TypeScript 和 JavaScript 里，走到这个接口之前会执行的代码，例如中间件和登录检查 |
| 可能是这几个里的一个 | 按运行时的值从几个函数里选一个，每个都列出 |
| 查不到去向 | 项目里有同名的方法，但看不出这里调用的是不是它 |
| `<dynamic>` | 要运行时才知道，例如从环境变量来的路径前缀、拼出来的表名 |

同一个函数处理 `GET` 和 `POST` 时，两个接口列出的表相同，因为不分析 `if request.method == "POST"` 这样的条件。
条件只看调用时直接写明的参数和参数的默认值：`save(x)` 走不到 `if notify:` 里面，就标“不一定走到”。
变量、隔了一层才传进来的参数，以及写在同一行的 `a() if x else b()` 不分析，仍当作会走到。
一个接口列出的是它**可能**用到的表，不是每次请求都会用到。

## 接口以外的起点

程序不只从接口开始运行。下面这些也会收录，同样能查到函数、SQL 和表：

| 类型 | 认得的写法 |
| --- | --- |
| 定时任务 | Celery 的 `beat_schedule` 和 `add_periodic_task`；APScheduler 的 `add_job` 和 `scheduled_job`；`schedule` 库的 `every()…do()` |
| 后台任务 | Celery 的 `@app.task`、`@shared_task` 和 `Task` 子类；RQ 的 `@job` 和 `enqueue`；Dramatiq 的 `@actor` |
| 消息消费 | pika 的 `basic_consume`，Kombu 的 `Consumer`，FastStream 的 `@broker.subscriber`，Faust 的 `@app.agent` |
| 命令 | click、Typer、Flask 的 `app.cli`，Django 的管理命令 |

![左边只看定时任务，中间是运行时间和它读写的表](images/chain-schedule.png)

- 定时任务会写出运行时间，后台任务会写出队列，照源码里的写法显示，例如 `crontab(hour=3, minute=0)`。
  要看环境变量、数据库或计算结果才知道的，标“不能从源码确定”，不猜。
- 一个任务有定时配置时，只列在定时任务里。
- 代码里投递任务的地方（`delay`、`apply_async`、`send_task`、`enqueue`，以及 FastAPI 的 `add_task`）会连到任务函数，
  标上“放到后台异步执行”。只用 `s()`、`si()` 准备好任务、看不到投递的，标“不一定走到”。
 所以一个接口列出的表，也包括它投递的任务会用到的。
- 命令写全名，带上它所在的命令组，例如 `users add`。最外层命令组的名字取决于程序怎么安装，不写出来。

## 别的语言

TypeScript 和 JavaScript 先装可选解析器，再启用，写法和[别处一样](trace.md#别的语言)：

```bash
reqkb chain --language typescript --language javascript
```

写进 `reqkb.json` 就不用每次加：`{"languages": ["typescript", "javascript"]}`。
同一个仓库里有 Python 后端时，两边的接口和表会列在一起。

| 起点 | 认得的写法 |
| --- | --- |
| 接口 | Hono、Express、Koa、Fastify、itty-router、NestJS，Next.js 的 `route.ts` 和 `pages/api` |
| 自己判断路径 | 不用框架，在 `fetch` 或 `createServer` 里比较路径和方法。认 `===`、`startsWith`、正则表达式、`switch`、拆成几段再比，以及写成列表的路由 |
| 定时任务 | Cloudflare Workers 的 `scheduled`，NestJS 的 `@Cron`，node-cron、node-schedule、cron、croner，`setInterval` |
| 消息和后台任务 | Cloudflare Workers 的 `queue` 和 `email`，NestJS 的 `@MessagePattern`、`@EventPattern`，BullMQ |
| 命令 | `package.json` 的脚本运行的文件，只列会用到表的 |

表认写明的 SQL（例如 D1、better-sqlite3、pg），以及 Prisma、Drizzle、TypeORM、MikroORM、Mongoose、Knex、Kysely 和 Supabase。

自己判断路径的代码，看的是走到每一行要满足哪些条件：

```ts
if (url.pathname === "/health") return ok();              // ANY /health
if (!url.pathname.startsWith("/api/")) return page();
const m = url.pathname.match(/^\/api\/notes\/(\d+)$/);
if (m && request.method === "PUT") return save(m[1]);     // PUT /api/notes/{param}
```

- 路径里会变的一段写成 `{param}`，后面还能接任意多段的写成 `{path:*}`。
- 条件可以隔着函数：先由一个函数给路径分类，再按分类交给不同函数，也能对上。
  逐个交给子函数、有结果就返回的写法也认，例如 `const done = await notes(request); if (done) return done;`。
- 正则表达式里可有可无的一段会分开列。`/^\/notes(?:\/(\d+))?$/` 列成 `/notes` 和 `/notes/{param}`，后面按取出的值再判断时，也归到对应的那条。
  取出的值作为参数交给别的函数再判断，也能对上。
- 服务启动时只执行一次的代码，例如建表和写初始数据，不算进接口。交给 `createServer` 等以后才运行的函数，它外面的代码就属于这一类。
- `setInterval` 反复执行、又没有别的起点会走到的代码，如果读写了表，就列成定时任务。
- 有的条件说到了路径，但看不懂。它里面有回应请求的代码时，会列出位置，不猜路径。

## Java

先装带解析器的版本，再启用：

```bash
pipx install "reqkb[languages]"
reqkb chain --language java
```

也可以写进 `reqkb.json`：`{"languages": ["java"]}`。只读源码，不用编译，也不用下载依赖。

| 内容 | 认得的写法 |
| --- | --- |
| 接口 | Spring MVC 的 `@RestController`、`@Controller` 和各种 `@…Mapping`，包括写在父类、接口或自定义注解上的；WebFlux 的 `RouterFunction`；`context-path` 和路径里的 `${…}` 从 `application.yml`、`.properties` 读 |
| 定时任务 | `@Scheduled`，Quartz 的 `Job` |
| 后台任务 | XXL-JOB 的 `@XxlJob` |
| 消息消费 | Kafka、RabbitMQ、JMS、SQS、Pulsar、RocketMQ 的监听注解，Spring Cloud Stream，WebSocket 的 `@MessageMapping` |
| 表 | MyBatis 的 XML 和注解（含 `<include>`、`resultMap` 里的子查询，也包括写在别的 XML 里的、`SqlProvider`），MyBatis-Plus 的 `BaseMapper` 和 `ServiceImpl`，JPA 的实体、`Repository` 和 `@Query`，`EntityManager`，`JdbcTemplate` 等写明的 SQL，MongoDB 的 `@Document` |

- **接口和实现类**：调用写在接口上时，接着查实现它的类。只有一个就当作确定；有几个时按 `@Qualifier`、`@Primary` 和字段名选，
  选不出来就全部列出，标“可能是这几个里的一个”。
- **父类和类型参数**：`BaseController<User, UserMapper>` 这类通用代码，按每个子类自己的类型查表。
- **不是直接调用的**：`publishEvent` 会连到监听这个事件的方法，`@Async` 标“放到后台异步执行”，
  Feign 客户端的请求会连到同一个仓库里对应的接口。`@PreAuthorize("@ss.hasPermi(…)")` 里调用的方法（写在接口的方法或它的类上）、
  `@ModelAttribute` 的方法标为先执行。
- **接口前后自动执行的**：拦截器（`addInterceptors` 里登记的，按 `addPathPatterns` 和 `excludePathPatterns` 挑接口）、过滤器
  （`FilterRegistrationBean`、Spring Security 的 `addFilterBefore` 等、`@WebFilter`，以及本身就是 Bean 的）、
  给接口参数取值的代码（`HandlerMethodArgumentResolver`，按 `supportsParameter` 里写的类型或注解挑接口）标为先执行；
  切面（`@Aspect`，切点认得 `@annotation`、`@within`、`within`、`execution` 和它们的组合）从外面调用它管的方法时一起列出，类里自己调用自己的（`this.save()`）不算。只列会读写表的。
  `authenticate(…)` 会接到项目自己写的 `UserDetailsService` 或 `AuthenticationProvider`。
- **创建对象时**：`new` 会接着查构造函数、上一级的构造函数，以及字段的初始值和初始化代码块。Spring 自己创建的对象在启动时就建好了，不算进接口。
- **SQL 的位置**：写在 XML 里的语句单独成为一步，标出 XML 文件和行号。`<if>` 里的部分也算，所以列出的是可能用到的表。
- **读写**：JPA 默认会一起读出的关系算读，`LAZY` 的只在代码取它时算。级联保存或删除的表算“提到”。

**看不到的：**

- 反射、动态代理、字节码生成的代码，以及只按名字取的 Bean。
- 看不懂切点的切面（例如 `bean(…)`）和看不出路径的过滤器，不会列在接口下。过滤器里自己判断要不要跳过的条件（`shouldNotFilter`）和看不出的 `excludePathPatterns` 都不会用来排除，所以照样列出。
- 运行时才拼出来的 SQL 和表名，写成 `<dynamic>` 或者没有。MyBatis 插件改写的 SQL（例如数据权限、分表）也看不到。
- 编译时才生成的接口，例如 OpenAPI Generator 写出的控制器接口，仓库里没有它们的地址。会提示这些控制器的位置。
- 用代码给一批控制器加前缀（`addPathPrefix`），会提示，不拼进地址。
- `application-dev.yml` 这类按环境区分的设置。
- JAX-RS、Servlet、Micronaut、GraphQL、gRPC、Vert.x、Javalin、Struts 的接口，用到时会提示不支持。
- Kotlin、Groovy 和 JSP。jOOQ 等别的数据库库只认写明的 SQL。

## 前端

前端用 TypeScript 或 JavaScript 写时，页面也是起点：从页面查到按钮和组件，再到它们发出的请求、后端的接口和表。
后端可以是 TypeScript、JavaScript、Python 或 Java，和前端在同一个仓库里就能对上。启用方法[同上](#别的语言)。

```bash
reqkb chain --kind page              # 列出页面
reqkb chain /user                    # 一个页面（同名的接口也会列出）
reqkb chain "DELETE /api/users/3"    # 一个接口
reqkb chain users                    # 一张表：哪些接口和页面会用到
```

![左边选页面，中间从组件和请求展开到接口、函数和表](images/chain-frontend.png)

| 内容 | 认得的写法 |
| --- | --- |
| 页面 | React Router 的 `<Route>` 和路由表，Vue Router 的路由表，Next.js 的 `app` 和 `pages` 目录，带 `<script src>` 的 HTML 文件，以及调用 `createRoot` 或 `createApp` 的启动文件 |
| 组件 | React 和 Vue（`.vue` 文件），包括 `lazy` 和 `import()` 按需加载的 |
| 操作 | `onClick`、`@click`、`addEventListener`、`button.onclick = …` 等，写成“点击“保存”时” |
| 请求 | `fetch`、axios、ky、ofetch、jQuery、Angular 的 `HttpClient`，以及项目自己包了一层或几层的函数。几个脚本通过 `window.名字` 共用的也认，包括 `(function (root) { root.App = … })(window)` |

- 请求按方法和路径对应接口，路径里的参数按位置比：`/users/${id}` 对应 `/users/{id}`。
- 请求标在写出地址的那一行。例如 `api.get("/users")`，标在调用它的地方，不标在 `api.get` 里面。
- 方法看不出来时写“方法不确定”，这个路径的接口都标成“可能”，不当作 `GET`。用 `Object.assign` 合并的选项能看出方法。
- 有一段路径要运行时才知道，又可能是几个接口时，标“可能是这几个里的一个”，最多列 8 个。
- 页面用到的文件里写了接口地址，却没有连到任何请求时，会列出文件和行号。可能是漏了请求，也可能只是图片地址或说明文字。
- 对不上的请求单独列出来，写明位置和原因，不猜。命令行最多列 20 处，网页和 `--json` 里有全部：

| 原因 | 意思 |
| --- | --- |
| 有这个路径的接口，但方法对不上 | 例如接口只有 `GET`，请求用了 `PUT` |
| 没有找到对应的后端接口 | 后端没有，或者用了这里不认得的写法 |
| 路径里有一段要运行时才知道，定不下是哪个接口 | 对得上的太多 |
| 这个仓库里没有找到后端接口 | 后端在别的仓库 |
| 地址要运行时才知道 | 例如对象存储给的上传地址 |
| 像是静态文件、请求的是别的网站 | 不经过这个项目的接口 |

## 相关需求

提交里写了需求编号时，调用链会标出每个函数是为哪些需求写的，也能从需求查到接口和表。
需求只来自提交记录，不做预测；提交怎么对应到需求，见[需求和代码互查](trace.md#怎么判断)。

```bash
reqkb impact PRD-31                  # 一条需求：涉及哪些接口和表
reqkb impact post                    # 一张表：哪些接口读写它，哪些需求和它有关
reqkb impact get_post                # 一个函数或文件：改它会影响哪些接口
reqkb trace --out map.html --chain chain.html    # 两个网页，互相跳转
```

表和函数重名时写成 `table:post`。想用“订单”这样的业务名称查，见[按业务对象查](ontology.md)。两个网页要放在一起，跳转才有效。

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
  `i18n_patterns` 里的接口前面有语言，写成 `/<dynamic>/`。
- **Django 的地址列表**：可以写在别的文件里、分几次拼起来，也可以由项目自己的函数返回，例如 `rest_path("users", GET=…, POST=…)`。
  按方法分给不同函数的（`path(地址, 分发函数, {"GET": …})`），每个方法列成一个接口，分发函数标为“由框架调用”。
- **Django REST framework**：路由器注册的 `ViewSet`、通用视图和 `@action` 都列成接口。增删改查没有自己写函数时，按框架的做法接着查：
  `queryset` 或 `get_queryset` 读哪张表，序列化器写哪张表，`perform_create`、`validate_xxx`、权限类等由框架调用的方法也算，标为“由框架调用”。
  嵌套的序列化器不一定有数据，它的表算“提到”。自动加的 `.json` 后缀写法不单独列。
- **Django 自己做的事**：框架替项目做的事，写在项目里看不见，也接着查，标为“由框架调用”：
  - `ListView`、`CreateView` 等通用视图读写的表；表单的 `clean_xxx`、可选的行和 `save()`；`Feed` 订阅源。
  - 用到登录用户时读的用户表，包括 `request.user`、`login_required`、`LoginRequiredMixin`；`has_perm` 读的权限表；`authenticate`、`login`。会话表不列。
  - `settings.py` 里写的中间件、模板变量函数（`context_processors`）、登录方式、用户模型，以及 Django REST framework 的默认登录、权限、限流和过滤。几份设置文件合在一起看，不区分开发和生产。
  - 模板：`templates` 文件夹里的 `.html`、`.txt` 等文件。`extends`、`block`、`include`、项目自己的标签和过滤器都接着查，模板里的名字按渲染它的函数或视图给的值来认，例如 `{{ plan.meals.all }}` 和 `perms.shop.add_item`。`{% if %}` 的两边都算。标了 `alters_data`、`do_not_call_in_templates` 的方法，模板不会调用，不算。
  - 删除时跟着删除或修改的其他表（`on_delete`）、多对多的中间表，保存和删除时触发的信号函数，`simple_history` 的历史表。跟着删的表只在真有相关数据时才会写。
- **函数**：按导入、类型标注、赋值和返回值找到被调用的函数。FastAPI 的 `Depends` 和装饰器也算，包括写在控制器类里和它的父类里的、路由器子类自带的，以及由函数返回的（`dependencies=[need("admin")]`）。`with` 得到的对象按 `Generator[...]` 等返回标注来认。
- **SQL**：只看传给 `execute`、`text`、`raw` 等调用的文字，从中找出表名。
- **ORM**：认 SQLAlchemy、Flask-SQLAlchemy、SQLModel 和 Django ORM 的模型，包括多对多的中间表。
- **通用仓库类**：`Repository(session, User)` 这种把模型交给构造函数的类，以及子类用 `model = User` 指定模型的，按每个对象自己的模型查表。同一个函数因此可能出现几次，每次对应不同的表。对象经过容器或配置再取出来时认不出。
- **关系的加载**：`joinedload` 算确定读，`selectinload` 只在有数据时才查，算“提到”。模型里写了 `lazy="joined"`、`lazy="selectin"` 等的关系，查整行时同样处理；只查个数或某几列时不算，查询自己用 `lazyload`、`selectinload` 等改了加载方式时以查询为准。连接两边的中间表（`secondary`）一起算。
- **父子表**：SQLAlchemy 和 Django 的子类有自己的表时，读写子类也会用到父类的表。SQLAlchemy 的批量更新和删除只算子类自己的表。写了 `concrete` 的除外，它的整行都在自己的表里。
  代码没有写表名时，按框架的默认规则推出，例如 Django 的 `应用名_模型名`。

## 查不到的

Python：

- Flask 和 FastAPI 的中间件、`before_request` 等每个请求前后都会执行的代码，没有算进接口。Django 的算。
- Django 中间件只在某些路径上做的事，会算到每个接口上：看不出它按路径区分。
- 用 `argparse` 或 `if __name__ == "__main__"` 写的脚本，存在数据库里的定时配置，crontab 和部署平台上的定时配置，
  自己写的调度器，rq-scheduler、Huey、arq，以及在循环里取消息的消费者，例如 `for message in consumer`。
- 任务先放进字典或变量再投递，或者交给自己写的投递函数。后一种会连到任务，但标成“只是引用”。
- 第三方包自己读写的表，例如发站内通知的包。
- 运行时才决定模型的查询，例如 `apps.get_model(名字)`。
- Django 模板里，第三方包的模板和标签，`templates` 文件夹以外的模板，以及 `{% extends 变量 %}`、`{% include 变量 %}` 这种看不出名字的。交给项目自己的标签和过滤器的值，也要写了类型标注才认得，和普通函数的参数一样。Jinja2 等其他模板引擎触发的查询。
- 把数据库对象转成返回格式时，框架逐个字段读取而触发的查询，例如 Pydantic 的 `model_validate(行)`。
- 子模板改写了父模板 `{% with %}`、`{% for %}` 里面的 `block` 时，外层给的名字。
- 数据库自己的触发器、视图和级联删除。
- `getattr`、字符串拼出来的函数名，以及没有类型标注的参数。项目里有同名方法时会标为“查不到去向”。
- 写在单独 `.sql` 文件里的查询，以及 Peewee、Tortoise、PyPika 等其他库。
- 没有写子类、直接在路由里用的视图，例如 `ListAPIView.as_view(queryset=...)` 和 `LoginView.as_view()`：接口会列出，不查框架替它读写的表。
- `filterset_class` 查的表，以及 Django 自带的管理后台。
- 运行时才拼出来的路由，例如循环一份清单、按名字导入的。
- GraphQL、gRPC、Tornado、aiohttp、Django Ninja 等框架的接口。

TypeScript 和 JavaScript：

- tRPC、GraphQL、ts-rest、Remix 和 React Router 的 `loader`、SvelteKit、Nuxt，以及 Next.js 的服务端动作。
- 传入的参数会不会让某一段不执行。例如 `parse(req, {skipAuth: true})` 仍会列出登录检查要读的表。
- 只在运行时才知道的函数，例如 `handlers[name]` 里的 `name`。能看出有哪几个时，每个都列出。
- 类型写成 `any`、又看不出是什么的对象。项目里有同名方法时会标为“查不到去向”。
- 启动时或后台执行一次的代码读写的表，例如只在启动时写入的表。反复执行的见上面的 `setInterval`，用 `setTimeout` 一次次重新安排的不算。
- 自己判断路径时用 `includes` 判断，例如 `const isPlan = path.includes("/plan")`。正则表达式里可选的段再靠它区分时，会列出不存在的接口。
- 从路径里取出的值先是空、后面再补上时，没有值就提前返回的代码，后面读写的表仍会算给所有接口。
- 几个判断写在同一行时，例如 `if (id) { if (req.method !== "PUT") return null; … }`，方法可能显示成 `ANY`，也可能漏掉这个接口。
- 按域名分开的接口。同一个路径在两个域名下做不同的事时，会列成两条，不写域名。
- 单独 `.sql` 文件里的查询，以及 Sequelize、Objection 等其他库。

前端：

- Svelte、Angular 的模板和路由、Nuxt、TanStack Router、React Router 的文件路由，以及模板引擎生成的页面。
- 链接、图片、`location.href` 和表单 `action` 打开的地址，WebSocket，以及用生成的客户端代码或 tRPC 发的请求。
- 一个变量可能是 8 种以上的组件或函数时不展开，例如很长的插件列表。
- 分几次往同一个全局对象上加的内容，例如先写 `window.App = {}`，再写 `window.App.api = …`。
- 存在变量里、后来才改的地址，例如 `ref("")`，当作运行时才知道。
- 页面里的条件：只有管理员看得到的按钮，也会列在这个页面下。

## 接口可能没找全

有接口声明看不懂、有地址没有接进任何列表，或者用到了还不支持的框架时，每个回答都会带上一句提示，写明有几处、在哪里：

```
注意：接口可能没找全。有 4 处接口或任务的声明看不懂，没有收录：zerver/lib/integrations.py:386、zproject/urls.py:864 等；用到了 Tornado，还不支持，它的接口没有收录（zerver/tornado/application.py:19）。没列出不等于没有影响，请在源码里搜索确认。
```

- 命令行的 `chain`、`impact`、`trace`，两个网页的顶部，和 MCP 的回答里都有。
- `--json` 和 MCP 里是 `incomplete` 字段：`text` 是这句话，`declarations` 是处数和前 5 个位置，`frameworks` 是不支持的框架。没有要提示的，命令行的 JSON 里是空值，MCP 里没有这个字段。`chain --json` 的 `unclear` 有全部位置。
- 没有提示也不代表一定找全了：完全认不出来的写法，不会有提示。不支持的框架只查 Python 和 Java。

## 准确程度

### 接口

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

2026-12-29 又在两个大项目上核对了地址。答案由 Django 自己加载项目的 `urls.py` 得到，其他代码用替身代替，所以只核对地址，没有核对函数和表：

| 项目 | 以前找到的接口 | 现在 | Django 加载出的地址 | 其中找到的 | 用时 |
| --- | --- | --- | --- | --- | --- |
| [sentry](https://github.com/getsentry/sentry) | 0 | 1,332 | 965 | 965 | 约 4 分钟 |
| [zulip](https://github.com/zulip/zulip) | 37 | 715 | 396 | 396 | 约 1 分钟 |

- 一个地址有几种方法时算几个接口，所以接口比地址多。
- 另外列出的地址，多数要打开某项设置才有，例如调试页面和付费功能，没有逐个核对。
- zulip 的第三方消息接入地址在运行时才拼出来，没有收录，会提示。
- [saleor](https://github.com/saleor/saleor) 主要用 GraphQL，只找到 9 个接口，会提示不支持。

### 接口以外的起点

2026-12-26 在这些公开项目上运行，格子里是收录的个数，括号里是其中查到表的：

| 项目 | 定时任务 | 后台任务 | 命令 |
| --- | --- | --- | --- |
| [paperless-ngx](https://github.com/paperless-ngx/paperless-ngx) 的 `src` | 9（8） | 17（14） | 16（15） |
| [DefectDojo](https://github.com/DefectDojo/django-DefectDojo) | 8（6） | 34（31） | 42（30） |
| [redash](https://github.com/getredash/redash) | 0 | 12（10） | 34（25） |
| [pontoon](https://github.com/mozilla/pontoon) | 0 | 8（7） | 17（16） |
| healthchecks | 0 | 0 | 17（12） |

同样由 Claude 核对，没有别人复核：

- 用文字搜索另数了前四个项目里任务和命令的声明，都收录了，没有漏。
- 随机抽了 20 个起点读源码。没有多出来的表。3 个还会经第三方包写通知表，没有列出；1 个漏了一张表（通过 `related_name` 取的）；
  4 个没查到表，因为函数或模型运行时才确定，其中 3 个由此改为标出“查不到去向”。
- paperless-ngx 的运行时间来自环境变量，9 个定时任务都标了“不能从源码确定”。DefectDojo 的 8 个都写出了时间。
- redash 的定时任务用 rq-scheduler，一个也没有收录。
- APScheduler 只在 [MoviePilot](https://github.com/jxxghp/MoviePilot) 上看过：26 处都收录了，
  其中 22 处交给同一个转发函数，查不到真正执行的函数。
- 消息消费只在 [pika](https://github.com/pika/pika) 和 [FastStream](https://github.com/ag2ai/faststream) 自带的例子上看过，没有在真实业务项目上验证。

### TypeScript 和 JavaScript 的接口

2026-12-26 在这些公开项目上运行。用时含第一次建立索引：

| 项目 | 写法 | 接口 | 查到表的 | 用时 |
| --- | --- | --- | --- | --- |
| [cloudflare_temp_email](https://github.com/dreamhunter2333/cloudflare_temp_email) | Hono，D1 | 143 | 122 | 约 11 秒 |
| [umami](https://github.com/umami-software/umami) | Next.js，Prisma | 217 | 211 | 约 18 秒 |
| [documenso](https://github.com/documenso/documenso) | Hono 和 Next.js，Prisma 和 Kysely | 110 | 63 | 约 36 秒 |
| [node-express-realworld-example-app](https://github.com/gothinkster/node-express-realworld-example-app) | Express，Prisma | 20 | 19 | 不到 1 秒 |
| [nestjs-realworld-example-app](https://github.com/lujakob/nestjs-realworld-example-app) | NestJS，TypeORM | 21 | 20 | 不到 1 秒 |
| [DoulorCloud](https://github.com/Doulor/DoulorCloud) | 路由列表，D1 | 672 | 642 | 约 47 秒 |
| [calends](https://github.com/imetn/calends) | 自己判断路径，D1 | 155 | 155 | 约 33 秒 |
| [OpenArtifacts](https://github.com/Brevilabs/OpenArtifacts) | 自己判断路径，D1 | 73 | 60 | 约 6 秒 |
| [ovid](https://github.com/GabrielDrapor/ovid) | 自己判断路径和 Hono，D1 | 56 | 49 | 约 6 秒 |
| [sharemylogin](https://github.com/elandio-com/sharemylogin) | 自己判断路径，D1 | 12 | 7 | 不到 1 秒 |

同样由 Claude 读源码核对，没有实际运行，也没有别人复核：

- calends、ovid 和 DoulorCloud 的数字是 2026-12-28 改进“自己判断路径”以后的，其余是 2026-12-26 的。
  改进前后逐条比较了 7 个项目的接口和表。多出来的接口来自正则表达式里可选的段和取出的值，例如 ovid 的 `/api/book/{param}/chapters`。
  calends 有 6 条不存在的接口去掉了，例如 `POST /api/people/{param}`，它其实只在路径末尾有 `/merge` 时才接受 `POST`。
  calends 需要登录的写接口原来漏了检查登录要读的表，现在列出。没有再随机抽查。
- 用文字搜索另数了两个项目的声明：umami 的 `src/app` 里导出了 214 个处理函数，cloudflare_temp_email 有 142 处，都收录了。
- 随机抽了 24 个接口，对照源码看路径、函数和表。抽查时发现 calends 有 5 个以上的接口方法写错，
  OpenArtifacts 有 12 条其实不是接口，都已修正。修正后还有 1 个多列了表：umami 的 `/api/2fa/verify`
  跳过了登录检查，结果仍列出登录检查要读的表。
- 这 24 个里没有发现漏掉的表。documenso 的多数功能走 tRPC，所以大部分没有收录。
- Koa、Fastify、itty-router，以及 Drizzle、Mongoose、Knex 和 Supabase 只用自己写的小例子测过，没有在真实项目上验证。

### Java 的接口

2026-12-29 在这些公开项目上运行。用时含第一次建立索引：

| 项目 | 表的写法 | 接口 | 查到表的 | 用时 |
| --- | --- | --- | --- | --- |
| [spring-petclinic](https://github.com/spring-projects/spring-petclinic) | JPA | 17 | 15 | 不到 1 秒 |
| [spring-boot-realworld-example-app](https://github.com/gothinkster/spring-boot-realworld-example-app) | MyBatis | 19 | 19 | 不到 1 秒 |
| [RuoYi-Vue](https://github.com/yangzongzhuan/RuoYi-Vue) | MyBatis | 147 | 125 | 约 2 秒 |
| [eladmin](https://github.com/elunez/eladmin) | JPA | 151 | 138 | 约 2 秒 |
| [mall](https://github.com/macrozheng/mall) | MyBatis | 246 | 229 | 约 3 秒 |
| [ruoyi-vue-pro](https://github.com/YunaiV/ruoyi-vue-pro)，约 1 万个 Java 文件 | MyBatis-Plus | 4,365 | 4,324 | 约 90 秒 |

由写这个功能的 Claude 读源码核对，没有编译和运行这些项目，也没有别人复核：

- 用另写的文字搜索数了接口声明，对上了。第一次数的时候，搜索和 reqkb 都漏了 eladmin 的 7 个接口，它们写在项目自己的注解（`@AnonymousGetMapping` 等）上，
  后来由代码审查指出，已补上。所以两边都数到不等于没有漏。ruoyi-vue-pro 比文字搜索多 15 处，看了其中 5 处，是地址里的 `/**` 被文字搜索当成了注释。
- 核对了 36 个接口的表和读写：spring-petclinic 全部 17 个，另外五个项目里 19 个。没有多出来的，也没有漏的。
  但这次核对没有看出 ruoyi-vue-pro 漏了 `@PreAuthorize` 查的 4 张权限表，后来由代码审查指出，已补上，涉及 3,188 个入口。
  核对时发现的问题已经改了规则，所以这个数字不能当作没见过的项目的准确率。
- 没查到表的接口，没有逐个核对。看过名字的多是登录信息、文件上传、缓存和验证码。
- 上面这次核对时，过滤器和切面还不算在内；现在认得常见的写法，见上面的 [Java](#java)。
- [spring-petclinic-rest](https://github.com/spring-petclinic/spring-petclinic-rest) 的控制器接口在编译时生成，只收录了 1 个接口，其余位置写在提示里。
- WebFlux、Feign、Quartz 和多数消息监听只用自己写的小例子测过，或只在 ruoyi-vue-pro 上看过几处。

### 前端的页面和请求

2026-12-26 在前后端都公开、放在同一个仓库里的项目上运行，其中 DoulorCloud、calends 和 ovid 是 2026-12-28 重新运行的：

| 项目 | 前端写法 | 页面 | 对上接口的请求 | 没对上的 | 页面能走到的接口 |
| --- | --- | --- | --- | --- | --- |
| cloudflare_temp_email | Vue 和 React，axios | 8 | 247 | 3 | 143 个里的 133 |
| umami | Next.js，自己包的 `useApi()` | 64 | 166 | 13 | 217 个里的 172 |
| DoulorCloud | React Router，自己包的 `request()` | 49 | 560 | 8 | 672 个里的 538 |
| calends | React，自己包的 `api()` | 3 | 114 | 5 | 155 个里的 94 |
| ovid | React，`fetch` | 1 | 42 | 1 | 56 个里的 29 |
| sharemylogin | React Router，`fetch` | 3 | 7 | 0 | 7 个里的 5 |

同样由 Claude 读源码核对，没有别人复核：

- 随机抽了 82 处对上的请求，看它的方法、地址和接口。没有对错的。ovid 有 3 处只对到范围更大的 `/api/{path:*}`，
  没有对到它里面更具体的那一条，其中 2 处已修正。
- 页面走不到的接口，用文字搜索在前端代码里找它们的路径。cloudflare_temp_email 没有漏。
  calends 漏了 11 个，因为页面放在很长的模块列表里，超过了 8 种。ovid 漏了 1 个，它发请求的函数是从参数传进来的。
  DoulorCloud 剩下的看了 4 组，前端写了函数但没有地方调用。umami 剩下的没有逐个核对。
- 没对上的请求多数是真的不经过本项目的接口，例如上传到对象存储、读取语言文件、检查新版本。
- documenso 用 tRPC，页面的请求一处也没有对上。

### 相关需求

**相关需求**在 healthchecks 上核对。它的提交常写所解决的 GitHub issue 编号，用 `--id '(?<![\w/])#\d{1,5}(?!\d)'` 运行，免得把网址里的数字当成编号，
有 61 条对得上调用链。随机抽了 20 条，对照各自提交的改动看标出的函数、接口和表。
第一批 9 条里有 2 条把空行的改动算成了改过模型，已修正；其余没有发现标错的。这同样由 Claude 核对，没有别人复核。

### 边界

另外两个项目说明了边界。[flaskbb](https://github.com/flaskbb/flaskbb) 用自己的函数注册路由，一个接口也没有收录，
只列出了看不懂的位置。[fastapi-realworld-example-app](https://github.com/nsidnev/fastapi-realworld-example-app)
的 19 个接口都收录了，但查询写在 `.sql` 文件和 PyPika 里，没有查到表。
