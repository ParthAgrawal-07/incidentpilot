"use client";

import { useEffect } from "react";

import { Notice } from "@/components/common/Notice";
import { report } from "@/lib/errors";

export default function ErrorPage({ error, retry }: { error: unknown; retry: () => void }) {
  useEffect(() => report(error), [error]);
  return (
    <Notice
      title="This page could not load"
      action={
        <button type="button" onClick={retry}>
          Try again
        </button>
      }
    >
      The server did not answer. Nothing was lost.
    </Notice>
  );
}
