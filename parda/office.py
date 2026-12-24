"""Word, Excel and PowerPoint files. They are zip files full of XML.

Only the private texts in the XML are replaced with fakes, so the document looks as before. The same words are read in
several ways, because a label can stand next to its value, or at the top of its column.
"""
import io
import re
import zipfile
from decimal import Decimal
from html import unescape
from typing import NamedTuple
from xml.parsers import expat

from parda import detect
from parda.pictures import Unreadable, encoded, new_picture

MIME = "application/vnd.openxmlformats-officedocument."
KINDS = {"word/": MIME + "wordprocessingml.document", "xl/": MIME + "spreadsheetml.sheet", "ppt/": MIME + "presentationml.presentation"}
LARGEST = 200_000_000  # bytes after unpacking
MOST_TEXT = 3_000_000  # characters
MOST_ROUNDS = 6

TEXTS = {"xml", "rels", "vml", "svg"}
FILES = {"png", "jpg", "jpeg", "jfif", "gif", "bmp", "tif", "tiff", "heic", "webp", "pdf", "docx", "xlsx", "pptx"}  # these are cleaned on their own
HARMLESS = {"odttf", "fntdata", "ttf", "otf"}  # typefaces
BLANK_PREVIEW = "docProps/thumbnail."  # a small picture of the first page

TAG = re.compile(r"(<[/?!]?[^\s<>/?!]*(?:\"[^\"]*\"|'[^']*'|[^<>\"'])*>)")
ATTRIBUTE = re.compile(r"([\w.:-]+)(\s*=\s*)(\"[^\"]*\"|'[^']*')")
RUNS = {"t", "delText", "instrText", "delInstrText"}  # pieces of one paragraph, often cut in the middle of a word
PARAGRAPHS = {"p", "si", "is", "comment", "rPh"}
AUTHORS = {"creator", "lastModifiedBy", "Manager", "Company", "author", "initials", "userName", "lastEditedBy"}
PEOPLE = re.compile(r"commentAuthors|persons?/|people|authors")  # parts that list who wrote the comments
NOT_TEXT = re.compile(r"(?:xmlns|Type|ContentType|PartName|Extension|Requires|Ignorable|uri|\w*[rR]sid\w*|\w*Id|id|ID|\w*Guid|ref|sqref|r|t|spans|typeface|panose|algorithmName"
                      r"|hashValue|saltValue)")
SAYS_NOTHING = re.compile(r"[\s\d.,:;%+-]*|\{?[0-9A-Fa-f-]{36}\}?|[0-9A-Fa-f]{6,8}|\w{1,5}|(?:https?|urn):\S*(?:schemas|openxmlformats|microsoft\.com|w3\.org)\S*")
VALUES = {"s", "n", "d", "x", "filter", "docVar", "listItem", "customFilter", "date"}  # tags whose attributes hold what a cell or list says
LIKE_SPACE, LIKE_HYPHEN = "\u00a0\u2002\u2003\u2007\u2009\u202f", "\u2010\u2011\u2012\u2212"
SAME = str.maketrans(LIKE_SPACE + LIKE_HYPHEN, " " * len(LIKE_SPACE) + "-" * len(LIKE_HYPHEN))
NOT_SEEN = dict.fromkeys(map(ord, "\u00ad\u200b\u2060\ufeff"))


class Place(NamedTuple):
    """Where in the file a piece of text stands."""
    part: str
    token: int
    attribute: str = ""


class Office:
    def __init__(self, data):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as packed:
                entries = [entry for entry in packed.infolist() if not entry.is_dir()]
                if sum(entry.file_size for entry in entries) > LARGEST:
                    raise Unreadable("this file is too big")
                self.parts = {entry.filename: packed.read(entry) for entry in entries}
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError, OSError, ValueError) as error:
            raise Unreadable("this file is damaged or needs a password") from error
        self.kind = next((mime for folder, mime in KINDS.items() if any(name.startswith(folder) for name in self.parts)), None)
        if not self.kind or "[Content_Types].xml" not in self.parts or len(self.parts) != len(entries):
            raise Unreadable("Parda cannot read this kind of file")
        self.tokens, self.now, self.before = {}, {}, {}  # part -> its XML in pieces; place -> its text now; and as it was
        self.files, self.authors, self.hidden = [], {}, []
        self.done = {}  # place -> where in its text the fakes stand
        for name in self.parts:
            self._open(name)
        self.flows = [flow for name in self.tokens for flow in self._flows(name)]
        if sum(len(text) for text in self.now.values()) > MOST_TEXT:
            raise Unreadable("this file has too much text")

    def _open(self, name):
        ending = name.rpartition(".")[2].lower()
        if name.startswith(BLANK_PREVIEW):
            self.parts[name] = b""
        elif name.startswith("_xmlsignatures/"):
            raise Unreadable("this file is signed, and hiding something would break the signature")
        elif ending in TEXTS:
            self._cut(name, _decoded(self.parts[name]))
        elif ending in FILES:
            self.files.append(name)
        elif "vbaProject" in name:
            raise Unreadable("this file has macros, which Parda cannot check")
        elif ending not in HARMLESS and "printerSettings" not in name:
            raise Unreadable(f"this file holds another file of the type {ending[:12]!r}, which Parda cannot check")

    def _cut(self, name, text):
        """Every second token is a tag, the others are the text between them."""
        self.tokens[name] = tokens = TAG.split(text)
        for n, token in enumerate(tokens):
            if n % 2 == 0:
                if token.strip() or token and _tag(tokens[n - 1]) in RUNS and not tokens[n - 1].startswith("</"):
                    self._remember(Place(name, n), token)
            elif "=" in token and not token.startswith(("<?", "</")):
                tag = _tag(token)
                for attribute, _, value in ATTRIBUTE.findall(token):
                    local = attribute.rpartition(":")[2]
                    if attribute.startswith("xmlns") or NOT_TEXT.fullmatch(local) and not (local == "userId" and PEOPLE.search(name)):
                        continue
                    if local in AUTHORS or tag in VALUES or PEOPLE.search(name) or not SAYS_NOTHING.fullmatch(value[1:-1]):
                        self._remember(Place(name, n, attribute), value[1:-1])

    def _remember(self, place, written):
        self.before[place] = self.now[place] = unescape(written).translate(NOT_SEEN)

    # ---- The same words in several orders ----

    def _flows(self, name):
        """Lists of (what stands before it, place or label). One for the text, one for the attributes, one for the cells."""
        tokens, folder = self.tokens[name], name.rpartition("/")[0]
        text, gap, label, inside = [], "\n", "", ""
        for n, token in enumerate(tokens):
            if n % 2 == 0:
                place = Place(name, n)
                if place not in self.now:
                    continue
                if inside in RUNS:
                    text.append((gap, place))
                    gap = ""
                else:
                    text += [("\n", label or inside), (": ", place)]
                    gap = "\n"
                continue
            tag, closes = _tag(token), token.startswith("</")
            if closes or token.endswith("/>"):
                if tag in PARAGRAPHS or tag in ("br", "cr"):
                    gap += "\n"
                elif tag == "tab" and "=" not in token:
                    gap += "\t"
                elif tag == "tc":
                    gap = gap.rstrip("\n") + "\t"
                elif tag == "tr":
                    gap = re.sub(r"\t$", "", gap) + "\n"
                elif tag == "noBreakHyphen":
                    text.append((gap, "-"))
                    gap = ""
                elif tag in ("fldChar", "hyperlink"):
                    gap = gap or " "
            if not closes:
                inside = tag
                named = re.search(r"\s(?:\w+:)?name=\"([^\"]*)\"", token)
                label = unescape(named[1]) if named and tag in ("property", "docVar") else label if tag in ("lpwstr", "lpstr", "i4", "r8") else ""
            elif tag in RUNS:
                inside = ""
        attributes = []
        for place in [p for p in self.now if p.part == name and p.attribute]:
            named = re.search(r"\s(?:\w+:)?name=\"([^\"]*)\"", tokens[place.token])
            local = place.attribute.rpartition(":")[2]
            attributes += [("\n", unescape(named[1]) if named and local in ("val", "value") else local), (": ", place)]
        cells = self._cells(name) if folder in ("xl/worksheets", "xl/macrosheets") else []
        return [flow for flow in (text, attributes, cells) if flow]

    def _cells(self, name):
        """The cells of a sheet, row by row. Texts often stand in another part that all sheets share."""
        shared, cells, cell, inside, row = self._shared_texts(), {}, None, "", 0
        for n, token in enumerate(self.tokens[name]):
            if n % 2:
                closes, inside = token.startswith("</"), _tag(token)
                if inside == "row" and not closes:
                    row += 1
                if inside == "c" and not closes:
                    about = {key: value[1:-1] for key, _, value in ATTRIBUTE.findall(token)}
                    where = re.fullmatch(r"([A-Z]{1,3})(\d+)", about.get("r", ""))
                    row = int(where[2]) if where else row
                    column = _number_of(where[1]) if where else (cell[1] + 1 if cell and cell[0] == row else 1)
                    cell = row, column, about.get("t", "n")
                if closes:
                    inside = ""
            elif cell and inside in ("v", "t") and Place(name, n) in self.now:
                place = Place(name, n)
                if cell[2] == "s":
                    index = self.now[place].strip()
                    cells.setdefault(cell[:2], []).extend(shared[int(index)] if index.isdigit() and int(index) < len(shared) else [])
                else:
                    if cell[2] == "n":
                        self.now[place] = _as_digits(self.now[place])
                        self.before[place] = self.now[place]
                    cells.setdefault(cell[:2], []).append(place)
        flow, width = [], min(60, max((column for _, column in cells), default=0))
        last_row, last_column = None, 0
        for row, column in sorted(cells):
            if row != last_row:
                gap = "" if last_row is None else "\t" * max(0, width - last_column) + "\n"
                last_row, last_column = row, 1
                gap += "\t" * min(60, column - 1)
            else:
                gap = "\t" * min(60, column - last_column)
            for place in cells[row, column]:
                flow.append((gap, place))
                gap = ""
            last_column = column
        return flow

    def _shared_texts(self):
        if not hasattr(self, "_shared"):
            self._shared, inside = [], ""
            for n, token in enumerate(self.tokens.get("xl/sharedStrings.xml", [])):
                if n % 2:
                    inside = "" if token.startswith("</") else _tag(token)
                    if inside == "si":
                        self._shared.append([])
                elif inside == "t" and self._shared and Place("xl/sharedStrings.xml", n) in self.now:
                    self._shared[-1].append(Place("xl/sharedStrings.xml", n))
        return self._shared

    # ---- Hiding ----

    def texts(self):
        """What the AI should look at for names."""
        wanted = re.compile(r"word/(?!styles|settings|theme|font|numbering|webSettings)|xl/worksheets/|xl/(?:threadedC|c)omments|ppt/(?:slides|notesSlides|comments)/")
        return [_written(flow, self.now)[0] for flow in self.flows if wanted.match(flow[0][1].part if isinstance(flow[0][1], Place) else flow[1][1].part)
                and not any(isinstance(p, Place) and p.attribute for _, p in flow[:2])]

    def hide(self, changes, level):
        """changes(text) gives the (start, end, kind, fake) of everything private in it. Goes on until nothing is left.

        Pauses after each part of the file, so that other chats need not wait.
        """
        if level not in ("", "secrets"):
            self._hide_authors()
        for _ in range(MOST_ROUNDS):
            found = 0
            for flow in self.flows:
                for one in (flow, _as_form(flow, self.now), _as_pairs(flow, self.now)):
                    if one:
                        found += self._apply(one, changes)
                        yield
            if not found:
                return
        raise Unreadable("Parda could not hide everything private in it")

    def _apply(self, flow, changes):
        text, places = _written(flow, self.now)
        edits, number = {}, 0
        for start, end, kind, fake in changes(text) if text.strip() else []:
            while number < len(places) and places[number][1] <= start:
                number += 1
            touched = []
            for begin, stop, place in places[number:]:
                if begin >= end:
                    break
                touched.append((place, max(start, begin) - begin, min(end, stop) - begin))
            new = [(place, a, b) for place, first, last in touched for a, b in self._not_done(place, first, last)]
            if new != touched:  # part of it is a fake already, so only the rest goes
                fake = ""
            for n, (place, a, b) in enumerate(new):
                edits.setdefault(place, set()).add((a, b, "" if n else fake))
            if new:
                self.hidden.append((kind, fake))
        for place, cuts in edits.items():
            self._replace(place, cuts)
        return len(edits)

    def _not_done(self, place, start, end):
        """The parts of a find that are not a fake yet. Spaces and commas do not count."""
        parts = []
        for a, b in [*self.done.get(place, []), (end, end)]:
            if b > start or a == end:
                if re.search(r"\w", self.now[place][start:min(a, end)]):
                    parts.append((start, min(a, end)))
                start = max(start, b)
                if start >= end:
                    break
        return parts

    def _replace(self, place, cuts):
        text, new, done, last = self.now[place], "", [], 0
        kept = iter(self.done.get(place, []))
        old = next(kept, None)
        for start, end, fake in [*sorted(cuts), (len(text), len(text), "")]:
            if start < last:
                continue  # a text that stands in several cells is found several times
            while old and old[1] <= start:
                done.append((old[0] - last + len(new), old[1] - last + len(new)))
                old = next(kept, None)
            new += text[last:start]
            if fake:
                done.append((len(new), len(new) + len(fake)))
            new, last = new + fake, end
        self.now[place], self.done[place] = new, sorted(done)

    def _hide_authors(self):
        for place, text in self.now.items():
            tag = _tag(self.tokens[place.part][place.token - (0 if place.attribute else 1)])
            local = place.attribute.rpartition(":")[2] if place.attribute else tag
            person = PEOPLE.search(place.part) and local in ("name", "displayName", "userId")
            if (local in AUTHORS or person) and text.strip() and not re.fullmatch(r"Author \d+", text):
                self.now[place] = "A" if local == "initials" else self.authors.setdefault(text, f"Author {len(self.authors) + 1}")
            elif local == "url" and tag == "absPath":  # the folder on this Mac in which the file was saved
                self.now[place] = ""

    def result(self):
        out = io.BytesIO()
        changed = {}
        for place, text in self.now.items():
            if text != self.before[place]:
                changed.setdefault(place.part, []).append(place)
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as packed:
            for name, data in self.parts.items():
                if name in self.tokens:
                    data = self._rebuilt(name, changed.get(name, []))
                elif name.startswith(BLANK_PREVIEW):
                    data = encoded(new_picture(8, 8), "public.png" if name.lower().endswith("png") else "public.jpeg")
                packed.writestr(zipfile.ZipInfo(name, (2000, 1, 1, 0, 0, 0)), data, zipfile.ZIP_DEFLATED)
        return out.getvalue(), self.kind

    def _rebuilt(self, name, places):
        tokens = list(self.tokens[name])
        for place in places:
            text = _escaped(self.now[place])
            if place.attribute:
                tokens[place.token] = ATTRIBUTE.sub(lambda m: f'{m[1]}{m[2]}"{text}"' if m[1] == place.attribute else m[0], tokens[place.token])
            else:
                tokens[place.token] = text
                self._note_cell_type(tokens, place)
        data = "".join(tokens).encode()
        try:
            expat.ParserCreate().Parse(data, True)
        except expat.ExpatError as error:
            raise Unreadable("the cleaned file could not be written") from error
        return data

    def _note_cell_type(self, tokens, place):
        """A number whose fake is not a number any more must be marked as text."""
        if _tag(tokens[place.token - 1]) == "v" and not re.fullmatch(r"-?\d+(\.\d+)?", self.now[place]):
            n = next((n for n in range(place.token - 1, max(0, place.token - 12), -2) if _tag(tokens[n]) == "c" and not tokens[n].startswith("</")), None)
            if n and not re.search(r"\st=", tokens[n]):
                tokens[n] = re.sub(r"(/?>)$", r' t="str"\1', tokens[n])


def _decoded(data):
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = re.sub(r"(<\?xml[^>]*encoding=)[\"'][^\"']*[\"']", r'\1"UTF-8"', data.decode("utf-16"), count=1)
    else:
        declared = re.match(rb"(?:\xef\xbb\xbf)?\s*<\?xml[^>]*encoding=[\"']([\w-]+)", data)
        if declared and declared[1].lower() not in (b"utf-8", b"us-ascii", b"ascii"):
            raise Unreadable("this file uses an unusual alphabet")
        text = data.decode("utf-8-sig", "replace")
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise Unreadable("this file has a part that Parda cannot check")
    text = re.sub(r"<!\[CDATA\[(.*?)\]\]>", lambda m: _escaped(m[1]), text, flags=re.S)
    return re.sub(r"<!--.*?-->", "", text, flags=re.S)


def _tag(token):
    return re.match(r"</?(?:[\w.-]+:)?([\w.-]*)", token)[1] if token.startswith("<") else ""


def _escaped(text):
    text = "".join(c for c in text if c >= " " or c in "\t\n\r")
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _number_of(column):
    number = 0
    for letter in column:
        number = 26 * number + ord(letter) - 64
    return number


def _as_digits(number):
    """Excel writes a long number as 2.34567890124E11."""
    if re.fullmatch(r"\d+(?:\.\d+)?[eE]\+?\d{1,2}", number) and Decimal(number) == int(Decimal(number)):
        return str(int(Decimal(number)))
    return number


def _written(flow, now):
    """The text, and the (start, end, place) of each piece in it."""
    parts, places, length = [], [], 0
    for gap, place in flow:
        piece = now[place].translate(SAME) if isinstance(place, Place) else place
        parts += [gap, piece]
        length += len(gap)
        if isinstance(place, Place):
            places.append((length, length + len(piece), place))
        length += len(piece)
    return "".join(parts), places


def _rows(flow):
    """The lines, each as {column: list of pieces}."""
    rows, column = [{}], 0
    for gap, place in flow:
        if "\n" in gap:
            rows.append({})
            gap, column = gap.rpartition("\n")[2], 0
        column += gap.count("\t")
        rows[-1].setdefault(column, []).append((gap.replace("\t", ""), place))
    return rows


def _as_form(flow, now):
    """Lines with two cells, as in: Password | Tiger"""
    return _with_labels([tuple(row.values()) for row in _rows(flow) if len(row) == 2])


def _as_pairs(flow, now):
    """A label and the cell next to it or under it. In the first line of a table all are labels, so the other cell must look like a value."""
    def text(cell):
        return "".join(gap + (now[p] if isinstance(p, Place) else p) for gap, p in cell)
    rows = _rows(flow)
    pairs = [pair for row in rows if len(row) > 2 for pair in zip(row.values(), list(row.values())[1:])]
    for n, row in enumerate(rows):
        for column, cell in row.items():
            if detect.is_private_label(text(cell)):
                for below in rows[n + 1:]:  # all of its column, if these are single words. Else it is a heading with sentences under it
                    if column not in below or len(row) < 2 and re.search(r"\s", text(below[column]).strip()):
                        break
                    pairs.append((cell, below[column]))
    return _with_labels([(a, b) for a, b in pairs if not re.search(r"\d", text(a)) and re.search(r"\d|[^\w\s]", text(b)) and len(text(a)) < 40])


def _with_labels(pairs):
    return [piece for label, value in pairs for piece in [("\n", label[0][1]), *label[1:], (": ", value[0][1]), *value[1:]]]
