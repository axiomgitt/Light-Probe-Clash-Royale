#pragma once

// Exact-build invisibility transitions only. The ordinary target-acquisition
// gate has no safe native hook and remains unavailable in the public schema.
#include <cstddef>
#include <cstdint>

namespace cr_visibility_runtime {

inline constexpr const char *kSchema = "native-visibility-runtime.v1";
inline constexpr const char *kExpectedLibgSha256 = "0b580222e5a3502cf153bb5e6297ec32d2b154b605b777c74873dd75722e4eaa";  // NR16.635
inline constexpr const char *kExpectedLibgBuildId = "179ac4bd38c205bc5041d372a79f1c2f929b1c30";  // NR16.635
inline constexpr std::uintptr_t kBuffComponentVtableOffset = 0x01a55838;  // NR16.635 (15.535 : 0x018a1d58)
inline constexpr std::uintptr_t kBuffAssetVtableOffset = 0x01a349f0;  // NR16.635 (15.535 : 0x01882500)
inline constexpr std::int32_t kBuffComponentType = 3;
inline constexpr std::size_t kComponentOwnerOffset = 0x08;
inline constexpr std::size_t kBuffEntryCapacityOffset = 0x20;
inline constexpr std::size_t kBuffEntryCountOffset = 0x24;
inline constexpr std::size_t kBuffInvisibleCountOffset = 0x34;
inline constexpr std::size_t kBuffEntryAssetOffset = 0x18;
inline constexpr std::size_t kBuffEntryComponentOffset = 0x20;
inline constexpr std::size_t kBuffAssetGlobalIdOffset = 0x40;
inline constexpr std::size_t kBuffAssetInvisibleOffset = 0x108;
inline constexpr std::uintptr_t kBuffApplyOffset = 0x010b820c;  // NR16.635 (15.535 : 0x00f5a2d4)
inline constexpr std::uintptr_t kBuffApplyOnlyCallOffset = 0x010b7dcc;  // NR16.635 (15.535 : 0x00f59ea8)
inline constexpr std::uintptr_t kBuffRemoveOffset = 0x010b84b0;  // NR16.635 (15.535 : 0x00f5a578)
inline constexpr std::uintptr_t kBuffRemoveOnlyCallOffset = 0x010b721c;  // NR16.635 (15.535 : 0x00f59304)
inline constexpr std::uint8_t kBuffRemovePrologue[16] = {  // NR16.635 identique, lu a 0x10b84b0
    0xff, 0x43, 0x02, 0xd1, 0xfd, 0x7b, 0x03, 0xa9, 0xfc, 0x6f, 0x04, 0xa9, 0xfa, 0x67, 0x05, 0xa9,
};
inline constexpr std::uint8_t kBuffApplyCallFingerprint[16] = {  // NR16.635 lu a 0x10b7dcc
    0x10, 0x01, 0x00, 0x94, 0xdb, 0x00, 0x00, 0xb4, 0x7f, 0x03, 0x18, 0xeb, 0x80, 0x00, 0x00, 0x54,
};
inline constexpr std::uint8_t kBuffRemoveCallFingerprint[16] = {  // NR16.635 lu a 0x10b721c
    0xa5, 0x04, 0x00, 0x94, 0x68, 0x32, 0x41, 0x39, 0x88, 0x02, 0x00, 0x34, 0x69, 0x22, 0x4b, 0x29,
};

enum class VisibilityTransition : std::uint8_t {
  None = 0,
  BecameInvisible = 1,
  BecameVisible = 2,
};

constexpr VisibilityTransition classify_visibility_transition(std::int32_t before, std::int32_t after) {
  if (before < 0 || after < 0) {
    return VisibilityTransition::None;
  }
  if (before == 0 && after > 0) {
    return VisibilityTransition::BecameInvisible;
  }
  if (before > 0 && after == 0) {
    return VisibilityTransition::BecameVisible;
  }
  return VisibilityTransition::None;
}

} // namespace cr_visibility_runtime
