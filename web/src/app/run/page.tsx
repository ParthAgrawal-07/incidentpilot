import type { Metadata } from "next";

import { LocalTime } from "@/components/common/LocalTime";
import { Notice } from "@/components/common/Notice";
import { SiteHeader } from "@/components/common/SiteHeader";
import { Investigation } from "@/components/run/Investigation";
import { LiveRun } from "@/components/run/LiveRun";
import { answerTo, recording } from "@/lib/examples";

import "@/styles/run.css";

export const metadata: Metadata = { title: "Investigation", robots: { index: false } };

type Query = Promise<{ run?: string; demo?: string; example?: string }>;

export default async function RunPage({ searchParams }: { searchParams: Query }) {
  const { run, demo, example } = await searchParams;
  const saved = recording(example);
  if (!saved && typeof run !== "string") {
    return (
      <Notice title="No investigation chosen">
        Open one from your history, or start a live demo on the front page.
      </Notice>
    );
  }
  return (
    <>
      <div className="bar">
        <SiteHeader skipTo="#main" />
      </div>
      {saved ? (
        <Investigation
          run={saved.run}
          report={saved.report}
          markdown={saved.markdown}
          answer={answerTo(example)}
          state={
            <>
              Recorded on <LocalTime at={saved.run.created_at ?? ""} show="date" />
            </>
          }
        />
      ) : (
        <LiveRun key={run} runId={run ?? ""} answer={answerTo(demo)} />
      )}
    </>
  );
}
