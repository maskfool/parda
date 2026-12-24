"""Word, Excel and PowerPoint files with made-up private data in every place where they can hold some."""
import asyncio
import io
import re
import struct
import zipfile
from html import unescape

import pytest
from docx import Document
from docx.shared import Inches
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.worksheet.table import Table
from pptx import Presentation

from parda import files
from parda.pictures import Unreadable
from parda.proxy import Parda
from parda.vault import Vault
from tests.test_files import AADHAAR, CARD, MAIL, OPENAI, PAN, PASSWORD, picture, read
from tests.test_pdfs import pdf

PRIVATE = [MAIL, PAN, AADHAAR, CARD, OPENAI, PASSWORD, "98123 45670"]


def saved(document):
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def clean(data, parda=None):
    """The same way as in the proxy, pictures inside included."""
    cleaned, _ = asyncio.run((parda or Parda(Vault(bytes(32)))).clean_file(data))
    return cleaned[0]


def parts(data):
    with zipfile.ZipFile(io.BytesIO(data)) as packed:
        return {name: packed.read(name) for name in packed.namelist()}


def with_parts(data, **new):
    """The same file with some parts changed. Names are written with __ for / and _dot_ for a dot."""
    out = io.BytesIO()
    changed = {name.replace("__", "/").replace("_dot_", "."): content for name, content in new.items()}
    with zipfile.ZipFile(out, "w") as packed:
        for name, content in {**parts(data), **changed}.items():
            packed.writestr(name, content)
    return out.getvalue()


def leaks(data, *values):
    """Private values anywhere in the file, also when formatting cuts them into pieces."""
    raw = b"\n".join(parts(data).values()).decode("utf-8", "replace")
    flat = [re.sub(r"[\s\u00a0\u2011-]", "", text) for text in (unescape(raw), unescape(re.sub(r"<[^>]*>", "", raw)))]
    return [v for v in values or PRIVATE if any(re.sub(r"[\s-]", "", v) in text for text in flat)]


def word(*lines):
    document = Document()
    for line in lines:
        document.add_paragraph(line)
    return document


# ---- Word ----

def test_word_file():
    vault = Vault(bytes(32))
    document = word("Weekly plan", f"Mail {MAIL} or call +91 98123 45670.", f"key {OPENAI}")
    table = document.add_table(4, 2)
    for row, cells in enumerate([("PAN", PAN), ("Password", PASSWORD), ("City", "Pune"), ("Card", CARD)]):
        table.cell(row, 0).text, table.cell(row, 1).text = cells
    document.sections[0].header.paragraphs[0].text = f"Aadhaar {AADHAAR}"
    document.sections[0].footer.paragraphs[0].text = MAIL
    out = clean(saved(document), Parda(vault))
    assert leaks(saved(document)) == PRIVATE and leaks(out) == []
    new = Document(io.BytesIO(out))
    assert new.paragraphs[0].text == "Weekly plan" and vault.restore(new.paragraphs[1].text) == document.paragraphs[1].text
    assert [vault.restore(row.cells[1].text) for row in new.tables[0].rows] == [PAN, PASSWORD, "Pune", CARD] and new.tables[0].cell(2, 1).text == "Pune"
    assert clean(saved(document), Parda(vault)) == clean(saved(document), Parda(vault)) and leaks(clean(out, Parda(vault))) == []


def test_value_cut_into_pieces_by_formatting():
    document = word()
    paragraph = document.add_paragraph("write to ")
    for n, piece in enumerate(re.findall("...?", MAIL)):
        paragraph.add_run(piece).bold = bool(n % 2)
    paragraph.add_run(" today")
    new = Document(io.BytesIO(clean(saved(document)))).paragraphs[-1]
    assert MAIL not in new.text and new.text.startswith("write to ") and new.text.endswith(" today") and "@" in new.text


@pytest.mark.parametrize("body", [
    "<w:del w:id='1' w:author='x'><w:r><w:delText>mail {}</w:delText></w:r></w:del>",
    "<w:r><w:rPr><w:vanish/></w:rPr><w:t>mail {}</w:t></w:r>",
    "<w:r><w:instrText> HYPERLINK \"mailto:{}\" </w:instrText></w:r>",
    "<w:sdt><w:sdtPr><w:alias w:val='mail {}'/></w:sdtPr><w:sdtContent><w:r><w:t>x</w:t></w:r></w:sdtContent></w:sdt>",
    "<w:r><w:t><![CDATA[mail {}]]></w:t></w:r>", "<!-- mail {} --><w:r><w:t>x</w:t></w:r>",
    "<w:r><w:t>mail ritika.canary&#64;madeup-mail.in</w:t></w:r>", "<w:r><w:t>mail ritika.ca\u00adnary@made\u200bup-mail.in</w:t></w:r>"])
def test_places_in_a_word_file(body):
    data = saved(word("plan"))
    xml = parts(data)["word/document.xml"].decode().replace("</w:body>", "<w:p>" + body.replace("{}", MAIL) + "</w:p></w:body>")
    out = clean(with_parts(data, word__document_dot_xml=xml.encode()))
    assert leaks(out, MAIL, "ritika.canary") == [] and Document(io.BytesIO(out)).paragraphs


def test_number_with_unusual_spaces_and_hyphens():
    document = word("card 4539\u00a01488\u00a00343\u00a06467 now", "card 4539\u20111488\u20110343\u20116467 now", "call +91\u00a098123\u200945670")
    assert leaks(clean(saved(document)), CARD, "98123 45670") == []


def test_links_notes_and_names_of_authors():
    document = word("plan")
    document.part.relate_to(f"mailto:{MAIL}", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink", is_external=True)
    properties = document.core_properties
    properties.author, properties.last_modified_by, properties.comments, properties.keywords = "Ritika Vaidyanathan", "Arun Mehta", f"ask {MAIL}", f"PAN {PAN}"
    document.add_comment(document.paragraphs[0].runs, text=f"password is {PASSWORD}", author="Ritika Vaidyanathan", initials="RV")
    out = clean(saved(document))
    assert leaks(out, MAIL, PAN, PASSWORD, "Vaidyanathan", "Mehta") == [] and Document(io.BytesIO(out)).core_properties.author == "Author 1"


def test_other_data_that_travels_with_a_word_file():
    data = with_parts(saved(word("plan")), customXml__item1_dot_xml=f"<data><password>{PASSWORD}</password><m a='{MAIL}'/></data>".encode(),
                      docProps__custom_dot_xml=f'<Properties><property name="ApiKey"><vt:lpwstr xmlns:vt="x">{OPENAI}</vt:lpwstr></property></Properties>'.encode(),
                      word__media__logo_dot_svg=f"<svg><text>mail {MAIL}</text></svg>".encode(),
                      word__old_dot_xml=f'<?xml version="1.0" encoding="UTF-16"?><a>mail {MAIL}</a>'.encode("utf-16"))
    out = clean(data)
    assert leaks(out) == [] and "\x00" not in parts(out)["word/old.xml"].decode()


def test_people_who_wrote_comments():
    person = '<personList><person displayName="Ritika Vaidyanathan" id="{1}" userId="S::ritika.v@madeup.in::1" providerId="AD"/></personList>'
    people = '<w15:people xmlns:w15="x"><w15:person w15:author="Arun Mehta"><w15:presenceInfo w15:providerId="AD" w15:userId="S::arun@madeup.in::2"/></w15:person></w15:people>'
    authors = '<p:cmAuthorLst xmlns:p="x"><p:cmAuthor id="0" name="Meera Iyer" initials="MI"/></p:cmAuthorLst>'
    data = with_parts(saved(word("plan")), xl__persons__person_dot_xml=person.encode(), word__people_dot_xml=people.encode(), ppt__commentAuthors_dot_xml=authors.encode())
    assert leaks(clean(data), "Vaidyanathan", "ritika.v", "Mehta", "arun@", "Iyer") == []


# ---- Excel ----

def test_excel_file():
    vault, book = Vault(bytes(32)), Workbook()
    sheet = book.active
    rows = [["name", "password", "aadhaar", "DOB", "phone", "amount", "city"], ["arun", "Kite!2299q", 234567890124, "14/08/1991", 9812345670, 4500.5, "Pune"],
            ["meera", "sunshine", AADHAAR, 33464, "+91 98123 45670", 981234, "Kochi"]]
    for row in rows:
        sheet.append(row)
    out = clean(saved(book), Parda(vault))
    new = [[cell.value for cell in row] for row in load_workbook(io.BytesIO(out)).active.iter_rows()]
    assert new[0] == rows[0] and [r[0] for r in new] == ["name", "arun", "meera"] and [r[5:] for r in new] == [r[5:] for r in rows]
    for a, b in zip(rows[1:], new[1:]):
        assert all(x != y for x, y in zip(a[1:5], b[1:5])) and [type(x) for x in a] == [type(y) for y in b]
    assert leaks(out, "Kite!2299q", "sunshine", AADHAAR, "9812345670", "33464") == [] and vault.restore(str(new[1][2])) == "234567890124"


def test_places_in_an_excel_file():
    book = Workbook()
    sheet = book.active
    sheet["B2"], sheet["B3"], sheet["D9"] = "Password", PASSWORD, f'=CONCATENATE("{MAIL}", B2)'
    sheet["F2"], sheet["G2"], sheet["H2"], sheet["I2"] = "Name", "Ritika", "Password", "Lotus$7713w"
    sheet["B2"].comment = Comment(f"PAN {PAN}", "Ritika Vaidyanathan")
    sheet.oddHeader.center.text, sheet.oddFooter.left.text = MAIL, f"Aadhaar {AADHAAR}"
    hidden = book.create_sheet(f"call 9812345670")
    hidden.sheet_state, hidden["A1"], hidden["A2"], hidden["B1"], hidden["B2"] = "hidden", "mail", MAIL, "card", CARD
    hidden.add_table(Table(displayName="T", ref="A1:B2"))
    out = clean(saved(book))
    assert leaks(out, *PRIVATE, "9812345670", "Lotus$7713w", "Vaidyanathan") == []
    new = load_workbook(io.BytesIO(out))
    assert new.worksheets[1].sheet_state == "hidden" and new.active["B2"].value == "Password" and new.active["G2"].value == "Ritika"


def test_numbers_as_excel_itself_writes_them_and_shared_texts():
    sheet = ('<worksheet><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c></row>'
             '<row r="2"><c r="A2"><v>2.34567890124E11</v></c><c r="B2" t="s"><v>3</v></c><c r="C2"><v>0.1</v></c></row>'
             '<row r="3"><c r="A3" t="str"><f>A2</f><v>2345 6789 0124</v></c><c r="B3" t="s"><v>3</v></c><c r="C3"><v>1.5E-3</v></c></row></sheetData></worksheet>')
    texts = "<sst><si><t>Aadhaar</t></si><si><r><t>Pass</t></r><r><t>word</t></r></si><si><t>x</t></si><si><r><t>Tig</t></r><r><t>er#9921x</t></r></si></sst>"
    data = with_parts(saved(Workbook()), xl__worksheets__sheet1_dot_xml=sheet.encode(), xl__sharedStrings_dot_xml=texts.encode())
    vault = Vault(bytes(32))
    out = clean(data, Parda(vault))
    new = parts(out)["xl/worksheets/sheet1.xml"].decode()
    assert leaks(out, PASSWORD, AADHAAR, "2.34567890124E11") == [] and "<v>0.1</v>" in new and "1.5E-3" in new and "<v>3</v>" in new
    assert vault.restore(re.search(r'"A2"><v>(\d+)<', new)[1]) == "234567890124"


def test_connections_and_other_attributes():
    data = with_parts(saved(Workbook()), xl__connections_dot_xml=b'<connections><connection name="db" connection="Server=x;User=admin;Password=Tiger#9921x;"/></connections>',
                      xl__pivotCache__pivotCacheRecords1_dot_xml=f'<r><r><s v="{MAIL}"/><n v="9812345670"/></r></r>'.encode(),
                      xl__workbook_dot_xml=parts(saved(Workbook()))["xl/workbook.xml"].replace(b"<sheets>", b'<x:absPath url="/Users/ritikavaidya/Desktop/" xmlns:x="x"/><sheets>'))
    assert leaks(clean(data), PASSWORD, MAIL, "9812345670", "ritikavaidya") == []


def test_big_sheet_is_fast_enough():
    book = Workbook(write_only=True)
    sheet = book.create_sheet()
    sheet.append(["id", "item", "price", "city", "stock"])
    for n in range(20_000):
        sheet.append([n, f"part {n}", n * 1.5, "Pune", n % 7])
    sheet.append([1, f"mail {MAIL}", 2, "Pune", 3])
    assert leaks(clean(saved(book)), MAIL) == []


# ---- PowerPoint, and files in files ----

def test_powerpoint_file():
    show = Presentation()
    slide = show.slides.add_slide(show.slide_layouts[5])
    slide.shapes.title.text = f"Key {OPENAI}"
    slide.notes_slide.notes_text_frame.text = f"call +91 98123 45670, mail {MAIL}"
    table = slide.shapes.add_table(2, 2, 0, 0, Inches(4), Inches(1)).table
    for row, cells in enumerate([("PAN", PAN), ("Password", PASSWORD)]):
        table.cell(row, 0).text, table.cell(row, 1).text = cells
    slide.shapes.title._element.nvSpPr.cNvPr.set("descr", f"Aadhaar {AADHAAR}")
    out = clean(saved(show))
    assert leaks(out) == [] and Presentation(io.BytesIO(out)).slides[0].shapes.title.text.startswith("Key sk-proj-")
    assert len(parts(out)["docProps/thumbnail.jpeg"]) < 2000


@pytest.mark.parametrize("fakes", [False, True])
def test_picture_in_a_word_file(fakes):
    parda = Parda(Vault(bytes(32)))
    parda.use_fakes_in_files(fakes)
    document, card = word("my card"), picture(("Government of India", 60, 40, 40), (AADHAAR, 60, 400, 50))
    document.add_picture(io.BytesIO(card), width=Inches(4))
    plain = picture(("weekly plan", 60, 60, 40))
    document.add_picture(io.BytesIO(plain), width=Inches(4))
    media = [data for name, data in parts(clean(saved(document), parda)).items() if name.startswith("word/media/")]
    assert len(media) == 2 and plain in media and card not in media and all(m.startswith(b"\x89PNG") for m in media)
    text = read(next(m for m in media if m != plain))
    assert AADHAAR not in text and "Government of India" in text and (parda.vault.fake(AADHAAR, "aadhaar") in text) == fakes


def test_documents_in_a_document():
    book = Workbook()
    book.active["A1"] = f"mail {MAIL}"
    data = with_parts(saved(word("plan")), word__embeddings__a_dot_xlsx=saved(book), word__embeddings__b_dot_pdf=pdf([(f"PAN {PAN}", 60, 60, 20)]))
    out = parts(clean(data))
    assert leaks(out["word/embeddings/a.xlsx"], MAIL) == [] and out["word/embeddings/b.pdf"].startswith(b"%PDF") and PAN not in read(out["word/embeddings/b.pdf"])


# ---- What must be refused, and what stays ----

def test_files_that_cannot_be_checked():
    good = saved(word("plan"))
    twice = io.BytesIO(good)
    with pytest.warns(UserWarning), zipfile.ZipFile(twice, "a") as packed:
        packed.writestr("word/document.xml", MAIL)
    plain_zip = io.BytesIO()
    with zipfile.ZipFile(plain_zip, "w") as packed:
        packed.writestr("notes.txt", MAIL)
    locked = bytearray(good)
    for m in re.finditer(rb"PK\x01\x02|PK\x03\x04", good):
        locked[m.start() + (8 if good[m.start() + 2] == 1 else 6)] |= 1
    bad = {"macros": with_parts(good, word__vbaProject_dot_bin=b"x"), "object": with_parts(good, word__embeddings__oleObject1_dot_bin=b"x"),
           "drawing": with_parts(good, word__media__a_dot_emf=b"x"), "film": with_parts(good, word__media__a_dot_mp4=b"x"),
           "signed": with_parts(good, _xmlsignatures__a_dot_xml=b"<a/>"), "entity": with_parts(good, word__a_dot_xml=b"<!DOCTYPE a [<!ENTITY x 'y'>]><a>&x;</a>"),
           "two of the same": twice.getvalue(), "no office file": plain_zip.getvalue(), "cut off": good[:len(good) // 2], "password": bytes(locked),
           "old": b"\xd0\xcf\x11\xe0" + bytes(600), "picture in it": with_parts(good, word__media__a_dot_png=b"\x89PNG broken"),
           "changed": good.replace(b"<w:", b"<x:")[:-30] + struct.pack("<30x"), "alphabet": with_parts(good, word__a_dot_xml='<?xml version="1.0" encoding="utf-7"?><a/>'.encode())}
    for name, data in bad.items():
        with pytest.raises(Unreadable):
            clean(data)
            print(name)


def test_file_that_unpacks_to_something_gigantic():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as packed:
        packed.writestr("[Content_Types].xml", "<a/>")
        packed.writestr("word/document.xml", b" " * 210_000_000)
    with pytest.raises(Unreadable, match="too big"):
        clean(out.getvalue())


def test_nothing_else_changes():
    document = word("Weekly plan & more <notes>", "Total 4,500.00 on 12 May 2026", "https://github.com/maskfool/parda", "ZIP 560001, version 1.2.3")
    document.core_properties.author = ""
    before, after = parts(saved(document)), parts(clean(saved(document)))
    assert before.keys() == after.keys()
    assert [name for name in before if before[name].replace(b"\xef\xbb\xbf", b"") != after[name] and "thumbnail" not in name] == []


def test_levels_and_switch():
    parda = Parda(Vault(bytes(32)))
    data = saved(word(f"mail {MAIL}", f"key {OPENAI}"))
    parda.set_level(True, "secrets")
    assert leaks(clean(data, parda)) == [MAIL]
    parda.set_level(False, "personal")
    assert leaks(clean(data, parda)) == [MAIL]  # what was hidden before stays hidden
    parda.set_level(True, "personal")
    parda.never_hide(MAIL)
    assert leaks(clean(data, parda)) == [MAIL]
    parda.always_hide("Project Falcon")
    assert leaks(clean(saved(word("about Project Falcon")), parda), "Falcon") == []


def test_opening_other_files():
    assert type(files.open_file(saved(word("x")))).__name__ == "Office"
