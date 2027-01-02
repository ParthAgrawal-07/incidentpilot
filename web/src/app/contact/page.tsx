import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { LegalPage } from "@/components/common/LegalPage";
import { operator } from "@/lib/operator";

export const metadata: Metadata = {
  title: "Contact",
  description: "How to reach the people behind IncidentPilot.",
};

export default function ContactPage() {
  const by = operator();
  if (!by) notFound();
  return (
    <LegalPage title="Contact" by={by}>
      <p>
        Write to <a href={`mailto:${by.email}`}>{by.email}</a> about a plan for your team, a problem with a
        report, your data or a security hole. Please leave logs and keys out of the mail.
      </p>
    </LegalPage>
  );
}
