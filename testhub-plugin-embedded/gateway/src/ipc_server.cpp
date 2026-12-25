#include "gw/ipc_server.hpp"

#include <cmath>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <thread>
#include <vector>

#include "emb_proto.h"
#include "gw/binary_codec.hpp"
#include "gw/mini_json.hpp"

#ifdef _WIN32
#include <winsock2.h>
#include <ws2tcpip.h>
using sock_t = SOCKET;
static constexpr sock_t BAD_SOCK = INVALID_SOCKET;
static void close_ipc_sock(sock_t s) { closesocket(s); }
#else
#include <arpa/inet.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <unistd.h>
using sock_t = int;
static constexpr sock_t BAD_SOCK = -1;
static void close_ipc_sock(sock_t s) { ::close(s); }
#endif

namespace gw {

namespace {

std::string ipc_err(const std::string& id, const std::string& msg, const std::string& code = "ERROR") {
    std::ostringstream oss;
    oss << "{\"ok\":false,\"id\":" << json::quote(id)
        << ",\"code\":" << json::quote(code)
        << ",\"error\":" << json::quote(msg) << "}\n";
    return oss.str();
}

std::string ipc_ok(const std::string& id, const std::string& data_json) {
    std::ostringstream oss;
    oss << "{\"ok\":true,\"id\":" << json::quote(id)
        << ",\"data\":" << data_json << "}\n";
    return oss.str();
}

std::string stats_to_json(const std::string& id, const SessionStats& st) {
    std::ostringstream oss;
    oss << "{\"session_id\":" << json::quote(id)
        << ",\"connected\":" << (st.connected ? "true" : "false")
        << ",\"endpoint\":" << json::quote(st.endpoint)
        << ",\"reconnects\":" << st.reconnects
        << ",\"rx_frames\":" << st.rx_frames
        << ",\"tx_frames\":" << st.tx_frames
        << ",\"crc_errors\":" << st.crc_errors
        << ",\"resync_bytes\":" << st.resync_bytes
        << ",\"dropped_events\":" << st.dropped_events
        << ",\"queued_events\":" << st.queued_events
        << ",\"inflight\":" << st.inflight
        << ",\"last_rtt_ms\":" << st.last_rtt_ms
        << ",\"last_error\":" << json::quote(st.last_error) << "}";
    return oss.str();
}

std::string bytes_to_hex(const std::vector<uint8_t>& buf, size_t offset = 0) {
    static const char* kHex = "0123456789abcdef";
    std::string out;
    if (offset >= buf.size()) return out;
    out.reserve((buf.size() - offset) * 2);
    for (size_t i = offset; i < buf.size(); ++i) {
        out.push_back(kHex[(buf[i] >> 4) & 0x0F]);
        out.push_back(kHex[buf[i] & 0x0F]);
    }
    return out;
}

}  // namespace

GatewayIpcServer::GatewayIpcServer(GatewayConfig cfg) : cfg_(std::move(cfg)) {
    TcpTransport::ensure_wsa();
    policy_.set_auth_token(cfg_.auth_token);
    policy_.set_allow_raw_cmd(cfg_.allow_raw_cmd);
}

GatewayIpcServer::~GatewayIpcServer() {
    stop_.store(true);
    std::lock_guard<std::mutex> lk(sessions_mu_);
    for (auto& kv : sessions_) kv.second->stop();
    sessions_.clear();
}

std::shared_ptr<DeviceSession> GatewayIpcServer::get_session(const std::string& id) {
    std::lock_guard<std::mutex> lk(sessions_mu_);
    auto it = sessions_.find(id);
    return (it == sessions_.end()) ? nullptr : it->second;
}

std::string GatewayIpcServer::wrap_rpc_json(
    const std::string& req_id,
    const RpcResult& r,
    const std::string& response_json
) {
    if (!r.ok) {
        return ipc_err(req_id, r.error, r.timed_out ? "TIMEOUT" : "RPC_ERROR");
    }
    std::ostringstream oss;
    oss << "{\"seq\":" << r.seq
        << ",\"cmd\":" << r.cmd
        << ",\"rtt_ms\":" << r.rtt_ms
        << ",\"response\":" << response_json << "}";
    return ipc_ok(req_id, oss.str());
}

std::string GatewayIpcServer::handle_line(const std::string& line) {
    std::string req_id;
    json::get_string(line, "id", req_id);
    std::string method;
    if (!json::get_string(line, "method", method)) {
        return ipc_err(req_id, "missing method", "BAD_REQUEST");
    }
    std::string token;
    json::get_string(line, "token", token);
    if (!policy_.check_token(token)) {
        return ipc_err(req_id, "unauthorized", "UNAUTHORIZED");
    }

    std::string params = "{}";
    json::get_raw(line, "params", params);

    if (method == "gateway.health") {
        std::lock_guard<std::mutex> lk(sessions_mu_);
        std::ostringstream oss;
        oss << "{\"status\":\"ok\",\"session_count\":" << sessions_.size()
            << ",\"proto_version\":" << static_cast<int>(EMB_PROTO_VERSION)
            << ",\"wire_format\":\"binary\"}";
        return ipc_ok(req_id, oss.str());
    }

    if (method == "gateway.shutdown") {
        stop_.store(true);
        return ipc_ok(req_id, "{\"shutting_down\":true}");
    }

    if (method == "session.open") {
        std::string sid = "default";
        json::get_string(params, "session_id", sid);
        std::string host;
        int64_t port = 0;
        if (!json::get_string(params, "host", host) || !json::get_int(params, "port", port) || port <= 0 || port > 65535) {
            return ipc_err(req_id, "session.open requires valid host and port", "BAD_REQUEST");
        }
        std::string source_ip;
        json::get_string(params, "source_ip", source_ip);
        int64_t connect_timeout_ms = 2500;
        json::get_int(params, "connect_timeout_ms", connect_timeout_ms);
        bool auto_reconnect = true;
        json::get_bool(params, "auto_reconnect", auto_reconnect);
        bool reuse = true;
        json::get_bool(params, "reuse", reuse);

        {
            std::lock_guard<std::mutex> lk(sessions_mu_);
            auto it = sessions_.find(sid);
            if (it != sessions_.end()) {
                if (reuse && it->second->stats().connected) {
                    return ipc_ok(req_id, stats_to_json(sid, it->second->stats()));
                }
                it->second->stop();
                sessions_.erase(it);
            }
        }

        SessionConfig scfg;
        scfg.session_id = sid;
        scfg.auto_reconnect = auto_reconnect;
        TcpConfig tcfg;
        tcfg.host = host;
        tcfg.port = static_cast<uint16_t>(port);
        tcfg.source_ip = source_ip;
        tcfg.connect_timeout_ms = static_cast<int>(connect_timeout_ms);

        auto sess = std::make_shared<DeviceSession>(scfg, [tcfg]() {
            return std::make_unique<TcpTransport>(tcfg);
        });
        std::string err;
        if (!sess->start(err, static_cast<int>(connect_timeout_ms))) {
            sess->stop();
            return ipc_err(req_id, "connect failed: " + err, "CONNECT_FAILED");
        }
        // Best-effort preload binary schema cache on connect
        bin::DeviceSchema sc;
        sess->ensure_schema(sc, static_cast<int>(connect_timeout_ms), true);
        {
            std::lock_guard<std::mutex> lk(sessions_mu_);
            sessions_[sid] = sess;
        }
        return ipc_ok(req_id, stats_to_json(sid, sess->stats()));
    }

    if (method == "session.close") {
        std::string sid = "default";
        json::get_string(params, "session_id", sid);
        std::shared_ptr<DeviceSession> sess;
        {
            std::lock_guard<std::mutex> lk(sessions_mu_);
            auto it = sessions_.find(sid);
            if (it != sessions_.end()) {
                sess = it->second;
                sessions_.erase(it);
            }
        }
        if (sess) sess->stop();
        return ipc_ok(req_id, "{\"closed\":" + std::string(sess ? "true" : "false") + "}");
    }

    if (method == "session.list") {
        std::lock_guard<std::mutex> lk(sessions_mu_);
        std::ostringstream oss;
        oss << "{\"sessions\":[";
        bool first = true;
        for (const auto& kv : sessions_) {
            if (!first) oss << ",";
            first = false;
            oss << stats_to_json(kv.first, kv.second->stats());
        }
        oss << "]}";
        return ipc_ok(req_id, oss.str());
    }

    if (method == "session.status") {
        std::string sid = "default";
        json::get_string(params, "session_id", sid);
        auto sess = get_session(sid);
        if (!sess) return ipc_err(req_id, "session not found: " + sid, "NOT_FOUND");
        return ipc_ok(req_id, stats_to_json(sid, sess->stats()));
    }

    std::string sid = "default";
    json::get_string(params, "session_id", sid);
    int64_t timeout_ms = 3000;
    json::get_int(params, "timeout_ms", timeout_ms);
    int tms = static_cast<int>(timeout_ms > 0 ? timeout_ms : 3000);

    auto sess = get_session(sid);
    if (!sess) return ipc_err(req_id, "session not found: " + sid, "NOT_FOUND");

    auto check_policy = [&](uint16_t cmd, size_t plen) -> bool {
        std::string reason;
        return policy_.check_cmd(cmd, plen, reason);
    };

    if (method == "device.ping") {
        if (!check_policy(EMB_CMD_SYS_PING, 0)) return ipc_err(req_id, "command denied", "POLICY_DENIED");
        auto r = sess->request(EMB_CMD_SYS_PING, {}, tms);
        return wrap_rpc_json(req_id, r, r.ok ? bin::decode_ping_json(r.payload) : "{}");
    }

    if (method == "device.info") {
        if (!check_policy(EMB_CMD_SYS_INFO, 0)) return ipc_err(req_id, "command denied", "POLICY_DENIED");
        auto r = sess->request(EMB_CMD_SYS_INFO, {}, tms);
        return wrap_rpc_json(req_id, r, r.ok ? bin::decode_info_json(r.payload) : "{}");
    }

    if (method == "device.schema") {
        bool refresh = false;
        json::get_bool(params, "refresh", refresh);
        bin::DeviceSchema sc;
        if (!sess->ensure_schema(sc, tms, refresh)) {
            return ipc_err(req_id, "failed to load binary schema", "SCHEMA_ERROR");
        }
        std::ostringstream oss;
        oss << "{\"seq\":0,\"cmd\":" << EMB_CMD_SYS_SCHEMA_PARAM
            << ",\"rtt_ms\":0,\"response\":" << bin::schema_to_json(sc) << "}";
        return ipc_ok(req_id, oss.str());
    }

    if (method == "device.reboot") {
        if (!check_policy(EMB_CMD_SYS_REBOOT, 0)) return ipc_err(req_id, "command denied", "POLICY_DENIED");
        auto r = sess->request(EMB_CMD_SYS_REBOOT, {}, tms);
        return wrap_rpc_json(req_id, r, r.ok ? bin::decode_reboot_json(r.payload) : "{}");
    }

    if (method == "device.param_save") {
        if (!check_policy(EMB_CMD_PARAM_SAVE, 0)) return ipc_err(req_id, "command denied", "POLICY_DENIED");
        auto r = sess->request(EMB_CMD_PARAM_SAVE, {}, tms);
        return wrap_rpc_json(req_id, r, r.ok ? bin::decode_save_json(r.payload) : "{}");
    }

    if (method == "device.log_drain") {
        if (!check_policy(EMB_CMD_LOG_DRAIN, 0)) return ipc_err(req_id, "command denied", "POLICY_DENIED");
        auto r = sess->request(EMB_CMD_LOG_DRAIN, {}, tms);
        return wrap_rpc_json(req_id, r, r.ok ? bin::decode_log_drain_json(r.payload) : "{}");
    }

    if (method == "device.param_list") {
        if (!check_policy(EMB_CMD_PARAM_LIST, 1)) return ipc_err(req_id, "command denied", "POLICY_DENIED");
        bin::DeviceSchema sc;
        if (!sess->ensure_schema(sc, tms)) {
            return ipc_err(req_id, "failed to load binary schema", "SCHEMA_ERROR");
        }
        std::ostringstream entries;
        entries << "{\"ok\":true,\"code\":0,\"params\":{";
        bool first = true;
        uint8_t start = 0;
        double total_rtt = 0.0;
        uint16_t last_seq = 0;
        while (true) {
            auto r = sess->request(EMB_CMD_PARAM_LIST, {start}, tms);
            if (!r.ok) return ipc_err(req_id, r.error, r.timed_out ? "TIMEOUT" : "RPC_ERROR");
            total_rtt += r.rtt_ms;
            last_seq = r.seq;
            if (r.payload.size() < 4u || r.payload[0] != EMB_ST_OK) {
                uint8_t code = r.payload.empty() ? EMB_ST_INTERNAL_ERR : r.payload[0];
                return wrap_rpc_json(req_id, r, bin::status_error_json(code));
            }
            uint8_t total = r.payload[1];
            uint8_t count = r.payload[3];
            size_t pos = 4u;
            for (uint8_t i = 0; i < count; ++i) {
                if (pos + 4u > r.payload.size()) break;
                uint16_t id = emb_read_u16le(r.payload.data() + pos);
                uint8_t type = r.payload[pos + 2];
                uint8_t vlen = r.payload[pos + 3];
                pos += 4u;
                if (pos + vlen > r.payload.size()) break;
                std::string name = "#" + std::to_string(id);
                int32_t scale = 1;
                auto it = sc.param_by_id.find(id);
                if (it != sc.param_by_id.end()) {
                    name = sc.params[it->second].name;
                    scale = sc.params[it->second].scale;
                }
                if (!first) entries << ",";
                first = false;
                entries << json::quote(name) << ":"
                        << bin::format_scaled_value(type, scale, r.payload.data() + pos, vlen);
                pos += vlen;
            }
            if (count == 0 || static_cast<uint16_t>(start) + count >= total) break;
            start = static_cast<uint8_t>(start + count);
        }
        entries << "}}";
        std::ostringstream oss;
        oss << "{\"seq\":" << last_seq
            << ",\"cmd\":" << EMB_CMD_PARAM_LIST
            << ",\"rtt_ms\":" << total_rtt
            << ",\"response\":" << entries.str() << "}";
        return ipc_ok(req_id, oss.str());
    }

    if (method == "device.param_get") {
        std::string name;
        if (!json::get_string(params, "name", name)) return ipc_err(req_id, "missing name", "BAD_REQUEST");
        bin::DeviceSchema sc;
        if (!sess->ensure_schema(sc, tms)) return ipc_err(req_id, "failed to load binary schema", "SCHEMA_ERROR");
        auto it = sc.param_by_name.find(name);
        if (it == sc.param_by_name.end()) {
            return ipc_ok(req_id, "{\"seq\":0,\"cmd\":17,\"rtt_ms\":0,\"response\":" + bin::status_error_json(EMB_ST_NOT_FOUND) + "}");
        }
        uint16_t pid = sc.params[it->second].id;
        std::vector<uint8_t> req(2);
        emb_write_u16le(req.data(), pid);
        if (!check_policy(EMB_CMD_PARAM_GET, req.size())) return ipc_err(req_id, "command denied", "POLICY_DENIED");
        auto r = sess->request(EMB_CMD_PARAM_GET, req, tms);
        return wrap_rpc_json(req_id, r, r.ok ? bin::decode_param_get_json(r.payload, sc) : "{}");
    }

    if (method == "device.param_set") {
        std::string name;
        if (!json::get_string(params, "name", name)) return ipc_err(req_id, "missing name", "BAD_REQUEST");
        bin::DeviceSchema sc;
        if (!sess->ensure_schema(sc, tms)) return ipc_err(req_id, "failed to load binary schema", "SCHEMA_ERROR");
        auto it = sc.param_by_name.find(name);
        if (it == sc.param_by_name.end()) {
            return ipc_ok(req_id, "{\"seq\":0,\"cmd\":18,\"rtt_ms\":0,\"response\":" + bin::status_error_json(EMB_ST_NOT_FOUND) + "}");
        }
        std::vector<uint8_t> req;
        std::string perr;
        if (!bin::encode_param_set_req(sc.params[it->second], params, req, perr)) {
            return ipc_ok(req_id, "{\"seq\":0,\"cmd\":18,\"rtt_ms\":0,\"response\":{\"ok\":false,\"code\":1,\"error\":" + json::quote(perr) + "}}");
        }
        if (!check_policy(EMB_CMD_PARAM_SET, req.size())) return ipc_err(req_id, "command denied", "POLICY_DENIED");
        auto r = sess->request(EMB_CMD_PARAM_SET, req, tms);
        return wrap_rpc_json(req_id, r, r.ok ? bin::decode_param_set_json(r.payload, sc) : "{}");
    }

    if (method == "device.io_read") {
        std::string name;
        if (!json::get_string(params, "name", name)) return ipc_err(req_id, "missing name", "BAD_REQUEST");
        bin::DeviceSchema sc;
        if (!sess->ensure_schema(sc, tms)) return ipc_err(req_id, "failed to load binary schema", "SCHEMA_ERROR");
        auto it = sc.io_by_name.find(name);
        if (it == sc.io_by_name.end()) {
            return ipc_ok(req_id, "{\"seq\":0,\"cmd\":32,\"rtt_ms\":0,\"response\":" + bin::status_error_json(EMB_ST_NOT_FOUND) + "}");
        }
        std::vector<uint8_t> req(2);
        emb_write_u16le(req.data(), sc.ios[it->second].id);
        if (!check_policy(EMB_CMD_IO_READ, req.size())) return ipc_err(req_id, "command denied", "POLICY_DENIED");
        auto r = sess->request(EMB_CMD_IO_READ, req, tms);
        return wrap_rpc_json(req_id, r, r.ok ? bin::decode_io_read_json(r.payload, sc) : "{}");
    }

    if (method == "device.io_write") {
        std::string name;
        if (!json::get_string(params, "name", name)) return ipc_err(req_id, "missing name", "BAD_REQUEST");
        bin::DeviceSchema sc;
        if (!sess->ensure_schema(sc, tms)) return ipc_err(req_id, "failed to load binary schema", "SCHEMA_ERROR");
        auto it = sc.io_by_name.find(name);
        if (it == sc.io_by_name.end()) {
            return ipc_ok(req_id, "{\"seq\":0,\"cmd\":33,\"rtt_ms\":0,\"response\":" + bin::status_error_json(EMB_ST_NOT_FOUND) + "}");
        }
        const auto& meta = sc.ios[it->second];
        double dv = 0.0;
        bool b = false;
        if (json::get_bool(params, "value", b)) {
            dv = b ? 1.0 : 0.0;
        } else if (!json::get_double(params, "value", dv)) {
            return ipc_ok(req_id, "{\"seq\":0,\"cmd\":33,\"rtt_ms\":0,\"response\":" + bin::status_error_json(EMB_ST_BAD_PARAM) + "}");
        }
        int32_t raw = static_cast<int32_t>(std::llround(dv * static_cast<double>(meta.scale > 0 ? meta.scale : 1)));
        std::vector<uint8_t> req(6);
        emb_write_u16le(req.data(), meta.id);
        emb_write_i32le(req.data() + 2, raw);
        if (!check_policy(EMB_CMD_IO_WRITE, req.size())) return ipc_err(req_id, "command denied", "POLICY_DENIED");
        auto r = sess->request(EMB_CMD_IO_WRITE, req, tms);
        return wrap_rpc_json(req_id, r, r.ok ? bin::decode_io_write_json(r.payload, sc) : "{}");
    }

    if (method == "device.events_drain") {
        int64_t max_count = 100;
        json::get_int(params, "max_count", max_count);
        auto evts = sess->drain_events(static_cast<size_t>(max_count > 0 ? max_count : 100));
        std::ostringstream oss;
        oss << "{\"events\":[";
        for (size_t i = 0; i < evts.size(); ++i) {
            if (i) oss << ",";
            oss << "{\"event_seq\":" << evts[i].event_seq
                << ",\"gw_ts_ms\":" << evts[i].gw_ts_ms
                << ",\"cmd\":" << evts[i].cmd
                << ",\"payload\":" << (evts[i].payload.empty() ? "{}" : evts[i].payload) << "}";
        }
        oss << "]}";
        return ipc_ok(req_id, oss.str());
    }

    if (method == "device.request") {
        int64_t cmd = 0;
        if (!json::get_int(params, "cmd", cmd) || cmd < 0 || cmd > 65535) {
            return ipc_err(req_id, "missing or invalid cmd", "BAD_REQUEST");
        }
        std::string payload_raw;
        std::vector<uint8_t> bin_req;
        if (json::get_raw(params, "payload", payload_raw)) {
            bin_req.assign(payload_raw.begin(), payload_raw.end());
        }
        if (!check_policy(static_cast<uint16_t>(cmd), bin_req.size())) {
            return ipc_err(req_id, "command denied", "POLICY_DENIED");
        }
        auto r = sess->request(static_cast<uint16_t>(cmd), bin_req, tms);
        if (!r.ok) return ipc_err(req_id, r.error, r.timed_out ? "TIMEOUT" : "RPC_ERROR");
        uint8_t st = r.payload.empty() ? EMB_ST_INTERNAL_ERR : r.payload[0];
        if (cmd == EMB_CMD_SYS_ECHO && st == EMB_ST_OK && r.payload.size() > 1) {
            std::string echoed(reinterpret_cast<const char*>(r.payload.data() + 1), r.payload.size() - 1);
            if (!echoed.empty() && (echoed[0] == '{' || echoed[0] == '[')) {
                return wrap_rpc_json(req_id, r, echoed);
            }
            return wrap_rpc_json(req_id, r, "{\"ok\":true,\"code\":0,\"echo\":" + json::quote(echoed) + "}");
        }
        std::ostringstream oss;
        oss << "{\"ok\":" << (st == EMB_ST_OK ? "true" : "false")
            << ",\"code\":" << static_cast<int>(st)
            << ",\"raw_hex\":" << json::quote(bytes_to_hex(r.payload, 1)) << "}";
        return wrap_rpc_json(req_id, r, oss.str());
    }

    return ipc_err(req_id, "unknown method: " + method, "UNKNOWN_METHOD");
}

void GatewayIpcServer::handle_client(uintptr_t client_sock_raw) {
    sock_t cli = static_cast<sock_t>(client_sock_raw);
    std::string buffer;
    char chunk[2048];
    while (!stop_.load()) {
        fd_set rfds;
        FD_ZERO(&rfds);
        FD_SET(cli, &rfds);
        timeval tv{0, 200000};
        int ready = ::select(static_cast<int>(cli) + 1, &rfds, nullptr, nullptr, &tv);
        if (ready == 0) continue;
        if (ready < 0) break;
#ifdef _WIN32
        int n = ::recv(cli, chunk, sizeof(chunk), 0);
#else
        ssize_t n = ::recv(cli, chunk, sizeof(chunk), 0);
#endif
        if (n <= 0) break;
        buffer.append(chunk, static_cast<size_t>(n));
        if (buffer.size() > 65536) {
            std::string err = ipc_err("", "line too large", "BAD_REQUEST");
            ::send(cli, err.data(), static_cast<int>(err.size()), 0);
            break;
        }
        size_t nl = 0;
        while ((nl = buffer.find('\n')) != std::string::npos) {
            std::string line = buffer.substr(0, nl);
            buffer.erase(0, nl + 1);
            if (!line.empty() && line.back() == '\r') line.pop_back();
            if (line.empty()) continue;
            std::string resp = handle_line(line);
            size_t sent = 0;
            while (sent < resp.size()) {
#ifdef _WIN32
                int w = ::send(cli, resp.data() + sent, static_cast<int>(resp.size() - sent), 0);
#else
                ssize_t w = ::send(cli, resp.data() + sent, resp.size() - sent, MSG_NOSIGNAL);
#endif
                if (w <= 0) break;
                sent += static_cast<size_t>(w);
            }
        }
    }
    close_ipc_sock(cli);
}

int GatewayIpcServer::run() {
    sock_t srv = ::socket(AF_INET, SOCK_STREAM, 0);
    if (srv == BAD_SOCK) {
        std::cerr << "IPC socket() failed\n";
        return 2;
    }
    int opt = 1;
    setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, reinterpret_cast<const char*>(&opt), sizeof(opt));

    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(cfg_.listen_port);
    if (::inet_pton(AF_INET, cfg_.listen_host.c_str(), &addr.sin_addr) != 1) {
        close_ipc_sock(srv);
        return 2;
    }
    if (::bind(srv, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0 || ::listen(srv, 16) != 0) {
        std::cerr << "IPC bind/listen failed\n";
        close_ipc_sock(srv);
        return 2;
    }

    std::cout << "TH_GATEWAY_READY " << cfg_.listen_host << ":" << cfg_.listen_port << std::endl;

    std::vector<std::thread> workers;
    while (!stop_.load()) {
        fd_set rfds;
        FD_ZERO(&rfds);
        FD_SET(srv, &rfds);
        timeval tv{0, 200000};
        if (::select(static_cast<int>(srv) + 1, &rfds, nullptr, nullptr, &tv) <= 0) continue;

        sockaddr_in caddr{};
#ifdef _WIN32
        int clen = sizeof(caddr);
#else
        socklen_t clen = sizeof(caddr);
#endif
        sock_t cli = ::accept(srv, reinterpret_cast<sockaddr*>(&caddr), &clen);
        if (cli == BAD_SOCK) continue;
        int nd = 1;
        setsockopt(cli, IPPROTO_TCP, TCP_NODELAY, reinterpret_cast<const char*>(&nd), sizeof(nd));
        workers.emplace_back(&GatewayIpcServer::handle_client, this, static_cast<uintptr_t>(cli));
    }

    close_ipc_sock(srv);
    for (auto& t : workers) {
        if (t.joinable()) t.join();
    }
    return 0;
}

}  // namespace gw
