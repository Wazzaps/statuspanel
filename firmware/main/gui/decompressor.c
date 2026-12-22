#include "decompressor.h"

#include <string.h>

#define MAX_MATCH_SIZE (1 << DECOMPRESSOR_LOOKAHEAD_BITS)

void decompressor_init(decompressor_t* d, const uint8_t* input, size_t size) {
    d->input = input;
    d->input_end = input + size;
    d->bits = 0;
    d->bit_count = 0;
    d->padding_bits = 0;

    // The format allows referring to the window before anything was written to it
    memset(d->buffer, 0, DECOMPRESSOR_WINDOW_SIZE);
    d->read = DECOMPRESSOR_WINDOW_SIZE;
    d->write = DECOMPRESSOR_WINDOW_SIZE;
}

/** Copy `size` bytes from `distance` bytes ago. These may overlap, which repeats the last `distance` bytes */
static void copy_match(uint8_t* to, size_t distance, size_t size) {
    // Solid colors are most of a typical image, fill them a word at a time
    if (distance == sizeof(uint16_t) && size >= 16) {
        uint8_t* end = to + size;
        uint8_t* start = to + sizeof(uint32_t);
        while (to < start || (uintptr_t)to % sizeof(uint32_t) != 0) {
            to[0] = to[-2];
            to++;
        }
        uint32_t* word = (uint32_t*)to;
        uint32_t color = word[-1];
        for (size_t count = (end - to) / sizeof(uint32_t); count > 0; count--) {
            *word++ = color;
        }
        for (to = (uint8_t*)word; to < end; to++) {
            to[0] = to[-2];
        }
        return;
    }

    // Every copy doubles the amount that can be copied at once
    const uint8_t* from = to - distance;
    while (size > distance) {
        memcpy(to, from, distance);
        to += distance;
        size -= distance;
        distance *= 2;
    }
    memcpy(to, from, size);
}

/** Decompress as much as fits. Only call once everything in the buffer was read */
static bool refill(decompressor_t* d) {
    uint8_t* buffer = d->buffer;
    size_t write = d->write;

    // Go back to the start of the buffer, keeping only the window
    if (write > DECOMPRESSOR_WINDOW_SIZE) {
        memmove(buffer, buffer + write - DECOMPRESSOR_WINDOW_SIZE, DECOMPRESSOR_WINDOW_SIZE);
        write = DECOMPRESSOR_WINDOW_SIZE;
    }
    d->read = write;

    const uint8_t* input = d->input;
    uint32_t bits = d->bits;
    int bit_count = d->bit_count;

    while (write <= DECOMPRESSOR_BUFFER_SIZE - MAX_MATCH_SIZE) {
        // Have at least 25 bits, more than the longest token
        while (bit_count <= 24) {
            if (input < d->input_end) {
                bits |= (uint32_t)*input++ << (24 - bit_count);
            } else {
                d->padding_bits += 8;
            }
            bit_count += 8;
        }

        int used;
        size_t size;
        if (bits >> 31) {
            // A literal, 1 followed by the byte
            used = 1 + 8;
            size = 1;
            buffer[write] = bits >> (32 - used);
        } else {
            // A match, 0 followed by the distance and the size
            used = 1 + DECOMPRESSOR_WINDOW_BITS + DECOMPRESSOR_LOOKAHEAD_BITS;
            uint32_t token = bits >> (32 - used);
            size_t distance = (token >> DECOMPRESSOR_LOOKAHEAD_BITS) + 1;
            size = (token & (MAX_MATCH_SIZE - 1)) + 1;

            copy_match(buffer + write, distance, size);
        }

        if (bit_count - used < d->padding_bits) {
            break; // That one wasn't really there
        }
        bits <<= used;
        bit_count -= used;
        write += size;
    }

    d->input = input;
    d->bits = bits;
    d->bit_count = bit_count;
    d->write = write;
    return d->write > d->read;
}

bool decompressor_read(decompressor_t* d, uint8_t* out, size_t size) {
    while (size > 0) {
        if (d->read == d->write && !refill(d)) {
            return false;
        }
        size_t available = d->write - d->read;
        size_t count = size < available ? size : available;
        if (out != NULL) {
            memcpy(out, d->buffer + d->read, count);
            out += count;
        }
        d->read += count;
        size -= count;
    }
    return true;
}
