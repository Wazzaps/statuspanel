#pragma once

#include <stdbool.h>
#include <stdint.h>

/** Moving the finger further than this makes it a drag, not a click */
#define SCROLL_CLICK_MAX_MOVEMENT 14

/**
 * Scrolling with a finger, including momentum and bouncing at the ends. Doesn't know about
 * tasks or time, whoever uses it has to take care of locking and pass the time in seconds.
 */
typedef struct {
    /** Where we are, can be out of range while bouncing */
    float offset;
    float velocity;
    int max;

    bool pressed;
    /** The finger moved enough to be sure that it's not a click */
    bool dragging;
    /** The finger stopped a moving list, which isn't a click either */
    bool caught;
    int press_y;
    /** The scroll offset if there were no limits, while dragging */
    float drag_offset;
    int last_y;
    double last_time;

    /** Last time that something moved */
    double moved_time;
} scroll_t;

/** Set how far it's possible to scroll. Goes back to the top on `reset`, otherwise stays in place */
void scroll_set_max(scroll_t* scroll, int max, bool reset);

/** Tell where the finger is, call this for every new touch reading */
void scroll_touch(scroll_t* scroll, int y, double now);

/** The finger was lifted. Returns true if it was a click */
bool scroll_release(scroll_t* scroll, double now);

/** Advance the animation, call this for every frame. Returns the offset to draw with */
int scroll_update(scroll_t* scroll, double now, float elapsed);
