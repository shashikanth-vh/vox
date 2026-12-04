# pulse-secrets

Put the Google Workspace service account's JSON key here as **`workspace-sa.json`**
(on the server only). It lets PRISM read the mailboxes and Drives an admin chooses in
Employees → Mail & Drive reading, through Google Workspace domain-wide delegation.

Never commit this file, never put it in a release zip, never send it by e-mail or chat.
It is mounted read-only into the `pulse` container at `/run/pulse-secrets/`.

    # PRISM runs as its own user inside the container: give the file to that user
    cd deploy/compose
    sudo chown "$(docker compose run --rm --no-deps --entrypoint id pulse -u):$(docker compose run --rm --no-deps --entrypoint id pulse -g)" pulse-secrets/workspace-sa.json
    sudo chmod 600 pulse-secrets/workspace-sa.json
    docker compose up -d pulse

A plain `chmod 600` by your own login is NOT enough: PRISM would say it is "not allowed
to read the key file" (and print the exact chown to run).

The full setup is in docs/MAILBOX.md → "Google Workspace: an admin chooses whose mail
is read".
