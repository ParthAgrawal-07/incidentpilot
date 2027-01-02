# ADR-0074: Legal pages that exist only once approved

- **Status:** proposed
- **Date:** 2027-01-02
- **Story:** opening the site to customers

## Context
The site keeps email addresses and is about to read other people's logs, and it says nowhere what happens
to them or who runs it. Nobody qualified has read the texts yet, and a wrong promise is worse than none.

## Decision
Drafts of privacy, terms and contact pages are in the repository. They answer 404, and nothing links to
them, until the site has `SITE_OPERATOR`, `CONTACT_EMAIL` and `LEGAL_APPROVED_ON`. Then the footer and the
sign-in page link to them. The date is the day the texts were approved, and the pages show it.

The texts describe what the code does: sessions of 14 days, pasted logs gone when the run ends, which
companies handle the data. A change to one of these has to change the page in the same pull request.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Publish the drafts now | something is there | a promise nobody has checked | a lawyer reads them first |
| A feature flag | can be changed without a deploy | the pages also need a name and an address | these settings are both |
| A generated policy from a service | quick | a monthly fee, and it does not know our code | the facts are ours |

## Consequences
- Changing the approval date takes a new deploy of the site. That is rare.
- Terms are accepted by creating an account. Accounts from before have not accepted them, and a mail to
  those people is for the operator to send.
