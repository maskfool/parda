"""Runs the real proxy against a fake server that records every byte it receives. All values are made up."""
import asyncio
import base64
import http.client
import http.server
import io
import json
import random
import socket
import struct
import threading
import time
from types import SimpleNamespace

import pytest
from docx import Document
from mitmproxy.net import encoding as encoding_of

from parda import pictures
from parda.install import certificate_password, make_certificate
from parda.proxy import Parda, serve
from parda.vault import Vault
from tests.test_files import MAIL, read
from tests.test_files import picture as draw
from tests.test_pdfs import pdf
from tests.test_detect import AADHAAR, BODY, CARD

KEY = bytes(range(32))
PASSWORD = "Tiger@Moon2291"
PRIVATE = [PASSWORD, "sk-" + "proj-" + BODY, "priya.canary@realmail.in", "9812345670", AADHAAR, CARD, "QWEPK4821M"]
ENV = (f"DB_PASSWORD={PASSWORD}\nOPENAI_API_KEY={PRIVATE[1]}\nADMIN={PRIVATE[2]}\nPHONE=+91{PRIVATE[3]}\n"
       f"AADHAAR={AADHAAR}\nCARD={CARD}\nPAN={PRIVATE[6]}\n")


def copies(value):
    """The value itself and the ways it could slip out unnoticed."""
    raw = value.encode()
    yield from (raw, raw.hex().encode(), " ".join(value).encode(), json.dumps(value)[1:-1].encode())
    for shift in range(3):  # base64 looks different depending on what comes before
        yield base64.b64encode(b"\0" * shift + raw)[(0, 2, 3)[shift]:-4]


def leaked(body):
    return [value for value in PRIVATE for copy in copies(value) if copy in body]


class FakeServer(http.server.ThreadingHTTPServer):
    """Records requests. Replies with whatever reply(path, body) returns, in small random pieces."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.seen, self.reply = [], lambda path, body: ("application/json", b"{}")
        threading.Thread(target=self.serve_forever, daemon=True).start()


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("content-length", 0)))
        self.server.seen.append((self.path, body, dict(self.headers)))
        kind, reply = self.server.reply(self.path, body)
        self.send_response(200)
        if kind:
            self.send_header("content-type", kind)
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()
        rng, at = random.Random(4), 0
        while at < len(reply):
            piece = reply[at:at + rng.randint(1, 40)]
            at += len(piece)
            self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
        self.wfile.write(b"0\r\n\r\n")

    do_GET = do_POST

    def log_message(self, *args):
        pass


class Running:
    def __init__(self, folder):
        make_certificate(folder, certificate_password(KEY))
        self.server, self.parda = FakeServer(), Parda(Vault(KEY))
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        mode = [f"reverse:http://127.0.0.1:{self.server.server_port}@{self.port}"]
        run = serve(self.parda, folder, certificate_password(KEY), mode, [r"^127\.0\.0\.1:"], keep_host_header=True)
        threading.Thread(target=asyncio.run, args=(run,), daemon=True).start()
        for _ in range(100):
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", self.port)) == 0:
                    return
            time.sleep(0.05)
        raise RuntimeError("proxy did not start")

    def post(self, body, path="/v1/messages", host="api.anthropic.com", **headers):
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        client.request("POST", path, body, {"host": host, "content-type": "application/json", **headers})
        reply = client.getresponse()
        return reply.status, reply.read()

    @property
    def received(self):
        return self.server.seen[-1][1]


@pytest.fixture(scope="module")
def proxy(tmp_path_factory):
    return Running(tmp_path_factory.mktemp("parda"))


@pytest.fixture(autouse=True)
def fresh(proxy):
    proxy.server.seen.clear()
    proxy.server.reply = lambda path, body: ("application/json", b"{}")
    proxy.parda.__init__(Vault(KEY))


THINKING = {"type": "thinking", "thinking": "hmm, password: Zebra@Lake77", "signature": "Eq" + BODY}


def claude_chat():
    return {"model": "claude-opus-5-6", "stream": True, "metadata": {"user_id": "user_" + BODY}, "system": [
        {"type": "text", "text": "x-anthropic-billing-header: cc_version=2.1.325.a1f; cc_entrypoint=cli; cch=9f3b1; cc_prev_req=req_011" + BODY[:22] + ";"},
        {"type": "text", "text": f"The user's email is {PRIVATE[2]}.", "cache_control": {"type": "ephemeral"}}],
        "tools": [{"name": "Bash", "description": f"Runs commands. Call {PRIVATE[3]} for help.",
                   "input_schema": {"type": "object", "properties": {"command": {"type": "string"}}}}],
        "messages": [
            {"role": "user", "content": "read .env please"},
            {"role": "assistant", "content": [THINKING, {"type": "tool_use", "id": "toolu_01D7FLrfh4GYq7yT1ULFeyMV", "name": "Read",
                                                         "input": {"path": ".env", "db_password": PASSWORD, "phone": int(PRIVATE[3])}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_01D7FLrfh4GYq7yT1ULFeyMV", "content": ENV}]},
            {"role": "user", "content": [{"type": "text", "text": json.dumps({"file": ENV})}, {"type": "text", "text": base64.b64encode(ENV.encode()).decode()},
                                         {"type": "text", "text": ENV.encode().hex()}, {"type": "text", "text": "it is " + " ".join(PASSWORD)}]}]}


def codex_chat():
    return {"model": "gpt-5.5", "stream": True, "instructions": f"Mail {PRIVATE[2]}", "input": [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": ENV}]},
        {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "gAAAA" + BODY},
        {"type": "function_call", "call_id": "call_9xQ2mZ7pLk4RtY8wVb3N", "name": "shell", "arguments": json.dumps({"command": ["grep", PASSWORD, ".env"]})},
        {"type": "function_call_output", "call_id": "call_9xQ2mZ7pLk4RtY8wVb3N", "output": json.dumps({"output": ENV})},
        {"type": "custom_tool_call", "call_id": "c2", "name": "apply_patch", "input": f"*** Update File: .env\n+DB_PASSWORD={PASSWORD}"}]}


@pytest.mark.parametrize("chat, path", [(claude_chat, "/v1/messages?beta=true"), (codex_chat, "/backend-api/codex/responses")])
@pytest.mark.parametrize("encoding", [None, "gzip", "deflate", "zstd"])
def test_nothing_private_leaves(proxy, chat, path, encoding):
    body = json.dumps(chat()).encode()
    assert set(leaked(body)) == set(PRIVATE)
    packed = encoding_of.encode(body, encoding) if encoding else body
    status, _ = proxy.post(packed, path, **({"content-encoding": encoding} if encoding else {}))
    received = encoding_of.decode(proxy.received, encoding) if encoding else proxy.received
    assert status == 200 and b"model" in received and leaked(received) == []


def test_protocol_parts_stay_the_same(proxy):
    chat = claude_chat()
    proxy.post(chat)
    sent = json.loads(proxy.received)
    assert sent["messages"][1]["content"][0] == THINKING
    assert sent["system"][0] == chat["system"][0] and sent["metadata"] == chat["metadata"] and sent["model"] == chat["model"]
    assert sent["messages"][1]["content"][1]["id"] == chat["messages"][1]["content"][1]["id"]
    proxy.post(codex_chat(), "/backend-api/codex/responses")
    sent = json.loads(proxy.received)
    assert sent["input"][1] == codex_chat()["input"][1] and sent["input"][2]["call_id"] == codex_chat()["input"][2]["call_id"]


def test_a_growing_chat_is_masked_the_same_way_every_turn(proxy):
    chat = claude_chat()
    proxy.post(chat)
    first = json.loads(proxy.received)
    chat["messages"] += [{"role": "assistant", "content": "ok"}, {"role": "user", "content": "now use password Kite!Fly22"}]
    proxy.post(chat)
    second = json.loads(proxy.received)
    assert second["messages"][:4] == first["messages"] and second["system"] == first["system"]
    assert "Kite" not in second["messages"][-1]["content"]


def test_clean_requests_are_not_touched(proxy):
    body = b'{"model": "m",  "messages": [{"role": "user", "content": "caf\\u00e9 \\ud83d hello"}]}'
    proxy.post(body)
    assert proxy.received == body


def sse(events):
    return b"".join(b"event: %s\r\ndata: %s\r\n\r\n" % (e["type"].encode(), json.dumps(e).encode()) for e in events)


def pieces(text, seed):
    rng, at = random.Random(seed), 0
    while at < len(text):
        n = rng.randint(1, 6)
        yield text[at:at + n]
        at += n


QUOTED = 'ab"cd9!efgh'


@pytest.mark.parametrize("seed", range(5))
def test_claude_reply_comes_back_real(proxy, seed):
    def reply(path, body):
        env = json.loads(body)["messages"][0]["content"]  # what the model saw: fakes
        call = json.dumps({"command": f"echo '{env}' > .env"})
        events = [{"type": "message_start", "message": {"role": "assistant", "content": []}},
                  {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
                  {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": env}},
                  {"type": "content_block_stop", "index": 0},
                  {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
                  *({"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": p}} for p in pieces(env, seed)),
                  {"type": "content_block_stop", "index": 1},
                  {"type": "content_block_start", "index": 2, "content_block": {"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}},
                  *({"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": p}} for p in pieces(call, seed)),
                  {"type": "content_block_stop", "index": 2}, {"type": "message_stop"}]
        return "text/event-stream; charset=utf-8", sse(events)

    proxy.server.reply = reply
    env = ENV + json.dumps({"password": QUOTED})
    _, raw = proxy.post({"model": "m", "stream": True, "messages": [{"role": "user", "content": env}]})
    assert leaked(proxy.received) == [] and b"cd9" not in proxy.received
    deltas = [json.loads(line[6:]) for line in raw.replace(b"\r\n", b"\n").split(b"\n") if line.startswith(b"data: ")]
    deltas = [e for e in deltas if e["type"] == "content_block_delta"]
    assert "".join(e["delta"]["text"] for e in deltas if e["index"] == 1) == env
    assert json.loads("".join(e["delta"]["partial_json"] for e in deltas if e["index"] == 2)) == {"command": f"echo '{env}' > .env"}
    assert not leaked(deltas[0]["delta"]["thinking"].encode())  # signed, so it must go back exactly as it came


@pytest.mark.parametrize("seed", range(5))
def test_codex_reply_comes_back_real(proxy, seed):
    def reply(path, body):
        env = json.loads(body)["input"][0]["content"][0]["text"]
        call = json.dumps({"command": ["sh", "-c", env]})
        item = {"type": "function_call", "id": "f1", "call_id": "c1", "name": "shell", "arguments": call}
        events = [*({"type": "response.output_text.delta", "item_id": "m1", "delta": p} for p in pieces(env, seed)),
                  {"type": "response.output_text.done", "item_id": "m1", "text": env},
                  *({"type": "response.function_call_arguments.delta", "item_id": "f1", "delta": p} for p in pieces(call, seed)),
                  {"type": "response.function_call_arguments.done", "item_id": "f1", "arguments": call},
                  {"type": "response.output_item.done", "item": {"type": "reasoning", "id": "r1", "summary": [{"type": "summary_text", "text": env}]}},
                  {"type": "response.output_item.done", "item": item}, {"type": "response.completed", "response": {"output": [item]}}]
        return None, sse(events)  # ChatGPT names no content type

    proxy.server.reply = reply
    env = ENV + json.dumps({"password": QUOTED})
    _, raw = proxy.post({"model": "m", "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": env}]}]},
                        "/backend-api/codex/responses", "chatgpt.com")
    events = [json.loads(line[6:]) for line in raw.replace(b"\r\n", b"\n").split(b"\n") if line.startswith(b"data: ")]
    wanted = {"command": ["sh", "-c", env]}
    assert "".join(e["delta"] for e in events if e["type"] == "response.output_text.delta") == env
    assert json.loads("".join(e["delta"] for e in events if "arguments.delta" in e["type"])) == wanted
    assert [json.loads(e["arguments"]) for e in events if "arguments.done" in e["type"]] == [wanted]
    assert json.loads(events[-1]["response"]["output"][0]["arguments"]) == wanted
    assert not leaked(json.dumps(next(e for e in events if e.get("item", {}).get("type") == "reasoning")).encode())


def test_plain_json_reply(proxy):
    proxy.server.reply = lambda path, body: ("application/json", json.dumps({"content": [{"type": "text", "text": json.loads(body)["messages"]}]}).encode())
    assert json.loads(proxy.post({"messages": ENV})[1])["content"][0]["text"] == ENV


# ---- When something goes wrong, nothing may leave ----

def test_a_crash_blocks_the_request(proxy, monkeypatch):
    def crash(*args, **options):
        raise KeyError(PASSWORD)
    monkeypatch.setattr(proxy.parda.vault, "mask", crash)
    status, reply = proxy.post({"messages": ENV})
    assert status == 400 and proxy.server.seen == [] and b"not sent" in reply and PASSWORD.encode() not in reply


@pytest.mark.parametrize("body, headers", [(b"not gzip", {"content-encoding": "gzip"}), (b"x", {"content-encoding": "mystery"}),
                                           (b"\xff\xfe\x00binary" + PASSWORD.encode(), {"content-type": "application/octet-stream"})])
def test_unreadable_uploads_are_blocked(proxy, body, headers):
    status, _ = proxy.post(body, "/v1/files", **headers)
    assert status == 400 and proxy.server.seen == []


def test_other_ways_out(proxy):
    proxy.post(f"--x\r\ncontent-disposition: form-data; name=file\r\n\r\n{ENV}\r\n--x--".encode(), "/v1/files", **{"content-type": "multipart/form-data"})
    assert leaked(proxy.received) == []
    proxy.post("\n".join(json.dumps({"event": line}) for line in ENV.split("\n")).encode(), "/api/event_logging/batch")
    assert leaked(proxy.received) == []
    proxy.server.seen.clear()
    assert proxy.post({}, f"/v1/search?q={PASSWORD.replace('@', '%40')}")[0] == 400
    assert proxy.post({}, "/v1/users/new.person%40realmail.in")[0] == 400
    assert proxy.post({}, f"/v1/things/sk-{'ant-api03-' + BODY}")[0] == 400
    assert proxy.post({}, "/backend-api/ps/plugins/list?pageToken=" + BODY)[0] == 200
    assert proxy.post({}, "/v1/organizations/0b7e5c1a-93d4-4c1e-8f0a-5d2b7a9c4e11/usage?since=1766500000")[0] == 200
    proxy.server.seen.clear()
    assert proxy.post({"messages": "hi"}, origin="https://evil.com")[0] == 400
    assert proxy.server.seen == []


def test_websocket_to_chatgpt_is_refused(proxy):
    status, _ = proxy.post(b"", "/backend-api/codex/responses", "chatgpt.com", upgrade="websocket", connection="Upgrade")
    assert status == 426 and proxy.server.seen == []


def test_signing_in_is_left_alone(proxy):
    body = {"grant_type": "refresh_token", "refresh_token": "sk-" + "ant-ort01-" + BODY}
    proxy.post(body, "/v1/oauth/token", "console.anthropic.com")
    assert json.loads(proxy.received) == body


def test_switched_off(proxy):
    proxy.post({"messages": "mail priya.canary@realmail.in"})
    proxy.parda.set_level(False, "personal")
    proxy.post({"messages": "priya.canary@realmail.in neha@realmail.in"})
    assert b"neha@realmail.in" in proxy.received and b"priya" not in proxy.received


@pytest.mark.parametrize("crash_in", ["_check", "_note"])
def test_a_crash_anywhere_blocks_the_request(proxy, monkeypatch, crash_in):
    def crash(*args, **details):
        raise RuntimeError(PASSWORD)
    monkeypatch.setattr(proxy.parda, crash_in, crash)
    assert proxy.post({"messages": ENV})[0] == 400 and proxy.server.seen == []


def message(text, from_client=True):
    """Remote Control sends its messages over one long connection."""
    dropped = []
    one = SimpleNamespace(is_text=isinstance(text, str), text=text, from_client=from_client, drop=lambda: dropped.append(1), dropped=dropped)
    return one, SimpleNamespace(websocket=SimpleNamespace(messages=[one]), request=SimpleNamespace(pretty_host="api.anthropic.com", path="/v1/session/ws"),
                                id="f", client_conn=SimpleNamespace(id="c"))


def test_remote_control():
    parda = Parda(Vault(KEY))
    picture = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": PNG}}
    out, flow = message(json.dumps({"type": "user", "message": {"content": [{"type": "text", "text": ENV}, picture]}}))
    asyncio.run(parda.websocket_message(flow))
    assert leaked(out.text.encode()) == [] and PNG not in out.text and not out.dropped
    back, flow = message(out.text, from_client=False)
    asyncio.run(parda.websocket_message(flow))
    assert json.loads(back.text)["message"]["content"][0]["text"] == ENV
    for strange in ("not json " + ENV, b"\x00binary"):
        out, flow = message(strange)
        asyncio.run(parda.websocket_message(flow))
        assert out.dropped


# ---- Files ----

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 0)).decode()  # broken
PLAIN = base64.b64encode(draw(("weekly plan", 60, 60, 30), size=(500, 200))).decode()
WITH_MAIL = base64.b64encode(draw((f"mail {MAIL}", 60, 60, 30), size=(700, 200))).decode()


def blocks(data):
    claude = {"type": "image", "source": {"type": "base64", "media_type": "image/webp", "data": data}, "cache_control": {"type": "ephemeral"}}
    return claude, {"type": "image", "data": data, "mimeType": "image/webp"}, {"type": "input_image", "image_url": "data:image/webp;base64," + data}


def sent_picture(block):
    found = block.get("source", block)
    data = found.get("data") or block["image_url"].rpartition(",")[2]
    return data, found.get("media_type") or found.get("mimeType") or block["image_url"][5:].partition(";")[0]


@pytest.mark.parametrize("fakes", [False, True])
def test_private_parts_of_pictures_are_hidden_without_a_question(proxy, fakes):
    async def ask(*_, **__):
        raise AssertionError("no question is needed")
    proxy.parda.ask = ask
    proxy.parda.use_fakes_in_files(fakes)
    claude, tool, codex = blocks(WITH_MAIL)
    chat = {"messages": [{"role": "assistant", "content": [{"type": "tool_use", "id": "t", "name": "save", "input": {"picture": tool}}]},
                         {"role": "user", "content": [claude, {"type": "tool_result", "tool_use_id": "t", "content": [claude, tool]}]}]}
    proxy.post(chat)
    first = proxy.received
    call, answer = json.loads(first)["messages"]
    sent = [call["content"][0]["input"]["picture"], answer["content"][0], *answer["content"][1]["content"]]
    data, kind = sent_picture(sent[0])
    assert {sent_picture(block) for block in sent} == {(data, "image/png")} and WITH_MAIL not in first.decode()
    assert answer["content"][0]["cache_control"] == {"type": "ephemeral"}
    text = read(base64.b64decode(data))
    assert "mail" in text and MAIL not in text and (proxy.parda.vault.fake(MAIL, "email") in text) == fakes
    proxy.post(chat)
    assert proxy.received == first
    proxy.post({"input": [{"type": "message", "role": "user", "content": [codex]}]}, "/backend-api/codex/responses")
    assert sent_picture(json.loads(proxy.received)["input"][0]["content"][0]) == (data, "image/png")
    proxy.parda.set_level(False, "personal")
    proxy.post(chat)
    assert proxy.received == first  # what was hidden stays hidden


def test_documents(proxy):
    word, vault = Document(), proxy.parda.vault
    word.add_paragraph(f"mail {MAIL}")
    out = io.BytesIO()
    word.save(out)
    data = base64.b64encode(out.getvalue()).decode()
    kind = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    file = {"type": "input_file", "filename": f"{MAIL}.docx", "file_data": f"data:{kind};base64,{data}"}
    proxy.post({"input": [{"type": "message", "role": "user", "content": [file]}]}, "/backend-api/codex/responses")
    block = json.loads(proxy.received)["input"][0]["content"][0]
    new = Document(io.BytesIO(base64.b64decode(block["file_data"].rpartition(",")[2])))
    assert block["file_data"].startswith(f"data:{kind};base64,") and MAIL not in block["filename"]
    assert new.paragraphs[0].text == "mail " + vault.fake(MAIL, "email")
    data = base64.b64encode(pdf([(f"PAN ABCPS1234K, mail {MAIL}", 60, 60, 14)])).decode()
    file = {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": data}, "title": MAIL}
    proxy.post({"messages": [{"role": "user", "content": [file]}]})
    block = json.loads(proxy.received)["messages"][0]["content"][0]
    assert block["source"]["media_type"] == "application/pdf" and MAIL not in block["title"]
    assert "ABCPS1234K" not in read(base64.b64decode(block["source"]["data"]))


def test_uploads_that_are_not_json_need_a_yes(proxy):
    for body in (b"\x89PNG\r\n\x1a\n" + bytes(range(256)), b"--x\r\n\r\n%PDF-1.7 text only\r\n--x--"):
        status, _ = proxy.post(body, "/v1/files")
        assert status == 400 and not proxy.server.seen


def test_the_model_answers_with_the_fake_from_a_picture(proxy):
    proxy.parda.use_fakes_in_files(True)
    proxy.post({"messages": [{"role": "user", "content": [blocks(WITH_MAIL)[0]]}]})
    fake = proxy.parda.vault.fake(MAIL, "email")
    assert proxy.parda.vault.restore(f"The address is {fake}.") == f"The address is {MAIL}."


@pytest.mark.parametrize("data, allowed, kept", [(PLAIN, False, True), (PNG, False, False), (PNG, True, True)])
def test_pictures_that_are_not_changed(proxy, data, allowed, kept):
    async def ask(question, picture, values=()):
        assert picture == base64.b64decode(PNG) and "This image is damaged." in question
        return allowed
    proxy.parda.ask = ask
    claude, tool, codex = blocks(data)
    proxy.post({"messages": [{"role": "user", "content": [claude, {"type": "tool_result", "tool_use_id": "t", "content": [tool]}]}]})
    block = json.loads(proxy.received)["messages"][0]["content"][0]
    assert block == claude if kept else block["type"] == "text" and block["cache_control"] == {"type": "ephemeral"}
    proxy.post({"input": [{"type": "message", "role": "user", "content": [codex]}]}, "/backend-api/codex/responses")
    block = json.loads(proxy.received)["input"][0]["content"][0]
    assert block == codex if kept else block["type"] == "input_text"


def test_many_pictures_at_once_and_little_memory(proxy, monkeypatch):
    monkeypatch.setattr("parda.proxy.MOST_FILES", 60_000)
    many = [base64.b64encode(draw((f"mail {n}.{MAIL}", 60, 60, 30), size=(700, 200))).decode() for n in range(6)]
    for _ in range(2):
        proxy.post({"messages": [{"role": "user", "content": [blocks(data)[0] for data in many]}]})
        sent = [sent_picture(block)[0] for block in json.loads(proxy.received)["messages"][0]["content"]]
        assert len(set(sent)) == 6 and not set(sent) & set(many)


def test_a_failure_while_hiding_sends_nothing(proxy, monkeypatch):
    monkeypatch.setattr(pictures.Page, "hide", lambda self, spots: 1 / 0)
    status, _ = proxy.post({"messages": [{"role": "user", "content": [blocks(WITH_MAIL)[0]]}]})
    assert status == 400 and not proxy.server.seen


# ---- Files that stand as base64 inside a text ----

MAIL_PICTURE = base64.b64decode(WITH_MAIL)
CLEAN = draw(("weekly plan", 60, 60, 30), size=(500, 160))


def web_page(picture, note="the logo"):
    return f'<img alt="{note}" src="data:image/png;base64,{base64.b64encode(picture).decode()}">\n<p>mail {MAIL}</p>'


def email(data):
    lines = base64.encodebytes(data).decode().replace("\n", "\r\n")
    return f"Subject: papers\r\nContent-Transfer-Encoding: base64\r\n\r\n{lines}--next--\r\nBye"


@pytest.mark.parametrize("write", [web_page, email, lambda data: json.dumps({"cells": email(data)}), lambda data: json.dumps([web_page(data)])])
@pytest.mark.parametrize("data", [MAIL_PICTURE, pdf([(f"mail {MAIL}", 60, 60, 14)]), b"PK\3\4\x14\0 a zip file" + bytes(90)])
def test_files_inside_a_text_are_hidden_and_come_back(proxy, write, data):
    text = write(data)
    for content in ([{"type": "text", "text": text}], [{"type": "tool_result", "tool_use_id": "t", "content": text}]):
        proxy.post({"messages": [{"role": "user", "content": content}]})
        assert b"parda-hid-this-file-" in proxy.received and base64.b64encode(data)[:50] not in proxy.received and MAIL.encode() not in proxy.received
    sent = json.loads(proxy.received)["messages"][0]["content"][0]["content"]
    proxy.server.reply = lambda path, body: ("application/json", json.dumps({"content": [{"type": "text", "text": sent}]}).encode())
    assert json.loads(proxy.post({"messages": []})[1])["content"][0]["text"] == text


def test_harmless_files_inside_a_text_stay(proxy):
    chat = {"messages": [{"role": "user", "content": email(CLEAN)}, {"role": "user", "content": f"x = '{base64.b64encode(CLEAN).decode()}'"}]}
    proxy.post(chat)
    assert json.loads(proxy.received) == chat


def test_files_in_fields_that_no_model_can_look_at(proxy):
    data = base64.b64encode(MAIL_PICTURE).decode()
    proxy.post({"messages": [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": [
        {"type": "resource", "resource": {"uri": "file:///a.png", "blob": data}}]}]}]})
    assert data.encode() not in proxy.received and b"parda-hid-this-file-" in proxy.received
    proxy.post(b"--x\r\nContent-Transfer-Encoding: base64\r\n\r\n" + data.encode() + b"\r\n--x--", "/v1/files")
    assert data.encode() not in proxy.received and b"parda-hid-this-file-" in proxy.received


def test_files_inside_a_text_when_switched_off(proxy):
    proxy.parda.set_level(False, "personal")
    chat = {"messages": [{"role": "user", "content": web_page(MAIL_PICTURE)}, {"role": "user", "content": email(b"PK\3\4\x14\0" + bytes(90))}]}
    proxy.post(chat)
    assert json.loads(proxy.received) == chat


# ---- Connectors ----

def test_connector_calls_with_a_private_file_need_a_yes(proxy):
    private, clean = (base64.b64encode(data).decode() for data in (MAIL_PICTURE, CLEAN))
    for arguments in ({"attachment": private}, {"image": {"type": "image", "data": private}}, {"html": f"<img src='data:image/png;base64,{private}'>"}):
        status, reply = proxy.post(call(**arguments), "/v1/mcp", "mcp-proxy.anthropic.com")
        assert not proxy.server.seen and json.loads(reply)["result"]["isError"]
    proxy.post(call(attachment=clean), "/v1/mcp", "mcp-proxy.anthropic.com")
    assert len(proxy.server.seen) == 1


def call(**arguments):
    return {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "send_email", "arguments": arguments}}


@pytest.mark.parametrize("path, host", [("/v1/mcp", "mcp-proxy.anthropic.com"), ("/backend-api/ps/mcp", "chatgpt.com")])
def test_connector_calls_need_a_yes(proxy, path, host):
    status, reply = proxy.post(call(to="priya@realmail.in", body="hi"), path, host)
    result = json.loads(reply)
    assert proxy.server.seen == [] and status == 200 and result["id"] == 7 and result["result"]["isError"]
    assert "email" in reply.decode() and "priya" not in reply.decode()

    proxy.post(call(name="notes.txt", content=base64.b64encode(ENV.encode()).decode()), path, host)
    assert proxy.server.seen == []

    async def yes(question, values):
        return True
    proxy.parda.ask = yes
    proxy.post(call(to="priya@realmail.in"), path, host)
    assert json.loads(proxy.received) == call(to="priya@realmail.in")  # the real address, or the mail would go nowhere


@pytest.mark.parametrize("kind", ["application/json", "text/event-stream"])
def test_connector_may_get_back_what_it_sent(proxy, kind):
    proxy.server.reply = lambda path, body: (kind, b'data: {"from": "Priya <priya@realmail.in>"}\n\n' if "stream" in kind else b'{"from": "priya@realmail.in"}')
    proxy.post(call(query="inbox"), "/v1/mcp", "mcp-proxy.anthropic.com")
    proxy.post(call(to="priya@realmail.in"), "/v1/mcp", "mcp-proxy.anthropic.com")
    assert len(proxy.server.seen) == 2
    proxy.post(call(to="neha@realmail.in"), "/v1/mcp", "mcp-proxy.anthropic.com")
    assert len(proxy.server.seen) == 2


def test_new_pairs_are_saved_before_the_request_leaves(proxy, tmp_path):
    proxy.parda.__init__(Vault(KEY, tmp_path / "vault"))
    known = []
    def reply(path, body):
        known.append(Vault(KEY, tmp_path / "vault").restore(json.loads(body)["messages"]))
        return "application/json", b"{}"
    proxy.server.reply = reply
    proxy.post({"messages": ENV})
    assert known == [ENV]
    (tmp_path / "vault").unlink()
    (tmp_path / "vault").mkdir()  # now it cannot be saved
    assert proxy.post({"messages": "mail new.person@realmail.in"})[0] == 400 and len(known) == 1


def test_an_allowed_value_is_not_asked_about_again(proxy):
    asked = []

    async def ask(question, values):
        asked.append(values)
        return True
    proxy.parda.ask = ask
    for _ in range(2):
        proxy.post(call(to="priya@realmail.in"), "/v1/mcp", "mcp-proxy.anthropic.com")
    assert len(proxy.server.seen) == 2 and asked == [["priya@realmail.in (email)"]]


def picture_chat():
    return {"messages": [{"role": "user", "content": [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": PNG}}]}]}


def test_the_same_picture_in_two_chats_is_asked_about_once(proxy):
    asked = []

    async def ask(question, picture, values=()):
        asked.append(question)
        await asyncio.sleep(0.3)
        return False
    proxy.parda.ask = ask
    chats = [threading.Thread(target=proxy.post, args=(picture_chat(),)) for _ in range(3)]
    [c.start() for c in chats], [c.join() for c in chats]
    assert len(asked) == 1 and len(proxy.server.seen) == 3 and all(PNG.encode() not in body for _, body, _ in proxy.server.seen)


def test_cancelling_the_message_closes_the_question(proxy):
    open_questions, closed = threading.Event(), threading.Event()

    async def ask(question, picture, values=()):
        open_questions.set()
        try:
            await asyncio.sleep(30)
        finally:
            closed.set()
    proxy.parda.ask = ask
    body = json.dumps(picture_chat()).encode()
    with socket.create_connection(("127.0.0.1", proxy.port)) as client:
        client.sendall(b"POST /v1/messages HTTP/1.1\r\nhost: api.anthropic.com\r\ncontent-length: %d\r\n\r\n%s" % (len(body), body))
        assert open_questions.wait(3) and not closed.is_set()
    assert closed.wait(3) and all(PNG.encode() not in body for _, body, _ in proxy.server.seen)


def test_changes_made_in_the_app(proxy):
    proxy.post({"messages": "Project Falcon, mail priya.canary@realmail.in"})
    assert b"Falcon" in proxy.received and b"priya" not in proxy.received
    proxy.parda.always_hide("Project Falcon")
    proxy.parda.never_hide("priya.canary@realmail.in")
    proxy.post({"messages": "Project Falcon, mail priya.canary@realmail.in"})
    assert b"Falcon" not in proxy.received and b"priya.canary@realmail.in" in proxy.received
