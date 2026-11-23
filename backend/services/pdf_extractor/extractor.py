import io
import logging
import re
import pdfplumber

from services.ocr import ocr_pdf

logger = logging.getLogger("apex.pdf_extractor")

INVOICE_KEYWORDS = [
    'invoice', 'commercial invoice',
    'bill to', 'ship to', 'invoice date', 'purchase order',
    'unit price', 'ext. price', 'item no', 'material no',
    'amount', 'quantity'
]

SKIP_PAGE_KEYWORDS = [
    'terms of sale', 'terms and conditions', 'limited warranty',
    'indemnification', 'dispute resolution', 'miscellaneous',
    'air waybill', 'packing list', 'certificate of conformance',
    'shipper certifies', 'conditions of contract',
    'delivery order',
]

# Scanned audited financials (audit report + 3CD + BS/P&L + annexures) often
# run 35-50 pages; 30 silently dropped the tail of those documents.
MAX_PDF_PAGES = 60

# OCR of scanned statements often glues two neighbouring 2-decimal amounts
# into one token, e.g. "2,224,928.84398,432.56" (= 2,224,928.84 | 398,432.56).
# The model can't reliably split these, so do it here. A token is split only
# if the WHOLE token breaks cleanly into 2+ amounts, so dates (12.03.2025),
# IPs and 3+-decimal values are left untouched.
_AMOUNT = r"\d{1,3}(?:,\d{2,3})*\.\d{2}"
_GLUED_TOKEN = re.compile(rf"(?<![\d.,])(?:{_AMOUNT}){{2,}}(?![\d.,])")


def split_glued_amounts(text: str) -> str:
    return _GLUED_TOKEN.sub(lambda m: " | ".join(re.findall(_AMOUNT, m.group(0))), text)


LINE_ITEM_KEYWORDS = ['unit price', 'unit value', 'extended price', 'extended value', 'ext. price', 'qty uom']

def is_invoice_page(text: str, page_num: int = 0) -> bool:
    text_lower = text.lower()
    if any(kw in text_lower for kw in SKIP_PAGE_KEYWORDS):
        if page_num == 0:
            return True
        if any(kw in text_lower for kw in LINE_ITEM_KEYWORDS):
            return True
        return False
    if any(kw in text_lower for kw in LINE_ITEM_KEYWORDS):
        return True
    return any(kw in text_lower for kw in INVOICE_KEYWORDS)

def extract_text_from_pdf(pdf_file, max_pages: int = None, universal: bool = False):
    """Extract text from PDF. universal=True skips invoice-specific page filtering.

    Returns (text, ocr_confidence) — ocr_confidence is None when the PDF had a
    normal text layer (no OCR needed), or the OCR engine's confidence (0-1)
    when the OCR fallback was used."""
    text = ""
    raw_total_len = 0  # tracks pdfplumber output BEFORE the is_invoice_page filter,
    # so a legitimately-filtered page never gets mistaken for "no text found"
    try:
        pdf_file.seek(0)
        raw = pdf_file.read()
        with pdfplumber.open(io.BytesIO(raw)) as pdf:
            pages = pdf.pages[:max_pages] if max_pages else pdf.pages[:MAX_PDF_PAGES]
            for i, page in enumerate(pages):
                t = page.extract_text()
                if not t:
                    continue
                raw_total_len += len(t)
                if universal or is_invoice_page(t, page_num=i):
                    text += f"\n--- PAGE {i+1} ---\n"
                    text += t + "\n"
                    logger.debug("Page %d: INCLUDED (%d chars)", i + 1, len(t))
                else:
                    logger.debug("Page %d: SKIPPED", i + 1)
    except Exception as e:
        raise Exception(f"PDF read error: {str(e)}")

    # pdfplumber found next to nothing across every page — almost certainly a
    # scanned/photographed document with no text layer. Fall back to OCR on
    # the same bytes rather than returning an empty result.
    if raw_total_len < 100:
        try:
            ocr_pages = max_pages if max_pages else MAX_PDF_PAGES
            ocr_result = ocr_pdf(raw, max_chars=160000, max_pages=ocr_pages)
            ocr_text = ocr_result["text"]
            if ocr_text.strip():
                logger.info("[PDFExtractor] no text layer found — used OCR fallback "
                            "(engine=%s confidence=%.3f chars=%d)",
                            ocr_result["engine_used"], ocr_result["confidence"], len(ocr_text))
                return split_glued_amounts(ocr_text), ocr_result["confidence"]
        except Exception as e:
            logger.warning("[PDFExtractor] OCR fallback failed: %s", e)

    logger.debug("TOTAL TEXT: %d chars", len(text))
    return split_glued_amounts(text), None