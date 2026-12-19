"use client";

import type { CitedEvidence } from "@/lib/report";

interface CitationsProps {
  keys: string[];
  index: Map<string, CitedEvidence>;
  onOpen: (anchor: string) => void;
}

/** Links to the evidence behind a claim. Following one opens it and moves focus there. */
export function Citations({ keys, index, onOpen }: CitationsProps) {
  return keys.map((key) => {
    const item = index.get(key);
    if (!item) return null;
    return (
      <a
        key={key}
        className="cite-link"
        href={`#${item.anchor}`}
        title={item.id ?? item.source}
        onClick={() => onOpen(item.anchor)}
      >
        Evidence {item.number}
      </a>
    );
  });
}
