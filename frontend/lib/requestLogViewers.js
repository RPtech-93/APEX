// Who may open the Request logs page (which DGX Spark served each model request).
// Keep in sync with REQUEST_LOG_VIEWERS in backend/services/request_log.py — the backend re-checks it.
export const REQUEST_LOG_VIEWERS = new Set([
  "jeetendra.dhakane@rptechindia.com",
  "prarthana.bhalerao@rptechindia.com",
]);

export const canViewRequestLogs = (email) => REQUEST_LOG_VIEWERS.has((email || "").trim().toLowerCase());
