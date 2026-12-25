#pragma once

#include <cstdint>
#include <string>
#include <vector>

#include "emb_proto.h"

namespace gw {

struct FramerStats {
    uint64_t rx_frames = 0;
    uint64_t tx_frames = 0;
    uint64_t crc_errors = 0;
    uint64_t resync_bytes = 0;
};

struct DecodedFrame {
    uint8_t version = EMB_PROTO_VERSION;
    uint8_t type = 0;
    uint16_t seq = 0;
    uint16_t cmd = 0;
    std::vector<uint8_t> payload;  // Pure binary TH v2 payload
};

/* Layer 2: Streaming Binary Framer (incremental CRC16, sticky/split/noise safe). */
class FrameCodec {
public:
    static std::vector<uint8_t> encode(
        uint8_t type,
        uint16_t seq,
        uint16_t cmd,
        const std::vector<uint8_t>& payload
    );
    static std::vector<uint8_t> encode(
        uint8_t type,
        uint16_t seq,
        uint16_t cmd,
        const uint8_t* payload = nullptr,
        size_t len = 0
    );

    std::vector<DecodedFrame> feed(const uint8_t* data, size_t len);

    void reset();
    FramerStats stats() const { return stats_; }
    void add_tx_frame() { stats_.tx_frames++; }

private:
    enum class State { Magic0, Magic1, Header, Payload, Crc };
    State state_ = State::Magic0;
    uint8_t hdr_[EMB_HEADER_SIZE - 2u]{};
    uint8_t crc_[EMB_CRC_SIZE]{};
    uint16_t crc_calc_ = 0xFFFFu;
    size_t pos_ = 0;
    uint16_t payload_len_ = 0;
    std::vector<uint8_t> payload_buf_;
    FramerStats stats_{};
};

}  // namespace gw
