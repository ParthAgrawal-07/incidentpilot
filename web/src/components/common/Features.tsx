import { Shot } from "@/components/common/Shot";

const FACTS = [
  {
    title: "Plans the investigation",
    text: "It starts from the alert and a map of your services, and decides which metrics, logs and code are worth checking.",
  },
  {
    title: "Reviews its own findings",
    text: "A separate critic compares each claim with its evidence, rejects the weak ones and ranks the rest.",
  },
  {
    title: "Says when it does not know",
    text: "If the evidence is too thin, the report says so and names no cause.",
  },
  {
    title: "Works with the tools you run",
    text: "It reads Prometheus, Loki, Alertmanager and git, and searches your runbooks and past incidents.",
  },
  {
    title: "Tests a fix before you see it",
    text: "On your own server it can write a patch and test it in a sandbox. Only a person can approve it.",
  },
  {
    title: "Stays within a budget",
    text: "You set the most tokens, money and time an investigation may use.",
  },
] as const;

export function Features() {
  return (
    <div className="cards">
      <article className="card wide">
        <h3>Links every claim to its evidence</h3>
        <p>Open a claim to see the log line, metric or commit behind it, and the query that found it.</p>
        <Shot
          name="evidence"
          alt="A list of evidence from a report. One log entry is open and shows the original text: a call from orders to inventory failed with a timeout."
        />
      </article>
      <article className="card rest">
        <h3>Shows its work live</h3>
        <p>Follow each step, and see the tokens, money and time used so far.</p>
        <Shot
          name="progress"
          alt="The progress of an investigation: tokens, cost and time used, and a plan of steps for the inventory service."
        />
      </article>
      {FACTS.map(({ title, text }) => (
        <article key={title} className="card">
          <h3>{title}</h3>
          <p>{text}</p>
        </article>
      ))}
    </div>
  );
}
