#include "gw/transport.hpp"

#include <cstring>
#include <mutex>
#include <sstream>

#ifdef _WIN32
#include <winsock2.h>
#include <ws2tcpip.h>
using native_sock_t = SOCKET;
static constexpr native_sock_t NATIVE_INVALID = INVALID_SOCKET;
static void close_native(native_sock_t s) { closesocket(s); }
static std::string sock_err_str() {
    return "WSA error " + std::to_string(WSAGetLastError());
}
#else
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <unistd.h>
using native_sock_t = int;
static constexpr native_sock_t NATIVE_INVALID = -1;
static void close_native(native_sock_t s) { ::close(s); }
static std::string sock_err_str() {
    return std::strerror(errno);
}
#endif

namespace gw {

void TcpTransport::ensure_wsa() {
#ifdef _WIN32
    static std::once_flag once;
    std::call_once(once, []() {
        WSADATA wsa{};
        WSAStartup(MAKEWORD(2, 2), &wsa);
    });
#endif
}

TcpTransport::TcpTransport(TcpConfig cfg) : cfg_(std::move(cfg)) {
    ensure_wsa();
    sock_ = static_cast<uintptr_t>(NATIVE_INVALID);
}

TcpTransport::~TcpTransport() {
    close();
}

std::string TcpTransport::endpoint_desc() const {
    std::ostringstream oss;
    oss << "tcp://" << cfg_.host << ":" << cfg_.port;
    if (!cfg_.source_ip.empty()) {
        oss << "@src=" << cfg_.source_ip;
    }
    return oss.str();
}

bool TcpTransport::is_open() const {
    return open_;
}

void TcpTransport::close() {
    if (static_cast<native_sock_t>(sock_) != NATIVE_INVALID) {
        close_native(static_cast<native_sock_t>(sock_));
        sock_ = static_cast<uintptr_t>(NATIVE_INVALID);
    }
    open_ = false;
}

bool TcpTransport::open(std::string& err) {
    close();
    if (cfg_.host.empty() || cfg_.port == 0) {
        err = "invalid tcp host or port";
        return false;
    }

    native_sock_t s = ::socket(AF_INET, SOCK_STREAM, 0);
    if (s == NATIVE_INVALID) {
        err = "socket() failed: " + sock_err_str();
        return false;
    }

    if (!cfg_.source_ip.empty()) {
        sockaddr_in src{};
        src.sin_family = AF_INET;
        src.sin_port = 0;
        if (::inet_pton(AF_INET, cfg_.source_ip.c_str(), &src.sin_addr) != 1) {
            err = "invalid source_ip: " + cfg_.source_ip;
            close_native(s);
            return false;
        }
        if (::bind(s, reinterpret_cast<sockaddr*>(&src), sizeof(src)) != 0) {
            err = "bind(source_ip) failed: " + sock_err_str();
            close_native(s);
            return false;
        }
    }

    // Non-blocking connect with timeout
#ifdef _WIN32
    u_long nb = 1;
    ioctlsocket(s, FIONBIO, &nb);
#else
    int flags = fcntl(s, F_GETFL, 0);
    fcntl(s, F_SETFL, flags | O_NONBLOCK);
#endif

    sockaddr_in dst{};
    dst.sin_family = AF_INET;
    dst.sin_port = htons(cfg_.port);
    if (::inet_pton(AF_INET, cfg_.host.c_str(), &dst.sin_addr) != 1) {
        err = "invalid host IP: " + cfg_.host;
        close_native(s);
        return false;
    }

    int rc = ::connect(s, reinterpret_cast<sockaddr*>(&dst), sizeof(dst));
    if (rc != 0) {
#ifdef _WIN32
        int werr = WSAGetLastError();
        if (werr != WSAEWOULDBLOCK && werr != WSAEINPROGRESS) {
            err = "connect() failed: " + std::to_string(werr);
            close_native(s);
            return false;
        }
#else
        if (errno != EINPROGRESS) {
            err = "connect() failed: " + sock_err_str();
            close_native(s);
            return false;
        }
#endif
        fd_set wfds, efds;
        FD_ZERO(&wfds);
        FD_ZERO(&efds);
        FD_SET(s, &wfds);
        FD_SET(s, &efds);
        int tms = cfg_.connect_timeout_ms > 0 ? cfg_.connect_timeout_ms : 2500;
        timeval tv{tms / 1000, (tms % 1000) * 1000};
        int ready = ::select(static_cast<int>(s) + 1, nullptr, &wfds, &efds, &tv);
        if (ready <= 0) {
            err = (ready == 0) ? "connect timeout" : ("select() failed: " + sock_err_str());
            close_native(s);
            return false;
        }
        int so_err = 0;
#ifdef _WIN32
        int slen = sizeof(so_err);
        getsockopt(s, SOL_SOCKET, SO_ERROR, reinterpret_cast<char*>(&so_err), &slen);
#else
        socklen_t slen = sizeof(so_err);
        getsockopt(s, SOL_SOCKET, SO_ERROR, &so_err, &slen);
#endif
        if (so_err != 0) {
            err = "connect failed, SO_ERROR=" + std::to_string(so_err);
            close_native(s);
            return false;
        }
    }

    // Restore blocking mode for clean select+recv
#ifdef _WIN32
    nb = 0;
    ioctlsocket(s, FIONBIO, &nb);
#else
    fcntl(s, F_SETFL, flags);
#endif

    int nodelay = 1;
    setsockopt(s, IPPROTO_TCP, TCP_NODELAY, reinterpret_cast<const char*>(&nodelay), sizeof(nodelay));

    sock_ = static_cast<uintptr_t>(s);
    open_ = true;
    return true;
}

bool TcpTransport::send_all(const uint8_t* data, size_t len, std::string& err) {
    if (!open_) {
        err = "transport closed";
        return false;
    }
    native_sock_t s = static_cast<native_sock_t>(sock_);
    size_t sent = 0;
    while (sent < len) {
#ifdef _WIN32
        int n = ::send(s, reinterpret_cast<const char*>(data + sent), static_cast<int>(len - sent), 0);
#else
        ssize_t n = ::send(s, data + sent, len - sent, MSG_NOSIGNAL);
#endif
        if (n <= 0) {
            err = "send() failed: " + sock_err_str();
            open_ = false;
            return false;
        }
        sent += static_cast<size_t>(n);
    }
    return true;
}

int TcpTransport::recv_some(uint8_t* buf, size_t cap, int timeout_ms, std::string& err) {
    if (!open_) {
        err = "transport closed";
        return -1;
    }
    native_sock_t s = static_cast<native_sock_t>(sock_);
    fd_set rfds;
    FD_ZERO(&rfds);
    FD_SET(s, &rfds);
    int tms = timeout_ms >= 0 ? timeout_ms : 100;
    timeval tv{tms / 1000, (tms % 1000) * 1000};
    int ready = ::select(static_cast<int>(s) + 1, &rfds, nullptr, nullptr, &tv);
    if (ready == 0) return 0;
    if (ready < 0) {
        err = "select() failed: " + sock_err_str();
        open_ = false;
        return -1;
    }
#ifdef _WIN32
    int n = ::recv(s, reinterpret_cast<char*>(buf), static_cast<int>(cap), 0);
#else
    ssize_t n = ::recv(s, buf, cap, 0);
#endif
    if (n == 0) {
        err = "peer closed connection";
        open_ = false;
        return -1;
    }
    if (n < 0) {
        err = "recv() failed: " + sock_err_str();
        open_ = false;
        return -1;
    }
    return static_cast<int>(n);
}

}  // namespace gw
