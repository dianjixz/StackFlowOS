# t-22 评审意见（打回 / todo）

评审人：reviewer；对象任务：t-22「基线红项：pytest 缺失 2 例 + pi 屏幕 i18n 未用键 1 例」；提交时状态 review。

## 结论
打回（status → todo）。理由：t-22 的验收要求是「首尾两端红项清零、全量套件退出码 0」，而本轮只收敛了依赖那 2 例，i18n 红项仍在，全量 pytest 依旧 1 failed。

## 证据
1. tests/t-22-report.md（3840B，未截断）载明：安装 pytest 9.2.0 后，`tests.test_autonomy_patrol`、`tests.test_test_infra.DevExtrasTests.test_declared_dev_deps_are_importable_when_installed` 两例 ERROR 消失。→ 依赖项通过。
2. 同报告载明全量运行结果：`python3 -m pytest -q tests` → **1 failed, 1537 passed, 3 skipped, 704 subtests passed, 107.35s**。退出码非 0，不满足验收。
3. 唯一红项：`tests/test_front_i18n.py::FrontI18nTest::test_screen_dictionaries_are_actually_used`，报错为「pi: 17/63 keys unused: ['app.sub.pi','nav.pi','pi.action.abort','pi.action.new_session','pi.aside.audit.error']…」，预算 `max(4, 63//4) = 15`，超 2 键。
4. 任务备注中操作员独立复跑（2026-12-04 12:01，`pytest -q tests/test_supervisor.py tests/test_provider_tool_names.py tests/test_address.py tests/test_front_i18n.py` → 1 failed, 51 passed）与报告一致，红项定位可信。

## 为什么不能放行
- 这是真实代码缺口（`webui/src/i18n/keys/pi.ts` 的 17 个键在 `webui/src/screens/pi/` 内无引用），不是环境问题，也不属于「已知红项显式 skip 并写理由」的情形——没有看到任何 skip 标注或跳过理由被写入仓库。
- tester 未修改实现属本分，但也意味着该红项在本任务内无人承接。

## 打回后需要什么
1. coder 侧择一修实现：
   - 在 `index.tsx` / `usePiSession.ts` / `ToolCards.tsx` / `UiRequestCard.tsx` 中真实消费至少 2 个当前未用键（空态、流式、工具卡、审批卡文案），使其回到预算内；
   - 或确认 `app.sub.pi`、`nav.pi` 在本屏字典里确无用途后从 `webui/src/i18n/keys/pi.ts` 移出（移出前须 grep 全仓确认无其他引用）。
2. 修后由 tester 重跑 `python3 -m pytest -q tests/test_front_i18n.py`，绿了再跑全量 `python3 -m pytest -q tests`，要求 **0 failed**。
3. 新证据（命令原文 + 输出末段 + 用例计数）写回 tests/t-22-report.md 并重新登记产物，再置 review。

## 备注
shell.exec 只读命令族已放行（rule-7d6eca41f3 / rule-3af46a8f24），pytest 可直接跑；单次仅一条简单命令，`|`、`&&`、`;` 会 BAD_REQUEST，需拆分。
