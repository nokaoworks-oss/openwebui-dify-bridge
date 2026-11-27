"""
title: Dify
description: Dify のチャットアプリ（チャットボット / エージェント / チャットフロー）を Open WebUI のモデルとして呼び出し、ナレッジの引用元を右パネルのファイルプレビューで開けるようにする
version: 0.5.1
requirements: httpx, pypdfium2, charset-normalizer
"""

import asyncio
import io
import json
import mimetypes
import unicodedata
import uuid

import httpx
from pydantic import BaseModel, Field


class Pipe:
    class Valves(BaseModel):
        DIFY_BASE_URL: str = Field(default="http://localhost/v1", description="Dify API のベース URL")
        DIFY_API_KEY: str = Field(default="", description="Dify アプリの API キー（app-...）")
        DIFY_DATASET_API_KEY: str = Field(default="", description="Dify ナレッジの API キー（dataset-...）。空なら引用元ファイルを用意しない")
        MODEL_NAME: str = Field(default="Dify", description="Open WebUI のモデル一覧に表示する名前")

    def __init__(self):
        self.valves = self.Valves()
        # Open WebUI の chat_id -> Dify の conversation_id（メモリ上のみ。Open WebUI を再起動すると消える）
        self.conversations: dict[str, str] = {}

    def pipes(self):
        return [{"id": "dify", "name": self.valves.MODEL_NAME}]

    async def pipe(self, body: dict, __user__: dict = None, __chat_id__: str = None, __task__=None, __event_emitter__=None):
        if not self.valves.DIFY_API_KEY:
            yield "エラー: 関数の設定（Valves）で DIFY_API_KEY を入力してください。"
            return

        query = _last_user_text(body.get("messages", []))
        # タイトル生成などの内部タスクは、会話を引き継がない単発の呼び出しにする
        conversation_id = "" if __task__ else self.conversations.get(__chat_id__ or "", "")
        user_id = (__user__ or {}).get("id", "openwebui")
        payload = {
            "inputs": {},
            "query": query,
            "response_mode": "streaming",
            "conversation_id": conversation_id,
            "user": user_id,
        }
        headers = {"Authorization": f"Bearer {self.valves.DIFY_API_KEY}"}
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
                    if event.get("conversation_id") and __chat_id__ and not __task__:
                        self.conversations[__chat_id__] = event["conversation_id"]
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
            except Exception as e:  # pypdfium2 が無いなどでページが分からなくても、ファイルは開けるようにする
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
    from charset_normalizer import from_bytes

    best = from_bytes(data).best()
    return str(best).encode("utf-8") if best else data


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def _norm(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", s).lower() if not c.isspace())


def _find_page(pdf: bytes, chunk: str, max_pages: int = 300) -> int | None:
    """PDF の本文からチャンクの位置を探し、そのページ番号（0 始まり）を返す。見つからなければ None。"""
    import pypdfium2 as pdfium

    target = _norm(chunk)
    if not target:
        return None
    doc = pdfium.PdfDocument(pdf)
    text, page_of = [], []
    for p in range(min(len(doc), max_pages)):
        t = _norm(doc[p].get_textpage().get_text_range())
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