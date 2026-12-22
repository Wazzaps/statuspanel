#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "decompressor.h"

/**
 * An image as received from the computer. It stays compressed, and is
 * decompressed straight into the framebuffer on every frame.
 *
 * Once decompressed it is `width * height` little endian 16bit pixels, with
 * blue in the top 5 bits, green in the middle 6 and red in the low 5, which is
 * what the panel takes. See msg_image_begin_t for what the fields mean.
 */
typedef struct image {
    /** Chosen by the sender, reported back with every click */
    uint8_t id;
    uint8_t view;
    uint16_t width;
    uint16_t height;
    uint16_t header_height;
    uint16_t background;

    /** For starting from the middle of the image, when it's scrolled */
    decompressor_checkpoint_t* checkpoints;
    size_t checkpoint_count;

    size_t size;
    uint8_t data[];
} image_t;

/** Allocate an image with room for `size` compressed bytes, NULL when out of memory */
image_t* image_alloc(size_t size);

void image_free(image_t* image);

/** Call once all of the fields are set, before rendering it. Returns false when out of memory */
bool image_prepare(image_t* image);

/** How far the image can be scrolled, 0 if it fits on the screen */
int image_max_scroll(const image_t* image);

/** Which row of the image is at the given row of the screen, -1 if there is none */
int image_row_at(const image_t* image, int screen_y, int scroll);

/**
 * Draw the image scrolled down by the given number of rows, which may be out of range. An image that's
 * narrower than the screen is put on the left. Without an image (NULL) the screen is just cleared.
 */
void image_render(const image_t* image, uint16_t* framebuffer, int scroll);
