"""工作区快照工具。

这个模块负责在 agent 按需读文件之前，先给它一份便宜的“仓库第一印象”。
这份快照刻意保持小而稳定：主要包含 Git 事实和少量白名单项目文档。
"""

import subprocess
import textwrap
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

MAX_TOOL_OUTPUT = 4000
MAX_HISTORY = 12000
# 这些文件最可能直接影响 agent 的行动方式。
# 我们不会预加载整个仓库，只会先给模型一小份“导航包”。
# 前 4 个是最初的白名单；后面 6 个是 batch1 改进 A2 补入的高价值入口文件，
# 覆盖 Make/just 构建、pytest/tox 测试、Rust/Go 项目根，其它项目类型仍然只看前 4 个。
DOC_NAMES = (
    "AGENTS.md",
    "README.md",
    "pyproject.toml",
    "package.json",
    "Makefile",
    "justfile",
    "pytest.ini",
    "tox.ini",
    "Cargo.toml",
    "go.mod",
)
IGNORED_PATH_NAMES = {".git", ".pico", "__pycache__", ".pytest_cache", ".ruff_cache", ".venv", "venv"}
# 目录摘要相关常量（改进 A1）。这里刻意保持很小，只回答“仓库有没有 tests/scripts/docs/…”
# 以及“主要用什么语言”，不做完整目录树。
DIRECTORY_MAP_INTEREST_DIRS = ("tests", "test", "scripts", "docs", "benchmarks", "examples", "src")
DIRECTORY_MAP_LANG_EXTS = {
    ".py": "Python",
    ".js": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".jsx": "JavaScript",
    ".go": "Go",
    ".rs": "Rust",
    ".java": "Java",
    ".rb": "Ruby",
    ".c": "C",
    ".h": "C",
    ".cpp": "C++",
    ".hpp": "C++",
    ".md": "Markdown",
}
DIRECTORY_MAP_LIMIT_CHARS = 400
DIRECTORY_MAP_FILE_SCAN_LIMIT = 400


def now():
    return datetime.now(timezone.utc).isoformat()


def clip(text, limit=MAX_TOOL_OUTPUT):
    text = str(text)
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...[truncated {len(text) - limit} chars]"


def middle(text, limit):
    text = str(text).replace("\n", " ")
    if len(text) <= limit:
        return text
    if limit <= 3:
        return text[:limit]
    left = (limit - 3) // 2
    right = limit - 3 - left
    return text[:left] + "..." + text[-right:]


def _collect_directory_map(repo_root):
    """改进 A1：采集轻量目录摘要。

    只回答两件事：仓库根下有没有 tests/scripts/docs/… 这些高价值入口目录，
    以及主要用什么语言（按扩展名统计，前 5 名）。刻意不做完整目录树，
    保持 prompt 预算可控。任何 IO 失败都会静默返回空字典。
    """
    result = {}
    try:
        repo_root = Path(repo_root)
        # interest_dirs: 只看根下第一层，用 iterdir，不做递归
        dir_hits = {}
        try:
            for entry in repo_root.iterdir():
                if not entry.is_dir():
                    continue
                if entry.name in IGNORED_PATH_NAMES:
                    continue
                if entry.name.lower() not in DIRECTORY_MAP_INTEREST_DIRS:
                    continue
                try:
                    child_count = sum(
                        1
                        for child in entry.iterdir()
                        if child.name not in IGNORED_PATH_NAMES
                    )
                except Exception:
                    child_count = 0
                dir_hits[entry.name] = child_count
        except Exception:
            dir_hits = {}
        if dir_hits:
            result["interest_dirs"] = dir_hits

        # 语言分布：扫根 + 一层子目录，最多看 DIRECTORY_MAP_FILE_SCAN_LIMIT 个文件即停
        lang_counts = {}
        scanned = 0
        try:
            candidates = [repo_root]
            for entry in repo_root.iterdir():
                if entry.is_dir() and entry.name not in IGNORED_PATH_NAMES:
                    candidates.append(entry)
            for base in candidates:
                if scanned >= DIRECTORY_MAP_FILE_SCAN_LIMIT:
                    break
                try:
                    for item in base.iterdir():
                        if scanned >= DIRECTORY_MAP_FILE_SCAN_LIMIT:
                            break
                        if not item.is_file():
                            continue
                        lang = DIRECTORY_MAP_LANG_EXTS.get(item.suffix.lower())
                        if lang:
                            lang_counts[lang] = lang_counts.get(lang, 0) + 1
                        scanned += 1
                except Exception:
                    continue
        except Exception:
            lang_counts = {}
        if lang_counts:
            top = sorted(lang_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
            result["languages"] = dict(top)
    except Exception:
        return {}
    return result


def _collect_diff_summary(cwd, git_func):
    """改进 A3：采集 Git diff 摘要。

    在原来只有 `git status --short` 的基础上，补一层改动规模视角：
    有多少个文件改了、增删了多少行、改动集中在哪些目录。
    完全依赖已有的 git_func（内部有 timeout+异常兜底），失败时返回 {}。
    """
    result = {}
    try:
        shortstat = git_func(["diff", "--shortstat"])
        if shortstat:
            result["shortstat"] = shortstat.strip()

        name_only = git_func(["diff", "--name-only"])
        changed_files = [line for line in name_only.splitlines() if line.strip()]
        if changed_files:
            result["changed_file_count"] = len(changed_files)
            # 改动热点：按顶层目录聚合，取前 3 个
            hot = {}
            for path in changed_files:
                top = path.split("/", 1)[0] if "/" in path else path
                hot[top] = hot.get(top, 0) + 1
            top_hot = sorted(hot.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
            result["hotspots"] = [name for name, _ in top_hot]
    except Exception:
        return {}
    return result


class WorkspaceContext:
    def __init__(
        self,
        cwd,
        repo_root,
        branch,
        default_branch,
        status,
        recent_commits,
        project_docs,
        directory_map=None,
        diff_summary=None,
    ):
        # directory_map / diff_summary 是 batch1 改进 A1 / A3 追加的可选字段。
        # 默认为空字典，保持旧调用（只传前 7 个位置参数）行为不变。
        self.cwd = cwd
        self.repo_root = repo_root
        self.branch = branch
        self.default_branch = default_branch
        self.status = status
        self.recent_commits = recent_commits
        self.project_docs = project_docs
        self.directory_map = dict(directory_map or {})
        self.diff_summary = dict(diff_summary or {})

    @classmethod
    def build(cls, cwd, repo_root_override=None):
        cwd = Path(cwd).resolve()

        def git(args, fallback=""):
            try:
                result = subprocess.run(
                    ["git", *args],
                    cwd=cwd,
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=5,
                )
                return result.stdout.strip() or fallback
            except Exception:
                return fallback

        repo_root = (
            Path(repo_root_override).resolve()
            if repo_root_override is not None
            else Path(git(["rev-parse", "--show-toplevel"], str(cwd))).resolve()
        )
        docs = {}
        # 同时扫描 repo_root 和 cwd，这样在子目录启动时也能看到本地文档；
        # 但用相对路径做 key，避免同一份文档被重复收集。
        for base in (repo_root, cwd):
            for name in DOC_NAMES:
                path = base / name
                if not path.exists():
                    continue
                key = str(path.relative_to(repo_root))
                if key in docs:
                    continue
                docs[key] = clip(path.read_text(encoding="utf-8", errors="replace"), 1200)

        return cls(
            cwd=str(cwd),
            repo_root=str(repo_root),
            branch=git(["branch", "--show-current"], "-") or "-",
            default_branch=(
                lambda branch: branch[len("origin/") :] if branch.startswith("origin/") else branch
            )(git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], "origin/main") or "origin/main"),
            status=clip(git(["status", "--short"], "clean") or "clean", 1500),
            recent_commits=[line for line in git(["log", "--oneline", "-5"]).splitlines() if line],
            project_docs=docs,
            # 改进 A1 / A3：轻量目录摘要 + Git diff 摘要
            directory_map=_collect_directory_map(repo_root),
            diff_summary=_collect_diff_summary(cwd, git),
        )

    def text(self):
        # 这段文本会被塞进 prompt prefix，作为相对稳定的基线上下文。
        commits = "\n".join(f"- {line}" for line in self.recent_commits) or "- none"
        docs = "\n".join(f"- {path}\n{snippet}" for path, snippet in self.project_docs.items()) or "- none"
        base = textwrap.dedent(
            f"""\
            Workspace:
            - cwd: {self.cwd}
            - repo_root: {self.repo_root}
            - branch: {self.branch}
            - default_branch: {self.default_branch}
            - status:
            {self.status}
            - recent_commits:
            {commits}
            - project_docs:
            {docs}
            """
        ).strip()

        # 改进 A1：目录摘要块。空则整块不出，保持与旧行为一致。
        directory_lines = []
        interest_dirs = self.directory_map.get("interest_dirs") or {}
        if interest_dirs:
            summary = ", ".join(f"{name}({count})" for name, count in sorted(interest_dirs.items()))
            directory_lines.append(f"- interest_dirs: {summary}")
        languages = self.directory_map.get("languages") or {}
        if languages:
            summary = ", ".join(f"{name} {count}" for name, count in languages.items())
            directory_lines.append(f"- languages: {summary}")
        if directory_lines:
            directory_block = clip(
                "- directory_map:\n" + "\n".join(f"  {line}" for line in directory_lines),
                DIRECTORY_MAP_LIMIT_CHARS,
            )
            base = base + "\n" + directory_block

        # 改进 A3：Git diff 摘要块。仅当 diff 非空时出现。
        diff_lines = []
        if self.diff_summary.get("shortstat"):
            diff_lines.append(f"- shortstat: {self.diff_summary['shortstat']}")
        if self.diff_summary.get("changed_file_count") is not None:
            diff_lines.append(f"- changed_files: {self.diff_summary['changed_file_count']}")
        if self.diff_summary.get("hotspots"):
            diff_lines.append(f"- hotspots: {', '.join(self.diff_summary['hotspots'])}")
        if diff_lines:
            base = base + "\n- diff_summary:\n" + "\n".join(f"  {line}" for line in diff_lines)

        return base

    def fingerprint(self):
        # 这个指纹用来判断仓库状态是否发生了足够大的变化，
        # 从而决定是否需要重建缓存中的 prompt prefix。
        payload = {
            "cwd": self.cwd,
            "repo_root": self.repo_root,
            "branch": self.branch,
            "default_branch": self.default_branch,
            "status": self.status,
            "recent_commits": list(self.recent_commits),
            "project_docs": dict(self.project_docs),
            # 改进 A1 / A3：把新增的两个基线字段也纳入指纹，
            # 目录摘要和 diff 规模变化都会让 prefix 失效重建。
            "directory_map": dict(self.directory_map),
            "diff_summary": dict(self.diff_summary),
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
