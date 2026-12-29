# 发布到 PyPI 和 npm

前两节只做一次。之后每次发布，只要在 GitHub 上点一下。

顺序不能反：npm 包会从 PyPI 装 `reqkb` 命令，所以先发 PyPI。

## 1. PyPI（只做一次）

1. 注册并登录 [PyPI](https://pypi.org/account/register/)，按提示打开两步验证。
2. 打开 [Publishing](https://pypi.org/manage/account/publishing/)，在 GitHub 那一栏填下面几项，点 Add：

   | 要填的 | 填什么 |
   | --- | --- |
   | PyPI Project Name | `reqkb` |
   | Owner | `zhanglunet` |
   | Repository name | `req-code-kb` |
   | Workflow name | `publish.yml` |
   | Environment name | 不填 |

3. 打开仓库的 [publish 工作流](https://github.com/zhanglunet/req-code-kb/actions/workflows/publish.yml)，点 Run workflow。
   这一步会真正发布。第一次运行时 npm 那一项会提示还没有这个包，属于正常。

填完第 2 步不会占住名字，到第 3 步发布成功才算，所以两步接着做。

## 2. npm（只做一次）

第一版要在自己电脑上发，之后才能交给 GitHub。需要 Node.js 22.14 以上：

```bash
git clone https://github.com/zhanglunet/req-code-kb
cd req-code-kb/npm
npm login
npm publish
```

再运行下面这条，允许 GitHub 以后替你发布：

```bash
npx npm@latest trust github reqkb --repo zhanglunet/req-code-kb --file publish.yml --allow-publish
```

`npm login`、`npm publish` 和最后一条都可能打开浏览器，要你确认。

## 以后每次发布

打开 [publish 工作流](https://github.com/zhanglunet/req-code-kb/actions/workflows/publish.yml)，点 Run workflow。它会：

- 把 `main` 上的代码发到 PyPI 和 npm；
- 在 [Releases](https://github.com/zhanglunet/req-code-kb/releases) 里放上给网页端用的技能压缩包。

版本号是 `0.2.` 加提交数，自动生成，不用改。发布出去的版本不能覆盖，也不能重新用同一个号；同一个提交再点一次，不会重复发。

## Cursor 和 Codex 插件

配置文件在仓库里，合并后就能用，不用另外发布。想进 Cursor 官方市场，要在 [Cursor 的提交页](https://cursor.com/marketplace/publish)提交仓库地址，由对方审核。
