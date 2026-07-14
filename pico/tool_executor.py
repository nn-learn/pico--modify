"""Structured tool execution for the agent runtime."""

from dataclasses import dataclass
import re

from .workspace import clip


@dataclass(frozen=True)
class ToolExecutionResult:
    content: str
    metadata: dict


def _metadata(
    tool_status,
    tool_error_code="",
    security_event_type="",
    risk_level="low",
    read_only=True,
    affected_paths=None,
    workspace_changed=False,
    workspace_fingerprint="",
    diff_summary=None,
    structured=None,
):
    result = {
        "tool_status": tool_status,
        "tool_error_code": tool_error_code,
        "security_event_type": security_event_type,
        "risk_level": risk_level,
        "read_only": read_only,
        "affected_paths": list(affected_paths or []),
        "workspace_changed": bool(workspace_changed),
        "diff_summary": list(diff_summary or []),
    }
    if workspace_fingerprint:
        result["workspace_fingerprint"] = workspace_fingerprint
    # 改进 C3：把工具执行结果里的结构化细节额外挂一份，
    # 方便 trace/report/metrics 直接消费，不用再解析工具的 text 输出。
    if structured is not None:
        result["structured"] = dict(structured)
    return result


def _extract_structured_result(name, args, content):
    """改进 C3：从工具的文本结果里派生一份结构化视图。

    工具返回值保持原样（string），供模型继续消费；这里只是额外抽出
    可被 trace/report 直接聚合的字段。任何解析失败都返回 {}，
    绝不影响主链路。
    """
    args = args or {}
    try:
        if name == "read_file":
            info = {"path": str(args.get("path", ""))}
            if "start" in args:
                info["start"] = int(args.get("start", 1))
            if "end" in args:
                info["end"] = int(args.get("end", 200))
            # tool_read_file 每一行都被渲染成 "  n: line"，据此估算实际行数
            body_lines = [ln for ln in content.splitlines() if re.match(r"^\s*\d+:\s", ln)]
            info["line_count"] = len(body_lines)
            info["content_bytes"] = len(content)
            return info
        if name == "list_files":
            entries = [
                ln for ln in content.splitlines()
                if ln.strip() and ln.strip() != "(empty)"
            ]
            return {
                "path": str(args.get("path", ".")),
                "entry_count": len(entries),
            }
        if name == "search":
            if content.strip() in {"", "(no matches)"}:
                return {
                    "pattern": str(args.get("pattern", "")),
                    "match_count": 0,
                    "files_matched": [],
                }
            lines = [ln for ln in content.splitlines() if ln.strip()]
            files_matched = []
            seen = set()
            for ln in lines:
                file_part = ln.split(":", 1)[0].strip()
                if file_part and file_part not in seen:
                    seen.add(file_part)
                    files_matched.append(file_part)
                    if len(files_matched) >= 10:
                        break
            return {
                "pattern": str(args.get("pattern", "")),
                "match_count": len(lines),
                "files_matched": files_matched,
            }
        if name == "run_shell":
            info = {"command": str(args.get("command", ""))[:200]}
            exit_match = re.search(r"exit_code:\s*(-?\d+)", content)
            if exit_match:
                info["exit_code"] = int(exit_match.group(1))
            info["content_bytes"] = len(content)
            info["truncated"] = "[truncated" in content
            return info
        if name in {"write_file", "patch_file"}:
            payload = str(args.get("content", args.get("new_text", "")))
            return {
                "path": str(args.get("path", "")),
                "bytes_delta_estimate": len(payload),
            }
        if name == "delegate":
            return {
                "task": str(args.get("task", ""))[:200],
                "max_steps": int(args.get("max_steps", 3)),
                "result_bytes": len(content),
            }
    except Exception:
        return {}
    return {}


class ToolExecutor:
    def __init__(self, agent):
        self.agent = agent

    def execute(self, name, args):
        agent = self.agent
        if agent.allowed_tools is not None and name not in agent.allowed_tools:
            return ToolExecutionResult(
                content=f"error: tool '{name}' is not allowed in this run",
                metadata=_metadata(
                    "rejected",
                    tool_error_code="tool_not_allowed",
                    risk_level="high",
                    read_only=False,
                ),
            )

        tool = agent.tools.get(name)
        if tool is None:
            return ToolExecutionResult(
                content=f"error: unknown tool '{name}'",
                metadata=_metadata(
                    "rejected",
                    tool_error_code="unknown_tool",
                    risk_level="high",
                    read_only=False,
                ),
            )

        try:
            agent.validate_tool(name, args)
        except Exception as exc:
            example = agent.tool_example(name)
            message = f"error: invalid arguments for {name}: {exc}"
            if example:
                message += f"\nexample: {example}"
            security_event_type = "path_escape" if "path escapes workspace" in str(exc) else ""
            return ToolExecutionResult(
                content=message,
                metadata=_metadata(
                    "rejected",
                    tool_error_code="invalid_arguments",
                    security_event_type=security_event_type,
                    risk_level="high" if tool["risky"] else "low",
                    read_only=not tool["risky"],
                ),
            )

        if agent.repeated_tool_call(name, args):
            return ToolExecutionResult(
                content=f"error: repeated identical tool call for {name}; choose a different tool or return a final answer",
                metadata=_metadata(
                    "rejected",
                    tool_error_code="repeated_identical_call",
                    risk_level="high" if tool["risky"] else "low",
                    read_only=not tool["risky"],
                ),
            )

        if tool["risky"] and not agent.approve(name, args):
            return ToolExecutionResult(
                content=f"error: approval denied for {name}",
                metadata=_metadata(
                    "rejected",
                    tool_error_code="approval_denied",
                    security_event_type="read_only_block" if agent.read_only else "approval_denied",
                    risk_level="high",
                    read_only=False,
                ),
            )

        before_snapshot = agent.capture_workspace_snapshot() if tool["risky"] else {}
        after_snapshot = before_snapshot
        try:
            content = clip(tool["run"](args))
            after_snapshot = agent.capture_workspace_snapshot() if tool["risky"] else before_snapshot
            affected_paths, diff_summary = agent.diff_workspace_snapshots(before_snapshot, after_snapshot)
            workspace_changed = bool(affected_paths)
            tool_status = "ok"
            tool_error_code = ""
            if name == "run_shell":
                match = re.search(r"exit_code:\s*(-?\d+)", content)
                exit_code = int(match.group(1)) if match else 0
                if exit_code != 0 and workspace_changed:
                    tool_status = "partial_success"
                    tool_error_code = "tool_partial_success"
                elif exit_code != 0:
                    tool_status = "error"
                    tool_error_code = "tool_failed"
            agent.update_memory_after_tool(name, args, content)
            metadata = _metadata(
                tool_status,
                tool_error_code=tool_error_code,
                risk_level="high" if tool["risky"] else "low",
                read_only=not tool["risky"],
                affected_paths=affected_paths,
                workspace_changed=workspace_changed,
                workspace_fingerprint=agent.workspace.fingerprint(),
                diff_summary=diff_summary,
                # 改进 C3：把工具结果的结构化视图挂进 metadata
                structured=_extract_structured_result(name, args, content),
            )
            agent.record_process_note_for_tool(name, metadata)
            # 改进 E2：把高价值结论(shell 报错、测试失败、patch 成功)沉淀进 memory。
            # 用 getattr 保护，兼容不定义该方法的 mock agent；异常静默不影响主链路。
            high_value_recorder = getattr(agent, "record_high_value_note_for_tool", None)
            if callable(high_value_recorder):
                try:
                    high_value_recorder(name, args, metadata)
                except Exception:
                    pass
            return ToolExecutionResult(content=content, metadata=metadata)
        except Exception as exc:
            after_snapshot = agent.capture_workspace_snapshot() if tool["risky"] else before_snapshot
            affected_paths, diff_summary = agent.diff_workspace_snapshots(before_snapshot, after_snapshot)
            workspace_changed = bool(affected_paths)
            security_event_type = "path_escape" if "path escapes workspace" in str(exc) else ""
            metadata = _metadata(
                "partial_success" if workspace_changed else "error",
                tool_error_code="tool_partial_success" if workspace_changed else "tool_failed",
                security_event_type=security_event_type,
                risk_level="high" if tool["risky"] else "low",
                read_only=not tool["risky"],
                affected_paths=affected_paths,
                workspace_changed=workspace_changed,
                workspace_fingerprint=agent.workspace.fingerprint(),
                diff_summary=diff_summary,
            )
            agent.record_process_note_for_tool(name, metadata)
            return ToolExecutionResult(content=f"error: tool {name} failed: {exc}", metadata=metadata)
