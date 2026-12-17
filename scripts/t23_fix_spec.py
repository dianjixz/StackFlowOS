"""t-23 修复：上一步 patch 把 shell.exec 的 args 声明行截掉了，这里补回。

重建 tools.py 中 shell.exec 的 _spec 调用块：
    _spec("shell.exec", "shell.exec",
          "<描述>",
          {"command": "string", "cwd": "string", "timeout_s": "number"}, "high"),
边界：从 '    _spec("shell.exec", "shell.exec",' 这一行开始，到下一行以 '    _spec(' 开头为止。
幂等：若重建结果与现有内容一致则不改。
"""
from __future__ import annotations

import pathlib
import sys

TARGET = pathlib.Path("stackflowos/agents/tools.py")
HEAD = '    _spec("shell.exec", "shell.exec",\n'
NEW_BLOCK = [
    HEAD,
    '          "在 workspace 内执行 shell 命令。一次只允许一条简单命令，"\n',
    '          "禁止管道/与号/分号/重定向/反引号/美元括号 等组合与重定向操作符"\n',
    '          "（会直接被拒绝，返回 BAD_REQUEST）；需要多步请分多次调用："\n',
    '          "grep 结果过长改用 fs.read 的 offset/max_bytes 分页，"\n',
    '          "统计行数改用 fs.list，连续 cat 用多次 fs.read",\n',
    '          {"command": "string", "cwd": "string", "timeout_s": "number"},\n',
    '          "high"),\n',
]


def main() -> int:
    lines = TARGET.read_text(encoding="utf-8").splitlines(keepends=True)
    try:
        start = lines.index(HEAD)
    except ValueError:
        print("head not found", file=sys.stderr)
        return 1
    end = start + 1
    while end < len(lines) and not lines[end].startswith("    _spec("):
        end += 1
    if end >= len(lines):
        print("next spec not found", file=sys.stderr)
        return 1
    if lines[start:end] == NEW_BLOCK:
        print("already fixed")
        return 0
    print("replacing lines %d-%d" % (start + 1, end))
    lines[start:end] = NEW_BLOCK
    TARGET.write_text("".join(lines), encoding="utf-8")
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
