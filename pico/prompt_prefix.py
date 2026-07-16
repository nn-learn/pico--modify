"""Stable prompt prefix construction."""

import hashlib
import json
import textwrap
from dataclasses import dataclass

from .workspace import now


@dataclass
class PromptPrefix:
    # prefix 除了文本本身，还带一小份元数据，
    # 这样 runtime 才能明确判断 prefix 是否可以复用。
    text: str
    hash: str
    workspace_fingerprint: str
    tool_signature: str
    built_at: str
    # 改进 D2：把整块 prefix 的指纹拆成三个子块指纹，
    # 让 runtime/report 能回答"是规则、工具表面、还是工作区导致了 cache 失效"。
    # 全部给默认值，保持旧的位置/关键字构造完全兼容。
    rules_hash: str = ""
    tools_hash: str = ""
    workspace_hash: str = ""
    # batch4 改进：把规则壳的纯文本单独保存，
    # 让 harness_workspace 能直接导出 system_prompt 组件而无需反向解析 text。
    # 默认空串，保持旧构造完全兼容。
    rules_text: str = ""


def tool_signature(tools):
    payload = []
    for name in sorted(tools):
        tool = tools[name]
        payload.append(
            {
                "name": name,
                "schema": tool["schema"],
                "risky": tool["risky"],
                "description": tool["description"],
            }
        )
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def build_prompt_prefix(workspace, tools, built_at=None):
    tool_lines = []
    for name, tool in tools.items():
        fields = ", ".join(f"{key}: {value}" for key, value in tool["schema"].items())
        risk = "approval required" if tool["risky"] else "safe"
        tool_lines.append(f"- {name}({fields}) [{risk}] {tool['description']}")
    tool_text = "\n".join(tool_lines)
    examples = "\n".join(
        [
            '<tool>{"name":"list_files","args":{"path":"."}}</tool>',
            '<tool>{"name":"read_file","args":{"path":"README.md","start":1,"end":80}}</tool>',
            '<tool name="write_file" path="binary_search.py"><content>def binary_search(nums, target):\n    return -1\n</content></tool>',
            '<tool name="patch_file" path="binary_search.py"><old_text>return -1</old_text><new_text>return mid</new_text></tool>',
            '<tool>{"name":"run_shell","args":{"command":"uv run --with pytest python -m pytest -q","timeout":20}}</tool>',
            "<final>Done.</final>",
        ]
    )
    # prefix 可以理解成 agent 的“工作手册”：
    # 它是谁、工具怎么调用、当前仓库是什么状态，都写在这里。
    text = textwrap.dedent(
        f"""\
        You are pico, a small local coding agent working inside a local repository.

        Rules:
        - Use tools instead of guessing about the workspace.
        - Return exactly one <tool>...</tool> or one <final>...</final>.
        - Tool calls must look like:
          <tool>{{"name":"tool_name","args":{{...}}}}</tool>
        - For write_file and patch_file with multi-line text, prefer XML style:
          <tool name="write_file" path="file.py"><content>...</content></tool>
        - Final answers must look like:
          <final>your answer</final>
        - Never invent tool results.
        - Keep answers concise and concrete.
        - If the user asks you to create or update a specific file and the path is clear, use write_file or patch_file instead of repeatedly listing files.
        - Before writing tests for existing code, read the implementation first.
        - When writing tests, match the current implementation unless the user explicitly asked you to change the code.
        - New files should be complete and runnable, including obvious imports.
        - Do not repeat the same tool call with the same arguments if it did not help. Choose a different tool or return a final answer.
        - Required tool arguments must not be empty. Do not call read_file, write_file, patch_file, run_shell, or delegate with args={{}}.

        Tools:
        {tool_text}

        Valid response examples:
        {examples}

        {workspace.text()}
        """
    ).strip()
    signature = tool_signature(tools)
    # 改进 D2：分别为规则壳、工具表面、工作区快照算子块指纹。
    # 规则壳 = 完整 text 去掉 tool_text 段和 workspace 段之后的稳定骨架，
    # 这里用组成片段直接算，避免再解析 text。
    workspace_text = workspace.text()
    rules_shell = text
    if tool_text and tool_text in rules_shell:
        rules_shell = rules_shell.replace(tool_text, "")
    if workspace_text and workspace_text in rules_shell:
        rules_shell = rules_shell.replace(workspace_text, "")
    rules_hash = hashlib.sha256(rules_shell.encode("utf-8")).hexdigest()
    tools_hash = hashlib.sha256(tool_text.encode("utf-8")).hexdigest()
    workspace_hash = hashlib.sha256(workspace_text.encode("utf-8")).hexdigest()
    return PromptPrefix(
        text=text,
        hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        workspace_fingerprint=workspace.fingerprint(),
        tool_signature=signature,
        built_at=built_at or now(),
        rules_hash=rules_hash,
        tools_hash=tools_hash,
        workspace_hash=workspace_hash,
        rules_text=rules_shell,
    )
