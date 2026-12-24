"""Finds and hides the private parts of pictures, with macOS's own text recognition. Nothing leaves this Mac.

A picture is read several times, because macOS overlooks small text in a big picture. Private parts get a black box, and
the result is read again until nothing private is left. Only then may a box be turned into a fake value.
"""
import math
import re
import struct
import unicodedata
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import NamedTuple

import objc

# Named one by one, because PyObjC fails when several threads look up a new name at the same moment.
from AppKit import NSAttributedString, NSColor, NSFont, NSFontAttributeName, NSForegroundColorAttributeName, NSGraphicsContext
from Foundation import NSData, NSMutableData
from Quartz import (
    CGBitmapContextCreate, CGBitmapContextCreateImage, CGBitmapContextGetBytesPerRow, CGColorSpaceCreateWithName,
    CGContextConcatCTM, CGContextDrawImage, CGContextFillRect, CGContextRestoreGState, CGContextRotateCTM, CGContextSaveGState,
    CGContextScaleCTM, CGContextSetInterpolationQuality, CGContextSetRGBFillColor, CGContextSetTextDrawingMode,
    CGContextTranslateCTM, CGDataProviderCopyData, CGImageCreateWithImageInRect, CGImageDestinationAddImage,
    CGImageDestinationCreateWithData, CGImageDestinationFinalize, CGImageGetAlphaInfo, CGImageGetDataProvider,
    CGImageGetHeight, CGImageGetWidth, CGImageSourceCopyPropertiesAtIndex, CGImageSourceCreateImageAtIndex,
    CGImageSourceCreateWithData, CGImageSourceGetCount, CGImageSourceGetType,
    CIContext, CIImage, kCGColorSpaceSRGB, kCGImageAlphaNone, kCGImageAlphaNoneSkipFirst, kCGImageAlphaNoneSkipLast,
    kCGImageAlphaPremultipliedLast, kCGImageDestinationLossyCompressionQuality, kCGImagePropertyGPSDictionary,
    kCGImagePropertyOrientation, kCGImagePropertyPixelHeight, kCGImagePropertyPixelWidth,
    kCGInterpolationHigh, kCGTextInvisible,
)
from Vision import (
    VNDetectBarcodesRequest, VNImageRequestHandler, VNRecognizeTextRequest, VNRequestTextRecognitionLevelAccurate,
)

from parda import detect

MOST_PIXELS = 100_000_000
TILE, OVERLAP = 1200, 400
LARGEST_PNG = 3_500_000  # bytes; Claude refuses pictures over 5 MB, and the text form is a third longer
NO_FAKE = {"private key", "cookie", "encoded text", "code", "machine line"}  # these always get a black box
SAVED_AS = {"public.png": "image/png", "public.jpeg": "image/jpeg", "com.compuserve.gif": "image/gif", "public.tiff": "image/tiff",
            "com.microsoft.bmp": "image/bmp"}
HIDDEN = "[hidden]"
WIDE_GAP = 2.5  # letter heights between two columns
NARROW_GAP = 0.8  # the least that can be between two columns; an ordinary space is about 0.3
UNREADABLE_CARD = "it looks like an ID card, but Parda cannot read its number"

_readers = ThreadPoolExecutor(4, "Reader")


class Unreadable(Exception):
    """The file could not be checked, so it must not be sent without asking."""


class Word(NamedTuple):
    text: str
    corners: tuple  # of its box, in pixels from the bottom left of the picture
    angle: float  # of its line; 0 is level


class Spot(NamedTuple):
    """A private part of the picture."""
    kind: str
    value: str
    box: tuple  # left, bottom, right, top after turning the picture so that the text is level
    angle: float
    part: int = 0  # which line of the value, if it has several
    exact: bool = True  # False when it was put together from overlapping pieces


class Picture:
    """A picture file. Pages are opened, cleaned and handed back one at a time, so that a long PDF needs little memory."""

    count = 1

    def __init__(self, data):
        source = CGImageSourceCreateWithData(NSData.dataWithBytes_length_(data, len(data)), None)
        if source is None or not CGImageSourceGetCount(source):
            raise Unreadable("macOS could not read this image")
        about = CGImageSourceCopyPropertiesAtIndex(source, 0, None) or {}
        self.width, self.height = about.get(kCGImagePropertyPixelWidth, 0), about.get(kCGImagePropertyPixelHeight, 0)
        if self.width * self.height > MOST_PIXELS:
            raise Unreadable("this picture is too big")
        self.image = CGImageSourceCreateImageAtIndex(source, 0, None)
        if self.image is None:
            raise Unreadable("this image is damaged")
        self.type = str(CGImageSourceGetType(source))
        self.is_photo = self.type in ("public.jpeg", "public.heic", "public.heif")
        self.size, self.turned = len(data), about.get(kCGImagePropertyOrientation, 1)
        notes, leftovers = _around_the_picture(data)
        self.unseen_text = "\n".join([*_strings(about), notes])  # what cameras and programs write into the file
        # Other pictures in the same file would go unchecked, and a photo can say where it was taken.
        self.must_rewrite = leftovers or CGImageSourceGetCount(source) > 1 or bool(about.get(kCGImagePropertyGPSDictionary))
        self.new_image = None

    def page(self, number):
        with objc.autorelease_pool():
            return Page(_upright(self.image, self.turned))

    def keep(self, page, fakes):
        self.new_image = page.finished(fakes)

    def result(self, same_type=False):
        """(data, type) of the cleaned file. In a Word file the type may not change."""
        with objc.autorelease_pool():
            if same_type and self.type in SAVED_AS:
                return encoded(self.new_image, self.type), SAVED_AS[self.type]
            if not self.is_photo:
                data = encoded(self.new_image, "public.png")
                if len(data) <= max(LARGEST_PNG, self.size):
                    return data, "image/png"
            return encoded(self.new_image, "public.jpeg"), "image/jpeg"


PNG_PARTS = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"iCCP", b"pHYs", b"sBIT", b"bKGD", b"hIST", b"tIME", b"cICP", b"iDOT", b"oFFs", b"vpAg", b"caNv"}
PNG_NOTES = {b"tEXt", b"zTXt", b"iTXt", b"eXIf"}


def _around_the_picture(data):
    """The notes in a picture file, and whether it must be saved again as Parda sees it.

    That is needed when something follows the picture, because some programs leave the old one in the file after cropping. It is also
    needed when the end is missing: macOS shows such a picture empty, but another program could still see a part of it.
    """
    notes, place = [], 0
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        place, kind = 8, b""
        while kind != b"IEND" and place + 12 <= len(data):
            size, kind = struct.unpack_from(">I4s", data, place)
            if kind in PNG_NOTES:
                notes.append(_unpacked(data[place + 8:place + 8 + size]))
            elif kind not in PNG_PARTS:
                return "", True
            place += 12 + size
        if kind != b"IEND":
            return "", True
    elif data.startswith(b"\xff\xd8"):
        place = 2
        while place + 4 <= len(data) and data[place] == 0xFF and data[place + 1] != 0xDA:
            size = 2 + int.from_bytes(data[place + 2:place + 4], "big")
            if data[place + 1] == 0xFE or 0xE1 <= data[place + 1] <= 0xEF:
                notes.append(data[place + 4:place + size])
            place += size
        place = data.find(b"\xff\xd9", place) + 2  # these two bytes never appear inside the picture itself
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        place = 12
        while place + 8 <= min(len(data), 8 + int.from_bytes(data[4:8], "little")):
            size = int.from_bytes(data[place + 4:place + 8], "little")
            if data[place:place + 4] in (b"EXIF", b"XMP "):
                notes.append(data[place + 8:place + 8 + size])
            place += 8 + size + size % 2
    readable = b"\n".join(part for note in notes for part in re.findall(rb"[\t\n\r\x20-\x7e\x80-\xff]{6,}", note))
    return without_previews(readable), place != len(data)


def without_previews(note):
    """Adobe's programs write a tiny picture into the notes, as thousands of letters."""
    return re.sub(rb"<(\w+:image)>.*?</\1>|<\?xpacket.*?>|[ \t]{9,}", b" ", note, flags=re.S).decode("utf-8", "replace")


def _unpacked(note):
    """A note in a PNG can be compressed. Its name comes first."""
    for start in (m.end() for m in re.finditer(rb"\0", note[:200])):
        try:
            return note + b"\n" + zlib.decompressobj().decompress(note[start:], 1_000_000)
        except zlib.error:
            pass
    return note


def _strings(node):
    """Every text in the notes of a picture file."""
    if isinstance(node, str):
        return [node]
    values = node.values() if hasattr(node, "values") else node if isinstance(node, (list, tuple)) or hasattr(node, "objectEnumerator") else ()
    return [text for value in values for text in _strings(value)]


def _upright(image, turned):
    """Phones save a photo as the camera was held, with a note how to turn it."""
    if turned == 1:
        return image
    width, height = CGImageGetWidth(image), CGImageGetHeight(image)
    if turned > 4:
        width, height = height, width
    picture = CIImage.imageWithCGImage_(image).imageByApplyingOrientation_(turned)
    return CIContext.context().createCGImage_fromRect_(picture, picture.extent())


def encoded(image, kind, quality=0.92):
    if kind == "public.jpeg":
        image = _drawn(image, CGImageGetWidth(image), CGImageGetHeight(image), (1, 1, 1))
    data = NSMutableData.data()
    target = CGImageDestinationCreateWithData(data, kind, 1, None)
    CGImageDestinationAddImage(target, image, {kCGImageDestinationLossyCompressionQuality: quality})
    if not CGImageDestinationFinalize(target):
        raise Unreadable("this picture is damaged")
    return bytes(data)


# ---- Reading ------------------------------------------------------------------------------

class Page:
    """One picture, or one page of a PDF."""

    def __init__(self, image, lines=None):
        self.original = self.image = image
        self.known_lines = lines  # the text that a PDF holds itself
        self.see_through = lines is None and _is_see_through(image)
        self.spots, self.has_hidden_text = [], False
        self.read()

    def read(self):
        width, height = CGImageGetWidth(self.image), CGImageGetHeight(self.image)
        with objc.autorelease_pool():
            # White text on nothing can only be seen on black, and the other way round.
            seen = [_drawn(self.image, width, height, paper) for paper in ((1, 1, 1), (0, 0, 0))] if self.see_through else [self.image]
            self.readings = [reading for image in seen for reading in _read(image, zoom=not self.known_lines)]
            if self.known_lines and not self.spots:
                self.readings.append(self.known_lines)
            self.codes = [code for image in seen for code in _codes(image)]
        # A box stands for the value it hides. Otherwise the next line would look like the value of this label.
        boxes = [[Word(HIDDEN, _corners(group[0]), group[0].angle)] for group in _groups(self.spots)]
        self.readings = [[line for line in reading if not _under(line, boxes)] + boxes for reading in self.readings]
        self.texts = [text for lines in self.readings for text in _texts(lines)]
        self.text = max((t.text for t in self.texts if t.main), key=len, default="")

    def private_spots(self, find, level="personal"):
        """find(text) gives the (start, end, kind, value) of everything private in it. No level means that Parda is off."""
        spots = [spot for text in self.texts for start, end, kind, value in find(text.text) for spot in text.spots(start, end, kind, value)]
        card = level not in ("", "secrets") and detect.is_id_card(self.text)
        spots += [Spot("code", payload, _box([word], 0), 0) for payload, kind, word in self.codes
                  if card or level and detect.is_private_code(payload, kind) or find(payload)]
        if card and not self.spots and not re.search(r"[xX*]{4} ?[xX*]{4}", self.text):  # some cards hide the number themselves
            if not any(s.kind in ("aadhaar", "pan", "id number", "card") for s in spots):
                raise Unreadable(UNREADABLE_CARD)
        return spots

    def hide(self, spots):
        """Black boxes over the spots. Then read again, because one reading can see what another one missed."""
        self.spots += spots
        with objc.autorelease_pool():
            self.image = _painted(self.image, spots)
        self.read()

    def values(self):
        """The (value, kind) pairs that were hidden, each in its most believable reading."""
        return [(best.value, best.kind) for best in map(_best, _groups(self.spots)) if best]

    def finished(self, fakes):
        """The picture with black boxes, or with the fakes in their place: {(value, kind): fake}."""
        return _with_fakes(self.original, self.spots, fakes) if fakes and self.spots else self.image

    def lines_after(self, fakes):
        """What can still be read, for the text behind the picture of a PDF page."""
        lines = [(" ".join(w.text for w in line), Spot("", "", _box(line, line[0].angle), line[0].angle))
                 for line in max(self.readings, key=lambda reading: sum(map(len, reading)), default=[]) if line[0].text != HIDDEN]
        for best in map(_best, _groups(self.spots)):
            if best:
                fake = _fake_part(best, fakes)
                lines.append((fake or HIDDEN, best))
        return lines


def _read(image, zoom=True):
    """Several readings of the picture. macOS misses small lines that do not lie level, so a turned picture is also read level."""
    readings = _read_as_it_is(image, zoom)
    turns = Counter()
    for line in (line for reading in readings for line in reading):
        turns[round(line[0].angle / (math.pi / 2)) % 4] += sum(len(word.text) for word in line)
    turn = turns.most_common(1)[0][0] if turns else 0
    if turn:
        width, height = CGImageGetWidth(image), CGImageGetHeight(image)
        back = {1: lambda x, y: (width - y, x), 2: lambda x, y: (width - x, height - y), 3: lambda x, y: (y, height - x)}[turn]
        readings += [[[Word(word.text, tuple(back(*corner) for corner in word.corners), math.remainder(word.angle + turn * math.pi / 2, math.tau))
                       for word in line] for line in reading] for reading in _read_as_it_is(_turned(image, turn), zoom)]
    return readings


def _turned(image, turn):
    """The picture, turned clockwise by so many quarters."""
    width, height = CGImageGetWidth(image), CGImageGetHeight(image)
    canvas = new_canvas(width, height) if turn == 2 else new_canvas(height, width)
    CGContextConcatCTM(canvas, {1: (0, -1, 1, 0, 0, width), 2: (-1, 0, 0, -1, width, height), 3: (0, 1, -1, 0, height, 0)}[turn])
    CGContextDrawImage(canvas, ((0, 0), (width, height)), image)
    return CGBitmapContextCreateImage(canvas)


def _read_as_it_is(image, zoom):
    """Several readings, each a list of lines of words. Without zoom, letters under 10 pixels are missed."""
    width, height = CGImageGetWidth(image), CGImageGetHeight(image)
    if width < 12 or height < 6:
        return []  # too small for a single letter
    whole = (0, 0, width, height)
    if width <= TILE and height <= TILE:
        views = [[(whole, 1, whole)], [(whole, 3 if max(width, height) < 500 else 2, whole)]]
    else:
        tiles = _tiles(width, height)
        views = [[(whole, 1, whole)], [(tile, 1, core) for tile, core in tiles], [(tile, 2, core) for tile, core in tiles] if zoom else []]
    jobs = [(image, *part) for view in views for part in view]
    lines = iter(_readers.map(lambda job: _read_part(*job), jobs))
    return [[line for _ in view for line in next(lines)] for view in views]


def _tiles(width, height):
    """Overlapping squares, each with the area in the middle for which it is responsible."""
    def cut(length):
        starts = list(range(0, max(1, length - OVERLAP), TILE - OVERLAP))
        return [(a, min(TILE, length - a), a + OVERLAP / 2 if a else 0, a + TILE - OVERLAP / 2 if a != starts[-1] else length) for a in starts]
    return [((x, y, w, h), (left, top, right - left, bottom - top))
            for y, h, top, bottom in cut(height) for x, w, left, right in cut(width)]


def _read_part(image, area, zoom, core):
    """The lines in one area, with only the words whose middle lies in its core. Areas count from the top left."""
    with objc.autorelease_pool():
        x, y, w, h = area
        full_height = CGImageGetHeight(image)
        part = image if (w, h) == (CGImageGetWidth(image), full_height) else CGImageCreateWithImageInRect(image, ((x, y), (w, h)))
        part = _drawn(part, w * zoom, h * zoom) if zoom != 1 else part
        request = VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(VNRequestTextRecognitionLevelAccurate)
        request.setUsesLanguageCorrection_(False)  # it would "correct" passwords into words
        request.setAutomaticallyDetectsLanguage_(True)  # Indian ID cards also have Hindi on them
        _perform(part, request)

        def place(corner):
            return x + corner.x * w, full_height - y - h + corner.y * h
        lines = []
        for found in request.results() or []:
            best = found.topCandidates_(1)[0]
            text, words = best.string(), []
            left, right = place(found.bottomLeft()), place(found.bottomRight())
            angle = math.atan2(right[1] - left[1], right[0] - left[0])
            for m in re.finditer(r"\S+", text):
                start = len(text[:m.start()].encode("utf-16-le")) // 2  # how macOS counts letters
                box, _ = best.boundingBoxForRange_error_((start, len(m[0].encode("utf-16-le")) // 2), None)
                box = box or found
                corners = tuple(place(c()) for c in (box.bottomLeft, box.bottomRight, box.topRight, box.topLeft))
                middle_x, middle_y = sum(c[0] for c in corners) / 4, full_height - sum(c[1] for c in corners) / 4
                if core[0] <= middle_x <= core[0] + core[2] and core[1] <= middle_y <= core[1] + core[3]:
                    words.append(Word(_plain(m[0]), corners, angle))
            if words:
                lines.append(words)
        return lines


LOOK_ALIKES = str.maketrans("АВЕІЈКМНОРЅСТУХаеіјорсухѕԁһΑΒΕΗΙΚΜΝΟΡΤΥΧο", "ABEIJKMHOPSCTYXaeijopcyxsdhABEHIKMNOPTYXo")


def _plain(word):
    """macOS sometimes reads a Russian or Greek letter that looks like ours, or Hindi digits."""
    word = "".join(str(unicodedata.digit(c)) if c.isdigit() and not c.isascii() else c for c in word)
    return word.translate(LOOK_ALIKES) if re.search("[A-Za-z0-9]", word) else word


def _codes(image):
    """(payload, kind, place) of every QR code and bar code."""
    width, height = CGImageGetWidth(image), CGImageGetHeight(image)
    if min(width, height) < 20:
        return []
    areas = [(0, 0, width, height)] + ([tile for tile, _ in _tiles(width, height)] if max(width, height) > TILE else [])
    found = {}
    for x, y, w, h in areas:
        part = image if (w, h) == (width, height) else CGImageCreateWithImageInRect(image, ((x, y), (w, h)))
        request = VNDetectBarcodesRequest.alloc().init()
        _perform(part, request)
        for code in request.results() or []:
            corners = tuple((x + c.x * w, height - y - h + c.y * h) for c in (code.bottomLeft(), code.bottomRight(), code.topRight(), code.topLeft()))
            left, bottom, right, top = _box([Word("", corners, 0)], 0)
            edge = 0.08 * max(right - left, top - bottom)  # macOS draws the box a little too small
            box = (left - edge, bottom - edge), (right + edge, bottom - edge), (right + edge, top + edge), (left - edge, top + edge)
            found[round(left / 20), round(bottom / 20)] = code.payloadStringValue() or "", str(code.symbology()), Word("", box, 0)
    return list(found.values())


def _perform(image, request):
    handler = VNImageRequestHandler.alloc().initWithCGImage_options_(image, None)
    done, _ = handler.performRequests_error_([request], None)
    if not done:
        raise Unreadable("macOS could not read this image")


def warm_up():
    """The first picture after a start takes up to half a minute, because macOS has to load its language model."""
    try:
        _read(new_picture(200, 60))
    except Unreadable:
        pass  # then the first real picture will say so


# ---- From words to text, and back to places ------------------------------------------------

class Text:
    """Words written one after another, with the place of each."""

    def __init__(self, main=False):
        self.text, self.words, self.main = "", [], main

    def add(self, separator, word, row, exact=True):
        self.text += separator
        self.words.append((len(self.text), len(self.text) + len(word.text), word, row, exact))
        self.text += word.text

    def spots(self, start, end, kind, value):
        """One spot for each row that the value covers."""
        rows = {}
        for begin, stop, word, row, exact in self.words:
            if begin < end and start < stop and word.text != HIDDEN:
                rows.setdefault(row, []).append((begin, stop, word, exact))
        if kind in ("password", "api key", "random key") and rows:
            self._add_rest(rows, end)
        if HIDDEN in value and sum(min(stop, end) - max(begin, start) for words in rows.values() for begin, stop, *_ in words) < 4:
            return  # nothing new next to a box
        if "<<" in value:  # the lines at the bottom of a passport, which are read with gaps
            kind = "machine line"
            rows = {row: [(b, s, w, e) for b, s, w, r, e in self.words if r == row and w.text != HIDDEN] for row in rows}
            start, end = 0, len(self.text)
        for part, words in enumerate(rows.values()):
            (first, stop, word, _), (last_begin, last, last_word, _) = words[0], words[-1]
            angle = max((w for _, _, w, _ in words), key=lambda w: len(w.text)).angle
            left, bottom, right, top = _box([w for _, _, w, _ in words], angle)
            if start > first:  # as in password=X, which macOS sees as one word
                left = _cut(word, start - first, angle, before=True)
            if last_begin < end < last:
                right = _cut(last_word, end - last_begin, angle, before=False)
            if "<<" in value:  # the other lines there may have been misread, so they are covered too
                height, left, right = top - bottom, 2 * left - right, 2 * right - left
                bottom, top = bottom - 2.2 * height, top + 2.2 * height
            yield Spot(kind, value, (left, bottom, right, top), angle, part, all(exact for *_, exact in words))

    def _add_rest(self, rows, end):
        """macOS sometimes puts a space into a key. What follows it belongs to the key if it looks like that."""
        row = max(rows)
        for begin, stop, word, its_row, exact in self.words:
            looks_like_a_key = re.search(r"\d", word.text) and re.search("[A-Za-z]", word.text) and not re.search("[=:,]", word.text)
            if its_row == row and begin == end + 1 and self.text[end] == " " and looks_like_a_key:
                rows[row].append((begin, stop, word, False))
                end = stop


def _cut(word, letters, angle, before):
    """Where in the word a letter starts. Letters are not equally wide, so this leaves some room."""
    left, _, right, _ = _box([word], angle)
    font = {NSFontAttributeName: NSFont.fontWithName_size_("Helvetica", 20)}

    def width(text):
        return NSAttributedString.alloc().initWithString_attributes_(text, font).size().width
    guesses = letters / len(word.text), width(word.text[:letters]) / max(1, width(word.text))
    room = 0.35 * (right - left) / len(word.text) + 0.02 * (right - left)
    return left + min(guesses) * (right - left) - room if before else left + max(guesses) * (right - left) + room


def _box(words, angle):
    c, s = math.cos(angle), math.sin(angle)
    return around([(x * c + y * s, y * c - x * s) for word in words for x, y in word.corners])


def around(points):
    return min(x for x, _ in points), min(y for _, y in points), max(x for x, _ in points), max(y for _, y in points)


def _texts(lines):
    """The same words put together in several ways, because a label can stand left of its value, above it, or a line earlier."""
    if not lines:
        return []
    angles = Counter(round(line[0].angle, 1) for line in lines)
    usual = max((line for line in lines if round(line[0].angle, 1) == angles.most_common(1)[0][0]), key=len)[0].angle
    level = [line for line in lines if abs(math.remainder(line[0].angle - usual, math.tau)) < 0.2]
    rows = _rows(level, usual) + [[(line, _box(line, line[0].angle))] for line in lines if line not in level]
    texts = [_joined(rows, main=True)]
    if any(len(_cells(row)) == 2 for row in rows):
        texts.append(_joined(rows, form=True))  # "Password    X"
    glued = _joined(rows, glue=True)
    if glued.text != texts[0].text:
        texts.append(glued)
    labels = _labels_above([(line, _box(line, usual)) for line in level])
    if labels:
        texts.append(_joined(labels, between="\n\n\n", always_wide=True))
    below = _below_labels([[(word, _box([word], usual)) for line, _ in row for word in line] for row in rows])
    if below:
        texts.append(_joined(below, between="\n\n\n", always_wide=True))
    wrapped = _joined(rows, wrap=True)
    if wrapped.text != texts[0].text:
        texts.append(wrapped)
    return texts


def _rows(lines, angle):
    """Lines next to each other become one row, because macOS reads a table piece by piece."""
    placed = sorted(((line, _box(line, angle)) for line in lines), key=lambda item: -(item[1][1] + item[1][3]))
    rows = []
    for line, box in placed:
        if rows and any(min(box[3], other[3]) - max(box[1], other[1]) > 0.5 * min(box[3] - box[1], other[3] - other[1]) for _, other in rows[-1]):
            rows[-1].append((line, box))
        else:
            rows.append([(line, box)])
    return [sorted(row, key=lambda item: item[1][0]) for row in rows]


def _labels_above(placed):
    """Pairs of a short label and what is written under it."""
    pairs = []
    for label, (left, bottom, right, top) in placed:
        if len(label) > 5 or any(c.isdigit() for word in label for c in word.text):
            continue
        height = top - bottom
        if any(-0.5 < (box[0] - right) / height < 2.5 and box[1] < (bottom + top) / 2 < box[3] for _, box in placed):
            continue  # its value stands next to it
        under = [(bottom - box[3], line, box) for line, box in placed
                 if line is not label and -0.3 * height < bottom - box[3] < 2.2 * height and box[0] < right and left < box[2]]
        if under:
            _, line, box = min(under, key=lambda item: item[0])
            pairs.append([(label, (left, bottom, right, top)), (line, box)])
    return pairs


def _below_labels(rows):
    """Pairs of a private label and every value in its column. The columns can be so close that macOS reads the row as one line."""
    def cells(row):
        starts = [0] + [n for n in range(1, len(row)) if row[n][1][0] - row[n - 1][1][2] > NARROW_GAP * (row[n][1][3] - row[n][1][1])]
        return [row[a:b] for a, b in zip(starts, [*starts[1:], len(row)])]
    pairs = []
    for n, header in enumerate(rows):
        for cell in cells(header):
            label = next((cell[a:a + size] for size in (1, 2, 3) for a in range(len(cell) - size + 1)
                          if detect.is_private_label(" ".join(word.text for word, _ in cell[a:a + size]))), None)
            if not label or len(cell) > 4:
                continue  # nothing private, or a sentence
            left, right, bottom, height = cell[0][1][0], cell[-1][1][2], cell[0][1][1], cell[0][1][3] - cell[0][1][1]
            for row in rows[n + 1:n + 300]:
                if bottom - row[0][1][3] > 4 * height or any(len(c) > 6 for c in cells(row)):
                    break  # the table has ended
                bottom = row[0][1][1]
                under = [(word, box) for word, box in row if min(right, box[2]) - max(left, box[0]) > 0.3 * min(right - left, box[2] - box[0])]
                secret = [item for item in under if detect.looks_secret(item[0].text)]
                is_table = len(cells(header)) > 1 and len(cells(row)) > 1
                values = [[item] for item in secret or (under if is_table else [])] + ([under] if under and is_table else [])
                pairs += [[([word for word, _ in part], (0, bottom, 1, bottom + height)) for part in (label, value)] for value in values]
    return pairs


def _corners(spot):
    left, bottom, right, top = spot.box
    c, s = math.cos(spot.angle), math.sin(spot.angle)
    return tuple((x * c - y * s, x * s + y * c) for x, y in ((left, bottom), (right, bottom), (right, top), (left, top)))


def _under(line, boxes):
    """Is this line only what macOS believes to see in a black box?"""
    left, bottom, right, top = _box(line, line[0].angle)
    return any(a - 9 <= left and right <= c + 9 and b - 9 <= bottom and top <= d + 9 for a, b, c, d in (_box(box, line[0].angle) for box in boxes))


def _cells(row):
    """Where a new cell of a table starts, counting the first one."""
    return [0] + [n for n in range(1, len(row)) if row[n][1][0] - row[n - 1][1][2] > WIDE_GAP * (row[n][1][3] - row[n][1][1])]


def _belongs(before, word):
    """Did macOS put a space where there is none, as in "ritika. canary@site.in" or "Tiger # 9921x"?"""
    return bool(re.search(r"[^\w\s,;:)\]\"'?=]$", before) or re.match(r"[@._#$%&*!-]\w|[@#$%&*!]+\Z", word)) and HIDDEN not in (before, word)


def _joined(rows, main=False, form=False, glue=False, between="\n", wrap=False, always_wide=False):
    text, number, right_edge = Text(main), 0, max(row[-1][1][2] for row in rows)
    for n, row in enumerate(rows):
        wide = ": " if always_wide or form and len(_cells(row)) == 2 else "\t"
        last = before = None
        for line, box in row:
            height = max(1, box[3] - box[1])
            for i, word in enumerate(line):
                exact = True
                if i:
                    separator = "" if glue and _belongs(line[i - 1].text, word.text) else " "
                elif last is None:
                    separator = between if n else ""
                    if wrap and n and _goes_on(rows[n - 1], word.text, box, height, right_edge):
                        separator = ""  # a long key that did not fit on one line
                elif always_wide:
                    separator = wide
                else:
                    gap = (box[0] - last) / height
                    exact = gap > -0.5 or HIDDEN in (word.text, before)  # else two pieces of the same long word, read in two tiles
                    separator = "" if not exact or glue and gap < 0.4 and _belongs(before, word.text) else wide if gap > WIDE_GAP else " "
                text.add(separator, word, number, exact)
            last, before = box[2], line[-1].text
            number += always_wide
        number += 1
    return text


def _goes_on(row, word, box, height, right_edge):
    """Does the last word of this row go on in the next line, as in a terminal window?"""
    line, above = row[-1]
    if re.search(r"[=:,;()]", word) or word.isalpha() and (word.islower() or word.istitle() or word.isupper()):
        return False  # an ordinary word, or the start of something new
    same_size = 0.7 < height / max(1, above[3] - above[1]) < 1.4
    return same_size and above[2] > right_edge - 2 * height and len(line[-1].text) >= 8


# ---- Drawing -------------------------------------------------------------------------------

def new_canvas(width, height):
    space = CGColorSpaceCreateWithName(kCGColorSpaceSRGB)
    canvas = CGBitmapContextCreate(None, int(width), int(height), 8, 0, space, kCGImageAlphaPremultipliedLast)
    if canvas is None:
        raise Unreadable("this picture is too big")
    CGContextSetInterpolationQuality(canvas, kCGInterpolationHigh)
    return canvas


def new_picture(width, height):
    return CGBitmapContextCreateImage(new_canvas(width, height))


def _drawn(image, width, height, background=None):
    canvas = new_canvas(width, height)
    if background is not None:
        CGContextSetRGBFillColor(canvas, *background, 1)
        CGContextFillRect(canvas, ((0, 0), (width, height)))
    CGContextDrawImage(canvas, ((0, 0), (int(width), int(height))), image)
    return CGBitmapContextCreateImage(canvas)


def _fill(canvas, spot, colour):
    left, bottom, right, top = spot.box
    room = max(3, 0.18 * (top - bottom)) if spot.kind != "code" else 0
    side = max(3, 0.08 * (top - bottom)) if spot.kind != "code" else 0  # less, because the next word is near
    CGContextSaveGState(canvas)
    CGContextRotateCTM(canvas, spot.angle)
    CGContextSetRGBFillColor(canvas, *colour, 1)
    CGContextFillRect(canvas, ((left - side, bottom - room), (right - left + 2 * side, top - bottom + 2 * room)))
    CGContextRestoreGState(canvas)


def _painted(image, spots):
    width, height = CGImageGetWidth(image), CGImageGetHeight(image)
    canvas = new_canvas(width, height)
    CGContextDrawImage(canvas, ((0, 0), (width, height)), image)
    for spot in spots:
        _fill(canvas, spot, (0, 0, 0))
    return CGBitmapContextCreateImage(canvas)


def _is_see_through(image):
    if CGImageGetAlphaInfo(image) in (kCGImageAlphaNone, kCGImageAlphaNoneSkipFirst, kCGImageAlphaNoneSkipLast):
        return False
    return min(Pixels(image).data[3::4], default=255) < 250


def _fake_part(best, fakes):
    """The fake for one line of a value, or nothing if this kind has no believable fake."""
    lines = fakes.get((best.value, best.kind), "").split("\n") if fakes and best.kind not in NO_FAKE else []
    return lines[best.part] if best.part < len(lines) == best.value.count("\n") + 1 else ""


def _with_fakes(image, spots, fakes):
    """The same boxes, but in the colour of the background and with a fake value in them."""
    width, height = CGImageGetWidth(image), CGImageGetHeight(image)
    canvas = new_canvas(width, height)
    CGContextDrawImage(canvas, ((0, 0), (width, height)), image)
    pixels = Pixels(image)
    for group in _groups(spots):
        best = _best(group)
        text = _fake_part(best, fakes) if best else ""
        if not text:
            for spot in group:
                _fill(canvas, spot, (0, 0, 0))
            continue
        paper, ink = pixels.colours(best)
        for spot in group:
            _fill(canvas, spot, paper)
        write(canvas, best, text, ink)
    return CGBitmapContextCreateImage(canvas)


def _groups(spots):
    """Spots of several readings that show the same value."""
    groups = []
    for spot in spots:
        same = [g for g in groups if any(_overlap(spot, other) for other in g)]
        groups = [g for g in groups if g not in same] + [[spot, *(s for g in same for s in g)]]
    return groups


def _overlap(a, b):
    p, q = a.box, _box([Word("", _corners(b), 0)], a.angle)
    shared = max(0, min(p[2], q[2]) - max(p[0], q[0])) * max(0, min(p[3], q[3]) - max(p[1], q[1]))
    return shared > 0.3 * max(1, min((p[2] - p[0]) * (p[3] - p[1]), (q[2] - q[0]) * (q[3] - q[1])))


def _best(group):
    """The most believable reading of a value: whole, with a correct check digit, and seen most often."""
    widest = max(s.box[2] - s.box[0] for s in group)
    whole = [s for s in group if s.exact and s.box[2] - s.box[0] > 0.85 * widest]
    votes = Counter((s.kind, s.value) for s in whole)
    checks = {"card": detect.luhn_ok, "aadhaar": detect.verhoeff_ok}

    def score(spot):
        check = checks.get(spot.kind)
        return bool(check and check(detect.digits(spot.value))), votes[spot.kind, spot.value], -spot.part
    return max(whole, key=score, default=None)


class Pixels:
    """The colours of a picture."""

    def __init__(self, image):
        self.width, self.height = CGImageGetWidth(image), CGImageGetHeight(image)
        canvas = new_canvas(self.width, self.height)
        CGContextDrawImage(canvas, ((0, 0), (self.width, self.height)), image)
        self.row = CGBitmapContextGetBytesPerRow(canvas)
        self.data = bytes(CGDataProviderCopyData(CGImageGetDataProvider(CGBitmapContextCreateImage(canvas))))

    def is_plain(self, box):
        """Is there only one colour in this area, so nothing to read?"""
        left, bottom, right, top = (int(v) for v in box)
        left, right = max(0, left), min(self.width, right)
        rows = [self.data[y * self.row + 4 * left:y * self.row + 4 * right] for y in range(max(0, self.height - top), min(self.height, self.height - bottom))]
        return right - left > 3 and len(rows) > 3 and all(row == rows[0][:4] * (right - left) for row in rows)

    def at(self, x, y, angle):
        c, s = math.cos(angle), math.sin(angle)
        column, line = int(x * c - y * s), int(self.height - 1 - (x * s + y * c))
        if not (0 <= column < self.width and 0 <= line < self.height):
            return None
        place = line * self.row + 4 * column
        return tuple(self.data[place:place + 3])

    def colours(self, spot):
        """The most common colour around the text, and the colour inside that differs from it most."""
        left, bottom, right, top = spot.box
        height = top - bottom
        across = [left + (right - left) * n / 60 for n in range(61)]
        around = [self.at(x, y, spot.angle) for x in across for y in (bottom - 0.12 * height, top + 0.12 * height)]
        around = [c for c in around if c] or [(255, 255, 255)]
        common = Counter(tuple(v // 16 for v in c) for c in around).most_common(1)[0][0]
        same = [c for c in around if tuple(v // 16 for v in c) == common]
        paper = tuple(sum(c[n] for c in same) / len(same) for n in range(3))
        inside = [self.at(left + (right - left) * n / 200, bottom + height * m / 16, spot.angle) for n in range(201) for m in range(2, 15)]
        inside = sorted((c for c in inside if c), key=lambda c: -sum((a - b) ** 2 for a, b in zip(c, paper)))
        strongest = inside[:max(1, len(inside) // 25)] or [(0, 0, 0)]
        ink = tuple(sum(c[n] for c in strongest) / len(strongest) for n in range(3))
        if sum(abs(a - b) for a, b in zip(ink, paper)) < 60:
            ink = (0, 0, 0) if sum(paper) > 380 else (255, 255, 255)
        return tuple(v / 255 for v in paper), tuple(v / 255 for v in ink)


def write(canvas, spot, text, ink):
    """Text that fills the spot. Without an ink it can be searched and copied, but not seen."""
    left, bottom, right, top = spot.box
    look = {NSFontAttributeName: NSFont.fontWithName_size_("Helvetica", 100),
            NSForegroundColorAttributeName: NSColor.colorWithSRGBRed_green_blue_alpha_(*(ink or (0, 0, 0)), 1)}
    line = NSAttributedString.alloc().initWithString_attributes_(text, look)
    size = line.size()
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(NSGraphicsContext.graphicsContextWithCGContext_flipped_(canvas, False))
    CGContextSaveGState(canvas)
    CGContextRotateCTM(canvas, spot.angle)
    scale = (right - left) / size.width
    CGContextTranslateCTM(canvas, left, (bottom + top) / 2)
    CGContextScaleCTM(canvas, scale, min(scale, 1.3 * (top - bottom) / size.height))
    if ink is None:
        CGContextSetTextDrawingMode(canvas, kCGTextInvisible)
    line.drawAtPoint_((0, -size.height / 2))
    CGContextRestoreGState(canvas)
    NSGraphicsContext.restoreGraphicsState()
