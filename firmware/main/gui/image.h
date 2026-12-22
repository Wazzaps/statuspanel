#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "decompressor.h"
#include "protocol/protocol.h"

/**
 * An image as received from the computer. It stays compressed, and is
 * decompressed straight into the framebuffer on every frame.
 *
 * See msg_image_begin_t for what the fields mean, and the format for the pixels.
 */
typedef struct image {
    /** Chosen by the sender, reported back with every click */
    uint8_t id;
    /** See IMAGE_* in protocol.h */
    uint8_t role;
    /** What `renderer_get_open_count` was when it started to be received */
    unsigned open_count;
    uint8_t view;
    uint8_t format;
    uint16_t width;
    uint16_t height;
    uint16_t header_height;
    uint16_t background;
    uint8_t transition;
    uint16_t transition_duration;
    bool transition_blur;
    bool autolock;

    /** For starting from the middle of the image, when it's scrolled */
    decompressor_checkpoint_t* checkpoints;
    size_t checkpoint_count;

    /** Set by `image_parse`. The header is only for indexed images */
    const indexed_header_t* indexed_header;
    const uint8_t* compressed;
    size_t compressed_size;

    /** The decompressed image, or NULL if it's decompressed again for every frame. See `image_prepare` */
    uint8_t* pixels;

    size_t size;
    uint8_t data[];
} image_t;

/** Allocate an image with room for `size` compressed bytes, NULL when out of memory */
image_t* image_alloc(size_t size);

void image_free(image_t* image);

/** Make an image out of what's in a framebuffer, NULL when out of memory */
image_t* image_from_framebuffer(const uint16_t* framebuffer);

/** Call once all of the fields and the data are set. Returns false if the data is invalid */
bool image_parse(image_t* image);

/**
 * Call after parsing and before rendering. Returns false when out of memory.
 *
 * Indexed images are decompressed here if they're not too big. They're usually animated, and have
 * noisy details that take too long to decompress in every frame.
 */
bool image_prepare(image_t* image);

/** How wide the edge between the images is in a transition, in pixels */
#define IMAGE_TRANSITION_EDGE 64

/** The biggest size of the blur, in pixels */
#define IMAGE_MAX_BLUR 8

/** One image replacing another, see TRANSITION_* in protocol.h */
typedef struct {
    /** The old image, must have `pixels` */
    const image_t* from;
    int from_scroll;
    uint8_t type;
    /** From 0 to 1 */
    float progress;
} image_transition_t;

/** How far the image can be scrolled, 0 if it fits on the screen */
int image_max_scroll(const image_t* image);

/** Which row of the image is at the given row of the screen, -1 if there is none */
int image_row_at(const image_t* image, int screen_y, int scroll);

/**
 * Draw the image, scrolled down by the given number of rows, which may be out of range. The time is
 * for the animation, in milliseconds. An image that's narrower than the screen is put on the left.
 * Without an image (NULL) the screen is just cleared. The transition is NULL when there is none.
 * The blur of the images is limited to `max_blur`, 1 is none.
 */
void image_render(const image_t* image, uint16_t* framebuffer, int scroll, int64_t time,
    const image_transition_t* transition, int max_blur);
