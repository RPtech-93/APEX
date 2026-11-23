// Who sees the Utilities section (Parquet Converter) in the side menu and may open its page.
// Keep in sync with UTILITY_VIEWERS in backend/blueprints/access.py — the backend re-checks /parquet/*.
export const UTILITY_VIEWERS = new Set([
  "jeetendra.dhakane@rptechindia.com",
  "mridul.shangari@rptechindia.com",
  "prarthana.bhalerao@rptechindia.com",
]);

export const canUseUtilities = (email) => UTILITY_VIEWERS.has((email || "").trim().toLowerCase());
