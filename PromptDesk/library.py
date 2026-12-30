"""掃描資料夾裡的 .md / .txt，判斷用途，並記住使用者的分類與組合。

下載來的檔案只讀不寫，唯一會寫進資料夾的是使用者按下儲存的譯文。
使用者的分類全部存在 data/library.json。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path

import database

EXTENSIONS = {".md", ".txt"}
SKIP_DIRS = {"node_modules", "__pycache__", "venv"}
MAX_BYTES = 5_000_000
DATA_BYTES = 40_000_000  # .json 案例清單的上限
BIG_FILE = 8_000  # 超過這個 token 數，又不屬於任何技能，就當成資料庫
BIG_FOLDER = 50_000  # 沒有技能、總量又超過這個數的資料夾，子資料夾裡的檔案都當成資料庫
TYPES = ("skill", "ref", "database", "hidden")

SKILL_NAME = re.compile(r"^skill(\.[\w-]+)?\.md$", re.I)
SINGLE_SKILL = re.compile(r"[_-]skill\.md$", re.I)  # 單獨一份的技能，不帶走同資料夾的其他檔案
HIDDEN_NAME = re.compile(
    r"^(.*更新歷程|readme|licen[cs]e|changelog|contributing|code_of_conduct|security|"
    r"third_party_notices|notice|robots|llms)(\..*)?$",
    re.I,
)
VARIANT = re.compile(r"^(?P<stem>.+)\.(?P<lang>cn|en|ja|ko|zh|zh-cn|zh-tw|zh-hant|zh-hans)$", re.I)
TRANSLATED = "_中文"  # 譯文的檔名結尾
BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]|[. ]$|^(con|prn|aux|nul|com\d|lpt\d)(\.|$)', re.I)

DEFAULT_SETTINGS = {
    "model": "",
    "num_ctx": 16384,
    "reserve": 2500,
    "think": False,
    "keep_turns": 2,
    # 看圖用的模型。空白表示第一次附圖前自動挑一個
    "vision_model": "",
    "vision_ctx": 12288,
    "handoff": True,  # 看完圖後，接著由 model 寫
}


CJK = re.compile(r"[\u3000-\u30ff\u3400-\u9fff\uff00-\uffef]+")


def count_cjk(text: str) -> int:
    return len(text) - len(CJK.sub("", text))


def estimate_tokens(text: str) -> int:
    """粗估 token 數。實際值由 Ollama 回報後再校正。"""
    cjk = count_cjk(text)
    return round(cjk * 0.75 + (len(text) - cjk) / 4)


def front_matter(text: str) -> dict:
    """只取 name 和 description，支援單行與 | > 區塊寫法。"""
    m = re.match(r"\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(\r?\n|$)", text, re.S)
    out: dict[str, str] = {}
    if not m:
        return out
    lines = m.group(1).splitlines()
    for i, line in enumerate(lines):
        found = re.match(r"^(name|description):[ \t]*(.*)$", line)
        if not found:
            continue
        key, value = found.group(1), found.group(2).strip()
        if value in ("", "|", ">", "|-", ">-", "|+", ">+"):
            block = []
            for extra in lines[i + 1 :]:
                if extra.strip() and not extra[0].isspace():
                    break
                block.append(extra.strip())
            value = " ".join(b for b in block if b)
        elif len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[key] = value
    return out


def move_over(source, target: Path) -> None:
    """防毒或索引程式偶爾會鎖住檔案一瞬間，等一下再試，免得弄丟剛寫好的內容。"""
    for wait in (0.02, 0.05, 0.1, 0.2, 0.4, 0.8):
        try:
            return os.replace(source, target)
        except PermissionError:
            time.sleep(wait)
    os.replace(source, target)


def write_text(path: Path, text: str) -> None:
    """先寫暫存檔再換上去，避免中途斷電留下半份檔案。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        move_over(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_json(path: Path, data) -> None:
    write_text(path, json.dumps(data, ensure_ascii=False, indent=2))


class NameTaken(ValueError):
    code = "exists"


class Library:
    def __init__(self, root: Path, data_dir: Path, skip: tuple[str, ...] = ()):
        self.root = root.resolve()
        self.path = data_dir / "library.json"
        self.skip = {s.lower() for s in skip}
        self.lock = threading.RLock()
        self.items: dict[str, dict] = {}
        self._cache: dict[str, tuple] = {}
        self._parsed: dict[str, tuple] = {}  # 檔案 -> (版本, 條目)
        self.index = database.Index()
        saved = {}
        if self.path.exists():
            # 壞掉就讓它報錯，不要默默用空白設定蓋掉使用者的分類
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.overrides: dict[str, dict] = saved.get("items", {})
        self.sets: list[dict] = saved.get("sets", [])
        self.settings = {**DEFAULT_SETTINGS, **saved.get("settings", {})}
        self.calibration: dict[str, float] = saved.get("calibration", {})
        self.scan()

    def save(self) -> None:
        with self.lock:
            write_json(
                self.path,
                {
                    "items": self.overrides,
                    "sets": self.sets,
                    "settings": self.settings,
                    "calibration": self.calibration,
                },
            )

    # ------------------------------------------------------------ 掃描
    def _files(self):
        for folder, dirs, files in os.walk(self.root):
            at_root = Path(folder) == self.root
            dirs[:] = sorted(
                d
                for d in dirs
                if not d.startswith(".")
                and d not in SKIP_DIRS
                and not (at_root and d.lower() in self.skip)
            )
            for name in sorted(files):
                p = Path(folder, name)
                if p.suffix.lower() in EXTENSIONS | {".json"} and not p.is_symlink():
                    yield p

    def _describe(self, path: Path) -> dict | None:
        try:
            stat = path.stat()
            data = path.suffix.lower() == ".json"
            if stat.st_size > (DATA_BYTES if data else MAX_BYTES):
                return None
            key, stamp = str(path), (stat.st_mtime_ns, stat.st_size)
            if key in self._cache and self._cache[key][0] == stamp:
                return self._cache[key][1]
            if data:  # 只收案例清單，其他設定檔不顯示
                entries = self._entries(path.relative_to(self.root).as_posix())
                info = {
                    "tokens": sum(e.tokens for e in entries), "name": "", "heading": "", "chinese": False,
                    "description": f"{len(entries)} 則提示詞", "count": len(entries),
                } if entries else None
                self._cache[key] = (stamp, info)
                return info
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        meta = front_matter(text)
        heading = re.search(r"^#\s+(.+?)\s*$", text, re.M)
        info = {
            "tokens": estimate_tokens(text),
            "name": meta.get("name", ""),
            "description": meta.get("description", "")[:600],
            "heading": heading.group(1)[:80] if heading else "",
            "chinese": count_cjk(text[:4000]) > len(text[:4000]) * 0.15,
        }
        self._cache[key] = (stamp, info)
        return info

    def scan(self) -> None:
        found = []
        for p in self._files():
            info = self._describe(p)
            if info:
                found.append((p.relative_to(self.root), info))
        skill_dirs = {rel.parent for rel, _ in found if SKILL_NAME.match(rel.name)}

        def owner(rel: Path):
            return next((d for d in rel.parents if d in skill_dirs and d != Path(".")), None)

        totals: dict[str, int] = {}
        with_skill = {d.parts[0] for d in skill_dirs if d.parts}
        for rel, info in found:
            top = rel.parts[0] if len(rel.parts) > 1 else ""
            totals[top] = totals.get(top, 0) + info["tokens"]

        names = {rel.as_posix().lower() for rel, _ in found}

        def common(rel: Path) -> tuple[str, str]:
            """同一份文件各語言版本共用的檔名，以及這一份的語言標記。"""
            stem, lang = rel.stem, ""
            if stem.endswith(TRANSLATED):
                # 很多檔案本來就叫「某某_中文」，找得到原文才算是譯文
                original = stem.removesuffix(TRANSLATED)
                if original and (rel.parent / (original + rel.suffix)).as_posix().lower() in names:
                    stem, lang = original, "繁中"
            variant = VARIANT.match(stem)
            if variant:
                stem, lang = variant.group("stem"), lang or variant.group("lang").lower()
            return stem + rel.suffix, lang

        items: dict[str, dict] = {}
        groups: dict[str, list[str]] = {}
        for rel, info in found:
            top = rel.parts[0] if len(rel.parts) > 1 else ""
            home = owner(rel)
            name, lang = common(rel)
            data = rel.suffix.lower() == ".json"
            if data:
                auto = "database"
            elif SKILL_NAME.match(name) or SINGLE_SKILL.search(name):
                auto = "skill"
            elif HIDDEN_NAME.match(name):
                auto = "hidden"
            elif home is not None:
                auto = "ref"
            elif info["tokens"] > BIG_FILE or (
                # 直接放在第一層的小檔案多半是指引，不是大量範例
                len(rel.parts) > 2 and top not in with_skill and totals[top] > BIG_FOLDER
            ):
                auto = "database"
            else:
                auto = "ref"
            ident = rel.as_posix()
            group = (rel.parent / name).as_posix().lower()
            custom = self.overrides.get(ident, {})
            kind = custom.get("type") if custom.get("type") in (("database", "hidden") if data else TYPES) else auto
            title = info["name"] if auto == "skill" and info["name"] else rel.stem
            items[ident] = {
                "id": ident,
                "folder": top,
                "title": title,
                "heading": info["heading"],
                "description": info["description"],
                "tokens": info["tokens"],
                "type": kind,
                "auto_type": auto,
                "tags": custom.get("tags", []),
                "skill_dir": home.as_posix() if home is not None else "",
                "group": group,
                "lang": (
                    "中文"
                    if lang.startswith(("cn", "zh")) or (not lang and info["chinese"])
                    else lang.upper() or "EN"
                ),
                "count": info.get("count"),  # 只有 .json 案例清單才有
                # 太大的檔案整份送出沒有意義，要用搜尋挑出其中幾則
                "pickable": not data and (kind in ("skill", "ref") or info["tokens"] <= BIG_FILE),
            }
            groups.setdefault(group, []).append(ident)
        for members in groups.values():
            for ident in members:
                items[ident]["variants"] = members if len(members) > 1 else []
        with self.lock:
            self.items = items

    def locate(self, ident: str) -> Path:
        """只接受掃描到的檔案。資料庫條目回傳它所在的檔案。"""
        file = ident.partition(database.MARK)[0]
        if file not in self.items:
            raise KeyError(f"找不到檔案：{ident}")
        path = (self.root / file).resolve()
        if not path.is_relative_to(self.root):
            raise KeyError(f"不在資料夾內：{ident}")
        return path

    def read(self, ident: str) -> str:
        """每次都重新讀檔，檔案更新後下一句話就生效。"""
        try:
            path = self.locate(ident)
            if database.MARK in ident:
                return self.entry(ident).text
            if self.items[ident]["count"]:
                return "\n".join(f"{n}. {e.title}" + (f"（{e.group}）" if e.group else "") for n, e in enumerate(self._entries(ident), 1))
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            raise KeyError(f"讀不到檔案：{ident}") from e

    # ------------------------------------------------------------ 資料庫
    def _entries(self, file: str) -> list[database.Entry]:
        path = self.root / file
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        old = self._parsed.get(file)
        if old and old[0] == stamp:
            return old[1]
        entries = database.parse(file, path.read_text(encoding="utf-8", errors="replace"), estimate_tokens)
        self._parsed[file] = (stamp, entries)
        return entries

    def entry(self, ident: str) -> database.Entry:
        file = ident.partition(database.MARK)[0]
        self.locate(file)
        try:
            found = next((e for e in self._entries(file) if e.id == ident), None)
        except OSError as e:
            raise KeyError(f"讀不到檔案：{file}") from e
        if not found:
            raise KeyError(f"資料庫裡找不到這一則：{ident}")
        return found

    def search(self, query: str, more: list[dict] | None = None, scope: str = "", offset: int = 0) -> dict:
        """搜尋所有歸為資料庫的檔案。檔案有變動時會自動重新整理。"""
        sources = {}
        for ident, item in list(self.items.items()):
            if item["type"] != "database":
                continue
            try:
                stat = (self.root / ident).stat()
            except OSError:
                continue
            sources[ident] = ((stat.st_mtime_ns, stat.st_size), lambda f=ident: self._entries(f))
        self.index.update(sources)
        return self.index.search(query, more, scope, max(0, offset))

    # ------------------------------------------------------------ 譯文
    def save_translation(self, ident: str, folder: str, name: str, text: str, overwrite: bool = False) -> Path:
        """另存譯文。不會動到原文；同名檔案要使用者確認過才覆蓋。"""
        source = self.locate(ident)
        ident = ident.partition(database.MARK)[0]
        suffix = source.suffix if source.suffix.lower() in EXTENSIONS else ".md"
        name = name.strip()
        if not text.strip():
            raise ValueError("譯文是空的，沒有東西可以儲存。")
        if not name or len(name) > 150 or BAD_NAME.search(name):
            raise ValueError('檔名不能空白，也不能有 < > : " / \\ | ? * 或以句點結尾。')
        if Path(name).suffix.lower() not in EXTENSIONS:
            name += suffix
        # folder 是完整路徑時會直接取代 root，所以要再檢查一次範圍
        target = (self.root / folder.strip() / name if folder.strip() else source.with_name(name)).resolve()
        if not target.is_relative_to(self.root):
            raise ValueError(f"只能存在這個資料夾裡面：{self.root}")
        rel = target.relative_to(self.root)
        folders = rel.parts[:-1]
        if any(p.startswith(".") or p in SKIP_DIRS for p in folders) or (folders and folders[0].lower() in self.skip):
            raise ValueError("程式不會掃描這個資料夾，存進去會看不到。請換一個。")
        if os.path.normcase(target) == os.path.normcase(source):
            raise ValueError("這是原文的檔名，請換一個，以免蓋掉原文。")
        with self.lock:
            if target.exists() and not overwrite:
                raise NameTaken(f"已經有同名的檔案：{rel}")
            try:
                write_text(target, text if text.endswith("\n") else text + "\n")
            except OSError as e:
                raise ValueError(f"存不進去：{e.strerror or e}") from e
            before, saved = self.items[ident], rel.as_posix()
            fresh = saved not in self.items
            self.scan()
            if fresh and saved in self.items:  # 新的譯文沿用原文的種類和標籤
                self.classify([saved], before["type"], before["tags"])
        return target

    # ------------------------------------------------------------ 使用者設定
    def classify(self, idents: list[str], kind: str | None, tags: list[str] | None) -> None:
        if kind is not None and kind not in TYPES:
            raise ValueError("沒有這種分類。")
        with self.lock:
            for ident in idents:
                if ident not in self.items:
                    raise ValueError(f"找不到檔案：{ident}")
            for ident in idents:
                entry = dict(self.overrides.get(ident, {}))
                if kind is not None:
                    entry["type"] = kind
                    if kind == self.items[ident]["auto_type"]:
                        entry.pop("type")
                if tags is not None:
                    clean = list(dict.fromkeys(t.strip()[:20] for t in tags if t.strip()))
                    entry["tags"] = clean
                    if not clean:
                        entry.pop("tags")
                if entry:
                    self.overrides[ident] = entry
                else:
                    self.overrides.pop(ident, None)
            self.save()
            self.scan()

    def save_set(self, name: str, main: str | None, refs: list[str]) -> None:
        name = name.strip()[:40]
        if not name:
            raise ValueError("請替組合取名。")
        if not main and not refs:
            raise ValueError("請先選主技能或參考文件，再存成組合。")
        entry = {"name": name, "main": main, "refs": refs}
        with self.lock:
            for i, old in enumerate(self.sets):
                if old["name"] == name:
                    self.sets[i] = entry
                    break
            else:
                self.sets.append(entry)
            self.save()

    def delete_set(self, name: str) -> None:
        with self.lock:
            self.sets = [s for s in self.sets if s["name"] != name]
            self.save()

    def update_settings(self, changes: dict) -> None:
        clean = {}
        for key in ("model", "vision_model"):
            if key in changes:
                clean[key] = str(changes[key])
        for key in ("think", "handoff"):
            if key in changes:
                clean[key] = bool(changes[key])
        for key, lo, hi in (("num_ctx", 2048, 262144), ("vision_ctx", 8192, 262144), ("reserve", 500, 32000), ("keep_turns", 0, 10)):
            if key in changes:
                clean[key] = max(lo, min(hi, int(changes[key])))
        with self.lock:
            merged = {**self.settings, **clean}
            if merged["reserve"] >= merged["num_ctx"]:
                raise ValueError("回覆預留必須小於 context 長度。")
            self.settings = merged
            self.save()

    def ratio(self, model: str) -> float:
        return self.calibration.get(model, 1.0)

    def calibrate(self, model: str, estimated: int, actual: int) -> None:
        """用 Ollama 回報的實際數字校正估計。離譜的數字不採用。"""
        if estimated < 300 or not actual:
            return
        ratio = actual / estimated
        if 0.6 <= ratio <= 1.7:
            with self.lock:
                self.calibration[model] = round(ratio, 3)
                self.save()
