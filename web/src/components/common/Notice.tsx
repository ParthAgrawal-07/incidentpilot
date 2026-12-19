import Link from "next/link";
import type { ReactNode } from "react";

interface NoticeProps {
  title: string;
  children: ReactNode;
  action?: ReactNode;
}

/** A page with one message and a way on. */
export function Notice({ title, children, action }: NoticeProps) {
  return (
    <div className="page">
      <div className="bar">
        <div className="top wrap">
          <Link className="brand" href="/">
            IncidentPilot
          </Link>
        </div>
      </div>
      <main className="wrap history">
        <div className="empty">
          <h1>{title}</h1>
          <p className="lead">{children}</p>
          {action ?? (
            <Link className="button" href="/">
              Go to the front page
            </Link>
          )}
        </div>
      </main>
    </div>
  );
}
