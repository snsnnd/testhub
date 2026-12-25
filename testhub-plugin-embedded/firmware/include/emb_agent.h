#ifndef EMB_AGENT_H
#define EMB_AGENT_H

/*
 * Portable minimal embedded agent core (C11, TH v2 pure binary).
 * - Zero OS / socket dependency
 * - Zero heap allocation (malloc-free)
 * - Zero JSON parser / snprintf / strtod / %f
 * - Incremental CRC16 decoding (fits comfortably inside STM32F103C8T6 20 KB RAM)
 */

#include <stddef.h>
#include <stdint.h>
#include "emb_proto.h"

#ifdef __cplusplus
extern "C" {
#endif

#ifndef EMB_AGENT_MAX_PARAMS
#define EMB_AGENT_MAX_PARAMS 16u
#endif

#ifndef EMB_AGENT_MAX_IOS
#define EMB_AGENT_MAX_IOS    12u
#endif

#ifndef EMB_AGENT_LOG_CAP
#define EMB_AGENT_LOG_CAP    8u
#endif

#ifndef EMB_AGENT_LOG_LEN
#define EMB_AGENT_LOG_LEN    48u
#endif

struct emb_agent;

typedef void (*emb_param_changed_fn)(void* user_ctx, uint16_t id, int32_t raw_val);
typedef int32_t (*emb_io_read_fn)(void* user_ctx, uint16_t id);
typedef emb_status_t (*emb_io_write_fn)(void* user_ctx, uint16_t id, int32_t raw_val);

typedef struct emb_param_entry {
    uint16_t             id;
    uint8_t              type;        /* emb_val_type_t */
    uint8_t              flags;       /* EMB_FLAG_READONLY */
    int32_t              scale;       /* 1 for int/bool, e.g. 1000 for float/fixed */
    int32_t              min_raw;
    int32_t              max_raw;
    int32_t              def_raw;
    const char*          name;
    const char*          component;
    const char*          description;
    /* Bound user storage (pointer stays owned by application) */
    void*                ptr;
    uint8_t              str_cap;
    const char*          str_def;
    emb_param_changed_fn on_change;
    void*                user_ctx;
} emb_param_entry_t;

typedef struct emb_io_entry {
    uint16_t        id;
    uint8_t         kind;        /* emb_io_kind_t */
    uint8_t         flags;       /* EMB_FLAG_READONLY */
    int32_t         scale;
    int32_t         min_raw;
    int32_t         max_raw;
    const char*     name;
    const char*     description;
    emb_io_read_fn  read_fn;
    emb_io_write_fn write_fn;
    void*           user_ctx;
} emb_io_entry_t;

typedef struct emb_log_item {
    uint32_t seq;
    uint32_t ts_ms;
    uint8_t  level;       /* emb_log_level_t */
    uint16_t code;
    int32_t  arg;
    char     msg[EMB_AGENT_LOG_LEN];
} emb_log_item_t;

typedef struct emb_hal {
    void*    user_ctx;
    uint32_t (*now_ms)(void* user_ctx);
    void     (*send_bytes)(void* user_ctx, const uint8_t* data, size_t len);
    int      (*save_nv)(void* user_ctx, const emb_param_entry_t* params, size_t count);
    void     (*on_reboot)(void* user_ctx);
} emb_hal_t;

typedef enum emb_rx_state {
    RX_MAGIC0 = 0,
    RX_MAGIC1,
    RX_HEADER,
    RX_PAYLOAD,
    RX_CRC
} emb_rx_state_t;

typedef struct emb_agent {
    emb_hal_t         hal;
    const char*       model;
    const char*       fw_version;
    const char*       hw_rev;
    const char*       serial;
    uint32_t          boot_ms;
    uint16_t          reboot_count;
    uint16_t          save_count;

    emb_param_entry_t params[EMB_AGENT_MAX_PARAMS];
    uint8_t           param_count;

    emb_io_entry_t    ios[EMB_AGENT_MAX_IOS];
    uint8_t           io_count;

    emb_log_item_t    logs[EMB_AGENT_LOG_CAP];
    uint8_t           log_head;
    uint8_t           log_count;
    uint32_t          log_seq;

    /* Streaming decoder with incremental CRC16 (zero extra frame buffer on stack) */
    emb_rx_state_t    rx_state;
    uint8_t           rx_hdr[EMB_HEADER_SIZE - 2u];
    uint8_t           rx_crc[EMB_CRC_SIZE];
    uint16_t          rx_crc_calc;
    uint16_t          rx_pos;
    emb_frame_t       rx_frame;
    uint16_t          crc_errors;
    uint32_t          rx_frames;
    uint32_t          tx_frames;
} emb_agent_t;

void emb_agent_init(
    emb_agent_t* agent,
    const emb_hal_t* hal,
    const char* model,
    const char* fw_version,
    const char* hw_rev,
    const char* serial
);

/* ---- Parameter & IO binding API (for STM32 / ESP32 / Linux applications) ---- */

int emb_agent_bind_int(
    emb_agent_t* agent,
    uint16_t id,
    const char* name,
    const char* component,
    const char* description,
    uint8_t readonly,
    int32_t* ptr,
    int32_t def_val,
    int32_t min_val,
    int32_t max_val,
    emb_param_changed_fn on_change,
    void* user_ctx
);

int emb_agent_bind_fixed(
    emb_agent_t* agent,
    uint16_t id,
    const char* name,
    const char* component,
    const char* description,
    uint8_t readonly,
    int32_t scale,
    int32_t* ptr,
    int32_t def_raw,
    int32_t min_raw,
    int32_t max_raw,
    emb_param_changed_fn on_change,
    void* user_ctx
);

int emb_agent_bind_float(
    emb_agent_t* agent,
    uint16_t id,
    const char* name,
    const char* component,
    const char* description,
    uint8_t readonly,
    int32_t scale,
    float* ptr,
    float def_val,
    float min_val,
    float max_val,
    emb_param_changed_fn on_change,
    void* user_ctx
);

int emb_agent_bind_bool(
    emb_agent_t* agent,
    uint16_t id,
    const char* name,
    const char* component,
    const char* description,
    uint8_t readonly,
    uint8_t* ptr,
    uint8_t def_val,
    emb_param_changed_fn on_change,
    void* user_ctx
);

int emb_agent_bind_string(
    emb_agent_t* agent,
    uint16_t id,
    const char* name,
    const char* component,
    const char* description,
    uint8_t readonly,
    char* buf,
    uint8_t buf_cap,
    const char* def_val,
    emb_param_changed_fn on_change,
    void* user_ctx
);

int emb_agent_bind_io(
    emb_agent_t* agent,
    uint16_t id,
    const char* name,
    uint8_t kind,
    const char* description,
    uint8_t readonly,
    int32_t scale,
    int32_t min_raw,
    int32_t max_raw,
    emb_io_read_fn read_fn,
    emb_io_write_fn write_fn,
    void* user_ctx
);

/* Feed raw bytes from UART DMA ring buffer / TCP stream. */
void emb_agent_feed(emb_agent_t* agent, const uint8_t* data, size_t len);

/* Push an async device log into ring buffer and optionally emit EMB_EVT_LOG immediately. */
void emb_agent_push_log(
    emb_agent_t* agent,
    uint8_t level,
    uint16_t code,
    int32_t arg,
    const char* msg,
    int emit_event
);

/* Handle a pre-decoded frame directly (useful for unit tests). */
void emb_agent_handle_frame(emb_agent_t* agent, const emb_frame_t* req);

#ifdef __cplusplus
}
#endif

#endif /* EMB_AGENT_H */
