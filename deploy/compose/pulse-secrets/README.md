# pulse-secrets

Put the Google Workspace service account's JSON key here as **`workspace-sa.json`**
(on the server only). It lets PRISM read the mailboxes and Drives an admin chooses in
Employees → Mail & Drive reading, through Google Workspace domain-wide delegation.

Never commit this file, never put it in a release zip, never send it by e-mail or chat.
It is mounted read-only into the `pulse` container at `/run/pulse-secrets/`.

    chmod 600 deploy/compose/pulse-secrets/workspace-sa.json

The full setup is in docs/MAILBOX.md → "Google Workspace: an admin chooses whose mail
is read".
