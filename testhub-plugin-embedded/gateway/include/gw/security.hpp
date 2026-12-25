#pragma once

#include <cstdint>
#include <string>
#include <unordered_set>

namespace gw {

/*
 * Layer 4a: Security & Policy guard
 * Enforces command allowlist, payload bounds, and optional IPC bearer token.
 */
class CommandPolicy {
public:
    CommandPolicy();

    void set_auth_token(const std::string& token) { auth_token_ = token; }
    void set_allow_raw_cmd(bool allow) { allow_raw_cmd_ = allow; }
    void allow_cmd(uint16_t cmd) { allowed_cmds_.insert(cmd); }

    bool check_token(const std::string& provided) const;
    bool check_cmd(uint16_t cmd, size_t payload_len, std::string& reason) const;

private:
    std::string auth_token_;
    bool allow_raw_cmd_ = true;
    std::unordered_set<uint16_t> allowed_cmds_;
};

}  // namespace gw
