"use client";
export default function PageWrapper({ children }) {
  return (
    <div style={{ animation: "fadeUp 0.4s ease both", flex: 1, display: "flex", flexDirection: "column", minHeight: 0 }}>
      <style>{`
        @keyframes fadeUp {
          from { opacity: 0; transform: translateY(12px); }
          to   { opacity: 1; transform: translateY(0); }
        }
      `}</style>
      {children}
    </div>
  );
}