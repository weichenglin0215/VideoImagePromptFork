#!/usr/bin/env python3
"""PromptDesk：本機網頁介面，把選好的 .md 和對話一起交給 Ollama。

只用 Python 內建功能，只接受這台電腦的連線。
用法：python app.py [--root 資料夾] [--port 8765] [--no-browser]
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import transfer
from database import MARK, brief
from desk import Desk, DeskError, Ollama, clean_concepts
from library import BAD_NAME, TRANSLATED, Library

HERE = Path(__file__).resolve().parent
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/theme.js": ("theme.js", "text/javascript; charset=utf-8"),
}
MAX_BODY = 5_000_000


def free_memory() -> dict:
    """顯示卡與主記憶體的剩餘量（MB）。查不到就回傳 None。"""
    out = {"gpu_free": None, "gpu_total": None, "ram_free": None}
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=4, creationflags=flags,
        )
        free, total = r.stdout.splitlines()[0].split(",")
        out["gpu_free"], out["gpu_total"] = int(free), int(total)
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        pass
    if os.name == "nt":
        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (n, ctypes.c_ulonglong) for n in ("total", "avail", "tp", "ap", "tv", "av", "aev")
            ]

        s = Status()
        s.length = ctypes.sizeof(s)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s)):
            out["ram_free"] = s.avail // 1048576
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "PromptDesk"
    desk: Desk

    def log_message(self, *args):
        pass

    # ------------------------------------------------------------ 共用
    def _allowed(self) -> bool:
        """擋掉其他網站透過瀏覽器偷偷呼叫這個程式。"""
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host", "") not in hosts:
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin in {f"http://{h}" for h in hosts}

    def _head(self, status: int, kind: str, length: int | None = None, cache="no-store", **more):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", cache)
        for name, value in more.items():
            self.send_header(name.replace("_", "-"), value)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        self.end_headers()

    def _json(self, data, status=200):
        raw = json.dumps(data, ensure_ascii=False).encode()
        self._head(status, "application/json; charset=utf-8", len(raw))
        self.wfile.write(raw)

    def _fail(self, e: Exception):
        text = e.args[0] if e.args else str(e)
        self._json({"error": str(text), "code": getattr(e, "code", "error")}, 400)

    def _stream(self, rows):
        """NDJSON。第一筆之前就出錯時，也用同樣格式回報。"""
        self._head(200, "application/x-ndjson; charset=utf-8")
        try:
            try:
                for row in rows:
                    self._line(row)
            except (DeskError, KeyError, ValueError) as e:
                self._line({"t": "error", "message": str(e.args[0]), "code": getattr(e, "code", "error")})
        except (ConnectionError, TimeoutError):
            pass  # 使用者關掉網頁
        finally:
            rows.close()

    def _line(self, row):
        self.wfile.write(json.dumps(row, ensure_ascii=False).encode() + b"\n")
        self.wfile.flush()

    # ------------------------------------------------------------ GET
    def do_GET(self):
        if not self._allowed():
            return self._json({"error": "只接受這台電腦的連線。"}, 403)
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        lib = self.desk.library
        try:
            if url.path in STATIC:
                name, kind = STATIC[url.path]
                raw = (HERE / "static" / name).read_bytes()
                self._head(200, kind, len(raw))
                self.wfile.write(raw)
            elif url.path == "/api/state":
                self._json(self._state())
            elif url.path == "/api/conv":
                self._json(self.desk.load(query.get("id", "")))
            elif url.path == "/api/file":
                ident = query.get("id", "")
                path = lib.locate(ident)
                out = {"text": lib.read(ident), "folder": str(path.parent), "translated": path.stem + TRANSLATED + path.suffix}
                if MARK in ident:
                    entry = lib.entry(ident)
                    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", entry.title).strip(" .")
                    name = "提示詞" if not name or BAD_NAME.search(name) else name
                    # 摘要裡的 folder 是最上層資料夾，不能蓋掉存譯文要用的完整路徑
                    out = {**brief(entry), **out, "body": entry.body, "translated": name + TRANSLATED + ".md"}
                self._json(out)
            elif url.path == "/api/image":
                raw = self.desk.images.read(query.get("id", ""))
                # 編號就是內容的指紋，內容不會變，可以放心快取
                self._head(200, "image/jpeg", len(raw), "private, max-age=31536000, immutable")
                self.wfile.write(raw)
            elif url.path == "/api/export":
                name, raw = transfer.pack(self.desk, query.get("id", ""))
                self._head(200, "application/zip", len(raw), Content_Disposition="attachment; filename*=UTF-8''" + quote(name))
                self.wfile.write(raw)
            elif url.path == "/api/doc":
                self._json({"text": self.desk.docs.read(query.get("id", ""))})
            elif url.path == "/api/models":
                self._json(self._models())
            else:
                self._json({"error": "沒有這個頁面。"}, 404)
        except (DeskError, KeyError, ValueError) as e:
            self._fail(e)
        except ConnectionError:
            pass

    def _state(self):
        lib = self.desk.library
        return {
            "app": "PromptDesk",
            "root": str(lib.root),
            "items": list(lib.items.values()),
            "sets": lib.sets,
            "settings": lib.settings,
            "conversations": self.desk.conversations(),
            "entries": self._set_entries(),
        }

    def _set_entries(self):
        """組合裡用到的資料庫條目，讓介面知道標題、大小，以及還在不在。"""
        lib, out = self.desk.library, {}
        for s in lib.sets:
            for ident in [s["main"], *s["refs"]]:
                if ident and MARK in ident:
                    try:
                        out[ident] = brief(lib.entry(ident))
                    except KeyError:
                        pass
        return out

    def _models(self):
        out = {**free_memory(), "online": True, "models": [], "loaded": []}
        try:
            tags = self.desk.ollama.call("GET", "/api/tags")
            loaded = self.desk.ollama.call("GET", "/api/ps")
        except DeskError as e:
            return {**out, "online": False, "error": str(e)}
        out["models"] = [
            {
                "name": m["name"],
                "size": m.get("size", 0) // 1048576,
                "thinking": "thinking" in m.get("capabilities", []),
                "vision": "vision" in m.get("capabilities", []),
            }
            for m in tags.get("models", [])
            if "completion" in m.get("capabilities", ["completion"])
        ]
        out["loaded"] = [
            {
                "name": m["name"],
                "gpu_percent": round(100 * m.get("size_vram", 0) / m["size"]) if m.get("size") else 0,
                "context": m.get("context_length"),
            }
            for m in loaded.get("models", [])
        ]
        return out

    # ------------------------------------------------------------ POST
    def _refuse(self, error: str, status: int):
        """先讀完送來的內容再拒絕。沒讀完就斷線，Windows 上對方可能收不到錯誤訊息。"""
        size = self.headers.get("Content-Length", "")
        self.rfile.read(min(int(size), MAX_BODY) if size.isdecimal() else 0)
        self._json({"error": error}, status)

    def do_POST(self):
        if not self._allowed():
            return self._refuse("只接受這台電腦的連線。", 403)
        url = urlsplit(self.path)
        if url.path == "/api/video":
            return self._video({k: v[0] for k, v in parse_qs(url.query).items()})
        if url.path == "/api/import":
            return self._import()
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return self._refuse("格式不正確。", 415)
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 <= size <= MAX_BODY:
                return self._json({"error": "內容太大。"}, 413)
            body = json.loads(self.rfile.read(size) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("格式不正確。")
            self._route(url.path, body)
        except (DeskError, KeyError, ValueError, TypeError) as e:
            self._fail(e)
        except ConnectionError:
            pass

    def _video(self, query: dict):
        """影片很大，直接收原始檔案，邊收邊寫進暫存檔。"""
        if self.headers.get("Content-Type", "") != "application/octet-stream":
            return self._refuse("格式不正確。", 415)
        try:
            try:
                size = int(self.headers.get("Content-Length", 0))
                self._json(self.desk.videos.receive(query.get("id", ""), query.get("name", ""), self.rfile, size))
            except ValueError as e:
                self._fail(e)
        except ConnectionError:
            pass  # 使用者取消上傳

    def _import(self):
        """匯入檔可能很大，先寫進暫存檔再讀。暫存檔用完會自動刪除。"""
        if self.headers.get("Content-Type", "") != "application/octet-stream":
            return self._refuse("格式不正確。", 415)
        try:
            size = self.headers.get("Content-Length", "")
            left = int(size) if size.isdecimal() else 0
            if not 0 < left <= transfer.MAX_FILE:
                return self._refuse("檔案是空的，或超過 1 GB。", 413)
            with tempfile.TemporaryFile() as f:
                while left:
                    part = self.rfile.read(min(left, 1 << 20))
                    if not part:
                        return  # 使用者中途關掉網頁
                    f.write(part)
                    left -= len(part)
                self._json(transfer.unpack(self.desk, f))
        except (DeskError, ValueError) as e:
            self._fail(e)
        except ConnectionError:
            pass

    def _route(self, path: str, b: dict):
        desk, lib = self.desk, self.desk.library
        if path == "/api/chat":
            return self._stream(desk.chat(
                b["id"], b.get("text", ""), b.get("once", []), b.get("images", []), b.get("guide", ""), b.get("handoff", False),
                b.get("docs", []), b.get("video"),
            ))
        if path == "/api/card":
            return self._stream(desk.draft_card(b["id"]))
        if path == "/api/translate":
            return self._stream(desk.translate(b["id"]))
        if path == "/api/translate/save":
            saved = lib.save_translation(b["id"], b.get("folder", ""), b["name"], b["text"], b.get("overwrite") is True)
            return self._json({**self._state(), "saved": str(saved)})
        if path == "/api/assemble":
            text, once, sizes = b.get("text", ""), b.get("once", []), b.get("images", [])
            new, clip = desk.docs.pick(b.get("docs", [])), desk.videos.clean(b.get("video"))
            writes = b.get("handoff") and text.strip()
            if clip and not writes:
                built = desk.widest(clip, text.strip(), once, False, new)
            elif sizes and not writes:
                built = desk.look(text, once, [{"w": int(p["w"]), "h": int(p["h"])} for p in sizes], b.get("guide", ""), False, new)
            else:
                built = desk.assemble(desk.load(b["id"]), text, once, "" if sizes or clip else None, new, clip)
            if not b.get("full"):
                built.pop("messages")
            return self._json(built)
        if path == "/api/image":
            return self._json(desk.images.save(b["data"]))
        if path == "/api/video/range":
            return self._json(desk.videos.shots(b["id"], b.get("start", 0), b.get("end", 0)))
        if path == "/api/video/drop":
            desk.videos.drop(b["id"])
            return self._json({})
        if path == "/api/stop":
            return self._json({"stopped": desk.stop(b["id"])})
        if path == "/api/search":
            more = clean_concepts(b["concepts"]) if b.get("concepts") else None
            return self._json(lib.search(str(b.get("q", ""))[:500], more, str(b.get("scope", "")), int(b.get("offset", 0))))
        if path == "/api/search/terms":
            return self._json({"concepts": desk.search_terms(b.get("text", ""))})
        if path == "/api/suggest":
            return self._json(desk.suggest(b.get("text", "")))
        if path == "/api/conv/new":
            return self._json(desk.create(b.get("from")))
        if path == "/api/conv/edit":
            return self._json(desk.edit(b["id"], b))
        if path == "/api/conv/delete":
            desk.delete(b["id"])
        elif path == "/api/conv/undo":
            return self._json(desk.undo(b["id"]))
        elif path == "/api/rescan":
            lib.scan()
        elif path == "/api/classify":
            lib.classify(b["ids"], b.get("type"), b.get("tags"))
        elif path == "/api/sets/save":
            lib.save_set(b["name"], b.get("main"), b.get("refs", []))
        elif path == "/api/sets/delete":
            lib.delete_set(b["name"])
        elif path == "/api/settings":
            lib.update_settings(b)
        elif path == "/api/unload":
            desk.ollama.call("POST", "/api/generate", {"model": b["model"], "keep_alive": 0}, timeout=60)
        else:
            return self._json({"error": "沒有這個功能。"}, 404)
        self._json(self._state())


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # Windows 上若允許重複使用位址，兩個程式會同時占用同一個埠
    allow_reuse_address = os.name != "nt"


def build(root: Path, data: Path, port: int, ollama: Ollama | None = None) -> Server:
    library = Library(root, data, skip=(HERE.name,))
    desk = Desk(library, data, ollama or Ollama())
    handler = type("DeskHandler", (Handler,), {"desk": desk})
    return Server(("127.0.0.1", port), handler)


def main() -> int:
    parser = argparse.ArgumentParser(description="PromptDesk 本機提示詞工作台")
    parser.add_argument("--root", type=Path, default=HERE.parent, help="要掃描的資料夾")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    url = f"http://127.0.0.1:{args.port}/"
    try:
        server = build(args.root, HERE / "data", args.port)
    except OSError:
        print(f"埠 {args.port} 已經有程式在用。PromptDesk 可能已經開著：{url}")
        print(f"要另開一個，請加上 --port {args.port + 1}。")
        if not args.no_browser:
            webbrowser.open(url)
        return 1
    print(f"PromptDesk 已啟動：{url}")
    print(f"掃描資料夾：{args.root.resolve()}")
    print("關閉這個視窗或按 Ctrl+C 即可結束。")
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
