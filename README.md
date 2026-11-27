# openwebui-dify-bridge

Open WebUI のチャット画面から Dify のアプリを呼び出し、ナレッジの引用元ファイル（PDF・Word・Excel・CSV・txt・md）を Open WebUI の右パネルで表示するための関数と起動スクリプトです。

- Open WebUI 本体のコードは変更しません。Open WebUI の「関数（Pipe）」として登録して使います。
- Windows 11 + WSL2（Ubuntu）で動作を確認しています。

## 構成

```
Windows
├─ Open WebUI（Python 3.11 の venv）  http://localhost:8080
│    └─ 関数「Dify」(dify_pipe.py) ──→ Dify API
└─ WSL2 Ubuntu（Docker Engine）
     ├─ Dify（docker compose）        http://localhost
     └─ Ollama（コンテナ）            http://localhost:11434
```

| ファイル | 内容 |
|---|---|
| `dify_pipe.py` | Open WebUI に登録する Pipe 関数。Dify のチャット API を呼び、引用元ファイルを Open WebUI に取り込んで引用に付ける |
| `start.ps1` | Open WebUI を起動する（`127.0.0.1:8080`） |
| `start-dify.ps1` / `start-dify.sh` | WSL 上の Dify を起動し、ウィンドウを開いている間 WSL を止めない |
| `requirements.txt` | Open WebUI の venv に入れるパッケージ（動作確認したバージョン） |

## セットアップ

### 1. Open WebUI（Windows）

Open WebUI は Python 3.13 に対応していないため、Python 3.11 を使います。

```powershell
winget install --id Python.Python.3.11 --scope user
py -3.11 -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

http://localhost:8080 を開き、最初に作るアカウントが管理者になります。

### 2. Docker Engine と Dify（WSL2 Ubuntu）

Docker Desktop は使わず、Ubuntu に Docker Engine を直接入れます（systemd が有効な WSL が前提）。

```bash
sudo apt-get update && sudo apt-get install -y docker.io docker-compose-v2
sudo usermod -aG docker $USER   # 反映には WSL の再起動が必要
cd ~ && git clone --depth 1 --branch <最新のリリースタグ> https://github.com/langgenius/dify.git
cd ~/dify/docker && cp .env.example .env
# .env の DIFY_AGENT_LOCAL_SANDBOX_AUTH_TOKEN に `openssl rand -hex 32` の値を入れる
```

起動は Windows 側から行います（`start-dify.sh` は `~/dify/docker` を前提にしています）。

```powershell
powershell -ExecutionPolicy Bypass -File .\start-dify.ps1
```

http://localhost/install で Dify の管理者アカウントを作ります。

### 3. Ollama（ローカル LLM、任意）

Dify と同じ Docker ネットワークで動かすと、Dify から `http://ollama:11434` で使えます。

```bash
docker run -d --name ollama --restart unless-stopped --network docker_default \
  -p 11434:11434 -v ollama:/root/.ollama ollama/ollama
docker exec ollama ollama pull qwen2.5:1.5b
```

Dify の「連携 → モデルプロバイダー → Ollama → モデルを追加」で、Base URL に `http://ollama:11434` を指定します。

### 4. Dify アプリの設定

- チャットボット / チャットフロー / エージェントのアプリを作り、「API アクセス」でアプリの API キー（`app-...`）を作る
- ナレッジの引用を使う場合
  - アプリの「機能」で **引用と帰属** をオンにして公開する
  - ナレッジ画面の「サービス API → API キー」でナレッジの API キー（`dataset-...`）を作る

### 5. Open WebUI に関数を登録

1. 管理者パネル → 関数 → ＋ で `dify_pipe.py` の内容を貼り付けて保存し、有効にする
2. 関数の Valves を設定する

| Valve | 値 |
|---|---|
| `DIFY_BASE_URL` | `http://localhost/v1` |
| `DIFY_API_KEY` | Dify アプリの API キー |
| `DIFY_DATASET_API_KEY` | Dify ナレッジの API キー（空なら引用元ファイルを取り込まない） |
| `MODEL_NAME` | モデル一覧に出す名前（既定は `Dify`） |

モデル一覧に「Dify」が出れば完了です。別の Dify アプリを使う場合は、関数を複製して別のキーと名前を設定します。

おすすめ設定: 管理者設定 → インターフェース → タスクモデルを Ollama などのローカルモデルにすると、タイトル生成などの内部処理で Dify に余計な会話が作られません。

## 引用元の表示

回答の下のソースをクリックすると、右パネルに元ファイルが開きます。

| 形式 | 表示 | 引用箇所の強調 |
|---|---|---|
| PDF | PDF ビューア（該当ページを開く） | ○ |
| txt / md | テキスト / 整形した Markdown | ○ |
| Word（.docx） | 文書のレイアウトで表示 | ○ |
| CSV / Excel（.xlsx） | 表で表示 | × |

- テキスト系のファイルが Shift_JIS などでも、UTF-8 に変換して取り込みます。
- 古い形式（.doc / .ppt など）は Open WebUI の右パネルの対象外です。

## 注意事項

- **Open WebUI のアップデート**: 本体のコードは変更していませんが、関数は Open WebUI の内部モジュール（ファイル保存）と、画面側の非公開の動き（引用クリックで右パネルを開く・表示名の拡張子で表示方法を決める）に依存しています。アップデート後は、ナレッジについて質問して引用が開くかを確認してください。動作確認したバージョンは `requirements.txt` にあります。
- **Dify の CSV**: Shift_JIS の CSV は Dify への取り込み時に文字化けします。UTF-8 で保存してから登録してください。
- **キーワード検索（エコノミー）のナレッジ**: カタカナだけの語では検索にかからないことがあります。
- **会話の引き継ぎ**: Open WebUI のチャットと Dify の会話の対応はメモリ上だけに持つため、Open WebUI を再起動すると次のメッセージから新しい会話になります。
- **Open WebUI のデータの場所**: `start.ps1` で `DATA_DIR` を指定していますが、0.13.5 では効かず、チャット履歴などは `venv\Lib\site-packages\open_webui\data\` に保存されます。venv を作り直す前に、このフォルダをバックアップしてください。
- **Docker Desktop**: 環境によってはソケットファイルの問題で起動しないため、この構成では WSL の Docker Engine を使っています。
