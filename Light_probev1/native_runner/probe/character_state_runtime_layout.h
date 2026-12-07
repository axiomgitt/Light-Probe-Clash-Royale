#pragma once

// Exact-build native LogicGameObject state-transition boundary for
// Null's Royale 15.535.13.
// NR16.635 : porte et prouve pour 16.635.1 (porter_character_state.py).
//
// This is a raw character-state producer.  It does not label a transition as
// an effect or movement stage until a card-scoped live golden joins the exact
// transition to its native movement/action boundary.

#include <cstddef>
#include <cstdint>

namespace cr_character_state_runtime {

constexpr const char *kSchema = "native-character-state-runtime.v1";
constexpr const char *kExpectedLibgSha256 = "0b580222e5a3502cf153bb5e6297ec32d2b154b605b777c74873dd75722e4eaa";  // NR16.635
constexpr const char *kExpectedLibgBuildId = "179ac4bd38c205bc5041d372a79f1c2f929b1c30";  // NR16.635

constexpr std::uintptr_t kStateSetterOffset = 0x01075d64;  // NR16.635 (15.535 : 0x00f18654)
constexpr std::uint8_t kStateSetterPrologue[16] = {  // NR16.635 lu a 0x1075d64
    0xff, 0x03, 0x02, 0xd1, 0xfd, 0x7b, 0x02, 0xa9, 0xfc, 0x6f, 0x03, 0xa9, 0xfa, 0x67, 0x04, 0xa9,
};

constexpr std::size_t kCharacterStateOffset = 0x11c;
constexpr std::size_t kMinimumCharacterBytes = kCharacterStateOffset + sizeof(std::int32_t);
constexpr std::int32_t kMinimumState = 0;
constexpr std::int32_t kMaximumState = 16;

// NR16.635 (2b) : deux cas d'origine du moteur, presents a l'identique en 15.535, qui ne sont pas des
// transitions publiables.  Ils ne sont ni publies ni comptes comme rejets ; tout autre ecart reste un rejet.
//
// Cas 1 - etat initial fixe AVANT l'inscription de l'unite dans la liste des objets.  Fonction de creation
// 0xe1f688 (15.535 0xcfd0f8) : elle appelle le changeur avec l'etat 11 (bl 0xe1fed4) ou 4 (bl 0xe1ff18) ;
// en 15.535 les deux branches partagent un seul bl a 0xcfd798.  L'ajout au gestionnaire vient ensuite
// (bl 0x10830e0 a 0xe1fc64 ; 15.535 bl 0xf25914 a 0xcfd7f8, corps identiques).  Adresses de retour :
constexpr std::uintptr_t kCreationStateReturnOffsets[2] = {0x00e1fed8, 0x00e1ff1c};  // NR16.635
//
// Cas 4 (ajoute avec accord de l'utilisateur, 23/11) - meme situation que le cas 1, par la fonction commune
// d'apparition 0x1081904 : changeur etat 4 a 0x1082224 sur x26 (retour 0x1082228), PUIS ajout au gestionnaire
// 0x10830e0 a 0x1082368 (x1 = x26).  15.535 : meme ordre dans 0xf19314 (changeur 0xf19ce0 / 0xf19d08 avant l'ajout
// 0xf25914 a 0xf19da0).  Vu en partie : Archer magique Heros 203000062 (partie30_diag, 4 fois).  Limite a l'appelant
// prouve ET a la transition 1 -> 4, unite absente de la liste des objets (meme condition que le cas 1).
constexpr std::uintptr_t kSpawnRequestStateReturnOffset = 0x01082228;  // NR16.635
constexpr std::int32_t kSpawnRequestPreviousState = 1;
constexpr std::int32_t kSpawnRequestRequestedState = 4;
//
// Cas 3 (ajoute avec accord de l'utilisateur, 22/11) - Garde du Petit prince, unite deja ajoutee a la liste EN
// ATTENTE du gestionnaire mais pas encore a la liste principale (+0x08) :
// - fonction 0x10b3640 : bl 0x10830e0 a 0x10b3850 (ajout -> methode +0x40 0x1083108, qui range l'objet a
//   gestionnaire+0x28, nombre +0x34, capacite +0x30), puis changeur etat 4 a 0x10b3880 (retour 0x10b3884) ;
// - fonction 0x10beeb4 : bl 0x10bff20 a 0x10bf71c, qui saute (b) a 0x10784c0 puis au changeur (etat 1 -> 1),
//   retour vu 0x10bf720.
// Vus en partie (partie27_garde, ticks 632 et 4 913).  Equivalent 15.535 non etabli avec certitude.
// Condition exigee : unite absente de la liste principale ET presente dans la liste en attente.
constexpr std::uintptr_t kPendingRegistrationReturnOffsets[2] = {0x010b3884, 0x010bf720};  // NR16.635
constexpr std::size_t kPendingDataOffset = 0x28;
constexpr std::size_t kPendingCapacityOffset = 0x30;
constexpr std::size_t kPendingCountOffset = 0x34;
//
// Cas 2 - demande ignoree par le moteur lui-meme.  Debut du changeur, identique dans les deux libg
// (0x1075d90..0x1075dbc / 0xf18680..0xf186ac) : si unite+0x15c >= 1, seuls les etats 8, 12 et 13
// (masque 0x3100, etat <= 13) sont acceptes ; sinon retour immediat, etat inchange.
constexpr std::size_t kStateLockOffset = 0x15c;
constexpr std::int32_t kStateLockMaximumAllowedState = 13;
constexpr std::uint32_t kStateLockAllowedMask = 0x3100;
constexpr std::size_t kMinimumLockBytes = kStateLockOffset + sizeof(std::int32_t);

constexpr bool state_lock_refuses(std::int32_t lock, std::int32_t requested) {
  return lock >= 1 && (requested < 0 || requested > kStateLockMaximumAllowedState ||
                       ((1u << static_cast<unsigned>(requested)) & kStateLockAllowedMask) == 0);
}
static_assert(!state_lock_refuses(0, 4) && state_lock_refuses(1, 4) && state_lock_refuses(1, 10) &&
              state_lock_refuses(1, 1) && !state_lock_refuses(1, 8) && !state_lock_refuses(1, 12) &&
              !state_lock_refuses(1, 13) && state_lock_refuses(1, 14));

constexpr std::int32_t kBanditCardId = 26000046;
constexpr std::int32_t kMegaKnightCardId = 26000055;
constexpr std::int32_t kEliteArcherCardId = 26000062;
constexpr std::int32_t kEliteArcherHeroFormCardId = 203000062;
constexpr std::int32_t kGoldenKnightCardId = 26000074;
constexpr std::int32_t kSuperHogCardId = 26000081;
constexpr std::int32_t kLittlePrinceCardId = 26000093;
constexpr std::int32_t kBossBanditCardId = 26000103;
// ChampionGuard is the row-115 LogicCharacter spawned by Little Prince's
// ActionSpawnGuard path.  It is intentionally retained as its own moving
// entity rather than being relabeled as the Little Prince.
constexpr std::int32_t kChampionGuardCardId = 26000115;

} // namespace cr_character_state_runtime
