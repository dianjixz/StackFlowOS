"""t-18: insert brief quality gate into stackflowos/projects/health.py."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TARGET = ROOT / "stackflowos" / "projects" / "health.py"

HELPER = '''

#: brief 上限：超过就是「摘抄堆积」，不是门牌。
_BRIEF_MAX_CHARS = 600
#: brief 里不该出现的元数据/原文摘录特征。
_BRIEF_METADATA_MARKERS = ("来源：", "来源:", "同步时点", "任务总数",
                           "备注显示", "达到最大步数")
_BRIEF_QUOTE_MARKERS = ("备注显示", "达到最大步数", "工具结果：", "[truncated]",
                        "stdout", "进度摘要")


def _brief_issues(text: str) -> list[str]:
    """Return the readability problems of a project brief, worst first."""
    issues: list[str] = []
    body = text or ""
    if len(body) > _BRIEF_MAX_CHARS:
        issues.append(f"brief 过长（{len(body)} 字 > {_BRIEF_MAX_CHARS} 字）")
    meta = [m for m in _BRIEF_METADATA_MARKERS if m in body]
    if meta:
        issues.append("brief 混入元数据：" + "、".join(meta))
    quotes = [m for m in _BRIEF_QUOTE_MARKERS if m in body]
    if quotes:
        issues.append("brief 抄了原文摘录：" + "、".join(quotes))
    if "备注显示" in body or "达到最大步数" in body:
        issues.append("brief 复制了任务备注/worker 报错原文")
    return issues
'''

BRIEF_CHECK = '''
    # 3b. brief quality gate ------------------------------------------------
    if brief_text and workspace is not None \\
            and (workspace / onboarding.BRIEF_FILENAME).is_file():
        try:
            brief_source = (workspace / onboarding.BRIEF_FILENAME).read_text("utf-8")
        except OSError:
            brief_source = ""
        brief_issues = _brief_issues(brief_source) or _brief_issues(brief_text)
        if brief_issues:
            _check(checks, "project.brief", "项目 brief 质量", _WARN,
                   "；".join(brief_issues),
                   fix=("把 brief 压到 ≤400 字，只留四段（目标/现状/下一步/边界），"
                        "删掉「来源：」「同步时点」「任务总数」等元数据和"
                        "「备注显示」「达到最大步数」等原文摘录。"),
                   detail={"chars": len(brief_source or brief_text),
                           "issues": brief_issues})
        else:
            _check(checks, "project.brief", "项目 brief 质量", _OK,
                   f"简短干净（{len(brief_source or brief_text)} 字）")
'''

ANCHOR = "    # 4. task board ---------------------------------------------------------"


def main() -> int:
    src = TARGET.read_text("utf-8")
    if "project.brief" in src:
        print("already patched")
        return 0
    if ANCHOR not in src:
        raise SystemExit("anchor not found")
    src = src.replace(ANCHOR, BRIEF_CHECK.strip("\n") + "\n\n" + ANCHOR, 1)
    helper_anchor = "\ndef _workspace_writable("
    if helper_anchor not in src:
        raise SystemExit("helper anchor not found")
    src = src.replace(helper_anchor, HELPER + "\n" + helper_anchor, 1)
    TARGET.write_text(src, "utf-8")
    print("patched", TARGET)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
