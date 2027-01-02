import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { LegalPage } from "@/components/common/LegalPage";
import { operator } from "@/lib/operator";

export const metadata: Metadata = {
  title: "Terms",
  description: "The rules for using IncidentPilot.",
};

export default function TermsPage() {
  const by = operator();
  if (!by) notFound();
  return (
    <LegalPage title="Terms" by={by}>
      <h2>What you get</h2>
      <p>
        IncidentPilot reads the logs and metrics you give it and suggests a likely cause. It uses language
        models and is sometimes wrong. Check the evidence before you act on a report. You decide what to do
        on your systems.
      </p>

      <h2>What we ask of you</h2>
      <ul>
        <li>Give only data that you may share, without passwords or your customers&apos; personal data.</li>
        <li>Keep your account to yourself, and tell us if someone else got in.</li>
        <li>Do not attack the site, get round its limits or sell access to it.</li>
      </ul>

      <h2>Your data stays yours</h2>
      <p>We use what you paste only to make your report.</p>

      <h2>Plans</h2>
      <p>
        Each plan has a number of investigations a month. Nothing is charged on this site. If you agree a
        paid plan with us, its price and how to end it are in that agreement.
      </p>

      <h2>When things go wrong</h2>
      <p>
        We work to keep the site running but do not promise that it always is. We may stop an account that
        breaks these rules. As far as the law allows, we are not liable for losses that come from acting on
        a report or from the site being down.
      </p>

      <h2>Changes</h2>
      <p>
        When these terms change, the date above changes too. Questions go
        to <a href={`mailto:${by.email}`}>{by.email}</a>.
      </p>
    </LegalPage>
  );
}
