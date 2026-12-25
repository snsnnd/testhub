#pragma once

#include <cctype>
#include <cstdlib>
#include <string>

namespace gw::json {

inline std::string escape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (unsigned char c : s) {
        if (c == '"' || c == '\\') {
            out.push_back('\\');
            out.push_back(static_cast<char>(c));
        } else if (c == '\n') {
            out += "\\n";
        } else if (c == '\r') {
            out += "\\r";
        } else if (c == '\t') {
            out += "\\t";
        } else if (c >= 0x20u) {
            out.push_back(static_cast<char>(c));
        }
    }
    return out;
}

inline std::string quote(const std::string& s) {
    return "\"" + escape(s) + "\"";
}

inline size_t skip_ws(const std::string& s, size_t pos) {
    while (pos < s.size() && std::isspace(static_cast<unsigned char>(s[pos]))) ++pos;
    return pos;
}

/* Find top-level key value start (respecting nested braces/brackets). Returns npos if missing. */
inline size_t find_value(const std::string& obj, const std::string& key) {
    int depth = 0;
    size_t i = skip_ws(obj, 0);
    if (i >= obj.size() || obj[i] != '{') return std::string::npos;
    ++i;
    while (i < obj.size()) {
        i = skip_ws(obj, i);
        if (i >= obj.size() || obj[i] == '}') return std::string::npos;
        if (obj[i] == ',') { ++i; continue; }
        if (depth == 0 && obj[i] == '"') {
            ++i;
            std::string k;
            while (i < obj.size() && obj[i] != '"') {
                if (obj[i] == '\\' && i + 1 < obj.size()) { ++i; }
                k.push_back(obj[i++]);
            }
            if (i < obj.size()) ++i;
            i = skip_ws(obj, i);
            if (i < obj.size() && obj[i] == ':') {
                ++i;
                i = skip_ws(obj, i);
                if (k == key) return i;
            }
            // Skip over this value
            if (i >= obj.size()) return std::string::npos;
            if (obj[i] == '"') {
                ++i;
                while (i < obj.size() && obj[i] != '"') {
                    if (obj[i] == '\\' && i + 1 < obj.size()) ++i;
                    ++i;
                }
                if (i < obj.size()) ++i;
            } else if (obj[i] == '{' || obj[i] == '[') {
                int d = 1;
                ++i;
                while (i < obj.size() && d > 0) {
                    if (obj[i] == '"') {
                        ++i;
                        while (i < obj.size() && obj[i] != '"') {
                            if (obj[i] == '\\' && i + 1 < obj.size()) ++i;
                            ++i;
                        }
                    } else if (obj[i] == '{' || obj[i] == '[') {
                        ++d;
                    } else if (obj[i] == '}' || obj[i] == ']') {
                        --d;
                    }
                    ++i;
                }
            } else {
                while (i < obj.size() && obj[i] != ',' && obj[i] != '}') ++i;
            }
        } else {
            ++i;
        }
    }
    return std::string::npos;
}

inline bool get_string(const std::string& obj, const std::string& key, std::string& out) {
    size_t p = find_value(obj, key);
    if (p == std::string::npos || p >= obj.size() || obj[p] != '"') return false;
    ++p;
    out.clear();
    while (p < obj.size() && obj[p] != '"') {
        if (obj[p] == '\\' && p + 1 < obj.size()) {
            ++p;
            if (obj[p] == 'n') out.push_back('\n');
            else if (obj[p] == 'r') out.push_back('\r');
            else if (obj[p] == 't') out.push_back('\t');
            else out.push_back(obj[p]);
        } else {
            out.push_back(obj[p]);
        }
        ++p;
    }
    return p < obj.size() && obj[p] == '"';
}

inline bool get_int(const std::string& obj, const std::string& key, int64_t& out) {
    size_t p = find_value(obj, key);
    if (p == std::string::npos || p >= obj.size()) return false;
    if (obj[p] == '"') return false;
    const char* start = obj.c_str() + p;
    char* ep = nullptr;
    long long v = std::strtoll(start, &ep, 10);
    if (ep == start) return false;
    out = static_cast<int64_t>(v);
    return true;
}

inline bool get_double(const std::string& obj, const std::string& key, double& out) {
    size_t p = find_value(obj, key);
    if (p == std::string::npos || p >= obj.size()) return false;
    if (obj[p] == '"') return false;
    const char* start = obj.c_str() + p;
    char* ep = nullptr;
    double v = std::strtod(start, &ep);
    if (ep == start) return false;
    out = v;
    return true;
}

inline bool get_bool(const std::string& obj, const std::string& key, bool& out) {
    size_t p = find_value(obj, key);
    if (p == std::string::npos) return false;
    if (obj.compare(p, 4, "true") == 0) { out = true; return true; }
    if (obj.compare(p, 5, "false") == 0) { out = false; return true; }
    return false;
}

/* Extract raw JSON substring of a field (object, array, string, number, bool, null). */
inline bool get_raw(const std::string& obj, const std::string& key, std::string& out) {
    size_t start = find_value(obj, key);
    if (start == std::string::npos || start >= obj.size()) return false;
    size_t i = start;
    if (obj[i] == '"') {
        ++i;
        while (i < obj.size() && obj[i] != '"') {
            if (obj[i] == '\\' && i + 1 < obj.size()) ++i;
            ++i;
        }
        if (i < obj.size()) ++i;
    } else if (obj[i] == '{' || obj[i] == '[') {
        int d = 1;
        ++i;
        while (i < obj.size() && d > 0) {
            if (obj[i] == '"') {
                ++i;
                while (i < obj.size() && obj[i] != '"') {
                    if (obj[i] == '\\' && i + 1 < obj.size()) ++i;
                    ++i;
                }
            } else if (obj[i] == '{' || obj[i] == '[') {
                ++d;
            } else if (obj[i] == '}' || obj[i] == ']') {
                --d;
            }
            ++i;
        }
        if (d != 0) return false;
    } else {
        while (i < obj.size() && obj[i] != ',' && obj[i] != '}' && !std::isspace(static_cast<unsigned char>(obj[i]))) ++i;
    }
    out = obj.substr(start, i - start);
    return true;
}

}  // namespace gw::json
