# ADR-0038: Accounts with Amazon Cognito, sessions and history in our Postgres

- **Status:** proposed
- **Date:** 2026-12-19
- **Story:** none (launch)

## Context
Visitors who ran a demo could find its report again only by keeping the link. They should be able to
sign up and keep a history. That means handling passwords, proving email addresses and resetting
forgotten passwords, on one small VM that sends no email and has no AWS role (ADR-0020).

## Decision
Amazon Cognito keeps the passwords and sends the codes. The API calls it through the
`IdentityProvider` port (`CognitoIdentity`) with the pool's public client operations, which need an
app client id but no AWS credentials. Cognito's tokens are used once, to read who signed in, and
dropped.

The API keeps its own sessions: a random token in a `__Host-`, `HttpOnly`, `Secure`, `SameSite=Lax`
cookie for 14 days. Postgres stores only its SHA-256. Three tables (`accounts`, `sessions`,
`account_runs`) hold the email address, the sessions and which runs a person started.

- Sign-up, resend and forgot-password answer the same whether or not an address has an account, and
  sign-in never says which part was wrong.
- At most 8 attempts per email and 20 per visitor address in 15 minutes, on top of Cognito's limits.
- A password reset signs the person out everywhere.
- Deleting an account needs the password. It removes the person from Cognito and their account,
  sessions, history and runs from Postgres.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Our own password table | no outside service | hashing, email sending, resets and their mistakes are ours | the most harmful thing to get wrong |
| Cognito's hosted page | least code | another domain and look; redirects | the form is small, and the server already stands between |
| Cognito tokens in the browser | no session table | tokens readable by scripts, or a refresh dance in cookies; hard to end at once | an opaque session can be deleted |
| Sign in with GitHub only | no passwords | leaves out everyone else; needs an OAuth app | can be added to the pool later |

## Consequences
- The server now holds personal data: email addresses, and who started which run.
- The password passes through the API on its way to Cognito. It is a `SecretStr` and is never logged.
- A history is private, but a report stays readable by anyone with its link, as in ADR-0035.
- Cognito's built-in sender allows 50 emails a day. More sign-ups than that need Amazon SES.
- If Cognito is down nobody can sign in, but open sessions and the demo keep working.
- History lives on the VM's disk: without a backup it is lost with the VM.
