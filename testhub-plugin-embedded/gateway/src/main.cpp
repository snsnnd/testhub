#include <csignal>
#include <cstdlib>
#include <iostream>
#include <string>

#include "gw/ipc_server.hpp"

namespace {
gw::GatewayIpcServer* g_srv = nullptr;
void on_signal(int) {
    if (g_srv) g_srv->request_stop();
}
}  // namespace

int main(int argc, char** argv) {
    gw::GatewayConfig cfg;
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "--host" && i + 1 < argc) cfg.listen_host = argv[++i];
        else if (a == "--port" && i + 1 < argc) cfg.listen_port = static_cast<uint16_t>(std::atoi(argv[++i]));
        else if (a == "--token" && i + 1 < argc) cfg.auth_token = argv[++i];
        else if (a == "--strict-allowlist") cfg.allow_raw_cmd = false;
    }

    gw::GatewayIpcServer server(cfg);
    g_srv = &server;
    std::signal(SIGINT, on_signal);
    std::signal(SIGTERM, on_signal);
    return server.run();
}
