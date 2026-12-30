"""用假的 Ollama 測試，不載入模型。執行：python -m unittest discover -s tests"""
import base64
import http.client
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import quote, unquote

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app
from desk import LATEST_DRAFT, Ollama
import library
from database import fold, parse
from library import estimate_tokens, front_matter
from translate import split_text, tidy
from video import Videos, moments, movement_text, split


class Fake(BaseHTTPRequestHandler):
    """照 Ollama 的格式回覆。server.script 決定要說什麼。"""

    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _json(self, data, status=200):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self._json({"models": [{"name": "m", "model": "m", "size": 1048576, "capabilities": ["completion", "thinking"]},
                               {"name": "eye", "model": "eye", "size": 1048576, "capabilities": ["completion", "vision"]}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.path, body))
        if self.path == "/api/show":
            return self._json({"capabilities": ["completion", "vision" if body["model"] == "eye" else "thinking"]})
        if self.path == "/api/generate":
            return self._json({"done": True})
        plan = self.server.script(body)
        if isinstance(plan, tuple):
            return self._json({"error": plan[1]}, plan[0])
        self.send_response(200)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            for row in plan:
                raw = json.dumps(row).encode() + b"\n"
                self.wfile.write(b"%x\r\n%s\r\n" % (len(raw), raw))
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            self.server.dropped.set()


def say(*texts, prompt=None, reason="stop"):
    for t in texts:
        yield {"message": {"role": "assistant", "content": t}}
    yield {"message": {"content": ""}, "done": True, "done_reason": reason, "prompt_eval_count": prompt or 0, "eval_count": 5}


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name) / "root"
        self.data = self.root / "PromptDesk" / "data"
        self.put("kit/ad/SKILL.md", "---\nname: ad\ndescription: |\n  Make ads\n  quickly\nx: 1\n---\n# Ad\nask first")
        self.put("kit/ad/SKILL.cn.md", "---\nname: ad\ndescription: 做廣告\n---\n# 廣告\n先提問再等使用者選擇")
        self.put("kit/ad/references/big.md", "字" * 20000)
        self.put("kit/ad/references/tips.txt", "提示一")
        self.put("kit/README.md", "readme")
        self.put("主要更新歷程.md", "V1")
        self.put("cases/a.md", "word " * 50000)
        self.put("cases/x/small.md", "一小篇範例")
        self.put("cases/guide.md", "指引")
        self.put("cases/STYLE_SKILL.md", "單獨技能")
        self.put("notes/mine.md", "我的筆記")
        self.put(".git/x.md", "no")
        self.put("PromptDesk/README.md", "no")
        self.fake = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        self.fake.handle_error = lambda *a: None
        self.fake.seen, self.fake.dropped = [], threading.Event()
        self.fake.script = lambda body: say("好的", prompt=0)
        self.server = app.build(self.root, self.data, 0, Ollama(f"127.0.0.1:{self.fake.server_address[1]}"))
        for s in (self.fake, self.server):
            threading.Thread(target=s.serve_forever, args=(0.02,), daemon=True).start()
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)
        self.port = self.server.server_address[1]
        self.desk = self.server.RequestHandlerClass.desk
        self.post("/api/settings", {"model": "m"})
        self.cid = self.post("/api/conv/new", {})["id"]

    def put(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def request(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        c.request(method, path, None if body is None else json.dumps(body), {"Content-Type": "application/json", **(headers or {})})
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, raw

    def post(self, path, body, ok=True):
        status, raw = self.request("POST", path, body)
        self.assertEqual(status == 200, ok, raw.decode())
        return json.loads(raw)

    def conv(self):
        return json.loads(self.request("GET", "/api/conv?id=" + self.cid)[1])

    def chat(self, text, once=()):
        raw = self.request("POST", "/api/chat", {"id": self.cid, "text": text, "once": list(once)})[1]
        return [json.loads(x) for x in raw.splitlines()]

    def sent(self):
        return [b for p, b in self.fake.seen if p == "/api/chat"][-1]


class LibraryTests(Base):
    def test_types(self):
        kinds = {k: v["type"] for k, v in self.desk.library.items.items()}
        self.assertEqual(kinds, {
            "kit/ad/SKILL.md": "skill", "kit/ad/SKILL.cn.md": "skill", "kit/ad/references/big.md": "ref",
            "kit/ad/references/tips.txt": "ref", "kit/README.md": "hidden", "主要更新歷程.md": "hidden", "cases/a.md": "database",
            "cases/x/small.md": "database", "cases/guide.md": "ref", "cases/STYLE_SKILL.md": "skill", "notes/mine.md": "ref",
        })
        item = self.desk.library.items["kit/ad/SKILL.md"]
        self.assertEqual(sorted(item["variants"]), ["kit/ad/SKILL.cn.md", "kit/ad/SKILL.md"])
        self.assertEqual(self.desk.library.items["kit/ad/SKILL.cn.md"]["lang"], "中文")
        self.assertFalse(self.desk.library.items["cases/a.md"]["pickable"])
        self.assertTrue(self.desk.library.items["cases/x/small.md"]["pickable"])

    def test_front_matter(self):
        self.assertEqual(front_matter("---\nname: 'a'\ndescription: |\n  x\n  y\nk: 1\n---\n"), {"name": "a", "description": "x y"})
        self.assertEqual(front_matter("# no"), {})

    def test_new_folder_and_overrides_survive(self):
        self.post("/api/classify", {"ids": ["notes/mine.md"], "type": "hidden", "tags": ["H3", " H3 ", ""]})
        self.put("新功能/SKILL.md", "---\nname: 新技能\n---\n內容")
        self.post("/api/rescan", {})
        self.assertEqual(self.desk.library.items["新功能/SKILL.md"]["type"], "skill")
        again = app.Library(self.root, self.data, skip=("PromptDesk",))
        self.assertEqual((again.items["notes/mine.md"]["type"], again.items["notes/mine.md"]["tags"]), ("hidden", ["H3"]))

    def test_sources_untouched(self):
        before = {p: p.read_bytes() for p in (self.root / "kit").rglob("*") if p.is_file()}
        self.post("/api/classify", {"ids": ["kit/ad/SKILL.md"], "tags": ["廣告"]})
        self.assertEqual(before, {p: p.read_bytes() for p in (self.root / "kit").rglob("*") if p.is_file()})

    def test_sets(self):
        self.post("/api/sets/save", {"name": "一", "main": "kit/ad/SKILL.md", "refs": []})
        s = self.post("/api/sets/save", {"name": "一", "main": None, "refs": ["notes/mine.md"]})["sets"]
        self.assertEqual(s, [{"name": "一", "main": None, "refs": ["notes/mine.md"]}])
        self.post("/api/sets/save", {"name": " ", "main": "kit/ad/SKILL.md"}, ok=False)
        self.assertEqual(self.post("/api/sets/delete", {"name": "一"})["sets"], [])


class SafetyTests(Base):
    def test_only_known_files(self):
        (self.root.parent / "secret.md").write_text("x")
        for bad in ("../secret.md", "PromptDesk/data/library.json", "C:/Windows/win.ini", ""):
            self.assertEqual(self.request("GET", "/api/file?id=" + bad)[0], 400)
        for bad in ("../../x", "library", ""):
            self.assertEqual(self.request("GET", "/api/conv?id=" + bad)[0], 400)
        self.assertEqual(self.request("GET", "/../app.py")[0], 404)

    def test_other_sites_blocked(self):
        self.assertEqual(self.request("GET", "/api/state", headers={"Host": "evil.test"})[0], 403)
        self.assertEqual(self.request("POST", "/api/rescan", {}, {"Origin": "http://evil.test"})[0], 403)
        self.assertEqual(self.request("POST", "/api/rescan", {}, {"Content-Type": "text/plain"})[0], 415)


class ChatTests(Base):
    def choose(self, main="kit/ad/SKILL.cn.md", refs=("notes/mine.md",)):
        self.post("/api/conv/edit", {"id": self.cid, "selection": {"main": main, "refs": list(refs)}})

    def test_payload_and_live_files(self):
        self.choose()
        self.chat("第一句")
        body = self.sent()
        self.assertIs(body["truncate"], False)
        self.assertIs(body["shift"], False)
        self.assertEqual(body["options"]["num_ctx"], 16384)
        self.assertIn("先提問再等使用者選擇", body["messages"][0]["content"])
        self.assertIn("我的筆記", body["messages"][0]["content"])
        self.put("kit/ad/SKILL.cn.md", "更新後的規則")
        self.chat("第二句")
        body = self.sent()
        self.assertIn("更新後的規則", body["messages"][0]["content"])
        self.assertEqual([m["role"] for m in body["messages"]], ["system", "user", "assistant", "user"])

    def test_once_file_only_sent_once(self):
        self.chat("看這份", ["cases/x/small.md"])
        self.assertIn("一小篇範例", self.sent()["messages"][-1]["content"])
        self.chat("下一句")
        self.assertNotIn("一小篇範例", json.dumps(self.sent(), ensure_ascii=False))
        self.assertEqual(self.conv()["messages"][0], {"role": "user", "text": "看這份", "once": ["cases/x/small.md"]})

    def test_thinking_not_sent_back(self):
        self.fake.script = lambda b: iter([{"message": {"thinking": "暗想"}}, *say("答")])
        self.assertEqual([r["t"] for r in self.chat("問")], ["think", "delta", "done"])
        self.chat("再問")
        self.assertNotIn("暗想", json.dumps(self.sent(), ensure_ascii=False))

    def test_over_limit_not_sent(self):
        self.choose(refs=["kit/ad/references/big.md"])
        rows = self.chat("問")
        self.assertEqual((rows[-1]["t"], rows[-1]["code"]), ("error", "context_full"))
        self.assertFalse([p for p, _ in self.fake.seen if p == "/api/chat"])
        self.assertEqual(self.conv()["messages"], [])

    def test_ollama_refuses(self):
        self.fake.script = lambda b: (400, "the input length exceeds the context length")
        self.assertEqual(self.chat("問")[-1]["code"], "context_full")
        self.fake.script = lambda b: (500, "boom")
        self.assertIn("boom", self.chat("問")[-1]["message"])
        self.assertEqual(self.conv()["messages"], [])

    def test_offline(self):
        self.desk.ollama.port = 1
        self.assertEqual(self.chat("問")[-1]["code"], "offline")
        self.assertFalse(json.loads(self.request("GET", "/api/models")[1])["online"])

    def test_missing_file(self):
        self.choose()
        (self.root / "notes/mine.md").unlink()
        self.assertIn("notes/mine.md", self.chat("問")[-1]["message"])

    def test_calibration(self):
        self.put("notes/mine.md", "我的筆記" * 100)
        self.choose()
        raw = self.post("/api/assemble", {"id": self.cid, "text": "問"})["raw"]
        self.assertGreater(raw, 300)
        self.fake.script = lambda b: say("答", prompt=round(raw * 1.2))
        self.chat("問")
        self.assertAlmostEqual(self.desk.library.ratio("m"), 1.2, delta=0.01)
        self.fake.script = lambda b: say("答", prompt=3)
        self.chat("問")
        self.assertAlmostEqual(self.desk.library.ratio("m"), 1.2, delta=0.01)

    def test_stop_keeps_partial(self):
        for first in (True, False):  # 已經開始寫，以及模型還在載入
            with self.subTest(first=first):
                gate = threading.Event()

                def slow(body):
                    if first:
                        yield {"message": {"content": "寫到一半"}}
                    gate.wait(10)
                    yield from say("後半")

                self.fake.script, out = slow, []
                before = len(self.conv()["messages"])
                t = threading.Thread(target=lambda: out.extend(self.chat("問")))
                t.start()
                time.sleep(0.5)
                start = time.time()
                self.post("/api/stop", {"id": self.cid})
                t.join(5)
                self.assertLess(time.time() - start, 3)
                gate.set()
                msgs = self.conv()["messages"][before:]
                if first:
                    self.assertEqual((msgs[1]["text"], msgs[1]["stopped"]), ("寫到一半", True))
                else:
                    self.assertEqual((msgs, out[-1]["t"]), ([], "empty"))
                self.assertEqual(self.desk.active, {})

    def test_undo(self):
        self.chat("一")
        self.chat("二", ["notes/mine.md"])
        r = self.post("/api/conv/undo", {"id": self.cid})
        self.assertEqual((r["text"], r["once"], len(r["conv"]["messages"])), ("二", ["notes/mine.md"], 2))

    def test_delete_goes_to_trash(self):
        self.post("/api/conv/delete", {"id": self.cid})
        self.assertTrue((self.data / "deleted" / f"{self.cid}.json").exists())

    def test_suggest(self):
        self.post("/api/sets/save", {"name": "廣告組", "main": "kit/ad/SKILL.md", "refs": []})
        self.fake.script = lambda b: say(json.dumps({"choice": b["format"]["properties"]["choice"]["enum"][0], "reason": "適合"}))
        r = self.post("/api/suggest", {"text": "拍廣告"})
        self.assertEqual((r["kind"], r["name"]), ("set", "廣告組"))
        self.fake.script = lambda b: say("不是 JSON")
        self.post("/api/suggest", {"text": "拍廣告"}, ok=False)


def jpeg(width, height, tail=b""):
    """只有檔頭的 JPEG，足夠讓程式讀出寬高。"""
    frame = b"\xff\xc0\x00\x11\x08" + height.to_bytes(2, "big") + width.to_bytes(2, "big") + b"\x03" + bytes(9)
    return b"\xff\xd8\xff\xe0\x00\x04ab" + frame + b"\xff\xd9" + tail


class VisionTests(Base):
    def setUp(self):
        super().setUp()
        self.post("/api/settings", {"vision_model": "eye"})
        self.fake.script = lambda b: say("```\n紅色的氣球\n```", prompt=900) if b["model"] == "eye" else say("成稿")
        self.pic = self.upload(jpeg(640, 480))["id"]

    def upload(self, raw, ok=True):
        return self.post("/api/image", {"data": base64.b64encode(raw).decode()}, ok)

    def show(self, text="", images=None, **extra):
        body = {"id": self.cid, "text": text, "images": images or [self.pic], **extra}
        return [json.loads(x) for x in self.request("POST", "/api/chat", body)[1].splitlines()]

    def asked(self):
        return [b for p, b in self.fake.seen if p == "/api/chat"]

    def test_store(self):
        raw = jpeg(640, 480)
        self.assertEqual(self.upload(raw), {"id": self.pic, "w": 640, "h": 480})  # 同一張只存一份
        self.assertEqual(len(list((self.data / "images").iterdir())), 1)
        self.assertEqual(self.request("GET", "/api/image?id=" + self.pic), (200, raw))
        for bad in (b"<svg onload=1>", b"\x89PNG\r\n", b"", b"\xff\xd8\xff", b"\xff\xd8\xff" + b"\xff" * 50):
            self.upload(bad, ok=False)
        self.post("/api/image", {"data": "不是 base64"}, ok=False)
        for bad in ("../library", "0" * 24, "", "../../x.jpg"):
            self.assertEqual(self.request("GET", "/api/image?id=" + bad)[0], 400)

    def test_look_then_write(self):
        self.post("/api/conv/edit", {"id": self.cid, "selection": {"main": "kit/ad/SKILL.cn.md", "refs": []}})
        rows = self.show("寫成影片提示詞", once=["notes/mine.md"], handoff=True)
        self.assertEqual([(r["t"], r.get("model")) for r in rows],
                         [("stage", "eye"), ("seen", None), ("stage", "m"), ("delta", None), ("done", None)])
        eye, writer = self.asked()
        self.assertEqual((eye["model"], eye["options"]["num_ctx"], eye["keep_alive"]), ("eye", 12288, 0))
        self.assertEqual(eye["messages"][1]["images"], [base64.b64encode(jpeg(640, 480)).decode()])
        self.assertNotIn("先提問", json.dumps(eye, ensure_ascii=False))  # 看圖模型拿不到主技能
        self.assertNotIn("我的筆記", json.dumps(eye, ensure_ascii=False))
        self.assertEqual((writer["model"], writer["options"]["num_ctx"]), ("m", 16384))
        self.assertNotIn("images", json.dumps(writer))
        self.assertNotIn("keep_alive", writer)
        self.assertIn("先提問", writer["messages"][0]["content"])
        for word in ("紅色的氣球", "寫成影片提示詞", "我的筆記"):
            self.assertIn(word, writer["messages"][-1]["content"])
        q, a = self.conv()["messages"]
        self.assertEqual((q["text"], q["images"], a["text"], a["model"]), ("寫成影片提示詞", [{"id": self.pic, "w": 640, "h": 480}], "成稿", "m"))
        self.assertIn("紅色的氣球", q["vision"]["text"])
        self.chat("再改一下")  # 下一句只帶文字分析
        self.assertEqual(self.sent()["model"], "m")
        self.assertNotIn("images", json.dumps(self.sent()))
        self.assertIn("紅色的氣球", self.sent()["messages"][1]["content"])

    def test_look_only(self):
        for extra in ({"text": "", "handoff": True}, {"text": "招牌寫什麼", "handoff": False}):
            with self.subTest(extra):
                before = len(self.asked())
                rows = self.show(**extra)
                self.assertEqual([r["t"] for r in rows], ["stage", "delta", "done"])
                self.assertEqual([b["model"] for b in self.asked()[before:]], ["eye"])
                self.assertNotIn("keep_alive", self.asked()[-1])  # 可能還要看下一張
        rules = [b["messages"][0]["content"] for b in self.asked()]
        self.assertEqual(["只回答" in r for r in rules], [False, True])  # 沒有問題才寫完整描述
        q, a = self.conv()["messages"][:2]
        self.assertEqual((q["text"], a["looked"], a["model"], self.conv()["title"]), ("", True, "eye", "圖片分析"))
        self.chat("依照圖片寫")
        self.assertEqual(self.sent()["model"], "m")
        self.assertIn("紅色的氣球", self.sent()["messages"][2]["content"])

    def test_guide(self):
        self.show(guide="notes/mine.md")
        self.assertIn("我的筆記", self.sent()["messages"][0]["content"])
        self.assertIn("沒有.md", self.show(guide="沒有.md")[-1]["message"])

    def test_same_model_keeps_context(self):
        self.post("/api/settings", {"model": "eye"})
        self.show("寫", handoff=True)
        self.assertEqual([b["options"]["num_ctx"] for b in self.asked()], [16384, 16384])
        self.assertNotIn("keep_alive", self.asked()[0])

    def test_refused_before_loading(self):
        self.assertIn("4", self.show(images=[self.pic] * 5)[-1]["message"])
        self.assertEqual(self.show(images=["0" * 24])[-1]["t"], "error")
        big = [self.upload(jpeg(1264, 1264, bytes([n])))["id"] for n in range(4)]
        self.post("/api/settings", {"vision_ctx": 8192})
        self.assertEqual(self.show(images=big)[-1]["code"], "context_full")
        self.post("/api/conv/edit", {"id": self.cid, "selection": {"main": None, "refs": ["kit/ad/references/big.md"]}})
        self.assertEqual(self.show("寫", handoff=True)[-1]["code"], "context_full")  # 寫不下就不先看圖
        self.post("/api/settings", {"vision_model": "m"})
        self.assertIn("看不懂圖片", self.show()[-1]["message"])
        self.post("/api/settings", {"vision_model": ""})
        self.assertEqual(self.show()[-1]["t"], "error")
        self.assertEqual((self.asked(), self.conv()["messages"], self.desk.active), ([], [], {}))

    def test_analysis_survives_failed_writing(self):
        good = self.fake.script
        self.fake.script = lambda b: good(b) if b["model"] == "eye" else (500, "boom")
        self.assertIn("boom", self.show("寫", handoff=True)[-1]["message"])
        q, a = self.conv()["messages"]
        self.assertEqual((q["text"], a["looked"], "vision" in q), ("寫", True, False))
        self.assertIn("紅色的氣球", a["text"])

    def test_stop_while_writer_loads(self):
        gate, reached, good, out = threading.Event(), threading.Event(), self.fake.script, []

        def slow(b):
            reached.set()
            gate.wait(10)
            yield from say("太晚")

        self.fake.script = lambda b: good(b) if b["model"] == "eye" else slow(b)
        t = threading.Thread(target=lambda: out.extend(self.show("寫", handoff=True)))
        t.start()
        self.assertTrue(reached.wait(5))
        self.post("/api/stop", {"id": self.cid})
        t.join(5)
        gate.set()
        self.assertFalse(t.is_alive())
        self.assertEqual((out[-1]["t"], out[-1]["stopped"]), ("done", True))
        self.assertIn("紅色的氣球", self.conv()["messages"][1]["text"])

    def test_usage(self):
        ask = lambda **b: self.post("/api/assemble", {"id": self.cid, "images": [{"w": 1024, "h": 1024}], **b})
        only = ask(text="", handoff=True)
        self.assertEqual([p["kind"] for p in only["parts"]], ["rules", "image", "input"])
        self.assertEqual((only["parts"][1]["tokens"], only["limit"]), (1054, 10288))
        small, big = (self.post("/api/assemble", {"id": self.cid, "images": [{"w": w, "h": h}]})["parts"][1]["tokens"] for w, h in ((160, 96), (1600, 1000)))
        self.assertEqual((small, big), (1054, 1566))  # 小圖會先被放大，用量不會更少
        both = ask(text="寫", handoff=True)
        self.assertEqual(([p["kind"] for p in both["parts"]], both["limit"]), (["rules", "image", "input"], 13884))
        self.assertNotIn("image", [p["kind"] for p in self.post("/api/assemble", {"id": self.cid, "text": "寫"})["parts"]])

    def test_undo_returns_images(self):
        self.show("寫", handoff=True)
        self.assertEqual(self.post("/api/conv/undo", {"id": self.cid})["images"], [{"id": self.pic, "w": 640, "h": 480}])

    def test_card_uses_analysis_but_not_as_draft(self):
        self.show("寫", handoff=True)
        self.show()
        for n in range(2):
            self.chat(f"問{n}")
        self.fake.script = lambda b: say("## 素材與編號\n- 圖1")
        raw = self.request("POST", "/api/card", {"id": self.cid})[1]
        self.assertIn("紅色的氣球", self.sent()["messages"][1]["content"])
        self.assertNotIn(LATEST_DRAFT, json.loads(raw.splitlines()[-1])["card"])


class TranslateTests(Base):
    def run_it(self, ident="cases/guide.md"):
        raw = self.request("POST", "/api/translate", {"id": ident})[1]
        return [json.loads(x) for x in raw.splitlines()]

    def result(self, rows):
        return "".join(r["text"] for r in rows if r["t"] == "piece")

    def save(self, ok=True, **changes):
        return self.post("/api/translate/save", {"id": "cases/guide.md", "folder": "", "name": "guide_中文.md", "text": "譯文", **changes}, ok)

    @staticmethod
    def echo(body):
        """把原文加上標記當成譯文，用來確認每一段都有送出去、順序沒亂。"""
        inner = body["messages"][1]["content"].removeprefix("<原文>\n").removesuffix("\n</原文>")
        return say(inner.replace("word", "字"))

    def test_split_keeps_everything(self):
        code = "```text\n" + "a line of prompt text\n" * 200 + "```\n"
        text = "---\nname: x\ndescription: y\n---\n\n# A\n\npara one\nstill one\n\n\n" + code + "\n## B\n\n" + "很長的一句，" * 400 + "\n\n~~~\nshort\n\n```\n~~~\ntail"
        for limit in (50, 200, 1500):
            pieces = split_text(text, limit)
            self.assertEqual("".join(t for _, t in pieces), text)
            for kind, t in pieces:
                if kind == "text":
                    self.assertLessEqual(estimate_tokens(t), limit)
        self.assertEqual(pieces[0], ("front", "---\nname: x\ndescription: y\n---\n"))
        # 太長的程式碼區塊只翻裡面，圍欄由程式照抄
        kept = [t for k, t in split_text(text, 200) if k == "keep" and t.strip()]
        self.assertEqual(kept, ["```text\n", "```\n"])
        self.assertEqual(split_text("```\n沒有結尾" + "字" * 900, 200)[0], ("keep", "```\n"))

    def test_tidy(self):
        self.assertEqual(tidy("\nhello\n\n", "```markdown\n你好\n```"), "\n你好\n\n")
        self.assertEqual(tidy("```\nhi\n```\n", "```\n嗨\n```"), "```\n嗨\n```\n")
        self.assertEqual(tidy("hi", "<原文>\n嗨\n</原文>"), "嗨")
        self.assertEqual(tidy("  - a\n", "  - 甲"), "  - 甲\n")

    def test_pieces_in_order_and_request(self):
        body = "".join(f"## part {n}\n\n" + "word " * 700 + "\n\n" for n in range(6))
        self.put("cases/guide.md", body)
        self.fake.script = self.echo
        rows = self.run_it()
        self.assertEqual(self.result(rows), body.replace("word", "字"))
        stages = [r for r in rows if r["t"] == "stage"]
        self.assertGreater(len(stages), 2)
        self.assertEqual([r["at"] for r in stages], sorted(r["at"] for r in stages))
        self.assertEqual({k: rows[-1][k] for k in ("t", "stopped", "doubt")}, {"t": "done", "stopped": False, "doubt": []})
        sent = self.sent()
        self.assertEqual((sent["model"], sent["think"], sent["options"]["num_ctx"]), ("m", False, 16384))
        self.assertEqual((self.root / "cases/guide.md").read_text(encoding="utf-8"), body)
        self.assertEqual(self.conv()["messages"], [])  # 不會混進對話

    def test_front_matter_protected(self):
        self.fake.script = lambda b: say("---\n名稱: 廣告\n---") if "設定區塊" in b["messages"][0]["content"] else say("# 廣告\n先問")
        rows = self.run_it("kit/ad/SKILL.md")
        self.assertEqual(front_matter(self.result(rows)), {"name": "ad", "description": "Make ads quickly"})
        self.assertEqual(rows[-1]["doubt"], [1])
        self.fake.script = lambda b: say("---\nname: ad\ndescription: 做廣告\n---") if "設定區塊" in b["messages"][0]["content"] else say("# 廣告\n先問", reason="length")
        rows = self.run_it("kit/ad/SKILL.md")
        self.assertEqual(self.result(rows), "---\nname: ad\ndescription: 做廣告\n---\n# 廣告\n先問")
        self.assertEqual(rows[-1]["doubt"], [2])

    def test_problems(self):
        self.put("cases/guide.md", " \n")
        self.assertEqual(self.run_it()[-1]["t"], "error")
        self.assertEqual(self.run_it("../x.md")[-1]["t"], "error")
        self.put("cases/guide.md", "hello")
        self.fake.script = lambda b: (500, "boom")
        self.assertIn("boom", self.run_it()[-1]["message"])
        self.assertEqual(self.desk.active, {})

    def test_stop(self):
        gate = threading.Event()

        def slow(body):
            yield {"message": {"content": "前半"}}
            gate.wait(5)
            yield {"message": {"content": "後半"}}

        self.fake.script = slow
        rows = []
        t = threading.Thread(target=lambda: rows.extend(self.run_it()))
        t.start()
        while not (self.desk.active.get("translate") or {}).get("sock"):
            time.sleep(0.01)
        time.sleep(0.2)
        self.assertEqual(self.run_it()[-1]["t"], "error")  # 同時只翻一份
        self.post("/api/stop", {"id": "translate"})
        t.join(5)
        gate.set()
        self.assertEqual(self.result(rows), "前半")
        self.assertTrue(rows[-1]["stopped"])
        self.assertEqual(self.desk.active, {})

    def test_save_defaults(self):
        info = json.loads(self.request("GET", "/api/file?id=kit/ad/SKILL.md")[1])
        self.assertEqual((Path(info["folder"]), info["translated"]), (self.root.resolve() / "kit" / "ad", "SKILL_中文.md"))
        self.post("/api/classify", {"ids": ["cases/guide.md"], "type": "skill", "tags": ["看圖"]})
        state = self.save(folder=str(self.root / "cases"))
        self.assertEqual(Path(state["saved"]).read_text(encoding="utf-8"), "譯文\n")
        items = {i["id"]: i for i in state["items"]}
        new = items["cases/guide_中文.md"]
        self.assertEqual((new["type"], new["tags"], new["lang"]), ("skill", ["看圖"], "繁中"))
        self.assertEqual(sorted(new["variants"]), ["cases/guide.md", "cases/guide_中文.md"])
        self.assertEqual((self.root / "cases/guide.md").read_text(encoding="utf-8"), "指引")

    def test_translated_skill_stays_skill(self):
        self.save(id="kit/ad/SKILL.md", name="SKILL_中文.md", text="---\nname: ad\ndescription: 廣告\n---\n字")
        self.save(id="kit/README.md", name="README_中文")
        items = self.desk.library.items
        self.assertEqual((items["kit/ad/SKILL_中文.md"]["type"], items["kit/README_中文.md"]["type"]), ("skill", "hidden"))
        self.assertEqual(len(items["kit/ad/SKILL.md"]["variants"]), 3)
        # 本來就叫「某某_中文」、沒有原文的檔案照舊自成一份
        self.put("cases/畫家_中文.md", "畫")
        self.desk.library.scan()
        self.assertEqual((items := self.desk.library.items)["cases/畫家_中文.md"]["variants"], [])
        self.assertEqual(items["cases/畫家_中文.md"]["lang"], "中文")

    def test_save_overwrite_needs_consent(self):
        self.save()
        self.assertEqual(self.save(False, text="新")["code"], "exists")
        self.assertEqual((self.root / "cases/guide_中文.md").read_text(encoding="utf-8"), "譯文\n")
        self.save(text="新", overwrite=True)
        self.assertEqual((self.root / "cases/guide_中文.md").read_text(encoding="utf-8"), "新\n")

    def test_save_refused(self):
        before = sorted(self.root.parent.rglob("*.md"))
        bad = [{"name": n} for n in ("", "../x.md", "a/b.md", "a\\b.md", "c:x.md", "x?.md", "con.md", "x.")]
        bad += [{"folder": f} for f in ("..", str(self.root.parent), "C:\\Windows", ".git", "PromptDesk", "kit/node_modules")]
        bad += [{"text": " "}, {"id": "nope.md"}, {"name": "guide.md", "overwrite": True}, {"name": "GUIDE.md", "overwrite": True}]
        for change in bad:
            with self.subTest(change):
                self.assertNotEqual(self.save(False, **change).get("code"), "exists")
        self.assertEqual(sorted(self.root.parent.rglob("*.md")), before)
        self.assertEqual((self.root / "cases/guide.md").read_text(encoding="utf-8"), "指引")

    def test_save_elsewhere(self):
        state = self.save(folder="譯文/新的", name="甲.py")
        self.assertEqual(Path(state["saved"]), self.root.resolve() / "譯文" / "新的" / "甲.py.md")
        self.assertIn("譯文/新的/甲.py.md", self.desk.library.items)


GALLERY = "# Gallery\n\nintro text that is long enough to count as a section of its own.\n\n## Ads\n\n" + "".join(
    f"""### {n}. {title}

<a href="https://x.test/p"><img src="https://x.test/i.jpg" /></a>

<details>
<summary><strong>Prompt</strong> — {prompt[:20]}…</summary>

~~~~text
{prompt}
# not a heading
{"filler words to make this file large. " * 60}
~~~~

</details>

**Source:** [@me](https://x.test/{n}) · 15s · 16:9

---
"""
    for n, (title, prompt) in enumerate((("Luxury Watch", "A luxury watch on black steel."), ("Red Balloon", "One red balloon drifts over a clock tower by the sea."),
                                         ("Rain Walk", "Neon street in the rain, rendered in blue."), ("Rain Walk", "A second rainy walk with an umbrella.")), 1))


class DatabaseTests(Base):
    def setUp(self):
        super().setUp()
        self.put("lib/GALLERY.md", GALLERY)
        self.put("lib/GALLERY.zh-CN.md", GALLERY.replace("Luxury Watch", "奢侈腕表广告").replace("Red Balloon", "红气球与钟楼"))
        self.put("lib/data/cases.json", json.dumps({"seen": ["a"], "cases": [
            {"title": "4. Red Balloon", "prompt": "One red balloon drifts over a clock tower by the sea.\n# not a heading\n" + "filler words to make this file large. " * 60, "category": "Story"},
            {"title": "x", "title_i18n": {"zh-Hant": "廚房裡的貓", "en": "Cat in a kitchen"}, "prompt": "A cat makes toast.", "category": "UGC", "duration": 15, "original_url": "javascript:alert(1)", "url": "https://x.test/cat"},
            {"title": "只有標題", "prompt": None},
            *({"title": f"Case {n}", "prompt": f"Plain example number {n}.", "description": "about zebras" if n == 3 else ""} for n in range(6)),
        ]}, ensure_ascii=False))
        self.put("lib/package.json", json.dumps({"name": "x", "deps": [{"a": 1}] * 9}))
        self.put("lib/INDEX.md", "# 目錄\n\n共 99 條\n\n" + "".join(f"## 類別{k}\n\n" + "".join(f"- [Case {n}](https://x.test/{n}) 說明說明說明說明\n" for n in range(120)) + "\n" for k in range(4)))
        self.put("lib/scenes.txt", "\n".join(f"#場景：{p}的第{n}個角落、暖色側光、地面反光" for p in ("茶館", "鐘樓", "雪地", "車站") for n in range(120)))
        self.desk.library.scan()
        # 測試檔案不夠大，不會自動歸為資料庫
        self.desk.library.classify([f"lib/{n}" for n in ("GALLERY.md", "GALLERY.zh-CN.md", "scenes.txt", "INDEX.md")], "database", None)

    def find(self, q="", **more):
        return self.post("/api/search", {"q": q, **more})

    def titles(self, *a, **k):
        return [r["title"] for r in self.find(*a, **k)["results"]]

    def test_fold(self):
        self.assertEqual(fold("Red ＡＢ１"), "red ab1")
        text = "紅氣球 😀 鐘樓"
        self.assertEqual(len(fold(text)), len(text))
        if sys.platform == "win32":
            self.assertEqual(fold("紅氣球鐘樓"), "红气球钟楼")

    def test_what_is_scanned(self):
        items = self.desk.library.items
        self.assertNotIn("lib/package.json", items)
        case = items["lib/data/cases.json"]
        self.assertEqual((case["type"], case["count"], case["pickable"]), ("database", 8, False))
        self.post("/api/classify", {"ids": ["lib/data/cases.json"], "type": "skill"})
        self.assertEqual(self.desk.library.items["lib/data/cases.json"]["type"], "database")  # 資料檔不能當技能
        self.assertEqual(parse("lib/INDEX.md", (self.root / "lib/INDEX.md").read_text(encoding="utf-8"), estimate_tokens), [])

    def test_find_across_scripts_and_merge(self):
        if sys.platform == "win32":
            hits = self.find("紅氣球 鐘樓")["results"]
            self.assertEqual(hits[0]["title"], "红气球与钟楼")
        # 圖庫中英兩版和 JSON 是同一則，只出現一次，英文標題也找得到
        self.assertEqual([t for t in self.titles("red balloon") if "alloon" in t or "气球" in t], ["红气球与钟楼"])
        self.assertEqual(self.titles("貓"), ["廚房裡的貓"])
        self.assertEqual(self.titles("zebra"), ["Case 3"])
        self.assertEqual(self.find("絕對沒有這個詞")["total"], 0)

    def test_every_part_counts(self):
        self.assertEqual(self.titles("鐘樓 第7個")[0], "場景：鐘樓的第7個角落、暖色側光、地面反光")

    def test_snippet_marks_words_only(self):
        hit = next(r for r in self.find("red")["results"] if r["title"] == "红气球与钟楼")
        self.assertIn(["red", True], hit["snippet"])
        rain = next(r for r in self.find("rain red")["results"] if r["title"] == "Rain Walk")
        self.assertEqual([t for t, on in rain["snippet"] if on and t.lower() == "red"], [])  # rendered 不算

    def test_concepts(self):
        got = self.find("手錶", concepts=[{"word": "手錶", "also": ["luxury watch"]}])["results"]
        self.assertEqual(got[0]["title"], "奢侈腕表广告")
        self.post("/api/search", {"q": "x", "concepts": [{"word": " ", "also": []}]}, False)

    def test_browse_and_pages(self):
        first = self.find(scope="lib")
        self.assertEqual((len(first["results"]), first["counts"]["lib"]), (30, first["total"]))
        second = self.find(scope="lib", offset=30)
        self.assertFalse({r["id"] for r in first["results"]} & {r["id"] for r in second["results"]})
        self.assertEqual(self.find(scope="lib/data/cases.json")["total"], 7)  # 有一則併進圖庫
        ids = [e.id for e in self.desk.library.index.entries]
        self.assertEqual(len(ids), len(set(ids)))
        for ident in ids[::9]:
            self.assertTrue(self.desk.library.read(ident).strip())

    def test_entry_content(self):
        file = json.loads(self.request("GET", "/api/file?id=lib/GALLERY.md::Rain%20Walk%20(2)")[1])
        self.assertTrue(file["body"].startswith("A second rainy walk"))
        self.assertIn("# not a heading", file["body"])
        self.assertIn("15s · 16:9", file["text"])
        for junk in ("<img", "<summary", "https://", "~~~~"):
            self.assertNotIn(junk, file["text"])
        self.assertEqual((file["url"], file["translated"], Path(file["folder"]).name), ("https://x.test/4", "Rain Walk (2)_中文.md", "lib"))
        cat = next(r for r in self.find("貓")["results"])
        file = json.loads(self.request("GET", "/api/file?id=" + quote(cat["id"]))[1])
        self.assertEqual(Path(file["folder"]), self.root / "lib" / "data")  # 譯文預設存在原文旁邊
        self.assertEqual(cat["url"], "https://x.test/cat")  # 只接受網址，不接受 javascript:
        self.assertIn("時長：15", self.desk.library.read(cat["id"]))
        self.assertEqual(self.request("GET", "/api/file?id=lib/GALLERY.md::nope")[0], 400)

    def test_used_in_conversation(self):
        ref, once = "lib/GALLERY.md::Red Balloon", "lib/data/cases.json::廚房裡的貓"
        self.post("/api/conv/edit", {"id": self.cid, "selection": {"main": None, "refs": [ref]}})
        self.chat("寫一支", [once])
        system, user = self.sent()["messages"]
        self.assertIn(f'<file role="資料庫範例" path="{ref}">', system["content"])
        self.assertIn("One red balloon", system["content"])
        self.assertNotIn("luxury watch", system["content"].lower())  # 只送選中的那一則
        self.assertIn("A cat makes toast.", user["content"])
        self.post("/api/sets/save", {"name": "氣球", "main": None, "refs": [ref]})
        state = json.loads(self.request("GET", "/api/state")[1])
        self.assertEqual(state["entries"][ref]["title"], "Red Balloon")
        self.put("lib/GALLERY.md", GALLERY.replace("Red Balloon", "Renamed"))
        self.assertEqual(json.loads(self.request("GET", "/api/state")[1])["entries"], {})
        self.assertIn("Red Balloon", self.chat("再寫")[-1]["message"])  # 不見了要說，不能默默少送

    def test_updates_without_rescan(self):
        self.find("x")
        self.put("lib/GALLERY.md", GALLERY + "### 9. Fresh Walrus\n\nA walrus plays the trumpet on an ice floe at dawn.\n")
        self.assertEqual(self.titles("walrus"), ["Fresh Walrus"])
        self.post("/api/classify", {"ids": ["lib/GALLERY.md"], "type": "hidden"})
        self.assertEqual(self.titles("walrus"), [])

    def test_save_entry_translation(self):
        for ident, name in (("lib/GALLERY.md::Luxury Watch", "錶_中文"), ("lib/data/cases.json::廚房裡的貓", "貓_中文")):
            saved = Path(self.post("/api/translate/save", {"id": ident, "folder": "", "name": name, "text": "譯文"})["saved"])
            self.assertEqual((saved.suffix, saved.parent.name), (".md", "lib" if "錶" in name else "data"))

    def test_model_terms(self):
        self.fake.script = lambda b: say('{"concepts":[{"word":"口紅","also":["lipstick"," ","lipstick"]},{"word":"","also":[]}]}')
        self.assertEqual(self.post("/api/search/terms", {"text": "口紅廣告"})["concepts"], [{"word": "口紅", "also": ["lipstick"]}])
        self.assertEqual((self.sent()["think"], self.sent()["options"]["num_ctx"]), (False, 16384))
        self.post("/api/search/terms", {"text": " "}, False)
        for bad in ("不是 JSON", '{"concepts":[]}', '{"concepts":[1]}'):
            self.fake.script = lambda b, bad=bad: say(bad)
            self.post("/api/search/terms", {"text": "x"}, False)
        self.assertEqual(self.desk.active, {})

    def test_stop_short_questions(self):
        for path, key in (("/api/search/terms", "search"), ("/api/suggest", "suggest")):
            with self.subTest(path=path):
                gate, out = threading.Event(), []

                def slow(body):
                    yield {"message": {"content": '{"con'}}
                    gate.wait(5)

                self.fake.script = slow
                self.post("/api/sets/save", {"name": "甲", "main": None, "refs": ["lib/GALLERY.md::Luxury Watch"]})
                t = threading.Thread(target=lambda: out.append(self.post(path, {"text": "找"}, False)))
                t.start()
                end = time.time() + 5
                while not self.desk.active.get(key, {}).get("sock") and time.time() < end:
                    time.sleep(0.01)
                time.sleep(0.05)
                self.post("/api/stop", {"id": key})
                t.join(5)
                gate.set()
                self.assertIn("已停止", json.dumps(out, ensure_ascii=False))
                self.assertEqual(self.desk.active, {})

    def test_locked_file_is_retried(self):
        real, fails = library.os.replace, [2]

        def flaky(a, b):
            if fails[0]:
                fails[0] -= 1
                raise PermissionError(13, "locked")
            real(a, b)

        library.os.replace = flaky
        self.addCleanup(setattr, library.os, "replace", real)
        self.assertEqual(self.chat("鎖住也要存到")[-1]["t"], "done")
        self.assertEqual(len(self.conv()["messages"]), 2)


class DocTests(Base):
    PLAY = {"name": "劇本.txt", "text": "第一場\r\n茶館，雨。\r\n"}

    def send(self, text, docs=(), **more):
        raw = self.request("POST", "/api/chat", {"id": self.cid, "text": text, "docs": list(docs), **more})[1]
        return [json.loads(x) for x in raw.splitlines()]

    def usage(self, docs=(), **more):
        return self.post("/api/assemble", {"id": self.cid, "text": "問", "docs": list(docs), "full": True, **more})

    def test_stays_in_conversation(self):
        u = self.usage([self.PLAY])
        self.assertEqual([p["label"] for p in u["parts"] if p["kind"] == "doc"], ["劇本.txt"])
        self.assertFalse((self.data / "docs").exists())  # 還沒送出就不寫進硬碟
        self.send("總共幾場？", [self.PLAY])
        system, user = self.sent()["messages"]
        self.assertIn('<file role="附件" path="劇本.txt">\n第一場\n茶館，雨。\n</file>', system["content"])
        self.assertEqual(user["content"], "（附上文件：劇本.txt）\n總共幾場？")
        self.send("那第一場呢？")  # 不用再附，內容仍在，而且只有一份
        body = json.dumps(self.sent()["messages"], ensure_ascii=False)
        self.assertEqual(body.count("茶館，雨。"), 1)
        doc = self.conv()["docs"][0]
        self.assertEqual(self.conv()["messages"][0]["docs"], [doc])
        self.assertEqual(json.loads(self.request("GET", "/api/doc?id=" + doc["id"])[1])["text"], "第一場\n茶館，雨。")

    def test_only_document(self):
        self.assertEqual(self.send("", [self.PLAY])[-1]["t"], "done")
        self.assertEqual(self.sent()["messages"][-1]["content"], "（附上文件：劇本.txt）")
        self.assertEqual(self.conv()["title"], "劇本.txt")

    def test_remove_and_attach_again(self):
        self.send("看", [self.PLAY])
        doc = self.conv()["docs"][0]
        self.assertEqual(self.post("/api/conv/edit", {"id": self.cid, "docs": []})["docs"], [])
        self.send("還記得嗎？")
        body = json.dumps(self.sent()["messages"], ensure_ascii=False)
        self.assertNotIn("茶館，雨。", body)
        self.assertIn("曾附上文件，現在已不提供內容：劇本.txt", body)
        self.post("/api/conv/edit", {"id": self.cid, "docs": [doc["id"]]})  # 這裡只能移除，不能憑空加
        self.assertEqual(self.conv()["docs"], [])
        self.send("再看一次", [{"id": doc["id"], "name": "劇本.txt"}])
        self.assertIn("茶館，雨。", self.sent()["messages"][0]["content"])

    def test_new_version_replaces_old_and_undo_restores(self):
        self.send("看", [self.PLAY])
        old = self.conv()["docs"]
        self.send("改好了", [{"name": "劇本.txt", "text": "第一場 車站，雪。"}])
        messages = self.sent()["messages"]
        self.assertIn("車站，雪。", messages[0]["content"])
        self.assertNotIn("茶館，雨。", messages[0]["content"])
        self.assertIn("附上文件的舊版，之後已更新：劇本.txt", messages[1]["content"])
        back = self.post("/api/conv/undo", {"id": self.cid})
        self.assertEqual((back["conv"]["docs"], [d["name"] for d in back["docs"]]), (old, ["劇本.txt"]))
        back = self.post("/api/conv/undo", {"id": self.cid})
        self.assertEqual((back["conv"]["docs"], back["docs"]), ([], old))

    def test_card_and_new_conversation(self):
        self.send("看", [self.PLAY])
        for n in range(3):
            self.send(f"第{n}句")
        self.fake.script = lambda b: say("## 目標\n拍茶館")
        self.request("POST", "/api/card", {"id": self.cid})
        asked = self.sent()["messages"][-1]["content"]
        self.assertIn("（附上文件：劇本.txt）", asked)
        self.assertNotIn("茶館，雨。", asked)  # 附件會繼續送出，不用濃縮進交接卡
        self.post("/api/conv/edit", {"id": self.cid, "card": "卡", "card_upto": 4})
        self.assertIn("茶館，雨。", self.usage()["messages"][0]["content"])
        self.assertEqual(self.post("/api/conv/new", {"from": self.cid})["docs"], self.conv()["docs"])
        self.assertEqual(self.post("/api/conv/new", {})["docs"], [])

    def test_old_conversation_without_docs(self):
        path = self.data / "conversations" / f"{self.cid}.json"
        conv = json.loads(path.read_text(encoding="utf-8"))
        conv.pop("docs")
        path.write_text(json.dumps(conv), encoding="utf-8")
        self.assertEqual(self.send("嗨")[-1]["t"], "done")
        self.send("看", [self.PLAY])
        self.assertEqual(len(self.conv()["docs"]), 1)

    def test_with_images(self):
        self.post("/api/settings", {"vision_model": "eye"})
        pic = self.post("/api/image", {"data": base64.b64encode(jpeg(640, 480)).decode()})["id"]
        look = {"images": [pic], "guide": ""}
        self.send("圖和劇本一樣嗎", [self.PLAY], **look, handoff=False)
        self.assertEqual(self.sent()["model"], "eye")
        self.assertIn("茶館，雨。", self.sent()["messages"][-1]["content"])  # 只看圖時，看圖模型也讀得到
        self.send("寫", [{"name": "b.md", "text": "第二份"}], **look, handoff=True)
        first, last = [b for p, b in self.fake.seen if p == "/api/chat"][-2:]
        self.assertNotIn("第二份", json.dumps(first, ensure_ascii=False))
        self.assertIn("第二份", last["messages"][0]["content"])

    def test_bad_input(self):
        for docs in ([{"name": "a", "text": " \n"}], [{"name": "a", "text": "字" * 300_001}], [{"name": "a", "id": "../x"}],
                     [{"name": "a", "id": "0" * 24}], [{"text": "x"}], "x", [self.PLAY] * 6):
            self.post("/api/assemble", {"id": self.cid, "text": "問", "docs": docs}, False)
        part = self.usage([{"name": 'a"><b>\n.txt', "text": "x"}])["parts"][1]
        self.assertFalse(set('"<>\n') & set(part["label"]))
        rows = self.send("問", [{"name": "big.txt", "text": "字" * 100_000}])
        self.assertEqual(rows[-1]["code"], "context_full")
        self.assertEqual((self.conv()["messages"], self.conv()["docs"]), ([], []))

    def test_lost_file(self):
        self.send("看", [self.PLAY])
        next((self.data / "docs").glob("*.txt")).unlink()
        self.assertEqual(self.usage()["missing"], ["附件「劇本.txt」"])
        self.assertIn("劇本.txt", self.send("繼續")[-1]["message"])


@unittest.skipUnless(shutil.which("ffmpeg"), "需要 ffmpeg")
class VideoTests(Base):
    """用 ffmpeg 現場做一支小影片：前 2 秒鏡頭往右移，後 1 秒固定的另一個畫面。"""

    @classmethod
    def setUpClass(cls):
        t = tempfile.TemporaryDirectory()
        cls.addClassCleanup(t.cleanup)
        cls.file = Path(t.name) / "a.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "mandelbrot=s=960x360:r=12:end_scale=3", "-f", "lavfi", "-i", "smptebars=s=640x360:r=12:d=1",
                        "-filter_complex", "[0]trim=end_frame=1,loop=23:1:0,setpts=N/12/TB,crop=640:360:x='160*t/2':y=0,setsar=1[a];[1]setsar=1[b];[a][b]concat,format=yuv420p",
                        "-c:v", "libx264", "-preset", "ultrafast", "-r", "12", str(cls.file)], check=True)
        cls.raw = cls.file.read_bytes()

    def setUp(self):
        super().setUp()
        self.post("/api/settings", {"vision_model": "eye"})
        self.n = 0

        def script(b):
            if b["model"] != "eye":
                return say("成稿")
            self.n += 1
            return say(f"主體：第{self.n}段，圖1到圖2變亮\n代表畫面：圖2，最亮", prompt=100)

        self.fake.script = script

    def upload(self, raw=None, ident="a" * 24, name="海邊.mp4", kind="application/octet-stream", **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        c.request("POST", f"/api/video?id={ident}&name={quote(name)}", self.raw if raw is None else raw, {"Content-Type": kind, **headers})
        r = c.getresponse()
        out = r.status, json.loads(r.read())
        c.close()
        return out

    def send(self, video, text="", handoff=True, **more):
        raw = self.request("POST", "/api/chat", {"id": self.cid, "text": text, "video": video, "handoff": handoff, **more})[1]
        return [json.loads(x) for x in raw.splitlines()]

    def asked(self):
        return [b for p, b in self.fake.seen if p == "/api/chat"]

    def temp(self):
        return [p.name for p in (self.data / "temp").iterdir()]

    def test_cut_and_measure(self):
        status, v = self.upload()
        self.assertEqual((status, v["name"], v["length"], v["more"]), (200, "海邊.mp4", 3.0, False))
        first, second = v["shots"]
        self.assertEqual((first["start"], first["end"], second["end"]), (0, 2, 3))
        self.assertRegex(first["move"], "^鏡頭往右移動約 (2[0-9])% 個畫面$")
        self.assertIn("固定", second["move"])
        self.assertEqual([len(s["frames"]) for s in v["shots"]], [3, 2])
        self.assertEqual((first["frames"][0]["w"], first["frames"][0]["h"]), (640, 360))
        self.assertTrue(all(s["start"] <= f["t"] < s["end"] for s in v["shots"] for f in s["frames"]))
        self.assertEqual(self.request("GET", "/api/image?id=" + first["frames"][0]["id"])[1][:3], b"\xff\xd8\xff")
        self.assertFalse((self.data / "images").exists())  # 還沒送出就不存截圖
        cut = self.post("/api/video/range", {"id": v["id"], "start": 2.2, "end": 99})
        self.assertEqual([(s["start"], s["end"]) for s in cut["shots"]], [(2.2, 3)])
        self.post("/api/video/range", {"id": v["id"], "start": 2, "end": 1}, ok=False)
        self.assertEqual(self.request("GET", "/api/image?id=" + first["frames"][0]["id"])[0], 400)  # 不再用到的就放掉
        self.post("/api/video/drop", {"id": v["id"]})
        self.assertEqual((self.temp(), self.desk.images.held, self.desk.videos.drafts, self.desk.videos.running), ([], {}, {}, {}))
        self.post("/api/video/range", {"id": v["id"]}, ok=False)

    def test_only_watch(self):
        v = self.upload()[1]
        rows = self.send(v)
        self.assertEqual([r["t"] for r in rows], ["stage", "watch", "shot"] * 2 + ["done"])
        self.assertEqual([(r["n"], r["of"]) for r in rows if r["t"] == "stage"], [(1, 2), (2, 2)])
        self.assertEqual((rows[-1]["prompt_tokens"], rows[-1]["stopped"]), (200, False))
        one = self.asked()[0]
        self.assertEqual([len(m.get("images", [])) for m in one["messages"]], [0, 1, 1, 1, 0])  # 每張截圖自成一則，前面標秒數
        self.assertRegex(one["messages"][1]["content"], r"^圖1，0\.\d 秒$")
        self.assertIn("往右移動", one["messages"][-1]["content"])
        self.assertNotIn("- 運鏡", one["messages"][-1]["content"])  # 量得出來就不讓模型猜
        self.assertNotIn("keep_alive", self.asked()[-1])
        q, a = self.conv()["messages"]
        shots = q["video"]["shots"]
        self.assertEqual((a["looked"], a["model"], self.conv()["title"], shots[0]["key"]), (True, "eye", "海邊.mp4", 1))
        self.assertRegex(shots[0]["text"], r"^主體：第1段，0\.\d 到 1\.0 秒變亮\n代表畫面：1\.0 秒，最亮。$")  # 圖號換成秒數
        for word in ("鏡頭1（0.0–2.0 秒）", "程式量測", "第2段"):
            self.assertIn(word, a["text"])
        self.assertEqual((self.temp(), self.desk.images.held), ([], {}))
        self.assertEqual(len(list((self.data / "images").iterdir())), 5)
        self.chat("改成廣告")  # 之後由寫稿模型接手，只帶文字
        self.assertEqual(self.sent()["model"], "m")
        self.assertNotIn("images", json.dumps(self.sent()))
        self.assertIn("第2段", self.sent()["messages"][2]["content"])

    def test_watch_then_write(self):
        self.post("/api/conv/edit", {"id": self.cid, "selection": {"main": "kit/ad/SKILL.cn.md", "refs": []}})
        rows = self.send(self.upload()[1], "改寫成廣告", docs=[{"name": "產品.txt", "text": "咖啡豆"}])
        self.assertEqual([(r["model"], r.get("n")) for r in rows if r["t"] == "stage"], [("eye", 1), ("eye", 2), ("m", None)])
        *eyes, writer = self.asked()
        self.assertEqual([b.get("keep_alive") for b in eyes], [None, 0])  # 最後一段看完才讓出顯示卡
        self.assertIn("改寫成廣告", eyes[0]["messages"][-1]["content"])
        for secret in ("先提問", "咖啡豆"):
            self.assertNotIn(secret, json.dumps(eyes, ensure_ascii=False))
        self.assertIn("咖啡豆", writer["messages"][0]["content"])
        self.assertRegex(writer["messages"][-1]["content"], r"(?s)^<影片分析>\n影片「海邊.mp4」.*第1段.*第2段.*</影片分析>\n\n.*改寫成廣告$")
        q, a = self.conv()["messages"]
        self.assertEqual((a["text"], "第2段" in q["vision"]["text"], len(q["video"]["shots"])), ("成稿", True, 2))
        back = self.post("/api/conv/undo", {"id": self.cid})
        self.assertEqual((back["text"], "id" in back["video"]), ("改寫成廣告", False))
        self.assertEqual(self.send(back["video"], "再寫一次")[-1]["t"], "done")  # 收回後不用重新附影片

    def test_question_and_removed_shot(self):
        v = self.upload()[1]
        v["shots"] = v["shots"][1:]
        self.send(v, "有幾個人", handoff=False, once=["notes/mine.md"])
        asked = self.asked()
        self.assertEqual(len(asked), 1)
        for word in ("使用者的問題：\n有幾個人", "- 回答：", "我的筆記"):
            self.assertIn(word, asked[0]["messages"][-1]["content"])

    def test_stop_and_failures_keep_finished_shots(self):
        gate, reached, good, out = threading.Event(), threading.Event(), self.fake.script, []

        def slow(b):
            if self.n:
                reached.set()
                gate.wait(10)
            yield from good(b)

        self.fake.script = slow
        v = self.upload()[1]
        t = threading.Thread(target=lambda: out.extend(self.send(v, "寫")))
        t.start()
        self.assertTrue(reached.wait(10))
        self.post("/api/stop", {"id": self.cid})
        t.join(5)
        gate.set()
        self.assertFalse(t.is_alive())
        self.assertTrue(out[-1]["stopped"])
        q, a = self.conv()["messages"]
        self.assertEqual((a["looked"], a["stopped"], ["text" in s for s in q["video"]["shots"]]), (True, True, [True, False]))
        self.assertNotIn("m", [b["model"] for b in self.asked()])
        self.n = 0
        self.fake.script = lambda b: (500, "boom") if self.n else good(b)
        self.assertIn("boom", self.send(self.upload()[1], "寫")[-1]["message"])
        self.assertIn("第1段", self.conv()["messages"][-1]["text"])
        self.fake.script = lambda b: say("") if not self.n and not setattr(self, "n", 1) else say("主體：山")  # 第一段沒答案，仍繼續看第二段
        self.n = 0
        self.assertEqual(self.send(self.upload()[1])[-1]["t"], "done")
        self.assertEqual([s["text"] for s in self.conv()["messages"][-2]["video"]["shots"]], ["", "主體：山"])
        self.fake.script = lambda b: say("")
        count = len(self.conv()["messages"])
        self.assertIn("沒有寫出", self.send(self.upload()[1])[-1]["message"])
        self.assertEqual((len(self.conv()["messages"]), len(self.temp())), (count, 1))  # 沒存進對話就留著影片，可以再送一次

    def test_refused(self):
        self.assertIn("讀不出", self.upload("不是影片".encode())[1]["error"])
        self.assertIn("空的", self.upload(b"")[1]["error"])
        self.assertEqual(self.upload(b"", ident="../../x")[0], 400)
        self.assertEqual(self.upload(kind="text/plain")[0], 415)
        self.assertEqual(self.upload(Origin="http://evil.example")[0], 403)
        # 播放清單會叫 ffmpeg 去開別的檔案或網址，不能照做
        for trap in (f"#EXTM3U\n#EXTINF:3,\n{self.file.as_uri()}\n#EXT-X-ENDLIST\n", f"ffconcat version 1.0\nfile '{self.file.as_posix()}'\n"):
            self.assertEqual(self.upload(trap.encode())[0], 400)
        self.assertEqual(self.temp(), [])
        v = self.upload(name='a"><b>.mp4')[1]
        self.assertFalse(set('"<>') & set(v["name"]))
        pic = self.post("/api/image", {"data": base64.b64encode(jpeg(640, 480)).decode()})["id"]
        self.assertIn("分開", self.send(v, images=[pic])[-1]["message"])
        self.assertEqual(self.send({**v, "shots": []})[-1]["t"], "error")
        with mock.patch("video.shutil.which", return_value=None):
            self.assertIn("找不到 ffmpeg", self.upload(ident="b" * 24)[1]["error"])
        self.assertEqual((self.asked(), self.conv()["messages"], self.desk.active), ([], [], {}))

    def test_usage(self):
        v = self.upload()[1]
        ask = lambda **b: self.post("/api/assemble", {"id": self.cid, "video": v, "handoff": True, **b})
        only = ask(text="")
        self.assertEqual(([p["kind"] for p in only["parts"]], only["parts"][1]["tokens"], only["limit"]), (["rules", "image", "input"], 3 * 1054, 10288))
        self.assertEqual([p["label"] for p in ask(text="寫")["parts"]], ["固定規則", "影片分析（先預留）", "這次輸入"])
        self.assertIn("<影片分析>", ask(text="寫", full=True)["messages"][-1]["content"])

    def test_leftovers(self):
        for n in range(4):
            self.assertEqual(self.upload(ident=f"{n:024x}")[0], 200)
        self.assertEqual(len(self.temp()), 3)  # 關掉網頁沒清到的，不會一直累積
        old = self.data / "temp" / ("c" * 24 + ".video")
        old.write_bytes(b"x")
        os.utime(old, (1, 1))
        Videos(self.data / "temp", self.desk.images)
        self.assertEqual(len(self.temp()), 3)

    def test_stuck_measurement_is_skipped(self):
        real = subprocess.Popen.communicate

        def stuck(p, *args, timeout=None, **more):
            if timeout and "vidstabdetect" in " ".join(p.args):
                raise subprocess.TimeoutExpired(p.args, timeout)
            return real(p, *args, timeout=timeout, **more)

        with mock.patch.object(subprocess.Popen, "communicate", stuck):
            status, v = self.upload()
        self.assertEqual((status, [s["move"] for s in v["shots"]], [len(s["frames"]) for s in v["shots"]]), (200, ["", ""], [3, 2]))

    def test_long_shots_are_split(self):
        self.assertEqual([(s["label"], s["start"], s["end"]) for s in split(0, 24, [4, 4.1, 23.9])],
                         [("鏡頭1", 0, 4), ("鏡頭2（第 1／2 段）", 4.1, 14), ("鏡頭2（第 2／2 段）", 14, 23.9)])
        spans = lambda *a: [(s["start"], s["end"]) for s in split(*a)]
        self.assertEqual(spans(0, 5, [2, 2.2, 2.4, 2.6, 2.8]), [(0, 2), (2, 2.8), (2.8, 5)])  # 快剪合成一段
        self.assertEqual((spans(0, 0.3, [0.1]), spans(1, 3, [0.5, 3])), ([(0, 0.3)], [(1, 3)]))
        self.assertEqual(moments(0, 10, 24)[0::4], [0.08, 9.92])
        self.assertEqual(movement_text({"zoom": 1.3, "right": 0.08, "down": 0}), "推近，畫面放大約 30%")
        self.assertEqual(movement_text({"zoom": 0.8, "right": -0.2, "down": 0}), "拉遠，畫面縮小約 20%；鏡頭往左移動約 20% 個畫面")


class TransferTests(Base):
    """匯出與匯入。帶著圖片、影片截圖、附件和交接卡來回一趟，內容要一樣。"""

    def setUp(self):
        super().setUp()
        self.a, self.b = (self.desk.images._store(jpeg(640, 480, tail)) for tail in (b"a", b"b"))
        self.doc = self.desk.docs.save(self.desk.docs.pick([{"name": "劇本.txt", "text": "第一場 茶館"}])[0])
        old = self.desk.docs.save(self.desk.docs.pick([{"name": "劇本.txt", "text": "舊的第一場"}])[0])
        look = {"text": "主體：紅傘", "model": "eye", "prompt_tokens": 9, "answer_tokens": 5, "cut": False}
        shot = {"label": "鏡頭1", "start": 0.0, "end": 2.0, "move": "固定", "frames": [{**self.a, "t": 0.5}, {**self.b, "t": 1.5}], "text": "主體：海", "key": 1}
        self.post("/api/conv/edit", {"id": self.cid, "title": "雨中/茶館", "selection": {"main": "kit/ad/SKILL.md", "refs": ["notes/mine.md"]}, "card": "## 目標\n- 廣告"})
        conv = self.conv()
        conv.update(card_upto=2, docs=[self.doc], messages=[
            {"role": "user", "text": "看圖寫稿", "once": ["cases/guide.md"], "images": [self.a], "vision": look, "docs": [self.doc], "replaced": [old]},
            {"role": "assistant", "text": "成稿一", "model": "m", "thinking": "想一下", "prompt_tokens": 7, "answer_tokens": 5, "cut": True},
            {"role": "user", "text": "", "video": {"name": "海邊.mp4", "length": 2.0, "shots": [shot], "model": "eye"}},
            {"role": "assistant", "looked": True, "text": "影片說明", "model": "eye", "stopped": True},
        ])
        self.desk._store(conv)

    def export(self, cid=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        c.request("GET", "/api/export?id=" + (cid or self.cid))
        r = c.getresponse()
        out = r.status, unquote(r.getheader("Content-Disposition") or "").split("''")[-1], r.read()
        c.close()
        return out

    def bring(self, raw, ok=True, kind="application/octet-stream", **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        c.request("POST", "/api/import", raw, {"Content-Type": kind, **headers})
        r = c.getresponse()
        status, out = r.status, json.loads(r.read())
        c.close()
        self.assertEqual(status == 200, ok, out)
        return out

    def remake(self, change=lambda record: None, files=lambda name, raw: raw, base=""):
        """改動匯出檔的內容再包回去。"""
        box = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(self.export()[2])) as old, zipfile.ZipFile(box, "w") as new:
            for n in old.namelist():
                raw = files(n, old.read(n))
                if raw is not None and n == "conversation.json":
                    record = json.loads(raw)
                    change(record)
                    raw = json.dumps(record)
                if raw is not None:
                    new.writestr(base + n, raw)
        return box.getvalue()

    def kept(self):
        return sorted(str(p.relative_to(self.data)) for p in self.data.rglob("*") if p.is_file())

    def test_round_trip(self):
        status, name, raw = self.export()
        self.assertEqual(status, 200)
        self.assertRegex(name, r"^PromptDesk_雨中 茶館_\d{8}-\d{4}\.zip$")
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            text = z.read("對話.md").decode()
            self.assertEqual(sorted(n.split("/")[0] for n in z.namelist()), ["conversation.json", "docs", "docs", "images", "images", "對話.md"])
        for words in ("# 雨中/茶館", "主技能：kit/ad/SKILL.md", "## 交接卡", "第 2 輪", "成稿一", "主體：紅傘", f"![圖1](images/{self.a['id']}.jpg)",
                      f"![鏡頭1，1.5 秒](images/{self.b['id']}.jpg)", f"[劇本.txt](docs/{self.doc['id']}.txt)"):
            self.assertIn(words, text)
        self.assertNotIn("想一下", text)
        before = self.conv()
        for folder in ("images", "docs"):  # 模擬搬到另一台電腦
            shutil.rmtree(self.data / folder)
        got = self.bring(raw)
        self.assertEqual((got["images"], got["docs"], got["missing"]), (0, 0, []))
        new = got["conv"]
        self.assertNotEqual(new["id"], self.cid)
        self.assertEqual(new["title"], "雨中/茶館（匯入）")
        self.assertEqual(self.conv(), before)  # 原本的對話沒有變
        same = lambda c: {k: v for k, v in c.items() if k not in ("id", "title", "updated")}
        self.assertEqual(same(new), same(before))
        self.assertEqual(self.request("GET", "/api/image?id=" + self.b["id"]), (200, jpeg(640, 480, b"b")))
        self.cid = new["id"]
        self.chat("繼續")  # 接得下去，附件和交接卡都還在
        self.assertIn("第一場 茶館", self.sent()["messages"][0]["content"])
        self.assertIn("- 廣告", self.sent()["messages"][0]["content"])
        self.assertEqual(self.post("/api/conv/undo", {"id": self.cid})["text"], "繼續")

    def test_missing_pieces(self):
        (self.data / "images" / f"{self.a['id']}.jpg").unlink()
        self.assertIn("檔案已經不在", zipfile.ZipFile(io.BytesIO(self.export()[2])).read("對話.md").decode())
        def change(r):
            r["conversation"]["selection"]["refs"] = ["別台/沒有.md"]
        got = self.bring(self.remake(change, lambda n, raw: b"broken" if n.startswith("docs/") else raw[:9] if n.endswith("x") else raw))
        self.assertEqual((got["images"], got["missing"]), (1, ["別台/沒有.md"]))
        first, _, second, _ = got["conv"]["messages"]
        self.assertNotIn("images", first)
        self.assertEqual(first["vision"]["text"], "主體：紅傘")  # 圖沒了，文字分析還在
        shot = second["video"]["shots"][0]
        self.assertEqual(([f["id"] for f in shot["frames"]], shot["key"]), ([self.b["id"]], 0))  # 代表畫面跟著截圖移位
        got = self.bring(self.remake(files=lambda n, raw: None if "/" in n else raw))
        self.assertEqual((got["images"], got["docs"], got["conv"]["docs"]), (2, 2, []))
        self.assertNotIn("video", got["conv"]["messages"][2])

    def test_untrusted_content(self):
        def change(r):
            c = r["conversation"]
            c.update(id="../../x", evil=1, title="  新\n名 ", card_upto=99)
            c["messages"][0].update(evil=1, text="<img src=x>\ud800")
            c["messages"][2]["video"].update(id="b" * 24)
        got = self.bring(self.remake(change, lambda n, raw: raw + b"!" if self.a["id"] in n else raw, base="解開的資料夾/"))
        conv = got["conv"]
        self.assertRegex(conv["id"], r"^\d{8}-\d{6}-[0-9a-f]{6}$")
        self.assertEqual((conv["title"], conv["card_upto"]), ("新 名", 4))
        self.assertNotIn("evil", json.dumps(conv))
        self.assertNotIn("id", conv["messages"][2]["video"])
        pic = conv["messages"][0]["images"][0]["id"]  # 內容被改過的圖，用實際內容重新編號，不會蓋掉原本的
        self.assertNotEqual(pic, self.a["id"])
        self.assertEqual(self.request("GET", "/api/image?id=" + self.a["id"])[1], jpeg(640, 480, b"a"))
        self.assertEqual(self.request("GET", "/api/image?id=" + pic)[1], jpeg(640, 480, b"a!"))
        outside = io.BytesIO()
        with zipfile.ZipFile(outside, "w") as z:
            z.writestr("../../evil.txt", "x")
            z.writestr("conversation.json", json.dumps(json.loads(zipfile.ZipFile(io.BytesIO(self.export()[2])).read("conversation.json"))))
        self.bring(outside.getvalue())
        self.assertFalse([p for p in self.root.parent.rglob("evil.txt")])  # 只取認得的檔案

    def test_refused_and_nothing_left(self):
        def edit(**more):
            return lambda r: r["conversation"].update(more)
        talk = self.conv()["messages"]
        before = self.kept()
        bad = [b"", b"PK\x03\x04 not a zip", self.export()[2][:-200], self.remake(files=lambda n, raw: None if n == "conversation.json" else raw)]
        bad += [self.remake(change) for change in (
            lambda r: r.update(format="別的程式"), lambda r: r.update(version=2), lambda r: r.pop("conversation"), edit(messages="x"), edit(messages=talk[:1]),
            edit(messages=talk[::-1]), edit(messages=[1, 2]), edit(selection=None), edit(docs=[{"id": "../library", "name": "x"}]), edit(title=5),
            lambda r: r["conversation"]["messages"][0]["images"][0].update(id="../../library"),
            lambda r: r["conversation"]["messages"][2]["video"].update(length=float("nan")),
            lambda r: r["conversation"]["messages"][3].pop("text"))]
        deep = io.BytesIO()
        with zipfile.ZipFile(deep, "w") as z:
            z.writestr("conversation.json", "[" * 200000)
        for raw in (*bad, deep.getvalue()):
            self.assertIn("error", self.bring(raw, ok=False))
        good = self.export()[2]
        self.bring(good, ok=False, kind="application/json")
        self.bring(good, ok=False, Origin="http://evil.example")
        self.assertEqual(self.kept(), before)  # 沒有留下半套資料
        with mock.patch("transfer.MAX_RECORD", 100):
            self.assertIn("太大", self.bring(good, ok=False)["error"])
        with mock.patch("transfer.MAX_FILE", 100):
            self.assertIn("1 GB", self.bring(good, ok=False)["error"])
        self.assertEqual(self.kept(), before)

    def test_export_refused(self):
        empty = self.post("/api/conv/new", {})["id"]
        self.assertIn("沒有內容", self.export(empty)[2].decode())
        for bad in ("../library", "20200101-000000-aaaaaa", ""):
            self.assertEqual(self.request("GET", "/api/export?id=" + bad)[0], 400)
        for title, name in (("con", "對話"), ("...", "對話"), ("a" * 60, "a" * 40)):
            self.post("/api/conv/edit", {"id": self.cid, "title": title})
            self.assertIn(f"PromptDesk_{name}_", self.export()[1])


class CardTests(Base):
    def talk(self, *answers):
        for i, a in enumerate(answers, 1):
            self.fake.script = lambda b, a=a: say(a)
            self.chat(f"問題{i}")

    def card(self):
        raw = self.request("POST", "/api/card", {"id": self.cid})[1]
        return [json.loads(x) for x in raw.splitlines()]

    def test_flow(self):
        self.talk("甲\n```text\n成稿逐字\n第二行\n```\n", "乙", "丙", "丁")
        self.fake.script = lambda b: say("## 已決定\n- 紅氣球")
        done = self.card()[-1]
        self.assertEqual(done["upto"], 4)
        self.assertIn(f"{LATEST_DRAFT}\n```text\n成稿逐字\n第二行\n```", done["card"])
        self.assertEqual(self.conv()["card_upto"], 0)  # 還沒套用
        self.assertNotIn("問題3", self.sent()["messages"][1]["content"])
        self.post("/api/conv/edit", {"id": self.cid, "card": done["card"], "card_upto": done["upto"]})
        self.fake.script = lambda b: say("戊")
        self.chat("問題5")
        sent = self.sent()["messages"]
        self.assertEqual([m["content"] for m in sent[1:]], ["問題3", "丙", "問題4", "丁", "問題5"])
        self.assertIn("紅氣球", sent[0]["content"])
        self.assertEqual(len(self.conv()["messages"]), 10)  # 原文都在
        self.fake.script = lambda b: say("## 已決定\n- 新版")
        self.assertIn("成稿逐字", self.card()[-1]["card"])  # 第二次整理不會弄丟成稿
        follow = self.post("/api/conv/new", {"from": self.cid})
        self.assertEqual((follow["card"], follow["messages"]), (done["card"], []))

    def test_newer_draft_replaces_old(self):
        self.talk("```\n舊稿\n```", "乙", "```\n新稿\n```")
        self.fake.script = lambda b: say("卡")
        self.assertNotIn("舊稿", self.card()[-1]["card"])

    def test_nothing_to_do_and_cut(self):
        self.talk("甲", "乙")
        self.assertEqual(self.card()[-1]["t"], "error")
        self.talk("丙")
        self.fake.script = lambda b: say("半張", reason="length")
        self.assertEqual(self.card()[-1]["t"], "error")
        self.assertEqual(self.conv()["card"], "")

    def test_long_history_in_batches(self):
        self.talk("長" * 8800, "長" * 8800, "尾", "尾")
        self.fake.script = lambda b: say("卡")
        rows = self.card()
        self.assertGreater(len([r for r in rows if r["t"] == "stage"]), 1)
        for path, b in self.fake.seen:
            if path == "/api/chat":
                self.assertLess(sum(estimate_tokens(m["content"]) for m in b["messages"]), 16384)


if __name__ == "__main__":
    unittest.main()
