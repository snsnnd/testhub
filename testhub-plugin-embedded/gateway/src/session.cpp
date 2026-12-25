#include "gw/session.hpp"

#include <chrono>

namespace gw {

namespace {
uint64_t steady_ms() {
    using namespace std::chrono;
    return static_cast<uint64_t>(duration_cast<milliseconds>(steady_clock::now().time_since_epoch()).count());
}
}  // namespace

DeviceSession::DeviceSession(SessionConfig cfg, TransportFactory factory)
    : cfg_(std::move(cfg)), factory_(std::move(factory)) {}

DeviceSession::~DeviceSession() {
    stop();
}

uint16_t DeviceSession::next_seq() {
    uint16_t s = seq_.fetch_add(1);
    if (s == 0) s = seq_.fetch_add(1);
    return s;
}

bool DeviceSession::start(std::string& err, int wait_connect_ms) {
    stop_.store(false);
    rx_thread_ = std::thread(&DeviceSession::io_loop, this);

    int waited = 0;
    while (waited < wait_connect_ms && !stop_.load()) {
        if (connected_.load()) return true;
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
        waited += 20;
    }
    if (connected_.load()) return true;
    {
        std::lock_guard<std::mutex> lk(state_mu_);
        err = last_error_.empty() ? "connect timeout" : last_error_;
    }
    if (!cfg_.auto_reconnect) stop();
    return false;
}

void DeviceSession::stop() {
    stop_.store(true);
    {
        std::lock_guard<std::mutex> lk(tx_mu_);
        if (transport_) transport_->close();
    }
    if (rx_thread_.joinable()) rx_thread_.join();
    connected_.store(false);
    fail_all_pending("session stopped");
}

void DeviceSession::fail_all_pending(const std::string& reason) {
    std::lock_guard<std::mutex> lk(pending_mu_);
    for (auto& kv : pending_) {
        auto& p = kv.second;
        std::lock_guard<std::mutex> plk(p->mu);
        if (!p->done) {
            p->done = true;
            p->failed = true;
            p->error = reason;
            p->cv.notify_all();
        }
    }
    pending_.clear();
}

void DeviceSession::dispatch_frame(const DecodedFrame& frame) {
    if (frame.type == EMB_TYPE_EVT) {
        std::lock_guard<std::mutex> lk(evt_mu_);
        if (events_.size() >= cfg_.event_ring_cap) {
            events_.pop_front();
            dropped_events_++;
        }
        EventItem item;
        item.event_seq = ++evt_seq_;
        item.gw_ts_ms = steady_ms();
        item.cmd = frame.cmd;
        item.payload = bin::decode_event_json(frame.cmd, frame.payload);
        events_.push_back(std::move(item));
        return;
    }

    if (frame.type == EMB_TYPE_RSP) {
        std::shared_ptr<PendingCall> call;
        {
            std::lock_guard<std::mutex> lk(pending_mu_);
            auto it = pending_.find(frame.seq);
            if (it != pending_.end()) {
                call = it->second;
                pending_.erase(it);
            }
        }
        if (call) {
            std::lock_guard<std::mutex> plk(call->mu);
            call->cmd = frame.cmd;
            call->payload = frame.payload;
            call->done = true;
            call->cv.notify_all();
        }
    }
}

void DeviceSession::io_loop() {
    uint8_t buf[1024];
    bool first_connect = true;

    while (!stop_.load()) {
        std::unique_ptr<ITransport> tr = factory_();
        if (!tr) {
            std::lock_guard<std::mutex> lk(state_mu_);
            last_error_ = "transport factory returned null";
            break;
        }
        {
            std::lock_guard<std::mutex> lk(state_mu_);
            endpoint_ = tr->endpoint_desc();
        }

        std::string err;
        if (!tr->open(err)) {
            {
                std::lock_guard<std::mutex> lk(state_mu_);
                last_error_ = err;
            }
            if (!cfg_.auto_reconnect || stop_.load()) break;
            std::this_thread::sleep_for(std::chrono::milliseconds(cfg_.reconnect_interval_ms));
            continue;
        }

        {
            std::lock_guard<std::mutex> lk(tx_mu_);
            transport_ = std::move(tr);
            codec_.reset();
        }
        {
            std::lock_guard<std::mutex> lk(schema_mu_);
            schema_.clear();
        }
        connected_.store(true);
        {
            std::lock_guard<std::mutex> lk(state_mu_);
            last_error_.clear();
            if (!first_connect) reconnects_++;
        }
        first_connect = false;

        while (!stop_.load()) {
            std::string rerr;
            ITransport* raw_tr = nullptr;
            {
                std::lock_guard<std::mutex> lk(tx_mu_);
                raw_tr = transport_.get();
            }
            if (!raw_tr || !raw_tr->is_open()) break;
            int n = raw_tr->recv_some(buf, sizeof(buf), 100, rerr);
            if (n < 0) {
                std::lock_guard<std::mutex> lk(state_mu_);
                last_error_ = rerr;
                break;
            }
            if (n == 0) continue;

            std::vector<DecodedFrame> frames;
            {
                std::lock_guard<std::mutex> lk(tx_mu_);
                frames = codec_.feed(buf, static_cast<size_t>(n));
                std::lock_guard<std::mutex> slk(state_mu_);
                cached_framer_ = codec_.stats();
            }
            for (const auto& f : frames) {
                dispatch_frame(f);
            }
        }

        connected_.store(false);
        {
            std::lock_guard<std::mutex> lk(tx_mu_);
            if (transport_) {
                transport_->close();
                transport_.reset();
            }
        }
        fail_all_pending("device disconnected");

        if (!cfg_.auto_reconnect || stop_.load()) break;
        std::this_thread::sleep_for(std::chrono::milliseconds(cfg_.reconnect_interval_ms));
    }
}

RpcResult DeviceSession::request(uint16_t cmd, const std::vector<uint8_t>& payload, int timeout_ms) {
    RpcResult res;
    res.cmd = cmd;
    if (!connected_.load()) {
        res.error = "device not connected";
        return res;
    }

    uint16_t seq = next_seq();
    res.seq = seq;
    auto wire = FrameCodec::encode(EMB_TYPE_REQ, seq, cmd, payload);
    if (wire.empty()) {
        res.error = "payload exceeds EMB_MAX_PAYLOAD";
        return res;
    }

    auto call = std::make_shared<PendingCall>();
    {
        std::lock_guard<std::mutex> lk(pending_mu_);
        pending_[seq] = call;
    }

    auto t0 = std::chrono::steady_clock::now();
    {
        std::lock_guard<std::mutex> lk(tx_mu_);
        std::string serr;
        if (!transport_ || !transport_->send_all(wire.data(), wire.size(), serr)) {
            std::lock_guard<std::mutex> plk(pending_mu_);
            pending_.erase(seq);
            res.error = serr.empty() ? "send failed" : serr;
            return res;
        }
        codec_.add_tx_frame();
        std::lock_guard<std::mutex> slk(state_mu_);
        cached_framer_ = codec_.stats();
    }

    std::unique_lock<std::mutex> plk(call->mu);
    int wait_ms = timeout_ms > 0 ? timeout_ms : 3000;
    if (!call->cv.wait_for(plk, std::chrono::milliseconds(wait_ms), [&]() { return call->done; })) {
        std::lock_guard<std::mutex> lk(pending_mu_);
        pending_.erase(seq);
        res.timed_out = true;
        res.rtt_ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
        res.error = "rpc timeout";
        return res;
    }

    res.rtt_ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
    {
        std::lock_guard<std::mutex> slk(state_mu_);
        last_rtt_ms_ = res.rtt_ms;
    }
    if (call->failed) {
        res.error = call->error;
        return res;
    }
    res.ok = true;
    res.cmd = call->cmd;
    res.payload = std::move(call->payload);
    return res;
}

bool DeviceSession::ensure_schema(bin::DeviceSchema& out, int timeout_ms, bool force_refresh) {
    std::lock_guard<std::mutex> lk(schema_mu_);
    if (schema_.loaded && !force_refresh) {
        out = schema_;
        return true;
    }

    bin::DeviceSchema fresh;
    // Fetch device identity first for model / fw_version / counts
    auto r_info = request(EMB_CMD_SYS_INFO, {}, timeout_ms);
    if (!r_info.ok || r_info.payload.size() < 12u || r_info.payload[0] != EMB_ST_OK) {
        return false;
    }
    uint8_t param_count = r_info.payload[2];
    uint8_t io_count = r_info.payload[3];
    bin::decode_info_json(r_info.payload, &fresh);

    for (uint8_t i = 0; i < param_count; ++i) {
        auto r = request(EMB_CMD_SYS_SCHEMA_PARAM, {i}, timeout_ms);
        if (!r.ok) return false;
        uint8_t total = 0;
        bin::ParamMeta meta;
        if (!bin::decode_schema_param(r.payload, total, meta)) return false;
        fresh.params.push_back(std::move(meta));
    }

    for (uint8_t i = 0; i < io_count; ++i) {
        auto r = request(EMB_CMD_SYS_SCHEMA_IO, {i}, timeout_ms);
        if (!r.ok) return false;
        uint8_t total = 0;
        bin::IoMeta meta;
        if (!bin::decode_schema_io(r.payload, total, meta)) return false;
        fresh.ios.push_back(std::move(meta));
    }

    fresh.index();
    fresh.loaded = true;
    schema_ = fresh;
    out = schema_;
    return true;
}

std::vector<EventItem> DeviceSession::drain_events(size_t max_count) {
    std::lock_guard<std::mutex> lk(evt_mu_);
    std::vector<EventItem> out;
    while (!events_.empty() && out.size() < max_count) {
        out.push_back(std::move(events_.front()));
        events_.pop_front();
    }
    return out;
}

SessionStats DeviceSession::stats() const {
    SessionStats s;
    s.connected = connected_.load();
    {
        std::lock_guard<std::mutex> lk(state_mu_);
        s.reconnects = reconnects_;
        s.rx_frames = cached_framer_.rx_frames;
        s.tx_frames = cached_framer_.tx_frames;
        s.crc_errors = cached_framer_.crc_errors;
        s.resync_bytes = cached_framer_.resync_bytes;
        s.last_rtt_ms = last_rtt_ms_;
        s.endpoint = endpoint_;
        s.last_error = last_error_;
    }
    {
        std::lock_guard<std::mutex> lk(pending_mu_);
        s.inflight = pending_.size();
    }
    {
        std::lock_guard<std::mutex> lk(evt_mu_);
        s.dropped_events = dropped_events_;
        s.queued_events = events_.size();
    }
    return s;
}

}  // namespace gw
