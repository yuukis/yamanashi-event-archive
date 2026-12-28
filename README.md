# Yamanashi Tech Events Archive

Markdown + YAML front matter のイベント原本から、[Yamanashi Tech Events API](https://github.com/yuukis/yamanashi-event-api)
が読み込める archive index JSON を生成するリポジトリです。

## ディレクトリ

- `archive.yaml`: archive index のスキーマバージョンです。`source` は生成時に
  GitHub Actions の環境変数、またはローカルの Git 情報から補完されます。
- `content/communities/*.md`: `/groups` に出すコミュニティ原本です。
- `content/events/{group_key}/{YYYY-MM-DD}-{serial}.md`: イベント原本です。
- `public/index.json`: 生成された archive index です。GitHub Pages ではこの
  ディレクトリを公開します。
- `public/assets/events/*`: GitHub Actions が取得・リサイズしたイベントの
  OGP画像です（ビルド生成物のためリポジトリには保存しません）。

## 生成

```bash
python3 scripts/generate_archive_index.py
```

生成されるイベント `uid` は次の形式です。

```text
{group_key}-{YYYY-MM-DD}-{serial}@{archive_source_key}
```

`archive_source_key` は生成時に取得したリポジトリ名を使います。

生成される `source` は、GitHub Actions では `GITHUB_REPOSITORY`、
`GITHUB_SERVER_URL`、`GITHUB_REF_NAME` から作られます。ローカル実行時は
`git remote get-url origin` と現在の Git ブランチから補完されます。

## イベント原本

```markdown
---
title: 山梨Web勉強会 第1回
event_url: https://example.com/archive/yamanashi-web/2012-05-19-001
started_at: 2012-05-19T14:00:00+09:00
ended_at: 2012-05-19T17:00:00+09:00
updated_at: 2012-05-18T20:00:00+09:00
open_status: close
place: 山梨県立図書館
address: 山梨県甲府市北口2-8-1
---
山梨Web勉強会の初回イベント。
```

`group_key`、日付、serial はファイルパス
`content/events/{group_key}/{YYYY-MM-DD}-{serial}.md` から補完されます。
本文は `description` が未指定の場合に使われます。
`updated_at` はビルド時刻から補完されないため、原本サイトの更新日時、
公開日時、または取得できない場合は `started_at` を明示してください。

## イベント画像

`main` ブランチのデプロイでは、各イベントの `event_url` から `og:image` を
取得し、縦横比を維持したまま横幅最大640pxへ縮小します。画像は元画像と同じ
形式で保存します。
画像は GitHub Pages の `assets/events/` から配信され、そのURLがイベントの
`image_url` に入ります。OGPがない、リンク切れなどで取得できないイベントは
`image_url: null` となり、ほかのイベントの公開は継続します。
画像のファイル名はイベントUIDから決定するため、取得処理を変更しても公開パスは
変わりません。クエリ文字列は画像処理バージョンだけで決まるため、同じ形式の
OGP画像を再取得して内容が変わってもURLは変わらず、公開ファイルだけを
置き換えます。元画像の形式が変わった場合は、元形式を維持するため拡張子も
変わりますが、同じイベントUIDの旧拡張子の画像も公開を継続します。

取得済み画像と、イベントUID・`event_url` の対応は GitHub Actions のキャッシュ
に保存します。通常の更新ではキャッシュを再利用するため、新規イベントまたは
`event_url` が変わったイベントだけを取得します。Actionsのキャッシュが失効した
場合も、Pagesに公開済みの変換画像を再利用します。キャッシュは実行ごとの
スナップショットとして保存され、次回実行では最新のものを再利用します。
画像のリサイズ方法を変更する場合は `image-processing-version.txt` の値も更新
してください。取得処理やキャッシュ制御だけを変更した場合は、この値を変えない
ことで変換済み画像を再利用します。

特定イベントだけを再取得する場合は、GitHub Actionsの
`Deploy archive index to GitHub Pages` を手動実行し、`fetch_uids` に対象の
イベントUIDを入力します。UIDはカンマ、空白、または改行で複数指定できます。
指定時は対象イベントだけを元サイトから再取得し、対象外イベントはキャッシュ
またはPagesの既存画像を再利用します。再取得に失敗しても既存画像があれば維持
されます。対象外で再利用できる画像がないイベントは、取得失敗とは分けて
`missing outside target` として集計されます。
Web Archiveへのアクセスは通常より長い60秒のタイムアウトを使用し、タイムアウト
した場合は2秒待って1回だけ再試行します。

ローカルで画像まで生成する場合は、依存ライブラリを入れてから実行します。

```bash
python3 -m pip install -r requirements-image.txt
python3 scripts/generate_archive_index.py
python3 scripts/cache_event_images.py
```

UIDを指定して再取得する場合:

```bash
python3 scripts/cache_event_images.py \
  --fetch-uids "group-2026-01-01-001@yamanashi-event-archive"
```

## 検証

```bash
python3 -m unittest discover -s tests
```

## ライセンス

プログラムと設定（`scripts/`、`tests/`、`.github/`、`archive.yaml` など）とこの README は、
[Apache License 2.0](LICENSE) で公開しています。

次のものはライセンスの対象外です。権利は、各イベントの主催者やコミュニティなど、
それぞれの権利者にあります。

- `content/`: イベントとコミュニティの情報（説明文など）
- `public/assets/`: コミュニティのロゴなどの画像
- 生成して公開する `index.json` に含まれる上記の情報と、`event_url` などから取得したイベント画像

ほかの地域で使う場合は、`content/` と `public/assets/` を自分の地域のものに入れ替えてください。
