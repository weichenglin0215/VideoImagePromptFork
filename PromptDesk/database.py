"""資料庫搜尋：把大型提示詞庫切成一則一則，用關鍵字找出相關的。

只用文字比對，不需要模型。繁體和簡體視為相同；中英文互查由 desk.py 請模型補上關鍵字。
條目的編號是「檔案路徑::標題」，和一般檔案一樣可以當參考、用 @ 加入。
"""
from __future__ import annotations

import ctypes
import json
import math
import os
import re
import threading
from collections import Counter
from dataclasses import dataclass, field

MARK = "::"  # Windows 檔名不能有冒號，不會和路徑混淆
WHOLE = 1_500  # 這麼小的檔案整份就是一則
CHUNK = 800  # 沒有標題的長文，每段的 token 數
PAGE = 30


# ---------------------------------------------------------------- 文字正規化
def _fold_table() -> dict:
    table = {c: c + 32 for c in range(65, 91)}
    table |= {c: c - 0xFEE0 for c in range(0xFF01, 0xFF5F)}  # 全形英數
    table |= {c: c - 0xFEE0 + 32 for c in range(0xFF21, 0xFF3B)}
    table[0x3000] = 32
    if os.name == "nt":  # 用 Windows 內建的對照，把繁體對應到簡體
        chars = "".join(map(chr, range(0x3400, 0xA000)))
        out = ctypes.create_unicode_buffer(len(chars))
        if ctypes.windll.kernel32.LCMapStringEx("zh-CN", 0x02000000, chars, len(chars), out, len(chars), None, None, 0):
            table |= {ord(a): ord(b) for a, b in zip(chars, out[: len(chars)]) if a != b}
    return table


_FOLD = _fold_table()


def fold(text: str) -> str:
    """大小寫、全半形、繁簡視為相同。每個字一對一替換，位置不變。"""
    return text.translate(_FOLD)


WORDS = re.compile(r"[a-z0-9]+|[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+")
STOP = set("a an the of in on at to and or with for from by is are be as it its this that into".split())


def _stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _terms(folded: str, query: bool = False) -> list[str]:
    """英文取單字，中日韓文取相鄰兩字。索引另外收單字，讓「貓」這種一個字也找得到。"""
    out = []
    for m in WORDS.finditer(folded):
        run = m.group()
        if run[0] < "\u3000":
            out.append(_stem(run))
            continue
        if not query or len(run) == 1:
            out += run
        out += [run[i : i + 2] for i in range(len(run) - 1)]
    return out


# ---------------------------------------------------------------- 切成條目
@dataclass
class Entry:
    id: str
    title: str
    text: str  # 要送給模型的內容
    body: str = ""  # 提示詞本身，用來判斷重複
    group: str = ""
    url: str = ""
    names: list[str] = field(default_factory=list)  # 其他語言的標題
    about: str = ""  # 說明，只供搜尋
    folder: str = ""
    file: str = ""
    tokens: int = 0
    lang: str = ""


FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
LINK_ITEM = re.compile(r"^\s*[-*]\s+\[[^\]]+\]\(")
URL = re.compile(r"(?<!!)\[[^\]\[]*\]\((https?://[^)\s]+)\)")
KANA = re.compile(r"[\u3040-\u30ff]")
HAN = re.compile(r"[\u3400-\u9fff]")


def clean_title(text: str) -> str:
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)|`reconstructed`|[*`]", r"\1", text)
    text = re.sub(r"^[#\s]*(\d+[.、)]\s+)?", "", re.sub(r"\s+", " ", text)).strip()
    return text[:80].replace(MARK, ":").strip()


def _language(text: str) -> str:
    sample = text[:3000]
    if len(KANA.findall(sample)) > len(sample) * 0.05:
        return "日文"
    return "中文" if len(HAN.findall(sample)) > len(sample) * 0.15 else "EN"


def _sections(text: str):
    """產生 (標題, 上層標題, 說明文字, 提示詞)。程式碼區塊裡的 # 不算標題。"""
    path: list[tuple[int, str]] = []
    prose, blocks, fence = [], [], ""

    def finish():
        note = "\n".join(prose).strip()
        if path and (note or blocks):
            return path[-1][1], " / ".join(t for _, t in path[:-1] if len(path) < 3 or _ > 1), note, "\n\n".join(b for b in blocks if b.strip())

    for line in text.splitlines():
        mark = FENCE.match(line)
        if fence:
            if mark and line.strip() == mark.group(1) and line.strip().startswith(fence):
                fence = ""
            else:
                blocks[-1] += line + "\n"
            continue
        if mark:
            fence = mark.group(1)
            blocks.append("")
            continue
        head = HEADING.match(line)
        if head:
            done = finish()
            if done:
                yield done
            prose, blocks = [], []
            level = len(head.group(1))
            path = [p for p in path if p[0] < level] + [(level, clean_title(head.group(2)))]
        else:
            prose.append(line)
    done = finish()
    if done:
        yield done


def _prose(note: str) -> str:
    """去掉展示用的網頁標記、縮圖和徽章，只留文字說明。"""
    note = re.sub(r"<summary>.*?</summary>", "", note, flags=re.S)
    note = re.sub(r"\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)|!\[[^\]]*\]\([^)]*\)|<[^>\n]+>", "", note)
    note = re.sub(r"\[([^\]\[]*)\]\([^)\s]+\)", r"\1", note)  # 網址對模型沒有用，只留文字
    lines = [l.rstrip() for l in note.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(l for l in lines if not re.fullmatch(r"\s*(-{3,}|\*{3,})\s*", l))).strip()


def _markdown(text: str) -> list[Entry] | None:
    """依標題切開。整份都是連結的目錄頁回傳 None。"""
    out, listing = [], 0
    for title, group, note, prompt in _sections(text):
        lines = [l for l in note.splitlines() if l.strip()]
        if not prompt and sum(bool(LINK_ITEM.match(l)) for l in lines) > len(lines) * 0.7:
            listing += 1  # 只有連結，沒有內容
            continue
        link = URL.search(note)
        note = _prose(note)
        if len(prompt) + len(note) < 40:
            continue
        out.append(Entry("", title, "\n\n".join(x for x in (f"# {title}", note, prompt.strip()) if x), prompt or note, group, link.group(1) if link else ""))
    return None if listing > len(out) else out


def _lines(text: str, name: str) -> list[Entry]:
    """一行一則的清單，用檔名當分類。"""
    lines = text.splitlines()
    full = [l.strip() for l in lines if l.strip()]
    if len(full) < 10 or len(full) < len(lines) * 0.6 or sorted(map(len, full))[len(full) // 2] < 8:
        return []
    items = [re.sub(r"^[#\-*\s]*(\d+[.、)]\s*)?", "", l) for l in full]
    return [Entry("", clean_title(l)[:40], l, l, name) for l in items if l]


def _json(text: str) -> list[Entry]:
    """案例清單：一串物件，每個有 prompt 欄位。其他 JSON 一律不收。"""
    try:
        data = json.loads(text)
    except ValueError:
        return []
    lists = [data] if isinstance(data, list) else list(data.values()) if isinstance(data, dict) else []
    lists = [v for v in lists if isinstance(v, list) and all(isinstance(r, dict) for r in v)]
    rows = max(lists, key=lambda v: sum(isinstance(r.get("prompt"), str) for r in v), default=[])
    out = []
    for r in rows:
        prompt = r.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            continue  # 只有標題和影片連結，沒有提示詞

        def pick(*keys):
            return next((str(r[k]).strip() for k in keys if isinstance(r.get(k), (str, int, float)) and str(r[k]).strip()), "")

        many = r["title_i18n"] if isinstance(r.get("title_i18n"), dict) else {}
        names = [many.get("zh-Hant"), many.get("zh"), r.get("title_zh"), r.get("title"), r.get("title_en"), many.get("en")]
        names = list(dict.fromkeys(clean_title(n) for n in names if isinstance(n, str) and n.strip()))
        title = names[0] if names else clean_title(prompt)[:40]
        group = pick("category")
        facts = [f"{k}：{v}" for k, v in (("分類", group), ("時長", pick("duration")), ("比例", pick("ratio", "aspect_ratio"))) if v]
        url = next((u for u in (pick("original_url"), pick("url"), pick("video_url")) if u.startswith(("https://", "http://"))), "")
        out.append(Entry("", title, "\n\n".join(x for x in (f"# {title}", "｜".join(facts), prompt.strip()) if x), prompt, group, url, names[1:], pick("description")))
    return out if len(out) >= 5 else []


def parse(ident: str, text: str, estimate) -> list[Entry]:
    """把一個檔案切成條目，並給每一則固定的編號。"""
    folder, _, _ = ident.rpartition("/")
    name = ident.rsplit("/", 1)[-1]
    size = estimate(text)
    if name.lower().endswith(".json"):
        entries = _json(text)
    else:
        entries = _lines(text, name.rsplit(".", 1)[0]) if not re.search(r"^#{1,6}\s", text, re.M) else []
        if not entries and size <= WHOLE:
            if not text.strip():
                return []
            found = list(_sections(text))
            head = found[0][0] if found else name.rsplit(".", 1)[0]
            body = max((p for *_, p in found), key=len, default="") or text
            link = URL.search(text)
            whole = Entry(ident, head, text, body, folder.rsplit("/", 1)[-1], link.group(1) if link else "")
            entries = [whole]
        elif not entries:
            entries = _markdown(text)
        if entries is None:
            entries = []
        elif not entries:
            from translate import split_text  # 沒有任何結構的長文

            entries = [Entry("", clean_title(t.strip().splitlines()[0])[:40], t.strip(), t) for k, t in split_text(text, CHUNK) if k != "keep"]
    seen: Counter = Counter()
    for e in entries:
        e.title = e.title or "（沒有標題）"
        if not e.id:
            seen[e.title] += 1
            if seen[e.title] > 1:
                e.title += f" ({seen[e.title]})"
            e.id = ident + MARK + e.title
        e.file, e.folder = ident, ident.split("/")[0] if "/" in ident else ""
        e.tokens, e.lang = estimate(e.text), _language(e.body or e.text)
    return entries


# ---------------------------------------------------------------- 索引與搜尋
class Index:
    def __init__(self):
        self.lock = threading.Lock()
        self.files: dict[str, tuple] = {}  # 檔案 -> (版本, 條目, 每則的詞頻)
        self.version = None
        self.entries: list[Entry] = []
        self.postings: dict[str, list] = {}
        self.lengths: list[float] = []

    def update(self, sources: dict[str, tuple]) -> None:
        """sources：檔案 -> (版本, 取得條目的函式)。只重算有變動的檔案。"""
        version = tuple((k, v[0]) for k, v in sources.items())
        with self.lock:
            if version == self.version:
                return
            files = {}
            for ident, (stamp, load) in sources.items():
                old = self.files.get(ident)
                if old and old[0] == stamp:
                    files[ident] = old
                    continue
                entries = load()
                files[ident] = (stamp, entries, [self._count(e) for e in entries])
            self.files = files
            self._merge()
            self.version = version

    @staticmethod
    def _count(e: Entry) -> Counter:
        count = Counter(_terms(fold(e.text)))
        for extra, weight in ((" \n".join([e.title, *e.names]), 4), (f"{e.group} \n{e.about}", 2)):
            for t in _terms(fold(extra)):
                count[t] += weight
        return count

    def _merge(self) -> None:
        """同一則提示詞常同時出現在圖庫、單檔和 JSON，只留一則，標題合起來供搜尋。"""
        best: dict[str, int] = {}
        entries: list[Entry] = []
        counts: list[Counter] = []
        rows = [(e, c) for _, es, cs in self.files.values() for e, c in zip(es, cs)]
        # 有中文標題的優先，其次是 Markdown（分類比較清楚）
        rows.sort(key=lambda r: (not HAN.search(r[0].title), r[0].file.endswith(".json")))
        for e, count in rows:
            key = re.sub(r"\W+", "", fold(e.body))[:600]
            if key and key in best:
                first = entries[best[key]]
                extra = [n for n in (e.title, *e.names) if n not in (first.title, *first.names)]
                first.names = first.names + extra
                for t in _terms(fold(" \n".join([*extra, e.group, e.about]))):
                    counts[best[key]][t] += 3
                first.url = first.url or e.url
                continue
            best[key] = len(entries)
            entries.append(Entry(**vars(e)))
            counts.append(Counter(count))
        postings: dict[str, list] = {}
        for n, count in enumerate(counts):
            for t, c in count.items():
                postings.setdefault(t, []).append((n, c))
        sizes = [sum(c.values()) for c in counts]
        mean = sum(sizes) / len(sizes) if sizes else 1
        self.entries, self.postings, self.lengths = entries, postings, [0.4 + 0.6 * s / mean for s in sizes]

    # ------------------------------------------------------------
    def _phrase(self, phrase: str) -> dict[int, float]:
        """一個說法的分數。詞組要大部分的字都出現才有高分。"""
        terms = _terms(fold(phrase), query=True)
        terms = [t for t in terms if t not in STOP] or terms
        terms = list(dict.fromkeys(terms))
        hit: dict[int, list] = {}
        for t in terms:
            rows = self.postings.get(t, ())
            idf = math.log(1 + (len(self.entries) - len(rows) + 0.5) / (len(rows) + 0.5))
            for n, c in rows:
                h = hit.setdefault(n, [0.0, 0])
                h[0] += idf * c * 2.2 / (c + 1.2 * self.lengths[n])
                h[1] += 1
        whole = len(terms) or 1
        return {n: s * (k / whole) ** 1.5 for n, (s, k) in hit.items()}

    def search(self, query: str, more: list[dict] | None = None, scope: str = "", offset: int = 0) -> dict:
        """more 是模型補充的說法：[{word, also: [...]}]，同一個概念只取最符合的說法。"""
        with self.lock:
            if more:
                concepts = [[c["word"], *c["also"]] for c in more]
            else:
                concepts = [[w] for w in dict.fromkeys(re.split(r"[\s,，、。；;：:！!？?「」\"()（）/]+", query)) if w]
                concepts = [c for c in concepts if fold(c[0]) not in STOP] or concepts
            entries = self.entries
            if concepts:
                parts = []
                for says in concepts:
                    best: dict[int, float] = {}
                    for s in says:
                        for n, v in self._phrase(s).items():
                            best[n] = max(v, best.get(n, 0))
                    parts.append(best)
                total: Counter = Counter()
                covered: Counter = Counter()
                # 模型會把重要的概念排前面；使用者自己打的字一樣重要
                for k, best in enumerate(parts):
                    weight = 1 - 0.1 * k if more else 1
                    for n, v in best.items():
                        total[n] += v * weight
                        covered[n] += 1
                # 需求的每個部分都沾到邊，比某一個詞出現很多次重要
                score = {n: v * covered[n] / len(parts) for n, v in total.items()}
                exact = [fold(s).strip() for says in concepts for s in says if len(s.strip()) > 1]
                for n in sorted(score, key=score.get, reverse=True)[:200]:
                    text = fold(f"{entries[n].title}\n{entries[n].text}")
                    score[n] *= 1 + 0.25 * sum(any(fold(s).strip() in text for s in says if len(s) > 1) for says in concepts) / len(concepts)
                order = sorted(score, key=lambda n: (-score[n], n))
                floor = score[order[0]] * 0.12 if order else 0
                order = [n for n in order if score[n] >= floor]
            else:
                exact, order = [], list(range(len(entries)))
            counts = Counter(entries[n].folder for n in order)
            if scope:
                order = [n for n in order if scope in (entries[n].folder, entries[n].file)]
            words = self._words(concepts)
            return {
                "total": len(order), "all": len(entries), "counts": dict(counts), "offset": offset,
                "results": [self._row(entries[n], exact, words) for n in order[offset : offset + PAGE]],
            }

    @staticmethod
    def _words(concepts) -> list[str]:
        words = {fold(s).strip() for says in concepts for s in says}
        words |= {t for says in concepts for s in says for t in _terms(fold(s), query=True) if t not in STOP and (len(t) > 2 or t[0] > "\u3000")}
        # 英文要整個字才算，否則 red 會標到 rendered、mom 會標到 moment
        return [re.escape(w) if w[0] > "\u3000" else rf"(?<![a-z0-9]){re.escape(w)}(?:e?s)?(?![a-z0-9])" for w in sorted(filter(None, words), key=len, reverse=True)]

    @staticmethod
    def _row(e: Entry, exact: list[str], words: list[str]) -> dict:
        body = re.sub(r"\s+", " ", e.body or e.text)
        folded = fold(body)
        found = next((m for w in [*map(re.escape, exact), *words] if (m := re.search(w, folded))), None)
        start = max(0, found.start() - 36) if found else 0
        piece, low = body[start : start + 150], folded[start : start + 150]
        parts, last = [], 0
        if words:
            for m in re.finditer("|".join(words), low):
                parts += [[piece[last : m.start()], False], [piece[m.start() : m.end()], True]]
                last = m.end()
        parts.append([piece[last:], False])
        if start:
            parts.insert(0, ["…", False])
        if start + 150 < len(body):
            parts.append(["…", False])
        return {**brief(e), "snippet": [p for p in parts if p[0]]}


def brief(e: Entry) -> dict:
    return {"id": e.id, "title": e.title, "group": e.group, "folder": e.folder, "file": e.file,
            "tokens": e.tokens, "lang": e.lang, "url": e.url, "names": e.names[:3]}
