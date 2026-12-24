"""Swaps private values for fakes of the same shape, and back again.

A fake is computed from the real value and a secret key, so the same value always gets the same fake.
Pairs are kept in one encrypted file. Its key lives in the macOS Keychain.
"""
import base64
import datetime
import hashlib
import hmac
import json
import os
import re
import secrets
import urllib.parse
from bisect import bisect_left
from pathlib import Path
from string import ascii_lowercase as LOWER, ascii_uppercase as UPPER, digits as DIGITS

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from parda import detect
from parda.words import ADDRESS_WORDS, ALSO_WORDS, CITIES, FAKE_HINDI_NAMES, FAKE_NAMES, NOT_NAMES, STREET_WORDS

FOLDER = Path.home() / "Library/Application Support/Parda"
FILE_MARK = b"PARDA1"
FORGET_AFTER_DAYS = 30
SHORTEST_FAKE = 10  # random characters; anything shorter could match normal text by accident when restoring
NUMBER_KINDS = {"phone", "card", "aadhaar", "bank account"}
NUMBER_GROUPS = {10: [(5, 5), (3, 3, 4)], 12: [(4, 4, 4)], 15: [(4, 6, 5)], 16: [(4, 4, 4, 4)]}
PUBLIC_MAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "yahoo.co.in",
               "yahoo.in", "icloud.com", "me.com", "proton.me", "protonmail.com", "rediffmail.com", "zoho.com"}
SHARED_ENDINGS = {"co", "com", "org", "net", "ac", "gov", "edu", "nic", "res"}  # the "co" in acme.co.in

POSTCODE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]? ?)(\d[A-Z]{2})\b", re.I)  # a British one covers about 15 houses, so it is as private as the street
PLACE_NUMBER = re.compile(r"(?<![\w/-])(?!\d{5})(?:[A-Za-z]{1,2}-?)?\d{1,4}(?:[-/]?[A-Za-z\d]+)*(?!\w)")  # 221, 15-A, 3rd, H-1/88, but not a PIN code
AI_KINDS = {"name", "address"}

ENCODED_NOTICE = "[Parda hid this text: it holds private values written as a hex dump or as spaced-out letters.]"


class VaultError(Exception):
    """The saved pairs cannot be read. Nothing should be sent until this is fixed."""


def load_key(folder=FOLDER, keychain_name="Parda"):
    """Parda's secret key from the macOS Keychain, created on first use."""
    from keyring.backends.macOS import Keyring  # named directly, so a plain-text fallback is never picked
    saved = Keyring().get_password(keychain_name, "vault key")
    if saved is None:
        if (Path(folder) / "vault").exists():
            raise VaultError(f"{folder} has saved values, but their key is missing from the Keychain")
        saved = base64.b64encode(secrets.token_bytes(32)).decode()
        Keyring().set_password(keychain_name, "vault key", saved)
    return base64.b64decode(saved)


class Vault:
    def __init__(self, key, path=None):
        self.path = Path(path) if path else None  # without a path, everything stays in memory
        self._file_key = hmac.digest(key, b"file", "sha256")
        self._fake_key = hmac.digest(key, b"fakes", "sha256")
        self.always, self.never = [], []  # the user's own lists
        self._pairs = {}  # real -> [fake, kind, day last used, pinned]
        self._to_fake = {}  # real -> fake, including other ways to write the same number
        self._to_real = {}  # fake -> real, including the two halves of an email
        self._tables = {}  # what restore() needs, built when first needed
        self._guesses = {}  # fingerprint of a text -> day, and where names.py found names in it
        self._words = {}  # each word of a hidden name or address, in small letters -> its fake word
        self._names = {}  # name words to hide wherever they appear -> only when written with a capital letter
        self._starts = {}  # first 8 letters -> known values to look for, so that thousands of them cost no time
        if self.path and self.path.exists():
            self._load()

    def learn(self, text, guesses):
        """Remember the (start, end, kind) that names.py found in this text, so that mask() hides them from now on."""
        merged = [tuple(f)[:3] for f in detect.merge([detect.Found(*g) for g in guesses])]
        self._guesses[_short_hash(text)] = [datetime.date.today().toordinal(), merged]
        for start, end, kind in merged:
            if self._make_fake(text[start:end], kind, 0, 0) != text[start:end]:
                self._fake_for(text[start:end], kind)
        self._changed = True

    def knows(self, text):
        return _short_hash(text) in self._guesses

    def mask(self, text, level="personal", new=True, label=""):
        """Returns the text with fakes, and the (kind, fake) pairs used. For label, see detect.find().

        Values hidden before stay hidden, even after the user picks a lower level or switches
        Parda off (new=False), so running chats still make sense.
        """
        if any(self.mask(plain, level, new)[1] for plain in detect.read_dumps(text)):
            return ENCODED_NOTICE, [("encoded text", "")]
        self._mask_encoded(text, level, new)
        out, used, last = [], [], 0
        for f, value in self._find(text, level, new, label):
            fake = self._fake_for(value, f.kind, f.keep)
            out += [text[last:f.start], fake]
            used.append((f.kind, fake))
            last = f.end
        return "".join(out) + text[last:], used

    def look(self, text, level="personal", label=""):
        """The (kind, value) pairs that mask() would hide. Nothing is remembered."""
        hidden_text = [*detect.read_dumps(text), *(plain for _, _, plain, _ in detect.decoded(text))]
        return [found for plain in hidden_text for found in self.look(plain, level)] + [(f.kind, value) for f, value in self._find(text, level, True, label)]

    def look_at_picture(self, text, level="personal", new=True):
        """The (start, end, kind, value) of everything to hide in text that was read from a picture."""
        extra = [detect.Found(start, end, "encoded text") for start, end, plain, _ in detect.decoded(text) if self.look(plain, level)]
        extra += [detect.Found(*m.span(), "encoded text") for m in detect.DUMP_LINE.finditer(text) if detect.read_dumps(text) and self.look("\n".join(detect.read_dumps(text)), level)]
        never = {n.lower() for n in self.never}
        extra += [f for f in detect.find_in_picture(text) if not detect.is_allowed(text[f.start:f.end].lower(), never)]
        return [(f.start, f.end, f.kind, value) for f, value in self._find(text, level, new, "", extra)]

    def changes(self, text, level="personal", new=True):
        """The (start, end, kind, fake) of everything to hide in the text of a Word, Excel or PowerPoint file."""
        self._mask_encoded(text, level, new)
        never = {n.lower() for n in self.never}
        more = [f for f in detect.find_in_file(text) if not detect.is_allowed(text[f.start:f.end].lower(), never)]
        return [(f.start, f.end, f.kind, self._fake_for(value, f.kind, f.keep)) for f, value in self._find(text, level, new, "", more)]

    def fake(self, value, kind):
        """The fake for a value that look_at_picture() found."""
        keep = max((f.keep for f in detect.find(value, "strict") if (f.start, f.end) == (0, len(value))), default=0)  # "sk-ant-" stays
        if kind in ("email", "upi") and not re.search("@|%40", value):
            kind = "id number"  # macOS misread the @
        return self._fake_for(value, kind, keep)

    def fake_for_file(self, written):
        """A short mark for a picture or document that stands as base64 in a text. It is not saved: the chat itself still has the file."""
        mark = "parda-hid-this-file-" + hmac.digest(self._fake_key, written.encode(), "sha256").hex()[:16]
        if mark not in self._to_real:
            self._to_real[mark] = written
            self._tables.clear()
        return mark

    def restore(self, text, in_json=False):
        """Put real values back. in_json=True for text that is itself JSON, where quotes need a backslash."""
        for fake, real in self._table(in_json)[0]:
            if fake in text:
                text = text.replace(fake, real)
        return text

    def unfinished(self, text, in_json=False):
        """How many characters at the end of text could be the start of a fake that is still arriving."""
        longest, names = self._table(in_json)[1:]
        for start in range(max(0, len(text) - longest), len(text)):
            tail = text[start:]
            i = bisect_left(names, tail)
            if i < len(names) and names[i].startswith(tail) and names[i] != tail:
                return len(tail)
        return 0

    def _table(self, in_json):
        if in_json not in self._tables:
            write = _in_json if in_json else str
            pairs = sorted(((write(f), write(r)) for f, r in self._to_real.items()), key=lambda p: -len(p[0]))
            self._tables[in_json] = pairs, len(pairs[0][0]) if pairs else 0, sorted(f for f, _ in pairs)
        return self._tables[in_json]

    def import_env(self, path):
        """Hide the private values of a .env file from now on. Returns what happens to each name."""
        text, result, at = Path(path).read_text(), {}, 0
        found = detect.find(text, "strict", self.always, self.never)
        for line in text.splitlines(keepends=True):
            name = re.match(r"\s*(?:export\s+)?(\w+)\s*=", line)
            values = [(text[f.start:f.end], f) for f in found if at <= f.start < at + len(line)]
            for value, f in values:
                self._fake_for(value, f.kind, f.keep, pinned=True)
            if name:
                result[name[1]] = "not private" if not values else \
                    "hidden everywhere" if all(_safe_alone(v) for v, _ in values) else "hidden next to its name"
            at += len(line)
        self.save_new_pairs()
        return result

    # ---- Finding values ----

    def _find(self, text, level, new, label, extra=()):
        rules = "strict" if level == "strict" else "personal"
        found = detect.find(text, rules, self.always, self.never, label)
        found += [*self._seen_before(text), *extra]
        sure = detect.merge([f for f in found if f.kind not in AI_KINDS])
        people = detect.merge([*(f for f in found if f.kind in AI_KINDS), *self._names_in(text)])
        for f in sorted([*sure, *_without(people, sure)]):
            value = text[f.start:f.end]
            if f.kind in AI_KINDS and self._make_fake(value, f.kind, 0, 0) == value:
                continue  # an address like "Flat 402, Second Floor" says nothing
            known = value in self._to_fake or new and (f.kind in detect.LEVELS[level] or f.kind == "encoded text")
            if known and value not in self._to_real:  # a fake is never hidden again
                yield f, value

    def _mask_encoded(self, text, level, new):
        """A fake for base64 or hex text is the same text with fakes in it, encoded again."""
        for start, end, plain, encode in detect.decoded(text):
            value = text[start:end]
            if value not in self._to_fake and value not in self._to_real:
                masked, used = self.mask(plain, level, new)
                if used:
                    self._remember(value, encode(masked), "encoded text")

    def _seen_before(self, text):
        """A password found in .env is still private when it later shows up without its label."""
        never = {n.lower() for n in self.never}
        for start in self._starts.keys() & {text[i:i + 8] for i in range(len(text) - 7)}:
            for spelling, (real, kind, number) in self._starts[start].items():
                if spelling not in text or detect.is_allowed(real.lower(), never):
                    continue
                for i in detect.positions(text, spelling):
                    around = text[max(0, i - 1):i] + text[i + len(spelling):][:1]
                    if not (number and any(c.isdigit() for c in around)):  # part of a longer number
                        yield detect.Found(i, i + len(spelling), kind)

    def _names_in(self, text):
        """Names and addresses the AI found here, and name words found anywhere before."""
        allowed = {word for entry in self.never for word in detect.WORD.findall(entry.lower())} if self.never else set()
        guesses = self._guesses[_short_hash(text)][1] if self._guesses and _short_hash(text) in self._guesses else ()
        fakes = set(self._words.values()) if guesses else set()
        for start, end, kind in guesses:
            if not all(w in allowed or w in fakes for w in detect.WORD.findall(text[start:end].lower())):
                yield detect.Found(start, end, kind)
        if not self._names:
            return
        text = detect.WRITTEN_BREAK.sub(detect.real_break, text)
        for m in detect.WORD.finditer(text):
            capital_only = self._names.get(m[0].lower())
            if capital_only is None or capital_only and m[0].islower() or m[0].lower() in allowed:
                continue
            if not detect.in_identifier(text, *m.span()):
                yield detect.Found(*m.span(), "name")

    # ---- Making fakes ----

    def _fake_for(self, real, kind, keep=0, pinned=False):
        today = datetime.date.today().toordinal()
        if any(fake in real for fake in self._to_real):  # only part of it was hidden before
            real = self.restore(real)
        if real not in self._pairs:
            fake = self._to_fake.get(real)
            for attempt in range(100):
                if fake and (kind in AI_KINDS or fake != real and real not in fake and self._to_real.get(fake, real) == real):
                    break
                fake = self._make_fake(real, kind, keep, attempt)
            else:
                raise VaultError(f"could not make a fake for this {kind}")
            self._remember(real, fake, kind, pinned)
        pair = self._pairs[real]
        if pair[2] != today or pinned > pair[3]:
            pair[2], pair[3], self._changed = today, pinned or pair[3], True
        return pair[0]

    def _remember(self, real, fake, kind, pinned=False):
        self._pairs[real] = [fake, kind, datetime.date.today().toordinal(), pinned]
        self._link(real, fake, kind)
        self._changed = True

    def _link(self, real, fake, kind):
        if kind in ("name", "address"):
            self._link_words(real, fake, kind)
        self._to_fake[real], self._to_real[fake] = fake, real
        for write in (_in_json, _in_url, _out_of_json):  # the same value as other files would write it
            if write(real) != real:
                self._to_fake.setdefault(write(real), write(fake))
                self._to_real.setdefault(write(fake), write(real))
        number = _is_number(real, kind)
        if kind not in ("email", "upi", "phone"):  # the rules find those anywhere, no label needed
            for spelling in _spellings(real, kind) if number else {real, _in_json(real), _in_url(real)}:
                if _safe_alone(spelling) or kind == "name" and " " in spelling:
                    self._starts.setdefault(spelling[:8], {})[spelling] = real, kind, number
        if number:
            for r, f in zip(_spellings(real, kind), _spellings(fake, kind)):
                self._to_fake.setdefault(r, f)
                self._to_real.setdefault(f, r)
        if kind == "email":  # the model may write only the name or only the domain
            for r, f in zip(re.split("@|%40", real), re.split("@|%40", fake)):
                if r != f:
                    self._to_real.setdefault(f, r)
        self._tables = {}

    def _link_words(self, real, fake, kind):
        """The reply may use only a first name or a street, so every word can be turned back on its own."""
        for r, f in zip(POSTCODE.finditer(real), POSTCODE.finditer(fake)):
            self._to_real.setdefault(f[0], r[0])
        numbers = PLACE_NUMBER.findall(real)[1:] if kind == "address" else []
        invented = [f for r, f in zip(re.findall(r"[^\s,]+", real), re.findall(r"[^\s,]+", fake)) if PLACE_NUMBER.match(r) and not re.search(r"\d", f)]
        for r, f in zip(numbers, invented):  # see _fake_numbers
            f = detect.WORD.match(f)[0]
            self._words[r.lower()] = f.lower()
            for write in (str.capitalize, str.lower, str.upper):
                self._to_real.setdefault(write(f), r)
        words = () if invented else zip(detect.WORD.findall(POSTCODE.sub(" ", real)), detect.WORD.findall(POSTCODE.sub(" ", fake)))
        for r, f in words:
            low = r.lower()
            if low == f.lower():
                continue
            self._words[low] = f.lower()
            normal_word = any(low in words for words in (ALSO_WORDS, NOT_NAMES, CITIES, ADDRESS_WORDS))
            if kind == "name" and len(low) > 2 and low.isascii() and not normal_word:  # there is no dictionary to check Hindi with
                self._names[low] = len(low) == 3 or detect.in_dictionary(low)
            usual = r if not r.islower() and not r.isupper() else r.capitalize()  # DeShawn stays DeShawn
            for write_r, write_f in ((usual, f.capitalize()), (low, f.lower()), (r.upper(), f.upper())):
                self._to_real.setdefault(write_f, write_r)
                if kind == "name":
                    self._to_fake.setdefault(write_r, write_f)
        if kind == "address":  # "17 Harrow Lane" is private without the rest too
            for r, f in zip(re.split(r" *[,\n]\s*", real), re.split(r" *[,\n]\s*", fake)):
                if r != f and " " in r and len(r) >= 8:
                    self._to_fake.setdefault(r, f)
                    self._starts.setdefault(r[:8], {})[r] = r, kind, False

    def _fake_word(self, word):
        low = word.lower()
        fake = self._words.get(low)
        for attempt in range(1000):
            if fake:
                break
            parts = FAKE_HINDI_NAMES if re.search(r"[\u0900-\u097f]", word) else FAKE_NAMES
            pick = self._picker(f"{attempt}|name|{low}", 8)
            fake = "".join(pick(choices) for choices in parts) + (pick(parts[1]) + pick(parts[2]) if attempt > 20 else "")
            if fake in self._words.values():
                fake = None
        self._words[low] = fake
        return fake.upper() if word.isupper() and len(word) > 1 else fake if word.islower() else fake.capitalize()

    def _picker(self, seed, size):
        stream = iter(hashlib.shake_256(self._fake_key + seed.encode("utf-8", "surrogatepass")).digest(size))
        return lambda choices: choices[next(stream) % len(choices)]

    def _make_fake(self, real, kind, keep, attempt):
        def picker(seed):
            return self._picker(f"{attempt}|{seed}", 2 * len(real) + 64)

        if kind == "name":
            return detect.WORD.sub(lambda m: self._fake_word(m[0]) if len(m[0]) > 1 else m[0], real)
        if kind == "address":
            # Numbers stay: without the street they say nothing, and a changed one could end up in a real letter unnoticed.
            pieces, last = [], 0
            for m in POSTCODE.finditer(real):
                pieces += [self._fake_address(real[last:m.start()]), m[1] + _scramble(m[2], picker(m[0].upper()))]
                last = m.end()
            fake = "".join(pieces) + self._fake_address(real[last:])
            return fake if fake != real else self._fake_numbers(real)
        if kind in ("email", "upi"):
            local, at, domain = re.split("(@|%40)", real, maxsplit=1)
            pick = picker(f"{local}@{domain}")
            name = "user" + "".join(pick(LOWER + DIGITS) for _ in range(SHORTEST_FAKE))
            return name + at + (domain if kind == "upi" else _fake_domain(domain, picker(domain)))
        if _is_number(real, kind):
            core = _core(real, kind)
            return _write_over(real, _fake_number(core, kind, picker(core)))
        if kind == "pan":
            return _scramble(real, picker(real), same=(3,))  # the 4th letter says person or company
        if kind == "gstin":
            return _scramble(real, picker(real), same=(0, 1, 5, 13))  # state, person or company, fixed Z
        if kind == "ifsc":
            return _scramble(real, picker(real), same=range(5))  # the bank is public, the branch is not
        if kind == "date of birth":
            return _fake_date(real, picker(real))
        if kind == "ip address":
            pick = picker(real)
            return "198.18." + ".".join(str(100 + pick(range(156))) for _ in range(2))  # reserved for testing
        seed = real.lower() if kind == "custom" else real  # Acme and ACME get the same letters
        return _scramble(real, picker(seed), same=range(keep), pad=True)

    def _fake_address(self, text):
        def swap(m):
            next_word = re.match(r" +(\w+)", text[m.end():])
            word, names_a_street = m[0].lower(), next_word and next_word[1].lower() in STREET_WORDS
            says_little = word in STREET_WORDS or word in CITIES or word in ADDRESS_WORDS and not names_a_street
            return m[0] if len(word) < 3 or says_little else self._fake_word(m[0])
        return re.sub(r"(?<!\w)" + detect.WORD.pattern + r"(?!\w)", swap, text)

    def _fake_numbers(self, text):
        """ "House 221, Sector 15-A" has no word to hide, so every number after the first becomes an invented word."""
        numbers = [m.start() for m in PLACE_NUMBER.finditer(text)][1:]
        return PLACE_NUMBER.sub(lambda m: self._fake_word(m[0].lower()).capitalize() if m.start() in numbers else m[0], text)

    # ---- The encrypted file ----

    _changed = False

    def save(self):
        """Call after editing the always and never lists."""
        if self.path:
            data = json.dumps({"pairs": self._pairs, "guesses": self._guesses, "always": self.always, "never": self.never}).encode()
            nonce = secrets.token_bytes(12)
            sealed = FILE_MARK + nonce + AESGCM(self._file_key).encrypt(nonce, data, FILE_MARK)
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            draft = self.path.with_name(self.path.name + ".new")
            with os.fdopen(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as file:
                file.write(sealed)
            os.replace(draft, self.path)  # in one step, so a crash never leaves half a file
        self._changed = False

    def save_new_pairs(self):
        """Call after mask(), before the masked text goes anywhere. Without the pair, a fake can never be turned back."""
        if self._changed:
            self.save()

    def _load(self):
        sealed, start = self.path.read_bytes(), len(FILE_MARK)
        try:
            data = AESGCM(self._file_key).decrypt(sealed[start:start + 12], sealed[start + 12:], sealed[:start])
        except (InvalidTag, ValueError) as error:
            raise VaultError(f"{self.path} is damaged or belongs to another key") from error
        saved = json.loads(data)
        self.always, self.never = saved["always"], saved["never"]
        oldest = datetime.date.today().toordinal() - FORGET_AFTER_DAYS
        self._guesses = {text: found for text, found in saved.get("guesses", {}).items() if found[0] >= oldest}
        for real, (fake, kind, day, pinned) in saved["pairs"].items():
            if pinned or day >= oldest:
                self._pairs[real] = [fake, kind, day, pinned]
                self._link(real, fake, kind)


def _in_json(value):
    return json.dumps(value, ensure_ascii=False)[1:-1]


def _out_of_json(value):
    try:
        return json.loads(f'"{value}"') if "\\" in value else value
    except ValueError:
        return value


def _in_url(value):
    return urllib.parse.quote(value, safe="", errors="replace")


def _short_hash(text):
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:24]


def _without(found, others):
    """Cut the others out, so that a phone number inside an address gets its own fake."""
    for f in found:
        start = f.start
        for o in others:
            if start < o.end and o.start < f.end:
                if start < o.start:
                    yield f._replace(start=start, end=o.start)
                start = o.end
        if start < f.end:
            yield f._replace(start=start)


def _safe_alone(value):
    """Can this be hidden wherever it appears? Not "postgres" or "1234": they are normal text elsewhere."""
    return len(value) >= 12 or len(value) >= 8 and any(not c.isalpha() and c not in " _-." for c in value)


def _scramble(value, pick, same=(), pad=False):
    """Letters become other letters, digits other digits. Symbols stay, so quoting in code still works."""
    out, changed = [], 0
    for i, c in enumerate(value):
        if i in same or c.isascii() and not c.isalnum() or c.isspace():
            out.append(c)
            continue
        first_digit = i == 0 and c in DIGITS[1:]  # 0482 would not be a valid number in JSON
        out.append(pick(DIGITS[1:] if first_digit else DIGITS if c.isdigit() else UPPER if c.isupper() else LOWER))
        changed += 1
    if pad:
        extra = DIGITS if value.isdigit() else (UPPER if value.isupper() else LOWER) + DIGITS
        out += [pick(extra) for _ in range(SHORTEST_FAKE - changed)]
    return "".join(out)


def _fake_date(date, pick):
    """Another date that exists, however it is written: 14/08/1991, 1991-08-14, 14 AUG 1991."""
    def swap(m):
        if len(m[0]) > 3:  # a year, or a day as Excel counts them
            return str(int(m[0]) - 9 + pick(range(8)))
        return str(1 + pick(range(12))).zfill(len(m[0]))
    return re.sub(r"\d+", swap, date)


def _fake_domain(domain, pick):
    if domain.lower() in PUBLIC_MAIL:
        return domain
    parts = domain.split(".")
    ending = parts[-2:] if len(parts) > 2 and parts[-2].lower() in SHARED_ENDINGS else parts[-1:]
    return ".".join(["".join(pick(LOWER) for _ in range(SHORTEST_FAKE)), *ending])


def _core(number, kind):
    """The digits that matter: a phone number is the same with or without +91."""
    found = detect.digits(number)
    return found[-10:] if kind == "phone" else found


def _fake_number(core, kind, pick):
    """Looks right, but a fake card or Aadhaar fails its checksum, so it can never be somebody's real one."""
    first = core[0] if kind in ("phone", "card") else pick(DIGITS[2:])
    fake = first + "".join(pick(DIGITS) for _ in core[1:])
    checksum = {"card": detect.luhn_ok, "aadhaar": detect.verhoeff_ok}.get(kind)
    if checksum and checksum(fake):
        fake = fake[:-1] + str((int(fake[-1]) + 1) % 10)
    return fake


def _write_over(number, new_digits):
    """Put new digits into the old spacing, from the right, so a country code stays."""
    out, left = list(number), list(new_digits)
    for i in range(len(out) - 1, -1, -1):
        if out[i] in DIGITS and left:
            out[i] = left.pop()
    return "".join(out)


def _is_number(value, kind):
    return kind in NUMBER_KINDS and len(detect.digits(value)) >= 9  # shorter ones, like a CVV, are treated as text


def _spellings(number, kind):
    """The usual ways to write the same number."""
    core = _core(number, kind)
    written = [core]
    for groups in NUMBER_GROUPS.get(len(core), []):
        cuts = [sum(groups[:n]) for n in range(len(groups) + 1)]
        parts = [core[a:b] for a, b in zip(cuts, cuts[1:])]
        written += [" ".join(parts), "-".join(parts)]
    return written
