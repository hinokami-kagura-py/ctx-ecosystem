# OKF（Open Knowledge Format）v0.3 の要点

出典: https://github.com/open-knowledge-format/open-knowledge-format の SPEC.md（v0.3。2026-06 に Google Cloud が v0.1 を公開、
旧リポジトリ GoogleCloudPlatform/open-knowledge-format は v0.2 で凍結）。2026-11-24 に読んだ内容を要約したもの。

## バンドルとファイル

- バンドル = Markdown ファイルのディレクトリツリー。ここでは `~/.claude/docs` がルート。
- `index.md` と `log.md` は予約名（コンセプトにしない）。どの階層に置いてもよい。
- コンセプト = 予約名以外の `.md` で、frontmatter に空でない `type` があるもの。frontmatter の無い `.md`（README など）は
  コンセプト扱いされないだけで、バンドルの適合性は壊さない（検証ツールは警告を出してよい）。
- `.md` 以外はアセット（リンク先や画像として参照できる）。`.` で始まるファイル・フォルダはバンドルの外。
- コンセプト ID = バンドル内のパスから `.md` を除いたもの。

## frontmatter

- ファイル先頭が `---` の行、次の `---` の行までが YAML 1.2 のマッピング（core schema）。重複キー禁止、独自タグ禁止。
  数値や真偽値に見える文字列はクォートする（例 `okf_version: "0.3"`）。
- 必須は `type` だけ。推奨: `title`、`description`（1文）、`resource`（元の実体の URI）、`tags`。
- 出所: `sources`（各要素に `resource` 必須、`id`・`title`・`author`・`last_modified` など任意）。本文の脚注 `[^id]` は `sources[].id` と対応させる。
- 信頼・鮮度: `generated: {by, at}`（`by` 必須。最後に意味のある変更をした主体）、`verified: [{by, at}]`（両方必須）、
  `status: draft | stable | deprecated`（無ければ stable）、`superseded_by`（deprecated のときの後継）、`stale_after`。
- 主体（actor）の書き方: `<producer>/<version>`（例 `context-ecosystem-raw2md/0.1`）か `<scheme>:<id>`（`human:` `team:` `process:`）。
  `human:` の検証だけが「人が確認した」扱いになる。検証が `generated.at` より古ければ「変更前の確認」で、今の信頼度には数えない。
- 時刻: RFC 3339。`2026-06-30T14:00:00+09:00` のようなオフセット付き日時か、`2026-06-30`（その日の UTC 0 時）。
- 独自キー: `x-<producer>-<name>`。このツール群は `x-ctx-*` を使う。未知のキーは読み手が保持しなければならない。
- null・空文字・空リストは「無い」のと同じ。

## リンクとパス

- 通常の Markdown リンク `[text](target)` と参照形式リンクだけがリンク（`[[wikilink]]` は不可）。
- URI スキームがあれば絶対 URI、`/` 始まりはバンドルルート基準、それ以外はそのファイルのあるフォルダ基準。
- 値は RFC 3986 の URI 参照。空白や非 ASCII はパーセントエンコードする（例 `%E4%BC%9A%E8%AD%B0.md`）。大文字小文字を区別。
- バンドル外を指すパスはローカルファイルとして読まない（`file:///C:/...` は外部扱い）。

## index.md

- frontmatter なし。ただしバンドルルートの `index.md` だけは `okf_version`・`title`・`description`・`license` を持てる（再生成しても保持する）。
- `# 見出し` ごとに `* [タイトル](相対URL) - 説明` の箇条書き。サブフォルダは `* [名前](sub/) - 説明`。

## log.md

- frontmatter なし。`## YYYY-MM-DD` の日付見出しを新しい順に並べ、その下に箇条書き（`**Creation**` `**Update**` `**Deprecation**` を先頭に付ける慣習）。

## このツール群で使っている type

| type | 作るスキル | 置き場所 |
|---|---|---|
| Conversation Log | ctx-tui-export | md/claude-sessions/YYYY-MM/ |
| Document / Presentation / Spreadsheet / Web Page / Book / Note / Source Code / Transcript / Image Text | ctx-raw-to-md | md/<raw と同じ相対パス> |
| Email Thread / Email | ctx-mail-to-md（.eml は ctx-raw-to-md も） | md/mail/<gmail\|outlook>/YYYY-MM/ |
| Transcript（YouTube。`x-ctx-youtube-id`・`x-ctx-summary` 付き） | ctx-youtube-to-md | md/youtube/YYYY-MM/ |
| Decision Criterion | ctx-judgement-extract | judgement/criteria/<分野>/ |
| Decision Criteria Digest | ctx-judgement-extract | judgement/decision-criteria.md |
