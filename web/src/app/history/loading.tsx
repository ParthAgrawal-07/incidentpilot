import { Skeleton } from "@/components/common/Skeleton";

/** The history page's shape while its runs load. */
export default function HistoryLoading() {
  return (
    <div className="page">
      <div className="bar">
        <div className="top wrap">
          <span className="brand">IncidentPilot</span>
        </div>
      </div>
      <main className="wrap history" aria-busy="true">
        <div className="head">
          <h1>Your investigations</h1>
        </div>
        <p className="lead" role="status">
          Loading your investigations…
        </p>
        <ul className="runs" aria-hidden="true">
          {[0, 1, 2, 3].map((row) => (
            <li key={row}>
              <div className="row">
                <Skeleton lines={2} />
                <Skeleton className="found" />
                <Skeleton className="state" />
              </div>
            </li>
          ))}
        </ul>
      </main>
    </div>
  );
}
