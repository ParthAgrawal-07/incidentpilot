"use client";

import { useEffect, useState } from "react";

import { pickTheme, THEME_CHANGED, themeNamed, type Theme } from "@/lib/theme";

/** Says what a press does, so it needs no separate on or off state. */
export function ThemeSwitch({ first }: { first: Theme }) {
  const [theme, setTheme] = useState<Theme>(first);
  // A page the browser kept from before the last change still says the old theme.
  useEffect(() => {
    const look = () => setTheme(themeNamed(document.documentElement.dataset.theme ?? first));
    look();
    window.addEventListener(THEME_CHANGED, look);
    return () => window.removeEventListener(THEME_CHANGED, look);
  }, [first]);
  const other = theme === "dark" ? "light" : "dark";
  const label = `Use ${other} colours`;

  return (
    <button type="button" className="round" aria-label={label} data-tip={label}
      onClick={() => pickTheme(other)}>
      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor"
        strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        {other === "light" ? (
          <>
            <circle cx="12" cy="12" r="4.2" />
            <path d="M12 2.8v2.4M12 18.8v2.4M2.8 12h2.4M18.8 12h2.4M5.5 5.5l1.7 1.7M16.8 16.8l1.7 1.7M5.5 18.5l1.7-1.7M16.8 7.2l1.7-1.7" />
          </>
        ) : (
          <path d="M20 14.2A8.2 8.2 0 0 1 9.8 4a8.2 8.2 0 1 0 10.2 10.2Z" />
        )}
      </svg>
    </button>
  );
}
