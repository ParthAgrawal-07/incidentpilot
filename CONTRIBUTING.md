# Working agreement

IncidentPilot is built in one-week Scrum sprints. Parth is product owner and reviewer.

## Flow for one story
1. Move the issue to **In progress** on the IncidentPilot board.
2. Branch from `main`: `git switch -c ip-<n>-<slug>`.
3. Write tests first where practical. Commit with conventional commits.
4. Run `make check` locally (pre-commit runs the fast part on every commit).
5. Open a PR with the template. Title: `IP-<n>: <story title>`. Body says `Closes #<issue>`.
   Move the issue to **In review**.
6. CI must be green. Review the diff, run the tests, tick every acceptance criterion.
7. **Squash and merge.** The board moves the issue to **Done** when the PR merges.
8. Add one line to `docs/standup.md`.

## Stacked stories
When a story needs an unmerged one, branch from that story's branch and set the PR base to it.
After the lower PR is squash-merged, rebase the upper branch onto `main`
(`git rebase --onto main <old-base> <branch>`) and force-push with lease.

## Branches and commits
| Kind | Example |
| --- | --- |
| Branch | `ip-3-demo-services` |
| Commit | `feat(demo): add fault injector with latency and error-rate faults` |
| PR title | `IP-3: Demo services with fault injection` |

## Secrets
Put `GROQ_API_KEY` in `.env` (copy `.env.example`). `.env` is git-ignored and a pre-commit hook
blocks it. Never paste keys into issues, PRs or chat.
