import { ViewTransition, type ReactNode } from "react";

/**
 * A short fade from one page to the next. A template is new for every page, so refreshing the
 * history or picking a radio button does not fade anything.
 */
export default function PageTransition({ children }: { children: ReactNode }) {
  return (
    <ViewTransition enter="page" exit="page" default="none">
      {children}
    </ViewTransition>
  );
}
