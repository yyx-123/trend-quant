"""代码血缘指纹（详设 §5.6 可复现性锚点）。

只取 `rev-parse --short HEAD` 的缺陷（T001/N7 实证）：研究/回测会话与开发
会话共用一个工作区时，**未提交改动不进入血缘**——E0011/E0012 依赖当时未
提交的 B1 修复才跑得完，台账却只记着提交号 2582c49，按记录复现不出来；
N7 的处置建议正是"run 血缘增加工作树指纹"。

故指纹 = `<sha>`，工作树有改动时追加 `-dirty+N`（N = 改动/未跟踪文件数）：
`-dirty` 让"这条 run 的口径不在任何提交里"一眼可见，`+N` 给出规模。

best-effort：非 git 环境 / git 不可用返回空串，绝不阻断回测；超时 5s。
"""

from __future__ import annotations

import subprocess

_GIT_TIMEOUT_S = 5


def _git(*args: str) -> str:
    try:
        out = subprocess.run(
            ["git", *args],
            capture_output=True, text=True, timeout=_GIT_TIMEOUT_S, check=False,
        )
    except Exception:
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def current_git_hash() -> str:
    """`<short-sha>` 或 `<short-sha>-dirty+N`（工作树有未提交/未跟踪改动）。"""
    sha = _git("rev-parse", "--short", "HEAD")
    if not sha:
        return ""
    porcelain = _git("status", "--porcelain")
    if not porcelain:
        return sha
    changed = sum(1 for line in porcelain.splitlines() if line.strip())
    return f"{sha}-dirty+{changed}" if changed else sha
