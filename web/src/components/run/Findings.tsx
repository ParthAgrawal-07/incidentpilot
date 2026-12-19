"use client";

import { LocalTime } from "@/components/common/LocalTime";
import { Citations } from "@/components/run/Citations";
import { EvidenceItem } from "@/components/run/EvidenceItem";
import { alternatives, headline, readable, sourceName, story, type CitedEvidence } from "@/lib/report";
import type { Report } from "@/lib/types";

interface ReportPartProps {
  report: Report;
  index: Map<string, CitedEvidence>;
  onOpen: (anchor: string) => void;
}

export function Headline({ report, index, onOpen }: ReportPartProps) {
  const view = headline(report);
  return (
    <article className="headline" aria-live="polite">
      <p className="verdict">
        <span className={`badge ${view.state}`}>{view.label}</span>
      </p>
      <h3>{view.claim}</h3>
      {view.meta && <p className="meta">{view.meta}</p>}
      {view.confidence !== null && (
        <p className="confidence">
          <label htmlFor="confidence">Confidence</label>
          <meter id="confidence" min={0} max={1} low={0.4} high={0.7} optimum={1} value={view.confidence} />
          <span>{Math.round(view.confidence * 100)}%</span>
        </p>
      )}
      {view.why.length > 0 && (
        <ul className="why" aria-label="Why this is ranked first">
          {view.why.map((signal) => (
            <li key={signal}>{signal}</li>
          ))}
        </ul>
      )}
      <p className="citations">
        <Citations keys={view.cites} index={index} onOpen={onOpen} />
      </p>
      {report.configuration_guidance && <p className="guidance">{report.configuration_guidance}</p>}
    </article>
  );
}

export function Story({ report, index, onOpen }: ReportPartProps) {
  return (
    <section aria-labelledby="story-title">
      <h2 id="story-title">What happened</h2>
      <ol className="story">
        {story(report, index).map((entry, i) => (
          <li key={`${entry.at}-${entry.key ?? i}`}>
            <LocalTime at={entry.at} />
            {entry.mark && <strong className="mark">{entry.mark}</strong>}
            <span className="source">{sourceName(entry.source)}</span>
            <span className="what">{readable(entry.source, entry.summary)}</span>
            {entry.key && <Citations keys={[entry.key]} index={index} onOpen={onOpen} />}
          </li>
        ))}
      </ol>
    </section>
  );
}

interface EvidenceListProps extends Omit<ReportPartProps, "onOpen"> {
  opened: ReadonlySet<string>;
  onToggle: (anchor: string, open: boolean) => void;
}

export function EvidenceList({ report, index, opened, onToggle }: EvidenceListProps) {
  return (
    <section aria-labelledby="evidence-title">
      <h2 id="evidence-title">Evidence</h2>
      <p>
        {report.reviewed
          ? "Reviewed by the critic."
          : report.complete
            ? "Finished without review."
            : "Preliminary findings. Review pending."}
      </p>
      <ol className="evidence-list">
        {[...index.values()].map((item) => (
          <li key={item.key}>
            <EvidenceItem item={item} open={opened.has(item.anchor)} onToggle={onToggle} />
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
    <section aria-labelledby="alternatives-title">
      <h2 id="alternatives-title">Alternative hypotheses</h2>
      <ol className="alternatives">
        {others.length === 0 && <li className="empty">None.</li>}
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
        {rejected.length === 0 && <li className="empty">None.</li>}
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
