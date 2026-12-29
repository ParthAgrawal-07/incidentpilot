import type { Metadata } from "next";
import Link from "next/link";
import { redirect } from "next/navigation";

import { DeleteAccount } from "@/components/account/DeleteAccount";
import { Devices } from "@/components/account/Devices";
import { HistoryList } from "@/components/account/HistoryList";
import { TwoFactor } from "@/components/account/TwoFactor";
import { SiteHeader } from "@/components/common/SiteHeader";
import { PRESETS } from "@/lib/demo";
import { currentAccount, history } from "@/lib/session";

export const metadata: Metadata = {
  title: "Your investigations",
  robots: { index: false },
};

type Query = Promise<{ show?: string }>;

export default async function HistoryPage({ searchParams }: { searchParams: Query }) {
  const { show } = await searchParams;
  const only = PRESETS.find((preset) => preset.id === show);
  const [page, account] = await Promise.all([history(only?.id), currentAccount()]);
  if (page === null) redirect("/signin");
  const { runs, older } = page;
  return (
    <div className="page">
      <div className="bar">
        <SiteHeader skipTo="#main" />
      </div>
      <main id="main" className="wrap history">
        <div className="head">
          <h1>Your investigations</h1>
          <Link className="button" href="/#demo">
            Run a live demo
          </Link>
        </div>
        {runs.length > 0 || only ? (
          <>
            <p className="lead">Newest first. Open one to read its report.</p>
            <nav className="filters" aria-label="Show only">
              {[undefined, ...PRESETS].map((preset) => (
                <Link
                  key={preset?.id ?? "all"}
                  href={preset ? `/history?show=${preset.id}` : "/history"}
                  aria-current={preset === only ? "page" : undefined}
                >
                  {preset?.title ?? "All"}
                </Link>
              ))}
            </nav>
            <HistoryList
              key={only?.id ?? "all"}
              runs={runs}
              older={older}
              owner={account && `${account.email} ${only?.id ?? ""}`}
            />
          </>
        ) : (
          <div className="empty">
            <h2>Nothing here yet</h2>
            <p className="lead">
              Start a live demo while you are signed in. Its report appears here as soon as the
              investigation begins.
            </p>
            <Link className="button" href="/#demo">
              Run a live demo
            </Link>
          </div>
        )}
        <Devices />
        <TwoFactor
          on={account?.two_factor ?? false}
          offered={account?.two_factor_offered ?? false}
        />
        <DeleteAccount twoFactor={account?.two_factor ?? false} />
      </main>
    </div>
  );
}
