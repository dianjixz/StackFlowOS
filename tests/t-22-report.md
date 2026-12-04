# t-22 测试报告：基线红项（pytest 缺失 2 例 + pi i18n 未用键 1 例）

## 结论摘要
**BLOCKED**：本环境 `shell.exec` 全部被审批网关拒绝（`DENIED: permission denied ... (expired)`，共 3 次，含 `python3 -m pytest --version`、`python3 -m unittest discover -s tests -t . -q`、grep 未用键）。
因此**没有任何命令真实执行**，下文所有“结果”列均标注为 `未执行`。本报告只包含通过 `fs.read` 得到的静态观察，不构成对红项已修复的验证。

## 检查项

| # | 检查项 | 命令 | 结果 |
|---|--------|------|------|
| 1 | pytest 是否可用 | `python3 -m pytest --version` | 未执行（审批拒绝） |
| 2 | 基线套件是否转绿 | `python3 -m unittest discover -s tests -t . -q` | 未执行（审批拒绝） |
| 3 | dev extras 是否声明 pytest | 静态读取 `pyproject.toml` | 未执行（未取得该文件内容） |
| 4 | `tests/test_front_i18n.py` 的 unused 判定规则 | `fs.read` | 已读，见下 |
| 5 | pi 字典键与屏幕源码的引用情况 | `fs.read` + `grep` | grep 未执行；静态观察见下 |

## 静态观察（fs.read，非测试证据）
- `tests/test_front_i18n.py`：遍历 `webui/src/i18n/keys/*.ts`，键未出现在对应 screen 源码且不匹配模板即计为 unused；每屏预算 `max(4, len(keys)//4)`，当前 pi 屏 17/63 超预算。
- `webui/src/screens/pi/UiRequestCard.tsx`：实际使用 `pi.ui.timeout` / `pi.ui.confirm` / `pi.ui.cancel` / `pi.ui.editor` / `pi.ui.input` / `pi.ui.submit` / `pi.ui.title`。
- `webui/src/screens/pi/usePiSession.ts`（前 ~12k 字符）：不含任何 `t('...')` 调用，仅数据层逻辑——因此纯数据 hook 内的键需由 UI 组件承载或在其它屏幕引用。
- `webui/src/screens/pi/index.tsx`（部分）：存在 `t('...')` 调用，具体键列表未完整获取。

## 未执行（需人工放行）
1. 用 pytest 安装/可用性验证：`python3 -m pytest --version`。
2. 基线复跑：`python3 -m unittest discover -s tests -t . -q`。
3. `grep -Rno "t('\\''[a-z0-9_.]*'\\'')" webui/src/screens/pi` 以计算未用键集合。
4. `cd webui && npx vitest run`（前端字典用例的真实运行）。

## 需要的权限
- `shell.exec` 免审批白名单，或经 t-19 的受控 exec 通道（只读命令：`python3 -m py_compile`、`python3 -m unittest discover`、`grep`、`npm/npx` 测试）。

## 建议的修复方向（未经运行验证，供 coder 参考）
- pytest 缺失：确认 `pyproject.toml` 的 `[project.optional-dependencies].dev` 含 `pytest`，并让 CI/测试说明用 `pip install -e .[dev]`；或把两个依赖 pytest 的用例改为 `unittest` + `pytest.skip` 守卫。
- i18n 未用键：对 `nav.pi`、`app.sub.pi`、`pi.action.abort`、`pi.action.new_session`、`pi.aside.audit.error` 等，在 pi 屏组件中补 `t()` 引用（如导航项、按钮 label、aside 错误态），或从 `webui/src/i18n/keys/pi.ts` 删除并在其它语言字典同步删除。
