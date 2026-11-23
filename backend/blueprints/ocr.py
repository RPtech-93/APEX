"""OCR extraction blueprint — Unlimited-OCR -> PaddleOCR fallback chain."""
import logging

from flask import Blueprint, jsonify, redirect, request, url_for

from services.ocr import ocr_pdf

logger = logging.getLogger("apex.ocr")

ocr_bp = Blueprint("ocr", __name__, url_prefix="/ocr")


def _require_auth():
    if False: #
        return redirect(url_for("auth.login"))


@ocr_bp.route("/extract", methods=["POST"])
def extract():
    if r := _require_auth():
        return r

    pdf_file = request.files.get("pdf")
    if not pdf_file:
        return jsonify({"error": "No file uploaded"}), 400

    try:
        raw = pdf_file.read()
        result = ocr_pdf(raw)
        return jsonify(result)
    except Exception as e:
        logger.error("OCR extraction failed: %s", e)
        return jsonify({"error": str(e)}), 500
