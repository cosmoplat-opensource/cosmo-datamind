# DR-208 · 文档站：现有文档发布到 GitHub Pages，带站点地图供搜索引擎收录

状态：accepted。日期：2026-12-18。
实现交付状态：implemented。
关联：
- 页面整理见 `scripts/build_docs_site.py`，站点配置见 `mkdocs.yml`，发布见 `.github/workflows/docs-site.yml`。
- 测试见 `tests/unit/test_docs_site.py`。

## 上下文

项目文档只在 GitHub 和 Gitee 的仓库页里渲染。用搜索引擎查项目名或“Text-to-SQL 毛利率口径”这类问题，搜不到这些文档，仓库的访问来源几乎只有站内跳转。仓库页也没有站内搜索和按主题的目录。

## 决定

1. 用 MkDocs + Material 主题生成静态站，发布到 `https://cosmoplat-opensource.github.io/cosmo-datamind/`。
2. 页面源文件留在仓库原处，仓库里的阅读体验不变。`scripts/build_docs_site.py` 按固定清单把 16 个页面复制到 `.site-src/` 再构建：
   - `README.md` 改名为 `index.md`，`README.en.md` 改名为 `en.md`，其他 `README.md` 改名为所在目录的 `index.md`。
   - 指向清单内页面的相对链接按新位置重算；指向图片的链接保留并复制图片；指向源码、规约、许可证等其他文件的链接改为 GitHub 上的绝对地址，站内不留死链。代码块和行内代码里的内容不改。
   - 写出 `robots.txt`，指向 MkDocs 生成的 `sitemap.xml`。
3. 构建用 `mkdocs build --strict`，并把链接和锚点校验设为警告，页面间链接或锚点失效时构建失败。标题锚点保留中文，与 GitHub 上的 `#开发与测试` 等链接一致。
4. 搜索用 jieba 在构建时给中文分词。
5. 搜索引擎站点验证码从仓库变量 `GOOGLE_SITE_VERIFICATION`、`BING_SITE_VERIFICATION`、`BAIDU_SITE_VERIFICATION` 注入为 meta 标签，未设置时不输出。
6. 工作流在改动文档的 PR 上只构建，不发布；master 有新提交或手动运行时构建并发布。构建依赖固定在 `requirements-docs.txt`，不进服务和测试依赖。
7. 整理脚本属于发布工具，不随服务运行，不计入服务覆盖率；它由 `tests/unit/test_docs_site.py` 单独测试。

## 前置条件

首次发布前，需由仓库管理员在 Settings → Pages 把 Source 设为「GitHub Actions」。

## 不在本次范围

- 不翻译其余中文文档，英文站点只有概览和 MCP 指南两页。
- 不收录 `specs/` 下的设计和迭代记录；需要时从站内链接跳到 GitHub 阅读。
- 不配置自定义域名。
