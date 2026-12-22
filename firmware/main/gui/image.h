#pragma once

#include <stddef.h>
#include <stdint.h>

/**
 * An image as received from the computer. It stays compressed, and is
 * decompressed straight into the framebuffer on every frame.
 *
 * Once decompressed it is `width * height` little endian 16bit pixels, with
 * blue in the top 5 bits, green in the middle 6 and red in the low 5, which is
 * what the panel takes.
 */
typedef struct image {
    /** Chosen by the sender, reported back with every click */
    uint8_t id;
    uint16_t width;
    uint16_t height;
    size_t size;
    uint8_t data[];
} image_t;

/** Allocate an image with room for `size` compressed bytes, NULL when out of memory */
image_t* image_alloc(size_t size);

void image_free(image_t* image);

/**
 * Draw the image with its top left corner at x, y (which may be off-screen).
 * Everything the image doesn't cover is filled with `background`, and without
 * an image (NULL) that's the entire screen.
 */
void image_render(const image_t* image, uint16_t* framebuffer, int x, int y, uint16_t background);
