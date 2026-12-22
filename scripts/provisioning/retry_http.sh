#!/usr/bin/env bash
# Bounded retries. Do not use the GET helper for mutating HTTP requests.

retryable_http_result() {
  local code="$1" status="$2"
  case "$code" in
    0)
      case "$status" in
        408|429|500|502|503|504) return 0 ;;
        *) return 1 ;;
      esac
      ;;
    # DNS, connection, timeout, interrupted transport.
    5|6|7|18|28|52|55|56) return 0 ;;
    *) return 1 ;;
  esac
}

retry_pause() {
  local attempt="$1"
  echo "Temporary GitHub API failure; retrying after attempt $attempt of 3." >&2
  sleep "$((attempt * 2))"
}

retry_http_get() {
  local attempt status code
  for attempt in 1 2 3; do
    code=0
    status=$(curl --connect-timeout 10 --max-time 30 "$@") || code=$?
    if [[ "$attempt" == 3 ]] || ! retryable_http_result "$code" "$status"; then
      if [[ "$code" != 0 ]]; then
        return "$code"
      fi
      printf '%s\n' "$status"
      return 0
    fi
    retry_pause "$attempt"
  done
}
