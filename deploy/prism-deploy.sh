#!/usr/bin/env bash
#
# PRISM — upgrade / rollback for a Docker Compose deployment on one VM.
#
#   ./prism-deploy.sh fresh    ~/prism-9bdda8b.zip   # FIRST install on an empty machine:
#                                                    # generates .env secrets + self-signed
#                                                    # TLS, builds, starts, health-checks
#   ./prism-deploy.sh upgrade  ~/prism-9bdda8b.zip   # backup → build → swap → verify
#                                                    # .tar / .tar.gz / .tgz also accepted
#   ./prism-deploy.sh rollback                       # back to the previous release
#   ./prism-deploy.sh rollback --with-db             # …and the database with it
#   ./prism-deploy.sh status                         # what is live, what can be rolled back to
#   ./prism-deploy.sh backup                         # dump + documents + VOX + schedules + secrets
#   ./prism-deploy.sh verify                         # health-check the running stack
#   ./prism-deploy.sh restore-db <file.sql.gz>       # a specific dump, on purpose
#   ./prism-deploy.sh restore-files <minio-*.tar.gz> # the document store (restore WITH its dump)
#   ./prism-deploy.sh restore-vocx <vocx-*.tar.gz>   # VOX recordings + state volume
#   ./prism-deploy.sh restore-pulse <pulse-*.tar.gz> # PULSE news-digest schedules
#   ./prism-deploy.sh restore-docrag <docrag-*.tar.gz> # DocRAG documents + extraction cache
#   ./prism-deploy.sh restore-secrets <secrets-*.tar.gz> # .env + VocX secrets + TLS certs
#   ./prism-deploy.sh restore-plan                   # what protects this system, what exists,
#                                                    # and exactly which files to restore from
#   ./prism-deploy.sh mirror-send ubuntu@<test-box>  # production: send the Register + news
#                                                    # memory to the test box (one way)
#   ./prism-deploy.sh mirror-receive                 # test box: apply the newest copy (checked,
#                                                    # swapped in, swapped back if unhealthy)
#   ./prism-deploy.sh mirror-undo | mirror-status    # back to the data before the last copy
#
# THE RULES THIS SCRIPT EXISTS TO ENFORCE
#
#   1. NOTHING IS TOUCHED UNTIL A BACKUP EXISTS. The database dump and the three secret
#      locations are captured, verified non-empty, and written OUTSIDE the release tree
#      before a single container is stopped.
#   2. THE NEW RELEASE IS BUILT BEFORE THE OLD ONE IS DISTURBED. A build failure — a bad
#      Dockerfile, a full disk, a network blip pulling a base image — leaves the running
#      stack untouched and exits non-zero. The swap only happens once every image exists.
#   3. FAILURE ROLLS ITSELF BACK. If the stack does not come back healthy inside
#      HEALTH_TIMEOUT, the script restores the previous tree and images itself rather
#      than leaving a half-deployed platform for someone to find.
#   4. THE PROJECT NAME IS PINNED. Compose derives it from the compose file's directory,
#      so it is stable across tree swaps — but it is passed explicitly anyway, because a
#      drifted project name would mean new containers pointed at new, empty volumes, and
#      the database would look wiped when it is merely orphaned.
#   5. VOLUMES ARE NEVER REMOVED. `down -v` appears nowhere in this file, and `down`
#      itself is not used — services are recreated in place.
#
# WHAT THIS DOES NOT DO: it never restores the database automatically. An upgrade that
# fails is a code problem; the data is fine, and silently rewinding it would destroy work
# the desk did between the backup and the failure. `rollback --with-db` exists for the
# rare case where you decide otherwise, and it dumps the current state first.

set -Eeuo pipefail

# ── configuration (override with environment variables) ──────────────────────
# WHERE THE DEPLOYMENT LIVES. The script must sit OUTSIDE the tree it swaps — a copy
# inside the release is replaced mid-run — so both placements are resolved: next to the
# `prism/` directory (the recommended home, and where `upgrade` installs it), or inside
# a checkout at deploy/prism-deploy.sh. PRISM_ROOT overrides either.
_self_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -n "${PRISM_ROOT:-}" ]]; then ROOT="$PRISM_ROOT"
elif [[ -d "$_self_dir/prism/deploy/compose" ]]; then ROOT="$_self_dir"
elif [[ -f "$_self_dir/compose/docker-compose.yml" ]]; then
  # The script is running from inside a checkout at deploy/prism-deploy.sh —
  # compose/ sits right beside it. Same ../.. resolution as always.
  ROOT="$(cd "$_self_dir/../.." && pwd)"
else
  # A bare directory holding only this script and a release archive — the `fresh`
  # starting position. Deploy HERE. The old fallback walked two directories up and
  # planted a first install in the operator's home directory instead.
  ROOT="$_self_dir"
fi
LIVE="$ROOT/prism"                       # the tree compose runs from
RELEASES="$ROOT/releases"                # previous trees, newest last
BACKUPS="$ROOT/backups"                  # dumps + secret snapshots (never inside a tree)
PROFILES="${PRISM_PROFILES:-sso backup}" # compose profiles this deployment runs with
KEEP_RELEASES="${PRISM_KEEP_RELEASES:-3}"
KEEP_BACKUPS="${PRISM_KEEP_BACKUPS:-10}"
# The document store's archives are big (7.2 GB on staging, 4 Dec 2026): ten of them
# would fill the disk, and a full disk stops Postgres and MinIO. Fewer are kept.
KEEP_FILE_BACKUPS="${PRISM_KEEP_FILE_BACKUPS:-3}"
HEALTH_TIMEOUT="${PRISM_HEALTH_TIMEOUT:-180}"   # seconds to become healthy after a swap
MIN_FREE_GB="${PRISM_MIN_FREE_GB:-8}"

# The three secret locations that live INSIDE the tree and must survive a swap.
SECRET_PATHS=(deploy/compose/.env deploy/vocx-secrets deploy/nginx/certs)

INVOCATION="$*"             # what the operator actually typed, for copy-pasteable advice
STAMP="$(date +%Y%m%d-%H%M%S)"
LOCK="$ROOT/.prism-deploy.lock"
LOG="$BACKUPS/deploy-$STAMP.log"

# ── output ───────────────────────────────────────────────────────────────────
c_red=$'\033[31m'; c_grn=$'\033[32m'; c_ylw=$'\033[33m'; c_dim=$'\033[2m'; c_off=$'\033[0m'
# A line is for the log and for the terminal. Failing to PRINT one is never a reason to
# stop a deploy (see "the terminal may go away" at the foot of this file).
say()  { printf '%s\n' "$*" | tee -a "$LOG" >&2 || true; }
step() { say ""; say "${c_grn}▸ $*${c_off}"; }
warn() { say "${c_ylw}! $*${c_off}"; }
die()  { say "${c_red}✗ $*${c_off}"; exit 1; }
run()  { say "${c_dim}\$ $*${c_off}"; "$@" >>"$LOG" 2>&1; }

# ── compose plumbing ─────────────────────────────────────────────────────────
# The project name binds containers to the DATA VOLUMES. Compose derives it from the
# directory holding the first compose file (…/deploy/compose → "compose"), which is
# stable across tree swaps — but a wrong one here would create a second, empty stack and
# read as "the database is gone", so it is discovered from what is actually running and
# then passed explicitly on every call.
detect_project() {
  local cid
  cid="$(docker ps -q --filter 'label=com.docker.compose.project' | head -1)"
  if [[ -n "$cid" ]]; then
    docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$cid"
  else
    echo compose
  fi
}
PROJECT="${PRISM_PROJECT:-$(detect_project)}"

compose_files() {           # in a given tree, the -f flags that tree supports
  local tree="$1"
  # NOTE: two statements, deliberately. `local tree="$1" files=(… "$tree" …)` evaluates
  # the array BEFORE tree is assigned, and would silently build "-f /deploy/compose/…".
  local -a files
  files=(-f "$tree/deploy/compose/docker-compose.yml")
  [[ -f "$tree/deploy/compose/docker-compose.prod-posture.yml" ]] &&
    files+=(-f "$tree/deploy/compose/docker-compose.prod-posture.yml")
  # The Chitti services overlay is opt-in BY CONFIGURATION, merged last: it
  # hard-requires its variables (`:?`), so it only rides when the box's .env
  # actually points at a Chitti VM. Boxes without GATEWAY_CHITTI_URL keep the
  # exact stack they had — the overlay (and its Register port unpublish and CA
  # mount) never loads there. The .env is restored into a new tree before any
  # compose call, so this test is valid during an upgrade too.
  if [[ -f "$tree/deploy/compose/docker-compose.services.yml" ]] &&
     grep -qE '^GATEWAY_CHITTI_URL=.+' "$tree/deploy/compose/.env" 2>/dev/null; then
    files+=(-f "$tree/deploy/compose/docker-compose.services.yml")
  # A single-host box grades Company 360 risk with a local, grader-only Chitti — opt-in
  # the same way: only when .env carries CHITTI_GATEWAY_KEY (and no split is set).
  elif [[ -f "$tree/deploy/compose/docker-compose.chitti-grader.yml" ]] &&
       grep -qE '^CHITTI_GATEWAY_KEY=.+' "$tree/deploy/compose/.env" 2>/dev/null; then
    files+=(-f "$tree/deploy/compose/docker-compose.chitti-grader.yml")
  fi
  # The public-record agents' fetcher and search (test box), the same way: only when
  # .env carries the fetcher's key. Left out, a scripted upgrade dropped them silently.
  if [[ -f "$tree/deploy/compose/docker-compose.public-record.yml" ]] &&
     grep -qE '^PUBLIC_RECORD_FETCH_KEY=.+' "$tree/deploy/compose/.env" 2>/dev/null; then
    files+=(-f "$tree/deploy/compose/docker-compose.public-record.yml")
  fi
  printf '%s\n' "${files[@]}"
}
dc() {                      # docker compose, against a tree, with profiles + project
  local tree="$1"; shift
  local -a files profs
  mapfile -t files < <(compose_files "$tree")
  for p in $PROFILES; do profs+=(--profile "$p"); done
  docker compose -p "$PROJECT" "${files[@]}" "${profs[@]}" "$@"
}

# ── release archives ─────────────────────────────────────────────────────────
# zip, tar, tar.gz and tgz are all accepted, and the KIND IS SNIFFED FROM THE CONTENT
# rather than the extension: a release renamed by a mail client or re-wrapped by someone
# passing it along is still the same release, and refusing it on the strength of its
# name would be theatre. GNU tar detects its own compression, so one branch covers the
# three tar spellings.
archive_kind() {
  local f="$1"
  if tar -tf "$f" >/dev/null 2>&1; then echo tar
  elif command -v unzip >/dev/null && unzip -l "$f" >/dev/null 2>&1; then echo zip
  else die "$(basename "$f") is neither a readable tar nor a zip (corrupt, or not a release archive)"
  fi
}

unpack() {                  # unpack "$archive" "$dest"
  local f="$1" dest="$2"
  case "$(archive_kind "$f")" in
    tar) run tar -xf "$f" -C "$dest" ;;
    zip) command -v unzip >/dev/null || die "unzip is not installed (needed for a .zip release)"
         run unzip -q "$f" -d "$dest" ;;
  esac
}

release_name() {            # a directory-safe name, with every archive suffix stripped
  local b; b="$(basename "$1")"
  b="${b%.zip}"; b="${b%.tgz}"; b="${b%.tar}"; b="${b%.gz}"; b="${b%.tar}"
  echo "$b"
}

edge_http_port() {          # the port the edge publishes, for the health probe
  local env="$LIVE/deploy/compose/.env" port=80
  [[ -f "$env" ]] && port="$(grep -E '^EDGE_HTTP_PORT=' "$env" | tail -1 | cut -d= -f2- || true)"
  echo "${port:-80}"
}

# ── schema ───────────────────────────────────────────────────────────────────
# Migrations run FORWARD by themselves: register and access both boot through
# `alembic upgrade head` before they serve, so a release carrying a new revision applies
# it during the `up`. There is no reverse gear — this script never runs `downgrade`, and
# a rollback therefore leaves the NEW schema under the OLD code. That is usually fine
# (an added column the old code ignores) and occasionally not (a dropped or renamed one).
# Either way the operator should learn it BEFORE the swap, not while rolling back.
migration_delta() {         # revisions present in $2 but not in $1
  local old_tree="$1" new_tree="$2" d
  for d in services/register/migrations/versions services/access/migrations/versions; do
    [[ -d "$new_tree/$d" ]] || continue
    local f
    for f in "$new_tree/$d"/*.py; do
      [[ -e "$f" ]] || continue
      [[ -e "$old_tree/$d/$(basename "$f")" ]] || echo "${d%%/migrations*}: $(basename "$f")"
    done
  done
}

# ── preflight ────────────────────────────────────────────────────────────────
preflight() {
  step "Preflight"
  command -v docker >/dev/null || die "docker is not installed"
  docker compose version >/dev/null 2>&1 || die "the docker compose plugin is missing"
  docker info >/dev/null 2>&1 || die "cannot talk to the Docker daemon (permissions? service down?)"
  [[ -d "$LIVE" ]] || die "no live tree at $LIVE"
  [[ -f "$LIVE/deploy/compose/docker-compose.yml" ]] || die "$LIVE is not a PRISM tree"
  [[ -f "$LIVE/deploy/compose/.env" ]] || die "no deploy/compose/.env in the live tree — refusing to continue"
  mkdir -p "$BACKUPS" "$RELEASES" 2>/dev/null ||
    die "cannot create $BACKUPS / $RELEASES as $(id -un) — run the deploy with sudo"
  # AND THE TREES MUST BE MOVABLE. Swapping releases is two `mv`s inside $ROOT, so write
  # permission there is as load-bearing as read permission on the secrets — and finding
  # out at the swap means a full build was spent first.
  local -a needwrite=("$ROOT" "$BACKUPS" "$RELEASES")
  local d
  for d in "${needwrite[@]}"; do
    [[ -w "$d" ]] || die "cannot write to $d as $(id -un) — run the deploy with sudo, or fix ownership of $ROOT"
  done

  # THE SECRETS MUST BE READABLE BY WHOEVER IS RUNNING THIS. A TLS key is root-owned and
  # mode 600 by every sane convention, so an unprivileged run cannot snapshot it — and
  # discovering that AFTER the database dump, as this script used to, wastes the operator's
  # nerve at the exact moment they are watching a production deploy. Checked first, named
  # precisely, with both ways out.
  local unreadable
  unreadable="$(find "${SECRET_PATHS[@]/#/$LIVE/}" ! -readable -print 2>/dev/null || true)"
  if [[ -n "$unreadable" ]]; then
    say "${c_red}✗ these secret files cannot be read as $(id -un):${c_off}"
    say "$(printf '%s\n' "$unreadable" | sed 's/^/    /')"
    say ""
    say "  Run the whole deploy with sudo (simplest, and what the certs expect):"
    say "      sudo $0 ${INVOCATION:-upgrade <archive>}"
    say "  …or hand ownership to your user once:"
    say "      sudo chown -R $(id -un):$(id -gn) $LIVE/deploy/nginx/certs $LIVE/deploy/vocx-secrets"
    die "refusing to continue — a snapshot that silently skipped a key would restore a tree that cannot serve TLS"
  fi

  local free_gb
  free_gb="$(df -BG --output=avail "$ROOT" | tail -1 | tr -dc '0-9')"
  (( free_gb >= MIN_FREE_GB )) ||
    die "only ${free_gb}G free under $ROOT; need ${MIN_FREE_GB}G to build a release safely"
  say "  project=$PROJECT  profiles='$PROFILES'  free=${free_gb}G"
}

# ── backup ───────────────────────────────────────────────────────────────────
# A dump that is empty or truncated is worse than no dump, because it is trusted. The
# size is checked and gzip's own integrity test is run before anything else proceeds.
backup_db() {
  local dump="$BACKUPS/db-$STAMP.sql.gz"
  step "Backing up the database → $dump"
  if ! dc "$LIVE" ps --status running --services 2>/dev/null | grep -qx postgres; then
    die "postgres is not running — start the stack, or take the backup by hand, before upgrading"
  fi
  # --clean --if-exists: the dump carries its own DROPs, so restore-db can load it
  # over a cluster that already has databases. Without them a restore over existing
  # data is a silent no-op — every CREATE/COPY collides, psql exits 0 anyway, and
  # the operator is left staring at the OLD data believing it is the new.
  dc "$LIVE" exec -T postgres pg_dumpall -U prism --clean --if-exists 2>>"$LOG" | gzip > "$dump" || die "pg_dumpall failed"
  gzip -t "$dump" 2>>"$LOG" || die "the dump is corrupt (gzip -t failed): $dump"
  local bytes; bytes="$(stat -c%s "$dump")"
  (( bytes > 100000 )) || die "the dump is only ${bytes} bytes — refusing to treat that as a backup"
  say "  $(du -h "$dump" | cut -f1) written and verified"
  echo "$dump"
}

backup_secrets() {
  local tarball="$BACKUPS/secrets-$STAMP.tar.gz"
  step "Snapshotting the secret locations → $tarball"
  local -a present=()
  for p in "${SECRET_PATHS[@]}"; do [[ -e "$LIVE/$p" ]] && present+=("$p"); done
  (( ${#present[@]} )) || die "none of the secret paths exist in $LIVE"
  if ! tar -czf "$tarball" -C "$LIVE" "${present[@]}" 2>>"$LOG"; then
    say "$(tail -5 "$LOG" | sed 's/^/    /')"
    die "could not archive the secrets — see above and $LOG"
  fi
  chmod 600 "$tarball"
  say "  ${#present[@]} location(s): ${present[*]}"
  echo "$tarball"
}

# THE DOCUMENT BYTES LIVE IN MINIO — the register holds references, the objects hold
# the sanction letters, CAMs and evidence files. A database backup without the object
# store restores a book that swears documents are on file which no longer exist, so the
# store is captured with the same guarantees as the dump: verified archive, written
# outside the tree, rotated on the same schedule. MinIO renames objects into place
# atomically, so a tar of the live volume sees each object whole (old or new, never
# half) — good enough for a nightly cadence on a document store.
backup_files() {
  local tarball="$BACKUPS/minio-$STAMP.tar.gz"
  local vol; vol="$(docker volume ls -q | grep -x "${PROJECT}_miniodata" || true)"
  if [[ -z "$vol" ]]; then
    warn "no ${PROJECT}_miniodata volume — document store not captured (inline storage?)"
    return 0
  fi
  # Room first: the archive is about the store's size (PDFs and images barely compress).
  # Refuse BEFORE writing — a backup that fills the disk takes the database down with it.
  local need_kb free_kb
  need_kb="$(docker run --rm -v "$vol":/data:ro alpine du -sk /data 2>>"$LOG" | cut -f1 || echo 0)"
  free_kb="$(df -Pk "$BACKUPS" | awk 'NR==2{print $4}')"
  if [[ -n "$need_kb" && -n "$free_kb" ]] && (( need_kb + 2097152 > free_kb )); then
    die "not enough disk for the document-store backup: it needs ~$((need_kb / 1048576 + 1)) GB plus 2 GB to spare, $((free_kb / 1048576)) GB is free in $BACKUPS. Remove old minio-*.tar.gz there (keep the newest), then run again."
  fi
  step "Backing up the document store ($vol, ~$((need_kb / 1048576)) GB) → $tarball"
  say "  this takes a few minutes per GB; nothing live is touched until it is done"
  # gzip -1: PDFs and images are already compressed — the default level only costs time.
  docker run --rm -v "$vol":/data:ro -v "$BACKUPS":/out alpine \
    sh -c 'set -o pipefail 2>/dev/null; tar -cf - -C /data . | gzip -1 > "/out/$1"' sh "$(basename "$tarball")" \
    2>>"$LOG" || die "document-store backup failed"
  gzip -t "$tarball" 2>>"$LOG" || die "the document archive is corrupt (gzip -t failed): $tarball"
  local bytes; bytes="$(stat -c%s "$tarball")"
  (( bytes > 500 )) || warn "the document archive is only ${bytes} bytes — is the store empty?"
  say "  $(du -h "$tarball" | cut -f1) written and verified"
  echo "$tarball"
}

# The VOX state volume: streamed voice recordings (vox-seg segment sets), the
# local-fallback era's audio and reports, per-RM Google tokens, alias map. Streaming
# writes land here BY DESIGN (an S3 object cannot be appended to), so without this
# tarball the raw audio of streamed takes lived outside every backup — transcripts
# and reports were safe in the dump, the recordings themselves were not.
backup_vocx() {
  local tarball="$BACKUPS/vocx-$STAMP.tar.gz"
  local vol; vol="$(docker volume ls -q | grep -x "${PROJECT}_vocx_state" || true)"
  if [[ -z "$vol" ]]; then
    warn "no ${PROJECT}_vocx_state volume — VOX recordings not captured"
    return 0
  fi
  step "Backing up the VOX recordings ($vol) → $tarball"
  docker run --rm -v "$vol":/data:ro -v "$BACKUPS":/out alpine \
    tar -czf "/out/$(basename "$tarball")" -C /data . 2>>"$LOG" || die "VOX-state backup failed"
  gzip -t "$tarball" 2>>"$LOG" || die "the VOX archive is corrupt (gzip -t failed): $tarball"
  say "  $(du -h "$tarball" | cut -f1) written and verified"
  echo "$tarball"
}

# The PULSE data volume: the news-digest schedule file (and its run history). A few
# kilobytes — but losing it silently cancels every scheduled digest the desk set up,
# which is exactly the failure that was mistaken for a bug once already.
backup_pulse() {
  local tarball="$BACKUPS/pulse-$STAMP.tar.gz"
  local vol; vol="$(docker volume ls -q | grep -x "${PROJECT}_pulsedata" || true)"
  if [[ -z "$vol" ]]; then
    warn "no ${PROJECT}_pulsedata volume — news schedules not captured"
    return 0
  fi
  step "Backing up the PULSE schedules ($vol) → $tarball"
  docker run --rm -v "$vol":/data:ro -v "$BACKUPS":/out alpine \
    tar -czf "/out/$(basename "$tarball")" -C /data . 2>>"$LOG" || die "PULSE-data backup failed"
  gzip -t "$tarball" 2>>"$LOG" || die "the PULSE archive is corrupt (gzip -t failed): $tarball"
  say "  $(du -h "$tarball" | cut -f1) written and verified"
  echo "$tarball"
}

# The DocRAG data volume: documents uploaded to DocRAG, their knowledge and chunks, and the
# extraction cache the CAM workbench reads through — OCR'd pages there cost Sarvam money
# to redo. Its Qdrant index is NOT archived: it is derived, and DocRAG rebuilds it from
# this volume on start.
backup_docrag() {
  local tarball="$BACKUPS/docrag-$STAMP.tar.gz"
  local vol; vol="$(docker volume ls -q | grep -x "${PROJECT}_docragdata" || true)"
  if [[ -z "$vol" ]]; then
    warn "no ${PROJECT}_docragdata volume — DocRAG data not captured"
    return 0
  fi
  step "Backing up the DocRAG data ($vol) → $tarball"
  docker run --rm -v "$vol":/data:ro -v "$BACKUPS":/out alpine \
    tar -czf "/out/$(basename "$tarball")" -C /data . 2>>"$LOG" || die "DocRAG-data backup failed"
  gzip -t "$tarball" 2>>"$LOG" || die "the DocRAG archive is corrupt (gzip -t failed): $tarball"
  say "  $(du -h "$tarball" | cut -f1) written and verified"
  echo "$tarball"
}

# Tag the CURRENT images so a rollback never has to rebuild. A tagged image is not
# dangling, so `docker image prune` leaves it alone — which is the whole point: the
# rollback path must not depend on an untagged layer nobody promised to keep.
# A build step that reaches the internet (a model download, a package index) fails now
# and then for reasons that pass. Docker keeps every step that already succeeded, so
# trying again redoes only the one that failed: two more tries before giving up.
build_with_retry() {
  local tree="$1" n
  for n in 1 2 3; do
    if dc "$tree" build; then
      return 0
    fi
    (( n < 3 )) || break
    warn "build attempt $n failed — trying again in $((30 * n))s (finished steps are kept)"
    sleep $((30 * n))
  done
  return 1
}

snapshot_images() {
  step "Tagging the running images for rollback"
  local map="$BACKUPS/images-$STAMP.tsv" n=0
  : > "$map"
  local cid svc img
  for cid in $(docker ps -aq --filter "label=com.docker.compose.project=$PROJECT"); do
    svc="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.service"}}' "$cid")"
    img="$(docker inspect -f '{{.Image}}' "$cid")"            # the resolved image ID
    [[ -n "$svc" && -n "$img" ]] || continue
    local name; name="$(docker inspect -f '{{.Config.Image}}' "$cid")"
    docker tag "$img" "prism-rollback/$svc:$STAMP" >>"$LOG" 2>&1 || continue
    printf '%s\t%s\t%s\n' "$svc" "$name" "prism-rollback/$svc:$STAMP" >> "$map"
    n=$((n+1))
  done
  (( n )) || warn "no running containers found for project '$PROJECT' — is the stack up?"
  say "  $n image(s) tagged as prism-rollback/<service>:$STAMP"
  echo "$map"
}

restore_images() {          # re-point the compose image names at the tagged snapshots
  local map="$1"
  [[ -f "$map" ]] || { warn "no image map at $map — rollback will rebuild instead"; return 1; }
  local svc name tag ok=0
  while IFS=$'\t' read -r svc name tag; do
    if docker image inspect "$tag" >/dev/null 2>&1; then
      docker tag "$tag" "$name" >>"$LOG" 2>&1 && ok=$((ok+1))
    else
      warn "rollback image missing for $svc ($tag)"
      return 1
    fi
  done < "$map"
  say "  $ok image(s) restored from the snapshot"
}

# ── health ───────────────────────────────────────────────────────────────────
# Two questions, both of which must be yes: does every container that declares a
# healthcheck report healthy, and does a real request survive the whole edge → gateway
# path? Container state alone would call a stack healthy that answers 502 at the door.
# THE EDGE CACHES THE IPs OF EVERYTHING BEHIND IT. nginx.conf declares static upstreams
# (`upstream ui { server ui:80; }`), and nginx resolves those names ONCE at startup, for
# the life of the worker. An upgrade recreates the ui and gateway containers, Docker
# hands them new addresses, and nginx — whose own image did not change, so it was never
# recreated — keeps dialling the old ones. Every page then 502s with "connect() failed
# (111: Connection refused)" against a container that no longer exists, while every
# container reports perfectly healthy. A reload re-reads the config and re-resolves,
# without dropping a connection; a restart is the fallback if the reload is refused.
# Is a running service's bind mount attached to something OTHER than the live tree's
# path? Bind mounts pin the inode, so after a tree swap they keep the previous release.
bound_elsewhere() {         # $1: service  $2: path in the live tree  $3: path in the container
  local host_ino ctr_ino
  host_ino="$(stat -c %i "$2" 2>/dev/null)" || return 1
  ctr_ino="$(dc "$LIVE" exec -T "$1" stat -c %i "$3" 2>/dev/null)" || return 1
  [[ -n "$ctr_ino" && "$host_ino" != "$ctr_ino" ]]
}

rebind_if_stale() {         # $1: service  $2: path in the live tree  $3: path in the container
  dc "$LIVE" ps --status running --services 2>/dev/null | grep -qx "$1" || return 0
  if bound_elsewhere "$1" "$2" "$3"; then
    step "$1 is still bound to the previous tree — recreating it"
    run dc "$LIVE" up -d --force-recreate --no-deps "$1" || warn "could not recreate $1; check it by hand"
  fi
  return 0
}

reload_edge() {
  dc "$LIVE" ps --status running --services 2>/dev/null | grep -qx nginx || return 0
  # A single-file bind mount binds the INODE, not the path: after the tree swap the
  # running container still reads the PREVIOUS release's nginx.conf, and a reload
  # would faithfully re-read that stale file. When the config in the container
  # differs from the live tree's, only a recreate picks the new file up.
  # The certs DIRECTORY is bound the same way: left on the previous tree, it vanishes
  # when that release is pruned and the next nginx start fails. Compare what the
  # container is bound to (inode), not only what the file says.
  rebind_if_stale dex "$LIVE/deploy/compose/dex/config.yaml" /etc/dex/config.yaml
  local live_sum ctr_sum
  live_sum="$(md5sum "$LIVE/deploy/nginx/nginx.conf" 2>/dev/null | cut -d' ' -f1)"
  ctr_sum="$(dc "$LIVE" exec -T nginx md5sum /etc/nginx/nginx.conf 2>/dev/null | cut -d' ' -f1)"
  if [[ -n "$live_sum" && -n "$ctr_sum" && "$live_sum" != "$ctr_sum" ]] ||
     bound_elsewhere nginx "$LIVE/deploy/nginx/nginx.conf" /etc/nginx/nginx.conf ||
     bound_elsewhere nginx "$LIVE/deploy/nginx/certs" /etc/nginx/certs; then
    step "Edge config or certificates not bound to the live tree — recreating nginx"
    run dc "$LIVE" up -d --force-recreate nginx || warn "could not recreate nginx; check it by hand"
    return 0
  fi
  step "Reloading the edge so it re-resolves the recreated containers"
  if dc "$LIVE" exec -T nginx nginx -s reload >>"$LOG" 2>&1; then
    say "  reloaded"
  else
    warn "reload refused — restarting nginx instead"
    run dc "$LIVE" restart nginx || warn "could not restart nginx; check it by hand"
  fi
}

health_once() {
  local port; port="$(edge_http_port)"
  local cid state unhealthy=0
  for cid in $(docker ps -q --filter "label=com.docker.compose.project=$PROJECT"); do
    state="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$cid")"
    [[ "$state" == "unhealthy" || "$state" == "starting" ]] && unhealthy=$((unhealthy+1))
  done
  (( unhealthy == 0 )) || return 1
  # /healthz proves the GATEWAY lane. It says nothing about the UI, which nginx reaches
  # through a different upstream — and a stranded ui upstream passed this gate happily
  # while every page in the browser answered 502. Probe both doors.
  curl -sf -m 10 "http://127.0.0.1:${port}/healthz" >/dev/null 2>&1 || return 1
  curl -sf -m 10 -o /dev/null "http://127.0.0.1:${port}/ui/" 2>/dev/null || return 1
  return 0
}

wait_healthy() {
  step "Waiting for the stack to report healthy (up to ${HEALTH_TIMEOUT}s)"
  local deadline=$((SECONDS + HEALTH_TIMEOUT))
  while (( SECONDS < deadline )); do
    if health_once; then say "  ${c_grn}healthy${c_off}"; return 0; fi
    sleep 5
  done
  warn "still not healthy after ${HEALTH_TIMEOUT}s"
  dc "$LIVE" ps 2>&1 | tee -a "$LOG" >&2 || true
  return 1
}

# ── prune ────────────────────────────────────────────────────────────────────
prune_old() {
  # THE ROLLBACK TARGET IS NEVER PRUNED. Trimming by age alone will eventually delete
  # the tree `.previous` points at — and the failure is silent until the day someone
  # needs it, when rollback reports "nothing to roll back to" while the symlink sits
  # there pointing at a directory that no longer exists. Whatever else goes, that stays.
  local keep; keep="$(readlink -f "$RELEASES/.previous" 2>/dev/null || true)"
  local -a candidates=()
  local d
  while IFS= read -r d; do
    [[ -n "$keep" && "$d" == "$keep" ]] && continue
    candidates+=("$d")
  done < <(find "$RELEASES" -maxdepth 1 -mindepth 1 -type d -printf '%T@ %p\n' |
           sort -n | cut -d' ' -f2-)
  local n=${#candidates[@]}
  if (( n > KEEP_RELEASES )); then
    for d in "${candidates[@]:0:$((n - KEEP_RELEASES))}"; do
      say "  removing old release $(basename "$d")"
      rm -rf "$d"
    done
  fi
  # `|| true` on each: under pipefail, `ls` with NOTHING to list exits 2 and a
  # family with zero backups (any box's first upgrade, or a box without that
  # module) aborted the whole run AFTER it had succeeded — production hit this
  # on docrag-* the first time 298 ran. Pruning nothing is a no-op, not a fault.
  ls -1t "$BACKUPS"/db-*.sql.gz 2>/dev/null | tail -n "+$((KEEP_BACKUPS + 1))" | xargs -r rm -f || true
  ls -1t "$BACKUPS"/minio-*.tar.gz 2>/dev/null | tail -n "+$((KEEP_FILE_BACKUPS + 1))" | xargs -r rm -f || true
  ls -1t "$BACKUPS"/vocx-*.tar.gz 2>/dev/null | tail -n "+$((KEEP_BACKUPS + 1))" | xargs -r rm -f || true
  ls -1t "$BACKUPS"/pulse-*.tar.gz 2>/dev/null | tail -n "+$((KEEP_BACKUPS + 1))" | xargs -r rm -f || true
  ls -1t "$BACKUPS"/docrag-*.tar.gz 2>/dev/null | tail -n "+$((KEEP_BACKUPS + 1))" | xargs -r rm -f || true

  # DOCKER IMAGES accumulate the same way the release trees did: every upgrade tags
  # ~18 prism-rollback/<service>:<stamp> images and each rebuild orphans the previous
  # build's layers. Keep EXACTLY the rollback stamp that matches the .previous tree —
  # the one `rollback` would restore — and drop the older stamps, then the dangling
  # layers. Deliberately conservative: if the matching stamp cannot be confirmed among
  # the tags, nothing is deleted (an over-eager trim here is how a rollback finds
  # nothing to roll back to). The build CACHE is untouched — it is what keeps the next
  # upgrade fast.
  local keep_stamp=""
  if [[ -n "$keep" ]]; then
    keep_stamp="$(basename "$keep")"; keep_stamp="${keep_stamp#previous-}"
  fi
  if [[ -n "$keep_stamp" ]] && docker images "prism-rollback/*" --format '{{.Tag}}' \
      2>/dev/null | grep -qx "$keep_stamp"; then
    local trimmed
    # `|| true` inside: with ONLY the kept stamp left, grep -v prints nothing and exits 1,
    # pipefail makes the substitution fail and set -e aborted a FINISHED upgrade here
    # ("aborted at line 520", staging 4 Dec 2026).
    trimmed=$(docker images "prism-rollback/*" --format '{{.Repository}}:{{.Tag}}' \
      | { grep -v ":${keep_stamp}\$" || true; } | tee -a "$LOG" | wc -l)
    docker images "prism-rollback/*" --format '{{.Repository}}:{{.Tag}}' \
      | grep -v ":${keep_stamp}\$" | xargs -r docker rmi >>"$LOG" 2>&1 || true
    # An if, not `(( … )) && say`: with nothing trimmed that line would be the function's
    # last status (1), and set -e would abort a finished upgrade at the prune.
    if (( trimmed > 0 )); then
      say "  removed $trimmed old rollback image tag(s) (kept :$keep_stamp)"
    fi
  fi
  docker image prune -f >>"$LOG" 2>&1 || true
}

# ── commands ─────────────────────────────────────────────────────────────────
cmd_upgrade() {
  local archive="${1:-}"
  [[ -n "$archive" ]] || die "usage: $0 upgrade <release archive: .zip | .tar | .tar.gz | .tgz>"
  [[ -f "$archive" ]] || die "no such file: $archive"
  preflight
  local kind; kind="$(archive_kind "$archive")"
  say "  release archive: $(basename "$archive") ($kind, $(du -h "$archive" | cut -f1))"

  local db_backup files_backup secrets_backup image_map
  db_backup="$(backup_db)"
  files_backup="$(backup_files)"
  backup_vocx >/dev/null
  backup_pulse >/dev/null
  backup_docrag >/dev/null
  secrets_backup="$(backup_secrets)"
  image_map="$(snapshot_images)"

  # Unpack into a staging tree. The zip contains a top-level `prism/` directory.
  local rel; rel="$RELEASES/$STAMP-$(release_name "$archive")"
  step "Unpacking $(basename "$archive") → $rel"
  rm -rf "$rel.tmp"; mkdir -p "$rel.tmp"
  unpack "$archive" "$rel.tmp"
  local inner; inner="$(find "$rel.tmp" -maxdepth 2 -name docker-compose.yml -path '*/deploy/compose/*' | head -1)"
  [[ -n "$inner" ]] || inner="$(find "$rel.tmp" -maxdepth 4 -name docker-compose.yml -path '*/deploy/compose/*' | head -1)"
  [[ -n "$inner" ]] || die "that archive has no deploy/compose/docker-compose.yml — wrong file?"
  local newtree; newtree="$(cd "$(dirname "$inner")/../.." && pwd)"
  mv "$newtree" "$rel"; rm -rf "$rel.tmp"

  step "Restoring the secrets into the new tree"
  run tar -xzf "$secrets_backup" -C "$rel"
  for p in "${SECRET_PATHS[@]}"; do
    [[ -e "$rel/$p" ]] || warn "secret path missing after restore: $p"
  done
  [[ -f "$rel/deploy/compose/.env" ]] || die "the new tree has no .env after restore — stopping"

  # SAY IT NOW, not later. A release that carries new revisions changes what a rollback
  # means, and the moment to know that is before anything moves.
  local schema; schema="$(migration_delta "$LIVE" "$rel")"
  if [[ -n "$schema" ]]; then
    step "This release carries SCHEMA CHANGES"
    say "$(printf '%s\n' "$schema" | sed 's/^/    /')"
    say ""
    say "  They apply automatically when the services start (alembic upgrade head)."
    say "  ${c_ylw}A plain rollback does NOT undo them${c_off} — it puts the old code on the new"
    say "  schema. That is safe for an added column and unsafe for a dropped one."
    say "  If you need the old schema back too: ./prism-deploy.sh rollback --with-db"
  else
    say ""
    say "  No schema changes in this release — rollback is fully symmetric."
  fi

  # BUILD BEFORE SWAPPING. A failure here must leave the running stack untouched.
  step "Building the new images (the live stack keeps serving)"
  if ! build_with_retry "$rel"; then
    warn "build failed — the running deployment was NOT touched"
    say "  full log: $LOG"
    rm -rf "$rel"
    exit 1
  fi

  step "Swapping the tree in"
  local prev="$RELEASES/previous-$STAMP"
  mv "$LIVE" "$prev"
  mv "$rel" "$LIVE"
  ln -sfn "$prev" "$RELEASES/.previous"
  printf '%s\n' "$db_backup" > "$RELEASES/.previous-db"
  printf '%s\n' "$files_backup" > "$RELEASES/.previous-files"
  printf '%s\n' "$image_map"  > "$RELEASES/.previous-images"
  printf '%s\n' "$schema"     > "$RELEASES/.previous-migrations"

  step "Starting the new release"
  if ! dc "$LIVE" up -d; then
    warn "compose up failed — rolling back"
    do_rollback ""; exit 1
  fi
  reload_edge

  if ! wait_healthy; then
    warn "the new release did not become healthy — rolling back automatically"
    do_rollback ""
    die "rolled back to the previous release. Log: $LOG"
  fi

  prune_old
  step "${c_grn}Upgrade complete${c_off}"
  say "  live      : $LIVE"
  say "  previous  : $prev   (./prism-deploy.sh rollback)"
  say "  db backup : $db_backup"
  say "  log       : $LOG"
  say ""
  say "  Hard-refresh the browser (Ctrl+Shift+R) — the UI is a cached bundle."
}

# ── fresh install ────────────────────────────────────────────────────────────
# The FIRST deployment on an empty machine — a laptop, a new VM. Everything `upgrade`
# assumes already exists (a live tree, a .env, certs) is created here instead:
#
#   * .env is materialised from deploy/compose/.env.example — every core secret
#     (<REPLACE_…>) becomes a fresh `openssl rand -hex 24`; every OTHER placeholder line
#     (SSO client ids, SMTP, Anthropic keys, the remote-Chitti block) is COMMENTED OUT,
#     which keeps the Chitti services overlay off until the box is really pointed at a
#     Chitti VM. The generated file is chmod 600.
#   * The edge gets a self-signed localhost certificate so nginx can serve TLS at all;
#     replace it with a real one for anything internet-facing.
#   * Profiles default to NONE here (override with PRISM_PROFILES): without `sso` the
#     gateway runs its documented local walkthrough posture, so the stack is usable
#     the moment it is healthy; `backup` needs offsite configuration first.
#
# It REFUSES to run where a tree already exists — that box is deployed, and the path
# for deployed boxes is `upgrade`, with its backups and its rollback.

_FRESH_GENERATED_KEYS=(PRISM_DB_PASSWORD MINIO_ROOT_PASSWORD INTERNAL_SIGNING_SECRET
  SVC_ATLAS_KEY SVC_VOX_KEY SVC_PULSE_KEY SVC_WORKFLOWS_KEY SVC_GATEWAY_KEY
  SVC_ADVAYA_KEY PULSE_API_KEYS WORKFLOWS_API_KEYS VOCX_FRONT_KEY STT_API_KEY
  DOCRAG_FRONT_KEY DOCRAG_QDRANT_API_KEY)

materialise_env() {         # $1: example file  $2: destination .env
  local src="$1" dst="$2" line key
  : > "$dst"
  while IFS= read -r line || [[ -n "$line" ]]; do
    key="${line%%=*}"
    if [[ "$line" == *"<REPLACE_"* && " ${_FRESH_GENERATED_KEYS[*]} " == *" $key "* ]]; then
      printf '%s=%s\n' "$key" "$(openssl rand -hex 24)" >> "$dst"
    elif [[ ( "$line" == *"<"*">"* || "$line" == *example.com* ) && "$line" != \#* ]]; then
      # A placeholder this script cannot invent (an SSO client id, an SMTP account, a
      # model API key, the remote Chitti endpoint) — parked as a comment, not shipped
      # as a live line with a fake value. example.com values count: the field test of
      # 24 Sep shipped UI_DEX_URL=https://prism.example.com straight into the UI build
      # and the sign-in form posted into the void.
      printf '# set when needed: %s\n' "$line" >> "$dst"
    else
      printf '%s\n' "$line" >> "$dst"
    fi
  done < "$src"
  chmod 600 "$dst"
}

cmd_fresh() {
  local archive="${1:-}"
  [[ -n "$archive" ]] || die "usage: $0 fresh <release archive: .zip | .tar | .tar.gz | .tgz>"
  [[ -f "$archive" ]] || die "no such file: $archive"
  mkdir -p "$BACKUPS" "$RELEASES" 2>/dev/null ||
    die "cannot create $BACKUPS / $RELEASES as $(id -un) — run with sudo, or fix ownership of $ROOT"

  step "Preflight (fresh install)"
  command -v docker >/dev/null || die "docker is not installed"
  docker compose version >/dev/null 2>&1 || die "the docker compose plugin is missing"
  docker info >/dev/null 2>&1 || die "cannot talk to the Docker daemon (permissions? service down?)"
  command -v openssl >/dev/null || die "openssl is required to generate the first-boot secrets"
  [[ ! -e "$LIVE" ]] && [[ ! -e "$ROOT/deploy/compose/docker-compose.yml" ]] ||
    die "a PRISM tree already exists under $ROOT — this machine is deployed; use: $0 upgrade $(basename "$archive")"
  # A PREVIOUS stack's volumes are a trap, not a convenience: this install is about to
  # generate NEW secrets, and Postgres applies its password only when initialising an
  # EMPTY volume — new credentials against an old database is a guaranteed crash loop
  # of every migration container (seen live, 24 Sep). Containers left behind by an
  # earlier attempt (other profiles included) would shadow the new stack the same way.
  local leftovers
  leftovers="$(docker volume ls -q --filter "label=com.docker.compose.project=$PROJECT" 2>/dev/null | head -8)"
  local leftover_containers
  leftover_containers="$(docker ps -aq --filter "label=com.docker.compose.project=$PROJECT" 2>/dev/null | head -1)"
  if [[ -n "$leftovers" || -n "$leftover_containers" ]]; then
    say "${c_red}✗ docker already holds pieces of a '$PROJECT' stack on this machine:${c_off}"
    [[ -n "$leftover_containers" ]] && say "    containers: $(docker ps -a --filter "label=com.docker.compose.project=$PROJECT" --format '{{.Names}} ({{.Status}})' | head -6 | paste -sd ', ' -)"
    [[ -n "$leftovers" ]] && say "    volumes   : $(printf '%s\n' "$leftovers" | paste -sd ', ' -)"
    say ""
    say "  A fresh install generates NEW secrets and cannot own that stack's OLD data."
    say "  If this machine's previous attempt holds nothing you need, clear it (THIS"
    say "  DESTROYS THAT STACK'S DATA — never do this on a production box):"
    say "      docker compose -p $PROJECT down -v --remove-orphans"
    say "  …or keep both stacks by picking a new project name for this one:"
    say "      sudo PRISM_PROJECT=prism2 $0 fresh $(basename "$archive")"
    die "refusing to plant new credentials over an existing stack"
  fi
  local free_gb
  free_gb="$(df -BG --output=avail "$ROOT" | tail -1 | tr -dc '0-9')"
  (( free_gb >= MIN_FREE_GB )) ||
    die "only ${free_gb}G free under $ROOT; need ${MIN_FREE_GB}G to build the images safely"
  # No live .env yet, so the profile default is decided HERE: none. `sso` without a real
  # IdP would lock everyone out of a box that has no users yet, and `backup` ships data
  # offsite it has no credentials for. PRISM_PROFILES overrides for whoever knows better.
  PROFILES="${PRISM_PROFILES:-}"
  say "  project=$PROJECT  profiles='${PROFILES:-none}'  free=${free_gb}G"

  local kind; kind="$(archive_kind "$archive")"
  step "Unpacking $(basename "$archive") ($kind) → $LIVE"
  local staging="$ROOT/.fresh-$STAMP.tmp"
  rm -rf "$staging"; mkdir -p "$staging"
  unpack "$archive" "$staging"
  local inner; inner="$(find "$staging" -maxdepth 4 -name docker-compose.yml -path '*/deploy/compose/*' | head -1)"
  [[ -n "$inner" ]] || { rm -rf "$staging"; die "that archive has no deploy/compose/docker-compose.yml — wrong file?"; }
  local newtree; newtree="$(cd "$(dirname "$inner")/../.." && pwd)"
  mv "$newtree" "$LIVE"; rm -rf "$staging"

  step "Creating the first-boot secrets"
  local envf="$LIVE/deploy/compose/.env"
  if [[ -f "$envf" ]]; then
    warn "the archive carried a deploy/compose/.env — keeping it untouched"
  else
    [[ -f "$LIVE/deploy/compose/.env.example" ]] ||
      die "no deploy/compose/.env.example in this release — cannot materialise a .env"
    materialise_env "$LIVE/deploy/compose/.env.example" "$envf"
    say "  generated core secrets in deploy/compose/.env (chmod 600)"
    say "  optional integrations are parked as '# set when needed:' lines in that file"
  fi
  mkdir -p "$LIVE/deploy/vocx-secrets"
  if [[ ! -f "$LIVE/deploy/nginx/certs/tls.crt" ]]; then
    mkdir -p "$LIVE/deploy/nginx/certs"
    run openssl req -x509 -newkey rsa:2048 -nodes -days 825 \
      -keyout "$LIVE/deploy/nginx/certs/tls.key" \
      -out "$LIVE/deploy/nginx/certs/tls.crt" \
      -subj "/CN=localhost" \
      -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"
    chmod 600 "$LIVE/deploy/nginx/certs/tls.key"
    say "  self-signed TLS certificate for localhost — replace for any real hostname"
  fi

  # Pulled (not built) images must be reachable BEFORE the long build: MinIO's own
  # registries stopped serving anonymous pulls in 2025, so a new machine without the
  # image cached fails here — with the fix named — instead of after the build.
  step "Checking the pulled images are reachable"
  local pull_log; pull_log="$(mktemp)"
  if ! dc "$LIVE" pull --ignore-buildable >"$pull_log" 2>&1; then
    cat "$pull_log" >>"$LOG"
    grep -iE "error|denied|unauthorized|not found" "$pull_log" | tail -5 >&2 || true
    if grep -qi minio "$pull_log"; then
      say "  MinIO's registries now refuse anonymous pulls. Set MINIO_IMAGE in"
      say "  $LIVE/deploy/compose/.env to a reachable build, e.g."
      say "      MINIO_IMAGE=pgsty/minio:RELEASE.2026-08-04T00-00-00Z   (community fork)"
    fi
    rm -f "$pull_log"
    die "some images cannot be pulled — fix and re-run (after removing $LIVE); log: $LOG"
  fi
  cat "$pull_log" >>"$LOG"; rm -f "$pull_log"

  step "Building the images (first build downloads base layers — this takes a while)"
  if ! build_with_retry "$LIVE"; then
    warn "build failed — nothing was started; the unpacked tree is kept for inspection"
    die "fix the cause (full log: $LOG) and re-run: $0 fresh $(basename "$archive") — after removing $LIVE"
  fi

  step "Starting the stack"
  dc "$LIVE" up -d || die "compose up failed — full log: $LOG"

  if ! wait_healthy; then
    say "  There is nothing to roll back on a fresh install. Inspect with:"
    say "      docker compose -p $PROJECT -f $LIVE/deploy/compose/docker-compose.yml ps"
    say "      docker logs <container>"
    die "the stack did not become healthy — full log: $LOG"
  fi

  local port; port="$(edge_http_port)"
  step "${c_grn}Fresh install complete${c_off}"
  say "  open      : http://localhost:${port}/ui/   (self-signed TLS on the HTTPS port)"
  say "  tree      : $LIVE"
  say "  secrets   : $envf   — generated; parked lines start with '# set when needed:'"
  say "  sign-in   : no sso profile → the gateway's local walkthrough posture."
  say "              Bundled Dex users exist too (see deploy/compose/dex/config.yaml)."
  say "  AI keys   : parked until set in $envf, then: docker compose up -d"
  say "              WORKFLOWS_CAM_LLM_API_KEY — CAM workbench drafting (Bedrock GLM)"
  say "              SARVAM_API_KEY            — OCR for scanned PDFs and images (DocRAG), VOX"
  say "              ANTHROPIC_API_KEY         — VOX structuring (else its offline stub)"
  say "  upgrades  : $0 upgrade <next-release.zip>   (backups + rollback from now on)"
}

do_rollback() {             # $1: "--with-db" to restore the pre-upgrade dump as well
  local with_db="${1:-}"
  local prev; prev="$(readlink -f "$RELEASES/.previous" 2>/dev/null || true)"
  if [[ -z "$prev" || ! -L "$RELEASES/.previous" ]]; then
    die "no previous release recorded — nothing to roll back to"
  fi
  # A recorded-but-missing target is a different fault from never having upgraded, and
  # it needs a different answer: the tree is gone, so the way back is the release
  # archive plus a database restore, not this command.
  [[ -d "$prev" ]] || die "the recorded previous release is MISSING: $prev
   Roll back by re-running 'upgrade' with the older release archive.
   Its database backup is under $BACKUPS (see: $0 status)."

  step "Rolling back to $(basename "$prev")"
  local failed="$RELEASES/failed-$STAMP"
  [[ -d "$LIVE" ]] && mv "$LIVE" "$failed"
  mv "$prev" "$LIVE"
  rm -f "$RELEASES/.previous"

  local schema; schema="$(cat "$RELEASES/.previous-migrations" 2>/dev/null || true)"
  if [[ -n "${schema// /}" && "$with_db" != "--with-db" ]]; then
    warn "the release being rolled back ADDED schema revisions:"
    say "$(printf '%s\n' "$schema" | sed 's/^/    /')"
    warn "the database keeps them — the old code will run against the newer schema."
    warn "if that release dropped or renamed anything, stop and use: $0 rollback --with-db"
  fi

  local map; map="$(cat "$RELEASES/.previous-images" 2>/dev/null || true)"
  if [[ -n "$map" ]] && restore_images "$map"; then
    run dc "$LIVE" up -d --no-build || dc "$LIVE" up -d --build
  else
    warn "image snapshot unusable — rebuilding the previous release (slower, same result)"
    dc "$LIVE" up -d --build
  fi

  if [[ "$with_db" == "--with-db" ]]; then
    local dump; dump="$(cat "$RELEASES/.previous-db" 2>/dev/null || true)"
    [[ -f "$dump" ]] || die "no pre-upgrade dump recorded; restore by hand with restore-db"
    warn "restoring the database from $dump — everything written since then will be lost"
    cmd_restore_db "$dump"
    # The document store goes back WITH its database: the rows reference the objects,
    # and restoring one without the other leaves a book pointing at files that are
    # newer or missing.
    local files; files="$(cat "$RELEASES/.previous-files" 2>/dev/null || true)"
    if [[ -f "$files" ]]; then
      warn "restoring the document store from $files to match the dump"
      cmd_restore_files "$files"
    fi
  fi

  wait_healthy || warn "the previous release is up but not reporting healthy — check: dc ps / logs"
  step "${c_grn}Rollback complete${c_off}"
  say "  live       : $LIVE"
  say "  failed one : $failed  (kept for inspection)"
}

cmd_restore_db() {
  local dump="${1:-}"
  [[ -f "$dump" ]] || die "usage: $0 restore-db <file.sql.gz>"
  gzip -t "$dump" || die "that dump is corrupt"
  preflight

  # A restore REPLACES. Capture the present first so this step is itself reversible.
  local now="$BACKUPS/db-before-restore-$STAMP.sql.gz"
  step "Dumping the CURRENT database first → $now"
  dc "$LIVE" exec -T postgres pg_dumpall -U prism 2>>"$LOG" | gzip > "$now"
  gzip -t "$now" || die "could not take a safety dump — refusing to restore over it"

  # Every service holding a connection must be down: pg_dumpall --clean drops the
  # databases, and an open session makes the DROP fail half-way through.
  local writers=(register access gateway atlas vocx pulse workflows notifier orchestrator temporal temporal-ui)
  step "Stopping the services that hold connections"
  run dc "$LIVE" stop "${writers[@]}" || true

  # Drop every application database FIRST, whatever the dump carries. Older dumps
  # were taken without --clean; loaded over existing databases they collide on every
  # CREATE/COPY, psql exits 0 anyway, and the operator is left staring at the OLD
  # data believing it is the new. Pre-dropping makes the restore deterministic for
  # any dump vintage ('postgres' and the templates stay — the dump reconnects
  # through them).
  step "Dropping the application databases (the safety dump above is the way back)"
  local _dbs; _dbs="$(dc "$LIVE" exec -T postgres psql -U prism -d postgres -Atc \
    "SELECT datname FROM pg_database WHERE datname NOT IN ('postgres','template0','template1')" 2>>"$LOG")"
  local _db
  for _db in $_dbs; do
    dc "$LIVE" exec -T postgres psql -U prism -d postgres \
      -c "DROP DATABASE IF EXISTS \"$_db\" WITH (FORCE);" >>"$LOG" 2>&1 ||
      die "could not drop database '$_db' — nothing has been restored; see $LOG"
  done

  step "Restoring $dump"
  if ! gunzip -c "$dump" | dc "$LIVE" exec -T postgres psql -U prism -d postgres >>"$LOG" 2>&1; then
    warn "the restore reported errors — see $LOG"
    warn "the pre-restore state is at $now"
  fi

  # A cross-box restore carries the SOURCE box's role password (pg_dumpall includes
  # ALTER ROLE). This tree's services authenticate with the .env password — re-assert
  # it so a production dump cannot lock a test box out of its own database.
  local _pw
  _pw="$(grep -E '^PRISM_DB_PASSWORD=' "$LIVE/deploy/compose/.env" 2>/dev/null |
         head -1 | cut -d= -f2- | sed 's/[[:space:]]*#.*$//' | tr -d '"' | xargs || true)"
  _pw="${_pw:-prism}"
  # The statement goes in on stdin: psql substitutes :'pw' there, never inside -c.
  echo "ALTER ROLE prism PASSWORD :'pw';" |
    dc "$LIVE" exec -T postgres psql -U prism -d postgres -v ON_ERROR_STOP=1 \
      -v pw="$_pw" >>"$LOG" 2>&1 ||
    warn "could not re-assert the prism role password — services may fail to connect; see $LOG"

  step "Starting the services again"
  run dc "$LIVE" start "${writers[@]}" || dc "$LIVE" up -d
  wait_healthy || warn "not healthy after the restore — check the log"
  # nginx resolves its upstreams once at start — after the writers came back on new
  # addresses the edge must look again, or the UI reports 'cannot reach' services
  # that are perfectly healthy.
  run dc "$LIVE" restart nginx || true
  say "  safety dump: $now"
}

cmd_restore_files() {
  local tarball="${1:-}"
  [[ -f "$tarball" ]] || die "usage: $0 restore-files <minio-*.tar.gz>"
  gzip -t "$tarball" || die "that archive is corrupt"
  preflight
  local vol; vol="$(docker volume ls -q | grep -x "${PROJECT}_miniodata" || true)"
  [[ -n "$vol" ]] || die "no ${PROJECT}_miniodata volume — is the stack initialised?"

  # A restore REPLACES. Snapshot the present store first so this step is itself
  # reversible, exactly as restore-db does with its safety dump.
  local now="$BACKUPS/minio-before-restore-$STAMP.tar.gz"
  step "Snapshotting the CURRENT document store first → $now"
  docker run --rm -v "$vol":/data:ro -v "$BACKUPS":/out alpine \
    tar -czf "/out/$(basename "$now")" -C /data . 2>>"$LOG" ||
    die "could not take a safety snapshot — refusing to restore over the store"

  # MinIO (and the register, which writes through it) must be quiet while the volume
  # is emptied and refilled — a write racing the untar corrupts an object.
  step "Stopping MinIO and its writers"
  run dc "$LIVE" stop minio register workflows || true

  step "Restoring $tarball"
  local abs; abs="$(readlink -f "$tarball")"
  if ! docker run --rm -v "$vol":/data -v "$abs":/restore.tar.gz:ro alpine \
      sh -c 'find /data -mindepth 1 -delete && tar -xzf /restore.tar.gz -C /data' 2>>"$LOG"; then
    warn "the restore reported errors — see $LOG"
    warn "the pre-restore store is at $now"
  fi

  step "Starting the services again"
  run dc "$LIVE" start minio register workflows || dc "$LIVE" up -d
  wait_healthy || warn "not healthy after the restore — check the log"
  # nginx resolves upstreams once at start — the restarted writers may be on new
  # addresses, so the edge looks again (same lesson as restore-db).
  run dc "$LIVE" restart nginx || true
  say "  safety snapshot: $now"
  say "  restore the MATCHING database dump too if you have not — the rows and the"
  say "  objects reference each other and must come from the same moment."
}

cmd_restore_vocx() {
  local tarball="${1:-}"
  [[ -f "$tarball" ]] || die "usage: $0 restore-vocx <vocx-*.tar.gz>"
  gzip -t "$tarball" || die "that archive is corrupt"
  preflight
  local vol; vol="$(docker volume ls -q | grep -x "${PROJECT}_vocx_state" || true)"
  [[ -n "$vol" ]] || die "no ${PROJECT}_vocx_state volume — is the stack initialised?"

  # Same contract as restore-files: the restore is itself reversible.
  local now="$BACKUPS/vocx-before-restore-$STAMP.tar.gz"
  step "Snapshotting the CURRENT VOX state first → $now"
  docker run --rm -v "$vol":/data:ro -v "$BACKUPS":/out alpine \
    tar -czf "/out/$(basename "$now")" -C /data . 2>>"$LOG" ||
    die "could not take a safety snapshot — refusing to restore over the volume"

  step "Stopping VocX while its volume is replaced"
  run dc "$LIVE" stop vocx || true

  step "Restoring $tarball"
  local abs; abs="$(readlink -f "$tarball")"
  if ! docker run --rm -v "$vol":/data -v "$abs":/restore.tar.gz:ro alpine \
      sh -c 'find /data -mindepth 1 -delete && tar -xzf /restore.tar.gz -C /data' 2>>"$LOG"; then
    warn "the restore reported errors — see $LOG"
    warn "the pre-restore state is at $now"
  fi

  step "Starting VocX again"
  run dc "$LIVE" start vocx || dc "$LIVE" up -d
  wait_healthy || warn "not healthy after the restore — check the log"
  run dc "$LIVE" restart nginx || true
  say "  safety snapshot: $now"
}

cmd_restore_pulse() {
  local tarball="${1:-}"
  [[ -f "$tarball" ]] || die "usage: $0 restore-pulse <pulse-*.tar.gz>"
  gzip -t "$tarball" || die "that archive is corrupt"
  preflight
  local vol; vol="$(docker volume ls -q | grep -x "${PROJECT}_pulsedata" || true)"
  [[ -n "$vol" ]] || die "no ${PROJECT}_pulsedata volume — is the stack initialised?"

  # Same contract as restore-vocx: the restore is itself reversible.
  local now="$BACKUPS/pulse-before-restore-$STAMP.tar.gz"
  step "Snapshotting the CURRENT PULSE data first → $now"
  docker run --rm -v "$vol":/data:ro -v "$BACKUPS":/out alpine \
    tar -czf "/out/$(basename "$now")" -C /data . 2>>"$LOG" ||
    die "could not take a safety snapshot — refusing to restore over the volume"

  step "Stopping PULSE while its volume is replaced"
  run dc "$LIVE" stop pulse || true

  step "Restoring $tarball"
  local abs; abs="$(readlink -f "$tarball")"
  if ! docker run --rm -v "$vol":/data -v "$abs":/restore.tar.gz:ro alpine \
      sh -c 'find /data -mindepth 1 -delete && tar -xzf /restore.tar.gz -C /data' 2>>"$LOG"; then
    warn "the restore reported errors — see $LOG"
    warn "the pre-restore state is at $now"
  fi

  step "Starting PULSE again"
  run dc "$LIVE" start pulse || dc "$LIVE" up -d
  wait_healthy || warn "not healthy after the restore — check the log"
  say "  safety snapshot: $now"
}

cmd_restore_docrag() {
  local tarball="${1:-}"
  [[ -f "$tarball" ]] || die "usage: $0 restore-docrag <docrag-*.tar.gz>"
  gzip -t "$tarball" || die "that archive is corrupt"
  preflight
  local vol; vol="$(docker volume ls -q | grep -x "${PROJECT}_docragdata" || true)"
  [[ -n "$vol" ]] || die "no ${PROJECT}_docragdata volume — is the stack initialised?"

  # Same contract as restore-pulse: the restore is itself reversible.
  local now="$BACKUPS/docrag-before-restore-$STAMP.tar.gz"
  step "Snapshotting the CURRENT DocRAG data first → $now"
  docker run --rm -v "$vol":/data:ro -v "$BACKUPS":/out alpine \
    tar -czf "/out/$(basename "$now")" -C /data . 2>>"$LOG" ||
    die "could not take a safety snapshot — refusing to restore over the volume"

  step "Stopping DocRAG while its volume is replaced"
  run dc "$LIVE" stop docrag || true

  step "Restoring $tarball"
  local abs; abs="$(readlink -f "$tarball")"
  if ! docker run --rm -v "$vol":/data -v "$abs":/restore.tar.gz:ro alpine \
      sh -c 'find /data -mindepth 1 -delete && tar -xzf /restore.tar.gz -C /data' 2>>"$LOG"; then
    warn "the restore reported errors — see $LOG"
    warn "the pre-restore state is at $now"
  fi

  # DocRAG re-indexes restored documents into its Qdrant on start.
  step "Starting DocRAG again"
  run dc "$LIVE" start docrag || dc "$LIVE" up -d
  wait_healthy || warn "not healthy after the restore — check the log"
  say "  safety snapshot: $now"
}

cmd_restore_secrets() {
  local tarball="${1:-}"
  [[ -f "$tarball" ]] || die "usage: $0 restore-secrets <secrets-*.tar.gz>"
  gzip -t "$tarball" || die "that snapshot is corrupt"
  [[ -d "$LIVE" ]] || die "no live tree at $LIVE to restore into"

  # A restore REPLACES. If anything is there now, snapshot it first — same contract as
  # restore-db and restore-files: the restore is itself reversible.
  local p present=0
  for p in "${SECRET_PATHS[@]}"; do [[ -e "$LIVE/$p" ]] && present=1; done
  (( present )) && backup_secrets >/dev/null

  step "Restoring the secret locations from $(basename "$tarball") → $LIVE"
  say "$(tar -tzf "$tarball" | head -12 | sed 's/^/    /')"
  run tar -xzf "$tarball" -C "$LIVE"
  for p in "${SECRET_PATHS[@]}"; do
    [[ -e "$LIVE/$p" ]] || warn "still missing after the restore: $p"
  done

  # .env applies at container CREATION and the certs at nginx startup — restoring the
  # files alone changes nothing running. Recreate what differs and re-resolve the edge.
  if docker ps -q --filter "label=com.docker.compose.project=$PROJECT" 2>/dev/null | grep -q .; then
    step "Re-applying (recreate against the restored .env, reload the edge)"
    run dc "$LIVE" up -d || warn "compose up failed — check $LOG"
    reload_edge
  else
    say "  stack not running — the restored secrets apply on the next start"
  fi
}

# ── the DR answer sheet ──────────────────────────────────────────────────────
# Run at 2am with the stack half-dead, this must still answer: every probe is guarded,
# nothing dies, and what cannot be read becomes a warning inside the report.
cmd_restore_plan() {
  step "How this deployment is protected"
  say "  live tree        : $LIVE"
  say "  backups (host)   : $BACKUPS"
  say "                     written by 'backup' and by EVERY 'upgrade' (before anything moves);"
  say "                     keeps the newest $KEEP_BACKUPS of each family"
  local vol vpath="" keep_days=""
  vol="$(docker volume ls -q 2>/dev/null | grep -x "${PROJECT}_pgbackups" || true)"
  [[ -n "$vol" ]] && vpath="$(docker volume inspect -f '{{.Mountpoint}}' "$vol" 2>/dev/null || true)"
  [[ -f "$LIVE/deploy/compose/.env" ]] &&
    keep_days="$(grep -E '^PGBACKUP_KEEP=' "$LIVE/deploy/compose/.env" | tail -1 | cut -d= -f2- || true)"
  if [[ -n "$vpath" ]]; then
    say "  nightly (volume) : $vpath"
    say "                     pgbackup (database) + filebackup (documents) sidecars, DAILY,"
    say "                     keeping ${keep_days:-14} day(s)"
  else
    warn "nightly: no ${PROJECT}_pgbackups volume found — are the sidecars (profile 'backup') running?"
  fi
  local cronline
  cronline="$(crontab -l 2>/dev/null | grep -F 'prism-offsite.sh sync' || true)"
  if [[ -n "$cronline" ]]; then
    say "  offsite (standby): $cronline"
  else
    warn "offsite: no prism-offsite.sh entry in this crontab — install it, or re-run this with sudo to see root's"
  fi

  step "What exists right now"
  report_family() {   # $1 dir  $2 glob  $3 label
    local n newest
    n="$(find "$1" -maxdepth 1 -name "$2" 2>/dev/null | wc -l)"
    newest="$(ls -1t "$1"/$2 2>/dev/null | head -1 || true)"
    if (( n )); then
      say "  $3: $n file(s), newest $(basename "$newest") ($(du -h "$newest" | cut -f1))"
    else
      say "  $3: ${c_ylw}none${c_off}"
    fi
  }
  report_family "$BACKUPS" 'db-*.sql.gz'      "database dumps    "
  report_family "$BACKUPS" 'minio-*.tar.gz'   "document archives "
  report_family "$BACKUPS" 'secrets-*.tar.gz' "secret snapshots  "
  if [[ -n "$vpath" && -d "$vpath" ]]; then
    report_family "$vpath" 'prism-*.sql.gz'  "nightly dumps     "
    report_family "$vpath" 'minio-*.tar.gz'  "nightly documents "
  fi

  step "The restore set to use (newest matched pair)"
  local db minio stamp
  # Newest BY STAMP, not by mtime — a copied or re-synced file carries a fresh mtime,
  # and the stamp in the name is the actual chronology.
  db="$(ls -1 "$BACKUPS"/db-*.sql.gz 2>/dev/null | sort -r | head -1 || true)"
  if [[ -z "$db" ]]; then
    warn "no database dump under $BACKUPS — fall back to the nightly volume above, or the"
    warn "standby box (prism-offsite/deploy + /nightly hold the same files, synced nightly)"
  else
    stamp="$(basename "$db")"; stamp="${stamp#db-}"; stamp="${stamp%.sql.gz}"
    say "  database : $db"
    minio="$BACKUPS/minio-$stamp.tar.gz"
    if [[ -f "$minio" ]]; then
      say "  documents: $minio"
      say "             (same stamp $stamp — a CONSISTENT pair: rows and objects from one moment)"
    else
      minio="$(ls -1 "$BACKUPS"/minio-*.tar.gz 2>/dev/null | sort -r | head -1 || true)"
      if [[ -n "$minio" ]]; then
        warn "no document archive carries stamp $stamp — nearest is $(basename "$minio")."
        warn "documents recorded between the two stamps may not match the rows; prefer a"
        warn "same-stamp pair (any 'backup' or 'upgrade' since the document machinery shipped)"
      else
        warn "NO document archive at all — run 'sudo $0 backup' now to capture one"
      fi
    fi
    if [[ -f "$BACKUPS/secrets-$stamp.tar.gz" ]]; then
      say "  secrets  : $BACKUPS/secrets-$stamp.tar.gz"
    else
      say "  secrets  : $(ls -1 "$BACKUPS"/secrets-*.tar.gz 2>/dev/null | sort -r | head -1 || echo "${c_ylw}none${c_off}")"
    fi
  fi

  step "Which mechanism, for which disaster"
  say "  1. BAD DATA (mistaken import / mass edit — the code is fine):"
  say "       sudo $0 restore-db    <db-STAMP.sql.gz>"
  say "       sudo $0 restore-files <minio-STAMP.tar.gz>      # the SAME stamp"
  say "     Each takes its own safety snapshot first, so the restore is itself reversible."
  say ""
  say "  2. BAD RELEASE (an upgrade went wrong — the data is fine):"
  say "       sudo $0 rollback                # previous code, keeps everything written today"
  say "       sudo $0 rollback --with-db      # …and the pre-upgrade database + documents pair"
  say ""
  say "  3. LOST SERVER (rebuild on a fresh VM from the standby copies):"
  say "       a. install docker + the compose plugin on the new VM"
  say "       b. copy over: the release zip, this script, and the standby box's"
  say "          prism-offsite/deploy/ files (newest db-*, minio-*, secrets-*)"
  say "       c. unzip the release → ./prism ; then:  sudo $0 restore-secrets <secrets-*.tar.gz>"
  say "       d. bring the stack up once (creates the empty volumes), then:"
  say "            sudo $0 restore-db    <newest db-*.sql.gz>"
  say "            sudo $0 restore-files <matching minio-*.tar.gz>"
  say ""
  say "  RPO: at most ONE DAY (nightly sidecars + offsite sync); effectively zero for"
  say "       anything after a manual 'backup'. RTO: 1–2 in minutes, 3 in 30–60 minutes."
}

cmd_status() {
  preflight
  step "Live"
  say "  tree    : $LIVE"
  say "  project : $PROJECT"
  dc "$LIVE" ps 2>&1 | tee -a "$LOG" >&2 || true
  step "Rollback target"
  local prev; prev="$(readlink -f "$RELEASES/.previous" 2>/dev/null || true)"
  [[ -n "$prev" && -d "$prev" ]] && say "  $prev" || say "  (none recorded)"
  step "Backups (newest first)"
  ls -1t "$BACKUPS"/db-*.sql.gz 2>/dev/null | head -5 |
    while read -r f; do say "  $(du -h "$f" | cut -f1)\t$f"; done || say "  (none)"
  ls -1t "$BACKUPS"/minio-*.tar.gz 2>/dev/null | head -3 |
    while read -r f; do say "  $(du -h "$f" | cut -f1)\t$f"; done || true
  step "Data volumes"
  docker volume ls --filter "name=${PROJECT}_" --format '  {{.Name}}' | tee -a "$LOG" >&2 || true
}

cmd_verify() {
  preflight
  if health_once; then say "${c_grn}healthy${c_off}"; else wait_healthy || die "not healthy"; fi
}

# ── mirror: production's data copied to a test box, nothing run twice ───────────
# One box (production) searches, files and mails; a second (the test box) only RECEIVES
# a copy of its Register database and PULSE's news memory, so the two never run the same
# work twice. The copy goes one way: the source pushes over SSH with a key that reaches
# the test box only; the test box holds no key to production.
#
#   on production (cron):  prism-deploy.sh mirror-send ubuntu@<test box>
#   on the test box (cron): prism-deploy.sh mirror-receive
#
# What travels: the `register` database (pg_dump -Fc) and PULSE's monitor.json and
# presence.json. What never travels: the access database (who may sign in here), the
# Temporal databases, PULSE's mail tokens and digest schedules, VocX recordings, the
# document files (MinIO), .env and every other secret. So on the copy a document's row
# is there but its file is not, and the people who can sign in are the copy's own.
#
# The receive step restores into a side database, checks it, and only then swaps it in
# (the old one kept as register_prev); a stack that does not come back healthy is
# swapped back by itself. `mirror-undo` swaps back by hand; a PAUSE file in the mirror
# folder stops receiving; `mirror-status` says what was applied when.
MIRROR_DIR="${PRISM_MIRROR_DIR:-$ROOT/mirror}"
MIRROR_REMOTE_DIR="${PRISM_MIRROR_REMOTE_DIR:-/opt/prism/mirror}"
MIRROR_SSH_KEY="${PRISM_MIRROR_SSH_KEY:-}"
MIRROR_KEEP="${PRISM_MIRROR_KEEP:-3}"
MIRROR_NAME="${PRISM_MIRROR_NAME:-$(hostname -f 2>/dev/null || hostname)}"
PULSE_MIRRORED=(monitor.json presence.json)

pulse_volume() { docker volume ls -q | grep -x "${PROJECT}_pulsedata" || true; }

register_revision() {        # $1: database name
  dc "$LIVE" exec -T postgres psql -U prism -d "$1" -Atc \
    "select version_num from alembic_version" 2>>"$LOG" < /dev/null | head -1
}
register_tables() {          # $1: database name — tables in the public schema
  dc "$LIVE" exec -T postgres psql -U prism -d "$1" -Atc \
    "select count(*) from information_schema.tables where table_schema='public'" 2>>"$LOG" < /dev/null
}
# Every exec here reads /dev/null: run from a script fed on stdin, `exec -T` would
# otherwise swallow the rest of that script.
psql_admin() { dc "$LIVE" exec -T postgres psql -U prism -d postgres -v ON_ERROR_STOP=1 -Atc "$1" >>"$LOG" 2>&1 < /dev/null; }

cmd_mirror_send() {
  local target="${1:-}"
  [[ "$target" == *@* ]] || die "usage: $0 mirror-send <user@test-box>   (PRISM_MIRROR_SSH_KEY: the key)"
  preflight
  local out="$MIRROR_DIR/out/$STAMP"; mkdir -p "$out"
  step "Taking the Register (register) → $out/register.dump"
  dc "$LIVE" exec -T postgres pg_dump -U prism -Fc register > "$out/register.dump" 2>>"$LOG" < /dev/null ||
    die "pg_dump failed"
  dc "$LIVE" exec -T postgres pg_restore -l < "$out/register.dump" >/dev/null 2>>"$LOG" ||
    die "the dump does not read back (pg_restore -l) — not sent"
  local rev tables; rev="$(register_revision register)"; tables="$(register_tables register)"
  [[ -n "$rev" ]] || die "could not read the Register's migration revision — not sent"
  say "  $(du -h "$out/register.dump" | cut -f1), revision $rev, $tables tables"

  step "Taking PULSE's news memory (${PULSE_MIRRORED[*]})"
  local vol; vol="$(pulse_volume)"
  [[ -n "$vol" ]] || die "no ${PROJECT}_pulsedata volume here — is this the box that runs PULSE?"
  mkdir -p "$out/pulse"
  local f
  for f in "${PULSE_MIRRORED[@]}"; do
    docker run --rm -v "$vol":/data:ro -v "$out/pulse":/out alpine \
      sh -c "[ -f /data/$f ] && cp /data/$f /out/$f || true" 2>>"$LOG"
    [[ -s "$out/pulse/$f" ]] && say "  $f: $(du -h "$out/pulse/$f" | cut -f1)" ||
      warn "$f is missing or empty here — the copy keeps its own"
  done

  printf 'taken_at=%s\nsource=%s\nrevision=%s\ntables=%s\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$MIRROR_NAME" "$rev" "$tables" > "$out/manifest"
  (cd "$out" && find . -type f ! -name SHA256SUMS | sort | xargs sha256sum > SHA256SUMS)

  step "Sending to $target:$MIRROR_REMOTE_DIR/incoming/$STAMP"
  local -a ssh_opts=(-o BatchMode=yes -o ConnectTimeout=20 -o StrictHostKeyChecking=accept-new)
  [[ -n "$MIRROR_SSH_KEY" ]] && ssh_opts+=(-i "$MIRROR_SSH_KEY")
  # Unpacked under a .part name and renamed when whole: the rename is the ready signal,
  # so the receiver never reads a copy still arriving.
  tar -C "$out" -czf - . | ssh "${ssh_opts[@]}" "$target" \
    "set -e; d='$MIRROR_REMOTE_DIR/incoming'; mkdir -p \"\$d/$STAMP.part\";
     tar -xzf - -C \"\$d/$STAMP.part\"; mv \"\$d/$STAMP.part\" \"\$d/$STAMP\";
     ls -1d \"\$d\"/*/ 2>/dev/null | grep -v '\\.part/\$' | head -n -$MIRROR_KEEP | xargs -r rm -rf" \
    2>>"$LOG" || die "sending failed — nothing changed on $target (see $LOG)"
  say "  sent"
  ls -1d "$MIRROR_DIR"/out/*/ 2>/dev/null | head -n -"$MIRROR_KEEP" | xargs -r rm -rf
  say "${c_grn}mirror sent${c_off}: revision $rev, taken $(sed -n 's/^taken_at=//p' "$out/manifest")"
}

mirror_put_pulse() {         # $1: folder holding the copied files — keeps *.before-mirror
  local src="$1" vol; vol="$(pulse_volume)"
  [[ -n "$vol" ]] || { warn "no ${PROJECT}_pulsedata volume — news memory not replaced"; return 0; }
  local f
  for f in "${PULSE_MIRRORED[@]}"; do
    [[ -s "$src/$f" ]] || { warn "the copy has no $f — this box keeps its own"; continue; }
    docker run --rm -v "$vol":/data -v "$(readlink -f "$src")":/in:ro alpine sh -c "
      set -e; own=\$(stat -c %u:%g /data 2>/dev/null || echo 0:0)
      [ -f /data/$f ] && cp -p /data/$f /data/$f.before-mirror
      cp /in/$f /data/$f.incoming && mv /data/$f.incoming /data/$f && chown \$own /data/$f" \
      2>>"$LOG" || die "could not put $f in place"
  done
}

mirror_note() {              # $1: manifest — the note PULSE shows (PULSE_MIRROR_FILE)
  local vol; vol="$(pulse_volume)"; [[ -n "$vol" ]] || return 0
  local json
  json="$(printf '{"source": "%s", "taken_at": "%s", "applied_at": "%s", "revision": "%s"}' \
    "$(sed -n 's/^source=//p' "$1")" "$(sed -n 's/^taken_at=//p' "$1")" \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$(sed -n 's/^revision=//p' "$1")")"
  docker run --rm -v "$vol":/data alpine sh -c \
    "own=\$(stat -c %u:%g /data); printf '%s' '$json' > /data/mirror.json; chown \$own /data/mirror.json" \
    2>>"$LOG" || warn "could not write the copy's note — the screen will not know its age"
}

mirror_swap_back() {         # put register_prev and the .before-mirror files back
  step "Putting the previous data back"
  run dc "$LIVE" stop pulse register || true
  psql_admin "select pg_terminate_backend(pid) from pg_stat_activity where datname in ('register','register_prev') and pid <> pg_backend_pid()" || true
  psql_admin "drop database if exists register_failed" || true
  psql_admin "alter database register rename to register_failed" ||
    die "could not move the failed copy aside — fix by hand (register_prev holds the old data)"
  psql_admin "alter database register_prev rename to register" ||
    die "could not rename register_prev back — fix by hand"
  local vol f; vol="$(pulse_volume)"
  if [[ -n "$vol" ]]; then
    for f in "${PULSE_MIRRORED[@]}"; do
      docker run --rm -v "$vol":/data alpine sh -c \
        "[ -f /data/$f.before-mirror ] && cp -p /data/$f.before-mirror /data/$f || true" 2>>"$LOG"
    done
  fi
  run dc "$LIVE" up -d --no-deps register pulse || true
  wait_healthy || warn "not healthy after putting the previous data back — check by hand"
  reload_edge
}

cmd_mirror_receive() {
  local quiet="${MIRROR_QUIET:-0}"
  [[ -f "$MIRROR_DIR/PAUSE" ]] && { [[ "$quiet" == 1 ]] || say "paused ($MIRROR_DIR/PAUSE)"; return 0; }
  local newest; newest="$( (ls -1d "$MIRROR_DIR"/incoming/*/ 2>/dev/null || true) | (grep -v '\.part/$' || true) | sort | tail -1)"
  newest="${newest%/}"
  if [[ -z "$newest" || "$(cat "$MIRROR_DIR/applied" 2>/dev/null || true)" == "$(basename "$newest")" ]]; then
    [[ "$quiet" == 1 ]] && { [[ "$LOG" != /dev/null ]] && rm -f "$LOG"; return 0; }
    say "nothing new to apply"; return 0
  fi
  preflight
  step "Checking the copy $newest"
  (cd "$newest" && sha256sum -c --quiet SHA256SUMS >>"$LOG" 2>&1) ||
    die "the copy does not match its checksums — not applied"
  local rev tables
  rev="$(sed -n 's/^revision=//p' "$newest/manifest")"; tables="$(sed -n 's/^tables=//p' "$newest/manifest")"
  compgen -G "$LIVE/services/register/migrations/versions/${rev}_*.py" >/dev/null ||
    die "the copy is at Register revision $rev, which this box's code does not have — upgrade this box first"
  grep -qE '^PULSE_MIRROR_OF=.+' "$LIVE/deploy/compose/.env" 2>/dev/null ||
    warn "PULSE_MIRROR_OF is not set in .env — this PULSE will search and file on its own too"

  step "Restoring into register_incoming (the live database is untouched)"
  psql_admin "drop database if exists register_incoming" || die "could not clear register_incoming"
  psql_admin "create database register_incoming owner prism" || die "could not create register_incoming"
  dc "$LIVE" exec -T postgres pg_restore -U prism -d register_incoming --no-owner --no-acl \
    < "$newest/register.dump" >>"$LOG" 2>&1 || die "the restore failed — not applied (see $LOG)"
  [[ "$(register_revision register_incoming)" == "$rev" ]] ||
    die "the restored copy is not at revision $rev — not applied"
  [[ "$(register_tables register_incoming)" == "$tables" ]] ||
    die "the restored copy has $(register_tables register_incoming) tables, not $tables — not applied"
  say "  restored and checked: revision $rev, $tables tables"

  step "Swapping it in (Register and PULSE stop for a minute)"
  run dc "$LIVE" stop pulse register || die "could not stop pulse and register"
  psql_admin "select pg_terminate_backend(pid) from pg_stat_activity where datname in ('register','register_incoming') and pid <> pg_backend_pid()" || true
  psql_admin "drop database if exists register_prev" || die "could not clear register_prev"
  psql_admin "alter database register rename to register_prev" || {
    run dc "$LIVE" up -d --no-deps register pulse; die "could not move the live database aside — nothing changed"; }
  psql_admin "alter database register_incoming rename to register" || {
    psql_admin "alter database register_prev rename to register"
    run dc "$LIVE" up -d --no-deps register pulse; die "could not swap the copy in — nothing changed"; }
  mirror_put_pulse "$newest/pulse"
  mirror_note "$newest/manifest"
  run dc "$LIVE" up -d --no-deps register pulse || true
  if ! wait_healthy; then
    warn "the stack did not come back healthy on the copy — putting the previous data back"
    mirror_swap_back
    die "copy $(basename "$newest") not applied"
  fi
  reload_edge
  basename "$newest" > "$MIRROR_DIR/applied"
  say "${c_grn}copy applied${c_off}: $(sed -n 's/^source=//p' "$newest/manifest"), taken $(sed -n 's/^taken_at=//p' "$newest/manifest"), revision $rev"
  say "  the previous data is register_prev (and *.before-mirror in PULSE): $0 mirror-undo"
}

cmd_mirror_undo() {
  preflight
  dc "$LIVE" exec -T postgres psql -U prism -d postgres -Atc \
    "select 1 from pg_database where datname='register_prev'" 2>>"$LOG" < /dev/null | grep -qx 1 ||
    die "there is no register_prev to go back to"
  mirror_swap_back
  rm -f "$MIRROR_DIR/applied"
  touch "$MIRROR_DIR/PAUSE"
  say "${c_grn}back on the previous data${c_off}; receiving is paused (rm $MIRROR_DIR/PAUSE to resume)"
}

cmd_mirror_status() {
  preflight
  step "Mirror ($MIRROR_DIR)"
  [[ -f "$MIRROR_DIR/PAUSE" ]] && say "  receiving is PAUSED"
  say "  applied : $(cat "$MIRROR_DIR/applied" 2>/dev/null || echo none)"
  say "  waiting : $(ls -1 "$MIRROR_DIR"/incoming 2>/dev/null | tr '\n' ' ' || true)"
  say "  sent    : $(ls -1 "$MIRROR_DIR"/out 2>/dev/null | tr '\n' ' ' || true)"
  local vol; vol="$(pulse_volume)"
  [[ -n "$vol" ]] && say "  PULSE   : $(docker run --rm -v "$vol":/data:ro alpine cat /data/mirror.json 2>/dev/null || echo 'no copy note')"
  say "  Register: revision $(register_revision register)"
}

# ── entry ────────────────────────────────────────────────────────────────────
# THE DIAGNOSIS MUST SURVIVE THE FAULT IT IS DIAGNOSING. Running as a user who cannot
# write $ROOT means the log file cannot be opened either — and `say` piping into a dead
# `tee` used to kill the script on its first line, so the operator saw a broken pipe
# instead of "you need sudo". Degrade to stderr-only and let preflight do the talking.
mkdir -p "$BACKUPS" 2>/dev/null || true
if ! : >>"$LOG" 2>/dev/null; then
  LOG=/dev/null
  printf '%s\n' "${c_ylw}! cannot write a deploy log under $BACKUPS — continuing to the terminal only${c_off}" >&2
fi
# Checked BEFORE the exec, not around it: a failed redirection on `exec` kills a
# non-interactive shell outright, so `if ! exec 9>…` exits silently — which is how an
# unprivileged run ended with no output at all instead of the one line that helps.
[[ -w "$ROOT" ]] || die "cannot write to $ROOT as $(id -un).
   Run the deploy with sudo:  sudo $0 ${INVOCATION:-upgrade <archive>}
   …or take ownership once:   sudo chown -R $(id -un):$(id -gn) $ROOT"
exec 9>"$LOCK"
flock -n 9 || die "another deploy is running (lock: $LOCK)"
trap 'say "${c_red}✗ aborted at line $LINENO${c_off} — log: $LOG"' ERR

# THE TERMINAL MAY GO AWAY — OR FREEZE. On a busy box the document-store backup alone runs
# for an hour, and an SSH session that drops in that time takes the terminal with it. The
# next line this script printed could then not be written, `set -e` took that for a
# failure, and the upgrade stopped after its backups with nothing built — twice ("aborted
# at line 86 / 292", staging, 30 Dec 2026). So a hangup is ignored.
#
# A terminal that is still there but has stopped taking output is worse (a click in a
# Windows console pauses it; so does Ctrl-S, or a laptop that went to sleep): whatever
# writes to it waits for ever. Release 423 sent every line through `tee` to the terminal
# and to a copy; `tee` writes the terminal first, so a paused window stopped the copy,
# then the build behind it — release 427 sat at "Preparing metadata" for an hour with the
# machine idle, and its retry froze the same way (staging, 30 Dec 2026).
#
# So nothing this script runs writes to the terminal any more. Every line goes to the
# file, which cannot block, and a separate viewer shows the file on the terminal. If the
# terminal freezes or goes away only the viewer waits or dies; the deploy carries on. To
# see how far a run you cannot see has got:
#     tail -f backups/deploy-<stamp>.console.log
#
# The viewer is a few lines of shell, not `tail -f --pid`. Release 428 used that, and only
# where `tail --version` said GNU; on staging (an Ubuntu whose coreutils are not GNU's) the
# test failed, the script quietly went back to `tee`, and the 431 upgrade stalled the
# moment its SSH session dropped (31 Dec 2026). It asks nothing of `tail` beyond `-c +N`,
# and when both ends are a terminal there is no way back to `tee`.
trap '' HUP PIPE
VIEWER=""
_size() { local n; n="$(wc -c <"$1" 2>/dev/null || echo 0)"; echo "${n//[!0-9]/}"; }

# Show what is added to the file, from byte $1 on, until this script is gone. How far it
# has got is kept beside the file, so the end of the run can tell "still showing" from
# "stuck on a frozen terminal".
viewer() {
  set +eE +o pipefail; trap - ERR EXIT
  local pos="$1" size n
  printf '%s' "$pos" >"$CONSOLE.pos" 2>/dev/null
  while :; do
    size="$(_size "$CONSOLE")"
    if (( ${size:-0} > pos )); then
      # A piece at a time, so "how far" moves on a slow terminal as well as a fast one.
      n=$(( size - pos )); (( n <= 16384 )) || n=16384
      tail -c "+$((pos + 1))" "$CONSOLE" 2>/dev/null | head -c "$n" 2>/dev/null
      pos=$(( pos + n ))
      printf '%s' "$pos" >"$CONSOLE.pos" 2>/dev/null
    elif ! kill -0 "$2" 2>/dev/null; then
      break
    else
      sleep 0.3
    fi
  done
}

# At the end: let the viewer show what it has not shown yet (the summary is the part people
# read), then stop it. It is waited for only while it is getting somewhere: three seconds
# without progress means the terminal is frozen, and that must not hold the script. Every
# line is in the file either way.
viewer_done() {
  [[ -n "$VIEWER" ]] || return 0
  local i size pos last="" idle=0
  for i in $(seq 1 300); do
    sleep 0.2 || true
    size="$(_size "$CONSOLE")"
    pos="$(cat "$CONSOLE.pos" 2>/dev/null || echo 0)"
    (( ${pos:-0} < ${size:-0} )) || break
    if [[ "$pos" == "$last" ]]; then idle=$((idle + 1)); else idle=0; last="$pos"; fi
    (( idle < 15 )) || break
  done
  pkill -KILL -P "$VIEWER" 2>/dev/null || true
  kill -KILL "$VIEWER" 2>/dev/null || true
  rm -f "$CONSOLE.pos" 2>/dev/null || true
}
if [[ -t 1 || -t 2 ]] && mkdir -p "$BACKUPS" 2>/dev/null && : >>"${LOG%.log}.console.log" 2>/dev/null; then
  CONSOLE="${LOG%.log}.console.log"
  if [[ -t 1 && -t 2 ]]; then
    # The viewer starts while standard output is still the terminal, from where the file
    # ends NOW — worked out here, not on the viewer's line: what is written on the line of
    # a background command is worked out after it has started, by which time this script's
    # first lines are in the file and would be skipped. 9>&-: it must not hold the deploy
    # lock. Its own complaints (a helper stopped at the end) are nobody's business.
    VIEW_FROM="$(_size "$CONSOLE")"
    viewer "$VIEW_FROM" "$$" 9>&- 2>/dev/null &
    VIEWER=$!
    disown "$VIEWER" 2>/dev/null || true     # stopped at the end without a line about it
    exec >>"$CONSOLE" 2>&1
    trap viewer_done EXIT
  else
    # One of the two is a pipe or a file (… | less, > out.txt): keep both where the
    # caller sent them, with a copy beside the log. Nothing here can freeze on a terminal
    # the caller did not send it to.
    exec > >(trap - ERR; tee -a "$CONSOLE" || true) 2> >(trap - ERR; tee -a "$CONSOLE" >&2 || true)
  fi
fi

case "${1:-}" in
  fresh)      shift; cmd_fresh "$@" ;;
  upgrade)    shift; cmd_upgrade "$@" ;;
  rollback)   shift; preflight; do_rollback "${1:-}" ;;
  restore-db) shift; cmd_restore_db "$@" ;;
  restore-files) shift; cmd_restore_files "$@" ;;
  restore-vocx) shift; cmd_restore_vocx "$@" ;;
  restore-pulse) shift; cmd_restore_pulse "$@" ;;
  restore-docrag) shift; cmd_restore_docrag "$@" ;;
  restore-secrets) shift; cmd_restore_secrets "$@" ;;
  restore-plan)  cmd_restore_plan ;;
  backup)     preflight; backup_db >/dev/null; backup_files >/dev/null
              backup_vocx >/dev/null; backup_pulse >/dev/null; backup_docrag >/dev/null
              backup_secrets >/dev/null; snapshot_images >/dev/null
              say "${c_grn}backup complete${c_off} → $BACKUPS" ;;
  mirror-send)    shift; cmd_mirror_send "$@" ;;
  mirror-receive) shift; cmd_mirror_receive "$@" ;;
  mirror-undo)    cmd_mirror_undo ;;
  mirror-status)  cmd_mirror_status ;;
  status)     cmd_status ;;
  verify)     cmd_verify ;;
  *) sed -n '2,27p' "${BASH_SOURCE[0]}" | sed 's/^# \?//'; exit 1 ;;
esac
