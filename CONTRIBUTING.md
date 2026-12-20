# 参与贡献 · Contributing

欢迎提交问题、改进文档和代码。英文说明见文末。

## 可以从哪里开始

- 带 [`good first issue`](https://github.com/cosmoplat-opensource/cosmo-datamind/labels/good%20first%20issue) 标签的问题范围较小，适合第一次参与。
- 用随仓示例库试用时发现的不清楚、报错或数字对不上，都可以提 issue。请附上问句、页面截图和“查看 SQL”中的语句。
- 英文界面与英文文档、新的数据库驱动、领域技能和示例本体，都是需要帮助的方向。
- 安全问题请不要提公开 issue，按 [SECURITY.md](SECURITY.md) 私下报告。

## 开发环境

```bash
git clone https://github.com/cosmoplat-opensource/cosmo-datamind.git
cd cosmo-datamind
python3 -m venv .venv && source .venv/bin/activate
python -m pip install -r requirements-dev.txt -r requirements-ui.txt
python -m playwright install chromium
python server.py
```

前端行为测试需要 Node.js 22。完整说明见[开发与测试](docs/guide/README.md#开发与测试)。

## 提交改动

1. 从 `master` 新建分支，一个 PR 只做一件事。
2. 行为变更要带测试。先写能复现问题的测试，确认它在改动前失败，再改代码。
3. 提交前运行：

   ```bash
   python scripts/check.py --suite unit
   ```

   它会依次执行静态检查（ruff、mypy）、单元测试、前端行为测试和隔离 HTTP 回归。Python 生产代码的语句与分支综合覆盖率须保持在 99% 以上。改了页面时，再运行 `python scripts/check.py --suite ui`。
4. 改变设计取舍、接口或计算口径时，在 `specs/decisions/` 新增一份决策记录（DR），并在 [specs/map.md](specs/map.md) 登记。格式与状态写法见 [specs/meta.md](specs/meta.md)。每份新 DR 在 [specs/acceptance.json](specs/acceptance.json) 至少登记一条验收条目，写明可观察的行为和对应的测试函数。
5. 不要把逻辑写死在演示库的表名、字段或业务词上。规则应从本体登记的指标契约、关系和数据推导，见[本体术语和指标口径](docs/guides/ontology-contracts.md)。
6. 仓库只收合成数据或可公开的数据。不要提交密钥、`.env`、真实业务数据或运行期生成的 `workdir/` 内容。
7. 文档和界面文字使用简体中文书面语，句子完整、术语统一。

PR 描述请说明改了什么、为什么改、怎样验证。CI 全部通过并经维护者审阅后合并。

## 行为准则

参与本项目即表示同意遵守[行为准则](CODE_OF_CONDUCT.md)。

## 许可

提交的贡献按 [Apache License 2.0](LICENSE) 授权。

---

## English

Issues, documentation fixes and code are all welcome. Issues and pull requests may be written in English or Chinese.

- Look for issues labelled `good first issue`. English UI text and documentation, database drivers, domain skills and example ontologies are areas where help is especially useful.
- Report security problems privately as described in [SECURITY.md](SECURITY.md), not in a public issue.
- Set up the environment with the commands above, then run `python scripts/check.py --suite unit` before opening a pull request. Behaviour changes need tests, and coverage of production Python code must stay at or above 99%.
- Record changes to design, interfaces or metric definitions as a decision record under `specs/decisions/`, list it in `specs/map.md`, and add at least one entry for it to `specs/acceptance.json` that names the tests (see `specs/meta.md`).
- Do not hard-code table names, columns or business terms from the sample database. Derive rules from the metric contracts and relationships registered in the ontology.
- Commit only synthetic or publicly shareable data. Never commit keys, `.env` files or runtime output under `workdir/`.

By contributing you agree to the [Code of Conduct](CODE_OF_CONDUCT.md) and license your work under the [Apache License 2.0](LICENSE).
