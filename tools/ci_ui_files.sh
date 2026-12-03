#!/usr/bin/env bash
# The browser (Playwright) test files among the test files on stdin (one per line), one per line (#1093).
# CI runs them in the `ui` job, not in the pytest shards: browsers are heavy, and they need Chromium installed.
set -eu
while read -r f; do
  grep -qE 'playwright(\.sync_api|\.async_api)|sync_playwright|async_playwright' "$f" && echo "$f"
done | sort
exit 0
