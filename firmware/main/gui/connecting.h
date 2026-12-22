#pragma once

#include <stdint.h>

/** Draw three dots that light up one after the other, for when there's no image yet. The time is in seconds */
void connecting_draw(uint16_t* framebuffer, float time);
