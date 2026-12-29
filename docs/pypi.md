# 码需知 reqkb

全称“需求代码知识库”：查每条需求改了哪些代码，改一处会影响哪里，一个接口经过哪些函数、读写哪些表。
在本地运行，不调用大模型，不上传代码。

Which code each requirement changed, and what a change affects. Runs locally, without a language model.

## 安装

需要 Python 3.10 以上：

```bash
pipx install reqkb
```

项目里有 Java、TypeScript 或 JavaScript 时，连同解析器一起装：

```bash
pipx install "reqkb[languages]"
```

## 用

在项目目录里运行：

```bash
reqkb impact src/app/export.py       # 这个文件为哪些需求改过，现在被谁用到
reqkb chain "POST /posts/3/update"   # 这个接口经过哪些代码，读写哪些表
```

- [在你的项目里用](https://github.com/zhanglunet/req-code-kb/blob/main/docs/use-in-your-project.md)
- [给 AI 工具装技能](https://github.com/zhanglunet/req-code-kb/blob/main/docs/skills.md)
- [网站和在线演示](https://req-code-kb.pages.dev)
