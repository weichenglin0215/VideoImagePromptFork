"""附圖：瀏覽器已經縮小並轉成 JPEG，這裡只負責檢查、存檔、取回。"""
from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
from pathlib import Path

from library import move_over

IMAGE_ID = re.compile(r"^[0-9a-f]{24}$")
MAX_IMAGES = 4


def jpeg_size(raw: bytes) -> tuple[int, int]:
    """讀出 JPEG 的寬高；不是 JPEG 就報錯。"""
    if raw[:3] == b"\xff\xd8\xff":
        at = 2
        while at + 9 <= len(raw) and raw[at] == 0xFF:
            mark = raw[at + 1]
            if mark == 0xFF:  # 填充位元組
                at += 1
                continue
            if 0xC0 <= mark <= 0xCF and mark not in (0xC4, 0xC8, 0xCC):
                height, width = (int.from_bytes(raw[at + n : at + n + 2], "big") for n in (5, 7))
                if width and height:
                    return width, height
                break
            at += 2 + int.from_bytes(raw[at + 2 : at + 4], "big")
    raise ValueError("圖片格式不正確。")


def image_tokens(width: int, height: int) -> int:
    """Qwen3-VL 每 32×32 像素約 1 token；其他模型通常更少，所以這是偏多的估計。
    太小的圖 Ollama 會先放大，實測 160×96 也要 1,052 token，所以有下限。"""
    return max(1050, round(width * height / 1024)) + 4


class Images:
    def __init__(self, folder: Path):
        self.folder = folder
        self.held: dict[str, bytes] = {}  # 影片截圖，送出後才存檔

    def _path(self, ident: str) -> Path:
        if not IMAGE_ID.match(str(ident)):
            raise ValueError("圖片編號不正確。")
        return self.folder / f"{ident}.jpg"

    def save(self, data: str) -> dict:
        try:
            raw = base64.b64decode(data, validate=True)
        except (binascii.Error, TypeError, ValueError) as e:
            raise ValueError("圖片格式不正確。") from e
        return self._store(raw)

    def _store(self, raw: bytes) -> dict:
        width, height = jpeg_size(raw)
        # 用內容當檔名，同一張圖只存一份
        ident = hashlib.sha256(raw).hexdigest()[:24]
        path = self._path(ident)
        if not path.exists():
            self.folder.mkdir(parents=True, exist_ok=True)
            part = path.with_suffix(f".{os.getpid()}.part")
            part.write_bytes(raw)
            move_over(part, path)
        return {"id": ident, "w": width, "h": height}

    def hold(self, raw: bytes) -> dict:
        """先放在記憶體。"""
        width, height = jpeg_size(raw)
        ident = hashlib.sha256(raw).hexdigest()[:24]
        self.held[ident] = raw
        return {"id": ident, "w": width, "h": height}

    def keep(self, idents) -> None:
        """把放在記憶體的圖存起來。"""
        for ident in idents:
            raw = self.held.get(ident)
            if raw:
                self._store(raw)
                self.held.pop(ident, None)

    def size(self, ident: str) -> dict:
        width, height = jpeg_size(self.read(ident))
        return {"id": ident, "w": width, "h": height}

    def read(self, ident: str) -> bytes:
        path = self._path(ident)
        raw = self.held.get(ident)
        if raw:
            return raw
        if not path.exists():
            raise ValueError("找不到這張圖片，請重新附上。")
        return path.read_bytes()

    def pick(self, idents) -> list[dict]:
        """把編號換成 {id, w, h}，順便確認檔案都在。"""
        if not isinstance(idents, list) or len(idents) > MAX_IMAGES:
            raise ValueError(f"一次最多附 {MAX_IMAGES} 張圖片。")
        return [self.size(ident) for ident in idents]

    def encoded(self, picked: list[dict]) -> list[str]:
        return [base64.b64encode(self.read(p["id"])).decode() for p in picked]
