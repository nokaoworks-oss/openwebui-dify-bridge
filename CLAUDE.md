# CLAUDE.md — 引き継ぎメモ

このリポジトリを移行先サーバーで扱う Claude 向けのメモです。利用者向けの手順は [README.md](README.md) にあります。

## 何をするものか

Open WebUI から Dify のアプリを呼び出し、Dify ナレッジの引用元ファイルを **Open WebUI の右パネル（プレビュー）で表示する**ための Open WebUI 関数（Pipe）です。利用者が「ビュー」と呼んでいるのはこの右パネル表示です。

- Open WebUI 本体のコードは一切変更していない。カスタマイズは「関数 `dify_pipe.py` の登録」と「管理画面の設定」だけ。
- 移行先には Dify と LiteLLM が既にある前提。Ollama や WSL など、開発 PC 用の構成はこのリポジトリに含めていない。

動作確認した組み合わせ: **Open WebUI 0.13.5 / Dify 1.20.0**（2026-11-27、Windows 11 上）。移行先のバージョンが違う場合は、下の「依存している非公開の動き」を必ず確認すること。

## 仕組み

全体の構成図は [docs/architecture.svg](docs/architecture.svg)（README の先頭にも表示）。構成を変えたら図も更新すること（利用者は文章だけの説明より図を求めている）。

1. Valve `DIFY_API_KEYS`（カンマ / 改行区切り）のアプリごとに、`pipes()`（async のマニフォールド）が 1 モデルを返す。
   - モデル ID は `dify.<sha256(API キー)の先頭 12 桁>`。キーを作り直すと ID が変わる。
   - 表示名は Dify の `GET /v1/info` の `name`（アプリ名）。`APP_NAME_TTL`（300 秒）だけメモリにキャッシュ。取得失敗時は前回の名前、無ければ「Dify（…末尾4文字・接続できません）」。
   - キーが 1 つも無いときは `setup` というモデルを 1 つ出し、選ぶと設定を促すメッセージを返す。
2. `pipe()` は `body["model"]` の `.` 以降でアプリを特定し、Dify の `POST /v1/chat-messages`（`response_mode: streaming`）を呼んで、`message` / `agent_message` イベントの `answer` を順に返す。
   - 「アプリ ID:Open WebUI の chat_id」→ Dify の `conversation_id` を `self.conversations`（メモリ）に保持して会話を引き継ぐ。チャットの途中でモデルを切り替えても、別アプリの会話 ID は送らない。
   - タイトル生成などの内部タスク（`__task__` あり）は会話を引き継がない単発呼び出し。
   - `workflow_finished` の `status: failed` と `error` イベントは、エラー文として回答に出す（出さないとフロー失敗時に質問文のオウム返しだけが見える）。
3. `message_end` の `metadata.retriever_resources`（Dify アプリの「引用と帰属」がオンのときだけ入る）から引用を作り、`__event_emitter__` で `type: "source"` イベントを送る。
4. Valve `DIFY_DATASET_API_KEY` があれば、引用された文書の元ファイルを `GET /v1/datasets/{dataset_id}/documents/{document_id}/download`（署名付き URL を返す）で取得し、Open WebUI のファイルとして保存する。
   - ファイル ID は `uuid5("dify-original:{user_id}:{document_id}")`。同じ文書は 2 回目以降ダウンロードしない。
   - テキスト系（`TEXT_EXTS`）は UTF-8 に変換してから保存（Open WebUI のプレビューは UTF-8 しか読めない）。
   - PDF は `pypdf` で本文を取り出し、チャンクが含まれるページ（0 始まり）を探す。失敗しても致命的にしない（1 ページ目から表示）。開発時に `pypdfium2` と比べ、ナレッジの PDF 3 件・159 チャンクすべてで同じページになることを確認済み。
5. 引用の `metadata` に `file_id` と `page` を付ける。Open WebUI はクリック時に右パネルでそのファイルをプレビューする。

### 依存ライブラリを増やさない理由

Open WebUI は関数の frontmatter の `requirements:` を pip でインストールし、**失敗すると例外を上げて関数の読み込み自体が失敗する**（0.13.5 の `utils/plugin.py` の `install_frontmatter_requirements`）。移行先はインターネットに出られない可能性があるため、frontmatter に `requirements` を書かず、Open WebUI 本体の依存（`httpx`・`pypdf`・`requests` 経由の `charset-normalizer`）だけを使う。新しいライブラリが必要になった場合は、frontmatter に書かずに wheel を用意して Open WebUI の環境へ事前に入れること。

## 依存している非公開の動き（アップデートで壊れうる箇所）

| 依存先 | 内容 | 確認方法 |
|---|---|---|
| バックエンド内部モジュール | `open_webui.models.files.Files`（`get_file_by_id` / `insert_new_file`）、`FileForm`、`open_webui.storage.provider.Storage`（`upload_file` / `get_file`） | `dify_pipe.py` の `_source_file()`。0.13.5 では `routers/files.py` のアップロード処理と同じ呼び方 |
| 引用クリック時の動き（フロントエンド） | 引用の `metadata[0].file_id` があり、`external` でなく、表示名が URL でも `.doc/.ppt/.odt/.ods/.odp/.rtf/.epub/.msg` でもなければ、右パネルでプレビューを開く。`page` は 0 始まりで渡す（画面側で +1）。`document` の本文が強調用の passages になる | ビルド済み JS（`open_webui/frontend/_app/immutable/`）で `C?.file_id&&!C.external` を検索 |
| プレビューの表示方法の決まり方 | 表示名（`metadata.name`）の**末尾の拡張子**で描画方法を決める（pdf / docx / pptx / xlsx・xls / 画像 / テキスト など）。そのためページ番号は名前の先頭に付ける（`p.2 ｜ 文書名.pdf`）。末尾に何か付けるとテキスト表示になる | 同じ JS で `readExcelWorkbook` や `new Set(["pdf","docx","pptx"` を検索 |
| `source` イベント | `type: "source"` の `data`（`source` / `document` / `metadata` / `distances`）をメッセージの `sources` に保存する | `open_webui/socket/main.py` の `event_type in ('source', 'citation')` |

`metadata.source` を URL にすると、引用一覧の表示名が URL になる。そのためチャンク ID を入れている。

右パネルに URL を埋め込む `source.embed_url` もあるが、iframe のサンドボックスが厳しく（`allow-same-origin` なし）中身が表示されない環境があり、回答の上に空の埋め込み枠も出るため採用していない。

## 移行先での導入

README の手順どおり。管理画面で手作業でもよいが、API で入れる場合は次のとおり（管理者の API キーが必要。Open WebUI は既定で API キー無効なので、`ENABLE_API_KEYS=true` か管理画面で有効化する）。

```bash
BASE=https://<open-webui>   KEY=<管理者の API キー>
# 新規登録（関数 id は "dify"。モデル ID は dify.<キーのハッシュ> になる）
python3 - <<'EOF' > /tmp/fn.json
import json; print(json.dumps({"id": "dify", "name": "Dify", "content": open("dify_pipe.py", encoding="utf-8").read(), "meta": {"description": "Dify bridge"}}))
EOF
curl -sf -X POST "$BASE/api/v1/functions/create" -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" -d @/tmp/fn.json
# 2 回目以降は .../functions/id/dify/update に同じ内容を POST
curl -sf -X POST "$BASE/api/v1/functions/id/dify/toggle" -H "Authorization: Bearer $KEY"   # 有効化（トグルなので状態に注意）
curl -sf -X POST "$BASE/api/v1/functions/id/dify/valves/update" -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"DIFY_BASE_URL":"https://<dify>/v1","DIFY_API_KEYS":"app-...,app-...","DIFY_DATASET_API_KEY":"dataset-..."}'
```

API キーはリポジトリやログに残さないこと。Valves は Open WebUI の DB に保存される。

## 動作確認のチェックリスト

1. モデル一覧に、登録したアプリが Dify 上のアプリ名で出る（「接続できません」が出たらキーか `DIFY_BASE_URL` を確認）
2. ナレッジに関係ない質問で、回答がストリーミングで返る
3. 続けて質問し、前の発言を踏まえた回答になる（会話の引き継ぎ）
4. ナレッジに関係する質問で、回答の下に「N 件のソース」が出る
5. ソースの文書名をクリックすると右パネルに元ファイルが開く（PDF は該当ページ、引用箇所が黄色で強調）
6. Open WebUI のタスクモデルを LiteLLM 経由のモデルにしてあり、Dify のログに `### Task:` で始まる会話が増えていない

## トラブルシューティング（開発時に実際に起きたもの）

| 症状 | 原因と対処 |
|---|---|
| ソースが出ない | Dify アプリの「引用と帰属」がオフ、またはオンにした後に公開し直していない。Dify の UI は自動保存の直後に公開すると反映漏れすることがある。公開メニューで「更新を公開」が押せる状態なら未公開の変更がある |
| 回答が質問文のオウム返し | チャットフローに LLM ノードが無い（テンプレート「知識リトリーバル + チャットボット」は回答ノードが `{{#sys.query#}}`）、またはフローが途中で失敗している |
| 「Dify ワークフローエラー: … reranking_enable …」 | ナレッジ検索ノードの `multiple_retrieval_config.reranking_enable` が null になっていた。検索設定の Rerank スイッチを一度オン→オフにして公開し直す |
| 「Model … credentials is not initialized」 | テンプレートが未設定のモデル（例: gpt-3.5-turbo）を参照している。ノードのモデルを LiteLLM 経由のものに変える |
| 右パネルがテキスト表示になる | 表示名の末尾が拡張子で終わっていない（上の「表示方法の決まり方」） |
| 右パネルが空 | テキスト系ファイルが UTF-8 以外で保存された（関数は v0.5 以降で変換済み）、またはダウンロード失敗 |
| 引用はあるがファイルが開かない | `DIFY_DATASET_API_KEY` が無い・誤り、または Dify が返すダウンロード URL に Open WebUI のサーバーから届かない（Dify の `FILES_URL` の設定次第で絶対 URL になる。相対 URL なら `DIFY_BASE_URL` のホストを補う）。Open WebUI のログに `[dify pipe] citation file failed:` が出る |
| ナレッジがヒットしない | エコノミー（キーワード）方式のナレッジは、カタカナだけの語で検索にかからない。Shift_JIS の CSV は Dify 取り込み時に文字化けする |

## 「会話が続かない」問題（Dify 側のフロー構成）

利用者から「直前の回答を踏まえた質問（第5条は？／第4条の詳細は？）に答えられない」という課題が出た。条文に限らず、いろいろな Q&A アプリで使う前提なので、書き換えのプロンプトは分野を問わない形（指す対象を補う／同じ対象の別話題では前の話題を含めない／無関係な質問はそのまま、の 3 パターンを例つき）にしてある。原因は Dify チャットフローのナレッジ検索が `sys.query`（今回の質問文だけ）で検索すること。LLM ノードのメモリは有効でも検索には効かない。Open WebUI の関数では解決しない（関数は query と conversation_id を渡すだけ）。

対処は README の「会話が続かない…場合の Dify 側の対処」のとおり、検索の前に「質問の書き換え」LLM ノードを入れ、検索のクエリ変数をその出力にする。

開発 PC（qwen2.5:1.5b）での検証結果（2026-11-28）:

| | 2 問目「5番目の項目の詳細は？」の検索文 | 検索ヒット |
|---|---|---|
| 対処前 | 「5番目の項目の詳細は？」（質問そのまま） | 0 件 |
| 対処後 | 前の回答の内容を補った文 | 3 件 |

- 仕組みとして検索文に会話の文脈が入り、ヒットするようになることは確認した。ただし 1.5B のモデルは書き換えの指示をよく守らず（質問ではなく回答のような文を出す、1 問目で語の繰り返しを出す）、1 問目の回答自体も資料と違う内容だったため、**回答の正しさは移行先の LiteLLM のモデルで確認が必要**。
- 分野を問わない例つきプロンプトに変えた後も、1.5B は質問文ではなく回答のような文を出した。ただし話題を変えた 2 問目（講習日程 → 受講料）では、前の話題（日程）は検索文に入らず、受講料の箇所が 3 件ヒットした。書き換えの形式が守られるかは移行先のモデルで確認する。
- 書き換えノードに出力上限が無いと、小さいモデルで生成が 10 分以上止まらなくなった。上限（Ollama は `num_predict`、OpenAI 互換は `max_tokens`）を必ず付ける。
- LLM 呼び出しが 1 回増えるため、応答が書き換え 1 回分遅くなる。

### Dify のフローを API で編集するときの注意

- 下書きの保存は `POST /console/api/apps/{app_id}/workflows/draft`（`graph` / `features` / `conversation_variables` / `hash`。Dify 1.20 は `environment_variables` を送ると 400）、公開は `POST .../workflows/publish`。ブラウザのサインイン済みページから `X-CSRF-Token`（cookie `csrf_token` の値）を付けて呼ぶ。
- **そのアプリの編集画面を開いたままだと、画面側の自動保存で古い構成に上書きされる**（実際に 4 秒後に戻された）。編集画面を閉じて（アプリ一覧などに移動して）から保存し、保存後に開き直す。
- 通常は Dify の画面で編集すればよい。上の方法は画面操作が難しいときの代替。

## 既知の制約

- **会話の対応はプロセスのメモリ上**: Open WebUI を再起動すると Dify 側の会話が切れる。`UVICORN_WORKERS` が 2 以上やレプリカ構成だと、ワーカーごとに別のメモリになり会話が引き継がれないことがある。必要なら Open WebUI のチャットのメタデータなど共有できる場所に保存する改修を検討する。
- **元ファイルのキャッシュ**: 文書 ID 単位で 1 回だけ取得する。Dify で中身を差し替えても古いファイルが出る（Open WebUI のファイルを削除すれば取り直す）。
- **Open WebUI で添付したファイルは Dify に渡さない**。ワークフロー型アプリ（`/workflows/run`）は未対応。
- 引用箇所の強調は PDF / txt / md / docx のみ。CSV / Excel は Dify がチャンクを `列名: 値;...` に組み替えるため一致しない。

## アップデート時の確認手順

1. 変更履歴で、関数（Pipe）の呼び出し方、`source` イベント、`Files` / `Storage` の API に変更がないか見る
2. 上の「依存している非公開の動き」を新しいバージョンのコードで検索し直す
3. 動作確認のチェックリストを通す
