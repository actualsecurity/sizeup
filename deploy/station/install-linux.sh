#!/usr/bin/env bash
# sizeup STATION installer for Linux: Ubuntu 24.04 (WSL2 on the Windows box) or Debian / Raspberry Pi
# OS (arm64). apt-based. Run as root; safe to run again at any time (= repair). deploy/station/README.md.
#
#   install-linux.sh [options]
#     --ref REF            branch or tag of the sizeup repo to run (default: main; kept for updates)
#     --repo URL           the repo (default git@github.com:actualsecurity/sizeup.git, read with a
#                          deploy key the installer makes and asks you to add on GitHub)
#     --from-dir DIR       use this sizeup checkout / copy instead of cloning (no deploy key; CI)
#     --model NAME         whisper model: small.en-q5_1 (default) | large-v3-turbo-q5_0 | base.en
#     --update             fetch the ref, build its release beside the running one, switch, restart
#     --secrets            only (re)enter the hub token and the Cloudflare Access service token
#     --rebuild            rebuild rtl-sdr, trunk-recorder, whisper.cpp and readsb even if up to date
#     --ci                 CI: no systemd enable/start, no hardware, no prompts, no deploy key
#     --wsl-prepare        (install-windows.ps1) only write /etc/wsl.conf (systemd on), then exit
#     --stage SHA          (the auto-updater) build release SHA beside the running one and preflight
#                          it; nothing the running station uses is touched
#     --activate NAME      (the auto-updater) switch to the staged release NAME: system files, the
#                          build links, /opt/sizeup/current, one restart
#
# Side-by-side releases (README "Updating"): each commit gets its own /opt/sizeup/releases/<sha> (the
# code from git and its own venv, root-owned); /opt/sizeup/current points at the one that runs and is
# swapped with one rename. rtl-sdr-blog, trunk-recorder, whisper.cpp and readsb are built into
# /opt/sizeup/builds/<name>-<tag>-<commit>, once per pinned version, behind the links
# /opt/sizeup/{rtl-sdr,trunk-recorder,whisper,readsb} the config and the units use. whisper-server,
# trunk-recorder and readsb are services of their own: a switch restarts each only when what it runs changed.
#
# Everything it says goes to /var/log/sizeup-install.log too. Secrets are read with hidden input,
# written only to /etc/sizeup/station.env (root 0600) and never printed or logged.
set -euo pipefail
set +x
umask 022

# -- pinned versions -------------------------------------------------------------------------------
# rtl-sdr-blog: the RTL-SDR Blog fork of librtlsdr / rtl_fm (V4 support on any distro)
RTLSDR_REPO="https://github.com/rtlsdrblog/rtl-sdr-blog.git"
RTLSDR_TAG="v1.3.6"
RTLSDR_COMMIT="240bd0e1e6d9f64361b6949047468958cd08aa31"
# trunk-recorder (P25: Fire/EMS 15), with its built-in plugins (unit_script: who keyed up, live)
TR_REPO="https://github.com/TrunkRecorder/trunk-recorder.git"
TR_TAG="v5.2.0"
TR_COMMIT="7f9e21ecfa445e568371cef3153a07887c36b380"
# ... with one change of ours (#638), applied to the pinned source before the build. 5.2.0 ends a transmission only on a
# terminator: P25 Phase 1's TDU, or on Phase 2 MAC_HANGTIME (MAC_END_PTT doesn't end one). When that isn't decoded and
# the next radio keys up on the same voice channel, the new radio's ID only replaces the transmission's (all of it is
# then the later radio's: one srcList entry). The patch (gr_blocks/transmission_sink.*) can end the transmission where
# the new talker's ID came in, per system: SIZEUP_TR_SPLIT in trunk-recorder's environment, which sizeup's supervisor
# sets from the system's config.json ("sizeup": {"split": "off" | "log" | "on"}; deploy/trunk-recorder/README.md):
#   off   stock 5.2.0
#   log   stock, and it logs "sizeup split (log): would split: prev <id> -> new <id>, <n> samples into transmission"
#         (and "ID flip" / "ID alias" where a radio's IDs differ on one key-up)
#   on    the cut: the call JSON lists each talker at its own pos; it logs "Unit ID changed on Voice Channel, ext: <id>"
#         (sizeup/radio/live.py names that talker at once)
# A new ID is a new talker only when the current one's ID came from the voice channel (not a grant alone), at least a
# second into its turn, and the new ID is heard again (or a second passes) with no flip back to the current one's.
# Also (#986), per system: SIZEUP_TR_PERTX=1 (the supervisor sets it from "sizeup": {"per_tx": "log" | "on"}) hands each
# transmission on as it ends: its WAV (whole then: closed, its header's lengths written) hard-linked into
# <captureDir>/sizeup-tx/<call>-t<k>.wav, then <call>-t<k>.json beside it (tmp + rename), <call> the call file's own stem
# and k its srcList index. Unset: nothing written (sizeup/radio/p25.py CallIngest reads them).
# And (#1036), the live tap: SIZEUP_TR_LIVE=<run dir> (per system, from "sizeup": {"live": "on"}) sends each transmission
# of a talkgroup listed in <run dir>/live_want.json, as its WAV is written, in datagrams to <run dir>/live.sock
# (non-blocking: dropped and counted, never waited for). Every WAV sample goes through one write helper, so the WAV bytes
# are the same with it on or off. Unset: off (deploy/trunk-recorder/README.md, "Live tap"; sizeup/radio/trlive.py).
# .github/scripts/tr_split_test.cc tests it on the real sink (CI, station-update.sh). The build's name and its
# .sizeup-build carry the patch's hash: a change to it is a new build (an older release keeps the one it ran with), made
# in the same source tree (only what the patch touches is compiled again). An empty tr_patch builds stock 5.2.0.
tr_patch() {
  cat <<'PATCH'
diff --git a/trunk-recorder/gr_blocks/transmission_sink.cc b/trunk-recorder/gr_blocks/transmission_sink.cc
index 4e8c2ba..c11bd25 100644
--- a/trunk-recorder/gr_blocks/transmission_sink.cc
+++ b/trunk-recorder/gr_blocks/transmission_sink.cc
@@ -35,6 +35,23 @@
 #include <stdexcept>
 #include <stdio.h>
 #include <chrono>
+#include <algorithm>
+#include <cstdio>
+#include <cstdlib>
+#include <atomic>
+#include <cstddef>
+#include <cerrno>
+#include <memory>
+#include <mutex>
+#include <thread>
+#include <unordered_map>
+#include <unordered_set>
+#include <random>
+#include <sys/socket.h>
+#include <sys/stat.h>
+#include <sys/un.h>
+#include <unistd.h>
+#include <json.hpp>
 
 // win32 (mingw/msvc) specific
 #ifdef HAVE_IO_H
@@ -55,6 +72,258 @@
 
 namespace gr {
 namespace blocks {
+// sizeup (#1036) the live tap. SIZEUP_TR_LIVE=<run dir> (sizeup's supervisor sets it for a system whose config.json
+// says "sizeup": {"live": "on"}): each transmission of a wanted talkgroup is sent, as it is written to its WAV, in
+// datagrams to the Unix datagram socket <run dir>/live.sock (deploy/trunk-recorder/README.md, "Live tap"). What is
+// wanted is <run dir>/live_want.json, {"until": <epoch s>, "tgs": {"<short_name>": [tg, ...]}}, which the station
+// writes (tmp + rename): one watcher thread reads it again when it changes and publishes it. An until that has passed,
+// no file or one that doesn't parse: nothing wanted. A datagram the socket won't take now (full, no receiver) is
+// dropped and counted: never waited for, never sent again. Unset: off, nothing of this runs.
+static const size_t LIVE_MAX = 2000;           // samples in one audio datagram: 24 + 4000 bytes (250 ms at 8 kHz)
+static const int LIVE_POLL_MS = 200;           // how often the watcher looks at live_want.json
+static const unsigned char LIVE_MAGIC[4] = {'S', 'Z', 'L', 'V'};
+static const unsigned char LIVE_VERSION = 1;
+static const size_t LIVE_HEAD = 16;            // magic, version, type, 2 reserved, the stream id (u64)
+enum { LIVE_START = 1, LIVE_AUDIO = 2, LIVE_END = 3 };
+enum { LIVE_NORMAL = 0, LIVE_ENCRYPTED = 1, LIVE_IGNORED = 2, LIVE_DROPPED = 3 };
+
+struct sizeup_live_want {
+  std::int64_t until_ms;
+  std::unordered_map<std::string, std::unordered_set<long>> tgs; // short_name -> talkgroups
+};
+
+namespace {
+typedef std::shared_ptr<const sizeup_live_want> LiveWantPtr;
+struct LiveTap {                               // made once, never freed (the watcher outlives every sink)
+  std::string dir;
+  std::string want_path;
+  int fd = -1;
+  sockaddr_un addr;
+  socklen_t addr_len = 0;
+  std::uint64_t nonce = 0;                     // this process's, the stream ids' high 32 bits
+  LiveWantPtr want;                            // the published one: std::atomic_store by the watcher, and
+  std::atomic<std::uint64_t> gen{0};           // bumped after: a sink loads `want` again only when this changed
+  std::atomic<bool> any{false};                // want is set: the sinks' first look, nothing else when false
+  std::mutex poll_mutex;                       // the watcher's own state, below
+  bool seen = false;
+  struct stat seen_st;
+  LiveWantPtr parsed;
+  std::vector<LiveWantPtr> retired;            // let go of here only once no sink holds it (use_count 1)
+  std::chrono::steady_clock::time_point report_at;
+  std::atomic<std::uint64_t> sent{0}, dropped{0}, streams{0}, encrypted{0}, ids{0};
+  std::uint64_t reported[4] = {0, 0, 0, 0};
+};
+LiveTap *g_live = nullptr;
+std::once_flag g_live_once;
+
+std::int64_t live_now_ms() {
+  return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::system_clock::now().time_since_epoch()).count();
+}
+
+bool live_same_file(const struct stat &a, const struct stat &b) {
+#ifdef __APPLE__
+  return a.st_ino == b.st_ino && a.st_size == b.st_size && a.st_mtimespec.tv_sec == b.st_mtimespec.tv_sec &&
+         a.st_mtimespec.tv_nsec == b.st_mtimespec.tv_nsec;
+#else
+  return a.st_ino == b.st_ino && a.st_size == b.st_size && a.st_mtim.tv_sec == b.st_mtim.tv_sec &&
+         a.st_mtim.tv_nsec == b.st_mtim.tv_nsec;
+#endif
+}
+
+// live_want.json: {"until": <epoch s>, "tgs": {"<short_name>": [tg, ...]}}; anything else, or anything thrown: null
+LiveWantPtr live_parse(const std::string &path) {
+  std::FILE *f = nullptr;
+  try {
+    f = std::fopen(path.c_str(), "rb");
+    if (!f) {
+      return nullptr;
+    }
+    std::string text;
+    char buf[4096];
+    size_t n;
+    while ((n = std::fread(buf, 1, sizeof buf, f)) > 0 && text.size() < (1u << 20)) {
+      text.append(buf, n);
+    }
+    std::fclose(f);
+    f = nullptr;
+    nlohmann::json j = nlohmann::json::parse(text, nullptr, false);
+    if (j.is_discarded() || !j.is_object() || !j.contains("until") || !j["until"].is_number() || !j.contains("tgs") ||
+        !j["tgs"].is_object()) {
+      return nullptr;
+    }
+    std::shared_ptr<sizeup_live_want> w = std::make_shared<sizeup_live_want>();
+    w->until_ms = (std::int64_t)std::llround(j["until"].get<double>() * 1000.0);
+    for (auto &sys : j["tgs"].items()) {
+      if (!sys.value().is_array()) {
+        return nullptr;
+      }
+      std::unordered_set<long> &tgs = w->tgs[sys.key()];
+      for (auto &tg : sys.value()) {
+        if (!tg.is_number_integer()) {
+          return nullptr;
+        }
+        tgs.insert(tg.get<long>());
+      }
+    }
+    return w;
+  } catch (...) {
+    if (f) {
+      std::fclose(f);
+    }
+    return nullptr;
+  }
+}
+
+void live_retire(LiveTap &g, const LiveWantPtr &old) {
+  if (old && std::find(g.retired.begin(), g.retired.end(), old) == g.retired.end()) {
+    g.retired.push_back(old);
+  }
+}
+
+void live_report() {
+  LiveTap &g = *g_live;
+  std::uint64_t now[4] = {g.sent.load(), g.dropped.load(), g.streams.load(), g.encrypted.load()};
+  BOOST_LOG_TRIVIAL(info) << "sizeup live: last hour: " << (now[0] - g.reported[0]) << " datagrams sent, "
+                          << (now[1] - g.reported[1]) << " dropped, " << (now[2] - g.reported[2]) << " streams ("
+                          << (now[3] - g.reported[3]) << " ended encrypted)";
+  std::copy(now, now + 4, g.reported);
+}
+
+void live_send(const unsigned char *buf, size_t n) {
+  int flags = MSG_DONTWAIT;
+#ifdef MSG_NOSIGNAL
+  flags |= MSG_NOSIGNAL;
+#endif
+  if (::sendto(g_live->fd, buf, n, flags, (const sockaddr *)&g_live->addr, g_live->addr_len) == (ssize_t)n) {
+    g_live->sent++;
+  } else {
+    g_live->dropped++; // EAGAIN (full), ENOENT / ECONNREFUSED (no receiver), anything else: dropped, never waited for
+  }
+}
+
+void live_le16(unsigned char *p, std::uint16_t v) {
+  p[0] = (unsigned char)v;
+  p[1] = (unsigned char)(v >> 8);
+}
+void live_le32(unsigned char *p, std::uint32_t v) {
+  live_le16(p, (std::uint16_t)v);
+  live_le16(p + 2, (std::uint16_t)(v >> 16));
+}
+void live_le64(unsigned char *p, std::uint64_t v) {
+  live_le32(p, (std::uint32_t)v);
+  live_le32(p + 4, (std::uint32_t)(v >> 32));
+}
+// the LIVE_HEAD bytes every datagram starts with: magic, version, type, 2 reserved, the stream id
+void live_head(unsigned char *p, int type, std::uint64_t id) {
+  std::memcpy(p, LIVE_MAGIC, 4);
+  p[4] = LIVE_VERSION;
+  p[5] = (unsigned char)type;
+  p[6] = 0;
+  p[7] = 0;
+  live_le64(p + 8, id);
+}
+
+// at most max bytes of s, cut where a UTF-8 character starts
+size_t live_utf8_cut(const char *s, size_t n, size_t max) {
+  if (n <= max) {
+    return n;
+  }
+  while (max > 0 && (((unsigned char)s[max]) & 0xC0) == 0x80) {
+    max--;
+  }
+  return max;
+}
+
+bool live_init(const char *dir) {
+  std::call_once(g_live_once, [dir]() {
+    LiveTap *g = new LiveTap();
+    g->dir = dir;
+    g->want_path = g->dir + "/live_want.json";
+    std::string sock = g->dir + "/live.sock";
+    std::memset(&g->addr, 0, sizeof g->addr);
+    g->addr.sun_family = AF_UNIX;
+    if (sock.size() >= sizeof g->addr.sun_path) {
+      BOOST_LOG_TRIVIAL(error) << "sizeup live: off: the socket path is too long: " << sock;
+      return;
+    }
+    std::memcpy(g->addr.sun_path, sock.c_str(), sock.size() + 1);
+    g->addr_len = (socklen_t)(offsetof(sockaddr_un, sun_path) + sock.size() + 1);
+    g->fd = ::socket(AF_UNIX, SOCK_DGRAM, 0);
+    if (g->fd < 0) {
+      BOOST_LOG_TRIVIAL(error) << "sizeup live: off: no socket (" << std::strerror(errno) << ")";
+      return;
+    }
+    ::fcntl(g->fd, F_SETFD, FD_CLOEXEC);
+    ::fcntl(g->fd, F_SETFL, ::fcntl(g->fd, F_GETFL) | O_NONBLOCK);
+    int sndbuf = 1 << 18;
+    ::setsockopt(g->fd, SOL_SOCKET, SO_SNDBUF, &sndbuf, sizeof sndbuf);
+    // stream ids unique across the trunk-recorders sharing one socket (one per system): a random high half
+    try {
+      std::random_device rd;
+      g->nonce = (std::uint64_t)rd();
+    } catch (...) {
+      g->nonce = (std::uint64_t)::getpid() ^ (std::uint64_t)live_now_ms();
+    }
+    g->nonce &= 0xffffffffu;
+    g->report_at = std::chrono::steady_clock::now() + std::chrono::hours(1);
+    g_live = g;
+    BOOST_LOG_TRIVIAL(info) << "sizeup live: on: wanted " << g->want_path << ", datagrams to " << sock;
+    std::thread([]() {
+      for (;;) {
+        try {
+          transmission_sink::sizeup_live_poll();
+        } catch (...) {
+          // never dies: the next look tries again
+        }
+        std::this_thread::sleep_for(std::chrono::milliseconds(LIVE_POLL_MS));
+      }
+    }).detach();
+  });
+  return g_live != nullptr;
+}
+} // namespace
+
+// One look at live_want.json (the watcher thread's, every LIVE_POLL_MS): read again when it changed (inode, size or
+// mtime), and what is wanted now published (an until that has passed: nothing). A version no sink holds any more is
+// let go of here, never in a sink's work(). Hourly, the counts are logged.
+void transmission_sink::sizeup_live_poll() {
+  if (!g_live) {
+    return;
+  }
+  LiveTap &g = *g_live;
+  std::lock_guard<std::mutex> lock(g.poll_mutex);
+  struct stat st;
+  if (::stat(g.want_path.c_str(), &st) != 0) {
+    g.seen = false;
+    live_retire(g, g.parsed);
+    g.parsed.reset();
+  } else if (!g.seen || !live_same_file(st, g.seen_st)) {
+    g.seen = true;
+    g.seen_st = st;
+    live_retire(g, g.parsed);
+    g.parsed = live_parse(g.want_path);
+  }
+  LiveWantPtr now = (g.parsed && g.parsed->until_ms > live_now_ms() && !g.parsed->tgs.empty()) ? g.parsed : nullptr;
+  if (now != g.want) {
+    live_retire(g, g.want);
+    std::atomic_store(&g.want, now);
+    g.gen.fetch_add(1, std::memory_order_release);
+    g.any.store(now != nullptr, std::memory_order_release);
+  }
+  g.retired.erase(std::remove_if(g.retired.begin(), g.retired.end(), [](const LiveWantPtr &p) { return p.use_count() == 1; }),
+                  g.retired.end());
+  if (std::chrono::steady_clock::now() >= g.report_at) {
+    g.report_at += std::chrono::hours(1);
+    live_report();
+  }
+}
+
+void transmission_sink::sizeup_live_counts(std::uint64_t *sent, std::uint64_t *dropped, std::uint64_t *streams) {
+  *sent = g_live ? g_live->sent.load() : 0;
+  *dropped = g_live ? g_live->dropped.load() : 0;
+  *streams = g_live ? g_live->streams.load() : 0;
+}
+
 transmission_sink::sptr
 transmission_sink::make(int n_channels, unsigned int sample_rate, int bits_per_sample) {
   return gnuradio::get_initial_sptr(new transmission_sink(n_channels, sample_rate, bits_per_sample));
@@ -77,6 +346,462 @@ transmission_sink::transmission_sink(int n_channels, unsigned int sample_rate, i
   d_slot = -1;
   d_termination_flag = false;
   state = AVAILABLE;
+  const char *split = std::getenv("SIZEUP_TR_SPLIT");
+  d_split_mode = (split && !std::strcmp(split, "on")) ? 2 : ((split && !std::strcmp(split, "log")) ? 1 : 0);
+  d_cand_src = -1;
+  d_cand_pos = 0;
+  d_cand_seen = 0;
+  d_talker_start = 0;
+  d_split_drop = false;
+  d_conventional = false;
+  const char *pertx = std::getenv("SIZEUP_TR_PERTX");
+  d_pertx = pertx && !std::strcmp(pertx, "1");
+  d_live_want = false;
+  d_live_stream = false;
+  d_live_blocked = false;
+  d_live_id = 0;
+  d_live_off = 0;
+  d_live_gen = 0;
+  const char *live = std::getenv("SIZEUP_TR_LIVE");
+  d_live_enabled = live && *live && (n_channels == 1) && live_init(live);
+  if (d_live_enabled) {
+    d_live_buf.reserve(LIVE_MAX); // the one allocation: never grown (sent when full)
+  }
+}
+
+// sizeup (#638). trunk-recorder ends a transmission only on a terminator (Phase 1 TDU; Phase 2 MAC_HANGTIME). When
+// none is decoded and the next radio keys up on the same voice channel, stock 5.2.0 only swaps in its ID: both
+// talkers in one transmission, credited to the later one. SIZEUP_TR_SPLIT=on ends the transmission where the new
+// talker's ID came in; =log keeps stock behaviour and logs where it would have; unset or off: stock.
+// A new ID is a new talker only when the current talker's ID came from the voice channel (not only from a grant), it
+// comes SPLIT_EARLY_S or more into the current talker's turn, and it is heard again (or SPLIT_HOLD_S passes, or the
+// transmission ends) with no flip back to the current talker's ID in between. Its samples are held back until then;
+// a flip back (a roaming radio's two IDs) makes it the same talker.
+static const double SPLIT_EARLY_S = 1.0;
+static const double SPLIT_HOLD_S = 1.0;
+
+int transmission_sink::split_on_src(long src, long pos) {
+  std::string loghdr = log_header(d_current_call_short_name, d_current_call_num, d_current_call_talkgroup_display, d_current_call_freq);
+  if (std::find(d_talker_ids.begin(), d_talker_ids.end(), src) != d_talker_ids.end()) {
+    if (d_cand_src != -1) {
+      BOOST_LOG_TRIVIAL(info) << loghdr << "sizeup split: ID flip " << d_cand_src << " ~ " << src << ", the same talker";
+      d_talker_ids.push_back(d_cand_src);
+      d_cand_src = -1;
+      split_keep();
+    }
+    return 0;
+  }
+  if (d_talker_ids.empty()) { // the current ID came from a grant, or there is none: the voice channel's replaces it
+    d_talker_ids.push_back(src);
+    return 0;
+  }
+  if ((d_cand_src == -1) && (pos - d_talker_start < (long)(SPLIT_EARLY_S * d_sample_rate * d_nchans))) {
+    BOOST_LOG_TRIVIAL(info) << loghdr << "sizeup split: ID alias " << d_talker_ids.back() << " ~ " << src << ", " << (pos - d_talker_start) << " samples into the talker's turn";
+    d_talker_ids.push_back(src);
+    return 0;
+  }
+  if (d_cand_src == -1) {
+    d_cand_src = src;
+    d_cand_pos = pos;
+    d_cand_seen = 1;
+    return 0;
+  }
+  if (d_cand_src == src) {
+    return (++d_cand_seen >= 2) ? 1 : 0;
+  }
+  d_cand_src = src; // a third ID: the change still began at d_cand_pos
+  d_cand_seen = 1;
+  return 0;
+}
+
+// The new talker settled. on: the earlier talker's transmission ends where the new ID came in, the held samples start
+// the new one. log: only said.
+void transmission_sink::split_cut() {
+  std::string loghdr = log_header(d_current_call_short_name, d_current_call_num, d_current_call_talkgroup_display, d_current_call_freq);
+  long next = d_cand_src;
+  long prev = d_talker_ids.empty() ? curr_src_id : d_talker_ids.back();
+  if (d_split_mode != 2) {
+    BOOST_LOG_TRIVIAL(info) << loghdr << "sizeup split (log): would split: prev " << prev << " -> new " << next << ", " << d_cand_pos << " samples into transmission";
+    d_talker_ids.assign(1, next);
+    d_talker_start = d_cand_pos;
+    d_cand_src = -1;
+    return;
+  }
+  BOOST_LOG_TRIVIAL(info) << loghdr << "Unit ID changed on Voice Channel, ext: " << next << "\tprevious: " << prev << "\t samples: " << d_cand_pos;
+  std::vector<int16_t> held;
+  held.swap(d_pending);
+  d_cand_src = -1;
+  end_transmission_now(); // the earlier talker's
+  curr_src_id = next;
+  d_talker_ids.assign(1, next);
+  if (!held.empty() && begin_transmission((long)held.size())) {
+    for (size_t k = 0; k < held.size(); k++) {
+      sizeup_write(held[k]);
+    }
+  }
+}
+
+// The new ID was the same talker after all: the held samples are its.
+void transmission_sink::split_keep() {
+  if (d_fp) {
+    for (size_t k = 0; k < d_pending.size(); k++) {
+      sizeup_write(d_pending[k]);
+    }
+  }
+  d_pending.clear();
+}
+
+// (as dowork's IDLE branch) a new transmission file; its start set back by the samples held for it
+bool transmission_sink::begin_transmission(long held) {
+  if (d_fp) {
+    close_wav(false);
+  }
+  auto now_sys = std::chrono::system_clock::now();
+  d_start_time_ms = std::chrono::duration_cast<std::chrono::milliseconds>(now_sys.time_since_epoch()).count() -
+                    (std::int64_t)(1000.0 * held / ((double)d_sample_rate * (double)d_nchans));
+  d_start_time = static_cast<time_t>(d_start_time_ms / 1000);
+  create_filename();
+  if (!open_internal(current_filename.c_str())) {
+    BOOST_LOG_TRIVIAL(error) << "can't open file";
+    return false;
+  }
+  state = RECORDING;
+  return true;
+}
+
+void transmission_sink::write_span(gr_vector_const_void_star &input_items, int a, int b) {
+  if ((b <= a) || d_split_drop || ((state != IDLE) && (state != RECORDING))) {
+    return; // IGNORE, STOPPED, AVAILABLE: dropped, as stock does
+  }
+  if ((state == IDLE) && !begin_transmission(0)) {
+    return;
+  }
+  if (!d_fp) {
+    return;
+  }
+  int n_in_chans = input_items.size();
+  long hold = (long)(SPLIT_HOLD_S * d_sample_rate * d_nchans);
+  for (int k = a; k < b; k++) {
+    for (int chan = 0; chan < d_nchans; chan++) {
+      int16_t sample = (chan < n_in_chans) ? ((const int16_t *)input_items[chan])[k] : 0;
+      if (d_cand_src != -1) {
+        d_pending.push_back(sample);
+      } else {
+        sizeup_write(sample);
+      }
+    }
+    if ((d_cand_src != -1) && ((long)d_pending.size() >= hold)) {
+      split_cut(); // neither heard again nor flipped back: the new talker
+      if (!d_fp) {
+        return; // its file couldn't be opened: nothing to write to
+      }
+    }
+  }
+  d_last_write_time = std::chrono::steady_clock::now();
+}
+
+// A terminator's chunk is over: the transmission ends (an ignored stretch is over: back to idle).
+void transmission_sink::split_terminate() {
+  d_split_drop = false;
+  if (state == IGNORE) {
+    state = IDLE;
+    return;
+  }
+  if ((d_sample_count > 0) || !d_pending.empty()) {
+    end_transmission();
+  }
+}
+
+// SIZEUP_TR_SPLIT=on, a trunked call: the window is cut at its tags and each tag acts where it is. A terminator comes
+// at the start of the chunk holding the last voice: the transmission ends at the next tag, or the window's end.
+int transmission_sink::work_split(int noutput_items, gr_vector_const_void_star &input_items) {
+  gr::thread::scoped_lock guard(d_mutex);
+  std::string loghdr = log_header(d_current_call_short_name, d_current_call_num, d_current_call_talkgroup_display, d_current_call_freq);
+  if (!d_current_call || (state == STOPPED) || (state == AVAILABLE)) {
+    return noutput_items;
+  }
+  if (d_live_enabled) {
+    live_work(); // sizeup (#1036)
+  }
+  std::vector<gr::tag_t> tags;
+  get_tags_in_window(tags, 0, 0, noutput_items);
+  pmt::pmt_t src_id_key(pmt::intern("src_id"));
+  pmt::pmt_t grp_id_key(pmt::intern("grp_id"));
+  pmt::pmt_t terminate_key(pmt::intern("terminate"));
+  pmt::pmt_t spike_count_key(pmt::intern("spike_count"));
+  pmt::pmt_t error_count_key(pmt::intern("error_count"));
+  // at one offset: the ending transmission's error counts, then its terminator, then the rest (a new ID there is the
+  // next transmission's)
+  auto rank = [&](const gr::tag_t &t) {
+    return (pmt::eq(spike_count_key, t.key) || pmt::eq(error_count_key, t.key)) ? 0 : (pmt::eq(terminate_key, t.key) ? 1 : 2);
+  };
+  std::stable_sort(tags.begin(), tags.end(), [&](const gr::tag_t &x, const gr::tag_t &y) {
+    return (x.offset != y.offset) ? (x.offset < y.offset) : (rank(x) < rank(y));
+  });
+  int cursor = 0;
+  bool term = false;
+  int term_at = 0;
+  for (unsigned int i = 0; i < tags.size(); i++) {
+    int rel = (int)(tags[i].offset - nitems_read(0));
+    if (rel > cursor) {
+      write_span(input_items, cursor, rel);
+      cursor = rel;
+    }
+    if (term && (rel > term_at)) {
+      split_terminate();
+      term = false;
+    }
+    if (pmt::eq(grp_id_key, tags[i].key)) {
+      long grp_id = pmt::to_long(tags[i].value);
+      if (((state == RECORDING) || (state == IDLE)) && (d_current_call_talkgroup_encoded != grp_id)) {
+        BOOST_LOG_TRIVIAL(info) << loghdr << "GROUP MISMATCH -  Recorder TG: " << d_current_call_talkgroup_encoded << " Received TG: " << grp_id << " Recorder state: " << format_state(state) << " incoming: " << noutput_items;
+        if ((d_sample_count > 0) || !d_pending.empty()) {
+          BOOST_LOG_TRIVIAL(info) << loghdr << "Ending Transmission and IGNORING Rest - count: " << d_sample_count;
+          end_transmission();
+        }
+        state = IGNORE;
+      }
+    } else if (pmt::eq(src_id_key, tags[i].key)) {
+      long src_id = pmt::to_long(tags[i].value);
+      if ((state == RECORDING) || (state == IDLE)) {
+        if (split_on_src(src_id, d_sample_count + (long)d_pending.size()) == 1) {
+          split_cut();
+        } else if (d_cand_src == -1) {
+          curr_src_id = src_id; // the latest ID heard (stock), while no new talker is pending
+        }
+      } else if (curr_src_id == -1) {
+        curr_src_id = src_id;
+      }
+    } else if (pmt::eq(terminate_key, tags[i].key)) {
+      // a new talker's ID at the terminator's own offset: the transmission ended before this chunk, which is the
+      // new talker's (no short piece of it on the earlier one)
+      bool next_here = false;
+      for (unsigned int j = i + 1; j < tags.size() && tags[j].offset == tags[i].offset; j++) {
+        if (pmt::eq(src_id_key, tags[j].key)) {
+          long id = pmt::to_long(tags[j].value);
+          next_here = next_here || (!d_talker_ids.empty() &&
+                                    std::find(d_talker_ids.begin(), d_talker_ids.end(), id) == d_talker_ids.end());
+        }
+      }
+      if (next_here) {
+        split_terminate();
+        term = false;
+      } else if (!term) {
+        term = true;
+        term_at = rel;
+        d_split_drop = (state != IGNORE) && (d_sample_count == 0) && d_pending.empty();
+      }
+    } else if (state == RECORDING) {
+      if (pmt::eq(spike_count_key, tags[i].key)) {
+        d_spike_count = pmt::to_long(tags[i].value);
+      } else if (pmt::eq(error_count_key, tags[i].key)) {
+        d_error_count = pmt::to_long(tags[i].value);
+      }
+    }
+  }
+  write_span(input_items, cursor, noutput_items);
+  if (term) {
+    split_terminate();
+  }
+  live_flush(); // sizeup (#1036): this work()'s audio
+  return noutput_items;
+}
+
+// sizeup (#986). SIZEUP_TR_PERTX=1: each transmission is handed on when it ends (a terminator, the patch's cut, a group
+// mismatch, the call's end), not only in the call's WAV at the call's end. Its WAV is complete then (close_wav wrote
+// the header's lengths and closed it; nothing rewrites it later: the call WAV is a new file made from it). It is linked
+// (a hard link: trunk-recorder removes its own at the call's end) into <captureDir>/sizeup-tx/ as
+// "<call>-t<k>.wav", then "<call>-t<k>.json" is written beside it (tmp + rename: once it is there, both are whole).
+// <call> is the call file's own stem as the concluder will name it (default filenameFormat: talkgroup, the first
+// transmission's start, freq, TDMA slot, call number); k is the transmission's index in the call, which is its
+// srcList / freqList index in the call JSON (minTransmissionDuration 0: none is dropped). Unset or anything else:
+// stock, nothing written. A part that can't be written is left to the call's end (an error line says so).
+// The call's file stem (sizeup_emit's <call>, the live tap's): the concluder's default filenameFormat from the call's
+// talkgroup, its start (the earliest transmission start: of those ended so far, and also_ms, the open one's, when > 0),
+// freq, TDMA slot and call number. One helper, so a live stream (#1036) names the very part (#986) it becomes.
+void transmission_sink::sizeup_stem(char *stem, size_t size, std::int64_t also_ms) {
+  std::int64_t first_ms = (also_ms > 0) ? also_ms : 0;
+  for (const Transmission &x : transmission_list) {
+    if (x.start_time_ms > 0 && (first_ms == 0 || x.start_time_ms < first_ms)) {
+      first_ms = x.start_time_ms;
+    }
+  }
+  int slot = d_current_call->get_tdma_slot();
+  if (slot != -1) {
+    snprintf(stem, size, "%ld-%lld.%03d_%lld.%d-call_%ld", d_current_call_talkgroup, (long long)(first_ms / 1000),
+             (int)(first_ms % 1000), (long long)std::llround(d_current_call_freq), slot, d_current_call_num);
+  } else {
+    snprintf(stem, size, "%ld-%lld.%03d_%lld-call_%ld", d_current_call_talkgroup, (long long)(first_ms / 1000),
+             (int)(first_ms % 1000), (long long)std::llround(d_current_call_freq), d_current_call_num);
+  }
+}
+
+void transmission_sink::sizeup_emit() {
+  if (!d_current_call || transmission_list.empty()) {
+    return;
+  }
+  const Transmission &t = transmission_list.back();
+  const size_t k = transmission_list.size() - 1;
+  int slot = d_current_call->get_tdma_slot();
+  char stem[256];
+  sizeup_stem(stem, sizeof stem, 0);
+  std::string base = std::string(stem) + "-t" + std::to_string(k);
+  boost::filesystem::path dir = boost::filesystem::path(d_current_call->get_capture_dir()) / "sizeup-tx";
+  boost::system::error_code ec;
+  boost::filesystem::create_directories(dir, ec);
+  boost::filesystem::path wav = dir / (base + ".wav");
+  if (!ec) {
+    boost::filesystem::create_hard_link(t.filename, wav, ec);
+  }
+  if (ec) {
+    BOOST_LOG_TRIVIAL(error) << "sizeup per-tx: " << base << " not handed on (" << ec.message() << "): left to the call's end";
+    return;
+  }
+  std::string json = (dir / (base + ".json")).string();
+  std::string tmp = json + ".tmp";
+  std::FILE *f = std::fopen(tmp.c_str(), "w");
+  if (!f) {
+    BOOST_LOG_TRIVIAL(error) << "sizeup per-tx: " << base << ".json not written: left to the call's end";
+    boost::filesystem::remove(wav, ec);
+    return;
+  }
+  std::fprintf(f, "{\"v\": 1, \"short_name\": \"%s\", \"talkgroup\": %ld, \"call_num\": %ld, \"call\": \"%s\", "
+                  "\"k\": %zu, \"src\": %ld, \"start_time_ms\": %lld, \"stop_time_ms\": %lld, \"samples\": %ld, "
+                  "\"rate\": %u, \"error_count\": %ld, \"spike_count\": %ld, \"freq\": %lld, \"slot\": %d, "
+                  "\"emergency\": %d, \"encrypted\": %d}\n",
+               d_current_call_short_name.c_str(), d_current_call_talkgroup, d_current_call_num, stem, k, t.source,
+               (long long)t.start_time_ms, (long long)t.stop_time_ms, t.sample_count, d_sample_rate, t.error_count,
+               t.spike_count, (long long)std::llround(d_current_call_freq), slot, d_current_call->get_emergency() ? 1 : 0,
+               d_current_call->get_encrypted() ? 1 : 0);
+  bool ok = !std::ferror(f);
+  ok = (std::fclose(f) == 0) && ok;
+  if (!ok || std::rename(tmp.c_str(), json.c_str()) != 0) {
+    BOOST_LOG_TRIVIAL(error) << "sizeup per-tx: " << base << ".json not written: left to the call's end";
+    std::remove(tmp.c_str());
+    boost::filesystem::remove(wav, ec);
+  }
+}
+
+// The one write path: every sample a transmission's WAV gets (stock dowork, the patch's write_span, split_cut,
+// split_keep) is written here, the WAV exactly as before; with the tap on and the talkgroup wanted, it is the live
+// stream's too, so a stream's offsets are its WAV's.
+inline void transmission_sink::sizeup_write(int16_t sample) {
+  wav_write_sample(d_fp, sample, d_bytes_per_sample);
+  d_sample_count++;
+  if (d_live_want) {
+    live_put(sample);
+  }
+}
+
+// (each work(), the tap on) is the call's talkgroup wanted. Nothing wanted: one relaxed load. Something: a relaxed
+// load of the version (the published want is loaded again only when it changed: once per file change), the clock
+// (a want whose until has passed is nothing, even before the watcher says so) and one lookup. A call that turned
+// encrypted ends its stream at once (encrypted) and the rest of the transmission is never sent; a talkgroup no longer
+// wanted ends it (ignored), and wanted again later in the transmission, a new stream starts where it is then.
+void transmission_sink::live_work() {
+  bool want = false;
+  if (g_live->any.load(std::memory_order_relaxed)) {
+    std::uint64_t gen = g_live->gen.load(std::memory_order_acquire);
+    if (gen != d_live_gen) {
+      d_live_cache = std::atomic_load(&g_live->want);
+      d_live_gen = gen;
+    }
+    if (d_live_cache && d_live_cache->until_ms > live_now_ms()) {
+      auto sys = d_live_cache->tgs.find(d_current_call_short_name);
+      want = (sys != d_live_cache->tgs.end()) && (sys->second.count(d_current_call_talkgroup) > 0);
+    }
+  }
+  if ((want || d_live_stream) && d_current_call->get_encrypted()) {
+    d_live_blocked = true;
+    live_end(LIVE_ENCRYPTED);
+    want = false;
+  } else if (!want && d_live_stream) {
+    live_end(LIVE_IGNORED);
+  }
+  d_live_want = want && !d_live_blocked;
+}
+
+void transmission_sink::live_put(int16_t sample) {
+  if (!d_live_stream) {
+    // start: the call, the transmission (k: its index in the call, as sizeup_emit numbers it) and where this stream
+    // begins in it (> 0: wanted mid-transmission)
+    char stem[256];
+    sizeup_stem(stem, sizeof stem, d_start_time_ms);
+    size_t sys_n = live_utf8_cut(d_current_call_short_name.data(), d_current_call_short_name.size(), 255);
+    size_t stem_n = live_utf8_cut(stem, std::strlen(stem), 255);
+    unsigned char b[44 + 255 + 255];
+    d_live_id = (g_live->nonce << 32) | (++g_live->ids & 0xffffffffu);
+    live_head(b, LIVE_START, d_live_id);
+    live_le32(b + 16, (std::uint32_t)d_current_call_talkgroup);
+    live_le32(b + 20, (std::uint32_t)transmission_list.size());
+    live_le32(b + 24, (std::uint32_t)(d_sample_count - 1));
+    live_le64(b + 28, (std::uint64_t)d_start_time_ms);
+    live_le32(b + 36, d_sample_rate);
+    b[40] = (unsigned char)(signed char)d_current_call->get_tdma_slot();
+    b[41] = d_current_call->get_emergency() ? 1 : 0;
+    b[42] = (unsigned char)sys_n;
+    b[43] = (unsigned char)stem_n;
+    std::memcpy(b + 44, d_current_call_short_name.data(), sys_n);
+    std::memcpy(b + 44 + sys_n, stem, stem_n);
+    live_send(b, 44 + sys_n + stem_n);
+    g_live->streams++;
+    d_live_stream = true;
+    d_live_buf.clear();
+  }
+  if (d_live_buf.empty()) {
+    d_live_off = d_sample_count - 1;
+  }
+  d_live_buf.push_back(sample);
+  if (d_live_buf.size() >= LIVE_MAX) {
+    live_flush();
+  }
+}
+
+// audio: the samples since the last one sent, at their offset in the transmission. The call is looked at again first:
+// one turned encrypted since this work() began gets its end (encrypted) instead, and none of these samples.
+void transmission_sink::live_flush() {
+  if (!d_live_stream || d_live_buf.empty()) {
+    return;
+  }
+  if (d_current_call && d_current_call->get_encrypted()) {
+    d_live_buf.clear();
+    d_live_blocked = true;
+    d_live_want = false;
+    live_end(LIVE_ENCRYPTED);
+    return;
+  }
+  unsigned char b[LIVE_HEAD + 8 + 2 * LIVE_MAX];
+  size_t n = d_live_buf.size();
+  live_head(b, LIVE_AUDIO, d_live_id);
+  live_le32(b + 16, d_live_off);
+  live_le16(b + 20, (std::uint16_t)n);
+  live_le16(b + 22, 0);
+  for (size_t i = 0; i < n; i++) {
+    live_le16(b + 24 + 2 * i, (std::uint16_t)d_live_buf[i]);
+  }
+  live_send(b, 24 + 2 * n);
+  d_live_buf.clear();
+}
+
+// end: the rest of its audio, then the transmission's samples so far (normal: all of its WAV's) and why
+void transmission_sink::live_end(int reason) {
+  if (!d_live_stream) {
+    return;
+  }
+  live_flush();
+  if (!d_live_stream) {
+    return; // the flush found it encrypted: ended there
+  }
+  unsigned char b[LIVE_HEAD + 8];
+  live_head(b, LIVE_END, d_live_id);
+  live_le32(b + 16, d_sample_count);
+  b[20] = (unsigned char)reason;
+  b[21] = b[22] = b[23] = 0;
+  live_send(b, sizeof b);
+  if (reason == LIVE_ENCRYPTED) {
+    g_live->encrypted++;
+  }
+  d_live_stream = false;
 }
 
 void transmission_sink::create_filename() {
@@ -135,6 +860,7 @@ bool transmission_sink::start_recording(Call *call, int slot) {
 
 bool transmission_sink::start_recording(Call *call) {
   gr::thread::scoped_lock guard(d_mutex);
+  live_end(LIVE_DROPPED); // sizeup (#1036): a new call while a stream is open (never stopped): no part of it follows
   if (d_current_call && d_fp) {
     BOOST_LOG_TRIVIAL(trace) << "Start() - Current_Call & fp are not null! current_filename is: " << current_filename << " Length: " << d_sample_count << std::endl;
   }
@@ -170,6 +896,15 @@ bool transmission_sink::start_recording(Call *call) {
   curr_src_id = d_current_call->get_current_source_id();
   cached_src_id = -1;
   d_sample_count = 0;
+  d_talker_ids.clear(); // sizeup (#638): a new call, nobody heard yet
+  d_cand_src = -1;
+  d_cand_seen = 0;
+  d_talker_start = 0;
+  d_pending.clear();
+  d_split_drop = false;
+  d_live_want = false; // sizeup (#1036)
+  d_live_stream = false;
+  d_live_blocked = false;
 
   // when a wav_sink first gets associated with a call, set its lifecycle to idle;
   state = IDLE;
@@ -181,6 +916,8 @@ bool transmission_sink::start_recording(Call *call) {
 }
 
 bool transmission_sink::open_internal(const char *filename) {
+  live_end(LIVE_DROPPED); // sizeup (#1036): a new file while a stream is open: its transmission is never a part
+  d_live_blocked = false;
   // we use the open system call to get access to the O_LARGEFILE flag.
   //  O_APPEND|
   int fd;
@@ -257,9 +994,17 @@ void transmission_sink::set_source(long src) {
 }
 
 void transmission_sink::end_transmission() {
+  if ((d_split_mode != 0) && (d_cand_src != -1) && (d_sample_count > 0)) {
+    split_cut(); // the new ID was the last one heard: its own transmission
+  }
+  end_transmission_now();
+}
+
+void transmission_sink::end_transmission_now() {
   std::string loghdr = log_header(d_current_call_short_name,d_current_call_num,d_current_call_talkgroup_display,d_current_call_freq);
   
   if (d_sample_count > 0) {
+    live_end(LIVE_NORMAL); // sizeup (#1036): its WAV is whole now
     if (d_fp) {
       close_wav(false);
     } else {
@@ -307,6 +1052,9 @@ void transmission_sink::end_transmission() {
 
     BOOST_LOG_TRIVIAL(debug) << "Adding transmission: " << transmission.filename << " Slot: " << transmission.slot << " Talkgroup: " << transmission.talkgroup << " Length: " << transmission.length << " Samples: " << d_sample_count;
     this->add_transmission(transmission);
+    if (d_pertx) {
+      sizeup_emit(); // sizeup (#986)
+    }
 
     // Reset the recorder to be ready to record the next Transmission
     state = IDLE;
@@ -320,6 +1068,11 @@ void transmission_sink::end_transmission() {
   } else {
     BOOST_LOG_TRIVIAL(error) << "Trying to end a Transmission, but the sample_count is 0" << std::endl;
   }
+  d_talker_ids.clear(); // sizeup (#638)
+  d_cand_src = -1;
+  d_cand_seen = 0;
+  d_talker_start = 0;
+  d_pending.clear();
 }
 
 void transmission_sink::stop_recording() {
@@ -358,6 +1111,9 @@ State transmission_sink::get_state() {
 }
 
 int transmission_sink::work(int noutput_items, gr_vector_const_void_star &input_items, gr_vector_void_star &output_items) {
+  if ((d_split_mode == 2) && !d_conventional) {
+    return work_split(noutput_items, input_items); // sizeup (#638)
+  }
 
   gr::thread::scoped_lock guard(d_mutex); // hold mutex for duration of this function
   std::string loghdr = log_header(d_current_call_short_name,d_current_call_num,d_current_call_talkgroup_display,d_current_call_freq);
@@ -389,6 +1145,10 @@ int transmission_sink::work(int noutput_items, gr_vector_const_void_star &input_
     return noutput_items;
   }
 
+  if (d_live_enabled) {
+    live_work(); // sizeup (#1036)
+  }
+
   std::vector<gr::tag_t> tags;
   pmt::pmt_t src_id_key(pmt::intern("src_id")); // This is the src id from Phase 1, Phase 2 and DMR
   pmt::pmt_t grp_id_key(pmt::intern("grp_id")); // This is the talkgroup id from Phase 1, Phase 2 and DMR
@@ -450,6 +1210,14 @@ int transmission_sink::work(int noutput_items, gr_vector_const_void_star &input_
     if (pmt::eq(src_id_key, tags[i].key)) {
       long src_id = pmt::to_long(tags[i].value);
       pos = d_sample_count + (tags[i].offset - nitems_read(0));
+      if ((d_split_mode == 1) && !d_conventional && ((state == RECORDING) || (state == IDLE))) { // sizeup (#638): log only
+        if ((d_cand_src != -1) && ((long)pos - d_cand_pos >= (long)(SPLIT_HOLD_S * d_sample_rate * d_nchans))) {
+          split_cut();
+        }
+        if (split_on_src(src_id, pos) == 1) {
+          split_cut();
+        }
+      }
 
       if (curr_src_id == -1) {
         // BOOST_LOG_TRIVIAL(info) << "Updated Voice Channel source id: " << src_id << " pos: " << pos << " offset: " << tags[i].offset - nitems_read(0);
@@ -504,6 +1272,7 @@ int transmission_sink::work(int noutput_items, gr_vector_const_void_star &input_
 
   // if the System for this call is in Transmission Mode, and we have a recording and we got a flag that a Transmission ended...
   int nwritten = dowork(noutput_items, input_items, output_items);
+  live_flush(); // sizeup (#1036): this work()'s audio
 
   return nwritten;
 }
@@ -629,9 +1398,7 @@ int transmission_sink::dowork(int noutput_items, gr_vector_const_void_star &inpu
           sample_buf_s = 0;
         }
 
-        wav_write_sample(d_fp, sample_buf_s, d_bytes_per_sample);
-
-        d_sample_count++;
+        sizeup_write(sample_buf_s); // sizeup (#1036): the WAV as before, and the live tap
       }
     }
 
diff --git a/trunk-recorder/gr_blocks/transmission_sink.h b/trunk-recorder/gr_blocks/transmission_sink.h
index e82819c..0fdbd39 100644
--- a/trunk-recorder/gr_blocks/transmission_sink.h
+++ b/trunk-recorder/gr_blocks/transmission_sink.h
@@ -33,11 +33,14 @@
 #include <gnuradio/blocks/api.h>
 #include <gnuradio/sync_block.h>
 #include <chrono>
+#include <memory>
+#include <vector>
 
 class Call;
 struct Transmission;
 namespace gr {
 namespace blocks {
+struct sizeup_live_want; // sizeup (#1036)
 
 class BLOCKS_API transmission_sink : virtual public sync_block {
 private:
@@ -60,6 +63,41 @@ private:
   long d_error_count;
   long curr_src_id;
   long cached_src_id;
+  // sizeup (#638): a new talker on a trunked call's voice channel with no terminator between
+  int d_split_mode;                 // SIZEUP_TR_SPLIT: 0 off (stock), 1 log (stock; logs where it would cut), 2 on
+  std::vector<long> d_talker_ids;   // the IDs the voice channel gave the current talker (more than one: aliases)
+  long d_cand_src;                  // a new ID not settled yet (-1: none)
+  long d_cand_pos;                  // where it came in: samples into the transmission
+  int d_cand_seen;
+  long d_talker_start;              // samples into the transmission where the current talker began
+  std::vector<int16_t> d_pending;   // (on) the samples since d_cand_pos, held back until the new ID is settled
+  bool d_split_drop;                // (on) a terminator with nothing recorded: the rest of its chunk is dropped
+  bool d_pertx;                     // sizeup (#986) SIZEUP_TR_PERTX=1: each transmission handed on as it ends
+  void sizeup_emit();
+  void sizeup_stem(char *stem, size_t size, std::int64_t also_ms);
+  // sizeup (#1036) the live tap: SIZEUP_TR_LIVE=<run dir>; every sample the WAV gets goes through sizeup_write
+  bool d_live_enabled;              // SIZEUP_TR_LIVE set (and the tap could start): off, nothing below runs
+  bool d_live_want;                 // (this work()) the call's talkgroup is wanted and the call isn't encrypted
+  bool d_live_stream;               // a stream is open for the current transmission
+  bool d_live_blocked;              // the current transmission turned encrypted: none of the rest of it
+  std::uint64_t d_live_id;          // the open stream's id (this process's random high half, then its count)
+  std::uint32_t d_live_off;         // the transmission's sample at d_live_buf[0]
+  std::vector<int16_t> d_live_buf;  // its samples not sent yet (sent at work()'s end, before an end, or when full)
+  std::shared_ptr<const sizeup_live_want> d_live_cache; // the published want, as of version d_live_gen
+  std::uint64_t d_live_gen;
+  inline void sizeup_write(int16_t sample);
+  void live_work();
+  void live_put(int16_t sample);
+  void live_flush();
+  void live_end(int reason);
+  int split_on_src(long src, long pos);
+  void split_cut();
+  void split_keep();
+  void split_terminate();
+  bool begin_transmission(long held);
+  void end_transmission_now();
+  void write_span(gr_vector_const_void_star &input_items, int a, int b);
+  int work_split(int noutput_items, gr_vector_const_void_star &input_items);
   unsigned int d_current_color_code;
   std::string current_filename;
   Call *d_current_call;
@@ -149,6 +187,10 @@ public:
   time_t get_start_time();
   time_t get_stop_time();
   std::chrono::time_point<std::chrono::steady_clock> get_last_write_time();
+  // sizeup (#1036) the live tap: one look at <run dir>/live_want.json (the watcher thread does it every 200 ms), and
+  // the counts since the start (datagrams sent and dropped, streams)
+  static void sizeup_live_poll();
+  static void sizeup_live_counts(std::uint64_t *sent, std::uint64_t *dropped, std::uint64_t *streams);
 };
 
 } /* namespace blocks */
PATCH
}
TR_PATCH_ID=""
if [ -n "$(tr_patch)" ]; then TR_PATCH_ID=$(tr_patch | sha256sum | cut -c1-8); fi
# whisper.cpp: whisper-server, the same release the Mac station runs
WHISPER_REPO="https://github.com/ggml-org/whisper.cpp.git"
WHISPER_TAG="v1.9.4"
WHISPER_COMMIT="927cfce34f31707e17f2bff35c349632fb9e2c3a"
# readsb (wiedehopf, GPLv3): the ADS-B decoder (#235), run by sizeup-adsb.service only on the dongle named for
# ADS-B ([aircraft.receiver] sdr). shortfinal's choice too: auto gain for a dongle behind an LNA, bias-tee for an
# LNA powered up the coax, the same aircraft.json. Built against the rtl-sdr-blog librtlsdr above.
READSB_REPO="https://github.com/wiedehopf/readsb.git"
READSB_TAG="v3.16.21"
READSB_COMMIT="321931802d89f1695a38f6dfb0a64ba5c1211be4"
# whisper models: huggingface.co/ggerganov/whisper.cpp at a fixed revision; SHA-256 = the LFS oid
# in that revision's file listing (api/models/ggerganov/whisper.cpp/tree/<rev>).
MODEL_REV="5359861c739e955e79d9a303bcbc70fb988958b1"
model_file() {
  case "$1" in
    small.en-q5_1)       echo "ggml-small.en-q5_1.bin bfdff4894dcb76bbf647d56263ea2a96645423f1669176f4844a1bf8e478ad30" ;;
    large-v3-turbo-q5_0) echo "ggml-large-v3-turbo-q5_0.bin 394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2" ;;
    base.en)             echo "ggml-base.en.bin a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002" ;;
    *) return 1 ;;
  esac
}
# GitHub's published SSH host key (docs.github.com "GitHub's SSH key fingerprints"): no trust on first use.
GITHUB_HOSTKEY="github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"

# -- layout ----------------------------------------------------------------------------------------
OPT=/opt/sizeup
REPO=$OPT/repo.git                 # bare clone (root's): every release is cut from it
RELEASES=$OPT/releases             # <sha>/: the code + its venv, root-owned (the sizeup user only reads)
CURRENT=$OPT/current               # -> releases/<sha>: what runs
BUILDS=$OPT/builds                 # <name>-<tag>-<commit>/: one per pinned version
SRC=$OPT/src
MODELS=$OPT/models
LEGACY_APP=$OPT/app                # before #58: a git checkout run in place (and its venv)
LEGACY_VENV=$OPT/venv
RTLSDR_B="$BUILDS/rtl-sdr-blog-$RTLSDR_TAG-${RTLSDR_COMMIT:0:12}"
TR_PLAIN_B="$BUILDS/trunk-recorder-$TR_TAG-${TR_COMMIT:0:12}"   # stock (before #638, or no tr_patch)
TR_B="$TR_PLAIN_B${TR_PATCH_ID:+-p$TR_PATCH_ID}"
WHISPER_B="$BUILDS/whisper.cpp-$WHISPER_TAG-${WHISPER_COMMIT:0:12}-native"
READSB_B="$BUILDS/readsb-$READSB_TAG-${READSB_COMMIT:0:12}"
STATE=/var/lib/sizeup
TR_DIR=$STATE/trunk-recorder
UPDATE_STATE=/var/lib/sizeup-update
ETC=/etc/sizeup
CONF=$ETC/config.toml
ENVFILE=$ETC/station.env
INSTALL_CONF=$ETC/install.conf
DEPLOY_KEY=$ETC/deploy_key
KNOWN_HOSTS=$ETC/known_hosts
LIB=/usr/local/lib/sizeup
TR_UNIT=/etc/systemd/system/sizeup-trunk-recorder.service   # trunk-recorder's own service (#71)
LOG=/var/log/sizeup-install.log
SVC_USER=sizeup
SELF_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

# -- options ---------------------------------------------------------------------------------------
CI_MODE=0 UPDATE=0 SECRETS_ONLY=0 REBUILD=0 NO_FETCH=0 WSL_PREPARE=0
OPT_REF="" OPT_REPO="" OPT_MODEL="" OPT_FROM_DIR="" STAGE_SHA="" ACTIVATE_NAME=""
usage() { awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; }
while [ $# -gt 0 ]; do
  case "$1" in
    --ci) CI_MODE=1 ;;
    --update) UPDATE=1 ;;
    --secrets) SECRETS_ONLY=1 ;;
    --rebuild) REBUILD=1 ;;
    --no-fetch) NO_FETCH=1 ;;           # (an installer from before #58 runs the new one with this)
    --wsl-prepare) WSL_PREPARE=1 ;;
    --ref) OPT_REF="${2:?--ref needs a value}"; shift ;;
    --repo) OPT_REPO="${2:?--repo needs a value}"; shift ;;
    --model) OPT_MODEL="${2:?--model needs a value}"; shift ;;
    --from-dir) OPT_FROM_DIR="${2:?--from-dir needs a value}"; shift ;;
    --stage) STAGE_SHA="${2:?--stage needs a commit}"; shift ;;
    --activate) ACTIVATE_NAME="${2:?--activate needs a release}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "install-linux.sh: unknown option $1 (--help)" >&2; exit 2 ;;
  esac
  shift
done
# --rebuild: into new directories (the ones in use stay until the switch; pruned later)
if [ "$REBUILD" -eq 1 ]; then
  rebuilt="rebuilt-$(date +%Y%m%d%H%M%S)"
  RTLSDR_B="$RTLSDR_B-$rebuilt" TR_B="$TR_B-$rebuilt" WHISPER_B="$WHISPER_B-$rebuilt" READSB_B="$READSB_B-$rebuilt"
fi
for v in "$STAGE_SHA" "$ACTIVATE_NAME"; do
  if [ -n "$v" ] && ! [[ "$v" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]; then
    echo "install-linux.sh: bad release name $v" >&2
    exit 2
  fi
done

if [ "$(id -u)" -ne 0 ]; then
  echo "install-linux.sh: run it as root (sudo $0 ...)" >&2
  exit 1
fi

mkdir -p "$(dirname "$LOG")"
touch "$LOG" && chmod 0640 "$LOG"
if [ -z "${SIZEUP_INSTALL_TEE:-}" ]; then     # (once: an installer started by another one shares it)
  export SIZEUP_INSTALL_TEE=1
  exec > >(tee -a "$LOG") 2>&1
fi

STEP=""
say() { printf '%s  %s\n' "$(date '+%F %T')" "$*"; }
step() { STEP="$*"; say "== $*"; }
warn() { say "WARNING: $*"; }
die() { say "FAILED: $*" >&2; exit 1; }
PAUSED_UPDATER=0
on_exit() {
  local rc=$?
  if [ "$rc" -ne 0 ]; then
    say "install-linux.sh stopped (exit $rc) during: ${STEP:-start}. Fix it and run it again: it picks up where it left off. Log: $LOG"
  fi
  if [ "$PAUSED_UPDATER" -eq 1 ]; then
    exec 9>&-                                  # (the lock: the updater may run now)
    systemctl start sizeup-update.path sizeup-update.timer 2>/dev/null || true
    systemctl start --no-block sizeup-update.service 2>/dev/null || true    # a hub build heard meanwhile
  fi
}
trap on_exit EXIT

# One install at a time: the auto-updater (sizeup/cloud/autoupdate.py) holds this lock for a whole
# update and runs --stage / --activate under it (SIZEUP_UPDATE_LOCKED=1); a run by hand takes it too
# and keeps the updater's path unit and timer stopped until it's done.
if [ -z "${SIZEUP_UPDATE_LOCKED:-}" ] && [ "$WSL_PREPARE" -eq 0 ]; then
  mkdir -p /run/sizeup-update
  exec 9>/run/sizeup-update/lock
  if ! flock -n 9; then
    echo "install-linux.sh: an automatic update is running (journalctl -u sizeup-update -f): run this again when it's done" >&2
    exit 1
  fi
  export SIZEUP_UPDATE_LOCKED=1
  if [ -d /run/systemd/system ] && systemctl is-active --quiet sizeup-update.path 2>/dev/null; then
    systemctl stop sizeup-update.path sizeup-update.timer
    PAUSED_UPDATER=1
  fi
fi

is_wsl() { grep -qiE 'microsoft|wsl' /proc/sys/kernel/osrelease 2>/dev/null; }
interactive() { [ "$CI_MODE" -eq 0 ] && [ -t 0 ]; }
as_user() { runuser -u "$SVC_USER" -- env HOME="$STATE" "$@"; }
short() { printf '%s' "${1:0:7}"; }

# -- WSL: systemd on (install-windows.ps1 runs this first, then restarts the distro) ---------------
wsl_conf() {
  is_wsl || return 0
  local f=/etc/wsl.conf changed=0
  touch "$f"
  if ! grep -qE '^[[:space:]]*systemd[[:space:]]*=[[:space:]]*true' "$f"; then
    python3 - "$f" <<'PY'
import configparser, sys
p = sys.argv[1]
c = configparser.ConfigParser()
c.optionxform = str
c.read(p)
if not c.has_section("boot"):
    c.add_section("boot")
c.set("boot", "systemd", "true")
if not c.has_section("user"):
    c.add_section("user")
if not c.has_option("user", "default"):
    c.set("user", "default", "root")
with open(p, "w") as f:
    c.write(f)
PY
    changed=1
  fi
  say "/etc/wsl.conf: systemd on$([ $changed -eq 1 ] && echo ' (changed: the distro must restart: wsl --terminate <distro>)')"
}

if [ "$WSL_PREPARE" -eq 1 ]; then
  step "WSL: /etc/wsl.conf"
  wsl_conf
  exit 0
fi

# -- saved settings (install.conf) -----------------------------------------------------------------
SIZEUP_REPO="git@github.com:actualsecurity/sizeup.git"
SIZEUP_REF="main"
SIZEUP_SOURCE="git"
SIZEUP_MODEL="small.en-q5_1"
SIZEUP_AUTO_UPDATE="on"
if [ -f "$INSTALL_CONF" ]; then
  # KEY=value lines this installer (or sizeup-station autoupdate) wrote; read them without sourcing
  while IFS='=' read -r k v; do
    case "$k" in
      SIZEUP_REPO|SIZEUP_REF|SIZEUP_SOURCE|SIZEUP_MODEL|SIZEUP_AUTO_UPDATE) printf -v "$k" '%s' "$v" ;;
    esac
  done < "$INSTALL_CONF"
fi
[ -n "$OPT_REPO" ] && SIZEUP_REPO="$OPT_REPO"
[ -n "$OPT_REF" ] && SIZEUP_REF="$OPT_REF"
[ -n "$OPT_MODEL" ] && SIZEUP_MODEL="$OPT_MODEL"
[ -n "$OPT_FROM_DIR" ] && SIZEUP_SOURCE="dir"
[ -z "$OPT_FROM_DIR" ] && [ -n "$OPT_REPO$OPT_REF" ] && SIZEUP_SOURCE="git"
case "$SIZEUP_AUTO_UPDATE" in on|off) ;; *) SIZEUP_AUTO_UPDATE=on ;; esac
model_file "$SIZEUP_MODEL" >/dev/null || die "--model: small.en-q5_1, large-v3-turbo-q5_0 or base.en (not $SIZEUP_MODEL)"
[[ "$SIZEUP_REF" =~ ^[A-Za-z0-9._/-]+$ ]] || die "--ref: a branch or tag name"
if [ "$SIZEUP_SOURCE" = dir ] && [ -z "$OPT_FROM_DIR" ] && [ "$SECRETS_ONLY" -eq 0 ] && [ -z "$STAGE_SHA$ACTIVATE_NAME" ]; then
  die "this station was installed from a folder: run install-linux.sh --from-dir <the new copy> (or --repo URL --ref REF to switch to git)"
fi
ssh_repo() { [[ "$SIZEUP_REPO" == git@* || "$SIZEUP_REPO" == ssh://* ]]; }
if [ "$CI_MODE" -eq 1 ] && [ "$SIZEUP_SOURCE" = git ] && ssh_repo; then
  die "--ci needs --from-dir or a local --repo (no deploy key in CI)"
fi

save_install_conf() {
  install -d -m 0750 -o root -g "$SVC_USER" "$ETC"
  local tmp
  tmp=$(mktemp "$ETC/.install.conf.XXXXXX")
  {
    echo "# written by install-linux.sh: what --update fetches, which model runs, auto-update on/off"
    echo "SIZEUP_REPO=$SIZEUP_REPO"
    echo "SIZEUP_REF=$SIZEUP_REF"
    echo "SIZEUP_SOURCE=$SIZEUP_SOURCE"
    echo "SIZEUP_MODEL=$SIZEUP_MODEL"
    echo "SIZEUP_AUTO_UPDATE=$SIZEUP_AUTO_UPDATE"
  } > "$tmp"
  chmod 0644 "$tmp"
  mv -f "$tmp" "$INSTALL_CONF"
}

# -- secrets ---------------------------------------------------------------------------------------
# The values live only in the secret_* variables and the env file. No echo / printf of them anywhere
# but the redirected writes into "$envtmp" (tests/test_station_install.py checks this).
env_has() { [ -f "$ENVFILE" ] && grep -qE "^$1=.+" "$ENVFILE"; }
env_get() { sed -n "s/^$1=//p" "$ENVFILE" 2>/dev/null | tail -n 1; }
valid_secret() { [[ "$1" =~ ^[A-Za-z0-9._~+/=-]+$ ]]; }

ask_secrets() {
  local force=$1 secret_token="" secret_id="" secret_key="" envtmp
  if [ "$force" -eq 0 ] && env_has SIZEUP_STATION_TOKEN; then
    say "secrets: $ENVFILE has the station token (sizeup-station secrets to change them)"
    return 0
  fi
  if ! interactive; then
    warn "no station token yet: the station records and queues everything but can't reach the hub."
    warn "add it with: sudo sizeup-station secrets"
    return 0
  fi
  echo
  echo "The hub's station token (SIZEUP_STATION_TOKEN on the hub: the same value). Typing is hidden."
  while :; do
    read -r -s -p "Station token: " secret_token; echo
    if [ -z "$secret_token" ] && env_has SIZEUP_STATION_TOKEN; then
      secret_token=$(env_get SIZEUP_STATION_TOKEN); echo "(kept the current one)"; break
    fi
    if [ "${#secret_token}" -ge 16 ] && valid_secret "$secret_token"; then break; fi
    echo "That isn't it: at least 16 characters, letters / digits / . _ - (openssl rand -hex 32). Again."
  done
  echo
  echo "Cloudflare Access service token for /api/station/* (Zero Trust > Access > Service auth)."
  echo "Enter = keep the current one. The hub's station path lets nothing through without one."
  while :; do
    read -r -s -p "Access Client ID: " secret_id; echo
    [ -z "$secret_id" ] && secret_id=$(env_get SIZEUP_ACCESS_CLIENT_ID)
    if [ -z "$secret_id" ] || valid_secret "$secret_id"; then break; fi
    echo "Letters, digits and . _ - only. Again."
  done
  if [ -n "$secret_id" ]; then
    while :; do
      read -r -s -p "Access Client Secret: " secret_key; echo
      [ -z "$secret_key" ] && secret_key=$(env_get SIZEUP_ACCESS_CLIENT_SECRET)
      if [ -n "$secret_key" ] && valid_secret "$secret_key"; then break; fi
      echo "Needed with a Client ID (letters, digits and . _ - only). Again."
    done
  fi
  install -d -m 0750 -o root -g "$SVC_USER" "$ETC"
  envtmp=$(mktemp "$ETC/.station.env.XXXXXX")
  chown root:root "$envtmp"
  chmod 0600 "$envtmp"
  echo "# sizeup station secrets (install-linux.sh / sizeup-station secrets / adapter setup). root 0600." >> "$envtmp"
  printf 'SIZEUP_STATION_TOKEN=%s\n' "$secret_token" >> "$envtmp"
  if [ -n "$secret_id" ]; then
    printf 'SIZEUP_ACCESS_CLIENT_ID=%s\n' "$secret_id" >> "$envtmp"
    printf 'SIZEUP_ACCESS_CLIENT_SECRET=%s\n' "$secret_key" >> "$envtmp"
  fi
  # everything else in it stays (the incident-source adapter's credentials, #301)
  if [ -f "$ENVFILE" ]; then
    grep -vE '^(SIZEUP_STATION_TOKEN|SIZEUP_ACCESS_CLIENT_ID|SIZEUP_ACCESS_CLIENT_SECRET)=|^# sizeup station secrets' \
      "$ENVFILE" >> "$envtmp" || true
  fi
  mv -f "$envtmp" "$ENVFILE"
  secret_token="" secret_id="" secret_key=""
  say "secrets: saved to $ENVFILE (token$(env_has SIZEUP_ACCESS_CLIENT_ID && echo ', Access service token'))"
}

if [ "$SECRETS_ONLY" -eq 1 ]; then
  STEP="secrets"
  id "$SVC_USER" >/dev/null 2>&1 || die "run the full install first"
  ask_secrets 1
  if systemctl is-active --quiet sizeup-station 2>/dev/null; then
    systemctl restart sizeup-station && say "sizeup-station restarted with the new secrets"
  fi
  exit 0
fi

# -- facts -----------------------------------------------------------------------------------------
# shellcheck disable=SC1091
. /etc/os-release
ARCH=$(dpkg --print-architecture)
MEM_KB=$(awk '/MemTotal/ {print $2}' /proc/meminfo)
JOBS=$(( MEM_KB / 1500000 )); [ "$JOBS" -lt 1 ] && JOBS=1
[ "$JOBS" -gt "$(nproc)" ] && JOBS=$(nproc)
command -v apt-get >/dev/null || die "apt-get not found: this installer is for Debian / Ubuntu / Raspberry Pi OS"
HAVE_SYSTEMD=0
[ -d /run/systemd/system ] && HAVE_SYSTEMD=1
if [ -z "$ACTIVATE_NAME" ]; then
  say "sizeup station install: ${PRETTY_NAME:-$ID} $ARCH, $(nproc) CPU(s), $(( MEM_KB / 1024 )) MB$(is_wsl && echo ', WSL2')$([ "$CI_MODE" -eq 1 ] && echo ', CI mode'); building with -j$JOBS"
fi
if [ "$HAVE_SYSTEMD" -eq 0 ] && [ "$CI_MODE" -eq 0 ]; then
  if is_wsl; then
    wsl_conf
    die "systemd isn't running in this WSL distro yet. In Windows: wsl --terminate <distro> (or install-windows.ps1 does it), then run this again"
  fi
  die "systemd isn't running: the station needs it to start at boot and restart itself"
fi

# -- git: the bare clone the releases are cut from (root's: the sizeup user can't change it) ---------
git_ssh() {
  printf 'ssh -i %s -o IdentitiesOnly=yes -o UserKnownHostsFile=%s -o StrictHostKeyChecking=yes -o BatchMode=yes' \
    "$DEPLOY_KEY" "$KNOWN_HOSTS"
}
repo_git() { env GIT_SSH_COMMAND="$(git_ssh)" git --git-dir="$REPO" "$@"; }

# The read-only deploy key, root's (/etc/sizeup/deploy_key). A station from before #58 kept it in
# the sizeup user's ~/.ssh: the same key is copied over, so GitHub needs nothing new.
install_key() {
  ssh_repo || return 0
  install -d -m 0750 -o root -g "$SVC_USER" "$ETC"
  if [ ! -f "$DEPLOY_KEY" ]; then
    if [ -f "$STATE/.ssh/id_ed25519" ]; then
      # (read as the sizeup user: whatever that path is, root copies only what sizeup could read)
      ( umask 077; as_user cat "$STATE/.ssh/id_ed25519" > "$DEPLOY_KEY.tmp" )
      mv -f "$DEPLOY_KEY.tmp" "$DEPLOY_KEY"
      say "code: the deploy key is now $DEPLOY_KEY (root only)"
    else
      ssh-keygen -q -t ed25519 -N "" -C "sizeup-station@$(hostname)" -f "$DEPLOY_KEY"
    fi
  fi
  chmod 0600 "$DEPLOY_KEY"
  grep -qF "$GITHUB_HOSTKEY" "$KNOWN_HOSTS" 2>/dev/null || echo "$GITHUB_HOSTKEY" >> "$KNOWN_HOSTS"
  chmod 0644 "$KNOWN_HOSTS"
}

check_access() {
  ssh_repo || return 0
  local err
  until err=$(env GIT_SSH_COMMAND="$(git_ssh)" git ls-remote "$SIZEUP_REPO" HEAD 2>&1 >/dev/null); do
    echo
    echo "GitHub said: $(printf '%s\n' "$err" | grep -v '^$' | tail -n 1)"
    if printf '%s' "$err" | grep -qiE 'resolve|timed out|unreachable|refused|no route'; then
      echo "That's the network, not the key: check this machine's internet connection."
    fi
    echo "This station reads the code with its own read-only deploy key. Add this PUBLIC key on GitHub:"
    echo "  GitHub > actualsecurity/sizeup > Settings > Deploy keys > Add deploy key"
    echo "  Title: sizeup station $(hostname)    Key:"
    echo
    ssh-keygen -y -f "$DEPLOY_KEY"
    echo
    echo "  Leave \"Allow write access\" OFF."
    interactive || die "no access to $SIZEUP_REPO yet: add the key above, then run this again"
    read -r -p "Press Enter once it's added (Ctrl-C to stop; run this again later to continue)... " _
  done
}

# The old checkout (sizeup's) as a git bundle, written by the sizeup user: root never runs git in it.
LEGACY_BUNDLE=""
legacy_bundle() {
  [ -z "$LEGACY_BUNDLE" ] || return 0
  LEGACY_BUNDLE=$(mktemp /tmp/sizeup-legacy.XXXXXX.bundle)
  as_user git -C "$LEGACY_APP" bundle create - --all > "$LEGACY_BUNDLE"
}
legacy_git() { as_user git -C "$LEGACY_APP" "$@"; }

# The bare clone: made once (from the old checkout when there is one: no network needed), then fetched.
ensure_repo() {
  if [ ! -d "$REPO" ] || ! git --git-dir="$REPO" rev-parse --git-dir >/dev/null 2>&1; then
    rm -rf "$REPO" "$REPO.tmp"
    if [ -d "$LEGACY_APP/.git" ]; then
      legacy_bundle
      git clone -q --bare "$LEGACY_BUNDLE" "$REPO.tmp"
      say "code: $REPO made from the old checkout $LEGACY_APP"
    else
      install_key
      check_access
      env GIT_SSH_COMMAND="$(git_ssh)" git clone -q --bare "$SIZEUP_REPO" "$REPO.tmp"
    fi
    mv "$REPO.tmp" "$REPO"
  fi
  repo_git config remote.origin.url "$SIZEUP_REPO"
  repo_git config remote.origin.fetch '+refs/heads/main:refs/remotes/origin/main'
}

# main (what the hub runs), and the configured ref when it's another branch or a tag. No other heads.
fetch_repo() {
  install_key
  check_access
  repo_git fetch -q --force origin '+refs/heads/main:refs/remotes/origin/main'
  if [ "$SIZEUP_REF" != main ]; then
    repo_git fetch -q --force origin "+refs/heads/$SIZEUP_REF:refs/remotes/origin/$SIZEUP_REF" 2>/dev/null \
      || repo_git fetch -q --force origin "+refs/tags/$SIZEUP_REF:refs/tags/$SIZEUP_REF" 2>/dev/null \
      || warn "no branch or tag $SIZEUP_REF on $SIZEUP_REPO (a commit sha is looked up as it is)"
  fi
}

# The commit a ref names: a branch (origin/REF), else a tag or a sha.
resolve_ref() {
  repo_git rev-parse -q --verify "refs/remotes/origin/$1^{commit}" 2>/dev/null \
    || repo_git rev-parse -q --verify "$1^{commit}" 2>/dev/null \
    || die "no commit $1 in $SIZEUP_REPO"
}

# -- packages --------------------------------------------------------------------------------------
PKGS=(
  ca-certificates curl git openssh-client rsync usbutils util-linux procps
  python3 python3-venv
  build-essential cmake pkg-config libusb-1.0-0-dev
  ffmpeg
  # trunk-recorder (its Ubuntu 24.04 Dockerfile, minus the SDRs we don't use)
  gnuradio-dev gr-osmosdr libboost-all-dev libcurl4-openssl-dev libgmp-dev libhackrf-dev
  liborc-0.4-dev libpthread-stubs0-dev librtlsdr-dev libsndfile1-dev libssl-dev libuhd-dev libusb-dev
  # readsb (its required_packages, minus librtlsdr: it's built against rtl-sdr-blog's)
  libncurses-dev zlib1g-dev libzstd-dev
)
all_installed() {
  local states
  states=$(dpkg-query -W -f '${db:Status-Status}\n' "${PKGS[@]}" 2>/dev/null || true)
  [ "$(printf '%s\n' "$states" | grep -c '^installed$')" -eq "${#PKGS[@]}" ]
}
packages() {
  step "packages (apt)"
  export DEBIAN_FRONTEND=noninteractive
  # an update: apt only when a package is missing (an update is seconds when only Python changed)
  if { [ "$UPDATE" -eq 1 ] || [ -n "$STAGE_SHA" ]; } && all_installed; then
    say "packages: all installed"
    return 0
  fi
  apt-get update -q
  apt-get install -y -q --no-install-recommends "${PKGS[@]}"
  # volk_profile (tunes GNU Radio's SIMD kernels for this CPU): optional, named differently per release
  for p in libvolk-bin libvolk2-bin; do
    if apt-get install -y -q --no-install-recommends "$p" >/dev/null 2>&1; then break; fi
  done
}

# -- time sync: chrony (#1071 S2) ---------------------------------------------------------------------
# Several stations match copies of one transmission by time, so a station's clock must be disciplined, not
# stepped back by ~2 s now and then (#788). On a plain Linux station: installs and enables chrony with the distro's
# own config (an existing one is kept; no other system setting changes).
#   * On Ubuntu / Debian chrony and systemd-timesyncd both provide time-daemon and conflict: apt REMOVES timesyncd when
#     it installs chrony, before chrony has run. So if chrony is not running afterwards, timesyncd is put back and
#     enabled (a box is never left without a time daemon). Where both exist, timesyncd is disabled once chrony runs.
#   * WSL2 and other containers: REPORT ONLY, nothing is installed or changed. chronyd there runs with -x (it
#     watches, never steers) and would fight Hyper-V's own time sync (#788: the fix is the clocksource in .wslconfig
#     and Windows' w32time). SYNC_IN_CONTAINER is never set.
# Safe to repeat; never fatal. No systemd (CI, a WSL2 distro before its restart): a no-op with a message.
time_sync() {
  step "time sync (chrony)"
  if [ "$CI_MODE" -eq 1 ] || [ "$HAVE_SYSTEMD" -eq 0 ]; then
    local why='systemd is not running'
    [ "$CI_MODE" -eq 0 ] || why='CI mode'
    say "time sync: skipped ($why)$(is_wsl && echo '; WSL2: turn systemd on in /etc/wsl.conf, then run this again')"
    return 0
  fi
  if is_wsl || systemd-detect-virt --container --quiet 2>/dev/null; then
    say "time sync: WSL2 / container: nothing changed (chrony there only watches the clock, it can't steer it). The clock is reported on the station's Health; to fix drift see issue #788 (clocksource in .wslconfig, Windows w32time)"
    return 0
  fi
  local apt_opts=(-o DPkg::Lock::Timeout=60 -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold)
  if ! dpkg-query -W -f '${db:Status-Status}' chrony 2>/dev/null | grep -qx installed; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -q "${apt_opts[@]}" || warn "time sync: apt-get update failed"
    if ! apt-get install -y -q --no-install-recommends "${apt_opts[@]}" chrony; then
      warn "time sync: chrony did not install: the clock stays as it is (sizeup-station doctor shows it)"
      return 0
    fi
  fi
  systemctl enable --quiet chrony.service 2>/dev/null || warn "time sync: could not enable chrony"
  systemctl is-active --quiet chrony.service || systemctl start chrony.service 2>/dev/null || true
  if ! systemctl is-active --quiet chrony.service; then
    # installing chrony removed systemd-timesyncd (they conflict): put it back so the box keeps a time daemon
    warn "time sync: chrony is not running: putting systemd-timesyncd back"
    export DEBIAN_FRONTEND=noninteractive
    if apt-get install -y -q --no-install-recommends "${apt_opts[@]}" systemd-timesyncd \
       && systemctl enable --now systemd-timesyncd.service 2>/dev/null; then
      say "time sync: systemd-timesyncd is running again"
    else
      warn "time sync: could not bring systemd-timesyncd back: the box may have no time daemon"
    fi
    return 0
  fi
  if systemctl is-active --quiet systemd-timesyncd.service 2>/dev/null || systemctl is-enabled --quiet systemd-timesyncd.service 2>/dev/null; then
    if systemctl disable --now systemd-timesyncd.service 2>/dev/null; then
      say "time sync: systemd-timesyncd disabled (chrony runs)"
    else
      warn "time sync: could not disable systemd-timesyncd"
    fi
  fi
  say "time sync: chrony running"
}

# -- user and directories --------------------------------------------------------------------------
user_and_dirs() {
  step "user $SVC_USER and directories"
  getent group plugdev >/dev/null || groupadd --system plugdev
  if ! id "$SVC_USER" >/dev/null 2>&1; then
    useradd --system --user-group --home-dir "$STATE" --shell /usr/sbin/nologin --comment "sizeup station" "$SVC_USER"
  fi
  usermod -a -G plugdev "$SVC_USER"
  install -d -m 0755 -o root -g root "$OPT" "$SRC" "$MODELS" "$RELEASES" "$BUILDS" "$UPDATE_STATE"
  # $STATE's parent is root's; anything inside is the sizeup user's to make (root never follows a
  # link the sizeup user could have put there)
  install -d -m 0750 -o "$SVC_USER" -g "$SVC_USER" "$STATE"
  as_user mkdir -p -m 0750 "$STATE/state" "$STATE/captures" "$TR_DIR"
  install -d -m 0750 -o root -g "$SVC_USER" "$ETC"
}

# -- the pinned builds, one directory per version --------------------------------------------------
# fetch_source NAME REPO TAG COMMIT -> prints the checkout's path. Refuses a tag that moved.
fetch_source() {
  local name=$1 repo=$2 tag=$3 commit=$4 dir="$SRC/$1" got
  if [ ! -d "$dir/.git" ]; then
    rm -rf "$dir"
    git init -q "$dir" >&2
    git -C "$dir" remote add origin "$repo" >&2
  fi
  git -C "$dir" fetch -q --depth 1 --force origin "refs/tags/$tag:refs/tags/$tag" >&2
  got=$(git -C "$dir" rev-parse "refs/tags/$tag^{commit}")
  [ "$got" = "$commit" ] || die "$name $tag is $got upstream, pinned $commit: refusing (update the pin on purpose)"
  git -C "$dir" -c advice.detachedHead=false checkout -q --force "$commit" >&2
  # The build dir stays for the same commit (a slow build that was stopped picks up where it was);
  # another commit or --rebuild starts it fresh.
  if [ "$REBUILD" -eq 1 ] || [ "$(cat "$dir/build/.sizeup-commit" 2>/dev/null)" != "$commit" ]; then rm -rf "$dir/build"; fi
  git -C "$dir" clean -q -fdx -e /build/ >&2
  mkdir -p "$dir/build"
  echo "$commit" > "$dir/build/.sizeup-commit"
  echo "$dir"
}
up_to_date() { [ "$REBUILD" -eq 0 ] && [ -x "$1" ] && [ "$(cat "$2" 2>/dev/null)" = "$3" ]; }

# Before #58 a build lived right at /opt/sizeup/<name>: move it under builds/ (the same disk: a
# rename; the programs running from it don't notice) and leave a link in its place.
adopt_legacy() {
  local link=$1 want=$2 versioned=$3 to
  if [ ! -d "$link" ] || [ -L "$link" ]; then return 0; fi
  if [ "$(cat "$link/.sizeup-build" 2>/dev/null)" = "$want" ] && [ ! -e "$versioned" ]; then
    to=$versioned
  else
    to="$BUILDS/$(basename "$link")-before-releases"
    rm -rf "$to"
  fi
  mv "$link" "$to"
  ln -sfn "$to" "$link"
  say "$(basename "$link"): moved to $to (the link $link stays)"
}

builds() {
  local want src lib pair
  adopt_legacy "$OPT/rtl-sdr" "rtl-sdr-blog $RTLSDR_TAG $RTLSDR_COMMIT" "$RTLSDR_B"
  adopt_legacy "$OPT/trunk-recorder" "trunk-recorder $TR_TAG $TR_COMMIT" "$TR_PLAIN_B"
  adopt_legacy "$OPT/whisper" "whisper.cpp $WHISPER_TAG $WHISPER_COMMIT native" "$WHISPER_B"

  step "rtl-sdr-blog $RTLSDR_TAG"
  want="rtl-sdr-blog $RTLSDR_TAG $RTLSDR_COMMIT"
  if up_to_date "$RTLSDR_B/bin/rtl_fm" "$RTLSDR_B/.sizeup-build" "$want"; then
    say "rtl-sdr-blog: up to date"
  else
    src=$(fetch_source rtl-sdr-blog "$RTLSDR_REPO" "$RTLSDR_TAG" "$RTLSDR_COMMIT")
    cmake -S "$src" -B "$src/build" -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$RTLSDR_B" \
      -DCMAKE_INSTALL_LIBDIR=lib -DCMAKE_INSTALL_RPATH="$RTLSDR_B/lib" \
      -DDETACH_KERNEL_DRIVER=ON -DINSTALL_UDEV_RULES=OFF
    cmake --build "$src/build" -j "$JOBS"
    rm -rf "$RTLSDR_B"
    cmake --install "$src/build"
    if [ ! -e "$RTLSDR_B/lib/librtlsdr.so.0" ]; then
      lib=$(find "$RTLSDR_B" -name 'librtlsdr.so.0' | head -n 1)
      [ -n "$lib" ] || die "rtl-sdr-blog installed no librtlsdr.so.0"
      install -d "$RTLSDR_B/lib"
      ln -sf "$lib" "$RTLSDR_B/lib/librtlsdr.so.0"
    fi
    echo "$want" > "$RTLSDR_B/.sizeup-build"
  fi

  step "trunk-recorder $TR_TAG"
  want="trunk-recorder $TR_TAG $TR_COMMIT${TR_PATCH_ID:+ patch $TR_PATCH_ID}"
  if up_to_date "$TR_B/bin/trunk-recorder" "$TR_B/.sizeup-build" "$want"; then
    say "trunk-recorder: up to date"
  else
    src=$(fetch_source trunk-recorder "$TR_REPO" "$TR_TAG" "$TR_COMMIT")
    if [ -n "$TR_PATCH_ID" ]; then
      tr_patch | git -C "$src" apply - || die "trunk-recorder: our patch (#638) doesn't apply to $TR_TAG"
      say "trunk-recorder: patched (#638: a new talker on the voice channel can end the transmission)"
    fi
    # CMAKE_C(XX)_FLAGS set empty each time: 5.2.0's CMakeLists appends its flags to the cached ones (CACHE FORCE), so
    # every configure of a kept build directory would change the flags and compile everything again (#638)
    cmake -S "$src" -B "$src/build" -DCMAKE_BUILD_TYPE=Release -DCMAKE_C_FLAGS= -DCMAKE_CXX_FLAGS= \
      -DCMAKE_INSTALL_PREFIX="$TR_B"
    # at a low priority: on an update it builds beside the trunk-recorder that is recording
    low=(nice -n 10)
    if command -v ionice >/dev/null; then low+=(ionice -c 2 -n 7); fi
    "${low[@]}" cmake --build "$src/build" -j "$JOBS"
    rm -rf "$TR_B"
    cmake --install "$src/build"
    echo "$want" > "$TR_B/.sizeup-build"
  fi
  [ -x "$TR_B/bin/trunk-recorder" ] || die "trunk-recorder didn't install"
  find "$TR_B" -name 'libunit_script.so' | grep -q . || die "trunk-recorder's unit_script plugin didn't install"

  step "whisper.cpp $WHISPER_TAG"
  want="whisper.cpp $WHISPER_TAG $WHISPER_COMMIT native"
  if up_to_date "$WHISPER_B/bin/whisper-server" "$WHISPER_B/.sizeup-build" "$want"; then
    say "whisper.cpp: up to date"
  else
    src=$(fetch_source whisper.cpp "$WHISPER_REPO" "$WHISPER_TAG" "$WHISPER_COMMIT")
    # GGML_NATIVE: tuned for this CPU (AVX2/FMA on the i5-6400T, NEON on a Pi); built here, run here.
    cmake -S "$src" -B "$src/build" -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DGGML_NATIVE=ON \
      -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_EXAMPLES=ON -DWHISPER_BUILD_SERVER=ON -DWHISPER_SDL2=OFF -DWHISPER_CURL=OFF
    cmake --build "$src/build" -j "$JOBS" --target whisper-server
    rm -rf "$WHISPER_B"
    install -D -m 0755 "$src/build/bin/whisper-server" "$WHISPER_B/bin/whisper-server"
    echo "$want" > "$WHISPER_B/.sizeup-build"
  fi
  step "readsb $READSB_TAG"
  want="readsb $READSB_TAG $READSB_COMMIT"
  if up_to_date "$READSB_B/bin/readsb" "$READSB_B/.sizeup-build" "$want"; then
    say "readsb: up to date"
  else
    src=$(fetch_source readsb "$READSB_REPO" "$READSB_TAG" "$READSB_COMMIT")
    # RTL-SDR only (no other SDRs), with the bias-tee switch; rtl-sdr-blog's headers and librtlsdr
    make -C "$src" -j "$JOBS" RTLSDR=yes HAVE_BIASTEE=yes RTLSDR_PREFIX="$RTLSDR_B" readsb
    rm -rf "$READSB_B"
    install -D -m 0755 "$src/readsb" "$READSB_B/bin/readsb"
    echo "$want" > "$READSB_B/.sizeup-build"
  fi
  # A new box gets its links now; an existing link moves only with a release (activate).
  for pair in "rtl-sdr=$RTLSDR_B" "trunk-recorder=$TR_B" "whisper=$WHISPER_B" "readsb=$READSB_B"; do
    [ -e "$OPT/${pair%%=*}" ] || ln -sfn "${pair#*=}" "$OPT/${pair%%=*}"
  done
}

# -- whisper model ---------------------------------------------------------------------------------
model() {
  step "whisper model $SIZEUP_MODEL"
  local mfile msum url
  read -r mfile msum < <(model_file "$SIZEUP_MODEL")
  if [ -f "$MODELS/$mfile" ] && echo "$msum  $MODELS/$mfile" | sha256sum -c --quiet - 2>/dev/null; then
    say "model: $mfile verified"
  else
    url="https://huggingface.co/ggerganov/whisper.cpp/resolve/$MODEL_REV/$mfile"
    say "model: downloading $mfile"
    curl -fL --retry 5 --retry-delay 5 --connect-timeout 30 -o "$MODELS/$mfile.part" "$url"
    echo "$msum  $MODELS/$mfile.part" | sha256sum -c --quiet - || { rm -f "$MODELS/$mfile.part"; die "$mfile: SHA-256 mismatch"; }
    mv -f "$MODELS/$mfile.part" "$MODELS/$mfile"
    chmod 0644 "$MODELS/$mfile"
    say "model: $mfile verified"
  fi
  ln -sfn "$mfile" "$MODELS/whisper.bin"
}

# -- a release: the code at one commit and its venv, beside the running one ------------------------
reqs_key() { { cat "$1/pyproject.toml"; python3 --version; } | sha256sum | cut -c1-16; }
# (as the sizeup user: a release's venv may have the incident-source adapter in it (#301), and root never starts an
# interpreter that reads that site-packages)
venv_ok() { [ -x "$1/venv/bin/python" ] && as_user "$1/venv/bin/python" -c 'import numpy' >/dev/null 2>&1; }

# make_release NAME SHA [VENV_DONOR]: /opt/sizeup/releases/NAME, made once (a finished one is reused).
make_release() {
  local name=$1 sha=$2 donor=${3:-} rel="$RELEASES/$1" tmp="$RELEASES/.staging-$1" reqs d tmpsrc
  if [ -f "$rel/.complete" ]; then
    say "release $name: already staged"
    return 0
  fi
  step "release $name"
  rm -rf "$tmp" "$rel"
  install -d -m 0755 "$tmp"
  if [ "$SIZEUP_SOURCE" = dir ]; then
    rsync -a --exclude /.git --exclude /.venv --exclude /.claude --exclude /state --exclude /captures \
      --exclude /models --exclude /config.toml --exclude /build --exclude '__pycache__' --exclude '*.egg-info' \
      --exclude '/deploy/trunk-recorder/systems/probe-*' \
      "$OPT_FROM_DIR/" "$tmp/"
  else
    repo_git archive --format=tar "$sha" | tar -x -C "$tmp"
  fi
  if [ ! -f "$tmp/pyproject.toml" ] || [ ! -d "$tmp/sizeup" ]; then die "$name: not a sizeup tree"; fi
  printf '%s\n' "$sha" > "$tmp/BUILD"
  reqs=$(reqs_key "$tmp")
  # The venv: the current release's (or any with the same requirements) as hard links, in a second;
  # a new one only when pyproject.toml (or Python) changed.
  if [ -z "$donor" ]; then
    for d in "$(readlink -f "$CURRENT" 2>/dev/null || true)" "$RELEASES"/*; do
      if [ -n "$d" ] && [ -f "$d/.complete" ] && [ "$(cat "$d/REQS" 2>/dev/null)" = "$reqs" ] && venv_ok "$d"; then
        donor=$d/venv
        break
      fi
    done
  fi
  if [ -n "$donor" ] && [ -x "$donor/bin/python" ]; then
    cp -al "$donor" "$tmp/venv"
    say "release $name: venv shared with $donor (requirements unchanged)"
  else
    say "release $name: new venv (requirements changed)"
    python3 -m venv "$tmp/venv"
    tmpsrc=$(mktemp -d)
    cp -a "$tmp/pyproject.toml" "$tmp/sizeup" "$tmpsrc/"
    # (a venv made just now: nothing in its site-packages but pip, never an adapter's)
    "$tmp/venv/bin/python" -I -m pip install -q --disable-pip-version-check --no-cache-dir --upgrade "$tmpsrc"
    rm -rf "$tmpsrc"
  fi
  echo "$reqs" > "$tmp/REQS"
  # bytecode now, not at every start (the service runs with PYTHONDONTWRITEBYTECODE)
  # -I -S: compileall is the standard library's; the venv's site-packages (linked from a release that may have the
  # incident-source adapter, #301) is never read by this root interpreter
  "$tmp/venv/bin/python" -I -S -m compileall -q -j 0 "$tmp/sizeup" >/dev/null || warn "compileall complained"
  # the builds it runs with: this installer's pins (an older release keeps the ones it had)
  printf 'rtl-sdr=%s\ntrunk-recorder=%s\nwhisper=%s\nreadsb=%s\n' "$RTLSDR_B" "$TR_B" "$WHISPER_B" "$READSB_B" > "$tmp/BUILDS"
  chown -R root:root "$tmp"
  chmod -R u+rwX,go+rX,go-w "$tmp"
  mv "$tmp" "$rel"
  touch "$rel/.complete"
  say "release $name: staged"
}

# The code that ran before #58 (the old checkout's commit, with the old venv and the builds it used),
# as a release too: the first switch can go back to it in a second.
LEGACY_NAME=""
legacy_release() {
  local sha=$1 name
  if [ -z "$sha" ] || [ ! -x "$LEGACY_VENV/bin/python" ]; then return 0; fi
  name=$(repo_git rev-parse -q --verify "$sha^{commit}" 2>/dev/null) || return 0
  # only a commit the configured ref really has (as fetched from GitHub, not as the old checkout says)
  if ! repo_git merge-base --is-ancestor "$name" "refs/remotes/origin/$SIZEUP_REF" 2>/dev/null; then
    warn "no release of the old commit $(short "$name") to go back to: it isn't on origin/$SIZEUP_REF (or that couldn't be fetched)"
    return 0
  fi
  if [ ! -f "$RELEASES/$name/.complete" ]; then
    make_release "$name" "$name" "$LEGACY_VENV"
    {
      echo "rtl-sdr=$(readlink -f "$OPT/rtl-sdr")"
      echo "trunk-recorder=$(readlink -f "$OPT/trunk-recorder")"
      echo "whisper=$(readlink -f "$OPT/whisper")"
      echo "readsb=$READSB_B"                      # (none before #235: this installer's)
    } > "$RELEASES/$name/BUILDS"
    say "release $(short "$name"): what ran before the switch to releases (to go back to)"
  fi
  echo "$name" > "$RELEASES/.legacy"
  grep -qxF "$name" "$RELEASES/.history" 2>/dev/null || echo "$name" >> "$RELEASES/.history"
  LEGACY_NAME=$name
}

# -- preflight: the new release must work before anything switches to it ---------------------------
builds_of() { sed -n "s/^$2=//p" "$1/BUILDS" 2>/dev/null | head -n 1; }

preflight() {
  local rel=$1 pf rtl tr wh rs out bad=0 conf=$CONF
  step "preflight $(basename "$rel")"
  rtl=$(builds_of "$rel" rtl-sdr)
  tr=$(builds_of "$rel" trunk-recorder)
  wh=$(builds_of "$rel" whisper)
  rs=$(builds_of "$rel" readsb)
  [ -f "$conf" ] || conf="$rel/deploy/station/config.station.toml"
  pf=$(mktemp -d /tmp/sizeup-preflight.XXXXXX)
  chown "$SVC_USER:$SVC_USER" "$pf"
  pfpy() {
    runuser -u "$SVC_USER" -- env -C "$rel" HOME="$STATE" PYTHONPATH="$rel" SIZEUP_STATE_DIR="$pf" \
      PYTHONDONTWRITEBYTECODE=1 LD_LIBRARY_PATH="$rtl/lib" "$rel/venv/bin/python" "$@"
  }
  if out=$(pfpy -c 'import sizeup.app, sizeup.cloud.station, sizeup.cloud.stationmode, sizeup.web.server' 2>&1); then
    say "preflight: Python imports"
  else
    warn "preflight: imports fail: $(printf '%s' "$out" | tail -n 1)"; bad=1
  fi
  if out=$(pfpy -c 'import sys; from sizeup.config import load; load(sys.argv[1])' "$conf" 2>&1); then
    say "preflight: $conf loads"
  else
    warn "preflight: $conf doesn't load with this release: $(printf '%s' "$out" | tail -n 1)"; bad=1
  fi
  if out=$(pfpy -m sizeup --config "$conf" --init-state 2>&1); then
    say "preflight: the databases come up (sizeup --init-state in a scratch dir)"
  else
    warn "preflight: sizeup --init-state fails: $(printf '%s' "$out" | tail -n 1)"; bad=1
  fi
  rm -rf "$pf"
  if command -v systemd-analyze >/dev/null && [ -d "$rel/deploy/station/systemd" ]; then
    # (a program that isn't installed yet is fine here; a unit that doesn't parse is not)
    out=$(systemd-analyze verify "$rel"/deploy/station/systemd/*.service "$rel"/deploy/station/systemd/*.timer \
            "$rel"/deploy/station/systemd/*.path 2>&1 \
          | grep -F "$rel/deploy/station/systemd/" \
          | grep -iE 'unknown|failed to parse|invalid|bad-setting|missing' \
          | grep -viE 'not executable|no such file|not found' || true)
    if [ -z "$out" ]; then say "preflight: systemd units parse"; else warn "preflight: systemd units: $out"; bad=1; fi
  fi
  if [ ! -x "$rtl/bin/rtl_fm" ] || ldd "$rtl/bin/rtl_fm" 2>/dev/null | grep -q 'not found'; then
    warn "preflight: $rtl/bin/rtl_fm can't run"; bad=1
  fi
  # rtl_sdr (the same build): an airband dongle with several frequencies (#275, sizeup/radio/channelize.py). Without it
  # only those dongles are down, so it is said, not a reason to stay on the old release.
  if [ ! -x "$rtl/bin/rtl_sdr" ]; then warn "preflight: $rtl/bin/rtl_sdr missing: a dongle with several airband frequencies won't start"; fi
  if ! out=$(LD_LIBRARY_PATH="$rtl/lib:$tr/lib/trunk-recorder" "$tr/bin/trunk-recorder" --version 2>&1); then
    warn "preflight: trunk-recorder --version: $(printf '%s' "$out" | tail -n 1)"; bad=1
  fi
  if ! "$wh/bin/whisper-server" --help >/dev/null 2>&1; then
    warn "preflight: whisper-server --help fails"; bad=1
  fi
  if [ -n "$rs" ] && ! out=$(LD_LIBRARY_PATH="$rtl/lib" "$rs/bin/readsb" --version 2>&1); then
    warn "preflight: readsb --version: $(printf '%s' "$out" | tail -n 1)"; bad=1
  fi
  # The scripts the station runs with the SYSTEM python3 (stdlib only, no venv; tests/test_system_python.py
  # keeps this list complete): each must load there. Loaded as a module, so its main() doesn't run and
  # an error says what failed. (Not "adsbd.py help | grep -q usage": its usage exits 2, and under
  # pipefail that fails the pipeline even when grep matches. That refused 919cfc2.)
  local f
  for f in sizeup/radio/adsbd.py sizeup/radio/aisd.py sizeup/radio/trunkrecd.py sizeup/cloud/autoupdate.py sizeup/cloud/configupdate.py sizeup/cloud/logread.py tools/stt_diag.py; do
    [ -f "$rel/$f" ] || continue
    if out=$(python3 -I -B -c 'import importlib.util as u, sys
s = u.spec_from_file_location("preflight_check", sys.argv[1]); m = u.module_from_spec(s)
sys.modules[s.name] = m; s.loader.exec_module(m)' "$rel/$f" 2>&1); then
      say "preflight: $(basename "$f") loads with the system python3"
    else
      warn "preflight: $(basename "$f") doesn't load with the system $(python3 --version 2>&1): $(printf '%s' "$out" | tail -n 1)"
      bad=1
    fi
  done
  if [ "$bad" -ne 0 ]; then
    say "FAILED: preflight failed for $(basename "$rel"): not switching to it" >&2
    exit 87                                    # (only here: the updater won't retry a build that doesn't work)
  fi
  say "preflight: ok"
}

# -- activate: point the station at a release (system files, build links, current), one restart ----
swap_link() {     # swap_link TARGET LINK: a rename over the old link, never a moment without one
  local tmp
  tmp="$(dirname "$2")/.$(basename "$2").$$"
  ln -sfn "$1" "$tmp"
  mv -Tf "$tmp" "$2"
}

# what the running whisper-server was started with (written by start-whisper as the sizeup user):
# read as that user, bounded, never waiting long
whisper_argv() { timeout 5 runuser -u "$SVC_USER" -- head -c 8192 /run/sizeup-whisper/argv 2>/dev/null || true; }
# what sizeup-adsb runs: its supervisor, its unit and the readsb build behind the link (restarted only when one changed)
adsb_sig() { { cat "$LIB/adsbd.py" /etc/systemd/system/sizeup-adsb.service 2>/dev/null; readlink -f "$OPT/readsb" 2>/dev/null; } | sha256sum | cut -c1-16; }
# what sizeup-ais runs (#402): its supervisor and its unit (AIS-catcher is installed by hand: README "AIS receiver")
ais_sig() { { cat "$LIB/aisd.py" /etc/systemd/system/sizeup-ais.service 2>/dev/null || true; } | sha256sum | cut -c1-16; }
# what sizeup-logread runs (the station's journal reader, docs/station-logs.md)
logread_sig() { { cat "$LIB/logread.py" /etc/systemd/system/sizeup-logread.service 2>/dev/null || true; } | sha256sum | cut -c1-16; }
# what sizeup-trunk-recorder runs (#71): its supervisor and its unit, the trunk-recorder and librtlsdr builds behind the
# links, its config.json and talkgroups.csv (the sizeup user's directory: read as that user, bounded, never waiting
# long). Restarted only when one of them changed: a Python-only update leaves P25 on its control channel.
tr_sig() {
  {
    cat "$LIB/trunkrecd.py" "$TR_UNIT" 2>/dev/null
    readlink -f "$OPT/trunk-recorder" "$OPT/rtl-sdr" 2>/dev/null
    timeout 10 runuser -u "$SVC_USER" -- head -c 8388608 "$TR_DIR/config.json" "$TR_DIR/talkgroups.csv" 2>/dev/null || true
  } | sha256sum | cut -c1-16
}
# trunk_recorder_service TR_WAS: (re)start sizeup-trunk-recorder unless it runs and tr_sig is still TR_WAS
trunk_recorder_service() {
  [ -f "$TR_UNIT" ] || return 0                                 # (a release from before #71)
  systemctl enable --quiet sizeup-trunk-recorder.service
  if systemctl is-active --quiet sizeup-trunk-recorder.service && [ "$1" = "$(tr_sig)" ]; then
    say "trunk-recorder: unchanged, left running (Fire/EMS 15 keeps its control channel)"
  else
    systemctl restart sizeup-trunk-recorder.service
    say "trunk-recorder: (re)started (sizeup-trunk-recorder: on the dongle sizeup gives Fire/EMS 15)"
  fi
}

activate() {
  local name=$1 rel="$RELEASES/$1" sys pair t want have t0 t1 adsb_was ais_was tr_was leaving logread_was
  [ -f "$rel/.complete" ] || die "no staged release $name in $RELEASES"
  step "switch to release $name"
  adsb_was=$(adsb_sig)
  ais_was=$(ais_sig)
  logread_was=$(logread_sig)
  tr_was=$(tr_sig)
  # The system files: the release's own, or (a release from before #58) this installer's.
  sys="$rel/deploy/station"
  [ -f "$sys/start-station" ] || sys=$SELF_DIR
  [ -f "$sys/start-station" ] || die "no start-station next to $0"
  install -m 0755 "$sys/sizeup-station" /usr/local/bin/sizeup-station
  install -D -m 0755 "$sys/health-check.sh" "$LIB/health-check"
  install -D -m 0755 "$sys/start-station" "$LIB/start-station"
  install -D -m 0755 "$sys/start-whisper" "$LIB/start-whisper"
  install -D -m 0644 "$sys/../../sizeup/cloud/autoupdate.py" "$LIB/autoupdate.py"
  # the ADS-B decoder's supervisor (#235; a release from before it has none: the one installed stays)
  [ ! -f "$sys/../../sizeup/radio/adsbd.py" ] || install -D -m 0644 "$sys/../../sizeup/radio/adsbd.py" "$LIB/adsbd.py"
  # the AIS decoder's supervisor (#402; a release from before it has none)
  [ ! -f "$sys/../../sizeup/radio/aisd.py" ] || install -D -m 0644 "$sys/../../sizeup/radio/aisd.py" "$LIB/aisd.py"
  # trunk-recorder's supervisor (#71; a release from before it runs trunk-recorder inside sizeup-station)
  [ ! -f "$sys/../../sizeup/radio/trunkrecd.py" ] || install -D -m 0644 "$sys/../../sizeup/radio/trunkrecd.py" "$LIB/trunkrecd.py"
  for t in sizeup-usbfs.service sizeup-station.service sizeup-whisper.service sizeup-health.service sizeup-health.timer \
           sizeup-update.service sizeup-update.path sizeup-update.timer sizeup-ais.service sizeup-logread.service \
           sizeup-adsb.service sizeup-trunk-recorder.service sizeup-stt-encode.service; do
    [ -f "$sys/systemd/$t" ] || continue                       # (sizeup-adsb: from before #235; sizeup-trunk-recorder: #71;
                                                               # sizeup-usbfs: #269; sizeup-stt-encode: #709)
    install -m 0644 "$sys/systemd/$t" "/etc/systemd/system/$t"
  done
  install -D -m 0644 "$sys/systemd/journald-sizeup.conf" /etc/systemd/journald.conf.d/sizeup.conf
  # no usbfs buffer limit the moment usbcore loads or a dongle comes (#269; WSL2 loads usbcore only then): every update
  if [ -f "$sys/61-sizeup-usbfs.rules" ]; then
    install -D -m 0644 "$sys/61-sizeup-usbfs.rules" /etc/udev/rules.d/61-sizeup-usbfs.rules
    [ "$CI_MODE" -eq 1 ] || udevadm control --reload-rules 2>/dev/null || true
  fi
  install -d -m 2755 -o root -g systemd-journal /var/log/journal 2>/dev/null || install -d -m 2755 /var/log/journal
  # the journal reader (sizeup-logread, docs/station-logs.md): a user of its own in systemd-journal, never the sizeup user
  if [ -f "$sys/systemd/sizeup-logread.service" ]; then
    getent group systemd-journal >/dev/null || groupadd --system systemd-journal
    getent group sizeup-logs >/dev/null || groupadd --system sizeup-logs
    if ! id sizeup-logs >/dev/null 2>&1; then
      useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin --gid sizeup-logs \
        --comment "sizeup station journal reader" sizeup-logs
    fi
    usermod -g sizeup-logs -a -G systemd-journal sizeup-logs
    install -d -m 2770 -o sizeup-logs -g "$SVC_USER" /var/lib/sizeup-logs
    install -D -m 0644 "$sys/../../sizeup/cloud/logread.py" "$LIB/logread.py"
  fi
  rm -f "$ETC/build.env"                       # (before #58; the release's BUILD file says it now)
  # A config from before #58 read the talkgroups from the old checkout, which goes away: trunk-recorder's copy.
  if grep -qF "$LEGACY_APP/deploy/trunk-recorder/talkgroups.csv" "$CONF" 2>/dev/null; then
    sed -i "s#$LEGACY_APP/deploy/trunk-recorder/talkgroups.csv#$TR_DIR/talkgroups.csv#" "$CONF"
    say "config: [p25] talkgroups_file is now $TR_DIR/talkgroups.csv (trunk-recorder's copy, from the release)"
  fi
  # What this release adds to the config (#119: the FG2 channel; #47: our tones as heard; #233: HPN Tower; #271: the name), once per station;
  # the old file is kept beside it, one taken out by hand stays out (sizeup/cloud/configupdate.py, $ETC/config-updates).
  # --leaving: the release running now, which a failed switch goes back to: an addition it couldn't read waits.
  if [ -f "$rel/sizeup/cloud/configupdate.py" ] && [ -f "$CONF" ]; then
    leaving=$(readlink -f "$CURRENT" 2>/dev/null || true)
    [ "$leaving" != "$(readlink -f "$rel")" ] || leaving=""
    if out=$(python3 -I "$rel/sizeup/cloud/configupdate.py" "$CONF" "$ETC/config-updates" --leaving "$leaving" 2>&1); then
      [ -z "$out" ] || printf '%s\n' "$out" | while IFS= read -r line; do say "config: $line"; done
    else
      warn "config: additions not applied, $CONF unchanged: $(printf '%s' "$out" | tail -n 1)"
    fi
  fi
  if [ -f "$rel/deploy/station/config.station.toml" ]; then
    install -m 0640 -o root -g "$SVC_USER" "$rel/deploy/station/config.station.toml" "$CONF.dist"
  fi
  # trunk-recorder's working directory, from this release's deploy/trunk-recorder: written by the
  # sizeup user (it owns that directory; root never writes through a path it controls)
  as_user rm -f "$TR_DIR/talkgroups.csv" "$TR_DIR/unit-event.sh"       # (a link there goes, not what it points at)
  as_user install -m 0644 "$rel/deploy/trunk-recorder/talkgroups.csv" "$TR_DIR/talkgroups.csv"
  as_user install -m 0755 "$rel/deploy/trunk-recorder/unit-event.sh" "$TR_DIR/unit-event.sh"
  # Made from the repo's config.json each time (change it there): capture paths absolute, under $STATE.
  as_user python3 - "$rel/deploy/trunk-recorder/config.json" "$TR_DIR/config.json" "$STATE/captures" <<'PY'
import json, os, sys
src, dst, captures = sys.argv[1:4]
c = json.load(open(src))
c["captureDir"] = f"{captures}/p25"
c["tempDir"] = f"{captures}/p25-tmp"
for s in c.get("systems", []):
    s["talkgroupsFile"] = "talkgroups.csv"
    s["unitScript"] = "./unit-event.sh"
with open(dst + ".tmp", "w") as f:
    json.dump(c, f, indent=2)
os.replace(dst + ".tmp", dst)       # (replaces whatever is there, a link included: never written through)
PY
  as_user mkdir -p -m 0750 "$STATE/captures/p25" "$STATE/captures/p25-tmp" "$STATE/captures/clips"
  # The other P25 systems (#409: deploy/trunk-recorder/systems/<name>/, sizeup/radio/systems.py), each in its own
  # directory under trunk-recorder's: its config.json (capture paths absolute, under $STATE) and talkgroups.csv.
  # Nothing of them runs until Settings > Radios gives one a dongle (trunkrecd.py SystemSupervisor).
  if [ -d "$rel/deploy/trunk-recorder/systems" ]; then
    for sysdir in "$rel"/deploy/trunk-recorder/systems/*/; do
      [ -f "$sysdir/config.json" ] || continue
      [ ! -f "$sysdir/probe.json" ] || continue        # a reception probe (#436): sizeup makes it on the station
      sysname=$(basename "$sysdir")
      case "$sysname" in *[!a-z0-9_-]*|'') continue ;; esac
      as_user mkdir -p -m 0755 "$TR_DIR/systems/$sysname"
      as_user rm -f "$TR_DIR/systems/$sysname/talkgroups.csv"
      as_user install -m 0644 "$sysdir/talkgroups.csv" "$TR_DIR/systems/$sysname/talkgroups.csv"
      as_user python3 - "$sysdir/config.json" "$TR_DIR/systems/$sysname/config.json" "$STATE/captures" "$sysname" <<'PY'
import json, os, sys
src, dst, captures, name = sys.argv[1:5]
c = json.load(open(src))
c["captureDir"] = f"{captures}/p25-{name}"
c["tempDir"] = f"{captures}/p25-{name}-tmp"
for s in c.get("systems", []):
    s["talkgroupsFile"] = "talkgroups.csv"
    s["unitScript"] = "../../unit-event.sh"
with open(dst + ".tmp", "w") as f:
    json.dump(c, f, indent=2)
os.replace(dst + ".tmp", dst)
PY
      as_user mkdir -p -m 0750 "$STATE/captures/p25-$sysname" "$STATE/captures/p25-$sysname-tmp"
    done
  fi
  # The builds this release was staged with, then the release itself: renames, nothing rebuilt.
  while IFS= read -r pair; do
    case "${pair%%=*}" in rtl-sdr|trunk-recorder|whisper|readsb) ;; *) continue ;; esac
    [ -d "${pair#*=}" ] || die "release $name wants ${pair#*=}, which isn't there: stage it again"
    swap_link "${pair#*=}" "$OPT/${pair%%=*}"
  done < "$rel/BUILDS"
  for t in rtl_fm rtl_test rtl_eeprom; do ln -sfn "$OPT/rtl-sdr/bin/$t" "/usr/local/bin/$t"; done
  ln -sfn "$OPT/whisper/bin/whisper-server" /usr/local/bin/whisper-server
  swap_link "releases/$name" "$CURRENT"
  echo "$name" >> "$RELEASES/.history"
  ldconfig
  if [ "$CI_MODE" -eq 1 ] || [ "$HAVE_SYSTEMD" -eq 0 ]; then
    say "release $name is current (CI: nothing restarted)"
    return 0
  fi
  systemctl daemon-reload
  systemctl enable --quiet sizeup-station.service sizeup-whisper.service sizeup-health.timer \
    sizeup-update.path sizeup-update.timer
  [ ! -f /etc/systemd/system/sizeup-adsb.service ] || systemctl enable --quiet sizeup-adsb.service
  [ ! -f /etc/systemd/system/sizeup-ais.service ] || systemctl enable --quiet sizeup-ais.service
  [ ! -f /etc/systemd/system/sizeup-logread.service ] || systemctl enable --quiet sizeup-logread.service
  [ ! -f /etc/systemd/system/sizeup-stt-encode.service ] || systemctl enable --quiet sizeup-stt-encode.service
  # no usbfs buffer limit (#269), at every boot and now, before the dongles' services (re)start; never fails the switch
  if [ -f /etc/systemd/system/sizeup-usbfs.service ]; then
    systemctl enable --quiet sizeup-usbfs.service || warn "sizeup-usbfs: couldn't enable it"
    systemctl restart sizeup-usbfs.service || warn "sizeup-usbfs: didn't run (systemctl status sizeup-usbfs)"
  fi
  # trunk-recorder first: sizeup-station then hands the dongle to (or adopts) the one that runs. Left running unless
  # what it runs changed, so a Python-only update keeps Fire/EMS 15 on the air (same trunk-recorder PID).
  trunk_recorder_service "$tr_was"
  t0=$(date +%s%N)
  systemctl restart sizeup-station.service
  t1=$(date +%s%N)
  # the STT input encoder (#709): the same release's code as sizeup-station (PartOf: restarted with it; started here
  # the first time). Not there or not starting: the station makes the FLAC on its own thread, as before
  if [ -f /etc/systemd/system/sizeup-stt-encode.service ]; then
    systemctl restart sizeup-stt-encode.service || warn "sizeup-stt-encode: didn't start (systemctl status sizeup-stt-encode)"
  fi
  # whisper-server is a service of its own: restarted only when its program, model or flags change
  want=$("$LIB/start-whisper" --print 2>/dev/null || true)
  have=$(whisper_argv)
  if systemctl is-active --quiet sizeup-whisper.service && [ "$want" = "$have" ]; then
    say "whisper-server: unchanged, left running (the model stays loaded)"
  else
    systemctl restart sizeup-whisper.service
    say "whisper-server: (re)started"
  fi
  # the ADS-B decoder: idle with no dongle named; left running through an update unless it changed
  if [ -f /etc/systemd/system/sizeup-adsb.service ]; then
    if systemctl is-active --quiet sizeup-adsb.service && [ "$adsb_was" = "$(adsb_sig)" ]; then
      say "sizeup-adsb: unchanged, left running"
    else
      systemctl restart sizeup-adsb.service
      say "sizeup-adsb: (re)started (readsb runs only on the dongle named for ADS-B)"
    fi
  fi
  # the AIS decoder (#402): idle unless [vessels.receiver] names a dongle; left running unless it changed
  if [ -f /etc/systemd/system/sizeup-ais.service ]; then
    if systemctl is-active --quiet sizeup-ais.service && [ "$ais_was" = "$(ais_sig)" ]; then
      say "sizeup-ais: unchanged, left running"
    else
      systemctl restart sizeup-ais.service
      say "sizeup-ais: (re)started (AIS-catcher runs only on the dongle named for AIS)"
    fi
  fi
  # the journal reader: left running unless it changed (a restart re-reads from its cursor: nothing lost)
  if [ -f /etc/systemd/system/sizeup-logread.service ]; then
    if systemctl is-active --quiet sizeup-logread.service && [ "$logread_was" = "$(logread_sig)" ]; then
      say "sizeup-logread: unchanged, left running"
    else
      systemctl restart sizeup-logread.service || warn "sizeup-logread: didn't start (systemctl status sizeup-logread)"
    fi
  fi
  systemctl restart sizeup-health.timer
  # (a run by hand stopped them: they start again when it ends)
  [ "$PAUSED_UPDATER" -eq 1 ] || systemctl start sizeup-update.path sizeup-update.timer
  say "release $name is current; sizeup-station restarted in $(( (t1 - t0) / 1000000 )) ms"
}

# healthy BUILD SECONDS: /healthz answers with that build ("" = any) within SECONDS
healthy() {
  local build=$1 limit=$2 port i got
  port=$(python3 -c 'import sys, tomllib; print(int(tomllib.load(open(sys.argv[1], "rb")).get("web", {}).get("port", 8090)))' "$CONF" 2>/dev/null || echo 8090)
  for i in $(seq 1 "$limit"); do
    got=$(curl -fsS --max-time 2 "http://127.0.0.1:$port/healthz" 2>/dev/null \
      | python3 -c 'import json, sys; print(json.load(sys.stdin).get("build", "") or "-")' 2>/dev/null || true)
    if [ -n "$got" ] && { [ -z "$build" ] || [ "${build#"$got"}" != "$build" ]; }; then
      say "sizeup-station answers ($(short "$got")) after ${i} s: http://localhost:$port (station page)"
      return 0
    fi
    sleep 1
  done
  return 1
}

if [ -n "$STAGE_SHA" ]; then
  # -- the auto-updater: the release beside the running one, preflighted. Nothing switches. ---------
  STEP="stage $STAGE_SHA"
  [ "$SIZEUP_SOURCE" = git ] || die "--stage: this station runs from a folder, not git"
  user_and_dirs
  packages
  builds
  model
  # Exactly this commit, and only if main has it: a full sha, looked up as an object (never as a
  # branch or tag of that name), checked against origin/main here as well as by the updater.
  [[ "$STAGE_SHA" =~ ^[0-9a-f]{40}$ ]] || die "--stage: a full 40-character commit sha"
  ensure_repo
  sha=$(repo_git rev-parse -q --verify "$STAGE_SHA^{commit}" 2>/dev/null || true)
  [ "$sha" = "$STAGE_SHA" ] || die "--stage: no commit $STAGE_SHA in $REPO"
  repo_git merge-base --is-ancestor "$sha" "refs/remotes/origin/main" || die "--stage: $sha isn't on origin/main"
  make_release "$sha" "$sha"
  preflight "$RELEASES/$sha"
  STEP=""
  say "staged $sha"
  exit 0
fi
if [ -n "$ACTIVATE_NAME" ]; then
  STEP="activate $ACTIVATE_NAME"
  activate "$ACTIVATE_NAME"
  STEP=""
  exit 0
fi

# -- install / repair / update ----------------------------------------------------------------------
packages
time_sync
user_and_dirs
save_install_conf
builds
model

step "sizeup code ($SIZEUP_SOURCE)"
BACK=""                                   # the release to go back to if the new one doesn't come up
[ -L "$CURRENT" ] && BACK=$(basename "$(readlink -f "$CURRENT")")
LEGACY_SHA=""
if [ ! -L "$CURRENT" ] && [ -d "$LEGACY_APP/.git" ]; then
  # The first run since #58: what ran so far. build.env (the old installer wrote it), else the
  # checkout's HEAD before the old installer's --update moved it (HEAD@{1}), else HEAD.
  LEGACY_SHA=$(sed -n 's/^SIZEUP_BUILD=//p' "$ETC/build.env" 2>/dev/null | head -n 1)
  [ -n "$LEGACY_SHA" ] || LEGACY_SHA=$(legacy_git rev-parse -q --verify 'HEAD@{1}' 2>/dev/null || true)
  [ -n "$LEGACY_SHA" ] || LEGACY_SHA=$(legacy_git rev-parse HEAD 2>/dev/null || true)
  say "code: moving this station to side-by-side releases (it ran $(short "${LEGACY_SHA:-?}") from $LEGACY_APP)"
fi
SHA=""
if [ "$SIZEUP_SOURCE" = dir ]; then
  [ -n "$OPT_FROM_DIR" ] || die "installed from a folder: run again with --from-dir <the new copy> (or --repo/--ref for git)"
  OPT_FROM_DIR=$(cd "$OPT_FROM_DIR" && pwd)
  if [ ! -f "$OPT_FROM_DIR/pyproject.toml" ] || [ ! -d "$OPT_FROM_DIR/sizeup" ]; then die "--from-dir $OPT_FROM_DIR: not a sizeup checkout"; fi
  SHA=$(git -c safe.directory='*' -C "$OPT_FROM_DIR" rev-parse HEAD 2>/dev/null || true)
  NAME="dir-$(date +%Y%m%d-%H%M%S)"
  make_release "$NAME" "$SHA"
else
  ensure_repo
  if [ "$NO_FETCH" -eq 1 ] && [ -n "$LEGACY_SHA" ]; then
    # An installer from before #58 already fetched, checked the new code out in $LEGACY_APP and ran
    # this one: that commit is the one to run.
    legacy_bundle
    repo_git fetch -q "$LEGACY_BUNDLE" "+HEAD:refs/sizeup/checkout-head"
    SHA=$(repo_git rev-parse refs/sizeup/checkout-head)
    install_key
    repo_git fetch -q --force origin "+refs/heads/$SIZEUP_REF:refs/remotes/origin/$SIZEUP_REF" 2>/dev/null \
      || warn "couldn't fetch $SIZEUP_REF from $SIZEUP_REPO now (the updater fetches it later)"
  elif [ "$UPDATE" -eq 1 ] || [ -n "$OPT_REF$OPT_REPO" ] || [ -z "$BACK" ]; then
    step "fetch $SIZEUP_REF"
    fetch_repo
    SHA=$(resolve_ref "$SIZEUP_REF")
  else
    SHA=$(cat "$CURRENT/BUILD")
    say "code: keeping release $(short "$SHA") (sizeup-station update fetches $SIZEUP_REF)"
  fi
  if [ -n "$LEGACY_SHA" ]; then
    legacy_release "$LEGACY_SHA"
    BACK=$LEGACY_NAME
  fi
  NAME=$SHA
  make_release "$NAME" "$SHA"
fi
REL="$RELEASES/$NAME"
[ -z "$LEGACY_BUNDLE" ] || rm -f "$LEGACY_BUNDLE"
if [ "$REBUILD" -eq 1 ]; then                 # (a release staged before: it runs with the rebuilt ones now)
  printf 'rtl-sdr=%s\ntrunk-recorder=%s\nwhisper=%s\nreadsb=%s\n' "$RTLSDR_B" "$TR_B" "$WHISPER_B" "$READSB_B" > "$REL/BUILDS"
fi

# -- config ----------------------------------------------------------------------------------------
step "config ($CONF)"
if [ ! -f "$CONF" ]; then
  install -m 0640 -o root -g "$SVC_USER" "$REL/deploy/station/config.station.toml" "$CONF"
  say "config: new $CONF from the template"
elif ! cmp -s "$CONF" "$REL/deploy/station/config.station.toml"; then
  say "config: keeping your $CONF (the current template is $CONF.dist)"
fi
# (a new box: the talkgroups the config names, before the preflight loads it)
[ -f "$TR_DIR/talkgroups.csv" ] || as_user install -m 0644 "$REL/deploy/trunk-recorder/talkgroups.csv" "$TR_DIR/talkgroups.csv"
preflight "$REL"
# The station's incident-source adapter (#301), when its key is set up: into a copy of this release (side by side,
# sizeup/cloud/autoupdate.py, the same as an automatic update). Never fatal here: without it, the release runs as is.
if [ "$SIZEUP_SOURCE" = git ] && [ -f "$ETC/adapter-deploy-key" ] && [ -f "$REL/sizeup/cloud/autoupdate.py" ]; then
  if out=$(python3 -I "$REL/sizeup/cloud/autoupdate.py" adapter stage "$NAME" 2>&1); then
    NAME=$(printf '%s\n' "$out" | tail -n 1)
    REL="$RELEASES/$NAME"
    say "incident-source adapter: in release $NAME"
  else
    warn "incident-source adapter: not installed ($(printf '%s' "$out" | tail -n 1)): the release runs without it"
  fi
fi

ask_secrets 0

# A volk profile makes GNU Radio (trunk-recorder) use this CPU's fastest kernels: once, a few minutes.
if [ "$CI_MODE" -eq 0 ] && command -v volk_profile >/dev/null && [ ! -f "$STATE/.volk/volk_config" ]; then
  step "volk_profile (once, a few minutes)"
  as_user env HOME="$STATE" volk_profile >/dev/null 2>&1 || warn "volk_profile failed (trunk-recorder still works, a bit slower)"
fi

step "dongles (udev, modprobe, ld.so)"
cat > /etc/udev/rules.d/60-sizeup-rtlsdr.rules <<'EOF'
# sizeup: RTL-SDR dongles (RTL2838 / RTL2832U) usable by the plugdev group (the sizeup user)
SUBSYSTEM=="usb", ATTRS{idVendor}=="0bda", ATTRS{idProduct}=="2838", ENV{ID_SOFTWARE_RADIO}="1", MODE="0660", GROUP="plugdev"
SUBSYSTEM=="usb", ATTRS{idVendor}=="0bda", ATTRS{idProduct}=="2832", ENV{ID_SOFTWARE_RADIO}="1", MODE="0660", GROUP="plugdev"
EOF
cat > /etc/modprobe.d/sizeup-rtlsdr-blacklist.conf <<'EOF'
# sizeup: keep the DVB-T TV drivers off the RTL-SDRs (librtlsdr also detaches them)
blacklist dvb_usb_rtl28xxu
blacklist rtl2832
blacklist rtl2830
blacklist rtl2832_sdr
EOF
# The blog librtlsdr first for everything that loads librtlsdr.so.0 (sizeup's serial lookup, and
# gr-osmosdr on Debian / Pi OS, whose own librtlsdr0 predates the V4). Ubuntu 24.04's gr-osmosdr uses
# librtlsdr.so.2 (osmocom 2.0.1, which knows the V4 too). Through the link: it follows the release.
echo "$OPT/rtl-sdr/lib" > /etc/ld.so.conf.d/00-sizeup-rtlsdr.conf
# The kernel's usbfs buffer limit (#269): shared by every dongle on this host (readsb, rtl_fm, trunk-recorder), 16 MB
# by default, and with about six dongles it runs out ("Failed to submit transfer", readsb "lost the USB device"). 0 =
# no limit: modprobe.d where usbcore is a module (at its next load), now through /sys (usbcore built in: WSL2, Pi OS),
# and every boot and readsb start by sizeup-usbfs.service and sizeup-adsb's ExecStartPre. Missing or read-only: noted.
# udev: no usbfs limit as usbcore loads or a dongle comes (#269: WSL2 loads usbcore only then; on every update too)
[ ! -f "$SELF_DIR/61-sizeup-usbfs.rules" ] || install -D -m 0644 "$SELF_DIR/61-sizeup-usbfs.rules" /etc/udev/rules.d/61-sizeup-usbfs.rules
cat > /etc/modprobe.d/sizeup-usbfs.conf <<'EOF'
# sizeup (#269): no usbfs buffer limit, for many RTL-SDRs on one host (sizeup-usbfs.service sets it when built in)
options usbcore usbfs_memory_mb=0
EOF
usbfs=/sys/module/usbcore/parameters/usbfs_memory_mb
if [ ! -e "$usbfs" ]; then
  say "usbfs_memory_mb: no $usbfs here (nothing to set)"
elif [ "$(cat "$usbfs" 2>/dev/null)" = 0 ]; then
  say "usbfs_memory_mb: 0 (no limit)"
elif { echo 0 > "$usbfs"; } 2>/dev/null && [ "$(cat "$usbfs" 2>/dev/null)" = 0 ]; then
  say "usbfs_memory_mb: now 0 (no limit on USB transfer memory)"
else
  warn "usbfs_memory_mb: $(cat "$usbfs" 2>/dev/null || echo '?') and it can't be written (readsb may run out of USB memory)"
fi
if [ "$CI_MODE" -eq 0 ]; then
  udevadm control --reload-rules 2>/dev/null || true
  udevadm trigger --subsystem-match=usb 2>/dev/null || true
  modprobe -r dvb_usb_rtl28xxu 2>/dev/null || true
fi

if [ "$CI_MODE" -eq 0 ] && ! systemctl is-active --quiet sizeup-station 2>/dev/null; then
  as_user env -C "$REL" PYTHONPATH="$REL" SIZEUP_STATE_DIR="$STATE" "$REL/venv/bin/python" -m sizeup \
    --config "$CONF" --init-state || die "sizeup --init-state failed"
fi
activate "$NAME"
if command -v systemd-analyze >/dev/null; then
  systemd-analyze verify /etc/systemd/system/sizeup-station.service /etc/systemd/system/sizeup-whisper.service \
    /etc/systemd/system/sizeup-adsb.service /etc/systemd/system/sizeup-ais.service /etc/systemd/system/sizeup-trunk-recorder.service \
    /etc/systemd/system/sizeup-logread.service /etc/systemd/system/sizeup-stt-encode.service \
    /etc/systemd/system/sizeup-usbfs.service /etc/systemd/system/sizeup-health.timer /etc/systemd/system/sizeup-update.path \
    /etc/systemd/system/sizeup-update.timer || warn "systemd-analyze verify complained (above)"
fi

if [ "$CI_MODE" -eq 0 ]; then
  if healthy "$SHA" 90; then
    say "status: sizeup-station status · checks: sizeup-station doctor"
    python3 -I "$LIB/autoupdate.py" prune || warn "pruning old releases failed"
  elif [ -n "$BACK" ] && [ "$BACK" != "$NAME" ] && [ -f "$RELEASES/$BACK/.complete" ]; then
    warn "release $NAME didn't answer within 90 s: going back to $BACK (sizeup-station logs)"
    activate "$BACK"
    die "release $NAME didn't come up; the station runs $BACK again"
  else
    warn "sizeup-station hasn't answered yet: sizeup-station logs"
  fi
fi
STEP=""
say "done ($SIZEUP_REF $(short "${SHA:-$NAME}"), release $NAME, model $SIZEUP_MODEL)"
