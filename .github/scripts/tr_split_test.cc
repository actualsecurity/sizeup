// The station's trunk-recorder patch (#638, deploy/station/install-linux.sh tr_patch) on the real transmission_sink:
// a vector source with the tags trunk-recorder's P25 frame assembler puts on its audio ("src_id", "grp_id",
// "terminate") feeds the sink in fixed windows; each case checks the transmissions it made (radio ID, samples, the WAV
// on disk) and, for SIZEUP_TR_SPLIT=log, what it logged. The live tap (#1036, SIZEUP_TR_LIVE): a socket spy bound at
// <run dir>/live.sock gets its datagrams; the WAVs must be the same bytes with it on or off. Built against the
// trunk-recorder source tree and its libtrunk-recorder.a by .github/scripts/tr-split-test.sh. Synthetic audio,
// invented radio IDs.
#include "trunk-recorder/call.h"
#include "trunk-recorder/global_structs.h"
#include "trunk-recorder/gr_blocks/transmission_sink.h"

#include <boost/core/null_deleter.hpp>
#include <boost/log/core.hpp>
#include <boost/log/sinks/sync_frontend.hpp>
#include <boost/log/sinks/text_ostream_backend.hpp>
#include <boost/make_shared.hpp>
#include <gnuradio/blocks/vector_source.h>
#include <gnuradio/top_block.h>
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dirent.h>
#include <fcntl.h>
#include <functional>
#include <iomanip>
#include <map>
#include <iostream>
#include <sstream>
#include <string>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <thread>
#include <unistd.h>
#include <vector>

static std::string temp_dir;
static std::ostringstream logged;

class StubCall : public Call {
public:
  bool conventional;
  long grant_src;
  bool encrypted = false; // (#1036) a test turns it on mid-way
  long encrypt_at_call = 0; // (#1036) or from this call of get_encrypted() on (0: never)
  long encrypted_calls = 0;
  StubCall(bool c, long g) : conventional(c), grant_src(g) {}
  long get_call_num() override { return 1; }
  void restart_call() override {  }
  void stop_call() override {  }
  void conclude_call() override {  }
  void set_sigmf_recorder(Recorder *r) override {  }
  Recorder * get_sigmf_recorder() override { return {}; }
  void set_debug_recorder(Recorder *r) override {  }
  Recorder * get_debug_recorder() override { return {}; }
  void set_recorder(Recorder *r) override {  }
  Recorder * get_recorder() override { return {}; }
  double get_freq() override { return 770181250.0; }
  int get_sys_num() override { return {}; }
  std::string get_short_name() override { return "test"; }
  std::string get_capture_dir() override { return temp_dir; }
  std::string get_temp_dir() override { return temp_dir; }
  void set_freq(double f) override {  }
  long get_talkgroup() override { return 9211; }
  bool update(TrunkMessage message) override { return {}; }
  int get_idle_count() override { return {}; }
  void increase_idle_count() override {  }
  void reset_idle_count() override {  }
  int since_last_update() override { return {}; }
  double since_last_voice_update() override { return {}; }
  long elapsed() override { return {}; }
  double get_current_length() override { return {}; }
  long get_stop_time() override { return {}; }
  void set_debug_recording(bool m) override {  }
  bool get_debug_recording() override { return {}; }
  void set_sigmf_recording(bool m) override {  }
  bool get_sigmf_recording() override { return {}; }
  void set_state(State s) override {  }
  State get_state() override { return {}; }
  void set_monitoring_state(MonitoringState s) override {  }
  MonitoringState get_monitoring_state() override { return {}; }
  void set_phase2_tdma(bool m) override {  }
  bool get_phase2_tdma() override { return {}; }
  void set_tdma_slot(int s) override {  }
  int get_tdma_slot() override { return {}; }
  bool get_is_analog() override { return {}; }
  void set_is_analog(bool a) override {  }
  const char * get_xor_mask() override { return {}; }
  time_t get_start_time() override { return {}; }
  std::int64_t get_start_time_ms() override { return {}; }
  bool is_conventional() override { return conventional; }
  void set_encrypted(bool m) override {  }
  bool get_encrypted() override {
    encrypted_calls++;
    return encrypted || (encrypt_at_call > 0 && encrypted_calls >= encrypt_at_call);
  }
  void set_emergency(bool m) override {  }
  bool get_emergency() override { return {}; }
  int get_priority() override { return {}; }
  bool get_mode() override { return {}; }
  bool get_duplex() override { return {}; }
  double get_signal() override { return {}; }
  double get_noise() override { return {}; }
  int get_freq_error() override { return {}; }
  void set_signal(double s) override {  }
  void set_noise(double n) override {  }
  std::string get_talkgroup_display() override { return "9211"; }
  void set_talkgroup_tag(std::string tag) override {  }
  void clear_transmission_list() override {  }
  boost::property_tree::ptree get_stats() override { return {}; }
  std::string get_talkgroup_tag() override { return {}; }
  std::string get_system_type() override { return "p25"; }
  double get_final_length() override { return {}; }
  long get_current_source_id() override { return grant_src; }
  bool get_conversation_mode() override { return {}; }
  System * get_system() override { return {}; }
  std::vector<Transmission> get_transmissions() override { return {}; }
};

struct Tag {
  long at;
  const char *key;
  long value;
};

struct Got {
  std::vector<Transmission> txs;
  std::string log;
};

static const long RA = 9900101, RA2 = 9900111, RB = 9900202, RC = 9900404, RV = 9900303, RG = 9900909; // invented radio IDs
static int W = 200; // samples per work() call

// The real sink, its work() first calling the test's hook (the sample it starts at): to change what is wanted, or the
// call, at a known place, and to empty the socket spy between blocks.
typedef std::function<void(long, StubCall &)> Hook;
class HookSink : public gr::blocks::transmission_sink {
public:
  Hook hook;
  StubCall *call = nullptr;
  HookSink()
      : gr::sync_block("transmission_sink", gr::io_signature::make(1, 1, sizeof(int16_t)), gr::io_signature::make(0, 0, 0)),
        gr::blocks::transmission_sink(1, 8000, 16) {}
  int work(int n, gr_vector_const_void_star &in, gr_vector_void_star &out) override {
    if (hook) {
      hook((long)nitems_read(0), *call);
    }
    return gr::blocks::transmission_sink::work(n, in, out);
  }
};

static Got run(const char *mode, bool conventional, long grant, int n, const std::vector<Tag> &tags, Hook hook = nullptr,
               StubCall *again = nullptr) {
  setenv("SIZEUP_TR_SPLIT", mode, 1);
  logged.str("");
  StubCall call(conventional, grant);
  auto hs = gnuradio::get_initial_sptr(new HookSink());
  hs->hook = hook;
  hs->call = &call;
  gr::blocks::transmission_sink::sptr sink = hs;
  sink->start_recording(&call);
  std::vector<short> data(n);
  unsigned lcg = 12345;
  for (int i = 0; i < n; i++) {
    lcg = lcg * 1103515245u + 12345u; // never silent, never periodic: a sample shifted anywhere shows
    data[i] = (short)(1000 + (lcg >> 16) % 30000);
  }
  std::vector<gr::tag_t> gtags;
  for (const Tag &t : tags) {
    gr::tag_t g;
    g.offset = t.at;
    g.key = pmt::intern(t.key);
    g.value = pmt::from_long(t.value);
    g.srcid = pmt::intern("test");
    gtags.push_back(g);
  }
  gr::blocks::vector_source_s::sptr src = gr::blocks::vector_source_s::make(data, false, 1, gtags);
  sink->set_output_multiple(W);
  sink->set_max_noutput_items(W);
  gr::top_block_sptr tb = gr::make_top_block("tr_split_test");
  tb->connect(src, 0, sink, 0);
  tb->run(W);
  if (again) {
    sink->start_recording(again); // (#1036) a new call on the sink, the old one never stopped
  }
  sink->stop_recording();
  Got got;
  got.txs = sink->get_transmission_list();
  got.log = logged.str();
  return got;
}

static int failures = 0;

static void expect(const char *name, const Got &got, const std::vector<std::pair<long, long>> &want,
                   const char *log_has = nullptr, const char *log_lacks = nullptr) {
  bool ok = got.txs.size() == want.size();
  for (size_t i = 0; ok && i < want.size(); i++) {
    ok = got.txs[i].source == want[i].first && got.txs[i].sample_count == want[i].second;
    struct stat st;
    ok = ok && stat(got.txs[i].filename.c_str(), &st) == 0 && st.st_size == 44 + 2 * want[i].second;
  }
  if (log_has && got.log.find(log_has) == std::string::npos) {
    ok = false;
  }
  if (log_lacks && got.log.find(log_lacks) != std::string::npos) {
    ok = false;
  }
  std::cout << (ok ? "ok    " : "FAIL  ") << name << ":";
  for (const Transmission &t : got.txs) {
    std::cout << " [" << t.source << " " << t.sample_count << "]";
  }
  std::cout << std::endl;
  if (!ok) {
    failures++;
    std::cout << "  want:";
    for (const auto &w : want) {
      std::cout << " [" << w.first << " " << w.second << "]";
    }
    std::cout << std::endl << got.log << std::endl;
  }
}

static std::string slurp(const std::string &path) {
  std::FILE *f = std::fopen(path.c_str(), "rb");
  std::string out;
  if (!f) {
    return "(missing)";
  }
  char buf[8192];
  size_t n;
  while ((n = std::fread(buf, 1, sizeof buf, f)) > 0) {
    out.append(buf, n);
  }
  std::fclose(f);
  return out;
}

// log must be stock: the same transmissions, the same bytes in each WAV
static void same_as_stock(const char *name, const std::vector<Tag> &tags, int n) {
  Got off = run("off", false, RA, n, tags);
  Got log = run("log", false, RA, n, tags);
  bool ok = off.txs.size() == log.txs.size() && !off.txs.empty();
  for (size_t i = 0; ok && i < off.txs.size(); i++) {
    ok = off.txs[i].source == log.txs[i].source && off.txs[i].sample_count == log.txs[i].sample_count &&
         slurp(off.txs[i].filename) == slurp(log.txs[i].filename);
  }
  std::cout << (ok ? "ok    " : "FAIL  ") << name << ": " << off.txs.size() << " transmission(s), byte for byte" << std::endl;
  if (!ok) {
    failures++;
  }
}

// SIZEUP_TR_PERTX=1 (#986): each transmission linked into <captureDir>/sizeup-tx/ with its sidecar as it ends, the WAV
// whole then (its header's lengths written), the same file as the transmission's own; unset: nothing there.
static std::vector<std::string> pertx_files() {
  std::vector<std::string> out;
  std::string dir = temp_dir + "/sizeup-tx";
  DIR *d = opendir(dir.c_str());
  if (!d) {
    return out;
  }
  while (struct dirent *e = readdir(d)) {
    if (e->d_name[0] != '.') {
      out.push_back(dir + "/" + e->d_name);
    }
  }
  closedir(d);
  std::sort(out.begin(), out.end());
  return out;
}

static void pertx_clear() {
  for (const std::string &f : pertx_files()) {
    std::remove(f.c_str());
  }
}

static unsigned le32(const std::string &b, size_t at) {
  return (unsigned char)b[at] | ((unsigned char)b[at + 1] << 8) | ((unsigned char)b[at + 2] << 16) |
         ((unsigned)(unsigned char)b[at + 3] << 24);
}

static void pertx_case(const char *name, const char *mode, const std::vector<Tag> &tags, int n) {
  pertx_clear();
  setenv("SIZEUP_TR_PERTX", "1", 1);
  Got got = run(mode, false, RA, n, tags);
  unsetenv("SIZEUP_TR_PERTX");
  std::vector<std::string> files = pertx_files();
  bool ok = !got.txs.empty() && files.size() == 2 * got.txs.size();
  std::string why;
  // Each part's call stem as the concluder names it: Call_Concluder::create_base_filename (5.2.0, the default
  // filenameFormat) from the stub call (talkgroup 9211, 770181250 Hz, TDMA slot 0, call 1) and Call's start, the
  // earliest transmission's start_time_ms: of those ended so far when the part is handed on. (In this harness a cut's
  // start, set back by its held samples from a clock that ran no time, can come before the first one's; on air the
  // held samples come after the first transmission's, so the stem never changes within a call.)
  auto stem_of = [&](size_t upto) {
    std::int64_t first = 0;
    for (size_t i = 0; i <= upto && i < got.txs.size(); i++) {
      const std::int64_t ms = got.txs[i].start_time_ms;
      if (ms > 0 && (first == 0 || ms < first)) {
        first = ms;
      }
    }
    std::ostringstream ts;
    ts << (long long)(first / 1000) << '.' << std::setw(3) << std::setfill('0') << (int)(first % 1000);
    return std::to_string(9211L) + "-" + ts.str() + "_" + std::to_string(static_cast<long>(std::llround(770181250.0))) +
           "." + std::to_string(0) + "-call_" + std::to_string(1L);
  };
  for (size_t k = 0; ok && k < got.txs.size(); k++) {
    const std::string stem = stem_of(k);
    std::string json = temp_dir + "/sizeup-tx/" + stem + "-t" + std::to_string(k) + ".json";
    std::string wav = json.substr(0, json.size() - 5) + ".wav";
    if (std::find(files.begin(), files.end(), json) == files.end()) {
      json.clear();
    }
    std::string j = json.empty() ? "" : slurp(json);
    std::string b = wav.empty() ? "" : slurp(wav);
    const Transmission &t = got.txs[k];
    ok = !json.empty() && j.find("\"k\": " + std::to_string(k) + ",") != std::string::npos &&
         j.find("\"src\": " + std::to_string(t.source) + ",") != std::string::npos &&
         j.find("\"samples\": " + std::to_string(t.sample_count) + ",") != std::string::npos &&
         j.find("\"talkgroup\": 9211,") != std::string::npos &&
         j.find("\"call\": \"" + stem + "\"") != std::string::npos &&
         j.find("\"start_time_ms\": " + std::to_string(t.start_time_ms) + ",") != std::string::npos;
    // the WAV: whole (header lengths final), the transmission's own bytes
    ok = ok && b.size() == 44 + 2 * (size_t)t.sample_count && le32(b, 40) == 2 * (unsigned)t.sample_count &&
         le32(b, 4) == b.size() - 8 && b == slurp(t.filename);
    struct stat a, c;
    ok = ok && stat(wav.c_str(), &a) == 0 && stat(t.filename.c_str(), &c) == 0 && a.st_ino == c.st_ino;
    if (!ok) {
      why = "part " + std::to_string(k) + " (" + stem + "): " + j;
    }
  }
  std::cout << (ok ? "ok    " : "FAIL  ") << name << ": " << got.txs.size() << " transmission(s), " << files.size()
            << " file(s) handed on" << std::endl;
  if (!ok) {
    failures++;
    std::cout << "  " << why << std::endl;
    for (const std::string &f : files) {
      std::cout << "  " << f << std::endl;
    }
  }
  // unset: stock, nothing handed on
  pertx_clear();
  run(mode, false, RA, n, tags);
  if (!pertx_files().empty()) {
    failures++;
    std::cout << "FAIL  " << name << ": handed on with SIZEUP_TR_PERTX unset" << std::endl;
  }
}

// a talker the voice channel names every 2880 samples (360 ms: P25 Phase 1's LDU1), from `from` up to `to`
static void every(std::vector<Tag> &tags, long src, long from, long to) {
  for (long at = from; at < to; at += 2880) {
    tags.push_back({at, "src_id", src});
  }
}

// -- the live tap (#1036) ----------------------------------------------------------------------------------------------
// SIZEUP_TR_LIVE=<run dir> (temp_dir): what is wanted is <run dir>/live_want.json (written tmp + rename, as the station
// does, then looked at at once: sizeup_live_poll), the datagrams go to <run dir>/live.sock, where the spy is bound.
static std::string live_dump; // SIZEUP_TR_LIVE_DUMP: every datagram the spy got, for the Python decoder (u32 LE length + bytes)

static void want_raw(const std::string &body) {
  std::string path = temp_dir + "/live_want.json", tmp = path + ".tmp";
  std::FILE *f = std::fopen(tmp.c_str(), "w");
  std::fputs(body.c_str(), f);
  std::fclose(f);
  std::rename(tmp.c_str(), path.c_str());
  gr::blocks::transmission_sink::sizeup_live_poll();
}

static double now_s() {
  return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
}

// {"until": now + ahead, "tgs": {sys: [tg]}}
static void want(const char *sys, long tg, double ahead = 60) {
  std::ostringstream o;
  o << std::fixed << std::setprecision(3) << "{\"until\": " << now_s() + ahead << ", \"tgs\": {\"" << sys << "\": [" << tg << "]}}";
  want_raw(o.str());
}

// the file only, as the station writes it: nothing calls sizeup_live_poll, the watcher thread must see it
static void want_file(const char *sys, long tg, double ahead) {
  std::ostringstream o;
  o << std::fixed << std::setprecision(3) << "{\"until\": " << now_s() + ahead << ", \"tgs\": {\"" << sys << "\": [" << tg << "]}}";
  std::string path = temp_dir + "/live_want.json", tmp = path + ".tmp";
  std::FILE *f = std::fopen(tmp.c_str(), "w");
  std::fputs(o.str().c_str(), f);
  std::fclose(f);
  std::rename(tmp.c_str(), path.c_str());
}

static void nap(double s) {
  std::this_thread::sleep_for(std::chrono::milliseconds((long)(s * 1000)));
}

static void unwant() {
  std::remove((temp_dir + "/live_want.json").c_str());
  gr::blocks::transmission_sink::sizeup_live_poll();
}

struct Spy {
  int fd = -1;
  std::vector<std::string> got;
  void bind_at(bool big_buffer = true) {
    std::string path = temp_dir + "/live.sock";
    ::unlink(path.c_str());
    fd = ::socket(AF_UNIX, SOCK_DGRAM, 0);
    sockaddr_un a;
    std::memset(&a, 0, sizeof a);
    a.sun_family = AF_UNIX;
    std::strncpy(a.sun_path, path.c_str(), sizeof a.sun_path - 1);
    int big = 1 << 20;
    if (big_buffer) {
      ::setsockopt(fd, SOL_SOCKET, SO_RCVBUF, &big, sizeof big);
    }
    if (::bind(fd, (sockaddr *)&a, sizeof a) != 0) {
      std::perror("spy bind");
      std::exit(2);
    }
  }
  void drain() {
    char buf[65536];
    ssize_t n;
    while (fd >= 0 && (n = ::recv(fd, buf, sizeof buf, MSG_DONTWAIT)) >= 0) {
      got.emplace_back(buf, (size_t)n);
    }
  }
  void close_it() {
    drain();
    if (fd >= 0) {
      ::close(fd);
    }
    fd = -1;
    ::unlink((temp_dir + "/live.sock").c_str());
    if (!live_dump.empty()) {
      std::FILE *f = std::fopen(live_dump.c_str(), "ab");
      for (const std::string &d : got) {
        unsigned char n[4] = {(unsigned char)d.size(), (unsigned char)(d.size() >> 8), (unsigned char)(d.size() >> 16), 0};
        std::fwrite(n, 1, 4, f);
        std::fwrite(d.data(), 1, d.size(), f);
      }
      std::fclose(f);
    }
  }
};

static unsigned le16(const std::string &b, size_t at) {
  return (unsigned char)b[at] | ((unsigned char)b[at + 1] << 8);
}

struct Stream {
  unsigned long long id = 0;
  unsigned tg = 0, k = 0, offset = 0, rate = 0, next = 0, total = 0;
  long long start_ms = 0;
  int slot = 0, emergency = 0, reason = -1;
  std::string sys, stem, pcm;
  bool contiguous = true;
};

// the datagrams, as deploy/trunk-recorder/README.md "Live tap" says: streams in the order they started; why, if any
// doesn't parse or doesn't follow its stream
static std::vector<Stream> streams_of(const std::vector<std::string> &dgs, std::string &why) {
  std::vector<Stream> out;
  std::map<unsigned long long, size_t> at;
  for (const std::string &d : dgs) {
    if (d.size() < 16 || d.compare(0, 4, "SZLV") != 0 || d[4] != 1 || d.size() > 4096) {
      why = "a datagram that isn't ours (or over 4096 bytes)";
      return out;
    }
    unsigned long long id = (unsigned long long)le32(d, 8) | ((unsigned long long)le32(d, 12) << 32);
    int type = d[5];
    if (type == 1 && d.size() >= 44 && d.size() == 44u + (unsigned char)d[42] + (unsigned char)d[43]) {
      Stream s;
      s.id = id;
      s.tg = le32(d, 16);
      s.k = le32(d, 20);
      s.offset = s.next = le32(d, 24);
      s.start_ms = (long long)le32(d, 28) | ((long long)le32(d, 32) << 32);
      s.rate = le32(d, 36);
      s.slot = (signed char)d[40];
      s.emergency = d[41];
      s.sys = d.substr(44, (unsigned char)d[42]);
      s.stem = d.substr(44 + (unsigned char)d[42], (unsigned char)d[43]);
      at[id] = out.size();
      out.push_back(s);
    } else if (type == 2 && d.size() >= 24 && at.count(id) && d.size() == 24 + 2 * le16(d, 20)) {
      Stream &s = out[at[id]];
      s.contiguous = s.contiguous && le32(d, 16) == s.next && s.reason == -1;
      s.next = le32(d, 16) + le16(d, 20);
      s.pcm += d.substr(24);
    } else if (type == 3 && d.size() == 24 && at.count(id)) {
      Stream &s = out[at[id]];
      s.total = le32(d, 16);
      s.reason = d[20];
    } else {
      why = "a datagram that doesn't parse, or not of a stream that started (type " + std::to_string(type) + ")";
      return out;
    }
  }
  return out;
}

static void live_result(const char *name, bool ok, const std::string &why, const Got &got, const std::vector<Stream> &ss) {
  std::cout << (ok ? "ok    " : "FAIL  ") << name << ":";
  for (const Stream &s : ss) {
    std::cout << " [k" << s.k << " " << s.offset << ".." << s.next << " end " << s.reason << " " << s.total << "]";
  }
  std::cout << std::endl;
  if (!ok) {
    failures++;
    std::cout << "  " << why << std::endl;
    for (const Transmission &t : got.txs) {
      std::cout << "  tx [" << t.source << " " << t.sample_count << "]" << std::endl;
    }
  }
}

static void counts(std::uint64_t c[3]) {
  gr::blocks::transmission_sink::sizeup_live_counts(&c[0], &c[1], &c[2]);
}

// The WAVs are the same bytes with the tap off (SIZEUP_TR_LIVE unset), on with nothing wanted, and on and streaming.
static void live_same_wav(const char *name, const char *mode, const std::vector<Tag> &tags, int n) {
  std::string dir = temp_dir;
  unsetenv("SIZEUP_TR_LIVE");
  Got off = run(mode, false, RA, n, tags);
  std::vector<std::string> wav_off;
  for (const Transmission &t : off.txs) {
    wav_off.push_back(slurp(t.filename));
  }
  setenv("SIZEUP_TR_LIVE", dir.c_str(), 1);
  unwant();
  Spy idle;
  idle.bind_at();
  Got quiet = run(mode, false, RA, n, tags, [&](long, StubCall &) { idle.drain(); });
  idle.close_it();
  want("test", 9211);
  Spy spy;
  spy.bind_at();
  Got on = run(mode, false, RA, n, tags, [&](long, StubCall &) { spy.drain(); });
  spy.close_it();
  unwant();
  bool ok = !off.txs.empty() && idle.got.empty() && !spy.got.empty();
  for (const Got *g : {&quiet, &on}) {
    ok = ok && g->txs.size() == off.txs.size();
    for (size_t i = 0; ok && i < off.txs.size(); i++) {
      ok = g->txs[i].source == off.txs[i].source && g->txs[i].sample_count == off.txs[i].sample_count &&
           slurp(g->txs[i].filename) == wav_off[i];
    }
  }
  std::cout << (ok ? "ok    " : "FAIL  ") << name << ": " << off.txs.size() << " transmission(s), byte for byte; "
            << spy.got.size() << " datagram(s) when wanted, " << idle.got.size() << " when not" << std::endl;
  if (!ok) {
    failures++;
  }
}

// Wanted from the start, SIZEUP_TR_PERTX=1 too: a stream per transmission, its start naming the part sizeup_emit hands
// on (<stem>-t<k>), its audio from offset 0 with no gap and the WAV's own samples, its end normal with all of them.
static void live_parts(const char *name, const char *mode, const std::vector<Tag> &tags, int n) {
  pertx_clear();
  setenv("SIZEUP_TR_PERTX", "1", 1);
  want("test", 9211);
  std::uint64_t c0[3], c1[3];
  counts(c0);
  Spy spy;
  spy.bind_at();
  Got got = run(mode, false, RA, n, tags, [&](long, StubCall &) { spy.drain(); });
  spy.close_it();
  counts(c1);
  unsetenv("SIZEUP_TR_PERTX");
  unwant();
  std::string why;
  std::vector<Stream> ss = streams_of(spy.got, why);
  std::vector<std::string> files = pertx_files();
  bool ok = why.empty() && !got.txs.empty() && ss.size() == got.txs.size() && c1[1] == c0[1] &&
            c1[0] - c0[0] == spy.got.size() && c1[2] - c0[2] == ss.size();
  if (ok && !(c1[1] == c0[1])) {
    why = "dropped";
  }
  for (size_t k = 0; ok && k < ss.size(); k++) {
    const Stream &s = ss[k];
    const Transmission &t = got.txs[k];
    std::string part = temp_dir + "/sizeup-tx/" + s.stem + "-t" + std::to_string(s.k) + ".json";
    std::string wav = slurp(t.filename);
    ok = s.k == k && s.sys == "test" && s.tg == 9211 && s.rate == 8000 && s.slot == 0 && s.emergency == 0 &&
         s.start_ms == t.start_time_ms && s.offset == 0 && s.contiguous && s.next == (unsigned)t.sample_count &&
         s.reason == 0 && s.total == (unsigned)t.sample_count &&
         std::find(files.begin(), files.end(), part) != files.end() && wav.size() > 44 && s.pcm == wav.substr(44);
    if (!ok) {
      why = "stream " + std::to_string(k) + " (" + s.stem + "-t" + std::to_string(s.k) + ")";
    }
  }
  live_result(name, ok, why, got, ss);
  pertx_clear();
}

int live_main() {
  std::vector<Tag> t;
  setenv("SIZEUP_TR_LIVE", temp_dir.c_str(), 1);
  gr::blocks::transmission_sink::make(1, 8000, 16); // the tap starts with the first sink made with it set
  unwant();

  // nothing wanted, an until that has passed, a file that doesn't parse, another system or talkgroup: no datagram
  t.clear(); every(t, RA, 0, 10000); t.push_back({10020, "terminate", 1}); every(t, RB, 10200, 16000);
  const char *nothing[] = {"no file", "expired", "doesn't parse", "another talkgroup", "another system", "empty"};
  for (const char *what : nothing) {
    std::string w(what);
    if (w == "no file") {
      unwant();
    } else if (w == "expired") {
      want("test", 9211, -5);
    } else if (w == "doesn't parse") {
      want_raw("{\"until\": 9999999999, \"tgs\": {\"test\": [9211");
    } else if (w == "another talkgroup") {
      want("test", 9212);
    } else if (w == "another system") {
      want("other", 9211);
    } else {
      want_raw("{\"until\": 9999999999, \"tgs\": {}}");
    }
    std::uint64_t c0[3], c1[3];
    counts(c0);
    Spy spy;
    spy.bind_at();
    Got got = run("log", false, RA, 16000, t, [&](long, StubCall &) { spy.drain(); });
    spy.close_it();
    counts(c1);
    bool ok = got.txs.size() == 2 && spy.got.empty() && c1[0] == c0[0] && c1[1] == c0[1] && c1[2] == c0[2];
    std::cout << (ok ? "ok    " : "FAIL  ") << "live: nothing wanted (" << what << "): " << spy.got.size() << " datagram(s)" << std::endl;
    failures += ok ? 0 : 1;
  }
  unwant();

  // the WAVs, live on or off: stock, split log, split on with a hold (a cut, and a flip back), a group mismatch
  t.clear(); every(t, RA, 0, 10000); t.push_back({10020, "terminate", 1}); t.push_back({10050, "src_id", RB});
  every(t, RB, 12930, 16000); t.push_back({14100, "terminate", 1}); every(t, RA, 14400, 20000);
  live_same_wav("live = off: stock", "off", t, 20000);
  t.clear(); every(t, RA, 0, 10000); every(t, RB, 10050, 20000);
  live_same_wav("live = off: split log", "log", t, 20000);
  t.clear(); every(t, RA, 0, 10000); t.push_back({10050, "src_id", RB});
  live_same_wav("live = off: split on, a hold and a cut", "on", t, 20000);
  t.clear(); every(t, RA, 0, 10000); t.push_back({10050, "src_id", RA2}); t.push_back({10500, "src_id", RA});
  t.push_back({13000, "src_id", RA2}); t.push_back({15000, "src_id", RA});
  live_same_wav("live = off: split on, a hold kept", "on", t, 20000);
  t.clear(); every(t, RA, 0, 10000); every(t, RB, 10050, 20000); every(t, RC, 20100, 30000);
  live_same_wav("live = off: split on, two cuts", "on", t, 30000);
  t.clear(); every(t, RA, 0, 9000); t.push_back({4000, "grp_id", 9211}); t.push_back({9050, "grp_id", 4321});
  t.push_back({12000, "terminate", 1}); every(t, RB, 12200, 16000);
  live_same_wav("live = off: group mismatch (on)", "on", t, 16000);
  live_same_wav("live = off: group mismatch (stock)", "off", t, 16000);

  // wanted: start / audio / end per transmission, the part names #986 hands on
  t.clear(); every(t, RA, 0, 10000); t.push_back({10020, "terminate", 1}); t.push_back({10050, "src_id", RB});
  every(t, RB, 12930, 16000); t.push_back({14100, "terminate", 1}); every(t, RA, 14400, 20000);
  live_parts("live: terminators (log)", "log", t, 20000);
  t.clear(); every(t, RA, 0, 10000); every(t, RB, 10050, 20000); every(t, RC, 20100, 30000);
  live_parts("live: two cuts (on)", "on", t, 30000);
  t.clear(); every(t, RA, 0, 9000); t.push_back({4000, "grp_id", 9211}); t.push_back({9050, "grp_id", 4321});
  t.push_back({12000, "terminate", 1}); every(t, RB, 12200, 16000);
  live_parts("live: group mismatch (on)", "on", t, 16000);
  t.clear(); every(t, RA, 0, 20000);
  live_parts("live: one transmission (off)", "off", t, 20000);
  t.clear(); every(t, RA, 0, 10000); t.push_back({10050, "src_id", RA2}); t.push_back({10500, "src_id", RA});
  t.push_back({13000, "src_id", RA2}); t.push_back({15000, "src_id", RA});
  live_parts("live: a hold kept while streaming (on)", "on", t, 20000);

  // a block bigger than one datagram holds (2000 samples): sent in pieces, each at most 4096 bytes
  {
    want("test", 9211);
    Spy spy;
    spy.bind_at();
    W = 4000;
    t.clear(); every(t, RA, 0, 20000);
    Got got = run("off", false, RA, 20000, t, [&](long, StubCall &) { spy.drain(); });
    W = 200;
    spy.close_it();
    unwant();
    std::string why;
    std::vector<Stream> ss = streams_of(spy.got, why);
    std::string wav = got.txs.empty() ? "" : slurp(got.txs[0].filename);
    size_t audio = 0, biggest = 0;
    for (const std::string &d : spy.got) {
      audio += d[5] == 2;
      biggest = std::max(biggest, d.size());
    }
    bool ok = why.empty() && got.txs.size() == 1 && ss.size() == 1 && ss[0].contiguous && ss[0].next == 20000 &&
              ss[0].reason == 0 && ss[0].pcm == wav.substr(44) && audio == 10 && biggest == 24 + 2 * 2000;
    live_result("live: 4000-sample blocks, 2000 a datagram", ok, why, got, ss);
  }

  // wanted mid-transmission: a stream from there (offset > 0); no longer wanted: ended (ignored); wanted again: another
  {
    unwant();
    Spy spy;
    spy.bind_at();
    t.clear(); every(t, RA, 0, 20000);
    Got got = run("off", false, RA, 20000, t, [&](long at, StubCall &) {
      spy.drain();
      if (at == 6000) {
        want("test", 9211);
      } else if (at == 12000) {
        unwant();
      } else if (at == 16000) {
        want("test", 9211);
      }
    });
    spy.close_it();
    unwant();
    std::string why;
    std::vector<Stream> ss = streams_of(spy.got, why);
    std::string wav = got.txs.empty() ? "" : slurp(got.txs[0].filename);
    bool ok = why.empty() && got.txs.size() == 1 && got.txs[0].sample_count == 20000 && ss.size() == 2 &&
              ss[0].k == 0 && ss[0].offset == 6000 && ss[0].next == 12000 && ss[0].reason == 2 && ss[0].total == 12000 &&
              ss[0].contiguous && ss[0].pcm == wav.substr(44 + 2 * 6000, 2 * 6000) &&
              ss[1].k == 0 && ss[1].offset == 16000 && ss[1].next == 20000 && ss[1].reason == 0 && ss[1].total == 20000 &&
              ss[1].contiguous && ss[1].pcm == wav.substr(44 + 2 * 16000) && ss[0].stem == ss[1].stem && ss[1].id == ss[0].id + 1 &&
              (ss[0].id >> 32) == (ss[1].id >> 32);
    live_result("live: wanted mid-transmission, then not, then again", ok, why, got, ss);
  }

  // a call that turns encrypted mid-way: end (encrypted) at once, nothing more of it; the WAV as ever
  {
    want("test", 9211);
    Spy spy;
    spy.bind_at();
    t.clear(); every(t, RA, 0, 20000);
    Got got = run("off", false, RA, 20000, t, [&](long at, StubCall &call) {
      spy.drain();
      if (at == 8000) {
        call.encrypted = true;
      }
    });
    spy.close_it();
    std::string why;
    std::vector<Stream> ss = streams_of(spy.got, why);
    std::string wav = got.txs.empty() ? "" : slurp(got.txs[0].filename);
    bool ok = why.empty() && got.txs.size() == 1 && got.txs[0].sample_count == 20000 && ss.size() == 1 &&
              ss[0].offset == 0 && ss[0].next == 8000 && ss[0].reason == 1 && ss[0].total == 8000 && ss[0].contiguous &&
              ss[0].pcm == wav.substr(44, 2 * 8000) && spy.got.back().size() == 24 && spy.got.back()[5] == 3;
    live_result("live: encrypted mid-way", ok, why, got, ss);
    // encrypted from the start: nothing at all
    Spy none;
    none.bind_at();
    Got enc = run("off", false, RA, 20000, t, [&](long, StubCall &call) {
      call.encrypted = true;
      none.drain();
    });
    none.close_it();
    unwant();
    ok = none.got.empty() && enc.txs.size() == 1 && enc.txs[0].sample_count == 20000;
    std::cout << (ok ? "ok    " : "FAIL  ") << "live: encrypted from the start: " << none.got.size() << " datagram(s)" << std::endl;
    failures += ok ? 0 : 1;
  }

  // the watcher thread alone (no sizeup_live_poll from here): a file written is streamed within its 200 ms; removed,
  // the stream ends (ignored); written again with an until that then passes, it lapses (ignored) and nothing follows
  {
    unwant();
    Spy spy;
    spy.bind_at();
    t.clear(); every(t, RA, 0, 20000);
    double until = 0;
    Got got = run("off", false, RA, 20000, t, [&](long at, StubCall &) {
      spy.drain();
      if (at == 4000) {
        want_file("test", 9211, 60);
        nap(0.5);
      } else if (at == 8000) {
        std::remove((temp_dir + "/live_want.json").c_str());
        nap(0.5);
      } else if (at == 12000) {
        until = now_s() + 2.0; // (#1036 review: 0.8 s was tight on a slow runner: 1.5 s left after the nap)
        want_file("test", 9211, 2.0);
        nap(0.5);
      } else if (at == 16000) {
        nap(std::max(0.0, until - now_s()) + 0.5);
      }
    });
    spy.close_it();
    std::string why;
    std::vector<Stream> ss = streams_of(spy.got, why);
    std::string wav = got.txs.empty() ? "" : slurp(got.txs[0].filename);
    bool ok = why.empty() && got.txs.size() == 1 && ss.size() == 2 && ss[0].offset == 4000 && ss[0].next == 8000 &&
              ss[0].reason == 2 && ss[0].total == 8000 && ss[0].contiguous &&
              ss[0].pcm == wav.substr(44 + 2 * 4000, 2 * 4000) && ss[1].offset == 12000 && ss[1].next == 16000 &&
              ss[1].reason == 2 && ss[1].total == 16000 && ss[1].contiguous &&
              ss[1].pcm == wav.substr(44 + 2 * 12000, 2 * 4000) && spy.got.back().size() == 24 && spy.got.back()[5] == 3;
    live_result("live: the watcher thread: written, removed, lapsed", ok, why, got, ss);
    unwant();
  }

  // the sink's own until guard, alone: the watcher thread is held inside its read of live_want.json (a FIFO renamed into
  // its place: it sees the file changed, opens it and waits there for a writer, holding its lock), so it can't clear
  // the want; the sink lapses at the published until by itself, ignored at its first work() after it, nothing after
  {
    unwant();
    Spy spy;
    spy.bind_at();
    t.clear(); every(t, RA, 0, 20000);
    double until = 0;
    std::string path = temp_dir + "/live_want.json", fifo = temp_dir + "/live_want.fifo";
    bool held = false;
    Got got = run("off", false, RA, 20000, t, [&](long at, StubCall &) {
      spy.drain();
      if (at == 4000) {
        until = now_s() + 2.0;
        want("test", 9211, 2.0); // published at once (sizeup_live_poll)
        ::unlink(fifo.c_str());
        held = ::mkfifo(fifo.c_str(), 0600) == 0 && ::rename(fifo.c_str(), path.c_str()) == 0;
        nap(0.5); // the watcher's next look (200 ms) opens the FIFO and waits
      } else if (at == 8000) {
        nap(std::max(0.0, until - now_s()) + 0.3); // past until, the watcher still held
      }
    });
    spy.close_it();
    if (held) { // let the watcher go: a writer comes and goes, it reads nothing (nothing wanted), then the file goes
      int w = ::open(path.c_str(), O_WRONLY);
      if (w >= 0) {
        ::close(w);
      }
      nap(0.3);
    }
    ::unlink(path.c_str());
    unwant();
    std::string why;
    std::vector<Stream> ss = streams_of(spy.got, why);
    std::string wav = got.txs.empty() ? "" : slurp(got.txs[0].filename);
    bool ok = held && why.empty() && got.txs.size() == 1 && ss.size() == 1 && ss[0].offset == 4000 &&
              ss[0].next == 8000 && ss[0].reason == 2 && ss[0].total == 8000 && ss[0].contiguous &&
              ss[0].pcm == wav.substr(44 + 2 * 4000, 2 * 4000) && spy.got.back().size() == 24 && spy.got.back()[5] == 3;
    live_result("live: the sink's until guard alone (the watcher held)", ok, why, got, ss);
  }

  // encrypted while a block is written (seen at its flush, not at the work()'s start): that block is never sent
  {
    want("test", 9211);
    Spy spy;
    spy.bind_at();
    t.clear(); every(t, RA, 0, 20000);
    // get_encrypted() is called twice a work() here (its start, its flush): the 82nd is the flush of the block at 8000
    Got got = run("off", false, RA, 20000, t, [&](long at, StubCall &call) {
      spy.drain();
      if (at == 0) {
        call.encrypt_at_call = 82;
      }
    });
    spy.close_it();
    unwant();
    std::string why;
    std::vector<Stream> ss = streams_of(spy.got, why);
    std::string wav = got.txs.empty() ? "" : slurp(got.txs[0].filename);
    bool ok = why.empty() && got.txs.size() == 1 && got.txs[0].sample_count == 20000 && ss.size() == 1 &&
              ss[0].offset == 0 && ss[0].next == 8000 && ss[0].reason == 1 && ss[0].total == 8200 && ss[0].contiguous &&
              ss[0].pcm == wav.substr(44, 2 * 8000) && spy.got.back()[5] == 3;
    live_result("live: encrypted at a flush", ok, why, got, ss);
  }

  // a new call on the sink while a stream is open (the old one never stopped): end (dropped)
  {
    want("test", 9211);
    Spy spy;
    spy.bind_at();
    t.clear(); every(t, RA, 0, 20000);
    StubCall next(false, RA);
    Got got = run("off", false, RA, 20000, t, [&](long, StubCall &) { spy.drain(); }, &next);
    spy.close_it();
    unwant();
    std::string why;
    std::vector<Stream> ss = streams_of(spy.got, why);
    bool ok = why.empty() && ss.size() == 1 && ss[0].offset == 0 && ss[0].next == 20000 && ss[0].reason == 3 &&
              ss[0].total == 20000 && ss[0].contiguous;
    live_result("live: a new call while streaming (dropped)", ok, why, got, ss);
  }

  // no receiver, a receiver that never reads: work() goes on as ever (never waits), the WAV the same, drops counted
  {
    t.clear(); every(t, RA, 0, 400000);
    unsetenv("SIZEUP_TR_LIVE");
    auto t0 = std::chrono::steady_clock::now();
    Got off = run("off", false, RA, 400000, t);
    double base_s = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    std::string wav_off = off.txs.empty() ? "" : slurp(off.txs[0].filename);
    setenv("SIZEUP_TR_LIVE", temp_dir.c_str(), 1);
    want("test", 9211);
    for (const char *what : {"no receiver", "a full socket"}) {
      Spy deaf;
      if (std::string(what) != "no receiver") {
        deaf.bind_at(false); // bound, never read: its queue fills
      }
      std::uint64_t c0[3], c1[3];
      counts(c0);
      t0 = std::chrono::steady_clock::now();
      Got got = run("off", false, RA, 400000, t);
      double took_s = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
      counts(c1);
      deaf.got.clear();
      if (deaf.fd >= 0) {
        ::close(deaf.fd);
        ::unlink((temp_dir + "/live.sock").c_str());
      }
      std::uint64_t sent = c1[0] - c0[0], dropped = c1[1] - c0[1];
      // 2000 audio datagrams (one per 200-sample work()), a start and an end
      bool ok = got.txs.size() == 1 && slurp(got.txs[0].filename) == wav_off && dropped > 0 && sent + dropped == 2002 &&
                (std::string(what) != "no receiver" || sent == 0) && took_s < 5 * base_s + 2.0;
      std::cout << (ok ? "ok    " : "FAIL  ") << "live: " << what << ": " << sent << " sent, " << dropped
                << " dropped, the WAV byte for byte, " << std::fixed << std::setprecision(3) << took_s << " s (off: "
                << base_s << " s)" << std::endl;
      failures += ok ? 0 : 1;
    }
    unwant();
  }
  unsetenv("SIZEUP_TR_LIVE");
  return 0;
}

int main() {
  char tmpl[] = "/tmp/tr-split-test-XXXXXX";
  temp_dir = mkdtemp(tmpl);
  boost::shared_ptr<boost::log::sinks::text_ostream_backend> backend = boost::make_shared<boost::log::sinks::text_ostream_backend>();
  backend->add_stream(boost::shared_ptr<std::ostream>(&logged, boost::null_deleter()));
  boost::log::core::get()->add_sink(boost::make_shared<boost::log::sinks::synchronous_sink<boost::log::sinks::text_ostream_backend>>(backend));

  std::vector<Tag> t;

  // A talks, B keys up mid-window with no terminator between: cut where B's ID came in
  t.clear(); every(t, RA, 0, 10000); every(t, RB, 10050, 20000);
  expect("split mid-window", run("on", false, RA, 20000, t), {{RA, 10050}, {RB, 9950}}, "Unit ID changed on Voice Channel, ext: 9900202");
  // the same input, stock and log: one transmission credited to the later radio; log says where it would cut
  expect("off: stock", run("off", false, RA, 20000, t), {{RB, 20000}}, nullptr, "would split");
  expect("log: stock, logged", run("log", false, RA, 20000, t), {{RB, 20000}}, "would split: prev 9900101 -> new 9900202, 10050 samples into transmission");

  // A, then B, then C back to back with no terminator (MRRS split on, #647): three transmissions, each cut where the
  // next talker's ID came in, each credited to its own radio; the second cut names B as the one before C
  t.clear(); every(t, RA, 0, 10000); every(t, RB, 10050, 20000); every(t, RC, 20100, 30000);
  expect("three talkers back to back", run("on", false, RA, 30000, t), {{RA, 10050}, {RB, 10050}, {RC, 9900}},
         "Unit ID changed on Voice Channel, ext: 9900404\tprevious: 9900202");
  expect("three talkers back to back, the first cut", run("on", false, RA, 30000, t),
         {{RA, 10050}, {RB, 10050}, {RC, 9900}}, "Unit ID changed on Voice Channel, ext: 9900202\tprevious: 9900101");
  // log: stock (one transmission, the last radio's), the two cuts it would have made logged
  expect("three talkers, log", run("log", false, RA, 30000, t), {{RC, 30000}}, "would split: prev 9900202 -> new 9900404");

  // B's ID and a terminator in one window, B first: A to B's ID, B to the window's end (B heard once, then the end)
  t.clear(); every(t, RA, 0, 10000); t.push_back({10050, "src_id", RB}); t.push_back({10120, "terminate", 1});
  expect("new ID then terminate, one window", run("on", false, RA, 10200, t), {{RA, 10050}, {RB, 150}});
  // the terminator first: A's last chunk runs to B's ID, then B is a transmission of its own
  t.clear(); every(t, RA, 0, 10000); t.push_back({10020, "terminate", 1}); t.push_back({10050, "src_id", RB});
  expect("terminate then new ID, one window", run("on", false, RA, 12000, t), {{RA, 10050}, {RB, 1950}});
  // a terminator at a window's start, the next talker in the next window
  t.clear(); every(t, RA, 0, 10000); t.push_back({10000, "terminate", 1}); every(t, RB, 10200, 14000);
  expect("terminate then new ID, next window", run("on", false, RA, 14000, t), {{RA, 10200}, {RB, 3800}});

  // a terminator and the next talker's ID at one offset: the earlier transmission ended there, the next goes on
  t.clear(); every(t, RA, 0, 10000); t.push_back({10050, "src_id", RB}); t.push_back({10050, "terminate", 1});
  every(t, RB, 12930, 20000);
  expect("terminate and new ID at one offset", run("on", false, RA, 20000, t), {{RA, 10050}, {RB, 9950}});
  // ... and its own ID with the terminator: the last chunk is still its own, to the window's end
  t.clear(); every(t, RA, 0, 10000); t.push_back({10050, "src_id", RA}); t.push_back({10050, "terminate", 1});
  expect("terminate with its own ID", run("on", false, RA, 10200, t), {{RA, 10200}});

  // the same radio all along: one transmission
  t.clear(); every(t, RA, 0, 20000);
  expect("same ID again", run("on", false, RA, 20000, t), {{RA, 20000}});
  // the grant named one radio, the voice channel another: replaced (stock), never cut
  t.clear(); every(t, RV, 400, 12000);
  expect("grant-only ID replaced", run("on", false, RG, 12000, t), {{RV, 12000}}, nullptr, "Unit ID changed");
  // a new ID heard once, then nothing for a second: the new talker from where it came in
  t.clear(); every(t, RA, 0, 10000); t.push_back({10050, "src_id", RB});
  expect("new ID held, then settled", run("on", false, RA, 20000, t), {{RA, 10050}, {RB, 9950}});
  // a roaming radio's two IDs: a flip back to the first is the same talker, never a cut
  t.clear(); every(t, RA, 0, 10000); t.push_back({10050, "src_id", RA2}); t.push_back({10500, "src_id", RA});
  t.push_back({13000, "src_id", RA2}); t.push_back({15000, "src_id", RA});
  expect("ID flip back", run("on", false, RA, 20000, t), {{RA, 20000}}, "ID flip 9900111 ~ 9900101", "Unit ID changed");
  // a second ID early in the turn (within a second): the same key-up
  t.clear(); t.push_back({0, "src_id", RA}); t.push_back({2000, "src_id", RA2}); t.push_back({4880, "src_id", RA2});
  t.push_back({7000, "src_id", RA});
  expect("early second ID", run("on", false, RA, 12000, t), {{RA, 12000}}, "ID alias", "Unit ID changed");

  // another talkgroup's voice: A ends there, the rest is dropped until a terminator, then B
  t.clear(); every(t, RA, 0, 9000); t.push_back({4000, "grp_id", 9211}); t.push_back({9050, "grp_id", 4321});
  t.push_back({12000, "terminate", 1}); every(t, RB, 12200, 16000);
  expect("group mismatch", run("on", false, RA, 16000, t), {{RA, 9050}, {RB, 3800}});
  // a conventional channel keeps its own (stock) handling
  t.clear(); every(t, RA, 0, 10000); every(t, RB, 10050, 20000);
  expect("conventional: stock", run("on", true, RA, 20000, t), {{RB, 20000}}, nullptr, "Unit ID changed");

  // log is stock, byte for byte: a cut, terminators, a group mismatch
  t.clear(); every(t, RA, 0, 10000); every(t, RB, 10050, 20000);
  same_as_stock("log = off: new talker", t, 20000);
  t.clear(); every(t, RA, 0, 10000); t.push_back({10020, "terminate", 1}); t.push_back({10050, "src_id", RB});
  every(t, RB, 12930, 16000); t.push_back({14100, "terminate", 1}); every(t, RA, 14400, 20000);
  same_as_stock("log = off: terminators", t, 20000);
  t.clear(); every(t, RA, 0, 9000); t.push_back({4000, "grp_id", 9211}); t.push_back({9050, "grp_id", 4321});
  t.push_back({12000, "terminate", 1}); every(t, RB, 12200, 16000);
  same_as_stock("log = off: group mismatch", t, 16000);

  // per-transmission hand-off (#986): terminators (log, as the county runs), the patch's cut (on, as MRRS)
  t.clear(); every(t, RA, 0, 10000); t.push_back({10020, "terminate", 1}); t.push_back({10050, "src_id", RB});
  every(t, RB, 12930, 16000); t.push_back({14100, "terminate", 1}); every(t, RA, 14400, 20000);
  pertx_case("per-tx: terminators (log)", "log", t, 20000);
  t.clear(); every(t, RA, 0, 10000); every(t, RB, 10050, 20000);
  pertx_case("per-tx: a cut (on)", "on", t, 20000);
  pertx_case("per-tx: no cut (off)", "off", t, 20000);

  // the live tap (#1036)
  const char *dump = std::getenv("SIZEUP_TR_LIVE_DUMP");
  live_dump = dump ? dump : "";
  if (!live_dump.empty()) {
    std::fclose(std::fopen(live_dump.c_str(), "wb")); // this run's datagrams only
  }
  live_main();

  std::cout << (failures ? "FAILED" : "all ok") << " (" << failures << " failed)" << std::endl;
  return failures ? 1 : 0;
}
