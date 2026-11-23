"use client";
import { Icon } from "@/lib/agentUi";
import { useState, useRef, useCallback } from "react";
import PageWrapper from "@/components/PageWrapper";
import { usePDFExtractor } from "../ExtractionContext";

// ─── Templates ───────────────────────────────────────────────────────────────
const TEMPLATES = [
  {
    id: "invoice", label: "Invoice", icon: "receipt",
    doc_fields: [
      { key: "vendor_name", label: "Vendor Name", type: "text" },
      { key: "invoice_no", label: "Invoice No", type: "text" },
      { key: "invoice_date", label: "Invoice Date", type: "date" },
      { key: "po_no", label: "PO Number", type: "text" },
    ],
    row_fields: [
      { key: "line_no", label: "Line #", type: "number" },
      { key: "model_item_no", label: "Model / Item #", type: "text" },
      { key: "description", label: "Description", type: "text" },
      { key: "qty", label: "Qty", type: "number" },
      { key: "unit_price", label: "Unit Price", type: "currency" },
      { key: "amount", label: "Amount", type: "currency" },
      { key: "coo", label: "Country of Origin", type: "text" },
    ],
    has_rows: true, row_label: "Line Items",
    user_request: "Extract vendor name, invoice number, date, and PO number, plus every line item including line number, model/item number, description, quantity, unit price, amount, and country of origin",
  },
  {
    id: "purchase_order", label: "Purchase Order", icon: "boxes",
    doc_fields: [
      { key: "po_number", label: "PO Number", type: "text" },
      { key: "po_date", label: "PO Date", type: "date" },
      { key: "supplier", label: "Supplier", type: "text" },
      { key: "buyer", label: "Buyer / Company", type: "text" },
      { key: "total_value", label: "Total Value", type: "currency" },
    ],
    row_fields: [
      { key: "item_code", label: "Item Code", type: "text" },
      { key: "description", label: "Description", type: "text" },
      { key: "qty", label: "Qty", type: "number" },
      { key: "unit_price", label: "Unit Price", type: "currency" },
      { key: "total", label: "Total", type: "currency" },
    ],
    has_rows: true, row_label: "Items",
    user_request: "Extract all purchase order details and line items",
  },
  {
    id: "resume", label: "Resume / CV", icon: "user",
    doc_fields: [
      { key: "full_name", label: "Full Name", type: "text" },
      { key: "email", label: "Email", type: "text" },
      { key: "phone", label: "Phone", type: "text" },
      { key: "location", label: "Location", type: "text" },
      { key: "linkedin", label: "LinkedIn / Portfolio", type: "text" },
      { key: "summary", label: "Professional Summary", type: "text" },
      { key: "skills", label: "Key Skills", type: "text" },
      { key: "education", label: "Education", type: "text" },
      { key: "total_experience", label: "Total Experience", type: "text" },
    ],
    row_fields: [
      { key: "company", label: "Company", type: "text" },
      { key: "role", label: "Role / Title", type: "text" },
      { key: "duration", label: "Duration", type: "text" },
      { key: "highlights", label: "Key Highlights", type: "text" },
    ],
    has_rows: true, row_label: "Work Experience",
    user_request: "Extract personal details, contact info, LinkedIn/portfolio link, professional summary, key skills, education, total years of experience, and full work experience history",
  },
  {
    id: "credit_note", label: "Credit Note", icon: "receipt",
    doc_fields: [
      { key: "supplier_name", label: "Supplier Name", type: "text" },
      { key: "supplier_gst_address", label: "Supplier Address with GST", type: "text" },
      { key: "receiver_place_of_supply", label: "Receiver (Place of Supply)", type: "text" },
      { key: "receiver_gst_address", label: "Receiver Address with GST", type: "text" },
      { key: "credit_note_no", label: "Credit Note No", type: "text" },
      { key: "credit_note_date", label: "Credit Note Date", type: "date" },
      { key: "bill_ref_no", label: "Bill Ref No", type: "text" },
      { key: "original_invoice_date", label: "Original Invoice Date", type: "date" },
      { key: "material_description", label: "Material Description", type: "text" },
      { key: "po_no", label: "PO No", type: "text" },
      { key: "po_date", label: "PO Date", type: "date" },
      { key: "so_no", label: "SO No", type: "text" },
      { key: "total_invoice_amount", label: "Total Invoice Amount", type: "currency" },
    ],
    row_fields: [
      { key: "sr_no", label: "Sr No", type: "number" },
      { key: "material_code", label: "Material Code", type: "text" },
      { key: "hsn_sac_code", label: "HSN/SAC Code", type: "text" },
      { key: "qty", label: "Qty", type: "number" },
      { key: "uom", label: "UOM", type: "text" },
      { key: "rate_no", label: "Rate / No", type: "currency" },
      { key: "product_amount", label: "Product Amount", type: "currency" },
      { key: "freight_pricing", label: "Freight & Pricing", type: "currency" },
      { key: "taxable_value", label: "Taxable Value", type: "currency" },
      { key: "cgst_rate", label: "CGST Rate", type: "number" },
      { key: "cgst_amount", label: "CGST Amount", type: "currency" },
      { key: "sgst_rate", label: "SGST Rate", type: "number" },
      { key: "sgst_amount", label: "SGST Amount", type: "currency" },
      { key: "igst_rate", label: "IGST Rate", type: "number" },
      { key: "igst_amount", label: "IGST Amount", type: "currency" },
    ],
    has_rows: true, row_label: "Transaction Details",
    user_request: "Extract all document header fields (supplier name and GST address, receiver place of supply and GST address, credit note number, credit note date, bill reference number, original invoice date, material description, PO number, PO date, SO number, total invoice amount) and every transaction detail line item (Sr No, material code, HSN/SAC code, qty, UOM, rate, product amount, freight and pricing, taxable value, CGST rate and amount, SGST rate and amount, IGST rate and amount)",
  },
  {
    id: "insurance_financial", label: "Insurance Financials", icon: "bank",
    doc_fields: [
      { key: "partner_name", label: "Partner Name", type: "text" },
      { key: "sap_code", label: "Sap Code", type: "text" },
      { key: "pan_no", label: "PAN NO", type: "text" },
      { key: "fy_current_label", label: "Current FY (e.g. 24-25)", type: "text" },
      { key: "fy_previous_label", label: "Previous FY (e.g. 23-24)", type: "text" },
      { key: "amount_unit", label: "Amount Unit (Rupees / Thousands / Lakhs / Millions / Crores)", type: "text" },
      { key: "turnover_current", label: "Turnover — Current FY", type: "number" },
      { key: "turnover_previous", label: "Turnover — Previous FY", type: "number" },
      { key: "gp_current", label: "Gross Profit — Current FY", type: "number" },
      { key: "gp_previous", label: "Gross Profit — Previous FY", type: "number" },
      { key: "interest_cost_current", label: "Interest Cost — Current FY", type: "number" },
      { key: "interest_cost_previous", label: "Interest Cost — Previous FY", type: "number" },
      { key: "tax_current", label: "Tax — Current FY", type: "number" },
      { key: "tax_previous", label: "Tax — Previous FY", type: "number" },
      { key: "tax_source_label", label: "Tax — exact line label it was taken from", type: "text" },
      { key: "depreciation_current", label: "Depreciation — Current FY", type: "number" },
      { key: "depreciation_previous", label: "Depreciation — Previous FY", type: "number" },
      { key: "pat_current", label: "PAT — Current FY", type: "number" },
      { key: "pat_previous", label: "PAT — Previous FY", type: "number" },
      { key: "capital_current", label: "Share Capital — Current FY", type: "number" },
      { key: "capital_previous", label: "Share Capital — Previous FY", type: "number" },
      { key: "reserves_current", label: "Reserves & Surplus — Current FY", type: "number" },
      { key: "reserves_previous", label: "Reserves & Surplus — Previous FY", type: "number" },
      { key: "secured_loans_current", label: "Secured Loans (Current Liabilities) — Current FY", type: "number" },
      { key: "secured_loans_previous", label: "Secured Loans (Current Liabilities) — Previous FY", type: "number" },
      { key: "unsecured_loans_current", label: "Unsecured Loans (Current Liabilities) — Current FY", type: "number" },
      { key: "unsecured_loans_previous", label: "Unsecured Loans (Current Liabilities) — Previous FY", type: "number" },
      { key: "sundry_creditors_current", label: "Sundry Creditors — Current FY", type: "number" },
      { key: "sundry_creditors_previous", label: "Sundry Creditors — Previous FY", type: "number" },
      { key: "other_current_liabilities_current", label: "Other Current Liabilities — Current FY", type: "number" },
      { key: "other_current_liabilities_previous", label: "Other Current Liabilities — Previous FY", type: "number" },
      { key: "non_current_secured_loans_current", label: "Secured Loans (Non-current Liabilities) — Current FY", type: "number" },
      { key: "non_current_secured_loans_previous", label: "Secured Loans (Non-current Liabilities) — Previous FY", type: "number" },
      { key: "non_current_unsecured_loans_current", label: "Unsecured Loans (Non-current Liabilities) — Current FY", type: "number" },
      { key: "non_current_unsecured_loans_previous", label: "Unsecured Loans (Non-current Liabilities) — Previous FY", type: "number" },
      { key: "other_non_current_liabilities_current", label: "Other Non-current Liabilities — Current FY", type: "number" },
      { key: "other_non_current_liabilities_previous", label: "Other Non-current Liabilities — Previous FY", type: "number" },
      { key: "closing_stock_current", label: "Closing Stock — Current FY", type: "number" },
      { key: "closing_stock_previous", label: "Closing Stock — Previous FY", type: "number" },
      { key: "sundry_debtors_current", label: "Sundry Debtors — Current FY", type: "number" },
      { key: "sundry_debtors_previous", label: "Sundry Debtors — Previous FY", type: "number" },
      { key: "cash_current", label: "Cash & Cash Equivalent — Current FY", type: "number" },
      { key: "cash_previous", label: "Cash & Cash Equivalent — Previous FY", type: "number" },
      { key: "current_investments_current", label: "Current Investments — Current FY", type: "number" },
      { key: "current_investments_previous", label: "Current Investments — Previous FY", type: "number" },
      { key: "short_term_loans_advances_current", label: "Short Term Loans & Advances — Current FY", type: "number" },
      { key: "short_term_loans_advances_previous", label: "Short Term Loans & Advances — Previous FY", type: "number" },
      { key: "deposits_current", label: "Deposits — Current FY", type: "number" },
      { key: "deposits_previous", label: "Deposits — Previous FY", type: "number" },
      { key: "other_current_assets_current", label: "Other Current Assets — Current FY", type: "number" },
      { key: "other_current_assets_previous", label: "Other Current Assets — Previous FY", type: "number" },
      { key: "fixed_assets_current", label: "Fixed Assets — Current FY", type: "number" },
      { key: "fixed_assets_previous", label: "Fixed Assets — Previous FY", type: "number" },
      { key: "long_term_loans_advances_current", label: "Long Term Loans & Advances — Current FY", type: "number" },
      { key: "long_term_loans_advances_previous", label: "Long Term Loans & Advances — Previous FY", type: "number" },
      { key: "other_non_current_assets_current", label: "Other Non-current Assets — Current FY", type: "number" },
      { key: "other_non_current_assets_previous", label: "Other Non-current Assets — Previous FY", type: "number" },
      { key: "balance_sheet_total_current", label: "Balance Sheet Grand Total (printed) — Current FY", type: "number" },
      { key: "balance_sheet_total_previous", label: "Balance Sheet Grand Total (printed) — Previous FY", type: "number" },
    ],
    row_fields: [], has_rows: false, row_label: "Rows",
    user_request: "Extract the customer's financial statement summary for insurance credit-limit analysis, from the Balance Sheet, Profit & Loss / Trading account, Notes/Annexures to Accounts, and the Tax Audit Report (Form 3CD) if present. Financial statements use varying terminology for the same line item — match by MEANING, not just exact wording; if the exact term isn't found, use these standard-format synonyms:\n"
      + "- Turnover = Revenue from Operations / Total Income / Net Sales / Sales Accounts\n"
      + "- Gross Profit = 'By Gross Profit' / 'Gross Profit c/d' in the Trading account\n"
      + "- Interest Cost = Interest Paid / Finance Costs / Interest on Loans\n"
      + "- Tax = Provision for Tax / Current Tax + Deferred Tax / Income Tax expense shown in the P&L. If the P&L has no tax line (common for proprietorship and partnership firms), leave it blank — do NOT take a tax figure from the Income Tax Return or tax computation pages. In tax_source_label, copy the exact label of the line the tax figure was taken from (e.g. 'Provision for Tax').\n"
      + "- Depreciation = Depreciation / Depreciation and Amortisation\n"
      + "- PAT = Profit After Tax / Profit for the year / Net Profit / Nett Profit\n"
      + "- Capital = Share Capital / Paid-up Capital / Capital Account / Partners' Capital (use the closing balance of the Capital Account)\n"
      + "- Reserve & Surplus = Reserves and Surplus / Other Equity\n"
      + "- Borrowings are split into CURRENT and NON-CURRENT. Use the document's own grouping (Current Liabilities / Short-term Borrowings vs Non-current Liabilities / Long-term Borrowings, and the Notes to Accounts for the secured / unsecured split). Put each loan in exactly ONE of the four loan fields — never in two. If the document does not group them: Cash Credit / Overdraft / Working Capital loans and loans repayable on demand are CURRENT; Term Loans, Vehicle Loans and other long-tenure loans are NON-CURRENT.\n"
      + "- Secured Loans (Current Liabilities) = Short-term Borrowings, secured portion (e.g. Cash Credit, Overdraft, current maturities of secured long-term debt)\n"
      + "- Unsecured Loans (Current Liabilities) = Short-term Borrowings, unsecured portion / Loans from Directors, Partners, Relatives or Related Parties (unsecured) when not shown as long-term\n"
      + "- Secured Loans (Non-current Liabilities) = Long-term Borrowings, secured portion (e.g. Term Loans, Vehicle Loans)\n"
      + "- Unsecured Loans (Non-current Liabilities) = Long-term Borrowings, unsecured portion\n"
      + "- Other Non-current Liabilities = Long-term Provisions / Deferred Tax Liability / Other Long-term Liabilities (every non-current liability that is not a borrowing)\n"
      + "- Sundry Creditors = Trade Payables\n"
      + "- Other Current Liabilities = Provisions / Other Current Liabilities / Duties & Taxes payable (do not double-count Trade Payables)\n"
      + "- Sundry Debtors = Trade Receivables\n"
      + "- Closing Stock = Inventories / Stock-in-Trade\n"
      + "- Cash & Cash Equivalent = the TOTAL of ALL cash-in-hand AND ALL bank balances. If the Balance Sheet prints a total for the Cash & Bank group, copy that total. Never report only the cash-in-hand figure when bank balances are also listed.\n"
      + "- Current Investments = ONLY actual investments (mutual funds, shares, bonds, fixed deposits shown under Investments). GST / TDS / TCS receivables, advances and deposits are NEVER investments — leave Current Investments blank if no Investments line exists.\n"
      + "- Short Term Loans & Advances = Short-term Loans and Advances / Loans & Advances shown under Current Assets (advances to suppliers, staff advances, loans given)\n"
      + "- Deposits = Security Deposits / Deposits (as listed on the Assets side). If the deposits are part of a Long-term or Short-term Loans and Advances group, count them in that group instead and leave Deposits blank — never count them twice.\n"
      + "- Other Current Assets = the total of every remaining current-asset line not counted above (e.g. GST Receivable, TDS / TCS Receivable, Prepaid Expenses, Other Receivables)\n"
      + "- Fixed Assets = Property, Plant & Equipment / Net Block / Tangible + Intangible Assets\n"
      + "- Long Term Loans & Advances = Long-term Loans and Advances (non-current)\n"
      + "- Other Non-current Assets = Non-current Investments / Deferred Tax Asset / Other Non-current Assets (every non-current asset not counted in Fixed Assets or Long Term Loans & Advances)\n"
      + "- Balance Sheet Grand Total = the final TOTAL row printed at the bottom of the Balance Sheet (the same figure closes both the Assets and the Liabilities side). Copy it exactly as printed; leave blank if the document has no Balance Sheet.\n\n"
      + "IDENTITY FIELDS:\n"
      + "- Partner Name = the name of the CUSTOMER business whose accounts these are (e.g. the firm / company name, plus the proprietor's name for a proprietorship). NEVER use the Chartered Accountant, the CA firm, or the auditor who signs the audit report — e.g. a line like 'CA <name> (PARTNER)' or 'For <name> & Co., Chartered Accountants' is the AUDITOR, not the customer.\n"
      + "- Sap Code = fill ONLY if the document literally contains the words 'SAP Code'. Otherwise leave it blank. NEVER put a TAN, PAN, GSTIN, CIN, UDIN, FRN, membership number (M.No), or acknowledgement number here.\n"
      + "- PAN NO = the customer's PAN (10 characters, e.g. ABCDE1234F), not the auditor's.\n"
      + "- Amount Unit = the unit the document states for its amounts (e.g. '₹ in Lakhs', 'Rs. in thousands'). If no unit is stated, the amounts are in plain rupees — return \"Rupees\".\n\n"
      + "TWO YEARS: The CURRENT FY is the MORE RECENT period (the later balance sheet date). The PREVIOUS FY is the older comparative-year column or the 'Preceding previous year' column of Form 3CD — do not swap them. A PREVIOUS FY value may ONLY come from a column or line that is explicitly labelled as the previous / comparative year (or an opening balance 'By Balance b/d' for Capital). If the document shows only one year, leave every PREVIOUS FY field blank.\n\n"
      + "SCANNED (OCR) TEXT WARNING: OCR often glues two neighbouring amounts into one string, e.g. '339,500.8610,161,362.02' is really two amounts '339,500.86' and '10,161,362.02' (each amount ends after exactly 2 decimal digits). Split such strings into their separate amounts and assign each to its own line item for the SAME year — never treat the second glued amount as the previous-year value. OCR can also merge two LABELS into one line (e.g. 'GST RECEIVABLE TDS & TCS' next to two glued amounts) — that is two separate items, and BOTH amounts must be counted.\n\n"
      + "Copy every amount exactly as printed in the document's own unit — do NOT convert to Crores or Lakhs yourself (the system converts units). If a figure genuinely cannot be found anywhere in the document under any of its synonyms, leave it blank rather than guessing, and never write 0 for a figure that is simply not shown. Do NOT calculate any ratios, percentages or derived figures — only extract the reported numbers exactly as they appear (the only addition allowed is totalling Cash & Bank or Other Current Assets lines when the document prints no total for them).",
  },
  {
    id: "custom", label: "Custom", icon: "sliders",
    doc_fields: [], row_fields: [], has_rows: true, row_label: "Rows",
    user_request: "",
  },
];

const FIELD_TYPES = [
  { value: "text", label: "Text", color: "rgba(255,255,255,0.5)" },
  { value: "number", label: "Number", color: "#2563eb" },
  { value: "date", label: "Date", color: "var(--pa-d)" },
  { value: "currency", label: "Currency", color: "#d97706" },
  { value: "yesno", label: "Yes/No", color: "var(--pa)" },
];

function typeColor(t) { return FIELD_TYPES.find(f => f.value === t)?.color || "#6b7280"; }

function rowConfidence(row, keys) {
  if (!keys.length) return 1;
  const filled = keys.filter(k => row[k] !== "" && row[k] != null).length;
  return filled / keys.length;
}

function toCSV(rows, cols) {
  const header = cols.map(c => `"${c.label}"`).join(",");
  const body = rows.map(r => cols.map(c => `"${(r[c.key] ?? "").toString().replace(/"/g, '""')}"`).join(",")).join("\n");
  return header + "\n" + body;
}

// ─── Sub-components ──────────────────────────────────────────────────────────
function FieldChip({ field, onRemove }) {
  const color = typeColor(field.type);
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 5, padding: "4px 10px 4px 8px", background: `color-mix(in srgb, ${color} 7%, transparent)`, border: `1px solid color-mix(in srgb, ${color} 19%, transparent)`, borderRadius: 99, fontSize: 12, fontWeight: 500, color }}>
      <span style={{ maxWidth: 130, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{field.label}</span>
      <span style={{ fontSize: 9, opacity: 0.6, background: `color-mix(in srgb, ${color} 13%, transparent)`, borderRadius: 4, padding: "1px 4px", textTransform: "uppercase" }}>{field.type}</span>
      {onRemove && (
        <button onClick={onRemove} style={{ background: "none", border: "none", cursor: "pointer", color, fontSize: 13, padding: "0 0 0 2px", lineHeight: 1, opacity: 0.6 }}
          onMouseEnter={e => e.currentTarget.style.opacity = 1} onMouseLeave={e => e.currentTarget.style.opacity = 0.6}>×</button>
      )}
    </div>
  );
}

function AddFieldInline({ onAdd, placeholder = "Field name…" }) {
  const [label, setLabel] = useState("");
  const [type, setType] = useState("text");
  const [open, setOpen] = useState(false);
  const composingRef = useRef(false);
  if (!open) return (
    <button onClick={() => setOpen(true)}
      style={{ display: "flex", alignItems: "center", gap: 5, padding: "4px 10px", background: "transparent", border: "1px dashed #d1d5db", borderRadius: 99, fontSize: 12, color: "rgba(255,255,255,0.45)", cursor: "pointer" }}
      onMouseEnter={e => { e.currentTarget.style.borderColor = "var(--pa)"; e.currentTarget.style.color = "var(--pa)"; }}
      onMouseLeave={e => { e.currentTarget.style.borderColor = "rgba(255,255,255,0.22)"; e.currentTarget.style.color = "rgba(255,255,255,0.45)"; }}>
      + Add field
    </button>
  );
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
      <input autoFocus value={label} onChange={e => setLabel(e.target.value)} placeholder={placeholder}
        onCompositionStart={() => { composingRef.current = true; }}
        onCompositionEnd={() => { composingRef.current = false; }}
        onKeyDown={e => {
          if (e.key === "Enter" && !composingRef.current && label.trim()) {
            onAdd({ key: label.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_"), label: label.trim(), type });
            setLabel(""); setOpen(false);
          }
          if (e.key === "Escape") { setOpen(false); setLabel(""); }
        }}
        style={{ padding: "4px 10px", border: "1px solid var(--pa)", borderRadius: 8, fontSize: 12, outline: "none", width: 140, color: "#fff" }} />
      <select value={type} onChange={e => setType(e.target.value)}
        style={{ padding: "4px 6px", border: "1px solid rgba(255,255,255,0.1)", borderRadius: 8, fontSize: 11, color: "rgba(255,255,255,0.85)", background: "rgba(255,255,255,0.07)" }}>
        {FIELD_TYPES.map(t => <option key={t.value} value={t.value}>{t.label}</option>)}
      </select>
      <button onClick={() => { if (label.trim()) { onAdd({ key: label.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_"), label: label.trim(), type }); } setLabel(""); setOpen(false); }}
        style={{ padding: "4px 12px", background: "var(--pa)", color: "#fff", border: "none", borderRadius: 8, fontSize: 12, cursor: "pointer", fontWeight: 600 }}>Add</button>
      <button onClick={() => { setOpen(false); setLabel(""); }}
        style={{ padding: "4px 8px", background: "none", border: "none", fontSize: 12, color: "rgba(255,255,255,0.45)", cursor: "pointer" }}>Cancel</button>
    </div>
  );
}

function ResultsTable({ rows, displayCols, onDownloadExcel, onDownloadCSV, onDownloadJSON, loading }) {
  const [filter, setFilter] = useState("all");
  const sources = [...new Set(rows.map(r => r._source || "Unknown"))];
  const filtered = filter === "all" ? rows : rows.filter(r => (r._source || "Unknown") === filter);
  const keys = displayCols.map(c => c.key);

  if (!rows.length) return (
    <div style={{ flex: 1, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: 12, padding: 40, color: "rgba(255,255,255,0.45)" }}>
      <Icon name="clipboard" size={44} strokeWidth={1.4} />
      <p style={{ fontSize: 14, fontWeight: 500, margin: 0 }}>No data extracted yet</p>
      <p style={{ fontSize: 13, margin: 0, textAlign: "center" }}>Configure your fields and click Extract</p>
    </div>
  );

  const high = rows.filter(r => rowConfidence(r, keys) >= 0.75).length;
  const med  = rows.filter(r => { const c = rowConfidence(r, keys); return c >= 0.4 && c < 0.75; }).length;
  const low  = rows.filter(r => rowConfidence(r, keys) < 0.4).length;

  return (
    <div style={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" }}>
      <div style={{ padding: "14px 18px", borderBottom: "1px solid rgba(255,255,255,0.06)", display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
        <div>
          <p style={{ fontSize: 14, fontWeight: 700, color: "#fff", margin: 0 }}>{rows.length} rows extracted</p>
          <div style={{ display: "flex", gap: 10, marginTop: 3 }}>
            <span style={{ fontSize: 11, color: "#16a34a", fontWeight: 600 }}>● {high} high</span>
            <span style={{ fontSize: 11, color: "#d97706", fontWeight: 600 }}>● {med} medium</span>
            {low > 0 && <span style={{ fontSize: 11, color: "#ef4444", fontWeight: 600 }}>● {low} low confidence</span>}
          </div>
        </div>
        <div style={{ display: "flex", gap: 6 }}>
          {[
            { label: "Excel", action: onDownloadExcel, bg: "var(--pa)" },
            { label: "CSV", action: onDownloadCSV, bg: "#3b82f6" },
            { label: "JSON", action: onDownloadJSON, bg: "var(--pa)" },
          ].map(b => (
            <button key={b.label} onClick={b.action} disabled={loading}
              style={{ padding: "6px 14px", background: b.bg, color: "#fff", border: "none", borderRadius: 8, fontSize: 12, fontWeight: 600, cursor: "pointer", opacity: loading ? 0.6 : 1 }}>
              ↓ {b.label}
            </button>
          ))}
        </div>
      </div>

      {sources.length > 1 && (
        <div style={{ display: "flex", gap: 0, borderBottom: "1px solid rgba(255,255,255,0.06)", overflowX: "auto", padding: "0 14px", flexShrink: 0 }}>
          {[["all", `All (${rows.length})`], ...sources.map(s => [s, `${s} (${rows.filter(r => (r._source || "Unknown") === s).length})`])].map(([val, lbl]) => (
            <button key={val} onClick={() => setFilter(val)}
              style={{ padding: "8px 14px", fontSize: 11.5, fontWeight: 600, border: "none", background: "none", cursor: "pointer", color: filter === val ? "var(--pa)" : "rgba(255,255,255,0.45)", borderBottom: filter === val ? "2px solid var(--pa)" : "2px solid transparent", whiteSpace: "nowrap", flexShrink: 0 }}>
              {lbl}
            </button>
          ))}
        </div>
      )}

      <div style={{ flex: 1, overflowY: "auto", overflowX: "auto" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
          <thead>
            <tr style={{ background: "rgba(255,255,255,0.04)", position: "sticky", top: 0, zIndex: 1 }}>
              {displayCols.map(c => (
                <th key={c.key} style={{ padding: "9px 14px", textAlign: "left", fontWeight: 600, color: "rgba(255,255,255,0.85)", borderBottom: "1px solid #e5e7eb", whiteSpace: "nowrap", fontSize: 11.5 }}>
                  <span style={{ color: typeColor(c.type), marginRight: 4, fontSize: 9 }}>■</span>{c.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {filtered.map((row, i) => {
              // Every row renders identically now (dark background, white
              // text) regardless of extraction confidence -- confidence is
              // still visible via the High/Medium/Low counts above the
              // table, it just no longer changes each row's own look.
              return (
                <tr key={i} style={{ borderBottom: "1px solid rgba(255,255,255,0.06)", background: "transparent" }}
                  onMouseEnter={e => e.currentTarget.style.background = "rgba(255,255,255,0.03)"}
                  onMouseLeave={e => e.currentTarget.style.background = "transparent"}>
                  {displayCols.map(c => (
                    <td key={c.key} style={{ padding: "8px 14px", color: row[c.key] ? "rgba(255,255,255,0.92)" : "rgba(255,255,255,0.3)", whiteSpace: "nowrap", maxWidth: 240, overflow: "hidden", textOverflow: "ellipsis" }}>
                      {row[c.key] ?? "—"}
                    </td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// ─── Main Page ────────────────────────────────────────────────────────────────
export default function PDFExtractorPage() {
  const {
    files, setFiles,
    activeTemplate, docFields, setDocFields, rowFields, setRowFields,
    hasRows, setHasRows, rowLabel, setRowLabel,
    nlText, setNlText, nlLoading, suggestLoading,
    phase, progress, progressLabel, previewRows, rows, error, setError, warnings,
    elapsedSeconds, statusHint,
    applyTemplate, handleNLParse, handleAISuggest,
    runExtraction, handleDownloadExcel, handleClear,
  } = usePDFExtractor();

  const [dragging, setDragging] = useState(false);
  const fileInputRef = useRef(null);
  const nlComposingRef = useRef(false);

  // Case-insensitive — "Invoice.PDF" was previously dropped silently, so the
  // upload looked like it did nothing at all.
  const addPdfs = useCallback((list) => {
    const all = Array.from(list || []);
    const pdfs = all.filter(f => f.name.toLowerCase().endsWith(".pdf") || f.type === "application/pdf");
    if (all.length > pdfs.length) setError(`Skipped ${all.length - pdfs.length} non-PDF file(s) — only PDFs are supported.`);
    else setError("");
    if (pdfs.length) setFiles(p => [...p, ...pdfs]);
  }, [setFiles, setError]);

  const onDrop = useCallback((e) => {
    e.preventDefault(); setDragging(false);
    addPdfs(e.dataTransfer.files);
  }, [addPdfs]);

  // Reset the input so re-selecting the same file (e.g. after removing it) fires onChange again
  const onFileChange = (e) => { addPdfs(e.target.files); e.target.value = ""; };
  const removeFile = (i) => setFiles(p => p.filter((_, idx) => idx !== i));

  const seenKeys = new Set();
  const displayCols = [...docFields, ...rowFields]
    .map(f => ({ ...f }))
    .filter(f => {
      if (seenKeys.has(f.key)) return false;
      seenKeys.add(f.key);
      return true;
    });
  const hasSchema = docFields.length > 0 || rowFields.length > 0;
  const busy = phase === "extracting" || phase === "previewing" || nlLoading || suggestLoading;
  const tableRows = phase === "done" ? rows : previewRows;

  function handleDownloadCSV() {
    if (!rows.length) return;
    const csv = toCSV(rows, displayCols);
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
    const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = "extracted_data.csv"; a.click();
  }

  function handleDownloadJSON() {
    if (!rows.length) return;
    const clean = rows.map(r => { const o = {}; displayCols.forEach(c => { o[c.key] = r[c.key] ?? ""; }); return o; });
    const blob = new Blob([JSON.stringify(clean, null, 2)], { type: "application/json" });
    const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = "extracted_data.json"; a.click();
  }

  return (
    <PageWrapper>
      <style>{`
        @keyframes slideIn{from{opacity:0;transform:translateX(-8px)}to{opacity:1;transform:translateX(0)}}
        @keyframes fadeUp{from{opacity:0;transform:translateY(12px)}to{opacity:1;transform:translateY(0)}}
        @keyframes spin{to{transform:rotate(360deg)}}
        .field-in{animation:slideIn .25s ease both}
        .row-in{animation:fadeUp .2s ease both}
        .drop-zone:hover{background:#f5f3ff !important;border-color:var(--pa) !important}
        .tpl-btn:hover{border-color:var(--pa) !important;color:var(--pa) !important;background:#f5f3ff !important}
        .extractor-grid { display: grid; grid-template-columns: 1fr; gap: 18px; align-items: start; }
        @media (min-width: 768px) { .extractor-grid { grid-template-columns: 360px 1fr; } }
      `}</style>

      <div style={{ marginBottom: 22 }}>
        <p style={{ color: "var(--pa)", fontSize: 11, fontWeight: 600, letterSpacing: ".1em", textTransform: "uppercase", marginBottom: 5 }}>Document Intelligence</p>
        <h1 style={{ fontSize: 26, fontWeight: 800, color: "#fff", margin: 0, letterSpacing: "-0.02em" }}>Universal PDF Extractor</h1>
        <p style={{ fontSize: 13, color: "rgba(255,255,255,0.45)", marginTop: 4 }}>
          Extract any data from any PDF — define what you need, AI does the rest.
          {phase === "extracting" && <span style={{ color: "var(--pa)", fontWeight: 600, marginLeft: 8 }}>Running in background — you can switch pages freely.</span>}
        </p>
      </div>

      <div className="extractor-grid">

        {/* ── Left panel ─────────────────────────────────────────────── */}
        <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>

          {/* 1. Upload */}
          <div style={{ background: "rgba(255,255,255,0.07)", borderRadius: 14, border: "1px solid rgba(255,255,255,0.1)", padding: 18 }}>
            <p style={{ fontSize: 11, fontWeight: 700, color: "var(--pa)", textTransform: "uppercase", letterSpacing: ".1em", marginBottom: 12 }}>① Upload PDFs</p>
            <div className="drop-zone" onDragOver={e => { e.preventDefault(); setDragging(true); }} onDragLeave={() => setDragging(false)} onDrop={onDrop} onClick={() => fileInputRef.current?.click()}
              style={{ border: `2px dashed ${dragging ? "var(--pa)" : "rgba(255,255,255,0.14)"}`, borderRadius: 10, padding: "22px 16px", textAlign: "center", cursor: "pointer", background: dragging ? "rgba(var(--pa-rgb),0.1)" : "rgba(255,255,255,0.04)", transition: "all .2s" }}>
              <div style={{ display: "flex", justifyContent: "center", color: "var(--pa)", marginBottom: 6 }}><Icon name="upload" size={28} /></div>
              <p style={{ fontSize: 13, fontWeight: 600, color: "rgba(255,255,255,0.85)", margin: 0 }}>Drop PDFs here</p>
              <p style={{ fontSize: 11.5, color: "rgba(255,255,255,0.45)", margin: "3px 0 0" }}>Multiple files · or <span style={{ color: "var(--pa)", fontWeight: 500 }}>browse</span></p>
              <input ref={fileInputRef} type="file" multiple accept=".pdf" style={{ display: "none" }} onChange={onFileChange} />
            </div>

            {files.length > 0 && (
              <div style={{ marginTop: 10, display: "flex", flexDirection: "column", gap: 5 }}>
                {files.map((f, i) => (
                  <div key={i} className="field-in" style={{ display: "flex", alignItems: "center", justifyContent: "space-between", padding: "7px 10px", background: "rgba(var(--pa-rgb),0.1)", borderRadius: 8, border: "1px solid rgba(var(--pa-rgb),0.2)" }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 7 }}>
                      <span style={{ display: "flex", color: "var(--pa)" }}><Icon name="file" size={15} /></span>
                      <div>
                        <p style={{ fontSize: 11.5, fontWeight: 600, color: "rgba(255,255,255,0.85)", margin: 0, maxWidth: 200, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{f.name}</p>
                        <p style={{ fontSize: 10.5, color: "rgba(255,255,255,0.45)", margin: 0 }}>{(f.size / 1024).toFixed(1)} KB</p>
                      </div>
                    </div>
                    {!busy && <button onClick={() => removeFile(i)} style={{ background: "none", border: "none", color: "rgba(255,255,255,0.45)", cursor: "pointer", fontSize: 15, padding: "0 2px" }}>✕</button>}
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* 2. Configure */}
          <div style={{ background: "rgba(255,255,255,0.07)", borderRadius: 14, border: "1px solid rgba(255,255,255,0.1)", padding: 18 }}>
            <p style={{ fontSize: 11, fontWeight: 700, color: "var(--pa)", textTransform: "uppercase", letterSpacing: ".1em", marginBottom: 12 }}>② What to Extract</p>

            <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 14 }}>
              {TEMPLATES.map(t => (
                <button key={t.id} className="tpl-btn" onClick={() => applyTemplate(t)}
                  style={{ padding: "5px 12px", fontSize: 12, fontWeight: 600, border: `1px solid ${activeTemplate === t.id ? "var(--pa)" : "rgba(255,255,255,0.14)"}`, borderRadius: 99, background: activeTemplate === t.id ? "rgba(var(--pa-rgb),0.15)" : "rgba(255,255,255,0.06)", color: activeTemplate === t.id ? "var(--pa-xl)" : "rgba(255,255,255,0.78)", cursor: "pointer", display: "flex", alignItems: "center", gap: 4, transition: "all .15s" }}>
                  <Icon name={t.icon} size={13} /> {t.label}
                </button>
              ))}
            </div>

            <div style={{ marginBottom: 10 }}>
              <p style={{ fontSize: 11, fontWeight: 600, color: "rgba(255,255,255,0.5)", marginBottom: 6 }}>Or describe in plain words:</p>
              <div style={{ display: "flex", gap: 6 }}>
                <input value={nlText} onChange={e => setNlText(e.target.value)}
                  onCompositionStart={() => { nlComposingRef.current = true; }}
                  onCompositionEnd={() => { nlComposingRef.current = false; }}
                  onKeyDown={e => { if (e.key === "Enter" && !nlComposingRef.current && !nlLoading) handleNLParse(); }}
                  placeholder="e.g. vendor name, invoice date, all line items with price…"
                  style={{ flex: 1, padding: "8px 12px", border: "1px solid rgba(255,255,255,0.1)", borderRadius: 8, fontSize: 12.5, outline: "none", color: "#fff", background: "rgba(255,255,255,0.04)" }} />
                <button onClick={handleNLParse} disabled={!nlText.trim() || nlLoading}
                  style={{ padding: "8px 14px", background: !nlText.trim() || nlLoading ? "rgba(255,255,255,0.06)" : "var(--pa)", color: !nlText.trim() || nlLoading ? "rgba(255,255,255,0.45)" : "#fff", border: "none", borderRadius: 8, fontSize: 12, fontWeight: 600, cursor: !nlText.trim() || nlLoading ? "not-allowed" : "pointer" }}>
                  {nlLoading ? "…" : "→"}
                </button>
              </div>
            </div>

            <button onClick={handleAISuggest} disabled={!files.length || suggestLoading}
              style={{ width: "100%", padding: "8px 14px", background: !files.length || suggestLoading ? "rgba(255,255,255,0.04)" : "rgba(var(--pa-rgb),0.12)", border: `1px solid ${!files.length ? "rgba(255,255,255,0.14)" : "rgba(var(--pa-rgb),0.4)"}`, borderRadius: 8, fontSize: 12.5, fontWeight: 600, color: !files.length || suggestLoading ? "rgba(255,255,255,0.45)" : "var(--pa)", cursor: !files.length || suggestLoading ? "not-allowed" : "pointer", display: "flex", alignItems: "center", justifyContent: "center", gap: 6 }}>
              {suggestLoading
                ? <><span style={{ display: "inline-block", width: 12, height: 12, border: "2px solid var(--pa)", borderTopColor: "transparent", borderRadius: "50%", animation: "spin 0.7s linear infinite" }} /> Scanning PDF…</>
                : <><span>✦</span> AI Suggest Fields from PDF</>}
            </button>
            {error && !hasSchema && (
              <p style={{ color: "#ef4444", fontSize: 12, background: "rgba(239,68,68,0.15)", padding: "8px 12px", borderRadius: 8, margin: "4px 0 0" }}>{error}</p>
            )}
          </div>

          {/* 3. Fields */}
          {hasSchema && (
            <div style={{ background: "rgba(255,255,255,0.07)", borderRadius: 14, border: "1px solid rgba(255,255,255,0.1)", padding: 18, animation: "fadeUp .25s ease" }}>
              <p style={{ fontSize: 11, fontWeight: 700, color: "var(--pa)", textTransform: "uppercase", letterSpacing: ".1em", marginBottom: 14 }}>③ Fields</p>

              <div style={{ marginBottom: 16 }}>
                <p style={{ fontSize: 12, fontWeight: 600, color: "rgba(255,255,255,0.85)", margin: "0 0 8px" }}>
                  Document-level <span style={{ color: "rgba(255,255,255,0.45)", fontWeight: 400 }}>(one value per file)</span>
                </p>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                  {docFields.map((f, i) => (
                    <div key={i} className="field-in">
                      <FieldChip field={f} onRemove={() => setDocFields(p => p.filter((_, idx) => idx !== i))} />
                    </div>
                  ))}
                  <AddFieldInline onAdd={f => setDocFields(p => [...p, f])} placeholder="e.g. Vendor Name…" />
                </div>
              </div>

              <div>
                <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8 }}>
                  <label style={{ display: "flex", alignItems: "center", gap: 5, fontSize: 12, fontWeight: 600, color: "rgba(255,255,255,0.85)", cursor: "pointer" }}>
                    <input type="checkbox" checked={hasRows} onChange={e => setHasRows(e.target.checked)} style={{ accentColor: "var(--pa)" }} />
                    Row-level <span style={{ color: "rgba(255,255,255,0.45)", fontWeight: 400 }}>(repeating entries)</span>
                  </label>
                  {hasRows && (
                    <input value={rowLabel} onChange={e => setRowLabel(e.target.value)} placeholder="Label…"
                      style={{ padding: "2px 8px", border: "1px solid rgba(255,255,255,0.1)", borderRadius: 6, fontSize: 11, color: "rgba(255,255,255,0.85)", width: 90 }} />
                  )}
                </div>
                {hasRows && (
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                    {rowFields.map((f, i) => (
                      <div key={i} className="field-in">
                        <FieldChip field={f} onRemove={() => setRowFields(p => p.filter((_, idx) => idx !== i))} />
                      </div>
                    ))}
                    <AddFieldInline onAdd={f => setRowFields(p => [...p, f])} placeholder="e.g. Product Name…" />
                  </div>
                )}
              </div>

              <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginTop: 14, paddingTop: 12, borderTop: "1px solid rgba(255,255,255,0.06)" }}>
                {FIELD_TYPES.map(t => (
                  <span key={t.value} style={{ fontSize: 10.5, color: t.color, display: "flex", alignItems: "center", gap: 3 }}>
                    <span style={{ background: t.color, width: 7, height: 7, borderRadius: 2, display: "inline-block" }} /> {t.label}
                  </span>
                ))}
              </div>
            </div>
          )}

          {/* 4. Actions */}
          {hasSchema && files.length > 0 && (
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {(phase === "extracting" || phase === "previewing") && (
                <div style={{ background: "rgba(255,255,255,0.07)", borderRadius: 10, border: "1px solid rgba(255,255,255,0.1)", padding: "12px 16px" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6, gap: 8 }}>
                    <span style={{ fontSize: 12, color: "var(--pa)", fontWeight: 600, display: "flex", alignItems: "center", gap: 6 }}>
                      <span style={{ width: 7, height: 7, borderRadius: "50%", background: "var(--pa)", flexShrink: 0, animation: "pex-pulse 1.1s ease-in-out infinite" }} />
                      {progressLabel || (phase === "previewing" ? "Generating preview…" : "Extracting…")}
                    </span>
                    <span style={{ fontSize: 12, color: "rgba(255,255,255,0.7)", fontVariantNumeric: "tabular-nums", flexShrink: 0 }}>
                      ⏱ {Math.floor(elapsedSeconds / 60)}m {String(elapsedSeconds % 60).padStart(2, "0")}s
                    </span>
                    <span style={{ fontSize: 12, color: "rgba(255,255,255,0.45)", flexShrink: 0 }}>{progress}%</span>
                  </div>
                  <div style={{ height: 5, background: "#ede9fe", borderRadius: 99, overflow: "hidden" }}>
                    <div style={{ height: "100%", background: "linear-gradient(90deg,var(--pa),var(--pa-dd))", borderRadius: 99, width: `${progress}%`, transition: "width .3s ease" }} />
                  </div>
                  {statusHint && (
                    <p style={{ fontSize: 11.5, color: "#fbbf24", margin: "8px 0 0", fontWeight: 500 }}>{statusHint}</p>
                  )}
                  {phase === "extracting" && (
                    <p style={{ fontSize: 11, color: "rgba(255,255,255,0.45)", margin: "6px 0 0" }}>You can navigate to other pages — extraction continues in background.</p>
                  )}
                  <style>{`@keyframes pex-pulse{0%,100%{opacity:1;transform:scale(1)}50%{opacity:.4;transform:scale(.7)}}`}</style>
                </div>
              )}
              {error && <p style={{ color: "#ef4444", fontSize: 12, background: "rgba(239,68,68,0.15)", padding: "8px 12px", borderRadius: 8, margin: 0 }}>{error}</p>}
              {warnings?.length > 0 && (
                <div style={{ color: "#fbbf24", fontSize: 12, background: "rgba(245,158,11,0.15)", padding: "8px 12px", borderRadius: 8, margin: 0 }}>
                  {warnings.map((w, i) => <div key={i}>⚠ {w}</div>)}
                </div>
              )}
              <div style={{ display: "flex", gap: 8 }}>
                <button onClick={() => runExtraction(true)} disabled={busy}
                  style={{ flex: 1, height: 40, background: busy ? "rgba(255,255,255,0.06)" : "rgba(var(--pa-rgb),0.12)", color: busy ? "rgba(255,255,255,0.45)" : "var(--pa)", border: "1px solid rgba(var(--pa-rgb),0.2)", borderRadius: 10, fontSize: 13, fontWeight: 600, cursor: busy ? "not-allowed" : "pointer" }}>
                  {phase === "previewing" ? "Previewing…" : "Preview"}
                </button>
                <button onClick={() => runExtraction(false)} disabled={busy}
                  style={{ flex: 2, height: 40, background: busy ? "rgba(255,255,255,0.14)" : "linear-gradient(135deg,var(--pa),var(--pa-dd))", color: busy ? "rgba(255,255,255,0.45)" : "#fff", border: "none", borderRadius: 10, fontSize: 13, fontWeight: 700, cursor: busy ? "not-allowed" : "pointer", boxShadow: busy ? "none" : "0 2px 12px rgba(var(--pa-rgb),0.3)" }}>
                  {phase === "extracting" ? "Extracting…" : `Extract ${files.length > 1 ? `${files.length} Files` : "PDF"}`}
                </button>
              </div>
              {(phase === "done" || previewRows.length > 0) && !busy && (
                <button onClick={handleClear} style={{ height: 36, background: "none", border: "1px solid rgba(255,255,255,0.1)", borderRadius: 10, fontSize: 13, color: "rgba(255,255,255,0.5)", cursor: "pointer" }}>
                  ↺ Start over
                </button>
              )}
            </div>
          )}
        </div>

        {/* ── Right panel ────────────────────────────────────────────── */}
        <div style={{ background: "rgba(255,255,255,0.07)", borderRadius: 14, border: "1px solid rgba(255,255,255,0.1)", display: "flex", flexDirection: "column", overflow: "hidden", minHeight: 480 }}>
          <div style={{ padding: "14px 18px", borderBottom: "1px solid rgba(255,255,255,0.06)", display: "flex", alignItems: "center", justifyContent: "space-between" }}>
            <div>
              <p style={{ fontSize: 14, fontWeight: 700, color: "#fff", margin: 0 }}>
                {phase === "done" ? "Extracted Data" : previewRows.length > 0 ? "Preview — first file" : "Results"}
              </p>
              <p style={{ fontSize: 12, color: "rgba(255,255,255,0.45)", margin: "2px 0 0" }}>
                {phase === "extracting"
                  ? `${rows.length} rows so far… extracting ${files.length} file${files.length !== 1 ? "s" : ""}`
                  : phase === "done"
                  ? `${rows.length} row${rows.length !== 1 ? "s" : ""} from ${files.length} file${files.length !== 1 ? "s" : ""}`
                  : previewRows.length > 0
                  ? `${previewRows.length} row${previewRows.length !== 1 ? "s" : ""} — looks right? Click Extract All`
                  : "Extracted rows will appear here"}
              </p>
            </div>
            {previewRows.length > 0 && phase !== "done" && !busy && (
              <button onClick={() => runExtraction(false)}
                style={{ padding: "6px 16px", background: "linear-gradient(135deg,var(--pa),var(--pa-dd))", color: "#fff", border: "none", borderRadius: 8, fontSize: 12.5, fontWeight: 700, cursor: "pointer", boxShadow: "0 2px 8px rgba(var(--pa-rgb),0.25)" }}>
                Looks good — Extract All 
              </button>
            )}
          </div>

          {tableRows.length > 0 && (
            <div style={{ display: "flex", gap: 16, padding: "8px 18px", background: "rgba(255,255,255,0.04)", borderBottom: "1px solid rgba(255,255,255,0.06)", fontSize: 11 }}>
              <span style={{ color: "rgba(255,255,255,0.85)", fontWeight: 600 }}>Confidence:</span>
              <span style={{ color: "#16a34a" }}>● High (&gt;75% fields filled)</span>
              <span style={{ color: "#d97706" }}>● Medium (40–75%)</span>
              <span style={{ color: "#ef4444" }}>● Low (&lt;40%)</span>
            </div>
          )}

          <ResultsTable
            rows={tableRows}
            displayCols={displayCols}
            onDownloadExcel={() => handleDownloadExcel(displayCols)}
            onDownloadCSV={handleDownloadCSV}
            onDownloadJSON={handleDownloadJSON}
            loading={busy}
          />
        </div>
      </div>
    </PageWrapper>
  );
}
