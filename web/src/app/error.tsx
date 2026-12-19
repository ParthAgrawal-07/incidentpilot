"use client";

import { Notice } from "@/components/common/Notice";

export default function ErrorPage({ reset }: { error: Error; reset: () => void }) {
  return (
    <Notice
      title="This page could not load"
      action={
        <button type="button" onClick={reset}>
          Try again
        </button>
      }
    >
      The server did not answer. Nothing was lost.
    </Notice>
  );
}
