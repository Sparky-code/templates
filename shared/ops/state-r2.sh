#!/usr/bin/env bash
# Keep a job's SQLite state in Cloudflare R2 (or any S3-compatible store), for
# scheduled runs on GitHub Actions (each run starts on a fresh machine). For
# state that is private or too big for a git branch.
#   ops/state.sh restore <db> [key]   download and decompress <db>; warn and start empty if missing
#   ops/state.sh save <db> [key]      check <db>, keep the current object as backup/<key>, upload
# The database is stored zstd-compressed. key defaults to $R2_STATE_KEY, else state.db.zst.
# Env: R2_ENDPOINT (https://<account-id>.r2.cloudflarestorage.com, no bucket), R2_BUCKET,
# R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY. STATE_REQUIRE_EXISTING=1 makes restore fail
# when the object is missing instead of starting empty (for state that must never reset).
# Needs curl >= 7.75 (SigV4), zstd and sqlite3. Compatible with bash 3.2 (the macOS default).
set -euo pipefail

cmd="${1:-}"
db="${2:-}"
key="${3:-${R2_STATE_KEY:-state.db.zst}}"
if [[ -n "${3:-}" ]]; then key_from="the key argument"
elif [[ -n "${R2_STATE_KEY:-}" ]]; then key_from="R2_STATE_KEY"
else key_from="the default (R2_STATE_KEY is not set)"; fi
if [[ -z "$cmd" || -z "$db" ]]; then
  echo "usage: $0 restore|save <db> [key]" >&2
  exit 2
fi
: "${R2_ENDPOINT:?set R2_ENDPOINT}" "${R2_BUCKET:?set R2_BUCKET}"
: "${R2_ACCESS_KEY_ID:?set R2_ACCESS_KEY_ID}" "${R2_SECRET_ACCESS_KEY:?set R2_SECRET_ACCESS_KEY}"
url="${R2_ENDPOINT%/}/$R2_BUCKET"

# curl with SigV4 for R2 (region "auto"); the payload hash isn't computed.
s3() {
  curl --silent --show-error --retry 3 \
    --aws-sigv4 "aws:amz:auto:s3" --user "$R2_ACCESS_KEY_ID:$R2_SECRET_ACCESS_KEY" \
    -H "x-amz-content-sha256: UNSIGNED-PAYLOAD" "$@"
}

tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT

case "$cmd" in
  restore)
    code="$(s3 -o "$tmp" -w '%{http_code}' "$url/$key")" || code=000
    if [[ "$code" == 404 ]]; then
      if [[ "${STATE_REQUIRE_EXISTING:-}" == 1 ]]; then
        echo "r2://$R2_BUCKET/$key not found, and STATE_REQUIRE_EXISTING=1" >&2
        exit 1
      fi
      # Expected on a job's first run; otherwise usually a wrong key or bucket, so say so loudly.
      {
        echo "warning: no r2://$R2_BUCKET/$key (key from $key_from); starting with an empty database."
        echo "If this job already has state, check R2_STATE_KEY and R2_BUCKET before saving."
      } >&2
      exit 0
    fi
    if [[ "$code" != 200 ]]; then
      echo "could not download r2://$R2_BUCKET/$key (HTTP $code)" >&2
      exit 1
    fi
    mkdir -p "$(dirname "$db")"
    rm -f "$db"
    zstd -q -d "$tmp" -o "$db"
    echo "restored $db from r2://$R2_BUCKET/$key"
    ;;
  save)
    [[ -f "$db" ]] || { echo "no database at $db; nothing to save" >&2; exit 1; }
    check="$(sqlite3 "$db" "PRAGMA quick_check;" 2>&1)" || true
    if [[ "$check" != ok ]]; then
      echo "refusing to upload $db: quick_check failed:" >&2
      echo "$check" | head -5 >&2
      exit 1
    fi
    zstd -q -3 -T0 -f "$db" -o "$tmp"
    # Keep the previous version, so one bad run can be rolled back.
    code="$(s3 -X PUT -H "x-amz-copy-source: /$R2_BUCKET/$key" -o /dev/null -w '%{http_code}' \
      "$url/backup/$key")" || code=000
    case "$code" in
      200) ;;
      404) echo "no previous r2://$R2_BUCKET/$key to back up" ;;
      *) echo "warning: backup of r2://$R2_BUCKET/$key failed (HTTP $code)" >&2 ;;
    esac
    code="$(s3 -T "$tmp" -o /dev/null -w '%{http_code}' "$url/$key")" || code=000
    if [[ "$code" != 200 ]]; then
      echo "upload to r2://$R2_BUCKET/$key failed (HTTP $code)" >&2
      exit 1
    fi
    echo "saved $db to r2://$R2_BUCKET/$key"
    ;;
  *)
    echo "usage: $0 restore|save <db> [key]" >&2
    exit 2
    ;;
esac
