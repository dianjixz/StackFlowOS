# t-23 评审意见：worker 组合命令卡死（受限管道 vs 契约禁止）

结论：**打回（todo）**。方向（方案 B：工具契约明确禁止）正确，但落地不完整且缺验证证据。

## 一、已核实通过的部分（证据）

1. 决策文档存在：`docs/t-23-shell-composition-decision.md`（3630B）
   - 事实取证与实现一致：
     - `stackflowos/session/operator.py` 的 `_validate_shell_command()` 确实用
       `shlex.shlex(..., punctuation_chars=";&|<>`")`，出现纯控制符 token 或 `$(`
       立即 `raise BadRequest("shell control operators are not allowed; run one simple
       whitelisted command per call")`，并写 `_log_shell(approval:"denied")`；
       该检查发生在命令白名单校验之前（本人实读该函数体）。
     - 因此「即使审批放行，组合命令也必然 BAD_REQUEST」的判断成立，属于第二道硬拦截。
2. 工具契约已改：`stackflowos/agents/tools.py` 中 `_spec("shell.exec", ...)` 的
   description 已写明「一次只允许一条简单命令，禁止管道/与号/分号/重定向/反引号/美元括号…
   需要多步请分多次调用：grep 结果过长改用 fs.read 的 offset/max_bytes 分页，统计行数改用
   fs.list，连续 cat 用多次 fs.read」（本人实读到该段）。
   → 方案 B 的第 1 条（工具说明措辞）**已落地**。

## 二、未完成 / 不通过项

1. **方案 B 第 2 条未落地**：`stackflowos/agents/roles.py` 的 `_CODER_PROMPT` /
   `_TESTER_PROMPT` 里没有任何「禁止 `|` `&&` `;` `>` 反引号 `$()`，多步请分多次调用」的措辞，
   也没有等价替换示例（`grep … | head` → `fs.read` 分页；`cat a && cat b` → 两次 `fs.read`；
   `ls | wc -l` → `fs.list`）。而卡死发生在 worker 侧，提示词不写清楚就等于没改。
   文档第 3 节方案 B 自己列为必须落地的三处，实际只做了 1 处。
2. **文档与代码自相矛盾**：`docs/t-23-shell-composition-decision.md` 开头写
   「状态：待操作员确认（本文件为编码侧评估结论，不含未经批准的代码改动）」，第 5 节写
   「未做任何代码改动；本文件仅为评估产物」；但 `stackflowos/agents/tools.py` 已经被改。
   任务描述明确写「两条路（择一，需操作员决策）」，需要文档记录选了哪条、谁批准的，
   或把状态改成

   「已按方案 B 实施，待评审」。现在两者不一致，无法判定决策闭合。

   （另：`docs/t-23-patch-ready.patch` 与最终代码措辞不同——patch 里写「禁止 | && ; > <」，
   实际代码写「禁止管道/与号/分号/重定向/反引号/美元括号」，patch 已成为过期产物，
   要么更新要么删除，避免后来人误用。）
3. **无任何验证证据**：
   - 没有 `python3 -m py_compile stackflowos/agents/tools.py` 的结果记录；
   - 没有一条命令证明改后的 spec 文本确实进入了工具清单/系统提示（例如打印
     `TOOLS["shell.exec"].description`，或断言 role prompt 含禁止措辞的测试）；
   - 没有说明本次改动是否触碰既有测试（tools/roles 相关测试是否仍绿）。
   本评审人只读产物、不跑 shell，无法代为验证，故不能放行。

## 三、打回要求（最小闭环）

- R1 在 `roles.py` 的 coder（以及 tester，若其也有 shell.exec）提示中补：一次一条简单命令、
  禁止的组合操作符清单、三条等价替换示例。
- R2 更新 `docs/t-23-shell-composition-decision.md`：状态改为「已择方案 B（契约禁止）并实施」，
  记录决策依据与批准来源；删除或更新 `docs/t-23-patch-ready.patch`，使文档与代码一致。
- R3 附验证证据：`python3 -m py_compile` 输出的 pass，以及一条打印
  `TOOLS["shell.exec"].description` 的命令输出（含禁止措辞），并把结果贴进任务备注或产物。
- R4（建议）在 tests 下加一条最小断言测试，防止后人把禁止措辞删掉又回到卡死。

## 四、说明

- 本评审未执行任何 shell 命令（reviewer 无 shell.exec 工具），全部结论基于实读文件：
  `docs/t-23-shell-composition-decision.md`、`docs/t-23-patch-ready.patch`、
  `stackflowos/agents/tools.py`（_spec 区第 209 行附近）、`stackflowos/session/operator.py`
  （_validate_shell_command）、`stackflowos/agents/roles.py`。
