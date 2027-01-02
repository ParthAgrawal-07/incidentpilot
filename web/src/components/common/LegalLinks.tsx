import Link from "next/link";
import type { ReactNode } from "react";

import { operator } from "@/lib/operator";

/** The links under a page. Without an operator the texts do not exist, so neither do their links. */
export function LegalLinks({ children }: { children?: ReactNode }) {
  const there = operator() !== null;
  if (!there && !children) return null;
  return (
    <nav aria-label="Footer">
      {there && (
        <>
          <Link href="/privacy">Privacy</Link>
          <Link href="/terms">Terms</Link>
          <Link href="/contact">Contact</Link>
        </>
      )}
      {children}
    </nav>
  );
}
