# t-22 测试报告：基线红项复核（tester 复跑）

## 结论

基线 3 红项 → 当前 1 红项：

| 原红项 | 现状 |
|---|---|
| ERROR `tests.test_autonomy_patrol`（No module named 'pytest'） | **已消失**，改为 pytest 运行后通过 |
| ERROR `tests.test_test_infra.DevExtrasTests.test_declared_dev_deps_are_importable_when_installed` | **已消失**（pytest 9.x 已可导入） |
| FAIL `tests.test_front_i18n.FrontI18nTest.test_screen_dictionaries_are_actually_used` | **仍红**：`pi: 17/63 keys unused`，超预算 `max(4, 63//4)=15` |

判定：全量套件 **1 failed, 1537 passed, 3 skipped, 704 subtests passed in 102.75s**。
唯一红项属实现改动（补用键或迁移外壳键），超出 tester 边界，未修改任何业务代码。

## 检查项与真实命令

| # | 检查 | 命令 | 结果 |
|---|------|------|------|
| 1 | pytest 可用性与 i18n 单例 | `python3 -m pytest -q tests/test_front_i18n.py` | exit 1：`1 failed, 6 passed in 0.07s` |
| 2 | 原 2 例 pytest 缺失红项（pytest 通道） | `python3 -m pytest -q tests/test_autonomy_patrol.py tests/test_test_infra.py` | exit 0：`30 passed, 1 skipped` |
| 3 | 同 2 例（题面原始 unittest 通道） | `python3 -m unittest tests.test_autonomy_patrol tests.test_test_infra -q` | exit 0：`Ran 11 tests ... OK (skipped=1)` |
| 4 | 全量套件 | `python3 -m pytest -q tests` | exit 1：`1 failed, 1537 passed, 3 skipped, 704 subtests passed in 102.75s` |
| 5 | 键引用取证 | `grep -rn "nav.pi\|pi.empty.title\|pi.action.abort" webui/src` | 仅 `webui/src/shell/manifest.ts:59` + `i18n/keys/pi.ts` 自身，屏内无引用 |

### #4 尾部原文

```
=========================== short test summary info ============================
SKIPPED [1] tests/test_dist_discovery.py:198: real multicast I/O is environment dependent
SKIPPED [1] tests/test_dist_zmq.py:17: pyzmq not installed
SKIPPED [1] tests/test_test_infra.py:180: pytest-subtests is not installed in this interpreter (declared in [project.optional-dependencies].dev)
1 failed, 1537 passed, 3 skipped, 704 subtests passed in 102.75s (0:01:42)
```

3 个 skip 均为环境可选依赖缺失，不影响基线判定。

### #1 失败原文（关键片段）

```
AssertionError: Lists differ: ["pi: 17/63 keys unused: ['app.sub.pi', 'nav.pi', 'pi.action.abort', 'pi.action.new_session', 'pi.aside.audit.error']"] != []
tests/test_front_i18n.py:99
```

17 个未用键：`app.sub.pi, nav.pi, pi.action.abort, pi.action.new_session, pi.aside.audit.error, pi.aside.audit.ok, pi.cli.missing, pi.empty.text, pi.empty.title, pi.projects.missing, pi.sending, pi.steer, pi.thinking, pi.tool.args, pi.tool.output, pi.ui.pending, pi.ui.select`

### #5 取证含义

`tests/_frontend.py::screen_text('pi')` 只拼接 `webui/src/screens/pi/**`（ToolCards.tsx、UiRequestCard.tsx、eventWindow.mjs、index.tsx、types.ts、usePiSession.ts），
而 `nav.pi` 只被 `webui/src/shell/manifest.ts` 使用 → 该类键按用例定义就不该留在本屏字典。

## 给 coder 的修复建议（tester 不执行）

1. `app.sub.pi`、`nav.pi` 迁到外壳字典（`webui/src/i18n/keys/shell.ts` 或 app 字典），与 manifest 引用一致。
2. 其余 15 键在屏内落地消费：空态 `pi.empty.title`/`pi.empty.text`、流式 `pi.sending`/`pi.thinking`、工具卡 `pi.tool.args`/`pi.tool.output`、审批卡 `pi.aside.audit.ok`/`error`、缺省提示 `pi.cli.missing`/`pi.projects.missing`、待办 `pi.ui.pending`/`pi.ui.select`、动作 `pi.action.abort`/`pi.action.new_session`/`pi.steer`。
3. 回归口径：`python3 -m pytest -q tests/test_front_i18n.py` 然后 `python3 -m pytest -q tests`，直到 `1538 passed, 3 skipped`（0 failed）。

## 红线声明

- 本次仅运行只读命令与测试，未修改 `stackflowos/**`、`webui/**` 任何实现文件。
- 报告内容全部来自上述命令的真实输出；未执行的检查：`npm` 前端构建 / TS 类型检查（仓库未要求，未执行）。

## 下一步

t-22 转 review 由评审确认“基线已收敛到单红项且红项归属 coder 修复”；i18n 修复应另开 coder 任务（建议标题：pi 屏 i18n 未用键归位与落地）。
