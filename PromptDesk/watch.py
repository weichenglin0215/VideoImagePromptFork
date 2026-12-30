"""逐鏡說明的提示詞，以及整理看圖模型的回答。小模型一次只看一個鏡頭，才不會把前後混在一起。"""
from __future__ import annotations

import re

RULES = """你負責看影片截圖，把看到的內容寫成文字，給看不到影片的人使用。這些圖來自同一個鏡頭，依時間順序排列，每張圖前面標了秒數。請遵守：

1. 只寫截圖裡真的看得到的。看不清楚就說看不清楚，不要猜人物身分、劇情、品牌或聲音。
2. 圖上的文字逐字照抄，保留原文。
3. 用繁體中文，每項一到三句，直接寫內容。"""

FIELDS = [
    ("主體", "寫出人物或物件的外觀、服裝、姿勢，以及在畫面的哪裡。"),
    ("場景", "寫出地點、前景和背景。"),
    ("變化", "從第一張到最後一張，人物、背景和亮度各有什麼不同，寫出秒數。沒有變就說沒有變。"),
    ("運鏡", "主體在畫面裡變大是推近，變小是拉遠，整個畫面往旁邊移是平移，大小位置都沒變是固定。"),
    ("光線色彩", "寫出光從哪裡來、明暗、主要的顏色。"),
    ("代表畫面", "選一張最能代表這個鏡頭的圖，寫「圖幾，理由」。只選一張。"),
]
SHOT_GUESS = 330  # 看之前，先替每個鏡頭的說明預留的估計值
SHOT_LIMIT = 900  # 每個鏡頭最多寫多長
PICK = re.compile(r"^.{0,8}代表畫面.*$", re.M)
LEAD = re.compile(r"^\s*(?:[-*•]\s+|\d+[.、)]\s*)?(?:項目名稱：)?")
SPAN = re.compile(r"圖\s*(\d+)\s*(?:[-–—~～至到])\s*圖?\s*(\d+)")
ONE = re.compile(r"圖\s*(\d+)")


def ask(text: str, move: str, handoff: bool) -> str:
    """問題放在所有截圖後面。運鏡量得出來就直接告訴模型，不讓它猜。"""
    fields = [(k, v) for k, v in FIELDS if not (move and k == "運鏡")]
    out = []
    if move:
        out.append(f"程式已經量出這個鏡頭的運鏡：{move}。主體在畫面裡的大小或位置改變，可能只是鏡頭在動。")
    if text and handoff:
        out.append(f"使用者之後要做的事：\n{text}\n\n那件事由別人完成，你只要說明截圖，把和它有關的細節寫清楚。")
    elif text:
        out.append(f"使用者的問題：\n{text}")
        fields.insert(0, ("回答", "只根據這個鏡頭回答使用者的問題。這個鏡頭看不出來就說看不出來。"))
    names = "、".join(k for k, _ in fields)
    out.append(f"比較第一張到最後一張，依序寫這 {len(fields)} 行：{names}。每行用「{fields[0][0]}：」這樣的格式開頭，後面接內容。各行要寫的是：\n" + "\n".join(f"- {k}：{v}" for k, v in fields))
    return "\n\n".join(out)


def tidy(text: str, shot: dict) -> tuple[str, int]:
    """回傳整理好的說明，和代表畫面是第幾張（從 0 開始）。"圖3" 換成秒數，因為之後的人不知道圖3是哪一張。"""
    times = [f["t"] for f in shot["frames"]]

    def at(n: str) -> float:
        return times[min(max(int(n), 1), len(times)) - 1]

    picks = PICK.findall(text)
    found = next((m for m in map(ONE.search, picks) if m), None)
    best = min(max(int(found[1]), 1), len(times)) - 1 if found else len(times) // 2
    lines = [LEAD.sub("", x.replace("**", "")).rstrip() for x in PICK.sub("", text).splitlines()]
    if found:
        why = re.sub(r"^理由\s*[：:]?\s*", "", found.string[found.end():].strip(" ，,。：:、（）()*"))
        lines.append(f"代表畫面：{times[best]:.1f} 秒" + (f"，{why}" if why else "") + "。")
    out = "\n".join(x for x in lines if x.strip())
    out = SPAN.sub(lambda m: f"{at(m[1]):.1f} 到 {at(m[2]):.1f} 秒", out)
    return ONE.sub(lambda m: f"{at(m[1]):.1f} 秒", out), best


def compose(clip: dict) -> str:
    """把各鏡頭的說明合成一份，給寫稿模型讀。"""
    done = [s for s in clip["shots"] if "text" in s]
    out = [f"影片「{clip['name']}」全長 {clip['length']:.1f} 秒，以下 {len(done)} 段依時間排列。內容是看截圖寫的，沒有聲音。"]
    for s in done:
        move = f"運鏡：{s['move']}（程式量測）\n" if s["move"] else ""
        out.append(f"### {s['label']}（{s['start']:.1f}–{s['end']:.1f} 秒）\n{move}{s['text'] or '（模型沒有寫出說明）'}")
    return "\n\n".join(out)
