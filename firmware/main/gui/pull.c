#include "pull.h"

#include <math.h>
#include <stdlib.h>

#include "drivers/lcd_panel.h"
#include "image.h"
#include "scroll.h"

/** The finger has to start in this part of the screen */
#define START_HEIGHT (LCD_HEIGHT / 4)

/** The finger starts below the top of the screen, after this many pixels the edge catches up with it */
#define CATCH_UP_DISTANCE 100

/** Lifting the finger opens it after this distance, unless it's thrown back up. When thrown down any distance is enough */
#define OPEN_DISTANCE (LCD_HEIGHT / 6)
#define THROW_VELOCITY 300.f

/** In pixels per second, for finishing without the finger */
#define FINISH_VELOCITY 1400.f

#define VELOCITY_SMOOTHING_TIME 0.03f
/** A finger that stays this long without moving isn't throwing */
#define HOLD_TIME 0.08

const float PULL_LENGTH = LCD_HEIGHT + IMAGE_TRANSITION_EDGE;

void pull_reset(pull_t* pull) {
    *pull = (pull_t){ .state = PULL_NONE };
}

void pull_press(pull_t* pull, int x, int y, double now) {
    pull_reset(pull);
    if (y < START_HEIGHT) {
        *pull = (pull_t){ .state = PULL_WAITING, .start_x = x, .start_y = y, .last_y = y, .last_time = now };
    }
}

void pull_move(pull_t* pull, int x, int y, double now) {
    int down = y - pull->start_y;
    if (pull->state == PULL_WAITING) {
        int sideways = abs(x - pull->start_x);
        if (sideways <= SCROLL_CLICK_MAX_MOVEMENT && abs(down) <= SCROLL_CLICK_MAX_MOVEMENT) {
            return;
        }
        pull->state = down > sideways ? PULL_DRAGGING : PULL_NONE;
    }
    if (pull->state != PULL_DRAGGING) {
        return;
    }

    // The middle of the edge should be under the finger
    const float half = IMAGE_TRANSITION_EDGE / 2.f;
    float behind = fmaxf(1 - (float)down / CATCH_UP_DISTANCE, 0);
    pull->edge = fminf(fmaxf(y + half - (pull->start_y + half) * behind, 0), PULL_LENGTH);

    if (y != pull->last_y && now > pull->last_time) {
        float elapsed = (float)(now - pull->last_time);
        float weight = 1 - expf(-elapsed / VELOCITY_SMOOTHING_TIME);
        pull->velocity += ((y - pull->last_y) / elapsed - pull->velocity) * weight;
        pull->last_y = y;
        pull->last_time = now;
    }
}

bool pull_release(pull_t* pull, double now) {
    if (pull->state != PULL_DRAGGING) {
        if (pull->state == PULL_WAITING) {
            pull->state = PULL_NONE;
        }
        return false;
    }
    if (now - pull->last_time > HOLD_TIME) {
        pull->velocity = 0;
    }
    bool far_enough = pull->last_y - pull->start_y > OPEN_DISTANCE;
    bool open = pull->velocity > THROW_VELOCITY || (far_enough && pull->velocity > -THROW_VELOCITY);
    pull->state = open ? PULL_OPENED : PULL_CLOSING;
    return true;
}

void pull_update(pull_t* pull, float elapsed) {
    if (pull->state == PULL_CLOSING) {
        pull->edge -= fmaxf(-pull->velocity, FINISH_VELOCITY) * elapsed;
        if (pull->edge <= 0) {
            pull_reset(pull);
        }
    }
}

float pull_opening_time(const pull_t* pull) {
    return (PULL_LENGTH - pull->edge) / fmaxf(pull->velocity, FINISH_VELOCITY);
}
