"""The local proxy between Claude Code or Codex and their servers.

Going out, private values become fakes. Coming back, fakes become the real values again while the reply streams in.
Anything that cannot be checked is not sent.
"""
import asyncio
import base64
import hashlib
import json
import logging
import re
import signal
import threading
import traceback
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple
from urllib.parse import unquote

from mitmproxy import ctx, http
from mitmproxy.log import MitmLogHandler
from mitmproxy.options import Options
from mitmproxy.tools.dump import DumpMaster

from parda import detect, files
from parda.office import Office
from parda.pictures import NO_FAKE, Unreadable

CLAUDE_PORT, CODEX_PORT = 47600, 47601
# Only these are opened and checked. Everything else, such as npm or git traffic, passes through still encrypted.
CHECKED_SITES = [r"^([\w-]+\.)*anthropic\.com:\d+$", r"^([\w-]+\.)*chatgpt\.com:\d+$"]

SIGNED = {"thinking", "redacted_thinking", "reasoning"}  # the provider rejects these if a single letter changes
PROTOCOL_KEYS = {"type", "id", "role", "model", "name", "media_type", "encrypted_content", "encrypted_index", "status",
                 "service_tier", "prompt_cache_key"}
TOOL_CALLS = {"tool_use", "server_tool_use", "mcp_tool_use"}
BILLING = re.compile(r"x-anthropic-billing-header: [\w.=; -]{1,300}")  # Claude Code's own first system block
MAYBE_HARMLESS = {"random key", "password", "api key"}  # in a web address, ?token= is often just a page number
NOT_CHECKED = "Parda could not check this request, so it was not sent."
AI_FAILED = "Parda's AI check failed, so this was not sent. You can switch the AI off in Parda's menu."
FILE_NOTICE = "[Parda removed this file: {reason}. You cannot see it. Tell the user so, and do not guess what it shows.]"

MOST_FILES = 200_000_000  # characters of cleaned files kept in memory, so that a long chat does not clean them again
MOST_ROUNDS = 6  # of hiding and reading again

log = logging.getLogger("parda")


class Blocked(Exception):
    """The request must not leave this Mac. The message is shown to the user, so it never holds private values."""


async def nobody_to_ask(question, picture=None, values=()):
    """Without the Mac app there is nobody to answer, so the answer is no."""
    return False


class Checked(NamedTuple):
    """What was decided about a picture or PDF. Without a value it may be sent as it is."""
    refused: str = ""  # why it may not be sent
    data: str = ""  # the cleaned file that is sent instead, in base64
    kind: str = ""


class Parda:
    """The mitmproxy add-on."""

    def __init__(self, vault, ask=nobody_to_ask):
        self.vault, self.ask = vault, ask
        self.ai = None  # names.Finder, if the user wants it
        self._ai_thread = ThreadPoolExecutor(1, "AI")  # one at a time, always in the same thread
        self._no_names = set()  # fingerprints of new texts in which the AI found nothing
        self._reading = asyncio.Lock()
        self.on, self.level = True, "personal"
        self.fakes_in_files = False  # False: black boxes in pictures and PDFs. True: fake values in the same place
        self.hidden = deque(maxlen=200)  # the latest (kind, fake) pairs, for the app to show
        self._count = Counter()  # kinds hidden in the request being checked
        self._checked = {}  # (site, label, fingerprint) -> masked text, so a long chat is only checked once
        self._files = {}  # (Claude or ChatGPT, fingerprint) -> Checked
        self._inside = {}  # fingerprint of a file that stands inside a text -> the mark that replaces it, or "" if it may be sent
        self._few_files = asyncio.Semaphore(3)  # an open picture can need 100 MB of memory
        self._checking = defaultdict(asyncio.Lock)  # the same -> lock, so two chats never ask about the same file twice
        self._asking = {}  # flow id -> (client id, the open question)
        self._from_connectors = set()  # values a connector fetched, which its server therefore already has
        self.ready = threading.Event()

    def running(self):
        """Called by mitmproxy once it has started. It also calls this when only one of the two ports is open."""
        if not all(port.is_running for port in ctx.master.addons.get("proxyserver").servers):
            raise SystemExit("a port is taken")
        self._checking.clear()  # locks from an earlier start belong to that one
        self._reading, self._few_files = asyncio.Lock(), asyncio.Semaphore(3)
        self.ready.set()

    # ---- Changes the user makes in the app ----

    def set_level(self, on, level):
        self.on, self.level = on, level
        self.start_over()

    def use_fakes_in_files(self, wanted):
        self.fakes_in_files = wanted
        self.start_over()

    def use_ai(self, ai):
        self.ai = ai
        self.start_over()

    def rest_ai(self):
        """Give the memory back when the AI has had nothing to do for a while."""
        if self.ai:
            self._ai_thread.submit(self.ai.rest)

    def always_hide(self, word):
        self.vault.always.append(word)
        self.start_over()

    def never_hide(self, value):
        self.vault.never.append(value)
        self.start_over()

    def start_over(self):
        """Judge everything again. Old messages that change cost one cache miss, no more."""
        self.vault.save()
        self._checked.clear()
        if self.on:  # switched off, what was hidden in files stays hidden, as it does in text
            self._files.clear()
            self._inside.clear()

    def refused_files(self):
        return [place for place, checked in list(self._files.items()) if checked.refused]

    def ask_again(self):
        for place in self.refused_files():
            del self._files[place]

    async def _ask(self, flow, question, **details):
        """The user's answer. It is no when nobody answers, or when the user cancels the message meanwhile."""
        answer = asyncio.ensure_future(self.ask(question, **details))
        self._asking[flow.id] = flow.client_conn.id, answer
        try:
            return await answer is True
        except asyncio.CancelledError:
            return False
        finally:
            del self._asking[flow.id]

    def client_disconnected(self, client):
        for client_id, answer in list(self._asking.values()):
            if client_id == client.id:
                answer.cancel()

    # ---- Requests ----

    async def request(self, flow):
        try:
            await self._check(flow)
        except Blocked as reason:
            self._refuse(flow, str(reason))
        except Exception as error:  # mitmproxy would send the request unchecked if this got out
            self._refuse(flow, NOT_CHECKED, error)

    async def _check(self, flow):
        r = flow.request
        if flow.client_conn.proxy_mode.type_name == "reverse" and ("origin" in r.headers or "sec-fetch-site" in r.headers):
            raise Blocked("Parda does not accept requests from web pages.")
        if r.headers.get("upgrade", "").lower() == "websocket" and "anthropic" not in r.pretty_host:
            flow.response = http.Response.make(426)  # Codex then uses normal requests, which can be checked
            return
        if self._is_private_address(unquote(r.path)):
            raise Blocked("Parda stopped a request with a private value in its address.")
        r.headers["accept-encoding"] = "identity"  # a compressed reply could not be restored piece by piece
        body = r.content  # raises an error if it cannot be unpacked
        if not body or r.path.partition("?")[0].endswith("/oauth/token"):  # signing in needs the real login key
            return
        try:
            data = json.loads(body)
        except ValueError:
            await self._check_other(flow, body)
            return
        messages = data if isinstance(data, list) else [data]
        if any(isinstance(m, dict) and "jsonrpc" in m for m in messages):
            flow.metadata["connector"] = True
            await self._check_connector_call(flow, messages, isinstance(data, list))
            return
        await asyncio.gather(*(self._check_file(flow, file) for file in dict.fromkeys(_files_in(data))))
        await self._check_files_inside(flow, _all_texts(data))
        await self._look_for_names(dict.fromkeys(part for text in _new_texts(data) for part in _around_files(text)[::2]))
        self._count.clear()
        masked = self._mask(data, r.pretty_host)
        if masked != data:
            r.content = _to_json(masked)
        self.vault.save_new_pairs()
        self._note(flow, size=len(body), hidden=dict(self._count))

    async def _look_for_names(self, texts, on=None):
        """The AI only finds names. The vault remembers and hides them, so a chat looks the same on every turn."""
        if not (self.ai and (self.on if on is None else on) and self.level != "secrets"):
            return
        async with self._reading:  # Claude Code often sends the same text twice at once
            for text in texts:
                place = _fingerprint(text)
                if place in self._no_names or self.vault.knows(text):
                    continue
                try:
                    found = await asyncio.get_running_loop().run_in_executor(self._ai_thread, self.ai.find, text)
                except Exception as error:
                    raise Blocked(AI_FAILED) from error
                if found:
                    self.vault.learn(text, found)
                elif len(self._no_names) < 50_000:
                    self._no_names.add(place)

    def _is_private_address(self, address):
        known = self.vault.mask(address, self.level, new=False)[1]
        return any(kind not in ("random key", "name") for kind, _ in known) or self.on and (
            detect.has_known_key(address) or any(kind not in MAYBE_HARMLESS for kind, _ in self.vault.look(address, self.level)))

    def _mask(self, node, site, key="", in_tool=False):
        """in_tool is True inside the input of a tool, where field names mean something: {"password": "X"}."""
        if isinstance(node, str):
            return self._mask_text(node, site, key if in_tool else "")
        if isinstance(node, list):
            return [self._mask(item, site, key, in_tool) for item in node]
        if in_tool and type(node) is int and node > 10 ** 8:
            masked = self._mask_text(str(node), site, key)
            return int(masked) if masked.isdigit() else masked
        if not isinstance(node, dict):
            return node
        kind = node.get("type")
        if isinstance(kind, str) and kind in SIGNED and not in_tool:
            return node
        if isinstance(node.get("text"), str) and BILLING.fullmatch(node["text"]):
            return node
        file = _file_in(node)
        if file:
            checked = self._files[_site_name(site), _fingerprint(file)]  # if it was not checked, this error stops the request
            if checked.refused:
                text_type = "input_text" if str(kind).startswith("input_") else "text"
                kept = {"cache_control": node["cache_control"]} if "cache_control" in node else {}
                return {"type": text_type, "text": FILE_NOTICE.format(reason=checked.refused), **kept}
            if checked.data and any(v is file for v in node.values()):  # or a part of this node has it
                new = f"data:{checked.kind};base64,{checked.data}" if file.startswith("data:") else checked.data
                node = {k: new if v is file else checked.kind if k in ("media_type", "mimeType", "mime_type") else v for k, v in node.items()}
                file = new
        if in_tool:
            return {self._mask_text(k, site, ""): v if v is file else self._mask(v, site, k, True) for k, v in node.items()}
        return {k: v if v is file or _is_protocol(k, v)
                else self._mask(v, site, k, k == "input" and kind in TOOL_CALLS) for k, v in node.items()}

    def _mask_text(self, text, site, label):
        if len(text) < 3:
            return text
        place = (site, label, _fingerprint(text))
        if place not in self._checked:
            if len(self._checked) > 50_000:
                self._checked.clear()
            parts = _around_files(text)
            for i, part in enumerate(parts):
                if i % 2:
                    parts[i] = self._inside[_fingerprint(part)] or part  # if it was not checked, this error stops the request
                    continue
                parts[i], used = self.vault.mask(part, self.level, self.on, label)
                self.hidden.extend((kind, fake) for kind, fake in used if kind != "encoded text")
                self._count.update(kind for kind, _ in used)
            self._checked[place] = "".join(parts)
        return self._checked[place]

    async def _check_file(self, flow, file):
        """Hides what is private in a picture or PDF. Only if that is not possible, the user decides."""
        place = _site_name(flow.request.pretty_host), _fingerprint(file)  # a yes for Claude is not a yes for ChatGPT
        async with self._checking[place]:
            if place in self._files:
                self._files[place] = self._files.pop(place)  # the latest one used stands last
                return
            data = b""
            try:
                data = base64.b64decode(file.rpartition(",")[2])
                cleaned, hidden = await self.clean_file(data)
                checked = Checked("", base64.b64encode(cleaned[0]).decode(), cleaned[1]) if cleaned else Checked()
                self._note(flow, file=len(data), hidden=dict(hidden))
            except (Unreadable, ValueError) as error:
                reason = str(error) if isinstance(error, Unreadable) else "it could not be read"
                sent = not self.on or await self._ask(flow, f"Send this file to {place[0]}? {reason[0].upper()}{reason[1:]}.", picture=data)
                checked = Checked() if sent else Checked(reason)
            self._files[place] = checked
            big = [p for p, c in self._files.items() if c.data]
            while sum(len(self._files[p].data) for p in big) > MOST_FILES:
                del self._files[big.pop(0)]

    async def _check_files_inside(self, flow, texts):
        """Files that stand as base64 in a text, such as the pictures of a web page. No model can look at those.

        So there is no question: one that has something private, or cannot be read, is replaced by a mark.
        """
        async def check(written):
            place = _fingerprint(written)
            async with self._checking[place]:
                if place in self._inside:
                    return
                try:
                    private, hidden = await self.clean_file(files.from_base64(written))
                except (Unreadable, ValueError):
                    private, hidden = self.on, {"unreadable file": 1}
                self._inside[place] = self.vault.fake_for_file(written) if private else ""
                self._note(flow, file=len(written), hidden=dict(hidden))
        await asyncio.gather(*(check(file) for file in {file for text in texts for file in _around_files(text)[1::2]}))

    async def clean_file(self, data, on=None):
        """((data, type) of the file without its private parts, or None if it had none; what was hidden)"""
        async with self._few_files:
            cleaned, hidden = await self._clean(data, self.on if on is None else on)
        self.vault.save_new_pairs()
        return cleaned, hidden

    async def clean_text(self, text):
        parts, hidden = _around_files(text), Counter()
        await self._look_for_names(parts[::2], on=True)
        for i, part in enumerate(parts):
            if i % 2:
                try:
                    cleaned, found = await self.clean_file(files.from_base64(part), on=True)
                except (Unreadable, ValueError) as error:
                    raise Unreadable("there is a picture or document inside it that Parda cannot read") from error
                parts[i] = files.to_base64(cleaned[0], like=part) if cleaned else part
                hidden += found
            else:
                parts[i], used = self.vault.mask(part, self.level)
                self.hidden.extend(used)
                hidden.update(kind for kind, _ in used)
        self.vault.save_new_pairs()
        return "".join(parts), hidden

    async def clean_copy(self, name, data):
        """(name, data, what was hidden) of a file for a chat that the proxy does not see. Cleans also while Parda is off."""
        text, stem, ending = files.as_text(data), Path(name).stem, Path(name).suffix
        if text is None:
            cleaned, hidden = await self.clean_file(data, on=True)
            if cleaned:
                data, ending = cleaned[0], files.ENDINGS.get(cleaned[1], ending)  # a WebP picture becomes a PNG, for example
        else:
            text, hidden = await self.clean_text(text)
            data = text.encode()
        stem, more = await self.clean_text(stem)
        return stem + ending, data, hidden + more

    async def _clean(self, data, on, inside=False):
        file = await asyncio.to_thread(files.open_file, data)
        level = self.level if on else ""
        if isinstance(file, Office):
            return await self._clean_office(file, on)

        def find(text):
            return self.vault.look_at_picture(text, self.level, on)
        changed, hidden = file.must_rewrite and on or bool(find(file.unseen_text)), Counter()
        for number in range(file.count):
            page = await asyncio.to_thread(file.page, number)
            await self._look_for_names([page.text], on)
            for _ in range(MOST_ROUNDS):
                spots = page.private_spots(find, level)
                if not spots:
                    break
                await asyncio.to_thread(page.hide, spots)
            else:
                raise Unreadable("Parda could not hide everything private in it")
            fakes = {(value, kind): "" if kind in NO_FAKE else self.vault.fake(value, kind) for value, kind in page.values()}
            self.hidden.extend((kind, fake) for (_, kind), fake in fakes.items())
            hidden.update(kind for _, kind in fakes)
            changed |= bool(page.spots) or on and page.has_hidden_text  # under a black bar, or white on white
            await asyncio.to_thread(file.keep, page, fakes if self.fakes_in_files else None)
        return await asyncio.to_thread(file.result, inside) if changed else None, hidden

    async def _clean_office(self, file, on):
        hidden = Counter()
        for name in file.files:  # pictures and other documents in it
            cleaned, found = await self._clean(file.parts[name], on, inside=True)
            file.parts[name] = cleaned[0] if cleaned else file.parts[name]
            hidden += found
        await self._look_for_names(file.texts(), on)
        for _ in file.hide(lambda text: self.vault.changes(text, self.level, on), self.level if on else ""):
            await asyncio.sleep(0)
        self.hidden.extend(file.hidden)
        return await asyncio.to_thread(file.result), hidden + Counter(kind for kind, _ in file.hidden)

    async def _check_other(self, flow, body):
        """Uploads and anything else that is not JSON."""
        try:
            text = body.decode()
        except UnicodeDecodeError:
            text = ""
        if not text or "%PDF-" in text[:5000]:
            if self.on and not await self._ask(flow, f"Send this upload to {_site_name(flow.request.pretty_host)}? Parda cannot read it."):
                raise Blocked("Parda cannot read this upload, so it was not sent.")
            return
        await self._check_files_inside(flow, [text])
        masked = self._mask_text(text, flow.request.pretty_host, "")
        self.vault.save_new_pairs()
        if masked != text:
            flow.request.content = masked.encode()

    async def _check_connector_call(self, flow, messages, is_list):
        """Gmail, Drive and similar connectors run on Anthropic's side, so they would receive the real values.

        A fake is no use there: mail would go to an address that does not exist. So the user is asked.
        """
        sent = [[m.get("params"), m.get("result")] for m in messages]
        found = {*self._look(sent), *await self._look_inside(sent)}
        found = [pair for pair in found if pair[1] not in self._from_connectors]
        if not (self.on and found):
            return
        tool = next((m["params"]["name"] for m in messages if m.get("method") == "tools/call"), "a connector")
        if await self._ask(flow, f"Send your real info to the connector tool {tool}?", values=_values(found)):
            self._from_connectors.update(value for _, value in found)
            return
        reason = (f"Parda stopped this call. It would send private info ({_kinds(found)}) to the connector's server. "
                  "Do not work around this. Tell the user what you wanted to do.")
        replies = [{"jsonrpc": "2.0", "id": call.get("id"),
                    "result": {"content": [{"type": "text", "text": reason}], "isError": True}} for call in messages]
        flow.response = http.Response.make(200, _to_json(replies if is_list else replies[0]), {"content-type": "application/json"})
        self._note(flow, blocked="connector call")

    async def _look_inside(self, sent):
        """The same (kind, value) pairs for files that are sent along, such as an email's attachment."""
        written = {*_files_in(sent), *(file for text in _all_texts(sent) for file in _around_files(text)[1::2])}
        if not self.on or not written:
            return []
        found = []
        for file in written:
            try:
                hidden = (await self.clean_file(files.from_base64(file.rpartition(",")[2])))[1]
            except (Unreadable, ValueError):
                hidden = ["something Parda cannot read"]
            found += [(kind, "in file " + _fingerprint(file).hex()[:8]) for kind in hidden]
        return found

    def _look(self, node, key=""):
        if isinstance(node, dict):
            return [found for k, v in node.items() for found in self._look(v, k)]
        if isinstance(node, list):
            return [found for item in node for found in self._look(item, key)]
        return self.vault.look(str(node), self.level, key) if isinstance(node, (str, int)) else []

    def _refuse(self, flow, message, error=None):
        body = {"type": "error", "error": {"type": "invalid_request_error", "message": message}}
        flow.response = http.Response.make(400, _to_json(body), {"content-type": "application/json"})  # first, in case logging fails
        # Only where the error happened is logged. Its text could hold a private value.
        where = f"{type(error).__name__} at {traceback.extract_tb(error.__traceback__)[-1][:2]}" if error else message
        self._note(flow, blocked=where)

    def _note(self, flow, **details):
        path = flow.request.path.partition("?")[0]
        if details.get("blocked"):
            path = "/".join(path.split("/")[:3])  # the rest could be what it was blocked for
        log.info(json.dumps({"site": flow.request.pretty_host, "path": path, **details}))

    # ---- Replies ----

    def responseheaders(self, flow):
        reply, path = flow.response, flow.request.path.partition("?")[0]
        kind = reply.headers.get("content-type", "")
        # ChatGPT sends its stream without saying so.
        streams = "event-stream" in kind or not kind and reply.status_code == 200 and path.endswith("/responses")
        if streams and "connector" in flow.metadata:
            reply.stream = self._listener()
        elif streams and reply.headers.get("content-encoding", "identity") == "identity":
            reply.stream = Restorer(self.vault)

    def response(self, flow):
        body = flow.response.content
        if flow.response.stream or not body:
            return
        if "connector" in flow.metadata:
            self._learn(body)
            return
        try:
            data = json.loads(body)
        except ValueError:
            return  # a download, or an error page
        restored = restore(self.vault, data)
        if restored != data:
            flow.response.content = _to_json(restored)

    def _listener(self):
        """Passes a streamed connector reply on unchanged, and reads each line once it is complete."""
        unread = b""

        def listen(chunk):
            nonlocal unread
            lines, _, unread = (unread + chunk + (b"" if chunk else b"\n")).rpartition(b"\n")
            self._learn(lines)
            return chunk or []
        return listen

    def _learn(self, reply):
        """Remember what a connector fetched, so that using it again there needs no question."""
        try:
            self._from_connectors.update(value for _, value in self.vault.look(reply.decode("utf-8", "replace"), self.level))
        except Exception as error:
            log.warning("connector reply not read: %s", type(error).__name__)

    # ---- Two-way connections, used by Remote Control ----

    async def websocket_message(self, flow):
        message, site = flow.websocket.messages[-1], flow.request.pretty_host
        try:
            if not message.is_text:
                if message.from_client and self.on and "voice" not in flow.request.path:
                    message.drop()
                return
            data = json.loads(message.text)
            for file in dict.fromkeys(_files_in(data)) if message.from_client else []:
                await self._check_file(flow, file)
            if message.from_client:
                await self._check_files_inside(flow, _all_texts(data))
            new = self._mask(data, site) if message.from_client else restore(self.vault, data)
            if new != data:
                message.text = _to_json(new).decode()
            self.vault.save_new_pairs()
        except Exception as error:  # also when it is not JSON
            message.drop()
            self._note(flow, blocked=type(error).__name__)


class Restorer:
    """Puts real values back into one streamed reply. It holds back an ending that may be the start of a fake."""

    ANTHROPIC = {"text_delta": "text", "input_json_delta": "partial_json"}

    def __init__(self, vault):
        self.vault = vault
        self.unread = b""  # an event that has not fully arrived
        self.held = {}  # which text -> (held ending, its event, field)

    def __call__(self, chunk):
        self.unread = (self.unread + chunk).replace(b"\r\n", b"\n")
        *events, self.unread = self.unread.split(b"\n\n")
        out = b"".join(self._event(event) for event in events)
        if not chunk:  # the end
            out += b"".join(self._release(place) for place in list(self.held)) + self.unread
        return out or []  # an empty chunk would tell mitmproxy that the reply is over

    def _event(self, raw):
        try:
            return self._restored(raw)
        except Exception as error:
            log.warning("reply event left as it is: %s", type(error).__name__)
            return raw + b"\n\n"

    def _restored(self, raw):
        lines = raw.split(b"\n")
        at = next((i for i, line in enumerate(lines) if line.startswith(b"data:")), None)
        if at is None or not lines[at][5:].strip().startswith(b"{"):
            return raw + b"\n\n"
        event = json.loads(lines[at][5:])
        kind, released = event.get("type", ""), b""
        delta = event.get("delta")
        if kind == "content_block_delta" and delta["type"] in self.ANTHROPIC:
            field = self.ANTHROPIC[delta["type"]]
            new = {**event, "delta": {**delta, field: self._feed(event["index"], delta[field], event, field)}}
        elif kind.endswith(".delta") and isinstance(delta, str) and "reasoning" not in kind:
            new = {**event, "delta": self._feed(event.get("item_id"), delta, event, None)}
        elif kind == "content_block_delta" and delta["type"] in ("thinking_delta", "signature_delta") or "reasoning" in kind:
            new = event
        else:
            if kind == "content_block_stop" or kind.endswith(".done"):
                place = event.get("index") if kind == "content_block_stop" else event.get("item_id")
                released = self._release(place)
            new = restore(self.vault, event)
        if new != event:
            lines[at] = b"data: " + _to_json(new)
        return released + b"\n".join(lines) + b"\n\n"

    def _feed(self, place, text, event, field):
        in_json = field == "partial_json" or "arguments" in event["type"]
        text = self.vault.restore(self.held.pop(place, ("",))[0] + text, in_json)
        wait = self.vault.unfinished(text, in_json)
        if wait:
            self.held[place] = text[-wait:], event, field
        return text[:-wait] if wait else text

    def _release(self, place):
        """Send a held ending after all: it was not a fake."""
        if place not in self.held:
            return b""
        ending, event, field = self.held.pop(place)
        event = {**event, "delta": {**event["delta"], field: ending} if field else ending}
        return b"event: " + event["type"].encode() + b"\ndata: " + _to_json(event) + b"\n\n"


def restore(vault, node, key=""):
    """Real values back in every text of a JSON reply, except the parts the provider signed."""
    if isinstance(node, str):
        return vault.restore(node, in_json=key in ("arguments", "partial_json"))
    if isinstance(node, list):
        return [restore(vault, item, key) for item in node]
    if isinstance(node, dict) and not (isinstance(node.get("type"), str) and node["type"] in SIGNED):
        return {vault.restore(k): restore(vault, v, k) for k, v in node.items()}
    return node


def _file_in(block):
    """The base64 data of an image or PDF block, in Anthropic's, OpenAI's or MCP's format."""
    source = block.get("source")
    if isinstance(source, dict) and source.get("type") == "base64":
        return source.get("data")
    if block.get("type") in ("image", "base64") and isinstance(block.get("data"), str):
        return block["data"]
    if isinstance(block.get("file_data"), str):
        return block["file_data"]
    for key in ("image_url", "url"):
        if isinstance(block.get(key), str) and block[key].startswith("data:"):
            return block[key]
    return None


def _files_in(node):
    if isinstance(node, list):
        for item in node:
            yield from _files_in(item)
    elif isinstance(node, dict):
        file = _file_in(node)
        if file:
            yield file
        else:
            for value in node.values():
                yield from _files_in(value)


def _all_texts(node, file=None):
    """Every text in a request, except for the files that _files_in() finds."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, list):
        for item in node:
            yield from _all_texts(item, file)
    elif isinstance(node, dict):
        file = _file_in(node) or file
        for key, value in node.items():
            yield key
            if value is not file:
                yield from _all_texts(value, file)


def _around_files(text):
    """The text cut at the files inside it: text, file, text, file, text."""
    parts, last = [], 0
    for start, end in files.inside(text):
        parts += [text[last:start], text[start:end]]
        last = end
    return [*parts, text[last:]]


def _new_texts(data):
    """What the user wrote and what tools returned since the last reply. Older messages were checked when they were new."""
    items = data.get("messages", data.get("input")) if isinstance(data, dict) else None
    new = []
    for item in reversed(items if isinstance(items, list) else [{"content": items}]):
        role, kind = (item.get("role"), str(item.get("type"))) if isinstance(item, dict) else ("", "")
        if role == "assistant" or kind == "reasoning" or kind.endswith("_call"):
            break
        if role not in ("system", "developer"):  # the tool's own instructions
            new.append(item)
    return dict.fromkeys(text for item in reversed(new) for text in _texts(item))


def _texts(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, list):
        for item in node:
            yield from _texts(item)
    elif isinstance(node, dict) and not _file_in(node):
        for key in ("content", "text", "output"):
            yield from _texts(node.get(key))


def _kinds(found):
    return ", ".join(sorted({kind for kind, _ in found}))


def _values(found):
    """For the question on the user's own screen. Never logged."""
    return [f"{value} ({kind})" for kind, value in dict.fromkeys(found)]


def _site_name(host):
    return "Claude" if "anthropic" in host else "ChatGPT"


def _is_protocol(key, value):
    """Names and ids that the provider needs unchanged. One with a space or an @ in it is not an id."""
    return isinstance(value, str) and (key in PROTOCOL_KEYS or key.endswith("_id")) and not re.search(r"[\s@]", value)


def _fingerprint(text):
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest()


def _to_json(data):
    try:
        return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    except UnicodeEncodeError:  # half of an emoji, cut in two by the sender
        return json.dumps(data, separators=(",", ":")).encode()


# ---- Running it --------------------------------------------------------------------------

async def serve(parda, folder, ca_password, modes=None, sites=CHECKED_SITES, **options):
    """Runs until stopped. folder holds the certificate that install.py made."""
    modes = modes or [f"regular@{CLAUDE_PORT}", f"reverse:https://chatgpt.com@{CODEX_PORT}"]
    master = DumpMaster(Options(mode=modes, listen_host="127.0.0.1", confdir=str(folder)), with_termlog=False, with_dumper=False)
    master.options.update(cert_passphrase=ca_password, allow_hosts=list(sites), upstream_cert=False, onboarding=False,
                          connection_strategy="lazy", **options)
    master.addons.add(parda)
    if threading.current_thread() is threading.main_thread():
        for stop in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().add_signal_handler(stop, master.shutdown)
    try:
        await master.run()
    finally:  # mitmproxy leaves both behind after a crash, and then the next start goes wrong
        for handler in list(logging.getLogger().handlers):
            if isinstance(handler, MitmLogHandler):
                handler.uninstall()
        await master.addons.get("proxyserver").servers.update([])
