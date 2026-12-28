# ADR-0061: Two-factor sign-in with an authenticator app, checked by Cognito

- **Status:** proposed
- **Date:** 2026-12-27
- **Story:** app checklist (two-factor sign-in)

## Context
A password alone opens an account, its history and, on a server with an access list, nothing more.
Someone who learns the password should still not get in. The second step must cost nothing: no text
messages and no paid email.

## Decision
A person can protect their account with codes from an authenticator app. Cognito keeps the key,
checks the codes and refuses one used twice. The API stores only whether it is on, to show it.

- **Sign-in:** a right password on a protected account answers 403 `code-needed`. The form then asks
  for the code and sends email, password and code together. The server keeps nothing between the two
  steps, and a wrong password never shows that there is a second one.
- **Turning on** takes the password, then the key as a QR code drawn in the browser, then a first
  code from the app. Until that code is right nothing changes, so a key that was never scanned
  cannot lock anyone out.
- **Turning off and deleting the account** take the password and a code.
- Every try counts towards the limits of ADR-0038 (8 per email address in 15 minutes).
- The flag `two_factor` (ADR-0060) is off until the user pool allows authenticator apps. Off means
  that nobody new can turn it on; accounts that have it still need their code and can still leave.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| Codes by text message | no app needed | each message costs money; numbers can be hijacked | cost, and weaker |
| Codes by email | no app needed | needs Amazon SES and a dearer Cognito plan | cost |
| Passkeys | nothing to type, cannot be phished | needs a dearer Cognito plan and a fixed domain | cost; worth another look later |
| Our own codes in Postgres | works with any login | the keys are secrets to encrypt, and replays are ours to stop | Cognito does it already |
| Keep Cognito's session between the steps | the password is sent once | one more secret in the browser, valid for 3 minutes | the password is still in the form anyway |

## Consequences
- The pool's owner turns it on once: MFA optional, authenticator apps only, then the flag.
- A sign-in with a code uses two of the eight tries.
- There are no recovery codes. Someone who loses the phone and the key asks the owner, who turns the
  second step off in Cognito (`docs/deploy.md`).
- Browsers that are already signed in stay signed in when it is turned on.
- One small package in the website, `qrcode-generator`, so that the key never leaves for a QR service.
