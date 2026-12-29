# 码需知的标志和配图

标志取自[网站首页](https://req-code-kb.pages.dev/)的三维图：从上到下四层是需求、业务对象、数据表、页面和接口。
一条需求连到一个业务对象，再分到三个页面，意思是“改一处，会牵连到谁”。

| 文件 | 用在哪里 |
| --- | --- |
| `logo.svg`、`logo-512.png` | 浅色背景 |
| `logo-dark.svg`、`logo-dark-512.png` | 深色背景 |
| `logo-small.svg` | 32 像素以下，去掉了连线 |
| `favicon.svg`、`icon-180.png` | 浏览器标签页和手机桌面图标 |
| `hero-light.png`、`hero-dark.png` | README 顶部大图，也可以放进文档 |
| `social.png` | 分享链接时的预览图，1280×640 |

| 层 | 浅色背景 | 深色背景 |
| --- | --- | --- |
| 需求 | `#6d59ab` | `#b7a8e6` |
| 业务对象 | `#c4671a` | `#e6a468` |
| 数据表 | `#35805a` | `#86c7a0` |
| 页面和接口 | `#2673a8` | `#7fb6de` |

空隙是镂空的，不是白色，可以直接放在任何纯色背景上。不要改颜色的顺序，也不要旋转。

## 重新生成

```bash
pip install shapely
python3 tools/brand.py                      # 标志
python3 site/sitegen.py --out /tmp/site
node tools/brand_images.js /tmp/site        # 配图，需要 Playwright
```

首页的三维图变了以后，也要重新生成配图。
