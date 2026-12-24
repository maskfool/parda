"""Opens any file that Parda can clean, also one that stands inside a text."""
import base64
import re
from urllib.parse import unquote

import objc

from parda.office import KINDS, Office
from parda.pdf import Pdf
from parda.pictures import Picture, Unreadable

ENDINGS = {"image/png": ".png", "image/jpeg": ".jpg", "application/pdf": ".pdf",
           **{mime: ending for mime, ending in zip(KINDS.values(), (".docx", ".xlsx", ".pptx"))}}

# How pictures, PDFs, zip files (Word and Excel too), old Office files, HEIC pictures and gzip start when written as base64.
START = re.compile(r"iVBORw0KGgo|(?:(?<![\w+/-])|(?<=\\[nr]))(?:[/_]|%2[Ff])9j(?:[/_]|%2[Ff])|R0lGOD[dl]h|UklGR|SUkqA|TU0AK|JVBERi0|UEsDB[A-P]|0M8R4KGx|AAAA[\w+/-]{2}Z0eXB|H4sI[A-H]")
LETTERS = r"(?:[\w+/-]|%2[BbFf])+(?:=|%3[Dd]){0,2}"
RUN = re.compile(LETTERS, re.A)
NEXT = r"""(?:["'][ \t]*[+\\]?|\\)?[ \t]*(?:\\r)?(?:\\n|\r?\n)[ \t>|]*(?:\d+(?:\t|→|[:-][ \t]))?[ \t]*["']?"""  # a new line, also in code or with a line number
NEXT_LINE = re.compile(NEXT)
LINE = re.compile(NEXT + f"({LETTERS})" + r"""(?=["']?[ \t;,)+\\]*(?:\\[rn]|[\r\n]|["']|$))""", re.A)  # with nothing else on it
USUAL_LENGTHS = {60, 64, 72, 76}  # of a line of base64
SHORTEST, SHORTEST_LINE = 60, 40


def open_file(data):
    with objc.autorelease_pool():
        if data.startswith(b"\xd0\xcf\x11\xe0"):
            raise Unreadable("this is an old Word or Excel file, or it needs a password")
        if data[:1024].lstrip().startswith(b"%PDF"):
            return Pdf(data)
        return Office(data) if data.startswith(b"PK\3\4") else Picture(data)


def as_text(data):
    """What a plain text file says, or None if it is another kind of file."""
    if data[:1024].lstrip().startswith((b"%PDF", b"{\\rtf")):
        return None  # these look like text, but parts of them are packed or cut into pieces
    for alphabet in ("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig", "cp1252"):
        try:
            text = data.decode(alphabet)
        except UnicodeDecodeError:
            continue
        return None if re.search(r"[\x00-\x08\x0e-\x1a\x1c-\x1f]", text) else text
    return None


def inside(text):
    """Where a text holds a picture or document as base64, as web pages, notebooks and emails do: (start, end) of each."""
    found, at = [], 0
    while start := START.search(text, at):
        first, end = start.start(), RUN.match(text, start.start()).end()
        length, is_second = end - first if end - first in USUAL_LENGTHS else 0, True
        while text[end - 1] != "=" and (line := LINE.match(text, end)):  # all lines are equally long, except for the last one
            size = len(line[1])
            if is_second and size >= max(length, SHORTEST_LINE):
                length = size  # the first line may have started further right
            if size > length:
                break
            end, is_second = line.end(1), False
            if size < length:
                break
        if end - first >= SHORTEST:
            found.append((first, end))
        at = max(end, start.end())
    return found


def from_base64(text):
    letters = NEXT_LINE.sub("", unquote(text)).replace("-", "+").replace("_", "/").rstrip("=")
    letters = letters[:-1] if len(letters) % 4 == 1 else letters  # cut off somewhere
    return base64.b64decode(letters + "=" * (-len(letters) % 4))


def to_base64(data, like):
    """Written the way the text had it: in one line, or in lines of the same length."""
    new, gap = base64.b64encode(data).decode(), NEXT_LINE.search(like)
    if not gap:
        return new
    return gap[0].join(new[i:i + gap.start()] for i in range(0, len(new), gap.start()))
