// Pages given per user from Admin → All Users → Access (backend services/page_access.py, GET /api/access/me).
// Pages not listed here are open to every signed-in user. The backend and middleware.js enforce it;
// this only decides what the sidebar / Universe show.
export const PAGE_ACCESS_IDS = {
  "/dashboard/sales": "sales",
  "/dashboard/my-files": "my-files",
  "/dashboard/invoice-extractor": "pdf-extractor",
  "/dashboard/po-tracker": "inventory-hub",
};
export const PAGE_NAMES = {
  sales: "Sales Intelligence", "my-files": "My Files", "pdf-extractor": "PDF Extractor", "inventory-hub": "Inventory Hub",
};

export function canOpen(access, path) {
  const id = PAGE_ACCESS_IDS[path];
  if (!id) return true;
  if (!access) return false;               // still loading: hide rather than flash
  if (access.all) return true;
  return id === "sales" ? !!access.sales : (access.pages || []).includes(id);
}
