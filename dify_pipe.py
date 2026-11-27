"""
title: Dify
description: Dify のチャットアプリ（チャットボット / エージェント / チャットフロー）を Open WebUI のモデルとして呼び出し、ナレッジの引用元を右パネルのファイルプレビューで開けるようにする。複数アプリに対応し、モデル名は Dify のアプリ名
version: 0.6.0
"""

# 依存ライブラリは Open WebUI 本体に含まれるもの（httpx / pypdf / charset-normalizer）だけを使う。
# frontmatter に requirements を書くと、インターネットに出られないサーバーで pip が失敗して関数ごと読み込めなくなるため書かない。

import asyncio
import hashlib
import io
import json
import mimetypes
import time
import unicodedata
import uuid

import httpx
from pydantic import BaseModel, Field

APP_NAME_TTL = 300  # アプリ名を Dify から取り直す間隔（秒）


class Pipe:
    class Valves(BaseModel):
        DIFY_BASE_URL: str = Field(default="http://localhost/v1", description="Dify API のベース URL")
        DIFY_API_KEYS: str = Field(
            default="", description="Dify アプリの API キー（app-...）。複数のアプリを使う場合はカンマか改行で区切る。モデル名は各アプリの名前になる"
        )
        DIFY_DATASET_API_KEY: str = Field(default="", description="Dify ナレッジの API キー（dataset-...）。空なら引用元ファイルを用意しない")

    def __init__(self):
        self.valves = self.Valves()
        # 「アプリ:Open WebUI の chat_id」-> Dify の conversation_id（メモリ上のみ。Open WebUI を再起動すると消える）
        self.conversations: dict[str, str] = {}
        # API キー -> (アプリ名, 取得時刻)
        self.app_names: dict[str, tuple[str, float]] = {}

    def _keys(self) -> dict[str, str]:
        """モデルの ID（API キーのハッシュ）-> API キー"""
        keys = [k.strip() for k in self.valves.DIFY_API_KEYS.replace("\n", ",").split(",") if k.strip()]
        return {hashlib.sha256(k.encode()).hexdigest()[:12]: k for k in keys}

    async def _app_name(self, client: httpx.AsyncClient, key: str) -> str:
        cached = self.app_names.get(key)
        if cached and time.time() - cached[1] < APP_NAME_TTL:
            return cached[0]
        try:
            r = await client.get(f"{self.valves.DIFY_BASE_URL.rstrip('/')}/info", headers={"Authorization": f"Bearer {key}"})
            name = r.raise_for_status().json().get("name") or "Dify"
            self.app_names[key] = (name, time.time())
            return name
        except Exception as e:
            print(f"[dify pipe] app name lookup failed: {e}")
            return cached[0] if cached else f"Dify（…{key[-4:]}・接続できません）"

    async def pipes(self):
        keys = self._keys()
        if not keys:
            return [{"id": "setup", "name": "Dify（関数の Valves で DIFY_API_KEYS を設定してください）"}]
        async with httpx.AsyncClient(timeout=5) as client:
            names = await asyncio.gather(*(self._app_name(client, k) for k in keys.values()))
        return [{"id": app_id, "name": name} for app_id, name in zip(keys, names)]

    async def pipe(self, body: dict, __user__: dict = None, __chat_id__: str = None, __task__=None, __event_emitter__=None):
        app_id = str(body.get("model", "")).split(".", 1)[-1]
        api_key = self._keys().get(app_id)
        if not api_key:
            yield "エラー: このモデルに対応する Dify アプリの API キーがありません。関数の Valves で DIFY_API_KEYS を確認してください。"
            return

        query = _last_user_text(body.get("messages", []))
        # 会話はアプリごとに分ける（同じチャットでモデルを切り替えても、別アプリの会話 ID を送らない）
        conv_key = f"{app_id}:{__chat_id__}" if __chat_id__ else ""
        # タイトル生成などの内部タスクは、会話を引き継がない単発の呼び出しにする
        conversation_id = "" if __task__ else self.conversations.get(conv_key, "")
        user_id = (__user__ or {}).get("id", "openwebui")
        payload = {
            "inputs": {},
            "query": query,
            "response_mode": "streaming",
            "conversation_id": conversation_id,
            "user": user_id,
        }
        headers = {"Authorization": f"Bearer {api_key}"}
        url = self.valves.DIFY_BASE_URL.rstrip("/") + "/chat-messages"
        resources = []

        async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=10)) as client:
            async with client.stream("POST", url, json=payload, headers=headers) as resp:
                if resp.status_code != 200:
                    yield f"Dify API エラー {resp.status_code}: {(await resp.aread()).decode(errors='replace')}"
                    return
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    event = json.loads(line[5:])
                    kind = event.get("event")
                    if event.get("conversation_id") and conv_key and not __task__:
                        self.conversations[conv_key] = event["conversation_id"]
                    if kind in ("message", "agent_message"):
                        yield event.get("answer", "")
                    elif kind == "message_end":
                        resources = (event.get("metadata") or {}).get("retriever_resources") or []
                    elif kind == "error":
                        yield f"\n\nDify エラー: {event.get('message')}"
                        return
                    elif kind == "workflow_finished" and event.get("data", {}).get("status") == "failed":
                        yield f"\n\nDify ワークフローエラー: {event['data'].get('error')}"
                        return

        if resources and __event_emitter__ and not __task__:
            await self._emit_citations(resources, user_id, __event_emitter__)

    async def _emit_citations(self, resources: list, user_id: str, emit):
        seen = set()
        for r in resources:
            if r.get("segment_id") in seen:
                continue
            seen.add(r.get("segment_id"))
            label = r.get("document_name") or "ナレッジ"
            # source が URL だと一覧に URL がそのまま出るため、チャンク ID を入れて表示名は name で指定する
            meta = {"source": r.get("segment_id") or label}
            source = {}
            if self.valves.DIFY_DATASET_API_KEY:
                try:
                    # metadata に file_id があると、Open WebUI は引用クリック時に右パネルでファイルをプレビューする。
                    # 表示方法は表示名（name）末尾の拡張子で決まるため、ページ番号は名前の先頭に付ける
                    file_id, page = await self._source_file(r, user_id)
                    meta["file_id"] = file_id
                    source = {"id": file_id, "type": "file"}
                    if page is not None:
                        meta["page"] = page  # 0 始まり
                        label = f"p.{page + 1} ｜ {label}"
                except Exception as e:  # ファイルが用意できなくても引用自体は出す
                    print(f"[dify pipe] citation file failed: {e}")
            meta["name"] = label
            await emit({
                "type": "source",
                "data": {
                    "source": {**source, "name": label},
                    "document": [r.get("content", "")],
                    "metadata": [meta],
                    "distances": [r.get("score") or 0],
                },
            })

    async def _source_file(self, r: dict, user_id: str):
        """引用元の文書（Dify にアップロードされた元ファイル）を Open WebUI のファイルとして用意し、
        (file_id, 引用箇所のページ番号 0 始まり / None) を返す。ページ番号は PDF のときだけ求める。"""
        from open_webui.models.files import FileForm, Files
        from open_webui.storage.provider import Storage

        name = r.get("document_name") or "document"
        is_pdf = name.lower().endswith(".pdf")
        file_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"dify-original:{user_id}:{r['document_id']}"))
        existing = await Files.get_file_by_id(file_id)
        if existing:
            if not is_pdf:
                return file_id, None
            data = await asyncio.to_thread(_read_bytes, Storage.get_file(existing.path))
        else:
            base = self.valves.DIFY_BASE_URL.rstrip("/")
            h = {"Authorization": f"Bearer {self.valves.DIFY_DATASET_API_KEY}"}
            doc_path = f"{base}/datasets/{r['dataset_id']}/documents/{r['document_id']}"
            async with httpx.AsyncClient(timeout=60) as client:
                dl = (await client.get(f"{doc_path}/download", headers=h)).raise_for_status().json()["url"]
                if dl.startswith("/"):
                    dl = base.rsplit("/v1", 1)[0] + dl
                data = (await client.get(dl)).raise_for_status().content
            if name.rsplit(".", 1)[-1].lower() in TEXT_EXTS:
                data = _to_utf8(data)  # Open WebUI のプレビューは UTF-8 でしか読めないため
            _, path = await asyncio.to_thread(
                Storage.upload_file, io.BytesIO(data), f"{file_id}_{name}", {"OpenWebUI-File-Id": file_id, "OpenWebUI-User-Id": user_id}
            )
            await Files.insert_new_file(
                user_id,
                FileForm(
                    id=file_id,
                    filename=name,
                    path=path,
                    meta={"name": name, "content_type": mimetypes.guess_type(name)[0], "size": len(data), "source": "dify"},
                ),
            )
        page = None
        if is_pdf:
            try:
                page = await asyncio.to_thread(_find_page, data, r.get("content", ""))
            except Exception as e:  # ページが分からなくても、ファイルは開けるようにする（1 ページ目から表示）
                print(f"[dify pipe] page lookup failed: {e}")
        return file_id, page


def _last_user_text(messages: list) -> str:
    for m in reversed(messages):
        if m.get("role") == "user":
            content = m.get("content", "")
            if isinstance(content, list):
                return "\n".join(p.get("text", "") for p in content if p.get("type") == "text")
            return content
    return ""


# ---------- 元ファイルの準備 ----------

TEXT_EXTS = {"txt", "md", "markdown", "mdx", "csv", "tsv", "html", "htm", "json", "jsonl", "xml", "yaml", "yml", "log"}


def _to_utf8(data: bytes) -> bytes:
    """テキストファイルを UTF-8 に変換する（Shift_JIS などで保存された日本語ファイル向け）。"""
    for enc in ("utf-8", "cp932", "euc_jp"):
        try:
            return data.decode(enc).encode("utf-8")
        except UnicodeDecodeError:
            pass
    try:
        from charset_normalizer import from_bytes  # Open WebUI が依存する requests に含まれる
    except ImportError:
        return data
    best = from_bytes(data).best()
    return str(best).encode("utf-8") if best else data


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def _norm(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", s).lower() if not c.isspace())


def _find_page(pdf: bytes, chunk: str, max_pages: int = 300) -> int | None:
    """PDF の本文からチャンクの位置を探し、そのページ番号（0 始まり）を返す。見つからなければ None。
    pypdf は Open WebUI 本体の依存ライブラリなので、追加のインストールは不要。"""
    from pypdf import PdfReader

    target = _norm(chunk)
    if not target:
        return None
    pages = PdfReader(io.BytesIO(pdf)).pages
    text, page_of = [], []
    for p in range(min(len(pages), max_pages)):
        t = _norm(pages[p].extract_text() or "")
        text.append(t)
        page_of.extend([p] * len(t))
    stream = "".join(text)
    pos = stream.find(target)
    # 完全一致しない場合（抽出時の差異など）は、チャンクの一部（12 文字ずつ）で探す
    off = 0
    while pos < 0 and off + 12 <= len(target):
        pos = stream.find(target[off:off + 12])
        off += 6
    return page_of[pos] if pos >= 0 else None