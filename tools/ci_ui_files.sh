#!/usr/bin/env bash
# The browser (Playwright) test files among the test files on stdin (one per line), one per line (#1093).
# (Also the files that borrow another test file's browser fixture or browser_page: a failure to list one here shows up
# as a pytest shard failing on the CI guard in tests/conftest.py.)
# CI runs them in the `ui` job, not in the pytest shards: browsers are heavy, and they need Chromium installed.
set -eu
while read -r f; do
  grep -qE 'playwright(\.sync_api|\.async_api)|sync_playwright|async_playwright|^from tests\.[a-z_0-9]+ import .*\b(browser|browser_page)\b' "$f" && echo "$f"
done | sort
exit 0
