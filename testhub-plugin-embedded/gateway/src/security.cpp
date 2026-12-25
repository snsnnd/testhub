#include "gw/security.hpp"

#include "emb_proto.h"

namespace gw {

CommandPolicy::CommandPolicy() {
    allowed_cmds_ = {
        EMB_CMD_SYS_PING,
        EMB_CMD_SYS_INFO,
        EMB_CMD_SYS_SCHEMA_PARAM,
        EMB_CMD_SYS_SCHEMA_IO,
        EMB_CMD_SYS_REBOOT,
        EMB_CMD_PARAM_LIST,
        EMB_CMD_PARAM_GET,
        EMB_CMD_PARAM_SET,
        EMB_CMD_PARAM_SAVE,
        EMB_CMD_IO_READ,
        EMB_CMD_IO_WRITE,
        EMB_CMD_LOG_DRAIN,
        EMB_CMD_SYS_ECHO,
    };
}

bool CommandPolicy::check_token(const std::string& provided) const {
    if (auth_token_.empty()) return true;
    return provided == auth_token_;
}

bool CommandPolicy::check_cmd(uint16_t cmd, size_t payload_len, std::string& reason) const {
    if (payload_len > EMB_MAX_PAYLOAD) {
        reason = "payload exceeds EMB_MAX_PAYLOAD";
        return false;
    }
    if (allowed_cmds_.find(cmd) == allowed_cmds_.end()) {
        if (!allow_raw_cmd_) {
            reason = "command not in allowlist";
            return false;
        }
    }
    return true;
}

}  // namespace gw
