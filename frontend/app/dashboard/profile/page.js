"use client";
import { Icon } from "@/lib/agentUi";
import { useSession } from "next-auth/react";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { UserAvatar } from "@/components/Avatar";
import AvatarPicker from "@/components/AvatarPicker";

const FULL_ACCESS_ROLES = ["admin", "manager", "MD", "developer", "tester"];

export default function ProfilePage() {
  const { data: session, status } = useSession();
  const router = useRouter();
  const [pickerOpen, setPickerOpen] = useState(false);

  useEffect(() => {
    if (status === "unauthenticated") router.push("/");
  }, [status]);

  if (status === "loading" || !session) return (
    <div style={{ display: "flex", alignItems: "center", justifyContent: "center", height: "60vh" }}>
      <p style={{ color: "var(--app-text-muted)", fontSize: 14 }}>Loading profile...</p>
    </div>
  );

  const u = session.user;
  // full-access roles see every product/branch/category, so "0 assigned" would be misleading
  const fullAccess = FULL_ACCESS_ROLES.includes(u.role);

  return (
    <div style={{ maxWidth: 1100, margin: "0 auto", padding: "8px 16px", width: "100%", boxSizing: "border-box" }}>

      {/* Header */}
      <div style={{ marginBottom: 24 }}>
        <h1 style={{ fontSize: 22, fontWeight: 700, color: "var(--app-text)", margin: 0 }}>My Profile</h1>
        <p style={{ fontSize: 13, color: "var(--app-text-muted)", margin: "4px 0 0" }}>Your RP Tech employee information</p>
      </div>

      {/* Identity Card */}
      <div style={{ background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 14, padding: 24, marginBottom: 20, display: "flex", alignItems: "center", gap: 20, flexWrap: "wrap" }}>
        <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 8, flexShrink: 0 }}>
          <button onClick={() => setPickerOpen(true)} title="Change avatar"
            style={{ padding: 3, borderRadius: "50%", border: "none", cursor: "pointer", background: "linear-gradient(135deg,var(--pa),var(--pa-ddd))", boxShadow: "0 0 24px rgba(var(--pa-rgb),0.35)" }}>
            <UserAvatar live size={84} name={u.username || u.name} email={u.email} />
          </button>
          <button onClick={() => setPickerOpen(true)}
            style={{ fontSize: 11, fontWeight: 600, padding: "4px 10px", borderRadius: 99, cursor: "pointer", background: "rgba(var(--pa-rgb),0.15)", border: "1px solid rgba(var(--pa-rgb),0.4)", color: "var(--pa-xl)", fontFamily: "inherit" }}>
            ✎ Change avatar
          </button>
        </div>
        <div style={{ flex: "1 1 180px", minWidth: 0 }}>
          <p style={{ fontSize: 18, fontWeight: 700, color: "var(--app-text)", margin: 0, overflowWrap: "anywhere" }}>{u.username || u.name || "—"}</p>
          <p style={{ fontSize: 13, color: "var(--app-text-muted)", margin: "2px 0 0", overflowWrap: "anywhere" }}>{u.email}</p>
          <div style={{ display: "flex", gap: 8, marginTop: 8, flexWrap: "wrap" }}>
            <span style={{ fontSize: 11, fontWeight: 600, background: "var(--app-purple-light)", color: "var(--app-purple)", padding: "3px 10px", borderRadius: 99 }}>
              {(u.role || "employee").toUpperCase()}
            </span>
            {u.designation && (
              <span style={{ fontSize: 11, fontWeight: 600, background: "rgba(245,158,11,0.14)", color: "#fcd34d", padding: "3px 10px", borderRadius: 99 }}>
                {u.designation}
              </span>
            )}
            {u.company && (
              <span style={{ fontSize: 11, fontWeight: 600, background: "rgba(var(--pa-rgb),0.14)", color: "var(--pa-xl)", padding: "3px 10px", borderRadius: 99 }}>
                {u.company}
              </span>
            )}
          </div>
        </div>
        <div style={{ textAlign: "right", flexShrink: 0, minWidth: 0 }}>
          {u.userid && <p style={{ fontSize: 11, color: "var(--app-text-muted)", margin: 0 }}>User ID</p>}
          {u.userid && <p style={{ fontSize: 16, fontWeight: 700, color: "var(--app-text)", margin: "2px 0 0" }}>#{u.userid}</p>}
          {u.sapid && <p style={{ fontSize: 11, color: "var(--app-text-muted)", margin: "6px 0 0" }}>SAP ID: <span style={{ fontWeight: 600, color: "var(--app-text)" }}>{u.sapid}</span></p>}
        </div>
      </div>

      <AvatarPicker open={pickerOpen} onClose={() => setPickerOpen(false)} name={u.username || u.name} email={u.email} />

      {/* Stats Row */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(90px, 1fr))", gap: 14, marginBottom: 20 }}>
        {[
          { label: "Products", value: u.products?.length || (fullAccess ? "All" : 0), icon: "boxes" },
          { label: "Branches", value: u.branches?.length || (fullAccess ? "All" : 0), icon: "building" },
          { label: "Categories", value: u.mgrcodes?.length || (fullAccess ? "All" : 0), icon: "tag" },
        ].map(stat => (
          <div key={stat.label} style={{ background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 12, padding: "16px 20px", textAlign: "center" }}>
            <div style={{ display: "flex", justifyContent: "center", color: "var(--pa)" }}><Icon name={stat.icon} size={22} /></div>
            <p style={{ fontSize: 28, fontWeight: 700, color: "var(--app-purple)", margin: "4px 0 2px" }}>{stat.value}</p>
            <p style={{ fontSize: 12, color: "var(--app-text-muted)", margin: 0 }}>{stat.label}</p>
          </div>
        ))}
      </div>

      {/* Branches */}
      {u.branches?.length > 0 && (
        <div style={{ background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 14, padding: 20, marginBottom: 20 }}>
          <p style={{ fontSize: 14, fontWeight: 600, color: "var(--app-text)", margin: "0 0 12px", display: "flex", alignItems: "center", gap: 8 }}><Icon name="building" size={16} style={{ color: "var(--pa)" }} />Assigned Branches</p>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
            {u.branches.map(branch => (
              <span key={branch} style={{ fontSize: 12, fontWeight: 500, background: "var(--app-purple-light)", color: "var(--app-purple)", padding: "5px 12px", borderRadius: 8, border: "1px solid var(--app-purple-border)" }}>
                {branch}
              </span>
            ))}
          </div>
        </div>
      )}

      {/* Products */}
      {u.products?.length > 0 && (
        <div style={{ background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 14, padding: 20, marginBottom: 20 }}>
          <p style={{ fontSize: 14, fontWeight: 600, color: "var(--app-text)", margin: "0 0 12px", display: "flex", alignItems: "center", gap: 8 }}><Icon name="boxes" size={16} style={{ color: "var(--pa)" }} />Product Assignments</p>
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {u.products.map((product, i) => (
              <div key={i} style={{ fontSize: 12, color: "var(--app-text)", padding: "8px 12px", background: "var(--app-bg)", borderRadius: 8, border: "1px solid var(--app-border)", overflowWrap: "anywhere" }}>
                {product}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Data Access Card */}
      <div style={{ background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 14, padding: 20, marginBottom: 20 }}>
        <p style={{ fontSize: 14, fontWeight: 600, color: "var(--app-text)", margin: "0 0 14px", display: "flex", alignItems: "center", gap: 8 }}><Icon name="lock" size={16} style={{ color: "var(--pa)" }} />Data Access</p>

        {/* Access level badge */}
        <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 14, flexWrap: "wrap" }}>
          <span style={{ fontSize: 12, color: "var(--app-text-muted)", fontWeight: 500 }}>Access Level:</span>
          {FULL_ACCESS_ROLES.includes(u.role) ? (
            <span style={{ fontSize: 12, fontWeight: 700, background: "rgba(245,158,11,0.14)", color: "#fcd34d", padding: "4px 12px", borderRadius: 99, border: "1px solid rgba(245,158,11,0.35)" }}>
              Full Access — All Brands & Data
            </span>
          ) : (
            <span style={{ fontSize: 12, fontWeight: 700, background: "rgba(var(--pa-rgb),0.14)", color: "var(--pa-xl)", padding: "4px 12px", borderRadius: 99, border: "1px solid rgba(var(--pa-rgb),0.35)" }}>
              Restricted — Brand Filtered
            </span>
          )}
        </div>

        {/* Assigned brands */}
        <div>
          <p style={{ fontSize: 12, color: "var(--app-text-muted)", fontWeight: 500, margin: "0 0 8px" }}>Assigned Brands:</p>
          {FULL_ACCESS_ROLES.includes(u.role) ? (
            <p style={{ fontSize: 12, color: "var(--app-text-muted)", margin: 0, fontStyle: "italic" }}>
              All brands visible (no restriction applied)
            </p>
          ) : u.brands?.length > 0 ? (
            <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
              {u.brands.map(brand => (
                <span key={brand} style={{ fontSize: 12, fontWeight: 600, background: "rgba(56,189,248,0.14)", color: "#7dd3fc", padding: "4px 12px", borderRadius: 8, border: "1px solid rgba(56,189,248,0.35)" }}>
                  {brand}
                </span>
              ))}
            </div>
          ) : (
            <p style={{ fontSize: 12, color: "var(--app-text-muted)", margin: 0, fontStyle: "italic" }}>
              No brands assigned — contact admin
            </p>
          )}
        </div>
      </div>

      {/* No profile data fallback */}
      {!u.userid && !fullAccess && (
        <div style={{ background: "var(--app-card)", border: "1px solid var(--app-border)", borderRadius: 14, padding: 32, textAlign: "center" }}>
          <div style={{ display: "flex", justifyContent: "center", color: "var(--app-text-muted)" }}><Icon name="user" size={30} /></div>
          <p style={{ fontSize: 14, color: "var(--app-text-muted)", margin: "8px 0 0" }}>Your RP Tech employee record isn't linked to this account yet. Contact an admin to get it linked.</p>
        </div>
      )}

    </div>
  );
}
