import type { Metadata } from "next";
import Link from "next/link";
import { redirect } from "next/navigation";

import { DeleteAccount } from "@/components/account/DeleteAccount";
import { Devices } from "@/components/account/Devices";
import { HistoryList } from "@/components/account/HistoryList";
import { TwoFactor } from "@/components/account/TwoFactor";
import { SiteHeader } from "@/components/common/SiteHeader";
import { currentAccount, history } from "@/lib/session";

export const metadata: Metadata = {
  title: "Your investigations",
  robots: { index: false },
};

export default async function HistoryPage() {
  const [page, account] = await Promise.all([history(), currentAccount()]);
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
        {runs.length > 0 ? (
          <>
            <p className="lead">Newest first. Open one to read its report.</p>
            <HistoryList runs={runs} older={older} owner={account?.email} />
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
