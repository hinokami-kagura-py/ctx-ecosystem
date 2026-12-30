"""スキル3: Outlook メールと Gmail を OKF Markdown にする（取り込み済みは記録して追加分だけ）。

経路:
  Gmail   … (a) IMAP（Windows 資格情報マネージャーにアプリパスワードがあれば。LLM を使わず速い）
            (b) Gmail コネクタ（Claude がスレッドを読んで JSON を state/inbox に置き、ingest で変換）
  Outlook … (a) .eml/.msg の置き場（raw/mail/outlook/。新しい Outlook からドラッグすると .eml になる）
            (b) Microsoft 365 コネクタ（接続済みなら Claude が JSON を置き、ingest で変換）

コマンド:
  python mail2md.py plan                      # 今回の Gmail 検索クエリ・方式などを JSON で表示
  python mail2md.py filter <id:count,...>     # 検索結果のスレッドのうち、取り込みが必要なものだけ返す
  python mail2md.py ingest [--mailbox gmail]  # state/inbox/*.json（Claude が置いたスレッド）を変換
  python mail2md.py drop                      # 置き場の .eml/.msg を変換
  python mail2md.py imap                      # IMAP で Gmail を取り込む（資格情報があるときだけ）
  python mail2md.py finish --mailbox gmail [--complete]   # 今回の取り込み範囲を記録
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from ctxcommon import (STATE_DIR, iso, load_config, load_state, now_local, parse_iso, root_path,  # noqa: E402
                       run_log, safe_name, save_state)
import mailparse  # noqa: E402
import okf  # noqa: E402

PRODUCER = "context-ecosystem-mail2md/0.1"
INBOX = STATE_DIR / "inbox"


# ------------------------------------------------------------------ 資格情報（Windows 資格情報マネージャー）
def read_credential(target: str) -> tuple[str, str] | None:
    try:
        import ctypes
        import ctypes.wintypes as wt

        class CREDENTIAL(ctypes.Structure):
            _fields_ = [("Flags", wt.DWORD), ("Type", wt.DWORD), ("TargetName", wt.LPWSTR),
                        ("Comment", wt.LPWSTR), ("LastWritten", wt.FILETIME), ("CredentialBlobSize", wt.DWORD),
                        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)), ("Persist", wt.DWORD),
                        ("AttributeCount", wt.DWORD), ("Attributes", ctypes.c_void_p),
                        ("TargetAlias", wt.LPWSTR), ("UserName", wt.LPWSTR)]

        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        pcred = ctypes.POINTER(CREDENTIAL)()
        if not adv.CredReadW(target, 1, 0, ctypes.byref(pcred)):  # 1 = CRED_TYPE_GENERIC
            return None
        try:
            c = pcred.contents
            blob = ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize)
            try:
                pw = blob.decode("utf-16-le")
            except UnicodeDecodeError:
                pw = blob.decode("utf-8")
            return c.UserName or "", pw
        finally:
            adv.CredFree(pcred)
    except Exception:
        return None


# ------------------------------------------------------------------ 共通
def out_dir(cfg: dict, mailbox: str) -> Path:
    return root_path(cfg, cfg["mail"].get("out_subdir", "md/mail")) / mailbox


def write_thread(cfg: dict, state: dict, mailbox: str, thread_id: str, msgs: list[dict], resource: str,
                 my_addresses: list[str]) -> tuple[Path, str]:
    mc = cfg["mail"]
    fm, body = mailparse.render_thread(msgs, mailbox=mailbox, my_addresses=my_addresses,
                                       body_limit=mc.get("body_max_chars", 6000), thread_id=thread_id,
                                       resource=resource, producer=PRODUCER)
    threads = state.setdefault("threads", {})
    prev = threads.get(thread_id) or {}
    if prev.get("path") and Path(prev["path"]).exists():
        path = Path(prev["path"])
        action = "Update"
    else:
        first = parse_iso(fm.get("x-ctx-first-date") or "") or now_local()
        first = first.astimezone()
        name = f"{first:%Y-%m-%d}_{safe_name(fm['title'], 40)}_{safe_name(thread_id, 12)[-8:]}.md"
        path = out_dir(cfg, mailbox) / f"{first:%Y-%m}" / name
        action = "Creation"
    okf.write_concept(path, fm, body)
    threads[thread_id] = {"path": str(path), "count": len(msgs), "last_date": fm.get("x-ctx-last-date"),
                          "ingested_at": iso()}
    return path, f"**{action}** [{okf.one_line(fm['title'], 60)}]({okf.rel_link(out_dir(cfg, mailbox).parent, path)}) - {fm['description']}"


def finalize(cfg: dict, mailbox: str, touched: set[Path], entries: list[str]) -> None:
    if not touched:
        return
    top = out_dir(cfg, mailbox).parent
    okf.append_log(top, entries, title="メール取り込みログ")
    okf.refresh_bundle(cfg, touched)


# ------------------------------------------------------------------ plan / filter / finish
def cmd_plan(cfg: dict) -> int:
    g = cfg["mail"].get("gmail", {})
    st = load_state("mail_gmail")
    last = st.get("last_sync")
    if last:
        after = (dt.date.fromisoformat(last) - dt.timedelta(days=1))
    else:
        after = dt.date.today() - dt.timedelta(days=g.get("first_run_lookback_days", 7))
    cred = read_credential(g.get("imap_credential", "context-ecosystem-gmail"))
    o = cfg["mail"].get("outlook", {})
    drop = root_path(cfg, o.get("drop_dir", "raw/mail/outlook"))
    drop_n = sum(1 for p in drop.rglob("*") if p.suffix.lower() in (".eml", ".msg")) if drop.exists() else 0
    plan = {
        "gmail": {
            "enabled": g.get("enabled", True),
            "method": "imap" if cred else "connector",
            "query": f"after:{after:%Y/%m/%d} {g.get('query_extra', '')}".strip(),
            "max_threads": g.get("max_threads_per_run", 25),
            "known_threads": len(st.get("threads", {})),
            "last_sync": last,
            "inbox_dir": str(INBOX),
        },
        "outlook": {
            "enabled": o.get("enabled", True),
            "drop_dir": str(drop),
            "drop_files": drop_n,
            "known_threads": len(load_state("mail_outlook").get("threads", {})),
        },
    }
    print(json.dumps(plan, ensure_ascii=False, indent=1))
    return 0


def cmd_filter(arg: str, mailbox: str) -> int:
    st = load_state(f"mail_{mailbox}")
    threads = st.get("threads", {})
    need = []
    for item in [x for x in arg.replace("\n", ",").split(",") if x.strip()]:
        tid, _, cnt = item.strip().partition(":")
        known = threads.get(tid)
        if not known or (cnt.isdigit() and int(cnt) > known.get("count", 0)):
            need.append(tid)
    print(json.dumps({"fetch": need, "skip": len([x for x in arg.split(",") if x.strip()]) - len(need)}))
    return 0


def cmd_finish(mailbox: str, complete: bool) -> int:
    st = load_state(f"mail_{mailbox}")
    st["last_run"] = iso()
    if complete:
        st["last_sync"] = dt.date.today().isoformat()
    save_state(f"mail_{mailbox}", st)
    print(json.dumps({"mailbox": mailbox, "last_sync": st.get("last_sync"), "complete": complete}))
    return 0


# ------------------------------------------------------------------ ingest（コネクタ経由の JSON）
def cmd_ingest(cfg: dict, mailbox: str, files: list[str]) -> int:
    paths = [Path(f) for f in files] if files else sorted(INBOX.glob("*.json"))
    st = load_state(f"mail_{mailbox}")
    my = cfg["mail"].get(mailbox, {}).get("my_addresses") or []
    touched, entries, n, bad = set(), [], 0, []
    for p in paths:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            bad.append(f"{p.name}: {e}")
            continue
        items = data if isinstance(data, list) else [data]
        for th in items:
            mb = th.get("mailbox") or mailbox
            msgs = mailparse.from_gmail_json(th)
            if not msgs:
                continue
            tid = str(th.get("id") or th.get("threadId") or msgs[0]["id"])
            resource = th.get("viewUrl") or msgs[-1].get("view_url") or f"urn:{mb}:thread:{tid}"
            path, entry = write_thread(cfg, st, mb, tid, msgs, resource, my)
            touched.add(path.parent)
            entries.append(entry)
            n += 1
        p.unlink()  # 取り込んだ一時ファイルは消す（中身は Markdown 側に残る）
    save_state(f"mail_{mailbox}", st)
    finalize(cfg, mailbox, touched, entries)
    print(json.dumps({"ingested_threads": n, "errors": bad}, ensure_ascii=False))
    return 0


# ------------------------------------------------------------------ drop（.eml / .msg）
def cmd_drop(cfg: dict) -> int:
    o = cfg["mail"].get("outlook", {})
    drops = {"outlook": root_path(cfg, o.get("drop_dir", "raw/mail/outlook")),
             "gmail": root_path(cfg, "raw/mail/gmail")}
    total = 0
    for mailbox, drop in drops.items():
        if not drop.exists():
            continue
        st = load_state(f"mail_{mailbox}")
        done_files = st.setdefault("files", {})
        my = cfg["mail"].get(mailbox, {}).get("my_addresses") or []
        touched, entries = set(), []
        for p in sorted(drop.rglob("*")):
            if p.suffix.lower() not in (".eml", ".msg") or str(p) in done_files:
                continue
            try:
                m = mailparse.parse_eml(p) if p.suffix.lower() == ".eml" else mailparse.parse_msg(p)
            except Exception as e:
                print(f"[失敗] {p.name}: {e}")
                continue
            path, entry = write_thread(cfg, st, mailbox, m["id"], [m], okf.bundle_ref(cfg["_root"], p), my)
            done_files[str(p)] = str(path)
            touched.add(path.parent)
            entries.append(entry)
            total += 1
            print(f"[変換] {p.name}")
        save_state(f"mail_{mailbox}", st)
        finalize(cfg, mailbox, touched, entries)
    print(json.dumps({"converted_files": total}))
    return 0


# ------------------------------------------------------------------ IMAP（Gmail）
def cmd_imap(cfg: dict) -> int:
    import email
    import email.policy
    import imaplib
    import re

    g = cfg["mail"].get("gmail", {})
    cred = read_credential(g.get("imap_credential", "context-ecosystem-gmail"))
    if not cred:
        print(json.dumps({"imap": "no-credential"}))
        return 0
    user, pw = cred
    st = load_state("mail_gmail")
    last = st.get("last_sync")
    after = (dt.date.fromisoformat(last) - dt.timedelta(days=1)) if last else \
        dt.date.today() - dt.timedelta(days=g.get("first_run_lookback_days", 7))
    M = imaplib.IMAP4_SSL("imap.gmail.com")
    M.login(user, pw)
    try:
        # 「すべてのメール」は表示言語で名前が変わるので \All 属性で探す
        typ, boxes = M.list()
        allbox = next((re.search(r'"([^"]+)"\s*$', b.decode()).group(1) for b in boxes
                       if b and b"\\All" in b), "[Gmail]/All Mail")
        M.select(f'"{allbox}"', readonly=True)
        q = f'after:{after:%Y/%m/%d} {g.get("query_extra", "")}'.strip()
        typ, data = M.uid("SEARCH", "X-GM-RAW", f'"{q}"')
        uids = (data[0] or b"").split()
        by_thread: dict[str, list[dict]] = {}
        for uid in uids[-500:]:
            typ, d = M.uid("FETCH", uid, "(X-GM-THRID X-GM-LABELS RFC822)")
            if not d or not isinstance(d[0], tuple):
                continue
            meta, raw = d[0][0].decode(errors="replace"), d[0][1]
            thrid = re.search(r"X-GM-THRID (\d+)", meta).group(1)
            labels = re.findall(r"\\?\w+", (re.search(r"X-GM-LABELS \(([^)]*)\)", meta) or [None, ""])[1])
            tmp = INBOX / f"imap_{uid.decode()}.eml"
            tmp.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(raw)
            m = mailparse.parse_eml(tmp)
            tmp.unlink()
            m["labels"] = ["SENT" if x.lower() in ("\\sent", "sent") else x for x in labels]
            by_thread.setdefault(format(int(thrid), "x"), []).append(m)
        my = g.get("my_addresses") or [user]
        touched, entries = set(), []
        threads = st.setdefault("threads", {})
        for tid, msgs in by_thread.items():
            known = threads.get(tid)
            if known and known.get("count", 0) >= len(msgs) and not known.get("partial"):
                continue
            url = f"https://mail.google.com/mail/#all/{tid}"
            path, entry = write_thread(cfg, st, "gmail", tid, msgs, url, my)
            touched.add(path.parent)
            entries.append(entry)
        st["last_sync"] = dt.date.today().isoformat()
        save_state("mail_gmail", st)
        finalize(cfg, "gmail", touched, entries)
        print(json.dumps({"imap_threads": len(entries)}))
    finally:
        try:
            M.logout()
        except Exception:
            pass
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("plan")
    f = sub.add_parser("filter")
    f.add_argument("items", help="threadId:messageCount をカンマ区切り")
    f.add_argument("--mailbox", default="gmail")
    i = sub.add_parser("ingest")
    i.add_argument("files", nargs="*")
    i.add_argument("--mailbox", default="gmail")
    sub.add_parser("drop")
    sub.add_parser("imap")
    fi = sub.add_parser("finish")
    fi.add_argument("--mailbox", default="gmail")
    fi.add_argument("--complete", action="store_true")
    args = ap.parse_args()
    cfg = load_config()
    if args.cmd == "plan":
        return cmd_plan(cfg)
    if args.cmd == "filter":
        return cmd_filter(args.items, args.mailbox)
    if args.cmd == "ingest":
        return cmd_ingest(cfg, args.mailbox, args.files)
    if args.cmd == "drop":
        return cmd_drop(cfg)
    if args.cmd == "imap":
        return cmd_imap(cfg)
    if args.cmd == "finish":  # 1回の取り込みの最後に呼ぶので、ここでハブに実行記録を残す
        with run_log("ctx-mail2md") as log:
            st = load_state(f"mail_{args.mailbox}")
            log.metric("known_threads", len(st.get("threads", {})))
            log.set_summary(f"{args.mailbox}: 取り込み済み {len(st.get('threads', {}))} スレッド")
            return cmd_finish(args.mailbox, args.complete)
    return 0


if __name__ == "__main__":
    sys.exit(main())
