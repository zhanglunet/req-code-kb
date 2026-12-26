# 例子：open-free-router

[open-free-router](https://github.com/zhanglunet/open-free-router) 是一个公开的 Python 项目，已经按
[在你的项目里用](use-in-your-project.md)的四步接入。下面的数字和输出来自它 2026-12-26 的提交 `6051806`。

## 怎么接入的

1. **提交里本来就有编号**，形如 `[PRD-576/T4] 巡检划界断言`，默认写法就能认，不用设置 `id`。
2. **起草图谱文件。** AI 读仓库里 `docs/plans/` 的设计文档，把 46 条需求归成 9 项业务能力，各写一句要解决什么，
   并标出 46 处需求之间的关系和依据的行号。结果是
   [reqkb.json](https://github.com/zhanglunet/open-free-router/blob/main/reqkb.json)，程序入口只有一个：`src/open_free_router/cli.py`。
3. **加工作流**：[requirements-map.yml](https://github.com/zhanglunet/open-free-router/blob/main/.github/workflows/requirements-map.yml)。
   除了合并到主干，改图谱文件的 PR 也会生成一份，方便合并前先看。

422 个提交里，274 个对上了需求编号，其余没写编号。

## 网页上看到什么

首页按业务能力列出需求，颜色表示代码有没有接进程序：

![图谱首页：46 条需求归成 9 项业务能力](images/map-home.png)

| 状态 | 需求 |
| --- | --- |
| 接进了程序 | 9 条 |
| 只能单独运行 | 4 条 |
| 写好了，但程序没用到 | 30 条 |
| 不含程序代码 | 3 条 |

这是接入后最意外的发现：46 条里有 30 条的代码写好了，但从命令入口顺着导入走不到。
它不等于这些代码没有用，按名字动态加载的也会算进来，要逐条核对后再决定接上还是删掉。

点开一条需求，能看到它落在哪些文件上，又从哪里运行：

![PRD-149 的页面：需求、代码文件、由谁带进来、从哪里运行](images/map-requirement.png)

想看最新的网页，打开[图谱的运行记录](https://github.com/zhanglunet/open-free-router/actions/workflows/requirements-map.yml?query=branch%3Amain)，
点最上面那次，再点摘要里的“打开需求和代码图谱”。要先登录 GitHub。

## 命令行里查到什么

![改 failover_audit.py 之前：它为 3 条需求改过，被 3 个代码文件和 8 个测试文件用到](images/figure-problem-light.png)

假设要改 `failover_audit.py`，先查它：

```bash
reqkb impact src/open_free_router/failover_audit.py
```

输出如下，测试只留了前两个：

```text
src/open_free_router/failover_audit.py
paired failover audit hooks (decision before, outcome after).
接进了程序
为 3 条需求改过：
  PRD-174  给每条检查结论标明是实测的、推断的还是存疑的（记下来、看得见、能复现）
  PRD-173  让用户用自己已经付费的后端（BYOS），并能优先使用（接上各家模型）
  PRD-149  每次换后端都成对记下“为什么换”和“换了之后怎样”（记下来、看得见、能复现）
用到它的代码：3 个文件
  src/open_free_router/analytics.py（DOCTOR_RUN_VERDICTS、FAILOVER_DOCTOR_VERDICTS、FAILOVER_OUTCOMES、FAILOVER_QUOTA_BANDS、FAILOVER_QUOTA_CLASSIFICATIONS、FAILOVER_QUOTA_SOURCES 等）  [PRD-174、PRD-149、PRD-059]
  src/open_free_router/cli.py（HONESTY_LABELS、HONESTY_TAGS_ZH、doctor_summary_from_report、honesty_summary_from_report）  [PRD-174、PRD-173、PRD-149、PRD-079]
  src/open_free_router/executor.py（FAILOVER_QUOTA_BANDS、FAILOVER_QUOTA_CLASSIFICATIONS、FAILOVER_QUOTA_SOURCES、FailoverAuditHook、make_audit_hook）  [PRD-149、PRD-096、PRD-059、PRD-060]
用到它的测试：8 个文件
  tests/test_byos_wiring.py（doctor_summary_from_report）  [PRD-173]
  tests/test_doctor_audit.py（AnalyticsAuditHook、doctor_summary_from_report、make_audit_hook）  [PRD-174、PRD-149]
  ……
```

从这里能知道三件事：改它时要照顾 3 条需求的目的；`analytics.py`、`cli.py` 和 `executor.py` 可能受影响；
改完至少要跑列出的 8 个测试文件。

## 这个例子说明不了什么

- 只有这一个项目完整用过，换成提交里不写编号或不是 Python 的项目，能看到的会少很多。
- 需求“要解决什么”是 AI 归纳的，不是需求原文。
- 图谱能不能帮 AI 把代码改得更好，还没有测过。
