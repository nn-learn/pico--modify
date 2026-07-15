"""集中化的边界规则层（batch3 改进 7.1 第二步）。

PDF 7.1 第二步明确要求：把散落在各处的"哪些工具默认允许、哪些必须确认、
哪些路径不能碰、哪些命令绝对不能跑、不同运行模式下的动作边界"收敛成
一套清楚、可配置、可扩展的规则层。

设计约束（严格遵守 pico 现有哲学）：
- 纯数据 + 纯函数，零外部依赖，不引入运行时状态。
- 本模块只是"可选的规则容器 + 判定函数"，是否接入由上层决定；
  不接入时 pico 现有的 approve() / validate_tool() 行为完全不变。
- 与 batch2 的 tool_approval_overrides 完全兼容：
  PolicyRules.approval_by_risk_class 可以直接喂给 Pico(tool_approval_overrides=...)。
"""

from dataclasses import dataclass, field
from typing import Dict, List


# 与 runtime 的三态审批语义保持一致。
APPROVAL_MODES = ("ask", "auto", "never")
RUN_MODES = ("default", "read_only", "shadow")


@dataclass
class PolicyRules:
    """一份可序列化、可配置的边界规则。

    字段对应 PDF 7.1 第二步点名的几件事：
    - approval_by_key：per-tool / per-risk-class 审批档位（喂给 tool_approval_overrides）
    - write_path_denylist：绝对不能写的路径 glob（如 .git/、**/.env）
    - shell_command_denylist：绝对不能跑的命令片段（硬禁止）
    - shell_command_asklist：需要确认才能跑的命令片段（Ask First）
    - allowed_tools：白名单（复用 Pico 现有的 allowed_tools 机制）
    - run_mode：default / read_only / shadow
    """

    approval_by_key: Dict[str, str] = field(default_factory=dict)
    write_path_denylist: List[str] = field(default_factory=list)
    shell_command_denylist: List[str] = field(default_factory=list)
    shell_command_asklist: List[str] = field(default_factory=list)
    allowed_tools: List[str] = field(default_factory=list)
    run_mode: str = "default"

    def __post_init__(self):
        # 校验放在构造期，保证一旦拿到 PolicyRules 就一定是合法的。
        for key, value in self.approval_by_key.items():
            if not str(key).strip():
                raise ValueError("approval_by_key key must be a non-empty string")
            if value not in APPROVAL_MODES:
                raise ValueError(
                    f"approval_by_key[{key!r}] must be one of {list(APPROVAL_MODES)}"
                )
        if self.run_mode not in RUN_MODES:
            raise ValueError(f"run_mode must be one of {list(RUN_MODES)}")

    # --- 转换成 Pico 现有参数，方便无缝接入 ---

    def to_tool_approval_overrides(self):
        """转成 Pico(tool_approval_overrides=...) 可直接消费的 dict。"""
        return dict(self.approval_by_key)

    def to_allowed_tools(self):
        """转成 Pico(allowed_tools=...)，空则返回 None（等于不限制）。"""
        return list(self.allowed_tools) if self.allowed_tools else None

    # --- 纯判定函数（供上层可选调用，不自动生效） ---

    def is_write_path_denied(self, path):
        """路径是否命中写入黑名单（简单子串/后缀匹配，不做完整 glob 引擎）。"""
        text = str(path)
        for pattern in self.write_path_denylist:
            token = str(pattern).replace("**/", "").replace("*", "").strip("/")
            if token and token in text:
                return True
        return False

    def classify_shell_command(self, command):
        """把一条 shell 命令分类成 deny / ask / allow。

        deny 优先于 ask。匹配是子串包含，命中即返回，语义保守。
        """
        text = str(command)
        for frag in self.shell_command_denylist:
            if str(frag).strip() and str(frag) in text:
                return "deny"
        for frag in self.shell_command_asklist:
            if str(frag).strip() and str(frag) in text:
                return "ask"
        return "allow"

    def to_dict(self):
        return {
            "approval_by_key": dict(self.approval_by_key),
            "write_path_denylist": list(self.write_path_denylist),
            "shell_command_denylist": list(self.shell_command_denylist),
            "shell_command_asklist": list(self.shell_command_asklist),
            "allowed_tools": list(self.allowed_tools),
            "run_mode": self.run_mode,
        }

    @classmethod
    def from_dict(cls, data):
        data = dict(data or {})
        return cls(
            approval_by_key=dict(data.get("approval_by_key", {})),
            write_path_denylist=list(data.get("write_path_denylist", [])),
            shell_command_denylist=list(data.get("shell_command_denylist", [])),
            shell_command_asklist=list(data.get("shell_command_asklist", [])),
            allowed_tools=list(data.get("allowed_tools", [])),
            run_mode=str(data.get("run_mode", "default")),
        )


def default_policy_rules():
    """一份保守的默认规则：只读放行，写/执行需确认，明显危险命令硬禁。

    仅作为示例 / 起点，默认不被 pico 自动加载——由上层显式选用。
    """
    return PolicyRules(
        approval_by_key={
            "read": "auto",
            "write": "ask",
            "execute": "ask",
            "spawn": "auto",
        },
        write_path_denylist=[".git/", "**/.env"],
        shell_command_denylist=["rm -rf /", ":(){:|:&};:"],
        shell_command_asklist=["pip install", "npm install", "curl", "wget"],
        run_mode="default",
    )
