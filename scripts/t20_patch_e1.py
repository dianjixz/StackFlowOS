"""t-20 E1: 给 fs.read 加分页（offset/limit + truncated/next_offset/total_bytes）。

幂等补丁脚本：重复运行不会重复插入。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "stackflowos" / "agents" / "tools.py"

OLD_BODY = '''        max_bytes = _arg_int(args, "max_bytes", DEFAULT_MAX_BYTES, minimum=1,
                             maximum=MAX_READ_BYTES)
        with path.open("rb") as handle:
            raw = handle.read(max_bytes + 1)
        truncated = len(raw) > max_bytes
        body = raw[:max_bytes]
        return {
            "path": str(path),
            "content": body.decode("utf-8", "replace"),
            "truncated": truncated,
            "bytes": len(body),
        }
'''

NEW_BODY = '''        max_bytes = _arg_int(args, "max_bytes", DEFAULT_MAX_BYTES, minimum=1,
                             maximum=MAX_READ_BYTES)
        offset = _arg_int(args, "offset", 0, minimum=0)
        total_bytes = path.stat().st_size
        if offset > total_bytes:
            offset = total_bytes
        with path.open("rb") as handle:
            if offset:
                handle.seek(offset)
            raw = handle.read(max_bytes + 1)
        truncated = len(raw) > max_bytes
        body = raw[:max_bytes]
        if truncated:
            # 不要在 UTF-8 多字节字符中间切断，回退到最后一个完整字符边界。
            for back in range(1, 4):
                if len(body) - back <= 0:
                    break
                try:
                    body[:len(body) - back].decode("utf-8")
                except UnicodeDecodeError:
                    continue
                tail = body[len(body) - back:]
                try:
                    tail.decode("utf-8")
                except UnicodeDecodeError:
                    body = body[:len(body) - back]
                break
        next_offset = offset + len(body) if truncated else None
        return {
            "path": str(path),
            "content": body.decode("utf-8", "replace"),
            "truncated": truncated,
            "bytes": len(body),
            "offset": offset,
            "total_bytes": total_bytes,
            "next_offset": next_offset,
        }
'''

OLD_SPEC = '''    _spec("fs.read", "fs.read", "读取 workspace 内的文本文件",
          {"path": "string", "max_bytes": "integer"}),'''

NEW_SPEC = '''    _spec("fs.read", "fs.read",
          "读取 workspace 内的文本文件（支持 offset/max_bytes 分页，"
          "返回 truncated/next_offset/total_bytes）",
          {"path": "string", "max_bytes": "integer", "offset": "integer"}),'''


def main() -> int:
    text = TARGET.read_text(encoding="utf-8")
    changed = False
    if NEW_BODY in text:
        print("body: already patched")
    elif OLD_BODY in text:
        text = text.replace(OLD_BODY, NEW_BODY, 1)
        changed = True
        print("body: patched")
    else:
        print("body: PATTERN NOT FOUND")
        return 2
    if NEW_SPEC in text:
        print("spec: already patched")
    elif OLD_SPEC in text:
        text = text.replace(OLD_SPEC, NEW_SPEC, 1)
        changed = True
        print("spec: patched")
    else:
        print("spec: PATTERN NOT FOUND")
        return 3
    if changed:
        TARGET.write_text(text, encoding="utf-8")
        print("written:", TARGET)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
