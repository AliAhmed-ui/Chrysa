// SHA-256 (FIPS 180-4), used for content fingerprints. Python's hashlib reproduces every digest,
// which is how the tests check it.
#pragma once

#include <array>
#include <cstdint>
#include <string>
#include <string_view>

namespace somnium {

class Sha256 {
public:
    Sha256();
    void update(const void* data, std::size_t size);
    void update(std::string_view data) { update(data.data(), data.size()); }
    std::array<std::uint8_t, 32> digest();
    std::string hex_digest();

private:
    void block(const std::uint8_t* chunk);
    std::array<std::uint32_t, 8> state_;
    std::array<std::uint8_t, 64> buffer_{};
    std::size_t buffered_ = 0;
    std::uint64_t length_ = 0;  // bytes hashed so far
};

}  // namespace somnium
