# transcripts

Fast, lightweight full-text search and reader for Anthropic's **“Your thoughts on AI”** interview dataset
(187,098 interviews, 6.2M turns, 82 languages). Python standard library + SQLite only — no dependencies, no CDN.

Anthropic の公開インタビューデータ「Your thoughts on AI」を、ローカルまたは公開サーバーで全文検索・閲覧するための非公式ビューアです。

- 公開版: https://transcripts.1zworks.com
- これは非公式の個人プロジェクトで、Anthropic とは関係ありません。

## 特徴

- **多言語の全文検索**：SQLite FTS5 の trigram 索引を使います。3 文字以上の語は、どの言語でも部分一致で探せます。
  - 2 文字の語は専用の索引を使います。日本語・中国語・韓国語・タイ語などは部分一致、英語などは単語単位の一致です（`AI` で探しても `said` は出てきません）。
  - スペースで区切った語は AND 検索、`"lost my job"` のように引用符で囲むとフレーズ検索になります。
- **絞り込み**：言語・国・発言者・注意ラベルは全文索引の中に埋め込んであるので、よく出る語と組み合わせても速く返ります。タグ（12 問分を階層ツリーで表示）でも絞り込めます。
- **会話の表示**：チャット形式で表示し、検索語をハイライトします。ヒット間の移動、右から左へ書く言語、ダークモード、スマホ幅に対応しています。
- **キー操作**：`/` 検索、`j` `k` 移動、`n` `N` ヒット移動、`r` ランダム、`c` ID コピー。

## ローカルで使う

1. 配布元からデータセットを入手します：https://institute.anthropic.com/your-thoughts-on-ai/
2. 索引を作ります（約 15 分。できあがる `data/transcripts.db` は約 6GB）。SQLite 3.45 以上が必要です。
   ```sh
   python3 build_index.py /path/to/transcripts.jsonl
   ```
3. `./start.sh` を実行すると http://127.0.0.1:47321/ がブラウザで開きます。止めるときは `./stop.sh` です。
4. 表として眺めたいときは `./datasette.sh` を実行してください（[Datasette](https://datasette.io/) が別途必要です）。

## 公開版の構成と悪用対策

```
browser → Cloudflare (WAF + rate limiting) → Cloudflare Tunnel (no open ports)
        → nginx 127.0.0.1 (limit_req / limit_conn / timeouts) → server.py 127.0.0.1 (TV_PUBLIC=1) → SQLite (read-only)
```

- **Turnstile のゲート**：トークンをサーバー側の `siteverify` で検証し、ホスト名と `action` も照合します。通過すると HMAC 署名付きの HttpOnly Cookie（有効期限 24 時間）を発行します。API はこの Cookie がないと使えません。
- **レート制限**：セッション単位と IP 単位のトークンバケットに加え、1 日あたりの上限があります。重い処理ほど多くの利用枠を消費し、クエリにかかった時間の分も後から差し引きます。IP ごとの同時リクエスト数にも上限があります。
- **クエリの上限**：SQL 1 本は最長 3 秒で打ち切ります。件数は 10,000 で数えるのをやめ、1 文字の語は拒否します。語数・文字数・フィルタ数にも上限があり、ページ送りは keyset 方式だけです。
- **同時実行の上限**：SQL は全体で 4 本まで、接続は 64 本までにしています。空きがないときは待たせずにすぐ 503 を返します。
- **OS 側の隔離**：systemd のサンドボックスで、CPU 1.5 コア・メモリ 2GB までに制限しています。ファイルシステムは読み取り専用で、権限も持たせていません（`deploy/transcripts.service`）。
- **ブラウザ側の保護**：厳しい CSP（外部から読み込めるスクリプトは Turnstile のみ）を設定し、`noindex` と `robots.txt` で検索エンジンのインデックスを拒否しています。

デプロイの手順は `deploy/install.sh` を参照してください。秘密情報はサーバー上の `/etc/transcripts/` にだけ置き、このリポジトリには含めません。

## ライセンス

- コード：MIT（`LICENSE`）
- データ：このリポジトリには含めていません。データセットは Anthropic による [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) です。
  出典：Handa et al., “[What Half a Million People Want from AI](https://institute.anthropic.com/your-thoughts-on-ai/)”, Anthropic, 2026。
  公開版では、検索用に索引化・整形した形で表示しています。
- データセットの利用条件として、データに登場する人を特定したり、連絡を取ろうとしたりしないでください。
