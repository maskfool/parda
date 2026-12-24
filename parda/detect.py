"""Finds private values in text, using rules only: no AI, no network, nothing remembered.

find() returns where each private value starts and ends. Replacing them is vault.py's job.
"""
import base64
import binascii
import functools
import ipaddress
import re
from pathlib import Path
from typing import NamedTuple


class Found(NamedTuple):
    start: int
    end: int
    kind: str
    keep: int = 0  # leading characters that are not private, such as "sk-proj-"


SECRETS = {"api key", "random key", "password", "private key", "cookie", "custom"}
PERSONAL = SECRETS | {"email", "phone", "card", "bank account", "ifsc", "upi", "date of birth",
                      "aadhaar", "pan", "gstin", "id number", "name", "address"}  # the last two come from names.py
STRICT = PERSONAL | {"ip address", "random string"}
LEVELS = {"secrets": SECRETS, "personal": PERSONAL, "strict": STRICT}


def find(text, level="personal", always=(), never=(), label=""):
    """Every private value in text, in order and without overlaps.

    label is the field name when text is a value taken out of JSON, as in {"db_password": text}.
    """
    in_field = []
    if label and len(text) <= 400 and "\n" not in text:
        before = f'"{label}": "'
        plain = re.sub(r"[\"'`\\]", "_", text)  # so a quote inside the value does not end it early
        in_field = [f._replace(start=f.start - len(before), end=f.end - len(before))
                    for f in find(f'{before}{plain}"', level, never=never)]
        in_field = [f for f in in_field if f.start >= 0 and f.end <= len(text)]
    text = WRITTEN_BREAK.sub(real_break, text)
    low = _lower(text)
    kinds = LEVELS[level]
    found = [*_keys(text), *_private_keys(text), *_labelled_secrets(text, low), *_logins(text, low), *_columns(text, low)]
    if level != "secrets":
        found += [*_emails_and_upi(text), *_numbers(text), *_labelled_ids(low)]
    found += _random_strings(text, strict=level == "strict")
    if level == "strict":
        found += _ip_addresses(text)
    never = {n.lower() for n in never}
    found = [f for f in [*in_field, *found] if f.kind in kinds and not is_allowed(low[f.start:f.end], never)]
    if re.search(r"(?:^|_|[a-z])(?:id|Id|ID)s?$", label):
        found = [f for f in found if f.kind != "random key"]  # {"fileId": "1aB..."} names a file, it opens nothing
    return merge([*found, *_custom(low, always)])


WRITTEN_BREAK = re.compile(r"\\+[nrt]")


def real_break(m):
    """JSON inside JSON writes a new line as \\n. Read it as one, without shifting any positions."""
    return " " * (len(m[0]) - 1) + {"n": "\n", "t": "\t", "r": " "}[m[0][-1]]


def merge(found):
    """Join overlapping finds, so no part of a private value is left outside."""
    out = []
    for f in sorted(found, key=lambda f: (f.start, -f.keep, -f.end)):
        if out and f.start < out[-1].end:
            out[-1] = out[-1]._replace(end=max(out[-1].end, f.end))
        else:
            out.append(f)
    return out


def _lower(text):
    low = text.lower()
    if len(low) != len(text):  # a few letters grow when lowercased, which would shift positions
        low = "".join(c.lower() if c.isascii() else c for c in text)
    return low


def is_allowed(value, never):
    return value in never or any(n[0] == "@" and value.endswith(n) for n in never if n)


def positions(low, word):
    i = low.find(word)
    while i >= 0:
        yield i
        i = low.find(word, i + 1)


WORD = re.compile(r"(?:[^\W\d_]|[\u0900-\u097f])+")  # letters only; \w leaves out the vowel signs of Hindi
DICTIONARY = Path("/usr/share/dict/words")  # comes with every Mac
TITLE = re.compile(r"\b(?:mr|mrs|ms|dr|prof|shri|smt|er|adv)\.\Z", re.I)


@functools.cache
def in_dictionary(word):
    """Khan and Patel are, and so is a word that the AI mistook for a name."""
    return not DICTIONARY.exists() or f"\n{word}\n" in DICTIONARY.read_text()


def in_identifier(text, start, end):
    """Part of a path, a web address or a name in code, such as /Users/priya/, priya_id or priya.sharma."""
    before, after = text[max(0, start - 2):start], text[end:end + 2]  # \Z below, as $ also matches before a line break
    if text[start:end].islower() and (re.search(r"\w-\Z", before) or re.match(r"-\w", after)):
        return True
    if before.endswith(".") and TITLE.search(text[max(0, start - 6):start]):
        before = ""
    return bool(re.search(r"[\w@/\\.$#]\Z", before) or re.match(r"[\w@/\\$]|\.\w", after))


def _custom(low, words):
    for word in filter(None, (w.strip().lower() for w in words)):
        for i in positions(low, word):
            end = i + len(word)
            whole_word = not (low[i - 1:i].isalnum() or low[end:end + 1].isalnum())
            if len(word) >= 4 or whole_word:
                yield Found(i, end, "custom")


# ---- Known key formats -------------------------------------------------------------------

# (hints, pattern). A pattern only runs if one of its hints is in the text, which keeps this fast.
# Group 1 is the public prefix that a fake keeps.
KEY_FORMATS = [(hints.split(), re.compile(r"(?<![A-Za-z0-9])" + pattern)) for hints, pattern in [
    ("sk-", r"(sk-(?:proj-|svcacct-|admin-|ant-[a-z]+\d\d-|or-v1-|lf-)?)[\w-]{16,}"),
    ("sk_live_ sk_test_ rk_live_ rk_test_", r"([sr]k_(?:live|test)_)[A-Za-z0-9]{16,}"),
    ("whsec_", r"(whsec_)[A-Za-z0-9+/=]{16,}"),
    ("rzp_", r"(rzp_(?:live|test)_)[A-Za-z0-9]{14,}"),
    ("ghp_ gho_ ghu_ ghs_ ghr_", r"(gh[pousr]_)[A-Za-z0-9]{30,}"),
    ("github_pat_", r"(github_pat_)\w{30,}"),
    ("glpat-", r"(glpat-)[\w-]{18,}"),
    ("AKIA ASIA", r"(AKIA|ASIA)[A-Z2-7]{16}(?![A-Za-z0-9])"),
    ("AIza", r"(AIza)[\w-]{35}"),
    ("GOCSPX-", r"(GOCSPX-)[\w-]{20,}"),
    ("ya29.", r"(ya29\.)[\w-]{20,}"),
    ("discord", r"(discord(?:app)?\.com/api/webhooks/)\d+/[\w-]{30,}"),
    ("$2a$ $2b$ $2y$ $apr1$ $argon2 $6$ $y$", r"(\$(?:2[aby]|apr1|argon2\w*|6|y)\$)[^\s:\"']{20,}"),  # password hashes
    ("xox", r"(xox[abeoprs]-)[\w-]{10,}"),
    ("xapp-", r"(xapp-)[\w-]{10,}"),
    ("hooks.slack.com/services/", r"(hooks\.slack\.com/services/)[\w/]{20,}"),
    ("hf_", r"(hf_)[A-Za-z0-9]{30,}"),
    ("npm_", r"(npm_)[A-Za-z0-9]{30,}"),
    ("pypi-", r"(pypi-)[\w-]{40,}"),
    ("SG.", r"(SG\.)[\w-]{16,}\.[\w-]{16,}"),
    ("gsk_", r"(gsk_)[A-Za-z0-9]{30,}"),
    ("xai-", r"(xai-)[A-Za-z0-9]{30,}"),
    ("pplx-", r"(pplx-)[A-Za-z0-9]{30,}"),
    ("r8_", r"(r8_)[A-Za-z0-9]{30,}"),
    ("sbp_", r"(sbp_)[a-f0-9]{30,}"),
    ("sb_secret_", r"(sb_secret_)[\w-]{20,}"),
    ("dop_v1_ doo_v1_ dor_v1_", r"(do[por]_v1_)[a-f0-9]{40,}"),
    ("shpat_ shpca_ shppa_ shpss_", r"(shp(?:at|ca|pa|ss)_)[a-fA-F0-9]{30,}"),
    ("lin_api_", r"(lin_api_)[A-Za-z0-9]{30,}"),
    ("ntn_", r"(ntn_)[A-Za-z0-9]{30,}"),
    ("PMAK-", r"(PMAK-)[a-f0-9]{20,}-[a-f0-9]{30,}"),
    ("AGE-SECRET-KEY-", r"(AGE-SECRET-KEY-1)[A-Z0-9]{50,}"),
    (":AA", r"()\d{8,10}:AA[\w-]{32,}"),  # Telegram bot
    ("eyJ", r"(eyJ[\w-]{8,2000}\.eyJ)[\w-]{8,}\.[\w-]{10,}"),  # JWT: the first part only names the algorithm
]]


def has_known_key(text):
    """Is there a key in one of the well-known formats, such as sk-ant-...?"""
    return any(True for _ in _keys(text))


def _keys(text):
    for hints, pattern in KEY_FORMATS:
        if not any(hint in text for hint in hints):
            continue
        for m in pattern.finditer(text):
            secret = text[m.end(1):m.end()]
            varied = any(c.isdigit() or c.isupper() for c in secret)  # not a style name like sk-loading-spinner
            if varied and not is_placeholder(secret) and "EXAMPLE" not in secret:
                yield Found(m.start(), m.end(), "api key", keep=len(m[1]))


KEY_BLOCK = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")
KEY_LINE = re.compile(r"[A-Za-z0-9+/=]{8,}")


def _private_keys(text):
    """Each line of the key is its own find, so line numbers around it survive."""
    done = 0
    for m in KEY_BLOCK.finditer(text):
        if m.start() < done:
            continue
        end = text.find("-----END", m.end(), m.end() + 20_000)
        done = end if end >= 0 else m.end() + 20_000
        shortest = 8 if end >= 0 else 40  # with the end cut off, only take full-length key lines
        for line in KEY_LINE.finditer(text, m.end(), done):
            if len(line[0]) >= shortest:
                yield Found(line.start(), line.end(), "private key")


# ---- Passwords and keys recognised by the words around them ------------------------------

PLACEHOLDER_WORDS = set("""a an the my your our some any here this that new old api app auth key keys
    secret secrets token tokens password passwd pwd pass passphrase passcode client user username name
    db database value string str bytes int number bool boolean object text example sample test testing
    dummy fake mock demo placeholder redacted hidden masked removed change changeme me replace replaceme
    insert enter put add set fill todo tbd none null nil undefined true false yes no on off empty unset
    optional required sk pk live access private public bearer basic env var variable self n options omit
    include same origin""".split())
REFERENCE = re.compile(  # points to a value kept somewhere else, so there is nothing private here
    r"""\$\{?[A-Z_][A-Z0-9_]*\}?$ | \$[a-z_]+$ | [@:][A-Za-z_]+$ | <[^>]*>$ | \{[A-Za-z_] | \{.*\}$ | %\(?\w*\)?s$ | \$\(
      | .*[$\#]\{ | .*\{\{""", re.X)
FORM_RULE = re.compile(r"\b(?:required|nullable|min|max)\b[|:]")  # "required|min:8" in form checks
TECH_WORDS = set("""sha1 sha224 sha256 sha384 sha512 md5 argon2 argon2i argon2id pbkdf2 base64 base32
    utf8 utf-8 oauth2 http2 x509 aes128 aes256 rs256 hs256 es256 ed25519 2fa web3 s3 ec2 k8s i18n
    p256 ipv4 ipv6 log4j py3 python3 mp3 mp4 h264 win32 x86_64 arm64""".split())


def is_placeholder(value):
    """True for stand-ins such as your-api-key, ${API_KEY}, <token>, xxxx and ****."""
    if REFERENCE.match(value):
        return True
    words = re.findall(r"[a-z0-9]+", value.lower())
    return all(w in PLACEHOLDER_WORDS or not w.strip("x") for w in words)


def looks_random(value):
    """True if some part mixes letters and digits the way keys do. False for gray-500 or us-east-1."""
    for part in re.findall(r"[A-Za-z0-9]+", value):
        mixed = any(c.isdigit() for c in part) and any(c.isalpha() for c in part)
        if mixed and len(part) >= 5 and part.lower() not in TECH_WORDS and not re.fullmatch(r"[A-Za-z]+\d{1,4}", part):
            return True
    return False


STRONG_LABELS = ("password", "passwd", "passcode", "passphrase", "pwd", "secret", "credential")
SHORT_LABELS = ("pass", "pw")  # also parts of normal words, so they must stand alone or follow a _
WEAK_LABELS = ("token", "key", "signature")
LOGIN_OWNERS = re.compile(r"(?:db|smtp|mail|user|admin|root|mysql|pg|redis|ftp|ssh|wifi|login|app)[_-]?$")
KEY_OWNERS = re.compile(  # "key" alone is far too common, so it needs one of these before it
    r"(?:api|access|private|auth|signing|encryption|master|service|role|licen[cs]e|ssh|deploy|admin"
    r"|account|storage|shared|webhook|hmac|jwt|aes|bot|anon|app)[ _-]?$")
LABEL_ABOUT = set("""type count limit usage budget url uri endpoint name path file dir field label header
    placeholder hint error message msg len length min max exp expiry expires expired ttl policy strength
    regex pattern input prompt required enabled reset manager store provider version algorithm alg format
    prefix class style color icon title description index idx position id ids""".split())
VALUE = re.compile(r"""
    (?P<tail>[A-Za-z0-9_-]{0,40}) (?:\\{0,3}["'`])? \]? [ \t]{0,8}
    (?P<sep> :[ \t]*[A-Za-z][\w.\[\]| ]{0,40}?[ \t]*=(?!=) | => | := | ={1,3} | : | >
           | ,?\s{0,20}(?:\\{0,3}["'])?value(?:\\{0,3}["'])?[ ]?[:=] )    # name: DB_PASSWORD, value: X
    (?P<gap>[ \t]{0,8}(?:\n[ \t]{0,12})?)
    (?: (?:[bruBRU]{1,2} | (?:String::from|SecretStr|SecretString|Buffer\.from)\()?
        (?P<slashes>\\{0,3}) (?P<quote>["'`]) (?P<quoted>[^\r\n]{1,400}?) (?<!\\) (?P=slashes) (?P=quote)
      | (?P<app>[a-z]{4}(?:[ ][a-z]{4}){3}) (?![ \w])
      | (?P<bare>[^\s"'`<>]{1,400}) )""", re.X)
LINK_WORDS = {"|", "is", "was", "to", "hai", "h", "=", ":", "-", "->", "→"}  # "password is X", "password X hai"
SAID_BEFORE = re.compile(r"(\S{4,80}) (?:is|as) (?:\w+ ){0,3}$")  # "use X as the password"
SPOKEN_KEY = re.compile(r"[ \t]+([\w.~+/=-]{16,})")  # "api token X"
LOGIN_WORDS = re.compile(r"\b(?:login|user|username|id|email|wifi)\b[^\n]{0,40}$")


def _labelled_secrets(text, low):
    for word in STRONG_LABELS + SHORT_LABELS + WEAK_LABELS:
        for i in positions(low, word):
            begin = i
            while begin > 0 and i - begin < 40 and (low[begin - 1].isalnum() or low[begin - 1] in "_-"):
                begin -= 1
            if word == "key" and not KEY_OWNERS.search(low, max(0, i - 12), i):
                continue
            owned = LOGIN_OWNERS.search(low, begin, i)
            if word in SHORT_LABELS and low[begin:i].strip("_-") and low[i - 1] not in "_-" and not owned:
                continue  # bypass, compass
            m = VALUE.match(text, i + len(word))
            if m and _label_ok(text[i:i + len(word)], m["tail"]):
                yield from _assigned(text, "password" if word in SHORT_LABELS and owned else word, begin, m)
            elif not m and word in STRONG_LABELS[:5] + SHORT_LABELS:
                # "pass arg1 to f" is no password, "login priya pass X" is
                direct = word not in SHORT_LABELS or LOGIN_WORDS.search(low, max(0, i - 60), i)
                yield from _spoken(text, i + len(word), direct)
                before = SAID_BEFORE.search(text, max(0, i - 120), i)
                if before and word not in SHORT_LABELS and looks_secret(before[1]):
                    yield Found(before.start(1), before.end(1), "password")
            elif not m and (key := SPOKEN_KEY.match(text, i + len(word))) and looks_random(key[1]):
                yield Found(key.start(1), key.end(1), "api key")


def _label_ok(word, tail):
    """The label must end where the word does: not "tokenizer", "secretary" or "password_length"."""
    new_word = r"[sS]?(?:$|[_\d-]|[A-Z])" if word.islower() else r"[sS]?(?:$|[_\d-]|[A-Z][a-z])"
    return bool(re.match(new_word, tail)) \
        and not LABEL_ABOUT & {w.lower() for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+", tail)}


def _assigned(text, word, begin, m):
    if "\n" in m["gap"] and m["sep"] != ":":
        return  # an empty PASSWORD= says nothing about the next line
    name = next(k for k in ("quoted", "app", "bare") if m[k] is not None)
    start, value = m.start(name), m[name]
    # NAME=value with a capital name is how .env files and shells write it; anything there is meant literally.
    joined = m["sep"] == "=" and not m["gap"] or m["sep"] == ":" and name == "bare"
    env = name != "app" and joined and text[begin:m.end("tail")].isupper()
    if name == "bare":
        if text[begin - 1:begin] in ("?", "&"):
            value = value.split("&")[0]  # one part of a web address
        if not env:
            value = re.split(r"[,;)\]}]", value)[0]
        if text[start + len(value):start + len(value) + 1] in ('"', "'"):
            value = value.rstrip("\\")  # the \\ of an escaped quote
        if re.match(r"[\w.]*[(\[]", value) or text[start + len(value):start + len(value) + 1] in ("(", "["):
            return  # code that fetches the value
        if re.fullmatch(r"[A-Za-z_]\w*(?:(?:\?\.|\.|->|::)[A-Za-z_]\w*)+", value) and not looks_random(value):
            return  # settings.api_key
    if m["sep"] == ">" and text[start + len(value):start + len(value) + 2] != "</":
        return  # only <password>X</password>, not user:<password>@host
    if name == "bare" and word in STRONG_LABELS and re.fullmatch(r"[A-Za-z][a-z]{3,}", value):
        # password = sunflower may be a settings file or code. A variable would show up again in the text.
        ends_there = text[start + len(value):start + len(value) + 1] in ("", " ", "\n", "\r", "\t", "&", '"', "'")
        env = env or ends_there and len(re.findall(rf"\b{value}\b", text)) == 1
    if is_secret(value, word, env, name):
        yield Found(start, start + len(value), "api key" if word in WEAK_LABELS else "password")


def is_secret(value, word, env, name):
    if name == "app":  # four groups of four letters: a Google app password
        return word not in WEAK_LABELS
    if len(value) < 3 or is_placeholder(value) or FORM_RULE.search(value):
        return False
    if env and value.isdigit() and len(value) < 4:
        return False
    if re.match(r"[a-z][a-z0-9+]*://|[.~]{0,2}/", value) and not looks_random(value):
        return False
    if re.search(r"\s", value) and word != "passphrase":
        return False  # "Enter your password"
    has_digit, has_letter = any(c.isdigit() for c in value), any(c.isalpha() for c in value)
    if word in STRONG_LABELS:
        if env:
            return True
        if name == "quoted":
            return has_digit or not re.search(r"pass|secret|token|key|pwd", value.lower())
        symbol = re.search(r"[^\w./:-]", value)
        return len(value) >= 4 and (value.isdigit() or has_letter and bool(has_digit or symbol)) \
            and not re.fullmatch(r"(?:pass|pw|pwd|secret|password)\d{0,2}", value.lower())
    if word in SHORT_LABELS:
        return len(value) >= 5 and has_digit and has_letter
    if re.fullmatch(r"0x[0-9A-Fa-f]{1,16}", value):
        return False  # a number, not a key
    return len(value) >= 8 and (looks_random(value) or env and has_letter)


def _spoken(text, start, direct):
    """Passwords told in a sentence: "password for the server is X", "password X hai"."""
    line_end = text.find("\n", start, start + 120)
    words = list(re.finditer(r"[^\s\"'`“”]+", text[start:line_end if line_end >= 0 else start + 120]))[:9]
    if not words or words[0].start() == 0:
        return  # the label is part of a longer word
    for n, word in enumerate(words):
        after_link = n and words[n - 1][0].lower().rstrip(":,") in LINK_WORDS | {""}
        linked = after_link or words[n + 1:] and words[n + 1][0].lower() in {"hai", "h"}
        value = word[0].rstrip(".,;:)?*")
        if (linked or n == 0 and direct) and looks_secret(value):
            yield Found(start + word.start(), start + word.start() + len(value), "password")
            return


def looks_secret(value):
    """For a sentence or a picture: only what could not be a normal word."""
    symbol = any(c in "@#$%&*!" for c in value)
    digit, letter = any(c.isdigit() for c in value), any(c.isalpha() for c in value)
    code = any(c in "{}()\\" for c in value)
    return len(value) >= 4 and letter and (digit or symbol) and not code and value.lower() not in TECH_WORDS \
        and re.sub(r"[^a-z0-9].*", "", value.lower()) not in TECH_WORDS and not is_placeholder(value)


# ---- Logins inside addresses, headers and commands ---------------------------------------

# These run on the lowercased text and start with a fixed word, because Python finds those fastest.
LOGINS = [(re.compile(pattern), kind) for pattern, kind in [
    (r"://[^\s:/@'\"`<>]*:([^\s/'\"`<>]{1,200})@(?=[\w\[$])", "password"),
    (r"bearer\s+([\w.~+/=-]{16,})", "api key"),
    (r"authorization[\"']?\s*[:=]\s*[\"']?basic\s+([a-z0-9+/=]{8,})", "password"),
    (r"openssl\b[^\n|]{0,300}?\s-(?:k |pass(?:in|out)? pass:)([^\s\"']{3,})", "password"),
    (r"(?:getenv|environ\.get)\(\s*[\"'][^\"'\n]*(?:pass|secret|token|key)[^\"'\n]*[\"']\s*,\s*[\"']([^\"'\s]{4,})", "password"),
    (r"(?:pass|password|secret|token|(?:api|secret|private)_?key)\s*(?:\|\||\?\?)\s*[\"'`]([^\"'`\s]{4,})[\"'`]", "password"),
    (r"(?:\.login|\.sign|createhmac)\([^\n()]{1,120}?,\s*[\"']([^\"'\s]{4,})[\"']\s*[,)]", "password"),
    (r"(?:sshpass|docker login|mongosh?|mongodump)\b[^\n|]{0,300}?\s-p ?[\"']?([^\s\"']{3,})", "password"),
    (r"identified by [\"']([^\s\"']{3,})", "password"),
    (r"user(?:name)?=[^\s,)]+\s+password=([^\s,)]{3,})", "password"),
    (r"(?:creds?|credentials|login|wi-?fi) ?[:-] ?[^\s/|,:'\"=(){}\[\]]+ ?[/|,:] ?(?=\S*[\d@#$%&*!])([^\s/|,:'\"=(){}\[\]]{4,})", "password"),
    (r"(?:phrase|mnemonic)\W{1,6}((?:[a-z]{3,8} ){11,23}[a-z]{3,8})", "password"),  # a wallet's 12 to 24 words
    (r"\"auth\"\s*:\s*\"([a-z0-9+/=]{12,})\"", "password"),  # Docker's config.json
    (r"cookie[\"']?\s*:\s*[\"']?(\w[\w.-]*=[^\s;\"']{6,}[^\r\n\"']{0,8000})", "cookie"),
    (r"curl\b(?:[^\n|]|\\\n){0,300}?\s(?:-u|--user)[ =]?[\"']?[^\s:\"']+:([^\s\"']{3,})", "password"),
    (r"mysql\w*\b[^\n|]{0,300}?\s-p([^\s\"']{3,})", "password"),
    (r"--(?:[a-z]+-)*(?:password|passwd|passphrase|secret) +[\"']?([^\s\"'-][^\s\"']{3,})", "password"),
    (r"--(?:[a-z]+-)*(?:token|api-key) +[\"']?([\w.~+/=-]{16,})", "api key"),
]]


SET_COMMAND = re.compile(r"\b(?:ENV|setx|set -gx?) +[A-Z0-9_]*(?:PASS|SECRET|TOKEN|KEY)[A-Z0-9_]* +[\"']?([^\s\"'=]{4,})")


def _logins(text, low):
    for m in SET_COMMAND.finditer(text):
        if not is_placeholder(m[1]):
            yield Found(m.start(1), m.end(1), "password")
    for pattern, kind in LOGINS:
        for m in pattern.finditer(low):
            value = text[m.start(1):m.end(1)]
            if not is_placeholder(value) and (kind != "api key" or looks_random(value)):
                yield Found(m.start(1), m.end(1), kind)


# ---- Tables, such as a passwords.csv export ----------------------------------------------

COLUMNS = [(re.compile(rf"\W*(?:\w+[ _-]){{0,2}}{name}\W*"), re.compile(value), kind) for name, value, kind in [
    (r"\w*(?:password|passwd|pwd|secret|token|(?:api|access|private|secret)[ _-]?key)", r"\S{4,}", "password"),
    (r"(?:account|acct|acc|a/c)[ _-]?(?:no|num|number)?\.?", r"\d{9,18}", "bank account"),
    (r"(?:cvv|cvc|pin)", r"\d{3,6}", "password"),
]]


SQL_INSERT = re.compile(r"insert\s+into\s+[^\s(]+\s*\(([^()]{1,2000})\)\s*values\s*")
SQL_ROW = re.compile(r"\(((?:'[^']*'|[^()'])*)\)")


VALUE_LIKE = re.compile(r"\d{5}|^(?=.*\d)(?=.*[^\w\s.,/()-])")  # then the row is not a row of names, as in: Password | Tiger#1


RULER = re.compile(r"[ \t|+=:-]*")  # the line below the names of the columns


def _columns(text, low, columns=COLUMNS, words=("passw", "pwd", "secret", "token", "key", "acc", "a/c", "cvv", "pin")):
    """Hide a whole column when the first row names it "password" or "account no"."""
    checked = set()
    for word in words:
        for i in positions(low, word):
            start = low.rfind("\n", 0, i) + 1
            if start in checked:
                continue
            checked.add(start)
            header, end = _line(low, start)
            if len(header) > 400 or re.search(r"[(){}=:<>]|,\s*$|\bimport\b", header):
                continue  # code or a sentence, not a table
            sign = max(",|;\t", key=header.count)
            if sign not in header:
                yield from _spaced_columns(text, header, end, columns, checked)
                continue
            cells = [header[a:b] for a, b in _cells(header, sign)]
            is_header = sum(bool(cell.strip()) for cell in cells) > 1 and not any(VALUE_LIKE.search(cell) for cell in cells)
            private = _private_columns(cells, columns) if is_header else []
            while private and end < len(text):
                begin = end + 1
                row, end = _line(text, begin)
                spans = _cells(row, sign)
                checked.add(begin)
                if row and RULER.fullmatch(row):
                    continue
                if len(spans) != len(cells):
                    break
                yield from _private_cells(row, begin, spans, private)
    for insert in SQL_INSERT.finditer(low):
        cells = [insert[1][a:b] for a, b in _cells(insert[1], ",")]
        private = _private_columns(cells)
        for row in SQL_ROW.finditer(text, insert.end(), insert.end() + 50_000) if private else ():
            spans = _cells(row[1], ",", quote="'")
            if len(spans) != len(cells):
                break
            yield from _private_cells(row[1], row.start(1), spans, private)


def _spaced_columns(text, header, end, columns, checked):
    """A table that is lined up with spaces, as many commands print it, or one label with its value in the next line."""
    names = list(re.finditer(r"\S+(?: \S+)*", header))
    private = _private_columns([name[0] for name in names], columns)
    if not private or any(VALUE_LIKE.search(name[0]) for name in names):
        return
    alone = len(names) == 1
    if alone and len(header.split()) > 3:
        return  # a sentence
    while end < len(text):
        begin = end + 1
        row, end = _line(text, begin)
        if row and RULER.fullmatch(row):
            continue
        cells = list(re.finditer(r"\S+(?: \S+)*", row))
        if len(cells) < 2 and not (alone and len(row.split()) == 1):
            break
        checked.add(begin)
        for n, pattern, kind in private:
            sure = kind != "password" or not alone and re.search("pass|pwd|pin|cv", names[n][0])  # a "token" can be anything
            for cell in cells:
                in_column = cell.start() < names[n].end() and names[n].start() < cell.end()
                if in_column and pattern.fullmatch(cell[0]) and (sure or looks_secret(cell[0])):
                    yield Found(begin + cell.start(), begin + cell.end(), kind)
        if alone:
            break


def _private_columns(cells, columns=COLUMNS):
    return [(n, value, kind) for n, cell in enumerate(cells) for name, value, kind in columns if name.fullmatch(cell)]


def _private_cells(row, begin, spans, private):
    for n, pattern, kind in private:
        value = row[spans[n][0]:spans[n][1]].strip(" \t\r\"'`")
        at = begin + row.index(value, spans[n][0])
        if pattern.fullmatch(value) and not is_placeholder(value):
            yield Found(at, at + len(value), kind)


def _line(text, start):
    end = text.find("\n", start)
    end = len(text) if end < 0 else end
    return text[start:end], end


def _cells(line, sign, quote='"'):
    """Where each cell starts and ends. A separator inside quotes does not count."""
    cells, start, quoted = [], 0, False
    for n, c in enumerate(line + sign):
        if c == quote:
            quoted = not quoted
        elif c == sign and not quoted:
            cells.append((start, n))
            start = n + 1
    return cells


# ---- Emails and UPI ----------------------------------------------------------------------

LOCAL_PART = re.compile(r"[A-Za-z0-9][\w.%+-]*$", re.A)
DOMAIN = re.compile(r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})\.)+([A-Za-z]{2,24})(?![\w-])", re.A)
UPI_HANDLE = re.compile(r"[A-Za-z]{2,20}(?![\w-]|\.\w)", re.A)
UPI_HANDLES = set("""upi ybl ibl axl apl yapl rapl okaxis oksbi okicici okhdfcbank paytm ptyes ptaxis pthdfc
    ptsbi waicici wahdfcbank waaxis wasbi hdfcbank icici sbi axisbank axisb kotak indus idfcbank fbl federal
    barodampay pnb cnrb unionbank aubank yesbank yesbankltd rbl jupiteraxis sliceaxis naviaxis superyes
    freecharge airtel jio mahb dbs hsbc equitas kbl kvb dlb uco cbin idbi ikwik tapicici timecosmos yescred
    goaxb shriramhdfcbank postbank bpunity zoicici trans pingpay pockets abfspay""".split())
LOGIN_START = re.compile(r"://[^\s/]*$")  # in postgres://app:pass@host the @ is not part of an email
PUBLIC_LOCAL_PARTS = {"git", "noreply", "no-reply", "donotreply", "do-not-reply"}
SAMPLE_DOMAIN = re.compile(r"(?:^|\.)(?:example\.(?:com|org|net)|example|test|invalid|localhost|users\.noreply\.github\.com)$")
FILE_ENDINGS = set("""png jpg jpeg gif svg webp ico css js mjs ts tsx jsx json py rb rs go md txt html xml yml
    yaml toml lock map zip gz service socket timer target""".split())


def _emails_and_upi(text):
    signs = [(at, at + 1) for at in positions(text, "@")] + [(at, at + 3) for at in positions(text, "%40")]
    for at, after in signs:  # %40 is how web addresses write @
        local = LOCAL_PART.search(text, max(0, at - 64), at)
        if not local or LOGIN_START.search(text, max(0, at - 300), at):
            continue
        domain = DOMAIN.match(text, after)
        if domain:
            public = local[0].lower() in PUBLIC_LOCAL_PARTS or SAMPLE_DOMAIN.search(domain[0].lower())
            if not public and domain[1].lower() not in FILE_ENDINGS:
                yield Found(local.start(), domain.end(), "email")
                login = re.compile(r":(\S{4,80})").match(text, domain.end())  # name@site.in:password
                if login and looks_secret(login[1]):
                    yield Found(login.start(1), login.end(1), "password")
        elif (handle := UPI_HANDLE.match(text, after)) and handle[0].lower() in UPI_HANDLES:
            yield Found(local.start(), handle.end(), "upi")


# ---- Numbers -----------------------------------------------------------------------------

BEFORE, AFTER = r"(?<!\w)(?<!\d[.-])", r"(?!\w)(?![.-]\d)"
INDIAN_PHONE = re.compile(BEFORE + r"(?:(?:\+|00)91[ .(-]{0,2}[6-9](?:[ .()-]{0,2}\d){9}|0\d{2,4}-\d{6,8}"
                                   r"|(?:91[ -]?|0)?(?:[6-9]\d{4}[ -]?\d{5}|[6-9]\d{2}([ -])\d{3}\1\d{4}|[6-9]\d{3}([ -])\d{3}\2\d{3}))" + AFTER)
WORLD_PHONE = re.compile(r"(?<![\w+])\+(?!91)[1-9]\d{0,2}[ .-]?\(?\d{1,4}\)?(?:[ .-]?\d{2,4}){2,4}" + AFTER)
US_PHONE = re.compile(BEFORE + r"(?:\([2-9]\d{2}\) ?|[2-9]\d{2}[.-])\d{3}[.-]\d{4}" + AFTER)
AADHAAR = re.compile(BEFORE + r"[2-9]\d{3}([ -]?)\d{4}\1\d{4}" + AFTER)
CARD = re.compile(BEFORE + r"(?:(?:4\d{3}|5[0-5]\d\d|2[2-7]\d\d|6\d{3}|8[12]\d\d|35\d\d)([ -]?)\d{4}\1\d{4}\1\d{4}"
                           r"|3[47]\d{2}([ -]?)\d{6}\2\d{5})" + AFTER)
PAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{3}[ABCFGHJLPT][A-Z]\d{4}[A-Z](?![A-Za-z0-9])")
GSTIN = re.compile(r"(?<![A-Za-z0-9])[0-3]\d[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z](?![A-Za-z0-9])")
IFSC = re.compile(r"(?<![A-Za-z0-9])[A-Z]{4}0(?:\d{6}|(?=[A-Z]*\d)[A-Z0-9]{6})(?![A-Za-z0-9])")


def digits(value):
    return "".join(c for c in value if c in "0123456789")


def luhn_ok(number):
    """The check every payment card number passes."""
    odd, even = number[-1::-2], number[-2::-2]
    return (sum(map(int, odd)) + sum(sum(divmod(2 * int(d), 10)) for d in even)) % 10 == 0


# Verhoeff's method: digits are combined as turns and flips of a five-sided shape.
_TURN = [[(a + b) % 5 if a < 5 and b < 5 else (a + b) % 5 + 5 if a < 5 else (a - b) % 5 + 5 if b < 5 else (a - b) % 5
          for b in range(10)] for a in range(10)]
_SHUFFLE = [list(range(10))]
for _ in range(7):
    _SHUFFLE.append([_SHUFFLE[-1][i] for i in (1, 5, 7, 6, 2, 8, 3, 0, 9, 4)])


def verhoeff_ok(number):
    """The check every Aadhaar number passes."""
    total = 0
    for i, d in enumerate(reversed(number)):
        total = _TURN[total][_SHUFFLE[i % 8][int(d)]]
    return total == 0


# (quick pattern for a stretch worth a closer look, exact patterns to try there)
NUMBERS = [
    (re.compile(r"\d[\d ().-]{7,}\d"), [("phone", INDIAN_PHONE, None), ("phone", WORLD_PHONE, None), ("phone", US_PHONE, None),
                                        ("aadhaar", AADHAAR, verhoeff_ok), ("card", CARD, luhn_ok)]),
    (re.compile(r"[A-Z]{4}[A-Z0][A-Z0-9]{4,}"), [("pan", PAN, None), ("gstin", GSTIN, None), ("ifsc", IFSC, None)]),
]


def _numbers(text):
    for quick, exact in NUMBERS:
        for stretch in quick.finditer(text):
            start, end = max(0, stretch.start() - 3), stretch.end() + 2
            for kind, pattern, check in exact:
                for m in pattern.finditer(text, start, end):
                    if _is_sample(m[0], kind) or check and not check(digits(m[0])):
                        continue
                    if check and m[0].isdigit() and _in_path(text, m.start()):
                        continue
                    yield Found(m.start(), m.end(), kind)


def _is_sample(value, kind):
    return kind in ("card", "aadhaar") and len(value) > 8 and len(set(digits(value))) < 3  # 4242 4242 4242 4242


def _in_path(text, start):
    """Part of a folder name, as in /tmp/build/111111111111/out. One long number in ten passes the Aadhaar check."""
    before = re.search(r"[^\s\"'=,:]*$", text[max(0, start - 200):start])[0]
    return before.endswith(("/", "-")) and before.count("/") + before.count("-") >= 3


# With a label next to it, a number is hidden even if its format or checksum looks wrong.
NEAR = r"[^\d\n]{0,25}?\n?[^\d\n]{0,10}?(?<!\d)"  # the number may be on the next line, as in a bank statement
LABELLED_IDS = [(re.compile(pattern), kind) for pattern, kind in [
    (rf"aadhaa?r{NEAR}(\d{{4}}[ -]?\d{{4}}[ -]?\d{{4}})(?!\d)", "aadhaar"),
    (r"pan(?<![a-z]pan)(?![a-z])[^\n]{0,12}?(?<![a-z0-9])([a-z]{5}\d{4}[a-z])(?![a-z0-9])", "pan"),
    (rf"(?:account|acct|acc\b|a/c){NEAR}(\d{{9,18}}|\d{{3,5}}(?: \d{{3,5}}){{2,4}}(?: \d{{1,2}})?)(?!\d)", "bank account"),
    (rf"0(?<=(?<![a-z0-9])[a-z]{{4}}0)[a-z0-9]{{6}}(?![a-z0-9]){NEAR}(\d{{9,18}})(?!\d)", "bank account"),  # next to an IFSC code
    (r"(?<!\d)(\d{9,18})(?!\d)[^\d\n]{0,25}?\n?[^\d\n]{0,10}?(?<![a-z0-9])[a-z]{4}0[a-z0-9]{6}(?![a-z0-9])", "bank account"),
    (rf"bank(?<![a-z]bank)(?![a-z]){NEAR}(\d{{9,18}})(?!\d)", "bank account"),
    (rf"card{NEAR}(\d{{4}}[ -]?\d{{4}}[ -]?\d{{4}}[ -]?\d{{2,4}}|\d{{4}}[ -]?\d{{6}}[ -]?\d{{5}})(?!\d)", "card"),
    (r"cv[vc](?<![a-z]cv[vc])2?(?![a-z])[^\d\n]{0,12}?(\d{3,4})(?!\d)", "card"),
    (r"otp(?<![a-z]otp)(?![a-z])[^\d\n]{0,20}?(\d{4,8})(?!\d)", "password"),
    (r"(?<!\d)(\d{4,8}) (?:is (?:your|the) (?:\w+ ){0,3}(?:otp|code)|to (?:verify|confirm|log ?in))", "password"),
    (r"pin(?:(?<![a-z]pin)|(?<=mpin))(?: (?:is|no|number|code))?[ \"']{0,2}[:= ][ \"']{0,2}(\d{4,8})(?![\d.])", "password"),
    (r"(?:uan|cif|crn)(?<![a-z](?:uan|cif|crn))(?![a-z])[^\d\n]{0,20}?(\d{8,13})(?!\d)", "id number"),
    (rf"passport{NEAR}([a-z]\d{{7}})(?!\w)", "id number"),
    (r"(?:voter|epic)[^\d\n]{0,25}?(?<![a-z])([a-z]{3}\d{7})(?!\w)", "id number"),
    (r"(?:licen[cs]e|dl(?<![a-z]dl)(?![a-z]))[^\d\n]{0,25}?(?<![a-z])([a-z]{2}[ -]?\d{2}[ -]?\d{11})(?!\w)", "id number"),
    (rf"(?:ssn|social security){NEAR}(\d{{3}}-?\d{{2}}-?\d{{4}})(?!\d)", "id number"),
]]


def _labelled_ids(low):
    for pattern, kind in LABELLED_IDS:
        for m in pattern.finditer(low):
            if not _is_sample(m[1], kind):
                yield Found(m.start(1), m.end(1), kind)


# ---- Values with no label and no known format --------------------------------------------

LONG_STRING = re.compile(r"(?<![\w/+.-])[\w+/-]{20,200}={0,2}(?![\w/+-])", re.A)
NAME_WORD = re.compile(r"[A-Z][a-z]{2,}|[a-z]{4,}")  # most of a name like getBase64Value2, little of a random key
CHECKSUM = re.compile(r"sha\d+-|[0-9a-f]{40}$|[0-9a-f]{64}$|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-")  # git hashes, UUIDs
ID = re.compile(r"(?:req|msg|(?:srv|mcp)?toolu|mcpsrv|call|resp|rs|fc|item|org|user|file|batch|conv|chatcmpl|run|agent|evt)_[A-Za-z0-9]{16,}$")
IP_ADDRESS = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.]*\d)")


def _random_strings(text, strict):
    """Long strings that mix capitals, small letters and digits the way generated keys do."""
    for m in LONG_STRING.finditer(text):
        s = m[0]
        if CHECKSUM.match(s) or ID.match(s) or not looks_random(s) or "abcdefgh" in s.lower():  # that one is an alphabet
            continue
        if _is_readable(s):  # decoded() looks inside it
            continue
        mixed = 0  # characters in parts that look generated
        for part in re.split(r"[_/+=-]", s):
            has_all = any(c.isdigit() for c in part) and any(c.isupper() for c in part) and any(c.islower() for c in part)
            if has_all and len(part) >= 6 and sum(map(len, NAME_WORD.findall(part))) < 0.7 * len(part):
                mixed += len(part)
        if mixed >= 10:
            yield Found(m.start(), m.end(), "random key")
        elif strict and len(s) >= 24:
            yield Found(m.start(), m.end(), "random string")


def _ip_addresses(text):
    for m in IP_ADDRESS.finditer(text):
        try:
            if ipaddress.ip_address(m[0]).is_global:
                yield Found(m.start(), m.end(), "ip address")
        except ValueError:
            pass  # 999.1.1.1


# ---- Text written in another form --------------------------------------------------------

BASE64 = re.compile(r"(?<![\w+/-])(?:[A-Za-z0-9+/]{40,}\r?\n)*[A-Za-z0-9+/]{10,}={0,2}(?![\w+/=-])", re.A)
HEX = re.compile(r"(?<![0-9A-Za-z])(?:[0-9a-f]{40,}\r?\n)*[0-9a-f]{16,}(?![0-9A-Za-z])")


def decoded(text):
    """Readable base64 and hex stretches: (start, end, the plain text, a function to encode it again)."""
    for pattern, decode, encode in ((BASE64, _from_base64, base64.b64encode), (HEX, bytes.fromhex, binascii.hexlify)):
        for m in pattern.finditer(text):
            lines = m[0].split("\n")
            try:
                plain = decode("".join(line.strip() for line in lines)).decode()
            except ValueError:
                continue  # an ordinary word, or an image
            if all(c.isprintable() or c in "\r\n\t" for c in plain):
                width = len(lines[0]) if len(lines) > 1 else 0
                yield m.start(), m.end(), plain, lambda new, encode=encode, width=width: _wrap(encode(new.encode()).decode(), width)


def _is_readable(value):
    """Base64 of JSON or of a longer text. A short one could be a password, so it does not count."""
    if len(value) < 40:
        return False
    try:
        plain = _from_base64(value).decode()
    except ValueError:
        return False
    return plain.isprintable() and (plain.startswith(("{", "[")) or len(plain) > 100)


def _from_base64(value):
    return base64.b64decode(value + "=" * (-len(value) % 4), validate=True)


def _wrap(value, width):
    return "\n".join(value[i:i + width] for i in range(0, len(value), width)) if width else value


DUMP_LINE = re.compile(r"^(?:[ \t]*\d+\t)?(?:([0-9a-f]{6,10})(:?)[ \t]+(\S.*)|[ \t]*((?:[0-9a-f]{2}[ \t]+){3,}[0-9a-f]{2}[ \t]*))$", re.M)
SPACED_OUT = re.compile(r"(?<!\S)(?:\S ){7,}\S(?!\S)")


def read_dumps(text):
    """The plain text behind xxd, hexdump and od output, and behind s p a c e d letters."""
    out = b""
    for m in DUMP_LINE.finditer(text):
        groups = re.match(r"(?:[0-9a-f]{2,6}(?:[ \t]{1,4}|$)){2,}", m[3] or m[4])
        words = groups[0].split() if groups else []
        if words and len(words[0]) == 6:  # od: two bytes at a time, in base 8, last byte first
            out += b"".join(int(w, 8).to_bytes(3, "little")[:2] for w in words if re.fullmatch("[0-7]{6}", w))
        elif words:
            for w in words:
                pair = bytes.fromhex(w[:len(w) // 2 * 2])
                out += pair if m[2] or len(w) == 2 else pair[::-1]  # plain hexdump also puts the last byte first
        else:  # od -c: one letter in every four columns
            cells = m[0][m.end(1) - m.start():]
            shift = (len(cells) - len(cells.lstrip()) + 1) % 4  # macOS adds one more space than Linux
            letters = [cells[i:i + 4].strip() for i in range(shift, len(cells), 4)]
            out += "".join({"": " ", "\\n": "\n", "\\t": "\t"}.get(c, c[:1]) for c in letters).encode()
    plain = [out.decode("utf-8", "replace")] if len(out) >= 4 else []
    return plain + [m[0].replace(" ", "") for m in SPACED_OUT.finditer(text)]


# ---- Pictures ----------------------------------------------------------------------------
# Text read from a picture has mistakes: 0 looks like O, 1 like l. So here the shape counts more than an exact match.

CARD_WORDS = re.compile(r"government of india|unique identification|\baadhaa?r\b|आधार|भारत सरकार|income tax dep|आयकर|permanent account|republic of india"
                        r"|\bpassport\b|election commission|elector|driving licen[cs]e|identity card|\bvisa no", re.I)
MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
DATE = rf"(?<!\d)(?:\d{{1,2}}[/. -]\d{{1,2}}[/. -]\d{{4}}|\d{{1,2}}[/ -]?{MONTH}[/ ,-]{{0,2}}\d{{4}}|\d{{4}}-\d{{2}}-\d{{2}})(?!\d)"
ANY_DATE = re.compile(DATE, re.I)
BIRTH = re.compile(rf"(?:\bd\.? ?o\.? ?b\b|\bbirth|\bborn\b|\byob\b|जन्म)[^\d\n]{{0,25}}\n?[^\d\n]{{0,10}}({DATE}|(?<!\d)(?:19|20)\d\d(?!\d))", re.I)
AS_DIGITS = str.maketrans("OoQDIl|SBZ", "0000111582")
AS_LETTERS = str.maketrans("015826", "OISBZG")
PASSPORT = re.compile(r"(?<!\w)[A-Z]\d{7}(?!\w)")
VOTER_ID = re.compile(r"(?<!\w)[A-Z]{3}\d{7}(?!\w)")
LICENCE = re.compile(r"(?<!\w)[A-Z]{2}[ -]?\d{2}[ -]?(?:19|20)\d{2}[ -]?\d{7}(?!\w)")
IN_FOURS = re.compile(r"(?<![\d.,-])\d{4}(?:[ -]\d{4}){2,3}(?![\d.,-]|[ -]\d{4}(?!\d))")
ONE_BY_ONE = re.compile(r"(?<!\S)\d(?: \d){11,15}(?!\S)")  # forms with a box for each digit
MACHINE_LINE = re.compile(r"(?<!\S)(?=[A-Z0-9< ]*<[A-Z0-9 ]*<)[A-Z0-9][A-Z0-9< ]{18,}[A-Z0-9<](?!\S)|(?<!\w)[A-Z]\d{7}<?\d[A-Z]{3}\d{6}\d[MFX<]\d{6}[A-Z0-9<]*")  # at the bottom of a passport
WIFI = re.compile(r"(?:wpa\d?|wi-?fi|wireless|network|security)[ -]?(?:key|password|pass\w*|pin)\W{1,6}(\S{8,63})", re.I)
MISREAD_SIGN = re.compile(r"(?:(?i:password|passwd|pwd|passcode)|[A-Z0-9]_(?:KEY|TOKEN|SECRET|PASS|PW))(?:[ ]?[-–—~=_:.]{1,2}[ ]?|[ ][1Il|i][s8e5S][ ])(\S{4,})")  # a small "=" is often read as "-", and "is" as "1s"
MISREAD_AT = [(re.compile(pattern, re.I), kind) for pattern, kind in [  # a small "@" is often read as "e", "©" or "(@"
    (r"\be-?mail(?: ?id| address)?(?: is)?\W{1,3}(?!https?:|www\.)([^\s@/]{5,}\.[a-z]{2,6})(?![\w@])", "email"),
    (r"(?<!\S)(?!https?:|www\.)([^\s/]{3,}(?:gmail|yahoo|outlook|hotmail|icloud|rediffmail|protonmail)\.(?:com|co\.in|in|me))(?!\w)", "email"),
    (r"\b(?:upi|vpa)(?: ?id)?(?: is)?\W{1,3}([a-z0-9][\w.-]{2,}\W{0,2}[a-z]{3,})(?!\S)", "upi"),
    (r"(?<!\S)([\w.-]{3,}[^\w\s]{1,2}[oa0]k(?:axis|hdfcbank|icici|sbi))(?!\w)", "upi"),
    (r"(?<!\S)([\w.+-]*\|[\w.+|-]*@[a-z][\w-]*\.[\w.-]*\w)", "email"),  # an "l" that was read as "|"
    (r"(?<!\S)([\w.-]*\|[\w.|-]*@[a-z]{3,})(?![\w.-])", "upi"),
]]
KEPT_CODES = re.compile(r"https?://[^\s?#@]+", re.I)  # an ordinary web address


def is_id_card(text):
    return len(text.split()) < 90 and bool(CARD_WORDS.search(text))


def is_private_code(payload, kind):
    """A QR code may stay only if it is a plain web address. Others log you in, pay somebody or hold a whole ID card."""
    if "QR" in kind or "DataMatrix" in kind:
        return not payload or not KEPT_CODES.fullmatch(payload.strip())
    return any(name in kind for name in ("PDF417", "Aztec"))  # boarding passes and driving licences


def find_in_picture(text):
    """What find() misses because of the way text in a picture looks or is read."""
    card, short = is_id_card(text), len(text.split()) < 90
    for m in MACHINE_LINE.finditer(text):
        yield Found(m.start(), m.end(), "id number")
    yield from find_in_file(text)
    if card:
        for m in ANY_DATE.finditer(text):
            yield Found(m.start(), m.end(), "date of birth")
    for m in WIFI.finditer(text):
        yield Found(m.start(1), m.end(1), "password")
    for m in MISREAD_SIGN.finditer(text):
        if looks_secret(m[1]):
            yield Found(m.start(1), m.end(1), "password")
    for pattern, kind in MISREAD_AT:
        for m in pattern.finditer(text):
            if any(c in m[1] for c in "@©®(.0123456789") and not is_placeholder(m[1]):
                yield Found(m.start(1), m.end(1), kind)
    numbers = text.translate(AS_DIGITS)
    for pattern in (IN_FOURS, ONE_BY_ONE):
        for m in pattern.finditer(numbers):
            number, seen = digits(m[0]), len(digits(text[m.start():m.end()]))
            years = all(re.fullmatch("(?:19|20)\\d\\d", part) for part in re.split("[ -]", m[0]))
            sure = len(number) == 16 or verhoeff_ok(number) or card or short and pattern is IN_FOURS
            if len(number) in (12, 16) and seen >= len(number) - 3 and sure and not years and not _is_sample(number, "card"):
                yield Found(m.start(), m.end(), "aadhaar" if len(number) == 12 or re.search(r"\bvid\b", text, re.I) else "card")
    for m in re.finditer(r"(?<!\w)[A-Z0-9|]{8,16}(?!\w)", text):
        found = _misread_id(m[0], short)
        if found:
            yield Found(m.start(), m.end(), found)
    for m in LICENCE.finditer(text):
        yield Found(m.start(), m.end(), "id number")
    for wrong, right in ("lI", "1I", "Il", "0O", "O0"):  # AIza is often read as Alza
        for f in _keys(text.replace(wrong, right)) if wrong in text else ():
            yield f


FILE_COLUMNS = [
    (re.compile(r"\W*(?:\w+[ _-])?(?:d\.? ?o\.? ?b\.?|(?:date of )?birth[ _-]?(?:date|day)?|born)\W*"), re.compile(rf"{DATE}|\d{{5}}", re.I), "date of birth"),
    (re.compile(r"\W*(?:\w+[ _-])?(?:passport|voter|epic|aadhaa?r|pan|driving licen[cs]e|dl)(?:[ _-]?(?:id|card))?[ _-]?(?:no|num|number)?\W*"),
     re.compile(r"(?=.*\d{3})[A-Z0-9][A-Z0-9 /-]{5,19}"), "id number"),
]
BIRTH_NUMBER = re.compile(r"\b(?:dob|birth\w*|birth date)\W{1,4}(\d{5})(?!\w)", re.I)  # how Excel stores a date


def is_private_label(text):
    """Is this the name of a password, account number, birth date or the like?"""
    return len(text) < 40 and bool(_private_columns([text.strip().lower()], (*COLUMNS, *FILE_COLUMNS)))


def find_in_file(text):
    """Birth dates, and columns of ID numbers. In a prompt they are left alone, in a document they are about a person."""
    for m in (*BIRTH.finditer(text), *BIRTH_NUMBER.finditer(text)):
        yield Found(m.start(1), m.end(1), "date of birth")
    yield from _columns(text, _lower(text), FILE_COLUMNS, ("dob", "d.o.b", "birth", "born", "passport", "voter", "epic", "adhar", "aadha", "pan", "licen", "dl"))


def _misread_id(value, short):
    """A PAN, passport or voter number in which some letters were read as digits, or digits as letters."""
    def fixed(letters, numbers, last=0):
        if len(value) != letters + numbers + last:
            return ""
        parts = value[:letters].translate(AS_LETTERS), value[letters:letters + numbers].translate(AS_DIGITS), value[letters + numbers:].translate(AS_LETTERS)
        return "".join(parts) if sum(a != b for a, b in zip("".join(parts), value)) <= 2 else ""
    if PAN.fullmatch(fixed(5, 4, 1)):
        return "pan"
    if short and (PASSPORT.fullmatch(fixed(1, 7)) or VOTER_ID.fullmatch(fixed(3, 7))):  # a photo may show only a part of the card
        return "id number"
    return None
