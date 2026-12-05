import { ImageResponse } from "next/og";

import { MARA_ACCENT, MARA_INK, MARA_TILE } from "@/components/mara-logo";

export const size = { width: 180, height: 180 };
export const contentType = "image/png";

// iOS rounds the corners itself: full-bleed tile, mark from components/mara-logo.tsx.
export default function AppleIcon() {
  return new ImageResponse(
    (
      <div style={{ display: "flex", width: "100%", height: "100%", background: MARA_TILE }}>
        <svg width="180" height="180" viewBox="0 0 32 32" fill="none">
          <path
            d="M9.5 22.5V9.5l6.5 7 6.5-7v13"
            stroke={MARA_INK}
            strokeWidth="2.5"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
          <circle cx="9.5" cy="22.5" r="2.25" fill={MARA_INK} />
          <circle cx="22.5" cy="22.5" r="2.25" fill={MARA_INK} />
          <circle cx="16" cy="16.5" r="3" fill={MARA_ACCENT} stroke={MARA_TILE} strokeWidth="1.5" />
        </svg>
      </div>
    ),
    size,
  );
}
