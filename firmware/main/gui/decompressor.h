#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/**
 * Decompressor for the heatshrink format, https://github.com/atomicobject/heatshrink
 *
 * The original one is made to run with as little memory as possible, and goes through
 * the data bit by bit. That's too slow to do a full screen on every frame, so this one
 * takes a few KB and copies whole matches at once instead.
 */

/** Must match what the image was compressed with */
#define DECOMPRESSOR_WINDOW_BITS 10
#define DECOMPRESSOR_LOOKAHEAD_BITS 9

#define DECOMPRESSOR_WINDOW_SIZE (1 << DECOMPRESSOR_WINDOW_BITS)
/** With a bit of space at the start for alignment, and at the end since copying can go past it */
#define DECOMPRESSOR_BUFFER_SIZE (4 + DECOMPRESSOR_WINDOW_SIZE + 4096 + 4)

/** The most that can be asked from `decompressor_get` */
#define DECOMPRESSOR_MAX_GET 2048

typedef struct {
    const uint8_t* input;
    const uint8_t* input_end;

    /** Input bits that weren't used yet, starting from the top one */
    uint32_t bits;
    int bit_count;
    /** How many of these are made up, because the input ended */
    int padding_bits;

    /** Decompressed data, buffer[read..write] was not returned yet. What's before it is the window */
    size_t read;
    size_t write;
    __attribute__((aligned(4))) uint8_t buffer[DECOMPRESSOR_BUFFER_SIZE];
} decompressor_t;

/** Everything needed to continue decompressing from the middle of the data */
typedef struct {
    /** Offset in the decompressed data */
    size_t position;
    const uint8_t* input;
    const uint8_t* input_end;
    uint32_t bits;
    int bit_count;
    int padding_bits;
    uint8_t window[DECOMPRESSOR_WINDOW_SIZE];
} decompressor_checkpoint_t;

/** Start decompressing. The input must stay around until done */
void decompressor_init(decompressor_t* d, const uint8_t* input, size_t size);

/**
 * Get exactly the next `size` bytes, or skip over them if `out` is NULL.
 * Returns false if the input ended before that.
 */
bool decompressor_read(decompressor_t* d, uint8_t* out, size_t size);

/**
 * Same, but without copying them. The result is aligned to 4 bytes, and valid until the
 * next call to anything here. Returns NULL if the input ended before that.
 */
const uint8_t* decompressor_get(decompressor_t* d, size_t size);

/**
 * Go through all of the data, saving a checkpoint about every `interval` decompressed bytes, up to
 * `max_count` of them. The first one is always at the start. Returns how many were saved.
 */
size_t decompressor_make_checkpoints(decompressor_t* d, decompressor_checkpoint_t* checkpoints, size_t max_count, size_t interval);

/** Continue from a checkpoint. The next byte to be read is the one at its `position` */
void decompressor_resume(decompressor_t* d, const decompressor_checkpoint_t* checkpoint);
