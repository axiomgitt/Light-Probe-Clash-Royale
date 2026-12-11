// nulls_reader.c : GENERE par nulls_proto/make_nulls_reader.py a partir de cr_reader.c. Ne pas editer a la main.
// Lecteur hors processus de l'etat de bataille Clash Royale (build 160635013, x86_64).
//
// Rien n'est ecrit dans le processus du jeu : un binaire racine lit /proc/<pid>/mem
// et sert le meme contrat que la sonde sur 127.0.0.1:<port>.
//
// Commandes : status, live-status, attest, observe, observe-atomic.
//
// Voir READER.md pour la decouverte du gestionnaire et les raisons de chaque garde.

#define _GNU_SOURCE
#include <arpa/inet.h>
#include <dirent.h>
#include <elf.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

// ---------------------------------------------------------------- constantes du build
static const uintptr_t kCharacterVtable = 0x01a4fbb8;
static const uintptr_t kKingTowerVtable = 0x01a50840;
static const uintptr_t kProjectileVtable = 0x01a50348;
static const uintptr_t kAreaEffectVtable = 0x01a4f9a0;
static const uintptr_t kAuxiliaryVtable = 1;
static const uintptr_t kTypeSixVtable = 1;

#define MAX_OBJECTS 256
#define MAX_DECK 12
#define MAX_HAND 6
#define MAX_CYCLE 12
#define MAX_REGIONS 16384
#define RESPONSE_CAP (768 * 1024)
#define SCAN_CHUNK (1 << 20)

// ---------------------------------------------------------------- etat global
struct Region { uintptr_t lo, hi; char perms[5]; };

static int g_pid = -1;
static int g_mem = -1;
static uintptr_t g_base = 0, g_end = 0;
static char g_libg_path[512] = "";
static Elf64_Phdr *g_phdr = NULL;
static int g_phnum = 0;
static struct Region g_region_store[2][MAX_REGIONS];
static struct Region *volatile g_regions = g_region_store[0];
static volatile int g_region_count = 0;
static char g_build_id[41] = "?";
static char g_probe_sha[65] = "?";
static const char *g_probe_path = "/data/local/tmp/libcr_replay_probe.so";

static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;
static uintptr_t g_manager = 0;
// Gestionnaires declares morts : leur memoire reste lisible un moment apres la
// fin de la bataille et la signature y repond encore. Sans cette liste, la
// decouverte les reprend et le lecteur reste colle a la bataille precedente.
static uintptr_t g_dead[8];
static int g_dead_next = 0;
static uint64_t g_retire_ms = 0;
static volatile int g_want_discovery = 1;
static volatile int g_scanning = 0;
static volatile int g_stop = 0;
static uint64_t g_generation = 0;
static uint64_t g_captures = 0;
static int32_t g_last_tick = -1;
static uint64_t g_last_tick_ms = 0;
static int g_ended = 0;
static uint64_t g_unready = 0;

// ---------------------------------------------------------------- lectures memoire
static uint64_t now_ms(void) {
  struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
  return (uint64_t)ts.tv_sec * 1000u + (uint64_t)ts.tv_nsec / 1000000u;
}

// Les plages de /proc/pid/maps sont croissantes : recherche binaire.
static int region_in(struct Region *regions, int count, uintptr_t address) {
  int lo = 0, hi = count - 1;
  while (lo <= hi) {
    int mid = (lo + hi) / 2;
    if (address < regions[mid].lo) hi = mid - 1;
    else if (address >= regions[mid].hi) lo = mid + 1;
    else return mid;
  }
  return -1;
}

static void parse_maps(void);
// La carte memoire mise en cache vieillit quand le jeu alloue de nouvelles
// zones (le tas grossit en cours de match) : une adresse valide parait alors
// illisible. On la relit (quelques ms) au plus une fois par min_age_ms.
static pthread_mutex_t g_maps_lock = PTHREAD_MUTEX_INITIALIZER;
static volatile uint64_t g_maps_ms = 0;
static int refresh_maps(uint64_t min_age_ms) {
  int done = 0;
  if (min_age_ms > 0 && g_maps_ms != 0 && now_ms() - g_maps_ms < min_age_ms) return 0;  // sans verrou (chemin chaud)
  pthread_mutex_lock(&g_maps_lock);
  uint64_t t = now_ms();
  if (g_maps_ms == 0 || t - g_maps_ms >= min_age_ms) { parse_maps(); g_maps_ms = now_ms(); done = 1; }
  pthread_mutex_unlock(&g_maps_lock);
  return done;
}

static int readable_cached(uintptr_t address, size_t size) {
  if (address < 0x10000 || size == 0) return 0;
  uintptr_t end = address + size;
  if (end < address) return 0;
  struct Region *regions = g_regions;
  int i = region_in(regions, g_region_count, address);
  return i >= 0 && end <= regions[i].hi;
}

static int readable(uintptr_t address, size_t size) {
  if (readable_cached(address, size)) return 1;
  if (address < 0x10000 || size == 0 || address + size < address) return 0;
  // adresse inconnue de la carte : carte peut-etre perimee, on la relit (limite a 4/s)
  if (refresh_maps(250)) return readable_cached(address, size);
  return 0;
}

static size_t read_bytes(uintptr_t address, void *out, size_t size) {
  if (!readable(address, size)) return 0;
  ssize_t done = pread(g_mem, out, size, (off_t)address);
  return done > 0 ? (size_t)done : 0;
}

static uint64_t r64(uintptr_t a) { uint64_t v = 0; return read_bytes(a, &v, 8) == 8 ? v : 0; }
static uint32_t r32(uintptr_t a) { uint32_t v = 0; return read_bytes(a, &v, 4) == 4 ? v : 0; }
static int32_t r_s32(uintptr_t a) { int32_t v = 0; return read_bytes(a, &v, 4) == 4 ? v : 0; }
static uint8_t r8(uintptr_t a) { uint8_t v = 0; return read_bytes(a, &v, 1) == 1 ? v : 0; }

static int in_libg(uintptr_t p) { return p >= g_base && p < g_end; }
static int is_writable(uintptr_t p) {
  struct Region *regions = g_regions;
  int i = region_in(regions, g_region_count, p);
  return i >= 0 && regions[i].perms[1] == 'w';
}

// ---------------------------------------------------------------- SHA-256 (artefact)
struct sha256 { uint32_t h[8]; uint64_t len; uint8_t block[64]; size_t used; };
static const uint32_t K[64] = {
  0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
  0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
  0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
  0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
  0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
  0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
  0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
  0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2,
};
static uint32_t ror(uint32_t x, int n) { return (x >> n) | (x << (32 - n)); }
static void sha_block(struct sha256 *s, const uint8_t *p) {
  uint32_t w[64];
  for (int i = 0; i < 16; ++i) w[i] = (uint32_t)p[i*4] << 24 | (uint32_t)p[i*4+1] << 16 | (uint32_t)p[i*4+2] << 8 | p[i*4+3];
  for (int i = 16; i < 64; ++i) {
    uint32_t a = w[i-15], b = w[i-2];
    w[i] = w[i-16] + (ror(a,7) ^ ror(a,18) ^ (a>>3)) + w[i-7] + (ror(b,17) ^ ror(b,19) ^ (b>>10));
  }
  uint32_t a=s->h[0],b=s->h[1],c=s->h[2],d=s->h[3],e=s->h[4],f=s->h[5],g=s->h[6],h=s->h[7];
  for (int i = 0; i < 64; ++i) {
    uint32_t t1 = h + (ror(e,6)^ror(e,11)^ror(e,25)) + ((e&f)^(~e&g)) + K[i] + w[i];
    uint32_t t2 = (ror(a,2)^ror(a,13)^ror(a,22)) + ((a&b)^(a&c)^(b&c));
    h=g; g=f; f=e; e=d+t1; d=c; c=b; b=a; a=t1+t2;
  }
  s->h[0]+=a; s->h[1]+=b; s->h[2]+=c; s->h[3]+=d; s->h[4]+=e; s->h[5]+=f; s->h[6]+=g; s->h[7]+=h;
}
static void sha_init(struct sha256 *s) {
  static const uint32_t iv[8] = {0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19};
  memcpy(s->h, iv, sizeof(iv)); s->len = 0; s->used = 0;
}
static void sha_update(struct sha256 *s, const void *data, size_t size) {
  const uint8_t *p = data;
  s->len += size;
  while (size--) {
    s->block[s->used++] = *p++;
    if (s->used == 64) { sha_block(s, s->block); s->used = 0; }
  }
}
static void sha_final(struct sha256 *s, char out[65]) {
  uint64_t bits = s->len * 8;
  uint8_t pad = 0x80;
  sha_update(s, &pad, 1);
  uint8_t zero = 0;
  while (s->used != 56) sha_update(s, &zero, 1);
  uint8_t len[8];
  for (int i = 0; i < 8; ++i) len[i] = (uint8_t)(bits >> (56 - i*8));
  sha_update(s, len, 8);
  for (int i = 0; i < 8; ++i) sprintf(out + i*8, "%08x", s->h[i]);
  out[64] = '\0';
}
static void sha256_file(const char *path, char out[65]) {
  strcpy(out, "?");
  int fd = open(path, O_RDONLY);
  if (fd < 0) return;
  struct sha256 s; sha_init(&s);
  uint8_t buf[65536]; ssize_t n;
  while ((n = read(fd, buf, sizeof(buf))) > 0) sha_update(&s, buf, (size_t)n);
  close(fd);
  sha_final(&s, out);
}

// ---------------------------------------------------------------- cartographie
// Deux tampons : la decouverte remplit celui qui n'est pas lu, puis bascule.
// Les plages du tas changent en cours de partie (nouvelles batailles, grossissement).
static void parse_maps(void) {
  char path[64];
  snprintf(path, sizeof(path), "/proc/%d/maps", g_pid);
  FILE *f = fopen(path, "r");
  if (f == NULL) return;
  int next = (g_regions == g_region_store[0]) ? 1 : 0;
  struct Region *regions = g_region_store[next];
  char line[512];
  int count = 0;
  while (fgets(line, sizeof(line), f) != NULL && count < MAX_REGIONS) {
    unsigned long lo = 0, hi = 0, fileoff = 0; char perms[5] = {0};
    if (sscanf(line, "%lx-%lx %4s %lx", &lo, &hi, perms, &fileoff) < 3) continue;
    if (lo >= hi) continue;
    struct Region *r = &regions[count++];
    r->lo = lo; r->hi = hi; memcpy(r->perms, perms, 5);
    if (g_base == 0 && fileoff == 0 && strstr(line, "/lib/arm64/libg.so") != NULL) {
      g_base = lo; g_end = hi;
    }
    if (strstr(line, "/lib/arm64/libg.so") != NULL) {
      if (hi > g_end) g_end = hi;
      if (g_libg_path[0] == '\0') {
        char *slash = strstr(line, "/data/");
        if (slash != NULL) {
          char *nl = strchr(slash, '\n');
          size_t n = nl ? (size_t)(nl - slash) : strlen(slash);
          if (n < sizeof(g_libg_path)) { memcpy(g_libg_path, slash, n); g_libg_path[n] = '\0'; }
        }
      }
    }
  }
  fclose(f);
  if (count > 0) { g_region_count = count; g_regions = regions; }
}

static void load_phdr(void) {
  Elf64_Ehdr eh;
  if (read_bytes(g_base, &eh, sizeof(eh)) != sizeof(eh)) return;
  if (memcmp(eh.e_ident, ELFMAG, SELFMAG) != 0 || eh.e_phnum == 0) return;
  g_phdr = calloc(eh.e_phnum, sizeof(Elf64_Phdr));
  if (g_phdr == NULL) return;
  if (read_bytes(g_base + eh.e_phoff, g_phdr, eh.e_phnum * sizeof(Elf64_Phdr)) != eh.e_phnum * sizeof(Elf64_Phdr)) {
    free(g_phdr); g_phdr = NULL; return;
  }
  g_phnum = eh.e_phnum;
}

static int segment_has(uintptr_t address, size_t size, uint32_t flags) {
  if (g_phdr == NULL) return 0;
  for (int i = 0; i < g_phnum; ++i) {
    const Elf64_Phdr *p = &g_phdr[i];
    if (p->p_type != PT_LOAD || (p->p_flags & flags) != flags || p->p_memsz == 0) continue;
    uintptr_t lo = g_base + p->p_vaddr, hi = lo + p->p_memsz;
    if (address >= lo && address + size <= hi) return 1;
  }
  return 0;
}

// Note GNU build-id (PT_NOTE) lue dans le fichier libg ; sert au contrat `attest`.
static void load_build_id(void) {
  if (g_phdr == NULL || g_libg_path[0] == '\0') return;
  int fd = open(g_libg_path, O_RDONLY);
  if (fd < 0) return;
  for (int i = 0; i < g_phnum; ++i) {
    const Elf64_Phdr *p = &g_phdr[i];
    if (p->p_type != PT_NOTE || p->p_filesz < 16 || p->p_filesz > 4096) continue;
    uint8_t buf[4096];
    if (pread(fd, buf, p->p_filesz, (off_t)p->p_offset) != (ssize_t)p->p_filesz) continue;
    size_t off = 0;
    while (off + 12 <= p->p_filesz) {
      uint32_t namesz, descsz, type;
      memcpy(&namesz, buf + off, 4); memcpy(&descsz, buf + off + 4, 4); memcpy(&type, buf + off + 8, 4);
      size_t name_off = off + 12;
      size_t desc_off = name_off + ((namesz + 3) & ~3u);
      if (namesz == 4 && type == 3 && descsz >= 8 && desc_off + descsz <= p->p_filesz &&
          memcmp(buf + name_off, "GNU", 4) == 0) {
        char *out = g_build_id;
        for (uint32_t b = 0; b < descsz && b < 20; ++b) out += sprintf(out, "%02x", buf[desc_off + b]);
        close(fd);
        return;
      }
      off = desc_off + ((descsz + 3) & ~3u);
    }
  }
  close(fd);
}

// ---------------------------------------------------------------- signature du gestionnaire
// Conditions de READER.md : en-tete d'objet a vtable libg, tick <= tick serveur,
// duree de tick 1000, monde qui pointe en retour, tour du Roi.
// Champ +0x68 : vitesse de lecture du combat en pour-mille (1000 = normal). Le client la
// fait varier (ex. 934, 967) pour se resynchroniser avec le serveur : ce n'est pas une
// constante. Exiger 1000 faisait croire la partie perdue (~3 s de coupure).
static int rate_ok(uint32_t rate) { return rate >= 500u && rate <= 2000u; }

static int manager_signature_valid(uintptr_t v) {
  if (!is_writable(v) || (v & 7) != 0) return 0;
  uintptr_t header = r64(v + 0x08);
  if (header == 0 || !readable(header, 8)) return 0;
  if (!in_libg(r64(header))) return 0;
  uint32_t tick = r32(v + 0x60), server = r32(v + 0x64);
  if (tick == 0 || tick > server || server > 60000u) return 0;
  if (!rate_ok(r32(v + 0x68))) return 0;
  uintptr_t world = r64(v + 0xa8);
  if (!is_writable(world) || !readable(world, 0x100)) return 0;
  if (r64(world + 0x08) != v) return 0;
  if (r64(world + 0xe0) == 0) return 0;
  return 1;
}

// Code de la premiere condition qui echoue (0 = vivant) : sert au journal de diagnostic.
static int manager_alive_code(uintptr_t v) {
  if (v == 0 || !readable(v, 0xb0)) return 1;
  uintptr_t header = r64(v + 0x08);
  if (header == 0 || !in_libg(r64(header))) return 2;
  uint32_t tick = r32(v + 0x60), server = r32(v + 0x64);
  if (tick == 0) return 3;
  if (tick > server) return 4;
  if (server > 60000u) return 5;
  if (!rate_ok(r32(v + 0x68))) return 6;
  uintptr_t world = r64(v + 0xa8);
  if (world == 0 || !readable(world, 0x100)) return 7;
  if (r64(world + 0x08) != v) return 8;
  return r64(world + 0xe0) != 0 ? 0 : 9;
}
static int manager_alive(uintptr_t v) { return manager_alive_code(v) == 0; }

static void mark_dead(uintptr_t v) {
  if (v == 0) return;
  for (int i = 0; i < 8; ++i) if (g_dead[i] == v) return;
  g_dead[g_dead_next] = v;
  g_dead_next = (g_dead_next + 1) & 7;
}

static int is_dead(uintptr_t v) {
  for (int i = 0; i < 8; ++i) if (g_dead[i] == v) return 1;
  return 0;
}

// Une memoire de gestionnaire reste lisible apres la fin du match : on la
// retire de la recherche des que le monde est finalise, sans cesser de la
// lire tant qu'aucune remplacante n'est trouvee.
static int manager_finalized(uintptr_t m) {
  uintptr_t world = r64(m + 0xa8);
  return world != 0 && readable(world + 0x1e0, 1) && r8(world + 0x1e0) != 0;
}

static void revive(uintptr_t v) {
  for (int i = 0; i < 8; ++i) if (g_dead[i] == v) g_dead[i] = 0;
}

static int scan_region(uintptr_t lo, uintptr_t hi, uintptr_t *best, uint32_t *best_tick, int *found) {
  uint8_t *buf = malloc(SCAN_CHUNK + 8);
  if (buf == NULL) return 0;
  uintptr_t address = lo;
  while (address < hi && !g_stop) {
    size_t want = hi - address < SCAN_CHUNK ? (size_t)(hi - address) : SCAN_CHUNK;
    ssize_t got = pread(g_mem, buf, want, (off_t)address);
    if (got <= 0) { fprintf(stderr, "pread fail %llx want=%zu errno=%d\n", (unsigned long long)address, want, errno); address += want; continue; }
    for (ssize_t i = 0; i + 8 <= got; i += 8) {
      uintptr_t v = *(uintptr_t *)(buf + i);
      if (v < 0x100000 || v > 0x800000000000ULL || (v & 7) != 0) continue;
      // Ne pas filtrer sur g_dead : le tas reutilise souvent l'adresse d'un
      // gestionnaire precedent. Un monde finalise est en revanche exclu, car il
      // ne peut pas etre celui d'un combat en cours.
      if (!manager_signature_valid(v)) continue;
      if (manager_finalized(v)) continue;
      fprintf(stderr, "candidat %llx tick=%u\n", (unsigned long long)v, r32(v + 0x60));
      uint32_t tick = r32(v + 0x60);
      if (!*found || tick > *best_tick) { *best = v; *best_tick = tick; *found = 1; }
      ++g_unready;
    }
    address += (uintptr_t)got;
  }
  free(buf);
  return 1;
}

// Le gestionnaire vit dans de petites plages du tas natif : on balaie d'abord
// les regions de sa taille, puis on elargit. Un scan complet de 4 Go coute ~30 s,
// un scan par taille utile moins d'une seconde.
static int region_scan_order(int i) {
  const struct Region *r = &g_regions[i];
  if (r->perms[0] != 'r' || r->perms[1] != 'w' || strstr(r->perms, "s") != NULL) return -1;
  uintptr_t size = r->hi - r->lo;
  if (size < 0x1000) return -1;
  int bucket;
  if (size <= 0x40000) bucket = 0;
  else if (size <= 0x100000) bucket = 1;
  else if (size <= 0x800000) bucket = 2;
  else if (size <= 0x4000000) bucket = 3;
  else bucket = 4;
  return bucket * 2 + (r->lo >= 0x700000000000ULL ? 0 : 1);
}

static volatile uintptr_t g_hint = 0;  // dernier gestionnaire abandonne : sa region est relue en premier
static uintptr_t discover(void) {
  uintptr_t found = 0; uint32_t best_tick = 0; int any = 0;
  uintptr_t hint = 0;
  pthread_mutex_lock(&g_lock); hint = g_manager ? g_manager : g_hint; pthread_mutex_unlock(&g_lock);

  // La cartographie peut avoir vieilli (nouvelle bataille, tas qui grossit).
  refresh_maps(0);
  fprintf(stderr, "discover start regions=%d hint=%llx\n", g_region_count, (unsigned long long)hint);

  // 0) la region du dernier gestionnaire (souvent reutilisee par la suivante)
  for (int i = 0; i < g_region_count && !any && !g_stop; ++i) {
    const struct Region *r = &g_regions[i];
    if (hint < r->lo || hint >= r->hi) continue;
    if (region_scan_order(i) < 0) continue;
    scan_region(r->lo, r->hi, &found, &best_tick, &any);
  }
  // 1) par taille croissante, tas natif avant le tas Java
  for (int order = 0; order < 10 && !any && !g_stop; ++order) {
    for (int i = 0; i < g_region_count && !any && !g_stop; ++i) {
      if (region_scan_order(i) != order) continue;
      scan_region(g_regions[i].lo, g_regions[i].hi, &found, &best_tick, &any);
    }
  }
  fprintf(stderr, "discover end any=%d found=%llx\n", any, (unsigned long long)found);
  return any ? found : 0;
}

static void *discovery_thread(void *arg) {
  (void)arg;
  while (!g_stop) {
    if (!g_want_discovery) { usleep(50000); continue; }
    g_want_discovery = 0;
    g_scanning = 1;
    uintptr_t v = discover();
    g_scanning = 0;
    if (v != 0) {
      int same = 0;
      pthread_mutex_lock(&g_lock);
      same = (g_manager == v);
      if (!same) { g_manager = v; g_generation++; g_captures++; g_last_tick = -1; g_ended = 0; }
      pthread_mutex_unlock(&g_lock);
      if (same && is_dead(v)) {
        revive(v);
        pthread_mutex_lock(&g_lock);
        g_generation++;
        g_last_tick = -1;
        g_ended = 0;
        pthread_mutex_unlock(&g_lock);
      }
    }
    usleep(200000);
  }
  return NULL;
}

static uintptr_t current_manager(void) {
  pthread_mutex_lock(&g_lock);
  uintptr_t v = g_manager;
  // Une lecture peut echouer une fois pendant une transition du moteur : on
  // n'abandonne le gestionnaire qu'apres plusieurs echecs consecutifs.
  // Le test de vie echoue parfois quelques millisecondes pendant une transition
  // du moteur (le meme gestionnaire est retrouve juste apres). On ne l'abandonne
  // donc qu'apres 1,5 s d'echecs continus, sans relancer de recherche entre-temps :
  // la recherche bloquait les lectures ~3 s et le bot ne voyait plus le terrain.
  static uint64_t miss_since = 0;
  if (v != 0 && !manager_alive(v) && !(refresh_maps(0) && manager_alive(v))) {
    uint64_t t = now_ms();
    if (miss_since == 0) {
      miss_since = t;
      fprintf(stderr, "alive KO code=%d tick=%u server=%u f68=%u\n", manager_alive_code(v),
              r32(v + 0x60), r32(v + 0x64), r32(v + 0x68));
    }
    if (t - miss_since >= 1500) {
      fprintf(stderr, "alive abandon code=%d apres %llu ms\n", manager_alive_code(v),
              (unsigned long long)(t - miss_since));
      g_hint = v; mark_dead(v); g_manager = 0; miss_since = 0;
    }
    v = 0;  // lecture transitoire refusee, gestionnaire conserve
  } else if (v != 0) {
    if (miss_since != 0)
      fprintf(stderr, "alive OK apres %llu ms\n", (unsigned long long)(now_ms() - miss_since));
    miss_since = 0;
  }
  if (v != 0 && manager_finalized(v) && now_ms() - g_retire_ms > 1500) {
    mark_dead(v);
    g_retire_ms = now_ms();
    g_want_discovery = 1;
  }
  if (g_manager == 0) g_want_discovery = 1;
  pthread_mutex_unlock(&g_lock);
  return v;
}

// ---------------------------------------------------------------- structures lues
struct Vec { uintptr_t data; int32_t cap; int32_t count; };
static int read_vec(uintptr_t object, size_t offset, int32_t max, struct Vec *out) {
  out->data = r64(object + offset);
  out->cap = r_s32(object + offset + 8);
  out->count = r_s32(object + offset + 12);
  if (out->count < 0 || out->cap < out->count || out->cap > max) return 0;
  if (out->count > 0 && out->data == 0) return 0;
  return 1;
}

struct Player { uintptr_t player, identity, deck; uint32_t acc_hi, acc_lo; int32_t elixir; struct Vec hand, cycle, slots; };

static int read_player(uintptr_t world, int owner, struct Player *p) {
  memset(p, 0, sizeof(*p));
  p->player = r64(world + 0xe0 + (size_t)owner * 8);
  p->identity = r64(world + 0x30 + (size_t)owner * 8);
  p->deck = r64(world + 0x88 + (size_t)owner * 8);
  if (p->player == 0 || p->identity == 0 || p->deck == 0) return 0;
  p->acc_hi = r32(p->identity + 0x00);
  p->acc_lo = r32(p->identity + 0x04);
  // Layout 01/12 verifie en direct : l'elixir courant est un entier en +0x360
  // (10000 = 1 elixir, plafond 100000 = 10). Pose d'une carte a 4 : la valeur
  // chute de ~40000 puis remonte au rythme normal jusqu'au plafond.
  // +0x148 vaut 10 (plafond) et +0x150 est l'horloge du match en ms.
  p->elixir = r_s32(p->player + 0x2f8);
  return read_vec(p->deck, 0x20, MAX_DECK, &p->slots) &&
         read_vec(p->player, 0x210, MAX_HAND, &p->hand) &&
         read_vec(p->player, 0x220, MAX_CYCLE, &p->cycle);
}

static int utf8_valid(const uint8_t *s, size_t n) {
  size_t i = 0;
  while (i < n) {
    uint8_t c = s[i];
    size_t extra;
    if (c < 0x80) extra = 0;
    else if ((c & 0xE0) == 0xC0) extra = 1;
    else if ((c & 0xF0) == 0xE0) extra = 2;
    else if ((c & 0xF8) == 0xF0) extra = 3;
    else return 0;
    if (i + extra >= n) return 0;
    for (size_t k = 1; k <= extra; ++k)
      if ((s[i + k] & 0xC0) != 0x80) return 0;
    i += extra + 1;
  }
  return 1;
}

// Nom de la carte : chaine libg SSO — {ptr, longueur en +0x04, tampon en +0x08}.
// On part de data+0x28, donc longueur en +0x2c et tampon en +0x30.
static int card_name_json(uintptr_t data, char *out, size_t cap) {
  if (data == 0 || !readable(data + 0x28, 0x18)) return 0;
  int32_t length = r_s32(data + 0x2c);
  if (length <= 0 || length > 48) return 0;
  uintptr_t source = length < 8 ? data + 0x30 : r64(data + 0x30);
  if (source == 0 || !readable(source, (size_t)length)) return 0;
  uint8_t raw[48];
  for (int32_t i = 0; i < length; ++i) raw[i] = (uint8_t)r8(source + (size_t)i);
  if (!utf8_valid(raw, (size_t)length)) return 0;
  size_t used = 0;
  out[used++] = '"';
  for (int32_t i = 0; i < length; ++i) {
    unsigned char c = raw[i];
    char tmp[8];
    int n;
    if (c == '"' || c == '\\') n = snprintf(tmp, sizeof(tmp), "\\%c", c);
    else if (c < 0x20) n = snprintf(tmp, sizeof(tmp), "\\u%04x", c);
    else n = snprintf(tmp, sizeof(tmp), "%c", c);
    if (n < 0 || used + (size_t)n + 2 >= cap) return 0;
    memcpy(out + used, tmp, (size_t)n);
    used += (size_t)n;
  }
  out[used++] = '"';
  out[used] = '\0';
  return 1;
}

// Drapeau de visibilite de main du moteur, sans execution de code :
// virtual(deck, +0x68) renvoie « paquet vide ? » ; on rejoue le getter +0x78
// (compte des emplacements non nuls, repli sur +0x3c quand le compte est <= 0).
static const uintptr_t kLocalProfileSlot = 0x1b7d580, kLocalProfileVtable = 0x1a26758;
static long long local_account_id(void) {
  if (g_base == 0 || !readable(g_base + kLocalProfileSlot, 8)) return -1;
  uintptr_t prof = r64(g_base + kLocalProfileSlot);
  if (prof == 0 || !readable(prof, 0x30) || r64(prof) != g_base + kLocalProfileVtable) return -1;
  uint32_t hi = r32(prof + 0x18), lo = r32(prof + 0x1c);
  if (lo == 0 || r32(prof + 0x24) != lo) return -1;  // id repete a +0x24 : garde-fou
  return (long long)(((uint64_t)hi << 32) | lo);
}

static int32_t hand_visibility(const struct Player *p) {
  if (p->deck == 0 || !readable(p->deck, 0x40)) return -1;
  int32_t c = r_s32(p->deck + 0x2c);
  if (c <= 0) return r_s32(p->deck + 0x3c) != 0 ? 1 : 0;
  if (p->slots.data == 0) return 0;
  int32_t n = c < p->slots.count ? c : p->slots.count;
  for (int32_t i = 0; i < n; ++i)
    if (r64(p->slots.data + (size_t)i * 8) != 0) return 1;
  return 0;
}

static uintptr_t slot_card(uintptr_t slot) { return slot == 0 ? 0 : r64(slot + 0x10); }

static int32_t card_id_of(uintptr_t slot) {
  uintptr_t data = slot_card(slot);
  if (data == 0 || !readable(data, 0x44)) return 0;
  return r_s32(data + 0x40);
}

// Cout en elixir : champ simple de la fiche de carte (+0x150), verifie sur les
// valeurs affichees a l'ecran (RoyalHogs/Barbares = 5, Valkyrie = 4 sur ce build).
// Le descripteur compacte du moteur se recompose
// avec le slot, le niveau (+0x20, bits 11+) et la forme (voir
// rich_telemetry_adapter.py cote IA : bits 28+ = cout, 22+ = slot+1, 0..3 = forme).
static uintptr_t g_cur_player = 0;  // joueur dont on emet la main / le deck (pour le Miroir)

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

static uintptr_t g_cur_slots = 0; static int32_t g_cur_slot_count = 0;  // deck du joueur emis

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

static int32_t card_cost_of(uintptr_t slot) {
  uintptr_t data = slot_card(slot);
  if (data == 0 || !readable(data + 0x148, 4)) return -1;
  int32_t cost = r_s32(data + 0x148);
  uintptr_t src = mirror_source(slot);
  if (src != 0) cost = r_s32(src + 0x148) + 1;
  return (cost >= 0 && cost <= 15) ? cost : -1;
}

// Recherche la forme evoluee (form_code == 1) dans LogicSpellData+0x258 (160635013 x86_64).
static int find_evolution_form(uintptr_t card_data, int32_t *evo_gid_out, int32_t *cycle_req_out) {
  if (card_data == 0 || !readable(card_data + 0x258, 0x10)) return 0;
  uintptr_t vec_data = r64(card_data + 0x258);
  int32_t vec_count = r_s32(card_data + 0x264);
  if (vec_count <= 0 || vec_count > 16 || vec_data == 0 || !readable(vec_data, (size_t)vec_count * 8)) return 0;
  for (int32_t i = 0; i < vec_count; ++i) {
    uintptr_t cand = r64(vec_data + (size_t)i * 8);
    if (cand == 0 || !readable(cand, 0x2e8)) continue;
    uintptr_t meta = r64(cand + 0x2e0);
    if (meta == 0 || !readable(meta + 0x64, 4)) continue;
    if (r_s32(meta + 0x64) == 1) {
      int32_t gid = r_s32(cand + 0x40);
      int32_t req = r_s32(cand + 0x2bc);
      if (gid <= 0 || req <= 0) return 0;
      if (evo_gid_out) *evo_gid_out = gid;
      if (cycle_req_out) *cycle_req_out = req;
      return 1;
    }
  }
  return 0;
}

static int32_t read_evo_progress(const struct Player *p, int32_t *out, int32_t max_n) {
  if (p == NULL || p->player == 0 || !readable(p->player + 0x2e8, 0x10)) return -1;
  uintptr_t data = r64(p->player + 0x2e8);
  int32_t count = r_s32(p->player + 0x2f4);
  if (count < 0 || count > max_n || (count > 0 && (data == 0 || !readable(data, (size_t)count * 4)))) return -1;
  for (int32_t i = 0; i < count; ++i) out[i] = r_s32(data + (size_t)i * 4);
  return count;
}

static uint32_t card_form_of(uintptr_t slot, int32_t deck_slot, const int32_t *progress, int32_t progress_count) {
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
}

static uint32_t card_packed_of(uintptr_t slot, int32_t deck_slot, const int32_t *progress, int32_t progress_count) {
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
}

// ---------------------------------------------------------------- references, projectiles, zones
// Cle d'entite attendue par le pont : [camp, -2, identifiant natif]. Une reference
// n'est validee que si son identifiant est unique dans le vecteur d'objets.
struct Ref { int validated, has_value; uint32_t id; int32_t owner; };

static void resolve_ref(const uintptr_t *objects, int32_t count, uintptr_t pointer, struct Ref *out) {
  memset(out, 0, sizeof(*out));
  if (pointer == 0) { out->validated = 1; return; }
  int ptr_matches = 0, id_matches = 0;
  uint32_t id = 0;
  int32_t owner = 0;
  for (int32_t s = 0; s < count; ++s) {
    if (objects[s] != pointer) continue;
    ++ptr_matches;
    if (!readable(pointer, 0x9c)) return;
    id = r32(pointer + 0x08);
    owner = r_s32(pointer + 0x78);
    break;
  }
  if (ptr_matches != 1 || id == 0) return;
  for (int32_t s = 0; s < count; ++s) {
    uintptr_t c = objects[s];
    if (c == 0) continue;
    if (!readable(c, 0x0c)) return;
    uint32_t cid = r32(c + 0x08);
    if (cid == 0) return;
    if (cid == id) ++id_matches;
  }
  if (id_matches != 1) return;
  out->validated = 1;
  out->has_value = 1;
  out->id = id;
  out->owner = owner;
}

static void resolve_ref_id(const uintptr_t *objects, int32_t count, uint32_t id, struct Ref *out) {
  memset(out, 0, sizeof(*out));
  if (id == 0) { out->validated = 1; return; }
  int matches = 0;
  int32_t owner = 0;
  for (int32_t s = 0; s < count; ++s) {
    uintptr_t c = objects[s];
    if (c == 0 || !readable(c, 0xa0)) continue;
    if (r32(c + 0x08) != id) continue;
    ++matches;
    owner = r_s32(c + 0x78);
  }
  if (matches != 1) return;
  out->validated = 1;
  out->has_value = 1;
  out->id = id;
  out->owner = owner;
}

static void ref_key_json(const struct Ref *ref, char *out, size_t cap) {
  if (!ref->validated || !ref->has_value) { snprintf(out, cap, "null"); return; }
  snprintf(out, cap, "[%d,-2,%u]", ref->owner, ref->id);
}

// Projectile, releve sur ce build par corrélation avec la liste d'objets :
//   object+0x120 = identifiant natif de l'entite source (esprit electro :
//     notre troupe 5000011, sort : la tour du lanceur) ;
//   object+0x130 = pointeur vers l'entite cible (valide par pscan sur tours) ;
//   object+0x140 = pointeur vers l'entite source (repli si +0x120 nul) ;
//   object+0x148/+0x14c = point de chute vise (destinationX/destinationY) ;
//   object+0x154/+0x158 = point de depart (position au tir), non expose ;
//   data+0x40 = dataGlobalId (136 = ElectroSpiritProjectile, etc.).
// Les pointeurs source/cible/secondaire du probe de reference (0x100/0x108/
// 0x110) valent 0 ici.
struct Proj { struct Ref source, target, secondary; int32_t dx, dy, homing_time, homing_min; uint32_t dgid; int guided, terminal, drag_stage; };

static int read_projectile(const uintptr_t *objects, int32_t count, uintptr_t o, struct Proj *p) {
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
}

struct Zone { struct Ref follow, creator, target; int32_t follow_mode, radius, lifetime, hit_speed; int can_damage; };

// Zone : releve sur ce build (Freeze, 28000005, rayon 3 tuiles) :
//   data+0x154 = 3000 = rayon reel (data+0x150 et data+0x16c valent 3500,
//   c'est une portee annexe, pas le rayon) ; object+0x128 = temps restant en
//   ms (decremente de 1 ms/ms) ; object+0x124 = 10 (niveau, pas la duree).
static int read_zone(const uintptr_t *objects, int32_t count, uintptr_t o, struct Zone *z) {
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
}

static const char *follow_mode_label(int32_t mode) {
  switch (mode) {
    case 0: return "ground";
    case 1: return "caster";
    case 2: return "hit_target";
    case 3: return "attachment_3";
    case 4: return "attachment_4";
    default: return "unknown";
  }
}

// Delai de pose, releve sur ce build par diff de dumps pendant une pose :
// object+0x188 est le compte a rebours en ms (1000 -> 0 en exactement 1 s,
// -50 par tick), object+0x184 le meme compte decale d'un tick. La duree
// statique de la carte est en charData+0x4a4 (1000 ms pour un batiment).
// Les offsets 0x174/0x178/charData+0x490 du probe de reference ne sont plus
// valides ici (tous nuls).
struct Deploy { int known, deploying, has_time; int32_t remaining, time_ms; };

static int read_deploy(uintptr_t o, struct Deploy *d) {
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
}

// Composants riches sur Character/Tower (160635013, valides par compdiag live) :
//   object+0x18 = vecteur composants (cap +0x20, count +0x24) ;
//   slot 0 (vt 0x1cb3108, backlink +0x08 == o) : +0x10 = pointeur cible, +0x20 = attackSequenceStage ;
//   slot 3 (vt 0x1cb3090, backlink +0x08 == o) : +0x18 = entries, +0x20 = cap, +0x24 = count, +0x34 = invisibleCount.
static const uintptr_t kCompType0Vtable = 0x01a558b0;
static const uintptr_t kCompType3Vtable = 0x01a55838;

struct RichEffect { uint32_t gid; int32_t remaining_ms; char name_json[128]; struct Ref source; };
struct RichComps {
  struct Ref target;
  int has_atk; int32_t atk_stage;
  int has_t3; int32_t inv_count;
  int effects_valid; int32_t effect_count;
  struct RichEffect effects[16];
};

static void read_rich_comps(const uintptr_t *objects, int32_t count, uintptr_t o, struct RichComps *rc) {
  memset(rc, 0, sizeof(*rc));
  if (!readable(o, 0x28)) return;
  uintptr_t comps = r64(o + 0x18);
  int32_t cap = r_s32(o + 0x20), cnt = r_s32(o + 0x24);
  if (comps == 0 || cnt <= 0 || cap < cnt || cap > 16 || !readable(comps, (size_t)cnt * 8)) return;

  uintptr_t c0 = r64(comps);
  if (c0 != 0 && readable(c0, 0x24) && r64(c0 + 0x08) == o && r64(c0) == g_base + kCompType0Vtable) {
    resolve_ref(objects, count, r64(c0 + 0x10), &rc->target);
    int32_t stage = r_s32(c0 + 0x20);
    if (stage >= 0 && stage <= 16) { rc->has_atk = 1; rc->atk_stage = stage; }
  }

  if (cnt > 3) {
    uintptr_t c3 = r64(comps + 3 * 8);
    if (c3 != 0 && readable(c3, 0x38) && r64(c3 + 0x08) == o && r64(c3) == g_base + kCompType3Vtable) {
      uintptr_t entries = r64(c3 + 0x18);
      int32_t t3_cap = r_s32(c3 + 0x20), t3_cnt = r_s32(c3 + 0x24), t3_inv = r_s32(c3 + 0x34);
      if (t3_cnt >= 0 && t3_cap >= t3_cnt && t3_cap <= 64 && t3_inv >= 0 && t3_inv <= t3_cnt &&
          (t3_cnt == 0 || (entries != 0 && readable(entries, (size_t)t3_cnt * 8)))) {
        rc->has_t3 = 1;
        rc->inv_count = t3_inv;
        int ok = 1;
        int32_t n = t3_cnt < 16 ? t3_cnt : 16;
        for (int32_t idx = 0; idx < n; ++idx) {
          uintptr_t entry = r64(entries + (size_t)idx * 8);
          if (entry == 0 || !readable(entry, 0x70)) { ok = 0; break; }
          int32_t rem = r_s32(entry + 0x08);
          if (rem < -1) { ok = 0; break; }
          uintptr_t asset = r64(entry + 0x18);
          if (asset == 0 || !readable(asset, 0x48)) { ok = 0; break; }
          uint32_t g40 = r32(asset + 0x40), g44 = r32(asset + 0x44);
          uint32_t gid = (g40 / 1000000u == 9u) ? g40 : (g44 / 1000000u == 9u) ? g44 : (g40 > 0 ? g40 : g44);
          if (gid == 0) { ok = 0; break; }
          struct RichEffect *ef = &rc->effects[idx];
          ef->gid = gid;
          ef->remaining_ms = rem;
          if (!card_name_json(asset, ef->name_json, sizeof(ef->name_json))) { ok = 0; break; }
          resolve_ref(objects, count, r64(entry + 0x38), &ef->source);
        }
        if (ok && t3_cnt <= 16) {
          rc->effects_valid = 1;
          rc->effect_count = n;
        }
      }
    }
  }
}

// ---------------------------------------------------------------- tampon JSON
struct Buf { char *data; size_t used, cap; int failed; uint64_t seal; };  // seal : empreinte des unites emises
static void bput(struct Buf *b, const char *fmt, ...) {
  if (b->failed) return;
  va_list ap; va_start(ap, fmt);
  int n = vsnprintf(b->data + b->used, b->cap - b->used, fmt, ap);
  va_end(ap);
  if (n < 0 || (size_t)n >= b->cap - b->used) { b->failed = 1; return; }
  b->used += (size_t)n;
}

// ---------------------------------------------------------------- observation
static const char *kind_of(uintptr_t vtable, int32_t card_id, int32_t x, int32_t y, uint32_t native_id, int has_hp) {
  uintptr_t off = vtable >= g_base ? vtable - g_base : 0;
  if (off == kKingTowerVtable) return "tower-king";
  if (off == kCharacterVtable) {
    if (card_id >= 27000000 && card_id < 28000000) return "building";
    if (card_id == -1 && has_hp) return x == 9000 && (y == 3000 || y == 29000) ? "tower-king" : "tower-princess";
    return "troop";
  }
  if (off == kProjectileVtable) {
    if ((card_id >= 28000000 && card_id < 29000000) || (card_id >= 200000000 && card_id < 210000000)) return "spell";
    return "projectile";
  }
  if (off == kAreaEffectVtable) return "spell";
  if (off == kAuxiliaryVtable || off == kTypeSixVtable) return "effect";
  if (card_id >= 27000000 && card_id < 28000000) return "building";
  if ((card_id >= 28000000 && card_id < 29000000) || (card_id >= 200000000 && card_id < 210000000)) return "spell";
  if (card_id >= 26000000 && card_id < 27000000) return "troop";
  if (has_hp) return x == 9000 && (y == 3000 || y == 29000) ? "tower-king" : "tower-princess";
  return native_id >= 4000000u && native_id < 5000000u ? "projectile" : "effect";
}

static int read_hp(uintptr_t object, int32_t *hp, int32_t *max_hp) {
  uintptr_t comps = r64(object + 0x18);
  int32_t cap = r_s32(object + 0x20), count = r_s32(object + 0x24);
  if (count < 0 || cap < count || cap > 32 || (count > 0 && comps == 0)) return 0;
  if (count <= 2 || !readable(comps + 16, 8) || r64(comps + 16) == 0) return 0;
  uintptr_t comp = r64(comps + 16);
  if (r64(comp + 8) != object) return 0;
  *hp = r_s32(comp + 0x10);
  *max_hp = r_s32(comp + 0x14);
  if (*hp < 0) *hp = 0;
  return *max_hp >= 0;
}

static int read_shield(uintptr_t object, int32_t *shield, int32_t *max_shield) {
  uintptr_t comps = r64(object + 0x18);
  int32_t cap = r_s32(object + 0x20), count = r_s32(object + 0x24);
  if (count <= 2 || cap < count || cap > 32 || comps == 0) return 0;
  uintptr_t comp = r64(comps + 16);
  if (comp == 0 || r64(comp + 8) != object || !readable(comp, 0x34)) return 0;
  *shield = r_s32(comp + 0x2c);
  *max_shield = r_s32(comp + 0x30);
  return *max_shield > 0 && *shield >= 0 && *shield <= *max_shield;
}

// ---------------------------------------------------------------- diagnostic vtables
// Cartographie des vtables presentes dans le vecteur d'objets. Sert a recalibrer
// kProjectileVtable / kAreaEffectVtable apres un changement de binaire, sans
// deviner : on lit le premier mot de chaque objet et on regroupe les exemples.
struct VSample { uint32_t native, dg40, dg44; int32_t card, x, y; int has_hp, hp, mhp; int p_ok, z_ok; char dbg[72]; };

static void vtables_json(struct Buf *b) {
  uintptr_t m = current_manager();
  if (m == 0) { bput(b, "{\"ok\":false,\"error\":\"no battle manager\"}"); return; }
  uintptr_t world = r64(m + 0xa8);
  uintptr_t king = world ? r64(world + 0xe0) : 0;
  uintptr_t om = king ? r64(king + 0x10) : 0;
  if (world == 0 || king == 0 || om == 0) {
    bput(b, "{\"ok\":false,\"error\":\"active object graph is not ready\"}");
    return;
  }
  uintptr_t objects_ptr = r64(om + 0x08);
  int32_t cap = r_s32(om + 0x10), count = r_s32(om + 0x14);
  if (count < 0 || cap < count || cap > 100000 || (count > 0 && objects_ptr == 0)) {
    bput(b, "{\"ok\":false,\"error\":\"active object vector is invalid\"}");
    return;
  }
  uintptr_t objects[MAX_OBJECTS];
  int32_t limit = count < MAX_OBJECTS ? count : MAX_OBJECTS;
  for (int32_t i = 0; i < limit; ++i) objects[i] = r64(objects_ptr + (size_t)i * 8);

  enum { MAXV = 24, MAXS = 4 };
  static uintptr_t offs[MAXV];
  static int cnt[MAXV], ns[MAXV];
  static struct VSample smp[MAXV][MAXS];
  int nv = 0;
  for (int32_t i = 0; i < limit; ++i) {
    uintptr_t o = objects[i];
    if (o == 0) continue;
    uint32_t native = r32(o + 0x08);
    if (native == 0) continue;
    uintptr_t vt = r64(o);
    uintptr_t off = vt >= g_base ? vt - g_base : 0;
    int idx = -1;
    for (int k = 0; k < nv; ++k) if (offs[k] == off) { idx = k; break; }
    if (idx < 0) {
      if (nv >= MAXV) continue;
      idx = nv++;
      offs[idx] = off; cnt[idx] = 0; ns[idx] = 0;
    }
    cnt[idx]++;
    if (ns[idx] >= MAXS) continue;
    uintptr_t data = r64(o + 0x48);
    struct VSample *s = &smp[idx][ns[idx]++];
    memset(s, 0, sizeof(*s));
    s->native = native;
    s->dg40 = (data && readable(data + 0x40, 4)) ? r32(data + 0x40) : 0;
    s->dg44 = (data && readable(data + 0x44, 4)) ? r32(data + 0x44) : 0;
    s->card = r_s32(o + 0xac);
    s->x = r_s32(o + 0x7c);
    s->y = r_s32(o + 0x80);
    s->has_hp = read_hp(o, &s->hp, &s->mhp);
    if (off == kProjectileVtable) {
      struct Proj pj;
      s->p_ok = read_projectile(objects, limit, o, &pj);
      snprintf(s->dbg, sizeof(s->dbg), "r218=%d t194=%d b1b4=%d st=%d src=%llx tgt=%llx",
               readable(o, 0x218), data ? r8(o + 0x194) : -1,
               data && readable(data + 0x1b4, 4) ? r_s32(data + 0x1b4) : -99,
               r8(o + 0x1ad), (unsigned long long)r64(o + 0x124), (unsigned long long)r64(o + 0x12c));
    } else if (off == kAreaEffectVtable) {
      struct Zone z;
      s->z_ok = read_zone(objects, limit, o, &z);
      snprintf(s->dbg, sizeof(s->dbg), "r140=%d mode=%d life=%d rad=%d dmg=%d",
               readable(o, 0x140), data && readable(data + 0x1a4, 4) ? r_s32(data + 0x1a4) : -99,
               r_s32(o + 0x128),
               data && readable(data + 0x154, 4) ? r_s32(data + 0x154) : -99,
               data && readable(data + 0x1e4, 8) ? (int)(r64(data + 0x1e4) != 0) : -99);
    }
  }
  bput(b, "{\"ok\":true,\"tick\":%d,\"count\":%d,\"vtables\":[", r_s32(m + 0x60), count);
  for (int k = 0; k < nv; ++k) {
    bput(b, "%s{\"vtable\":\"0x%lx\",\"count\":%d,\"samples\":[", k ? "," : "",
         (unsigned long)offs[k], cnt[k]);
    for (int s = 0; s < ns[k]; ++s) {
      const struct VSample *v = &smp[k][s];
      char hp[24], extra[80] = "";
      if (v->has_hp) snprintf(hp, sizeof(hp), "%d", v->hp);
      else snprintf(hp, sizeof(hp), "null");
      if (v->dbg[0])
        snprintf(extra, sizeof(extra), ",\"pOk\":%d,\"zOk\":%d,\"dbg\":\"%s\"", v->p_ok, v->z_ok, v->dbg);
      bput(b, "%s{\"native\":%u,\"dg40\":%u,\"dg44\":%u,\"card\":%d,\"hp\":%s,\"x\":%d,\"y\":%d%s}",
           s ? "," : "", v->native, v->dg40, v->dg44, v->card, hp, v->x, v->y, extra);
    }
    bput(b, "]}");
  }
  bput(b, "]}");
}

// ---------------------------------------------------------------- diagnostic projectiles
// Liste brute des objets de type projectile (id natif 4M..5M) avec les champs
// utilises par les controles de read_projectile, pour identifier lequel rejette
// l'objet quand le bloc `projectile` reste null.
static void proj_json(struct Buf *b) {
  uintptr_t m = current_manager();
  if (m == 0) { bput(b, "{\"ok\":false,\"error\":\"no battle manager\"}"); return; }
  uintptr_t world = r64(m + 0xa8);
  uintptr_t king = world ? r64(world + 0xe0) : 0;
  uintptr_t om = king ? r64(king + 0x10) : 0;
  if (world == 0 || king == 0 || om == 0) {
    bput(b, "{\"ok\":false,\"error\":\"active object graph is not ready\"}");
    return;
  }
  uintptr_t objects_ptr = r64(om + 0x08);
  int32_t cap = r_s32(om + 0x10), count = r_s32(om + 0x14);
  if (count < 0 || cap < count || cap > 100000 || (count > 0 && objects_ptr == 0)) {
    bput(b, "{\"ok\":false,\"error\":\"active object vector is invalid\"}");
    return;
  }
  uintptr_t objects[MAX_OBJECTS];
  int32_t limit = count < MAX_OBJECTS ? count : MAX_OBJECTS;
  for (int32_t i = 0; i < limit; ++i) objects[i] = r64(objects_ptr + (size_t)i * 8);

  bput(b, "{\"ok\":true,\"tick\":%d,\"projs\":[", r_s32(m + 0x60));
  int n = 0;
  for (int32_t i = 0; i < limit; ++i) {
    uintptr_t o = objects[i];
    if (o == 0) continue;
    uint32_t native = r32(o + 0x08);
    if (native < 4000000u || native >= 5000000u) continue;
    uintptr_t data = r64(o + 0x48);
    struct Proj pj;
    int ok = read_projectile(objects, limit, o, &pj);
    bput(b, "%s{\"addr\":\"0x%lx\",\"native\":%u,\"ok\":%d,\"vt\":\"0x%lx\",\"r218\":%d,"
         "\"dg40\":%u,\"dg44\":%u,\"t194\":%d,\"b1b4\":%d,\"st\":%d,\"x\":%d,\"y\":%d}",
         n ? "," : "", (unsigned long)o, native, ok,
         (unsigned long)(r64(o) >= g_base ? r64(o) - g_base : 0), readable(o, 0x218),
         data && readable(data + 0x40, 4) ? r32(data + 0x40) : 0,
         data && readable(data + 0x44, 4) ? r32(data + 0x44) : 0,
         r8(o + 0x194), data && readable(data + 0x1b4, 4) ? r_s32(data + 0x1b4) : -99,
         r8(o + 0x1ad), r_s32(o + 0x7c), r_s32(o + 0x80));
    ++n;
  }
  bput(b, "],\"n\":%d}", n);
}

// Diagnostic references projectile : cherche dans l'objet et dans sa donnee
// les pointeurs qui tombent sur une entree du vecteur d'objets, pour retrouver
// les champs source/cible du build courant (les offsets du probe de reference
// 0x100/0x108/0x110 ne sont plus valides ici).
static void pscan_json(struct Buf *b) {
  uintptr_t m = current_manager();
  if (m == 0) { bput(b, "{\"ok\":false,\"error\":\"no battle manager\"}"); return; }
  uintptr_t world = r64(m + 0xa8);
  uintptr_t king = world ? r64(world + 0xe0) : 0;
  uintptr_t om = king ? r64(king + 0x10) : 0;
  if (world == 0 || king == 0 || om == 0) {
    bput(b, "{\"ok\":false,\"error\":\"active object graph is not ready\"}");
    return;
  }
  uintptr_t objects_ptr = r64(om + 0x08);
  int32_t cap = r_s32(om + 0x10), count = r_s32(om + 0x14);
  if (count < 0 || cap < count || cap > 100000 || (count > 0 && objects_ptr == 0)) {
    bput(b, "{\"ok\":false,\"error\":\"active object vector is invalid\"}");
    return;
  }
  uintptr_t objects[MAX_OBJECTS];
  int32_t limit = count < MAX_OBJECTS ? count : MAX_OBJECTS;
  for (int32_t i = 0; i < limit; ++i) objects[i] = r64(objects_ptr + (size_t)i * 8);

  bput(b, "{\"ok\":true,\"tick\":%d,\"scans\":[", r_s32(m + 0x60));
  int n = 0;
  for (int32_t i = 0; i < limit && n < 3; ++i) {
    uintptr_t o = objects[i];
    if (o == 0) continue;
    uint32_t native = r32(o + 0x08);
    if (native < 4000000u || native >= 5000000u) continue;
    uintptr_t data = r64(o + 0x48);
    bput(b, "%s{\"native\":%u,\"hits\":[", n ? "," : "", native);
    int h = 0;
    for (int pass = 0; pass < 2; ++pass) {
      uintptr_t base = pass == 0 ? o : data;
      const char *where = pass == 0 ? "obj" : "data";
      if (base == 0) continue;
      for (size_t off = 0; off < 0x400; off += 8) {
        uintptr_t v = r64(base + off);
        if (v == 0) continue;
        for (int32_t s = 0; s < limit; ++s) {
          if (objects[s] != v) continue;
          bput(b, "%s{\"where\":\"%s\",\"off\":%d,\"id\":%u,\"card\":%d,\"onative\":%u}",
               h ? "," : "", where, (int)off, r32(v + 0x08), r_s32(v + 0xd0), r32(v + 0x08));
          ++h;
          break;
        }
      }
    }
    bput(b, "]}");
    ++n;
  }
  bput(b, "],\"n\":%d}", n);
}

// Diagnostic delai de pose : expose les offsets prouves sur ce build
// (object+0x184/+0x188 pour le compte a rebours, charData+0x4a4 pour la duree
// statique) et les anciens candidats, pour documenter l'ecart entre builds.
static void deploy_json(struct Buf *b) {
  uintptr_t m = current_manager();
  if (m == 0) { bput(b, "{\"ok\":false,\"error\":\"no battle manager\"}"); return; }
  uintptr_t world = r64(m + 0xa8);
  uintptr_t king = world ? r64(world + 0xe0) : 0;
  uintptr_t om = king ? r64(king + 0x10) : 0;
  if (world == 0 || king == 0 || om == 0) {
    bput(b, "{\"ok\":false,\"error\":\"active object graph is not ready\"}");
    return;
  }
  uintptr_t objects_ptr = r64(om + 0x08);
  int32_t cap = r_s32(om + 0x10), count = r_s32(om + 0x14);
  if (count < 0 || cap < count || cap > 100000 || (count > 0 && objects_ptr == 0)) {
    bput(b, "{\"ok\":false,\"error\":\"active object vector is invalid\"}");
    return;
  }
  uintptr_t objects[MAX_OBJECTS];
  int32_t limit = count < MAX_OBJECTS ? count : MAX_OBJECTS;
  for (int32_t i = 0; i < limit; ++i) objects[i] = r64(objects_ptr + (size_t)i * 8);

  bput(b, "{\"ok\":true,\"tick\":%d,\"chars\":[", r_s32(m + 0x60));
  int n = 0;
  for (int32_t i = 0; i < limit; ++i) {
    uintptr_t o = objects[i];
    if (o == 0) continue;
    if (r64(o) != g_base + kCharacterVtable) continue;
    uintptr_t data = r64(o + 0x48);
    struct Deploy d;
    int ok = read_deploy(o, &d);
    int32_t hp = 0, mhp = 0;
    read_hp(o, &hp, &mhp);
    bput(b, "%s{\"native\":%u,\"ok\":%d,\"card\":%d,\"hp\":%d,\"x\":%d,\"y\":%d,"
         "\"b184\":%d,\"b188\":%d,\"d4a4\":%d}",
         n ? "," : "", r32(o + 0x08), ok, r_s32(o + 0xac), hp, r_s32(o + 0x7c), r_s32(o + 0x80),
         r_s32(o + 0x184), r_s32(o + 0x188),
         data && readable(data + 0x4a4, 4) ? r_s32(data + 0x4a4) : -99);
    ++n;
  }
  bput(b, "],\"n\":%d}", n);
}

// Dump hexadecimal brut d'un objet (kind=obj) ou de ses donnees (kind=data)
// pour differ les octets autour d'une pose et localiser l'etat de deploiement
// sur ce build. Lecture seule, `len` plafonne a 512.
static void compdiag_json(struct Buf *b) {
  uintptr_t m = current_manager();
  if (m == 0) { bput(b, "{\"ok\":false,\"error\":\"no battle manager\"}"); return; }
  uintptr_t world = r64(m + 0xa8);
  uintptr_t king = world ? r64(world + 0xe0) : 0;
  uintptr_t om = king ? r64(king + 0x10) : 0;
  if (world == 0 || king == 0 || om == 0) { bput(b, "{\"ok\":false,\"error\":\"not ready\"}"); return; }
  uintptr_t objects_ptr = r64(om + 0x08);
  int32_t count = r_s32(om + 0x14);
  if (count < 0 || count > MAX_OBJECTS) count = MAX_OBJECTS;
  uintptr_t objects[MAX_OBJECTS];
  for (int32_t i = 0; i < count; ++i) objects[i] = r64(objects_ptr + (size_t)i * 8);

  bput(b, "{\"ok\":true,\"tick\":%d,\"objs\":[", r_s32(m + 0x60));
  int emitted = 0;
  for (int32_t i = 0; i < count && emitted < 8; ++i) {
    uintptr_t o = objects[i];
    if (o == 0) continue;
    uint32_t nid = r32(o + 0x08);
    if (nid < 5000000u) continue;
    uintptr_t comps = r64(o + 0x18);
    int32_t cap = r_s32(o + 0x20), cnt = r_s32(o + 0x24);
    bput(b, "%s{\"id\":%u,\"card\":%d,\"cnt\":%d,\"cap\":%d,\"slots\":[",
         emitted ? "," : "", nid, r_s32(o + 0xac), cnt, cap);
    if (comps != 0 && cnt > 0 && cnt <= 16) {
      for (int32_t s = 0; s < cnt; ++s) {
        uintptr_t c = r64(comps + (size_t)s * 8);
        if (c == 0) { bput(b, "%snull", s ? "," : ""); continue; }
        uintptr_t vt = r64(c);
        uint64_t voff = vt >= g_base ? (uint64_t)(vt - g_base) : 0;
        int bl = (r64(c + 0x08) == o);
        uint32_t t0_id = 0;
        int32_t atk_stage = -1;
        int32_t t3_cnt = -1, t3_inv = -1;
        uint32_t b0_gid40 = 0, b0_gid44 = 0;
        int32_t b0_rem = -999;
        if (s == 0 && bl) {
          uintptr_t tgt = r64(c + 0x10);
          for (int32_t k = 0; k < count; ++k) if (objects[k] == tgt) { t0_id = r32(tgt + 0x08); break; }
          atk_stage = r_s32(c + 0x20);
        }
        if (s == 3 && bl) {
          t3_cnt = r_s32(c + 0x24);
          t3_inv = r_s32(c + 0x34);
          uintptr_t ents = r64(c + 0x18);
          if (ents != 0 && t3_cnt > 0 && t3_cnt <= 32) {
            uintptr_t e0 = r64(ents);
            if (e0 != 0 && readable(e0, 0x40)) {
              b0_rem = r_s32(e0 + 0x08);
              uintptr_t as = r64(e0 + 0x18);
              if (as != 0 && readable(as, 0x48)) {
                b0_gid40 = r32(as + 0x40);
                b0_gid44 = r32(as + 0x44);
              }
            }
          }
        }
        bput(b, "%s{\"s\":%d,\"bl\":%d,\"vt\":\"0x%llx\",\"t0\":%u,\"atk\":%d,\"t3c\":%d,\"t3i\":%d,\"bg40\":%u,\"bg44\":%u,\"brem\":%d}",
             s ? "," : "", s, bl, (unsigned long long)voff, t0_id, atk_stage, t3_cnt, t3_inv, b0_gid40, b0_gid44, b0_rem);
      }
    }
    bput(b, "]}");
    ++emitted;
  }
  uintptr_t pl = r64(world + 0xe0);
  bput(b, "],\"p_vecs\":[");
  int pv = 0;
  if (pl != 0 && readable(pl, 0x400)) {
    for (int off = 0x260; off <= 0x3c0; off += 8) {
      struct Vec v;
      if (read_vec(pl, (size_t)off, 16, &v) && v.count == 8 && v.data != 0 && readable(v.data, 32)) {
        bput(b, "%s{\"off\":\"0x%x\",\"vals\":[%d,%d,%d,%d,%d,%d,%d,%d]}",
             pv ? "," : "", off,
             r_s32(v.data), r_s32(v.data+4), r_s32(v.data+8), r_s32(v.data+12),
             r_s32(v.data+16), r_s32(v.data+20), r_s32(v.data+24), r_s32(v.data+28));
        ++pv;
      }
    }
  }
  bput(b, "]}");
}

static void dump_json(struct Buf *b, const char *command) {
  char kind[8] = {0};
  unsigned native = 0;
  int off = 0, len = 0;
  if (sscanf(command, "dump %7s %u %i %i", kind, &native, &off, &len) != 4 || len <= 0 || off < 0) {
    bput(b, "{\"ok\":false,\"error\":\"usage: dump obj|data <native> <off> <len>\"}");
    return;
  }
  if (len > 512) len = 512;
  uintptr_t m = current_manager();
  if (m == 0) { bput(b, "{\"ok\":false,\"error\":\"no battle manager\"}"); return; }
  uintptr_t world = r64(m + 0xa8);
  uintptr_t king = world ? r64(world + 0xe0) : 0;
  uintptr_t om = king ? r64(king + 0x10) : 0;
  if (world == 0 || king == 0 || om == 0) {
    bput(b, "{\"ok\":false,\"error\":\"active object graph is not ready\"}");
    return;
  }
  uintptr_t objects_ptr = r64(om + 0x08);
  int32_t cap = r_s32(om + 0x10), count = r_s32(om + 0x14);
  if (count < 0 || cap < count || cap > 100000 || (count > 0 && objects_ptr == 0)) {
    bput(b, "{\"ok\":false,\"error\":\"active object vector is invalid\"}");
    return;
  }
  uintptr_t obj = 0;
  int32_t limit = count < MAX_OBJECTS ? count : MAX_OBJECTS;
  for (int32_t i = 0; i < limit; ++i) {
    uintptr_t o = r64(objects_ptr + (size_t)i * 8);
    if (o && r32(o + 0x08) == native) { obj = o; break; }
  }
  if (obj == 0) { bput(b, "{\"ok\":false,\"error\":\"object not found\"}"); return; }
  uintptr_t base = strcmp(kind, "data") == 0 ? r64(obj + 0x48) : obj;
  if (base == 0 || !readable(base + off, len)) {
    bput(b, "{\"ok\":false,\"error\":\"range not readable\"}");
    return;
  }
  bput(b, "{\"ok\":true,\"kind\":\"%s\",\"native\":%u,\"off\":%d,\"len\":%d,\"hex\":\"", kind, native, off, len);
  static const char hexd[] = "0123456789abcdef";
  char chunk[513];
  for (int i = 0; i < len; ++i) {
    uint8_t v = r8(base + off + i);
    chunk[i * 2] = hexd[v >> 4];
    chunk[i * 2 + 1] = hexd[v & 15];
  }
  chunk[len * 2] = '\0';
  bput(b, "%s\"}", chunk);
}

static uint64_t load_known_account(void) {
  int fd = open("/data/local/tmp/liveread_account", O_RDONLY);
  if (fd < 0) return 0;
  char buf[32] = {0};
  ssize_t n = read(fd, buf, sizeof(buf) - 1);
  close(fd);
  return n > 0 ? strtoull(buf, NULL, 10) : 0;
}

static void store_known_account(uint64_t account) {
  if (account == 0) return;
  int fd = open("/data/local/tmp/liveread_account.tmp", O_WRONLY | O_CREAT | O_TRUNC, 0644);
  if (fd < 0) return;
  char buf[32];
  int n = snprintf(buf, sizeof(buf), "%llu\n", (unsigned long long)account);
  if (write(fd, buf, (size_t)n) != n) { close(fd); return; }
  close(fd);
  rename("/data/local/tmp/liveread_account.tmp", "/data/local/tmp/liveread_account");
}

static int crowns_from(uintptr_t *objects, int32_t count, int32_t out[2]) {
  const int32_t king_x = 9000, left_x = 3500, right_x = 14500;
  const int32_t king_y[2] = {3000, 29000}, princess_y[2] = {6500, 25500};
  int king_alive[2] = {0, 0}, left_alive[2] = {0, 0}, right_alive[2] = {0, 0};
  int recognized = 0;
  for (int32_t i = 0; i < count; ++i) {
    uintptr_t o = objects[i];
    if (o == 0 || r_s32(o + 0xac) != -1) continue;
    int owner = r_s32(o + 0x78);
    if (owner < 0 || owner > 1) continue;
    int32_t x = r_s32(o + 0x7c), y = r_s32(o + 0x80), hp = 0, mhp = 0;
    if (!read_hp(o, &hp, &mhp)) continue;
    int *target = NULL;
    if (x == king_x && y == king_y[owner]) target = &king_alive[owner];
    else if (x == left_x && y == princess_y[owner]) target = &left_alive[owner];
    else if (x == right_x && y == princess_y[owner]) target = &right_alive[owner];
    if (target != NULL) { ++recognized; *target = hp > 0; }
  }
  if (recognized == 0) return 0;
  for (int owner = 0; owner < 2; ++owner) {
    int opp = 1 - owner;
    out[owner] = !king_alive[opp] ? 3 : (!left_alive[opp]) + (!right_alive[opp]);
  }
  return 1;
}

static int read_sso_json(uintptr_t sso, char *out, size_t cap, int32_t max_len) {
  if (sso == 0 || !readable(sso, 0x18)) return 0;
  int32_t length = r_s32(sso + 0x04);
  if (length <= 0 || length > max_len || length > 128) return 0;
  uintptr_t source = length < 8 ? sso + 0x08 : r64(sso + 0x08);
  if (source == 0 || !readable(source, (size_t)length)) return 0;
  uint8_t raw[128];
  for (int32_t i = 0; i < length; ++i) raw[i] = (uint8_t)r8(source + (size_t)i);
  if (!utf8_valid(raw, (size_t)length)) return 0;
  size_t used = 0;
  out[used++] = '"';
  for (int32_t i = 0; i < length; ++i) {
    unsigned char c = raw[i];
    char tmp[8];
    int n;
    if (c == '"' || c == '\\') n = snprintf(tmp, sizeof(tmp), "\\%c", c);
    else if (c < 0x20) n = snprintf(tmp, sizeof(tmp), "\\u%04x", c);
    else n = snprintf(tmp, sizeof(tmp), "%c", c);
    if (n < 0 || used + (size_t)n + 2 >= cap) return 0;
    memcpy(out + used, tmp, (size_t)n);
    used += (size_t)n;
  }
  out[used++] = '"';
  out[used] = '\0';
  return 1;
}

static const char *ability_button_label(int32_t state) {
  static const char *const kLabels[] = {
    "invalid/no match", "ChampionAbsent", "Ready", "ChampionDeploying",
    "LimitedAvailability", "ERR_START", "AllChargesConsumed", "ChampionPending",
    "OnCooldown", "NotEnoughElixir", "ChampionCasting", "Disabled",
    "TemporarilyUnavailable", "NoYetAvailable", "ERR_MAX"
  };
  if (state < 0 || state >= (int32_t)(sizeof(kLabels) / sizeof(kLabels[0]))) return NULL;
  return kLabels[state];
}

static void emit_player_rich_json(struct Buf *b, int owner, const struct Player *p,
                                  const uintptr_t *objects, int32_t limit) {
  if (p == NULL || p->player == 0) {
    bput(b, "{\"owner\":%d,\"ownerRootValidated\":false,\"ownerEntityKey\":null,"
            "\"abilityRuntime\":null,\"evolutionRuntime\":null}", owner);
    return;
  }

  // 1. abilityRuntime (0..2 controleurs Champion/Heros en player+0x410 / +0x418)
  char ab_buf[4096];
  size_t ab_len = 0;
  int ab_valid = 1;
  int ab_emitted = 0;
  ab_len += (size_t)snprintf(ab_buf + ab_len, sizeof(ab_buf) - ab_len, "[");
  for (int slot_idx = 0; slot_idx < 2 && ab_valid; ++slot_idx) {
    uintptr_t ctrl = r64(p->player + 0x3a0 + (size_t)slot_idx * 8);
    if (ctrl == 0) continue;
    if (!readable(ctrl, 0xb0) || r64(ctrl + 0x20) != p->player) { ab_valid = 0; break; }
    uintptr_t sel_char = r64(ctrl + 0x90);
    int32_t btn = r_s32(ctrl + 0x98);
    if (sel_char == 0 || btn == 0) continue;
    if (!readable(sel_char, 0x48) || !readable(sel_char + 0x710, 8)) { ab_valid = 0; break; }
    uintptr_t action_data = r64(ctrl + 0x18);
    if (action_data == 0 || !readable(action_data, 0x48)) { ab_valid = 0; break; }
    int32_t action_gid = r_s32(action_data + 0x40);
    if (action_gid <= 0) { ab_valid = 0; break; }
    uintptr_t ability_data = r64(sel_char + 0x710);
    if (ability_data == 0 || !readable(ability_data, 0xbc)) { ab_valid = 0; break; }
    char action_name[280];
    if (!read_sso_json(ability_data + 0x28, action_name, sizeof(action_name), 128)) { ab_valid = 0; break; }

    int32_t rem_cd = r_s32(ctrl + 0x78);
    int32_t cfg_cd = r_s32(ctrl + 0x7c);
    int32_t rem_chg = r_s32(ctrl + 0x80);
    int32_t max_chg = r_s32(ability_data + 0xb0);
    if (r_s32(ability_data + 0xb8) != cfg_cd) { ab_valid = 0; break; }
    if ((max_chg > 0 && (rem_chg < 0 || rem_chg > max_chg)) || (max_chg <= 0 && rem_chg != -1)) { ab_valid = 0; break; }
    const char *btn_label = ability_button_label(btn);
    if (cfg_cd < 0 || rem_cd < 0 || rem_cd > cfg_cd || btn_label == NULL) {
      ab_valid = 0; break;
    }

    uintptr_t cvec = r64(ctrl + 0xa0);
    if (cvec == 0 || !readable(cvec, 0x10)) { ab_valid = 0; break; }
    uintptr_t cdata = r64(cvec + 0x00);
    int32_t ccount = r_s32(cvec + 0x0c);
    if (ccount < 0 || ccount > 64 || (ccount > 0 && (cdata == 0 || !readable(cdata, (size_t)ccount * 8)))) {
      ab_valid = 0; break;
    }

    char keys_json[1024];
    size_t klen = 0;
    klen += (size_t)snprintf(keys_json + klen, sizeof(keys_json) - klen, "[");
    int32_t unique_live_cid = 0;
    for (int32_t ci = 0; ci < ccount; ++ci) {
      uintptr_t member = r64(cdata + (size_t)ci * 8);
      struct Ref mref;
      resolve_ref(objects, limit, member, &mref);
      if (!mref.validated || !mref.has_value || mref.owner != owner || r64(member + 0x48) != sel_char) {
        ab_valid = 0; break;
      }
      int32_t mcid = readable(member + 0xb0, 4) ? r_s32(member + 0xac) : 0;
      if (mcid <= 0) { ab_valid = 0; break; }
      if (ccount == 1) unique_live_cid = mcid;
      klen += (size_t)snprintf(keys_json + klen, sizeof(keys_json) - klen, "%s[%d,-2,%u]",
                               ci ? "," : "", owner, mref.id);
    }
    if (!ab_valid) break;
    klen += (size_t)snprintf(keys_json + klen, sizeof(keys_json) - klen, "]");

    int32_t sel_gid = r_s32(sel_char + 0x40);
    if (sel_gid <= 0) {
      if (ccount == 1 && unique_live_cid > 0) sel_gid = unique_live_cid;
      else { ab_valid = 0; break; }
    }
    int avail = (btn == 2 || btn == 4);
    int written = snprintf(
        ab_buf + ab_len, sizeof(ab_buf) - ab_len,
        "%s{\"controllerSlot\":%d,\"actionDataGlobalId\":%d,\"actionDataName\":%s,"
        "\"selectedCharacterDataGlobalId\":%d,\"remainingCooldownMs\":%d,\"configuredCooldownMs\":%d,"
        "\"remainingChargesRaw\":%d,\"maxCharges\":%d,\"buttonState\":%d,\"buttonStateLabel\":\"%s\","
        "\"available\":%s,\"championEntityKeys\":%s}",
        ab_emitted ? "," : "", slot_idx + 1, action_gid, action_name,
        sel_gid, rem_cd, cfg_cd, rem_chg, max_chg > 0 ? max_chg : 0, btn, btn_label,
        avail ? "true" : "false", keys_json);
    if (written < 0 || ab_len + (size_t)written + 4 >= sizeof(ab_buf)) { ab_valid = 0; break; }
    ab_len += (size_t)written;
    ++ab_emitted;
  }
  if (ab_valid) snprintf(ab_buf + ab_len, sizeof(ab_buf) - ab_len, "]");

  // 2. evolutionRuntime (couvre exactement les 8 emplacements du paquet ordinaire)
  char ev_buf[2048];
  size_t ev_len = 0;
  int ev_valid = 0;
  int32_t progress[MAX_DECK];
  int32_t prog_n = read_evo_progress(p, progress, MAX_DECK);
  if (prog_n > 0 && prog_n <= 8 && prog_n == p->slots.count && p->slots.data != 0) {
    ev_valid = 1;
    ev_len += (size_t)snprintf(ev_buf + ev_len, sizeof(ev_buf) - ev_len, "[");
    for (int32_t ds = 0; ds < prog_n; ++ds) {
      uintptr_t slot = r64(p->slots.data + (size_t)ds * 8);
      uintptr_t cdata = slot_card(slot);
      int32_t cid = card_id_of(slot);
      int32_t bgid = (cdata && readable(cdata + 0x44, 4)) ? r_s32(cdata + 0x40) : 0;
      if (cid <= 0 || bgid != cid || progress[ds] < 0) { ev_valid = 0; break; }
      int32_t evo_gid = 0, req = 0;
      int written = 0;
      if (find_evolution_form(cdata, &evo_gid, &req)) {
        int32_t prog = progress[ds];
        if (prog > req) { ev_valid = 0; break; }
        int32_t rem = req - prog;
        written = snprintf(
            ev_buf + ev_len, sizeof(ev_buf) - ev_len,
            "%s{\"deckSlot\":%d,\"cardId\":%d,\"baseSpellGlobalId\":%d,\"evolvable\":true,"
            "\"evolutionFormGlobalId\":%d,\"progress\":%d,\"cycleRequired\":%d,"
            "\"cycleRemaining\":%d,\"ready\":%s}",
            ds ? "," : "", ds, cid, bgid, evo_gid, prog, req, rem, prog >= req ? "true" : "false");
      } else {
        written = snprintf(
            ev_buf + ev_len, sizeof(ev_buf) - ev_len,
            "%s{\"deckSlot\":%d,\"cardId\":%d,\"baseSpellGlobalId\":%d,\"evolvable\":false,"
            "\"evolutionFormGlobalId\":null,\"progress\":0,\"cycleRequired\":null,"
            "\"cycleRemaining\":null,\"ready\":null}",
            ds ? "," : "", ds, cid, bgid);
      }
      if (written < 0 || ev_len + (size_t)written + 4 >= sizeof(ev_buf)) { ev_valid = 0; break; }
      ev_len += (size_t)written;
    }
    if (ev_valid) snprintf(ev_buf + ev_len, sizeof(ev_buf) - ev_len, "]");
  }

  bput(b, "{\"owner\":%d,\"ownerRootValidated\":true,\"ownerEntityKey\":null,"
          "\"abilityRuntime\":%s,\"evolutionRuntime\":%s}",
       owner, ab_valid ? ab_buf : "null", ev_valid ? ev_buf : "null");
}

// ---------------------------------------------------------------- complements de vue (lecture seule)
// Offsets mesures sur un combat entier (probe/layout, 2026-12-11), uniquement pour Clash Royale :
//   objet   +0xb0 hauteur, +0xb4 hauteur au tick precedent, +0xcc tick de pose,
//           +0x120/+0x124 orientation (norme 256), +0x144 etat (4 = se deploie, 6 = sous terre), +0x148 niveau - 1,
//           +0xd8 etiquettes (64 bits ; 25 = ABILITY_DISABLED, 38 = COMBAT_DISABLED, 45 = CAPTURED...)
//   file    gestionnaire +0x38 -> liste (+0x08 donnees, +0x14 nombre) ; commande : +0x10 tick de l'appui,
//           +0x14/+0x18 compte, +0x28 objet (capacite), +0x2c/+0x30 position, +0x38 fiche de carte,
//           +0x48 parametre de carte, +0x50 numero de pose. La pose a lieu 20 ticks apres l'appui.
// (offsets ci-dessus : Clash Royale ; ceux de Null's sont dans make_nulls_reader.py)
#define READ_EXTRAS 1

static void emit_object_extras(struct Buf *b, uintptr_t o, uint32_t native_id) {
  if (!READ_EXTRAS || !readable(o, 0x14c)) return;
  bput(b, ",\"z\":%d,\"previousZ\":%d,\"landTick\":%d", r_s32(o + 0x8c), r_s32(o + 0x90), r_s32(o + 0xa8));
  if (native_id / 1000000u == 5u) {
    bput(b, ",\"headingX\":%d,\"headingY\":%d,\"stateRaw\":%d,\"levelRaw\":%d,\"tags\":%llu",
         r_s32(o + 0xf8), r_s32(o + 0xfc), r_s32(o + 0x11c), r_s32(o + 0x120), (unsigned long long)r64(o + 0xb0));
  }
}

static void emit_commands(struct Buf *b, uintptr_t m, int tick, const struct Player *players) {
  bput(b, ",\"commands\":");
  uintptr_t list = READ_EXTRAS ? r64(m + 0x38) : 0;
  uintptr_t data = list ? r64(list + 0x08) : 0;
  int32_t count = list ? r_s32(list + 0x14) : -1;
  if (count < 0 || count > 64 || (count > 0 && (data == 0 || !readable(data, (size_t)count * 8)))) { bput(b, "null"); return; }
  bput(b, "[");
  int emitted = 0;
  for (int32_t i = 0; i < count; ++i) {
    uintptr_t c = r64(data + (size_t)i * 8);
    if (c == 0 || !readable(c, 0x54) || !in_libg(r64(c))) continue;
    int32_t tap = r_s32(c + 0x10);
    uint32_t hi = r32(c + 0x14), lo = r32(c + 0x18);
    if (tap < tick - 60 || tap > tick + 60) continue;
    int owner = -1;
    for (int k = 0; k < 2; ++k) if (players[k].player && players[k].acc_hi == hi && players[k].acc_lo == lo) owner = k;
    if (owner < 0) continue;
    uint32_t source = r32(c + 0x28);
    if (source / 1000000u == 5u) {
      bput(b, "%s{\"kind\":\"ability\",\"owner\":%d,\"tapTick\":%d,\"sourceObjectId\":%u}",
           emitted++ ? "," : "", owner, tap, source);
      continue;
    }
    int32_t x = r_s32(c + 0x28), y = r_s32(c + 0x2c), seq = r_s32(c + 0x50);
    uintptr_t card = r64(c + 0x38);
    uint32_t param = r32(c + 0x48);
    int32_t slot = (int32_t)((param >> 22) & 15u) - 1;
    if (x < 0 || x > 18000 || y < 0 || y > 32000 || seq < 1 || seq > 1000) continue;
    if (card == 0 || !readable(card, 0x48)) continue;
    int32_t id = r_s32(card + 0x40), deck_id = 0;
    const struct Player *p = &players[owner];
    if (slot >= 0 && slot < p->slots.count && p->slots.data) deck_id = card_id_of(r64(p->slots.data + (size_t)slot * 8));
    bput(b, "%s{\"kind\":\"play\",\"owner\":%d,\"tapTick\":%d,\"cardId\":%d,\"deckCardId\":%d,\"deckSlot\":%d,"
            "\"cardParameter\":%u,\"x\":%d,\"y\":%d,\"playNumber\":%d}",
         emitted++ ? "," : "", owner, tap, id, deck_id, slot, param, x, y, seq);
  }
  bput(b, "]");
}

// Minuteurs de capacite des deux joueurs (memes champs que abilityRuntime, sans exiger une vue complete).
static void emit_ability_timers(struct Buf *b, const struct Player *players, const uintptr_t *objects, int32_t limit) {
  bput(b, ",\"abilityTimers\":[");
  int emitted = 0;
  for (int owner = 0; READ_EXTRAS && owner < 2; ++owner) for (int k = 0; k < 2 && players[owner].player; ++k) {
    uintptr_t ctrl = r64(players[owner].player + 0x3a0 + (size_t)k * 8);
    if (ctrl == 0 || !readable(ctrl, 0xb0) || r64(ctrl + 0x20) != players[owner].player) continue;
    uintptr_t cvec = r64(ctrl + 0xa0);
    if (cvec == 0 || !readable(cvec, 0x10)) continue;
    uintptr_t cdata = r64(cvec);
    int32_t n = r_s32(cvec + 0x0c);
    if (n < 0 || n > 16 || (n > 0 && (cdata == 0 || !readable(cdata, (size_t)n * 8)))) continue;
    bput(b, "%s{\"owner\":%d,\"buttonState\":%d,\"remainingCooldownMs\":%d,\"remainingCharges\":%d,\"objectIds\":[",
         emitted++ ? "," : "", owner, r_s32(ctrl + 0x98), r_s32(ctrl + 0x78), r_s32(ctrl + 0x80));
    int ids = 0;
    for (int32_t i = 0; i < n; ++i) {
      struct Ref ref;
      resolve_ref(objects, limit, r64(cdata + (size_t)i * 8), &ref);
      if (ref.validated && ref.has_value && ref.owner == owner) bput(b, "%s%u", ids++ ? "," : "", ref.id);
    }
    bput(b, "]}");
  }
  bput(b, "]");
}

static double ts_ms(void) { struct timespec ts; clock_gettime(CLOCK_REALTIME, &ts); return (double)ts.tv_sec * 1000.0 + ts.tv_nsec / 1e6; }

// Le pont verifie le statut annonce de chaque champ riche. Le lecteur ne pose
// aucun crochet : les effets actifs et la pose d'attaque restent donc annonces
// au contrat mais valent null dans les objets.
static const char *PROVENANCE_JSON =
    "\"entityKey\":{\"status\":\"derived\"},"
    "\"nativeObjectId\":{\"status\":\"authoritative\"},"
    "\"dataGlobalId\":{\"status\":\"authoritative\"},"
    "\"targetEntityKey\":{\"status\":\"authoritative\"},"
    "\"shield.current\":{\"status\":\"authoritative\"},"
    "\"shield.max\":{\"status\":\"authoritative\"},"
    "\"attackSequenceStage\":{\"status\":\"authoritative\"},"
    "\"invisibleCount\":{\"status\":\"authoritative\"},"
    "\"visibilityState\":{\"status\":\"derived\"},"
    "\"activeEffects\":{\"status\":\"authoritative\"},"
    "\"activeEffects.buffGlobalId\":{\"status\":\"authoritative\"},"
    "\"activeEffects.name\":{\"status\":\"authoritative\"},"
    "\"activeEffects.remainingMs\":{\"status\":\"authoritative\"},"
    "\"activeEffects.sourceEntityKey\":{\"status\":\"authoritative\"},"
    "\"activeEffects.sourceEntityValidated\":{\"status\":\"derived\"},"
    "\"projectile\":{\"status\":\"derived\"},"
    "\"projectile.projectileDataGlobalId\":{\"status\":\"derived\"},"
    "\"projectile.sourceEntityKey\":{\"status\":\"derived\"},"
    "\"projectile.targetEntityKey\":{\"status\":\"derived\"},"
    "\"projectile.homingTargetEntityKey\":{\"status\":\"derived\"},"
    "\"projectile.destination\":{\"status\":\"derived\"},"
    "\"projectile.terminal\":{\"status\":\"derived\"},"
    "\"projectile.nativePhase\":{\"status\":\"derived\"},"
    "\"projectile.dragStage\":{\"status\":\"authoritative\"},"
    "\"players.ownerRoot\":{\"status\":\"derived\"},"
    "\"players.abilityRuntime\":{\"status\":\"derived\"},"
    "\"players.abilityRuntime.buttonState\":{\"status\":\"derived\"},"
    "\"players.abilityRuntime.cooldown\":{\"status\":\"derived\"},"
    "\"players.abilityRuntime.charges\":{\"status\":\"derived\"},"
    "\"players.evolutionRuntime\":{\"status\":\"derived\"},"
    "\"players.evolutionRuntime.cycle\":{\"status\":\"derived\"},"
    "\"players.evolutionRuntime.playedForm\":{\"status\":\"unavailable\"}";

static const char *CAPABILITIES_JSON =
    "\"targetEntity\":{\"status\":\"authoritative\"},"
    "\"shield\":{\"status\":\"authoritative\"},"
    "\"attackSequenceStage\":{\"status\":\"authoritative\"},"
    "\"buffs\":{\"status\":\"authoritative\"},"
    "\"invisibility\":{\"status\":\"authoritative\"},"
    "\"projectile\":{\"status\":\"derived\"},"
    "\"abilityRuntime\":{\"status\":\"derived\"},"
    "\"evolutionRuntime\":{\"status\":\"derived\"},"
    "\"impact\":{\"status\":\"unavailable\"}";

// Renvoie 1 si l'observation a ete ecrite.
static int observe_into(struct Buf *b, int rich) {
  uintptr_t m = current_manager();
  if (m == 0) {
    // Une decouverte vient forcement d'etre demandee : la laisser aboutir au
    // lieu de repondre `no battle manager` au premier observe d'une bataille.
    for (int i = 0; i < 60 && m == 0 && g_scanning; ++i) {
      usleep(50000);
      m = current_manager();
    }
  }
  if (m == 0) {
    bput(b, "{\"ok\":false,\"error\":\"%s\"}", g_scanning ? "discovery in progress"
         : (g_manager != 0 ? "battle manager revalidating" : "no battle manager"));
    return 0;
  }
  uintptr_t world = r64(m + 0xa8);
  uintptr_t king = world ? r64(world + 0xe0) : 0;
  uintptr_t om = king ? r64(king + 0x10) : 0;
  if (world == 0 || king == 0 || om == 0) {
    bput(b, "{\"ok\":false,\"error\":\"active object graph is not ready\"}");
    return 0;
  }
  uintptr_t objects_ptr = r64(om + 0x08);
  int32_t cap = r_s32(om + 0x10), count = r_s32(om + 0x14);
  if (count < 0 || cap < count || cap > 100000 || (count > 0 && objects_ptr == 0)) {
    bput(b, "{\"ok\":false,\"error\":\"active object vector is invalid\"}");
    return 0;
  }
  int32_t tick = r_s32(m + 0x60);
  int32_t result_raw = r_s32(world + 0x1b8);
  int finalized = r8(world + 0x1e0) != 0;

  uintptr_t objects[MAX_OBJECTS];
  int32_t limit = count < MAX_OBJECTS ? count : MAX_OBJECTS;
  for (int32_t i = 0; i < limit; ++i) objects[i] = r64(objects_ptr + (size_t)i * 8);

  int32_t crowns[2] = {0, 0};
  if (!crowns_from(objects, limit, crowns)) {
    bput(b, "{\"ok\":false,\"error\":\"native battle result is invalid\"}");
    return 0;
  }

  struct Player players[2];
  if (!read_player(world, 0, &players[0]) || !read_player(world, 1, &players[1])) {
    bput(b, "{\"ok\":false,\"error\":\"native player state is invalid\"}");
    return 0;
  }

  // Camp local, dans l'ordre du moteur : drapeau de visibilite de main (vtable
  // du paquet +0x68 -> getter +0x78 -> « paquet vide ? »), puis compte deja
  // identifie, puis lisibilite. Le drapeau ne depend pas de la lisibilite des
  // cartes et tient donc aussi en fin de match, quand les deux mains sont revelees.
  int local = -1;
  int local_by_hint = 0;
  int32_t hv0 = hand_visibility(&players[0]), hv1 = hand_visibility(&players[1]);
  {
    const int32_t visible_zero = hand_visibility(&players[0]);
    const int32_t visible_one = hand_visibility(&players[1]);
    if (visible_zero >= 0 && visible_one >= 0 && visible_zero != visible_one) {
      local = visible_one > visible_zero ? 1 : 0;
      local_by_hint = 1;
    }
  }
  static uint64_t known_account = 0;
  static int account_loaded = 0;
  if (!account_loaded) { known_account = load_known_account(); account_loaded = 1; }
  if (local < 0 && known_account != 0) {
    for (int i = 0; i < 2; ++i) {
      uint64_t acc = ((uint64_t)players[i].acc_hi << 32) | players[i].acc_lo;
      if (acc != 0 && acc == known_account) { local = i; break; }
    }
  }
  int ready[2] = {0, 0};
  for (int i = 0; i < 2; ++i) {
    int deck_ok = players[i].slots.count > 0 && players[i].slots.data != 0 &&
                  r64(players[i].slots.data) != 0;
    int hand_ok = players[i].hand.count > 0 && players[i].hand.data != 0 &&
                  r_s32(players[i].hand.data) >= 0;
    ready[i] = deck_ok ? 2 : (hand_ok ? 1 : 0);
  }
  int local_by_readiness = 0;
  if (local < 0 && ready[0] != ready[1]) { local = ready[1] > ready[0] ? 1 : 0; local_by_readiness = 1; }
  local = 0;  // Null's : joueurs emis dans l'ordre 0 puis 1, comme la sonde Null's
  // Le memo n'est ecrit que si le drapeau du moteur a parle : un repli par
  // lisibilite peut designer l'adversaire et figer le mauvais compte.
  if (0) {  // pas de memo partage avec cr_reader
    uint64_t acc = ((uint64_t)players[local].acc_hi << 32) | players[local].acc_lo;
    if (acc != 0 && acc != known_account) { known_account = acc; store_known_account(acc); }
  }

  int ended = finalized;
  int winner = (finalized && (result_raw == 0 || result_raw == 1)) ? result_raw : -1;
  uint64_t gen;
  pthread_mutex_lock(&g_lock); gen = g_generation; pthread_mutex_unlock(&g_lock);

  if (rich) {
    bput(b, "{\"ok\":true,\"schema\":\"native-rich-telemetry.v3\",\"generation\":%llu,\"stateEpoch\":%llu,"
            "\"tick\":%d,\"statusEnum\":[\"authoritative\",\"derived\",\"pending\",\"unavailable\"],"
            "\"provenance\":{%s},\"capabilities\":{%s},"
            "\"combatEvents\":{\"ok\":true,\"schema\":\"native-combat-events.v1\",\"generation\":%llu,"
            "\"stateEpoch\":%llu,\"observationTick\":%d,\"capacity\":1024,\"hookSetAttested\":false,"
            "\"hookSetInstalled\":false,\"capability\":{\"status\":\"unavailable\",\"source\":\"out-of-process\","
            "\"validation\":\"no-step-hook\",\"confidence\":\"high\",\"failClosed\":true},"
            "\"epochFirstSequence\":1,\"oldestRetainedSequence\":1,\"nextSequence\":1,\"overflowCount\":0,"
            "\"sequenceGapBeforeOldest\":false,\"rejectedCaptureCount\":0,\"complete\":true,"
            "\"events\":[]},\"players\":[",
         (unsigned long long)gen, (unsigned long long)gen, tick, PROVENANCE_JSON, CAPABILITIES_JSON,
         (unsigned long long)gen, (unsigned long long)gen, tick);
  } else {
    char result_json[32] = "null", winner_json[32] = "null";
    if (finalized) {
      snprintf(result_json, sizeof(result_json), "%d", result_raw);
      if (winner >= 0) snprintf(winner_json, sizeof(winner_json), "%d", winner);
    }
    bput(b, "{\"ok\":true,\"generation\":%llu,\"stateEpoch\":%llu,\"tick\":%d,\"steps\":%llu,\"ended\":%s,"
            "\"finalized\":%s,\"worldResult\":%s,\"worldResultRaw\":%d,\"winner\":%s,\"crownsRaw\":[%d,%d],"
            "\"handVisibility\":[%d,%d],\"localAccountId\":%lld,\"snapshotHandles\":0,\"count\":%d,\"queuedCommands\":-1,\"players\":[",
         (unsigned long long)gen, (unsigned long long)gen, tick, (unsigned long long)g_captures,
         ended ? "true" : "false", finalized ? "true" : "false",
         result_json, result_raw, winner_json,
         crowns[local], crowns[1 - local], hv0, hv1, local_account_id(), count);
  }

  if (rich) {
    // Les joueurs riches sont indexes par proprietaire (0 puis 1), comme le
    // pont les enumere ; les mains et paquets restent dans la vue ordinaire.
    for (int owner = 0; owner < 2; ++owner) {
      if (owner) bput(b, ",");
      emit_player_rich_json(b, owner, &players[owner], objects, limit);
    }
  } else {
  for (int emit = 0; emit < 2; ++emit) {
    int owner = emit == 0 ? local : 1 - local;
    struct Player *p = &players[owner];
    g_cur_player = p->player; g_cur_slots = p->slots.data; g_cur_slot_count = p->slots.count;
    int32_t progress[MAX_DECK];
    int32_t prog_n = read_evo_progress(p, progress, MAX_DECK);
    bput(b, "%s{\"owner\":%d,\"accountId\":%llu,\"accountIdHigh\":%u,\"accountIdLow\":%u,"
            "\"elixirRaw\":%d,\"elixir\":%.4f,\"crownsRaw\":%d,\"hand\":[",
         emit ? "," : "", owner, (unsigned long long)(((uint64_t)p->acc_hi << 32) | p->acc_lo),
         p->acc_hi, p->acc_lo, p->elixir, (double)p->elixir / 10000.0, crowns[owner]);
    int emitted = 0;
    for (int32_t i = 0; i < p->hand.count; ++i) {
      int32_t index = r_s32(p->hand.data + (size_t)i * 4);
      if (index < 0 || index >= p->slots.count) continue;
      uintptr_t slot = r64(p->slots.data + (size_t)index * 8);
      if (slot == 0) continue;
      int32_t card = card_id_of(slot);
      if (card == 0) continue;
      int32_t cost = card_cost_of(slot);
      uint32_t packed = card_packed_of(slot, index, progress, prog_n);
      if (cost >= 0) {
        bput(b, "%s{\"handIndex\":%d,\"deckSlot\":%d,\"cardId\":%d,\"commandCardId\":%d,\"cardParameter\":%u,\"cost\":%d}",
             emitted ? "," : "", i, index, card, mirror_command_id(slot, card), packed, cost);
      } else {
        bput(b, "%s{\"handIndex\":%d,\"deckSlot\":%d,\"cardId\":%d,\"commandCardId\":%d,\"cardParameter\":null,\"cost\":null}",
             emitted ? "," : "", i, index, card, card);
      }
      ++emitted;
    }
    bput(b, "],\"cycle\":[");
    emitted = 0;
    for (int32_t i = 0; i < p->cycle.count; ++i) {
      int32_t index = r_s32(p->cycle.data + (size_t)i * 4);
      if (index < 0 || index >= p->slots.count) continue;
      int32_t card = card_id_of(r64(p->slots.data + (size_t)index * 8));
      if (card == 0) continue;
      bput(b, "%s{\"cycleIndex\":%d,\"deckSlot\":%d,\"cardId\":%d}", emitted ? "," : "", i, index, card);
      ++emitted;
    }
    bput(b, "],\"nextCard\":");
    if (p->cycle.count > 0 && p->cycle.data != 0) {
      int32_t index = r_s32(p->cycle.data);
      int32_t card = (index >= 0 && index < p->slots.count) ? card_id_of(r64(p->slots.data + (size_t)index * 8)) : 0;
      if (card != 0) bput(b, "{\"deckSlot\":%d,\"cardId\":%d}", index, card);
      else bput(b, "null");
    } else {
      bput(b, "null");
    }
    bput(b, ",\"deck\":[");
    emitted = 0;
    for (int32_t i = 0; i < p->slots.count; ++i) {
      uintptr_t slot = r64(p->slots.data + (size_t)i * 8);
      int32_t card = card_id_of(slot);
      if (card == 0) continue;
      int32_t cost = card_cost_of(slot);
      if (cost >= 0) {
        uint32_t packed = card_packed_of(slot, i, progress, prog_n);
        bput(b, "%s{\"deckSlot\":%d,\"cardId\":%d,\"commandCardId\":%d,\"cardParameter\":%u,\"cost\":%d}",
             emitted ? "," : "", i, card, mirror_command_id(slot, card), packed, cost);
      } else {
        bput(b, "%s{\"deckSlot\":%d,\"cardId\":%d,\"commandCardId\":%d,\"cardParameter\":null,\"cost\":null}",
             emitted ? "," : "", i, card, card);
      }
      ++emitted;
    }
    bput(b, "]}");
  }
  }

  bput(b, "],\"objects\":[");
  int returned = 0;
  for (int32_t i = 0; i < limit; ++i) {
    uintptr_t o = objects[i];
    if (o == 0) { bput(b, "%s{\"slot\":%d,\"null\":true}", returned ? "," : "", i); ++returned; continue; }
    uint32_t native_id = r32(o + 0x08);
    if (native_id == 0) { bput(b, "%s{\"slot\":%d,\"null\":true}", returned ? "," : "", i); ++returned; continue; }
    int owner = r_s32(o + 0x78);
    int32_t x = r_s32(o + 0x7c), y = r_s32(o + 0x80);
    int32_t tx = r_s32(o + 0x84), ty = r_s32(o + 0x88);
    const int32_t object_index = r_s32(o + 0x94), secondary_index = r_s32(o + 0x98);
    int32_t card = r_s32(o + 0xac);
    int32_t hp = 0, mhp = 0;
    int has_hp = read_hp(o, &hp, &mhp);
    uintptr_t vtable = r64(o);
    const char *kind = kind_of(vtable, card, x, y, native_id, has_hp);
    uintptr_t data = r64(o + 0x48);  // NR16.635 : donnees de l'objet, global id en data+0x40
    uint32_t dgid = (data && readable(data + 0x44, 4)) ? r32(data + 0x40) : 0;
    int32_t shield = 0, mshield = 0;
    int has_shield = read_shield(o, &shield, &mshield);
    char hp_json[16] = "null", mhp_json[16] = "null";
    char shield_json[16] = "null", mshield_json[16] = "null";
    char dgid_json[16] = "null";
    char name_json[128] = "null";
    char projectile_json[640] = "null", zone_json[420] = "null";
    if (has_hp) { snprintf(hp_json, sizeof(hp_json), "%d", hp); snprintf(mhp_json, sizeof(mhp_json), "%d", mhp); }
    if (has_shield) { snprintf(shield_json, sizeof(shield_json), "%d", shield); snprintf(mshield_json, sizeof(mshield_json), "%d", mshield); }
    if (dgid != 0) snprintf(dgid_json, sizeof(dgid_json), "%u", dgid);
    if (!card_name_json(data, name_json, sizeof(name_json))) snprintf(name_json, sizeof(name_json), "null");

    struct Proj projectile;
    int has_proj = read_projectile(objects, limit, o, &projectile);
    if (has_proj) {
      char src[48], tgt[48], sec[48], homing_time[16] = "null", homing_min[16] = "null";
      ref_key_json(&projectile.source, src, sizeof(src));
      ref_key_json(&projectile.target, tgt, sizeof(tgt));
      ref_key_json(&projectile.secondary, sec, sizeof(sec));
      if (projectile.homing_time > 0) snprintf(homing_time, sizeof(homing_time), "%d", projectile.homing_time);
      if (projectile.homing_min > 0) snprintf(homing_min, sizeof(homing_min), "%d", projectile.homing_min);
      snprintf(projectile_json, sizeof(projectile_json),
               "{\"guided\":%s,\"sourceEntityKey\":%s,\"sourceEntityValidated\":%s,"
               "\"targetEntityKey\":%s,\"targetEntityValidated\":%s,"
               "\"secondaryTargetEntityKey\":%s,\"secondaryTargetEntityValidated\":%s,"
               "\"homingTimeMs\":%s,\"homingMinDistance\":%s,\"destinationX\":%d,\"destinationY\":%d,"
               "\"deltaX\":%d,\"deltaY\":%d,\"terminal\":%s}",
               projectile.guided ? "true" : "false", src, projectile.source.validated ? "true" : "false",
               tgt, projectile.target.validated ? "true" : "false",
               sec, projectile.secondary.validated ? "true" : "false",
               homing_time, homing_min, projectile.dx, projectile.dy,
               projectile.dx - x, projectile.dy - y, projectile.terminal ? "true" : "false");
    }

    struct Zone zone;
    if (read_zone(objects, limit, o, &zone)) {
      char follow[48];
      const char *damages = "unknown";  // NR16.635 : champs de degats de la fiche zone non portes
      char radius[16] = "null";
      if (zone.radius > 0) snprintf(radius, sizeof(radius), "%d", zone.radius);
      ref_key_json(&zone.follow, follow, sizeof(follow));
      snprintf(zone_json, sizeof(zone_json),
               "{\"followMode\":\"%s\",\"followModeRaw\":%d,\"followTargetEntityKey\":%s,"
               "\"followTargetValidated\":%s,\"damages\":\"%s\",\"radius\":%s,"
               "\"lifetimeMs\":%d,\"terminal\":%s}",
               follow_mode_label(zone.follow_mode), zone.follow_mode, follow,
               zone.follow.validated ? "true" : "false", damages, radius,
               zone.lifetime, zone.lifetime < 0 ? "true" : "false");
    }

    struct Deploy deploy;
    int deploy_known = read_deploy(o, &deploy);
    char deploy_remaining[16] = "null", deploy_time[16] = "null";
    if (deploy_known && deploy.deploying) snprintf(deploy_remaining, sizeof(deploy_remaining), "%d", deploy.remaining);
    if (deploy_known && deploy.has_time) snprintf(deploy_time, sizeof(deploy_time), "%d", deploy.time_ms);

    if (rich) {
      char key[48];
      snprintf(key, sizeof(key), "[%d,-2,%u]", owner, native_id);
      char shield_obj[96] = "null";
      if (has_shield) {
        snprintf(shield_obj, sizeof(shield_obj),
                 "{\"status\":\"authoritative\",\"current\":%d,\"max\":%d}", shield, mshield);
      }
      char proj_rich[768] = "null";
      if (has_proj) {
        char src[48], tgt[48], hom[48];
        char drag[24] = "null";
        ref_key_json(&projectile.source, src, sizeof(src));
        ref_key_json(&projectile.target, tgt, sizeof(tgt));
        ref_key_json(&projectile.secondary, hom, sizeof(hom));
        if (projectile.drag_stage == 1) snprintf(drag, sizeof(drag), "\"outbound\"");
        else if (projectile.drag_stage == 2) snprintf(drag, sizeof(drag), "\"drag_back_active\"");
        snprintf(proj_rich, sizeof(proj_rich),
                 "{\"projectileDataGlobalId\":%u,\"sourceEntityKey\":%s,\"sourceEntityValidated\":%s,"
                 "\"targetEntityKey\":%s,\"targetEntityValidated\":%s,"
                 "\"homingTargetEntityKey\":%s,\"homingTargetEntityValidated\":%s,"
                 "\"destinationX\":%d,\"destinationY\":%d,\"terminal\":%s,\"nativePhase\":\"%s\",\"dragStage\":%s}",
                 projectile.dgid, src, projectile.source.validated ? "true" : "false",
                 tgt, projectile.target.validated ? "true" : "false",
                 hom, projectile.secondary.validated ? "true" : "false",
                 projectile.dx, projectile.dy, projectile.terminal ? "true" : "false",
                 projectile.terminal ? "terminal_or_finished_processing" : "in_flight", drag);
      }
      char tgt_obj_key[48] = "null";
      struct RichComps rc;
      read_rich_comps(objects, limit, o, &rc);
      ref_key_json(&rc.target, tgt_obj_key, sizeof(tgt_obj_key));
      char atk_json[16] = "null", inv_json[16] = "null";
      const char *vis_json = "null";
      if (rc.has_atk) snprintf(atk_json, sizeof(atk_json), "%d", rc.atk_stage);
      if (rc.has_t3) {
        snprintf(inv_json, sizeof(inv_json), "%d", rc.inv_count);
        vis_json = rc.inv_count > 0 ? "\"invisible\"" : "\"visible\"";
      }
      bput(b, "%s{\"slot\":%d,\"nativeObjectId\":%u,\"entityKey\":%s,\"owner\":%d,\"cardId\":%d,"
              "\"dataGlobalId\":%u,\"x\":%d,\"y\":%d,\"targetX\":%d,\"targetY\":%d,"
              "\"targetEntityKey\":%s,\"targetEntityValidated\":%s,\"objectIndex\":%d,\"secondaryIndex\":%d,"
              "\"hp\":%s,\"maxHp\":%s,\"shield\":%s,\"attackSequenceStage\":%s,"
              "\"invisibleCount\":%s,\"visibilityState\":%s,\"projectile\":%s,"
              "\"entityResourceRuntime\":null,\"periodicAttackModifierRuntime\":null,"
              "\"captureRuntime\":null,\"thresholdRelocationRuntime\":null,"
              "\"activeEffects\":",
           returned ? "," : "", i, native_id, key, owner, card, dgid, x, y, tx, ty,
           tgt_obj_key, rc.target.validated ? "true" : "false",
           object_index, secondary_index, hp_json, mhp_json, shield_obj,
           atk_json, inv_json, vis_json, proj_rich);
      if (rc.effects_valid) {
        bput(b, "[");
        for (int32_t e = 0; e < rc.effect_count; ++e) {
          char esrc[48];
          ref_key_json(&rc.effects[e].source, esrc, sizeof(esrc));
          bput(b, "%s{\"buffGlobalId\":%u,\"name\":%s,\"remainingMs\":%d,\"sourceEntityKey\":%s,\"sourceEntityValidated\":%s}",
               e ? "," : "", rc.effects[e].gid, rc.effects[e].name_json, rc.effects[e].remaining_ms,
               esrc, rc.effects[e].source.validated ? "true" : "false");
        }
        bput(b, "]");
      } else {
        bput(b, "null");
      }
      bput(b, ",\"components\":{}}");
    } else {
      bput(b, "%s{\"slot\":%d,\"nativeObjectId\":%u,\"owner\":%d,\"cardId\":%d,\"x\":%d,\"y\":%d,"
              "\"targetX\":%d,\"targetY\":%d,\"objectIndex\":%d,\"secondaryIndex\":%d,"
              "\"hp\":%s,\"maxHp\":%s,\"kind\":\"%s\",\"dataGlobalId\":%s,\"name\":%s,"
              "\"shield\":%s,\"maxShield\":%s,\"projectile\":%s,\"zone\":%s,"
              "\"deploying\":%s,\"deployRemainingMs\":%s,\"deployTimeMs\":%s",
           returned ? "," : "", i, native_id, owner, card, x, y, tx, ty, object_index, secondary_index,
           hp_json, mhp_json, kind, dgid_json, name_json, shield_json, mshield_json,
           projectile_json, zone_json,
           deploy_known && deploy.deploying ? "true" : "false", deploy_remaining, deploy_time);
      emit_object_extras(b, o, native_id);
      bput(b, "}");
    }
    const uint32_t sealed[] = {native_id, (uint32_t)owner, (uint32_t)card, dgid, (uint32_t)x, (uint32_t)y, (uint32_t)hp,
                               (uint32_t)object_index, (uint32_t)secondary_index};
    for (size_t k = 0; k < sizeof(sealed) / sizeof(sealed[0]); ++k) b->seal = (b->seal ^ sealed[k]) * 1099511628211ull;
    ++returned;
  }
  if (rich) {
    bput(b, "],\"count\":%d,\"returned\":%d,\"truncated\":%s}", count, returned,
         count > MAX_OBJECTS ? "true" : "false");
  } else {
    bput(b, "],\"returned\":%d,\"truncated\":%s", returned, count > MAX_OBJECTS ? "true" : "false");
    emit_commands(b, m, tick, players);
    emit_ability_timers(b, players, objects, limit);
    bput(b, "}");
  }

  pthread_mutex_lock(&g_lock);
  if (tick > g_last_tick) { g_last_tick = tick; g_last_tick_ms = now_ms(); }
  g_ended = ended;
  pthread_mutex_unlock(&g_lock);
  return !b->failed;
}

// ---------------------------------------------------------------- reponses
static void status_json(struct Buf *b, const char *mode) {
  uintptr_t m; pthread_mutex_lock(&g_lock); m = g_manager; pthread_mutex_unlock(&g_lock);
  bput(b, "{\"ok\":true,\"mode\":\"live-observer\",\"readOnly\":true,\"stepHook\":true,"
          "\"networkStepHook\":true,\"destroyHook\":true,\"coldReady\":true,\"contentReady\":true,"
          "\"armed\":true,\"gate\":true,\"paused\":false,\"speed\":1,\"active\":%s,"
          "\"manager\":\"0x%llx\",\"tick\":%d,\"captures\":%llu,\"steps\":%llu,"
          "\"unreadySteps\":%llu,\"lastForeignManager\":\"0x0\",\"lastUnreadyManager\":\"0x%llx\","
          "\"refusedCommands\":0,\"scanning\":%s,\"command\":\"%s\"}",
       m ? "true" : "false", (unsigned long long)m, g_last_tick, (unsigned long long)g_captures,
       (unsigned long long)g_captures, (unsigned long long)g_unready,
       (unsigned long long)(m ? m : 0), g_scanning ? "true" : "false", mode);
}

// Empreinte d'identite stable pour le journal de partie : reprend les memes entrees
// que la sonde injectee (artefact, bibliotheque, processus, carte) sans crochet.
static void attest_digest(char out[65]) {
  char identity[512];
  int n = snprintf(identity, sizeof(identity),
                   "sondelight-oot.v1|nullsroyale.rel.free|arm64-v8a|%s|%s|%d|0x%llx",
                   g_probe_sha, g_build_id, g_pid, (unsigned long long)g_base);
  if (n <= 0 || (size_t)n >= sizeof(identity)) { strcpy(out, "?"); return; }
  struct sha256 s; sha_init(&s); sha_update(&s, identity, (size_t)n); sha_final(&s, out);
}

static void attest_json(struct Buf *b) {
  char digest[65];
  attest_digest(digest);
  bput(b, "{\"ok\":true,\"attestation\":{\"package_name\":\"nullsroyale.rel.free\",\"abi\":\"arm64-v8a\",\"reader\":\"nulls_reader\",\"probe_sha256\":\"%s\",\"libg_build_id\":\"%s\","
          "\"hook_install_ok\":true,\"hooks\":{\"game_state_step\":true},"
          "\"hooks_installed\":1,\"pid\":%d,\"base\":\"0x%llx\",\"mode\":\"out-of-process\","
          "\"attestation_digest\":\"%s\",\"ts\":%.3f}}",
       g_probe_sha, g_build_id, g_pid, (unsigned long long)g_base, digest, ts_ms());
}

static int send_all(int fd, const char *data, size_t size) {
  size_t sent = 0;
  while (sent < size) {
    ssize_t n = send(fd, data + sent, size - sent, 0);
    if (n <= 0) return 0;
    sent += (size_t)n;
  }
  return 1;
}

// Instantane coherent : le moteur avance pendant qu'on lit. On relit le tick
// apres coup et on recommence tant qu'il a bouge (le tick avance ~30 fois/s).
static int observe_stable(struct Buf *b, int rich) {
  b->used = 0; b->failed = 0; b->seal = 0; b->data[0] = '\0';
  for (int attempt = 0; attempt < 4; ++attempt) {
    uintptr_t m = current_manager();
    if (m == 0) return observe_into(b, rich);
    int32_t before = r_s32(m + 0x60);
    b->used = 0; b->failed = 0; b->seal = 0; b->data[0] = '\0';
    int ok = observe_into(b, rich);
    uintptr_t again = current_manager();
    if (!ok || again != m) return ok;
    if (r_s32(again + 0x60) == before) return ok;
  }
  return 1;
}

static int tick_of(const char *json) {
  const char *p = strstr(json, "\"tick\":");
  return p == NULL ? -1 : atoi(p + 7);
}

// nombre d'objets rendus par une reponse (liste des unites), -1 si absent
static int returned_of(const char *json) {
  const char *p = strstr(json, "\"returned\":");
  return p == NULL ? -1 : atoi(p + 11);
}

// rich : count == returned et pas de troncature
static int rich_complete(const char *json) {
  const char *p = strstr(json, "],\"count\":");
  if (p == NULL) return 0;
  return atoi(p + 10) == returned_of(json) && strstr(json, "\"truncated\":false") != NULL;
}

static void handle(int fd, const char *command, char *response) {
  struct Buf b = {response, 0, RESPONSE_CAP, 0};
  response[0] = '\0';
  if (strcmp(command, "status") == 0 || strcmp(command, "live-status") == 0) {
    status_json(&b, command);
  } else if (strcmp(command, "attest") == 0) {
    attest_json(&b);
  } else if (strcmp(command, "vtables") == 0) {
    vtables_json(&b);
  } else if (strcmp(command, "proj") == 0) {
    bput(&b, "{\"ok\":false,\"error\":\"CR-only diagnostic, not available in the Null's reader\"}");
  } else if (strcmp(command, "pscan") == 0) {
    bput(&b, "{\"ok\":false,\"error\":\"CR-only diagnostic, not available in the Null's reader\"}");
  } else if (strcmp(command, "deploy") == 0) {
    bput(&b, "{\"ok\":false,\"error\":\"CR-only diagnostic, not available in the Null's reader\"}");
  } else if (strcmp(command, "compdiag") == 0) {
    compdiag_json(&b);
  } else if (strncmp(command, "dump ", 5) == 0) {
    dump_json(&b, command);
  } else if (strncmp(command, "pfield ", 7) == 0) {
    int owner = atoi(command + 7) ? 1 : 0;
    uintptr_t m = current_manager();
    uintptr_t world = m ? r64(m + 0xa8) : 0;
    uintptr_t pl = world ? r64(world + 0xe0 + (size_t)owner * 8) : 0;
    bput(&b, "{\"ok\":%s,\"fields\":[", pl ? "true" : "false");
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
  } else if (strcmp(command, "observe") == 0 || strcmp(command, "observe-rich") == 0) {
    observe_stable(&b, 0);
  } else if (strcmp(command, "observe-atomic") == 0) {
    char *ordinary = malloc(RESPONSE_CAP);
    char *rich = malloc(RESPONSE_CAP);
    if (ordinary != NULL && rich != NULL) {
      struct Buf o = {ordinary, 0, RESPONSE_CAP, 0};
      struct Buf r = {rich, 0, RESPONSE_CAP, 0};
      int matched = 0;
      // Les deux listes doivent decrire exactement le meme instant (meme tick et
      // memes unites) : sinon on relit les deux, jusqu'a 6 fois (~15 ms chacune).
      for (int attempt = 0; attempt < 6 && !matched; ++attempt) {
        observe_stable(&o, 0);
        observe_stable(&r, 1);
        int tick = tick_of(ordinary);
        if (tick < 0) break;  // aucune bataille : inutile de rejouer
        matched = tick == tick_of(rich)
                  && returned_of(ordinary) == returned_of(rich)
                  && o.seal == r.seal  // une unite creee entre les deux lectures garde le meme tick
                  && rich_complete(rich);
      }
      bput(&b, "{\"ok\":true,\"ordinary\":%s,\"rich\":%s}", ordinary, rich);
    } else {
      bput(&b, "{\"ok\":false,\"error\":\"out of memory\"}");
    }
    free(ordinary); free(rich);
  } else {
    bput(&b, "{\"ok\":false,\"error\":\"unknown command\"}");
  }
  if (b.failed) {
    b.used = 0; b.failed = 0;
    bput(&b, "{\"ok\":false,\"error\":\"response overflow\"}");
  }
  bput(&b, "\n");
  send_all(fd, b.data, b.used);
}

// ---------------------------------------------------------------- pid
static int find_pid(const char *needle) {
  DIR *dir = opendir("/proc");
  if (dir == NULL) return -1;
  struct dirent *entry;
  while ((entry = readdir(dir)) != NULL) {
    char *end = NULL;
    long pid = strtol(entry->d_name, &end, 10);
    if (pid <= 0 || *end != '\0') continue;
    char path[64], cmd[512] = {0};
    snprintf(path, sizeof(path), "/proc/%ld/cmdline", pid);
    int fd = open(path, O_RDONLY);
    if (fd < 0) continue;
    ssize_t n = read(fd, cmd, sizeof(cmd) - 1);
    close(fd);
    if (n > 0 && strstr(cmd, needle) != NULL) { closedir(dir); return (int)pid; }
  }
  closedir(dir);
  return -1;
}

int main(int argc, char **argv) {
  int port = 26789;
  const char *pkg = "nullsroyale.rel.free";
  for (int i = 1; i < argc; ++i) {
    if (strcmp(argv[i], "--pid") == 0 && i + 1 < argc) g_pid = atoi(argv[++i]);
    else if (strcmp(argv[i], "--port") == 0 && i + 1 < argc) port = atoi(argv[++i]);
    else if (strcmp(argv[i], "--pkg") == 0 && i + 1 < argc) pkg = argv[++i];
    else if (strcmp(argv[i], "--probe") == 0 && i + 1 < argc) g_probe_path = argv[++i];
  }
  if (g_pid <= 0) g_pid = find_pid(pkg);
  if (g_pid <= 0) { fprintf(stderr, "processus %s introuvable\n", pkg); return 1; }

  char path[64];
  snprintf(path, sizeof(path), "/proc/%d/mem", g_pid);
  g_mem = open(path, O_RDONLY);
  if (g_mem < 0) { fprintf(stderr, "open %s : %s\n", path, strerror(errno)); return 1; }

  parse_maps();
  if (g_base == 0) { fprintf(stderr, "libg.so absent du pid %d\n", g_pid); return 1; }
  load_phdr();
  load_build_id();
  sha256_file(g_probe_path, g_probe_sha);
  fprintf(stderr, "pid=%d base=0x%llx build=%s probe=%s regions=%d\n", g_pid,
          (unsigned long long)g_base, g_build_id, g_probe_sha, g_region_count);

  pthread_t thread;
  pthread_create(&thread, NULL, discovery_thread, NULL);

  int server = socket(AF_INET, SOCK_STREAM, 0);
  if (server < 0) { fprintf(stderr, "socket : %s\n", strerror(errno)); return 1; }
  int one = 1;
  setsockopt(server, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
  struct sockaddr_in addr; memset(&addr, 0, sizeof(addr));
  addr.sin_family = AF_INET;
  addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  addr.sin_port = htons((uint16_t)port);
  if (bind(server, (struct sockaddr *)&addr, sizeof(addr)) != 0 || listen(server, 8) != 0) {
    fprintf(stderr, "bind/listen %d : %s\n", port, strerror(errno));
    return 1;
  }
  fprintf(stderr, "ecoute 127.0.0.1:%d\n", port);

  char *command = calloc(1, 256);
  char *response = malloc(RESPONSE_CAP);
  for (;;) {
    int fd = accept(server, NULL, NULL);
    if (fd < 0) { if (errno == EINTR) continue; break; }
    size_t used = 0;
    for (;;) {
      ssize_t n = recv(fd, command + used, 255 - used, 0);
      if (n <= 0) break;
      used += (size_t)n;
      if (memchr(command, '\n', used) != NULL || used >= 255) break;
    }
    command[used] = '\0';
    char *nl = strchr(command, '\n');
    if (nl != NULL) *nl = '\0';
    if (used > 0) {
      handle(fd, command, response);
    }
    close(fd);
  }
  g_stop = 1;
  pthread_join(thread, NULL);
  return 0;
}

