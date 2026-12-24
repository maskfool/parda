"""PDFs with made-up private data in every place where a PDF can hold some."""
import re

import pytest
import Quartz
from AppKit import NSGraphicsContext
from Foundation import NSMakeRect, NSMutableData

from parda import detect, files, pdf as pdfs, pictures
from parda.vault import Vault
from tests.test_files import AADHAAR, MAIL, PAN, _line, blackness, clean, picture, read, saved_as

NOTHING = [("Weekly plan", 60, 60, 20), ("Ship the parser on Monday", 60, 100, 12)]


def opened(data):
    return Quartz.PDFDocument.alloc().initWithData_(data)


def pdf(*pages, size=(612, 792), about=None):
    """Each page is a list of (text, left, top, points), or a picture that fills it."""
    out = NSMutableData.data()
    canvas = Quartz.CGPDFContextCreate(Quartz.CGDataConsumerCreateWithCFData(out), ((0, 0), size), about)
    for page in pages:
        Quartz.CGPDFContextBeginPage(canvas, None)
        if isinstance(page, bytes):
            source = Quartz.CGImageSourceCreateWithData(page, None)
            Quartz.CGContextDrawImage(canvas, ((0, 0), size), Quartz.CGImageSourceCreateImageAtIndex(source, 0, None))
        else:
            NSGraphicsContext.saveGraphicsState()
            NSGraphicsContext.setCurrentContext_(NSGraphicsContext.graphicsContextWithCGContext_flipped_(canvas, False))
            for text, left, top, points, *ink in page:
                _line(text, points, ink=ink[0] if ink else (0, 0, 0, 1)).drawAtPoint_((left, size[1] - top - points * 1.2))
            NSGraphicsContext.restoreGraphicsState()
        Quartz.CGPDFContextEndPage(canvas)
    Quartz.CGPDFContextClose(canvas)
    return bytes(out)


def by_hand(content=b"BT /F 14 Tf 60 700 Td (Weekly plan) Tj ET", catalog=b"", page=b"", more=(), trailer=b""):
    """A PDF written object by object. more are the objects from number 6 on."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R " + catalog + b" >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F 5 0 R >> >> /Contents 4 0 R " + page + b" >>",
               stream(content), b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>", *more]
    out, places = b"%PDF-1.7\n", []
    for number, body in enumerate(objects, 1):
        places.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table = b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(b"%010d 00000 n \n" % place for place in places)
    return out + table + b"trailer\n<< /Size %d /Root 1 0 R %s >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, trailer, len(out))


def stream(data, about=b""):
    return b"<< /Length %d %s >>\nstream\n%s\nendstream" % (len(data), about, data)


def text_of(data):
    """All that the PDF says: what can be copied from it, and what can be seen on it."""
    file = files.open_file(data)
    return opened(data).string() + "\n" + "\n".join(t.text for n in range(file.count) for t in file.page(n).texts)


def is_clean(data, *values):
    said = re.sub(r"\s", "", text_of(data))
    return data and not any(re.sub(r"\s", "", v) in said or v.encode() in data for v in values)


# ---- What can be seen ----

@pytest.mark.parametrize("fakes", [False, True])
def test_text_pdf(fakes):
    vault = Vault(bytes(32))
    data = pdf([("Invoice", 60, 60, 20), (f"Mail {MAIL}", 60, 110, 12), (f"PAN {PAN}", 60, 130, 12), ("Total 4,500.00", 60, 150, 12)], NOTHING)
    out = clean(data, fakes, vault=vault)
    assert is_clean(out, MAIL, PAN) and opened(out).pageCount() == 2
    copied = opened(out).string()
    assert all(part in copied for part in ("Invoice", "Total 4,500.00", "Ship the parser on Monday"))
    assert (vault.fake(PAN, "pan") in copied) == fakes == ("[hidden]" not in copied)
    assert clean(data, fakes, vault=vault) == out
    assert clean(out, fakes, vault=vault) is None  # clean now, and its own fakes are known


def test_ordinary_pdfs_are_not_changed():
    assert clean(pdf(NOTHING, NOTHING)) is None and clean(by_hand()) is None
    assert clean(pdf(picture(("a scanned page about nothing", 60, 60, 30)))) is None
    assert clean(pdf([])) is None


@pytest.mark.parametrize("points, ink", [(2, (0, 0, 0, 1)), (12, (1, 1, 1, 1)), (12, (.97, .97, .97, 1)), (12, (0, 0, 0, 0))])
def test_text_that_people_do_not_see(points, ink):
    assert is_clean(clean(pdf([*NOTHING, (f"mail {MAIL}", 60, 300, points, ink)])), MAIL)


def test_text_behind_a_picture_and_invisible_text():
    assert is_clean(clean(by_hand(b"BT /F 12 Tf 60 700 Td (mail %s) Tj ET 0 0 612 792 re f" % MAIL.encode())), MAIL)
    assert is_clean(clean(by_hand(b"BT 3 Tr /F 12 Tf 60 700 Td (mail %s) Tj ET" % MAIL.encode())), MAIL)


def test_letters_placed_one_by_one_and_a_value_over_two_lines():
    letters = b"".join(b"BT /F 12 Tf %d 700 Td (%c) Tj ET " % (60 + 8 * n, c) for n, c in enumerate(MAIL.encode()))
    assert is_clean(clean(by_hand(letters)), MAIL)
    key = "sk-ant-api03-" + "Zk3Wq9LmT2xVb7RnYc5HdJ8sPf4GaE6u" * 2
    assert is_clean(clean(pdf([(f"key {key[:40]}", 60, 100, 12), (key[40:], 60, 116, 12)])), key[:40], key[40:])


def test_letters_that_can_be_seen_but_not_copied():
    """The font says that every letter is an A, as some programs do against copying."""
    table = stream(b"/CIDInit /ProcSet findresource begin begincmap 1 begincodespacerange <00> <FF> endcodespacerange "
                   b"1 beginbfchar <20> <0020> endbfchar 94 beginbfchar " + b"".join(b"<%02X> <0041> " % n for n in range(33, 127)) + b"endbfchar endcmap end")
    font = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /ToUnicode 6 0 R >>"
    data = by_hand(b"BT /F 16 Tf 60 700 Td (mail %s) Tj ET" % MAIL.encode(), more=[table]).replace(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>", font)
    assert MAIL not in (opened(data).string() or "")
    assert is_clean(clean(data), MAIL)


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_turned_page(turn):
    document = opened(pdf([("Weekly plan", 60, 60, 20), (f"mail {MAIL} thanks", 60, 300, 14)]))
    document.pageAtIndex_(0).setRotation_(turn)
    out = clean(bytes(document.dataRepresentation()))
    size = opened(out).pageAtIndex_(0).boundsForBox_(0).size
    assert is_clean(out, MAIL) and "Weekly plan" in opened(out).string() and (size.width > size.height) == bool(turn % 180)


def test_scanned_card():
    card = picture(("Government of India", 60, 40, 40), ("DOB: 14/08/1991", 60, 200, 30), (AADHAAR, 60, 400, 50))
    out = clean(pdf(card, size=(500, 300)))
    assert is_clean(out, AADHAAR, "14/08/1991") and "Government of India" in opened(out).string()


def test_wrong_text_behind_a_scan():
    """The recognised text says nothing private, but the picture does. And the other way round."""
    scan = saved_as(picture((f"mail {MAIL}", 60, 60, 40)), "public.jpeg")
    image = stream(scan, b"/Type /XObject /Subtype /Image /Width 1000 /Height 600 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode")
    for behind in (b"nothing here", MAIL.encode()):
        content = b"q 500 0 0 300 50 400 cm /I Do Q BT 3 Tr /F 12 Tf 60 700 Td (mail %s) Tj ET" % behind
        data = by_hand(content, more=[image]).replace(b"/Resources <<", b"/Resources << /XObject << /I 6 0 R >>")
        assert is_clean(clean(data), MAIL)


@pytest.mark.parametrize("size", [(20, 20), (100, 3000), (14400, 14400), (842, 595)])
def test_page_sizes(size):
    text = (f"mail {MAIL}", 5, 5, max(6, size[0] / 60)) if min(size) > 50 else ("a", 2, 2, 8)
    out = clean(pdf([text], size=size))
    assert out is None if min(size) <= 50 else is_clean(out, MAIL)


# ---- What cannot be seen ----

def test_notes_about_the_document():
    assert is_clean(clean(pdf(NOTHING, about={"kCGPDFContextAuthor": MAIL})), MAIL)
    assert is_clean(clean(pdf(NOTHING, about={"kCGPDFContextTitle": f"Aadhaar {AADHAAR}"})), AADHAAR)
    xmp = stream(f"<x:xmpmeta><dc:creator>{MAIL}</dc:creator></x:xmpmeta>".encode(), b"/Type /Metadata /Subtype /XML")
    assert is_clean(clean(by_hand(catalog=b"/Metadata 6 0 R", more=[xmp])), MAIL)


@pytest.mark.parametrize("note", [
    b"/Subtype /Text /Contents (ask %s)", b"/Subtype /FreeText /Contents (ask %s) /DA (/F 12 Tf)", b"/Subtype /Highlight /T (%s)",
    b"/Subtype /Link /A << /S /URI /URI (mailto:%s) >>", b"/Subtype /Widget /FT /Tx /T (mail) /V (%s) /DA (/F 12 Tf)"])
def test_notes_on_a_page(note):
    out = clean(by_hand(page=b"/Annots [6 0 R]", catalog=b"/AcroForm << /Fields [6 0 R] >>" if b"Widget" in note else b"",
                        more=[b"<< /Type /Annot /Rect [60 600 400 630] " + note % MAIL.encode() + b" >>"]))
    assert is_clean(out, MAIL) and not opened(out).pageAtIndex_(0).annotations()


@pytest.mark.parametrize("catalog", [
    b"/Names << /EmbeddedFiles << /Names [(a.txt) 6 0 R] >> >>", b"/AF [6 0 R]", b"/AcroForm << /Fields [] /XFA 7 0 R >>",
    b"/Names << /JavaScript << /Names [(a) << /S /JavaScript /JS 7 0 R >>] >> >>", b"/OCProperties << /OCGs [6 0 R] /D << >> >>", b"/PieceInfo << /X 7 0 R >>"])
def test_attached_files_scripts_and_layers_are_not_sent(catalog):
    hidden = b"password=Tiger#9921x"
    out = clean(by_hand(catalog=catalog, more=[b"<< /Type /Filespec /F (a.txt) /EF << /F 7 0 R >> >>", stream(hidden)]))
    assert out and hidden not in out and "Weekly plan" in opened(out).string()


def test_attached_file_on_a_page():
    note = b"<< /Type /Annot /Subtype /FileAttachment /Rect [60 600 90 630] /FS << /Type /Filespec /F (a.txt) /EF << /F 7 0 R >> >> >>"
    out = clean(by_hand(page=b"/Annots [6 0 R]", more=[note, stream(b"password=Tiger#9921x")]))
    assert out and b"Tiger" not in out


def test_older_version_that_is_still_in_the_file():
    """Programs often save by writing the changed page after the old one."""
    old = by_hand(b"BT /F 14 Tf 60 700 Td (mail %s) Tj ET" % MAIL.encode())
    place = len(old)
    changed = b"4 0 obj\n" + stream(b"BT /F 14 Tf 60 700 Td (Weekly plan) Tj ET") + b"\nendobj\n"
    start = int(re.search(rb"startxref\n(\d+)", old)[1])
    new = old + changed + b"xref\n4 1\n%010d 00000 n \ntrailer\n<< /Size 6 /Root 1 0 R /Prev %d >>\nstartxref\n%d\n%%%%EOF\n" % (place, start, place + len(changed))
    assert "Weekly plan" in opened(new).string() and MAIL.encode() in new
    assert is_clean(clean(new), MAIL)


def test_part_that_was_cut_off():
    document = opened(pdf([*NOTHING, (f"mail {MAIL}", 60, 700, 14)]))
    document.pageAtIndex_(0).setBounds_forBox_(NSMakeRect(0, 300, 612, 492), Quartz.kPDFDisplayBoxCropBox)
    out = clean(bytes(document.dataRepresentation()))
    assert is_clean(out, MAIL) and "Weekly plan" in opened(out).string()


def with_picture(content, **more):
    """A page with a picture that says nothing private where it can be seen."""
    scan = saved_as(picture(("weekly plan", 60, 60, 40), (f"mail {MAIL}", 60, 450, 40)), "public.jpeg")
    image = stream(scan, b"/Type /XObject /Subtype /Image /Width 1000 /Height 600 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode")
    return by_hand(content, more=[image], **more).replace(b"/Resources <<", b"/Resources << /XObject << /I 6 0 R >>"), scan


@pytest.mark.parametrize("content", [
    b"q 60 500 500 150 re W n 500 0 0 300 60 350 cm /I Do Q", b"q 500 0 0 300 60 350 cm /I Do Q 0 0 0 rg 60 350 500 100 re f",
    b"q 1 0 0 1 60 500 cm 0 0 m 500 0 l 500 150 l 0 150 l h W* n q 500 0 0 300 0 -150 cm /I Do Q Q", b"q 500 0 0 300 60 -110 cm /I Do Q"],
    ids=["cropped", "black box on top", "cropped by a shape", "over the edge of the page"])
def test_hidden_part_of_a_picture_is_not_sent(content):
    data, scan = with_picture(content)
    out = clean(data)
    assert out and scan not in out and "weekly plan" in text_of(out) and is_clean(out, MAIL)


def test_picture_under_a_note_that_covers_it():
    data, scan = with_picture(b"q 500 0 0 300 60 350 cm /I Do Q", page=b"/Annots [<< /Type /Annot /Subtype /Square /Rect [60 350 560 450] /IC [0 0 0] /C [0 0 0] >>]")
    assert files.open_file(data).must_rewrite


@pytest.mark.parametrize("content", [b"q 500 0 0 300 60 350 cm /I Do Q", b"0.9 g 0 0 612 792 re f q 60 350 500 300 re W n 500 0 0 300 60 350 cm /I Do Q 60 100 300 40 re f"])
def test_ordinary_picture_in_a_pdf(content):
    data, _ = with_picture(content)
    assert not files.open_file(data).must_rewrite and is_clean(clean(data), MAIL)


@pytest.mark.parametrize("data", [
    pdf(NOTHING) + MAIL.encode(), by_hand().replace(b"%PDF-1.7\n", b"%PDF-1.7\n% made by " + MAIL.encode() + b"\n"),
    by_hand(more=[b"<< /Old (" + MAIL.encode() + b") >>"]), by_hand(more=[b"<< /Old (" + ("\ufeff" + MAIL).encode("utf-16-be") + b") >>"])])
def test_what_no_page_shows(data):
    out = clean(data)
    assert out and MAIL.encode() not in out and MAIL.encode("utf-16-be") not in out and "Weekly plan" in opened(out).string()


@pytest.mark.parametrize("hide", [b"0 g 55 690 200 30 re f", b"", b"1 g 55 690 200 30 re f"])
def test_text_that_somebody_covered(hide):
    """A black bar over a text does not remove it. Nothing here looks private to the rules, but somebody wanted it hidden."""
    ink = b"0 g" if hide else b"1 g"  # without a bar: white on white
    text = b"BT /F 14 Tf 60 740 Td (Weekly plan) Tj ET " + ink + b" BT /F 14 Tf 60 700 Td (the merger is on Monday) Tj ET " + hide
    out = clean(by_hand(text))
    assert out and "merger" not in text_of(out) and "Weekly plan" in text_of(out)


@pytest.mark.parametrize("scanned", [False, True])
@pytest.mark.parametrize("columns", [
    [["db password", "Tiger#9921x", "Moon@221bz"], ["Status", "open", "paid"]],  # so close that macOS reads each row as one line
    [["Status", "paid", "open"], ["Department", "Sales", "Sales"], ["Password", "Tiger#9921x", "Moon@221bz"]]])
def test_columns_that_stand_close_together(columns, scanned):
    size, left, words = 14, 50, []
    for column in columns:
        words += [(word, left, 60 + 28 * row, size) for row, word in enumerate(column)]
        left += max(map(len, column)) * size * 0.62 + 14
    data = pdf(words)
    if scanned:
        data = picture(*[(word, 2 * x, 2 * y, 2 * size) for word, x, y, size in words], size=(1000, 500))
    text = text_of(clean(data)) if not scanned else read(clean(data))
    assert "Tiger" not in text and "Moon" not in text and "open" in text and "paid" in text


def test_table_of_contents():
    outline = [b"<< /Type /Outlines /First 7 0 R /Last 7 0 R /Count 1 >>", b"<< /Title (ask %s) /Parent 6 0 R /Dest [3 0 R /Fit] >>" % MAIL.encode()]
    assert is_clean(clean(by_hand(catalog=b"/Outlines 6 0 R", more=outline)), MAIL)


# ---- What must be refused ----

def test_locked_broken_and_long_pdfs_are_refused():
    locked = opened(pdf([(MAIL, 60, 60, 20)])).dataRepresentationWithOptions_({"kCGPDFContextUserPassword": "x", "kCGPDFContextOwnerPassword": "y"})
    long = pdf(*[NOTHING] * (pdfs.MOST_PAGES + 1))
    for data in (bytes(locked), long, b"%PDF-1.7\nnothing", pdf(NOTHING)[:300]):
        with pytest.raises(pictures.Unreadable):
            clean(data)
    only_no_printing = opened(pdf([(f"mail {MAIL}", 60, 60, 20)])).dataRepresentationWithOptions_({"kCGPDFContextOwnerPassword": "y", "kCGPDFContextAllowsPrinting": False})
    assert is_clean(clean(bytes(only_no_printing)), MAIL)


def test_card_in_a_pdf_that_cannot_be_read():
    with pytest.raises(pictures.Unreadable, match="ID card"):
        clean(pdf(picture(("Government of India", 60, 40, 40), ("AADHAAR", 60, 100, 40), ("2### 5### ####", 60, 400, 50))))


def test_names_of_hidden_kinds():
    kinds = {kind for level in detect.LEVELS.values() for kind in level}
    assert "date of birth" in kinds and pictures.NO_FAKE & {"code", "machine line"}


def test_box_lies_on_the_value():
    out = clean(pdf([(f"PAN {PAN}", 60, 60, 20)]))
    page = files.open_file(out).page(0)
    scale = 2200 / 792
    drawn = pictures.encoded(page.image, "public.png")
    left = 60 + _line("PAN ", 20).size().width
    assert blackness(drawn, left * scale, 65 * scale, _line(PAN, 20).size().width * scale, 13 * scale) > 0.98
