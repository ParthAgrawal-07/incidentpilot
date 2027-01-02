import type { ReactNode } from "react";

import { LegalLinks } from "@/components/common/LegalLinks";
import { SiteHeader } from "@/components/common/SiteHeader";
import type { Operator } from "@/lib/operator";

interface LegalPageProps {
  title: string;
  by: Operator;
  children: ReactNode;
}

/** A page of plain text, with who stands behind it and since when. */
export function LegalPage({ title, by, children }: LegalPageProps) {
  return (
    <div className="page">
      <div className="bar">
        <SiteHeader skipTo="#main" />
      </div>
      <main id="main" className="wrap history legal">
        <h1>{title}</h1>
        <p className="lead">
          {by.name}, in force since <time dateTime={by.since}>{by.since}</time>.
        </p>
        {children}
      </main>
      <footer className="wrap foot">
        <LegalLinks />
      </footer>
    </div>
  );
}
