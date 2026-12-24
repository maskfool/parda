"""PDFs. Pages with something private become pictures, and whatever cannot be seen on the pages is left out."""
import re
import struct

import objc
from Foundation import NSData, NSMutableData
from Quartz import (
    CGBitmapContextCreateImage, CGContextDrawImage, CGContextFillRect, CGContextScaleCTM, CGContextSetRGBFillColor,
    CGDataConsumerCreateWithCFData, CGImageGetHeight, CGImageGetWidth, CGImageSourceCreateImageAtIndex,
    CGImageSourceCreateWithData, CGPDFArrayGetCount, CGPDFArrayGetNumber, CGPDFArrayGetStream, CGPDFContextBeginPage,
    CGPDFContextClose, CGPDFContextCreate, CGPDFContextEndPage, CGPDFDictionaryGetArray, CGPDFDictionaryGetDictionary,
    CGPDFDictionaryGetInteger, CGPDFDictionaryGetObject, CGPDFDictionaryGetStream, CGPDFDocumentGetCatalog,
    CGPDFPageGetDictionary, CGPDFStreamCopyData, CGPDFStreamGetDictionary, CGRectApplyAffineTransform, PDFDocument,
    kCGPDFContextMediaBox, kPDFDisplayBoxCropBox, kPDFDisplayBoxMediaBox,
)

from parda.pictures import HIDDEN, Page, Pixels, Unreadable, Word, _box, around, encoded, new_canvas, without_previews, write

MOST_PAGES = 20  # reading a page takes up to a second, so very long PDFs would stall the chat
PAGE_PIXELS = 2200  # the longer side of a page
PLAIN_NOTES = {"Text", "Link", "FreeText", "Line", "Square", "Circle", "Polygon", "PolyLine", "Highlight", "Underline", "Squiggly", "StrikeOut", "Stamp",
               "Ink", "Popup", "Widget"}  # others can hold a file, a sound or a film


class Pdf:
    def __init__(self, data):
        self.pdf = pdf = PDFDocument.alloc().initWithData_(NSData.dataWithBytes_length_(data, len(data)))
        if pdf is None or pdf.isLocked() or not pdf.pageCount():
            raise Unreadable("this PDF is damaged or needs a password")
        if pdf.pageCount() > MOST_PAGES:
            raise Unreadable(f"this PDF has more than {MOST_PAGES} pages")
        self.count, self.pages = pdf.pageCount(), []
        notes = [str(value) for value in (pdf.documentAttributes() or {}).values()]
        self.extras = _has_unseen_parts(pdf.documentRef())
        for n in range(self.count):
            page = pdf.pageAtIndex_(n)
            media, crop = (page.boundsForBox_(box) for box in (kPDFDisplayBoxMediaBox, kPDFDisplayBoxCropBox))
            self.extras |= abs(media.size.width - crop.size.width) + abs(media.size.height - crop.size.height) > 1
            self.extras |= _has_covered_pictures(page)
            self.extras |= any(CGPDFDictionaryGetObject(CGPDFPageGetDictionary(page.pageRef()), key, None)[0] for key in (b"PieceInfo", b"AF"))
            for note in page.annotations() or []:
                self.extras |= str(note.type()) not in PLAIN_NOTES
                notes += [str(value) for value in (note.contents(), note.widgetStringValue(), note.URL(), note.userName()) if value]
        self.unseen_text = "\n".join([*notes, *_outline(pdf.outlineRoot()), _document_notes(pdf.documentRef()), *_loose_texts(data)])
        # What is cut off, attached or left over from an earlier version cannot be seen, but it would be sent.
        older = data.count(b"%%EOF") > (2 if b"/Linearized" in data[:2048] else 1)
        self.must_rewrite = self.extras or older or bool(data.rpartition(b"%%EOF")[2].strip(b"\0\t\r\n "))

    def page(self, number):
        with objc.autorelease_pool():
            page = self.pdf.pageAtIndex_(number)
            box = page.boundsForBox_(kPDFDisplayBoxCropBox).size
            size = (box.height, box.width) if page.rotation() % 180 else (box.width, box.height)
            scale = min(max(PAGE_PIXELS / max(*size, 1), 1.6), 8000 / max(*size, 1))
            canvas = new_canvas(max(1, size[0] * scale), max(1, size[1] * scale))
            CGContextSetRGBFillColor(canvas, 1, 1, 1, 1)
            CGContextFillRect(canvas, ((0, 0), (size[0] * scale + 1, size[1] * scale + 1)))
            CGContextScaleCTM(canvas, scale, scale)
            page.drawWithBox_toContext_(kPDFDisplayBoxCropBox, canvas)
            made = Page(CGBitmapContextCreateImage(canvas), _pdf_lines(page, scale))
            made.size, made.number = size, number
            pixels = Pixels(made.original)
            words = [word for line in made.known_lines for word in line if re.search(r"\w\w", word.text) and word.text != HIDDEN]
            if any(pixels.is_plain(_box([word], 0)) for word in words):
                made.has_hidden_text, made.known_lines = True, []  # so only what can be seen goes into the new file
                made.read()
            return made

    def keep(self, page, fakes):
        with objc.autorelease_pool():
            if page.spots or page.has_hidden_text or self.extras:
                self.pages.append((page.size, encoded(page.finished(fakes), "public.jpeg", 0.5), page.lines_after(fakes)))
            else:
                self.pages.append((page.size, None, page.number))

    def result(self, same_type=True):
        """A new PDF. Pages with something private are pictures now, with their text behind them. Others are drawn again."""
        with objc.autorelease_pool():
            data = NSMutableData.data()
            canvas = CGPDFContextCreate(CGDataConsumerCreateWithCFData(data), ((0, 0), (612, 792)), None)
            for (width, height), picture, lines in self.pages:
                box = NSData.dataWithBytes_length_(struct.pack("4d", 0, 0, width, height), 32)
                CGPDFContextBeginPage(canvas, {kCGPDFContextMediaBox: box})
                if picture is None:
                    self.pdf.pageAtIndex_(lines).drawWithBox_toContext_(kPDFDisplayBoxCropBox, canvas)
                    CGPDFContextEndPage(canvas)
                    continue
                source = CGImageSourceCreateWithData(NSData.dataWithBytes_length_(picture, len(picture)), None)
                image = CGImageSourceCreateImageAtIndex(source, 0, None)
                CGContextDrawImage(canvas, ((0, 0), (width, height)), image)
                CGContextScaleCTM(canvas, width / CGImageGetWidth(image), height / CGImageGetHeight(image))
                for text, spot in lines:
                    write(canvas, spot, text, None)
                CGPDFContextEndPage(canvas)
            CGPDFContextClose(canvas)
        # The same file must come out the same every time, or the provider's cache would miss.
        fixed = re.sub(rb"(/(?:CreationDate|ModDate)\s*\(D:)\d{14}", rb"\g<1>20000101000000", bytes(data))
        return re.sub(rb"/ID\s*\[\s*<[0-9a-f]{32}>\s*<[0-9a-f]{32}>\s*\]", lambda m: re.sub(rb"[0-9a-f]{32}", b"0" * 32, m[0]), fixed), "application/pdf"


def _outline(entry):
    if entry is None:
        return []
    return [str(entry.label() or "")] + [text for n in range(entry.numberOfChildren()) for text in _outline(entry.childAtIndex_(n))]


def _has_unseen_parts(document):
    """Attached files, layers that can be switched off, scripts, or a second copy of a form."""
    catalog = CGPDFDocumentGetCatalog(document)

    def has(inside, *keys):
        found, part = CGPDFDictionaryGetDictionary(catalog, inside, None) if inside else (True, catalog)
        return found and any(CGPDFDictionaryGetObject(part, key, None)[0] for key in keys)
    return bool(has(b"", b"AF", b"OCProperties", b"Collection", b"PieceInfo") or has(b"Names", b"EmbeddedFiles", b"JavaScript") or has(b"AcroForm", b"XFA"))


def _document_notes(document):
    """The author and other notes, which newer programs write into a text of their own."""
    found, stream = CGPDFDictionaryGetStream(CGPDFDocumentGetCatalog(document), b"Metadata", None)
    return without_previews(_stream_data(stream)) if found else ""


def _loose_texts(data):
    """Comments, and texts that no page may be using."""
    data = re.sub(rb"stream\r?\n.*?endstream", b"", data, flags=re.S)
    for text in re.findall(rb"^%[^\r\n]{6,}", data, re.M) + re.findall(rb"\(((?:\\.|[^\\()]){6,})\)", data, re.S):
        yield text.decode("utf-16" if text.startswith((b"\xfe\xff", b"\xff\xfe")) else "latin-1", "replace")


TOKEN = re.compile(rb"\((?:\\.|[^\\()]|\((?:\\.|[^\\()])*\))*\)|<[0-9A-Fa-f\s]*>|\bBI\b.*?\bEI\b|/[^\s/<>\[\](){}%]*|[-+]?(?:\d+\.?\d*|\.\d+)|[A-Za-z][A-Za-z0-9]*\*?", re.S)


def _has_covered_pictures(page):
    """Is a part of a picture cut off or under something else? It cannot be seen then, but the file still holds it."""
    about = CGPDFPageGetDictionary(page.pageRef())
    found, stream = CGPDFDictionaryGetStream(about, b"Contents", None)
    streams = [stream] if found else []
    if not found:
        found, several = CGPDFDictionaryGetArray(about, b"Contents", None)
        streams = [CGPDFArrayGetStream(several, n, None)[1] for n in range(CGPDFArrayGetCount(several))] if found else []
    resources = about
    while resources and not CGPDFDictionaryGetDictionary(resources, b"Resources", None)[0]:  # it can stand further up
        resources = CGPDFDictionaryGetDictionary(resources, b"Parent", None)[1]
    data = b"\n".join(_stream_data(s) for s in streams if s)
    painted = list(_steps(data, resources and CGPDFDictionaryGetDictionary(resources, b"Resources", None)[1], (1, 0, 0, 1, 0, 0), _edges(page.boundsForBox_(kPDFDisplayBoxCropBox))))
    painted += [(False, box, box) for box in (_edges(note.bounds()) for note in page.annotations() or [] if str(note.type()) not in ("Link", "Popup", "Highlight", "Underline"))]
    for n, (is_picture, whole, shown) in enumerate(painted):
        size = _size(whole)
        if is_picture and size > 400 and (_size(shown) < 0.97 * size or any(_size(_shared(shown, over)) > 0.003 * size for _, _, over in painted[n + 1:])):
            return True
    return False


def _steps(data, resources, matrix, clip, depth=0):
    """(is it a picture, its edges, the edges of the part that is shown) for everything that is painted, in this order."""
    stack, path, numbers, cuts, name = [], [], [], False, b""
    for token in TOKEN.findall(data):
        if token[0] in b"+-.0123456789":
            numbers.append(float(token))
            continue
        if token[0] in b"(</":
            name = token[1:]
            continue
        if token == b"q":
            stack.append((matrix, clip))
        elif token == b"Q" and stack:
            matrix, clip = stack.pop()
        elif token == b"cm" and len(numbers) > 5:
            matrix = _combined(numbers[-6:], matrix)
        elif token == b"re" and len(numbers) > 3:
            x, y, w, h = numbers[-4:]
            path += [_moved(matrix, *corner) for corner in ((x, y), (x + w, y), (x, y + h), (x + w, y + h))]
        elif token in (b"m", b"l", b"c", b"v", b"y"):
            path += [_moved(matrix, x, y) for x, y in zip(numbers[::2], numbers[1::2])]
        elif token in (b"W", b"W*"):
            cuts = True
        elif token in (b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*", b"S", b"s", b"n", b"sh"):
            edges = around(path) if path else clip
            if token == b"sh" or path and token not in (b"n", b"S", b"s"):
                yield False, edges, _shared(edges, clip)
            if cuts and path:
                clip = _shared(clip, edges)
            path, cuts = [], False
        elif token == b"Do" and resources and depth < 8:
            yield from _steps_of_object(name, resources, matrix, clip, depth)
        numbers = []


def _steps_of_object(name, resources, matrix, clip, depth):
    name = re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes.fromhex(m[1].decode()), name)
    found, objects = CGPDFDictionaryGetDictionary(resources, b"XObject", None)
    found, stream = CGPDFDictionaryGetStream(objects, name, None) if found else (False, None)
    if not found:
        return
    about = CGPDFStreamGetDictionary(stream)
    if CGPDFDictionaryGetInteger(about, b"Width", None)[0]:  # a picture, else a group of other steps
        edges = around([_moved(matrix, x, y) for x in (0, 1) for y in (0, 1)])
        yield True, edges, _shared(edges, clip)
        return
    lists = {}
    for key in (b"Matrix", b"BBox"):
        found, values = CGPDFDictionaryGetArray(about, key, None)
        lists[key] = [CGPDFArrayGetNumber(values, n, None)[1] for n in range(CGPDFArrayGetCount(values))] if found else []
    if len(lists[b"Matrix"]) == 6:
        matrix = _combined(lists[b"Matrix"], matrix)
    if len(lists[b"BBox"]) == 4:
        left, bottom, right, top = lists[b"BBox"]
        clip = _shared(clip, around([_moved(matrix, x, y) for x in (left, right) for y in (bottom, top)]))
    found, own = CGPDFDictionaryGetDictionary(about, b"Resources", None)
    yield from _steps(_stream_data(stream), own if found else resources, matrix, clip, depth + 1)


def _stream_data(stream):
    data = CGPDFStreamCopyData(stream, None)
    data = data[0] if isinstance(data, tuple) else data
    return bytes(data) if data else b""


def _combined(first, then):
    a, b, c, d, e, f = first
    return (*_moved(then, a, b, 0), *_moved(then, c, d, 0), *_moved(then, e, f))


def _moved(matrix, x, y, shift=1):
    a, b, c, d, e, f = matrix
    return a * x + c * y + e * shift, b * x + d * y + f * shift


def _edges(box):
    return box.origin.x, box.origin.y, box.origin.x + box.size.width, box.origin.y + box.size.height


def _shared(a, b):
    return max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])


def _size(box):
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def _pdf_lines(page, scale):
    """The text that the PDF holds itself, with the place of each word on the picture of the page."""
    text, lines = page.string() or "", []
    turn = page.transformForBox_(kPDFDisplayBoxCropBox)
    for line in re.finditer(r"[^\n]+", text):
        words = []
        for m in re.finditer(r"\S+", line[0]):
            start = len(text[:line.start() + m.start()].encode("utf-16-le")) // 2
            chosen = page.selectionForRange_((start, len(m[0].encode("utf-16-le")) // 2))
            if chosen is None:
                continue
            box = CGRectApplyAffineTransform(chosen.boundsForPage_(page), turn)
            left, bottom = box.origin.x * scale, box.origin.y * scale
            right, top = left + box.size.width * scale, bottom + box.size.height * scale
            words.append(Word(m[0], ((left, bottom), (right, bottom), (right, top), (left, top)), 0))
        if words:
            lines.append(words)
    return lines
