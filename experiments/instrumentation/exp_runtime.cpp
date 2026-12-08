// Runtime pointer-target observation
//
// Tracks live allocated intervals (globals, stack allocas, heap allocations)
// mapped to !exp_site IDs and records every unique (deref_site, alloc_site)
// pair observed during execution. Writes results to $EXP_LOG_OUT on exit.
//
// Data structures:
// - AllocInterval: tracks address range [start, end) -> site_id, frame_id
// - pairs: open-addressed hash set of (deref_site, alloc_site) pairs

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <utility>
#include <vector>

namespace {

struct AllocInterval {
    uintptr_t start;
    uintptr_t end;
    uint32_t site_id;
    uint64_t frame_id;
};

static uint64_t next_frame_id = 1;
static bool initialized = false;
static bool dumped = false;

static std::map<uintptr_t, AllocInterval> *allocs = nullptr;
static std::vector<std::pair<uintptr_t, uint64_t>> *frame_stack = nullptr;

static uint64_t *pairs = nullptr;
static size_t pairs_cap = 0;
static size_t pairs_len = 0;

static inline size_t pair_slot(uint64_t k, size_t mask) {
    return static_cast<size_t>((k >> 32) ^ k) & mask;
}

static void dump_pairs_atexit() {
    if (dumped) return;
    dumped = true;
    const char *out_path = std::getenv("EXP_LOG_OUT");
    if (!out_path || !*out_path) return;
    FILE *fp = std::fopen(out_path, "w");
    if (!fp) {
        std::fprintf(stderr, "exp_runtime: failed to open %s\n", out_path);
        return;
    }
    if (pairs) {
        for (size_t i = 0; i < pairs_cap; ++i) {
            uint64_t k = pairs[i];
            if (k == 0) continue;
            uint32_t deref_site = static_cast<uint32_t>(k >> 32);
            uint32_t alloc_site = static_cast<uint32_t>(k & 0xffffffffULL) - 1U;
            std::fprintf(fp, "OBS %u %u\n", deref_site, alloc_site);
        }
    }
    std::fclose(fp);
}

static void ensure_init() {
    if (initialized) return;
    initialized = true;
    allocs = new std::map<uintptr_t, AllocInterval>();
    frame_stack = new std::vector<std::pair<uintptr_t, uint64_t>>();
    pairs_cap = 65536;
    pairs = static_cast<uint64_t *>(std::calloc(pairs_cap, sizeof(uint64_t)));
    std::atexit(dump_pairs_atexit);
}

static void pairs_grow() {
    size_t new_cap = pairs_cap * 2;
    uint64_t *new_tbl = static_cast<uint64_t *>(std::calloc(new_cap, sizeof(uint64_t)));
    size_t mask = new_cap - 1;
    for (size_t i = 0; i < pairs_cap; ++i) {
        uint64_t k = pairs[i];
        if (k == 0)
            continue;
        size_t idx = pair_slot(k, mask);
        while (new_tbl[idx] != 0)
            idx = (idx + 1) & mask;
        new_tbl[idx] = k;
    }
    std::free(pairs);
    pairs = new_tbl;
    pairs_cap = new_cap;
}

static inline void record_pair(uint32_t deref_site, uint32_t alloc_site) {
    uint64_t k = (static_cast<uint64_t>(deref_site) << 32) | (static_cast<uint64_t>(alloc_site) + 1ULL);
    size_t mask = pairs_cap - 1;
    size_t idx = pair_slot(k, mask);
    while (true) {
        uint64_t cur = pairs[idx];
        if (cur == k) return;
        if (cur == 0) {
            if ((pairs_len + 1) * 10 >= pairs_cap * 7) {
                pairs_grow();
                mask = pairs_cap - 1;
                idx = pair_slot(k, mask);
                while (pairs[idx] != 0) idx = (idx + 1) & mask;
            }
            pairs[idx] = k;
            ++pairs_len;
            return;
        }
        idx = (idx + 1) & mask;
    }
}

static void insert_interval(uintptr_t start, uintptr_t end, uint32_t site_id, uint64_t frame_id) {
    ensure_init();
    if (end <= start) end = start + 1;
    auto it = allocs->lower_bound(start);
    if (it != allocs->begin()) {
        auto prev = std::prev(it);
        if (prev->second.end > start) it = prev;
    }
    while (it != allocs->end() && it->first < end) it = allocs->erase(it);
    (*allocs)[start] = AllocInterval{start, end, site_id, frame_id};
}

static void remove_interval_at(uintptr_t start) {
    if (!allocs) return;
    auto it = allocs->find(start);
    if (it != allocs->end()) allocs->erase(it);
}

} // namespace

extern "C" {

void __exp_reg_global(const void *ptr, uint64_t size, uint32_t site_id) {
    if (!ptr || site_id == 0) return;
    uintptr_t start = reinterpret_cast<uintptr_t>(ptr);
    uintptr_t end = start + (size > 0 ? static_cast<uintptr_t>(size) : 1);
    insert_interval(start, end, site_id, 0);
}

uint64_t __exp_enter_frame(void) {
    ensure_init();
    return next_frame_id++;
}

void __exp_leave_frame(uint64_t frame_id) {
    if (!frame_stack) return;
    while (!frame_stack->empty() && frame_stack->back().second == frame_id) {
        remove_interval_at(frame_stack->back().first);
        frame_stack->pop_back();
    }
}

void __exp_reg_alloca(const void *ptr, uint64_t size, uint32_t site_id, uint64_t frame_id) {
    if (!ptr || site_id == 0) return;
    uintptr_t start = reinterpret_cast<uintptr_t>(ptr);
    uintptr_t end = start + (size > 0 ? static_cast<uintptr_t>(size) : 1);
    insert_interval(start, end, site_id, frame_id);
    frame_stack->push_back({start, frame_id});
}

void __exp_reg_heap(const void *ptr, uint64_t size, uint32_t site_id) {
    if (!ptr || site_id == 0) return;
    uintptr_t start = reinterpret_cast<uintptr_t>(ptr);
    uintptr_t end = start + (size > 0 ? static_cast<uintptr_t>(size) : 1);
    insert_interval(start, end, site_id, 0);
}

void __exp_reg_realloc(const void *old_ptr, const void *new_ptr, uint64_t size, uint32_t site_id) {
    if (new_ptr && old_ptr && old_ptr != new_ptr)
        remove_interval_at(reinterpret_cast<uintptr_t>(old_ptr));
    if (new_ptr && site_id != 0)
        __exp_reg_heap(new_ptr, size, site_id);
}

void __exp_reg_strdup(const void *ptr, uint32_t site_id) {
    if (!ptr || site_id == 0) return;
    size_t len = std::strlen(static_cast<const char *>(ptr)) + 1;
    __exp_reg_heap(ptr, len, site_id);
}

void __exp_unreg_heap(const void *ptr) {
    if (!ptr) return;
    remove_interval_at(reinterpret_cast<uintptr_t>(ptr));
}

void __exp_deref(const void *ptr, uint32_t deref_site_id) {
    if (!initialized) ensure_init();
    uintptr_t addr = reinterpret_cast<uintptr_t>(ptr);
    uint32_t alloc_site = 0;
    auto it = allocs->upper_bound(addr);
    if (it != allocs->begin()) {
        --it;
        if (addr >= it->second.start && addr < it->second.end)
            alloc_site = it->second.site_id;
    }
    record_pair(deref_site_id, alloc_site);
}

} // extern "C"
