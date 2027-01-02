import type { Metadata } from "next";
import { redirect } from "next/navigation";

import { Notice } from "@/components/common/Notice";
import { SiteHeader } from "@/components/common/SiteHeader";
import { IncidentForm } from "@/components/incident/IncidentForm";
import { currentAccount, currentPlan, whatIsOn } from "@/lib/session";

export const metadata: Metadata = {
  title: "Investigate an incident",
  description: "Give IncidentPilot the logs and metrics of your own incident and get a report with evidence.",
};

export default async function InvestigatePage() {
  const [account, site] = await Promise.all([currentAccount(), whatIsOn()]);
  if (!(account?.own_incidents ?? site.own_incidents)) {
    return (
      <Notice title="Not open yet">
        Investigating your own incidents on this site is not open yet. You can run a live demo, or set
        IncidentPilot up on your own server.
      </Notice>
    );
  }
  if (!account) redirect("/signin?step=signup&to=investigate");
  return (
    <div className="page">
      <div className="bar">
        <SiteHeader skipTo="#main" />
      </div>
      <main id="main" className="wrap history">
        <h1>Investigate your incident</h1>
        <p className="lead">
          Give us what you would look at yourself. In a few minutes you get a likely cause, with the lines
          that point to it.
        </p>
        <IncidentForm plan={await currentPlan()} />
      </main>
    </div>
  );
}
