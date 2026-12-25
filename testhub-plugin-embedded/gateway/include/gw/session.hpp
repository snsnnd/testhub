#pragma once

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

#include "gw/binary_codec.hpp"
#include "gw/framer.hpp"
#include "gw/transport.hpp"

namespace gw {

struct EventItem {
    uint64_t event_seq = 0;
    uint64_t gw_ts_ms = 0;
    uint16_t cmd = 0;
    std::string payload;  // Decoded JSON for upper IPC layer
};

struct RpcResult {
    bool ok = false;
    bool timed_out = false;
    uint16_t seq = 0;
    uint16_t cmd = 0;
    double rtt_ms = 0.0;
    std::vector<uint8_t> payload;  // Raw TH v2 binary response payload
    std::string error;
};

struct SessionStats {
    bool connected = false;
    uint64_t reconnects = 0;
    uint64_t rx_frames = 0;
    uint64_t tx_frames = 0;
    uint64_t crc_errors = 0;
    uint64_t resync_bytes = 0;
    uint64_t dropped_events = 0;
    uint64_t queued_events = 0;
    size_t inflight = 0;
    double last_rtt_ms = 0.0;
    std::string endpoint;
    std::string last_error;
};

struct SessionConfig {
    std::string session_id;
    bool auto_reconnect = true;
    int reconnect_interval_ms = 500;
    size_t event_ring_cap = 256;
};

/*
 * Layer 3: Persistent Binary Session & Multiplexer
 * - Keeps underlying transport alive across multiple callers / Flow runs
 * - Correlates RPC responses by `seq`
 * - Diverts unsolicited `EVT` frames into a bounded RingBuffer (decoded to JSON)
 * - Caches device binary Schema (id <-> name / type / scale)
 */
class DeviceSession {
public:
    using TransportFactory = std::function<std::unique_ptr<ITransport>()>;

    DeviceSession(SessionConfig cfg, TransportFactory factory);
    ~DeviceSession();

    DeviceSession(const DeviceSession&) = delete;
    DeviceSession& operator=(const DeviceSession&) = delete;

    bool start(std::string& err, int wait_connect_ms = 2500);
    void stop();

    RpcResult request(uint16_t cmd, const std::vector<uint8_t>& payload = {}, int timeout_ms = 3000);
    bool ensure_schema(bin::DeviceSchema& out, int timeout_ms = 3000, bool force_refresh = false);
    std::vector<EventItem> drain_events(size_t max_count = 100);
    SessionStats stats() const;
    const std::string& id() const { return cfg_.session_id; }

private:
    struct PendingCall {
        std::mutex mu;
        std::condition_variable cv;
        bool done = false;
        bool failed = false;
        uint16_t cmd = 0;
        std::vector<uint8_t> payload;
        std::string error;
    };

    void io_loop();
    void dispatch_frame(const DecodedFrame& frame);
    void fail_all_pending(const std::string& reason);
    uint16_t next_seq();

    SessionConfig cfg_;
    TransportFactory factory_;
    std::unique_ptr<ITransport> transport_;

    std::atomic<bool> stop_{false};
    std::atomic<bool> connected_{false};
    std::thread rx_thread_;

    std::mutex tx_mu_;
    FrameCodec codec_;
    std::atomic<uint16_t> seq_{1};

    mutable std::mutex state_mu_;
    std::string endpoint_;
    std::string last_error_;
    uint64_t reconnects_ = 0;
    double last_rtt_ms_ = 0.0;
    FramerStats cached_framer_{};

    std::mutex schema_mu_;
    bin::DeviceSchema schema_;

    mutable std::mutex pending_mu_;
    std::unordered_map<uint16_t, std::shared_ptr<PendingCall>> pending_;

    mutable std::mutex evt_mu_;
    std::deque<EventItem> events_;
    uint64_t evt_seq_ = 0;
    uint64_t dropped_events_ = 0;
};

}  // namespace gw
