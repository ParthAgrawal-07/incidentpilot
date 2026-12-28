# ADR-0060: Feature flags in Postgres, changed from the command line

- **Status:** proposed
- **Date:** 2026-12-27
- **Story:** app checklist (feature flags)

## Context
Parts of the server could only be switched with a line in `.env` and a restart, which ends the demo
in progress and drops every live event stream. When sign-ups are abused or Groq's free tier runs out
in the middle of the day, switching one thing off has to be quick.

## Decision
`Flag` in `domain/flags.py` names what can be switched: `demo`, `own_key` and `sign_up`. Each has a
default that means "as deployed", and a flag can only take away what the deployment has.

`python -m incidentpilot flags NAME on|off|default` (`make deploy-flags` on the VM) writes a row in
`feature_flags`. The API asks `FeatureFlags.is_on` before it does the thing, and holds the answer for
10 seconds. If Postgres does not answer, the last answer stands. Every change is an audit event.

The website needs no list of flags: it goes by the API's answers, as it did before. The demo box says
it is offline, the key field is not offered, and the sign-up form says new accounts are paused.

A flag for a new feature starts with the default off, and is deleted once the feature stays.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| A flag service (LaunchDarkly, Vercel Flags) | a page to click on, rollouts by percentage | another account, key and possible bill for three switches | not worth it at this size |
| Redis | already there | not backed up, and emptied when its container is replaced | a flag must not turn itself back on |
| An admin route | no SSH needed | a way to switch the site off over the internet | the person with the shell has the right |
| A percentage of visitors | gradual rollouts | nothing here needs one yet | add it with the first feature that does |

## Consequences
- A change can take 10 seconds to reach every API process.
- `INCIDENTPILOT_OPTIMIZATIONS` stays a setting: it changes how a whole run is planned, so it must not
  change in the middle of one.
- One small query every 10 seconds while people use the site.
