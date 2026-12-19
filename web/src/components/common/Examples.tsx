import Link from "next/link";

import { examples } from "@/lib/examples";

export function Examples() {
  return (
    <ul className="examples">
      {examples.map((example) => (
        <li key={example.id}>
          <div>
            <h3>{example.title}</h3>
            <p className="alert">{example.alert}</p>
          </div>
          <div>
            <p className="finding">
              {example.finding ? <mark>{example.finding}</mark> : "It did not name a root cause."}
            </p>
            <p className="verdict">{example.verdict}</p>
            <p className="facts">{example.facts}</p>
          </div>
          <Link href={`/run?example=${example.id}`} aria-label={`Read the report: ${example.title}`}>
            Read the report
          </Link>
        </li>
      ))}
    </ul>
  );
}
