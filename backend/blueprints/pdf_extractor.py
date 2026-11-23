"""Universal PDF Extractor blueprint — fixed invoice mode + custom extraction."""
import json
import logging

from flask import Blueprint, jsonify, redirect, render_template, request, send_file, session, url_for

logger = logging.getLogger("apex.pdf_extractor")

pdf_extractor_bp = Blueprint("pdf_extractor", __name__, url_prefix="/pdf-extractor")


def _require_auth():
    if False: #
        return redirect(url_for("auth.login"))


@pdf_extractor_bp.route("/")
def index():
    if r := _require_auth():
        return r
    from helpers import get_sales_stack
    sales_stack = get_sales_stack()
    module_manifests = [
        item.to_dict()
        for item in sales_stack["manifest_service"].list_manifests(
            sales_stack["module_config"].enabled_modules
        )
    ]
    return render_template("pdf_extractor/index.html", module_manifests=module_manifests)


@pdf_extractor_bp.route("/extract", methods=["POST"])
def extract():
    if False: #
        return jsonify({"error": "Unauthenticated"}), 401

    pdf_file = request.files.get("pdf")
    if not pdf_file:
        return jsonify({"error": "No file uploaded"}), 400

    try:
        from services.pdf_extractor.extractor import extract_text_from_pdf
        from services.pdf_extractor.ai_client import call_ai

        text, _ocr_confidence = extract_text_from_pdf(pdf_file)
        if not text.strip():
            return jsonify({"error": "No text found in PDF"}), 400

        result = call_ai(text)
        vendor_name = result.get("vendor_name", "Unknown") or "Unknown"
        rows = result.get("line_items", [])

        # Stamp source file on each row
        for row in rows:
            if isinstance(row, dict):
                row["source_file"] = pdf_file.filename

        return jsonify({"rows": rows, "vendor_name": vendor_name, "row_count": len(rows)})

    except Exception as e:
        logger.error("PDF extraction failed: %s", e)
        return jsonify({"error": str(e)}), 500


@pdf_extractor_bp.route("/suggest-fields", methods=["POST"])
def suggest_fields():
    """Scan a PDF (first 3 pages) and AI suggests extractable fields."""
    pdf_file = request.files.get("pdf")
    if not pdf_file:
        return jsonify({"error": "No PDF uploaded"}), 400
    try:
        from services.pdf_extractor.extractor import extract_text_from_pdf
        from services.pdf_extractor.ai_client import suggest_fields_from_text
        text, _ocr_confidence = extract_text_from_pdf(pdf_file, max_pages=3, universal=True)
        if not text.strip():
            return jsonify({"error": "No text found in PDF"}), 400
        result = suggest_fields_from_text(text)
        return jsonify(result)
    except Exception as e:
        logger.error("suggest_fields failed: %s", e)
        return jsonify({"error": str(e)}), 500


@pdf_extractor_bp.route("/parse-nl-fields", methods=["POST"])
def parse_nl_fields():
    """Parse a natural language extraction request into structured field schema."""
    body = request.get_json(silent=True) or {}
    nl_text = (body.get("text") or "").strip()
    if not nl_text:
        return jsonify({"error": "No text provided"}), 400
    try:
        from services.pdf_extractor.ai_client import parse_nl_to_fields
        result = parse_nl_to_fields(nl_text)
        return jsonify(result)
    except Exception as e:
        logger.error("parse_nl_fields failed: %s", e)
        return jsonify({"error": str(e)}), 500


@pdf_extractor_bp.route("/extract-custom", methods=["POST"])
def extract_custom_route():
    """Extract data from a PDF using a user-defined field schema."""
    pdf_file = request.files.get("pdf")
    schema_json = request.form.get("schema")
    preview_only = request.form.get("preview_only") == "true"

    if not pdf_file or not schema_json:
        return jsonify({"error": "pdf and schema are required"}), 400
    try:
        schema = json.loads(schema_json)
        from services.pdf_extractor.extractor import extract_text_from_pdf
        from services.pdf_extractor.ai_client import call_ai_custom
        max_pages = 3 if preview_only else None
        text, ocr_confidence = extract_text_from_pdf(pdf_file, max_pages=max_pages, universal=True)
        if not text.strip():
            return jsonify({"error": "No text found in PDF"}), 400
        result = call_ai_custom(text, schema, ocr_confidence=ocr_confidence, verify=not preview_only)
        result["source_file"] = pdf_file.filename
        result["row_count"] = len(result.get("rows", []))
        return jsonify(result)
    except Exception as e:
        logger.error("extract_custom failed: %s", e)
        return jsonify({"error": str(e)}), 500


@pdf_extractor_bp.route("/download-excel-custom", methods=["POST"])
def download_excel_custom():
    """Download extracted data as Excel with custom columns."""
    body = request.get_json(silent=True) or {}
    all_data = body.get("all_data")
    columns = body.get("columns", [])
    if not all_data:
        return jsonify({"error": "all_data required"}), 400
    try:
        from services.pdf_extractor.excel_builder import build_excel_custom
        buf = build_excel_custom(all_data, columns)
        return send_file(buf, as_attachment=True, download_name="extracted_data.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    except Exception as e:
        logger.error("download_excel_custom failed: %s", e)
        return jsonify({"error": str(e)}), 500


@pdf_extractor_bp.route("/download-excel-financial", methods=["POST"])
def download_excel_financial():
    """Insurance Financials template — one sheet per company, raw figures
    plus server-computed ratios (never AI-computed), matching the credit
    team's Financial template layout exactly."""
    body = request.get_json(silent=True) or {}
    rows = body.get("rows")
    if not rows:
        return jsonify({"error": "rows required"}), 400
    try:
        from services.pdf_extractor.financial_builder import build_financial_excel
        buf = build_financial_excel(rows)
        return send_file(buf, as_attachment=True, download_name="financial_summary.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    except Exception as e:
        logger.error("download_excel_financial failed: %s", e)
        return jsonify({"error": str(e)}), 500


@pdf_extractor_bp.route("/download-excel", methods=["POST"])
def download_excel():
    if False: #
        return jsonify({"error": "Unauthenticated"}), 401

    body = request.get_json(silent=True) or {}
    all_data = body.get("all_data")  # {company: [rows]}

    if not all_data:
        return jsonify({"error": "all_data required"}), 400

    try:
        from services.pdf_extractor.excel_builder import build_excel
        buf = build_excel(all_data)
        return send_file(
            buf,
            as_attachment=True,
            download_name="extracted_invoices.xlsx",
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    except Exception as e:
        logger.error("Excel build failed: %s", e)
        return jsonify({"error": str(e)}), 500

