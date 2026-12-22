#pragma once

#include <stdbool.h>

/**
 * Opening another image by pulling it down from the top of the screen. The edge between the images
 * follows the finger. Like scroll.h, this doesn't know about tasks or time.
 */

typedef enum {
    PULL_NONE,
    /** The finger is down in the right place, but didn't move enough yet */
    PULL_WAITING,
    PULL_DRAGGING,
    /** Lifted too early, so it's going back up */
    PULL_CLOSING,
    /** Lifted, and the other image should open. Stays like this until `pull_reset` */
    PULL_OPENED,
} pull_state_t;

typedef struct {
    pull_state_t state;
    int start_x;
    int start_y;
    /** How far down the edge is, from 0 to PULL_LENGTH */
    float edge;
    /** Of the finger, in pixels per second. Positive is down */
    float velocity;
    int last_y;
    double last_time;
} pull_t;

/** Where the edge is when the image is fully open. It's soft, so that's below the screen */
extern const float PULL_LENGTH;

void pull_reset(pull_t* pull);

/** The finger went down. Only call when there is something to open */
void pull_press(pull_t* pull, int x, int y, double now);

/** Tell where the finger is, call this for every new touch reading after the first */
void pull_move(pull_t* pull, int x, int y, double now);

/** The finger was lifted. Returns false if it wasn't pulling, otherwise the state is now either opened or closing */
bool pull_release(pull_t* pull, double now);

/** Advance the closing animation, call this for every frame */
void pull_update(pull_t* pull, float elapsed);

/** How many seconds it should take to finish opening after the finger was lifted */
float pull_opening_time(const pull_t* pull);
