#pragma once

/*
 * Layer 2b: TH v2 Pure Binary <-> JSON Translator & Schema Cache
 * Keeps MCUs 100% free of JSON/strtod/%f while giving TestHub, Web UI, and AI MCP
 * clean structured JSON over IPC.
 */

#include <cmath>
#include <cstdint>
#include <iomanip>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

#include "emb_proto.h"
#include "gw/mini_json.hpp"

namespace gw::bin {

struct ParamMeta {
    uint16_t id = 0;
    uint8_t type = 0;
    uint8_t flags = 0;
    int32_t scale = 1;
    int32_t min_raw = 0;
    int32_t max_raw = 0;
    int32_t def_raw = 0;
    std::string name;
    std::string component;
    std::string description;
};

struct IoMeta {
    uint16_t id = 0;
    uint8_t kind = 0;
    uint8_t flags = 0;
    int32_t scale = 1;
    int32_t min_raw = 0;
    int32_t max_raw = 0;
    std::string name;
    std::string description;
};

struct DeviceSchema {
    bool loaded = false;
    std::string model;
    std::string fw_version;
    std::vector<ParamMeta> params;
    std::vector<IoMeta> ios;
    std::unordered_map<std::string, size_t> param_by_name;
    std::unordered_map<uint16_t, size_t> param_by_id;
    std::unordered_map<std::string, size_t> io_by_name;
    std::unordered_map<uint16_t, size_t> io_by_id;

    void clear() {
        loaded = false;
        params.clear();
        ios.clear();
        param_by_name.clear();
        param_by_id.clear();
        io_by_name.clear();
        io_by_id.clear();
    }

    void index() {
        param_by_name.clear();
        param_by_id.clear();
        for (size_t i = 0; i < params.size(); ++i) {
            param_by_name[params[i].name] = i;
            param_by_id[params[i].id] = i;
        }
        io_by_name.clear();
        io_by_id.clear();
        for (size_t i = 0; i < ios.size(); ++i) {
            io_by_name[ios[i].name] = i;
            io_by_id[ios[i].id] = i;
        }
    }
};

inline const char* status_text(uint8_t code) {
    switch (code) {
        case EMB_ST_OK:           return "";
        case EMB_ST_BAD_PARAM:    return "bad param";
        case EMB_ST_NOT_FOUND:    return "not found";
        case EMB_ST_DENIED:       return "denied";
        case EMB_ST_READ_ONLY:    return "readonly";
        case EMB_ST_OUT_OF_RANGE: return "value out of range";
        case EMB_ST_INTERNAL_ERR: return "internal error";
        case EMB_ST_BUSY:         return "busy";
        default:                  return "error";
    }
}

inline const char* type_name(uint8_t t) {
    switch (t) {
        case EMB_VT_INT:    return "int";
        case EMB_VT_FLOAT:  return "float";
        case EMB_VT_BOOL:   return "bool";
        case EMB_VT_STRING: return "string";
        case EMB_VT_FIXED:  return "float";
        default:            return "string";
    }
}

inline const char* io_kind_name(uint8_t k) {
    switch (k) {
        case EMB_IO_GPIO: return "gpio";
        case EMB_IO_PWM:  return "pwm";
        case EMB_IO_ADC:  return "adc";
        default:          return "gpio";
    }
}

inline const char* log_level_name(uint8_t lvl) {
    switch (lvl) {
        case EMB_LOG_DEBUG: return "DEBUG";
        case EMB_LOG_INFO:  return "INFO";
        case EMB_LOG_WARN:  return "WARN";
        case EMB_LOG_ERROR: return "ERROR";
        default:            return "INFO";
    }
}

inline bool read_lstr(const std::vector<uint8_t>& buf, size_t& pos, std::string& out) {
    if (pos >= buf.size()) return false;
    uint8_t n = buf[pos++];
    if (pos + n > buf.size()) return false;
    out.assign(reinterpret_cast<const char*>(buf.data() + pos), n);
    pos += n;
    return true;
}

inline std::string status_error_json(uint8_t code) {
    std::ostringstream oss;
    oss << "{\"ok\":false,\"code\":" << static_cast<int>(code)
        << ",\"error\":" << json::quote(status_text(code)) << "}";
    return oss.str();
}

inline std::string format_scaled_value(uint8_t type, int32_t scale, const uint8_t* bytes, size_t len) {
    if (type == EMB_VT_STRING) {
        return json::quote(std::string(reinterpret_cast<const char*>(bytes), len));
    }
    if (len < 4u) return "null";
    int32_t raw = emb_read_i32le(bytes);
    if (type == EMB_VT_BOOL) return raw ? "true" : "false";
    if ((type == EMB_VT_FLOAT || type == EMB_VT_FIXED) && scale > 1) {
        std::ostringstream oss;
        oss << std::setprecision(6) << (static_cast<double>(raw) / static_cast<double>(scale));
        return oss.str();
    }
    return std::to_string(raw);
}

inline std::string format_scaled_raw(uint8_t type, int32_t scale, int32_t raw) {
    if (type == EMB_VT_BOOL) return raw ? "true" : "false";
    if ((type == EMB_VT_FLOAT || type == EMB_VT_FIXED) && scale > 1) {
        std::ostringstream oss;
        oss << std::setprecision(6) << (static_cast<double>(raw) / static_cast<double>(scale));
        return oss.str();
    }
    return std::to_string(raw);
}

inline std::string decode_log_entry(const std::vector<uint8_t>& buf, size_t& pos) {
    if (pos + 16u > buf.size()) return "{}";
    uint32_t seq = emb_read_u32le(buf.data() + pos);
    uint32_t ts = emb_read_u32le(buf.data() + pos + 4);
    uint8_t lvl = buf[pos + 8];
    uint16_t code = emb_read_u16le(buf.data() + pos + 9);
    int32_t arg = emb_read_i32le(buf.data() + pos + 11);
    uint8_t mlen = buf[pos + 15];
    pos += 16u;
    std::string msg;
    if (pos + mlen <= buf.size()) {
        msg.assign(reinterpret_cast<const char*>(buf.data() + pos), mlen);
        pos += mlen;
    }
    std::ostringstream oss;
    oss << "{\"seq\":" << seq
        << ",\"ts_ms\":" << ts
        << ",\"level\":" << json::quote(log_level_name(lvl))
        << ",\"code\":" << code
        << ",\"arg\":" << arg
        << ",\"msg\":" << json::quote(msg) << "}";
    return oss.str();
}

inline std::string decode_event_json(uint16_t cmd, const std::vector<uint8_t>& buf) {
    if (cmd == EMB_EVT_LOG) {
        size_t pos = 0;
        return decode_log_entry(buf, pos);
    }
    return "{}";
}

inline std::string decode_ping_json(const std::vector<uint8_t>& buf) {
    if (buf.empty()) return status_error_json(EMB_ST_INTERNAL_ERR);
    if (buf[0] != EMB_ST_OK) return status_error_json(buf[0]);
    if (buf.size() < 11u) return status_error_json(EMB_ST_INTERNAL_ERR);
    std::ostringstream oss;
    oss << "{\"ok\":true,\"code\":0"
        << ",\"uptime_ms\":" << emb_read_u32le(buf.data() + 1)
        << ",\"rx_frames\":" << emb_read_u32le(buf.data() + 5)
        << ",\"crc_errors\":" << emb_read_u16le(buf.data() + 9) << "}";
    return oss.str();
}

inline std::string decode_info_json(const std::vector<uint8_t>& buf, DeviceSchema* schema = nullptr) {
    if (buf.empty()) return status_error_json(EMB_ST_INTERNAL_ERR);
    if (buf[0] != EMB_ST_OK) return status_error_json(buf[0]);
    if (buf.size() < 12u) return status_error_json(EMB_ST_INTERNAL_ERR);
    uint8_t proto_ver = buf[1];
    uint8_t pcnt = buf[2];
    uint8_t icnt = buf[3];
    uint32_t up = emb_read_u32le(buf.data() + 4);
    uint16_t reboots = emb_read_u16le(buf.data() + 8);
    uint16_t saves = emb_read_u16le(buf.data() + 10);
    size_t pos = 12u;
    std::string model, fw, hw, serial;
    read_lstr(buf, pos, model);
    read_lstr(buf, pos, fw);
    read_lstr(buf, pos, hw);
    read_lstr(buf, pos, serial);
    if (schema) {
        schema->model = model;
        schema->fw_version = fw;
    }
    std::ostringstream oss;
    oss << "{\"ok\":true,\"code\":0"
        << ",\"model\":" << json::quote(model)
        << ",\"fw_version\":" << json::quote(fw)
        << ",\"hw_rev\":" << json::quote(hw)
        << ",\"serial\":" << json::quote(serial)
        << ",\"proto_version\":" << static_cast<int>(proto_ver)
        << ",\"uptime_ms\":" << up
        << ",\"reboot_count\":" << reboots
        << ",\"save_count\":" << saves
        << ",\"param_count\":" << static_cast<int>(pcnt)
        << ",\"io_count\":" << static_cast<int>(icnt) << "}";
    return oss.str();
}

inline bool decode_schema_param(const std::vector<uint8_t>& buf, uint8_t& total, ParamMeta& out) {
    if (buf.size() < 23u || buf[0] != EMB_ST_OK) return false;
    total = buf[1];
    out.id = emb_read_u16le(buf.data() + 3);
    out.type = buf[5];
    out.flags = buf[6];
    out.scale = emb_read_i32le(buf.data() + 7);
    out.min_raw = emb_read_i32le(buf.data() + 11);
    out.max_raw = emb_read_i32le(buf.data() + 15);
    out.def_raw = emb_read_i32le(buf.data() + 19);
    size_t pos = 23u;
    read_lstr(buf, pos, out.name);
    read_lstr(buf, pos, out.component);
    read_lstr(buf, pos, out.description);
    return !out.name.empty();
}

inline bool decode_schema_io(const std::vector<uint8_t>& buf, uint8_t& total, IoMeta& out) {
    if (buf.size() < 19u || buf[0] != EMB_ST_OK) return false;
    total = buf[1];
    out.id = emb_read_u16le(buf.data() + 3);
    out.kind = buf[5];
    out.flags = buf[6];
    out.scale = emb_read_i32le(buf.data() + 7);
    out.min_raw = emb_read_i32le(buf.data() + 11);
    out.max_raw = emb_read_i32le(buf.data() + 15);
    size_t pos = 19u;
    read_lstr(buf, pos, out.name);
    read_lstr(buf, pos, out.description);
    return !out.name.empty();
}

inline std::string schema_to_json(const DeviceSchema& sc) {
    std::ostringstream oss;
    oss << "{\"ok\":true,\"code\":0,\"model\":" << json::quote(sc.model)
        << ",\"fw_version\":" << json::quote(sc.fw_version)
        << ",\"params\":[";
    for (size_t i = 0; i < sc.params.size(); ++i) {
        const auto& p = sc.params[i];
        if (i) oss << ",";
        double scale = p.scale > 0 ? static_cast<double>(p.scale) : 1.0;
        oss << "{\"id\":" << p.id
            << ",\"name\":" << json::quote(p.name)
            << ",\"component\":" << json::quote(p.component)
            << ",\"type\":" << json::quote(type_name(p.type))
            << ",\"readonly\":" << ((p.flags & EMB_FLAG_READONLY) ? "true" : "false")
            << ",\"default\":" << (p.type == EMB_VT_STRING ? "\"\"" : format_scaled_raw(p.type, p.scale, p.def_raw))
            << ",\"min\":" << (static_cast<double>(p.min_raw) / scale)
            << ",\"max\":" << (static_cast<double>(p.max_raw) / scale)
            << ",\"scale\":" << p.scale
            << ",\"description\":" << json::quote(p.description) << "}";
    }
    oss << "],\"ios\":[";
    for (size_t i = 0; i < sc.ios.size(); ++i) {
        const auto& io = sc.ios[i];
        if (i) oss << ",";
        double scale = io.scale > 0 ? static_cast<double>(io.scale) : 1.0;
        oss << "{\"id\":" << io.id
            << ",\"name\":" << json::quote(io.name)
            << ",\"kind\":" << json::quote(io_kind_name(io.kind))
            << ",\"readonly\":" << ((io.flags & EMB_FLAG_READONLY) ? "true" : "false")
            << ",\"min\":" << (static_cast<double>(io.min_raw) / scale)
            << ",\"max\":" << (static_cast<double>(io.max_raw) / scale)
            << ",\"scale\":" << io.scale
            << ",\"description\":" << json::quote(io.description) << "}";
    }
    oss << "]}";
    return oss.str();
}

inline bool encode_param_set_req(const ParamMeta& meta, const std::string& params_json, std::vector<uint8_t>& out, std::string& err) {
    out.clear();
    out.resize(4);
    emb_write_u16le(out.data(), meta.id);
    out[2] = meta.type;

    if (meta.type == EMB_VT_STRING) {
        std::string s;
        if (!json::get_string(params_json, "value", s)) {
            err = "expected string value";
            return false;
        }
        if (s.size() > 250) {
            err = "string too long";
            return false;
        }
        out[3] = static_cast<uint8_t>(s.size());
        out.insert(out.end(), s.begin(), s.end());
        return true;
    }

    int32_t raw = 0;
    if (meta.type == EMB_VT_BOOL) {
        bool b = false;
        if (!json::get_bool(params_json, "value", b)) {
            int64_t iv = 0;
            if (!json::get_int(params_json, "value", iv)) {
                err = "expected bool value";
                return false;
            }
            b = (iv != 0);
        }
        raw = b ? 1 : 0;
    } else if (meta.type == EMB_VT_FLOAT || meta.type == EMB_VT_FIXED) {
        double dv = 0.0;
        if (!json::get_double(params_json, "value", dv)) {
            err = "expected numeric value";
            return false;
        }
        double scaled = dv * static_cast<double>(meta.scale > 0 ? meta.scale : 1);
        raw = static_cast<int32_t>(std::llround(scaled));
    } else {
        int64_t iv = 0;
        if (!json::get_int(params_json, "value", iv)) {
            double dv = 0.0;
            if (!json::get_double(params_json, "value", dv)) {
                err = "expected integer value";
                return false;
            }
            iv = static_cast<int64_t>(std::llround(dv));
        }
        raw = static_cast<int32_t>(iv);
    }

    out[3] = 4u;
    out.resize(8);
    emb_write_i32le(out.data() + 4, raw);
    return true;
}

inline std::string decode_param_get_json(const std::vector<uint8_t>& buf, const DeviceSchema& sc) {
    if (buf.empty()) return status_error_json(EMB_ST_INTERNAL_ERR);
    if (buf[0] != EMB_ST_OK) return status_error_json(buf[0]);
    if (buf.size() < 6u) return status_error_json(EMB_ST_INTERNAL_ERR);
    uint16_t id = emb_read_u16le(buf.data() + 1);
    uint8_t type = buf[3];
    uint8_t flags = buf[4];
    uint8_t vlen = buf[5];
    if (6u + vlen > buf.size()) return status_error_json(EMB_ST_INTERNAL_ERR);
    std::string name = "#" + std::to_string(id);
    int32_t scale = 1;
    auto it = sc.param_by_id.find(id);
    if (it != sc.param_by_id.end()) {
        name = sc.params[it->second].name;
        scale = sc.params[it->second].scale;
    }
    std::ostringstream oss;
    oss << "{\"ok\":true,\"code\":0,\"id\":" << id
        << ",\"name\":" << json::quote(name)
        << ",\"type\":" << json::quote(type_name(type))
        << ",\"readonly\":" << ((flags & EMB_FLAG_READONLY) ? "true" : "false")
        << ",\"value\":" << format_scaled_value(type, scale, buf.data() + 6, vlen) << "}";
    return oss.str();
}

inline std::string decode_param_set_json(const std::vector<uint8_t>& buf, const DeviceSchema& sc) {
    if (buf.empty()) return status_error_json(EMB_ST_INTERNAL_ERR);
    if (buf[0] != EMB_ST_OK) return status_error_json(buf[0]);
    if (buf.size() < 5u) return status_error_json(EMB_ST_INTERNAL_ERR);
    uint16_t id = emb_read_u16le(buf.data() + 1);
    uint8_t type = buf[3];
    uint8_t vlen = buf[4];
    if (5u + vlen > buf.size()) return status_error_json(EMB_ST_INTERNAL_ERR);
    std::string name = "#" + std::to_string(id);
    int32_t scale = 1;
    auto it = sc.param_by_id.find(id);
    if (it != sc.param_by_id.end()) {
        name = sc.params[it->second].name;
        scale = sc.params[it->second].scale;
    }
    std::ostringstream oss;
    oss << "{\"ok\":true,\"code\":0,\"id\":" << id
        << ",\"name\":" << json::quote(name)
        << ",\"value\":" << format_scaled_value(type, scale, buf.data() + 5, vlen) << "}";
    return oss.str();
}

inline std::string decode_io_read_json(const std::vector<uint8_t>& buf, const DeviceSchema& sc) {
    if (buf.empty()) return status_error_json(EMB_ST_INTERNAL_ERR);
    if (buf[0] != EMB_ST_OK) return status_error_json(buf[0]);
    if (buf.size() < 9u) return status_error_json(EMB_ST_INTERNAL_ERR);
    uint16_t id = emb_read_u16le(buf.data() + 1);
    uint8_t kind = buf[3];
    uint8_t flags = buf[4];
    int32_t raw = emb_read_i32le(buf.data() + 5);
    std::string name = "#" + std::to_string(id);
    int32_t scale = 1;
    auto it = sc.io_by_id.find(id);
    if (it != sc.io_by_id.end()) {
        name = sc.ios[it->second].name;
        scale = sc.ios[it->second].scale;
    }
    double val = static_cast<double>(raw) / static_cast<double>(scale > 0 ? scale : 1);
    std::ostringstream oss;
    oss << "{\"ok\":true,\"code\":0,\"id\":" << id
        << ",\"name\":" << json::quote(name)
        << ",\"kind\":" << json::quote(io_kind_name(kind))
        << ",\"readonly\":" << ((flags & EMB_FLAG_READONLY) ? "true" : "false")
        << ",\"value\":" << std::setprecision(6) << val << "}";
    return oss.str();
}

inline std::string decode_io_write_json(const std::vector<uint8_t>& buf, const DeviceSchema& sc) {
    if (buf.empty()) return status_error_json(EMB_ST_INTERNAL_ERR);
    if (buf[0] != EMB_ST_OK) return status_error_json(buf[0]);
    if (buf.size() < 7u) return status_error_json(EMB_ST_INTERNAL_ERR);
    uint16_t id = emb_read_u16le(buf.data() + 1);
    int32_t raw = emb_read_i32le(buf.data() + 3);
    std::string name = "#" + std::to_string(id);
    int32_t scale = 1;
    auto it = sc.io_by_id.find(id);
    if (it != sc.io_by_id.end()) {
        name = sc.ios[it->second].name;
        scale = sc.ios[it->second].scale;
    }
    double val = static_cast<double>(raw) / static_cast<double>(scale > 0 ? scale : 1);
    std::ostringstream oss;
    oss << "{\"ok\":true,\"code\":0,\"id\":" << id
        << ",\"name\":" << json::quote(name)
        << ",\"value\":" << std::setprecision(6) << val << "}";
    return oss.str();
}

inline std::string decode_save_json(const std::vector<uint8_t>& buf) {
    if (buf.empty()) return status_error_json(EMB_ST_INTERNAL_ERR);
    if (buf[0] != EMB_ST_OK) return status_error_json(buf[0]);
    uint16_t cnt = (buf.size() >= 3u) ? emb_read_u16le(buf.data() + 1) : 0u;
    return "{\"ok\":true,\"code\":0,\"save_count\":" + std::to_string(cnt) + "}";
}

inline std::string decode_reboot_json(const std::vector<uint8_t>& buf) {
    if (buf.empty()) return status_error_json(EMB_ST_INTERNAL_ERR);
    if (buf[0] != EMB_ST_OK) return status_error_json(buf[0]);
    uint16_t cnt = (buf.size() >= 3u) ? emb_read_u16le(buf.data() + 1) : 0u;
    return "{\"ok\":true,\"code\":0,\"reboot_count\":" + std::to_string(cnt) + "}";
}

inline std::string decode_log_drain_json(const std::vector<uint8_t>& buf) {
    if (buf.empty()) return status_error_json(EMB_ST_INTERNAL_ERR);
    if (buf[0] != EMB_ST_OK) return status_error_json(buf[0]);
    if (buf.size() < 3u) return status_error_json(EMB_ST_INTERNAL_ERR);
    uint8_t remaining = buf[1];
    uint8_t count = buf[2];
    size_t pos = 3u;
    std::ostringstream oss;
    oss << "{\"ok\":true,\"code\":0,\"logs\":[";
    for (uint8_t i = 0; i < count; ++i) {
        if (i) oss << ",";
        oss << decode_log_entry(buf, pos);
    }
    oss << "],\"remaining\":" << static_cast<int>(remaining) << "}";
    return oss.str();
}

}  // namespace gw::bin
