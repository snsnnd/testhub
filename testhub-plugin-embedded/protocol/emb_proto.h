#ifndef EMB_PROTO_H
#define EMB_PROTO_H

/*
 * TestHub Minimal Embedded Wire Protocol (v2 — Pure Binary)
 *
 * Frame layout (Little-Endian):
 *   [0..1]   Magic      : 0x54 0x48 ('T', 'H')
 *   [2]      Version    : 0x02
 *   [3]      Type       : 0x01=REQ, 0x02=RSP, 0x03=EVT
 *   [4..5]   Seq        : uint16 request/response correlation id (0 for unsolicited EVT)
 *   [6..7]   CmdID      : uint16 command or event id
 *   [8..9]   PayloadLen : uint16 byte length of pure binary payload (0..EMB_MAX_PAYLOAD)
 *   [10..]   Payload    : Little-Endian packed binary bytes (NO JSON, NO heap)
 *   [end-2]  CRC16      : uint16 CRC16-CCITT (poly 0x1021, init 0xFFFF) over bytes [2 .. 10+len-1]
 *
 * Default sizing targets STM32F103C8T6 (20 KB RAM / 64 KB Flash).
 * Override EMB_MAX_PAYLOAD at compile time if your platform needs larger frames.
 */

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define EMB_MAGIC_0       ((uint8_t)0x54u) /* 'T' */
#define EMB_MAGIC_1       ((uint8_t)0x48u) /* 'H' */
#define EMB_PROTO_VERSION ((uint8_t)0x02u)

#define EMB_HEADER_SIZE   10u
#define EMB_CRC_SIZE      2u
#define EMB_MIN_FRAME     (EMB_HEADER_SIZE + EMB_CRC_SIZE)

#ifndef EMB_MAX_PAYLOAD
#define EMB_MAX_PAYLOAD   256u
#endif

#define EMB_MAX_FRAME     (EMB_HEADER_SIZE + EMB_MAX_PAYLOAD + EMB_CRC_SIZE)

/* Frame types */
typedef enum emb_frame_type {
    EMB_TYPE_REQ = 0x01u,
    EMB_TYPE_RSP = 0x02u,
    EMB_TYPE_EVT = 0x03u
} emb_frame_type_t;

/* Command / Event IDs */
typedef enum emb_cmd_id {
    EMB_CMD_SYS_PING         = 0x0001u,
    EMB_CMD_SYS_INFO         = 0x0002u,
    EMB_CMD_SYS_SCHEMA_PARAM = 0x0003u,
    EMB_CMD_SYS_REBOOT       = 0x0004u,
    EMB_CMD_SYS_SCHEMA_IO    = 0x0005u,

    EMB_CMD_PARAM_LIST       = 0x0010u,
    EMB_CMD_PARAM_GET        = 0x0011u,
    EMB_CMD_PARAM_SET        = 0x0012u,
    EMB_CMD_PARAM_SAVE       = 0x0013u,

    EMB_CMD_IO_READ          = 0x0020u,
    EMB_CMD_IO_WRITE         = 0x0021u,

    EMB_CMD_LOG_DRAIN        = 0x0030u,
    EMB_CMD_SYS_ECHO         = 0x0040u,

    EMB_EVT_LOG              = 0x0100u
} emb_cmd_id_t;

/* Status byte (first byte of every RSP payload) */
typedef enum emb_status {
    EMB_ST_OK           = 0u,
    EMB_ST_BAD_PARAM    = 1u,
    EMB_ST_NOT_FOUND    = 2u,
    EMB_ST_DENIED       = 3u,
    EMB_ST_READ_ONLY    = 4u,
    EMB_ST_OUT_OF_RANGE = 5u,
    EMB_ST_INTERNAL_ERR = 6u,
    EMB_ST_BUSY         = 7u
} emb_status_t;

/* Parameter value types */
typedef enum emb_val_type {
    EMB_VT_INT    = 0u,
    EMB_VT_FLOAT  = 1u,  /* Wire value is int32 scaled by `scale` (zero printf/%f on MCU) */
    EMB_VT_BOOL   = 2u,
    EMB_VT_STRING = 3u,
    EMB_VT_FIXED  = 4u   /* Fixed-point int32 scaled by `scale` */
} emb_val_type_t;

/* IO channel kinds */
typedef enum emb_io_kind {
    EMB_IO_GPIO = 0u,
    EMB_IO_PWM  = 1u,
    EMB_IO_ADC  = 2u
} emb_io_kind_t;

/* Log levels */
typedef enum emb_log_level {
    EMB_LOG_DEBUG = 0u,
    EMB_LOG_INFO  = 1u,
    EMB_LOG_WARN  = 2u,
    EMB_LOG_ERROR = 3u
} emb_log_level_t;

/* Schema entry flags */
#define EMB_FLAG_READONLY ((uint8_t)0x01u)

typedef struct emb_frame {
    uint8_t  version;
    uint8_t  type;
    uint16_t seq;
    uint16_t cmd;
    uint16_t payload_len;
    uint8_t  payload[EMB_MAX_PAYLOAD];
} emb_frame_t;

/* ---- Strict Little-Endian serialization helpers (zero unaligned casts) ---- */

static inline uint16_t emb_read_u16le(const uint8_t* p) {
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

static inline void emb_write_u16le(uint8_t* p, uint16_t v) {
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8) & 0xFFu);
}

static inline uint32_t emb_read_u32le(const uint8_t* p) {
    return (uint32_t)p[0]
        | ((uint32_t)p[1] << 8)
        | ((uint32_t)p[2] << 16)
        | ((uint32_t)p[3] << 24);
}

static inline void emb_write_u32le(uint8_t* p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8) & 0xFFu);
    p[2] = (uint8_t)((v >> 16) & 0xFFu);
    p[3] = (uint8_t)((v >> 24) & 0xFFu);
}

static inline int32_t emb_read_i32le(const uint8_t* p) {
    return (int32_t)emb_read_u32le(p);
}

static inline void emb_write_i32le(uint8_t* p, int32_t v) {
    emb_write_u32le(p, (uint32_t)v);
}

/* ---- Incremental CRC16-CCITT (zero extra buffer needed) ---- */

static inline uint16_t emb_crc16_update(uint16_t crc, uint8_t byte) {
    crc ^= (uint16_t)((uint16_t)byte << 8);
    for (int b = 0; b < 8; ++b) {
        if (crc & 0x8000u) {
            crc = (uint16_t)((crc << 1) ^ 0x1021u);
        } else {
            crc = (uint16_t)(crc << 1);
        }
    }
    return crc;
}

static inline uint16_t emb_crc16_ccitt(const uint8_t* data, size_t len) {
    uint16_t crc = 0xFFFFu;
    for (size_t i = 0; i < len; ++i) {
        crc = emb_crc16_update(crc, data[i]);
    }
    return crc;
}

/* Returns encoded byte length, or 0 on invalid arguments/overflow. */
static inline size_t emb_encode_frame(
    uint8_t type,
    uint16_t seq,
    uint16_t cmd,
    const uint8_t* payload,
    uint16_t payload_len,
    uint8_t* out_buf,
    size_t out_cap
) {
    if (!out_buf || payload_len > EMB_MAX_PAYLOAD) {
        return 0;
    }
    size_t total = EMB_HEADER_SIZE + (size_t)payload_len + EMB_CRC_SIZE;
    if (out_cap < total) {
        return 0;
    }
    out_buf[0] = EMB_MAGIC_0;
    out_buf[1] = EMB_MAGIC_1;
    out_buf[2] = EMB_PROTO_VERSION;
    out_buf[3] = type;
    emb_write_u16le(out_buf + 4, seq);
    emb_write_u16le(out_buf + 6, cmd);
    emb_write_u16le(out_buf + 8, payload_len);
    for (uint16_t i = 0; i < payload_len; ++i) {
        out_buf[EMB_HEADER_SIZE + i] = payload[i];
    }
    uint16_t crc = emb_crc16_ccitt(out_buf + 2, (size_t)(EMB_HEADER_SIZE - 2u) + payload_len);
    emb_write_u16le(out_buf + EMB_HEADER_SIZE + payload_len, crc);
    return total;
}

#ifdef __cplusplus
}
#endif

#endif /* EMB_PROTO_H */
