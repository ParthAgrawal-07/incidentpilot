"use client";

import { LocalTime } from "@/components/common/LocalTime";
import { Citations } from "@/components/run/Citations";
import { EvidenceItem } from "@/components/run/EvidenceItem";
import { alternatives, headline, readable, sourceName, story, type CitedEvidence } from "@/lib/report";
import type { Report } from "@/lib/types";
import { useDebounced } from "@/lib/useDebounced";

interface ReportPartProps {
  report: Report;
  index: Map<string, CitedEvidence>;
  onOpen: (key: string) => void;
}

/** The report in plain words, for someone who is not an expert (ADR-0045). */
export function InShort({ report }: { report: Report }) {
  const plain = report.reviewed ? report.verified?.plain : null;
  if (!plain) return null;
  return (
    <section className="in-short" aria-labelledby="in-short-title">
      <h2 id="in-short-title">In short</h2>
      <dl>
        <dt>What happened</dt>
        <dd>{plain.what_happened}</dd>
        <dt>What to do</dt>
        <dd>{plain.what_to_do}</dd>
        <dt>How sure</dt>
        <dd>{plain.how_sure}</dd>
        {plain.seen_before && (
          <>
            <dt>Seen before</dt>
            <dd>{plain.seen_before}</dd>
          </>
        )}
      </dl>
    </section>
  );
}

export function Headline({ report, index, onOpen }: ReportPartProps) {
  const view = headline(report);
  return (
    <article className="headline" aria-live="polite">
      <p className="verdict">
        <span className={`badge ${view.state}`}>{view.label}</span>
      </p>
      <h2>{view.claim}</h2>
      {view.meta && <p className="meta">{view.meta}</p>}
      {view.missing.length > 0 && (
        <ul className="missing">
          {view.missing.map((reason) => <li key={reason}>{reason}</li>)}
        </ul>
      )}
      {view.confidence !== null && (
        <p className="confidence">
          <label htmlFor="confidence">{view.confidenceLabel}</label>
          <meter id="confidence" min={0} max={1} low={0.4} high={0.7} optimum={1} value={view.confidence} />
          <span>{Math.round(view.confidence * 100)}%</span>
        </p>
      )}
      <div className="headline-links">
        <Citations keys={view.cites} index={index} onOpen={onOpen} />
        {view.why.length > 0 && (
          <details>
            <summary>Why this ranked first</summary>
            <ul className="why">
              {view.why.map((signal) => <li key={signal}>{signal}</li>)}
            </ul>
          </details>
        )}
      </div>
      {report.configuration_guidance && <p className="guidance">{report.configuration_guidance}</p>}
    </article>
  );
}

export function Story({ report, index, onOpen }: ReportPartProps) {
  return (
    <section id="story" aria-labelledby="story-title">
      <h2 id="story-title">Incident timeline</h2>
      <ol className="story">
        {story(report, index).map((entry, i) => (
          <li key={`${entry.at}-${entry.key ?? i}`}>
            <LocalTime at={entry.at} />
            <span className="source">
              {entry.mark ? <strong className="mark">{entry.mark}</strong> : sourceName(entry.source)}
            </span>
            <span className="what">{readable(entry.source, entry.summary)}</span>
            {entry.key && <Citations keys={[entry.key]} index={index} onOpen={onOpen} />}
          </li>
        ))}
      </ol>
    </section>
  );
}

const SEARCH_PAUSE_MS = 200;

interface EvidenceListProps extends Omit<ReportPartProps, "onOpen"> {
  opened: ReadonlySet<string>;
  onToggle: (key: string, open: boolean) => void;
  search: string;
  onSearch: (value: string) => void;
  /** Only the observations from here; empty for all. */
  source: string;
  onSource: (source: string) => void;
}

export function EvidenceList({
  report,
  index,
  opened,
  onToggle,
  search,
  onSearch,
  source,
  onSource,
}: EvidenceListProps) {
  // The box follows every key; the list waits for a pause, because evidence can be long.
  const query = useDebounced(search, SEARCH_PAUSE_MS).trim().toLowerCase();
  const sources = new Map([["", index.size]]);
  for (const item of index.values()) sources.set(item.source, (sources.get(item.source) ?? 0) + 1);
  const narrowed = query !== "" || source !== "";
  const items = [...index.values()].filter((item) =>
    (!source || item.source === source) && (!query || [item.source, sourceName(item.source), item.id, item.query, item.summary, ...item.citedBy]
      .some((text) => text?.toLowerCase().includes(query))),
  );
  return (
    <section id="evidence" aria-labelledby="evidence-title">
      <div className="evidence-tools">
        <h2 id="evidence-title">Evidence</h2>
        {index.size > 0 && (
          <input type="search" aria-label="Search evidence" placeholder="Search logs, queries, claims…"
            value={search} onChange={(event) => onSearch(event.target.value)} />
        )}
      </div>
      <p role="status">
        {!index.size ? (report.complete ? "No evidence was cited." : "Waiting for evidence…")
          : narrowed ? `${items.length} of ${index.size} observations match.`
          : `${index.size} cited. Open an observation to inspect the original data and query.`}
      </p>
      {sources.size > 2 && (
        <div className="sources" role="group" aria-label="Show evidence from">
          {[...sources].map(([name, count]) => (
            <button
              key={name}
              type="button"
              className="plain"
              aria-pressed={source === name}
              onClick={() => onSource(name)}
            >
              {name ? sourceName(name) : "all"} {count}
            </button>
          ))}
        </div>
      )}
      {narrowed && (
        <button
          className="link"
          onClick={() => {
            onSearch("");
            onSource("");
          }}
        >
          Clear search
        </button>
      )}
      <ol className="evidence-list">
        {items.map((item) => (
          <li key={item.key}>
            <EvidenceItem item={item} open={opened.has(item.key)} onToggle={onToggle} />
          </li>
        ))}
      </ol>
    </section>
  );
}

export function Alternatives({ report, index, onOpen }: ReportPartProps) {
  const others = alternatives(report);
  const rejected = report.verified?.rejected_claims ?? [];
  return (
    <section id="alternatives" aria-labelledby="alternatives-title">
      <h2 id="alternatives-title">Other findings</h2>
      <ol className="alternatives">
        {others.length === 0 && <li className="no-items">None.</li>}
        {others.map((other, i) => (
          <li key={`${i}-${other.claim}`}>
            <div className="claim">{other.claim}</div>
            <div className="meta">{other.meta}</div>
            {other.signals.length > 0 && <div className="signals">{other.signals.join("; ")}</div>}
            <div className="citations">
              <Citations keys={other.cites} index={index} onOpen={onOpen} />
            </div>
          </li>
        ))}
      </ol>
      <h3>Rejected by the critic</h3>
      <ul className="rejected">
        {rejected.length === 0 && <li className="no-items">None.</li>}
        {rejected.map((item, i) => (
          <li key={`${i}-${item.claim}`}>
            <div className="claim">{item.claim}</div>
            <div className="meta">Critic: {item.reason}</div>
          </li>
        ))}
      </ul>
    </section>
  );
}
