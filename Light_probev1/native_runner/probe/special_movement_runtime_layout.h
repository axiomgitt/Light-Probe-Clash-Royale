#pragma once

// Exact-build ordinary special-movement layout for Null's Royale 15.535.13.
// NR16.635 : porte et prouve pour 16.635.1 (porter_special_movement.py) ; adresses 15.535 citees ci-dessous.
//
// This boundary is intentionally narrower than generic position telemetry:
// libg+f609dc is retained only when called from the type-0 attack-component
// path at return address f61bf0.  That caller reloads the configured dash
// cooldown, resolves the current target coordinates, and then executes the
// native position/state mutation.

#include <cstddef>
#include <cstdint>

namespace cr_special_movement_runtime {

constexpr const char *kSchema = "native-special-movement-runtime.v1";
constexpr const char *kExpectedLibgSha256 = "0b580222e5a3502cf153bb5e6297ec32d2b154b605b777c74873dd75722e4eaa";  // NR16.635
constexpr const char *kExpectedLibgBuildId = "179ac4bd38c205bc5041d372a79f1c2f929b1c30";  // NR16.635

constexpr std::uintptr_t kExecuteOffset = 0x010be63c;  // NR16.635 (15.535 : 0x00f609dc)
constexpr std::uintptr_t kExecuteCallerReturnOffset = 0x010bf7fc;  // NR16.635 (15.535 : 0x00f61bf0)

constexpr std::uint8_t kExecutePrologue[16] = {  // NR16.635 identique, lu a 0x10be63c
    0xff, 0xc3, 0x01, 0xd1, 0xfd, 0x7b, 0x01, 0xa9, 0xfc, 0x6f, 0x02, 0xa9, 0xfa, 0x67, 0x03, 0xa9,
};

constexpr std::size_t kComponentOwnerOffset = 0x08;
constexpr std::size_t kComponentTargetOffset = 0x10;
constexpr std::size_t kComponentDashCooldownOffset = 0x48;  // NR16.635 (15.535 : 0x40)
constexpr std::size_t kObjectPositionXOffset = 0x7c;  // NR16.635 : non lu par la sonde, non verifie
constexpr std::size_t kObjectPositionYOffset = 0x80;
constexpr std::int32_t kExpectedOperationFlag = 1;

} // namespace cr_special_movement_runtime
