"""Synthetic insurance documents for the end-to-end test, the AI evaluation and the demo.

Every name, number and amount is invented. Documents are generated on demand (the repository
does not store binary samples): PDFs with a text layer, and PNG "scans" that only OCR can read.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field

import fitz  # PyMuPDF
from PIL import Image, ImageDraw, ImageFilter, ImageFont

SYNTHETIC_NOTICE = "SYNTHETIC TEST DOCUMENT - NOT A REAL RECORD"


@dataclass(frozen=True)
class SyntheticDocument:
    """One generated document and the ground truth the evaluation compares against."""
    key: str
    document_type: str            # what a correct classifier should answer
    lines: list[str]
    expected_fields: dict[str, str] = field(default_factory=dict)  # what a correct extractor should find

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def identity_proof(name: str, *, number: str = "P8812345", issued: str = "2024-02-11") -> SyntheticDocument:
    return SyntheticDocument("identity_proof", "IDENTITY_PROOF", [
        "NATIONAL IDENTITY CARD", f"Name: {name}", f"Passport Number: {number}", f"Date: {issued}", "Issued by: Synthetic Identity Office", SYNTHETIC_NOTICE,
    ], {"patient_name": name, "document_date": issued})


def hospital_bill(name: str, amount: int, *, hospital: str = "CareBridge General Hospital", date: str = "2026-12-05",
                  policy: str = "POL-SYN-1001") -> SyntheticDocument:
    return SyntheticDocument("hospital_bill", "HOSPITAL_BILL", [
        "HOSPITAL BILL - INVOICE", f"Hospital Name: {hospital}", f"Patient Name: {name}", f"Policy Number: {policy}",
        f"Date: {date}", "Room and board 3 days", f"Bill Amount: {amount}", SYNTHETIC_NOTICE,
    ], {"patient_name": name, "hospital_name": hospital, "policy_number": policy, "document_date": date, "bill_amount": str(amount)})


def unreadable_bill(name: str) -> SyntheticDocument:
    """A bill whose total is missing: extraction must report bill_amount as missing, not guess it."""
    return SyntheticDocument("unreadable_bill", "HOSPITAL_BILL", [
        "HOSPITAL BILL - INVOICE", "Hospital Name: CareBridge General Hospital", f"Patient Name: {name}", "Amount: [smudged]", SYNTHETIC_NOTICE,
    ], {"patient_name": name, "hospital_name": "CareBridge General Hospital"})


def insurance_card(name: str, member: str = "MBR-SYN-7781") -> SyntheticDocument:
    return SyntheticDocument("insurance_card", "INSURANCE_CARD", [
        "HEALTH INSURANCE CARD", f"Name: {name}", f"Member ID: {member}", "Provider: Synthetic Mutual Health", "Valid from: 2026-01-01 to 2026-12-31", SYNTHETIC_NOTICE,
    ], {"patient_name": name, "policy_number": member, "provider_name": "Synthetic Mutual Health"})


def diagnostic_report(name: str) -> SyntheticDocument:
    return SyntheticDocument("diagnostic_report", "DIAGNOSTIC_REPORT", [
        "DIAGNOSTIC LABORATORY REPORT", f"Patient Name: {name}", "Date: 2026-12-03", "Radiology: chest X-ray shows right lower lobe consolidation", SYNTHETIC_NOTICE,
    ], {"patient_name": name, "document_date": "2026-12-03"})


def prescription(name: str) -> SyntheticDocument:
    return SyntheticDocument("prescription", "PRESCRIPTION", [
        "PRESCRIPTION", f"Patient Name: {name}", "Date: 2026-12-04", "Amoxicillin 500 mg, dosage: three times daily for 7 days", SYNTHETIC_NOTICE,
    ], {"patient_name": name, "document_date": "2026-12-04"})


def discharge_summary(name: str) -> SyntheticDocument:
    return SyntheticDocument("discharge_summary", "DISCHARGE_SUMMARY", [
        "DISCHARGE SUMMARY", f"Patient Name: {name}", "Date: 2026-12-06", "Patient discharged in stable condition after pneumonia treatment", SYNTHETIC_NOTICE,
    ], {"patient_name": name, "document_date": "2026-12-06"})


def pdf_bytes(document: SyntheticDocument) -> bytes:
    """A PDF with a real text layer (read without OCR)."""
    pdf = fitz.open()
    page = pdf.new_page()
    y = 72
    for line in document.lines:
        page.insert_text((72, y), line, fontsize=12)
        y += 22
    return pdf.tobytes()


def png_bytes(document: SyntheticDocument, *, degrade: bool = False) -> bytes:
    """A scanned-looking image: only OCR can read it. ``degrade`` blurs and adds noise."""
    font = ImageFont.load_default(size=30)
    image = Image.new("L", (1400, 120 + 56 * len(document.lines)), color=255)
    draw = ImageDraw.Draw(image)
    for index, line in enumerate(document.lines):
        draw.text((60, 60 + index * 56), line, fill=0, font=font)
    if degrade:
        image = image.rotate(1.5, expand=True, fillcolor=255).filter(ImageFilter.GaussianBlur(1.2))
        image = Image.blend(image, Image.effect_noise(image.size, 60), 0.25)
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="PNG")
    return buffer.getvalue()


# Varied wording: the same document types with headings and labels real documents also use.
# Written without reference to the rule-based classifier's keywords, to measure how it generalises.
def varied_documents(name: str) -> list[SyntheticDocument]:
    return [
        SyntheticDocument("varied_identity", "IDENTITY_PROOF", ["DRIVING LICENCE", f"Holder: {name}", "Licence No: DL-0451-2209", "Date: 2023-07-19", SYNTHETIC_NOTICE],
                          {"document_date": "2023-07-19"}),
        SyntheticDocument("varied_bill", "HOSPITAL_BILL", ["STATEMENT OF CHARGES", "Riverside Community Clinic", f"Patient: {name}", "Date: 2026-11-30",
                                                           "Ward stay and nursing", "Amount due: 1840", SYNTHETIC_NOTICE],
                          {"document_date": "2026-11-30", "bill_amount": "1840"}),
        SyntheticDocument("varied_card", "INSURANCE_CARD", ["SYNTHETIC MUTUAL HEALTH - MEMBERSHIP CARD", f"Member: {name}", "Membership No: SMH-55-1290", SYNTHETIC_NOTICE], {}),
        SyntheticDocument("varied_lab", "DIAGNOSTIC_REPORT", ["PATHOLOGY RESULTS", f"Patient: {name}", "Date: 2026-12-01", "Haemoglobin 13.2 g/dL; CRP 48 mg/L (high)", SYNTHETIC_NOTICE],
                          {"document_date": "2026-12-01"}),
        SyntheticDocument("varied_rx", "PRESCRIPTION", ["Rx", f"For: {name}", "Date: 2026-12-02", "Azithromycin 250 mg - take one tablet daily for 5 days", SYNTHETIC_NOTICE],
                          {"document_date": "2026-12-02"}),
        SyntheticDocument("varied_discharge", "DISCHARGE_SUMMARY", ["NOTES ON LEAVING HOSPITAL", f"Patient: {name}", "Date: 2026-12-07",
                                                                    "Went home well; follow up in clinic in one week", SYNTHETIC_NOTICE], {"document_date": "2026-12-07"}),
    ]
