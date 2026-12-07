#pragma once

#include <cstddef>
#include <cstdint>
#include <limits>

// Exact-build layout and call-site contract for runtime mechanics which are
// not snapshots of HP/position/effects.  These constants are valid only for
// Null's Royale 15.535.13 with the SHA-256/build-id below.
// NR16.635 : porte pour 16.635.1 (porter_remaining.py, lots 1, 2, 4). Trois parties restent COUPEES (option b de
// l'utilisateur, 22/11) : leurs constantes ci-dessous sont encore 15.535 et ne sont ni verifiees ni installees.
namespace cr_remaining_runtime {

inline constexpr char kSchema[] = "native-remaining-runtime.v1";
inline constexpr char kExactLibgSha256[] = "0b580222e5a3502cf153bb5e6297ec32d2b154b605b777c74873dd75722e4eaa";  // NR16.635
inline constexpr char kExactLibgBuildId[] = "179ac4bd38c205bc5041d372a79f1c2f929b1c30";  // NR16.635

// NR16.635 : parties non portees (logique changee en 16.635, voir RAPPORT_PASSATION.md lots 3-4).
inline constexpr bool kNr16635SpawnAttachPorted = false;            // demande d'apparition 0x1081904
inline constexpr bool kNr16635ActionSpawnToLocationPorted = false;  // idem (indice), + creation d'enfant mode 1
inline constexpr bool kNr16635TowerActivationPorted = true;         // NR16.635 4bis : photo du drapeau « termine » autour de la mise a jour ActionWait
inline constexpr bool kNr16635RemainingIncomplete =
    !kNr16635SpawnAttachPorted || !kNr16635ActionSpawnToLocationPorted || !kNr16635TowerActivationPorted;

inline constexpr std::int32_t kResourceFixedPointScale = 10000;
inline constexpr std::size_t kLogicDataGlobalIdOffset = 0x40;

// Common LogicGameObject / LogicCharacter layout.
inline constexpr std::size_t kObjectNativeIdOffset = 0x08;
inline constexpr std::size_t kObjectDataOffset = 0x48;
inline constexpr std::size_t kCharacterSpawnUntargetableOffset = 0x174;

// LogicCharacterData resource/lifetime/visibility fields.
inline constexpr std::size_t kManaGenerationEnabledOffset = 0x3a4;
inline constexpr std::size_t kSpawnAttachOffset = 0x3a5;
inline constexpr std::size_t kAttachedCharacterDataOffset = 0x2f0;
inline constexpr std::size_t kManaGenerateLimitOffset = 0x3ac;
inline constexpr std::size_t kManaCollectAmountOffset = 0x3b0;
inline constexpr std::size_t kManaGenerateTimeMsOffset = 0x3b4;
inline constexpr std::size_t kManaOnDeathOffset = 0x3b8;
inline constexpr std::size_t kManaOnDeathForOpponentOffset = 0x3bc;
inline constexpr std::size_t kAllowAreaDamageWhenInvisibleOffset = 0x768;
inline constexpr std::size_t kUntargetableWhenSpawnedOffset = 0x76a;

// The resource object stores elixir in 1/10000 units.
inline constexpr std::size_t kResourceFixedValueOffset = 0x2f8;
inline constexpr std::uintptr_t kResourceWholeDeltaOffset = 0x01098b8c;  // NR16.635 (15.535 : 0x00f3ba4c)
inline constexpr std::uintptr_t kResourceFixedDeltaOffset = 0x01098510;  // NR16.635 (15.535 : 0x00f3b3d4)
inline constexpr std::uintptr_t kPeriodicResourceCallOffset = 0x010775dc;  // NR16.635 (15.535 : 0x00f1acd0)
inline constexpr std::uintptr_t kPeriodicResourceReturnOffset = 0x010775e0;  // NR16.635 (15.535 : 0x00f1acd4)
inline constexpr std::uintptr_t kDeathOwnerResourceCallOffset = 0x010c1278;  // NR16.635 (15.535 : 0x00f63714)
inline constexpr std::uintptr_t kDeathOwnerResourceReturnOffset = 0x010c127c;  // NR16.635 (15.535 : 0x00f63718)
inline constexpr std::uintptr_t kDeathOpponentResourceCallOffset = 0x010c1394;  // NR16.635 (15.535 : 0x00f63830)
inline constexpr std::uintptr_t kDeathOpponentResourceReturnOffset = 0x010c1398;  // NR16.635 (15.535 : 0x00f63834)

inline constexpr std::uint8_t kResourceWholeDeltaPrologue[16] = {  // NR16.635 lu a 0x1098b8c
    0xfd, 0x7b, 0xbd, 0xa9, 0xf6, 0x57, 0x01, 0xa9, 0xf4, 0x4f, 0x02, 0xa9, 0xfd, 0x03, 0x00, 0x91,
};
inline constexpr std::uint8_t kResourceFixedDeltaPrologue[16] = {  // NR16.635 lu a 0x1098510
    0xfd, 0x7b, 0xbd, 0xa9, 0xf5, 0x0b, 0x00, 0xf9, 0xf4, 0x4f, 0x02, 0xa9, 0xfd, 0x03, 0x00, 0x91,
};
inline constexpr std::uint8_t kPeriodicResourceCallFingerprint[16] = {  // NR16.635 lu a 0x10775dc
    0x6c, 0x85, 0x00, 0x94, 0xe0, 0x03, 0x13, 0xaa, 0x68, 0x4d, 0x00, 0x94, 0x28, 0x6d, 0xf6, 0x97,
};
inline constexpr std::uint8_t kDeathOwnerResourceCallFingerprint[16] = {  // NR16.635 lu a 0x10c1278
    0x45, 0x5e, 0xff, 0x97, 0xe0, 0x03, 0x16, 0xaa, 0x02, 0x46, 0xf5, 0x97, 0xb8, 0x83, 0x1e, 0xf8,
};
inline constexpr std::uint8_t kDeathOpponentResourceCallFingerprint[16] = {  // NR16.635 lu a 0x10c1394
    0x5f, 0x5c, 0xff, 0x97, 0xe0, 0x03, 0x16, 0xaa, 0xbb, 0x45, 0xf5, 0x97, 0xf9, 0x03, 0x00, 0xaa,
};

enum class ResourceDeltaCause : std::uint8_t {
  None = 0,
  Periodic = 1,
  DeathOwner = 2,
  DeathOpponent = 3,
};

constexpr ResourceDeltaCause classify_resource_delta(std::uintptr_t hook_offset, std::uintptr_t caller_return_offset) {
  if (hook_offset == kResourceWholeDeltaOffset && caller_return_offset == kPeriodicResourceReturnOffset) {
    return ResourceDeltaCause::Periodic;
  }
  if (hook_offset == kResourceWholeDeltaOffset && caller_return_offset == kDeathOwnerResourceReturnOffset) {
    return ResourceDeltaCause::DeathOwner;
  }
  if (hook_offset == kResourceFixedDeltaOffset && caller_return_offset == kDeathOpponentResourceReturnOffset) {
    return ResourceDeltaCause::DeathOpponent;
  }
  return ResourceDeltaCause::None;
}

constexpr std::int64_t requested_resource_delta_fixed(ResourceDeltaCause cause, std::int32_t amount_argument) {
  if (amount_argument < 0 || cause == ResourceDeltaCause::None) {
    return -1;
  }
  if (cause == ResourceDeltaCause::DeathOpponent) {
    return amount_argument;
  }
  return static_cast<std::int64_t>(amount_argument) * kResourceFixedPointScale;
}

// LogicAreaEffectObject exact runtime identity and fields.
inline constexpr std::int32_t kAreaEffectObjectKind = 3;
inline constexpr std::uintptr_t kAreaEffectObjectVtableOffset = 0x01a4f9a0;  // NR16.635 (15.535 : 0x0189c2e8)
inline constexpr std::uintptr_t kAreaEffectObjectFactoryOffset = 0x01080fa4;  // NR16.635 (15.535 : 0x00f2384c)
inline constexpr std::uintptr_t kAreaEffectObjectTickOffset = 0x01070d18;  // NR16.635 (15.535 : 0x00f143a8)
inline constexpr std::size_t kAreaEffectObjectLevelOffset = 0xfc;
inline constexpr std::size_t kAreaEffectObjectRemainingLifeOffset = 0x100;
inline constexpr std::size_t kAreaEffectObjectParentOffset = 0x120;  // NR16.635 (15.535 : 0x130)
inline constexpr std::size_t kAreaEffectObjectFollowTargetOffset = 0x128;  // NR16.635 (15.535 : 0x138)
inline constexpr std::size_t kAreaEffectObjectRelatedTargetOffset = 0x130;  // NR16.635 (15.535 : 0x140)

// LogicAreaEffectObjectData fields consumed by the runtime object.
// NR16.635 : valeurs 15.535, NON UTILISEES par la sonde ; la fiche est reorganisee en 16.635 (LifeDuration
// +0x148, Radius +0x14c, AffectsHidden/CanBeTargeted absents). Ne pas les utiliser sans nouvelle preuve.
inline constexpr std::size_t kAreaLifeDurationOffset = 0x170;
inline constexpr std::size_t kAreaRadiusOffset = 0x17c;
inline constexpr std::size_t kAreaAffectsHiddenOffset = 0x18d;
inline constexpr std::size_t kAreaCanBeTargetedOffset = 0x19b;
inline constexpr std::size_t kAreaStayAfterParentDiesOffset = 0x1b8;
inline constexpr std::size_t kAreaFollowBehaviourOffset = 0x1e8;

inline constexpr std::uintptr_t kCombatSpawnOffset = 0x01083358;  // NR16.635 (15.535 : 0x00f25b8c)
inline constexpr std::uintptr_t kCombatRemoveOffset = 0x0108355c;  // NR16.635 (15.535 : 0x00f25d90)
inline constexpr std::uint8_t kCombatSpawnPrologue[16] = {  // NR16.635 lu a 0x1083358
    0xfd, 0x7b, 0xbc, 0xa9, 0xf7, 0x0b, 0x00, 0xf9, 0xf6, 0x57, 0x02, 0xa9, 0xf4, 0x4f, 0x03, 0xa9,
};
inline constexpr std::uint8_t kCombatRemovePrologue[16] = {  // NR16.635 lu a 0x108355c
    0xfd, 0x7b, 0xbd, 0xa9, 0xf5, 0x0b, 0x00, 0xf9, 0xf4, 0x4f, 0x02, 0xa9, 0xfd, 0x03, 0x00, 0x91,
};
inline constexpr std::uint8_t kAreaEffectObjectTickPrologue[16] = {  // NR16.635 lu a 0x1070d18
    0xff, 0xc3, 0x03, 0xd1, 0xfd, 0x7b, 0x09, 0xa9, 0xfc, 0x6f, 0x0a, 0xa9, 0xfa, 0x67, 0x0b, 0xa9,
};

constexpr bool exact_area_effect_object(std::int32_t object_kind, std::uintptr_t runtime_vtable_offset) {
  return object_kind == kAreaEffectObjectKind && runtime_vtable_offset == kAreaEffectObjectVtableOffset;
}

// SpawnAttach=true reaches the generic character-spawn helper only through
// this exact call site.  A TLS context around the helper lets the existing
// committed-spawn hook attach the validated source to each validated child.
inline constexpr std::uintptr_t kCharacterSpawnHelperOffset = 0x00f19314;
inline constexpr std::uintptr_t kSpawnAttachHelperCallOffset = 0x00f18ff0;
inline constexpr std::uintptr_t kSpawnAttachHelperReturnOffset = 0x00f18ff4;
inline constexpr std::uint8_t kCharacterSpawnHelperPrologue[16] = {
    0xff, 0x43, 0x04, 0xd1, 0xfd, 0x7b, 0x0b, 0xa9, 0xfc, 0x6f, 0x0c, 0xa9, 0xfa, 0x67, 0x0d, 0xa9,
};
inline constexpr std::uint8_t kSpawnAttachHelperCallFingerprint[16] = {
    0xc9, 0x00, 0x00, 0x94, 0xa0, 0x43, 0x00, 0xd1, 0xc2, 0xc5, 0x11, 0x94, 0xbf, 0x2e, 0x00, 0x71,
};

constexpr bool exact_spawn_attach_path(std::uintptr_t helper_offset, std::uintptr_t caller_return_offset) {
  return helper_offset == kCharacterSpawnHelperOffset && caller_return_offset == kSpawnAttachHelperReturnOffset;
}

// Contextual native predicate: bool(subject, source, option).  Character
// vtable+0x148 points to f1cb90.  f1cb90 has a +0x180 early-false guard and
// falls through to the larger body at f1cba0; hooking only the body loses
// authoritative negative results.
inline constexpr std::uintptr_t kCharacterVtableOffset = 0x01a4fbb8;  // NR16.635 (15.535 : 0x0189c4e8)
inline constexpr std::size_t kAreaDamageEligibleVtableSlot = 0x148;
inline constexpr std::uintptr_t kAreaDamageEligibleOffset = 0x01079120;  // NR16.635 (15.535 : 0x00f1cb90)
inline constexpr std::uintptr_t kAreaDamageEligibleBodyOffset = 0x01079130;  // NR16.635 (15.535 : 0x00f1cba0)
inline constexpr std::uint8_t kAreaDamageEligiblePrologue[16] = {  // NR16.635 lu a 0x1079120
    0x08, 0xc0, 0x40, 0xf9, 0x68, 0x00, 0x00, 0xb4, 0xe0, 0x03, 0x00, 0x12, 0xc0, 0x03, 0x5f, 0xd6,
};

// King-tower start action:
// ActionWaitToActivate runtime checks its condition, then calls f23110.
inline constexpr std::uintptr_t kTowerTargetSetOffset = 0x010ba8e0;  // NR16.635 (15.535 : 0x00f5c894)
inline constexpr std::uintptr_t kActionDispatchOffset = 0x01080544;  // NR16.635 (15.535 : 0x00f23110)
inline constexpr std::uintptr_t kActionSpawnToLocationExecuteOffset = 0x00e7b864;
inline constexpr std::uintptr_t kActionSpawnToLocationStaticVtableOffset = 0x01894588;
inline constexpr std::size_t kActionSpawnToLocationDataOffset = 0xf0;
// ActionSpawnToLocation mode 1 creates its child through the concrete object
// manager entry at f2ffb8.  The f24188 caller reaches this function only after
// the exact request has produced the child; its LR and caller-frame request
// slot therefore form a synchronous, pointer-exact causal bridge.  Mode 3
// uses a different path and is intentionally excluded by the caller guard.
inline constexpr std::uintptr_t kActionSpawnMode1ChildCreateOffset = 0x00f2ffb8;
inline constexpr std::uintptr_t kActionSpawnMode1ChildCreateReturnOffset = 0x00f24bb0;
inline constexpr std::size_t kActionSpawnMode1RequestSlotOffset = 0x68;
inline constexpr std::size_t kActionSpawnMode1RequestDataOffset = 0x00;
inline constexpr std::size_t kActionSpawnMode1RequestSourceOffset = 0x08;
inline constexpr std::size_t kActionSpawnMode1RequestBaseFromSlot = 0x48;
inline constexpr std::uintptr_t kPendingObjectAddOffset = 0x00f25928;
// NR16.635 (4bis) : mise a jour ActionWait 0x10b6110 (15.535 0xf587c4), meme structure : condition (donnees+0xf0)
// -> si vraie, lancement de donnees+0xf8 (16.635 : variante 0x10808f4 a 4 arguments au lieu d'ActionDispatch 0xf23110)
// -> fin d'action 0x106a210 (15.535 0xf0e3bc, identique : objet+0x10 = 1 puis vtable+0xd8, ici « ret »).
// L'activation est donc detectee par le passage 0 -> 1 de objet_execution+0x10 pendant l'appel (crochet C, sans pont).
inline constexpr std::uintptr_t kActionWaitUpdateOffset = 0x010b6110;  // NR16.635 (15.535 : 0x00f587c4), prologue identique
inline constexpr std::uintptr_t kActionWaitDispatchCallOffset = 0x010b6178;  // NR16.635 bl 0x10808f4 (15.535 : 0x00f5881c bl 0xf23110)
inline constexpr std::uintptr_t kActionWaitDispatchReturnOffset = 0x010b617c;  // NR16.635 (15.535 : 0x00f58820)
// Donnees ActionWait : constructeur 16.635 0xfbfb48 / 15.535 0xe824e0 identiques (vtable puis +0xf0/+0xf8 = 0) ;
// la fabrique 0xfbfbec (emplacement 0x1a48190 de cette famille) construit l'objet d'execution 0x10b60e4 -> 0x1a55418.
inline constexpr std::uintptr_t kActionWaitStaticVtableOffset = 0x01a48058;  // NR16.635 (15.535 : 0x01894fb0)
inline constexpr std::uintptr_t kActionWaitRuntimeVtableOffset = 0x01a55418;  // NR16.635 (15.535 : 0x018a1a40) ; +0x20 = mise a jour 0x10b6110
inline constexpr std::size_t kActionRuntimeFinishedOffset = 0x10;  // NR16.635 = 15.535 (fin d'action : strb 1, [objet,#0x10])
inline constexpr std::size_t kActionWaitConditionOffset = 0xf0;
inline constexpr std::size_t kActionWaitOnActivateActionOffset = 0xf8;
inline constexpr std::size_t kActionRuntimeStaticDataOffset = 0x18;
inline constexpr std::size_t kActionRuntimeOwnerOffset = 0x20;

inline constexpr std::uint8_t kActionDispatchPrologue[16] = {
    0x42, 0x03, 0x00, 0xb4, 0xfd, 0x7b, 0xbd, 0xa9, 0xf6, 0x57, 0x01, 0xa9, 0xf4, 0x4f, 0x02, 0xa9,
};
inline constexpr std::uint8_t kActionSpawnToLocationExecutePrologue[16] = {
    0xff, 0x83, 0x03, 0xd1, 0xfd, 0x7b, 0x08, 0xa9, 0xfc, 0x6f, 0x09, 0xa9, 0xfa, 0x67, 0x0a, 0xa9,
};
inline constexpr std::uint8_t kActionSpawnMode1ChildCreatePrologue[16] = {
    0xfd, 0x7b, 0xbc, 0xa9, 0xf7, 0x0b, 0x00, 0xf9, 0xf6, 0x57, 0x02, 0xa9, 0xf4, 0x4f, 0x03, 0xa9,
};
inline constexpr std::uint8_t kPendingObjectAddPrologue[16] = {
    0x08, 0x00, 0x40, 0xf9, 0x02, 0xe0, 0x41, 0x39, 0xe3, 0x03, 0x1f, 0x2a, 0x04, 0x21, 0x40, 0xf9,
};
inline constexpr std::uint8_t kActionWaitUpdatePrologue[16] = {  // NR16.635 lu a 0x10b6110 (identique a 15.535)
    0xfd, 0x7b, 0xbc, 0xa9, 0xf7, 0x0b, 0x00, 0xf9, 0xf6, 0x57, 0x02, 0xa9, 0xf4, 0x4f, 0x03, 0xa9,
};
inline constexpr std::uint8_t kActionWaitDispatchCallFingerprint[16] = {  // NR16.635 lu a 0x10b6178
    0xdf, 0x29, 0xff, 0x97, 0xe0, 0x03, 0x13, 0xaa, 0xf4, 0x4f, 0x43, 0xa9, 0xf7, 0x0b, 0x40, 0xf9,
};

// ActionChangeGameObjectData exact static object and execution entry.
inline constexpr std::uintptr_t kChangeGameObjectDataVtableOffset = 0x01a3feb8;  // NR16.635 (15.535 : 0x0188cc98)
inline constexpr std::uintptr_t kChangeGameObjectDataExecuteOffset = 0x00f93844;  // NR16.635 (15.535 : 0x00e58638)
inline constexpr std::uintptr_t kChangeMutationCallOffset = 0x00f93884;  // NR16.635 (15.535 : 0x00e58678)
inline constexpr std::size_t kChangeNewCharacterDataOffset = 0xf0;
inline constexpr std::size_t kChangeNewProjectileDataOffset = 0xf8;
inline constexpr std::size_t kChangeResetTargetOffset = 0x100;
inline constexpr std::uint8_t kChangeGameObjectDataExecutePrologue[16] = {  // NR16.635 lu a 0xf93844
    0xfd, 0x7b, 0xbd, 0xa9, 0xf5, 0x0b, 0x00, 0xf9, 0xf4, 0x4f, 0x02, 0xa9, 0xfd, 0x03, 0x00, 0x91,
};
inline constexpr std::uint8_t kChangeMutationCallFingerprint[16] = {  // NR16.635 lu a 0xf93884
    0x00, 0x01, 0x3f, 0xd6, 0xd3, 0x02, 0x00, 0xb4, 0xe0, 0x03, 0x15, 0xaa, 0xf1, 0xde, 0x03, 0x94,
};

constexpr bool exact_transform_transition(std::uintptr_t old_data, std::uintptr_t new_data,
                                          std::uintptr_t expected_character_data,
                                          std::uintptr_t expected_projectile_data) {
  if (old_data == 0 || new_data == 0 || old_data == new_data) {
    return false;
  }
  const bool character_match = expected_character_data != 0 && new_data == expected_character_data;
  const bool projectile_match = expected_projectile_data != 0 && new_data == expected_projectile_data;
  return character_match != projectile_match;
}

static_assert(classify_resource_delta(kResourceWholeDeltaOffset, kPeriodicResourceReturnOffset) ==
              ResourceDeltaCause::Periodic);
static_assert(classify_resource_delta(kResourceWholeDeltaOffset, kDeathOwnerResourceReturnOffset) ==
              ResourceDeltaCause::DeathOwner);
static_assert(classify_resource_delta(kResourceFixedDeltaOffset, kDeathOpponentResourceReturnOffset) ==
              ResourceDeltaCause::DeathOpponent);
static_assert(requested_resource_delta_fixed(ResourceDeltaCause::Periodic, 1) == 10000);
static_assert(exact_area_effect_object(3, 0x01a4f9a0));  // NR16.635
static_assert(exact_spawn_attach_path(kCharacterSpawnHelperOffset, kSpawnAttachHelperReturnOffset));

struct PendingSpawnChildIdentity {
  std::uintptr_t data_pointer = 0;
  std::uintptr_t vtable_offset = 0;
  std::int32_t data_global_id = 0;
};

constexpr std::uint32_t bind_pending_spawn_native_id(std::uint32_t stored, std::uint32_t observed,
                                                    bool exact_creation) {
  return stored == 0 && exact_creation ? observed : stored;
}

constexpr bool pending_spawn_native_id_reused(std::uint32_t created, std::uint32_t current) {
  return created != 0 && current != 0 && created != current;
}

// A deferred proof does not own its native allocation. An uncommitted child
// can be destroyed and its address reused by another concrete object type.
// Data alone is insufficient (native character transforms can change it):
// require a later tick, a different concrete vtable AND different data.
// Same-type reuse and genuine late commits retain the existing strict check.
constexpr bool pending_spawn_address_reused(const PendingSpawnChildIdentity &created,
                                            const PendingSpawnChildIdentity &current,
                                            std::int32_t created_tick, std::int32_t current_tick) {
  return created_tick >= 0 && current_tick > created_tick && created.data_pointer != 0 &&
         current.data_pointer != 0 && created.vtable_offset != 0 && current.vtable_offset != 0 &&
         created.data_global_id != 0 && current.data_global_id != 0 &&
         created.vtable_offset != current.vtable_offset && created.data_pointer != current.data_pointer &&
         created.data_global_id != current.data_global_id;
}

} // namespace cr_remaining_runtime
