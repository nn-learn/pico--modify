"""Self-contained, escaped HTML reports generated from one run directory."""

import html
import json
from pathlib import Path

from . import security as securitylib


def _json_block(value):
    return html.escape(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False))


def _section(title, body, badge=""):
    badge_html = f'<span class="badge">{html.escape(str(badge))}</span>' if badge else ""
    return f"<section><h2>{html.escape(title)}{badge_html}</h2>{body}</section>"


def _summary_cards(report):
    task_state = report.get("task_state", {})
    values = (
        ("Status", report.get("status", "unknown")),
        ("Phase", task_state.get("phase", "unknown")),
        ("Verification", task_state.get("verification_status", "not_run")),
        ("Apply", task_state.get("apply_status", "not_requested")),
        ("Tool Steps", report.get("tool_steps", 0)),
        ("Repair Rounds", task_state.get("repair_round", 0)),
    )
    return '<div class="cards">' + "".join(
        f'<div class="card"><strong>{html.escape(label)}</strong><span>{html.escape(str(value))}</span></div>'
        for label, value in values
    ) + "</div>"


def _timeline(trace):
    rows = []
    for event in trace:
        payload = {
            key: value
            for key, value in event.items()
            if key not in {
                "schema_version",
                "event_id",
                "sequence",
                "run_id",
                "task_id",
                "event",
                "phase",
                "created_at",
            }
        }
        rows.append(
            "<details>"
            f"<summary><span>#{int(event.get('sequence', 0)):03d}</span> "
            f"<strong>{html.escape(str(event.get('event', 'unknown')))}</strong> "
            f"<em>{html.escape(str(event.get('phase', 'runtime')))}</em></summary>"
            f"<pre>{_json_block(payload)}</pre></details>"
        )
    return "".join(rows) or "<p>No trace events.</p>"


def build_report_html(run_store, run_id, *, secret_env_names=()):
    report = run_store.load_report(run_id)
    trace = run_store.load_trace(run_id)
    verification = run_store.load_verification(run_id)
    changeset_path = run_store.changeset_path(run_id)
    changeset = (
        json.loads(changeset_path.read_text(encoding="utf-8"))
        if changeset_path.is_file()
        else report.get("changeset")
    )
    patch_path = run_store.patch_path(run_id)
    patch = patch_path.read_text(encoding="utf-8", errors="replace") if patch_path.is_file() else ""
    apply_plan_path = run_store.apply_plan_path(run_id)
    apply_result_path = run_store.apply_result_path(run_id)
    apply_payload = {
        "plan": json.loads(apply_plan_path.read_text(encoding="utf-8")) if apply_plan_path.is_file() else None,
        "result": json.loads(apply_result_path.read_text(encoding="utf-8")) if apply_result_path.is_file() else report.get("apply"),
    }
    payload = securitylib.redact_artifact(
        {
            "report": report,
            "trace": trace,
            "verification": verification,
            "changeset": changeset,
            "patch": patch,
            "apply": apply_payload,
        },
        secret_env_names=secret_env_names,
    )
    report = payload["report"]
    trace = payload["trace"]
    capabilities = [
        event for event in trace if str(event.get("event", "")).startswith("capability_")
    ]
    docker = [
        event
        for event in trace
        if event.get("phase") == "environment"
        or event.get("event") == "run_cleanup_completed"
        or (
            event.get("event") == "tool_executed"
            and (event.get("environment") or {}).get("type") == "docker"
        )
    ]
    changeset_body = (
        f"<pre>{_json_block(payload['changeset'])}</pre>"
        f"<h3>Patch</h3><pre>{html.escape(payload['patch'])}</pre>"
    )
    sections = [
        _section("Timeline", _timeline(trace), len(trace)),
        _section("ChangeSet", changeset_body, (changeset or {}).get("summary", {}).get("total", 0) if isinstance(changeset, dict) else 0),
        _section("Verification", f"<pre>{_json_block(payload['verification'])}</pre>", (payload["verification"] or {}).get("status", "not_run")),
        _section("Capabilities", f"<pre>{_json_block(capabilities)}</pre>", len(capabilities)),
        _section("Docker", f"<pre>{_json_block(docker)}</pre>", len(docker)),
        _section("Apply", f"<pre>{_json_block(payload['apply'])}</pre>", report.get("task_state", {}).get("apply_status", "not_requested")),
    ]
    run_id_text = html.escape(str(run_id))
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pico Run {run_id_text}</title>
<style>
:root{{--bg:#0b1020;--panel:#131a2b;--muted:#8d9bb8;--text:#eaf0ff;--accent:#7c9cff;--line:#28334d}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--text);font:14px/1.55 ui-monospace,SFMono-Regular,Consolas,monospace}}
main{{max-width:1180px;margin:auto;padding:32px}}header{{margin-bottom:24px}}h1{{margin:0 0 6px;font-size:28px}}p{{color:var(--muted)}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:20px 0}}.card,section{{background:var(--panel);border:1px solid var(--line);border-radius:12px}}
.card{{padding:14px;display:flex;flex-direction:column;gap:6px}}.card strong,em{{color:var(--muted)}}.card span{{font-size:17px}}section{{padding:18px;margin:14px 0;overflow:hidden}}
h2{{margin:0 0 14px}}h3{{color:var(--muted)}}.badge{{float:right;background:#243256;color:#b9c8ff;border-radius:99px;padding:2px 9px;font-size:12px}}
details{{border-top:1px solid var(--line);padding:9px 0}}details:first-child{{border-top:0}}summary{{cursor:pointer}}summary span{{color:var(--accent)}}
pre{{white-space:pre-wrap;word-break:break-word;background:#090e1a;border-radius:8px;padding:14px;max-height:520px;overflow:auto;color:#cdd8f5}}
</style></head><body><main><header><h1>Pico Run {run_id_text}</h1><p>{html.escape(str(report.get('final_answer', '')))}</p></header>
{_summary_cards(report)}{''.join(sections)}</main></body></html>"""


def write_report_html(run_store, run_id, *, output_path=None, secret_env_names=()):
    path = Path(output_path) if output_path is not None else run_store.run_dir(run_id) / "report.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        build_report_html(run_store, run_id, secret_env_names=secret_env_names),
        encoding="utf-8",
    )
    return path
