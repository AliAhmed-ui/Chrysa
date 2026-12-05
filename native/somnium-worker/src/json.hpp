// A small JSON value for the worker protocol and for reading ffprobe output.
//
// Strings are UTF-8. File names on Linux may hold bytes that are not UTF-8; Python hands those to
// the worker as lone surrogates (U+DC80..U+DCFF, its "surrogateescape" convention) and this parser
// turns them back into the original bytes, while dump() does the reverse. A path therefore survives
// the round trip Python -> worker -> Python unchanged.
#pragma once

#include <cstdint>
#include <expected>
#include <initializer_list>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace somnium::json {

class Value {
public:
    enum class Kind { Null, Bool, Number, String, Array, Object };

    Value() = default;
    Value(std::nullptr_t) {}
    Value(bool b) : kind_(Kind::Bool), bool_(b) {}
    Value(int n) : kind_(Kind::Number), number_(n) {}
    Value(std::int64_t n) : kind_(Kind::Number), number_(static_cast<double>(n)) {}
    Value(std::uint64_t n) : kind_(Kind::Number), number_(static_cast<double>(n)) {}
    Value(double n) : kind_(Kind::Number), number_(n) {}
    Value(const char* s) : kind_(Kind::String), string_(s) {}
    Value(std::string s) : kind_(Kind::String), string_(std::move(s)) {}
    Value(std::string_view s) : kind_(Kind::String), string_(s) {}

    static Value array() { Value v; v.kind_ = Kind::Array; return v; }
    static Value object() { Value v; v.kind_ = Kind::Object; return v; }
    static Value object(std::initializer_list<std::pair<std::string, Value>> members);

    Kind kind() const { return kind_; }
    bool is_null() const { return kind_ == Kind::Null; }
    bool is_object() const { return kind_ == Kind::Object; }
    bool is_array() const { return kind_ == Kind::Array; }
    bool is_string() const { return kind_ == Kind::String; }
    bool is_number() const { return kind_ == Kind::Number; }

    // Typed reads with a fallback, so callers never have to check the kind first.
    double number(double fallback = 0.0) const;
    std::int64_t integer(std::int64_t fallback = 0) const;
    bool boolean(bool fallback = false) const;
    const std::string& string() const;  // "" unless a string
    std::string string_or(std::string_view fallback) const;

    // Objects. get() returns a shared null for a missing key; set() replaces an existing key.
    const Value& get(std::string_view key) const;
    bool has(std::string_view key) const;
    Value& set(std::string key, Value value);
    const std::vector<std::string>& keys() const { return keys_; }

    // Arrays (and an object's values, in key order).
    const std::vector<Value>& items() const { return items_; }
    Value& push(Value value);
    std::size_t size() const { return items_.size(); }

private:
    Kind kind_ = Kind::Null;
    bool bool_ = false;
    double number_ = 0.0;
    std::string string_;
    std::vector<Value> items_;       // array elements, or object values
    std::vector<std::string> keys_;  // object keys, parallel to items_
};

std::expected<Value, std::string> parse(std::string_view text);
std::string dump(const Value& value);

}  // namespace somnium::json
