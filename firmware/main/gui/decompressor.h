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
#define DECOMPRESSOR_BUFFER_SIZE (DECOMPRESSOR_WINDOW_SIZE + 4096)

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
    uint8_t buffer[DECOMPRESSOR_BUFFER_SIZE];
} decompressor_t;

/** Start decompressing. The input must stay around until done */
void decompressor_init(decompressor_t* d, const uint8_t* input, size_t size);

/**
 * Get exactly the next `size` bytes, or skip over them if `out` is NULL.
 * Returns false if the input ended before that.
 */
bool decompressor_read(decompressor_t* d, uint8_t* out, size_t size);
