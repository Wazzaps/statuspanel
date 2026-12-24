#pragma once

#include "image.h"

/** Start the render task, call this from the main task */
void init_renderer(void);

/**
 * Show a new image starting from the next frame, or keep it for pulling, depending on its role. Takes ownership of the
 * image, never blocks, and can be called from any task.
 */
void renderer_set_image(image_t* image);

/**
 * Tell that the current image is still up to date. Without this or a new image
 * for a while, a mark is shown on top of it. Can be called from any task.
 */
void renderer_keepalive(void);

/** Rotate everything by 180 degrees starting from the next frame, including the touch. Can be called from any task */
void renderer_set_rotated(bool rotated);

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

/**
 * Tell where the finger is, for scrolling. Call this for every reading from the touch controller, the rotation
 * is taken care of here
 */
void renderer_touch(int x, int y);

typedef enum {
    /** On the image, and not scrolling. Sets `click` */
    RELEASE_CLICK,
    /** Sets `drag` */
    RELEASE_DRAG,
    /** The image that was waiting for it was pulled down, and either opened or not. Sets `pulled_id` */
    RELEASE_PULL_OPENED,
    RELEASE_PULL_CLOSED,
} release_t;

/** The finger was lifted. Returns what it did */
release_t renderer_release(click_t* click, drag_t* drag, uint8_t* pulled_id);

/** How many images were opened by pulling them. Images that are older than the last time are stale */
unsigned renderer_get_open_count(void);
