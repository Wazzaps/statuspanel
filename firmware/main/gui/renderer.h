#pragma once

#include "image.h"

/** Start the render task, call this from the main task */
void init_renderer(void);

/**
 * Show a new image, starting from the next frame. Takes ownership of the
 * image, never blocks, and can be called from any task.
 */
void renderer_set_image(image_t* image);

/**
 * Tell that the current image is still up to date. Without this or a new image
 * for a while, a mark is shown on top of it. Can be called from any task.
 */
void renderer_keepalive(void);

typedef struct {
    /** What was on screen when the finger went down, and where in that image it was */
    uint8_t image_id;
    uint16_t x;
    uint16_t y;
} click_t;

typedef struct {
    uint8_t image_id;
    /** Positions on the screen */
    int start_x;
    int start_y;
    int end_x;
    int end_y;
} drag_t;

/** Tell where the finger is, for scrolling. Call this for every reading from the touch controller */
void renderer_touch(int x, int y);

/** The finger was lifted. Returns true if that was a click on the image, and not scrolling */
bool renderer_release(click_t* click, drag_t* drag);
