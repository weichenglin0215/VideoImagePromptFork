"""附件：使用者附上的文字檔。瀏覽器負責讀檔與辨認編碼，這裡只處理純文字。"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from library import estimate_tokens, write_text

DOC_ID = re.compile(r"^[0-9a-f]{24}$")
MAX_DOCS = 5  # 一次最多附幾份
MAX_CHARS = 300_000  # 再長也放不進 context


class Docs:
    def __init__(self, folder: Path):
        self.folder = folder

    def _path(self, ident: str) -> Path:
        if not DOC_ID.match(str(ident)):
            raise ValueError("附件編號不正確。")
        return self.folder / f"{ident}.txt"

    @staticmethod
    def _name(name) -> str:
        """檔名會放進送給模型的標籤裡，拿掉會弄亂標籤的字元。"""
        return re.sub(r'[<>"\x00-\x1f]+', " ", str(name)).strip()[:120] or "附件"

    @staticmethod
    def _text(name: str, text) -> str:
        text = str(text).replace("\r\n", "\n").replace("\r", "\n").strip("\ufeff\n")
        if not text.strip():
            raise ValueError(f"「{name}」是空的。")
        if len(text) > MAX_CHARS:
            raise ValueError(f"「{name}」太長，最多 {MAX_CHARS:,} 個字。請只留需要的部分。")
        return text

    def read(self, ident: str) -> str:
        path = self._path(ident)
        if not path.exists():
            raise ValueError("找不到這份附件的內容，請重新附上。")
        return path.read_text(encoding="utf-8")

    def pick(self, raw) -> list[dict]:
        """每份是 {name, text}（還沒送出）或 {name, id}（已經存過），統一成 {id, name, text}。"""
        if not isinstance(raw, list) or len(raw) > MAX_DOCS:
            raise ValueError(f"一次最多附 {MAX_DOCS} 份文件。")
        out: dict[str, dict] = {}
        for d in raw:
            name = self._name(d["name"])
            if "text" in d:
                text = self._text(name, d["text"])
                # 用內容當編號，同一份文件只存一次
                ident = hashlib.sha256(text.encode()).hexdigest()[:24]
            else:
                ident, text = str(d["id"]), self.read(d["id"])
            out.setdefault(ident, {"id": ident, "name": name, "text": text})
        return list(out.values())

    def save(self, doc: dict) -> dict:
        path = self._path(doc["id"])
        if not path.exists():
            write_text(path, doc["text"])
        return {"id": doc["id"], "name": doc["name"], "tokens": estimate_tokens(doc["text"])}


def block(name: str, text: str) -> str:
    return f'<file role="附件" path="{name}">\n{text.strip()}\n</file>'


def merge(kept: list[dict], new: list[dict]) -> list[dict]:
    """加上新附的文件。同名的當成更新版，取代舊的那份。"""
    names, ids = {d["name"] for d in new}, {d["id"] for d in new}
    return [d for d in kept if d["name"] not in names and d["id"] not in ids] + list(new)


def noted(text: str, docs: list[dict], active: dict[str, str]) -> str:
    """在訊息裡註明附了哪些文件。內容統一放在系統訊息，不會隨著對話重複。active 是目前提供的 {編號: 檔名}。"""
    live, old, gone = [], [], []
    for d in docs:
        (live if d["id"] in active else old if d["name"] in active.values() else gone).append(d["name"])
    notes = [
        f"（{label}：{'、'.join(names)}）"
        for label, names in (("附上文件", live), ("附上文件的舊版，之後已更新", old), ("曾附上文件，現在已不提供內容", gone))
        if names
    ]
    return "\n".join(x for x in (*notes, text) if x)
