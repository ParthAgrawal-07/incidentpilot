"use client";

import { LocalTime } from "@/components/common/LocalTime";
import { readable, sourceName, type CitedEvidence } from "@/lib/report";

interface EvidenceItemProps {
  item: CitedEvidence;
  open: boolean;
  onToggle: (key: string, open: boolean) => void;
}

/** One observation: in words when closed, the original text and its query when open. */
export function EvidenceItem({ item, open, onToggle }: EvidenceItemProps) {
  return (
    <details
      id={item.anchor}
      className="evidence"
      open={open}
      onToggle={(event) => onToggle(item.key, event.currentTarget.open)}
    >
      <summary>
        <span className="source">#{item.number} · {sourceName(item.source)}</span>
        <span className="what">{readable(item.source, item.summary)}</span>
        <LocalTime at={item.observed_at} />
      </summary>
      <pre>{item.summary}</pre>
      <div className="cite">Query: {item.query}</div>
      {item.id && <div className="cite">Id: {item.id}</div>}
      <div className="cite">Cited by: {item.citedBy.join("; ")}</div>
      <div className="cite">
        <a href={`#${item.anchor}`}>Link to this observation</a>
      </div>
    </details>
  );
}
