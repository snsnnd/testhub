#pragma once

#include <atomic>
#include <cstdint>
#include <memory>
#include <mutex>
#include <string>
#include <unordered_map>
#include <vector>

#include "gw/security.hpp"
#include "gw/session.hpp"

namespace gw {

struct GatewayConfig {
    std::string listen_host = "127.0.0.1";
    uint16_t listen_port = 19100;
    std::string auth_token;
    bool allow_raw_cmd = true;
};

/*
 * Layer 4b: Multi-client Local IPC Server (TCP JSON-Lines)
 * Translates upper JSON IPC calls into TH v2 pure binary frames over persistent DeviceSessions.
 */
class GatewayIpcServer {
public:
    explicit GatewayIpcServer(GatewayConfig cfg);
    ~GatewayIpcServer();

    int run();
    void request_stop() { stop_.store(true); }

private:
    std::string handle_line(const std::string& line);
    std::shared_ptr<DeviceSession> get_session(const std::string& id);
    std::string wrap_rpc_json(
        const std::string& req_id,
        const RpcResult& r,
        const std::string& response_json
    );
    void handle_client(uintptr_t client_sock);

    GatewayConfig cfg_;
    CommandPolicy policy_;
    std::atomic<bool> stop_{false};

    std::mutex sessions_mu_;
    std::unordered_map<std::string, std::shared_ptr<DeviceSession>> sessions_;
};

}  // namespace gw
