"""Build an in-memory Word companion from the same printable data as a MAP PDF."""
from collections import defaultdict
from io import BytesIO
from pathlib import Path
from xml.dom.minidom import parseString
from xml.sax.saxutils import quoteattr
from zipfile import ZIP_DEFLATED, ZipFile

from certification_map_pdf import EMPTY_MESSAGE
from tech_map_pdf import NOTICES, _font_path


ASSETS = Path(__file__).with_name("map_word_assets")
MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
INK, GREEN, MUTED = "#203D44", "#287D78", "#586E73"
SCALE = 4
ICON_KEYS = (
    "scratch", "python", "unity", "html_css", "javascript", "machine_learning",
    "deep_learning", "generative_ai", "scratch_entry", "scratch_bronze", "scratch_silver",
    "scratch_gold", "python_3", "pken_3",
)
NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}
XMLNS = " ".join(f'xmlns:{prefix}="{url}"' for prefix, url in NS.items())


def _wrapped(value, font, width):
    lines, line = [], ""
    for character in value:
        if character == "\n" or (line and font.getlength(line + character) > width * SCALE):
            lines.append(line)
            line = ""
        if character != "\n":
            line += character
    return [*lines, line]


def _card_lines(item):
    """Use the already projected status and date fields, including legacy Web components."""
    if item.get("component_lines"):
        return [], list(item["component_lines"])
    badges = []
    if item["display_status"]:
        status = item["display_status"]
        badges.append((status, item.get("is_stamp", status == "完了")))
    if item.get("stamp_status"):
        badges.append((item["stamp_status"], True))
    dates = []
    if item["milestone_event_date"]:
        dates.append(item.get("date_label", "経験日") + "：" + item["milestone_event_date"])
    if item.get("completion_event_date"):
        dates.append("完了日：" + item["completion_event_date"])
    return badges, dates


def _card_image(item, kind, icons, fonts):
    from PIL import Image, ImageDraw

    name = item["technology_display_name"]
    description = item.get("description", "")
    name_size = 12 if len(name) > 8 else 15
    name_lines = _wrapped(name, fonts[name_size], 145)
    descriptions = _wrapped(description, fonts[8.5], 145)
    badges, details = _card_lines(item)
    details = [line for value in details for line in _wrapped(value, fonts[8], 145)]
    description_top = 62 + (name_size + 3) * len(name_lines) + 3
    divider_y = description_top + len(descriptions) * 12 + 4
    height = max(113, divider_y + len(details) * 11 + 14)
    image = Image.new("RGB", (174 * SCALE, (height + 4) * SCALE), "white")
    draw = ImageDraw.Draw(image)

    def box(x, y, x2, y2):
        return tuple(int(value * SCALE) for value in (x, y, x2, y2))

    def centered_lines(lines, x, y, size, advance, color):
        for i, line in enumerate(lines):
            draw.text((x * SCALE, (y + i * advance) * SCALE), line, font=fonts[size], fill=color, anchor="lt")

    draw.rounded_rectangle(box(0.6, 0.6, 169, height), radius=10 * SCALE,
                           fill="white", outline="#CEDBD9", width=3)
    icon = item.get("icon_key")
    if kind == "certification":
        icon = {"pken_2": "pken_3"}.get(item["technology_id"], item["technology_id"])
    icon = {"html": "html_css", "css": "html_css"}.get(icon, icon)
    if icon in ICON_KEYS:
        start = ICON_KEYS.index(icon) * 208
        image.paste(icons.crop((start, 0, start + 208, 208)), (6 * SCALE, 7 * SCALE))
    else:
        draw.ellipse(box(8, 9, 56, 57), fill="#ECF5F2")
        for coords in [(32, 18, 32, 48), (17, 33, 47, 33), (23, 24, 41, 42), (23, 42, 41, 24)]:
            draw.line(box(*coords), fill=GREEN, width=2 * SCALE)
        draw.ellipse(box(28, 29, 36, 37), fill="#ECF5F2", outline=GREEN, width=SCALE)
    for index, (label, stamp) in enumerate(badges):
        top = 14 + index * 23
        bg, fg = ("#E5F2EF", GREEN) if stamp else ("#EAF0F8", "#486A91")
        draw.rounded_rectangle(box(65, top, 161, top + 20), radius=10 * SCALE, fill=bg)
        centered_lines([label], 73, top + 6, 8.5, 11, fg)
    centered_lines(name_lines, 12, 62, name_size, name_size + 3, INK)
    centered_lines(descriptions, 12, description_top, 8.5, 12, MUTED)
    draw.line(box(12, divider_y, 157, divider_y), fill="#ECF5F2", width=3)
    centered_lines(details, 12, divider_y + 5, 8, 11, MUTED)
    buffer = BytesIO()
    image.save(buffer, "PNG", optimize=True)
    alt = "　".join([item.get("category", ""), name, *[label for label, _ in badges], description, *details])
    return buffer.getvalue(), image.height // SCALE, alt


def _paragraph(body, *, heading=False):
    doc = body.ownerDocument
    paragraph = doc.createElementNS(NS["w"], "w:p")
    body.insertBefore(paragraph, body.getElementsByTagName("w:sectPr")[0])
    props = doc.createElementNS(NS["w"], "w:pPr")
    paragraph.appendChild(props)
    if heading:
        props.appendChild(doc.createElementNS(NS["w"], "w:keepNext"))
    widow = doc.createElementNS(NS["w"], "w:widowControl")
    widow.setAttribute("w:val", "0")
    props.appendChild(widow)
    spacing = doc.createElementNS(NS["w"], "w:spacing")
    spacing.setAttribute("w:before", "180" if heading else "0")
    spacing.setAttribute("w:after", "60" if heading else "0")
    props.appendChild(spacing)
    return paragraph


def _text(paragraph, value, size=10, color=GREEN):
    doc = paragraph.ownerDocument
    fragment = parseString(f'<w:r xmlns:w="{NS["w"]}"><w:rPr><w:rFonts w:ascii="Arial" '
        f'w:hAnsi="Arial" w:eastAsia="Arial Unicode MS"/><w:color w:val="{color[1:]}"/>'
        f'<w:sz w:val="{size * 2}"/></w:rPr><w:t/></w:r>').documentElement
    fragment.getElementsByTagName("w:t")[0].appendChild(fragment.ownerDocument.createTextNode(value))
    paragraph.appendChild(doc.importNode(fragment, deep=True))


def _image(paragraph, number, height, alt):
    width, height = 174 * 12700, height * 12700
    image = parseString(f'''<w:r {XMLNS}><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">
        <wp:extent cx="{width}" cy="{height}"/><wp:docPr id="{number}" name="MAP card {number}" descr={quoteattr(alt)}/>
        <wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect="1"/></wp:cNvGraphicFramePr>
        <a:graphic><a:graphicData uri="{NS["pic"]}"><pic:pic>
        <pic:nvPicPr><pic:cNvPr id="{number}" name="MAP card {number}"/><pic:cNvPicPr/></pic:nvPicPr>
        <pic:blipFill><a:blip r:embed="rIdMapCard{number}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>
        <pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{width}" cy="{height}"/></a:xfrm>
        <a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>
        </pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>''').documentElement
    paragraph.appendChild(paragraph.ownerDocument.importNode(image, deep=True))


def generate_word(kind, document):
    """This function never reads records, writes an output file, or stores a student."""
    from PIL import Image, ImageFont

    if kind not in ("tech", "certification"):
        raise ValueError("MAPの種類を確認してください。")
    groups = defaultdict(list)
    for item in sorted(document["items"], key=lambda row: row["display_order"]):
        groups[item.get("category") or "学びの記録"].append(item)
    output = BytesIO()
    with ZipFile(ASSETS / f"{kind}.docx") as template, ZipFile(output, "w", ZIP_DEFLATED) as target:
        xml = parseString(template.read("word/document.xml"))
        body = xml.getElementsByTagName("w:body")[0]
        replacements = {"LUMAI_STUDENT_NAME": document["student_display_name"],
                        "LUMAI_UPDATED_ON": document["created_on"]}
        for text in body.getElementsByTagName("w:t"):
            if text.firstChild and text.firstChild.nodeValue in replacements:
                text.firstChild.nodeValue = replacements.pop(text.firstChild.nodeValue)
        if replacements:
            raise ValueError("Wordのひな形を確認してください。")
        relationships = parseString(template.read("word/_rels/document.xml.rels"))
        number = 0
        if groups:
            font_path = str(_font_path(None))
            fonts = {size: ImageFont.truetype(font_path, int(size * SCALE)) for size in (8, 8.5, 12, 15)}
            with Image.open(ASSETS / "icons.png") as icons:
                for category, items in groups.items():
                    _text(_paragraph(body, heading=True), category)
                    cards = _paragraph(body)
                    for index, item in enumerate(items):
                        if index:
                            _text(cards, "\u200b", size=1)
                        number += 1
                        data, height, alt = _card_image(item, kind, icons, fonts)
                        target.writestr(f"word/media/card{number}.png", data)
                        _image(cards, number, height, alt)
                        rel = relationships.createElementNS(relationships.documentElement.namespaceURI, "Relationship")
                        rel.setAttribute("Id", f"rIdMapCard{number}")
                        rel.setAttribute("Target", f"media/card{number}.png")
                        rel.setAttribute("Type", NS["r"] + "/image")
                        relationships.documentElement.appendChild(rel)
        else:
            for p in list(body.getElementsByTagName("w:p"))[5:7]:
                body.removeChild(p)
            _text(_paragraph(body, heading=True), EMPTY_MESSAGE, size=12)
        footer = parseString(template.read("word/footer1.xml"))
        paragraphs = list(footer.getElementsByTagName("w:p"))[:-1]
        notices = document.get("notices", NOTICES if kind == "tech" else ())
        if notices:
            if len(notices) != len(paragraphs):
                raise ValueError("Wordの案内行を確認してください。")
            for paragraph, notice in zip(paragraphs, notices):
                paragraph.getElementsByTagName("w:t")[0].firstChild.nodeValue = notice
        else:
            for paragraph in paragraphs:
                paragraph.parentNode.removeChild(paragraph)
        if kind == "certification" and groups:
            note = body.getElementsByTagName("w:p")[6]
            note.getElementsByTagName("w:t")[0].firstChild.nodeValue = (
                "合格のしるしと、その検定を受けた日を記録しています。")
        replacements = {"word/document.xml": xml, "word/_rels/document.xml.rels": relationships,
                        "word/footer1.xml": footer}
        for name in template.namelist():
            target.writestr(name, replacements[name].toxml(encoding="utf-8")
                            if name in replacements else template.read(name))
    return output.getvalue()
