"""Genere probe/nulls_reader.c a partir de cr_reader.c avec les offsets Null's Royale 16.635 (arm64).
Offsets pris dans la source de la sonde Null's (FirstLight_CR_16635/native_runner/probe/cr_replay_probe.cpp)
et verifies en direct (probe/NULLS_READER.md). Lecture seule : /proc/<pid>/mem en pread."""
import re, sys, pathlib
src = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
out = src
def rep(a, b, count=1):
    global out
    n = out.count(a)
    assert n == count, (n, a[:80])
    out = out.replace(a, b)

def body_replace(signature, new_body):
    """Remplace tout le corps d'une fonction C (de sa signature a l'accolade fermante en colonne 0)."""
    global out
    i = out.index(signature)
    j = out.index("\n}\n", i) + 3
    out = out[:i] + new_body.strip("\n") + "\n" + out[j:]

# --- processus / bibliotheque
rep('const char *pkg = "com.supercell.clashroyale";', 'const char *pkg = "nullsroyale.rel.free";')
rep('"sondelight-oot.v1|com.supercell.clashroyale|x86_64|%s|%s|%d|0x%llx"', '"sondelight-oot.v1|nullsroyale.rel.free|arm64-v8a|%s|%s|%d|0x%llx"')
rep('''    unsigned long lo = 0, hi = 0; char perms[5] = {0};
    if (sscanf(line, "%lx-%lx %4s", &lo, &hi, perms) != 3) continue;''','''    unsigned long lo = 0, hi = 0, fileoff = 0; char perms[5] = {0};
    if (sscanf(line, "%lx-%lx %4s %lx", &lo, &hi, perms, &fileoff) < 3) continue;''')
# libg arm64 sous traduction MuMu : aucun segment 'x', la base est la projection a l'offset 0
rep('''    if (g_base == 0 && perms[2] == 'x' && strstr(line, "/lib/x86_64/libg.so") != NULL) {''','''    if (g_base == 0 && fileoff == 0 && strstr(line, "/lib/arm64/libg.so") != NULL) {''')
rep('''    if (strstr(line, "/lib/x86_64/libg.so") != NULL) {''','''    if (strstr(line, "/lib/arm64/libg.so") != NULL) {''')

# --- joueur (read_player_state NR16.635)
rep("p->elixir = r_s32(p->player + 0x360);", "p->elixir = r_s32(p->player + 0x2f8);")
rep("read_vec(p->player, 0x268, MAX_HAND, &p->hand)", "read_vec(p->player, 0x210, MAX_HAND, &p->hand)")
rep("read_vec(p->player, 0x278, MAX_CYCLE, &p->cycle)", "read_vec(p->player, 0x220, MAX_CYCLE, &p->cycle)")
# --- cartes : id data+0x40, cout data+0x148, forme slot+0x1c (1 evo, 2 heros)
rep('''  if (data == 0 || !readable(data, 0x48)) return 0;
  return r_s32(data + 0x44);''','''  if (data == 0 || !readable(data, 0x44)) return 0;
  return r_s32(data + 0x40);''')
rep('''  if (data == 0 || !readable(data + 0x150, 4)) return -1;
  int32_t cost = r_s32(data + 0x150);''','''  if (data == 0 || !readable(data + 0x148, 4)) return -1;
  int32_t cost = r_s32(data + 0x148);''')
# cardParameter : la sonde Null's appelle la fonction du jeu (libg+0xf671a0) ; on reproduit son resultat,
# releve en match (probe/nulls_proto/collect.py, 5905/5905 parametres identiques) :
#   cout << 28 | (emplacement + 1) << 22 | niveau 0x3c00 (Miroir copie : 0x4000) | forme
#   heros (slot+0x1c & 2)          : forme 2 | 0x100000
#   emplacement evo (slot+0x1c & 1, hors Miroir) : 0x80000 | (progression + 1) << 7, forme 1 seulement quand l'evo est prete
body_replace("static uint32_t card_form_of(", '''static uint32_t card_form_of(uintptr_t slot, int32_t deck_slot, const int32_t *progress, int32_t progress_count) {
  if (slot == 0) return 0;
  uint32_t flags = readable(slot + 0x1c, 4) ? r32(slot + 0x1c) : 0;
  if ((flags & 2u) != 0) return 2;
  uintptr_t data = slot_card(slot);
  int32_t req = 0;
  if ((flags & 1u) != 0 && data != 0 && card_id_of(slot) != 28000006 && deck_slot >= 0 &&
      deck_slot < progress_count && find_evolution_form(data, NULL, &req) && progress[deck_slot] >= req) {
    return 1;  // emplacement evo du deck, evolution prete
  }
  return 0;
}''')
body_replace("static uint32_t card_packed_of(", '''static uint32_t card_packed_of(uintptr_t slot, int32_t deck_slot, const int32_t *progress, int32_t progress_count) {
  uintptr_t data = slot_card(slot);
  int32_t cost = card_cost_of(slot);
  if (data == 0 || cost < 0) return 0;
  uint32_t flags = readable(slot + 0x1c, 4) ? r32(slot + 0x1c) : 0;
  uint32_t form = card_form_of(slot, deck_slot, progress, progress_count) & 0xFu;
  uint32_t extra = 0;
  int32_t req = 0;
  if ((flags & 2u) != 0) {
    extra = 0x100000u;
  } else if (mirror_source(slot) != 0) {
    return ((uint32_t)cost << 28) | ((uint32_t)(deck_slot + 1) << 22) | 0x4000u;  // Miroir : copie niveau +1
  } else if ((flags & 1u) != 0 && deck_slot >= 0 && deck_slot < progress_count &&
             find_evolution_form(data, NULL, &req) && progress[deck_slot] >= 0) {
    extra = 0x80000u | ((uint32_t)(progress[deck_slot] + 1) << 7);
  }
  return ((uint32_t)cost << 28) | ((uint32_t)(deck_slot + 1) << 22) | extra | 0x3c00u | form;
}''')
# --- Miroir : copie la derniere carte jouee par le joueur, pointee en player+0x258 (doublon +0x270),
#     releve en match (watch_mirror.py : 295/295). Cout = cout de la carte copiee + 1, niveau +1 (0x4000).
body_replace("static int32_t card_cost_of(", '''static uintptr_t g_cur_player = 0;  // joueur dont on emet la main / le deck (pour le Miroir)

// Donnees de la carte copiee par le Miroir (0 si ce n'est pas un Miroir ou si rien n'a encore ete joue).
static uintptr_t mirror_source(uintptr_t slot) {
  uintptr_t data = slot_card(slot);
  if (data == 0 || !readable(data + 0x40, 4) || r_s32(data + 0x40) != 28000006 || g_cur_player == 0) return 0;
  uintptr_t src = r64(g_cur_player + 0x258);
  if (src == 0 || src == data || !readable(src + 0x148, 4)) return 0;
  int32_t id = r_s32(src + 0x40);
  if (!(id >= 26000000 && id < 29000000)) return 0;
  return src;
}

static int32_t card_cost_of(uintptr_t slot) {
  uintptr_t data = slot_card(slot);
  if (data == 0 || !readable(data + 0x148, 4)) return -1;
  int32_t cost = r_s32(data + 0x148);
  uintptr_t src = mirror_source(slot);
  if (src != 0) cost = r_s32(src + 0x148) + 1;
  return (cost >= 0 && cost <= 15) ? cost : -1;
}''')
rep("    struct Player *p = &players[owner];\n    int32_t progress[MAX_DECK];\n    int32_t prog_n = read_evo_progress(p, progress, MAX_DECK);\n    bput(b, \"%s{\\\"owner\\\":%d,\\\"accountId\\\"",
    "    struct Player *p = &players[owner];\n    g_cur_player = p->player;\n    int32_t progress[MAX_DECK];\n    int32_t prog_n = read_evo_progress(p, progress, MAX_DECK);\n    bput(b, \"%s{\\\"owner\\\":%d,\\\"accountId\\\"")

# Miroir : commandCardId = carte copiee (comme la sonde Null's)
rep('             emitted ? "," : "", i, index, card, card, packed, cost);',
    '             emitted ? "," : "", i, index, card, mirror_source(slot) ? r_s32(mirror_source(slot) + 0x40) : card, packed, cost);')
rep('             emitted ? "," : "", i, card, card, packed, cost);',
    '             emitted ? "," : "", i, card, mirror_source(slot) ? r_s32(mirror_source(slot) + 0x40) : card, packed, cost);')
# progression des evolutions : vecteur int32 en owner+0x2e8 (data, cap +0x2f0, count +0x2f4), source NR16.635
rep("if (p == NULL || p->player == 0 || !readable(p->player + 0x350, 0x10)) return -1;",
    "if (p == NULL || p->player == 0 || !readable(p->player + 0x2e8, 0x10)) return -1;")
rep("uintptr_t data = r64(p->player + 0x350);\n  int32_t count = r_s32(p->player + 0x35c);",
    "uintptr_t data = r64(p->player + 0x2e8);\n  int32_t count = r_s32(p->player + 0x2f4);")
# forme d'evolution : global id du candidat +0x40 (CR +0x44) ; cycles +0x2bc et metadonnees +0x2e0 identiques
rep("      int32_t gid = r_s32(cand + 0x44);", "      int32_t gid = r_s32(cand + 0x40);")

# --- capacites heros/champions (read_champion_controller NR16.635)
rep("    uintptr_t ctrl = r64(p->player + 0x410 + (size_t)slot_idx * 8);",
    "    uintptr_t ctrl = r64(p->player + 0x3a0 + (size_t)slot_idx * 8);")
rep("if (!readable(sel_char, 0x48) || !readable(sel_char + 0x720, 8)) { ab_valid = 0; break; }",
    "if (!readable(sel_char, 0x48) || !readable(sel_char + 0x710, 8)) { ab_valid = 0; break; }")
rep("    uintptr_t ability_data = r64(sel_char + 0x720);\n    if (ability_data == 0 || !readable(ability_data, 0x48)) { ab_valid = 0; break; }",
    "    uintptr_t ability_data = r64(sel_char + 0x710);\n    if (ability_data == 0 || !readable(ability_data, 0xbc)) { ab_valid = 0; break; }")
# charges max et recharge configuree lues dans les donnees de capacite (+0xb0 / +0xb8), comme la sonde Null's
rep("    int32_t max_chg = (rem_chg >= 0) ? (rem_chg > 1 ? rem_chg : 1) : 0;",
    "    int32_t max_chg = r_s32(ability_data + 0xb0);\n"
    "    if (r_s32(ability_data + 0xb8) != cfg_cd) { ab_valid = 0; break; }\n"
    "    if ((max_chg > 0 && (rem_chg < 0 || rem_chg > max_chg)) || (max_chg <= 0 && rem_chg != -1)) { ab_valid = 0; break; }")
rep("      int32_t mcid = readable(member + 0xd4, 4) ? r_s32(member + 0xd0) : 0;",
    "      int32_t mcid = readable(member + 0xb0, 4) ? r_s32(member + 0xac) : 0;")
rep("    int32_t sel_gid = r_s32(sel_char + 0x44);", "    int32_t sel_gid = r_s32(sel_char + 0x40);")
rep("      int32_t bgid = (cdata && readable(cdata + 0x48, 4)) ? r_s32(cdata + 0x44) : 0;",
    "      int32_t bgid = (cdata && readable(cdata + 0x44, 4)) ? r_s32(cdata + 0x40) : 0;")

# --- objets (read_native_entity_identity NR16.635) : owner +0x78, x/y +0x7c/+0x80, cible +0x84/+0x88,
#     objectIndex/secondaryIndex +0x94/+0x98, cardId +0xac
OBJ = [("r_s32(o + 0x9c)", "r_s32(o + 0x78)"), ("r_s32(o + 0xa0)", "r_s32(o + 0x7c)"), ("r_s32(o + 0xa4)", "r_s32(o + 0x80)"),
       ("r_s32(o + 0xa8)", "r_s32(o + 0x84)"), ("r_s32(o + 0xac)", "r_s32(o + 0x88)"), ("r_s32(o + 0xd0)", "r_s32(o + 0xac)"),
       ("r_s32(o + 0xb8)", "r_s32(o + 0x94)"), ("r_s32(o + 0xbc)", "r_s32(o + 0x98)")]
# remplacement simultane (evite que 0xac -> 0x88 puis 0xd0 -> 0xac se melangent)
pat = re.compile("|".join(re.escape(a) for a, _ in OBJ))
m = dict(OBJ)
out = pat.sub(lambda mo: m[mo.group(0)], out)
# --- complements de vue : offsets NR16.635 (documentes dans third_party/sfnet/data/client_sources_v7.json)
rep('r_s32(o + 0xb0), r_s32(o + 0xb4), r_s32(o + 0xcc));', 'r_s32(o + 0x8c), r_s32(o + 0x90), r_s32(o + 0xa8));')
rep('r_s32(o + 0x120), r_s32(o + 0x124), r_s32(o + 0x144), r_s32(o + 0x148), (unsigned long long)r64(o + 0xd8));',
    'r_s32(o + 0xf8), r_s32(o + 0xfc), r_s32(o + 0x11c), r_s32(o + 0x120), (unsigned long long)r64(o + 0xb0));')
rep("    int32_t x = r_s32(c + 0x2c), y = r_s32(c + 0x30), seq = r_s32(c + 0x50);",
    "    int32_t x = r_s32(c + 0x28), y = r_s32(c + 0x2c), seq = r_s32(c + 0x50);")
rep("    int32_t id = r_s32(card + 0x44), deck_id = 0;", "    int32_t id = r_s32(card + 0x40), deck_id = 0;")
rep("    uintptr_t ctrl = r64(players[owner].player + 0x410 + (size_t)k * 8);",
    "    uintptr_t ctrl = r64(players[owner].player + 0x3a0 + (size_t)k * 8);")
rep("// Null's a d'autres offsets : voir make_nulls_reader.py.", "// (offsets ci-dessus : Clash Royale ; ceux de Null's sont dans make_nulls_reader.py)")
out = out.replace("owner = r_s32(pointer + 0x9c);", "owner = r_s32(pointer + 0x78);")
out = out.replace("if (!readable(pointer, 0xa0)) return;", "if (!readable(pointer, 0x9c)) return;")

# --- PV : composant 2 avec lien retour vers l'objet (sans vtable, comme la sonde Null's)
body_replace("static int read_hp(uintptr_t object", '''static int read_hp(uintptr_t object, int32_t *hp, int32_t *max_hp) {
  uintptr_t comps = r64(object + 0x18);
  int32_t cap = r_s32(object + 0x20), count = r_s32(object + 0x24);
  if (count < 0 || cap < count || cap > 32 || (count > 0 && comps == 0)) return 0;
  if (count <= 2 || !readable(comps + 16, 8) || r64(comps + 16) == 0) return 0;
  uintptr_t comp = r64(comps + 16);
  if (r64(comp + 8) != object) return 0;
  *hp = r_s32(comp + 0x10);
  *max_hp = r_s32(comp + 0x14);
  return *max_hp >= 0;
}''')
body_replace("static int read_shield(uintptr_t object", '''static int read_shield(uintptr_t object, int32_t *shield, int32_t *max_shield) {
  uintptr_t comps = r64(object + 0x18);
  int32_t cap = r_s32(object + 0x20), count = r_s32(object + 0x24);
  if (count <= 2 || cap < count || cap > 32 || comps == 0) return 0;
  uintptr_t comp = r64(comps + 16);
  if (comp == 0 || r64(comp + 8) != object || !readable(comp, 0x34)) return 0;
  *shield = r_s32(comp + 0x2c);
  *max_shield = r_s32(comp + 0x30);
  return *max_shield > 0 && *shield >= 0 && *shield <= *max_shield;
}''')
# Miroir apres un heros : la sonde donne la forme heros (candidat de forme 2 dans data+0x258, id +0x40)
rep("static int32_t card_cost_of(uintptr_t slot) {", """static uintptr_t g_cur_slots = 0; static int32_t g_cur_slot_count = 0;  // deck du joueur emis

static int32_t hero_form_id(uintptr_t card_data) {
  if (card_data == 0 || !readable(card_data + 0x258, 0x10)) return 0;
  uintptr_t vec = r64(card_data + 0x258);
  int32_t n = r_s32(card_data + 0x264);
  if (n <= 0 || n > 16 || vec == 0 || !readable(vec, (size_t)n * 8)) return 0;
  for (int32_t i = 0; i < n; ++i) {
    uintptr_t cand = r64(vec + (size_t)i * 8);
    if (cand == 0 || !readable(cand, 0x2e8)) continue;
    uintptr_t meta = r64(cand + 0x2e0);
    if (meta != 0 && readable(meta + 0x64, 4) && r_s32(meta + 0x64) == 2) return r_s32(cand + 0x40);
  }
  return 0;
}

// Carte jouee par le Miroir (commandCardId) : la carte copiee, en forme heros si elle vient d'un emplacement heros.
static int32_t mirror_command_id(uintptr_t slot, int32_t card) {
  uintptr_t src = mirror_source(slot);
  if (src == 0) return card;
  for (int32_t i = 0; i < g_cur_slot_count && g_cur_slots; ++i) {
    uintptr_t s = r64(g_cur_slots + (size_t)i * 8);
    if (s == 0 || slot_card(s) != src) continue;
    if (readable(s + 0x1c, 4) && (r32(s + 0x1c) & 2u)) { int32_t h = hero_form_id(src); if (h > 0) return h; }
    break;
  }
  return r_s32(src + 0x40);
}

static int32_t card_cost_of(uintptr_t slot) {""")
rep("    g_cur_player = p->player;\n", "    g_cur_player = p->player; g_cur_slots = p->slots.data; g_cur_slot_count = p->slots.count;\n")
for a in ('             emitted ? "," : "", i, index, card, mirror_source(slot) ? r_s32(mirror_source(slot) + 0x40) : card, packed, cost);',
          '             emitted ? "," : "", i, card, mirror_source(slot) ? r_s32(mirror_source(slot) + 0x40) : card, packed, cost);'):
    rep(a, a.replace("mirror_source(slot) ? r_s32(mirror_source(slot) + 0x40) : card", "mirror_command_id(slot, card)"))
# --- vtables NR16.635 (base = projection de libg a l'offset 0) : Character/Projectile/AreaEffect d'apres la
#     source de la sonde Null's, KingTower et composants releves en match (commandes vtables / compdiag).
#     Auxiliary / TypeSix non releves : 1 = ne correspond jamais (repli sur les regles par identifiant).
for a, b in (("static const uintptr_t kCharacterVtable = 0x01cac170;", "static const uintptr_t kCharacterVtable = 0x01a4fbb8;"),
             ("static const uintptr_t kKingTowerVtable = 0x01cace08;", "static const uintptr_t kKingTowerVtable = 0x01a50840;"),
             ("static const uintptr_t kProjectileVtable = 0x01cac908;", "static const uintptr_t kProjectileVtable = 0x01a50348;"),
             ("static const uintptr_t kAreaEffectVtable = 0x01cabf58;", "static const uintptr_t kAreaEffectVtable = 0x01a4f9a0;"),
             ("static const uintptr_t kAuxiliaryVtable = 0x01cac398;", "static const uintptr_t kAuxiliaryVtable = 1;"),
             ("static const uintptr_t kTypeSixVtable = 0x01cac6f0;", "static const uintptr_t kTypeSixVtable = 1;"),
             ("static const uintptr_t kCompType0Vtable = 0x01cb3108;", "static const uintptr_t kCompType0Vtable = 0x01a558b0;"),
             ("static const uintptr_t kCompType3Vtable = 0x01cb3090;", "static const uintptr_t kCompType3Vtable = 0x01a55838;")):
    rep(a, b)
# references par identifiant : proprietaire en +0x78 (CR +0x9c)
rep("    owner = r_s32(c + 0x9c);", "    owner = r_s32(c + 0x78);")

# --- projectile (read_native_projectile NR16.635) : source +0x100, cible +0x108, poursuite +0x110,
#     destination +0x120/+0x124, fin +0x170, etape de rappel +0x189 (si vitesse de retour data+0x1b0 > 0)
body_replace("static int read_projectile(", '''static int read_projectile(const uintptr_t *objects, int32_t count, uintptr_t o, struct Proj *p) {
  memset(p, 0, sizeof(*p));
  if (!readable(o, 0x190) || r64(o) != g_base + kProjectileVtable) return 0;
  uintptr_t data = r64(o + 0x48);
  if (data == 0 || !readable(data, 0x1b4)) return 0;
  uint32_t pdgid = r32(data + 0x40);
  if (pdgid == 0) return 0;
  p->dgid = pdgid;
  resolve_ref(objects, count, r64(o + 0x100), &p->source);
  resolve_ref(objects, count, r64(o + 0x108), &p->target);
  resolve_ref(objects, count, r64(o + 0x110), &p->secondary);
  p->dx = r_s32(o + 0x120);
  p->dy = r_s32(o + 0x124);
  if (r_s32(data + 0x1b0) > 0) {
    uint8_t stage = r8(o + 0x189);
    if (stage > 1) return 0;
    p->drag_stage = stage + 1;
  }
  uint8_t terminal = r8(o + 0x170);
  if (terminal > 1) return 0;
  p->terminal = terminal;
  return 1;
}''')
# --- zone de sort (LogicAreaEffectObject NR16.635) : vie restante +0x100, parent +0x120, unite suivie +0x128,
#     cible liee +0x130 ; rayon data+0x14c (fiche 16.635). Mode de suivi / degats non portes : 0.
body_replace("static int read_zone(", '''static int read_zone(const uintptr_t *objects, int32_t count, uintptr_t o, struct Zone *z) {
  memset(z, 0, sizeof(*z));
  if (!readable(o, 0x138) || r64(o) != g_base + kAreaEffectVtable) return 0;
  uintptr_t data = r64(o + 0x48);
  if (data == 0 || !readable(data, 0x150)) return 0;
  int32_t radius = r_s32(data + 0x14c);
  if (radius < 0 || radius > 20000) return 0;
  int32_t life = r_s32(o + 0x100);
  if (life < -1 || life > 600000) return 0;
  z->radius = radius;
  z->lifetime = life;
  resolve_ref(objects, count, r64(o + 0x120), &z->creator);
  resolve_ref(objects, count, r64(o + 0x128), &z->follow);
  resolve_ref(objects, count, r64(o + 0x130), &z->target);
  z->follow_mode = z->follow.has_value ? 1 : 0;
  return 1;
}''')
# --- deploiement (phase_runtime NR16.635) : compte a rebours objet+0x15c, duree CharacterData+0x490
body_replace("static int read_deploy(", '''static int read_deploy(uintptr_t o, struct Deploy *d) {
  memset(d, 0, sizeof(*d));
  if (r64(o) != g_base + kCharacterVtable || !readable(o, 0x164)) return 0;
  uintptr_t data = r64(o + 0x48);
  if (data == 0 || !readable(data, 0x494)) return 0;
  int32_t remaining = r_s32(o + 0x15c);
  if (remaining < 0 || remaining > 60000) return 0;
  int32_t time_ms = r_s32(data + 0x490);
  if (time_ms < 0 || time_ms > 60000) time_ms = 0;
  d->known = 1;
  d->has_time = time_ms > 0;
  d->deploying = remaining > 0;
  d->remaining = remaining;
  d->time_ms = time_ms;
  return 1;
}''')
# zone : degats non portes sur NR16.635 -> "unknown" plutot qu'un faux "none"
rep('      const char *damages = !zone.can_damage ? "none" : zone.hit_speed < 50 ? "one_shot" : "periodic";',
    '      const char *damages = "unknown";  // NR16.635 : champs de degats de la fiche zone non portes')
# read_rich_comps : meme disposition que CR (composant 0 : cible +0x10, etape +0x20 ; composant 3 : effets +0x18,
# nombre +0x24, invisibilite +0x34 ; effet : reste +0x08, buff +0x18, source +0x38) ; seules les vtables changent.
rep('''    uintptr_t data = r64(o + 0x48);
    uint32_t dgid = (data && readable(data + 0x48, 4)) ? r32(data + 0x44) : 0;
    if (dgid == 0 && data && readable(data + 0x44, 4)) dgid = r32(data + 0x40);
    int32_t shield = 0, mshield = 0;''','''    uintptr_t data = r64(o + 0x48);  // NR16.635 : donnees de l'objet, global id en data+0x40
    uint32_t dgid = (data && readable(data + 0x44, 4)) ? r32(data + 0x40) : 0;
    int32_t shield = 0, mshield = 0;''')

# --- camp : ordre moteur 0 puis 1 (comme libcrprobe) ; le pont trouve son camp lui-meme
rep("  if (local < 0) local = 1;", "  local = 0;  // Null's : joueurs emis dans l'ordre 0 puis 1, comme la sonde Null's")
rep("  if (local_by_hint || (local_by_readiness && known_account == 0)) {", "  if (0) {  // pas de memo partage avec cr_reader")


# --- diagnostic (lecture seule) : pointeurs du joueur qui menent a une carte (id en +0x40), pour trouver
#     la "derniere carte jouee" que copie le Miroir. Usage : "pfield <camp>"
rep('  } else if (strcmp(command, "observe") == 0 || strcmp(command, "observe-rich") == 0) {',
    '''  } else if (strncmp(command, "pfield ", 7) == 0) {
    int owner = atoi(command + 7) ? 1 : 0;
    uintptr_t m = current_manager();
    uintptr_t world = m ? r64(m + 0xa8) : 0;
    uintptr_t pl = world ? r64(world + 0xe0 + (size_t)owner * 8) : 0;
    bput(&b, "{\\"ok\\":%s,\\"fields\\":[", pl ? "true" : "false");
    int first = 1;
    for (size_t off = 0; pl && off < 0x800; off += 8) {
      uintptr_t v = r64(pl + off);
      if (v < 0x10000 || !readable(v + 0x40, 4)) continue;
      int32_t id = r_s32(v + 0x40);
      if (!((id >= 26000000 && id < 29000000) || (id >= 200000000 && id < 210000000))) continue;
      bput(&b, "%s[%u,%d]", first ? "" : ",", (unsigned)off, id);
      first = 0;
    }
    bput(&b, "]}");
  } else if (strcmp(command, "observe") == 0 || strcmp(command, "observe-rich") == 0) {''')

# commandes de diagnostic propres a CR 17.456 (offsets CR) : refusees plutot que de renvoyer des valeurs fausses
for cmd in ("proj_json(&b);", "pscan_json(&b);", "deploy_json(&b);"):
    rep("    " + cmd, '    bput(&b, "{\\"ok\\":false,\\"error\\":\\"CR-only diagnostic, not available in the Null\'s reader\\"}");')
# PV : une unite morte avec surplus de degats a des PV negatifs -> 0 (le contrat refuse les PV negatifs)
rep("  *max_hp = r_s32(comp + 0x14);\n  return *max_hp >= 0;", "  *max_hp = r_s32(comp + 0x14);\n  if (*hp < 0) *hp = 0;\n  return *max_hp >= 0;")
# diagnostic : drapeau de visibilite de main du moteur (methode cr_reader pour le joueur local)
rep("  int local_by_hint = 0;\n  {\n    const int32_t visible_zero", "  int local_by_hint = 0;\n  int32_t hv0 = hand_visibility(&players[0]), hv1 = hand_visibility(&players[1]);\n  {\n    const int32_t visible_zero")
rep('"\\"snapshotHandles\\":0,\\"count\\":%d,', '"\\"handVisibility\\":[%d,%d],\\"snapshotHandles\\":0,\\"count\\":%d,')
rep("         crowns[local], crowns[1 - local], count);", "         crowns[local], crowns[1 - local], hv0, hv1, count);")
# Compte connecte (joueur local) : pointeur statique libg+0x1b7d580 -> profil (vtable libg+0x1a26758), id (hi,lo) a +0x18/+0x1c.
# Lu dans le profil du client, pas dans la bataille : vaut pour n'importe quel compte et n'importe quel deck.
rep("static int32_t hand_visibility(const struct Player *p) {", """static const uintptr_t kLocalProfileSlot = 0x1b7d580, kLocalProfileVtable = 0x1a26758;
static long long local_account_id(void) {
  if (g_base == 0 || !readable(g_base + kLocalProfileSlot, 8)) return -1;
  uintptr_t prof = r64(g_base + kLocalProfileSlot);
  if (prof == 0 || !readable(prof, 0x30) || r64(prof) != g_base + kLocalProfileVtable) return -1;
  uint32_t hi = r32(prof + 0x18), lo = r32(prof + 0x1c);
  if (lo == 0 || r32(prof + 0x24) != lo) return -1;  // id repete a +0x24 : garde-fou
  return (long long)(((uint64_t)hi << 32) | lo);
}

static int32_t hand_visibility(const struct Player *p) {""")
rep('"\\"handVisibility\\":[%d,%d],', '"\\"handVisibility\\":[%d,%d],\\"localAccountId\\":%lld,')
rep("         crowns[local], crowns[1 - local], hv0, hv1, count);", "         crowns[local], crowns[1 - local], hv0, hv1, local_account_id(), count);")
# --- attestation : identifie le jeu cible (le launcher refuse ce lecteur en mode Clash Royale)
rep('''"{\\"ok\\":true,\\"attestation\\":{\\"probe_sha256\\":\\"%s\\",\\"libg_build_id\\":\\"%s\\","''',
    '''"{\\"ok\\":true,\\"attestation\\":{\\"package_name\\":\\"nullsroyale.rel.free\\",\\"abi\\":\\"arm64-v8a\\",\\"reader\\":\\"nulls_reader\\",\\"probe_sha256\\":\\"%s\\",\\"libg_build_id\\":\\"%s\\","''')
out = "// nulls_reader.c : GENERE par nulls_proto/make_nulls_reader.py a partir de cr_reader.c. Ne pas editer a la main.\n" + out
pathlib.Path(sys.argv[2]).write_text(out, encoding="utf-8")
print("ok", len(out))
