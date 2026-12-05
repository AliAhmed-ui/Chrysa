#include "json.hpp"

#include <charconv>
#include <cmath>
#include <cstdio>

namespace somnium::json {

namespace {

const Value kNull;
const std::string kEmpty;

class Parser {
public:
    explicit Parser(std::string_view text) : text_(text) {}

    std::expected<Value, std::string> document() {
        auto value = parse_value(0);
        if (!value) return value;
        skip_space();
        if (pos_ != text_.size()) return fail("trailing characters");
        return value;
    }

private:
    std::string_view text_;
    std::size_t pos_ = 0;

    std::unexpected<std::string> fail(std::string_view what) const {
        return std::unexpected(std::string(what) + " at offset " + std::to_string(pos_));
    }

    void skip_space() {
        while (pos_ < text_.size() && (text_[pos_] == ' ' || text_[pos_] == '\t' || text_[pos_] == '\n' || text_[pos_] == '\r'))
            ++pos_;
    }

    bool literal(std::string_view word) {
        if (text_.substr(pos_, word.size()) != word) return false;
        pos_ += word.size();
        return true;
    }

    std::expected<Value, std::string> parse_value(int depth) {
        if (depth > 128) return fail("nesting too deep");
        skip_space();
        if (pos_ >= text_.size()) return fail("unexpected end");
        const char c = text_[pos_];
        if (c == '{') return parse_object(depth);
        if (c == '[') return parse_array(depth);
        if (c == '"') {
            auto s = parse_string();
            if (!s) return std::unexpected(s.error());
            return Value(std::move(*s));
        }
        if (literal("true")) return Value(true);
        if (literal("false")) return Value(false);
        if (literal("null")) return Value();
        return parse_number();
    }

    std::expected<Value, std::string> parse_number() {
        const std::size_t start = pos_;
        if (pos_ < text_.size() && text_[pos_] == '-') ++pos_;
        while (pos_ < text_.size()) {
            const char c = text_[pos_];
            if ((c >= '0' && c <= '9') || c == '.' || c == 'e' || c == 'E' || c == '+' || c == '-') ++pos_;
            else break;
        }
        double number = 0.0;
        const char* first = text_.data() + start;
        const char* last = text_.data() + pos_;
        auto [ptr, ec] = std::from_chars(first, last, number);
        if (ec != std::errc() || ptr != last || start == pos_) {
            pos_ = start;
            return fail("invalid value");
        }
        return Value(number);
    }

    static void append_utf8(std::string& out, std::uint32_t cp) {
        if (cp >= 0xDC80 && cp <= 0xDCFF) {  // Python's surrogateescape: a raw, non-UTF-8 byte
            out.push_back(static_cast<char>(cp - 0xDC00));
        } else if (cp < 0x80) {
            out.push_back(static_cast<char>(cp));
        } else if (cp < 0x800) {
            out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else if (cp < 0x10000) {
            out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else {
            out.push_back(static_cast<char>(0xF0 | (cp >> 18)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        }
    }

    std::expected<std::uint32_t, std::string> hex4() {
        if (pos_ + 4 > text_.size()) return fail("short \\u escape");
        std::uint32_t value = 0;
        auto [ptr, ec] = std::from_chars(text_.data() + pos_, text_.data() + pos_ + 4, value, 16);
        if (ec != std::errc() || ptr != text_.data() + pos_ + 4) return fail("bad \\u escape");
        pos_ += 4;
        return value;
    }

    std::expected<std::string, std::string> parse_string() {
        ++pos_;  // opening quote
        std::string out;
        while (pos_ < text_.size()) {
            const char c = text_[pos_++];
            if (c == '"') return out;
            if (c != '\\') {
                out.push_back(c);
                continue;
            }
            if (pos_ >= text_.size()) break;
            const char e = text_[pos_++];
            switch (e) {
                case '"': out.push_back('"'); break;
                case '\\': out.push_back('\\'); break;
                case '/': out.push_back('/'); break;
                case 'b': out.push_back('\b'); break;
                case 'f': out.push_back('\f'); break;
                case 'n': out.push_back('\n'); break;
                case 'r': out.push_back('\r'); break;
                case 't': out.push_back('\t'); break;
                case 'u': {
                    auto cp = hex4();
                    if (!cp) return std::unexpected(cp.error());
                    std::uint32_t code = *cp;
                    if (code >= 0xD800 && code <= 0xDBFF && text_.substr(pos_, 2) == "\\u") {
                        const std::size_t save = pos_;
                        pos_ += 2;
                        auto low = hex4();
                        if (low && *low >= 0xDC00 && *low <= 0xDFFF) {
                            code = 0x10000 + ((code - 0xD800) << 10) + (*low - 0xDC00);
                        } else {
                            pos_ = save;
                        }
                    }
                    append_utf8(out, code);
                    break;
                }
                default: return fail("bad escape");
            }
        }
        return fail("unterminated string");
    }

    std::expected<Value, std::string> parse_array(int depth) {
        ++pos_;
        Value array = Value::array();
        skip_space();
        if (pos_ < text_.size() && text_[pos_] == ']') { ++pos_; return array; }
        while (true) {
            auto item = parse_value(depth + 1);
            if (!item) return item;
            array.push(std::move(*item));
            skip_space();
            if (pos_ < text_.size() && text_[pos_] == ',') { ++pos_; continue; }
            if (pos_ < text_.size() && text_[pos_] == ']') { ++pos_; return array; }
            return fail("expected , or ]");
        }
    }

    std::expected<Value, std::string> parse_object(int depth) {
        ++pos_;
        Value object = Value::object();
        skip_space();
        if (pos_ < text_.size() && text_[pos_] == '}') { ++pos_; return object; }
        while (true) {
            skip_space();
            if (pos_ >= text_.size() || text_[pos_] != '"') return fail("expected key");
            auto key = parse_string();
            if (!key) return std::unexpected(key.error());
            skip_space();
            if (pos_ >= text_.size() || text_[pos_] != ':') return fail("expected :");
            ++pos_;
            auto value = parse_value(depth + 1);
            if (!value) return value;
            object.set(std::move(*key), std::move(*value));
            skip_space();
            if (pos_ < text_.size() && text_[pos_] == ',') { ++pos_; continue; }
            if (pos_ < text_.size() && text_[pos_] == '}') { ++pos_; return object; }
            return fail("expected , or }");
        }
    }
};

// Length of the valid UTF-8 sequence starting at s[i], or 0 if the byte does not start one.
std::size_t utf8_sequence(std::string_view s, std::size_t i) {
    const auto b = static_cast<unsigned char>(s[i]);
    std::size_t need;
    std::uint32_t min;
    if (b < 0x80) return 1;
    if ((b & 0xE0) == 0xC0) { need = 2; min = 0x80; }
    else if ((b & 0xF0) == 0xE0) { need = 3; min = 0x800; }
    else if ((b & 0xF8) == 0xF0) { need = 4; min = 0x10000; }
    else return 0;
    if (i + need > s.size()) return 0;
    std::uint32_t cp = b & (0x7F >> need);
    for (std::size_t k = 1; k < need; ++k) {
        const auto c = static_cast<unsigned char>(s[i + k]);
        if ((c & 0xC0) != 0x80) return 0;
        cp = (cp << 6) | (c & 0x3F);
    }
    if (cp < min || cp > 0x10FFFF || (cp >= 0xD800 && cp <= 0xDFFF)) return 0;
    return need;
}

void dump_string(std::string& out, std::string_view s) {
    out.push_back('"');
    char buffer[8];
    for (std::size_t i = 0; i < s.size();) {
        const auto c = static_cast<unsigned char>(s[i]);
        if (c == '"') { out += "\\\""; ++i; continue; }
        if (c == '\\') { out += "\\\\"; ++i; continue; }
        if (c == '\n') { out += "\\n"; ++i; continue; }
        if (c == '\r') { out += "\\r"; ++i; continue; }
        if (c == '\t') { out += "\\t"; ++i; continue; }
        if (c < 0x20) {
            std::snprintf(buffer, sizeof buffer, "\\u%04x", c);
            out += buffer;
            ++i;
            continue;
        }
        const std::size_t n = utf8_sequence(s, i);
        if (n == 0) {  // not UTF-8: hand the byte back the way Python's surrogateescape expects it
            std::snprintf(buffer, sizeof buffer, "\\u%04x", 0xDC00 + c);
            out += buffer;
            ++i;
            continue;
        }
        out.append(s.substr(i, n));
        i += n;
    }
    out.push_back('"');
}

void dump_value(std::string& out, const Value& value) {
    switch (value.kind()) {
        case Value::Kind::Null: out += "null"; break;
        case Value::Kind::Bool: out += value.boolean() ? "true" : "false"; break;
        case Value::Kind::Number: {
            const double n = value.number();
            if (!std::isfinite(n)) { out += "null"; break; }
            char buffer[32];
            auto [ptr, ec] = std::to_chars(buffer, buffer + sizeof buffer, n);
            out.append(buffer, ec == std::errc() ? ptr : buffer);
            break;
        }
        case Value::Kind::String: dump_string(out, value.string()); break;
        case Value::Kind::Array: {
            out.push_back('[');
            bool first = true;
            for (const auto& item : value.items()) {
                if (!first) out.push_back(',');
                first = false;
                dump_value(out, item);
            }
            out.push_back(']');
            break;
        }
        case Value::Kind::Object: {
            out.push_back('{');
            for (std::size_t i = 0; i < value.keys().size(); ++i) {
                if (i) out.push_back(',');
                dump_string(out, value.keys()[i]);
                out.push_back(':');
                dump_value(out, value.items()[i]);
            }
            out.push_back('}');
            break;
        }
    }
}

}  // namespace

Value Value::object(std::initializer_list<std::pair<std::string, Value>> members) {
    Value v = object();
    for (const auto& [key, value] : members) v.set(key, value);
    return v;
}

double Value::number(double fallback) const {
    return kind_ == Kind::Number ? number_ : fallback;
}

std::int64_t Value::integer(std::int64_t fallback) const {
    if (kind_ == Kind::Number && std::isfinite(number_)) return static_cast<std::int64_t>(number_);
    if (kind_ == Kind::String) {  // ffprobe writes many numbers as strings
        std::int64_t n = 0;
        auto [ptr, ec] = std::from_chars(string_.data(), string_.data() + string_.size(), n);
        if (ec == std::errc()) return n;
    }
    return fallback;
}

bool Value::boolean(bool fallback) const {
    return kind_ == Kind::Bool ? bool_ : fallback;
}

const std::string& Value::string() const {
    return kind_ == Kind::String ? string_ : kEmpty;
}

std::string Value::string_or(std::string_view fallback) const {
    return kind_ == Kind::String ? string_ : std::string(fallback);
}

const Value& Value::get(std::string_view key) const {
    if (kind_ != Kind::Object) return kNull;
    for (std::size_t i = 0; i < keys_.size(); ++i)
        if (keys_[i] == key) return items_[i];
    return kNull;
}

bool Value::has(std::string_view key) const {
    if (kind_ != Kind::Object) return false;
    for (const auto& k : keys_)
        if (k == key) return true;
    return false;
}

Value& Value::set(std::string key, Value value) {
    if (kind_ != Kind::Object) {
        *this = object();
    }
    for (std::size_t i = 0; i < keys_.size(); ++i) {
        if (keys_[i] == key) {
            items_[i] = std::move(value);
            return items_[i];
        }
    }
    keys_.push_back(std::move(key));
    items_.push_back(std::move(value));
    return items_.back();
}

Value& Value::push(Value value) {
    if (kind_ != Kind::Array) *this = array();
    items_.push_back(std::move(value));
    return items_.back();
}

std::expected<Value, std::string> parse(std::string_view text) {
    return Parser(text).document();
}

std::string dump(const Value& value) {
    std::string out;
    dump_value(out, value);
    return out;
}

}  // namespace somnium::json
