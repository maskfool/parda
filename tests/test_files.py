"""Pictures and PDFs, all made up and drawn here. Because the tests know where they put each value, they look at the
pixels there instead of trusting the text recognition that Parda itself uses."""
import base64
import re
import struct
import zlib

import pytest
import Quartz
from AppKit import (
    NSAffineTransform, NSAttributedString, NSBezierPath, NSBitmapImageRep, NSColor, NSFont, NSFontAttributeName,
    NSForegroundColorAttributeName, NSGraphicsContext,
)
from Foundation import NSData, NSMutableData

from parda import detect, files, pictures
from parda.vault import Vault

AADHAAR, CARD, PAN = "2345 6789 0124", "4539 1488 0343 6467", "ABCPS1234K"
OPENAI = "sk-proj-Zk3Wq9LmT2xVb7RnYc5HdJ8sPf4GaE6u"
MAIL, PASSWORD = "ritika.canary@madeup-mail.in", "Tiger#9921x"
WHITE, BLACK = (1, 1, 1, 1), (0, 0, 0, 1)


def picture(*texts, size=(1000, 600), paper=WHITE, ink=BLACK, turn=0, font="Helvetica", codes=()):
    """A PNG. Each text is (text, left, top, height). codes are (content, left, top, width)."""
    width, height = size
    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, width, height, 8, 4, True, False, "NSDeviceRGBColorSpace", 0, 0)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))
    NSColor.colorWithDeviceRed_green_blue_alpha_(*paper).setFill()
    NSBezierPath.fillRect_(((0, 0), size)) if paper[3] else None
    move = NSAffineTransform.transform()
    move.translateXBy_yBy_(width / 2, height / 2)
    move.rotateByDegrees_(turn)
    move.translateXBy_yBy_(-width / 2, -height / 2)
    move.concat()
    for text, left, top, points in texts:
        line = _line(text, points, font, ink)
        line.drawAtPoint_((left, height - top - line.size().height))
    for content, left, top, side in codes:
        made = Quartz.CIFilter.filterWithName_("CIQRCodeGenerator")
        made.setValue_forKey_(NSData.dataWithBytes_length_(content, len(content)), "inputMessage")
        image = made.outputImage()
        scale = side / image.extent().size.width
        image = image.imageByApplyingTransform_(Quartz.CGAffineTransformMakeScale(scale, scale))
        drawn = Quartz.CIContext.context().createCGImage_fromRect_(image, image.extent())
        Quartz.CGContextDrawImage(NSGraphicsContext.currentContext().CGContext(), ((left, height - top - side), (side, side)), drawn)
    NSGraphicsContext.restoreGraphicsState()
    return bytes(rep.representationUsingType_properties_(4, None))


def _line(text, points, font="Helvetica", ink=BLACK):
    look = {NSFontAttributeName: NSFont.fontWithName_size_(font, points), NSForegroundColorAttributeName: NSColor.colorWithDeviceRed_green_blue_alpha_(*ink)}
    return NSAttributedString.alloc().initWithString_attributes_(text, look)


def width_of(text, points, font="Helvetica"):
    return _line(text, points, font).size().width


def saved_as(data, kind, *more, notes=None):
    """The same picture in another format. more are further pictures in the same file."""
    out = NSMutableData.data()
    target = Quartz.CGImageDestinationCreateWithData(out, kind, 1 + len(more), None)
    for one in (data, *more):
        Quartz.CGImageDestinationAddImage(target, image_of(one), notes)
    assert Quartz.CGImageDestinationFinalize(target)
    return bytes(out)


def image_of(data):
    return Quartz.CGImageSourceCreateImageAtIndex(Quartz.CGImageSourceCreateWithData(data, None), 0, None)


def clean(data, fakes=False, level="personal", vault=None, on=True):
    """What proxy.py does with a file, without the waiting. Returns the new file, or None if it may stay as it is."""
    vault = vault or Vault(bytes(32))
    file = files.open_file(data)

    def find(text):
        return vault.look_at_picture(text, level, on)
    changed = file.must_rewrite or bool(find(file.unseen_text))
    for number in range(file.count):
        page = file.page(number)
        changed |= page.has_hidden_text
        while spots := page.private_spots(find):
            assert len(page.spots) < 300, "it never ends"
            page.hide(spots)
            changed = True
        made = {(value, kind): "" if kind in pictures.NO_FAKE else vault.fake(value, kind) for value, kind in page.values()}
        file.keep(page, made if fakes else None)
    return file.result()[0] if changed else None


def read(data):
    file = files.open_file(data)
    return "\n".join(file.page(n).text for n in range(file.count))


def blackness(data, left, top, width, height):
    """The share of black pixels in this part of the picture."""
    pixels = pictures.Pixels(image_of(data))
    part = b"".join(pixels.data[line * pixels.row + 4 * int(left):line * pixels.row + 4 * int(left + width)] for line in range(int(top), int(top + height)))
    return sum(r + g + b < 24 for r, g, b in zip(part[::4], part[1::4], part[2::4])) / (len(part) // 4)


def is_covered(data, text, left, top, points, font="Helvetica"):
    """Is there a box over the letters? Their upper and lower edge is a little inside the height of the line."""
    return blackness(data, left, top + 0.2 * points, width_of(text, points, font), 0.75 * points) > 0.995


# ---- One value in many looks -------------------------------------------------------------

@pytest.mark.parametrize("label, value, kind", [
    ("", AADHAAR, "aadhaar"), ("VID : ", "9171 2345 6789 0123", "vid"), ("", CARD, "card"), ("Permanent Account Number ", PAN, "pan"),
    ("Passport No. ", "J8369854", "id"), ("Voter ID ", "XKJ1234567", "id"), ("DL No. ", "KA01 20110012345", "id"), ("DOB: ", "14/08/1991", "date"),
    ("Date of Birth ", "14 AUG 1991", "date"), ("Mail: ", MAIL, "email"), ("Call ", "+91 98765 43210", "phone"), ("OPENAI_API_KEY=", OPENAI, "key"),
    ("password: ", PASSWORD, "password"), ("UPI ", "ritika.canary@okaxis", "upi"), ("A/c No. ", "50100234567891", "bank"), ("IFSC ", "HDFC0001234", "ifsc"),
    ("WiFi Password  ", "monsoon-tiger-88", "wifi")])
def test_each_kind(label, value, kind):
    left = 60 + width_of(label, 30)
    data = picture(("Hello there, this line stays", 60, 60, 30), (label + value, 60, 200, 30), ("and this one too", 60, 340, 30))
    out = clean(data)
    assert is_covered(out, value, left, 200, 30)
    text = read(out)
    assert "this line stays" in text and "and this one too" in text
    assert not label.strip() or label.split()[0][:3] in text


@pytest.mark.parametrize("turn", [4, -12, 30, 90, 180, 270])
def test_turned_photo(turn):
    out = clean(picture(("Government of India", 300, 380, 34), (AADHAAR, 330, 480, 44), size=(1000, 1000), turn=turn))
    straight = Quartz.CIImage.imageWithData_(out).imageByApplyingTransform_(Quartz.CGAffineTransformRotate(Quartz.CGAffineTransformMakeTranslation(500, 500), -turn * 3.14159265 / 180))
    back = Quartz.CIContext.context().createCGImage_fromRect_(straight.imageByApplyingTransform_(Quartz.CGAffineTransformIdentity), straight.extent())
    assert back and AADHAAR[:4] not in read(out) and AADHAAR[5:9] not in read(out) and "Government" in read(out)


@pytest.mark.parametrize("turn", [90, 180, 270])
def test_small_text_in_a_turned_picture(turn):
    """macOS misses most of these lines, unless the picture is read level as well."""
    lines = [(f"Hi, my email is {MAIL} thanks", 330, 560, 11), (f"the wifi password is {PASSWORD}", 330, 530, 11), ("see you at 10:30 on Monday", 330, 500, 11)]
    data = picture(*lines, size=(1000, 1000), turn=turn, paper=(.13, .12, .16, 1), ink=(.92, .92, .92, 1))
    page = files.open_file(clean(data)).page(0)
    assert "10:30 on Monday" in page.text and all(word not in "\n".join(t.text for t in page.texts) for word in ("canary", PASSWORD, PASSWORD[:5]))


@pytest.mark.parametrize("paper, ink", [((0, 0, 0, 0), WHITE), ((0, 0, 0, 0), BLACK), ((.1, .1, .12, 1), (.9, .9, .9, 1)), (WHITE, (.75, .75, .75, 1)),
                                        ((.95, .8, .2, 1), (.8, .1, .1, 1)), ((.1, .1, .1, 1), (.25, .25, .25, 1))])
def test_colours(paper, ink):
    """White text on a see-through picture can only be seen on a dark background."""
    out = clean(picture((f"password: {PASSWORD}", 60, 100, 40), paper=paper, ink=ink))
    assert is_covered(out, PASSWORD, 60 + width_of("password: ", 40), 100, 40)


@pytest.mark.parametrize("size, points", [((2880, 1800), 14), ((2880, 1800), 22), ((5000, 3000), 16), ((400, 60), 13), ((6000, 200), 20), ((300, 3000), 14)])
def test_small_text_in_pictures_of_any_size(size, points):
    """macOS alone finds nothing in the first and third of these."""
    left, top = size[0] - width_of(MAIL, points) - 20, size[1] - 2.5 * points
    out = clean(picture((MAIL, left, top, points), ("Settings", 10, 5, points), size=size))
    assert is_covered(out, MAIL, left, top, points)


@pytest.mark.parametrize("orientation", range(1, 9))
def test_phone_photo_with_a_note_how_to_turn_it(orientation):
    upright = Quartz.CIImage.imageWithData_(picture(("Aadhaar", 100, 100, 40), (AADHAAR, 100, 300, 44)))
    back = {6: 8, 8: 6}.get(orientation, orientation)
    turned = upright.imageByApplyingOrientation_(back)
    raw = NSMutableData.data()
    target = Quartz.CGImageDestinationCreateWithData(raw, "public.jpeg", 1, None)
    Quartz.CGImageDestinationAddImage(target, Quartz.CIContext.context().createCGImage_fromRect_(turned, turned.extent()), {Quartz.kCGImagePropertyOrientation: orientation})
    Quartz.CGImageDestinationFinalize(target)
    out = clean(bytes(raw))
    assert is_covered(out, AADHAAR, 100, 300, 44)
    assert "Aadhaar" in read(out)


# ---- How values are laid out --------------------------------------------------------------

def test_key_that_goes_on_in_the_next_lines():
    key = OPENAI + "Qx8Lm3Tz6Vw1Yb9Nc4Kd7Jf2Hg5Rs0PaEuWi"
    pieces = [("export OPENAI_KEY=" + key)[i:i + 40] for i in range(0, 90, 40)]
    out = clean(picture(*[(piece, 20, 30 + 40 * n, 24) for n, piece in enumerate(pieces)], ("DEBUG=true", 20, 170, 24), size=(620, 260), font="Menlo"))
    for n, piece in enumerate(pieces):
        hidden = piece.removeprefix("export OPENAI_KEY=")
        assert is_covered(out, hidden, 20 + width_of(piece[:-len(hidden)], 24, "Menlo"), 30 + 40 * n, 24, "Menlo"), piece
    assert "DEBUG=true" in read(out)


def test_private_key_over_many_lines():
    lines = ["-----BEGIN RSA PRIVATE KEY-----", *(base64.b64encode(bytes((n * 37 + i * 11) % 256 for i in range(36))).decode() for n in range(6)), "-----END RSA PRIVATE KEY-----"]
    out = clean(picture(*[(line, 30, 30 + 40 * n, 22) for n, line in enumerate(lines)], ("$ whoami", 30, 380, 22), font="Menlo"))
    assert all(is_covered(out, line, 30, 30 + 40 * n, 22, "Menlo") for n, line in enumerate(lines) if 0 < n < 7)
    assert "whoami" in read(out)


@pytest.mark.parametrize("step", [30, 44, 60])
def test_form_with_a_box_for_each_digit(step):
    digits = AADHAAR.replace(" ", "")
    try:
        out = clean(picture(("Aadhaar Number", 40, 30, 26), *[(d, 50 + n * step, 120, 32) for n, d in enumerate(digits)]))
    except pictures.Unreadable as reason:
        assert str(reason) == pictures.UNREADABLE_CARD  # then Parda asks
        return
    assert all(is_covered(out, d, 50 + n * step, 120, 32) for n, d in enumerate(digits))


def test_label_above_and_far_left_of_its_value():
    out = clean(picture(("Password", 60, 60, 26), (PASSWORD, 60, 100, 26), ("Passport No.", 60, 300, 26), ("J8369854", 700, 300, 26)))
    assert is_covered(out, PASSWORD, 60, 100, 26) and is_covered(out, "J8369854", 700, 300, 26)
    assert "Password" in read(out) and "Passport" in read(out)


def test_table_with_a_password_column():
    rows = [("name", "password", "city"), ("arun", "Kite!2299q", "Pune"), ("meera", "Lotus$7713w", "Kochi")]
    out = clean(picture(*[(cell, 60 + 300 * x, 60 + 70 * y, 26) for y, row in enumerate(rows) for x, cell in enumerate(row)]))
    assert is_covered(out, "Kite!2299q", 360, 130, 26) and is_covered(out, "Lotus$7713w", 360, 200, 26)
    assert all(word in read(out) for word in ("name", "password", "city", "Pune", "Kochi", "meera"))


def test_whole_passport_page():
    lines = ["P<INDSAMPLE<<TESTPERSON<<<<<<<<<<<<<<<<<<<<<", "J8369854<4IND9108142F2908131<<<<<<<<<<<<<<04"]
    out = clean(picture(("REPUBLIC OF INDIA", 300, 30, 30), ("Passport No.", 640, 90, 20), ("J8369854", 640, 120, 28), ("Date of Birth", 300, 200, 20),
                        ("14/08/1991", 300, 230, 28), ("Date of Expiry", 640, 200, 20), ("13/08/2029", 640, 230, 28), *[(line, 40, 460 + 50 * n, 30) for n, line in enumerate(lines)],
                        size=(1000, 620), font="Courier New"))
    for text, left, top, points in (("J8369854", 640, 120, 28), ("14/08/1991", 300, 230, 28), ("13/08/2029", 640, 230, 28), (lines[0], 40, 460, 30), (lines[1], 40, 510, 30)):
        assert is_covered(out, text, left, top, points, "Courier New"), text


# ---- QR codes ------------------------------------------------------------------------------

@pytest.mark.parametrize("content, hidden", [
    (b"upi://pay?pa=ritika.canary@okaxis&pn=Ritika", True), (b"WIFI:T:WPA;S:Home;P:Tiger#9921x;;", True), (b"otpauth://totp/Site:me?secret=JBSWY3DPEHPK3PXP", True),
    (b"2@Ab3xK9/qLm+Zt7,Vw1Yb9Nc4Kd7==", True), (b"7" * 1500, True), (bytes(range(130, 250)), True), (b"BEGIN:VCARD\nTEL:+919876543210\nEND:VCARD", True),
    (b"https://site.in/login?token=Zk3Wq9LmT2xVb7RnYc5HdJ8s", True), (b"https://www.python.org/downloads", False)])
def test_qr_codes(content, hidden):
    data = picture(("Scan this", 60, 40, 30), codes=[(content, 400, 150, 300)])
    out = clean(data)
    assert (out is not None) == hidden
    if hidden:
        assert blackness(out, 412, 162, 276, 276) == 1 and "Scan this" in read(out)


def test_small_qr_code_in_a_big_screenshot():
    out = clean(picture(("Pay here", 60, 40, 30), size=(3000, 2000), codes=[(b"upi://pay?pa=ritika.canary@okaxis", 2700, 1700, 150)]))
    assert blackness(out, 2706, 1706, 138, 138) == 1


# ---- What cannot be seen in the picture -------------------------------------------------------

def test_place_and_notes_are_removed():
    plain = picture(("Our garden", 60, 60, 40))
    assert clean(saved_as(plain, "public.jpeg")) is None
    place = {Quartz.kCGImagePropertyGPSDictionary: {Quartz.kCGImagePropertyGPSLatitude: 12.97, Quartz.kCGImagePropertyGPSLongitude: 77.59}}
    note = {Quartz.kCGImagePropertyTIFFDictionary: {Quartz.kCGImagePropertyTIFFImageDescription: f"mail {MAIL}"}}
    for notes in (place, note):
        data = saved_as(plain, "public.jpeg", notes=notes)
        out = clean(data)
        about = pictures.CGImageSourceCopyPropertiesAtIndex(pictures.CGImageSourceCreateWithData(out, None), 0, None)
        assert "GPS" not in str(about) and MAIL.encode() not in out and "garden" in read(out)


def test_text_part_of_a_png():
    plain = picture(("Our garden", 60, 60, 40))
    body = b"tEXtComment\0" + f"api key {OPENAI}".encode()
    data = plain[:33] + struct.pack(">I", len(body) - 4) + body + struct.pack(">I", zlib.crc32(body)) + plain[33:]
    assert OPENAI.encode() not in clean(data)


@pytest.mark.parametrize("line, secret", [
    ("DB_PASSWORD-Duffr$7174a", "Duffr$7174a"), ("wifi password - Tiger#99", "Tiger#99"), ("STRIPE_KEY—ab12cd34ef", "ab12cd34ef"),
    ("my email is ritika.canaryemadeup-mail.in thanks", "ritika.canaryemadeup-mail.in"), ("ritika©gmail.com", "ritika©gmail.com"),
    ("ritikaegmail.com", "ritikaegmail.com"), ("UPI: ritika91(@okaxis", "ritika91(@okaxis"), ("UPI ID ritika91@akaxis", "ritika91@akaxis"),
    ("UPI: ritikag|du@okaxis", "ritikag|du@okaxis"), ("mail ritika.g|du@madeup-mail.in now", "ritika.g|du@madeup-mail.in"),
    ("Open https://mail.gmail.com", None), ("UPI payment failed", None), ("UPI: accepted here", None), ("Email us today", None),
    ("the wifi password 1s Tiger#99", "Tiger#99"), ("the wifi password i8 Tiger#99", "Tiger#99"), ("the password 15 minutes later", None),
    ("password-protected", None), ("the key-value store", None), ("API_KEY-rotation", None)])
def test_a_misread_equals_sign(line, secret):
    found = {(line[f.start:f.end], f.kind) for f in detect.find_in_picture(line)}
    assert {value for value, _ in found if value not in (secret or "")[1:]} == ({secret} if secret else set())
    vault = Vault(bytes(32))
    assert all(vault.restore(vault.fake(value, kind)) == value != vault.fake(value, kind) for value, kind in found)


@pytest.mark.parametrize("kind", ["public.png", "public.jpeg", "com.compuserve.gif", "public.tiff", "public.heic", "com.microsoft.bmp"])
def test_a_picture_without_its_end_is_never_sent_as_it_is(kind):
    """macOS shows it empty, but another program could still see the upper part of it."""
    data = saved_as(picture((MAIL, 60, 60, 40), ("plan", 60, 200, 40)), kind)
    for part in (0.3, 0.6, 0.9, 0.99):
        cut = data[:int(len(data) * part)]
        try:
            assert files.open_file(cut).must_rewrite and MAIL not in read(clean(cut))
        except files.Unreadable:
            pass


@pytest.mark.parametrize("kind", ["com.compuserve.gif", "public.tiff"])
def test_only_the_first_of_several_pictures_is_sent(kind):
    first, second = picture(("Hello", 60, 60, 40)), picture((MAIL, 60, 60, 40))
    out = clean(saved_as(first, kind, second))
    assert pictures.CGImageSourceGetCount(pictures.CGImageSourceCreateWithData(out, None)) == 1 and "Hello" in read(out)


@pytest.mark.parametrize("kind", ["public.png", "public.jpeg"])
def test_old_picture_that_was_left_in_the_file_after_cropping(kind):
    """As the markup tools of Windows 11 and of some phones did."""
    cropped, old = saved_as(picture(("weekly plan", 60, 60, 40)), kind), saved_as(picture((MAIL, 60, 60, 40)), kind)
    assert clean(cropped) is None
    out = clean(cropped + old[len(old) // 3:])
    assert out and len(out) < len(cropped) + 3000 and old[-200:-100] not in out


def test_notes_that_macos_does_not_show():
    def with_part(data, kind, content):
        return data[:33] + struct.pack(">I", len(content)) + kind + content + struct.pack(">I", zlib.crc32(kind + content)) + data[33:]
    png, note = picture(("weekly plan", 60, 60, 40)), f"password=Tiger#9921x mail {MAIL}".encode()
    for kind, content in ((b"tEXt", b"Workflow\0" + note), (b"zTXt", b"Workflow\0\0" + zlib.compress(note)), (b"iTXt", b"Workflow\0\1\0en\0x\0" + zlib.compress(note)), (b"prVt", note)):
        out = clean(with_part(png, kind, content))
        assert out and note not in out and content not in out and "weekly plan" in read(out)
    assert clean(with_part(png, b"tEXt", b"Software\0screenshot tool")) is None
    jpeg = saved_as(png, "public.jpeg")
    for marker in (b"\xff\xfe", b"\xff\xed"):
        out = clean(jpeg[:2] + marker + struct.pack(">H", len(note) + 2) + note + jpeg[2:])
        assert out and note not in out


def test_small_preview_inside_a_photo_is_not_sent():
    notes = {Quartz.kCGImageDestinationEmbedThumbnail: True}
    data = saved_as(picture(("Aadhaar", 60, 60, 40), (AADHAAR, 60, 200, 60)), "public.jpeg", notes=notes)
    out = clean(data)
    assert data.count(b"\xff\xd8\xff") == 2 and out.count(b"\xff\xd8\xff") == 1


# ---- Formats and broken files ------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["public.png", "public.jpeg", "com.compuserve.gif", "public.tiff", "public.heic", "com.microsoft.bmp"])
def test_formats(kind):
    data = saved_as(picture((MAIL, 60, 60, 40)), kind)
    file = files.open_file(data)
    out = clean(data)
    assert is_covered(out, MAIL, 60, 60, 40)
    assert out[:3] == b"\xff\xd8\xff" if file.is_photo else out[:4] == b"\x89PNG"


@pytest.mark.parametrize("data", [b"", b"hello", bytes(range(256)) * 20, b"<svg xmlns='http://www.w3.org/2000/svg'><text>x</text></svg>", b"%PDF-1.7 broken", b"\x89PNG\r\n\x1a\n" + bytes(50)])
def test_broken_files_are_refused(data):
    with pytest.raises(pictures.Unreadable):
        clean(data)


def test_picture_that_was_cut_off():
    """Programs still show the upper half, so that half must be clean."""
    data = saved_as(picture((MAIL, 60, 20, 40)), "public.jpeg")
    assert is_covered(clean(data[:-600]), MAIL, 60, 20, 40)


def test_gigantic_picture_is_refused():
    def part(name, body):
        return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))
    bomb = b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", 60000, 60000, 8, 0, 0, 0, 0)) + part(b"IDAT", zlib.compress(bytes(1000))) + part(b"IEND", b"")
    with pytest.raises(pictures.Unreadable):
        clean(bomb)


@pytest.mark.parametrize("size", [(1, 1), (2, 40), (11, 11), (3000, 3), (30, 30)])
def test_tiny_pictures_are_fine(size):
    assert clean(picture(size=size)) is None


# ---- Pictures that should stay as they are, and those Parda cannot judge ---------------------------

@pytest.mark.parametrize("lines", [
    ["def total(items):", "    return sum(i.price for i in items)", "# version 3.11.4, port 5432, 2024-11-02"],
    ["Revenue   2022 2023 2024 2025", "Sales  4,250  5,310  6,120  7,455", "Growth 12.5% 24.9% 15.3% 21.8%"],
    ["Password must have at least 8 characters", "Forgot password?", "Sign in   Cancel"],
    ["commit 9f8c1d2e4b5a69788796a5b4c3d2e1f0a9b8c7d6", "Merge branch 'main'", "11 files changed, 240 insertions"],
    ["How to apply for Aadhaar", "1. Visit an enrolment centre near you, any day of the week", "2. Take a proof of your address with you",
     " ".join(["The centre will give you a slip and you can come back for the card later."] * 1), "3. " + "Wait for a message that says your card is ready to be printed by the office"]])
def test_ordinary_screenshots_are_not_changed(lines):
    try:
        assert clean(picture(*[(line, 40, 40 + 60 * n, 22) for n, line in enumerate(lines)], size=(1100, 420))) is None
    except pictures.Unreadable:
        assert "Aadhaar" in lines[0]


def test_card_with_an_unreadable_number_is_not_sent():
    with pytest.raises(pictures.Unreadable, match="ID card"):
        clean(picture(("Government of India", 300, 30, 34), ("Test Person", 300, 150, 30)))
    assert clean(picture(("Government of India", 300, 30, 34), ("XXXX XXXX 0124", 300, 150, 40))) is None  # it hides the number itself


# ---- Fakes in place of boxes ----------------------------------------------------------------------

@pytest.mark.parametrize("label, value", [("Aadhaar ", AADHAAR), ("PAN ", PAN), ("Mail ", MAIL), ("Card ", CARD), ("Phone ", "+91 98765 43210"), ("DOB ", "14/08/1991"), ("Passport No. ", "J8369854")])
def test_fake_can_be_read_and_turned_back(label, value):
    vault = Vault(bytes(32))
    out = clean(picture((label + value, 60, 200, 40), paper=(.9, .95, 1, 1), ink=(.1, .1, .4, 1)), fakes=True, vault=vault)
    fake, text = vault.fake(value, ""), read(out)
    assert fake != value and value not in text and re.sub(r"\s", "", fake) in re.sub(r"\s", "", text)
    assert vault.restore(fake) == value


def test_fake_on_a_turned_photo_and_boxes_where_no_fake_makes_sense():
    vault = Vault(bytes(32))
    out = clean(picture(("Aadhaar", 330, 380, 40), (AADHAAR, 330, 480, 44), size=(1000, 1000), turn=20, codes=[(b"7" * 1000, 600, 600, 200)]), fakes=True, vault=vault)
    assert vault.fake(AADHAAR, "aadhaar") in read(out)
    assert not pictures._codes(image_of(out))


def test_lines_close_to_each_other_on_a_turned_photo_get_their_own_fakes():
    keys = [f"AIza{letter * 3}Kq82mVx71LpZt40RsWc95HdNf36GbY" for letter in "BDF"]
    vault = Vault(bytes(32))
    seen = read(clean(picture(*[(f"KEY_{n}={key}", 60, 200 + 34 * n, 24) for n, key in enumerate(keys)], turn=-7), fakes=True, vault=vault))
    assert len(re.findall(r"KEY_.{28}", seen)) == 3 and not any(key[8:20] in seen for key in keys)


def test_the_same_picture_always_comes_out_the_same():
    """Otherwise every turn of a chat would miss the provider's cache."""
    data = picture((f"Mail {MAIL} and {AADHAAR}", 60, 200, 30))
    assert clean(data) == clean(data) and clean(data, fakes=True) == clean(data, fakes=True)


# ---- Settings -----------------------------------------------------------------------------------------

def test_levels_lists_and_switch():
    data = picture((f"Mail {MAIL}", 60, 100, 30), (f"password: {PASSWORD}", 60, 200, 30), ("Project Bluefin plan", 60, 300, 30))
    text = read(clean(data, level="secrets"))
    assert MAIL in text and PASSWORD not in text
    vault = Vault(bytes(32))
    vault.never.append(MAIL)
    vault.always.append("bluefin")
    text = read(clean(data, vault=vault))
    assert MAIL in text and "Project" in text and "luefin" not in text
    fresh = Vault(bytes(32))
    assert clean(data, vault=fresh, on=False) is None
    fresh.mask(f"mail {MAIL}")  # hidden earlier, so it stays hidden
    text = read(clean(data, vault=fresh, on=False))
    assert MAIL not in text and PASSWORD in text


def test_spaces_that_macos_puts_into_a_value():
    def text(*lines):
        words, x = [], 0
        for part in lines:
            words.append(pictures.Word(part, ((x, 0), (x + 10 * len(part), 0), (x + 10 * len(part), 20), (x, 20)), 0))
            x += 10 * len(part) + 3
        return pictures._texts([words])
    vault = Vault(bytes(32))
    for words, hidden in ((["mail", "ritika.", "canary@madeup-mail.in", "now"], 2), (["mail", "ritika.canary@madeup-", "mail.in", "now"], 2),
                          (["password:", "Tiger#", "9921x", "now"], 2), (["key", "sk-proj-Zk3Wq9LmT2xVb7RnYc5H", "dJ8sPf4GaE6u", "now"], 2)):
        spots = [s for t in text(*words) for f in vault.look_at_picture(t.text) for s in t.spots(*f)]
        start = 10 * len(words[0]) + 3
        assert min(s.box[0] for s in spots) == start and max(s.box[2] for s in spots) >= start + 10 * sum(map(len, words[1:1 + hidden])), words


def test_letters_that_are_easily_mistaken():
    assert pictures._plain("А/c") == "A/c" and pictures._plain("५०१") == "501" and pictures._plain("Привет") == "Привет"
    for wrong, kind in (("ABCPS1Z34K", "pan"), ("2345 67B9 O124", "aadhaar"), ("AlzaSyD3x9Lm2Qw8Rt5Yp1Zk7Vb4Nc6Hf0JgEaU", "api key")):
        assert [f.kind for f in detect.find_in_picture(f"value {wrong} end")][:1] == [kind], wrong
