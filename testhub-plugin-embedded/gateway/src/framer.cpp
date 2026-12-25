#include "gw/framer.hpp"

namespace gw {

std::vector<uint8_t> FrameCodec::encode(
    uint8_t type,
    uint16_t seq,
    uint16_t cmd,
    const std::vector<uint8_t>& payload
) {
    return encode(type, seq, cmd, payload.data(), payload.size());
}

std::vector<uint8_t> FrameCodec::encode(
    uint8_t type,
    uint16_t seq,
    uint16_t cmd,
    const uint8_t* payload,
    size_t len
) {
    if (len > EMB_MAX_PAYLOAD) return {};
    std::vector<uint8_t> out(EMB_HEADER_SIZE + len + EMB_CRC_SIZE);
    size_t n = emb_encode_frame(type, seq, cmd, payload, static_cast<uint16_t>(len), out.data(), out.size());
    out.resize(n);
    return out;
}

void FrameCodec::reset() {
    state_ = State::Magic0;
    crc_calc_ = 0xFFFFu;
    pos_ = 0;
    payload_len_ = 0;
    payload_buf_.clear();
}

std::vector<DecodedFrame> FrameCodec::feed(const uint8_t* data, size_t len) {
    std::vector<DecodedFrame> frames;
    for (size_t i = 0; i < len; ++i) {
        uint8_t b = data[i];
        switch (state_) {
            case State::Magic0:
                if (b == EMB_MAGIC_0) {
                    state_ = State::Magic1;
                } else {
                    stats_.resync_bytes++;
                }
                break;

            case State::Magic1:
                if (b == EMB_MAGIC_1) {
                    state_ = State::Header;
                    crc_calc_ = 0xFFFFu;
                    pos_ = 0;
                } else if (b == EMB_MAGIC_0) {
                    stats_.resync_bytes++;
                } else {
                    stats_.resync_bytes += 2;
                    state_ = State::Magic0;
                }
                break;

            case State::Header:
                hdr_[pos_++] = b;
                crc_calc_ = emb_crc16_update(crc_calc_, b);
                if (pos_ == EMB_HEADER_SIZE - 2u) {
                    uint8_t ver = hdr_[0];
                    uint16_t plen = emb_read_u16le(hdr_ + 6);
                    if (ver != EMB_PROTO_VERSION || plen > EMB_MAX_PAYLOAD) {
                        stats_.crc_errors++;
                        stats_.resync_bytes += EMB_HEADER_SIZE;
                        state_ = State::Magic0;
                        break;
                    }
                    payload_len_ = plen;
                    payload_buf_.assign(plen, 0);
                    pos_ = 0;
                    state_ = (plen > 0) ? State::Payload : State::Crc;
                }
                break;

            case State::Payload:
                payload_buf_[pos_++] = b;
                crc_calc_ = emb_crc16_update(crc_calc_, b);
                if (pos_ == payload_len_) {
                    pos_ = 0;
                    state_ = State::Crc;
                }
                break;

            case State::Crc:
                crc_[pos_++] = b;
                if (pos_ == EMB_CRC_SIZE) {
                    uint16_t expected = emb_read_u16le(crc_);
                    state_ = State::Magic0;
                    pos_ = 0;
                    if (crc_calc_ == expected) {
                        DecodedFrame f;
                        f.version = hdr_[0];
                        f.type = hdr_[1];
                        f.seq = emb_read_u16le(hdr_ + 2);
                        f.cmd = emb_read_u16le(hdr_ + 4);
                        f.payload = std::move(payload_buf_);
                        payload_buf_.clear();
                        stats_.rx_frames++;
                        frames.push_back(std::move(f));
                    } else {
                        stats_.crc_errors++;
                    }
                }
                break;
        }
    }
    return frames;
}

}  // namespace gw
