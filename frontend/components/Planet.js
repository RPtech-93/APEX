"use client";

// A spinning planet built from the same green surface as the dashboard's background
// video (public/planet-texture.jpg is a seamless strip cut from that video). The
// texture scrolls sideways inside a circle and a radial shade on top makes it read
// as a sphere — so the logo, the orbit view and every feature planet look like the
// globe behind the UI.
export default function Planet({ size = 40, speed = 24, hue = 0, glow = 1, ring = false, className = "", style }) {
  const texW = size * 2.6; // texture strip width at this size (1024x400 source)
  return (
    <div
      className={`apex-planet ${className}`}
      style={{
        width: size, height: size, position: "relative", flexShrink: 0, borderRadius: "50%", isolation: "isolate",
        boxShadow: glow
          ? `0 0 ${size * 0.18 * glow}px rgba(74,222,128,${0.55 * glow}), 0 0 ${size * 0.5 * glow}px rgba(16,185,129,${0.25 * glow})`
          : undefined,
        ...style,
      }}
    >
      {/* the texture strip slides with a transform, and only while hovered: a logo spinning
          forever under the blurred glass sidebar redrew it every frame, on every page */}
      <div style={{ position: "absolute", inset: 0, borderRadius: "50%", overflow: "hidden", zIndex: 1, filter: hue ? `hue-rotate(${hue}deg) saturate(1.1)` : undefined }}>
        <div
          style={{
            position: "absolute", top: 0, left: 0, height: "100%", width: texW * 2,
            backgroundImage: "url(/planet-texture.jpg)",
            backgroundSize: `${texW}px ${size}px`,
            backgroundRepeat: "repeat-x",
            animation: `apexPlanetSpin ${speed}s linear infinite`,
            "--apex-tex-w": `${-texW}px`,
            willChange: "transform",
          }}
        />
      </div>
      {/* sphere shading: lit from top-left, terminator + glowing atmosphere rim */}
      <div
        style={{
          position: "absolute", inset: 0, borderRadius: "50%", pointerEvents: "none", zIndex: 2,
          background:
            "radial-gradient(circle at 32% 28%, rgba(255,255,255,0.22) 0%, rgba(255,255,255,0) 38%)," +
            "radial-gradient(circle at 38% 34%, rgba(0,0,0,0) 45%, rgba(0,12,6,0.55) 72%, rgba(0,8,4,0.85) 100%)",
          boxShadow: `inset 0 0 ${Math.max(2, size * 0.07)}px rgba(134,239,172,0.85), inset ${size * 0.04}px ${size * 0.04}px ${size * 0.12}px rgba(187,247,208,0.35)`,
        }}
      />
      {ring && [0, 3].map(z => (
        // back half sits behind the globe, front half (lower arc) crosses over it
        <div
          key={z}
          style={{
            position: "absolute", left: "-34%", right: "-34%", top: "36%", bottom: "36%", zIndex: z,
            borderRadius: "50%", border: `${Math.max(1, size * 0.035)}px solid rgba(134,239,172,0.6)`,
            transform: "rotate(-16deg)", pointerEvents: "none",
            ...(z ? { maskImage: "linear-gradient(180deg, transparent 50%, #000 50%)", WebkitMaskImage: "linear-gradient(180deg, transparent 50%, #000 50%)" } : {}),
          }}
        />
      ))}
      <style>{`@keyframes apexPlanetSpin { from { transform: translate3d(0,0,0); } to { transform: translate3d(var(--apex-tex-w),0,0); } } .apex-planet > div > div { animation-play-state: paused !important; } .apex-planet:hover > div > div { animation-play-state: running !important; } @media (prefers-reduced-motion: reduce) { .apex-planet * { animation: none !important; } }`}</style>
    </div>
  );
}
