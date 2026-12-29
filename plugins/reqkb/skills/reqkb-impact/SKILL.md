---
name: reqkb-impact
description: 改代码前查影响。用户问“改这个会影响谁”“谁在用这个函数或文件”“这段代码是为哪条需求写的”“某条需求改了哪些代码”时使用；动手修改、重命名或删除已有的函数、文件、接口、数据表之前也使用。Use before changing, renaming or deleting existing code, or when asked what a change affects, who uses a file or function, or which requirement a piece of code came from.
---

# 改代码前查影响

`reqkb impact` 从 Git 提交里的需求编号和代码的调用关系，查出一个文件或函数为哪些需求改过、现在被谁用到。
它在本地运行，不调用大模型，不上传代码。

## 1. 确认能用

```bash
command -v reqkb && reqkb --version
```

没有这个命令时：

- 用户在问影响范围：说明要装 `reqkb`，**征得同意后**再运行 `pipx install git+https://github.com/zhanglunet/req-code-kb`（需要 Python 3.10 以上）。
- 你只是在改代码前顺手查：不要为此打断用户。改用文本搜索，最后提一句装了 `reqkb` 可以查得更全。

装完仍找不到命令时，运行 `pipx ensurepath` 后重开终端，或者直接用 `~/.local/bin/reqkb`。

用户不同意安装，就用文本搜索回答，并说明没有用 `reqkb`。

## 2. 查

在项目目录里运行，按要改的东西选一条：

```bash
reqkb impact src/app/export.py          # 文件
reqkb impact src/app/export.py:save     # 函数或类，重名时一定要带路径
reqkb impact PRD-31                     # 需求
reqkb impact table:post                 # 数据表
reqkb impact 订单                       # 业务对象，项目里有 ontology/manifest.json 时才行
```

- 第一次要分析整个仓库，可能要几十秒。同一个提交再查就很快。
- 每类最多列 20 条。看到“另有 N 个”又需要全部时，加 `--json` 存到临时文件再筛选，不要整份读进来，它可能有几百 KB。字段见 [json.md](references/json.md)。
- 退出码 2 表示没找到，或者有几个同名的。从列出的候选里选完整写法再查。
- 查的是最近一次提交，没提交的改动不在里面。
- 说提交没写需求编号时，看 `git log --oneline` 里编号的写法，用 `--id` 指定，例如 `--id 'JOB-\d+'`；只有 PR 号的项目用 `--id '#\d+'`。
- 说“没有分析”时，它不知道谁在用这段代码，要用文本搜索。TypeScript 和 JavaScript 可以加 `--language typescript --language javascript`，
  缺解析器时，征得同意后运行 `pipx install --force "reqkb[languages] @ git+https://github.com/zhanglunet/req-code-kb"`。

## 3. 用结果

- **为哪些需求改过**：你的改动不要破坏它们。拿不准时去读需求的来源文档或那几个提交。
- **用到它的代码**：改了参数、返回值或行为，逐个打开检查。“同一文件里用到它的”单独一行，不算在文件数里，也要检查。
- **可能用到它的代码**：多数只是名字相同，打开那几行确认。
- **用到它的测试**：改完至少跑这些。
- **会影响的接口和表**：告诉用户。要看中间经过哪些函数，用 `reqkb chain`。

## 没列出来不等于没有

漏掉时不一定有提示。只能说“`reqkb` 没有查到”，不能说“没人用”“不受影响”。
删代码、改接口或改表之前，另外用文本搜索函数名、接口地址、表名和字段名确认。按名字动态加载、通过命令行或网络调用的都查不到。

## 怎么回答

先说结论：影响大不大，主要影响哪里。再列要检查的代码和要跑的测试，都带文件路径。最后说明哪些是文本搜索补查到的，哪些没有查到。
