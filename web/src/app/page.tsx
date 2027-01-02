import Link from "next/link";

import { Accuracy } from "@/components/common/Accuracy";
import { Examples } from "@/components/common/Examples";
import { Features } from "@/components/common/Features";
import { LegalLinks } from "@/components/common/LegalLinks";
import { Shot } from "@/components/common/Shot";
import { SiteHeader } from "@/components/common/SiteHeader";
import { Traces } from "@/components/common/Traces";
import { LiveDemo } from "@/components/demo/LiveDemo";
import examples from "@/data/examples/index.json";
import { currentAccount, whatIsOn } from "@/lib/session";

const REPO = "https://github.com/ParthAgrawal-07/incidentpilot";

const SETUP = `git clone ${REPO}.git
cd incidentpilot
cp .env.example .env   # fill it in with docs/deploy.md
make deploy-up`;

export default async function Home() {
  const [account, site] = await Promise.all([currentAccount(), whatIsOn()]);
  const history = account
    ? { href: "/history", label: "Open your investigations" }
    : { href: "/signin?step=signup", label: "Create account" };
  return (
    <>
      <a className="skip" href="#demo">
        Skip to the live demo
      </a>
      <div className="opening">
        <SiteHeader />
        <div className="stage wrap">
          <div>
            <h1>Find out why production broke<span>.</span></h1>
            <p className="lead">
              When an alert fires, IncidentPilot reads your metrics, logs and code, then names the likely
              cause and shows the evidence for it.
            </p>
            <div className="actions">
              {site.own_incidents && (
                <Link className="button" href="/investigate">
                  {site.free_first ? "Investigate your logs free" : "Investigate your incident"}
                </Link>
              )}
              <a className={site.own_incidents ? "button plain" : "button"} href="#demo">
                Run a live demo
              </a>
              <Link className="button plain" href="/run?example=orders-time-out">
                Open sample report
              </Link>
            </div>
            {site.free_first && (
              <p className="free">
                Create an account, add your log file, and your first investigation costs nothing.
              </p>
            )}
          </div>
          <figure className="trace-panel">
            <figcaption><strong>Service error rates</strong><span>Example incident</span></figcaption>
            <Traces />
            <p>Inventory errors rise first, followed by orders and the gateway.</p>
          </figure>
        </div>
        <nav className="quick-reports wrap" aria-label="Recorded investigations">
          <h2>Recorded investigations</h2>
          {examples.map((example) => (
            <Link key={example.id} href={`/run?example=${example.id}`}>
              {example.title}
              <svg width="18" height="18" viewBox="0 0 20 20" fill="none" aria-hidden="true">
                <path d="M4 16 16 4M5 4h11v11" stroke="currentColor" strokeWidth="1.6" />
              </svg>
            </Link>
          ))}
        </nav>
      </div>

      <main>
        <section className="section">
          <div className="wrap">
            <h2>Break our shop and watch it investigate</h2>
            <p className="lead">
              We keep a small online shop running for this. Pick a failure: we cause it for real, an alert
              is raised, and a new investigation starts.
            </p>
            <LiveDemo />
          </div>
        </section>

        <section className="section" id="features">
          <div className="wrap">
            <h2>What it does after the alert</h2>
            <Features />
          </div>
        </section>

        <section className="section" id="examples">
          <div className="wrap">
            <h2>Read three finished investigations</h2>
            <p className="lead">
              We caused each of these failures ourselves, so we know the right answer. Open a report to
              compare it with what we did.
            </p>
            <Examples />
          </div>
        </section>

        <section className="section">
          <div className="wrap pair">
            <div className="words">
              <h2>Keep your investigations</h2>
              <p className="lead">
                With a free account, every demo you start is saved to your history. Come back to a report
                later, or delete everything at any time.
              </p>
              <Link className="button" href={history.href}>
                {history.label}
              </Link>
            </div>
            <Shot
              name="history"
              alt="The history page of a signed-in person, with three investigations and the cause each one named."
            />
          </div>
        </section>

        <section className="section" id="accuracy">
          <div className="wrap pair">
            <div className="words">
              <h2>How often it is right</h2>
              <p className="lead">
                It is better at finding where a problem is than exactly why it happened.
              </p>
            </div>
            <Accuracy />
          </div>
        </section>

        <section className="section" id="self-host">
          <div className="wrap pair">
            <div className="words">
              <h2>Run it on your own services</h2>
              <p className="lead">
                {site.own_incidents
                  ? "Here you paste one incident at a time. To have every alert investigated as it fires, run IncidentPilot on a Linux server with Docker and a Groq API key."
                  : "This site only investigates our demo shop. To use your own alerts, run IncidentPilot on a Linux server with Docker and a Groq API key."}
              </p>
              <a className="button plain" href={`${REPO}/blob/main/docs/deploy.md`}>
                Read the setup guide
              </a>
            </div>
            <pre tabIndex={0} aria-label="Setup commands">
              <code>{SETUP}</code>
            </pre>
          </div>
        </section>

        <section className="section ask">
          <div className="wrap">
            <h2>Give it something to solve</h2>
            <div className="actions">
              <a className="button" href="#demo">
                Run a live demo
              </a>
              <Link className="button plain" href={history.href}>
                {history.label}
              </Link>
            </div>
          </div>
        </section>
      </main>

      <footer className="wrap foot">
        <p>
          Anyone with the link to a demo report can read it. Reports contain only data from our demo shop.
        </p>
        <LegalLinks>
          <a href={REPO}>GitHub</a>
        </LegalLinks>
      </footer>
    </>
  );
}
