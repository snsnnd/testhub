/*
 * Minimal Embedded Firmware TCP Simulator (TH v2 Pure Binary)
 * Binds demo parameters and IO channels via the EXACT same public
 * `emb_agent_bind_*` API used on STM32F103 / ESP32 / RTOS targets.
 */

#include <atomic>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <mutex>
#include <string>
#include <thread>

#include "emb_agent.h"

#ifdef _WIN32
#include <winsock2.h>
#include <ws2tcpip.h>
using socket_t = SOCKET;
static constexpr socket_t INVALID_SOCK = INVALID_SOCKET;
static void close_sock(socket_t s) { closesocket(s); }
#else
#include <arpa/inet.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <sys/socket.h>
#include <unistd.h>
using socket_t = int;
static constexpr socket_t INVALID_SOCK = -1;
static void close_sock(socket_t s) { close(s); }
#endif

namespace {

std::atomic<bool> g_stop{false};
void on_sig(int) { g_stop.store(true); }

struct AppState {
    // Bound parameters (owned by firmware application!)
    int32_t sample_ms = 500;
    int32_t watchdog_s = 10;
    int32_t gain_fixed = 1000;   // fixed-point scale 1000 -> 1.000
    uint8_t ctrl_enabled = 1;
    char label[32] = "bench-node";
    char build_tag[24] = "minimal-bin-v2";

    // Bound IO state
    int32_t led0 = 0;
    int32_t relay0 = 0;
    int32_t pwm0 = 25;
    int32_t btn0 = 0;
    int32_t adc0_mv = 3300;      // scale 1000 -> 3.300 V

    // NV backup
    bool has_nv = false;
    int32_t nv_sample_ms = 500;
    int32_t nv_watchdog_s = 10;
    int32_t nv_gain_fixed = 1000;
    uint8_t nv_ctrl_enabled = 1;
    char nv_label[32] = "bench-node";
};

struct SimCtx {
    std::mutex sock_mu;
    socket_t client = INVALID_SOCK;
    std::mutex agent_mu;
    emb_agent_t agent{};
    AppState app{};
};

uint32_t hal_now_ms(void*) {
    using namespace std::chrono;
    return static_cast<uint32_t>(duration_cast<milliseconds>(steady_clock::now().time_since_epoch()).count());
}

void hal_send_bytes(void* user_ctx, const uint8_t* data, size_t len) {
    auto* ctx = static_cast<SimCtx*>(user_ctx);
    std::lock_guard<std::mutex> lk(ctx->sock_mu);
    if (ctx->client == INVALID_SOCK) return;
    size_t sent = 0;
    while (sent < len) {
#ifdef _WIN32
        int n = send(ctx->client, reinterpret_cast<const char*>(data + sent), static_cast<int>(len - sent), 0);
#else
        ssize_t n = send(ctx->client, data + sent, len - sent, MSG_NOSIGNAL);
#endif
        if (n <= 0) break;
        sent += static_cast<size_t>(n);
    }
}

int hal_save_nv(void* user_ctx, const emb_param_entry_t*, size_t) {
    auto* ctx = static_cast<SimCtx*>(user_ctx);
    ctx->app.nv_sample_ms = ctx->app.sample_ms;
    ctx->app.nv_watchdog_s = ctx->app.watchdog_s;
    ctx->app.nv_gain_fixed = ctx->app.gain_fixed;
    ctx->app.nv_ctrl_enabled = ctx->app.ctrl_enabled;
    std::memcpy(ctx->app.nv_label, ctx->app.label, sizeof(ctx->app.label));
    ctx->app.has_nv = true;
    return 0;
}

void hal_on_reboot(void* user_ctx) {
    auto* ctx = static_cast<SimCtx*>(user_ctx);
    if (ctx->app.has_nv) {
        ctx->app.sample_ms = ctx->app.nv_sample_ms;
        ctx->app.watchdog_s = ctx->app.nv_watchdog_s;
        ctx->app.gain_fixed = ctx->app.nv_gain_fixed;
        ctx->app.ctrl_enabled = ctx->app.nv_ctrl_enabled;
        std::memcpy(ctx->app.label, ctx->app.nv_label, sizeof(ctx->app.label));
    }
}

int32_t sim_io_read(void* user_ctx, uint16_t id) {
    auto* app = static_cast<AppState*>(user_ctx);
    switch (id) {
        case 1: return app->led0;
        case 2: return app->relay0;
        case 3: return app->pwm0;
        case 4: return app->btn0;
        case 5: return app->adc0_mv;
        default: return 0;
    }
}

emb_status_t sim_io_write(void* user_ctx, uint16_t id, int32_t raw) {
    auto* app = static_cast<AppState*>(user_ctx);
    switch (id) {
        case 1: app->led0 = raw; return EMB_ST_OK;
        case 2: app->relay0 = raw; return EMB_ST_OK;
        case 3: app->pwm0 = raw; return EMB_ST_OK;
        default: return EMB_ST_READ_ONLY;
    }
}

void register_app_bindings(SimCtx& sim) {
    emb_agent_bind_int(&sim.agent, 1, "sys.sample_ms", "system", "sample period(ms)", 0,
                       &sim.app.sample_ms, 500, 10, 60000, nullptr, nullptr);
    emb_agent_bind_int(&sim.agent, 2, "sys.watchdog_s", "system", "watchdog timeout(s)", 0,
                       &sim.app.watchdog_s, 10, 1, 300, nullptr, nullptr);
    emb_agent_bind_fixed(&sim.agent, 3, "ctrl.gain", "control", "control gain", 0,
                         1000, &sim.app.gain_fixed, 1000, 0, 100000, nullptr, nullptr);
    emb_agent_bind_bool(&sim.agent, 4, "ctrl.enabled", "control", "output enable", 0,
                        &sim.app.ctrl_enabled, 1, nullptr, nullptr);
    emb_agent_bind_string(&sim.agent, 5, "sys.label", "system", "device label", 0,
                          sim.app.label, sizeof(sim.app.label), "bench-node", nullptr, nullptr);
    emb_agent_bind_string(&sim.agent, 6, "sys.build_tag", "system", "readonly build tag", 1,
                          sim.app.build_tag, sizeof(sim.app.build_tag), "minimal-bin-v2", nullptr, nullptr);

    emb_agent_bind_io(&sim.agent, 1, "LED0", EMB_IO_GPIO, "status led", 0, 1, 0, 1, sim_io_read, sim_io_write, &sim.app);
    emb_agent_bind_io(&sim.agent, 2, "RELAY0", EMB_IO_GPIO, "relay out", 0, 1, 0, 1, sim_io_read, sim_io_write, &sim.app);
    emb_agent_bind_io(&sim.agent, 3, "PWM0", EMB_IO_PWM, "pwm duty(%)", 0, 1, 0, 100, sim_io_read, sim_io_write, &sim.app);
    emb_agent_bind_io(&sim.agent, 4, "BTN0", EMB_IO_GPIO, "button in", 1, 1, 0, 1, sim_io_read, nullptr, &sim.app);
    emb_agent_bind_io(&sim.agent, 5, "ADC0", EMB_IO_ADC, "voltage(V)", 1, 1000, 0, 5000, sim_io_read, nullptr, &sim.app);
}

}  // namespace

int main(int argc, char** argv) {
    std::string host = "127.0.0.1";
    int port = 19200;
    std::string model = "SIM-F103-BIN";
    std::string fw = "0.2.0";
    std::string serial = "SIM-0002";
    int evt_interval_ms = 0;

    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "--host" && i + 1 < argc) host = argv[++i];
        else if (a == "--port" && i + 1 < argc) port = std::atoi(argv[++i]);
        else if (a == "--model" && i + 1 < argc) model = argv[++i];
        else if (a == "--fw" && i + 1 < argc) fw = argv[++i];
        else if (a == "--serial" && i + 1 < argc) serial = argv[++i];
        else if (a == "--evt-ms" && i + 1 < argc) evt_interval_ms = std::atoi(argv[++i]);
    }

#ifdef _WIN32
    WSADATA wsa{};
    if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0) {
        std::cerr << "WSAStartup failed\n";
        return 2;
    }
#endif
    std::signal(SIGINT, on_sig);
    std::signal(SIGTERM, on_sig);

    SimCtx sim;
    emb_hal_t hal{};
    hal.user_ctx = &sim;
    hal.now_ms = hal_now_ms;
    hal.send_bytes = hal_send_bytes;
    hal.save_nv = hal_save_nv;
    hal.on_reboot = hal_on_reboot;
    emb_agent_init(&sim.agent, &hal, model.c_str(), fw.c_str(), "rev2", serial.c_str());
    register_app_bindings(sim);
    emb_agent_push_log(&sim.agent, EMB_LOG_INFO, 0u, 0, "agent booted", 0);

    socket_t srv = socket(AF_INET, SOCK_STREAM, 0);
    if (srv == INVALID_SOCK) return 2;
    int opt = 1;
    setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, reinterpret_cast<const char*>(&opt), sizeof(opt));

    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(static_cast<uint16_t>(port));
    inet_pton(AF_INET, host.c_str(), &addr.sin_addr);

    if (bind(srv, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0 || listen(srv, 4) != 0) {
        std::cerr << "bind/listen failed\n";
        close_sock(srv);
        return 2;
    }

    std::cout << "EMB_SIM_READY " << host << ":" << port << std::endl;

    std::thread bg([&]() {
        uint64_t tick = 0;
        while (!g_stop.load()) {
            std::this_thread::sleep_for(std::chrono::milliseconds(100));
            tick++;
            if (evt_interval_ms > 0 && (tick * 100) % static_cast<uint64_t>(evt_interval_ms) == 0) {
                std::lock_guard<std::mutex> lk(sim.agent_mu);
                sim.app.adc0_mv = static_cast<int32_t>(3250.0 + 150.0 * std::sin(static_cast<double>(tick) * 0.2));
                emb_agent_push_log(&sim.agent, EMB_LOG_INFO, 0u, sim.app.adc0_mv, "heartbeat telemetry", 1);
            }
        }
    });

    while (!g_stop.load()) {
        fd_set rfds;
        FD_ZERO(&rfds);
        FD_SET(srv, &rfds);
        timeval tv{0, 200000};
        if (select(static_cast<int>(srv) + 1, &rfds, nullptr, nullptr, &tv) <= 0) continue;

        sockaddr_in caddr{};
#ifdef _WIN32
        int clen = sizeof(caddr);
#else
        socklen_t clen = sizeof(caddr);
#endif
        socket_t cli = accept(srv, reinterpret_cast<sockaddr*>(&caddr), &clen);
        if (cli == INVALID_SOCK) continue;
        int nd = 1;
        setsockopt(cli, IPPROTO_TCP, TCP_NODELAY, reinterpret_cast<const char*>(&nd), sizeof(nd));
        {
            std::lock_guard<std::mutex> lk(sim.sock_mu);
            sim.client = cli;
        }
        uint8_t buf[256];
        while (!g_stop.load()) {
#ifdef _WIN32
            int n = recv(cli, reinterpret_cast<char*>(buf), sizeof(buf), 0);
#else
            ssize_t n = recv(cli, buf, sizeof(buf), 0);
#endif
            if (n <= 0) break;
            std::lock_guard<std::mutex> lk(sim.agent_mu);
            emb_agent_feed(&sim.agent, buf, static_cast<size_t>(n));
        }
        {
            std::lock_guard<std::mutex> lk(sim.sock_mu);
            sim.client = INVALID_SOCK;
        }
        close_sock(cli);
    }

    g_stop.store(true);
    if (bg.joinable()) bg.join();
    close_sock(srv);
#ifdef _WIN32
    WSACleanup();
#endif
    return 0;
}
