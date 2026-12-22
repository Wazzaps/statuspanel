#include "scroll.h"

#include <math.h>
#include <stdlib.h>

/** Seconds that it takes to lose about two thirds of the speed */
#define FRICTION_TIME 0.35f
/** Same, for the distance from the edge when going back to it */
#define BOUNCE_TIME 0.09f
/** Same, but for how long the velocity of the finger is remembered */
#define VELOCITY_SMOOTHING_TIME 0.03f

/** In pixels per second */
#define MIN_VELOCITY 15.f
#define MAX_VELOCITY 5000.f
/** When faster than this, touching the list stops it instead of clicking */
#define CATCH_VELOCITY 60.f

/** A finger that stays this long without moving doesn't throw the list when lifted */
#define HOLD_TIME 0.08f

static float clamp(float value, float min, float max) {
    return value < min ? min : value > max ? max : value;
}

void scroll_set_max(scroll_t* scroll, int max, bool reset) {
    scroll->max = max;
    if (reset) {
        scroll->offset = 0;
        scroll->velocity = 0;
        // The finger is still on whatever was there before
        scroll->caught = scroll->pressed;
        scroll->dragging = false;
        scroll->press_y = scroll->last_y;
    }
    // Without a reset an offset that's out of range now is handled by the bounce
}

void scroll_touch(scroll_t* scroll, int y, double now) {
    if (!scroll->pressed) {
        scroll->pressed = true;
        scroll->dragging = false;
        scroll->caught = fabsf(scroll->velocity) > CATCH_VELOCITY;
        scroll->velocity = 0;
        scroll->press_y = y;
        scroll->last_y = y;
        scroll->last_time = now;
        return;
    }

    if (!scroll->dragging) {
        if (abs(y - scroll->press_y) <= SCROLL_CLICK_MAX_MOVEMENT) {
            return;
        }
        // Start from here, so it doesn't jump by the distance that was ignored until now
        scroll->dragging = true;
        scroll->drag_offset = scroll->offset;
        scroll->last_y = y;
        scroll->last_time = now;
        return;
    }

    if (y == scroll->last_y || now <= scroll->last_time) {
        return;
    }
    float moved = (float)(scroll->last_y - y);
    float elapsed = (float)(now - scroll->last_time);
    float weight = 1 - expf(-elapsed / VELOCITY_SMOOTHING_TIME);
    scroll->velocity += (moved / elapsed - scroll->velocity) * weight;
    scroll->last_y = y;
    scroll->last_time = now;

    // Out of range the list only follows at a third of the speed
    scroll->drag_offset += moved;
    float inside = clamp(scroll->drag_offset, 0, (float)scroll->max);
    scroll->offset = scroll->max > 0 ? inside + (scroll->drag_offset - inside) / 3 : 0;
    scroll->moved_time = now;
}

bool scroll_release(scroll_t* scroll, double now) {
    bool click = scroll->pressed && !scroll->dragging && !scroll->caught;
    if (!scroll->dragging || scroll->max == 0 || now - scroll->last_time > HOLD_TIME) {
        scroll->velocity = 0;
    }
    scroll->velocity = clamp(scroll->velocity, -MAX_VELOCITY, MAX_VELOCITY);
    scroll->pressed = false;
    scroll->dragging = false;
    scroll->caught = false;
    return click;
}

int scroll_update(scroll_t* scroll, double now, float elapsed) {
    if (!scroll->dragging) {
        float old_offset = scroll->offset;

        scroll->offset += scroll->velocity * elapsed;
        scroll->velocity *= expf(-elapsed / FRICTION_TIME);
        if (fabsf(scroll->velocity) < MIN_VELOCITY) {
            scroll->velocity = 0;
        }

        float outside = scroll->offset - clamp(scroll->offset, 0, (float)scroll->max);
        if (outside != 0) {
            float decay = expf(-elapsed / BOUNCE_TIME);
            scroll->velocity *= decay;
            scroll->offset -= fabsf(outside) < 0.5f ? outside : outside * (1 - decay);
        }

        if (scroll->offset != old_offset) {
            scroll->moved_time = now;
        }
    }
    return (int)lroundf(scroll->offset);
}
