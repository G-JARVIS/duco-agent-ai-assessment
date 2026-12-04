"""Generate deterministic synthetic assessment documents."""

from __future__ import annotations

import random
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, PngImagePlugin
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas


ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "sample_inputs"
SEED = 20261204
TRANSCRIPT = (
    "Hi DuCO-Agent, I need to get my knee operated on soon, and Priya has some "
    "physical therapy bills lying around. We have Insurer1 (Plan A) and Insurer2 "
    "(Plan B). Can you help us figure out which plan pays first for my surgery "
    "and her bills? How much will we actually have to pay out of our own pocket? "
    "Also, we need the pre-auth letters generated for both insurers so we don't "
    "end up with a claim rejection. Please help!"
)


def _font(name: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    windows_fonts = Path("C:/Windows/Fonts")
    candidates = {
        "regular": (
            windows_fonts / "arial.ttf",
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        ),
        "bold": (
            windows_fonts / "arialbd.ttf",
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ),
        "script": (
            windows_fonts / "segoepr.ttf",
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf"),
        ),
    }
    for candidate in candidates[name]:
        if candidate.exists():
            return ImageFont.truetype(str(candidate), size=size)
    return ImageFont.load_default()


def _draw_wrapped(
    draw: ImageDraw.ImageDraw,
    text: str,
    xy: tuple[int, int],
    font: ImageFont.ImageFont,
    fill: tuple[int, int, int],
    max_width: int,
    line_gap: int = 8,
) -> int:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if current and draw.textlength(candidate, font=font) > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    y = xy[1]
    for line in lines:
        draw.text((xy[0], y), line, font=font, fill=fill)
        y += font.size + line_gap
    return y


def _invoice_page() -> Image.Image:
    width, height = 1400, 1800
    paper = Image.new("RGB", (width, height), (255, 254, 250))
    draw = ImageDraw.Draw(paper)
    ink = (33, 42, 51)
    navy = (24, 58, 88)
    muted = (95, 106, 115)
    regular = lambda size: _font("regular", size)
    bold = lambda size: _font("bold", size)

    draw.rounded_rectangle((40, 40, width - 40, height - 40), radius=28, outline=(120, 132, 141), width=4)
    draw.text((88, 82), "SYNTHETIC SAMPLE - NOT A COMPANY DOCUMENT", font=bold(30), fill=(163, 63, 54))
    draw.text((88, 150), "NORTHSTAR PHYSIOTHERAPY CLINIC", font=bold(46), fill=navy)
    draw.text((88, 215), "Clinic: Northstar Physiotherapy Clinic", font=regular(30), fill=ink)
    draw.text((88, 278), "PHYSIOTHERAPY INVOICE", font=bold(38), fill=ink)
    draw.line((88, 340, width - 88, 340), fill=(125, 145, 159), width=3)

    draw.text((88, 380), "Patient: Priya Sen", font=regular(34), fill=ink)
    draw.text((88, 434), "Reason for treatment: Chronic back pain", font=regular(28), fill=ink)
    draw.text((88, 484), "Status: UNPAID", font=bold(26), fill=(137, 83, 37))
    draw.text((88, 554), "PHYSICAL THERAPY SERVICES", font=bold(30), fill=navy)

    draw.text((100, 608), "DATE OF SERVICE | DESCRIPTION | AMOUNT", font=bold(24), fill=navy)
    draw.line((88, 650, width - 88, 650), fill=(145, 157, 165), width=2)
    services = (
        ("2026-10-01", "Physical Therapy Evaluation", "INR 5,000"),
        ("2026-10-03", "Therapeutic Exercise Session", "INR 5,000"),
        ("2026-10-08", "Gait and Mobility Training", "INR 10,000"),
        ("2026-10-10", "Supervised Rehabilitation Session", "INR 10,000"),
    )
    y = 680
    for service_date, description, amount in services:
        line = f"PT SERVICE | {service_date} | {description} | {amount}"
        draw.text((100, y), line, font=regular(20), fill=ink)
        y += 84

    draw.text((1010, y + 20), "TOTAL: INR 30,000", font=bold(30), fill=ink)
    draw.text((88, y + 150), "HANDWRITTEN BILLING NOTE", font=bold(22), fill=muted)
    script = _font("script", 29)
    draw.text(
        (100, y + 198),
        "Billing Admin Note: Please process the outstanding balance.",
        font=script,
        fill=(36, 83, 161),
    )
    draw.text(
        (100, y + 246),
        "Signed: Billing Administrator, Northstar Physiotherapy Clinic",
        font=script,
        fill=(36, 83, 161),
    )
    draw.text((88, height - 100), "All names, dates, services, and amounts are synthetic.", font=regular(20), fill=muted)

    return paper


def _scan_invoice() -> None:
    page = _invoice_page()
    rotated = page.rotate(-1.0, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=(246, 245, 239))
    rotated = rotated.transform(
        rotated.size,
        Image.Transform.AFFINE,
        (1, -0.002, 2, 0.0015, 1, 0),
        resample=Image.Resampling.BICUBIC,
        fillcolor=(246, 245, 239),
    )
    canvas_image = Image.new("RGB", (1510, 1910), (231, 234, 234))
    left = (canvas_image.width - rotated.width) // 2
    top = (canvas_image.height - rotated.height) // 2
    canvas_image.paste(rotated, (left, top))

    folds = Image.new("RGBA", canvas_image.size, (255, 255, 255, 0))
    fold_draw = ImageDraw.Draw(folds)
    fold_draw.polygon(((340, 220), (370, 220), (930, 1690), (900, 1690)), fill=(30, 42, 52, 40))
    fold_draw.polygon(((965, 250), (995, 250), (430, 1660), (400, 1660)), fill=(255, 255, 255, 45))
    fold_draw.polygon(((100, 930), (1390, 880), (1390, 910), (100, 960)), fill=(35, 44, 49, 30))
    folds = folds.filter(ImageFilter.GaussianBlur(24))
    canvas_image = Image.alpha_composite(canvas_image.convert("RGBA"), folds).convert("RGB")

    light = Image.new("L", canvas_image.size)
    light_pixels = []
    for y in range(canvas_image.height):
        for x in range(canvas_image.width):
            brightness = 248 - int(8 * x / canvas_image.width) - int(5 * y / canvas_image.height)
            light_pixels.append(brightness)
    light.putdata(light_pixels)
    canvas_image = ImageChops.multiply(canvas_image, Image.merge("RGB", (light, light, light)))

    rng = random.Random(SEED)
    noise = Image.new("L", (151, 191))
    noise.putdata([126 + rng.randrange(-28, 29) for _ in range(noise.width * noise.height)])
    noise = noise.resize(canvas_image.size, Image.Resampling.BICUBIC)
    canvas_image = Image.blend(canvas_image, Image.merge("RGB", (noise, noise, noise)), 0.06)
    canvas_image = ImageEnhance.Contrast(canvas_image).enhance(1.015)
    canvas_image = canvas_image.filter(ImageFilter.GaussianBlur(0.35))

    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Description", "Synthetic assessment invoice; not a company document.")
    metadata.add_text("Comment", "Deterministically generated with seed 20261204.")
    canvas_image.save(SAMPLES / "priya_pt_invoice.png", pnginfo=metadata, optimize=False)


def _mri_report() -> None:
    output = SAMPLES / "aarav_mri_report.pdf"
    width, height = A4
    pdf = canvas.Canvas(str(output), pagesize=A4, invariant=1)
    pdf.setTitle("Synthetic knee MRI report")
    pdf.setAuthor("Synthetic assessment fixture")
    pdf.setFont("Helvetica-Bold", 17)
    pdf.drawString(55, height - 70, "SYNTHETIC SAMPLE - NOT A COMPANY DOCUMENT")
    pdf.setFont("Helvetica-Bold", 21)
    pdf.drawString(55, height - 120, "RADIOLOGY MRI REPORT")
    pdf.setFont("Helvetica", 12)
    lines = (
        "Patient: Aarav Sen",
        "Report date: 2026-11-18",
        "Study: MRI of the right knee",
        "Radiologist: Dr. N. Iyer",
        "",
        "FINDINGS: Complete tear of the anterior cruciate ligament (ACL).",
        "FINDINGS: Tear of the medial meniscus involving the posterior horn.",
        "",
        "IMPRESSION: Complete ACL tear with medial meniscus tear.",
        "This synthetic report is for software testing only.",
    )
    y = height - 170
    for line in lines:
        pdf.drawString(55, y, line)
        y -= 25
    pdf.save()


def _estimate_image() -> None:
    width, height = 1500, 1180
    image = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    ink = (36, 45, 54)
    navy = (21, 57, 86)
    draw.rounded_rectangle((38, 38, width - 38, height - 38), radius=24, outline=(128, 140, 148), width=4)
    draw.text((82, 82), "SYNTHETIC SAMPLE - NOT A COMPANY DOCUMENT", font=_font("bold", 28), fill=(163, 63, 54))
    draw.text((82, 160), "ORTHOPEDIC SURGERY ESTIMATE", font=_font("bold", 42), fill=navy)
    draw.text((82, 238), "Patient: Aarav Sen", font=_font("regular", 30), fill=ink)
    draw.text((82, 294), "Estimate date: 2026-11-20", font=_font("regular", 26), fill=ink)

    draw.line((82, 380, width - 82, 380), fill=navy, width=4)
    draw.text((110, 402), "CPT", font=_font("bold", 26), fill=navy)
    draw.text((330, 402), "Description", font=_font("bold", 26), fill=navy)
    draw.text((1165, 402), "Amount", font=_font("bold", 26), fill=navy)
    draw.line((82, 456, width - 82, 456), fill=(145, 157, 165), width=2)

    draw.text((110, 520), "29888", font=_font("regular", 30), fill=ink)
    _draw_wrapped(
        draw,
        "Arthroscopically aided ACL reconstruction",
        (330, 520),
        _font("regular", 29),
        ink,
        720,
    )
    draw.text((1165, 520), "INR 3,50,000", font=_font("regular", 28), fill=ink)
    draw.line((82, 610, width - 82, 610), fill=(207, 214, 218), width=1)

    draw.text((110, 680), "29881", font=_font("regular", 30), fill=ink)
    _draw_wrapped(
        draw,
        "Arthroscopy, knee, surgical; with meniscectomy",
        (330, 680),
        _font("regular", 29),
        ink,
        720,
    )
    draw.text((1165, 680), "INR 1,00,000", font=_font("regular", 28), fill=ink)
    draw.line((82, 780, width - 82, 780), fill=(207, 214, 218), width=1)
    draw.text((880, 850), "TOTAL: INR 4,50,000", font=_font("bold", 34), fill=ink)
    draw.text((82, height - 100), "All names, dates, codes, and amounts are synthetic.", font=_font("regular", 20), fill=(102, 110, 118))
    image.save(SAMPLES / "surgeon_estimate.jpg", format="JPEG", quality=94, subsampling=0, optimize=False, progressive=False)


def main() -> None:
    SAMPLES.mkdir(parents=True, exist_ok=True)
    _scan_invoice()
    _mri_report()
    _estimate_image()
    (SAMPLES / "user_query.txt").write_text(TRANSCRIPT, encoding="utf-8", newline="")


if __name__ == "__main__":
    main()
