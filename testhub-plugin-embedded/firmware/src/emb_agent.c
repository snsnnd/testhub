#include "emb_agent.h"

#include <string.h>

static uint32_t get_now_ms(const emb_agent_t* a) {
    return a->hal.now_ms ? a->hal.now_ms(a->hal.user_ctx) : 0u;
}

static size_t put_str(uint8_t* dst, size_t cap, size_t pos, const char* s) {
    if (pos >= cap) return pos;
    size_t max_len = cap - pos - 1u;
    if (max_len > 255u) max_len = 255u;
    size_t len = s ? strlen(s) : 0u;
    if (len > max_len) len = max_len;
    dst[pos++] = (uint8_t)len;
    if (len > 0u) {
        memcpy(dst + pos, s, len);
        pos += len;
    }
    return pos;
}

static void send_rsp(emb_agent_t* a, uint16_t seq, uint16_t cmd, const uint8_t* payload, uint16_t plen) {
    uint8_t tx[EMB_MAX_FRAME];
    size_t total = emb_encode_frame(EMB_TYPE_RSP, seq, cmd, payload, plen, tx, sizeof(tx));
    if (total > 0u && a->hal.send_bytes) {
        a->hal.send_bytes(a->hal.user_ctx, tx, total);
        a->tx_frames++;
    }
}

static void send_status(emb_agent_t* a, uint16_t seq, uint16_t cmd, uint8_t status) {
    send_rsp(a, seq, cmd, &status, 1u);
}

static int32_t float_to_raw(float v, int32_t scale) {
    float s = (float)(scale > 0 ? scale : 1);
    float x = v * s;
    return (int32_t)(x >= 0.0f ? (x + 0.5f) : (x - 0.5f));
}

static float raw_to_float(int32_t raw, int32_t scale) {
    float s = (float)(scale > 0 ? scale : 1);
    return (float)raw / s;
}

static emb_param_entry_t* find_param_by_id(emb_agent_t* a, uint16_t id) {
    for (uint8_t i = 0; i < a->param_count; ++i) {
        if (a->params[i].id == id) return &a->params[i];
    }
    return NULL;
}

static emb_io_entry_t* find_io_by_id(emb_agent_t* a, uint16_t id) {
    for (uint8_t i = 0; i < a->io_count; ++i) {
        if (a->ios[i].id == id) return &a->ios[i];
    }
    return NULL;
}

static int add_param_slot(
    emb_agent_t* a,
    uint16_t id,
    uint8_t type,
    const char* name,
    const char* component,
    const char* description,
    uint8_t readonly,
    int32_t scale,
    void* ptr,
    int32_t def_raw,
    int32_t min_raw,
    int32_t max_raw,
    emb_param_changed_fn on_change,
    void* user_ctx
) {
    if (!a || !name || !ptr || a->param_count >= EMB_AGENT_MAX_PARAMS) return -1;
    if (find_param_by_id(a, id) != NULL) return -1;
    emb_param_entry_t* p = &a->params[a->param_count++];
    memset(p, 0, sizeof(*p));
    p->id = id;
    p->type = type;
    p->flags = readonly ? EMB_FLAG_READONLY : 0u;
    p->scale = (scale > 0) ? scale : 1;
    p->min_raw = min_raw;
    p->max_raw = max_raw;
    p->def_raw = def_raw;
    p->name = name;
    p->component = component ? component : "sys";
    p->description = description ? description : "";
    p->ptr = ptr;
    p->on_change = on_change;
    p->user_ctx = user_ctx;
    return 0;
}

void emb_agent_init(
    emb_agent_t* agent,
    const emb_hal_t* hal,
    const char* model,
    const char* fw_version,
    const char* hw_rev,
    const char* serial
) {
    memset(agent, 0, sizeof(*agent));
    if (hal) agent->hal = *hal;
    agent->model = model ? model : "GENERIC-MCU";
    agent->fw_version = fw_version ? fw_version : "0.2.0";
    agent->hw_rev = hw_rev ? hw_rev : "revA";
    agent->serial = serial ? serial : "SN-0001";
    agent->boot_ms = get_now_ms(agent);
    agent->rx_crc_calc = 0xFFFFu;
}

int emb_agent_bind_int(
    emb_agent_t* a, uint16_t id, const char* name, const char* comp, const char* desc,
    uint8_t ro, int32_t* ptr, int32_t def_val, int32_t min_val, int32_t max_val,
    emb_param_changed_fn on_change, void* user_ctx
) {
    int rc = add_param_slot(a, id, EMB_VT_INT, name, comp, desc, ro, 1, ptr, def_val, min_val, max_val, on_change, user_ctx);
    if (rc == 0) *ptr = def_val;
    return rc;
}

int emb_agent_bind_fixed(
    emb_agent_t* a, uint16_t id, const char* name, const char* comp, const char* desc,
    uint8_t ro, int32_t scale, int32_t* ptr, int32_t def_raw, int32_t min_raw, int32_t max_raw,
    emb_param_changed_fn on_change, void* user_ctx
) {
    int rc = add_param_slot(a, id, EMB_VT_FIXED, name, comp, desc, ro, scale, ptr, def_raw, min_raw, max_raw, on_change, user_ctx);
    if (rc == 0) *ptr = def_raw;
    return rc;
}

int emb_agent_bind_float(
    emb_agent_t* a, uint16_t id, const char* name, const char* comp, const char* desc,
    uint8_t ro, int32_t scale, float* ptr, float def_val, float min_val, float max_val,
    emb_param_changed_fn on_change, void* user_ctx
) {
    int32_t s = (scale > 0) ? scale : 1000;
    int rc = add_param_slot(
        a, id, EMB_VT_FLOAT, name, comp, desc, ro, s, ptr,
        float_to_raw(def_val, s), float_to_raw(min_val, s), float_to_raw(max_val, s),
        on_change, user_ctx
    );
    if (rc == 0) *ptr = def_val;
    return rc;
}

int emb_agent_bind_bool(
    emb_agent_t* a, uint16_t id, const char* name, const char* comp, const char* desc,
    uint8_t ro, uint8_t* ptr, uint8_t def_val,
    emb_param_changed_fn on_change, void* user_ctx
) {
    uint8_t b = def_val ? 1u : 0u;
    int rc = add_param_slot(a, id, EMB_VT_BOOL, name, comp, desc, ro, 1, ptr, (int32_t)b, 0, 1, on_change, user_ctx);
    if (rc == 0) *ptr = b;
    return rc;
}

int emb_agent_bind_string(
    emb_agent_t* a, uint16_t id, const char* name, const char* comp, const char* desc,
    uint8_t ro, char* buf, uint8_t buf_cap, const char* def_val,
    emb_param_changed_fn on_change, void* user_ctx
) {
    if (!buf || buf_cap < 2u) return -1;
    int rc = add_param_slot(a, id, EMB_VT_STRING, name, comp, desc, ro, 0, buf, 0, 0, (int32_t)(buf_cap - 1u), on_change, user_ctx);
    if (rc == 0) {
        emb_param_entry_t* p = &a->params[a->param_count - 1u];
        p->str_cap = buf_cap;
        p->str_def = def_val ? def_val : "";
        size_t n = strlen(p->str_def);
        if (n >= buf_cap) n = (size_t)(buf_cap - 1u);
        memcpy(buf, p->str_def, n);
        buf[n] = '\0';
    }
    return rc;
}

int emb_agent_bind_io(
    emb_agent_t* a, uint16_t id, const char* name, uint8_t kind, const char* desc,
    uint8_t ro, int32_t scale, int32_t min_raw, int32_t max_raw,
    emb_io_read_fn read_fn, emb_io_write_fn write_fn, void* user_ctx
) {
    if (!a || !name || a->io_count >= EMB_AGENT_MAX_IOS) return -1;
    if (find_io_by_id(a, id) != NULL) return -1;
    emb_io_entry_t* io = &a->ios[a->io_count++];
    io->id = id;
    io->kind = kind;
    io->flags = ro ? EMB_FLAG_READONLY : 0u;
    io->scale = (scale > 0) ? scale : 1;
    io->min_raw = min_raw;
    io->max_raw = max_raw;
    io->name = name;
    io->description = desc ? desc : "";
    io->read_fn = read_fn;
    io->write_fn = write_fn;
    io->user_ctx = user_ctx;
    return 0;
}

static uint8_t encode_param_value(const emb_param_entry_t* p, uint8_t* dst, size_t cap) {
    if (p->type == EMB_VT_STRING) {
        const char* s = (const char*)p->ptr;
        size_t n = s ? strlen(s) : 0u;
        if (n > cap) n = cap;
        if (n > 255u) n = 255u;
        if (n > 0u) memcpy(dst, s, n);
        return (uint8_t)n;
    }
    if (cap < 4u) return 0u;
    int32_t raw = 0;
    if (p->type == EMB_VT_INT || p->type == EMB_VT_FIXED) {
        raw = *(const int32_t*)p->ptr;
    } else if (p->type == EMB_VT_FLOAT) {
        raw = float_to_raw(*(const float*)p->ptr, p->scale);
    } else if (p->type == EMB_VT_BOOL) {
        raw = (*(const uint8_t*)p->ptr) ? 1 : 0;
    }
    emb_write_i32le(dst, raw);
    return 4u;
}

static size_t encode_log_item(const emb_log_item_t* it, uint8_t* dst, size_t cap) {
    size_t mlen = strlen(it->msg);
    size_t need = 16u + mlen; /* 4+4+1+2+4+1 = 16 */
    if (need > cap) {
        if (cap < 16u) return 0u;
        mlen = cap - 16u;
        need = 16u + mlen;
    }
    emb_write_u32le(dst + 0, it->seq);
    emb_write_u32le(dst + 4, it->ts_ms);
    dst[8] = it->level;
    emb_write_u16le(dst + 9, it->code);
    emb_write_i32le(dst + 11, it->arg);
    dst[15] = (uint8_t)mlen;
    if (mlen > 0u) memcpy(dst + 16, it->msg, mlen);
    return need;
}

void emb_agent_push_log(
    emb_agent_t* a, uint8_t level, uint16_t code, int32_t arg, const char* msg, int emit_event
) {
    uint8_t idx = (uint8_t)((a->log_head + a->log_count) % EMB_AGENT_LOG_CAP);
    if (a->log_count == EMB_AGENT_LOG_CAP) {
        idx = a->log_head;
        a->log_head = (uint8_t)((a->log_head + 1u) % EMB_AGENT_LOG_CAP);
    } else {
        a->log_count++;
    }
    emb_log_item_t* it = &a->logs[idx];
    it->seq = ++a->log_seq;
    it->ts_ms = get_now_ms(a);
    it->level = level;
    it->code = code;
    it->arg = arg;
    size_t mlen = msg ? strlen(msg) : 0u;
    if (mlen >= EMB_AGENT_LOG_LEN) mlen = EMB_AGENT_LOG_LEN - 1u;
    if (mlen > 0u) memcpy(it->msg, msg, mlen);
    it->msg[mlen] = '\0';

    if (emit_event && a->hal.send_bytes) {
        uint8_t payload[EMB_MAX_PAYLOAD];
        size_t plen = encode_log_item(it, payload, sizeof(payload));
        uint8_t tx[EMB_MAX_FRAME];
        size_t total = emb_encode_frame(EMB_TYPE_EVT, 0u, EMB_EVT_LOG, payload, (uint16_t)plen, tx, sizeof(tx));
        if (total > 0u) {
            a->hal.send_bytes(a->hal.user_ctx, tx, total);
            a->tx_frames++;
        }
    }
}

/* ---- Binary Command Handlers ---- */

static void handle_sys_ping(emb_agent_t* a, uint16_t seq) {
    uint8_t out[11];
    out[0] = EMB_ST_OK;
    emb_write_u32le(out + 1, get_now_ms(a) - a->boot_ms);
    emb_write_u32le(out + 5, a->rx_frames);
    emb_write_u16le(out + 9, a->crc_errors);
    send_rsp(a, seq, EMB_CMD_SYS_PING, out, sizeof(out));
}

static void handle_sys_info(emb_agent_t* a, uint16_t seq) {
    uint8_t out[EMB_MAX_PAYLOAD];
    out[0] = EMB_ST_OK;
    out[1] = EMB_PROTO_VERSION;
    out[2] = a->param_count;
    out[3] = a->io_count;
    emb_write_u32le(out + 4, get_now_ms(a) - a->boot_ms);
    emb_write_u16le(out + 8, a->reboot_count);
    emb_write_u16le(out + 10, a->save_count);
    size_t pos = 12u;
    pos = put_str(out, sizeof(out), pos, a->model);
    pos = put_str(out, sizeof(out), pos, a->fw_version);
    pos = put_str(out, sizeof(out), pos, a->hw_rev);
    pos = put_str(out, sizeof(out), pos, a->serial);
    send_rsp(a, seq, EMB_CMD_SYS_INFO, out, (uint16_t)pos);
}

static void handle_schema_param(emb_agent_t* a, uint16_t seq, const uint8_t* body, uint16_t len) {
    if (len < 1u) {
        send_status(a, seq, EMB_CMD_SYS_SCHEMA_PARAM, EMB_ST_BAD_PARAM);
        return;
    }
    uint8_t idx = body[0];
    if (idx >= a->param_count) {
        send_status(a, seq, EMB_CMD_SYS_SCHEMA_PARAM, EMB_ST_NOT_FOUND);
        return;
    }
    const emb_param_entry_t* p = &a->params[idx];
    uint8_t out[EMB_MAX_PAYLOAD];
    out[0] = EMB_ST_OK;
    out[1] = a->param_count;
    out[2] = idx;
    emb_write_u16le(out + 3, p->id);
    out[5] = p->type;
    out[6] = p->flags;
    emb_write_i32le(out + 7, p->scale);
    emb_write_i32le(out + 11, p->min_raw);
    emb_write_i32le(out + 15, p->max_raw);
    emb_write_i32le(out + 19, p->def_raw);
    size_t pos = 23u;
    pos = put_str(out, sizeof(out), pos, p->name);
    pos = put_str(out, sizeof(out), pos, p->component);
    pos = put_str(out, sizeof(out), pos, p->description);
    send_rsp(a, seq, EMB_CMD_SYS_SCHEMA_PARAM, out, (uint16_t)pos);
}

static void handle_schema_io(emb_agent_t* a, uint16_t seq, const uint8_t* body, uint16_t len) {
    if (len < 1u) {
        send_status(a, seq, EMB_CMD_SYS_SCHEMA_IO, EMB_ST_BAD_PARAM);
        return;
    }
    uint8_t idx = body[0];
    if (idx >= a->io_count) {
        send_status(a, seq, EMB_CMD_SYS_SCHEMA_IO, EMB_ST_NOT_FOUND);
        return;
    }
    const emb_io_entry_t* io = &a->ios[idx];
    uint8_t out[EMB_MAX_PAYLOAD];
    out[0] = EMB_ST_OK;
    out[1] = a->io_count;
    out[2] = idx;
    emb_write_u16le(out + 3, io->id);
    out[5] = io->kind;
    out[6] = io->flags;
    emb_write_i32le(out + 7, io->scale);
    emb_write_i32le(out + 11, io->min_raw);
    emb_write_i32le(out + 15, io->max_raw);
    size_t pos = 19u;
    pos = put_str(out, sizeof(out), pos, io->name);
    pos = put_str(out, sizeof(out), pos, io->description);
    send_rsp(a, seq, EMB_CMD_SYS_SCHEMA_IO, out, (uint16_t)pos);
}

static void handle_param_list(emb_agent_t* a, uint16_t seq, const uint8_t* body, uint16_t len) {
    uint8_t start = (len >= 1u) ? body[0] : 0u;
    uint8_t out[EMB_MAX_PAYLOAD];
    out[0] = EMB_ST_OK;
    out[1] = a->param_count;
    out[2] = start;
    out[3] = 0u;
    size_t pos = 4u;
    uint8_t count = 0u;
    for (uint8_t i = start; i < a->param_count; ++i) {
        const emb_param_entry_t* p = &a->params[i];
        uint8_t vbuf[64];
        uint8_t vlen = encode_param_value(p, vbuf, sizeof(vbuf));
        if (pos + 4u + vlen > sizeof(out)) break;
        emb_write_u16le(out + pos, p->id);
        out[pos + 2u] = p->type;
        out[pos + 3u] = vlen;
        if (vlen > 0u) memcpy(out + pos + 4u, vbuf, vlen);
        pos += 4u + vlen;
        count++;
    }
    out[3] = count;
    send_rsp(a, seq, EMB_CMD_PARAM_LIST, out, (uint16_t)pos);
}

static void handle_param_get(emb_agent_t* a, uint16_t seq, const uint8_t* body, uint16_t len) {
    if (len < 2u) {
        send_status(a, seq, EMB_CMD_PARAM_GET, EMB_ST_BAD_PARAM);
        return;
    }
    uint16_t id = emb_read_u16le(body);
    emb_param_entry_t* p = find_param_by_id(a, id);
    if (!p) {
        send_status(a, seq, EMB_CMD_PARAM_GET, EMB_ST_NOT_FOUND);
        return;
    }
    uint8_t out[EMB_MAX_PAYLOAD];
    out[0] = EMB_ST_OK;
    emb_write_u16le(out + 1, p->id);
    out[3] = p->type;
    out[4] = p->flags;
    uint8_t vlen = encode_param_value(p, out + 6, sizeof(out) - 6u);
    out[5] = vlen;
    send_rsp(a, seq, EMB_CMD_PARAM_GET, out, (uint16_t)(6u + vlen));
}

static void handle_param_set(emb_agent_t* a, uint16_t seq, const uint8_t* body, uint16_t len) {
    if (len < 4u) {
        send_status(a, seq, EMB_CMD_PARAM_SET, EMB_ST_BAD_PARAM);
        return;
    }
    uint16_t id = emb_read_u16le(body);
    uint8_t vtype = body[2];
    uint8_t vlen = body[3];
    if ((size_t)(4u + vlen) > len) {
        send_status(a, seq, EMB_CMD_PARAM_SET, EMB_ST_BAD_PARAM);
        return;
    }
    emb_param_entry_t* p = find_param_by_id(a, id);
    if (!p) {
        send_status(a, seq, EMB_CMD_PARAM_SET, EMB_ST_NOT_FOUND);
        return;
    }
    if (p->flags & EMB_FLAG_READONLY) {
        emb_agent_push_log(a, EMB_LOG_WARN, EMB_ST_READ_ONLY, (int32_t)id, "readonly param rejected", 1);
        send_status(a, seq, EMB_CMD_PARAM_SET, EMB_ST_READ_ONLY);
        return;
    }
    if (vtype != p->type) {
        send_status(a, seq, EMB_CMD_PARAM_SET, EMB_ST_BAD_PARAM);
        return;
    }

    int32_t raw_cb = 0;
    if (p->type == EMB_VT_STRING) {
        if (vlen >= p->str_cap) {
            send_status(a, seq, EMB_CMD_PARAM_SET, EMB_ST_OUT_OF_RANGE);
            return;
        }
        char* s = (char*)p->ptr;
        if (vlen > 0u) memcpy(s, body + 4, vlen);
        s[vlen] = '\0';
        raw_cb = (int32_t)vlen;
    } else {
        if (vlen != 4u) {
            send_status(a, seq, EMB_CMD_PARAM_SET, EMB_ST_BAD_PARAM);
            return;
        }
        int32_t raw = emb_read_i32le(body + 4);
        if (raw < p->min_raw || raw > p->max_raw) {
            emb_agent_push_log(a, EMB_LOG_WARN, EMB_ST_OUT_OF_RANGE, raw, "param out of range", 1);
            send_status(a, seq, EMB_CMD_PARAM_SET, EMB_ST_OUT_OF_RANGE);
            return;
        }
        if (p->type == EMB_VT_INT || p->type == EMB_VT_FIXED) {
            *(int32_t*)p->ptr = raw;
        } else if (p->type == EMB_VT_FLOAT) {
            *(float*)p->ptr = raw_to_float(raw, p->scale);
        } else if (p->type == EMB_VT_BOOL) {
            *(uint8_t*)p->ptr = raw ? 1u : 0u;
        }
        raw_cb = raw;
    }

    if (p->on_change) p->on_change(p->user_ctx, p->id, raw_cb);
    emb_agent_push_log(a, EMB_LOG_INFO, 0u, (int32_t)p->id, "param updated", 1);

    uint8_t out[EMB_MAX_PAYLOAD];
    out[0] = EMB_ST_OK;
    emb_write_u16le(out + 1, p->id);
    out[3] = p->type;
    uint8_t out_len = encode_param_value(p, out + 5, sizeof(out) - 5u);
    out[4] = out_len;
    send_rsp(a, seq, EMB_CMD_PARAM_SET, out, (uint16_t)(5u + out_len));
}

static void handle_param_save(emb_agent_t* a, uint16_t seq) {
    int rc = 0;
    if (a->hal.save_nv) {
        rc = a->hal.save_nv(a->hal.user_ctx, a->params, a->param_count);
    }
    if (rc != 0) {
        send_status(a, seq, EMB_CMD_PARAM_SAVE, EMB_ST_INTERNAL_ERR);
        return;
    }
    a->save_count++;
    emb_agent_push_log(a, EMB_LOG_INFO, 0u, (int32_t)a->save_count, "nv saved", 1);
    uint8_t out[3];
    out[0] = EMB_ST_OK;
    emb_write_u16le(out + 1, a->save_count);
    send_rsp(a, seq, EMB_CMD_PARAM_SAVE, out, sizeof(out));
}

static void handle_io_read(emb_agent_t* a, uint16_t seq, const uint8_t* body, uint16_t len) {
    if (len < 2u) {
        send_status(a, seq, EMB_CMD_IO_READ, EMB_ST_BAD_PARAM);
        return;
    }
    uint16_t id = emb_read_u16le(body);
    emb_io_entry_t* io = find_io_by_id(a, id);
    if (!io) {
        send_status(a, seq, EMB_CMD_IO_READ, EMB_ST_NOT_FOUND);
        return;
    }
    int32_t raw = io->read_fn ? io->read_fn(io->user_ctx, io->id) : 0;
    uint8_t out[9];
    out[0] = EMB_ST_OK;
    emb_write_u16le(out + 1, io->id);
    out[3] = io->kind;
    out[4] = io->flags;
    emb_write_i32le(out + 5, raw);
    send_rsp(a, seq, EMB_CMD_IO_READ, out, sizeof(out));
}

static void handle_io_write(emb_agent_t* a, uint16_t seq, const uint8_t* body, uint16_t len) {
    if (len < 6u) {
        send_status(a, seq, EMB_CMD_IO_WRITE, EMB_ST_BAD_PARAM);
        return;
    }
    uint16_t id = emb_read_u16le(body);
    int32_t raw = emb_read_i32le(body + 2);
    emb_io_entry_t* io = find_io_by_id(a, id);
    if (!io) {
        send_status(a, seq, EMB_CMD_IO_WRITE, EMB_ST_NOT_FOUND);
        return;
    }
    if ((io->flags & EMB_FLAG_READONLY) || !io->write_fn) {
        send_status(a, seq, EMB_CMD_IO_WRITE, EMB_ST_READ_ONLY);
        return;
    }
    if (raw < io->min_raw || raw > io->max_raw) {
        send_status(a, seq, EMB_CMD_IO_WRITE, EMB_ST_OUT_OF_RANGE);
        return;
    }
    emb_status_t st = io->write_fn(io->user_ctx, io->id, raw);
    if (st != EMB_ST_OK) {
        send_status(a, seq, EMB_CMD_IO_WRITE, (uint8_t)st);
        return;
    }
    emb_agent_push_log(a, EMB_LOG_INFO, 0u, raw, "io updated", 1);
    uint8_t out[7];
    out[0] = EMB_ST_OK;
    emb_write_u16le(out + 1, io->id);
    emb_write_i32le(out + 3, raw);
    send_rsp(a, seq, EMB_CMD_IO_WRITE, out, sizeof(out));
}

static void handle_log_drain(emb_agent_t* a, uint16_t seq) {
    uint8_t out[EMB_MAX_PAYLOAD];
    out[0] = EMB_ST_OK;
    out[1] = 0u; /* remaining */
    out[2] = 0u; /* count */
    size_t pos = 3u;
    uint8_t count = 0u;
    while (a->log_count > 0u) {
        const emb_log_item_t* it = &a->logs[a->log_head];
        size_t need = 16u + strlen(it->msg);
        if (pos + need > sizeof(out)) break;
        pos += encode_log_item(it, out + pos, sizeof(out) - pos);
        a->log_head = (uint8_t)((a->log_head + 1u) % EMB_AGENT_LOG_CAP);
        a->log_count--;
        count++;
    }
    out[1] = a->log_count;
    out[2] = count;
    send_rsp(a, seq, EMB_CMD_LOG_DRAIN, out, (uint16_t)pos);
}

static void handle_sys_reboot(emb_agent_t* a, uint16_t seq) {
    a->reboot_count++;
    a->boot_ms = get_now_ms(a);
    uint8_t out[3];
    out[0] = EMB_ST_OK;
    emb_write_u16le(out + 1, a->reboot_count);
    send_rsp(a, seq, EMB_CMD_SYS_REBOOT, out, sizeof(out));
    emb_agent_push_log(a, EMB_LOG_INFO, 0u, (int32_t)a->reboot_count, "reboot done", 1);
    if (a->hal.on_reboot) a->hal.on_reboot(a->hal.user_ctx);
}

static void handle_sys_echo(emb_agent_t* a, uint16_t seq, const uint8_t* body, uint16_t len) {
    uint8_t out[EMB_MAX_PAYLOAD];
    out[0] = EMB_ST_OK;
    uint16_t n = (len <= EMB_MAX_PAYLOAD - 1u) ? len : (uint16_t)(EMB_MAX_PAYLOAD - 1u);
    if (n > 0u) memcpy(out + 1, body, n);
    send_rsp(a, seq, EMB_CMD_SYS_ECHO, out, (uint16_t)(1u + n));
}

void emb_agent_handle_frame(emb_agent_t* a, const emb_frame_t* req) {
    if (!a || !req || req->type != EMB_TYPE_REQ) return;
    a->rx_frames++;
    switch (req->cmd) {
        case EMB_CMD_SYS_PING:         handle_sys_ping(a, req->seq); break;
        case EMB_CMD_SYS_INFO:         handle_sys_info(a, req->seq); break;
        case EMB_CMD_SYS_SCHEMA_PARAM: handle_schema_param(a, req->seq, req->payload, req->payload_len); break;
        case EMB_CMD_SYS_SCHEMA_IO:    handle_schema_io(a, req->seq, req->payload, req->payload_len); break;
        case EMB_CMD_SYS_REBOOT:       handle_sys_reboot(a, req->seq); break;
        case EMB_CMD_PARAM_LIST:       handle_param_list(a, req->seq, req->payload, req->payload_len); break;
        case EMB_CMD_PARAM_GET:        handle_param_get(a, req->seq, req->payload, req->payload_len); break;
        case EMB_CMD_PARAM_SET:        handle_param_set(a, req->seq, req->payload, req->payload_len); break;
        case EMB_CMD_PARAM_SAVE:       handle_param_save(a, req->seq); break;
        case EMB_CMD_IO_READ:          handle_io_read(a, req->seq, req->payload, req->payload_len); break;
        case EMB_CMD_IO_WRITE:         handle_io_write(a, req->seq, req->payload, req->payload_len); break;
        case EMB_CMD_LOG_DRAIN:        handle_log_drain(a, req->seq); break;
        case EMB_CMD_SYS_ECHO:         handle_sys_echo(a, req->seq, req->payload, req->payload_len); break;
        default:                       send_status(a, req->seq, req->cmd, EMB_ST_NOT_FOUND); break;
    }
}

void emb_agent_feed(emb_agent_t* a, const uint8_t* data, size_t len) {
    for (size_t i = 0; i < len; ++i) {
        uint8_t b = data[i];
        switch (a->rx_state) {
            case RX_MAGIC0:
                if (b == EMB_MAGIC_0) a->rx_state = RX_MAGIC1;
                break;
            case RX_MAGIC1:
                if (b == EMB_MAGIC_1) {
                    a->rx_state = RX_HEADER;
                    a->rx_pos = 0u;
                    a->rx_crc_calc = 0xFFFFu;
                } else if (b != EMB_MAGIC_0) {
                    a->rx_state = RX_MAGIC0;
                }
                break;
            case RX_HEADER:
                a->rx_hdr[a->rx_pos++] = b;
                a->rx_crc_calc = emb_crc16_update(a->rx_crc_calc, b);
                if (a->rx_pos == EMB_HEADER_SIZE - 2u) {
                    uint8_t ver = a->rx_hdr[0];
                    uint16_t plen = emb_read_u16le(a->rx_hdr + 6);
                    if (ver != EMB_PROTO_VERSION || plen > EMB_MAX_PAYLOAD) {
                        a->crc_errors++;
                        a->rx_state = RX_MAGIC0;
                        break;
                    }
                    a->rx_frame.version = ver;
                    a->rx_frame.type = a->rx_hdr[1];
                    a->rx_frame.seq = emb_read_u16le(a->rx_hdr + 2);
                    a->rx_frame.cmd = emb_read_u16le(a->rx_hdr + 4);
                    a->rx_frame.payload_len = plen;
                    a->rx_pos = 0u;
                    a->rx_state = (plen > 0u) ? RX_PAYLOAD : RX_CRC;
                }
                break;
            case RX_PAYLOAD:
                a->rx_frame.payload[a->rx_pos++] = b;
                a->rx_crc_calc = emb_crc16_update(a->rx_crc_calc, b);
                if (a->rx_pos == a->rx_frame.payload_len) {
                    a->rx_pos = 0u;
                    a->rx_state = RX_CRC;
                }
                break;
            case RX_CRC:
                a->rx_crc[a->rx_pos++] = b;
                if (a->rx_pos == EMB_CRC_SIZE) {
                    uint16_t expected = emb_read_u16le(a->rx_crc);
                    a->rx_state = RX_MAGIC0;
                    if (a->rx_crc_calc == expected) {
                        emb_agent_handle_frame(a, &a->rx_frame);
                    } else {
                        a->crc_errors++;
                    }
                }
                break;
        }
    }
}
