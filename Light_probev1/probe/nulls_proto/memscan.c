// memscan : recherche en LECTURE SEULE dans /proc/<pid>/mem (outil de recherche d'offsets, pas utilise en jeu).
//   memscan <pid> val32 <valeur>             -> adresses contenant cet entier 32 bits
//   memscan <pid> ptr <debut_hex> <fin_hex>  -> adresses contenant un pointeur dans [debut, fin)
// Seules les regions lisibles et inscriptibles (donnees, tas) sont parcourues.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <fcntl.h>
#include <unistd.h>

int main(int argc, char **argv) {
  if (argc < 4) { fprintf(stderr, "usage\n"); return 2; }
  char path[64]; snprintf(path, sizeof path, "/proc/%s/maps", argv[1]);
  FILE *maps = fopen(path, "r");
  snprintf(path, sizeof path, "/proc/%s/mem", argv[1]);
  int fd = open(path, O_RDONLY);
  if (!maps || fd < 0) { perror("open"); return 1; }
  int mode_ptr = strcmp(argv[2], "ptr") == 0;
  uint32_t v32 = mode_ptr ? 0 : (uint32_t)strtoul(argv[3], 0, 0);
  uint64_t lo = mode_ptr ? strtoull(argv[3], 0, 16) : 0, hi = mode_ptr ? strtoull(argv[4], 0, 16) : 0;
  static uint8_t buf[1 << 20];
  char line[512]; int hits = 0;
  while (fgets(line, sizeof line, maps) && hits < 400) {
    unsigned long long a, b; char perm[8] = {0}; unsigned long long off; char dev[16]; unsigned long ino; char name[256] = "";
    if (sscanf(line, "%llx-%llx %7s %llx %15s %lu %255[^\n]", &a, &b, perm, &off, dev, &ino, name) < 6) continue;
    if (perm[0] != 'r' || perm[1] != 'w') continue;
    if (strstr(name, "[vvar]") || strstr(name, "/dev/") || b - a > (1ull << 31)) continue;
    for (unsigned long long p = a; p < b; p += sizeof buf) {
      size_t n = (size_t)((b - p) < sizeof buf ? (b - p) : sizeof buf);
      ssize_t r = pread64(fd, buf, n, (off64_t)p);
      if (r <= 0) break;
      if (!mode_ptr) {
        for (ssize_t i = 0; i + 4 <= r; i += 4)
          if (*(uint32_t *)(buf + i) == v32) { printf("%llx %s\n", p + i, name); if (++hits >= 400) break; }
      } else {
        for (ssize_t i = 0; i + 8 <= r; i += 8) {
          uint64_t x = *(uint64_t *)(buf + i);
          if (x >= lo && x < hi) { printf("%llx %llx %s\n", p + i, (unsigned long long)x, name); if (++hits >= 400) break; }
        }
      }
      if (hits >= 400) break;
    }
  }
  return 0;
}
