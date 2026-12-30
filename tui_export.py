"""スキル1: 一定時間操作のない Claude Code セッションの会話を OKF Markdown に書き出す。

~/.claude/projects/<project>/<sessionId>.jsonl（CLI・デスクトップ共通の会話ログ）を見て、
最終更新から idle_minutes 以上たったセッションを
  - Context 側: <context_root>/md/claude-sessions/YYYY-MM/<file>.md
  - カレント側: <cwd>/[output/]claude-sessions/<file>.md
の2か所に同じ内容で書く。書き出し後に会話が再開されて再び無操作になったら、同じファイルを更新する。

使い方:
  python tui_export.py              # 通常実行（スケジュールタスクから）
  python tui_export.py --dry-run    # 何が書き出されるかだけ表示
  python tui_export.py --session <id> --force   # 特定セッションを今すぐ書き出す
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from ctxcommon import (expand, file_uri, iso, load_config, load_state, now_local, parse_iso,  # noqa: E402
                       root_path, run_log, safe_name, save_state)
import okf  # noqa: E402

PRODUCER = "context-ecosystem-tui-export/0.1"
SUM_BEGIN = "<!-- ctx:summary:begin -->"
SUM_END = "<!-- ctx:summary:end -->"
SUM_EMPTY = "（未作成。次のスケジュール実行で Claude がまとめを書く）"
_SUM_RE = re.compile(re.escape(SUM_BEGIN) + r"\n?(.*?)\n?" + re.escape(SUM_END), re.S)
SUMMARY_DIR = Path(__file__).resolve().parent / "state" / "summaries"
_SYSREM = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
_CMDNAME = re.compile(r"<command-name>(.*?)</command-name>", re.S)
_CMDARGS = re.compile(r"<command-args>(.*?)</command-args>", re.S)


def _clean_human(text: str) -> str:
    text = _SYSREM.sub("", text)
    if "<command-name>" in text:
        name = (_CMDNAME.search(text) or [None, ""])[1].strip()
        args = (_CMDARGS.search(text) or [None, ""])[1].strip()
        return f"`{name} {args}`".strip() if name else ""
    if text.lstrip().startswith(("<local-command-stdout>", "<local-command-stderr>", "<local-command-caveat>")):
        return ""
    return text.strip()


_NOISE_TOOLS = {"ToolSearch", "mcp__ccd_turn__update_plan", "mcp__ccd_session__mark_chapter", "TaskCreate",
                "TaskUpdate", "TaskList", "TaskGet"}
_UUIDISH = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def short_tool(name: str) -> str:
    """mcp__<server>__<tool> を読みやすくする（UUID のサーバー名は落とす）。"""
    if name.startswith("mcp__"):
        parts = name[5:].split("__", 1)
        if len(parts) == 2:
            server, tool = parts
            return tool if _UUIDISH.match(server) else f"{server}.{tool}"
    return name


def _tool_summary(name: str, inp: dict) -> str:
    name = short_tool(name)
    if not isinstance(inp, dict):
        return name
    for key in ("description", "file_path", "path", "pattern", "query", "url", "command", "prompt", "skill", "taskId"):
        v = inp.get(key)
        if isinstance(v, str) and v.strip():
            return f"{name} — {okf.one_line(v, 120)}"
    for v in inp.values():
        if isinstance(v, str) and v.strip():
            return f"{name} — {okf.one_line(v, 80)}"
    return name


def _hhmm(ts: str | None) -> str:
    d = parse_iso(ts or "")
    return d.astimezone().strftime("%Y-%m-%d %H:%M") if d else ""


def parse_session(path: Path, cfg_t: dict) -> dict | None:
    title = agent_name = None
    cwd = entrypoint = sid = None
    first_ts = last_ts = None
    turns: list[dict] = []  # {"role": "user"|"assistant", "ts":..., "parts": [str]}
    tools_used: set[str] = set()
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            t = d.get("type")
            if t == "custom-title" and d.get("customTitle"):
                title = d["customTitle"]
            elif t == "agent-name" and d.get("agentName"):
                agent_name = d["agentName"]
            if t not in ("user", "assistant") or d.get("isSidechain"):
                continue
            sid = sid or d.get("sessionId")
            cwd = cwd or d.get("cwd")
            entrypoint = entrypoint or d.get("entrypoint")
            ts = d.get("timestamp")
            first_ts = first_ts or ts
            last_ts = ts or last_ts
            msg = d.get("message") or {}
            content = msg.get("content")
            if t == "user":
                if d.get("isMeta"):
                    continue
                if d.get("isCompactSummary"):  # 会話が長くなった時に Claude Code が挟む自動要約（ユーザー発言ではない）
                    raw = content if isinstance(content, str) else "\n".join(
                        b.get("text", "") for b in content or [] if isinstance(b, dict))
                    turns.append({"role": "compact", "ts": ts, "parts": [raw.strip()]})
                    continue
                origin = d.get("origin") or {}
                if isinstance(origin, dict) and origin.get("kind") not in (None, "human"):
                    continue
                texts = []
                if isinstance(content, str):
                    texts.append(_clean_human(content))
                elif isinstance(content, list):
                    for b in content:
                        if not isinstance(b, dict):
                            continue
                        if b.get("type") == "text":
                            texts.append(_clean_human(b.get("text", "")))
                        elif b.get("type") == "image":
                            texts.append("[画像]")
                text = "\n\n".join(x for x in texts if x)
                if text:
                    turns.append({"role": "user", "ts": ts, "parts": [text]})
            else:
                if not isinstance(content, list):
                    continue
                parts = []
                for b in content:
                    if not isinstance(b, dict):
                        continue
                    bt = b.get("type")
                    if bt == "text" and b.get("text", "").strip():
                        parts.append(b["text"].strip())
                    elif bt == "thinking" and cfg_t.get("include_thinking") and b.get("thinking"):
                        parts.append("> （思考）" + okf.one_line(b["thinking"], 400))
                    elif bt == "tool_use":
                        tools_used.add(short_tool(b.get("name", "")))
                        if b.get("name") in _NOISE_TOOLS:
                            continue
                        if cfg_t.get("include_tool_calls", True):
                            parts.append(f"- 🔧 {_tool_summary(b.get('name', ''), b.get('input') or {})}")
                if not parts:
                    continue
                if turns and turns[-1]["role"] == "assistant":
                    turns[-1]["parts"].extend(parts)
                else:
                    turns.append({"role": "assistant", "ts": ts, "parts": parts})
    user_turns = [x for x in turns if x["role"] == "user"]
    if not user_turns:
        return None
    first_user = user_turns[0]["parts"][0]
    return {
        "sid": sid or path.stem, "cwd": cwd, "entrypoint": entrypoint or "", "title": title or agent_name
        or okf.one_line(first_user, 40), "first_ts": first_ts, "last_ts": last_ts, "turns": turns,
        "n_user": len(user_turns), "first_user": first_user, "tools": sorted(x for x in tools_used if x),
    }


def render(s: dict, jsonl: Path, root: Path) -> tuple[dict, str]:
    start, end = _hhmm(s["first_ts"]), _hhmm(s["last_ts"])
    fm = {
        "type": "Conversation Log",
        "title": s["title"],
        "description": f"Claude Code セッション「{okf.one_line(s['title'], 60)}」の会話ログ"
                       f"（{start}〜{end[-5:]}、ユーザー発言 {s['n_user']} 回）。",
        "resource": file_uri(jsonl),
        "tags": ["claude-code", "conversation-log"] + ([s["entrypoint"]] if s["entrypoint"] else []),
        "generated": {"by": PRODUCER, "at": iso()},
        "x-ctx-session-id": s["sid"],
        "x-ctx-cwd": s["cwd"] or "",
        "x-ctx-started": s["first_ts"],
        "x-ctx-last-activity": s["last_ts"],
        "x-ctx-user-turns": s["n_user"],
        "x-ctx-tools": s["tools"][:30],
    }
    out = [f"# {s['title']}", "",
           f"- セッション ID: `{s['sid']}`",
           f"- 作業フォルダ: `{s['cwd']}`",
           f"- 期間: {start} 〜 {end}",
           f"- ユーザー発言: {s['n_user']} 回",
           f"- 元ログ: `{jsonl}`", "",
           "## まとめ", "", SUM_BEGIN, SUM_EMPTY, SUM_END, "",
           "## やりとり（会話ログ）", ""]
    for t in s["turns"]:
        if t["role"] == "compact":
            out += [f"### 🗜 自動要約（{_hhmm(t['ts'])}、会話が長くなったため Claude Code が挟んだもの）", "",
                    "<details><summary>要約の本文</summary>", "", t["parts"][0], "", "</details>", ""]
            continue
        who = "👤 ユーザー" if t["role"] == "user" else "🤖 Claude"
        out.append(f"### {who}（{_hhmm(t['ts'])}）")
        out.append("")
        prev_tool = False
        for p in t["parts"]:
            is_tool = p.startswith("- 🔧")
            if prev_tool and not is_tool:
                out.append("")
            out.append(p)
            if not is_tool:
                out.append("")
            prev_tool = is_tool
        if prev_tool:
            out.append("")
    return fm, "\n".join(out)


def cwd_target(cwd: str | None, cfg_t: dict) -> Path | None:
    if not cwd or not cfg_t.get("cwd_copy", True):
        return None
    c = Path(cwd)
    if not c.is_dir():
        return None
    base = c / "output" if (c / "output").is_dir() else c
    sub = cfg_t.get("cwd_subdir", "claude-sessions")
    return base / sub if sub else base


def _condense(s: dict, limit: int = 30000) -> str:
    """まとめ作成用の短縮版（ユーザー発言は長めに、Claude の返答は短く、ツール実行は件数だけ）。"""
    lines = []
    for t in s["turns"]:
        if t["role"] == "compact":
            lines.append("（ここで会話が長くなり、それまでの内容が自動要約された）")
            continue
        if t["role"] == "user":
            lines.append(f"### ユーザー（{_hhmm(t['ts'])}）\n{okf.one_line(chr(10).join(t['parts']), 2000)}")
        else:
            texts = [p for p in t["parts"] if not p.startswith("- 🔧")]
            tools = [p[4:].strip() for p in t["parts"] if p.startswith("- 🔧")]
            seg = f"### Claude（{_hhmm(t['ts'])}）\n" + okf.one_line(" / ".join(texts), 900)
            if tools:
                seg += f"\n（ツール {len(tools)} 回: " + "; ".join(okf.one_line(x, 60) for x in tools[:6]) + "）"
            lines.append(seg)
    text = "\n\n".join(lines)
    if len(text) > limit:  # 長い会話は冒頭（目的）と終盤（結論・現状）を残す
        head, tail = int(limit * 0.35), int(limit * 0.65)
        text = text[:head] + "\n\n（…中略…）\n\n" + text[-tail:]
    return text


def cmd_pending_summaries(cfg: dict, n: int) -> int:
    ct = cfg.get("tui_export", {})
    state = load_state("tui_export")
    todo = []
    for sid, rec in state.get("sessions", {}).items():
        p = Path(rec.get("ctx") or "")
        if not rec.get("ctx") or not p.exists():
            continue
        fm, _ = okf.read_concept(p)
        if (fm or {}).get("x-ctx-summary-status") in ("pending", "stale"):
            todo.append((str((fm or {}).get("x-ctx-last-activity") or ""), sid, p, fm))
    todo.sort(reverse=True)
    out = []
    SUMMARY_DIR.mkdir(parents=True, exist_ok=True)
    projects = expand(ct.get("projects_dir", "~/.claude/projects"))
    for _, sid, p, fm in todo[:n]:
        jsonl = next(projects.glob(f"*/{sid}.jsonl"), None)
        if not jsonl:
            continue
        s = parse_session(jsonl, ct)
        if not s:
            continue
        inp = SUMMARY_DIR / f"{sid}.input.md"
        inp.write_text(f"# {s['title']}\n作業フォルダ: {s['cwd']}\n\n" + _condense(s), encoding="utf-8")
        out.append({"session": sid, "title": s["title"], "file": str(p), "input": str(inp),
                    "chars": inp.stat().st_size, "status": fm.get("x-ctx-summary-status")})
    print(json.dumps({"pending_total": len(todo), "this_run": out}, ensure_ascii=False, indent=1))
    return 0


def cmd_set_summary(cfg: dict, sid: str, summary_file: str, description: str | None, title: str | None) -> int:
    state = load_state("tui_export")
    rec = next((v for k, v in state.get("sessions", {}).items() if k.startswith(sid)), None)
    if not rec or not rec.get("ctx"):
        print(f"セッション {sid} は書き出されていない")
        return 1
    summary = Path(summary_file).read_text(encoding="utf-8").strip()
    summary = re.sub(r"^#{1,2} .*\n+", "", summary)  # 見出し1・2は本文側の構造と衝突するので落とす
    updated = []
    for key in ("ctx", "cwd"):
        p = Path(rec.get(key) or "")
        if not rec.get(key) or not p.exists():
            continue
        fm, body = okf.read_concept(p)
        if fm is None:
            continue
        body = _SUM_RE.sub(lambda _: f"{SUM_BEGIN}\n{summary}\n{SUM_END}", body, count=1)
        if description:
            fm["description"] = okf.one_line(description, 200)
        if title:
            fm["title"] = okf.one_line(title, 80)
            body = re.sub(r"^# .*$", f"# {fm['title']}", body, count=1, flags=re.M)
        fm["x-ctx-summary-status"] = "done"
        fm["x-ctx-summarized-at"] = iso()
        okf.write_concept(p, fm, body)
        updated.append(str(p))
    (SUMMARY_DIR / f"{sid}.input.md").unlink(missing_ok=True)
    okf.refresh_bundle(cfg, {Path(rec["ctx"]).parent})
    print(json.dumps({"updated": updated}, ensure_ascii=False))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pending-summaries", type=int, metavar="N", help="まとめが未作成のセッションを N 件準備する")
    ap.add_argument("--set-summary", nargs=2, metavar=("SESSION", "FILE"), help="まとめを書き込む")
    ap.add_argument("--description", help="--set-summary と一緒に: 1文の説明")
    ap.add_argument("--title", help="--set-summary と一緒に: タイトルを付け直す")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--idle-minutes", type=float)
    ap.add_argument("--lookback-days", type=float)
    ap.add_argument("--session", help="セッション ID（先頭一致）だけを対象にする")
    ap.add_argument("--force", action="store_true", help="無操作時間・書き出し済みを無視する")
    ap.add_argument("--no-cwd", action="store_true", help="カレント側には書かない（過去分の一括取り込み用）")
    args = ap.parse_args()

    cfg = load_config()
    if args.pending_summaries:
        return cmd_pending_summaries(cfg, args.pending_summaries)
    if args.set_summary:
        return cmd_set_summary(cfg, args.set_summary[0], args.set_summary[1], args.description, args.title)
    ct = cfg.get("tui_export", {})
    root = cfg["_root"]
    idle = args.idle_minutes if args.idle_minutes is not None else ct.get("idle_minutes", 30)
    lookback = args.lookback_days if args.lookback_days is not None else ct.get("lookback_days", 3)
    projects = expand(ct.get("projects_dir", "~/.claude/projects"))
    out_top = root_path(cfg, ct.get("out_subdir", "md/claude-sessions"))
    markers = ct.get("exclude_markers") or []
    state = load_state("tui_export")
    sessions = state.setdefault("sessions", {})
    now = time.time()

    written, skipped_marker, touched_dirs, log_entries = [], 0, set(), []
    with run_log("ctx-tui-export") as log:
        for jsonl in sorted(projects.glob("*/*.jsonl"), key=lambda p: p.stat().st_mtime):
            sid = jsonl.stem
            if args.session and not sid.startswith(args.session):
                continue
            mtime = jsonl.stat().st_mtime
            if not args.force:
                if now - mtime < idle * 60:
                    continue  # まだ操作中
                if now - mtime > lookback * 86400:
                    continue  # 古すぎる
                prev = sessions.get(sid)
                if prev and prev.get("mtime", 0) >= mtime:
                    continue  # 書き出し後に変化なし
            s = parse_session(jsonl, ct)
            if s is None or s["n_user"] < ct.get("min_user_turns", 1):
                sessions[sid] = {"mtime": mtime, "skipped": "no-user-turns"}
                continue
            if any(m in s["first_user"] for m in markers):
                sessions[sid] = {"mtime": mtime, "skipped": "marker"}
                skipped_marker += 1
                continue
            prev = sessions.get(sid) or {}
            start = parse_iso(s["first_ts"]) or dt.datetime.fromtimestamp(mtime).astimezone()
            start = start.astimezone()
            name = prev.get("name") or f"{start:%Y-%m-%d_%H%M}_{safe_name(s['title'], 40)}_{sid[:8]}.md"
            ctx_path = out_top / f"{start:%Y-%m}" / name
            cwd_dir = None if args.no_cwd else cwd_target(s["cwd"], ct)
            cwd_path = cwd_dir / name if cwd_dir else None
            if cwd_path and cwd_path.resolve() == ctx_path.resolve():
                cwd_path = None
            fm, body = render(s, jsonl, root)
            # 既にまとめがあれば残す（会話が続いたので stale 扱いにして次回まとめ直す）
            old_fm, old_body = okf.read_concept(ctx_path) if ctx_path.exists() else (None, "")
            m = _SUM_RE.search(old_body or "")
            if m and SUM_EMPTY not in m.group(1) and m.group(1).strip():
                body = _SUM_RE.sub(lambda _: f"{SUM_BEGIN}\n{m.group(1).strip()}\n{SUM_END}", body, count=1)
                fm["description"] = (old_fm or {}).get("description") or fm["description"]
                fm["x-ctx-summary-status"] = "stale"
            else:
                fm["x-ctx-summary-status"] = "pending"
            action = "更新" if prev.get("name") else "新規"
            print(f"[{action}] {s['title']}  ({s['n_user']}発言, 最終 {_hhmm(s['last_ts'])})")
            print(f"    -> {ctx_path}")
            if cwd_path:
                print(f"    -> {cwd_path}")
            if args.dry_run:
                continue
            okf.write_concept(ctx_path, fm, body)
            if cwd_path:
                try:
                    okf.write_concept(cwd_path, fm, body)
                except OSError as e:
                    print(f"    ! カレント側に書けなかった: {e}")
                    cwd_path = None
            sessions[sid] = {"mtime": mtime, "name": name, "ctx": str(ctx_path),
                             "cwd": str(cwd_path) if cwd_path else None, "exported_at": iso()}
            written.append(ctx_path)
            touched_dirs.add(ctx_path.parent)
            verb = "Update" if action == "更新" else "Creation"
            log_entries.append(f"**{verb}** [{okf.one_line(s['title'], 60)}]"
                               f"({okf.rel_link(out_top, ctx_path)}) - {fm['description']}")
        if not args.dry_run:
            save_state("tui_export", state)
            if touched_dirs:
                okf.refresh_bundle(cfg, touched_dirs)
                okf.append_log(out_top, log_entries, title="Claude Code 会話ログ 更新履歴")
        log.metric("exported", len(written))
        log.set_summary(f"{len(written)} セッションを書き出し")
    print(f"\n書き出し {len(written)} 件 / スケジュールタスク由来でスキップ {skipped_marker} 件"
          + ("（dry-run）" if args.dry_run else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
