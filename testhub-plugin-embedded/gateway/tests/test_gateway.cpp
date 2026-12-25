#include <cstring>
#include <deque>
#include <iostream>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "emb_agent.h"
#include "gw/binary_codec.hpp"
#include "gw/framer.hpp"
#include "gw/security.hpp"
#include "gw/session.hpp"

namespace {

int g_checks = 0;
#define CHECK(expr) do { \
    ++g_checks; \
    if (!(expr)) { \
        std::cerr << "FAIL line " << __LINE__ << ": " #expr << "\n"; \
        return 1; \
    } \
} while (0)

struct LoopbackPipe {
    std::mutex mu;
    std::deque<uint8_t> rx_from_agent;
};

struct DemoState {
    int32_t kp_fixed = 1250;  // 1.250
    float ki_f = 0.25f;
    uint8_t enabled = 1;
    char tag[24] = "v2-ro";
    int32_t pwm = 25;
};

struct AgentBox {
    LoopbackPipe* pipe = nullptr;
    emb_agent_t agent{};
    DemoState st{};
    uint32_t fake_ms = 1000;
};

uint32_t fake_now(void* ctx) { return static_cast<AgentBox*>(ctx)->fake_ms; }

void agent_send(void* ctx, const uint8_t* data, size_t len) {
    auto* box = static_cast<AgentBox*>(ctx);
    std::lock_guard<std::mutex> lk(box->pipe->mu);
    for (size_t i = 0; i < len; ++i) box->pipe->rx_from_agent.push_back(data[i]);
}

int32_t demo_io_read(void* ctx, uint16_t) { return static_cast<DemoState*>(ctx)->pwm; }
emb_status_t demo_io_write(void* ctx, uint16_t, int32_t raw) {
    static_cast<DemoState*>(ctx)->pwm = raw;
    return EMB_ST_OK;
}

class MemoryTransport final : public gw::ITransport {
public:
    MemoryTransport(LoopbackPipe* p, AgentBox* b) : pipe_(p), box_(b) {}
    bool open(std::string&) override { open_ = true; return true; }
    void close() override { open_ = false; }
    bool is_open() const override { return open_; }
    bool send_all(const uint8_t* data, size_t len, std::string&) override {
        // Split into 2-byte fragments to stress streaming CRC16 decoder
        for (size_t i = 0; i < len; i += 2) {
            size_t n = (i + 2 <= len) ? 2 : (len - i);
            emb_agent_feed(&box_->agent, data + i, n);
        }
        return true;
    }
    int recv_some(uint8_t* buf, size_t cap, int timeout_ms, std::string&) override {
        {
            std::lock_guard<std::mutex> lk(pipe_->mu);
            size_t n = 0;
            while (!pipe_->rx_from_agent.empty() && n < cap) {
                buf[n++] = pipe_->rx_from_agent.front();
                pipe_->rx_from_agent.pop_front();
            }
            if (n > 0) return static_cast<int>(n);
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(timeout_ms < 10 ? timeout_ms : 10));
        return 0;
    }
    std::string endpoint_desc() const override { return "mem://loopback-v2"; }
private:
    LoopbackPipe* pipe_;
    AgentBox* box_;
    bool open_ = false;
};

int test_framer() {
    gw::FrameCodec codec;
    std::vector<uint8_t> p1 = {EMB_ST_OK, 1, 2, 3, 4};
    std::vector<uint8_t> p2 = {9, 8, 7};
    auto f1 = gw::FrameCodec::encode(EMB_TYPE_RSP, 7, EMB_CMD_SYS_PING, p1);
    auto f2 = gw::FrameCodec::encode(EMB_TYPE_EVT, 0, EMB_EVT_LOG, p2);
    auto bad = f1;
    bad.back() ^= 0xFF;

    std::vector<uint8_t> stream = {0xAA, 0xBB, 0x54, 0x00};
    stream.insert(stream.end(), bad.begin(), bad.end());
    stream.insert(stream.end(), f1.begin(), f1.end());
    stream.insert(stream.end(), f2.begin(), f2.end());

    std::vector<gw::DecodedFrame> out;
    for (uint8_t b : stream) {
        auto got = codec.feed(&b, 1);
        out.insert(out.end(), got.begin(), got.end());
    }
    CHECK(out.size() == 2);
    CHECK(out[0].version == EMB_PROTO_VERSION && out[0].seq == 7 && out[0].payload == p1);
    CHECK(out[1].type == EMB_TYPE_EVT && out[1].cmd == EMB_EVT_LOG && out[1].payload == p2);
    CHECK(codec.stats().crc_errors == 1);
    CHECK(codec.stats().resync_bytes >= 3);
    return 0;
}

int test_policy() {
    gw::CommandPolicy p;
    p.set_auth_token("tok");
    p.set_allow_raw_cmd(false);
    CHECK(!p.check_token("bad"));
    CHECK(p.check_token("tok"));
    std::string reason;
    CHECK(p.check_cmd(EMB_CMD_PARAM_SET, 8, reason));
    CHECK(!p.check_cmd(0x9999, 2, reason));
    CHECK(!p.check_cmd(EMB_CMD_SYS_PING, EMB_MAX_PAYLOAD + 1, reason));
    return 0;
}

int test_binary_session_and_binding() {
    LoopbackPipe pipe;
    AgentBox box;
    box.pipe = &pipe;
    emb_hal_t hal{};
    hal.user_ctx = &box;
    hal.now_ms = fake_now;
    hal.send_bytes = agent_send;
    emb_agent_init(&box.agent, &hal, "F103C8", "0.2.0", "r2", "SN-F103");
    static_assert(sizeof(emb_agent_t) < 4096, "emb_agent_t must fit comfortably in STM32F103C8T6 RAM");

    emb_agent_bind_fixed(&box.agent, 1, "pid.kp", "pid", "kp", 0, 1000, &box.st.kp_fixed, 1250, 0, 50000, nullptr, nullptr);
    emb_agent_bind_float(&box.agent, 2, "pid.ki", "pid", "ki", 0, 1000, &box.st.ki_f, 0.25f, 0.0f, 10.0f, nullptr, nullptr);
    emb_agent_bind_bool(&box.agent, 3, "ctrl.en", "ctrl", "en", 0, &box.st.enabled, 1, nullptr, nullptr);
    emb_agent_bind_string(&box.agent, 4, "sys.tag", "sys", "ro", 1, box.st.tag, sizeof(box.st.tag), "v2-ro", nullptr, nullptr);
    emb_agent_bind_io(&box.agent, 1, "PWM0", EMB_IO_PWM, "pwm", 0, 1, 0, 100, demo_io_read, demo_io_write, &box.st);

    gw::SessionConfig cfg;
    cfg.session_id = "f103";
    cfg.auto_reconnect = false;
    gw::DeviceSession sess(cfg, [&]() { return std::make_unique<MemoryTransport>(&pipe, &box); });

    std::string err;
    CHECK(sess.start(err, 1000));

    emb_agent_push_log(&box.agent, EMB_LOG_WARN, 42, -7, "binary evt", 1);

    gw::bin::DeviceSchema sc;
    CHECK(sess.ensure_schema(sc, 1000));
    CHECK(sc.params.size() == 4 && sc.ios.size() == 1);
    CHECK(sc.param_by_name.count("pid.kp") == 1 && sc.io_by_name.count("PWM0") == 1);

    // Pure binary PARAM_SET (8 bytes payload!)
    std::vector<uint8_t> req(8);
    emb_write_u16le(req.data(), 1);
    req[2] = EMB_VT_FIXED;
    req[3] = 4;
    emb_write_i32le(req.data() + 4, 2500);
    auto r_set = sess.request(EMB_CMD_PARAM_SET, req, 1000);
    CHECK(r_set.ok && r_set.payload[0] == EMB_ST_OK);
    CHECK(box.st.kp_fixed == 2500);

    // Out-of-range rejected with 1-byte status!
    emb_write_i32le(req.data() + 4, 999999);
    auto r_oor = sess.request(EMB_CMD_PARAM_SET, req, 1000);
    CHECK(r_oor.ok && r_oor.payload.size() == 1 && r_oor.payload[0] == EMB_ST_OUT_OF_RANGE);

    // Readonly string param rejected
    std::vector<uint8_t> ro_req = {4, 0, EMB_VT_STRING, 2, 'n', 'o'};
    auto r_ro = sess.request(EMB_CMD_PARAM_SET, ro_req, 1000);
    CHECK(r_ro.ok && r_ro.payload[0] == EMB_ST_READ_ONLY);

    // IO write hits bound callback
    std::vector<uint8_t> io_req(6);
    emb_write_u16le(io_req.data(), 1);
    emb_write_i32le(io_req.data() + 2, 77);
    auto r_io = sess.request(EMB_CMD_IO_WRITE, io_req, 1000);
    CHECK(r_io.ok && r_io.payload[0] == EMB_ST_OK && box.st.pwm == 77);

    // Binary EVT decoded cleanly to JSON by gateway layer
    auto evts = sess.drain_events(10);
    CHECK(!evts.empty());
    bool found = false;
    for (const auto& e : evts) {
        if (e.payload.find("binary evt") != std::string::npos && e.payload.find("WARN") != std::string::npos) {
            found = true;
        }
    }
    CHECK(found);

    std::cout << "sizeof(emb_agent_t) = " << sizeof(emb_agent_t) << " bytes (F103C8T6-ready!)\n";
    sess.stop();
    return 0;
}

}  // namespace

int main() {
    if (test_framer() != 0) return 1;
    if (test_policy() != 0) return 1;
    if (test_binary_session_and_binding() != 0) return 1;
    std::cout << "ALL C++ v2 BINARY GATEWAY TESTS PASSED (" << g_checks << " checks)\n";
    return 0;
}
