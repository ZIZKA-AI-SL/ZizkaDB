import { colors } from "@/lib/design-tokens";

/** Brand colours for the public site: the same indigo as the product. */
export const BRAND = colors.accent; // #4f46e5, buttons and links
export const BRAND_DARK = "#4338ca"; // hover / gradient end
export const BRAND_LIGHT = "#a5b4fc"; // accents on the dark brand band
export const BRAND_PALE = "#e0e7ff";
export const BRAND_MUTED = "#3730a3"; // indigo text on white (AA)
export const BRAND_INK = colors.brand; // #1f1b52, hero band and footer
export const BRAND_SHADOW_TINT = "rgba(79,70,229,0.1)";

export const enterpriseNavLinkStyle = (active: boolean) =>
  ({
    fontSize: 13,
    fontWeight: 700,
    letterSpacing: 0.25,
    color: active ? "#fff" : BRAND_MUTED,
    textDecoration: "none",
    padding: "7px 14px",
    borderRadius: 8,
    border: `1px solid ${active ? BRAND : BRAND_PALE}`,
    background: active
      ? `linear-gradient(135deg, ${BRAND} 0%, ${BRAND_DARK} 100%)`
      : `linear-gradient(135deg, #fff 0%, ${BRAND_PALE}80 100%)`,
    boxShadow: active
      ? "0 2px 10px rgba(79,70,229,0.3)"
      : "0 1px 4px rgba(79,70,229,0.08)",
  }) as const;

export const brandCtaStyle = {
  fontSize: 14,
  fontWeight: 600,
  color: "#fff",
  textDecoration: "none",
  padding: "8px 18px",
  background: `linear-gradient(135deg, ${BRAND} 0%, ${BRAND_DARK} 100%)`,
  borderRadius: 8,
  boxShadow: "0 2px 12px rgba(79,70,229,0.35)",
};
