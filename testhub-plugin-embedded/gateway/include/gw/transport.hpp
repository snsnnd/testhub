#pragma once

#include <cstdint>
#include <string>

namespace gw {

/* Layer 1: Transport abstraction (TCP / UDP / Serial / CAN / USB etc.) */
class ITransport {
public:
    virtual ~ITransport() = default;
    virtual bool open(std::string& err) = 0;
    virtual void close() = 0;
    virtual bool is_open() const = 0;
    virtual bool send_all(const uint8_t* data, size_t len, std::string& err) = 0;
    /* Returns >0 bytes read, 0 on timeout, <0 on disconnect/error. */
    virtual int recv_some(uint8_t* buf, size_t cap, int timeout_ms, std::string& err) = 0;
    virtual std::string endpoint_desc() const = 0;
};

struct TcpConfig {
    std::string host;
    uint16_t port = 0;
    std::string source_ip;       // Optional local NIC bind for dual-NIC setups
    int connect_timeout_ms = 2500;
};

class TcpTransport final : public ITransport {
public:
    explicit TcpTransport(TcpConfig cfg);
    ~TcpTransport() override;

    bool open(std::string& err) override;
    void close() override;
    bool is_open() const override;
    bool send_all(const uint8_t* data, size_t len, std::string& err) override;
    int recv_some(uint8_t* buf, size_t cap, int timeout_ms, std::string& err) override;
    std::string endpoint_desc() const override;

    static void ensure_wsa();

private:
    TcpConfig cfg_;
    uintptr_t sock_ = static_cast<uintptr_t>(~0ULL);
    bool open_ = false;
};

}  // namespace gw
