"""Finds names and addresses with a small AI model that runs on this Mac. Optional: Parda works without it.

Only data files are downloaded, never code, and each must match the checksum below. After that, nothing here uses the network.
"""
import hashlib
import re
import ssl
import time
import urllib.request
from bisect import bisect_right
from pathlib import Path
from typing import NamedTuple

import certifi
import numpy as np
from tokenizers import Tokenizer

from parda.detect import WORD, in_dictionary, in_identifier
from parda.words import CITIES, ENGLISH_TOO, HINDI_WORDS, NOT_NAMES

TRACER = "https://huggingface.co/perplexity-ai/PII-Tracer-MLX/resolve/015ceb51ade576a3da77edf1a387a86ce24adb89/"
MERIDIAN = "https://huggingface.co/plingampally/meridianpii-hi-v2/resolve/ac84119732a1a1e75392fbc9b49a3a1f430e668e/"
FILES = [  # where it is kept, where it comes from, its size, its SHA-256
    ("tracer/weights.safetensors", TRACER + "weights.safetensors", 779_459_602,
     "1c26cb29bbf4f71261aeb851130ffc8fd79d6e79c8e58730ef6e89a92f510250"),
    ("tracer/tokenizer.json", TRACER + "tokenizer.json", 11_422_936,
     "cae14d1c8dda080f23792355b0692b826bf1f1da3c86ebc1b37548a391cf6526"),
    ("meridian/model.onnx", MERIDIAN + "onnx/model_quantized.onnx", 58_024_582,
     "0a60415537461aed8e7380da01d051f23e962a1c540129a94ba4f3925e26be56"),
    ("meridian/tokenizer.json", MERIDIAN + "tokenizer.json", 6_435_393,
     "ee75e49a099f72f2353848dc450773becf0c2cb148a5ba93749693d56a7cbb8b"),
    ("meridian/config.json", MERIDIAN + "config.json", 2_379,
     "42f0239d2a92f7b5ab9c88bccafe00c4a0036dbf612e2c35ba90967075ec103d"),
]
# How sure a model must be. Chosen on the bench/dev_cases files: lower finds more names and also hides more harmless words.
SURE_NAME, SURE_ADDRESS = 0.15, 0.2
SURE_SMALL, SURE_SMALL_HINDI, SURE_SMALL_ENGLISH = 0.3, 0.15, 0.5  # the small model
SURE_NORMAL_WORD = 0.5  # for one word that is in the dictionary, such as "guard" or "rohan", written in small letters

TWO_CAPITALS = r"(?:Mc|Mac|De|Di|Du|La|Le|Van|Von|Fitz)[A-Z][a-z]+$"  # other words like fileName or DataFrame come from code


class Finder:
    """Both models together. PII-Tracer decides. It is weak in Hinglish, so there Meridian's finds count too.
    It also tends to miss the second name in "Priya and Rohan", so Meridian reads every line that has a name.

    PII-Tracer needs about a second for 1,000 words, so in a very long text Meridian, ten times faster, reads the rest.
    """

    LONG = 20_000  # characters
    REST_AFTER = 600  # seconds without work; then the models leave memory. Loading them again takes about half a second.

    def __init__(self, folder):
        self.folder, self.tracer, self.meridian, self.last_used = Path(folder), None, None, 0

    def load(self):
        self.tracer = Tracer(self.folder / "tracer")
        self.meridian = Meridian(self.folder / "meridian", floor=SURE_SMALL_HINDI)

    def rest(self):
        """Call now and then, in the thread that calls find()."""
        if self.tracer and time.monotonic() - self.last_used > self.REST_AFTER:
            clear = self.tracer.mx.clear_cache
            self.tracer = self.meridian = None
            clear()

    def find(self, text):
        """(start, end, kind) of every name and address, in no fixed order."""
        lines = prose_lines(text)
        if not lines:
            return []
        if not self.tracer:
            self.load()
        self.last_used = time.monotonic()
        read = 0
        for count, (start, end) in enumerate(lines):
            read += end - start
            if read > self.LONG:
                break
        else:
            count = len(lines)
        lines, rest = lines[:max(1, count)], lines[max(1, count):]
        guesses = [g for g in self._guess(self.tracer, text, lines) if g.score >= (SURE_NAME if g.kind == "name" else SURE_ADDRESS)]
        if is_hindi(text):
            guesses += [g for g in self._guess(self.meridian, text, lines) if g.kind == "name"]
        elif names := [start for start, _, kind in clean(text, guesses) if kind == "name"]:
            same_line = [(a, b) for a, b in lines if any(a <= start < b for start in names)]
            guesses += [g for g in self._guess(self.meridian, text, same_line)
                        if g.kind == "name" and g.score >= SURE_SMALL_ENGLISH and not _is_normal_word(text[g.start:g.end])]
        return clean(text, guesses + [g for g in self._guess(self.meridian, text, rest) if g.score >= SURE_SMALL])

    def _guess(self, model, text, lines):
        """Let a model read only these lines, and say where its guesses are in the whole text."""
        joined, places = [], []  # places: where a line starts in the joined text, and in the whole text
        at = 0
        for start, end in lines:
            places.append((at, start, end))
            joined.append(text[start:end])
            at += end - start + 1
        out = []
        for g in model.find("\n".join(joined)):
            for at, start, end in places[max(0, bisect_right(places, (g.start, len(text), 0)) - 1):]:
                if at >= g.end:
                    break
                a, b = max(start, start + g.start - at), min(end, start + g.end - at)
                if g.kind == "address" and out and g.start < at and text[out[-1].end:a] == "\n":  # it goes on in the next line
                    out[-1] = out[-1]._replace(end=b)
                elif a < b:
                    out.append(g._replace(start=a, end=b))
        return out


# ---- Getting the models ----

def is_downloaded(folder):
    return all((Path(folder) / name).is_file() and (Path(folder) / name).stat().st_size == size for name, _, size, _ in FILES)


def download(folder, progress=lambda share: None):
    """Fetch what is missing. A file with a wrong checksum is thrown away."""
    total, done = sum(size for _, _, size, _ in FILES), 0
    for name, url, size, checksum in FILES:
        target = Path(folder) / name
        if not (target.is_file() and target.stat().st_size == size):
            target.parent.mkdir(parents=True, exist_ok=True)
            draft, seen = target.with_name(target.name + ".part"), hashlib.sha256()
            with urllib.request.urlopen(url, timeout=60, context=ssl.create_default_context(cafile=certifi.where())) as reply, open(draft, "wb") as file:
                while chunk := reply.read(1 << 20):
                    file.write(chunk)
                    seen.update(chunk)
                    progress((done + file.tell()) / total)
            if seen.hexdigest() != checksum:
                draft.unlink()
                raise ValueError(f"{name} is not the file that was expected")
            draft.replace(target)
        done += size


# ---- Which lines are worth reading ----

LINE = re.compile(r"^(?: *\d+(?:\t|→))?(.*)$", re.M)  # Claude Code puts line numbers before what it reads from a file
CODE = re.compile(r"""
    [\w\])]\(\S | \(\)                                            # a call
  | [{;\\]\s*$ | ^\s*[\[\](){},;]*\s*$                              # ends or consists of brackets
  | \s[=!<>+*/&|-]?=[=>]?\s | => | -> | :: | </?\w+(?:\s[^>@]*)?/?> | \$[{(]   # operators and tags
  | ^\s*(?:import|from|def|class|return|const|let|var|function|export|public|private|static|async|await|elif|else|try|except
        |raise|fn|func|package|using|\#include|@\w+|\$|>>>|\+\+\+|---|@@)(?:\s|$)
  | ^[-dl][rwx-]{9} | ^\S*/\S*$                                       # lists of files
  | ^\W*\d{4}-\d\d-\d\d[T ]\d\d: | ^\W*[A-Z][a-z]{2}\s+\d+\s\d\d:\d\d | \b(?:INFO|DEBUG|WARN|WARNING|ERROR|TRACE)\b   # logs
""", re.X)


QUOTED_NAME = re.compile(r"""(["'])(?:[A-Z][\w.'-]+(?:\ [A-Z][\w.'-]+){1,3} | (?=[^"'\n]*\d)(?=[^"'\n]*[A-Z])[^"'\n]+,\ [^"'\n]+)\1""", re.X)
# VALUES ('Priya Sharma', '17 Harrow Lane, Leeds') is code, but holds a name and an address


def prose_lines(text):
    """Where each line starts and ends that may hold names. Code and logs are left out. The rules still check those."""
    out, code, words = [], 0, 0
    for line in LINE.finditer(text):
        start, end = line.span(1)
        if WORD.search(text, start, end) and CODE.search(line[1][:400]) and not QUOTED_NAME.search(line[1][:2000]):
            code += 1
        else:
            out.append((start, end))  # empty lines too: the model understands a letter better with them
            words += bool(WORD.search(text, start, end))
    if code > words / 3:  # mostly code, so its comments and indented lines are part of it
        out = [(a, b) for a, b in out if QUOTED_NAME.search(text[a:b]) or not re.match(r"\s|#|//|\*|/\*|--|\"|$", text[a:b])]
    return out if any(WORD.search(text, a, b) for a, b in out) else []


def is_hindi(text):
    """Hindi letters, or at least two different Hindi words in English letters."""
    return bool(re.search(r"[\u0900-\u097f]", text)) or len(HINDI_WORDS.intersection(re.findall(r"[a-z]+", text.lower())) - ENGLISH_TOO) >= 2


def clean(text, guesses):
    """(start, end, kind) for the guesses that make sense, cut to whole words."""
    out = []
    for start, end, kind, score in guesses:
        if kind == "name":  # "Priya Sharma,Pune" in a table is a name and a city
            for part in re.finditer(r"[^,;|\t\n]+", text[start:end]):
                out += _clean_name(text, start + part.start(), start + part.end(), score)
        else:
            out += _clean_address(text, start, end)
    return out


def _words(text, start, end):
    """The words that this part touches, also when it starts or ends in the middle of one."""
    return [m for m in WORD.finditer(text, max(0, start - 40), end + 40) if m.start() < end and start < m.end()]


def _clean_name(text, start, end, score):
    words = _words(text, start, end)
    while words and _not_a_name(words[0][0]):
        words.pop(0)
    while words and _not_a_name(words[-1][0]):
        words.pop()
    if len(words) == 1:
        word = words[0][0]
        if len(word) < 4 and word.isupper() or word.islower() and score < SURE_NORMAL_WORD and in_dictionary(word):
            return
    if words:
        start, end = words[0].start(), words[-1].end()
        if not (text[start:end].lower() in CITIES or re.search(r"[\d_@/\\]", text[start:end]) or in_identifier(text, start, end)):
            yield start, end, "name"


def _clean_address(text, start, end):
    words = _words(text, start, end)
    if len(words) > 1:
        start, end = min(start, words[0].start()), max(end, words[-1].end())  # it can start or end with a number
        start += re.match(r"(?:[^\d,]*:)?[\s,.;:]*", text[start:end]).end()  # "Address: "
        value = text[start:end].rstrip(" ,.;:?!\n")
        if re.search(r"[\d,]", value) and re.search(r"\s", value):  # not ap-south-1
            yield start, start + len(value), "address"


def _not_a_name(word):
    return word.lower() in NOT_NAMES or len(word) < 2 or bool(re.search(r"[a-z][A-Z]", word) and not re.match(TWO_CAPITALS, word))


def _is_normal_word(value):
    """One word such as "Strong", which only has a capital letter because a sentence starts with it."""
    words = WORD.findall(value)
    return len(words) == 1 and in_dictionary(words[0].lower())


class Guess(NamedTuple):
    start: int
    end: int
    kind: str  # "name" or "address"
    score: float  # 0 to 1


class Tracer:
    """PII-Tracer by Perplexity (MIT licence): a Qwen3 text model that reads in both directions and labels each token."""

    KINDS = ["name", "email", "phone", "address", "url", "date", "account", "secret", "other"]  # in the model's order
    WINDOW, OVERLAP = 1024, 128  # tokens read at once

    def __init__(self, folder, lean=0.0):
        import mlx.core as mx
        self.mx, self.lean = mx, lean  # lean > 0 finds more and is wrong more often
        mx.set_cache_limit(256 * 2 ** 20)  # it keeps used memory for later, and without a limit that grew to 10 GB
        self.weights = mx.load(str(Path(folder) / "weights.safetensors"))
        self.tokenizer = _tokenizer(folder)
        self.layers = 1 + max(int(name.split(".")[2]) for name in self.weights if name.startswith("backbone.layers."))

    def find(self, text):
        tokens = self.tokenizer.encode(text, add_special_tokens=False)
        found = []
        for start in range(0, max(1, len(tokens.ids) - self.OVERLAP), self.WINDOW - self.OVERLAP):
            ids, places = tokens.ids[start:start + self.WINDOW], tokens.offsets[start:start + self.WINDOW]
            if ids:
                found += self._spans(self._read(ids), places)
        return [g for g in found if g.kind in ("name", "address")]

    def _read(self, ids):
        """How likely each label is for each token."""
        mx, w = self.mx, self.weights
        size = len(ids)

        def linear(name, x):
            return mx.quantized_matmul(x, w[name + ".weight"], w[name + ".scales"], w[name + ".biases"], group_size=64, bits=8)

        def norm(name, x):
            return mx.fast.rms_norm(x, w[name + ".weight"], 1e-6)

        def heads(name, x):
            return linear(f"{name}_proj", x).reshape(1, size, -1, 128)

        x = w["backbone.embed_tokens.weight"][mx.array([ids])]
        for i in range(self.layers):
            at = f"backbone.layers.{i}."
            y, me = norm(at + "input_layernorm", x), at + "self_attn."
            q, k = (mx.fast.rope(norm(f"{me}{n}_norm", heads(me + n, y)).transpose(0, 2, 1, 3), 128, traditional=False,
                                 base=1_000_000, scale=1.0, offset=0) for n in "qk")
            v = heads(me + "v", y).transpose(0, 2, 1, 3)
            y = mx.fast.scaled_dot_product_attention(q, k, v, scale=128 ** -0.5)  # no mask, so it reads in both directions
            x = x + linear(me + "o_proj", y.transpose(0, 2, 1, 3).reshape(1, size, -1))
            y, me = norm(at + "post_attention_layernorm", x), at + "mlp."
            gate = linear(me + "gate_proj", y)
            x = x + linear(me + "down_proj", gate * mx.sigmoid(gate) * linear(me + "up_proj", y))
        x = norm("backbone.norm", x).astype(mx.float32)[0]
        return np.array(x @ w["token_cls_head.weight"].T + w["token_cls_head.bias"])

    def _spans(self, scores, places):
        """The best chain of labels. Label 0 is "nothing", then every kind has Begin, Inside, End and Single."""
        count = scores.shape[1]
        sure = np.exp(scores - scores.max(1, keepdims=True))
        sure /= sure.sum(1, keepdims=True)
        scores = scores - self.lean * (np.arange(count) == 0)
        part = np.array([-1, *(i % 4 for i in range(count - 1))])  # 0 Begin, 1 Inside, 2 End, 3 Single
        kind = np.array([-1, *(i // 4 for i in range(count - 1))])
        open_, more = np.isin(part, (0, 1)), np.isin(part, (1, 2))
        allowed = np.where(open_[:, None], more[None] & (kind[:, None] == kind[None]), ~more[None])
        step = np.where(allowed, 0.0, -np.inf)
        best, back = np.where(more, -np.inf, scores[0]), []
        for row in scores[1:]:
            ways = best[:, None] + step
            back.append(ways.argmax(0))
            best = ways.max(0) + row
        label = int(np.where(open_, -np.inf, best).argmax())
        path = [label]
        for pointers in reversed(back):
            path.append(label := int(pointers[label]))
        path.reverse()
        spans, first = [], 0
        for i, label in enumerate(path):
            if part[label] in (0, 3):
                first = i
            if part[label] in (2, 3):
                k = kind[label]
                score = float(sure[first:i + 1, 1 + 4 * k:5 + 4 * k].sum(1).mean())
                spans.append(Guess(places[first][0], places[i][1], self.KINDS[k], score))
        return spans


class Meridian:
    """meridianpii-hi-v2 by plingampally (CC BY 4.0): a 58 MB model for Hindi, Hinglish and Indian English."""

    KINDS = {"GIVEN_NAME": "name", "SURNAME": "name", "BUILDING_NUMBER": "address", "STREET_NAME": "address", "SECONDARY_ADDRESS": "address"}
    WINDOW, OVERLAP = 384, 64

    def __init__(self, folder, floor=0.15):
        import json

        import onnxruntime
        folder = Path(folder)
        self.floor = floor
        self.tokenizer = _tokenizer(folder)
        self.model = onnxruntime.InferenceSession(str(folder / "model.onnx"), providers=["CPUExecutionProvider"])
        labels = json.loads((folder / "config.json").read_text())["id2label"]
        names = [labels[str(i)].partition("-")[2] for i in range(len(labels))]
        self.columns = {kind: [i for i, n in enumerate(names) if self.KINDS.get(n) == kind] for kind in ("name", "address")}

    def find(self, text):
        tokens = self.tokenizer.encode(text, add_special_tokens=False)
        begin, end = self.tokenizer.token_to_id("<s>"), self.tokenizer.token_to_id("</s>")
        found = []
        for start in range(0, max(1, len(tokens.ids) - self.OVERLAP), self.WINDOW - self.OVERLAP):
            ids, places = tokens.ids[start:start + self.WINDOW], tokens.offsets[start:start + self.WINDOW]
            if not ids:
                continue
            row = np.array([[begin, *ids, end]], dtype=np.int64)
            scores = self.model.run(None, {"input_ids": row, "attention_mask": np.ones_like(row), "token_type_ids": np.zeros_like(row)})[0][0, 1:-1]
            sure = np.exp(scores - scores.max(1, keepdims=True))
            sure /= sure.sum(1, keepdims=True)
            for kind, columns in self.columns.items():
                found += _runs(text, places, sure[:, columns].sum(1), kind, self.floor)
        return found


def _tokenizer(folder):
    made = Tokenizer.from_file(str(Path(folder) / "tokenizer.json"))
    made.no_truncation()  # some files say "cut after 512 tokens", and the rest would silently go unchecked
    made.no_padding()
    return made


def _runs(text, places, sure, kind, floor):
    """Join neighbouring tokens above the floor into one guess."""
    out = []
    for (start, end), score in zip(places, sure):
        if score < floor or start == end:
            continue
        if out and not text[out[-1][1]:start].strip():
            out[-1] = out[-1][0], end, out[-1][2] + [score]
        else:
            out.append((start, end, [score]))
    return [Guess(start, end, kind, float(max(scores))) for start, end, scores in out]
