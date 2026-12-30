# ctx-ecosystem（Context Ecosystem）

会話の記録・手元の資料・メール・YouTube の文字起こしを Markdown にそろえて1つのフォルダに溜め、
そこから自分の判断基準を抜き出して、使っている AI ツールすべてに配る仕組み。
Claude Code のスケジュールタスクで回すことを想定している。

出力はすべて OKF v0.3（Open Knowledge Format）準拠。仕様の要点は [references/OKF_v0.3_要点.md](references/OKF_v0.3_要点.md)。

```
会話ログ ─┐
資料     ─┤→ Markdown（md/）→ 判断基準の抽出（judgement/）→ Claude Code・Codex・Copilot CLI・Gemini CLI
メール   ─┤
YouTube  ─┘（判断基準の抽出には使わない）
```

個人の環境（Windows 11・Python 3.12・Claude Code デスクトップ）で動かしているものを公開している。ほかの環境での動作は確かめていない。

## 部品

| スクリプト | 役割 | 出力先 |
|---|---|---|
| `tui_export.py` | 一定時間操作のない Claude Code のセッションを書き出す | `md/claude-sessions/YYYY-MM/` |
| `raw2md.py` | `raw/` の資料のうち、まだ Markdown が無いものだけを変換する | `md/<raw と同じ相対パス>` |
| `mail2md.py` | Gmail・Outlook のメールを Markdown にする | `md/mail/<gmail\|outlook>/YYYY-MM/` |
| `criteria.py` | 判断基準の蓄積、重複の統合、ダイジェストの作成と配布 | `judgement/` |
| `yt2md.py` | YouTube の再生リストの動画を文字起こしする | `md/youtube/YYYY-MM/` |
| `md2html.py` | 変換した md から、人が読むための図入り HTML を作る | `html/` |
| `okf_tool.py` | OKF の適合チェック、frontmatter の書き換え、目次の作り直し | |

このリポジトリに入っている Claude Code のスキルは `skills/ctx-judgement-extract/` だけ。
資料の変換と YouTube は、スキル付きで単体でも使えるように分けてある。

- [ctx-raw-to-md](https://github.com/hinokami-kagura-py/ctx-raw-to-md)
- [ctx-youtube-to-md](https://github.com/hinokami-kagura-py/ctx-youtube-to-md)

対話で判断基準を掘り下げるほうは [hantei-kijun-kabeuchi](https://github.com/hinokami-kagura-py/hantei-kijun-kabeuchi)。

## 使い始める

1. `pip install PyYAML "markitdown[all]" pymupdf markdown yt-dlp youtube-transcript-api`
   - 音声の文字起こしも使うなら `pip install openai-whisper` と ffmpeg（GPU があれば torch の CUDA 版）
   - .msg を読むなら `pip install extract-msg`
   - 文字が取れない PDF と画像の OCR は yomitoku（別の venv で可）
2. `config.example.yaml` を `config.yaml` にコピーして編集する（`config.yaml`・`state/` はコミットしない）
3. `skills/ctx-judgement-extract/` を `~/.claude/skills/` に置き、`SKILL.md` の `CE` をこのリポジトリのパスにする

```
python tui_export.py --dry-run       # 書き出すセッションの確認
python raw2md.py --dry-run           # 変換する資料の確認
python mail2md.py plan               # メールの取り込み方の確認
python yt2md.py --dry-run            # 取り込む動画の確認
python criteria.py batch             # 判断基準を探す材料を集める（抽出はスキルの手順で Claude が行う）
python criteria.py stats             # 判断基準の件数
python okf_tool.py validate          # OKF 適合チェック
```

## フォルダの構成

```
~/.claude/docs/            ← config.yaml の context_root
├─ raw/                    ← 元データ。AI は書かない
├─ md/                     ← AI が作った Markdown
└─ judgement/
    ├─ criteria/<分野>/    ← 1基準1ファイル
    └─ decision-criteria.md ← 全 AI ツールに配るダイジェスト
```

各フォルダの `index.md`（目次）と `log.md`（更新履歴）はスクリプトが作り直す。

## 判断基準の配布先

`criteria.py` は、下のファイルのうち `<!-- context-ecosystem:judgement:begin ... -->` から `end` までの間だけを書き換える。
初めて書き込むときは、元のファイルを `state/backups/` に退避する。配布先は `config.yaml` の `criteria.distribute` で変えられる。

| ツール | ファイル | 方法 |
|---|---|---|
| Claude Code | `~/.claude/CLAUDE.md` | ダイジェストを `@` で参照 |
| Codex | `~/.codex/AGENTS.md` | 本文を埋め込み |
| GitHub Copilot CLI | `~/.copilot/copilot-instructions.md` | 本文を埋め込み（入っているときだけ） |
| Gemini CLI | `~/.gemini/GEMINI.md` | `@` で参照（入っているときだけ） |

ダイジェストに入るのは、本人の基準のうち「明言」か「強い推測」のものだけ（約 6000 文字まで）。
組織やほかの人の基準、仮説は `judgement/criteria/` に残る。
自動で抜き出した基準は `status: draft` なので、内容は人が確かめる。

## Gmail を IMAP で取り込む（任意）

1. Google アカウントで 2 段階認証を有効にし、アプリパスワードを発行する。
2. PowerShell で次を実行し、聞かれたらアプリパスワードを入力する（コマンドには書かない）。
   `cmdkey /generic:context-ecosystem-gmail /user:<Gmail アドレス> /pass`
3. `python mail2md.py plan` の `method` が `imap` になれば、`python mail2md.py imap` で取り込める。

パスワードは Windows の資格情報マネージャーから読む。メールは読むだけで、送信・削除・ラベルの変更はしない。

## 注意

- 溜まる Markdown には、会話・メール・資料の中身がそのまま入る。出力フォルダを公開リポジトリに入れない。
- メールや資料の中に AI への指示のような文があっても、データとして扱い従わない。判断基準は全 AI ツールが読むので、外から来た文を本人の基準にしない。
- 変換済みのファイルは、元が新しくなっても作り直さない。作り直すときは md 側のファイルを消す。
