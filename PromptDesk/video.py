"""影片：用 ffmpeg 找鏡頭切點、截圖、量運鏡。說明畫面內容的提示詞在 watch.py。"""
from __future__ import annotations

import json
import math
import re
import secrets
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from images import Images

VIDEO_ID = re.compile(r"^[0-9a-f]{24}$")
MAX_BYTES = 2_000_000_000
MAX_LENGTH = 600  # 一次最多看幾秒
MAX_SHOTS = 40  # 一次最多幾段
LONGEST = 10.0  # 鏡頭比這長就分段，否則截圖之間差太多
SHORTEST = 0.4  # 比這短的不當成一個鏡頭
MAX_FRAMES = 5  # 每段最多幾張截圖
CUT = 0.25  # 相鄰兩格的差異超過這個值，就當成換鏡頭
PIXELS = 1_050_000  # 每張約 1,050 token。再小不會更省，再大比較慢
MOTION_FPS = 4  # 慢速推近在相鄰兩格之間差不到一個像素，所以隔遠一點比
MOTION_WIDTH = 640
DRAFTS = 3  # 最多留幾支還沒送出的影片
BLOCK = re.compile(r"\(LM (-?\d+) (-?\d+) (\d+) (\d+) ")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def split(start: float, end: float, cuts: list[float]) -> list[dict]:
    """把切點變成一段一段。太長的鏡頭再平均分段。
    零碎的片段多半是閃光，或時間剛好選在換鏡頭前，丟掉才不會截到別的鏡頭；連續很多個就是快剪，合成一段。"""
    edges = [start, *sorted(c for c in cuts if start < c < end), end]
    found, bits = [], []
    for a, b in [*zip(edges, edges[1:]), (end, end + SHORTEST)]:  # 最後一個只用來收尾
        if b - a < SHORTEST:
            bits += [a, b]
            continue
        if bits and bits[-1] - bits[0] >= SHORTEST:
            found.append((bits[0], bits[-1]))
        bits = []
        if a < end:
            found.append((a, b))
    out = []
    for n, (a, b) in enumerate(found or [(start, end)], 1):
        parts = max(1, math.ceil((b - a) / LONGEST - 0.05))
        for k in range(parts):
            out.append({
                "label": f"鏡頭{n}" + (f"（第 {k + 1}／{parts} 段）" if parts > 1 else ""),
                "start": round(a + (b - a) * k / parts, 3),
                "end": round(a + (b - a) * (k + 1) / parts, 3),
            })
    return out


def moments(start: float, end: float, fps: float) -> list[float]:
    """平均取幾個時間點。頭尾留一點空隙，免得截到前後的鏡頭。"""
    room = end - start
    edge = min(max(0.08, 1.5 / fps), room / 3)
    count = max(2, min(MAX_FRAMES, round(room) + 1))
    return [round(start + edge + (room - 2 * edge) * i / (count - 1), 3) for i in range(count)]


def fit(blocks: list[tuple], width: float, height: float):
    """每一小塊的位移 = 整體平移 + 縮放 × 離中心的距離。
    會動的主體和背景方向不同，去掉偏離太多的再算，留下的就是鏡頭的移動。"""
    use = blocks
    for _ in range(4):
        n = len(use)
        if n < 8:
            return None
        ax, ay, mx, my = (sum(b[i] for b in use) / n for i in range(4))
        spread = sum((b[2] - mx) ** 2 + (b[3] - my) ** 2 for b in use)
        s = sum((b[2] - mx) * (b[0] - ax) + (b[3] - my) * (b[1] - ay) for b in use) / spread if spread else 0
        tx, ty = ax + s * (width / 2 - mx), ay + s * (height / 2 - my)

        def off(b):
            return math.hypot(b[0] - tx - s * (b[2] - width / 2), b[1] - ty - s * (b[3] - height / 2))

        limit = max(1.2, sorted(map(off, blocks))[len(blocks) // 2] * 1.5)
        use = [b for b in blocks if off(b) <= limit]
    return tx, ty, s, len(use) / len(blocks)


def movement(rows: list[list[tuple]], width: float, height: float) -> dict | None:
    """累計整段的移動。zoom 是畫面放大的倍率，right、down 是鏡頭往右、往下移動了幾個畫面。"""
    zoom, right, down, fits = 1.0, 0.0, 0.0, []
    for blocks in rows:
        got = fit(blocks, width, height)
        if got:
            # 濾鏡給的是「要移回上一格」的方向，所以縮放要反過來
            zoom /= max(0.5, 1 + got[2])
            right += got[0] / width
            down += got[1] / height
            fits.append(got[3])
    if not rows or len(fits) < len(rows) * 0.6 or sum(fits) / len(fits) < 0.45:
        return None
    return {"zoom": zoom, "right": right, "down": down}


def movement_text(m: dict | None) -> str:
    if m is None:
        return ""
    out = []
    if m["zoom"] >= 1.06:
        out.append(f"推近，畫面放大約 {m['zoom'] - 1:.0%}")
    elif m["zoom"] <= 0.94:
        out.append(f"拉遠，畫面縮小約 {1 - m['zoom']:.0%}")
    least = 0.1 if out else 0.06  # 推近時主體不在正中央，也會量到一點平移
    for value, more, less in ((m["right"], "往右", "往左"), (m["down"], "往下", "往上")):
        if abs(value) >= least:
            out.append(f"鏡頭{more if value > 0 else less}移動約 {abs(value):.0%} 個畫面")
    return "；".join(out) or "固定，幾乎沒有移動"


class TooSlow(ValueError):
    """ffmpeg 超過時間還沒做完。"""


class Videos:
    def __init__(self, folder: Path, images: Images):
        self.folder = folder
        self.images = images
        self.lock = threading.Lock()
        self.running: dict[str, set] = {}  # 正在處理的影片，和它開的 ffmpeg
        self.drafts: dict[str, set] = {}  # 還沒送出的影片，和它放在記憶體的截圖
        # 上次沒清掉的暫存影片。只清一天前的，免得刪到另一個視窗正在用的
        for p in folder.glob("*.video"):
            try:
                if VIDEO_ID.match(p.stem) and time.time() - p.stat().st_mtime > 86400:
                    p.unlink()
            except OSError:
                pass

    def _path(self, ident: str) -> Path:
        if not VIDEO_ID.match(str(ident)):
            raise ValueError("影片編號不正確。")
        return self.folder / f"{ident}.video"

    # ------------------------------------------------------------ 呼叫 ffmpeg
    def _run(self, ident: str, tool: str, *args: str, timeout: float = 300) -> tuple[bytes, str]:
        program = shutil.which(tool)
        if not program:
            raise ValueError("找不到 ffmpeg。請先安裝，並確認在命令提示字元輸入 ffmpeg 有反應，再重新啟動 PromptDesk。")
        with self.lock:
            if ident not in self.running:
                raise ValueError("已取消這支影片。")
            p = subprocess.Popen([program, *args], cwd=self.folder, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, creationflags=NO_WINDOW)
            self.running[ident].add(p)
        try:
            out, err = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            raise TooSlow("處理影片太久，已經停止。請縮短範圍再試。") from None
        finally:
            with self.lock:
                self.running.get(ident, set()).discard(p)
        return out, err.decode("utf-8", "replace")

    def _input(self, ident: str, start: float | None = None, end: float | None = None) -> list[str]:
        """只准讀本機檔案，免得特製的影片檔叫 ffmpeg 連到網路。"""
        span = ["-ss", f"{start:.3f}"] if start else []
        span += ["-to", f"{end:.3f}"] if end else []
        return ["-hide_banner", "-nostdin", "-threads", "2", *span, "-protocol_whitelist", "file", "-i", self._path(ident).name]

    def _probe(self, ident: str) -> tuple[float, float]:
        """影片長度與每秒格數。"""
        out, _ = self._run(ident, "ffprobe", "-v", "error", "-protocol_whitelist", "file", "-select_streams", "v:0", "-show_entries",
                           "stream=avg_frame_rate,duration:format=duration", "-of", "json", self._path(ident).name, timeout=60)
        try:
            info = json.loads(out)
            stream = info["streams"][0]
        except (ValueError, KeyError, IndexError):
            raise ValueError("這個檔案讀不出影片畫面。請確認它能正常播放，或先轉成 MP4。") from None
        top, _, bottom = stream.get("avg_frame_rate", "0/1").partition("/")
        fps = float(top) / float(bottom) if float(bottom or 0) else 0
        length = stream.get("duration") or info.get("format", {}).get("duration")
        if not length:  # 瀏覽器錄的 WebM 沒有寫長度，只好從頭讀一遍
            _, log = self._run(ident, "ffmpeg", *self._input(ident), "-map", "0:v:0", "-c", "copy", "-f", "null", "-")
            times = re.findall(r"time=(\d+):(\d+):([\d.]+)", log)
            length = int(times[-1][0]) * 3600 + int(times[-1][1]) * 60 + float(times[-1][2]) if times else 0
        if float(length) < 0.2:
            raise ValueError("這支影片太短，或讀不出長度。")
        return float(length), fps if 1 <= fps <= 240 else 25.0

    def _cuts(self, ident: str, start: float, end: float) -> list[float]:
        _, log = self._run(ident, "ffmpeg", *self._input(ident, start, end), "-an", "-sn", "-vf",
                           f"scale=320:-2,select='gt(scene,{CUT})',showinfo", "-f", "null", "-")
        return [start + float(t) for t in re.findall(r"pts_time:([\d.]+)", log)]

    def _still(self, ident: str, at: float) -> dict | None:
        size = f"scale=w='min(iw,ceil(sqrt({PIXELS}*iw/ih)/2)*2)':h=-2:flags=lanczos"
        raw, _ = self._run(ident, "ffmpeg", *self._input(ident, at), "-frames:v", "1", "-an", "-sn", "-vf", size,
                           "-c:v", "mjpeg", "-pix_fmt", "yuvj420p", "-q:v", "3", "-f", "image2pipe", "-", timeout=60)
        return {**self.images.hold(raw), "t": round(at, 2)} if raw else None

    def _move(self, ident: str, start: float, end: float) -> str:
        """量不出來就回傳空字串，改由模型判斷。"""
        if end - start < 0.6:
            return ""
        result = f"{ident}-{secrets.token_hex(4)}.trf"
        try:
            self._run(ident, "ffmpeg", *self._input(ident, start + 0.05, end - 0.05), "-an", "-sn", "-vf",
                      f"fps={MOTION_FPS},scale={MOTION_WIDTH}:-2,vidstabdetect=shakiness=8:accuracy=15:stepsize=4:mincontrast=0.1:"
                      f"fileformat=ascii:result={result},showinfo", "-f", "null", "-", timeout=60)
            path = self.folder / result
            if not path.exists():  # 這個版本的 ffmpeg 沒有這個濾鏡
                return ""
            rows = [[tuple(map(int, m)) for m in BLOCK.findall(line)] for line in path.read_text("utf-8", "replace").splitlines() if line.startswith("Frame")]
            rows = rows[1:]  # 第一格沒有前一格可以比
            low = max((b[3] for r in rows for b in r), default=0)
            return movement_text(movement(rows, MOTION_WIDTH, low * 1.12)) if low else ""
        except TooSlow:  # 偶爾會卡住；少了運鏡不該讓整支影片失敗
            return ""
        finally:
            (self.folder / result).unlink(missing_ok=True)

    # ------------------------------------------------------------ 對外
    def receive(self, ident: str, name: str, source, size: int) -> dict:
        """收下影片存成暫存檔，接著截圖。"""
        path = self._path(ident)
        if not 0 < size <= MAX_BYTES:
            raise ValueError("影片是空的。" if size == 0 else "影片太大（上限 2 GB）。請先剪短。")
        if path.exists():
            raise ValueError("這支影片正在處理。")
        self.folder.mkdir(parents=True, exist_ok=True)
        for old in list(self.drafts)[: 1 - DRAFTS]:  # 關掉網頁時沒清到的
            self.drop(old)
        left = size
        try:
            with open(path, "wb") as f:
                while left:
                    chunk = source.read(min(left, 1 << 20))
                    if not chunk:
                        raise ValueError("影片沒有傳完。")
                    f.write(chunk)
                    left -= len(chunk)
            return {"id": ident, "name": self._words(name, 120) or "影片", **self.shots(ident)}
        except BaseException:
            self.drop(ident)
            raise

    def shots(self, ident: str, start: float = 0, end: float = 0) -> dict:
        """找鏡頭、截圖、量運鏡。截圖先放在記憶體，送出後才存檔。"""
        if not self._path(ident).exists():
            raise ValueError("影片的暫存檔已經清掉，請重新附上。")
        with self.lock:
            if ident in self.running:
                raise ValueError("這支影片正在處理。")
            self.running[ident] = set()
        try:
            length, fps = self._probe(ident)
            start = max(0.0, float(start))
            stop = min(length, float(end) or length)
            if stop - start < 0.2:
                raise ValueError(f"範圍不正確。影片長 {length:.1f} 秒，結束要比開始晚。")
            end = min(stop, start + MAX_LENGTH)
            found = split(start, end, self._cuts(ident, start, end))
            shots = found[:MAX_SHOTS]
            with ThreadPoolExecutor(4) as pool:
                stills = [[pool.submit(self._still, ident, t) for t in moments(s["start"], s["end"], fps)] for s in shots]
                moves = [pool.submit(self._move, ident, s["start"], s["end"]) for s in shots]
                for s, frames, move in zip(shots, stills, moves):
                    s["frames"] = [f for f in (x.result() for x in frames) if f]
                    s["move"] = move.result()
            shots = [s for s in shots if s["frames"]]
            if not shots:
                raise ValueError("截不到畫面。請先把影片轉成 MP4 再試。")
            self._hold(ident, {f["id"] for s in shots for f in s["frames"]})
            return {"length": round(length, 2), "start": round(start, 2), "end": shots[-1]["end"] if len(found) > MAX_SHOTS else round(end, 2),
                    "more": len(found) > MAX_SHOTS or stop > end, "shots": shots}
        finally:
            with self.lock:
                self.running.pop(ident, None)

    def _hold(self, ident: str, new: set) -> None:
        """記住這支影片目前用到的截圖，不再用到的從記憶體拿掉。"""
        with self.lock:
            old = self.drafts.pop(ident, set())
            if new:
                self.drafts[ident] = new
            for gone in old.difference(new, *self.drafts.values()):
                self.images.held.pop(gone, None)

    def drop(self, ident: str) -> None:
        """取消處理中的工作，並刪掉暫存影片和還沒存檔的截圖。"""
        path = self._path(ident)
        self._hold(ident, set())
        with self.lock:
            for p in self.running.pop(ident, set()):
                p.kill()
        for _ in range(20):  # ffmpeg 剛被結束時，檔案可能還鎖著
            try:
                return path.unlink(missing_ok=True)
            except OSError:
                time.sleep(0.05)

    @staticmethod
    def _words(text, limit: int) -> str:
        """檔名等文字會放進送給模型的內容，拿掉會弄亂標籤的字元。"""
        return re.sub(r'[<>"\x00-\x1f]+', " ", str(text)).strip()[:limit]

    def clean(self, raw) -> dict | None:
        """整理瀏覽器送回來的鏡頭清單，順便確認截圖都在。"""
        if not raw:
            return None
        shots = []
        for s in raw["shots"][:MAX_SHOTS]:
            frames = [{**self.images.size(f["id"]), "t": round(float(f["t"]), 2)} for f in s["frames"][:MAX_FRAMES]]
            if frames:
                shots.append({"label": self._words(s["label"], 40), "start": float(s["start"]), "end": float(s["end"]), "move": self._words(s.get("move", ""), 120), "frames": frames})
        if not shots:
            raise ValueError("請至少留一個鏡頭。")
        ident = raw.get("id")
        return {"id": ident if VIDEO_ID.match(str(ident)) else None, "name": self._words(raw["name"], 120) or "影片", "length": float(raw["length"]), "shots": shots}
