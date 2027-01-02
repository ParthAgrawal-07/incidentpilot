import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { LegalPage } from "@/components/common/LegalPage";
import { operator } from "@/lib/operator";

export const metadata: Metadata = {
  title: "Privacy",
  description: "What IncidentPilot keeps about you, why, and how to delete it.",
};

/** Says what the code does. When that changes, change this page too. */
export default function PrivacyPage() {
  const by = operator();
  if (!by) notFound();
  return (
    <LegalPage title="Privacy" by={by}>
      <h2>What we keep</h2>
      <ul>
        <li>Your email address, whether you use a second factor, and your plan.</li>
        <li>
          The devices you are signed in on: the kind of browser, when you signed in and when you were last
          here. A session ends after 14 days.
        </li>
        <li>The investigations you start, with their reports, until you delete your account.</li>
        <li>
          Your network address, for a short time, to limit how often one visitor can start something.
        </li>
      </ul>
      <p>Your password is kept by Amazon Cognito. We never store it.</p>

      <h2>Your logs and metrics</h2>
      <p>
        What you paste to investigate an incident is encrypted and deleted when the investigation ends, at
        the latest after an hour. So is your Groq key. The report stays, and it quotes the lines it relies
        on. Only you can open it. Take out passwords and your customers&apos; personal data before you paste:
        we remove what looks like a secret, but cannot promise to find everything.
      </p>

      <h2>Who else handles it</h2>
      <ul>
        <li>Amazon Web Services runs our server in Sydney, Australia, and the sign-in.</li>
        <li>Groq runs the language models that read what you paste.</li>
        <li>Vercel delivers this site.</li>
        <li>Sentry may receive technical details when something breaks.</li>
      </ul>
      <p>We do not sell your data, show advertising or use what you paste to train models.</p>

      <h2>Cookies</h2>
      <p>One keeps you signed in and one remembers light or dark. There are none for tracking.</p>

      <h2>Your choices</h2>
      <p>
        You can delete your account, with all its investigations, on your investigations page. Copies in our
        backups go when those backups expire. For a copy of your data, a correction or a complaint, write
        to <a href={`mailto:${by.email}`}>{by.email}</a>.
      </p>
    </LegalPage>
  );
}
