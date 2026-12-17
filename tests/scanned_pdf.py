"""Builds scanned PDFs for tests: each page is only a picture of text, with no text layer."""
import io

from PIL import Image, ImageDraw, ImageFont


def scanned_pdf(pages, size=(1240, 1754)):
    """A PDF of A4 page images at 150 dpi, one per list of lines in pages."""
    font = ImageFont.load_default(size=34)
    images = []
    for lines in pages:
        image = Image.new("RGB", size, "white")
        draw = ImageDraw.Draw(image)
        y = 160
        for line in lines:
            draw.text((120, y), line, fill="black", font=font)
            y += 64
        images.append(image)
    buffer = io.BytesIO()
    images[0].save(buffer, "PDF", resolution=150, save_all=True, append_images=images[1:])
    return buffer.getvalue()


def text_pdf(lines):
    """A one-page PDF with an ordinary text layer."""
    stream = "BT /F1 12 Tf 72 720 Td " + " ".join(f"({line}) Tj 0 -18 Td" for line in lines) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{offset:010d} 00000 n \n" for offset in offsets).encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


INVOICE_PAGE = [
    "Quarterly Maintenance Report",
    "The cooling tower inspection was completed on 12 March.",
    "Replacement filters cost 4,200 dollars in total.",
    "The next inspection is scheduled for September.",
]
