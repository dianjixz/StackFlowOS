"""t-23 方案 B：在 tools.py 的 shell.exec 工具契约里明确禁止组合命令。

只改一处描述字符串，不动任何安全逻辑；幂等（已改过则直接退出）。
"""
from __future__ import annotations

import pathlib
import sys

TARGET = pathlib.Path("stackflowos/agents/tools.py")

OLD = (
    '    _spec("shell.exec", "shell.exec", "在 workspace 内执行 shell 命令",\n'
    '          {"command": "string", "cwd": "string", "timeout_s": "number"}, "high"),'
)

NEW = (
    '    _spec("shell.exec", "shell.exec",\n'
    '          "在 workspace 内执行 shell 命令。一次只允许一条简单命令，"\n'
    '          "禁止 | && ; > < 反引号 $() 等组合/重定向操作符"\n'
    '          "（会直接返回 BAD_REQUEST）；需要多步请分多次调用："\n'
    '          "grep 结果太长改用 fs.read 的 offset/max_bytes 分页，"\n'
    '          "ls|wc -l 改用 fs.list，cat a && cat b 用两次 fs.read",\n'
    '          {"command": "string", "cwd": "string", "timeout_s": "number"}, "high"),'
)

MARKER = "禁止 | && ; > < 反引号"


def main() -> int:
    text = TARGET.read_text(encoding="utf-8")
    if MARKER in text:
        print("already patched")
        return 0
    count = text.count(OLD)
    if count != 1:
        print(f"expected exactly 1 match, found {count}", file=sys.stderr)
        return 1
    TARGET.write_text(text.replace(OLD, NEW), encoding="utf-8")
    print("patched ShellStack spec")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
