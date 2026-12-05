/**
 * MaRa mark: an "M" drawn as a merge graph. Two branches come down into a merge
 * commit (green: the pipeline is fixed). It sits on the same dark tile as the
 * primary color.
 *
 * The geometry is on a 32×32 grid and is shared by the sidebar, `app/icon.svg`
 * (browser tab) and `app/apple-icon.tsx`: if you change it here, change it there too.
 */
export const MARA_TILE = "#18181b";
export const MARA_INK = "#fafafa";
export const MARA_ACCENT = "#34d399";

export function MaraLogo({ size = 32, className }: { size?: number; className?: string }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      className={className}
      aria-hidden="true"
    >
      <rect width="32" height="32" rx="8" fill={MARA_TILE} />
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
  );
}
