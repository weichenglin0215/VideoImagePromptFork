"""匯出與匯入對話。

一個對話匯出成一個 .zip：
  對話.md            給人看的版本
  conversation.json  匯入時讀的完整紀錄
  images/ docs/      圖片、影片截圖、附件

匯入的檔案可能是別人給的，所以只取認得的欄位，內容重新檢查、重新編號，不把壓縮檔直接解開。
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import re
import time
import zipfile
import zlib

from desk import DeskError
from docs import DOC_ID, MAX_CHARS
from images import IMAGE_ID, jpeg_size
from library import BAD_NAME

FORMAT, VERSION = "PromptDesk conversation", 1
RECORD, READABLE = "conversation.json", "對話.md"
MAX_FILE = 1 << 30
MAX_RECORD, MAX_IMAGE, MAX_DOC = 50_000_000, 20_000_000, MAX_CHARS * 4 + 16
MAX_MESSAGES = 10_000
WRONG = "這不是 PromptDesk 匯出的對話檔，或檔案已經損壞。請選「匯出對話」產生的 .zip。"
BROKEN = (KeyError, ValueError, zipfile.BadZipFile, zlib.error, EOFError)


# ---------------------------------------------------------------- 匯出
def used(conv: dict) -> tuple[list[str], list[str]]:
    """這個對話用到的圖片和附件編號。"""
    images, files = [], [d["id"] for d in conv.get("docs", [])]
    for m in conv["messages"]:
        images += [p["id"] for p in m.get("images", [])]
        images += [f["id"] for s in m.get("video", {}).get("shots", []) for f in s["frames"]]
        files += [d["id"] for key in ("docs", "replaced") for d in m.get(key, [])]
    return list(dict.fromkeys(images)), list(dict.fromkeys(files))


def file_name(title: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", title).strip(" .")[:40].strip(" .")
    return f"PromptDesk_{'對話' if not name or BAD_NAME.search(name) else name}_{time.strftime('%Y%m%d-%H%M')}.zip"


def readable(conv: dict, images: set, files: set) -> str:
    """給人看的版本。不含模型的思考過程。"""
    def linked(docs):
        return "、".join(f"[{d['name']}](docs/{d['id']}.txt)" if d["id"] in files else d["name"] for d in docs)

    def picture(label, ident):
        return f"![{label}](images/{ident}.jpg)" if ident in images else f"（{label}：檔案已經不在）"

    chosen = conv["selection"]
    head = [f"- 匯出時間：{time.strftime('%Y-%m-%d %H:%M')}"]
    if chosen["main"]:
        head.append(f"- 主技能：{chosen['main']}")
    if chosen["refs"]:
        head.append(f"- 參考：{'、'.join(chosen['refs'])}")
    if conv.get("docs"):
        head.append(f"- 附件：{linked(conv['docs'])}")
    out = [f"# {conv['title']}", "\n".join(head)]
    if conv["card"].strip():
        out += ["## 交接卡", conv["card"].strip()]
    for n, m in enumerate(conv["messages"]):
        if m["role"] == "user":
            out += [f"---\n\n## 第 {n // 2 + 1} 輪", "**使用者**"]
            if m.get("once"):
                out.append(f"只用在這一句的檔案：{'、'.join(m['once'])}")
            if m.get("docs"):
                out.append(f"附上文件：{linked(m['docs'])}")
            out += [picture(f"圖{i}", p["id"]) for i, p in enumerate(m.get("images", []), 1)]
            if m.get("video"):
                out.append(f"附上影片：{m['video']['name']}（{m['video']['length']:.1f} 秒）")
                for s in m["video"]["shots"]:
                    f = s["frames"][s.get("key", len(s["frames"]) // 2)]
                    out.append(picture(f"{s['label']}，{f['t']:.1f} 秒", f["id"]))
            out.append(m["text"])
            if m.get("vision"):
                out += [f"**{'影片' if m.get('video') else '圖片'}分析**（{m['vision']['model']}）", m["vision"]["text"]]
        else:
            out += [f"**助手**（{m.get('model', '')}）", m["text"]]
    return "\n\n".join(x for x in out if x.strip()) + "\n"


def pack(desk, cid: str) -> tuple[str, bytes]:
    conv = desk.load(cid)
    if not conv["messages"] and not conv["card"].strip():
        raise ValueError("這個對話還沒有內容，不用匯出。")
    found, box = {"images": set(), "docs": set()}, io.BytesIO()
    with zipfile.ZipFile(box, "w", zipfile.ZIP_DEFLATED) as z:
        for folder, tail, idents, read in zip(("images", "docs"), (".jpg", ".txt"), used(conv), (desk.images.read, desk.docs.read)):
            for ident in idents:
                try:
                    raw = read(ident)
                except (ValueError, OSError):
                    continue  # 檔案被使用者刪掉了，其餘照樣匯出
                # JPEG 已經壓縮過，再壓只是浪費時間
                z.writestr(f"{folder}/{ident}{tail}", raw, zipfile.ZIP_STORED if tail == ".jpg" else None)
                found[folder].add(ident)
        z.writestr(READABLE, readable(conv, found["images"], found["docs"]))
        z.writestr(RECORD, json.dumps({"format": FORMAT, "version": VERSION, "conversation": conv}, ensure_ascii=False, indent=1))
    return file_name(conv["title"]), box.getvalue()


# ---------------------------------------------------------------- 匯入
def words(value, limit: int = 2_000_000) -> str:
    if not isinstance(value, str):
        raise ValueError(WRONG)
    return value[:limit].encode("utf-8", "replace").decode()


def number(value, most: float = 1e9) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(WRONG)
    return min(max(value, 0), most)


def rows(value) -> list:
    if not isinstance(value, list):
        raise ValueError(WRONG)
    return value


class Reader:
    """逐欄檢查紀錄。圖片和附件先檢查、記下來，全部沒問題才存檔。"""

    def __init__(self, z: zipfile.ZipFile, desk):
        self.z, self.desk = z, desk
        # 解壓縮後又重新壓縮的檔案，外面常會多一層資料夾
        self.base = next((n[: -len(RECORD)] for n in z.namelist() if n.split("/")[-1] == RECORD), "")
        self.left = 2 * MAX_FILE  # 解開後的總量上限，防止壓縮炸彈
        self.pictures: dict[str, dict | None] = {}
        self.papers: dict[str, dict | None] = {}

    def member(self, name: str, limit: int) -> bytes:
        with self.z.open(self.base + name) as f:
            raw = f.read(limit + 1)  # 不相信檔頭寫的大小
        self.left -= len(raw)
        if self.left < 0:
            raise DeskError("檔案解開後太大，無法匯入。")
        if len(raw) > limit:
            raise ValueError("檔案裡的內容太大，無法匯入。")
        return raw

    def picture(self, ident) -> dict | None:
        """回傳 {id, w, h}；圖不在或壞掉就是 None。"""
        if not isinstance(ident, str) or not IMAGE_ID.match(ident):
            raise ValueError(WRONG)
        if ident not in self.pictures:
            try:
                raw = self.member(f"images/{ident}.jpg", MAX_IMAGE)
                w, h = jpeg_size(raw)
                self.pictures[ident] = {"id": hashlib.sha256(raw).hexdigest()[:24], "w": w, "h": h}
            except BROKEN:
                self.pictures[ident] = None
        return self.pictures[ident]

    def paper(self, raw: dict) -> dict | None:
        ident = raw["id"]
        if not isinstance(ident, str) or not DOC_ID.match(ident):
            raise ValueError(WRONG)
        if ident not in self.papers:
            try:
                text = self.member(f"docs/{ident}.txt", MAX_DOC).decode("utf-8")
                self.papers[ident] = self.desk.docs.pick([{"name": "附件", "text": text}])[0]
            except BROKEN:
                self.papers[ident] = None
        kept = self.papers[ident]
        return kept and {"id": kept["id"], "name": self.desk.docs._name(words(raw["name"]))}

    def papers_of(self, raw) -> list[dict]:
        return [d for d in map(self.paper, rows(raw)) if d]

    def reply(self, m: dict) -> dict:
        out = {"text": words(m["text"]), "model": words(m.get("model", ""), 200)}
        if m.get("thinking"):
            out["thinking"] = words(m["thinking"])
        out.update({k: int(number(m[k])) for k in ("prompt_tokens", "answer_tokens") if k in m})
        out.update({k: m[k] is True for k in ("cut", "stopped") if k in m})
        return out

    def video(self, raw: dict) -> dict | None:
        shots = []
        for s in rows(raw["shots"]):
            frames, wanted = [], rows(s["frames"])
            best = int(number(s["key"])) if "key" in s else len(wanted) // 2
            key = None
            for n, f in enumerate(wanted):
                pic = self.picture(f["id"])
                if pic:
                    key = len(frames) if n == best else key
                    frames.append({**pic, "t": number(f["t"])})
            if frames:
                shot = {"label": words(s["label"], 40), "start": number(s["start"]), "end": number(s["end"]), "move": words(s.get("move", ""), 120), "frames": frames}
                if "text" in s:
                    shot.update(text=words(s["text"]), key=len(frames) // 2 if key is None else key)
                shots.append(shot)
        if not shots:
            return None  # 文字說明另外存在分析裡，不會跟著不見
        out = {"name": words(raw["name"], 120), "length": number(raw["length"]), "shots": shots}
        return {**out, "model": words(raw["model"], 200)} if "model" in raw else out

    def question(self, m: dict) -> dict:
        out = {"role": "user", "text": words(m["text"])}
        more = {
            "once": [words(x, 1000) for x in rows(m.get("once", []))],
            "images": [p for p in (self.picture(x["id"]) for x in rows(m.get("images", []))) if p],
            "video": self.video(m["video"]) if m.get("video") else None,
            "vision": self.reply(m["vision"]) if m.get("vision") else None,
            "docs": self.papers_of(m.get("docs", [])),
            "replaced": self.papers_of(m.get("replaced", [])),
        }
        return {**out, **{k: v for k, v in more.items() if v}}

    def conversation(self, raw: dict) -> dict:
        messages = rows(raw["messages"])
        # 介面和「收回」都假設一問一答
        if len(messages) > MAX_MESSAGES or len(messages) % 2 or any(m["role"] != ("assistant" if n % 2 else "user") for n, m in enumerate(messages)):
            raise ValueError(WRONG)
        chosen = raw["selection"]
        return {
            "title": re.sub(r"\s+", " ", words(raw["title"])).strip()[:60] or "匯入的對話",
            "selection": self.desk._selection({"main": words(chosen["main"], 1000) if chosen.get("main") else None, "refs": [words(x, 1000) for x in rows(chosen.get("refs", []))]}),
            "card": words(raw.get("card", "")),
            "card_upto": min(int(number(raw.get("card_upto", 0))), len(messages)),
            "docs": self.papers_of(raw.get("docs", [])),
            "messages": [{"role": "assistant", **({"looked": True} if m.get("looked") is True else {}), **self.reply(m)} if n % 2 else self.question(m) for n, m in enumerate(messages)],
        }

    def store(self) -> None:
        for ident, pic in self.pictures.items():
            if pic:
                self.desk.images._store(self.member(f"images/{ident}.jpg", MAX_IMAGE))
        for paper in self.papers.values():
            if paper:
                paper["tokens"] = self.desk.docs.save(paper)["tokens"]


def unpack(desk, file) -> dict:
    """匯入成新的對話，不會動到原有的。回傳 {conv, images, docs, missing}，後三項是沒能帶進來的東西。"""
    try:
        with zipfile.ZipFile(file) as z:
            reader = Reader(z, desk)
            record = json.loads(reader.member(RECORD, MAX_RECORD))
            if record["format"] != FORMAT:
                raise ValueError(WRONG)
            if number(record["version"]) > VERSION:
                raise ValueError("這個檔案是較新版的 PromptDesk 匯出的，請先更新程式。")
            conv = reader.conversation(record["conversation"])
            reader.store()
    except (zipfile.BadZipFile, zlib.error, KeyError, TypeError, AttributeError, UnicodeDecodeError, json.JSONDecodeError, RecursionError, NotImplementedError, RuntimeError, EOFError) as e:
        raise ValueError(WRONG) from e
    tokens = {p["id"]: p["tokens"] for p in reader.papers.values() if p}
    for docs in (conv["docs"], *(m[k] for m in conv["messages"] for k in ("docs", "replaced") if k in m)):
        for d in docs:
            d["tokens"] = tokens[d["id"]]
    saved = desk.adopt(conv)
    missing: list[str] = []
    chosen = conv["selection"]
    desk._usable([x for x in (chosen["main"], *chosen["refs"]) if x], missing)
    return {"conv": saved, "images": sum(p is None for p in reader.pictures.values()), "docs": sum(p is None for p in reader.papers.values()), "missing": missing}
