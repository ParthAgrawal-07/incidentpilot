/** Which colours the site uses. The choice is kept in a cookie, so the server can send the page in
 *  the right ones and nothing flashes while it loads (ADR-0057). */

export type Theme = "dark" | "light";

export const THEME_COOKIE = "theme";
/** Sent on the window by ``pickTheme``, for whatever else shows the theme. */
export const THEME_CHANGED = "incidentpilot:theme";
const YEAR_S = 365 * 24 * 3600;

/** The canvas of globals.css, for the browser's own bars. */
export const CANVAS: Record<Theme, string> = { dark: "#0b0c0d", light: "#f7f8f6" };

/** Dark for everyone who has not picked light, and for a cookie nobody here wrote. */
export function themeNamed(value: string | undefined): Theme {
  return value === "light" ? "light" : "dark";
}

/** Changes the page at once and remembers it for the next one. */
export function pickTheme(theme: Theme): void {
  document.documentElement.dataset.theme = theme;
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", CANVAS[theme]);
  document.querySelector('meta[name="color-scheme"]')?.setAttribute("content", theme);
  const secure = window.location.protocol === "https:" ? "; Secure" : "";
  window.dispatchEvent(new Event(THEME_CHANGED));
  document.cookie = `${THEME_COOKIE}=${theme}; Path=/; Max-Age=${YEAR_S}; SameSite=Lax${secure}`;
}
